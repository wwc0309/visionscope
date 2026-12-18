"""对冻结证据执行独立语言侧LoRA监督微调。

输入为已验收train/dev案例和固定基座配置，输出实际逐步日志、开发集
最优适配器及运行清单。微批固定1，不触发RAG，不将测试集用于选点。
"""

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import json
import hashlib
import math
from pathlib import Path
import random
import time
import shutil
import logging

from training.data import CasePackage, canonical, digest_file, encode_record
from training.runtime import RunConfig, attach_lora, environment, load_components, move_batch
from training.checkpoint import atomic_json, load_checkpoint, restore_rng, save_checkpoint


def validate_partition(train: list, dev: list) -> None:
    """训练/开发必须非空且身份与来源家族隔离，禁止用测试分区选点。"""
    if not train or not dev:
        raise ValueError('Nonempty accepted train and development partitions are required')
    if any(c['split'] not in {'train', 'smoke_train'} for c in train):
        raise ValueError('Training contains a non-training split')
    if any(c['split'] not in {'dev', 'smoke_dev'} for c in dev):
        raise ValueError('Development selection must not use a test split')
    if {c['case_id'] for c in train} & {c['case_id'] for c in dev}:
        raise ValueError('Case IDs overlap across train and development')
    if {c['family_id'] for c in train} & {c['family_id'] for c in dev}:
        raise ValueError('Source family leaks into development')


def slice_loss_inputs(batch: dict) -> dict:
    """仅保留有效目标token与前一位预测位置，降低logits交叉熵峰值显存。"""
    valid = (batch['labels'][0] != -100).nonzero(as_tuple=True)[0]
    first = int(valid[0])
    if first <= 0:
        return dict(batch)
    k = int(batch['labels'].shape[1] - first + 1)
    sliced = dict(batch)
    sliced['labels'] = batch['labels'][:, -k:]
    sliced['logits_to_keep'] = k
    return sliced


def prepare_dev_batches(records: list, processor, config: RunConfig) -> list[tuple[dict, int]]:
    """预编码开发集并切片labels，避免每轮eval重复读图和预处理。"""
    batches = []
    for record in records:
        batch, _ = encode_record(record, processor, max_length=config.max_length,
                                 output_reserve=config.output_reserve)
        count = int((batch['labels'][:, 1:] != -100).sum())
        if not count:
            raise ValueError('Non-finite development loss or empty labels')
        batches.append((slice_loss_inputs(batch), count))
    return batches


def evaluate_loss(model, records: list, processor, config: RunConfig,
                  *, prepared: list | None = None) -> float:
    """计算开发集按有效目标token加权的teacher-forced loss，不生成测试答案。"""
    import torch
    was_training = model.training
    model.eval()
    total, tokens = 0.0, 0
    try:
        items = prepared if prepared is not None else prepare_dev_batches(records, processor, config)
        with torch.no_grad():
            for batch, count in items:
                loss = model(**move_batch(batch, config.device), use_cache=False).loss
                if not torch.isfinite(loss):
                    raise ValueError('Non-finite development loss or empty labels')
                total += float(loss) * count
                tokens += count
    finally:
        model.train(was_training)
    return total / tokens


def train_loop(model, processor, train: list, dev: list, config: RunConfig, output: Path,
               *, binding: dict | None = None, resume: bool = False) -> dict:
    """运行少步数或正式单卡训练；检查梯度、冻结、保存并按dev loss选适配器。"""
    import torch
    from transformers import set_seed
    set_seed(config.seed)
    model, lora = attach_lora(model, config)
    trainable = [p for p in model.parameters() if p.requires_grad]
    frozen_versions = {n: p._version for n, p in model.named_parameters() if not p.requires_grad}
    before = {n: p.detach().cpu().clone() for n, p in model.named_parameters() if p.requires_grad}
    optimizer = torch.optim.AdamW(trainable, lr=config.learning_rate)
    scaler = torch.amp.GradScaler('cuda', enabled=config.device == 'cuda' and next(model.parameters()).dtype == torch.float16)
    model.train()
    optimizer.zero_grad(set_to_none=True)
    order, offset, epoch = [], 0, 0
    best, best_step, nonzero_grad_steps = math.inf, 0, 0
    first_step, previous_elapsed = 1, 0.0
    if resume:
        from peft import set_peft_model_state_dict
        from safetensors.torch import load_file
        folder, state = load_checkpoint(output, binding)
        set_peft_model_state_dict(model, load_file(str(folder / 'adapter/adapter_model.safetensors')))
        optimizer.load_state_dict(state['optimizer'])
        scaler.load_state_dict(state['scaler'])
        order, offset, epoch = state['order'], state['offset'], state['epoch']
        best, best_step = state['best'], state['best_step']
        before, nonzero_grad_steps = state['initial_adapter'], state['nonzero_gradient_steps']
        first_step, previous_elapsed = state['step'] + 1, state['elapsed_seconds']
        (output / 'steps.jsonl').write_text(state['log'], encoding='utf-8')
        shutil.copytree(folder / 'best_adapter', output / 'adapter', dirs_exist_ok=True)
        shutil.copytree(folder / 'best_processor', output / 'processor', dirs_exist_ok=True)
        restore_rng(state)
    prepared_dev = prepare_dev_batches(dev, processor, config)
    start = time.monotonic()
    if config.device == 'cuda':
        torch.cuda.reset_peak_memory_stats()
    with (output / 'steps.jsonl').open('a' if resume else 'x', encoding='utf-8') as log:
        for step in range(first_step, config.max_steps + 1):
            losses = []
            for _ in range(config.gradient_accumulation):
                if offset == len(order):
                    order = list(range(len(train)))
                    random.Random(config.seed + epoch).shuffle(order)
                    offset, epoch = 0, epoch + 1
                record = train[order[offset]]
                offset += 1
                batch, _ = encode_record(record, processor, max_length=config.max_length,
                                         output_reserve=config.output_reserve)
                loss = model(**move_batch(slice_loss_inputs(batch), config.device), use_cache=False).loss
                if not torch.isfinite(loss):
                    raise ValueError('Non-finite training loss')
                losses.append(float(loss.detach()))
                scaler.scale(loss / config.gradient_accumulation).backward()
            scaler.unscale_(optimizer)
            gradients = [p.grad for p in trainable if p.grad is not None]
            if not gradients or any(not torch.isfinite(g).all() for g in gradients):
                raise ValueError('Missing or non-finite LoRA gradients')
            if any(bool(torch.count_nonzero(g)) for g in gradients):
                nonzero_grad_steps += 1
            grad_norm = float(torch.nn.utils.clip_grad_norm_(trainable, 1.0))
            if not math.isfinite(grad_norm):
                raise ValueError('Non-finite aggregate gradient norm')
            scaler.step(optimizer)
            scaler.update()
            optimizer.zero_grad(set_to_none=True)
            if any(p._version != frozen_versions[n] for n, p in model.named_parameters() if not p.requires_grad):
                raise ValueError('A frozen parameter changed during optimization')
            entry = {'step': step, 'train_loss': sum(losses)/len(losses), 'gradient_norm': grad_norm,
                     'elapsed_seconds': previous_elapsed + time.monotonic()-start}
            if step % config.eval_steps == 0 or step == config.max_steps:
                entry['dev_loss'] = evaluate_loss(model, dev, processor, config, prepared=prepared_dev)
                if entry['dev_loss'] < best:
                    best, best_step = entry['dev_loss'], step
                    model.save_pretrained(output / 'adapter', safe_serialization=True, save_embedding_layers=False)
                    processor.save_pretrained(output / 'processor')
            log.write(canonical(entry) + '\n')
            log.flush()
            logging.getLogger(__name__).info('step %s/%s train_loss=%.4f%s', step, config.max_steps,
                entry['train_loss'], f" dev_loss={entry['dev_loss']:.4f}" if 'dev_loss' in entry else '')
            if binding is not None and (step % config.checkpoint_steps == 0 or step == config.max_steps):
                # Ensure every resumable state also has a compatible best adapter.
                if not best_step:
                    best, best_step = evaluate_loss(model, dev, processor, config, prepared=prepared_dev), step
                    model.save_pretrained(output / 'adapter', safe_serialization=True, save_embedding_layers=False)
                    processor.save_pretrained(output / 'processor')
                save_checkpoint(output, model, processor, dict(step=step, optimizer=optimizer.state_dict(),
                    scaler=scaler.state_dict(), order=order, offset=offset, epoch=epoch,
                    best=best, best_step=best_step, initial_adapter=before,
                    nonzero_gradient_steps=nonzero_grad_steps,
                    elapsed_seconds=previous_elapsed + time.monotonic()-start), binding)
    changed = [n for n, p in model.named_parameters() if p.requires_grad and not torch.equal(before[n], p.detach().cpu())]
    if not changed or not nonzero_grad_steps or not best_step:
        raise ValueError('No validated adapter update was produced')
    return {'lora': lora, 'best_step': best_step, 'best_dev_loss': best,
        'updated_adapter_tensors': len(changed), 'nonzero_gradient_steps': nonzero_grad_steps,
        'frozen_parameters_unchanged': True, 'elapsed_seconds': previous_elapsed + time.monotonic()-start,
        'peak_cuda_bytes': torch.cuda.max_memory_allocated() if config.device == 'cuda' else None}


def run_training(config: RunConfig, package: CasePackage, train_split: str, dev_split: str,
                 output: Path, *, allow_downloads: bool = False, resume: bool = False) -> dict:
    """预检每条真实编码后启动训练；失败保留清单，输出目录不覆盖。"""
    from transformers import set_seed
    tasks = ('generate', 'assess') if config.task_mode == 'mixed' else ('generate',)
    train_cases, train_skips = package.select(train_split, training=True, tasks=tasks)
    dev_cases, dev_skips = package.select(dev_split, training=False, tasks=tasks)
    validate_partition(train_cases, dev_cases)
    if config.task_mode == 'mixed' and any(
            {c.get('model_task', 'generate') for c in cases} != {'generate', 'assess'}
            for cases in (train_cases, dev_cases)):
        raise ValueError('Mixed training requires accepted generate and assess cases in both train and dev')
    train = [package.materialize(c) for c in train_cases]
    dev = [package.materialize(c) for c in dev_cases]
    output.mkdir(parents=True, exist_ok=resume)
    manifest = {'status': 'preparing', 'started_at': datetime.now(timezone.utc).isoformat(),
        'config': asdict(config), 'environment': environment(), 'dataset_hash': package.content_hash,
        'train_ids': [c['case_id'] for c in train], 'dev_ids': [c['case_id'] for c in dev],
        'train_family_ids': sorted({c['family_id'] for c in train}),
        'train_skips': train_skips, 'dev_skips': dev_skips, 'task': config.task_mode,
        'conditioning': 'fixed_evidence_oracle_support'}
    manifest['code_hashes'] = {p.name: digest_file(p) for p in Path(__file__).parent.glob('*.py')}
    manifest['record_hashes'] = {r['case_id']: {'input': r['input_hash'],
        'target': hashlib.sha256(r['answer'].encode()).hexdigest()} for r in train + dev}
    path = output / 'run_manifest.json'
    from visionscope.infrastructure.chat_model import _TASKS
    manifest['contract_hash'] = hashlib.sha256(canonical(_TASKS).encode()).hexdigest()
    env_keys = ('torch', 'transformers', 'peft', 'accelerate', 'numpy', 'safetensors',
                'tokenizers', 'huggingface-hub', 'Pillow', 'python', 'cuda_version', 'gpu')
    binding = {k: manifest[k] for k in ('config', 'dataset_hash', 'code_hashes', 'record_hashes', 'contract_hash')}
    binding['environment'] = {k: manifest['environment'].get(k) for k in env_keys}
    if resume:
        prior = json.loads(path.read_text(encoding='utf-8'))
        if prior['status'] == 'completed':
            raise ValueError('Completed runs cannot resume; use a new output directory')
        load_checkpoint(output, binding)
        manifest['started_at'] = prior['started_at']
        manifest['resume_count'] = prior.get('resume_count', 0) + 1
    def save():
        atomic_json(path, manifest)
    save()
    try:
        set_seed(config.seed)
        model, processor = load_components(config, allow_downloads=allow_downloads)
        counts = []
        for record in train + dev:
            if len(record['image_paths']) > config.max_images:
                raise ValueError('A case exceeds the configured image count')
            _, stats = encode_record(record, processor, max_length=config.max_length,
                                     output_reserve=config.output_reserve)
            counts.append(dict(case_id=record['case_id'], **stats))
        (output / 'encoding_report.json').write_text(canonical(counts), encoding='utf-8')
        manifest['status'] = 'training'
        save()
        manifest['result'] = train_loop(model, processor, train, dev, config, output,
                                       binding=binding, resume=resume)
        manifest['adapter_files'] = {p.name: digest_file(p) for p in (output / 'adapter').iterdir() if p.is_file()}
        manifest['status'] = 'completed'
    except BaseException as error:
        manifest.update(status='interrupted' if isinstance(error, KeyboardInterrupt) else 'failed',
                        error_type=type(error).__name__, error=str(error))
        raise
    finally:
        save()
    return manifest


def main():
    """从固定配置及数据包运行训练；下载必须显式开启。"""
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s', datefmt='%H:%M:%S')
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config', type=Path, required=True)
    p.add_argument('--package', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--train-split', default='train')
    p.add_argument('--dev-split', default='dev')
    p.add_argument('--allow-downloads', action='store_true')
    p.add_argument('--resume', action='store_true', help='Resume the last committed checkpoint in --output')
    args = p.parse_args()
    result = run_training(RunConfig(**json.loads(args.config.read_text(encoding='utf-8'))),
        CasePackage(args.package), args.train_split, args.dev_split, args.output,
        allow_downloads=args.allow_downloads, resume=args.resume)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()

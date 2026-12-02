"""在目标主机检查GPU原生算子、模型输入预算及短跑训练。

输出真实环境报告，不把CUDA可见等同于Blackwell算子兼容。--train
显式启动两步真实模型训练；默认只进行环境和数据检查。
"""

import argparse
from dataclasses import asdict, replace
import json
from pathlib import Path

from training.checkpoint import atomic_json
from training.data import CasePackage, encode_record
from training.runtime import RunConfig, environment


def preflight(config: RunConfig, package: CasePackage | None, output: Path, *, train=False, hardware_only=False,
              expected_gpu='RTX PRO 5000', minimum_free_gib=24., train_split='train', dev_split='dev') -> dict:
    """新目录保存硬件/实际预算；失败同样保存报告并向调用方抛出异常。"""
    output.mkdir(parents=True, exist_ok=False)
    result = {'status': 'checking', 'config': asdict(config), 'target_validation': 'pending'}
    try:
        import torch
        result['environment'] = environment()
        if config.device != 'cuda' or not torch.cuda.is_available():
            raise ValueError('A CUDA device is required for the target preflight')
        if expected_gpu not in torch.cuda.get_device_name():
            raise ValueError('GPU does not match the expected target: ' + expected_gpu)
        if torch.cuda.mem_get_info()[0] < minimum_free_gib * 1024**3:
            raise ValueError('Insufficient currently free GPU memory')
        dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
        a = torch.randn(128, 128, device='cuda', dtype=dtype, requires_grad=True)
        loss = (a @ a.T).float().square().mean()
        loss.backward()
        torch.cuda.synchronize()
        if not torch.isfinite(loss) or not torch.isfinite(a.grad).all():
            raise ValueError('GPU forward/backward produced non-finite values')
        result['native_forward_backward'] = 'passed'
        del a, loss
        torch.cuda.empty_cache()
        if hardware_only:
            if train:
                raise ValueError('Hardware-only and model training cannot be combined')
            result.update(status='completed', target_validation='hardware_only_completed')
            return result
        if package is None:
            raise ValueError('A data package is required for model validation')
        tasks = ('generate', 'assess') if config.task_mode == 'mixed' else ('generate',)
        selected, skipped = package.select(train_split, training=True, tasks=tasks)
        dev, _ = package.select(dev_split, training=False, tasks=tasks)
        from training.finetune import validate_partition, run_training
        validate_partition(selected, dev)
        if config.task_mode == 'mixed' and any(
                {c.get('model_task', 'generate') for c in cases} != {'generate', 'assess'} for cases in (selected, dev)):
            raise ValueError('Mixed preflight requires both task types in train and dev')
        # Processor encoding is checked separately; --train performs the real load.
        from transformers import AutoProcessor
        from visionscope.infrastructure.model_artifacts import model_snapshot
        snapshot = model_snapshot(config.model_id, config.revision, Path(config.cache_dir))
        processor = AutoProcessor.from_pretrained(snapshot, local_files_only=True,
            min_pixels=config.min_pixels, max_pixels=config.max_pixels)
        counts = []
        for case in selected + dev:
            record = package.materialize(case)
            _, count = encode_record(record, processor, max_length=config.max_length, output_reserve=config.output_reserve)
            if count['image_count'] > config.max_images:
                raise ValueError('Too many images in selected data')
            counts.append(dict(case_id=case['case_id'], **count))
        result.update(actual_encoding=counts, skipped=skipped,
            observed_max_tokens=max(c['total_tokens'] for c in counts),
            observed_max_images=max(c['image_count'] for c in counts),
            budget_scope='observed_cases_only')
        if train:
            probe = replace(config, max_steps=2, eval_steps=1, checkpoint_steps=1, gradient_accumulation=1)
            atomic_json(output / 'probe.json', asdict(probe))
            run = run_training(probe, package, train_split, dev_split, output / 'training')
            result['training_result'] = run['result']
            result['target_validation'] = 'two_step_training_completed'
        result['status'] = 'completed'
    except BaseException as error:
        result.update(status='failed', error_type=type(error).__name__, error=str(error))
        raise
    finally:
        atomic_json(output / 'preflight.json', result)
    return result


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config', type=Path, required=True)
    p.add_argument('--package', type=Path)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--train', action='store_true')
    p.add_argument('--hardware-only', action='store_true')
    p.add_argument('--expected-gpu', default='RTX PRO 5000')
    p.add_argument('--minimum-free-gib', type=float, default=24.)
    p.add_argument('--train-split', default='train')
    p.add_argument('--dev-split', default='dev')
    a = p.parse_args()
    print(json.dumps(preflight(RunConfig(**json.loads(a.config.read_text(encoding='utf-8'))),
        CasePackage(a.package) if a.package else None, a.output, train=a.train, hardware_only=a.hardware_only, expected_gpu=a.expected_gpu,
        minimum_free_gib=a.minimum_free_gib, train_split=a.train_split, dev_split=a.dev_split), ensure_ascii=False, indent=2))

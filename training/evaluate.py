"""固定证据下比较同基座的原始模型与生成侧LoRA适配器。

输入为已验收开发/测试案例、固定配置及可选训练目录；输出逐题输入、
生成、实际用量和自动指标。精确匹配/引用合法不等同于语义人工验收。
"""

import argparse
from contextlib import nullcontext
from dataclasses import asdict
import json
from pathlib import Path
import time
import unicodedata

from training.data import CasePackage, canonical, encode_record
from training.runtime import RunConfig, environment, load_components, move_batch
from training.scoring import diagnose, summarize


def score_claims(text: str, record: dict) -> dict:
    """计算严格JSON、引用合法性及规范化主张精确匹配，不以词重叠冒充事实正确。"""
    result = {'json_valid': False, 'citation_valid': False, 'claims_exact': False,
              'citation_set_f1': 0.0}
    try:
        def pairs(items):
            value = {}
            for k, v in items:
                if k in value:
                    raise ValueError('Duplicate output key')
                value[k] = v
            return value
        value = json.loads(text, object_pairs_hook=pairs)
        claims = value['claims']
        if set(value) != {'claims'} or not isinstance(claims, list) or not 1 <= len(claims) <= 16:
            return result
        for claim in claims:
            if (not isinstance(claim, dict) or set(claim) != {'target', 'text', 'evidence_ids'}
                    or not isinstance(claim['text'], str) or not claim['text'].strip()
                    or claim['target'] != 'question' or not isinstance(claim['evidence_ids'], list)
                    or not claim['evidence_ids'] or any(not isinstance(x, str) for x in claim['evidence_ids'])
                    or len(set(claim['evidence_ids'])) != len(claim['evidence_ids'])):
                return result
        result['json_valid'] = True
        predicted = {x for c in claims for x in c['evidence_ids']}
        result['citation_valid'] = predicted <= set(record['evidence_ids'])
        gold = json.loads(record['answer'])['claims']
        expected = {x for c in gold for x in c['evidence_ids']}
        result['citation_set_f1'] = 2*len(predicted & expected)/(len(predicted)+len(expected))
        def normalize(c):
            text = unicodedata.normalize('NFC', c['text']).strip().rstrip('。.!！')
            return c['target'], ''.join(text.split()), tuple(sorted(c['evidence_ids']))
        result['claims_exact'] = sorted(map(normalize, claims)) == sorted(map(normalize, gold))
    except (ValueError, KeyError, TypeError):
        pass
    return result


def load_adapter(model, run: Path, config: RunConfig):
    """核对训练身份/文件哈希后，在新加载基座上重载冻结适配器。"""
    from peft import PeftModel
    from visionscope.infrastructure.model_artifacts import adapter_manifest
    manifest = adapter_manifest(run, config.model_id, config.revision)
    if RunConfig(**manifest['config']) != config:
        raise ValueError('Adapter run is incomplete or uses a different configuration')
    return PeftModel.from_pretrained(model, run / 'adapter', is_trainable=False).eval(), manifest


def generate_record(model, processor, record: dict, config: RunConfig) -> dict:
    """真实编码后确定性生成一次；返回EOS状态、实际token与CUDA峰值。"""
    import torch
    from transformers import set_seed
    if len(record['image_paths']) > config.max_images:
        raise ValueError('Too many images for this run')
    batch, stats = encode_record(record, processor, max_length=config.max_length,
                                output_reserve=config.output_reserve, supervised=False)
    set_seed(config.seed)
    if config.device == 'cuda':
        torch.cuda.reset_peak_memory_stats()
        torch.cuda.synchronize()
    start = time.monotonic()
    with torch.inference_mode():
        from copy import deepcopy
        generation = deepcopy(model.generation_config)
        generation.do_sample = False
        generation.temperature, generation.top_p, generation.top_k = 1.0, 1.0, 50
        ids = model.generate(**move_batch(batch, config.device), generation_config=generation,
            max_new_tokens=config.output_reserve, use_cache=True)
    if config.device == 'cuda':
        torch.cuda.synchronize()
    generated = ids[0, stats['prompt_tokens']:]
    ends = model.generation_config.eos_token_id
    ends = {ends} if isinstance(ends, int) else set(ends or [])
    complete = bool(len(generated)) and int(generated[-1]) in ends
    text = processor.decode(generated, skip_special_tokens=True)
    scores = score_claims(text, record) if complete and record.get('task', 'generate') == 'generate' else {
        'json_valid': False, 'citation_valid': False, 'claims_exact': False, 'citation_set_f1': 0.0}
    return {'output': text, 'complete': complete, 'scores': scores,
        'diagnostics': diagnose(text, record), 'task': record.get('task', 'generate'), **stats,
        'completion_tokens': len(generated), 'elapsed_seconds': time.monotonic()-start,
        'peak_cuda_bytes': torch.cuda.max_memory_allocated() if config.device == 'cuda' else None}


def run_evaluation(config: RunConfig, package: CasePackage, split: str, output: Path, *,
                   adapter_run: Path | None = None, allow_downloads: bool = False):
    """对同一批固定证据输出基线/适配器配对结果，拒绝已见训练家族。"""
    if split not in {'dev', 'test', 'smoke_dev', 'smoke_check', 'external_test'}:
        raise ValueError('Evaluation requires a held-out split')
    tasks = ('generate', 'assess') if config.task_mode == 'mixed' else ('generate',)
    cases, skipped = package.select(split, training=False, tasks=tasks)
    if not cases:
        raise ValueError('No accepted generation cases for evaluation')
    records = [package.materialize(c) for c in cases]
    output.mkdir(parents=True, exist_ok=False)
    manifest = {'status': 'preparing', 'config': asdict(config), 'environment': environment(),
        'package_hash': package.content_hash, 'split': split, 'skipped': skipped,
        'conditioning': 'fixed_evidence_oracle_support', 'scope': 'generate_supported_claims',
        'case_ids': [r['case_id'] for r in records], 'semantic_review': 'pending'}
    path = output / 'evaluation.json'
    try:
        model, processor = load_components(config, allow_downloads=allow_downloads)
        trained = None
        if adapter_run is not None:
            model, trained = load_adapter(model, adapter_run, config)
            training_ids = set(trained['train_ids'])
            trained_families = set(trained.get('train_family_ids', []))
            if training_ids & {r['case_id'] for r in records} or trained_families & {r['family_id'] for r in records}:
                raise ValueError('Evaluation overlaps the adapter training cases or families')
            manifest['adapter_run'] = str(adapter_run.resolve())
        model.eval()
        all_results = {'base': [], **({'adapter': []} if adapter_run else {})}
        with (output / 'inputs.jsonl').open('x', encoding='utf-8') as inputs, \
             (output / 'predictions.jsonl').open('x', encoding='utf-8') as predictions:
            for record in records:
                inputs.write(canonical(record) + '\n')
                for mode in all_results:
                    with model.disable_adapter() if mode == 'base' and adapter_run else nullcontext():
                        result = generate_record(model, processor, record, config)
                    result.update(case_id=record['case_id'], mode=mode, input_hash=record['input_hash'])
                    all_results[mode].append(result)
                    predictions.write(canonical(result) + '\n')
                    predictions.flush()
        manifest['metrics'] = {mode: {key: sum(r['scores'][key] for r in selected)/len(selected) if selected else None
            for key in ('json_valid', 'citation_valid', 'claims_exact', 'citation_set_f1')}
            for mode, rows in all_results.items() for selected in [[r for r in rows if r['task'] == 'generate']]}
        manifest['diagnostics'] = {mode: {task: summarize([r for r in rows if r['task'] == task])
            for task in tasks} for mode, rows in all_results.items()}
        write_readable(output, records, all_results)
        manifest['status'] = 'completed'
    except BaseException as error:
        manifest.update(status='failed', error_type=type(error).__name__, error=str(error))
        raise
    finally:
        path.write_text(canonical(manifest), encoding='utf-8')
    return manifest


def write_readable(output: Path, records: list, results: dict) -> None:
    """保存可读问答与原始输出；仅展示，不把格式修复结果用于严格评分。"""
    lines = ['# 固定证据回答对照', '', '原始数据见 predictions.jsonl；本文件不改变评分。', '']
    for record in records:
        lines += ['## ' + record['case_id'], '', record.get('question', ''), '',
                  '**任务：** ' + record.get('task', 'generate'), '', '**标准输出：**',
                  '```json', record['answer'], '```', '']
        for mode, rows in results.items():
            row = next(r for r in rows if r['case_id'] == record['case_id'])
            lines += ['**' + mode + '：**', '```json', row['output'], '```', '']
            try:
                value = json.loads(row['output'])
                if 'claims' in value:
                    lines += ['\n'.join(c['text'] + ' [' + ', '.join(c['evidence_ids']) + ']' for c in value['claims']), '']
            except (ValueError, TypeError, KeyError):
                pass
    (output / 'answers.md').write_text('\n'.join(lines), encoding='utf-8')


def main():
    """运行独立进程重载及配对评测，基线可在训练前单独保存。"""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config', type=Path, required=True)
    p.add_argument('--package', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--split', default='dev')
    p.add_argument('--adapter-run', type=Path)
    p.add_argument('--allow-downloads', action='store_true')
    a = p.parse_args()
    report = run_evaluation(RunConfig(**json.loads(a.config.read_text(encoding='utf-8'))),
        CasePackage(a.package), a.split, a.output, adapter_run=a.adapter_run, allow_downloads=a.allow_downloads)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()

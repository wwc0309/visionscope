"""不重新推理，复算固定证据运行的评分并生成可读回答。

输入原始inputs/predictions及可选人工事实标注，输出独立版本报告。
保留原实验字节，不把新版评分冒充新模型运行。
"""

import argparse
import json
from pathlib import Path

from training.data import canonical, digest_file, read_jsonl
from training.evaluate import score_claims, write_readable
from training.scoring import diagnose, summarize, validate_fact


def replay(run: Path, output: Path, annotations: Path | None = None) -> dict:
    """核对案例及输入哈希后复算；仅使用显式标注，不自动构造事实金标。"""
    records = read_jsonl(run / 'inputs.jsonl')
    byid = {r['case_id']: r for r in records}
    if len(byid) != len(records):
        raise ValueError('Duplicate case records')
    notes = json.loads(annotations.read_text(encoding='utf-8')) if annotations else {}
    for record in records:
        if record['case_id'] in notes:
            record['facts'] = notes[record['case_id']]['facts']
        for fact in record.get('facts', []):
            validate_fact(fact, record['evidence_ids'])
        if 'question' not in record:
            payload = json.loads(record['messages'][1]['content'][0]['text'])
            record['question'] = json.loads(payload['input'].split('\n', 1)[1])['question']
        record.setdefault('task', 'generate')
    results, seen = {}, set()
    for row in read_jsonl(run / 'predictions.jsonl'):
        key = row['case_id'], row['mode']
        if key in seen or row['case_id'] not in byid:
            raise ValueError('Duplicate or unregistered prediction')
        seen.add(key)
        record = byid[row['case_id']]
        if row['input_hash'] != record['input_hash']:
            raise ValueError('Prediction/input identity mismatch')
        row['task'] = record['task']
        row['diagnostics'] = diagnose(row['output'], record)
        row['strict_rescore'] = score_claims(row['output'], record) if row['complete'] else None
        results.setdefault(row['mode'], []).append(row)
    if any({r['case_id'] for r in rows} != set(byid) for rows in results.values()):
        raise ValueError('Incomplete prediction coverage')
    output.mkdir(parents=True, exist_ok=False)
    report = {'scope': 'rescore_existing_outputs_no_new_inference',
        'sources': {n: digest_file(run / n) for n in ('inputs.jsonl', 'predictions.jsonl', 'evaluation.json')},
        'annotation_hash': digest_file(annotations) if annotations else None,
        'metrics': {mode: summarize(rows) for mode, rows in results.items()},
        'scorer_hash': digest_file(Path(__file__).parents[1] / 'training/scoring.py')}
    (output / 'rescore.json').write_text(canonical(report), encoding='utf-8')
    (output / 'predictions.jsonl').write_text(''.join(canonical(r)+'\n' for rows in results.values() for r in rows), encoding='utf-8')
    write_readable(output, records, results)
    return report


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--annotations', type=Path)
    a = p.parse_args()
    print(json.dumps(replay(a.run, a.output, a.annotations), ensure_ascii=False, indent=2))

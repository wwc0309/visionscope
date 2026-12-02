"""按固定配置调用正式组件并收集逐题评测记录。

接收数据集及实验配置，输出原始结果、阶段记录和运行清单。
复用业务接口，区分真实调用、固定证据和模拟返回。"""

import argparse
from dataclasses import asdict
import json
from pathlib import Path
from time import monotonic

from evaluation.metrics import aggregate, query_metrics
from training.data import canonical, digest_file, read_jsonl
from visionscope.bootstrap import RuntimeConfig, build_runtime
from visionscope.domain.querying import QueryRequest


def evaluate_queries(runtime, cases: Path, output: Path, *, mode='live') -> dict:
    """在已建库文档上执行真实查询；测试注入必须显式标为component。"""
    if mode not in {'live', 'component'}:
        raise ValueError('Explicit live/component mode required')
    rows = read_jsonl(cases)
    if not rows or len({c['case_id'] for c in rows}) != len(rows):
        raise ValueError('Nonempty unique evaluation cases required')
    output.mkdir(parents=True, exist_ok=False)
    scope = tuple(d['doc_id'] for d in runtime.ingest.jobs.documents())
    results = []
    with (output / 'results.jsonl').open('x', encoding='utf-8') as stream:
        for case in rows:
            start = monotonic()
            response = runtime.query.run(QueryRequest(case['question'], tuple(case['doc_ids']),
                case.get('source_mode', 'local_only'), case.get('image_id'),
                tuple(case.get('public_queries', []))), access_scope=scope, owner_ref='evaluation')
            public = asdict(response.response)
            row = {'case_id': case['case_id'], 'question': case['question'],
                'response': public, 'trace': asdict(response.trace), 'elapsed_seconds': monotonic()-start,
                'metrics': query_metrics(public, case['expected'])}
            results.append(row)
            stream.write(canonical(row) + '\n')
            stream.flush()
    report = {'status': 'completed', 'mode': mode, 'case_file_hash': digest_file(cases),
        'count': len(results), 'metrics': aggregate(results), 'semantic_review': 'pending',
        'elapsed_seconds': sum(r['elapsed_seconds'] for r in results)}
    (output / 'report.json').write_text(canonical(report), encoding='utf-8')
    lines = ['# 完整查询评测', '', '运行模式：' + mode, '']
    for r in results:
        lines += ['## ' + r['case_id'], '', r['question'], '', r['response'].get('answer', r['response'].get('message', '')), '']
    (output / 'answers.md').write_text('\n'.join(lines), encoding='utf-8')
    return report


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', type=Path, default=Path('.'))
    p.add_argument('--cases', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    print(json.dumps(evaluate_queries(build_runtime(RuntimeConfig.from_env(a.root)), a.cases, a.output), ensure_ascii=False, indent=2))

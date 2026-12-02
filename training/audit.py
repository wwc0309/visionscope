"""验收SFT交付的来源、分区和任务覆盖，不自动批准候选案例。

输出逐分区可用规模、重复输入及行为覆盖。数据收集与人工复核记录
独立保留；结构通过不等于正式数据已充分。
"""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from training.checkpoint import atomic_json
from training.data import CasePackage, canonical


def audit(package: CasePackage) -> dict:
    """返回已验收案例和缺口；不修改包、审核标签或固定分区。"""
    splits = sorted({c['split'] for c in package.cases})
    result = {'package_hash': package.content_hash, 'total_cases': len(package.cases), 'splits': {}}
    signatures = defaultdict(set)
    for split in splits:
        selected, skipped = package.select(split, training=split in {'train', 'smoke_train'}, tasks=('generate', 'assess'))
        for c in selected:
            # Include question and evidence content, exclude path/identity aliases.
            signature = canonical({'q': c['question'], 'e': [e['text'] for e in c['evidence']],
                'assets': [package.assets[a]['sha256'] for e in c['evidence'] for a in e['asset_ids']]})
            signatures[signature].add(split)
        result['splits'][split] = {'accepted_usable': len(selected), 'skipped': skipped,
            'tasks': dict(Counter(c.get('model_task', 'generate') for c in selected)),
            'states': dict(Counter(c['gold']['answer_status'] for c in selected)),
            'domains': dict(Counter(c.get('domain', 'unspecified') for c in selected)),
            'origins': dict(Counter(c.get('origin', 'unspecified') for c in selected)),
            'families': len({c['family_id'] for c in selected}),
            'image_cases': sum(bool(package.image_ids(c)) for c in selected)}
        result['splits'][split]['assessment_states'] = sorted({c['gold']['answer_status'] for c in selected
            if c.get('model_task') == 'assess'})
    result['cross_split_duplicate_inputs'] = sum(len(s) > 1 for s in signatures.values())
    accepted = [c for c in package.cases if c['review']['status'] == 'accepted']
    states = {c['gold']['answer_status'] for c in accepted if c.get('model_task') == 'assess'}
    required = {'sufficient', 'partial', 'insufficient', 'conflict', 'uncertain'}
    result['missing_assessment_states'] = sorted(required - states)
    result['candidate_count'] = sum(c['review']['status'] == 'candidate' for c in package.cases)
    result['release_ready'] = (not result['cross_split_duplicate_inputs'] and not result['missing_assessment_states']
        and all(result['splits'].get(s, {}).get('accepted_usable', 0) > 0
                and required <= set(result['splits'][s]['assessment_states'])
                and {'generate', 'assess'} <= result['splits'][s]['tasks'].keys() for s in ('train', 'dev', 'test')))
    result['review_scope'] = 'structure_and_coverage_only; semantic review and domain-scale acceptance remain explicit'
    return result


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--package', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--require-release', action='store_true')
    a = p.parse_args()
    result = audit(CasePackage(a.package))
    a.output.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(a.output, result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if a.require_release and not result['release_ready']:
        raise SystemExit(2)

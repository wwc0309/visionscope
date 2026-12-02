"""校验标准案例并构造独立生成侧训练输入。

输入为带来源、审核和分区的数据包，输出冻结消息与processor编码。
仅使用声明可见的材料；不运行RAG，不将gold或审核附件加入提示。
"""

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
import hashlib
import json
from pathlib import Path

from visionscope.answering.context import _SYSTEM, render_material_input
from visionscope.domain.planning import QueryPlan
from visionscope.infrastructure.chat_model import model_messages


def canonical(value) -> str:
    """稳定编码普通JSON对象，拒绝非有限数值。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest_file(path: Path) -> str:
    """读取真实字节并返回SHA-256，用于绑定数据与运行产物。"""
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def read_jsonl(path: Path) -> list[dict]:
    """读取UTF-8对象行；重复键、非有限数及非对象行报错。"""
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError(f'Duplicate JSON key: {key}')
            result[key] = value
        return result
    rows = []
    for number, line in enumerate(path.read_text(encoding='utf-8-sig').splitlines(), 1):
        if not line.strip():
            continue
        try:
            value = json.loads(line, object_pairs_hook=pairs,
                parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
            if not isinstance(value, dict):
                raise ValueError('An object is required')
            rows.append(value)
        except (ValueError, TypeError) as error:
            raise ValueError(f'{path.name}:{number}: {error}') from error
    return rows


def resolve_asset(root: Path, relative: str) -> Path:
    """解析包内相对文件，拒绝绝对路径、越界链接及缺失资产。"""
    path = (root / relative).resolve()
    if Path(relative).is_absolute() or not path.is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError(f'Invalid package asset: {relative}')
    return path


class CasePackage:
    """结构及字节核验后的数据包；语义准入仍依赖实际审核记录。"""

    def __init__(self, root: Path):
        """加载来源、资产与全部分区；身份或文件不一致即拒绝。"""
        self.root = Path(root).resolve()
        self.sources = self._unique(read_jsonl(self.root / 'sources.jsonl'), 'source_id')
        self.assets = self._unique(read_jsonl(self.root / 'assets.jsonl'), 'asset_id')
        self.files = sorted((self.root / 'cases').glob('*.jsonl'))
        self.cases = [dict(c, case_file=p.name) for p in self.files for c in read_jsonl(p)]
        self._unique(self.cases, 'case_id')
        self._validate()
        identity = {p.relative_to(self.root).as_posix(): digest_file(p)
                    for p in [self.root / 'sources.jsonl', self.root / 'assets.jsonl', *self.files]}
        self.content_hash = hashlib.sha256(canonical(identity).encode()).hexdigest()

    @staticmethod
    def _unique(rows, field):
        """按身份建表，不静默覆盖重复项。"""
        result = {}
        for row in rows:
            identity = row.get(field)
            if not isinstance(identity, str) or not identity or identity in result:
                raise ValueError(f'Invalid or duplicate {field}: {identity}')
            result[identity] = row
        return result

    def _validate(self):
        """检查文件、分区、来源、模态、状态与引用，不推断语义正确率。"""
        families = defaultdict(set)
        for a in self.assets.values():
            path = resolve_asset(self.root, a['path'])
            if a['source_id'] not in self.sources:
                raise ValueError(f"Unregistered asset source: {a['asset_id']}")
            if path.stat().st_size != a['size_bytes'] or digest_file(path) != a['sha256']:
                raise ValueError(f"Asset integrity mismatch: {a['asset_id']}")
            if a.get('parent_asset_id') and a['parent_asset_id'] not in self.assets:
                raise ValueError('Missing parent asset')
        for source in self.sources.values():
            if set(source.get('raw_asset_ids', [])) - self.assets.keys():
                raise ValueError('Missing source asset')
        for c in self.cases:
            cid = c['case_id']
            if c.get('schema_version') != 'visionscope-case-v1' or not c['question'].strip():
                raise ValueError(f'Invalid case: {cid}')
            if c['review']['status'] not in {'accepted', 'candidate', 'quarantine', 'rejected'}:
                raise ValueError('Unknown review status')
            if c['split'] not in {'train', 'dev', 'test', 'smoke_train', 'smoke_dev', 'smoke_check', 'external_test'}:
                raise ValueError('Unknown split')
            if c['case_file'] != c['split'] + '.jsonl' and c['case_file'] != 'train_aux.jsonl':
                raise ValueError('Case split differs from its containing file')
            families[c['family_id']].add(c['split'])
            evidence = self._unique(c['evidence'], 'evidence_id')
            for e in evidence.values():
                if e['kind'] not in {'text', 'table', 'image', 'calculation'}:
                    raise ValueError('Unknown evidence kind')
                if not e['sources']:
                    raise ValueError('Evidence requires an explicit source')
                if set(e['asset_ids']) - self.assets.keys():
                    raise ValueError(f'Missing asset: {cid}')
                for ref in e['sources']:
                    source = self.sources.get(ref['source_id'])
                    if source is None or source['family_id'] != c['family_id']:
                        raise ValueError(f'Source family mismatch: {cid}')
                    b = ref.get('bbox_norm')
                    if b is not None and (len(b) != 4 or not 0 <= b[0] < b[2] <= 1 or not 0 <= b[1] < b[3] <= 1):
                        raise ValueError('Invalid source bbox')
            mode = c['evidence_mode']
            if mode not in {'text_only', 'table_text', 'visual_only', 'multimodal'}:
                raise ValueError('Unknown evidence mode')
            if mode in {'visual_only', 'multimodal'} and not self.image_ids(c):
                raise ValueError(f'Visual case has no image input: {cid}')
            if mode == 'visual_only' and any(e['text'] for e in evidence.values()):
                raise ValueError(f'Visual-only case contains text: {cid}')
            g = c['gold']
            for fact in c.get('evaluation_facts', []):
                from training.scoring import validate_fact
                validate_fact(fact, list(evidence))
            if g['answer_status'] not in {'sufficient', 'partial', 'insufficient', 'conflict', 'uncertain'}:
                raise ValueError('Unknown gold status')
            self._unique(g['claims'], 'claim_id')
            for claim in g['claims']:
                if not claim['text'].strip() or not claim['evidence_ids'] or set(claim['evidence_ids']) - evidence.keys():
                    raise ValueError(f'Invalid gold claim: {cid}')
            for conflict in g['conflicts']:
                if not conflict['description'] or set(conflict['evidence_ids']) - evidence.keys():
                    raise ValueError('Invalid conflict citations')
            if g['answer_status'] == 'partial' and (not g['claims'] or not g['missing']):
                raise ValueError(f'Partial requires claims and missing items: {cid}')
            task = c.get('model_task', 'generate')
            if task not in {'generate', 'assess'}:
                raise ValueError('Unknown offline model task')
            if task == 'generate' and c['generation_eligible'] and (not g['claims'] or g['answer_status'] not in {'sufficient', 'partial'}):
                raise ValueError(f'Invalid generation eligibility: {cid}')
            for relative in c['truth_sidecar']:
                resolve_asset(self.root, relative)
        if any(len(s) != 1 for s in families.values()):
            raise ValueError('Source family crosses package splits')

    def image_ids(self, case) -> tuple[str, ...]:
        """仅视觉模态载入声明图片；PDF与文字溯源附件不自动发送。"""
        if case['evidence_mode'] not in {'visual_only', 'multimodal'}:
            return ()
        return tuple(dict.fromkeys(aid for e in case['evidence'] for aid in e['asset_ids']
            if self.assets[aid]['media_type'].startswith('image/')))

    def select(self, split: str, *, training: bool, tasks=('generate',)) -> tuple[list, dict]:
        """筛选已验收生成案例；训练检查分区、文件角色和来源用途依据。"""
        if training and split not in {'train', 'smoke_train'}:
            raise ValueError('Training requires a training split')
        selected, skipped = [], Counter()
        for c in self.cases:
            if c['split'] != split:
                continue
            reason = None
            if c.get('model_task', 'generate') not in tasks:
                reason = 'OTHER_MODEL_TASK'
            elif c['case_file'] in {'train_aux.jsonl', 'external_test.jsonl'}:
                reason = 'NON_GENERATION_FILE'
            elif c['review']['status'] != 'accepted':
                reason = 'NOT_ACCEPTED'
            elif not c['generation_eligible']:
                reason = 'NO_GENERATION_TARGET'
            elif {'calculation', 'unit_conversion'} & set(c['task_tags']) and not any(
                    e['kind'] == 'calculation' for e in c['evidence']):
                reason = 'TOOL_CASE_REQUIRES_DERIVED_RESULT'
            elif training and any(not self.sources[s['source_id']].get('training_allowed', False)
                    for e in c['evidence'] for s in e['sources']):
                reason = 'SOURCE_TRAINING_PENDING'
            if reason:
                skipped[reason] += 1
            else:
                selected.append(c)
        return selected, dict(skipped)

    def materialize(self, c: dict) -> dict:
        """生成同线上外壳的固定证据输入；目标与审核附件不进入prompt。"""
        plan = QueryPlan(c['question'], 'local_only', (), (), 'needs_planning',
                         ('FIXED_EVIDENCE_GENERATION',), 'fixed-evidence:v1')
        image_ids = self.image_ids(c)
        groups, images, image_paths, visible = [], [], [], []
        for e in c['evidence']:
            if e['text']:
                groups.append({'evidence_id': e['evidence_id'], 'kind': e['kind'],
                    'text': e['text'], 'sources': e['sources'], 'table_keys': []})
                visible.append(e['evidence_id'])
            for aid in e['asset_ids']:
                if aid in image_ids:
                    if e['text'] or any(i['evidence_id'] == e['evidence_id'] for i in images):
                        raise ValueError('Text and each image require distinct evidence IDs')
                    images.append({'evidence_id': e['evidence_id'], 'asset_id': aid,
                                   'sources': e['sources'], 'required': True})
                    image_paths.append(str(resolve_asset(self.root, self.assets[aid]['path'])))
                    visible.append(e['evidence_id'])
        claims = c['gold']['claims']
        if any(set(claim['evidence_ids']) - set(visible) for claim in claims):
            raise ValueError('Gold cites evidence absent from actual input')
        if any(claim['target'] != 'question' for claim in claims):
            raise ValueError('Offline cases use question target; operation mapping is not inferred')
        findings = [{'target': 'question', 'status': 'supported', 'evidence_ids': visible,
            'quotes': [{'evidence_id': e['evidence_id'], 'quote': e['text']}
                       for e in c['evidence'] if e['evidence_id'] in visible]}]
        task = c.get('model_task', 'generate')
        material = render_material_input(_SYSTEM, asdict(plan), groups, images)
        payload = canonical({'input': material, 'targets': ['question']} if task == 'assess' else
                            {'input': material, 'allowed_findings': findings})
        if task == 'assess':
            state = {'sufficient': 'supported', 'partial': 'partial', 'insufficient': 'missing',
                     'conflict': 'conflict', 'uncertain': 'uncertain'}[c['gold']['answer_status']]
            assessment = c['gold'].get('findings')
            if not assessment:
                raise ValueError('Assessment cases require verified findings')
            if len(assessment) != 1 or assessment[0]['target'] != 'question' or assessment[0]['status'] != state:
                raise ValueError('Assessment target/status differs from gold')
            answer = canonical({'findings': assessment})
        else:
            answer = canonical({'claims': [{k: claim[k] for k in ('target', 'text', 'evidence_ids')} for claim in claims]})
        messages = model_messages(task, payload, tuple(Path(p) for p in image_paths), wire=False)
        record = {'case_id': c['case_id'], 'family_id': c['family_id'], 'split': c['split'],
            'package_hash': self.content_hash, 'input_hash': hashlib.sha256(canonical(messages).encode()).hexdigest(),
            'conditioning': 'fixed_evidence_oracle_support', 'messages': messages, 'answer': answer,
            'image_paths': image_paths, 'evidence_ids': visible, 'gold': c['gold'],
            'task': task, 'question': c['question'], 'facts': c.get('evaluation_facts', []),
            'visible_evidence': {e['evidence_id']: e['text'] or None for e in c['evidence']}}
        if task == 'assess':
            from training.scoring import diagnose
            checked = diagnose(answer, record)
            if not all(checked[k] for k in ('schema_valid', 'citation_ids_valid', 'quote_valid', 'status_exact')):
                raise ValueError('Assessment gold does not match the actual visible evidence')
        return record


def encode_record(record: dict, processor, *, max_length: int, output_reserve: int,
                  supervised: bool = True):
    """真实模板编码；仅assistant目标参与损失，超长及缺像素输入报错。"""
    import torch
    messages = record['messages']
    prompt = processor.apply_chat_template(messages, tokenize=True, return_dict=True,
        return_tensors='pt', add_generation_prompt=True, truncation=False)
    prefix = int(prompt['input_ids'].shape[-1])
    if prefix + output_reserve > max_length:
        raise ValueError(f"Input budget exceeded: {record['case_id']}")
    if record['image_paths'] and ('pixel_values' not in prompt or not prompt['pixel_values'].numel()):
        raise ValueError('Processor did not produce image pixels')
    if not supervised:
        return prompt, {'prompt_tokens': prefix, 'image_count': len(record['image_paths'])}
    full = messages + [{'role': 'assistant', 'content': [{'type': 'text', 'text': record['answer']}]}]
    encoded = processor.apply_chat_template(full, tokenize=True, return_dict=True,
        return_tensors='pt', add_generation_prompt=False, truncation=False)
    ids = encoded['input_ids']
    length = int(ids.shape[-1])
    if length > max_length or length-prefix > output_reserve or length <= prefix:
        raise ValueError('Target exceeds supervised budget')
    if not torch.equal(ids[:, :prefix], prompt['input_ids']):
        raise ValueError('Assistant boundary is not a stable token prefix')
    labels = ids.clone()
    labels[:, :prefix] = -100
    if 'attention_mask' in encoded:
        labels[encoded['attention_mask'] == 0] = -100
    if not int((labels != -100).sum()):
        raise ValueError('No supervised tokens')
    encoded['labels'] = labels
    return encoded, {'prompt_tokens': prefix, 'target_tokens': length-prefix,
                     'total_tokens': length, 'image_count': len(record['image_paths'])}


def export_records(package: CasePackage, split: str, output: Path, *, training: bool) -> dict:
    """导出冻结消息与gold，拒绝覆盖旧产物；不下载模型或执行训练。"""
    cases, skipped = package.select(split, training=training)
    if not cases:
        raise ValueError('No accepted cases satisfy selection')
    records = [package.materialize(c) for c in cases]
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open('x', encoding='utf-8') as handle:
        for record in records:
            handle.write(canonical(record) + '\n')
    report = {'package_hash': package.content_hash, 'split': split, 'training': training,
              'records': len(records), 'images': sum(bool(r['image_paths']) for r in records),
              'skipped': skipped, 'output_hash': digest_file(output)}
    output.with_suffix('.manifest.json').write_text(canonical(report), encoding='utf-8')
    return report


def main():
    """校验数据包或导出指定分区；--training启用严格训练准入。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('package', type=Path)
    parser.add_argument('--split')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--training', action='store_true')
    args = parser.parse_args()
    package = CasePackage(args.package)
    if bool(args.split) != bool(args.output):
        parser.error('--split and --output must be supplied together')
    report = export_records(package, args.split, args.output, training=args.training) if args.split else {
        'package_hash': package.content_hash, 'cases': len(package.cases), 'assets': len(package.assets),
        'reviews': dict(Counter(c['review']['status'] for c in package.cases))}
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()

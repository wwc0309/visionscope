"""判断最终材料能够支持的回答范围。

接收实际材料集合，按逐操作支持状态给出可答、部分、缺证、冲突或
不确定的判定。技术失败与材料缺证分别处理，判定绑定材料版本。
"""

from visionscope.answering.context import validate_bundle
from visionscope.domain.context import EvidenceBundle, EvidenceDecision
from visionscope.domain.querying import SemanticAssessment
from dataclasses import replace


class EvidencePolicy:
    """提供工具证据的规则判断，自由文本与图像含义另由语义评估处理。"""

    def assess(self, bundle: EvidenceBundle) -> EvidenceDecision:
        """汇总已装入材料的逐操作状态，不以检索相似度证明事实。

        Args:
            bundle: 经过准备的精确输入清单，包含全部操作支持与预算。

        Returns:
            绑定该材料身份、版本和摘要的规则判定及各状态操作索引。

        Raises:
            ValueError: 材料清单、引用、版本或声明预算不一致。
        """
        validate_bundle(bundle)
        buckets = {
            status: tuple(item.operation_index for item in bundle.supports if item.status == status)
            for status in ("supported", "missing", "conflict", "uncertain")
        }
        reasons = list(dict.fromkeys(item.reason for item in bundle.supports if item.status != "supported"))
        if bundle.missing_required_images:
            reasons.append("required_visual_evidence_missing")
        if bundle.plan.status != "ready":
            status = "uncertain"
            reasons.extend(bundle.plan.issues or ("plan_requires_semantic_assessment",))
        elif buckets["conflict"]:
            status = "conflict"
        elif buckets["supported"]:
            incomplete = buckets["missing"] or buckets["uncertain"] or bundle.missing_required_images
            status = "partial" if incomplete else "sufficient"
        elif buckets["uncertain"] or bundle.images or any(group.kind in {"document", "web"} for group in bundle.groups):
            status = "uncertain"
            if bundle.images or any(group.kind in {"document", "web"} for group in bundle.groups):
                reasons.append("semantic_assessment_required")
        else:
            status = "insufficient"
        return EvidenceDecision(
            bundle.bundle_id, bundle.revision, bundle.content_hash, status,
            buckets["supported"], buckets["missing"], buckets["conflict"], buckets["uncertain"],
            tuple(dict.fromkeys(reasons)),
        )


def validate_decision(decision: EvidenceDecision, bundle: EvidenceBundle) -> None:
    """拒绝与当前规则判断不符的结论，材料变化后必须重新评估。"""
    expected = (merge_assessment(bundle, decision.semantic) if decision.semantic
                else EvidencePolicy().assess(bundle))
    if decision != expected:
        raise ValueError("Evidence decision differs from the current material assessment")


def semantic_targets(bundle: EvidenceBundle) -> tuple[str, ...]:
    """开放问题或无规范表工具结果的查值可评估，明确工具阻断不可升级。"""
    if bundle.plan.status == 'needs_clarification':
        return ()
    if not bundle.plan.operations:
        return () if bundle.missing_required_images else ('question',)
    has_web = bundle.plan.source_mode == 'web_allowed' and any(g.kind == 'web' for g in bundle.groups)
    return tuple(f'operation_{index}' for index, operation in enumerate(bundle.plan.operations)
        if operation.operation == 'lookup' and (bundle.supports[index].reason == 'no_verified_tool_evidence'
            or (has_web and bundle.supports[index].reason == 'TOOL_INPUT_MISSING')))


def merge_assessment(bundle: EvidenceBundle, assessment: SemanticAssessment) -> EvidenceDecision:
    """校验模型引用/原文片段后合并语义判断，保留明确规则约束。

    原文精确片段与图片身份检查不能证明语义正确；回答生成后仍要做
    主张核对，真实语义效果通过独立评测衡量。
    """
    base = EvidencePolicy().assess(bundle)
    if ((assessment.bundle_id, assessment.revision, assessment.content_hash)
            != (bundle.bundle_id, bundle.revision, bundle.content_hash) or not assessment.model_profile):
        raise ValueError('Semantic assessment belongs to another material version')
    targets = semantic_targets(bundle)
    if len(assessment.findings) != len(targets) or {f.target for f in assessment.findings} != set(targets):
        raise ValueError('Semantic assessment must cover only eligible targets')
    text = {g.evidence_id: g for g in bundle.groups if g.kind in {'document', 'web'}}
    images = {i.evidence_id: i for i in bundle.images}
    for finding in assessment.findings:
        if (finding.status not in {'supported', 'partial', 'missing', 'conflict', 'uncertain'}
                or len(set(finding.evidence_ids)) != len(finding.evidence_ids)
                or set(finding.evidence_ids) - (text.keys() | images.keys())
                or (finding.status in {'supported', 'partial', 'conflict'} and not finding.evidence_ids)
                or not isinstance(finding.missing, tuple)
                or any(not isinstance(x, str) or not x.strip() for x in finding.missing)
                or (finding.status == 'partial' and (finding.target != 'question' or not finding.missing))
                or (finding.status != 'partial' and finding.missing)):
            raise ValueError('Invalid semantic support or evidence identity')
        if finding.target.startswith('operation_'):
            index = int(finding.target[10:])
            if bundle.supports[index].reason == 'TOOL_INPUT_MISSING' and any(
                    identity not in text or text[identity].kind != 'web' for identity in finding.evidence_ids):
                raise ValueError('A missing local lookup may only use explicitly separate web evidence')
        quoted = set()
        for quote in finding.quotes:
            if quote.evidence_id not in finding.evidence_ids:
                raise ValueError('Quote is outside the finding references')
            if quote.evidence_id in text:
                if not quote.quote.strip() or quote.quote not in text[quote.evidence_id].text or len(quote.quote) > 2000:
                    raise ValueError('Quote differs from visible evidence')
            elif quote.quote:
                raise ValueError('An image reference must not invent an OCR quote')
            quoted.add(quote.evidence_id)
        if finding.status in {'supported', 'partial', 'conflict'} and quoted != set(finding.evidence_ids):
            raise ValueError('Every supported reference needs a visible quote or image identity')
    states = {index: item.status for index, item in enumerate(bundle.supports)}
    for finding in assessment.findings:
        if finding.target.startswith('operation_'):
            states[int(finding.target[10:])] = finding.status
    buckets = {status: tuple(i for i, state in states.items() if state == status)
               for status in ('supported', 'missing', 'conflict', 'uncertain')}
    if targets == ('question',):
        status = {'supported': 'sufficient', 'partial': 'partial', 'missing': 'insufficient', 'conflict': 'conflict',
                  'uncertain': 'uncertain'}[assessment.findings[0].status]
        if status == 'sufficient' and bundle.missing_required_images:
            status = 'partial'
    elif buckets['conflict']:
        status = 'conflict'
    elif buckets['supported']:
        status = 'partial' if buckets['missing'] or buckets['uncertain'] or bundle.missing_required_images else 'sufficient'
    else:
        status = 'uncertain' if buckets['uncertain'] else 'insufficient'
    return replace(base, status=status, supported_operations=buckets['supported'], missing_operations=buckets['missing'],
        conflict_operations=buckets['conflict'], uncertain_operations=buckets['uncertain'], semantic=assessment)

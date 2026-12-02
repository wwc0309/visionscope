"""核对回答主张的来源身份与可检查依据。

接收候选答案、最终材料及计算证据，输出核查结果。
引用身份合法与语义支持分别判断，派生数值核对操作数和公式。"""

import json
from visionscope.answering.policy import validate_decision
from visionscope.domain.responses import AnswerClaim, AnswerReference


def requirement_label(plan, identity: str) -> str:
    """按原问题对象/时期/指标组织标签，不从生成文本猜数值归属。"""
    item = next(r for r in plan.requirements if r.requirement_id == identity)
    return ''.join(m.text for m in (item.period, item.subject) if m) + '的' + item.metric.text


def tool_claims(bundle, decision) -> tuple[AnswerClaim, ...]:
    """从实际入选的工具组格式化结果或冲突，不调用语言模型。"""
    validate_decision(decision, bundle)
    groups = {group.evidence_id: group for group in bundle.groups}
    claims = []
    names = {'sum': '合计', 'average': '算术平均值', 'min': '最小值', 'max': '最大值',
             'growth_rate': '增长率', 'decrease_rate': '下降率', 'percentage_points': '百分点变化'}
    for index in (*decision.supported_operations, *decision.conflict_operations):
        support = bundle.supports[index]
        if not support.evidence_ids:
            continue
        group = groups[support.evidence_ids[0]]
        if group.kind not in {'calculation', 'tool_issue'}:
            continue
        value = json.loads(group.text)
        operation = bundle.plan.operations[index]
        labels = [requirement_label(bundle.plan, identity) for identity in operation.operand_ids]
        if index in decision.conflict_operations:
            values = '；'.join(dict.fromkeys(f"{item['raw']} {item['unit'] or ''}".strip() for item in value['inputs']))
            text, kind = f"{'、'.join(labels)}存在来源冲突：{values}。", 'conflict'
        else:
            if operation.operation == 'difference':
                label = ' − '.join(labels)
            elif operation.operation == 'ratio':
                label = ' / '.join(labels)
            elif operation.operation == 'lookup':
                label = labels[0]
            else:
                label = '、'.join(labels) + '的' + names[operation.operation]
            text = f"{label}：{value['value']} {value['unit'] or ''}。"
            kind = 'calculation'
        claims.append(AnswerClaim(f'claim_tool_{index}', f'operation_{index}', text,
                                  support.evidence_ids, kind))
    return tuple(claims)


def allowed_findings(bundle, decision) -> dict:
    """只开放模型评估已支持的目标与证据，工具事实另走确定性格式化。"""
    validate_decision(decision, bundle)
    return {finding.target: finding for finding in decision.semantic.findings
            if finding.status in {'supported', 'partial'}} if decision.semantic else {}


def validate_claims(claims, bundle, decision) -> None:
    """校验目标/来源归属、计算精确格式与逐字摘录，模型语义另行核对。"""
    validate_decision(decision, bundle)
    evidence = {item.evidence_id: item for item in (*bundle.groups, *bundle.images)}
    allowed = allowed_findings(bundle, decision)
    deterministic = {item.claim_id: item for item in tool_claims(bundle, decision)}
    identities = set()
    for claim in claims:
        if (not claim.claim_id or claim.claim_id in identities or not claim.text.strip() or len(claim.text) > 4000
                or not claim.evidence_ids or len(set(claim.evidence_ids)) != len(claim.evidence_ids)
                or set(claim.evidence_ids) - evidence.keys()):
            raise ValueError('Invalid claim or citation identity')
        identities.add(claim.claim_id)
        if claim.kind in {'calculation', 'conflict'}:
            if deterministic.get(claim.claim_id) != claim:
                raise ValueError('Calculation claim differs from verified tool evidence')
        elif claim.kind in {'model', 'extractive'}:
            finding = allowed.get(claim.target)
            if finding is None or set(claim.evidence_ids) - set(finding.evidence_ids):
                raise ValueError('Claim exceeds approved semantic support')
            if claim.kind == 'extractive' and not any(
                    quote.quote and claim.text == quote.quote and claim.evidence_ids == (quote.evidence_id,)
                    for quote in finding.quotes):
                raise ValueError('Extractive claim is not an exact approved quote')
        elif claim.kind == 'conflict_quote':
            finding = next((item for item in decision.semantic.findings
                            if item.target == claim.target and item.status == 'conflict'), None) if decision.semantic else None
            if finding is None or not any(quote.quote and claim.text == quote.quote
                    and claim.evidence_ids == (quote.evidence_id,) for quote in finding.quotes):
                raise ValueError('Conflict quote is not an exact conflicting source')
        else:
            raise ValueError('Unknown claim checking path')


def answer_references(claims, bundle) -> tuple[AnswerReference, ...]:
    """只输出实际被结论使用的来源，保留文档/网页/用户附图类型。"""
    evidence = {item.evidence_id: item for item in (*bundle.groups, *bundle.images)}
    return tuple(AnswerReference(identity, evidence[identity].sources)
                 for identity in dict.fromkeys(ref for claim in claims for ref in claim.evidence_ids))

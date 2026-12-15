"""依据已判定的材料生成或格式化统一回答。

接收问题、最终材料和充分性判定，输出候选答案及逐项引用。
调用注入的模型接口，不自行搜索或变更知识库。"""

from dataclasses import asdict
import json

from visionscope.answering.citations import (
    allowed_findings, answer_references, requirement_label, tool_claims, validate_claims,
)
from visionscope.answering.policy import validate_decision
from visionscope.domain.querying import QueryFault
from visionscope.domain.responses import AnswerClaim, AnswerResponse
from visionscope.infrastructure.chat_model import read_model_json


class AnswerComposer:
    """统一格式化计算、生成语义结论并核对引用，失败回退已核实摘录。"""

    def __init__(self, model=None):
        """注入可选生成/核对端口，确定性表格回答无需模型请求。"""
        self._model = model

    def _semantic_claims(self, bundle, decision, *, control):
        """生成后单独核对支持，未通过者不进入答案；额度不足保留原文摘录。"""
        findings = allowed_findings(bundle, decision)
        if not findings:
            return ()
        extracted = tuple(AnswerClaim(f'claim_quote_{index}', finding.target, quote.quote,
            (quote.evidence_id,), 'extractive') for index, (finding, quote) in enumerate(
                (finding, quote) for finding in findings.values() for quote in finding.quotes if quote.quote))
        if self._model is None:
            return extracted
        if not control.can_call('model'):
            control.warnings.append('CLAIM_GENERATION_BUDGET_EXHAUSTED')
            return extracted
        assets = tuple(image.asset_id for image in bundle.images)
        try:
            reply = self._model.complete('generate', json.dumps({'input': bundle.input_text,
                'allowed_findings': [asdict(item) for item in findings.values()]}, ensure_ascii=False),
                assets, control=control, budget=bundle.budget)
            value = read_model_json(reply)
            if set(value) != {'claims'} or not isinstance(value['claims'], list) or len(value['claims']) > 16:
                raise ValueError('Invalid generated claims')
            claims = []
            for index, item in enumerate(value['claims']):
                if (not isinstance(item, dict) or set(item) != {'target', 'text', 'evidence_ids'}
                        or not isinstance(item['target'], str) or not isinstance(item['text'], str)
                        or not isinstance(item['evidence_ids'], list)
                        or any(not isinstance(identity, str) for identity in item['evidence_ids'])):
                    raise ValueError('Invalid claim fields')
                claims.append(AnswerClaim(f'claim_model_{index}', item['target'], item['text'],
                                         tuple(item['evidence_ids']), 'model'))
            validate_claims(tuple(claims), bundle, decision)
            if not claims or not control.can_call('model'):
                control.warnings.append('CLAIM_VERIFICATION_UNAVAILABLE')
                return extracted
            checked = read_model_json(self._model.complete('verify', json.dumps({
                'input': bundle.input_text, 'claims': [asdict(item) for item in claims],
            }, ensure_ascii=False), assets, control=control, budget=bundle.budget))
            accepted = checked.get('supported_claim_ids')
            if (set(checked) != {'supported_claim_ids'} or not isinstance(accepted, list)
                    or any(not isinstance(identity, str) for identity in accepted)
                    or len(set(accepted)) != len(accepted) or set(accepted) - {item.claim_id for item in claims}):
                raise ValueError('Invalid claim verification')
            approved = tuple(item for item in claims if item.claim_id in accepted)
            rejected_targets = {item.target for item in claims} - {item.target for item in approved}
            if len(approved) != len(claims):
                control.warnings.append('UNSUPPORTED_CLAIMS_REMOVED')
            return approved + tuple(item for item in extracted if item.target in rejected_targets)
        except (QueryFault, ValueError) as error:
            if isinstance(error, QueryFault) and error.code in {'QUERY_CANCELLED', 'QUERY_TIMEOUT'}:
                raise
            control.warnings.append(error.code if isinstance(error, QueryFault) else 'MODEL_CLAIMS_INVALID')
            return extracted

    def respond(self, query_id: str, bundle, decision, *, control) -> AnswerResponse:
        """输出受支持结论、实际引用和明确缺项，回答覆盖不足时同步降级状态。"""
        validate_decision(decision, bundle)
        conflict_quotes = tuple(AnswerClaim(f'claim_conflict_{index}', finding.target, quote.quote,
            (quote.evidence_id,), 'conflict_quote') for index, (finding, quote) in enumerate(
                (finding, quote) for finding in (decision.semantic.findings if decision.semantic else ())
                if finding.status == 'conflict' for quote in finding.quotes if quote.quote))
        claims = tool_claims(bundle, decision) + conflict_quotes + self._semantic_claims(bundle, decision, control=control)
        validate_claims(claims, bundle, decision)
        covered = {item.target for item in claims if item.kind not in {'conflict', 'conflict_quote'}}
        missing, conflicts = [], []
        for index, operation in enumerate(bundle.plan.operations):
            label = '、'.join(requirement_label(bundle.plan, identity) for identity in operation.operand_ids)
            if index in decision.conflict_operations:
                conflicts.append(label)
            elif f'operation_{index}' not in covered:
                missing.append(label)
        if not bundle.plan.operations and 'question' not in covered:
            missing.append('问题所需的可核实结论')
        if bundle.missing_required_images:
            missing.append('必要图片证据')
        if decision.semantic:
            missing.extend(item for finding in decision.semantic.findings for item in finding.missing)
            for finding in decision.semantic.findings:
                if finding.status != 'conflict':
                    continue
                if finding.target.startswith('operation_'):
                    operation = bundle.plan.operations[int(finding.target[10:])]
                    conflicts.append('、'.join(requirement_label(bundle.plan, identity) for identity in operation.operand_ids))
                else:
                    conflicts.append('回答所需材料存在互相矛盾的表述')
        status = decision.status
        if status in {'sufficient', 'partial'}:
            status = ('partial' if missing else 'sufficient') if covered else 'uncertain'
        def format_claim(item):
            refs = ', '.join(item.evidence_ids)
            return f'{item.text.rstrip()}\n\n[{refs}]' if item.text.rstrip().endswith('|') else f'{item.text} [{refs}]'

        text = '\n'.join(format_claim(item) for item in claims)
        if conflicts:
            text += ('\n' if text else '') + '资料存在未解决的冲突，不能据此选择唯一结论。'
        if missing:
            text += ('\n' if text else '') + '尚未获得可靠支持：' + '；'.join(missing) + '。'
        if bundle.plan.status == 'needs_clarification':
            text += '\n请进一步明确问题中的对象、时期或比较范围。'
        return AnswerResponse(query_id, 'degraded' if control.warnings else 'ok', status,
            text or '当前材料不足以形成可靠回答。', claims, answer_references(claims, bundle),
            tuple(missing), tuple(dict.fromkeys(conflicts)), tuple(dict.fromkeys(control.warnings)),
            bundle.bundle_id, bundle.revision)

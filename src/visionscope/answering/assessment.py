"""对实际材料执行受限语义评估，工具规则保持优先。

模型只能报告允许目标的支持与具体来源，不能修改快照、工具结果或
自行搜索。输出按固定类型恢复并校验片段，格式错误交应用层降级。
"""

import json
from visionscope.answering.policy import EvidencePolicy, merge_assessment, semantic_targets
from visionscope.domain.querying import SemanticAssessment, QueryFault
from visionscope.infrastructure.chat_model import read_model_json
from visionscope.infrastructure.prepared_codec import decode_record


class SemanticAssessor:
    """复用注入模型评估开放文字/图意及非表格查值，不覆盖规则事实。"""

    def __init__(self, model):
        """注入共享模型端口，调用额度由query control提供。"""
        self._model = model

    def assess(self, bundle, *, control):
        """读取同一实际bundle，返回引用校验后的EvidenceDecision。"""
        targets = semantic_targets(bundle)
        base = EvidencePolicy().assess(bundle)
        if not targets or not (bundle.groups or bundle.images):
            return base
        reply = self._model.complete('assess', json.dumps({'input': bundle.input_text, 'targets': targets},
            ensure_ascii=False), tuple(image.asset_id for image in bundle.images), control=control, budget=bundle.budget)
        value = read_model_json(reply)
        if set(value) != {'findings'}:
            raise QueryFault('MODEL_OUTPUT_INVALID', '证据评估字段不符合契约。')
        try:
            # Older base-model replies may omit the additive missing field.
            if isinstance(value['findings'], list):
                for finding in value['findings']:
                    if isinstance(finding, dict):
                        finding.setdefault('missing', [])
            record = decode_record(json.dumps({
                'bundle_id': bundle.bundle_id, 'revision': bundle.revision, 'content_hash': bundle.content_hash,
                'findings': value['findings'], 'model_profile': reply.model_profile,
            }, ensure_ascii=False), SemanticAssessment)
            return merge_assessment(bundle, record)
        except ValueError:
            raise QueryFault('MODEL_EVIDENCE_INVALID', '证据评估引用或片段不符合实际材料。') from None

"""问题需求与受限操作计划，选择条件来自问题而非模型臆测。

ready仅表示计划结构明确，不表示证据存在或可计算。数据值、
来源绑定和单位可比性由后续工具及证据判断检查。
"""

from dataclasses import dataclass
from typing import Tuple


@dataclass(frozen=True)
class TextMention:
    """问题中的原始文字及0基左闭右开字符位置。"""

    text: str
    start: int
    end: int


@dataclass(frozen=True)
class EvidenceRequirement:
    """待核实的对象/指标/时期条件，不包含假定操作数。"""

    requirement_id: str
    subject: TextMention | None
    metric: TextMention
    canonical_metric: str
    period: TextMention | None = None
    requested_unit: TextMention | None = None


@dataclass(frozen=True)
class PlannedOperation:
    """受限操作及有序输入；selected为列出集合，table要求整表覆盖。"""

    operation: str
    operand_ids: Tuple[str, ...]
    collection_scope: str = "selected"
    result_unit: str | None = None


@dataclass(frozen=True)
class QueryPlan:
    """问题的需求交付，保留原问法、来源模式与解析状态。"""

    question: str
    source_mode: str
    requirements: Tuple[EvidenceRequirement, ...]
    operations: Tuple[PlannedOperation, ...]
    status: str
    issues: Tuple[str, ...]
    planner_profile: str


def validate_query_plan(plan: QueryPlan) -> None:
    """校验问题文字引用、操作白名单、输入顺序及状态一致性。"""
    if (not isinstance(plan.question, str) or not plan.question.strip()
            or plan.source_mode not in {"local_only", "web_allowed"}
            or plan.status not in {"ready", "needs_planning", "needs_clarification"}
            or not plan.planner_profile):
        raise ValueError("Invalid query plan metadata")
    requirements = {r.requirement_id: r for r in plan.requirements}
    if len(requirements) != len(plan.requirements) or any(not k for k in requirements):
        raise ValueError("Requirement identities must be unique")
    for requirement in plan.requirements:
        if not requirement.canonical_metric or (requirement.subject is None and requirement.period is None):
            raise ValueError("A requirement needs a metric and an explicit target")
        for mention in (requirement.subject, requirement.metric, requirement.period, requirement.requested_unit):
            if mention is None:
                continue
            if (type(mention.start) is not int or type(mention.end) is not int
                    or not 0 <= mention.start < mention.end <= len(plan.question)
                    or plan.question[mention.start:mention.end] != mention.text or not mention.text.strip()):
                raise ValueError("Selector mention must match the original question")
    for operation in plan.operations:
        if (operation.operation not in {"lookup", "difference", "sum", "average", "min", "max", "ratio", "growth_rate", "decrease_rate", "percentage_points"} or not isinstance(operation.operand_ids, tuple)
                or any(k not in requirements for k in operation.operand_ids)
                or len(set(operation.operand_ids)) != len(operation.operand_ids)
                or not operation.operand_ids
                or (operation.operation == "lookup" and len(operation.operand_ids) != 1)
                or (operation.operation in {"difference","ratio","growth_rate","decrease_rate","percentage_points"} and len(operation.operand_ids) != 2)
                or (operation.result_unit is not None and operation.result_unit not in
                    ({"1","倍","%"} if operation.operation == "ratio" else {"%"} if operation.operation in {"growth_rate","decrease_rate"}
                     else {"百分点"} if operation.operation == "percentage_points" else set()))
                or operation.collection_scope not in {"selected", "table"}
                or (operation.collection_scope == "table" and operation.operation not in {"sum", "average", "min", "max"})):
            raise ValueError("Unsupported operation or invalid operand requirements")
    used = {k for operation in plan.operations for k in operation.operand_ids}
    if used != set(requirements) or (plan.status == "ready" and (not plan.operations or plan.issues)):
        raise ValueError("Plan requirements and status must agree with operations")

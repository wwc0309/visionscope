"""表格选择与有限计算的可追溯交付，不直接产生用户答案。"""

from dataclasses import dataclass
from typing import Tuple

from visionscope.domain.tables import CellRecord


@dataclass(frozen=True)
class TableRef:
    """快照内明确的表格身份，不接收任意路径或SQL。"""

    build_id: str
    table_id: str


@dataclass(frozen=True)
class RequirementBinding:
    """显式将一项需求限定到候选表，仍须按实际标签唯一选格。"""

    requirement_id: str
    table: TableRef


@dataclass(frozen=True)
class ResolvedCell:
    """需求命中的原格、规范数值/单位及局部检查问题。"""

    requirement_id: str
    doc_id: str
    build_id: str
    table_id: str
    cell: CellRecord
    value: str | None
    unit: str | None
    issues: Tuple[str, ...]


@dataclass(frozen=True)
class OperandResolution:
    """需求选择状态：ok/missing/ambiguous/conflict/review。"""

    requirement_id: str
    status: str
    matches: Tuple[ResolvedCell, ...]


@dataclass(frozen=True)
class ValueConversion:
    """原值/原单位到计算使用值/单位的显式换算记录。"""

    requirement_id: str
    source_value: str
    source_unit: str | None
    value: str
    unit: str | None


@dataclass(frozen=True)
class CalculationEvidence:
    """单次查值/差额结果；失败时保留操作数和明确原因。"""

    operation: str
    operand_ids: Tuple[str, ...]
    status: str
    value: str | None
    unit: str | None
    operands: Tuple[ResolvedCell, ...]
    conversions: Tuple[ValueConversion, ...]
    formula: str | None
    missing: Tuple[str, ...]
    conflicts: Tuple[str, ...]
    error_code: str | None
    collection_scope: str = "selected"
    rounding: str | None = None
    extreme_operand_ids: Tuple[str, ...] = ()


@dataclass(frozen=True)
class TableToolResult:
    """绑定快照的选择与计算证据，供公共回答流程决定作答范围。"""

    snapshot_id: str
    resolutions: Tuple[OperandResolution, ...]
    calculations: Tuple[CalculationEvidence, ...]
    issues: Tuple[str, ...] = ()
    bindings: Tuple[RequirementBinding, ...] = ()
    table_refs: Tuple[TableRef, ...] = ()
    decimal_places: int = 6

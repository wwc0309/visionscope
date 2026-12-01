"""对明确选择的表格数据执行受约束运算。

接收操作、字段条件和同一快照内的表格，返回结果及操作数来源。
运算前核对格值、单位和口径，不执行模型生成的任意代码或SQL。
提供查值、差额、集合、比例/增减率与百分点变化的固定操作。
跨表必须显式绑定需求并通过实际口径检查。
"""

import re
import unicodedata
from decimal import Decimal, InvalidOperation, localcontext, ROUND_HALF_EVEN
from typing import Tuple

from visionscope.domain.calculations import (
    CalculationEvidence, OperandResolution, ResolvedCell, TableRef, TableToolResult, ValueConversion, RequirementBinding,
)
from visionscope.domain.planning import EvidenceRequirement, QueryPlan, validate_query_plan
from visionscope.domain.knowledge import KnowledgeSnapshot
from visionscope.domain.tables import TableRecord, CellRecord
from visionscope.ingestion.table_values import normalize_table_value
from visionscope.knowledge.snapshots import SnapshotReader


_UNITS = {"g": ("mass", "1"), "克": ("mass", "1"), "kg": ("mass", "1000"),
          "千克": ("mass", "1000"), "公斤": ("mass", "1000"),
          "W": ("power", "1"), "瓦": ("power", "1"), "kW": ("power", "1000"),
          "元": ("yuan", "1"), "万元": ("yuan", "10000"), "亿元": ("yuan", "100000000")}
_ALIASES = {"营收": "营业收入", "weight": "重量", "power": "功率", "voltage": "电压"}
_QUARTER = re.compile(r"(?:(?P<year>\d{4})年)?第(?P<quarter>[一二三四1234])季度$")


def _norm(text: str) -> str:
    """仅规范标签空白/宽度/大小写，不做金额或口径推断。"""
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _metric(text: str) -> str:
    """移除明确单位后缀并使用声明别名，不子串匹配累计等限定词。"""
    text = text.strip()
    for unit in sorted((*_UNITS, "%"), key=len, reverse=True):
        text = re.sub(r"[（(]\s*" + re.escape(unit) + r"\s*[）)]$", "", text, flags=re.I).strip()
    label = _norm(text)
    return _ALIASES.get(label, label)


def _period_match(wanted: str, label: str) -> bool:
    """季度可省略年份但不擅自选年，多个实际命中交歧义处理。"""
    if _norm(wanted) == _norm(label):
        return True
    w, actual = _QUARTER.fullmatch(wanted.strip()), _QUARTER.fullmatch(label.strip())
    if not w or not actual:
        return False
    quarter = lambda v: v.translate(str.maketrans("一二三四", "1234"))
    return (quarter(w["quarter"]) == quarter(actual["quarter"])
            and (w["year"] is None or w["year"] == actual["year"]))


def _matches(requirement: EvidenceRequirement, table: TableRecord, cell: CellRecord) -> bool:
    """按独立标签匹配指标/对象/时期，不按数字相似度或首表猜测。"""
    if cell.role != "data" or not any(_metric(h) == _metric(requirement.canonical_metric) for h in cell.header_path):
        return False
    labels = tuple(x for x in (cell.row_key, *cell.header_path, table.title) if x)
    parts = tuple(part for label in labels for part in re.split(r"[\s,，;；|>]+", label) if part)
    if requirement.subject and not any(_norm(requirement.subject.text) == _norm(p) for p in (*labels, *parts)):
        return False
    if requirement.period and not any(_period_match(requirement.period.text, p) for p in (*labels, *parts)):
        return False
    return True


def _resolve(requirement: EvidenceRequirement, table: TableRecord, cell: CellRecord) -> ResolvedCell:
    """检查唯一物理格的来源、选择状态和规范值，不将空白转0。"""
    issues = list(cell.issues)
    if table.schema_status not in {"explicit", "heuristic"} or table.parse_status not in {"parsed", "partial"}:
        issues.append("TABLE_SCHEMA_UNRESOLVED")
    if cell.rowspan != 1 or cell.colspan != 1:
        issues.append("MERGED_DATA_CELL_REQUIRES_ALIGNMENT")
    if not 0 <= cell.col_index < len(table.header_paths) or cell.header_path != table.header_paths[cell.col_index]:
        issues.append("CELL_HEADER_MISMATCH")
    if cell.row_key is not None:
        keys = [k for k in table.cells if k.role == "row_key" and k.col_index == table.row_key_column
                and k.row_index <= cell.row_index < k.row_index + k.rowspan]
        if (len(keys) != 1 or keys[0].issues or keys[0].selection.status not in {"agreed", "native_only", "ocr_only"}
                or keys[0].selection.selected_text is None or _norm(keys[0].selection.selected_text) != _norm(cell.row_key)):
            issues.append("CELL_ROW_KEY_MISMATCH")
    if (cell.selection.status not in {"agreed", "native_only", "ocr_only"}
            or cell.selection.selected_text is None or cell.value_status != "value"):
        issues.append("CELL_VALUE_NOT_VERIFIED")
    if not cell.source_refs or any((r.doc_id,r.build_id,r.table_id,r.cell_id) !=
            (table.doc_id,table.build_id,table.table_id,cell.cell_id) for r in cell.source_refs):
        issues.append("CELL_SOURCE_MISMATCH")
    if cell.unit is not None and cell.declared_unit is not None and cell.unit != cell.declared_unit:
        issues.append("CELL_UNIT_CONFLICT")
    value = None
    try:
        if cell.normalized_value is None or len(cell.normalized_value) > 512:
            raise ValueError("Missing or unbounded numeric value")
        numeric = Decimal(cell.normalized_value)
        if not numeric.is_finite() or abs(numeric.adjusted()) > 1000:
            raise ValueError("Unsupported number")
        parsed, parsed_unit, status = normalize_table_value(cell.selection.selected_text or "", cell.declared_unit or cell.unit)
        if status != "value" or Decimal(parsed) != numeric or parsed_unit != cell.unit:
            issues.append("NORMALIZED_VALUE_MISMATCH")
        value = str(numeric)
    except (ValueError, TypeError, InvalidOperation):
        issues.append("NUMERIC_VALUE_MISSING_OR_INVALID")
    return ResolvedCell(requirement.requirement_id, table.doc_id, table.build_id, table.table_id,
                        cell, value, cell.unit, tuple(dict.fromkeys(issues)))


def _number(value: Decimal) -> str:
    """输出不使用科学计数法的十进制值，去除无意义小数零。"""
    result = format(value, "f")
    result = result.rstrip("0").rstrip(".") if "." in result else result
    return "0" if value == 0 else result


def _basis(cell: CellRecord, requirements: tuple) -> tuple:
    """保留未被选择条件解释的表头/行限定词，防止净重/毛重等混算。"""
    def selected(label):
        return any((r.subject and _norm(r.subject.text) == _norm(label))
                   or (r.period and _period_match(r.period.text, label)) for r in requirements)
    headers = tuple(_metric(h) for h in cell.header_path if not selected(h))
    row = tuple(_norm(p) for p in re.split(r"[\s,，;；|>]+", cell.row_key or "") if p and not selected(p))
    years = tuple(sorted(set(re.findall(r"(?:19|20)\d{2}(?=年)", " ".join((cell.row_key or "", *cell.header_path))))))
    if all(r.period and re.search(r"\d{4}年", r.period.text) for r in requirements):
        years = ()
    return headers, row, years


def _convert(operand: ResolvedCell, unit: str | None) -> ValueConversion:
    """按固定同维度倍率换算，未知不同单位明确拒绝。"""
    value = Decimal(operand.value)
    if operand.unit != unit:
        source, target = _UNITS.get(operand.unit), _UNITS.get(unit)
        if source is None or target is None or source[0] != target[0]:
            raise ValueError("UNIT_MISMATCH")
        value = value * Decimal(source[1]) / Decimal(target[1])
    return ValueConversion(operand.requirement_id, operand.value, operand.unit, _number(value), unit)


def _title_basis(table: TableRecord, requirements: tuple, *, include_metric: bool = False) -> str:
    """移除问题明确对象/时期后保留表名限定词，不推断语义等价。"""
    title = _norm(table.title or "")
    for requirement in requirements:
        for mention in (requirement.subject, requirement.period):
            if mention:
                title = title.replace(_norm(mention.text), "")
        if include_metric:
            title = title.replace(_norm(requirement.metric.text), "").replace(_norm(requirement.canonical_metric), "")
    return "".join(title.split())


def _operation_guard(operation, operands, requirements, tables, bindings) -> str | None:
    """核对物理格唯一性、跨表明确绑定、比较口径及集合完整性。"""
    if operation.operation == "lookup":
        return None
    if len({(m.build_id,m.table_id,m.cell.cell_id) for m in operands}) != len(operands):
        return "DUPLICATE_OPERAND_CELL"
    refs = {(m.build_id,m.table_id) for m in operands}
    selected_tables = [tables[key] for key in sorted(refs)]
    if len(refs) > 1:
        if any(m.requirement_id not in bindings or bindings[m.requirement_id] != TableRef(m.build_id,m.table_id) for m in operands):
            return "CROSS_TABLE_ALIGNMENT_REQUIRED"
        context = {(_title_basis(t,requirements,include_metric=operation.operation == "ratio"), tuple(_norm(n) for n in t.unit_notes)) for t in selected_tables}
        if len(context) != 1:
            return "CROSS_TABLE_BASIS_MISMATCH"
    bases = [_basis(m.cell, requirements) for m in operands]
    if operation.operation == "ratio":
        # 不同指标的比率只允许相同明确目标/时期，不能将年份错位的数相除。
        if len({_metric(r.canonical_metric) for r in requirements}) > 1:
            targets = {( _norm(r.subject.text) if r.subject else None, _norm(r.period.text) if r.period else None) for r in requirements}
            if len(targets) != 1:
                return "RATIO_TARGET_MISMATCH"
        bases = [(tuple(h for h in basis[0] if h != _metric(r.canonical_metric)),basis[1],basis[2])
                 for basis,r in zip(bases,requirements)]
    if len(set(bases)) != 1:
        return "COMPARISON_BASIS_MISMATCH"
    if any(m.unit is None for m in operands):
        return "UNIT_OR_RATE_BASIS_REQUIRED"
    if operation.operation == "percentage_points":
        if any(m.unit != "%" for m in operands):
            return "PERCENTAGE_POINT_INPUT_REQUIRED"
    elif any(m.unit == "%" for m in operands) and operation.operation in {"difference","sum"}:
        return "RATE_DIFFERENCE_REQUIRES_POINTS" if operation.operation == "difference" else "RATE_SUM_REQUIRES_POLICY"
    if operation.operation in {"sum","average","min","max"}:
        if any(re.search(r"合计|总计|小计", m.cell.row_key or "")
               or _norm(m.cell.row_key or "") in {"total","subtotal","grand total"} for m in operands):
            return "TOTAL_ROW_REQUIRES_EXPLICIT_POLICY"
        if operation.collection_scope == "table":
            if len(refs) != 1 or selected_tables[0].completeness != "complete":
                return "TABLE_COLLECTION_INCOMPLETE"
            table = selected_tables[0]
            metrics = {_metric(r.canonical_metric) for r in requirements}
            expected = [c for c in table.cells if c.role == "data" and any(_metric(h) in metrics for h in c.header_path)]
            columns = {c.col_index for c in expected}
            slots = {(c.row_index,c.col_index) for c in expected}
            required_slots = {(row,col) for row in range(table.header_row_count,table.row_count) for col in columns}
            if (not columns or slots != required_slots or len(slots) != len(expected)
                    or {c.cell_id for c in expected} != {m.cell.cell_id for m in operands}):
                return "TABLE_COLLECTION_NOT_COVERED"
    return None


def _evaluate(operation, converted, average_places):
    """执行固定Decimal操作；平均值记录舍入，极值保留全部并列来源。"""
    values = tuple(Decimal(c.value) for c in converted)
    rounding, extremes = None, ()
    if operation.operation == "lookup":
        result = values[0]
        formula = converted[0].value
    elif operation.operation in {"difference","percentage_points"}:
        result = values[0] - values[1]
        formula = f"{converted[0].value} - {converted[1].value}"
    elif operation.operation in {"ratio","growth_rate","decrease_rate"}:
        numerator, denominator = values
        if denominator == 0:
            raise ValueError("DIVISION_BY_ZERO")
        if operation.operation != "ratio" and denominator < 0:
            raise ValueError("NEGATIVE_BASE_REQUIRES_POLICY")
        if operation.operation == "ratio":
            result = numerator / denominator
            formula = f"{converted[0].value} / {converted[1].value}"
            if operation.result_unit == "%":
                result *= 100
                formula = f"({formula}) * 100"
        else:
            first, second = (numerator, denominator) if operation.operation == "growth_rate" else (denominator, numerator)
            result = (first - second) / denominator * 100
            formula = f"({ _number(first)} - {_number(second)}) / {converted[1].value} * 100"
        result = result.quantize(Decimal(1).scaleb(-average_places), rounding=ROUND_HALF_EVEN)
        rounding = f"decimal_places={average_places};mode=ROUND_HALF_EVEN"
    elif operation.operation in {"sum","average"}:
        result = sum(values, Decimal(0))
        formula = " + ".join(c.value for c in converted)
        if operation.operation == "average":
            result = (result / len(values)).quantize(Decimal(1).scaleb(-average_places), rounding=ROUND_HALF_EVEN)
            formula = f"({formula}) / {len(values)}"
            rounding = f"decimal_places={average_places};mode=ROUND_HALF_EVEN"
    else:
        result = min(values) if operation.operation == "min" else max(values)
        extremes = tuple(c.requirement_id for c,v in zip(converted,values) if v == result)
        formula = operation.operation + "(" + ", ".join(c.value for c in converted) + ")"
    value = _number(result)
    return value, formula + " = " + value if operation.operation != "lookup" else formula, rounding, extremes


class TableCalculator:
    """在明确候选表范围内选格，输出带出处和精度策略的有限计算证据。"""

    def __init__(self, reader: SnapshotReader) -> None:
        """注入固定快照读取，不加载OCR或语言模型。"""
        self._reader = reader

    def calculate(self, plan: QueryPlan, snapshot: KnowledgeSnapshot, table_refs: Tuple[TableRef, ...],
                  *, access_scope: Tuple[str, ...], bindings: Tuple[RequirementBinding, ...] = (),
                  average_places: int = 6) -> TableToolResult:
        """选择唯一可靠操作数，执行有限操作并保留缺项/冲突。

        Args:
            plan: 已校验需求计划，只有ready可执行。
            snapshot: 固定发布视图。
            table_refs: 检索/关联阶段确定的候选表，不全库扫描。
            access_scope: 应用层当前文档权限。
            bindings: 可选需求到候选表的显式对齐，仍须实际标签/口径校验。
            average_places: 平均及比值/增减率的小数位数，0至12，结果记录舍入规则。

        Returns:
            每项需求的命中原格及每项操作的值、单位、公式/换算或错误。

        Raises:
            ValueError: 计划或表引用非法。
            PermissionError: 候选表超出快照或权限。
        """
        validate_query_plan(plan)
        self._reader.validate_snapshot(snapshot, access_scope)
        if (not isinstance(table_refs, tuple) or any(not isinstance(r, TableRef)
                or any(not isinstance(v, str) or not v.strip() for v in (r.build_id,r.table_id)) for r in table_refs)
                or len(set(table_refs)) != len(table_refs)):
            raise ValueError("Expected unique explicit table references")
        requirements_by_id = {r.requirement_id:r for r in plan.requirements}
        if (not isinstance(bindings, tuple) or any(not isinstance(b, RequirementBinding)
                or b.requirement_id not in requirements_by_id or b.table not in table_refs for b in bindings)
                or len({b.requirement_id for b in bindings}) != len(bindings)
                or type(average_places) is not int or not 0 <= average_places <= 12):
            raise ValueError("Invalid requirement/table bindings or rounding policy")
        bound = {b.requirement_id:b.table for b in bindings}
        if plan.status != "ready":
            return TableToolResult(snapshot.snapshot_id, (), (), ("PLAN_NOT_READY",), bindings, table_refs, average_places)
        tables = tuple(self._reader.get_table(snapshot, r.build_id, r.table_id, access_scope=access_scope) for r in table_refs)
        resolutions = []
        for requirement in plan.requirements:
            matches = tuple(_resolve(requirement, table, cell) for table in tables
                if requirement.requirement_id not in bound or bound[requirement.requirement_id] == TableRef(table.build_id,table.table_id)
                for cell in table.cells if _matches(requirement, table, cell))
            if not matches:
                status = "missing"
            elif len(matches) > 1:
                safe = [m for m in matches if not m.issues]
                units = {m.unit for m in safe}
                status = "conflict" if any(len({Decimal(m.value) for m in safe if m.unit == u}) > 1 for u in units) else "ambiguous"
            else:
                status = "review" if matches[0].issues else "ok"
            resolutions.append(OperandResolution(requirement.requirement_id, status, matches))
        by_id = {r.requirement_id:r for r in resolutions}
        selectors = {r.requirement_id:r for r in plan.requirements}
        calculations = []
        for operation in plan.operations:
            chosen = tuple(by_id[k] for k in operation.operand_ids)
            operands = tuple(m for r in chosen for m in r.matches)
            missing = tuple(r.requirement_id for r in chosen if r.status == "missing")
            conflicts = tuple(r.requirement_id for r in chosen if r.status == "conflict")
            error = ("TOOL_INPUT_MISSING" if missing else "CONFLICTING_VALUES" if conflicts else
                     "AMBIGUOUS_SELECTION" if any(r.status == "ambiguous" for r in chosen) else
                     "UNVERIFIED_CELL" if any(r.status == "review" for r in chosen) else None)
            converted, value, unit, formula, rounding, extremes = (), None, None, None, None, ()
            if error is None:
                error = _operation_guard(operation,operands,tuple(selectors[k] for k in operation.operand_ids),
                    {(t.build_id,t.table_id):t for t in tables},bound)
                if error is None:
                    requested = {selectors[k].requested_unit.text for k in operation.operand_ids if selectors[k].requested_unit}
                    if len(requested) > 1:
                        error = "UNIT_MISMATCH"
                    else:
                        unit = next(iter(requested)) if requested else operands[0].unit
                        precision = max(50, sum(len(Decimal(m.value).as_tuple().digits) + abs(Decimal(m.value).as_tuple().exponent) for m in operands) + average_places + 20)
                        with localcontext() as context:
                            context.prec = precision
                            try:
                                converted = tuple(_convert(m, unit) for m in operands)
                                value, formula, rounding, extremes = _evaluate(operation,converted,average_places)
                                if operation.operation == "ratio":
                                    unit = operation.result_unit or "1"
                                elif operation.operation in {"growth_rate","decrease_rate"}:
                                    unit = "%"
                                elif operation.operation == "percentage_points":
                                    unit = "百分点"
                            except ValueError as failure:
                                error = str(failure) if str(failure) in {"DIVISION_BY_ZERO","NEGATIVE_BASE_REQUIRES_POLICY"} else "UNIT_MISMATCH"
            calculations.append(CalculationEvidence(operation.operation, operation.operand_ids, "ok" if error is None else "blocked",
                value, unit, operands, converted, formula, missing, conflicts, error, operation.collection_scope, rounding, extremes))
        warnings = []
        for table in tables:
            if table.schema_status == "heuristic":
                warnings.append("HEURISTIC_TABLE_SCHEMA:" + table.table_id)
            if table.parse_status == "partial":
                warnings.append("PARTIAL_TABLE:" + table.table_id)
            if table.completeness != "complete":
                warnings.append("UNCERTAIN_TABLE_COLLECTION:" + table.table_id)
        return TableToolResult(snapshot.snapshot_id, tuple(resolutions), tuple(calculations), tuple(warnings), bindings, table_refs, average_places)

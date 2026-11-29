"""表格格值的精确十进制解析，保留原单位并区分空、未知和冲突。"""

import re
from decimal import Decimal
from typing import Tuple

_NUMBER = re.compile(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\Z")
_UNKNOWN_VALUES = {"—", "–", "-", "--", "N/A", "NA", "NAN", "INF", "NULL"}



def normalize_table_value(text: str, declared_unit: str | None) -> Tuple[str | None, str | None, str]:
    """保守解析格值，返回十进制字符串、单位和类型状态。

    支持带符号整数/小数、规范三位逗号分组和百分号；百分数12%
    保存为12及%，不转成0.12。明确单位后缀可移除但保留单位。

    Args:
        text: 已选定的原始格内文字。
        declared_unit: 有来源依据的单位，可为空。

    Returns:
        十进制数值字符串、单位和value/text/missing/unknown/conflict状态。
        不对单位进行换算，不将空白或未知符号变成0。
    """
    value = text.strip()
    if not value:
        return None, declared_unit, "missing"
    if value.upper() in _UNKNOWN_VALUES:
        return None, declared_unit, "unknown"
    unit = declared_unit
    if value.endswith("%"):
        if declared_unit is not None and declared_unit != "%":
            return None, "%", "conflict"
        value, unit = value[:-1].strip(), "%"
    elif declared_unit and value.endswith(declared_unit):
        value = value[:-len(declared_unit)].strip()
    if _NUMBER.fullmatch(value):
        return str(Decimal(value.replace(",", ""))), unit, "value"
    return None, unit, "unknown" if re.match(r"[+-]?\d", value) else "text"

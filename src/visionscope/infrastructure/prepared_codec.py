"""规范材料的确定性JSON编码与严格类型恢复。

类型来自程序内的数据契约，不从文档内容导入类；tuple、嵌套数据
类及可选字段按声明恢复，未知/缺失字段明确报错，不使用pickle。
"""

import json
import math
import types
from dataclasses import fields, is_dataclass
from functools import lru_cache
from typing import Any, Union, Literal, get_args, get_origin, get_type_hints

from visionscope.domain.prepared import PreparedDocument


@lru_cache(maxsize=64)
def _hints(record_type: type) -> dict:
    """缓存固定契约的字段类型，不接受JSON提供的类名。"""
    return get_type_hints(record_type)


def _convert(value: Any, expected: Any, *, encode: bool, path: str) -> Any:
    """递归检查固定契约，编码为JSON值或恢复数据类/tuple。"""
    origin, args = get_origin(expected), get_args(expected)
    if origin is Literal:
        if any(type(value) is type(item) and value == item for item in args):
            return value
        raise ValueError(f"Invalid declared literal at {path}")
    if origin in (Union, types.UnionType):
        if value is None and type(None) in args:
            return None
        for branch in args:
            if branch is type(None):
                continue
            try:
                return _convert(value, branch, encode=encode, path=path)
            except ValueError:
                pass
        raise ValueError(f"Invalid optional value at {path}")
    if is_dataclass(expected):
        names = tuple(field.name for field in fields(expected))
        if encode:
            if type(value) is not expected:
                raise ValueError(f"Invalid record type at {path}")
            values = {name: getattr(value, name) for name in names}
        else:
            if not isinstance(value, dict) or set(value) != set(names):
                raise ValueError(f"Missing or unknown record fields at {path}")
            values = value
        hints = _hints(expected)
        converted = {name: _convert(values[name], hints[name], encode=encode, path=f"{path}.{name}") for name in names}
        return converted if encode else expected(**converted)
    if origin is tuple:
        if not isinstance(value, tuple if encode else list):
            raise ValueError(f"Expected sequence at {path}")
        if len(args) == 2 and args[1] is Ellipsis:
            targets = [args[0]] * len(value)
        elif len(value) == len(args):
            targets = args
        else:
            raise ValueError(f"Invalid tuple length at {path}")
        result = [_convert(item, hint, encode=encode, path=f"{path}[{index}]") for index, (item, hint) in enumerate(zip(value, targets))]
        return result if encode else tuple(result)
    if expected is float:
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError(f"Expected finite number at {path}")
        return float(value)
    if expected in (str, int, bool) and type(value) is expected:
        return value
    raise ValueError(f"Invalid primitive value at {path}")


def canonical_json(value: Any) -> str:
    """将JSON数据确定性编码，保留Unicode并拒绝非有限数。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def encode_record(record: Any) -> str:
    """检查并编码数据类；字段/类型不符合契约时抛出ValueError。"""
    if not is_dataclass(record) or isinstance(record, type):
        raise ValueError("A dataclass instance is required")
    return canonical_json(_convert(record, type(record), encode=True, path=type(record).__name__))


def _reject_constant(_: str) -> None:
    """拒绝JSON中的NaN/Infinity扩展，避免恢复无效数值。"""
    raise ValueError("Non-finite JSON number")


def decode_record(payload: str, record_type: type) -> Any:
    """按程序声明的类型恢复JSON；坏格式/未知字段抛出ValueError。"""
    try:
        raw = json.loads(payload, parse_constant=_reject_constant)
    except (json.JSONDecodeError, TypeError) as error:
        raise ValueError("Invalid stored JSON") from error
    return _convert(raw, record_type, encode=False, path=record_type.__name__)


def encode_prepared(document: PreparedDocument) -> str:
    """将完整准备交付编码为可校验的规范JSON。"""
    return encode_record(document)


def decode_prepared(payload: str) -> PreparedDocument:
    """恢复完整准备交付，保留所有嵌套类型和不可变tuple。"""
    return decode_record(payload, PreparedDocument)

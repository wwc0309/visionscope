"""检查原生文字的字符质量，为页面与区域准备提供依据。

接收提取后的文字或PDF页对象，输出字符统计及可解释状态。
保留原文和逐块结果，不执行OCR，不按整页文字数量排除视觉区域。
"""

import unicodedata

from visionscope.domain.documents import (
    NativeTextQuality, PdfPageText, PdfTextQuality,
)


_SUSPICIOUS_CATEGORIES = frozenset({"Cc", "Cs", "Co", "Cn"})


def assess_native_text(
    text: str, *, max_suspicious_ratio: float = 0.05
) -> NativeTextQuality:
    """按异常字符比例检查一段原生文字。

    空白不参与分母。Unicode替换字符及控制、代理、私用、未分配
    字符计为异常信号；普通标点、数学符号和各语言文字正常保留。
    私用字符也可能来自特殊字体，超限结果用于复核而非删除原文。

    Args:
        text: PDF文字层提取出的原始字符串，不在此修改或清洗。
        max_suspicious_ratio: 允许的异常字符比例上限，取值0至1。

    Returns:
        empty、usable或suspect状态，附字符统计及诊断原因。

    Raises:
        TypeError: text不是字符串。
        ValueError: 比例上限不是0至1之间的有限数值。
    """
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    if (
        type(max_suspicious_ratio) not in (int, float)
        or not 0 <= max_suspicious_ratio <= 1
    ):
        raise ValueError("max_suspicious_ratio must be a number from 0 to 1")

    char_count = 0
    suspicious_count = 0
    for character in text:
        if character.isspace():
            continue
        char_count += 1
        if (
            character == "\ufffd"
            or unicodedata.category(character) in _SUSPICIOUS_CATEGORIES
        ):
            suspicious_count += 1

    if char_count == 0:
        return NativeTextQuality(
            status="empty", char_count=0, suspicious_char_count=0,
            suspicious_ratio=0.0, reason_codes=("no_native_text",),
        )

    ratio = suspicious_count / char_count
    return NativeTextQuality(
        status="suspect" if ratio > max_suspicious_ratio else "usable",
        char_count=char_count,
        suspicious_char_count=suspicious_count,
        suspicious_ratio=ratio,
        reason_codes=("suspicious_characters",) if suspicious_count else (),
    )


def assess_pdf_text(
    page: PdfPageText, *, max_suspicious_ratio: float = 0.05
) -> PdfTextQuality:
    """分别检查PDF页级文字和每个可定位文字块。

    页级统计用于质量汇总，逐块统计供区域准备使用；不以页级结果
    覆盖块级差异，也不从原生文字状态推断图片区域是否需要OCR。

    Args:
        page: PDF读取器输出的页面对象，含文字、文字框和页图引用。
        max_suspicious_ratio: 页级和块级检查共同使用的异常比例上限。

    Returns:
        原页码、整页质量及与输入文字块顺序一致的逐块质量结果。

    Raises:
        TypeError: 页或文字块的text不是字符串。
        ValueError: 比例上限无效。
    """
    text_quality = assess_native_text(
        page.text, max_suspicious_ratio=max_suspicious_ratio
    )
    block_qualities = tuple(
        assess_native_text(block.text, max_suspicious_ratio=max_suspicious_ratio)
        for block in page.text_blocks
    )
    return PdfTextQuality(
        page_number=page.page_number,
        text_quality=text_quality,
        block_qualities=block_qualities,
    )

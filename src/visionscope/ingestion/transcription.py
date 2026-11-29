"""核对区域原生文字与OCR，保留一致性和低分信息。

精确比较仅统一连续空白，不改金额、单位、标点或大小写。
核对结果供后续材料组织使用，不在此恢复表格或多栏阅读顺序。
"""

from typing import Tuple

from visionscope.domain.documents import (
    NativeTextQuality, OCRLine, PageRecord, RegionRecord, RegionTranscription, TextSelection,
)
from visionscope.domain.ports import RegionOCR


def transcribe_region(
    page: PageRecord, region: RegionRecord, *, ocr: RegionOCR,
    min_ocr_confidence: float = 0.7,
) -> RegionTranscription:
    """执行区域OCR，并与原生候选文字作保守核对。

    Args:
        page: 区域所属页面。
        region: 已保存截图、关联原生文字及质量的区域。
        ocr: 返回页级位置及识别分数的OCR适配器。
        min_ocr_confidence: 非空OCR行的最低分数，范围0至1。

    Returns:
        一致、单路可用、冲突、待复核或空结果，保留两路原始材料。
        未确定可选文字时selected_text为None，不静默覆盖原文。

    Raises:
        ValueError: 配置、页面身份或原生块质量对应关系无效。
        OSError: OCR输入读取失败。
        RuntimeError: OCR模型调用失败。
    """
    if type(min_ocr_confidence) not in (int, float) or not 0 <= min_ocr_confidence <= 1:
        raise ValueError("min_ocr_confidence must be a number from 0 to 1")
    if region.page_id != page.page_id:
        raise ValueError("Transcription region must belong to the supplied page")
    if len(region.native_block_indices) != len(region.quality.native_block_qualities):
        raise ValueError("Native block references and quality must correspond")
    lines = ocr.recognize(page, region)
    selection = select_transcription_text(
        region.text, region.quality.native_block_qualities, lines,
        min_ocr_confidence=min_ocr_confidence,
    )
    return RegionTranscription(
        region.region_id, selection.status, region.text, lines,
        selection.selected_text, selection.selected_source,
        selection.low_confidence_line_indices, selection.reason_codes,
    )


def prepare_region_transcription(
    page: PageRecord, region: RegionRecord, *, ocr: RegionOCR | None,
    min_ocr_confidence: float = 0.7, force_ocr: bool = False,
) -> RegionTranscription:
    """按区域材料质量选择复用原生文字或执行一次OCR。

    Args:
        page: 所属页面。
        region: 带原生候选与质量的同页区域。
        ocr: 可用OCR端口，为空时保留识别未执行原因。
        min_ocr_confidence: 识别结果的质量门槛。
        force_ocr: 图像/未知区域可要求检查截图中的额外文字。

    Returns:
        native_only或OCR核对结果；没有OCR且无可选文字时保留未知
        原因。只表示文字材料状态，不能据empty认定图片没有内容。

    Raises:
        ValueError: 页面、质量对应、门槛或开关无效。
        OSError: 截图读取失败。
        RuntimeError: 模型加载/推理失败。
    """
    if page.page_id != region.page_id or len(region.native_block_indices) != len(region.quality.native_block_qualities):
        raise ValueError("Transcription sources or quality records do not match")
    if type(force_ocr) is not bool:
        raise ValueError("force_ocr must be a boolean")
    native = select_transcription_text(region.text, region.quality.native_block_qualities, (),
                                      min_ocr_confidence=min_ocr_confidence)
    if ocr is not None and (force_ocr or native.status != "native_only"):
        return transcribe_region(page, region, ocr=ocr, min_ocr_confidence=min_ocr_confidence)
    reasons = native.reason_codes
    if ocr is None and (force_ocr or native.status != "native_only"):
        reasons += ("ocr_unavailable",)
    return RegionTranscription(region.region_id, native.status, region.text, (), native.selected_text,
        native.selected_source, (), reasons)


def select_transcription_text(
    native_text: str, native_qualities: Tuple[NativeTextQuality, ...],
    lines: Tuple[OCRLine, ...], *, min_ocr_confidence: float = 0.7,
) -> TextSelection:
    """对已取得的原生/OCR文字应用共同核对规则，不调用模型。

    Args:
        native_text: 原生候选文字。
        native_qualities: 对应原生候选的字符检查结果。
        lines: 已关联到同一区域或单元格的原始OCR行。
        min_ocr_confidence: 低分复核阈值，范围0至1。

    Returns:
        选择状态与依据；原始文字由调用方继续保存。

    Raises:
        ValueError: 阈值或OCR分数无效。
    """
    if type(min_ocr_confidence) not in (int, float) or not 0 <= min_ocr_confidence <= 1:
        raise ValueError("min_ocr_confidence must be a number from 0 to 1")
    if any(type(line.confidence) not in (int, float) or not 0 <= line.confidence <= 1 for line in lines):
        raise ValueError("OCR confidence must be a number from 0 to 1")
    ocr_text = "\n".join(line.text for line in lines if line.text.strip())
    native = " ".join(native_text.split())
    recognized = " ".join(ocr_text.split())
    low = tuple(line.line_index for line in lines if line.text.strip() and line.confidence < min_ocr_confidence)
    native_usable = bool(native and native_qualities) and all(
        item.status == "usable" for item in native_qualities
    )
    selected, source = None, None
    reasons = ("low_ocr_confidence",) if low else ()
    if native and recognized:
        if native != recognized:
            status = "conflict"
            reasons += ("native_ocr_disagreement",)
        elif native_usable:
            status, selected, source = "agreed", native_text, "native_text"
        else:
            status = "review"
            reasons += ("native_text_suspect",)
    elif recognized:
        status = "review" if low else "ocr_only"
        if not low:
            selected, source = ocr_text, "ocr"
    elif native:
        status = "native_only" if native_usable else "review"
        if native_usable:
            selected, source = native_text, "native_text"
        else:
            reasons += ("native_text_suspect",)
    else:
        status = "empty"
        reasons += ("no_recognized_text",)
    return TextSelection(status, selected, source, low, reasons)

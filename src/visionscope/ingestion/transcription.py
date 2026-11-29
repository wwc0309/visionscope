"""核对区域原生文字与OCR，保留一致性和低分信息。

精确比较仅统一连续空白，不改金额、单位、标点或大小写。
核对结果供后续材料组织使用，不在此恢复表格或多栏阅读顺序。
"""

from visionscope.domain.documents import PageRecord, RegionRecord, RegionTranscription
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
    ocr_text = "\n".join(line.text for line in lines if line.text.strip())
    native = " ".join(region.text.split())
    recognized = " ".join(ocr_text.split())
    low = tuple(line.line_index for line in lines if line.text.strip() and line.confidence < min_ocr_confidence)
    native_usable = bool(native and region.quality.native_block_qualities) and all(
        item.status == "usable" for item in region.quality.native_block_qualities
    )
    selected, source = None, None
    reasons = ("low_ocr_confidence",) if low else ()
    if native and recognized:
        if native != recognized:
            status = "conflict"
            reasons += ("native_ocr_disagreement",)
        elif native_usable:
            status, selected, source = "agreed", region.text, "native_text"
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
            selected, source = region.text, "native_text"
        else:
            reasons += ("native_text_suspect",)
    else:
        status = "empty"
        reasons += ("no_recognized_text",)
    return RegionTranscription(region.region_id, status, region.text, lines, selected, source, low, reasons)

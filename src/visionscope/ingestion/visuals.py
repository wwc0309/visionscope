"""组织图片、未确定区域和图注的视觉检索表示。

文字来自原生材料或已取得的OCR，图注只按有记录的几何关系关联；
没有真实文字时保留空文本与原图，不生成占位描述。
"""

import math
from typing import Callable, Mapping, Sequence, Tuple

from visionscope.domain.documents import PageRecord, RegionRecord, RegionTranscription
from visionscope.domain.evidence import DocumentSourceRef, EvidenceChunk
from visionscope.domain.prepared import RegionAssociation
from visionscope.ingestion.transcription import select_transcription_text


def _check_region(page: PageRecord, region: RegionRecord) -> None:
    """校验同页区域及归一化几何，不执行资源或模型读取。"""
    box = region.bbox_norm
    if (region.page_id != page.page_id or len(box) != 4
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in box)
            or not (0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1)):
        raise ValueError("Visual region must belong to the page and have valid geometry")


def associate_page_captions(
    page: PageRecord, regions: Sequence[RegionRecord], *,
    max_gap_ratio: float = 0.04, min_horizontal_overlap: float = 0.5,
) -> Tuple[RegionAssociation, ...]:
    """提出同页图注与图片/表格的几何关联，保留并列候选。

    Args:
        page: 规范页面。
        regions: 同页区域，caption原标签可提示figure或table类别。
        max_gap_ratio: 图注与目标垂直间距占页面高度的上限。
        min_horizontal_overlap: 水平交集占两框较小宽度的最小比例。

    Returns:
        唯一最近候选为heuristic，并列最近为ambiguous；无合适目标
        不关联。空间关系不等同于已确认图像语义。

    Raises:
        ValueError: 区域身份、几何或阈值无效。
    """
    if (type(max_gap_ratio) not in (int, float) or not 0 <= max_gap_ratio <= 1
            or type(min_horizontal_overlap) not in (int, float) or not 0 < min_horizontal_overlap <= 1):
        raise ValueError("Invalid caption geometry thresholds")
    if len({r.region_id for r in regions}) != len(regions):
        raise ValueError("Caption association requires unique regions")
    for region in regions:
        _check_region(page, region)
    targets = [r for r in regions if r.region_type in {"figure", "table"}]
    links = []
    for caption in sorted((r for r in regions if r.region_type == "caption"), key=lambda r: r.region_id):
        label, box = caption.raw_label.lower(), caption.bbox_norm
        scored = []
        for target in targets:
            if ("table" in label and target.region_type != "table") or ("figure" in label and target.region_type != "figure"):
                continue
            other = target.bbox_norm
            horizontal = max(0.0, min(box[2], other[2]) - max(box[0], other[0])) / min(box[2] - box[0], other[2] - other[0])
            gap = max(other[1] - box[3], box[1] - other[3], 0.0)
            if horizontal >= min_horizontal_overlap and gap <= max_gap_ratio:
                scored.append((gap, abs((box[0] + box[2]) - (other[0] + other[2])) / 2, target))
        if not scored:
            continue
        best = min((gap, center) for gap, center, _ in scored)
        selected = [target for gap, center, target in scored
                    if math.isclose(gap, best[0], abs_tol=1e-6) and math.isclose(center, best[1], abs_tol=1e-6)]
        for target in sorted(selected, key=lambda r: r.region_id):
            links.append(RegionAssociation(caption.region_id, target.region_id, "caption_of",
                "heuristic" if len(selected) == 1 else "ambiguous", ("nearby_vertical", "horizontal_alignment", "layout_caption_label")))
    return tuple(links)


def prepare_visual_region(
    page: PageRecord, region: RegionRecord, *, count_tokens: Callable[[str], int],
    tokenizer_profile: str, transcription: RegionTranscription | None = None,
    captions: Sequence[RegionRecord] = (), caption_transcriptions: Mapping[str, RegionTranscription] | None = None,
    title_path: Tuple[str, ...] = (), max_tokens: int = 480,
) -> EvidenceChunk:
    """为普通图片或暂缓区域保留视觉入口和有来源的文字。

    Args:
        page: 所属页面。
        region: 已保存截图的非table区域，整页保底区域类型为page。
        count_tokens: 后续文字编码器的完整计数规则。
        tokenizer_profile: 计数规则身份。
        transcription: 已有本区转录，不在此调用OCR。
        captions: 调用方选择的无歧义关联图注，原来源独立保留。
        caption_transcriptions: 图注对应的已选结果。
        title_path: 已有标题上下文。
        max_tokens: 完整附带文字的预算。

    Returns:
        image、region_image或page_image块。可选文字不足或超限不影响
        原图保留；片段未编码标记text_budget_limited，原记录不截断。

    Raises:
        ValueError: 来源、类型、映射、标题或计数器不合法。
    """
    _check_region(page, region)
    if region.region_type == "table":
        raise ValueError("Table images are prepared by the table pipeline")
    if type(max_tokens) is not int or max_tokens < 1 or not callable(count_tokens):
        raise ValueError("Invalid visual text budget")
    if not isinstance(tokenizer_profile, str) or not tokenizer_profile.strip():
        raise ValueError("Tokenizer profile is required")
    if not isinstance(title_path, (tuple, list)) or any(not isinstance(t, str) or not t.strip() for t in title_path):
        raise ValueError("Title path must contain nonempty strings")
    mapping = dict(caption_transcriptions or {})
    if mapping.keys() - {c.region_id for c in captions}:
        raise ValueError("Caption transcripts must refer to supplied captions")
    reference = DocumentSourceRef(page.doc_id, page.build_id, page.page_id, page.page_number,
                                   region.bbox_norm, region.region_id)
    pieces = []
    quality = set(region.quality.reading_order_reasons) | {"visual_evidence", "region_type_" + region.region_type}

    def add_text(target: RegionRecord, transcript: RegionTranscription | None, label: str) -> None:
        """收集真实文字片段及对应来源，未选定候选明确标记。"""
        _check_region(page, target)
        ref = DocumentSourceRef(page.doc_id, page.build_id, page.page_id, page.page_number,
                                target.bbox_norm, target.region_id)
        if transcript is not None:
            if transcript.region_id != target.region_id:
                raise ValueError("Visual transcription identity does not match")
            selected = transcript.selected_text
            candidates = [transcript.native_text] + [line.text for line in transcript.ocr_lines]
            quality.update(transcript.reason_codes)
        else:
            choice = select_transcription_text(target.text, target.quality.native_block_qualities, ())
            selected, candidates = choice.selected_text, [target.text]
        if selected is not None:
            pieces.extend((label + "：" + line, ref) for line in selected.splitlines() if line.strip())
        else:
            quality.add("unselected_text_candidate")
            pieces.extend((label + "候选（待复核）：" + line, ref) for text in candidates for line in text.splitlines() if line.strip())

    if title_path:
        pieces.append(("标题上下文：" + " > ".join(title_path), reference))
    add_text(region, transcription, "区域文字")
    for caption in captions:
        if caption.region_type != "caption":
            raise ValueError("Only caption regions may supply caption text")
        add_text(caption, mapping.get(caption.region_id), "图注（位置关联）")
        quality.add("caption_association_heuristic")
    selected, refs, size = [], [reference], 0
    for text, ref in dict.fromkeys(pieces):
        content = "\n".join(selected + [text])
        count = count_tokens(content)
        if type(count) is not int or count <= 0:
            raise ValueError("Tokenizer must return a positive integer for nonempty text")
        if count <= max_tokens:
            selected.append(text)
            refs.append(ref)
            size = count
        else:
            quality.add("text_budget_limited")
    if not selected:
        quality.add("image_without_text")
    kind = "image" if region.region_type == "figure" else "page_image" if region.region_type == "page" else "region_image"
    return EvidenceChunk(f"{region.region_id}:visual", page.doc_id, page.build_id, page.page_id, kind,
        "\n".join(selected), tuple(dict.fromkeys(refs)), (region.asset_id,), tuple(title_path), None, None,
        tuple(sorted(quality)), size, tokenizer_profile, primary_region_id=region.region_id)

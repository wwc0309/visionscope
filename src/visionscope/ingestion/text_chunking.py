"""准备按区域定位、优先段落边界且受编码预算约束的正文检索块。

标题作为有依据的外部上下文继承；不推断标题层级、不跨区域拼接，
保留选定原文的字符范围与局部重叠。表格/图片内文字由对应路径处理。
"""

import math
import re
from bisect import bisect_right
from dataclasses import replace
from typing import Callable, Mapping, Sequence, Tuple

from visionscope.domain.documents import PageRecord, RegionRecord, RegionTranscription, TextSelection
from visionscope.domain.evidence import (
    DocumentSourceRef, EvidenceChunk, TextChunkingResult, ProsePreparationResult,
)
from visionscope.ingestion.transcription import select_transcription_text


def _select_text(region: RegionRecord, transcription: RegionTranscription | None) -> TextSelection:
    """复用已有区域选择或检查原生材料，不执行OCR、不采用冲突候选。"""
    if transcription is None:
        return select_transcription_text(region.text, region.quality.native_block_qualities, ())
    if transcription.region_id != region.region_id:
        raise ValueError("Text transcription must belong to this region")
    return TextSelection(transcription.status, transcription.selected_text, transcription.selected_source,
                         transcription.low_confidence_line_indices, transcription.reason_codes)


def _validate_geometry(page: PageRecord, region: RegionRecord) -> None:
    """校验同页来源和归一化矩形，无效时抛出ValueError。"""
    if page.page_id != region.page_id:
        raise ValueError("Text region must belong to this page")
    box = region.bbox_norm
    if (len(box) != 4 or any(type(v) not in (int, float) or not math.isfinite(v) for v in box)
            or not (0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1)):
        raise ValueError("Text region must have a valid normalized rectangle")


def chunk_text_region(
    page: PageRecord, region: RegionRecord, *, count_tokens: Callable[[str], int],
    tokenizer_profile: str, transcription: RegionTranscription | None = None,
    title_path: Tuple[str, ...] = (), max_tokens: int = 480, overlap_tokens: int = 60,
) -> TextChunkingResult:
    """将一个正文区域的选定文字切成含标题上下文的检索块。

    Args:
        page: 规范页面。
        region: 同页text区域；不接收table、figure或标题本身。
        count_tokens: 后续编码器的完整输入计数函数，包含特殊token。
        tokenizer_profile: tokenizer及计数规则的版本引用。
        transcription: 已核对的同区域转录，为空时仅用可用原生文字。
        title_path: 调用方已确定的标题路径，不由本函数猜层级。
        max_tokens: 标题前缀加正文的完整长度上限。
        overlap_tokens: 相邻正文重叠片段的计数上限；空间不足时缩减。

    Returns:
        块及0基左闭右开的原文字符范围，所有实际输出均重新计数。
        优先可用段落/句末边界；长句按Unicode字符位置切分，不decode
        任意token切片。未选定文字保留review，不从原始候选强补答案。

    Raises:
        ValueError: 来源、类型、参数、标题或计数结果不合法。
    """
    _validate_geometry(page, region)
    if region.region_type != "text":
        raise ValueError("Prose chunking accepts text regions only")
    if (type(max_tokens) is not int or max_tokens < 1 or type(overlap_tokens) is not int
            or not 0 <= overlap_tokens < max_tokens):
        raise ValueError("Overlap must be nonnegative and smaller than the token budget")
    if not callable(count_tokens) or not isinstance(tokenizer_profile, str) or not tokenizer_profile.strip():
        raise ValueError("Tokenizer counter and profile are required")
    if not isinstance(title_path, (tuple, list)) or any(not isinstance(t, str) or not t.strip() for t in title_path):
        raise ValueError("Title path must contain nonempty strings")
    title_path = tuple(title_path)
    choice = _select_text(region, transcription)
    if choice.status == "empty":
        return TextChunkingResult((), "empty")
    if choice.status not in {"agreed", "native_only", "ocr_only"} or choice.selected_text is None:
        return TextChunkingResult((), "review", tuple(sorted(set(choice.reason_codes) | {"text_not_selected"})))
    if choice.selected_source not in {"native_text", "ocr"} or not isinstance(choice.selected_text, str):
        raise ValueError("Selected text must have a valid source and string content")
    text = choice.selected_text
    if not text.strip():
        return TextChunkingResult((), "empty")
    prefix = "标题：" + " > ".join(title_path) + "\n" if title_path else ""

    def measure(value: str) -> int:
        """按声明计数规则检查长度，不接受布尔、负数或非空零计数。"""
        size = count_tokens(value)
        if type(size) is not int or size < 0 or (value and size == 0):
            raise ValueError("Tokenizer must return a valid integer count")
        return size

    if prefix and measure(prefix) >= max_tokens:
        return TextChunkingResult((), "partial", ("title_context_exceeds_budget",), ((0, len(text)),))
    paragraphs = [m.end() for m in re.finditer(r"\n[ \t]*\n", text)]
    sentences = [m.end() for m in re.finditer(r"[。！？!?；;]|\.(?=\s|$)", text)]
    lines = [m.end() for m in re.finditer(r"\n", text)]

    def fitting_end(start: int) -> int:
        """探测一个实际可容纳的前缀，不要求token数对字符数严格单调。"""
        step, best = 1, start
        # 指数扩展探测范围，避免每生成一个块都重新编码全部剩余原文。
        while True:
            probe = min(len(text), start + step)
            if measure(prefix + text[start:probe]) <= max_tokens:
                best = probe
                if probe == len(text):
                    return probe
                step *= 2
            else:
                break
        low, high = best + 1, probe - 1
        while low <= high:
            middle = (low + high) // 2
            if measure(prefix + text[start:middle]) <= max_tokens:
                best, low = max(best, middle), middle + 1
            else:
                high = middle - 1
        return best

    def overlap_start(start: int, end: int) -> int:
        """选取预算内的已测量后缀，确保下一块起点前移。"""
        if not overlap_tokens:
            return end
        low, high, best = start + 1, end - 1, end
        while low <= high:
            middle = (low + high) // 2
            if measure(text[middle:end]) <= overlap_tokens:
                best, high = middle, middle - 1
            else:
                low = middle + 1
        return best

    chunks, missing = [], []
    cursor = covered_end = 0
    quality = set(choice.reason_codes) | set(region.quality.reading_order_reasons) | {
        "text_source_" + choice.selected_source, "transcription_" + choice.status,
        "reading_order_" + region.quality.reading_order_status,
    }
    reference = DocumentSourceRef(page.doc_id, page.build_id, page.page_id, page.page_number,
                                   region.bbox_norm, region.region_id)
    while cursor < len(text):
        end = fitting_end(cursor)
        if end <= covered_end and cursor < covered_end:
            cursor = covered_end
            continue
        if end == cursor:
            if missing and missing[-1][1] == cursor:
                missing[-1] = (missing[-1][0], cursor + 1)
            else:
                missing.append((cursor, cursor + 1))
            cursor += 1
            covered_end = cursor
            continue
        # 只在接近当前可容纳范围的边界停下，避免标题/短句形成大量小块。
        if end < len(text):
            minimum = max(covered_end + 1, cursor + max(1, (end - cursor) // 2))
            for boundaries in (paragraphs, sentences, lines):
                index = bisect_right(boundaries, end) - 1
                if index >= 0 and boundaries[index] >= minimum:
                    preferred = boundaries[index]
                    if measure(prefix + text[cursor:preferred]) <= max_tokens:
                        end = preferred
                        break
        content = prefix + text[cursor:end]
        size = measure(content)
        if size > max_tokens:
            raise ValueError("Output text exceeds the measured token budget")
        chunks.append(EvidenceChunk(f"{region.region_id}:text:{cursor}-{end}", page.doc_id,
            page.build_id, page.page_id, "text", content, (reference,), (region.asset_id,),
            title_path, None, None, tuple(sorted(quality)), size, tokenizer_profile, (cursor, end), region.region_id))
        covered_end = end
        if end == len(text):
            break
        cursor = overlap_start(cursor, end)
    return TextChunkingResult(tuple(chunks), "partial" if missing else "chunked",
                               ("text_atoms_exceed_budget",) if missing else (), tuple(missing))


def prepare_page_prose(
    page: PageRecord, regions: Sequence[RegionRecord], *, count_tokens: Callable[[str], int],
    tokenizer_profile: str, transcriptions: Mapping[str, RegionTranscription] | None = None,
    title_paths: Mapping[str, Tuple[str, ...]] | None = None, max_tokens: int = 480,
    overlap_tokens: int = 60, structured_overlap_ratio: float = 0.2,
) -> ProsePreparationResult:
    """选择单页纯正文并逐区域切块，保留结构冲突和同源重复记录。

    Args:
        page: 规范页面。
        regions: 全部同页区域，含表格/图片以检查正文归属。
        count_tokens: 后续文本编码器的完整计数规则。
        tokenizer_profile: 计数版本。
        transcriptions: 已有区域转录，函数不调用OCR。
        title_paths: 调用方已确定的各正文标题路径，不自动继承不明层级。
        max_tokens: 完整块预算。
        overlap_tokens: 同一正文区域内的重叠计数上限。
        structured_overlap_ratio: 结构区域占正文框面积的最小冲突比例。

    Returns:
        正文块、每个正文区域的处理状态及同源重复对应。表格/图片内
        或明显混合正文保留deferred，原材料不删除；非同源交叉正文
        分别保留并标review线索，不合并成错误阅读顺序。

    Raises:
        ValueError: 来源/映射/父子关系/参数不合法。
    """
    if type(structured_overlap_ratio) not in (int, float) or not 0 < structured_overlap_ratio <= 1:
        raise ValueError("Structured overlap ratio must be above zero up to one")
    if (type(max_tokens) is not int or max_tokens < 1 or type(overlap_tokens) is not int
            or not 0 <= overlap_tokens < max_tokens or not callable(count_tokens)
            or not isinstance(tokenizer_profile, str) or not tokenizer_profile.strip()):
        raise ValueError("Invalid prose tokenizer or chunk budget")
    by_id = {r.region_id: r for r in regions}
    if len(by_id) != len(regions):
        raise ValueError("Page region identities must be unique")
    transcripts, titles = dict(transcriptions or {}), dict(title_paths or {})
    if (transcripts.keys() | titles.keys()) - by_id.keys():
        raise ValueError("Text metadata must reference known page regions")
    for region in regions:
        _validate_geometry(page, region)
        if region.parent_region_id is not None and region.parent_region_id not in by_id:
            raise ValueError("Prose selection requires the full page region hierarchy")
    if any(not isinstance(t, RegionTranscription) or t.region_id != key for key, t in transcripts.items()):
        raise ValueError("Transcription mappings must match their region identities")
    for path in titles.values():
        if not isinstance(path, (tuple, list)) or any(not isinstance(t, str) or not t.strip() for t in path):
            raise ValueError("Title paths must contain nonempty strings")
    structured_ancestors = {}
    for region in regions:
        ancestors, parent, found = set(), region.parent_region_id, False
        while parent is not None:
            if parent in ancestors or parent == region.region_id:
                raise ValueError("Region hierarchy contains a cycle")
            ancestors.add(parent)
            found |= by_id[parent].region_type in {"table", "figure"}
            parent = by_id[parent].parent_region_id
        structured_ancestors[region.region_id] = found
    structured = [r for r in regions if r.region_type in {"table", "figure"}]
    candidates = sorted((r for r in regions if r.region_type == "text"),
        key=lambda r: (r.order_index is None, r.order_index if r.order_index is not None else 0, r.region_id))
    chunks, outcomes, duplicates, retained = [], [], [], []

    def overlap(first: RegionRecord, second: RegionRecord) -> float:
        """返回结构区域与正文框的交集占正文面积的比例。"""
        a, b = first.bbox_norm, second.bbox_norm
        return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1])) / ((a[2] - a[0]) * (a[3] - a[1]))

    for region in candidates:
        if structured_ancestors[region.region_id] or any(overlap(region, other) >= structured_overlap_ratio for other in structured):
            outcomes.append((region.region_id, TextChunkingResult((), "deferred", ("text_overlaps_structured_region",))))
            continue
        choice = _select_text(region, transcripts.get(region.region_id))
        duplicate = next((other for other, text in retained if choice.status in {"agreed", "native_only", "ocr_only"}
            and choice.selected_text and text == choice.selected_text
            and (other.bbox_norm == region.bbox_norm or (region.native_block_indices
                 and other.native_block_indices == region.native_block_indices))
            and tuple(titles.get(other.region_id, ())) == tuple(titles.get(region.region_id, ()))), None)
        if duplicate is not None:
            duplicates.append((region.region_id, duplicate.region_id))
            outcomes.append((region.region_id, TextChunkingResult((), "deferred", ("duplicate_source_region",))))
            continue
        result = chunk_text_region(page, region, count_tokens=count_tokens, tokenizer_profile=tokenizer_profile,
            transcription=transcripts.get(region.region_id), title_path=titles.get(region.region_id, ()),
            max_tokens=max_tokens, overlap_tokens=overlap_tokens)
        if any(other.region_id != region.region_id and overlap(region, other) > 0 for other in candidates):
            result = replace(result, chunks=tuple(replace(chunk, quality=tuple(sorted(set(chunk.quality) | {"overlapping_prose_regions"})))
                                                  for chunk in result.chunks))
        if any(0 < overlap(region, other) < structured_overlap_ratio for other in structured):
            result = replace(result, chunks=tuple(replace(chunk, quality=tuple(sorted(set(chunk.quality) | {"minor_structured_overlap"})))
                                                  for chunk in result.chunks))
        outcomes.append((region.region_id, result))
        chunks.extend(result.chunks)
        if result.chunks:
            retained.append((region, choice.selected_text))
    return ProsePreparationResult(tuple(chunks), tuple(outcomes), tuple(duplicates))

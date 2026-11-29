"""根据文档结构准备正文、表格行组和图像检索表示。

接收带来源的区域与规范表格，输出长度受控的检索块。
切分时继承必要标题、表头、单位和来源，不执行向量编码。"""

from typing import Callable, Tuple

from visionscope.domain.documents import PageRecord, RegionRecord, RegionTranscription
from visionscope.domain.evidence import DocumentSourceRef, EvidenceChunk
from visionscope.domain.tables import CellRecord, TableRecord, TableChunkingResult


def _cell_text(cell: CellRecord) -> str:
    """将一格转换成检索文字，显式标明未知或未核对候选。"""
    if cell.selection.selected_text is not None:
        text = " ".join(cell.selection.selected_text.split()) or "[空白]"
        return f"[待复核：{text}]" if cell.issues or cell.value_status in {"review", "conflict"} else text
    if cell.selection.status == "empty":
        return "[空白]"
    candidates = []
    if cell.native_text:
        candidates.append("原生候选=" + " ".join(cell.native_text.split()))
    if cell.ocr_lines:
        candidates.append("OCR候选=" + " ".join(line.text.strip() for line in cell.ocr_lines))
    return "[待核对；" + "；".join(candidates) + "]"


def prepare_table_chunks(
    table: TableRecord, *, count_tokens: Callable[[str], int], tokenizer_profile: str,
    max_tokens: int = 480, max_rows: int = 20,
) -> TableChunkingResult:
    """按完整行组生成重复表头、单位和来源的表格检索块。

    Args:
        table: 已完成配置阶段的单页规范表格，可为partial。
        count_tokens: 与后续文本编码器一致的计数函数，包含其特殊token。
        tokenizer_profile: 计数器版本引用，纳入解析配置管理。
        max_tokens: 完整检索文本的token预算，包含重复表头和单位。
        max_rows: 每块最多数据行数，跨行合并组成不可拆的原子行组。

    Returns:
        预算内的行组块及超限范围。row_range为0基左闭右开，
        超限组不影响其余组，原表格继续作为查询计算的数据源。

    Raises:
        ValueError: 配置、来源或表格阶段无效，计数器返回非法结果。
            超限范围在结果中明确返回，不截断原始材料。
    """
    if any(type(v) is not int or v < 1 for v in (max_tokens, max_rows)):
        raise ValueError("Chunk token and row limits must be positive integers")
    if not isinstance(tokenizer_profile, str) or not tokenizer_profile.strip() or not callable(count_tokens):
        raise ValueError("A tokenizer counter and profile are required")
    if len(table.page_ids) != 1 or any(c.role == "unassigned" for c in table.cells):
        raise ValueError("Table chunks require a finalized single-page table")
    if (any(type(v) is not int or v < 1 for v in (table.row_count, table.col_count))
            or type(table.header_row_count) is not int or not 0 <= table.header_row_count <= table.row_count
            or table.row_count * table.col_count > 5000 or len(table.cells) > 5000):
        raise ValueError("Invalid table dimensions or header range")
    for cell in table.cells:
        positions = (cell.row_index, cell.col_index, cell.rowspan, cell.colspan)
        if (any(type(v) is not int for v in positions) or min(positions[:2]) < 0 or min(positions[2:]) < 1
                or cell.row_index + cell.rowspan > table.row_count or cell.col_index + cell.colspan > table.col_count):
            raise ValueError("Invalid cell position or span")
        if cell.table_id != table.table_id or not cell.source_refs:
            raise ValueError("Table cell identity or sources are invalid")
        for ref in cell.source_refs:
            if (ref.doc_id, ref.build_id, ref.page_id, ref.table_id, ref.cell_id) != (
                table.doc_id, table.build_id, table.page_ids[0], table.table_id, cell.cell_id
            ):
                raise ValueError("Chunk sources must match the table build and cell")
        if cell.row_index < table.header_row_count < cell.row_index + cell.rowspan:
            raise ValueError("A cell crosses the header/body boundary")
    if table.header_row_count == table.row_count:
        return TableChunkingResult(())
    header_cells = sorted((c for c in table.cells if c.role == "header"), key=lambda c: (c.row_index, c.col_index))
    body = sorted((c for c in table.cells if c.row_index >= table.header_row_count), key=lambda c: (c.row_index, c.col_index))
    prefix = ["表格：" + (table.title or "未命名表格")]
    if table.schema_status == "unresolved":
        prefix.append("表头及列含义待确定")
    prefix.extend(f"表头第{c.row_index + 1}行第{c.col_index + 1}列：{_cell_text(c)}" for c in header_cells)
    if table.column_units:
        prefix.append("列单位：" + "；".join(f"第{col + 1}列={unit}" for col, unit in table.column_units))
    prefix.extend("口径说明：" + note for note in table.unit_notes)
    occupied = {(row, col) for cell in table.cells
                for row in range(cell.row_index, cell.row_index + cell.rowspan)
                for col in range(cell.col_index, cell.col_index + cell.colspan)}
    missing = {row: [col for col in range(table.col_count) if (row, col) not in occupied]
               for row in range(table.header_row_count, table.row_count)}

    def render(start: int, end: int) -> str:
        """返回包含完整上下文和给定行范围内物理格的检索文本。"""
        lines = list(prefix)
        for c in body:
            if start <= c.row_index < end:
                label = " / ".join(c.header_path) or f"第{c.col_index + 1}列"
                span = f"；跨{c.rowspan}行{c.colspan}列" if c.rowspan > 1 or c.colspan > 1 else ""
                lines.append(f"第{c.row_index + 1}行，{label}{span}：{_cell_text(c)}")
        for row in range(start, end):
            if missing[row]:
                lines.append(f"第{row + 1}行未恢复位置：" + "、".join(f"第{col + 1}列" for col in missing[row]))
        return "\n".join(lines)

    def measured(text: str) -> int:
        """调用编码器计数函数，返回非负整数长度或抛出ValueError。"""
        count = count_tokens(text)
        if type(count) is not int or count < 0 or (text and count == 0):
            raise ValueError("Tokenizer must return a positive integer for nonempty text")
        return count

    groups = []
    start = table.header_row_count
    while start < table.row_count:
        end = start + 1
        # 只允许在没有跨行单元格穿过的位置切分。
        while True:
            expanded = max([end] + [c.row_index + c.rowspan for c in body if start <= c.row_index < end])
            if expanded == end:
                break
            end = expanded
        if end > table.row_count:
            raise ValueError("Table cell span exceeds row count")
        groups.append((start, end))
        start = end
    ranges = []
    skipped = []
    current = None
    for start, end in groups:
        text = render(start, end)
        if end - start > max_rows or measured(text) > max_tokens:
            if current is not None:
                ranges.append(current)
                current = None
            skipped.append((start, end))
            continue
        if current is not None and end - current[0] <= max_rows and measured(render(current[0], end)) <= max_tokens:
            current = (current[0], end)
        else:
            if current is not None:
                ranges.append(current)
            current = (start, end)
    if current is not None:
        ranges.append(current)
    chunks = []
    for start, end in ranges:
        cells = header_cells + [c for c in body if start <= c.row_index < end]
        refs = tuple(dict.fromkeys(ref for cell in cells for ref in cell.source_refs))
        text = render(start, end)
        quality = set(table.issues) | set(table.warnings)
        quality.add("schema_" + table.schema_status)
        quality.add("completeness_" + table.completeness)
        chunks.append(EvidenceChunk(
            chunk_id=f"{table.table_id}:rows:{start}-{end}", doc_id=table.doc_id, build_id=table.build_id,
            page_id=table.page_ids[0], kind="table_rows", retrieval_text=text, source_refs=refs,
            asset_ids=table.crop_asset_ids, title_path=(table.title,) if table.title else (),
            parent_table_id=table.table_id, row_range=(start, end), quality=tuple(sorted(quality)),
            token_count=measured(text), tokenizer_profile=tokenizer_profile,
        ))
    return TableChunkingResult(tuple(chunks), tuple(skipped))


def chunk_table_rows(
    table: TableRecord, *, count_tokens: Callable[[str], int], tokenizer_profile: str,
    max_tokens: int = 480, max_rows: int = 20,
) -> Tuple[EvidenceChunk, ...]:
    """严格生成全部行组块，任一原子组超限即抛出ValueError。

    输入及预算语义同prepare_table_chunks；适用于要求全部文本块均
    可编码的调用方。区域准备流程用prepare_table_chunks保留局部结果。
    """
    result = prepare_table_chunks(table, count_tokens=count_tokens, tokenizer_profile=tokenizer_profile,
                                  max_tokens=max_tokens, max_rows=max_rows)
    if result.skipped_ranges:
        raise ValueError(f"Indivisible table row ranges exceed the chunk budget: {result.skipped_ranges}")
    return result.chunks


def chunk_table_image(
    table: TableRecord, page: PageRecord, region: RegionRecord, *,
    count_tokens: Callable[[str], int], tokenizer_profile: str, max_tokens: int = 480,
    transcription: RegionTranscription | None = None, include_region_text: bool = True,
) -> EvidenceChunk:
    """为原表截图建立独立视觉检索入口，附预算内的真实文字材料。

    Args:
        table: 同一页面、区域的规范或image_only表格。
        page: 所属页面。
        region: 保存原截图的区域。
        count_tokens: 文本编码器的实际计数规则。
        tokenizer_profile: 计数版本引用。
        max_tokens: 图片附带检索文字的完整预算。
        transcription: 原有区域转录，只有单表区域应附此材料。
        include_region_text: 是否允许附区域文字，多表共享区域时应关闭。

    Returns:
        table_image块，截图资源始终保留。文字超限仅省略本次检索
        表示中的片段并标记，原转录不变；无真实文字时为空文本及0
        长度，后续仅走图像编码，不能填占位词冒充图片描述。

    Raises:
        ValueError: 身份、配置或计数结果无效。
    """
    if type(max_tokens) is not int or max_tokens < 1 or not callable(count_tokens):
        raise ValueError("Invalid image text budget or tokenizer")
    if not isinstance(tokenizer_profile, str) or not tokenizer_profile.strip():
        raise ValueError("A tokenizer profile is required")
    if type(include_region_text) is not bool:
        raise ValueError("include_region_text must be a boolean")
    if ((table.doc_id, table.build_id) != (page.doc_id, page.build_id)
            or table.page_ids != (page.page_id,) or region.page_id != page.page_id
            or region.region_id not in table.region_refs or region.asset_id not in table.crop_asset_ids):
        raise ValueError("Table image sources must belong to this page and region")
    if transcription is not None and transcription.region_id != region.region_id:
        raise ValueError("Image transcription must match the table region")
    pieces = []
    if table.title:
        pieces.append("表名：" + table.title)
    pieces.extend("表头：" + _cell_text(c) for c in table.cells if c.role == "header")
    pieces.extend("单位：" + unit for _, unit in table.column_units)
    pieces.extend("口径：" + note for note in table.unit_notes)
    if transcription is not None and include_region_text:
        if transcription.selected_text:
            pieces.extend("区域文字：" + line for line in transcription.selected_text.splitlines() if line.strip())
        else:
            pieces.extend("原生候选（待复核）：" + line for line in transcription.native_text.splitlines() if line.strip())
            pieces.extend("OCR候选（待复核）：" + line.text for line in transcription.ocr_lines if line.text.strip())
    elif include_region_text and region.text.strip():
        usable = bool(region.quality.native_block_qualities) and all(
            item.status == "usable" for item in region.quality.native_block_qualities
        )
        prefix = "原生区域文字：" if usable else "原生候选（待复核）："
        pieces.extend(prefix + line for line in region.text.splitlines() if line.strip())
    quality = set(table.issues) | set(table.warnings) | {
        "visual_evidence", "schema_" + table.schema_status, "completeness_" + table.completeness,
    }
    selected, count = [], 0
    for piece in dict.fromkeys(pieces):
        text = "\n".join(selected + [piece])
        size = count_tokens(text)
        if type(size) is not int or size <= 0:
            raise ValueError("Tokenizer must return a positive integer for nonempty text")
        if size <= max_tokens:
            selected.append(piece)
            count = size
        else:
            quality.add("image_text_budget_limited")
    if not selected:
        quality.add("image_without_text")
    reference = DocumentSourceRef(page.doc_id, page.build_id, page.page_id, page.page_number,
                                   region.bbox_norm, region.region_id, table.table_id)
    return EvidenceChunk(
        f"{table.table_id}:image", page.doc_id, page.build_id, page.page_id, "table_image",
        "\n".join(selected), (reference,), table.crop_asset_ids, (table.title,) if table.title else (),
        table.table_id, None, tuple(sorted(quality)), count, tokenizer_profile,
    )

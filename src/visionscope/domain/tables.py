"""表格规范记录，保留原文、核对状态、单位和单元格来源。

结构草稿经原生/OCR关联与表头规范化后形成这些对象；查询工具
只在所需格值、单位及关系满足条件时计算，不直接消费OCR行文本。
"""

from dataclasses import dataclass
from typing import Tuple

from visionscope.domain.documents import OCRLine, TextSelection, RegionTranscription, TableGrid
from visionscope.domain.evidence import DocumentSourceRef, EvidenceChunk


@dataclass(frozen=True)
class CellRecord:
    """只出现一次的物理单元格及可追溯的规范值。

    Attributes:
        cell_id: 表内单元格标识。
        table_id: 所属表格。
        row_index: 0基起始行。
        col_index: 0基起始列。
        rowspan: 跨行数。
        colspan: 跨列数。
        role: unassigned、header、row_key或data。
        header_path: 明确表头范围内的列标签路径。
        row_key: 明确行标签列中的文字。
        raw_text: 选定的原始文字，未选定时保留原生候选。
        native_text: 原生提取文字。
        ocr_lines: 唯一关联到该格的OCR行。
        selection: 两路核对结果。
        normalized_value: 精确十进制字符串，未确定数值时为None。
        unit: 原文或调用方明确给出的单位，不自动换算。
        value_status: value/text/missing/unknown/conflict/review。
        source_refs: 包含页面、区域和单元格位置的来源。
        declared_unit: 调用方明确的列单位，保留以核对原文单位冲突。
        issues: 影响本物理格的结构/几何/关联问题。
    """

    cell_id: str
    table_id: str
    row_index: int
    col_index: int
    rowspan: int
    colspan: int
    role: str
    header_path: Tuple[str, ...]
    row_key: str | None
    raw_text: str
    native_text: str
    ocr_lines: Tuple[OCRLine, ...]
    selection: TextSelection
    normalized_value: str | None
    unit: str | None
    value_status: str
    source_refs: Tuple[DocumentSourceRef, ...]
    declared_unit: str | None = None
    issues: Tuple[str, ...] = ()


@dataclass(frozen=True)
class TableRecord:
    """可供后续检索与计算选择证据的规范表格。

    Attributes:
        table_id: 表格标识。
        doc_id: 所属文档。
        build_id: 所属构建。
        page_ids: 来源页面。
        region_refs: 来源区域。
        crop_asset_ids: 截图资源。
        cells: 物理单元格记录，合并格不展开重复值。
        header_paths: 每个逻辑列的表头路径。
        row_count: 逻辑行数。
        col_count: 逻辑列数。
        header_row_count: 调用方明确的表头行数。
        row_key_column: 明确的行标签列，可为空。
        title: 有来源依据的表名，可为空。
        unit_notes: 调用方提供的单位/口径说明。
        parse_status: parsed或partial，格值仍需按value_status检查。
        issues: 结构、核对、表头及关联问题。
        unassigned_ocr_lines: 未唯一关联的原始OCR行。
        raw_html: 可选视觉结构HTML，原生路径为空。
        continuation_links: 经上层确认的续表标识，候选关系不自动写入。
        column_units: 调用方提供的列单位配置，保留以供复核。
        structure_score: 可选视觉结构模型分数，不代表单元格值正确率。
        warnings: 表级提示，不自动阻断全部格值。
        completeness: complete或uncertain，表示集合完整性。
        schema_status: explicit、heuristic或unresolved，记录配置采用方式。
        schema_evidence: 已保留的配置候选格级依据。
    """

    table_id: str
    doc_id: str
    build_id: str
    page_ids: Tuple[str, ...]
    region_refs: Tuple[str, ...]
    crop_asset_ids: Tuple[str, ...]
    cells: Tuple[CellRecord, ...]
    header_paths: Tuple[Tuple[str, ...], ...]
    row_count: int
    col_count: int
    header_row_count: int
    row_key_column: int | None
    title: str | None
    unit_notes: Tuple[str, ...]
    parse_status: str
    issues: Tuple[str, ...]
    unassigned_ocr_lines: Tuple[OCRLine, ...]
    raw_html: str | None = None
    continuation_links: Tuple[str, ...] = ()
    column_units: Tuple[Tuple[int, str], ...] = ()
    structure_score: float | None = None
    warnings: Tuple[str, ...] = ()
    completeness: str = "uncertain"
    schema_status: str = "unresolved"
    schema_evidence: Tuple["TableSchemaEvidence", ...] = ()


@dataclass(frozen=True)
class TableSchemaEvidence:
    """配置候选的格级依据，可沿cell_ids读取文字与页面位置。

    Attributes:
        field: header_row_count、row_key_column或column_unit。
        value: 建议值的文字表示，列单位使用“列索引:单位”。
        cell_ids: 支持该建议的物理格标识，不重复合并格。
        rule: 产生候选的规则名称，不表示语义确认。
    """

    field: str
    value: str
    cell_ids: Tuple[str, ...]
    rule: str


@dataclass(frozen=True)
class TableSchemaProposal:
    """从已核对文字提出的表格配置，由构建入口按采用策略处理。

    Attributes:
        table_id: 候选所属表格，禁止跨表复用。
        header_row_count: 顶部表头行数候选，未知为None。
        row_key_column: 唯一行标签列候选，未知或多候选为None。
        column_units: 从表头明确单位得到的列配置，不猜币种/倍率。
        evidence: 各字段的格级依据及规则。
        issues: 未确定、冲突或需要复核的原因。
        status: candidate、review或unresolved；规则采用记heuristic。
    """

    table_id: str
    header_row_count: int | None
    row_key_column: int | None
    column_units: Tuple[Tuple[int, str], ...]
    evidence: Tuple[TableSchemaEvidence, ...]
    issues: Tuple[str, ...]
    status: str


@dataclass(frozen=True)
class TableSchemaConfig:
    """调用方提供的单表配置，按grid_id选择，避免误用于同区其他表。

    Attributes:
        header_row_count: 明确表头行数；None启用规则候选。
        row_key_column: 明确的行标签列。
        column_units: 逻辑列单位的键值对，不在此换算。
        title: 有依据的表名。
        unit_notes: 原单位/口径说明。
    """

    header_row_count: int | None = None
    row_key_column: int | None = None
    column_units: Tuple[Tuple[int, str], ...] = ()
    title: str | None = None
    unit_notes: Tuple[str, ...] = ()


@dataclass(frozen=True)
class TableChunkingResult:
    """可用行组块与超限范围，原表内容继续完整保存。

    Attributes:
        chunks: 预算内的行组检索块。
        skipped_ranges: 0基左闭右开、未进入文本编码的原子行组。
    """

    chunks: Tuple[EvidenceChunk, ...]
    skipped_ranges: Tuple[Tuple[int, int], ...] = ()


@dataclass(frozen=True)
class TablePreparationIssue:
    """一次区域表格准备中的问题，不混淆技术失败和结构缺失。

    Attributes:
        code: 稳定问题码。
        stage: structure、ocr、normalization或chunking。
        severity: warning或error。
        grid_id: 可定位的网格，区域级问题为空。
        detail: 不包含内部路径或原始文档的简短诊断。
    """

    code: str
    stage: str
    severity: str
    grid_id: str | None
    detail: str


@dataclass(frozen=True)
class TablePreparationResult:
    """建库阶段单个表格区域的完整交付，不发布知识索引。

    Attributes:
        region_id: 来源区域。
        tables: 规范表或保留截图的image_only表。
        chunks: 行组块及每表一个视觉块。
        transcription: 复用或本次取得的区域转录。
        candidate_grids: 保留原生与视觉候选，便于复查选择。
        selected_backend: native、visual或none。
        status: parsed、partial或image_only。
        execution_status: succeeded或degraded，技术错误单独表达。
        issues: 阶段问题及超限说明。
        skipped_ranges: 各table_id未进入文本编码的行范围。
    """

    region_id: str
    tables: Tuple[TableRecord, ...]
    chunks: Tuple[EvidenceChunk, ...]
    transcription: RegionTranscription | None
    candidate_grids: Tuple[TableGrid, ...]
    selected_backend: str
    status: str
    execution_status: str
    issues: Tuple[TablePreparationIssue, ...]
    skipped_ranges: Tuple[Tuple[str, int, int], ...] = ()


@dataclass(frozen=True)
class TableContinuationCandidate:
    """有明确续表线索的邻页关系候选，不自动合并数值或确认计算口径。

    Attributes:
        previous_table_id: 前页表格。
        next_table_id: 后页表格。
        reasons: 邻页、标题线索和列结构一致等依据。
        status: candidate或ambiguous，下游不能当成已确认关系。
    """

    previous_table_id: str
    next_table_id: str
    reasons: Tuple[str, ...]
    status: str = "candidate"

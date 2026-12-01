"""文档准备交付契约，连接解析结果与后续持久化/索引构建。

只保存可序列化材料、来源关系和阶段问题，不携带模型或数据库句柄。
"""

from dataclasses import dataclass
from typing import Tuple

from visionscope.domain.documents import (
    BuildContext, SourceFile, PageRecord, RegionRecord, RegionTranscription, TableGrid,
)
from visionscope.domain.evidence import DocumentSourceRef, EvidenceChunk
from visionscope.domain.tables import TableRecord, TableContinuationCandidate


@dataclass(frozen=True)
class RegionAssociation:
    """有来源的区域关系，几何候选与实际转录复用分别记录。

    Attributes:
        source_region_id: 图注或提供OCR的父区域。
        target_region_id: 图片/表格或复用OCR的子区域。
        kind: caption_of或ocr_from。
        status: heuristic、ambiguous或derived。
        reasons: 关系依据，不能取代语义或计算口径确认。
    """

    source_region_id: str
    target_region_id: str
    kind: str
    status: str
    reasons: Tuple[str, ...]


@dataclass(frozen=True)
class PreparationIssue:
    """文档准备过程的定位问题，与最终回答是否充分分开。

    Attributes:
        code: 稳定问题码。
        stage: layout、ocr、titles、prose、table或validation等阶段。
        severity: warning或error。
        page_id: 可定位页面。
        region_id: 可定位区域。
        detail: 不包含内部路径的简短诊断。
        source_range: 对应字符/表行的0基左闭右开范围。
        table_id: 范围属于表格时的表格标识。
    """

    code: str
    stage: str
    severity: str
    page_id: str | None = None
    region_id: str | None = None
    detail: str = ""
    source_range: Tuple[int, int] | None = None
    table_id: str | None = None


@dataclass(frozen=True)
class PreparedDocument:
    """完整PDF准备材料，交给知识构建而非直接发布。

    Attributes:
        source: 已登记原文件身份。
        context: 同构建解析/索引配置身份。
        pages: 包括无文字或检测失败页的页面材料。
        regions: 原始区域及必要整页保底区域。
        transcriptions: 已选文字及所有取得的OCR原始结果。
        tables: 规范表或image_only表。
        chunks: 正文、辅助文字及视觉检索表示。
        assets: 原文件、页图、区域图等资源身份清单。
        associations: 图注及OCR复用关系。
        title_sources: 区域对应的有依据标题来源。
        candidate_grids: 原生/视觉表格结构材料。
        continuations: 尚待确认的续表候选。
        issues: 可定位的阶段问题及未编码范围。
        quality: 构建级质量线索。
        execution_status: succeeded或degraded，不等于已发布索引。
    """

    source: SourceFile
    context: BuildContext
    pages: Tuple[PageRecord, ...]
    regions: Tuple[RegionRecord, ...]
    transcriptions: Tuple[RegionTranscription, ...]
    tables: Tuple[TableRecord, ...]
    chunks: Tuple[EvidenceChunk, ...]
    assets: Tuple[str, ...]
    associations: Tuple[RegionAssociation, ...]
    title_sources: Tuple[Tuple[str, Tuple[DocumentSourceRef, ...]], ...]
    candidate_grids: Tuple[TableGrid, ...]
    continuations: Tuple[TableContinuationCandidate, ...]
    issues: Tuple[PreparationIssue, ...]
    quality: Tuple[str, ...]
    execution_status: str


@dataclass(frozen=True)
class PreparedReceipt:
    """规范材料保存凭据，表示草稿持久化，不表示索引已发布。

    Attributes:
        build_id: 保存的构建身份。
        content_hash: 规范JSON内容摘要。
        page_count: 页面数量。
        region_count: 区域数量。
        table_count: 表格数量。
        chunk_count: 检索块数量。
        reused: 是否复用完全相同的已存材料。
        format_version: 存储格式版本，独立于解析配置身份。
    """

    build_id: str
    content_hash: str
    page_count: int
    region_count: int
    table_count: int
    chunk_count: int
    reused: bool
    format_version: int = 1

"""检索候选、工具证据和最终回答材料的数据结构。

承载原始来源、图像资源及计算依据，供检索、工具和回答模块交接。
来源身份和内容表示分开保存，不包含第三方SDK对象。
"""

from dataclasses import dataclass
from typing import Tuple


@dataclass(frozen=True)
class DocumentSourceRef:
    """可定位到文档页面及单元格的来源引用。

    Attributes:
        doc_id: 逻辑文档标识。
        build_id: 构建版本标识。
        page_id: 页面标识。
        page_number: 1基页码。
        bbox_norm: 显示整页的归一化位置。
        region_id: 可选区域标识。
        table_id: 可选表格标识。
        cell_id: 可选单元格标识。
        source_kind: 来源类型，固定为document。
    """

    doc_id: str
    build_id: str
    page_id: str
    page_number: int
    bbox_norm: Tuple[float, float, float, float]
    region_id: str | None = None
    table_id: str | None = None
    cell_id: str | None = None
    source_kind: str = "document"


@dataclass(frozen=True)
class WebSourceRef:
    """本次查询网页片段身份，抓取时点不冒充发布时间。"""

    web_id: str
    url: str
    title: str
    fetched_at: str
    content_kind: str
    content_hash: str
    published_at: str | None = None
    source_kind: str = "web"


@dataclass(frozen=True)
class UserImageSourceRef:
    """会话内上传图片身份，不包含本地路径或跨会话读取权限。"""

    image_id: str
    source_kind: str = "user_image"


@dataclass(frozen=True)
class EvidenceChunk:
    """编码前的检索表示，原始表格与来源仍独立保存。

    Attributes:
        chunk_id: 同一构建及切分范围内稳定的标识。
        doc_id: 文档标识。
        build_id: 构建版本。
        page_id: 来源页，当前表格块为单页。
        kind: 表格行组为table_rows。
        retrieval_text: 包含表头/单位的检索文字，不是计算数据源。
        source_refs: 本块涉及的物理格来源。
        asset_ids: 原表截图引用。
        title_path: 已知标题路径。
        parent_table_id: 原规范表格标识。
        row_range: 0基、左闭右开的数据行范围。
        quality: 需随候选保留的质量状态。
        token_count: 使用声明计数器取得的实际输入长度。
        tokenizer_profile: tokenizer及特殊token计数规则的版本引用。
        text_range: 正文在选定原文中的0基左闭右开字符范围，非PDF字形坐标。
        primary_region_id: 主体区域，标题/图注作为附加来源时仍能定位原文范围。
    """

    chunk_id: str
    doc_id: str
    build_id: str
    page_id: str
    kind: str
    retrieval_text: str
    source_refs: Tuple[DocumentSourceRef, ...]
    asset_ids: Tuple[str, ...]
    title_path: Tuple[str, ...]
    parent_table_id: str | None
    row_range: Tuple[int, int] | None
    quality: Tuple[str, ...]
    token_count: int
    tokenizer_profile: str
    text_range: Tuple[int, int] | None = None
    primary_region_id: str | None = None


@dataclass(frozen=True)
class TextChunkingResult:
    """正文切分结果及未进入文字编码的范围，原材料由区域/转录保留。

    Attributes:
        chunks: 完整预算内的正文块。
        status: chunked、partial、review、empty或deferred。
        issues: 未确定及超限原因。
        unrepresented_ranges: 选定原文中未编码的字符范围。
    """

    chunks: Tuple[EvidenceChunk, ...]
    status: str
    issues: Tuple[str, ...] = ()
    unrepresented_ranges: Tuple[Tuple[int, int], ...] = ()


@dataclass(frozen=True)
class ProsePreparationResult:
    """单页正文交付；表格、图片与标题材料仍由文档协调层分别处理。

    Attributes:
        chunks: 正文检索块，不将不同区域交叉拼接。
        region_results: 每个正文区域的状态与范围。
        duplicate_links: 同源同文区域到保留区域的对应，不删除原区域。
    """

    chunks: Tuple[EvidenceChunk, ...]
    region_results: Tuple[Tuple[str, TextChunkingResult], ...]
    duplicate_links: Tuple[Tuple[str, str], ...] = ()


@dataclass(frozen=True)
class RelatedChunks:
    """同版本原始锚点及有结构依据的关联块，问题保留明确原因。"""

    anchor: EvidenceChunk
    relations: Tuple[Tuple[EvidenceChunk, str], ...]
    issues: Tuple[str, ...] = ()

"""索引保存与按构建搜索的交付对象。

索引凭据不代表构建已发布；候选只携带身份与路内分数，
后续检索负责融合，证据准备负责读取原块与来源。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class IndexReceipt:
    """索引草稿的保存凭据，包含内容摘要和实际记录数量。"""

    build_id: str
    content_hash: str
    vector_count: int
    keyword_chunk_count: int
    reused: bool
    format_version: int = 1


@dataclass(frozen=True)
class IndexHit:
    """单路搜索候选；score仅在同一次路内搜索中比较。"""

    build_id: str
    chunk_id: str
    score: float
    space_id: str | None = None
    asset_id: str | None = None

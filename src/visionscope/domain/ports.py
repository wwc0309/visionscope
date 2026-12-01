"""模型、解析、存储与网络能力的公共接口。

定义业务组件需要的输入输出协议，供基础适配层实现。
接口使用规范对象，避免向业务层暴露供应商SDK和数据库连接。
"""

from pathlib import Path
from typing import Protocol, Sequence, Tuple

from visionscope.domain.documents import (
    BuildContext, LayoutRegion, NativeTableGrid, OCRLine, PageRecord, PdfPageText, RegionRecord,
    SourceFile, StoredAsset, TableGrid,
)
from visionscope.domain.prepared import PreparedDocument, PreparedReceipt
from visionscope.domain.evidence import EvidenceChunk
from visionscope.domain.tables import TableRecord
from visionscope.domain.embeddings import EncodingBatch, EncodingSpace, EncodedDocument
from visionscope.domain.indexes import IndexReceipt, IndexHit
from visionscope.domain.knowledge import KnowledgeSnapshot, PublicationReceipt
from visionscope.domain.retrieval import RerankBatch
from visionscope.domain.context import EvidenceBudget
from visionscope.domain.querying import ModelReply
from visionscope.domain.web import SearchHit


class SourceAssetStore(Protocol):
    """保存源文件或派生图像，并提供规范资源信息。"""

    def save_source(self, file_path: Path, *, max_bytes: int) -> StoredAsset:
        """接收暂存路径和大小上限，返回资源标识及文件元数据。"""
        ...

    def get_path(self, asset_id: str) -> Path:
        """接收获准读取的资源标识，返回内部文件路径。"""
        ...


class PdfReader(Protocol):
    """提供PDF原生文字、几何信息与显示页图的读取能力。"""

    def read(self, source: SourceFile) -> Tuple[PdfPageText, ...]:
        """接收已获准访问的PDF来源，返回按1基页码排列的页面材料。"""
        ...


class PagePreparer(Protocol):
    """将已登记的PDF或图片转成统一页面，不在下游重复媒体分支。"""

    def prepare_pages(self, source: SourceFile, context: BuildContext) -> Tuple[PageRecord, ...]:
        """返回同构建规范页面、原生材料和持久视觉资源。"""
        ...


class LayoutDetector(Protocol):
    """将显示页图转换为带类型、位置和检测分数的区域。"""

    def detect(self, page: PageRecord) -> Tuple[LayoutRegion, ...]:
        """接收获准读取的规范页面，返回同一显示坐标系的区域候选。"""
        ...


class RegionOCR(Protocol):
    """识别已保存区域图中的文字，返回显示整页坐标。"""

    def recognize(self, page: PageRecord, region: RegionRecord) -> Tuple[OCRLine, ...]:
        """接收同一页面的区域记录，返回原始文字、分数与页级位置。"""
        ...


class NativeTableReader(Protocol):
    """从原生PDF表线提取候选网格，不推断数值和表头含义。"""

    def extract(
        self, source: SourceFile, page: PageRecord, region: RegionRecord
    ) -> Tuple[NativeTableGrid, ...]:
        """接收同一构建的来源及区域，返回所有候选网格。"""
        ...


class VisualTableReader(Protocol):
    """从区域截图恢复候选结构，无表格结果时返回None。"""

    def extract(self, page: PageRecord, region: RegionRecord) -> TableGrid | None:
        """接收已保存截图的同页区域，返回未检查的共同网格。"""
        ...


class BuildCatalog(Protocol):
    """提供逻辑文档查询和构建登记能力。"""

    def contains_document(self, doc_id: str) -> bool:
        """接收文档标识，返回逻辑文档是否已经登记。"""
        ...

    def register(
        self, source: SourceFile, context: BuildContext
    ) -> Tuple[SourceFile, BuildContext]:
        """接收规范对象，返回新登记或同条件的既有构建。"""
        ...

    def get(self, build_id: str) -> Tuple[SourceFile, BuildContext]:
        """接收构建标识，返回对应文件和上下文。"""
        ...


class PreparedStore(Protocol):
    """按构建保存不可覆盖的规范草稿，读取范围由上层授权。"""

    def save(self, document: PreparedDocument) -> PreparedReceipt:
        """原子保存规范材料；相同内容复用，不同内容拒绝覆盖。"""
        ...

    def load(self, build_id: str) -> PreparedDocument:
        """按明确构建身份完整恢复，缺失或损坏明确报错。"""
        ...

    def get_chunks(self, build_id: str, chunk_ids: Tuple[str, ...]) -> Tuple[EvidenceChunk, ...]:
        """返回指定构建的块，顺序与输入一致，缺任一项报错。"""
        ...

    def get_table(self, build_id: str, table_id: str) -> TableRecord:
        """返回指定构建中的完整规范表，不从Markdown重建。"""
        ...


class TextEncoder(Protocol):
    """同时提供分块计数与文本编码的固定配置。"""

    @property
    def space(self) -> EncodingSpace:
        """返回文本向量的固定模型及预处理身份。"""
        ...

    @property
    def tokenizer_profile(self) -> str:
        """包含实际tokenizer版本及特殊token计数规则。"""
        ...

    @property
    def max_tokens(self) -> int:
        """接受的完整输入长度上限，不代表自动截断长度。"""
        ...

    def count_tokens(self, text: str) -> int:
        """返回不截断且包含特殊token的输入长度。"""
        ...

    def encode_texts(self, texts: Sequence[str]) -> EncodingBatch:
        """按输入顺序编码非空文字，超限显式报错。"""
        ...


class VisionEncoder(Protocol):
    """提供同一对齐空间内的文字和图片编码。"""

    @property
    def space(self) -> EncodingSpace:
        """返回文字及图片共同使用的空间身份。"""
        ...

    def encode_texts(self, texts: Sequence[str]) -> EncodingBatch:
        """为图文检索编码查询文字，不使用BGE向量替代。"""
        ...

    def encode_images(self, asset_ids: Sequence[str]) -> EncodingBatch:
        """读取获准资源并按输入顺序编码，失败不伪造向量。"""
        ...


class BuildIndexStore(Protocol):
    """保存完整索引草稿；读取范围由知识库快照/应用层提供。"""

    def save(self, document: PreparedDocument, encoded: EncodedDocument) -> IndexReceipt:
        """原子保存同构建完整向量及词项，缺必要表示报错。"""
        ...

    def load(self, build_id: str) -> EncodedDocument:
        """校验索引及词项后恢复向量，缺失或损坏明确报错。"""
        ...

    def search_vector(self, build_ids: Tuple[str, ...], space: EncodingSpace,
                      vector: Tuple[float, ...], *, modality: str, top_k: int,
                      chunk_kinds: Tuple[str, ...] | None = None) -> Tuple[IndexHit, ...]:
        """仅在明确构建及兼容空间内搜索；不代替发布/访问检查。"""
        ...

    def search_keywords(self, build_ids: Tuple[str, ...], query: str, *, top_k: int) -> Tuple[IndexHit, ...]:
        """在所选完整语料上计算BM25，空范围不扩大全库。"""
        ...


class PublicationStore(Protocol):
    """校验完整产物、切换活动版本并登记不可变查询视图。"""

    def publish(self, build_id: str, *, expected_active_build_id: str | None) -> PublicationReceipt:
        """仅在活动版本仍符合预期时发布，失败保留旧活动版本。"""
        ...

    def open_snapshot(self, doc_ids: Tuple[str, ...], *, access_scope: Tuple[str, ...]) -> KnowledgeSnapshot:
        """原子固定获准文档的已发布构建，空列表不扩大全库。"""
        ...

    def get_snapshot(self, snapshot_id: str, *, access_scope: Tuple[str, ...]) -> KnowledgeSnapshot:
        """恢复已登记视图并按当前权限重检，拒绝越权读取。"""
        ...


class TextReranker(Protocol):
    """对完整问题/段落对评分，超限保留明确未评分状态。"""

    def score(self, question: str, passages: Sequence[str]) -> RerankBatch:
        """同序返回相关性logit及完整句对长度，不修改证据。"""
        ...


class JsonModel(Protocol):
    """受限JSON规划/评估/回答端口，所有调用共用应用账本。"""

    counter_profile: str

    def count_input(self, text: str, asset_ids: Tuple[str, ...]) -> int:
        """计入完整聊天模板及实际图像处理，返回证据输入长度。"""
        ...

    def complete(self, task: str, payload: str, asset_ids: Tuple[str, ...], *,
                 control, budget: EvidenceBudget) -> ModelReply:
        """一次调用返回JSON文本，超限或失败显式抛错，不隐式重试。"""
        ...


class SearchProvider(Protocol):
    """返回有限搜索摘要，正文下载由独立受控抓取组件执行。"""

    def search(self, query: str, *, limit: int, timeout: float) -> Tuple[SearchHit, ...]:
        """接收已允许公开的查询，返回URL、标题、摘要及可选日期。"""
        ...

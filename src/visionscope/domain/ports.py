"""模型、解析、存储与网络能力的公共接口。

定义业务组件需要的输入输出协议，供基础适配层实现。
接口使用规范对象，避免向业务层暴露供应商SDK和数据库连接。
"""

from pathlib import Path
from typing import Protocol, Tuple

from visionscope.domain.documents import (
    BuildContext, LayoutRegion, NativeTableGrid, OCRLine, PageRecord, PdfPageText, RegionRecord,
    SourceFile, StoredAsset, TableGrid,
)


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

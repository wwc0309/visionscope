"""模型、解析、存储与网络能力的公共接口。

定义业务组件需要的输入输出协议，供基础适配层实现。
接口使用规范对象，避免向业务层暴露供应商SDK和数据库连接。
"""

from pathlib import Path
from typing import Protocol, Tuple

from visionscope.domain.documents import BuildContext, SourceFile, StoredAsset


class SourceAssetStore(Protocol):
    """保存源文件或派生图像，并提供规范资源信息。"""

    def save_source(self, file_path: Path, *, max_bytes: int) -> StoredAsset:
        """接收暂存路径和大小上限，返回资源标识及文件元数据。"""
        ...

    def get_path(self, asset_id: str) -> Path:
        """接收获准读取的资源标识，返回内部文件路径。"""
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

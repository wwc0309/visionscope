"""管理文档构建的暂存、校验及一致发布。

接收源文件或规范文档，协调持久化与编码后返回构建结果。
源文件接收由资源存储和构建登记接口协作完成。
"""

from pathlib import Path
from typing import Optional, Tuple
from uuid import uuid4

from visionscope.domain.documents import BuildContext, SourceFile
from visionscope.domain.ports import BuildCatalog, SourceAssetStore


class BuildManager:
    """协调原文件保存、文档身份分配和构建登记。"""

    def __init__(
        self,
        assets: SourceAssetStore,
        catalog: BuildCatalog,
        *,
        max_source_bytes: int = 50 * 1024 * 1024,
    ) -> None:
        """配置构建管理器所依赖的资源和登记能力。

        Args:
            assets: 原文件资源存储。
            catalog: 文档与构建登记服务。
            max_source_bytes: 允许接收的最大文件字节数。

        Raises:
            ValueError: 文件大小上限不是正整数。
        """
        if type(max_source_bytes) is not int or max_source_bytes < 1:
            raise ValueError("max_source_bytes must be a positive integer")
        self._assets = assets
        self._catalog = catalog
        self._max_source_bytes = max_source_bytes

    def begin_build(
        self,
        file_path: Path,
        *,
        parser_profile: str,
        index_profile: str,
        target_doc_id: Optional[str] = None,
        schema_version: int = 1,
    ) -> Tuple[SourceFile, BuildContext]:
        """接收完成上传的文件并取得对应构建登记。

        Args:
            file_path: 上传完成的本地暂存文件路径。
            parser_profile: 本次解析与分块配置的版本化标识。
            index_profile: 本次嵌入与索引配置的版本化标识。
            target_doc_id: 更新的既有逻辑文档；省略时新建逻辑文档。
            schema_version: 规范数据契约的版本号。

        Returns:
            最终登记的源文件与上下文，相同文档、内容和配置复用既有构建。

        Raises:
            ValueError: 文档标识、配置、版本或源文件初检不合法。
            KeyError: 指定更新的逻辑文档未登记。
            OSError: 文件保存失败。

        存储与登记接口的其他异常交由应用层统一处理。
        """
        if target_doc_id is None:
            doc_id = f"doc_{uuid4().hex}"
        else:
            if not isinstance(target_doc_id, str) or not target_doc_id.strip():
                raise ValueError("target_doc_id must be a non-empty string")
            if not self._catalog.contains_document(target_doc_id):
                raise KeyError(f"Document not found: {target_doc_id}")
            doc_id = target_doc_id

        build_id = f"build_{uuid4().hex}"
        context = BuildContext(
            build_id=build_id,
            workspace_ref=f"workspace_{build_id}",
            parser_profile=parser_profile,
            index_profile=index_profile,
            schema_version=schema_version,
        )
        asset = self._assets.save_source(
            file_path, max_bytes=self._max_source_bytes
        )
        source = SourceFile(
            doc_id=doc_id,
            build_id=build_id,
            asset_id=asset.asset_id,
            display_name=asset.metadata.display_name,
            content_hash=asset.metadata.content_hash,
            media_type=asset.metadata.media_type,
        )
        # 使用登记册的返回值，确保复用时沿用既有构建及工作区。
        return self._catalog.register(source, context)

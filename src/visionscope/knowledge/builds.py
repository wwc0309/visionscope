"""管理文档构建的暂存、校验及一致发布。

接收源文件或规范文档，协调持久化与编码后返回构建结果。
源文件接收由资源存储和构建登记接口协作完成。
"""

from pathlib import Path
from typing import Optional, Tuple
from uuid import uuid4

from visionscope.domain.documents import BuildContext, SourceFile
from visionscope.domain.ports import BuildCatalog, SourceAssetStore, PreparedStore, BuildIndexStore, PublicationStore
from visionscope.domain.knowledge import PublicationReceipt
from visionscope.domain.embeddings import EncodedDocument
from visionscope.domain.indexes import IndexReceipt
from visionscope.domain.prepared import PreparedDocument, PreparedReceipt
from visionscope.domain.validation import validate_prepared_structure


class BuildManager:
    """协调源文件登记、规范材料恢复及索引草稿保存。"""

    def __init__(
        self,
        assets: SourceAssetStore,
        catalog: BuildCatalog,
        *,
        max_source_bytes: int = 50 * 1024 * 1024,
        prepared_store: PreparedStore | None = None,
        index_store: BuildIndexStore | None = None,
        publication_store: PublicationStore | None = None,
    ) -> None:
        """配置构建管理器所依赖的资源和登记能力。

        Args:
            assets: 原文件资源存储。
            catalog: 文档与构建登记服务。
            max_source_bytes: 允许接收的最大文件字节数。
            prepared_store: 规范草稿存储端口，接收原文件时可暂不配置。
            index_store: 向量及关键词草稿存储，保存索引时需配置。
            publication_store: 完整校验及活动版本事务发布端口。

        Raises:
            ValueError: 文件大小上限不是正整数。
        """
        if type(max_source_bytes) is not int or max_source_bytes < 1:
            raise ValueError("max_source_bytes must be a positive integer")
        self._assets = assets
        self._catalog = catalog
        self._max_source_bytes = max_source_bytes
        self._prepared_store = prepared_store
        self._index_store = index_store
        self._publication_store = publication_store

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

    def save_prepared(self, document: PreparedDocument) -> PreparedReceipt:
        """校验同构建及资源后保存规范草稿，不发布检索索引。

        Args:
            document: DocumentPreparer返回的完整材料。

        Returns:
            已保存草稿的数量、摘要和复用凭据。

        Raises:
            RuntimeError: 未配置材料存储。
            ValueError: 材料、登记身份或已存版本冲突。
            KeyError: 构建尚未登记。
            OSError: 原文件/页图/区域图缺失。
        """
        if self._prepared_store is None:
            raise RuntimeError("Configure a prepared store before saving material")
        registered_source, registered_context = self._catalog.get(document.source.build_id)
        if (document.source, document.context) != (registered_source, registered_context):
            raise ValueError("Prepared source and context must match the registered build")
        validate_prepared_structure(document)
        for asset in document.assets:
            self._assets.get_path(asset)
        return self._prepared_store.save(document)

    def load_prepared(self, build_id: str) -> PreparedDocument:
        """恢复已登记构建的完整材料，并确认引用资源仍存在。

        Args:
            build_id: 明确的构建身份，不使用最后一次上传作为默认值。

        Returns:
            可直接交给后续编码/索引的规范材料，无需重新解析或OCR。

        Raises:
            RuntimeError: 未配置材料存储。
            KeyError: 构建或材料未保存。
            ValueError: 格式、摘要、登记或来源不一致。
            OSError: 资源缺失。
        """
        if self._prepared_store is None:
            raise RuntimeError("Configure a prepared store before loading material")
        source, context = self._catalog.get(build_id)
        document = self._prepared_store.load(build_id)
        if (document.source, document.context) != (source, context):
            raise ValueError("Restored material does not match the registered build")
        for asset in document.assets:
            self._assets.get_path(asset)
        return document

    def save_index(self, encoded: EncodedDocument) -> IndexReceipt:
        """恢复同构建规范材料并保存完整索引草稿。

        Args:
            encoded: DocumentEncoder返回的同构建向量，不在此重新编码。

        Returns:
            索引保存凭据，不切换活动版本或将状态改为published。

        Raises:
            RuntimeError: 未配置规范材料或索引存储。
            ValueError: 来源、向量空间或覆盖不一致。
            KeyError: 对应材料尚未登记/保存。
            OSError: 引用的原文件或图像资源缺失。
        """
        if self._index_store is None:
            raise RuntimeError("Configure an index store before saving an index")
        document = self.load_prepared(encoded.build_id)
        return self._index_store.save(document, encoded)

    def publish(self, build_id: str, *, expected_active_build_id: str | None = None) -> PublicationReceipt:
        """将已保存的构建发布为活动版本，更新时明确提供预期旧版本。

        Args:
            build_id: 完成规范材料与索引草稿保存的构建。
            expected_active_build_id: 首次为None，更新时为读取到的旧活动构建。

        Returns:
            发布提交凭据；同一活动构建重复发布可复用。

        Raises:
            RuntimeError: 未配置发布端口或发生活动版本冲突。
            ValueError: 材料/索引/资源不一致。
            KeyError: 构建或产物不存在。
        """
        if self._publication_store is None:
            raise RuntimeError("Configure publication storage before publishing")
        return self._publication_store.publish(build_id, expected_active_build_id=expected_active_build_id)

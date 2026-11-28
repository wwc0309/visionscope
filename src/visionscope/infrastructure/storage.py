"""适配结构数据、向量索引、关键词索引及文件资源存储。

执行按构建和访问范围约束的读写、搜索与事务操作。
源文件初检提供媒体类型、大小和内容摘要，供知识库登记资源。
"""

import hashlib
import os
import re
import stat
import tempfile
from pathlib import Path

from visionscope.domain.documents import SourceMetadata, StoredAsset


_READ_CHUNK_BYTES = 1024 * 1024
_DEFAULT_MAX_SOURCE_BYTES = 50 * 1024 * 1024
_FILE_SIGNATURES = {
    ".pdf": (b"%PDF-", "application/pdf"),
    ".png": (b"\x89PNG\r\n\x1a\n", "image/png"),
    ".jpg": (b"\xff\xd8\xff", "image/jpeg"),
    ".jpeg": (b"\xff\xd8\xff", "image/jpeg"),
}


def _detect_media_type(header: bytes, suffix: str) -> str:
    """按允许的扩展名与文件签名识别源文件类型。

    Args:
        header: 文件起点读取的至少八字节前缀，短文件使用实际内容。
        suffix: 包含句点的文件扩展名，大小写均可。

    Returns:
        对应的标准媒体类型。

    Raises:
        ValueError: 扩展名不受支持，或文件签名与扩展名不匹配。
    """
    file_type = _FILE_SIGNATURES.get(suffix.lower())
    if file_type is None:
        raise ValueError(f"Unsupported source file extension: {suffix}")
    signature, media_type = file_type
    if not header.startswith(signature):
        raise ValueError("Source file signature does not match its extension")
    return media_type


def inspect_source(
    file_path: Path,
    *,
    max_bytes: int = _DEFAULT_MAX_SOURCE_BYTES,
) -> SourceMetadata:
    """检查上传完成的暂存文件并计算完整内容摘要。

    适用于 PDF、PNG 和 JPEG 的入库初检。调用方应在上传写入结束后
    使用该函数；文件结构读取和页面解码由相应解析器完成。

    Args:
        file_path: 待登记的本地暂存文件路径。
        max_bytes: 允许读取的最大字节数，须为正整数，默认 50 MiB。

    Returns:
        包含展示名、媒体类型、SHA-256 摘要及大小的源文件元数据。

    Raises:
        ValueError: 大小限制无效、目标不是常规文件、文件为空或超限、
            类型初检失败，或读取期间文件大小发生变化。
        OSError: 文件不存在、没有读取权限或读取失败。
    """
    if type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("max_bytes must be a positive integer")

    source_path = Path(file_path)
    file_stat = source_path.stat()
    if not stat.S_ISREG(file_stat.st_mode):
        raise ValueError("Source must be a regular file")
    if file_stat.st_size == 0:
        raise ValueError("Source file is empty")
    if file_stat.st_size > max_bytes:
        raise ValueError("Source file exceeds the configured size limit")

    digest = hashlib.sha256()
    size_bytes = 0
    with source_path.open("rb") as source:
        media_type = _detect_media_type(source.read(8), source_path.suffix)
        # 类型识别已移动游标，摘要从文件起点计算。
        source.seek(0)
        while True:
            block = source.read(_READ_CHUNK_BYTES)
            if not block:
                break
            size_bytes += len(block)
            if size_bytes > max_bytes:
                raise ValueError("Source file exceeds the configured size limit")
            digest.update(block)

    if size_bytes != file_stat.st_size:
        raise ValueError("Source file size changed during inspection")

    return SourceMetadata(
        display_name=source_path.name,
        media_type=media_type,
        content_hash=digest.hexdigest(),
        size_bytes=size_bytes,
    )


class LocalAssetStore:
    """以内容摘要定位源文件的本地资源存储。

    文件按 SHA-256 分目录保存，相同内容复用相同标识。资源读取
    由知识库在校验访问范围后调用，文件名由元数据用于展示。
    """

    def __init__(self, root: Path) -> None:
        """创建本地资源存储。

        Args:
            root: 应用配置提供的资源根目录。

        Raises:
            OSError: 目录创建失败或根路径不可用。
        """
        self._root = Path(root).absolute()
        self._root.mkdir(parents=True, exist_ok=True)

    def _asset_path(self, asset_id: str) -> Path:
        """将合法的内容标识映射为资源路径。

        Args:
            asset_id: sha256_ 前缀及64位小写十六进制摘要组成的标识。

        Returns:
            资源根目录下由摘要确定的文件路径。

        Raises:
            ValueError: 资源标识格式不合法。
        """
        if not isinstance(asset_id, str) or re.fullmatch(
            r"sha256_[0-9a-f]{64}", asset_id
        ) is None:
            raise ValueError("Invalid asset identifier")
        content_hash = asset_id[len("sha256_"):]
        return self._root / content_hash[:2] / content_hash

    def save_source(
        self,
        file_path: Path,
        *,
        max_bytes: int = _DEFAULT_MAX_SOURCE_BYTES,
    ) -> StoredAsset:
        """初检并保存上传完成的源文件，返回资源信息。

        Args:
            file_path: 上传完成且已停止写入的暂存文件路径。
            max_bytes: 允许保存的最大文件字节数。

        Returns:
            资源标识与本次上传的文件元数据。

        Raises:
            ValueError: 文件初检失败、复制超限或复制内容与初检不一致。
            OSError: 源文件读取、资源目录写入或文件发布失败。
        """
        metadata = inspect_source(file_path, max_bytes=max_bytes)
        asset_id = f"sha256_{metadata.content_hash}"
        target = self._asset_path(asset_id)
        target.parent.mkdir(parents=True, exist_ok=True)

        pending_path = None
        try:
            copied_hash = hashlib.sha256()
            copied_bytes = 0
            # 临时文件与目标位于同一目录，校验后一次切换完整文件。
            with tempfile.NamedTemporaryFile(
                mode="wb", dir=target.parent, prefix=".upload-", delete=False
            ) as pending:
                pending_path = Path(pending.name)
                with Path(file_path).open("rb") as source:
                    while True:
                        block = source.read(_READ_CHUNK_BYTES)
                        if not block:
                            break
                        copied_bytes += len(block)
                        if copied_bytes > max_bytes:
                            raise ValueError("Source file exceeds the size limit")
                        pending.write(block)
                        copied_hash.update(block)
                if (
                    copied_bytes != metadata.size_bytes
                    or copied_hash.hexdigest() != metadata.content_hash
                ):
                    raise ValueError("Source content changed during storage")
                pending.flush()
                os.fsync(pending.fileno())

            # Windows要求先关闭临时文件句柄，再替换目标文件。
            os.replace(pending_path, target)
        finally:
            if pending_path is not None:
                pending_path.unlink(missing_ok=True)

        return StoredAsset(asset_id=asset_id, metadata=metadata)

    def get_path(self, asset_id: str) -> Path:
        """取得已保存源文件的本地读取路径。

        Args:
            asset_id: 知识库允许本次读取的资源标识。

        Returns:
            已存在资源的绝对路径，供内部解析组件读取。

        Raises:
            ValueError: 资源标识格式不合法。
            FileNotFoundError: 标识对应的资源文件不存在。
        """
        path = self._asset_path(asset_id)
        if not path.is_file():
            raise FileNotFoundError("Asset file does not exist")
        return path

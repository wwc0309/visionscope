"""PNG/JPEG规范化、图片页面准备和会话附图登记。

图片入库复用文档准备流程；查询附图只登记到所属会话资源表，不自动
进入长期文档索引。原文件与规范RGB页图分别保存，坐标基于规范图。
"""

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import time
from uuid import uuid4

from visionscope.domain.documents import PageRecord, PageTransforms, PdfPageText
from visionscope.ingestion.quality import assess_pdf_text


def normalize_image(path: Path, *, assets, workspace_root: Path, max_pixels: int = 20_000_000):
    """验证单帧PNG/JPEG、处理EXIF方向并保存RGB PNG，返回资源与尺寸。"""
    from PIL import Image, ImageOps
    workspace_root.mkdir(parents=True, exist_ok=True)
    with Image.open(path) as original:
        if (original.format not in {'PNG', 'JPEG'} or getattr(original, 'n_frames', 1) != 1
                or original.width * original.height > max_pixels):
            raise ValueError('Only bounded single-frame PNG/JPEG images are supported')
        image = ImageOps.exif_transpose(original)
        if image.mode in {'RGBA', 'LA'} or (image.mode == 'P' and 'transparency' in image.info):
            rgba = image.convert('RGBA')
            background = Image.new('RGBA', rgba.size, 'white')
            background.alpha_composite(rgba)
            image = background.convert('RGB')
        else:
            image = image.convert('RGB')
        with TemporaryDirectory(prefix='normalize-image-', dir=workspace_root) as directory:
            output = Path(directory) / 'image.png'
            image.save(output, format='PNG')
            stored = assets.save_source(output, max_bytes=100_000_000)
        return stored, image.width, image.height


class ImagePagePreparer:
    """将登记图片变为无原生文字层的单页，后续沿用版面/OCR/表格流程。"""

    def __init__(self, assets, *, workspace_root: Path):
        """绑定受管理的资源存储和临时目录。"""
        self._assets, self._workspace = assets, workspace_root

    def prepare_pages(self, source, context):
        """输入同构建图片来源，返回页码1的规范PageRecord元组。"""
        if source.build_id != context.build_id or source.media_type not in {'image/png', 'image/jpeg'}:
            raise ValueError('Image source and build context are required')
        stored, width, height = normalize_image(self._assets.get_path(source.asset_id),
            assets=self._assets, workspace_root=self._workspace)
        raw = PdfPageText(1, float(width), float(height), 0, '', (), stored.asset_id,
                          width, height, (1., 0., 0., 1., 0., 0.))
        return (PageRecord(f'{source.build_id}:page:1', source.doc_id, source.build_id, 1,
            float(width), float(height), 0, stored.asset_id, width, height,
            PageTransforms(raw.native_to_display, (1., 0., 0., 1., 0., 0.)), '', (), assess_pdf_text(raw)),)


class SourcePagePreparer:
    """按已验证媒体类型选择PDF或图片页准备，后续不分两套文档管线。"""

    def __init__(self, pdf, images: ImagePagePreparer):
        """注入两种页准备入口，后续共用PagePreparer协议。"""
        self._pdf, self._images = pdf, images

    def prepare_pages(self, source, context):
        """返回所选入口的规范页面；未知类型拒绝处理。"""
        if source.media_type == 'application/pdf':
            return self._pdf.prepare_pages(source, context)
        return self._images.prepare_pages(source, context)


@dataclass(frozen=True)
class QueryImage:
    """附图登记结果；owner_ref由可信应用分配，不由客户端声明权限。"""

    image_id: str
    asset_id: str
    owner_ref: str
    width: int
    height: int
    expires_at: float


class QueryImageStore:
    """持久登记短期查询图，读取必须校验所属会话和有效期。"""

    def __init__(self, path: Path, assets, *, workspace_root: Path, ttl_seconds: int = 86400):
        """配置独立资源登记表，不修改文档或向量索引。"""
        if type(ttl_seconds) is not int or ttl_seconds < 1:
            raise ValueError('Invalid image retention')
        self._path, self._assets, self._workspace, self._ttl = path, assets, workspace_root, ttl_seconds
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute('CREATE TABLE IF NOT EXISTS query_images ('
                'image_id TEXT PRIMARY KEY, asset_id TEXT NOT NULL, owner_ref TEXT NOT NULL, '
                'width INTEGER NOT NULL, height INTEGER NOT NULL, expires_at REAL NOT NULL)')

    def register(self, path: Path, *, owner_ref: str) -> QueryImage:
        """保存有界上传并规范化，返回仅该会话可读的附图记录。"""
        if not owner_ref:
            raise ValueError('A trusted image owner is required')
        original = self._assets.save_source(path, max_bytes=10_000_000)
        if original.metadata.media_type not in {'image/png', 'image/jpeg'}:
            raise ValueError('Query attachment must be PNG/JPEG')
        stored, width, height = normalize_image(self._assets.get_path(original.asset_id),
            assets=self._assets, workspace_root=self._workspace)
        record = QueryImage('image_' + uuid4().hex, stored.asset_id, owner_ref, width, height, time() + self._ttl)
        with closing(sqlite3.connect(self._path)) as connection, connection:
            connection.execute('INSERT INTO query_images VALUES (?, ?, ?, ?, ?, ?)',
                (record.image_id, record.asset_id, record.owner_ref, record.width, record.height, record.expires_at))
        return record

    def get(self, image_id: str, *, owner_ref: str) -> QueryImage:
        """恢复并校验会话/有效期，资源不可读时保留存储错误。"""
        with closing(sqlite3.connect(self._path)) as connection:
            row = connection.execute('SELECT * FROM query_images WHERE image_id = ?', (image_id,)).fetchone()
        if row is None or row[2] != owner_ref or row[5] <= time():
            raise PermissionError('Query image is unavailable in this session')
        record = QueryImage(*row)
        self._assets.get_path(record.asset_id)
        return record

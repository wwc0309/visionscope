"""适配PDF读取、页面渲染及版面OCR能力。

接收受控的文件与区域输入，返回带坐标和质量信息的解析材料。
保留原生与识别来源，向上层提供规范页面对象。
"""

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Tuple

import pymupdf

from visionscope.domain.documents import NativeTextBlock, PdfPageText, SourceFile
from visionscope.domain.ports import SourceAssetStore


def _read_text_blocks(page: pymupdf.Page) -> Tuple[NativeTextBlock, ...]:
    """提取可见文字块，并统一到显示页面的坐标。

    Args:
        page: 当前打开的PDF页面。

    Returns:
        原生文字块序列，同时保留原框与归一化显示框。
        图片块、空文字及显示范围外的块不进入结果。
    """
    bounds = page.rect
    blocks = []
    for block in page.get_text("blocks", sort=True):
        if block[6] != 0 or not block[4].strip():
            continue
        native_bbox = tuple(float(value) for value in block[:4])
        # 文字框基于未旋转页面，页图则基于显示方向，必须先统一坐标。
        visible_bbox = (pymupdf.Rect(native_bbox) * page.rotation_matrix) & bounds
        if visible_bbox.is_empty:
            continue
        blocks.append(NativeTextBlock(
            text=block[4],
            bbox_native=native_bbox,
            bbox_norm=(
                (visible_bbox.x0 - bounds.x0) / bounds.width,
                (visible_bbox.y0 - bounds.y0) / bounds.height,
                (visible_bbox.x1 - bounds.x0) / bounds.width,
                (visible_bbox.y1 - bounds.y0) / bounds.height,
            ),
        ))
    return tuple(blocks)


class PdfTextReader:
    """读取受管理PDF的原生文字，并保存显示方向下的整页图。"""

    def __init__(
        self,
        assets: SourceAssetStore,
        *,
        workspace_root: Path,
        max_pages: int = 300,
        render_dpi: int = 144,
        max_page_pixels: int = 20_000_000,
    ) -> None:
        """配置PDF读取、图像渲染与临时目录。

        Args:
            assets: 提供已登记原文件路径的资源存储。
            workspace_root: 由服务配置的临时渲染根目录，不接收客户端路径。
            max_pages: 单份PDF允许读取的最大页数。
            render_dpi: 页图分辨率，范围为72至300 DPI。
            max_page_pixels: 单页渲染像素数上限，在分配图像内存前检查。

        Raises:
            ValueError: 页数、分辨率或像素上限配置无效。
            OSError: 临时根目录创建失败。
        """
        if type(max_pages) is not int or max_pages < 1:
            raise ValueError("max_pages must be a positive integer")
        if type(render_dpi) is not int or not 72 <= render_dpi <= 300:
            raise ValueError("render_dpi must be an integer from 72 to 300")
        if type(max_page_pixels) is not int or max_page_pixels < 1:
            raise ValueError("max_page_pixels must be a positive integer")
        self._assets = assets
        self._max_pages = max_pages
        self._render_dpi = render_dpi
        self._max_page_pixels = max_page_pixels
        self._workspace_root = workspace_root.absolute()
        self._workspace_root.mkdir(parents=True, exist_ok=True)

    def _save_page_image(
        self, page: pymupdf.Page, output_path: Path
    ) -> Tuple[str, int, int]:
        """渲染整页PNG并写入受管理资源存储。

        Args:
            page: 当前打开的PDF页面。
            output_path: 本次读取专用临时目录内的PNG路径。

        Returns:
            页图资源标识、像素宽度和像素高度。

        Raises:
            ValueError: 页面尺寸无效、渲染超过像素或文件大小上限。
            OSError: 图像写入或资源保存失败。
        """
        scale = self._render_dpi / 72
        pixel_bounds = (page.rect * pymupdf.Matrix(scale, scale)).irect
        if (
            pixel_bounds.width <= 0 or pixel_bounds.height <= 0
            or pixel_bounds.width * pixel_bounds.height > self._max_page_pixels
        ):
            raise ValueError("Page rendering exceeds the allowed pixel range")
        pixmap = page.get_pixmap(
            dpi=self._render_dpi, colorspace=pymupdf.csRGB, alpha=False
        )
        pixmap.save(output_path)
        stored = self._assets.save_source(output_path, max_bytes=64 * 1024 * 1024)
        return stored.asset_id, pixmap.width, pixmap.height

    def read(self, source: SourceFile) -> Tuple[PdfPageText, ...]:
        """读取原生文字及坐标，并持久保存每页图像。

        Args:
            source: 上层已确认访问范围的PDF源文件记录。

        Returns:
            按页码排列的页面对象。空文字页仍保留页图；临时PNG在
            退出时清理，page_asset_id指向的受管理图像继续保留。

        Raises:
            ValueError: 来源不是PDF、需要密码、页数/渲染超限或结构不可读。
            OSError: 文件资源不存在，或读取、图像写入失败。
        """
        if source.media_type != "application/pdf":
            raise ValueError("PdfTextReader requires an application/pdf source")

        file_path = self._assets.get_path(source.asset_id)
        try:
            with pymupdf.open(file_path, filetype="pdf") as document:
                if not document.is_pdf:
                    raise ValueError("Asset is not a PDF document")
                if document.needs_pass:
                    raise ValueError("PDF requires a password")
                if not 1 <= document.page_count <= self._max_pages:
                    raise ValueError("PDF page count is outside the allowed range")

                pages = []
                with TemporaryDirectory(
                    prefix="pdf-", dir=self._workspace_root
                ) as workspace:
                    for index in range(document.page_count):
                        page = document.load_page(index)
                        asset_id, image_width, image_height = self._save_page_image(
                            page, Path(workspace) / f"page_{index + 1:04d}.png"
                        )
                        pages.append(PdfPageText(
                            page_number=index + 1,
                            width=float(page.rect.width),
                            height=float(page.rect.height),
                            rotation=page.rotation,
                            text=page.get_text("text", sort=True),
                            text_blocks=_read_text_blocks(page),
                            page_asset_id=asset_id,
                            image_width=image_width,
                            image_height=image_height,
                            native_to_display=tuple(page.rotation_matrix),
                        ))
                return tuple(pages)
        except pymupdf.FileDataError as error:
            raise ValueError("PDF structure cannot be read") from error

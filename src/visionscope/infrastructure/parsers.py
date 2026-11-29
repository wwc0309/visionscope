"""适配PDF读取、页面渲染及版面OCR能力。

接收受控的文件与区域输入，返回带坐标和质量信息的解析材料。
保留原生与识别来源，向上层提供规范页面对象。
"""

import math
import shutil
from numbers import Real
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Mapping, Sequence, Tuple

import pymupdf

from visionscope.domain.documents import (
    LayoutRegion, NativeTextBlock, PageRecord, PdfPageText, SourceFile, StoredAsset,
)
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


def crop_page_region(
    page: PageRecord,
    bbox_norm: Tuple[float, float, float, float],
    *,
    assets: SourceAssetStore,
    workspace_root: Path,
) -> StoredAsset:
    """按显示方向的归一化边框裁出页图区域并保存。

    使用已有的原生文字框或版面检测框，适用于区域OCR、表格及图表
    截图准备。函数只裁图，不检测区域类型，不修改页图或原始框。

    Args:
        page: 已获准访问的规范页面，包含页图资源及像素尺寸。
        bbox_norm: 基于显示整页的左、上、右、下边界，范围0至1。
        assets: 提供页图读取及区域PNG保存的资源存储。
        workspace_root: 服务配置的临时根目录，不接收客户端路径。

    Returns:
        保存后的区域PNG资源。左上向下、右下向上取整，覆盖输入框；
        具体区域与来源关系由调用方继续保存。

    Raises:
        ValueError: 边框无效、页图尺寸不匹配或不是规范RGB页图。
        OSError: 资源不存在或区域图保存失败。
    """
    if len(bbox_norm) != 4 or any(
        type(value) not in (int, float) or not math.isfinite(value)
        for value in bbox_norm
    ):
        raise ValueError("bbox_norm must contain four finite numbers")
    left, top, right, bottom = bbox_norm
    if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
        raise ValueError("bbox_norm must be a non-empty rectangle within 0 and 1")

    source = pymupdf.Pixmap(assets.get_path(page.page_asset_id))
    if (source.width, source.height) != (page.image_width, page.image_height):
        raise ValueError("Page image dimensions do not match the page record")
    if source.n != 3 or source.alpha:
        raise ValueError("Page image must use RGB without an alpha channel")
    clip = pymupdf.IRect(
        math.floor(left * source.width), math.floor(top * source.height),
        math.ceil(right * source.width), math.ceil(bottom * source.height),
    )
    cropped = pymupdf.Pixmap(source.colorspace, clip, False)
    cropped.copy(source, clip)
    cropped.set_origin(0, 0)

    workspace_root = workspace_root.absolute()
    workspace_root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="region-", dir=workspace_root) as workspace:
        output_path = Path(workspace) / "region.png"
        cropped.save(output_path)
        return assets.save_source(output_path, max_bytes=64 * 1024 * 1024)


def normalize_layout_boxes(
    page: PageRecord, boxes: Sequence[Mapping[str, object]]
) -> Tuple[LayoutRegion, ...]:
    """转换PaddleOCR版面检测boxes字段为规范区域材料。

    输入框必须对应page_asset_id所指显示页图的像素坐标；模型内部
    缩放由检测适配器还原后再调用本函数。保留未知类别和原始框，
    可见范围外的框不进入结果。不推断阅读顺序或自动完成OCR。

    Args:
        page: 提供显示页图实际像素尺寸的规范页面。
        boxes: 检测结果的boxes字段，每项含label、coordinate及可选score。

    Returns:
        规范区域序列；缺少score时保留None，空检测返回空元组。

    Raises:
        ValueError: 页面尺寸、类别、坐标或分数不符合输入约定。
    """
    if page.image_width <= 0 or page.image_height <= 0:
        raise ValueError("Page image dimensions must be positive")
    label_types = {
        "text": "text", "paragraph": "text", "content": "text",
        "doc_title": "title", "paragraph_title": "title", "title": "title",
        "figure_title": "caption", "table_title": "caption", "caption": "caption",
        "table": "table", "image": "figure", "figure": "figure", "chart": "figure",
    }
    regions = []
    for index, box in enumerate(boxes):
        label = box.get("label")
        if not isinstance(label, str) or not label.strip():
            raise ValueError("Layout label must be a non-empty string")
        coordinates = box.get("coordinate")
        if (
            not isinstance(coordinates, (list, tuple)) or len(coordinates) != 4
            or any(
                isinstance(value, bool) or not isinstance(value, Real)
                or not math.isfinite(value)
                for value in coordinates
            )
        ):
            raise ValueError("Layout coordinates must contain four finite numbers")
        left, top, right, bottom = (float(value) for value in coordinates)
        if left >= right or top >= bottom:
            raise ValueError("Layout coordinates must form a non-empty rectangle")
        score = box.get("score")
        if score is not None and (
            isinstance(score, bool) or not isinstance(score, Real) or not 0 <= score <= 1
        ):
            raise ValueError("Layout score must be a number from 0 to 1 or None")
        clipped = (
            max(0.0, left), max(0.0, top),
            min(float(page.image_width), right), min(float(page.image_height), bottom),
        )
        if clipped[0] >= clipped[2] or clipped[1] >= clipped[3]:
            continue
        regions.append(LayoutRegion(
            detection_index=index,
            region_type=label_types.get(label.strip().lower(), "unknown"),
            raw_label=label,
            bbox_pixels=(left, top, right, bottom),
            bbox_norm=(
                clipped[0] / page.image_width, clipped[1] / page.image_height,
                clipped[2] / page.image_width, clipped[3] / page.image_height,
            ),
            layout_score=float(score) if score is not None else None,
        ))
    return tuple(regions)


class PaddleLayoutDetector:
    """按需加载PaddleOCR版面模型，返回规范显示页区域。"""

    def __init__(
        self,
        assets: SourceAssetStore,
        *,
        workspace_root: Path,
        model_name: str = "PP-DocLayout-S",
        model_dir: Path | None = None,
        device: str = "cpu",
        score_threshold: float = 0.5,
    ) -> None:
        """配置资源、模型和推理条件，不在初始化时加载权重。

        Args:
            assets: 提供已获准访问页图的资源存储。
            workspace_root: 服务配置的临时输入目录。
            model_name: PaddleOCR支持的版面模型名称。
            model_dir: 已下载模型目录；为空时由SDK获取对应模型。
            device: 显式推理设备，例如cpu或gpu:0。
            score_threshold: 检测框保留阈值，范围0至1。

        Raises:
            ValueError: 配置无效。
            OSError: 临时目录创建失败。
        """
        if not model_name.strip() or not device.strip():
            raise ValueError("Layout model name and device must be non-empty")
        if type(score_threshold) not in (int, float) or not 0 <= score_threshold <= 1:
            raise ValueError("score_threshold must be a number from 0 to 1")
        self._assets = assets
        self._workspace_root = workspace_root.absolute()
        self._workspace_root.mkdir(parents=True, exist_ok=True)
        self._model_name = model_name
        self._model_dir = model_dir
        self._device = device
        self._score_threshold = score_threshold
        self._model = None
        self._lock = Lock()

    def _get_model(self):
        """在持有实例锁时首次加载模型，后续复用同一实例。

        Returns:
            可执行predict的PaddleOCR版面检测模型。

        Raises:
            RuntimeError: 版面推理依赖缺失。
        """
        if self._model is None:
            try:
                from paddleocr import LayoutDetection
            except ImportError as error:
                raise RuntimeError("Install the ocr extra to enable layout detection") from error
            self._model = LayoutDetection(
                model_name=self._model_name,
                model_dir=str(self._model_dir) if self._model_dir else None,
                device=self._device,
                enable_mkldnn=False,
            )
        return self._model

    def detect(self, page: PageRecord) -> Tuple[LayoutRegion, ...]:
        """检测一张显示页图，并转换为规范区域序列。

        Args:
            page: 已获准读取的页面记录，页图方向应已规范化。

        Returns:
            同一显示坐标系中的区域；未检出时返回空元组。

        Raises:
            ValueError: 页图尺寸或模型返回结构不符合约定。
            OSError: 页图读取或暂存失败。
            RuntimeError: 模型依赖、加载或推理失败。
        """
        source_path = self._assets.get_path(page.page_asset_id)
        pixmap = pymupdf.Pixmap(source_path)
        if (pixmap.width, pixmap.height) != (page.image_width, page.image_height):
            raise ValueError("Layout input dimensions do not match the page record")
        with TemporaryDirectory(prefix="layout-", dir=self._workspace_root) as workspace:
            # 资源采用无扩展名内容寻址；为SDK提供可识别的临时PNG文件名。
            input_path = Path(workspace) / "page.png"
            shutil.copyfile(source_path, input_path)
            try:
                # SDK实例的加载及推理串行执行，避免并发调用共享预测器。
                with self._lock:
                    model = self._get_model()
                    results = list(model.predict(
                        str(input_path), batch_size=1,
                        threshold=self._score_threshold,
                        layout_nms=True, layout_merge_bboxes_mode="union",
                    ))
            except Exception as error:
                raise RuntimeError("Layout model loading or inference failed") from error
            if len(results) != 1 or "boxes" not in results[0]:
                raise ValueError("Layout detector must return one result with boxes")
            return normalize_layout_boxes(page, results[0]["boxes"])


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

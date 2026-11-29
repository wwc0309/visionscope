"""适配PaddleOCR区域文字识别及裁图到页级的位置转换。

使用已保存区域图执行文本检测与识别，保留原始文字和识别分数。
方向与展平预处理关闭，使识别框保持在输入截图坐标系。
"""

import math
import shutil
from numbers import Real
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Any, Mapping, Tuple

import pymupdf

from visionscope.domain.documents import OCRLine, PageRecord, RegionRecord
from visionscope.domain.ports import SourceAssetStore


def _region_pixel_bounds(
    page: PageRecord, region: RegionRecord
) -> Tuple[int, int, int, int]:
    """计算与裁图过程一致的页级像素边界。

    Args:
        page: 提供实际图像尺寸的页面。
        region: 使用显示归一化边框的同页区域。

    Returns:
        左、上、右、下像素边界，左上向下取整、右下向上取整。

    Raises:
        ValueError: 身份、区域边框或页面尺寸无效。
    """
    if region.page_id != page.page_id:
        raise ValueError("OCR region must belong to the supplied page")
    left, top, right, bottom = region.bbox_norm
    if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
        raise ValueError("OCR region must have a valid normalized rectangle")
    if page.image_width <= 0 or page.image_height <= 0:
        raise ValueError("OCR page image dimensions must be positive")
    return (
        math.floor(left * page.image_width), math.floor(top * page.image_height),
        math.ceil(right * page.image_width), math.ceil(bottom * page.image_height),
    )


def normalize_ocr_lines(
    page: PageRecord, region: RegionRecord, result: Mapping[str, Any]
) -> Tuple[OCRLine, ...]:
    """将PaddleOCR截图内的四边形转换到显示整页。

    Args:
        page: 区域所属页面。
        region: 使用crop_page_region生成截图的区域记录。
        result: 含rec_texts、rec_scores和rec_polys的PaddleOCR单图结果。

    Returns:
        映射到整页的OCR行，保留原始输出顺序和分数。

    Raises:
        ValueError: 页面身份、区域边框、结果长度或字段无效。
    """
    origin_x, origin_y, right, bottom = _region_pixel_bounds(page, region)
    width, height = right - origin_x, bottom - origin_y
    try:
        texts, scores, polygons = result["rec_texts"], result["rec_scores"], result["rec_polys"]
        if not len(texts) == len(scores) == len(polygons):
            raise ValueError("OCR texts, scores and polygons must have equal lengths")
        lines = []
        for index, (text, score, polygon) in enumerate(zip(texts, scores, polygons)):
            if not isinstance(text, str):
                raise ValueError("OCR text must be a string")
            if isinstance(score, bool) or not isinstance(score, Real) or not 0 <= score <= 1:
                raise ValueError("OCR confidence must be a number from 0 to 1")
            if len(polygon) != 4:
                raise ValueError("OCR polygon must have four points")
            points = []
            for point in polygon:
                if len(point) != 2 or any(
                    isinstance(value, bool) or not isinstance(value, Real)
                    or not math.isfinite(value) for value in point
                ):
                    raise ValueError("OCR polygon coordinates must be finite numbers")
                x = (origin_x + min(width, max(0.0, float(point[0])))) / page.image_width
                y = (origin_y + min(height, max(0.0, float(point[1])))) / page.image_height
                points.append((x, y))
            xs, ys = zip(*points)
            bbox = (min(xs), min(ys), max(xs), max(ys))
            if bbox[0] >= bbox[2] or bbox[1] >= bbox[3]:
                raise ValueError("OCR polygon must have visible area")
            lines.append(OCRLine(index, text, float(score), tuple(points), bbox))
        return tuple(lines)
    except (KeyError, TypeError) as error:
        raise ValueError("OCR result does not match the expected schema") from error


class PaddleRegionOCR:
    """按需加载PP-OCRv5移动模型，对区域截图执行识别。"""

    def __init__(
        self, assets: SourceAssetStore, *, workspace_root: Path, device: str = "cpu",
        detection_model: str = "PP-OCRv5_mobile_det",
        recognition_model: str = "PP-OCRv5_mobile_rec",
    ) -> None:
        """配置区域识别，创建对象时不加载模型。

        Args:
            assets: 提供获准区域图的资源存储。
            workspace_root: 服务配置的临时输入目录。
            device: 显式推理设备。
            detection_model: 文字检测模型名称。
            recognition_model: 文字识别模型名称。

        Raises:
            ValueError: 模型或设备名称为空。
            OSError: 临时目录创建失败。
        """
        if not all(value.strip() for value in (device, detection_model, recognition_model)):
            raise ValueError("OCR device and model names must be non-empty")
        self._assets = assets
        self._workspace_root = workspace_root.absolute()
        self._workspace_root.mkdir(parents=True, exist_ok=True)
        self._device = device
        self._detection_model = detection_model
        self._recognition_model = recognition_model
        self._model = None
        self._lock = Lock()

    def _get_model(self) -> Any:
        """在持有实例锁时加载并复用OCR管线。

        Returns:
            可执行predict的PaddleOCR管线。

        Raises:
            RuntimeError: OCR依赖不可用。
        """
        if self._model is None:
            try:
                from paddleocr import PaddleOCR
            except ImportError as error:
                raise RuntimeError("Install the ocr extra to enable region OCR") from error
            self._model = PaddleOCR(
                text_detection_model_name=self._detection_model,
                text_recognition_model_name=self._recognition_model,
                use_doc_orientation_classify=False, use_doc_unwarping=False,
                use_textline_orientation=False, device=self._device,
                enable_mkldnn=False, text_rec_score_thresh=0.0,
            )
        return self._model

    def recognize(self, page: PageRecord, region: RegionRecord) -> Tuple[OCRLine, ...]:
        """识别单个区域，核对截图尺寸并返回页级位置。

        Args:
            page: 规范页面。
            region: 同一页中已保存截图的区域。

        Returns:
            OCR行序列；原始低分行也保留，由业务规则单独评估。

        Raises:
            ValueError: 身份、截图尺寸或识别结果无效。
            OSError: 截图读取或暂存失败。
            RuntimeError: 模型加载或推理失败。
        """
        left, top, right, bottom = _region_pixel_bounds(page, region)
        path = self._assets.get_path(region.asset_id)
        pixmap = pymupdf.Pixmap(path)
        expected = (right - left, bottom - top)
        if (pixmap.width, pixmap.height) != expected:
            raise ValueError("OCR crop dimensions do not match the region")
        with TemporaryDirectory(prefix="ocr-", dir=self._workspace_root) as workspace:
            input_path = Path(workspace) / "region.png"
            shutil.copyfile(path, input_path)
            try:
                with self._lock:
                    results = list(self._get_model().predict(str(input_path)))
            except Exception as error:
                raise RuntimeError("OCR model loading or inference failed") from error
            if len(results) != 1:
                raise ValueError("OCR must return exactly one result per region")
            return normalize_ocr_lines(page, region, results[0])

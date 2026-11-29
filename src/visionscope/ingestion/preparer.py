"""将源文件组织为可建库的规范文档。

接收源文件引用与构建上下文，输出页面、区域、表格及块的集合。
协调提取、OCR、规范化与分块，不发布活动索引或处理用户问答。
"""

import math
from typing import Callable, Tuple

from visionscope.domain.documents import (
    BuildContext, PageRecord, PageTransforms, RegionQuality, RegionRecord,
    SourceFile, StoredAsset,
)
from visionscope.domain.ports import LayoutDetector, PdfReader
from visionscope.ingestion.quality import assess_pdf_text


def select_native_block_indices(
    page: PageRecord,
    bbox_norm: Tuple[float, float, float, float],
    *,
    min_block_overlap_ratio: float = 0.8,
) -> Tuple[int, ...]:
    """找出主要落在指定区域内的原生文字块。

    通过交集面积占文字块面积的比例选择关联候选，适用于版面区域
    与原生文字的初步匹配。不表示区域文字已完整覆盖，不执行删除、
    阅读顺序恢复或跨区域唯一归属判定。

    Args:
        page: 页面准备结果，原生文字框基于显示整页归一化坐标。
        bbox_norm: 待匹配区域的左、上、右、下边界，范围0至1。
        min_block_overlap_ratio: 最小块内覆盖比例，取值大于0且不超过1。

    Returns:
        符合条件的text_blocks索引，保持输入顺序；调用方可用相同
        索引取得块级质量。不按质量过滤块，无匹配时返回空元组。

    Raises:
        ValueError: 区域框或比例阈值无效。
    """
    if len(bbox_norm) != 4 or any(
        type(value) not in (int, float) or not math.isfinite(value)
        for value in bbox_norm
    ):
        raise ValueError("bbox_norm must contain four finite numbers")
    left, top, right, bottom = bbox_norm
    if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
        raise ValueError("bbox_norm must be a non-empty rectangle within 0 and 1")
    if (
        type(min_block_overlap_ratio) not in (int, float)
        or not 0 < min_block_overlap_ratio <= 1
    ):
        raise ValueError("min_block_overlap_ratio must be a number above 0 up to 1")

    selected = []
    for index, block in enumerate(page.text_blocks):
        block_left, block_top, block_right, block_bottom = block.bbox_norm
        block_area = (block_right - block_left) * (block_bottom - block_top)
        if block_area <= 0:
            continue
        overlap_width = max(0.0, min(right, block_right) - max(left, block_left))
        overlap_height = max(0.0, min(bottom, block_bottom) - max(top, block_top))
        overlap_area = overlap_width * overlap_height
        if overlap_area <= 0:
            continue
        ratio = overlap_area / block_area
        # 边界匹配允许浮点计算误差，避免恰好达到阈值的框被排除。
        if ratio >= min_block_overlap_ratio or math.isclose(
            ratio, min_block_overlap_ratio, rel_tol=1e-9, abs_tol=0.0
        ):
            selected.append(index)
    return tuple(selected)


def prepare_page_regions(
    page: PageRecord,
    *,
    detector: LayoutDetector,
    cropper: Callable[[PageRecord, Tuple[float, float, float, float]], StoredAsset],
    min_block_overlap_ratio: float = 0.8,
) -> Tuple[RegionRecord, ...]:
    """检测一页的版面区域，关联原生文字并保存区域截图。

    保留相互重叠的区域和原生文字候选，不将局部关联当作完整识别。
    检测没有结果时返回空序列，调用方仍保留原页面材料。

    Args:
        page: 已准备的规范页面。
        detector: 提供真实版面检测能力的适配器。
        cropper: 已绑定存储和临时目录的裁图函数。
        min_block_overlap_ratio: 区域关联原生文字时的最小块内比例。

    Returns:
        带来源、截图和质量的区域序列。阅读顺序尚未确定，order_index为空。

    Raises:
        ValueError: 输入配置、检测结果或裁图材料不符合约定。
        OSError: 页图读取或区域截图保存失败。
        RuntimeError: 检测依赖不可用或推理失败。
    """
    # 在模型调用前校验配置，避免无效请求触发模型加载或资源写入。
    if (
        type(min_block_overlap_ratio) not in (int, float)
        or not 0 < min_block_overlap_ratio <= 1
    ):
        raise ValueError("min_block_overlap_ratio must be a number above 0 up to 1")
    if len(page.quality.block_qualities) != len(page.text_blocks):
        raise ValueError("Native text blocks and quality records must correspond")
    detections = detector.detect(page)
    detection_indices = [item.detection_index for item in detections]
    if any(type(index) is not int or index < 0 for index in detection_indices):
        raise ValueError("Layout detection indices must be non-negative integers")
    if len(set(detection_indices)) != len(detection_indices):
        raise ValueError("Layout detection indices must be unique")
    regions = []
    for detection in detections:
        indices = select_native_block_indices(
            page, detection.bbox_norm,
            min_block_overlap_ratio=min_block_overlap_ratio,
        )
        cropped = cropper(page, detection.bbox_norm)
        regions.append(RegionRecord(
            region_id=f"{page.page_id}:region:{detection.detection_index + 1}",
            page_id=page.page_id,
            region_type=detection.region_type,
            bbox_norm=detection.bbox_norm,
            order_index=None,
            text="\n".join(page.text_blocks[index].text for index in indices),
            asset_id=cropped.asset_id,
            provenance=("layout_detection", "native_text") if indices else ("layout_detection",),
            quality=RegionQuality(
                layout_score=detection.layout_score,
                native_block_qualities=tuple(
                    page.quality.block_qualities[index] for index in indices
                ),
            ),
            native_block_indices=indices,
            raw_label=detection.raw_label,
            bbox_pixels=detection.bbox_pixels,
        ))
    return tuple(regions)


class PdfPagePreparer:
    """协调PDF读取与原生文字检查，建立规范页面材料。"""

    def __init__(
        self, reader: PdfReader, *, max_suspicious_ratio: float = 0.05
    ) -> None:
        """配置PDF读取能力和文字检查阈值。

        Args:
            reader: 提供文字、位置及已保存页图的PDF读取器。
            max_suspicious_ratio: 允许的异常字符比例，范围0至1。

        Raises:
            ValueError: 比例阈值不在有效范围内。
        """
        if (
            type(max_suspicious_ratio) not in (int, float)
            or not 0 <= max_suspicious_ratio <= 1
        ):
            raise ValueError("max_suspicious_ratio must be a number from 0 to 1")
        self._reader = reader
        self._max_suspicious_ratio = max_suspicious_ratio

    def prepare_pages(
        self, source: SourceFile, context: BuildContext
    ) -> Tuple[PageRecord, ...]:
        """读取PDF并建立绑定构建身份的页面记录。

        适用于PDF页面准备阶段。空文字页仍保留页图；质量状态不
        决定整页OCR分支。返回记录交给后续版面与区域处理。

        Args:
            source: 已登记且获准读取的PDF来源。
            context: 与来源对应的构建配置和工作区引用。

        Returns:
            按页码排列的页面记录，含原生材料、质量和视觉资源引用。

        Raises:
            ValueError: 构建身份不匹配、类型不是PDF、页码顺序不正确，
                或底层读取因文件结构、密码或资源限制失败。
            OSError: 底层原文件读取或页图保存失败。
        """
        if source.build_id != context.build_id:
            raise ValueError("Source and context must belong to the same build")
        if source.media_type != "application/pdf":
            raise ValueError("PdfPagePreparer requires an application/pdf source")

        pages = []
        for number, page in enumerate(self._reader.read(source), start=1):
            if page.page_number != number:
                raise ValueError("PDF pages must have consecutive 1-based numbers")
            quality = assess_pdf_text(
                page, max_suspicious_ratio=self._max_suspicious_ratio
            )
            # 使用实际渲染尺寸计算比例，保留像素边界取整后的映射。
            transforms = PageTransforms(
                native_to_display=page.native_to_display,
                display_to_pixels=(
                    page.image_width / page.width, 0.0, 0.0,
                    page.image_height / page.height, 0.0, 0.0,
                ),
            )
            pages.append(PageRecord(
                page_id=f"{source.build_id}:page:{number}",
                doc_id=source.doc_id,
                build_id=source.build_id,
                page_number=number,
                width=page.width,
                height=page.height,
                display_rotation=page.rotation,
                page_asset_id=page.page_asset_id,
                image_width=page.image_width,
                image_height=page.image_height,
                transforms=transforms,
                native_text=page.text,
                text_blocks=page.text_blocks,
                quality=quality,
            ))
        return tuple(pages)

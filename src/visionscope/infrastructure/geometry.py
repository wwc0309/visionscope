"""模型适配器共用的区域截图像素边界计算。

与裁图采用相同的向外取整规则，供OCR及视觉表格结果映射回整页。
"""

import math
from typing import Tuple

from visionscope.domain.documents import PageRecord, RegionRecord


def region_pixel_bounds(
    page: PageRecord, region: RegionRecord
) -> Tuple[int, int, int, int]:
    """校验同页区域并返回左、上、右、下像素边界。

    Args:
        page: 提供实际图像尺寸的页面。
        region: 使用显示归一化边框的同页区域。

    Returns:
        左上向下取整、右下向上取整的像素边界。

    Raises:
        ValueError: 身份、区域边框或页面尺寸无效。
    """
    if region.page_id != page.page_id:
        raise ValueError("Region must belong to the supplied page")
    left, top, right, bottom = region.bbox_norm
    if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
        raise ValueError("Region must have a valid normalized rectangle")
    if page.image_width <= 0 or page.image_height <= 0:
        raise ValueError("Page image dimensions must be positive")
    return (
        math.floor(left * page.image_width), math.floor(top * page.image_height),
        math.ceil(right * page.image_width), math.ceil(bottom * page.image_height),
    )

"""组织页面区域的空间包含关系和常见横排文档的阅读顺序。

按最小唯一包含框建立层级，利用区域投影间的空白递归分栏、分段。
保留所有区域和文字；几何规则不能确定的顺序显式进入待复核状态。
"""

import math
from dataclasses import replace
from typing import Sequence, Tuple

from visionscope.domain.documents import PageRecord, RegionRecord


def _area(region: RegionRecord) -> float:
    """接收有效归一化框的区域，返回框面积。"""
    left, top, right, bottom = region.bbox_norm
    return (right - left) * (bottom - top)


def _contains(outer: RegionRecord, inner: RegionRecord) -> bool:
    """接收两个区域，判断前者是否以严格更大面积包含后者。"""
    a, b = outer.bbox_norm, inner.bbox_norm
    return (
        _area(outer) > _area(inner) * (1 + 1e-6)
        and a[0] <= b[0] + 1e-9 and a[1] <= b[1] + 1e-9
        and a[2] >= b[2] - 1e-9 and a[3] >= b[3] - 1e-9
    )


def _projection_cut(
    regions: Sequence[RegionRecord], axis: int, min_gap: float
) -> float | None:
    """查找指定轴的最大投影空白，返回切分位置。

    Args:
        regions: 同层待排序区域。
        axis: 0表示水平方向，1表示垂直方向。
        min_gap: 在归一化坐标中允许作为切分依据的最小空白。

    Returns:
        合适空白的中点；上下分段优先考虑跨栏区域邻接空白，
        否则选最大空白。不存在合适空白时为None。
    """
    intervals = sorted((r.bbox_norm[axis], r.bbox_norm[axis + 2]) for r in regions)
    end = intervals[0][1]
    gaps = []
    for start, stop in intervals[1:]:
        if start - end >= min_gap:
            gaps.append((start - end, (start + end) / 2, end, start))
        end = max(end, stop)
    if axis == 1 and gaps:
        content_width = max(r.bbox_norm[2] for r in regions) - min(r.bbox_norm[0] for r in regions)
        spanning = [r for r in regions if r.bbox_norm[2] - r.bbox_norm[0] >= 0.8 * content_width]
        preferred = [gap for gap in gaps if any(
            math.isclose(r.bbox_norm[3], gap[2], abs_tol=1e-9)
            or math.isclose(r.bbox_norm[1], gap[3], abs_tol=1e-9)
            for r in spanning
        )]
        if preferred:
            gaps = preferred
    return max(gaps, key=lambda item: item[0])[1] if gaps else None


def _spatial_order(
    regions: Sequence[RegionRecord], min_column_gap: float, depth: int = 0
) -> Tuple[list[RegionRecord], set[str]]:
    """递归按空白分栏、分段，返回候选顺序与复核原因。

    优先按横向投影空白切成左右栏，再按纵向投影空白切上下段。
    无法分离时保留稳定候选顺序并标记，不把候选视为已确定顺序。
    """
    if len(regions) <= 1:
        return list(regions), set()
    column_cut = _projection_cut(regions, 0, min_column_gap)
    if (
        column_cut is None
        and _projection_cut(regions, 0, 1e-6) is not None
    ):
        return sorted(regions, key=lambda r: (r.bbox_norm[1], r.bbox_norm[0], r.region_id)), {"narrow_column_gap"}
    rows = sorted(regions, key=lambda r: (r.bbox_norm[1], r.bbox_norm[0], r.region_id))
    if column_cut is None and all(
        first.bbox_norm[3] <= second.bbox_norm[1] + 1e-9
        for first, second in zip(rows, rows[1:])
    ):
        return rows, set()
    if depth < 64:
        for axis, gap in ((0, min_column_gap), (1, 1e-6)):
            cut = column_cut if axis == 0 else _projection_cut(regions, axis, gap)
            if cut is None:
                continue
            first = [r for r in regions if r.bbox_norm[axis + 2] <= cut]
            second = [r for r in regions if r.bbox_norm[axis] >= cut]
            if not first or not second or len(first) + len(second) != len(regions):
                continue
            left, left_reasons = _spatial_order(first, min_column_gap, depth + 1)
            right, right_reasons = _spatial_order(second, min_column_gap, depth + 1)
            return left + right, left_reasons | right_reasons
    reason = "spatial_order_ambiguous" if depth < 64 else "reading_order_depth_limit"
    return sorted(regions, key=lambda r: (r.bbox_norm[1], r.bbox_norm[0], r.region_id)), {reason}


def organize_page_regions(
    page: PageRecord, regions: Sequence[RegionRecord], *,
    min_column_gap_ratio: float = 0.02, max_regions: int = 500,
) -> Tuple[RegionRecord, ...]:
    """组织同页区域的空间层级，并推定常见横排文档阅读顺序。

    Args:
        page: 所属规范页面。
        regions: 同页全部区域，输入顺序可任意。
        min_column_gap_ratio: 最小栏间空白占整页宽度的比例，范围大于0至1。
        max_regions: 单页区域数上限，控制两两包含检查的成本。

    Returns:
        空间父节点在子节点之前的区域序列。规则无明显歧义时写入
        order_index并标heuristic；存在复核原因时整页顺序留空、标review。
        所有区域、截图和文字均保留，输入对象不修改。

    Raises:
        ValueError: 配置、身份、区域边框无效或区域数超限。
    """
    if (
        type(min_column_gap_ratio) not in (int, float)
        or not 0 < min_column_gap_ratio <= 1
        or type(max_regions) is not int or max_regions < 1
    ):
        raise ValueError("Reading order configuration is invalid")
    if len(regions) > max_regions:
        raise ValueError("Page region count exceeds the configured limit")
    if not regions:
        return ()
    if len({r.region_id for r in regions}) != len(regions):
        raise ValueError("Region identities must be unique")
    for region in regions:
        if region.page_id != page.page_id:
            raise ValueError("All regions must belong to the supplied page")
        box = region.bbox_norm
        if len(box) != 4 or any(
            type(v) not in (int, float) or not math.isfinite(v) for v in box
        ) or not (0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1):
            raise ValueError("Reading order requires valid normalized rectangles")

    parents = {}
    reasons = set()
    for region in regions:
        candidates = sorted(
            (outer for outer in regions if _contains(outer, region)),
            key=lambda outer: (_area(outer), outer.region_id),
        )
        if len(candidates) > 1 and math.isclose(_area(candidates[0]), _area(candidates[1]), rel_tol=1e-9):
            reasons.add("spatial_parent_ambiguous")
            parents[region.region_id] = None
        else:
            parents[region.region_id] = candidates[0].region_id if candidates else None

    children = {}
    for region in regions:
        children.setdefault(parents[region.region_id], []).append(region)
    for index, first in enumerate(regions):
        for second in regions[index + 1:]:
            if _contains(first, second) or _contains(second, first):
                continue
            a, b = first.bbox_norm, second.bbox_norm
            overlap = max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
            if overlap / min(_area(first), _area(second)) >= 0.2:
                reasons.add("crossing_or_duplicate_regions")

    ordered = []
    # 显式栈避免深层空间嵌套消耗Python调用栈。
    roots, root_reasons = _spatial_order(children.get(None, []), min_column_gap_ratio)
    reasons.update(root_reasons)
    stack = list(reversed(roots))
    while stack:
        region = stack.pop()
        ordered.append(region)
        descendants, order_reasons = _spatial_order(
            children.get(region.region_id, []), min_column_gap_ratio
        )
        reasons.update(order_reasons)
        stack.extend(reversed(descendants))
    status = "review" if reasons else "heuristic"
    return tuple(
        replace(
            region, parent_region_id=parents[region.region_id],
            order_index=None if reasons else index,
            quality=replace(region.quality, reading_order_status=status,
                            reading_order_reasons=tuple(sorted(reasons))),
        ) for index, region in enumerate(ordered)
    )

"""从PDF原生表线与文字恢复带位置、跨格范围的表格网格。

使用PyMuPDF的lines策略，保留真实空格和合并单元格，不调用OCR。
所有SDK内容在页面关闭前复制为规范对象，避免泄漏失效页面引用。
"""

from typing import Tuple

import pymupdf

from visionscope.domain.documents import NativeTableGrid, PageRecord, RegionRecord, SourceFile, TableGridCell
from visionscope.domain.ports import SourceAssetStore


def _display_bbox(bbox, matrix: pymupdf.Matrix, bounds: pymupdf.Rect) -> Tuple[float, float, float, float]:
    """接收原生矩形、原显示变换和页框，返回归一化显示矩形。"""
    rect = (pymupdf.Rect(bbox) * matrix) & bounds
    if rect.is_empty:
        raise ValueError("Native table bounds lie outside the visible page")
    return (rect.x0 / bounds.width, rect.y0 / bounds.height,
            rect.x1 / bounds.width, rect.y1 / bounds.height)


class NativePdfTableReader:
    """读取指定表格区域内的全部原生有线网格。"""

    def __init__(self, assets: SourceAssetStore, *, max_grid_slots: int = 5000) -> None:
        """配置原文件存储和单表逻辑格数上限。

        Args:
            assets: 提供获准原PDF路径的资源存储。
            max_grid_slots: 行数乘列数的最大允许值。

        Raises:
            ValueError: 格数上限不是正整数。
        """
        if type(max_grid_slots) is not int or max_grid_slots < 1:
            raise ValueError("max_grid_slots must be a positive integer")
        self._assets = assets
        self._max_grid_slots = max_grid_slots

    def extract(
        self, source: SourceFile, page: PageRecord, region: RegionRecord
    ) -> Tuple[NativeTableGrid, ...]:
        """提取区域内原生表线网格、格值与显示位置。

        Args:
            source: 已登记且获准读取的PDF来源。
            page: 同一文档及构建中的规范页面。
            region: 同页table区域，提供来源截图与归一化边框。

        Returns:
            全部候选网格；没有可用原生表线时返回空元组。

        Raises:
            ValueError: 身份、边界、PDF、网格形状或资源限制无效。
            OSError: 原PDF读取失败。
        """
        if (source.doc_id, source.build_id) != (page.doc_id, page.build_id):
            raise ValueError("Native table source and page must belong to the same build")
        if region.page_id != page.page_id or region.region_type != "table":
            raise ValueError("Native table extraction requires a table region on this page")
        if source.media_type != "application/pdf":
            raise ValueError("Native table extraction requires a PDF source")
        l, t, r, b = region.bbox_norm
        if not (0 <= l < r <= 1 and 0 <= t < b <= 1):
            raise ValueError("Table region must have a valid normalized rectangle")
        try:
            with pymupdf.open(self._assets.get_path(source.asset_id), filetype="pdf") as document:
                if document.needs_pass or not 1 <= page.page_number <= document.page_count:
                    raise ValueError("Native table PDF is inaccessible or page number is invalid")
                pdf_page = document.load_page(page.page_number - 1)
                if (pdf_page.rect.width, pdf_page.rect.height) != (page.width, page.height):
                    raise ValueError("Native table page dimensions do not match")
                display_rect = pymupdf.Rect(l * page.width, t * page.height, r * page.width, b * page.height)
                clip = display_rect * pdf_page.derotation_matrix
                display_matrix, display_bounds = pdf_page.rotation_matrix, pdf_page.rect
                # 在临时打开的文档中按原生方向提取，避免表格接口再次旋转坐标。
                # 文档不保存，原PDF及已生成的显示页图保持不变。
                pdf_page.set_rotation(0)
                finder = pdf_page.find_tables(clip=clip, strategy="lines")
                grids = []
                for number, table in enumerate(finder.tables, 1):
                    if table.row_count * table.col_count > self._max_grid_slots:
                        raise ValueError("Native table exceeds the configured grid size")
                    # 原生坐标轴恢复逻辑行列，显示旋转只用于来源定位。
                    xs = sorted({round(float(box[i]), 6) for box in table.cells if box for i in (0, 2)})
                    ys = sorted({round(float(box[i]), 6) for box in table.cells if box for i in (1, 3)})
                    if len(xs) != table.col_count + 1 or len(ys) != table.row_count + 1:
                        raise ValueError("Native table boundaries do not form a consistent grid")
                    values = table.extract()
                    cells = []
                    seen = set()
                    for row_index, row in enumerate(table.rows):
                        for col_index, box in enumerate(row.cells):
                            if box is None:
                                continue
                            key = tuple(round(float(v), 6) for v in box)
                            if key in seen:
                                continue
                            seen.add(key)
                            start_row, end_row = ys.index(key[1]), ys.index(key[3])
                            start_col, end_col = xs.index(key[0]), xs.index(key[2])
                            if (start_row, start_col) != (row_index, col_index):
                                raise ValueError("Native cell anchor does not match the grid")
                            value = values[row_index][col_index]
                            cells.append(TableGridCell(
                                start_row, start_col, end_row - start_row, end_col - start_col,
                                value if value is not None else "", _display_bbox(box, display_matrix, display_bounds),
                            ))
                    grids.append(NativeTableGrid(
                        grid_id=f"{region.region_id}:grid:{number}", page_id=page.page_id,
                        region_id=region.region_id, row_count=table.row_count, col_count=table.col_count,
                        bbox_norm=_display_bbox(table.bbox, display_matrix, display_bounds), cells=tuple(cells),
                        asset_id=region.asset_id,
                        issues=("table_touches_region_boundary",) if any(
                            abs(a - b) <= 0.5 for a, b in zip(table.bbox, tuple(clip))
                        ) else (),
                    ))
                return tuple(grids)
        except pymupdf.FileDataError as error:
            raise ValueError("Native table PDF structure cannot be read") from error

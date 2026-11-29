"""适配截图表格结构模型，将HTML结构和格框转换成共同网格。

结构标签只表达行列和跨度，不作为格值。格值继续由OCR提供，
经过唯一关联和质量检查后进入规范表格，原始结构HTML保留。
"""

import math
import shutil
from html.parser import HTMLParser
from numbers import Real
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Any, Mapping

import pymupdf

from visionscope.domain.documents import PageRecord, RegionRecord, TableGrid, TableGridCell
from visionscope.domain.ports import SourceAssetStore
from visionscope.infrastructure.geometry import region_pixel_bounds


class _StructureParser(HTMLParser):
    """有界解析单张表的行列与跨度，不解释或执行HTML内容。"""

    def __init__(self, max_slots: int) -> None:
        """接收网格上限，初始化行、格状态和占用位置。"""
        super().__init__(convert_charrefs=True)
        self.max_slots = max_slots
        self.placements = []
        self.occupied = set()
        self.row = -1
        self.column = 0
        self.table_count = 0
        self.in_table = self.in_row = self.in_cell = False
        self.cell_tag = None

    def handle_starttag(self, tag, attrs) -> None:
        """处理结构开始标签，检查嵌套、跨度和逻辑格数。"""
        if tag not in {"html", "body", "table", "thead", "tbody", "tfoot", "tr", "td", "th"}:
            raise ValueError("Unsupported table structure tag")
        if tag == "table":
            if self.in_table or self.table_count:
                raise ValueError("Expected one non-nested table")
            self.in_table = True
            self.table_count += 1
        elif tag == "tr":
            if not self.in_table or self.in_row:
                raise ValueError("Invalid table row nesting")
            self.in_row = True
            self.row += 1
            self.column = 0
            if self.row >= self.max_slots:
                raise ValueError("Table row limit exceeded")
        elif tag in {"td", "th"}:
            if not self.in_row or self.in_cell:
                raise ValueError("Invalid table cell nesting")
            values = dict(attrs)
            try:
                rowspan, colspan = int(values.get("rowspan", "1")), int(values.get("colspan", "1"))
            except (TypeError, ValueError) as error:
                raise ValueError("Table spans must be positive integers") from error
            if min(rowspan, colspan) < 1 or rowspan * colspan > self.max_slots:
                raise ValueError("Table span exceeds the configured limit")
            while (self.row, self.column) in self.occupied:
                self.column += 1
            if self.column + colspan > self.max_slots or self.row + rowspan > self.max_slots:
                raise ValueError("Table span exceeds the grid range")
            slots = {(r, c) for r in range(self.row, self.row + rowspan)
                     for c in range(self.column, self.column + colspan)}
            if slots & self.occupied or len(self.occupied | slots) > self.max_slots:
                raise ValueError("Table cells overlap or exceed the slot limit")
            self.placements.append((self.row, self.column, rowspan, colspan))
            self.occupied.update(slots)
            self.column += colspan
            self.in_cell = True
            self.cell_tag = tag

    def handle_endtag(self, tag) -> None:
        """检查行、格及表格结束标签，避免静默接受截断结构。"""
        if tag in {"td", "th"}:
            if not self.in_cell or self.cell_tag != tag:
                raise ValueError("Unexpected table cell closing tag")
            self.in_cell = False
            self.cell_tag = None
        elif tag == "tr":
            if not self.in_row or self.in_cell:
                raise ValueError("Incomplete table row")
            self.in_row = False
        elif tag == "table":
            if not self.in_table or self.in_row or self.in_cell:
                raise ValueError("Incomplete table structure")
            self.in_table = False


def normalize_visual_table_result(
    page: PageRecord, region: RegionRecord, result: Mapping[str, Any], *,
    model_name: str = "SLANet_plus", max_grid_slots: int = 5000,
) -> TableGrid | None:
    """将SLANet结构标签及格框转换为未检查的网格。

    Args:
        page: 区域所属页面。
        region: 已保存截图的同页table区域。
        result: 含structure、bbox及可选structure_score的单图模型结果。
        model_name: 用于来源记录的模型名。
        max_grid_slots: HTML跨度和逻辑格数上限。

    Returns:
        共同网格；没有单元格标签时为None。原HTML保留，格值为空，
        不将结构模型生成的文本冒充OCR。无效格框跳过并记录问题。

    Raises:
        ValueError: 来源、字段、HTML或格框数量不符合约定。
    """
    if type(max_grid_slots) is not int or max_grid_slots < 1:
        raise ValueError("max_grid_slots must be a positive integer")
    if region.region_type != "table":
        raise ValueError("Visual table structure requires a table region")
    origin_x, origin_y, right, bottom = region_pixel_bounds(page, region)
    structure = result.get("structure")
    if not isinstance(structure, (list, tuple)) or any(not isinstance(token, str) for token in structure):
        raise ValueError("Table structure must be a sequence of HTML tokens")
    html = "".join(structure)
    if len(html) > 1_000_000:
        raise ValueError("Table structure HTML exceeds the size limit")
    parser = _StructureParser(max_grid_slots)
    parser.feed(html)
    parser.close()
    if parser.in_table or parser.in_row or parser.in_cell or parser.table_count != 1:
        raise ValueError("Table structure is incomplete")
    boxes = result.get("bbox")
    try:
        box_count = len(boxes)
    except TypeError as error:
        raise ValueError("Table cell boxes must be a sequence") from error
    if box_count != len(parser.placements):
        raise ValueError("Table structure and cell boxes must have equal lengths")
    if not parser.placements:
        return None
    score = result.get("structure_score")
    if score is not None and (isinstance(score, bool) or not isinstance(score, Real) or not 0 <= score <= 1):
        raise ValueError("Structure score must be a number from 0 to 1 or None")
    width, height = right - origin_x, bottom - origin_y
    cells, issues = [], set()
    for placement, box in zip(parser.placements, boxes):
        try:
            coordinate_count = len(box)
        except TypeError as error:
            raise ValueError("Visual cell must contain eight finite coordinates") from error
        if coordinate_count != 8 or any(isinstance(v, bool) or not isinstance(v, Real) or not math.isfinite(v) for v in box):
            raise ValueError("Visual cell must contain eight finite coordinates")
        xs, ys = [float(v) for v in box[::2]], [float(v) for v in box[1::2]]
        l, t, r, b = max(0.0, min(xs)), max(0.0, min(ys)), min(float(width), max(xs)), min(float(height), max(ys))
        if l >= r or t >= b:
            issues.add("invalid_visual_cell_geometry")
            continue
        clipped = min(xs) < 0 or min(ys) < 0 or max(xs) > width or max(ys) > height
        if clipped:
            issues.add("clipped_visual_cell")
        bbox = ((origin_x + l) / page.image_width, (origin_y + t) / page.image_height,
                (origin_x + r) / page.image_width, (origin_y + b) / page.image_height)
        cells.append(TableGridCell(*placement, raw_text="", bbox_norm=bbox,
                                   issues=("clipped_visual_cell",) if clipped else ()))
    cols = max(col + colspan for _, col, _, colspan in parser.placements)
    return TableGrid(
        grid_id=f"{region.region_id}:visual-grid:1", page_id=page.page_id,
        region_id=region.region_id, row_count=parser.row + 1, col_count=cols,
        bbox_norm=region.bbox_norm, cells=tuple(cells), asset_id=region.asset_id,
        provenance=f"visual_structure:{model_name}", issues=tuple(sorted(issues)),
        raw_html=html, structure_score=float(score) if score is not None else None,
    )


class PaddleTableStructureReader:
    """调用带有效格框输出的SLANet系列CPU结构模型。"""

    def __init__(
        self, assets: SourceAssetStore, *, workspace_root: Path,
        model_name: str = "SLANet_plus", device: str = "cpu", max_grid_slots: int = 5000,
    ) -> None:
        """配置资源、模型和网格上限，首次使用时加载模型。

        Args:
            assets: 区域图资源存储。
            workspace_root: 服务配置的临时目录。
            model_name: SLANet或SLANet_plus，要求提供有效格框。
            device: 显式推理设备。
            max_grid_slots: 结构解析格数上限。

        Raises:
            ValueError: 配置不受支持。
            OSError: 临时目录创建失败。
        """
        if model_name not in {"SLANet", "SLANet_plus"} or not device.strip():
            raise ValueError("This adapter requires an SLANet model with valid cell boxes")
        if type(max_grid_slots) is not int or max_grid_slots < 1:
            raise ValueError("max_grid_slots must be a positive integer")
        self._assets, self._model_name, self._device = assets, model_name, device
        self._max_grid_slots = max_grid_slots
        self._workspace_root = workspace_root.absolute()
        self._workspace_root.mkdir(parents=True, exist_ok=True)
        self._model = None
        self._lock = Lock()

    def extract(self, page: PageRecord, region: RegionRecord) -> TableGrid | None:
        """识别已保存截图的结构并转换到显示整页。

        Args:
            page: 所属规范页面。
            region: 同页table区域。

        Returns:
            未检查的共同网格或无单元格时的None。

        Raises:
            ValueError: 来源、截图尺寸或模型输出无效。
            OSError: 区域图读取或暂存失败。
            RuntimeError: 模型依赖、加载或推理失败。
        """
        if region.region_type != "table":
            raise ValueError("Visual table extraction requires a table region")
        l, t, r, b = region_pixel_bounds(page, region)
        path = self._assets.get_path(region.asset_id)
        pixmap = pymupdf.Pixmap(path)
        if (pixmap.width, pixmap.height) != (r - l, b - t):
            raise ValueError("Table crop dimensions do not match the region")
        with TemporaryDirectory(prefix="table-", dir=self._workspace_root) as workspace:
            input_path = Path(workspace) / "table.png"
            shutil.copyfile(path, input_path)
            try:
                with self._lock:
                    if self._model is None:
                        from paddleocr import TableStructureRecognition
                        self._model = TableStructureRecognition(
                            model_name=self._model_name, device=self._device, enable_mkldnn=False,
                        )
                    results = list(self._model.predict(str(input_path), batch_size=1))
            except Exception as error:
                raise RuntimeError("Table structure model loading or inference failed") from error
            if len(results) != 1:
                raise ValueError("Table structure model must return one result")
            return normalize_visual_table_result(
                page, region, results[0], model_name=self._model_name,
                max_grid_slots=self._max_grid_slots,
            )

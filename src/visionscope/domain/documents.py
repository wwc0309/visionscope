"""文档、页面、表格及构建信息的规范数据结构。

接收解析和持久化边界转换后的字段，提供可序列化的文档对象。
本模块定义数据及必要约束，供知识库与文档准备组件共享。
"""

from dataclasses import dataclass
from typing import Literal, Tuple


def _require_text(value: str, field_name: str) -> None:
    """校验必填文本字段。

    Args:
        value: 待校验的字段值。
        field_name: 用于错误定位的字段名称。

    Raises:
        ValueError: 字段不是字符串，或只包含空白字符。
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")


@dataclass(frozen=True)
class SourceMetadata:
    """源文件初检得到的内容信息，供资源登记和构建复用使用。

    Attributes:
        display_name: 用于展示的文件名。
        media_type: 根据扩展名与文件签名确认的媒体类型。
        content_hash: 完整文件内容的 SHA-256 十六进制摘要。
        size_bytes: 实际读取的文件字节数。
    """

    display_name: str
    media_type: str
    content_hash: str
    size_bytes: int


@dataclass(frozen=True)
class StoredAsset:
    """源文件保存后的资源信息。

    Attributes:
        asset_id: 资源存储中的内容标识。
        metadata: 文件初检与保存校验对应的元数据。
    """

    asset_id: str
    metadata: SourceMetadata


@dataclass(frozen=True)
class NativeTextBlock:
    """原生文字块及其在页面上的位置。

    Attributes:
        text: 文字层直接提取的内容。
        bbox_native: PyMuPDF未旋转页面坐标，单位为PDF点。
        bbox_norm: 显示方向下的归一化左、上、右、下边界。
    """

    text: str
    bbox_native: Tuple[float, float, float, float]
    bbox_norm: Tuple[float, float, float, float]


@dataclass(frozen=True)
class PdfPageText:
    """PDF读取器输出的原生文字、定位信息及整页图像引用。

    Attributes:
        page_number: 从1开始的文档页码。
        width: 显示方向下的页面宽度，单位为PDF点。
        height: 显示方向下的页面高度，单位为PDF点。
        rotation: 页面显示旋转角度。
        text: 原生文字层内容，扫描页可以为空字符串。
        text_blocks: 带位置的原生文字块，不含图片占位描述。
        page_asset_id: 显示方向下整页PNG的资源标识。
        image_width: 页图宽度，单位为像素。
        image_height: 页图高度，单位为像素。
        native_to_display: 未旋转坐标到显示坐标的六参数仿射矩阵。
    """

    page_number: int
    width: float
    height: float
    rotation: int
    text: str
    text_blocks: Tuple[NativeTextBlock, ...]
    page_asset_id: str
    image_width: int
    image_height: int
    native_to_display: Tuple[float, float, float, float, float, float]


@dataclass(frozen=True)
class NativeTextQuality:
    """原生文字的字符质量信号，供区域准备选择处理策略。

    Attributes:
        status: empty表示无非空白字符；suspect表示异常比例超限；
            usable表示通过当前字符检查，不表示语义已核实。
        char_count: 排除空白后的字符数。
        suspicious_char_count: 替换字符及控制、代理、私用、未分配字符数。
        suspicious_ratio: 异常字符占非空白字符的比例，空文本为0。
        reason_codes: 可用于诊断的原因代码。
    """

    status: Literal["empty", "usable", "suspect"]
    char_count: int
    suspicious_char_count: int
    suspicious_ratio: float
    reason_codes: Tuple[str, ...]


@dataclass(frozen=True)
class PdfTextQuality:
    """一页PDF原生文字及各文字块的质量检查结果。

    Attributes:
        page_number: 对应输入页面的1基页码。
        text_quality: 整页原生文字的字符检查结果。
        block_qualities: 与输入text_blocks顺序一一对应的检查结果。
    """

    page_number: int
    text_quality: NativeTextQuality
    block_qualities: Tuple[NativeTextQuality, ...]


@dataclass(frozen=True)
class PageTransforms:
    """页面原生坐标、显示坐标和图像像素间的变换。

    Attributes:
        native_to_display: 原生坐标到显示坐标的六参数仿射矩阵。
        display_to_pixels: 显示坐标到实际页图像素的六参数仿射矩阵。
    """

    native_to_display: Tuple[float, float, float, float, float, float]
    display_to_pixels: Tuple[float, float, float, float, float, float]


@dataclass(frozen=True)
class PageRecord:
    """绑定文档来源、视觉资源和文字质量的规范页面记录。

    由文档准备组件建立，后续区域和证据块沿用页面身份。

    Attributes:
        page_id: 构建内稳定的页面标识。
        doc_id: 所属逻辑文档标识。
        build_id: 所属构建标识。
        page_number: 从1开始的文档页码。
        width: 显示方向下页面宽度，PDF页面单位为PDF点。
        height: 显示方向下页面高度，PDF页面单位为PDF点。
        display_rotation: 页面显示旋转角度。
        page_asset_id: 整页显示图的资源标识。
        image_width: 整页图像素宽度。
        image_height: 整页图像素高度。
        transforms: 保留原生、显示与图像像素的变换关系。
        native_text: 原生文字层内容，尚未合并OCR结果。
        text_blocks: 原生文字及定位框，顺序与块级质量结果一致。
        quality: 页级及逐块原生文字质量信号。
    """

    page_id: str
    doc_id: str
    build_id: str
    page_number: int
    width: float
    height: float
    display_rotation: int
    page_asset_id: str
    image_width: int
    image_height: int
    transforms: PageTransforms
    native_text: str
    text_blocks: Tuple[NativeTextBlock, ...]
    quality: PdfTextQuality


@dataclass(frozen=True)
class LayoutRegion:
    """版面检测结果转换后的区域材料。

    Attributes:
        detection_index: 检测输出中的0基位置，不表示文档阅读顺序。
        region_type: 项目使用的text/title/caption/table/figure/unknown类别。
        raw_label: 检测器原始类别，用于来源追溯与分类扩展。
        bbox_pixels: 检测器在输入页图上的原始像素框。
        bbox_norm: 裁到可见页图后的显示归一化框。
        layout_score: 版面检测分数，未提供时为None。
    """

    detection_index: int
    region_type: str
    raw_label: str
    bbox_pixels: Tuple[float, float, float, float]
    bbox_norm: Tuple[float, float, float, float]
    layout_score: float | None


@dataclass(frozen=True)
class RegionQuality:
    """区域检测分数与关联原生文字质量，分别保留各自语义。

    Attributes:
        layout_score: 检测器返回的区域分数，缺失时为None。
        native_block_qualities: 与关联原生块索引顺序一致的文字质量。
        reading_order_status: pending/heuristic/review，区分未处理、几何推定及待复核。
        reading_order_reasons: 阅读顺序或空间包含关系的复核原因。
    """

    layout_score: float | None
    native_block_qualities: Tuple[NativeTextQuality, ...]
    reading_order_status: str = "pending"
    reading_order_reasons: Tuple[str, ...] = ()


@dataclass(frozen=True)
class RegionRecord:
    """包含位置、截图和原生文字候选的规范区域。

    Attributes:
        region_id: 页面内稳定的区域标识。
        page_id: 所属页面标识。
        region_type: 规范区域类型，未知类别保留为unknown。
        bbox_norm: 显示页图中的归一化边框。
        order_index: 几何推定的阅读顺序，有歧义或尚未处理时为None。
        text: 关联原生块按输入顺序组合的候选文字，不表示已恢复阅读顺序。
        asset_id: 区域截图资源标识。
        provenance: 当前材料的来源类型集合。
        quality: 检测分数与逐块文字质量。
        native_block_indices: 原生块在所属页面中的位置，保持质量对应关系。
        raw_label: 检测器原始类别。
        bbox_pixels: 检测器原始像素边框，便于核对裁剪。
        parent_region_id: 唯一确定的最小空间包含框，不代表已确认语义归属。
    """

    region_id: str
    page_id: str
    region_type: str
    bbox_norm: Tuple[float, float, float, float]
    order_index: int | None
    text: str
    asset_id: str
    provenance: Tuple[str, ...]
    quality: RegionQuality
    native_block_indices: Tuple[int, ...]
    raw_label: str
    bbox_pixels: Tuple[float, float, float, float]
    parent_region_id: str | None = None


@dataclass(frozen=True)
class OCRLine:
    """一条OCR结果及其映射回显示整页的位置。

    Attributes:
        line_index: OCR输出中的位置，不表示已核验的阅读顺序。
        text: 识别出的原始文字。
        confidence: 识别模型分数，不是答案正确概率。
        polygon_norm: 显示整页上的归一化四边形。
        bbox_norm: 包围该四边形的归一化矩形。
    """

    line_index: int
    text: str
    confidence: float
    polygon_norm: Tuple[Tuple[float, float], ...]
    bbox_norm: Tuple[float, float, float, float]


@dataclass(frozen=True)
class RegionTranscription:
    """区域原生文字与OCR核对结果，保留两路原始材料。

    Attributes:
        region_id: 所属区域标识。
        status: agreed/ocr_only/native_only/conflict/review/empty。
        native_text: 原生候选文字。
        ocr_lines: OCR原始结果，包含页级位置与识别分数。
        selected_text: 当前规则选用的文字；冲突或待复核时为None。
        selected_source: native_text或ocr；未选定时为None。
        low_confidence_line_indices: 低分且非空的OCR行索引。
        reason_codes: 核对原因，供质量汇总和后续处理使用。
    """

    region_id: str
    status: str
    native_text: str
    ocr_lines: Tuple[OCRLine, ...]
    selected_text: str | None
    selected_source: str | None
    low_confidence_line_indices: Tuple[int, ...]
    reason_codes: Tuple[str, ...]


@dataclass(frozen=True)
class TableGridCell:
    """结构恢复阶段的单元格，不进行数值或单位推断。

    Attributes:
        row_index: 单元格起始行，0基索引。
        col_index: 单元格起始列，0基索引。
        rowspan: 覆盖行数。
        colspan: 覆盖列数。
        raw_text: 原始提取文字，空字符串不转换为0。
        issues: 仅影响该物理格的几何或结构问题。
        bbox_norm: 单元格在显示整页中的归一化边框。
    """

    row_index: int
    col_index: int
    rowspan: int
    colspan: int
    raw_text: str
    bbox_norm: Tuple[float, float, float, float]
    issues: Tuple[str, ...] = ()


@dataclass(frozen=True)
class TableGrid:
    """原生或视觉结构恢复的共同网格，供规范表格处理使用。

    Attributes:
        grid_id: 区域内的网格标识。
        page_id: 所属页面。
        region_id: 来源表格区域。
        row_count: 网格行数。
        col_count: 网格列数。
        bbox_norm: 表格在显示整页中的归一化边框。
        cells: 每个物理单元格只出现一次，跨格用span表达。
        asset_id: 来源区域截图，可能比实际表格范围更大。
        provenance: 结构提取方法。
        parse_status: 网格检查状态，不表示格值语义已核实。
        issues: 缺格、覆盖冲突等结构问题。
        raw_html: 视觉模型的原始结构HTML，原生路径为空。
        structure_score: 视觉结构模型分数，与OCR/版面分数分开。
        warnings: 贴边等表级提示，与已确认结构错误分开。
    """

    grid_id: str
    page_id: str
    region_id: str
    row_count: int
    col_count: int
    bbox_norm: Tuple[float, float, float, float]
    cells: Tuple[TableGridCell, ...]
    asset_id: str
    provenance: str = "native_lines"
    parse_status: str = "unchecked"
    issues: Tuple[str, ...] = ()
    raw_html: str | None = None
    structure_score: float | None = None
    warnings: Tuple[str, ...] = ()


# 保留已有原生入口的类型名称，两个结构后端使用同一份网格契约。
NativeTableGrid = TableGrid


@dataclass(frozen=True)
class TextSelection:
    """原生文字与OCR核对后的选择，供区域和单元格共用。

    Attributes:
        status: 一致、单路、冲突、复核或空状态。
        selected_text: 可采用的原始文字，未选定时为空。
        selected_source: native_text或ocr，未选定时为空。
        low_confidence_line_indices: 低分非空OCR行位置。
        reason_codes: 选择依据与复核原因。
    """

    status: str
    selected_text: str | None
    selected_source: str | None
    low_confidence_line_indices: Tuple[int, ...]
    reason_codes: Tuple[str, ...]


@dataclass(frozen=True)
class SourceFile:
    """已经登记的源文件信息，作为文档准备组件的输入。

    文件由知识库登记后，以资源标识交给解析组件读取。记录在一次
    构建中保持不变，解析产生的页面和表格沿用其文档与构建身份。

    Attributes:
        doc_id: 逻辑文档的唯一标识。
        build_id: 本次文档构建的唯一标识。
        asset_id: 原文件在资源存储中的标识。
        display_name: 用于页面展示的原始文件名。
        content_hash: 文件内容的摘要，用于构建复用和内容校验。
        media_type: 源文件的标准媒体类型，例如 application/pdf。
    """

    doc_id: str
    build_id: str
    asset_id: str
    display_name: str
    content_hash: str
    media_type: str

    def __post_init__(self) -> None:
        """创建记录时校验必填字段。

        Raises:
            ValueError: 任一必填字段不是非空字符串。
        """
        for field_name in (
            "doc_id", "build_id", "asset_id", "display_name",
            "content_hash", "media_type",
        ):
            _require_text(getattr(self, field_name), field_name)


@dataclass(frozen=True)
class BuildContext:
    """一次文档构建所需的工作区和配置引用。

    与 SourceFile 一同传入文档准备组件。配置引用由启动装配和
    知识库确定，工作区由资源存储解析为实际可写位置。

    Attributes:
        build_id: 对应 SourceFile 的构建标识。
        workspace_ref: 本次构建暂存工作区的资源引用。
        parser_profile: 解析、OCR与分块配置的版本化标识。
        index_profile: 嵌入与索引配置的版本化标识。
        schema_version: 规范文档数据契约的正整数版本号。
    """

    build_id: str
    workspace_ref: str
    parser_profile: str
    index_profile: str
    schema_version: int = 1

    def __post_init__(self) -> None:
        """创建上下文时校验配置引用及契约版本。

        Raises:
            ValueError: 必填文本为空，或契约版本不是正整数。
        """
        for field_name in (
            "build_id", "workspace_ref", "parser_profile", "index_profile",
        ):
            _require_text(getattr(self, field_name), field_name)
        if type(self.schema_version) is not int or self.schema_version < 1:
            raise ValueError("schema_version must be a positive integer")

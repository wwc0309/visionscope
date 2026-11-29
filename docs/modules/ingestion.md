# ingestion：文档准备

统一入口DocumentPreparer.prepare接收源文件及构建上下文，输出[PreparedDocument](../contracts.md)。本模块在上传建库时工作，负责把PDF/图片转换成可保存、可检索、可复查的规范资料，不回答用户问题。

## 功能定义与预期效果

| 功能 | 定义 | 预期效果 |
|---|---|---|
| 页与区域准备 | 提取原生文字、版面、页图、区域图及变换 | 文本、矢量图、扫描区域有共同定位依据 |
| 区域OCR | 对无文字层或不可靠区域识别，复用可用原生文字 | 图文混排不会因页面有文字层而直接丢图/扫描文字 |
| 阅读顺序与标题 | 使用版面结果组织多栏/段落，继承标题路径 | 减少左右栏交叉拼接、孤立短段等上下文错误 |
| 规范表格 | 复用HTML/可靠原生结构，恢复网格、跨格、表头与单位 | 文字检索和后续计算使用同一份结构底稿 |
| 检索块准备 | 正文按段落/token、表格按带表头行组、图像按区域生成表示 | 编码输入受控，长表不会丢失行的语义 |
| 质量与来源 | 保留原图、原文、识别来源及缺失/歧义状态 | 下游能区分真实内容、生成描述和识别失败 |

## 工作流程

1. 读取SourceFile和BuildContext，识别PDF/直接图片。所有生成资源写本构建暂存区，由AssetWriter端口登记，不能覆盖其他文档文件。
2. PDF逐页提取原生文字及框，渲染显示页图并保留坐标变换；直接图片读取实际尺寸/方向并保留原图。
3. 版面适配器检测文本/标题/表格/图像区域。文字是否可用与是否有待识别图片区域分开判断；不用固定50字符独占决定整页走向。
4. 原生文字可用时优先保留；缺失/明显异常区域补OCR。按区域和内容匹配合并重复转录，不因页面同时有两路识别就重复创建事实。
5. 按区域裁图，尤其是表格与矢量图；嵌入图片提取可以辅助，不能作为图表唯一入口。阅读顺序保留区域order及原框，无法确定时标质量问题。
6. 统一表格结构，检查行列/跨格/表头/单位和空值。保存TableRecord和截图；结构不足保留partial/image_only/failed，已知格仍保留。
7. 生成正文/标题、表格行组及图像检索块，记录来源与关联。图注/OCR先作为图像文字入口；缺少文字入口的重要图可配置生成短描述并标model_caption。
8. 校验构建身份、资源可读、页/区域/格来源和长度，汇总PreparedDocument交给knowledge；本模块不切活动版本。

## 原生文字质量检查

`preparer.prepare_page_regions(page, detector=..., cropper=..., min_block_overlap_ratio=0.8)`接通版面检测、原生文字关联和区域截图，返回RegionRecord。detector遵循LayoutDetector接口；cropper为已绑定资源存储/工作目录的裁图函数。区域保存原标签/原框、截图、关联块索引及逐块质量，原生候选文字按原输入顺序组合，order_index保留None，等待阅读顺序阶段。重叠区域不因匹配到同一文字就被删除；空检测仍保留原页面。此阶段不恢复表格网格、不执行OCR，也不宣称混合区域已自动拆分。

PDF页面准备入口为`preparer.PdfPagePreparer(reader, max_suspicious_ratio=0.05).prepare_pages(source, context)`。先确认来源与上下文build_id一致且类型为PDF，经PdfReader端口读取材料，调用assess_pdf_text，并建立PageRecord。页面身份在同一构建和页码内稳定；原生文字/框/页图引用沿用读取结果，质量独立保存。PageTransforms记录原生到显示方向及显示到实际像素的映射。返回内存中的页面序列，交后续版面与区域处理；DocumentPreparer已将其与区域、转录及检索块组装为PreparedDocument；数据库持久化由knowledge构建流程接入。

`quality.assess_native_text(text, max_suspicious_ratio=0.05)`检查一段提取文字，返回NativeTextQuality。非空白字符为统计分母；Unicode替换字符以及控制、代理、私用、未分配字符计入异常信号，不按中文/英文字母白名单排除公式与其他语言。无非空白字符返回empty，异常比例超过配置上限返回suspect，其余为usable；发现异常但未超限时仍保留计数和原因。0.05为初始配置，随parser_profile及实际文档样本校准。

`quality.assess_pdf_text(page, max_suspicious_ratio=0.05)`接收PdfPageText，返回PdfTextQuality，独立保留页级和逐块结果；局部异常不被整页平均掩盖。检查不修改原文、不删除文字块、不调用OCR，usable只表示通过当前字符规则。区域准备同时结合版面及文字覆盖情况决定补OCR的位置，不能因标题很短就把整页判为扫描页，也不能因页级结果usable就跳过图表/扫描区域。

## 表格结构、配置与规范化

统一入口prepare_table_region负责原生/视觉选择、区域OCR复用、规范化及双检索表示，返回TablePreparationResult。可靠原生优先，原生单表不完整可尝试完整视觉结构；多原生候选全部保留，不用单张视觉网格覆盖。技术失败按阶段记录degraded；无结构仍有image_only表及截图块。完整分支见[表格建库流程](../table-pipeline.md)。

原生表格入口prepare_native_table_grids读取PDF表线；视觉入口prepare_visual_table_grid读取区域截图。两者输出共同TableGrid，经validate_table_grid检查跨度、覆盖、重叠和格数。结构HTML只表达网格，格值来自原生文字与OCR；截图、HTML和结构分数保留。

格级问题放TableGridCell.issues；table_touches_region_boundary与旧聚合clipped_visual_cell提示转入warnings。贴边不是已证实截断；completeness保持uncertain，单个位置明确的数值仍可保留。覆盖缺口/重叠影响集合完整性，只有受影响格或无法定位的问题阻断相关数值，不能因一处局部异常抹除整表。

规范入口为build_table_record(source, page, region, grid, transcription=..., header_row_count=None, row_key_column=..., column_units=...)，内部按下列顺序执行：

1. reconcile_table_cells只关联已有OCR与物理格并核对文字，输出role=unassigned、schema_status=unresolved的中间记录。唯一匹配默认要求交集/OCR行面积达到0.8，低分门槛默认0.7；跨格歧义保留原行和受影响格。每格只核对一次，不重跑模型。
2. header_row_count明确提供时使用显式配置，0表示暂不确定表头。为None时调用suggest_table_schema；仅无歧义candidate自动采用，记heuristic及格级依据，review/unresolved不自动采用。明确行键/单位覆盖候选，配置身份由parser_profile管理。
3. finalize_table_record复用格内选择、OCR和来源，应用表头/行键/单位。单元格身份不变，不重新关联文字。表头空角允许为空；数据列缺少可靠表头或行键时不形成可用规范数值。

suggest_table_schema默认最多检查3行顶部表头、至少2行连续数值数据。寻找文字前缀向数值数据区的转换，唯一非空不重复文本列作为行键候选。数字在1900—2100范围内还须有年份/年度/year等上下文才标年份歧义；数值首行等其他不确定形式继续保留未确定。局部数据格问题不自动使可靠表头全部失效。

明确“单位:/unit:”标记保留原单位，即使尚未配置换算。括号/斜杠中的已知单位符号也可提取；未知括号内容作为header_annotation保留原文和cell_ids，标unit_or_note_unresolved，不静默丢弃或猜成单位。同列不同单位仍记录冲突。单位提取与换算支持分开，不根据指标名补币种或倍率。

数值解析共用table_values.normalize_table_value（亦从table_normalization导出），用Decimal字符串保留精度；支持规范逗号分组、符号、小数和百分号，12%保存为12与%。空白为missing，横线为unknown，真实0为value；合并格单份，原文和声明单位同时保存，不自动换算。未核对、重叠、裁边格及关系不明确格保持review，其他可靠格独立规范化。表格parse_status、schema_status与completeness分别表示解析问题、配置来源与集合完整性，均非正确率。

## 表格行组分块

chunking.chunk_table_rows(table, count_tokens=..., tokenizer_profile=..., max_tokens=480, max_rows=20)接收完成配置阶段的单页表格，返回EvidenceChunk序列。每块重复表头、列单位及口径说明，正文按物理单元格写入；跨行合并形成不可拆行组，原值不重复。row_range为0基左闭右开，source_refs覆盖本块表头和数据格，asset_ids仍指向原表截图，parent_table_id关联规范表格。

完整文本包含表头/单位后再计数；count_tokens必须来自后续编码器实际tokenizer并包含特殊token，tokenizer_profile标识其规则。预算默认480/20是开发起点。prepare_table_chunks返回超限范围并保留其他行组；严格chunk_table_rows仍对任一超限抛错。prepare_table_region记录范围及阶段问题，每表始终保留table_image，不截断原材料或将超限文本送编码器。测试中的确定性计数器只是边界夹具，不能当作真实编码器token统计。

检索文字中的待复核值明确标记；quality携带解析、配置和完整性状态。块用于召回，查值与计算继续读取TableRecord，不从检索字符串恢复数值。chunk_table_image另提供每表独立视觉入口，附预算内真实表头/单位及单表区域转录；原文未核对时显式标记，无文字时仅走图像编码。通用正文/图片表示由DocumentPreparer统一组装，详见[文档准备流程](../document-preparation.md)。

## 区域顺序与转录

正文入口text_chunking.prepare_page_prose接同页全部区域、已有转录及调用方提供的标题路径，只选择text区域。结构区域内/明显重叠正文保留deferred，同源同文且同标题上下文才记录重复对应；其他交叉正文分别保留并标质量线索，不跨栏/跨区域拼接。

chunk_text_region复用选定文字或可用原生材料，标题与正文合计量长；优先段落/句末/换行边界，再以Unicode字符位置兜底。实际输出完整计数，保留原文字符范围、重叠上限和未编码范围；标题占满预算或单字符超限不会静默截断。默认max_tokens=480/overlap_tokens=60为起点，真实tokenizer由编码适配器注入。详见[正文分块流程](../text-pipeline.md)。

`reading_order.organize_page_regions(page, regions, min_column_gap_ratio=0.02, max_regions=500)`处理同页区域的空间层级与常见中英文横排顺序。唯一最小严格包含框作为parent_region_id，保留父子双方内容；同面积候选父框不强选。排序在同层先找竖向栏间空白，再按上下空白分段；横向分段优先考虑覆盖内容宽度80%以上的跨栏框邻接空白，以减少跨栏标题造成的交替读栏。单栏不重叠段落直接上下排序，其他情况递归处理并限制深度。

正常结果标heuristic并写order_index，不表示经过语义模型核实。交叉/重复框、父框歧义、过窄栏缝、无法切分或深度超限进入review；该页order_index留空，候选序列、原框、原文、截图和原因仍保留。父节点在子节点之前形成结构遍历顺序，不将父子文字重复拼接成正文。此阶段不拆分混合图像、恢复OCR行序或认定表格单元格关系。空间空白递归分割的基础参考：https://haralick.org/conferences/71280952.pdf ；具体规则为项目几何基线，后续按实际布局评估。

区域转录核对使用`transcription.transcribe_region(page, region, ocr=..., min_ocr_confidence=0.7)`，经RegionOCR端口取得完整原始结果，与原生候选比较。比较仅折叠连续空白，不删全部空白、不改金额/单位/标点/大小写；一致且原生字符检查可用时选择原生文字。仅OCR且非空行均达到阈值时选择OCR，仅原生且质量可用时保留原生；两路不同为conflict，低分或疑似异常为review，无文字为empty。conflict表示转录差异，不等同文档事实冲突。未能选择时selected_text为None，两路原始材料仍保留。当前逐个调用选定区域以核对，不根据“有原生块”就跳过OCR，也不在本阶段自动拼接有差异的两路内容；后续结合区域覆盖和实际错例校准复用策略。

区域与原生文字的初步匹配使用`preparer.select_native_block_indices(page, bbox_norm, min_block_overlap_ratio=0.8)`。交集面积除以文字块面积，达到阈值则返回该块在text_blocks中的索引，保持输入顺序，并可沿相同索引读取块级质量。比例描述块内包含关系，不是区域内容完整度；函数不按质量删除候选，也不确定多区域间唯一归属。0.8为可配置起点，后续结合实际版面检测结果校准；区域位置由原生定位或版面适配器提供。

已有HTML优先解析rowspan/colspan，不先转Markdown再逆向解析。原生可靠表线/文字框可恢复单元格；使用行框与列框时要形成交集网格，不能混合框列表当单元格。线段端点统一取min/max，不依赖绘制方向。

保留表名、行键、多级表头路径、全局/行列单位、原始文字、规范值及脚注口径。合并值只有一个身份，不展开成可重复求和的多个值。0、空白、“—”、OCR未知分别表示，只有材料语义明确才把符号映射成数值。

suggest_table_continuations检查邻页、明确续表标题、标题主体、表头/列单位/行键/口径一致，返回带理由的candidate；多个前表符合时全部ambiguous，不自动合并。首版无需普遍自动解决复杂跨页表，所需输入关系明确才允许下游计算。结构parsed仍不等于所有格值无误。

表内原生文字仅在同页且唯一可靠归属时关联父表；保留原数据，后续上下文按关联折叠。不为去重删除无法确定归属的正文。

## 文档级调度

DocumentPreparer.prepare逐页协调区域、原生材料恢复、表格准备、按需转录、标题/图注、文字与视觉块，最后验证来源与资源清单。prepare_region_transcription复用可用原生文字，缺失或异常才OCR；已有父区域OCR可按位置复用，结构内正文不重复识别。每页保留完整页图入口，跨版面原生块作为native_fallback补充材料，不污染标题/阅读顺序。

默认标题只继承最近可靠标题，显式heading_levels可提供层级；顺序不明不自动延续。图注几何关联标heuristic/ambiguous，关联来源独立。具体调用、错误与交付字段见[文档准备流程](../document-preparation.md)。

## 输入、输出与配置

输入：`SourceFile + BuildContext`，包含原文件引用、构建ID、工作区、解析/分块/描述配置。外部能力为PDFReader、LayoutOCR、AssetWriter及可选Captioner端口。

输出：`PreparedDocument{source,context,pages,regions,transcriptions,chunks,tables,assets,associations,title_sources,candidate_grids,continuations,issues,quality,execution_status}`。所有派生块具备来源；表格有截图引用和结构状态；图片可没有文字但不能只有占位词冒充内容；没有模型tensor或本机绝对路径穿过公共契约。

配置包括页数/像素/时间限制、OCR设备、版面/OCR版本、文字质量规则、分块tokenizer/长度/重叠、表格行组预算、图像描述开关与调用预算。正文初始约400—600token、重叠约60仅作开发起点，编码前再次检查实际长度。

## 异常与验收

损坏/加密不可读PDF返回明确错误；部分页失败可返回剩余资料及页级错误，完全不可用不正常发布。OCR无分数保留None；图片能读而文字不清保留图像证据。坐标换算失败禁止假装精确高亮。

验收材料覆盖原生页、扫描页、混排页、多栏、矢量图、同页多表、无边框/合并表头/续页、非正方形直接图片。检查原格值/表头绑定、区域截图与页框对应、反向表线范围、空/0区分和长表表头继承。预期是可解释质量与可用结构，不以保留截图宣称识别已正确。

实现参考可采用已有PDF遍历/渲染/裁图片段，OCR返回整理按实际版本适配；原错误聚类和占位图片描述不直接复用。

职责摘要：本模块设计区域级多模态文档准备，将原生文字、OCR、表格网格及视觉资源统一成带来源和质量状态的知识草稿，为检索与查询工具提供共同底稿。

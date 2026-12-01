# infrastructure：模型、存储与外部服务适配

本模块将第三方能力接到公共端口；业务规则在相应业务模块，不由SDK返回结构决定。参见[契约](../contracts.md)。

## 适配能力

查询侧已接入ChatCompletionsModel与ProcessorInputCounter、TavilySearchProvider、逐跳公开网络PublicPageFetcher、QueryImageStore/图片页准备和QueryArtifactStore。服务参数经RuntimeConfig装配，HTTP单次调用、精确任务输入预算与会话/来源边界见[查询与回答](../query-workflow.md)。

| 适配器 | 职责 | 输出/约束 |
|---|---|---|
| PDF/图像读取 | 文件打开、原生提取、渲染、裁图、坐标变换 | 规范原始页面/区域材料，无全局活动索引写入 |
| 版面/OCR | 调用选定PaddleOCR管线并映射实际结果 | 区域类型/文字/HTML/分数分别记录，缺分为空 |
| TextEncoder | BGE等模型的批量文本与query编码 | 向量及space/model/preprocess身份 |
| VisionEncoder | CLIP对应文本/图像编码 | 仅同一对齐空间可比较，实际维数不硬猜 |
| TextReranker | 问题-文本对评分 | 原始分数和截断信息，不充当统一概率 |
| Generator/Assessor | API或本地开源模型图文推理 | 规范内容、格式/用量/模型身份、实际输入处理信息 |
| Repository/IndexStore | SQLite数据、按build搜索、BM25恢复/缓存 | 尊重snapshot与事务，不自行扩大范围 |
| Asset/ArtifactStore | 原文件、页/区域图、本次网页快照和trace资源 | 不透明ID、访问范围、路径约束与生命周期 |
| Search/FetchClient | HTTP搜索/提取、超时/限流映射 | 规范搜索项/正文，不生成业务答案 |

拟定模型候选为BGE-M3、Chinese-CLIP base、文本reranker、图文API及Qwen3-VL-2B本地实验适配器；精确revision和依赖在小样试跑后锁定。候选并不代表已下载或验证可运行。

## 共同调用流程

reranker.BgeTextReranker提供固定BGE-reranker-v2-m3句对评分，实际tokenizer完整计数、CPU/FP32按需加载，超长返回未评分状态，其他技术异常向上传播。index_store的chunk_kinds过滤在向量TopK前执行，用于视觉子池。详见[重排与视觉分配](../reranking.md)。

publication.SqlitePublicationStore在同库事务内复用材料/索引完整校验，以预期活动版本控制切换，持久保存尝试与不可变查询快照。旧build的published状态保留供既有快照读取；失配/撤权/损坏均拒绝。见[发布与快照](../publication-snapshots.md)。

索引适配为`index_store.SqliteBuildIndexStore`与`keywords.JiebaKeywordAnalyzer`，同库事务保存float32向量、固定词项配置、块长度与词频。按明确构建/空间精确向量搜索及按完整所选语料计算BM25，空范围不扩大，空间不兼容/损坏明确报错。保存仅形成草稿，快照与应用层负责发布/授权。见[索引流程](../index-storage.md)。

编码适配为`models.BgeTextEncoder`与`models.ChineseClipEncoder`，固定官方提交、CPU/FP32按需加载，实际tokenizer计数与编码共享配置。BGE使用CLS/L2，CLIP调用图文投影并共享space；从模型配置读取1024/512维并检查输出，完整输入超限报错。详情及依赖见[文本与图像编码](../encoding-pipeline.md)。

视觉表格结构入口为`visual_table_parser.PaddleTableStructureReader(assets, workspace_root=..., model_name="SLANet_plus", device="cpu").extract(page, region)`。校验同页表格区域及截图尺寸，按需加载模型并串行调用TableStructureRecognition；已有ocr依赖即可运行。只接收带有效单元格框的SLANet/SLANet_plus，SLANeXt不作为此接口的直接替换。参考[PaddleOCR表格结构识别](https://www.paddleocr.ai/v3.3.1/en/version3.x/module_usage/table_structure_recognition.html)。

`normalize_visual_table_result`接收structure标签序列、bbox四边形及可选结构分数。有界解析单表tr/td/th与rowspan/colspan，按物理单元格顺序核对格框数量；不执行HTML，不采用模型生成的格内文字。截图内坐标经共用geometry.region_pixel_bounds映射回整页；无效可见格跳过并记录、越界格裁剪后在TableGridCell.issues定位，表级聚合提示与逐格问题分别处理。返回带原HTML/分数/来源的TableGrid，格值留空交已有OCR。临时图退出清理，结构坏格式与模型失败明确抛错。

原生有线表格适配为`table_parser.NativePdfTableReader(assets, max_grid_slots=5000).extract(source, page, region)`。使用PyMuPDF find_tables的lines策略，区域显示框先逆变换到原生坐标，临时打开的文档页在内存中设为未旋转方向提取；保存的原PDF与显示页图不变。复制行列、原文字和单元格框后关闭文档，按原始边界恢复rowspan/colspan，再映射单元格位置回显示整页。返回全部候选NativeTableGrid，不选择第一张覆盖其他表；没有原生表线时返回空。表格触及区域边界时附table_touches_region_boundary风险提示，经共同检查转入warnings；集合完整性保持uncertain，不将贴边直接等同于截断或抹除其他格值。单元格文字保留原样，None占位由跨度解释，不做邻格填充值。

区域OCR入口为`ocr.PaddleRegionOCR(assets, workspace_root=..., device="cpu").recognize(page, region)`，默认调用PP-OCRv5_mobile_det与PP-OCRv5_mobile_rec。模型名可配置，首次使用加载并在实例锁内复用；SDK识别分数阈值设0以保留低分原始结果。关闭文档方向、展平及文字行方向预处理，使rec_polys保持在输入截图坐标系，后续若启用几何预处理需同步恢复映射。读取前校验页面归属及截图尺寸，临时PNG退出清理，调用失败明确抛错。

`ocr.normalize_ocr_lines(page, region, result)`接收rec_texts/rec_scores/rec_polys，核对长度与字段；四边形经裁图实际取整原点偏移，转换到显示整页归一化坐标，同时保存轴对齐包围框。SDK分数和文字保持原意，不将识别分数作为答案概率。图内点裁到截图可见范围；不能把区域内坐标直接作为整页坐标。

版面模型适配入口为`parsers.PaddleLayoutDetector(assets, workspace_root=..., model_name="PP-DocLayout-S", device="cpu", score_threshold=0.5).detect(page)`。首次检测加载模型，后续复用实例；实例锁保护模型加载与推理。受管理资源临时复制为有PNG扩展名的输入，尺寸与页面核对后调用LayoutDetection.predict。保留SDK的NMS去重，区域合并模式设union以保留嵌套候选；返回结果经normalize_layout_boxes转换，临时文件退出清理。模型名、设备、权重目录与阈值可配置，加载/推理异常保留异常链并显式抛出，不改为空检测结果。

CPU验证环境固定PaddleOCR3.5.0、PaddleX3.5.2、PaddlePaddle3.2.1，见ocr可选依赖。官方示例页已通过真实PP-DocLayout-S推理及区域截图链路验证；模型选择与阈值效果仍按项目评测集比较，不以官方示例单页推导通用准确率。

配置读取 → 校验允许的模型/端点与凭据存在 → 按需获取共享实例 → 规范输入转SDK形式 → 受预算/截止时间约束的调用 → 映射规范输出和用量 → 映射错误并释放临时资源。

模型加载按进程复用，设备分别配置；PyTorch可用GPU不意味着Paddle环境也可用。CPU是当前无GPU环境的候选起点，加载/首次推理与热调用分开测。必要时OCR使用独立环境工作进程，通过规范数据交互，不把Paddle结果原对象传给业务。

业务逻辑不出现供应商专属模型初始化、SQLite连接或requests调用。bootstrap选择具体适配器并注入组件；切换供应商后要重新核对图像输入、结构输出和用量支持，不能假定所有兼容接口行为完全相同。

## 编码与生成要求

版面结果转换入口为`parsers.normalize_layout_boxes(page, boxes)`，接收PaddleOCR版面检测结果的boxes字段：每项包含label、coordinate（四数列表或元组）、可选score。框必须对应输入显示页图的实际像素坐标。转换保留原标签与原框，生成归一化可见框；表格/正文/标题/图注等映射为项目类型，未知类别为unknown但保留原标签，缺分为None。检测输出序号不充当阅读顺序，完全位于页外的框不进入结果；格式错误明确返回异常。规范结果可接裁图与原生文字关联。模型推理调用与此格式转换分别验证，空检测不意味着页面为空。

区域裁图入口为`parsers.crop_page_region(page, bbox_norm, assets=..., workspace_root=...)`。输入PageRecord和基于显示整页的0至1边框，核对实际页图尺寸及RGB格式，按像素宽高映射边界，左/上向下取整、右/下向上取整，保存PNG并返回StoredAsset。原页图不修改，暂存文件退出时清理；来源关系和原始边框由调用方保留。框来自原生定位或版面检测，本函数不执行区域检测或内容识别。

PDF读取入口为`parsers.PdfTextReader(assets, workspace_root=..., max_pages=300, render_dpi=144).read(source)`。它通过asset_id取回受管理文件，返回按页排列的PdfPageText。原生文字同时保留页级文本及NativeTextBlock；文字框经rotation_matrix转为显示坐标，裁到可见页范围后归一化，原框与变换同时保留。sort=True用于初步排序，复杂版面阅读顺序由区域准备处理。

每页按显示方向渲染RGB PNG，默认144 DPI，单页最多2000万像素；在分配页图前检查像素上限。临时文件放在服务配置的workspace_root下的独立读取目录，命名page_0001.png等；保存时复用资源存储，以内容摘要确定最终asset_id，读取退出时清理临时PNG。页对象记录page_asset_id及实际像素宽高，扫描页原生文字为空时也保留页图。资源写入与构建发布分开，后续构建产物清单维护资源归属与生命周期。

文本模型按实际模型说明处理query/文档、池化和归一化；切换BGE版本不只改名称。空列表返回合法空结果，长度超限显式报告；多批输出顺序与输入对应。CLIP图像文件及时释放，query文本与索引图像使用配对编码器。

本地生成正确使用processor和chat template，传入真实图片及像素设置；裁掉输入前缀后解码，显式记录解码参数。远程API不接收本地file://路径，按支持方式传图像内容或受控可达资源；不得为方便而把私有文件公开托管。适配器返回变换/错误，不静默省略不支持的图片。

测得的usage按供应商定义记录，缺usage标未知；不能把估计值混为账单事实。模型上下文预算能本地精确检查时实际检查，远程能力有限时保留保守估计和超长错误。

## 存储与网络约束

prepared_store.SqlitePreparedStore与SqliteBuildCatalog使用同一数据库，先初始化登记表。规范材料写入prepared_documents与逐对象prepared_records，完整写入在一次事务内完成；构建不可覆盖、每条/整份摘要、数量与格式校验、类型恢复及带build的定向读取见[规范材料保存](../prepared-storage.md)。prepared_codec只按程序内固定契约恢复JSON，不执行pickle或来自文档的类名。

构建登记由`catalog.SqliteBuildCatalog`适配：`register(SourceFile, BuildContext)`在同一事务中登记逻辑文档与queued构建，并按doc_id、内容摘要、解析/索引配置及schema版本复用既有记录；`get(build_id)`还原同一SourceFile/BuildContext。登记记录与索引发布分别处理。原文件资源仍由LocalAssetStore管理，数据库记录其asset_id。

源文件初检入口为`storage.inspect_source(file_path, max_bytes=...)`，返回SourceMetadata。扩展名与PDF/PNG/JPEG签名匹配后，分段计算完整内容的SHA-256并统计字节数；知识库将该元数据与登记的文档/构建/资源身份组合成SourceFile。暂存文件在上传写入结束后初检，后续解析器承担结构读取与页面解码。

`LocalAssetStore(root)`管理原文件：`save_source`返回StoredAsset，`get_path`将已获准读取的asset_id解析为内部路径。资源ID为`sha256_`加内容摘要，磁盘按摘要前两位分目录；相同内容共享资源标识，来源文件名分别留在上传元数据。保存先写同目录临时文件，复核复制字节数/摘要，关闭句柄后原子替换，失败清理临时文件。文档访问范围校验和构建发布由知识库/应用完成，资源存储不直接作为公开路径接口。

SQLite首版单写入，事务由知识库发布用例明确触发，连接/锁/线程策略在适配实现处理。向量范围过滤先于TopK；持久记录和BM25构建键一致。归一化向量按所声明空间搜索，模型变化需要新索引配置。

文件只写var/分配工作区，解析资源由资产引用定位。web fetch验证目标、重定向和体积；客户端默认不隐式多次重试，重试由application记账。密钥读取环境变量，日志脱敏；免费模式不偷偷转付费模型或更换推理基座。

## 错误、验收与摘要

第三方异常转换成DEPENDENCY_UNAVAILABLE、RATE_LIMITED、MODEL_TIMEOUT、CONTEXT_TOO_LARGE等规范错误，保留可安全诊断信息。模型拒绝/格式不符与HTTP错误分开；适配器不得把失败改为空答案。

验收：一页原生与扫描真实输出、文本/图像真实向量维度及空间、query图进入真实请求、本地decode前缀正确、SQLite重启读取、scope限定索引、超时/429无隐藏重试、日志无凭据。替换假端口可用于流程测试，但正式连通需真实记录。

职责摘要：本模块设计可替换的模型、OCR、持久化与网络适配，将第三方差异限制在明确边界内，并输出可追踪的资源、用量和技术错误。

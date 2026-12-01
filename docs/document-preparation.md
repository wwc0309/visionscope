# 文档准备与图文材料交付

`DocumentPreparer.prepare(source, context)`将已登记PDF或PNG/JPEG转换成PreparedDocument。SourcePagePreparer分派PDF页准备或ImagePagePreparer；图片先规范方向/RGB，形成空原生层单页，后续共用版面/OCR/表格和分块。页面、正文、规范表、图像、来源与阶段问题在同一构建身份下交付给knowledge，准备过程不切换活动索引或生成用户答案。

## 工作流程

```mermaid
flowchart TD
    A[SourceFile + BuildContext] --> B[PDF逐页读取：原生文字、质量、页图]
    B --> C[版面区域与原生材料关联]
    C --> D[阅读顺序与区域关系]
    D --> E[表格准备：结构、转录、行组与截图块]
    D --> F[其他区域按需OCR或复用原生文字]
    F --> G[有来源标题上下文与图注关联]
    G --> H[正文、标题与图注文字块]
    G --> I[图片与待复核区域视觉块]
    B --> J[每页完整页图视觉入口]
    E --> K[PreparedDocument]
    H --> K
    I --> K
    J --> K
    K --> L[来源、范围和资源清单校验]
    L --> M[交给知识构建]
```

## 版面、原生文字与页图

版面模型只负责区域类别、位置和检测分数，文字OCR单独调度。原生块关联后检查未匹配材料：未检测到的独立文字块补为正文区域；跨越多个已检测区域的原生块保留为native_fallback材料，不参与普通阅读顺序和标题层级推定，避免粗粒度原生块扰乱版面。

所有页面都有完整page_image入口，覆盖模型漏检的矢量图、扫描区域等可见内容。正常页的完整页图不填通用文字描述，后续直接图像编码。检测为空或检测失败时保留整页区域、原生文字与可用转录；两者分别记录layout_empty与layout_failed。

PDF打开/逐页读取阶段的致命错误直接报错；已准备页面之后的区域检测、OCR等局部技术失败可降级并保留原材料。资源清单包含原文件、页图及区域图，通过资产端口验证存在。

## 区域转录调度

`prepare_region_transcription`根据已有材料决定是否调用OCR：正文、标题、图注的原生文字可用时直接形成native_only结果，缺失/异常时才调用；图片与未知区域可要求检查截图内额外文字。没有OCR端口时记录未执行原因，不能据empty认定图片没有内容。

表格由prepare_table_region管理结构与OCR，文档入口只收集其结果。父区域已有OCR时，可按行框落入子区域的比例筛选实际文字并复用，生成ocr_from关系；结构内正文不为分块重复启动整套OCR。所有取得的原生/OCR候选及选择状态保留在transcriptions。

“已核对”表示执行了转录选择规则，不等同人工确认或语义无误。冲突/低分保留原因，不能把技术识别失败变成资料不存在。

## 标题上下文

缺省只继承最近一个可靠标题，不按字号猜完整层级。调用方可通过heading_levels提供有依据的1至8级标题映射；缺父级会记录heading_level_gap。标题文字不可用或阅读顺序不明时不自动延续不可靠上下文，表格/图片内的标题不改全局章节。

标题来源单独保存在title_sources，文字块附加对应DocumentSourceRef。跨页继承的标题仍引用其真实页面；primary_region_id保持指向块主体，text_range仍对应主体选定原文，附加标题引用不会改变字符范围。

## 图注和视觉表示

`associate_page_captions`使用图注原标签、水平对齐及垂直距离提出caption_of关系。唯一最近候选记heuristic，等距多候选记ambiguous，不强选一个。默认距离0.04、水平交集0.5是几何基线，不是语义准确率。

普通图片由prepare_visual_region生成image块，附带真实区域文字和无歧义关联图注。图注的文字及页面框作为独立来源保留。表格图注保持独立caption块及关系，不直接改变表名、币种、单位或计算口径。标题和图注也可单独成为title/caption文字块。

待复核、暂缓或超限区域保留region_image；没有真实文字时为空文本及0长度，仅走图像编码，不生成占位“图片描述”。附带文字超预算只影响检索表示，原转录/区域材料不变。图片描述模型可通过明确的派生来源另行接入，不与本流程的原生/OCR材料混同。

## 输出与校验

PreparedDocument包含source/context、pages、regions、transcriptions、tables、chunks、assets、associations、title_sources、candidate_grids、continuations、issues、quality及execution_status。

准备完成后可交BuildManager.save_prepared保存；恢复及内部定向读取见[规范材料保存](./prepared-storage.md)。

`validate_prepared_document`检查文档/构建一致、ID唯一、区域与页/表/格引用闭合、主体字符范围、标题与关联来源、资源存在。它不执行向量编码、不发布索引，也不把完整性校验等同语义正确性。

PreparationIssue记录问题码、阶段、严重程度、页面/区域、可选表格与原文范围。存在技术error时execution_status为degraded；识别不确定、空检测或未编码范围各自保留，交给后续构建规则判断是否发布。原数据不因降级或切块预算被删除。

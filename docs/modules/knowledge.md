# knowledge：知识库与构建发布

本模块管理长期资料、版本和索引视图，已接入原文件/构建登记及规范草稿保存恢复。编码、索引与快照依下列流程衔接；对象见[公共契约](../contracts.md)。

## 功能与效果

| 功能 | 定义 | 预期效果 |
|---|---|---|
| 文件/逻辑文档 | 用内容哈希与配置识别构建，文件名仅显示 | 同名文件不互相覆盖，相同输入可复用 |
| 结构持久化 | 保存页、块、表格/格值、图像来源与质量 | 重启后资料仍在，工具可直接读原结构 |
| 索引构建 | 协调BGE文本与CLIP视觉编码，准备关键词语料/索引 | 表格真实内容也可文字检索，不只索引正文 |
| 一致发布 | 暂存全部必要产物，校验后切活动指针 | 更新失败时旧资料可用，各路不混版本 |
| 快照与来源读取 | 按明确文档范围锁定构建和资源权限 | 一次查询使用相同资料，不被中途上传改变 |

## 建库流程

`BuildManager.publish(build_id, expected_active_build_id=...)`已经接入PublicationStore：事务内校验材料/索引/资源与预期活动版本，成功时共同提交published、活动指针和成功尝试。失败记录独立保留，旧版本不变。首次预期为None，更新显式传入旧build，防止并发慢写覆盖。见[发布与查询快照](../publication-snapshots.md)。

`BuildManager.save_index(encoded)`恢复同构建规范材料并确认资源后调用BuildIndexStore保存完整向量/词项草稿，返回IndexReceipt。SqliteBuildIndexStore提供恢复及明确构建范围内的单路搜索，保存草稿不切活动版本或改变发布状态。详见[索引保存与搜索](../index-storage.md)。

编码入口为`DocumentEncoder(text, vision).encode(document)`，核对当前tokenizer身份和完整计数，将真实文字交文本端口、视觉块资产交图像端口；重复资产复用计算结果，并保留逐块映射。返回EncodedDocument，存储与发布留在后续步骤。详见[编码流程](../encoding-pipeline.md)。

BuildManager可通过prepared_store注入规范材料存储。save_prepared(document)校验构建登记、来源和资源后原子保存，load_prepared(build_id)恢复完整类型及资源引用；恢复不重新解析或OCR。相同构建同内容复用，不同内容拒绝覆盖，草稿存储不改变活动版本或发布状态。详见[规范材料保存](../prepared-storage.md)。

源文件接收入口为`BuildManager.begin_build(file_path, parser_profile=..., index_profile=..., target_doc_id=None)`。省略target_doc_id时生成新的逻辑文档身份；指定时先确认文档存在。管理器通过SourceAssetStore/BuildCatalog接口调用保存与登记，将资源元数据组装成SourceFile，并返回登记册最终选定的SourceFile/BuildContext。工作区引用在构建上下文中分配，实际工作目录由后续解析资源组件准备。

`begin_build → PreparedDocument接收 → 持久化草稿 → 编码/索引 → validating → published`。

1. 校验源文件及允许配置，分配doc/build/workspace。新逻辑文档与“替换指定逻辑文档”明确区分；不能按文件名猜要覆盖谁。
2. 同一逻辑文档、内容哈希及解析/索引配置已有可用构建时复用；只共享文件字节不代表共享所有配置下的索引。
3. 接收同build的PreparedDocument；写页/块/表格/格值与资产清单到staging。Markdown仅是表格检索/展示派生，不替代规范cells。
4. 选具备真实检索文字的块计算文本向量；具备图像资源的证据计算CLIP图像向量。记录space、revision、维数、归一化和映射；空内容不提交编码，不能从占位词制造事实向量。
5. 建关键词语料，包括正文、标题、图注/OCR及可用表格行组。验证BM25在相同build集合可恢复，确保词项处理配置被记录。
6. 校验必要文件、来源/块关系、向量完整性、维数及可读取性，然后一次事务切换对应doc活动build并标published。
7. 对外返回BuildResult及区域质量摘要。失败保持旧活动版本，失败attempt留诊断与幂等重试依据。

区域partial可以显式发布；必需渠道整条缺失则失败，或经配置明确形成degraded索引并记录原因，不能悄悄少一路。

## 查询快照与读取

`related_table_chunks(snapshot, anchor, access_scope=...)`恢复同构建原材料并核对锚点，按父表与连续行边界给出前/后行组和唯一table_image，缺邻组/歧义/缺行选择器明确保留；不读最新活动构建替换旧证据。见[关联读取](../evidence-expansion.md)。

`SnapshotReader`已提供open_snapshot/get_chunks/get_table/search_keywords/search_vector/resolve_asset。持久登记固定build及产物摘要，每次读取重检快照和当前权限，不追随新的活动指针。空文档集合保持空；资源路径仅为内部读取结果。具体状态与验收见[快照实现](../publication-snapshots.md)。

`open_snapshot(doc_ids, access_scope)`一次读取已发布活动构建，产生KnowledgeSnapshot。缺文档/无权限/尚无可查询构建返回不同错误。空范围不自动扩大全库；网页/用户图查询可用空本地快照。

查询读取块、表格、资产与索引都带该snapshot。索引存储负责相应语料内的搜索，retrieval负责融合/排序策略。BM25缓存键包含文档构建集合、分词和索引配置，不能只记“最后一次上传”。缓存丢失用同快照重建。构建与查询适配器共享数据，避免知识库写一套、检索读另一套。

首版向量持久于SQLite BLOB，由索引适配器按范围精确相似度搜索；元数据与网格也在SQLite，文件在var。后续替换后端时维持快照/来源契约。本模块不要求检索器理解SQLite字段。

## 状态与资源生命周期

构建状态按公共契约，进程中断的任务重试有独立attempt记录。staging资源不被普通查询枚举。发布不立即删除旧构建：首版不自动清旧版本，避免在途查询来源失效；维护清理必须在无在途查询条件下执行。持久化与备份需同时包含数据库、文件清单和资产。

训练/评测可构建独立namespace/数据根，不能把测试标签写进在线知识库。网页临时快照和用户查询图属于query artifacts，默认不进入长期文档索引。

## 接口与验收

拟定`begin_build`、`index_and_publish`、`open_snapshot`、`get_chunks/get_tables`、`resolve_sources`；索引/仓储能力通过端口传入。输入输出是SourceFile/BuildContext/PreparedDocument/BuildResult/Snapshot及规范记录。

验收：上传A再B后均可查；同名不同内容资源分离；重复输入块数不膨胀；重启恢复；查询中途更新仍读旧snapshot；模拟任一必要编码/索引失败不发布混合结果；错误向量空间被拒；未发布资产不能作为引用返回。

职责摘要：本模块设计长期文档知识库，通过构建版本、一致索引发布和固定查询快照，使多文档资料可持久检索、重建及按原来源复查。

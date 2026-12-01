# 规范材料的保存与恢复

规范草稿按build_id保存，供后续编码、索引构建和来源读取复用。原文件及图片字节由资产存储管理，SQLite保存材料与资源身份；相同文件名不会决定覆盖关系。

## 调用流程

```mermaid
flowchart TD
    A[PreparedDocument] --> B[BuildManager.save_prepared]
    B --> C[核对构建登记、来源及资源清单]
    C --> D[SQLite单次写事务]
    D --> E[prepared_documents：构建头与摘要]
    D --> F[prepared_records：页、区、转录、表、块与网格]
    E --> G[BuildManager.load_prepared]
    F --> G
    G --> H[类型恢复、数量与摘要检查]
    H --> I[规范材料交给后续编码与索引]
```

初始化时先创建SqliteBuildCatalog，再使用同一数据库路径创建SqlitePreparedStore，通过prepared_store参数注入BuildManager。接收原文件的begin_build调用方式保持不变。

## 数据布局

| 保存位置 | 内容与职责 |
|---|---|
| document_builds | 原文件身份、解析/索引配置和构建登记 |
| prepared_documents | build/doc身份、格式版本、全体规范材料摘要、组件数量及其余元数据 |
| prepared_records | page/region/transcription/table/chunk/grid逐对象JSON、顺序与摘要 |
| 资产存储 | 原文件、页图和区域图片的实际字节 |

表记录保留完整cells及原生/OCR/单位/来源，查值工具读取规范表，不从Markdown恢复。关系、标题来源、续表候选、问题与资源清单保留在草稿元数据。组件对象按独立行保存，定向读取块或表格不必先恢复全部OCR材料。

同一事务插入草稿头和全部组件。任一步失败整批回滚，其他构建保持可读；SQLite外键和复合键约束所属构建及对象身份。写入前取得明确写事务，读取整份材料时使用同一读事务。

## 复用与不可覆盖

保存前核对数据库登记的SourceFile和BuildContext，材料不能借用其他构建身份。

- 同一build、相同规范内容：检查已存材料完整性，返回reused=True。
- 同一build、不同内容：拒绝覆盖，使用新的构建/配置身份处理。
- 同一逻辑文档的新配置构建：独立保存，旧材料仍可读取。
- 不同文档同名：各自按build隔离，文件名只用于显示。

PreparedReceipt返回数量、摘要、格式版本及复用结果。保存草稿不切换活动构建，索引完整性校验和发布由后续流程执行。

## 类型与格式恢复

prepared_codec按程序声明的契约编码JSON，恢复时检查字段、可选值、Literal及数值类型。嵌套来源引用仍恢复为DocumentSourceRef，序列恢复为tuple，Decimal规范值保持原来的字符串精度。

规范编码固定键顺序与数字形式，摘要用于同内容识别和损坏检查。恢复检查组件数量、顺序、各条记录及整份材料摘要，并运行共享的纯数据来源校验。格式版本独立记录；契约变更应提供相应迁移，不通过忽略未知字段猜测旧数据。

完整图结构校验位于domain.validation，不执行I/O；文档准备和BuildManager分别通过资源端口确认文件存在。原图不嵌入JSON，也不通过pickle恢复可执行对象。

## 内部读取接口

| 接口 | 结果与约束 |
|---|---|
| save(document) | 原子保存，返回草稿凭据 |
| load(build_id) | 恢复完整PreparedDocument，缺失或损坏明确报错 |
| get_chunks(build_id, chunk_ids) | 返回指定块，保持输入顺序；空ID列表不扩大为全部块，缺任一块报错 |
| get_table(build_id, table_id) | 返回完整规范表及单元格 |

块ID分批以参数绑定读取，避免超出SQL参数上限。读取均带明确build范围；这些是内部材料接口，查询端还须使用已发布快照与访问范围，不能直接对外枚举草稿。

缺失资源由BuildManager读回时明确报错。索引构建可重新打开数据库恢复材料，避免再次解析PDF或运行OCR。

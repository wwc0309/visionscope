# 规范表格选格、查值与差额

`TableCalculator(reader).calculate(plan, snapshot, table_refs, access_scope=...)`消费明确的QueryPlan和候选TableRef，仅通过同快照TableRecord选取规范格，不从Markdown抽数字、不默认取首表/首值。

## 选择与唯一性

计划必须经validate_query_plan且status=ready。对象、指标、时期在独立行键、表头路径或表名标签中匹配；只做NFKC/空白/大小写及声明别名，不按数字或任意子串相似度选择。Weight/Power等声明别名与中文指标可对应，表头明确单位后缀参与规范化；累计等限定词不无条件删除。

每个需求保留全部命中：0个为missing；1个通过格质量校验后为ok或review；多个即使相同值也为ambiguous，同单位的可靠值相异则conflict。不同单位的多个来源不先宣称数值冲突，仍保留歧义。未给年份的季度可匹配实际年份标签，但多个命中不能擅自选年。

## 原格校验

所选数据格须有明确来源、已选文字、value状态及有限规范Decimal。工具重新核对原文字与normalized_value/单位，检查表头路径和表格列定义、行键原格、父表/格来源。数据合并格需要额外对齐，当前保留阻断原因。schema未解、格问题、冲突/未知/空白不转0；parsed也需格级检查，partial中的可靠单格可独立使用。启发式表结构、partial及集合uncertain在结果issues保留上下文。

## 运算与单位

支持显式跨表绑定、sum/average/min/max及selected/table集合范围，平均舍入与并列极值分别记录。详细配置见[跨表与集合计算](./table-collections.md)。

lookup读取唯一值，difference严格按计划operand_ids第一个减第二个，不取绝对值。同一物理格重复作为两方拒绝。比较双方的剩余表头/行口径及必要年份需一致，净重/毛重、累计/单期等不直接混算。

跨表多操作数计算要求显式RequirementBinding，并核对实际字段/表名/脚注口径；未对齐返回CROSS_TABLE_ALIGNMENT_REQUIRED并保留原格。集合运算核验指定成员及整表完整性，ratio/growth_rate继续接入分母与方向检查；百分比差额需明确百分点口径。

固定换算表覆盖g/克、kg/千克/公斤、W/瓦/kW及同“元”计价单位的元/万元/亿元倍率；不执行汇率或币种推断。未知不同单位或维度不兼容返回UNIT_MISMATCH。所有运算使用Decimal及按输入长度设置的局部精度，记录原值/单位、目标值/单位和公式；零与缺失严格分开。

## 交付

```mermaid
flowchart TD
    P[ready计划与候选表引用] --> S[同快照读取原表]
    S --> M[标签匹配与唯一性]
    M --> C[格值 / 表头 / 行键 / 来源检查]
    C --> U[单位与比较口径检查]
    U --> D[Decimal查值或差额]
    D --> E[CalculationEvidence]
    M --> F[缺项 / 歧义 / 冲突]
    C --> F
    U --> F
    E --> R[公共证据与回答流程]
    F --> R
```

TableToolResult绑定snapshot_id，包含每需求OperandResolution和每操作CalculationEvidence。ResolvedCell保留完整CellRecord及doc/build/table身份，故操作数可回到原格/页面/截图。ValueConversion保留换算链，成功含value/unit/formula；失败保留operands、missing/conflicts及具体error_code，不返回0兜底。多指标问题分别返回结果，便于后续部分作答。

真实原生表与SQLite发布快照验证查值、方向、精确小数和换算来源；缺值/零/重复/冲突/局部问题等用明确修改值夹具覆盖，不代表真实文档识别准确率。工具不调用语言模型或生成最终答案；应用编排与充分性模块后续消费这些派生证据。

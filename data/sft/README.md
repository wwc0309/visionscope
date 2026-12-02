# VisionScope SFT v1

用于Qwen3-VL-8B-Instruct语言侧LoRA的固定证据数据，直接由training.data读取。包含2632条assess/generate记录；全部为实验准入记录，不含待修复样本。

| 分区 | 数量 | 用途 |
|---|---:|---|
| train | 1899 | 参数训练 |
| dev | 370 | 检查点选择及base/adapter对照 |
| test | 363 | 最终方案评测 |

```text
cases/train.jsonl         训练
cases/dev.jsonl           开发
cases/test.jsonl          测试
assets/images/           模型实际输入图片，按内容去重
sources.jsonl            来源、版本、许可及原件哈希
assets.jsonl             图片大小、SHA-256及原始变换链
annotations/             必要证据组和语义标注
reports/summary.json      实际分布
reports/admission.json    分区和任务准入检查
reports/encoding.json     固定processor预算
reports/input_equivalence.json  精简前后输入/目标一致性
manifest.json            冻结版本及数据身份
checksums.sha256          全包校验和
ATTRIBUTION.md            各来源署名和许可
```

文字证据保存在case.evidence中；图片使用包内相对路径。assess监督结构化证据状态，generate监督带引用的中文claims。processor在运行时应用聊天模板，prompt和图像占位部分不参与监督损失。

所有来源家族及同问题变体保持同区。原始英文quote保持逐字引用，中文结论采用模型辅助翻译与检查；合成控制案例记录origin和lineage。案例之外的原始PDF、采集缓存和修复日志归档，不参与训练读取。

精简仅移除非模型输入的原件附件，保留原件URL/SHA-256与父资产变换链；逐条核对了实际文字、图片字节、图像顺序及监督目标的一致性。数据输入和图片采用各自来源许可，项目自制标注采用[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)，详见[来源署名](ATTRIBUTION.md)。

[训练操作](../../docs/release-training.md) · [数据处理](../../docs/data/README.md) · [字段与接口](../../docs/data/training-contract.md)

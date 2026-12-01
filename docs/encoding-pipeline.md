# 文本与图像编码

编码位于规范材料保存之后、检索索引构建之前。`knowledge.encoding.DocumentEncoder`接收`PreparedDocument`，返回带来源块映射的`EncodedDocument`；模型适配位于`infrastructure.models`。

```mermaid
flowchart TD
    A[PreparedDocument] --> B[核对来源与材料结构]
    B --> C[非空真实检索文字]
    B --> D[图片 / 表格截图 / 页图]
    C --> E[同一tokenizer重新计数]
    E --> F[BGE-M3：CLS与L2归一化]
    D --> G[资源去重与图像预处理]
    G --> H[Chinese-CLIP：图像投影与L2归一化]
    F --> I[EncodedDocument：空间、向量与块映射]
    H --> I
    I --> J[索引保存及一致发布]
```

## 固定配置

| 路径 | 模型 | 固定revision | 输出 |
|---|---|---|---|
| 文档与查询文字 | BAAI/bge-m3 | 5617a9f61b028005a4858fdac845db406aefb181 | 配置hidden_size，当前1024维 |
| 图像与图文查询文字 | OFA-Sys/chinese-clip-vit-base-patch16 | 36e679e65c2a2fead755ae21162091293ad37834 | 配置projection_dim，当前512维 |

BGE-M3首版使用dense表示，CLS池化后执行L2归一化，不添加早期BGE型号的查询指令。Chinese-CLIP文字分支使用原始CLS经text_projection投影，图像分支使用get_image_features；两路归一化并共享同一个space。依据见[BGE-M3模型卡](https://huggingface.co/BAAI/bge-m3)、[Chinese-CLIP模型卡](https://huggingface.co/OFA-Sys/chinese-clip-vit-base-patch16)及[官方CLS投影实现](https://github.com/huggingface/transformers/blob/v4.53.3/src/transformers/models/chinese_clip/modeling_chinese_clip.py)。固定依赖版本的get_text_features读取被禁用的pooler，适配器直接执行等价的官方CLS投影路径。

默认使用CPU、FP32和每批4条输入。依赖通过`pip install -e ".[encoding]"`安装；CPU专用环境也可先从[PyTorch官方安装源](https://pytorch.org/get-started/locally/)安装相应CPU轮子。版本固定于pyproject.toml；缓存放在被Git忽略的var下。

## 分块与文字编码

`BgeTextEncoder.count_tokens(text)`仅加载配置和tokenizer，不加载模型权重；返回包含特殊token、不截断的真实长度。分块时将此函数及`tokenizer_profile`传入DocumentPreparer。正文默认完整预算480，编码器默认上限512；完整预算包括标题及其他实际附加文字。

`encode_texts(texts)`先对全部输入进行不截断计数，任一输入超限则报错。随后按batch_size补齐批内长度，保留attention_mask，调用模型前向，取CLS向量并归一化，返回与输入同序的EncodingBatch。空集合返回空批次，空白条目及把单字符串当一批输入均拒绝。

BGE-M3的模型容量与项目切块预算是两个不同参数。模型配置支持长输入，不代表每块必须使用长输入；预算改变会进入space身份，使用前应检查召回、延迟和上下文成本。

旧计数夹具、不同tokenizer或错误token_count的块不能直接送当前编码器。应按新配置重新准备一个构建，保留旧构建，不能只改计数标签后复用旧边界。

## 图像编码

`ChineseClipEncoder.encode_images(asset_ids)`通过资源端口读取图像，应用EXIF方向、转换RGB，再使用固定PIL预处理器执行模型配置中的resize/crop/normalize。每批退出时关闭原图、方向处理图及RGB图对象；缺资源、坏图和模型异常向上传播。

视觉索引接收image、region_image、table_image和page_image块。表格行组的asset_ids用于溯源，图像编码由对应table_image块负责。重复图像资源只计算一次，向量仍映射回每个关联块；不对不同来源的文字按字符串去重。

查询时，一句话可分别走BGE与CLIP文字分支：BGE文字向量检索BGE文字库；CLIP文字向量检索CLIP图像库。用户查询图可用CLIP图片分支进入相同图文空间。不同空间的向量及原始分数不混算。

## 交付契约与边界

- EncodingSpace记录模型、固定revision、实际维数、归一化及预处理配置。space_id由这些配置生成，含tokenizer、特殊token、池化、图像处理、库版本和计算精度。
- EncodingBatch是一次调用的同序结果；文字保留实际token_counts，图像不伪造文字token数。
- ChunkEmbedding保留chunk_id、space_id、modality和向量；图像额外保留asset_id。
- EncodedDocument汇总同build的空间和表示，交给后续索引保存；编码函数本身不改变构建发布状态。

协调层重新检查数量、维数、有限数、L2范数、空间身份及实际token计数。任一必需渠道失败都不返回半份成功交付。无真实文字的图像块只编码图像，不用占位语制造文本向量。

模型运行分开记录tokenizer验证、调用契约/张量验证和完整预训练权重验证。小型随机初始化模型适合作为接口夹具，不用于报告检索效果；语义效果与性能测量使用明确标记的实际权重运行记录。

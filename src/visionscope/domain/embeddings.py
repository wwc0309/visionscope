"""编码器与索引构建之间的向量交付契约。

向量保留模型、预处理和归一化身份；图文对齐空间共享身份，
不同模型或预处理产生的向量不能因维数相同而直接比较。
"""

from dataclasses import dataclass
from typing import Tuple


@dataclass(frozen=True)
class EncodingSpace:
    """一个固定模型及预处理配置的可比较空间。

    Attributes:
        space_id: 模型版本与全部编码配置的摘要身份。
        model_id: 官方模型仓库名称。
        model_revision: 固定的模型提交版本。
        dimension: 从实际模型配置读取并在输出时校验的维数。
        normalized: 是否执行L2归一化。
        preprocess_profile: tokenizer、池化、图像处理和计算精度配置。
    """

    space_id: str
    model_id: str
    model_revision: str
    dimension: int
    normalized: bool
    preprocess_profile: str


@dataclass(frozen=True)
class EncodingBatch:
    """与输入顺序一致的一批向量，图像批次的token_counts为空。"""

    space: EncodingSpace
    modality: str
    vectors: Tuple[Tuple[float, ...], ...]
    token_counts: Tuple[int, ...] = ()


@dataclass(frozen=True)
class ChunkEmbedding:
    """块的一种向量表示；图像表示额外指向实际编码的资源。"""

    chunk_id: str
    space_id: str
    modality: str
    vector: Tuple[float, ...]
    asset_id: str | None = None


@dataclass(frozen=True)
class EncodedDocument:
    """同构建的内存编码产物，交后续索引保存及发布。"""

    build_id: str
    spaces: Tuple[EncodingSpace, ...]
    embeddings: Tuple[ChunkEmbedding, ...]

"""将规范材料映射到文本与图像编码，不执行索引写入或发布。

检查分块使用的真实tokenizer与计数；文字走dense编码，视觉块的
实际资产走图像编码。同一图像只计算一次，仍保留全部块关联。
"""

import math

from visionscope.domain.embeddings import ChunkEmbedding, EncodedDocument, EncodingBatch
from visionscope.domain.ports import TextEncoder, VisionEncoder
from visionscope.domain.prepared import PreparedDocument
from visionscope.domain.validation import validate_prepared_structure


_VISUAL_KINDS = {"image", "region_image", "page_image", "table_image"}


def _validate_batch(batch: EncodingBatch, count: int, modality: str) -> None:
    """检查端口返回的数量、空间和数值，拒绝非法适配器结果。"""
    space = batch.space
    if (batch.modality != modality or len(batch.vectors) != count or not space.space_id
            or not space.model_id or not space.model_revision or type(space.dimension) is not int
            or space.dimension < 1 or space.normalized is not True
            or (modality == "text" and len(batch.token_counts) != count)
            or (modality == "text" and any(type(n) is not int or n < 1 for n in batch.token_counts))
            or (modality == "image" and batch.token_counts)):
        raise ValueError("Invalid encoding batch metadata")
    for row in batch.vectors:
        if (len(row) != space.dimension or any(type(v) not in (int, float) or not math.isfinite(v) for v in row)
                or not math.isclose(sum(v*v for v in row), 1., abs_tol=1e-4)):
            raise ValueError("Invalid encoding batch vector")


class DocumentEncoder:
    """协调一个构建的完整编码，必要渠道失败时不交付半份结果。"""

    def __init__(self, text: TextEncoder, vision: VisionEncoder) -> None:
        """注入文本与图文端口，不创建或下载模型。"""
        self._text, self._vision = text, vision

    def encode(self, document: PreparedDocument) -> EncodedDocument:
        """编码真实文字及视觉资源，返回带块映射的同构建向量。

        Args:
            document: 已准备或恢复的完整材料，文字计数来自当前文本编码器。

        Returns:
            分空间的文字/图像向量及块映射；重复资产复用计算结果。
            空文字不制造文本向量，表格行组截图由独立视觉块负责。

        Raises:
            ValueError: 结构、tokenizer、计数、预算或编码输出不匹配。
            OSError: 模型或图像资源不可用；模型调用错误直接向上传播。
        """
        validate_prepared_structure(document)
        text_chunks = tuple(c for c in document.chunks if c.retrieval_text.strip())
        for chunk in text_chunks:
            if chunk.tokenizer_profile != self._text.tokenizer_profile:
                raise ValueError("Chunk tokenizer differs from the encoder; prepare a new build")
            count = self._text.count_tokens(chunk.retrieval_text)
            if type(count) is not int or count != chunk.token_count or count > self._text.max_tokens:
                raise ValueError("Chunk token count or complete input budget does not match")
        visual_chunks = tuple(c for c in document.chunks if c.kind in _VISUAL_KINDS)
        if any(not c.asset_ids for c in visual_chunks):
            raise ValueError("Visual chunks must retain an actual image asset")
        assets = tuple(dict.fromkeys(a for c in visual_chunks for a in c.asset_ids))
        records, spaces = [], []
        if text_chunks:
            batch = self._text.encode_texts(tuple(c.retrieval_text for c in text_chunks))
            _validate_batch(batch, len(text_chunks), "text")
            if batch.space != self._text.space:
                raise ValueError("Text vectors must belong to the declared model space")
            if batch.token_counts != tuple(c.token_count for c in text_chunks):
                raise ValueError("Actual encoding token counts differ from prepared chunks")
            spaces.append(batch.space)
            records.extend(ChunkEmbedding(c.chunk_id, batch.space.space_id, "text", v)
                           for c, v in zip(text_chunks, batch.vectors))
        if assets:
            batch = self._vision.encode_images(assets)
            _validate_batch(batch, len(assets), "image")
            if batch.space != self._vision.space:
                raise ValueError("Image vectors must belong to the declared aligned space")
            if any(s.space_id == batch.space.space_id and s != batch.space for s in spaces):
                raise ValueError("Conflicting encoder space identities")
            if batch.space not in spaces:
                spaces.append(batch.space)
            vectors = dict(zip(assets, batch.vectors))
            records.extend(ChunkEmbedding(c.chunk_id, batch.space.space_id, "image", vectors[a], a)
                           for c in visual_chunks for a in dict.fromkeys(c.asset_ids))
        return EncodedDocument(document.source.build_id, tuple(spaces), tuple(records))

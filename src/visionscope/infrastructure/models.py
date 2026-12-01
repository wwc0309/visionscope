"""适配BGE-M3文字编码与Chinese-CLIP图文编码。

按需加载、按实例复用，CPU默认FP32；分块与编码共享实际tokenizer，
输入超限明确报错。本模块返回向量，不写索引或发布构建。
"""

import hashlib
import json
import math
import re
from contextlib import ExitStack
from importlib.metadata import version
from pathlib import Path
from threading import RLock
from typing import Sequence, Tuple

from visionscope.domain.embeddings import EncodingBatch, EncodingSpace
from visionscope.domain.ports import SourceAssetStore


BGE_MODEL = "BAAI/bge-m3"
BGE_REVISION = "5617a9f61b028005a4858fdac845db406aefb181"
CLIP_MODEL = "OFA-Sys/chinese-clip-vit-base-patch16"
CLIP_REVISION = "36e679e65c2a2fead755ae21162091293ad37834"


def _fingerprint(value: object) -> str:
    """为模型配置生成稳定摘要，不包含路径或访问凭据。"""
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _strings(values: Sequence[str], label: str) -> Tuple[str, ...]:
    """接受有序非空字符串集合，拒绝把单字符串误作一批输入。"""
    if isinstance(values, (str, bytes)):
        raise ValueError(f"{label} must be a sequence, not a single string")
    result = tuple(values)
    if any(not isinstance(v, str) or not v.strip() for v in result):
        raise ValueError(f"{label} must contain nonempty strings")
    return result


class _EncoderBase:
    """共用固定版本、长度检查、输出检查与实例锁。"""

    def __init__(self, model_id: str, revision: str, *, cache_dir: Path,
                 device: str, batch_size: int, max_tokens: int, local_files_only: bool) -> None:
        """保存加载配置；不在构造时下载或加载模型。"""
        if not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise ValueError("An immutable 40-character model revision is required")
        if (type(batch_size) is not int or batch_size < 1 or type(max_tokens) is not int
                or max_tokens < 2 or device not in {"cpu", "cuda"}):
            raise ValueError("Invalid encoding batch, token budget or device")
        self._model_id, self._revision = model_id, revision
        self._cache = Path(cache_dir).absolute()
        self._device, self._batch_size, self._max_tokens = device, batch_size, max_tokens
        self._local = local_files_only
        self._tokenizer = self._config = self._model = self._space = None
        self._tokenizer_profile = ""
        self._lock = RLock()

    def _loading(self) -> dict:
        """返回配置、tokenizer及权重共同使用的固定参数。"""
        return dict(revision=self._revision, cache_dir=str(self._cache),
                    local_files_only=self._local, trust_remote_code=False)

    def _location(self) -> str:
        """仅本地模式直接解析固定缓存目录，避免SDK探测远端元数据。"""
        if not self._local:
            return self._model_id
        from huggingface_hub import snapshot_download
        return snapshot_download(self._model_id, revision=self._revision,
                                 cache_dir=str(self._cache), local_files_only=True)

    @property
    def max_tokens(self) -> int:
        """返回完整文字长度上限，包含特殊token。"""
        return self._max_tokens

    @property
    def tokenizer_profile(self) -> str:
        """仅加载轻量配置后返回实际tokenizer及计数规则身份。"""
        with self._lock:
            self._load_metadata()
            return self._tokenizer_profile

    @property
    def space(self) -> EncodingSpace:
        """返回含固定权重、预处理与输出维数的空间身份。"""
        with self._lock:
            self._load_metadata()
            return self._space

    def _identify(self, *, dimension: int, processing: dict) -> None:
        """用实际tokenizer和处理配置生成空间及计数身份。"""
        tokenizer = self._tokenizer
        if not tokenizer.is_fast:
            raise ValueError("A fast tokenizer with serializable configuration is required")
        self._tokenizer_profile = "tokenizer:" + _fingerprint({
            "model": self._model_id, "revision": self._revision,
            "tokenizer": tokenizer.backend_tokenizer.to_str(),
            "special_tokens": tokenizer.special_tokens_map,
            "transformers": version("transformers"), "tokenizers": version("tokenizers"),
            "add_special_tokens": True, "truncation": False,
        })
        config = {"model": self._model_id, "revision": self._revision,
                  "tokenizer": self._tokenizer_profile, "max_tokens": self._max_tokens,
                  "dtype": "float32", "normalized": True, "dimension": dimension,
                  "torch": version("torch"), **processing}
        profile = json.dumps(config, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        self._space = EncodingSpace("space:" + _fingerprint(config), self._model_id,
                                    self._revision, dimension, True, profile)

    def _lengths(self, texts: Tuple[str, ...]) -> Tuple[int, ...]:
        """不补齐、不截断地计数，任一输入超限则整批报错。"""
        self._load_metadata()
        encoded = self._tokenizer(list(texts), add_special_tokens=True, padding=False, truncation=False)
        counts = tuple(len(ids) for ids in encoded["input_ids"])
        if any(size > self._max_tokens for size in counts):
            raise ValueError("Text exceeds the encoder token budget; rechunk before encoding")
        return counts

    def count_tokens(self, text: str) -> int:
        """返回文字完整长度，超限也返回原长度以供分块。

        Args:
            text: 原始字符串，不添加检索指令或隐藏前缀。

        Returns:
            包含特殊token的数量；本函数不加载模型权重。
        """
        if not isinstance(text, str):
            raise ValueError("Token counting requires a string")
        with self._lock:
            self._load_metadata()
            return len(self._tokenizer(text, add_special_tokens=True, truncation=False)["input_ids"])

    def _result(self, values, modality: str, counts: Tuple[int, ...] = ()) -> EncodingBatch:
        """检查批量维数、有限数及单位长度，返回无SDK张量的对象。"""
        rows = tuple(tuple(float(v) for v in row) for row in values)
        if counts and len(counts) != len(rows):
            raise ValueError("Encoder output count does not match the input")
        for row in rows:
            if (len(row) != self._space.dimension or not all(math.isfinite(v) for v in row)
                    or not math.isclose(sum(v * v for v in row), 1.0, abs_tol=1e-4)):
                raise ValueError("Encoder returned an invalid normalized vector")
        return EncodingBatch(self._space, modality, rows, counts)

    def _load_metadata(self) -> None:
        """由具体模型加载轻量配置、tokenizer及预处理器。"""
        raise NotImplementedError


class BgeTextEncoder(_EncoderBase):
    """使用BGE-M3 dense表示，文档与问题采用相同CLS池化路径。"""

    def __init__(self, *, cache_dir: Path, device: str = "cpu", batch_size: int = 4,
                 max_tokens: int = 512, revision: str = BGE_REVISION,
                 local_files_only: bool = False) -> None:
        """配置小批量编码，不在构造时加载权重。

        Args:
            cache_dir: 权重及tokenizer缓存目录。
            device: cpu或cuda，由部署显式选择。
            batch_size: 每次前向计算最多文字数。
            max_tokens: 项目完整预算，加载后核对模型上限。
            revision: BGE-M3官方仓库固定提交。
            local_files_only: 为真时只使用已缓存文件。
        """
        super().__init__(BGE_MODEL, revision, cache_dir=cache_dir, device=device,
                         batch_size=batch_size, max_tokens=max_tokens, local_files_only=local_files_only)

    def _load_metadata(self) -> None:
        """读取固定版本配置和快速tokenizer，使用原始CLS表示。"""
        if self._space is not None:
            return
        from transformers import AutoConfig, AutoTokenizer
        self._config = AutoConfig.from_pretrained(self._location(), **self._loading())
        self._tokenizer = AutoTokenizer.from_pretrained(self._location(), use_fast=True, **self._loading())
        # XLM-R位置编码为padding索引及首位置保留两个槽位。
        limit = self._config.max_position_embeddings - self._config.pad_token_id - 1
        if self._max_tokens > min(limit, self._tokenizer.model_max_length):
            raise ValueError("Configured token budget exceeds BGE-M3 capacity")
        self._identify(dimension=self._config.hidden_size, processing={"pooling": "cls", "query_prefix": ""})

    def encode_texts(self, texts: Sequence[str]) -> EncodingBatch:
        """将完整文字编码为L2归一化dense向量。

        Args:
            texts: 文档块或查询文字的有序集合，不接受单字符串。

        Returns:
            与输入同序的向量及实际token数；空集合返回空批次。

        Raises:
            ValueError: 文字为空、超限或模型输出不合法。
            OSError: 模型文件不可用；推理异常保留原错误。
        """
        texts = _strings(texts, "Texts")
        with self._lock:
            self._load_metadata()
            if not texts:
                return EncodingBatch(self._space, "text", ())
            counts = self._lengths(texts)
            import torch
            from transformers import AutoModel
            if self._model is None:
                self._model = AutoModel.from_pretrained(self._location(), config=self._config,
                    torch_dtype=torch.float32, use_safetensors=False, **self._loading()).to(self._device).eval()
            rows = []
            with torch.inference_mode():
                for start in range(0, len(texts), self._batch_size):
                    inputs = self._tokenizer(list(texts[start:start + self._batch_size]), padding=True,
                        truncation=False, add_special_tokens=True, return_tensors="pt").to(self._device)
                    output = self._model(**inputs).last_hidden_state[:, 0]
                    rows.extend(torch.nn.functional.normalize(output.float(), p=2, dim=1).cpu().tolist())
            return self._result(rows, "text", counts)


class ChineseClipEncoder(_EncoderBase):
    """在同一Chinese-CLIP空间编码查询文字及获准读取的图像。"""

    def __init__(self, assets: SourceAssetStore, *, cache_dir: Path, device: str = "cpu",
                 batch_size: int = 4, max_tokens: int = 512, revision: str = CLIP_REVISION,
                 local_files_only: bool = False) -> None:
        """配置图文模型及资源端口，不分别加载两份分支权重。

        Args:
            assets: 提供获准图像路径的资源存储。
            cache_dir: 官方模型及处理器缓存目录。
            device: cpu或cuda，默认CPU的FP32计算。
            batch_size: 每批最多文字或图片数。
            max_tokens: 完整文字预算，核对实际模型上限。
            revision: Chinese-CLIP base官方固定提交。
            local_files_only: 仅使用本地缓存文件。
        """
        super().__init__(CLIP_MODEL, revision, cache_dir=cache_dir, device=device,
                         batch_size=batch_size, max_tokens=max_tokens, local_files_only=local_files_only)
        self._assets = assets
        self._processor = None

    def _load_metadata(self) -> None:
        """读取共同配置，固定PIL图像预处理及快速文字tokenizer。"""
        if self._space is not None:
            return
        from transformers import ChineseCLIPConfig, ChineseCLIPProcessor, AutoTokenizer
        self._config = ChineseCLIPConfig.from_pretrained(self._location(), **self._loading())
        self._processor = ChineseCLIPProcessor.from_pretrained(self._location(), use_fast=False, **self._loading())
        self._tokenizer = AutoTokenizer.from_pretrained(self._location(), use_fast=True, **self._loading())
        if self._max_tokens > min(self._config.text_config.max_position_embeddings, self._tokenizer.model_max_length):
            raise ValueError("Configured token budget exceeds Chinese-CLIP capacity")
        self._identify(dimension=self._config.projection_dim, processing={
            "pooling": "text_cls_projection+image_pooled_projection", "image": self._processor.image_processor.to_dict(),
            "image_mode": "RGB", "exif_transpose": True, "pillow": version("Pillow"),
        })

    def _load_model(self) -> None:
        """按需加载同一模型的文字与图像分支。"""
        if self._model is None:
            import torch
            from transformers import ChineseCLIPModel
            self._model = ChineseCLIPModel.from_pretrained(self._location(), config=self._config,
                torch_dtype=torch.float32, use_safetensors=False, **self._loading()).to(self._device).eval()

    def encode_texts(self, texts: Sequence[str]) -> EncodingBatch:
        """编码图文检索文字，超限报错且不静默截断。

        Args:
            texts: 非空文字组成的有序集合。

        Returns:
            CLIP投影并归一化的文字向量及完整token数。
        """
        texts = _strings(texts, "Texts")
        with self._lock:
            self._load_metadata()
            if not texts:
                return EncodingBatch(self._space, "text", ())
            counts = self._lengths(texts)
            import torch
            self._load_model()
            rows = []
            with torch.inference_mode():
                for start in range(0, len(texts), self._batch_size):
                    inputs = self._tokenizer(list(texts[start:start + self._batch_size]), padding=True,
                        truncation=False, add_special_tokens=True, return_tensors="pt").to(self._device)
                    # 固定版SDK的get_text_features误取禁用的pooler；使用官方CLS投影路径。
                    hidden = self._model.text_model(**inputs, return_dict=True).last_hidden_state[:, 0]
                    output = self._model.text_projection(hidden)
                    rows.extend(torch.nn.functional.normalize(output.float(), p=2, dim=1).cpu().tolist())
            return self._result(rows, "text", counts)

    def encode_images(self, asset_ids: Sequence[str]) -> EncodingBatch:
        """读取实际图像并按批编码，退出时关闭图像对象。

        Args:
            asset_ids: 获准读取的页图或区域图资源身份。

        Returns:
            与CLIP文字同空间的归一化向量，顺序与输入一致。

        Raises:
            ValueError: 输入身份或模型输出不合法。
            OSError: 资源缺失或图像无法解码。
        """
        asset_ids = _strings(asset_ids, "Image assets")
        with self._lock:
            self._load_metadata()
            if not asset_ids:
                return EncodingBatch(self._space, "image", ())
            import torch
            from PIL import Image, ImageOps
            self._load_model()
            rows = []
            with torch.inference_mode():
                for start in range(0, len(asset_ids), self._batch_size):
                    with ExitStack() as stack:
                        images = []
                        for identity in asset_ids[start:start + self._batch_size]:
                            original = stack.enter_context(Image.open(self._assets.get_path(identity)))
                            oriented = stack.enter_context(ImageOps.exif_transpose(original))
                            images.append(stack.enter_context(oriented.convert("RGB")))
                        inputs = self._processor.image_processor(images=images, return_tensors="pt").to(self._device)
                        output = self._model.get_image_features(**inputs)
                        rows.extend(torch.nn.functional.normalize(output.float(), p=2, dim=1).cpu().tolist())
            if len(rows) != len(asset_ids):
                raise ValueError("Image output count does not match the input")
            return self._result(rows, "image")

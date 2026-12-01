"""以固定BGE reranker对完整问题/段落对执行交叉编码评分。

按实例按需加载、CPU默认FP32；完整句对超预算保留未评分状态，
不截断原材料，不将logit解释为答案正确概率。
"""

import json
import hashlib
import math
import re
from pathlib import Path
from threading import RLock
from importlib.metadata import version
from typing import Sequence

from visionscope.domain.retrieval import RerankBatch


RERANK_MODEL = "BAAI/bge-reranker-v2-m3"
RERANK_REVISION = "953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e"


class BgeTextReranker:
    """对完整句对输出相关性logit及真实token长度。"""

    def __init__(self, *, cache_dir: Path, max_tokens: int = 1024, batch_size: int = 2,
                 device: str = "cpu", revision: str = RERANK_REVISION, local_files_only: bool = False) -> None:
        """配置固定版本与计算预算，不在构造时下载权重。

        Args:
            cache_dir: 项目模型缓存目录。
            max_tokens: 包含问题、段落及特殊token的完整句对上限。
            batch_size: 每批最多评分对数。
            device: cpu或cuda；默认CPU/FP32。
            revision: 官方仓库的固定提交。
            local_files_only: 只使用已缓存文件。
        """
        if (not re.fullmatch(r"[0-9a-f]{40}", revision) or type(max_tokens) is not int or max_tokens < 2
                or type(batch_size) is not int or batch_size < 1 or device not in {"cpu", "cuda"}):
            raise ValueError("Invalid reranker revision or budget")
        self._cache, self._max, self._batch = Path(cache_dir).absolute(), max_tokens, batch_size
        self._revision, self._device, self._local = revision, device, local_files_only
        self._tokenizer = self._config = self._model = None
        self._profile = ""
        self._lock = RLock()

    def _location(self):
        """本地模式解析固定snapshot，避免SDK远端元数据探测。"""
        if not self._local:
            return RERANK_MODEL
        from huggingface_hub import snapshot_download
        return snapshot_download(RERANK_MODEL, revision=self._revision, cache_dir=self._cache, local_files_only=True)

    def _kwargs(self):
        """配置与权重共用固定版本及受控代码加载规则。"""
        return dict(revision=self._revision, cache_dir=str(self._cache), local_files_only=self._local, trust_remote_code=False)

    def _metadata(self):
        """加载真实tokenizer并核对模型容量，身份包含计数/计算配置。"""
        if self._profile:
            return
        from transformers import AutoTokenizer, AutoConfig
        self._config = AutoConfig.from_pretrained(self._location(), **self._kwargs())
        self._tokenizer = AutoTokenizer.from_pretrained(self._location(), use_fast=True, **self._kwargs())
        capacity = self._config.max_position_embeddings - self._config.pad_token_id - 1
        if self._max > min(capacity, self._tokenizer.model_max_length) or self._config.num_labels != 1:
            raise ValueError("Reranker capacity or output configuration mismatch")
        self._profile = json.dumps(dict(model=RERANK_MODEL, revision=self._revision, max_tokens=self._max,
            dtype="float32", transformers=version("transformers"), torch=version("torch"),
            tokenizers=version("tokenizers"), tokenizer_sha256=hashlib.sha256(self._tokenizer.backend_tokenizer.to_str().encode("utf-8")).hexdigest(),
            truncation=False, output="raw_logit"), sort_keys=True, separators=(",", ":"))

    def score(self, question: str, passages: Sequence[str]) -> RerankBatch:
        """同序评分完整句对；超限不评分且保留长度与原因。

        Args:
            question: 完整非空问题。
            passages: 包含标题/表头等检索表示的非空段落集合。

        Returns:
            每项logit或None、真实句对长度、scored/pair_too_long及模型身份。

        Raises:
            ValueError: 输入或模型输出非法。
            OSError: 配置/权重不可用，其他推理异常直接向上传播。
        """
        if not isinstance(question, str) or not question.strip() or isinstance(passages, (str, bytes)):
            raise ValueError("Expected a question and a passage sequence")
        passages = tuple(passages)
        if any(not isinstance(p, str) or not p.strip() for p in passages):
            raise ValueError("Reranking requires actual nonempty text")
        if not passages:
            return RerankBatch("not_loaded", (), (), ())
        with self._lock:
            self._metadata()
            counts = tuple(len(self._tokenizer(question, p, add_special_tokens=True, truncation=False)["input_ids"]) for p in passages)
            selected = [i for i, count in enumerate(counts) if count <= self._max]
            scores = [None] * len(passages)
            statuses = ["pair_too_long"] * len(passages)
            if selected:
                import torch
                from transformers import AutoModelForSequenceClassification
                if self._model is None:
                    self._model = AutoModelForSequenceClassification.from_pretrained(self._location(),
                        config=self._config, torch_dtype=torch.float32, use_safetensors=True, **self._kwargs()).to(self._device).eval()
                with torch.inference_mode():
                    for start in range(0, len(selected), self._batch):
                        indices = selected[start:start + self._batch]
                        inputs = self._tokenizer([question] * len(indices), [passages[i] for i in indices],
                            padding=True, truncation=False, return_tensors="pt").to(self._device)
                        logits = self._model(**inputs, return_dict=True).logits
                        if tuple(logits.shape) != (len(indices), 1):
                            raise ValueError("Reranker must return one logit per pair")
                        for i, value in zip(indices, logits[:, 0].float().cpu().tolist()):
                            if not math.isfinite(value):
                                raise ValueError("Reranker returned a non-finite score")
                            scores[i], statuses[i] = value, "scored"
            return RerankBatch(self._profile, tuple(scores), counts, tuple(statuses))

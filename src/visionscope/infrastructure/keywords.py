"""提供文档与查询共用的中文/英文词项分析。

中文使用固定词典的jieba搜索模式且关闭HMM；英文与数字保留大小写
折叠后的字母数字项。词典及规则参与版本身份，不修改jieba全局词典。
"""

import hashlib
import json
import re
import unicodedata
from importlib.metadata import version
from pathlib import Path
from threading import RLock
from typing import Tuple


_PARTS = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+|[a-z0-9]+(?:[._+/#-][a-z0-9]+)*")


class JiebaKeywordAnalyzer:
    """使用实例独立的固定词典，返回词项及可重建配置身份。"""

    def __init__(self, *, cache_dir: Path) -> None:
        """加载包内词典，缓存仅写入配置目录。

        Args:
            cache_dir: jieba词典编译缓存目录，不保存业务文档。

        Raises:
            OSError: 词典或缓存目录不可读写。
        """
        import jieba
        dictionary = Path(jieba.__file__).with_name("dict.txt")
        cache_dir = Path(cache_dir).absolute()
        cache_dir.mkdir(parents=True, exist_ok=True)
        self._tokenizer = jieba.Tokenizer(str(dictionary))
        self._tokenizer.tmp_dir = str(cache_dir)
        self._lock = RLock()
        self._profile = json.dumps({"analyzer": "jieba-search-v1", "version": version("jieba"),
            "dictionary_sha256": hashlib.sha256(dictionary.read_bytes()).hexdigest(),
            "unicode": unicodedata.unidata_version, "normalization": "NFKC+casefold",
            "pattern": _PARTS.pattern, "hmm": False, "stopwords": []}, sort_keys=True, separators=(",", ":"))

    @property
    def profile(self) -> str:
        """返回词典与预处理规则，供索引保存及查询兼容性核对。"""
        return self._profile

    def tokenize(self, text: str) -> Tuple[str, ...]:
        """将原始文字映射为可匹配词项，不覆盖原文。

        Args:
            text: 文档检索文字或查询字符串。

        Returns:
            有序词项，标点不生成词项；数字/型号保留，不删除停用词。
            搜索模式保留长词及其子词，词频规则在建库/查询保持一致。
        """
        if not isinstance(text, str):
            raise ValueError("Keyword analysis requires a string")
        normalized = unicodedata.normalize("NFKC", text).casefold()
        result = []
        with self._lock:
            for match in _PARTS.finditer(normalized):
                piece = match.group()
                if "\u3400" <= piece[0] <= "\ufaff":
                    result.extend(t for t in self._tokenizer.cut_for_search(piece, HMM=False) if t.strip())
                else:
                    result.append(piece)
        return tuple(result)

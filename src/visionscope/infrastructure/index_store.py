"""在SQLite中持久化向量及关键词索引草稿，并执行范围内精确搜索。

向量保存为小端float32 BLOB，BM25保存词频/长度而非运行时对象。
整份索引原子写入且不可覆盖；搜索不负责活动版本选择、授权或融合。
"""

import hashlib
import heapq
import json
import math
import sqlite3
import struct
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Tuple

from visionscope.domain.embeddings import ChunkEmbedding, EncodedDocument, EncodingSpace
from visionscope.domain.indexes import IndexHit, IndexReceipt
from visionscope.domain.prepared import PreparedDocument
from visionscope.domain.evidence import EvidenceChunk
from visionscope.domain.validation import validate_prepared_structure
from visionscope.infrastructure.keywords import JiebaKeywordAnalyzer
from visionscope.infrastructure.prepared_codec import canonical_json, decode_record, encode_prepared, encode_record


_VERSION = 1
_VISUAL = {"image", "region_image", "page_image", "table_image"}
_SCHEMA = """
CREATE TABLE IF NOT EXISTS index_builds (
    build_id TEXT PRIMARY KEY REFERENCES prepared_documents(build_id),
    format_version INTEGER NOT NULL,
    prepared_hash TEXT NOT NULL,
    analyzer_profile TEXT NOT NULL,
    spaces_json TEXT NOT NULL,
    vector_count INTEGER NOT NULL,
    keyword_count INTEGER NOT NULL,
    content_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS index_vectors (
    build_id TEXT NOT NULL REFERENCES index_builds(build_id) ON DELETE CASCADE,
    chunk_id TEXT NOT NULL,
    modality TEXT NOT NULL CHECK (modality IN ('text','image')),
    asset_id TEXT NOT NULL,
    space_id TEXT NOT NULL,
    vector BLOB NOT NULL,
    content_hash TEXT NOT NULL,
    PRIMARY KEY(build_id,chunk_id,modality,asset_id)
);
CREATE INDEX IF NOT EXISTS index_vectors_space ON index_vectors(build_id,space_id,modality);
CREATE TABLE IF NOT EXISTS keyword_chunks (
    build_id TEXT NOT NULL REFERENCES index_builds(build_id) ON DELETE CASCADE,
    chunk_id TEXT NOT NULL,
    length INTEGER NOT NULL CHECK(length >= 0),
    PRIMARY KEY(build_id,chunk_id)
);
CREATE TABLE IF NOT EXISTS keyword_terms (
    build_id TEXT NOT NULL,
    chunk_id TEXT NOT NULL,
    term TEXT NOT NULL,
    frequency INTEGER NOT NULL CHECK(frequency > 0),
    PRIMARY KEY(build_id,chunk_id,term),
    FOREIGN KEY(build_id,chunk_id) REFERENCES keyword_chunks(build_id,chunk_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS keyword_terms_lookup ON keyword_terms(build_id,term);
"""


def _hash(value: bytes | str) -> str:
    """计算字节/规范JSON摘要，用于复用与意外损坏检查。"""
    return hashlib.sha256(value.encode("utf-8") if isinstance(value, str) else value).hexdigest()


def _unit_vector(vector: tuple, dimension: int) -> None:
    """验证有限的单位长度向量，不自动修正错误编码输出。"""
    if (not isinstance(vector, tuple) or len(vector) != dimension
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in vector)
            or not math.isclose(sum(v*v for v in vector), 1., abs_tol=1e-4)):
        raise ValueError("Expected a finite normalized vector in the declared dimension")


def _spaces(spaces: tuple) -> dict:
    """验证唯一的空间身份与基本配置，返回身份映射。"""
    result = {}
    for space in spaces:
        if (not isinstance(space, EncodingSpace) or not space.space_id or space.space_id in result
                or not space.model_id or not space.model_revision or not space.preprocess_profile
                or type(space.dimension) is not int or space.dimension < 1 or space.normalized is not True):
            raise ValueError("Invalid or duplicate encoding space")
        result[space.space_id] = space
    return result


def _manifest(prepared_hash: str, analyzer: str, spaces_json: str, vectors: list, keywords: dict) -> str:
    """对排序后的完整索引清单生成摘要，向量按最终float32字节标识。"""
    return _hash(canonical_json({"version": _VERSION, "prepared": prepared_hash, "analyzer": analyzer,
        "spaces": json.loads(spaces_json), "vectors": sorted(vectors),
        "keywords": [(identity, length, sorted(freq.items())) for identity, (length, freq) in sorted(keywords.items())]}))


class SqliteBuildIndexStore:
    """首版本地索引：同数据库保存草稿，明确构建范围内精确检索。"""

    def __init__(self, database_path: Path, analyzer: JiebaKeywordAnalyzer) -> None:
        """初始化索引表，要求规范材料表已经建立。

        Args:
            database_path: 与构建登记、规范材料共用的SQLite文件。
            analyzer: 文档与查询共用的固定词项分析器。

        Raises:
            ValueError: 规范材料存储尚未初始化。
            sqlite3.Error: 数据库初始化失败。
        """
        self._path, self._analyzer = Path(database_path).absolute(), analyzer
        with closing(self._connect()) as connection:
            if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='prepared_documents'").fetchone() is None:
                raise ValueError("Initialize prepared storage before index storage")
            connection.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        """创建启用外键的连接，调用者负责事务和关闭。"""
        connection = sqlite3.connect(self._path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    @staticmethod
    def _scope(build_ids: Tuple[str, ...], top_k: int) -> None:
        """拒绝重复/无效构建及非法数量，空范围由搜索返回空集合。"""
        if (not isinstance(build_ids, tuple) or any(not isinstance(b, str) or not b for b in build_ids)
                or len(set(build_ids)) != len(build_ids)
                or type(top_k) is not int or top_k < 1):
            raise ValueError("Search requires unique build identities and a positive top_k")

    @staticmethod
    def _receipt(header: sqlite3.Row, reused: bool) -> IndexReceipt:
        """从已校验的索引头创建草稿凭据，不改变发布状态。"""
        return IndexReceipt(header["build_id"], header["content_hash"], header["vector_count"],
                            header["keyword_count"], reused, header["format_version"])

    def _read(self, connection: sqlite3.Connection, build_id: str) -> tuple:
        """在调用者事务内恢复索引并核对格式、数量及完整清单摘要。"""
        header = connection.execute("SELECT * FROM index_builds WHERE build_id=?", (build_id,)).fetchone()
        if header is None:
            raise KeyError("Index draft not found for this build")
        prepared = connection.execute("SELECT content_hash FROM prepared_documents WHERE build_id=?", (build_id,)).fetchone()
        if header["format_version"] != _VERSION or prepared is None or prepared[0] != header["prepared_hash"]:
            raise ValueError("Index format or prepared material identity mismatch")
        raw_spaces = json.loads(header["spaces_json"])
        if not isinstance(raw_spaces, list):
            raise ValueError("Invalid stored space list")
        spaces = tuple(decode_record(canonical_json(s), EncodingSpace) for s in raw_spaces)
        by_space = _spaces(spaces)
        vectors, manifest = [], []
        for row in connection.execute("SELECT * FROM index_vectors WHERE build_id=? ORDER BY chunk_id,modality,asset_id", (build_id,)):
            space = by_space.get(row["space_id"])
            blob = row["vector"]
            if (space is None or not isinstance(blob, bytes) or len(blob) != space.dimension * 4
                    or _hash(blob) != row["content_hash"] or row["modality"] not in {"text", "image"}
                    or (row["modality"] == "text" and row["asset_id"])
                    or (row["modality"] == "image" and not row["asset_id"])):
                raise ValueError("Stored vector identity, size or checksum mismatch")
            vector = struct.unpack(f"<{space.dimension}f", blob)
            _unit_vector(vector, space.dimension)
            vectors.append(ChunkEmbedding(row["chunk_id"], space.space_id, row["modality"], vector, row["asset_id"] or None))
            manifest.append((row["chunk_id"], row["modality"], row["asset_id"], space.space_id, row["content_hash"]))
        keywords = {r["chunk_id"]: (r["length"], Counter()) for r in connection.execute("SELECT * FROM keyword_chunks WHERE build_id=?", (build_id,))}
        for row in connection.execute("SELECT * FROM keyword_terms WHERE build_id=?", (build_id,)):
            if row["chunk_id"] not in keywords or not row["term"] or type(row["frequency"]) is not int or row["frequency"] < 1:
                raise ValueError("Stored keyword posting is invalid")
            keywords[row["chunk_id"]][1][row["term"]] = row["frequency"]
        if (len(vectors) != header["vector_count"] or len(keywords) != header["keyword_count"]
                or any(type(length) is not int or length < 0 or sum(freq.values()) != length for length, freq in keywords.values())
                or _manifest(header["prepared_hash"], header["analyzer_profile"], header["spaces_json"], manifest, keywords) != header["content_hash"]):
            raise ValueError("Stored index count, keyword length or manifest checksum mismatch")
        return header, EncodedDocument(build_id, spaces, tuple(vectors)), keywords

    def save(self, document: PreparedDocument, encoded: EncodedDocument) -> IndexReceipt:
        """原子保存完整向量及关键词索引，重复内容复用、不同内容拒绝。

        Args:
            document: 已在同数据库保存的完整规范材料。
            encoded: 同构建的编码结果，必须覆盖全部非空文字及视觉资源。

        Returns:
            草稿凭据；最终float32字节及词项完全相同时reused为真。

        Raises:
            ValueError: 来源、表示覆盖、空间、向量或已存内容不一致。
            KeyError: 对应规范材料未保存。
            sqlite3.Error: 写入失败，整批回滚。
        """
        validate_prepared_structure(document)
        if document.source.build_id != encoded.build_id:
            raise ValueError("Encoded output must belong to the prepared build")
        by_space = _spaces(encoded.spaces)
        expected = {(c.chunk_id, "text", "") for c in document.chunks if c.retrieval_text.strip()}
        expected.update((c.chunk_id, "image", a) for c in document.chunks if c.kind in _VISUAL for a in c.asset_ids)
        records, manifest, seen, used, routes = [], [], set(), set(), {}
        for item in encoded.embeddings:
            key = (item.chunk_id, item.modality, item.asset_id or "")
            if key not in expected or key in seen or item.space_id not in by_space:
                raise ValueError("Encoded records contain missing, duplicate or foreign representations")
            if item.modality in routes and routes[item.modality] != item.space_id:
                raise ValueError("One indexed modality cannot mix encoding spaces")
            if item.modality == "text" and item.asset_id is not None:
                raise ValueError("Text embeddings must not declare an image asset")
            routes[item.modality] = item.space_id
            space = by_space[item.space_id]
            _unit_vector(item.vector, space.dimension)
            blob = struct.pack(f"<{space.dimension}f", *item.vector)
            _unit_vector(struct.unpack(f"<{space.dimension}f", blob), space.dimension)
            digest = _hash(blob)
            records.append((encoded.build_id, *key, space.space_id, blob, digest))
            manifest.append((*key, space.space_id, digest))
            seen.add(key)
            used.add(item.space_id)
        if seen != expected or used != set(by_space):
            raise ValueError("Index must cover every required representation and use every declared space")
        keywords = {}
        for chunk in document.chunks:
            if chunk.retrieval_text.strip():
                terms = self._analyzer.tokenize(chunk.retrieval_text)
                keywords[chunk.chunk_id] = (len(terms), Counter(terms))
        prepared_hash = _hash(encode_prepared(document))
        spaces_json = canonical_json([json.loads(encode_record(s)) for s in sorted(encoded.spaces, key=lambda s: s.space_id)])
        digest = _manifest(prepared_hash, self._analyzer.profile, spaces_json, manifest, keywords)
        with closing(self._connect()) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                saved = connection.execute("SELECT content_hash FROM prepared_documents WHERE build_id=?", (encoded.build_id,)).fetchone()
                if saved is None:
                    raise KeyError("Save prepared material before indexing")
                if saved[0] != prepared_hash:
                    raise ValueError("Index material differs from the saved prepared draft")
                if connection.execute("SELECT 1 FROM index_builds WHERE build_id=?", (encoded.build_id,)).fetchone():
                    header, _, _ = self._read(connection, encoded.build_id)
                    if header["content_hash"] != digest:
                        raise ValueError("This build has a different index; use a new configuration/build")
                    return self._receipt(header, True)
                connection.execute("INSERT INTO index_builds (build_id,format_version,prepared_hash,analyzer_profile,spaces_json,vector_count,keyword_count,content_hash) VALUES (?,?,?,?,?,?,?,?)", (encoded.build_id, _VERSION,
                    prepared_hash, self._analyzer.profile, spaces_json, len(records), len(keywords), digest))
                connection.executemany("INSERT INTO index_vectors (build_id,chunk_id,modality,asset_id,space_id,vector,content_hash) VALUES (?,?,?,?,?,?,?)", records)
                connection.executemany("INSERT INTO keyword_chunks (build_id,chunk_id,length) VALUES (?,?,?)",
                    [(encoded.build_id, identity, length) for identity, (length, _) in keywords.items()])
                connection.executemany("INSERT INTO keyword_terms (build_id,chunk_id,term,frequency) VALUES (?,?,?,?)",
                    [(encoded.build_id, identity, term, frequency) for identity, (_, freq) in keywords.items() for term, frequency in freq.items()])
                return self._receipt(self._read(connection, encoded.build_id)[0], False)

    def load(self, build_id: str) -> EncodedDocument:
        """完整检查索引草稿后恢复float32向量，不重新调用模型。"""
        if not isinstance(build_id, str) or not build_id:
            raise ValueError("A build identity is required")
        with closing(self._connect()) as connection:
            with connection:
                connection.execute("BEGIN")
                return self._read(connection, build_id)[1]

    def search_vector(self, build_ids: Tuple[str, ...], space: EncodingSpace,
                      vector: Tuple[float, ...], *, modality: str, top_k: int,
                      chunk_kinds: Tuple[str, ...] | None = None) -> Tuple[IndexHit, ...]:
        """限定构建及空间后精确计算点积，同块多图只保留最佳命中。

        Args:
            build_ids: 上层已选择且获准读取的固定构建，空元组返回空。
            space: 查询所用的完整编码空间身份。
            vector: 同空间归一化查询向量。
            modality: 库内目标表示text或image，不是查询输入模态。
            top_k: 去重后最多候选数，由检索配置传入。
            chunk_kinds: 可选库内种类过滤，在TopK之前应用。

        Returns:
            分数降序候选，平分按构建/块/资源身份稳定排序。

        Raises:
            ValueError: 非法输入、空间不兼容或索引损坏。
            KeyError: 任一指定构建缺索引；不静默缩小查询范围。
        """
        self._scope(build_ids, top_k)
        _spaces((space,))
        _unit_vector(vector, space.dimension)
        if modality not in {"text", "image"}:
            raise ValueError("Target modality must be text or image")
        if chunk_kinds is not None and (not isinstance(chunk_kinds, tuple) or not chunk_kinds
                or any(k not in {"text", "title", "caption", "table_rows", *_VISUAL} for k in chunk_kinds)):
            raise ValueError("Invalid chunk kind filter")
        best = {}
        with closing(self._connect()) as connection:
            with connection:
                connection.execute("BEGIN")
                for build in build_ids:
                    _, encoded, _ = self._read(connection, build)
                    spaces = {s.space_id: s for s in encoded.spaces}
                    allowed = None
                    if chunk_kinds is not None:
                        allowed = set()
                        for row in connection.execute("SELECT record_id,payload_json,content_hash FROM prepared_records WHERE build_id=? AND record_type='chunk'", (build,)):
                            if _hash(row["payload_json"]) != row["content_hash"]:
                                raise ValueError("Filtered chunk checksum mismatch")
                            chunk = decode_record(row["payload_json"], EvidenceChunk)
                            if chunk.chunk_id != row["record_id"] or chunk.build_id != build:
                                raise ValueError("Filtered chunk identity mismatch")
                            if chunk.kind in chunk_kinds:
                                allowed.add(chunk.chunk_id)
                    for item in encoded.embeddings:
                        if item.modality != modality:
                            continue
                        if spaces[item.space_id] != space:
                            raise ValueError("Selected builds contain incompatible encoding spaces")
                        if allowed is not None and item.chunk_id not in allowed:
                            continue
                        score = sum(a*b for a, b in zip(vector, item.vector))
                        hit = IndexHit(build, item.chunk_id, score, space.space_id, item.asset_id)
                        key = (build, item.chunk_id)
                        if key not in best or score > best[key].score:
                            best[key] = hit
        return tuple(heapq.nsmallest(top_k, best.values(), key=lambda h: (-h.score, h.build_id, h.chunk_id, h.asset_id or "")))

    def search_keywords(self, build_ids: Tuple[str, ...], query: str, *, top_k: int) -> Tuple[IndexHit, ...]:
        """在指定构建的完整词项语料上计算BM25，仅返回有词项命中的块。

        Args:
            build_ids: 固定构建范围，空范围不会转为全库。
            query: 用户问题或已经由检索层确定的关键词查询。
            top_k: 最多返回数量，不足时不填充无命中项。

        Returns:
            使用k1=1.2、b=0.75及正值IDF的BM25候选。N/df/平均长度
            在完整选定语料计算，不因top_k改变统计范围。

        Raises:
            ValueError: 参数/词项配置不兼容或索引损坏。
            KeyError: 任一指定构建索引不存在。
        """
        self._scope(build_ids, top_k)
        terms = set(self._analyzer.tokenize(query))
        corpus = {}
        with closing(self._connect()) as connection:
            with connection:
                connection.execute("BEGIN")
                for build in build_ids:
                    header, _, keywords = self._read(connection, build)
                    if header["analyzer_profile"] != self._analyzer.profile:
                        raise ValueError("Query keyword analyzer differs from the stored index")
                    corpus.update({(build, identity): value for identity, value in keywords.items()})
        if not corpus or not terms:
            return ()
        count = len(corpus)
        average = sum(length for length, _ in corpus.values()) / count
        if not average:
            return ()
        frequencies = Counter(term for _, freq in corpus.values() for term in terms if term in freq)
        hits = []
        for (build, identity), (length, freq) in corpus.items():
            score = 0.
            for term in sorted(terms & freq.keys()):
                tf, df = freq[term], frequencies[term]
                idf = math.log1p((count - df + .5) / (df + .5))
                score += idf * tf * 2.2 / (tf + 1.2 * (.25 + .75 * length / average))
            if score > 0:
                hits.append(IndexHit(build, identity, score))
        return tuple(heapq.nsmallest(top_k, hits, key=lambda h: (-h.score, h.build_id, h.chunk_id)))

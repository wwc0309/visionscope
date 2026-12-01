"""用SQLite事务保存规范构建草稿，并按build读取完整或局部材料。

每个构建只保存一个不可覆盖版本；页、区、转录、表、块和候选结构
分别成行。图像字节仍由资产存储管理，数据库只保存资源身份。
"""

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import fields
from pathlib import Path
from typing import Tuple

from visionscope.domain.evidence import EvidenceChunk
from visionscope.domain.prepared import PreparedDocument, PreparedReceipt
from visionscope.domain.tables import TableRecord
from visionscope.domain.validation import validate_prepared_structure
from visionscope.infrastructure.prepared_codec import canonical_json, encode_prepared, decode_prepared, decode_record


_FORMAT_VERSION = 1
_COLLECTIONS = {
    "pages": ("page", "page_id"), "regions": ("region", "region_id"),
    "transcriptions": ("transcription", "region_id"), "tables": ("table", "table_id"),
    "chunks": ("chunk", "chunk_id"), "candidate_grids": ("grid", "grid_id"),
}
_META_FIELDS = {f.name for f in fields(PreparedDocument)} - _COLLECTIONS.keys()
_SCHEMA = """
CREATE TABLE IF NOT EXISTS prepared_documents (
    build_id TEXT PRIMARY KEY REFERENCES document_builds(build_id),
    doc_id TEXT NOT NULL,
    format_version INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    counts_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS prepared_records (
    build_id TEXT NOT NULL REFERENCES prepared_documents(build_id) ON DELETE CASCADE,
    record_type TEXT NOT NULL CHECK (record_type IN ('page','region','transcription','table','chunk','grid')),
    record_id TEXT NOT NULL,
    position INTEGER NOT NULL CHECK (position >= 0),
    payload_json TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    PRIMARY KEY (build_id, record_type, record_id),
    UNIQUE (build_id, record_type, position)
);
"""


def _digest(payload: str) -> str:
    """返回规范UTF-8 JSON摘要，用于损坏检查与同内容复用。"""
    if not isinstance(payload, str):
        raise ValueError("Stored payload must be JSON text")
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _receipt(document: PreparedDocument, digest: str, *, reused: bool) -> PreparedReceipt:
    """按已保存文档生成数量凭据，不改变构建发布状态。"""
    return PreparedReceipt(document.source.build_id, digest, len(document.pages), len(document.regions),
                           len(document.tables), len(document.chunks), reused, _FORMAT_VERSION)


class SqlitePreparedStore:
    """保存按构建隔离的规范草稿，内部读取不代替查询访问授权。"""

    def __init__(self, database_path: Path) -> None:
        """在已有构建登记数据库中初始化材料表。

        Args:
            database_path: 与SqliteBuildCatalog相同的数据库文件。

        Raises:
            ValueError: 尚未初始化构建登记表。
            OSError: 目录创建失败。
            sqlite3.Error: 数据库或表结构初始化失败。
        """
        self._path = Path(database_path).absolute()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection:
            if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_builds'").fetchone() is None:
                raise ValueError("Initialize the build catalog before the prepared store")
            connection.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        """创建启用外键的连接；事务与关闭由调用方负责。"""
        connection = sqlite3.connect(self._path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @staticmethod
    def _registered(connection: sqlite3.Connection, document: PreparedDocument) -> None:
        """核对数据库中的源文件/配置身份，缺登记或不匹配时报错。"""
        source, context = document.source, document.context
        row = connection.execute("SELECT * FROM document_builds WHERE build_id=?", (source.build_id,)).fetchone()
        if row is None:
            raise KeyError("Prepared build has not been registered")
        source_fields = ("doc_id", "build_id", "asset_id", "display_name", "content_hash", "media_type")
        context_fields = ("build_id", "workspace_ref", "parser_profile", "index_profile", "schema_version")
        if (any(row[name] != getattr(source, name) for name in source_fields)
                or any(row[name] != getattr(context, name) for name in context_fields)):
            raise ValueError("Prepared material does not match the registered source and configuration")

    @staticmethod
    def _header(connection: sqlite3.Connection, build_id: str) -> sqlite3.Row:
        """读取已保存草稿头，检查格式版本及所属逻辑文档。"""
        if not isinstance(build_id, str) or not build_id:
            raise ValueError("A nonempty build identity is required")
        row = connection.execute("SELECT * FROM prepared_documents WHERE build_id=?", (build_id,)).fetchone()
        if row is None:
            raise KeyError("Prepared material was not found for this build")
        if row["format_version"] != _FORMAT_VERSION:
            raise ValueError("Unsupported prepared storage format")
        owner = connection.execute("SELECT doc_id FROM document_builds WHERE build_id=?", (build_id,)).fetchone()
        if owner is None or owner["doc_id"] != row["doc_id"]:
            raise ValueError("Prepared build owner does not match the catalog")
        return row

    def _restore(self, connection: sqlite3.Connection, header: sqlite3.Row) -> PreparedDocument:
        """在调用方事务内恢复全部组件，并核对数量、摘要和来源闭合。"""
        raw = json.loads(header["metadata_json"])
        counts = json.loads(header["counts_json"])
        if not isinstance(raw, dict) or set(raw) != _META_FIELDS or not isinstance(counts, dict) or set(counts) != set(_COLLECTIONS):
            raise ValueError("Stored prepared metadata does not match the storage format")
        rows = connection.execute("SELECT * FROM prepared_records WHERE build_id=? ORDER BY record_type, position", (header["build_id"],)).fetchall()
        grouped = {kind: [] for kind, _ in _COLLECTIONS.values()}
        for row in rows:
            if row["record_type"] not in grouped:
                raise ValueError("Unknown stored prepared record type")
            if _digest(row["payload_json"]) != row["content_hash"]:
                raise ValueError("Stored prepared record checksum mismatch")
            grouped[row["record_type"]].append(row)
        for name, (kind, identity) in _COLLECTIONS.items():
            records = grouped[kind]
            if type(counts[name]) is not int or counts[name] != len(records):
                raise ValueError("Stored prepared record count mismatch")
            raw[name] = []
            for position, row in enumerate(records):
                value = json.loads(row["payload_json"])
                if not isinstance(value, dict) or row["position"] != position or value.get(identity) != row["record_id"]:
                    raise ValueError("Stored prepared record order or identity mismatch")
                raw[name].append(value)
        payload = canonical_json(raw)
        if _digest(payload) != header["content_hash"]:
            raise ValueError("Stored prepared document checksum mismatch")
        document = decode_prepared(payload)
        if document.source.build_id != header["build_id"] or document.source.doc_id != header["doc_id"]:
            raise ValueError("Stored prepared identity mismatch")
        self._registered(connection, document)
        validate_prepared_structure(document)
        return document

    def save(self, document: PreparedDocument) -> PreparedReceipt:
        """在一次事务内写全部材料，已存构建只允许相同内容复用。

        Args:
            document: 同构建、来源闭合的准备材料。

        Returns:
            草稿保存凭据；相同规范内容返回reused=True。

        Raises:
            ValueError: 契约无效或同构建已有不同材料。
            KeyError: 构建未登记。
            sqlite3.Error: 写入失败，整批回滚。
        """
        validate_prepared_structure(document)
        payload = encode_prepared(document)
        digest = _digest(payload)
        raw = json.loads(payload)
        records = {name: raw.pop(name) for name in _COLLECTIONS}
        counts = {name: len(values) for name, values in records.items()}
        with closing(self._connect()) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                self._registered(connection, document)
                existing = connection.execute("SELECT * FROM prepared_documents WHERE build_id=?", (document.source.build_id,)).fetchone()
                if existing is not None:
                    if existing["format_version"] != _FORMAT_VERSION or existing["content_hash"] != digest:
                        raise ValueError("This build already has different prepared material; use a new build identity")
                    restored = self._restore(connection, existing)
                    return _receipt(restored, digest, reused=True)
                connection.execute("INSERT INTO prepared_documents (build_id,doc_id,format_version,content_hash,metadata_json,counts_json) VALUES (?,?,?,?,?,?)",
                    (document.source.build_id, document.source.doc_id, _FORMAT_VERSION, digest, canonical_json(raw), canonical_json(counts)))
                for name, (kind, identity) in _COLLECTIONS.items():
                    rows = []
                    for position, value in enumerate(records[name]):
                        data = canonical_json(value)
                        rows.append((document.source.build_id, kind, value[identity], position, data, _digest(data)))
                    connection.executemany("INSERT INTO prepared_records (build_id,record_type,record_id,position,payload_json,content_hash) VALUES (?,?,?,?,?,?)", rows)
        return _receipt(document, digest, reused=False)

    def load(self, build_id: str) -> PreparedDocument:
        """在同一读事务中恢复完整材料；缺失、版本或校验错误明确报错。"""
        with closing(self._connect()) as connection:
            with connection:
                connection.execute("BEGIN")
                return self._restore(connection, self._header(connection, build_id))

    def _selected_records(self, build_id: str, ids: Tuple[str, ...], kind: str, record_type: type) -> tuple:
        """按明确ID分批读取，检查单条摘要和构建身份，恢复输入顺序。"""
        if not isinstance(ids, tuple) or any(not isinstance(i, str) or not i for i in ids) or len(set(ids)) != len(ids):
            raise ValueError("Record identities must be unique nonempty strings in a tuple")
        found = {}
        with closing(self._connect()) as connection:
            with connection:
                connection.execute("BEGIN")
                header = self._header(connection, build_id)
                for start in range(0, len(ids), 400):
                    batch = ids[start:start + 400]
                    placeholders = ",".join("?" for _ in batch)
                    rows = connection.execute(f"SELECT * FROM prepared_records WHERE build_id=? AND record_type=? AND record_id IN ({placeholders})",
                                              (build_id, kind, *batch)).fetchall()
                    for row in rows:
                        if _digest(row["payload_json"]) != row["content_hash"]:
                            raise ValueError("Stored prepared record checksum mismatch")
                        value = decode_record(row["payload_json"], record_type)
                        identity = value.chunk_id if kind == "chunk" else value.table_id
                        if identity != row["record_id"] or value.build_id != build_id or value.doc_id != header["doc_id"]:
                            raise ValueError("Stored record scope mismatch")
                        found[identity] = value
                if any(identity not in found for identity in ids):
                    raise KeyError("One or more requested records are absent from this build")
        return tuple(found[identity] for identity in ids)

    def get_chunks(self, build_id: str, chunk_ids: Tuple[str, ...]) -> Tuple[EvidenceChunk, ...]:
        """读取指定构建的完整块，保留输入顺序；缺任一块抛出KeyError。"""
        return self._selected_records(build_id, chunk_ids, "chunk", EvidenceChunk)

    def get_table(self, build_id: str, table_id: str) -> TableRecord:
        """读取完整规范表及格值，缺失抛出KeyError，不解析Markdown。"""
        return self._selected_records(build_id, (table_id,), "table", TableRecord)[0]

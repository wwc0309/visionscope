"""以同库事务发布已验证产物，并持久保存固定查询视图。

活动指针、published状态及成功尝试记录共同提交。旧构建保留，
并发更新通过预期活动版本检查，失败尝试不改变现有可查询资料。
"""

import json
import hashlib
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Tuple
from uuid import uuid4

from visionscope.domain.knowledge import (
    DocumentNotReadyError, KnowledgeSnapshot, PublicationConflictError,
    PublicationReceipt, PublishedBuild,
)
from visionscope.domain.ports import SourceAssetStore
from visionscope.infrastructure.index_store import SqliteBuildIndexStore
from visionscope.infrastructure.keywords import JiebaKeywordAnalyzer
from visionscope.infrastructure.prepared_codec import canonical_json, encode_record
from visionscope.infrastructure.prepared_store import SqlitePreparedStore


_SCHEMA = """
CREATE TABLE IF NOT EXISTS active_document_builds (
    doc_id TEXT PRIMARY KEY REFERENCES documents(doc_id),
    build_id TEXT NOT NULL UNIQUE REFERENCES document_builds(build_id)
);
CREATE TABLE IF NOT EXISTS publication_attempts (
    attempt_id TEXT PRIMARY KEY,
    build_id TEXT NOT NULL REFERENCES document_builds(build_id),
    status TEXT NOT NULL CHECK(status IN ('running','succeeded','failed','interrupted')),
    error_code TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS knowledge_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    opened_at TEXT NOT NULL,
    access_scope_json TEXT NOT NULL,
    manifest_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshot_builds (
    snapshot_id TEXT NOT NULL REFERENCES knowledge_snapshots(snapshot_id),
    position INTEGER NOT NULL,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    build_id TEXT NOT NULL REFERENCES document_builds(build_id),
    index_profile TEXT NOT NULL,
    prepared_hash TEXT NOT NULL,
    index_hash TEXT NOT NULL,
    PRIMARY KEY(snapshot_id,doc_id),
    UNIQUE(snapshot_id,position)
);
"""


def _ids(values: Tuple[str, ...]) -> None:
    """校验明确且不重复的身份集合，不将空集合解释为通配符。"""
    if (not isinstance(values, tuple) or any(not isinstance(v, str) or not v.strip() for v in values)
            or len(set(values)) != len(values)):
        raise ValueError("Expected unique nonempty identities in a tuple")


class SqlitePublicationStore:
    """同一数据库内复用材料/索引校验，避免分连接检查与发布竞态。"""

    def __init__(self, database_path: Path, assets: SourceAssetStore,
                 analyzer: JiebaKeywordAnalyzer) -> None:
        """配置同库发布组件，不隐式恢复其他工作器的运行尝试。

        Args:
            database_path: 已初始化构建登记、规范材料及索引的数据库。
            assets: 用于发布前检查资源存在性的资产端口。
            analyzer: 与建库使用同一配置的关键词分析器。
        """
        self._path, self._assets, self._analyzer = Path(database_path).absolute(), assets, analyzer
        self._prepared = SqlitePreparedStore(self._path)
        self._indexes = SqliteBuildIndexStore(self._path, analyzer)
        with closing(self._connect()) as connection:
            connection.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        """创建外键连接，事务与关闭由调用者管理。"""
        connection = sqlite3.connect(self._path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    @staticmethod
    def _published(connection: sqlite3.Connection, build_id: str) -> PublishedBuild:
        """读取发布身份并核对产物关联，不读取当前活动指针。"""
        row = connection.execute(
            "SELECT b.doc_id,b.build_id,b.index_profile,b.status,p.content_hash AS prepared_hash,"
            "i.prepared_hash AS indexed_prepared,i.content_hash AS index_hash "
            "FROM document_builds b LEFT JOIN prepared_documents p USING(build_id) "
            "LEFT JOIN index_builds i USING(build_id) WHERE b.build_id=?", (build_id,)).fetchone()
        if row is None:
            raise KeyError("Build does not exist")
        if row["status"] != "published":
            raise DocumentNotReadyError("Build is not published")
        if not row["index_hash"] or row["prepared_hash"] != row["indexed_prepared"]:
            raise ValueError("Published artifact identities are inconsistent")
        return PublishedBuild(*(row[k] for k in ("doc_id", "build_id", "index_profile", "prepared_hash", "index_hash")))

    def publish(self, build_id: str, *, expected_active_build_id: str | None = None) -> PublicationReceipt:
        """完整校验后原子发布，活动指针需仍符合调用方预期。

        Args:
            build_id: 已保存规范材料及全部索引的构建。
            expected_active_build_id: 首次发布为None，更新时为已知旧活动构建。

        Returns:
            已提交的发布凭据及独立attempt身份；已活动的同构建可复用。

        Raises:
            PublicationConflictError: 活动版本已变化或试图重新激活历史版本。
            ValueError: 资源、材料或索引校验失败。
            KeyError: 构建或草稿不存在。
            OSError: 文件资源缺失。
        """
        _ids((build_id,))
        if expected_active_build_id is not None:
            _ids((expected_active_build_id,))
        attempt = "publish_" + uuid4().hex
        with closing(self._connect()) as connection:
            with connection:
                if not connection.execute("SELECT 1 FROM document_builds WHERE build_id=?", (build_id,)).fetchone():
                    raise KeyError("Build does not exist")
                connection.execute("INSERT INTO publication_attempts(attempt_id,build_id,status) VALUES (?,?,'running')", (attempt, build_id))
            try:
                with connection:
                    connection.execute("BEGIN IMMEDIATE")
                    row = connection.execute("SELECT doc_id,status FROM document_builds WHERE build_id=?", (build_id,)).fetchone()
                    active = connection.execute("SELECT build_id FROM active_document_builds WHERE doc_id=?", (row["doc_id"],)).fetchone()
                    current = active[0] if active else None
                    reused = current == build_id
                    if not reused and (current != expected_active_build_id or row["status"] == "published"):
                        raise PublicationConflictError("Active build changed or historical build cannot be reactivated")
                    if reused and row["status"] != "published":
                        raise ValueError("Active pointer refers to an unpublished build")
                    connection.execute("UPDATE document_builds SET status='validating' WHERE build_id=?", (build_id,))
                    # 事务内复用同库适配器校验，不能先在其他连接读完再切指针。
                    document = self._prepared._restore(connection, self._prepared._header(connection, build_id))
                    header, encoded, keywords = self._indexes._read(connection, build_id)
                    if header["analyzer_profile"] != self._analyzer.profile:
                        raise ValueError("Publication analyzer differs from the index")
                    for asset in document.assets:
                        self._assets.get_path(asset)
                    expected = {(c.chunk_id, "text", None) for c in document.chunks if c.retrieval_text.strip()}
                    expected.update((c.chunk_id, "image", a) for c in document.chunks
                                    if c.kind in {"image", "region_image", "page_image", "table_image"} for a in c.asset_ids)
                    actual = {(v.chunk_id, v.modality, v.asset_id) for v in encoded.embeddings}
                    expected_keywords = {c.chunk_id: Counter(self._analyzer.tokenize(c.retrieval_text))
                                         for c in document.chunks if c.retrieval_text.strip()}
                    if not expected or expected != actual or expected_keywords != {k: freq for k, (_, freq) in keywords.items()}:
                        raise ValueError("Published index must cover the complete prepared material")
                    connection.execute("UPDATE document_builds SET status='published' WHERE build_id=?", (build_id,))
                    connection.execute("INSERT INTO active_document_builds(doc_id,build_id) VALUES (?,?) "
                                       "ON CONFLICT(doc_id) DO UPDATE SET build_id=excluded.build_id", (row["doc_id"], build_id))
                    connection.execute("UPDATE publication_attempts SET status='succeeded',finished_at=CURRENT_TIMESTAMP WHERE attempt_id=?", (attempt,))
                    result = PublicationReceipt(self._published(connection, build_id), attempt, reused)
                return result
            except Exception as error:
                with connection:
                    connection.execute("UPDATE publication_attempts SET status='failed',error_code=?,finished_at=CURRENT_TIMESTAMP WHERE attempt_id=?",
                                       (type(error).__name__, attempt))
                raise

    def open_snapshot(self, doc_ids: Tuple[str, ...], *, access_scope: Tuple[str, ...]) -> KnowledgeSnapshot:
        """一次事务固定获准文档的已发布构建，并登记快照。

        Args:
            doc_ids: 明确选择的逻辑文档，顺序保留；空元组表示无本地资料。
            access_scope: 可信应用层提供的当前可访问文档集合。

        Returns:
            可恢复的不可变快照，后续上传不改变其中构建。

        Raises:
            PermissionError: 选择超出权限。
            KeyError: 获准文档不存在。
            DocumentNotReadyError: 文档尚无发布构建。
        """
        _ids(doc_ids)
        _ids(access_scope)
        if set(doc_ids) - set(access_scope):
            raise PermissionError("Selected documents exceed the access scope")
        snapshot = "snapshot_" + uuid4().hex
        opened = datetime.now(timezone.utc).isoformat()
        builds = []
        with closing(self._connect()) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                for doc in doc_ids:
                    if not connection.execute("SELECT 1 FROM documents WHERE doc_id=?", (doc,)).fetchone():
                        raise KeyError("Document does not exist")
                    active = connection.execute("SELECT build_id FROM active_document_builds WHERE doc_id=?", (doc,)).fetchone()
                    if active is None:
                        raise DocumentNotReadyError("Document has no published build")
                    build = self._published(connection, active[0])
                    if build.doc_id != doc:
                        raise ValueError("Active pointer belongs to another document")
                    builds.append(build)
                result = KnowledgeSnapshot(snapshot, tuple(builds), opened, access_scope)
                digest = hashlib.sha256(encode_record(result).encode("utf-8")).hexdigest()
                connection.execute("INSERT INTO knowledge_snapshots VALUES (?,?,?,?)", (snapshot, opened, canonical_json(access_scope), digest))
                connection.executemany("INSERT INTO snapshot_builds VALUES (?,?,?,?,?,?,?)", [
                    (snapshot, i, b.doc_id, b.build_id, b.index_profile, b.prepared_hash, b.index_hash) for i, b in enumerate(builds)])
        return result

    def get_snapshot(self, snapshot_id: str, *, access_scope: Tuple[str, ...]) -> KnowledgeSnapshot:
        """按当前权限恢复已登记快照，核对原构建/摘要，不追随活动指针。"""
        _ids((snapshot_id,))
        _ids(access_scope)
        with closing(self._connect()) as connection:
            with connection:
                connection.execute("BEGIN")
                header = connection.execute("SELECT * FROM knowledge_snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
                if header is None:
                    raise KeyError("Snapshot does not exist")
                rows = connection.execute("SELECT * FROM snapshot_builds WHERE snapshot_id=? ORDER BY position", (snapshot_id,)).fetchall()
                if any(r["doc_id"] not in access_scope for r in rows):
                    raise PermissionError("Snapshot documents exceed the current access scope")
                builds = []
                for i, row in enumerate(rows):
                    build = PublishedBuild(*(row[k] for k in ("doc_id", "build_id", "index_profile", "prepared_hash", "index_hash")))
                    if row["position"] != i or self._published(connection, build.build_id) != build:
                        raise ValueError("Snapshot build manifest mismatch")
                    builds.append(build)
                original_scope = tuple(json.loads(header["access_scope_json"]))
                _ids(original_scope)
                if {b.doc_id for b in builds} - set(original_scope):
                    raise ValueError("Snapshot exceeds its original scope")
                result = KnowledgeSnapshot(snapshot_id, tuple(builds), header["opened_at"], original_scope)
                if hashlib.sha256(encode_record(result).encode("utf-8")).hexdigest() != header["manifest_hash"]:
                    raise ValueError("Snapshot manifest checksum mismatch")
                return result

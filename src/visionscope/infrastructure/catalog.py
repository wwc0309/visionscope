"""使用 SQLite 持久保存逻辑文档与构建登记信息。

接收规范文件和构建上下文，返回已登记的同类对象。
构建以排队状态登记，可查询版本的发布由知识库管理。
"""

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Tuple

from visionscope.domain.documents import BuildContext, SourceFile


_SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    doc_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS document_builds (
    build_id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    asset_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    media_type TEXT NOT NULL,
    workspace_ref TEXT NOT NULL,
    parser_profile TEXT NOT NULL,
    index_profile TEXT NOT NULL,
    schema_version INTEGER NOT NULL CHECK (schema_version > 0),
    status TEXT NOT NULL DEFAULT 'queued',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (doc_id, content_hash, parser_profile, index_profile, schema_version)
);
"""


def _build_records(row: sqlite3.Row) -> Tuple[SourceFile, BuildContext]:
    """将一条数据库记录还原为规范对象。

    Args:
        row: 包含文件信息与构建配置的数据库行。

    Returns:
        同一构建的源文件信息与上下文。
    """
    source = SourceFile(**{
        name: row[name]
        for name in (
            "doc_id", "build_id", "asset_id", "display_name",
            "content_hash", "media_type",
        )
    })
    context = BuildContext(**{
        name: row[name]
        for name in (
            "build_id", "workspace_ref", "parser_profile",
            "index_profile", "schema_version",
        )
    })
    return source, context


class SqliteBuildCatalog:
    """按文档、内容和处理配置保存可复用的构建登记。"""

    def __init__(self, database_path: Path) -> None:
        """创建或打开登记数据库，并初始化表结构。

        Args:
            database_path: 应用配置提供的本地数据库文件路径。

        Raises:
            OSError: 数据库目录创建失败。
            sqlite3.Error: 数据库打开或表结构初始化失败。
        """
        self._database_path = Path(database_path).absolute()
        self._database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection:
            connection.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        """创建启用外键检查、支持按列名读取的数据库连接。

        Returns:
            由调用方负责关闭的数据库连接。

        Raises:
            sqlite3.Error: 数据库连接或初始化设置失败。
        """
        connection = sqlite3.connect(self._database_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def contains_document(self, doc_id: str) -> bool:
        """检查指定逻辑文档是否已登记。

        Args:
            doc_id: 待检查的逻辑文档标识。

        Returns:
            数据库中存在该文档时返回 True，否则返回 False。

        Raises:
            sqlite3.Error: 数据库读取失败。
        """
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT 1 FROM documents WHERE doc_id = ?", (doc_id,)
            ).fetchone()
        return row is not None

    def register(
        self, source: SourceFile, context: BuildContext
    ) -> Tuple[SourceFile, BuildContext]:
        """登记文件与构建配置，返回新记录或同条件的既有记录。

        Args:
            source: 已保存资源对应的源文件信息。
            context: 与源文件具有相同构建标识的处理上下文。

        Returns:
            登记的源文件与上下文。相同文档、内容和配置沿用既有构建。

        Raises:
            ValueError: 文件与上下文的构建标识不一致。
            sqlite3.Error: 写入、约束检查或读取失败。
        """
        if source.build_id != context.build_id:
            raise ValueError("Source and context must refer to the same build")

        with closing(self._connect()) as connection:
            # 文档登记与构建登记共同提交，任一步失败都回滚。
            with connection:
                connection.execute(
                    "INSERT INTO documents (doc_id, display_name) VALUES (?, ?) "
                    "ON CONFLICT(doc_id) DO NOTHING",
                    (source.doc_id, source.display_name),
                )
                connection.execute(
                    "INSERT INTO document_builds (build_id, doc_id, asset_id, "
                    "display_name, content_hash, media_type, workspace_ref, "
                    "parser_profile, index_profile, schema_version) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(doc_id, content_hash, parser_profile, "
                    "index_profile, schema_version) DO NOTHING",
                    (
                        source.build_id, source.doc_id, source.asset_id,
                        source.display_name, source.content_hash, source.media_type,
                        context.workspace_ref, context.parser_profile,
                        context.index_profile, context.schema_version,
                    ),
                )
                row = connection.execute(
                    "SELECT * FROM document_builds WHERE doc_id = ? "
                    "AND content_hash = ? AND parser_profile = ? "
                    "AND index_profile = ? AND schema_version = ?",
                    (
                        source.doc_id, source.content_hash, context.parser_profile,
                        context.index_profile, context.schema_version,
                    ),
                ).fetchone()
                return _build_records(row)

    def get(self, build_id: str) -> Tuple[SourceFile, BuildContext]:
        """按构建标识取得文件与配置登记。

        Args:
            build_id: 要读取的构建标识。

        Returns:
            数据库中保存的源文件信息与构建上下文。

        Raises:
            KeyError: 构建标识未登记。
            sqlite3.Error: 数据库读取失败。
        """
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT * FROM document_builds WHERE build_id = ?", (build_id,)
            ).fetchone()
        if row is None:
            raise KeyError(f"Build not found: {build_id}")
        return _build_records(row)

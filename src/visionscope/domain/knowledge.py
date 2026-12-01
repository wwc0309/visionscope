"""构建发布及固定查询视图的数据契约。

快照保存明确的文档/构建及产物身份，更新活动版本不修改既有快照。
访问范围来自可信应用层，不以客户端提交的文档列表代替权限检查。
"""

from dataclasses import dataclass
from typing import Tuple


class PublicationConflictError(RuntimeError):
    """活动版本已变化或历史构建被尝试重新激活。"""


class DocumentNotReadyError(LookupError):
    """文档存在，但尚无已发布的可查询构建。"""


@dataclass(frozen=True)
class PublishedBuild:
    """已发布产物身份，摘要将材料与索引绑定到同一个版本。"""

    doc_id: str
    build_id: str
    index_profile: str
    prepared_hash: str
    index_hash: str


@dataclass(frozen=True)
class PublicationReceipt:
    """发布事务完成凭据；reused表示该构建已是活动版本。"""

    build: PublishedBuild
    attempt_id: str
    reused: bool


@dataclass(frozen=True)
class KnowledgeSnapshot:
    """已登记且不可更改的查询视图，允许显式空本地范围。"""

    snapshot_id: str
    builds: Tuple[PublishedBuild, ...]
    opened_at: str
    access_scope: Tuple[str, ...]

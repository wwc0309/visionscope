"""按查询保存内部回放材料，采用原子替换且不公开个人文档内容。"""

from dataclasses import asdict
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile


class QueryArtifactStore:
    """保存响应、轨迹、固定快照、实际材料与判定，目录应位于忽略的var。"""

    def __init__(self, root: Path):
        """绑定管理员配置的私有运行目录。"""
        root.mkdir(parents=True, exist_ok=True)
        self._root = root

    def save(self, result, *, request, snapshot, plan, bundle, decision) -> None:
        """原子保存单问JSON；保存失败由调用方记录，不伪装为已留档。"""
        identity = result.trace.query_id
        if not re.fullmatch(r'query_[0-9a-f]{32}', identity):
            raise ValueError('Invalid query artifact identity')
        payload = {key: asdict(value) if value is not None else None for key, value in
                   {'result': result, 'request': request, 'snapshot': snapshot,
                    'plan': plan, 'bundle': bundle, 'decision': decision}.items()}
        temporary = None
        try:
            with NamedTemporaryFile(mode='w', encoding='utf-8', dir=self._root, suffix='.tmp', delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(payload, stream, ensure_ascii=False, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self._root / (identity + '.json'))
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

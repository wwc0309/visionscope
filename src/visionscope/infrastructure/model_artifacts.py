"""解析固定模型快照和经过文件校验的LoRA发布产物。

服务与训练共享身份校验，不从运行目录猜测最新模型。默认只读取
本地缓存；调用方显式允许下载时才访问模型仓库。
"""

import hashlib
import json
from pathlib import Path
import re


def model_snapshot(model_id: str, revision: str, cache_dir: Path, *, local_only=True) -> Path:
    """返回不可变提交的本地目录，避免processor嵌套查找回退main。"""
    from huggingface_hub import snapshot_download
    if not model_id.startswith('Qwen/Qwen3-VL-') or not re.fullmatch(r'[a-f0-9]{40}', revision):
        raise ValueError('A pinned Qwen3-VL snapshot is required')
    return Path(snapshot_download(model_id, revision=revision, cache_dir=cache_dir,
        local_files_only=local_only, token=False,
        allow_patterns=['*.json', '*.safetensors', '*.txt', '*.jinja', '*.model']))


def adapter_manifest(run: Path, model_id: str, revision: str) -> dict:
    """拒绝未完成、身份不符或字节变化的适配器，返回已核对运行清单。"""
    run = Path(run).resolve()
    manifest = json.loads((run / 'run_manifest.json').read_text(encoding='utf-8'))
    config = manifest['config']
    if manifest['status'] != 'completed' or (config['model_id'], config['revision']) != (model_id, revision):
        raise ValueError('Adapter and base model identities differ')
    if manifest.get('contract_hash'):
        from visionscope.infrastructure.chat_model import _TASKS
        contract = json.dumps(_TASKS, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
        if hashlib.sha256(contract.encode()).hexdigest() != manifest['contract_hash']:
            raise ValueError('Adapter task contract differs from the service')
    files = manifest.get('adapter_files', {})
    if not files or 'adapter_model.safetensors' not in files:
        raise ValueError('Missing adapter weights')
    for name, expected in files.items():
        path = (run / 'adapter' / name).resolve()
        if not path.is_relative_to(run / 'adapter'):
            raise ValueError('Invalid adapter path')
        with path.open('rb') as f:
            actual = hashlib.file_digest(f, 'sha256').hexdigest()
        if actual != expected:
            raise ValueError('Adapter file hash mismatch')
    return manifest

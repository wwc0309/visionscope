"""下载固定版本的验证模型，并准备独立SFT配置。

从本工程配置模板读取模型身份，输出本地Hub缓存、smoke.json和
probe.json。可直接在PyCharm运行；不加载GPU模型或启动训练。
"""

import json
from pathlib import Path
import re


def read_config(path: Path) -> dict:
    """读取JSON配置对象，拒绝无效的模型身份与缓存位置。"""
    value = json.loads(path.read_text(encoding='utf-8'))
    if (not isinstance(value, dict) or value.get('model_id') != 'Qwen/Qwen3-VL-2B-Instruct'
            or not isinstance(value.get('cache_dir'), str) or not value['cache_dir'].strip()):
        raise ValueError(f'Invalid validation model configuration: {path}')
    return value


def validate_snapshot(snapshot: Path) -> None:
    """确认配置、tokenizer、图像处理与完整权重文件已到位，不加载权重。"""
    required = ['config.json', 'tokenizer.json', 'tokenizer_config.json',
                'preprocessor_config.json', 'generation_config.json']
    if not any((snapshot / name).is_file() for name in ('chat_template.json', 'chat_template.jinja')):
        raise ValueError('Downloaded snapshot is missing its chat template')
    index = snapshot / 'model.safetensors.index.json'
    if index.is_file():
        mapping = json.loads(index.read_text(encoding='utf-8')).get('weight_map', {})
        if not mapping:
            raise ValueError('Downloaded model has an empty weight index')
        required += sorted(set(mapping.values()))
    else:
        required.append('model.safetensors')
    for name in required:
        path = (snapshot / name).resolve()
        if not path.is_relative_to(snapshot.resolve()) or not path.is_file() or not path.stat().st_size:
            raise ValueError(f'Downloaded snapshot is incomplete: {name}')


def prepare_model(root: Path, *, api=None, downloader=None) -> dict:
    """首次锁定官方提交并下载；再次执行沿用配置和缓存，不覆盖已有探测参数。"""
    from huggingface_hub import HfApi, snapshot_download
    root = Path(root).resolve()
    config_path = root / 'var/config/smoke.json'
    probe_path = root / 'var/config/probe.json'
    config = read_config(config_path if config_path.exists() else root / 'training/configs/smoke.example.json')
    api = api if api is not None else HfApi()
    downloader = downloader if downloader is not None else snapshot_download
    if not config_path.exists():
        config['revision'] = api.model_info(config['model_id']).sha
    if not isinstance(config.get('revision'), str) or not re.fullmatch(r'[a-f0-9]{40}', config['revision']):
        raise ValueError('Model revision must be an actual immutable 40-character commit')
    if probe_path.exists():
        existing = read_config(probe_path)
        if any(existing.get(key) != config[key] for key in ('model_id', 'revision', 'cache_dir')):
            raise ValueError('Existing probe configuration uses a different model or cache; reconcile it first')
    config_path.parent.mkdir(parents=True, exist_ok=True)
    if not config_path.exists():
        config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')
    cache = Path(config['cache_dir'])
    if not cache.is_absolute():
        cache = root / cache
    print(f"Downloading {config['model_id']} @ {config['revision']}", flush=True)
    print(f'Cache directory: {cache}', flush=True)
    snapshot = Path(downloader(config['model_id'], revision=config['revision'], cache_dir=cache,
        max_workers=4, allow_patterns=['*.json', '*.safetensors', '*.txt', '*.jinja', '*.model']))
    validate_snapshot(snapshot)
    if not probe_path.exists():
        probe = dict(config, max_steps=2, eval_steps=1, gradient_accumulation=1)
        probe_path.write_text(json.dumps(probe, ensure_ascii=False, indent=2), encoding='utf-8')
    result = {'model_id': config['model_id'], 'revision': config['revision'],
              'snapshot': str(snapshot), 'training_config': str(config_path), 'probe_config': str(probe_path)}
    print('Model preparation completed.', flush=True)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


if __name__ == '__main__':
    prepare_model(Path(__file__).resolve().parents[1])

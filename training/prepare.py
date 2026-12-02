"""校验手动下载的本地模型文件，不访问网络或下载权重。"""

import json
from pathlib import Path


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

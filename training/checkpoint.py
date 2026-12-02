"""在优化器更新边界保存与恢复单卡训练状态。

检查点绑定配置、数据、代码和依赖版本；仅加载本项目生成且哈希校验
通过的文件。中断时回退最近已提交更新，不保存半个梯度累积步骤。
"""

import json
import os
from pathlib import Path
import random
import shutil
from uuid import uuid4

from training.data import canonical, digest_file


def atomic_json(path: Path, value: dict) -> None:
    """先写同目录临时文件再替换，避免读取到半份清单。"""
    temp = path.with_name(path.name + '.tmp')
    temp.write_text(canonical(value), encoding='utf-8')
    os.replace(temp, path)


def save_checkpoint(output: Path, model, processor, state: dict, binding: dict) -> None:
    """保存适配器、优化器、随机数与抽样位置，最后原子发布指针。"""
    import numpy as np
    import torch
    folder = output / 'checkpoints' / ('step-' + str(state['step']) + '-' + uuid4().hex)
    folder.mkdir(parents=True)
    model.save_pretrained(folder / 'adapter', safe_serialization=True, save_embedding_layers=False)
    processor.save_pretrained(folder / 'processor')
    if (output / 'adapter').exists():
        shutil.copytree(output / 'adapter', folder / 'best_adapter')
        shutil.copytree(output / 'processor', folder / 'best_processor')
    npstate = np.random.get_state()
    state = dict(state, python_rng=random.getstate(), torch_rng=torch.get_rng_state(),
        cuda_rng=torch.cuda.get_rng_state_all() if torch.cuda.is_available() else [],
        numpy_rng=[npstate[0], npstate[1].tolist(), npstate[2], npstate[3], npstate[4]],
        log=(output / 'steps.jsonl').read_text(encoding='utf-8'))
    torch.save(state, folder / 'state.pt')
    files = {str(p.relative_to(folder)): digest_file(p) for p in folder.rglob('*') if p.is_file()}
    atomic_json(folder / 'checkpoint.json', {'binding': binding, 'files': files})
    atomic_json(output / 'latest_checkpoint.json', {'folder': str(folder.relative_to(output)),
        'manifest_hash': digest_file(folder / 'checkpoint.json')})


def load_checkpoint(output: Path, binding: dict) -> tuple[Path, dict]:
    """核对全部字节后读取tensor/基本类型状态；返回快照目录及训练状态。"""
    import torch
    pointer = json.loads((output / 'latest_checkpoint.json').read_text(encoding='utf-8'))
    folder = (output / pointer['folder']).resolve()
    if not folder.is_relative_to((output / 'checkpoints').resolve()):
        raise ValueError('Checkpoint outside the run directory')
    if digest_file(folder / 'checkpoint.json') != pointer['manifest_hash']:
        raise ValueError('Checkpoint manifest hash mismatch')
    metadata = json.loads((folder / 'checkpoint.json').read_text(encoding='utf-8'))
    if metadata['binding'] != binding:
        raise ValueError('Checkpoint configuration, dataset, code or environment changed')
    for name, expected in metadata['files'].items():
        path = (folder / name).resolve()
        if not path.is_relative_to(folder) or digest_file(path) != expected:
            raise ValueError('Checkpoint file hash mismatch')
    return folder, torch.load(folder / 'state.pt', map_location='cpu', weights_only=True)


def restore_rng(state: dict) -> None:
    """在模型与优化器恢复后重设随机流，保证后续抽样和dropout连续。"""
    import numpy as np
    import torch
    random.setstate(state['python_rng'])
    torch.set_rng_state(state['torch_rng'])
    if state['cuda_rng']:
        torch.cuda.set_rng_state_all(state['cuda_rng'])
    s = state['numpy_rng']
    np.random.set_state((s[0], np.asarray(s[1], dtype='uint32'), s[2], s[3], s[4]))

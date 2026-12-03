"""串联本地数据检查、GPU短跑、训练恢复和固定证据配对评测。

输入为少量实验选项，输出阶段清单、训练产物及可读评测。复用现有
训练组件；离线模式在加载Hub相关模块前设置，任何阶段均不下载模型。
"""

from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
import gc
import hashlib
import json
import math
import os
from pathlib import Path
import re
import traceback


@dataclass(frozen=True)
class ExperimentSettings:
    """选择已知实验配置和唯一名称；测试集仅在明确启用时执行。"""

    profile: str = 'formal'
    name: str = 'run1'
    run_probe: bool = True
    evaluate_test: bool = False
    training_epochs: float = 2.0

    def __post_init__(self):
        if self.profile != 'formal' or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,79}', self.name):
            raise ValueError('当前发布版使用formal配置；实验名只用字母、数字、点、横线或下划线。')
        if not math.isfinite(self.training_epochs) or self.training_epochs <= 0:
            raise ValueError('训练轮数必须是大于零的有限数值。')


@contextmanager
def experiment_lock(path: Path):
    """持有进程级文件锁，避免重复点击启动同一实验；进程退出自动释放。"""
    with path.open('a+b') as stream:
        if path.stat().st_size == 0:
            stream.write(b'0')
            stream.flush()
        stream.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError('同一实验正在运行，请等待该进程结束。') from None
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == 'nt':
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def release_memory() -> None:
    """在独立阶段间回收模型引用和未使用CUDA缓存，不终止其他进程。"""
    import torch
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def run_experiment(settings: ExperimentSettings, *, root: Path) -> dict:
    """从项目根运行离线实验；异常保留阶段与完整错误，旧结果不覆盖。"""
    root = Path(root).resolve()
    os.chdir(root)
    os.environ['HF_HUB_OFFLINE'] = '1'
    os.environ['TRANSFORMERS_OFFLINE'] = '1'
    from training.checkpoint import atomic_json
    from training.data import CasePackage, canonical, digest_file
    from training.runtime import RunConfig
    from training.audit import audit
    from training.prepare import validate_snapshot
    from training.preflight import preflight
    from training.finetune import run_training
    from training.evaluate import run_evaluation
    from visionscope.infrastructure.model_artifacts import adapter_manifest, model_snapshot

    output = root / 'var/runs/experiments' / (settings.profile + '-' + settings.name)
    output.mkdir(parents=True, exist_ok=True)
    with experiment_lock(output / '.running.lock'):
        state = {'status': 'checking', 'settings': asdict(settings), 'stage': 'data'}
        def stage(name, message):
            state['stage'] = name
            atomic_json(output / 'experiment.json', state)
            print('\n' + message, flush=True)
        def train_or_reuse(config, package, folder, train_split, dev_split):
            """只复用身份/代码/消息一致的成功运行，否则恢复已有检查点。"""
            manifest_path = folder / 'run_manifest.json'
            if manifest_path.exists():
                old = json.loads(manifest_path.read_text(encoding='utf-8'))
                if old['status'] == 'completed':
                    expected_code = {p.name: digest_file(p) for p in Path(__file__).parent.glob('*.py')}
                    tasks = ('generate', 'assess') if config.task_mode == 'mixed' else ('generate',)
                    selected = package.select(train_split, training=True, tasks=tasks)[0] + package.select(dev_split, training=False, tasks=tasks)[0]
                    records = [package.materialize(c) for c in selected]
                    expected_records = {r['case_id']: {'input': r['input_hash'],
                        'target': hashlib.sha256(r['answer'].encode()).hexdigest()} for r in records}
                    if (RunConfig(**old['config']) != config or old['dataset_hash'] != package.content_hash
                            or old['code_hashes'] != expected_code or old['record_hashes'] != expected_records):
                        raise ValueError('已有实验的配置、代码、数据或输入已变化，请使用新的EXPERIMENT_NAME。')
                    adapter_manifest(folder, config.model_id, config.revision)
                    print('复用已完成训练：' + str(folder), flush=True)
                    return old
                if (folder / 'latest_checkpoint.json').exists():
                    print('恢复最近提交的训练检查点。', flush=True)
                    return run_training(config, package, train_split, dev_split, folder, resume=True)
                raise ValueError('已有运行没有可恢复检查点，请保留该目录并更换EXPERIMENT_NAME。')
            return run_training(config, package, train_split, dev_split, folder)
        try:
            stage('data', '[1/5] 核对配置和数据。')
            config_path = root / 'var/config' / (settings.profile + '.json')
            if not config_path.exists():
                template = root / 'training/configs' / (settings.profile + '.example.json')
                config_path.parent.mkdir(parents=True, exist_ok=True)
                atomic_json(config_path, json.loads(template.read_text(encoding='utf-8')))
            config = RunConfig(**json.loads(config_path.read_text(encoding='utf-8')))
            data_path = root / 'data/sft'
            if not (data_path / 'sources.jsonl').is_file():
                raise ValueError('标准数据包尚未准备好：' + str(data_path))
            package = CasePackage(data_path)
            report = audit(package)
            atomic_json(output / 'data-audit.json', report)
            if not report['release_ready']:
                raise ValueError('正式数据未通过基础准入与任务覆盖检查，详情见data-audit.json。')
            manifest = json.loads((data_path / 'manifest.json').read_text(encoding='utf-8'))
            if (manifest.get('sft_training_ready') is not True
                    or manifest.get('package_hash') != package.content_hash):
                raise ValueError('当前数据修订版尚未通过实验准入，或数据已变化，请刷新数据验收报告。')
            train_split, dev_split, test_split = 'train', 'dev', 'test'
            tasks = ('generate', 'assess') if config.task_mode == 'mixed' else ('generate',)
            train_cases = package.select(train_split, training=True, tasks=tasks)[0]
            if not train_cases:
                raise ValueError('当前任务没有通过准入的训练样本。')
            # 训练循环的微批固定为1，累积完整批次后才进行一次优化器更新。
            steps = math.ceil(len(train_cases) * settings.training_epochs / config.gradient_accumulation)
            config = replace(config, max_steps=steps)
            state['training_budget'] = {
                'train_examples': len(train_cases), 'requested_epochs': settings.training_epochs,
                'micro_batch_size': 1, 'gradient_accumulation': config.gradient_accumulation,
                'optimizer_steps': steps, 'sample_draws': steps * config.gradient_accumulation,
                'effective_epochs': steps * config.gradient_accumulation / len(train_cases),
            }
            state['config'] = asdict(config)
            effective_path = output / 'config.json'
            if (effective_path.exists()
                    and json.loads(effective_path.read_text(encoding='utf-8')) != asdict(config)):
                raise ValueError('已有实验的生效配置不同，请更换EXPERIMENT_NAME以保留旧结果。')
            atomic_json(effective_path, asdict(config))
            print(f'训练样本 {len(train_cases)} 条，目标 {settings.training_epochs:g} 轮，'
                  f'梯度累积 {config.gradient_accumulation}，共 {steps} 个优化器步骤。', flush=True)
            stage('model', '[2/5] 检查手动下载的本地模型文件，不访问网络。')
            try:
                snapshot = model_snapshot(config.model_id, config.revision, Path(config.cache_dir))
                validate_snapshot(snapshot)
            except (OSError, ValueError) as error:
                raise ValueError('本地模型缓存不完整，请先手动下载匹配版本。原始原因：' + str(error)) from error
            state['config'], state['model_snapshot'] = asdict(config), str(snapshot)
            # Fresh hardware report for every launch, including resumes.
            number = 1
            while (output / f'hardware-{number}').exists():
                number += 1
            preflight(config, None, output / f'hardware-{number}', hardware_only=True,
                expected_gpu='RTX PRO 5000', minimum_free_gib=24.)
            if settings.run_probe:
                stage('probe', '[3/5] 两步短跑，检查训练、保存及开发集损失。')
                probe = replace(config, max_steps=2, gradient_accumulation=1, eval_steps=1, checkpoint_steps=1)
                train_or_reuse(probe, package, output / 'probe', train_split, dev_split)
                release_memory()
            stage('training', '[4/5] 执行训练；开发集损失用于选择最佳适配器。')
            train_or_reuse(config, package, output / 'training', train_split, dev_split)
            release_memory()
            stage('evaluation', '[5/5] 重新加载适配器，对比原模型与微调模型。')
            number = 1
            while (output / f'evaluation-{number}').exists():
                number += 1
            evaluated = output / f'evaluation-{number}'
            run_evaluation(config, package, dev_split, evaluated / 'dev', adapter_run=output / 'training')
            release_memory()
            if settings.evaluate_test:
                run_evaluation(config, package, test_split, evaluated / 'test', adapter_run=output / 'training')
                release_memory()
            state.update(status='completed', output=str(output), answers=str(evaluated / 'dev/answers.md'),
                test_answers=str(evaluated / 'test/answers.md') if settings.evaluate_test else None,
                test_evaluated=settings.evaluate_test, evaluation=str(evaluated))
            atomic_json(output / 'experiment.json', state)
            (output / 'error.txt').unlink(missing_ok=True)
            return state
        except BaseException as error:
            state.update(status='interrupted' if isinstance(error, KeyboardInterrupt) else 'failed',
                         error_type=type(error).__name__, error=str(error))
            atomic_json(output / 'experiment.json', state)
            (output / 'error.txt').write_text(traceback.format_exc(), encoding='utf-8')
            raise

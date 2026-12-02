"""独立SFT及评测共用的固定基座、processor与语言侧LoRA配置。

输入为显式JSON配置，输出本地模型和可复现身份；默认不下载权重。
模型加载与检索服务无关，适配器可按配置面向generate或assess/generate混合任务。
"""

from dataclasses import asdict, dataclass
from importlib.metadata import version
from pathlib import Path
import re


@dataclass(frozen=True)
class RunConfig:
    """单卡、微批1的实验配置；训练步数指优化器更新次数。"""

    model_id: str
    revision: str
    device: str = 'cuda'
    cache_dir: str = 'var/cache/huggingface'
    max_length: int = 4096
    output_reserve: int = 512
    min_pixels: int = 4096
    max_pixels: int = 262144
    max_images: int = 2
    seed: int = 42
    max_steps: int = 20
    gradient_accumulation: int = 4
    eval_steps: int = 5
    learning_rate: float = 0.0001
    lora_rank: int = 8
    lora_alpha: int = 16
    gradient_checkpointing: bool = True
    task_mode: str = 'generate'
    checkpoint_steps: int = 25

    def __post_init__(self):
        """拒绝浮动版本、未知模型族及不合理预算；大基座适配需另行确认。"""
        if (not self.model_id.startswith('Qwen/Qwen3-VL-')
                or not re.fullmatch(r'[a-f0-9]{40}', self.revision)
                or self.device not in {'cpu', 'cuda'} or self.task_mode not in {'generate', 'mixed'}):
            raise ValueError('A pinned Qwen3-VL model and cpu/cuda device are required')
        values = (self.max_length, self.output_reserve, self.min_pixels, self.max_pixels,
            self.max_images, self.max_steps, self.gradient_accumulation, self.eval_steps,
            self.lora_rank, self.lora_alpha, self.checkpoint_steps)
        if (any(type(v) is not int or v < 1 for v in values)
                or self.max_length <= self.output_reserve or self.min_pixels > self.max_pixels
                or not 0 < self.learning_rate <= 0.01):
            raise ValueError('Invalid training resources or optimization configuration')


def environment() -> dict:
    """记录实际依赖版本，避免把CPU安装当作CUDA环境。"""
    import torch
    result = {name: version(name) for name in ('torch', 'transformers', 'peft', 'accelerate',
        'numpy', 'safetensors', 'tokenizers', 'huggingface-hub', 'Pillow')}
    import platform
    import subprocess
    result.update(python=platform.python_version(), platform=platform.platform(),
                  cuda_available=torch.cuda.is_available(), cuda_version=torch.version.cuda)
    if torch.cuda.is_available():
        free, total = torch.cuda.mem_get_info()
        result.update(gpu=torch.cuda.get_device_name(), gpu_total_bytes=total, gpu_free_bytes=free,
                      capability=list(torch.cuda.get_device_capability()), compiled_arches=torch.cuda.get_arch_list())
        try:
            result['nvidia_smi'] = subprocess.run(['nvidia-smi', '--query-gpu=name,driver_version,memory.total,memory.free',
                '--format=csv,noheader'], capture_output=True, text=True, timeout=10, check=True).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            result['nvidia_smi'] = None
    return result


def load_components(config: RunConfig, *, allow_downloads: bool = False):
    """加载同提交的Qwen3-VL和processor；精度按设备选择，图像预算固定。"""
    import torch
    from transformers import AutoProcessor, Qwen3VLForConditionalGeneration
    from visionscope.infrastructure.model_artifacts import model_snapshot
    if config.device == 'cuda' and not torch.cuda.is_available():
        raise ValueError('CUDA is required by this run configuration')
    dtype = torch.float32 if config.device == 'cpu' else (
        torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16)
    # Resolve exactly one immutable snapshot first; nested processor probes cannot
    # fall back to main or to an unrelated global Hub cache.
    snapshot = model_snapshot(config.model_id, config.revision, Path(config.cache_dir), local_only=not allow_downloads)
    kwargs = dict(local_files_only=True, trust_remote_code=False)
    processor = AutoProcessor.from_pretrained(snapshot, **kwargs,
        min_pixels=config.min_pixels, max_pixels=config.max_pixels)
    model = Qwen3VLForConditionalGeneration.from_pretrained(snapshot, **kwargs,
        dtype=dtype, attn_implementation='sdpa').to(config.device)
    return model, processor


def attach_lora(model, config: RunConfig):
    """仅语言层q/v投影注入LoRA；精确模块路径排除视觉层和连接器。"""
    from peft import LoraConfig, TaskType, get_peft_model
    targets = [name for name, module in model.named_modules()
        if re.fullmatch(r'model\.language_model\.layers\.\d+\.self_attn\.(q_proj|v_proj)', name)
        and module.__class__.__name__ == 'Linear']
    if not targets or len(targets) != 2 * model.config.text_config.num_hidden_layers:
        raise ValueError('Language LoRA targets do not match the expected Qwen3-VL structure')
    model.requires_grad_(False)
    model.config.use_cache = False
    model = get_peft_model(model, LoraConfig(task_type=TaskType.CAUSAL_LM,
        r=config.lora_rank, lora_alpha=config.lora_alpha, lora_dropout=0.0,
        target_modules=targets, bias='none'))
    if config.gradient_checkpointing:
        model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={'use_reentrant': False})
    trainable = [(name, parameter) for name, parameter in model.named_parameters() if parameter.requires_grad]
    if not trainable or any('lora_' not in name or '.language_model.' not in name for name, _ in trainable):
        raise ValueError('Unexpected trainable parameters outside language LoRA')
    return model, {'target_modules': targets, 'trainable_parameters': sum(p.numel() for _, p in trainable),
                   'total_parameters': sum(p.numel() for p in model.parameters()),
                   'config': asdict(config)}


def move_batch(batch: dict, device: str) -> dict:
    """移动实际模型输入张量，不强制改变ID、网格或像素的数据类型。"""
    return {key: value.to(device) if hasattr(value, 'to') else value for key, value in batch.items()}

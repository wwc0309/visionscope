"""固定版本Qwen3-VL的本地图文推理后端，复用现有JSON任务协议。

服务推理与CPU检索/解析设备独立配置。模型首次生成时加载，不执行
训练，不默认下载权重；使用匹配processor对真实输入计数且不截断。
"""

import hashlib
import json
from pathlib import Path
from threading import Lock
from contextlib import nullcontext

from visionscope.domain.querying import ModelReply, QueryFault
from visionscope.infrastructure.chat_model import model_messages, _TASKS


class LocalQwenJsonModel:
    """以本地Qwen3-VL实现JsonModel，输出沿现有评估/引用检查流程。"""

    def __init__(self, assets, counter, *, model_id: str, revision: str, cache_dir: Path,
                 device: str = 'cuda', local_files_only: bool = True, adapter_run: Path | None = None):
        """绑定模型/processor相同版本，设备选cpu或cuda；构造不加载权重。"""
        if (model_id != counter.model_id or revision != counter.revision
                or device not in {'cpu', 'cuda'} or not model_id.startswith('Qwen/Qwen3-VL-')):
            raise ValueError('Local Qwen3-VL and matching processor configuration are required')
        self._assets, self._counter, self._model = assets, counter, None
        self._id, self._revision, self._cache = model_id, revision, cache_dir
        self._device, self._local, self._lock = device, local_files_only, Lock()
        self._adapter_run, self._adapter_tasks = adapter_run, ()
        self._adapter_hash = None
        if adapter_run:
            from visionscope.infrastructure.model_artifacts import adapter_manifest
            manifest = adapter_manifest(adapter_run, model_id, revision)
            if counter._processor is not None:
                raise ValueError('Configure the adapter before loading the processor')
            counter.processor_options = {k: manifest['config'][k] for k in ('min_pixels', 'max_pixels')}
            counter.profile += ':pixels:' + str(manifest['config']['min_pixels']) + ':' + str(manifest['config']['max_pixels'])
            self._adapter_hash = manifest['adapter_files']['adapter_model.safetensors']
        envelope = hashlib.sha256(json.dumps(_TASKS, sort_keys=True).encode()).hexdigest()[:12]
        self.counter_profile = counter.profile + ':envelope:' + envelope

    def _messages(self, task, payload, asset_ids):
        """只读取上层已授权资产，消息内容和HTTP后端保持一致。"""
        return model_messages(task, payload, tuple(self._assets.get_path(a) for a in asset_ids), wire=False)

    def count_input(self, text, asset_ids):
        """计算公共证据外壳及图像token，具体任务生成前再检查。"""
        payload = json.dumps({'input': text}, ensure_ascii=False)
        return max(self._counter(self._messages(task, payload, asset_ids)) for task in ('assess', 'generate'))

    def _load(self):
        """加载固定Qwen3-VL权重，CUDA不可用时明确报错，不偷偷切换设备。"""
        import torch
        if self._device == 'cuda' and not torch.cuda.is_available():
            raise QueryFault('GPU_UNAVAILABLE', '本地生成配置需要可用CUDA设备。')
        if self._model is None:
            from transformers import Qwen3VLForConditionalGeneration
            dtype = (torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16) if self._device == 'cuda' else torch.float32
            from visionscope.infrastructure.model_artifacts import model_snapshot, adapter_manifest
            snapshot = model_snapshot(self._id, self._revision, self._cache, local_only=self._local)
            model = Qwen3VLForConditionalGeneration.from_pretrained(
                snapshot, local_files_only=True, trust_remote_code=False, dtype=dtype,
                attn_implementation='sdpa',
            ).to(self._device).eval()
            if self._adapter_run:
                from peft import PeftModel
                manifest = adapter_manifest(self._adapter_run, self._id, self._revision)
                self._adapter_tasks = ('generate', 'assess') if manifest['config'].get('task_mode') == 'mixed' else ('generate',)
                model = PeftModel.from_pretrained(model, self._adapter_run / 'adapter', is_trainable=False).eval()
            self._model = model
        return self._model

    def complete(self, task, payload, asset_ids, *, control, budget):
        """计账并运行一次本地生成；超限/取消/未完整结束保留明确错误。"""
        messages = self._messages(task, payload, asset_ids)
        count = self._counter(messages)
        if type(count) is not int or count < 1 or count + budget.output_reserve > budget.context_tokens:
            raise QueryFault('CONTEXT_TOO_LARGE', '本地图文输入超过完整上下文预算。')

        def generate():
            import torch
            from transformers import StoppingCriteria, StoppingCriteriaList
            if not self._lock.acquire(timeout=control.remaining()):
                raise QueryFault('QUERY_TIMEOUT', '等待本地模型达到查询时限。', retryable=True)
            try:
                control.remaining()
                model = self._load()
                processor = self._counter.load_processor()
                encoded = processor.apply_chat_template(messages, tokenize=True, return_dict=True,
                    return_tensors='pt', add_generation_prompt=True, truncation=False).to(self._device)
                actual = int(encoded['input_ids'].shape[-1])
                if actual != count or actual + budget.output_reserve > budget.context_tokens:
                    raise QueryFault('INPUT_COUNTER_INVALID', '实际本地输入与计数不一致。')
                class CheckDeadline(StoppingCriteria):
                    def __call__(self, input_ids, scores, **kwargs):
                        control.remaining()
                        return False
                if self._device == 'cuda':
                    torch.cuda.reset_peak_memory_stats()
                adapter_context = (model.disable_adapter() if self._adapter_run and task not in self._adapter_tasks
                                   else nullcontext())
                from copy import deepcopy
                generation = deepcopy(model.generation_config)
                generation.do_sample = False
                generation.temperature, generation.top_p, generation.top_k = 1., 1., 50
                with adapter_context, torch.inference_mode():
                    output = model.generate(**encoded, max_new_tokens=budget.output_reserve, generation_config=generation,
                        return_dict_in_generate=False, stopping_criteria=StoppingCriteriaList([CheckDeadline()]))
                generated = output[0, actual:]
                ends = model.generation_config.eos_token_id
                ends = {ends} if isinstance(ends, int) else set(ends or ())
                if not len(generated) or int(generated[-1]) not in ends:
                    raise QueryFault('MODEL_OUTPUT_INVALID', '本地模型未完整结束回答。')
                text = processor.decode(generated, skip_special_tokens=True)
                usage = [('prompt_tokens', actual), ('completion_tokens', len(generated)), ('total_tokens', actual + len(generated))]
                if self._device == 'cuda':
                    usage.append(('peak_cuda_bytes', torch.cuda.max_memory_allocated()))
                profile = self._id + '@' + self._revision
                if self._adapter_run and task in self._adapter_tasks:
                    profile += ':adapter:' + self._adapter_hash
                return ModelReply(text, profile, tuple(usage))
            except QueryFault:
                raise
            except (OSError, RuntimeError, ValueError):
                raise QueryFault('MODEL_UNAVAILABLE', '本地模型加载或推理失败，请检查环境、缓存与显存。') from None
            finally:
                self._lock.release()
        reply = control.call('model', 'model.' + task, generate)
        control.add_usage(reply.usage)
        return reply

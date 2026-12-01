"""提供与应用用例一致的命令行访问入口。

将命令参数转换为规范请求，并输出可读或机器可读结果。
核心建库和查询行为复用应用层，不在命令脚本另写一套流程。"""

import argparse
from contextlib import redirect_stdout
from dataclasses import asdict
from importlib.metadata import version, PackageNotFoundError
import json
import os
from pathlib import Path
import sys

from visionscope.domain.ingestion import IngestRequest
from visionscope.domain.querying import QueryRequest, QueryLimits, QueryFault
from visionscope.domain.context import EvidenceBudget
from visionscope.domain.responses import ErrorResponse


def environment_report() -> dict:
    """只检查本机依赖和CUDA，不读私有文件、不下载或加载模型。"""
    report = {'python': sys.version.split()[0], 'packages': {}, 'gpus': []}
    for name in ('torch', 'torchvision', 'transformers', 'PyMuPDF', 'paddleocr', 'jieba'):
        try:
            report['packages'][name] = version(name)
        except PackageNotFoundError:
            report['packages'][name] = None
    try:
        import torch
        report['cuda_available'], report['torch_cuda'] = torch.cuda.is_available(), torch.version.cuda
        for index in range(torch.cuda.device_count()):
            free, total = torch.cuda.mem_get_info(index)
            report['gpus'].append({'index': index, 'name': torch.cuda.get_device_name(index),
                                   'total_bytes': total, 'free_bytes': free})
    except ImportError:
        report['cuda_available'] = False
    return report


def _parser():
    """定义本地文件、明确文档选择和诊断入口，不提供隐式全库查询。"""
    parser = argparse.ArgumentParser(prog='visionscope')
    parser.add_argument('--root', type=Path, default=Path.cwd(), help='Local workspace root')
    parser.add_argument('--allow-downloads', action='store_true', help='Explicitly permit model downloads')
    parser.add_argument('--model-revision', help='Immutable 40-character Qwen/processor commit')
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('doctor', help='Inspect dependencies and CUDA without loading weights')
    commands.add_parser('documents', help='List local documents and active builds')
    status = commands.add_parser('status'); status.add_argument('job_id')
    recover = commands.add_parser('interrupt-job', help='Mark a job interrupted only after its process stopped')
    recover.add_argument('job_id'); recover.add_argument('--confirm-stopped', action='store_true', required=True)
    for name in ('ingest', 'verify-file'):
        item = commands.add_parser(name)
        item.add_argument('file', type=Path)
        item.add_argument('--target-doc')
        item.add_argument('--expected-build')
        if name == 'verify-file':
            item.add_argument('--question', required=True)
    ask = commands.add_parser('ask')
    ask.add_argument('--question', required=True)
    ask.add_argument('--doc', action='append', default=[])
    ask.add_argument('--image', type=Path)
    ask.add_argument('--web', action='store_true')
    ask.add_argument('--public-query', action='append', default=[])
    check = commands.add_parser('model-check', help='Run one actual JSON-model call')
    check.add_argument('--image', type=Path)
    return parser


def _config(args):
    """选择小模型验证默认值，下载需显式允许，HTTP方式仍由环境指定。"""
    from visionscope.bootstrap import RuntimeConfig
    os.environ.setdefault('VISION_MODEL_BACKEND', 'local')
    os.environ.setdefault('VISION_MODEL_NAME', 'Qwen/Qwen3-VL-2B-Instruct')
    os.environ.setdefault('VISION_PROCESSOR_ID', os.environ['VISION_MODEL_NAME'])
    if args.model_revision:
        os.environ['VISION_PROCESSOR_REVISION'] = args.model_revision
    # CLI的下载授权由本次参数决定，避免遗留环境值触发大文件下载。
    os.environ['VISION_LOCAL_FILES_ONLY'] = 'false' if args.allow_downloads else 'true'
    return RuntimeConfig.from_env(args.root)


def _jobs(root):
    """仅打开登记/任务表，状态查询不需要模型配置或权重。"""
    from visionscope.infrastructure.catalog import SqliteBuildCatalog
    from visionscope.infrastructure.ingest_jobs import SqliteIngestJobs
    database = root / 'var' / 'knowledge.db'
    SqliteBuildCatalog(database)
    return SqliteIngestJobs(database)


def main(argv=None, *, runtime_factory=None) -> int:
    """执行离线用例并输出JSON；失败返回非零退出码，库日志转stderr。"""
    args = _parser().parse_args(argv)
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    try:
        with redirect_stdout(sys.stderr):
            if args.command == 'doctor':
                value = environment_report()
            elif args.command == 'documents':
                value = {'documents': _jobs(args.root).documents()}
            elif args.command == 'status':
                value = asdict(_jobs(args.root).get(args.job_id))
            elif args.command == 'interrupt-job':
                jobs = _jobs(args.root)
                jobs.finish(args.job_id, 'interrupted', 'OPERATOR_CONFIRMED_STOPPED')
                value = asdict(jobs.get(args.job_id))
            elif args.command == 'model-check':
                from visionscope.bootstrap import build_model
                from visionscope.infrastructure.storage import LocalAssetStore
                from visionscope.infrastructure.images import QueryImageStore
                from visionscope.infrastructure.chat_model import read_model_json
                from visionscope.application.control import QueryControl
                assets = LocalAssetStore(args.root / 'var' / 'assets')
                model = build_model(_config(args), assets)
                identities = ()
                if args.image:
                    images = QueryImageStore(args.root / 'var' / 'query-images.db', assets,
                                              workspace_root=args.root / 'var' / 'tmp')
                    identities = (images.register(args.image, owner_ref='local-cli').asset_id,)
                control = QueryControl(QueryLimits(model_calls=1, timeout_seconds=180))
                reply = model.complete('verify', json.dumps({'input': '核对空结论列表。', 'claims': []}, ensure_ascii=False),
                    identities, control=control, budget=EvidenceBudget(4096, 128, 1, 1))
                if read_model_json(reply) != {'supported_claim_ids': []}:
                    raise QueryFault('MODEL_VALIDATION_FAILED', '模型未通过JSON协议检查。')
                value = {'status': 'ok', 'model': reply.model_profile, 'usage': dict(reply.usage),
                         'image_count': len(identities), 'check': 'JSON interface; task quality requires document queries'}
            else:
                from visionscope.bootstrap import build_runtime
                runtime = (runtime_factory or build_runtime)(_config(args))
                scope = tuple(item['doc_id'] for item in runtime.ingest.jobs.documents())
                if args.command in {'ingest', 'verify-file'}:
                    built = runtime.ingest.run(IngestRequest(args.file, args.target_doc, args.expected_build), access_scope=scope)
                    value = asdict(built)
                    if args.command == 'verify-file' and built.status == 'published':
                        answered = runtime.query.run(QueryRequest(args.question, (built.doc_id,)),
                            access_scope=(built.doc_id,), owner_ref='local-cli')
                        value = {'ingest': asdict(built), 'query': asdict(answered)}
                        if isinstance(answered.response, ErrorResponse):
                            value['status'] = 'failed'
                else:
                    image_id = runtime.images.register(args.image, owner_ref='local-cli').image_id if args.image else None
                    result = runtime.query.run(QueryRequest(args.question, tuple(args.doc),
                        'web_allowed' if args.web else 'local_only', image_id, tuple(args.public_query)),
                        access_scope=scope, owner_ref='local-cli')
                    value = asdict(result)
                    if isinstance(result.response, ErrorResponse):
                        value['status'] = 'failed'
        print(json.dumps(value, ensure_ascii=False))
        return 1 if value.get('status') in {'failed', 'interrupted'} else 0
    except (ValueError, OSError, RuntimeError, KeyError) as error:
        print(json.dumps({'status': 'failed', 'error_code': error.code if isinstance(error, QueryFault)
                          else type(error).__name__}, ensure_ascii=False))
        return 1
    except KeyboardInterrupt:
        print(json.dumps({'status': 'interrupted'}))
        return 130


if __name__ == '__main__':
    raise SystemExit(main())

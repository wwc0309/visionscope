"""根据运行配置装配业务组件与外部适配器。

为API、CLI和离线入口提供共享的应用实例及资源生命周期管理。
业务流程通过依赖注入使用能力，不在各模块分散创建外部连接。"""

from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
import os
import hashlib
import json
from importlib.metadata import version

from visionscope.answering.context import EvidencePreparer
from visionscope.application.query_workflow import QueryWorkflow
from visionscope.application.sources import SourceService
from visionscope.application.ingest_workflow import IngestWorkflow
from visionscope.domain.context import EvidenceBudget
from visionscope.domain.querying import QueryLimits
from visionscope.infrastructure.catalog import SqliteBuildCatalog
from visionscope.infrastructure.chat_model import ChatCompletionsModel, ProcessorInputCounter
from visionscope.infrastructure.http import PublicPageFetcher
from visionscope.infrastructure.images import ImagePagePreparer, SourcePagePreparer, QueryImageStore
from visionscope.infrastructure.index_store import SqliteBuildIndexStore
from visionscope.infrastructure.keywords import JiebaKeywordAnalyzer
from visionscope.infrastructure.models import BgeTextEncoder, ChineseClipEncoder
from visionscope.infrastructure.ocr import PaddleRegionOCR
from visionscope.infrastructure.parsers import PdfTextReader, PaddleLayoutDetector, crop_page_region
from visionscope.infrastructure.prepared_store import SqlitePreparedStore
from visionscope.infrastructure.publication import SqlitePublicationStore
from visionscope.infrastructure.query_artifacts import QueryArtifactStore
from visionscope.infrastructure.reranker import BgeTextReranker
from visionscope.infrastructure.search_provider import TavilySearchProvider
from visionscope.infrastructure.storage import LocalAssetStore
from visionscope.infrastructure.ingest_jobs import SqliteIngestJobs
from visionscope.infrastructure.local_model import LocalQwenJsonModel
from visionscope.infrastructure.table_parser import NativePdfTableReader
from visionscope.infrastructure.visual_table_parser import PaddleTableStructureReader
from visionscope.ingestion.document_preparer import DocumentPreparer
from visionscope.ingestion.preparer import PdfPagePreparer
from visionscope.knowledge.builds import BuildManager
from visionscope.knowledge.encoding import DocumentEncoder
from visionscope.knowledge.snapshots import SnapshotReader
from visionscope.retrieval.expansion import EvidenceExpander
from visionscope.retrieval.hybrid import HybridRetriever
from visionscope.retrieval.ranking import CandidateRanker
from visionscope.tools.tables.calculator import TableCalculator
from visionscope.tools.web.search import WebSearchTool


@dataclass(frozen=True)
class RuntimeConfig:
    """运行配置；生成服务与本地计数processor必须使用相同模型/预处理。"""

    root: Path
    model_base_url: str
    model_name: str
    processor_id: str
    processor_revision: str
    model_api_key: str = field(default='', repr=False)
    tavily_api_key: str = field(default='', repr=False)
    local_files_only: bool = True
    device: str = 'cpu'
    limits: QueryLimits = QueryLimits()
    budget: EvidenceBudget = EvidenceBudget()
    model_backend: str = 'http'
    generation_device: str = 'cuda'
    adapter_run: Path | None = None

    @classmethod
    def from_env(cls, root: Path):
        """从环境读取显式模型/processor配置，不自动加载或提交.env文件。"""
        backend = os.environ.get('VISION_MODEL_BACKEND', 'http')
        if backend not in {'http', 'local'}:
            raise ValueError('VISION_MODEL_BACKEND must be http or local')
        required = ('VISION_MODEL_NAME', 'VISION_PROCESSOR_ID', 'VISION_PROCESSOR_REVISION')
        if any(not os.environ.get(key, '').strip() for key in required):
            raise ValueError('Model endpoint and fixed processor configuration are required')
        if backend == 'http' and not os.environ.get('VISION_MODEL_BASE_URL', '').strip():
            raise ValueError('An HTTP model base URL is required')
        local = os.environ.get('VISION_LOCAL_FILES_ONLY', 'true').lower()
        if local not in {'true', 'false'}:
            raise ValueError('VISION_LOCAL_FILES_ONLY must be true or false')
        return cls(root, os.environ.get('VISION_MODEL_BASE_URL', ''), *(os.environ[key] for key in required),
            model_api_key=os.environ.get('VISION_MODEL_API_KEY', ''),
            tavily_api_key=os.environ.get('TAVILY_API_KEY', ''), local_files_only=local == 'true',
            device=os.environ.get('VISION_DEVICE', 'cpu'), model_backend=backend,
            generation_device=os.environ.get('VISION_GENERATION_DEVICE', 'cuda'),
            adapter_run=Path(os.environ['VISION_ADAPTER_RUN']).resolve() if os.environ.get('VISION_ADAPTER_RUN') else None)


@dataclass(frozen=True)
class Runtime:
    """共享组件入口，API/CLI可复用同一实例，离线构建沿同一规范材料。"""

    query: QueryWorkflow
    builds: BuildManager
    preparer: DocumentPreparer
    encoder: DocumentEncoder
    images: QueryImageStore
    sources: SourceService
    assets: LocalAssetStore
    ingest: IngestWorkflow
    model: object


def build_model(config: RuntimeConfig, assets):
    """独立装配生成后端，模型检查无需先初始化OCR或检索权重。"""
    cache = Path(config.root).absolute() / 'var' / 'cache' / 'huggingface'
    counter = ProcessorInputCounter(config.processor_id, config.processor_revision,
                                    local_files_only=config.local_files_only, cache_dir=cache)
    if config.model_backend == 'local':
        return LocalQwenJsonModel(assets, counter, model_id=config.model_name,
            revision=config.processor_revision, cache_dir=cache, device=config.generation_device,
            local_files_only=config.local_files_only, adapter_run=config.adapter_run)
    if config.model_backend == 'http':
        if config.adapter_run:
            raise ValueError('VISION_ADAPTER_RUN is only supported by the local backend')
        return ChatCompletionsModel(base_url=config.model_base_url, model=config.model_name,
            api_key=config.model_api_key, assets=assets, counter=counter, counter_profile=counter.profile)
    raise ValueError('Unknown generation backend')


def build_runtime(config: RuntimeConfig) -> Runtime:
    """建立真实存储/模型适配与业务接线，模型权重按各适配器首次使用加载。

    输入为可信服务配置，返回可执行的查询及建库组件。创建数据库和
    本地目录，不执行查询、上传、下载完整权重或发起付费模型请求。
    """
    root = Path(config.root).absolute()
    var, temporary = root / 'var', root / 'var' / 'tmp'
    temporary.mkdir(parents=True, exist_ok=True)
    if config.local_files_only:
        os.environ.setdefault('PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK', 'True')
    os.environ.setdefault('PADDLE_PDX_CACHE_HOME', str(var / 'cache' / 'paddlex'))
    assets = LocalAssetStore(var / 'assets')
    database = var / 'knowledge.db'
    catalog = SqliteBuildCatalog(database)
    prepared = SqlitePreparedStore(database)
    analyzer = JiebaKeywordAnalyzer(cache_dir=var / 'cache' / 'jieba')
    indexes = SqliteBuildIndexStore(database, analyzer)
    publications = SqlitePublicationStore(database, assets, analyzer)
    reader = SnapshotReader(publications, prepared, indexes, assets)
    images = QueryImageStore(var / 'query-images.db', assets, workspace_root=temporary)
    cache = var / 'cache' / 'huggingface'
    text = BgeTextEncoder(cache_dir=cache, device=config.device, local_files_only=config.local_files_only)
    vision = ChineseClipEncoder(assets, cache_dir=cache, device=config.device, local_files_only=config.local_files_only)
    model = build_model(config, assets)
    web = (WebSearchTool(TavilySearchProvider(config.tavily_api_key), PublicPageFetcher())
           if config.tavily_api_key else None)
    query = QueryWorkflow(reader=reader, retriever=HybridRetriever(reader, text, vision),
        ranker=CandidateRanker(BgeTextReranker(cache_dir=cache, device=config.device,
                                             local_files_only=config.local_files_only)),
        expander=EvidenceExpander(reader), calculator=TableCalculator(reader),
        preparer=EvidencePreparer(reader, count_input=model.count_input, counter_profile=model.counter_profile),
        model=model, images=images, web=web, artifacts=QueryArtifactStore(var / 'queries'),
        limits=config.limits, budget=config.budget)
    pages = SourcePagePreparer(PdfPagePreparer(PdfTextReader(assets, workspace_root=temporary)),
                               ImagePagePreparer(assets, workspace_root=temporary))
    document_preparer = DocumentPreparer(pages, PaddleLayoutDetector(assets, workspace_root=temporary,
        device=config.device), cropper=partial(crop_page_region, assets=assets, workspace_root=temporary),
        assets=assets, ocr=PaddleRegionOCR(assets, workspace_root=temporary, device=config.device),
        native_tables=NativePdfTableReader(assets),
        visual_tables=PaddleTableStructureReader(assets, workspace_root=temporary, device=config.device),
        count_tokens=text.count_tokens, tokenizer_profile=text.tokenizer_profile)
    # Runtime ingestion uses the same 100 MB source limit as the HTTP and web entrypoints.
    builds = BuildManager(assets, catalog, max_source_bytes=100_000_000,
                          prepared_store=prepared, index_store=indexes, publication_store=publications)
    encoder = DocumentEncoder(text, vision)
    def profile(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
    parser_profile = 'prepare:v2:' + profile({'tokenizer': text.tokenizer_profile,
        'pymupdf': version('PyMuPDF'), 'paddleocr': version('paddleocr'), 'paddlex': version('paddlex'),
        'layout': 'PP-DocLayout-S', 'ocr': 'PP-OCRv5_mobile', 'table': 'SLANet_plus',
        'max_tokens': 480, 'overlap': 60, 'table_rows': 20})
    index_profile = 'index:v1:' + profile({'text': text.space.space_id, 'vision': vision.space.space_id,
                                          'keywords': analyzer.profile})
    ingest = IngestWorkflow(builds, document_preparer, encoder, indexes, SqliteIngestJobs(database),
                            parser_profile=parser_profile, index_profile=index_profile)
    return Runtime(query, builds, document_preparer, encoder, images,
        SourceService(reader, prepared, images, assets), assets, ingest, model)

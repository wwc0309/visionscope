"""Shared deterministic fixtures for VisionScope tests without GPU or remote model weights."""

from __future__ import annotations

from functools import partial
import hashlib
import json
import math
from pathlib import Path

from PIL import Image, ImageDraw
import pymupdf

from visionscope.answering.context import EvidencePreparer
from visionscope.application.ingest_workflow import IngestWorkflow
from visionscope.application.query_workflow import QueryWorkflow
from visionscope.application.sources import SourceService
from visionscope.bootstrap import Runtime
from visionscope.domain.context import EvidenceBudget
from visionscope.domain.documents import LayoutRegion
from visionscope.domain.embeddings import EncodingBatch, EncodingSpace
from visionscope.domain.querying import ModelReply, QueryLimits
from visionscope.domain.retrieval import RerankBatch
from visionscope.infrastructure.catalog import SqliteBuildCatalog
from visionscope.infrastructure.images import ImagePagePreparer, QueryImageStore, SourcePagePreparer
from visionscope.infrastructure.index_store import SqliteBuildIndexStore
from visionscope.infrastructure.ingest_jobs import SqliteIngestJobs
from visionscope.infrastructure.keywords import JiebaKeywordAnalyzer
from visionscope.infrastructure.parsers import PdfTextReader, crop_page_region
from visionscope.infrastructure.prepared_store import SqlitePreparedStore
from visionscope.infrastructure.publication import SqlitePublicationStore
from visionscope.infrastructure.query_artifacts import QueryArtifactStore
from visionscope.infrastructure.storage import LocalAssetStore
from visionscope.infrastructure.table_parser import NativePdfTableReader
from visionscope.ingestion.document_preparer import DocumentPreparer
from visionscope.ingestion.preparer import PdfPagePreparer
from visionscope.knowledge.builds import BuildManager
from visionscope.knowledge.encoding import DocumentEncoder
from visionscope.knowledge.snapshots import SnapshotReader
from visionscope.retrieval.expansion import EvidenceExpander
from visionscope.retrieval.hybrid import HybridRetriever
from visionscope.retrieval.ranking import CandidateRanker
from visionscope.tools.tables.calculator import TableCalculator


def make_sample_pdf(
    path: Path,
    *,
    alpha_weight: str = "1.5",
    extra_prose: str = "额定温度为 25 摄氏度，适用环境为通风干燥室内。",
) -> None:
    """Create a deterministic 2-page PDF with prose and a native bordered table."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((60, 60), "设备规格说明书", fontsize=16, fontname="china-s")
    page.insert_text(
        (60, 95),
        f"本页包含两款设备的重量和额定功率参数对比。{extra_prose}",
        fontsize=11,
        fontname="china-s",
    )
    x0, y0, x1, y1 = 60, 140, 500, 260
    cols = [60, 200, 350, 500]
    rows = [140, 180, 220, 260]
    shape = page.new_shape()
    for y in rows:
        shape.draw_line((x0, y), (x1, y))
    for x in cols:
        shape.draw_line((x, y0), (x, y1))
    shape.finish(width=1)
    shape.commit()
    cells = [
        ["型号", "重量(kg)", "功率(W)"],
        ["Alpha", alpha_weight, "500"],
        ["Beta", "2.0", "800"],
    ]
    for r_idx, row in enumerate(cells):
        for c_idx, val in enumerate(row):
            fname = "china-s" if any(ord(ch) > 127 for ch in val) else "helv"
            page.insert_text((cols[c_idx] + 10, rows[r_idx] + 25), val, fontsize=11, fontname=fname)
    page2 = doc.new_page(width=595, height=842)
    page2.insert_text((60, 60), "安全使用说明", fontsize=16, fontname="china-s")
    page2.insert_text((60, 95), "请在通风干燥环境下运行设备，避免高温高湿。", fontsize=11, fontname="china-s")
    doc.save(path)
    doc.close()


def make_sample_png(path: Path) -> None:
    """Create a small deterministic RGB PNG fixture."""
    img = Image.new("RGB", (400, 200), (245, 250, 248))
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, 380, 180], outline=(8, 127, 115), width=3)
    draw.text((40, 80), "Device Alpha Photo", fill=(24, 43, 42))
    img.save(path, format="PNG")


class StubTextEncoder:
    max_tokens = 480
    tokenizer_profile = "stub-tok-v1"
    space = EncodingSpace("space-text-v1", "stub/bge", "0" * 40, 4, True, "stub")

    def count_tokens(self, text: str) -> int:
        return max(1, len(text) // 2)

    def _vec(self, seed: str) -> tuple[float, ...]:
        digest = hashlib.sha256(seed.encode("utf-8")).digest()
        raw = [1.0 + digest[i] / 255.0 for i in range(4)]
        norm = math.sqrt(sum(x * x for x in raw))
        return tuple(x / norm for x in raw)

    def encode_texts(self, texts):
        vecs = tuple(self._vec(t) for t in texts)
        counts = tuple(self.count_tokens(t) for t in texts)
        return EncodingBatch(self.space, "text", vecs, counts)


class StubVisionEncoder:
    space = EncodingSpace("space-clip-v1", "stub/clip", "1" * 40, 4, True, "stub")

    def _vec(self, seed: str) -> tuple[float, ...]:
        digest = hashlib.sha256(seed.encode("utf-8")).digest()
        raw = [1.0 + digest[i] / 255.0 for i in range(4)]
        norm = math.sqrt(sum(x * x for x in raw))
        return tuple(x / norm for x in raw)

    def encode_texts(self, texts):
        return EncodingBatch(
            self.space,
            "text",
            tuple(self._vec(t) for t in texts),
            tuple(max(1, len(t) // 2) for t in texts),
        )

    def encode_images(self, asset_ids):
        return EncodingBatch(self.space, "image", tuple(self._vec(a) for a in asset_ids), ())


class StubLayoutDetector:
    def detect(self, page):
        if page.text_blocks:
            if page.page_number == 1:
                return (
                    LayoutRegion(0, "title", "doc_title", (50, 40, 500, 80), (50 / 595, 40 / 842, 500 / 595, 80 / 842), 0.98),
                    LayoutRegion(1, "text", "text", (50, 82, 520, 125), (50 / 595, 82 / 842, 520 / 595, 125 / 842), 0.96),
                    LayoutRegion(2, "table", "table", (50, 130, 520, 270), (50 / 595, 130 / 842, 520 / 595, 270 / 842), 0.95),
                )
            return (LayoutRegion(0, "text", "text", (50, 40, 520, 150), (50 / 595, 40 / 842, 520 / 595, 150 / 842), 0.95),)
        return (
            LayoutRegion(
                0,
                "figure",
                "figure",
                (10, 10, page.image_width - 10, page.image_height - 10),
                (
                    10 / page.image_width,
                    10 / page.image_height,
                    (page.image_width - 10) / page.image_width,
                    (page.image_height - 10) / page.image_height,
                ),
                0.9,
            ),
        )


class StubReranker:
    def score(self, question, passages):
        scores = tuple(float(len(set(question) & set(p))) for p in passages)
        counts = tuple(max(2, (len(question) + len(p)) // 2) for p in passages)
        statuses = tuple("scored" for _ in passages)
        return RerankBatch("stub-rerank", scores, counts, statuses)


class StubModel:
    counter_profile = "stub-counter-v1"

    def count_input(self, text: str, asset_ids) -> int:
        return max(10, len(text) // 4 + 100 * len(asset_ids))

    def complete(self, task: str, payload: str, asset_ids, *, control, budget):
        data = json.loads(payload)
        if task == "plan":
            return ModelReply(json.dumps(data["schema_example"], ensure_ascii=False), "stub-model")
        if task == "assess":
            targets = data.get("targets") or ["question"]
            raw_input = data["input"]
            mat = json.loads(raw_input.split("\n", 1)[1])
            ev_groups = mat["evidence"]
            ev_imgs = mat["images"]
            q = mat["question"]

            def build_finding(target: str):
                if "冲突" in q and ev_groups:
                    eid = ev_groups[0]["evidence_id"]
                    quote = ev_groups[0]["text"][:20]
                    return {
                        "target": target,
                        "status": "conflict",
                        "evidence_ids": [eid],
                        "quotes": [{"evidence_id": eid, "quote": quote}],
                        "missing": [],
                    }
                if "不存在" in q:
                    return {"target": target, "status": "missing", "evidence_ids": [], "quotes": [], "missing": []}
                if "部分" in q and ev_groups:
                    eid = ev_groups[0]["evidence_id"]
                    quote = ev_groups[0]["text"][:20]
                    return {
                        "target": target,
                        "status": "partial",
                        "evidence_ids": [eid],
                        "quotes": [{"evidence_id": eid, "quote": quote}],
                        "missing": ["保修期说明"] if target == "question" else [],
                    }
                if ev_groups:
                    eid = ev_groups[0]["evidence_id"]
                    quote = ev_groups[0]["text"][:30]
                    return {
                        "target": target,
                        "status": "supported",
                        "evidence_ids": [eid],
                        "quotes": [{"evidence_id": eid, "quote": quote}],
                        "missing": [],
                    }
                if ev_imgs:
                    iid = ev_imgs[0]["evidence_id"]
                    return {
                        "target": target,
                        "status": "supported",
                        "evidence_ids": [iid],
                        "quotes": [{"evidence_id": iid, "quote": ""}],
                        "missing": [],
                    }
                return {"target": target, "status": "missing", "evidence_ids": [], "quotes": [], "missing": []}

            ans = {"findings": [build_finding(t) for t in targets]}
            return ModelReply(json.dumps(ans, ensure_ascii=False), "stub-model")
        if task == "generate":
            claims = []
            for f in data["allowed_findings"]:
                eids = f["evidence_ids"][:1]
                qtext = f["quotes"][0]["quote"] if f["quotes"] and f["quotes"][0]["quote"] else "附图/页面展示了相关设备信息。"
                claims.append({"target": f["target"], "text": f"根据材料：{qtext}", "evidence_ids": eids})
            return ModelReply(json.dumps({"claims": claims}, ensure_ascii=False), "stub-model")
        if task == "verify":
            ids = [c["claim_id"] for c in data["claims"]]
            return ModelReply(json.dumps({"supported_claim_ids": ids}, ensure_ascii=False), "stub-model")
        raise ValueError(f"Unexpected task {task}")


def build_test_runtime(
    temp_dir: Path,
    *,
    model=None,
    web=None,
    limits: QueryLimits | None = None,
) -> tuple[Runtime, object]:
    """Assemble a full workspace Runtime backed by real SQLite/PyMuPDF/Jieba and deterministic stubs."""
    var = temp_dir / "var"
    tmp = var / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    assets = LocalAssetStore(var / "assets")
    db = var / "knowledge.db"
    catalog = SqliteBuildCatalog(db)
    prepared = SqlitePreparedStore(db)
    analyzer = JiebaKeywordAnalyzer(cache_dir=var / "cache" / "jieba")
    indexes = SqliteBuildIndexStore(db, analyzer)
    publications = SqlitePublicationStore(db, assets, analyzer)
    reader = SnapshotReader(publications, prepared, indexes, assets)
    images = QueryImageStore(var / "query-images.db", assets, workspace_root=tmp)
    text_enc = StubTextEncoder()
    vis_enc = StubVisionEncoder()
    active_model = model or StubModel()
    query = QueryWorkflow(
        reader=reader,
        retriever=HybridRetriever(reader, text_enc, vis_enc),
        ranker=CandidateRanker(StubReranker()),
        expander=EvidenceExpander(reader),
        calculator=TableCalculator(reader),
        preparer=EvidencePreparer(reader, count_input=active_model.count_input, counter_profile=active_model.counter_profile),
        model=active_model,
        images=images,
        web=web,
        artifacts=QueryArtifactStore(var / "queries"),
        limits=limits or QueryLimits(),
        budget=EvidenceBudget(),
    )
    pages = SourcePagePreparer(
        PdfPagePreparer(PdfTextReader(assets, workspace_root=tmp)),
        ImagePagePreparer(assets, workspace_root=tmp),
    )
    preparer = DocumentPreparer(
        pages,
        StubLayoutDetector(),
        cropper=partial(crop_page_region, assets=assets, workspace_root=tmp),
        assets=assets,
        ocr=None,
        native_tables=NativePdfTableReader(assets),
        visual_tables=None,
        count_tokens=text_enc.count_tokens,
        tokenizer_profile=text_enc.tokenizer_profile,
    )
    builds = BuildManager(
        assets,
        catalog,
        max_source_bytes=100_000_000,
        prepared_store=prepared,
        index_store=indexes,
        publication_store=publications,
    )
    ingest = IngestWorkflow(
        builds,
        preparer,
        DocumentEncoder(text_enc, vis_enc),
        indexes,
        SqliteIngestJobs(db),
        parser_profile="stub-parse-v1",
        index_profile="stub-index-v1",
    )
    runtime = Runtime(
        query,
        builds,
        preparer,
        DocumentEncoder(text_enc, vis_enc),
        images,
        SourceService(reader, prepared, images, assets),
        assets,
        ingest,
        active_model,
    )
    return runtime, active_model

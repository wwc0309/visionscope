"""Unit tests covering planning rules, evidence policy unblocking, budgets, web supplement, and offline env."""

from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from visionscope.answering.planning import RuleQueryPlanner
from visionscope.application.query_workflow import QueryWorkflow
from visionscope.bootstrap import RuntimeConfig, build_runtime
from visionscope.domain.context import EvidenceBudget
from visionscope.domain.evidence import WebSourceRef
from visionscope.domain.ingestion import IngestRequest
from visionscope.domain.querying import ModelReply, QueryLimits, QueryRequest
from visionscope.domain.web import WebEvidence, WebResult

from tests._helpers import build_test_runtime, make_sample_pdf


class TestPlanningAndPolicy(unittest.TestCase):
    def test_rule_planner_handles_trailing_prefix_and_relative_periods(self) -> None:
        planner = RuleQueryPlanner()

        trailing = planner.plan("Alpha2024年的营业收入比Alpha2023年增长了百分之几？", source_mode="local_only")
        self.assertEqual(trailing.status, "ready")
        self.assertEqual(trailing.operations[0].operation, "growth_rate")
        self.assertEqual([req.period.text for req in trailing.requirements if req.period], ["2024年", "2023年"])

        prefix = planner.plan("2024年Alpha的营业收入比2023年Beta增长了百分之几？", source_mode="local_only")
        self.assertEqual(prefix.status, "ready")
        self.assertEqual(prefix.operations[0].operation, "growth_rate")
        self.assertEqual([req.subject.text for req in prefix.requirements], ["Alpha", "Beta"])
        self.assertEqual([req.period.text for req in prefix.requirements if req.period], ["2024年", "2023年"])

        for rel_q in (
            "去年Alpha的营业收入比前年增长多少？",
            "本年度Alpha的营业收入比上年度增长多少？",
        ):
            rel_plan = planner.plan(rel_q, source_mode="local_only")
            self.assertEqual(rel_plan.status, "needs_clarification", rel_q)

    def test_prose_lookup_unblocked_when_table_present_without_metric(self) -> None:
        class LookupVerifyModel:
            counter_profile = "stub-counter-v1"

            def count_input(self, text: str, asset_ids) -> int:
                return max(10, len(text) // 4 + 100 * len(asset_ids))

            def complete(self, task: str, payload: str, asset_ids, *, control, budget):
                data = json.loads(payload)
                if task == "plan":
                    return ModelReply(json.dumps(data["schema_example"], ensure_ascii=False), "stub-model")
                if task == "assess":
                    mat = json.loads(data["input"].split("\n", 1)[1])
                    ev_groups = mat["evidence"]
                    for grp in ev_groups:
                        if "25 摄氏度" in grp["text"]:
                            eid = grp["evidence_id"]
                            return ModelReply(
                                json.dumps({
                                    "findings": [{
                                        "target": "operation_0",
                                        "status": "supported",
                                        "evidence_ids": [eid],
                                        "quotes": [{"evidence_id": eid, "quote": "额定温度为 25 摄氏度"}],
                                        "missing": [],
                                    }]
                                }, ensure_ascii=False),
                                "stub-model",
                            )
                    return ModelReply(
                        json.dumps({"findings": [{"target": "operation_0", "status": "missing", "evidence_ids": [], "quotes": [], "missing": []}]}),
                        "stub-model",
                    )
                if task == "generate":
                    f = data["allowed_findings"][0]
                    return ModelReply(
                        json.dumps({
                            "claims": [{"target": f["target"], "text": "Alpha的额定温度为25摄氏度。", "evidence_ids": f["evidence_ids"][:1]}]
                        }, ensure_ascii=False),
                        "stub-model",
                    )
                if task == "verify":
                    return ModelReply(json.dumps({"supported_claim_ids": [c["claim_id"] for c in data["claims"]]}), "stub-model")
                raise AssertionError(task)

        with TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            pdf_path = tmp / "spec.pdf"
            make_sample_pdf(pdf_path)
            runtime, _ = build_test_runtime(tmp, model=LookupVerifyModel())
            up = runtime.ingest.run(IngestRequest(pdf_path))
            res = runtime.query.run(
                QueryRequest("Alpha的温度是多少？", (up.doc_id,), "local_only"),
                access_scope=(up.doc_id,),
            )
            self.assertEqual(res.response.answer_status, "sufficient", res.response)
            self.assertIn("25摄氏度", res.response.answer)

    def test_default_model_calls_allows_plan_supplement_and_verify(self) -> None:
        self.assertEqual(QueryLimits().model_calls, 6)
        calls: list[str] = []

        class PlanAssessModel:
            counter_profile = "stub-counter-v1"

            def __init__(self) -> None:
                self.assess_count = 0

            def count_input(self, text: str, asset_ids) -> int:
                return 200

            def complete(self, task: str, payload: str, asset_ids, *, control, budget):
                calls.append(task)
                data = json.loads(payload)
                if task == "plan":
                    q = data["question"]
                    idx = q.index("Alpha")
                    m_idx = q.index("备注")
                    return ModelReply(
                        json.dumps({
                            "question": q,
                            "source_mode": "local_only",
                            "requirements": [{
                                "requirement_id": "requirement_1",
                                "subject": {"text": "Alpha", "start": idx, "end": idx + 5},
                                "metric": {"text": "备注", "start": m_idx, "end": m_idx + 2},
                                "canonical_metric": "备注",
                                "period": None,
                                "requested_unit": None,
                            }],
                            "operations": [{
                                "operation": "lookup",
                                "operand_ids": ["requirement_1"],
                                "collection_scope": "selected",
                                "result_unit": None,
                            }],
                            "status": "ready",
                            "issues": [],
                            "planner_profile": "llm-v1",
                        }, ensure_ascii=False),
                        "stub-model",
                    )
                if task == "assess":
                    self.assess_count += 1
                    mat = json.loads(data["input"].split("\n", 1)[1])
                    ev_groups = mat["evidence"]
                    if self.assess_count == 1 or not ev_groups:
                        return ModelReply(
                            json.dumps({"findings": [{"target": "operation_0", "status": "missing", "evidence_ids": [], "quotes": [], "missing": []}]}),
                            "stub-model",
                        )
                    eid = ev_groups[0]["evidence_id"]
                    return ModelReply(
                        json.dumps({
                            "findings": [{
                                "target": "operation_0",
                                "status": "supported",
                                "evidence_ids": [eid],
                                "quotes": [{"evidence_id": eid, "quote": ev_groups[0]["text"][:20]}],
                                "missing": [],
                            }]
                        }, ensure_ascii=False),
                        "stub-model",
                    )
                if task == "generate":
                    f = data["allowed_findings"][0]
                    return ModelReply(
                        json.dumps({"claims": [{"target": f["target"], "text": "Alpha备注见文档。", "evidence_ids": f["evidence_ids"][:1]}]}, ensure_ascii=False),
                        "stub-model",
                    )
                if task == "verify":
                    return ModelReply(json.dumps({"supported_claim_ids": [c["claim_id"] for c in data["claims"]]}), "stub-model")
                raise AssertionError(task)

        with TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            pdf_path = tmp / "spec.pdf"
            make_sample_pdf(pdf_path)
            runtime, _ = build_test_runtime(tmp, model=PlanAssessModel())
            up = runtime.ingest.run(IngestRequest(pdf_path))
            qw = runtime.query
            base_retriever = qw._retriever

            class StagedRetriever:
                def __init__(self) -> None:
                    self.calls = 0

                def retrieve(self, *args, **kwargs):
                    self.calls += 1
                    full = base_retriever.retrieve(*args, **kwargs)
                    if self.calls == 1 and len(full.candidates) > 1:
                        return replace(full, candidates=full.candidates[:1])
                    return full

            wf = QueryWorkflow(
                reader=qw._reader,
                retriever=StagedRetriever(),
                ranker=qw._ranker,
                expander=qw._expander,
                calculator=qw._calculator,
                preparer=qw._preparer,
                model=qw._model,
                images=qw._images,
                web=None,
                artifacts=None,
                limits=QueryLimits(),
                budget=EvidenceBudget(),
            )
            res = wf.run(
                QueryRequest("请帮我查一下Alpha的备注信息", (up.doc_id,), "local_only"),
                access_scope=(up.doc_id,),
            )
            self.assertEqual(calls, ["plan", "assess", "assess", "generate", "verify"])
            self.assertNotIn("MODEL_BUDGET_EXHAUSTED", res.response.technical_warnings)
            self.assertEqual(res.response.answer_status, "sufficient")
            self.assertEqual(res.response.claims[0].kind, "model")

    def test_web_allowed_runs_alongside_local_supplement(self) -> None:
        search_queries_called: list[tuple[str, ...]] = []
        web_text = "Gamma重量为3.0kg。"

        class StubWebTool:
            def search(self, queries: tuple[str, ...], *, source_mode: str, control) -> WebResult:
                search_queries_called.append(queries)
                control.call("search", "web.search", lambda: None)
                ref = WebSourceRef(
                    web_id="web_1",
                    url="https://example.com/gamma",
                    title="Gamma Specs",
                    fetched_at="2026-12-14T12:00:00+00:00",
                    content_kind="snippet",
                    content_hash=hashlib.sha256(web_text.encode("utf-8")).hexdigest(),
                )
                return WebResult((WebEvidence(ref, web_text, "snippet"),), queries, ())

        class GammaMissingThenSupportedModel:
            counter_profile = "stub-counter-v1"

            def __init__(self) -> None:
                self.assess_count = 0

            def count_input(self, text: str, asset_ids) -> int:
                return max(10, len(text) // 4 + 100 * len(asset_ids))

            def complete(self, task: str, payload: str, asset_ids, *, control, budget):
                data = json.loads(payload)
                if task == "plan":
                    return ModelReply(json.dumps(data["schema_example"], ensure_ascii=False), "stub-model")
                if task == "assess":
                    self.assess_count += 1
                    mat = json.loads(data["input"].split("\n", 1)[1])
                    web_groups = [g for g in mat["evidence"] if g["kind"] == "web"]
                    if self.assess_count == 1 or not web_groups:
                        return ModelReply(
                            json.dumps({"findings": [{"target": "operation_0", "status": "missing", "evidence_ids": [], "quotes": [], "missing": []}]}),
                            "stub-model",
                        )
                    eid = web_groups[0]["evidence_id"]
                    return ModelReply(
                        json.dumps({
                            "findings": [{
                                "target": "operation_0",
                                "status": "supported",
                                "evidence_ids": [eid],
                                "quotes": [{"evidence_id": eid, "quote": "Gamma重量为3.0kg"}],
                                "missing": [],
                            }]
                        }, ensure_ascii=False),
                        "stub-model",
                    )
                if task == "generate":
                    f = data["allowed_findings"][0]
                    return ModelReply(
                        json.dumps({"claims": [{"target": f["target"], "text": "Gamma重量为3.0kg。", "evidence_ids": f["evidence_ids"][:1]}]}, ensure_ascii=False),
                        "stub-model",
                    )
                if task == "verify":
                    return ModelReply(json.dumps({"supported_claim_ids": [c["claim_id"] for c in data["claims"]]}), "stub-model")
                raise AssertionError(task)

        with TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            pdf_path = tmp / "spec.pdf"
            make_sample_pdf(pdf_path)
            runtime, _ = build_test_runtime(tmp, model=GammaMissingThenSupportedModel(), web=StubWebTool())
            up = runtime.ingest.run(IngestRequest(pdf_path))
            res = runtime.query.run(
                QueryRequest("Gamma的重量是多少？", (up.doc_id,), "web_allowed"),
                access_scope=(up.doc_id,),
            )
            self.assertTrue(search_queries_called, "Web search supplement should still run alongside local supplement")
            self.assertEqual(res.response.answer_status, "sufficient", res.response)
            self.assertGreaterEqual(res.trace.search_calls, 1)

    def test_conflict_output_is_human_readable(self) -> None:
        with TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            pdf_path = tmp / "spec.pdf"
            make_sample_pdf(pdf_path)
            runtime, _ = build_test_runtime(tmp)
            up = runtime.ingest.run(IngestRequest(pdf_path))
            res = runtime.query.run(
                QueryRequest("文档里是否存在冲突的数据？", (up.doc_id,), "local_only"),
                access_scope=(up.doc_id,),
            )
            self.assertEqual(res.response.answer_status, "conflict")
            self.assertTrue(res.response.conflicts)
            self.assertNotIn("question", res.response.conflicts)
            self.assertIn("回答所需材料存在互相矛盾的表述", res.response.conflicts)

    def test_table_claim_citation_places_reference_below_pipe_row(self) -> None:
        class TableMarkdownModel:
            counter_profile = "stub-counter-v1"

            def count_input(self, text: str, asset_ids) -> int:
                return max(10, len(text) // 4 + 100 * len(asset_ids))

            def complete(self, task: str, payload: str, asset_ids, *, control, budget):
                data = json.loads(payload)
                if task == "plan":
                    return ModelReply(json.dumps(data["schema_example"], ensure_ascii=False), "stub-model")
                if task == "assess":
                    mat = json.loads(data["input"].split("\n", 1)[1])
                    eid = mat["evidence"][0]["evidence_id"]
                    quote = mat["evidence"][0]["text"][:20]
                    return ModelReply(
                        json.dumps({
                            "findings": [{
                                "target": "question",
                                "status": "supported",
                                "evidence_ids": [eid],
                                "quotes": [{"evidence_id": eid, "quote": quote}],
                                "missing": [],
                            }]
                        }, ensure_ascii=False),
                        "stub-model",
                    )
                if task == "generate":
                    f = data["allowed_findings"][0]
                    return ModelReply(
                        json.dumps({
                            "claims": [{
                                "target": f["target"],
                                "text": "| 型号 | 重量 |\n| --- | --- |\n| Alpha | 1.5 |",
                                "evidence_ids": f["evidence_ids"][:1],
                            }]
                        }, ensure_ascii=False),
                        "stub-model",
                    )
                if task == "verify":
                    return ModelReply(json.dumps({"supported_claim_ids": [c["claim_id"] for c in data["claims"]]}), "stub-model")
                raise AssertionError(task)

        with TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            pdf_path = tmp / "spec.pdf"
            make_sample_pdf(pdf_path)
            runtime, _ = build_test_runtime(tmp, model=TableMarkdownModel())
            up = runtime.ingest.run(IngestRequest(pdf_path))
            res = runtime.query.run(
                QueryRequest("请对比设备规格表", (up.doc_id,), "local_only"),
                access_scope=(up.doc_id,),
            )
            self.assertTrue(res.response.answer.endswith("| Alpha | 1.5 |\n\n[document_1]"), res.response.answer)

    def test_bootstrap_propagates_offline_paddle_env(self) -> None:
        with TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            cfg = RuntimeConfig(
                tmp,
                "http://127.0.0.1:9000/v1",
                "Qwen/Qwen3-VL-8B-Instruct",
                "Qwen/Qwen3-VL-8B-Instruct",
                "0" * 40,
                local_files_only=True,
            )
            old_check = os.environ.pop("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", None)
            old_cache = os.environ.pop("PADDLE_PDX_CACHE_HOME", None)
            try:
                from visionscope.domain.embeddings import EncodingSpace
                mock_text_space = EncodingSpace("space-text-v1", "mock/bge", "0" * 40, 4, True, "stub")
                mock_vision_space = EncodingSpace("space-clip-v1", "mock/clip", "1" * 40, 4, True, "stub")
                with (
                    mock.patch("visionscope.infrastructure.models.BgeTextEncoder.tokenizer_profile", "mock-tok"),
                    mock.patch("visionscope.infrastructure.models.BgeTextEncoder.space", mock_text_space),
                    mock.patch("visionscope.infrastructure.models.ChineseClipEncoder.space", mock_vision_space),
                ):
                    build_runtime(cfg)
                self.assertEqual(os.environ.get("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"), "True")
                self.assertEqual(os.environ.get("PADDLE_PDX_CACHE_HOME"), str((tmp / "var" / "cache" / "paddlex").resolve()))
            finally:
                os.environ.pop("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", None)
                os.environ.pop("PADDLE_PDX_CACHE_HOME", None)
                if old_check is not None:
                    os.environ["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"] = old_check
                if old_cache is not None:
                    os.environ["PADDLE_PDX_CACHE_HOME"] = old_cache


if __name__ == "__main__":
    unittest.main()

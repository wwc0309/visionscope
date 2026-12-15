"""Unit and persistence tests for document ingestion, table calculation, version update, and snapshot isolation."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from visionscope.answering.planning import RuleQueryPlanner
from visionscope.domain.calculations import TableRef
from visionscope.domain.ingestion import IngestRequest
from visionscope.domain.querying import QueryRequest

from tests._helpers import build_test_runtime, make_sample_pdf


class TestIngestionAndTables(unittest.TestCase):
    def test_ingestion_persists_table_and_computes_unit_conversion(self) -> None:
        with TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            pdf_path = tmp / "spec.pdf"
            make_sample_pdf(pdf_path, alpha_weight="1.5")
            runtime, _ = build_test_runtime(tmp)

            result = runtime.ingest.run(IngestRequest(pdf_path))
            self.assertEqual(result.status, "published")
            self.assertEqual(result.pages, 2)
            self.assertEqual(result.tables, 1)

            snapshot = runtime.query._reader.open_snapshot((result.doc_id,), access_scope=(result.doc_id,))
            plan = RuleQueryPlanner().plan("Alpha的重量比Beta少多少g？", source_mode="local_only")
            self.assertEqual(plan.status, "ready")

            res = runtime.query.run(
                QueryRequest("Alpha的重量比Beta少多少g？", (result.doc_id,), "local_only"),
                access_scope=(result.doc_id,),
            )
            self.assertEqual(res.response.answer_status, "sufficient")
            self.assertIn("500 g", res.response.answer)
            self.assertEqual(len(res.response.references), 1)
            self.assertEqual(res.response.references[0].evidence_id, "tool_1")
            self.assertEqual(snapshot.builds[0].build_id, result.build_id)

    def test_version_update_conflict_and_snapshot_isolation(self) -> None:
        with TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            v1_pdf = tmp / "spec-v1.pdf"
            v2_pdf = tmp / "spec-v2.pdf"
            v3_pdf = tmp / "spec-v3.pdf"
            make_sample_pdf(v1_pdf, alpha_weight="1.5")
            make_sample_pdf(v2_pdf, alpha_weight="1.2")
            make_sample_pdf(v3_pdf, alpha_weight="1.8")
            runtime, _ = build_test_runtime(tmp)

            up1 = runtime.ingest.run(IngestRequest(v1_pdf))
            self.assertEqual(up1.status, "published")

            # Acquire snapshot pinned to build v1 before upgrading to v2.
            reader = runtime.query._reader
            snap_v1 = reader.open_snapshot((up1.doc_id,), access_scope=(up1.doc_id,))
            v1_chunks = runtime.sources._prepared.load(up1.build_id).chunks
            v1_table_chunk = next(c for c in v1_chunks if c.parent_table_id)
            table_ref = TableRef(up1.build_id, v1_table_chunk.parent_table_id)

            up2 = runtime.ingest.run(
                IngestRequest(v2_pdf, target_doc_id=up1.doc_id, expected_active_build_id=up1.build_id),
                access_scope=(up1.doc_id,),
            )
            self.assertEqual(up2.status, "published")
            self.assertEqual(up2.doc_id, up1.doc_id)
            self.assertNotEqual(up2.build_id, up1.build_id)

            # A stale expected_active_build_id for a new version must fail with PUBLICATION_CONFLICT.
            stale = runtime.ingest.run(
                IngestRequest(v3_pdf, target_doc_id=up1.doc_id, expected_active_build_id=up1.build_id),
                access_scope=(up1.doc_id,),
            )
            self.assertEqual(stale.status, "failed")
            self.assertEqual(stale.error_code, "PUBLICATION_CONFLICT")

            # Existing snapshot v1 still computes 500 g even after active build becomes v2 (800 g).
            plan = RuleQueryPlanner().plan("Alpha的重量比Beta少多少g？", source_mode="local_only")
            calc_v1 = runtime.query._calculator.calculate(plan, snap_v1, (table_ref,), access_scope=(up1.doc_id,))
            self.assertEqual(calc_v1.calculations[0].value, "500")

            # New query uses active build v2 (2.0 kg - 1.2 kg = 800 g).
            res_v2 = runtime.query.run(
                QueryRequest("Alpha的重量比Beta少多少g？", (up1.doc_id,), "local_only"),
                access_scope=(up1.doc_id,),
            )
            self.assertIn("800 g", res_v2.response.answer)


if __name__ == "__main__":
    unittest.main()

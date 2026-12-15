"""HTTP API end-to-end tests and SSRF/URL security boundary checks."""

from __future__ import annotations

from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient

from visionscope.api.server import create_app
from visionscope.bootstrap import RuntimeConfig
from visionscope.domain.querying import QueryFault
from visionscope.infrastructure.http import public_url

from tests._helpers import build_test_runtime, make_sample_pdf, make_sample_png


ROOT = Path(__file__).resolve().parents[1]


class TestApiAndSecurity(unittest.TestCase):
    def test_http_workspace_upload_version_update_query_and_references(self) -> None:
        with TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            dist_src = ROOT / "frontend" / "dist"
            if dist_src.exists():
                shutil.copytree(dist_src, tmp / "frontend" / "dist")
            pdf_v1 = tmp / "spec-v1.pdf"
            pdf_v2 = tmp / "spec-v2.pdf"
            pdf_v3 = tmp / "spec-v3.pdf"
            png_path = tmp / "device.png"
            make_sample_pdf(pdf_v1, alpha_weight="1.5")
            make_sample_pdf(pdf_v2, alpha_weight="1.2")
            make_sample_pdf(pdf_v3, alpha_weight="1.8")
            make_sample_png(png_path)

            runtime, _ = build_test_runtime(tmp)
            cfg = RuntimeConfig(tmp, "http://127.0.0.1:9000/v1", "Qwen/Qwen3-VL-8B-Instruct", "Qwen/Qwen3-VL-8B-Instruct", "0" * 40)
            token = "t" * 32
            headers = {"Authorization": f"Bearer {token}"}
            client = TestClient(create_app(cfg, runtime=runtime, token=token))

            self.assertEqual(client.get("/health").json(), {"status": "ok"})
            self.assertEqual(client.get("/api/documents").status_code, 401)
            self.assertEqual(client.get("/api/documents", headers=headers).json(), {"documents": []})
            if dist_src.exists():
                root_resp = client.get("/")
                self.assertEqual(root_resp.status_code, 200)
                self.assertIn("VisionScope", root_resp.text)
                self.assertEqual(client.get("/nonexistent-spa-route").status_code, 404)

            with pdf_v1.open("rb") as fh:
                r_up = client.post("/api/upload", headers=headers, files={"file": ("spec.pdf", fh, "application/pdf")})
            self.assertEqual(r_up.status_code, 200, r_up.text)
            up1 = r_up.json()
            self.assertEqual(up1["status"], "published")
            self.assertEqual(up1["pages"], 2)
            self.assertEqual(up1["tables"], 1)
            doc_id = up1["doc_id"]

            r_calc = client.post(
                "/api/query",
                headers=headers,
                json={"question": "Alpha的重量比Beta少多少g？", "doc_ids": [doc_id], "source_mode": "local_only", "public_queries": []},
            )
            self.assertEqual(r_calc.status_code, 200)
            q1 = r_calc.json()
            self.assertEqual(q1["answer_status"], "sufficient")
            self.assertIn("500 g", q1["answer"])

            ref_id = q1["references"][0]["evidence_id"]
            r_page = client.get(f"/api/queries/{q1['query_id']}/references/{ref_id}/0?view=page", headers=headers)
            self.assertEqual(r_page.status_code, 200)
            self.assertEqual(r_page.headers["x-visionscope-source-view"], "page")
            self.assertEqual(r_page.headers["content-type"], "image/png")

            r_src = client.get(f"/api/queries/{q1['query_id']}/references/{ref_id}/0?view=source", headers=headers)
            self.assertEqual(r_src.status_code, 200)
            self.assertEqual(r_src.headers["x-visionscope-source-view"], "source")

            for q_text, expected_status in (
                ("设备应在什么环境下运行？", "sufficient"),
                ("部分说明一下运行环境和保修期", "partial"),
                ("文档里不存在的参数是什么？", "insufficient"),
                ("文档里是否存在冲突的数据？", "conflict"),
            ):
                r_q = client.post(
                    "/api/query",
                    headers=headers,
                    json={"question": q_text, "doc_ids": [doc_id], "source_mode": "local_only", "public_queries": []},
                )
                self.assertEqual(r_q.status_code, 200)
                self.assertEqual(r_q.json()["answer_status"], expected_status, q_text)

            # Document version replacement through /api/upload + conflict check.
            with pdf_v2.open("rb") as fh:
                r_upd = client.post(
                    "/api/upload",
                    headers=headers,
                    files={"file": ("spec-v2.pdf", fh, "application/pdf")},
                    data={"target_doc_id": doc_id, "expected_active_build_id": up1["build_id"]},
                )
            self.assertEqual(r_upd.status_code, 200, r_upd.text)
            up2 = r_upd.json()
            self.assertEqual(up2["status"], "published")
            self.assertEqual(up2["doc_id"], doc_id)
            self.assertNotEqual(up2["build_id"], up1["build_id"])

            with pdf_v3.open("rb") as fh:
                r_conflict = client.post(
                    "/api/upload",
                    headers=headers,
                    files={"file": ("spec-v3.pdf", fh, "application/pdf")},
                    data={"target_doc_id": doc_id, "expected_active_build_id": up1["build_id"]},
                )
            self.assertEqual(r_conflict.status_code, 422)
            self.assertEqual(r_conflict.json()["error_code"], "PUBLICATION_CONFLICT")

            # Query image upload + image-based question.
            with png_path.open("rb") as fh:
                r_img = client.post("/api/images", headers=headers, files={"file": ("device.png", fh, "image/png")})
            self.assertEqual(r_img.status_code, 200)
            img_id = r_img.json()["image_id"]
            r_img_q = client.post(
                "/api/query",
                headers=headers,
                json={"question": "这张附图展示了什么设备？", "doc_ids": [], "image_id": img_id, "source_mode": "local_only", "public_queries": []},
            )
            self.assertEqual(r_img_q.status_code, 200)
            self.assertEqual(r_img_q.json()["answer_status"], "sufficient")

            r_bad = client.post("/api/upload", headers=headers, files={"file": ("bad.txt", b"hello", "text/plain")})
            self.assertEqual(r_bad.status_code, 422)
            self.assertEqual(r_bad.json()["status"], "failed")

    def test_public_url_blocks_ssrf_and_internal_addresses(self) -> None:
        self.assertEqual(public_url("https://example.com/report?page=1"), "https://example.com/report?page=1")
        for blocked in (
            "http://127.0.0.1/admin",
            "http://localhost/health",
            "http://metadata.internal/secret",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/",
            "http://[::1]/",
            "https://user:pass@example.com/",
            "https://example.com:8443/report",
            "ftp://example.com/file.pdf",
        ):
            with self.subTest(url=blocked):
                with self.assertRaises(QueryFault) as ctx:
                    public_url(blocked)
                self.assertEqual(ctx.exception.code, "WEB_URL_BLOCKED")


if __name__ == "__main__":
    unittest.main()

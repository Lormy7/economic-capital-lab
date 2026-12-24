"""Exercise the local API, upload acceptance and persisted run inputs."""

import base64
import http.client
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from http.server import ThreadingHTTPServer
from unittest.mock import patch
import app
from capital import llm, store
from test_project import curve, trade


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old_db = store.DB
        self.old_port = app.PORT
        store.DB = Path(self.temp.name) / "http.sqlite3"
        store.init()
        a = {
            "date": "2025-01-01",
            "trades": [trade()],
            "source": "test",
            "lineage": "test",
        }
        b = {
            "date": "2025-02-01",
            "trades": [trade(interest_rate=0.12, report_dttm="2025-02-01")],
            "source": "test",
            "lineage": "test",
        }
        for s in [a, b]:
            c = {**curve(), "date": s["date"]}
            s["curve_id"] = store.save_curve(c)
        store.save_snapshots([a, b])
        self.ids = [s["id"] for s in store.snapshots()]
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        app.PORT = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        store.DB = self.old_db
        app.PORT = self.old_port
        self.temp.cleanup()

    def request(self, path, payload=None, authorized=True, origin=None):
        c = http.client.HTTPConnection("127.0.0.1", app.PORT, timeout=10)
        headers = (
            {"Cookie": "ec_session=" + app.TOKEN, "X-CSRF-Token": app.TOKEN}
            if authorized
            else {}
        )
        if origin:
            headers["Origin"] = origin
        if payload is None:
            c.request("GET", path, headers=headers)
        else:
            headers["Content-Type"] = "application/json"
            c.request("POST", path, json.dumps(payload).encode(), headers)
        r = c.getresponse()
        raw = r.read()
        status = r.status
        content_type = r.getheader("Content-Type")
        c.close()
        return status, json.loads(raw) if "json" in content_type else raw

    def await_job(self, response):
        for _ in range(100):
            status, r = self.request("/api/job?id=" + response["job"])
            if r["status"] == "done":
                return r["result"]
            if r["status"] != "running":
                self.fail(str(r))
            time.sleep(0.02)
        self.fail("Фоновый расчёт не завершился")

    def test_auth_upload_explicit_acceptance_and_exports(self):
        self.assertEqual(self.request("/api/history", authorized=False)[0], 403)
        self.assertEqual(
            self.request(
                "/api/query", {"sql": "SELECT 1"}, origin="https://example.com"
            )[0],
            403,
        )
        raw = (app.ROOT / "samples/teacher/input.csv").read_bytes()
        status, p = self.request(
            "/api/import/preview",
            {"filename": "input.csv", "content": base64.b64encode(raw).decode()},
        )
        self.assertEqual(status, 200)
        self.assertEqual(p["count"], 59)
        self.assertEqual(
            self.request(
                "/api/import/commit", {"preview": p["preview"], "name": "teacher"}
            )[0],
            400,
        )
        status, r = self.request(
            "/api/import/commit",
            {"preview": p["preview"], "name": "teacher", "accept_valid_rows": True},
        )
        self.assertEqual(status, 200)
        self.assertEqual(r["imported"], 59)
        self.assertEqual(r["rejected"], 1)
        status, raw = self.request(
            "/api/export?kind=trades&id=" + self.ids[0] + "&format=xlsx"
        )
        self.assertEqual(status, 200)
        self.assertTrue(raw.startswith(b"PK"))

    def test_background_result_and_frozen_bundle(self):
        status, j = self.request(
            "/api/calculate",
            {
                "previous": self.ids[0],
                "current": self.ids[1],
                "target": "npv",
                "method": "shapley",
            },
        )
        self.assertEqual(status, 200)
        r = self.await_job(j)
        self.assertAlmostEqual(r["residual"], 0, places=7)
        self.assertEqual(r["current"]["engine"], "Rust")
        self.assertEqual(self.request("/api/run?id=" + r["id"])[1]["delta"], r["delta"])
        status, bundle = self.request("/api/export?kind=run&id=" + r["id"])
        self.assertEqual(status, 200)
        self.assertEqual(
            bundle["request"]["inputs"]["current"]["trades"][0]["interest_rate"], 0.12
        )
        self.assertEqual(
            self.request(
                "/api/calculate",
                {
                    "previous": self.ids[0],
                    "current": self.ids[1],
                    "target": "npv",
                    "method": "shapley",
                },
            )[1]["cached"],
            True,
        )

    def test_invalid_project_does_not_save_valid_prefix(self):
        before = len(store.curves())
        s = store.snapshot(self.ids[0])
        s["curve"] = curve(0.13)
        invalid = {
            **s,
            "date": "2024-01-01",
            "trades": [trade(day_convention_cd="ACT/365")],
        }
        self.assertEqual(
            self.request(
                "/api/project/import", {"project": {"snapshots": [s, invalid]}}
            )[0],
            400,
        )
        self.assertEqual(len(store.curves()), before)


class ExplanationValidationTests(unittest.TestCase):
    def test_provider_cannot_invent_fact_or_direction(self):
        with tempfile.TemporaryDirectory() as folder:
            old = store.DB
            store.DB = Path(folder) / "llm.sqlite3"
            try:
                store.init()
                store.set_setting(
                    "llm",
                    {
                        "provider": "api",
                        "endpoint": "http://127.0.0.1:8080/chat/completions",
                        "model": "test",
                    },
                )
                result = {
                    "target": "npv",
                    "target_name": "NPV",
                    "before": 100,
                    "after": 110,
                    "delta": 10,
                    "method": "shapley",
                    "factors": [],
                }
                for answer in [
                    {
                        "summary": "Показатель снизился на 99.",
                        "fact_ids": ["F0"],
                        "limitation": "",
                    },
                    {
                        "summary": "Показатель увеличился. Его изменение разложено на вклады факторов.",
                        "fact_ids": ["FAKE"],
                        "limitation": "Объяснение относится к учебной расчётной модели.",
                    },
                ]:
                    response = json.dumps(
                        {
                            "choices": [
                                {
                                    "message": {
                                        "content": json.dumps(
                                            answer, ensure_ascii=False
                                        )
                                    }
                                }
                            ]
                        }
                    ).encode()
                    with (
                        patch("capital.curves.fetch", return_value=response),
                        self.assertRaises(ValueError),
                    ):
                        llm.explain(result)
            finally:
                store.DB = old


if __name__ == "__main__":
    unittest.main(verbosity=2)

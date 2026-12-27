"""Endpoint/MCP wiring tests for /blueprint (yt-dlp is mocked; no network)."""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_blueprint import synthetic_keynote  # noqa: E402

os.environ.setdefault("API_BEARER_TOKEN", "test-token")
os.environ.setdefault("JOB_STORE", "sqlite")
os.environ.setdefault("SQLITE_PATH", "/tmp/rota_test_jobs.sqlite3")

from fastapi.testclient import TestClient  # noqa: E402
from app import main  # noqa: E402

AUTH = {"Authorization": "Bearer " + os.environ["API_BEARER_TOKEN"]}
INFO = {"id": "OMhKgQmeMhI", "title": "Google I/O 2026 keynote", "channel": "Google", "duration": 2140,
        "webpage_url": "https://www.youtube.com/watch?v=OMhKgQmeMhI"}


def fake_subs(segs):
    def _f(url, langs, workdir, choice, info=None):
        lines = ["WEBVTT", ""]
        for s in segs:
            def ts(x):
                ms = int(x * 1000)
                return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}.{ms % 1000:03d}"
            lines += [f"{ts(s['start'])} --> {ts(s['end'])}", s["text"], ""]
        p = Path(workdir) / "subs.en.vtt"
        p.write_text("\n".join(lines), encoding="utf-8")
        return p, "en", True
    return _f


class BlueprintApiTests(unittest.TestCase):
    def setUp(self):
        self.c = TestClient(main.app)

    def test_health_version(self):
        self.assertEqual(self.c.get("/health").json()["version"], "0.4.1")

    def test_requires_auth(self):
        self.assertEqual(self.c.post("/blueprint", json={"url": INFO["webpage_url"]}).status_code, 401)

    def test_blueprint_endpoint_compact(self):
        with mock.patch.object(main, "_probe_info", return_value=INFO), \
                mock.patch.object(main, "_fetch_subtitles", side_effect=fake_subs(synthetic_keynote())):
            r = self.c.post("/blueprint", json={"url": INFO["webpage_url"], "goal": "summarize the build"}, headers=AUTH)
        self.assertEqual(r.status_code, 200, r.text)
        doc = r.json()
        self.assertEqual(doc["status"], "done", doc)
        res = doc["result"]
        self.assertLessEqual(res["budget"]["total_tokens_est"], 4000, res["budget"])
        self.assertEqual(res["blueprint"]["source"]["video_id"], "OMhKgQmeMhI")
        self.assertIn("cacheable_prefix", res)

    def test_mcp_tool_listed_and_callable(self):
        rpc = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        tools = self.c.post("/mcp", json=rpc, headers=AUTH).json()["result"]["tools"]
        self.assertIn("watch_to_build_blueprint", [t["name"] for t in tools])
        with mock.patch.object(main, "_probe_info", return_value=INFO), \
                mock.patch.object(main, "_fetch_subtitles", side_effect=fake_subs(synthetic_keynote())):
            call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "watch_to_build_blueprint", "arguments": {"url": INFO["webpage_url"]}}}
            out = self.c.post("/mcp", json=call, headers=AUTH).json()["result"]
        self.assertFalse(out["isError"], out)
        self.assertLessEqual(out["structuredContent"]["result"]["budget"]["total_tokens_est"], 4000)

    def test_failure_without_fallback_is_reported(self):
        with mock.patch.object(main, "_probe_info", side_effect=RuntimeError("Sign in to confirm you're not a bot")), \
                mock.patch.dict(os.environ, {"APIFY_ACTOR_ID": "", "APIFY_TOKEN": ""}):
            doc = self.c.post("/blueprint", json={"url": INFO["webpage_url"]}, headers=AUTH).json()
        self.assertEqual(doc["status"], "error")
        self.assertIn("not a bot", doc["error"])

    def test_apify_fallback_used_when_configured(self):
        fb = {"meta": {"video_id": "OMhKgQmeMhI", "title": "Google I/O 2026 keynote", "duration_seconds": 2140},
              "segments": synthetic_keynote(), "vtt": None, "chapters": None}
        with mock.patch.object(main, "_probe_info", side_effect=RuntimeError("Sign in to confirm you're not a bot")), \
                mock.patch.object(main.apify_fallback, "configured", return_value=True), \
                mock.patch.object(main.apify_fallback, "fetch_watch", return_value=fb):
            doc = self.c.post("/blueprint", json={"url": INFO["webpage_url"]}, headers=AUTH).json()
        self.assertEqual(doc["status"], "done", doc)
        self.assertEqual(doc["result"]["egress"]["mode"], "apify-residential")
        self.assertLessEqual(doc["result"]["budget"]["total_tokens_est"], 4000)


if __name__ == "__main__":
    unittest.main()

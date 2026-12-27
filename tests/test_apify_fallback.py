import json
import os
import unittest
from unittest import mock

from app import apify_fallback


class FakeResp:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


ITEM = {
    "url": "https://www.youtube.com/watch?v=OMhKgQmeMhI", "video_id": "OMhKgQmeMhI",
    "title": "Google I/O 2026 keynote in 35 minutes", "uploader": "The Verge", "duration": 2140,
    "description": "desc", "chapters": [{"start_time": 0, "end_time": 22, "title": "Welcome"}],
    "sub_lang": "en-US", "sub_auto_generated": False,
    "vtt_text": "WEBVTT\n\n00:00:00.090 --> 00:00:03.390\nHello\n", "vtt_chars": 48,
    "egress_ip": "41.98.x.x", "egress": {"country": "DZ"}, "status": "ok", "error": None,
    "player_client": "web_embedded",
}


class ApifyFallbackTests(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"APIFY_ACTOR_ID": "VRuKyOopr9aSBML3f", "APIFY_TOKEN": "secret-token-xyz"})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def _fake(self, items, final="SUCCEEDED"):
        calls = []
        state = {"polls": 0}

        def urlopen(req, timeout=None):
            calls.append((req.get_method(), req.full_url, req.data))
            url = req.full_url
            if url.endswith("/runs?timeout=300") or "/runs?" in url:
                return FakeResp({"data": {"id": "run1", "defaultDatasetId": "ds1", "status": "RUNNING"}})
            if "/actor-runs/run1" in url:
                state["polls"] += 1
                return FakeResp({"data": {"status": final}})
            if "/datasets/ds1/items" in url:
                return FakeResp(items)
            raise AssertionError(url)
        return urlopen, calls

    def test_parses_full_vtt_item(self):
        urlopen, calls = self._fake([ITEM])
        with mock.patch.object(apify_fallback.urllib.request, "urlopen", urlopen), \
                mock.patch.object(apify_fallback.time, "sleep", lambda s: None):
            fb = apify_fallback.fetch_watch(ITEM["url"], "en")
        self.assertTrue(fb["vtt"].startswith("WEBVTT"))
        self.assertEqual(fb["meta"]["id"], "OMhKgQmeMhI")
        self.assertEqual(fb["meta"]["duration"], 2140)
        self.assertEqual(fb["meta"]["channel"], "The Verge")
        self.assertEqual(len(fb["chapters"]), 1)
        self.assertEqual(fb["egress_ip"], "41.98.x.x")
        body = json.loads(calls[0][2])
        self.assertEqual(body["url"], ITEM["url"])
        self.assertEqual(body["clip_seconds"], 0)
        self.assertEqual(body["languages"], ["en"])
        self.assertNotIn("secret-token-xyz", json.dumps(calls[0][1]))

    def test_failed_run_and_missing_transcript(self):
        urlopen, _ = self._fake([ITEM], final="FAILED")
        with mock.patch.object(apify_fallback.urllib.request, "urlopen", urlopen), \
                mock.patch.object(apify_fallback.time, "sleep", lambda s: None):
            with self.assertRaises(apify_fallback.ApifyFallbackError):
                apify_fallback.fetch_watch(ITEM["url"])
        urlopen, _ = self._fake([{"status": "error", "error": "blocked secret-token-xyz"}])
        with mock.patch.object(apify_fallback.urllib.request, "urlopen", urlopen), \
                mock.patch.object(apify_fallback.time, "sleep", lambda s: None):
            with self.assertRaises(apify_fallback.ApifyFallbackError) as cm:
                apify_fallback.fetch_watch(ITEM["url"])
        self.assertNotIn("secret-token-xyz", str(cm.exception))
        self.assertIn("[redacted]", str(cm.exception))


if __name__ == "__main__":
    unittest.main()

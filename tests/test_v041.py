"""v0.4.1: preserved technical literals, stricter stack detection and include_frames passthrough."""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_blueprint import synthetic_keynote  # noqa: E402
from test_blueprint_api import AUTH, INFO, fake_subs  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402
from app import apify_fallback, blueprint as bp, main  # noqa: E402

JPEG = "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQ=="
FRAME = {"timestamp_sec": 42.0, "timestamp_hms": "00:00:42", "width": 640, "height": 360, "bytes": 16, "data_url": JPEG}


def shader_tutorial():
    lines = [
        "today in three.js we build a shader",
        "create a torus",
        "knot geometry and set the background to 0x101010",
        "the material color is #002288",
        "now add a ShaderMaterial with a vertex shader and a fragmentShader",
        "sample perlin noise and pass uniforms like uTime",
        "set the radius to 2 and detail to 64",
        "add an EffectComposer with UnrealBloomPass and a hemisphere light",
    ]
    filler = [{"start": float(i), "end": i + 1.0, "text": f"we keep talking about the scene layout part {i}"} for i in range(600)]
    for i, t in enumerate(lines):
        filler[100 + i] = {"start": 100.0 + i, "end": 101.0 + i, "text": t}
    return filler


class LiteralTests(unittest.TestCase):
    def test_literals_survive_compression(self):
        out = bp.build_blueprint({"title": "Shader tutorial", "duration_seconds": 600}, shader_tutorial(), token_budget=1200)
        lit = out["blueprint"]["extracted_literals"]
        self.assertEqual({h["value"] for h in lit["hex_colors"]}, {"0x101010", "#002288"})
        ids = {d["value"] for d in lit["identifiers"]}
        for want in ("TorusKnotGeometry", "ShaderMaterial", "vertexShader", "fragmentShader", "Perlin noise",
                     "uniforms", "uTime", "EffectComposer", "UnrealBloomPass", "HemisphereLight"):
            self.assertIn(want, ids)
        params = {(p["name"], p["value"]) for p in lit["parameters"]}
        self.assertIn(("radius", "2"), params)
        self.assertIn(("detail", "64"), params)
        self.assertIn("0x101010", out["markdown"])
        self.assertIn("TorusKnotGeometry", out["markdown"])

    def test_spoken_parameters(self):
        segs = [{"start": 0.0, "end": 5.0, "text": "under 30 lines, repetitions as 10, hue let's just say 0.2 and 16 on detail"}]
        params = {(p["name"], p["value"]) for p in bp.extract_literals(segs)["parameters"]}
        self.assertEqual(params, {("repetitions", "10"), ("hue", "0.2"), ("detail", "16")})

    def test_keynote_not_tagged_threejs(self):
        segs = synthetic_keynote() + [{"start": 2100.0, "end": 2101.0, "text": "invite them to our block party, one shader mention"}]
        stack = bp.detect_stack({"title": "Google I/O 2026 keynote", "description": "We invite developers"}, bp._norm_segments(segs))
        self.assertNotIn("three.js", stack)
        self.assertEqual(bp.detect_stack({"title": "Getting Started with Three.js"}, []), ["three.js"])
        self.assertIn("three.js", bp.detect_stack({"title": "x"}, bp._norm_segments(shader_tutorial())))

    def test_frame_timestamps_skip_edges(self):
        ts = bp.frame_timestamps(600, None, 4)
        self.assertEqual(len(ts), 4)
        self.assertTrue(all(5 <= t <= 595 for t in ts))
        self.assertEqual(len(bp.frame_timestamps(600, None, 20)), 6)


class FrameApiTests(unittest.TestCase):
    def setUp(self):
        self.c = TestClient(main.app)

    def test_apify_payload_and_frames(self):
        item = {"url": INFO["webpage_url"], "video_id": "OMhKgQmeMhI", "title": "t", "duration": 600,
                "vtt_text": "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nhi\n",
                "frames": [FRAME, {"timestamp_sec": 1, "data_url": "javascript:alert(1)"}]}
        with mock.patch.dict(os.environ, {"APIFY_ACTOR_ID": "A", "APIFY_TOKEN": "tok"}), \
                mock.patch.object(apify_fallback, "_run_actor", return_value=[item]) as run:
            fb = apify_fallback.fetch_watch(INFO["webpage_url"], "en", include_frames=True, max_frames=9)
            payload = run.call_args[0][0]
            self.assertTrue(payload["include_frames"])
            self.assertEqual(payload["max_frames"], 6)
            self.assertEqual(fb["frames"], [FRAME])
            fb2 = apify_fallback.fetch_watch(INFO["webpage_url"], "en")
            self.assertNotIn("include_frames", run.call_args[0][0])
            self.assertEqual(fb2["frames"], [])

    def _fb(self):
        return {"meta": {"video_id": "OMhKgQmeMhI", "title": "Three.js shader", "duration": 600},
                "segments": shader_tutorial(), "vtt": None, "chapters": None, "frames": [FRAME]}

    def test_rest_include_frames(self):
        with mock.patch.object(main, "_probe_info", side_effect=RuntimeError("bot")), \
                mock.patch.object(main.apify_fallback, "configured", return_value=True), \
                mock.patch.object(main.apify_fallback, "fetch_watch", return_value=self._fb()) as fw:
            doc = self.c.post("/blueprint", json={"url": INFO["webpage_url"], "include_frames": True, "max_frames": 4},
                              headers=AUTH).json()
        self.assertEqual(doc["status"], "done", doc)
        self.assertEqual(fw.call_args.kwargs, {"include_frames": True, "max_frames": 4})
        self.assertEqual(doc["result"]["frames"], [FRAME])
        self.assertEqual(doc["result"]["blueprint"]["keyframes"][0]["sec"], 42.0)

    def test_default_has_no_frames(self):
        with mock.patch.object(main, "_probe_info", return_value=INFO), \
                mock.patch.object(main, "_fetch_subtitles", side_effect=fake_subs(shader_tutorial())), \
                mock.patch.object(main, "_keyframes") as kf:
            doc = self.c.post("/blueprint", json={"url": INFO["webpage_url"]}, headers=AUTH).json()
        kf.assert_not_called()
        self.assertEqual(doc["result"]["frames"], [])

    def test_direct_frames(self):
        def grab(url, times, workdir, choice):
            out = []
            for i, t in enumerate(times):
                p = Path(workdir) / f"f{i}.jpg"
                p.write_bytes(b"\xff\xd8jpeg")
                out.append({"time": t, "timestamp": "", "path": p})
            return out, []
        with mock.patch.object(main, "_probe_info", return_value=INFO), \
                mock.patch.object(main, "_fetch_subtitles", side_effect=fake_subs(shader_tutorial())), \
                mock.patch.object(main, "_keyframes", side_effect=grab):
            doc = self.c.post("/blueprint", json={"url": INFO["webpage_url"], "include_frames": True, "max_frames": 2},
                              headers=AUTH).json()
        frames = doc["result"]["frames"]
        self.assertEqual(len(frames), 2)
        self.assertTrue(frames[0]["data_url"].startswith("data:image/jpeg;base64,"))

    def test_mcp_include_frames(self):
        tools = self.c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=AUTH).json()["result"]["tools"]
        props = next(t for t in tools if t["name"] == "watch_to_build_blueprint")["inputSchema"]["properties"]
        self.assertIn("include_frames", props)
        self.assertIn("max_frames", props)
        with mock.patch.object(main, "_probe_info", side_effect=RuntimeError("bot")), \
                mock.patch.object(main.apify_fallback, "configured", return_value=True), \
                mock.patch.object(main.apify_fallback, "fetch_watch", return_value=self._fb()):
            call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "watch_to_build_blueprint",
                               "arguments": {"url": INFO["webpage_url"], "include_frames": True, "max_frames": 4}}}
            out = self.c.post("/mcp", json=call, headers=AUTH).json()["result"]
        self.assertFalse(out["isError"], out)
        self.assertEqual([c["type"] for c in out["content"]], ["text", "image"])
        self.assertEqual(out["structuredContent"]["result"]["frames"][0]["timestamp_sec"], 42.0)
        json.dumps(out)

    def test_max_frames_validated(self):
        r = self.c.post("/blueprint", json={"url": INFO["webpage_url"], "include_frames": True, "max_frames": 7}, headers=AUTH)
        self.assertEqual(r.status_code, 422)


if __name__ == "__main__":
    unittest.main()

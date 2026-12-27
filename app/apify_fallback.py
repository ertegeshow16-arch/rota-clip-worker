"""Optional Apify residential fallback for Watch-to-Build blueprints.

Used only when the normal egress path (direct / BYO / tailscale) fails to read a video and the
operator configured both APIFY_ACTOR_ID and APIFY_TOKEN. The token is read from the environment
(Cloud Run mounts it from Secret Manager secret "rota-apify-token"); it is never logged or returned.

The actor (rota-yt-residential-test) runs yt-dlp with player_client=web_embedded through Apify's
residential proxy and stores one dataset item per video:
  url, video_id, title, uploader, duration, description, chapters[{start_time,end_time,title}],
  sub_lang, vtt_text (full WebVTT), vtt_chars, egress_ip (masked), status ("ok"/"partial"/"error"), error,
  and when include_frames is set: frames[{timestamp_sec, timestamp_hms, width, height, bytes, data_url}].
Older actor outputs ("vtt", "segments", nested "subtitles"/"metadata") are still accepted.

The run is started asynchronously and polled, so a slow residential run is not cut off by the
synchronous endpoint's wait limit. Items without a transcript are reported as unusable instead of
silently producing an empty blueprint.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

API = "https://api.apify.com/v2"
TERMINAL = {"SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"}


class ApifyFallbackError(RuntimeError):
    pass


def configured() -> bool:
    return bool(os.environ.get("APIFY_ACTOR_ID") and os.environ.get("APIFY_TOKEN"))


def status() -> dict[str, Any]:
    return {"configured": configured(), "actor_id": os.environ.get("APIFY_ACTOR_ID") or None,
            "token_present": bool(os.environ.get("APIFY_TOKEN"))}


def _scrub(text: str) -> str:
    tok = os.environ.get("APIFY_TOKEN")
    return text.replace(tok, "[redacted]") if tok else text


def _request(method: str, path: str, body: dict[str, Any] | None = None, timeout: float = 60) -> Any:
    req = urllib.request.Request(
        f"{API}{path}", method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {os.environ['APIFY_TOKEN']}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise ApifyFallbackError(f"Apify request failed: HTTP {exc.code}") from None
    except Exception as exc:  # noqa: BLE001
        raise ApifyFallbackError(_scrub(f"Apify request failed: {type(exc).__name__}")) from None
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        raise ApifyFallbackError("Apify returned invalid JSON") from None


def _run_actor(payload: dict[str, Any], timeout: int) -> list[Any]:
    actor = urllib.parse.quote(os.environ["APIFY_ACTOR_ID"].replace("/", "~"), safe="~")
    started = time.monotonic()
    qs = urllib.parse.urlencode({"timeout": timeout})
    run = (_request("POST", f"/acts/{actor}/runs?{qs}", payload) or {}).get("data") or {}
    run_id, dataset = run.get("id"), run.get("defaultDatasetId")
    if not run_id or not dataset:
        raise ApifyFallbackError("Apify did not return a run id")
    state = run.get("status")
    while state not in TERMINAL:
        if time.monotonic() - started > timeout + 15:
            try:
                _request("POST", f"/actor-runs/{run_id}/abort", timeout=20)
            except ApifyFallbackError:
                pass
            raise ApifyFallbackError(f"Apify actor run timed out after {timeout}s")
        time.sleep(3)
        state = ((_request("GET", f"/actor-runs/{run_id}", timeout=30) or {}).get("data") or {}).get("status")
    if state != "SUCCEEDED":
        raise ApifyFallbackError(f"Apify actor run ended with status {state}")
    items = _request("GET", f"/datasets/{dataset}/items?format=json&clean=1", timeout=60)
    if not isinstance(items, list):
        raise ApifyFallbackError("Apify dataset response is not a list")
    return items


def _transcript_of(it: dict[str, Any]) -> tuple[str | None, list[Any] | None]:
    subs = it.get("subtitles") if isinstance(it.get("subtitles"), dict) else {}
    vtt = it.get("vtt_text") or it.get("vtt") or subs.get("vtt") or subs.get("vtt_text")
    segments = it.get("segments") or subs.get("segments")
    return (vtt if isinstance(vtt, str) and vtt.strip() else None,
            segments if isinstance(segments, list) and segments else None)


def _meta_of(it: dict[str, Any]) -> dict[str, Any]:
    nested = it.get("metadata") if isinstance(it.get("metadata"), dict) else {}
    pick = lambda *keys: next((src.get(k) for k in keys for src in (it, nested) if src.get(k) not in (None, "")), None)
    vid = pick("video_id", "id")
    return {
        "id": vid,
        "video_id": vid,
        "title": pick("title"),
        "channel": pick("channel", "uploader"),
        "uploader": pick("uploader", "channel"),
        "duration": pick("duration", "duration_seconds"),
        "upload_date": pick("upload_date"),
        "description": (pick("description") or "")[:2000],
        "webpage_url": pick("webpage_url", "url"),
    }


MAX_FRAMES = 6
MAX_FRAME_BYTES = 80_000


def _frames_of(it: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    raw = it.get("frames")
    for f in raw if isinstance(raw, list) else []:
        if not isinstance(f, dict):
            continue
        url = f.get("data_url")
        if not isinstance(url, str) or not url.startswith("data:image/jpeg;base64,"):
            continue
        if len(url) > MAX_FRAME_BYTES * 4 // 3 + 64:
            continue
        try:
            sec = float(f.get("timestamp_sec"))
        except (TypeError, ValueError):
            continue
        s = max(0, int(round(sec)))
        frame = {"timestamp_sec": sec, "timestamp_hms": f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}",
                 "bytes": int(f.get("bytes") or (len(url) - 23) * 3 // 4), "data_url": url}
        for k in ("width", "height"):
            if isinstance(f.get(k), int):
                frame[k] = f[k]
        out.append(frame)
    return sorted(out, key=lambda f: f["timestamp_sec"])[:limit]


def fetch_watch(url: str, lang: str | None = None, timeout: int | None = None, *,
                include_frames: bool = False, max_frames: int = 4) -> dict[str, Any]:
    """Run the actor and return {"meta", "vtt" | "segments", "chapters", "sub_lang", "frames", ...}."""
    if not configured():
        raise ApifyFallbackError("Apify fallback is not configured (APIFY_ACTOR_ID / APIFY_TOKEN)")
    payload = {"url": url, "urls": [url], "languages": [lang or "en"], "lang": lang or "en",
               "mode": "blueprint", "include_transcript": True, "clip_seconds": 0}
    n = max(0, min(int(max_frames), MAX_FRAMES)) if include_frames else 0
    if n:
        payload.update({"include_frames": True, "max_frames": n})
    if timeout is None:
        timeout = 540 if n else 300
    items = _run_actor(payload, timeout)
    problems: list[str] = []
    for it in items:
        if not isinstance(it, dict) or it.get("kind"):
            continue
        vtt, segments = _transcript_of(it)
        if not vtt and not segments:
            if it.get("error"):
                problems.append(_scrub(str(it["error"]))[:300])
            elif it.get("status"):
                problems.append(f"status {it.get('status')}")
            continue
        chapters = it.get("chapters") or (it.get("metadata") or {}).get("chapters") if isinstance(it.get("metadata") or {}, dict) else it.get("chapters")
        egress = it.get("egress") if isinstance(it.get("egress"), dict) else {}
        return {"meta": _meta_of(it), "vtt": vtt, "segments": segments,
                "chapters": chapters if isinstance(chapters, list) else None,
                "sub_lang": it.get("sub_lang"), "sub_auto_generated": it.get("sub_auto_generated"),
                "vtt_chars": it.get("vtt_chars") or (len(vtt) if vtt else None),
                "egress_ip": it.get("egress_ip") or egress.get("ip_masked"),
                "egress_country": egress.get("country"), "player_client": it.get("player_client"),
                "frames": _frames_of(it, n) if n else [],
                "frame_errors": [_scrub(str(e))[:300] for e in (it.get("frame_errors") or [])][:MAX_FRAMES] if n else []}
    detail = f" ({'; '.join(problems)})" if problems else ""
    raise ApifyFallbackError("Apify actor returned no transcript (dataset items lack 'vtt_text' or 'segments')" + detail)

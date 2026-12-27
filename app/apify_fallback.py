"""Optional Apify residential fallback for Watch-to-Build blueprints.

Used only when the normal egress path (direct / BYO / tailscale) fails to read a video and the
operator configured both APIFY_ACTOR_ID and APIFY_TOKEN. The token is read from the environment
(Cloud Run mounts it from Secret Manager secret "rota-apify-token"); it is never logged or returned.

The actor is started through the Apify API and its default dataset is read. Because the current
Rota test actor stores only subtitle sizes/snippets, the dataset item must carry the transcript to
be useful: either "vtt" (WebVTT text) or "segments" ([{"start", "end", "text"}]). Items without a
transcript are reported as unusable instead of silently producing an empty blueprint.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

API = "https://api.apify.com/v2"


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


def fetch_watch(url: str, lang: str | None = None, timeout: int = 300) -> dict[str, Any]:
    """Run the actor synchronously and return {"meta", "segments" | "vtt", "chapters"}."""
    if not configured():
        raise ApifyFallbackError("Apify fallback is not configured (APIFY_ACTOR_ID / APIFY_TOKEN)")
    actor = urllib.parse.quote(os.environ["APIFY_ACTOR_ID"].replace("/", "~"), safe="~")
    qs = urllib.parse.urlencode({"timeout": timeout, "format": "json"})
    body = json.dumps({"urls": [url], "url": url, "mode": "blueprint", "lang": lang or "en",
                       "include_transcript": True, "clip_seconds": 0}).encode()
    req = urllib.request.Request(
        f"{API}/acts/{actor}/run-sync-get-dataset-items?{qs}", data=body, method="POST",
        headers={"Authorization": f"Bearer {os.environ['APIFY_TOKEN']}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout + 30) as resp:
            items = json.loads(resp.read().decode("utf-8") or "[]")
    except urllib.error.HTTPError as exc:
        raise ApifyFallbackError(f"Apify actor run failed: HTTP {exc.code}") from None
    except Exception as exc:  # noqa: BLE001
        raise ApifyFallbackError(_scrub(f"Apify actor run failed: {type(exc).__name__}")) from None
    if not isinstance(items, list):
        raise ApifyFallbackError("Apify dataset response is not a list")
    for it in items:
        if not isinstance(it, dict) or it.get("kind"):
            continue
        subs = it.get("subtitles") if isinstance(it.get("subtitles"), dict) else {}
        vtt = it.get("vtt") or subs.get("vtt")
        segments = it.get("segments") or subs.get("segments")
        if not vtt and not segments:
            continue
        meta = it.get("metadata") if isinstance(it.get("metadata"), dict) else {}
        meta = {k: v for k, v in meta.items() if k in {
            "video_id", "title", "channel", "duration_seconds", "duration", "webpage_url", "description", "chapters"}}
        meta.setdefault("video_id", it.get("video_id"))
        return {"meta": meta, "vtt": vtt, "segments": segments,
                "chapters": it.get("chapters") or meta.get("chapters")}
    raise ApifyFallbackError("Apify actor returned no transcript (dataset items lack 'vtt' or 'segments')")

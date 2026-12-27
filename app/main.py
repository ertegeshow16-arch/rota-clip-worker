"""Rota: universal, standalone video plugin for Claude and ChatGPT agents.

Lets any AI agent watch (metadata + timestamped transcript + sampled keyframes), transcribe,
clip and download public videos through a pluggable egress layer (Tailscale exit node on any
internet-connected device, bring-your-own proxy, or direct) and deliver results inline or to
Google Drive, Google Cloud Storage or Cloudflare R2.

Surfaces:
  REST + OpenAPI (/openapi.json)  -> ChatGPT Custom GPT Action / Connector
  MCP Streamable HTTP (/mcp)      -> Claude (Desktop, Code, claude.ai custom connectors)

Only public YouTube URLs are accepted. Respect copyright and YouTube's Terms of Service;
use it for content you own or are allowed to access.
"""
from __future__ import annotations

import base64
import hmac
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, field_validator

from app import apify_fallback, blueprint, db, proxy, storage

APP_VERSION = "0.4.1"
MAX_CLIP_SECONDS = int(os.environ.get("MAX_CLIP_SECONDS", "600"))
MAX_HEIGHT = int(os.environ.get("MAX_HEIGHT", "1080"))
JOB_TIMEOUT = int(os.environ.get("JOB_TIMEOUT_SECONDS", "1500"))
MAX_WATCH_FRAMES = int(os.environ.get("MAX_WATCH_FRAMES", "12"))
FRAME_WIDTH = int(os.environ.get("WATCH_FRAME_WIDTH", "640"))
ALLOWED_HOSTS = {
    "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
    "youtu.be", "www.youtu.be", "youtube-nocookie.com", "www.youtube-nocookie.com",
}
_job_lock = threading.Lock()  # one media job at a time per instance (1 vCPU / 1 GiB)

Destination = Literal["auto", "none", "gcs", "gdrive", "drive", "r2"]
ProxyMode = Literal["auto", "tailscale", "byo", "direct"]

app = FastAPI(
    title="Rota Video Plugin",
    version=APP_VERSION,
    description=(
        "Universal video plugin for AI agents (Claude via MCP at /mcp, ChatGPT via this OpenAPI schema). "
        "Watch a video (metadata, timestamped transcript and keyframes), get transcripts, cut clips, "
        "extract audio and check the egress proxy. Authenticate with 'Authorization: Bearer <API token>'."
    ),
    docs_url="/docs",
    redoc_url=None,
    openapi_url="/openapi.json",
)


# ---------------------------------------------------------------- auth
def require_token(authorization: str | None = Header(default=None, description="Bearer <API token>")) -> None:
    expected = os.environ.get("API_BEARER_TOKEN", "")
    if not expected:
        raise HTTPException(status_code=503, detail="API_BEARER_TOKEN is not configured")
    given = ""
    if authorization and authorization.lower().startswith("bearer "):
        given = authorization[7:].strip()
    if not given or not hmac.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="invalid bearer token", headers={"WWW-Authenticate": "Bearer"})


# ---------------------------------------------------------------- models
def _check_youtube(url: str) -> str:
    p = urlparse(url.strip())
    if p.scheme not in {"http", "https"} or (p.hostname or "").lower() not in ALLOWED_HOSTS:
        raise ValueError("url must be an http(s) YouTube link")
    return url.strip()


class MediaRequest(BaseModel):
    url: str = Field(description="Public YouTube video URL.")
    destination: Destination = Field(
        default="auto",
        description="Where to store the output: none (inline only), gcs, gdrive, r2, or auto "
                    "(first configured of gdrive, gcs, r2). 'drive' is an alias of 'gdrive'.")
    folder_name: str | None = Field(default=None, max_length=100,
                                    description="Destination folder/prefix name. Default: DEFAULT_DRIVE_FOLDER (Rota_Clips).")
    proxy_mode: ProxyMode | None = Field(default=None,
                                         description="Egress override: auto, tailscale, byo or direct. Default: PROXY_MODE env.")
    proxy_url: str | None = Field(default=None, max_length=500,
                                  description="Optional BYO proxy URL (only if the server enables ALLOW_REQUEST_PROXY_URL).")

    @field_validator("url")
    @classmethod
    def _url(cls, v: str) -> str:
        return _check_youtube(v)


class ClipRequest(MediaRequest):
    start: float = Field(ge=0, description="Clip start in seconds.")
    end: float = Field(gt=0, description="Clip end in seconds.")
    max_height: int = Field(default=MAX_HEIGHT, ge=144, le=2160, description="Maximum video height in pixels.")

    @field_validator("end")
    @classmethod
    def _range(cls, v: float, info) -> float:
        start = info.data.get("start")
        if start is not None and v <= start:
            raise ValueError("end must be greater than start")
        if start is not None and v - start > MAX_CLIP_SECONDS:
            raise ValueError(f"clip longer than MAX_CLIP_SECONDS={MAX_CLIP_SECONDS}")
        return v


class AudioRequest(MediaRequest):
    audio_format: Literal["m4a", "mp3", "opus"] = Field(default="m4a", description="Output audio format.")
    start: float | None = Field(default=None, ge=0, description="Optional start in seconds.")
    end: float | None = Field(default=None, gt=0, description="Optional end in seconds.")


class TranscriptRequest(MediaRequest):
    languages: list[str] = Field(default_factory=lambda: ["en"], description="Preferred subtitle languages, in order.")
    destination: Destination = "none"
    timestamped: bool = Field(default=True, description="Include timestamped segments.")


class WatchRequest(MediaRequest):
    start: float | None = Field(default=None, ge=0, description="Optional window start in seconds.")
    end: float | None = Field(default=None, gt=0, description="Optional window end in seconds.")
    max_frames: int = Field(default=6, ge=0, le=MAX_WATCH_FRAMES,
                            description="Number of keyframes to sample (0 = no frames).")
    lang: str | None = Field(default=None, description="Preferred transcript language, e.g. 'en' or 'tr'.")
    include_transcript: bool = Field(default=True, description="Include the transcript.")
    frame_delivery: Literal["inline", "storage"] = Field(
        default="inline", description="inline: base64 JPEG data URIs in the response; storage: upload frames to destination.")
    destination: Destination = "none"


class BlueprintRequest(MediaRequest):
    lang: str | None = Field(default=None, description="Preferred transcript language, e.g. 'en' or 'tr'.")
    goal: str | None = Field(default=None, max_length=300,
                             description="What the user wants to build from the tutorial (optional).")
    token_budget: int = Field(default=3500, ge=800, le=16000,
                              description="Approximate token budget for the returned blueprint incl. the static prefix.")
    include_frames: bool = Field(default=False,
                                 description="Also return compact 640px JPEG keyframes of the tutorial as data URLs.")
    max_frames: int = Field(default=4, ge=1, le=6,
                            description="Number of keyframes when include_frames is true (1-6).")
    destination: Destination = "none"
    allow_apify_fallback: bool = Field(default=True,
                                      description="If the normal egress fails and the server has an Apify actor configured, retry through it.")


class ProxyCheckRequest(BaseModel):
    proxy_mode: ProxyMode | None = None
    proxy_url: str | None = Field(default=None, max_length=500)


# ---------------------------------------------------------------- helpers
def _run(cmd: list[str], cwd: str | None = None, timeout: int = JOB_TIMEOUT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False)



def _cascade_clients() -> list[str]:
    raw = os.environ.get("YTDLP_CLIENT_CASCADE", "default,mweb,web_embedded")
    clients = [c.strip() for c in raw.split(",") if c.strip()]
    return clients or ["default"]


def _with_player_client(cmd: list[str], client: str) -> list[str]:
    """Return a copy of a yt-dlp command pinned to one YouTube player client."""
    if client in ("", "default"):
        return list(cmd)
    out = list(cmd)
    arg = f"youtube:player_client={client}"
    if "--extractor-args" in out:
        i = out.index("--extractor-args")
        existing = out[i + 1]
        if "player_client=" in existing:
            return out
        out[i + 1] = f"{existing};{arg}" if existing else arg
    else:
        out += ["--extractor-args", arg]
    return out


def _run_ytdlp(cmd: list[str], cwd: str | None = None, timeout: int = JOB_TIMEOUT,
              ok=None) -> subprocess.CompletedProcess[str]:
    """Run yt-dlp, retrying YouTube player clients that still work from datacenter IPs.

    Measured 2026-12-27: default / android_vr / tv clients are bot-gated, while
    player_client=mweb and web_embedded still return metadata and downloadable
    progressive formats without a third-party proxy. Tailscale and BYO proxy
    remain available as egress fallbacks and are preserved on every attempt.
    """
    if not cmd or Path(cmd[0]).name != "yt-dlp":
        return _run(cmd, cwd=cwd, timeout=timeout)
    pinned = "--extractor-args" in cmd and "player_client=" in cmd[cmd.index("--extractor-args") + 1]
    clients = ["default"] if pinned else _cascade_clients()
    last: subprocess.CompletedProcess[str] | None = None
    for client in clients:
        last = _run(_with_player_client(cmd, client), cwd=cwd, timeout=timeout)
        succeeded = last.returncode == 0 if ok is None else ok(last)
        if succeeded:
            if client != "default":
                last.stderr = (last.stderr or "") + f"\n[rota] youtube player_client={client} succeeded\n"
            return last
    assert last is not None
    return last

def _tail(text: str, n: int = 15) -> str:
    return "\n".join((text or "").strip().splitlines()[-n:])


def _js_runtime() -> str | None:
    for rt in ("deno", "node", "bun"):
        if shutil.which(rt):
            return rt
    return None


def _ytdlp_base(choice: proxy.ProxyChoice) -> list[str]:
    cmd = ["yt-dlp", "--no-playlist", "--no-progress", "--no-cache-dir", "--retries", "3", "--socket-timeout", "20"]
    rt = _js_runtime()
    if rt:
        cmd += ["--js-runtimes", rt]
    if os.environ.get("YTDLP_REMOTE_COMPONENTS", "ejs:github"):
        cmd += ["--remote-components", os.environ.get("YTDLP_REMOTE_COMPONENTS", "ejs:github")]
    return cmd + proxy.ytdlp_args(choice)


def _choose(req: Any) -> proxy.ProxyChoice:
    try:
        return proxy.resolve(getattr(req, "proxy_mode", None), getattr(req, "proxy_url", None))
    except proxy.ProxyError as exc:
        raise HTTPException(status_code=503 if "not reachable" in str(exc) or "required" in str(exc) else 400,
                            detail=str(exc)) from None


def _probe_info(url: str, workdir: str, choice: proxy.ProxyChoice) -> dict[str, Any]:
    cp = _run_ytdlp(_ytdlp_base(choice) + ["--skip-download", "--dump-single-json", url], cwd=workdir, timeout=120)
    if cp.returncode != 0:
        raise RuntimeError("yt-dlp metadata failed: " + proxy.scrub(_tail(cp.stderr), choice.url))
    return json.loads(cp.stdout)


def _fmt_ts(seconds: float) -> str:
    ms = int(round(seconds * 1000))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def _safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_")[:120] or "media"


def _largest_media(workdir: Path, skip_ext: tuple[str, ...] = ()) -> Path | None:
    files = [
        p for p in workdir.iterdir()
        if p.is_file() and not p.name.endswith((".part", ".ytdl", ".json", ".vtt", ".srt", ".jpg")) and p.suffix not in skip_ext
    ]
    return max(files, key=lambda p: p.stat().st_size) if files else None


def _meta(info: dict[str, Any]) -> dict[str, Any]:
    return {
        "video_id": info.get("id"),
        "title": info.get("title"),
        "channel": info.get("channel") or info.get("uploader"),
        "channel_url": info.get("channel_url") or info.get("uploader_url"),
        "duration_seconds": info.get("duration"),
        "upload_date": info.get("upload_date"),
        "view_count": info.get("view_count"),
        "language": info.get("language"),
        "description": (info.get("description") or "")[:2000],
        "webpage_url": info.get("webpage_url"),
    }


# ---------------------------------------------------------------- subtitles
_TS = re.compile(r"(\d+):(\d{2}):(\d{2})[.,](\d{3})\s+-->\s+(\d+):(\d{2}):(\d{2})[.,](\d{3})")


def _secs(h: str, m: str, s: str, ms: str) -> float:
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000


def _vtt_segments(vtt: str) -> list[dict[str, Any]]:
    segs: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for raw in vtt.splitlines():
        m = _TS.search(raw)
        if m:
            cur = {"start": _secs(*m.group(1, 2, 3, 4)), "end": _secs(*m.group(5, 6, 7, 8)), "text": ""}
            segs.append(cur)
            continue
        if cur is None:
            continue
        line = re.sub(r"<[^>]+>", "", raw).strip()
        if not line:
            cur = None
            continue
        cur["text"] = (cur["text"] + " " + line).strip()
    out: list[dict[str, Any]] = []
    for s in segs:
        if not s["text"]:
            continue
        if out and out[-1]["text"] == s["text"]:
            out[-1]["end"] = s["end"]
            continue
        # YouTube auto-captions repeat the previous line as the first line of the next cue.
        if out and s["text"].startswith(out[-1]["text"] + " "):
            s["text"] = s["text"][len(out[-1]["text"]) + 1:]
        out.append(s)
    return out


def _segments_text(segs: list[dict[str, Any]], timestamped: bool = False) -> str:
    if timestamped:
        return "\n".join(f"[{_fmt_ts(s['start'])}] {s['text']}" for s in segs)
    lines: list[str] = []
    for s in segs:
        if not lines or lines[-1] != s["text"]:
            lines.append(s["text"])
    return "\n".join(lines)


def _fetch_subtitles(url: str, langs: list[str], workdir: str, choice: proxy.ProxyChoice,
                     info: dict[str, Any] | None = None) -> tuple[Path | None, str | None, bool]:
    """Download subtitles; returns (vtt path, language, is_auto_generated)."""
    subdir = Path(workdir) / "subs"
    subdir.mkdir(exist_ok=True)
    wanted = ",".join(f"{l}.*" if "." not in l else l for l in langs)
    cmd = _ytdlp_base(choice) + ["--skip-download", "--write-subs", "--write-auto-subs", "--sub-langs", wanted,
                                 "--sub-format", "vtt", "-o", str(subdir / "%(id)s.%(ext)s"), url]
    _run_ytdlp(cmd, cwd=workdir, timeout=300, ok=lambda cp: any(subdir.glob("*.vtt")))
    vtts = sorted(subdir.glob("*.vtt"))
    if not vtts and info is not None:
        # Fall back to any available language (manual first, then automatic).
        manual = list((info.get("subtitles") or {}).keys())
        auto = [k for k in (info.get("automatic_captions") or {}).keys() if k.endswith("-orig")] or \
            list((info.get("automatic_captions") or {}).keys())[:1]
        fallback = (manual[:1] or auto[:1])
        if fallback:
            cmd = _ytdlp_base(choice) + ["--skip-download", "--write-subs", "--write-auto-subs", "--sub-langs",
                                         fallback[0], "--sub-format", "vtt", "-o", str(subdir / "%(id)s.%(ext)s"), url]
            _run_ytdlp(cmd, cwd=workdir, timeout=300, ok=lambda cp: any(subdir.glob("*.vtt")))
            vtts = sorted(subdir.glob("*.vtt"))
    if not vtts:
        return None, None, False
    chosen = vtts[0]
    for lang in langs:
        match = [p for p in vtts if f".{lang}" in p.name]
        if match:
            chosen = match[0]
            break
    parts = chosen.name.split(".")
    lang = parts[-2] if len(parts) >= 3 else None
    manual_langs = set((info or {}).get("subtitles") or {})
    is_auto = not (lang in manual_langs) if info is not None else False
    return chosen, lang, is_auto


# ---------------------------------------------------------------- jobs
_SECRET_FIELDS = {"proxy_url"}


def _execute(kind: str, req: BaseModel, work: Any) -> dict[str, Any]:
    store = db.get_store()
    job_id = db.new_job_id()
    safe_req = {k: v for k, v in req.model_dump().items() if k not in _SECRET_FIELDS}
    store.create(job_id, {"kind": kind, "status": "queued", "request": safe_req})
    if not _job_lock.acquire(blocking=False):
        store.update(job_id, status="rejected", error="another media job is running on this instance")
        raise HTTPException(status_code=429, detail={"job_id": job_id, "error": "busy"})
    workdir = tempfile.mkdtemp(prefix=f"rota-{kind}-", dir="/tmp")
    doc: dict[str, Any] | None = None
    try:
        store.update(job_id, status="running")
        result = work(req, workdir)
        doc = store.update(job_id, status="done", result=result)
    except HTTPException:
        raise
    except subprocess.TimeoutExpired:
        doc = store.update(job_id, status="error", error=f"timed out after {JOB_TIMEOUT}s")
    except Exception as exc:  # noqa: BLE001
        doc = store.update(job_id, status="error", error=proxy.scrub(f"{type(exc).__name__}: {str(exc)[:800]}",
                                                                      getattr(req, "proxy_url", None)))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
        _job_lock.release()
    return doc or {"id": job_id, "status": "unknown"}


def _clip(req: ClipRequest, workdir: str) -> dict[str, Any]:
    if req.end <= req.start:
        raise ValueError("end must be greater than start")
    if req.end - req.start > MAX_CLIP_SECONDS:
        raise ValueError(f"clip longer than MAX_CLIP_SECONDS={MAX_CLIP_SECONDS}")
    choice = _choose(req)
    info = _probe_info(req.url, workdir, choice)
    vid = info.get("id", "video")
    section = f"*{_fmt_ts(req.start)}-{_fmt_ts(req.end)}"
    out = str(Path(workdir) / f"{vid}_%(section_start)s-%(section_end)s.%(ext)s")
    cmd = _ytdlp_base(choice) + [
        "-f", f"bv*[height<={req.max_height}][ext=mp4]+ba[ext=m4a]/b[height<={req.max_height}][ext=mp4]/b[height<={req.max_height}]/b",
        "--download-sections", section, "--force-keyframes-at-cuts",
        "--merge-output-format", "mp4", "-o", out, req.url,
    ]
    cp = _run_ytdlp(cmd, cwd=workdir, ok=lambda cp: cp.returncode == 0 and _largest_media(Path(workdir)) is not None)
    media = _largest_media(Path(workdir))
    if cp.returncode != 0 or media is None:
        raise RuntimeError("yt-dlp clip failed: " + proxy.scrub(_tail(cp.stderr), choice.url))
    final = media.with_name(_safe_name(f"{vid}_{int(req.start)}-{int(req.end)}") + ".mp4")
    if media.suffix != ".mp4":
        cp2 = _run(["ffmpeg", "-y", "-i", str(media), "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac",
                    "-movflags", "+faststart", str(final)], timeout=900)
        if cp2.returncode != 0:
            raise RuntimeError("ffmpeg convert failed: " + _tail(cp2.stderr))
    else:
        cp2 = _run(["ffmpeg", "-y", "-i", str(media), "-c", "copy", "-movflags", "+faststart", str(final)], timeout=300)
        if cp2.returncode != 0:
            final = media
    stored = storage.store_file(final, "video/mp4", req.destination, req.folder_name)
    return {"video_id": vid, "title": info.get("title"), "start": req.start, "end": req.end,
            "filename": final.name, "filesize_bytes": final.stat().st_size,
            "egress": choice.public(), **stored}


def _audio(req: AudioRequest, workdir: str) -> dict[str, Any]:
    if req.start is not None and req.end is not None and req.end <= req.start:
        raise ValueError("end must be greater than start")
    choice = _choose(req)
    info = _probe_info(req.url, workdir, choice)
    vid = info.get("id", "video")
    cmd = _ytdlp_base(choice) + ["-f", "ba/b", "-x", "--audio-format", req.audio_format,
                                 "-o", str(Path(workdir) / f"{vid}.%(ext)s")]
    if req.start is not None or req.end is not None:
        s = _fmt_ts(req.start or 0)
        e = _fmt_ts(req.end) if req.end is not None else "inf"
        cmd += ["--download-sections", f"*{s}-{e}"]
    cp = _run_ytdlp(cmd + [req.url], cwd=workdir, ok=lambda cp: cp.returncode == 0 and _largest_media(Path(workdir)) is not None)
    media = _largest_media(Path(workdir))
    if cp.returncode != 0 or media is None:
        raise RuntimeError("yt-dlp audio failed: " + proxy.scrub(_tail(cp.stderr), choice.url))
    mime = {"m4a": "audio/mp4", "mp3": "audio/mpeg", "opus": "audio/ogg"}[req.audio_format]
    stored = storage.store_file(media, mime, req.destination, req.folder_name)
    return {"video_id": vid, "title": info.get("title"), "filename": media.name,
            "filesize_bytes": media.stat().st_size, "egress": choice.public(), **stored}


def _transcript(req: TranscriptRequest, workdir: str) -> dict[str, Any]:
    choice = _choose(req)
    try:
        info = _probe_info(req.url, workdir, choice)
    except RuntimeError:
        info = None
    path, lang, is_auto = _fetch_subtitles(req.url, req.languages or ["en"], workdir, choice, info)
    if path is None:
        raise RuntimeError("no subtitles found: video has no captions in requested or fallback languages")
    segs = _vtt_segments(path.read_text(encoding="utf-8", errors="replace"))
    text = _segments_text(segs)
    stored: dict[str, Any] = {"storage": "none", "link": None}
    if storage.normalize(req.destination) != "none":
        txt = path.with_suffix(".txt")
        txt.write_text(text, encoding="utf-8")
        stored = storage.store_file(txt, "text/plain", req.destination, req.folder_name)
    return {"video_id": (info or {}).get("id"), "title": (info or {}).get("title"),
            "language": lang, "auto_generated": is_auto, "chars": len(text),
            "text": text[:200_000],
            "segments": segs[:5000] if req.timestamped else None,
            "egress": choice.public(), **stored}


def _sample_times(start: float, end: float, n: int) -> list[float]:
    if n <= 0 or end <= start:
        return []
    step = (end - start) / n
    return [round(start + step * (i + 0.5), 2) for i in range(n)]


def _keyframes(url: str, times: list[float], workdir: str, choice: proxy.ProxyChoice) -> tuple[list[dict[str, Any]], list[str]]:
    frames: list[dict[str, Any]] = []
    errors: list[str] = []
    if not times:
        return frames, errors
    fdir = Path(workdir) / "frames"
    fdir.mkdir(exist_ok=True)
    for i, t in enumerate(times):
        target = fdir / f"src_{i:02d}.jpg"
        cmd = _ytdlp_base(choice) + [
            "-f", "bv*[height<=480][ext=mp4]/bv*[height<=480]/b[height<=480]/b",
            "--download-sections", f"*{_fmt_ts(t)}-{_fmt_ts(t + 1.0)}",
            "-o", str(fdir / f"src_{i:02d}.%(ext)s"), url,
        ]
        cp = _run_ytdlp(cmd, cwd=workdir, timeout=180, ok=lambda cp: any(p.suffix not in (".part", ".ytdl") for p in fdir.glob(f"src_{i:02d}.*")))
        src = next((p for p in fdir.glob(f"src_{i:02d}.*") if p.suffix not in (".part", ".ytdl")), None)
        if src is None:
            errors.append(f"frame at {t}s: " + proxy.scrub(_tail(cp.stderr, 3), choice.url))
            continue
        out = fdir / f"frame_{i:02d}.jpg"
        fp = _run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-frames:v", "1",
                   "-vf", f"scale={FRAME_WIDTH}:-2", "-q:v", "5", str(out)], timeout=60)
        src.unlink(missing_ok=True)
        if fp.returncode != 0 or not out.exists():
            errors.append(f"frame at {t}s: ffmpeg failed")
            continue
        frames.append({"time": t, "timestamp": _fmt_ts(t), "path": out})
    return frames, errors


def _watch(req: WatchRequest, workdir: str) -> dict[str, Any]:
    choice = _choose(req)
    info = _probe_info(req.url, workdir, choice)
    duration = float(info.get("duration") or 0)
    start = float(req.start or 0)
    end = float(req.end) if req.end is not None else duration
    if duration and end > duration:
        end = duration
    if end <= start:
        raise ValueError("end must be greater than start")

    result: dict[str, Any] = {"metadata": _meta(info), "window": {"start": start, "end": end},
                              "egress": choice.public()}

    if req.include_transcript:
        langs = [req.lang] if req.lang else ["en"]
        path, lang, is_auto = _fetch_subtitles(req.url, langs, workdir, choice, info)
        if path is None:
            result["transcript"] = {"available": False, "note": "no subtitles available"}
        else:
            segs = _vtt_segments(path.read_text(encoding="utf-8", errors="replace"))
            if req.start is not None or req.end is not None:
                segs = [s for s in segs if s["end"] >= start and s["start"] <= end]
            result["transcript"] = {
                "available": True, "language": lang, "auto_generated": is_auto,
                "segments": [{"start": s["start"], "timestamp": _fmt_ts(s["start"]), "text": s["text"]} for s in segs[:5000]],
                "text": _segments_text(segs, timestamped=True)[:200_000],
            }

    frames, errors = _keyframes(req.url, _sample_times(start, end, req.max_frames), workdir, choice)
    out_frames: list[dict[str, Any]] = []
    for f in frames:
        item: dict[str, Any] = {"time": f["time"], "timestamp": f["timestamp"]}
        if req.frame_delivery == "storage" and storage.normalize(req.destination) != "none":
            item.update(storage.store_file(f["path"], "image/jpeg", req.destination, req.folder_name))
        else:
            data = f["path"].read_bytes()
            item["mime_type"] = "image/jpeg"
            item["bytes"] = len(data)
            item["data_uri"] = "data:image/jpeg;base64," + base64.b64encode(data).decode()
        out_frames.append(item)
    result["keyframes"] = out_frames
    if errors:
        result["keyframe_errors"] = errors
    return result


# ---------------------------------------------------------------- watch-to-build blueprint
def _blueprint(req: BlueprintRequest, workdir: str) -> dict[str, Any]:
    """Watch a tutorial and return a compact, prompt-cache-friendly Build Blueprint (+ optional keyframes)."""
    choice = _choose(req)
    langs = [req.lang] if req.lang else ["en"]
    egress: dict[str, Any] = choice.public()
    fallback_note: str | None = None
    info: dict[str, Any] = {}
    segs: list[dict[str, Any]] = []
    lang: str | None = None
    is_auto = False
    chapters: list[dict[str, Any]] | None = None
    frames: list[dict[str, Any]] = []
    frame_errors: list[str] = []
    try:
        info = _probe_info(req.url, workdir, choice)
        path, lang, is_auto = _fetch_subtitles(req.url, langs, workdir, choice, info)
        if path is not None:
            segs = _vtt_segments(path.read_text(encoding="utf-8", errors="replace"))
        chapters = info.get("chapters")
    except RuntimeError as exc:
        fallback_note = str(exc)[:300]
    if not segs and not info and req.allow_apify_fallback and apify_fallback.configured():
        try:
            if req.include_frames:
                fb = apify_fallback.fetch_watch(req.url, req.lang, include_frames=True, max_frames=req.max_frames)
            else:
                fb = apify_fallback.fetch_watch(req.url, req.lang)
            frames = list(fb.get("frames") or [])[:req.max_frames] if req.include_frames else []
            frame_errors = list(fb.get("frame_errors") or [])
            info = fb.get("meta") or {}
            chapters = fb.get("chapters")
            if fb.get("segments"):
                segs = [s for s in fb["segments"] if isinstance(s, dict)]
            elif fb.get("vtt"):
                segs = _vtt_segments(str(fb["vtt"]))
            lang = fb.get("sub_lang") or lang
            if fb.get("sub_auto_generated") is not None:
                is_auto = bool(fb.get("sub_auto_generated"))
            egress = {"mode": "apify-residential", "actor_id": apify_fallback.status()["actor_id"],
                      "egress_ip": fb.get("egress_ip"), "country": fb.get("egress_country"),
                      "player_client": fb.get("player_client")}
            fallback_note = None
        except apify_fallback.ApifyFallbackError as exc:
            fallback_note = f"{fallback_note or ''} | {exc}".strip(" |")
    if not info and not segs:
        raise RuntimeError("could not watch video: " + (fallback_note or "no metadata or transcript"))
    meta = _meta(info) if info else {"webpage_url": req.url}
    if req.include_frames and egress.get("mode") != "apify-residential":
        times = blueprint.frame_timestamps(float(meta.get("duration_seconds") or 0), chapters, req.max_frames)
        grabbed, frame_errors = _keyframes(req.url, times, workdir, choice)
        for f in grabbed:
            data = f["path"].read_bytes()
            s = int(round(f["time"]))
            frames.append({"timestamp_sec": f["time"], "timestamp_hms": f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}",
                           "bytes": len(data), "data_url": "data:image/jpeg;base64," + base64.b64encode(data).decode()})
    out = blueprint.build_blueprint(
        meta, segs, chapters=chapters, keyframe_times=[f["timestamp_sec"] for f in frames] or None, goal=req.goal, token_budget=req.token_budget,
        transcript_info={"available": bool(segs), "language": lang, "auto_generated": is_auto,
                         "segments": len(segs)},
    )
    out["frames"] = frames
    if frame_errors:
        out["frame_errors"] = frame_errors
    out["egress"] = egress
    out["egress_source"] = egress.get("mode")
    if fallback_note:
        out["warning"] = proxy.scrub(fallback_note, choice.url)
    out["next_steps"] = {
        "sandbox": "docker compose -f docker/sandbox/docker-compose.yml up -d (project folder mounted at /workspace/project)",
        "inspect_moment": "use watch_video or download_clip with start/end around a step timestamp when a step is unclear",
    }
    return out


# ---------------------------------------------------------------- proxy check
def _curl_ip(args: list[str]) -> tuple[str | None, str | None]:
    cp = _run(["curl", "-fsS", "-m", "20", *args, "https://api.ipify.org"], timeout=25)
    if cp.returncode == 0 and cp.stdout.strip():
        return cp.stdout.strip(), None
    return None, proxy.scrub(_tail(cp.stderr, 2)) or f"curl exit {cp.returncode}"


def proxy_status(mode: str | None = None, proxy_url: str | None = None) -> dict[str, Any]:
    ts = proxy.tailscale_socks()
    out: dict[str, Any] = {
        "configured_mode": os.environ.get("PROXY_MODE", "auto"),
        "tailscale": {"enabled": os.environ.get("TAILSCALE_ENABLED", "0") == "1",
                      "socks5": proxy.redact(ts), "socks5_port_open": proxy.port_open(ts),
                      "exit_node": os.environ.get("TAILSCALE_EXIT_NODE") or None},
        "byo_configured": bool(proxy.byo_url()),
        "request_proxy_url_allowed": os.environ.get("ALLOW_REQUEST_PROXY_URL", "0") == "1",
        "po_token_configured": bool(os.environ.get("PO_TOKEN")),
        "js_runtime": _js_runtime(),
    }
    try:
        choice = proxy.resolve(mode, proxy_url)
        out["active"] = choice.public()
    except proxy.ProxyError as exc:
        choice = None
        out["active"] = {"mode": mode or os.environ.get("PROXY_MODE", "auto"), "error": str(exc)}
    direct_ip, direct_err = _curl_ip([])
    out["direct_ip"] = direct_ip
    if direct_err:
        out["direct_error"] = direct_err
    out["proxy_ip"] = None
    if choice and choice.url:
        purl = choice.url
        if purl.startswith("socks5://"):
            purl = "socks5h://" + purl[len("socks5://"):]
        pip, perr = _curl_ip(["--proxy", purl])
        out["proxy_ip"] = pip
        out["proxy_error"] = proxy.scrub(perr, choice.url) if perr else None
    out["exit_node_active"] = bool(choice and choice.mode == "tailscale" and out["proxy_ip"]
                                   and direct_ip and out["proxy_ip"] != direct_ip)
    out["egress_ip"] = out["proxy_ip"] if (choice and choice.url) else direct_ip
    tsb = shutil.which("tailscale")
    if tsb and os.environ.get("TAILSCALE_ENABLED", "0") == "1":
        sock = os.path.join(os.environ.get("TAILSCALE_STATE_DIR", "/tmp/tailscale"), "tailscaled.sock")
        st = _run([tsb, "--socket", sock, "status", "--json"], timeout=15)
        try:
            data = json.loads(st.stdout)
            out["tailscale"]["backend_state"] = data.get("BackendState")
            out["tailscale"]["exit_node_peers"] = [p.get("HostName") for p in (data.get("Peer") or {}).values()
                                                   if p.get("ExitNode")]
        except Exception:  # noqa: BLE001
            out["tailscale"]["backend_state"] = "unknown"
    return out


# ---------------------------------------------------------------- routes
@app.get("/health", operation_id="health", summary="Health check", tags=["system"])
def health() -> dict[str, Any]:
    try:
        active = proxy.resolve().public()
    except proxy.ProxyError as exc:
        active = {"error": str(exc)}
    return {"ok": True, "service": "rota-video-plugin", "version": APP_VERSION,
            "egress": active, "js_runtime": _js_runtime(), "storage": storage.configured(),
            "mcp_endpoint": "/mcp", "apify_fallback": apify_fallback.status()}


@app.get("/proxy-check", operation_id="checkProxy", summary="Report the active proxy mode, direct IP and proxy IP",
         dependencies=[Depends(require_token)], tags=["system"])
def proxy_check_get() -> dict[str, Any]:
    return proxy_status()


@app.post("/proxy-check", operation_id="checkProxyWithOptions",
          summary="Report proxy status for a specific proxy mode",
          dependencies=[Depends(require_token)], tags=["system"])
def proxy_check_post(req: ProxyCheckRequest) -> dict[str, Any]:
    return proxy_status(req.proxy_mode, req.proxy_url)


@app.post("/watch", operation_id="watchVideo",
          summary="Watch a video: metadata, timestamped transcript and sampled keyframes",
          dependencies=[Depends(require_token)], tags=["video"])
def watch(req: WatchRequest) -> dict[str, Any]:
    return _execute("watch", req, _watch)


@app.post("/blueprint", operation_id="watchToBuildBlueprint",
          summary="Watch-to-Build: turn a YouTube tutorial into a compact build blueprint for a coding agent",
          dependencies=[Depends(require_token)], tags=["video"])
def blueprint_route(req: BlueprintRequest) -> dict[str, Any]:
    return _execute("blueprint", req, _blueprint)


@app.post("/clip", operation_id="downloadClip", summary="Download a clip between start and end seconds",
          dependencies=[Depends(require_token)], tags=["video"])
def clip(req: ClipRequest) -> dict[str, Any]:
    return _execute("clip", req, _clip)


@app.post("/audio", operation_id="downloadAudio", summary="Download the audio track (optionally a time range)",
          dependencies=[Depends(require_token)], tags=["video"])
def audio(req: AudioRequest) -> dict[str, Any]:
    return _execute("audio", req, _audio)


@app.post("/transcript", operation_id="getTranscript", summary="Get the transcript/subtitles of a video",
          dependencies=[Depends(require_token)], tags=["video"])
def transcript(req: TranscriptRequest) -> dict[str, Any]:
    return _execute("transcript", req, _transcript)


@app.get("/jobs/{job_id}", operation_id="getJob", summary="Get a job record by id",
         dependencies=[Depends(require_token)], tags=["jobs"])
def job(job_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        raise HTTPException(status_code=400, detail="invalid job id")
    doc = db.get_store().get(job_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="job not found")
    return doc


@app.get("/store", operation_id="getStoreStatus", summary="Job store backend status",
         dependencies=[Depends(require_token)], tags=["system"], include_in_schema=False)
def store_status() -> dict[str, Any]:
    return db.store_info()


# ---------------------------------------------------------------- MCP (Streamable HTTP, JSON-RPC 2.0)
MCP_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

_PROXY_PROPS = {
    "proxy_mode": {"type": "string", "enum": ["auto", "tailscale", "byo", "direct"],
                   "description": "Optional egress override."},
}
_DEST_PROP = {"destination": {"type": "string", "enum": ["auto", "none", "gcs", "gdrive", "r2"],
                              "description": "Storage destination for the output."},
              "folder_name": {"type": "string", "description": "Optional destination folder name."}}
_URL_PROP = {"url": {"type": "string", "description": "Public YouTube video URL."}}

MCP_TOOLS: list[dict[str, Any]] = [
    {"name": "watch_video",
     "description": "Watch a YouTube video: returns metadata (title, channel, duration, upload date), a timestamped "
                    "transcript and sampled keyframes as images so you can visually inspect the video.",
     "inputSchema": {"type": "object", "properties": {
         **_URL_PROP,
         "start": {"type": "number", "minimum": 0, "description": "Window start in seconds."},
         "end": {"type": "number", "description": "Window end in seconds."},
         "max_frames": {"type": "integer", "minimum": 0, "maximum": MAX_WATCH_FRAMES, "default": 6},
         "lang": {"type": "string", "description": "Preferred transcript language, e.g. en."},
         **_PROXY_PROPS}, "required": ["url"]}},
    {"name": "get_transcript",
     "description": "Get the transcript/subtitles of a YouTube video with timestamps.",
     "inputSchema": {"type": "object", "properties": {
         **_URL_PROP,
         "languages": {"type": "array", "items": {"type": "string"}, "default": ["en"]},
         **_DEST_PROP, **_PROXY_PROPS}, "required": ["url"]}},
    {"name": "download_clip",
     "description": "Download a clip of a YouTube video between start and end seconds (MP4) and store it.",
     "inputSchema": {"type": "object", "properties": {
         **_URL_PROP,
         "start": {"type": "number", "minimum": 0},
         "end": {"type": "number"},
         "max_height": {"type": "integer", "default": MAX_HEIGHT},
         **_DEST_PROP, **_PROXY_PROPS}, "required": ["url", "start", "end"]}},
    {"name": "download_audio",
     "description": "Download the audio track of a YouTube video (m4a, mp3 or opus), optionally a time range.",
     "inputSchema": {"type": "object", "properties": {
         **_URL_PROP,
         "audio_format": {"type": "string", "enum": ["m4a", "mp3", "opus"], "default": "m4a"},
         "start": {"type": "number"}, "end": {"type": "number"},
         **_DEST_PROP, **_PROXY_PROPS}, "required": ["url"]}},
    {"name": "check_proxy",
     "description": "Report the active egress proxy mode (tailscale, byo, direct), direct IP, proxy IP and exit node status.",
     "inputSchema": {"type": "object", "properties": {**_PROXY_PROPS}}},
    {"name": "watch_to_build_blueprint",
     "description": "Watch-to-Build: watch a YouTube tutorial and return a compact Build Blueprint (under ~4K tokens even "
                    "for a 35-minute video) with a static cacheable prefix, chapters, key steps with timestamps, extracted "
                    "commands/code/settings hints, preserved technical literals (hex colors, API identifiers, parameters), "
                    "keyframe timestamps and a sandbox verification checklist. Set include_frames to also get keyframe images. Use it instead "
                    "of loading the full transcript when the user wants to rebuild what a tutorial shows.",
     "inputSchema": {"type": "object", "properties": {
         **_URL_PROP,
         "goal": {"type": "string", "description": "What the user wants to build (optional)."},
         "lang": {"type": "string", "description": "Preferred transcript language, e.g. en."},
         "token_budget": {"type": "integer", "minimum": 800, "maximum": 16000, "default": 3500},
         "include_frames": {"type": "boolean", "default": False,
                            "description": "Also return tutorial keyframe images (640px JPEG)."},
         "max_frames": {"type": "integer", "minimum": 1, "maximum": 6, "default": 4},
         **_PROXY_PROPS}, "required": ["url"]}},
    {"name": "get_job",
     "description": "Get the status and result of a previous job by its id.",
     "inputSchema": {"type": "object", "properties": {"job_id": {"type": "string"}}, "required": ["job_id"]}},
]


def _strip_inline_images(result: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    images: list[dict[str, Any]] = []
    res = result.get("result")
    if isinstance(res, dict) and isinstance(res.get("keyframes"), list):
        res = dict(res)
        kfs = []
        for kf in res["keyframes"]:
            kf = dict(kf)
            uri = kf.pop("data_uri", None)
            if uri:
                images.append({"type": "image", "data": uri.split(",", 1)[1], "mimeType": "image/jpeg"})
                kf["image_block"] = len(images)
            kfs.append(kf)
        res["keyframes"] = kfs
        result = {**result, "result": res}
    if isinstance(res, dict) and isinstance(res.get("frames"), list) and res["frames"]:
        res = dict(res)
        frs = []
        for fr in res["frames"]:
            fr = dict(fr)
            url = fr.pop("data_url", None)
            if url:
                images.append({"type": "image", "data": url.split(",", 1)[1], "mimeType": "image/jpeg"})
                fr["image_block"] = len(images)
            frs.append(fr)
        res["frames"] = frs
        result = {**result, "result": res}
    return result, images


def _tool_call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    args = dict(args or {})
    try:
        if name == "watch_video":
            doc = _execute("watch", WatchRequest(**args), _watch)
            doc, images = _strip_inline_images(doc)
            content = [{"type": "text", "text": json.dumps(doc, ensure_ascii=False, default=str)}] + images
            return {"content": content, "structuredContent": doc, "isError": doc.get("status") != "done"}
        if name == "get_transcript":
            doc = _execute("transcript", TranscriptRequest(**args), _transcript)
        elif name == "download_clip":
            doc = _execute("clip", ClipRequest(**args), _clip)
        elif name == "download_audio":
            doc = _execute("audio", AudioRequest(**args), _audio)
        elif name == "watch_to_build_blueprint":
            doc = _execute("blueprint", BlueprintRequest(**args), _blueprint)
            doc, images = _strip_inline_images(doc)
            if images:
                content = [{"type": "text", "text": json.dumps(doc, ensure_ascii=False, default=str)}] + images
                return {"content": content, "structuredContent": doc, "isError": doc.get("status") != "done"}
        elif name == "check_proxy":
            doc = proxy_status(args.get("proxy_mode"), args.get("proxy_url"))
        elif name == "get_job":
            jid = str(args.get("job_id", ""))
            if not re.fullmatch(r"[0-9a-f]{32}", jid):
                raise ValueError("invalid job id")
            found = db.get_store().get(jid)
            if found is None:
                raise ValueError("job not found")
            doc = found
        else:
            return {"content": [{"type": "text", "text": f"unknown tool: {name}"}], "isError": True}
    except HTTPException as exc:
        return {"content": [{"type": "text", "text": json.dumps(exc.detail, default=str)}], "isError": True}
    except Exception as exc:  # noqa: BLE001 - validation errors etc.
        return {"content": [{"type": "text", "text": proxy.scrub(f"{type(exc).__name__}: {str(exc)[:500]}")}],
                "isError": True}
    return {"content": [{"type": "text", "text": json.dumps(doc, ensure_ascii=False, default=str)}],
            "structuredContent": doc, "isError": isinstance(doc, dict) and doc.get("status") == "error"}


def _rpc_error(id_: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


def _handle_rpc(msg: Any) -> dict[str, Any] | None:
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
        return _rpc_error(msg.get("id") if isinstance(msg, dict) else None, -32600, "invalid request")
    method, id_ = msg["method"], msg.get("id")
    is_notification = "id" not in msg
    params = msg.get("params") or {}
    if method == "initialize":
        wanted = params.get("protocolVersion")
        version = wanted if wanted in MCP_PROTOCOL_VERSIONS else MCP_PROTOCOL_VERSIONS[0]
        result: Any = {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "rota-video-plugin", "title": "Rota Video Plugin", "version": APP_VERSION},
            "instructions": "Use watch_video to see a video's transcript and keyframes, get_transcript for text, "
                            "download_clip / download_audio to save media, check_proxy for egress status. "
                            "For rebuilding a tutorial, call watch_to_build_blueprint to get a compact build plan.",
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": MCP_TOOLS}
    elif method == "tools/call":
        result = _tool_call(str(params.get("name", "")), params.get("arguments") or {})
    elif method.startswith("notifications/"):
        return None
    else:
        return None if is_notification else _rpc_error(id_, -32601, f"method not found: {method}")
    if is_notification:
        return None
    return {"jsonrpc": "2.0", "id": id_, "result": result}


@app.post("/mcp", include_in_schema=False, dependencies=[Depends(require_token)])
async def mcp_post(request: Request) -> Response:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse(_rpc_error(None, -32700, "parse error"), status_code=400)
    if isinstance(body, list):
        replies = [r for r in (_handle_rpc(m) for m in body) if r is not None]
        return JSONResponse(replies) if replies else Response(status_code=202)
    reply = _handle_rpc(body)
    if reply is None:
        return Response(status_code=202)
    return JSONResponse(reply)


@app.get("/mcp", include_in_schema=False, dependencies=[Depends(require_token)])
def mcp_get() -> Response:
    # Stateless server: no server-initiated SSE stream.
    return Response(status_code=405, headers={"Allow": "POST"})


@app.delete("/mcp", include_in_schema=False, dependencies=[Depends(require_token)])
def mcp_delete() -> Response:
    return Response(status_code=405, headers={"Allow": "POST"})


def custom_openapi() -> dict[str, Any]:
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(title=app.title, version=app.version, description=app.description, routes=app.routes)
    schema["components"] = schema.get("components", {})
    schema["components"]["securitySchemes"] = {
        "bearerAuth": {"type": "http", "scheme": "bearer",
                       "description": "API token (Secret Manager: rota-api-token)."}}
    schema["security"] = [{"bearerAuth": []}]
    public = os.environ.get("PUBLIC_BASE_URL")
    if public:
        schema["servers"] = [{"url": public.rstrip("/")}]
    schema["info"]["x-mcp-endpoint"] = "/mcp"
    app.openapi_schema = schema
    return schema


app.openapi = custom_openapi  # type: ignore[method-assign]

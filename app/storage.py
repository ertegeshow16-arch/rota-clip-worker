"""Pluggable storage destinations.

Per request "destination":
  none    no upload; results are returned inline (metadata, transcript text, base64 keyframes)
  gcs     Google Cloud Storage bucket from GCS_BUCKET; V4 signed URL when signing is possible, plus gs:// URI
  gdrive  Google Drive folder (per-request folder_name, else DEFAULT_DRIVE_FOLDER, default "Rota_Clips")
  r2      Cloudflare R2 (S3-compatible) when R2_ACCOUNT_ID (or R2_ENDPOINT), R2_ACCESS_KEY_ID,
          R2_SECRET_ACCESS_KEY and R2_BUCKET are set; returns a presigned GET URL
  auto    gdrive, then gcs, then r2 (first configured target that succeeds)

Legacy alias: "drive" == "gdrive".
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import os
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

DESTINATIONS = ("auto", "none", "gcs", "gdrive", "drive", "r2")


def default_drive_folder() -> str:
    return os.environ.get("DEFAULT_DRIVE_FOLDER") or os.environ.get("DRIVE_FOLDER_NAME") or "Rota_Clips"


def normalize(destination: str | None) -> str:
    d = (destination or "auto").lower()
    return "gdrive" if d == "drive" else d


def r2_configured() -> bool:
    return bool((os.environ.get("R2_ENDPOINT") or os.environ.get("R2_ACCOUNT_ID"))
                and os.environ.get("R2_ACCESS_KEY_ID") and os.environ.get("R2_SECRET_ACCESS_KEY")
                and os.environ.get("R2_BUCKET"))


def configured() -> dict[str, bool]:
    return {
        "gdrive": True,  # uses the runtime service account; folder must be shared with it
        "gcs": bool(os.environ.get("GCS_BUCKET")),
        "r2": r2_configured(),
    }


def _safe_folder(name: str) -> str:
    return "".join(c for c in name if c.isalnum() or c in " ._-").strip()[:100] or "Rota_Clips"


# ---------------------------------------------------------------- Google Drive
def _drive_folder_id(drive: Any, folder_name: str | None) -> str | None:
    if not folder_name and os.environ.get("DRIVE_FOLDER_ID"):
        return os.environ["DRIVE_FOLDER_ID"]
    name = _safe_folder(folder_name or default_drive_folder())
    q = f"name = '{name}' and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
    res = drive.files().list(q=q, fields="files(id,name)", pageSize=5, supportsAllDrives=True,
                             includeItemsFromAllDrives=True).execute()
    files = res.get("files", [])
    if files:
        return files[0]["id"]
    if os.environ.get("DRIVE_CREATE_FOLDER", "1") == "1":
        created = drive.files().create(body={"name": name, "mimeType": "application/vnd.google-apps.folder"},
                                       fields="id").execute()
        return created["id"]
    return None


def upload_gdrive(path: Path, mime: str, folder_name: str | None = None) -> dict[str, Any]:
    import google.auth
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/drive"])
    drive = build("drive", "v3", credentials=creds, cache_discovery=False)
    meta: dict[str, Any] = {"name": path.name}
    folder = _drive_folder_id(drive, folder_name)
    if folder:
        meta["parents"] = [folder]
    created = drive.files().create(
        body=meta, media_body=MediaFileUpload(str(path), mimetype=mime, resumable=True),
        fields="id,name,webViewLink,webContentLink", supportsAllDrives=True,
    ).execute()
    return {"storage": "gdrive", "file_id": created["id"], "folder_id": folder,
            "folder_name": _safe_folder(folder_name or default_drive_folder()),
            "link": created.get("webViewLink"), "download_link": created.get("webContentLink")}


# ---------------------------------------------------------------- GCS
def upload_gcs(path: Path, mime: str, folder_name: str | None = None) -> dict[str, Any]:
    from google.cloud import storage

    bucket_name = os.environ.get("GCS_BUCKET")
    if not bucket_name:
        raise RuntimeError("GCS_BUCKET is not configured")
    prefix = "/".join(p for p in [os.environ.get("GCS_PREFIX", "rota").strip("/"),
                                  _safe_folder(folder_name) if folder_name else ""] if p)
    blob = storage.Client().bucket(bucket_name).blob(f"{prefix}/{path.name}")
    blob.upload_from_filename(str(path), content_type=mime)
    out: dict[str, Any] = {"storage": "gcs", "bucket": bucket_name, "object": blob.name,
                           "gs_uri": f"gs://{bucket_name}/{blob.name}",
                           "link": f"gs://{bucket_name}/{blob.name}", "signed_url": None}
    try:  # needs iam.serviceAccounts.signBlob on the runtime service account
        import google.auth
        from google.auth.transport import requests as ga_requests

        creds, _ = google.auth.default()
        kwargs: dict[str, Any] = {}
        if not getattr(creds, "private_key", None) and hasattr(creds, "service_account_email"):
            creds.refresh(ga_requests.Request())
            kwargs = {"service_account_email": creds.service_account_email, "access_token": creds.token}
        hours = int(os.environ.get("GCS_SIGNED_URL_HOURS", "24"))
        out["signed_url"] = blob.generate_signed_url(expiration=dt.timedelta(hours=hours), version="v4",
                                                     credentials=creds, **kwargs)
        out["link"] = out["signed_url"]
    except Exception as exc:  # noqa: BLE001
        out["signed_url_error"] = type(exc).__name__
    return out


# ---------------------------------------------------------------- Cloudflare R2 (S3 SigV4, no boto3)
def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def _r2_presign(method: str, key: str, expires: int, payload_hash: str | None = None) -> tuple[str, str, dict[str, str]]:
    endpoint = os.environ.get("R2_ENDPOINT") or f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com"
    host = urllib.parse.urlparse(endpoint).netloc
    bucket = os.environ["R2_BUCKET"]
    ak, sk = os.environ["R2_ACCESS_KEY_ID"], os.environ["R2_SECRET_ACCESS_KEY"]
    region = os.environ.get("R2_REGION", "auto")
    now = dt.datetime.now(dt.timezone.utc)
    amz_date, date = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    scope = f"{date}/{region}/s3/aws4_request"
    canonical_uri = "/" + urllib.parse.quote(f"{bucket}/{key}", safe="/-_.~")
    if method == "PUT":
        return endpoint.rstrip("/") + canonical_uri, host, {}
    query = {
        "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
        "X-Amz-Credential": f"{ak}/{scope}",
        "X-Amz-Date": amz_date,
        "X-Amz-Expires": str(expires),
        "X-Amz-SignedHeaders": "host",
    }
    cq = "&".join(f"{urllib.parse.quote(k, safe='-_.~')}={urllib.parse.quote(v, safe='-_.~')}" for k, v in sorted(query.items()))
    canonical = f"GET\n{canonical_uri}\n{cq}\nhost:{host}\n\nhost\nUNSIGNED-PAYLOAD"
    sts = f"AWS4-HMAC-SHA256\n{amz_date}\n{scope}\n{hashlib.sha256(canonical.encode()).hexdigest()}"
    sig = _sig(sk, date, region, sts)
    return f"{endpoint.rstrip('/')}{canonical_uri}?{cq}&X-Amz-Signature={sig}", host, {}


def _sig(sk: str, date: str, region: str, sts: str) -> str:
    k = _sign(_sign(_sign(_sign(("AWS4" + sk).encode(), date), region), "s3"), "aws4_request")
    return hmac.new(k, sts.encode(), hashlib.sha256).hexdigest()


def upload_r2(path: Path, mime: str, folder_name: str | None = None) -> dict[str, Any]:
    if not r2_configured():
        raise RuntimeError("R2 is not configured (R2_ACCOUNT_ID/R2_ENDPOINT, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET)")
    prefix = "/".join(p for p in [os.environ.get("R2_PREFIX", "rota").strip("/"),
                                  _safe_folder(folder_name) if folder_name else ""] if p)
    key = f"{prefix}/{path.name}" if prefix else path.name
    endpoint = os.environ.get("R2_ENDPOINT") or f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com"
    host = urllib.parse.urlparse(endpoint).netloc
    bucket = os.environ["R2_BUCKET"]
    ak, sk = os.environ["R2_ACCESS_KEY_ID"], os.environ["R2_SECRET_ACCESS_KEY"]
    region = os.environ.get("R2_REGION", "auto")
    body = path.read_bytes()
    payload_hash = hashlib.sha256(body).hexdigest()
    now = dt.datetime.now(dt.timezone.utc)
    amz_date, date = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    scope = f"{date}/{region}/s3/aws4_request"
    canonical_uri = "/" + urllib.parse.quote(f"{bucket}/{key}", safe="/-_.~")
    headers = {"content-type": mime, "host": host, "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date}
    signed_headers = ";".join(sorted(headers))
    canonical_headers = "".join(f"{h}:{headers[h]}\n" for h in sorted(headers))
    canonical = f"PUT\n{canonical_uri}\n\n{canonical_headers}\n{signed_headers}\n{payload_hash}"
    sts = f"AWS4-HMAC-SHA256\n{amz_date}\n{scope}\n{hashlib.sha256(canonical.encode()).hexdigest()}"
    auth = f"AWS4-HMAC-SHA256 Credential={ak}/{scope}, SignedHeaders={signed_headers}, Signature={_sig(sk, date, region, sts)}"
    req = urllib.request.Request(endpoint.rstrip("/") + canonical_uri, data=body, method="PUT", headers={
        "Content-Type": mime, "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date, "Authorization": auth})
    with urllib.request.urlopen(req, timeout=300) as resp:  # noqa: S310
        if resp.status not in (200, 201):
            raise RuntimeError(f"R2 upload failed with HTTP {resp.status}")
    expires = int(os.environ.get("R2_SIGNED_URL_SECONDS", "86400"))
    url, _, _ = _r2_presign("GET", key, expires)
    out = {"storage": "r2", "bucket": bucket, "object": key, "link": url, "signed_url": url}
    if os.environ.get("R2_PUBLIC_BASE_URL"):
        out["public_url"] = os.environ["R2_PUBLIC_BASE_URL"].rstrip("/") + "/" + urllib.parse.quote(key)
        out["link"] = out["public_url"]
    return out


def store_file(path: Path, mime: str, destination: str | None, folder_name: str | None = None) -> dict[str, Any]:
    dest = normalize(destination)
    if dest == "none":
        return {"storage": "none", "link": None, "note": "upload skipped by request"}
    order = {"gdrive": ["gdrive"], "gcs": ["gcs"], "r2": ["r2"], "auto": ["gdrive", "gcs", "r2"]}.get(dest)
    if order is None:
        raise ValueError(f"unknown destination {destination}")
    errors = []
    for target in order:
        try:
            if target == "gdrive":
                return upload_gdrive(path, mime, folder_name)
            if target == "gcs":
                if not os.environ.get("GCS_BUCKET"):
                    raise RuntimeError("GCS_BUCKET is not configured")
                return upload_gcs(path, mime, folder_name)
            if target == "r2":
                return upload_r2(path, mime, folder_name)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{target}: {type(exc).__name__}: {str(exc)[:200]}")
    return {"storage": "not-uploaded", "link": None, "errors": errors,
            "note": "no upload target succeeded; the file was deleted after the job"}

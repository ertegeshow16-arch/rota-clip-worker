"""Job state store.

Primary: Cloud Firestore (free tier: 1 GiB stored, 50k reads / 20k writes / 20k deletes per day).
Fallback: local SQLite, used automatically when Firestore is disabled, not created yet,
or the client library is missing (local development and tests).

Env:
  JOB_STORE=auto|firestore|sqlite   (default auto)
  FIRESTORE_DATABASE=(default)
  FIRESTORE_COLLECTION=rota_jobs
  SQLITE_PATH=/tmp/rota_jobs.sqlite3
  GOOGLE_CLOUD_PROJECT=voltgridnews
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from typing import Any

_LOCK = threading.Lock()


def new_job_id() -> str:
    return uuid.uuid4().hex


class SQLiteStore:
    backend = "sqlite"

    def __init__(self, path: str | None = None) -> None:
        self.path = path or os.environ.get("SQLITE_PATH", "/tmp/rota_jobs.sqlite3")
        with self._conn() as c:
            c.execute(
                "CREATE TABLE IF NOT EXISTS jobs ("
                "id TEXT PRIMARY KEY, data TEXT NOT NULL, updated_at REAL NOT NULL)"
            )

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=10)

    def create(self, job_id: str, data: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        doc = {**data, "id": job_id, "created_at": now, "updated_at": now}
        with _LOCK, self._conn() as c:
            c.execute("INSERT OR REPLACE INTO jobs VALUES (?, ?, ?)", (job_id, json.dumps(doc), now))
        return doc

    def update(self, job_id: str, **fields: Any) -> dict[str, Any] | None:
        with _LOCK, self._conn() as c:
            row = c.execute("SELECT data FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                return None
            doc = json.loads(row[0])
            doc.update(fields)
            doc["updated_at"] = time.time()
            c.execute("UPDATE jobs SET data=?, updated_at=? WHERE id=?", (json.dumps(doc), doc["updated_at"], job_id))
        return doc

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._conn() as c:
            row = c.execute("SELECT data FROM jobs WHERE id=?", (job_id,)).fetchone()
        return json.loads(row[0]) if row else None


class FirestoreStore:
    backend = "firestore"

    def __init__(self) -> None:
        from google.cloud import firestore  # lazy import

        kwargs: dict[str, Any] = {}
        if os.environ.get("GOOGLE_CLOUD_PROJECT"):
            kwargs["project"] = os.environ["GOOGLE_CLOUD_PROJECT"]
        database = os.environ.get("FIRESTORE_DATABASE", "(default)")
        self._client = firestore.Client(database=database, **kwargs)
        self._col = self._client.collection(os.environ.get("FIRESTORE_COLLECTION", "rota_jobs"))
        # Probe once so a missing database falls back to SQLite at startup, not mid-request.
        next(iter(self._col.limit(1).stream()), None)

    def create(self, job_id: str, data: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        doc = {**data, "id": job_id, "created_at": now, "updated_at": now}
        self._col.document(job_id).set(doc)
        return doc

    def update(self, job_id: str, **fields: Any) -> dict[str, Any] | None:
        ref = self._col.document(job_id)
        if not ref.get().exists:
            return None
        ref.update({**fields, "updated_at": time.time()})
        return ref.get().to_dict()

    def get(self, job_id: str) -> dict[str, Any] | None:
        snap = self._col.document(job_id).get()
        return snap.to_dict() if snap.exists else None


_store: SQLiteStore | FirestoreStore | None = None
_fallback_reason: str | None = None


def get_store() -> SQLiteStore | FirestoreStore:
    global _store, _fallback_reason
    if _store is not None:
        return _store
    mode = os.environ.get("JOB_STORE", "auto").lower()
    if mode in ("auto", "firestore"):
        try:
            _store = FirestoreStore()
            return _store
        except Exception as exc:  # noqa: BLE001 - any failure means fall back
            _fallback_reason = f"{type(exc).__name__}: {str(exc)[:200]}"
            if mode == "firestore":
                raise
    _store = SQLiteStore()
    return _store


def store_info() -> dict[str, Any]:
    s = get_store()
    return {"backend": s.backend, "fallback_reason": _fallback_reason}

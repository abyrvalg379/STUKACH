# -*- coding: utf-8 -*-
"""Persistent cache store for incremental runs (SQLite, stdlib only).

The core owns the container contract — schema version, record layout, eviction
— so the three DCC adapters share one implementation.  The *path* belongs to
the adapter: Blender passes a user-cache directory, headless CI passes a temp
directory (or None to disable caching entirely).

Records are content-addressed: a key is the digest computed by
:mod:`stukach_core.incremental`, never a scene path or an object id, so a wrong
reuse cannot come from a moved or renamed file — at worst it is a miss.

Layout::

    meta(key TEXT PRIMARY KEY, value TEXT)        -- schema, core_version
    records(key TEXT PRIMARY KEY, payload BLOB, size INTEGER, last_used REAL)

A schema bump drops the records table contents on open.  The core version is
recorded for diagnostics only: it already feeds every key through the ruleset
digest, so stale rows simply never match.
"""
from __future__ import annotations

import os
import sqlite3
import time
from typing import Optional

from . import incremental as inc

DEFAULT_MAX_BYTES = 512 * 1024 * 1024
_PRUNE_BATCH = 256


class DictStore:
    """In-memory store with the same interface — tests and dry runs."""

    def __init__(self):
        self.data = {}
        self.hits = 0
        self.misses = 0

    def get(self, key: str) -> Optional[bytes]:
        blob = self.data.get(key)
        if blob is None:
            self.misses += 1
        else:
            self.hits += 1
        return blob

    def put(self, key: str, payload: bytes) -> None:
        self.data[key] = payload

    def clear(self) -> None:
        self.data.clear()
        self.hits = self.misses = 0

    def __len__(self) -> int:
        return len(self.data)

    def __contains__(self, key) -> bool:
        return key in self.data


class CacheStore:
    """SQLite-backed store.  Use as a context manager."""

    def __init__(self, path, max_bytes: int = DEFAULT_MAX_BYTES):
        self.path = str(path)
        parent = os.path.dirname(os.path.abspath(self.path))
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        self.max_bytes = int(max_bytes)
        self._db = sqlite3.connect(self.path, timeout=30.0)
        for pragma in ("journal_mode=WAL", "synchronous=NORMAL",
                       "temp_store=MEMORY"):
            try:
                self._db.execute("PRAGMA " + pragma)
            except sqlite3.DatabaseError:
                pass
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS meta("
            "key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS records("
            "key TEXT PRIMARY KEY, payload BLOB NOT NULL, "
            "size INTEGER NOT NULL, last_used REAL NOT NULL)")
        self._ensure_schema()
        self._db.commit()

    # ── schema ─────────────────────────────────────────────────────────
    def _meta(self, key: str) -> Optional[str]:
        row = self._db.execute("SELECT value FROM meta WHERE key=?",
                               (key,)).fetchone()
        return row[0] if row else None

    def _set_meta(self, key: str, value: str) -> None:
        self._db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?,?)",
                         (key, value))

    def _ensure_schema(self) -> None:
        stored = self._meta("schema")
        if stored != str(inc.SCHEMA):
            self._db.execute("DELETE FROM records")
            self._set_meta("schema", str(inc.SCHEMA))
        self._set_meta("core_version", inc.CORE_VERSION)

    # ── records ────────────────────────────────────────────────────────
    def get(self, key: str) -> Optional[bytes]:
        row = self._db.execute("SELECT payload FROM records WHERE key=?",
                               (key,)).fetchone()
        if row is None:
            return None
        self._db.execute("UPDATE records SET last_used=? WHERE key=?",
                         (time.time(), key))
        return bytes(row[0])

    def put(self, key: str, payload: bytes) -> None:
        payload = bytes(payload)
        self._db.execute(
            "INSERT OR REPLACE INTO records(key, payload, size, last_used) "
            "VALUES(?,?,?,?)", (key, payload, len(payload), time.time()))

    def commit(self) -> None:
        self._db.commit()

    # ── maintenance ────────────────────────────────────────────────────
    def total_bytes(self) -> int:
        row = self._db.execute("SELECT COALESCE(SUM(size), 0) "
                               "FROM records").fetchone()
        return int(row[0])

    def __len__(self) -> int:
        row = self._db.execute("SELECT COUNT(*) FROM records").fetchone()
        return int(row[0])

    def prune(self, max_bytes: Optional[int] = None) -> int:
        """Drop least-recently-used rows until the store fits *max_bytes*.
        Returns the number of dropped records."""
        limit = self.max_bytes if max_bytes is None else int(max_bytes)
        dropped = 0
        total = self.total_bytes()
        while total > limit:
            rows = self._db.execute(
                "SELECT key, size FROM records ORDER BY last_used ASC "
                "LIMIT ?", (_PRUNE_BATCH,)).fetchall()
            if not rows:
                break
            for key, size in rows:
                self._db.execute("DELETE FROM records WHERE key=?", (key,))
                total -= int(size)
                dropped += 1
            self._db.commit()
        return dropped

    def clear(self) -> None:
        self._db.execute("DELETE FROM records")
        self._db.commit()

    def close(self) -> None:
        try:
            self._db.commit()
        finally:
            self._db.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

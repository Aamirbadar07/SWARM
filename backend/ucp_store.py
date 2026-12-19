"""Isolated persistence for SWARM UCP 2026-08-25 checkout orchestration and redacted traces.

Strictly separated from sandbox `sessions` and `live_*` tables/collections.
Server-side trace redaction is enforced inside `append_trace` BEFORE any bytes are stored.
"""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text

from backend.ucp_signing import redact_trace_payload

MAX_TRACES_PER_SESSION = 200


def _empty_ucp_doc(sid: str) -> dict[str, Any]:
    return {
        "session_id": sid,
        "plan_rev": 0,
        "discovery": {},
        "checkouts": {},
        "history": [],
        "approval": None,
        "partial_outcome": {
            "state": "none",
            "succeeded": [],
            "failed": [],
            "uncertain": [],
            "summary": "",
        },
        "updated": time.time(),
    }


class UcpSqlStore:
    """SQLite / PostgreSQL store for UCP state and owner-scoped redacted protocol traces."""

    def __init__(self, engine):
        self.engine = engine
        self.kind = engine.dialect.name
        with self.engine.begin() as conn:
            conn.exec_driver_sql(
                """CREATE TABLE IF NOT EXISTS ucp_state(
                    owner TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    updated REAL NOT NULL,
                    data_json TEXT NOT NULL,
                    PRIMARY KEY (owner, session_id)
                )"""
            )
            conn.exec_driver_sql(
                """CREATE TABLE IF NOT EXISTS ucp_traces(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    owner TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    plan_rev INTEGER NOT NULL DEFAULT 0,
                    ts REAL NOT NULL,
                    data_json TEXT NOT NULL
                )"""
                if self.kind == "sqlite"
                else """CREATE TABLE IF NOT EXISTS ucp_traces(
                    id SERIAL PRIMARY KEY,
                    owner TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    plan_rev INTEGER NOT NULL DEFAULT 0,
                    ts REAL NOT NULL,
                    data_json TEXT NOT NULL
                )"""
            )

    def load_state(self, owner: str, sid: str) -> dict[str, Any]:
        with self.engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT data_json FROM ucp_state WHERE owner = :o AND session_id = :s"
                ),
                {"o": owner, "s": sid},
            ).fetchone()
            return json.loads(row[0]) if row else _empty_ucp_doc(sid)

    def save_state(self, owner: str, sid: str, doc: dict[str, Any]) -> dict[str, Any]:
        doc["updated"] = time.time()
        payload = json.dumps(doc)
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO ucp_state(owner, session_id, updated, data_json) "
                    "VALUES (:o, :s, :u, :d) "
                    "ON CONFLICT(owner, session_id) DO UPDATE SET updated=:u, data_json=:d"
                ),
                {"o": owner, "s": sid, "u": doc["updated"], "d": payload},
            )
        return doc

    def append_trace(
        self, owner: str, sid: str, plan_rev: int, trace: dict[str, Any]
    ) -> dict[str, Any]:
        sanitized = redact_trace_payload(trace)
        ts = float(sanitized.get("ts") or time.time())
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO ucp_traces(owner, session_id, plan_rev, ts, data_json) "
                    "VALUES (:o, :s, :r, :t, :d)"
                ),
                {
                    "o": owner,
                    "s": sid,
                    "r": int(plan_rev),
                    "t": ts,
                    "d": json.dumps(sanitized),
                },
            )
            # Bounded retention per session
            rows = conn.execute(
                text(
                    "SELECT id FROM ucp_traces WHERE owner = :o AND session_id = :s "
                    "ORDER BY id DESC LIMIT 1 OFFSET :off"
                ),
                {"o": owner, "s": sid, "off": MAX_TRACES_PER_SESSION},
            ).fetchall()
            if rows:
                cutoff = int(rows[0][0])
                conn.execute(
                    text(
                        "DELETE FROM ucp_traces WHERE owner = :o AND session_id = :s AND id <= :c"
                    ),
                    {"o": owner, "s": sid, "c": cutoff},
                )
        return sanitized

    def list_traces(
        self, owner: str, sid: str, *, limit: int = MAX_TRACES_PER_SESSION
    ) -> list[dict[str, Any]]:
        with self.engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT id, data_json FROM ucp_traces "
                    "WHERE owner = :o AND session_id = :s ORDER BY id DESC LIMIT :lim"
                ),
                {"o": owner, "s": sid, "lim": min(limit, MAX_TRACES_PER_SESSION)},
            ).fetchall()
        out = []
        for row_id, raw in reversed(rows):
            item = json.loads(raw)
            item["seq"] = int(row_id)
            out.append(item)
        return out


class UcpFirestoreStore:
    """Isolated Cloud Firestore store for UCP state and redacted traces."""

    def __init__(self, client):
        self.client = client
        self.state_col = os.getenv("SWARM_FS_UCP_STATE", "swarm_ucp_state")
        self.trace_col = os.getenv("SWARM_FS_UCP_TRACES", "swarm_ucp_traces")

    @staticmethod
    def _doc_id(owner: str, sid: str) -> str:
        return f"{owner}__{sid}"

    def load_state(self, owner: str, sid: str) -> dict[str, Any]:
        snap = (
            self.client.collection(self.state_col)
            .document(self._doc_id(owner, sid))
            .get()
        )
        if not snap.exists:
            return _empty_ucp_doc(sid)
        rec = snap.to_dict() or {}
        if rec.get("owner") != owner:
            return _empty_ucp_doc(sid)
        return json.loads(rec["data_json"])

    def save_state(self, owner: str, sid: str, doc: dict[str, Any]) -> dict[str, Any]:
        from google.cloud import firestore

        doc["updated"] = time.time()
        ref = self.client.collection(self.state_col).document(self._doc_id(owner, sid))
        ttl_exp = datetime.now(UTC) + timedelta(days=7)
        txn = self.client.transaction()

        @firestore.transactional
        def _write(transaction):
            snap = ref.get(transaction=transaction)
            if snap.exists and (snap.to_dict() or {}).get("owner") != owner:
                raise PermissionError("Session ownership mismatch")
            transaction.set(
                ref,
                {
                    "owner": owner,
                    "session_id": sid,
                    "updated": doc["updated"],
                    "ttl_expire_at": ttl_exp,
                    "data_json": json.dumps(doc),
                },
            )

        _write(txn)
        return doc

    def append_trace(
        self, owner: str, sid: str, plan_rev: int, trace: dict[str, Any]
    ) -> dict[str, Any]:
        from google.cloud import firestore

        sanitized = redact_trace_payload(trace)
        ref = self.client.collection(self.trace_col).document(self._doc_id(owner, sid))
        ttl_exp = datetime.now(UTC) + timedelta(days=7)
        txn = self.client.transaction()

        @firestore.transactional
        def _append(transaction):
            snap = ref.get(transaction=transaction)
            items: list[dict[str, Any]] = []
            if snap.exists:
                rec = snap.to_dict() or {}
                if rec.get("owner") != owner:
                    raise PermissionError("Trace ownership mismatch")
                items = json.loads(rec.get("traces_json") or "[]")
            entry = dict(sanitized)
            entry["seq"] = (items[-1].get("seq", len(items)) + 1) if items else 1
            entry["plan_rev"] = int(plan_rev)
            items.append(entry)
            if len(items) > MAX_TRACES_PER_SESSION:
                items = items[-MAX_TRACES_PER_SESSION:]
            transaction.set(
                ref,
                {
                    "owner": owner,
                    "session_id": sid,
                    "updated": time.time(),
                    "ttl_expire_at": ttl_exp,
                    "traces_json": json.dumps(items),
                },
            )
            return entry

        return _append(txn)

    def list_traces(
        self, owner: str, sid: str, *, limit: int = MAX_TRACES_PER_SESSION
    ) -> list[dict[str, Any]]:
        snap = (
            self.client.collection(self.trace_col)
            .document(self._doc_id(owner, sid))
            .get()
        )
        if not snap.exists:
            return []
        rec = snap.to_dict() or {}
        if rec.get("owner") != owner:
            return []
        items = json.loads(rec.get("traces_json") or "[]")
        return items[-min(limit, MAX_TRACES_PER_SESSION) :]


def build_ucp_store(primary_store) -> UcpSqlStore | UcpFirestoreStore:
    if hasattr(primary_store, "engine") and primary_store.engine is not None:
        return UcpSqlStore(primary_store.engine)
    return UcpFirestoreStore(primary_store.client)

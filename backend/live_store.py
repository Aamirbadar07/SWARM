"""Isolated persistence and at-rest token encryption for SWARM Live Price Comparison.

Strictly separated from sandbox `sessions` and `usage_limits` tables/collections so
live price comparisons can never mutate, overwrite, or leak into sandbox orders.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import secrets
import time
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from sqlalchemy import text

logger = logging.getLogger("swarm.live_store")

# Ephemeral dev-only secret used strictly when SWARM_DEPLOYED != 1 and no explicit secret is configured.
_DEV_FALLBACK_KEY = secrets.token_bytes(32)


class LiveStoreSecurityError(RuntimeError):
    """Raised when deployed mode lacks server-managed encryption configuration."""


def _is_deployed() -> bool:
    return os.getenv("SWARM_DEPLOYED", "0").strip() == "1"


def _fernet() -> Fernet:
    raw = os.getenv("SWARM_LIVE_TOKEN_SECRET", "").strip()
    if raw:
        digest = hashlib.sha256(raw.encode("utf-8")).digest()
        return Fernet(base64.urlsafe_b64encode(digest))
    if _is_deployed():
        raise LiveStoreSecurityError(
            "SWARM_LIVE_TOKEN_SECRET must be configured from Secret Manager in deployed mode."
        )
    return Fernet(base64.urlsafe_b64encode(_DEV_FALLBACK_KEY))


def encrypt_secret_payload(payload: dict[str, Any]) -> str:
    data = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return _fernet().encrypt(data).decode("ascii")


def decrypt_secret_payload(ciphertext: str) -> dict[str, Any]:
    try:
        raw = _fernet().decrypt(ciphertext.encode("ascii"))
    except InvalidToken as exc:
        raise LiveStoreSecurityError(
            "Stored provider credentials cannot be decrypted. Reconnect provider."
        ) from exc
    return json.loads(raw.decode("utf-8"))


class LiveSqlStore:
    """SQLite WAL / PostgreSQL store for isolated live comparison data."""

    def __init__(self, engine):
        self.engine = engine
        self.kind = engine.dialect.name
        with self.engine.begin() as conn:
            conn.exec_driver_sql(
                """CREATE TABLE IF NOT EXISTS live_connections(
                    owner TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL,
                    meta_json TEXT NOT NULL,
                    token_enc TEXT,
                    updated REAL NOT NULL,
                    PRIMARY KEY (owner, provider)
                )"""
            )
            conn.exec_driver_sql(
                """CREATE TABLE IF NOT EXISTS live_oauth_tx(
                    tx_id TEXT PRIMARY KEY,
                    state TEXT NOT NULL UNIQUE,
                    owner TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    data_enc TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    consumed INTEGER NOT NULL DEFAULT 0
                )"""
            )
            conn.exec_driver_sql(
                """CREATE TABLE IF NOT EXISTS live_comparisons(
                    id TEXT PRIMARY KEY,
                    owner TEXT NOT NULL,
                    updated REAL NOT NULL,
                    data_json TEXT NOT NULL
                )"""
            )
            conn.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS idx_live_cmp_owner ON live_comparisons(owner)"
            )

    # ---- OAuth short-lived single-use transactions ----

    def create_oauth_tx(
        self,
        *,
        tx_id: str,
        state: str,
        owner: str,
        provider: str,
        payload: dict[str, Any],
        expires_at: float,
    ) -> None:
        enc = encrypt_secret_payload(payload)
        now = time.time()
        with self.engine.begin() as c:
            c.execute(
                text("DELETE FROM live_oauth_tx WHERE expires_at < :now"),
                {"now": now},
            )
            c.execute(
                text(
                    "INSERT INTO live_oauth_tx(tx_id, state, owner, provider, data_enc, expires_at, consumed)"
                    " VALUES (:tx, :st, :ow, :pr, :enc, :exp, 0)"
                ),
                {
                    "tx": tx_id,
                    "st": state,
                    "ow": owner,
                    "pr": provider,
                    "enc": enc,
                    "exp": expires_at,
                },
            )

    def bind_oauth_callback(
        self,
        *,
        state: str,
        provider: str,
        code: str | None,
        error: str | None,
        error_description: str | None,
    ) -> str | None:
        """Record authorization code on an unconsumed, unexpired state without authenticating owner yet."""
        now = time.time()
        with self.engine.connect() as c:
            if self.kind == "sqlite":
                c.exec_driver_sql("BEGIN IMMEDIATE")
            row = c.execute(
                text(
                    "SELECT tx_id, provider, data_enc, expires_at, consumed FROM live_oauth_tx WHERE state=:st"
                    + ("" if self.kind == "sqlite" else " FOR UPDATE")
                ),
                {"st": state},
            ).fetchone()
            if not row:
                c.rollback()
                return None
            tx_id, rec_provider, data_enc, expires_at, consumed = row
            if consumed or rec_provider != provider or float(expires_at) < now:
                c.rollback()
                return None
            data = decrypt_secret_payload(data_enc)
            if data.get("callback_received"):
                # Prevent replay of callback URL with the same state.
                c.rollback()
                return None
            data["callback_received"] = True
            data["code"] = code or ""
            data["oauth_error"] = error or ""
            data["oauth_error_description"] = (error_description or "")[:240]
            new_enc = encrypt_secret_payload(data)
            c.execute(
                text("UPDATE live_oauth_tx SET data_enc=:enc WHERE tx_id=:tx"),
                {"enc": new_enc, "tx": tx_id},
            )
            c.commit()
            return str(tx_id)

    def consume_oauth_tx(
        self, *, tx_id: str, owner: str, provider: str
    ) -> dict[str, Any]:
        """Atomically validate owner + provider + TTL + single-use and mark consumed."""
        now = time.time()
        with self.engine.connect() as c:
            if self.kind == "sqlite":
                c.exec_driver_sql("BEGIN IMMEDIATE")
            row = c.execute(
                text(
                    "SELECT owner, provider, data_enc, expires_at, consumed FROM live_oauth_tx WHERE tx_id=:tx"
                    + ("" if self.kind == "sqlite" else " FOR UPDATE")
                ),
                {"tx": tx_id},
            ).fetchone()
            if not row:
                c.rollback()
                raise HTTPException(
                    400, "OAuth transaction not found or expired. Start Connect again."
                )
            rec_owner, rec_provider, data_enc, expires_at, consumed = row
            if consumed:
                c.rollback()
                raise HTTPException(
                    409, "OAuth transaction already used. Replay rejected."
                )
            if float(expires_at) < now:
                c.execute(
                    text("UPDATE live_oauth_tx SET consumed=1 WHERE tx_id=:tx"),
                    {"tx": tx_id},
                )
                c.commit()
                raise HTTPException(
                    400, "OAuth authorization expired. Start Connect again."
                )
            if rec_owner != owner:
                c.rollback()
                raise HTTPException(
                    403,
                    "Browser session mismatch. Complete sign-in in the same browser window.",
                )
            if rec_provider != provider:
                c.rollback()
                raise HTTPException(
                    400, "Provider mismatch for OAuth completion. Rejected."
                )
            data = decrypt_secret_payload(data_enc)
            if not data.get("callback_received"):
                c.rollback()
                raise HTTPException(400, "OAuth callback has not been received yet.")
            c.execute(
                text("UPDATE live_oauth_tx SET consumed=1 WHERE tx_id=:tx"),
                {"tx": tx_id},
            )
            c.commit()
            return data

    # ---- Per-owner provider connections ----

    def save_connection(
        self,
        *,
        owner: str,
        provider: str,
        status: str,
        meta: dict[str, Any],
        tokens: dict[str, Any] | None,
    ) -> dict[str, Any]:
        now = time.time()
        token_enc = encrypt_secret_payload(tokens) if tokens else None
        with self.engine.connect() as c:
            if self.kind == "sqlite":
                c.exec_driver_sql("BEGIN IMMEDIATE")
            cur = c.execute(
                text(
                    "SELECT version FROM live_connections WHERE owner=:ow AND provider=:pr"
                ),
                {"ow": owner, "pr": provider},
            ).scalar()
            version = int(cur) + 1 if cur is not None else 1
            if cur is None:
                c.execute(
                    text(
                        "INSERT INTO live_connections(owner, provider, version, status, meta_json, token_enc, updated)"
                        " VALUES (:ow, :pr, :v, :st, :m, :t, :u)"
                    ),
                    {
                        "ow": owner,
                        "pr": provider,
                        "v": version,
                        "st": status,
                        "m": json.dumps(meta),
                        "t": token_enc,
                        "u": now,
                    },
                )
            else:
                c.execute(
                    text(
                        "UPDATE live_connections SET version=:v, status=:st, meta_json=:m, token_enc=:t, updated=:u"
                        " WHERE owner=:ow AND provider=:pr"
                    ),
                    {
                        "ow": owner,
                        "pr": provider,
                        "v": version,
                        "st": status,
                        "m": json.dumps(meta),
                        "t": token_enc,
                        "u": now,
                    },
                )
            c.commit()
        return {
            "provider": provider,
            "version": version,
            "status": status,
            "meta": meta,
            "updated": now,
        }

    def get_connection(
        self, owner: str, provider: str, *, include_tokens: bool = False
    ) -> dict[str, Any] | None:
        with self.engine.connect() as c:
            row = c.execute(
                text(
                    "SELECT version, status, meta_json, token_enc, updated"
                    " FROM live_connections WHERE owner=:ow AND provider=:pr"
                ),
                {"ow": owner, "pr": provider},
            ).fetchone()
        if not row:
            return None
        version, status, meta_json, token_enc, updated = row
        out: dict[str, Any] = {
            "provider": provider,
            "version": int(version),
            "status": str(status),
            "meta": json.loads(meta_json),
            "updated": float(updated),
        }
        if include_tokens:
            out["tokens"] = decrypt_secret_payload(token_enc) if token_enc else None
        return out

    def list_connections(self, owner: str) -> dict[str, dict[str, Any]]:
        with self.engine.connect() as c:
            rows = c.execute(
                text(
                    "SELECT provider, version, status, meta_json, updated"
                    " FROM live_connections WHERE owner=:ow"
                ),
                {"ow": owner},
            ).fetchall()
        return {
            str(pr): {
                "provider": str(pr),
                "version": int(v),
                "status": str(st),
                "meta": json.loads(m),
                "updated": float(u),
            }
            for pr, v, st, m, u in rows
        }

    def disconnect_provider(self, owner: str, provider: str) -> dict[str, Any] | None:
        """Clear tokens immediately, bump version so in-flight calls cannot restore them, return old tokens for revoke."""
        now = time.time()
        old_tokens: dict[str, Any] | None = None
        with self.engine.connect() as c:
            if self.kind == "sqlite":
                c.exec_driver_sql("BEGIN IMMEDIATE")
            row = c.execute(
                text(
                    "SELECT version, token_enc FROM live_connections WHERE owner=:ow AND provider=:pr"
                ),
                {"ow": owner, "pr": provider},
            ).fetchone()
            if row:
                version, token_enc = row
                if token_enc:
                    try:
                        old_tokens = decrypt_secret_payload(token_enc)
                    except LiveStoreSecurityError:
                        old_tokens = None
                c.execute(
                    text(
                        "UPDATE live_connections SET version=:v, status='disconnected', meta_json=:m, token_enc=NULL, updated=:u"
                        " WHERE owner=:ow AND provider=:pr"
                    ),
                    {
                        "v": int(version) + 1,
                        "m": json.dumps({"disconnected_at": now}),
                        "u": now,
                        "ow": owner,
                        "pr": provider,
                    },
                )
            # Invalidate any unconsumed OAuth tx for this owner+provider.
            c.execute(
                text(
                    "UPDATE live_oauth_tx SET consumed=1 WHERE owner=:ow AND provider=:pr AND consumed=0"
                ),
                {"ow": owner, "pr": provider},
            )
            c.commit()
        return old_tokens

    def update_connection_tokens_if_version(
        self,
        *,
        owner: str,
        provider: str,
        expected_version: int,
        tokens: dict[str, Any],
    ) -> bool:
        """Prevent an in-flight token refresh from restoring credentials after disconnect."""
        now = time.time()
        enc = encrypt_secret_payload(tokens)
        with self.engine.begin() as c:
            res = c.execute(
                text(
                    "UPDATE live_connections SET token_enc=:t, updated=:u"
                    " WHERE owner=:ow AND provider=:pr AND version=:v AND status='connected'"
                ),
                {
                    "t": enc,
                    "u": now,
                    "ow": owner,
                    "pr": provider,
                    "v": expected_version,
                },
            )
            return res.rowcount > 0

    # ---- Isolated Live Comparison Sessions ----

    def create_comparison(self, owner: str, doc: dict[str, Any]) -> dict[str, Any]:
        with self.engine.begin() as c:
            c.execute(
                text(
                    "INSERT INTO live_comparisons(id, owner, updated, data_json) VALUES (:i, :o, :u, :d)"
                ),
                {
                    "i": doc["id"],
                    "o": owner,
                    "u": doc["updated"],
                    "d": json.dumps(doc),
                },
            )
        return doc

    def load_comparison(self, owner: str, cid: str) -> dict[str, Any]:
        with self.engine.connect() as c:
            row = c.execute(
                text("SELECT data_json FROM live_comparisons WHERE id=:i AND owner=:o"),
                {"i": cid, "o": owner},
            ).scalar()
        if not row:
            raise HTTPException(404, "Live comparison session unavailable")
        return json.loads(row)

    def list_comparisons(self, owner: str) -> list[dict[str, Any]]:
        with self.engine.connect() as c:
            rows = c.execute(
                text(
                    "SELECT data_json FROM live_comparisons WHERE owner=:o ORDER BY updated DESC LIMIT 20"
                ),
                {"o": owner},
            ).scalars()
            return [json.loads(r) for r in rows]

    def mutate_comparison(self, owner: str, cid: str, fn):
        with self.engine.connect() as c:
            if self.kind == "sqlite":
                c.exec_driver_sql("BEGIN IMMEDIATE")
            row = c.execute(
                text(
                    "SELECT data_json FROM live_comparisons WHERE id=:i AND owner=:o"
                    + ("" if self.kind == "sqlite" else " FOR UPDATE")
                ),
                {"i": cid, "o": owner},
            ).scalar()
            if not row:
                c.rollback()
                raise HTTPException(404, "Live comparison session unavailable")
            d = json.loads(row)
            result = fn(d)
            c.execute(
                text(
                    "UPDATE live_comparisons SET updated=:u, data_json=:d WHERE id=:i AND owner=:o"
                ),
                {
                    "u": d.get("updated", time.time()),
                    "d": json.dumps(d),
                    "i": cid,
                    "o": owner,
                },
            )
            c.commit()
            return d if result is None else result

    def invalidate_comparisons_for_provider(self, owner: str, provider: str) -> None:
        """Clear cached offers & recommendations referencing a disconnected provider."""
        now = time.time()
        with self.engine.connect() as c:
            if self.kind == "sqlite":
                c.exec_driver_sql("BEGIN IMMEDIATE")
            rows = c.execute(
                text("SELECT id, data_json FROM live_comparisons WHERE owner=:o"),
                {"o": owner},
            ).fetchall()
            for cid, data_json in rows:
                d = json.loads(data_json)
                changed = False
                if provider in d.get("selected_destinations", {}):
                    d["selected_destinations"].pop(provider, None)
                    changed = True
                if provider in d.get("offers_by_provider", {}):
                    d["offers_by_provider"].pop(provider, None)
                    changed = True
                if d.get("result") is not None:
                    d["result"] = None
                    d["diff"] = None
                    changed = True
                if changed:
                    d["rev"] = int(d.get("rev", 1)) + 1
                    d["updated"] = now
                    c.execute(
                        text(
                            "UPDATE live_comparisons SET updated=:u, data_json=:d WHERE id=:i AND owner=:o"
                        ),
                        {"u": now, "d": json.dumps(d), "i": cid, "o": owner},
                    )
            c.commit()


class LiveFirestoreStore:
    """Cloud Firestore Native backing store for multi-worker / Cloud Run deployments."""

    def __init__(self, client):
        self.client = client
        self.kind = "firestore"
        self.conn_col = os.getenv("SWARM_FS_LIVE_CONN", "swarm_live_connections")
        self.tx_col = os.getenv("SWARM_FS_LIVE_TX", "swarm_live_oauth_tx")
        self.cmp_col = os.getenv("SWARM_FS_LIVE_CMP", "swarm_live_comparisons")

    def _conn_id(self, owner: str, provider: str) -> str:
        return f"{owner}__{provider}"

    def create_oauth_tx(
        self,
        *,
        tx_id: str,
        state: str,
        owner: str,
        provider: str,
        payload: dict[str, Any],
        expires_at: float,
    ) -> None:
        enc = encrypt_secret_payload(payload)
        self.client.collection(self.tx_col).document(tx_id).set(
            {
                "tx_id": tx_id,
                "state": state,
                "owner": owner,
                "provider": provider,
                "data_enc": enc,
                "expires_at": expires_at,
                "consumed": False,
            }
        )

    def bind_oauth_callback(
        self,
        *,
        state: str,
        provider: str,
        code: str | None,
        error: str | None,
        error_description: str | None,
    ) -> str | None:
        from google.cloud import firestore
        from google.cloud.firestore_v1.base_query import FieldFilter

        snaps = list(
            self.client.collection(self.tx_col)
            .where(filter=FieldFilter("state", "==", state))
            .limit(1)
            .stream()
        )
        if not snaps:
            return None
        ref = snaps[0].reference
        now = time.time()
        txn = self.client.transaction()

        @firestore.transactional
        def _bind(transaction):
            snap = ref.get(transaction=transaction)
            if not snap.exists:
                return None
            rec = snap.to_dict() or {}
            if (
                rec.get("consumed")
                or rec.get("provider") != provider
                or float(rec.get("expires_at", 0)) < now
            ):
                return None
            data = decrypt_secret_payload(rec["data_enc"])
            if data.get("callback_received"):
                return None
            data["callback_received"] = True
            data["code"] = code or ""
            data["oauth_error"] = error or ""
            data["oauth_error_description"] = (error_description or "")[:240]
            transaction.update(ref, {"data_enc": encrypt_secret_payload(data)})
            return str(rec["tx_id"])

        return _bind(txn)

    def consume_oauth_tx(
        self, *, tx_id: str, owner: str, provider: str
    ) -> dict[str, Any]:
        from google.cloud import firestore

        ref = self.client.collection(self.tx_col).document(tx_id)
        now = time.time()
        txn = self.client.transaction()

        @firestore.transactional
        def _consume(transaction):
            snap = ref.get(transaction=transaction)
            if not snap.exists:
                raise HTTPException(
                    400, "OAuth transaction not found or expired. Start Connect again."
                )
            rec = snap.to_dict() or {}
            if rec.get("consumed"):
                raise HTTPException(
                    409, "OAuth transaction already used. Replay rejected."
                )
            if float(rec.get("expires_at", 0)) < now:
                transaction.update(ref, {"consumed": True})
                raise HTTPException(
                    400, "OAuth authorization expired. Start Connect again."
                )
            if rec.get("owner") != owner:
                raise HTTPException(
                    403,
                    "Browser session mismatch. Complete sign-in in the same browser window.",
                )
            if rec.get("provider") != provider:
                raise HTTPException(
                    400, "Provider mismatch for OAuth completion. Rejected."
                )
            data = decrypt_secret_payload(rec["data_enc"])
            if not data.get("callback_received"):
                raise HTTPException(400, "OAuth callback has not been received yet.")
            transaction.update(ref, {"consumed": True})
            return data

        return _consume(txn)

    def save_connection(
        self,
        *,
        owner: str,
        provider: str,
        status: str,
        meta: dict[str, Any],
        tokens: dict[str, Any] | None,
    ) -> dict[str, Any]:
        from google.cloud import firestore

        ref = self.client.collection(self.conn_col).document(
            self._conn_id(owner, provider)
        )
        now = time.time()
        token_enc = encrypt_secret_payload(tokens) if tokens else None
        txn = self.client.transaction()

        @firestore.transactional
        def _save(transaction):
            snap = ref.get(transaction=transaction)
            prev = snap.to_dict() if snap.exists else {}
            version = int(prev.get("version", 0)) + 1
            transaction.set(
                ref,
                {
                    "owner": owner,
                    "provider": provider,
                    "version": version,
                    "status": status,
                    "meta_json": json.dumps(meta),
                    "token_enc": token_enc,
                    "updated": now,
                },
            )
            return version

        version = _save(txn)
        return {
            "provider": provider,
            "version": version,
            "status": status,
            "meta": meta,
            "updated": now,
        }

    def get_connection(
        self, owner: str, provider: str, *, include_tokens: bool = False
    ) -> dict[str, Any] | None:
        snap = (
            self.client.collection(self.conn_col)
            .document(self._conn_id(owner, provider))
            .get()
        )
        if not snap.exists:
            return None
        rec = snap.to_dict() or {}
        if rec.get("owner") != owner:
            return None
        out: dict[str, Any] = {
            "provider": provider,
            "version": int(rec.get("version", 1)),
            "status": str(rec.get("status", "disconnected")),
            "meta": json.loads(rec.get("meta_json", "{}")),
            "updated": float(rec.get("updated", 0)),
        }
        if include_tokens:
            enc = rec.get("token_enc")
            out["tokens"] = decrypt_secret_payload(enc) if enc else None
        return out

    def list_connections(self, owner: str) -> dict[str, dict[str, Any]]:
        from google.cloud.firestore_v1.base_query import FieldFilter

        snaps = (
            self.client.collection(self.conn_col)
            .where(filter=FieldFilter("owner", "==", owner))
            .stream()
        )
        out: dict[str, dict[str, Any]] = {}
        for s in snaps:
            if not s.exists:
                continue
            rec = s.to_dict() or {}
            pr = str(rec["provider"])
            out[pr] = {
                "provider": pr,
                "version": int(rec.get("version", 1)),
                "status": str(rec.get("status", "disconnected")),
                "meta": json.loads(rec.get("meta_json", "{}")),
                "updated": float(rec.get("updated", 0)),
            }
        return out

    def disconnect_provider(self, owner: str, provider: str) -> dict[str, Any] | None:
        from google.cloud import firestore

        ref = self.client.collection(self.conn_col).document(
            self._conn_id(owner, provider)
        )
        now = time.time()
        txn = self.client.transaction()

        @firestore.transactional
        def _disc(transaction):
            snap = ref.get(transaction=transaction)
            if not snap.exists:
                return None
            rec = snap.to_dict() or {}
            old = None
            if rec.get("token_enc"):
                try:
                    old = decrypt_secret_payload(rec["token_enc"])
                except LiveStoreSecurityError:
                    old = None
            transaction.set(
                ref,
                {
                    "owner": owner,
                    "provider": provider,
                    "version": int(rec.get("version", 1)) + 1,
                    "status": "disconnected",
                    "meta_json": json.dumps({"disconnected_at": now}),
                    "token_enc": None,
                    "updated": now,
                },
            )
            return old

        return _disc(txn)

    def update_connection_tokens_if_version(
        self,
        *,
        owner: str,
        provider: str,
        expected_version: int,
        tokens: dict[str, Any],
    ) -> bool:
        from google.cloud import firestore

        ref = self.client.collection(self.conn_col).document(
            self._conn_id(owner, provider)
        )
        enc = encrypt_secret_payload(tokens)
        now = time.time()
        txn = self.client.transaction()

        @firestore.transactional
        def _upd(transaction):
            snap = ref.get(transaction=transaction)
            if not snap.exists:
                return False
            rec = snap.to_dict() or {}
            if (
                int(rec.get("version", 0)) != expected_version
                or rec.get("status") != "connected"
            ):
                return False
            transaction.update(ref, {"token_enc": enc, "updated": now})
            return True

        return _upd(txn)

    def create_comparison(self, owner: str, doc: dict[str, Any]) -> dict[str, Any]:
        self.client.collection(self.cmp_col).document(doc["id"]).set(
            {"owner": owner, "updated": doc["updated"], "data_json": json.dumps(doc)}
        )
        return doc

    def load_comparison(self, owner: str, cid: str) -> dict[str, Any]:
        snap = self.client.collection(self.cmp_col).document(cid).get()
        if not snap.exists:
            raise HTTPException(404, "Live comparison session unavailable")
        rec = snap.to_dict() or {}
        if rec.get("owner") != owner:
            raise HTTPException(404, "Live comparison session unavailable")
        return json.loads(rec["data_json"])

    def list_comparisons(self, owner: str) -> list[dict[str, Any]]:
        from google.cloud.firestore_v1.base_query import FieldFilter

        snaps = (
            self.client.collection(self.cmp_col)
            .where(filter=FieldFilter("owner", "==", owner))
            .stream()
        )
        docs = [json.loads(s.to_dict()["data_json"]) for s in snaps if s.exists]
        return sorted(docs, key=lambda d: -float(d.get("updated", 0)))[:20]

    def mutate_comparison(self, owner: str, cid: str, fn):
        from google.cloud import firestore

        ref = self.client.collection(self.cmp_col).document(cid)
        txn = self.client.transaction()

        @firestore.transactional
        def _run(transaction):
            snap = ref.get(transaction=transaction)
            if not snap.exists:
                raise HTTPException(404, "Live comparison session unavailable")
            rec = snap.to_dict() or {}
            if rec.get("owner") != owner:
                raise HTTPException(404, "Live comparison session unavailable")
            d = json.loads(rec["data_json"])
            result = fn(d)
            transaction.set(
                ref,
                {
                    "owner": owner,
                    "updated": d.get("updated", time.time()),
                    "data_json": json.dumps(d),
                },
            )
            return d if result is None else result

        return _run(txn)

    def invalidate_comparisons_for_provider(self, owner: str, provider: str) -> None:
        from google.cloud.firestore_v1.base_query import FieldFilter

        now = time.time()
        snaps = (
            self.client.collection(self.cmp_col)
            .where(filter=FieldFilter("owner", "==", owner))
            .stream()
        )
        for s in snaps:
            if not s.exists:
                continue
            d = json.loads(s.to_dict()["data_json"])
            changed = False
            if provider in d.get("selected_destinations", {}):
                d["selected_destinations"].pop(provider, None)
                changed = True
            if provider in d.get("offers_by_provider", {}):
                d["offers_by_provider"].pop(provider, None)
                changed = True
            if d.get("result") is not None:
                d["result"] = None
                d["diff"] = None
                changed = True
            if changed:
                d["rev"] = int(d.get("rev", 1)) + 1
                d["updated"] = now
                s.reference.set(
                    {"owner": owner, "updated": now, "data_json": json.dumps(d)}
                )


def build_live_store(primary_store) -> LiveSqlStore | LiveFirestoreStore:
    if hasattr(primary_store, "engine") and primary_store.engine is not None:
        return LiveSqlStore(primary_store.engine)
    return LiveFirestoreStore(primary_store.client)

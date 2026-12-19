"""Durable owner-scoped persistence for Razorpay Test Mode payment attempts,
consumed payment IDs (anti-replay), and deduplicated webhook events.

Supports both SQLite WAL / PostgreSQL (`PaymentSqlStore`) and Cloud Firestore
(`PaymentFirestoreStore`, `@firestore.transactional` + 7-day TTL).
Never stores card numbers, CVVs, UPI PINs, API secrets, or HMAC signatures.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text

VALID_PAYMENT_STATES = frozenset(
    {
        "DRAFT",
        "MERCHANTS_DISCOVERED",
        "BASKET_OPTIMIZED",
        "CHECKOUT_PREPARED",
        "AWAITING_APPROVAL",
        "APPROVED",
        "QUOTE_CHANGED",
        "REAPPROVAL_REQUIRED",
        "PAYMENT_ORDER_CREATED",
        "PAYMENT_PENDING",
        "PAYMENT_AUTHORIZED",
        "PAYMENT_VERIFIED",
        "PAYMENT_FAILED",
        "PAYMENT_CANCELLED",
        "RECONCILIATION_REQUIRED",
        "UCP_COMPLETING",
        "PARTIALLY_COMPLETED",
        "COMPLETED",
        "EXPIRED",
    }
)


def _assert_valid_state(state: str) -> str:
    if state not in VALID_PAYMENT_STATES:
        raise ValueError(f"Invalid payment state: {state!r}")
    return state


def sanitize_attempt_public(rec: dict[str, Any]) -> dict[str, Any]:
    """Return a safe, secret-free view of a payment attempt for API responses and history."""
    allow = (
        "attempt_id",
        "session_id",
        "plan_rev",
        "quote_digest",
        "state",
        "amount_paise",
        "currency",
        "razorpay_order_id",
        "razorpay_payment_id",
        "receipt",
        "correlation_id",
        "mode",
        "merchant_ids",
        "merchant_breakdown",
        "ucp_receipts",
        "ucp_outcome",
        "failure_reason",
        "reconciliation_reason",
        "payment_method_label",
        "payment_captured",
        "created_at",
        "updated_at",
        "verified_at",
        "completed_at",
        "events",
    )
    out = {k: rec.get(k) for k in allow if k in rec}
    out["test_mode"] = True
    out["simulated_fulfillment"] = True
    return out


class PaymentSqlStore:
    """SQLite WAL / PostgreSQL store for payment attempts, anti-replay, and webhook dedup."""

    def __init__(self, engine):
        self.engine = engine
        self.kind = engine.dialect.name
        with self.engine.begin() as conn:
            conn.exec_driver_sql(
                """CREATE TABLE IF NOT EXISTS payment_attempts(
                    attempt_id TEXT PRIMARY KEY,
                    owner TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    idem_key TEXT UNIQUE NOT NULL,
                    razorpay_order_id TEXT,
                    state TEXT NOT NULL,
                    updated REAL NOT NULL,
                    data_json TEXT NOT NULL
                )"""
            )
            conn.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS idx_rzp_owner_session ON payment_attempts(owner, session_id)"
            )
            conn.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS idx_rzp_order_id ON payment_attempts(razorpay_order_id)"
            )
            conn.exec_driver_sql(
                """CREATE TABLE IF NOT EXISTS consumed_payments(
                    payment_id TEXT PRIMARY KEY,
                    attempt_id TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    consumed_at REAL NOT NULL
                )"""
            )
            conn.exec_driver_sql(
                """CREATE TABLE IF NOT EXISTS webhook_events(
                    event_id TEXT PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    received_at REAL NOT NULL
                )"""
            )

    def find_by_idem_key(self, owner: str, idem_key: str) -> dict[str, Any] | None:
        with self.engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT owner, data_json FROM payment_attempts WHERE idem_key = :k"
                ),
                {"k": idem_key},
            ).fetchone()
            if not row or row[0] != owner:
                return None
            return json.loads(row[1])

    def find_by_order_id(self, razorpay_order_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT data_json FROM payment_attempts WHERE razorpay_order_id = :oid"
                ),
                {"oid": razorpay_order_id},
            ).fetchone()
            return json.loads(row[0]) if row else None

    def get_attempt(self, owner: str, attempt_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT data_json FROM payment_attempts WHERE attempt_id = :aid AND owner = :o"
                ),
                {"aid": attempt_id, "o": owner},
            ).fetchone()
            return json.loads(row[0]) if row else None

    def list_by_owner(
        self, owner: str, *, session_id: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        with self.engine.connect() as conn:
            if session_id:
                rows = conn.execute(
                    text(
                        "SELECT data_json FROM payment_attempts "
                        "WHERE owner = :o AND session_id = :s ORDER BY updated DESC LIMIT :lim"
                    ),
                    {"o": owner, "s": session_id, "lim": min(limit, 100)},
                ).fetchall()
            else:
                rows = conn.execute(
                    text(
                        "SELECT data_json FROM payment_attempts "
                        "WHERE owner = :o ORDER BY updated DESC LIMIT :lim"
                    ),
                    {"o": owner, "lim": min(limit, 100)},
                ).fetchall()
            return [json.loads(r[0]) for r in rows]

    def save_attempt(self, owner: str, rec: dict[str, Any]) -> dict[str, Any]:
        _assert_valid_state(str(rec["state"]))
        now = time.time()
        rec["updated_at"] = now
        rec.setdefault("created_at", now)
        rec["owner"] = owner
        payload = json.dumps(rec)
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO payment_attempts(attempt_id, owner, session_id, idem_key, razorpay_order_id, state, updated, data_json) "
                    "VALUES (:aid, :o, :s, :k, :oid, :st, :u, :d) "
                    "ON CONFLICT(attempt_id) DO UPDATE SET "
                    "razorpay_order_id=:oid, state=:st, updated=:u, data_json=:d "
                    "WHERE payment_attempts.owner=:o"
                ),
                {
                    "aid": rec["attempt_id"],
                    "o": owner,
                    "s": rec["session_id"],
                    "k": rec["idem_key"],
                    "oid": rec.get("razorpay_order_id"),
                    "st": rec["state"],
                    "u": now,
                    "d": payload,
                },
            )
        return rec

    def claim_payment_id(
        self, payment_id: str, attempt_id: str, owner: str
    ) -> tuple[bool, str]:
        """Atomically reserve `razorpay_payment_id` against cross-attempt/session replay.

        Returns `(claimed_or_same_attempt, existing_attempt_id)`.
        """
        with self.engine.connect() as conn:
            if self.kind == "sqlite":
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            row = conn.execute(
                text(
                    "SELECT attempt_id, owner FROM consumed_payments WHERE payment_id = :pid"
                ),
                {"pid": payment_id},
            ).fetchone()
            if row is not None:
                conn.rollback()
                same = row[0] == attempt_id and row[1] == owner
                return same, str(row[0])
            conn.execute(
                text(
                    "INSERT INTO consumed_payments(payment_id, attempt_id, owner, consumed_at) "
                    "VALUES (:pid, :aid, :o, :t)"
                ),
                {"pid": payment_id, "aid": attempt_id, "o": owner, "t": time.time()},
            )
            conn.commit()
            return True, attempt_id

    def record_webhook_event(self, event_id: str, event_type: str) -> bool:
        """Return True if newly recorded, False if duplicate."""
        with self.engine.connect() as conn:
            if self.kind == "sqlite":
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            row = conn.execute(
                text("SELECT event_id FROM webhook_events WHERE event_id = :eid"),
                {"eid": event_id},
            ).fetchone()
            if row is not None:
                conn.rollback()
                return False
            conn.execute(
                text(
                    "INSERT INTO webhook_events(event_id, event_type, received_at) VALUES (:eid, :et, :t)"
                ),
                {"eid": event_id, "et": event_type, "t": time.time()},
            )
            conn.commit()
            return True

    def reserve_idem_key(
        self, owner: str, idem_key: str, pending_rec: dict[str, Any]
    ) -> tuple[bool, dict[str, Any]]:
        """Atomically reserve `idem_key` before calling Razorpay `POST /v1/orders`.

        Returns `(True, pending_rec)` if newly reserved (or re-reserved after terminal failure/cancel/expiry),
        or `(False, existing_rec)` if an active/in-flight/completed attempt already holds the key.
        """
        _assert_valid_state(str(pending_rec["state"]))
        now = time.time()
        pending_rec["updated_at"] = now
        pending_rec.setdefault("created_at", now)
        pending_rec["owner"] = owner
        payload = json.dumps(pending_rec)
        with self.engine.connect() as conn:
            if self.kind == "sqlite":
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            row = conn.execute(
                text(
                    "SELECT owner, data_json FROM payment_attempts WHERE idem_key = :k"
                ),
                {"k": idem_key},
            ).fetchone()
            if row is not None:
                if row[0] != owner:
                    conn.rollback()
                    raise PermissionError("Idempotency key ownership mismatch")
                existing = json.loads(row[1])
                if existing.get("state") in (
                    "PAYMENT_FAILED",
                    "PAYMENT_CANCELLED",
                    "EXPIRED",
                ):
                    conn.execute(
                        text(
                            "UPDATE payment_attempts SET "
                            "attempt_id=:aid, razorpay_order_id=NULL, state=:st, updated=:u, data_json=:d "
                            "WHERE idem_key=:k AND owner=:o"
                        ),
                        {
                            "aid": pending_rec["attempt_id"],
                            "st": pending_rec["state"],
                            "u": now,
                            "d": payload,
                            "k": idem_key,
                            "o": owner,
                        },
                    )
                    conn.commit()
                    return True, pending_rec
                conn.rollback()
                return False, existing
            conn.execute(
                text(
                    "INSERT INTO payment_attempts(attempt_id, owner, session_id, idem_key, razorpay_order_id, state, updated, data_json) "
                    "VALUES (:aid, :o, :s, :k, NULL, :st, :u, :d)"
                ),
                {
                    "aid": pending_rec["attempt_id"],
                    "o": owner,
                    "s": pending_rec["session_id"],
                    "k": idem_key,
                    "st": pending_rec["state"],
                    "u": now,
                    "d": payload,
                },
            )
            conn.commit()
            return True, pending_rec

    def has_active_payment_gate(
        self, owner: str, session_id: str, plan_rev: int
    ) -> bool:
        """Return True if an active/unsettled Razorpay attempt exists for this revision."""
        gated = (
            "PAYMENT_PENDING",
            "PAYMENT_ORDER_CREATED",
            "PAYMENT_AUTHORIZED",
            "PAYMENT_VERIFIED",
            "RECONCILIATION_REQUIRED",
            "UCP_COMPLETING",
        )
        for rec in self.list_by_owner(owner, session_id=session_id, limit=50):
            if (
                int(rec.get("plan_rev") or -1) == int(plan_rev)
                and rec.get("state") in gated
            ):
                return True
        return False


class PaymentFirestoreStore:
    """Transactional Cloud Firestore store for Razorpay Test Mode attempts & anti-replay."""

    def __init__(self, client):
        self.client = client
        self.attempts_col = os.getenv("SWARM_FS_RZP_ATTEMPTS", "swarm_rzp_attempts")
        self.consumed_col = os.getenv("SWARM_FS_RZP_CONSUMED", "swarm_rzp_consumed")
        self.webhooks_col = os.getenv("SWARM_FS_RZP_WEBHOOKS", "swarm_rzp_webhooks")
        self.idem_col = os.getenv("SWARM_FS_RZP_IDEM", "swarm_rzp_idem")

    def find_by_idem_key(self, owner: str, idem_key: str) -> dict[str, Any] | None:
        docs = (
            self.client.collection(self.attempts_col)
            .where("owner", "==", owner)
            .where("idem_key", "==", idem_key)
            .limit(1)
            .stream()
        )
        for snap in docs:
            rec = snap.to_dict() or {}
            return json.loads(rec["data_json"])
        return None

    def find_by_order_id(self, razorpay_order_id: str) -> dict[str, Any] | None:
        docs = (
            self.client.collection(self.attempts_col)
            .where("razorpay_order_id", "==", razorpay_order_id)
            .limit(1)
            .stream()
        )
        for snap in docs:
            rec = snap.to_dict() or {}
            return json.loads(rec["data_json"])
        return None

    def get_attempt(self, owner: str, attempt_id: str) -> dict[str, Any] | None:
        snap = self.client.collection(self.attempts_col).document(attempt_id).get()
        if not snap.exists:
            return None
        rec = snap.to_dict() or {}
        if rec.get("owner") != owner:
            return None
        return json.loads(rec["data_json"])

    def list_by_owner(
        self, owner: str, *, session_id: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        q = self.client.collection(self.attempts_col).where("owner", "==", owner)
        if session_id:
            q = q.where("session_id", "==", session_id)
        items = []
        for snap in q.stream():
            rec = snap.to_dict() or {}
            items.append(json.loads(rec["data_json"]))
        items.sort(key=lambda x: float(x.get("updated_at") or 0), reverse=True)
        return items[: min(limit, 100)]

    def save_attempt(self, owner: str, rec: dict[str, Any]) -> dict[str, Any]:
        from google.cloud import firestore

        _assert_valid_state(str(rec["state"]))
        now = time.time()
        rec["updated_at"] = now
        rec.setdefault("created_at", now)
        rec["owner"] = owner
        ref = self.client.collection(self.attempts_col).document(rec["attempt_id"])
        ttl_exp = datetime.now(UTC) + timedelta(days=7)
        txn = self.client.transaction()

        @firestore.transactional
        def _write(transaction):
            snap = ref.get(transaction=transaction)
            if snap.exists and (snap.to_dict() or {}).get("owner") != owner:
                raise PermissionError("Payment attempt ownership mismatch")
            transaction.set(
                ref,
                {
                    "attempt_id": rec["attempt_id"],
                    "owner": owner,
                    "session_id": rec["session_id"],
                    "idem_key": rec["idem_key"],
                    "razorpay_order_id": rec.get("razorpay_order_id"),
                    "state": rec["state"],
                    "updated": now,
                    "ttl_expire_at": ttl_exp,
                    "data_json": json.dumps(rec),
                },
            )

        _write(txn)
        return rec

    def claim_payment_id(
        self, payment_id: str, attempt_id: str, owner: str
    ) -> tuple[bool, str]:
        from google.cloud import firestore

        ref = self.client.collection(self.consumed_col).document(payment_id)
        ttl_exp = datetime.now(UTC) + timedelta(days=7)
        txn = self.client.transaction()

        @firestore.transactional
        def _claim(transaction):
            snap = ref.get(transaction=transaction)
            if snap.exists:
                data = snap.to_dict() or {}
                same = (
                    data.get("attempt_id") == attempt_id and data.get("owner") == owner
                )
                return same, str(data.get("attempt_id") or "")
            transaction.set(
                ref,
                {
                    "payment_id": payment_id,
                    "attempt_id": attempt_id,
                    "owner": owner,
                    "consumed_at": time.time(),
                    "ttl_expire_at": ttl_exp,
                },
            )
            return True, attempt_id

        return _claim(txn)

    def record_webhook_event(self, event_id: str, event_type: str) -> bool:
        from google.cloud import firestore

        ref = self.client.collection(self.webhooks_col).document(event_id)
        ttl_exp = datetime.now(UTC) + timedelta(days=7)
        txn = self.client.transaction()

        @firestore.transactional
        def _rec(transaction):
            snap = ref.get(transaction=transaction)
            if snap.exists:
                return False
            transaction.set(
                ref,
                {
                    "event_id": event_id,
                    "event_type": event_type,
                    "received_at": time.time(),
                    "ttl_expire_at": ttl_exp,
                },
            )
            return True

        return _rec(txn)

    def reserve_idem_key(
        self, owner: str, idem_key: str, pending_rec: dict[str, Any]
    ) -> tuple[bool, dict[str, Any]]:
        from google.cloud import firestore

        _assert_valid_state(str(pending_rec["state"]))
        now = time.time()
        pending_rec["updated_at"] = now
        pending_rec.setdefault("created_at", now)
        pending_rec["owner"] = owner
        doc_id = hashlib.sha256(idem_key.encode("utf-8")).hexdigest()[:32]
        idem_ref = self.client.collection(self.idem_col).document(doc_id)
        attempt_ref = self.client.collection(self.attempts_col).document(
            pending_rec["attempt_id"]
        )
        ttl_exp = datetime.now(UTC) + timedelta(days=7)
        txn = self.client.transaction()

        @firestore.transactional
        def _reserve(transaction):
            snap = idem_ref.get(transaction=transaction)
            if snap.exists:
                meta = snap.to_dict() or {}
                if meta.get("owner") != owner:
                    raise PermissionError("Idempotency key ownership mismatch")
                old_aid = meta.get("attempt_id")
                if old_aid:
                    old_snap = (
                        self.client.collection(self.attempts_col)
                        .document(str(old_aid))
                        .get(transaction=transaction)
                    )
                    if old_snap.exists:
                        existing = json.loads((old_snap.to_dict() or {})["data_json"])
                        if existing.get("state") not in (
                            "PAYMENT_FAILED",
                            "PAYMENT_CANCELLED",
                            "EXPIRED",
                        ):
                            return False, existing
            transaction.set(
                idem_ref,
                {
                    "idem_key": idem_key,
                    "owner": owner,
                    "attempt_id": pending_rec["attempt_id"],
                    "updated": now,
                    "ttl_expire_at": ttl_exp,
                },
            )
            transaction.set(
                attempt_ref,
                {
                    "attempt_id": pending_rec["attempt_id"],
                    "owner": owner,
                    "session_id": pending_rec["session_id"],
                    "idem_key": idem_key,
                    "razorpay_order_id": None,
                    "state": pending_rec["state"],
                    "updated": now,
                    "ttl_expire_at": ttl_exp,
                    "data_json": json.dumps(pending_rec),
                },
            )
            return True, pending_rec

        return _reserve(txn)

    def has_active_payment_gate(
        self, owner: str, session_id: str, plan_rev: int
    ) -> bool:
        gated = (
            "PAYMENT_PENDING",
            "PAYMENT_ORDER_CREATED",
            "PAYMENT_AUTHORIZED",
            "PAYMENT_VERIFIED",
            "RECONCILIATION_REQUIRED",
            "UCP_COMPLETING",
        )
        for rec in self.list_by_owner(owner, session_id=session_id, limit=50):
            if (
                int(rec.get("plan_rev") or -1) == int(plan_rev)
                and rec.get("state") in gated
            ):
                return True
        return False


def build_payment_store(primary_store) -> PaymentSqlStore | PaymentFirestoreStore:
    if hasattr(primary_store, "engine") and primary_store.engine is not None:
        return PaymentSqlStore(primary_store.engine)
    return PaymentFirestoreStore(primary_store.client)

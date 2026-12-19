"""Standalone UCP 2026-08-25 Business Server shared by Garden Kitchen, Citrus Market, and Cocoa Corner.

Each merchant runs on its own origin/port with separate configuration, signing keys,
authoritative catalog/inventory, durable SQLite checkout & idempotency store, real
/.well-known/ucp discovery profile, REST checkout lifecycle endpoints, continuation
page, and simulated order receipt permalink.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import html
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse

from backend.ucp_protocol import (
    CAP_CHECKOUT,
    CAP_FULFILLMENT,
    MOCK_PAYMENT_HANDLER_ID,
    MOCK_PAYMENT_HANDLER_NS,
    REST_OPENAPI_URL,
    SCHEMA_CHECKOUT_URL,
    SCHEMA_FULFILLMENT_URL,
    SHOPPING_SERVICE,
    SPEC_CHECKOUT_URL,
    SPEC_FULFILLMENT_URL,
    SPEC_OVERVIEW_URL,
    UCP_RELEASE_VERSION,
    ProfileCache,
    fetch_ucp_profile,
)
from backend.ucp_signing import (
    SigningIdentity,
    UcpSecurityError,
    ensure_local_tls_certs,
    parse_ucp_agent_profile_url,
    sign_http_response,
    validate_deployed_https_origin,
    verify_http_request_signature,
)
from merchants.catalog import seed as seed_books

IST = timezone(timedelta(hours=5, minutes=30), "IST")
_SCOPE_KEY_RE = re.compile(r"^[a-f0-9]{16,64}$")
_RETENTION_DAYS = 7


def _extract_scope_key(request: Request) -> str:
    raw = (request.headers.get("x-swarm-session-scope") or "").strip().lower()
    if raw and _SCOPE_KEY_RE.match(raw):
        return raw
    return "default"


def _default_merchant_book(merchant_key: str) -> dict[str, Any]:
    book = seed_books()[merchant_key]
    # Add an explicit zero-stock SKU for official conformance out-of-stock testing
    # without altering SWARM's 3 core menu items (snack, beverage, dessert).
    book["items"]["out_of_stock_sample"] = {
        "sku": f"{merchant_key}-OOS",
        "name": "Seasonal Tasting Platter (Sold Out)",
        "price": 5000,
        "stock": 0,
        "veg": True,
    }
    return book


def _idem_doc_id(method: str, path: str, idem_key: str) -> str:
    return hashlib.sha256(f"{method}|{path}|{idem_key}".encode()).hexdigest()


def _now_ist() -> datetime:
    return datetime.now(IST)


def _fmt_eta_label(eta_minutes: int) -> str:
    h, m = divmod(eta_minutes, 60)
    suffix = "AM" if h < 12 else "PM"
    h12 = h % 12 or 12
    return f"{h12}:{m:02d} {suffix}"


def _eta_iso_window(eta_minutes: int) -> tuple[str, str]:
    now = _now_ist()
    base_day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    latest = base_day + timedelta(minutes=eta_minutes)
    if latest <= now:
        latest = now + timedelta(minutes=30)
    earliest = latest - timedelta(minutes=30)
    if earliest < now:
        earliest = now
    return earliest.isoformat(timespec="seconds"), latest.isoformat(timespec="seconds")


def _json_sha256(raw: bytes) -> str:
    try:
        canonical = json.dumps(
            json.loads(raw.decode("utf-8")), sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    except (ValueError, UnicodeDecodeError):
        canonical = raw
    return hashlib.sha256(canonical).hexdigest()


class MerchantUcpState:
    """Thread-safe durable SQLite state for one independently addressable UCP merchant."""

    kind = "sqlite"

    def __init__(
        self,
        merchant_key: str,
        *,
        db_path: str | Path | None = None,
        currency: str = "INR",
    ):
        self.merchant_key = merchant_key
        self.currency = currency
        self.lock = threading.RLock()
        self.db_path = str(db_path) if db_path else ":memory:"
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.execute(
            "PRAGMA journal_mode=WAL"
        ) if self.db_path != ":memory:" else None
        self.conn.execute(
            """CREATE TABLE IF NOT EXISTS ucp_merchant_kv (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            )"""
        )
        self.conn.execute(
            """CREATE TABLE IF NOT EXISTS ucp_merchant_checkouts (
                id TEXT PRIMARY KEY,
                data_json TEXT NOT NULL,
                updated REAL NOT NULL
            )"""
        )
        self.conn.execute(
            """CREATE TABLE IF NOT EXISTS ucp_merchant_idempotency (
                method TEXT NOT NULL,
                path TEXT NOT NULL,
                idem_key TEXT NOT NULL,
                body_hash TEXT NOT NULL,
                status_code INTEGER NOT NULL,
                response_json TEXT NOT NULL,
                created REAL NOT NULL,
                PRIMARY KEY (method, path, idem_key)
            )"""
        )
        self.conn.commit()
        self._ensure_seeded()

    def health(self) -> None:
        with self.lock:
            self.conn.execute("SELECT 1").fetchone()

    def _book_key(self, scope_key: str) -> str:
        return "book" if scope_key == "default" else f"book:{scope_key}"

    def _default_book(self) -> dict[str, Any]:
        return _default_merchant_book(self.merchant_key)

    def _ensure_seeded(self) -> None:
        with self.lock:
            row = self.conn.execute(
                "SELECT v FROM ucp_merchant_kv WHERE k = 'book'"
            ).fetchone()
            if row is None:
                self.conn.execute(
                    "INSERT INTO ucp_merchant_kv(k, v) VALUES ('book', ?)",
                    (json.dumps(self._default_book()),),
                )
                self.conn.commit()

    def get_book(self, scope_key: str = "default") -> dict[str, Any]:
        key = self._book_key(scope_key)
        with self.lock:
            row = self.conn.execute(
                "SELECT v FROM ucp_merchant_kv WHERE k = ?", (key,)
            ).fetchone()
            if row is None:
                book = self._default_book()
                if scope_key != "default":
                    # Seed scoped stock lazily from the default fixture without mutating default.
                    base_row = self.conn.execute(
                        "SELECT v FROM ucp_merchant_kv WHERE k = 'book'"
                    ).fetchone()
                    book = json.loads(base_row[0]) if base_row else book
                self.conn.execute(
                    "INSERT OR REPLACE INTO ucp_merchant_kv(k, v) VALUES (?, ?)",
                    (key, json.dumps(book)),
                )
                self.conn.commit()
                return book
            return json.loads(row[0])

    def save_book(self, book: dict[str, Any], scope_key: str = "default") -> None:
        key = self._book_key(scope_key)
        with self.lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO ucp_merchant_kv(k, v) VALUES (?, ?)",
                (key, json.dumps(book)),
            )
            self.conn.commit()

    def reset(self) -> dict[str, Any]:
        with self.lock:
            book = self._default_book()
            self.conn.execute("DELETE FROM ucp_merchant_kv")
            self.conn.execute(
                "INSERT OR REPLACE INTO ucp_merchant_kv(k, v) VALUES ('book', ?)",
                (json.dumps(book),),
            )
            self.conn.execute("DELETE FROM ucp_merchant_checkouts")
            self.conn.execute("DELETE FROM ucp_merchant_idempotency")
            self.conn.commit()
            return book

    def find_sku(
        self, sku: str, scope_key: str = "default"
    ) -> tuple[str, dict[str, Any]] | None:
        book = self.get_book(scope_key)
        for cat, item in book["items"].items():
            if item["sku"] == sku:
                return cat, item
        return None

    def get_checkout(self, cid: str) -> dict[str, Any] | None:
        with self.lock:
            row = self.conn.execute(
                "SELECT data_json FROM ucp_merchant_checkouts WHERE id = ?", (cid,)
            ).fetchone()
            return json.loads(row[0]) if row else None

    def save_checkout(self, rec: dict[str, Any]) -> None:
        with self.lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO ucp_merchant_checkouts(id, data_json, updated) VALUES (?, ?, ?)",
                (rec["id"], json.dumps(rec), time.time()),
            )
            self.conn.commit()

    def get_idempotency(
        self, method: str, path: str, idem_key: str
    ) -> tuple[str, int, dict[str, Any]] | None:
        with self.lock:
            row = self.conn.execute(
                "SELECT body_hash, status_code, response_json FROM ucp_merchant_idempotency "
                "WHERE method = ? AND path = ? AND idem_key = ?",
                (method, path, idem_key),
            ).fetchone()
            if not row:
                return None
            return row[0], int(row[1]), json.loads(row[2])

    def save_idempotency(
        self,
        method: str,
        path: str,
        idem_key: str,
        body_hash: str,
        status_code: int,
        payload: dict[str, Any],
    ) -> None:
        with self.lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO ucp_merchant_idempotency"
                "(method, path, idem_key, body_hash, status_code, response_json, created) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    method,
                    path,
                    idem_key,
                    body_hash,
                    status_code,
                    json.dumps(payload),
                    time.time(),
                ),
            )
            self.conn.commit()

    def run_create_txn(self, *, path: str, idem_key: str, body_hash: str, fn):
        with self.lock:
            if idem_key:
                cached = self.get_idempotency("POST", path, idem_key)
                if cached:
                    return ("replay", cached)
            res = fn(self.get_book, self.save_checkout, self.save_book)
            kind, payload = res
            if kind == "ok" and idem_key:
                rec, status_code, wire = payload
                self.save_idempotency(
                    "POST", path, idem_key, body_hash, status_code, wire
                )
            return res

    def run_update_txn(self, *, cid: str, path: str, idem_key: str, body_hash: str, fn):
        with self.lock:
            if idem_key:
                cached = self.get_idempotency("PUT", path, idem_key)
                if cached:
                    return ("replay", cached)
            existing = self.get_checkout(cid)
            res = fn(existing, self.get_book, self.save_checkout)
            kind, payload = res
            if kind == "ok" and idem_key:
                _, status_code, wire = payload
                self.save_idempotency(
                    "PUT", path, idem_key, body_hash, status_code, wire
                )
            return res

    def run_complete_txn(
        self, *, cid: str, scope_key: str, path: str, idem_key: str, body_hash: str, fn
    ):
        with self.lock:
            if idem_key:
                cached = self.get_idempotency("POST", path, idem_key)
                if cached:
                    return ("replay", cached)
            existing = self.get_checkout(cid)
            book = self.get_book(scope_key)
            res = fn(
                existing,
                book,
                self.save_checkout,
                lambda b: self.save_book(b, scope_key),
            )
            kind, payload = res
            if kind == "ok" and idem_key:
                _, status_code, wire = payload
                self.save_idempotency(
                    "POST", path, idem_key, body_hash, status_code, wire
                )
            return res

    def run_cancel_txn(self, *, cid: str, path: str, idem_key: str, body_hash: str, fn):
        with self.lock:
            if idem_key:
                cached = self.get_idempotency("POST", path, idem_key)
                if cached:
                    return ("replay", cached)
            existing = self.get_checkout(cid)
            res = fn(existing, self.save_checkout)
            kind, payload = res
            if kind == "ok" and idem_key:
                _, status_code, wire = payload
                self.save_idempotency(
                    "POST", path, idem_key, body_hash, status_code, wire
                )
            return res


class MerchantFirestoreState:
    """Durable transactional Cloud Firestore state for one Cloud Run UCP merchant.

    Uses isolated additive collections per merchant and session-scoped synthetic inventory.
    """

    kind = "firestore"

    def __init__(
        self,
        merchant_key: str,
        *,
        database: str = "(default)",
        currency: str = "INR",
        client=None,
        collection_prefix: str | None = None,
    ):
        self.merchant_key = merchant_key
        self.currency = currency
        self.lock = threading.RLock()
        if client is not None:
            self.client = client
        else:
            from google.cloud import firestore

            self.client = firestore.Client(
                project=os.getenv("GOOGLE_CLOUD_PROJECT") or None,
                database=database,
            )
        prefix = collection_prefix or os.getenv(
            "SWARM_FS_UCP_MERCHANT_PREFIX", "swarm_ucp_m_"
        )
        m_low = merchant_key.lower()
        self.stock_col = f"{prefix}{m_low}_stock"
        self.chk_col = f"{prefix}{m_low}_checkouts"
        self.idem_col = f"{prefix}{m_low}_idem"

    def _ttl(self) -> datetime:
        return datetime.now(UTC) + timedelta(days=_RETENTION_DAYS)

    def health(self) -> None:
        self.client.collection(self.stock_col).document("_health").get()

    def _default_book(self) -> dict[str, Any]:
        return _default_merchant_book(self.merchant_key)

    def get_book(self, scope_key: str = "default") -> dict[str, Any]:
        snap = self.client.collection(self.stock_col).document(scope_key).get()
        if not snap.exists:
            return self._default_book()
        return json.loads((snap.to_dict() or {})["data_json"])

    def save_book(self, book: dict[str, Any], scope_key: str = "default") -> None:
        self.client.collection(self.stock_col).document(scope_key).set(
            {
                "data_json": json.dumps(book),
                "updated": time.time(),
                "ttl_expire_at": self._ttl(),
            }
        )

    def reset(self) -> dict[str, Any]:
        book = self._default_book()
        self.save_book(book, "default")
        return book

    def find_sku(
        self, sku: str, scope_key: str = "default"
    ) -> tuple[str, dict[str, Any]] | None:
        book = self.get_book(scope_key)
        for cat, item in book["items"].items():
            if item["sku"] == sku:
                return cat, item
        return None

    def get_checkout(self, cid: str) -> dict[str, Any] | None:
        snap = self.client.collection(self.chk_col).document(cid).get()
        if not snap.exists:
            return None
        return json.loads((snap.to_dict() or {})["data_json"])

    def save_checkout(self, rec: dict[str, Any]) -> None:
        self.client.collection(self.chk_col).document(rec["id"]).set(
            {
                "data_json": json.dumps(rec),
                "scope_key": rec.get("scope_key", "default"),
                "updated": time.time(),
                "ttl_expire_at": self._ttl(),
            }
        )

    def _read_idem_doc(self, ref, transaction=None):
        snap = ref.get(transaction=transaction) if transaction else ref.get()
        if not snap.exists:
            return None
        d = snap.to_dict() or {}
        return d["body_hash"], int(d["status_code"]), json.loads(d["response_json"])

    def run_create_txn(self, *, path: str, idem_key: str, body_hash: str, fn):
        from google.cloud import firestore

        idem_ref = (
            self.client.collection(self.idem_col).document(
                _idem_doc_id("POST", path, idem_key)
            )
            if idem_key
            else None
        )
        txn = self.client.transaction()

        @firestore.transactional
        def _txn(transaction):
            if idem_ref is not None:
                cached = self._read_idem_doc(idem_ref, transaction)
                if cached:
                    return ("replay", cached)
            pending_books: dict[str, dict[str, Any]] = {}
            pending_chks: list[dict[str, Any]] = []

            def _get_b(sk: str = "default"):
                if sk in pending_books:
                    return pending_books[sk]
                snap = (
                    self.client.collection(self.stock_col)
                    .document(sk)
                    .get(transaction=transaction)
                )
                book = (
                    json.loads((snap.to_dict() or {})["data_json"])
                    if snap.exists
                    else self._default_book()
                )
                return book

            def _save_c(rec: dict[str, Any]):
                pending_chks.append(rec)

            def _save_b(book: dict[str, Any], sk: str = "default"):
                pending_books[sk] = book

            res = fn(_get_b, _save_c, _save_b)
            kind, payload = res
            if kind == "ok":
                _, status_code, wire = payload
                ttl_exp = self._ttl()
                for rec in pending_chks:
                    c_ref = self.client.collection(self.chk_col).document(rec["id"])
                    transaction.set(
                        c_ref,
                        {
                            "data_json": json.dumps(rec),
                            "scope_key": rec.get("scope_key", "default"),
                            "updated": time.time(),
                            "ttl_expire_at": ttl_exp,
                        },
                    )
                for sk, b in pending_books.items():
                    transaction.set(
                        self.client.collection(self.stock_col).document(sk),
                        {
                            "data_json": json.dumps(b),
                            "updated": time.time(),
                            "ttl_expire_at": ttl_exp,
                        },
                    )
                if idem_ref is not None:
                    transaction.set(
                        idem_ref,
                        {
                            "body_hash": body_hash,
                            "status_code": status_code,
                            "response_json": json.dumps(wire),
                            "created": time.time(),
                            "ttl_expire_at": ttl_exp,
                        },
                    )
            return res

        return _txn(txn)

    def run_update_txn(self, *, cid: str, path: str, idem_key: str, body_hash: str, fn):
        from google.cloud import firestore

        chk_ref = self.client.collection(self.chk_col).document(cid)
        idem_ref = (
            self.client.collection(self.idem_col).document(
                _idem_doc_id("PUT", path, idem_key)
            )
            if idem_key
            else None
        )
        txn = self.client.transaction()

        @firestore.transactional
        def _txn(transaction):
            if idem_ref is not None:
                cached = self._read_idem_doc(idem_ref, transaction)
                if cached:
                    return ("replay", cached)
            snap = chk_ref.get(transaction=transaction)
            existing = (
                json.loads((snap.to_dict() or {})["data_json"]) if snap.exists else None
            )
            pending_chks: list[dict[str, Any]] = []

            def _get_b(sk: str = "default"):
                b_snap = (
                    self.client.collection(self.stock_col)
                    .document(sk)
                    .get(transaction=transaction)
                )
                return (
                    json.loads((b_snap.to_dict() or {})["data_json"])
                    if b_snap.exists
                    else self._default_book()
                )

            def _save_c(rec: dict[str, Any]):
                pending_chks.append(rec)

            res = fn(existing, _get_b, _save_c)
            kind, payload = res
            if kind == "ok":
                _, status_code, wire = payload
                ttl_exp = self._ttl()
                for rec in pending_chks:
                    transaction.set(
                        chk_ref,
                        {
                            "data_json": json.dumps(rec),
                            "scope_key": rec.get("scope_key", "default"),
                            "updated": time.time(),
                            "ttl_expire_at": ttl_exp,
                        },
                    )
                if idem_ref is not None:
                    transaction.set(
                        idem_ref,
                        {
                            "body_hash": body_hash,
                            "status_code": status_code,
                            "response_json": json.dumps(wire),
                            "created": time.time(),
                            "ttl_expire_at": ttl_exp,
                        },
                    )
            return res

        return _txn(txn)

    def run_complete_txn(
        self, *, cid: str, scope_key: str, path: str, idem_key: str, body_hash: str, fn
    ):
        from google.cloud import firestore

        chk_ref = self.client.collection(self.chk_col).document(cid)
        stock_ref = self.client.collection(self.stock_col).document(scope_key)
        idem_ref = (
            self.client.collection(self.idem_col).document(
                _idem_doc_id("POST", path, idem_key)
            )
            if idem_key
            else None
        )
        txn = self.client.transaction()

        @firestore.transactional
        def _txn(transaction):
            if idem_ref is not None:
                cached = self._read_idem_doc(idem_ref, transaction)
                if cached:
                    return ("replay", cached)
            c_snap = chk_ref.get(transaction=transaction)
            existing = (
                json.loads((c_snap.to_dict() or {})["data_json"])
                if c_snap.exists
                else None
            )
            b_snap = stock_ref.get(transaction=transaction)
            book = (
                json.loads((b_snap.to_dict() or {})["data_json"])
                if b_snap.exists
                else self._default_book()
            )
            pending_chks: list[dict[str, Any]] = []
            pending_books: list[dict[str, Any]] = []

            res = fn(existing, book, pending_chks.append, pending_books.append)
            kind, payload = res
            if kind == "ok":
                _, status_code, wire = payload
                ttl_exp = self._ttl()
                for b in pending_books:
                    transaction.set(
                        stock_ref,
                        {
                            "data_json": json.dumps(b),
                            "updated": time.time(),
                            "ttl_expire_at": ttl_exp,
                        },
                    )
                for rec in pending_chks:
                    transaction.set(
                        chk_ref,
                        {
                            "data_json": json.dumps(rec),
                            "scope_key": rec.get("scope_key", "default"),
                            "updated": time.time(),
                            "ttl_expire_at": ttl_exp,
                        },
                    )
                if idem_ref is not None:
                    transaction.set(
                        idem_ref,
                        {
                            "body_hash": body_hash,
                            "status_code": status_code,
                            "response_json": json.dumps(wire),
                            "created": time.time(),
                            "ttl_expire_at": ttl_exp,
                        },
                    )
            return res

        return _txn(txn)

    def run_cancel_txn(self, *, cid: str, path: str, idem_key: str, body_hash: str, fn):
        from google.cloud import firestore

        chk_ref = self.client.collection(self.chk_col).document(cid)
        idem_ref = (
            self.client.collection(self.idem_col).document(
                _idem_doc_id("POST", path, idem_key)
            )
            if idem_key
            else None
        )
        txn = self.client.transaction()

        @firestore.transactional
        def _txn(transaction):
            if idem_ref is not None:
                cached = self._read_idem_doc(idem_ref, transaction)
                if cached:
                    return ("replay", cached)
            c_snap = chk_ref.get(transaction=transaction)
            existing = (
                json.loads((c_snap.to_dict() or {})["data_json"])
                if c_snap.exists
                else None
            )
            pending_chks: list[dict[str, Any]] = []

            res = fn(existing, pending_chks.append)
            kind, payload = res
            if kind == "ok":
                _, status_code, wire = payload
                ttl_exp = self._ttl()
                for rec in pending_chks:
                    transaction.set(
                        chk_ref,
                        {
                            "data_json": json.dumps(rec),
                            "scope_key": rec.get("scope_key", "default"),
                            "updated": time.time(),
                            "ttl_expire_at": ttl_exp,
                        },
                    )
                if idem_ref is not None:
                    transaction.set(
                        idem_ref,
                        {
                            "body_hash": body_hash,
                            "status_code": status_code,
                            "response_json": json.dumps(wire),
                            "created": time.time(),
                            "ttl_expire_at": ttl_exp,
                        },
                    )
            return res

        return _txn(txn)


def create_ucp_merchant_app(
    merchant_key: str = "A",
    *,
    public_base_url: str = "http://127.0.0.1:8801",
    db_path: str | Path | None = None,
    ucp_version: str = UCP_RELEASE_VERSION,
    currency: str = "INR",
    advertise_checkout: bool = True,
    advertise_fulfillment: bool = True,
    advertise_payment_handler: bool = True,
    require_signatures: bool = False,
    allow_loopback_http: bool = True,
    ca_bundle: str | bool = True,
    simulation_secret: str | None = None,
    checkout_ttl_seconds: int = 600,
    malformed_profile: bool = False,
    deployed: bool = False,
    store_kind: str = "sqlite",
    state_backend: MerchantUcpState | MerchantFirestoreState | None = None,
    identity: SigningIdentity | None = None,
    trusted_platform_origins: set[str] | None = None,
    testing_controls_enabled: bool | None = None,
    profile_fetch_timeout_s: float | None = None,
    bootstrap_unconfigured: bool = False,
) -> FastAPI:
    """Create a standalone FastAPI UCP 2026-08-25 business application for one merchant."""
    base_url = public_base_url.rstrip("/")
    if state_backend is not None:
        state: MerchantUcpState | MerchantFirestoreState = state_backend
    elif store_kind == "firestore":
        db_url = os.getenv("DATABASE_URL", "firestore://default")
        db_name = db_url.removeprefix("firestore://").strip("/") or "(default)"
        if db_name == "default":
            db_name = "(default)"
        state = MerchantFirestoreState(
            merchant_key, database=db_name, currency=currency
        )
    else:
        state = MerchantUcpState(merchant_key, db_path=db_path, currency=currency)

    eff_identity = (
        identity
        if identity is not None
        else SigningIdentity.from_env("SWARM_UCP_SIGNING_KEY_PEM", required=deployed)
    )
    if deployed:
        require_signatures = True
        allow_loopback_http = False
        ca_bundle = True
        if testing_controls_enabled is None:
            testing_controls_enabled = False
        if not bootstrap_unconfigured:
            base_url = validate_deployed_https_origin(
                base_url, label="SWARM_UCP_MERCHANT_ORIGIN"
            )
            if not trusted_platform_origins:
                raise ValueError(
                    "SWARM_UCP_TRUSTED_PLATFORM_ORIGINS is required in deployed merchant mode"
                )
            trusted_platform_origins = {
                validate_deployed_https_origin(
                    o, label="SWARM_UCP_TRUSTED_PLATFORM_ORIGINS"
                )
                for o in trusted_platform_origins
            }
    elif testing_controls_enabled is None:
        testing_controls_enabled = True

    eff_profile_timeout = (
        profile_fetch_timeout_s
        if profile_fetch_timeout_s is not None
        else (15.0 if deployed else 5.0)
    )
    profile_cache = ProfileCache()
    sim_secret = (
        simulation_secret
        if simulation_secret is not None
        else os.getenv("SWARM_UCP_SIM_SECRET", "swarm-ucp-sandbox-sim")
    )
    config = {
        "ucp_version": ucp_version,
        "advertise_checkout": advertise_checkout,
        "advertise_fulfillment": advertise_fulfillment,
        "advertise_payment_handler": advertise_payment_handler,
        "require_signatures": require_signatures,
        "malformed_profile": malformed_profile,
        "offline": False,
        "fail_complete": False,
    }

    app = FastAPI(
        title=f"SWARM UCP Merchant {merchant_key}",
        docs_url=None if deployed else "/docs",
        redoc_url=None if deployed else "/redoc",
        openapi_url=None if deployed else "/openapi.json",
    )
    app.state.ucp_state = state
    app.state.ucp_identity = eff_identity
    app.state.ucp_config = config
    identity = eff_identity

    def _signed_json(payload: dict[str, Any], status_code: int = 200) -> JSONResponse:
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        sig_headers = sign_http_response(
            identity, status_code=status_code, body=raw, content_type="application/json"
        )
        return JSONResponse(
            content=payload, status_code=status_code, headers=sig_headers
        )

    def _error_response(
        code: str,
        content: str,
        *,
        status_code: int = 400,
        severity: str = "unrecoverable",
        path_expr: str | None = None,
    ) -> JSONResponse:
        msg: dict[str, Any] = {
            "type": "error",
            "code": code,
            "content": content,
            "severity": severity,
        }
        if path_expr:
            msg["path"] = path_expr
        payload = {
            "ucp": {"version": config["ucp_version"], "status": "error"},
            "messages": [msg],
        }
        return _signed_json(payload, status_code=status_code)

    def _business_profile_doc() -> dict[str, Any]:
        ver = config["ucp_version"]
        caps: dict[str, list[dict[str, Any]]] = {}
        if config["advertise_checkout"]:
            caps[CAP_CHECKOUT] = [
                {
                    "version": ver,
                    "spec": SPEC_CHECKOUT_URL
                    if ver == UCP_RELEASE_VERSION
                    else f"https://ucp.dev/{ver}/specification/checkout/",
                    "schema": SCHEMA_CHECKOUT_URL
                    if ver == UCP_RELEASE_VERSION
                    else f"https://ucp.dev/{ver}/schemas/shopping/checkout.json",
                }
            ]
        if config["advertise_fulfillment"]:
            caps[CAP_FULFILLMENT] = [
                {
                    "version": ver,
                    "spec": SPEC_FULFILLMENT_URL
                    if ver == UCP_RELEASE_VERSION
                    else f"https://ucp.dev/{ver}/specification/fulfillment/",
                    "schema": SCHEMA_FULFILLMENT_URL
                    if ver == UCP_RELEASE_VERSION
                    else f"https://ucp.dev/{ver}/schemas/shopping/fulfillment.json",
                    "extends": CAP_CHECKOUT,
                }
            ]
        handlers: dict[str, list[dict[str, Any]]] = {}
        if config["advertise_payment_handler"]:
            handlers[MOCK_PAYMENT_HANDLER_NS] = [
                {
                    "id": MOCK_PAYMENT_HANDLER_ID,
                    "version": ver,
                    "spec": f"{base_url}/ucp/specs/mock-payment-handler",
                    "schema": f"{base_url}/ucp/schemas/mock-payment-handler.json",
                    "config": {
                        "environment": "sandbox_test_only",
                        "test_tokens": [
                            "success_token",
                            "fail_token",
                            "escalate_token",
                        ],
                    },
                }
            ]
        return {
            "ucp": {
                "version": ver,
                "services": {
                    SHOPPING_SERVICE: [
                        {
                            "version": ver,
                            "spec": SPEC_OVERVIEW_URL
                            if ver == UCP_RELEASE_VERSION
                            else f"https://ucp.dev/{ver}/specification/overview/",
                            "transport": "rest",
                            "endpoint": f"{base_url}/ucp/v1",
                            "schema": REST_OPENAPI_URL
                            if ver == UCP_RELEASE_VERSION
                            else f"https://ucp.dev/{ver}/services/shopping/rest.openapi.json",
                        }
                    ]
                },
                "capabilities": caps,
                "payment_handlers": handlers,
            },
            "keys": [identity.public_jwk],
        }

    def _find_in_book(
        book: dict[str, Any], sku: str
    ) -> tuple[str, dict[str, Any]] | None:
        for cat, item in book["items"].items():
            if item["sku"] == sku:
                return cat, item
        return None

    def _build_checkout_wire(
        rec: dict[str, Any], book: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        eff_book = (
            book
            if book is not None
            else state.get_book(rec.get("scope_key", "default"))
        )
        ver = config["ucp_version"]
        active_caps = rec.get("negotiated_capabilities") or [CAP_CHECKOUT]
        cap_meta: dict[str, list[dict[str, Any]]] = {}
        for c in active_caps:
            cap_meta[c] = [{"version": ver}]
        handlers_meta: dict[str, list[dict[str, Any]]] = {}
        if config["advertise_payment_handler"]:
            handlers_meta[MOCK_PAYMENT_HANDLER_NS] = [
                {
                    "id": MOCK_PAYMENT_HANDLER_ID,
                    "version": ver,
                    "config": {"environment": "sandbox_test_only"},
                }
            ]
        out: dict[str, Any] = {
            "ucp": {
                "version": ver,
                "status": "success",
                "capabilities": cap_meta,
                "payment_handlers": handlers_meta,
            },
            "id": rec["id"],
            "status": rec["status"],
            "currency": state.currency,
            "line_items": rec["line_items"],
            "totals": rec["totals"],
            "links": [
                {
                    "type": "privacy_policy",
                    "url": f"{base_url}/ucp/legal/privacy",
                    "title": f"{eff_book['name']} Sandbox Privacy Notice",
                },
                {
                    "type": "terms_of_service",
                    "url": f"{base_url}/ucp/legal/terms",
                    "title": f"{eff_book['name']} Sandbox Terms",
                },
            ],
            "expires_at": rec["expires_at"],
        }
        if rec.get("buyer") is not None:
            out["buyer"] = rec["buyer"]
        if rec.get("fulfillment") is not None and CAP_FULFILLMENT in active_caps:
            out["fulfillment"] = rec["fulfillment"]
        if rec.get("payment") is not None:
            out["payment"] = rec["payment"]
        if rec.get("messages"):
            out["messages"] = rec["messages"]
        if rec.get("continue_url") or rec["status"] == "requires_escalation":
            out["continue_url"] = (
                rec.get("continue_url") or f"{base_url}/ucp/continue/{rec['id']}"
            )
        if rec.get("order") is not None:
            out["order"] = rec["order"]
        return out

    def _compute_checkout_state(
        cid: str,
        *,
        book: dict[str, Any],
        scope_key: str,
        raw_line_items: list[dict[str, Any]],
        buyer: dict[str, Any] | None,
        raw_fulfillment: dict[str, Any] | None,
        raw_payment: dict[str, Any] | None,
        negotiated_caps: list[str],
        existing_expires_at: str | None = None,
    ) -> tuple[dict[str, Any] | None, JSONResponse | None]:
        if not isinstance(raw_line_items, list) or not raw_line_items:
            return None, _error_response(
                "invalid_line_items",
                "Checkout must include at least one line item.",
                status_code=400,
                severity="recoverable",
                path_expr="$.line_items",
            )

        line_items: list[dict[str, Any]] = []
        messages: list[dict[str, Any]] = []
        stock_shortage = False
        subtotal = 0

        for idx, li in enumerate(raw_line_items):
            if not isinstance(li, dict):
                return None, _error_response(
                    "invalid_line_items",
                    f"line_items[{idx}] must be an object.",
                    status_code=400,
                    path_expr=f"$.line_items[{idx}]",
                )
            item_in = li.get("item") if isinstance(li.get("item"), dict) else {}
            sku = str(item_in.get("id") or "").strip()
            qty = li.get("quantity")
            if not sku:
                return None, _error_response(
                    "invalid_line_items",
                    f"line_items[{idx}].item.id is required.",
                    status_code=400,
                    path_expr=f"$.line_items[{idx}].item.id",
                )
            if isinstance(qty, bool) or not isinstance(qty, int) or qty < 1:
                return None, _error_response(
                    "invalid_quantity",
                    f"line_items[{idx}].quantity must be a positive integer.",
                    status_code=400,
                    path_expr=f"$.line_items[{idx}].quantity",
                )
            found = _find_in_book(book, sku)
            if not found:
                return None, _error_response(
                    "item_not_found",
                    f"Unknown SKU '{sku}' at {book['name']}.",
                    status_code=400,
                    severity="unrecoverable",
                    path_expr=f"$.line_items[{idx}].item.id",
                )
            _, catalog_item = found
            # Always use authoritative catalog price & title, NEVER client-supplied values!
            unit_price = int(catalog_item["price"])
            line_amt = unit_price * qty
            subtotal += line_amt
            li_id = str(li.get("id") or f"li_{idx + 1}_{sku}")
            line_items.append(
                {
                    "id": li_id,
                    "item": {
                        "id": catalog_item["sku"],
                        "title": catalog_item["name"],
                        "price": unit_price,
                    },
                    "quantity": qty,
                    "totals": [
                        {"type": "subtotal", "amount": line_amt},
                        {"type": "total", "amount": line_amt},
                    ],
                }
            )
            if int(catalog_item["stock"]) < qty:
                stock_shortage = True
                messages.append(
                    {
                        "type": "error",
                        "code": "out_of_stock",
                        "path": f"$.line_items[{idx}]",
                        "content": (
                            f"Requested {qty} × {catalog_item['name']} exceeds available "
                            f"sandbox stock ({catalog_item['stock']}) at {book['name']}."
                        ),
                        "severity": "recoverable",
                    }
                )

        # Fulfillment computation (2026-08-25 hierarchical structure)
        fulfillment_obj: dict[str, Any] | None = None
        fulfillment_fee = 0
        fulfillment_ready = True
        if CAP_FULFILLMENT in negotiated_caps:
            li_ids = [li["id"] for li in line_items]
            early_iso, late_iso = _eta_iso_window(int(book["eta"]))
            eta_lbl = _fmt_eta_label(int(book["eta"]))
            base_fee = int(book["fee"])
            options = [
                {
                    "id": "standard_local",
                    "title": f"{book['name']} Local Delivery",
                    "description": {
                        "plain": f"Delivered by merchant courier before {eta_lbl} IST"
                    },
                    "carrier": f"{book['name']} Dispatch",
                    "earliest_fulfillment_time": early_iso,
                    "latest_fulfillment_time": late_iso,
                    "totals": [{"type": "total", "amount": base_fee}],
                },
                {
                    "id": "scheduled_priority",
                    "title": f"{book['name']} Priority Slot",
                    "description": {
                        "plain": f"Dedicated priority dispatch arriving before {eta_lbl} IST"
                    },
                    "carrier": f"{book['name']} Express",
                    "earliest_fulfillment_time": early_iso,
                    "latest_fulfillment_time": late_iso,
                    "totals": [{"type": "total", "amount": base_fee + 5000}],
                },
            ]

            destinations: list[dict[str, Any]] = []
            selected_dest_id: str | None = None
            selected_opt_id: str | None = None

            if isinstance(raw_fulfillment, dict) and raw_fulfillment.get("methods"):
                m0 = raw_fulfillment["methods"][0]
                if isinstance(m0, dict):
                    raw_dests = m0.get("destinations") or []
                    for d_idx, d in enumerate(raw_dests):
                        if isinstance(d, dict):
                            did = str(d.get("id") or f"dest_{d_idx + 1}")
                            dest_clean = {k: v for k, v in d.items() if v is not None}
                            dest_clean["id"] = did
                            dest_clean["type"] = "shipping_address"
                            destinations.append(dest_clean)
                    if m0.get("selected_destination_id"):
                        selected_dest_id = str(m0["selected_destination_id"])
                    elif destinations:
                        selected_dest_id = destinations[0]["id"]
                    raw_groups = m0.get("groups") or []
                    if raw_groups and isinstance(raw_groups[0], dict):
                        req_opt = raw_groups[0].get("selected_option_id")
                        if req_opt in {o["id"] for o in options}:
                            selected_opt_id = str(req_opt)

            if selected_dest_id and selected_opt_id is None:
                selected_opt_id = "standard_local"

            if selected_opt_id:
                chosen_opt = next(o for o in options if o["id"] == selected_opt_id)
                fulfillment_fee = int(chosen_opt["totals"][0]["amount"])
            else:
                fulfillment_ready = False
                messages.append(
                    {
                        "type": "error",
                        "code": "missing_fulfillment",
                        "path": "$.fulfillment",
                        "content": "Select a shipping destination and delivery option before completing checkout.",
                        "severity": "recoverable",
                    }
                )

            group_obj: dict[str, Any] = {
                "id": "group_all",
                "line_item_ids": li_ids,
                "options": options if destinations else [],
                "selected_option_id": selected_opt_id,
            }
            fulfillment_obj = {
                "methods": [
                    {
                        "id": "method_shipping",
                        "type": "shipping",
                        "line_item_ids": li_ids,
                        "destinations": destinations,
                        "selected_destination_id": selected_dest_id,
                        "groups": [group_obj],
                    }
                ]
            }
        else:
            # Base checkout without fulfillment extension: no fulfillment fee added via extension
            fulfillment_fee = int(book["fee"])

        buyer_clean: dict[str, Any] | None = None
        if isinstance(buyer, dict) and any(
            str(buyer.get(k) or "").strip()
            for k in ("email", "full_name", "first_name", "last_name")
        ):
            buyer_clean = {k: v for k, v in buyer.items() if v is not None}

        totals = [
            {"type": "subtotal", "amount": subtotal},
            {"type": "fulfillment", "amount": fulfillment_fee},
            {"type": "total", "amount": subtotal + fulfillment_fee},
        ]

        status = (
            "ready_for_complete"
            if (fulfillment_ready and not stock_shortage)
            else "incomplete"
        )
        expires_at = existing_expires_at or (
            _now_ist() + timedelta(seconds=checkout_ttl_seconds)
        ).isoformat(timespec="seconds")
        # Never persist or echo sensitive payment credentials in checkout state.
        payment_clean: dict[str, Any] = {"instruments": []}
        if isinstance(raw_payment, dict):
            raw_instrs = raw_payment.get("instruments")
            if isinstance(raw_instrs, list):
                payment_clean["instruments"] = [
                    {k: v for k, v in i.items() if k != "credential"}
                    for i in raw_instrs
                    if isinstance(i, dict)
                ]
        return (
            {
                "id": cid,
                "scope_key": scope_key,
                "status": status,
                "line_items": line_items,
                "buyer": buyer_clean,
                "fulfillment": fulfillment_obj,
                "payment": payment_clean,
                "totals": totals,
                "messages": messages,
                "expires_at": expires_at,
                "negotiated_capabilities": negotiated_caps,
                "order": None,
                "continue_url": None,
                "eta_minutes": int(book["eta"]),
            },
            None,
        )

    async def _validate_request_context(
        request: Request, raw_body: bytes, *, expects_json_body: bool
    ) -> tuple[list[str] | None, JSONResponse | None]:
        if bootstrap_unconfigured:
            return None, _error_response(
                "service_initializing",
                "Merchant origin is not yet configured.",
                status_code=503,
            )
        if config["offline"]:
            return None, _error_response(
                "service_unavailable",
                f"Merchant {merchant_key} is temporarily offline.",
                status_code=503,
            )

        if expects_json_body:
            ct = request.headers.get("content-type", "").lower()
            if "application/json" not in ct:
                return None, _error_response(
                    "unsupported_media_type",
                    "Content-Type must be application/json.",
                    status_code=415,
                )

        # Resolve platform profile from UCP-Agent header & enforce protocol version + signatures
        agent_hdr = request.headers.get("ucp-agent")
        profile_url = parse_ucp_agent_profile_url(agent_hdr)
        negotiated_caps = [
            c
            for c, on in (
                (CAP_CHECKOUT, config["advertise_checkout"]),
                (CAP_FULFILLMENT, config["advertise_fulfillment"]),
            )
            if on
        ]
        platform_jwks: list[dict[str, Any]] = []

        if deployed and not profile_url:
            return None, _error_response(
                "ucp_agent_required",
                "UCP-Agent header with a trusted platform profile URI is required.",
                status_code=401,
            )

        if profile_url:
            try:
                p_doc, *_ = await fetch_ucp_profile(
                    profile_url,
                    allowed_origins=trusted_platform_origins,
                    cache=profile_cache,
                    ca_bundle=ca_bundle,
                    allow_loopback_http=allow_loopback_http,
                    timeout_s=eff_profile_timeout,
                )
            except UcpSecurityError as exc:
                return None, _error_response(
                    exc.code,
                    f"Unable to fetch platform profile from UCP-Agent: {exc.message}",
                    status_code=400 if exc.status_code == 400 else 424,
                )
            except Exception as exc:  # noqa: BLE001
                return None, _error_response(
                    "profile_unreachable",
                    f"Unable to reach platform profile '{profile_url}': {exc}",
                    status_code=424,
                )

            p_ucp = p_doc.get("ucp") if isinstance(p_doc, dict) else None
            if not isinstance(p_ucp, dict):
                return None, _error_response(
                    "invalid_platform_profile",
                    "Platform profile missing 'ucp' object.",
                    status_code=400,
                )
            p_ver = str(p_ucp.get("version") or "")
            if p_ver != config["ucp_version"]:
                return None, _error_response(
                    "version_unsupported",
                    (
                        f"Platform UCP version '{p_ver}' is unsupported; "
                        f"business supports '{config['ucp_version']}'."
                    ),
                    status_code=422,
                    severity="unrecoverable",
                )
            # Capability intersection (server-selects within platform-advertised set)
            p_caps = p_ucp.get("capabilities")
            if isinstance(p_caps, dict) and p_caps:
                negotiated_caps = [c for c in negotiated_caps if c in p_caps]
                if CAP_CHECKOUT not in negotiated_caps:
                    return None, _error_response(
                        "capability_unsupported",
                        f"Platform profile does not support required capability '{CAP_CHECKOUT}'.",
                        status_code=422,
                        severity="unrecoverable",
                    )
            platform_jwks = list(p_doc.get("keys") or p_doc.get("signing_keys") or [])

        # Verify RFC 9421 Signature when provided OR required
        has_sig = bool(
            request.headers.get("signature") or request.headers.get("signature-input")
        )
        if has_sig or config["require_signatures"]:
            if not has_sig:
                return None, _error_response(
                    "signature_required",
                    "RFC 9421 Signature and Signature-Input headers are required.",
                    status_code=401,
                )
            # Behind Cloud Run TLS termination, reconstruct canonical URL from configured HTTPS base_url
            # rather than trusting forwarded or proxy-rewritten Host/scheme headers.
            canonical_url = (
                f"{base_url}{request.url.path}"
                + (f"?{request.url.query}" if request.url.query else "")
                if deployed
                else str(request.url)
            )
            ok, msg = verify_http_request_signature(
                method=request.method,
                url=canonical_url,
                headers=dict(request.headers),
                body=raw_body,
                jwks=platform_jwks,
            )
            if not ok:
                return None, _error_response(
                    "signature_invalid",
                    msg,
                    status_code=401,
                )

        return negotiated_caps, None

    # ---- Discovery, Legal & Static Metadata Routes ----

    @app.get("/health")
    @app.get("/api/health")
    def health():
        if config["offline"]:
            return JSONResponse({"status": "offline"}, status_code=503)
        try:
            state.health()
        except Exception:  # noqa: BLE001
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return {
            "status": "ok",
            "merchant": merchant_key,
            "ucp_version": config["ucp_version"],
            "store": state.kind,
            "initializing": bootstrap_unconfigured,
        }

    @app.get("/.well-known/ucp")
    def discovery():
        if bootstrap_unconfigured:
            return JSONResponse({"error": "service_initializing"}, status_code=503)
        if config["offline"]:
            return JSONResponse({"error": "offline"}, status_code=503)
        if config["malformed_profile"]:
            return JSONResponse(
                {"broken": True, "note": "Simulated malformed profile"},
                headers={"Cache-Control": "no-store"},
            )
        return JSONResponse(
            _business_profile_doc(),
            headers={"Cache-Control": "public, max-age=300"},
        )

    @app.get("/catalog")
    def catalog(request: Request):
        if bootstrap_unconfigured:
            return JSONResponse({"error": "service_initializing"}, status_code=503)
        if config["offline"]:
            return JSONResponse({"error": "offline"}, status_code=503)
        return state.get_book(_extract_scope_key(request))

    @app.get("/ucp/specs/mock-payment-handler", response_class=HTMLResponse)
    def mock_handler_spec():
        return (
            "<!doctype html><html><head><title>SWARM Sandbox Mock Payment Handler</title></head>"
            "<body><h1>SWARM UCP Sandbox Mock Payment Handler</h1>"
            "<p>Test-only payment handler (id: mock_payment_handler). Accepts test tokens "
            "<code>success_token</code>, <code>fail_token</code>, and <code>escalate_token</code>. "
            "No real money is ever moved.</p></body></html>"
        )

    @app.get("/ucp/schemas/mock-payment-handler.json")
    def mock_handler_schema():
        return {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": f"{base_url}/ucp/schemas/mock-payment-handler.json",
            "title": "SWARM Sandbox Mock Payment Handler Config",
            "type": "object",
            "properties": {
                "environment": {"type": "string", "const": "sandbox_test_only"},
                "test_tokens": {"type": "array", "items": {"type": "string"}},
            },
        }

    @app.get("/ucp/legal/privacy", response_class=HTMLResponse)
    def legal_privacy():
        return "<!doctype html><html><body><h1>Sandbox Privacy Notice</h1><p>Synthetic test data only.</p></body></html>"

    @app.get("/ucp/legal/terms", response_class=HTMLResponse)
    def legal_terms():
        return "<!doctype html><html><body><h1>Sandbox Terms</h1><p>Simulated sandbox procurement only; no real purchases.</p></body></html>"

    @app.get("/ucp/continue/{cid}", response_class=HTMLResponse)
    def continuation_page(cid: str, request: Request):
        scope_key = _extract_scope_key(request)
        rec = state.get_checkout(cid)
        if not rec or (
            scope_key != "default" and rec.get("scope_key", "default") != scope_key
        ):
            return HTMLResponse(
                "<!doctype html><html><body><h1>Checkout not found</h1></body></html>",
                status_code=404,
            )
        safe_id = html.escape(cid)
        safe_status = html.escape(str(rec.get("status")))
        return (
            f"<!doctype html><html><head><title>Continue Checkout {safe_id}</title></head>"
            f"<body><h1>SWARM Sandbox Continuation Handoff</h1>"
            f"<p>Checkout <code>{safe_id}</code> is currently <strong>{safe_status}</strong>.</p>"
            f"<p>This sandbox continuation page satisfies UCP <code>requires_escalation</code> handoff requirements. "
            f"No real payment or personal data is collected.</p></body></html>"
        )

    @app.get("/orders/{order_id}", response_class=HTMLResponse)
    def order_permalink(order_id: str, request: Request):
        safe_oid = html.escape(order_id)
        book_name = state.get_book(_extract_scope_key(request))["name"]
        return (
            f"<!doctype html><html><head><title>Sandbox Order {safe_oid}</title></head>"
            f"<body><h1>Simulated Sandbox Order Confirmation</h1>"
            f"<p>Order ID: <code>{safe_oid}</code></p>"
            f"<p>Merchant: {html.escape(book_name)} · Simulated UCP sandbox order only. No real purchase or payment.</p>"
            f"</body></html>"
        )

    # ---- UCP 2026-08-25 Shopping Checkout REST Endpoints ----

    @app.post("/ucp/v1/checkout-sessions")
    async def create_checkout(request: Request):
        raw_body = await request.body()
        negotiated_caps, err = await _validate_request_context(
            request, raw_body, expects_json_body=True
        )
        if err:
            return err
        assert negotiated_caps is not None

        scope_key = _extract_scope_key(request)
        idem_key = request.headers.get("idempotency-key", "").strip()
        body_hash = _json_sha256(raw_body)
        try:
            body = json.loads(raw_body.decode("utf-8"))
        except ValueError:
            return _error_response(
                "invalid_json", "Request body must be valid JSON.", status_code=400
            )
        if not isinstance(body, dict):
            return _error_response(
                "invalid_json", "Request body must be a JSON object.", status_code=400
            )

        def _do_create(get_b, save_c, _save_b):
            book = get_b(scope_key)
            cid = f"chk_{merchant_key.lower()}_{uuid.uuid4().hex[:12]}"
            rec, build_err = _compute_checkout_state(
                cid,
                book=book,
                scope_key=scope_key,
                raw_line_items=body.get("line_items") or [],
                buyer=body.get("buyer"),
                raw_fulfillment=body.get("fulfillment"),
                raw_payment=body.get("payment"),
                negotiated_caps=negotiated_caps,
            )
            if build_err:
                return ("err", build_err)
            assert rec is not None
            save_c(rec)
            wire = _build_checkout_wire(rec, book=book)
            return ("ok", (rec, 201, wire))

        kind, payload = await asyncio.to_thread(
            state.run_create_txn,
            path=request.url.path,
            idem_key=idem_key,
            body_hash=body_hash,
            fn=_do_create,
        )
        if kind == "replay":
            prev_hash, prev_status, prev_body = payload
            if prev_hash != body_hash:
                return _error_response(
                    "idempotency_conflict",
                    "Idempotency-Key reused with a different request payload.",
                    status_code=409,
                )
            return _signed_json(prev_body, status_code=prev_status)
        if kind == "err":
            return payload
        _, status_code, wire = payload
        return _signed_json(wire, status_code=status_code)

    @app.get("/ucp/v1/checkout-sessions/{cid}")
    async def get_checkout(cid: str, request: Request):
        _, err = await _validate_request_context(request, b"", expects_json_body=False)
        if err:
            return err
        scope_key = _extract_scope_key(request)
        rec = await asyncio.to_thread(state.get_checkout, cid)
        if not rec or (
            scope_key != "default" and rec.get("scope_key", "default") != scope_key
        ):
            return _error_response(
                "checkout_not_found",
                f"Checkout session '{cid}' not found.",
                status_code=404,
            )
        book = await asyncio.to_thread(state.get_book, rec.get("scope_key", "default"))
        return _signed_json(_build_checkout_wire(rec, book=book), status_code=200)

    @app.put("/ucp/v1/checkout-sessions/{cid}")
    async def update_checkout(cid: str, request: Request):
        raw_body = await request.body()
        negotiated_caps, err = await _validate_request_context(
            request, raw_body, expects_json_body=True
        )
        if err:
            return err
        assert negotiated_caps is not None

        scope_key = _extract_scope_key(request)
        idem_key = request.headers.get("idempotency-key", "").strip()
        body_hash = _json_sha256(raw_body)
        try:
            body = json.loads(raw_body.decode("utf-8"))
        except ValueError:
            return _error_response(
                "invalid_json", "Request body must be valid JSON.", status_code=400
            )
        if not isinstance(body, dict):
            return _error_response(
                "invalid_json", "Request body must be a JSON object.", status_code=400
            )

        def _do_update(existing, get_b, save_c):
            if not existing or (
                scope_key != "default"
                and existing.get("scope_key", "default") != scope_key
            ):
                return (
                    "err",
                    _error_response(
                        "checkout_not_found",
                        f"Checkout session '{cid}' not found.",
                        status_code=404,
                    ),
                )
            eff_scope = existing.get("scope_key", scope_key)
            book = get_b(eff_scope)
            if existing["status"] == "complete_in_progress":
                wire = _build_checkout_wire(existing, book=book)
                wire["messages"] = list(wire.get("messages") or []) + [
                    {
                        "type": "error",
                        "code": "complete_in_progress",
                        "content": "Update is not permitted while checkout completion is in progress.",
                        "severity": "recoverable",
                    }
                ]
                return ("err", _signed_json(wire, status_code=200))
            if existing["status"] in ("completed", "canceled"):
                return (
                    "err",
                    _error_response(
                        "invalid_state",
                        f"Checkout session '{cid}' is in terminal state '{existing['status']}'.",
                        status_code=409,
                    ),
                )
            rec, build_err = _compute_checkout_state(
                cid,
                book=book,
                scope_key=eff_scope,
                raw_line_items=body.get("line_items") or [],
                buyer=body.get("buyer"),
                raw_fulfillment=body.get("fulfillment"),
                raw_payment=body.get("payment"),
                negotiated_caps=existing.get("negotiated_capabilities")
                or negotiated_caps,
                existing_expires_at=existing.get("expires_at"),
            )
            if build_err:
                return ("err", build_err)
            assert rec is not None
            save_c(rec)
            wire = _build_checkout_wire(rec, book=book)
            return ("ok", (rec, 200, wire))

        kind, payload = await asyncio.to_thread(
            state.run_update_txn,
            cid=cid,
            path=request.url.path,
            idem_key=idem_key,
            body_hash=body_hash,
            fn=_do_update,
        )
        if kind == "replay":
            prev_hash, prev_status, prev_body = payload
            if prev_hash != body_hash:
                return _error_response(
                    "idempotency_conflict",
                    "Idempotency-Key reused with a different update payload.",
                    status_code=409,
                )
            return _signed_json(prev_body, status_code=prev_status)
        if kind == "err":
            return payload
        _, status_code, wire = payload
        return _signed_json(wire, status_code=status_code)

    @app.post("/ucp/v1/checkout-sessions/{cid}/complete")
    async def complete_checkout(cid: str, request: Request):
        raw_body = await request.body()
        _, err = await _validate_request_context(
            request, raw_body, expects_json_body=True
        )
        if err:
            return err

        if config["fail_complete"]:
            return _error_response(
                "merchant_completion_error",
                f"Simulated completion failure at {_default_merchant_book(merchant_key)['name']}.",
                status_code=503,
            )

        scope_key = _extract_scope_key(request)
        idem_key = request.headers.get("idempotency-key", "").strip()
        body_hash = _json_sha256(raw_body)
        try:
            body = json.loads(raw_body.decode("utf-8"))
        except ValueError:
            return _error_response(
                "invalid_json", "Request body must be valid JSON.", status_code=400
            )
        if not isinstance(body, dict):
            return _error_response(
                "invalid_json", "Request body must be a JSON object.", status_code=400
            )

        def _do_complete(rec, book, save_c, save_b):
            if not rec or (
                scope_key != "default" and rec.get("scope_key", "default") != scope_key
            ):
                return (
                    "err",
                    _error_response(
                        "checkout_not_found",
                        f"Checkout session '{cid}' not found.",
                        status_code=404,
                    ),
                )
            if rec["status"] == "canceled":
                return (
                    "err",
                    _error_response(
                        "checkout_canceled",
                        "Cannot complete a canceled checkout session.",
                        status_code=409,
                    ),
                )
            if rec["status"] == "completed":
                return (
                    "err",
                    _error_response(
                        "checkout_already_completed",
                        "Checkout session has already been completed.",
                        status_code=409,
                    ),
                )

            try:
                exp_dt = datetime.fromisoformat(rec["expires_at"])
                if exp_dt <= _now_ist():
                    return (
                        "err",
                        _error_response(
                            "checkout_expired",
                            "Checkout session has expired; create a fresh checkout.",
                            status_code=409,
                        ),
                    )
            except ValueError:
                pass

            for li in rec["line_items"]:
                sku = li["item"]["id"]
                found = _find_in_book(book, sku)
                if not found or int(found[1]["stock"]) < int(li["quantity"]):
                    return (
                        "err",
                        _error_response(
                            "out_of_stock",
                            f"Insufficient sandbox stock for SKU '{sku}' at {book['name']}.",
                            status_code=409,
                        ),
                    )

            if rec["status"] != "ready_for_complete":
                rec["status"] = "requires_escalation"
                rec["continue_url"] = f"{base_url}/ucp/continue/{cid}"
                rec["messages"] = [
                    {
                        "type": "error",
                        "code": "buyer_input_required",
                        "content": (
                            "Buyer details and fulfillment selection are required before "
                            "completing checkout. Continue at the merchant handoff URL."
                        ),
                        "severity": "requires_buyer_input",
                    }
                ]
                save_c(rec)
                wire = _build_checkout_wire(rec, book=book)
                return ("ok", (rec, 200, wire))

            if not config["advertise_payment_handler"]:
                return (
                    "err",
                    _error_response(
                        "payment_handler_unavailable",
                        "No payment handler is enabled for this merchant.",
                        status_code=400,
                    ),
                )
            payment_in = body.get("payment")
            instruments = (
                payment_in.get("instruments")
                if isinstance(payment_in, dict)
                and isinstance(payment_in.get("instruments"), list)
                else []
            )
            if not instruments:
                return (
                    "err",
                    _error_response(
                        "payment_instrument_required",
                        "A valid test payment instrument is required to complete checkout.",
                        status_code=400,
                        path_expr="$.payment.instruments",
                    ),
                )
            instr = instruments[0] if isinstance(instruments[0], dict) else {}
            if instr.get("handler_id") != MOCK_PAYMENT_HANDLER_ID:
                return (
                    "err",
                    _error_response(
                        "payment_handler_unsupported",
                        f"Unsupported payment handler '{instr.get('handler_id')}'. Only '{MOCK_PAYMENT_HANDLER_ID}' is accepted in sandbox.",
                        status_code=400,
                        path_expr="$.payment.instruments[0].handler_id",
                    ),
                )
            cred = (
                instr.get("credential")
                if isinstance(instr.get("credential"), dict)
                else {}
            )
            cred_type = str(cred.get("type") or "token")
            if cred_type == "card":
                card_num = str(cred.get("number") or "")
                if not (
                    len(card_num) >= 12
                    and card_num.isdigit()
                    and card_num.startswith("4242")
                ):
                    return (
                        "err",
                        _error_response(
                            "payment_failed",
                            "Simulated sandbox card declined (only synthetic test card 4242... is accepted).",
                            status_code=402,
                            severity="recoverable",
                        ),
                    )
            else:
                binding = (
                    cred.get("binding")
                    if isinstance(cred.get("binding"), dict)
                    else None
                )
                if (
                    binding
                    and binding.get("checkout_id")
                    and binding.get("checkout_id") != cid
                ):
                    return (
                        "err",
                        _error_response(
                            "token_binding_mismatch",
                            "Bound payment token checkout_id does not match this checkout session.",
                            status_code=400,
                            severity="unrecoverable",
                        ),
                    )
                test_tok = str(cred.get("token") or "")
                if test_tok == "escalate_token":  # noqa: S105 - UCP mock payment handler test sentinel
                    rec["status"] = "requires_escalation"
                    rec["continue_url"] = f"{base_url}/ucp/continue/{cid}"
                    rec["messages"] = [
                        {
                            "type": "error",
                            "code": "payment_review_required",
                            "content": "Simulated 3DS/buyer review required on merchant handoff page.",
                            "severity": "requires_buyer_review",
                        }
                    ]
                    save_c(rec)
                    wire = _build_checkout_wire(rec, book=book)
                    return ("ok", (rec, 200, wire))
                if test_tok != "success_token":  # noqa: S105 - UCP mock payment handler test sentinel
                    return (
                        "err",
                        _error_response(
                            "payment_failed",
                            "Simulated sandbox payment declined (use test token 'success_token').",
                            status_code=402,
                            severity="recoverable",
                        ),
                    )

            for li in rec["line_items"]:
                found = _find_in_book(book, li["item"]["id"])
                assert found is not None
                cat, _ = found
                book["items"][cat]["stock"] -= int(li["quantity"])
            book["version"] = int(book.get("version", 1)) + 1
            save_b(book)

            order_id = f"ORD-{merchant_key}-{uuid.uuid4().hex[:10].upper()}"
            rec["status"] = "completed"
            rec["messages"] = [
                {
                    "type": "info",
                    "code": "sandbox_order_completed",
                    "content": f"Simulated sandbox order {order_id} confirmed at {book['name']}. No real money charged.",
                }
            ]
            safe_instr = {k: v for k, v in instr.items() if k != "credential"}
            rec["payment"] = {"instruments": [safe_instr]}
            rec["order"] = {
                "id": order_id,
                "label": f"Sandbox Order {order_id}",
                "permalink_url": f"{base_url}/orders/{order_id}",
            }
            save_c(rec)
            wire = _build_checkout_wire(rec, book=book)
            return ("ok", (rec, 200, wire))

        kind, payload = await asyncio.to_thread(
            state.run_complete_txn,
            cid=cid,
            scope_key=scope_key,
            path=request.url.path,
            idem_key=idem_key,
            body_hash=body_hash,
            fn=_do_complete,
        )
        if kind == "replay":
            prev_hash, prev_status, prev_body = payload
            if prev_hash != body_hash:
                return _error_response(
                    "idempotency_conflict",
                    "Idempotency-Key reused with a different completion payload.",
                    status_code=409,
                )
            return _signed_json(prev_body, status_code=prev_status)
        if kind == "err":
            return payload
        _, status_code, wire = payload
        return _signed_json(wire, status_code=status_code)

    @app.post("/ucp/v1/checkout-sessions/{cid}/cancel")
    async def cancel_checkout(cid: str, request: Request):
        raw_body = await request.body()
        _, err = await _validate_request_context(
            request, raw_body, expects_json_body=False
        )
        if err:
            return err

        scope_key = _extract_scope_key(request)
        idem_key = request.headers.get("idempotency-key", "").strip()
        body_hash = (
            _json_sha256(raw_body) if raw_body else hashlib.sha256(b"").hexdigest()
        )

        def _do_cancel(rec, save_c):
            if not rec or (
                scope_key != "default" and rec.get("scope_key", "default") != scope_key
            ):
                return (
                    "err",
                    _error_response(
                        "checkout_not_found",
                        f"Checkout session '{cid}' not found.",
                        status_code=404,
                    ),
                )
            if rec["status"] == "completed":
                return (
                    "err",
                    _error_response(
                        "order_already_completed",
                        "Cannot cancel a completed order through checkout cancellation.",
                        status_code=409,
                    ),
                )
            rec["status"] = "canceled"
            rec["messages"] = [
                {
                    "type": "info",
                    "code": "checkout_canceled",
                    "content": f"Checkout session {cid} canceled.",
                }
            ]
            save_c(rec)
            wire = _build_checkout_wire(rec)
            return ("ok", (rec, 200, wire))

        kind, payload = await asyncio.to_thread(
            state.run_cancel_txn,
            cid=cid,
            path=request.url.path,
            idem_key=idem_key,
            body_hash=body_hash,
            fn=_do_cancel,
        )
        if kind == "replay":
            prev_hash, prev_status, prev_body = payload
            if prev_hash != body_hash:
                return _error_response(
                    "idempotency_conflict",
                    "Idempotency-Key reused with a different cancel payload.",
                    status_code=409,
                )
            return _signed_json(prev_body, status_code=prev_status)
        if kind == "err":
            return payload
        _, status_code, wire = payload
        return _signed_json(wire, status_code=status_code)

    # ---- Isolated Sandbox Testing Controls (DISABLED unconditionally in deployed mode) ----

    if testing_controls_enabled:

        @app.post("/testing/control")
        async def testing_control(request: Request):
            if request.headers.get("simulation-secret") != sim_secret:
                return JSONResponse({"error": "forbidden"}, status_code=403)
            body = await request.json()
            if body.get("reset"):
                state.reset()
                profile_cache.clear()
                config.update(
                    ucp_version=ucp_version,
                    advertise_checkout=advertise_checkout,
                    advertise_fulfillment=advertise_fulfillment,
                    advertise_payment_handler=advertise_payment_handler,
                    require_signatures=require_signatures,
                    malformed_profile=malformed_profile,
                    offline=False,
                    fail_complete=False,
                )
            for k in (
                "ucp_version",
                "advertise_checkout",
                "advertise_fulfillment",
                "advertise_payment_handler",
                "require_signatures",
                "malformed_profile",
                "offline",
                "fail_complete",
            ):
                if k in body:
                    config[k] = body[k]
            if "book_patch" in body and isinstance(body["book_patch"], dict):
                book = state.get_book()
                for bk, bv in body["book_patch"].items():
                    if bk == "items" and isinstance(bv, dict):
                        for cat, patch in bv.items():
                            if cat in book["items"]:
                                book["items"][cat].update(patch)
                    else:
                        book[bk] = bv
                state.save_book(book)
            if "force_status" in body and isinstance(body["force_status"], dict):
                cid = body["force_status"].get("id")
                st = body["force_status"].get("status")
                rec = state.get_checkout(str(cid))
                if rec and st:
                    rec["status"] = str(st)
                    if "expires_at" in body["force_status"]:
                        rec["expires_at"] = str(body["force_status"]["expires_at"])
                    state.save_checkout(rec)
            return {"ok": True, "config": config}

    return app


def build_deployed_merchant_app() -> FastAPI:
    """FastAPI factory invoked by `start.py` when `SWARM_ROLE=merchant` on Cloud Run."""
    merchant_key = os.getenv("SWARM_UCP_MERCHANT", "").strip().upper()
    if merchant_key not in ("A", "B", "C"):
        raise RuntimeError(
            "SWARM_UCP_MERCHANT must be 'A', 'B', or 'C' when SWARM_ROLE=merchant"
        )
    origin_raw = os.getenv("SWARM_UCP_MERCHANT_ORIGIN", "").strip()
    is_bootstrap = origin_raw.lower() == "bootstrap"
    raw_trusted = os.getenv("SWARM_UCP_TRUSTED_PLATFORM_ORIGINS", "").strip()
    trusted = {o.strip() for o in raw_trusted.split(",") if o.strip()}
    store_kind = os.getenv("SWARM_STORE", "firestore").strip().lower() or "firestore"
    return create_ucp_merchant_app(
        merchant_key,
        public_base_url="https://bootstrap.invalid" if is_bootstrap else origin_raw,
        deployed=True,
        store_kind=store_kind,
        trusted_platform_origins=trusted if not is_bootstrap else None,
        testing_controls_enabled=False,
        bootstrap_unconfigured=is_bootstrap,
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run one SWARM UCP 2026-08-25 sandbox merchant."
    )
    parser.add_argument("--merchant", choices=["A", "B", "C"], default="A")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8801)
    parser.add_argument("--public-url", default="")
    parser.add_argument("--db", default="")
    parser.add_argument("--currency", default="INR")
    parser.add_argument("--tls", action="store_true", help="Serve over local CA HTTPS")
    parser.add_argument("--cert-dir", default=".runtime/ucp-tls")
    parser.add_argument("--no-fulfillment", action="store_true")
    parser.add_argument("--no-checkout", action="store_true")
    parser.add_argument("--ucp-version", default=UCP_RELEASE_VERSION)
    parser.add_argument("--require-signatures", action="store_true")
    args = parser.parse_args()

    scheme = "https" if args.tls else "http"
    public_url = args.public_url or f"{scheme}://{args.host}:{args.port}"
    ssl_kwargs: dict[str, Any] = {}
    ca_bundle: str | bool = True
    if args.tls:
        ca_path, cert_path, key_path = ensure_local_tls_certs(Path(args.cert_dir))
        ssl_kwargs = {"ssl_certfile": str(cert_path), "ssl_keyfile": str(key_path)}
        ca_bundle = str(ca_path)

    app = create_ucp_merchant_app(
        args.merchant,
        public_base_url=public_url,
        db_path=args.db or None,
        ucp_version=args.ucp_version,
        currency=args.currency,
        advertise_checkout=not args.no_checkout,
        advertise_fulfillment=not args.no_fulfillment,
        require_signatures=args.require_signatures,
        ca_bundle=ca_bundle,
    )
    print(f"SWARM UCP Merchant {args.merchant} listening at {public_url}", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning", **ssl_kwargs)


if __name__ == "__main__":
    main()

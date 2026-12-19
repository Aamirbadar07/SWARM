"""Comprehensive offline tests for Razorpay Test Mode integration, dynamic repricing,
anti-replay, price-change-during-payment reconciliation, webhooks, and isolation.

Zero live Razorpay or retailer calls. Uses httpx.MockTransport and temp SQLite DBs.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from backend.payment_api import create_payment_router
from backend.payment_store import PaymentSqlStore
from backend.razorpay_service import (
    RazorpayError,
    RazorpayService,
    load_test_credentials,
)
from backend.store import SqlStore
from backend.ucp_store import UcpSqlStore

FAKE_KEY_ID = "rzp_test_FakeUnitKey123"
FAKE_SECRET = "fake_unit_secret_only_for_tests"  # noqa: S105
FAKE_WH_SECRET = "fake_webhook_secret_only_for_tests"  # noqa: S105


def _sign(order_id: str, payment_id: str, secret: str = FAKE_SECRET) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        f"{order_id}|{payment_id}".encode(),
        hashlib.sha256,
    ).hexdigest()


def _sign_wh(raw: bytes, secret: str = FAKE_WH_SECRET) -> str:
    return hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()


def _make_ucp_doc(
    *,
    sid: str,
    rev: int,
    digest: str,
    total_paise: int,
    merchants: dict[str, int],
    approved: bool = True,
    status: str = "ready_for_complete",
    reconciled: bool = True,
) -> dict:
    checkouts = {}
    for k, amt in merchants.items():
        checkouts[k] = {
            "merchant_key": k,
            "merchant_name": {
                "A": "Garden Kitchen",
                "B": "Citrus Market",
                "C": "Cocoa Corner",
            }[k],
            "checkout_id": f"chk_{k.lower()}_test",
            "status": status,
            "subtotal": amt - 10000,
            "fulfillment_fee": 10000,
            "total": amt,
            "reconciled": reconciled,
            "superseded": False,
        }
    return {
        "session_id": sid,
        "plan_rev": rev,
        "sandbox_rev": rev,
        "current_digest": digest,
        "authoritative_total": total_paise,
        "checkouts": checkouts,
        "approval": (
            {
                "rev": rev,
                "digest": digest,
                "authoritative_total": total_paise,
                "valid": True,
            }
            if approved
            else None
        ),
    }


def _make_mock_razorpay(
    *,
    order_id: str = "order_TestABC123",
    payment_status: str = "captured",
    payment_captured: bool = True,
    payment_amount: int | None = None,
    payment_currency: str = "INR",
    payment_order_id: str | None = None,
    amount_refunded: int = 0,
    calls: list[tuple[str, str, dict | None]] | None = None,
) -> RazorpayService:
    captured_amount = {"val": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode()) if req.content else None
        if calls is not None:
            calls.append((req.method, req.url.path, body))
        if req.method == "POST" and req.url.path.endswith("/orders"):
            amt = int((body or {})["amount"])
            captured_amount["val"] = amt
            return httpx.Response(
                200,
                json={
                    "id": order_id,
                    "amount": amt,
                    "currency": "INR",
                    "status": "created",
                    "receipt": (body or {}).get("receipt", "rcpt"),
                },
            )
        if req.method == "GET" and "/payments/" in req.url.path:
            pid = req.url.path.rsplit("/", 1)[-1]
            return httpx.Response(
                200,
                json={
                    "id": pid,
                    "order_id": payment_order_id or order_id,
                    "amount": payment_amount
                    if payment_amount is not None
                    else captured_amount["val"],
                    "currency": payment_currency,
                    "status": payment_status,
                    "captured": payment_captured,
                    "amount_refunded": amount_refunded,
                    "method": "upi",
                },
            )
        if req.method == "GET" and req.url.path.endswith("/orders"):
            return httpx.Response(
                200, json={"entity": "collection", "count": 0, "items": []}
            )
        return httpx.Response(404, json={"error": {"description": "not found"}})

    return RazorpayService(
        key_id=FAKE_KEY_ID,
        key_secret=FAKE_SECRET,
        webhook_secret=FAKE_WH_SECRET,
        transport=httpx.MockTransport(handler),
    )


class TestRazorpayKeyAndServiceValidation(unittest.TestCase):
    def test_rejects_live_key_and_live_flag(self) -> None:
        with patch.dict(os.environ, {"SWARM_RAZORPAY_LIVE_ENABLED": "0"}, clear=False):
            with self.assertRaises(RazorpayError) as e1:
                load_test_credentials("rzp_live_ABC123", "secret")
            self.assertEqual(e1.exception.code, "live_key_rejected")

        with patch.dict(os.environ, {"SWARM_RAZORPAY_LIVE_ENABLED": "1"}, clear=False):
            with self.assertRaises(RazorpayError) as e2:
                load_test_credentials(FAKE_KEY_ID, FAKE_SECRET)
            self.assertEqual(e2.exception.code, "live_mode_blocked")

    def test_accepts_only_test_key_format(self) -> None:
        with patch.dict(os.environ, {"SWARM_RAZORPAY_LIVE_ENABLED": "0"}, clear=False):
            kid, sec = load_test_credentials(FAKE_KEY_ID, FAKE_SECRET)
            self.assertEqual(kid, FAKE_KEY_ID)
            self.assertEqual(sec, FAKE_SECRET)
            with self.assertRaises(RazorpayError):
                load_test_credentials("not_a_key", FAKE_SECRET)


class TestRazorpayPaymentLifecycle(unittest.TestCase):
    def _build_env(
        self,
        *,
        rzp: RazorpayService,
        ucp_state_holder: dict,
        complete_holder: dict | None = None,
        owner_header: str = "owner_A",
    ):
        eng = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        sb = SqlStore("sqlite:///:memory:")
        sb.engine = eng
        with eng.begin() as conn:
            conn.exec_driver_sql(
                "CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, owner TEXT, data TEXT)"
            )
        ps = PaymentSqlStore(eng)
        us = UcpSqlStore(eng)

        async def _refresh(_req, _sid):
            return json.loads(json.dumps(ucp_state_holder["doc"]))

        async def _complete(_req, _sid, _rev, _digest):
            if complete_holder and "fn" in complete_holder:
                return complete_holder["fn"](_sid, _rev, _digest)
            doc = json.loads(json.dumps(ucp_state_holder["doc"]))
            receipts = []
            for k, c in doc["checkouts"].items():
                if not c.get("superseded") and c["status"] != "canceled":
                    c["status"] = "completed"
                    c["order"] = {"id": f"ORD-{k}-TEST123"}
                    receipts.append(k)
            doc["partial_outcome"] = {
                "state": "complete",
                "succeeded": receipts,
                "failed": [],
                "uncertain": [],
                "summary": f"Completed {len(receipts)} UCP sandbox merchant checkout(s).",
            }
            ucp_state_holder["doc"] = doc
            return doc

        app = FastAPI()

        @app.middleware("http")
        async def _inject_owner(req, call_next):
            req.state.owner = req.headers.get("X-Test-Owner", owner_header)
            return await call_next(req)

        app.include_router(
            create_payment_router(
                payment_store=ps,
                ucp_store=us,
                sandbox_store=sb,
                razorpay_service=rzp,
                ucp_refresh_fn=_refresh,
                ucp_complete_fn=_complete,
            )
        )
        return TestClient(app), sb, ps, us

    def test_full_section9_flow_and_repricing_4050(self) -> None:
        calls: list[tuple[str, str, dict | None]] = []
        rzp = _make_mock_razorpay(order_id="order_Sec94050", calls=calls)
        holder = {
            "doc": _make_ucp_doc(
                sid="sess_sec9",
                rev=2,
                digest="dig_3900",
                total_paise=390000,
                merchants={"A": 130000, "B": 100000, "C": 160000},
            )
        }
        tc, sb, _, _ = self._build_env(rzp=rzp, ucp_state_holder=holder)
        sb.create("owner_A", {"id": "sess_sec9", "rev": 2})

        with patch.dict(
            os.environ,
            {
                "SWARM_RAZORPAY_TEST_ENABLED": "1",
                "SWARM_RAZORPAY_LIVE_ENABLED": "0",
                "SWARM_DEPLOYED": "0",
                "RAZORPAY_TEST_KEY_ID": FAKE_KEY_ID,
                "RAZORPAY_TEST_KEY_SECRET": FAKE_SECRET,
            },
            clear=False,
        ):
            # Simulate brownie price jump ₹30 -> ₹40 invalidating old ₹3,900 approval
            holder["doc"] = _make_ucp_doc(
                sid="sess_sec9",
                rev=3,
                digest="dig_4050",
                total_paise=405000,
                merchants={"A": 130000, "B": 275000},
                approved=False,
            )
            r_stale = tc.post(
                "/api/payments/razorpay/create-order",
                json={"session_id": "sess_sec9", "rev": 2, "digest": "dig_3900"},
            )
            self.assertEqual(r_stale.status_code, 409)

            # Re-approve ₹4,050 (Garden Kitchen ₹1,300 + Citrus Market ₹2,750; Cocoa Corner excluded)
            holder["doc"]["approval"] = {
                "rev": 3,
                "digest": "dig_4050",
                "authoritative_total": 405000,
                "valid": True,
            }
            r_ord = tc.post(
                "/api/payments/razorpay/create-order",
                json={"session_id": "sess_sec9", "rev": 3, "digest": "dig_4050"},
            )
            self.assertEqual(r_ord.status_code, 200)
            ord_data = r_ord.json()
            self.assertEqual(ord_data["amount"], 405000)
            self.assertEqual(ord_data["order_id"], "order_Sec94050")
            attempt_id = ord_data["attempt"]["attempt_id"]

            # Duplicate create-order returns same idempotent order without calling Razorpay again
            r_dup = tc.post(
                "/api/payments/razorpay/create-order",
                json={"session_id": "sess_sec9", "rev": 3, "digest": "dig_4050"},
            )
            self.assertEqual(r_dup.status_code, 200)
            self.assertEqual(r_dup.json()["order_id"], "order_Sec94050")
            self.assertEqual(
                sum(1 for m, p, _ in calls if m == "POST" and p.endswith("/orders")), 1
            )

            # Verify valid captured payment -> completes A & B only (C canceled / not present)
            pay_id = "pay_Captured4050"
            sig = _sign("order_Sec94050", pay_id)
            r_ver = tc.post(
                "/api/payments/razorpay/verify",
                json={
                    "attempt_id": attempt_id,
                    "outcome": "success",
                    "razorpay_order_id": "order_Sec94050",
                    "razorpay_payment_id": pay_id,
                    "razorpay_signature": sig,
                },
            )
            self.assertEqual(r_ver.status_code, 200)
            att = r_ver.json()["attempt"]
            self.assertEqual(att["state"], "COMPLETED")
            self.assertEqual(set(att["ucp_receipts"].keys()), {"A", "B"})
            self.assertNotIn("C", att["ucp_receipts"])

            # Verify exact receipt downloadable & zero secret/signature leak
            rcpt = tc.get(f"/api/payments/receipt/{attempt_id}")
            self.assertEqual(rcpt.status_code, 200)
            self.assertNotIn(FAKE_SECRET, rcpt.text)
            self.assertNotIn(sig, rcpt.text)

            # Cross-user isolation
            self.assertEqual(
                tc.get(
                    f"/api/payments/razorpay/status/{attempt_id}",
                    headers={"X-Test-Owner": "owner_B"},
                ).status_code,
                404,
            )
            self.assertEqual(
                tc.get(
                    f"/api/payments/receipt/{attempt_id}",
                    headers={"X-Test-Owner": "owner_B"},
                ).status_code,
                404,
            )

    def test_price_change_during_payment_triggers_reconciliation_required(self) -> None:
        rzp = _make_mock_razorpay(order_id="order_Drift123")
        holder = {
            "doc": _make_ucp_doc(
                sid="sess_drift",
                rev=2,
                digest="dig_orig",
                total_paise=405000,
                merchants={"A": 130000, "B": 275000},
            )
        }
        tc, sb, _, _ = self._build_env(rzp=rzp, ucp_state_holder=holder)
        sb.create("owner_A", {"id": "sess_drift", "rev": 2})

        with patch.dict(
            os.environ,
            {
                "SWARM_RAZORPAY_TEST_ENABLED": "1",
                "SWARM_RAZORPAY_LIVE_ENABLED": "0",
                "RAZORPAY_TEST_KEY_ID": FAKE_KEY_ID,
                "RAZORPAY_TEST_KEY_SECRET": FAKE_SECRET,
            },
            clear=False,
        ):
            r_ord = tc.post(
                "/api/payments/razorpay/create-order",
                json={"session_id": "sess_drift", "rev": 2, "digest": "dig_orig"},
            )
            aid = r_ord.json()["attempt"]["attempt_id"]

            # Merchant changes price while Razorpay Checkout window is open!
            holder["doc"] = _make_ucp_doc(
                sid="sess_drift",
                rev=2,
                digest="dig_changed",
                total_paise=430000,
                merchants={"A": 130000, "B": 300000},
            )

            pay_id = "pay_CapturedDrift"
            r_ver = tc.post(
                "/api/payments/razorpay/verify",
                json={
                    "attempt_id": aid,
                    "outcome": "success",
                    "razorpay_order_id": "order_Drift123",
                    "razorpay_payment_id": pay_id,
                    "razorpay_signature": _sign("order_Drift123", pay_id),
                },
            )
            self.assertEqual(r_ver.status_code, 409)
            self.assertEqual(
                r_ver.json()["attempt"]["state"], "RECONCILIATION_REQUIRED"
            )
            self.assertIsNone(r_ver.json()["attempt"].get("ucp_receipts"))

    def test_invalid_sig_wrong_amount_currency_authorized_refunded_and_webhook_dedup(
        self,
    ) -> None:
        # 1. Invalid signature
        rzp = _make_mock_razorpay(order_id="order_Check1")
        holder = {
            "doc": _make_ucp_doc(
                sid="sess_chk",
                rev=1,
                digest="digest_1",
                total_paise=10000,
                merchants={"A": 10000},
            )
        }
        tc, sb, _, _ = self._build_env(rzp=rzp, ucp_state_holder=holder)
        sb.create("owner_A", {"id": "sess_chk", "rev": 1})
        with patch.dict(
            os.environ,
            {
                "SWARM_RAZORPAY_TEST_ENABLED": "1",
                "SWARM_RAZORPAY_LIVE_ENABLED": "0",
                "SWARM_DEPLOYED": "1",
                "RAZORPAY_TEST_KEY_ID": FAKE_KEY_ID,
                "RAZORPAY_TEST_KEY_SECRET": FAKE_SECRET,
                "RAZORPAY_TEST_WEBHOOK_SECRET": FAKE_WH_SECRET,
            },
            clear=False,
        ):
            # Local lab MUST return 404 when SWARM_DEPLOYED=1!
            self.assertEqual(tc.get("/test/razorpay").status_code, 404)
            self.assertEqual(
                tc.get("/api/payments/razorpay/lab/diagnostics").status_code, 404
            )
            # Without operator auth in deployed mode, create-order MUST return 403!
            self.assertEqual(
                tc.post(
                    "/api/payments/razorpay/create-order",
                    json={"session_id": "sess_chk", "rev": 1, "digest": "digest_1"},
                ).status_code,
                403,
            )

        with patch.dict(
            os.environ,
            {
                "SWARM_RAZORPAY_TEST_ENABLED": "1",
                "SWARM_RAZORPAY_LIVE_ENABLED": "0",
                "SWARM_DEPLOYED": "0",
                "RAZORPAY_TEST_KEY_ID": FAKE_KEY_ID,
                "RAZORPAY_TEST_KEY_SECRET": FAKE_SECRET,
                "RAZORPAY_TEST_WEBHOOK_SECRET": FAKE_WH_SECRET,
            },
            clear=False,
        ):
            aid = tc.post(
                "/api/payments/razorpay/create-order",
                json={"session_id": "sess_chk", "rev": 1, "digest": "digest_1"},
            ).json()["attempt"]["attempt_id"]

            r_bad_sig = tc.post(
                "/api/payments/razorpay/verify",
                json={
                    "attempt_id": aid,
                    "outcome": "success",
                    "razorpay_order_id": "order_Check1",
                    "razorpay_payment_id": "pay_BadSig1",
                    "razorpay_signature": "deadbeef" * 8,
                },
            )
            self.assertEqual(r_bad_sig.status_code, 400)

            r_bad_oid = tc.post(
                "/api/payments/razorpay/verify",
                json={
                    "attempt_id": aid,
                    "outcome": "success",
                    "razorpay_order_id": "order_Spoofed",
                    "razorpay_payment_id": "pay_BadSig1",
                    "razorpay_signature": _sign("order_Spoofed", "pay_BadSig1"),
                },
            )
            self.assertEqual(r_bad_oid.status_code, 400)

            # Webhook valid HMAC + duplicate dedup
            wh_body = json.dumps(
                {
                    "event": "payment.captured",
                    "payload": {
                        "payment": {
                            "entity": {"id": "pay_WH1", "order_id": "order_Check1"}
                        }
                    },
                }
            ).encode("utf-8")
            r_wh_bad = tc.post(
                "/api/payments/razorpay/webhook",
                content=wh_body,
                headers={"X-Razorpay-Signature": "bad", "X-Razorpay-Event-Id": "evt_1"},
            )
            self.assertEqual(r_wh_bad.status_code, 400)

            r_wh1 = tc.post(
                "/api/payments/razorpay/webhook",
                content=wh_body,
                headers={
                    "X-Razorpay-Signature": _sign_wh(wh_body),
                    "X-Razorpay-Event-Id": "evt_1",
                },
            )
            self.assertEqual(r_wh1.status_code, 200)
            self.assertNotIn("duplicate", r_wh1.json())

            r_wh2 = tc.post(
                "/api/payments/razorpay/webhook",
                content=wh_body,
                headers={
                    "X-Razorpay-Signature": _sign_wh(wh_body),
                    "X-Razorpay-Event-Id": "evt_1",
                },
            )
            self.assertEqual(r_wh2.status_code, 200)
            self.assertTrue(r_wh2.json().get("duplicate"))

    def test_authorized_uncaptured_wrong_amount_currency_and_refunded_rejected(
        self,
    ) -> None:
        cases = [
            (
                "payment_authorized_uncaptured",
                {"payment_status": "authorized", "payment_captured": False},
            ),
            ("amount_mismatch", {"payment_amount": 9999}),
            ("currency_mismatch", {"payment_currency": "USD"}),
            ("payment_refunded", {"amount_refunded": 10000}),
        ]
        for idx, (exp_code, kwargs) in enumerate(cases):
            rzp = _make_mock_razorpay(order_id=f"order_Case{idx}", **kwargs)
            holder = {
                "doc": _make_ucp_doc(
                    sid=f"sess_c{idx}",
                    rev=1,
                    digest=f"dig_{idx}",
                    total_paise=10000,
                    merchants={"A": 10000},
                )
            }
            tc, sb, _, _ = self._build_env(rzp=rzp, ucp_state_holder=holder)
            sb.create("owner_A", {"id": f"sess_c{idx}", "rev": 1})
            with patch.dict(
                os.environ,
                {
                    "SWARM_RAZORPAY_TEST_ENABLED": "1",
                    "SWARM_RAZORPAY_LIVE_ENABLED": "0",
                    "RAZORPAY_TEST_KEY_ID": FAKE_KEY_ID,
                    "RAZORPAY_TEST_KEY_SECRET": FAKE_SECRET,
                },
                clear=False,
            ):
                aid = tc.post(
                    "/api/payments/razorpay/create-order",
                    json={
                        "session_id": f"sess_c{idx}",
                        "rev": 1,
                        "digest": f"dig_{idx}",
                    },
                ).json()["attempt"]["attempt_id"]
                pid = f"pay_Case{idx}"
                r = tc.post(
                    "/api/payments/razorpay/verify",
                    json={
                        "attempt_id": aid,
                        "outcome": "success",
                        "razorpay_order_id": f"order_Case{idx}",
                        "razorpay_payment_id": pid,
                        "razorpay_signature": _sign(f"order_Case{idx}", pid),
                    },
                )
                self.assertEqual(r.status_code, 409, exp_code)

    def test_simulate_scenario_reproduces_3900_to_4050_in_main_app(self) -> None:
        from backend.main import app as swarm_app

        tc = TestClient(swarm_app)
        s = tc.post("/api/sessions", json={}).json()
        sid = s["id"]
        # Initial 50-guest plan -> ₹3,900
        p1 = tc.post(
            f"/api/sessions/{sid}/messages",
            json={
                "rev": s["rev"],
                "fields": {
                    "people": 50,
                    "budget": 500000,
                    "deadline": 960,
                    "categories": ["snack", "beverage", "dessert"],
                    "vegetarian": True,
                },
            },
        ).json()
        self.assertEqual(p1["plan"]["total"], 390000)
        app1 = tc.post(
            f"/api/plans/{sid}/approve",
            json={"rev": p1["rev"], "digest": p1["plan"]["digest"]},
        )
        self.assertEqual(app1.status_code, 200)

        # Trigger Cocoa Corner brownie price increase ₹30 -> ₹40
        p2 = tc.post(
            f"/api/sessions/{sid}/simulate-scenario",
            json={"scenario": "price_increase", "rev": app1.json()["rev"]},
        ).json()
        self.assertEqual(p2["plan"]["total"], 405000)
        self.assertEqual(
            p2["plan"]["fees"], 20000
        )  # ₹200 delivery (dropped Cocoa Corner)
        self.assertEqual(set(p2["plan"]["used"]), {"A", "B"})
        self.assertEqual(p2["status"], "awaiting approval")
        self.assertTrue(p2["plan_diff"]["approval_invalidated"])

    def test_sqlite_persistence_across_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_url = f"sqlite:///{(Path(tmp) / 'rzp.db').as_posix()}"
            eng1 = create_engine(db_url)
            s1 = PaymentSqlStore(eng1)
            s1.save_attempt(
                "owner_1",
                {
                    "attempt_id": "rzp_persist1",
                    "session_id": "s1",
                    "idem_key": "k1",
                    "state": "PAYMENT_ORDER_CREATED",
                    "amount_paise": 405000,
                    "razorpay_order_id": "order_P1",
                },
            )
            eng1.dispose()

            eng2 = create_engine(db_url)
            s2 = PaymentSqlStore(eng2)
            loaded = s2.get_attempt("owner_1", "rzp_persist1")
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded["razorpay_order_id"], "order_P1")
            self.assertIsNone(s2.get_attempt("owner_other", "rzp_persist1"))
            eng2.dispose()

    def test_operator_auth_required_in_deployed_mode(self) -> None:
        rzp = _make_mock_razorpay(order_id="order_OpGate123")
        holder = {
            "doc": _make_ucp_doc(
                sid="sess_opgate",
                rev=2,
                digest="dig_op",
                total_paise=405000,
                merchants={"A": 130000, "B": 275000},
            )
        }
        # Build app with explicit operator auth function
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from backend.payment_api import create_payment_router
        from backend.store import SqlStore
        from backend.ucp_store import UcpSqlStore

        with tempfile.TemporaryDirectory() as tmp:
            db_url = f"sqlite:///{(Path(tmp) / 'opgate.db').as_posix()}"
            sb = SqlStore(db_url)
            eng = sb.engine
            ucp_st = UcpSqlStore(eng)
            pay_st = PaymentSqlStore(eng)
            app = FastAPI()

            @app.middleware("http")
            async def _owner(req, call_next):
                req.state.owner = req.headers.get("X-Test-Owner", "owner_A")
                return await call_next(req)

            async def _ref(_r, _s):
                return holder["doc"]

            app.include_router(
                create_payment_router(
                    payment_store=pay_st,
                    ucp_store=ucp_st,
                    sandbox_store=sb,
                    razorpay_service=rzp,
                    ucp_refresh_fn=_ref,
                    operator_auth_fn=lambda tok: tok == "valid_op_tok",
                )
            )
            sb.create("owner_A", {"id": "sess_opgate", "rev": 2})
            tc = TestClient(app)

            with patch.dict(
                os.environ,
                {
                    "SWARM_RAZORPAY_TEST_ENABLED": "1",
                    "SWARM_RAZORPAY_LIVE_ENABLED": "0",
                    "SWARM_DEPLOYED": "1",
                    "RAZORPAY_TEST_KEY_ID": FAKE_KEY_ID,
                    "RAZORPAY_TEST_KEY_SECRET": FAKE_SECRET,
                },
                clear=False,
            ):
                cfg_anon = tc.get("/api/payments/config").json()
                self.assertTrue(cfg_anon["operator_required"])
                self.assertFalse(cfg_anon["operator_authorized"])
                self.assertEqual(
                    tc.post(
                        "/api/payments/razorpay/create-order",
                        json={
                            "session_id": "sess_opgate",
                            "rev": 2,
                            "digest": "dig_op",
                        },
                    ).status_code,
                    403,
                )
                self.assertEqual(
                    tc.post(
                        "/api/payments/razorpay/create-order",
                        json={
                            "session_id": "sess_opgate",
                            "rev": 2,
                            "digest": "dig_op",
                        },
                        headers={"X-SWARM-Workshop-Token": "wrong_tok"},
                    ).status_code,
                    403,
                )
                cfg_op = tc.get(
                    "/api/payments/config",
                    headers={"X-SWARM-Workshop-Token": "valid_op_tok"},
                ).json()
                self.assertTrue(cfg_op["operator_authorized"])
                r_ok = tc.post(
                    "/api/payments/razorpay/create-order",
                    json={"session_id": "sess_opgate", "rev": 2, "digest": "dig_op"},
                    headers={"X-SWARM-Workshop-Token": "valid_op_tok"},
                )
                self.assertEqual(r_ok.status_code, 200)
                self.assertEqual(
                    tc.post(
                        "/api/payments/razorpay/verify",
                        json={
                            "attempt_id": r_ok.json()["attempt"]["attempt_id"],
                            "outcome": "cancelled",
                        },
                    ).status_code,
                    403,
                )
            eng.dispose()

    def test_concurrent_create_order_reserves_idempotency_atomically(self) -> None:
        import asyncio
        import threading

        with tempfile.TemporaryDirectory() as tmp:
            db_url = f"sqlite:///{(Path(tmp) / 'conc.db').as_posix()}"
            eng = create_engine(db_url, connect_args={"check_same_thread": False})
            pay_st = PaymentSqlStore(eng)
            results: list[bool] = []
            barrier = threading.Barrier(2)

            def _worker(i: int) -> None:
                barrier.wait()
                ok, _ = pay_st.reserve_idem_key(
                    "owner_A",
                    "owner_A:sess_c:3:dig_c",
                    {
                        "attempt_id": f"rzp_c{i}",
                        "session_id": "sess_c",
                        "plan_rev": 3,
                        "quote_digest": "dig_c",
                        "idem_key": "owner_A:sess_c:3:dig_c",
                        "state": "PAYMENT_PENDING",
                        "amount_paise": 405000,
                    },
                )
                results.append(ok)

            # Verify atomic reservation allows exactly ONE winner
            t1 = threading.Thread(target=_worker, args=(1,))
            t2 = threading.Thread(target=_worker, args=(2,))
            t1.start()
            t2.start()
            t1.join()
            t2.join()
            self.assertEqual(results.count(True), 1)
            self.assertEqual(results.count(False), 1)
            self.assertTrue(pay_st.has_active_payment_gate("owner_A", "sess_c", 3))
            self.assertFalse(pay_st.has_active_payment_gate("owner_A", "sess_c", 4))
            eng.dispose()
            _ = asyncio

    def test_ucp_complete_anti_bypass_blocks_gated_revision(self) -> None:
        eng = create_engine("sqlite:///:memory:")
        pay_st = PaymentSqlStore(eng)
        pay_st.save_attempt(
            "owner_A",
            {
                "attempt_id": "rzp_gate1",
                "session_id": "sess_g",
                "plan_rev": 5,
                "idem_key": "k_gate1",
                "state": "PAYMENT_ORDER_CREATED",
                "amount_paise": 405000,
                "razorpay_order_id": "order_Gate1",
            },
        )
        self.assertTrue(pay_st.has_active_payment_gate("owner_A", "sess_g", 5))
        self.assertFalse(pay_st.has_active_payment_gate("owner_B", "sess_g", 5))
        self.assertFalse(pay_st.has_active_payment_gate("owner_A", "sess_other", 5))
        pay_st.save_attempt(
            "owner_A",
            {
                "attempt_id": "rzp_gate1",
                "session_id": "sess_g",
                "plan_rev": 5,
                "idem_key": "k_gate1",
                "state": "PAYMENT_CANCELLED",
                "amount_paise": 405000,
                "razorpay_order_id": "order_Gate1",
            },
        )
        self.assertFalse(pay_st.has_active_payment_gate("owner_A", "sess_g", 5))
        eng.dispose()

    def test_webhook_order_paid_entity_out_of_order_and_unconfigured_secret(
        self,
    ) -> None:
        import hashlib
        import hmac

        rzp = _make_mock_razorpay(order_id="order_WHOrder1")
        holder = {
            "doc": _make_ucp_doc(
                sid="sess_wh2",
                rev=2,
                digest="dig_wh2",
                total_paise=405000,
                merchants={"A": 130000, "B": 275000},
            )
        }
        tc, sb, _, _ = self._build_env(rzp=rzp, ucp_state_holder=holder)
        sb.create("owner_A", {"id": "sess_wh2", "rev": 2})

        wh_secret = "wh_test_secret_12345"  # noqa: S105 - synthetic test value

        def _sign_wh(raw: bytes) -> str:
            return hmac.new(wh_secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()

        # Override webhook secret on mock service for deterministic verification
        rzp._webhook_secret = wh_secret

        # Unconfigured webhook secret -> 503
        unconf_rzp = RazorpayService(
            key_id=FAKE_KEY_ID, key_secret=FAKE_SECRET, webhook_secret=""
        )
        tc_unconf, _, _, _ = self._build_env(rzp=unconf_rzp, ucp_state_holder=holder)
        body_paid = json.dumps(
            {
                "event": "order.paid",
                "payload": {"order": {"entity": {"id": "order_WHOrder1"}}},
            }
        ).encode("utf-8")
        r_unconf = tc_unconf.post(
            "/api/payments/razorpay/webhook",
            content=body_paid,
            headers={
                "X-Razorpay-Signature": "deadbeef",
                "X-Razorpay-Event-Id": "e0",
            },
        )
        self.assertEqual(r_unconf.status_code, 503)

        # Valid order.paid carrying ONLY order.entity.id advances attempt to PAYMENT_VERIFIED
        with patch.dict(
            os.environ,
            {
                "SWARM_RAZORPAY_TEST_ENABLED": "1",
                "SWARM_RAZORPAY_LIVE_ENABLED": "0",
                "RAZORPAY_TEST_KEY_ID": FAKE_KEY_ID,
                "RAZORPAY_TEST_KEY_SECRET": FAKE_SECRET,
                "RAZORPAY_TEST_WEBHOOK_SECRET": wh_secret,
            },
            clear=False,
        ):
            r_ord = tc.post(
                "/api/payments/razorpay/create-order",
                json={"session_id": "sess_wh2", "rev": 2, "digest": "dig_wh2"},
            )
            self.assertEqual(r_ord.status_code, 200)
            aid = r_ord.json()["attempt"]["attempt_id"]

            r_paid = tc.post(
                "/api/payments/razorpay/webhook",
                content=body_paid,
                headers={
                    "X-Razorpay-Signature": _sign_wh(body_paid),
                    "X-Razorpay-Event-Id": "evt_ord_paid_1",
                },
            )
            self.assertEqual(r_paid.status_code, 200)
            st1 = tc.get(f"/api/payments/razorpay/status/{aid}").json()["attempt"]
            self.assertEqual(st1["state"], "PAYMENT_VERIFIED")

            # Out-of-order payment.failed must NOT regress PAYMENT_VERIFIED
            body_fail = json.dumps(
                {
                    "event": "payment.failed",
                    "payload": {
                        "payment": {
                            "entity": {
                                "id": "pay_late_fail",
                                "order_id": "order_WHOrder1",
                            }
                        }
                    },
                }
            ).encode("utf-8")
            r_fail = tc.post(
                "/api/payments/razorpay/webhook",
                content=body_fail,
                headers={
                    "X-Razorpay-Signature": _sign_wh(body_fail),
                    "X-Razorpay-Event-Id": "evt_fail_late_1",
                },
            )
            self.assertEqual(r_fail.status_code, 200)
            st2 = tc.get(f"/api/payments/razorpay/status/{aid}").json()["attempt"]
            self.assertEqual(st2["state"], "PAYMENT_VERIFIED")

            # Cross-session status & receipt return 404
            self.assertEqual(
                tc.get(
                    f"/api/payments/razorpay/status/{aid}",
                    headers={"X-Test-Owner": "owner_B"},
                ).status_code,
                404,
            )
            self.assertEqual(
                tc.get(
                    f"/api/payments/receipt/{aid}",
                    headers={"X-Test-Owner": "owner_B"},
                ).status_code,
                404,
            )


if __name__ == "__main__":
    unittest.main()

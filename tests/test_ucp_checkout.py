"""Comprehensive offline & multi-origin HTTP/HTTPS test suite for SWARM UCP 2026-08-25 Checkout.

Exercises real FastAPI merchant servers over localhost sockets (no mock-only HTTP) plus
unit tests for SSRF blocking, local TLS verification, capability negotiation, dependency
pruning, RFC 9421 signing, full checkout lifecycle, Before 3 PM replanning (PUT + cancel),
idempotency & 409 conflicts, partial completion, restart recovery, live-MCP isolation,
and server-side inspector redaction.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import ssl
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path

import httpx
import uvicorn
from fastapi.testclient import TestClient

from backend.main import app
from backend.ucp_protocol import (
    CAP_CHECKOUT,
    CAP_FULFILLMENT,
    UCP_RELEASE_VERSION,
    build_platform_profile,
    fetch_ucp_profile,
    negotiate_business_profile,
    validate_business_profile_2026_08_25,
    validate_checkout_response_2026_08_25,
    validate_platform_profile_2026_08_25,
)
from backend.ucp_signing import (
    SigningIdentity,
    UcpSecurityError,
    ensure_local_tls_certs,
    sign_http_request,
    validate_ucp_url,
    verify_http_request_signature,
)
from backend.ucp_store import UcpSqlStore
from merchants.ucp_server import create_ucp_merchant_app


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _ThreadedUvicorn:
    def __init__(self, asgi_app, port: int, *, ssl_certfile=None, ssl_keyfile=None):
        self.port = port
        self.scheme = "https" if ssl_certfile else "http"
        self.url = f"{self.scheme}://127.0.0.1:{port}"
        kwargs = {}
        if ssl_certfile and ssl_keyfile:
            kwargs["ssl_certfile"] = str(ssl_certfile)
            kwargs["ssl_keyfile"] = str(ssl_keyfile)
        self.config = uvicorn.Config(
            asgi_app, host="127.0.0.1", port=port, log_level="error", **kwargs
        )
        self.server = uvicorn.Server(self.config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def start(self, *, verify=True) -> str:
        self.thread.start()
        deadline = time.time() + 10.0
        while time.time() < deadline:
            try:
                r = httpx.get(f"{self.url}/health", verify=verify, timeout=1.0)
                if r.status_code in (200, 503):
                    return self.url
            except httpx.HTTPError:
                time.sleep(0.05)
        raise RuntimeError(f"Server on {self.url} did not start in time")

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=3.0)


class UcpProtocolUnitTests(unittest.TestCase):
    def test_ssrf_and_url_security_guard(self):
        # Blocks cloud metadata, private non-loopback CIDRs, non-HTTP schemes, embedded creds, untrusted origin
        for bad in (
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.5/.well-known/ucp",
            "http://192.168.1.10/.well-known/ucp",
            "file:///etc/passwd",
            "https://user:pass@example.com/.well-known/ucp",
            "http://example.com/.well-known/ucp",
        ):
            with self.assertRaises(UcpSecurityError, msg=f"Should block {bad}"):
                validate_ucp_url(bad, allowed_origins=None, allow_loopback_http=True)

        with self.assertRaises(UcpSecurityError):
            validate_ucp_url(
                "http://127.0.0.1:9999/.well-known/ucp",
                allowed_origins={"http://127.0.0.1:8801"},
            )
        ok = validate_ucp_url(
            "http://127.0.0.1:8801/.well-known/ucp",
            allowed_origins={"http://127.0.0.1:8801"},
        )
        self.assertEqual(ok, "http://127.0.0.1:8801/.well-known/ucp")

    def test_rfc9421_es256_signing_and_tamper_rejection(self):
        ident = SigningIdentity()
        self.assertNotIn("d", ident.public_jwk)
        url = "http://127.0.0.1:8801/ucp/v1/checkout-sessions"
        body = json.dumps(
            {"line_items": [{"item": {"id": "A-S"}, "quantity": 1}]}
        ).encode()
        headers = {
            "Content-Type": "application/json",
            "Idempotency-Key": str(uuid.uuid4()),
            "UCP-Agent": 'profile="http://127.0.0.1:8765/.well-known/ucp"',
        }
        headers.update(
            sign_http_request(ident, method="POST", url=url, headers=headers, body=body)
        )
        ok, _ = verify_http_request_signature(
            method="POST", url=url, headers=headers, body=body, jwks=[ident.public_jwk]
        )
        self.assertTrue(ok)
        # Tampered body fails Content-Digest verification
        ok_bad, _ = verify_http_request_signature(
            method="POST",
            url=url,
            headers=headers,
            body=body + b" ",
            jwks=[ident.public_jwk],
        )
        self.assertFalse(ok_bad)

    def test_negotiation_matrix_and_dependency_pruning(self):
        ident = SigningIdentity()
        plat = build_platform_profile("http://127.0.0.1:8765", ident)
        self.assertEqual(validate_platform_profile_2026_08_25(plat), [])

        def _biz_doc(version=UCP_RELEASE_VERSION, caps=None, handlers=None):
            return {
                "ucp": {
                    "version": version,
                    "services": {
                        "dev.ucp.shopping": [
                            {
                                "version": version,
                                "spec": "https://ucp.dev/2026-08-25/specification/overview/",
                                "transport": "rest",
                                "endpoint": "http://127.0.0.1:8801/ucp/v1",
                                "schema": "https://ucp.dev/2026-08-25/services/shopping/rest.openapi.json",
                            }
                        ]
                    },
                    "capabilities": caps
                    if caps is not None
                    else {
                        CAP_CHECKOUT: [
                            {
                                "version": version,
                                "schema": "https://ucp.dev/2026-08-25/schemas/shopping/checkout.json",
                            }
                        ],
                        CAP_FULFILLMENT: [
                            {
                                "version": version,
                                "schema": "https://ucp.dev/2026-08-25/schemas/shopping/fulfillment.json",
                                "extends": CAP_CHECKOUT,
                            }
                        ],
                    },
                    "payment_handlers": handlers
                    if handlers is not None
                    else {
                        "dev.mock.payment_handler": [
                            {"id": "mock_payment_handler", "version": version}
                        ]
                    },
                },
                "keys": [ident.public_jwk],
            }

        allowed = {"http://127.0.0.1:8801"}

        # 1. Fully compatible
        full_doc = _biz_doc()
        self.assertEqual(validate_business_profile_2026_08_25(full_doc), [])
        r_ok = negotiate_business_profile(
            merchant_key="A",
            merchant_name="Garden Kitchen",
            origin="http://127.0.0.1:8801",
            business_profile=full_doc,
            platform_profile=plat,
            allowed_origins=allowed,
        )
        self.assertTrue(r_ok.compatible)
        self.assertIn(CAP_FULFILLMENT, r_ok.agreed_extensions)

        # 2. Unsupported optional extension (fulfillment omitted) -> still compatible
        r_no_ful = negotiate_business_profile(
            merchant_key="A",
            merchant_name="Garden Kitchen",
            origin="http://127.0.0.1:8801",
            business_profile=_biz_doc(
                caps={
                    CAP_CHECKOUT: [
                        {
                            "version": UCP_RELEASE_VERSION,
                            "schema": "https://ucp.dev/2026-08-25/schemas/shopping/checkout.json",
                        }
                    ]
                }
            ),
            platform_profile=plat,
            allowed_origins=allowed,
        )
        self.assertTrue(r_no_ful.compatible)
        self.assertEqual(r_no_ful.agreed_extensions, [])
        self.assertTrue(any(e.item == CAP_FULFILLMENT for e in r_no_ful.exclusions))

        # 3. Missing required capability (checkout absent, orphan fulfillment pruned!)
        r_no_chk = negotiate_business_profile(
            merchant_key="A",
            merchant_name="Garden Kitchen",
            origin="http://127.0.0.1:8801",
            business_profile=_biz_doc(
                caps={
                    CAP_FULFILLMENT: [
                        {
                            "version": UCP_RELEASE_VERSION,
                            "schema": "https://ucp.dev/2026-08-25/schemas/shopping/fulfillment.json",
                            "extends": CAP_CHECKOUT,
                        }
                    ]
                }
            ),
            platform_profile=plat,
            allowed_origins=allowed,
        )
        self.assertFalse(r_no_chk.compatible)
        self.assertEqual(r_no_chk.status, "incompatible_capability")
        self.assertTrue(any("pruned" in e.reason.lower() for e in r_no_chk.exclusions))

        # 4. Version mismatch
        r_ver = negotiate_business_profile(
            merchant_key="A",
            merchant_name="Garden Kitchen",
            origin="http://127.0.0.1:8801",
            business_profile=_biz_doc(version="2099-01-01"),
            platform_profile=plat,
            allowed_origins=allowed,
        )
        self.assertFalse(r_ver.compatible)
        self.assertEqual(r_ver.status, "version_mismatch")

        # 5. Incompatible payment handler
        r_pay = negotiate_business_profile(
            merchant_key="A",
            merchant_name="Garden Kitchen",
            origin="http://127.0.0.1:8801",
            business_profile=_biz_doc(
                handlers={
                    "com.unknown.pay": [
                        {"id": "unknown_pay", "version": UCP_RELEASE_VERSION}
                    ]
                }
            ),
            platform_profile=plat,
            allowed_origins=allowed,
        )
        self.assertFalse(r_pay.compatible)
        self.assertEqual(r_pay.status, "incompatible_payment")

    def test_local_tls_discovery_with_ca_bundle(self):
        with tempfile.TemporaryDirectory() as td:
            ca_path, cert_path, key_path = ensure_local_tls_certs(Path(td))
            port = _free_port()
            m_app = create_ucp_merchant_app(
                "A",
                public_base_url=f"https://127.0.0.1:{port}",
                ca_bundle=str(ca_path),
            )
            srv = _ThreadedUvicorn(
                m_app, port, ssl_certfile=cert_path, ssl_keyfile=key_path
            )
            ssl_ctx = ssl.create_default_context(cafile=str(ca_path))
            srv.start(verify=ssl_ctx)
            try:
                doc, cached, *_ = asyncio.run(
                    fetch_ucp_profile(
                        srv.url,
                        allowed_origins={srv.url},
                        ca_bundle=str(ca_path),
                        allow_loopback_http=False,
                    )
                )
                self.assertFalse(cached)
                self.assertEqual(doc["ucp"]["version"], UCP_RELEASE_VERSION)
                self.assertEqual(validate_business_profile_2026_08_25(doc), [])
                # Reject when TLS verification uses default system CA (not our local test CA)
                with self.assertRaises(httpx.HTTPError):
                    asyncio.run(
                        fetch_ucp_profile(
                            srv.url,
                            allowed_origins={srv.url},
                            ca_bundle=True,
                            allow_loopback_http=False,
                        )
                    )
            finally:
                srv.stop()


class UcpEndToEndMultiMerchantTests(unittest.TestCase):
    """Spins up 3 real UCP 2026-08-25 merchant servers + SWARM platform server over real HTTP."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ports = {"A": _free_port(), "B": _free_port(), "C": _free_port()}
        self.servers: dict[str, _ThreadedUvicorn] = {}
        self.apps = {}
        for k, port in self.ports.items():
            db = Path(self.tmp.name) / f"merchant_{k}.db"
            m_app = create_ucp_merchant_app(
                k,
                public_base_url=f"http://127.0.0.1:{port}",
                db_path=db,
                simulation_secret="test-sim-secret",  # noqa: S106 - isolated local test control secret
            )
            self.apps[k] = m_app
            srv = _ThreadedUvicorn(m_app, port)
            srv.start()
            self.servers[k] = srv

        # Spin up a tiny loopback host for SWARM's own /.well-known/ucp so merchants can fetch it!
        self.swarm_port = _free_port()
        self.env_backup = {
            k: os.environ.get(k)
            for k in (
                "SWARM_UCP_ENABLED",
                "SWARM_UCP_INSPECTOR",
                "SWARM_UCP_MERCHANTS",
                "SWARM_UCP_PLATFORM_ORIGIN",
                "SWARM_LIVE_COMPARE",
            )
        }
        os.environ["SWARM_UCP_ENABLED"] = "1"
        os.environ["SWARM_UCP_INSPECTOR"] = "1"
        os.environ["SWARM_LIVE_COMPARE"] = "1"
        os.environ["SWARM_UCP_MERCHANTS"] = json.dumps(
            {k: s.url for k, s in self.servers.items()}
        )
        os.environ["SWARM_UCP_PLATFORM_ORIGIN"] = f"http://127.0.0.1:{self.swarm_port}"
        self.swarm_srv = _ThreadedUvicorn(app, self.swarm_port)
        # Wait on /api/health
        self.swarm_srv.thread.start()
        deadline = time.time() + 10.0
        while time.time() < deadline:
            try:
                if (
                    httpx.get(
                        f"http://127.0.0.1:{self.swarm_port}/api/health", timeout=1.0
                    ).status_code
                    == 200
                ):
                    break
            except httpx.HTTPError:
                time.sleep(0.05)

        self.c = TestClient(app)

    def tearDown(self) -> None:
        self.swarm_srv.stop()
        for srv in self.servers.values():
            srv.stop()
        for m_app in self.apps.values():
            m_app.state.ucp_state.conn.close()
        for k, v in self.env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def _control(self, merchant: str, payload: dict) -> None:
        r = httpx.post(
            f"{self.servers[merchant].url}/testing/control",
            json=payload,
            headers={"Simulation-Secret": "test-sim-secret"},
            timeout=5.0,
        )
        self.assertEqual(r.status_code, 200, r.text)

    def _create_sample_plan(self, client: TestClient) -> dict:
        s = client.post("/api/sessions", json={}).json()
        return client.post(
            f"/api/sessions/{s['id']}/messages",
            json={
                "rev": s["rev"],
                "message": "Organize vegetarian snacks, beverages and desserts for 50 people under ₹5,000 before 4 PM.",
            },
        ).json()

    def test_feature_flags_off_and_legacy_route_preserved(self):
        os.environ["SWARM_UCP_ENABLED"] = "0"
        os.environ["SWARM_UCP_INSPECTOR"] = "0"
        cfg = self.c.get("/api/ucp/config").json()
        self.assertFalse(cfg["enabled"])
        self.assertFalse(cfg["inspector_enabled"])
        self.assertEqual(self.c.get("/.well-known/ucp").status_code, 404)

        # Legacy 2026-01-23 read-only export route MUST remain 100% intact!
        doc = self._create_sample_plan(self.c)
        legacy = self.c.get(f"/api/plans/{doc['id']}/ucp/A")
        self.assertEqual(legacy.status_code, 200)
        self.assertEqual(legacy.json()["ucp"]["version"], "2026-01-23")

    def test_full_demo_replan_before_3pm_approve_complete_and_inspector_privacy(self):
        # 1. SWARM platform profile served at /.well-known/ucp before StaticFiles
        prof = httpx.get(
            f"http://127.0.0.1:{self.swarm_port}/.well-known/ucp", timeout=5.0
        )
        self.assertEqual(prof.status_code, 200)
        self.assertEqual(validate_platform_profile_2026_08_25(prof.json()), [])

        # 2. Sample 50-guest brief -> ₹3,900 across 3 stores (A, B, C)
        doc = self._create_sample_plan(self.c)
        sid = doc["id"]
        self.assertEqual(doc["plan"]["total"], 390000)

        # Live compare cmp_* IDs strictly blocked from UCP endpoints even when both flags enabled
        self.assertEqual(
            self.c.post("/api/ucp/sessions/cmp_abc123/discover", json={}).status_code,
            400,
        )

        # 3. Discover & negotiate all 3 real merchant servers over HTTP
        disc = self.c.post(
            f"/api/ucp/sessions/{sid}/discover", json={"force_refresh": True}
        ).json()
        for k in ("A", "B", "C"):
            self.assertTrue(disc["ucp"]["discovery"][k]["compatible"])

        # 4. Prepare 3 independent UCP checkouts -> authoritative total ₹3,900
        prep1 = self.c.post(
            f"/api/ucp/sessions/{sid}/prepare", json={"rev": doc["rev"]}
        ).json()
        self.assertEqual(prep1["authoritative_total"], 390000)
        self.assertEqual(set(prep1["checkouts"].keys()), {"A", "B", "C"})
        c_old_id = prep1["checkouts"]["C"]["checkout_id"]
        b_old_id = prep1["checkouts"]["B"]["checkout_id"]

        # Complete without approval -> MUST reject (409)
        no_appr = self.c.post(
            f"/api/ucp/sessions/{sid}/complete",
            json={"rev": doc["rev"], "digest": prep1["current_digest"]},
        )
        self.assertEqual(no_appr.status_code, 409)

        # Approve Rev 2 before replanning
        appr1 = self.c.post(
            f"/api/ucp/sessions/{sid}/approve",
            json={"rev": doc["rev"], "digest": prep1["current_digest"]},
        ).json()
        self.assertTrue(appr1["approval"]["valid"])

        # 5. Change deadline to Before 3 PM -> ₹4,050 across A & B, C dropped!
        doc2 = self.c.post(
            f"/api/sessions/{sid}/messages",
            json={"rev": doc["rev"], "message": "before 3 PM"},
        ).json()
        self.assertEqual(doc2["plan"]["total"], 405000)
        self.assertEqual(doc2["plan"]["used"], ["A", "B"])

        # Prior Rev 2 approval MUST be automatically invalidated!
        st_mid = self.c.get(f"/api/ucp/sessions/{sid}").json()
        self.assertFalse(st_mid["approval"]["valid"])

        # Prepare Rev 3 -> updates retained A & B via PUT, cancels removed C via POST /cancel!
        prep2 = self.c.post(
            f"/api/ucp/sessions/{sid}/prepare", json={"rev": doc2["rev"]}
        ).json()
        self.assertEqual(prep2["authoritative_total"], 405000)
        self.assertEqual(prep2["checkouts"]["B"]["checkout_id"], b_old_id)
        self.assertEqual(prep2["checkouts"]["B"]["last_operation"], "update_checkout")
        self.assertEqual(prep2["checkouts"]["C"]["checkout_id"], c_old_id)
        self.assertEqual(prep2["checkouts"]["C"]["status"], "canceled")
        self.assertTrue(prep2["checkouts"]["C"]["superseded"])

        # Retrieve live state via GET /checkout-sessions/{id}
        ref = self.c.post(f"/api/ucp/sessions/{sid}/refresh", json={}).json()
        self.assertEqual(ref["authoritative_total"], 405000)

        # 6. Explicitly approve Rev 3 and complete -> 2 simulated receipts, C remains canceled!
        appr2 = self.c.post(
            f"/api/ucp/sessions/{sid}/approve",
            json={"rev": doc2["rev"], "digest": prep2["current_digest"]},
        ).json()
        self.assertTrue(appr2["approval"]["valid"])

        done = self.c.post(
            f"/api/ucp/sessions/{sid}/complete",
            json={"rev": doc2["rev"], "digest": appr2["approval"]["digest"]},
        ).json()
        self.assertEqual(done["partial_outcome"]["state"], "complete")
        self.assertEqual(done["checkouts"]["A"]["status"], "completed")
        self.assertEqual(done["checkouts"]["B"]["status"], "completed")
        self.assertEqual(done["checkouts"]["C"]["status"], "canceled")
        self.assertTrue(done["checkouts"]["A"]["order"]["id"].startswith("ORD-A-"))
        self.assertTrue(done["checkouts"]["B"]["order"]["id"].startswith("ORD-B-"))

        # Verify stock decremented EXACTLY ONCE across repeated complete retry (within this session's isolated scope!)
        from backend.ucp_api import _session_scope

        scope_hdr = {
            "X-SWARM-Session-Scope": _session_scope(self.c.cookies["swarm"], sid)
        }
        stock_after_1 = httpx.get(
            f"{self.servers['A'].url}/catalog", headers=scope_hdr, timeout=5.0
        ).json()["items"]["snack"]["stock"]
        self.assertEqual(stock_after_1, 30)  # 80 - 50
        self.c.post(
            f"/api/ucp/sessions/{sid}/complete",
            json={"rev": doc2["rev"], "digest": appr2["approval"]["digest"]},
        )
        stock_after_2 = httpx.get(
            f"{self.servers['A'].url}/catalog", headers=scope_hdr, timeout=5.0
        ).json()["items"]["snack"]["stock"]
        self.assertEqual(stock_after_2, 30)
        # Default scope stock remains completely untouched (80) for other demo visitors!
        default_stock = httpx.get(
            f"{self.servers['A'].url}/catalog", timeout=5.0
        ).json()["items"]["snack"]["stock"]
        self.assertEqual(default_stock, 80)

        # Cannot cancel an already completed order via checkout cancellation (409)
        self.assertEqual(
            self.c.post(f"/api/ucp/sessions/{sid}/cancel/A", json={}).status_code, 409
        )

        # 7. Session ownership isolation: second client cannot inspect or act on session
        other = TestClient(app)
        self.assertEqual(other.get(f"/api/ucp/sessions/{sid}").status_code, 404)
        self.assertEqual(other.get(f"/api/ucp/sessions/{sid}/traces").status_code, 404)

        # 8. Inspector traces & strict server-side privacy redaction
        tr_res = self.c.get(f"/api/ucp/sessions/{sid}/traces").json()
        ops = {t["operation"] for t in tr_res["traces"]}
        self.assertTrue(
            {
                "discover",
                "create_checkout",
                "update_checkout",
                "cancel_checkout",
                "get_checkout",
                "complete_checkout",
            }.issubset(ops)
        )
        raw_dump = json.dumps(tr_res)
        self.assertNotIn("success_token", raw_dump)
        self.assertNotIn("sandbox-buyer@swarm.local.test", raw_dump)
        self.assertNotIn("100 Sandbox Plaza", raw_dump)
        self.assertIn("[REDACTED]", raw_dump)

        # Export endpoint works & stays redacted
        exp = self.c.get(f"/api/ucp/sessions/{sid}/traces/export")
        self.assertEqual(exp.status_code, 200)
        self.assertNotIn("success_token", exp.text)

    def test_partial_completion_recovery_and_restart_persistence(self):
        doc = self._create_sample_plan(self.c)
        sid = doc["id"]
        # Replan to 2 merchants (A & B) so partial test is crisp
        doc = self.c.post(
            f"/api/sessions/{sid}/messages",
            json={"rev": doc["rev"], "message": "before 3 PM"},
        ).json()
        self.c.post(f"/api/ucp/sessions/{sid}/discover", json={"force_refresh": True})
        prep = self.c.post(
            f"/api/ucp/sessions/{sid}/prepare", json={"rev": doc["rev"]}
        ).json()
        appr = self.c.post(
            f"/api/ucp/sessions/{sid}/approve",
            json={"rev": doc["rev"], "digest": prep["current_digest"]},
        ).json()

        # Inject completion failure on Merchant B ONLY
        self._control("B", {"fail_complete": True})
        partial = self.c.post(
            f"/api/ucp/sessions/{sid}/complete",
            json={"rev": doc["rev"], "digest": appr["approval"]["digest"]},
        ).json()
        self.assertEqual(partial["partial_outcome"]["state"], "partial")
        self.assertEqual(partial["checkouts"]["A"]["status"], "completed")
        self.assertEqual(len(partial["partial_outcome"]["succeeded"]), 1)
        self.assertEqual(len(partial["partial_outcome"]["failed"]), 1)

        # Recover Merchant B, retrieve state, retry ONLY B -> completes cleanly without duplicating A!
        self._control("B", {"fail_complete": False})
        self.c.post(f"/api/ucp/sessions/{sid}/refresh", json={})
        recovered = self.c.post(
            f"/api/ucp/sessions/{sid}/complete",
            json={
                "rev": doc["rev"],
                "digest": appr["approval"]["digest"],
                "merchants": ["B"],
            },
        ).json()
        self.assertEqual(recovered["checkouts"]["A"]["status"], "completed")
        self.assertEqual(recovered["checkouts"]["B"]["status"], "completed")
        self.assertEqual(
            recovered["checkouts"]["A"]["order"]["id"],
            partial["checkouts"]["A"]["order"]["id"],
        )

        # Restart recovery: fresh UcpSqlStore reads persisted receipts & traces intact
        from backend.main import db as swarm_engine

        reloaded_store = UcpSqlStore(swarm_engine)
        owner = self.c.cookies["swarm"]
        persisted = reloaded_store.load_state(owner, sid)
        self.assertEqual(persisted["checkouts"]["B"]["status"], "completed")
        self.assertTrue(len(reloaded_store.list_traces(owner, sid)) > 0)

    def test_negative_protocol_edge_cases(self):
        # 1. Incompatible merchant (C version mismatch) -> excluded & replanned cleanly on A + B!
        self._control("C", {"ucp_version": "2099-01-01"})
        doc = self._create_sample_plan(self.c)
        sid = doc["id"]
        disc = self.c.post(
            f"/api/ucp/sessions/{sid}/discover", json={"force_refresh": True}
        ).json()
        self.assertFalse(disc["ucp"]["discovery"]["C"]["compatible"])
        self.assertEqual(disc["ucp"]["discovery"]["C"]["status"], "version_mismatch")
        self.assertNotIn("C", disc["sandbox_session"]["plan"]["used"])
        self.assertIn("excluded", disc["replan_note"].lower())

        # 2. Direct merchant negative checks: malformed body, invalid qty, missing payment handler,
        #    409 idempotency conflict, escalation + continuation page, 422 version_unsupported
        base = self.servers["A"].url
        idem = str(uuid.uuid4())
        hdrs = {
            "Content-Type": "application/json",
            "Request-Id": str(uuid.uuid4()),
            "Idempotency-Key": idem,
            "UCP-Agent": f'profile="http://127.0.0.1:{self.swarm_port}/.well-known/ucp"',
        }
        # Invalid quantity -> 400
        r_qty = httpx.post(
            f"{base}/ucp/v1/checkout-sessions",
            json={"line_items": [{"item": {"id": "A-S"}, "quantity": 0}]},
            headers=hdrs,
            timeout=5.0,
        )
        self.assertEqual(r_qty.status_code, 400)

        # Create incomplete checkout (missing buyer & fulfillment) -> 201 incomplete -> complete escalates!
        r_inc = httpx.post(
            f"{base}/ucp/v1/checkout-sessions",
            json={"line_items": [{"item": {"id": "A-S"}, "quantity": 1}]},
            headers=hdrs,
            timeout=5.0,
        )
        self.assertEqual(r_inc.status_code, 201)
        inc_body = r_inc.json()
        self.assertEqual(
            validate_checkout_response_2026_08_25(inc_body, with_fulfillment=True), []
        )
        self.assertEqual(inc_body["status"], "incomplete")

        # Same Idempotency-Key + different payload -> 409 Conflict
        r_conf = httpx.post(
            f"{base}/ucp/v1/checkout-sessions",
            json={"line_items": [{"item": {"id": "A-S"}, "quantity": 2}]},
            headers=hdrs,
            timeout=5.0,
        )
        self.assertEqual(r_conf.status_code, 409)

        # Calling /complete on incomplete checkout -> requires_escalation + reachable HTML continue_url!
        r_esc = httpx.post(
            f"{base}/ucp/v1/checkout-sessions/{inc_body['id']}/complete",
            json={"payment": {"instruments": []}},
            headers={**hdrs, "Idempotency-Key": str(uuid.uuid4())},
            timeout=5.0,
        )
        self.assertEqual(r_esc.status_code, 200)
        esc_json = r_esc.json()
        self.assertEqual(esc_json["status"], "requires_escalation")
        self.assertTrue(esc_json.get("continue_url"))
        cont_page = httpx.get(esc_json["continue_url"], timeout=5.0)
        self.assertEqual(cont_page.status_code, 200)
        self.assertIn("Continuation Handoff", cont_page.text)

        # Invalid signature on merchant with require_signatures=True -> 401
        self._control("A", {"require_signatures": True})
        r_nosig = httpx.get(
            f"{base}/ucp/v1/checkout-sessions/{inc_body['id']}",
            headers={"Request-Id": str(uuid.uuid4())},
            timeout=5.0,
        )
        self.assertEqual(r_nosig.status_code, 401)

    def test_deployed_security_origin_validation_signing_and_proxy_isolation(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        from backend.live_api import create_live_router
        from backend.live_store import LiveSqlStore
        from backend.mcp_providers import LiveProviderService
        from backend.store import SqlStore
        from backend.ucp_api import validate_deployed_ucp_config
        from backend.ucp_signing import redact_trace_payload, sign_http_request

        # 1. Stable SigningIdentity.from_pem & from_env(required=True)
        key = ec.generate_private_key(ec.SECP256R1())
        pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode("utf-8")
        id1 = SigningIdentity.from_pem(pem)
        id2 = SigningIdentity.from_pem(pem.replace("\n", "\\n"))
        self.assertEqual(id1.kid, id2.kid)
        old_key_env = os.environ.pop("SWARM_UCP_SIGNING_KEY_PEM", None)
        try:
            with self.assertRaises(RuntimeError):
                SigningIdentity.from_env("SWARM_UCP_SIGNING_KEY_PEM", required=True)
        finally:
            if old_key_env is not None:
                os.environ["SWARM_UCP_SIGNING_KEY_PEM"] = old_key_env

        # 2. X-Serverless-Authorization redacted & NOT included in RFC 9421 signed components
        signed_hdrs = sign_http_request(
            id1,
            method="POST",
            url="https://swarm-ucp-garden.example.run.app/ucp/v1/checkout-sessions",
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "k1",
                "UCP-Agent": 'profile="https://swarm.example.run.app/.well-known/ucp"',
                "X-SWARM-Session-Scope": "a" * 32,
                "X-Serverless-Authorization": "Bearer secret-oidc-token",
            },
            body=b'{"line_items":[]}',
        )
        self.assertIn("x-swarm-session-scope", signed_hdrs["Signature-Input"])
        self.assertNotIn("x-serverless-authorization", signed_hdrs["Signature-Input"])
        red = redact_trace_payload(
            {
                "X-Serverless-Authorization": "Bearer secret-oidc-token",
                "X-SWARM-Session-Scope": "a" * 32,
            }
        )
        self.assertEqual(red["X-Serverless-Authorization"], "[REDACTED]")
        self.assertEqual(red["X-SWARM-Session-Scope"], "[REDACTED]")

        # 3. Deployed platform config rejects loopback, non-HTTPS, duplicates, conflicts
        saved = {
            k: os.environ.get(k)
            for k in (
                "SWARM_DEPLOYED",
                "SWARM_UCP_ENABLED",
                "SWARM_UCP_PLATFORM_ORIGIN",
                "SWARM_UCP_MERCHANTS",
                "SWARM_UCP_MERCHANT_A_URL",
                "SWARM_UCP_MERCHANT_B_URL",
                "SWARM_UCP_MERCHANT_C_URL",
                "SWARM_UCP_SIGNING_KEY_PEM",
                "APP_ORIGIN",
                "SWARM_LIVE_COMPARE",
                "SWARM_INSTAMART_ENABLED",
                "SWARM_ZEPTO_ENABLED",
            )
        }
        try:
            os.environ["SWARM_DEPLOYED"] = "1"
            os.environ["SWARM_UCP_ENABLED"] = "1"
            os.environ["SWARM_UCP_SIGNING_KEY_PEM"] = pem
            os.environ["SWARM_UCP_PLATFORM_ORIGIN"] = "https://swarm.example.run.app"
            os.environ["APP_ORIGIN"] = "https://swarm.example.run.app"
            os.environ.pop("SWARM_UCP_MERCHANTS", None)
            os.environ["SWARM_UCP_MERCHANT_A_URL"] = "https://garden.example.run.app"
            os.environ["SWARM_UCP_MERCHANT_B_URL"] = "https://citrus.example.run.app"
            os.environ["SWARM_UCP_MERCHANT_C_URL"] = "https://cocoa.example.run.app"
            plat, ms = validate_deployed_ucp_config()
            self.assertEqual(plat, "https://swarm.example.run.app")
            self.assertEqual(set(ms.keys()), {"A", "B", "C"})

            # Duplicate rejected
            os.environ["SWARM_UCP_MERCHANT_B_URL"] = "https://garden.example.run.app"
            with self.assertRaises(ValueError):
                validate_deployed_ucp_config()
            os.environ["SWARM_UCP_MERCHANT_B_URL"] = "https://citrus.example.run.app"

            # Loopback HTTP rejected
            os.environ["SWARM_UCP_MERCHANT_A_URL"] = "http://127.0.0.1:8801"
            with self.assertRaises(ValueError):
                validate_deployed_ucp_config()
            os.environ["SWARM_UCP_MERCHANT_A_URL"] = "https://garden.example.run.app"

            # Conflicting SWARM_UCP_MERCHANTS vs single env rejected
            os.environ["SWARM_UCP_MERCHANTS"] = json.dumps(
                {
                    "A": "https://other.example.run.app",
                    "B": "https://citrus.example.run.app",
                    "C": "https://cocoa.example.run.app",
                }
            )
            with self.assertRaises(ValueError):
                validate_deployed_ucp_config()

            # Live provider fail-closed in deployed mode with flags OFF
            os.environ["SWARM_LIVE_COMPARE"] = "0"
            os.environ["SWARM_INSTAMART_ENABLED"] = "0"
            os.environ["SWARM_ZEPTO_ENABLED"] = "0"
            # Use a file-backed temp SQLite DB so :memory: connections share tables across threads
            from fastapi import FastAPI
            from sqlalchemy.pool import StaticPool

            ts = SqlStore("sqlite:///:memory:")
            ts.engine.dispose()
            from sqlalchemy import create_engine

            eng = create_engine(
                "sqlite:///:memory:",
                connect_args={"check_same_thread": False},
                poolclass=StaticPool,
            )
            ts.engine = eng
            tl = LiveSqlStore(eng)
            la = FastAPI()
            la.middleware("http")(
                lambda req, call_next: (
                    setattr(req.state, "owner", "u1") or call_next(req)
                )
            )
            la.include_router(
                create_live_router(
                    live_store=tl,
                    sandbox_store=ts,
                    provider_service=LiveProviderService(),
                )
            )
            lc = TestClient(la)
            self.assertFalse(lc.get("/api/compare/config").json()["enabled"])
            self.assertEqual(lc.post("/api/compare/sessions").status_code, 404)
            self.assertEqual(
                lc.post("/api/compare/oauth/instamart/start").status_code, 404
            )
            self.assertEqual(lc.post("/api/compare/oauth/zepto/start").status_code, 404)
            disc_res = lc.delete("/api/compare/connections/instamart")
            self.assertEqual(disc_res.status_code, 200)
            self.assertFalse(disc_res.json()["revoked_remote"])
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        # 4. Deployed merchant disables /testing/control & enforces UCP-Agent + signature
        m_dep = create_ucp_merchant_app(
            "A",
            public_base_url="https://garden.example.run.app",
            deployed=True,
            store_kind="sqlite",
            identity=id1,
            trusted_platform_origins={"https://swarm.example.run.app"},
        )
        mc = TestClient(m_dep)
        self.assertEqual(mc.get("/health").status_code, 200)
        self.assertEqual(mc.get("/api/health").status_code, 200)
        self.assertEqual(
            mc.post("/testing/control", json={"reset": True}).status_code, 404
        )
        self.assertEqual(
            mc.post(
                "/ucp/v1/checkout-sessions",
                json={"line_items": [{"item": {"id": "A-S"}, "quantity": 1}]},
            ).status_code,
            401,
        )
        m_dep.state.ucp_state.conn.close()

    def test_session_scoped_stock_and_same_origin_proxy_isolation(self):
        # Visitor 1 completes 50 snacks (stock 80 -> 30 in scope 1 ONLY)
        v1 = TestClient(app)
        doc1 = self._create_sample_plan(v1)
        sid1 = doc1["id"]
        v1.post(f"/api/ucp/sessions/{sid1}/discover", json={"force_refresh": True})
        prep1 = v1.post(
            f"/api/ucp/sessions/{sid1}/prepare", json={"rev": doc1["rev"]}
        ).json()
        v1.post(
            f"/api/ucp/sessions/{sid1}/approve",
            json={"rev": doc1["rev"], "digest": prep1["current_digest"]},
        )
        comp1 = v1.post(
            f"/api/ucp/sessions/{sid1}/complete",
            json={"rev": doc1["rev"], "digest": prep1["current_digest"]},
        ).json()
        ord_a = comp1["checkouts"]["A"]["order"]["id"]

        # Owner can view same-origin receipt proxy (200 HTML); Visitor 2 CANNOT (404)
        ok_html = v1.get(f"/api/ucp/sessions/{sid1}/orders/A/{ord_a}")
        self.assertEqual(ok_html.status_code, 200)
        self.assertIn(ord_a, ok_html.text)

        v2 = TestClient(app)
        self.assertEqual(
            v2.get(f"/api/ucp/sessions/{sid1}/orders/A/{ord_a}").status_code, 404
        )

        # Visitor 2's synthetic stock is completely unaffected (50-guest order still ready!)
        doc2 = self._create_sample_plan(v2)
        sid2 = doc2["id"]
        v2.post(f"/api/ucp/sessions/{sid2}/discover", json={"force_refresh": True})
        prep2 = v2.post(
            f"/api/ucp/sessions/{sid2}/prepare", json={"rev": doc2["rev"]}
        ).json()
        self.assertEqual(prep2["checkouts"]["A"]["status"], "ready_for_complete")
        self.assertEqual(prep2["authoritative_total"], 390000)


if __name__ == "__main__":
    unittest.main()

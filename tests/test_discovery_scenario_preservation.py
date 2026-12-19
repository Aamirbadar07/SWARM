"""Regression tests ensuring simulated sandbox scenario overrides survive UCP discovery.

Covers Orderings A & B, repeated discovery (no revision churn), two-session isolation,
explicit reset, legitimate merchant price changes in both directions, equal-total
approval-bound changes invalidating consent, authoritative checkout mismatch honesty,
and refresh reconciliation.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from backend.main import app
from merchants.ucp_server import create_ucp_merchant_app
from tests.test_ucp_checkout import _free_port, _ThreadedUvicorn

SAMPLE_BRIEF = (
    "Organize vegetarian snacks, beverages and desserts for 50 people "
    "under ₹5,000 before 4 PM."
)


class DiscoveryScenarioPreservationTests(unittest.TestCase):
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

        self.swarm_port = _free_port()
        self.env_backup = {
            k: os.environ.get(k)
            for k in (
                "SWARM_UCP_ENABLED",
                "SWARM_UCP_INSPECTOR",
                "SWARM_UCP_MERCHANTS",
                "SWARM_UCP_PLATFORM_ORIGIN",
                "SWARM_LIVE_COMPARE",
                "SWARM_ALLOW_MODEL",
                "SWARM_RAZORPAY_TEST_ENABLED",
                "SWARM_RAZORPAY_LIVE_ENABLED",
            )
        }
        os.environ["SWARM_UCP_ENABLED"] = "1"
        os.environ["SWARM_UCP_INSPECTOR"] = "1"
        os.environ["SWARM_LIVE_COMPARE"] = "0"
        os.environ["SWARM_ALLOW_MODEL"] = "no"
        os.environ["SWARM_RAZORPAY_TEST_ENABLED"] = "0"
        os.environ["SWARM_RAZORPAY_LIVE_ENABLED"] = "0"
        os.environ["SWARM_UCP_MERCHANTS"] = json.dumps(
            {k: s.url for k, s in self.servers.items()}
        )
        os.environ["SWARM_UCP_PLATFORM_ORIGIN"] = f"http://127.0.0.1:{self.swarm_port}"
        self.swarm_srv = _ThreadedUvicorn(app, self.swarm_port)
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

    def _m_control(self, merchant: str, payload: dict) -> None:
        r = httpx.post(
            f"{self.servers[merchant].url}/testing/control",
            json=payload,
            headers={"Simulation-Secret": "test-sim-secret"},
            timeout=5.0,
        )
        self.assertEqual(r.status_code, 200, r.text)
        # Merchant lazily snapshots 'book' into 'book:<scope>' on first session read;
        # mirror book_patch to existing session-scoped rows in this isolated test DB so
        # subsequent legitimate merchant updates are visible to the active session.
        if "book_patch" in payload and isinstance(payload["book_patch"], dict):
            st = self.apps[merchant].state.ucp_state
            with st.lock:
                rows = st.conn.execute(
                    "SELECT k, v FROM ucp_merchant_kv WHERE k LIKE 'book:%'"
                ).fetchall()
                for key, raw in rows:
                    book = json.loads(raw)
                    for bk, bv in payload["book_patch"].items():
                        if bk == "items" and isinstance(bv, dict):
                            for cat, patch in bv.items():
                                if cat in book["items"]:
                                    book["items"][cat].update(patch)
                        else:
                            book[bk] = bv
                    st.conn.execute(
                        "UPDATE ucp_merchant_kv SET v = ? WHERE k = ?",
                        (json.dumps(book), key),
                    )
                st.conn.commit()

    def _sample(self, client: TestClient | None = None) -> dict:
        cl = client or self.c
        s = cl.post("/api/sessions", json={}).json()
        r = cl.post(
            f"/api/sessions/{s['id']}/messages",
            json={"rev": s["rev"], "message": SAMPLE_BRIEF},
        )
        self.assertEqual(r.status_code, 200, r.text)
        doc = r.json()
        self.assertEqual(doc["plan"]["total"], 390000)
        return doc

    def _approve_plan(self, doc: dict, client: TestClient | None = None) -> dict:
        cl = client or self.c
        r = cl.post(
            f"/api/plans/{doc['id']}/approve",
            json={"rev": doc["rev"], "digest": doc["plan"]["digest"]},
        )
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def _sim(self, doc: dict, scenario: str, client: TestClient | None = None) -> dict:
        cl = client or self.c
        r = cl.post(
            f"/api/sessions/{doc['id']}/simulate-scenario",
            json={"rev": doc["rev"], "scenario": scenario},
        )
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def _discover(self, sid: str, client: TestClient | None = None) -> dict:
        cl = client or self.c
        r = cl.post(f"/api/ucp/sessions/{sid}/discover", json={})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def _prepare_approve_complete_two(self, doc: dict) -> dict:
        sid = doc["id"]
        prep = self.c.post(f"/api/ucp/sessions/{sid}/prepare", json={"rev": doc["rev"]})
        self.assertEqual(prep.status_code, 200, prep.text)
        p_json = prep.json()
        self.assertEqual(p_json["authoritative_total"], 405000)
        self.assertEqual(
            {k for k, v in p_json["checkouts"].items() if not v.get("superseded")},
            {"A", "B"},
        )
        appr = self.c.post(
            f"/api/ucp/sessions/{sid}/approve",
            json={"rev": doc["rev"], "digest": p_json["current_digest"]},
        )
        self.assertEqual(appr.status_code, 200, appr.text)
        done = self.c.post(
            f"/api/ucp/sessions/{sid}/complete",
            json={"rev": doc["rev"], "digest": appr.json()["approval"]["digest"]},
        )
        self.assertEqual(done.status_code, 200, done.text)
        d_json = done.json()
        self.assertEqual(d_json["partial_outcome"]["state"], "complete")
        self.assertTrue(d_json["checkouts"]["A"]["order"]["id"].startswith("ORD-A-"))
        self.assertTrue(d_json["checkouts"]["B"]["order"]["id"].startswith("ORD-B-"))
        self.assertNotIn("C", d_json["checkouts"])
        return d_json

    def test_ordering_a_preserves_4050_on_rediscover(self) -> None:
        doc = self._sample()
        sid = doc["id"]
        d1 = self._discover(sid)
        doc = d1["sandbox_session"]
        self.assertEqual(doc["plan"]["total"], 390000)
        doc = self._approve_plan(doc)

        doc = self._sim(doc, "price_increase")
        self.assertEqual(doc["plan"]["total"], 405000)
        self.assertEqual(doc["plan"]["used"], ["A", "B"])
        self.assertIsNone(doc["approved"])
        self.assertEqual(doc["books"]["C"]["items"]["dessert"]["price"], 4000)
        rev_after_sim = doc["rev"]

        d2 = self._discover(sid)
        doc2 = d2["sandbox_session"]
        self.assertEqual(doc2["books"]["C"]["items"]["dessert"]["price"], 4000)
        self.assertEqual(doc2["plan"]["total"], 405000)
        self.assertEqual(doc2["plan"]["used"], ["A", "B"])
        self.assertEqual(doc2["rev"], rev_after_sim)

        self._prepare_approve_complete_two(doc2)

    def test_ordering_b_preserves_4050_on_first_discover(self) -> None:
        doc = self._sample()
        sid = doc["id"]
        doc = self._approve_plan(doc)

        doc = self._sim(doc, "price_increase")
        self.assertEqual(doc["plan"]["total"], 405000)
        self.assertEqual(doc["plan"]["used"], ["A", "B"])
        self.assertIsNone(doc["approved"])
        rev_after_sim = doc["rev"]

        d1 = self._discover(sid)
        doc2 = d1["sandbox_session"]
        self.assertEqual(doc2["books"]["C"]["items"]["dessert"]["price"], 4000)
        self.assertEqual(doc2["plan"]["total"], 405000)
        self.assertEqual(doc2["plan"]["used"], ["A", "B"])
        self.assertEqual(doc2["rev"], rev_after_sim)

        self._prepare_approve_complete_two(doc2)

    def test_repeated_discovery_has_zero_rev_churn_and_preserves_approval(self) -> None:
        doc = self._sample()
        sid = doc["id"]
        doc = self._sim(doc, "price_increase")
        doc = self._approve_plan(doc)
        rev_approved = doc["rev"]
        digest_approved = doc["approved"]

        for _ in range(3):
            d_res = self._discover(sid)
            doc_after = d_res["sandbox_session"]
            self.assertEqual(doc_after["rev"], rev_approved)
            self.assertEqual(doc_after["approved"], digest_approved)
            self.assertEqual(doc_after["plan"]["total"], 405000)
            self.assertEqual(doc_after["books"]["C"]["items"]["dessert"]["price"], 4000)

    def test_two_session_isolation(self) -> None:
        c1 = TestClient(app)
        c2 = TestClient(app)

        doc1 = self._sample(c1)
        doc1 = self._sim(doc1, "price_increase", c1)
        doc1 = self._discover(doc1["id"], c1)["sandbox_session"]
        self.assertEqual(doc1["books"]["C"]["items"]["dessert"]["price"], 4000)
        self.assertEqual(doc1["plan"]["total"], 405000)

        doc2 = self._sample(c2)
        doc2 = self._discover(doc2["id"], c2)["sandbox_session"]
        self.assertEqual(doc2["books"]["C"]["items"]["dessert"]["price"], 3000)
        self.assertEqual(doc2["plan"]["total"], 390000)

    def test_reset_clears_overrides_and_restores_base(self) -> None:
        doc = self._sample()
        doc = self._sim(doc, "price_increase")
        self.assertEqual(doc["plan"]["total"], 405000)
        self.assertEqual(doc["books"]["C"]["items"]["dessert"]["price"], 4000)

        doc = self._sim(doc, "reset")
        self.assertEqual(doc["books"]["C"]["items"]["dessert"]["price"], 3000)
        self.assertEqual(doc["plan"]["total"], 390000)

        doc = self._discover(doc["id"])["sandbox_session"]
        self.assertEqual(doc["books"]["C"]["items"]["dessert"]["price"], 3000)
        self.assertEqual(doc["plan"]["total"], 390000)

    def test_legitimate_merchant_price_changes_both_directions_flow_through(
        self,
    ) -> None:
        doc = self._sample()
        sid = doc["id"]
        doc = self._sim(doc, "price_increase")
        self.assertEqual(doc["plan"]["total"], 405000)

        # Increase A snack from ₹24 -> ₹28 while C dessert override stays ₹40
        self._m_control("A", {"book_patch": {"items": {"snack": {"price": 2800}}}})
        doc_up = self._discover(sid)["sandbox_session"]
        self.assertEqual(doc_up["books"]["C"]["items"]["dessert"]["price"], 4000)
        self.assertEqual(doc_up["books"]["A"]["items"]["snack"]["price"], 2800)
        # 50 * ₹4 = +₹200 -> ₹4,250
        self.assertEqual(doc_up["plan"]["total"], 425000)

        # Decrease A snack from ₹28 -> ₹20 while C dessert override stays ₹40
        self._m_control("A", {"book_patch": {"items": {"snack": {"price": 2000}}}})
        doc_dn = self._discover(sid)["sandbox_session"]
        self.assertEqual(doc_dn["books"]["C"]["items"]["dessert"]["price"], 4000)
        self.assertEqual(doc_dn["books"]["A"]["items"]["snack"]["price"], 2000)
        # 50 * ₹20 = ₹1,000 (down ₹400 from ₹1,400) -> ₹3,850
        self.assertEqual(doc_dn["plan"]["total"], 385000)

    def test_equal_total_approval_bound_change_invalidates_consent(self) -> None:
        doc = self._sample()
        sid = doc["id"]
        doc = self._sim(doc, "price_increase")
        self.assertEqual(doc["plan"]["total"], 405000)
        doc = self._discover(sid)["sandbox_session"]
        prep = self.c.post(
            f"/api/ucp/sessions/{sid}/prepare", json={"rev": doc["rev"]}
        ).json()
        appr = self.c.post(
            f"/api/ucp/sessions/{sid}/approve",
            json={"rev": doc["rev"], "digest": prep["current_digest"]},
        ).json()
        self.assertTrue(appr["approval"]["valid"])
        old_rev = doc["rev"]
        old_digest = appr["approval"]["digest"]

        # Also approve sandbox plan on old_rev
        doc = self._approve_plan(doc)

        # Equal-total change: merchant B ETA shifts 10 minutes earlier (885 -> 875),
        # keeping grand total strictly ₹4,050!
        self._m_control("B", {"book_patch": {"eta": 875}})
        d_new = self._discover(sid)
        doc_new = d_new["sandbox_session"]
        self.assertEqual(doc_new["plan"]["total"], 405000)
        self.assertGreater(doc_new["rev"], old_rev)
        self.assertIsNone(doc_new["approved"])
        self.assertFalse((d_new["ucp"].get("approval") or {}).get("valid", False))

        # Stale approval must fail server-side with 409 and no new order/receipt
        stale_complete = self.c.post(
            f"/api/ucp/sessions/{sid}/complete",
            json={"rev": old_rev, "digest": old_digest},
        )
        self.assertEqual(stale_complete.status_code, 409)
        st_after = self.c.get(f"/api/ucp/sessions/{sid}").json()
        self.assertEqual(
            (st_after.get("partial_outcome") or {}).get("completed", []), []
        )

    def test_authoritative_checkout_mismatch_stays_honest_and_refresh_reconciles(
        self,
    ) -> None:
        # Scenario 1: simulated price_drop on B snack (₹39 -> ₹20), while real merchant B
        # still charges ₹39 -> checkout prepare must flag reconciled=False and block approve (409).
        doc = self._sample()
        sid = doc["id"]
        doc = self._sim(doc, "price_drop")
        self.assertEqual(doc["books"]["B"]["items"]["snack"]["price"], 2000)

        prep = self.c.post(
            f"/api/ucp/sessions/{sid}/prepare", json={"rev": doc["rev"]}
        ).json()
        b_chk = prep["checkouts"]["B"]
        self.assertFalse(b_chk["reconciled"])
        self.assertIn("subtotal", b_chk["reconciliation_note"].lower())

        bad_appr = self.c.post(
            f"/api/ucp/sessions/{sid}/approve",
            json={"rev": doc["rev"], "digest": prep["current_digest"]},
        )
        self.assertEqual(bad_appr.status_code, 409)

        # Scenario 2: refresh re-runs reconciliation if merchant checkout drifts after prepare.
        doc2 = self._sample()
        sid2 = doc2["id"]
        doc2 = self._discover(sid2)["sandbox_session"]
        prep2 = self.c.post(
            f"/api/ucp/sessions/{sid2}/prepare", json={"rev": doc2["rev"]}
        ).json()
        self.assertTrue(prep2["checkouts"]["A"]["reconciled"])
        a_cid = prep2["checkouts"]["A"]["checkout_id"]
        self._m_control(
            "A",
            {
                "force_status": {
                    "id": a_cid,
                    "status": "requires_escalation",
                }
            },
        )
        ref = self.c.post(f"/api/ucp/sessions/{sid2}/refresh", json={}).json()
        self.assertFalse(ref["checkouts"]["A"]["reconciled"])


if __name__ == "__main__":
    unittest.main()

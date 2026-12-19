"""Offline tests for Phase 3 features: image sanitization, spend guard, Hydrogen->Neon routing,
editable confirmation, replan diff, workshop control auth, and FirestoreStore transactions."""

from __future__ import annotations

import os
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from backend import live, main, routing
from backend.media import sanitize_image
from backend.store import (
    BudgetGuardError,
    FirestoreStore,
    SqlStore,
    estimate_cost_micros,
)

ORDER = {
    "people": 50,
    "budget": 500000,
    "deadline": 960,
    "categories": ["snack", "beverage", "dessert"],
    "vegetarian": True,
}


def _make_jpeg(size=(64, 48), *, with_exif=True) -> bytes:
    img = Image.new("RGB", size, color=(240, 220, 190))
    buf = BytesIO()
    if with_exif:
        exif = img.getexif()
        exif[271] = "CameraSecretGPS"
        img.save(buf, format="JPEG", exif=exif)
    else:
        img.save(buf, format="JPEG")
    return buf.getvalue()


class MediaGuardTests(unittest.TestCase):
    def test_valid_jpeg_strips_exif_metadata(self):
        raw = _make_jpeg(with_exif=True)
        self.assertIn(b"CameraSecretGPS", raw)
        clean, mime, meta = sanitize_image(raw)
        self.assertEqual(mime, "image/jpeg")
        self.assertEqual((meta["width"], meta["height"]), (64, 48))
        self.assertNotIn(b"CameraSecretGPS", clean)

    def test_rejects_non_image_bytes(self):
        with self.assertRaises(ValueError):
            sanitize_image(b"not an image at all <script>alert(1)</script>")

    def test_rejects_oversized_dimensions(self):
        oversized = _make_jpeg(size=(2100, 100), with_exif=False)
        with self.assertRaises(ValueError):
            sanitize_image(oversized)


class SpendGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.store = SqlStore("sqlite:///" + Path(self.tmp.name, "quota.db").as_posix())
        self.addCleanup(self.store.engine.dispose)

    def test_atomic_reservation_and_settlement(self):
        with patch.dict(
            os.environ,
            {
                "SWARM_MODEL_KILL_SWITCH": "0",
                "SWARM_DAILY_CALL_CAP": "2",
                "SWARM_MONTHLY_USD_CAP": "1.00",
                "SWARM_SESSION_CALL_CAP": "5",
            },
        ):
            r1 = self.store.reserve_quota(
                model="gemini-4-hydrogen", worst_case_micros=50_000, session_id="s1"
            )
            self.store.settle_usage(
                r1, input_tokens=400, output_tokens=200, actual_micros=2_100
            )
            r2 = self.store.reserve_quota(
                model="gemini-4-hydrogen", worst_case_micros=50_000, session_id="s1"
            )
            self.store.settle_usage(
                r2, input_tokens=400, output_tokens=200, actual_micros=2_100
            )
            with self.assertRaises(BudgetGuardError):
                self.store.reserve_quota(
                    model="gemini-4-hydrogen", worst_case_micros=50_000, session_id="s1"
                )
            summary = self.store.usage_summary()
            self.assertEqual(summary["daily_calls"], 2)
            self.assertAlmostEqual(summary["monthly_usd"], 0.0042, places=4)

    def test_kill_switch_and_fail_closed(self):
        with patch.dict(os.environ, {"SWARM_MODEL_KILL_SWITCH": "1"}):
            with self.assertRaises(BudgetGuardError):
                self.store.reserve_quota(
                    model="gemini-4-hydrogen", worst_case_micros=1000
                )

        # Fail closed when underlying store raises an error during quota verification.
        with patch.dict(os.environ, {"SWARM_MODEL_KILL_SWITCH": "0"}):
            with patch.object(
                self.store.engine, "connect", side_effect=RuntimeError("db down")
            ):
                with self.assertRaises(BudgetGuardError):
                    self.store.reserve_quota(
                        model="gemini-4-hydrogen", worst_case_micros=1000
                    )

    def test_regional_vs_global_pricing(self):
        g = estimate_cost_micros("gemini-4-hydrogen", 1_000_000, 0, location="global")
        r = estimate_cost_micros(
            "gemini-4-hydrogen", 1_000_000, 0, location="asia-south1"
        )
        self.assertEqual(g, 1_500_000)
        self.assertEqual(r, 1_650_000)


class IntelligentRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_vertex_adc_auth_detection_and_primary_hydrogen(self):
        with patch.dict(
            os.environ,
            {
                "SWARM_ALLOW_MODEL": "yes",
                "SWARM_MODEL_KILL_SWITCH": "0",
                "GOOGLE_GENAI_USE_ENTERPRISE": "true",
                "GOOGLE_CLOUD_PROJECT": "swarm-test-project",
                "SWARM_MODEL_PRIMARY": "gemini-4-hydrogen",
                "SWARM_MODEL_ADVANCED": "gemini-4-neon",
            },
            clear=False,
        ):
            self.assertEqual(live.gemini_auth_mode(), "vertex_adc")
            self.assertIn("Gemini", routing.enabled())
            with patch.object(
                live,
                "_run_adk_once",
                new_callable=AsyncMock,
                return_value=(
                    live.Answer(request=ORDER, clarification=""),
                    300,
                    120,
                    420,
                ),
            ) as mock_call:
                res = await live.extract_routed(
                    "50 logon ke liye veg snacks aur drinks ₹5,000 ke andar before 4 PM",
                    {},
                )
            self.assertEqual(res.model, "gemini-4-hydrogen")
            self.assertFalse(res.escalated)
            self.assertEqual(res.input_tokens, 300)
            self.assertEqual(res.output_tokens, 120)
            self.assertEqual(
                mock_call.call_args.kwargs["model_id"], "gemini-4-hydrogen"
            )

    async def test_escalates_to_neon_on_outage_recovery_with_reason(self):
        with patch.dict(
            os.environ,
            {
                "SWARM_ALLOW_MODEL": "yes",
                "SWARM_MODEL_KILL_SWITCH": "0",
                "GOOGLE_GENAI_USE_ENTERPRISE": "true",
                "GOOGLE_CLOUD_PROJECT": "swarm-test-project",
                "SWARM_MODEL_PRIMARY": "gemini-4-hydrogen",
                "SWARM_MODEL_ADVANCED": "gemini-4-neon",
            },
            clear=False,
        ):
            with patch.object(
                live,
                "_run_adk_once",
                new_callable=AsyncMock,
                return_value=(
                    live.Answer(request=ORDER, clarification=""),
                    500,
                    220,
                    810,
                ),
            ) as mock_call:
                res = await live.extract_routed(
                    "Garden Kitchen is sold out, replan cheapest alternative under ₹5,000",
                    ORDER,
                    context_hint="outage_recovery",
                )
            self.assertEqual(res.model, "gemini-4-neon")
            self.assertTrue(res.escalated)
            self.assertTrue(res.escalation_reason)
            self.assertEqual(mock_call.call_args.kwargs["model_id"], "gemini-4-neon")


class ApiConfirmationAndWorkshopTests(unittest.TestCase):
    def setUp(self):
        self.c = TestClient(main.app).__enter__()
        self.addCleanup(self.c.__exit__, None, None, None)

    def test_upload_triggers_editable_confirmation_then_confirm_prices_cart(self):
        sess = self.c.post("/api/sessions").json()
        sid = sess["id"]
        mock_outcome = routing.IntakeOutcome(
            request=ORDER,
            source="Gemini (gemini-4-hydrogen)",
            model="gemini-4-hydrogen",
            input_tokens=420,
            output_tokens=150,
            latency_ms=650,
            cost_usd=0.00175,
            needs_confirmation=True,
            inferred=["Assumed 50 guests from handwritten note"],
            items_extracted=[
                {"raw_name": "Samosa", "category": "snack", "qty": 50, "unit": "pcs"}
            ],
        )
        with (
            patch.object(main, "mode", "auto"),
            patch.object(
                main,
                "interpret_detailed",
                new_callable=AsyncMock,
                return_value=mock_outcome,
            ),
        ):
            up = self.c.post(
                f"/api/sessions/{sid}/upload",
                data={"rev": str(sess["rev"]), "message": "From event desk"},
                files={"file": ("list.jpg", _make_jpeg(), "image/jpeg")},
            )
        self.assertEqual(up.status_code, 200, up.text)
        body = up.json()
        self.assertEqual(body["status"], "awaiting confirmation")
        self.assertIsNone(body["plan"])
        self.assertTrue(body["pending_confirmation"]["from_photo"])
        self.assertTrue(body["ai_meta"]["photo_discarded"])

        conf = self.c.post(
            f"/api/sessions/{sid}/confirm",
            json={"rev": body["rev"], "fields": ORDER},
        )
        self.assertEqual(conf.status_code, 200, conf.text)
        priced = conf.json()
        self.assertEqual(priced["status"], "awaiting approval")
        self.assertEqual(priced["plan"]["total"], 390000)
        self.assertIn("Saves ₹800", priced["explanation"])

    def test_deployed_workshop_controls_require_secret_token_and_isolate_session(self):
        sess = self.c.post("/api/sessions").json()
        sid = sess["id"]
        with (
            patch.object(main, "local", False),
            patch.dict(
                os.environ,
                {
                    "SWARM_WORKSHOP_CONTROLS": "1",
                    "SWARM_WORKSHOP_TOKEN": "tok-secret-123",
                },
            ),
        ):
            denied = self.c.post(
                f"/api/sessions/{sid}/controls",
                json={"rev": sess["rev"], "kind": "outage", "merchant": "A"},
            )
            self.assertEqual(denied.status_code, 403)

            wrong = self.c.post(
                f"/api/sessions/{sid}/controls",
                json={"rev": sess["rev"], "kind": "outage", "merchant": "A"},
                headers={"X-SWARM-Workshop-Token": "wrong"},
            )
            self.assertEqual(wrong.status_code, 403)

            ok = self.c.post(
                f"/api/sessions/{sid}/controls",
                json={"rev": sess["rev"], "kind": "outage", "merchant": "A"},
                headers={"X-SWARM-Workshop-Token": "tok-secret-123"},
            )
            self.assertEqual(ok.status_code, 200)
            self.assertFalse(ok.json()["books"]["A"]["online"])

            # Another browser's session is unaffected.
            other = TestClient(main.app).post("/api/sessions").json()
            self.assertTrue(other["books"]["A"]["online"])

    def test_public_health_hides_diagnostics_and_ip_rate_limit_blocks_burst(self):
        main._ip_writes.clear()
        main._ip_ai.clear()
        with (
            patch.object(main, "local", False),
            patch.dict(
                os.environ,
                {
                    "SWARM_WORKSHOP_CONTROLS": "1",
                    "SWARM_WORKSHOP_TOKEN": "tok-diag-123",
                    "SWARM_IP_RPM": "2",
                    "SWARM_IP_AI_RPH": "20",
                },
            ),
        ):
            pub_h = self.c.get("/api/health").json()
            self.assertEqual(pub_h["database"], "ok")
            self.assertNotIn("usage", pub_h)
            self.assertNotIn("auth_mode", pub_h)

            op_h = self.c.get(
                "/api/health", headers={"X-SWARM-Workshop-Token": "tok-diag-123"}
            ).json()
            self.assertIn("usage", op_h)
            self.assertIn("models", op_h)

            # Burst of 3 POST /api/sessions from same X-Forwarded-For hits 429 on 3rd.
            hdr = {"X-Forwarded-For": "203.0.113.9"}
            self.assertEqual(self.c.post("/api/sessions", headers=hdr).status_code, 200)
            self.assertEqual(self.c.post("/api/sessions", headers=hdr).status_code, 200)
            limited = self.c.post("/api/sessions", headers=hdr)
            self.assertEqual(limited.status_code, 429)
            self.assertIn("Retry-After", limited.headers)
        main._ip_writes.clear()
        main._ip_ai.clear()

    def test_advisory_questions_preserve_active_plan_and_past_deadline_gives_clear_error(
        self,
    ):
        sess = self.c.post("/api/sessions").json()
        sid = sess["id"]
        d = self.c.post(
            f"/api/sessions/{sid}/messages",
            json={
                "rev": sess["rev"],
                "message": "Organize refreshments for 50 people under ₹5,000 before 4 PM.",
            },
        ).json()
        self.assertEqual(d["plan"]["total"], 390000)

        # DEF-001 regression: Explain why / Cheaper / What-if outage must keep plan intact.
        for q, expected_snippet in [
            ("Explain why you selected these merchants.", "Saves ₹800"),
            ("Can you find a cheaper alternative?", "provably lowest delivered cost"),
            ("What happens if the cheapest merchant is unavailable?", "₹4,550"),
        ]:
            ans = self.c.post(
                f"/api/sessions/{sid}/messages",
                json={"rev": d["rev"], "message": q},
            ).json()
            self.assertEqual(ans["plan"]["total"], 390000)
            self.assertEqual(ans["status"], "awaiting approval")
            self.assertIn(expected_snippet, ans["explanation"])

        # DEF-002 regression: Past deadline before 12:00 IST yields clear demo-clock error.
        past = self.c.post(
            f"/api/sessions/{sid}/messages",
            json={"rev": d["rev"], "message": "before 11:00 AM"},
        ).json()
        self.assertEqual(past["status"], "needs clarification")
        self.assertIn("12:00 IST", past["error"])


class _FakeSnap:
    def __init__(self, data):
        self._data = data
        self.exists = data is not None

    def to_dict(self):
        return dict(self._data) if self._data is not None else None


class _FakeDocRef:
    def __init__(self, bucket, doc_id):
        self.bucket = bucket
        self.id = doc_id

    def get(self, transaction=None):
        return _FakeSnap(self.bucket.get(self.id))

    def set(self, data, merge=False):
        if merge and self.id in self.bucket:
            self.bucket[self.id].update(data)
        else:
            self.bucket[self.id] = dict(data)


class _FakeTransaction:
    def __init__(self):
        self._id = b"fake-txn"
        self._max_attempts = 1
        self._read_only = False

    def _begin(self, retry_id=None):
        pass

    def _commit(self):
        return []

    def _rollback(self):
        pass

    def _clean_up(self):
        pass

    @property
    def in_progress(self):
        return True

    def set(self, ref, data, merge=False):
        ref.set(data, merge=merge)


class _FakeCollection:
    def __init__(self, store_dict):
        self._store = store_dict

    def document(self, doc_id):
        return _FakeDocRef(self._store, doc_id)


class _FakeFirestoreClient:
    def __init__(self):
        self._cols: dict[str, dict] = {}

    def collection(self, name):
        return _FakeCollection(self._cols.setdefault(name, {}))

    def transaction(self):
        return _FakeTransaction()


class FirestoreStoreContractTests(unittest.TestCase):
    def test_firestore_session_mutation_isolation_and_quota(self):
        fs = FirestoreStore(client=_FakeFirestoreClient())
        doc = {"id": "s1", "rev": 1, "updated": 100.0, "status": "draft"}
        fs.create("owner-a", doc)
        self.assertEqual(fs.load("owner-a", "s1")["rev"], 1)
        with self.assertRaises(HTTPException):
            fs.load("owner-b", "s1")

        updated = fs.mutate(
            "owner-a", "s1", lambda d: d.update(rev=2, status="approved")
        )
        self.assertEqual(updated["rev"], 2)
        self.assertEqual(fs.load("owner-a", "s1")["status"], "approved")

        with patch.dict(
            os.environ,
            {
                "SWARM_MODEL_KILL_SWITCH": "0",
                "SWARM_DAILY_CALL_CAP": "1",
                "SWARM_MONTHLY_USD_CAP": "2.00",
            },
        ):
            r = fs.reserve_quota(
                model="gemini-4-hydrogen", worst_case_micros=10_000, session_id="s1"
            )
            fs.settle_usage(r, input_tokens=200, output_tokens=100, actual_micros=1_500)
            with self.assertRaises(BudgetGuardError):
                fs.reserve_quota(
                    model="gemini-4-hydrogen", worst_case_micros=10_000, session_id="s1"
                )
            self.assertEqual(fs.usage_summary()["daily_calls"], 1)


if __name__ == "__main__":
    unittest.main()

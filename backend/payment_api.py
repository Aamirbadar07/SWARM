"""Protected FastAPI router coordinating Razorpay Test Mode payments with UCP sandbox checkouts.

Security & architectural boundaries:
- Disabled by default (`SWARM_RAZORPAY_TEST_ENABLED=0`, `SWARM_RAZORPAY_LIVE_ENABLED=0`).
- Live Mode keys (`rzp_live_*`) and `SWARM_RAZORPAY_LIVE_ENABLED=1` are unconditionally rejected.
- Never accepts a client-supplied payable amount; computes strictly from refreshed UCP authoritative totals.
- Uses server-stored `order_id` for HMAC-SHA256 verification and fetches `GET /v1/payments/{id}` independently.
- Re-refreshes UCP merchant checkouts BEFORE completion; if any price/stock/approval drifted while Checkout
  was open, persists `RECONCILIATION_REQUIRED` and blocks unsafe merchant completion.
- Local-only `/test/razorpay` harness returns HTTP 404 when `SWARM_DEPLOYED=1`.
- Never stores secrets, signatures, card numbers, CVVs, or UPI PINs anywhere.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException
from fastapi import Request as HTTP
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from backend.payment_store import sanitize_attempt_public
from backend.razorpay_service import (
    RazorpayError,
    RazorpayService,
    credentials_status,
    razorpay_live_blocked,
    razorpay_test_enabled,
)

logger = logging.getLogger("swarm")
ISOLATED_PREFIXES = ("cmp_", "cat_", "shopify_", "sample_")


def _is_deployed() -> bool:
    return os.getenv("SWARM_DEPLOYED", "0").strip() == "1"


def _log_safe(event: str, **fields: Any) -> None:
    logger.info(json.dumps({"event": event, **fields}, sort_keys=True))


def _guard_sandbox_session(sid: str) -> None:
    if sid.startswith(ISOLATED_PREFIXES):
        raise HTTPException(
            400,
            "Catalog, sample, and live comparison IDs cannot use Razorpay or UCP checkout.",
        )


def _require_rzp_test_enabled() -> None:
    if razorpay_live_blocked():
        raise HTTPException(403, "Razorpay Live Mode is permanently blocked.")
    if not razorpay_test_enabled():
        raise HTTPException(404, "Razorpay Test Mode checkout is disabled.")


def _validate_ucp_quote(
    ucp_doc: dict[str, Any],
    *,
    expected_rev: int | None = None,
    expected_digest: str | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    """Verify immutable approval, expiry, digest, and all active merchant checkouts."""
    approval = ucp_doc.get("approval") or {}
    if not approval or not approval.get("valid"):
        return (
            False,
            "No valid approval on current revision. Approve the updated basket first.",
            {},
        )
    cur_rev = int(ucp_doc.get("plan_rev") or 0)
    cur_digest = str(ucp_doc.get("current_digest") or "")
    cur_total = int(ucp_doc.get("authoritative_total") or 0)

    if expected_rev is not None and cur_rev != int(expected_rev):
        return (
            False,
            "Plan revision changed since approval. Reapprove the revised basket.",
            {},
        )
    if expected_digest is not None and cur_digest != expected_digest:
        return (
            False,
            "Quote digest changed since approval. Reapprove the revised basket.",
            {},
        )
    if approval.get("digest") != cur_digest or int(approval.get("rev") or 0) != cur_rev:
        return False, "Stored approval no longer matches the current basket.", {}
    if int(approval.get("authoritative_total") or 0) != cur_total or cur_total < 100:
        return False, "Authoritative merchant total changed or is invalid.", {}

    exp_raw = approval.get("expires_at")
    if exp_raw:
        try:
            exp_dt = datetime.fromisoformat(str(exp_raw).replace("Z", "+00:00"))
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=UTC)
            if exp_dt <= datetime.now(UTC):
                return (
                    False,
                    "Approved quote has expired. Refresh and reapprove.",
                    {},
                )
        except ValueError:
            pass

    checkouts = ucp_doc.get("checkouts") or {}
    active = {
        k: c
        for k, c in checkouts.items()
        if not c.get("superseded") and c.get("status") != "canceled"
    }
    if not active:
        return False, "No active UCP merchant checkouts to complete.", {}
    for k, c in active.items():
        if (
            c.get("status") != "ready_for_complete"
            or c.get("error")
            or not c.get("reconciled")
        ):
            return (
                False,
                f"Merchant {c.get('merchant_name') or k} checkout changed ({c.get('status')}). Reoptimize and reapprove.",
                {},
            )
    breakdown = [
        {
            "merchant_key": k,
            "merchant_name": c.get("merchant_name") or k,
            "checkout_id": c.get("checkout_id") or "",
            "subtotal_paise": int(c.get("subtotal") or 0),
            "delivery_fee_paise": int(c.get("fulfillment_fee") or 0),
            "total_paise": int(c.get("total") or 0),
        }
        for k, c in sorted(active.items())
    ]
    return (
        True,
        "",
        {
            "plan_rev": cur_rev,
            "quote_digest": cur_digest,
            "authoritative_total": cur_total,
            "merchant_ids": sorted(active.keys()),
            "merchant_breakdown": breakdown,
        },
    )


def _append_attempt_event(rec: dict[str, Any], stage: str, detail: str) -> None:
    evs = rec.setdefault("events", [])
    evs.append({"ts": time.time(), "stage": stage, "detail": detail})
    if len(evs) > 50:
        del evs[:-50]


class CreateOrderRequest(BaseModel):
    session_id: str = Field(min_length=4, max_length=128)
    rev: int = Field(ge=1)
    digest: str = Field(min_length=4, max_length=128)


class VerifyPaymentRequest(BaseModel):
    attempt_id: str = Field(min_length=4, max_length=128)
    outcome: str = Field(default="success", pattern="^(success|failed|cancelled)$")
    razorpay_payment_id: str | None = Field(default=None, max_length=80)
    razorpay_order_id: str | None = Field(default=None, max_length=80)
    razorpay_signature: str | None = Field(default=None, max_length=256)
    failure_reason: str | None = Field(default=None, max_length=240)


class LabVerifyRequest(BaseModel):
    order_id: str = Field(min_length=6, max_length=80)
    razorpay_payment_id: str = Field(min_length=6, max_length=80)
    razorpay_order_id: str = Field(min_length=6, max_length=80)
    razorpay_signature: str = Field(min_length=10, max_length=256)


_LAB_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>SWARM · Local Razorpay Test Lab</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f3f8f5;color:#0a2925;font:15px/1.5 system-ui,sans-serif;padding:32px 18px}
main{max-width:760px;margin:auto;background:#fff;border:1px solid #d7e4dd;border-radius:22px;padding:28px;box-shadow:0 12px 32px rgba(9,62,54,.07)}
h1{margin:0 0 6px;font-size:26px;letter-spacing:-.5px}.pill{display:inline-block;padding:4px 12px;border-radius:999px;background:#e4f5ea;color:#093e36;font-size:12px;font-weight:650}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin:18px 0}.card{border:1px solid #dce7e1;border-radius:14px;padding:14px;background:#f9fcfa}
button{padding:12px 18px;border-radius:13px;border:1px solid #c2d4cc;background:#edf4f0;color:#093e36;font:inherit;font-weight:650;cursor:pointer;margin-right:8px;margin-top:8px}
button.primary{background:#cdf87d;border-color:#b6e664}button:disabled{opacity:.5;cursor:not-allowed}
pre{background:#092b25;color:#e0f7ec;border-radius:12px;padding:14px;overflow:auto;font-size:12.5px}
@media(max-width:640px){.grid{grid-template-columns:1fr}}
</style></head><body><main>
<span class="pill">LOCAL TEST HARNESS ONLY · Disabled on Cloud Run</span>
<h1>Razorpay Test Mode Verification Lab</h1>
<p>Runs an isolated ₹1 (100 paise) INR test transaction against Razorpay's official Test Mode API and verifies HMAC-SHA256 + server-side capture. Never use real cards, UPI PINs, or OTPs.</p>
<div class="grid">
  <div class="card"><strong>Test Mode status</strong><div id="mode">Checking…</div></div>
  <div class="card"><strong>API connection</strong><div id="conn">Checking…</div></div>
  <div class="card"><strong>Test order amount</strong><div>₹1.00 (100 paise · INR)</div></div>
  <div class="card"><strong>Verification status</strong><div id="vstat">Waiting</div></div>
</div>
<div>
  <button id="btnCreate" class="primary">Create Test Order (₹1)</button>
  <button id="btnOpen" disabled>Open Razorpay Checkout</button>
</div>
<p id="msg" role="status"></p>
<pre id="out">No transaction run yet.</pre>
<p style="font-size:13px;color:#48655f">Test instruments: UPI <code>success@razorpay</code> (pass) / <code>failure@razorpay</code> (fail), or Razorpay's simulated Netbanking success/failure page.</p>
</main>
<script>
let ord=null;
const el=id=>document.getElementById(id);
async function loadDiag(){
  const r=await fetch('/api/payments/razorpay/lab/diagnostics');
  const d=await r.json();
  el('mode').textContent=d.credentials_configured?'Configured (rzp_test_*)':'Missing — run CONFIGURE-RAZORPAY-TEST.cmd';
  el('conn').textContent=d.api_connected?'Connected (HTTP 200)':(d.error||'Unavailable');
  el('btnCreate').disabled=!d.api_connected;
  el('out').textContent=JSON.stringify(d,null,2);
}
el('btnCreate').onclick=async()=>{
  el('msg').textContent='Creating ₹1 test order…';
  const r=await fetch('/api/payments/razorpay/lab/create-order',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
  const d=await r.json();
  if(!r.ok){el('msg').textContent=d.detail||'Order failed';el('out').textContent=JSON.stringify(d,null,2);return;}
  ord=d;el('btnOpen').disabled=false;el('vstat').textContent='Order created ('+d.order_id+')';el('msg').textContent='Order created. Click Open Razorpay Checkout.';
  el('out').textContent=JSON.stringify({order_id:d.order_id,amount:d.amount,currency:d.currency,status:'created'},null,2);
};
el('btnOpen').onclick=async()=>{
  if(!ord)return;
  if(!window.Razorpay){
    await new Promise((res,rej)=>{const s=document.createElement('script');s.src='https://checkout.razorpay.com/v1/checkout.js';s.onload=res;s.onerror=()=>rej(Error('Failed to load checkout.js'));document.head.append(s);});
  }
  const rz=new Razorpay({
    key:ord.key_id,order_id:ord.order_id,amount:ord.amount,currency:'INR',
    name:'SWARM · TEST ONLY',description:'Phase 1 ₹1 verification',
    handler:async(resp)=>{
      el('vstat').textContent='Verifying server-side…';
      const vr=await fetch('/api/payments/razorpay/lab/verify',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({order_id:ord.order_id,...resp})});
      const vd=await vr.json();
      el('vstat').textContent=vr.ok?'VERIFIED (captured)':'FAILED verification';
      el('msg').textContent=vr.ok?'Server signature & capture check passed!':(vd.detail||'Verification failed');
      el('out').textContent=JSON.stringify(vd,null,2);
    },
    modal:{ondismiss:()=>{el('vstat').textContent='Dismissed';el('msg').textContent='Checkout dismissed — no payment captured.';}}
  });
  rz.on('payment.failed',(f)=>{el('vstat').textContent='Payment FAILED';el('msg').textContent='Razorpay reported payment failure.';el('out').textContent=JSON.stringify({status:'failed',code:f?.error?.code||'',reason:f?.error?.reason||''},null,2);});
  rz.open();
};
loadDiag();
</script></body></html>"""


def create_payment_router(
    *,
    payment_store,
    ucp_store,
    sandbox_store,
    razorpay_service: RazorpayService | None = None,
    ucp_refresh_fn: Callable[[HTTP, str], Awaitable[dict[str, Any]]] | None = None,
    ucp_complete_fn: Callable[[HTTP, str, int, str], Awaitable[dict[str, Any]]]
    | None = None,
    operator_auth_fn: Callable[[str | None], bool] | None = None,
    internal_complete_token: str = "",
) -> APIRouter:
    router = APIRouter()
    rzp = razorpay_service or RazorpayService()
    lab_orders: dict[str, dict[str, Any]] = {}
    pay_hits: dict[str, list[float]] = {}

    def _is_operator(req: HTTP) -> bool:
        if operator_auth_fn is not None:
            return bool(operator_auth_fn(req.headers.get("x-swarm-workshop-token")))
        return not _is_deployed()

    def _check_pay_rate(key: str) -> int:
        rpm = max(1, int(os.getenv("SWARM_PAYMENT_RPM", "10")))
        now = time.monotonic()
        if len(pay_hits) > 2000:
            pay_hits.clear()
        hits = [t for t in pay_hits.get(key, []) if now - t < 60.0]
        if len(hits) >= rpm:
            pay_hits[key] = hits
            return max(1, int(60.0 - (now - hits[0])) + 1)
        hits.append(now)
        pay_hits[key] = hits
        return 0

    async def _default_refresh(req: HTTP, sid: str) -> dict[str, Any]:
        owner = req.state.owner
        origin = str(req.base_url).rstrip("/")
        # Omit synthetic http:// Origin header on internal ASGITransport self-call; outer request already passed guard().
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=req.app),
            base_url=origin,
            cookies={"swarm": owner},
            timeout=35.0,
        ) as ac:
            r = await ac.post(f"/api/ucp/sessions/{sid}/refresh")
            if r.status_code != 200:
                detail = ""
                try:
                    detail = str(r.json().get("detail") or "")
                except ValueError:
                    detail = ""
                raise HTTPException(
                    r.status_code, detail or "Failed to refresh UCP checkouts."
                )
            return r.json()

    async def _default_complete(
        req: HTTP, sid: str, rev: int, digest: str
    ) -> dict[str, Any]:
        owner = req.state.owner
        origin = str(req.base_url).rstrip("/")
        headers: dict[str, str] = {}
        if internal_complete_token:
            headers["X-SWARM-Internal-Complete"] = internal_complete_token
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=req.app),
            base_url=origin,
            headers=headers,
            cookies={"swarm": owner},
            timeout=45.0,
        ) as ac:
            r = await ac.post(
                f"/api/ucp/sessions/{sid}/complete",
                json={"rev": rev, "digest": digest, "payment_token": "success_token"},
            )
            if r.status_code != 200:
                detail = ""
                try:
                    detail = str(r.json().get("detail") or "")
                except ValueError:
                    detail = ""
                raise HTTPException(
                    r.status_code, detail or "UCP checkout completion failed."
                )
            return r.json()

    refresh_ucp = ucp_refresh_fn or _default_refresh
    complete_ucp = ucp_complete_fn or _default_complete

    def _trace(
        owner: str,
        sid: str,
        rev: int,
        stage: str,
        status: int,
        detail: str,
        extra: dict[str, Any] | None = None,
    ) -> None:
        ucp_store.append_trace(
            owner,
            sid,
            rev,
            {
                "ts": time.time(),
                "merchant_key": "RZP",
                "merchant_name": "Razorpay Test Mode",
                "operation": stage,
                "method": "PAYMENT",
                "path": f"/api/payments/razorpay/{stage}",
                "status_code": status,
                "latency_ms": 0.0,
                "correlation_id": str(uuid.uuid4()),
                "validation": detail,
                "request_headers": {},
                "response_headers": {},
                "request_body": extra or {},
                "response_body": {"status": detail},
            },
        )

    @router.get("/api/payments/config")
    async def payments_config(req: HTTP) -> JSONResponse:
        creds = credentials_status()
        return JSONResponse(
            {
                "razorpay_test_enabled": razorpay_test_enabled(),
                "razorpay_live_enabled": False,
                "credentials_configured": creds["configured"],
                "credentials_reason": creds["reason"],
                "webhook_configured": creds["webhook_configured"],
                "operator_required": _is_deployed(),
                "operator_authorized": _is_operator(req),
                "currency": "INR",
                "lab_available": not _is_deployed(),
                "disclaimer": "Test payment. No real money will be deducted. Merchant fulfillment is simulated.",
                "integration_label": "SWARM-managed Razorpay Test Mode coordinating UCP sandbox checkouts",
            },
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/api/payments/razorpay/create-order")
    async def create_razorpay_order(
        req: HTTP, body: CreateOrderRequest
    ) -> JSONResponse:
        _require_rzp_test_enabled()
        if not _is_operator(req):
            raise HTTPException(
                403,
                "Authorized demo operator token required for Razorpay Test Mode payments.",
            )
        _guard_sandbox_session(body.session_id)
        owner = req.state.owner
        rate_key = f"{owner}:{(req.headers.get('x-forwarded-for') or '').split(',')[0].strip()}"
        retry_after = _check_pay_rate(rate_key)
        if retry_after:
            return JSONResponse(
                {"detail": "Too many payment attempts. Please wait before retrying."},
                status_code=429,
                headers={"Retry-After": str(retry_after)},
            )
        # Confirm session ownership
        sandbox_store.load(owner, body.session_id)

        # Idempotency key per (owner, session, rev, digest)
        idem_key = f"{owner}:{body.session_id}:{body.rev}:{body.digest}"
        existing = payment_store.find_by_idem_key(owner, idem_key)
        if existing and existing["state"] in (
            "COMPLETED",
            "PARTIALLY_COMPLETED",
            "UCP_COMPLETING",
        ):
            raise HTTPException(
                409, "This approved basket has already been paid or is completing."
            )
        if (
            existing
            and existing.get("razorpay_order_id")
            and existing["state"]
            in (
                "PAYMENT_ORDER_CREATED",
                "PAYMENT_AUTHORIZED",
                "PAYMENT_VERIFIED",
            )
        ):
            return JSONResponse(
                {
                    "attempt": sanitize_attempt_public(existing),
                    "key_id": rzp.public_key_id(),
                    "order_id": existing["razorpay_order_id"],
                    "amount": existing["amount_paise"],
                    "currency": "INR",
                },
                headers={"Cache-Control": "no-store"},
            )

        # Step 1: Refresh authoritative UCP checkouts BEFORE creating any Razorpay order!
        refreshed = await refresh_ucp(req, body.session_id)
        valid, err_msg, quote = _validate_ucp_quote(
            refreshed, expected_rev=body.rev, expected_digest=body.digest
        )
        if not valid:
            attempt_id = "rzp_" + secrets.token_hex(10)
            rec = {
                "attempt_id": attempt_id,
                "session_id": body.session_id,
                "plan_rev": int(refreshed.get("plan_rev") or body.rev),
                "quote_digest": str(refreshed.get("current_digest") or body.digest),
                "idem_key": f"{idem_key}:chg:{secrets.token_hex(3)}",
                "correlation_id": str(uuid.uuid4()),
                "state": "REAPPROVAL_REQUIRED",
                "amount_paise": int(refreshed.get("authoritative_total") or 0),
                "currency": "INR",
                "mode": "razorpay_test",
                "failure_reason": err_msg,
                "events": [
                    {"ts": time.time(), "stage": "QUOTE_CHANGED", "detail": err_msg}
                ],
            }
            payment_store.save_attempt(owner, rec)
            _trace(owner, body.session_id, body.rev, "quote_changed", 409, err_msg)
            raise HTTPException(409, err_msg)

        # Step 2: Atomically reserve idempotency key BEFORE calling Razorpay API!
        attempt_id = "rzp_" + secrets.token_hex(10)
        pending_rec = {
            "attempt_id": attempt_id,
            "session_id": body.session_id,
            "plan_rev": quote["plan_rev"],
            "quote_digest": quote["quote_digest"],
            "idem_key": idem_key,
            "correlation_id": str(uuid.uuid4()),
            "state": "PAYMENT_PENDING",
            "amount_paise": quote["authoritative_total"],
            "currency": "INR",
            "mode": "razorpay_test",
            "merchant_ids": quote["merchant_ids"],
            "merchant_breakdown": quote["merchant_breakdown"],
            "events": [
                {
                    "ts": time.time(),
                    "stage": "PAYMENT_PENDING",
                    "detail": "Reserved idempotency lock before Razorpay order creation.",
                }
            ],
        }
        reserved, held = payment_store.reserve_idem_key(owner, idem_key, pending_rec)
        if not reserved:
            if held["state"] in (
                "COMPLETED",
                "PARTIALLY_COMPLETED",
                "UCP_COMPLETING",
            ):
                raise HTTPException(
                    409, "This approved basket has already been paid or is completing."
                )
            if held["state"] == "PAYMENT_PENDING" and not held.get("razorpay_order_id"):
                raise HTTPException(
                    409,
                    "Payment order creation is already in progress for this basket. Please wait a moment.",
                )
            return JSONResponse(
                {
                    "attempt": sanitize_attempt_public(held),
                    "key_id": rzp.public_key_id(),
                    "order_id": held["razorpay_order_id"],
                    "amount": held["amount_paise"],
                    "currency": "INR",
                },
                headers={"Cache-Control": "no-store"},
            )

        # Step 3: Create Razorpay Test Mode order from authoritative server-side total (integer paise)!
        receipt = (
            f"swarm_{body.session_id[:10]}_r{quote['plan_rev']}_{secrets.token_hex(3)}"
        )
        try:
            order = await rzp.create_order(
                amount_paise=quote["authoritative_total"],
                receipt=receipt,
                notes={
                    "swarm_session": body.session_id[:32],
                    "plan_rev": str(quote["plan_rev"]),
                    "mode": "ucp_sandbox_test",
                },
            )
        except RazorpayError as exc:
            pending_rec["state"] = "PAYMENT_FAILED"
            pending_rec["failure_reason"] = str(exc)[:240]
            _append_attempt_event(pending_rec, "PAYMENT_FAILED", str(exc)[:240])
            payment_store.save_attempt(owner, pending_rec)
            _log_safe("razorpay_order_failed", code=exc.code, status=exc.status_code)
            raise HTTPException(exc.status_code, str(exc)) from exc

        rec = pending_rec
        rec["state"] = "PAYMENT_ORDER_CREATED"
        rec["amount_paise"] = order["amount"]
        rec["razorpay_order_id"] = order["id"]
        rec["receipt"] = order["receipt"]
        _append_attempt_event(
            rec,
            "PAYMENT_ORDER_CREATED",
            f"Created Razorpay Test Mode order {order['id']} for ₹{order['amount'] / 100:,.2f}",
        )
        payment_store.save_attempt(owner, rec)
        _trace(
            owner,
            body.session_id,
            quote["plan_rev"],
            "create_order",
            200,
            f"Razorpay Test Mode order {order['id']} created ({order['amount']} paise INR)",
            {
                "order_id": order["id"],
                "amount_paise": order["amount"],
                "currency": "INR",
            },
        )
        _log_safe(
            "razorpay_order_created",
            attempt_id=attempt_id,
            amount_paise=order["amount"],
            merchants=len(quote["merchant_ids"]),
        )
        return JSONResponse(
            {
                "attempt": sanitize_attempt_public(rec),
                "key_id": rzp.public_key_id(),
                "order_id": order["id"],
                "amount": order["amount"],
                "currency": "INR",
            },
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/api/payments/razorpay/verify")
    async def verify_razorpay_payment(
        req: HTTP, body: VerifyPaymentRequest
    ) -> JSONResponse:
        _require_rzp_test_enabled()
        if not _is_operator(req):
            raise HTTPException(
                403,
                "Authorized demo operator token required for Razorpay Test Mode verification.",
            )
        owner = req.state.owner
        rec = payment_store.get_attempt(owner, body.attempt_id)
        if not rec:
            raise HTTPException(404, "Payment attempt not found.")

        sid = rec["session_id"]
        _guard_sandbox_session(sid)

        # Already completed? Safe idempotent return!
        if rec["state"] in ("COMPLETED", "PARTIALLY_COMPLETED"):
            return JSONResponse(
                {"attempt": sanitize_attempt_public(rec), "idempotent_replay": True},
                headers={"Cache-Control": "no-store"},
            )

        if body.outcome == "cancelled":
            rec["state"] = "PAYMENT_CANCELLED"
            rec["failure_reason"] = (
                "Checkout dismissed before payment completion. No UCP order placed."
            )
            _append_attempt_event(rec, "PAYMENT_CANCELLED", rec["failure_reason"])
            payment_store.save_attempt(owner, rec)
            _trace(owner, sid, rec["plan_rev"], "cancelled", 200, rec["failure_reason"])
            return JSONResponse(
                {"attempt": sanitize_attempt_public(rec)},
                headers={"Cache-Control": "no-store"},
            )

        if body.outcome == "failed":
            rec["state"] = "PAYMENT_FAILED"
            rec["failure_reason"] = (
                body.failure_reason
                or "Razorpay Test Mode payment failed. No UCP order placed."
            )[:240]
            _append_attempt_event(rec, "PAYMENT_FAILED", rec["failure_reason"])
            payment_store.save_attempt(owner, rec)
            _trace(owner, sid, rec["plan_rev"], "failed", 402, rec["failure_reason"])
            return JSONResponse(
                {"attempt": sanitize_attempt_public(rec)},
                headers={"Cache-Control": "no-store"},
            )

        stored_oid = str(rec.get("razorpay_order_id") or "")
        if not stored_oid:
            raise HTTPException(409, "No Razorpay order recorded for this attempt.")
        if body.razorpay_order_id and body.razorpay_order_id != stored_oid:
            raise HTTPException(400, "Order ID mismatch against server record.")
        pay_id = body.razorpay_payment_id or ""
        sig = body.razorpay_signature or ""

        # Step 1: HMAC signature verification strictly against server-stored `order_id`
        try:
            rzp.verify_signature(
                stored_order_id=stored_oid, payment_id=pay_id, signature=sig
            )
            # Step 2: Independent server-side payment retrieval & capture check
            verified_pay = await rzp.fetch_and_validate_payment(
                payment_id=pay_id,
                expected_order_id=stored_oid,
                expected_amount_paise=int(rec["amount_paise"]),
            )
        except RazorpayError as exc:
            if exc.code == "payment_authorized_uncaptured":
                rec["state"] = "PAYMENT_AUTHORIZED"
                rec["failure_reason"] = str(exc)
                _append_attempt_event(rec, "PAYMENT_AUTHORIZED", str(exc))
                payment_store.save_attempt(owner, rec)
            _trace(
                owner, sid, rec["plan_rev"], "verify_failed", exc.status_code, exc.code
            )
            raise HTTPException(exc.status_code, str(exc)) from exc

        # Step 3: Anti-replay atomic claim of `razorpay_payment_id`
        ok_claim, existing_aid = payment_store.claim_payment_id(
            pay_id, rec["attempt_id"], owner
        )
        if not ok_claim:
            raise HTTPException(
                409,
                f"Payment ID already consumed by another attempt ({existing_aid}).",
            )

        rec["razorpay_payment_id"] = pay_id
        rec["payment_captured"] = True
        rec["payment_method_label"] = verified_pay["method_label"]
        rec["verified_at"] = time.time()
        rec["state"] = "PAYMENT_VERIFIED"
        _append_attempt_event(
            rec,
            "PAYMENT_VERIFIED",
            f"Verified captured INR test payment {pay_id} ({rec['amount_paise']} paise via {verified_pay['method_label']}).",
        )
        payment_store.save_attempt(owner, rec)
        _trace(
            owner,
            sid,
            rec["plan_rev"],
            "verify_captured",
            200,
            f"Verified captured Razorpay test payment {pay_id} for ₹{rec['amount_paise'] / 100:,.2f}",
            {
                "order_id": stored_oid,
                "payment_id": pay_id,
                "amount_paise": rec["amount_paise"],
            },
        )

        # Step 4: Section 10 guard — re-refresh UCP merchant checkouts BEFORE completion!
        refreshed = await refresh_ucp(req, sid)
        valid, drift_msg, _ = _validate_ucp_quote(
            refreshed, expected_rev=rec["plan_rev"], expected_digest=rec["quote_digest"]
        )
        if not valid:
            rec["state"] = "RECONCILIATION_REQUIRED"
            rec["reconciliation_reason"] = (
                f"Test payment {pay_id} was captured, but merchant state changed while Checkout was open: {drift_msg} "
                "Automatic UCP completion was blocked to protect your order. No additional charge was made."
            )
            _append_attempt_event(
                rec, "RECONCILIATION_REQUIRED", rec["reconciliation_reason"]
            )
            payment_store.save_attempt(owner, rec)
            _trace(
                owner,
                sid,
                rec["plan_rev"],
                "reconciliation_required",
                409,
                rec["reconciliation_reason"],
            )
            return JSONResponse(
                {"attempt": sanitize_attempt_public(rec), "ucp_state": refreshed},
                status_code=409,
                headers={"Cache-Control": "no-store"},
            )

        # Step 5: Complete eligible UCP sandbox checkouts using existing mock_payment_handler!
        rec["state"] = "UCP_COMPLETING"
        payment_store.save_attempt(owner, rec)
        try:
            completed = await complete_ucp(
                req, sid, int(rec["plan_rev"]), str(rec["quote_digest"])
            )
        except HTTPException as exc:
            rec["state"] = "RECONCILIATION_REQUIRED"
            rec["reconciliation_reason"] = (
                f"Test payment {pay_id} was verified, but UCP completion could not finish ({exc.detail}). "
                "Review merchant checkout status before retrying."
            )
            _append_attempt_event(
                rec, "RECONCILIATION_REQUIRED", rec["reconciliation_reason"]
            )
            payment_store.save_attempt(owner, rec)
            return JSONResponse(
                {"attempt": sanitize_attempt_public(rec)},
                status_code=409,
                headers={"Cache-Control": "no-store"},
            )

        outcome = completed.get("partial_outcome") or {}
        receipts = {
            k: (c.get("order") or {}).get("id")
            for k, c in (completed.get("checkouts") or {}).items()
            if not c.get("superseded") and (c.get("order") or {}).get("id")
        }
        rec["ucp_receipts"] = receipts
        rec["ucp_outcome"] = outcome
        rec["completed_at"] = time.time()
        rec["state"] = (
            "COMPLETED" if outcome.get("state") == "complete" else "PARTIALLY_COMPLETED"
        )
        _append_attempt_event(
            rec,
            rec["state"],
            outcome.get("summary")
            or f"Completed {len(receipts)} UCP sandbox merchant checkout(s).",
        )
        payment_store.save_attempt(owner, rec)
        _trace(
            owner,
            sid,
            rec["plan_rev"],
            "ucp_completed",
            200,
            f"UCP {rec['state']}: {len(receipts)} sandbox merchant receipt(s) recorded",
            {"receipts": receipts, "outcome_state": outcome.get("state")},
        )
        return JSONResponse(
            {"attempt": sanitize_attempt_public(rec), "ucp_state": completed},
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/api/payments/razorpay/status/{attempt_id}")
    async def razorpay_status(req: HTTP, attempt_id: str) -> JSONResponse:
        rec = payment_store.get_attempt(req.state.owner, attempt_id)
        if not rec:
            raise HTTPException(404, "Payment attempt not found.")
        return JSONResponse(
            {"attempt": sanitize_attempt_public(rec)},
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/api/payments/history")
    async def payment_history(req: HTTP, session_id: str | None = None) -> JSONResponse:
        items = payment_store.list_by_owner(
            req.state.owner, session_id=session_id, limit=50
        )
        return JSONResponse(
            {"items": [sanitize_attempt_public(r) for r in items]},
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/api/payments/receipt/{attempt_id}")
    async def payment_receipt(req: HTTP, attempt_id: str) -> JSONResponse:
        rec = payment_store.get_attempt(req.state.owner, attempt_id)
        if not rec:
            raise HTTPException(404, "Receipt not found.")
        receipt_doc = {
            "label": "SWARM SANDBOX TEST RECEIPT — NO REAL MONEY OR FULFILLMENT",
            "disclosure": "SWARM-managed Razorpay Test Mode coordinating UCP sandbox checkouts.",
            **sanitize_attempt_public(rec),
        }
        return JSONResponse(
            receipt_doc,
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="swarm-test-receipt-{attempt_id}.json"',
            },
        )

    @router.post("/api/payments/razorpay/webhook")
    async def razorpay_webhook(req: HTTP) -> JSONResponse:
        raw_body = await req.body()
        sig_header = req.headers.get("X-Razorpay-Signature", "")
        try:
            rzp.verify_webhook_signature(raw_body=raw_body, signature_header=sig_header)
        except RazorpayError as exc:
            raise HTTPException(exc.status_code, str(exc)) from exc

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except ValueError as exc:
            raise HTTPException(400, "Malformed webhook JSON.") from exc

        event_id = req.headers.get("X-Razorpay-Event-Id", "").strip() or str(
            payload.get("event") or ""
        ) + ":" + str(
            (
                ((payload.get("payload") or {}).get("payment") or {}).get("entity")
                or {}
            ).get("id")
            or secrets.token_hex(6)
        )
        event_type = str(payload.get("event") or "unknown")[:64]
        is_new = payment_store.record_webhook_event(event_id, event_type)
        if not is_new:
            return JSONResponse(
                {"ok": True, "duplicate": True}, headers={"Cache-Control": "no-store"}
            )

        pay_ent = ((payload.get("payload") or {}).get("payment") or {}).get(
            "entity"
        ) or {}
        ord_ent = ((payload.get("payload") or {}).get("order") or {}).get(
            "entity"
        ) or {}
        oid = str(pay_ent.get("order_id") or ord_ent.get("id") or "")
        pid = str(pay_ent.get("id") or "")
        if oid:
            rec = payment_store.find_by_order_id(oid)
            if rec:
                if event_type in ("payment.captured", "order.paid") and rec[
                    "state"
                ] in (
                    "PAYMENT_ORDER_CREATED",
                    "PAYMENT_PENDING",
                    "PAYMENT_AUTHORIZED",
                ):
                    rec["state"] = "PAYMENT_VERIFIED"
                    rec["razorpay_payment_id"] = pid or rec.get("razorpay_payment_id")
                    _append_attempt_event(
                        rec, "WEBHOOK", f"Verified webhook event {event_type}"
                    )
                    payment_store.save_attempt(rec["owner"], rec)
                elif event_type == "payment.failed" and rec["state"] in (
                    "PAYMENT_ORDER_CREATED",
                    "PAYMENT_PENDING",
                ):
                    rec["state"] = "PAYMENT_FAILED"
                    rec["failure_reason"] = (
                        "Reported failed via verified Razorpay webhook."
                    )
                    _append_attempt_event(
                        rec, "WEBHOOK", f"Verified webhook event {event_type}"
                    )
                    payment_store.save_attempt(rec["owner"], rec)
        _log_safe("razorpay_webhook", event_type=event_type, matched_order=bool(oid))
        return JSONResponse(
            {"ok": True, "event_type": event_type},
            headers={"Cache-Control": "no-store"},
        )

    # ---- LOCAL-ONLY PROTECTED TEST HARNESS (404 when SWARM_DEPLOYED=1!) ----

    @router.get("/test/razorpay")
    async def local_lab_page() -> HTMLResponse:
        if _is_deployed():
            raise HTTPException(404, "Not found")
        return HTMLResponse(_LAB_HTML, headers={"Cache-Control": "no-store"})

    @router.get("/api/payments/razorpay/lab/diagnostics")
    async def local_lab_diagnostics() -> JSONResponse:
        if _is_deployed():
            raise HTTPException(404, "Not found")
        cs = credentials_status()
        api_ok = False
        err = ""
        if cs["configured"]:
            try:
                await rzp.check_connectivity()
                api_ok = True
            except RazorpayError as exc:
                err = str(exc)
        return JSONResponse(
            {
                "mode": "local_test_lab",
                "credentials_configured": cs["configured"],
                "credentials_reason": cs["reason"],
                "api_connected": api_ok,
                "error": err,
                "webhook_configured": cs["webhook_configured"],
            },
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/api/payments/razorpay/lab/create-order")
    async def local_lab_create_order() -> JSONResponse:
        if _is_deployed():
            raise HTTPException(404, "Not found")
        try:
            ord_res = await rzp.create_order(
                amount_paise=100,
                receipt="swarm_lab_" + secrets.token_hex(6),
                notes={"purpose": "phase1_1inr_verification"},
            )
        except RazorpayError as exc:
            raise HTTPException(exc.status_code, str(exc)) from exc
        lab_orders[ord_res["id"]] = ord_res
        return JSONResponse(
            {
                "key_id": rzp.public_key_id(),
                "order_id": ord_res["id"],
                "amount": 100,
                "currency": "INR",
            },
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/api/payments/razorpay/lab/verify")
    async def local_lab_verify(body: LabVerifyRequest) -> JSONResponse:
        if _is_deployed():
            raise HTTPException(404, "Not found")
        stored = lab_orders.get(body.order_id)
        if not stored:
            raise HTTPException(404, "Unknown test order.")
        if body.razorpay_order_id != stored["id"]:
            raise HTTPException(400, "Order ID mismatch.")
        try:
            rzp.verify_signature(
                stored_order_id=stored["id"],
                payment_id=body.razorpay_payment_id,
                signature=body.razorpay_signature,
            )
            verified = await rzp.fetch_and_validate_payment(
                payment_id=body.razorpay_payment_id,
                expected_order_id=stored["id"],
                expected_amount_paise=100,
            )
        except RazorpayError as exc:
            raise HTTPException(exc.status_code, str(exc)) from exc
        return JSONResponse(
            {
                "verified": True,
                "payment_id": verified["id"],
                "order_id": verified["order_id"],
                "amount": verified["amount"],
                "currency": "INR",
                "status": verified["status"],
                "captured": verified["captured"],
                "method_label": verified["method_label"],
            },
            headers={"Cache-Control": "no-store"},
        )

    return router

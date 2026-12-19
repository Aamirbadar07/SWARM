"""Razorpay TEST MODE ONLY API service.

Security invariants:
- Rejects `SWARM_RAZORPAY_LIVE_ENABLED=1` unconditionally.
- Rejects any key starting with `rzp_live_` or not matching `^rzp_test_[A-Za-z0-9]+$`.
- Never prints, logs, or returns `RAZORPAY_TEST_KEY_SECRET` or `RAZORPAY_TEST_WEBHOOK_SECRET`.
- Verifies checkout signatures strictly against the server-stored `order_id`.
- Independently fetches `GET /v1/payments/{id}` and requires `captured=True`, `INR`, exact amount,
  matching `order_id`, and zero refunds before allowing UCP sandbox completion.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
from typing import Any

import httpx

RAZORPAY_API_BASE = "https://api.razorpay.com/v1"
TEST_KEY_RE = re.compile(r"^rzp_test_[A-Za-z0-9]+$")
ORDER_ID_RE = re.compile(r"^order_[A-Za-z0-9]+$")
PAYMENT_ID_RE = re.compile(r"^pay_[A-Za-z0-9]+$")


class RazorpayError(RuntimeError):
    def __init__(
        self, message: str, *, code: str = "gateway_error", status_code: int = 502
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def _flag(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


def razorpay_live_blocked() -> bool:
    return _flag("SWARM_RAZORPAY_LIVE_ENABLED", "0")


def razorpay_test_enabled() -> bool:
    if razorpay_live_blocked():
        return False
    return _flag("SWARM_RAZORPAY_TEST_ENABLED", "0")


def load_test_credentials(
    key_id_override: str | None = None,
    key_secret_override: str | None = None,
) -> tuple[str, str]:
    """Load and validate a Test-Mode-only key pair. Raises RazorpayError on live or invalid keys."""
    if razorpay_live_blocked():
        raise RazorpayError(
            "Razorpay Live Mode is permanently blocked in this build.",
            code="live_mode_blocked",
            status_code=403,
        )
    key_id = (
        key_id_override
        if key_id_override is not None
        else os.getenv("RAZORPAY_TEST_KEY_ID", "")
    ).strip()
    key_secret = (
        key_secret_override
        if key_secret_override is not None
        else os.getenv("RAZORPAY_TEST_KEY_SECRET", "")
    ).strip()
    if key_id.startswith("rzp_live_"):
        raise RazorpayError(
            "Live Razorpay keys (rzp_live_*) are strictly rejected. Use Test Mode keys only.",
            code="live_key_rejected",
            status_code=403,
        )
    if not key_id or not key_secret:
        raise RazorpayError(
            "Razorpay Test Mode credentials are not configured.",
            code="credentials_missing",
            status_code=503,
        )
    if not TEST_KEY_RE.fullmatch(key_id):
        raise RazorpayError(
            "Invalid Razorpay Test Key ID format (expected rzp_test_*).",
            code="invalid_key_format",
            status_code=503,
        )
    return key_id, key_secret


def credentials_status() -> dict[str, Any]:
    """Safe, secret-free credential configuration status for UI/diagnostics."""
    if razorpay_live_blocked():
        return {
            "configured": False,
            "reason": "live_mode_blocked",
            "webhook_configured": False,
        }
    key_id = os.getenv("RAZORPAY_TEST_KEY_ID", "").strip()
    key_secret = os.getenv("RAZORPAY_TEST_KEY_SECRET", "").strip()
    wh_secret = os.getenv("RAZORPAY_TEST_WEBHOOK_SECRET", "").strip()
    if key_id.startswith("rzp_live_"):
        return {
            "configured": False,
            "reason": "live_key_rejected",
            "webhook_configured": False,
        }
    if not key_id or not key_secret:
        return {
            "configured": False,
            "reason": "credentials_missing",
            "webhook_configured": bool(wh_secret),
        }
    if not TEST_KEY_RE.fullmatch(key_id):
        return {
            "configured": False,
            "reason": "invalid_key_format",
            "webhook_configured": bool(wh_secret),
        }
    return {"configured": True, "reason": "ok", "webhook_configured": bool(wh_secret)}


class RazorpayService:
    """Async Razorpay Test Mode REST client with injectable transport for offline testing."""

    def __init__(
        self,
        *,
        key_id: str | None = None,
        key_secret: str | None = None,
        webhook_secret: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = 12.0,
    ) -> None:
        self._key_id = key_id
        self._key_secret = key_secret
        self._webhook_secret = webhook_secret
        self._transport = transport
        self._timeout_s = timeout_s

    def _creds(self) -> tuple[str, str]:
        return load_test_credentials(self._key_id, self._key_secret)

    def public_key_id(self) -> str:
        """Return ONLY the validated Test Mode Key ID (never the secret) for Checkout initialization."""
        kid, _ = self._creds()
        return kid

    async def _request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        kid, ksec = self._creds()
        url = f"{RAZORPAY_API_BASE}/{path.lstrip('/')}"
        try:
            async with httpx.AsyncClient(
                auth=(kid, ksec),
                timeout=self._timeout_s,
                trust_env=False,
                transport=self._transport,
            ) as client:
                resp = await client.request(method, url, json=payload)
        except httpx.TimeoutException as exc:
            raise RazorpayError(
                "Razorpay Test Mode API timed out. Verify status before retrying.",
                code="timeout",
                status_code=504,
            ) from exc
        except httpx.HTTPError as exc:
            raise RazorpayError(
                "Cannot reach Razorpay Test Mode API right now.",
                code="network_error",
                status_code=502,
            ) from exc

        if not resp.is_success:
            err_code = ""
            desc = ""
            try:
                err_obj = (resp.json().get("error") or {}) if resp.content else {}
                if isinstance(err_obj, dict):
                    err_code = str(err_obj.get("code") or "")[:64]
                    desc = str(err_obj.get("description") or "")[:180]
            except ValueError:
                err_code = ""
                desc = ""
            low = desc.lower()
            if (
                "whitelist" in low
                or "allowlist" in low
                or "ip " in low
                or "ip address" in low
                or resp.status_code == 403
            ):
                raise RazorpayError(
                    f"Razorpay rejected outbound IP ({err_code or resp.status_code}): {desc or 'IP not allowed'}",
                    code="ip_not_whitelisted",
                    status_code=502,
                )
            if resp.status_code == 401:
                raise RazorpayError(
                    "Razorpay authentication failed or outbound IP is not whitelisted in Test Mode Dashboard.",
                    code="auth_failed",
                    status_code=502,
                )
            detail = (
                f"Razorpay Test Mode API returned HTTP {resp.status_code} ({err_code}): {desc}"
                if desc
                else f"Razorpay Test Mode API returned HTTP {resp.status_code}."
            )
            raise RazorpayError(
                detail,
                code=f"http_{resp.status_code}",
                status_code=502,
            )
        try:
            data = resp.json()
        except ValueError as exc:
            raise RazorpayError(
                "Razorpay returned malformed JSON.",
                code="malformed_response",
                status_code=502,
            ) from exc
        if not isinstance(data, dict):
            raise RazorpayError(
                "Unexpected Razorpay response shape.",
                code="malformed_response",
                status_code=502,
            )
        return data

    async def check_connectivity(self) -> dict[str, Any]:
        """Lightweight read-only auth + IP whitelist probe (`GET /v1/orders?count=1`)."""
        await self._request("GET", "orders?count=1")
        return {"ok": True, "mode": "test"}

    async def create_order(
        self,
        *,
        amount_paise: int,
        receipt: str,
        notes: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(amount_paise, int) or amount_paise < 100:
            raise RazorpayError(
                "Order amount must be an integer of at least 100 paise (₹1).",
                code="invalid_amount",
                status_code=400,
            )
        body: dict[str, Any] = {
            "amount": amount_paise,
            "currency": "INR",
            "receipt": receipt[:40],
        }
        if notes:
            body["notes"] = {
                str(k)[:40]: str(v)[:120] for k, v in list(notes.items())[:10]
            }
        order = await self._request("POST", "orders", body)
        oid = str(order.get("id") or "")
        if (
            not ORDER_ID_RE.fullmatch(oid)
            or order.get("amount") != amount_paise
            or order.get("currency") != "INR"
            or order.get("status") != "created"
        ):
            raise RazorpayError(
                "Razorpay returned an unexpected order response.",
                code="unexpected_order",
                status_code=502,
            )
        return {
            "id": oid,
            "amount": int(order["amount"]),
            "currency": "INR",
            "status": str(order["status"]),
            "receipt": str(order.get("receipt") or receipt),
        }

    def verify_signature(
        self,
        *,
        stored_order_id: str,
        payment_id: str,
        signature: str,
    ) -> None:
        """Verify HMAC-SHA256 using the server-stored `order_id` (never trusting client order_id)."""
        _, ksec = self._creds()
        if not isinstance(payment_id, str) or not PAYMENT_ID_RE.fullmatch(payment_id):
            raise RazorpayError(
                "Invalid Razorpay payment ID format.",
                code="invalid_payment_id",
                status_code=400,
            )
        if not isinstance(stored_order_id, str) or not ORDER_ID_RE.fullmatch(
            stored_order_id
        ):
            raise RazorpayError(
                "Invalid stored order ID.", code="invalid_order_id", status_code=409
            )
        if not isinstance(signature, str) or not signature or not signature.isascii():
            raise RazorpayError(
                "Missing or invalid payment signature.",
                code="invalid_signature",
                status_code=400,
            )
        expected = hmac.new(
            ksec.encode(),
            f"{stored_order_id}|{payment_id}".encode(),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise RazorpayError(
                "Razorpay payment signature verification failed.",
                code="signature_mismatch",
                status_code=400,
            )

    async def fetch_and_validate_payment(
        self,
        *,
        payment_id: str,
        expected_order_id: str,
        expected_amount_paise: int,
    ) -> dict[str, Any]:
        """Independently fetch the payment from Razorpay API and verify all authoritative invariants."""
        if not PAYMENT_ID_RE.fullmatch(payment_id):
            raise RazorpayError(
                "Invalid Razorpay payment ID.",
                code="invalid_payment_id",
                status_code=400,
            )
        pay = await self._request("GET", f"payments/{payment_id}")
        if pay.get("id") != payment_id:
            raise RazorpayError(
                "Payment ID mismatch.", code="payment_mismatch", status_code=409
            )
        if pay.get("order_id") != expected_order_id:
            raise RazorpayError(
                "Payment does not belong to this order.",
                code="order_mismatch",
                status_code=409,
            )
        if pay.get("currency") != "INR":
            raise RazorpayError(
                "Payment currency is not INR.",
                code="currency_mismatch",
                status_code=409,
            )
        if pay.get("amount") != expected_amount_paise:
            raise RazorpayError(
                "Payment amount does not match approved quote.",
                code="amount_mismatch",
                status_code=409,
            )
        if pay.get("amount_refunded"):
            raise RazorpayError(
                "Payment has been refunded.", code="payment_refunded", status_code=409
            )

        status = str(pay.get("status") or "")
        captured = bool(pay.get("captured"))
        if status == "authorized" and not captured:
            raise RazorpayError(
                "Payment is authorized and awaiting capture. Check Razorpay Test Mode auto-capture settings.",
                code="payment_authorized_uncaptured",
                status_code=409,
            )
        if status != "captured" or not captured:
            raise RazorpayError(
                f"Payment is not captured (status: {status or 'unknown'}).",
                code="payment_not_captured",
                status_code=409,
            )
        method = str(pay.get("method") or "test_instrument")[:32]
        return {
            "id": payment_id,
            "order_id": expected_order_id,
            "amount": int(pay["amount"]),
            "currency": "INR",
            "status": "captured",
            "captured": True,
            "method_label": method,
        }

    def verify_webhook_signature(
        self, *, raw_body: bytes, signature_header: str
    ) -> None:
        wh_secret = (
            self._webhook_secret
            if self._webhook_secret is not None
            else os.getenv("RAZORPAY_TEST_WEBHOOK_SECRET", "")
        ).strip()
        if not wh_secret:
            raise RazorpayError(
                "Webhook secret is not configured.",
                code="webhook_unconfigured",
                status_code=503,
            )
        if not signature_header or not signature_header.isascii():
            raise RazorpayError(
                "Missing webhook signature.",
                code="invalid_webhook_signature",
                status_code=400,
            )
        expected = hmac.new(
            wh_secret.encode("utf-8"), raw_body, hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(expected, signature_header.strip()):
            raise RazorpayError(
                "Invalid webhook signature.",
                code="invalid_webhook_signature",
                status_code=400,
            )

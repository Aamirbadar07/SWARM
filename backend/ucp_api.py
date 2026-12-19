"""Feature-gated FastAPI router for SWARM UCP 2026-08-25 Multi-Merchant Checkout & Inspector.

- Strictly additive and default OFF (`SWARM_UCP_ENABLED=0`, `SWARM_UCP_INSPECTOR=0`).
- Preserves legacy `GET /api/plans/{id}/ucp/{merchant}` (2026-01-23) untouched.
- Strictly isolated from live MCP (`cmp_*` IDs rejected unconditionally).
- Never auto-approves on the user's behalf; never substitutes legacy checkout on UCP failure.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import secrets
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi import Request as HTTP
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from backend.engine import Request as QuoteRequest
from backend.engine import quote as compute_quote
from backend.ucp_client import UcpPlatformClient
from backend.ucp_protocol import (
    CAP_FULFILLMENT,
    MOCK_PAYMENT_HANDLER_ID,
    UCP_RELEASE_VERSION,
    UCP_SDK_VERSION,
    NegotiationOutcome,
    pinned_manifest_2026_08_25,
)
from backend.ucp_signing import (
    SigningIdentity,
    redact_trace_payload,
    validate_deployed_https_origin,
)
from merchants.catalog import BOOKS

IST = timezone(timedelta(hours=5, minutes=30), "IST")
REPO_ROOT = Path(__file__).resolve().parents[1]
SHARED_EVIDENCE_PATH = REPO_ROOT / "shared" / "ucp_verification_evidence.json"
DOCS_EVIDENCE_PATH = REPO_ROOT / "docs" / "ucp_verification_evidence.json"
EVIDENCE_PATH = SHARED_EVIDENCE_PATH

DEFAULT_MERCHANT_ORIGINS = {
    "A": "http://127.0.0.1:8801",
    "B": "http://127.0.0.1:8802",
    "C": "http://127.0.0.1:8803",
}


def _flag(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


def _is_deployed() -> bool:
    return os.getenv("SWARM_DEPLOYED", "0").strip() == "1"


def _session_scope(owner: str, sid: str) -> str:
    return hashlib.sha256(f"{owner}:{sid}".encode()).hexdigest()[:32]


def ucp_enabled() -> bool:
    return _flag("SWARM_UCP_ENABLED", "0")


def ucp_inspector_enabled() -> bool:
    return ucp_enabled() and _flag("SWARM_UCP_INSPECTOR", "0")


def configured_merchant_origins() -> dict[str, str]:
    """Resolve and validate merchant origins (strict HTTPS & no conflict in deployed mode)."""
    deployed = _is_deployed()
    raw_map = os.getenv("SWARM_UCP_MERCHANTS", "").strip()
    env_singles = {
        k: os.getenv(env_name, "").strip().rstrip("/")
        for k, env_name in (
            ("A", "SWARM_UCP_MERCHANT_A_URL"),
            ("B", "SWARM_UCP_MERCHANT_B_URL"),
            ("C", "SWARM_UCP_MERCHANT_C_URL"),
        )
        if os.getenv(env_name, "").strip()
    }
    parsed_map: dict[str, str] | None = None
    if raw_map:
        try:
            loaded = json.loads(raw_map)
        except ValueError as exc:
            if deployed:
                raise ValueError(
                    "SWARM_UCP_MERCHANTS must be valid JSON object"
                ) from exc
            loaded = None
        if isinstance(loaded, dict):
            parsed_map = {str(k): str(v).rstrip("/") for k, v in loaded.items() if v}
        elif deployed:
            raise ValueError("SWARM_UCP_MERCHANTS must be a JSON object")

    if deployed and parsed_map is not None and env_singles:
        for k, single_url in env_singles.items():
            if parsed_map.get(k) != single_url:
                raise ValueError(
                    f"Conflicting UCP merchant URL for {k} between SWARM_UCP_MERCHANTS and SWARM_UCP_MERCHANT_{k}_URL"
                )

    if parsed_map is not None:
        out = parsed_map
    elif deployed:
        out = dict(env_singles)
    else:
        out = dict(DEFAULT_MERCHANT_ORIGINS)
        out.update(env_singles)

    if deployed and ucp_enabled():
        if set(out.keys()) != {"A", "B", "C"}:
            raise ValueError(
                "Deployed UCP mode requires exactly merchant origins A, B, and C"
            )
        validated: dict[str, str] = {}
        seen_urls: set[str] = set()
        for k in ("A", "B", "C"):
            norm = validate_deployed_https_origin(
                out[k], label=f"SWARM_UCP_MERCHANT_{k}_URL"
            )
            if norm in seen_urls:
                raise ValueError(
                    f"Duplicate deployed UCP merchant origin '{norm}' is forbidden"
                )
            seen_urls.add(norm)
            validated[k] = norm
        return validated
    return out


def validate_deployed_ucp_config() -> tuple[str, dict[str, str]]:
    """Fail-fast validation for deployed Cloud Run UCP platform configuration."""
    plat_origin = validate_deployed_https_origin(
        os.getenv("SWARM_UCP_PLATFORM_ORIGIN", ""), label="SWARM_UCP_PLATFORM_ORIGIN"
    )
    app_origins_raw = os.getenv("APP_ORIGIN", "").strip()
    if app_origins_raw:
        allowed_app = {
            o.strip().rstrip("/").lower()
            for o in app_origins_raw.split(",")
            if o.strip()
        }
        if plat_origin.lower() not in allowed_app:
            raise ValueError(
                f"SWARM_UCP_PLATFORM_ORIGIN '{plat_origin}' must be listed in APP_ORIGIN"
            )
    merchants = configured_merchant_origins()
    if plat_origin in set(merchants.values()):
        raise ValueError(
            "SWARM_UCP_PLATFORM_ORIGIN must be distinct from merchant origins"
        )
    if not os.getenv("SWARM_UCP_SIGNING_KEY_PEM", "").strip():
        raise ValueError(
            "SWARM_UCP_SIGNING_KEY_PEM is required when SWARM_DEPLOYED=1 and SWARM_UCP_ENABLED=1"
        )
    return plat_origin, merchants


def _require_ucp_enabled() -> None:
    if not ucp_enabled():
        raise HTTPException(404, "UCP sandbox checkout is disabled.")


def _require_inspector_enabled() -> None:
    if not ucp_inspector_enabled():
        raise HTTPException(404, "UCP inspector is disabled.")


def _guard_not_live_compare(sid: str) -> None:
    if sid.startswith(("cmp_", "cat_", "shopify_", "sample_")):
        raise HTTPException(
            400,
            "Catalog, sample, and live comparison sessions are strictly read-only and blocked from UCP checkout.",
        )


def _merchant_name(key: str) -> str:
    return BOOKS[key][0] if key in BOOKS else f"Merchant {key}"


def _extract_total_by_type(totals: list[dict[str, Any]], kind: str) -> int:
    return sum(
        int(t.get("amount", 0))
        for t in (totals or [])
        if isinstance(t, dict) and t.get("type") == kind
    )


def _approval_digest(
    *,
    owner: str,
    plan_rev: int,
    checkouts: dict[str, dict[str, Any]],
) -> str:
    canonical_items = []
    for k in sorted(checkouts.keys()):
        c = checkouts[k]
        if c.get("superseded") or c.get("status") == "canceled":
            continue
        canonical_items.append(
            {
                "merchant": k,
                "checkout_id": c.get("checkout_id"),
                "currency": c.get("currency"),
                "subtotal": c.get("subtotal"),
                "fulfillment_fee": c.get("fulfillment_fee"),
                "total": c.get("total"),
                "expires_at": c.get("expires_at"),
                "lines": [
                    {
                        "sku": (li.get("item") or {}).get("id"),
                        "qty": li.get("quantity"),
                        "price": (li.get("item") or {}).get("price"),
                    }
                    for li in (c.get("line_items") or [])
                ],
            }
        )
    raw = json.dumps(
        {"owner": owner, "plan_rev": plan_rev, "checkouts": canonical_items},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _earliest_expiry(checkouts: dict[str, dict[str, Any]]) -> str | None:
    exps = [
        str(c["expires_at"])
        for c in checkouts.values()
        if not c.get("superseded")
        and c.get("status") != "canceled"
        and c.get("expires_at")
    ]
    return min(exps) if exps else None


def _is_expired(iso_ts: str | None) -> bool:
    if not iso_ts:
        return False
    try:
        dt = datetime.fromisoformat(iso_ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IST)
        return dt <= datetime.now(IST)
    except ValueError:
        return True


def _default_sandbox_buyer() -> dict[str, Any]:
    return {
        "full_name": "SWARM Sandbox Buyer",
        "email": "sandbox-buyer@swarm.local.test",
    }


def _default_sandbox_destination() -> dict[str, Any]:
    return {
        "id": "dest_swarm_sandbox",
        "type": "shipping_address",
        "street_address": "100 Sandbox Plaza",
        "address_locality": "Bengaluru",
        "address_region": "KA",
        "postal_code": "560001",
        "address_country": "IN",
    }


def _reconcile_merchant_checkout(
    *,
    merchant_key: str,
    plan_lines: list[dict[str, Any]],
    expected_fee: int,
    wire: dict[str, Any],
) -> tuple[bool, str]:
    subtotal = _extract_total_by_type(wire.get("totals") or [], "subtotal")
    fulfillment = _extract_total_by_type(wire.get("totals") or [], "fulfillment")
    total = _extract_total_by_type(wire.get("totals") or [], "total")
    expected_sub = sum(int(ln["price"]) * int(ln["qty"]) for ln in plan_lines)
    if subtotal + fulfillment != total:
        return (
            False,
            f"Merchant {merchant_key} totals inconsistent ({subtotal}+{fulfillment}!={total}).",
        )
    # Verify returned SKUs and quantities match plan lines
    want_map = {ln["sku"]: int(ln["qty"]) for ln in plan_lines}
    got_map = {
        (li.get("item") or {}).get("id"): int(li.get("quantity", 0))
        for li in (wire.get("line_items") or [])
    }
    if want_map != got_map:
        return False, f"Merchant {merchant_key} line items differ from SWARM plan."
    notes = []
    if subtotal != expected_sub:
        notes.append(
            f"Authoritative subtotal changed ({expected_sub} -> {subtotal} paise)"
        )
    if fulfillment != expected_fee:
        notes.append(
            f"Authoritative delivery fee changed ({expected_fee} -> {fulfillment} paise)"
        )
    if wire.get("status") != "ready_for_complete":
        notes.append(
            f"Checkout status is '{wire.get('status')}' (not ready_for_complete)"
        )
    if notes:
        return False, "; ".join(notes)
    return (
        True,
        "Authoritative items, single delivery fee, and total reconciled with plan.",
    )


def _plan_bound_signature(books: dict[str, Any], plan: dict[str, Any] | None) -> str:
    """Canonical digest of every approval-bound fact (including equal-total changes)."""
    if not plan:
        return "NONE"
    used = sorted(plan.get("used") or [])
    lines = sorted(
        [
            (
                ln.get("merchant"),
                ln.get("category"),
                ln.get("sku"),
                ln.get("name"),
                int(ln.get("price", 0)),
                int(ln.get("qty", 0)),
            )
            for ln in (plan.get("lines") or [])
        ]
    )
    merchants = []
    for k in used:
        b = books.get(k) or {}
        merchants.append((k, bool(b.get("online", True)), b.get("eta"), b.get("fee")))
    payload = {
        "total": plan.get("total"),
        "fees": plan.get("fees"),
        "over": plan.get("over"),
        "eta": plan.get("eta"),
        "used": used,
        "lines": lines,
        "merchants": merchants,
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True).encode("utf-8")
    ).hexdigest()


class DiscoverBody(BaseModel):
    force_refresh: bool = False


class PrepareBody(BaseModel):
    rev: int = Field(ge=1)
    buyer: dict[str, Any] | None = None
    destination: dict[str, Any] | None = None


class ApproveUcpBody(BaseModel):
    rev: int = Field(ge=1)
    digest: str = Field(min_length=16, max_length=128)


class CompleteUcpBody(BaseModel):
    rev: int = Field(ge=1)
    digest: str = Field(min_length=16, max_length=128)
    payment_token: str = Field(default="success_token", max_length=64)
    merchants: list[str] | None = None


def create_ucp_router(
    *,
    ucp_store,
    sandbox_store,
    identity: SigningIdentity | None = None,
    ca_bundle: str | bool = True,
    payment_store=None,
    internal_complete_token: str = "",
    operator_auth_fn: Callable[[str | None], bool] | None = None,
) -> tuple[APIRouter, SigningIdentity]:
    router = APIRouter()
    signing_id = (
        identity
        if identity is not None
        else SigningIdentity.from_env(
            "SWARM_UCP_SIGNING_KEY_PEM",
            required=(_is_deployed() and ucp_enabled()),
        )
    )

    def _client_for(req: HTTP) -> UcpPlatformClient:
        deployed = _is_deployed()
        if deployed:
            platform_origin = validate_deployed_https_origin(
                os.getenv("SWARM_UCP_PLATFORM_ORIGIN", ""),
                label="SWARM_UCP_PLATFORM_ORIGIN",
            )
            return UcpPlatformClient(
                platform_origin=platform_origin,
                identity=signing_id,
                ca_bundle=True,
                allow_loopback_http=False,
                timeout_s=25.0,
                use_cloud_run_iam_auth=True,
            )
        platform_origin = os.getenv("SWARM_UCP_PLATFORM_ORIGIN", "").strip()
        if not platform_origin:
            platform_origin = str(req.base_url).rstrip("/")
        eff_ca = os.getenv("SWARM_UCP_CA_BUNDLE", "").strip() or ca_bundle
        return UcpPlatformClient(
            platform_origin=platform_origin,
            identity=signing_id,
            ca_bundle=eff_ca,
            allow_loopback_http=True,
        )

    def _allowed_origins(origins_map: dict[str, str]) -> set[str]:
        return set(origins_map.values())

    def _refresh_approval_validity(doc: dict[str, Any], sandbox_rev: int) -> None:
        appr = doc.get("approval")
        if not appr:
            return
        if int(appr.get("rev", -1)) != int(sandbox_rev):
            appr["valid"] = False
            appr["invalid_reason"] = (
                f"Plan moved from Rev {appr.get('rev')} to Rev {sandbox_rev}; fresh approval required."
            )
            return
        if _is_expired(appr.get("expires_at")):
            appr["valid"] = False
            appr["invalid_reason"] = (
                "One or more merchant checkout sessions expired; prepare and approve again."
            )
            return
        cur_digest = _approval_digest(
            owner=appr.get("owner", ""),
            plan_rev=sandbox_rev,
            checkouts=doc.get("checkouts") or {},
        )
        if cur_digest != appr.get("digest"):
            appr["valid"] = False
            appr["invalid_reason"] = (
                "Merchant checkout amounts, IDs, or items changed; fresh approval required."
            )
            return
        appr["valid"] = True
        appr["invalid_reason"] = ""

    def _public_ucp_view(
        doc: dict[str, Any], owner: str, sandbox_doc: dict[str, Any]
    ) -> dict[str, Any]:
        _refresh_approval_validity(doc, int(sandbox_doc["rev"]))
        checkouts = doc.get("checkouts") or {}
        active = {
            k: c
            for k, c in checkouts.items()
            if not c.get("superseded") and c.get("status") != "canceled"
        }
        auth_total = sum(int(c.get("total", 0)) for c in active.values())
        auth_sub = sum(int(c.get("subtotal", 0)) for c in active.values())
        auth_fee = sum(int(c.get("fulfillment_fee", 0)) for c in active.values())
        current_digest = (
            _approval_digest(
                owner=owner,
                plan_rev=int(sandbox_doc["rev"]),
                checkouts=checkouts,
            )
            if active
            else ""
        )
        appr = doc.get("approval")
        appr_public = (
            {k: v for k, v in appr.items() if k != "owner"}
            if isinstance(appr, dict)
            else None
        )
        return {
            "session_id": doc["session_id"],
            "plan_rev": doc.get("plan_rev", 0),
            "sandbox_rev": int(sandbox_doc["rev"]),
            "ucp_version": UCP_RELEASE_VERSION,
            "discovery": doc.get("discovery") or {},
            "checkouts": checkouts,
            "history": doc.get("history") or [],
            "authoritative_subtotal": auth_sub,
            "authoritative_fulfillment": auth_fee,
            "authoritative_total": auth_total,
            "current_digest": current_digest,
            "earliest_expires_at": _earliest_expiry(checkouts),
            "approval": appr_public,
            "partial_outcome": doc.get("partial_outcome") or {"state": "none"},
            "updated": doc.get("updated"),
        }

    # ---- Public Platform Profile & Handler Metadata ----

    @router.get("/.well-known/ucp")
    async def platform_profile(req: HTTP):
        _require_ucp_enabled()
        client = _client_for(req)
        return JSONResponse(
            client.platform_profile(),
            headers={"Cache-Control": "public, max-age=300"},
        )

    @router.get("/api/ucp/specs/mock-payment-handler", response_class=HTMLResponse)
    def platform_mock_handler_spec():
        return (
            "<!doctype html><html><body><h1>SWARM Platform Mock Payment Handler</h1>"
            "<p>Sandbox test payment handler client capability. Uses test tokens only.</p></body></html>"
        )

    @router.get("/api/ucp/schemas/mock-payment-handler.json")
    def platform_mock_handler_schema():
        return {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "title": "SWARM Sandbox Payment Handler",
            "type": "object",
            "properties": {
                "environment": {"type": "string", "const": "sandbox_test_only"}
            },
        }

    @router.get("/api/ucp/config")
    def ucp_config(req: HTTP):
        enabled = ucp_enabled()
        origins = configured_merchant_origins() if enabled else {}
        plat_url = None
        if enabled:
            plat_base = (
                validate_deployed_https_origin(
                    os.getenv("SWARM_UCP_PLATFORM_ORIGIN", ""),
                    label="SWARM_UCP_PLATFORM_ORIGIN",
                )
                if _is_deployed()
                else (
                    os.getenv("SWARM_UCP_PLATFORM_ORIGIN", "").strip().rstrip("/")
                    or str(req.base_url).rstrip("/")
                )
            )
            plat_url = f"{plat_base}/.well-known/ucp"
        return {
            "enabled": enabled,
            "inspector_enabled": ucp_inspector_enabled(),
            "ucp_version": UCP_RELEASE_VERSION,
            "ucp_sdk_version": UCP_SDK_VERSION,
            "platform_profile_url": plat_url,
            "merchants": [
                {"key": k, "name": _merchant_name(k), "origin": v}
                for k, v in sorted(origins.items())
            ]
            if enabled
            else [],
            "pinned_schema_count": pinned_manifest_2026_08_25().get(
                "artifact_count", 0
            ),
        }

    @router.get("/api/ucp/verification")
    def ucp_verification():
        _require_ucp_enabled()
        ev_path = (
            SHARED_EVIDENCE_PATH
            if SHARED_EVIDENCE_PATH.exists()
            else (DOCS_EVIDENCE_PATH if not _is_deployed() else SHARED_EVIDENCE_PATH)
        )
        if not ev_path.exists():
            return {
                "available": False,
                "stale": True,
                "ucp_version": UCP_RELEASE_VERSION,
                "ucp_sdk_version": UCP_SDK_VERSION,
                "message": "No conformance or interoperability verification run has been recorded yet.",
                "runs": [],
            }
        try:
            data = json.loads(ev_path.read_text(encoding="utf-8"))
            data["available"] = True
            return data
        except (OSError, ValueError):
            return {
                "available": False,
                "stale": True,
                "message": "Verification evidence is unavailable.",
                "runs": [],
            }

    @router.get("/api/ucp/sessions/{sid}")
    def get_ucp_session(req: HTTP, sid: str):
        _require_ucp_enabled()
        _guard_not_live_compare(sid)
        owner = req.state.owner
        sandbox_doc = sandbox_store.load(owner, sid)
        ucp_doc = ucp_store.load_state(owner, sid)
        return _public_ucp_view(ucp_doc, owner, sandbox_doc)

    @router.post("/api/ucp/sessions/{sid}/discover")
    async def discover_ucp_merchants(
        req: HTTP, sid: str, body: DiscoverBody | None = None
    ):
        _require_ucp_enabled()
        _guard_not_live_compare(sid)
        owner = req.state.owner
        sandbox_doc = sandbox_store.load(owner, sid)
        ucp_doc = ucp_store.load_state(owner, sid)
        origins = configured_merchant_origins()
        allowed = _allowed_origins(origins)
        client = _client_for(req)
        force = bool(body.force_refresh) if body else False

        tasks = [
            client.discover_merchant(
                merchant_key=k,
                merchant_name=_merchant_name(k),
                origin=url,
                allowed_origins=allowed,
                plan_rev=int(sandbox_doc["rev"]),
                force_refresh=force,
            )
            for k, url in sorted(origins.items())
        ]
        results = await asyncio.gather(*tasks)

        discovery_map: dict[str, Any] = {}
        compatible_keys: set[str] = set()
        for outcome, trace in results:
            discovery_map[outcome.merchant_key] = outcome.model_dump()
            ucp_store.append_trace(owner, sid, int(sandbox_doc["rev"]), trace)
            if outcome.compatible:
                compatible_keys.add(outcome.merchant_key)

        # Fetch explicit sandbox /catalog ONLY for compatible merchants (discovery != catalog)
        scope = _session_scope(owner, sid)
        catalog_updates: dict[str, dict[str, Any]] = {}
        for k in sorted(compatible_keys):
            cat = await client.fetch_sandbox_catalog(
                origin=origins[k], allowed_origins=allowed, session_scope=scope
            )
            if isinstance(cat, dict) and isinstance(cat.get("items"), dict):
                catalog_updates[k] = cat

        # Replan sandbox session strictly over compatible UCP merchants if any merchant was excluded
        # or if authoritative catalog prices/stock changed.
        replan_note = ""
        excluded_names = [
            discovery_map[k]["merchant_name"]
            for k in sorted(discovery_map.keys())
            if k not in compatible_keys
        ]
        if sandbox_doc.get("inputs"):

            def _apply_discovery(d: dict[str, Any]):
                from backend.main import (
                    _merchant_effective_snapshot,
                    apply_scenario_overrides,
                    eligible,
                )
                from backend.main import digest as plan_digest
                from backend.main import event as add_event

                prev_books = copy.deepcopy(d["books"])
                base_books = copy.deepcopy(d.get("base_books") or d["books"])
                overrides = copy.deepcopy(d.get("scenario_overrides") or {})

                for k, book in base_books.items():
                    if k in compatible_keys:
                        book["online"] = True
                        if k in catalog_updates:
                            cat = catalog_updates[k]
                            for c_key in ("snack", "beverage", "dessert"):
                                if c_key in cat["items"] and c_key in book["items"]:
                                    for field in ("price", "stock", "sku", "name"):
                                        book["items"][c_key][field] = cat["items"][
                                            c_key
                                        ].get(field)
                            for field in ("fee", "eta"):
                                if field in cat:
                                    book[field] = cat[field]
                    else:
                        book["online"] = False

                effective = apply_scenario_overrides(base_books, overrides)
                # Incompatible UCP merchants stay excluded even if a scenario override existed.
                for k, book in effective.items():
                    if k not in compatible_keys:
                        book["online"] = False
                    prev = prev_books.get(k)
                    if not prev:
                        continue
                    if _merchant_effective_snapshot(
                        book
                    ) == _merchant_effective_snapshot(prev):
                        book["version"] = int(prev.get("version", 1))
                    else:
                        book["version"] = (
                            max(
                                int(prev.get("version", 1)),
                                int(book.get("version", 1)),
                            )
                            + 1
                        )

                effective_changed = any(
                    _merchant_effective_snapshot(effective[k])
                    != _merchant_effective_snapshot(prev_books[k])
                    for k in effective
                    if k in prev_books
                ) or set(effective.keys()) != set(prev_books.keys())

                d["base_books"] = base_books
                d["scenario_overrides"] = overrides
                d["books"] = effective

                if effective_changed or excluded_names or d.get("plan") is None:
                    prev_plan = d.get("plan")
                    prev_sig = _plan_bound_signature(prev_books, prev_plan)
                    try:
                        q_req = QuoteRequest.model_validate(d["inputs"])
                        eligible_books = {
                            k: b
                            for k, b in effective.items()
                            if eligible(b, int(d.get("minute", 720)), q_req.deadline)
                        }
                        new_plan = compute_quote(q_req, eligible_books)
                        new_sig = _plan_bound_signature(effective, new_plan)
                        if new_sig != prev_sig or prev_plan is None:
                            d["rev"] = int(d["rev"]) + 1
                            new_plan["expires"] = int(d.get("minute", 720)) + 10
                            new_plan["digest"] = plan_digest(d, new_plan)
                            d["plan"] = new_plan
                            d["approved"] = None
                            d["status"] = (
                                "infeasible"
                                if new_plan["over"]
                                else "awaiting approval"
                            )
                            d["error"] = ""
                            add_event(
                                d,
                                "UCP Discovery",
                                (
                                    f"Replanned across {len(compatible_keys)} compatible UCP merchant(s); "
                                    f"excluded: {', '.join(excluded_names) or 'none'}."
                                ),
                            )
                        elif effective_changed and not d.get("approved"):
                            prev_plan["digest"] = plan_digest(d, prev_plan)
                            d["plan"] = prev_plan
                    except ValueError as exc:
                        d["rev"] = int(d["rev"]) + 1
                        d["plan"] = None
                        d["approved"] = None
                        d["status"] = "infeasible"
                        d["error"] = (
                            f"Cannot satisfy brief using compatible UCP merchants "
                            f"({len(compatible_keys)} eligible; excluded {', '.join(excluded_names)}): {exc}"
                        )
                return d

            sandbox_doc = sandbox_store.mutate(owner, sid, _apply_discovery)
            if excluded_names:
                replan_note = (
                    f"Reduced coverage: excluded {', '.join(excluded_names)} after UCP negotiation. "
                    f"Replanned using {len(compatible_keys)} compatible merchant(s)."
                )
            else:
                replan_note = f"All {len(compatible_keys)} UCP sandbox merchants discovered and negotiated on UCP {UCP_RELEASE_VERSION}."

        ucp_doc["discovery"] = discovery_map
        if ucp_doc.get("approval") and int(ucp_doc["approval"].get("rev", -1)) != int(
            sandbox_doc["rev"]
        ):
            ucp_doc["approval"] = None
        ucp_store.save_state(owner, sid, ucp_doc)
        return {
            "ucp": _public_ucp_view(ucp_doc, owner, sandbox_doc),
            "sandbox_session": sandbox_doc,
            "replan_note": replan_note,
        }

    @router.post("/api/ucp/sessions/{sid}/prepare")
    async def prepare_ucp_checkouts(req: HTTP, sid: str, body: PrepareBody):
        _require_ucp_enabled()
        _guard_not_live_compare(sid)
        owner = req.state.owner
        sandbox_doc = sandbox_store.load(owner, sid)
        if int(sandbox_doc["rev"]) != int(body.rev):
            raise HTTPException(
                409,
                f"Plan revision changed (client rev {body.rev}, current rev {sandbox_doc['rev']}). Refresh before preparing checkouts.",
            )
        plan = sandbox_doc.get("plan")
        if not plan or not plan.get("lines"):
            raise HTTPException(
                400, "No eligible SWARM plan exists to prepare UCP checkouts."
            )

        ucp_doc = ucp_store.load_state(owner, sid)
        origins = configured_merchant_origins()
        allowed = _allowed_origins(origins)
        client = _client_for(req)

        # Auto-discover if discovery has not run yet
        if not ucp_doc.get("discovery"):
            disc_tasks = [
                client.discover_merchant(
                    merchant_key=k,
                    merchant_name=_merchant_name(k),
                    origin=url,
                    allowed_origins=allowed,
                    plan_rev=int(sandbox_doc["rev"]),
                )
                for k, url in sorted(origins.items())
            ]
            disc_results = await asyncio.gather(*disc_tasks)
            ucp_doc["discovery"] = {}
            for outcome, trace in disc_results:
                ucp_doc["discovery"][outcome.merchant_key] = outcome.model_dump()
                ucp_store.append_trace(owner, sid, int(sandbox_doc["rev"]), trace)

        # Group plan lines by merchant
        lines_by_merchant: dict[str, list[dict[str, Any]]] = {}
        for ln in plan["lines"]:
            lines_by_merchant.setdefault(ln["merchant"], []).append(ln)

        existing_checkouts: dict[str, dict[str, Any]] = dict(
            ucp_doc.get("checkouts") or {}
        )
        history: list[dict[str, Any]] = list(ucp_doc.get("history") or [])
        buyer = body.buyer or _default_sandbox_buyer()
        destination = body.destination or _default_sandbox_destination()

        # 1. Cancel any previously active merchant checkouts that were REMOVED by replan (e.g. Cocoa Corner after Before 3 PM!)
        scope = _session_scope(owner, sid)
        for old_k in list(existing_checkouts.keys()):
            old_rec = existing_checkouts[old_k]
            if old_k in lines_by_merchant:
                continue
            if old_rec.get("status") in ("completed", "canceled") or old_rec.get(
                "superseded"
            ):
                continue
            disc_raw = ucp_doc["discovery"].get(old_k)
            if disc_raw and disc_raw.get("compatible"):
                outcome = NegotiationOutcome.model_validate(disc_raw)
                cancel_key = (old_rec.get("idempotency_keys") or {}).get(
                    "cancel"
                ) or str(uuid.uuid4())
                st, resp_json, trace = await client.cancel_checkout(
                    outcome=outcome,
                    checkout_id=old_rec["checkout_id"],
                    idempotency_key=cancel_key,
                    allowed_origins=allowed,
                    plan_rev=int(sandbox_doc["rev"]),
                    session_scope=scope,
                )
                ucp_store.append_trace(owner, sid, int(sandbox_doc["rev"]), trace)
                old_rec["superseded"] = True
                old_rec["status"] = (
                    resp_json.get("status", "canceled")
                    if isinstance(resp_json, dict) and st == 200
                    else "canceled_unconfirmed"
                )
                old_rec["reconciliation_note"] = (
                    f"Removed by plan Rev {sandbox_doc['rev']}; canceled superseded checkout {old_rec['checkout_id']}."
                )
                old_rec.setdefault("idempotency_keys", {})["cancel"] = cancel_key
                history.append(
                    {
                        "action": "cancel_superseded",
                        "merchant_key": old_k,
                        "checkout_id": old_rec["checkout_id"],
                        "plan_rev": int(sandbox_doc["rev"]),
                        "status": old_rec["status"],
                    }
                )

        # 2. Create OR Update (PUT full replacement!) checkouts for every merchant in the active plan
        updated_checkouts = dict(existing_checkouts)
        for k in sorted(lines_by_merchant.keys()):
            disc_raw = ucp_doc["discovery"].get(k)
            if not disc_raw or not disc_raw.get("compatible"):
                raise HTTPException(
                    409,
                    f"Merchant {k} ({_merchant_name(k)}) is not UCP-compatible; run Discovery to replan without it.",
                )
            outcome = NegotiationOutcome.model_validate(disc_raw)
            m_lines = lines_by_merchant[k]
            expected_fee = int(sandbox_doc["books"][k]["fee"])

            prev_rec = existing_checkouts.get(k)
            can_update_in_place = (
                prev_rec is not None
                and not prev_rec.get("superseded")
                and prev_rec.get("status")
                not in ("completed", "canceled", "canceled_unconfirmed")
                and bool(prev_rec.get("checkout_id"))
            )

            if can_update_in_place:
                assert prev_rec is not None
                cid = prev_rec["checkout_id"]
                li_payload = [
                    {
                        "id": f"li_{idx + 1}_{ln['sku']}",
                        "item": {"id": ln["sku"]},
                        "quantity": int(ln["qty"]),
                    }
                    for idx, ln in enumerate(m_lines)
                ]
                update_payload: dict[str, Any] = {
                    "line_items": li_payload,
                    "buyer": buyer,
                }
                if CAP_FULFILLMENT in outcome.agreed_extensions:
                    li_ids = [li["id"] for li in li_payload]
                    update_payload["fulfillment"] = {
                        "methods": [
                            {
                                "id": "method_shipping",
                                "type": "shipping",
                                "line_item_ids": li_ids,
                                "destinations": [destination],
                                "selected_destination_id": destination["id"],
                                "groups": [
                                    {
                                        "id": "group_all",
                                        "line_item_ids": li_ids,
                                        "selected_option_id": "standard_local",
                                    }
                                ],
                            }
                        ]
                    }
                upd_key = str(uuid.uuid4())
                st, resp_json, trace = await client.update_checkout(
                    outcome=outcome,
                    checkout_id=cid,
                    payload=update_payload,
                    idempotency_key=upd_key,
                    allowed_origins=allowed,
                    plan_rev=int(sandbox_doc["rev"]),
                    session_scope=scope,
                )
                ucp_store.append_trace(owner, sid, int(sandbox_doc["rev"]), trace)
                op_used = "update_checkout"
                op_key_name, op_key_val = "update", upd_key
            else:
                create_payload: dict[str, Any] = {
                    "line_items": [
                        {"item": {"id": ln["sku"]}, "quantity": int(ln["qty"])}
                        for ln in m_lines
                    ],
                    "buyer": buyer,
                }
                if CAP_FULFILLMENT in outcome.agreed_extensions:
                    create_payload["fulfillment"] = {
                        "methods": [
                            {
                                "type": "shipping",
                                "destinations": [destination],
                                "selected_destination_id": destination["id"],
                            }
                        ]
                    }
                create_key = str(uuid.uuid4())
                st, resp_json, trace = await client.create_checkout(
                    outcome=outcome,
                    payload=create_payload,
                    idempotency_key=create_key,
                    allowed_origins=allowed,
                    plan_rev=int(sandbox_doc["rev"]),
                    session_scope=scope,
                )
                ucp_store.append_trace(owner, sid, int(sandbox_doc["rev"]), trace)
                op_used = "create_checkout"
                op_key_name, op_key_val = "create", create_key

            if (
                not isinstance(resp_json, dict)
                or st not in (200, 201)
                or not resp_json.get("id")
            ):
                updated_checkouts[k] = {
                    "merchant_key": k,
                    "merchant_name": _merchant_name(k),
                    "origin": outcome.origin,
                    "endpoint": outcome.service_endpoint,
                    "plan_rev": int(sandbox_doc["rev"]),
                    "checkout_id": prev_rec["checkout_id"] if prev_rec else "",
                    "status": "error",
                    "reconciled": False,
                    "reconciliation_note": f"{op_used} failed (HTTP {st}).",
                    "error": trace.get("error") or f"{op_used} failed",
                    "subtotal": 0,
                    "fulfillment_fee": 0,
                    "total": 0,
                    "currency": "INR",
                    "line_items": [],
                    "messages": (resp_json or {}).get("messages", [])
                    if isinstance(resp_json, dict)
                    else [],
                    "superseded": False,
                    "idempotency_keys": {op_key_name: op_key_val},
                }
                continue

            reconciled, note = _reconcile_merchant_checkout(
                merchant_key=k,
                plan_lines=m_lines,
                expected_fee=expected_fee,
                wire=resp_json,
            )
            totals = resp_json.get("totals") or []
            idem_map = dict((prev_rec or {}).get("idempotency_keys") or {})
            idem_map[op_key_name] = op_key_val
            # Fresh completion key for this revised checkout state
            idem_map.pop("complete", None)

            updated_checkouts[k] = {
                "merchant_key": k,
                "merchant_name": _merchant_name(k),
                "origin": outcome.origin,
                "endpoint": outcome.service_endpoint,
                "plan_rev": int(sandbox_doc["rev"]),
                "checkout_id": resp_json["id"],
                "status": resp_json.get("status", "incomplete"),
                "expires_at": resp_json.get("expires_at"),
                "currency": resp_json.get("currency", "INR"),
                "subtotal": _extract_total_by_type(totals, "subtotal"),
                "fulfillment_fee": _extract_total_by_type(totals, "fulfillment"),
                "total": _extract_total_by_type(totals, "total"),
                "line_items": resp_json.get("line_items") or [],
                "continue_url": resp_json.get("continue_url"),
                "order": resp_json.get("order"),
                "messages": resp_json.get("messages") or [],
                "reconciled": reconciled,
                "reconciliation_note": note,
                "superseded": False,
                "last_operation": op_used,
                "idempotency_keys": idem_map,
                "raw_checkout": redact_trace_payload(resp_json),
                "error": "",
            }
            history.append(
                {
                    "action": op_used,
                    "merchant_key": k,
                    "checkout_id": resp_json["id"],
                    "plan_rev": int(sandbox_doc["rev"]),
                    "status": resp_json.get("status"),
                    "total": updated_checkouts[k]["total"],
                }
            )

        ucp_doc["plan_rev"] = int(sandbox_doc["rev"])
        ucp_doc["checkouts"] = updated_checkouts
        ucp_doc["history"] = history[-40:]
        # Any prepare/replan invalidates prior approval so the user reviews fresh authoritative totals!
        ucp_doc["approval"] = None
        ucp_doc["partial_outcome"] = {
            "state": "none",
            "succeeded": [],
            "failed": [],
            "uncertain": [],
            "summary": "",
        }
        ucp_store.save_state(owner, sid, ucp_doc)
        return _public_ucp_view(ucp_doc, owner, sandbox_doc)

    @router.post("/api/ucp/sessions/{sid}/refresh")
    async def refresh_ucp_checkouts(req: HTTP, sid: str):
        _require_ucp_enabled()
        _guard_not_live_compare(sid)
        owner = req.state.owner
        sandbox_doc = sandbox_store.load(owner, sid)
        ucp_doc = ucp_store.load_state(owner, sid)
        origins = configured_merchant_origins()
        allowed = _allowed_origins(origins)
        client = _client_for(req)

        scope = _session_scope(owner, sid)
        checkouts = dict(ucp_doc.get("checkouts") or {})
        for k, rec in list(checkouts.items()):
            if rec.get("superseded") or not rec.get("checkout_id"):
                continue
            disc_raw = (ucp_doc.get("discovery") or {}).get(k)
            if not disc_raw or not disc_raw.get("compatible"):
                continue
            outcome = NegotiationOutcome.model_validate(disc_raw)
            st, resp_json, trace = await client.get_checkout(
                outcome=outcome,
                checkout_id=rec["checkout_id"],
                allowed_origins=allowed,
                plan_rev=int(sandbox_doc["rev"]),
                session_scope=scope,
            )
            ucp_store.append_trace(owner, sid, int(sandbox_doc["rev"]), trace)
            if st == 200 and isinstance(resp_json, dict) and resp_json.get("id"):
                totals = resp_json.get("totals") or []
                rec["status"] = resp_json.get("status", rec["status"])
                rec["expires_at"] = resp_json.get("expires_at", rec.get("expires_at"))
                rec["subtotal"] = _extract_total_by_type(totals, "subtotal")
                rec["fulfillment_fee"] = _extract_total_by_type(totals, "fulfillment")
                rec["total"] = _extract_total_by_type(totals, "total")
                rec["line_items"] = (
                    resp_json.get("line_items") or rec.get("line_items") or []
                )
                rec["order"] = resp_json.get("order") or rec.get("order")
                rec["continue_url"] = resp_json.get("continue_url") or rec.get(
                    "continue_url"
                )
                rec["messages"] = resp_json.get("messages") or []
                rec["raw_checkout"] = redact_trace_payload(resp_json)
                rec["last_operation"] = "get_checkout"
                rec["error"] = ""
                plan_lines = [
                    ln
                    for ln in ((sandbox_doc.get("plan") or {}).get("lines") or [])
                    if ln.get("merchant") == k
                ]
                if not plan_lines or k not in (sandbox_doc.get("books") or {}):
                    rec["reconciled"] = False
                    rec["reconciliation_note"] = (
                        f"Merchant {k} is no longer in the active SWARM plan."
                    )
                else:
                    reconciled, r_note = _reconcile_merchant_checkout(
                        merchant_key=k,
                        plan_lines=plan_lines,
                        expected_fee=int(sandbox_doc["books"][k]["fee"]),
                        wire=resp_json,
                    )
                    rec["reconciled"] = reconciled
                    rec["reconciliation_note"] = r_note
            else:
                rec["error"] = trace.get("error") or f"GET checkout failed (HTTP {st})"

        ucp_doc["checkouts"] = checkouts
        ucp_store.save_state(owner, sid, ucp_doc)
        return _public_ucp_view(ucp_doc, owner, sandbox_doc)

    @router.post("/api/ucp/sessions/{sid}/approve")
    def approve_ucp_checkouts(req: HTTP, sid: str, body: ApproveUcpBody):
        _require_ucp_enabled()
        _guard_not_live_compare(sid)
        owner = req.state.owner
        sandbox_doc = sandbox_store.load(owner, sid)
        ucp_doc = ucp_store.load_state(owner, sid)

        if int(sandbox_doc["rev"]) != int(body.rev) or int(
            ucp_doc.get("plan_rev", 0)
        ) != int(body.rev):
            raise HTTPException(
                409,
                "Plan revision changed since checkouts were prepared. Prepare checkouts again before approving.",
            )
        checkouts = ucp_doc.get("checkouts") or {}
        active = {
            k: c
            for k, c in checkouts.items()
            if not c.get("superseded") and c.get("status") != "canceled"
        }
        if not active:
            raise HTTPException(400, "No active merchant UCP checkouts to approve.")

        for k, c in active.items():
            if c.get("status") != "ready_for_complete":
                raise HTTPException(
                    409,
                    f"Merchant {k} checkout {c.get('checkout_id')} is '{c.get('status')}', not ready_for_complete.",
                )
            if not c.get("reconciled"):
                raise HTTPException(
                    409,
                    f"Merchant {k} checkout failed reconciliation: {c.get('reconciliation_note')}",
                )

        expected_digest = _approval_digest(
            owner=owner, plan_rev=int(body.rev), checkouts=checkouts
        )
        if body.digest != expected_digest:
            raise HTTPException(
                409,
                "Approval digest does not match current authoritative merchant checkouts. Review fresh totals before approving.",
            )

        earliest_exp = _earliest_expiry(checkouts)
        if _is_expired(earliest_exp):
            raise HTTPException(
                409,
                "One or more merchant checkout quotes have expired. Prepare fresh checkouts.",
            )

        auth_total = sum(int(c.get("total", 0)) for c in active.values())
        budget = int((sandbox_doc.get("inputs") or {}).get("budget") or 0)
        if budget and auth_total > budget:
            raise HTTPException(
                409,
                f"Authoritative UCP total ({auth_total} paise) exceeds brief budget ({budget} paise).",
            )

        ucp_doc["approval"] = {
            "owner": owner,
            "rev": int(body.rev),
            "digest": expected_digest,
            "approved_at": datetime.now(IST).isoformat(timespec="seconds"),
            "expires_at": earliest_exp,
            "authoritative_total": auth_total,
            "merchant_ids": {k: c["checkout_id"] for k, c in active.items()},
            "valid": True,
            "invalid_reason": "",
        }
        ucp_store.save_state(owner, sid, ucp_doc)
        return _public_ucp_view(ucp_doc, owner, sandbox_doc)

    @router.post("/api/ucp/sessions/{sid}/complete")
    async def complete_ucp_checkouts(req: HTTP, sid: str, body: CompleteUcpBody):
        _require_ucp_enabled()
        _guard_not_live_compare(sid)
        owner = req.state.owner
        sandbox_doc = sandbox_store.load(owner, sid)
        ucp_doc = ucp_store.load_state(owner, sid)
        _refresh_approval_validity(ucp_doc, int(sandbox_doc["rev"]))

        appr = ucp_doc.get("approval")
        if not appr or not appr.get("valid"):
            reason = (appr or {}).get(
                "invalid_reason"
            ) or "Explicit human approval is required before completing UCP checkouts."
            raise HTTPException(409, reason)
        if int(appr["rev"]) != int(body.rev) or appr["digest"] != body.digest:
            raise HTTPException(
                409,
                "Approval binding mismatch. Review current authoritative checkouts and approve again.",
            )

        internal_hdr = req.headers.get("x-swarm-internal-complete", "")
        is_internal = bool(
            internal_complete_token
            and secrets.compare_digest(internal_hdr, internal_complete_token)
        )
        if not is_internal:
            if payment_store is not None and payment_store.has_active_payment_gate(
                owner, sid, int(body.rev)
            ):
                raise HTTPException(
                    409,
                    "Payment verification required: this basket has an active Razorpay Test Mode payment and cannot bypass verification.",
                )
            ws_tok = req.headers.get("x-swarm-workshop-token")
            if ws_tok and operator_auth_fn is not None and operator_auth_fn(ws_tok):
                from backend.razorpay_service import (
                    credentials_status,
                    razorpay_test_enabled,
                )

                if razorpay_test_enabled() and credentials_status()["configured"]:
                    raise HTTPException(
                        409,
                        "Operator sessions with Razorpay Test Mode enabled must complete checkout via verified Razorpay payment.",
                    )

        origins = configured_merchant_origins()
        allowed = _allowed_origins(origins)
        client = _client_for(req)
        scope = _session_scope(owner, sid)
        checkouts = dict(ucp_doc.get("checkouts") or {})
        targets = (
            [k for k in sorted(checkouts.keys()) if k in set(body.merchants)]
            if body.merchants
            else sorted(checkouts.keys())
        )

        succeeded: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []
        uncertain: list[dict[str, Any]] = []

        for k in targets:
            rec = checkouts[k]
            if rec.get("superseded") or rec.get("status") == "canceled":
                continue
            if rec.get("status") == "completed" and rec.get("order"):
                succeeded.append(
                    {
                        "merchant_key": k,
                        "merchant_name": rec["merchant_name"],
                        "checkout_id": rec["checkout_id"],
                        "order": rec["order"],
                        "total": rec["total"],
                    }
                )
                continue

            disc_raw = (ucp_doc.get("discovery") or {}).get(k)
            if not disc_raw or not disc_raw.get("compatible"):
                failed.append(
                    {
                        "merchant_key": k,
                        "merchant_name": rec["merchant_name"],
                        "checkout_id": rec.get("checkout_id", ""),
                        "reason": "Merchant is no longer UCP-compatible.",
                    }
                )
                continue

            outcome = NegotiationOutcome.model_validate(disc_raw)
            if MOCK_PAYMENT_HANDLER_ID not in outcome.agreed_payment_handlers:
                failed.append(
                    {
                        "merchant_key": k,
                        "merchant_name": rec["merchant_name"],
                        "checkout_id": rec["checkout_id"],
                        "reason": "No mutually agreed test payment handler available; payment cannot be invented.",
                    }
                )
                continue

            # Durable per-merchant idempotency key: reused across retries for this exact checkout!
            idem_map = rec.setdefault("idempotency_keys", {})
            comp_key = idem_map.get("complete") or str(uuid.uuid4())
            idem_map["complete"] = comp_key
            ucp_store.save_state(owner, sid, ucp_doc)

            payment_payload = {
                "payment": {
                    "instruments": [
                        {
                            "id": f"instr_swarm_{k.lower()}",
                            "handler_id": MOCK_PAYMENT_HANDLER_ID,
                            "type": "card",
                            "display": {"brand": "SandboxTest", "last_digits": "0000"},
                            "credential": {
                                "type": "token",
                                "token": body.payment_token,
                            },
                        }
                    ]
                }
            }

            st, resp_json, trace = await client.complete_checkout(
                outcome=outcome,
                checkout_id=rec["checkout_id"],
                payload=payment_payload,
                idempotency_key=comp_key,
                allowed_origins=allowed,
                plan_rev=int(sandbox_doc["rev"]),
                session_scope=scope,
            )
            ucp_store.append_trace(owner, sid, int(sandbox_doc["rev"]), trace)

            if st is None:
                rec["error"] = (
                    trace.get("error")
                    or "Network timeout — outcome uncertain; retrieve before retrying."
                )
                rec["last_operation"] = "complete_checkout"
                uncertain.append(
                    {
                        "merchant_key": k,
                        "merchant_name": rec["merchant_name"],
                        "checkout_id": rec["checkout_id"],
                        "reason": rec["error"],
                    }
                )
                continue

            if st == 200 and isinstance(resp_json, dict):
                rec["status"] = resp_json.get("status", rec["status"])
                rec["order"] = resp_json.get("order") or rec.get("order")
                rec["continue_url"] = resp_json.get("continue_url") or rec.get(
                    "continue_url"
                )
                rec["messages"] = resp_json.get("messages") or []
                rec["raw_checkout"] = redact_trace_payload(resp_json)
                rec["last_operation"] = "complete_checkout"
                if rec["status"] == "completed" and rec.get("order"):
                    rec["error"] = ""
                    succeeded.append(
                        {
                            "merchant_key": k,
                            "merchant_name": rec["merchant_name"],
                            "checkout_id": rec["checkout_id"],
                            "order": rec["order"],
                            "total": rec["total"],
                        }
                    )
                else:
                    rec["error"] = (
                        f"Checkout ended in '{rec['status']}' rather than 'completed'."
                    )
                    failed.append(
                        {
                            "merchant_key": k,
                            "merchant_name": rec["merchant_name"],
                            "checkout_id": rec["checkout_id"],
                            "reason": rec["error"],
                            "continue_url": rec.get("continue_url"),
                        }
                    )
            else:
                rec["error"] = trace.get("error") or f"Completion failed (HTTP {st})"
                rec["messages"] = (
                    resp_json.get("messages") or []
                    if isinstance(resp_json, dict)
                    else []
                )
                rec["last_operation"] = "complete_checkout"
                failed.append(
                    {
                        "merchant_key": k,
                        "merchant_name": rec["merchant_name"],
                        "checkout_id": rec["checkout_id"],
                        "reason": rec["error"],
                    }
                )

        if succeeded and not failed and not uncertain:
            outcome_state = "complete"
            summary = f"All {len(succeeded)} independent UCP sandbox merchant order(s) completed."
        elif succeeded and (failed or uncertain):
            outcome_state = "partial"
            summary = (
                f"Partial completion across independent merchants: {len(succeeded)} completed, "
                f"{len(failed)} failed, {len(uncertain)} uncertain. Completed merchant orders are final "
                "(no cross-merchant atomic rollback). Retrieve state before retrying uncompleted merchants."
            )
        elif uncertain:
            outcome_state = "failed"
            summary = "Completion outcome uncertain due to transport errors. Retrieve checkout state before retrying."
        else:
            outcome_state = "failed"
            summary = f"Completion failed across {len(failed)} merchant(s). Legacy checkout was NOT substituted."

        ucp_doc["checkouts"] = checkouts
        ucp_doc["partial_outcome"] = {
            "state": outcome_state,
            "succeeded": succeeded,
            "failed": failed,
            "uncertain": uncertain,
            "summary": summary,
        }
        ucp_store.save_state(owner, sid, ucp_doc)
        return _public_ucp_view(ucp_doc, owner, sandbox_doc)

    @router.post("/api/ucp/sessions/{sid}/cancel/{merchant_key}")
    async def cancel_merchant_checkout(req: HTTP, sid: str, merchant_key: str):
        _require_ucp_enabled()
        _guard_not_live_compare(sid)
        owner = req.state.owner
        sandbox_doc = sandbox_store.load(owner, sid)
        ucp_doc = ucp_store.load_state(owner, sid)
        rec = (ucp_doc.get("checkouts") or {}).get(merchant_key)
        if not rec or not rec.get("checkout_id"):
            raise HTTPException(
                404, f"No UCP checkout found for merchant '{merchant_key}'."
            )
        if rec.get("status") == "completed":
            raise HTTPException(
                409,
                "Cannot cancel an already completed merchant order through checkout cancellation.",
            )
        disc_raw = (ucp_doc.get("discovery") or {}).get(merchant_key)
        if not disc_raw or not disc_raw.get("compatible"):
            raise HTTPException(
                409, f"Merchant '{merchant_key}' has no valid UCP endpoint."
            )
        outcome = NegotiationOutcome.model_validate(disc_raw)
        origins = configured_merchant_origins()
        allowed = _allowed_origins(origins)
        client = _client_for(req)
        idem_map = rec.setdefault("idempotency_keys", {})
        cancel_key = idem_map.get("cancel") or str(uuid.uuid4())
        idem_map["cancel"] = cancel_key
        scope = _session_scope(owner, sid)
        st, resp_json, trace = await client.cancel_checkout(
            outcome=outcome,
            checkout_id=rec["checkout_id"],
            idempotency_key=cancel_key,
            allowed_origins=allowed,
            plan_rev=int(sandbox_doc["rev"]),
            session_scope=scope,
        )
        ucp_store.append_trace(owner, sid, int(sandbox_doc["rev"]), trace)
        if st != 200 or not isinstance(resp_json, dict):
            raise HTTPException(
                st or 502,
                trace.get("error") or f"Cancel checkout failed (HTTP {st})",
            )
        rec["status"] = resp_json.get("status", "canceled")
        rec["raw_checkout"] = redact_trace_payload(resp_json)
        rec["last_operation"] = "cancel_checkout"
        ucp_doc["approval"] = None
        ucp_store.save_state(owner, sid, ucp_doc)
        return _public_ucp_view(ucp_doc, owner, sandbox_doc)

    @router.get(
        "/api/ucp/sessions/{sid}/orders/{merchant_key}/{order_id}",
        response_class=HTMLResponse,
    )
    async def proxy_merchant_order_receipt(
        req: HTTP, sid: str, merchant_key: str, order_id: str
    ):
        """Same-origin owner-scoped proxy to a private merchant's simulated order receipt."""
        _require_ucp_enabled()
        _guard_not_live_compare(sid)
        owner = req.state.owner
        sandbox_store.load(owner, sid)
        ucp_doc = ucp_store.load_state(owner, sid)
        rec = (ucp_doc.get("checkouts") or {}).get(merchant_key)
        order = (rec or {}).get("order") or {}
        if not rec or order.get("id") != order_id:
            raise HTTPException(404, "Order receipt not found for this session.")
        origins = configured_merchant_origins()
        origin = origins.get(merchant_key)
        if not origin:
            raise HTTPException(404, "Unknown merchant.")
        client = _client_for(req)
        st, html_body = await client.fetch_merchant_html(
            f"{origin}/orders/{order_id}",
            allowed_origins=set(origins.values()),
            session_scope=_session_scope(owner, sid),
        )
        return HTMLResponse(
            html_body,
            status_code=st,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    @router.get(
        "/api/ucp/sessions/{sid}/continue/{merchant_key}/{cid}",
        response_class=HTMLResponse,
    )
    async def proxy_merchant_continuation(
        req: HTTP, sid: str, merchant_key: str, cid: str
    ):
        """Same-origin owner-scoped proxy to a private merchant's continuation handoff page."""
        _require_ucp_enabled()
        _guard_not_live_compare(sid)
        owner = req.state.owner
        sandbox_store.load(owner, sid)
        ucp_doc = ucp_store.load_state(owner, sid)
        rec = (ucp_doc.get("checkouts") or {}).get(merchant_key)
        if not rec or rec.get("checkout_id") != cid:
            raise HTTPException(404, "Checkout continuation page not found.")
        origins = configured_merchant_origins()
        origin = origins.get(merchant_key)
        if not origin:
            raise HTTPException(404, "Unknown merchant.")
        client = _client_for(req)
        st, html_body = await client.fetch_merchant_html(
            f"{origin}/ucp/continue/{cid}",
            allowed_origins=set(origins.values()),
            session_scope=_session_scope(owner, sid),
        )
        return HTMLResponse(
            html_body,
            status_code=st,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    @router.get("/api/ucp/sessions/{sid}/traces")
    def get_ucp_traces(req: HTTP, sid: str):
        _require_inspector_enabled()
        _guard_not_live_compare(sid)
        owner = req.state.owner
        sandbox_store.load(owner, sid)
        return {
            "session_id": sid,
            "ucp_version": UCP_RELEASE_VERSION,
            "traces": ucp_store.list_traces(owner, sid),
        }

    @router.get("/api/ucp/sessions/{sid}/traces/export")
    def export_ucp_traces(req: HTTP, sid: str):
        _require_inspector_enabled()
        _guard_not_live_compare(sid)
        owner = req.state.owner
        sandbox_doc = sandbox_store.load(owner, sid)
        ucp_doc = ucp_store.load_state(owner, sid)
        payload = redact_trace_payload(
            {
                "exported_at": datetime.now(IST).isoformat(timespec="seconds"),
                "ucp_version": UCP_RELEASE_VERSION,
                "ucp_sdk_version": UCP_SDK_VERSION,
                "session_id": sid,
                "state": _public_ucp_view(ucp_doc, owner, sandbox_doc),
                "traces": ucp_store.list_traces(owner, sid),
            }
        )
        return JSONResponse(
            payload,
            headers={
                "Content-Disposition": f'attachment; filename="swarm-ucp-traces-{sid[:8]}.json"'
            },
        )

    return router, signing_id

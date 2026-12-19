"""Feature-gated FastAPI router for SWARM Live Price Comparison (`/api/compare/*`).

- Strictly additive and default OFF (`SWARM_LIVE_COMPARE=0`).
- Read-only merchant operations only (no cart writes, no payments, no orders).
- Preserves SameSite=Strict owner cookie via short-lived OAuth tx + same-origin completion.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import secrets
import time
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi import Request as HTTP
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from backend.live_basket import (
    IST,
    BasketOptimizationResult,
    MaskedDestination,
    NormalizedOffer,
    ProviderFeePolicy,
    ProviderId,
    ShoppingListItem,
    compute_replan_diff,
    draft_list_from_event_brief,
    iso_ist,
    now_ist,
    optimize_basket,
)
from backend.live_store import LiveStoreSecurityError
from backend.mcp_providers import (
    DOCS_VERIFIED_DATE,
    TRUSTED_PROVIDER_ENDPOINTS,
    LiveProviderService,
    ProviderError,
    ProviderSearchBatch,
    build_authorize_url,
    callback_url_for,
    generate_pkce_s256,
    validate_callback_url,
)

logger = logging.getLogger("swarm.live_api")


def _flag(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


def live_compare_enabled() -> bool:
    return _flag("SWARM_LIVE_COMPARE", "0")


def provider_enabled(provider: ProviderId) -> bool:
    if not live_compare_enabled():
        return False
    if provider == "instamart":
        return _flag("SWARM_INSTAMART_ENABLED", "0")
    return _flag("SWARM_ZEPTO_ENABLED", "0")


def _require_live_enabled() -> None:
    if not live_compare_enabled():
        raise HTTPException(404, "Live price comparison is disabled.")


def _require_provider_enabled(provider: ProviderId) -> None:
    _require_live_enabled()
    if not provider_enabled(provider):
        raise HTTPException(
            403,
            f"{provider.title()} live connection is disabled by server configuration.",
        )


def _check_deployed_owner_strength() -> None:
    """Verify server encryption secret is configured before attaching real accounts in deployed mode."""
    if os.getenv("SWARM_DEPLOYED", "0").strip() == "1":
        if not os.getenv("SWARM_LIVE_TOKEN_SECRET", "").strip():
            raise HTTPException(
                503,
                "Live provider connections require SWARM_LIVE_TOKEN_SECRET from Secret Manager in deployed mode.",
            )


def _sanitize_provider_status(batch: ProviderSearchBatch) -> dict[str, Any]:
    return {
        "provider": batch.provider,
        "status": batch.status,
        "message": batch.message,
        "retry_after_s": batch.retry_after_s,
        "discovered_tools": batch.discovered_tools,
    }


def _offers_expired(offers: list[NormalizedOffer], now: datetime) -> bool:
    for o in offers:
        try:
            exp = datetime.fromisoformat(o.expires_at).astimezone(IST)
            if exp <= now:
                return True
        except ValueError:
            return True
    return False


# ---- Request Models ----


class OAuthCompleteBody(BaseModel):
    tx_id: str = Field(min_length=8, max_length=128)


class CompareUpdateBody(BaseModel):
    rev: int = Field(ge=1)
    items: list[ShoppingListItem] = Field(max_length=30)
    prefer_one_store: bool = False
    budget_paise: int | None = Field(default=None, ge=100, le=10**9)
    deadline_minutes: int | None = Field(default=None, ge=5, le=1440)


class DestinationSelectBody(BaseModel):
    rev: int = Field(ge=1)
    destinations: dict[ProviderId, MaskedDestination]
    user_confirmed_same: bool = False


class ImportBriefBody(BaseModel):
    sandbox_session_id: str = Field(min_length=8, max_length=128)


class RefreshBody(BaseModel):
    rev: int = Field(ge=1)


def create_live_router(
    *, live_store, sandbox_store, provider_service: LiveProviderService
) -> APIRouter:
    router = APIRouter(prefix="/api/compare", tags=["live-compare"])

    # Attach refs for clean dependency replacement in offline tests.
    router._live_store = live_store  # type: ignore[attr-defined]
    router._provider_service = provider_service  # type: ignore[attr-defined]

    def _ls():
        return router._live_store  # type: ignore[attr-defined]

    def _ps() -> LiveProviderService:
        return router._provider_service  # type: ignore[attr-defined]

    def _recompute_from_cached(d: dict[str, Any], reason_hint: str = "") -> None:
        """Re-optimize strictly from currently cached non-expired offers (never calling network)."""
        items = [ShoppingListItem.model_validate(x) for x in d.get("items", [])]
        if not items:
            d["result"] = None
            d["diff"] = None
            return
        now = now_ist()
        raw_offers_by_prov: dict[str, dict[str, list[dict[str, Any]]]] = d.get(
            "offers_by_provider", {}
        )
        raw_fees: dict[str, dict[str, Any]] = d.get("fee_policies_by_provider", {})
        checked: list[ProviderId] = []
        offers_by_item: dict[str, list[NormalizedOffer]] = {
            it.item_id: [] for it in items
        }
        fee_policies: dict[ProviderId, ProviderFeePolicy] = {}
        stale_providers: list[str] = []

        for prov in ("instamart", "zepto"):
            p_id: ProviderId = prov
            if p_id not in raw_offers_by_prov:
                continue
            item_map = raw_offers_by_prov[p_id]
            parsed_all: list[NormalizedOffer] = []
            for iid, olist in item_map.items():
                parsed = [NormalizedOffer.model_validate(o) for o in olist]
                parsed_all.extend(parsed)
                if iid in offers_by_item:
                    offers_by_item[iid].extend(parsed)
            if parsed_all and _offers_expired(parsed_all, now):
                stale_providers.append(p_id)
                continue
            checked.append(p_id)
            if p_id in raw_fees:
                fee_policies[p_id] = ProviderFeePolicy.model_validate(raw_fees[p_id])
            else:
                fee_policies[p_id] = ProviderFeePolicy(provider=p_id, fees_known=False)

        if stale_providers:
            for sp in stale_providers:
                d["offers_by_provider"].pop(sp, None)
                d.setdefault("provider_statuses", {})[sp] = {
                    "provider": sp,
                    "status": "stale",
                    "message": "Cached prices expired. Select Refresh to fetch current offers.",
                }
            # Remove stale offers from item map
            offers_by_item = {
                iid: [o for o in olist if o.provider not in stale_providers]
                for iid, olist in offers_by_item.items()
            }

        if not checked:
            d["result"] = None
            d["diff"] = None
            return

        dests = {
            k: MaskedDestination.model_validate(v)
            for k, v in d.get("selected_destinations", {}).items()
            if k in ("instamart", "zepto")
        }
        prev_res = (
            BasketOptimizationResult.model_validate(d["result"])
            if d.get("result")
            else None
        )
        prev_rev = int(d.get("last_result_rev", 0))
        new_res = optimize_basket(
            items=items,
            offers_by_item=offers_by_item,
            fee_policies=fee_policies,
            checked_providers=checked,
            destinations=dests,
            user_confirmed_same_destination=bool(
                d.get("user_confirmed_same_destination", False)
            ),
            prefer_one_store=bool(d.get("prefer_one_store", False)),
            budget_paise=d.get("budget_paise"),
            deadline_minutes=d.get("deadline_minutes"),
        )
        diff = compute_replan_diff(
            prev_rev=prev_rev,
            new_rev=int(d["rev"]),
            prev_result=prev_res,
            new_result=new_res,
            reason_hint=reason_hint,
        )
        d["result"] = new_res.model_dump()
        d["last_result_rev"] = int(d["rev"])
        d["diff"] = diff.model_dump() if diff else None

    @router.get("/config")
    def compare_config(req: HTTP):
        base = str(req.base_url).rstrip("/")
        im_cb = validate_callback_url("instamart", callback_url_for("instamart", base))
        zp_cb = validate_callback_url("zepto", callback_url_for("zepto", base))
        return {
            "enabled": live_compare_enabled(),
            "read_only": True,
            "docs_verified_date": DOCS_VERIFIED_DATE,
            "providers": {
                "instamart": {
                    "enabled": provider_enabled("instamart"),
                    "endpoint": TRUSTED_PROVIDER_ENDPOINTS["instamart"],
                    "callback_url": im_cb["callback_url"],
                    "callback_warnings": im_cb["warnings"],
                    "capability_status": "verified_from_docs",
                },
                "zepto": {
                    "enabled": provider_enabled("zepto"),
                    "endpoint": TRUSTED_PROVIDER_ENDPOINTS["zepto"],
                    "callback_url": zp_cb["callback_url"],
                    "callback_warnings": zp_cb["warnings"],
                    "capability_status": "mapped"
                    if _ps().zepto_mapping.is_mapped()
                    else "requires_authorized_discovery",
                },
            },
        }

    @router.get("/connections")
    def list_connections(req: HTTP):
        _require_live_enabled()
        stored = _ls().list_connections(req.state.owner)
        out = {}
        for prov in ("instamart", "zepto"):
            p_id: ProviderId = prov
            rec = stored.get(p_id)
            out[p_id] = {
                "provider": p_id,
                "enabled": provider_enabled(p_id),
                "status": rec["status"] if rec else "disconnected",
                "version": rec["version"] if rec else 0,
                "meta": rec["meta"] if rec else {},
                "updated": rec["updated"] if rec else None,
            }
        return {"connections": out}

    @router.post("/oauth/{provider}/start")
    async def oauth_start(req: HTTP, provider: ProviderId):
        _require_provider_enabled(provider)
        _check_deployed_owner_strength()
        redirect_uri = callback_url_for(provider, str(req.base_url).rstrip("/"))
        try:
            meta = await _ps().oauth.discover_metadata(provider)
            client_id = await _ps().oauth.register_client_if_needed(
                provider, meta, redirect_uri
            )
        except ProviderError as exc:
            raise HTTPException(502, exc.message) from exc

        verifier, challenge = generate_pkce_s256()
        state = secrets.token_urlsafe(32)
        tx_id = "otx_" + secrets.token_hex(16)
        expires_at = time.time() + 300  # 5-minute single-use window
        try:
            _ls().create_oauth_tx(
                tx_id=tx_id,
                state=state,
                owner=req.state.owner,
                provider=provider,
                payload={
                    "code_verifier": verifier,
                    "client_id": client_id,
                    "redirect_uri": redirect_uri,
                    "meta": meta,
                    "callback_received": False,
                },
                expires_at=expires_at,
            )
        except LiveStoreSecurityError as exc:
            raise HTTPException(503, str(exc)) from exc

        auth_url = build_authorize_url(
            authorization_endpoint=meta["authorization_endpoint"],
            client_id=client_id,
            redirect_uri=redirect_uri,
            state=state,
            code_challenge=challenge,
            resource=meta["resource"],
            scope=str(meta.get("requested_scope") or ""),
        )
        logger.info(
            json.dumps(
                {
                    "event": "live_oauth_start",
                    "provider": provider,
                    "tx_created": True,
                }
            )
        )
        return {
            "provider": provider,
            "authorize_url": auth_url,
            "callback_url": redirect_uri,
            "expires_in_s": 300,
        }

    @router.get("/oauth/{provider}/callback", response_class=HTMLResponse)
    def oauth_callback(
        provider: ProviderId,
        state: str = "",
        code: str = "",
        iss: str = "",
        error: str = "",
        error_description: str = "",
    ):
        """Cross-site OAuth redirect endpoint.

        Does NOT trust or require the SameSite=Strict cookie on this GET, does NOT attach tokens,
        and redirects to the same-origin app with a short-lived opaque tx_id so the original browser
        session completes authentication via POST with its intact SameSite=Strict cookie.
        """
        _require_live_enabled()
        if not state:
            raise HTTPException(400, "Missing OAuth state parameter.")
        try:
            tx_id = _ls().bind_oauth_callback(
                state=state,
                provider=provider,
                code=code or None,
                error=error or None,
                error_description=error_description or None,
            )
        except LiveStoreSecurityError as exc:
            raise HTTPException(503, str(exc)) from exc
        if not tx_id:
            raise HTTPException(
                400,
                "OAuth state is invalid, expired, mismatched, or already used. Restart Connect from SWARM.",
            )
        safe_tx = html.escape(tx_id, quote=True)
        safe_prov = html.escape(provider, quote=True)
        iss_q = f"&oauth_iss={html.escape(iss, quote=True)}" if iss else ""
        target = f"/?view=compare&oauth_provider={safe_prov}&oauth_tx={safe_tx}{iss_q}"
        body = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Completing SWARM Sign-In…</title></head>
<body><p>Returning to SWARM to verify your browser session…</p>
<script>window.location.replace({json.dumps(target)});</script>
<noscript><a href="{target}">Continue to SWARM</a></noscript></body></html>"""
        return HTMLResponse(
            content=body,
            headers={
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
            },
        )

    @router.post("/oauth/{provider}/complete")
    async def oauth_complete(req: HTTP, provider: ProviderId, body: OAuthCompleteBody):
        """Same-origin completion step that revalidates the original SameSite=Strict owner cookie."""
        _require_provider_enabled(provider)
        _check_deployed_owner_strength()
        try:
            tx_data = _ls().consume_oauth_tx(
                tx_id=body.tx_id, owner=req.state.owner, provider=provider
            )
        except LiveStoreSecurityError as exc:
            raise HTTPException(503, str(exc)) from exc

        oauth_err = tx_data.get("oauth_error")
        if oauth_err:
            if oauth_err == "access_denied":
                raise HTTPException(
                    400,
                    f"Sign-in was cancelled at {provider.title()}. No credentials were stored.",
                )
            raise HTTPException(
                400,
                f"{provider.title()} sign-in returned error '{oauth_err}'. No credentials were stored.",
            )

        code = tx_data.get("code")
        if not code:
            raise HTTPException(400, "Missing authorization code from OAuth callback.")

        try:
            tokens = await _ps().oauth.exchange_code(
                provider=provider,
                meta=tx_data["meta"],
                client_id=tx_data["client_id"],
                code=code,
                code_verifier=tx_data["code_verifier"],
                redirect_uri=tx_data["redirect_uri"],
            )
        except ProviderError as exc:
            raise HTTPException(502, exc.message) from exc

        # Immediately verify read-only capability discovery on the newly signed-in account.
        discovered_names: list[str] = []
        cap_note = "verified"
        try:
            tools = await _ps().discover_capabilities(provider, tokens["access_token"])
            discovered_names = sorted(tools.keys())
            if provider == "zepto" and not _ps().zepto_mapping.is_mapped():
                cap_note = "connected_schema_unmapped"
        except ProviderError as exc:
            cap_note = exc.code

        conn = _ls().save_connection(
            owner=req.state.owner,
            provider=provider,
            status="connected",
            meta={
                "connected_at": iso_ist(),
                "capability_status": cap_note,
                "discovered_tools_count": len(discovered_names),
                "discovered_tools": discovered_names[:40],
                "read_only_enforced": True,
                "scope": tokens.get("scope", ""),
            },
            tokens=tokens,
        )
        logger.info(
            json.dumps(
                {
                    "event": "live_oauth_connected",
                    "provider": provider,
                    "capability_status": cap_note,
                    "tools_count": len(discovered_names),
                }
            )
        )
        return {"connection": conn}

    @router.delete("/connections/{provider}")
    async def disconnect_provider(req: HTTP, provider: ProviderId):
        """Disconnect & wipe tokens immediately — remains callable even if provider or live flag is turned off."""
        old_tokens = _ls().disconnect_provider(req.state.owner, provider)
        _ls().invalidate_comparisons_for_provider(req.state.owner, provider)
        revoked = False
        # In deployed mode with live comparison disabled, never perform outbound provider traffic.
        if old_tokens and not (
            os.getenv("SWARM_DEPLOYED", "0").strip() == "1"
            and not live_compare_enabled()
        ):
            revoked = await _ps().oauth.revoke_token(
                provider=provider, meta={}, tokens=old_tokens
            )
        logger.info(
            json.dumps(
                {
                    "event": "live_provider_disconnected",
                    "provider": provider,
                    "revoked_remote": revoked,
                }
            )
        )
        return {
            "provider": provider,
            "status": "disconnected",
            "revoked_remote": revoked,
        }

    @router.get("/destinations/{provider}")
    async def get_destinations(req: HTTP, provider: ProviderId):
        _require_provider_enabled(provider)
        conn = _ls().get_connection(req.state.owner, provider, include_tokens=True)
        if not conn or conn["status"] != "connected" or not conn.get("tokens"):
            raise HTTPException(
                401,
                f"Connect your {provider.title()} account to view masked delivery destinations.",
            )
        tokens = conn["tokens"]
        if float(tokens.get("expires_at", 0)) <= time.time():
            raise HTTPException(
                401,
                f"{provider.title()} authorization expired. Reconnect your account.",
            )
        try:
            dests = await _ps().list_destinations(provider, tokens["access_token"])
        except ProviderError as exc:
            status_code = (
                401
                if exc.code == "auth_expired"
                else (429 if exc.code == "rate_limited" else 502)
            )
            raise HTTPException(status_code, exc.message) from exc
        return {
            "provider": provider,
            "destinations": [d.model_dump() for d in dests],
        }

    @router.post("/sessions")
    def create_comparison_session(req: HTTP):
        _require_live_enabled()
        doc: dict[str, Any] = {
            "id": "cmp_" + secrets.token_hex(12),
            "rev": 1,
            "updated": time.time(),
            "items": [],
            "prefer_one_store": False,
            "budget_paise": None,
            "deadline_minutes": None,
            "selected_destinations": {},
            "user_confirmed_same_destination": False,
            "offers_by_provider": {},
            "fee_policies_by_provider": {},
            "provider_statuses": {},
            "result": None,
            "last_result_rev": 0,
            "diff": None,
            "last_checked_at": None,
            "read_only": True,
        }
        return _ls().create_comparison(req.state.owner, doc)

    @router.get("/sessions/{cid}")
    def read_comparison_session(req: HTTP, cid: str):
        _require_live_enabled()
        return _ls().load_comparison(req.state.owner, cid)

    @router.post("/sessions/import-brief")
    def import_event_brief(req: HTTP, body: ImportBriefBody):
        _require_live_enabled()
        sandbox_doc = sandbox_store.load(req.state.owner, body.sandbox_session_id)
        return draft_list_from_event_brief(sandbox_doc.get("inputs", {}))

    @router.post("/sessions/{cid}/items")
    def update_comparison_items(req: HTTP, cid: str, body: CompareUpdateBody):
        _require_live_enabled()

        def _apply(d: dict[str, Any]):
            if int(d["rev"]) != body.rev:
                raise HTTPException(
                    409,
                    "Comparison changed in another request. Reload latest revision.",
                )
            d["rev"] = int(d["rev"]) + 1
            d["updated"] = time.time()
            d["items"] = [it.model_dump() for it in body.items]
            d["prefer_one_store"] = body.prefer_one_store
            d["budget_paise"] = body.budget_paise
            d["deadline_minutes"] = body.deadline_minutes
            # Re-solve against any non-expired cached offers for immediate responsive feedback
            _recompute_from_cached(d)

        return _ls().mutate_comparison(req.state.owner, cid, _apply)

    @router.post("/sessions/{cid}/destination")
    def set_comparison_destination(req: HTTP, cid: str, body: DestinationSelectBody):
        _require_live_enabled()

        def _apply(d: dict[str, Any]):
            if int(d["rev"]) != body.rev:
                raise HTTPException(
                    409,
                    "Comparison changed in another request. Reload latest revision.",
                )
            d["rev"] = int(d["rev"]) + 1
            d["updated"] = time.time()
            d["selected_destinations"] = {
                k: v.model_dump() for k, v in body.destinations.items()
            }
            d["user_confirmed_same_destination"] = body.user_confirmed_same
            # Changing destination invalidates old location-bound price snapshots!
            d["offers_by_provider"] = {}
            d["fee_policies_by_provider"] = {}
            d["result"] = None
            d["diff"] = None

        return _ls().mutate_comparison(req.state.owner, cid, _apply)

    @router.post("/sessions/{cid}/refresh")
    async def refresh_live_prices(req: HTTP, cid: str, body: RefreshBody):
        """Concurrently fetch fresh read-only offers outside DB locks, honoring revision & disconnect races."""
        _require_live_enabled()
        snap = _ls().load_comparison(req.state.owner, cid)
        if int(snap["rev"]) != body.rev:
            raise HTTPException(
                409, "Comparison list changed. Retry Refresh with the latest revision."
            )
        items = [ShoppingListItem.model_validate(x) for x in snap.get("items", [])]
        if not items:
            raise HTTPException(
                400, "Add at least one item to your shopping list first."
            )

        start_rev = int(snap["rev"])
        dests = {
            k: MaskedDestination.model_validate(v)
            for k, v in snap.get("selected_destinations", {}).items()
            if k in ("instamart", "zepto")
        }
        queries = [(it.item_id, it.effective_query()) for it in items]

        # Snapshot active connections & versions BEFORE releasing to network calls.
        targets: list[tuple[ProviderId, str, int]] = []
        statuses: dict[str, dict[str, Any]] = {}
        now_ts = time.time()
        for prov in ("instamart", "zepto"):
            p_id: ProviderId = prov
            if not provider_enabled(p_id):
                statuses[p_id] = {
                    "provider": p_id,
                    "status": "disabled",
                    "message": f"{p_id.title()} is disabled on this server.",
                }
                continue
            conn = _ls().get_connection(req.state.owner, p_id, include_tokens=True)
            if not conn or conn["status"] != "connected" or not conn.get("tokens"):
                statuses[p_id] = {
                    "provider": p_id,
                    "status": "disconnected",
                    "message": f"Connect {p_id.title()} to include its prices.",
                }
                continue
            tok = conn["tokens"]
            if float(tok.get("expires_at", 0)) <= now_ts:
                statuses[p_id] = {
                    "provider": p_id,
                    "status": "auth_expired",
                    "message": f"{p_id.title()} authorization expired. Reconnect your account.",
                }
                continue
            targets.append((p_id, str(tok["access_token"]), int(conn["version"])))

        # Execute concurrent bounded read-only searches strictly outside database locks.
        batches: list[ProviderSearchBatch] = []
        if targets:
            batches = list(
                await asyncio.gather(
                    *(
                        _ps().search_provider_items(
                            provider=p_id,
                            access_token=access_tok,
                            destination=dests.get(p_id),
                            items=queries,
                        )
                        for p_id, access_tok, _ in targets
                    )
                )
            )

        version_by_prov = {p_id: ver for p_id, _, ver in targets}
        checked_at = iso_ist()

        def _commit(d: dict[str, Any]):
            # Stale race guard: if a newer edit/disconnect/address change bumped rev, discard late results!
            if int(d["rev"]) != start_rev:
                d["stale_refresh_discarded"] = True
                return d

            d["stale_refresh_discarded"] = False
            d["rev"] = int(d["rev"]) + 1
            d["updated"] = time.time()
            d["last_checked_at"] = checked_at

            new_offers: dict[str, dict[str, list[dict[str, Any]]]] = {}
            new_fees: dict[str, dict[str, Any]] = {}
            merged_statuses = dict(statuses)

            for batch in batches:
                p_id = batch.provider
                # Disconnect race guard: confirm connection version is still identical and connected!
                cur_conn = _ls().get_connection(req.state.owner, p_id)
                if (
                    not cur_conn
                    or cur_conn["status"] != "connected"
                    or int(cur_conn["version"]) != version_by_prov.get(p_id)
                ):
                    merged_statuses[p_id] = {
                        "provider": p_id,
                        "status": "disconnected",
                        "message": f"{p_id.title()} disconnected during refresh; results discarded.",
                    }
                    continue
                merged_statuses[p_id] = _sanitize_provider_status(batch)
                if batch.status == "ok":
                    new_offers[p_id] = {
                        iid: [o.model_dump() for o in olist]
                        for iid, olist in batch.offers_by_item.items()
                    }
                    if batch.fee_policy is not None:
                        new_fees[p_id] = batch.fee_policy.model_dump()

            # Replace prior offers cleanly so a timed-out/unavailable provider NEVER keeps stale winners/savings!
            d["offers_by_provider"] = new_offers
            d["fee_policies_by_provider"] = new_fees
            d["provider_statuses"] = merged_statuses

            reason_hint = ""
            failed_provs = [
                p
                for p, st in merged_statuses.items()
                if st.get("status")
                in ("timeout", "rate_limited", "auth_expired", "provider_unavailable")
            ]
            if failed_provs:
                reason_hint = (
                    f"{', '.join(p.title() for p in failed_provs)} unavailable during refresh; "
                    "prior cross-store winner and savings removed."
                )
            _recompute_from_cached(d, reason_hint=reason_hint)
            return d

        return _ls().mutate_comparison(req.state.owner, cid, _commit)

    return router

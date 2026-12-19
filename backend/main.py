import asyncio
import copy
import hashlib
import json
import logging
import os
import secrets
import time
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi import Request as HTTP
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from backend.engine import Request, parse, quote
from backend.live import (
    advanced_model,
    answer_advisory_question,
    explain_plan,
    extract_routed,
    gemini_auth_mode,
    primary_model,
)
from backend.live_api import create_live_router
from backend.live_store import build_live_store
from backend.mcp_providers import LiveProviderService
from backend.media import MAX_IMAGE_BYTES, sanitize_image
from backend.payment_api import create_payment_router
from backend.payment_store import build_payment_store
from backend.routing import IntakeOutcome, enabled, interpret_detailed
from backend.shopify_api import create_shopify_router
from backend.store import BudgetGuardError, build_store
from backend.ucp_api import create_ucp_router
from backend.ucp_store import build_ucp_store
from merchants.catalog import MerchantAdapter, discover, seed

ROOT = Path(__file__).resolve().parents[1]
store = build_store()
live_store = build_live_store(store)
ucp_store = build_ucp_store(store)
payment_store = build_payment_store(store)
live_provider_service = LiveProviderService()
# Export SQLAlchemy engine for existing SQLite WAL tests (None when using Firestore).
db = store.engine if hasattr(store, "engine") else None
local = os.getenv("SWARM_DEPLOYED", "0") != "1"
mode = os.getenv("SWARM_MODE", "local")
app = FastAPI(
    title="SWARM sandbox",
    version="1.2",
    docs_url="/docs" if local else None,
    redoc_url="/redoc" if local else None,
    openapi_url="/openapi.json" if local else None,
)
logger = logging.getLogger("swarm")
# ponytail: in-memory per-IP sliding windows fit max-instances=1; use Cloud Armor / Redis if scaling horizontally.
_ip_writes: dict[str, list[float]] = {}
_ip_ai: dict[str, list[float]] = {}
_MAX_TRACKED_IPS = 2000


def _client_ip(req: HTTP) -> str:
    if not local:
        xff = req.headers.get("x-forwarded-for", "")
        if xff:
            return xff.split(",")[0].strip()[:64]
    return (req.client.host if req.client else "unknown")[:64]


def _check_rate(
    bucket: dict[str, list[float]], ip: str, limit: int, window_s: int
) -> int:
    """Return 0 if allowed, or retry-after seconds if rate limit exceeded."""
    now = time.monotonic()
    if len(bucket) > _MAX_TRACKED_IPS:
        stale_ips = [k for k, ts in bucket.items() if not ts or now - ts[-1] > window_s]
        for k in stale_ips:
            bucket.pop(k, None)
        if len(bucket) > _MAX_TRACKED_IPS:
            bucket.clear()
    hits = [t for t in bucket.get(ip, []) if now - t < window_s]
    if len(hits) >= limit:
        bucket[ip] = hits
        return max(1, int(window_s - (now - hits[0])) + 1)
    hits.append(now)
    bucket[ip] = hits
    return 0


def _ip_rate_enforced() -> bool:
    return (not local) or os.getenv("SWARM_ENFORCE_IP_RATE_LIMIT", "0") == "1"


def log_event(name: str, **fields) -> None:
    """Emit redacted structured JSON logs without secrets, cookies, or raw user payloads."""
    logger.info(json.dumps({"event": name, **fields}, sort_keys=True))


def uid() -> str:
    return secrets.token_hex(16)


def fail(msg: str, status: int = 409):
    raise HTTPException(status, msg)


def _allowed_origins(req: HTTP) -> set[str]:
    raw = os.getenv("APP_ORIGIN", "").strip()
    if raw:
        return {o.strip().rstrip("/") for o in raw.split(",") if o.strip()}
    return {str(req.base_url).rstrip("/")}


def workshop_controls_enabled() -> bool:
    return os.getenv("SWARM_WORKSHOP_CONTROLS", "0") == "1" and bool(
        os.getenv("SWARM_WORKSHOP_TOKEN", "").strip()
    )


def _workshop_authorized(token: str | None) -> bool:
    if local:
        return True
    expected = os.getenv("SWARM_WORKSHOP_TOKEN", "").strip()
    if os.getenv("SWARM_WORKSHOP_CONTROLS", "0") != "1" or not expected or not token:
        return False
    return secrets.compare_digest(token.strip(), expected)


@app.middleware("http")
async def guard(req: HTTP, call_next):
    origin = req.headers.get("origin")
    if origin and origin.rstrip("/") not in _allowed_origins(req):
        return JSONResponse({"detail": "Invalid origin"}, 403)
    if local and req.url.hostname not in (
        "localhost",
        "127.0.0.1",
        "testserver",
        "::1",
    ):
        return JSONResponse({"detail": "Local access only"}, 403)
    if (
        _ip_rate_enforced()
        and req.method == "POST"
        and req.url.path.startswith("/api/")
    ):
        ip = _client_ip(req)
        rpm = int(os.getenv("SWARM_IP_RPM", "60"))
        retry_after = _check_rate(_ip_writes, ip, rpm, 60)
        if retry_after:
            return JSONResponse(
                {"detail": "Too many requests. Please wait before retrying."},
                429,
                headers={"Retry-After": str(retry_after)},
            )
        if req.url.path.endswith(("/messages", "/upload")):
            ai_rph = int(os.getenv("SWARM_IP_AI_RPH", "20"))
            ai_retry = _check_rate(_ip_ai, ip, ai_rph, 3600)
            if ai_retry:
                return JSONResponse(
                    {
                        "detail": "Hourly AI request limit reached for this network. Try Edit or retry later."
                    },
                    429,
                    headers={"Retry-After": str(ai_retry)},
                )
    is_oauth_cb = (
        req.method == "GET"
        and req.url.path.startswith("/api/compare/oauth/")
        and req.url.path.endswith("/callback")
    )
    is_public_well_known = req.method == "GET" and req.url.path in (
        "/.well-known/ucp",
        "/api/shopify/profile.json",
    )
    owner = req.cookies.get("swarm")
    req.state.owner = owner or ("" if (is_oauth_cb or is_public_well_known) else uid())
    res = await call_next(req)
    # Never overwrite the user's SameSite=Strict owner cookie on cross-site OAuth redirects or public discovery.
    if not owner and not is_oauth_cb and not is_public_well_known:
        res.set_cookie(
            "swarm", req.state.owner, httponly=True, samesite="strict", secure=not local
        )
    if not is_public_well_known:
        res.headers["Cache-Control"] = (
            "no-store" if req.url.path.startswith("/api") else "no-cache"
        )
    res.headers["X-Frame-Options"] = "DENY"
    res.headers["X-Content-Type-Options"] = "nosniff"
    res.headers["Referrer-Policy"] = "no-referrer"
    # The static Next.js export bootstraps with inline scripts, hence 'unsafe-inline'.
    # Everything else, including fetch targets, is restricted to this origin.
    # Allow Razorpay Standard Checkout scripts/frames/telemetry alongside existing origins & Shopify CDN.
    res.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' https://checkout.razorpay.com; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: https://cdn.shopify.com https://cdn.razorpay.com; "
        "frame-src https://api.razorpay.com https://checkout.razorpay.com; "
        "connect-src 'self' https://api.razorpay.com https://lumberjack.razorpay.com; "
        "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
    )
    return res


def load(owner: str, id: str) -> dict:
    """Read-only fetch. Never takes the write lock."""
    return store.load(owner, id)


def edit(owner: str, id: str):
    """Context manager wrapper kept for test compatibility."""
    return store.edit(owner, id)


def invalidate(d: dict) -> None:
    d.update(
        rev=d["rev"] + 1,
        plan=None,
        approved=None,
        status="draft",
        events=[],
        error="",
        run=uid(),
        pending_confirmation=None,
        explanation="",
    )


def event(d: dict, agent: str, message: str, meta: dict | None = None) -> None:
    entry = {
        "id": len(d["events"]) + 1,
        "agent": agent,
        "message": message,
        "at": int(time.time() * 1000),
    }
    if meta:
        entry["meta"] = meta
    d["events"].append(entry)


@app.get("/api/health")
def health(x_swarm_workshop_token: str | None = Header(default=None)):
    try:
        store.health()
    except Exception:  # noqa: BLE001 - report state only, never driver details
        return JSONResponse({"sandbox": True, "database": "unavailable"}, 503)
    base = {
        "mode": mode,
        "controls": local,
        "sandbox": True,
        "database": "ok",
    }
    # Expose extended diagnostics only locally or to authenticated workshop operators.
    if local or _workshop_authorized(x_swarm_workshop_token):
        base.update(
            workshop_controls=workshop_controls_enabled(),
            store=store.kind,
            auth_mode=gemini_auth_mode(),
            models={"primary": primary_model(), "advanced": advanced_model()},
            providers=enabled() if mode in ("auto", "gemini") else [],
            usage=store.usage_summary(),
        )
    return base


def _merchant_effective_snapshot(book: dict) -> tuple:
    items = book.get("items") or {}
    return (
        bool(book.get("online", True)),
        book.get("eta"),
        book.get("fee"),
        tuple(
            (
                c,
                items[c].get("price"),
                items[c].get("stock"),
                items[c].get("sku"),
                items[c].get("name"),
            )
            for c in sorted(items)
        ),
    )


def apply_scenario_overrides(
    base_books: dict,
    overrides: dict | None,
    *,
    prev_books: dict | None = None,
) -> dict:
    """Overlay session-scoped sandbox scenario overrides onto base merchant catalogs."""
    out = copy.deepcopy(base_books)
    for k, ov in (overrides or {}).items():
        if k not in out or not isinstance(ov, dict):
            continue
        b = out[k]
        for field in ("online", "eta", "fee"):
            if field in ov:
                b[field] = ov[field]
        for c_key, item_ov in (ov.get("items") or {}).items():
            if c_key in b.get("items", {}) and isinstance(item_ov, dict):
                for f in ("price", "stock", "sku", "name"):
                    if f in item_ov:
                        b["items"][c_key][f] = item_ov[f]
    if prev_books:
        for k, b in out.items():
            prev = prev_books.get(k)
            if not prev:
                continue
            if _merchant_effective_snapshot(b) == _merchant_effective_snapshot(prev):
                b["version"] = int(prev.get("version", 1))
            else:
                b["version"] = (
                    max(int(prev.get("version", 1)), int(b.get("version", 1))) + 1
                )
    return out


@app.post("/api/sessions")
def create(req: HTTP):
    base = seed()
    d = {
        "id": uid(),
        "rev": 0,
        "base_books": base,
        "books": copy.deepcopy(base),
        "scenario_overrides": {},
        "minute": 720,
        "inputs": {},
        "messages": [],
        "order": None,
        "mode": mode,
        "controls": local,
        "workshop_controls": workshop_controls_enabled(),
        "updated": time.time(),
        "pending_confirmation": None,
        "plan_diff": None,
        "explanation": "",
        "ai_meta": None,
        "prev_plan": None,
        "was_approved": False,
    }
    invalidate(d)
    store.create(req.state.owner, d)
    return d


@app.get("/api/sessions")
def history(req: HTTP):
    data = store.list_by_owner(req.state.owner)
    return [
        {
            "id": d["id"],
            "status": d["status"],
            "inputs": d["inputs"],
            "total": (d["plan"] or {}).get("total"),
        }
        for d in sorted(data, key=lambda x: -x["updated"])
        if d["messages"]
    ][:50]


def stale(d: dict) -> bool:
    return d["status"] == "planning" and time.time() - d["updated"] > 60


@app.get("/api/sessions/{id}")
def read(req: HTTP, id: str):
    d = load(req.state.owner, id)
    if stale(d):

        def _recover(doc: dict):
            if stale(doc):
                doc["rev"] += 1
                doc.update(
                    status="needs clarification",
                    error="Planning was interrupted. Your previous details are saved. Select Edit to review your budget and recalculate.",
                )
                event(doc, "Coordinator", "Interrupted run recovered")

        d = store.mutate(req.state.owner, id, _recover)
    d["mode"] = mode
    d["workshop_controls"] = workshop_controls_enabled()
    return d


@app.get("/api/merchants")
def catalogs(req: HTTP, id: str):
    return read(req, id)["books"]


class Change(BaseModel):
    rev: int
    message: str = Field(default="", max_length=1200)
    fields: Request | None = None


class Confirm(BaseModel):
    rev: int
    fields: Request


class Control(BaseModel):
    rev: int
    kind: Literal["stock", "outage", "advance", "reset", "price", "fault"]
    merchant: Literal["A", "B", "C"] = "A"
    category: Literal["snack", "beverage", "dessert"] = "snack"
    value: int = Field(default=0, ge=0, le=10000)


def check(d: dict, rev: int) -> None:
    if d["order"]:
        fail("Order complete. Start a new session.")
    if d["rev"] != rev:
        fail("This request changed. Reload the latest version.")


def digest(d: dict, p: dict) -> str:
    return hashlib.sha256(
        json.dumps(
            [d["id"], d["rev"], d["inputs"], d["books"], p], sort_keys=True
        ).encode()
    ).hexdigest()


@app.post("/api/sessions/{id}/controls")
def control(
    req: HTTP,
    id: str,
    x: Control,
    x_swarm_workshop_token: str | None = Header(default=None),
):
    if not _workshop_authorized(x_swarm_workshop_token):
        fail("Disabled", 403)

    def _apply(d: dict):
        check(d, x.rev)
        if d.get("plan"):
            d["prev_plan"] = {
                "total": d["plan"]["total"],
                "used": d["plan"]["used"],
                "fees": d["plan"]["fees"],
            }
            d["was_approved"] = bool(d.get("approved"))
        prev_books = copy.deepcopy(d["books"])
        base = d.setdefault("base_books", copy.deepcopy(d["books"]))
        ov = d.setdefault("scenario_overrides", {})
        if x.kind == "reset":
            fresh = seed()
            d.update(
                base_books=fresh,
                books=copy.deepcopy(fresh),
                scenario_overrides={},
                minute=720,
                fault=False,
                prev_plan=None,
                plan_diff=None,
                was_approved=False,
            )
        elif x.kind == "advance":
            d["minute"] += 10
        elif x.kind == "fault":
            d["fault"] = not d.get("fault")
        elif x.kind == "outage":
            ov.setdefault(x.merchant, {})["online"] = not prev_books[x.merchant].get(
                "online", True
            )
            d["books"] = apply_scenario_overrides(base, ov, prev_books=prev_books)
        else:
            ov.setdefault(x.merchant, {}).setdefault("items", {}).setdefault(
                x.category, {}
            )[x.kind] = x.value
            d["books"] = apply_scenario_overrides(base, ov, prev_books=prev_books)
        invalidate(d)
        if d.get("was_approved"):
            event(
                d,
                "Coordinator",
                f"Scenario change ({x.kind}) invalidated prior approval",
            )

    return store.mutate(req.state.owner, id, _apply)


def eligible(book: dict, minute: int, deadline: int) -> bool:
    return book["online"] and minute < book["eta"] < deadline


def _build_diff(
    prev_plan: dict | None, new_plan: dict, was_approved: bool
) -> dict | None:
    if not prev_plan or prev_plan.get("total") is None:
        return None
    if (
        prev_plan["total"] == new_plan["total"]
        and prev_plan["used"] == new_plan["used"]
        and not was_approved
    ):
        return None
    return {
        "prev_total": prev_plan["total"],
        "new_total": new_plan["total"],
        "delta": new_plan["total"] - prev_plan["total"],
        "prev_stores": prev_plan["used"],
        "new_stores": new_plan["used"],
        "approval_invalidated": was_approved,
    }


async def _price_and_save(owner: str, sid: str, rev: int, values: dict) -> dict:
    """Deterministic discovery, exact optimisation, independent validation, and diff calculation."""
    r = Request.model_validate(values)
    if not r.vegetarian:
        raise ValueError("Only vegetarian requests supported")
    if len(set(r.categories)) != len(r.categories):
        raise ValueError("Duplicate categories")

    snap = load(owner, sid)
    if snap["rev"] != rev:
        return snap
    if r.deadline <= snap["minute"]:
        m = snap["minute"]
        raise ValueError(
            f"Choose a delivery deadline after the current demo clock ({m // 60:02d}:{m % 60:02d} IST)."
        )
    books = await discover(snap["books"])

    def _record_discovery(d: dict):
        if d["rev"] != rev:
            return
        event(d, "Discovery", f"{len(books)} of 3 stores responded")
        for k, b in d["books"].items():
            result = (
                "offline"
                if k not in books
                else (
                    "late" if not eligible(b, d["minute"], r.deadline) else "eligible"
                )
            )
            event(d, "Comparison", b["name"] + " · " + result)
            if result != "eligible":
                books.pop(k, None)

    store.mutate(owner, sid, _record_discovery)
    p = quote(r, books)

    def _finalize(d: dict):
        if d["rev"] != rev:
            return
        p["expires"] = d["minute"] + 10
        p["digest"] = digest(d, p)
        diff = _build_diff(d.get("prev_plan"), p, bool(d.get("was_approved")))
        d.update(
            plan=p,
            plan_diff=diff,
            pending_confirmation=None,
            status="infeasible" if p["over"] else "awaiting approval",
            prev_plan=None,
            was_approved=False,
        )
        d["explanation"] = explain_plan(d, diff and {"total": diff["prev_total"]})
        event(d, "Optimizer", f"Minimum ₹{p['total'] / 100:,.2f} including fees")
        event(
            d,
            "Validation",
            "Budget exceeded" if p["over"] else "Stock, cost and deadline checked",
        )

    return store.mutate(owner, sid, _finalize)


async def plan(
    owner: str,
    id: str,
    rev: int,
    x: Change,
    *,
    image_bytes: bytes | None = None,
    image_mime: str | None = None,
    image_meta: dict | None = None,
) -> dict:
    """Bounded request-scoped planning run. Model calls execute strictly outside store transactions."""
    try:
        snap = load(owner, id)
        if snap["rev"] != rev:
            return snap
        prev = snap["inputs"]
        any_offline = any(not b.get("online", True) for b in snap["books"].values())
        context_hint = "outage_recovery" if any_offline else ""

        if x.fields:
            outcome = IntakeOutcome(
                request=x.fields.model_dump(),
                source="Structured form",
                model="structured-form",
            )
        elif mode == "local" and not image_bytes:
            outcome = IntakeOutcome(
                request=parse(x.message, prev),
                source="Local rules · no API call",
                model="local-rules",
            )
        elif mode == "auto":
            outcome = await interpret_detailed(
                x.message,
                prev,
                store=store,
                session_id=id,
                image_bytes=image_bytes,
                image_mime=image_mime,
                context_hint=context_hint,
            )
        elif mode == "gemini":
            res = await asyncio.wait_for(
                extract_routed(
                    x.message,
                    prev,
                    store=store,
                    session_id=id,
                    image_bytes=image_bytes,
                    image_mime=image_mime,
                    context_hint=context_hint,
                ),
                25,
            )
            if res.request is None:
                raise ValueError(
                    res.clarification
                    or "Gemini needs clarification. Check the request using Edit."
                )
            label = f"Gemini ({res.model})"
            if res.escalated and res.escalation_reason:
                label += f" · escalated: {res.escalation_reason}"
            outcome = IntakeOutcome(
                request=res.request,
                source=label,
                model=res.model,
                escalated=res.escalated,
                escalation_reason=res.escalation_reason,
                input_tokens=res.input_tokens,
                output_tokens=res.output_tokens,
                latency_ms=res.latency_ms,
                cost_usd=res.cost_usd,
                needs_confirmation=res.needs_confirmation,
                inferred=res.inferred,
                substitution_note=res.substitution_note,
                items_extracted=res.items_extracted,
            )
        elif mode == "local" and image_bytes:
            raise ValueError(
                "Photo extraction requires Gemini mode (SWARM_MODE=auto with SWARM_ALLOW_MODEL=yes). Enter details manually using Edit."
            )
        else:
            raise ValueError("Unknown SWARM_MODE")

        ai_meta = {
            "source": outcome.source,
            "model": outcome.model,
            "escalated": outcome.escalated,
            "escalation_reason": outcome.escalation_reason,
            "input_tokens": outcome.input_tokens,
            "output_tokens": outcome.output_tokens,
            "latency_ms": outcome.latency_ms,
            "cost_usd": outcome.cost_usd,
        }
        if image_meta:
            ai_meta["photo_discarded"] = True
            ai_meta["photo_info"] = image_meta

        # Pause on editable confirmation screen before applying inferred quantities,
        # substitutions, budget increases, or photo OCR outputs.
        if outcome.needs_confirmation or image_bytes:
            draft = Request.model_validate(outcome.request).model_dump()

            def _set_confirm(d: dict):
                if d["rev"] != rev:
                    return
                d["ai_meta"] = ai_meta
                d["pending_confirmation"] = {
                    "draft": draft,
                    "inferred": outcome.inferred,
                    "substitution_note": outcome.substitution_note,
                    "items_extracted": outcome.items_extracted,
                    "from_photo": bool(image_bytes),
                }
                d["status"] = "awaiting confirmation"
                event(
                    d,
                    "Requirements",
                    outcome.source + " · awaiting user confirmation",
                    meta=ai_meta,
                )

            out_doc = store.mutate(owner, id, _set_confirm)
            log_event(
                "plan_awaiting_confirmation",
                rev=rev,
                model=outcome.model,
                escalated=outcome.escalated,
                input_tokens=outcome.input_tokens,
                output_tokens=outcome.output_tokens,
                latency_ms=outcome.latency_ms,
                cost_usd=outcome.cost_usd,
                store=store.kind,
            )
            return out_doc

        def _save_inputs(d: dict):
            if d["rev"] != rev:
                return
            d["inputs"] = outcome.request
            d["ai_meta"] = ai_meta
            event(d, "Requirements", outcome.source, meta=ai_meta)

        store.mutate(owner, id, _save_inputs)
        final_doc = await _price_and_save(owner, id, rev, outcome.request)
        log_event(
            "plan_complete",
            rev=rev,
            status=final_doc["status"],
            model=outcome.model,
            escalated=outcome.escalated,
            input_tokens=outcome.input_tokens,
            output_tokens=outcome.output_tokens,
            latency_ms=outcome.latency_ms,
            cost_usd=outcome.cost_usd,
            store=store.kind,
        )
        return final_doc
    except Exception as e:  # noqa: BLE001 - contain provider failures at run boundary
        log_event(
            "planning_failed", rev=rev, error_type=type(e).__name__, store=store.kind
        )
        if isinstance(e, ValidationError):
            err_msg = (
                "Check "
                + ", ".join(str(i["loc"][0]) for i in e.errors() if i["loc"])
                + ". Complete the request using Edit."
            )
        elif isinstance(e, BudgetGuardError):
            err_msg = f"Model spend guard active ({e}). Edit constraints manually to continue offline."
        elif type(e) is ValueError:
            err_msg = str(e)[:220]
        else:
            err_msg = "Planner unavailable. Check server configuration and retry."

        def _record_error(d: dict):
            if d["rev"] != rev:
                return
            d.update(
                error=err_msg,
                status="infeasible"
                if err_msg.startswith("Insufficient")
                else "needs clarification",
            )
            event(d, "Coordinator", err_msg)

        return store.mutate(owner, id, _record_error)


@app.post("/api/sessions/{id}/messages")
async def message(req: HTTP, id: str, x: Change):
    owner = req.state.owner

    # Read-only advisory / what-if questions on an active cart should explain without wiping the plan.
    if not x.fields and x.message.strip():
        snap = load(owner, id)
        if snap["rev"] == x.rev and not snap["order"]:
            advisory = answer_advisory_question(snap, x.message)
            if advisory:

                def _answer(d: dict):
                    check(d, x.rev)
                    d["messages"].append(x.model_dump())
                    d["explanation"] = advisory
                    d["error"] = ""
                    d["updated"] = time.time()
                    event(d, "Advisor", advisory)

                return store.mutate(owner, id, _answer)

    def _begin(d: dict):
        check(d, x.rev)
        if d.get("plan") and not d.get("prev_plan"):
            d["prev_plan"] = {
                "total": d["plan"]["total"],
                "used": d["plan"]["used"],
                "fees": d["plan"]["fees"],
            }
            d["was_approved"] = bool(d.get("approved"))
        invalidate(d)
        d.update(status="planning", updated=time.time())
        d["messages"].append(x.model_dump())
        event(d, "Coordinator", f"Planning revision {d['rev']}")

    started = store.mutate(owner, id, _begin)
    # Bounded request-scoped execution avoids Cloud Run CPU throttling killing background tasks.
    return await plan(owner, id, started["rev"], x)


@app.post("/api/sessions/{id}/upload")
async def upload_photo(
    req: HTTP,
    id: str,
    rev: Annotated[int, Form()],
    file: Annotated[UploadFile, File()],
    message: Annotated[str, Form()] = "",
):
    owner = req.state.owner
    raw = await file.read(MAX_IMAGE_BYTES + 1)
    await file.close()
    if len(raw) > MAX_IMAGE_BYTES:
        fail("Image exceeds 2 MiB size limit.", 400)
    try:
        clean_bytes, mime, meta = sanitize_image(raw)
    except ValueError as exc:
        fail(str(exc), 400)
    finally:
        raw = b""

    x = Change(rev=rev, message=(message or "")[:1200])

    def _begin(d: dict):
        check(d, x.rev)
        if d.get("plan") and not d.get("prev_plan"):
            d["prev_plan"] = {
                "total": d["plan"]["total"],
                "used": d["plan"]["used"],
                "fees": d["plan"]["fees"],
            }
            d["was_approved"] = bool(d.get("approved"))
        invalidate(d)
        d.update(status="planning", updated=time.time())
        d["messages"].append(
            {"rev": rev, "message": f"[Photo list] {x.message}".strip()}
        )
        event(
            d,
            "Coordinator",
            f"Photo validated ({meta['width']}x{meta['height']} px, EXIF stripped); parsing revision {d['rev']}",
        )

    started = store.mutate(owner, id, _begin)
    try:
        return await plan(
            owner,
            id,
            started["rev"],
            x,
            image_bytes=clean_bytes,
            image_mime=mime,
            image_meta=meta,
        )
    finally:
        # Discard photo bytes immediately after processing.
        clean_bytes = b""


@app.post("/api/sessions/{id}/confirm")
async def confirm(req: HTTP, id: str, body: Confirm):
    owner = req.state.owner

    def _begin(d: dict):
        check(d, body.rev)
        d["rev"] += 1
        d["inputs"] = body.fields.model_dump()
        d["pending_confirmation"] = None
        d["status"] = "planning"
        d["updated"] = time.time()
        d["run"] = uid()
        event(d, "Confirmation", "User confirmed extracted constraints")

    started = store.mutate(owner, id, _begin)
    try:
        return await _price_and_save(
            owner, id, started["rev"], body.fields.model_dump()
        )
    except Exception as exc:  # noqa: BLE001
        msg = (
            str(exc)[:220]
            if type(exc) is ValueError
            else "Could not price confirmed request."
        )

        def _err(d: dict):
            if d["rev"] == started["rev"]:
                d.update(
                    error=msg,
                    status="infeasible"
                    if msg.startswith("Insufficient")
                    else "needs clarification",
                )
                event(d, "Coordinator", msg)

        return store.mutate(owner, id, _err)


@app.get("/api/runs/{id}/events")
async def stream(req: HTTP, id: str, run: str, last_event_id: int = Header(0)):
    owner = req.state.owner

    async def emit():
        cursor = last_event_id
        for _ in range(500):
            d = load(owner, id)
            if d["run"] != run:
                break
            for e in d["events"][cursor:]:
                cursor = e["id"]
                yield f"id: {cursor}\ndata: {json.dumps(e)}\n\n"
            if d["status"] != "planning":
                break
            await asyncio.sleep(0.12)
        yield "event: done\ndata: {}\n\n"

    return StreamingResponse(emit(), media_type="text/event-stream")


class Approval(BaseModel):
    rev: int
    digest: str


def verify(d: dict, a: Approval) -> None:
    check(d, a.rev)
    p = d["plan"]
    if not p or p["over"] or p["expires"] <= d["minute"] or p["digest"] != a.digest:
        fail("Quote invalid. Replan.")
    fresh = quote(
        Request(**d["inputs"]),
        {
            k: b
            for k, b in d["books"].items()
            if eligible(b, d["minute"], d["inputs"]["deadline"])
        },
    )
    fresh["expires"] = p["expires"]
    if digest(d, fresh) != a.digest:
        fail("Offers changed. Replan.")


@app.post("/api/plans/{id}/approve")
def approve(req: HTTP, id: str, a: Approval):
    if id.startswith(("cmp_", "cat_", "shopify_", "sample_")):
        fail(
            "Catalog, sample, and comparison IDs cannot be approved for sandbox checkout.",
            400,
        )

    def _approve(d: dict):
        verify(d, a)
        d.update(approved=a.digest, status="approved")
        event(d, "Approval", "User approved this revision")

    return store.mutate(req.state.owner, id, _approve)


@app.post("/api/plans/{id}/checkout")
def checkout(
    req: HTTP,
    id: str,
    a: Approval,
    idempotency_key: str = Header(min_length=1, max_length=128),
):
    if id.startswith(("cmp_", "cat_", "shopify_", "sample_")):
        fail(
            "Catalog, sample, and comparison IDs cannot be used for sandbox checkout.",
            400,
        )

    def _checkout(d: dict):
        if d["order"]:
            if (
                d["order"]["key"] == idempotency_key
                and d["approved"] == a.digest
                and d["rev"] == a.rev
            ):
                return d
            fail("Already checked out")
        verify(d, a)
        if d["approved"] != a.digest:
            fail("Explicit approval required")
        receipts = {}
        for k in d["plan"]["used"]:
            MerchantAdapter(k, d["books"][k]).reserve(
                [line for line in d["plan"]["lines"] if line["merchant"] == k]
            )
            receipts[k] = k + "-" + uid()[:10].upper()
            if d.get("fault"):
                fail("Simulated failure. Transaction rolled back.")
        d.update(
            status="confirmed",
            order={
                "id": id,
                "key": idempotency_key,
                "receipts": receipts,
                "total": d["plan"]["total"],
            },
        )
        event(d, "Checkout", f"{len(receipts)} sandbox receipts recorded")
        return d

    result = store.mutate(req.state.owner, id, _checkout)
    log_event(
        "sandbox_checkout",
        rev=result["rev"],
        stores=len(result["order"]["receipts"]),
        store=store.kind,
    )
    return result


@app.get("/api/orders/{id}")
def order(req: HTTP, id: str):
    value = read(req, id)["order"]
    if not value:
        fail("No receipt", 404)
    return value


@app.get("/api/plans/{id}/ucp/{merchant}")
def export_snapshot(req: HTTP, id: str, merchant: str):
    if id.startswith(("cmp_", "cat_", "shopify_", "sample_")):
        fail(
            "Catalog, sample, and comparison IDs do not support sandbox UCP export.",
            400,
        )
    from backend.protocol import export

    d = read(req, id)
    if not d["plan"] or merchant not in d["plan"]["used"]:
        fail("No quote", 404)
    return export(d, merchant)


live_router = create_live_router(
    live_store=live_store,
    sandbox_store=store,
    provider_service=live_provider_service,
)
app.include_router(live_router)

_INTERNAL_COMPLETE_TOKEN = secrets.token_hex(24)
ucp_router, ucp_signing_identity = create_ucp_router(
    ucp_store=ucp_store,
    sandbox_store=store,
    payment_store=payment_store,
    internal_complete_token=_INTERNAL_COMPLETE_TOKEN,
    operator_auth_fn=_workshop_authorized,
)
app.include_router(ucp_router)


class SimulateScenario(BaseModel):
    scenario: Literal[
        "price_increase",
        "price_drop",
        "out_of_stock",
        "delivery_delay",
        "reoptimize",
        "reset",
    ]
    rev: int


@app.post("/api/sessions/{id}/simulate-scenario")
async def simulate_scenario(req: HTTP, id: str, body: SimulateScenario):
    """Owner-scoped sandbox repricing controls (no workshop token required; never affects real merchants)."""
    if id.startswith(("cmp_", "cat_", "shopify_", "sample_")):
        fail("Scenario simulation is only available on sandbox sessions.", 400)
    owner = req.state.owner

    def _mutate_scenario(d: dict):
        check(d, body.rev)
        if not d.get("inputs") or not d["inputs"].get("people"):
            fail("Create a procurement plan first before simulating a scenario.")
        prev_plan = d.get("plan")
        if prev_plan:
            d["prev_plan"] = {
                "total": prev_plan["total"],
                "used": prev_plan["used"],
                "fees": prev_plan["fees"],
            }
            d["was_approved"] = bool(d.get("approved"))

        prev_books = copy.deepcopy(d["books"])
        base = d.setdefault("base_books", copy.deepcopy(d["books"]))
        ov = d.setdefault("scenario_overrides", {})
        label = body.scenario
        if body.scenario == "price_increase":
            # Exact Section 9 scenario: Cocoa Corner brownie ₹30 -> ₹40
            ov.setdefault("C", {}).setdefault("items", {}).setdefault("dessert", {})[
                "price"
            ] = 4000
            d["books"] = apply_scenario_overrides(base, ov, prev_books=prev_books)
            label = "Price increase: Cocoa Corner brownie ₹30 → ₹40"
        elif body.scenario == "price_drop":
            # Citrus Market snack drops to ₹20
            ov.setdefault("B", {}).setdefault("items", {}).setdefault("snack", {})[
                "price"
            ] = 2000
            d["books"] = apply_scenario_overrides(base, ov, prev_books=prev_books)
            label = "Price drop: Citrus Market samosa → ₹20"
        elif body.scenario == "out_of_stock":
            # Garden Kitchen snack stock -> 0 (₹3,900 -> ₹4,550)
            ov.setdefault("A", {}).setdefault("items", {}).setdefault("snack", {})[
                "stock"
            ] = 0
            d["books"] = apply_scenario_overrides(base, ov, prev_books=prev_books)
            label = "Out of stock: Garden Kitchen samosa stock → 0"
        elif body.scenario == "delivery_delay":
            # Cocoa Corner ETA pushed past 4 PM (975 = 4:15 PM IST)
            ov.setdefault("C", {})["eta"] = 975
            d["books"] = apply_scenario_overrides(base, ov, prev_books=prev_books)
            label = "Delivery delay: Cocoa Corner ETA → 4:15 PM IST"
        elif body.scenario == "reset":
            fresh = seed()
            d.update(
                base_books=fresh,
                books=copy.deepcopy(fresh),
                scenario_overrides={},
                minute=720,
                fault=False,
            )
            label = "Scenario reset to baseline sandbox catalog"
        else:
            d["books"] = apply_scenario_overrides(base, ov, prev_books=prev_books)
            label = "Reoptimized basket against current sandbox quotes"

        d["rev"] += 1
        d["approved"] = None
        d["status"] = "planning"
        d["error"] = ""
        event(d, "PriceMonitor", label)
        if d.get("was_approved"):
            event(
                d,
                "Coordinator",
                "Material change detected — previous approval invalidated; fresh approval required.",
            )
        return dict(d["inputs"]), d["rev"]

    inputs, next_rev = store.mutate(owner, id, _mutate_scenario)
    return await _price_and_save(owner, id, next_rev, inputs)


shopify_router = create_shopify_router()
app.include_router(shopify_router)

payment_router = create_payment_router(
    payment_store=payment_store,
    ucp_store=ucp_store,
    sandbox_store=store,
    operator_auth_fn=_workshop_authorized,
    internal_complete_token=_INTERNAL_COMPLETE_TOKEN,
)
app.include_router(payment_router)

app.mount("/", StaticFiles(directory=ROOT / "frontend/out", html=True, check_dir=False))

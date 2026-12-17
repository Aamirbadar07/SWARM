import asyncio
import hashlib
import json
import logging
import os
import secrets
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Header, HTTPException
from fastapi import Request as HTTP
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import create_engine, text

from backend.engine import Request, parse, quote
from backend.routing import enabled, interpret
from merchants.catalog import MerchantAdapter, discover, seed

ROOT = Path(__file__).resolve().parents[1]
db = create_engine(
    os.getenv("DATABASE_URL", "sqlite:///" + (ROOT / "swarm.db").as_posix())
)
local = os.getenv("SWARM_DEPLOYED", "0") != "1"
mode = os.getenv("SWARM_MODE", "local")
app = FastAPI(title="SWARM sandbox", version="1.0")
with db.begin() as conn:
    if db.dialect.name == "sqlite":
        # WAL lets readers proceed while a checkout or plan holds the write lock.
        conn.exec_driver_sql("PRAGMA journal_mode=WAL")
    conn.exec_driver_sql(
        "CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, owner TEXT, data TEXT)"
    )
    conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS by_owner ON sessions(owner)")


def uid():
    return secrets.token_hex(16)


def fail(msg, status=409):
    raise HTTPException(status, msg)


@app.middleware("http")
async def guard(req: HTTP, call_next):
    origin = req.headers.get("origin")
    if origin and origin != os.getenv("APP_ORIGIN", str(req.base_url).rstrip("/")):
        return JSONResponse({"detail": "Invalid origin"}, 403)
    if local and req.url.hostname not in (
        "localhost",
        "127.0.0.1",
        "testserver",
        "::1",
    ):
        return JSONResponse({"detail": "Local access only"}, 403)
    owner = req.cookies.get("swarm")
    req.state.owner = owner or uid()
    res = await call_next(req)
    if not owner:
        res.set_cookie(
            "swarm", req.state.owner, httponly=True, samesite="strict", secure=not local
        )
    res.headers["Cache-Control"] = (
        "no-store" if req.url.path.startswith("/api") else "no-cache"
    )
    res.headers["X-Frame-Options"] = "DENY"
    res.headers["X-Content-Type-Options"] = "nosniff"
    res.headers["Referrer-Policy"] = "no-referrer"
    # The static Next.js export bootstraps with inline scripts, hence 'unsafe-inline'.
    # Everything else, including fetch targets, is restricted to this origin.
    res.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; "
        "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
    )
    return res


def load(owner, id):
    """Read-only fetch. Never takes the write lock."""
    with db.connect() as c:
        row = c.execute(
            text("SELECT data FROM sessions WHERE id=:i AND owner=:o"),
            {"i": id, "o": owner},
        ).scalar()
    if not row:
        fail("Session unavailable", 404)
    return json.loads(row)


@contextmanager
def edit(owner, id):
    with db.connect() as c:
        sqlite = db.dialect.name == "sqlite"
        if sqlite:
            c.exec_driver_sql("BEGIN IMMEDIATE")
        row = c.execute(
            text(
                "SELECT data FROM sessions WHERE id=:i AND owner=:o"
                + ("" if sqlite else " FOR UPDATE")
            ),
            {"i": id, "o": owner},
        ).scalar()
        if not row:
            fail("Session unavailable", 404)
        d = json.loads(row)
        yield d
        c.execute(
            text("UPDATE sessions SET data=:d WHERE id=:i"),
            {"i": id, "d": json.dumps(d)},
        )
        c.commit()


def invalidate(d):
    d.update(
        rev=d["rev"] + 1,
        plan=None,
        approved=None,
        status="draft",
        events=[],
        error="",
        run=uid(),
    )


def event(d, agent, message):
    d["events"].append(
        {
            "id": len(d["events"]) + 1,
            "agent": agent,
            "message": message,
            "at": int(time.time() * 1000),
        }
    )


@app.get("/api/health")
def health():
    try:
        with db.connect() as c:
            c.exec_driver_sql("SELECT 1")
    except Exception:  # noqa: BLE001 - report state only, never driver details
        return JSONResponse({"sandbox": True, "database": "unavailable"}, 503)
    return {
        "mode": mode,
        "controls": local,
        "sandbox": True,
        "database": "ok",
        "providers": enabled() if mode == "auto" else [],
    }


@app.post("/api/sessions")
def create(req: HTTP):
    d = {
        "id": uid(),
        "rev": 0,
        "books": seed(),
        "minute": 720,
        "inputs": {},
        "messages": [],
        "order": None,
        "mode": mode,
        "controls": local,
        "updated": time.time(),
    }
    invalidate(d)
    with db.begin() as c:
        c.execute(
            text("INSERT INTO sessions VALUES (:i,:o,:d)"),
            {"i": d["id"], "o": req.state.owner, "d": json.dumps(d)},
        )
    return d


@app.get("/api/sessions")
def history(req: HTTP):
    with db.connect() as c:
        data = [
            json.loads(x)
            for x in c.execute(
                text("SELECT data FROM sessions WHERE owner=:o"),
                {"o": req.state.owner},
            ).scalars()
        ]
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


def stale(d):
    return d["status"] == "planning" and time.time() - d["updated"] > 60


@app.get("/api/sessions/{id}")
def read(req: HTTP, id: str):
    d = load(req.state.owner, id)
    if stale(d):
        with edit(req.state.owner, id) as d:
            if stale(d):  # re-check under the lock; another request may have won
                # Supersede the interrupted run so late completions cannot write back.
                d["rev"] += 1
                d.update(
                    status="needs clarification",
                    error="Planning was interrupted. Your previous details are saved. Select Edit to review your budget and recalculate.",
                )
                event(d, "Coordinator", "Interrupted run recovered")
    d["mode"] = mode
    return d


@app.get("/api/merchants")
def catalogs(req: HTTP, id: str):
    return read(req, id)["books"]


class Change(BaseModel):
    rev: int
    message: str = Field(default="", max_length=1200)
    fields: Request | None = None


class Control(BaseModel):
    rev: int
    kind: Literal["stock", "outage", "advance", "reset", "price", "fault"]
    merchant: Literal["A", "B", "C"] = "A"
    category: Literal["snack", "beverage", "dessert"] = "snack"
    value: int = Field(default=0, ge=0, le=10000)


def check(d, rev):
    if d["order"]:
        fail("Order complete. Start a new session.")
    if d["rev"] != rev:
        fail("This request changed. Reload the latest version.")


def digest(d, p):
    return hashlib.sha256(
        json.dumps(
            [d["id"], d["rev"], d["inputs"], d["books"], p], sort_keys=True
        ).encode()
    ).hexdigest()


@app.post("/api/sessions/{id}/controls")
def control(req: HTTP, id: str, x: Control):
    if not local:
        fail("Disabled", 403)
    with edit(req.state.owner, id) as d:
        check(d, x.rev)
        b = d["books"][x.merchant]
        if x.kind == "reset":
            d.update(books=seed(), minute=720, fault=False)
        elif x.kind == "advance":
            d["minute"] += 10
        elif x.kind == "fault":
            d["fault"] = not d.get("fault")
        elif x.kind == "outage":
            b["online"] = not b["online"]
        else:
            b["items"][x.category][x.kind] = x.value
            b["version"] += 1
        invalidate(d)
        return d


tasks = set()


@app.post("/api/sessions/{id}/messages")
async def message(req: HTTP, id: str, x: Change):
    owner = req.state.owner
    with edit(owner, id) as d:
        check(d, x.rev)
        invalidate(d)
        d.update(status="planning", updated=time.time())
        d["messages"].append(x.model_dump())
        event(d, "Coordinator", f"Planning revision {d['rev']}")
    task = asyncio.create_task(plan(owner, id, d["rev"], x))
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    return d


def eligible(book, minute, deadline):
    return book["online"] and minute < book["eta"] < deadline


async def plan(owner, id, rev, x):
    try:
        with edit(owner, id) as d:
            if d["rev"] != rev:
                return
            prev = d["inputs"]
        source = "Structured form" if x.fields else mode + " interpretation"
        if x.fields:
            values = x.fields.model_dump()
        elif mode == "local":
            values = parse(x.message, prev)
        elif mode == "auto":
            values, source = await interpret(x.message, prev)
        elif mode == "gemini":
            from backend.live import extract

            values = await asyncio.wait_for(extract(x.message, prev), 45)
        else:
            raise ValueError("Unknown SWARM_MODE")
        with edit(owner, id) as d:
            if d["rev"] != rev:
                return
            d["inputs"] = values
            event(
                d,
                "Requirements",
                source,
            )
        r = Request.model_validate(values)
        if not r.vegetarian:
            raise ValueError("Only vegetarian requests supported")
        if len(set(r.categories)) != len(r.categories):
            raise ValueError("Duplicate categories")
        books = await discover(d["books"])
        with edit(owner, id) as d:
            if d["rev"] != rev:
                return
            event(d, "Discovery", f"{len(books)} of 3 stores responded")
            for k, b in d["books"].items():
                result = (
                    "offline"
                    if k not in books
                    else (
                        "late"
                        if not eligible(b, d["minute"], r.deadline)
                        else "eligible"
                    )
                )
                event(d, "Comparison", b["name"] + " · " + result)
                if result != "eligible":
                    books.pop(k, None)
        p = quote(r, books)
        with edit(owner, id) as d:
            if d["rev"] != rev:
                return
            p["expires"] = d["minute"] + 10
            p["digest"] = digest(d, p)
            d.update(plan=p, status="infeasible" if p["over"] else "awaiting approval")
            event(d, "Optimizer", f"Minimum ₹{p['total'] / 100:,.2f} including fees")
            event(
                d,
                "Validation",
                "Budget exceeded" if p["over"] else "Stock, cost and deadline checked",
            )
    except Exception as e:  # noqa: BLE001 - contain provider failures at run boundary
        logging.getLogger(__name__).warning(
            "planning_failed rev=%s type=%s", rev, type(e).__name__
        )
        with edit(owner, id) as d:
            if d["rev"] != rev:
                return
            if isinstance(e, ValidationError):
                msg = (
                    "Check "
                    + ", ".join(str(i["loc"][0]) for i in e.errors() if i["loc"])
                    + ". Complete the request using Edit."
                )
            elif type(e) is ValueError:
                msg = str(e)[:220]
            else:
                msg = "Planner unavailable. Check server configuration and retry."
            d.update(
                error=msg,
                status="infeasible"
                if msg.startswith("Insufficient")
                else "needs clarification",
            )
            event(d, "Coordinator", msg)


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


def verify(d, a):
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
    with edit(req.state.owner, id) as d:
        verify(d, a)
        d.update(approved=a.digest, status="approved")
        event(d, "Approval", "User approved this revision")
        return d


@app.post("/api/plans/{id}/checkout")
def checkout(
    req: HTTP,
    id: str,
    a: Approval,
    idempotency_key: str = Header(min_length=1, max_length=128),
):
    with edit(req.state.owner, id) as d:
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


@app.get("/api/orders/{id}")
def order(req: HTTP, id: str):
    value = read(req, id)["order"]
    if not value:
        fail("No receipt", 404)
    return value


@app.get("/api/plans/{id}/ucp/{merchant}")
def export_snapshot(req: HTTP, id: str, merchant: str):
    from backend.protocol import export

    d = read(req, id)
    if not d["plan"] or merchant not in d["plan"]["used"]:
        fail("No quote", 404)
    return export(d, merchant)


app.mount("/", StaticFiles(directory=ROOT / "frontend/out", html=True, check_dir=False))

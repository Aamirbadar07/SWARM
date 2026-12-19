"""Durable session persistence (SQLite WAL / PostgreSQL / Cloud Firestore) and atomic spend guard."""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[1]

# Standard Gemini platform pricing in micro-USD per 1M tokens (global baseline).
# Non-global regional endpoints apply a 1.1x multiplier per Google Cloud pricing.
MODEL_RATES_MICROS: dict[str, tuple[int, int]] = {
    "gemini-4-hydrogen": (1_500_000, 7_500_000),
    "gemini-4-neon": (3_000_000, 15_000_000),
    "gemini-3.5-flash-lite": (100_000, 400_000),
}
DEFAULT_RATE_MICROS = (3_000_000, 15_000_000)


class BudgetGuardError(RuntimeError):
    """Raised when a paid model call is blocked by spend caps, kill switch, or fail-closed store error."""


def estimate_cost_micros(
    model: str,
    input_tokens: int,
    output_tokens: int,
    *,
    location: str | None = None,
) -> int:
    in_rate, out_rate = MODEL_RATES_MICROS.get(model, DEFAULT_RATE_MICROS)
    loc = (location or os.getenv("GOOGLE_CLOUD_LOCATION") or "global").strip().lower()
    mult = 1.0 if loc == "global" else 1.1
    raw = (input_tokens * in_rate + output_tokens * out_rate) / 1_000_000
    return max(1, int(round(raw * mult))) if (input_tokens or output_tokens) else 0


def kill_switch_active() -> bool:
    return os.getenv("SWARM_MODEL_KILL_SWITCH", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def _caps() -> tuple[int, int, int]:
    daily_calls = int(os.getenv("SWARM_DAILY_CALL_CAP", "80"))
    monthly_usd = float(os.getenv("SWARM_MONTHLY_USD_CAP", "3.50"))
    session_calls = int(os.getenv("SWARM_SESSION_CALL_CAP", "12"))
    return daily_calls, int(round(monthly_usd * 1_000_000)), session_calls


def _period_keys(now: datetime | None = None) -> tuple[str, str]:
    dt = now or datetime.now(UTC)
    return f"day:{dt:%Y-%m-%d}", f"month:{dt:%Y-%m}"


class SqlStore:
    kind = "sqlite"

    def __init__(self, url: str):
        self.url = url
        self.engine = create_engine(url)
        self.kind = self.engine.dialect.name
        with self.engine.begin() as conn:
            if self.kind == "sqlite":
                # WAL lets readers proceed while a checkout or plan holds the write lock.
                conn.exec_driver_sql("PRAGMA journal_mode=WAL")
            conn.exec_driver_sql(
                "CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, owner TEXT, data TEXT)"
            )
            conn.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS by_owner ON sessions(owner)"
            )
            conn.exec_driver_sql(
                """CREATE TABLE IF NOT EXISTS usage_limits(
                    period TEXT PRIMARY KEY,
                    calls INTEGER NOT NULL DEFAULT 0,
                    reserved_micros INTEGER NOT NULL DEFAULT 0,
                    actual_micros INTEGER NOT NULL DEFAULT 0,
                    input_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0
                )"""
            )

    def health(self) -> None:
        with self.engine.connect() as c:
            c.exec_driver_sql("SELECT 1")

    def create(self, owner: str, doc: dict) -> None:
        with self.engine.begin() as c:
            c.execute(
                text("INSERT INTO sessions VALUES (:i,:o,:d)"),
                {"i": doc["id"], "o": owner, "d": json.dumps(doc)},
            )

    def load(self, owner: str, sid: str) -> dict:
        with self.engine.connect() as c:
            row = c.execute(
                text("SELECT data FROM sessions WHERE id=:i AND owner=:o"),
                {"i": sid, "o": owner},
            ).scalar()
        if not row:
            raise HTTPException(404, "Session unavailable")
        return json.loads(row)

    def list_by_owner(self, owner: str) -> list[dict]:
        with self.engine.connect() as c:
            rows = c.execute(
                text("SELECT data FROM sessions WHERE owner=:o"), {"o": owner}
            ).scalars()
            return [json.loads(x) for x in rows]

    @contextmanager
    def edit(self, owner: str, sid: str):
        with self.engine.connect() as c:
            sqlite = self.engine.dialect.name == "sqlite"
            if sqlite:
                c.exec_driver_sql("BEGIN IMMEDIATE")
            row = c.execute(
                text(
                    "SELECT data FROM sessions WHERE id=:i AND owner=:o"
                    + ("" if sqlite else " FOR UPDATE")
                ),
                {"i": sid, "o": owner},
            ).scalar()
            if not row:
                raise HTTPException(404, "Session unavailable")
            d = json.loads(row)
            yield d
            c.execute(
                text("UPDATE sessions SET data=:d WHERE id=:i"),
                {"i": sid, "d": json.dumps(d)},
            )
            c.commit()

    def mutate(self, owner: str, sid: str, fn):
        with self.edit(owner, sid) as d:
            result = fn(d)
            return d if result is None else result

    def reserve_quota(
        self,
        *,
        model: str,
        worst_case_micros: int,
        session_id: str | None = None,
    ) -> dict:
        if kill_switch_active():
            raise BudgetGuardError("Model kill switch is active")
        daily_cap, monthly_cap_micros, session_cap = _caps()
        day_key, month_key = _period_keys()
        sess_key = f"sess:{session_id}" if session_id else None
        try:
            with self.engine.connect() as c:
                sqlite = self.engine.dialect.name == "sqlite"
                if sqlite:
                    c.exec_driver_sql("BEGIN IMMEDIATE")

                def _get(period: str) -> tuple[int, int, int]:
                    q = (
                        "SELECT calls, reserved_micros, actual_micros FROM usage_limits WHERE period=:p"
                        + ("" if sqlite else " FOR UPDATE")
                    )
                    r = c.execute(text(q), {"p": period}).fetchone()
                    if r is None:
                        c.execute(
                            text(
                                "INSERT INTO usage_limits(period,calls,reserved_micros,actual_micros,input_tokens,output_tokens)"
                                " VALUES (:p,0,0,0,0,0)"
                            ),
                            {"p": period},
                        )
                        return 0, 0, 0
                    return int(r[0]), int(r[1]), int(r[2])

                d_calls, _, _ = _get(day_key)
                if d_calls + 1 > daily_cap:
                    c.rollback()
                    raise BudgetGuardError(
                        f"Daily model call cap reached ({daily_cap})"
                    )

                _, m_res, m_act = _get(month_key)
                if m_res + m_act + worst_case_micros > monthly_cap_micros:
                    c.rollback()
                    raise BudgetGuardError(
                        f"Monthly model spend cap reached (${monthly_cap_micros / 1_000_000:.2f})"
                    )

                if sess_key:
                    s_calls, _, _ = _get(sess_key)
                    if s_calls + 1 > session_cap:
                        c.rollback()
                        raise BudgetGuardError(
                            f"Per-session model rate cap reached ({session_cap})"
                        )
                    c.execute(
                        text("UPDATE usage_limits SET calls=calls+1 WHERE period=:p"),
                        {"p": sess_key},
                    )

                c.execute(
                    text(
                        "UPDATE usage_limits SET calls=calls+1, reserved_micros=reserved_micros+:r WHERE period=:p"
                    ),
                    {"p": day_key, "r": worst_case_micros},
                )
                c.execute(
                    text(
                        "UPDATE usage_limits SET calls=calls+1, reserved_micros=reserved_micros+:r WHERE period=:p"
                    ),
                    {"p": month_key, "r": worst_case_micros},
                )
                c.commit()
        except BudgetGuardError:
            raise
        except Exception as exc:  # noqa: BLE001 - fail closed when spend verification fails
            raise BudgetGuardError(
                "Spend verification unavailable (fail-closed)"
            ) from exc
        return {
            "day_key": day_key,
            "month_key": month_key,
            "reserved_micros": worst_case_micros,
            "model": model,
        }

    def settle_usage(
        self,
        reservation: dict,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        actual_micros: int = 0,
    ) -> None:
        reserved = int(reservation.get("reserved_micros", 0))
        try:
            with self.engine.connect() as c:
                if self.engine.dialect.name == "sqlite":
                    c.exec_driver_sql("BEGIN IMMEDIATE")
                for key in (reservation["day_key"], reservation["month_key"]):
                    c.execute(
                        text(
                            "UPDATE usage_limits SET "
                            "reserved_micros=MAX(0, reserved_micros-:r), "
                            "actual_micros=actual_micros+:a, "
                            "input_tokens=input_tokens+:it, "
                            "output_tokens=output_tokens+:ot "
                            "WHERE period=:p"
                        ),
                        {
                            "p": key,
                            "r": reserved,
                            "a": actual_micros,
                            "it": input_tokens,
                            "ot": output_tokens,
                        },
                    )
                c.commit()
        except Exception:  # noqa: BLE001 - never crash caller on post-call settlement
            return

    def usage_summary(self) -> dict:
        daily_cap, monthly_cap_micros, _ = _caps()
        day_key, month_key = _period_keys()
        out = {
            "daily_calls": 0,
            "daily_call_cap": daily_cap,
            "monthly_usd": 0.0,
            "monthly_usd_cap": round(monthly_cap_micros / 1_000_000, 2),
            "kill_switch": kill_switch_active(),
        }
        try:
            with self.engine.connect() as c:
                d = c.execute(
                    text("SELECT calls FROM usage_limits WHERE period=:p"),
                    {"p": day_key},
                ).scalar()
                m = c.execute(
                    text(
                        "SELECT reserved_micros, actual_micros FROM usage_limits WHERE period=:p"
                    ),
                    {"p": month_key},
                ).fetchone()
            if d is not None:
                out["daily_calls"] = int(d)
            if m is not None:
                out["monthly_usd"] = round((int(m[0]) + int(m[1])) / 1_000_000, 4)
        except Exception:  # noqa: BLE001
            out["status"] = "unavailable"
        return out


class FirestoreStore:
    """Durable transactional Cloud Firestore store (Native mode, Always Free compatible)."""

    kind = "firestore"

    def __init__(
        self,
        *,
        project: str | None = None,
        database: str = "(default)",
        client=None,
    ):
        if client is not None:
            self.client = client
        else:
            from google.cloud import firestore

            self.client = firestore.Client(
                project=project or os.getenv("GOOGLE_CLOUD_PROJECT") or None,
                database=database,
            )
        self.sessions_col = os.getenv("SWARM_FS_SESSIONS", "swarm_sessions")
        self.usage_col = os.getenv("SWARM_FS_USAGE", "swarm_usage")

    def health(self) -> None:
        # Lightweight 1-doc read on usage sentinel verifies Firestore connectivity + IAM.
        self.client.collection(self.usage_col).document("_health").get()

    def create(self, owner: str, doc: dict) -> None:
        self.client.collection(self.sessions_col).document(doc["id"]).set(
            {
                "owner": owner,
                "updated": doc["updated"],
                "data": json.dumps(doc),
            }
        )

    def load(self, owner: str, sid: str) -> dict:
        snap = self.client.collection(self.sessions_col).document(sid).get()
        if not snap.exists:
            raise HTTPException(404, "Session unavailable")
        payload = snap.to_dict() or {}
        if payload.get("owner") != owner:
            raise HTTPException(404, "Session unavailable")
        return json.loads(payload["data"])

    def list_by_owner(self, owner: str) -> list[dict]:
        from google.cloud.firestore_v1.base_query import FieldFilter

        snaps = (
            self.client.collection(self.sessions_col)
            .where(filter=FieldFilter("owner", "==", owner))
            .stream()
        )
        return [json.loads(s.to_dict()["data"]) for s in snaps if s.exists]

    def mutate(self, owner: str, sid: str, fn):
        from google.cloud import firestore

        ref = self.client.collection(self.sessions_col).document(sid)
        txn = self.client.transaction()

        @firestore.transactional
        def _run(transaction):
            snap = ref.get(transaction=transaction)
            if not snap.exists:
                raise HTTPException(404, "Session unavailable")
            payload = snap.to_dict() or {}
            if payload.get("owner") != owner:
                raise HTTPException(404, "Session unavailable")
            d = json.loads(payload["data"])
            result = fn(d)
            transaction.set(
                ref,
                {
                    "owner": owner,
                    "updated": d.get("updated", payload.get("updated", 0)),
                    "data": json.dumps(d),
                },
            )
            return d if result is None else result

        return _run(txn)

    @contextmanager
    def edit(self, owner: str, sid: str):
        # Context-manager fallback for legacy callers; production mutations use mutate().
        d = self.load(owner, sid)
        yield d
        self.client.collection(self.sessions_col).document(sid).set(
            {
                "owner": owner,
                "updated": d.get("updated", 0),
                "data": json.dumps(d),
            }
        )

    def reserve_quota(
        self,
        *,
        model: str,
        worst_case_micros: int,
        session_id: str | None = None,
    ) -> dict:
        if kill_switch_active():
            raise BudgetGuardError("Model kill switch is active")
        daily_cap, monthly_cap_micros, session_cap = _caps()
        day_key, month_key = _period_keys()
        sess_key = f"sess:{session_id}" if session_id else None
        try:
            from google.cloud import firestore

            col = self.client.collection(self.usage_col)
            day_ref = col.document(day_key)
            month_ref = col.document(month_key)
            sess_ref = col.document(sess_key) if sess_key else None
            txn = self.client.transaction()

            @firestore.transactional
            def _reserve(transaction):
                d_snap = day_ref.get(transaction=transaction)
                m_snap = month_ref.get(transaction=transaction)
                s_snap = sess_ref.get(transaction=transaction) if sess_ref else None

                d_doc = d_snap.to_dict() if d_snap.exists else {}
                m_doc = m_snap.to_dict() if m_snap.exists else {}
                s_doc = s_snap.to_dict() if (s_snap and s_snap.exists) else {}

                d_calls = int(d_doc.get("calls", 0))
                if d_calls + 1 > daily_cap:
                    raise BudgetGuardError(
                        f"Daily model call cap reached ({daily_cap})"
                    )

                m_res = int(m_doc.get("reserved_micros", 0))
                m_act = int(m_doc.get("actual_micros", 0))
                if m_res + m_act + worst_case_micros > monthly_cap_micros:
                    raise BudgetGuardError(
                        f"Monthly model spend cap reached (${monthly_cap_micros / 1_000_000:.2f})"
                    )

                if sess_ref:
                    s_calls = int(s_doc.get("calls", 0))
                    if s_calls + 1 > session_cap:
                        raise BudgetGuardError(
                            f"Per-session model rate cap reached ({session_cap})"
                        )
                    transaction.set(
                        sess_ref,
                        {"calls": s_calls + 1},
                        merge=True,
                    )

                transaction.set(
                    day_ref,
                    {
                        "calls": d_calls + 1,
                        "reserved_micros": int(d_doc.get("reserved_micros", 0))
                        + worst_case_micros,
                        "actual_micros": int(d_doc.get("actual_micros", 0)),
                        "input_tokens": int(d_doc.get("input_tokens", 0)),
                        "output_tokens": int(d_doc.get("output_tokens", 0)),
                    },
                )
                transaction.set(
                    month_ref,
                    {
                        "calls": int(m_doc.get("calls", 0)) + 1,
                        "reserved_micros": m_res + worst_case_micros,
                        "actual_micros": m_act,
                        "input_tokens": int(m_doc.get("input_tokens", 0)),
                        "output_tokens": int(m_doc.get("output_tokens", 0)),
                    },
                )

            _reserve(txn)
        except BudgetGuardError:
            raise
        except Exception as exc:  # noqa: BLE001 - fail closed on Firestore errors
            raise BudgetGuardError(
                "Spend verification unavailable (fail-closed)"
            ) from exc
        return {
            "day_key": day_key,
            "month_key": month_key,
            "reserved_micros": worst_case_micros,
            "model": model,
        }

    def settle_usage(
        self,
        reservation: dict,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        actual_micros: int = 0,
    ) -> None:
        reserved = int(reservation.get("reserved_micros", 0))
        try:
            from google.cloud import firestore

            col = self.client.collection(self.usage_col)
            refs = [
                col.document(reservation["day_key"]),
                col.document(reservation["month_key"]),
            ]
            txn = self.client.transaction()

            @firestore.transactional
            def _settle(transaction):
                snaps = [r.get(transaction=transaction) for r in refs]
                for ref, snap in zip(refs, snaps, strict=True):
                    doc = snap.to_dict() if snap.exists else {}
                    transaction.set(
                        ref,
                        {
                            "calls": int(doc.get("calls", 0)),
                            "reserved_micros": max(
                                0, int(doc.get("reserved_micros", 0)) - reserved
                            ),
                            "actual_micros": int(doc.get("actual_micros", 0))
                            + actual_micros,
                            "input_tokens": int(doc.get("input_tokens", 0))
                            + input_tokens,
                            "output_tokens": int(doc.get("output_tokens", 0))
                            + output_tokens,
                        },
                    )

            _settle(txn)
        except Exception:  # noqa: BLE001
            return

    def usage_summary(self) -> dict:
        daily_cap, monthly_cap_micros, _ = _caps()
        day_key, month_key = _period_keys()
        out = {
            "daily_calls": 0,
            "daily_call_cap": daily_cap,
            "monthly_usd": 0.0,
            "monthly_usd_cap": round(monthly_cap_micros / 1_000_000, 2),
            "kill_switch": kill_switch_active(),
        }
        try:
            col = self.client.collection(self.usage_col)
            d_snap = col.document(day_key).get()
            m_snap = col.document(month_key).get()
            if d_snap.exists:
                out["daily_calls"] = int((d_snap.to_dict() or {}).get("calls", 0))
            if m_snap.exists:
                md = m_snap.to_dict() or {}
                out["monthly_usd"] = round(
                    (
                        int(md.get("reserved_micros", 0))
                        + int(md.get("actual_micros", 0))
                    )
                    / 1_000_000,
                    4,
                )
        except Exception:  # noqa: BLE001
            out["status"] = "unavailable"
        return out


def build_store() -> SqlStore | FirestoreStore:
    db_url = os.getenv("DATABASE_URL", "sqlite:///" + (ROOT / "swarm.db").as_posix())
    store_kind = os.getenv("SWARM_STORE", "").strip().lower()
    if store_kind == "firestore" or db_url.startswith("firestore://"):
        db_name = db_url.removeprefix("firestore://").strip("/") or "(default)"
        if db_name == "default":
            db_name = "(default)"
        return FirestoreStore(database=db_name)
    return SqlStore(db_url)

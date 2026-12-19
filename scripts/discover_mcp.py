"""Opt-in, redacted read-only MCP capability discovery CLI.

Usage (two ways — NEVER pass tokens on CLI):
  1. Using a token already stored by SWARM's local OAuth flow:
     .runtime\\Scripts\\python.exe scripts\\discover_mcp.py --provider zepto --from-local-store --yes
  2. Using an explicit environment variable:
     $env:SWARM_DISCOVERY_TOKEN = "<your_oauth_access_token>"
     .runtime\\Scripts\\python.exe scripts\\discover_mcp.py --provider zepto --yes

Prints ONLY sanitized tool names, read-only/destructive annotations, and JSON Schema property keys.
Never calls any tool, never writes to any cart, and never prints tokens or user data.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

from backend.live_store import decrypt_secret_payload
from backend.mcp_providers import (
    FORBIDDEN_TOOL_RE,
    TRUSTED_PROVIDER_ENDPOINTS,
    StreamableHttpMcpTransport,
)


def _load_token_from_local_store(provider: str) -> str:
    db_url = os.getenv("DATABASE_URL", "sqlite:///" + (ROOT / "swarm.db").as_posix())
    engine = create_engine(db_url)
    with engine.connect() as c:
        row = c.execute(
            text(
                "SELECT token_enc FROM live_connections"
                " WHERE provider=:p AND status='connected' AND token_enc IS NOT NULL"
                " ORDER BY updated DESC LIMIT 1"
            ),
            {"p": provider},
        ).scalar()
    if not row:
        raise RuntimeError(
            f"No active local {provider} connection found in {db_url}. Connect via SWARM UI first."
        )
    tok = decrypt_secret_payload(str(row))
    access = str(tok.get("access_token") or "").strip()
    if not access:
        raise RuntimeError(f"Stored {provider} connection has no access_token.")
    return access


async def _run(provider: str, token: str) -> int:
    transport = StreamableHttpMcpTransport()
    tools = await transport.initialize_and_list_tools(
        provider=provider,  # type: ignore[arg-type]
        endpoint=TRUSTED_PROVIDER_ENDPOINTS[provider],  # type: ignore[index]
        access_token=token,
        timeout_s=10.0,
    )
    summary = []
    for t in tools:
        props = sorted((t.input_schema.get("properties") or {}).keys())
        req = list(t.input_schema.get("required") or [])
        blocked = bool(FORBIDDEN_TOOL_RE.search(t.name))
        summary.append(
            {
                "name": t.name,
                "blocked_by_readonly_guard": blocked,
                "readOnlyHint": t.read_only_hint,
                "destructiveHint": t.destructive_hint,
                "required_params": req,
                "param_keys": props,
                "input_schema": t.input_schema,
            }
        )
    print(
        json.dumps(
            {
                "provider": provider,
                "endpoint": TRUSTED_PROVIDER_ENDPOINTS[provider],  # type: ignore[index]
                "tools_count": len(summary),
                "tools": summary,
            },
            indent=2,
        )
    )
    return 0


def main() -> int:
    load_dotenv(ROOT / ".env", override=False)
    ap = argparse.ArgumentParser(
        description="Opt-in read-only MCP tools/list inspector"
    )
    ap.add_argument("--provider", choices=["instamart", "zepto"], required=True)
    ap.add_argument(
        "--from-local-store",
        action="store_true",
        help="Read the encrypted access token from SWARM's local SQLite store (never prints token).",
    )
    ap.add_argument(
        "--yes",
        action="store_true",
        help="Explicit opt-in required before making a live network request.",
    )
    args = ap.parse_args()
    if not args.yes:
        print(
            "Pass --yes to confirm an opt-in live tools/list discovery call.",
            file=sys.stderr,
        )
        return 2
    if args.from_local_store:
        try:
            token = _load_token_from_local_store(args.provider)
        except Exception as exc:  # noqa: BLE001
            print(str(exc), file=sys.stderr)
            return 1
    else:
        token = os.getenv("SWARM_DISCOVERY_TOKEN", "").strip()
        if not token:
            print(
                "Set SWARM_DISCOVERY_TOKEN or pass --from-local-store (never pass tokens as CLI flags).",
                file=sys.stderr,
            )
            return 2
    return asyncio.run(_run(args.provider, token))


if __name__ == "__main__":
    raise SystemExit(main())

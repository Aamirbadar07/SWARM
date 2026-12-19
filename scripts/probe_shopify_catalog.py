"""Isolated, opt-in read-only probe for Shopify Global Catalog MCP.

Never imported by normal offline tests. Prints ONLY safe summary metrics (no raw catalog dumps,
no credentials, no personal addresses).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import httpx

MCP_ENDPOINT = "https://catalog.shopify.com/api/ucp/mcp"
DEFAULT_EXAMPLE_PROFILE = (
    "https://shopify.dev/ucp/agent-profiles/examples/2026-08-25/"
    "valid-with-capabilities.json"
)
IST = timezone(timedelta(hours=5, minutes=30), "IST")


def _parse_mcp_body(resp: httpx.Response) -> dict:
    ct = resp.headers.get("content-type", "")
    if "application/json" in ct:
        return resp.json()
    if "text/event-stream" in ct:
        last = {}
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                payload = line[5:].strip()
                if payload:
                    last = json.loads(payload)
        return last
    return json.loads(resp.text)


def _rpc(
    client: httpx.Client, method: str, params: dict, req_id: int
) -> tuple[int, float, dict, str | None]:
    t0 = time.perf_counter()
    resp = client.post(
        MCP_ENDPOINT,
        json={"jsonrpc": "2.0", "id": req_id, "method": method, "params": params},
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "SWARM-Catalog-Probe/1.0",
        },
    )
    ms = round((time.perf_counter() - t0) * 1000, 1)
    retry_after = resp.headers.get("retry-after")
    if resp.status_code != 200:
        return resp.status_code, ms, {}, retry_after
    return resp.status_code, ms, _parse_mcp_body(resp), retry_after


def _extract_sc(envelope: dict) -> tuple[dict | None, str | None]:
    if "error" in envelope:
        err = envelope["error"] or {}
        return None, f"jsonrpc_error:{err.get('code', 'unknown')}"
    result = envelope.get("result") or {}
    if result.get("isError"):
        return None, "tool_is_error"
    sc = result.get("structuredContent")
    if isinstance(sc, dict):
        return sc, None
    for blk in result.get("content") or []:
        if isinstance(blk, dict) and blk.get("type") == "text":
            try:
                parsed = json.loads(blk["text"])
                if isinstance(parsed, dict):
                    return parsed, None
            except ValueError:
                continue
    return None, "missing_structured_content"


def _is_valid_https_url(raw: str | None) -> bool:
    if not raw or not isinstance(raw, str):
        return False
    p = urlparse(raw)
    return (
        p.scheme == "https"
        and bool(p.netloc)
        and p.hostname not in ("localhost", "127.0.0.1")
    )


def probe_query(
    client: httpx.Client,
    *,
    query: str,
    country: str,
    postal_code: str,
    currency: str,
    ships_from_country: str | None,
    profile_url: str,
    limit: int,
    do_lookup: bool,
    req_base: int,
) -> dict:
    filters: dict = {
        "available": True,
        "ships_to": {
            "country": country,
            **({"postal_code": postal_code} if postal_code else {}),
        },
    }
    if ships_from_country:
        filters["ships_from"] = [{"country": ships_from_country}]
    ctx: dict = {"address_country": country, "currency": currency}
    if postal_code:
        ctx["postal_code"] = postal_code

    status, latency_ms, env, retry_after = _rpc(
        client,
        "tools/call",
        {
            "name": "search_catalog",
            "arguments": {
                "meta": {"ucp-agent": {"profile": profile_url}},
                "catalog": {
                    "query": query,
                    "context": ctx,
                    "filters": filters,
                    "pagination": {"limit": limit},
                },
            },
        },
        req_base,
    )
    now_ist = datetime.now(IST).isoformat(timespec="seconds")
    if status != 200:
        return {
            "checked_at_ist": now_ist,
            "query": query,
            "http_status": status,
            "latency_ms": latency_ms,
            "retry_after": retry_after,
            "error_class": f"http_{status}",
        }
    sc, err = _extract_sc(env)
    if err or sc is None:
        return {
            "checked_at_ist": now_ist,
            "query": query,
            "http_status": status,
            "latency_ms": latency_ms,
            "error_class": err or "parse_error",
        }

    ucp = sc.get("ucp") or {}
    products = sc.get("products") or []
    currencies: Counter[str] = Counter()
    sellers_target_ccy: set[str] = set()
    variant_ids: set[str] = set()
    valid_https_urls = 0
    with_shipping_estimate = 0
    with_delivery_dates = 0
    first_pid = None
    first_vid = None

    for prod in products:
        if first_pid is None and prod.get("id"):
            first_pid = str(prod["id"])
        for v in prod.get("variants") or []:
            vid = str(v.get("id") or "")
            if vid:
                variant_ids.add(vid)
                if first_vid is None:
                    first_vid = vid
            pr = v.get("price") or {}
            ccy = str(pr.get("currency") or "UNKNOWN")
            currencies[ccy] += 1
            if _is_valid_https_url(v.get("url")):
                valid_https_urls += 1
            sel = v.get("seller") or {}
            sid = str(sel.get("id") or sel.get("domain") or "").strip()
            if (
                ccy == currency
                and (v.get("availability") or {}).get("available") is True
                and sid
            ):
                sellers_target_ccy.add(sid)
            ful = v.get("fulfillment") or {}
            has_fee = False
            has_dates = False
            for m in ful.get("methods") or []:
                for o in m.get("options") or []:
                    tot = o.get("total") or {}
                    if (
                        isinstance(tot.get("amount"), int)
                        and tot.get("currency") == currency
                    ):
                        has_fee = True
                    if o.get("earliest_fulfillment_time") or o.get(
                        "latest_fulfillment_time"
                    ):
                        has_dates = True
            if has_fee:
                with_shipping_estimate += 1
            if has_dates:
                with_delivery_dates += 1

    out: dict = {
        "checked_at_ist": now_ist,
        "query": query,
        "country": country,
        "postal_code": postal_code or None,
        "ships_from_country": ships_from_country,
        "http_status": status,
        "latency_ms": latency_ms,
        "ucp_version": ucp.get("version"),
        "capabilities": sorted((ucp.get("capabilities") or {}).keys()),
        "products_returned": len(products),
        "distinct_variants": len(variant_ids),
        "currencies": dict(currencies),
        "valid_target_ccy_sellers": len(sellers_target_ccy),
        "valid_https_merchant_urls": valid_https_urls,
        "variants_with_shipping_estimate": with_shipping_estimate,
        "variants_with_delivery_dates": with_delivery_dates,
        "error_class": None,
    }

    if do_lookup and first_pid:
        gp_st, gp_ms, gp_env, _ = _rpc(
            client,
            "tools/call",
            {
                "name": "get_product",
                "arguments": {
                    "meta": {"ucp-agent": {"profile": profile_url}},
                    "catalog": {"id": first_pid, "context": ctx, "filters": filters},
                },
            },
            req_base + 1,
        )
        _, gp_err = _extract_sc(gp_env) if gp_st == 200 else (None, f"http_{gp_st}")
        out["get_product_check"] = {
            "http_status": gp_st,
            "latency_ms": gp_ms,
            "error_class": gp_err,
        }

    if do_lookup and first_vid:
        lk_st, lk_ms, lk_env, _ = _rpc(
            client,
            "tools/call",
            {
                "name": "lookup_catalog",
                "arguments": {
                    "meta": {"ucp-agent": {"profile": profile_url}},
                    "catalog": {"ids": [first_vid], "context": ctx, "filters": filters},
                },
            },
            req_base + 2,
        )
        lk_sc, lk_err = _extract_sc(lk_env) if lk_st == 200 else (None, f"http_{lk_st}")
        out["lookup_catalog_check"] = {
            "http_status": lk_st,
            "latency_ms": lk_ms,
            "products_returned": len((lk_sc or {}).get("products") or []),
            "error_class": lk_err,
        }

    return out


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Opt-in Shopify Global Catalog MCP probe"
    )
    parser.add_argument("--query", action="append", help="Product query (repeatable)")
    parser.add_argument("--country", default="IN")
    parser.add_argument("--postal-code", default="110001")
    parser.add_argument("--currency", default="INR")
    parser.add_argument("--ships-from-country", default="IN")
    parser.add_argument("--profile-url", default=DEFAULT_EXAMPLE_PROFILE)
    parser.add_argument("--limit", type=int, default=8)
    parser.add_argument("--lookup-check", action="store_true")
    args = parser.parse_args()

    queries = args.query or [
        "Nutella Hazelnut Spread 350g",
        "Lotus Biscoff Spread 400g",
        "Green Tea 100g",
    ]
    summary: dict = {
        "endpoint": MCP_ENDPOINT,
        "profile_url": args.profile_url,
        "checked_at_ist": datetime.now(IST).isoformat(timespec="seconds"),
    }
    with httpx.Client(timeout=20.0) as client:
        init_st, init_ms, init_env, _ = _rpc(
            client,
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "swarm-catalog-probe", "version": "1.0.0"},
                "meta": {"ucp-agent": {"profile": args.profile_url}},
            },
            1,
        )
        summary["initialize"] = {
            "http_status": init_st,
            "latency_ms": init_ms,
            "protocol_version": (
                (init_env.get("result") or {}).get("protocolVersion")
                if init_st == 200
                else None
            ),
        }

        tl_st, tl_ms, tl_env, _ = _rpc(
            client,
            "tools/list",
            {"meta": {"ucp-agent": {"profile": args.profile_url}}},
            2,
        )
        summary["tools_list"] = {
            "http_status": tl_st,
            "latency_ms": tl_ms,
            "tools": [
                t.get("name") for t in ((tl_env.get("result") or {}).get("tools") or [])
            ],
        }

        reports = []
        for idx, q in enumerate(queries):
            reports.append(
                probe_query(
                    client,
                    query=q,
                    country=args.country.upper(),
                    postal_code=args.postal_code,
                    currency=args.currency.upper(),
                    ships_from_country=args.ships_from_country.upper()
                    if args.ships_from_country
                    else None,
                    profile_url=args.profile_url,
                    limit=max(1, min(args.limit, 15)),
                    do_lookup=args.lookup_check,
                    req_base=10 + idx * 10,
                )
            )
        summary["queries"] = reports

    print(json.dumps(summary, indent=2))
    all_ok = (
        summary["initialize"]["http_status"] == 200
        and summary["tools_list"]["http_status"] == 200
        and all(r.get("error_class") is None for r in summary["queries"])
    )
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())

"""Isolated, read-only client for Shopify Global Catalog MCP.

Contract verified 2026-12-19 against:
- https://shopify.dev/docs/agents/catalog
- https://shopify.dev/docs/agents/catalog/global-catalog
- https://shopify.dev/docs/agents/profiles
- https://shopify.dev/docs/agents/catalog/global-catalog-extension
"""

from __future__ import annotations

import asyncio
import html
import ipaddress
import json
import os
import re
import time
from collections import OrderedDict
from typing import Any
from urllib.parse import urlparse

import httpx

from backend.basket_optimizer import (
    SellerOffer,
    compute_unit_price_paise,
    extract_formulation_tags,
    parse_pack_spec_options_first,
)
from backend.live_basket import iso_ist, normalize_unit_amount, sanitize_untrusted_text

SHOPIFY_GLOBAL_CATALOG_MCP = "https://catalog.shopify.com/api/ucp/mcp"
SHOPIFY_EXAMPLE_PROFILE = (
    "https://shopify.dev/ucp/agent-profiles/examples/2026-08-25/"
    "valid-with-capabilities.json"
)
ALLOWED_MCP_METHODS = frozenset({"initialize", "tools/list", "tools/call"})
ALLOWED_TOOLS = frozenset({"search_catalog", "lookup_catalog", "get_product"})
MAX_RESPONSE_BYTES = 1_500_000
CACHE_TTL_SECONDS = 120  # Well below Shopify's 10-minute price/availability cap.
MAX_CACHE_ENTRIES = 64
REQUEST_TIMEOUT_S = 12.0
MAX_RETRY_AFTER_S = 3.0


class ShopifyCatalogError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        error_class: str = "upstream_error",
        status_code: int = 502,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message)
        self.error_class = error_class
        self.status_code = status_code
        self.retry_after = retry_after


def build_shopify_agent_profile() -> dict[str, Any]:
    """Return SWARM's public, read-only UCP 2026-08-25 catalog agent profile.

    Declares ONLY the catalog capabilities SWARM implements (no checkout/cart/order/payment).
    Contains zero credentials, tokens, or personal information.
    """
    return {
        "ucp": {
            "version": "2026-08-25",
            "services": {
                "dev.ucp.shopping": [
                    {
                        "version": "2026-08-25",
                        "spec": "https://ucp.dev/2026-08-25/specification/overview",
                        "transport": "mcp",
                        "schema": "https://ucp.dev/2026-08-25/services/shopping/mcp.openrpc.json",
                    }
                ]
            },
            "capabilities": {
                "dev.ucp.shopping.catalog.search": [
                    {
                        "version": "2026-08-25",
                        "spec": "https://ucp.dev/2026-08-25/specification/catalog/search",
                        "schema": "https://ucp.dev/2026-08-25/schemas/shopping/catalog_search.json",
                    }
                ],
                "dev.ucp.shopping.catalog.lookup": [
                    {
                        "version": "2026-08-25",
                        "spec": "https://ucp.dev/2026-08-25/specification/catalog/lookup",
                        "schema": "https://ucp.dev/2026-08-25/schemas/shopping/catalog_lookup.json",
                    }
                ],
                "dev.shopify.catalog.global": [
                    {
                        "version": "2026-08-25",
                        "spec": "https://shopify.dev/docs/agents/catalog/global-catalog",
                        "schema": "https://shopify.dev/ucp/schemas/2026-08-25/shopify_catalog_global.json",
                        "extends": [
                            "dev.ucp.shopping.catalog.lookup",
                            "dev.ucp.shopping.catalog.search",
                        ],
                    }
                ],
            },
            "payment_handlers": {},
        }
    }


def _strip_html(raw: str | None, max_len: int = 200) -> str:
    if not raw:
        return ""
    unescaped = html.unescape(str(raw))
    no_tags = re.sub(r"<[^>]+>", " ", unescaped)
    return sanitize_untrusted_text(no_tags, max_len=max_len)


def validate_safe_https_url(raw: str | None) -> str | None:
    """Validate an external merchant or image HTTPS URL, preserving exact attribution params.

    Never server-fetches this URL. Rejects javascript:, http:, loopback, and private/metadata IPs.
    """
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if len(s) > 2048:
        return None
    try:
        parsed = urlparse(s)
    except ValueError:
        return None
    if (
        parsed.scheme != "https"
        or not parsed.netloc
        or parsed.username
        or parsed.password
    ):
        return None
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or host in ("localhost", "metadata.google.internal"):
        return None
    if host.endswith((".local", ".internal", ".invalid")):
        return None
    try:
        ip = ipaddress.ip_address(host)
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
        ):
            return None
    except ValueError:
        # Domain name — require at least one dot
        if "." not in host:
            return None
    return s


def _resolve_endpoint(explicit: str | None = None) -> str:
    if explicit:
        return explicit
    # Allow local test stub override ONLY when not deployed.
    if os.getenv("SWARM_DEPLOYED", "0") != "1":
        override = os.getenv("SWARM_SHOPIFY_TEST_ENDPOINT", "").strip()
        if override:
            return override
    return SHOPIFY_GLOBAL_CATALOG_MCP


def _resolve_profile_url(explicit: str | None = None) -> str:
    if explicit:
        return explicit
    env_url = os.getenv("SWARM_SHOPIFY_PROFILE_URL", "").strip()
    if env_url:
        return env_url
    return SHOPIFY_EXAMPLE_PROFILE


def _extract_options_text(variant: dict[str, Any]) -> str:
    opts = variant.get("options") or []
    parts: list[str] = []
    for o in opts:
        if isinstance(o, dict):
            label = sanitize_untrusted_text(o.get("label") or o.get("value") or "", 60)
            if label:
                parts.append(label)
    return " · ".join(parts)


def _extract_shipping_estimate(
    variant: dict[str, Any], target_currency: str
) -> tuple[int | None, str, str | None, str]:
    """Return lowest item-level shipping estimate in target_currency (NEVER a basket guarantee)."""
    ful = variant.get("fulfillment") or {}
    best_amt: int | None = None
    best_title = ""
    best_ccy: str | None = None
    delivery_est = ""
    for method in ful.get("methods") or []:
        if not isinstance(method, dict):
            continue
        for opt in method.get("options") or []:
            if not isinstance(opt, dict):
                continue
            tot = opt.get("total") or {}
            amt = tot.get("amount")
            ccy = str(tot.get("currency") or "").upper()
            if isinstance(amt, int) and amt >= 0 and ccy == target_currency.upper():
                if best_amt is None or amt < best_amt:
                    best_amt = amt
                    best_title = sanitize_untrusted_text(
                        opt.get("title") or "Shipping", 64
                    )
                    best_ccy = ccy
                    et = opt.get("earliest_fulfillment_time")
                    lt = opt.get("latest_fulfillment_time")
                    if et and lt:
                        delivery_est = sanitize_untrusted_text(f"{et} – {lt}", 80)
                    elif lt or et:
                        delivery_est = sanitize_untrusted_text(str(lt or et), 64)
    return best_amt, best_title, best_ccy, delivery_est


def _extract_image_url(variant: dict[str, Any], product: dict[str, Any]) -> str | None:
    for container in (variant, product):
        media = container.get("media") or []
        for m in media:
            if isinstance(m, dict) and m.get("type") in (None, "image"):
                preview = m.get("preview") or {}
                candidate = validate_safe_https_url(
                    preview.get("url") if isinstance(preview, dict) else None
                ) or validate_safe_https_url(m.get("url"))
                if candidate:
                    return candidate
    return None


def parse_shopify_products_to_offers(
    structured: dict[str, Any],
    *,
    country: str = "IN",
    postal_code: str = "110001",
    ships_from_india: bool = True,
    target_currency: str = "INR",
    observed_at: str | None = None,
) -> tuple[list[SellerOffer], dict[str, int]]:
    """Normalize Shopify Global Catalog `products[].variants[]` into `SellerOffer` models.

    Preserves distinct seller identity (shop GID/domain, NOT brand and NOT variant ID),
    integer minor-unit prices, options-first pack sizes, and exact merchant attribution URLs.
    """
    obs = observed_at or iso_ist()
    products = structured.get("products") or []
    if not isinstance(products, list):
        products = []
    offers: list[SellerOffer] = []
    stats = {"products_seen": 0, "variants_seen": 0, "invalid_price_or_url": 0}

    for prod in products:
        if not isinstance(prod, dict):
            continue
        stats["products_seen"] += 1
        pid = sanitize_untrusted_text(str(prod.get("id") or ""), 120)
        prod_title = _strip_html(prod.get("title"), 160)
        brand = sanitize_untrusted_text(
            str((prod.get("metadata") or {}).get("brand") or prod.get("brand") or ""),
            60,
        )
        variants = prod.get("variants") or []
        if not isinstance(variants, list):
            continue
        for v in variants:
            if not isinstance(v, dict):
                continue
            stats["variants_seen"] += 1
            vid = sanitize_untrusted_text(str(v.get("id") or ""), 120)
            pr = v.get("price") or {}
            amount = pr.get("amount")
            currency = str(pr.get("currency") or "").upper().strip()
            if not vid or not isinstance(amount, int) or amount <= 0 or not currency:
                stats["invalid_price_or_url"] += 1
                continue

            sel = v.get("seller") or {}
            sel_domain = sanitize_untrusted_text(
                str(sel.get("domain") or ""), 120
            ).lower()
            sel_id = sanitize_untrusted_text(
                str(sel.get("id") or sel_domain or ""), 120
            )
            sel_name = sanitize_untrusted_text(
                str(sel.get("name") or sel_domain or "Unknown seller"), 80
            )
            if not sel_id:
                stats["invalid_price_or_url"] += 1
                continue

            v_title = _strip_html(v.get("title"), 160) or prod_title
            options_text = _extract_options_text(v)
            avail = v.get("availability")
            available = (
                bool(avail.get("available")) if isinstance(avail, dict) else False
            )

            # Parse pack spec from options FIRST so e.g. "100g * 3pkt" -> 300g!
            parsed_pack = parse_pack_spec_options_first(options_text, v_title)
            unknown_fields: list[str] = []
            if parsed_pack is not None:
                p_count, p_size, p_unit = parsed_pack
                norm_amt, norm_unit = normalize_unit_amount(p_size, p_unit, p_count)
                unit_size_f = float(p_size)
            else:
                p_count, unit_size_f, p_unit = 1, 1.0, "count"
                norm_amt, norm_unit = 1, "count"
                unknown_fields.append("pack_size")

            formulation_tags = extract_formulation_tags(f"{v_title} {options_text}")
            safe_url = validate_safe_https_url(v.get("url"))
            if not safe_url:
                unknown_fields.append("url")
            img_url = _extract_image_url(v, prod)
            ship_amt, ship_title, ship_ccy, deliv_est = _extract_shipping_estimate(
                v, target_currency
            )
            if ship_amt is None:
                unknown_fields.append("shipping_estimate")
            if not deliv_est:
                unknown_fields.append("delivery_dates")

            # Use seller_id + variant_id as stable offer_id
            offer_id = f"shopify_{vid.rsplit('/', 1)[-1]}"
            offers.append(
                SellerOffer(
                    source="shopify_catalog",
                    offer_id=offer_id,
                    seller_id=sel_id,
                    seller_name=sel_name,
                    seller_domain=sel_domain,
                    product_cluster_id=pid,
                    variant_id=vid,
                    title=v_title,
                    brand=brand,
                    options_text=options_text,
                    formulation_tags=formulation_tags,
                    pack_count=p_count,
                    unit_size=unit_size_f,
                    unit=p_unit,
                    normalized_amount=norm_amt,
                    normalized_unit=norm_unit,
                    currency=currency,
                    price_paise=amount,
                    unit_price_paise=compute_unit_price_paise(
                        amount, norm_amt, norm_unit
                    ),
                    available=available,
                    stock_qty=None,  # Global Catalog does not guarantee multi-unit stock depth
                    destination_country=country.upper(),
                    destination_postal_code=postal_code,
                    ships_from_india=ships_from_india,
                    shipping_estimate_paise=ship_amt,
                    shipping_estimate_title=ship_title,
                    shipping_currency=ship_ccy,
                    delivery_estimate=deliv_est,
                    observed_at=obs,
                    url=safe_url,
                    image_url=img_url,
                    unknown_fields=unknown_fields,
                )
            )

    return offers, stats


class ShopifyCatalogClient:
    """Bounded, read-only, transient-caching client for Shopify Global Catalog MCP."""

    def __init__(
        self,
        *,
        endpoint: str | None = None,
        profile_url: str | None = None,
        timeout_s: float = REQUEST_TIMEOUT_S,
        cache_ttl_s: int = CACHE_TTL_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._explicit_endpoint = endpoint
        self._explicit_profile_url = profile_url
        self._timeout_s = timeout_s
        self._cache_ttl_s = min(cache_ttl_s, 600)  # Never exceed Shopify's 10-min limit
        self._transport = transport
        self._sem = asyncio.Semaphore(3)
        self._cache: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()

    @property
    def endpoint(self) -> str:
        return _resolve_endpoint(self._explicit_endpoint)

    @property
    def profile_url(self) -> str:
        return _resolve_profile_url(self._explicit_profile_url)

    def _cache_get(self, key: str) -> dict[str, Any] | None:
        hit = self._cache.get(key)
        if not hit:
            return None
        ts, payload = hit
        if time.monotonic() - ts > self._cache_ttl_s:
            self._cache.pop(key, None)
            return None
        self._cache.move_to_end(key)
        return payload

    def _cache_set(self, key: str, payload: dict[str, Any]) -> None:
        self._cache[key] = (time.monotonic(), payload)
        self._cache.move_to_end(key)
        while len(self._cache) > MAX_CACHE_ENTRIES:
            self._cache.popitem(last=False)

    def _parse_mcp_response(self, resp: httpx.Response) -> dict[str, Any]:
        if len(resp.content) > MAX_RESPONSE_BYTES:
            raise ShopifyCatalogError(
                "Shopify catalog response exceeded maximum allowed size.",
                error_class="response_too_large",
                status_code=502,
            )
        ct = resp.headers.get("content-type", "")
        text = resp.text
        try:
            if "text/event-stream" in ct:
                last: dict[str, Any] = {}
                for line in text.splitlines():
                    if line.startswith("data:"):
                        chunk = line[5:].strip()
                        if chunk:
                            parsed = json.loads(chunk)
                            if isinstance(parsed, dict):
                                last = parsed
                if not last:
                    raise ValueError("Empty SSE response")
                env = last
            else:
                env = json.loads(text)
        except ValueError as exc:
            raise ShopifyCatalogError(
                "Shopify catalog returned malformed JSON.",
                error_class="malformed_json",
                status_code=502,
            ) from exc
        if not isinstance(env, dict):
            raise ShopifyCatalogError(
                "Shopify catalog returned unexpected payload shape.",
                error_class="malformed_envelope",
                status_code=502,
            )
        return env

    async def _call_tool(
        self,
        tool_name: str,
        catalog_args: dict[str, Any],
    ) -> tuple[dict[str, Any], float]:
        if tool_name not in ALLOWED_TOOLS:
            raise ShopifyCatalogError(
                f"Disallowed catalog tool: {tool_name}",
                error_class="disallowed_tool",
                status_code=400,
            )
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": tool_name,
                "arguments": {
                    "meta": {"ucp-agent": {"profile": self.profile_url}},
                    "catalog": catalog_args,
                },
            },
        }
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "SWARM-Hybrid-Catalog/1.0",
        }
        t0 = time.perf_counter()
        async with self._sem:
            async with httpx.AsyncClient(
                timeout=self._timeout_s,
                transport=self._transport,
                follow_redirects=False,
            ) as client:
                for attempt in range(2):
                    try:
                        resp = await client.post(
                            self.endpoint, json=body, headers=headers
                        )
                    except httpx.TimeoutException as exc:
                        if attempt == 0:
                            await asyncio.sleep(0.25)
                            continue
                        raise ShopifyCatalogError(
                            "Shopify Global Catalog timed out. Please retry or switch to the illustrative sample basket.",
                            error_class="timeout",
                            status_code=504,
                        ) from exc
                    except httpx.HTTPError as exc:
                        raise ShopifyCatalogError(
                            "Cannot reach Shopify Global Catalog right now.",
                            error_class="network_error",
                            status_code=502,
                        ) from exc

                    if resp.status_code in (429, 503):
                        ra_raw = resp.headers.get("retry-after", "")
                        try:
                            ra_s = max(1, int(float(ra_raw))) if ra_raw else 2
                        except ValueError:
                            ra_s = 2
                        if attempt == 0 and ra_s <= MAX_RETRY_AFTER_S:
                            await asyncio.sleep(ra_s)
                            continue
                        raise ShopifyCatalogError(
                            "Shopify Global Catalog is temporarily rate-limited or unavailable.",
                            error_class=f"http_{resp.status_code}",
                            status_code=resp.status_code,
                            retry_after=min(ra_s, 60),
                        )
                    if resp.status_code != 200:
                        raise ShopifyCatalogError(
                            f"Shopify Global Catalog returned HTTP {resp.status_code}.",
                            error_class=f"http_{resp.status_code}",
                            status_code=502,
                        )
                    env = self._parse_mcp_response(resp)
                    break

        latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        if "error" in env:
            err = env["error"] or {}
            raise ShopifyCatalogError(
                "Shopify Global Catalog rejected the request.",
                error_class=f"jsonrpc_{err.get('code', 'error')}",
                status_code=502,
            )
        result = env.get("result")
        if not isinstance(result, dict):
            raise ShopifyCatalogError(
                "Shopify Global Catalog returned an empty result.",
                error_class="empty_result",
                status_code=502,
            )
        if result.get("isError"):
            raise ShopifyCatalogError(
                "Shopify Global Catalog reported a tool error.",
                error_class="tool_is_error",
                status_code=502,
            )
        sc = result.get("structuredContent")
        if not isinstance(sc, dict):
            for blk in result.get("content") or []:
                if isinstance(blk, dict) and blk.get("type") == "text":
                    try:
                        parsed = json.loads(blk["text"])
                        if isinstance(parsed, dict):
                            sc = parsed
                            break
                    except ValueError:
                        continue
        if not isinstance(sc, dict):
            raise ShopifyCatalogError(
                "Shopify Global Catalog omitted structured catalog content.",
                error_class="missing_structured_content",
                status_code=502,
            )
        return sc, latency_ms

    def _build_context_filters(
        self,
        *,
        country: str,
        postal_code: str,
        currency: str,
        ships_from_india: bool,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        cc = country.upper().strip() or "IN"
        ccy = currency.upper().strip() or "INR"
        pc = postal_code.strip()[:12]
        ctx: dict[str, Any] = {"address_country": cc, "currency": ccy}
        ships_to: dict[str, Any] = {"country": cc}
        if pc:
            ctx["postal_code"] = pc
            ships_to["postal_code"] = pc
        filters: dict[str, Any] = {"available": True, "ships_to": ships_to}
        if ships_from_india and cc == "IN":
            filters["ships_from"] = [{"country": "IN"}]
        return ctx, filters

    async def search_offers(
        self,
        *,
        query: str,
        country: str = "IN",
        postal_code: str = "110001",
        currency: str = "INR",
        ships_from_india: bool = True,
        limit: int = 10,
        refresh: bool = False,
    ) -> dict[str, Any]:
        q = sanitize_untrusted_text(query, 120)
        if len(q) < 2:
            raise ShopifyCatalogError(
                "Search query must be at least 2 characters.",
                error_class="invalid_query",
                status_code=400,
            )
        lim = max(1, min(int(limit), 15))
        cc = country.upper().strip()
        ccy = currency.upper().strip()
        pc = postal_code.strip()
        cache_key = f"s|{self.profile_url}|{q.lower()}|{cc}|{pc}|{ccy}|{int(ships_from_india)}|{lim}"
        if not refresh:
            cached = self._cache_get(cache_key)
            if cached is not None:
                return {**cached, "cached": True}

        ctx, filters = self._build_context_filters(
            country=cc,
            postal_code=pc,
            currency=ccy,
            ships_from_india=ships_from_india,
        )
        sc, latency_ms = await self._call_tool(
            "search_catalog",
            {
                "query": q,
                "context": ctx,
                "filters": filters,
                "pagination": {"limit": lim},
            },
        )
        obs = iso_ist()
        offers, stats = parse_shopify_products_to_offers(
            sc,
            country=cc,
            postal_code=pc,
            ships_from_india=ships_from_india,
            target_currency=ccy,
            observed_at=obs,
        )
        payload = {
            "ucp_version": (sc.get("ucp") or {}).get("version"),
            "capabilities": sorted(
                ((sc.get("ucp") or {}).get("capabilities") or {}).keys()
            ),
            "checked_at": obs,
            "latency_ms": latency_ms,
            "cached": False,
            "offers": offers,
            "stats": stats,
        }
        self._cache_set(cache_key, payload)
        return payload

    async def lookup_offers(
        self,
        *,
        ids: list[str],
        country: str = "IN",
        postal_code: str = "110001",
        currency: str = "INR",
        ships_from_india: bool = True,
    ) -> dict[str, Any]:
        clean_ids = [
            sanitize_untrusted_text(i, 120) for i in ids if i and str(i).strip()
        ][:10]
        if not clean_ids:
            raise ShopifyCatalogError(
                "Provide at least one product or variant ID.",
                error_class="invalid_ids",
                status_code=400,
            )
        ctx, filters = self._build_context_filters(
            country=country,
            postal_code=postal_code,
            currency=currency,
            ships_from_india=ships_from_india,
        )
        sc, latency_ms = await self._call_tool(
            "lookup_catalog",
            {"ids": clean_ids, "context": ctx, "filters": filters},
        )
        obs = iso_ist()
        offers, stats = parse_shopify_products_to_offers(
            sc,
            country=country,
            postal_code=postal_code,
            ships_from_india=ships_from_india,
            target_currency=currency,
            observed_at=obs,
        )
        return {
            "ucp_version": (sc.get("ucp") or {}).get("version"),
            "checked_at": obs,
            "latency_ms": latency_ms,
            "offers": offers,
            "stats": stats,
        }

    async def get_product_offers(
        self,
        *,
        product_id: str,
        country: str = "IN",
        postal_code: str = "110001",
        currency: str = "INR",
        ships_from_india: bool = True,
    ) -> dict[str, Any]:
        pid = sanitize_untrusted_text(product_id, 120)
        if not pid:
            raise ShopifyCatalogError(
                "Provide a valid product ID.",
                error_class="invalid_id",
                status_code=400,
            )
        ctx, filters = self._build_context_filters(
            country=country,
            postal_code=postal_code,
            currency=currency,
            ships_from_india=ships_from_india,
        )
        sc, latency_ms = await self._call_tool(
            "get_product",
            {"id": pid, "context": ctx, "filters": filters},
        )
        obs = iso_ist()
        prod_obj = sc.get("product")
        wrapped = (
            {"products": [prod_obj]} if isinstance(prod_obj, dict) else {"products": []}
        )
        offers, stats = parse_shopify_products_to_offers(
            wrapped,
            country=country,
            postal_code=postal_code,
            ships_from_india=ships_from_india,
            target_currency=currency,
            observed_at=obs,
        )
        return {
            "ucp_version": (sc.get("ucp") or {}).get("version"),
            "checked_at": obs,
            "latency_ms": latency_ms,
            "offers": offers,
            "stats": stats,
        }

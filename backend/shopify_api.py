"""FastAPI router for Shopify Global Catalog MCP (read-only) & illustrative sample basket.

Independent default-OFF flags:
- `SWARM_SHOPIFY_SEARCH=0`
- `SWARM_SHOPIFY_COMPARE=0` (requires `SWARM_SHOPIFY_SEARCH=1`)

Never uses `SWARM_LIVE_COMPARE` as the Shopify gate.
Never stores raw catalog payloads in Firestore, SQLite, history, traces, or logs.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from backend.basket_optimizer import (
    BasketItemRequest,
    evaluate_offer_for_item,
    infer_query_spec,
    optimize_multi_seller_basket,
    solve_sample_grocery,
)
from backend.shopify_catalog import (
    SHOPIFY_EXAMPLE_PROFILE,
    ShopifyCatalogClient,
    ShopifyCatalogError,
    build_shopify_agent_profile,
)

logger = logging.getLogger("swarm")

PRIMARY_DEMO_QUERY = "Nutella Hazelnut Spread 350g"
DEMO_QUERIES = [
    PRIMARY_DEMO_QUERY,
    "Lotus Biscoff Spread 400g",
    "Green Tea 100g",
]


def _flag(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


def shopify_search_enabled() -> bool:
    return _flag("SWARM_SHOPIFY_SEARCH", "0")


def shopify_compare_enabled() -> bool:
    return shopify_search_enabled() and _flag("SWARM_SHOPIFY_COMPARE", "0")


def _no_store(payload: dict[str, Any], status_code: int = 200) -> JSONResponse:
    return JSONResponse(
        content=payload,
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


def _log_safe(event: str, **fields: Any) -> None:
    logger.info(json.dumps({"event": event, **fields}, sort_keys=True))


class SampleBasketRequest(BaseModel):
    quantities: dict[str, int] = Field(default_factory=dict)
    locked_stores: dict[str, str] = Field(default_factory=dict)
    prefer_single_store: bool = False


class ShopifySearchRequest(BaseModel):
    query: str = Field(min_length=2, max_length=120)
    country: str = Field(default="IN", min_length=2, max_length=2)
    postal_code: str = Field(default="110001", max_length=12)
    currency: str = Field(default="INR", min_length=3, max_length=3)
    ships_from_india: bool = True
    limit: int = Field(default=10, ge=1, le=15)
    refresh: bool = False


class ShopifyLookupRequest(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=10)
    country: str = Field(default="IN", min_length=2, max_length=2)
    postal_code: str = Field(default="110001", max_length=12)
    currency: str = Field(default="INR", min_length=3, max_length=3)
    ships_from_india: bool = True


class ShopifyProductRequest(BaseModel):
    id: str = Field(min_length=1, max_length=120)
    country: str = Field(default="IN", min_length=2, max_length=2)
    postal_code: str = Field(default="110001", max_length=12)
    currency: str = Field(default="INR", min_length=3, max_length=3)
    ships_from_india: bool = True


class ShopifyCompareItem(BaseModel):
    item_id: str | None = Field(default=None, max_length=64)
    query: str = Field(min_length=2, max_length=120)
    quantity: int = Field(default=1, ge=1, le=50)
    locked_offer_id: str | None = Field(default=None, max_length=120)
    include_alternatives: bool = False


class ShopifyCompareRequest(BaseModel):
    items: list[ShopifyCompareItem] = Field(min_length=1, max_length=6)
    country: str = Field(default="IN", min_length=2, max_length=2)
    postal_code: str = Field(default="110001", max_length=12)
    currency: str = Field(default="INR", min_length=3, max_length=3)
    ships_from_india: bool = True
    prefer_single_store: bool = False
    refresh: bool = False


def create_shopify_router(client: ShopifyCatalogClient | None = None) -> APIRouter:
    router = APIRouter()
    cat_client = client or ShopifyCatalogClient()

    @router.get("/api/shopify/profile.json")
    async def shopify_agent_profile() -> JSONResponse:
        return JSONResponse(
            content=build_shopify_agent_profile(),
            status_code=200,
            headers={
                "Cache-Control": "public, max-age=3600, stale-while-revalidate=7200"
            },
        )

    @router.get("/api/shopify/config")
    async def shopify_config() -> JSONResponse:
        profile_url = (
            os.getenv("SWARM_SHOPIFY_PROFILE_URL", "").strip()
            or SHOPIFY_EXAMPLE_PROFILE
        )
        return _no_store(
            {
                "search_enabled": shopify_search_enabled(),
                "compare_enabled": shopify_compare_enabled(),
                "profile_url": profile_url,
                "ucp_version": "2026-08-25",
                "default_country": "IN",
                "default_currency": "INR",
                "default_postal_code": "110001",
                "primary_demo_query": PRIMARY_DEMO_QUERY,
                "demo_queries": DEMO_QUERIES,
                "sample_basket_enabled": True,
                "fee_basis_note": "Items only · shipping confirmed at store",
            }
        )

    @router.post("/api/sample-basket/solve")
    async def sample_basket_solve(body: SampleBasketRequest) -> JSONResponse:
        return _no_store(
            solve_sample_grocery(
                quantities=body.quantities,
                locked_stores=body.locked_stores,
                prefer_single_store=body.prefer_single_store,
            )
        )

    @router.post("/api/shopify/search")
    async def shopify_search(body: ShopifySearchRequest) -> JSONResponse:
        if not shopify_search_enabled():
            raise HTTPException(404, "Shopify catalog search is disabled.")
        if body.currency.upper() != "INR":
            raise HTTPException(
                400, "Only INR currency is supported in this workspace."
            )
        try:
            res = await cat_client.search_offers(
                query=body.query,
                country=body.country,
                postal_code=body.postal_code,
                currency="INR",
                ships_from_india=body.ships_from_india,
                limit=body.limit,
                refresh=body.refresh,
            )
        except ShopifyCatalogError as exc:
            _log_safe(
                "shopify_search_error",
                error_class=exc.error_class,
                status=exc.status_code,
            )
            headers = {"Cache-Control": "no-store"}
            if exc.retry_after:
                headers["Retry-After"] = str(exc.retry_after)
            return JSONResponse(
                {"detail": str(exc), "error_class": exc.error_class},
                exc.status_code,
                headers=headers,
            )

        req_amt, req_unit, req_tags = infer_query_spec(body.query)
        item_req = BasketItemRequest(
            item_id="search_0",
            query=body.query,
            quantity=1,
            required_amount=req_amt,
            required_unit=req_unit,
            expected_tags=req_tags,
        )
        exact = []
        alternatives = []
        ineligible = []
        excluded_currency = 0
        exact_sellers: set[str] = set()
        for o in res["offers"]:
            ev = evaluate_offer_for_item(o, item_req, currency="INR")
            if ev.match_tier == "exact":
                exact.append(ev.model_dump())
                exact_sellers.add(o.seller_id)
            elif ev.match_tier == "alternative":
                alternatives.append(ev.model_dump())
            else:
                if any("Currency " in r for r in ev.mismatch_reasons):
                    excluded_currency += 1
                ineligible.append(ev.model_dump())

        exact.sort(key=lambda e: (e["offer"]["price_paise"], e["offer"]["seller_id"]))
        alternatives.sort(
            key=lambda e: (e["offer"]["price_paise"], e["offer"]["seller_id"])
        )
        _log_safe(
            "shopify_search",
            status=200,
            seller_count=len(exact_sellers),
            exact_count=len(exact),
            alt_count=len(alternatives),
            excluded_currency=excluded_currency,
            cached=res["cached"],
            latency_ms=res["latency_ms"],
        )
        return _no_store(
            {
                "source": "shopify_catalog",
                "disclosure": "Shopify catalog · Real merchant offers · Opens external store",
                "query": body.query,
                "country": body.country.upper(),
                "postal_code": body.postal_code.strip(),
                "currency": "INR",
                "ships_from_india": body.ships_from_india,
                "ucp_version": res["ucp_version"],
                "capabilities": res["capabilities"],
                "checked_at": res["checked_at"],
                "latency_ms": res["latency_ms"],
                "cached": res["cached"],
                "distinct_exact_sellers": len(exact_sellers),
                "excluded_currency_count": excluded_currency,
                "exact": exact,
                "alternatives": alternatives,
                "ineligible": ineligible,
                "fee_basis": "items_only_shipping_at_store",
                "fee_label": "Items only · shipping confirmed at store",
            }
        )

    @router.post("/api/shopify/lookup")
    async def shopify_lookup(body: ShopifyLookupRequest) -> JSONResponse:
        if not shopify_search_enabled():
            raise HTTPException(404, "Shopify catalog search is disabled.")
        if body.currency.upper() != "INR":
            raise HTTPException(
                400, "Only INR currency is supported in this workspace."
            )
        try:
            res = await cat_client.lookup_offers(
                ids=body.ids,
                country=body.country,
                postal_code=body.postal_code,
                currency="INR",
                ships_from_india=body.ships_from_india,
            )
        except ShopifyCatalogError as exc:
            _log_safe(
                "shopify_lookup_error",
                error_class=exc.error_class,
                status=exc.status_code,
            )
            return JSONResponse(
                {"detail": str(exc), "error_class": exc.error_class},
                exc.status_code,
                headers={"Cache-Control": "no-store"},
            )

        inr_offers = [o.model_dump() for o in res["offers"] if o.currency == "INR"]
        excluded_ccy = sum(1 for o in res["offers"] if o.currency != "INR")
        _log_safe(
            "shopify_lookup",
            status=200,
            offer_count=len(inr_offers),
            latency_ms=res["latency_ms"],
        )
        return _no_store(
            {
                "source": "shopify_catalog",
                "ucp_version": res["ucp_version"],
                "checked_at": res["checked_at"],
                "latency_ms": res["latency_ms"],
                "offers": inr_offers,
                "excluded_currency_count": excluded_ccy,
            }
        )

    @router.post("/api/shopify/product")
    async def shopify_product(body: ShopifyProductRequest) -> JSONResponse:
        if not shopify_search_enabled():
            raise HTTPException(404, "Shopify catalog search is disabled.")
        if body.currency.upper() != "INR":
            raise HTTPException(
                400, "Only INR currency is supported in this workspace."
            )
        try:
            res = await cat_client.get_product_offers(
                product_id=body.id,
                country=body.country,
                postal_code=body.postal_code,
                currency="INR",
                ships_from_india=body.ships_from_india,
            )
        except ShopifyCatalogError as exc:
            _log_safe(
                "shopify_product_error",
                error_class=exc.error_class,
                status=exc.status_code,
            )
            return JSONResponse(
                {"detail": str(exc), "error_class": exc.error_class},
                exc.status_code,
                headers={"Cache-Control": "no-store"},
            )

        inr_offers = [o.model_dump() for o in res["offers"] if o.currency == "INR"]
        return _no_store(
            {
                "source": "shopify_catalog",
                "ucp_version": res["ucp_version"],
                "checked_at": res["checked_at"],
                "latency_ms": res["latency_ms"],
                "offers": inr_offers,
            }
        )

    @router.post("/api/shopify/compare")
    async def shopify_compare(body: ShopifyCompareRequest) -> JSONResponse:
        if not shopify_compare_enabled():
            raise HTTPException(404, "Shopify live basket comparison is disabled.")
        if body.currency.upper() != "INR":
            raise HTTPException(
                400, "Only INR currency is supported in this workspace."
            )

        item_reqs: list[BasketItemRequest] = []
        for idx, it in enumerate(body.items):
            iid = (it.item_id or f"item_{idx + 1}").strip()
            req_amt, req_unit, req_tags = infer_query_spec(it.query)
            item_reqs.append(
                BasketItemRequest(
                    item_id=iid,
                    query=it.query,
                    quantity=it.quantity,
                    required_amount=req_amt,
                    required_unit=req_unit,
                    expected_tags=req_tags,
                    locked_offer_id=it.locked_offer_id,
                    include_alternatives=it.include_alternatives,
                )
            )

        async def _fetch(req_item: BasketItemRequest):
            return req_item.item_id, await cat_client.search_offers(
                query=req_item.query,
                country=body.country,
                postal_code=body.postal_code,
                currency="INR",
                ships_from_india=body.ships_from_india,
                limit=10,
                refresh=body.refresh,
            )

        try:
            fetched = await asyncio.gather(*[_fetch(r) for r in item_reqs])
        except ShopifyCatalogError as exc:
            _log_safe(
                "shopify_compare_error",
                error_class=exc.error_class,
                status=exc.status_code,
            )
            headers = {"Cache-Control": "no-store"}
            if exc.retry_after:
                headers["Retry-After"] = str(exc.retry_after)
            return JSONResponse(
                {"detail": str(exc), "error_class": exc.error_class},
                exc.status_code,
                headers=headers,
            )

        offers_by_item = {iid: res["offers"] for iid, res in fetched}
        ucp_ver = next(
            (res["ucp_version"] for _, res in fetched if res.get("ucp_version")), None
        )
        comparison = optimize_multi_seller_basket(
            source="shopify_catalog",
            items=item_reqs,
            offers_by_item=offers_by_item,
            currency="INR",
            seller_basket_fees=None,  # NEVER sum item-level shipping into a basket charge!
            prefer_single_store=body.prefer_single_store,
        )
        _log_safe(
            "shopify_compare",
            status=200,
            items=len(item_reqs),
            winning_mode=comparison.winning_mode,
            partial_coverage=comparison.partial_coverage,
            seller_count=(
                comparison.recommended.seller_count if comparison.recommended else 0
            ),
        )
        return _no_store(
            {
                "source": "shopify_catalog",
                "disclosure": "Shopify catalog · Real merchant offers · Items only · shipping confirmed at store",
                "country": body.country.upper(),
                "postal_code": body.postal_code.strip(),
                "ships_from_india": body.ships_from_india,
                "ucp_version": ucp_ver,
                "comparison": comparison.model_dump(),
            }
        )

    return router

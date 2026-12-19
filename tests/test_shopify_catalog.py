"""Offline contract, normalization, solver, security, and isolation tests for
Shopify Global Catalog MCP and the illustrative sample grocery basket.

Never hits live Shopify or retailer endpoints.
"""

from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.basket_optimizer import (
    BasketItemRequest,
    evaluate_offer_for_item,
    optimize_multi_seller_basket,
    parse_pack_spec_options_first,
    solve_sample_grocery,
)
from backend.shopify_api import create_shopify_router
from backend.shopify_catalog import (
    ShopifyCatalogClient,
    ShopifyCatalogError,
    build_shopify_agent_profile,
    parse_shopify_products_to_offers,
    validate_safe_https_url,
)


def _sample_mcp_response(products: list[dict], ucp_version: str = "2026-08-25") -> dict:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "structuredContent": {
                "ucp": {
                    "version": ucp_version,
                    "capabilities": {
                        "dev.ucp.shopping.catalog.search": [{"version": ucp_version}],
                        "dev.ucp.shopping.catalog.lookup": [{"version": ucp_version}],
                        "dev.shopify.catalog.global": [{"version": ucp_version}],
                    },
                },
                "products": products,
                "messages": [],
            }
        },
    }


def _nutella_variant(
    *,
    vid: str,
    title: str,
    seller_id: str,
    seller_name: str,
    price_paise: int,
    currency: str = "INR",
    available: bool = True,
    options: list[dict] | None = None,
    url: str = "https://shop.example.com/products/nutella?variant=1&_gsid=abc&shclid=xyz&utm_source=shopify",
    shipping_paise: int | None = 5500,
    shipping_currency: str = "INR",
) -> dict:
    ful = (
        {
            "methods": [
                {
                    "type": "shipping",
                    "options": [
                        {
                            "id": "std",
                            "title": "Standard Delivery",
                            "total": {
                                "amount": shipping_paise,
                                "currency": shipping_currency,
                            },
                        }
                    ],
                }
            ]
        }
        if shipping_paise is not None
        else {}
    )
    return {
        "id": vid,
        "title": title,
        "url": url,
        "price": {"amount": price_paise, "currency": currency},
        "availability": {"available": available},
        "options": options or [],
        "seller": {
            "id": seller_id,
            "name": seller_name,
            "domain": f"{seller_id.rsplit('/', 1)[-1]}.myshopify.com",
        },
        "fulfillment": ful,
    }


class TestSampleGroceryOptimizer(unittest.TestCase):
    def test_1x_meadow_basket_beats_split(self) -> None:
        out = solve_sample_grocery(
            quantities={"milk": 1, "bread": 1, "chips": 1, "cola": 1}
        )
        cmp = out["comparison"]
        self.assertEqual(cmp["fee_basis"], "confirmed_basket_fee")
        self.assertEqual(cmp["winning_mode"], "single_store")
        self.assertEqual(cmp["recommended"]["total_paise"], 15000)
        self.assertEqual(cmp["recommended"]["sellers"][0]["seller_id"], "meadow_basket")
        self.assertEqual(cmp["split_plan"]["total_paise"], 15600)
        self.assertEqual(cmp["savings_paise"], 600)
        self.assertIn("₹150", cmp["explanation"])
        self.assertIn("₹156", cmp["explanation"])

    def test_3x_split_beats_meadow_basket(self) -> None:
        out = solve_sample_grocery(
            quantities={"milk": 3, "bread": 3, "chips": 3, "cola": 3}
        )
        cmp = out["comparison"]
        self.assertEqual(cmp["winning_mode"], "split")
        self.assertEqual(cmp["recommended"]["total_paise"], 40800)
        self.assertEqual(cmp["recommended"]["seller_count"], 2)
        self.assertEqual(cmp["single_store_baseline"]["total_paise"], 42000)
        self.assertEqual(cmp["savings_paise"], 1200)
        self.assertIn("₹408", cmp["explanation"])
        self.assertIn("₹420", cmp["explanation"])

    def test_prefer_single_store_and_lock_store(self) -> None:
        out_pref = solve_sample_grocery(
            quantities={"milk": 3, "bread": 3, "chips": 3, "cola": 3},
            prefer_single_store=True,
        )["comparison"]
        self.assertEqual(out_pref["winning_mode"], "single_store")
        self.assertEqual(out_pref["recommended"]["total_paise"], 42000)

        out_lock = solve_sample_grocery(
            quantities={"milk": 1, "bread": 1, "chips": 1, "cola": 1},
            locked_stores={"milk": "orchard_lane"},
        )["comparison"]
        self.assertEqual(out_lock["recommended"]["seller_count"], 2)
        milk_line = next(
            line
            for line in out_lock["recommended"]["lines"]
            if line["item_id"] == "milk"
        )
        self.assertEqual(milk_line["seller_id"], "orchard_lane")


class TestShopifyNormalizationAndSafety(unittest.TestCase):
    def test_agent_profile_minimal_and_clean(self) -> None:
        prof = build_shopify_agent_profile()
        ucp = prof["ucp"]
        self.assertEqual(ucp["version"], "2026-08-25")
        self.assertEqual(ucp["payment_handlers"], {})
        caps = set(ucp["capabilities"].keys())
        self.assertEqual(
            caps,
            {
                "dev.ucp.shopping.catalog.search",
                "dev.ucp.shopping.catalog.lookup",
                "dev.shopify.catalog.global",
            },
        )
        self.assertNotIn("keys", prof)
        raw = json.dumps(prof).lower()
        for bad in ("secret", "token", "password", "private"):
            self.assertNotIn(bad, raw)

    def test_options_first_multipack_parsing(self) -> None:
        # Must parse 100g * 3pkt as 300g, NOT 100g from title!
        p = parse_pack_spec_options_first("100g * 3pkt", "Mishmi Hills Green Tea 100g")
        self.assertIsNotNone(p)
        count, size, unit = p  # type: ignore[misc]
        self.assertEqual((count, int(size), unit), (3, 100, "g"))

    def test_safe_https_url_and_attribution_preservation(self) -> None:
        good = "https://store.example.com/products/tea?variant=42&_gsid=tok&shcgid=1&shclid=2&utm_medium=catalog"
        self.assertEqual(validate_safe_https_url(good), good)
        for bad in (
            "http://store.example.com/p",
            "javascript:alert(1)",
            "https://127.0.0.1/p",
            "https://localhost/p",
            "https://169.254.169.254/latest/meta-data",
            "https://10.0.0.1/secret",
            "https://user:pass@store.example.com/p",
        ):
            self.assertIsNone(validate_safe_https_url(bad), bad)

    def test_currency_formulation_seller_identity_and_sanitization(self) -> None:
        sc = _sample_mcp_response(
            [
                {
                    "id": "gid://shopify/p/1",
                    "title": "Nutella <b>Hazelnut</b> Spread 350g",
                    "variants": [
                        _nutella_variant(
                            vid="gid://shopify/ProductVariant/1",
                            title="Nutella Hazelnut Spread 350g <script>alert(1)</script>",
                            seller_id="gid://shopify/Shop/101",
                            seller_name="Shop One",
                            price_paise=37000,
                        ),
                        _nutella_variant(
                            vid="gid://shopify/ProductVariant/2",
                            title="Nutella Hazelnut Spread 350g",
                            seller_id="gid://shopify/Shop/101",  # SAME shop = still 1 seller!
                            seller_name="Shop One",
                            price_paise=38500,
                        ),
                        _nutella_variant(
                            vid="gid://shopify/ProductVariant/3",
                            title="Nutella vegan plant based 350g",
                            seller_id="gid://shopify/Shop/102",
                            seller_name="Shop Two",
                            price_paise=41000,
                        ),
                        _nutella_variant(
                            vid="gid://shopify/ProductVariant/4",
                            title="Nutella Hazelnut Spread 350g",
                            seller_id="gid://shopify/Shop/103",
                            seller_name="US Shop",
                            price_paise=725,
                            currency="USD",
                        ),
                    ],
                }
            ]
        )["result"]["structuredContent"]
        offers, _ = parse_shopify_products_to_offers(sc)
        self.assertEqual(len(offers), 4)
        self.assertNotIn("<script>", offers[0].title)
        self.assertIn("_gsid=abc", offers[0].url or "")
        self.assertIn("shclid=xyz", offers[0].url or "")

        req = BasketItemRequest(
            item_id="i1", query="Nutella Hazelnut Spread 350g", quantity=1
        )
        res = optimize_multi_seller_basket(
            source="shopify_catalog",
            items=[req],
            offers_by_item={"i1": offers},
            currency="INR",
            seller_basket_fees=None,
        )
        self.assertEqual(res.fee_basis, "items_only_shipping_at_store")
        self.assertIsNone(res.recommended.delivery_total_paise)  # type: ignore[union-attr]
        ir = res.item_results[0]
        # 2 variants from Shop 101 count as 1 distinct seller!
        self.assertEqual(ir.distinct_exact_sellers, 1)
        self.assertEqual(len(ir.alternatives), 1)
        self.assertIn("plant based", ir.alternatives[0].mismatch_reasons[0])
        self.assertEqual(ir.excluded_currency_count, 1)

    def test_unit_mismatch_and_partial_coverage_omit_savings(self) -> None:
        sc = _sample_mcp_response(
            [
                {
                    "id": "gid://shopify/p/9",
                    "title": "Liquid Cocoa 350ml",
                    "variants": [
                        _nutella_variant(
                            vid="gid://shopify/ProductVariant/9",
                            title="Liquid Cocoa 350ml",
                            seller_id="gid://shopify/Shop/201",
                            seller_name="Store A",
                            price_paise=30000,
                        )
                    ],
                }
            ]
        )["result"]["structuredContent"]
        offers, _ = parse_shopify_products_to_offers(sc)
        ev = evaluate_offer_for_item(
            offers[0],
            BasketItemRequest(item_id="x", query="Cocoa powder 350g"),
            currency="INR",
        )
        self.assertEqual(ev.match_tier, "ineligible")
        self.assertIn("Unit mismatch", ev.mismatch_reasons[0])

        # Partial coverage: 2 items requested, only 1 covered -> no savings claim
        res = optimize_multi_seller_basket(
            source="shopify_catalog",
            items=[
                BasketItemRequest(item_id="a", query="Drink 350ml"),
                BasketItemRequest(item_id="b", query="Missing item 500g"),
            ],
            offers_by_item={"a": offers, "b": []},
            currency="INR",
            seller_basket_fees=None,
        )
        self.assertTrue(res.partial_coverage)
        self.assertIsNone(res.single_store_baseline)
        self.assertIsNone(res.savings_paise)
        self.assertIn("Best among checked offers", res.coverage_note)


class TestShopifyClientErrorsAndWireEnvelope(unittest.IsolatedAsyncioTestCase):
    async def test_meta_profile_sent_and_retry_after_and_errors(self) -> None:
        seen_bodies: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_bodies.append(json.loads(request.content.decode()))
            if len(seen_bodies) == 1:
                return httpx.Response(
                    429, headers={"Retry-After": "1"}, text="slow down"
                )
            if len(seen_bodies) == 2:
                return httpx.Response(
                    200,
                    json=_sample_mcp_response(
                        [
                            {
                                "id": "gid://shopify/p/1",
                                "title": "Nutella 350g",
                                "variants": [
                                    _nutella_variant(
                                        vid="gid://shopify/ProductVariant/1",
                                        title="Nutella 350g",
                                        seller_id="gid://shopify/Shop/1",
                                        seller_name="Shop 1",
                                        price_paise=37000,
                                    )
                                ],
                            }
                        ]
                    ),
                )
            if len(seen_bodies) == 3:
                return httpx.Response(200, text="{bad-json")
            if len(seen_bodies) == 4:
                return httpx.Response(
                    200, json={"jsonrpc": "2.0", "id": 1, "error": {"code": -32602}}
                )
            return httpx.Response(
                200, json={"jsonrpc": "2.0", "id": 1, "result": {"isError": True}}
            )

        prof = "https://swarm.example.run.app/api/shopify/profile.json"
        client = ShopifyCatalogClient(
            endpoint="https://catalog.shopify.com/api/ucp/mcp",
            profile_url=prof,
            transport=httpx.MockTransport(handler),
        )
        res = await client.search_offers(query="Nutella 350g")
        self.assertEqual(
            seen_bodies[0]["params"]["arguments"]["meta"]["ucp-agent"]["profile"],
            prof,
        )
        self.assertEqual(len(res["offers"]), 1)
        # Second identical search hits transient cache without new network call
        res_cached = await client.search_offers(query="Nutella 350g")
        self.assertTrue(res_cached["cached"])
        self.assertEqual(len(seen_bodies), 2)

        with self.assertRaises(ShopifyCatalogError) as e1:
            await client.search_offers(query="Nutella 350g", refresh=True)
        self.assertEqual(e1.exception.error_class, "malformed_json")

        with self.assertRaises(ShopifyCatalogError) as e2:
            await client.search_offers(query="Biscoff 400g", refresh=True)
        self.assertEqual(e2.exception.error_class, "jsonrpc_-32602")

        with self.assertRaises(ShopifyCatalogError) as e3:
            await client.search_offers(query="Green Tea 100g", refresh=True)
        self.assertEqual(e3.exception.error_class, "tool_is_error")


class TestShopifyApiFlagsAndCheckoutIsolation(unittest.TestCase):
    def _make_client(self, stub_fn) -> TestClient:
        app = FastAPI()
        sc = ShopifyCatalogClient(
            endpoint="https://catalog.shopify.com/api/ucp/mcp",
            profile_url="https://swarm.example.run.app/api/shopify/profile.json",
            transport=httpx.MockTransport(stub_fn),
        )
        app.include_router(create_shopify_router(client=sc))
        return TestClient(app)

    def test_all_four_feature_flag_combinations(self) -> None:
        stub = lambda r: httpx.Response(200, json=_sample_mcp_response([]))  # noqa: E731
        tc = self._make_client(stub)
        combos = [
            ("0", "0", False, False, 404, 404),
            ("0", "1", False, False, 404, 404),  # compare requires search!
            ("1", "0", True, False, 200, 404),
            ("1", "1", True, True, 200, 200),
        ]
        for s_flag, c_flag, exp_s, exp_c, exp_s_code, exp_c_code in combos:
            with patch.dict(
                os.environ,
                {
                    "SWARM_SHOPIFY_SEARCH": s_flag,
                    "SWARM_SHOPIFY_COMPARE": c_flag,
                    "SWARM_LIVE_COMPARE": "0",
                },
                clear=False,
            ):
                cfg = tc.get("/api/shopify/config").json()
                self.assertEqual(cfg["search_enabled"], exp_s)
                self.assertEqual(cfg["compare_enabled"], exp_c)
                rs = tc.post("/api/shopify/search", json={"query": "Nutella 350g"})
                rc = tc.post(
                    "/api/shopify/compare",
                    json={"items": [{"query": "Nutella 350g", "quantity": 1}]},
                )
                self.assertEqual(rs.status_code, exp_s_code)
                self.assertEqual(rc.status_code, exp_c_code)
                # Profile & sample basket ALWAYS available regardless of Shopify flags
                self.assertEqual(tc.get("/api/shopify/profile.json").status_code, 200)
                self.assertEqual(
                    tc.post("/api/sample-basket/solve", json={}).status_code, 200
                )

    def test_checkout_isolation_blocks_catalog_and_sample_ids(self) -> None:
        from backend.main import app as swarm_app

        tc = TestClient(swarm_app)
        # Ensure public Shopify profile keeps cacheable Cache-Control and sets no cookie
        prof_r = tc.get("/api/shopify/profile.json")
        self.assertEqual(prof_r.status_code, 200)
        self.assertIn("public, max-age=", prof_r.headers.get("cache-control", ""))
        self.assertNotIn("set-cookie", {k.lower() for k in prof_r.headers.keys()})
        # Ensure engine exists for any untouched path
        for bad_id in ("cmp_123", "cat_abc", "shopify_456", "sample_789"):
            r_app = tc.post(
                f"/api/plans/{bad_id}/approve", json={"rev": 1, "digest": "x"}
            )
            r_chk = tc.post(
                f"/api/plans/{bad_id}/checkout",
                json={"rev": 1, "digest": "x"},
                headers={"Idempotency-Key": "k1"},
            )
            r_exp = tc.get(f"/api/plans/{bad_id}/ucp/A")
            self.assertEqual(r_app.status_code, 400, bad_id)
            self.assertEqual(r_chk.status_code, 400, bad_id)
            self.assertEqual(r_exp.status_code, 400, bad_id)


if __name__ == "__main__":
    unittest.main()

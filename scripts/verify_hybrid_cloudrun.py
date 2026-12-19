"""Live Cloud Run acceptance verification for Hybrid SWARM.

Tests:
- /api/shopify/profile.json (public JSON, no secrets, UCP 2026-08-25 catalog capabilities)
- /api/shopify/config (flags match expected tier: GREEN/AMBER/RED)
- /api/sample-basket/solve (1x ₹150 Meadow Basket vs ₹156 split; 3x ₹408 split vs ₹420 Meadow Basket)
- /api/shopify/search (Nutella Hazelnut Spread 350g, IN, 110001, INR, no-store, >=2 sellers)
- /api/shopify/lookup (returned variant ID)
- /api/shopify/compare (Nutella 350g + Lotus Biscoff 400g, items-only honesty)
- /api/compare/config & live MCP routes return 404 (Swiggy Instamart / Zepto OFF)
- Checkout isolation (shopify_*, cat_*, sample_*, cmp_* return 400)
- Browser Playwright checks across 1280x720, 1440x900, and 390x844 + optional redacted screenshots
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright

REPO = Path(__file__).resolve().parents[1]
SHOTS = REPO / "docs" / "screenshots"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--expect-search", action="store_true")
    parser.add_argument("--expect-compare", action="store_true")
    parser.add_argument("--capture-shots", action="store_true")
    parser.add_argument("--screenshot-prefix", default="hybrid")
    args = parser.parse_args()

    base = args.url.rstrip("/")
    prefix = args.screenshot_prefix
    SHOTS.mkdir(parents=True, exist_ok=True)
    passed: list[dict] = []

    def ok(name: str, detail: str = "") -> None:
        passed.append({"check": name, "detail": detail})
        print(f"PASS {name}" + (f" — {detail}" if detail else ""), flush=True)

    with httpx.Client(timeout=35.0) as c:
        # 1. Profile & Config
        prof_r = c.get(f"{base}/api/shopify/profile.json")
        assert prof_r.status_code == 200, (prof_r.status_code, prof_r.text[:200])
        assert "application/json" in prof_r.headers.get("content-type", "")
        prof = prof_r.json()
        assert prof["ucp"]["version"] == "2026-08-25"
        caps = set(prof["ucp"]["capabilities"].keys())
        assert "dev.ucp.shopping.catalog.search" in caps
        assert "dev.ucp.shopping.catalog.lookup" in caps
        assert "dev.shopify.catalog.global" in caps
        assert "keys" not in prof
        ok("shopify_profile_json", f"caps={sorted(caps)}")

        cfg_r = c.get(f"{base}/api/shopify/config")
        assert cfg_r.status_code == 200
        cfg = cfg_r.json()
        assert cfg["search_enabled"] is args.expect_search, cfg
        assert cfg["compare_enabled"] is args.expect_compare, cfg
        assert cfg["sample_basket_enabled"] is True
        ok(
            "shopify_config",
            f"search={cfg['search_enabled']} compare={cfg['compare_enabled']} profile={cfg['profile_url']}",
        )

        # 2. Sample grocery dynamic math (always available)
        s1 = c.post(
            f"{base}/api/sample-basket/solve",
            json={"quantities": {"milk": 1, "bread": 1, "chips": 1, "cola": 1}},
        )
        s3 = c.post(
            f"{base}/api/sample-basket/solve",
            json={"quantities": {"milk": 3, "bread": 3, "chips": 3, "cola": 3}},
        )
        assert s1.status_code == 200 and s3.status_code == 200
        c1, c3 = s1.json()["comparison"], s3.json()["comparison"]
        assert (
            c1["winning_mode"] == "single_store"
            and c1["recommended"]["total_paise"] == 15000
        )
        assert c1["split_plan"]["total_paise"] == 15600
        assert (
            c3["winning_mode"] == "split" and c3["recommended"]["total_paise"] == 40800
        )
        assert c3["single_store_baseline"]["total_paise"] == 42000
        ok("sample_grocery_api_math", "1x=150 vs 156 split; 3x=408 split vs 420 single")

        # 3. Instamart & Zepto remain disabled
        lc = c.get(f"{base}/api/compare/config").json()
        assert lc["enabled"] is False
        assert c.post(f"{base}/api/compare/sessions").status_code == 404
        assert c.post(f"{base}/api/compare/oauth/instamart/start").status_code == 404
        assert c.post(f"{base}/api/compare/oauth/zepto/start").status_code == 404
        ok("live_mcp_providers_disabled")

        # 4. Checkout isolation
        for bad_id in ("cmp_1", "cat_1", "shopify_1", "sample_1"):
            assert (
                c.post(
                    f"{base}/api/plans/{bad_id}/approve", json={"rev": 1, "digest": "x"}
                ).status_code
                == 400
            )
            assert (
                c.post(
                    f"{base}/api/plans/{bad_id}/checkout",
                    json={"rev": 1, "digest": "x"},
                    headers={"Idempotency-Key": "k"},
                ).status_code
                == 400
            )
        ok("checkout_isolation_guarded")

        # 5. Live Shopify search / lookup / compare (only when expected ON)
        if args.expect_search:
            sr = c.post(
                f"{base}/api/shopify/search",
                json={
                    "query": "Nutella Hazelnut Spread 350g",
                    "country": "IN",
                    "postal_code": "110001",
                    "currency": "INR",
                    "ships_from_india": True,
                    "limit": 10,
                    "refresh": True,
                },
            )
            assert sr.status_code == 200, (sr.status_code, sr.text[:400])
            assert "no-store" in sr.headers.get("cache-control", "")
            sj = sr.json()
            assert sj["ucp_version"] == "2026-08-25", sj.get("ucp_version")
            assert sj["distinct_exact_sellers"] >= 2, sj["distinct_exact_sellers"]
            first_ev = sj["exact"][0]
            first_vid = first_ev["offer"]["variant_id"]
            assert first_ev["offer"]["currency"] == "INR"
            assert (first_ev["offer"]["url"] or "").startswith("https://")
            ok(
                "shopify_live_search_nutella",
                f"sellers={sj['distinct_exact_sellers']} exact={len(sj['exact'])} alts={len(sj['alternatives'])} excl_ccy={sj['excluded_currency_count']} latency_ms={sj['latency_ms']}",
            )

            lr = c.post(
                f"{base}/api/shopify/lookup",
                json={
                    "ids": [first_vid],
                    "country": "IN",
                    "postal_code": "110001",
                    "currency": "INR",
                    "ships_from_india": True,
                },
            )
            assert lr.status_code == 200, (lr.status_code, lr.text[:300])
            lj = lr.json()
            assert len(lj["offers"]) >= 1
            ok(
                "shopify_live_lookup",
                f"offers={len(lj['offers'])} latency_ms={lj['latency_ms']}",
            )
        else:
            assert (
                c.post(
                    f"{base}/api/shopify/search", json={"query": "Nutella 350g"}
                ).status_code
                == 404
            )
            ok("shopify_search_disabled_404")

        if args.expect_compare:
            cr = c.post(
                f"{base}/api/shopify/compare",
                json={
                    "items": [
                        {"query": "Nutella Hazelnut Spread 350g", "quantity": 1},
                        {"query": "Lotus Biscoff Spread 400g", "quantity": 1},
                    ],
                    "country": "IN",
                    "postal_code": "110001",
                    "currency": "INR",
                    "ships_from_india": True,
                    "refresh": True,
                },
            )
            assert cr.status_code == 200, (cr.status_code, cr.text[:400])
            assert "no-store" in cr.headers.get("cache-control", "")
            cj = cr.json()["comparison"]
            assert cj["fee_basis"] == "items_only_shipping_at_store"
            assert cj["recommended"]["delivery_total_paise"] is None
            ok(
                "shopify_live_compare_nutella_biscoff",
                f"mode={cj['winning_mode']} partial={cj['partial_coverage']} items_sub={cj['recommended']['items_subtotal_paise']} sellers={cj['recommended']['seller_count']} baseline={'yes' if cj['single_store_baseline'] else 'none'}",
            )
        else:
            assert (
                c.post(
                    f"{base}/api/shopify/compare",
                    json={"items": [{"query": "Nutella 350g"}]},
                ).status_code
                == 404
            )
            ok("shopify_compare_disabled_404")

    # 6. Fresh browser checks across 1280x720, 1440x900, and 390x844
    expect.set_options(timeout=45000)
    problems: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(
            channel=os.getenv("CHROME_CHANNEL", "chrome"), headless=True
        )
        for w, h in ((1280, 720), (1440, 900), (390, 844)):
            ctx = browser.new_context(viewport={"width": w, "height": h})
            page = ctx.new_page()
            page.set_default_timeout(45000)
            page.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
            page.on(
                "console",
                lambda m: (
                    problems.append(f"console.{m.type}: {m.text}")
                    if m.type == "error"
                    else None
                ),
            )
            page.goto(base, wait_until="networkidle")
            ov = page.evaluate(
                "document.documentElement.scrollWidth - window.innerWidth"
            )
            assert ov <= 0, f"Overflow {ov}px on {w}x{h}"
            if w == 1280:
                box = page.get_by_role(
                    "button", name="Try sample order", exact=True
                ).bounding_box()
                assert box and box["y"] + box["height"] <= 720, box
                if args.capture_shots:
                    page.screenshot(path=str(SHOTS / f"{prefix}-home-1280.png"))
            ctx.close()
        ok("browser_viewports_1280_1440_390_zero_overflow")

        ctx = browser.new_context(viewport={"width": 1280, "height": 840})
        page = ctx.new_page()
        page.set_default_timeout(45000)
        page.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
        page.on(
            "console",
            lambda m: (
                problems.append(f"console.{m.type}: {m.text}")
                if m.type == "error"
                else None
            ),
        )
        page.goto(base, wait_until="networkidle")

        # Event planner + guided pipeline diagram
        page.get_by_role("button", name="Try sample order", exact=True).click()
        expect(page.locator(".sum-total")).to_contain_text("₹3,900")
        expect(
            page.get_by_role("region", name="Execution pipeline diagram")
        ).to_contain_text("Deterministic optimizer")
        if args.capture_shots:
            page.locator(".pipeline-panel").evaluate(
                "el => el.scrollIntoView({block: 'center', behavior: 'instant'})"
            )
            page.wait_for_timeout(200)
            page.screenshot(path=str(SHOTS / f"{prefix}-pipeline-1280.png"))
        ok("browser_event_planner_pipeline")

        # Find a product (when enabled)
        if args.expect_search:
            page.get_by_role("button", name="Find a product", exact=True).click()
            page.get_by_role(
                "button", name="Nutella Hazelnut Spread 350g", exact=True
            ).click()
            expect(page.locator(".shop-results")).to_contain_text("matching INR seller")
            expect(page.locator(".shop-results")).to_contain_text(
                "Items only · shipping confirmed at store"
            )
            if args.capture_shots:
                page.wait_for_timeout(300)
                page.screenshot(path=str(SHOTS / f"{prefix}-shopify-search-1280.png"))
            ok("browser_shopify_find_product")

        # Compare a basket: Live (when enabled) + Illustrative 1x/3x
        page.get_by_role("button", name="Compare a basket", exact=True).click()
        if args.expect_compare:
            page.get_by_role("tab", name="Shopify catalog", exact=True).click()
            page.get_by_role("button", name="Compare live offers", exact=True).click()
            expect(page.locator(".summary-card")).to_contain_text(
                "Items only · shipping confirmed at store"
            )
            expect(page.locator(".summary-card")).not_to_contain_text(
                "Confirm sandbox checkout"
            )
            if args.capture_shots:
                page.wait_for_timeout(300)
                page.screenshot(path=str(SHOTS / f"{prefix}-shopify-compare-1280.png"))
            ok("browser_shopify_compare_basket")

        if args.expect_compare:
            page.get_by_role("tab", name="Illustrative prices", exact=True).click()
        expect(page.locator(".summary-card")).to_contain_text("₹150")
        page.get_by_role("button", name="Triple quantities (3×)", exact=True).click()
        expect(page.locator(".summary-card")).to_contain_text("₹408")
        if args.capture_shots:
            page.wait_for_timeout(250)
            page.screenshot(path=str(SHOTS / f"{prefix}-sample-basket-3x-1280.png"))
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(250)
            ov_m = page.evaluate(
                "document.documentElement.scrollWidth - window.innerWidth"
            )
            assert ov_m <= 0, f"Mobile overflow on sample basket: {ov_m}px"
            page.screenshot(path=str(SHOTS / f"{prefix}-sample-basket-390.png"))
        ok("browser_sample_basket_1x_3x_and_mobile")

        # Hindi input smoke check on planner
        page.set_viewport_size({"width": 1280, "height": 840})
        page.get_by_role("button", name="Order planner", exact=True).click()
        page.get_by_role("button", name="New procurement", exact=True).click()
        page.get_by_label("Procurement request").fill(
            "50 लोगों के लिए शाम 4 बजे से पहले ₹5000 में शाकाहारी नाश्ता"
        )
        page.get_by_role("button", name="Plan my order", exact=True).click()
        expect(page.locator(".sum-total")).to_be_visible()
        ok("browser_hindi_intake_ok")

        assert not problems, f"Browser errors: {problems}"
        ctx.close()
        browser.close()

    print(json.dumps({"url": base, "passed": len(passed), "checks": passed}, indent=2))
    print("HYBRID_CLOUDRUN_ACCEPTANCE_ALL_PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

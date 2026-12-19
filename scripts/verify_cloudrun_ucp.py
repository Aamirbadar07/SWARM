"""Live Cloud Run acceptance verification for SWARM UCP 2026-08-25 & Inspector.

Drives real Playwright Chromium + httpx checks against either a zero-traffic candidate tag URL
or the canonical public Cloud Run URL. Prints NO secrets, cookies, or tokens.
"""

from __future__ import annotations

import argparse
import io
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
from PIL import Image, ImageDraw
from playwright.sync_api import expect, sync_playwright

REPO = Path(__file__).resolve().parents[1]
SHOTS = REPO / "docs" / "screenshots"


def _make_tiny_synth_png() -> bytes:
    img = Image.new("RGB", (480, 180), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((20, 30), "50 people veg snacks drinks desserts", fill=(10, 41, 37))
    draw.text((20, 70), "Budget Rs 5000 before 4 PM", fill=(10, 41, 37))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--merchant-urls", nargs="*", default=[])
    parser.add_argument("--screenshot-prefix", default="cloudrun-ucp")
    parser.add_argument("--skip-photo", action="store_true")
    parser.add_argument("--capture-shots", action="store_true")
    args = parser.parse_args()

    base = args.url.rstrip("/")
    prefix = args.screenshot_prefix
    SHOTS.mkdir(parents=True, exist_ok=True)
    results: list[dict] = []

    def ok(name: str, detail: str = "") -> None:
        results.append({"check": name, "status": "PASS", "detail": detail})
        print(f"PASS {name}" + (f" — {detail}" if detail else ""), flush=True)

    # 1. Public endpoints, platform profile, and verification summary
    with httpx.Client(timeout=35.0) as c:
        h = c.get(f"{base}/api/health")
        assert h.status_code == 200, (h.status_code, h.text)
        hj = h.json()
        assert hj.get("database") == "ok" and hj.get("sandbox") is True, hj
        assert "usage" not in hj and "auth_mode" not in hj, hj
        ok("api_health_minimal", f"database=ok mode={hj.get('mode')}")

        cfg_r = c.get(f"{base}/api/ucp/config")
        assert cfg_r.status_code == 200, cfg_r.text
        cfg = cfg_r.json()
        assert cfg["enabled"] is True and cfg["inspector_enabled"] is True, cfg
        assert cfg["ucp_version"] == "2026-08-25", cfg
        assert cfg["pinned_schema_count"] == 87, cfg
        assert len(cfg["merchants"]) == 3, cfg
        assert all(m["origin"].startswith("https://") for m in cfg["merchants"]), cfg
        assert cfg["platform_profile_url"] == f"{base}/.well-known/ucp", cfg
        ok(
            "ucp_config",
            f"version={cfg['ucp_version']} schemas={cfg['pinned_schema_count']} merchants=3",
        )

        prof_r = c.get(f"{base}/.well-known/ucp")
        assert prof_r.status_code == 200, prof_r.text
        assert "application/json" in prof_r.headers.get("content-type", ""), (
            prof_r.headers
        )
        assert "max-age=" in prof_r.headers.get("cache-control", ""), prof_r.headers
        prof = prof_r.json()
        assert prof["ucp"]["version"] == "2026-08-25", prof
        assert prof.get("keys") and "d" not in prof["keys"][0], "private key leak!"
        ok("platform_profile_well_known_ucp", f"kid={prof['keys'][0]['kid'][:12]}...")

        ver_r = c.get(f"{base}/api/ucp/verification")
        assert ver_r.status_code == 200, ver_r.text
        ver = ver_r.json()
        assert ver.get("available") is True and ver.get("stale") is False, ver
        assert len(ver.get("runs") or []) >= 3, ver
        ok("ucp_verification_evidence", f"runs={len(ver['runs'])} stale=False")

        # 2. Provider-off enforcement (Swiggy Instamart & Zepto MUST fail closed!)
        lcfg = c.get(f"{base}/api/compare/config")
        assert lcfg.status_code == 200, lcfg.text
        lj = lcfg.json()
        assert lj["enabled"] is False, lj
        assert lj["providers"]["instamart"]["enabled"] is False, lj
        assert lj["providers"]["zepto"]["enabled"] is False, lj
        assert c.get(f"{base}/api/compare/connections").status_code == 404
        assert c.post(f"{base}/api/compare/sessions").status_code == 404
        assert c.post(f"{base}/api/compare/oauth/instamart/start").status_code == 404
        assert c.post(f"{base}/api/compare/oauth/zepto/start").status_code == 404
        ok("providers_disabled_fail_closed", "all live MCP routes return 404")

        # 3. Private merchant anonymous access must be blocked (403)
        for m_url in args.merchant_urls:
            mr = httpx.get(f"{m_url.rstrip('/')}/.well-known/ucp", timeout=15.0)
            mh = httpx.get(f"{m_url.rstrip('/')}/health", timeout=15.0)
            assert mr.status_code == 403 and mh.status_code == 403, (
                m_url,
                mr.status_code,
                mh.status_code,
            )
        if args.merchant_urls:
            ok(
                "merchants_private_iam_blocked",
                f"{len(args.merchant_urls)}/3 returned 403 anonymously",
            )

        # 4. Concurrent platform profile callback stress sanity (zero event-loop deadlock)
        def _hit_prof(_):
            return httpx.get(f"{base}/.well-known/ucp", timeout=20.0).status_code

        with ThreadPoolExecutor(4) as pool:
            codes = list(pool.map(_hit_prof, range(4)))
        assert all(code == 200 for code in codes), codes
        ok("concurrent_well_known_ucp_callbacks", f"codes={codes}")

    # 5. Full fresh-browser Playwright acceptance suite
    expect.set_options(timeout=45000)
    problems: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(
            channel=os.getenv("CHROME_CHANNEL", "chrome"), headless=True
        )
        ctx1 = browser.new_context(viewport={"width": 1280, "height": 900})
        page = ctx1.new_page()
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
        page.on(
            "response",
            lambda r: (
                problems.append(f"HTTP {r.status} {r.url}") if r.status >= 400 else None
            ),
        )

        # Verify ?view=compare does NOT surface live provider UI
        page.goto(f"{base}/?view=compare", wait_until="networkidle")
        expect(page.get_by_role("button", name="Compare live prices")).to_have_count(0)
        expect(
            page.get_by_role("heading", name="UCP multi-merchant checkout")
        ).to_be_visible()
        expect(page.locator(".ucp-sandbox-panel")).to_contain_text(
            "UCP sandbox · Simulated merchants and payments · No real purchases"
        )
        ok("browser_disclosure_and_no_live_compare_ui")

        # Try sample order -> ₹3,900
        page.get_by_role("button", name="Try sample order", exact=True).click()
        expect(page.locator(".sum-total")).to_contain_text("₹3,900")
        sid1 = page.evaluate("localStorage.getItem('session')")
        assert sid1

        # Discover & negotiate across 3 private IAM Cloud Run merchants
        page.get_by_role("button", name="Discover & negotiate UCP", exact=True).click()
        expect(page.locator(".ucp-merchants-strip")).to_contain_text("Garden Kitchen")
        expect(page.locator(".ucp-merchants-strip")).to_contain_text("Citrus Market")
        expect(page.locator(".ucp-merchants-strip")).to_contain_text("Cocoa Corner")
        expect(page.locator(".ucp-merchants-strip")).to_contain_text("UCP 2026-08-25")
        ok("browser_ucp_discovery_3_cloudrun_merchants")

        # Prepare 3 checkouts -> ₹3,900
        page.get_by_role("button", name="Prepare UCP checkouts", exact=True).click()
        expect(
            page.get_by_role("button", name="Approve UCP checkouts (₹3,900)")
        ).to_be_visible()
        if args.capture_shots:
            page.locator(".ucp-sandbox-panel").evaluate(
                "el => el.scrollIntoView({block: 'start', behavior: 'instant'})"
            )
            page.wait_for_timeout(200)
            page.screenshot(path=str(SHOTS / f"{prefix}-discovery-1280.png"))
        ok("browser_ucp_prepare_3900")

        # Legacy 2026-01-23 export preserved
        leg = page.request.get(f"{base}/api/plans/{sid1}/ucp/A")
        assert leg.status == 200 and leg.json()["currency"] == "INR"
        ok("legacy_2026_01_23_export_preserved")

        # Replan Before 3 PM -> ₹4,050, 2:45 PM IST -> Update (cancel C, update A+B)
        page.evaluate("window.scrollTo(0, 0)")
        page.get_by_role("button", name="Before 3 PM", exact=True).click()
        expect(page.locator(".sum-total")).to_contain_text("₹4,050")
        expect(page.locator(".summary-card")).to_contain_text("2:45 PM IST")
        page.get_by_role(
            "button", name="Update UCP checkouts (Rev 3)", exact=True
        ).click()
        expect(page.locator(".ucp-checkouts-list")).to_contain_text(
            "superseded (canceled)"
        )
        expect(
            page.get_by_role("button", name="Approve UCP checkouts (₹4,050)")
        ).to_be_visible()
        ok("browser_ucp_replan_before_3pm_4050")

        # Approve & Complete -> 2 simulated receipts
        page.get_by_role(
            "button", name="Approve UCP checkouts (₹4,050)", exact=True
        ).click()
        page.get_by_role("button", name="Complete UCP checkouts", exact=True).click()
        expect(page.locator(".ucp-checkouts-list")).to_contain_text("ORD-A-")
        expect(page.locator(".ucp-checkouts-list")).to_contain_text("ORD-B-")
        if args.capture_shots:
            page.locator(".ucp-sandbox-panel").evaluate(
                "el => el.scrollIntoView({block: 'start', behavior: 'instant'})"
            )
            page.wait_for_timeout(200)
            page.screenshot(path=str(SHOTS / f"{prefix}-replan-completed-1280.png"))

        # Verify same-origin receipt proxy link returns 200 HTML
        receipt_href = (
            page.locator(".ucp-receipt-chip a").first.get_attribute("href") or ""
        )
        assert receipt_href.startswith(f"/api/ucp/sessions/{sid1}/orders/"), (
            receipt_href
        )
        rec_r = page.request.get(f"{base}{receipt_href}")
        assert (
            rec_r.status == 200
            and "Simulated Sandbox Order Confirmation" in rec_r.text()
        )
        ok("same_origin_receipt_proxy_verified", receipt_href)

        # Idempotent double-complete check via API (same state/key -> same receipts!)
        ucp_st = page.request.get(f"{base}/api/ucp/sessions/{sid1}").json()
        ord_a_id = ucp_st["checkouts"]["A"]["order"]["id"]
        ord_b_id = ucp_st["checkouts"]["B"]["order"]["id"]
        retry_r = page.request.post(
            f"{base}/api/ucp/sessions/{sid1}/complete",
            data={"rev": ucp_st["plan_rev"], "digest": ucp_st["current_digest"]},
        )
        assert retry_r.status == 200
        retry_st = retry_r.json()
        assert retry_st["checkouts"]["A"]["order"]["id"] == ord_a_id
        assert retry_st["checkouts"]["B"]["order"]["id"] == ord_b_id
        ok("ucp_idempotent_double_complete_verified")

        # Reload persistence from Firestore
        page.reload(wait_until="networkidle")
        expect(page.locator(".ucp-checkouts-list")).to_contain_text(ord_a_id)
        expect(page.locator(".ucp-checkouts-list")).to_contain_text(ord_b_id)
        ok("firestore_reload_persistence_verified")

        # Inspector: all 5 tabs + sanitized JSON download + Escape + mobile 390x844
        page.get_by_role("button", name="Inspect UCP", exact=True).click()
        drawer = page.get_by_role("dialog", name="Inspect UCP protocol traffic")
        expect(drawer).to_be_visible()
        for tab_name, expected_txt in (
            ("Discovery", "Passed pinned 2026-08-25 schema"),
            ("Negotiation", "dev.ucp.shopping.checkout"),
            ("Checkout", "Authoritative multi-merchant summary"),
            ("Verification", "Target Release: UCP 2026-08-25"),
            ("Messages", "POST /ucp/v1/checkout-sessions"),
        ):
            drawer.get_by_role("tab", name=tab_name, exact=True).click()
            expect(drawer).to_contain_text(expected_txt)
        if args.capture_shots:
            page.wait_for_timeout(200)
            page.screenshot(path=str(SHOTS / f"{prefix}-inspector-messages-1280.png"))

        # Check sanitized trace export has zero secrets/PII/ID tokens
        exp_r = page.request.get(f"{base}/api/ucp/sessions/{sid1}/traces/export")
        assert exp_r.status == 200
        exp_txt = exp_r.text()
        for forbidden in (
            "success_token",
            "sandbox-buyer@swarm.local.test",
            "X-Serverless-Authorization",
            "BEGIN PRIVATE KEY",
        ):
            assert forbidden not in exp_txt, f"Sensitive leak in export: {forbidden}"
        ok("inspector_5_tabs_and_sanitized_export")

        # Desktop & mobile overflow + Escape close
        assert (
            page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            <= 0
        )
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(250)
        assert (
            page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            <= 0
        )
        if args.capture_shots:
            page.screenshot(path=str(SHOTS / f"{prefix}-mobile-390.png"))
        page.keyboard.press("Escape")
        expect(drawer).to_have_count(0)
        ok("inspector_responsive_and_escape_close")

        # Second independent browser context: cross-session isolation + independent stock!
        ctx2 = browser.new_context(viewport={"width": 1280, "height": 900})
        page2 = ctx2.new_page()
        page2.set_default_timeout(45000)
        page2.goto(base, wait_until="networkidle")
        assert page2.request.get(f"{base}/api/ucp/sessions/{sid1}").status == 404
        assert page2.request.get(f"{base}/api/ucp/sessions/{sid1}/traces").status == 404
        assert page2.request.get(f"{base}{receipt_href}").status == 404
        page2.get_by_role("button", name="Try sample order", exact=True).click()
        expect(page2.locator(".sum-total")).to_contain_text("₹3,900")
        page2.get_by_role("button", name="Discover & negotiate UCP", exact=True).click()
        expect(page2.locator(".ucp-merchants-strip")).to_contain_text("UCP 2026-08-25")
        page2.get_by_role("button", name="Prepare UCP checkouts", exact=True).click()
        expect(
            page2.get_by_role("button", name="Approve UCP checkouts (₹3,900)")
        ).to_be_visible()
        ok("cross_session_isolation_and_independent_stock")

        # Optional: 1 bounded synthetic PNG upload test on existing planner
        if not args.skip_photo:
            s3 = page2.request.post(f"{base}/api/sessions", data={}).json()
            png_bytes = _make_tiny_synth_png()
            up_r = page2.request.post(
                f"{base}/api/sessions/{s3['id']}/upload",
                multipart={
                    "rev": str(s3["rev"]),
                    "message": "",
                    "file": {
                        "name": "list.png",
                        "mimeType": "image/png",
                        "buffer": png_bytes,
                    },
                },
            )
            assert up_r.status == 200, up_r.text()
            ok(
                "existing_planner_photo_intake_ok",
                f"status={up_r.json().get('status')}",
            )

        # Check original planner sheets + quick edit work on ctx2
        page2.get_by_role("button", name="Budget ₹4,000", exact=True).click()
        expect(page2.locator(".sum-total")).to_contain_text("₹3,900")
        page2.get_by_role("button", name="History", exact=True).click()
        expect(page2.locator("dialog[open]")).to_be_visible()
        page2.keyboard.press("Escape")
        ok("existing_planner_quick_edit_and_sheets")

        assert not problems, f"Browser/HTTP errors detected: {problems}"
        ctx2.close()
        ctx1.close()
        browser.close()

    print(
        json.dumps({"url": base, "passed": len(results), "checks": results}, indent=2)
    )
    print("CLOUDRUN_UCP_ACCEPTANCE_ALL_PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

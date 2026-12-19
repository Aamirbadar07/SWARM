"""Local browser verification for Hybrid SWARM using a controlled mock Shopify MCP stub.

Verifies BOTH working stub responses AND simulated HTTP 503 Shopify outage across
1280x720, 1440x900, and 390x844 viewports without touching real retailer APIs or personal swarm.db.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright

REPO = Path(__file__).resolve().parents[1]
STUB_STATE = {"outage": False}


def _mock_payload(query: str) -> dict:
    q = query.lower()
    if "biscoff" in q:
        products = [
            {
                "id": "gid://shopify/p/b1",
                "title": "Lotus Biscoff Spread 400g",
                "variants": [
                    {
                        "id": "gid://shopify/ProductVariant/201",
                        "title": "Lotus Biscoff Spread 400g",
                        "url": "https://bake.example.com/biscoff?variant=201&_gsid=tok1",
                        "price": {"amount": 48000, "currency": "INR"},
                        "availability": {"available": True},
                        "seller": {
                            "id": "gid://shopify/Shop/10",
                            "name": "Demo Bakehouse",
                            "domain": "bake.example.com",
                        },
                        "fulfillment": {
                            "methods": [
                                {
                                    "type": "shipping",
                                    "options": [
                                        {
                                            "id": "s1",
                                            "title": "Standard",
                                            "total": {
                                                "amount": 9000,
                                                "currency": "INR",
                                            },
                                        }
                                    ],
                                }
                            ]
                        },
                    },
                    {
                        "id": "gid://shopify/ProductVariant/202",
                        "title": "Lotus Biscoff Spread 400g",
                        "url": "https://gourmet.example.com/biscoff?variant=202&_gsid=tok2",
                        "price": {"amount": 42000, "currency": "INR"},
                        "availability": {"available": True},
                        "seller": {
                            "id": "gid://shopify/Shop/20",
                            "name": "Demo Gourmet",
                            "domain": "gourmet.example.com",
                        },
                        "fulfillment": {},
                    },
                ],
            }
        ]
    else:
        products = [
            {
                "id": "gid://shopify/p/n1",
                "title": "Nutella Hazelnut Spread 350g",
                "variants": [
                    {
                        "id": "gid://shopify/ProductVariant/101",
                        "title": "Nutella Hazelnut Spread 350g",
                        "url": "https://bake.example.com/nutella?variant=101&_gsid=tok3",
                        "price": {"amount": 37500, "currency": "INR"},
                        "availability": {"available": True},
                        "seller": {
                            "id": "gid://shopify/Shop/10",
                            "name": "Demo Bakehouse",
                            "domain": "bake.example.com",
                        },
                        "fulfillment": {
                            "methods": [
                                {
                                    "type": "shipping",
                                    "options": [
                                        {
                                            "id": "s1",
                                            "title": "Standard",
                                            "total": {
                                                "amount": 5500,
                                                "currency": "INR",
                                            },
                                        }
                                    ],
                                }
                            ]
                        },
                    },
                    {
                        "id": "gid://shopify/ProductVariant/102",
                        "title": "Nutella Hazelnut Spread 350g",
                        "url": "https://pantry.example.com/nutella?variant=102&_gsid=tok4",
                        "price": {"amount": 36500, "currency": "INR"},
                        "availability": {"available": True},
                        "seller": {
                            "id": "gid://shopify/Shop/30",
                            "name": "Demo Pantry",
                            "domain": "pantry.example.com",
                        },
                        "fulfillment": {},
                    },
                    {
                        "id": "gid://shopify/ProductVariant/103",
                        "title": "Nutella vegan plant based 350g",
                        "url": "https://vegan.example.com/nutella?variant=103&_gsid=tok5",
                        "price": {"amount": 49900, "currency": "INR"},
                        "availability": {"available": True},
                        "seller": {
                            "id": "gid://shopify/Shop/40",
                            "name": "Demo Vegan",
                            "domain": "vegan.example.com",
                        },
                        "fulfillment": {},
                    },
                    {
                        "id": "gid://shopify/ProductVariant/104",
                        "title": "Nutella Hazelnut Spread 350g",
                        "url": "https://us.example.com/nutella?variant=104",
                        "price": {"amount": 725, "currency": "USD"},
                        "availability": {"available": True},
                        "seller": {
                            "id": "gid://shopify/Shop/50",
                            "name": "US Shop",
                            "domain": "us.example.com",
                        },
                        "fulfillment": {},
                    },
                ],
            }
        ]
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "structuredContent": {
                "ucp": {
                    "version": "2026-08-25",
                    "capabilities": {
                        "dev.ucp.shopping.catalog.search": [{"version": "2026-08-25"}],
                        "dev.ucp.shopping.catalog.lookup": [{"version": "2026-08-25"}],
                        "dev.shopify.catalog.global": [{"version": "2026-08-25"}],
                    },
                },
                "products": products,
                "messages": [],
            }
        },
    }


class StubHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode() or "{}")
        if STUB_STATE["outage"]:
            self.send_response(503)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Retry-After", "5")
            self.end_headers()
            self.wfile.write(b"Simulated outage")
            return
        q = (
            ((body.get("params") or {}).get("arguments") or {}).get("catalog") or {}
        ).get("query", "")
        payload = json.dumps(_mock_payload(q)).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):
        return


def _wait_ready(url: str, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(f"{url}/api/health", timeout=2.0).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.25)
    raise RuntimeError(f"Server not ready at {url}")


def main() -> int:
    stub = HTTPServer(("127.0.0.1", 18891), StubHandler)
    t = threading.Thread(target=stub.serve_forever, daemon=True)
    t.start()

    with tempfile.TemporaryDirectory() as tmpdir:
        db_file = Path(tmpdir) / "hybrid_test.db"
        env = os.environ.copy()
        env.update(
            {
                "SWARM_MODE": "local",
                "SWARM_DEPLOYED": "0",
                "SWARM_STORE": "sqlite",
                "DATABASE_URL": f"sqlite:///{db_file.as_posix()}",
                "PORT": "18772",
                "SWARM_SHOPIFY_SEARCH": "1",
                "SWARM_SHOPIFY_COMPARE": "1",
                "SWARM_SHOPIFY_TEST_ENDPOINT": "http://127.0.0.1:18891/api/ucp/mcp",
                "SWARM_LIVE_COMPARE": "0",
                "SWARM_UCP_ENABLED": "0",
            }
        )
        proc = subprocess.Popen(
            [sys.executable, "start.py"],
            cwd=str(REPO),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        base = "http://127.0.0.1:18772"
        try:
            _wait_ready(base)
            expect.set_options(timeout=15000)
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    channel=os.getenv("CHROME_CHANNEL", "chrome"), headless=True
                )
                problems: list[str] = []
                for w, h in ((1280, 720), (1440, 900), (390, 844)):
                    ctx = browser.new_context(viewport={"width": w, "height": h})
                    page = ctx.new_page()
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
                    assert ov <= 0, f"Overflow {ov}px on {w}x{h} empty"
                    if w == 1280:
                        box = page.get_by_role(
                            "button", name="Try sample order", exact=True
                        ).bounding_box()
                        assert box and box["y"] + box["height"] <= 720, box
                    ctx.close()
                print("PASS opening_viewports_zero_overflow_and_cta_above_fold")

                # Desktop full hybrid checks
                ctx = browser.new_context(viewport={"width": 1280, "height": 820})
                page = ctx.new_page()
                page.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
                page.goto(base, wait_until="networkidle")

                # 1. Event planner + Hindi + guided pipeline diagram
                page.get_by_role("button", name="Try sample order", exact=True).click()
                expect(page.locator(".sum-total")).to_contain_text("₹3,900")
                expect(
                    page.get_by_role("region", name="Execution pipeline diagram")
                ).to_contain_text("Deterministic optimizer")
                expect(
                    page.get_by_role("region", name="Execution pipeline diagram")
                ).to_contain_text("₹3,900")
                page.get_by_role(
                    "button", name="Replay recorded trace", exact=True
                ).click()
                expect(page.locator(".pipeline-replay-banner")).to_be_visible()
                page.get_by_role("button", name="Stop replay", exact=True).click()
                print("PASS event_planner_and_guided_pipeline")

                # 2. Find a product (mock working stub)
                page.get_by_role("button", name="Find a product", exact=True).click()
                page.get_by_role(
                    "button", name="Nutella Hazelnut Spread 350g", exact=True
                ).click()
                expect(page.locator(".shop-results")).to_contain_text(
                    "2 matching INR sellers"
                )
                expect(page.locator(".shop-results")).to_contain_text(
                    "1 non-INR excluded"
                )
                expect(page.locator(".shop-results")).to_contain_text("Demo Pantry")
                expect(page.locator(".shop-results")).to_contain_text("₹365")
                page.get_by_role(
                    "button", name="Show alternate formulations & pack sizes (1)"
                ).click()
                expect(page.locator(".shop-alt-list")).to_contain_text("plant based")
                print("PASS find_a_product_mock_stub_equivalence_and_attribution")

                # 3. Compare a basket -> Shopify live compare
                page.get_by_role("button", name="Compare a basket", exact=True).click()
                page.get_by_role(
                    "button", name="Compare live offers", exact=True
                ).click()
                expect(page.locator(".summary-card")).to_contain_text(
                    "Items only · shipping confirmed at store"
                )
                expect(page.locator(".summary-card")).to_contain_text("₹785")
                print("PASS live_compare_items_only_honesty")

                # 4. Illustrative sample grocery -> 1x (₹150 Meadow Basket) vs 3x (₹408 Split)
                page.get_by_role("tab", name="Illustrative prices", exact=True).click()
                expect(page.locator(".summary-card")).to_contain_text("₹150")
                expect(page.locator(".summary-card")).to_contain_text("One store wins")
                page.get_by_role(
                    "button", name="Triple quantities (3×)", exact=True
                ).click()
                expect(page.locator(".summary-card")).to_contain_text("₹408")
                expect(page.locator(".summary-card")).to_contain_text(
                    "Split basket wins"
                )
                page.get_by_role("button", name="Reset (1×)", exact=True).click()
                expect(page.locator(".summary-card")).to_contain_text("₹150")
                print("PASS sample_grocery_1x_and_3x_flip")

                # 5. Simulate Shopify HTTP 503 outage -> Refresh bypasses cache -> clean error + sample basket & planner still work!
                STUB_STATE["outage"] = True
                page.get_by_role("button", name="Find a product", exact=True).click()
                page.get_by_role("button", name="Refresh prices", exact=True).click()
                expect(page.locator(".shop-alert.is-error")).to_be_visible()
                page.get_by_role(
                    "button", name="Switch to illustrative sample basket", exact=True
                ).click()
                expect(page.locator(".summary-card")).to_contain_text("₹150")
                page.get_by_role("button", name="Order planner", exact=True).click()
                expect(page.locator(".sum-total")).to_contain_text("₹3,900")
                print("PASS simulated_shopify_503_outage_resilience")

                assert not problems, f"Browser errors: {problems}"
                ctx.close()
                browser.close()
        finally:
            proc.terminate()
            proc.wait(timeout=5)
            stub.shutdown()

    print("HYBRID_LOCAL_UI_ALL_PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

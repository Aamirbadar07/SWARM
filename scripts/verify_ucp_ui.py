"""Browser E2E verification & screenshot capture for SWARM UCP 2026-08-25 Sandbox + Inspector.

Launches the 4-server UCP demo (Garden Kitchen, Citrus Market, Cocoa Corner, SWARM) on
isolated ports, drives the full 50-guest brief -> Discover -> Prepare (₹3,900) ->
Before 3 PM replan -> Update/Cancel (₹4,050) -> Approve -> Complete -> Inspect UCP
(all 6 tabs + keyboard Escape + mobile 390x844), and saves clean screenshots to
docs/screenshots/ucp-*.png.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright

REPO = Path(__file__).resolve().parents[1]
SHOTS = REPO / "docs" / "screenshots"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_ok(url: str, timeout_s: float = 20.0) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            if httpx.get(url, timeout=1.5).status_code == 200:
                return
        except httpx.HTTPError:
            time.sleep(0.15)
    raise RuntimeError(f"Timeout waiting for {url}")


def main() -> int:
    py = sys.executable
    p_a, p_b, p_c, p_swarm = _free_port(), _free_port(), _free_port(), _free_port()
    merchants = {
        "A": f"http://127.0.0.1:{p_a}",
        "B": f"http://127.0.0.1:{p_b}",
        "C": f"http://127.0.0.1:{p_c}",
    }
    base = f"http://127.0.0.1:{p_swarm}"
    procs: list[subprocess.Popen] = []

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        try:
            for k, port in (("A", p_a), ("B", p_b), ("C", p_c)):
                procs.append(
                    subprocess.Popen(
                        [
                            py,
                            "-m",
                            "merchants.ucp_server",
                            "--merchant",
                            k,
                            "--port",
                            str(port),
                            "--db",
                            str(Path(td) / f"m_{k}.db"),
                        ],
                        cwd=str(REPO),
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                )
            for url in merchants.values():
                _wait_ok(f"{url}/health")

            env = os.environ.copy()
            env.update(
                {
                    "SWARM_MODE": "local",
                    "SWARM_DEPLOYED": "0",
                    "PORT": str(p_swarm),
                    "SWARM_DB": str(Path(td) / "swarm.db"),
                    "SWARM_UCP_ENABLED": "1",
                    "SWARM_UCP_INSPECTOR": "1",
                    "SWARM_LIVE_COMPARE": "1",
                    "SWARM_INSTAMART_ENABLED": "0",
                    "SWARM_ZEPTO_ENABLED": "0",
                    "SWARM_RAZORPAY_TEST_ENABLED": "0",
                    "SWARM_RAZORPAY_LIVE_ENABLED": "0",
                    "SWARM_ALLOW_MODEL": "no",
                    "SWARM_ALLOW_OPENROUTER": "no",
                    "SWARM_ALLOW_NVIDIA": "no",
                    "SWARM_UCP_MERCHANTS": json.dumps(merchants),
                    "SWARM_UCP_PLATFORM_ORIGIN": base,
                }
            )
            procs.append(
                subprocess.Popen(
                    [py, "start.py"],
                    cwd=str(REPO),
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            )
            _wait_ok(f"{base}/api/health")

            problems: list[str] = []
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    channel=os.getenv("CHROME_CHANNEL", "chrome"), headless=True
                )
                ctx = browser.new_context(viewport={"width": 1280, "height": 900})
                page = ctx.new_page()
                page.set_default_timeout(20000)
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
                        problems.append(f"HTTP {r.status} {r.url}")
                        if r.status >= 400
                        else None
                    ),
                )

                page.goto(base, wait_until="networkidle")
                # Verify both Compare live prices tab AND UCP sandbox panel coexist cleanly!
                expect(
                    page.get_by_role("button", name="Compare live prices", exact=True)
                ).to_be_visible()
                expect(
                    page.get_by_role("heading", name="UCP multi-merchant checkout")
                ).to_be_visible()
                expect(page.locator(".ucp-sandbox-panel")).to_contain_text(
                    "UCP sandbox · Simulated merchants and payments · No real purchases"
                )

                # 1. Sample 50-guest brief -> ₹3,900
                page.get_by_role("button", name="Try sample order", exact=True).click()
                expect(page.locator(".sum-total")).to_contain_text("₹3,900")

                # 2. Discover & negotiate UCP -> Prepare 3 checkouts
                page.get_by_role(
                    "button", name="Discover & negotiate UCP", exact=True
                ).click()
                expect(page.locator(".ucp-merchants-strip")).to_contain_text(
                    "Garden Kitchen"
                )
                expect(page.locator(".ucp-merchants-strip")).to_contain_text(
                    "UCP 2026-08-25"
                )

                page.get_by_role(
                    "button", name="Prepare UCP checkouts", exact=True
                ).click()
                expect(page.locator(".ucp-checkouts-list")).to_contain_text(
                    "Cocoa Corner"
                )
                expect(
                    page.get_by_role("button", name="Approve UCP checkouts (₹3,900)")
                ).to_be_visible()

                # Screenshot 1: Discovery + 3-merchant prepared UCP checkout
                page.locator(".ucp-sandbox-panel").evaluate(
                    "el => el.scrollIntoView({block: 'start', behavior: 'instant'})"
                )
                page.wait_for_timeout(200)
                page.screenshot(
                    path=str(SHOTS / "ucp-discovery-1280.png"), full_page=False
                )

                # 3. Change deadline to Before 3 PM -> Update UCP checkouts (cancel C, update A+B -> ₹4,050)
                page.evaluate("window.scrollTo(0, 0)")
                page.get_by_role("button", name="Before 3 PM", exact=True).click()
                expect(page.locator(".sum-total")).to_contain_text("₹4,050")
                expect(page.get_by_text("What changed?")).to_be_visible()

                page.get_by_role(
                    "button", name="Update UCP checkouts (Rev 3)", exact=True
                ).click()
                expect(page.locator(".ucp-checkouts-list")).to_contain_text(
                    "superseded (canceled)"
                )
                expect(
                    page.get_by_role("button", name="Approve UCP checkouts (₹4,050)")
                ).to_be_visible()

                # Approve and Complete UCP checkouts!
                page.get_by_role(
                    "button", name="Approve UCP checkouts (₹4,050)", exact=True
                ).click()
                page.get_by_role(
                    "button", name="Complete UCP checkouts", exact=True
                ).click()
                expect(page.locator(".ucp-checkouts-list")).to_contain_text("ORD-A-")
                expect(page.locator(".ucp-checkouts-list")).to_contain_text("ORD-B-")

                # Screenshot 2: Replanned Before 3 PM completed UCP checkout + canceled C + receipts
                page.locator(".ucp-sandbox-panel").evaluate(
                    "el => el.scrollIntoView({block: 'start', behavior: 'instant'})"
                )
                page.wait_for_timeout(200)
                page.screenshot(
                    path=str(SHOTS / "ucp-replan-before3pm-1280.png"), full_page=False
                )

                # 4. Open "Inspect UCP" drawer -> verify all 6 tabs + Escape dismissal
                page.get_by_role("button", name="Inspect UCP", exact=True).click()
                drawer = page.get_by_role("dialog", name="Inspect UCP protocol traffic")
                expect(drawer).to_be_visible()

                for tab_name, expected_txt in (
                    ("Discovery", "Passed pinned 2026-08-25 schema"),
                    ("Negotiation", "dev.ucp.shopping.checkout"),
                    ("Checkout", "Authoritative multi-merchant summary"),
                    ("Payments", "Razorpay Test Mode status"),
                    ("Verification", "Target Release: UCP 2026-08-25"),
                    ("Messages", "POST /ucp/v1/checkout-sessions"),
                ):
                    drawer.get_by_role("tab", name=tab_name, exact=True).click()
                    expect(drawer).to_contain_text(expected_txt)

                # Screenshot 3: Inspector Messages view with Rev comparison & sanitized traces
                page.wait_for_timeout(200)
                page.screenshot(
                    path=str(SHOTS / "ucp-inspector-messages-1280.png"), full_page=False
                )

                # Verify Negotiate tab screenshot too
                drawer.get_by_role("tab", name="Negotiation", exact=True).click()
                page.wait_for_timeout(150)
                page.screenshot(
                    path=str(SHOTS / "ucp-negotiation-1280.png"), full_page=False
                )

                # Desktop overflow check
                desk_ov = page.evaluate(
                    "document.documentElement.scrollWidth - window.innerWidth"
                )
                assert desk_ov <= 0, f"Desktop overflow {desk_ov}px"

                # Mobile 390x844 check with Inspector open + Escape close
                page.set_viewport_size({"width": 390, "height": 844})
                page.wait_for_timeout(250)
                mob_ov = page.evaluate(
                    "document.documentElement.scrollWidth - window.innerWidth"
                )
                assert mob_ov <= 0, f"Mobile overflow {mob_ov}px"
                page.keyboard.press("Escape")
                expect(drawer).to_have_count(0)

                assert not problems, f"Browser/HTTP errors: {problems}"
                ctx.close()
                browser.close()
            print("UCP_UI_E2E_PASS")
            return 0
        finally:
            for proc in procs:
                if proc.poll() is None:
                    proc.terminate()
            for proc in procs:
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
            time.sleep(0.2)


if __name__ == "__main__":
    raise SystemExit(main())

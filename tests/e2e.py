"""Browser end-to-end checks against a running local SWARM server.

Start SWARM in local mode first (START-SWARM.cmd or `python start.py` with
SWARM_MODE=local), then run:  .runtime\\Scripts\\python.exe tests\\e2e.py
Needs requirements-dev.txt and an installed Chrome (or set CHROME_CHANNEL=chromium
after `playwright install chromium`). Refreshes docs/screenshots/*.png.
"""

import os
import re
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

BASE = os.getenv("SWARM_URL", "http://127.0.0.1:8765")
SHOTS = Path(__file__).resolve().parents[1] / "docs" / "screenshots"
VIEWPORTS = [
    (360, 740),
    (390, 844),
    (768, 1024),
    (1024, 768),
    (1280, 720),
    (1366, 768),
    (1440, 900),
    (1920, 1080),
]
results = []


def record(name, ok, detail=""):
    results.append((name, ok, detail))
    print(
        ("PASS " if ok else "FAIL ") + name + (f" - {detail}" if detail else ""),
        flush=True,
    )


def page_for(browser, w, h, *, allow_http_error=False):
    ctx = browser.new_context(
        viewport={"width": w, "height": h}
    )  # fresh cookies + storage
    page = ctx.new_page()
    page.set_default_timeout(10000)
    problems = []
    page.on("pageerror", lambda e: problems.append("pageerror: " + str(e)))
    page.on(
        "console", lambda m: m.type == "error" and problems.append("console: " + m.text)
    )
    if not allow_http_error:
        page.on(
            "response",
            lambda r: r.status >= 400 and problems.append(f"HTTP {r.status} {r.url}"),
        )
    page.goto(BASE)
    return ctx, page, problems


def button(page, name):
    return page.get_by_role("button", name=name, exact=True)


def check(name, fn):
    try:
        fn()
        record(name, True)
    except Exception as e:  # noqa: BLE001 - report every failure, keep going
        record(name, False, str(e).splitlines()[0][:240])


def assert_layout_clean(page, label=""):
    overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert overflow <= 0, f"{label}: horizontal overflow of {overflow}px"
    unnamed = page.evaluate(
        "[...document.querySelectorAll('button')].filter(b => b.offsetParent &&"
        " !(b.innerText.trim() || b.getAttribute('aria-label'))).length"
    )
    assert unnamed == 0, f"{label}: {unnamed} visible buttons without accessible names"


def layout(browser, w, h):
    ctx, page, problems = page_for(browser, w, h)
    body = page.locator("body")
    # Opening empty state: exact headline, disclosure, Sample brief preview, no pre-priced total.
    expect(body).to_contain_text("One order. The best mix of stores.")
    expect(body).to_contain_text(
        "Sandbox · Simulated prices and checkout. No real purchases."
    )
    expect(body).to_contain_text("Sample brief")
    expect(body).not_to_contain_text("₹3,900")
    assert_layout_clean(page, f"empty {w}x{h}")

    if w == 1280 and h == 720:
        # Primary action must be visible above the fold without scrolling on 1280x720.
        box = button(page, "Try sample order").bounding_box()
        assert box and box["y"] + box["height"] <= 720, (
            f"Primary CTA below fold at 1280x720: {box}"
        )
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / "opening-1280.png"), full_page=False)
    if w == 1440:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / "opening-1440.png"), full_page=False)
    if w == 390:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / "opening-390.png"), full_page=True)

    # Contextual hierarchy: typing shifts primary lime emphasis to "Plan my order".
    inp = page.get_by_label("Procurement request")
    expect(button(page, "Try sample order")).to_have_class(re.compile(r"\bbtn-lime\b"))
    expect(button(page, "Plan my order")).to_be_disabled()
    inp.fill("40 people under ₹4,000 before 4 PM")
    expect(button(page, "Plan my order")).to_be_enabled()
    expect(button(page, "Plan my order")).to_have_class(re.compile(r"\bbtn-lime\b"))
    inp.fill("")

    # Price the sample order in one click.
    button(page, "Try sample order").click()
    expect(body).to_contain_text("₹3,900")
    expect(body).to_contain_text("₹800")
    expect(body).to_contain_text("₹1,100")
    assert_layout_clean(page, f"priced {w}x{h}")

    if w in (390, 768, 1280, 1440):
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"plan-{w}.png"), full_page=True)
    assert not problems, problems
    ctx.close()


def signature_before_3pm(browser, w, h):
    ctx, page, problems = page_for(browser, w, h)
    body = page.locator("body")
    button(page, "Try sample order").click()
    expect(body).to_contain_text("₹3,900")
    expect(body).to_contain_text("3:15 PM IST")
    expect(body).to_contain_text("₹1,100")

    # Approve first to verify replanning clears approval and requires fresh approval.
    button(page, "Approve plan").click()
    expect(button(page, "Confirm sandbox checkout")).to_be_visible()

    # Click Before 3 PM -> inspect exact runtime diff, ineligible store reason & grounded explanation.
    before_3pm = button(page, "Before 3 PM")
    before_3pm.scroll_into_view_if_needed()
    scroll_before = page.evaluate("window.scrollY")
    before_3pm.click()
    expect(body).to_contain_text("₹4,050")
    expect(body).to_contain_text("2:45 PM IST")
    expect(body).to_contain_text("₹650")
    expect(body).to_contain_text("₹950")
    expect(body).to_contain_text("What changed?")
    expect(body).to_contain_text(
        "Your order arrives 30 minutes earlier for ₹150 more. "
        "Cocoa Corner misses the new deadline, so Citrus Market supplies the brownies."
    )
    expect(body).to_contain_text("Brownies +₹250 · Delivery −₹100 · Total +₹150")
    expect(body).to_contain_text("Previous approval cleared")
    expect(body).to_contain_text("Misses 3:00 PM IST deadline")
    expect(body).not_to_contain_text("NaN")
    expect(button(page, "Approve plan")).to_be_visible()
    assert abs(page.evaluate("window.scrollY") - scroll_before) < 20, (
        "scroll position jumped after replan"
    )

    # Filter cart by clicking Citrus Market (total must NOT change) and restore.
    page.locator(".merchant-chip", has_text="Citrus Market").first.click()
    expect(body).to_contain_text("Highlighting Citrus Market")
    expect(page.locator(".sum-total")).to_contain_text("₹4,050")
    button(page, "Show all stores").click()
    expect(body).not_to_contain_text("Highlighting Citrus Market")

    # Expand Citrus Market in comparison chart to reveal offer details.
    page.locator(".bar-btn", has_text="Citrus Market").click()
    expect(body).to_contain_text("Flat delivery fee:")

    assert_layout_clean(page, f"revised {w}x{h}")
    if w in (390, 1280, 1440):
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.evaluate("window.scrollTo(0, 0)")
        page.wait_for_timeout(120)
        page.screenshot(path=str(SHOTS / f"revised-{w}.png"), full_page=True)

    # Fresh approval after replanning.
    button(page, "Approve plan").click()
    expect(button(page, "Confirm sandbox checkout")).to_be_visible()
    assert not problems, problems
    ctx.close()


def journey(browser, w, h):
    ctx, page, problems = page_for(browser, w, h)
    body = page.locator("body")
    button(page, "Try sample order").click()
    expect(body).to_contain_text("₹3,900")
    page.get_by_text("Store totals & checkout data").click()
    link = page.get_by_text("UCP snapshot").first.get_attribute("href")
    assert page.request.get(BASE + link).json()["currency"] == "INR"

    button(page, "Budget ₹4,000").click()
    expect(body).to_contain_text("₹100 remaining")

    button(page, "Demo controls").click()
    button(page, "Sell out Garden Kitchen snacks").click()
    expect(body).to_contain_text("₹550 over budget")
    expect(button(page, "Budget exceeded")).to_be_disabled()

    button(page, "Demo controls").click()
    button(page, "Reset fixture inventory & clock").click()
    expect(body).to_contain_text("₹100 remaining")

    # Regression: "minutes" used to trip the unsupported-diet filter ("nuts").
    page.get_by_label("Procurement request").fill(
        "40 people, deliver within 30 minutes"
    )
    button(page, "Plan my order").click()
    expect(body).to_contain_text("₹3,180")

    button(page, "Approve plan").click()
    confirm = button(page, "Confirm sandbox checkout")
    confirm.dblclick()  # duplicate submission must still yield one order
    expect(body).to_contain_text("Sandbox order confirmed")
    receipts = page.locator(".receipt-row code").filter(
        has_text=re.compile(r"^[ABC]-[0-9A-F]{10}$")
    )
    expect(receipts).to_have_count(3)

    page.reload()
    expect(body).to_contain_text("Sandbox order confirmed")
    stock = page.request.get(
        BASE + "/api/sessions/" + page.evaluate("localStorage.session")
    ).json()
    assert stock["books"]["A"]["items"]["snack"]["stock"] == 40, (
        "stock decremented exactly once"
    )
    assert not problems, problems
    ctx.close()


def edit_nav_photo_and_hindi(browser):
    ctx, page, problems = page_for(browser, 1440, 900, allow_http_error=True)
    body = page.locator("body")
    button(page, "Try sample order").click()
    expect(body).to_contain_text("₹3,900")

    # Check History, Merchants, Settings sheets & Escape dismissal.
    for tab_name, expected in [
        ("History", "50 guests"),
        ("Merchants", "Garden Kitchen"),
        ("Settings", "Sandbox scenario controls"),
    ]:
        button(page, tab_name).click()
        expect(page.locator("dialog[open]")).to_contain_text(expected)
        page.keyboard.press("Escape")
        expect(page.locator("dialog[open]")).to_have_count(0)

    # Structured Edit dialog persists after reload.
    page.get_by_label("Procurement request").fill("change budget")
    button(page, "Plan my order").click()
    field = page.get_by_label("Budget in rupees")
    expect(field).to_have_value("5000")
    field.fill("3000")
    button(page, "Recalculate plan").click()
    expect(button(page, "Budget exceeded")).to_be_disabled()
    page.reload()
    expect(body).to_contain_text("₹3,000")

    # Invalid upload shows clear recovery message while retaining the brief.
    page.locator('input[type="file"]').set_input_files(
        {"name": "bad.gif", "mimeType": "image/gif", "buffer": b"GIF89a"}
    )
    expect(page.get_by_role("alert").first).to_contain_text(
        "Only JPEG, PNG, and WebP images are supported."
    )
    expect(body).to_contain_text("50 guests")

    # Hindi Devanagari input with rupee budget parses cleanly & preserves Devanagari rendering.
    page.get_by_label("Procurement request").fill("50 लोगों के लिए ₹5,000 में नाश्ता चाहिए")
    button(page, "Plan my order").click()
    expect(body).to_contain_text("₹5,000 budget")
    expect(body).to_contain_text("₹1,100 remaining")

    # Unparsed pure-Devanagari phrase in local mode shows honest clarification + retains brief.
    page.get_by_label("Procurement request").fill("पचास लोगों के लिए केवल मिठाई चाहिए")
    button(page, "Plan my order").click()
    expect(page.get_by_role("alert").first).to_be_visible()
    expect(body).to_contain_text("Edit constraints")
    expect(body).to_contain_text("50 guests")

    assert not [p for p in problems if p.startswith(("pageerror", "console"))], problems
    ctx.close()


def keyboard_and_mobile_dock(browser):
    ctx, page, problems = page_for(browser, 390, 844)
    button(page, "Try sample order").click()
    expect(page.locator(".sum-total")).to_contain_text("₹3,900")

    # Mobile glass bottom dock opens Merchants sheet and Escape closes it.
    page.locator(".mobile-dock").get_by_role("button", name="Merchants").click()
    expect(page.locator("dialog[open]")).to_contain_text("Cocoa Corner")
    page.keyboard.press("Escape")
    expect(page.locator("dialog[open]")).to_have_count(0)

    # Touch target check (>= 44px height) on primary dock & actions.
    dock_h = page.locator(".mobile-dock .dock-item").first.bounding_box()["height"]
    assert dock_h >= 44, f"mobile dock button height {dock_h} < 44px"

    # Keyboard focus ring check via Tab.
    page.get_by_label("Procurement request").focus()
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.tagName") == "BUTTON"
    ring = page.evaluate("getComputedStyle(document.activeElement).outlineStyle")
    assert ring == "solid", f"keyboard focus ring missing ({ring})"
    assert not problems, problems
    ctx.close()


def offline_and_loading_states(browser):
    ctx, page, _ = page_for(browser, 1440, 900)
    button(page, "Try sample order").click()
    expect(page.locator(".sum-total")).to_contain_text("₹3,900")

    # Slow response keeps previous plan readable, marks Updating..., disables Approve plan.
    def slow_route(route):
        page.wait_for_timeout(450)
        route.continue_()

    page.route("**/api/sessions/*/messages", slow_route)
    button(page, "40 people").click()
    expect(page.locator(".summary-card")).to_contain_text("Updating…")
    expect(page.locator(".sum-total")).to_contain_text("₹3,900")
    expect(page.locator(".summary-card button")).to_be_disabled()
    expect(page.locator(".sum-total")).to_contain_text("₹3,180")
    page.unroute("**/api/sessions/*/messages", slow_route)

    # Network outage shows readable alert + Retry button while retaining brief.
    page.route("**/api/**", lambda route: route.abort())
    button(page, "Before 3 PM").click()
    expect(page.get_by_role("alert").first).to_contain_text(
        "Cannot reach the SWARM server"
    )
    expect(button(page, 'Retry "Before 3 PM"')).to_be_visible()
    ctx.close()


with sync_playwright() as pw:
    browser = pw.chromium.launch(
        channel=os.getenv("CHROME_CHANNEL", "chrome"), headless=True
    )
    for w, h in VIEWPORTS:
        check(
            f"layout {w}x{h}: opening state, contextual CTA, priced plan, zero overflow",
            lambda w=w, h=h: layout(browser, w, h),
        )
    for w, h in [(1440, 900), (1280, 720), (390, 844)]:
        check(
            f"signature Before 3 PM {w}x{h}: diff, breakdown, merchant filter, comparison drawer, re-approve",
            lambda w=w, h=h: signature_before_3pm(browser, w, h),
        )
    for w, h in [(1440, 900), (390, 844)]:
        check(
            f"journey {w}px: UCP, budget, sellout, reset, typed edit, approve, double-click checkout, reload",
            lambda w=w, h=h: journey(browser, w, h),
        )
    check(
        "sheets, edit persistence, invalid upload, and Hindi handling",
        lambda: edit_nav_photo_and_hindi(browser),
    )
    check(
        "mobile glass dock, touch targets >=44px, Escape, and keyboard focus ring",
        lambda: keyboard_and_mobile_dock(browser),
    )
    check(
        "loading state keeps previous plan readable & network failure offers Retry",
        lambda: offline_and_loading_states(browser),
    )
    browser.close()

failed = [r for r in results if not r[1]]
print(f"\n{len(results) - len(failed)}/{len(results)} browser checks passed")
raise SystemExit(1 if failed else 0)

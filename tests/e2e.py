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


def page_for(browser, w, h):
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
        record(name, False, str(e).splitlines()[0][:200])


def layout(browser, w, h):
    ctx, page, problems = page_for(browser, w, h)
    expect(page.locator("body")).to_contain_text("₹3,900")
    expect(page.locator("body")).to_contain_text("Save ₹800")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (
        "horizontal overflow"
    )
    unnamed = page.evaluate(
        "[...document.querySelectorAll('button')].filter(b => b.offsetParent &&"
        " !(b.innerText.trim() || b.getAttribute('aria-label'))).length"
    )
    assert unnamed == 0, f"{unnamed} visible buttons without accessible names"
    if w in (390, 1440):
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"plan-{w}.png"), full_page=True)
    assert not problems, problems
    ctx.close()


def journey(browser, w, h):
    ctx, page, problems = page_for(browser, w, h)
    body = page.locator("body")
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
    button(page, "Plan request").click()
    expect(body).to_contain_text("3,180")
    button(page, "Approve plan").click()
    confirm = button(page, "Confirm sandbox checkout")
    confirm.dblclick()  # duplicate submission must still yield one order
    expect(body).to_contain_text("Sandbox order confirmed")
    receipts = page.locator(".summary p").filter(
        has_text=re.compile(r"· [ABC]-[0-9A-F]{10}")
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


def edit_form(browser):
    ctx, page, problems = page_for(browser, 1440, 900)
    expect(page.locator(".sum")).to_contain_text("3,900")
    page.get_by_label("Procurement request").fill("change budget")
    button(page, "Plan request").click()
    field = page.get_by_label("Budget in rupees")
    expect(field).to_have_value("5000")
    field.fill("3000")
    button(page, "Recalculate plan").click()
    expect(page.get_by_text("Budget exceeded", exact=True).first).to_be_visible()
    page.reload()
    expect(page.locator(".sum")).to_contain_text("3,000")
    assert not problems, problems
    ctx.close()


def keyboard_and_drawer(browser):
    ctx, page, _ = page_for(browser, 390, 844)
    expect(page.locator(".sum")).to_contain_text("3,900")
    button(page, "Open menu").click()
    expect(button(page, "Close menu")).to_be_visible()
    page.keyboard.press("Escape")
    expect(button(page, "Close menu")).to_be_hidden()
    page.get_by_label("Procurement request").focus()
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.tagName") == "BUTTON"
    ring = page.evaluate("getComputedStyle(document.activeElement).outlineStyle")
    assert ring == "solid", f"keyboard focus ring missing ({ring})"
    ctx.close()


def offline_message(browser):
    ctx, page, _ = page_for(browser, 1440, 900)
    expect(page.locator(".sum")).to_contain_text("3,900")
    page.route("**/api/**", lambda route: route.abort())
    button(page, "40 people").click()
    expect(page.get_by_role("alert").first).to_contain_text(
        "Cannot reach the SWARM server"
    )
    ctx.close()


with sync_playwright() as pw:
    browser = pw.chromium.launch(
        channel=os.getenv("CHROME_CHANNEL", "chrome"), headless=True
    )
    for w, h in VIEWPORTS:
        check(
            f"layout {w}x{h}: plan, no overflow, labelled buttons, no errors",
            lambda w=w, h=h: layout(browser, w, h),
        )
    for w, h in [(1440, 900), (390, 844)]:
        check(
            f"journey {w}px: replan, outage, reset, typed edit, approve, double-click checkout, reload",
            lambda w=w, h=h: journey(browser, w, h),
        )
    check(
        "edit dialog: structured budget change persists after reload",
        lambda: edit_form(browser),
    )
    check(
        "mobile drawer: Escape closes, Tab reaches buttons",
        lambda: keyboard_and_drawer(browser),
    )
    check(
        "network failure: readable message instead of TypeError",
        lambda: offline_message(browser),
    )
    browser.close()

failed = [r for r in results if not r[1]]
print(f"\n{len(results) - len(failed)}/{len(results)} browser checks passed")
raise SystemExit(1 if failed else 0)

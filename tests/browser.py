import os

from playwright.sync_api import expect, sync_playwright

with sync_playwright() as pw:
    browser = pw.chromium.launch(
        channel=os.getenv("CHROME_CHANNEL", "chrome"), headless=True
    )
    for w, h in [(1440, 950), (390, 844)]:
        p = browser.new_page(viewport={"width": w, "height": h})
        p.set_default_timeout(10000)
        p.on("pageerror", lambda e: print(str(e)))
        p.goto("http://127.0.0.1:8765")

        def button(name, p=p):
            return p.get_by_role("button", name=name, exact=True)

        def check(t, p=p):
            expect(p.locator("body")).to_contain_text(t)

        check("₹3,900")
        check("Save ₹800")
        assert (
            p.locator("input").first.evaluate(
                "el=>getComputedStyle(el).backgroundColor"
            )
            == "rgb(255, 255, 255)"
        )
        p.get_by_text("Store totals & checkout data").click()
        link = p.get_by_text("UCP snapshot").first.get_attribute("href")
        assert p.request.get("http://127.0.0.1:8765" + link).json()["currency"] == "INR"
        p.get_by_text("Store totals & checkout data").click()
        p.screenshot(path=f"docs/plan-{w}.png", full_page=True)
        assert p.evaluate("document.documentElement.scrollWidth<=innerWidth")
        button("Budget ₹4,000").click()
        check("₹100 remaining")
        button("Demo controls").click()
        button("Sell out Garden Kitchen snacks").click()
        check("₹550 over budget")
        button("Demo controls").click()
        button("Reset fixture inventory & clock").click()
        check("₹100 remaining")
        p.get_by_label("Procurement request").fill("40 people")
        button("Plan request").click()
        check("3,180")
        button("Approve plan").click()
        button("Confirm sandbox checkout").click()
        check("Sandbox order confirmed")
        p.reload()
        check("Sandbox order confirmed")
        print(w, "passed")
        p.close()
    browser.close()

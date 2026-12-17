from playwright.sync_api import expect, sync_playwright

with sync_playwright() as pw:
    browser = pw.chromium.launch(channel="chrome")
    for width in [1440, 390]:
        page = browser.new_page(viewport={"width": width, "height": 850})
        page.goto("http://127.0.0.1:8765")

        def click(label, p=page):
            p.get_by_role("button", name=label, exact=True).click(timeout=5000)

        click("40 people")
        expect(page.locator(".sum")).to_contain_text("3,180")
        click("Budget ₹4,000")
        expect(page.locator(".sum")).to_contain_text("4,000")
        click("Before 3 PM")
        expect(page.locator(".sum")).to_contain_text("3,280")
        page.get_by_label("Procurement request").fill("change budget")
        click("Plan request")
        field = page.get_by_label("Budget in rupees")
        expect(field).to_have_value("4000")
        field.fill("3000")
        click("Recalculate plan")
        expect(page.get_by_text("Budget exceeded", exact=True).first).to_be_visible()
        page.reload()
        expect(page.locator(".sum")).to_contain_text("3,000")
        print(width, "passed")
    browser.close()

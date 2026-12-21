"""Optional browser test. Start the local server first."""
import sys
from playwright.sync_api import sync_playwright

url = sys.argv[1] if len(sys.argv)>1 else "http://127.0.0.1:8787"
with sync_playwright() as playwright:
    browser = playwright.chromium.launch()
    page = browser.new_page(viewport={"width":1360,"height":960})
    errors = []
    page.on("pageerror",lambda e:errors.append(str(e)))
    page.goto(url)
    page.wait_for_selector(".finding")

    def click(selector):
        page.locator(selector).first.click()

    click('.finding button[data-act^="source:"]')
    assert "Status.Failed" in page.locator("mark").inner_text()
    click(".close")
    click('[data-act="suggest:2"]')
    click('dialog [data-act="switch"]')
    page.get_by_text("All requirements matched").wait_for()
    click('[data-act="switch"]')
    page.wait_for_selector(".finding")
    click('[data-act="toggle"]')
    page.get_by_text("Manual review needed").wait_for()
    click('[data-act="toggle"]')
    page.wait_for_selector(".finding")
    click('[data-act="history"]')
    click(".record")
    page.wait_for_selector(".finding")
    click('[data-act="new"]')
    if not url.startswith("file:"):
        page.select_option("#mode","manual")
        click("#start")
        page.get_by_text("Manual review needed").wait_for()
        click('[data-act="new"]')
    click("#start")
    page.wait_for_selector(".finding")
    click('[data-act="check:2"]')
    click('[data-act="line:2"]')
    page.set_viewport_size({"width":390,"height":860})
    assert page.evaluate("document.body.scrollWidth") <= 390
    assert not errors, errors
    browser.close()
    print("Browser checks passed.")

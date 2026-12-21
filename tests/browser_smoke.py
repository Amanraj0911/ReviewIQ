"""Optional browser test. Start the local server first."""
import os
import sys
from playwright.sync_api import sync_playwright

url = sys.argv[1] if len(sys.argv)>1 else "http://127.0.0.1:8787"
with sync_playwright() as playwright:
    browser = playwright.chromium.launch(channel=os.getenv("REVIEWIQ_BROWSER_CHANNEL"))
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
    page.get_by_text("No gap identified in supplied checks").wait_for()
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
    if not url.startswith("file:"):
        # Exercise the live history UI with synthetic saved GitHub reports.
        report = page.request.get(url+"/api/demo").json()
        report.update(id="saved", source="github", repository_id=17, head="old")
        page.route("**/api/reviews", lambda route: route.fulfill(json=[dict(report, issues=1)]))
        page.route("**/api/reviews/saved", lambda route: route.fulfill(json=report))
        click('[data-act="history"]')
        click(".record")
        page.get_by_text("Head old", exact=False).wait_for()
        def latest(route):
            assert route.request.method == "POST"
            assert route.request.post_data_json == {}
            route.fulfill(json=dict(report, id="fresh", head="later"))
        page.route("**/api/reviews/saved/latest", latest)
        page.get_by_role("button", name="Review latest revision").click()
        page.get_by_text("Head later", exact=False).wait_for()
    assert not errors, errors
    browser.close()
    print("Browser checks passed.")

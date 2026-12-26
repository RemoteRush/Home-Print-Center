"""Optional isolated visual check. All network requests are intercepted."""
from pathlib import Path
import os
import time
from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parents[1]
base = "http://print.invalid:8784/"
static = root / "app/static"


def smoke(browser, mobile):
    posts = []
    checks = []
    errors = []
    page = browser.new_page(viewport={"width": 390 if mobile else 1120, "height": 844},
                            is_mobile=mobile, has_touch=mobile, service_workers="block",
                            color_scheme="light")
    page.set_default_timeout(5000)
    page.on("pageerror", lambda exc: errors.append(str(exc)))

    def route(r):
        if not r.request.url.startswith(base):
            return r.abort()
        path = r.request.url[len(base):]
        if path in ("", "style.css", "app.js"):
            return r.fulfill(path=str(static / (path or "index.html")))
        queue = r.request.headers.get("x-hpc-queue")
        if path == "api/updates/check":
            assert r.request.method == "POST"
            checks.append(path)
            return r.fulfill(json={"installed": "a"*40, "latest": ["b"*40, "a"*40, None][len(checks)-1],
                                   "production": True})
        if r.request.method == "POST":
            posts.append((path, queue))
        mock = {
            "api/devices": {"queues": ["Office", "Studio"], "scanner": not mobile, "retention": 1},
            "api/status": {"state": 3, "state_text": "Idle", "accepting_jobs": True,
                           "checked_at": "10:45", "make_and_model": "Office printer",
                           "ink": [{"name":"Black", "level":76},{"name":"Color", "level":54}]},
            "api/queue": {"queue": queue, "jobs": []},
            "api/iphone/discard": {"status":"discarded"},
            "api/iphone/confirm": {"status":"submitted","cups_job":"Studio-12"},
        }
        for digit in "12":
            mock["api/iphone/" + digit*32] = {"status":"ready", "bytes":123456,
                                              "expires":time.time()+900, "queue":queue}
        r.fulfill(json=mock.get(path, {}))

    page.route("**/*", route)
    page.goto(base)
    page.get_by_text("queue empty").wait_for()
    assert page.locator("#scan-card").is_visible() != mobile
    assert page.locator("#copy-card").is_visible() != mobile
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if not mobile and os.getenv("HPC_SCREENSHOT"):
        page.screenshot(path=str(root / "docs/dashboard.png"), full_page=True)
    assert not checks
    for i, text in enumerate(["different version", "up to date", "Try again"]):
        page.get_by_role("button", name="Check for updates").click()
        page.locator("#updates").get_by_text(text, exact=False).wait_for()
        assert page.locator("#update-help").is_visible() == (i == 0)
        assert page.locator("#updates").evaluate("el => el.scrollWidth <= el.clientWidth")
        if i == 0:
            assert "--production" in page.locator("#update-command").inner_text()
            assert page.locator("#update-notes").get_attribute("href").endswith("/CHANGELOG.md")
        page.locator("#update-close").click()
    page.select_option("#printer","Studio")
    page.get_by_text("(Studio)",exact=True).wait_for()
    page.goto(base + "#iphone")
    page.locator("#phone-url").wait_for()
    assert page.locator("#phone-guide ol li").count() == 4
    page.goto(base + "#review=" + "1"*32)
    page.locator("#phone-discard").click()
    page.get_by_text("PDF discarded.", exact=False).wait_for()
    page.locator("#phone-close").click()
    page.wait_for_function("location.hash === ''")
    page.select_option("#printer", "Office")
    page.goto(base + "#review=" + "2"*32)
    page.select_option("#phone-printer","Studio")
    page.locator("#phone-copies").fill("2")
    page.locator("#phone-copies").press("Enter")
    assert posts == [("api/iphone/discard", "Studio")]
    page.locator("#phone-print").click()
    page.get_by_text("Sent to the queue as Studio-12.", exact=False).wait_for()
    assert posts == [("api/iphone/discard", "Studio"), ("api/iphone/confirm", "Studio")]
    assert not errors, errors
    print(page.viewport_size, "passed")
    page.close()


if __name__ == "__main__":
    with sync_playwright() as runner:
        browser = runner.chromium.launch(channel=os.getenv("HPC_BROWSER"), headless=True)
        for mobile in (False, True):
            smoke(browser, mobile)
        browser.close()

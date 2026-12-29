"""The page's Content-Security-Policy stops injected code and leaves the API page alone."""

from playwright.sync_api import expect


def test_injected_markup_cannot_run_code(page, blocked):
    page.goto("/")
    expect(page.locator("#rows .row").first).to_be_visible()
    # What a value inserted without esc() could contain.
    page.evaluate(
        """document.querySelector('#rows').innerHTML =
             '<img src="/missing.png" onerror="window.injected = 1"><a href="javascript:window.injected = 2">x</a>'"""
    )
    page.locator("#rows a").click()
    page.evaluate(
        """const script = document.createElement('script');
           script.textContent = 'window.injected = 3'; document.head.append(script)"""
    )
    page.wait_for_timeout(300)
    assert page.evaluate("window.injected") is None
    assert len(blocked) >= 3
    blocked.clear()  # Expected here; any other test fails on them.

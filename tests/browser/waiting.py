"""Wait for a JavaScript condition on a page that forbids eval, or for a request a test holds."""

import time


def wait_until(page, expression, timeout=30):
    """Poll `expression` until it is true.

    Playwright's own wait_for_function evaluates it inside the page, which the pages'
    Content-Security-Policy blocks; page.evaluate is not subject to it.
    """
    deadline = time.monotonic() + timeout
    while not page.evaluate(expression):
        assert time.monotonic() < deadline, f"Timed out waiting for {expression}"
        page.wait_for_timeout(50)


def wait_for_held(page, held, count=1):
    """Wait until a route handler has put `count` requests in `held`.

    Playwright runs the handler after it reports the request, so expect_request does not
    mean that the handler has run.
    """
    for _ in range(100):
        if len(held) >= count:
            return
        page.wait_for_timeout(50)
    raise AssertionError("The request was not made")

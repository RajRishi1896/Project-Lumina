"""Browser fixtures for live, disposable Lumina Hub journeys."""

from __future__ import annotations

from pathlib import Path
import tempfile
from typing import Iterator

import pytest
from playwright.sync_api import Browser, BrowserContext, Page, expect, sync_playwright

pytest_plugins = ("tests.live_hub",)


@pytest.fixture(scope="session")
def chromium_browser() -> Iterator[Browser]:
    """Launch one headless Chromium process for this dedicated E2E run."""
    expect.set_options(timeout=10_000)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        yield browser
        browser.close()


@pytest.fixture
def live_hub():
    """Run browser journeys through the production TLS launcher."""
    from tests.live_hub import start_hub

    with start_hub(tls=True) as hub:
        yield hub


@pytest.fixture
def browser_context(chromium_browser: Browser) -> Iterator[BrowserContext]:
    """Give each journey an isolated cookie jar and desktop viewport."""
    context = chromium_browser.new_context(
        viewport={"width": 1280, "height": 900},
        locale="en-US",
        # The test CA is ephemeral; the HTTP TLS workflow checks certificate trust.
        ignore_https_errors=True,
    )
    try:
        yield context
    finally:
        context.close()


@pytest.fixture
def journey_page(browser_context: BrowserContext) -> Iterator[Page]:
    """Create a page and fail the journey on uncaught browser exceptions."""
    page = browser_context.new_page()
    page_errors: list[str] = []
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    yield page
    assert not page_errors, "Uncaught browser exceptions: " + "; ".join(page_errors)


@pytest.fixture
def admin_page(journey_page: Page, live_hub) -> Page:
    """Authenticate an isolated browser context through the live token route."""
    from tests.live_hub import ADMIN_PASSWORD, ADMIN_USERNAME

    response = journey_page.context.request.post(
        f"{live_hub.url}/token",
        form={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
    )
    assert response.status == 200, f"Admin token login failed: {response.status}"
    return journey_page


@pytest.fixture
def student_api(chromium_browser: Browser):
    """Keep student HTTP credentials separate from the teacher's browser cookies."""
    context = chromium_browser.new_context(ignore_https_errors=True)
    try:
        yield context.request
    finally:
        context.close()


@pytest.fixture
def journey_scratch() -> Iterator[Path]:
    """Create one disposable upload-input directory in the OS temp area."""
    scratch = tempfile.TemporaryDirectory(prefix="lumina-browser-")
    try:
        yield Path(scratch.name)
    finally:
        scratch.cleanup()

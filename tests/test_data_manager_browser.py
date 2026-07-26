from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path

import pytest

from youtube_learning_system.data_manager.server import LearningDataManagerServer
from youtube_learning_system.data_manager.service import DataManagerService


playwright = pytest.importorskip("playwright.sync_api")


@pytest.fixture()
def data_manager_url(tmp_path: Path):
    service = DataManagerService(
        tmp_path / "runtime",
        now=lambda: datetime(2026, 7, 26, 12, 0, tzinfo=timezone.utc),
    )
    server = LearningDataManagerServer(("127.0.0.1", 0), service)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", tmp_path
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def assert_no_horizontal_overflow(page) -> None:
    sizes = page.evaluate(
        "() => ({doc: document.documentElement.scrollWidth, viewport: document.documentElement.clientWidth})"
    )
    assert sizes["doc"] <= sizes["viewport"]


def test_owner_browser_flow_is_usable_offline_on_desktop_and_mobile(data_manager_url) -> None:
    base, tmp_path = data_manager_url
    source = tmp_path / "owner_metrics.csv"
    source.write_text(
        "youtube_channel_id,video_id,observed_date,views,impressions\n"
        "UC_OWNER,v1,2026-07-24,0,100\n"
        "UC_OWNER,v2,2026-07-25,25,\n",
        encoding="utf-8",
    )
    malformed_oauth = tmp_path / "malformed_oauth.json"
    malformed_oauth.write_text('{"installed":', encoding="utf-8")
    desktop_oauth = tmp_path / "desktop_oauth.json"
    desktop_oauth.write_text(json.dumps({
        "installed": {
            "client_id": "browser-test.apps.googleusercontent.com",
            "client_secret": "SYNTHETIC_BROWSER_CLIENT_SECRET",
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://accounts.google.com/o/oauth2/token",
            "redirect_uris": ["http://localhost"],
        }
    }), encoding="utf-8")
    console_errors: list[str] = []
    external_requests: list[str] = []
    with playwright.sync_playwright() as runner:
        browser = runner.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1600, "height": 900}, accept_downloads=True)
        page = context.new_page()
        page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)
        page.on(
            "request",
            lambda request: external_requests.append(request.url)
            if not request.url.startswith(base) else None,
        )
        page.goto(base, wait_until="networkidle")
        assert page.locator("h1").first.text_content() == "My Channel Data"
        assert_no_horizontal_overflow(page)

        page.get_by_role("button", name="Channels", exact=True).click()
        page.get_by_label("Display name").fill("Owner Channel")
        page.get_by_label("YouTube channel ID").fill("UC_OWNER")
        page.get_by_label("Market").fill("US")
        page.get_by_label("Language").fill("en")
        page.get_by_role("button", name="Register channel").click()
        page.get_by_role("heading", name="Owner Channel", exact=True).wait_for()

        page.get_by_role("button", name="Import Data", exact=True).click()
        assert page.get_by_role("link", name="Download CSV template").is_visible()
        assert page.get_by_role("link", name="Download synthetic example").is_visible()
        page.get_by_label("Owned channel").select_option(label="Owner Channel")
        page.get_by_label("JSON or CSV file").set_input_files(source)
        page.get_by_role("button", name="Preview import").click()
        page.get_by_role("heading", name="Import preview").wait_for()
        assert page.get_by_text("15", exact=True).count() >= 1
        page.get_by_role("button", name="Create immutable dataset").click()
        page.get_by_role("heading", name="Datasets").wait_for()
        page.get_by_role("button", name="View details").first.click()
        page.get_by_role("heading", name="Dataset detail").wait_for()
        assert page.get_by_text("VERIFIED", exact=True).is_visible()

        page.get_by_role("button", name="Collection History", exact=True).click()
        page.get_by_role("heading", name="Collection History").wait_for()
        job_card = page.locator("[data-job-card]")
        assert job_card.count() == 1
        assert job_card.get_by_text("Manual import", exact=True).is_visible()
        assert job_card.locator(".badge").get_by_text("Completed", exact=True).is_visible()
        assert job_card.get_by_role("button", name="View dataset", exact=True).is_visible()
        job_card.locator("summary").click()
        assert "manual_collection_job:" in job_card.locator(".audit-details").text_content()
        assert str(tmp_path) not in page.locator("body").text_content()
        assert "SYNTHETIC_BROWSER_CLIENT_SECRET" not in page.locator("body").text_content()

        page.get_by_role("button", name="Export", exact=True).click()
        page.locator("input[name=dataset_id]").check()
        page.get_by_role("button", name="Create data pack").click()
        page.get_by_role("heading", name="Owned Channel Data Pack ready").wait_for()
        with page.expect_download() as download_info:
            page.get_by_role("link", name="Download ZIP").click()
        assert download_info.value.suggested_filename == "owned_channel_data_pack.zip"
        assert_no_horizontal_overflow(page)

        page.set_viewport_size({"width": 390, "height": 844})
        page.get_by_role("button", name="My Channel Data", exact=True).click()
        assert page.get_by_role("heading", name="My Channel Data").is_visible()
        assert page.locator(".sidebar").evaluate("(node) => node.scrollWidth >= node.clientWidth")
        assert_no_horizontal_overflow(page)
        assert page.get_by_role("button", name="Import data", exact=True).is_visible()
        page.get_by_role("button", name="Connections", exact=True).click()
        assert page.get_by_role("heading", name="Google Connections").is_visible()
        assert page.get_by_role("button", name="Connect Google / YouTube").is_disabled()
        page.get_by_label("Select downloaded Google OAuth client JSON").set_input_files(malformed_oauth)
        page.get_by_role("button", name="Save secure client reference").click()
        playwright.expect(page.get_by_text("The selected OAuth client JSON is malformed.")).to_be_visible()
        assert page.get_by_role("button", name="Connect Google / YouTube").is_disabled()
        page.get_by_label("Select downloaded Google OAuth client JSON").set_input_files(desktop_oauth)
        page.get_by_role("button", name="Save secure client reference").click()
        playwright.expect(
            page.get_by_text("OAuth client configuration is ready. Read-only scopes are fixed.")
        ).to_be_visible()
        assert page.get_by_role("button", name="Connect Google / YouTube").is_enabled()
        page.get_by_role("button", name="Live Acquisition", exact=True).click()
        assert page.get_by_role("heading", name="Live Acquisition").is_visible()
        assert page.get_by_role("button", name="Discover authorized channels").is_visible()
        browser.close()

    assert console_errors == []
    assert external_requests == []

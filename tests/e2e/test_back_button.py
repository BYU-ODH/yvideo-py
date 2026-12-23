from playwright.sync_api import expect
import pytest

from core.models import Content

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]

# Playwright's Chromium never restores a page from memory, so this stands in for it.
RESTORE_FROM_MEMORY = """() => window.dispatchEvent(
    new PageTransitionEvent("pageshow", { persisted: true })
)"""


@pytest.fixture
def details_page(logged_in_page, live_server, demo_content):
    page = logged_in_page
    page.goto(f"{live_server.url}/content/{demo_content.pk}/display-settings/")
    expect(page.locator("#content-name-wrapper h3")).to_have_text(demo_content.title)
    return page


def _rename_elsewhere(content):
    Content.objects.filter(pk=content.pk).update(title="Edited birds")


def test_back_shows_edits_made_since_the_page_was_left(details_page, demo_content):
    page = details_page
    page.get_by_role("link", name="Edit Content").click()
    page.wait_for_url("**/video-editor/**")
    _rename_elsewhere(demo_content)
    page.go_back()
    expect(page.locator("#content-name-wrapper h3")).to_have_text("Edited birds")


def test_page_restored_from_memory_shows_edits(details_page, demo_content):
    page = details_page
    _rename_elsewhere(demo_content)
    page.evaluate(RESTORE_FROM_MEMORY)
    expect(page.locator("#content-name-wrapper h3")).to_have_text("Edited birds")


@pytest.mark.parametrize(
    ("path", "field"),
    [
        ("/resource-intake-request/?q=Unlisted", "resource_title"),
        ("/ic/manage/programs/new/", "name"),
    ],
)
def test_half_written_form_survives_back(logged_in_page, live_server, path, field):
    page = logged_in_page
    response = page.goto(f"{live_server.url}{path}")
    # Firefox empties the form on Back if this is set, but Chromium does not.
    assert "no-store" not in response.headers.get("cache-control", "")
    text = page.locator(f"main [name={field}]")
    text.fill("Half written")
    page.evaluate(RESTORE_FROM_MEMORY)
    # Gives an unwanted reload time to happen.
    page.wait_for_timeout(500)
    expect(text).to_have_value("Half written")


def test_playlist_search_and_list_agree_after_back(logged_in_page, live_server):
    page = logged_in_page
    page.goto(f"{live_server.url}/playlists/")
    search = page.locator("#playlists-search")
    cards = page.locator(".playlist-card")
    total = cards.count()
    search.fill("no such playlist")
    expect(cards.filter(visible=True)).to_have_count(0)
    page.goto(f"{live_server.url}/about/")
    page.go_back()
    expect(search).to_have_value("")
    expect(cards.filter(visible=True)).to_have_count(total)

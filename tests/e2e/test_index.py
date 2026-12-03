from playwright.sync_api import expect
import pytest

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
]


def test_demo_admin_lands_on_playlists(page, live_server, seeded_demo_data):
    response = page.goto(f"{live_server.url}/login/dev/quick/")

    assert response is not None
    assert response.ok
    expect(page).to_have_url(f"{live_server.url}/playlists/")
    expect(page.get_by_role("heading", name="My Playlists")).to_be_visible()


def test_playlist_search_icons_focus_and_clear_input_and_search_function_works(
    logged_in_page, live_server
):
    page = logged_in_page
    page.goto(f"{live_server.url}/playlists/")

    playlists = page.locator("#my-playlists-wrapper")
    search_input = playlists.locator("#playlists-search")
    search_icon = playlists.locator("label[for='playlists-search'] img")
    clear_button = playlists.get_by_role("button", name="Clear search")
    matching_playlist = playlists.locator(".playlist-card").filter(
        has_text="Demo Review Shelf"
    )
    other_playlist = playlists.locator(".playlist-card").filter(
        has_text="Draft Sandbox"
    )

    expect(search_input).to_have_value("")
    expect(search_icon).to_be_visible()
    expect(clear_button).to_be_hidden()
    expect(matching_playlist).to_be_visible()
    expect(other_playlist).to_be_visible()

    playlists.get_by_role("heading", name="My Playlists").click()
    expect(search_input).not_to_be_focused()
    search_icon.click()
    expect(search_input).to_be_focused()

    search_input.fill("Demo Review")
    expect(search_icon).to_be_hidden()
    expect(clear_button).to_be_visible()
    expect(matching_playlist).to_be_visible()
    expect(other_playlist).to_be_hidden()

    clear_button.locator("img").click()
    expect(search_input).to_have_value("")
    expect(search_input).to_be_focused()
    expect(search_icon).to_be_visible()
    expect(clear_button).to_be_hidden()
    expect(matching_playlist).to_be_visible()
    expect(other_playlist).to_be_visible()


def test_the_whats_new_banner_dismisses_and_stays_dismissed(
    logged_in_page, live_server
):
    """Asserts visibility, not the hidden attribute: the banner's own `display: flex`
    outranks the browser's [hidden] rule, so the attribute alone proves nothing."""
    page = logged_in_page
    banner = page.locator("#whats-new-banner")
    expect(banner).to_be_visible()

    page.locator("#whats-new-dismiss").click()
    expect(banner).to_be_hidden()

    page.goto(f"{live_server.url}/playlists/")
    expect(page.get_by_role("heading", name="My Playlists")).to_be_visible()
    expect(banner).to_be_hidden()

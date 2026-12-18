from playwright.sync_api import expect
import pytest

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
]


def test_clicking_off_the_sidebar_closes_it(logged_in_page, live_server):
    page = logged_in_page
    page.goto(f"{live_server.url}/playlists/")
    sidebar = page.locator(".sidebar")

    page.get_by_role("button", name="Toggle sidebar").click()
    expect(sidebar).to_be_in_viewport()

    sidebar.get_by_role("heading", name="Help").click()
    expect(sidebar).to_be_in_viewport()

    page.get_by_role("heading", name="My Playlists").click()
    expect(sidebar).not_to_be_in_viewport()


def test_sidebar_close_button_sits_on_the_hamburger(logged_in_page, live_server):
    page = logged_in_page
    page.goto(f"{live_server.url}/playlists/")
    hamburger = page.get_by_role("button", name="Toggle sidebar")
    hamburger_box = hamburger.bounding_box()

    hamburger.click()
    close_button = page.get_by_role("button", name="Close sidebar")
    expect(close_button).to_be_in_viewport()
    assert close_button.bounding_box() == hamburger_box

    close_button.click()
    expect(page.locator(".sidebar")).not_to_be_in_viewport()


def test_sidebar_scrolls_to_its_last_link_in_a_short_window(
    logged_in_page, live_server
):
    page = logged_in_page
    page.set_viewport_size({"width": 1280, "height": 300})
    page.goto(f"{live_server.url}/playlists/")

    page.get_by_role("button", name="Toggle sidebar").click()
    last_link = page.locator(".sidebar").get_by_role("link", name="Cookie Preferences")
    last_link.scroll_into_view_if_needed()
    expect(last_link).to_be_in_viewport()


def test_log_out_warns_before_signing_out(logged_in_page, live_server, settings):
    # Stands in for BYU's logout endpoint, which sends the user back to this page.
    settings.OIDC_OP_LOGOUT_ENDPOINT = f"{live_server.url}/logged-out/"
    page = logged_in_page
    page.goto(f"{live_server.url}/playlists/")
    dialog = page.get_by_role("dialog", name="Log out of all BYU websites?")

    page.get_by_role("button", name="Toggle sidebar").click()
    page.locator(".sidebar").get_by_role("button", name="Log out").click()
    expect(dialog).to_be_visible()

    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_be_hidden()

    page.get_by_role("button", name="Toggle sidebar").click()
    page.locator(".sidebar").get_by_role("button", name="Log out").click()
    dialog.get_by_role("button", name="Log out").click()
    expect(
        page.get_by_role("heading", name="You have successfully logged out")
    ).to_be_visible()
    expect(page.get_by_role("link", name="Log in")).to_be_visible()

    response = page.request.get(f"{live_server.url}/playlists/", max_redirects=0)
    assert response.status == 302


def test_log_out_from_a_stale_tab_does_not_error(logged_in_page, live_server, settings):
    settings.OIDC_OP_LOGOUT_ENDPOINT = f"{live_server.url}/logged-out/"
    page = logged_in_page
    page.goto(f"{live_server.url}/playlists/")
    page.context.clear_cookies(name="sessionid")

    page.get_by_role("button", name="Toggle sidebar").click()
    page.locator(".sidebar").get_by_role("button", name="Log out").click()
    page.get_by_role("dialog").get_by_role("button", name="Log out").click()
    expect(
        page.get_by_role("heading", name="You have successfully logged out")
    ).to_be_visible()


def test_log_out_fails_without_byu_logout_endpoint(
    logged_in_page, live_server, settings
):
    settings.OIDC_OP_LOGOUT_ENDPOINT = ""
    page = logged_in_page
    page.goto(f"{live_server.url}/playlists/")

    page.get_by_role("button", name="Toggle sidebar").click()
    page.locator(".sidebar").get_by_role("button", name="Log out").click()
    page.get_by_role("dialog").get_by_role("button", name="Log out").click()
    expect(page.get_by_role("heading", name="Logout failed")).to_be_visible()

    response = page.request.get(f"{live_server.url}/playlists/", max_redirects=0)
    assert response.status == 200

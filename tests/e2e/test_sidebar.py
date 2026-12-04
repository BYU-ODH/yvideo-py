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

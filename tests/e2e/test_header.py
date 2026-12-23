from playwright.sync_api import expect
import pytest

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
]


def test_header_stays_in_view_at_the_bottom_of_a_long_page(logged_in_page, live_server):
    page = logged_in_page
    page.set_viewport_size({"width": 1280, "height": 400})
    page.goto(f"{live_server.url}/user-guide/")

    page.keyboard.press("End")
    page.wait_for_function("window.scrollY > 0")

    expect(page.get_by_role("navigation", name="Main")).to_be_in_viewport()
    page.get_by_role("button", name="Toggle sidebar").click()
    expect(page.locator(".sidebar")).to_be_in_viewport()


def test_linked_heading_is_not_hidden_under_the_header(logged_in_page, live_server):
    page = logged_in_page
    page.set_viewport_size({"width": 1280, "height": 400})
    page.goto(
        f"{live_server.url}/user-guide/playlists/publish/#remove-courses-or-students"
    )

    heading = page.get_by_role("heading", name="Remove courses or students")
    expect(heading).to_be_in_viewport()
    header_bottom = page.locator(".site-header").evaluate(
        "el => el.getBoundingClientRect().bottom"
    )
    # Browsers scroll by whole pixels, so the heading can land a fraction of a pixel high.
    assert heading.bounding_box()["y"] >= header_bottom - 1

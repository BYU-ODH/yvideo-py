from playwright.sync_api import expect
import pytest

from core.factories import ContentFactory
from core.models import Content

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


def test_content_rename_updates_title_and_survives_reload(logged_in_page, live_server):
    page = logged_in_page
    content = Content.objects.get(title="Birds Overview")
    page.goto(f"{live_server.url}/content/{content.pk}/display-settings/")
    wrapper = page.locator("#overlay-name-wrapper")
    title = wrapper.locator("h3")
    rename_input = wrapper.locator("input")

    wrapper.get_by_role("button", name="Edit content name").click()
    expect(rename_input).to_have_value(content.title)
    expect(rename_input).to_be_focused()
    rename_input.fill("  Renamed birds  ")
    with page.expect_response(
        f"{live_server.url}/content/{content.pk}/change-name/"
    ) as saved:
        rename_input.press("Enter")

    assert saved.value.status == 200
    expect(title).to_have_text("Renamed birds")
    expect(rename_input).to_be_hidden()
    content.refresh_from_db()
    assert content.title == "Renamed birds"
    expect(page.locator("#overlay-display-name")).to_have_text(content.display_name)
    expect(page.locator('.breadcrumbs [aria-current="page"]')).to_have_text(
        "Renamed birds Details"
    )

    # Canceling must restore the raw title, not the composite display name.
    wrapper.get_by_role("button", name="Edit content name").click()
    expect(rename_input).to_have_value("Renamed birds")
    rename_input.fill("Canceled name")
    rename_input.press("Escape")
    expect(title).to_have_text("Renamed birds")
    wrapper.get_by_role("button", name="Edit content name").click()
    expect(rename_input).to_have_value("Renamed birds")
    rename_input.fill("Also canceled")
    page.get_by_role("heading", name="Content Details", exact=True).click()
    expect(rename_input).to_be_hidden()
    expect(title).to_have_text("Renamed birds")

    page.reload()
    expect(page.locator("#overlay-name-wrapper h3")).to_have_text("Renamed birds")


def test_duplicate_content_name_preserves_saved_title(logged_in_page, live_server):
    page = logged_in_page
    content = Content.objects.get(title="Birds Overview")
    duplicate = ContentFactory(
        playlist=content.playlist,
        resource_file=content.resource_file,
        title="Existing birds content",
    )
    page.goto(f"{live_server.url}/content/{content.pk}/display-settings/")
    wrapper = page.locator("#overlay-name-wrapper")
    wrapper.get_by_role("button", name="Edit content name").click()
    wrapper.locator("input").fill(duplicate.title)
    wrapper.locator("input").press("Enter")

    expect(page.locator(".django-message.error").last).to_contain_text(
        "This playlist already has content with that name."
    )
    expect(wrapper.locator("h3")).to_have_text(content.title)
    expect(wrapper.locator("input")).to_be_hidden()
    content.refresh_from_db()
    assert content.title == "Birds Overview"

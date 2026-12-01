from playwright.sync_api import expect
import pytest

from core.models import Content

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


def test_typing_during_a_slow_description_save_is_kept_and_saved(
    logged_in_page, live_server
):
    page = logged_in_page
    content = Content.objects.get(title="Birds Overview")
    page.goto(f"{live_server.url}/content/{content.pk}/display-settings/")
    description = page.locator("#overlay-description")
    held_saves = []

    def hold_first_save(route):
        if held_saves:
            route.continue_()
        else:
            held_saves.append(route)

    page.route(f"**/content/{content.pk}/update/", hold_first_save)

    description.fill("First draft")
    expect(description).to_have_attribute("aria-busy", "true")
    description.press_sequentially(" and more")
    expect(description).to_have_value("First draft and more")

    # The held save finishes first, then the newer text is saved on its own.
    with page.expect_response(
        lambda response: (
            response.request.post_data_json == {"description": "First draft and more"}
        )
    ) as follow_up:
        held_saves[0].continue_()

    assert follow_up.value.status == 204

    expect(description).not_to_have_attribute("aria-busy", "true")
    expect(description).to_have_value("First draft and more")
    content.refresh_from_db()
    assert content.description == "First draft and more"

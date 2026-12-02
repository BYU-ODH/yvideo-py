import re

from playwright.sync_api import expect
import pytest

from core.models import Content

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
]


def test_clips_only_button_shows_warning_after_overlay_setting_is_saved(
    logged_in_page, live_server
):
    page = logged_in_page
    # "Birds Draft Discussion" shares the real birds.mp4 file but has no
    # annotation_set at all, so it has zero clips.
    content = Content.objects.get(title="Birds Draft Discussion")

    page.goto(f"{live_server.url}/content/{content.pk}/display-settings/")

    button = page.locator("#clips-only")
    warning = page.locator("#clips-only-warning")
    form_group = page.locator("#clips-only-form-group")
    label = form_group.locator("label").first
    normal_label_color = label.evaluate("el => getComputedStyle(el).color")

    expect(button).to_have_attribute("aria-checked", "false")
    expect(warning).to_be_hidden()

    update_url = f"{live_server.url}/content/{content.pk}/update/"
    with page.expect_response(update_url) as saved:
        button.click()

    assert saved.value.status == 204
    assert saved.value.request.method == "PATCH"
    assert saved.value.request.post_data_json == {"clips_only": True}
    expect(button).to_have_attribute("aria-checked", "true")
    expect(page.locator(".django-message.success").last).to_contain_text(
        "Clips only updated successfully."
    )
    content.refresh_from_db()
    assert content.clips_only is True

    expect(warning).to_be_visible()
    expect(warning).to_contain_text("This video has no clips defined")
    expect(form_group).to_have_class(re.compile(r"clips-only-invalid"))
    expect(label).not_to_have_css("color", normal_label_color)

    with page.expect_response(update_url) as saved:
        button.click()

    assert saved.value.status == 204
    assert saved.value.request.post_data_json == {"clips_only": False}
    expect(button).to_have_attribute("aria-checked", "false")
    content.refresh_from_db()
    assert content.clips_only is False

    expect(warning).to_be_hidden()
    expect(form_group).not_to_have_class(re.compile(r"clips-only-invalid"))
    expect(label).to_have_css("color", normal_label_color)


def test_clips_only_info_popover_opens_beside_its_button_and_dismisses(
    logged_in_page, live_server
):
    page = logged_in_page
    content = Content.objects.get(title="Birds Overview")
    page.goto(f"{live_server.url}/content/{content.pk}/display-settings/")

    info_button = page.locator("#clips-only-info-button")
    popover = page.locator("#clips-only-info")

    expect(popover).to_be_hidden()
    info_button.click()
    expect(popover).to_be_visible()
    expect(popover).to_contain_text("Fair Use")

    button_box = info_button.bounding_box()
    popover_box = popover.bounding_box()
    assert button_box
    assert popover_box
    # The popover flips above the button when there is no room below it.
    gap_below = popover_box["y"] - (button_box["y"] + button_box["height"])
    gap_above = button_box["y"] - (popover_box["y"] + popover_box["height"])
    assert 0 <= gap_below < 10 or 0 <= gap_above < 10
    assert abs(popover_box["x"] - button_box["x"]) < 50

    page.keyboard.press("Escape")
    expect(popover).to_be_hidden()

    info_button.click()
    expect(popover).to_be_visible()
    page.mouse.click(1, 1)
    expect(popover).to_be_hidden()

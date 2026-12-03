from playwright.sync_api import expect
import pytest

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
]


def test_missing_agreements_are_flagged_without_leaving_the_users_place(
    logged_in_page, live_server
):
    page = logged_in_page
    page.goto(f"{live_server.url}/resource-intake-request/?q=No such film")
    form = page.locator("#resource-intake-form")
    form.get_by_label("Resource Title").fill("No such film")
    form.get_by_label("Audio Language").select_option(index=1)
    submit = form.get_by_role("button", name="Submit")
    submit.scroll_into_view_if_needed()
    scroll_before = page.evaluate("window.scrollY")

    submit.click()

    expect(
        form.locator(".resource-intake-choice-group.resource-intake-field-error")
    ).to_have_count(2)
    expect(form.get_by_label("Resource Title")).to_have_value("No such film")
    assert page.evaluate("window.scrollY") == scroll_before

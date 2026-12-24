import re
from urllib.parse import parse_qs
from urllib.parse import urlsplit

from playwright.sync_api import expect
import pytest

from core.dev_features import DEMO_ADMIN_USERNAME
from core.models import Language
from core.models import Playlist
from core.models import Resource
from core.models import ResourceAccessRequest
from core.models import ResourceIntakeRequest
from core.models import User

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
]


def test_search_returns_to_the_playlist_with_the_matching_resource(
    logged_in_page, live_server
):
    page = logged_in_page
    playlist = Playlist.objects.get(name="Visual Pattern Lab")
    playlist_url = f"{live_server.url}/playlists/{playlist.pk}/"
    page.goto(playlist_url)

    # Use the instructor's resource permissions rather than the demo admin's.
    page.get_by_label("Act for:").fill("Ben")
    page.get_by_label("Matching users").select_option(label="Ben Professor (profben)")
    page.locator("#spoof-user-submit").click()
    expect(page.locator("#spoof-warning")).to_contain_text("profben")

    page.get_by_role("button", name="Add New Video").click()
    add_video = page.locator("#add-video-dialog")
    add_video.get_by_role("link", name="Request a new resource").click()
    search = page.get_by_role("searchbox", name="Title or barcode")
    expect(search).to_be_visible()
    request_url = urlsplit(page.url)
    assert request_url.path == "/resource-intake-request/"
    assert parse_qs(request_url.query)["playlist_id"] == [str(playlist.pk)]

    search.fill("Grid")
    page.get_by_role("search").get_by_role("button", name="Search", exact=True).click()
    results = page.locator("#resource-search-results")
    expect(results.get_by_role("cell", name="Grid Border", exact=True)).to_be_visible()
    expect(results.get_by_role("cell", name="Grid", exact=True)).to_be_visible()
    assert parse_qs(urlsplit(page.url).query)["playlist_id"] == [str(playlist.pk)]
    results.get_by_role("link", name="Add to playlist: Grid", exact=True).click()

    picker = page.locator("#select-resource-dialog")
    expect(picker).to_be_visible()
    expect(add_video).to_be_hidden()
    assert urlsplit(page.url).path == urlsplit(playlist_url).path
    expect(picker.get_by_role("textbox", name="Search resources")).to_have_value("Grid")
    visible_titles = picker.locator(".resource-details:visible .resource-detail-title")
    expect(visible_titles).to_have_text(["Grid"])


def test_missing_agreements_are_flagged_without_leaving_the_users_place(
    logged_in_page, live_server
):
    page = logged_in_page
    page.goto(f"{live_server.url}/resource-intake-request/?q=No such film")
    form = page.locator("#resource-intake-form")
    form.get_by_label("Resource Title").fill("No such film")
    form.get_by_role("combobox", name="Audio Language").select_option(index=1)
    submit = form.get_by_role("button", name="Submit")
    submit.scroll_into_view_if_needed()
    scroll_before = page.evaluate("window.scrollY")

    submit.click()

    flagged = form.locator(".resource-intake-choice-group.resource-intake-field-error")
    expect(flagged).to_have_count(2)
    checkboxes = form.locator("input[type=checkbox][name^=acknowledged]")
    for checkbox in checkboxes.all():
        expect(checkbox).to_have_attribute("aria-invalid", "true")
    expect(form.get_by_label("Resource Title")).to_have_value("No such film")
    assert page.evaluate("window.scrollY") == scroll_before

    checkboxes.first.check()

    expect(flagged).to_have_count(1)
    expect(checkboxes.first).not_to_have_attribute("aria-invalid", "true")


def test_requesting_a_new_file_of_an_existing_resource(logged_in_page, live_server):
    page = logged_in_page
    page.goto(f"{live_server.url}/resource-intake-request/?q=Grid")
    page.get_by_role("button", name="Request a new file of Grid", exact=True).click()
    modal = page.locator("#request-access-modal")
    expect(modal.get_by_role("heading", name="Request a new file")).to_be_visible()
    expect(modal.get_by_role("table", name="Existing files")).to_be_visible()
    expect(modal.get_by_role("table", name="Existing subtitle tracks")).to_be_visible()
    expect(modal.get_by_text("Do you need us to make a new file?")).to_be_hidden()

    modal.get_by_role("combobox", name="Audio Language").select_option(
        label="French (fr)"
    )
    modal.get_by_label("Subtitle track language 1").select_option(label="English (en)")
    modal.get_by_role("button", name="Add another subtitle language").click()
    modal.get_by_label("Subtitle track language 2").select_option(label="Spanish (es)")
    for checkbox in modal.get_by_role("checkbox").all():
        checkbox.check()
    modal.get_by_role("button", name="Request a new file").click()

    expect(page.get_by_text("Your request for a new file of Grid")).to_be_visible()
    access_request = ResourceAccessRequest.objects.get()
    assert access_request.audio_language.bcp47 == "fr"
    assert {
        language.bcp47 for language in access_request.subtitle_track_languages.all()
    } == {"en", "es"}


def test_requesting_access_flags_missing_agreements_in_the_modal(
    logged_in_page, live_server
):
    page = logged_in_page
    page.goto(f"{live_server.url}/playlists/")
    # The demo admin can already access every resource.
    page.get_by_label("Act for:").fill("Ada")
    page.get_by_label("Matching users").select_option(label="Ada Professor (profada)")
    page.locator("#spoof-user-submit").click()
    expect(page.locator("#spoof-warning")).to_be_visible()
    page.goto(f"{live_server.url}/resource-intake-request/?q=Grid")
    open_modal = page.get_by_role("button", name="Request access to").first
    open_modal.click()
    modal = page.locator("#request-access-modal")
    submit = modal.get_by_role("button", name="Request access")
    checkboxes = modal.get_by_role("checkbox")
    flagged = modal.locator(".resource-intake-field-error")
    audio_language = modal.get_by_role("combobox", name="Audio Language")
    expect(audio_language).to_be_visible()
    modal.get_by_role("radio", name="No").check()
    expect(audio_language).to_be_hidden()

    submit.click()

    expect(modal).to_be_visible()
    expect(flagged).to_have_count(2)
    expect(checkboxes.first).to_be_focused()

    checkboxes.first.check()

    expect(flagged).to_have_count(1)

    modal.get_by_role("button", name="Cancel").click()
    open_modal.click()

    expect(flagged).to_have_count(0)
    expect(checkboxes.first).not_to_be_checked()


def test_pending_requests_explain_how_to_get_them_approved(logged_in_page, live_server):
    owner = User.objects.get(username=DEMO_ADMIN_USERNAME)
    for title in ["Pending one", "Pending two"]:
        ResourceIntakeRequest.objects.create(
            owner=owner,
            resource_title=title,
            acknowledged_compliance=True,
            acknowledged_fair_use_limitation=True,
        )
    page = logged_in_page
    page.goto(f"{live_server.url}/resource-intake-request/")
    popover = page.locator("#pending-request-info")

    for button in page.get_by_role("button", name="About pending requests").all():
        button.click()

        expect(popover).to_contain_text("1141 JFSB")
        button_box = button.bounding_box()
        popover_box = popover.bounding_box()
        below = popover_box["y"] - (button_box["y"] + button_box["height"])
        above = button_box["y"] - (popover_box["y"] + popover_box["height"])
        assert 0 <= below < 20 or 0 <= above < 20
        page.keyboard.press("Escape")


def test_conflicts_are_checked_when_leaving_a_field(logged_in_page, live_server):
    Resource.objects.filter(name="Grid").update(imdb_id="tt7654321")
    page = logged_in_page
    page.goto(f"{live_server.url}/resource-intake-request/?q=No such film")
    form = page.locator("#resource-intake-form")
    title = form.get_by_label("Resource Title (exactly as published)")
    disambiguator = form.get_by_label("Title disambiguator (optional)")
    imdb_link = form.get_by_label("IMDb Link")
    unflagged_border = imdb_link.evaluate(
        "input => getComputedStyle(input).borderColor"
    )

    title.fill("Grid")
    title.press("Tab")

    conflict = page.locator("#title-conflict")
    expect(conflict.get_by_role("cell", name="Grid", exact=True)).to_be_visible()
    expect(conflict.get_by_role("link")).to_have_attribute(
        "href", "https://www.imdb.com/title/tt7654321/"
    )
    expect(title).to_have_accessible_description(
        re.compile("already has a resource with this title and disambiguator")
    )
    for field in [title, disambiguator]:
        expect(field).to_have_attribute("aria-invalid", "true")
        expect(field).not_to_have_css("border-color", unflagged_border)

    disambiguator.fill("1996")

    expect(disambiguator).to_have_css("border-color", unflagged_border)

    disambiguator.press("Tab")

    expect(title).not_to_have_attribute("aria-invalid", "true")
    expect(disambiguator).not_to_have_attribute("aria-invalid", "true")
    expect(conflict).to_contain_text("Check that yours is not one of them")

    title.fill("No such film")
    title.press("Tab")

    expect(conflict.get_by_role("table")).to_have_count(0)

    imdb_link.fill("https://www.imdb.com/title/tt7654321/")
    imdb_link.press("Tab")

    expect(
        page.locator("#imdb-link-conflict").get_by_role("cell", name="Grid", exact=True)
    ).to_be_visible()
    expect(imdb_link).to_have_attribute("aria-invalid", "true")

    form.get_by_role("button", name="Submit").click()

    expect(form.get_by_label("Audio Language").first).to_have_attribute(
        "aria-invalid", "true"
    )
    expect(imdb_link).to_have_attribute("aria-invalid", "true")


def test_a_conflict_message_does_not_interrupt_a_click(logged_in_page, live_server):
    Resource.objects.filter(name="Grid").update(imdb_id="tt7654321")
    page = logged_in_page
    page.goto(f"{live_server.url}/resource-intake-request/?q=No such film")
    form = page.locator("#resource-intake-form")
    form.get_by_label("IMDb Link").fill("https://www.imdb.com/title/tt7654321/")
    checkbox = form.get_by_label("Violence or blood and gore")
    checkbox.hover()

    with page.expect_response("**/conflicts/**"):
        page.mouse.down()
    page.wait_for_timeout(100)
    page.mouse.up()

    expect(checkbox).to_be_checked()
    expect(page.locator("#imdb-link-conflict").get_by_role("table")).to_be_visible()


def test_clicking_submit_twice_sends_one_request(logged_in_page, live_server):
    page = logged_in_page
    page.goto(f"{live_server.url}/resource-intake-request/?q=No such film")
    form = page.locator("#resource-intake-form")
    form.get_by_role("combobox", name="Audio Language").select_option(index=1)
    for checkbox in form.locator("input[type=checkbox][name^=acknowledged]").all():
        checkbox.check()
    held = []

    def hold_submission(route):
        if route.request.method == "POST":
            held.append(route)
        else:
            route.continue_()

    page.route("**/resource-intake-request/?*", hold_submission)
    submit = form.get_by_role("button", name="Submit")

    submit.scroll_into_view_if_needed()
    box = submit.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2

    page.mouse.click(x, y)
    page.wait_for_timeout(200)
    page.mouse.click(x, y)
    page.wait_for_timeout(200)

    assert len(held) == 1
    held[0].continue_()
    expect(page.get_by_text("Your resource request has been submitted")).to_be_visible()


def test_each_language_has_its_own_other_field_when_other_is_chosen(
    logged_in_page, live_server
):
    page = logged_in_page
    page.goto(f"{live_server.url}/resource-intake-request/?q=No such film")
    form = page.locator("#resource-intake-form")
    audio_other = form.get_by_label("Other Audio Language")
    subtitle_other = form.get_by_label("Other Burned-in Subtitle Language")
    expect(audio_other).to_be_hidden()
    expect(subtitle_other).to_be_hidden()

    form.get_by_role("combobox", name="Burned-in Subtitle Language").select_option(
        label="Other"
    )

    expect(audio_other).to_be_hidden()
    expect(subtitle_other).to_be_visible()
    expect(subtitle_other).to_have_attribute("required", "")

    form.get_by_role("combobox", name="Burned-in Subtitle Language").select_option(
        index=0
    )

    expect(subtitle_other).to_be_hidden()
    expect(subtitle_other).not_to_have_attribute("required", "")


def test_a_collection_name_is_asked_for_only_when_another_collection_owns_the_copy(
    logged_in_page, live_server
):
    page = logged_in_page
    page.goto(f"{live_server.url}/resource-intake-request/?q=No such film")
    form = page.locator("#resource-intake-form")
    collection_name = form.get_by_label("Collection name")
    expect(collection_name).to_be_hidden()

    form.get_by_label("Another BYU collection").check()

    expect(collection_name).to_be_visible()
    expect(collection_name).to_have_attribute("required", "")

    form.get_by_label("A BYU library").check()

    expect(form.get_by_label("Another BYU collection")).not_to_be_checked()
    expect(collection_name).to_be_hidden()
    expect(collection_name).not_to_have_attribute("required", "")


def test_staff_approve_a_new_resource_request(logged_in_page, live_server):
    intake_request = ResourceIntakeRequest.objects.create(
        owner=User.objects.get(username=DEMO_ADMIN_USERNAME),
        resource_title="Approval test film",
        imdb_link="https://www.imdb.com/title/tt0000999/",
        acknowledged_compliance=True,
        acknowledged_fair_use_limitation=True,
    )
    intake_request.subtitle_track_languages.set(Language.objects.filter(bcp47="fr"))
    page = logged_in_page
    page.goto(f"{live_server.url}/resource-access-requests/")
    page.get_by_role("link", name="Process request for Approval test film").click()
    form = page.locator("#intake-approval-form")

    expect(form.get_by_role("radio")).to_have_count(0)
    expect(form.get_by_label("IMDb ID")).to_have_value("tt0000999")
    expect(form.get_by_label("Call number or collection name")).to_be_hidden()
    form.get_by_role("textbox", name="Name", exact=True).fill(
        "Approval test film, corrected"
    )
    form.get_by_label("Media file").set_input_files(
        {"name": "approval.mp4", "mimeType": "video/mp4", "buffer": b"unique bytes"}
    )
    form.get_by_label("French (fr) subtitles").set_input_files(
        {
            "name": "french.srt",
            "mimeType": "text/plain",
            "buffer": b"1\n00:00:01,000 --> 00:00:02,000\nBonjour\n",
        }
    )
    form.get_by_label("The physical copy has no barcode").check()
    expect(form.get_by_role("textbox", name="Barcode", exact=True)).to_be_hidden()
    form.get_by_label("I have seen the physical copy").check()
    form.get_by_label("IMDb ID").fill("not an id")
    form.get_by_role("button", name="Approve").click()

    expect(form.get_by_text("Enter an IMDb title ID")).to_be_visible()
    media_file = form.get_by_label("Media file")
    assert media_file.evaluate("input => input.files[0]?.name") == "approval.mp4"
    form.get_by_label("IMDb ID").fill("tt0000999")
    form.get_by_role("button", name="Approve").click()

    expect(
        page.get_by_text("Approved the request for Approval test film")
    ).to_be_visible()
    intake_request.refresh_from_db()
    assert intake_request.status == ResourceIntakeRequest.Status.APPROVED
    assert intake_request.generated_resource.name == "Approval test film, corrected"
    assert intake_request.generated_resource.subtitles.get().language.bcp47 == "fr"


def test_declining_a_new_file_requires_a_reason(logged_in_page, live_server):
    access_request = ResourceAccessRequest.objects.create(
        user=User.objects.get(netid="profada"),
        resource=Resource.objects.get(name="Grid"),
        needs_new_file=True,
        acknowledged_compliance=True,
        acknowledged_fair_use_limitation=True,
    )
    page = logged_in_page
    page.goto(f"{live_server.url}/resource-access-requests/")
    page.get_by_role("button", name="Approve access only").click()
    modal = page.locator("#decline-file-modal")
    submit = modal.get_by_role("button", name="Approve access only")
    expect(submit).to_have_class("blue-button")

    submit.click()

    reason = modal.get_by_label("Reason")
    expect(reason).to_be_focused()
    access_request.refresh_from_db()
    assert access_request.status == ResourceAccessRequest.Status.PENDING

    reason.fill("The existing file already has this audio")
    submit.click()

    expect(page.get_by_text("and declined the new file")).to_be_visible()
    access_request.refresh_from_db()
    assert access_request.file_was_declined


def test_staff_can_save_progress_and_come_back_to_it(logged_in_page, live_server):
    ResourceIntakeRequest.objects.create(
        owner=User.objects.get(username=DEMO_ADMIN_USERNAME),
        resource_title="Draft test film",
        acknowledged_compliance=True,
        acknowledged_fair_use_limitation=True,
    )
    page = logged_in_page
    page.goto(f"{live_server.url}/resource-access-requests/")
    page.get_by_role("link", name="Process request for Draft test film").click()
    form = page.locator("#intake-approval-form")
    form.get_by_role("textbox", name="Name", exact=True).fill(
        "Draft test film, corrected"
    )
    form.get_by_label("This resource is not listed on IMDb").check()
    form.get_by_label("Another BYU collection").check()
    form.get_by_label("A BYU library").check()
    expect(form.get_by_label("Another BYU collection")).not_to_be_checked()

    form.get_by_role("button", name="Save progress").click()

    expect(form.get_by_role("status")).to_contain_text("Progress saved")
    expect(page.locator("#django-messages-container")).to_contain_text(
        "Your progress was saved."
    )
    expect(form.get_by_label("Call number or collection name")).to_be_enabled()
    form.get_by_role("link", name="Cancel").click()
    page.get_by_role("link", name="Continue request for Draft test film").click()
    expect(form.get_by_role("textbox", name="Name", exact=True)).to_have_value(
        "Draft test film, corrected"
    )
    expect(form.get_by_label("This resource is not listed on IMDb")).to_be_checked()
    expect(form.get_by_label("IMDb ID")).to_be_hidden()
    expect(form.get_by_label("Call number or collection name")).to_be_visible()

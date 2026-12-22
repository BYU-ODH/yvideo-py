"""IC editors uploading from the browser, up to the media worker's part."""

from playwright.sync_api import expect
import pytest

from ic import jobs
from ic.models import ICProgram
from ic.models import ICUpload
from ic.testing import FFMPEG_AVAILABLE
from ic.testing import make_mp4
from ic.testing import make_video_item

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(not FFMPEG_AVAILABLE, reason="needs ffmpeg to make videos"),
]


def test_an_uploaded_trailer_appears_in_its_program(
    logged_in_page, live_server, ic_program, tmp_path
):
    page = logged_in_page
    make_video_item(ic_program["program"], "Coming soon")
    trailer = make_mp4(tmp_path / "trailer.mp4", rate=25)
    page.goto(f"{live_server.url}/ic/manage/programs/{ic_program['program'].pk}/")
    page.get_by_role("button", name="Add to program").click()
    page.locator("#ic-upload-title").fill("Next month's trailer")
    page.locator("#ic-upload-file").set_input_files(trailer)
    page.get_by_role("button", name="Upload", exact=True).click()
    expect(page.locator("#ic-uploads")).to_contain_text("is checking the file")
    # The program refreshes itself once the file is checked, but not under a title
    # that's being typed.
    title = page.get_by_label("Title", exact=True).first
    title.select_text()
    title.press_sequentially("Half a ti")
    jobs.run(jobs.claim_next())
    with page.expect_response(lambda r: "checking=" in r.url and r.status == 200):
        pass
    expect(title).to_have_value("Half a ti")
    title.blur()
    expect(page.locator(".ic-item-header", has_text="Half a ti")).to_be_visible()
    item = page.locator(".ic-item", has_text="Next month's trailer")
    expect(item).to_be_visible(timeout=10000)
    expect(page.locator("#ic-uploads")).not_to_contain_text("is checking")
    # A blank title is explained rather than quietly not saved.
    item.get_by_label("Title", exact=True).fill("")
    item.get_by_label("Playback").select_option("loop")
    expect(item.get_by_label("Start the next item")).to_be_disabled()
    expect(page.get_by_text("This field is required.")).to_be_visible()


def test_a_film_upload_explains_the_wait(
    logged_in_page, live_server, ic_program, tmp_path
):
    page = logged_in_page
    page.goto(f"{live_server.url}/ic/manage/resources/add/?q=No+such+film")
    page.get_by_label("Title", exact=True).fill("Late Spring")
    page.get_by_role("button", name="Continue to upload").click()
    expect(page.get_by_text("won't be in the playlist right away")).to_be_visible()
    page.locator("#ic-upload-playlist").select_option(
        str(ic_program["feature"].playlist_id)
    )
    page.locator("#ic-upload-file").set_input_files(make_mp4(tmp_path / "film.mp4"))
    upload_button = page.get_by_role("button", name="Upload", exact=True)
    upload_button.click()
    assert not ICUpload.objects.exists(), "uploading needs the acknowledgements"
    page.locator("#ic-upload-acknowledged_compliance").check()
    page.locator("#ic-upload-acknowledged_fair_use_limitation").check()
    upload_button.click()
    expect(page.get_by_text("It may take a while")).to_be_visible()
    expect(page.locator("#ic-films")).to_contain_text("Late Spring")


def test_deleting_a_program_asks_first(logged_in_page, live_server, ic_program):
    page = logged_in_page
    program = ic_program["program"]
    page.goto(f"{live_server.url}/ic/manage/programs/{program.pk}/")
    dialog = page.get_by_role("dialog", name="Delete this program?")
    page.get_by_role("button", name="Delete program").click()
    dialog.get_by_role("button", name="No").click()
    expect(dialog).to_be_hidden()
    page.get_by_role("button", name="Delete program").click()
    dialog.get_by_role("button", name="Delete", exact=True).click()
    page.wait_for_url("**/ic/manage/")
    assert not ICProgram.objects.filter(pk=program.pk).exists()


def test_saving_one_item_leaves_typing_in_the_next_alone(
    logged_in_page, live_server, ic_program
):
    page = logged_in_page
    program = ic_program["program"]
    first = make_video_item(program, "Trailer A")
    second = make_video_item(program, "Trailer B")
    page.goto(f"{live_server.url}/ic/manage/programs/{program.pk}/")
    held = []
    page.route(f"**/items/{first.pk}/update/", lambda route: held.append(route))
    first_title = page.locator(f"#ic-item-{first.pk}").get_by_label("Title", exact=True)
    second_title = page.locator(f"#ic-item-{second.pk}").get_by_label(
        "Title", exact=True
    )
    first_title.fill("Trailer A1")
    second_title.click()
    second_title.select_text()
    second_title.press_sequentially("Half a ti")
    held[0].continue_()
    expect(page.locator(".ic-item-header", has_text="Trailer A1")).to_be_visible()
    expect(second_title).to_have_value("Half a ti")
    expect(second_title).to_be_focused()


def test_quick_changes_to_one_item_are_all_kept(
    logged_in_page, live_server, ic_program
):
    page = logged_in_page
    program = ic_program["program"]
    trailer = make_video_item(program, "Trailer")
    page.goto(f"{live_server.url}/ic/manage/programs/{program.pk}/")
    item = page.locator(f"#ic-item-{trailer.pk}")
    title = item.get_by_label("Title", exact=True)
    held = []
    page.route("**/update/", lambda route: held.append(route))
    # A second change while the first is still being saved.
    title.fill("Trailer 1")
    item.get_by_label("Playback").select_option("loop")
    # Then typing while that is being saved.
    title.select_text()
    title.press_sequentially("Trailer 2")
    with page.expect_response("**/programs/*/"):
        held[-1].continue_()
    page.unroute("**/update/")
    expect(title).to_have_value("Trailer 2")
    title.blur()
    expect(item.locator(".ic-item-header")).to_contain_text("Trailer 2")
    trailer.refresh_from_db()
    assert (trailer.title, trailer.mode) == ("Trailer 2", "loop")


def test_program_details_save_as_they_change(logged_in_page, live_server, ic_program):
    page = logged_in_page
    program = ic_program["program"]
    page.goto(f"{live_server.url}/ic/manage/programs/{program.pk}/")
    name = page.get_by_label("Name", exact=True)
    end_date = page.get_by_label("End date")
    saved_end_date = end_date.input_value()

    name.fill("Silent film week")
    expect(page.locator(".django-message", has_text="updated")).to_be_visible()
    expect(page.locator("#ic-program-header h2")).to_have_text("Silent film week")
    expect(page.locator(".breadcrumbs")).to_contain_text("Silent film week")

    # A rejected change says why and stays in the form until it can be saved.
    end_date.fill("2020-01-01")
    expect(page.locator(".django-message", has_text="can't end before")).to_be_visible()
    name.fill("Sound film week")
    end_date.fill(saved_end_date)
    expect(page.locator("#ic-program-header h2")).to_have_text("Sound film week")
    page.reload()
    expect(name).to_have_value("Sound film week")
    expect(end_date).to_have_value(saved_end_date)

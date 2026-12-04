import re

from playwright.sync_api import expect
import pytest

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
]


def test_a_new_annotation_set_can_be_created_from_the_chooser(
    logged_in_page, open_editor, demo_content
):
    page = logged_in_page
    open_editor(demo_content)
    # The menu that holds this button overlaps the button that opens it.
    page.evaluate(
        "() => document.getElementById('open-annotation-set-options-modal').click()"
    )
    page.locator("#annotation-set-view-create").click()
    page.locator("#create-annotation-set-name").fill("Fresh set")
    with page.expect_navigation():
        page.locator("#annotation-set-create-button").click()

    demo_content.refresh_from_db()
    assert demo_content.annotation_set.name == "Fresh set"


def test_the_annotation_set_chooser_resets_when_reopened(
    logged_in_page, open_editor, demo_content
):
    page = logged_in_page
    open_editor(demo_content)
    open_chooser = (
        "() => document.getElementById('open-annotation-set-options-modal').click()"
    )
    selector = page.locator("#copy-from-annotation-set-selector")
    current_set = str(demo_content.annotation_set_id)
    page.evaluate(open_chooser)
    page.locator("#annotation-set-view-copy").click()
    expect(selector).to_have_value(current_set)
    selector.select_option("")
    page.locator("#copy-from-annotation-set-name").fill("Half typed")
    page.locator("#annotation-set-copy-from-button").click()
    expect(selector).to_have_class(re.compile("invalid-input"))
    page.keyboard.press("Escape")

    page.evaluate(open_chooser)
    page.locator("#annotation-set-view-copy").click()
    expect(page.locator("#copy-from-annotation-set-name")).to_have_value("")
    expect(selector).to_have_value(current_set)
    expect(selector).not_to_have_class(re.compile("invalid-input"))


def test_subtitle_tracks_can_be_created_and_imported_from_the_chooser(
    logged_in_page, open_editor, demo_content, tmp_path
):
    page = logged_in_page
    open_editor(demo_content)
    page.locator("#annotation-panel-switch").click()

    page.locator("#subtitle-track-menu-button").click()
    page.locator("#open-subtitle-track-options-modal").click()
    page.locator("#subtitle-track-view-create").click()
    page.locator("#subtitle-track-create-name").fill("Blank track")
    page.locator("#subtitle-track-create-language").select_option(index=1)
    with page.expect_navigation():
        page.locator("#subtitle-track-create-button").click()
    expect(page.locator("#subtitle-editor-panel")).to_be_visible()
    track = demo_content.subtitle_tracks.get(name="Blank track")
    # Selecting the new track clicks the player, which would close a menu opened too early.
    expect(page.locator("#subtitles-track-selector")).to_have_value(str(track.pk))

    vtt = tmp_path / "imported.vtt"
    vtt.write_text("WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nImported cue\n")
    page.locator("#subtitle-track-menu-button").click()
    page.locator("#open-subtitle-track-options-modal").click()
    page.locator("#subtitle-track-view-import").click()
    page.locator("#subtitle-track-import-name").fill("Imported track")
    page.locator("#subtitle-track-import-language").select_option(index=1)
    page.locator("#subtitle-track-import-subtitles_file").set_input_files(vtt)
    with page.expect_navigation():
        page.locator("#subtitle-track-import-button").click()
    expect(page.locator(".editor-subtitle-cue-content")).to_have_value("Imported cue")


def test_a_rejected_subtitle_import_is_cleared_when_the_chooser_closes(
    logged_in_page, open_editor, demo_content, tmp_path
):
    page = logged_in_page
    open_editor(demo_content)
    page.locator("#annotation-panel-switch").click()
    bad_file = tmp_path / "broken.vtt"
    bad_file.write_text("not subtitles")

    page.locator("#subtitle-track-menu-button").click()
    page.locator("#open-subtitle-track-options-modal").click()
    page.locator("#subtitle-track-view-import").click()
    page.locator("#subtitle-track-import-name").fill("Rejected track")
    page.locator("#subtitle-track-import-language").select_option(index=1)
    page.locator("#subtitle-track-import-subtitles_file").set_input_files(bad_file)
    page.locator("#subtitle-track-import-button").click()
    import_form = page.locator("#subtitle-track-import-form")
    expect(import_form.locator(".errorlist")).to_be_visible()
    page.keyboard.press("Escape")

    page.locator("#subtitle-track-menu-button").click()
    page.locator("#open-subtitle-track-options-modal").click()
    page.locator("#subtitle-track-view-import").click()
    expect(page.locator("#subtitle-track-import-name")).to_have_value("")
    expect(import_form.locator(".errorlist")).to_have_count(0)

from playwright.sync_api import expect
import pytest

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
]


def _open_subtitle_menu(page):
    page.locator("#subtitle-track-menu-button").click()
    page.wait_for_selector("#subtitle-track-settings-menu", state="visible")


def test_a_track_can_be_removed_from_a_video_and_added_back(
    logged_in_page, open_editor, demo_content
):
    page = logged_in_page
    track = demo_content.subtitle_tracks.order_by("name").first()
    open_editor(demo_content)
    page.locator("#annotation-panel-switch").click()

    page.select_option("#subtitles-track-selector", str(track.pk))
    page.wait_for_selector(".editor-subtitle-cue")
    _open_subtitle_menu(page)
    page.locator("#open-remove-subtitle-track-modal").click()
    assert track.name in page.locator("#remove-subtitle-track").inner_text()
    with page.expect_navigation():
        page.locator("#remove-subtitle-track-confirm").click()
    expect(page.locator("#subtitle-editor-panel")).to_be_visible()
    open_editor(demo_content)

    assert not demo_content.subtitle_tracks.filter(pk=track.pk).exists()
    assert page.locator(f'.subtitles-track-option[value="{track.pk}"]').count() == 0

    page.locator("#annotation-panel-switch").click()
    _open_subtitle_menu(page)
    page.locator("#open-subtitle-track-options-modal").click()
    page.locator("#subtitle-track-view-existing").click()
    page.select_option("#subtitle-track-use-existing-selector", str(track.pk))
    with page.expect_navigation():
        page.locator("#subtitle-track-use-existing-button").click()
    page.wait_for_selector(".editor-subtitle-cue")

    assert demo_content.subtitle_tracks.filter(pk=track.pk).exists()
    assert page.locator("#subtitles-track-selector").input_value() == str(track.pk)


def test_deleting_a_track_takes_it_off_the_video(
    logged_in_page, open_editor, demo_content
):
    page = logged_in_page
    track = demo_content.subtitle_tracks.order_by("name").first()
    open_editor(demo_content)
    page.locator("#annotation-panel-switch").click()

    page.select_option("#subtitles-track-selector", str(track.pk))
    page.wait_for_selector(".editor-subtitle-cue")
    _open_subtitle_menu(page)
    page.locator("#open-delete-subtitle-track-modal").click()
    with page.expect_navigation():
        page.locator("#delete-subtitle-track-confirm").click()
    expect(page.locator("#subtitle-editor-panel")).to_be_visible()

    assert not demo_content.subtitle_tracks.filter(pk=track.pk).exists()


def test_a_track_can_be_renamed_and_a_taken_name_is_explained(
    logged_in_page, open_editor, demo_content
):
    from core.factories import SubtitleFactory

    page = logged_in_page
    track = demo_content.subtitle_tracks.order_by("name").first()
    taken = SubtitleFactory(
        resource=track.resource, owner=track.owner, language=track.language
    )
    open_editor(demo_content)
    page.locator("#annotation-panel-switch").click()
    page.select_option("#subtitles-track-selector", str(track.pk))
    page.wait_for_selector(".editor-subtitle-cue")

    _open_subtitle_menu(page)
    page.locator("#open-subtitle-track-edit-modal").click()
    name = page.locator("#subtitle-track-edit-name")
    name.fill(taken.name)
    page.locator("#subtitle-track-edit-save").click()
    expect(page.locator("#edit-subtitle-track-modal")).to_contain_text(
        "Choose a different name."
    )

    page.locator("#subtitle-track-edit-name").fill("Renamed track")
    with page.expect_navigation():
        page.locator("#subtitle-track-edit-save").click()
    expect(page.locator("#subtitle-editor-panel")).to_be_visible()
    track.refresh_from_db()
    assert track.name == "Renamed track"

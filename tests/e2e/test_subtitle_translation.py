import json

from playwright.sync_api import expect
import pytest

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
]


@pytest.fixture
def open_spanish_sidebar(page, settings, open_player, demo_content):
    """Open the player on Spanish subtitles, with translations answered by the test."""
    settings.LIBRETRANSLATE_URL = "http://libretranslate.invalid"
    settings.LIBRETRANSLATE_LANGUAGES = ["en", "es"]
    demo_content.default_subtitle_track = demo_content.subtitle_tracks.get(
        language__bcp47="es"
    )
    demo_content.save()

    def _translate(route):
        texts = route.request.post_data_json["texts"]
        route.fulfill(
            content_type="application/json",
            body=json.dumps({"translations": [f"English: {text}" for text in texts]}),
        )

    page.route("**/content/*/translate/", _translate)

    def _open():
        open_player(demo_content)
        page.wait_for_function("() => window.videoPlayer?.subtitleTracksReady === true")
        page.mouse.move(300, 300)
        page.locator(".subtitle-sidebar-btn").click()
        return page.locator(".subtitle-translation-panel")

    return _open


def test_viewer_translates_a_word_a_line_and_a_phrase(page, open_spanish_sidebar):
    panel = open_spanish_sidebar()
    line = page.locator(".subtitle-cue-text").first
    line_text = line.inner_text()
    words = line.locator(".subtitle-word")
    first_word = words.first.inner_text()
    english = panel.locator(".subtitle-translation-english")

    words.first.click()
    expect(english).to_have_text([f"English: {first_word}", f"English: {line_text}"])

    page.locator(".subtitle-cue-translate").nth(1).press("Enter")
    second_line = page.locator(".subtitle-cue-text").nth(1).inner_text()
    expect(english).to_have_text([f"English: {second_line}"])

    words.first.scroll_into_view_if_needed()
    end = words.nth(1).bounding_box()
    middle = end["y"] + end["height"] / 2
    page.mouse.move(end["x"] + end["width"], middle)
    page.mouse.down()
    # Selects back to the start of the line, letting go over the video.
    page.mouse.move(
        page.locator(".subtitle-sidebar").bounding_box()["x"] - 20, middle, steps=10
    )
    page.mouse.up()
    phrase = f"{first_word} {words.nth(1).inner_text()}"
    expect(english).to_have_text([f"English: {phrase}"])


def test_translation_is_not_offered_for_english_or_when_turned_off(
    page, open_spanish_sidebar, demo_content
):
    panel = open_spanish_sidebar()
    expect(panel).to_be_visible()

    page.evaluate("""() => {
        const player = window.videoPlayer;
        const english = Array.from(player.videoElem.textTracks).find((t) => t.language === 'en');
        player.setCaptionTrack(`cap-track-${english.id}-button`);
    }""")
    expect(panel).to_be_hidden()
    expect(page.locator(".subtitle-word")).to_have_count(0)

    demo_content.allow_translations = False
    demo_content.save()
    panel = open_spanish_sidebar()
    expect(page.locator(".subtitle-cue").first).to_be_visible()
    expect(panel).to_be_hidden()


def test_failed_translation_shows_a_message(page, open_spanish_sidebar):
    panel = open_spanish_sidebar()
    page.unroute("**/content/*/translate/")
    page.route("**/content/*/translate/", lambda route: route.fulfill(status=503))

    page.locator(".subtitle-word").first.click()

    expect(panel).to_contain_text("Translation is unavailable right now.")

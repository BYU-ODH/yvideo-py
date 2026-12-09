from playwright.sync_api import expect
import pytest

from tests.e2e.conftest import VIDEO_SELECTOR

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
]

# Seeded by core/dev_seed.py with an overlay and captions.
POEM_TITLE = "The Eagle (Alfred, Lord Tennyson)"

# Resolves to the HTTP status of the SVG drawn as `element`'s background, or 0 if none.
_WAVEFORM_STATUS = """async ([selector, pseudo]) => {
    const element = document.querySelector(selector);
    const match = getComputedStyle(element, pseudo).backgroundImage.match(/url\\("(.+?)"\\)/);
    if (!match || !match[1].endsWith('/waveform.svg')) return 0;
    return (await fetch(match[1])).status;
}"""


@pytest.fixture
def poem(seeded_demo_data):
    from core.models import Content

    return Content.objects.get(title=POEM_TITLE)


def test_audio_plays_over_its_waveform(page, open_player, poem):
    open_player(poem)

    assert page.evaluate(_WAVEFORM_STATUS, [VIDEO_SELECTOR, None]) == 200
    page.locator(".fullscreen-btn").click()
    page.wait_for_function(
        "(selector) => document.querySelector(selector).getBoundingClientRect().height"
        " === window.innerHeight",
        arg=VIDEO_SELECTOR,
    )
    page.keyboard.press("f")
    advanced = page.evaluate(
        """async (selector) => {
            const audio = document.querySelector(selector);
            audio.muted = true;
            const start = audio.currentTime;
            await audio.play();
            await new Promise((resolve) => setTimeout(resolve, 500));
            audio.pause();
            return audio.currentTime - start;
        }""",
        VIDEO_SELECTOR,
    )
    assert advanced > 0


def test_audio_captions_are_readable_and_clear_of_the_controls(page, open_player, poem):
    open_player(poem)
    page.evaluate(
        "(selector) => { document.querySelector(selector).currentTime = 10; }",
        VIDEO_SELECTOR,
    )

    caption = page.locator(".caption-layer > div")
    expect(caption).to_contain_text("crooked hands")
    font_size = caption.evaluate("(el) => parseFloat(getComputedStyle(el).fontSize)")
    assert font_size >= 20
    caption_bottom = caption.evaluate("(el) => el.getBoundingClientRect().bottom")
    controls_top = page.locator(".video-controls").evaluate(
        "(el) => el.getBoundingClientRect().top"
    )
    assert caption_bottom <= controls_top


def test_editor_offers_audio_tools_over_a_timeline_waveform(page, open_editor, poem):
    open_editor(poem)

    def add_button(tool):
        return page.get_by_role("button", name=f"Add new {tool} item", exact=True)

    for tool in ("Skip", "Mute", "Pause", "Clip", "Comment"):
        expect(add_button(tool)).to_have_count(1)
    for tool in ("Blur", "Blank"):
        expect(add_button(tool)).to_have_count(0)
    status = page.evaluate(
        _WAVEFORM_STATUS, [".track-row-annotations-container", "::before"]
    )
    assert status == 200

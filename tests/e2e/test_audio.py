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
    expect(page.locator(".fullscreen-btn")).to_have_count(0)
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


def test_editor_offers_audio_tools_over_a_timeline_waveform(page, open_editor, poem):
    open_editor(poem)

    def add_button(tool):
        return page.get_by_role("button", name=f"Add new {tool} item", exact=True)

    for tool in ("Skip", "Mute", "Pause", "Clip"):
        expect(add_button(tool)).to_have_count(1)
    for tool in ("Blur", "Blank", "Comment"):
        expect(add_button(tool)).to_have_count(0)
    status = page.evaluate(
        _WAVEFORM_STATUS, [".track-row-annotations-container", "::before"]
    )
    assert status == 200

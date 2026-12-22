"""On a desktop window, the whole video, its controls and the title fit without scrolling."""

import pytest

_VERTICAL_VIDEO = """
Object.defineProperty(HTMLVideoElement.prototype, 'videoWidth', {get: () => 720});
Object.defineProperty(HTMLVideoElement.prototype, 'videoHeight', {get: () => 1280});
"""


@pytest.mark.parametrize(
    "width,height,vertical",
    [(1920, 700, False), (900, 520, False), (1280, 720, True)],
    ids=["short-wide", "small", "vertical-video"],
)
def test_the_player_and_title_fit_a_desktop_window(
    page, open_player, width, height, vertical
):
    if vertical:
        page.add_init_script(_VERTICAL_VIDEO)
    open_player(viewport={"width": width, "height": height})

    bottoms = page.evaluate(
        """() => ({
            controls: document.querySelector('.video-controls').getBoundingClientRect().bottom,
            title: document.querySelector('.player-page .video-title').getBoundingClientRect().bottom,
            page: document.documentElement.scrollHeight,
        })"""
    )
    assert bottoms["controls"] <= height
    assert bottoms["title"] <= height
    assert bottoms["page"] <= height

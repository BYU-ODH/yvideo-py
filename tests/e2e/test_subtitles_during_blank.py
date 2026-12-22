"""A blank blacks out a <video> but leaves the viewer's chosen subtitles readable (#504)."""

import re

from playwright.sync_api import expect
import pytest

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
]

VTT = """WEBVTT

00:00:00.000 --> 00:00:10.000
Spoken during the blank
"""

_LOAD_BLANK_AND_TRACK = """(vtt) => window.videoPlayer.loadData({
    annotations: [
        {type: 'blank', start: 0, end: 5},
        {type: 'screenBlur', start: 0, end: 5},
    ],
    subtitles: [{id: 504, name: 'Blank test', srclang: 'en', vtt}],
})"""


def _seek(page, seconds):
    page.evaluate(
        "(t) => { document.querySelector('#video-player').currentTime = t; }", seconds
    )


def _turn_on_captions(page):
    page.locator(".captions-btn").click()
    page.locator(".caption-option.available-track").click()


def test_native_video_shows_subtitles_over_a_blank(page, open_player):
    open_player()
    page.evaluate(_LOAD_BLANK_AND_TRACK, VTT)
    page.wait_for_function("() => window.videoPlayer.subtitleTracksReady === true")
    video = page.locator(".annotation-player-container video")
    captions = page.locator(".annotation-player-container video + .caption-layer")

    page.evaluate("() => window.videoPlayer.setCaptionTrack('')")

    _seek(page, 2)
    expect(video).to_have_class(re.compile(r"\bblanked\b"))
    # The blank wins over the overlapping whole-screen blur.
    assert video.evaluate("(v) => getComputedStyle(v).filter") == "brightness(0)"
    expect(captions).to_have_text("")

    _turn_on_captions(page)
    expect(captions).to_be_visible()
    expect(captions).to_have_text("Spoken during the blank")
    video_box = video.bounding_box()
    captions_box = captions.bounding_box()
    assert video_box["x"] <= captions_box["x"]
    assert video_box["y"] <= captions_box["y"]
    assert (
        captions_box["x"] + captions_box["width"] <= video_box["x"] + video_box["width"]
    )
    assert (
        captions_box["y"] + captions_box["height"]
        <= video_box["y"] + video_box["height"]
    )

    # Past the blank the browser draws the captions itself.
    _seek(page, 7)
    expect(captions).to_be_hidden()

"""A blank blacks out the picture but leaves the viewer's chosen subtitles readable (#504)."""

import re

from playwright.sync_api import expect
import pytest

from tests.e2e.test_youtube_subtitles import _open_player as _open_youtube_player
from tests.e2e.test_youtube_subtitles import _seek
from tests.e2e.test_youtube_subtitles import _youtube_content_with_track

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
]

VTT = """WEBVTT

00:00:00.000 --> 00:00:10.000
Spoken during the blank
"""

_LOAD_BLANK_AND_TRACK = """(vtt) => window.videoPlayer.loadData({
    annotations: [{type: 'blank', start: 0, end: 5}],
    subtitles: [{id: 504, name: 'Blank test', srclang: 'en', vtt}],
})"""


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
    expect(captions).to_have_text("")

    _turn_on_captions(page)
    expect(captions).to_be_visible()
    expect(captions).to_have_text("Spoken during the blank")

    # Past the blank the browser draws the captions itself.
    _seek(page, 7)
    expect(captions).to_be_hidden()


def test_youtube_shows_subtitles_over_a_blank(
    fake_youtube, live_server, youtube_content, page
):
    _open_youtube_player(
        page, live_server, _youtube_content_with_track(youtube_content, "YouTube Blank")
    )
    page.evaluate(_LOAD_BLANK_AND_TRACK, VTT)
    page.wait_for_function("() => window.videoPlayer.subtitleTracksReady === true")
    _turn_on_captions(page)

    _seek(page, 2)
    expect(page.locator("youtube-video")).to_have_class(re.compile(r"\bblanked\b"))
    expect(page.locator("youtube-video > .caption-layer")).to_have_text(
        "Spoken during the blank"
    )
    filters = page.evaluate(
        """() => {
            const filterOf = (selector) => getComputedStyle(document.querySelector(selector)).filter;
            return {
                player: filterOf('youtube-video'),
                iframe: filterOf('youtube-video > iframe'),
                captions: filterOf('youtube-video > .caption-layer'),
            };
        }"""
    )
    assert filters == {
        "player": "none",
        "iframe": "brightness(0)",
        "captions": "none",
    }

"""Y-Video's own subtitle tracks on YouTube-backed content, run against the fake IFrame API."""

import re

from django.core.files.uploadedfile import SimpleUploadedFile
from playwright.sync_api import expect
import pytest

from core.factories import SubtitleFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
]

VTT = """WEBVTT

1
00:00:01.000 --> 00:00:03.000
Hello there

2
00:00:10.000 --> 00:00:12.000 line:90%
Second <i>line</i>
"""


def _youtube_content_with_track(youtube_content, title, **track_fields):
    content = youtube_content(title)
    track = SubtitleFactory(
        **track_fields,
        resource=content.resource,
        owner=content.playlist.owner,
        subtitles_file=SimpleUploadedFile(
            "youtube.vtt", VTT.encode("utf-8"), content_type="text/vtt"
        ),
    )
    # Content.subtitle_tracks only exists once tracks are shared per content (#597).
    if hasattr(content, "subtitle_tracks"):
        content.subtitle_tracks.add(track)
    content.default_subtitle_track = track
    content.save()
    return content


def _open_player(page, live_server, content):
    page.goto(f"{live_server.url}/login/dev/quick/")
    page.goto(f"{live_server.url}/player/{content.pk}/")
    page.wait_for_function(
        """() => window.videoPlayer?.subtitleTracksReady === true
            && document.querySelector('#video-player')._priming === false""",
        timeout=15000,
    )


def _seek(page, seconds):
    page.evaluate(
        "(t) => { document.querySelector('#video-player').currentTime = t; }", seconds
    )


def test_captions_follow_the_playhead(fake_youtube, live_server, youtube_content, page):
    _open_player(
        page,
        live_server,
        _youtube_content_with_track(youtube_content, "YouTube Captions"),
    )
    captions = page.locator(".caption-layer")

    expect(page.locator(".captions-btn-wrapper")).to_be_visible()

    _seek(page, 10.5)
    expect(captions).to_have_text("Second line")
    expect(captions.locator("i")).to_have_text("line")

    _seek(page, 5)
    expect(captions).to_have_text("")

    _seek(page, 1.5)
    expect(captions).to_have_text("Hello there")

    page.evaluate("() => window.videoPlayer.setCaptionTrack('')")
    expect(captions).to_have_text("")


def test_subtitle_sidebar_lists_and_highlights_cues(
    fake_youtube, live_server, youtube_content, page
):
    _open_player(
        page,
        live_server,
        _youtube_content_with_track(youtube_content, "YouTube Sidebar"),
    )

    page.locator(".subtitle-sidebar-btn").click()
    cues = page.locator(".subtitle-cue")
    expect(cues).to_have_count(2)
    expect(cues.nth(1)).to_contain_text("Second line")

    _seek(page, 10.5)
    expect(cues.nth(1)).to_have_class("subtitle-cue active")


def test_youtube_editor_offers_the_subtitle_editor(
    fake_youtube, live_server, youtube_content, page
):
    content = youtube_content("YouTube Subtitle Editor")

    page.goto(f"{live_server.url}/login/dev/quick/")
    page.goto(f"{live_server.url}/video-editor/{content.pk}/")
    page.wait_for_selector("#editor-annotation-panel")

    expect(page.locator("#annotation-panel-switch")).to_have_count(1)
    expect(page.locator("#subtitle-editor-panel")).to_have_count(1)


def test_replacing_tracks_keeps_captions_off(
    fake_youtube, live_server, youtube_content, page
):
    # Every subtitle save in the editor replaces the tracks; the default track must not flash on.
    _open_player(
        page, live_server, _youtube_content_with_track(youtube_content, "YouTube Off")
    )
    modes = page.evaluate(
        """async (vtt) => {
            window.videoPlayer.setCaptionTrack('');
            window.videoPlayer.loadData({subtitles: [
                {id: 2, name: 'Edited', srclang: 'en', default: true, vtt},
            ]});
            await Promise.resolve();
            return Array.from(document.querySelector('#video-player').textTracks, (t) => t.mode);
        }""",
        VTT + "\n00:00:20.000 --> 00:00:21.000\nEdited\n",
    )
    assert modes == ["disabled"]


def test_track_names_are_shown_as_text(
    fake_youtube, live_server, youtube_content, page
):
    name = '<img src=x onerror="window.injected = true">'
    content = _youtube_content_with_track(youtube_content, "YouTube Label", name=name)
    _open_player(page, live_server, content)

    option = page.locator(".caption-option.available-track")
    expect(option).to_contain_text(name)
    assert page.evaluate("() => window.injected") is None


def test_captions_show_over_a_blank(fake_youtube, live_server, youtube_content, page):
    _open_player(
        page,
        live_server,
        _youtube_content_with_track(youtube_content, "YouTube Blank"),
    )
    page.evaluate(
        """() => window.videoPlayer.loadData({annotations: [
            {type: 'blank', start: 0, end: 5},
            {type: 'screenBlur', start: 0, end: 5},
        ]})"""
    )

    _seek(page, 1.5)
    expect(page.locator("youtube-video")).to_have_class(re.compile(r"\bblanked\b"))
    expect(page.locator(".caption-layer")).to_have_text("Hello there")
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
    assert filters == {"player": "none", "iframe": "brightness(0)", "captions": "none"}

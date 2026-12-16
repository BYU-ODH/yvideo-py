"""The subtitle editor follows the active cue, including while its panel is hidden."""

from django.core.files.uploadedfile import SimpleUploadedFile
from playwright.sync_api import expect
import pytest

from core.factories import SubtitleFactory
from core.subtitle_uploads import format_subtitle_timestamp

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
]


@pytest.mark.parametrize("source", ["native", "youtube"])
def test_subtitle_editor_scrolls_to_active_cue(
    source, request, logged_in_page, live_server, demo_content, youtube_content
):
    page = logged_in_page
    content = demo_content
    if source == "youtube":
        request.getfixturevalue("fake_youtube")
        content = youtube_content("Subtitle editor cue scrolling")

    cues = [
        f"{format_subtitle_timestamp(i / 4)} --> "
        f"{format_subtitle_timestamp((i + 1) / 4)}\nCue {i + 1}\n\n"
        for i in range(16)
    ]
    track = SubtitleFactory(
        resource=content.resource,
        owner=content.playlist.owner,
        subtitles_file=SimpleUploadedFile(
            "scroll.vtt",
            ("WEBVTT\n\n" + "".join(cues)).encode(),
            content_type="text/vtt",
        ),
    )
    content.subtitle_tracks.add(track)

    page.set_viewport_size({"width": 1400, "height": 900})
    page.goto(f"{live_server.url}/video-editor/{content.pk}/")
    page.wait_for_function(
        """() => window.videoPlayer?.subtitleTracksReady &&
            document.getElementById('tick-marks-container')?.children.length &&
            !document.getElementById('video-player')._priming"""
    )
    page.locator("#annotation-panel-switch").click()
    page.locator("#subtitles-track-selector").select_option(str(track.pk))
    rows = page.locator(".editor-subtitle-cue")
    expect(rows).to_have_count(len(cues))
    page.locator("#subtitle-panel-list").evaluate(
        "(list) => { list.style.maxHeight = '140px'; }"
    )
    expect(rows.last).not_to_be_in_viewport()

    video = page.locator("#video-player")
    video.evaluate("(video) => { video.currentTime = 3.875; }")
    expect(rows.last).to_be_in_viewport()

    page.locator("#subtitle-panel-switch").click()
    video.evaluate("(video) => { video.currentTime = 0.125; }")
    page.wait_for_function(
        """(id) => Array.from(document.getElementById('video-player').textTracks)
            .find((track) => track.id === id)?.activeCues?.[0]?.text === 'Cue 1'""",
        arg=str(track.pk),
    )
    page.locator("#annotation-panel-switch").click()
    expect(rows.first).to_have_class("editor-subtitle-cue editor-subtitle-cue-active")
    expect(rows.first).to_be_in_viewport()

    rows.last.locator(".editor-subtitle-cue-content").focus()
    video.evaluate("(video) => { video.currentTime = 1.875; }")
    expect(rows.nth(7)).to_have_class("editor-subtitle-cue editor-subtitle-cue-active")
    expect(rows.nth(7)).not_to_be_in_viewport()
    expect(rows.last).to_be_in_viewport()

    video.evaluate("(video) => { video.currentTime = 5; }")
    expect(page.locator(".editor-subtitle-cue-active")).to_have_count(0)

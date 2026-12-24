from playwright.sync_api import expect
import pytest

from core.models import Content

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
]

# Deliberately asymmetric (not centered, not square) so a left/right or
# top/bottom axis mixup, or a uniform-vs-per-axis scaling bug, would show up
# as a mismatch instead of coincidentally cancelling out.
BLUR_POSITION = {
    "id": 1,
    "time": 0,
    "x": 12.5,
    "y": 30,
    "width": 22,
    "height": 14,
}


def _inject_blur_annotation(page):
    # Bypass the editor UI and load a synthetic blur annotation directly
    # through the player's public API - the geometry being tested lives
    # entirely in AnnotationPlayer/CSS, not in how the annotation was authored.
    page.evaluate(
        """(blurAnchorPoint) => {
            window.videoPlayer.loadData({
                annotations: [{
                    id: 1,
                    type: 'blur',
                    start: 0,
                    end: 999999,
                    positions: [blurAnchorPoint],
                }],
            });
            window.videoPlayer.setCurrentTime(0.1);
        }""",
        BLUR_POSITION,
    )
    page.wait_for_selector("#blur-mask-1", state="attached")


# Where an undistorted picture of the video's own shape fits inside the video element. It is the
# whole element when the layout gets the shape right, so any difference shows up as a mismatch.
# Re-derived from videoWidth/videoHeight so it doesn't depend on the player's own layout code.
_CONTENT_RECT_JS = """
    const video = document.querySelector('.annotation-player-container video');
    const v = video.getBoundingClientRect();
    let frame = {x: v.x, y: v.y, width: v.width, height: v.height};
    if (video.videoWidth > 0 && video.videoHeight > 0) {
        const scale = Math.min(v.width / video.videoWidth, v.height / video.videoHeight);
        const width = video.videoWidth * scale;
        const height = video.videoHeight * scale;
        frame = {
            x: v.x + (v.width - width) / 2,
            y: v.y + (v.height - height) / 2,
            width: width,
            height: height,
        };
    }
"""


def _video_content_rect(page):
    return page.evaluate("() => {" + _CONTENT_RECT_JS + "return frame;}")


def _blur_position_relative_to_video(page):
    # Express the blur box's on-screen geometry as a fraction of the video's *picture*, so it
    # can be compared across resizes regardless of how large the video is currently rendered.
    return page.evaluate(
        """() => {
            """
        + _CONTENT_RECT_JS
        + """
            const b = document.querySelector('#blur-mask-1').getBoundingClientRect();
            return {
                x: (b.left - frame.x) / frame.width,
                y: (b.top - frame.y) / frame.height,
                width: b.width / frame.width,
                height: b.height / frame.height,
            };
        }"""
    )


def _assert_relative_positions_match(before, after):
    assert before["x"] == pytest.approx(after["x"], abs=0.02)
    assert before["y"] == pytest.approx(after["y"], abs=0.02)
    assert before["width"] == pytest.approx(after["width"], abs=0.02)
    assert before["height"] == pytest.approx(after["height"], abs=0.02)


def _assert_annotation_box_covers_the_picture(page):
    # The load-bearing invariant of the whole feature: the annotation box is exactly the
    # visible picture, so a stored percentage means "percent of what the viewer can see".
    rects = page.evaluate(
        """() => {
            """
        + _CONTENT_RECT_JS
        + """
            const box = document.querySelector('.annotation-box').getBoundingClientRect();
            return {frame: frame, box: {x: box.x, y: box.y, width: box.width, height: box.height}};
        }"""
    )
    frame, box = rects["frame"], rects["box"]
    assert box["x"] == pytest.approx(frame["x"], abs=1)
    assert box["y"] == pytest.approx(frame["y"], abs=1)
    assert box["width"] == pytest.approx(frame["width"], abs=1)
    assert box["height"] == pytest.approx(frame["height"], abs=1)


def test_blur_annotation_stays_aligned_when_window_shrinks_in_both_directions(
    page, open_player
):
    open_player(viewport={"width": 1280, "height": 720})
    _inject_blur_annotation(page)

    before = _blur_position_relative_to_video(page)
    video_width_before = page.evaluate(
        "() => document.querySelector('.annotation-player-container video')"
        ".getBoundingClientRect().width"
    )

    # Shrink in both dimensions at once - not just narrower, but shorter too -
    # so a bug that only recomputes on one axis (e.g. width-only) would surface.
    page.set_viewport_size({"width": 500, "height": 380})
    page.wait_for_timeout(200)

    video_width_after = page.evaluate(
        "() => document.querySelector('.annotation-player-container video')"
        ".getBoundingClientRect().width"
    )
    assert video_width_after < video_width_before, (
        "video did not actually shrink with the window - this test would "
        "pass vacuously without a real resize"
    )

    after = _blur_position_relative_to_video(page)
    _assert_relative_positions_match(before, after)


def test_video_is_pillarboxed_and_blur_stays_aligned_in_fullscreen(page, open_player):
    # birds.mp4 is 16:9. A viewport proportionally *wider* than that (here
    # roughly 2.67:1) is the mirror image of the other fullscreen test: height,
    # not width, is the constraining dimension, so the picture must pillarbox
    # with bars down the left and right rather than stretching edge to edge.
    open_player(viewport={"width": 1600, "height": 600})
    _inject_blur_annotation(page)

    before = _blur_position_relative_to_video(page)

    page.locator(".fullscreen-btn").click()
    page.wait_for_function("() => !!document.fullscreenElement", timeout=2000)
    page.wait_for_timeout(300)

    frame = _video_content_rect(page)
    viewport = page.viewport_size

    # Height fills the screen; width is narrower than the screen (proving
    # this didn't just vacuously stretch edge-to-edge) and centered within it.
    assert frame["height"] == pytest.approx(viewport["height"], abs=2)
    assert frame["width"] < viewport["width"] - 2
    expected_x = (viewport["width"] - frame["width"]) / 2
    assert frame["x"] == pytest.approx(expected_x, abs=2)

    _assert_annotation_box_covers_the_picture(page)

    after = _blur_position_relative_to_video(page)
    _assert_relative_positions_match(before, after)


def test_video_is_vertically_centered_and_blur_stays_aligned_in_portrait_fullscreen(
    page, open_player
):
    # A viewport much narrower than the video's own 16:9 - e.g. a phone held
    # upright - is width-constrained, so the video letterboxes top/bottom
    # instead of filling the screen's height. The video block must be
    # centered in that leftover vertical space, not pinned to the top edge,
    # and the blur/annotation container must track the video exactly
    # regardless of where it ends up on screen.
    open_player(viewport={"width": 300, "height": 1600})
    _inject_blur_annotation(page)

    before = _blur_position_relative_to_video(page)

    page.locator(".fullscreen-btn").click()
    page.wait_for_function("() => !!document.fullscreenElement", timeout=2000)
    page.wait_for_timeout(300)

    frame = _video_content_rect(page)
    viewport = page.viewport_size

    assert frame["width"] == pytest.approx(viewport["width"], abs=2)
    assert frame["height"] < viewport["height"] - 2
    expected_y = (viewport["height"] - frame["height"]) / 2
    assert frame["y"] == pytest.approx(expected_y, abs=2), (
        "video should be vertically centered in the letterboxed space, not "
        "pinned to the top of the screen"
    )

    _assert_annotation_box_covers_the_picture(page)

    after = _blur_position_relative_to_video(page)
    _assert_relative_positions_match(before, after)


def test_blur_stays_aligned_after_exiting_fullscreen(page, open_player):
    # Fullscreen escapes the normal page flow (position: fixed, top: 0), so
    # the video's on-screen y-offset reliably differs from windowed mode
    # (which sits below the page header) regardless of viewport size - a
    # simple, non-vacuous signal that fullscreen actually engaged. Exiting
    # must put the layout back the way it was, not just drop the
    # :fullscreen styling while some other stale sizing lingers, and the
    # blur must still track the video correctly once back in the normal
    # page flow.
    open_player(viewport={"width": 1280, "height": 720})
    _inject_blur_annotation(page)

    before = _blur_position_relative_to_video(page)
    video_box_before = page.evaluate(
        "() => document.querySelector('.annotation-player-container video')"
        ".getBoundingClientRect()"
    )

    page.locator(".fullscreen-btn").click()
    page.wait_for_function("() => !!document.fullscreenElement", timeout=2000)
    page.wait_for_timeout(300)

    video_box_fullscreen = page.evaluate(
        "() => document.querySelector('.annotation-player-container video')"
        ".getBoundingClientRect()"
    )
    assert video_box_fullscreen["y"] != video_box_before["y"], (
        "video's position did not actually change on entering fullscreen - "
        "this test would pass vacuously without a real layout change to revert"
    )

    page.evaluate("() => document.exitFullscreen()")
    page.wait_for_function("() => !document.fullscreenElement", timeout=2000)
    page.wait_for_timeout(300)

    video_box_after = page.evaluate(
        "() => document.querySelector('.annotation-player-container video')"
        ".getBoundingClientRect()"
    )
    assert video_box_after["y"] == pytest.approx(video_box_before["y"], abs=2), (
        "video did not revert to its windowed position after exiting fullscreen"
    )
    assert video_box_after["width"] == pytest.approx(video_box_before["width"], abs=2)
    assert video_box_after["height"] == pytest.approx(video_box_before["height"], abs=2)

    after = _blur_position_relative_to_video(page)
    _assert_relative_positions_match(before, after)


def test_video_fills_the_screen_and_blur_stays_aligned_in_fullscreen(page, open_player):
    # birds.mp4 is exactly 16:9 (1280x720). Use a 16:9 viewport *larger* than
    # that native resolution, so "fills the screen" can be asserted as an
    # exact match (no letterboxing) while also proving the picture actually
    # scales up past its native pixel size rather than capping out at 1280px.
    open_player(viewport={"width": 2000, "height": 1125})
    _inject_blur_annotation(page)

    before = _blur_position_relative_to_video(page)

    page.locator(".fullscreen-btn").click()
    page.wait_for_function("() => !!document.fullscreenElement", timeout=2000)
    page.wait_for_timeout(300)

    frame = _video_content_rect(page)
    viewport = page.viewport_size

    assert frame["width"] == pytest.approx(viewport["width"], abs=2)
    assert frame["height"] == pytest.approx(viewport["height"], abs=2)
    assert frame["x"] == pytest.approx(0, abs=2)
    assert frame["y"] == pytest.approx(0, abs=2)
    assert frame["width"] > 1280, (
        "picture did not scale past the source's native width, so this would "
        "pass vacuously on a viewport smaller than the source"
    )

    # With no bars to leave room for, the annotation box should be flush to the video element.
    offsets = page.evaluate(
        """() => {
            const video = document.querySelector('.annotation-player-container video')
                .getBoundingClientRect();
            const box = document.querySelector('.annotation-box').getBoundingClientRect();
            return {left: box.x - video.x, top: box.y - video.y,
                    right: (video.x + video.width) - (box.x + box.width),
                    bottom: (video.y + video.height) - (box.y + box.height)};
        }"""
    )
    for side, value in offsets.items():
        assert value == pytest.approx(0, abs=1), (
            f"{side} pad of {value} with no bars to leave"
        )

    after = _blur_position_relative_to_video(page)
    _assert_relative_positions_match(before, after)


@pytest.mark.parametrize(
    "viewport",
    [
        {"width": 1600, "height": 600},
        {"width": 300, "height": 1600},
        {"width": 900, "height": 900},
    ],
    ids=["ultrawide", "portrait", "square"],
)
def test_the_picture_is_never_distorted(page, open_player, viewport):
    """The video is stretched to fill its element, so the element must be the picture's shape."""
    open_player(viewport=viewport)
    _inject_blur_annotation(page)

    measured = page.evaluate(
        """() => {
            const video = document.querySelector('.annotation-player-container video');
            const rect = video.getBoundingClientRect();
            const box = document.querySelector('.annotation-box').getBoundingClientRect();
            return {
                intrinsicRatio: video.videoWidth / video.videoHeight,
                videoRatio: rect.width / rect.height,
                boxRatio: box.width / box.height,
            };
        }"""
    )

    assert measured["videoRatio"] == pytest.approx(measured["intrinsicRatio"], rel=0.01)
    assert measured["boxRatio"] == pytest.approx(measured["intrinsicRatio"], rel=0.01)


def test_blur_radius_scales_with_the_rendered_frame(page, open_player):
    # A fixed pixel radius obscures proportionally less of the picture the larger the video is
    # rendered, so blur strength is derived from frame height instead.
    open_player(viewport={"width": 1280, "height": 720})
    _inject_blur_annotation(page)

    read_radius = """() => {
        const value = getComputedStyle(document.querySelector('#blur-mask-1')).backdropFilter;
        const match = value.match(/blur\\(([\\d.]+)px\\)/);
        return match ? parseFloat(match[1]) : null;
    }"""

    large = page.evaluate(read_radius)
    assert large, f"expected a px blur radius, got {large}"

    page.set_viewport_size({"width": 500, "height": 380})
    page.wait_for_timeout(200)
    small = page.evaluate(read_radius)

    assert small < large, (
        f"blur radius did not shrink with the frame ({small} vs {large})"
    )


def test_the_blur_glides_between_positions(page, open_player):
    """A blur with several anchor points interpolates between them rather than snapping.

    This is a safety property, not a nicety: a box that snaps to the last anchor point passed lags
    behind whatever it is covering, briefly exposing it. Interpolating is what makes a handful
    of anchor points sufficient to keep a moving subject hidden.
    """
    open_player(viewport={"width": 1280, "height": 720})

    # Two anchor points four seconds apart, moving right and growing. Every field differs so a
    # field mix-up cannot cancel out.
    page.evaluate(
        """() => {
            window.videoPlayer.loadData({
                annotations: [{
                    id: 1,
                    type: 'blur',
                    start: 0,
                    end: 999999,
                    positions: [
                        {id: 1, time: 0, x: 10, y: 20, width: 20, height: 10},
                        {id: 2, time: 4, x: 50, y: 40, width: 30, height: 20},
                    ],
                }],
            });
        }"""
    )
    page.wait_for_selector("#blur-mask-1", state="attached")

    def seek_and_measure(time):
        page.evaluate(f"() => window.videoPlayer.setCurrentTime({time})")
        # `seeking`, because `currentTime` reports the requested time while the seek is still in
        # flight - and the blur is repainted from the `seeked` handler, not from the assignment.
        page.wait_for_function(
            "(t) => { const v = document.querySelector"
            "('.annotation-player-container video');"
            " return !v.seeking && Math.abs(v.currentTime - t) < 0.2; }",
            arg=time,
            timeout=5000,
        )
        page.wait_for_timeout(200)
        return _blur_position_relative_to_video(page)

    # Exactly halfway: every field should be halfway too. Snapping would report the t=0 values
    # (0.10 / 0.20 / 0.20 / 0.10) instead.
    midpoint = seek_and_measure(2.0)
    assert midpoint["x"] == pytest.approx(0.30, abs=0.01)
    assert midpoint["y"] == pytest.approx(0.30, abs=0.01)
    assert midpoint["width"] == pytest.approx(0.25, abs=0.01)
    assert midpoint["height"] == pytest.approx(0.15, abs=0.01)

    # A quarter of the way, to prove it is genuinely proportional and not just a 50% special case.
    quarter = seek_and_measure(1.0)
    assert quarter["x"] == pytest.approx(0.20, abs=0.01)

    # Past the last anchor point the geometry holds rather than extrapolating off-frame.
    beyond = seek_and_measure(6.0)
    assert beyond["x"] == pytest.approx(0.50, abs=0.01)
    assert beyond["width"] == pytest.approx(0.30, abs=0.01)


def test_blur_stays_aligned_with_the_subtitle_sidebar_open(page, open_player):
    # Opening the sidebar shrinks the video via a margin on .video-wrapper, animated over
    # 0.3s. The annotation box has to follow it, which is why the wrapper uses `align-self: stretch`
    # (stretch fills the container minus margins) rather than an explicit width.
    open_player(viewport={"width": 1280, "height": 720})
    _inject_blur_annotation(page)

    before = _blur_position_relative_to_video(page)
    width_before = _video_content_rect(page)["width"]

    page.locator(".subtitle-sidebar-btn").click()
    page.wait_for_timeout(600)  # outlast the 0.3s margin transition

    width_after = _video_content_rect(page)["width"]
    assert width_after < width_before, (
        "the sidebar did not actually shrink the video, so this would pass vacuously"
    )

    _assert_annotation_box_covers_the_picture(page)
    _assert_relative_positions_match(before, _blur_position_relative_to_video(page))


def _simulate_iphone_safari(page):
    # iPhone Safari exposes no element Fullscreen API. The test browser does, so its absence is
    # simulated, along with a touchscreen so the page sees a phone rather than a mouse.
    page.add_init_script(
        """for (const name of ['fullscreenEnabled', 'webkitFullscreenEnabled']) {
            Object.defineProperty(Document.prototype, name, {get: () => false});
        }
        delete Element.prototype.requestFullscreen;
        delete Element.prototype.webkitRequestFullscreen;"""
    )
    cdp = page.context.new_cdp_session(page)
    cdp.send(
        "Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5}
    )
    return cdp


def _hold_phone(cdp, sideways):
    width, height = (844, 390) if sideways else (390, 844)
    cdp.send(
        "Emulation.setDeviceMetricsOverride",
        {
            "width": width,
            "height": height,
            "screenWidth": width,
            "screenHeight": height,
            "deviceScaleFactor": 3,
            "mobile": True,
            "screenOrientation": {
                "type": "landscapePrimary" if sideways else "portraitPrimary",
                "angle": 90 if sideways else 0,
            },
        },
    )


def test_player_fills_the_viewport_when_the_fullscreen_api_is_unavailable(
    page, open_player
):
    _simulate_iphone_safari(page)
    open_player(viewport={"width": 390, "height": 844})
    _inject_blur_annotation(page)

    before = _blur_position_relative_to_video(page)
    container_box = "() => document.querySelector('.annotation-player-container').getBoundingClientRect()"
    windowed = page.evaluate(container_box)

    page.locator(".fullscreen-btn").click()

    filled = page.evaluate(container_box)
    assert filled["x"] == pytest.approx(0, abs=1)
    assert filled["y"] == pytest.approx(0, abs=1)
    assert filled["width"] == pytest.approx(390, abs=1)
    assert filled["height"] == pytest.approx(844, abs=1)
    _assert_annotation_box_covers_the_picture(page)
    _assert_relative_positions_match(before, _blur_position_relative_to_video(page))

    page.locator(".fullscreen-btn").click()

    restored = page.evaluate(container_box)
    assert restored["y"] == pytest.approx(windowed["y"], abs=2)
    assert restored["height"] == pytest.approx(windowed["height"], abs=2)
    _assert_relative_positions_match(before, _blur_position_relative_to_video(page))


def _turn_subtitles_off(page):
    page.locator(".captions-btn").click()
    page.locator(".caption-option", has_text="Off").click()


def _simulate_iphone_system_player(page):
    _simulate_iphone_safari(page)
    page.add_init_script(
        """Object.defineProperty(HTMLVideoElement.prototype, 'webkitSupportsFullscreen',
            {get: () => true});
        HTMLVideoElement.prototype.webkitEnterFullscreen = () => {
            window.systemPlayerOpened = true;
        };"""
    )


@pytest.mark.parametrize(
    "restrictions, uses_system_player",
    [
        ({}, True),
        ({"allow_fast_playback": False}, False),
        ({"clips_only": True}, False),
        ({"allow_captions": False}, False),
        ({"allow_translations": False}, False),
    ],
)
def test_iphone_fullscreen_without_an_overlay_uses_the_system_player_unless_restricted(
    page, open_player, restrictions, uses_system_player
):
    _simulate_iphone_system_player(page)
    content = Content.objects.get(title="Birds Draft Discussion")
    for name, value in restrictions.items():
        setattr(content, name, value)
    content.save()
    open_player(content, viewport={"width": 390, "height": 844})

    page.locator(".fullscreen-btn").click()

    assert page.evaluate("() => !!window.systemPlayerOpened") == uses_system_player
    assert _in_any_fullscreen(page) != uses_system_player


@pytest.mark.parametrize(
    "viewport",
    [
        {"width": 375, "height": 629},
        {"width": 430, "height": 739},
        {"width": 844, "height": 390},
    ],
    ids=["upright", "large-upright", "sideways"],
)
def test_iphone_fullscreen_stays_in_the_page_while_subtitles_are_on(
    page, open_player, demo_content, viewport
):
    _simulate_iphone_system_player(page)
    demo_content.overlay = None
    demo_content.save()
    open_player(viewport=viewport)
    page.wait_for_function("() => window.videoPlayer?.subtitleTracksReady === true")

    page.locator(".subtitle-sidebar-btn").click()
    page.locator(".fullscreen-btn").click()

    assert _in_any_fullscreen(page)
    assert not page.evaluate("() => !!window.systemPlayerOpened")

    page.locator(".fullscreen-btn").click()
    page.locator(".subtitle-sidebar-close").click()
    page.locator(".fullscreen-btn").click()

    assert _in_any_fullscreen(page)
    assert not page.evaluate("() => !!window.systemPlayerOpened")

    page.locator(".fullscreen-btn").click()
    _turn_subtitles_off(page)
    page.locator(".fullscreen-btn").click()

    assert page.evaluate("() => !!window.systemPlayerOpened")


def test_choices_made_in_the_iphone_system_player_show_in_our_controls(
    page, open_player, demo_content
):
    _simulate_iphone_system_player(page)
    demo_content.overlay = None
    demo_content.save()
    open_player(viewport={"width": 844, "height": 390})
    page.wait_for_function("() => window.videoPlayer?.subtitleTracksReady === true")
    _turn_subtitles_off(page)
    expect(page.locator(".subtitle-sidebar-btn")).to_be_disabled()

    sound_on_icon = page.locator(".volume-btn").inner_html()
    page.locator(".fullscreen-btn").click()
    page.evaluate(
        """() => {
            const video = document.querySelector('#video-player');
            // What the iPhone's player changes when a speed is chosen while paused.
            video.defaultPlaybackRate = 1.5;
            video.muted = true;
            video.textTracks[0].mode = 'showing';
        }"""
    )

    expect(page.locator(".speed-text")).to_have_text("1.5x")
    expect(page.locator(".speed-option.active-value")).to_have_text("1.5x")
    assert (
        page.evaluate("() => document.querySelector('#video-player').playbackRate")
        == 1.5
    )
    expect(page.locator(".caption-option.active-value")).to_contain_text("English")
    expect(page.locator(".subtitle-sidebar-btn")).to_be_enabled()
    assert page.locator(".volume-btn").inner_html() != sound_on_icon
    expect(page.locator(".volume-slider")).to_have_value("0")


def test_turning_the_phone_sideways_enters_fullscreen_and_upright_leaves(
    page, open_player
):
    cdp = _simulate_iphone_safari(page)
    _hold_phone(cdp, sideways=False)
    open_player()
    _inject_blur_annotation(page)
    before = _blur_position_relative_to_video(page)
    in_fullscreen = (
        "document.querySelector('.annotation-player-container')"
        ".classList.contains('viewport-fullscreen')"
    )

    _hold_phone(cdp, sideways=True)
    page.wait_for_function(f"() => {in_fullscreen}", timeout=2000)
    # Compared with the page's own viewport rather than the emulated screen: if anything on the
    # page is wider than the screen, mobile Chrome widens the page to fit it.
    filled = page.evaluate(
        """() => {
            const box = document.querySelector('.annotation-player-container')
                .getBoundingClientRect();
            return {width: box.width, height: box.height,
                    viewportWidth: innerWidth, viewportHeight: innerHeight};
        }"""
    )
    assert filled["viewportWidth"] > filled["viewportHeight"], "the screen did not turn"
    assert filled["width"] == pytest.approx(filled["viewportWidth"], abs=1)
    assert filled["height"] == pytest.approx(filled["viewportHeight"], abs=1)
    _assert_relative_positions_match(before, _blur_position_relative_to_video(page))

    _hold_phone(cdp, sideways=False)
    page.wait_for_function(f"() => !{in_fullscreen}", timeout=2000)


def _simulate_android_chrome(page):
    # Orientation locking needs a real phone, so the lock is recorded rather than performed, and
    # tests emulate the rotation it would cause.
    page.add_init_script(
        """Object.defineProperty(screen.orientation, 'lock', {
            value: (target) => { window.lockedTo = target; return Promise.resolve(); },
        });"""
    )
    cdp = page.context.new_cdp_session(page)
    cdp.send(
        "Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5}
    )
    return cdp


_STREAM_SENSOR_JS = """([readings, ms]) => new Promise((resolve) => {
    // A phone's motion sensor reports continuously, so readings are streamed in order, each for
    // `ms`, stopping early if fullscreen ends.
    let i = 0;
    const started = performance.now();
    const sensor = setInterval(() => {
        const step = Math.min(Math.floor((performance.now() - started) / ms), readings.length - 1);
        window.dispatchEvent(new DeviceOrientationEvent('deviceorientation', readings[step]));
        if (!document.fullscreenElement || performance.now() - started > ms * readings.length) {
            clearInterval(sensor);
            resolve();
        }
    }, 50);
})"""
UPRIGHT = {"beta": 90, "gamma": 0}
SIDEWAYS = {"beta": 0, "gamma": 90}
TIPPED_BACK = {"beta": 50, "gamma": 3}


def _is_fullscreen(page):
    return page.evaluate("() => !!document.fullscreenElement")


def _enter_android_fullscreen_holding_the_phone_upright(page, open_player):
    cdp = _simulate_android_chrome(page)
    _hold_phone(cdp, sideways=False)
    open_player()
    page.locator(".fullscreen-btn").click()
    page.wait_for_function("() => !!document.fullscreenElement", timeout=2000)
    assert page.evaluate("() => window.lockedTo") == "landscape"
    _hold_phone(cdp, sideways=True)


def test_android_fullscreen_turns_the_screen_sideways_until_the_phone_is_held_upright(
    page, open_player
):
    _enter_android_fullscreen_holding_the_phone_upright(page, open_player)

    page.evaluate(_STREAM_SENSOR_JS, [[SIDEWAYS, UPRIGHT], 1000])

    assert not _is_fullscreen(page), (
        "holding the phone upright did not leave fullscreen"
    )


def test_android_fullscreen_waits_for_the_phone_to_be_turned(page, open_player):
    # Right after the tap the phone is still upright, before the user has turned it, and people
    # often hold it tipped back while seated.
    _enter_android_fullscreen_holding_the_phone_upright(page, open_player)

    page.evaluate(_STREAM_SENSOR_JS, [[TIPPED_BACK, UPRIGHT], 1000])

    assert _is_fullscreen(page), "fullscreen ended before the user turned the phone"


def _enter_vertical_video_fullscreen_holding_the_phone_sideways(page, open_player):
    cdp = _simulate_android_chrome(page)
    page.add_init_script(
        """Object.defineProperty(HTMLVideoElement.prototype, 'videoWidth', {get: () => 720});
        Object.defineProperty(HTMLVideoElement.prototype, 'videoHeight', {get: () => 1280});"""
    )
    _hold_phone(cdp, sideways=True)
    open_player()
    page.locator(".fullscreen-btn").click()
    page.wait_for_function("() => !!document.fullscreenElement", timeout=2000)
    assert page.evaluate("() => window.lockedTo") == "portrait"
    _hold_phone(cdp, sideways=False)
    return cdp


_IN_ANY_FULLSCREEN_JS = """() => !!document.fullscreenElement || document
    .querySelector('.annotation-player-container').classList.contains('viewport-fullscreen')"""


def _in_any_fullscreen(page):
    return page.evaluate(_IN_ANY_FULLSCREEN_JS)


def test_android_fullscreen_keeps_a_vertical_video_upright(page, open_player):
    cdp = _enter_vertical_video_fullscreen_holding_the_phone_sideways(page, open_player)
    page.wait_for_timeout(300)
    assert _is_fullscreen(page), (
        "the screen turning because of our own lock was mistaken for the user leaving"
    )

    # Leaving while still holding the phone sideways: the released lock turns the screen back.
    page.locator(".fullscreen-btn").click()
    page.wait_for_function("() => !document.fullscreenElement", timeout=2000)
    _hold_phone(cdp, sideways=True)
    page.wait_for_timeout(300)
    assert not _in_any_fullscreen(page), (
        "the screen turning back as the lock was released was mistaken for the user turning it"
    )


def test_turning_sideways_after_leaving_a_vertical_video_enters_fullscreen(
    page, open_player
):
    # Watched upright, so releasing the lock turns nothing and the user's next turn is real.
    cdp = _enter_vertical_video_fullscreen_holding_the_phone_sideways(page, open_player)
    page.locator(".fullscreen-btn").click()
    page.wait_for_function("() => !document.fullscreenElement", timeout=2000)

    page.wait_for_timeout(1200)
    _hold_phone(cdp, sideways=True)
    page.wait_for_function(_IN_ANY_FULLSCREEN_JS, timeout=2000)

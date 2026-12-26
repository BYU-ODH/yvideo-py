"""A zoomed timeline stays where it was put, with every track lined up under the ruler.

The timeline is `100 * zoomLevel` percent wide, so its pixel width follows the window - but the
browser stores a scroll position in pixels. The scroll position is therefore remembered as a
fraction of the timeline, which is what stays meaningful across a resize.

The ruler and each track are separate scroll containers, and the browser scrolls whichever one is
under the pointer. Whichever row scrolls, the others follow it, a track can never scroll past the
end of the ruler, and tracks rebuilt from server HTML start at the current zoom and scroll
position. The alignment tests compare on-screen rectangles, so a track at the wrong width and a
track at the wrong offset both show up as misaligned.

Nothing here is specific to YouTube or to long videos - it needs only a zoom level above 1, which
is why it runs on the seeded file-backed content like the rest of the editor tests.
"""

import pytest

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
]

# 1.5x per click: enough that a good deal of the timeline is off-screen and there is somewhere to
# scroll to.
ZOOM_CLICKS = 4
# Far enough in that a drift in either direction is unambiguous, and not so far that the scroll
# lands against the end stop where clamping would mask it.
SCROLL_TO_PERCENT = 30

WIDE_VIEWPORT = {"width": 1400, "height": 900}
NARROW_VIEWPORT = {"width": 900, "height": 900}


def _timeline_state(page):
    """Where the visible window starts, in both units that matter."""
    return page.evaluate(
        """() => {
            const content = document.getElementById('timeline-ticks-content');
            const total = document.getElementById('tick-marks-container');
            const duration = document.querySelector('#video-player').duration;
            const contentWidth = total.getBoundingClientRect().width;
            return {
                scrollLeft: content.scrollLeft,
                contentWidth: contentWidth,
                maxScrollLeft: content.scrollWidth - content.clientWidth,
                leftEdgeSeconds: duration * (content.scrollLeft / contentWidth),
                trackScrollLefts: [...document.getElementsByClassName('timeline-track-row-right')]
                    .map((row) => row.scrollLeft),
            };
        }"""
    )


def _zoom_and_scroll(page):
    for _ in range(ZOOM_CLICKS):
        page.locator("#zoom-in-button").click()
    # Driven through the slider's own input event, the way a user scrolls the timeline.
    page.evaluate(
        """(percent) => {
            const slider = document.getElementById('timeline-scroll-input');
            slider.value = percent;
            slider.dispatchEvent(new Event('input', {bubbles: true}));
        }""",
        SCROLL_TO_PERCENT,
    )
    page.wait_for_timeout(200)


def test_narrowing_the_window_keeps_the_same_time_on_screen(page, open_editor):
    page.set_viewport_size(WIDE_VIEWPORT)
    open_editor()
    _zoom_and_scroll(page)

    before = _timeline_state(page)
    assert before["scrollLeft"] > 0, (
        "the timeline did not scroll, so this proves nothing"
    )

    page.set_viewport_size(NARROW_VIEWPORT)
    page.wait_for_timeout(300)
    after = _timeline_state(page)

    assert after["contentWidth"] < before["contentWidth"] - 50, (
        "the timeline's pixel width did not change with the window, so a pixel-based scroll "
        "position would not have drifted and this test would pass vacuously"
    )
    assert after["leftEdgeSeconds"] == pytest.approx(
        before["leftEdgeSeconds"], abs=0.2
    ), (
        f"the visible window moved from {before['leftEdgeSeconds']:.2f}s to "
        f"{after['leftEdgeSeconds']:.2f}s when the window was resized"
    )


def test_widening_the_window_keeps_the_same_time_on_screen(page, open_editor):
    # The other direction, where the drift ran backwards: a wider window made the timeline wider
    # in pixels, so the unchanged scroll offset pointed at an earlier time.
    page.set_viewport_size(NARROW_VIEWPORT)
    open_editor()
    _zoom_and_scroll(page)

    before = _timeline_state(page)
    assert before["scrollLeft"] > 0, (
        "the timeline did not scroll, so this proves nothing"
    )

    page.set_viewport_size(WIDE_VIEWPORT)
    page.wait_for_timeout(300)
    after = _timeline_state(page)

    assert after["contentWidth"] > before["contentWidth"] + 50
    assert after["leftEdgeSeconds"] == pytest.approx(
        before["leftEdgeSeconds"], abs=0.2
    ), (
        f"the visible window moved from {before['leftEdgeSeconds']:.2f}s to "
        f"{after['leftEdgeSeconds']:.2f}s when the window was resized"
    )


def test_the_tracks_and_the_tick_strip_stay_in_step_across_a_resize(page, open_editor):
    # They are separate scroll containers kept in sync by scrollTracksToPoint. A resize that
    # repositioned only the ruler would leave items sitting under the wrong times.
    page.set_viewport_size(WIDE_VIEWPORT)
    open_editor()
    _zoom_and_scroll(page)

    page.set_viewport_size(NARROW_VIEWPORT)
    page.wait_for_timeout(300)
    after = _timeline_state(page)

    assert after["trackScrollLefts"], "no track rows were found"
    for offset in after["trackScrollLefts"]:
        assert offset == pytest.approx(after["scrollLeft"], abs=1)


def test_the_scroll_slider_reflects_where_the_timeline_actually_is(page, open_editor):
    # Zooming scrolls the timeline to centre the playhead without going near the slider, which
    # used to leave the thumb showing a position the timeline had left behind - so the next drag
    # of it jumped somewhere unrelated.
    page.set_viewport_size(WIDE_VIEWPORT)
    open_editor()
    page.evaluate("() => window.videoPlayer.setCurrentTime(20)")
    page.wait_for_timeout(200)
    for _ in range(ZOOM_CLICKS):
        page.locator("#zoom-in-button").click()
    page.wait_for_timeout(200)

    state = _timeline_state(page)
    slider_percent = page.evaluate(
        "() => parseFloat(document.getElementById('timeline-scroll-input').value)"
    )

    assert state["scrollLeft"] > 0, (
        "zooming did not scroll the timeline, so this proves nothing"
    )
    assert slider_percent == pytest.approx(
        state["scrollLeft"] / state["maxScrollLeft"] * 100, abs=1
    )


@pytest.mark.parametrize("zoom_clicks", [1, ZOOM_CLICKS])
def test_the_scroll_slider_reaches_both_ends(page, open_editor, zoom_clicks):
    page.set_viewport_size(WIDE_VIEWPORT)
    open_editor()
    for _ in range(zoom_clicks):
        page.locator("#zoom-in-button").click()

    slider = page.locator("#timeline-scroll-input")
    for key, percent in [("End", 100), ("Home", 0)]:
        slider.press(key)
        page.wait_for_timeout(200)
        state = _timeline_state(page)

        assert state["maxScrollLeft"] > 0, "the timeline must be zoomed to scroll"
        assert float(slider.input_value()) == pytest.approx(percent, abs=0.01)
        assert state["scrollLeft"] == pytest.approx(
            state["maxScrollLeft"] * percent / 100, abs=1
        )
        assert state["trackScrollLefts"], "no track rows were found"
        for offset in state["trackScrollLefts"]:
            assert offset == pytest.approx(state["scrollLeft"], abs=1)


def _misalignments(page):
    """Every track whose content does not sit exactly under the ruler's, in pixels on screen.

    Comparing on-screen rectangles covers width and scroll at once: a track zoomed to a different
    width or scrolled to a different offset puts its content somewhere the ruler's is not.
    """
    return page.evaluate(
        """() => {
            const ruler = document.getElementById('tick-marks-container').getBoundingClientRect();
            return [...document.querySelectorAll('.track-row-annotations-container')]
                .map((container) => container.getBoundingClientRect())
                .filter((track) => Math.abs(track.left - ruler.left) > 1
                    || Math.abs(track.width - ruler.width) > 1)
                .map((track) => ({left: track.left, width: track.width,
                                  rulerLeft: ruler.left, rulerWidth: ruler.width}));
        }"""
    )


def test_scrolling_one_track_by_itself_carries_the_ruler_and_the_other_tracks(
    page, open_editor
):
    # A trackpad swipe or shift+wheel over a single row scrolls only that row.
    page.set_viewport_size(WIDE_VIEWPORT)
    open_editor()
    _zoom_and_scroll(page)

    page.evaluate(
        """() => {
            const row = document.getElementsByClassName('timeline-track-row-right')[0];
            row.scrollLeft = row.scrollLeft + 150;
        }"""
    )
    page.wait_for_timeout(100)

    assert _misalignments(page) == []


def test_scrolling_the_ruler_by_itself_carries_the_tracks(page, open_editor):
    # A trackpad swipe or shift+wheel over the ruler scrolls only the ruler.
    page.set_viewport_size(WIDE_VIEWPORT)
    open_editor()
    _zoom_and_scroll(page)

    page.evaluate(
        "() => { document.getElementById('timeline-ticks-content').scrollLeft -= 150; }"
    )
    page.wait_for_timeout(100)

    assert _misalignments(page) == []


def test_a_track_cannot_scroll_past_the_end_of_the_ruler(page, open_editor):
    # An item overhanging the end of its track makes that row scrollable further than the ruler.
    page.set_viewport_size(WIDE_VIEWPORT)
    open_editor()
    _zoom_and_scroll(page)

    page.evaluate(
        """() => {
            const container = document.querySelector('.track-row-annotations-container');
            const overhang = document.createElement('div');
            overhang.style.cssText = 'position: absolute; left: 100%; width: 400px; height: 1px;';
            container.appendChild(overhang);
            container.parentElement.scrollLeft = container.parentElement.scrollWidth;
        }"""
    )
    page.wait_for_timeout(100)

    assert _misalignments(page) == []


def test_a_track_added_while_zoomed_lines_up_with_the_ruler(page, open_editor):
    # Adding a track rebuilds every row from server HTML, which knows nothing of the zoom or the
    # scroll position.
    page.set_viewport_size(WIDE_VIEWPORT)
    open_editor()
    _zoom_and_scroll(page)
    track_count = page.locator(".track-row").count()

    page.locator("#timeline-new-track-button").click()
    page.locator("#new-track-name").fill("Added while zoomed")
    page.locator("#new-track-save-button").click()
    page.wait_for_function(
        "(count) => document.querySelectorAll('.track-row').length > count",
        arg=track_count,
    )

    assert _timeline_state(page)["scrollLeft"] > 0
    assert _misalignments(page) == []


# A blur seeks again once its form has reloaded after the save.
@pytest.mark.parametrize("annotation_type", ["mute", "blur"])
def test_resizing_an_item_away_from_the_playhead_keeps_it_on_screen(
    page, open_editor, annotation_type
):
    page.set_viewport_size(WIDE_VIEWPORT)
    open_editor()
    for _ in range(ZOOM_CLICKS):
        page.locator("#zoom-in-button").click()

    item = page.locator(f'.track-item[data-annotation-type="{annotation_type}"]').first
    handle = item.locator(".resize-handle-right")
    handle.evaluate(
        """(el) => {
            const ruler = document.getElementById('timeline-ticks-content');
            const view = ruler.getBoundingClientRect();
            ruler.scrollLeft += el.getBoundingClientRect().left - (view.left + view.width / 2);
        }"""
    )
    page.wait_for_timeout(200)
    before = _timeline_state(page)["scrollLeft"]
    assert before > 0, "the timeline did not scroll, so this proves nothing"
    original_end = item.get_attribute("data-end")

    box = handle.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 60, y, steps=6)
    page.wait_for_timeout(200)
    page.mouse.up()
    page.wait_for_timeout(500)

    assert item.get_attribute("data-end") != original_end, "the resize did not happen"
    assert _timeline_state(page)["scrollLeft"] == pytest.approx(before, abs=2)


@pytest.mark.parametrize(
    "target",
    [
        '.track-item[data-annotation-type="mute"] .track-item-content',
        # Of a blur that isn't selected, which seeks again once its form has loaded.
        ".blur-anchor-point-dot",
    ],
)
def test_clicking_in_the_timeline_leaves_it_in_place(page, open_editor, target):
    page.set_viewport_size(WIDE_VIEWPORT)
    open_editor()
    for _ in range(ZOOM_CLICKS):
        page.locator("#zoom-in-button").click()
    element = page.locator(target).first
    # Off-center, so a timeline that centers on the click visibly moves.
    element.evaluate(
        """(el) => {
            const ruler = document.getElementById('timeline-ticks-content');
            const view = ruler.getBoundingClientRect();
            ruler.scrollLeft += el.getBoundingClientRect().left - (view.left + view.width / 5);
        }"""
    )
    page.wait_for_timeout(200)
    before = _timeline_state(page)["scrollLeft"]
    assert before > 0, "the timeline did not scroll, so this proves nothing"

    # Not element.click(), which scrolls a wide item into view by itself.
    box = element.bounding_box()
    page.mouse.click(box["x"] + min(40, box["width"] / 2), box["y"] + box["height"] / 2)
    page.wait_for_selector("#existing-item-form")
    page.wait_for_timeout(500)

    assert page.evaluate("() => window.videoPlayer.videoElem.currentTime") > 0
    assert _timeline_state(page)["scrollLeft"] == pytest.approx(before, abs=2)


def test_picking_an_item_in_the_panel_scrolls_the_timeline_to_it(page, open_editor):
    page.set_viewport_size(WIDE_VIEWPORT)
    open_editor()
    for _ in range(ZOOM_CLICKS):
        page.locator("#zoom-in-button").click()

    page.evaluate("() => document.querySelector('[id^=mute-panel-item-]').click()")
    page.wait_for_selector("#existing-item-form")
    page.wait_for_timeout(500)

    offset_from_center = page.evaluate(
        """() => {
            const view = document.getElementById('timeline-ticks-content').getBoundingClientRect();
            const item = document.querySelector('.track-item[data-annotation-type="mute"]');
            return item.getBoundingClientRect().left - (view.left + view.width / 2);
        }"""
    )
    assert offset_from_center == pytest.approx(0, abs=5)


def _follow_position(page):
    return page.evaluate(
        "async () => (await import('/static/js/editor.js')).FOLLOW_POSITION"
    )


def _play_from(page, position):
    """Play briefly with the playhead starting `position` of the way across the window.

    Returns, as fractions of the window's width: where the playhead was drawn at each frame, where
    it belongs once paused, and how far it travelled along the timeline.
    """
    return page.evaluate(
        """async (position) => {
            const player = window.videoPlayer;
            const video = player.videoElem;
            const ruler = document.getElementById('timeline-ticks-content');
            const width = document.getElementById('tick-marks-container').getBoundingClientRect().width;
            const scrubber = document.getElementById('editor-scrubber');
            const playheadX = () => (video.currentTime / video.duration) * width;
            const nextFrame = () => new Promise(requestAnimationFrame);
            video.muted = true;
            player.annotations = [];
            const landed = new Promise((done) => video.addEventListener('seeked', done, {once: true}));
            player.setCurrentTime(video.duration * 0.4);
            await landed;
            ruler.scrollLeft = playheadX() - ruler.clientWidth * position;
            await new Promise((done) => setTimeout(done, 200));

            const startX = playheadX();
            const positions = [];
            player.play();
            while (video.currentTime < video.duration * 0.4 + 0.7) {
                await nextFrame();
                positions.push(new DOMMatrix(getComputedStyle(scrubber).transform).e / ruler.clientWidth);
            }
            player.pause();
            return {
                positions,
                paused: (playheadX() - ruler.scrollLeft) / ruler.clientWidth,
                travelled: (playheadX() - startX) / ruler.clientWidth,
            };
        }""",
        position,
    )


def test_the_playhead_holds_still_at_the_follow_position(page, open_editor):
    page.set_viewport_size(WIDE_VIEWPORT)
    open_editor()
    for _ in range(ZOOM_CLICKS):
        page.locator("#zoom-in-button").click()

    follow_position = _follow_position(page)
    run = _play_from(page, follow_position - 0.02)

    assert run["travelled"] > 0.05, "the video barely played, so this proves nothing"
    assert run["paused"] == pytest.approx(follow_position, abs=0.02)
    # Once there it holds still, without even a fraction of a pixel of shake.
    held = run["positions"][len(run["positions"]) // 2 :]
    assert held == pytest.approx([follow_position] * len(held), abs=0.0001)
    assert _misalignments(page) == []


def test_a_playhead_past_the_follow_position_eases_back(page, open_editor):
    page.set_viewport_size(WIDE_VIEWPORT)
    open_editor()
    for _ in range(ZOOM_CLICKS):
        page.locator("#zoom-in-button").click()

    run = _play_from(page, 0.95)

    assert 0.05 < run["travelled"] < 0.25, "expected to stop partway back"
    # Scrolling at twice the playhead's speed carries it left as fast as it plays to the right.
    assert run["paused"] == pytest.approx(0.95 - run["travelled"], abs=0.03)
    # The playhead moves right until following begins, which can take a frame or two.
    turning_point = run["positions"].index(max(run["positions"]))
    assert turning_point <= 3, "following began late"
    drift = run["positions"][turning_point:]
    assert drift == sorted(drift, reverse=True), "it shook"
    assert _misalignments(page) == []


def test_slow_scrolling_glides_instead_of_ticking(page, open_editor):
    page.set_viewport_size(WIDE_VIEWPORT)
    open_editor()
    for _ in range(ZOOM_CLICKS):
        page.locator("#zoom-in-button").click()
    _play_from(page, _follow_position(page) - 0.02)

    # Slow enough that the timeline moves less than a pixel per frame, as it does on a long video.
    steps = page.evaluate(
        """async () => {
            const player = window.videoPlayer;
            const ruler = document.getElementById('tick-marks-container');
            const nextFrame = () => new Promise(requestAnimationFrame);
            player.videoElem.playbackRate = 0.0625;
            player.play();
            await new Promise((done) => setTimeout(done, 500));
            const steps = [];
            let previous = ruler.getBoundingClientRect().left;
            for (let i = 0; i < 60; i++) {
                await nextFrame();
                const left = ruler.getBoundingClientRect().left;
                steps.push(previous - left);
                previous = left;
            }
            player.pause();
            return steps;
        }"""
    )

    assert sum(steps) > 5, "the timeline barely scrolled, so this proves nothing"
    # Whole-pixel scrolling would alternate between standing still and moving a full pixel.
    gliding = [step for step in steps if 0.1 < step < 0.9]
    assert len(gliding) > len(steps) * 0.8


def test_narrowing_the_window_during_playback_keeps_the_timeline_in_view(
    page, open_editor
):
    page.set_viewport_size(WIDE_VIEWPORT)
    open_editor()
    page.evaluate(
        """async () => {
            const player = window.videoPlayer;
            const video = player.videoElem;
            video.muted = true;
            player.annotations = [];
            const landed = new Promise((done) => video.addEventListener('seeked', done, {once: true}));
            player.setCurrentTime(video.duration * 0.7);
            await landed;
            player.play();
        }"""
    )
    page.wait_for_timeout(300)
    page.set_viewport_size(NARROW_VIEWPORT)
    page.wait_for_timeout(500)

    state = page.evaluate(
        """() => {
            const view = document.getElementById('timeline-ticks-content').getBoundingClientRect();
            const contents = document.getElementById('tick-marks-container').getBoundingClientRect();
            return {playing: !window.videoPlayer.videoElem.paused, offset: contents.left - view.left};
        }"""
    )
    assert state["playing"], "the video stopped, so this proves nothing"
    assert state["offset"] == pytest.approx(0, abs=1)


def test_the_timeline_comes_to_rest_at_the_end_of_the_video(page, open_editor):
    page.set_viewport_size(WIDE_VIEWPORT)
    open_editor()
    for _ in range(2):
        page.locator("#zoom-in-button").click()

    # Slowly, from just before the timeline runs out, so that it settles while still playing.
    run = page.evaluate(
        """async (followPosition) => {
            const player = window.videoPlayer;
            const video = player.videoElem;
            const contents = document.getElementById('tick-marks-container');
            const view = document.getElementById('timeline-ticks-content');
            const position = () => view.getBoundingClientRect().left - contents.getBoundingClientRect().left;
            const nextFrame = () => new Promise(requestAnimationFrame);
            video.muted = true;
            player.annotations = [];
            video.playbackRate = 0.2;
            const visibleSeconds = video.duration * view.clientWidth
                / contents.getBoundingClientRect().width;
            const runsOutAt = video.duration - visibleSeconds * (1 - followPosition);
            const landed = new Promise((done) => video.addEventListener('seeked', done, {once: true}));
            player.setCurrentTime(runsOutAt - 0.12);
            await landed;
            const playheadX = (video.currentTime / video.duration)
                * contents.getBoundingClientRect().width;
            view.scrollLeft = playheadX - view.clientWidth * followPosition;
            await new Promise((done) => setTimeout(done, 200));

            const positions = [];
            player.play();
            while (video.currentTime < runsOutAt + 0.6) {
                await nextFrame();
                positions.push(position());
            }
            player.pause();
            return {positions, end: view.scrollWidth - view.clientWidth};
        }""",
        _follow_position(page),
    )

    positions = run["positions"]
    assert positions[-1] > positions[0], "the timeline never moved"
    assert positions[-1] == pytest.approx(run["end"], abs=1)
    assert positions == sorted(positions), "it moved backward"


def _watch_scroll(page, action):
    """Run `action` and return the timeline's scroll position at each frame of the next second."""
    return page.evaluate(
        """async (action) => {
            const ruler = document.getElementById('timeline-ticks-content');
            const positions = [ruler.scrollLeft];
            new Function(action)();
            const start = performance.now();
            while (performance.now() - start < 1000) {
                await new Promise(requestAnimationFrame);
                positions.push(ruler.scrollLeft);
            }
            window.videoPlayer.pause();
            return positions;
        }""",
        action,
    )


def _assert_glided(positions):
    moves = [abs(b - a) for a, b in zip(positions, positions[1:])]
    distance = abs(positions[-1] - positions[0])
    assert distance > 300, "the timeline barely moved, so this proves nothing"
    assert max(moves) < distance * 0.75, "it jumped"


def test_picking_an_item_in_the_panel_glides_to_it(page, open_editor):
    page.set_viewport_size(WIDE_VIEWPORT)
    open_editor()
    _zoom_and_scroll(page)
    page.locator("#timeline-scroll-input").press("End")
    page.wait_for_timeout(200)

    positions = _watch_scroll(
        page, "document.querySelector('[id^=mute-panel-item-]').click()"
    )

    _assert_glided(positions)
    assert _misalignments(page) == []


def test_playing_with_the_playhead_off_screen_glides_to_it(page, open_editor):
    page.set_viewport_size(WIDE_VIEWPORT)
    open_editor()
    for _ in range(ZOOM_CLICKS):
        page.locator("#zoom-in-button").click()
    page.evaluate(
        "() => window.videoPlayer.setCurrentTime(window.videoPlayer.videoElem.duration * 0.6)"
    )
    page.wait_for_timeout(500)
    page.locator("#timeline-scroll-input").press("Home")
    page.wait_for_timeout(200)

    positions = _watch_scroll(
        page,
        "const p = window.videoPlayer; p.annotations = []; p.videoElem.muted = true; p.play();",
    )

    _assert_glided(positions)
    assert _misalignments(page) == []


def test_scrolling_by_hand_interrupts_a_glide(page, open_editor):
    page.set_viewport_size(WIDE_VIEWPORT)
    open_editor()
    _zoom_and_scroll(page)

    left = page.evaluate(
        """async () => {
            const player = window.videoPlayer;
            const ruler = document.getElementById('timeline-ticks-content');
            const landed = new Promise((done) =>
                player.videoElem.addEventListener('seeked', done, {once: true}));
            player.setCurrentTime(player.videoElem.duration * 0.8);
            await landed;
            await new Promise(requestAnimationFrame);
            ruler.scrollLeft = 100;
            await new Promise((done) => setTimeout(done, 500));
            return ruler.scrollLeft;
        }"""
    )

    assert left == pytest.approx(100, abs=1)

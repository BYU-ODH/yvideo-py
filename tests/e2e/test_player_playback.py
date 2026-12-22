from playwright.sync_api import expect
import pytest

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
]


def _spoof_as(page, live_server, search_text):
    # Log in as the admin (the only account dev-quick-login can authenticate
    # as), then drive the real "Act for" UI to start spoofing another user -
    # exactly how this happens in production. This also reproduces the exact
    # condition behind the regression below: header.html only renders the
    # CSRF-token-bearing spoof form for admins who are *not* currently
    # spoofing, so once spoofing starts, that input disappears from the page.
    page.goto(f"{live_server.url}/")

    page.locator("#spoof-user-input").fill(search_text)
    option = page.locator("#spoof-user-select option[value]").first
    option.wait_for(state="attached", timeout=3000)
    page.locator("#spoof-user-select").select_option(
        value=option.get_attribute("value")
    )
    page.locator("#spoof-user-submit").click()


def _assert_video_plays(page, console_errors):
    video = page.locator(".annotation-player-container video")
    expect(video).to_be_visible()

    page.wait_for_function(
        """() => {
            const video = document.querySelector('.annotation-player-container video');
            return video && !isNaN(video.duration) && video.duration > 0;
        }""",
        timeout=5000,
    )

    advanced = page.evaluate(
        """async () => {
            const video = document.querySelector('.annotation-player-container video');
            video.muted = true;
            const startTime = video.currentTime;
            await video.play();
            await new Promise((resolve) => setTimeout(resolve, 500));
            video.pause();
            return video.currentTime - startTime;
        }"""
    )

    assert advanced > 0, "video did not advance during playback"
    assert not console_errors, f"unexpected page errors: {console_errors}"


def test_video_can_be_played_on_the_player_page(page, open_player):
    console_errors = []
    page.on("pageerror", lambda exc: console_errors.append(str(exc)))

    open_player()

    _assert_video_plays(page, console_errors)


def test_viewer_mute_holds_outside_a_mute_annotation(page, open_player):
    open_player()

    page.evaluate(
        """async () => {
            const player = window.videoPlayer;
            player.annotations = [{ id: 1, type: 'mute', start: 1000, end: 1001 }];
            await player.videoElem.play();
        }"""
    )
    page.keyboard.press("m")
    page.wait_for_timeout(300)

    assert page.evaluate("() => window.videoPlayer.videoElem.muted")


def test_play_resumes_from_the_exact_start_of_a_pause(page, open_player):
    open_player()
    page.evaluate(
        """() => {
            const player = window.videoPlayer;
            player.videoElem.muted = true;
            // Two at one moment, so that neither can set the other off again.
            player.annotations = [1, 2].map((id) => ({ id, type: 'pause', start: 2, end: 2 }));
            player.setCurrentTime(2);
        }"""
    )
    page.wait_for_function(
        "() => !window.videoPlayer.videoElem.seeking && window.videoPlayer.videoElem.currentTime === 2"
    )

    page.locator(".play-pause-btn").click()
    page.wait_for_function(
        "() => window.videoPlayer.videoElem.currentTime > 2.3", timeout=5000
    )

    # Coming back to the pause stops the video again.
    page.evaluate("() => window.videoPlayer.setCurrentTime(2)")
    page.wait_for_function("() => window.videoPlayer.videoElem.paused", timeout=5000)
    assert page.evaluate("() => window.videoPlayer.videoElem.currentTime") < 2.3


def _play_past_a_pause_with_slow_frames(page, start_time, extra_annotations=()):
    """Play over a pause at 2 seconds while the browser paints every 100 ms."""
    page.evaluate(
        """async ([startTime, extraAnnotations]) => {
            window.requestAnimationFrame = (callback) =>
                setTimeout(() => callback(performance.now()), 100);
            window.cancelAnimationFrame = clearTimeout;
            const player = window.videoPlayer;
            const video = player.videoElem;
            video.muted = true;
            player.annotations = [
                ...extraAnnotations,
                { id: 1, type: 'pause', start: 2, end: 2, message: 'Discuss.' },
            ];
            const seeked = new Promise((resolve) =>
                video.addEventListener('seeked', resolve, { once: true }));
            video.currentTime = startTime;
            await seeked;
            await video.play();
        }""",
        [start_time, list(extra_annotations)],
    )


def test_a_pause_stops_the_video_when_frames_are_slow(page, open_player):
    open_player()
    # Several approaches, because a slow frame can land on the pause by luck.
    for start_time in (1.5, 1.53, 1.56, 1.59):
        _play_past_a_pause_with_slow_frames(page, start_time)
        page.wait_for_function(
            "() => window.videoPlayer.messageIsShowing", timeout=3000
        )
        assert page.evaluate("() => window.videoPlayer.videoElem.currentTime") < 2.5

        page.locator(".play-pause-btn").click()
        page.wait_for_function(
            "() => window.videoPlayer.videoElem.currentTime > 2.7", timeout=5000
        )
        page.evaluate("() => window.videoPlayer.pause()")


def test_skipping_over_a_pause_does_not_stop_the_video(page, open_player):
    open_player()
    _play_past_a_pause_with_slow_frames(
        page, 1.3, [{"id": 2, "type": "skip", "start": 1.6, "end": 2.4}]
    )
    page.wait_for_function(
        "() => window.videoPlayer.videoElem.currentTime > 2.8", timeout=5000
    )
    assert not page.evaluate("() => window.videoPlayer.messageIsShowing")


def test_player_time_indicator_includes_hundredths(page, open_player):
    open_player()

    displayed = page.evaluate(
        """() => {
            window.videoPlayer.state.currentTime = 3.456;
            window.videoPlayer.updateTimeDisplay();
            return document.querySelector('.play-time').textContent;
        }"""
    )

    current, duration = displayed.split(" / ")
    assert current == "0:00:03.46"
    assert duration.count(":") == 2
    assert len(duration.rsplit(".", 1)[-1]) == 2


def test_video_can_be_played_by_a_spoofed_non_admin_user(
    logged_in_page, live_server, demo_content
):
    # Regression coverage: player-wrapper.js used to fetch the CSRF token from a
    # `[name=csrfmiddlewaretoken]` form input that only exists on the page for admins who
    # aren't spoofing (see header.html's "Act for" form). A regular student or instructor
    # in production has no such input anywhere on the page, so
    # `document.querySelector(...).value` threw and the player never initialized.
    #
    # That viewer state used to be reachable by spoofing, but the spoof warning's "Stop"
    # control is now a CSRF-protected form, so every page a test can reach carries a token
    # input. Rather than depend on a page that happens to lack one, strip them all before
    # any page script runs: the observer fires during parsing, while the deferred module
    # that boots the player runs only after parsing finishes.
    page = logged_in_page
    console_errors = []
    page.on("pageerror", lambda exc: console_errors.append(str(exc)))
    page.add_init_script(
        """
        new MutationObserver(() => {
          document.querySelectorAll('[name=csrfmiddlewaretoken]')
                  .forEach((input) => input.remove());
        }).observe(document, {childList: true, subtree: true});
        """
    )

    # Not open_player: that fixture waits for window.videoPlayer, which is exactly what the
    # regression prevented from ever being set. Waiting on it here would turn the bug this test
    # exists to catch into a timeout in the bootstrap instead of the assertion below.
    _spoof_as(page, live_server, "Alice")
    page.goto(f"{live_server.url}/player/{demo_content.pk}/")

    assert not page.locator("[name=csrfmiddlewaretoken]").count(), (
        "test no longer reproduces the regression: a csrfmiddlewaretoken "
        "input survived on the page the player booted against"
    )

    _assert_video_plays(page, console_errors)


def test_subtitle_sidebar_button_plays_from_its_cue(page, open_player):
    open_player()
    page.wait_for_function("() => window.videoPlayer.subtitleTracksReady === true")
    page.evaluate(
        """() => {
            const player = window.videoPlayer;
            player.videoElem.muted = true;
            player.loadData({
                annotations: [
                    { id: 1, type: 'pause', start: 1, end: 1, message: 'Think about this' },
                ],
                subtitles: [{
                    id: 1, name: 'English', srclang: 'en', default: true,
                    vtt: 'WEBVTT\\n\\n00:00:03.000 --> 00:00:05.000\\nThird second\\n',
                }],
            });
            player.setCurrentTime(1);
        }"""
    )
    message = page.get_by_text("Think about this")
    expect(message).to_be_visible()

    page.locator(".subtitle-sidebar-btn").click()
    page.get_by_role("button", name="Play from 0:03").click()

    page.wait_for_function(
        "() => window.videoPlayer.videoElem.currentTime > 3.3", timeout=5000
    )
    expect(message).to_be_hidden()


def test_pause_message_shown_twice_does_not_cover_the_playing_video(page, open_player):
    open_player()
    page.evaluate(
        """() => {
            const player = window.videoPlayer;
            player.videoElem.muted = true;
            player.loadData({
                annotations: [
                    { id: 1, type: 'pause', start: 1, end: 1, message: 'Think about this' },
                ],
            });
            player.setCurrentTime(1);
        }"""
    )
    message = page.get_by_text("Think about this")
    expect(message).to_be_visible()
    message_box = page.locator(".annotation-box-showing-message")
    expect(message_box).to_have_count(1)

    page.keyboard.press("ArrowRight")
    page.wait_for_function("() => window.videoPlayer.state.currentTime > 1.05")
    page.keyboard.press("ArrowLeft")
    page.wait_for_function("() => window.videoPlayer.state.currentTime < 1.05")
    expect(message_box).to_have_text("Think about this")

    page.locator(".play-pause-btn").click()
    page.wait_for_function("() => window.videoPlayer.videoElem.currentTime > 1.3")
    expect(message_box).to_have_count(0)

"""The IC controller driving a separate output window."""

from playwright.sync_api import expect
import pytest

from ic.testing import FFMPEG_AVAILABLE

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(
        not FFMPEG_AVAILABLE, reason="needs ffmpeg to make playable videos"
    ),
]

OUTPUT_TIME = "() => window.icOutputPlayer.getCurrentTime()"


def open_output(page):
    with page.expect_popup() as popup_info:
        page.locator("#ic-open-output").click()
    output = popup_info.value
    output.wait_for_load_state()
    expect(page.locator("#ic-output-status")).to_contain_text(
        "Projection window connected", timeout=5000
    )
    return output


def test_controller_drives_the_output_window(logged_in_page, live_server, ic_program):
    page = logged_in_page
    page.goto(f"{live_server.url}/ic/program/{ic_program['program'].pk}/")
    expect(page.locator("#ic-now-title")).to_have_text("Nothing loaded")
    output = open_output(page)

    # The output shows the IC lockup, and nothing else, until something plays.
    expect(output.locator("#ic-idle")).to_have_class("ic-idle ic-visible")
    expect(output.locator(".video-controls")).to_be_hidden()

    # Space starts the first item: the looping announcement.
    page.bring_to_front()
    page.locator("body").click()
    page.keyboard.press(" ")
    expect(page.locator("#ic-now-title")).to_have_text("Pre-show announcements")
    output.wait_for_function(
        "() => !document.getElementById('video-player').paused", timeout=8000
    )
    assert output.evaluate("() => document.getElementById('video-player').loop") is True
    # The operator's set-up hint never shows over a film.
    expect(output.locator("#ic-fullscreen-hint")).to_be_hidden()

    # N advances to the feature, which loads its annotations and its VTT track.
    page.keyboard.press("n")
    expect(page.locator("#ic-now-title")).to_have_text("Amélie")
    output.wait_for_function(
        "() => window.icOutputPlayer.annotations.length > 0 && !document.getElementById('video-player').paused",
        timeout=8000,
    )
    assert (
        output.evaluate("() => document.getElementById('video-player').loop") is False
    )
    assert (
        output.evaluate(
            "() => document.getElementById('video-player').textTracks.length"
        )
        == 1
    )

    # The skip (1 s → 4 s) is honoured, exactly as in the normal player.
    output.evaluate(
        "() => { const v = document.getElementById('video-player'); v.muted = true; }"
    )
    page.evaluate("() => window.icControl.send('seek', { time: 0.8 })")
    output.wait_for_function(f"() => ({OUTPUT_TIME})() >= 3.9", timeout=5000)

    # The controller shows what the output reports.
    expect(page.locator("#ic-time")).not_to_have_text("0:00:00", timeout=3000)

    # Emergency blank covers the projector immediately.
    page.keyboard.press("b")
    expect(output.locator("#ic-blank")).to_be_visible()
    expect(page.locator("#ic-blank")).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("b")
    expect(output.locator("#ic-blank")).to_be_hidden()


def test_controller_notices_a_lost_output_and_can_resume(
    logged_in_page, live_server, ic_program
):
    page = logged_in_page
    page.goto(f"{live_server.url}/ic/program/{ic_program['program'].pk}/")
    output = open_output(page)
    page.locator("[data-ic-load='1']").click()
    page.locator("#ic-play-pause").click()
    output.wait_for_function(
        "() => !document.getElementById('video-player').paused", timeout=8000
    )
    output.close()
    expect(page.locator("#ic-output-lost")).to_be_visible(timeout=5000)

    with page.expect_popup() as popup_info:
        page.locator("#ic-reopen-output").click()
    reopened = popup_info.value
    reopened.wait_for_load_state()
    reopened.wait_for_function(
        "() => window.icOutputPlayer && document.getElementById('video-player').currentSrc.includes('/media/')",
        timeout=8000,
    )
    expect(page.locator("#ic-output-lost")).to_be_hidden(timeout=5000)


def test_open_output_and_reloading_the_controller_leave_a_film_alone(
    logged_in_page, live_server, ic_program
):
    page = logged_in_page
    page.goto(f"{live_server.url}/ic/program/{ic_program['program'].pk}/")
    output = open_output(page)
    page.locator("[data-ic-load='1']").click()
    page.locator("#ic-play-pause").click()
    output.wait_for_function(
        "() => !document.getElementById('video-player').paused", timeout=8000
    )
    page.keyboard.press("m")
    expect(page.locator("#ic-mute")).to_have_attribute("aria-pressed", "true")

    # "Open projection window" while a film plays must not reload the projector window.
    output.evaluate("() => { window.stillTheSamePage = true; }")
    page.locator("#ic-open-output").click()
    page.wait_for_timeout(500)
    assert output.evaluate("() => window.stillTheSamePage") is True

    # Reloading the controller adopts the output's settings instead of resetting them.
    page.reload()
    expect(page.locator("#ic-mute")).to_have_attribute("aria-pressed", "true")
    assert output.evaluate("() => document.getElementById('video-player').muted")
    assert output.evaluate("() => window.stillTheSamePage") is True


def test_play_resumes_after_seeking_to_the_exact_start_of_a_pause(
    logged_in_page, live_server, ic_program
):
    page = logged_in_page
    page.goto(f"{live_server.url}/ic/program/{ic_program['program'].pk}/")
    output = open_output(page)
    page.locator("[data-ic-load='0']").click()
    page.locator("#ic-play-pause").click()
    # Once the film advances its own data has loaded, and can't replace the pause added below.
    output.wait_for_function(
        "() => window.icOutputPlayer.getCurrentTime() > 0.1", timeout=8000
    )
    output.evaluate(
        "() => { window.icOutputPlayer.annotations = [{ id: 1, type: 'pause', start: 2, end: 2 }]; }"
    )
    page.evaluate("() => window.icControl.send('seek', { time: 2 })")
    output.wait_for_function("() => document.getElementById('video-player').paused")
    # The button pauses rather than plays until the output has reported that it stopped.
    expect(page.locator("#ic-play-pause")).to_have_text("Play")

    page.locator("#ic-play-pause").click()
    output.wait_for_function(
        "() => window.icOutputPlayer.getCurrentTime() > 2.3", timeout=5000
    )


def test_sound_returns_when_the_operator_unmutes_during_a_mute_annotation(
    logged_in_page, live_server, ic_program
):
    page = logged_in_page
    page.goto(f"{live_server.url}/ic/program/{ic_program['program'].pk}/")
    output = open_output(page)
    page.locator("[data-ic-load='0']").click()
    page.locator("#ic-play-pause").click()
    output.wait_for_function(
        "() => window.icOutputPlayer.getCurrentTime() > 0.1", timeout=8000
    )
    is_muted = "() => document.getElementById('video-player').muted"
    page.keyboard.press("m")
    output.wait_for_function(is_muted)

    output.evaluate(
        "() => { window.icOutputPlayer.annotations = [{ id: 1, type: 'mute', start: 0, end: 3 }]; }"
    )
    output.wait_for_function("() => window.icOutputPlayer.isMuteAnnotationActive")
    page.keyboard.press("m")
    expect(page.locator("#ic-mute")).to_have_attribute("aria-pressed", "false")
    page.wait_for_timeout(300)
    assert output.evaluate(is_muted), "unmuting let the annotation's sound through"
    assert output.evaluate("() => window.icOutputPlayer.getCurrentTime()") < 3, (
        "the annotation had already ended, so this proves nothing"
    )

    output.wait_for_function(
        "() => window.icOutputPlayer.getCurrentTime() > 3.2", timeout=8000
    )
    assert not output.evaluate(is_muted)


def test_a_disc_shows_the_logo_until_next(logged_in_page, live_server, ic_program):
    page = logged_in_page
    program = ic_program["program"]
    page.goto(f"{live_server.url}/ic/manage/programs/{program.pk}/")
    page.get_by_role("button", name="Add to program").click()
    page.get_by_label("Film title").fill("Late Spring")
    page.get_by_role("button", name="Add DVD/Blu-ray").click()
    expect(page.locator(".ic-item-header", has_text="Late Spring")).to_be_visible()
    page.get_by_role("button", name="Move Late Spring up").click()
    expect(page.locator(".ic-item").nth(1)).to_contain_text("Late Spring")

    page.goto(f"{live_server.url}/ic/program/{program.pk}/")
    output = open_output(page)
    page.keyboard.press(" ")
    playing = "() => !document.getElementById('video-player').paused"
    output.wait_for_function(playing, timeout=8000)
    page.locator("#ic-next").click()
    expect(page.locator("#ic-now-title")).to_have_text("Late Spring")
    expect(page.locator("#ic-play-pause")).to_be_disabled()
    expect(output.locator("#ic-idle")).to_have_class("ic-idle ic-visible")
    expect(output.locator("#annotation-player-container")).to_be_hidden()
    # Neither the play key nor a reload of the controller moves on from the disc.
    page.keyboard.press(" ")
    page.reload()
    expect(page.locator("#ic-now-title")).to_have_text("Late Spring")
    assert not output.evaluate(playing)
    page.locator("#ic-next").click()
    expect(page.locator("#ic-now-title")).to_have_text("Amélie")
    output.wait_for_function(playing, timeout=8000)

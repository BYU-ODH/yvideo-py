from playwright.sync_api import expect
import pytest

from core.models import Content

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
]


def _browser_menu_opens(page):
    page.evaluate(
        """() => {
            window.menuOpens = null;
            document.addEventListener('contextmenu', (e) => {
                window.menuOpens = !e.defaultPrevented;
            }, {once: true});
        }"""
    )
    page.locator("#video-player").click(button="right")
    return page.evaluate("() => window.menuOpens")


def _picture_in_picture_is_disabled(page):
    return page.evaluate(
        "() => document.querySelector('#video-player').disablePictureInPicture"
    )


def test_a_film_with_an_overlay_cannot_be_taken_out_of_the_page(page, open_player):
    open_player()

    assert _picture_in_picture_is_disabled(page)
    assert _browser_menu_opens(page) is False


def test_a_film_without_an_overlay_keeps_the_browser_menu_and_picture_in_picture(
    page, open_player
):
    open_player(Content.objects.get(title="Birds Draft Discussion"))

    assert not _picture_in_picture_is_disabled(page)
    assert _browser_menu_opens(page) is True


def test_a_film_with_an_overlay_cannot_be_shown_fullscreen_without_it(
    page, open_player
):
    open_player()
    page.evaluate(
        """() => {
            window.fullscreenChanges = [];
            document.addEventListener('fullscreenchange', () => {
                window.fullscreenChanges.push(!!document.fullscreenElement);
            });
        }"""
    )

    page.evaluate("() => document.querySelector('#video-player').requestFullscreen()")

    page.wait_for_function("() => window.fullscreenChanges.join() === 'true,false'")


def test_a_browser_menu_cannot_speed_up_a_film_without_fast_playback(page, open_player):
    content = Content.objects.get(title="Birds Draft Discussion")
    content.allow_fast_playback = False
    content.save()
    open_player(content)

    page.evaluate("() => { document.querySelector('#video-player').playbackRate = 2; }")

    page.wait_for_function(
        "() => document.querySelector('#video-player').playbackRate === 1"
    )
    expect(page.locator(".speed-text")).to_have_text("1x")

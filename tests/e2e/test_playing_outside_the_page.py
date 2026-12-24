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

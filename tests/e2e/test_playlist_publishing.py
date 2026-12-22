from playwright.sync_api import expect
import pytest

from core.models import Content

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


def test_publishing_a_video_updates_the_playlist_button(logged_in_page, live_server):
    page = logged_in_page
    content = Content.objects.get(title="Birds Overview")
    playlist = content.playlist
    Content.objects.filter(pk=content.pk).update(published=False)
    playlist.published = False
    playlist.save()

    page.goto(f"{live_server.url}/playlists/{playlist.pk}/")
    settings = page.locator("#playlist-settings")
    expect(settings.get_by_text("Publish", exact=True)).to_be_visible()

    toggle = page.get_by_role("switch", name=f"Publish {content.title}", exact=True)
    toggle.click()

    expect(toggle).to_have_attribute("aria-checked", "true")
    expect(settings.get_by_text("Unpublish", exact=True)).to_be_visible()
    expect(
        page.get_by_text("The playlist was published along with the video.")
    ).to_be_visible()

    settings.get_by_text("Unpublish", exact=True).click()

    expect(settings.get_by_text("Publish", exact=True)).to_be_visible()

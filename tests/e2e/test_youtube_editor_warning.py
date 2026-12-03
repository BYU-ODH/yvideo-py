"""The editor's YouTube warning, and what it is allowed to be.

Run against the fake IFrame Player API: the banner is server-rendered markup that has nothing to
do with the player, so reaching youtube.com here would only add a way for these to fail.
"""

from playwright.sync_api import expect
import pytest

from core.models import Content

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
]


def test_editing_youtube_content_shows_warning_banner(
    fake_youtube, live_server, youtube_content, page
):
    content = youtube_content("Editor Warning - Shows Banner")

    page.goto(f"{live_server.url}/login/dev/quick/")
    page.goto(f"{live_server.url}/video-editor/{content.pk}/")

    banner = page.locator("#youtube-editor-warning-banner")
    expect(banner).to_be_visible()
    expect(banner).to_contain_text("at your own risk")
    # The part instructors cannot discover from the editor itself: YouTube draws its own links
    # over the video and no annotation can cover them. See MANUAL_TESTING.md item 7.
    expect(banner).to_contain_text("More videos")


def test_warning_banner_has_no_dismiss_control(
    fake_youtube, live_server, youtube_content, page
):
    content = youtube_content("Editor Warning - Not Dismissable")

    page.goto(f"{live_server.url}/login/dev/quick/")
    page.goto(f"{live_server.url}/video-editor/{content.pk}/")

    banner = page.locator("#youtube-editor-warning-banner")
    expect(banner).to_be_visible()
    assert banner.locator("button, a").count() == 0


def test_file_backed_editor_does_not_show_youtube_warning(
    page, live_server, seeded_demo_data
):
    content = Content.objects.get(title="Birds Overview")

    page.goto(f"{live_server.url}/login/dev/quick/")
    page.goto(f"{live_server.url}/video-editor/{content.pk}/")

    expect(page.locator("#youtube-editor-warning-banner")).to_have_count(0)

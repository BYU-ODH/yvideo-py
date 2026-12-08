from datetime import timedelta
import json
from unittest import mock

from django.test import TestCase
from django.test import modify_settings
from django.urls import reverse
from django.utils import timezone

from core.factories import ContentFactory
from core.factories import PlaylistFactory
from core.factories import ResourceFactory
from core.factories import UserFactory
from core.models import Content
from core.models import Resource
from core.youtube_utils import get_or_create_youtube_resource
from core.youtube_utils import parse_youtube_video_id
from core.youtube_utils import youtube_video_id_for_content
from core.youtube_utils import youtube_video_id_for_resource


class ParseYoutubeVideoIdTests(TestCase):
    def test_watch_url_with_extra_params(self):
        self.assertEqual(
            parse_youtube_video_id("https://www.youtube.com/watch?v=eHEsJyVQn3w&t=27s"),
            "eHEsJyVQn3w",
        )

    def test_youtu_be_url_with_share_tracking_param(self):
        self.assertEqual(
            parse_youtube_video_id("https://youtu.be/3W8pr0tiijs?si=abc123"),
            "3W8pr0tiijs",
        )

    def test_shorts_url_is_rejected(self):
        # Not an oversight: a Short is vertical, and the player reports a constant 16:9 as its
        # intrinsic size, so contentRect() would place the annotation box on a rectangle
        # roughly three times wider than the picture. Blurs would be stored and drawn against
        # a frame the video does not occupy. See parse_youtube_video_id's docstring.
        self.assertIsNone(
            parse_youtube_video_id("https://www.youtube.com/shorts/abcdefghijk")
        )

    def test_embed_url(self):
        self.assertEqual(
            parse_youtube_video_id("https://www.youtube.com/embed/abcdefghijk"),
            "abcdefghijk",
        )

    def test_mobile_subdomain(self):
        self.assertEqual(
            parse_youtube_video_id("https://m.youtube.com/watch?v=abcdefghijk"),
            "abcdefghijk",
        )

    def test_unrecognized_url_returns_none(self):
        self.assertIsNone(parse_youtube_video_id("https://vimeo.com/12345"))

    def test_unrecognized_path_on_youtube_domain_returns_none(self):
        self.assertIsNone(parse_youtube_video_id("https://www.youtube.com/"))

    def test_empty_or_missing_url_returns_none(self):
        self.assertIsNone(parse_youtube_video_id(""))
        self.assertIsNone(parse_youtube_video_id(None))


class GetOrCreateYoutubeResourceTests(TestCase):
    def test_creates_resource_named_after_the_video(self):
        with mock.patch(
            "core.youtube_utils.fetch_youtube_title",
            return_value="Deaf Community Divided",
        ):
            resource = get_or_create_youtube_resource("abcdefghijk", "123456789")

        self.assertEqual(str(resource), "Deaf Community Divided (YouTube abcdefghijk)")
        self.assertEqual(resource.media_type, Resource.MediaType.WEB)
        self.assertEqual(resource.requester_username, "123456789")
        self.assertEqual(resource.imdb_id, "YTabcdefghijk")

    def test_an_unreachable_youtube_still_creates_the_resource(self):
        with mock.patch("core.youtube_utils.fetch_youtube_title", return_value=None):
            resource = get_or_create_youtube_resource("abcdefghijk", "123456789")

        self.assertEqual(str(resource), "Untitled (YouTube abcdefghijk)")

    def test_same_video_id_dedupes_to_one_resource(self):
        first = get_or_create_youtube_resource("abcdefghijk", "123456789")
        second = get_or_create_youtube_resource("abcdefghijk", "987654321")

        self.assertEqual(first.pk, second.pk)

    def test_different_video_ids_get_different_resources(self):
        first = get_or_create_youtube_resource("abcdefghijk", "123456789")
        second = get_or_create_youtube_resource("zyxwvutsrqp", "123456789")

        self.assertNotEqual(first.pk, second.pk)


@modify_settings(
    MIDDLEWARE={"remove": ["mozilla_django_oidc.middleware.SessionRefresh"]}
)
class UntitledYoutubeResourceRetryTests(TestCase):
    def setUp(self):
        self.owner = UserFactory(instructor=True)
        self.content = Content.objects.create(
            playlist=PlaylistFactory(owner=self.owner),
            title="Lecture",
            url="https://www.youtube.com/watch?v=abcdefghijk",
        )
        self.resource = self.content.resource

    def age_resource(self, days):
        Resource.objects.filter(pk=self.resource.pk).update(
            updated_at=timezone.now() - timedelta(days=days)
        )

    def open_editor(self):
        self.client.force_login(self.owner)
        with mock.patch(
            "core.youtube_utils.fetch_youtube_title", return_value="Real Title"
        ):
            response = self.client.get(reverse("video_editor", args=[self.content.pk]))
        self.assertEqual(response.status_code, 200)
        self.resource.refresh_from_db()

    def test_opening_the_editor_retries_a_day_old_untitled_video(self):
        self.age_resource(days=2)

        self.open_editor()

        self.assertEqual(self.resource.name, "Real Title")

    def test_an_untitled_video_is_retried_at_most_once_a_day(self):
        self.open_editor()

        self.assertEqual(self.resource.name, "Untitled")

    def test_adding_the_video_again_retries_it(self):
        self.age_resource(days=2)

        with mock.patch(
            "core.youtube_utils.fetch_youtube_title", return_value="Real Title"
        ):
            resource = get_or_create_youtube_resource("abcdefghijk", "someone")

        self.assertEqual(resource.name, "Real Title")


class YoutubeVideoIdForContentTests(TestCase):
    """Which video an embed shows, when the Content's URL and its Resource disagree.

    Content.clean() keeps them in step, but rows saved before it did may not be.
    """

    def setUp(self):
        self.owner = UserFactory(instructor=True)
        self.playlist = PlaylistFactory(owner=self.owner)

    def _content(self, url, resource):
        return Content.objects.create(
            playlist=self.playlist, title="Content", url=url, resource=resource
        )

    def test_resource_wins_when_the_url_points_somewhere_else(self):
        # The annotations belong to the Resource's overlays, so the Resource names the video they
        # were actually authored against.
        resource = get_or_create_youtube_resource("eHEsJyVQn3w", self.owner.username)
        content = self._content("https://www.youtube.com/watch?v=abcdefghijk", resource)

        self.assertEqual(
            youtube_video_id_for_content(content, content.url), "eHEsJyVQn3w"
        )

    def test_url_is_used_when_the_resource_is_not_youtube_backed(self):
        resource = ResourceFactory()
        content = self._content("https://www.youtube.com/watch?v=abcdefghijk", resource)

        self.assertEqual(
            youtube_video_id_for_content(content, content.url), "abcdefghijk"
        )

    def test_a_missing_source_url_yields_nothing(self):
        # The load-bearing one: a falsy source_url means get_content_source_url refused this
        # user, and the Resource is readable without any such check - so reading the id off it
        # first would hand the video to someone not allowed to view the content.
        resource = get_or_create_youtube_resource("eHEsJyVQn3w", self.owner.username)
        content = self._content("https://www.youtube.com/watch?v=eHEsJyVQn3w", resource)

        self.assertIsNone(youtube_video_id_for_content(content, None))

    def test_non_youtube_content_yields_nothing(self):
        resource = ResourceFactory()
        content = self._content("https://vimeo.com/12345", resource)

        self.assertIsNone(youtube_video_id_for_content(content, content.url))

    def test_a_resource_id_that_is_not_a_video_id_is_ignored(self):
        # "YT" is only a prefix by convention; a BYU/IMDb id must not be mistaken for one.
        resource = ResourceFactory(imdb_id="BYU0000000001")

        self.assertIsNone(youtube_video_id_for_resource(resource))

    def test_a_resource_with_no_id_is_ignored(self):
        resource = ResourceFactory()
        Resource.objects.filter(pk=resource.pk).update(imdb_id=None)

        self.assertIsNone(
            youtube_video_id_for_resource(Resource.objects.get(pk=resource.pk))
        )


class CreateContentFromUrlViewTests(TestCase):
    def setUp(self):
        self.owner = UserFactory(instructor=True)
        self.playlist = PlaylistFactory(owner=self.owner)

    def _post(self, **overrides):
        data = {
            "title": "A YouTube Video",
            "url": "https://www.youtube.com/watch?v=eHEsJyVQn3w",
        }
        playlist_id = overrides.pop("playlist_id", self.playlist.pk)
        data.update(overrides)
        return self.client.post(
            reverse("create_content_from_youtube_url", args=[playlist_id]),
            data=json.dumps(data),
            content_type="application/json",
        )

    def test_requires_login(self):
        response = self._post()
        self.assertEqual(response.status_code, 302)

    def test_owner_can_create_youtube_content(self):
        self.client.force_login(self.owner)
        response = self._post(url="https://youtu.be/eHEsJyVQn3w?si=abc123")

        self.assertEqual(response.status_code, 200)
        content = Content.objects.get(playlist=self.playlist, title="A YouTube Video")
        self.assertTrue(content.is_url_only())
        self.assertEqual(content.url, "https://www.youtube.com/watch?v=eHEsJyVQn3w")
        self.assertEqual(content.resource.imdb_id, "YTeHEsJyVQn3w")

    def test_non_owner_non_admin_is_rejected(self):
        other_user = UserFactory()
        self.client.force_login(other_user)
        response = self._post()

        self.assertEqual(response.status_code, 403)
        self.assertFalse(Content.objects.filter(playlist=self.playlist).exists())

    def test_admin_can_create_for_other_users_playlist(self):
        admin = UserFactory(admin=True)
        self.client.force_login(admin)
        response = self._post()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(Content.objects.filter(playlist=self.playlist).exists())

    def test_unrecognized_url_is_rejected(self):
        self.client.force_login(self.owner)
        response = self._post(url="https://vimeo.com/12345")

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Content.objects.filter(playlist=self.playlist).exists())

    def test_a_shorts_url_is_rejected_with_an_explanation(self):
        self.client.force_login(self.owner)
        response = self._post(url="https://www.youtube.com/shorts/abcdefghijk")

        self.assertEqual(response.status_code, 400)
        self.assertIn("Shorts", response.content.decode())
        self.assertFalse(Content.objects.filter(playlist=self.playlist).exists())

    def test_a_malformed_body_is_a_bad_request_not_a_server_error(self):
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("create_content_from_youtube_url", args=[self.playlist.pk]),
            data="not json",
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)

    def test_same_video_reused_across_playlists_shares_one_resource(self):
        self.client.force_login(self.owner)
        other_playlist = PlaylistFactory(owner=self.owner)

        self._post(title="First")
        self._post(playlist_id=other_playlist.pk, title="Second")

        self.assertEqual(Resource.objects.filter(imdb_id="YTeHEsJyVQn3w").count(), 1)
        first_content = Content.objects.get(playlist=self.playlist, title="First")
        second_content = Content.objects.get(playlist=other_playlist, title="Second")
        self.assertEqual(first_content.resource, second_content.resource)


@modify_settings(
    MIDDLEWARE={"remove": ["mozilla_django_oidc.middleware.SessionRefresh"]}
)
class PlayerViewYoutubeRenderingTests(TestCase):
    def setUp(self):
        self.owner = UserFactory(instructor=True)

    def test_youtube_content_renders_youtube_video_element(self):
        playlist = PlaylistFactory(owner=self.owner)
        resource = get_or_create_youtube_resource("eHEsJyVQn3w", self.owner.username)
        content = Content.objects.create(
            playlist=playlist,
            title="YouTube Content",
            url="https://www.youtube.com/watch?v=eHEsJyVQn3w",
            resource=resource,
        )

        self.client.force_login(self.owner)
        response = self.client.get(reverse("player", args=[content.pk]))

        self.assertContains(response, "<youtube-video")
        self.assertContains(response, 'data-video-id="eHEsJyVQn3w"')
        self.assertNotContains(response, "<video")

    def test_file_backed_content_still_renders_video_tag(self):
        content = ContentFactory(playlist__owner=self.owner)

        self.client.force_login(self.owner)
        response = self.client.get(reverse("player", args=[content.pk]))

        self.assertContains(response, "<video")
        self.assertNotContains(response, "<youtube-video")


@modify_settings(
    MIDDLEWARE={"remove": ["mozilla_django_oidc.middleware.SessionRefresh"]}
)
class DisplayContentInfoYoutubeRenderingTests(TestCase):
    def setUp(self):
        self.owner = UserFactory(instructor=True)

    def test_youtube_content_renders_without_error(self):
        playlist = PlaylistFactory(owner=self.owner)
        resource = get_or_create_youtube_resource("eHEsJyVQn3w", self.owner.username)
        content = Content.objects.create(
            playlist=playlist,
            title="YouTube Content",
            url="https://www.youtube.com/watch?v=eHEsJyVQn3w",
            resource=resource,
        )

        self.client.force_login(self.owner)
        response = self.client.get(reverse("display_content_info", args=[content.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "<youtube-video")
        self.assertContains(response, 'data-video-id="eHEsJyVQn3w"')

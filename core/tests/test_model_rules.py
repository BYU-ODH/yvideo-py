"""Rules the models enforce for every writer, not only the forms and views (#554)."""

from datetime import timedelta
import json
from pathlib import Path
import tempfile

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.test import modify_settings
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from ..factories import ContentFactory
from ..factories import OverlayFactory
from ..factories import PlaylistFactory
from ..factories import ResourceAccessFactory
from ..factories import ResourceFactory
from ..factories import ResourceFileFactory
from ..factories import SubtitleFactory
from ..factories import TrackFactory
from ..factories import UserFactory
from ..models import Language
from ..models import PauseAnnotation
from ..models import Resource
from ..models import ResourceIntakeRequest
from ..models import SkipAnnotation


class EditorRuleTests(TestCase):
    def setUp(self):
        self.owner = UserFactory(instructor=True)
        self.content = ContentFactory(playlist=PlaylistFactory(owner=self.owner))
        self.resource = self.content.resource
        self.overlay = OverlayFactory(owner=self.owner, resource=self.resource)
        self.content.overlay = self.overlay
        self.content.save()
        self.track = TrackFactory(overlay=self.overlay)
        self.client.force_login(self.owner)

    def post_json(self, url, payload):
        return self.client.post(
            url, data=json.dumps(payload), content_type="application/json"
        )

    def test_an_overlay_for_another_resource_cannot_be_selected(self):
        other_overlay = OverlayFactory(owner=self.owner)

        response = self.post_json(
            reverse("select_overlay", args=[self.content.pk]),
            {"overlay_id": other_overlay.pk},
        )

        self.assertEqual(response.status_code, 400)
        self.content.refresh_from_db()
        self.assertEqual(self.content.overlay, self.overlay)

    def test_moving_content_to_another_resources_file_keeps_its_overlay_in_check(self):
        self.content.resource_file = ResourceFileFactory()

        with self.assertRaises(ValidationError) as raised:
            self.content.full_clean()

        self.assertIn("overlay", raised.exception.message_dict)

    def test_an_annotation_cannot_end_before_it_starts(self):
        response = self.post_json(
            reverse("create_annotation", args=[self.track.pk, "skip"]),
            {"start_time": 10, "end_time": 5},
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(SkipAnnotation.objects.exists())

    def test_a_pause_can_be_added_and_moved_after_the_start(self):
        response = self.post_json(
            reverse("create_annotation", args=[self.track.pk, "pause"]),
            {"start_time": 5},
        )
        self.assertEqual(response.status_code, 200)
        pause = PauseAnnotation.objects.get()

        response = self.post_json(
            reverse("update_annotation", args=[self.content.pk, "pause", pause.pk]),
            {"start_time": "0:00:08"},
        )

        self.assertEqual(response.status_code, 200)
        moved = PauseAnnotation.objects.get(active=True)
        self.assertEqual((moved.start_time, moved.end_time), (8.0, 8.0))


class ContentAdminTests(TestCase):
    def setUp(self):
        self.playlist = PlaylistFactory()
        self.client.force_login(UserFactory(admin=True))

    def add_content(self, resource_file):
        return self.client.post(
            reverse("admin:core_content_add"),
            {
                "title": "Clip",
                "playlist": self.playlist.pk,
                "resource_file": resource_file.pk,
            },
        )

    def test_content_can_use_a_file_the_playlist_owner_can_access(self):
        resource_file = ResourceFileFactory()
        ResourceAccessFactory(user=self.playlist.owner, resource=resource_file.resource)

        response = self.add_content(resource_file)

        self.assertEqual(response.status_code, 302)
        self.assertTrue(self.playlist.contents.filter(title="Clip").exists())

    def test_content_cannot_use_a_file_the_playlist_owner_cannot_access(self):
        response = self.add_content(ResourceFileFactory())

        self.assertContains(
            response, "The playlist owner doesn&#x27;t have access to this file&#x27;s"
        )
        self.assertFalse(self.playlist.contents.exists())

    def test_editing_content_offers_library_files_without_a_direct_grant(self):
        content = ContentFactory(playlist=self.playlist)
        library_file = ResourceFileFactory(
            resource=ResourceFactory(
                owned_by_byu_library=True, byu_call_number="PN1997 .A1"
            )
        )

        response = self.client.post(
            reverse("admin:core_content_change", args=[content.pk]),
            {
                "title": content.title,
                "playlist": self.playlist.pk,
                "resource_file": library_file.pk,
            },
        )

        self.assertEqual(response.status_code, 302)
        content.refresh_from_db()
        self.assertEqual(content.resource_file, library_file)

    def add_url_content(self, url, playlist=None, resource=None):
        data = {"title": "Clip", "playlist": (playlist or self.playlist).pk, "url": url}
        if resource is not None:
            data["resource"] = resource.pk
        return self.client.post(reverse("admin:core_content_add"), data)

    def test_youtube_content_in_two_playlists_shares_one_resource(self):
        url = "https://www.youtube.com/watch?v=abcdefghijk"
        other_playlist = PlaylistFactory()

        self.assertEqual(self.add_url_content(url).status_code, 302)
        self.assertEqual(self.add_url_content(url, other_playlist).status_code, 302)

        first = self.playlist.contents.get()
        second = other_playlist.contents.get()
        self.assertEqual(first.resource, second.resource)
        self.assertEqual(first.resource.imdb_id, "YTabcdefghijk")

    def test_content_without_a_file_needs_a_youtube_url(self):
        response = self.add_url_content("https://vimeo.com/12345")

        self.assertContains(response, "needs a YouTube video URL")
        self.assertFalse(self.playlist.contents.exists())

    def test_youtube_content_cannot_use_another_resource(self):
        response = self.add_url_content(
            "https://www.youtube.com/watch?v=abcdefghijk", resource=ResourceFactory()
        )

        self.assertContains(response, "must use its video&#x27;s resource")
        self.assertFalse(self.playlist.contents.exists())


class StoredFileTests(TestCase):
    def setUp(self):
        media_directory = tempfile.TemporaryDirectory()
        self.addCleanup(media_directory.cleanup)
        self.media_root = Path(media_directory.name)
        media_override = override_settings(MEDIA_ROOT=self.media_root)
        media_override.enable()
        self.addCleanup(media_override.disable)

    def test_uploads_are_stored_under_the_resource_id(self):
        resource = ResourceFactory(name="AC/DC: Live")
        resource_file = ResourceFileFactory(resource=resource, version="")
        subtitle = SubtitleFactory(resource=resource)

        self.assertTrue(resource_file.file.name.startswith(f"{resource.pk}/"))
        self.assertTrue(
            subtitle.subtitles_file.name.startswith(f"{resource.pk}/subtitles/")
        )

    def test_deleting_a_resource_removes_its_media_and_subtitle_files(self):
        resource = ResourceFactory()
        paths = [
            Path(ResourceFileFactory(resource=resource).file.path),
            Path(SubtitleFactory(resource=resource).subtitles_file.path),
        ]

        with self.captureOnCommitCallbacks(execute=True):
            resource.delete()

        for path in paths:
            self.assertFalse(path.exists(), path)

    def test_replacing_a_file_updates_its_checksum_and_removes_the_old_bytes(self):
        resource_file = ResourceFileFactory()
        original_checksum = resource_file.checksum
        original_path = Path(resource_file.file.path)

        resource_file.file = SimpleUploadedFile("new.mp4", b"different bytes")
        with self.captureOnCommitCallbacks(execute=True):
            resource_file.save()

        self.assertNotEqual(resource_file.checksum, original_checksum)
        self.assertFalse(original_path.exists())
        self.assertTrue(Path(resource_file.file.path).exists())


@modify_settings(
    MIDDLEWARE={"remove": ["mozilla_django_oidc.middleware.SessionRefresh"]}
)
@override_settings(DEBUG=True)
class IntakeRequestTests(TestCase):
    def setUp(self):
        self.english = Language.objects.get(bcp47="en")
        self.client.force_login(UserFactory(instructor=True))

    def submit(self, **overrides):
        data = {
            "resource_title": "Amélie",
            "date_needed": (timezone.localdate() + timedelta(days=7)).isoformat(),
            "audio_language": self.english.pk,
            "acknowledged_compliance": "on",
            "acknowledged_fair_use_limitation": "on",
        }
        data.update(overrides)
        # The form posts back to the search it was opened from.
        return self.client.post(f"{reverse('request_resource')}?q=Film", data)

    def test_a_request_records_the_chosen_audio_language(self):
        self.submit()

        self.assertEqual(
            ResourceIntakeRequest.objects.get().audio_language, self.english
        )

    def test_languages_not_in_the_list_can_be_described(self):
        self.submit(
            audio_language="other",
            audio_language_other="Old Norse",
            subtitle_language="other",
            subtitle_language_other="Faroese",
        )

        intake_request = ResourceIntakeRequest.objects.get()
        self.assertIsNone(intake_request.audio_language)
        self.assertEqual(intake_request.audio_language_other, "Old Norse")
        self.assertIsNone(intake_request.subtitle_language)
        self.assertEqual(intake_request.subtitle_language_other, "Faroese")

    def test_choosing_other_needs_its_own_description(self):
        response = self.submit(
            audio_language="other",
            audio_language_other="Old Norse",
            subtitle_language="other",
        )

        self.assertFalse(ResourceIntakeRequest.objects.exists())
        self.assertEqual(
            list(response.context["form"].errors), ["subtitle_language_other"]
        )

    def test_other_text_is_dropped_when_a_listed_language_is_chosen(self):
        self.submit(audio_language_other="Old Norse")

        self.assertEqual(ResourceIntakeRequest.objects.get().audio_language_other, "")

    def test_a_request_needs_an_audio_language(self):
        self.submit(audio_language="")

        self.assertFalse(ResourceIntakeRequest.objects.exists())

    def test_the_date_needed_must_leave_staff_enough_time(self):
        def submit_days_ahead(days):
            date_needed = timezone.localdate() + timedelta(days=days)
            return self.submit(date_needed=date_needed.isoformat())

        with self.settings(FILE_REQUEST_MIN_DAYS=3):
            response = submit_days_ahead(2)
            self.assertIn("date_needed", response.context["form"].errors)
            self.assertFalse(ResourceIntakeRequest.objects.exists())

            submit_days_ahead(3)
            self.assertTrue(ResourceIntakeRequest.objects.exists())

    def test_a_request_records_special_requests(self):
        self.submit(special_requests="Only disc 2 of the box set")

        self.assertEqual(
            ResourceIntakeRequest.objects.get().special_requests,
            "Only disc 2 of the box set",
        )

    def test_a_library_copy_can_be_requested_before_staff_add_its_call_number(self):
        self.submit(owned_by_byu_library="on")

        self.assertTrue(ResourceIntakeRequest.objects.exists())

    def test_a_request_from_another_byu_collection_must_name_it(self):
        response = self.submit(owned_by_byu_collection="on")
        self.assertContains(response, "Name the BYU collection.")
        self.assertFalse(ResourceIntakeRequest.objects.exists())

        self.submit(
            owned_by_byu_collection="on",
            byu_call_number="Russian Dept collection",
        )
        self.assertEqual(
            ResourceIntakeRequest.objects.get().byu_call_number,
            "Russian Dept collection",
        )

    def test_a_request_cannot_claim_two_byu_owners(self):
        response = self.submit(
            owned_by_byu_library="on",
            owned_by_byu_collection="on",
            byu_call_number="Russian Dept collection",
        )

        self.assertContains(
            response, "Choose either a BYU library or another BYU collection."
        )
        self.assertFalse(ResourceIntakeRequest.objects.exists())

    def test_a_collection_name_left_over_after_unchecking_is_dropped(self):
        self.submit(byu_call_number="Russian Dept collection")

        self.assertEqual(ResourceIntakeRequest.objects.get().byu_call_number, "")

    def test_request_titles_are_saved_with_normalized_whitespace(self):
        self.submit(
            resource_title="Le \t Fabuleux ", resource_name_disambiguator=" 2001  film"
        )

        intake_request = ResourceIntakeRequest.objects.get()
        self.assertEqual(intake_request.resource_title, "Le Fabuleux")
        self.assertEqual(intake_request.resource_name_disambiguator, "2001 film")

    def conflicts(self, **answers):
        return self.client.get(reverse("resource_intake_conflicts"), answers).json()

    def test_the_same_title_can_be_requested_more_than_once(self):
        self.submit()
        self.submit()

        self.assertEqual(ResourceIntakeRequest.objects.count(), 2)
        conflicts = self.conflicts(resource_title="Amélie")
        self.assertEqual(conflicts["title"]["html"].strip(), "")

    def test_every_resource_with_the_title_is_listed(self):
        ResourceFactory(name="Élite", name_disambiguator="2001", imdb_id="tt0211915")
        ResourceFactory(name="Élite", name_disambiguator="remake")
        ResourceFactory(name="Élite and friends")

        title = self.conflicts(resource_title=" élite ")["title"]

        self.assertFalse(title["invalid"])
        self.assertInHTML("<td>2001</td>", title["html"])
        self.assertInHTML("<td>remake</td>", title["html"])
        self.assertIn("https://www.imdb.com/title/tt0211915/", title["html"])
        self.assertNotIn("Élite and friends", title["html"])

    def test_matches_are_listed_when_the_page_opens(self):
        ResourceFactory(name="Élite", name_disambiguator="2001")

        response = self.client.get(reverse("request_resource"), {"q": "élite"})

        self.assertContains(response, "Check that yours is not one of them")

    def test_a_resource_already_in_the_library_cannot_be_requested_as_new(self):
        ResourceFactory(name="Amélie", name_disambiguator="2001", imdb_id="tt0211915")

        response = self.submit(
            resource_title="amélie", resource_name_disambiguator="2001"
        )
        self.assertContains(response, "ask for a new file of it")
        response = self.submit(imdb_link="https://www.imdb.com/title/tt0211915/")
        self.assertContains(response, "already has a resource with this IMDb link")
        self.assertFalse(ResourceIntakeRequest.objects.exists())

        self.submit(resource_name_disambiguator="2024")
        self.assertTrue(ResourceIntakeRequest.objects.exists())

    def test_a_request_records_burned_in_subtitles_and_subtitle_tracks(self):
        spanish = Language.objects.get(bcp47="es")
        french = Language.objects.get(bcp47="fr")

        self.submit(
            subtitle_language=spanish.pk,
            subtitle_track_languages=[self.english.pk, "", french.pk],
            subtitle_track_languages_other="Old Norse",
        )

        intake_request = ResourceIntakeRequest.objects.get()
        self.assertEqual(intake_request.subtitle_language, spanish)
        self.assertCountEqual(
            intake_request.subtitle_track_languages.all(), [self.english, french]
        )
        self.assertEqual(intake_request.subtitle_track_languages_other, "Old Norse")

    def test_a_web_video_title_is_flagged_without_offering_access(self):
        ResourceFactory(name="Amélie", media_type="www")

        title = self.conflicts(resource_title="Amélie")["title"]

        self.assertIn("already has a web video", title["html"])
        self.assertNotIn("request access", title["html"])

    def test_an_imdb_link_in_the_library_is_flagged(self):
        ResourceFactory(name="Amélie", imdb_id="tt0211915")

        def imdb_link(imdb_id):
            return self.conflicts(
                imdb_link=f"https://m.imdb.com/title/{imdb_id}/?ref_=x"
            )["imdb_link"]

        self.assertInHTML("<td>Amélie</td>", imdb_link("tt0211915")["html"])
        self.assertTrue(imdb_link("tt0211915")["invalid"])
        self.assertFalse(imdb_link("tt02119150")["invalid"])


class ResourceWhitespaceTests(TestCase):
    def test_saving_collapses_and_strips_whitespace_in_text_fields(self):
        resource = ResourceFactory(
            name="  The \t Ring\n", name_disambiguator=" 2002   remake "
        )

        resource.refresh_from_db()
        self.assertEqual(resource.name, "The Ring")
        self.assertEqual(resource.name_disambiguator, "2002 remake")

    def test_name_differing_only_by_spacing_is_reported_as_a_duplicate(self):
        ResourceFactory(name="The Ring")
        duplicate = Resource(name="The  Ring ", requester_username="tester")

        with self.assertRaisesMessage(ValidationError, "already exists"):
            duplicate.full_clean()

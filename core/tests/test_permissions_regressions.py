"""The 21 confirmed exploits from issue #111, inverted.

Each of these was executed against the tree before this work as a freshly created,
unrelated PrivilegeLevel.STUDENT account with no relationship to the target object, and
succeeded. They assert 403 and no state change now. One test per row of the audit table,
so a regression names the endpoint that regressed.

`login` rather than force_login: mozilla_django_oidc's SessionRefresh intercepts
non-AJAX GETs whose session carries no oidc_id_token_expiration and 302s them, which
would mask a 403 as a redirect on every GET-based probe.
"""

import json
import time

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from core.factories import ContentFactory
from core.factories import CourseFactory
from core.factories import LanguageFactory
from core.factories import OverlayFactory
from core.factories import PlaylistFactory
from core.factories import PlaylistUserAccessFactory
from core.factories import ResourceFactory
from core.factories import ResourceFileFactory
from core.factories import ResourceFileKeyFactory
from core.factories import SubtitleFactory
from core.factories import TrackFactory
from core.factories import UserCourseFactory
from core.factories import UserFactory
from core.models import Content
from core.models import Overlay
from core.models import PlaylistRole
from core.models import Subtitle
from core.models import Track


def login(client, user):
    client.force_login(user)
    session = client.session
    session["oidc_id_token_expiration"] = time.time() + 3600
    session.save()


class StrangerIsRefusedTests(TestCase):
    """A student with no relationship at all to the target objects."""

    def setUp(self):
        self.owner = UserFactory(instructor=True)
        self.playlist = PlaylistFactory(owner=self.owner, published=True)
        self.resource_file = ResourceFileFactory()
        self.resource = self.resource_file.resource
        self.content = ContentFactory(
            playlist=self.playlist, resource_file=self.resource_file, published=True
        )
        self.overlay = OverlayFactory(owner=self.owner, resource=self.resource)
        self.track = TrackFactory(overlay=self.overlay)
        self.content.overlay = self.overlay
        self.content.save()
        self.subtitle = SubtitleFactory(resource=self.resource, owner=self.owner)

        self.stranger = UserFactory(student=True)
        login(self.client, self.stranger)

    def assert_refused(self, response):
        self.assertEqual(response.status_code, 403, response.content[:200])

    def post_json(self, url, payload=None):
        return self.client.post(
            url, data=json.dumps(payload or {}), content_type="application/json"
        )

    # --- streaming and playback -------------------------------------------------

    def test_stream_file_refuses_another_users_key(self):
        key = ResourceFileKeyFactory(user=self.owner, resource_file=self.resource_file)

        self.assert_refused(self.client.get(reverse("stream_file", args=[key.pk])))

    def test_get_player_data_refuses_a_stranger(self):
        self.assert_refused(
            self.client.post(reverse("get_player_data", args=[self.content.pk]))
        )

    def test_player_refuses_a_stranger(self):
        self.assert_refused(self.client.get(reverse("player", args=[self.content.pk])))

    # --- playlists --------------------------------------------------------------

    def test_playlist_info_refuses_a_stranger(self):
        self.assert_refused(
            self.client.get(reverse("playlist_info", args=[self.playlist.pk]))
        )

    def test_assign_playlist_to_course_refuses_a_stranger(self):
        response = self.client.post(
            reverse("assign_playlist_to_course", args=[self.playlist.pk]),
            {
                "dept": "SPAN",
                "catalog_number": "101",
                "sections": "001",
                "yearterm": "20265",
            },
        )

        self.assert_refused(response)
        self.assertFalse(self.playlist.courses.exists())

    def test_update_playlist_course_sections_refuses_a_stranger(self):
        course = CourseFactory(dept="SPAN", catalog_number="101", section_number="001")
        self.playlist.courses.add(course)

        response = self.client.post(
            reverse("update_playlist_course_sections", args=[self.playlist.pk]),
            {
                "dept": "SPAN",
                "catalog_number": "101",
                "sections": "002",
                "yearterm": course.yearterm,
                "original_dept": course.dept,
                "original_catalog_number": course.catalog_number,
            },
        )

        self.assert_refused(response)
        self.assertEqual(list(self.playlist.courses.all()), [course])

    def test_unassign_playlist_from_course_refuses_a_stranger(self):
        course = CourseFactory(dept="SPAN", catalog_number="101", section_number="001")
        self.playlist.courses.add(course)

        response = self.post_json(
            reverse("unassign_playlist_from_course", args=[self.playlist.pk]),
            {
                "dept": "SPAN",
                "catalog_number": "101",
                "yearterm": course.yearterm,
            },
        )

        self.assert_refused(response)
        self.assertEqual(list(self.playlist.courses.all()), [course])

    def test_update_playlist_settings_refuses_a_stranger(self):
        response = self.client.post(
            reverse("update_playlist_settings", args=[self.playlist.pk]),
            data={"name": "Stolen", "published": "on", "archived": ""},
        )

        self.assert_refused(response)
        self.playlist.refresh_from_db()
        self.assertNotEqual(self.playlist.name, "Stolen")

    def test_delete_playlist_refuses_a_stranger(self):
        response = self.client.delete(
            reverse("delete_playlist", args=[self.playlist.pk])
        )

        self.assert_refused(response)
        self.assertTrue(
            type(self.playlist).objects.filter(pk=self.playlist.pk).exists()
        )

    # --- content ----------------------------------------------------------------

    def test_create_content_refuses_a_stranger(self):
        response = self.post_json(
            reverse("create_content", args=[self.playlist.pk]),
            {"title": "Injected", "resource_file_id": self.resource_file.pk},
        )

        self.assert_refused(response)
        self.assertFalse(Content.objects.filter(title="Injected").exists())

    def test_render_create_from_resource_form_refuses_a_stranger(self):
        self.assert_refused(
            self.client.post(
                reverse(
                    "render_create_from_resource_form",
                    args=[self.playlist.pk, self.resource.pk],
                )
            )
        )

    def test_render_create_from_resource_resources_refuses_a_stranger(self):
        self.assert_refused(
            self.client.get(
                reverse(
                    "render_create_from_resource_resources",
                    args=[self.playlist.pk],
                )
            )
        )

    def test_display_content_info_refuses_a_stranger(self):
        self.assert_refused(
            self.client.get(reverse("display_content_info", args=[self.content.pk]))
        )

    def test_update_content_refuses_a_stranger(self):
        response = self.client.patch(
            reverse("update_content", args=[self.content.pk]),
            data=json.dumps({"description": "Rewritten"}),
            content_type="application/json",
        )

        self.assert_refused(response)
        self.content.refresh_from_db()
        self.assertNotEqual(self.content.description, "Rewritten")

    def test_delete_content_refuses_a_stranger(self):
        response = self.client.delete(reverse("delete_content", args=[self.content.pk]))

        self.assert_refused(response)
        self.assertTrue(Content.objects.filter(pk=self.content.pk).exists())

    # --- overlays --------------------------------------------------------

    def test_export_overlay_refuses_a_stranger(self):
        self.assert_refused(
            self.client.get(reverse("export_overlay", args=[self.overlay.pk]))
        )

    def test_delete_overlay_refuses_a_stranger(self):
        response = self.client.delete(reverse("delete_overlay", args=[self.overlay.pk]))

        self.assert_refused(response)
        self.overlay.refresh_from_db()
        self.assertEqual(self.overlay.owner_id, self.owner.pk)

    def test_delete_overlay_is_not_reachable_by_get(self):
        """The hole that made this one-click: no method guard, so a link was enough."""
        login(self.client, self.owner)

        response = self.client.get(reverse("delete_overlay", args=[self.overlay.pk]))

        self.assertEqual(response.status_code, 405)
        self.overlay.refresh_from_db()
        self.assertEqual(self.overlay.owner_id, self.owner.pk)

    def test_create_overlay_refuses_a_stranger(self):
        response = self.post_json(
            reverse("create_overlay", args=[self.content.pk]),
            {"name": "Injected"},
        )

        self.assert_refused(response)
        self.assertFalse(Overlay.objects.filter(name="Injected").exists())
        self.content.refresh_from_db()
        self.assertEqual(self.content.overlay_id, self.overlay.pk)

    def test_select_overlay_refuses_a_stranger(self):
        other_overlay = OverlayFactory(resource=self.resource)

        response = self.post_json(
            reverse("select_overlay", args=[self.content.pk]),
            {"overlay_id": other_overlay.pk},
        )

        self.assert_refused(response)
        self.content.refresh_from_db()
        self.assertEqual(self.content.overlay_id, self.overlay.pk)

    # --- tracks -----------------------------------------------------------------

    def test_update_track_name_refuses_a_stranger(self):
        response = self.post_json(
            reverse("update_track_name", args=[self.track.pk]),
            {"new_value": "Renamed"},
        )

        self.assert_refused(response)
        self.track.refresh_from_db()
        self.assertNotEqual(self.track.name, "Renamed")

    def test_create_track_refuses_a_stranger(self):
        response = self.post_json(
            reverse("create_track", args=[self.overlay.pk]),
            {"track_name": "Injected"},
        )

        self.assert_refused(response)
        self.assertFalse(Track.objects.filter(name="Injected").exists())

    def test_delete_track_refuses_a_stranger(self):
        second_track = TrackFactory(overlay=self.overlay, stack_position=1)

        response = self.client.delete(reverse("delete_track", args=[second_track.pk]))

        self.assert_refused(response)
        self.assertTrue(Track.objects.filter(pk=second_track.pk).exists())

    def test_update_track_positions_refuses_a_stranger(self):
        second_track = TrackFactory(overlay=self.overlay, stack_position=1)

        response = self.post_json(
            reverse("update_tracks_stack_positions", args=[self.overlay.pk]),
            {"track_ids": [second_track.pk, self.track.pk]},
        )

        self.assert_refused(response)
        second_track.refresh_from_db()
        self.assertEqual(second_track.stack_position, 1)

    def test_reordering_cannot_reach_across_overlays(self):
        """A valid track id from another overlay is not a way in, even for its owner."""
        foreign_track = TrackFactory(
            overlay=OverlayFactory(owner=self.owner), stack_position=0
        )
        login(self.client, self.owner)

        response = self.post_json(
            reverse("update_tracks_stack_positions", args=[self.overlay.pk]),
            {"track_ids": [foreign_track.pk, self.track.pk]},
        )

        self.assertEqual(response.status_code, 400)
        foreign_track.refresh_from_db()
        self.assertEqual(foreign_track.stack_position, 0)

    # --- subtitles --------------------------------------------------------------

    def test_get_editable_subtitles_refuses_a_stranger(self):
        self.assert_refused(
            self.client.get(reverse("get_editable_subtitles", args=[self.subtitle.pk]))
        )

    def test_export_subtitle_track_refuses_a_stranger(self):
        self.assert_refused(
            self.client.get(reverse("export_subtitle_track", args=[self.subtitle.pk]))
        )

    def test_update_subtitle_content_refuses_a_stranger(self):
        original = self.subtitle.subtitles_file.read()

        response = self.post_json(
            reverse("update_subtitle_content", args=[self.subtitle.pk]),
            {
                "cues": [
                    {
                        "type": "CUE",
                        "payload": "Overwritten",
                        "identifier": "1",
                        "start_time": "0:00:00.00",
                        "end_time": "0:00:01.00",
                        "cue_settings": None,
                    }
                ],
                "seconds_nudge": 0,
                "nudge_excluded_cues": [],
            },
        )

        self.assert_refused(response)
        self.subtitle.refresh_from_db()
        self.subtitle.subtitles_file.seek(0)
        self.assertEqual(self.subtitle.subtitles_file.read(), original)

    # --- video editor -----------------------------------------------------------

    def test_video_editor_refuses_a_stranger(self):
        self.assert_refused(
            self.client.get(reverse("video_editor", args=[self.content.pk]))
        )


class EnrolledStudentTests(TestCase):
    """A student who can legitimately watch the content still cannot author on it.

    select_overlay was the sharpest case: gated on view rather than edit, so an
    enrolled student could swap the active overlay for the whole class.
    """

    def setUp(self):
        self.owner = UserFactory(instructor=True)
        self.course = CourseFactory()
        self.playlist = PlaylistFactory(owner=self.owner, published=True)
        self.playlist.courses.add(self.course)
        self.resource_file = ResourceFileFactory()
        self.content = ContentFactory(
            playlist=self.playlist, resource_file=self.resource_file, published=True
        )
        self.overlay = OverlayFactory(
            owner=self.owner, resource=self.resource_file.resource
        )
        self.content.overlay = self.overlay
        self.content.save()

        self.student = UserFactory(student=True)
        UserCourseFactory(user=self.student, course=self.course)
        login(self.client, self.student)

    def test_an_enrolled_student_can_watch(self):
        response = self.client.get(reverse("player", args=[self.content.pk]))

        self.assertEqual(response.status_code, 200)

    def test_an_enrolled_student_cannot_swap_the_active_overlay(self):
        other_overlay = OverlayFactory(resource=self.resource_file.resource)

        response = self.client.post(
            reverse("select_overlay", args=[self.content.pk]),
            data=json.dumps({"overlay_id": other_overlay.pk}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 403)
        self.content.refresh_from_db()
        self.assertEqual(self.content.overlay_id, self.overlay.pk)

    def test_an_enrolled_student_cannot_open_the_editor(self):
        response = self.client.get(reverse("video_editor", args=[self.content.pk]))

        self.assertEqual(response.status_code, 403)

    def test_an_enrolled_student_cannot_read_the_overlay_directly(self):
        response = self.client.get(reverse("export_overlay", args=[self.overlay.pk]))

        self.assertEqual(response.status_code, 403)

    def test_a_student_cannot_create_a_playlist(self):
        response = self.client.post(
            reverse("create_playlist"),
            data=json.dumps({"name": "Student Playlist"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(
            type(self.playlist).objects.filter(name="Student Playlist").exists()
        )


class UnpublishedContentTests(TestCase):
    """A draft inside a playlist someone can read is still a draft.

    The playlist page hides unpublished rows from read-only users, but content ids are
    sequential, so every endpoint that resolves a content has to check for itself.
    """

    def setUp(self):
        self.owner = UserFactory(instructor=True)
        self.course = CourseFactory()
        self.playlist = PlaylistFactory(owner=self.owner, published=True)
        self.playlist.courses.add(self.course)
        self.resource_file = ResourceFileFactory()
        self.draft = ContentFactory(
            playlist=self.playlist, resource_file=self.resource_file, published=False
        )
        self.url_draft = ContentFactory(
            playlist=self.playlist,
            resource_file=None,
            url="https://www.youtube.com/watch?v=abcdefghijk",
            published=False,
        )

        self.enrolled_student = UserFactory(student=True)
        UserCourseFactory(user=self.enrolled_student, course=self.course)
        self.granted_student = UserFactory(student=True)
        PlaylistUserAccessFactory(
            user=self.granted_student,
            playlist=self.playlist,
            playlist_role=PlaylistRole.STUDENT,
        )

    def assert_draft_is_refused(self, user, content):
        login(self.client, user)

        self.assertEqual(
            self.client.get(reverse("player", args=[content.pk])).status_code, 403
        )
        self.assertEqual(
            self.client.post(reverse("get_player_data", args=[content.pk])).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(
                reverse("display_content_info", args=[content.pk])
            ).status_code,
            403,
        )

    def test_an_enrolled_student_cannot_open_a_draft(self):
        self.assert_draft_is_refused(self.enrolled_student, self.draft)

    def test_a_granted_student_cannot_open_a_draft(self):
        self.assert_draft_is_refused(self.granted_student, self.draft)

    def test_an_enrolled_student_cannot_open_a_url_backed_draft(self):
        self.assert_draft_is_refused(self.enrolled_student, self.url_draft)

    def test_a_draft_mints_no_media_key(self):
        self.assertIsNone(self.enrolled_student.get_resource_filekey(self.draft))
        self.assertIsNone(self.granted_student.get_resource_filekey(self.draft))

    def test_a_url_backed_draft_yields_no_source_url(self):
        self.assertIsNone(self.enrolled_student.get_content_source_url(self.url_draft))

    def test_the_owner_can_still_open_their_draft(self):
        login(self.client, self.owner)

        self.assertEqual(
            self.client.get(reverse("player", args=[self.draft.pk])).status_code, 200
        )

    def test_publishing_the_draft_lets_a_student_in(self):
        self.draft.published = True
        self.draft.save()
        login(self.client, self.enrolled_student)

        self.assertEqual(
            self.client.get(reverse("player", args=[self.draft.pk])).status_code, 200
        )


class CollaboratorTests(TestCase):
    """B1: a collaborator may do everything an owner may, except delete or promote."""

    def setUp(self):
        self.owner = UserFactory(instructor=True)
        self.playlist = PlaylistFactory(owner=self.owner, published=True)
        self.resource_file = ResourceFileFactory()
        self.content = ContentFactory(
            playlist=self.playlist, resource_file=self.resource_file
        )
        self.overlay = OverlayFactory(
            owner=self.owner, resource=self.resource_file.resource
        )
        self.content.overlay = self.overlay
        self.content.save()

        self.collaborator = UserFactory(instructor=True)
        PlaylistUserAccessFactory(
            playlist=self.playlist,
            user=self.collaborator,
            playlist_role=PlaylistRole.COLLABORATOR,
        )
        login(self.client, self.collaborator)

    def test_a_collaborator_has_the_owners_write_access(self):
        self.assertTrue(self.playlist.can_be_edited_by(self.collaborator))
        self.assertTrue(self.playlist.can_be_viewed_by(self.collaborator))

    def test_a_collaborator_may_rename_the_playlist(self):
        for value, expected_name in (
            ("  Renamed by collaborator  ", "Renamed by collaborator"),
            ("a" * 255, "a" * 255),
        ):
            with self.subTest(value=value):
                response = self.client.post(
                    reverse("update_playlist_name", args=[self.playlist.pk]),
                    data=json.dumps({"new_value": value}),
                    content_type="application/json",
                )

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {"name": expected_name})
                self.playlist.refresh_from_db()
                self.assertEqual(self.playlist.name, expected_name)

    def test_a_collaborator_may_assign_a_course(self):
        response = self.client.post(
            reverse("assign_playlist_to_course", args=[self.playlist.pk]),
            data={
                "dept": "SPAN",
                "catalog_number": "101",
                "sections": "001",
                "yearterm": "20265",
            },
        )

        self.assertEqual(response.status_code, 204)
        self.assertEqual(
            list(
                self.playlist.courses.values_list(
                    "dept", "catalog_number", "section_number", "yearterm"
                )
            ),
            [("SPAN", "101", "001", "20265")],
        )

    def test_a_collaborator_may_open_the_editor(self):
        response = self.client.get(reverse("video_editor", args=[self.content.pk]))

        self.assertEqual(response.status_code, 200)

    def test_a_collaborator_may_edit_the_owners_overlay(self):
        self.assertTrue(self.overlay.can_be_edited_by(self.collaborator))

    def test_a_collaborator_may_not_delete_the_playlist(self):
        response = self.client.delete(
            reverse("delete_playlist", args=[self.playlist.pk])
        )

        self.assertEqual(response.status_code, 403)
        self.assertTrue(
            type(self.playlist).objects.filter(pk=self.playlist.pk).exists()
        )

    def test_a_collaborator_may_not_promote_anyone_to_collaborator(self):
        self.assertFalse(
            self.playlist.can_grant_role(self.collaborator, PlaylistRole.COLLABORATOR)
        )

    def test_a_collaborator_may_grant_read_only_roles(self):
        self.assertTrue(
            self.playlist.can_grant_role(self.collaborator, PlaylistRole.STUDENT)
        )

    def test_a_collaborator_may_not_delete_the_owners_overlay(self):
        response = self.client.delete(reverse("delete_overlay", args=[self.overlay.pk]))

        self.assertEqual(response.status_code, 403)
        self.overlay.refresh_from_db()
        self.assertEqual(self.overlay.owner_id, self.owner.pk)


class OwnerHappyPathTests(TestCase):
    """The tightening must not break the flows it is meant to protect."""

    def setUp(self):
        self.owner = UserFactory(instructor=True)
        self.playlist = PlaylistFactory(owner=self.owner)
        self.resource_file = ResourceFileFactory()
        self.resource = self.resource_file.resource
        self.content = ContentFactory(
            playlist=self.playlist, resource_file=self.resource_file
        )
        self.overlay = OverlayFactory(
            owner=self.owner, resource=self.resource, name="Original"
        )
        TrackFactory(overlay=self.overlay, name="Track 1")
        self.content.overlay = self.overlay
        self.content.save()
        login(self.client, self.owner)

    def post_json(self, url, payload=None):
        return self.client.post(
            url, data=json.dumps(payload or {}), content_type="application/json"
        )

    def test_the_owner_may_open_the_editor(self):
        response = self.client.get(reverse("video_editor", args=[self.content.pk]))

        self.assertEqual(response.status_code, 200)

    def test_the_owner_may_copy_an_overlay_they_can_read(self):
        borrowed = OverlayFactory(resource=self.resource, name="Someone else's")

        response = self.post_json(
            reverse("create_overlay", args=[self.content.pk]),
            {"name": "My copy", "overlay_id_to_copy": borrowed.pk},
        )

        self.assertEqual(response.status_code, 200)
        copy = Overlay.objects.get(name="My copy")
        self.assertEqual(copy.owner_id, self.owner.pk)
        self.content.refresh_from_db()
        self.assertEqual(self.content.overlay_id, copy.pk)

    def test_an_overlay_a_collaborator_creates_belongs_to_the_playlist_owner(self):
        collaborator = UserFactory(student=True)
        PlaylistUserAccessFactory(
            playlist=self.playlist,
            user=collaborator,
            playlist_role=PlaylistRole.COLLABORATOR,
        )
        login(self.client, collaborator)

        response = self.post_json(
            reverse("create_overlay", args=[self.content.pk]), {"name": "Made by a TA"}
        )

        self.assertEqual(response.status_code, 200)
        overlay = Overlay.objects.get(name="Made by a TA")
        self.assertEqual(overlay.owner_id, self.owner.pk)
        response = self.post_json(
            reverse("update_overlay_name", args=[overlay.pk]), {"name": "Renamed"}
        )
        self.assertEqual(response.status_code, 200)

        OverlayFactory(resource=self.resource, owner=self.owner, name="Taken")
        response = self.post_json(
            reverse("update_overlay_name", args=[overlay.pk]), {"name": "Taken"}
        )
        self.assertContains(response, "The overlay's owner already", status_code=409)

    def test_copying_an_overlay_the_user_cannot_read_is_refused(self):
        unreadable = OverlayFactory(resource=ResourceFactory())

        response = self.post_json(
            reverse("create_overlay", args=[self.content.pk]),
            {"name": "Stolen copy", "overlay_id_to_copy": unreadable.pk},
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(Overlay.objects.filter(name="Stolen copy").exists())

    def test_the_owner_may_import_an_srt_track_and_export_it_as_vtt(self):
        srt = SimpleUploadedFile(
            "imported.srt", b"1\n00:00:01,000 --> 00:00:02,500\nHello\n"
        )

        response = self.client.post(
            reverse("create_subtitle_track", args=[self.content.pk]),
            {
                "create_mode": "empty",
                "name": "Imported",
                "language": LanguageFactory().pk,
                "subtitles_file": srt,
            },
        )

        self.assertEqual(response.status_code, 201, response.content[:200])
        subtitle = Subtitle.objects.get(pk=response.json()["id"])
        self.assertEqual(subtitle.owner_id, self.owner.pk)
        response = self.client.get(reverse("export_subtitle_track", args=[subtitle.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment;", response["Content-Disposition"])
        body = b"".join(response.streaming_content).decode()
        self.assertTrue(body.startswith("WEBVTT\n\n"))
        self.assertIn("00:00:01.000 --> 00:00:02.500\nHello", body)

    def test_the_owner_may_rename_their_overlay(self):
        response = self.post_json(
            reverse("update_overlay_name", args=[self.overlay.pk]),
            {"name": "Renamed"},
        )

        self.assertEqual(response.status_code, 200)
        self.overlay.refresh_from_db()
        self.assertEqual(self.overlay.name, "Renamed")

    def test_a_blank_overlay_name_is_refused(self):
        response = self.post_json(
            reverse("update_overlay_name", args=[self.overlay.pk]),
            {"name": "   "},
        )

        self.assertEqual(response.status_code, 400)
        self.overlay.refresh_from_db()
        self.assertEqual(self.overlay.name, "Original")

    def test_unnamed_new_tracks_are_numbered_after_the_highest_default_name(self):
        url = reverse("create_track", args=[self.overlay.pk])
        self.post_json(url, {"track_name": "Track 5"})
        self.post_json(url, {"track_name": "   "})
        self.post_json(url, {})

        self.assertEqual(
            [track.name for track in self.overlay.get_tracks()],
            ["Track 1", "Track 5", "Track 6", "Track 7"],
        )

    def test_a_track_name_already_in_the_overlay_is_refused(self):
        create = self.post_json(
            reverse("create_track", args=[self.overlay.pk]),
            {"track_name": "Track 1"},
        )
        other = TrackFactory(overlay=self.overlay, name="Other")
        rename = self.post_json(
            reverse("update_track_name", args=[other.pk]), {"new_value": "Track 1"}
        )

        self.assertEqual((create.status_code, rename.status_code), (409, 409))
        self.assertEqual(
            [track.name for track in self.overlay.get_tracks()],
            ["Track 1", "Other"],
        )

    def test_the_owner_may_select_a_readable_overlay_from_another_owner(self):
        borrowed = OverlayFactory(resource=self.resource)

        response = self.post_json(
            reverse("select_overlay", args=[self.content.pk]),
            {"overlay_id": borrowed.pk},
        )

        self.assertEqual(response.status_code, 200)
        self.content.refresh_from_db()
        self.assertEqual(self.content.overlay_id, borrowed.pk)

    def test_the_owner_may_create_content_from_an_accessible_resource(self):
        response = self.post_json(
            reverse("create_content", args=[self.playlist.pk]),
            {"title": "New content", "resource_file_id": self.resource_file.pk},
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            Content.objects.filter(playlist=self.playlist, title="New content").exists()
        )

    def test_creating_content_with_an_existing_playlist_title_returns_conflict(self):
        response = self.post_json(
            reverse("create_content", args=[self.playlist.pk]),
            {"title": self.content.title, "resource_file_id": self.resource_file.pk},
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            response.content.decode(),
            "This playlist already has a content with that title.",
        )
        self.assertEqual(
            self.playlist.contents.filter(title=self.content.title).count(), 1
        )

    def test_creating_content_from_an_inaccessible_resource_is_refused(self):
        foreign_file = ResourceFileFactory()

        response = self.post_json(
            reverse("create_content", args=[self.playlist.pk]),
            {"title": "Off limits", "resource_file_id": foreign_file.pk},
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(Content.objects.filter(title="Off limits").exists())

    def test_the_owner_may_view_and_delete_their_content(self):
        self.assertEqual(
            self.client.get(
                reverse("display_content_info", args=[self.content.pk])
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.delete(
                reverse("delete_content", args=[self.content.pk])
            ).status_code,
            200,
        )

    def test_the_owner_may_delete_their_playlist(self):
        response = self.client.delete(
            reverse("delete_playlist", args=[self.playlist.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            type(self.playlist).objects.filter(pk=self.playlist.pk).exists()
        )

    def test_an_instructor_may_create_a_playlist(self):
        response = self.post_json(
            reverse("create_playlist"), {"name": "Brand new playlist"}
        )

        playlist = type(self.playlist).objects.get(name="Brand new playlist")
        playlist_url = reverse("playlist_info", args=[playlist.pk])
        self.assertEqual(response.json()["url"], f"{playlist_url}?new_playlist=true")

        page = self.client.get(response.json()["url"])
        self.assertContains(page, "Playlist created.")

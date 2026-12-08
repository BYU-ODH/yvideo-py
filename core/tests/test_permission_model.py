"""The model-layer permission rules from issue #111 that no inverted exploit covers.

These are the places where the work adds or expires access rather than removing it: the
term window that governs course-derived reads, ownerless overlays, resource-access
inheritance, and file-key expiry.
"""

from datetime import timedelta
import json
import time

from django.test import TestCase
from django.test import modify_settings
from django.urls import reverse
from django.utils import timezone

from core.factories import ContentFactory
from core.factories import CourseFactory
from core.factories import OverlayFactory
from core.factories import PlaylistFactory
from core.factories import PlaylistUserAccessFactory
from core.factories import ResourceAccessFactory
from core.factories import ResourceFactory
from core.factories import ResourceFileFactory
from core.factories import ResourceFileKeyFactory
from core.factories import SubtitleFactory
from core.factories import UserCourseFactory
from core.factories import UserFactory
from core.models import TERM_GRACE_PERIOD
from core.models import PlaylistRole
from core.models import ResourceFileKey
from core.models import User
from core.models import YearTerm
from core.models import active_yearterm_objects
from core.models import active_yearterms
from core.utils import estimate_current_yearterm
from core.youtube_utils import get_or_create_youtube_resource


class ActiveYeartermsTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.term = YearTerm.objects.create(
            yearterm="20265",
            start_date_time=self.now - timedelta(days=30),
            end_date_time=self.now + timedelta(days=30),
        )

    def test_a_term_in_progress_is_active(self):
        self.assertEqual(active_yearterm_objects(self.now), [self.term])
        self.assertEqual(active_yearterms(self.now), [self.term.yearterm])

    def test_lookahead_includes_terms_starting_at_the_cutoff_but_not_later(self):
        lookahead = timedelta(days=365)
        cutoff = self.now + lookahead
        upcoming = YearTerm.objects.create(
            yearterm="20275",
            start_date_time=cutoff,
            end_date_time=cutoff + timedelta(days=90),
        )
        YearTerm.objects.create(
            yearterm="20281",
            start_date_time=cutoff + timedelta(days=1),
            end_date_time=cutoff + timedelta(days=91),
        )

        self.assertEqual(
            active_yearterm_objects(self.now, lookahead=lookahead),
            [self.term, upcoming],
        )
        self.assertEqual(active_yearterms(self.now), [self.term.yearterm])

    def test_the_window_covers_the_grace_period_on_both_sides(self):
        cases = [
            (self.term.start_date_time - TERM_GRACE_PERIOD - timedelta(days=1), False),
            (self.term.start_date_time - TERM_GRACE_PERIOD, True),
            (self.term.start_date_time + timedelta(days=1), True),
            (self.term.end_date_time - timedelta(days=1), True),
            (self.term.end_date_time + TERM_GRACE_PERIOD, True),
            (self.term.end_date_time + TERM_GRACE_PERIOD + timedelta(days=1), False),
        ]
        for moment, expected in cases:
            with self.subTest(moment=moment):
                self.assertEqual(self.term.is_active(moment), expected)
                self.assertEqual(
                    active_yearterm_objects(moment), [self.term] if expected else []
                )

    def test_a_term_outside_its_window_is_not_returned_while_another_is_cached(self):
        neighbour = YearTerm.objects.create(
            yearterm="20271",
            start_date_time=self.term.end_date_time + timedelta(days=60),
            end_date_time=self.term.end_date_time + timedelta(days=150),
        )

        during_neighbour = active_yearterms(
            neighbour.start_date_time + timedelta(days=1)
        )

        self.assertEqual(during_neighbour, ["20271"])

    def test_two_consecutive_terms_overlap_at_a_boundary(self):
        neighbour = YearTerm.objects.create(
            yearterm="20271",
            start_date_time=self.term.end_date_time + timedelta(days=7),
            end_date_time=self.term.end_date_time + timedelta(days=100),
        )

        boundary = self.term.end_date_time + timedelta(days=1)

        self.assertEqual(active_yearterm_objects(boundary), [self.term, neighbour])
        self.assertEqual(active_yearterms(boundary), ["20265", "20271"])

    def test_an_empty_cache_falls_back_to_the_estimate(self):
        """Failing closed would lock every student out of every course playlist."""
        YearTerm.objects.all().delete()
        self.assertEqual(active_yearterm_objects(), [])

        with self.assertLogs("core.models", level="ERROR"):
            fallback = active_yearterms()

        self.assertEqual(fallback, [estimate_current_yearterm()])

    def test_a_stale_cache_falls_back_to_the_estimate(self):
        far_future = timezone.now() + timedelta(days=365 * 5)
        self.assertEqual(active_yearterm_objects(far_future), [])

        with self.assertLogs("core.models", level="ERROR"):
            fallback = active_yearterms(far_future)

        self.assertEqual(len(fallback), 1)


class CourseDerivedAccessTests(TestCase):
    """#360 / fact 2: the one place this work adds access rather than removing it."""

    def setUp(self):
        self.now = timezone.now()
        self.term = YearTerm.objects.create(
            yearterm="20265",
            start_date_time=self.now - timedelta(days=30),
            end_date_time=self.now + timedelta(days=30),
        )
        self.course = CourseFactory(yearterm="20265")
        self.owner = UserFactory(instructor=True)
        self.playlist = PlaylistFactory(owner=self.owner, published=True)
        self.playlist.courses.add(self.course)
        self.content = ContentFactory(playlist=self.playlist, published=True)
        self.student = UserFactory(student=True)
        UserCourseFactory(user=self.student, course=self.course)

    def test_a_currently_enrolled_student_can_view_the_content(self):
        self.assertTrue(self.content.can_be_viewed_by(self.student))
        self.assertTrue(self.playlist.can_be_viewed_by(self.student))

    def test_an_enrollment_from_an_expired_term_does_not_grant_access(self):
        self.course.yearterm = "20241"
        self.course.save()

        self.assertFalse(self.content.can_be_viewed_by(self.student))

    def test_an_unpublished_playlist_is_not_visible_to_an_enrolled_student(self):
        self.playlist.published = False
        self.playlist.save()

        self.assertFalse(self.playlist.can_be_viewed_by(self.student))

    def test_an_archived_playlist_is_not_visible_to_an_enrolled_student(self):
        self.playlist.archived = True
        self.playlist.save()

        self.assertFalse(self.playlist.can_be_viewed_by(self.student))

    def test_the_owner_sees_an_unpublished_playlist(self):
        self.playlist.published = False
        self.playlist.save()

        self.assertTrue(self.playlist.can_be_viewed_by(self.owner))

    def test_a_student_in_a_different_course_has_no_access(self):
        other_student = UserFactory(student=True)
        UserCourseFactory(user=other_student, course=CourseFactory(yearterm="20265"))

        self.assertFalse(self.content.can_be_viewed_by(other_student))

    def test_the_listing_hides_playlists_the_student_could_not_open(self):
        unpublished = PlaylistFactory(owner=self.owner, published=False)
        unpublished.courses.add(self.course)
        archived = PlaylistFactory(owner=self.owner, published=True, archived=True)
        archived.courses.add(self.course)
        self.client.force_login(self.student)
        session = self.client.session
        session["oidc_id_token_expiration"] = time.time() + 3600
        session.save()

        response = self.client.get(reverse("playlists"))

        listed = [
            playlist["pk"]
            for yearterm in response.context["assigned_courses_by_yearterm"]
            for course in yearterm["assigned_playlists"]
            for playlist in course["playlists"]
        ]
        self.assertEqual(listed, [self.playlist.pk])
        assigned_playlists = response.context["assigned_courses_by_yearterm"][0][
            "assigned_playlists"
        ]
        self.assertEqual(
            [
                (group["heading"], [p["pk"] for p in group["playlists"]])
                for group in assigned_playlists
            ],
            [(str(self.course), [self.playlist.pk])],
        )


class ResourceAccessTests(TestCase):
    def setUp(self):
        self.instructor = UserFactory(instructor=True)
        self.granted_resource = ResourceFactory()
        ResourceAccessFactory(user=self.instructor, resource=self.granted_resource)
        self.ungranted_resource = ResourceFactory()
        self.library_resource = ResourceFactory(
            checked_out_from_hbll=True, byu_call_number="PN1997 .G73 2014"
        )
        self.youtube_resource = get_or_create_youtube_resource("abcdefghijk", "other")

    def test_an_explicit_grant_gives_access(self):
        self.assertTrue(self.instructor.can_access_resource(self.granted_resource))

    def test_no_grant_means_no_access(self):
        self.assertFalse(self.instructor.can_access_resource(self.ungranted_resource))

    def test_every_instructor_reaches_a_byu_library_resource(self):
        self.assertTrue(self.library_resource.belongs_to_byu_library)
        self.assertTrue(self.instructor.can_access_resource(self.library_resource))

    def test_other_byu_library_counts_too(self):
        other = ResourceFactory(
            checked_out_from_other_byu_library=True, byu_call_number="PN1997 .G73 2014"
        )

        self.assertTrue(self.instructor.can_access_resource(other))

    def test_every_instructor_reaches_a_youtube_resource(self):
        self.assertTrue(self.instructor.can_access_resource(self.youtube_resource))

    def test_a_student_does_not_reach_a_youtube_resource(self):
        student = UserFactory(student=True)

        self.assertFalse(student.can_access_resource(self.youtube_resource))

    def test_a_student_does_not_reach_a_byu_library_resource(self):
        student = UserFactory(student=True)

        self.assertFalse(student.can_access_resource(self.library_resource))

    def test_a_lab_assistant_reaches_everything(self):
        lab_assistant = UserFactory(student=True, lab_assistant=True)

        self.assertTrue(lab_assistant.can_access_resource(self.ungranted_resource))

    def test_a_lab_assistant_cannot_own_playlists(self):
        lab_assistant = UserFactory(student=True, lab_assistant=True)

        self.assertFalse(lab_assistant.is_instructor)

    def test_a_ta_inherits_every_grant_the_instructor_holds(self):
        ta = UserFactory(instructor=True)
        PlaylistUserAccessFactory(
            playlist=PlaylistFactory(owner=self.instructor),
            user=ta,
            playlist_role=PlaylistRole.COLLABORATOR,
        )

        self.assertTrue(ta.can_access_resource(self.granted_resource))
        self.assertFalse(ta.can_access_resource(self.ungranted_resource))

    def test_a_read_only_member_inherits_nothing(self):
        student = UserFactory(student=True)
        PlaylistUserAccessFactory(
            playlist=PlaylistFactory(owner=self.instructor),
            user=student,
            playlist_role=PlaylistRole.STUDENT,
        )

        self.assertFalse(student.can_access_resource(self.granted_resource))

    def test_the_library_listing_matches_the_predicate(self):
        visible = set(self.instructor.accessible_resources())

        self.assertEqual(
            visible,
            {self.granted_resource, self.library_resource, self.youtube_resource},
        )

    @modify_settings(
        MIDDLEWARE={"remove": ["mozilla_django_oidc.middleware.SessionRefresh"]}
    )
    def test_youtube_videos_are_not_offered_when_creating_content_from_a_resource(
        self,
    ):
        playlist = PlaylistFactory(owner=self.instructor)
        self.client.force_login(self.instructor)

        response = self.client.get(
            reverse("render_create_from_resource_resources", args=[playlist.pk])
        )

        self.assertContains(response, self.library_resource.name)
        self.assertNotContains(response, "YouTube abcdefghijk")


class OverlaySharingTests(TestCase):
    def setUp(self):
        self.owner = UserFactory(instructor=True)
        self.resource = ResourceFactory()
        ResourceAccessFactory(user=self.owner, resource=self.resource)
        self.overlay = OverlayFactory(owner=self.owner, resource=self.resource)

    def test_an_instructor_with_resource_access_may_read_but_not_edit(self):
        borrower = UserFactory(instructor=True)
        ResourceAccessFactory(user=borrower, resource=self.resource)

        self.assertTrue(self.overlay.can_be_read_by(borrower))
        self.assertFalse(self.overlay.can_be_edited_by(borrower))

    def test_an_instructor_without_resource_access_may_not_read(self):
        stranger = UserFactory(instructor=True)

        self.assertFalse(self.overlay.can_be_read_by(stranger))

    def test_a_student_may_not_read_overlays(self):
        """D6 falls out of D1: can_access_resource is False for every plain student."""
        student = UserFactory(student=True)

        self.assertFalse(self.overlay.can_be_read_by(student))

    def test_instructors_share_overlays_on_the_same_youtube_video(self):
        youtube_overlay = OverlayFactory(
            owner=self.owner,
            resource=get_or_create_youtube_resource("abcdefghijk", "owner"),
        )

        self.assertTrue(youtube_overlay.can_be_read_by(UserFactory(instructor=True)))

    def test_the_chooser_lists_readable_overlays_and_marks_the_read_only_ones(self):
        from core.views_video_editor import overlay_choices

        borrower = UserFactory(instructor=True)
        ResourceAccessFactory(user=borrower, resource=self.resource)
        own_overlay = OverlayFactory(owner=borrower, resource=self.resource)
        content = ContentFactory(
            playlist=PlaylistFactory(owner=borrower),
            resource_file=ResourceFileFactory(resource=self.resource),
        )

        choices = {
            choice["overlay"].pk: choice["can_edit"]
            for choice in overlay_choices(content, borrower)
        }

        self.assertTrue(choices[own_overlay.pk])
        self.assertFalse(choices[self.overlay.pk])


class SubtitlePermissionTests(TestCase):
    def setUp(self):
        self.owner = UserFactory(instructor=True)
        self.resource = ResourceFactory()
        ResourceAccessFactory(user=self.owner, resource=self.resource)
        self.subtitle = SubtitleFactory(resource=self.resource, owner=self.owner)

    def test_the_owner_may_edit(self):
        self.assertTrue(self.subtitle.can_be_edited_by(self.owner))

    def test_the_owners_ta_may_edit(self):
        ta = UserFactory(instructor=True)
        PlaylistUserAccessFactory(
            playlist=PlaylistFactory(owner=self.owner),
            user=ta,
            playlist_role=PlaylistRole.COLLABORATOR,
        )

        self.assertTrue(self.subtitle.can_be_edited_by(ta))

    def test_an_instructor_with_resource_access_may_read_but_not_edit(self):
        borrower = UserFactory(instructor=True)
        ResourceAccessFactory(user=borrower, resource=self.resource)

        self.assertTrue(self.subtitle.can_be_read_by(borrower))
        self.assertFalse(self.subtitle.can_be_edited_by(borrower))

    def test_a_student_may_not_read_subtitles_outside_the_player(self):
        self.assertFalse(self.subtitle.can_be_read_by(UserFactory(student=True)))


class ResourceFileKeyTests(TestCase):
    def setUp(self):
        self.owner = UserFactory(instructor=True)
        self.resource_file = ResourceFileFactory()
        self.content = ContentFactory(
            playlist=PlaylistFactory(owner=self.owner),
            resource_file=self.resource_file,
        )

    def test_a_fresh_key_is_usable_by_its_own_user(self):
        key = self.owner.get_resource_filekey(self.content)

        self.assertTrue(key.can_be_used_by(self.owner))

    def test_a_key_is_not_usable_by_another_user(self):
        key = self.owner.get_resource_filekey(self.content)

        self.assertFalse(key.can_be_used_by(UserFactory(instructor=True)))

    def test_an_expired_key_is_refused(self):
        key = ResourceFileKeyFactory(user=self.owner, resource_file=self.resource_file)
        ResourceFileKey.objects.filter(pk=key.pk).update(
            created_at=timezone.now() - timedelta(hours=25)
        )
        key.refresh_from_db()

        self.assertTrue(key.is_expired())
        self.assertFalse(key.can_be_used_by(self.owner))

    def test_an_expired_key_is_replaced_rather_than_reused(self):
        stale = ResourceFileKeyFactory(
            user=self.owner, resource_file=self.resource_file
        )
        ResourceFileKey.objects.filter(pk=stale.pk).update(
            created_at=timezone.now() - timedelta(hours=25)
        )

        fresh = self.owner.get_resource_filekey(self.content)

        self.assertNotEqual(fresh.pk, stale.pk)
        self.assertFalse(fresh.is_expired())

    def test_expired_keys_are_pruned_rather_than_accumulating(self):
        stale = ResourceFileKeyFactory(
            user=self.owner, resource_file=self.resource_file
        )
        ResourceFileKey.objects.filter(pk=stale.pk).update(
            created_at=timezone.now() - timedelta(hours=25)
        )

        self.owner.get_resource_filekey(self.content)

        self.assertFalse(ResourceFileKey.objects.filter(pk=stale.pk).exists())

    def test_a_valid_key_is_reused_within_the_window(self):
        first = self.owner.get_resource_filekey(self.content)
        second = self.owner.get_resource_filekey(self.content)

        self.assertEqual(first.pk, second.pk)

    def test_no_key_is_issued_for_content_the_user_cannot_view(self):
        stranger = UserFactory(student=True)

        self.assertIsNone(stranger.get_resource_filekey(self.content))


class SpoofingCarriesWriteAccessTests(TestCase):
    """A6: a spoofed session holds the spoofed user's permissions, writes included."""

    def setUp(self):
        self.instructor = UserFactory(instructor=True)
        self.playlist = PlaylistFactory(owner=self.instructor)
        self.lab_assistant = UserFactory(student=True, lab_assistant=True)
        self.client.force_login(self.lab_assistant)
        session = self.client.session
        session["oidc_id_token_expiration"] = time.time() + 3600
        session["spoof_user_id"] = self.instructor.pk
        session.save()

    def test_a_spoofed_session_may_write_as_the_spoofed_instructor(self):
        response = self.client.post(
            reverse("update_playlist_name", args=[self.playlist.pk]),
            data=json.dumps({"new_value": "Renamed while spoofing"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"name": "Renamed while spoofing"})
        self.playlist.refresh_from_db()
        self.assertEqual(self.playlist.name, "Renamed while spoofing")

    def test_the_lab_assistant_alone_could_not_have_done_that(self):
        self.assertFalse(self.playlist.can_be_edited_by(self.lab_assistant))


class InstructorCapabilityTests(TestCase):
    def test_privilege_level_makes_an_instructor(self):
        self.assertTrue(UserFactory(instructor=True).is_instructor)

    def test_the_override_makes_an_instructor(self):
        from core.models import PrivilegeLevel

        user = UserFactory(
            student=True,
            privilege_level_override=PrivilegeLevel.INSTRUCTOR,
            privilege_level_override_expires_at=timezone.now() + timedelta(days=1),
        )

        self.assertTrue(user.is_instructor)

    def test_an_expired_override_grants_nothing(self):
        from core.models import PrivilegeLevel

        user = UserFactory(
            student=True,
            privilege_level_override=PrivilegeLevel.INSTRUCTOR,
            privilege_level_override_expires_at=timezone.now() - timedelta(days=1),
        )

        self.assertFalse(user.is_instructor)

    def test_an_admin_is_an_instructor(self):
        self.assertTrue(UserFactory(admin=True).is_instructor)

    def test_a_student_is_not(self):
        self.assertFalse(UserFactory(student=True).is_instructor)

    def test_is_staff_alone_grants_nothing(self):
        """A3: is_staff is the Django admin flag, not a Y-Video role."""
        staff = User.objects.create_user(username="123456789", is_staff=True)
        content = ContentFactory(published=True)

        self.assertFalse(staff.is_instructor)
        self.assertFalse(content.can_be_viewed_by(staff))

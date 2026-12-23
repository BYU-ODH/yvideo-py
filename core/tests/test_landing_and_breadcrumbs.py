from datetime import timedelta

from django.db import connection
from django.test import TestCase
from django.test import modify_settings
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from ..factories import ContentFactory
from ..factories import CourseFactory
from ..factories import PlaylistFactory
from ..factories import PlaylistUserAccessFactory
from ..factories import UserCourseFactory
from ..factories import UserFactory
from ..models import PlaylistRole
from ..models import YearTerm


@modify_settings(
    MIDDLEWARE={"remove": ["mozilla_django_oidc.middleware.SessionRefresh"]}
)
@override_settings(DEBUG=True)
class LandingPageTests(TestCase):
    def setUp(self):
        self.instructor = UserFactory(instructor=True, netid="instr1")
        self.student = UserFactory(student=True, netid="stud1")
        self.ta = UserFactory(student=True, netid="ta1")
        self.collaborating_instructor = UserFactory(
            instructor=True, netid="collabinstr"
        )
        self.playlist = PlaylistFactory(owner=self.instructor)
        PlaylistUserAccessFactory(
            user=self.ta,
            playlist=self.playlist,
            playlist_role=PlaylistRole.COLLABORATOR,
        )
        PlaylistUserAccessFactory(
            user=self.collaborating_instructor,
            playlist=self.playlist,
            playlist_role=PlaylistRole.COLLABORATOR,
        )

    def test_root_redirects_to_playlists(self):
        self.client.force_login(self.student)

        response = self.client.get("/")

        self.assertRedirects(response, reverse("playlists"))

    def test_root_redirects_instructors_too(self):
        self.client.force_login(self.instructor)

        response = self.client.get("/")

        self.assertRedirects(response, reverse("playlists"))

    def test_about_page_no_longer_offers_a_sign_in_link(self):
        """The whole site is behind LoginRequiredMiddleware, so the button could only
        ever be seen by someone already signed in."""
        self.client.force_login(self.student)

        response = self.client.get(reverse("about"))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, reverse("oidc_authentication_init"))

    def test_whats_new_page_renders(self):
        """Asserts on structure, not wording: the copy on this page is expected to be
        rewritten as the legacy differences shift."""
        self.client.force_login(self.student)

        response = self.client.get(reverse("whats_new"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "prose-page")

    def test_student_only_sees_assigned_playlists(self):
        """Asserts that a student who is not a TA or co-instructor does not see the My Playlists section
        because the section never renders"""
        self.client.force_login(self.student)
        response = self.client.get("/playlists/")
        self.assertNotContains(response, "my-playlists-wrapper")
        self.assertNotContains(response, "collaborator-playlists-wrapper")
        self.assertContains(response, "playlists-wrapper")

    def test_instructor_sees_correct_playlists(self):
        """Asserts that instructor sees assigned playlists and my playlists"""
        self.client.force_login(self.instructor)
        response = self.client.get("/playlists/")
        self.assertNotContains(response, "collaborator-playlists-wrapper")
        self.assertContains(response, "my-playlists-wrapper")
        self.assertContains(response, "playlists-wrapper")

    def test_ta_sees_collaborator_and_assigned_playlists(self):
        """Asserts that TA can see collaborator playlists and assigned playlists"""
        self.client.force_login(self.ta)
        response = self.client.get("/playlists/")
        self.assertNotContains(response, "my-playlists-wrapper")
        self.assertContains(response, "collaborator-playlists-wrapper")
        self.assertContains(response, "playlists-wrapper")

    def test_instructor_sees_all_playlists_when_set_as_collaborator(self):
        """Asserts that instructor acting as collaborator on a playlist sees all playlist types"""
        self.client.force_login(self.collaborating_instructor)
        response = self.client.get("/playlists/")
        self.assertContains(response, "my-playlists-wrapper")
        self.assertContains(response, "collaborator-playlists-wrapper")
        self.assertContains(response, "playlists-wrapper")

    def test_collaborator_and_student_grants_do_not_overlap(self):
        published = PlaylistFactory(
            owner=self.instructor, name="Published", published=True
        )
        PlaylistUserAccessFactory(
            user=self.ta, playlist=published, playlist_role=PlaylistRole.COLLABORATOR
        )
        PlaylistUserAccessFactory(
            user=self.student, playlist=published, playlist_role=PlaylistRole.STUDENT
        )

        self.client.force_login(self.ta)
        context = self.client.get("/playlists/").context
        self.assertIn(
            published.pk, [p["pk"] for p in context["collaborator_playlists"]]
        )
        self.assertEqual(context["assigned_courses_by_yearterm"], [])

        self.client.force_login(self.student)
        context = self.client.get("/playlists/").context
        self.assertEqual(context["collaborator_playlists"], [])
        individual_playlist_ids = [
            playlist["pk"]
            for yearterm in context["assigned_courses_by_yearterm"]
            for group in yearterm["assigned_playlists"]
            if group["heading"] == "Individually assigned playlists"
            for playlist in group["playlists"]
        ]
        self.assertEqual(individual_playlist_ids, [published.pk])


@modify_settings(
    MIDDLEWARE={"remove": ["mozilla_django_oidc.middleware.SessionRefresh"]}
)
@override_settings(DEBUG=True)
class AssignedPlaylistTests(TestCase):
    def setUp(self):
        now = timezone.now()
        self.yearterm = "20265"
        YearTerm.objects.create(
            yearterm=self.yearterm,
            start_date_time=now - timedelta(days=30),
            end_date_time=now + timedelta(days=30),
        )
        self.student = UserFactory(student=True)
        self.course = CourseFactory(yearterm=self.yearterm)
        self.playlist = PlaylistFactory(published=True, courses=[self.course])
        self.client.force_login(self.student)

    def test_student_without_course_enrollments_sees_individually_assigned_playlist(
        self,
    ):
        PlaylistUserAccessFactory(
            user=self.student,
            playlist=self.playlist,
            playlist_role=PlaylistRole.STUDENT,
            yearterm=self.yearterm,
        )
        response = self.client.get(reverse("playlists"))

        self.assertEqual(response.status_code, 200)
        yearterms = response.context["assigned_courses_by_yearterm"]
        self.assertEqual(len(yearterms), 1)
        assigned_playlists = [
            group for yearterm in yearterms for group in yearterm["assigned_playlists"]
        ]
        self.assertEqual(
            [group["heading"] for group in assigned_playlists],
            ["Individually assigned playlists"],
        )
        individual_playlist_ids = [
            playlist["pk"]
            for group in assigned_playlists
            if group["heading"] == "Individually assigned playlists"
            for playlist in group["playlists"]
        ]
        self.assertEqual(individual_playlist_ids, [self.playlist.pk])
        self.assertContains(response, self.playlist.name)

    def test_course_playlists_are_not_repeated_in_individual_assignments(self):
        other_course = CourseFactory(yearterm=self.yearterm)
        other_playlist = PlaylistFactory(published=True, courses=[other_course])
        individual_playlist = PlaylistFactory(published=True)
        for course in (self.course, other_course):
            UserCourseFactory(user=self.student, course=course)
        for playlist in (self.playlist, other_playlist, individual_playlist):
            PlaylistUserAccessFactory(
                user=self.student, playlist=playlist, yearterm=self.yearterm
            )

        response = self.client.get(reverse("playlists"))

        self.assertEqual(
            {
                group["heading"]: [p["pk"] for p in group["playlists"]]
                for yearterm in response.context["assigned_courses_by_yearterm"]
                for group in yearterm["assigned_playlists"]
            },
            {
                str(self.course): [self.playlist.pk],
                str(other_course): [other_playlist.pk],
                "Individually assigned playlists": [individual_playlist.pk],
            },
        )

    def test_individual_assignments_hide_unpublished_and_archived_playlists(self):
        unpublished = PlaylistFactory(published=False)
        archived = PlaylistFactory(published=True, archived=True)
        for playlist in (self.playlist, unpublished, archived):
            PlaylistUserAccessFactory(
                user=self.student, playlist=playlist, yearterm=self.yearterm
            )

        response = self.client.get(reverse("playlists"))

        individual_playlist_ids = [
            playlist["pk"]
            for yearterm in response.context["assigned_courses_by_yearterm"]
            for group in yearterm["assigned_playlists"]
            if group["heading"] == "Individually assigned playlists"
            for playlist in group["playlists"]
        ]
        self.assertEqual(individual_playlist_ids, [self.playlist.pk])
        self.assertNotContains(response, unpublished.name)
        self.assertNotContains(response, archived.name)

    def test_a_playlist_assigned_several_ways_is_listed_once(self):
        lab_section = CourseFactory(yearterm=self.yearterm)
        self.playlist.courses.add(lab_section)
        for course in (self.course, lab_section):
            UserCourseFactory(user=self.student, course=course)
        PlaylistUserAccessFactory(
            user=self.student, playlist=self.playlist, yearterm=self.yearterm
        )

        response = self.client.get(reverse("playlists"))

        self.assertEqual(
            [
                p["pk"]
                for yearterm in response.context["assigned_courses_by_yearterm"]
                for group in yearterm["assigned_playlists"]
                for p in group["playlists"]
            ],
            [self.playlist.pk],
        )

    def test_page_queries_do_not_grow_with_assigned_playlists(self):
        UserCourseFactory(user=self.student, course=self.course)

        def count_queries():
            with CaptureQueriesContext(connection) as queries:
                self.client.get(reverse("playlists"))
            return len(queries)

        baseline = count_queries()
        for _ in range(3):
            ContentFactory(
                playlist=PlaylistFactory(published=True, courses=[self.course]),
                published=True,
            )
            PlaylistUserAccessFactory(
                user=self.student,
                playlist=PlaylistFactory(published=True),
                yearterm=self.yearterm,
            )
        UserCourseFactory(
            user=self.student, course=CourseFactory(yearterm=self.yearterm)
        )

        self.assertEqual(count_queries(), baseline)


@modify_settings(
    MIDDLEWARE={"remove": ["mozilla_django_oidc.middleware.SessionRefresh"]}
)
@override_settings(DEBUG=True)
class WhatsNewBannerTests(TestCase):
    def setUp(self):
        self.instructor = UserFactory(instructor=True, netid="instr2")
        self.student = UserFactory(student=True, netid="stud2")
        self.lab_assistant = UserFactory(lab_assistant=True, netid="labasst1")

    def _get_playlists(self, user):
        self.client.force_login(user)
        return self.client.get(reverse("playlists"))

    def test_instructors_see_the_banner(self):
        self.assertContains(self._get_playlists(self.instructor), "whats-new-banner")

    def test_lab_assistants_see_the_banner(self):
        self.assertContains(self._get_playlists(self.lab_assistant), "whats-new-banner")

    def test_students_do_not_see_the_banner(self):
        self.assertNotContains(self._get_playlists(self.student), "whats-new-banner")

    def test_students_get_no_create_playlist_form(self):
        """playlists.js dereferences #new-playlist-form, so its absence for students is
        the precondition behind that module's null guard."""
        self.assertNotContains(self._get_playlists(self.student), "new-playlist-form")


@modify_settings(
    MIDDLEWARE={"remove": ["mozilla_django_oidc.middleware.SessionRefresh"]}
)
@override_settings(DEBUG=True)
class BreadcrumbTests(TestCase):
    def setUp(self):
        self.instructor = UserFactory(instructor=True, netid="instr3")
        self.playlist = PlaylistFactory(owner=self.instructor, name="Phonetics 101")

    def test_playlists_page_shows_no_trail(self):
        """A lone root crumb would only restate the page's own heading."""
        self.client.force_login(self.instructor)

        response = self.client.get(reverse("playlists"))

        self.assertNotContains(response, 'aria-label="Breadcrumb"')

    def test_playlist_info_trails_back_to_playlists(self):
        self.client.force_login(self.instructor)

        response = self.client.get(
            reverse("playlist_info", args=[self.playlist.pk]),
        )

        self.assertContains(response, 'aria-label="Breadcrumb"')
        self.assertContains(response, f'href="{reverse("playlists")}"')
        self.assertContains(response, 'aria-current="page"')
        self.assertContains(response, "Phonetics 101")

    def test_whats_new_trails_back_to_playlists(self):
        self.client.force_login(self.instructor)

        response = self.client.get(reverse("whats_new"))

        self.assertContains(response, 'aria-label="Breadcrumb"')
        self.assertContains(response, f'href="{reverse("playlists")}"')

    def assertTrailEndsAt(self, response, label):
        self.assertContains(response, 'aria-label="Breadcrumb"')
        self.assertEqual(
            [(c["label"], c["url"]) for c in response.context["breadcrumbs"]],
            [("Playlists", reverse("playlists")), (label, None)],
        )

    def test_intake_form_has_breadcrumbs(self):
        self.client.force_login(self.instructor)

        response = self.client.get(reverse("request_resource"))

        self.assertTrailEndsAt(response, "Request a resource")

    def test_resource_requests_page_has_breadcrumbs(self):
        self.client.force_login(UserFactory(lab_assistant=True, netid="labasst5"))

        response = self.client.get(reverse("resource_access_requests"))

        self.assertTrailEndsAt(response, "Resource Requests")


@modify_settings(
    MIDDLEWARE={"remove": ["mozilla_django_oidc.middleware.SessionRefresh"]}
)
@override_settings(DEBUG=True)
class VideoBreadcrumbTests(TestCase):
    """A video's preview and editor are reached through its Details page (#467)."""

    def setUp(self):
        self.instructor = UserFactory(instructor=True, netid="instr4")
        self.course = CourseFactory()
        self.playlist = PlaylistFactory(
            owner=self.instructor, name="Phonetics 101", published=True
        )
        self.playlist.courses.add(self.course)
        self.content = ContentFactory(
            playlist=self.playlist, title="Vowels", published=True
        )
        self.playlist_crumbs = [
            ("Playlists", reverse("playlists")),
            ("Phonetics 101", reverse("playlist_info", args=[self.playlist.pk])),
        ]
        self.details_url = reverse("display_content_info", args=[self.content.pk])

    def trail(self, response):
        self.assertEqual(response.status_code, 200)
        return [(c["label"], c["url"]) for c in response.context["breadcrumbs"]]

    def test_details_sits_directly_under_the_playlist(self):
        self.client.force_login(self.instructor)

        response = self.client.get(self.details_url)

        self.assertEqual(
            self.trail(response),
            [
                *self.playlist_crumbs,
                ("Vowels Details", self.details_url),
            ],
        )

    def test_details_links_to_the_preview(self):
        self.client.force_login(self.instructor)

        response = self.client.get(self.details_url)

        self.assertContains(
            response, f'href="{reverse("player", args=[self.content.pk])}"'
        )

    def test_editor_preview_trails_back_through_details(self):
        self.client.force_login(self.instructor)

        response = self.client.get(reverse("player", args=[self.content.pk]))

        self.assertEqual(
            self.trail(response)[:-1],
            [
                *self.playlist_crumbs,
                ("Vowels Details", self.details_url),
            ],
        )
        self.assertEqual(self.trail(response)[-1][0], "Preview")

    def test_video_editor_trails_back_through_details(self):
        self.client.force_login(self.instructor)

        response = self.client.get(reverse("video_editor", args=[self.content.pk]))

        self.assertEqual(
            self.trail(response)[:-1],
            [
                *self.playlist_crumbs,
                ("Vowels Details", self.details_url),
            ],
        )
        self.assertEqual(self.trail(response)[-1][0], "Editor")
        self.assertContains(response, 'aria-label="Breadcrumb"')

    def test_student_player_trail_skips_details_they_cannot_open(self):
        student = UserFactory(student=True, netid="stud4")
        UserCourseFactory(user=student, course=self.course)
        self.client.force_login(student)

        response = self.client.get(reverse("player", args=[self.content.pk]))

        self.assertEqual(self.trail(response)[:-1], self.playlist_crumbs)
        self.assertEqual(self.trail(response)[-1][0], "Vowels")

    def test_editor_preview_does_not_count_as_a_view(self):
        self.client.force_login(self.instructor)

        self.client.get(reverse("player", args=[self.content.pk]))

        self.content.refresh_from_db()
        self.content.resource.refresh_from_db()
        self.assertEqual(self.content.views, 0)
        self.assertEqual(self.content.resource.views, 0)

    def test_student_returning_with_back_counts_as_one_view(self):
        student = UserFactory(student=True, netid="stud5")
        UserCourseFactory(user=student, course=self.course)
        self.client.force_login(student)

        self.client.get(reverse("player", args=[self.content.pk]))
        self.client.get(reverse("player", args=[self.content.pk]))

        self.content.refresh_from_db()
        self.content.resource.refresh_from_db()
        self.assertEqual(self.content.views, 1)
        self.assertEqual(self.content.resource.views, 1)

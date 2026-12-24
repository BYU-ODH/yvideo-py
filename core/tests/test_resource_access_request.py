"""Two-step resource request: search the library, then request access or intake (#508)."""

from datetime import timedelta
import re

from django.contrib.messages import get_messages
from django.test import TestCase
from django.test import modify_settings
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from reversion.models import Version

from ..factories import ResourceFactory
from ..factories import ResourceFileFactory
from ..factories import UserFactory
from ..models import Language
from ..models import Resource
from ..models import ResourceAccess
from ..models import ResourceAccessRequest
from ..models import ResourceIntakeRequest


@modify_settings(
    MIDDLEWARE={"remove": ["mozilla_django_oidc.middleware.SessionRefresh"]}
)
@override_settings(DEBUG=True)
class ResourceAccessRequestTests(TestCase):
    def setUp(self):
        self.url = reverse("request_resource")
        self.instructor = UserFactory(instructor=True, netid="rar_instr")
        self.resource = ResourceFactory(
            name="Amelie", name_disambiguator="2001", imdb_id="tt0211915"
        )
        self.client.force_login(self.instructor)

    def request_access(self, resource, **compliance):
        data = {
            "acknowledged_compliance": "on",
            "acknowledged_fair_use_limitation": "on",
        }
        return self.client.post(
            reverse("request_resource_access", args=[resource.pk]),
            data | compliance,
        )

    def assertIntakeFormOpen(self, response, is_open):
        tag = re.search(
            r'<details id="resource-intake-details"[^>]*>', response.content.decode()
        )
        self.assertEqual(bool(re.search(r"\sopen\b", tag[0])), is_open)

    def test_the_intake_form_appears_only_after_searching(self):
        response = self.client.get(self.url)

        self.assertNotContains(response, 'id="resource-intake-form"')

        response = self.client.get(self.url, {"q": "Nonexistent film"})

        self.assertContains(response, 'id="resource-intake-form"')
        self.assertContains(response, 'value="Nonexistent film"')

    def test_intake_form_starts_collapsed_only_when_there_are_results(self):
        self.assertIntakeFormOpen(self.client.get(self.url, {"q": "Amelie"}), False)
        self.assertIntakeFormOpen(
            self.client.get(self.url, {"q": "Nonexistent film"}), True
        )

    def test_a_rejected_intake_request_reopens_the_form(self):
        response = self.client.post(f"{self.url}?q=Amelie", {})

        self.assertIntakeFormOpen(response, True)

    def test_search_by_title_shows_imdb_link_and_barcode(self):
        ResourceFileFactory(resource=self.resource, barcode="012345678905")

        response = self.client.get(self.url, {"q": "amel"})

        self.assertContains(response, "Amelie (2001)")
        self.assertContains(response, "https://www.imdb.com/title/tt0211915/")
        self.assertContains(response, "012345678905")
        self.assertContains(response, "Request access")

    def test_search_results_sort_ignoring_case_and_leading_articles(self):
        for name in ["Cherry Ring", "banana Ring", "The Apple Ring"]:
            ResourceFactory(name=name)

        response = self.client.get(self.url, {"q": "ring"})

        names = [r.name for r in response.context["results"]]
        self.assertEqual(names, ["The Apple Ring", "banana Ring", "Cherry Ring"])

    def test_search_by_barcode(self):
        ResourceFileFactory(resource=self.resource, barcode="012345678905")

        response = self.client.get(self.url, {"q": "012345678905"})

        self.assertContains(response, "Amelie (2001)")

    def test_youtube_resources_are_not_listed(self):
        ResourceFactory(name="Amelie trailer", media_type=Resource.MediaType.WEB)

        response = self.client.get(self.url, {"q": "amelie"})

        self.assertNotContains(response, "Amelie trailer")

    def test_requesting_access_keeps_the_search(self):
        response = self.request_access(self.resource, q="ame")

        self.assertRedirects(response, f"{self.url}?q=ame")

    def test_search_results_ask_for_legal_compliance_before_requesting(self):
        response = self.client.get(self.url, {"q": "Amelie"})

        self.assertContains(response, 'id="request-access-modal"')
        self.assertContains(response, 'id="access-acknowledged_compliance"')
        self.assertContains(response, 'id="access-acknowledged_fair_use_limitation"')

    def test_requesting_access_is_pending_until_staff_grant_it(self):
        response = self.request_access(self.resource)

        self.assertRedirects(response, f"{self.url}?q=Amelie")
        self.assertFalse(self.instructor.can_access_resource(self.resource))
        response = self.client.get(self.url, {"q": "Amelie"})
        self.assertContains(response, "Access requested")
        self.assertNotContains(response, "Request access to Amelie")
        self.assertContains(response, "Request a new file of Amelie (2001)")

        lab_assistant = UserFactory(lab_assistant=True, netid="rar_la")
        self.client.force_login(lab_assistant)
        response = self.client.get(reverse("resource_access_requests"))
        self.assertContains(response, "Amelie (2001)")
        self.client.post(
            reverse(
                "approve_resource_access_request",
                args=[ResourceAccessRequest.objects.get().pk],
            )
        )

        self.assertTrue(self.instructor.can_access_resource(self.resource))
        response = self.client.get(reverse("resource_access_requests"))
        self.assertContains(response, "No pending access requests.")
        grant = ResourceAccess.objects.get(user=self.instructor, resource=self.resource)
        approval = Version.objects.get_for_object(grant)
        self.assertEqual(approval.first().revision.user, lab_assistant)
        agreement = Version.objects.get_for_model(ResourceAccessRequest).get(
            revision__user=self.instructor
        )
        self.assertTrue(agreement.field_dict["acknowledged_compliance"])
        self.assertTrue(agreement.field_dict["acknowledged_fair_use_limitation"])
        self.client.force_login(self.instructor)
        response = self.client.get(self.url, {"q": "Amelie"})
        self.assertContains(response, "You already have access")
        self.assertContains(response, "<td>Approved</td>", html=True)
        self.assertContains(response, "<td>Access</td>", html=True)

    def test_requesting_a_new_file_of_an_existing_resource(self):
        english = Language.objects.get(bcp47="en")
        spanish = Language.objects.get(bcp47="es")

        self.request_access(
            self.resource,
            needs_new_file="yes",
            audio_language=spanish.pk,
            subtitle_track_languages=[english.pk],
            date_needed=(timezone.localdate() + timedelta(days=7)).isoformat(),
        )

        access_request = ResourceAccessRequest.objects.get()
        self.assertTrue(access_request.needs_new_file)
        self.assertEqual(access_request.audio_language, spanish)
        self.assertEqual(list(access_request.subtitle_track_languages.all()), [english])
        response = self.client.get(self.url, {"q": "Amelie"})
        self.assertContains(response, "New file requested.")

        self.client.force_login(UserFactory(lab_assistant=True, netid="rar_la"))
        response = self.client.get(reverse("resource_access_requests"))
        self.assertContains(response, "Spanish (es)")
        self.assertContains(
            response,
            reverse("process_resource_access_request", args=[access_request.pk]),
        )
        self.assertContains(response, "Approve access only")

        approve = reverse("approve_resource_access_request", args=[access_request.pk])
        self.client.post(approve)
        self.assertFalse(self.instructor.can_access_resource(self.resource))

        self.client.post(approve, {"denial_reason": "Already have a Spanish copy"})

        self.assertTrue(self.instructor.can_access_resource(self.resource))
        self.client.force_login(self.instructor)
        response = self.client.get(self.url)
        self.assertContains(
            response,
            "Access approved. New file declined: Already have a Spanish copy",
        )

    def test_a_new_file_request_needs_an_audio_language(self):
        response = self.request_access(self.resource, needs_new_file="yes")

        self.assertIn(
            "Your request was not sent",
            str(next(iter(get_messages(response.wsgi_request)))),
        )
        self.assertFalse(ResourceAccessRequest.objects.exists())

    def test_a_new_file_can_be_requested_while_access_is_pending(self):
        self.request_access(self.resource)

        self.request_access(
            self.resource,
            needs_new_file="yes",
            audio_language=Language.objects.get(bcp47="fr").pk,
            date_needed=(timezone.localdate() + timedelta(days=7)).isoformat(),
        )

        self.assertTrue(ResourceAccessRequest.objects.get().needs_new_file)

    def test_file_answers_are_ignored_when_no_new_file_is_needed(self):
        self.request_access(
            self.resource, needs_new_file="no", special_requests="left over"
        )

        self.assertEqual(ResourceAccessRequest.objects.get().special_requests, "")

    def test_someone_with_access_can_request_a_new_file_but_not_access(self):
        ResourceAccess.objects.create(user=self.instructor, resource=self.resource)
        ResourceFileFactory(
            resource=self.resource,
            version="Theatrical cut",
            audio_language=Language.objects.get(bcp47="fr"),
        )

        response = self.client.get(self.url, {"q": "Amelie"})
        self.assertContains(response, "You already have access")
        self.assertContains(response, "Request a new file of Amelie (2001)")
        self.assertContains(response, "<td>Theatrical cut</td>", html=True)
        self.assertContains(response, "<td>French (fr)</td>", html=True)

        self.request_access(self.resource, needs_new_file="no")
        self.assertFalse(ResourceAccessRequest.objects.exists())

        self.request_access(
            self.resource,
            needs_new_file="yes",
            audio_language=Language.objects.get(bcp47="en").pk,
            date_needed=(timezone.localdate() + timedelta(days=7)).isoformat(),
        )
        self.assertTrue(ResourceAccessRequest.objects.get().needs_new_file)

        self.client.force_login(UserFactory(lab_assistant=True, netid="rar_la"))
        response = self.client.get(reverse("resource_access_requests"))
        self.assertNotContains(response, "Approve access only")

    def test_bulk_actions_in_the_admin_leave_new_file_requests_pending(self):
        access_request = ResourceAccessRequest.objects.create(
            user=self.instructor,
            resource=self.resource,
            needs_new_file=True,
            acknowledged_compliance=True,
            acknowledged_fair_use_limitation=True,
        )
        self.client.force_login(UserFactory(admin=True, netid="rar_admin"))

        for action in ["approve_selected", "deny_selected"]:
            self.client.post(
                reverse("admin:core_resourceaccessrequest_changelist"),
                {"action": action, "_selected_action": [access_request.pk]},
            )

        access_request.refresh_from_db()
        self.assertEqual(access_request.status, ResourceAccessRequest.Status.PENDING)
        self.assertTrue(access_request.needs_new_file)

    def test_denied_request_shows_reason_and_can_be_requested_again(self):
        self.request_access(self.resource)
        self.client.force_login(UserFactory(lab_assistant=True, netid="rar_la"))
        self.client.post(
            reverse(
                "deny_resource_access_request",
                args=[ResourceAccessRequest.objects.get().pk],
            ),
            {"denial_reason": "No proof of ownership shown"},
        )

        response = self.client.get(reverse("resource_access_requests"))
        self.assertContains(response, "No pending access requests.")
        self.assertContains(
            response,
            f"Denied {self.instructor.get_full_name()}&#x27;s access to Amelie (2001).",
        )
        self.client.force_login(self.instructor)
        response = self.client.get(self.url, {"q": "Amelie"})
        self.assertContains(response, "Denied: No proof of ownership shown")
        self.assertContains(response, "Request access")

        self.request_access(self.resource)

        self.assertEqual(
            ResourceAccessRequest.objects.get().status,
            ResourceAccessRequest.Status.PENDING,
        )
        self.assertFalse(self.instructor.can_access_resource(self.resource))

    def test_denying_a_request_requires_a_reason(self):
        self.request_access(self.resource)
        access_request = ResourceAccessRequest.objects.get()
        self.client.force_login(UserFactory(lab_assistant=True, netid="rar_la"))

        response = self.client.post(
            reverse("deny_resource_access_request", args=[access_request.pk]),
            {"denial_reason": "  "},
            follow=True,
        )

        self.assertContains(response, "Give a reason")
        access_request.refresh_from_db()
        self.assertEqual(access_request.status, ResourceAccessRequest.Status.PENDING)

    def test_a_decided_request_cannot_be_decided_again(self):
        self.request_access(self.resource)
        access_request = ResourceAccessRequest.objects.get()
        access_request.deny()
        self.client.force_login(UserFactory(lab_assistant=True, netid="rar_la"))

        response = self.client.post(
            reverse("approve_resource_access_request", args=[access_request.pk])
        )

        self.assertEqual(response.status_code, 404)
        self.assertFalse(self.instructor.can_access_resource(self.resource))

    def test_admin_can_approve_and_deny_from_the_django_admin(self):
        other = ResourceFactory(name="Delicatessen")
        self.request_access(self.resource)
        self.request_access(other)
        to_approve = ResourceAccessRequest.objects.get(resource=self.resource)
        to_deny = ResourceAccessRequest.objects.get(resource=other)
        self.client.force_login(UserFactory(admin=True, netid="rar_admin"))
        changelist = reverse("admin:core_resourceaccessrequest_changelist")

        self.client.post(
            changelist,
            {"action": "approve_selected", "_selected_action": [to_approve.pk]},
        )
        self.client.post(
            changelist,
            {"action": "deny_selected", "_selected_action": [to_deny.pk]},
        )

        self.assertTrue(self.instructor.can_access_resource(self.resource))
        self.assertFalse(self.instructor.can_access_resource(other))
        to_deny.refresh_from_db()
        self.assertEqual(to_deny.status, ResourceAccessRequest.Status.DENIED)

    def test_lab_assistants_review_requests_but_nothing_else_in_the_django_admin(self):
        self.client.force_login(UserFactory(lab_assistant=True, netid="rar_la"))

        for model in ["resourceaccessrequest", "resourceintakerequest"]:
            response = self.client.get(reverse(f"admin:core_{model}_changelist"))
            self.assertEqual(response.status_code, 200)
        response = self.client.get(reverse("admin:core_resource_changelist"))
        self.assertEqual(response.status_code, 403)

    def test_lab_assistants_cannot_revert_history_from_the_django_admin(self):
        self.request_access(self.resource)
        access_request = ResourceAccessRequest.objects.get()
        version = Version.objects.get_for_object(access_request).get()
        self.client.force_login(UserFactory(lab_assistant=True, netid="rar_la"))

        response = self.client.get(
            reverse(
                "admin:core_resourceaccessrequest_revision",
                args=[access_request.pk, version.pk],
            )
        )

        self.assertEqual(response.status_code, 403)

    def test_requesting_access_requires_agreeing_to_legal_compliance(self):
        response = self.request_access(
            self.resource, acknowledged_fair_use_limitation=""
        )

        self.assertRedirects(response, f"{self.url}?q=Amelie")
        self.assertIn(
            "Please agree to the legal compliance terms",
            str(next(iter(get_messages(response.wsgi_request)))),
        )
        self.assertFalse(ResourceAccessRequest.objects.exists())

    def test_a_student_cannot_request_access(self):
        self.client.force_login(UserFactory(student=True, netid="rar_stud"))

        response = self.request_access(self.resource)

        self.assertEqual(response.status_code, 403)
        self.assertFalse(ResourceAccessRequest.objects.exists())

    def test_an_instructor_cannot_approve_their_own_request(self):
        self.request_access(self.resource)

        response = self.client.post(
            reverse(
                "approve_resource_access_request",
                args=[ResourceAccessRequest.objects.get().pk],
            )
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(self.instructor.can_access_resource(self.resource))

    def test_staff_see_pending_new_resource_requests(self):
        acknowledged = {
            "acknowledged_compliance": True,
            "acknowledged_fair_use_limitation": True,
        }
        ResourceIntakeRequest.objects.create(
            owner=self.instructor,
            resource_title="Delicatessen",
            special_requests="Dropping it off Friday",
            **acknowledged,
        )
        ResourceIntakeRequest.objects.create(
            owner=self.instructor,
            resource_title="Already processed",
            generated_resource=self.resource,
            status=ResourceIntakeRequest.Status.APPROVED,
            **acknowledged,
        )
        self.client.force_login(UserFactory(lab_assistant=True, netid="rar_la"))

        response = self.client.get(reverse("resource_access_requests"))

        self.assertContains(response, "Delicatessen")
        self.assertContains(response, "Dropping it off Friday")
        self.assertNotContains(response, "Already processed")
        self.assertContains(response, "Process request for Delicatessen")

    def test_denied_new_resource_request_shows_reason_to_instructor(self):
        intake_request = ResourceIntakeRequest.objects.create(
            owner=self.instructor,
            resource_title="Delicatessen",
            acknowledged_compliance=True,
            acknowledged_fair_use_limitation=True,
        )
        self.client.force_login(UserFactory(lab_assistant=True, netid="rar_la"))

        self.client.post(
            reverse("deny_resource_intake_request", args=[intake_request.pk]),
            {"denial_reason": "Streaming rights unavailable"},
        )

        response = self.client.get(reverse("resource_access_requests"))
        self.assertContains(response, "No pending new resource requests.")
        self.client.force_login(self.instructor)
        response = self.client.get(self.url)
        self.assertContains(response, "Denied: Streaming rights unavailable")
        self.assertContains(response, "<td>New resource</td>", html=True)
        self.assertContains(
            response,
            f"<td>{date_format(timezone.localdate())}</td>",
            count=2,
            html=True,
        )

        response = self.client.post(
            self.url,
            {
                "resource_title": "Delicatessen",
                "date_needed": (timezone.localdate() + timedelta(days=7)).isoformat(),
                "audio_language": Language.objects.get(bcp47="en").pk,
                "acknowledged_compliance": "on",
                "acknowledged_fair_use_limitation": "on",
            },
        )

        self.assertRedirects(response, self.url)
        self.assertEqual(
            ResourceIntakeRequest.objects.get(
                status=ResourceIntakeRequest.Status.PENDING
            ).resource_title,
            "Delicatessen",
        )

from datetime import timedelta
import re
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.test import modify_settings
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from core.factories import UserFactory
from core.intake_approval import BYU_OWNERSHIP_FIELDS
from core.intake_approval import CONTENT_ADVISORY_FIELDS
from core.intake_approval import ResourceIntakeApprovalForm
from core.intake_approval import extract_imdb_id
from core.models import Language
from core.models import RequestAlreadyProcessed
from core.models import Resource
from core.models import ResourceAccess
from core.models import ResourceAccessRequest
from core.models import ResourceFile
from core.models import ResourceIntakeRequest
from core.models import Subtitle
from core.models import User

SRT = b"1\n00:00:01,000 --> 00:00:02,000\nBonjour\n"


@modify_settings(
    MIDDLEWARE={"remove": ["mozilla_django_oidc.middleware.SessionRefresh"]}
)
@override_settings(DEBUG=True)
class ResourceIntakeApprovalTests(TestCase):
    def setUp(self):
        self.media_directory = tempfile.TemporaryDirectory()
        self.media_override = override_settings(MEDIA_ROOT=self.media_directory.name)
        self.media_override.enable()
        self.addCleanup(self.media_override.disable)
        self.addCleanup(self.media_directory.cleanup)

        self.admin_user = User.objects.create_superuser(
            username="admin", password="password"
        )
        self.owner = User.objects.create(
            username="123456789",
            netid="requester",
            first_name="Requesting",
            last_name="Instructor",
        )
        self.client.force_login(self.admin_user)
        self.english, _ = Language.objects.get_or_create(
            bcp47="en", defaults={"language": "English"}
        )
        self.spanish, _ = Language.objects.get_or_create(
            bcp47="es", defaults={"language": "Spanish"}
        )
        self.french, _ = Language.objects.get_or_create(
            bcp47="fr", defaults={"language": "French"}
        )

    def create_request(self, **overrides):
        values = {
            "owner": self.owner,
            "date_needed": timezone.localdate() + timedelta(days=7),
            "resource_title": "The Grand Budapest Hotel",
            "imdb_link": "https://www.imdb.com/title/tt2278388/",
            "audio_language": self.english,
            "subtitle_language": self.spanish,
            "acknowledged_compliance": True,
            "acknowledged_fair_use_limitation": True,
        }
        values.update(overrides)
        return ResourceIntakeRequest.objects.create(**values)

    def create_resource(self, **overrides):
        values = {
            "name": "The Grand Budapest Hotel",
            "media_type": Resource.MediaType.VIDEO,
            "requester_username": "someone",
            "imdb_id": "tt2278388",
        }
        values.update(overrides)
        return Resource.objects.create(**values)

    def create_resource_file(self, resource, checksum, **overrides):
        values = {
            "resource": resource,
            "file": f"existing/{checksum}.mp4",
            "version": checksum,
            "audio_language": self.english,
            "burned_in_subtitles_language": self.spanish,
            "checksum": checksum,
        }
        values.update(overrides)
        return ResourceFile.objects.create(**values)

    @staticmethod
    def upload(name, content=None, content_type="video/mp4"):
        return SimpleUploadedFile(
            name,
            content if content is not None else name.encode(),
            content_type=content_type,
        )

    def change_payload(self, intake_request, *, omit=(), **overrides):
        # What the browser submits when staff keep the request's values.
        values = {
            "new_resource_name": intake_request.resource_title,
            "new_resource_name_disambiguator": (
                intake_request.resource_name_disambiguator
            ),
            "byu_call_number": intake_request.byu_call_number,
            **{
                name: "on"
                for name in (*CONTENT_ADVISORY_FIELDS, *BYU_OWNERSHIP_FIELDS[:2])
                if getattr(intake_request, name)
            },
            "new_resource_imdb_id": extract_imdb_id(intake_request.imdb_link),
            "new_resource_file_full_video": "on",
            "new_resource_file_has_no_barcode": "on",
            "user_has_shown_proof_of_ownership": "on",
        }
        values.update(overrides)
        for field_name in omit:
            values.pop(field_name, None)
        return values

    def change_url(self, intake_request):
        return reverse("approve_resource_intake_request", args=(intake_request.pk,))

    def test_page_lists_matching_resources(self):
        intake_request = self.create_request()
        imdb_match = self.create_resource()
        fuzzy_match = self.create_resource(
            name="Grand Budapest Hotel",
            imdb_id="tt9999999",
        )

        response = self.client.get(self.change_url(intake_request))

        self.assertContains(response, "Create a new resource")
        self.assertContains(response, f"Use existing: {imdb_match}")
        self.assertContains(response, "https://www.imdb.com/title/tt2278388/")
        self.assertContains(response, f"Use existing: {fuzzy_match}")

    def test_page_says_how_each_existing_resource_matches(self):
        self.create_resource(name="The Grand Budapest Hotel!", imdb_id="tt7654321")
        self.create_resource(name="Grand Budapest Hotel", imdb_id="BYU0000000001")

        response = self.client.get(self.change_url(self.create_request()))

        self.assertContains(response, "Same title, but a different IMDb ID.")
        self.assertContains(response, "Similar title.")

    def test_approve_requires_proof_of_ownership(self):
        intake_request = self.create_request()
        resource = self.create_resource()
        payload = self.change_payload(
            intake_request,
            omit=("user_has_shown_proof_of_ownership",),
            resource_to_use=str(resource.pk),
            new_resource_file=self.upload("new.mp4"),
        )

        response = self.client.post(
            self.change_url(intake_request),
            payload,
        )

        self.assertContains(
            response,
            "Confirm that you have seen the physical copy before approving.",
        )
        self.assertFalse(ResourceAccess.objects.filter(user=self.owner).exists())

    def test_resource_without_imdb_id_uses_plain_missing_id_label(self):
        intake_request = self.create_request(
            resource_title="Movie Without IMDb",
            imdb_link="",
        )
        self.create_resource(
            name="Movie Without IMDb",
            imdb_id="",
        )

        response = self.client.get(self.change_url(intake_request))

        self.assertContains(response, "No IMDb ID.")

    def test_approval_requires_a_media_file(self):
        intake_request = self.create_request()
        resource = self.create_resource()

        response = self.client.post(
            self.change_url(intake_request),
            self.change_payload(intake_request, resource_to_use=str(resource.pk)),
        )

        self.assertIn("new_resource_file", response.context["form"].errors)
        self.assertFalse(ResourceAccess.objects.filter(user=self.owner).exists())

    def test_create_is_preselected_when_nothing_matches(self):
        intake_request = self.create_request(
            resource_title="No Existing Resource",
            imdb_link="https://www.imdb.com/title/tt7654321/",
        )

        response = self.client.get(self.change_url(intake_request))

        form = response.context["form"]
        self.assertEqual(form["resource_to_use"].value(), "create-resource")
        # With nothing else to choose, it is not offered as a radio button.
        self.assertNotContains(response, 'type="radio"')

    @staticmethod
    def is_hidden(response, element_id):
        """Hidden and disabled, so its fields are neither shown nor required."""
        tag = re.search(rf'<[^>]*id="{element_id}"[^>]*>', response.content.decode())
        attributes = set(re.findall(r"\s([a-z-]+)(?=[\s>=])", tag.group(0)))
        return {"hidden", "disabled"} <= attributes

    def test_page_opens_showing_only_what_applies_to_a_new_resource(self):
        intake_request = self.create_request(
            resource_title="No Existing Resource",
            imdb_link="",
            approval_draft={"new_resource_not_in_imdb": True},
        )

        response = self.client.get(self.change_url(intake_request))

        self.assertFalse(self.is_hidden(response, "intake-approval-new-resource"))
        self.assertTrue(self.is_hidden(response, "intake-approval-imdb-id"))
        self.assertTrue(self.is_hidden(response, "intake-approval-call-number"))
        self.assertFalse(self.is_hidden(response, "intake-approval-barcode"))

    def test_page_opens_on_the_one_matching_resource(self):
        intake_request = self.create_request()
        self.create_resource()

        response = self.client.get(self.change_url(intake_request))

        self.assertTrue(self.is_hidden(response, "intake-approval-new-resource"))

    def test_approval_returns_to_the_request_list_with_a_message(self):
        intake_request = self.create_request()
        resource = self.create_resource()

        response = self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                resource_to_use=str(resource.pk),
                new_resource_file=self.upload("new.mp4"),
            ),
            headers={"HX-Request": "true"},
        )

        self.assertEqual(response["HX-Redirect"], reverse("resource_access_requests"))
        intake_request.refresh_from_db()
        self.assertEqual(intake_request.status, ResourceIntakeRequest.Status.APPROVED)
        page = self.client.get(reverse("resource_access_requests"))
        self.assertContains(page, "Approved the request for The Grand Budapest Hotel")

    def test_an_approved_request_cannot_be_approved_again(self):
        intake_request = self.create_request()
        approve_with_new_resource = self.change_payload(
            intake_request,
            resource_to_use="create-resource",
            new_resource_file=self.upload("new.mp4"),
        )
        self.client.post(self.change_url(intake_request), approve_with_new_resource)

        response = self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                resource_to_use="create-resource",
                new_resource_file=self.upload("again.mp4"),
            ),
            follow=True,
        )

        self.assertRedirects(response, reverse("resource_access_requests"))
        self.assertContains(response, "That request has already been processed.")
        self.assertEqual(Resource.objects.count(), 1)

    def test_lab_assistant_can_approve(self):
        intake_request = self.create_request()
        resource = self.create_resource()
        lab_assistant = UserFactory(lab_assistant=True, netid="intake_la")
        self.client.force_login(lab_assistant)

        self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                resource_to_use=str(resource.pk),
                new_resource_file=self.upload("new.mp4"),
            ),
        )

        intake_request.refresh_from_db()
        self.assertEqual(intake_request.status, ResourceIntakeRequest.Status.APPROVED)
        self.assertTrue(self.owner.can_access_resource(resource))

    def test_instructor_cannot_approve(self):
        intake_request = self.create_request()
        self.client.force_login(self.owner)

        response = self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                resource_to_use="create-resource",
                new_resource_file=self.upload("new.mp4"),
            ),
        )

        self.assertEqual(response.status_code, 403)
        intake_request.refresh_from_db()
        self.assertEqual(intake_request.status, ResourceIntakeRequest.Status.PENDING)

    def test_checking_answers_without_the_file_approves_nothing(self):
        intake_request = self.create_request()

        response = self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request, resource_to_use="create-resource", check_only="1"
            ),
        )

        self.assertEqual(response.status_code, 204)
        intake_request.refresh_from_db()
        self.assertEqual(intake_request.status, ResourceIntakeRequest.Status.PENDING)
        self.assertFalse(Resource.objects.exists())

    def test_checking_answers_reports_problems_before_the_upload(self):
        intake_request = self.create_request()
        self.create_resource(name="Other", imdb_id="tt2278388")

        response = self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                resource_to_use="create-resource",
                new_resource_file_has_no_barcode="",
                new_resource_file_barcode="123",
                check_only="1",
            ),
        )

        self.assertContains(response, "already has this IMDb ID")
        self.assertContains(response, "Barcode must be a 12- or 13-digit UPC/EAN.")
        self.assertNotContains(response, "Choose the media file again")

    def test_checking_answers_reports_a_wrong_file_type_before_the_upload(self):
        intake_request = self.create_request()
        resource = self.create_resource()

        for file_name, message in (
            ("notes.txt", "File type not supported"),
            ("song.mp3", "does not match the chosen video resource"),
        ):
            response = self.client.post(
                self.change_url(intake_request),
                self.change_payload(
                    intake_request,
                    resource_to_use=str(resource.pk),
                    new_resource_file_name=file_name,
                    check_only="1",
                ),
            )
            self.assertContains(response, message)

    def test_answers_in_hidden_sections_survive_a_failed_attempt(self):
        intake_request = self.create_request()
        resource = self.create_resource()

        response = self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                omit=("user_has_shown_proof_of_ownership",),
                resource_to_use=str(resource.pk),
                new_resource_name="Typed before switching",
                new_resource_file=self.upload("new.mp4"),
            ),
        )

        self.assertEqual(
            response.context["form"]["new_resource_name"].value(),
            "Typed before switching",
        )

    def test_answers_in_hidden_sections_are_not_checked_or_used(self):
        intake_request = self.create_request()

        self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                resource_to_use="create-resource",
                new_resource_imdb_id="not an id",
                new_resource_not_in_imdb="on",
                byu_call_number="Left over from a library copy",
                new_resource_file=self.upload("new.mp4"),
            ),
        )

        resource = Resource.objects.get()
        self.assertEqual(resource.byu_call_number, "")
        intake_request.refresh_from_db()
        self.assertEqual(intake_request.status, ResourceIntakeRequest.Status.APPROVED)

    def test_upload_with_the_languages_of_an_existing_file_is_blocked(self):
        intake_request = self.create_request()
        resource = self.create_resource()
        self.create_resource_file(resource, "existing")

        response = self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                resource_to_use=str(resource.pk),
                new_resource_file=self.upload("duplicate.mp4"),
                new_resource_file_audio_language=self.english.pk,
                new_resource_file_subtitle_language=self.spanish.pk,
            ),
        )

        self.assertContains(response, "already has a file with these audio")
        self.assertEqual(ResourceFile.objects.count(), 1)
        self.assertFalse(ResourceAccess.objects.filter(user=self.owner).exists())

    def test_upload_with_new_languages_is_added_to_the_existing_resource(self):
        intake_request = self.create_request()
        resource = self.create_resource()
        self.create_resource_file(resource, "existing")

        self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                resource_to_use=str(resource.pk),
                new_resource_file=self.upload("french.mp4"),
                new_resource_file_audio_language=self.english.pk,
                new_resource_file_subtitle_language=self.french.pk,
            ),
        )

        self.assertEqual(resource.resource_files.count(), 2)
        self.assertTrue(self.owner.can_access_resource(resource))

    def test_approve_upload_creates_validated_file_and_grants_access(self):
        intake_request = self.create_request()
        resource = self.create_resource()

        self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                resource_to_use=str(resource.pk),
                new_resource_file=self.upload("requested-version.mp4"),
                new_resource_file_version="Spanish subtitle edition",
                new_resource_file_audio_language=self.english.pk,
                new_resource_file_subtitle_language=self.spanish.pk,
            ),
            follow=True,
        )

        resource_file = ResourceFile.objects.get()
        self.assertEqual(resource_file.resource, resource)
        self.assertEqual(resource_file.version, "Spanish subtitle edition")
        self.assertEqual(resource_file.audio_language, self.english)
        self.assertEqual(resource_file.burned_in_subtitles_language, self.spanish)
        self.assertTrue(resource_file.full_video)
        self.assertTrue(resource_file.barcode.startswith("BYU"))
        self.assertTrue(
            ResourceAccess.objects.filter(user=self.owner, resource=resource).exists()
        )
        intake_request.refresh_from_db()
        self.assertEqual(intake_request.generated_resource, resource)

    def test_upload_allows_clip_with_blank_optional_metadata(self):
        intake_request = self.create_request(
            audio_language=None,
            subtitle_language=None,
        )
        resource = self.create_resource()
        payload = self.change_payload(
            intake_request,
            omit=("new_resource_file_full_video",),
            resource_to_use=str(resource.pk),
            new_resource_file=self.upload("silent-film.mp4"),
        )

        self.client.post(
            self.change_url(intake_request),
            payload,
            follow=True,
        )

        resource_file = ResourceFile.objects.get()
        self.assertEqual(resource_file.version, "")
        self.assertIsNone(resource_file.audio_language)
        self.assertIsNone(resource_file.burned_in_subtitles_language)
        self.assertFalse(resource_file.full_video)

    def test_upload_accepts_an_explicit_barcode(self):
        intake_request = self.create_request()
        resource = self.create_resource()
        payload = self.change_payload(
            intake_request,
            omit=("new_resource_file_has_no_barcode",),
            resource_to_use=str(resource.pk),
            new_resource_file=self.upload("barcoded.mp4"),
            new_resource_file_barcode="012345678901",
        )

        self.client.post(
            self.change_url(intake_request),
            payload,
            follow=True,
        )

        self.assertEqual(ResourceFile.objects.get().barcode, "012345678901")

    def test_upload_requires_barcode_or_no_barcode_confirmation(self):
        intake_request = self.create_request()
        resource = self.create_resource()
        payload = self.change_payload(
            intake_request,
            omit=("new_resource_file_has_no_barcode",),
            resource_to_use=str(resource.pk),
            new_resource_file=self.upload("missing-barcode.mp4"),
        )

        response = self.client.post(
            self.change_url(intake_request),
            payload,
        )

        self.assertContains(response, "This field is required.")
        self.assertFalse(ResourceFile.objects.exists())

    def test_upload_reuses_resourcefile_duplicate_content_validation(self):
        intake_request = self.create_request()
        resource = self.create_resource()
        duplicate_content = b"duplicate video content"
        existing_file = ResourceFile(
            resource=resource,
            file=self.upload("existing.mp4", duplicate_content),
            version="existing",
            audio_language=self.english,
            burned_in_subtitles_language=self.spanish,
        )
        existing_file.save()

        response = self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                resource_to_use=str(resource.pk),
                new_resource_file=self.upload("duplicate.mp4", duplicate_content),
            ),
        )

        self.assertContains(response, "same content already exists")
        self.assertEqual(ResourceFile.objects.count(), 1)

    def test_upload_reuses_resourcefile_media_type_validation(self):
        intake_request = self.create_request()
        resource = self.create_resource()

        response = self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                resource_to_use=str(resource.pk),
                new_resource_file=self.upload(
                    "not-media.exe",
                    content_type="application/octet-stream",
                ),
            ),
        )

        self.assertContains(response, "File type not supported")
        self.assertFalse(ResourceFile.objects.exists())

    def test_audio_cannot_be_uploaded_to_a_video_resource(self):
        intake_request = self.create_request()
        resource = self.create_resource()

        response = self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                resource_to_use=str(resource.pk),
                new_resource_file=self.upload(
                    "radio-play.mp3", content_type="audio/mpeg"
                ),
            ),
        )

        self.assertContains(response, "does not match the chosen video resource")
        self.assertFalse(ResourceFile.objects.exists())

    def test_approve_creates_new_resource_and_file(self):
        intake_request = self.create_request(
            resource_title="A Brand New Resource",
            imdb_link="https://www.imdb.com/title/tt7654321/",
        )

        self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                resource_to_use="create-resource",
                new_resource_file=self.upload("brand-new.mp4"),
            ),
            follow=True,
        )

        resource = Resource.objects.get()
        resource_file = ResourceFile.objects.get()
        self.assertEqual(resource.name, "A Brand New Resource")
        self.assertEqual(resource.imdb_id, "tt7654321")
        self.assertEqual(resource_file.resource, resource)
        self.assertEqual(resource.media_type, Resource.MediaType.VIDEO)

    def test_uploading_audio_creates_an_audio_resource(self):
        intake_request = self.create_request(
            resource_title="A Radio Play",
            imdb_link="https://www.imdb.com/title/tt7654321/",
        )

        self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                resource_to_use="create-resource",
                new_resource_file=self.upload(
                    "radio-play.mp3", content_type="audio/mpeg"
                ),
            ),
            follow=True,
        )

        self.assertEqual(Resource.objects.get().media_type, Resource.MediaType.AUDIO)

    def test_new_resource_title_differing_only_by_spacing_is_a_duplicate(self):
        self.create_resource()
        intake_request = self.create_request(
            resource_title="The  Grand Budapest Hotel ",
            imdb_link="https://www.imdb.com/title/tt7654321/",
        )

        response = self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                resource_to_use="create-resource",
                new_resource_file=self.upload("spaced.mp4"),
            ),
        )

        self.assertContains(response, "A resource with this exact name already exists")
        self.assertEqual(Resource.objects.count(), 1)

    def test_new_resource_requires_imdb_id_or_not_in_imdb_confirmation(self):
        intake_request = self.create_request(
            resource_title="Unidentified New Resource",
            imdb_link="",
        )

        response = self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                resource_to_use="create-resource",
                new_resource_file=self.upload("unidentified.mp4"),
            ),
        )

        self.assertContains(response, "This field is required.")
        self.assertFalse(Resource.objects.exists())

    def test_new_resource_not_in_imdb_gets_generated_internal_imdb_id(self):
        intake_request = self.create_request(
            resource_title="Resource Not In IMDb",
            imdb_link="",
        )
        payload = self.change_payload(
            intake_request,
            resource_to_use="create-resource",
            new_resource_not_in_imdb="on",
            new_resource_file=self.upload("not-in-imdb.mp4"),
        )

        self.client.post(
            self.change_url(intake_request),
            payload,
            follow=True,
        )

        resource = Resource.objects.get()
        self.assertRegex(resource.imdb_id, r"^BYU\d{10}$")

    def test_approve_copies_byu_call_number_to_new_resource(self):
        intake_request = self.create_request(
            resource_title="Library Checkout Film",
            imdb_link="https://www.imdb.com/title/tt1111111/",
            owned_by_byu_library=True,
            byu_call_number="PN1997.2 .L53 2010",
        )

        self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                resource_to_use="create-resource",
                new_resource_imdb_id="tt1111111",
                new_resource_file=self.upload("library-film.mp4"),
                owned_by_byu_library="on",
                byu_call_number="PN1997.2 .L53 2010",
            ),
            follow=True,
        )

        resource = Resource.objects.get()
        self.assertEqual(resource.byu_call_number, "PN1997.2 .L53 2010")
        self.assertTrue(resource.owned_by_byu_library)

    def test_owned_by_byu_library_requires_byu_call_number(self):
        intake_request = self.create_request(
            resource_title="Library Checkout Film",
            imdb_link="https://www.imdb.com/title/tt1111111/",
        )

        response = self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                resource_to_use="create-resource",
                new_resource_imdb_id="tt1111111",
                new_resource_file=self.upload("library-film.mp4"),
                owned_by_byu_library="on",
            ),
        )

        self.assertContains(response, "This field is required.")
        self.assertFalse(Resource.objects.exists())

    def test_a_resource_cannot_have_two_byu_owners(self):
        intake_request = self.create_request()

        response = self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                resource_to_use="create-resource",
                new_resource_file=self.upload("new.mp4"),
                owned_by_byu_library="on",
                owned_by_byu_collection="on",
                byu_call_number="Russian Dept collection",
            ),
        )

        self.assertContains(
            response, "Choose either a BYU library or another BYU collection."
        )
        self.assertFalse(Resource.objects.exists())

    def test_staff_corrections_go_to_the_resource_not_the_request(self):
        intake_request = self.create_request(
            resource_title="Grand Budapest",
            imdb_link="https://www.imdb.com/title/tt7654321/",
            drug_use=True,
        )

        self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                omit=("drug_use",),
                resource_to_use="create-resource",
                new_resource_name="The Grand Budapest Hotel",
                new_resource_name_disambiguator="2014",
                violence_or_blood_and_gore="on",
                new_resource_file=self.upload("corrected.mp4"),
            ),
        )

        resource = Resource.objects.get()
        self.assertEqual(str(resource), "The Grand Budapest Hotel (2014)")
        self.assertTrue(resource.violence_or_blood_and_gore)
        self.assertFalse(resource.drug_use)
        intake_request.refresh_from_db()
        self.assertEqual(intake_request.resource_title, "Grand Budapest")
        self.assertTrue(intake_request.drug_use)
        self.assertFalse(intake_request.violence_or_blood_and_gore)

    def test_page_shows_what_the_instructor_requested(self):
        intake_request = self.create_request(
            owned_by_byu_library=True,
            byu_call_number="PN1997.2 .G73 2014",
            drug_use=True,
        )

        response = self.client.get(self.change_url(intake_request))

        self.assertContains(response, "Requested: The Grand Budapest Hotel")
        self.assertContains(response, "Requested: Drug use")
        self.assertContains(response, "Requested: a BYU library.")
        self.assertContains(response, "Requested: PN1997.2 .G73 2014")
        self.assertContains(response, "Requested: Spanish (es)")

    def test_a_request_approved_meanwhile_is_not_approved_twice(self):
        intake_request = self.create_request()
        resource = self.create_resource()
        form = ResourceIntakeApprovalForm(
            self.change_payload(intake_request, resource_to_use=str(resource.pk)),
            {"new_resource_file": self.upload("new.mp4")},
            file_request=intake_request,
        )
        self.assertTrue(form.is_valid())
        ResourceIntakeRequest.objects.filter(pk=intake_request.pk).update(
            status=ResourceIntakeRequest.Status.DENIED
        )

        with self.assertRaises(RequestAlreadyProcessed):
            form.approve()
        self.assertFalse(ResourceAccess.objects.filter(user=self.owner).exists())

    def test_saved_progress_is_restored_and_cleared_on_approval(self):
        intake_request = self.create_request(drug_use=True)

        response = self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                omit=("drug_use",),
                resource_to_use="create-resource",
                new_resource_name="Corrected name",
                save_draft="1",
            ),
        )

        self.assertContains(response, "Progress saved")
        response = self.client.get(self.change_url(intake_request))
        form = response.context["form"]
        self.assertContains(response, "Restored the progress saved earlier")
        self.assertEqual(form["new_resource_name"].value(), "Corrected name")
        self.assertFalse(form["drug_use"].value())
        self.assertFalse(form["user_has_shown_proof_of_ownership"].value())
        requests_page = self.client.get(reverse("resource_access_requests"))
        self.assertContains(requests_page, "Continue request for")

        self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                omit=("drug_use",),
                resource_to_use="create-resource",
                new_resource_name="Corrected name",
                new_resource_file=self.upload("saved.mp4"),
            ),
        )
        intake_request.refresh_from_db()
        self.assertEqual(intake_request.status, ResourceIntakeRequest.Status.APPROVED)
        self.assertEqual(intake_request.approval_draft, {})

    def test_requested_subtitles_are_added_to_the_resource(self):
        intake_request = self.create_request()
        intake_request.subtitle_track_languages.set([self.french, self.spanish])

        self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                resource_to_use="create-resource",
                new_resource_file=self.upload("subtitled.mp4"),
                **{f"subtitle_{self.french.pk}": self.upload("french.srt", SRT)},
            ),
        )

        subtitle = Subtitle.objects.get()
        self.assertEqual(subtitle.resource, Resource.objects.get())
        self.assertEqual(subtitle.language, self.french)
        self.assertEqual(subtitle.owner, self.owner)

    def test_an_unreadable_subtitle_file_stops_the_approval(self):
        intake_request = self.create_request()
        intake_request.subtitle_track_languages.set([self.french])

        response = self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                resource_to_use="create-resource",
                new_resource_file=self.upload("subtitled.mp4"),
                **{f"subtitle_{self.french.pk}": self.upload("french.pdf", b"no")},
            ),
        )

        self.assertIn(f"subtitle_{self.french.pk}", response.context["form"].errors)
        self.assertFalse(Resource.objects.exists())

    def test_a_requested_file_is_added_to_the_existing_resource(self):
        resource = self.create_resource()
        self.create_resource_file(resource, "aaaaaaaaaaaaaaaa")
        access_request = ResourceAccessRequest.objects.create(
            user=self.owner,
            resource=resource,
            needs_new_file=True,
            audio_language=self.french,
            acknowledged_compliance=True,
            acknowledged_fair_use_limitation=True,
        )
        access_request.subtitle_track_languages.set([self.english])
        Subtitle.objects.create(
            resource=resource, owner=self.owner, language=self.english, name="English"
        )
        url = reverse("process_resource_access_request", args=[access_request.pk])

        response = self.client.get(url)
        self.assertContains(response, "<td>aaaaaaaaaaaaaaaa</td>", html=True)
        self.assertNotContains(response, "Create a new resource")

        self.client.post(
            url,
            {
                "new_resource_file": self.upload("french.mp4"),
                "new_resource_file_audio_language": self.french.pk,
                "new_resource_file_full_video": "on",
                "new_resource_file_has_no_barcode": "on",
                "user_has_shown_proof_of_ownership": "on",
                f"subtitle_{self.english.pk}": self.upload("english.srt", SRT),
            },
        )

        self.assertEqual(resource.resource_files.count(), 2)
        self.assertTrue(resource.resource_files.filter(audio_language=self.french))
        self.assertCountEqual(
            resource.subtitles.values_list("name", flat=True), ["English", "English 2"]
        )
        self.assertTrue(self.owner.can_access_resource(resource))
        access_request.refresh_from_db()
        self.assertEqual(access_request.status, ResourceAccessRequest.Status.APPROVED)

    def test_a_second_file_must_be_told_apart_from_the_first(self):
        resource = self.create_resource()
        self.create_resource_file(resource, "aaaaaaaaaaaaaaaa", version="")
        intake_request = self.create_request(audio_language=self.french)

        response = self.client.post(
            self.change_url(intake_request),
            self.change_payload(
                intake_request,
                resource_to_use=str(resource.pk),
                new_resource_file_audio_language=self.french.pk,
                new_resource_file=self.upload("second.mp4"),
            ),
        )

        self.assertIn("new_resource_file_version", response.context["form"].errors)
        self.assertEqual(resource.resource_files.count(), 1)

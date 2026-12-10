from difflib import SequenceMatcher
import re

from django import forms
from django.core.exceptions import ValidationError
from django.http import Http404

from .models import Language
from .models import Resource
from .models import ResourceAccess
from .models import ResourceFile
from .models import ResourceIntakeRequest
from .models import media_type_for_file
from .utils import normalize_whitespace

IMDB_ID_PATTERN = re.compile(r"\btt\d{7,}\b", re.IGNORECASE)
FUZZY_RESOURCE_MATCH_THRESHOLD = 80
MAX_FUZZY_RESOURCE_MATCHES = 5


def extract_imdb_id(value):
    match = IMDB_ID_PATTERN.search(value or "")
    return match.group(0).lower() if match else ""


def _normalize_match_value(value):
    return "".join(
        character for character in (value or "").casefold() if character.isalnum()
    )


def resource_match_candidates(intake_request):
    """Return likely existing Resources, with exact IMDb matches ranked first."""
    resources = list(Resource.objects.all())
    requested_imdb_id = extract_imdb_id(intake_request.imdb_link)
    normalized_title = _normalize_match_value(intake_request.resource_title)
    candidates_by_id = {}

    for resource in resources:
        if requested_imdb_id and extract_imdb_id(resource.imdb_id) == requested_imdb_id:
            candidates_by_id[resource.pk] = {
                "resource": resource,
                "match_type": "imdb",
                "score": 100,
                "description": "Same IMDb ID as the request",
            }

    fuzzy_matches = []
    if normalized_title:
        for resource in resources:
            score = round(
                SequenceMatcher(
                    None, normalized_title, _normalize_match_value(resource.name)
                ).ratio()
                * 100
            )
            if score >= FUZZY_RESOURCE_MATCH_THRESHOLD:
                fuzzy_matches.append((score, resource))

    fuzzy_matches.sort(key=lambda match: (-match[0], match[1].name.casefold()))
    for score, resource in fuzzy_matches[:MAX_FUZZY_RESOURCE_MATCHES]:
        if resource.pk in candidates_by_id:
            continue
        candidates_by_id[resource.pk] = {
            "resource": resource,
            "match_type": "name",
            "score": score,
            "description": f"Similar title ({score}% match)",
        }

    return sorted(
        candidates_by_id.values(),
        key=lambda candidate: (
            {"imdb": 0, "name": 1}[candidate["match_type"]],
            -candidate["score"],
            candidate["resource"].name.casefold(),
        ),
    )


def _language_matches_request(language, requested_language):
    """A request that names no language accepts any."""
    return requested_language is None or language == requested_language


def resource_file_matches_request(resource_file, intake_request):
    return _language_matches_request(
        resource_file.audio_language, intake_request.audio_language
    ) and _language_matches_request(
        resource_file.burned_in_subtitles_language, intake_request.subtitle_language
    )


CONTENT_ADVISORY_FIELDS = (
    "violence_or_blood_and_gore",
    "nudity_or_sexual_content",
    "profanity_or_vulgarity",
    "self_harm_or_suicide",
    "drug_use",
)
LIBRARY_CHECKOUT_FIELDS = (
    "checked_out_from_hbll",
    "checked_out_from_other_byu_library",
    "byu_call_number",
)


class ResourceIntakeApprovalForm(forms.Form):
    """Approves a new resource request.

    Everything that ends up on the new Resource or ResourceFile starts out as the
    instructor's answer, and staff may correct it. The request itself is left as
    the instructor wrote it.
    """

    CREATE_RESOURCE = "create-resource"
    UPLOAD_FILE = "upload-file"

    resource_to_use = forms.ChoiceField(choices=(), widget=forms.RadioSelect)
    # The browser only checks these when their section is shown. The server
    # decides whether they are required from the other answers.
    new_resource_name = forms.CharField(
        required=False,
        max_length=255,
        label="Name",
        widget=forms.TextInput(attrs={"required": True}),
    )
    new_resource_name_disambiguator = forms.CharField(
        required=False, max_length=200, label="Disambiguator (optional)"
    )
    violence_or_blood_and_gore = forms.BooleanField(
        required=False, label="Violence or blood and gore"
    )
    nudity_or_sexual_content = forms.BooleanField(
        required=False, label="Nudity or sexual content"
    )
    profanity_or_vulgarity = forms.BooleanField(
        required=False, label="Profanity or vulgarity"
    )
    self_harm_or_suicide = forms.BooleanField(
        required=False, label="Self-harm or suicide"
    )
    drug_use = forms.BooleanField(required=False, label="Drug use")
    checked_out_from_hbll = forms.BooleanField(
        required=False, label="Checked out from HBLL"
    )
    checked_out_from_other_byu_library = forms.BooleanField(
        required=False, label="Checked out from another BYU library"
    )
    byu_call_number = forms.CharField(
        required=False,
        max_length=255,
        label="BYU call number",
        widget=forms.TextInput(attrs={"required": True}),
    )
    new_resource_imdb_id = forms.CharField(
        required=False,
        label="IMDb ID",
        widget=forms.TextInput(attrs={"required": True, "placeholder": "tt1234567"}),
    )
    new_resource_not_in_imdb = forms.BooleanField(
        required=False, label="This resource is not listed on IMDb"
    )
    file_to_use = forms.ChoiceField(choices=(), widget=forms.RadioSelect)
    new_resource_file = forms.FileField(
        required=False,
        label="Media file",
        widget=forms.FileInput(attrs={"required": True}),
    )
    new_resource_file_version = forms.CharField(
        required=False, max_length=100, label="Version (optional)"
    )
    new_resource_file_audio_language = forms.ModelChoiceField(
        queryset=Language.objects.all(),
        required=False,
        label="Audio language",
    )
    new_resource_file_subtitle_language = forms.ModelChoiceField(
        queryset=Language.objects.all(),
        required=False,
        label="Burned-in subtitle language",
    )
    new_resource_file_full_video = forms.BooleanField(
        required=False,
        initial=True,
        label="This file contains the full work, not just a portion",
    )
    new_resource_file_barcode = forms.CharField(
        required=False,
        max_length=13,
        label="Barcode",
        widget=forms.TextInput(attrs={"required": True, "inputmode": "numeric"}),
    )
    new_resource_file_has_no_barcode = forms.BooleanField(
        required=False, label="The physical copy has no barcode"
    )
    user_has_shown_proof_of_ownership = forms.BooleanField(
        label="I have seen the physical copy of this resource",
        error_messages={
            "required": (
                "Confirm that you have seen the physical copy before approving."
            )
        },
    )

    def __init__(self, *args, intake_request, **kwargs):
        super().__init__(*args, **kwargs)
        self.intake_request = intake_request
        candidates = resource_match_candidates(intake_request)

        self.candidate_resources = {
            str(candidate["resource"].pk): candidate["resource"]
            for candidate in candidates
        }
        self.resource_options = [
            {
                "value": str(candidate["resource"].pk),
                "resource": candidate["resource"],
                "imdb_id": extract_imdb_id(candidate["resource"].imdb_id),
                "description": candidate["description"],
            }
            for candidate in candidates
        ]
        self.fields["resource_to_use"].choices = [
            (self.CREATE_RESOURCE, "Create a new resource"),
            *(
                (option["value"], option["resource"].name)
                for option in self.resource_options
            ),
        ]

        self.candidate_files = {}
        self.file_options = []
        for option in self.resource_options:
            for resource_file in (
                option["resource"]
                .resource_files.filter(is_projection_file=False)
                .select_related("audio_language", "burned_in_subtitles_language")
                .order_by("version", "pk")
            ):
                self.candidate_files[str(resource_file.pk)] = resource_file
                self.file_options.append(
                    {
                        "value": str(resource_file.pk),
                        "resource_value": option["value"],
                        "resource_file": resource_file,
                        "matches_request": resource_file_matches_request(
                            resource_file, intake_request
                        ),
                    }
                )
        self.fields["file_to_use"].choices = [
            (self.UPLOAD_FILE, "Upload a new file"),
            *((option["value"], option["value"]) for option in self.file_options),
        ]

        if len(candidates) == 1:
            self.fields["resource_to_use"].initial = self.resource_options[0]["value"]
        elif not candidates:
            self.fields["resource_to_use"].initial = self.CREATE_RESOURCE
        matching_files = [
            option for option in self.file_options if option["matches_request"]
        ]
        if len(matching_files) == 1:
            self.fields["file_to_use"].initial = matching_files[0]["value"]
        else:
            self.fields["file_to_use"].initial = self.UPLOAD_FILE

        self.fields[
            "new_resource_file_audio_language"
        ].initial = intake_request.audio_language_id
        self.fields[
            "new_resource_file_subtitle_language"
        ].initial = intake_request.subtitle_language_id
        self.fields["new_resource_imdb_id"].initial = extract_imdb_id(
            intake_request.imdb_link
        )
        self.fields["new_resource_name"].initial = intake_request.resource_title
        self.fields[
            "new_resource_name_disambiguator"
        ].initial = intake_request.resource_name_disambiguator
        for name in (*CONTENT_ADVISORY_FIELDS, *LIBRARY_CHECKOUT_FIELDS):
            self.fields[name].initial = getattr(intake_request, name)
        self.content_advisory_fields = [self[name] for name in CONTENT_ADVISORY_FIELDS]
        self.requested_advisories = [
            self.fields[name].label
            for name in CONTENT_ADVISORY_FIELDS
            if getattr(intake_request, name)
        ]

        if self.is_bound:
            creating = self.data.get("resource_to_use") == self.CREATE_RESOURCE
            uploading = creating or self.data.get("file_to_use") == self.UPLOAD_FILE
            self.fields["new_resource_name"].required = creating
            self.fields["new_resource_imdb_id"].required = creating and not bool(
                self.data.get("new_resource_not_in_imdb")
            )
            self.fields["new_resource_file"].required = uploading
            self.fields["new_resource_file_barcode"].required = uploading and not bool(
                self.data.get("new_resource_file_has_no_barcode")
            )
            self.fields["byu_call_number"].required = creating and bool(
                self.data.get("checked_out_from_hbll")
                or self.data.get("checked_out_from_other_byu_library")
            )

    @classmethod
    def draft_from(cls, data):
        """The answers so far, to restore when someone comes back to finish.

        The media file is too large to keep, and whoever approves must confirm
        the physical copy themselves.
        """
        draft = {}
        for name, field in cls.base_fields.items():
            if name in ("new_resource_file", "user_has_shown_proof_of_ownership"):
                continue
            if isinstance(field, forms.BooleanField):
                draft[name] = name in data
            elif name in data:
                draft[name] = data[name]
        return draft

    def clean(self):
        cleaned_data = super().clean()
        resource_choice = cleaned_data.get("resource_to_use")
        file_choice = cleaned_data.get("file_to_use")
        intake_request = self.intake_request

        if not intake_request.owner:
            self.add_error(
                None,
                "This request has no instructor, so nobody could be given access. "
                "Deny it instead.",
            )

        if resource_choice == self.CREATE_RESOURCE:
            selected_resource = None
            # A new resource has no files yet.
            file_choice = cleaned_data["file_to_use"] = self.UPLOAD_FILE
            self._clean_new_resource(cleaned_data)
        else:
            selected_resource = self.candidate_resources.get(resource_choice)

        selected_file = self.candidate_files.get(file_choice)
        if selected_file and selected_file.resource_id != getattr(
            selected_resource, "pk", None
        ):
            self.add_error(
                "file_to_use", "Choose a file that belongs to the chosen resource."
            )
        elif selected_file and not resource_file_matches_request(
            selected_file, intake_request
        ):
            self.add_error(
                "file_to_use",
                "That file does not match the requested audio and subtitle "
                "languages. Upload a new file instead.",
            )

        pending_resource_file = None
        if file_choice == self.UPLOAD_FILE:
            pending_resource_file = self._clean_uploaded_resource_file(
                cleaned_data, selected_resource
            )

        cleaned_data["selected_resource"] = selected_resource
        cleaned_data["selected_resource_file"] = selected_file
        cleaned_data["pending_resource_file"] = pending_resource_file
        return cleaned_data

    def _clean_new_resource(self, cleaned_data):
        for name in ("new_resource_name", "new_resource_name_disambiguator"):
            cleaned_data[name] = normalize_whitespace(cleaned_data.get(name) or "")
        if (
            cleaned_data["new_resource_name"]
            and Resource.objects.filter(
                name=cleaned_data["new_resource_name"],
                name_disambiguator=cleaned_data["new_resource_name_disambiguator"],
            ).exists()
        ):
            self.add_error(
                "new_resource_name_disambiguator",
                "A resource with this exact name already exists. Add a disambiguator "
                "such as the release year or director.",
            )
        if cleaned_data.get("new_resource_not_in_imdb"):
            cleaned_data["resolved_new_resource_imdb_id"] = ""
            return
        submitted_imdb_id = (cleaned_data.get("new_resource_imdb_id") or "").strip()
        imdb_id = extract_imdb_id(submitted_imdb_id)
        if submitted_imdb_id and imdb_id != submitted_imdb_id.casefold():
            self.add_error(
                "new_resource_imdb_id",
                "Enter an IMDb title ID in the form tt1234567.",
            )
        elif existing := Resource.objects.filter(imdb_id__iexact=imdb_id).first():
            self.add_error(
                "new_resource_imdb_id",
                f'"{existing}" already has this IMDb ID. If it is the same work, '
                "use it instead of creating a new resource.",
            )
        cleaned_data["resolved_new_resource_imdb_id"] = imdb_id

    def _clean_uploaded_resource_file(self, cleaned_data, selected_resource):
        uploaded_file = cleaned_data.get("new_resource_file")
        if not uploaded_file:
            return None
        if selected_resource and (
            media_type_for_file(uploaded_file.name) == Resource.MediaType.AUDIO
        ) != (selected_resource.media_type == Resource.MediaType.AUDIO):
            self.add_error(
                "new_resource_file",
                f"This file's type does not match the chosen "
                f"{selected_resource.get_media_type_display().lower()} resource.",
            )
            return None

        file_has_no_barcode = cleaned_data.get("new_resource_file_has_no_barcode")
        barcode = (
            None
            if file_has_no_barcode
            else cleaned_data.get("new_resource_file_barcode")
        )
        if not file_has_no_barcode and not barcode:
            return None
        if barcode and ResourceFile.objects.filter(barcode=barcode).exists():
            self.add_error(
                "new_resource_file_barcode",
                "Another file already has this barcode.",
            )
            return None

        resource_file = ResourceFile(
            resource=selected_resource,
            file=uploaded_file,
            version=cleaned_data.get("new_resource_file_version"),
            audio_language=cleaned_data.get("new_resource_file_audio_language"),
            burned_in_subtitles_language=cleaned_data.get(
                "new_resource_file_subtitle_language"
            ),
            full_video=cleaned_data.get("new_resource_file_full_video"),
            barcode=barcode,
        )
        try:
            resource_file.full_clean(
                exclude=None if selected_resource else ["resource"]
            )
        except ValidationError as error:
            self._add_resource_file_validation_errors(error)
            return None
        return resource_file

    def _add_resource_file_validation_errors(self, error):
        field_map = {
            "file": "new_resource_file",
            "version": "new_resource_file_version",
            "audio_language": "new_resource_file_audio_language",
            "burned_in_subtitles_language": "new_resource_file_subtitle_language",
            "barcode": "new_resource_file_barcode",
        }
        if not hasattr(error, "message_dict"):
            self.add_error(None, error.messages)
            return
        for field_name, field_errors in error.message_dict.items():
            self.add_error(field_map.get(field_name), field_errors)

    def approve(self):
        """Create whatever the decisions call for and grant the instructor access.

        Run inside a transaction, so a failure part way through leaves nothing behind.
        """
        intake_request = self.intake_request
        # Claim the request first, so a second, simultaneous approval stops before
        # copying any files.
        if not ResourceIntakeRequest.objects.filter(
            pk=intake_request.pk, status=ResourceIntakeRequest.Status.PENDING
        ).update(status=ResourceIntakeRequest.Status.APPROVED):
            raise Http404("This request has already been processed.")
        resource = self.cleaned_data["selected_resource"]
        if resource is None:
            resource = Resource.objects.create(
                name=self.cleaned_data["new_resource_name"],
                name_disambiguator=self.cleaned_data["new_resource_name_disambiguator"],
                media_type=media_type_for_file(
                    self.cleaned_data["pending_resource_file"].file.name
                ),
                requester_username=intake_request.owner.username,
                physical_copy_exists=True,
                imdb_id=self.cleaned_data["resolved_new_resource_imdb_id"],
                **{
                    name: self.cleaned_data[name]
                    for name in (*CONTENT_ADVISORY_FIELDS, *LIBRARY_CHECKOUT_FIELDS)
                },
            )

        resource_file = self.cleaned_data["selected_resource_file"]
        if resource_file is None:
            resource_file = self.cleaned_data["pending_resource_file"]
            resource_file.resource = resource
            resource_file.save()

        ResourceAccess.objects.get_or_create(
            user=intake_request.owner, resource=resource
        )
        intake_request.generated_resource = resource
        intake_request.approval_draft = {}
        intake_request.save(update_fields=["generated_resource", "approval_draft"])
        intake_request.record_review(ResourceIntakeRequest.Status.APPROVED)
        return resource, resource_file

from difflib import SequenceMatcher
from functools import cached_property
import re

from django import forms
from django.core.exceptions import ValidationError
from django.core.files import File

from .models import BYU_CALL_NUMBER_LABEL
from .models import BYU_COLLECTION_LABEL
from .models import BYU_LIBRARY_LABEL
from .models import ONE_BYU_OWNER_MESSAGE
from .models import Language
from .models import Resource
from .models import ResourceAccess
from .models import ResourceFile
from .models import Subtitle
from .models import media_type_for_file
from .models import validate_media_file
from .subtitle_uploads import build_subtitle_file_from_upload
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
        same_title = _normalize_match_value(resource.name) == normalized_title
        description = "Same title" if same_title else "Similar title"
        # Resources with the same IMDb ID are already in the list.
        if requested_imdb_id and extract_imdb_id(resource.imdb_id):
            description += ", but a different IMDb ID"
        candidates_by_id[resource.pk] = {
            "resource": resource,
            "match_type": "name",
            "score": score,
            "description": description,
        }

    return sorted(
        candidates_by_id.values(),
        key=lambda candidate: (
            {"imdb": 0, "name": 1}[candidate["match_type"]],
            -candidate["score"],
            candidate["resource"].name.casefold(),
        ),
    )


CHANGE_DISAMBIGUATOR = (
    "add or change the title disambiguator (for example, the release year or director)."
)
USE_EXISTING = (
    "Search for it in Step 1 to use it, request access, or ask for a new file of it."
)


def intake_conflicts(title, disambiguator, imdb_link):
    """Find the library resources that share the requested title or IMDb link.

    "invalid" means the answers match a resource, not just share its title.
    """
    title = normalize_whitespace(title).casefold()
    disambiguator = normalize_whitespace(disambiguator).casefold()
    imdb_id = extract_imdb_id(imdb_link)
    # SQLite only ignores case in unaccented Latin letters, so compare in Python.
    same_title = [
        resource
        for resource in Resource.objects.only(
            "name", "name_disambiguator", "media_type", "imdb_id"
        ).order_by("name_disambiguator")
        if resource.name.casefold() == title
    ]
    same_name = [
        resource
        for resource in same_title
        if resource.name_disambiguator.casefold() == disambiguator
    ]
    same_imdb_id = (
        list(Resource.objects.filter(imdb_id__iexact=imdb_id)) if imdb_id else []
    )
    if not same_name:
        title_message = (
            "Y-Video already has the following with this title. "
            "Check that yours is not one of them."
        )
    elif same_name[0].media_type == Resource.MediaType.WEB:
        title_message = (
            "Y-Video already has a web video with this title and disambiguator. "
            f"To request a physical copy, {CHANGE_DISAMBIGUATOR}"
        )
    else:
        title_message = (
            "Y-Video already has a resource with this title and disambiguator. "
            f"{USE_EXISTING} If yours is a different resource, {CHANGE_DISAMBIGUATOR}"
        )
    return {
        "title": {
            "message_id": "title-conflict-message",
            "resources": same_title,
            "message": title_message,
            "invalid": bool(same_name),
        },
        "imdb_link": {
            "message_id": "imdb-link-conflict-message",
            "resources": same_imdb_id,
            "message": (
                f"Y-Video already has a resource with this IMDb link. {USE_EXISTING} "
                "If yours is a different resource, leave the IMDb link blank."
            ),
            "invalid": bool(same_imdb_id),
        },
    }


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
BYU_OWNERSHIP_FIELDS = (
    "owned_by_byu_library",
    "owned_by_byu_collection",
    "byu_call_number",
)
# The fields inside each section the approval form can hide.
SECTION_FIELDS = {
    "new_resource": (
        "new_resource_name",
        "new_resource_name_disambiguator",
        "new_resource_imdb_id",
        "new_resource_not_in_imdb",
        *CONTENT_ADVISORY_FIELDS,
        *BYU_OWNERSHIP_FIELDS,
    ),
    "imdb_id": ("new_resource_imdb_id",),
    "call_number": ("byu_call_number",),
    "barcode": ("new_resource_file_barcode",),
}


class FileApprovalForm(forms.Form):
    """Makes the file an instructor asked for and gives them access to its resource.

    The answers start out as the instructor's, and staff may correct them. The request
    itself is left as the instructor wrote it.
    """

    chooses_resource = False

    new_resource_file = forms.FileField(label="Media file")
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
    # Required only while its section is shown: the browser skips disabled fields,
    # and clean() ignores hidden sections.
    new_resource_file_barcode = forms.CharField(
        max_length=13,
        label="Barcode",
        widget=forms.TextInput(attrs={"inputmode": "numeric"}),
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

    def __init__(self, *args, file_request, **kwargs):
        super().__init__(*args, **kwargs)
        self.file_request = file_request
        self.fields[
            "new_resource_file_audio_language"
        ].initial = file_request.audio_language_id
        self.fields[
            "new_resource_file_subtitle_language"
        ].initial = file_request.subtitle_language_id

        self.subtitle_languages = {
            f"subtitle_{language.pk}": language
            for language in file_request.subtitle_track_languages.all()
        }
        for name, language in self.subtitle_languages.items():
            self.fields[name] = forms.FileField(
                required=False, label=f"{language} subtitles (optional)"
            )
        self.subtitle_fields = [self[name] for name in self.subtitle_languages]

        # Checking the other answers first means a large file is only uploaded
        # once they are right.
        self.checking = "check_only" in self.data
        self.fields["new_resource_file"].required = not self.checking

    @cached_property
    def shown(self):
        """Which choices and sections apply to the answers so far.

        The page opens in this state, and intake_approval.js keeps it up to date
        as the answers change.
        """
        return {"barcode": not self["new_resource_file_has_no_barcode"].value()}

    @classmethod
    def draft_from(cls, data):
        """The answers so far, to restore when someone comes back to finish.

        Files are not kept, and whoever approves must confirm the physical copy
        themselves.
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
        # Answers in hidden sections are sent only so they survive a failed
        # attempt. They are neither checked nor used.
        for section, names in SECTION_FIELDS.items():
            if section in self.shown and not self.shown[section]:
                for name in names:
                    self.errors.pop(name, None)
                    cleaned_data[name] = self.fields[name].to_python(None)

        if not self.file_request.requester:
            self.add_error(
                None,
                "This request has no instructor, so nobody could be given access. "
                "Deny it instead.",
            )

        resource = self._clean_resource(cleaned_data)
        cleaned_data["selected_resource"] = resource
        cleaned_data["pending_resource_file"] = self._clean_uploaded_resource_file(
            cleaned_data, resource
        )
        cleaned_data["pending_subtitles"] = self._clean_subtitles(
            cleaned_data, resource
        )
        return cleaned_data

    def _clean_resource(self, cleaned_data):
        """The existing resource to add the file to, or None to create one."""
        return self.file_request.resource

    def _unused_subtitle_name(self, resource, language):
        """The language's name, numbered if the instructor already has one like it."""
        used = set(
            Subtitle.objects.filter(
                resource=resource, owner=self.file_request.requester, language=language
            ).values_list("name", flat=True)
        )
        name, number = language.language, 2
        while name in used:
            name = f"{language.language} {number}"
            number += 1
        return name

    def _clean_subtitles(self, cleaned_data, resource):
        subtitles = []
        for name, language in self.subtitle_languages.items():
            upload = cleaned_data.get(name)
            if not upload:
                continue
            try:
                subtitle = Subtitle(
                    resource=resource,
                    owner=self.file_request.requester,
                    language=language,
                    name=self._unused_subtitle_name(resource, language),
                    subtitles_file=build_subtitle_file_from_upload(upload),
                )
                subtitle.full_clean(exclude=[] if resource else ["resource"])
            except ValidationError as error:
                self.add_error(name, error.messages)
            else:
                subtitles.append(subtitle)
        return subtitles

    def _clean_uploaded_resource_file(self, cleaned_data, selected_resource):
        uploaded_file = cleaned_data.get("new_resource_file")
        # The check before uploading sends only the file's name.
        file_name = (
            uploaded_file.name
            if uploaded_file
            else self.data.get("new_resource_file_name", "")
        )
        if self.checking and file_name:
            try:
                validate_media_file(File(None, name=file_name))
            except ValidationError as error:
                self.add_error("new_resource_file", error)
                return None
        if (
            file_name
            and selected_resource
            and (media_type_for_file(file_name) == Resource.MediaType.AUDIO)
            != (selected_resource.media_type == Resource.MediaType.AUDIO)
        ):
            self.add_error(
                "new_resource_file",
                f"This file's type does not match the chosen "
                f"{selected_resource.get_media_type_display().lower()} resource.",
            )
            return None

        version = cleaned_data.get("new_resource_file_version") or ""
        if (
            selected_resource
            and selected_resource.resource_files.filter(version=version).exists()
        ):
            self.add_error(
                "new_resource_file_version",
                "This resource already has a file with the same version. Enter "
                "something that tells the two apart, such as the language.",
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
                exclude=[
                    *([] if selected_resource else ["resource"]),
                    *([] if uploaded_file else ["file"]),
                ]
            )
        except ValidationError as error:
            self._add_resource_file_validation_errors(error)
            return None
        return resource_file if uploaded_file else None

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
        file_request = self.file_request
        # This comes first so a second, simultaneous approval stops before copying
        # any files.
        file_request.record_review(file_request.Status.APPROVED)
        resource = self.cleaned_data["selected_resource"] or self._create_resource()

        resource_file = self.cleaned_data["pending_resource_file"]
        resource_file.resource = resource
        resource_file.save()
        for subtitle in self.cleaned_data["pending_subtitles"]:
            subtitle.resource = resource
            subtitle.save()

        ResourceAccess.objects.get_or_create(
            user=file_request.requester, resource=resource
        )
        file_request.approval_draft = {}
        file_request.save(update_fields=["approval_draft"])
        return resource, resource_file


class ResourceIntakeApprovalForm(FileApprovalForm):
    """Also settles which resource the file belongs to, creating it if need be."""

    chooses_resource = True
    CREATE_RESOURCE = "create-resource"

    resource_to_use = forms.ChoiceField(choices=(), widget=forms.RadioSelect)
    new_resource_name = forms.CharField(max_length=255, label="Name")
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
    owned_by_byu_library = forms.BooleanField(required=False, label=BYU_LIBRARY_LABEL)
    owned_by_byu_collection = forms.BooleanField(
        required=False, label=BYU_COLLECTION_LABEL
    )
    byu_call_number = forms.CharField(max_length=255, label=BYU_CALL_NUMBER_LABEL)
    new_resource_imdb_id = forms.CharField(label="IMDb ID")
    new_resource_not_in_imdb = forms.BooleanField(
        required=False, label="This resource is not listed on IMDb"
    )

    def __init__(self, *args, file_request, **kwargs):
        super().__init__(*args, file_request=file_request, **kwargs)
        candidates = resource_match_candidates(file_request)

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

        if len(candidates) == 1:
            self.fields["resource_to_use"].initial = self.resource_options[0]["value"]
        elif not candidates:
            self.fields["resource_to_use"].initial = self.CREATE_RESOURCE

        self.fields["new_resource_imdb_id"].initial = extract_imdb_id(
            file_request.imdb_link
        )
        self.fields["new_resource_name"].initial = file_request.resource_title
        self.fields[
            "new_resource_name_disambiguator"
        ].initial = file_request.resource_name_disambiguator
        for name in (*CONTENT_ADVISORY_FIELDS, *BYU_OWNERSHIP_FIELDS):
            self.fields[name].initial = getattr(file_request, name)
        self.content_advisory_fields = [self[name] for name in CONTENT_ADVISORY_FIELDS]
        self.requested_advisories = [
            self.fields[name].label
            for name in CONTENT_ADVISORY_FIELDS
            if getattr(file_request, name)
        ]

    @cached_property
    def shown(self):
        resource = (
            self["resource_to_use"].value()
            if self.resource_options
            else self.CREATE_RESOURCE
        )
        creating = resource == self.CREATE_RESOURCE
        return {
            **super().shown,
            "resource": resource,
            "new_resource": creating,
            "imdb_id": creating and not self["new_resource_not_in_imdb"].value(),
            "call_number": bool(
                self["owned_by_byu_library"].value()
                or self["owned_by_byu_collection"].value()
            ),
        }

    def _clean_resource(self, cleaned_data):
        resource_choice = cleaned_data.get("resource_to_use")
        if resource_choice == self.CREATE_RESOURCE:
            self._clean_new_resource(cleaned_data)
            return None
        resource = self.candidate_resources.get(resource_choice)
        if resource:
            self._reject_duplicate_languages(cleaned_data, resource)
        return resource

    def _reject_duplicate_languages(self, cleaned_data, resource):
        """An instructor who needs a copy the resource already has should request
        access to it, not have staff upload it again."""
        duplicate = resource.resource_files.filter(
            is_projection_file=False,
            audio_language=cleaned_data.get("new_resource_file_audio_language"),
            burned_in_subtitles_language=cleaned_data.get(
                "new_resource_file_subtitle_language"
            ),
        ).first()
        if duplicate:
            self.add_error(
                "new_resource_file_audio_language",
                f'"{resource}" already has a file with these audio and burned-in '
                f"subtitle languages ({duplicate.version or 'unversioned'}). "
                "Deny this request and ask the instructor to request access to "
                "that resource, or a new file of it, instead.",
            )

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
        if (
            cleaned_data["owned_by_byu_library"]
            and cleaned_data["owned_by_byu_collection"]
        ):
            self.add_error("owned_by_byu_collection", ONE_BYU_OWNER_MESSAGE)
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

    def _create_resource(self):
        return Resource.objects.create(
            name=self.cleaned_data["new_resource_name"],
            name_disambiguator=self.cleaned_data["new_resource_name_disambiguator"],
            media_type=media_type_for_file(
                self.cleaned_data["pending_resource_file"].file.name
            ),
            requester_username=self.file_request.requester.username,
            physical_copy_exists=True,
            imdb_id=self.cleaned_data["resolved_new_resource_imdb_id"],
            **{
                name: self.cleaned_data[name]
                for name in (*CONTENT_ADVISORY_FIELDS, *BYU_OWNERSHIP_FIELDS)
            },
        )

    def approve(self):
        resource, resource_file = super().approve()
        self.file_request.generated_resource = resource
        self.file_request.save(update_fields=["generated_resource"])
        return resource, resource_file

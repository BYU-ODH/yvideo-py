from difflib import SequenceMatcher
import logging
import os
import re

from django import forms
from django.contrib import admin
from django.contrib import messages
from django.contrib.admin.views.main import ChangeList
from django.core.exceptions import FieldDoesNotExist
from django.core.exceptions import PermissionDenied
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db import models
from django.db import transaction
from django.db.models.functions import Lower
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils.html import format_html
from reversion.admin import VersionAdmin

from .forms import AddUserLookupForm
from .forms import ContentAdminForm
from .forms import FileNameWidget
from .forms import SubtitleAdminForm
from .forms import UserAdminForm
from .models import AuthToken
from .models import BlankAnnotation
from .models import BlurAnchorPoint
from .models import BlurAnnotation
from .models import Clip
from .models import CommentAnnotation
from .models import Content
from .models import Course
from .models import Language
from .models import MuteAnnotation
from .models import Overlay
from .models import PauseAnnotation
from .models import Playlist
from .models import PlaylistUserAccess
from .models import Resource
from .models import ResourceAccess
from .models import ResourceAccessRequest
from .models import ResourceFile
from .models import ResourceFileKey
from .models import ResourceIntakeRequest
from .models import SkipAnnotation
from .models import Subtitle
from .models import Track
from .models import User
from .models import UserCourses
from .models import YearTerm
from .models import media_type_for_file
from .utils import normalize_whitespace
from .utils import title_sort

logger = logging.getLogger(__name__)


def _admin_site_has_permission(request):
    # Lab assistants are not staff, but they review resource requests here.
    # LabAssistantReviewAdmin limits what they can see.
    user = request.user
    return user.is_active and (user.is_staff or user.is_lab_assistant)


admin.site.has_permission = _admin_site_has_permission

IMDB_ID_PATTERN = re.compile(r"\btt\d{7,}\b", re.IGNORECASE)
FUZZY_RESOURCE_MATCH_THRESHOLD = 80
MAX_FUZZY_RESOURCE_MATCHES = 5


def _extract_imdb_id(value):
    match = IMDB_ID_PATTERN.search(value or "")
    return match.group(0).lower() if match else ""


def _normalize_match_value(value):
    return "".join(
        character for character in (value or "").casefold() if character.isalnum()
    )


def _resource_match_candidates(intake_request):
    """Return likely existing Resources, with exact IMDb matches ranked first."""
    if not intake_request:
        return []

    resources = list(Resource.objects.all())
    requested_imdb_id = _extract_imdb_id(intake_request.imdb_link)
    normalized_title = _normalize_match_value(intake_request.resource_title)
    candidates_by_id = {}

    for resource in resources:
        if (
            requested_imdb_id
            and _extract_imdb_id(resource.imdb_id) == requested_imdb_id
        ):
            candidates_by_id[resource.pk] = {
                "resource": resource,
                "match_type": "imdb",
                "score": 100,
                "description": f"IMDb ID {requested_imdb_id}",
            }

    fuzzy_matches = []
    if normalized_title:
        for resource in resources:
            normalized_resource_name = _normalize_match_value(resource.name)
            score = round(
                SequenceMatcher(
                    None, normalized_title, normalized_resource_name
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
            "description": f"similar title ({score}%)",
        }

    if (
        intake_request.generated_resource_id
        and intake_request.generated_resource_id not in candidates_by_id
    ):
        resource = intake_request.generated_resource
        candidates_by_id[resource.pk] = {
            "resource": resource,
            "match_type": "associated",
            "score": 100,
            "description": "currently associated with this request",
        }

    return sorted(
        candidates_by_id.values(),
        key=lambda candidate: (
            {"associated": 0, "imdb": 1, "name": 2}[candidate["match_type"]],
            -candidate["score"],
            candidate["resource"].name.casefold(),
        ),
    )


def _language_matches_request(language, requested_language):
    """A request that names no language accepts any."""
    return requested_language is None or language == requested_language


def _resource_file_matches_request(resource_file, intake_request):
    return _resource_file_matches_languages(
        resource_file,
        intake_request.audio_language,
        intake_request.subtitle_language,
    )


def _resource_file_matches_languages(resource_file, audio_language, subtitle_language):
    return _language_matches_request(
        resource_file.audio_language, audio_language
    ) and _language_matches_request(
        resource_file.burned_in_subtitles_language,
        subtitle_language,
    )


class ResourceIntakeRequestAdminForm(forms.ModelForm):
    CREATE_RESOURCE = "create-resource"
    UPLOAD_FILE = "upload-file"

    resource_to_use = forms.ChoiceField(
        choices=(),
        widget=forms.RadioSelect,
        label="Resource to use",
        help_text=(
            "Choose a likely existing Resource or create a new one from the "
            "request information above."
        ),
    )
    new_resource_imdb_id = forms.CharField(
        required=False,
        label="IMDb id",
        help_text=(
            "Required when creating a Resource that is listed in IMDb, e.g. "
            "tt2278388. Find it in the URL of the title's IMDb page: "
            "imdb.com/title/tt2278388/."
        ),
    )
    new_resource_not_in_imdb = forms.BooleanField(
        required=False,
        label="Resource is not in IMDb",
        help_text="An internal BYU Resource ID will be generated.",
    )
    file_to_use = forms.ChoiceField(
        choices=(),
        widget=forms.RadioSelect,
        label="File to use",
        help_text=(
            "Choose a ResourceFile that matches the requested languages, or "
            "upload a new file."
        ),
    )
    new_resource_file = forms.FileField(
        required=False,
        label="File upload",
        help_text='Required when "Upload new file" is selected.',
    )
    new_resource_file_version = forms.CharField(
        required=False,
        max_length=100,
        label="Uploaded file version",
        help_text="Optional; leave blank if the file has no distinct version.",
    )
    new_resource_file_audio_language = forms.ModelChoiceField(
        queryset=Language.objects.all(),
        required=False,
        label="Uploaded file audio language",
        help_text="Optional; leave blank for media without spoken audio.",
    )
    new_resource_file_subtitle_language = forms.ModelChoiceField(
        queryset=Language.objects.all(),
        required=False,
        label="Uploaded file burned-in subtitle language",
        help_text="Optional; leave blank for media without burned-in subtitles.",
    )
    new_resource_file_full_video = forms.BooleanField(
        required=False,
        initial=True,
        label="Uploaded file contains the full video",
        help_text="Clear this checkbox if the uploaded file is only a portion.",
    )
    new_resource_file_barcode = forms.CharField(
        required=False,
        max_length=13,
        label="Uploaded file barcode",
        help_text="Enter the 12- or 13-digit EAN/UPC barcode.",
    )
    new_resource_file_has_no_barcode = forms.BooleanField(
        required=False,
        label="Uploaded file has no barcode",
        help_text="An internal BYU barcode will be generated.",
    )
    user_has_shown_proof_of_ownership = forms.BooleanField(
        required=False,
        label="User has shown proof of ownership",
        help_text="Required before this intake request can be approved.",
    )

    class Meta:
        model = ResourceIntakeRequest
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        candidates = _resource_match_candidates(self.instance)

        self.candidate_resources = {
            str(candidate["resource"].pk): candidate["resource"]
            for candidate in candidates
        }
        resource_choices = [
            (
                self.CREATE_RESOURCE,
                "Create from scratch",
            )
        ]
        for candidate in candidates:
            resource = candidate["resource"]
            imdb_id = _extract_imdb_id(resource.imdb_id)
            if imdb_id:
                imdb_url = f"https://www.imdb.com/title/{imdb_id}/"
                imdb_display = format_html(
                    '<a href="{}" target="_blank" rel="noopener">IMDb {}</a>',
                    imdb_url,
                    imdb_id,
                )
            else:
                imdb_display = format_html(
                    '<span class="intake-missing-imdb">{}</span>',
                    "(no IMDb id)",
                )
            resource_choices.append(
                (
                    str(resource.pk),
                    format_html(
                        "{} — {} — {}",
                        resource.name,
                        imdb_display,
                        candidate["description"],
                    ),
                )
            )
        self.fields["resource_to_use"].choices = resource_choices

        self.candidate_files = {}
        file_choices = [(self.UPLOAD_FILE, "Upload new file")]
        for candidate in candidates:
            resource = candidate["resource"]
            for resource_file in resource.resource_files.select_related(
                "audio_language", "burned_in_subtitles_language"
            ).order_by("version", "pk"):
                self.candidate_files[str(resource_file.pk)] = resource_file
                language_status = _resource_file_matches_request(
                    resource_file, self.instance
                )
                file_choices.append(
                    (
                        str(resource_file.pk),
                        self._resource_file_label(
                            resource, resource_file, language_status
                        ),
                    )
                )
        self.fields["file_to_use"].choices = file_choices

        if self.instance.generated_resource_id:
            self.fields["resource_to_use"].initial = str(
                self.instance.generated_resource_id
            )
        elif len(candidates) == 1:
            self.fields["resource_to_use"].initial = str(candidates[0]["resource"].pk)
        elif not candidates:
            self.fields["resource_to_use"].initial = self.CREATE_RESOURCE

        matching_files = [
            resource_file
            for resource_file in self.candidate_files.values()
            if _resource_file_matches_request(resource_file, self.instance)
        ]
        if len(matching_files) == 1:
            self.fields["file_to_use"].initial = str(matching_files[0].pk)
        elif not matching_files:
            self.fields["file_to_use"].initial = self.UPLOAD_FILE

        self.fields[
            "new_resource_file_audio_language"
        ].initial = self.instance.audio_language_id
        self.fields[
            "new_resource_file_subtitle_language"
        ].initial = self.instance.subtitle_language_id
        self.fields["new_resource_imdb_id"].initial = _extract_imdb_id(
            self.instance.imdb_link
        )

        if self.is_bound:
            create_selected = self.data.get("resource_to_use") == self.CREATE_RESOURCE
            resource_not_in_imdb = bool(self.data.get("new_resource_not_in_imdb"))
            upload_selected = (
                create_selected or self.data.get("file_to_use") == self.UPLOAD_FILE
            )
            file_has_no_barcode = bool(
                self.data.get("new_resource_file_has_no_barcode")
            )
            checked_out_from_library = bool(
                self.data.get("checked_out_from_hbll")
            ) or bool(self.data.get("checked_out_from_other_byu_library"))
        else:
            create_selected = (
                self.fields["resource_to_use"].initial == self.CREATE_RESOURCE
            )
            resource_not_in_imdb = False
            upload_selected = self.fields["file_to_use"].initial == self.UPLOAD_FILE
            file_has_no_barcode = False
            checked_out_from_library = (
                self.instance.checked_out_from_hbll
                or self.instance.checked_out_from_other_byu_library
            )

        self.fields["new_resource_imdb_id"].required = (
            create_selected and not resource_not_in_imdb
        )
        self.fields["new_resource_file"].required = upload_selected
        self.fields["new_resource_file_barcode"].required = (
            upload_selected and not file_has_no_barcode
        )
        self.fields["byu_call_number"].required = checked_out_from_library

    @staticmethod
    def _resource_file_label(resource, resource_file, language_status):
        file_name = os.path.basename(resource_file.file.name)
        scope = "full work" if resource_file.full_video else "portion"
        audio = resource_file.audio_language or "not specified"
        subtitles = resource_file.burned_in_subtitles_language or "none"
        barcode = resource_file.barcode or "not assigned"
        status_class = (
            "intake-file-status--match"
            if language_status
            else "intake-file-status--mismatch"
        )
        status_text = (
            "Matches requested languages"
            if language_status
            else "Does not match requested languages"
        )
        return format_html(
            '<strong class="intake-file-title">{} — {}</strong>'
            '<span class="intake-file-meta"><strong>File:</strong> {}</span>'
            '<span class="intake-file-meta"><strong>Audio:</strong> {}</span>'
            '<span class="intake-file-meta"><strong>Burned-in subtitles:</strong> '
            "{}</span>"
            '<span class="intake-file-meta"><strong>Scope:</strong> {}</span>'
            '<span class="intake-file-meta"><strong>Barcode:</strong> {}</span>'
            '<span class="intake-file-status {}">{}</span>',
            resource.name,
            resource_file.version,
            file_name,
            audio,
            subtitles,
            scope,
            barcode,
            status_class,
            status_text,
        )

    def clean(self):
        cleaned_data = super().clean()
        resource_choice = cleaned_data.get("resource_to_use")
        file_choice = cleaned_data.get("file_to_use")
        approving_request = "_approve_request" in self.data
        if (
            approving_request
            and self.instance.status == ResourceIntakeRequest.Status.APPROVED
        ):
            raise ValidationError("This request has already been approved.")

        if resource_choice == self.CREATE_RESOURCE:
            selected_resource = None
            if file_choice != self.UPLOAD_FILE:
                file_choice = self.UPLOAD_FILE
                cleaned_data["file_to_use"] = self.UPLOAD_FILE
        else:
            selected_resource = self.candidate_resources.get(resource_choice)

        selected_file = None
        if file_choice and file_choice != self.UPLOAD_FILE:
            selected_file = self.candidate_files.get(file_choice)

        pending_resource_file = None
        if approving_request:
            owner = cleaned_data.get("owner", self.instance.owner)
            if not owner:
                self.add_error(
                    "resource_to_use",
                    "The request must have an owner before it can be approved.",
                )
            if not cleaned_data.get("user_has_shown_proof_of_ownership"):
                self.add_error(
                    "user_has_shown_proof_of_ownership",
                    "Confirm that the user has shown proof of ownership before "
                    "approving this request.",
                )

            if resource_choice == self.CREATE_RESOURCE:
                resource_title = cleaned_data.get("resource_title") or ""
                if Resource.objects.filter(
                    name=normalize_whitespace(resource_title),
                    name_disambiguator=normalize_whitespace(
                        cleaned_data.get("resource_name_disambiguator") or ""
                    ),
                ).exists():
                    self.add_error(
                        "resource_to_use",
                        "A Resource with this exact name already exists. Select it or "
                        "change the request title before creating a new Resource.",
                    )
                if cleaned_data.get("new_resource_not_in_imdb"):
                    cleaned_data["resolved_new_resource_imdb_id"] = ""
                else:
                    submitted_imdb_id = (
                        cleaned_data.get("new_resource_imdb_id") or ""
                    ).strip()
                    imdb_id = _extract_imdb_id(submitted_imdb_id)
                    if imdb_id != submitted_imdb_id.casefold():
                        self.add_error(
                            "new_resource_imdb_id",
                            "Enter an IMDb title ID in the form tt1234567.",
                        )
                    elif Resource.objects.filter(imdb_id__iexact=imdb_id).exists():
                        self.add_error(
                            "new_resource_imdb_id",
                            "A Resource with this IMDb ID already exists. Select "
                            "that Resource instead.",
                        )
                    cleaned_data["resolved_new_resource_imdb_id"] = imdb_id
            elif not selected_resource and resource_choice:
                self.add_error(
                    "resource_to_use",
                    "Select one of the Resource candidates shown.",
                )

            if selected_file and (
                not selected_resource
                or selected_file.resource_id != selected_resource.pk
            ):
                self.add_error(
                    "file_to_use",
                    "The selected ResourceFile does not belong to the selected Resource.",
                )
            elif selected_file and not _resource_file_matches_languages(
                selected_file,
                cleaned_data.get("audio_language"),
                cleaned_data.get("subtitle_language"),
            ):
                self.add_error(
                    "file_to_use",
                    "The selected ResourceFile does not match the requested audio "
                    "and subtitle languages. Upload a new file instead.",
                )
            elif file_choice and file_choice != self.UPLOAD_FILE and not selected_file:
                self.add_error(
                    "file_to_use",
                    "Select one of the ResourceFile candidates shown.",
                )

            if file_choice == self.UPLOAD_FILE:
                pending_resource_file = self._clean_uploaded_resource_file(
                    cleaned_data, selected_resource
                )

        cleaned_data["selected_resource"] = selected_resource
        cleaned_data["selected_resource_file"] = selected_file
        cleaned_data["pending_resource_file"] = pending_resource_file
        return cleaned_data

    def _clean_uploaded_resource_file(self, cleaned_data, selected_resource):
        uploaded_file = cleaned_data.get("new_resource_file")
        if not uploaded_file:
            return None
        if selected_resource and (
            media_type_for_file(uploaded_file.name) == Resource.MediaType.AUDIO
        ) != (selected_resource.media_type == Resource.MediaType.AUDIO):
            self.add_error(
                "new_resource_file",
                f"This file's type does not match the selected "
                f"{selected_resource.get_media_type_display()} Resource.",
            )
            return None

        version = cleaned_data.get("new_resource_file_version")
        audio_language = cleaned_data.get("new_resource_file_audio_language")
        subtitle_language = cleaned_data.get("new_resource_file_subtitle_language")
        full_video = cleaned_data.get("new_resource_file_full_video")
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
                "A ResourceFile with this barcode already exists.",
            )
            return None

        if audio_language and not _language_matches_request(
            audio_language, cleaned_data.get("audio_language")
        ):
            self.add_error(
                "new_resource_file_audio_language",
                "Choose the audio language requested above.",
            )
        if subtitle_language and not _language_matches_request(
            subtitle_language, cleaned_data.get("subtitle_language")
        ):
            self.add_error(
                "new_resource_file_subtitle_language",
                "Choose the burned-in subtitle language requested above.",
            )

        resource = selected_resource or Resource(
            name=cleaned_data.get("resource_title") or "",
            media_type=Resource.MediaType.VIDEO,
            requester_username=(
                cleaned_data["owner"].username if cleaned_data.get("owner") else ""
            ),
        )
        resource_file = ResourceFile(
            resource=resource,
            file=uploaded_file,
            version=version,
            audio_language=audio_language,
            burned_in_subtitles_language=subtitle_language,
            full_video=full_video,
            barcode=barcode,
        )
        try:
            resource_file.full_clean(
                exclude=["resource"] if not selected_resource else None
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
            "burned_in_subtitles_language": ("new_resource_file_subtitle_language"),
            "barcode": "new_resource_file_barcode",
        }
        if hasattr(error, "message_dict"):
            for field_name, field_errors in error.message_dict.items():
                form_field = field_map.get(field_name)
                for field_error in field_errors:
                    self.add_error(form_field, field_error)
        else:
            for field_error in error.messages:
                self.add_error(None, field_error)


class AutocompleteTargetAdmin(VersionAdmin):
    """Admin for a model that other admin pages pick through an autocomplete box.

    Each autocomplete result is labeled with __str__, and many __str__ methods read a
    related row (a playlist's owner, a track's overlay). Without a JOIN, every
    result costs an extra query for each of those rows. List the relations __str__
    reads in label_related, and they load in the same query as the results.

    Autocomplete also pages through results, which needs a fixed order, so rows with no
    order of their own are sorted newest first.
    """

    label_related = ()

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if self.label_related:
            queryset = queryset.select_related(*self.label_related)
        return queryset if queryset.ordered else queryset.order_by("-pk")


class CaseInsensitiveChangeList(ChangeList):
    def get_ordering_field(self, field_name):
        order_field = super().get_ordering_field(field_name)
        if not isinstance(order_field, str):
            return order_field
        try:
            field = self.lookup_opts.get_field(order_field)
        except FieldDoesNotExist:
            return order_field
        if order_field in ("name", "title"):
            return title_sort(order_field)
        if isinstance(field, (models.CharField, models.TextField, models.FileField)):
            return Lower(order_field)
        return order_field


class CaseInsensitiveSortAdmin:
    # SQLite sorts uppercase before lowercase, so "Zebra" would precede "apple".
    def get_changelist(self, request, **kwargs):
        return CaseInsensitiveChangeList


@admin.register(User)
class UserAdmin(AutocompleteTargetAdmin):
    list_display = (
        "username",
        "netid",
        "first_name",
        "last_name",
        "email",
        "privilege_level",
        "privilege_level_override",
        "privilege_level_override_expires_at",
        "is_superuser",
        "is_staff",
        "group_names",
        "date_joined",
    )
    list_filter = (
        "groups",
        "privilege_level",
        "privilege_level_override",
        "is_superuser",
        "is_staff",
        "date_joined",
    )
    search_fields = ("username", "netid", "first_name", "last_name")
    add_form_template = "admin/core/user/add_form.html"
    # Authentication is OIDC-only, so there is no password for an admin to
    # manage. Leaving the field on the form made it required to save a user,
    # and anything typed there was stored verbatim as the password hash.
    exclude = ("password",)
    # Login resets this from BYU's records; use the override to elevate someone.
    readonly_fields = ("privilege_level",)
    form = UserAdminForm

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("groups")

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        # Each permission's label shows its content type ("Core | playlist | Can add
        # playlist"). Loading the content types in the same query avoids one extra
        # query per permission.
        if db_field.name == "user_permissions":
            kwargs["queryset"] = db_field.remote_field.model.objects.select_related(
                "content_type"
            )
        return super().formfield_for_manytomany(db_field, request, **kwargs)

    @admin.display(description="Groups")
    def group_names(self, user):
        return ", ".join(group.name for group in user.groups.all()) or "—"

    def add_view(self, request, form_url="", extra_context=None):
        # A new user's data (name, netid, permissions) comes entirely from BYU's
        # APIs, so instead of Django's generic model-field add form, admins just
        # supply a BYU ID (to create/populate a user) or a NetID (to find an
        # existing one).
        with self.create_revision(request):
            return self._add_view(request, form_url, extra_context)

    def _add_view(self, request, form_url="", extra_context=None):
        if not self.has_add_permission(request):
            raise PermissionDenied

        if request.method == "POST":
            form = AddUserLookupForm(request.POST)
            if form.is_valid():
                user = form.resolved_user
                if form.created:
                    self.log_addition(
                        request, user, "Added via BYU ID lookup in admin."
                    )
                    messages.success(
                        request,
                        f'The user "{user}" was created and populated from BYU\'s directory.',
                    )
                    if getattr(form, "enrollment_warning", None):
                        messages.warning(request, form.enrollment_warning)
                else:
                    messages.info(request, f'Found existing user "{user}".')
                return HttpResponseRedirect(
                    reverse("admin:core_user_change", args=(user.pk,))
                )
        else:
            form = AddUserLookupForm()

        context = {
            **self.admin_site.each_context(request),
            "title": "Add user",
            "opts": self.model._meta,
        }
        if extra_context:
            context.update(extra_context)
        context["form"] = form
        return render(request, self.add_form_template, context)


@admin.register(Resource)
class ResourceAdmin(CaseInsensitiveSortAdmin, AutocompleteTargetAdmin):
    list_display = (
        "name",
        "name_disambiguator",
        "media_type",
        "imdb_id",
        "requester_username",
        "copyrighted",
        "views",
        "created_at",
    )
    list_filter = ("media_type", "copyrighted", "physical_copy_exists", "created_at")
    search_fields = ("name", "name_disambiguator", "imdb_id")

    class Media:
        js = ("js/admin_call_number.js",)

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        # Provide Resource Access to the request that wanted this Resource to be created
        # This only works if the user exists. We cannot build users based off of netid, so
        # without BYUID, there is no way to create a non-existant user if the requester is
        # not already in the system.
        requester_username = obj.requester_username
        try:
            user = User.objects.get(username=requester_username)
        except Exception:
            return
        ResourceAccess.objects.get_or_create(user=user, resource=obj)


class LabAssistantReviewAdmin(VersionAdmin):
    """Admin for requests that lab assistants approve or deny."""

    readonly_fields = ("status", "reviewed_at")
    # Who asked for what, and what they agreed to, is the instructor's to say.
    requester_fields = ()

    def get_readonly_fields(self, request, obj=None):
        readonly_fields = super().get_readonly_fields(request, obj)
        if request.user.is_superuser:
            return readonly_fields
        return (
            *readonly_fields,
            *self.requester_fields,
            "acknowledged_compliance",
            "acknowledged_fair_use_limitation",
        )

    def has_module_permission(self, request):
        return request.user.is_lab_assistant or super().has_module_permission(request)

    def has_view_permission(self, request, obj=None):
        return request.user.is_lab_assistant or super().has_view_permission(
            request, obj
        )

    def has_change_permission(self, request, obj=None):
        return request.user.is_lab_assistant or super().has_change_permission(
            request, obj
        )

    # Reverting a revision restores every object in it, whatever its model.
    def revision_view(self, request, object_id, version_id, extra_context=None):
        if not request.user.is_superuser:
            raise PermissionDenied
        return super().revision_view(request, object_id, version_id, extra_context)


@admin.register(ResourceIntakeRequest)
class ResourceIntakeRequestAdmin(LabAssistantReviewAdmin):
    form = ResourceIntakeRequestAdminForm
    requester_fields = ("owner",)
    change_form_template = "admin/core/resourceintakerequest/change_form.html"
    list_display = (
        "resource_title",
        "resource_name_disambiguator",
        "owner",
        "status",
        "date_needed",
        "existing_matches_summary",
        "generated_resource",
        "created_at",
    )
    list_filter = (
        "status",
        "checked_out_from_hbll",
        "checked_out_from_other_byu_library",
    )
    search_fields = ("resource_title", "owner__username", "owner__netid")
    autocomplete_fields = ("owner",)

    class Media:
        js = ("js/admin_call_number.js",)

    fieldsets = (
        (
            None,
            {
                "fields": (
                    ("owner", "date_needed"),
                    "resource_title",
                    "resource_name_disambiguator",
                    "imdb_link",
                    ("audio_language", "audio_language_other"),
                    ("subtitle_language", "subtitle_language_other"),
                    (
                        "checked_out_from_hbll",
                        "checked_out_from_other_byu_library",
                    ),
                    "byu_call_number",
                    (
                        "violence_or_blood_and_gore",
                        "nudity_or_sexual_content",
                    ),
                    (
                        "profanity_or_vulgarity",
                        "self_harm_or_suicide",
                        "drug_use",
                    ),
                    "special_requests",
                    (
                        "acknowledged_compliance",
                        "acknowledged_fair_use_limitation",
                    ),
                )
            },
        ),
        (
            "Intake Decisions",
            {
                "fields": (
                    "resource_to_use",
                    "new_resource_imdb_id",
                    "new_resource_not_in_imdb",
                    "file_to_use",
                    (
                        "new_resource_file",
                        "new_resource_file_full_video",
                        "new_resource_file_version",
                        "new_resource_file_audio_language",
                        "new_resource_file_subtitle_language",
                        "new_resource_file_barcode",
                        "new_resource_file_has_no_barcode",
                    ),
                    "user_has_shown_proof_of_ownership",
                )
            },
        ),
        ("Review", {"fields": ("status", "reviewed_at", "denial_reason")}),
    )

    @admin.display(description="Existing matches")
    def existing_matches_summary(self, obj):
        candidates = _resource_match_candidates(obj)
        if not candidates:
            return "None"
        matching_file_count = sum(
            any(
                _resource_file_matches_request(resource_file, obj)
                for resource_file in candidate[
                    "resource"
                ].resource_files.select_related(
                    "audio_language", "burned_in_subtitles_language"
                )
            )
            for candidate in candidates
        )
        return (
            f"{len(candidates)} candidate(s), {matching_file_count} with matching files"
        )

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if "_approve_request" not in request.POST:
            return

        try:
            with transaction.atomic():
                resource = form.cleaned_data["selected_resource"]
                if resource is None:
                    resource = Resource.objects.create(
                        name=obj.resource_title,
                        name_disambiguator=obj.resource_name_disambiguator,
                        media_type=media_type_for_file(
                            form.cleaned_data["pending_resource_file"].file.name
                        ),
                        requester_username=obj.owner.username,
                        physical_copy_exists=True,
                        imdb_id=form.cleaned_data["resolved_new_resource_imdb_id"],
                        violence_or_blood_and_gore=obj.violence_or_blood_and_gore,
                        nudity_or_sexual_content=obj.nudity_or_sexual_content,
                        profanity_or_vulgarity=obj.profanity_or_vulgarity,
                        self_harm_or_suicide=obj.self_harm_or_suicide,
                        drug_use=obj.drug_use,
                        checked_out_from_hbll=obj.checked_out_from_hbll,
                        checked_out_from_other_byu_library=(
                            obj.checked_out_from_other_byu_library
                        ),
                        byu_call_number=obj.byu_call_number,
                    )

                resource_file = form.cleaned_data["selected_resource_file"]
                if resource_file is None:
                    resource_file = form.cleaned_data["pending_resource_file"]
                    resource_file.resource = resource
                    resource_file.full_clean()
                    resource_file.save()

                ResourceAccess.objects.get_or_create(user=obj.owner, resource=resource)
                obj.generated_resource = resource
                obj.save(update_fields=["generated_resource"])
                obj.record_review(ResourceIntakeRequest.Status.APPROVED)
        except (IntegrityError, ValidationError) as error:
            request.intake_approval_error = str(error)
            return

        request.intake_approval_result = (resource, resource_file)

    def response_change(self, request, obj):
        if "_approve_request" not in request.POST:
            return super().response_change(request, obj)

        approval_error = getattr(request, "intake_approval_error", None)
        if approval_error:
            messages.error(
                request,
                f"The request could not be approved: {approval_error}",
            )
        else:
            resource, resource_file = request.intake_approval_result
            messages.success(
                request,
                f'Approved the request using Resource "{resource.name}" and '
                f'ResourceFile "{resource_file.version or os.path.basename(resource_file.file.name)}". '
                "Access was granted to "
                f"{obj.owner}.",
            )
        return HttpResponseRedirect(
            reverse("admin:core_resourceintakerequest_change", args=(obj.pk,))
        )


@admin.register(Playlist)
class PlaylistAdmin(AutocompleteTargetAdmin):
    label_related = ("owner",)
    list_display = ("name", "owner", "published", "archived", "is_ic", "created_at")
    list_filter = ("published", "archived", "is_ic", "created_at")
    search_fields = ("name", "owner__netid", "owner__username", "owner__last_name")
    autocomplete_fields = ("owner", "courses")


@admin.register(ResourceFile)
class ResourceFileAdmin(CaseInsensitiveSortAdmin, AutocompleteTargetAdmin):
    label_related = ("resource",)
    list_display = (
        "file",
        "resource",
        "version",
        "full_video",
        "is_projection_file",
        "created_at",
    )
    list_filter = ("full_video", "is_projection_file", "created_at")
    search_fields = ("file", "version", "resource__name")
    autocomplete_fields = ("resource",)
    formfield_overrides = {models.FileField: {"widget": FileNameWidget}}
    readonly_fields = (
        # Masters and their SD files come only from the IC media pipeline
        # (/ic/manage/), which probes and transcodes them.
        "is_projection_file",
        "derived_from",
        "checksum",
        "checksum_at",
        "size_bytes",
        "probe",
        "master_released_at",
    )


@admin.register(Content)
class ContentAdmin(CaseInsensitiveSortAdmin, AutocompleteTargetAdmin):
    label_related = ("playlist",)
    form = ContentAdminForm
    list_select_related = ("playlist__owner", "resource")
    list_display = (
        "title",
        "extended_display_name",
        "playlist",
        "resource",
        "published",
        "views",
        "created_at",
    )
    list_filter = (
        "published",
        "allow_definitions",
        "allow_captions",
        "allow_fast_playback",
        "created_at",
    )
    readonly_fields = ("views",)
    search_fields = (
        "title",
        "description",
        "playlist__name",
        "resource__name",
        "resource__name_disambiguator",
        "resource__imdb_id",
    )
    # resource_file stays a dropdown because get_form narrows its choices.
    autocomplete_fields = (
        "playlist",
        "resource",
        "overlay",
        "default_subtitle_track",
        "subtitle_tracks",
    )

    def get_form(self, request, obj=None, **kwargs):
        """Dynamically filters the 'resource_file' field's queryset.

        If editing an existing Content object, it shows only the files whose
        resource the content's playlist owner can access.
        If adding a new Content object, the playlist isn't known yet, so it
        shows every file except projection masters.
        """
        form = super().get_form(request, obj, **kwargs)
        files = ResourceFile.objects.filter(is_projection_file=False).select_related(
            "resource"
        )
        if obj:
            files = files.filter(resource__in=obj.playlist.owner.accessible_resources())
        form.base_fields["resource_file"].queryset = files

        return form

    def save_related(self, request, form, formsets, change):
        # The player only shows attached tracks, so a default that isn't also
        # attached would never play.
        super().save_related(request, form, formsets, change)
        content = form.instance
        if content.default_subtitle_track_id:
            content.subtitle_tracks.add(content.default_subtitle_track_id)


@admin.register(Course)
class CourseAdmin(AutocompleteTargetAdmin):
    list_display = ("dept", "catalog_number", "section_number", "created_at")
    list_filter = ("dept", "created_at")
    search_fields = ("dept", "catalog_number", "section_number")


@admin.register(Language)
class LanguageAdmin(VersionAdmin):
    list_display = ("language", "created_at")
    search_fields = ("language",)


class AnnotationAdmin(AutocompleteTargetAdmin):
    list_select_related = (
        "track__overlay__owner",
        "track__overlay__resource",
    )
    list_display = ("name", "track__overlay", "track", "created_at")
    list_filter = ("created_at",)
    search_fields = ("name", "track__overlay__resource__name")
    autocomplete_fields = ("track", "prev", "next")


@admin.register(CommentAnnotation)
class CommentAnnotationAdmin(AnnotationAdmin):
    pass


@admin.register(SkipAnnotation)
class SkipAnnotationAdmin(AnnotationAdmin):
    pass


@admin.register(MuteAnnotation)
class MuteAnnotationAdmin(AnnotationAdmin):
    pass


@admin.register(BlankAnnotation)
class BlankAnnotationAdmin(AnnotationAdmin):
    pass


@admin.register(PauseAnnotation)
class PauseAnnotationAdmin(AnnotationAdmin):
    pass


@admin.register(BlurAnnotation)
class BlurAnnotationAdmin(AnnotationAdmin):
    pass


@admin.register(BlurAnchorPoint)
class BlurAnchorPointAdmin(VersionAdmin):
    list_display = (
        "blur_annotation",
        "time",
        "x",
        "y",
        "width",
        "height",
    )
    search_fields = (
        "blur_annotation__name",
        "blur_annotation__track__overlay__name",
        "blur_annotation__track__overlay__resource__name",
    )
    autocomplete_fields = ("blur_annotation",)


@admin.register(Clip)
class ClipAdmin(AnnotationAdmin):
    pass


@admin.register(Subtitle)
class SubtitleAdmin(AutocompleteTargetAdmin):
    label_related = ("language", "resource", "owner")
    form = SubtitleAdminForm

    list_display = ("name", "language", "owner_label", "resource", "created_at")
    list_filter = ("language", "created_at")
    search_fields = (
        "name",
        "owner__netid",
        "owner__last_name",
        "resource__name",
        "language__language",
    )
    autocomplete_fields = ("resource", "owner")


@admin.register(ResourceAccess)
class ResourceAccessAdmin(VersionAdmin):
    list_display = ("user", "resource", "last_verified", "created_at")
    list_filter = ("last_verified", "created_at")
    search_fields = ("user__netid", "user__username", "resource__name")
    autocomplete_fields = ("user", "resource")


@admin.register(ResourceAccessRequest)
class ResourceAccessRequestAdmin(LabAssistantReviewAdmin):
    list_display = (
        "user",
        "resource",
        "status",
        "acknowledged_compliance",
        "acknowledged_fair_use_limitation",
        "created_at",
    )
    list_filter = ("status", "created_at")
    actions = ("approve_selected", "deny_selected")
    requester_fields = ("user", "resource")
    search_fields = ("user__netid", "user__username", "resource__name")
    autocomplete_fields = ("user", "resource")

    @admin.action(description="Approve selected pending requests")
    def approve_selected(self, request, queryset):
        pending = queryset.filter(status=ResourceAccessRequest.Status.PENDING)
        for access_request in pending:
            access_request.approve()
        self.message_user(request, f"Approved {len(pending)} request(s).")

    @admin.action(description="Deny selected pending requests")
    def deny_selected(self, request, queryset):
        pending = queryset.filter(status=ResourceAccessRequest.Status.PENDING)
        for access_request in pending:
            access_request.deny()
        self.message_user(
            request,
            f"Denied {len(pending)} request(s). To tell the instructor why, deny "
            "from the Resource Requests page instead.",
        )


@admin.register(PlaylistUserAccess)
class PlaylistUserAccessAdmin(VersionAdmin):
    list_display = ("user", "playlist", "playlist_role", "yearterm", "created_at")
    list_filter = ("playlist_role", "yearterm", "created_at")
    search_fields = ("user__netid", "user__username", "playlist__name")
    autocomplete_fields = ("user", "playlist")


@admin.register(ResourceFileKey)
class ResourceFileKeyAdmin(VersionAdmin):
    list_display = ("user", "resource_file", "created_at")
    list_filter = ("created_at",)
    search_fields = ("user__netid", "user__username", "resource_file__resource__name")
    autocomplete_fields = ("user", "resource_file")


@admin.register(Overlay)
class OverlayAdmin(AutocompleteTargetAdmin):
    label_related = ("owner", "resource")
    list_select_related = ("owner", "resource")
    list_display = ("name", "owner_label", "resource", "created_at")
    list_filter = ("created_at",)
    search_fields = ("name", "owner__netid", "owner__username", "resource__name")
    autocomplete_fields = ("resource", "owner")


@admin.register(Track)
class TrackAdmin(AutocompleteTargetAdmin):
    label_related = ("overlay",)
    list_select_related = ("overlay__resource", "overlay__owner")
    list_display = (
        "overlay__resource__name",
        "overlay__name",
        "name",
        "overlay__owner__netid",
        "overlay__owner__username",
    )
    search_fields = (
        "overlay__name",
        "overlay__owner__netid",
        "overlay__owner__username",
        "overlay__resource__name",
    )
    autocomplete_fields = ("overlay",)


@admin.register(UserCourses)
class UserCourses(VersionAdmin):
    list_display = ("user", "course", "course__yearterm")
    search_fields = ("user__netid", "course__dept", "course__yearterm")
    autocomplete_fields = ("user", "course")


@admin.register(YearTerm)
class YearTermAdmin(VersionAdmin):
    list_display = (
        "yearterm",
        "start_date_time",
        "end_date_time",
        "currently_active",
        "updated_at",
    )
    search_fields = ("yearterm",)
    ordering = ("-start_date_time",)

    @admin.display(boolean=True, description="Active (incl. grace period)")
    def currently_active(self, obj):
        return obj.is_active()


@admin.register(AuthToken)
class AuthTokenAdmin(admin.ModelAdmin):
    """Read-only view of the BYU API bearer tokens.

    The token itself is a live credential, so only its last four characters are
    shown and it can never be typed in or edited: `core.api.Api` issues and
    rotates tokens on its own, and a hand-entered value would silently break
    every API call until it expired. This is deliberately not a VersionAdmin,
    which would keep a copy of the secret in the revision history. Deletion is
    still allowed, since discarding a token is how an admin forces a refresh.
    """

    list_display = ("masked_token", "created_at")
    fields = ("masked_token", "created_at")
    readonly_fields = ("masked_token", "created_at")

    @admin.display(description="Token")
    def masked_token(self, obj):
        if not obj.token:
            return "—"
        return f"…{obj.token[-4:]}"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

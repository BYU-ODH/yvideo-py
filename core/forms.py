import logging
import re

from django import forms
from django.conf import settings
from django.contrib.admin.widgets import AdminFileWidget
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.functional import cached_property
import requests

from .api import Api
from .intake_approval import intake_conflicts
from .model_utils import apply_byu_records
from .models import ONE_BYU_OWNER_MESSAGE
from .models import YEARTERM_VALIDATOR
from .models import Clip
from .models import Content
from .models import Course
from .models import Language
from .models import Playlist
from .models import PlaylistRole
from .models import PlaylistUserAccess
from .models import ResourceAccessRequest
from .models import ResourceIntakeRequest
from .models import Subtitle
from .models import User
from .models import earliest_date_needed
from .subtitle_uploads import build_subtitle_file_from_upload
from .utils import hms2seconds

logger = logging.getLogger(__name__)

BYU_ID_PATTERN = re.compile(r"^\d{9}$")
NETID_PATTERN = re.compile(r"^(?=.*[A-Za-z])[A-Za-z0-9]{2,8}$")

# A missing or blank BYU API setting fails as one of these rather than as a network error.
# secret_settings.py is gitignored, so a deployment whose copy predates a key added to
# secret_settings_template.py raises AttributeError on first use, and the template's own
# empty-string URLs make requests raise MissingSchema.
MISCONFIGURATION_ERRORS = (
    AttributeError,
    requests.exceptions.MissingSchema,
    requests.exceptions.InvalidSchema,
    requests.exceptions.InvalidURL,
)

MISCONFIGURED_DIRECTORY_MESSAGE = (
    "Y-Video isn't set up to reach BYU's directory. That's a server configuration "
    "problem rather than something retrying will fix -- ask an administrator to check "
    "the BYU API settings."
)


def directory_lookup_error(exception, transient_message):
    """The ValidationError to show for a failed BYU API call.

    Misconfiguration is not an outage, and the two need different messages: telling
    someone to "try again in a moment" when a setting is missing sends them into a loop
    that cannot end. That is not hypothetical -- API_NET_ID_IAM_URL was added to
    secret_settings_template.py well after the deployments that use it, and every install
    that missed it reported the omission as a temporary BYU problem.
    """
    if isinstance(exception, MISCONFIGURATION_ERRORS):
        return ValidationError(MISCONFIGURED_DIRECTORY_MESSAGE)
    return ValidationError(transient_message)


class PlaylistForm(forms.ModelForm):
    name = forms.CharField(
        widget=forms.TextInput(attrs={"placeholder": "Playlist Name"})
    )

    def clean_name(self):
        name = self.cleaned_data["name"]

        if Playlist.objects.filter(owner=self.initial.get("user"), name=name).exists():
            raise ValidationError("You already have a playlist with this name.")

        return name

    class Meta:
        model = Playlist
        fields = ("name",)


class PlaylistSettingsForm(forms.ModelForm):
    class Meta:
        model = Playlist
        # is_ic is shown to, and applied for, IC editors only.
        fields = ["published", "archived", "is_ic"]


class _UppercaseCharField(forms.CharField):
    def to_python(self, value):
        return super().to_python(value).upper()


class AssignCoursesForm(forms.Form):
    yearterm = forms.RegexField(
        regex=r"^[0-9]{4}[1345]$",
        widget=forms.HiddenInput,
        error_messages={"invalid": "Select a valid semester."},
    )
    dept = Course._meta.get_field("dept").formfield(
        form_class=_UppercaseCharField,
        label="Department",
        widget=forms.TextInput(attrs={"autofocus": True}),
        validators=Course._meta.get_field("dept").validators,
    )
    catalog_number = Course._meta.get_field("catalog_number").formfield(
        form_class=_UppercaseCharField,
        validators=Course._meta.get_field("catalog_number").validators,
    )
    sections = forms.CharField(
        label="Sections",
        help_text="Separate section numbers with commas, e.g. 001, 002, ...",
    )

    def clean_sections(self):
        section_field = Course._meta.get_field("section_number")
        sections = []
        for value in self.cleaned_data["sections"].split(","):
            section = value.strip()
            if not section:
                continue
            if not re.fullmatch(r"[0-9]{1,3}", section):
                raise ValidationError(
                    "Enter section numbers of 1 to 3 digits, separated by commas."
                )
            section = section_field.clean(section.zfill(3), None)
            if section not in sections:
                sections.append(section)
        if not sections:
            raise ValidationError("Enter at least one section number.")
        return sections

    @transaction.atomic
    def save(self, *, playlist):
        """Add one course per section without removing existing assignments."""
        if not self.is_valid():
            raise ValueError("Cannot save an invalid course assignment form.")
        courses = []
        for section in self.cleaned_data["sections"]:
            course, _ = Course.objects.get_or_create(
                dept=self.cleaned_data["dept"],
                catalog_number=self.cleaned_data["catalog_number"],
                section_number=section,
                yearterm=self.cleaned_data["yearterm"],
            )
            courses.append(course)
        playlist.courses.add(*courses)
        return courses


class AssignMemberForm(forms.Form):
    yearterm = forms.CharField(
        widget=forms.HiddenInput,
        validators=[YEARTERM_VALIDATOR],
        error_messages={"invalid_yearterm": "Select a valid semester."},
    )
    search = forms.CharField(
        label="Name or netid",
        required=False,
        widget=forms.TextInput(attrs={"type": "search", "autocomplete": "off"}),
    )
    user_id = forms.ModelChoiceField(
        label="Person",
        queryset=User.objects.all(),
        widget=forms.HiddenInput,
        error_messages={
            "required": "Select a person from the search results.",
            "invalid_choice": "Select a valid person from the search results.",
        },
    )

    def __init__(self, *args, playlist, allow_reassignment=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.playlist = playlist
        self.allow_reassignment = allow_reassignment
        if allow_reassignment:
            del self.fields["yearterm"]

    def clean_user_id(self):
        user = self.cleaned_data["user_id"]
        if user.pk == self.playlist.owner_id:
            raise ValidationError("This person already owns the playlist.")
        return user

    def clean(self):
        cleaned_data = super().clean()
        user = cleaned_data.get("user_id")
        if self.allow_reassignment or user is None:
            return cleaned_data
        accesses = PlaylistUserAccess.objects.filter(user=user, playlist=self.playlist)
        if accesses.filter(playlist_role=PlaylistRole.COLLABORATOR).exists():
            self.add_error("user_id", "This person is a collaborator on this playlist.")
        elif accesses.filter(yearterm=cleaned_data.get("yearterm")).exists():
            self.add_error(
                "user_id",
                "This person is already assigned to this playlist for this semester.",
            )
        return cleaned_data


class EditAssignedCoursesForm(AssignCoursesForm):
    original_dept = forms.CharField(max_length=5, widget=forms.HiddenInput)
    original_catalog_number = forms.CharField(max_length=4, widget=forms.HiddenInput)


class UpdateContentForm(forms.ModelForm):
    confirm_guidelines = forms.BooleanField(label="guidelines", required=True)

    class Meta:
        model = Content
        fields = [
            "id",
            "title",
            "description",
            "allow_translations",
            "allow_captions",
            "allow_fast_playback",
            "clips_only",
            "published",
        ]

    id = forms.CharField(widget=forms.HiddenInput)


class ClipForm(forms.ModelForm):
    class Meta:
        model = Clip
        fields = ["name", "start_time", "end_time"]

    def clean(self):
        cleaned_data = super().clean()
        start_time = cleaned_data.get("start_time")
        end_time = cleaned_data.get("end_time")

        if start_time and end_time:
            start_seconds = hms2seconds(start_time)
            end_seconds = hms2seconds(end_time)

            if start_seconds >= end_seconds:
                raise forms.ValidationError("End time must be after start time.")

        return cleaned_data


class FileNameWidget(AdminFileWidget):
    """Shows a stored file's name without a link: uploads have no public URL (#531)."""

    template_name = "admin/widgets/file_name_input.html"


class UserAdminForm(forms.ModelForm):
    def clean_privilege_level_override_expires_at(self):
        expires_at = self.cleaned_data["privilege_level_override_expires_at"]
        # Only a newly entered date is checked, so an admin can still edit other
        # fields of someone whose override has already lapsed.
        if (
            "privilege_level_override_expires_at" in self.changed_data
            and expires_at is not None
            and expires_at <= timezone.now()
        ):
            raise ValidationError("Choose a date in the future.")
        return expires_at


class ContentAdminForm(forms.ModelForm):
    class Meta:
        model = Content
        fields = "__all__"
        labels = {"url": "YouTube URL"}

    def clean(self):
        # Content.clean() checks the other resource-bound fields, but it runs before
        # many-to-many fields are saved, so it can't see the chosen subtitle tracks.
        cleaned_data = super().clean()
        resource_file = cleaned_data.get("resource_file")
        resource = (
            resource_file.resource if resource_file else cleaned_data.get("resource")
        )
        tracks = cleaned_data.get("subtitle_tracks") or []
        if any(
            resource is None or track.resource_id != resource.pk for track in tracks
        ):
            self.add_error(
                "subtitle_tracks",
                "Subtitle tracks must belong to this content's resource.",
            )
        return cleaned_data


class SubtitleAdminForm(forms.ModelForm):
    subtitles_file = forms.FileField(allow_empty_file=True, widget=FileNameWidget)
    subtitles_temp_file = forms.FileField(required=False, allow_empty_file=True)

    class Meta:
        model = Subtitle
        fields = "__all__"

    def _clean_subtitle_upload(self, field_name):
        upload = self.cleaned_data.get(field_name)
        if self.add_prefix(field_name) not in self.files:
            return upload
        return build_subtitle_file_from_upload(upload)

    def clean_subtitles_file(self):
        return self._clean_subtitle_upload("subtitles_file")

    def clean_subtitles_temp_file(self):
        return self._clean_subtitle_upload("subtitles_temp_file")


class SubtitleUpdateForm(forms.Form):
    duplicate_name_error = (
        "A subtitle track with this name, language, and owner already exists "
        "for this resource. Choose a different name."
    )

    name = forms.CharField(label="Subtitle track name", max_length=255, strip=True)
    language = forms.ModelChoiceField(queryset=Language.objects.all())
    subtitles_file = forms.FileField(
        label="Subtitle file (optional)",
        required=False,
        allow_empty_file=True,
        widget=forms.FileInput(attrs={"accept": ".vtt,.srt"}),
        help_text="Upload a .vtt or .srt file up to 5 MiB.",
    )

    def __init__(self, *args, subtitle, **kwargs):
        kwargs.setdefault("auto_id", "subtitle-track-edit-%s")
        super().__init__(*args, **kwargs)
        self.subtitle = subtitle

    def clean_subtitles_file(self):
        upload = self.cleaned_data.get("subtitles_file")
        if upload is None:
            return None
        return build_subtitle_file_from_upload(upload)

    def clean(self):
        cleaned_data = super().clean()
        name = cleaned_data.get("name")
        language = cleaned_data.get("language")
        if name and language:
            duplicates = Subtitle.objects.filter(
                resource_id=self.subtitle.resource_id,
                owner_id=self.subtitle.owner_id,
                language=language,
                name=name,
            ).exclude(pk=self.subtitle.pk)
            if duplicates.exists():
                self.add_error("name", self.duplicate_name_error)
        return cleaned_data


class SubtitleCreateForm(SubtitleUpdateForm):
    def __init__(self, *args, resource=None, owner=None, **kwargs):
        kwargs.setdefault("auto_id", "subtitle-track-create-%s")
        super().__init__(
            *args, subtitle=Subtitle(resource=resource, owner=owner), **kwargs
        )

    def clean(self):
        for field_name in ("name", "language"):
            key = self.add_prefix(field_name)
            if key in self.data and not isinstance(self.data.get(key), str):
                self.add_error(field_name, f"'{field_name}' must be a string.")
        return super().clean()


class SubtitleImportForm(SubtitleCreateForm):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("auto_id", "subtitle-track-import-%s")
        super().__init__(*args, **kwargs)
        self.fields["subtitles_file"].required = True
        self.fields["subtitles_file"].label = "Subtitle file"


class _SubtitleCopySourceChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f"{obj.name} ({obj.language.bcp47}) — {obj.owner_label()}"


class SubtitleCopyForm(forms.Form):
    duplicate_name_error = SubtitleUpdateForm.duplicate_name_error

    source_id = _SubtitleCopySourceChoiceField(
        label="Track to copy",
        queryset=Subtitle.objects.none(),
        empty_label="Select a subtitle track",
    )
    name = forms.CharField(label="New subtitle track name", max_length=255, strip=True)

    def __init__(self, *args, user, owner, resource=None, source=None, **kwargs):
        """`user` makes the copy and must be able to read the source; `owner` gets the copy."""
        kwargs.setdefault("auto_id", "subtitle-track-copy-%s")
        super().__init__(*args, **kwargs)
        self.user = user
        self.owner = owner
        if resource is None and source is not None:
            resource = source.resource
        if resource is not None:
            self.fields["source_id"].queryset = (
                Subtitle.objects.using(resource._state.db)
                .filter(resource=resource)
                .select_related("language", "resource", "owner")
            )
        if source is not None:
            self.initial["source_id"] = source.pk
            if self.is_bound:
                self.data = self.data.copy()
                self.data[self.add_prefix("source_id")] = source.pk

    def clean_source_id(self):
        source = self.cleaned_data["source_id"]
        if not source.can_be_read_by(self.user):
            raise ValidationError(
                "Select a subtitle track you have permission to read."
            )
        return source

    def clean(self):
        cleaned_data = super().clean()
        source = cleaned_data.get("source_id")
        name = cleaned_data.get("name")
        if source is not None and name:
            duplicates = Subtitle.objects.using(source._state.db).filter(
                resource_id=source.resource_id,
                owner=self.owner,
                language_id=source.language_id,
                name=name,
            )
            if duplicates.exists():
                self.add_error("name", self.duplicate_name_error)
        return cleaned_data


class LegalComplianceForm(forms.Form):
    acknowledged_compliance = forms.BooleanField(required=True)
    acknowledged_fair_use_limitation = forms.BooleanField(required=True)


class LanguageRowsWidget(forms.SelectMultiple):
    """One dropdown per chosen language, any of which may be left blank."""

    def value_from_datadict(self, data, files, name):
        return [
            value for value in super().value_from_datadict(data, files, name) if value
        ]


FILE_REQUEST_FIELDS = (
    "audio_language",
    "audio_language_other",
    "subtitle_language",
    "subtitle_language_other",
    "subtitle_track_languages",
    "subtitle_track_languages_other",
    "date_needed",
    "special_requests",
)
FILE_REQUEST_WIDGETS = {
    "date_needed": forms.DateInput(attrs={"type": "date"}),
    "subtitle_track_languages": LanguageRowsWidget,
    "special_requests": forms.Textarea(
        attrs={
            "rows": 3,
            "placeholder": (
                "e.g. only disc 2 of the box set is needed, or "
                "when and how you will drop off the media"
            ),
        }
    ),
}


class FileRequestForm(LegalComplianceForm, forms.ModelForm):
    """What an instructor needs from a new file. Subclasses say which resource."""

    OTHER_LANGUAGE = "other"
    LANGUAGE_FIELDS = ("audio_language", "subtitle_language")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.languages = [
            (str(language.pk), str(language)) for language in Language.objects.all()
        ]
        choices = [
            ("", "---------"),
            *self.languages,
            (self.OTHER_LANGUAGE, "Other"),
        ]
        for name in self.LANGUAGE_FIELDS:
            self.fields[name] = forms.ChoiceField(
                choices=choices, required=self.fields[name].required
            )
        # Staff may leave it blank for silent media, but requesters must choose one.
        self.fields["audio_language"].required = True
        # The browser compares against min before submitting.
        self.fields["date_needed"].widget.attrs["min"] = (
            earliest_date_needed().isoformat()
        )
        self.fields["subtitle_language"].widget.attrs["aria-describedby"] = (
            self["subtitle_language"].auto_id + "-help"
        )

    @property
    def min_days(self):
        return settings.FILE_REQUEST_MIN_DAYS

    def clean_date_needed(self):
        date_needed = self.cleaned_data["date_needed"]
        if date_needed < earliest_date_needed():
            raise ValidationError(
                f"Choose {date_format(earliest_date_needed())} or later."
            )
        return date_needed

    @property
    def subtitle_track_rows(self):
        """The language chosen in each dropdown, with at least one dropdown."""
        chosen = self["subtitle_track_languages"].value() or [""]
        return [str(value) for value in chosen]

    def clean(self):
        cleaned_data = super().clean()
        for name in self.LANGUAGE_FIELDS:
            value = cleaned_data.get(name)
            other_name = f"{name}_other"
            if value == self.OTHER_LANGUAGE:
                cleaned_data[name] = None
                if not cleaned_data.get(other_name):
                    self.add_error(other_name, "Name the other language.")
            else:
                cleaned_data[name] = Language.objects.get(pk=value) if value else None
                # Text typed before switching away from "Other" is still posted.
                cleaned_data[other_name] = ""
        return cleaned_data


class ResourceAccessRequestForm(FileRequestForm):
    needs_new_file = forms.TypedChoiceField(
        choices=[("yes", "Yes"), ("no", "No")],
        coerce=lambda value: value == "yes",
        empty_value=False,
        required=False,
        widget=forms.RadioSelect,
        label="Do you need us to make a new file?",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial["needs_new_file"] = "yes"

    def clean(self):
        cleaned_data = super().clean()
        if not cleaned_data.get("needs_new_file"):
            for name in FILE_REQUEST_FIELDS:
                self.errors.pop(name, None)
                cleaned_data.pop(name, None)
        return cleaned_data

    class Meta:
        model = ResourceAccessRequest
        fields = [
            "needs_new_file",
            *FILE_REQUEST_FIELDS,
            "acknowledged_compliance",
            "acknowledged_fair_use_limitation",
        ]
        widgets = FILE_REQUEST_WIDGETS


class ResourceIntakeRequestForm(FileRequestForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, message_id in {
            "resource_title": "title-conflict-message",
            "resource_name_disambiguator": "title-conflict-message",
            "imdb_link": "imdb-link-conflict-message",
        }.items():
            self.fields[name].widget.attrs["aria-describedby"] = message_id

    @cached_property
    def conflicts(self):
        return intake_conflicts(
            self["resource_title"].value() or "",
            self["resource_name_disambiguator"].value() or "",
            self["imdb_link"].value() or "",
        )

    def clean(self):
        cleaned_data = super().clean()
        # Staff look up library call numbers, but only the requester can name another
        # collection.
        if not cleaned_data.get("owned_by_byu_collection"):
            cleaned_data["byu_call_number"] = ""
        elif not cleaned_data.get("byu_call_number"):
            self.add_error("byu_call_number", "Name the BYU collection.")
        if cleaned_data.get("owned_by_byu_library") and cleaned_data.get(
            "owned_by_byu_collection"
        ):
            self.add_error("owned_by_byu_collection", ONE_BYU_OWNER_MESSAGE)
        for name, conflict in (
            ("resource_title", self.conflicts["title"]),
            ("imdb_link", self.conflicts["imdb_link"]),
        ):
            if conflict["invalid"]:
                self.add_error(name, conflict["message"])
        return cleaned_data

    class Meta:
        model = ResourceIntakeRequest
        exclude = [
            "owner",
            "generated_resource",
            "status",
            "reviewed_at",
            "denial_reason",
            "approval_draft",
        ]
        widgets = FILE_REQUEST_WIDGETS


class AddUserLookupForm(forms.Form):
    identifier = forms.CharField(
        label="BYU ID or NetID",
        help_text=(
            "Enter a 9-digit BYU ID or a NetID — their name, NetID/BYU ID, and "
            "permissions will be filled in automatically from BYU's directory. "
            "A NetID can only create a new user if they have a BYU student "
            "record; otherwise, use their 9-digit BYU ID, or have them log in "
            "to Y-Video themselves."
        ),
        widget=forms.TextInput(attrs={"autofocus": True}),
    )

    def clean_identifier(self):
        value = self.cleaned_data["identifier"].strip()
        if BYU_ID_PATTERN.match(value):
            self.resolved_user, self.created = self._resolve_byu_id(value)
        elif NETID_PATTERN.match(value):
            self.resolved_user, self.created = self._resolve_netid(value)
        else:
            raise ValidationError("Enter a 9-digit BYU ID or a valid NetID.")
        return value

    def _resolve_byu_id(self, byu_id):
        existing = User.objects.filter(username=byu_id).first()
        if existing:
            return existing, False

        from yvideo.odhOIDCAuthenticationBackend import OIDCUserAuth

        # The same check SSO login uses to create accounts.
        created_user = User(username=byu_id)
        try:
            adopted_user = OIDCUserAuth.adopt_imported_user(byu_id)
            if adopted_user is not None:
                return adopted_user, False
            enrollment_result = apply_byu_records(created_user)
        except Exception as exception:
            logger.exception(
                "Failed to create user from BYU API for byu_id=%s during an "
                "add-user lookup.",
                byu_id,
            )
            # The account is saved before enrollments are synced, so a failed
            # sync still leaves a usable account.
            if created_user.pk is not None:
                self.enrollment_warning = (
                    "Couldn't sync this user's course enrollments. Some courses "
                    "may be missing until they sign in."
                )
                return created_user, True
            raise directory_lookup_error(
                exception,
                "Couldn't reach BYU's directory to create this user. Try again "
                "in a moment.",
            )

        if enrollment_result is None:
            raise ValidationError(
                "BYU's directory has no record that qualifies this BYU ID for "
                "an account (not currently faculty or an active student). "
                "Double-check the number, or confirm eligibility "
                "with BYU IT."
            )

        if not (
            enrollment_result["is_current_sem_updated"]
            and enrollment_result["is_next_sem_updated"]
        ):
            self.enrollment_warning = enrollment_result["result_message"]

        return created_user, True

    def _resolve_netid(self, netid):
        existing = User.objects.filter(netid__iexact=netid).first()
        if existing:
            return existing, False

        try:
            # Api() itself talks to BYU -- it mints an auth token in its constructor --
            # so it has to be inside the try. Left outside, a blank API_AUTH_TOKEN_URL
            # escaped as a 500 instead of reaching the person as a message.
            student_summary = Api().get_student_summary(net_id=netid)
        except Exception as exception:
            logger.exception(
                "Failed to look up NetID %s via the student summary API during an "
                "add-user lookup.",
                netid,
            )
            raise directory_lookup_error(
                exception,
                "Couldn't reach BYU's directory to look up that NetID. Try "
                "again in a moment.",
            )

        if student_summary is None:
            raise ValidationError(
                "No BYU student record was found for that NetID. This person "
                "may need to log in to Y-Video themselves to create their "
                "account, or you can add them directly with their 9-digit "
                "BYU ID."
            )

        # A NetID with a student record may still belong to someone who is now
        # faculty/staff — let apply_byu_records (inside _resolve_byu_id) decide
        # their current role rather than assuming.
        return self._resolve_byu_id(student_summary["byu_id"])

import logging

from django.contrib import admin
from django.contrib import messages
from django.contrib.admin.views.main import ChangeList
from django.core.exceptions import FieldDoesNotExist
from django.core.exceptions import PermissionDenied
from django.db import models
from django.db.models.functions import Lower
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from reversion.admin import VersionAdmin

from .forms import AddUserLookupForm
from .forms import ContentAdminForm
from .forms import FileNameWidget
from .forms import SubtitleAdminForm
from .forms import UserAdminForm
from .intake_approval import resource_file_matches_request
from .intake_approval import resource_match_candidates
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
from .utils import title_sort

logger = logging.getLogger(__name__)


def _admin_site_has_permission(request):
    # Lab assistants are not superusers, but they review resource requests here.
    # LabAssistantReviewAdmin limits what they can see.
    user = request.user
    return user.is_active and (user.is_superuser or user.is_lab_assistant)


admin.site.has_permission = _admin_site_has_permission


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
        "group_names",
        "date_joined",
    )
    list_filter = (
        "groups",
        "privilege_level",
        "privilege_level_override",
        "is_superuser",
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


FILE_REQUEST_FIELDSET = (
    "New file",
    {
        "description": "The file to make from the physical copy, and its subtitles.",
        "fields": (
            ("audio_language", "audio_language_other"),
            ("subtitle_language", "subtitle_language_other"),
            "subtitle_track_languages",
            "subtitle_track_languages_other",
            "date_needed",
            "special_requests",
        ),
    },
)
REVIEW_FIELDSETS = (
    (
        "Legal compliance",
        {"fields": (("acknowledged_compliance", "acknowledged_fair_use_limitation"),)},
    ),
    ("Review", {"fields": ("status", "reviewed_at", "denial_reason")}),
)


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
    requester_fields = ("owner",)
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
        "owned_by_byu_library",
        "owned_by_byu_collection",
    )
    search_fields = ("resource_title", "owner__username", "owner__netid")
    autocomplete_fields = ("owner",)

    class Media:
        js = ("js/admin_call_number.js",)

    filter_horizontal = ("subtitle_track_languages",)
    fieldsets = (
        (None, {"fields": ("owner",)}),
        (
            "Resource",
            {
                "description": "The work itself, such as a film or album.",
                "fields": (
                    "resource_title",
                    "resource_name_disambiguator",
                    "imdb_link",
                    (
                        "violence_or_blood_and_gore",
                        "nudity_or_sexual_content",
                    ),
                    (
                        "profanity_or_vulgarity",
                        "self_harm_or_suicide",
                        "drug_use",
                    ),
                    (
                        "owned_by_byu_library",
                        "owned_by_byu_collection",
                    ),
                    "byu_call_number",
                ),
            },
        ),
        FILE_REQUEST_FIELDSET,
        *REVIEW_FIELDSETS,
    )

    @admin.display(description="Existing matches")
    def existing_matches_summary(self, obj):
        candidates = resource_match_candidates(obj)
        if not candidates:
            return "None"
        matching_file_count = sum(
            any(
                resource_file_matches_request(resource_file, obj)
                for resource_file in candidate["resource"]
                .resource_files.filter(is_projection_file=False)
                .select_related("audio_language", "burned_in_subtitles_language")
            )
            for candidate in candidates
        )
        return (
            f"{len(candidates)} candidate(s), {matching_file_count} with matching files"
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
        "allow_translations",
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
        "needs_new_file",
        "status",
        "acknowledged_compliance",
        "acknowledged_fair_use_limitation",
        "created_at",
    )
    list_filter = ("status", "needs_new_file", "created_at")
    actions = ("approve_selected", "deny_selected")
    requester_fields = ("user", "resource")
    search_fields = ("user__netid", "user__username", "resource__name")
    autocomplete_fields = ("user", "resource")
    filter_horizontal = ("subtitle_track_languages",)
    fieldsets = (
        (None, {"fields": ("user", "resource", "needs_new_file")}),
        FILE_REQUEST_FIELDSET,
        *REVIEW_FIELDSETS,
    )

    def _pending_without_file(self, request, queryset):
        """Leave out requests for a new file, which need an upload or a reason."""
        pending = queryset.filter(status=ResourceAccessRequest.Status.PENDING)
        if skipped := pending.filter(needs_new_file=True).count():
            self.message_user(
                request,
                f"Skipped {skipped} request(s) for a new file. Use the Resource "
                "Requests page to upload the file or give a reason for declining it.",
                messages.WARNING,
            )
        return list(pending.filter(needs_new_file=False))

    @admin.action(description="Approve selected pending requests for access")
    def approve_selected(self, request, queryset):
        pending = self._pending_without_file(request, queryset)
        for access_request in pending:
            access_request.approve_access()
        self.message_user(request, f"Approved {len(pending)} request(s).")

    @admin.action(description="Deny selected pending requests for access")
    def deny_selected(self, request, queryset):
        pending = self._pending_without_file(request, queryset)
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

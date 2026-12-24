from collections import defaultdict
from datetime import timedelta
from functools import wraps
import json
import logging
import mimetypes
import os
from pathlib import Path
import re
from urllib.parse import quote

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_not_required
from django.contrib.auth.views import redirect_to_login
from django.contrib.messages.storage.base import Message
from django.db import IntegrityError
from django.db import transaction
from django.db.models import Count
from django.db.models import Prefetch
from django.db.models import ProtectedError
from django.db.models import Q
from django.db.models.functions import Lower
from django.http import Http404
from django.http import HttpResponse
from django.http import HttpResponseBadRequest
from django.http import HttpResponseRedirect
from django.http import HttpResponseServerError
from django.http import JsonResponse
from django.http import StreamingHttpResponse
from django.shortcuts import get_object_or_404
from django.shortcuts import redirect
from django.shortcuts import render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.views.decorators.http import require_GET
from django.views.decorators.http import require_http_methods
from django.views.decorators.http import require_POST
import requests
import reversion

from . import translation
from . import user_guide as guide
from .forms import AssignCoursesForm
from .forms import AssignMemberForm
from .forms import EditAssignedCoursesForm
from .forms import PlaylistSettingsForm
from .forms import ResourceAccessRequestForm
from .forms import ResourceIntakeRequestForm
from .intake_approval import FileApprovalForm
from .intake_approval import ResourceIntakeApprovalForm
from .intake_approval import intake_conflicts
from .middleware import keep_form_on_back
from .models import THUMBNAIL_COLORS
from .models import THUMBNAIL_TEXT_COLORS
from .models import YOUTUBE_RESOURCE_ID_PREFIX
from .models import Content
from .models import Playlist
from .models import PlaylistRole
from .models import PlaylistUserAccess
from .models import RequestAlreadyProcessed
from .models import Resource
from .models import ResourceAccessRequest
from .models import ResourceFile
from .models import ResourceFileKey
from .models import ResourceIntakeRequest
from .models import Subtitle
from .models import Thumbnail
from .models import User
from .models import UserCourses
from .models import active_yearterm_objects
from .models import active_yearterms
from .permissions import NO_ACCESS_PAGE_MESSAGE
from .permissions import content_read_required
from .permissions import content_write_required
from .permissions import deny
from .permissions import forbidden
from .permissions import instructor_required
from .permissions import lab_assistant_required
from .permissions import playlist_admin_required
from .permissions import playlist_read_required
from .permissions import playlist_write_required
from .utils import display_yearterm
from .utils import estimate_current_yearterm
from .utils import normalize_whitespace
from .utils import title_sort
from .youtube_utils import get_or_create_youtube_resource
from .youtube_utils import parse_youtube_video_id
from .youtube_utils import youtube_video_id_for_content

logger = logging.getLogger(__name__)

THUMBNAIL_HEX_COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}")
THUMBNAIL_MAX_IMAGE_BYTES = 2 * 1024 * 1024
THUMBNAIL_MAX_TEXT_LENGTH = 100
# Every JPEG file starts with these bytes. The editor always uploads JPEGs, so
# anything else is not from our client.
JPEG_FILE_SIGNATURE = b"\xff\xd8\xff"


def spoof_permission_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not getattr(request, "can_spoof", False):
            return redirect_to_login(
                request.get_full_path(), reverse("oidc_authentication_init")
            )
        return view_func(request, *args, **kwargs)

    return _wrapped


def _spoof_actor(request):
    """The real authenticated user, even if `request.user` has been swapped to a
    spoofed identity by SpoofUserMiddleware for this request."""
    return getattr(request, "original_user", request.user)


def prepare_playlists_for_display(playlists):
    """Tile data for each playlist, keyed by pk."""
    playlists = list(playlists)
    counts = dict(
        Content.objects.filter(playlist__in=playlists, published=True)
        .order_by()
        .values_list("playlist")
        .annotate(Count("pk"))
    )
    tiles = {}
    for playlist, thumbnail in zip(
        playlists, Thumbnail.for_items(playlists), strict=True
    ):
        count = counts.get(playlist.pk, 0)
        tiles[playlist.pk] = {
            "pk": playlist.pk,
            "name": playlist.name,
            "items_display": f"{count} published item{'' if count == 1 else 's'}",
            "thumbnail": thumbnail,
        }
    return tiles


def thumbnail_editor_response(url_name, item):
    """Tells the client which thumbnail editor to open for a newly created item."""
    return JsonResponse({"thumbnail_editor_url": reverse(url_name, args=[item.pk])})


def breadcrumb_trail(*crumbs):
    """(label, url) pairs for partials/breadcrumbs.html, under the Playlists root.

    The last crumb is the current page and renders unlinked, so its url is ignored.
    """
    return [
        {"label": label, "url": url}
        for label, url in (("Playlists", reverse("playlists")), *crumbs)
    ]


def content_parent_crumbs(content):
    return (
        (content.playlist.name, reverse("playlist_info", args=[content.playlist_id])),
    )


def content_details_trail(content, *crumbs):
    """Trail for pages an editor reaches from a content's Details page.

    Editors enter content through Details, so its preview and editor pages hang
    below it rather than Details hanging below the player (#467).
    """
    return breadcrumb_trail(
        *content_parent_crumbs(content),
        (
            f"{content.title} Details",
            reverse("display_content_info", args=[content.pk]),
        ),
        *crumbs,
    )


@login_not_required
@require_GET
def render_user_message(request):
    text = request.GET.get("message", "")
    if not text.strip():
        return HttpResponse(b"", content_type="text/html")

    level = request.GET.get("level", "info")
    levels = {
        "debug": messages.DEBUG,
        "info": messages.INFO,
        "success": messages.SUCCESS,
        "warning": messages.WARNING,
        "error": messages.ERROR,
    }
    if level not in levels:
        text = (
            "Invalid message level, could not create message "
            f"with level ({level}) and message ({text})"
        )
        level = "error"

    return render(
        request,
        "core/partials/user_message.html",
        {"message": Message(levels[level], text)},
    )


@require_GET
def index(request):
    return HttpResponseRedirect(reverse("playlists"))


@require_GET
def about(request):
    return render(
        request,
        "core/about.html",
        {"breadcrumbs": breadcrumb_trail(("About", None))},
    )


@require_GET
def whats_new(request):
    return render(
        request,
        "core/whats_new.html",
        {"breadcrumbs": breadcrumb_trail(("What's new?", None))},
    )


@require_GET
def user_guide(request, slug=""):
    page = guide.PAGES_BY_SLUG.get(slug)
    if page is None:
        raise Http404
    previous_page, next_page = guide.neighbors(page)
    if page.slug:
        crumbs = (("User Guide", reverse("user_guide")), (page.title, None))
    else:
        crumbs = (("User Guide", None),)
    return render(
        request,
        page.template,
        {
            "breadcrumbs": breadcrumb_trail(*crumbs),
            "guide_page": page,
            "guide_ancestors": guide.ancestors_of(page),
            "guide_nav": guide.nav_tree(page),
            "guide_children": guide.children_of(page.slug),
            "previous_page": previous_page,
            "next_page": next_page,
        },
    )


@require_POST
@content_read_required
def get_player_data(request, content):
    try:
        # Editors still receive subtitles when captions are disallowed so they can work on
        # them in the video editor; everyone else never gets the tracks at all.
        include_subtitles = content.allow_captions or content.can_be_edited_by(
            request.user
        )
        player_json = content.get_player_json(include_subtitles=include_subtitles)
        has_subtitles = bool(
            any(x.get("vtt") or x.get("url") for x in player_json["subtitleTracks"])
        )

        data = {
            "annotations": player_json["annotations"],
            "subtitleTracks": player_json["subtitleTracks"],
            "has_subtitles": has_subtitles,
            "allowFastPlayback": content.allow_fast_playback,
            "allowCaptions": content.allow_captions,
            "allowTranslations": content.allow_translations,
            "clips": player_json["clips"],
            "clipsOnly": content.clips_only,
            "translationLanguages": (
                translation.supported_languages() if content.allow_translations else []
            ),
        }

        return JsonResponse(data)
    except Exception as e:
        logger.error(f"An error occurred while getting player data: {e}")
        return HttpResponseServerError()


@require_POST
@content_read_required
def translate_subtitle_text(request, content):
    if not (content.allow_translations and content.allow_captions):
        return forbidden()
    try:
        data = json.loads(request.body)
        subtitle_id, texts = data["subtitle_id"], data["texts"]
    except (ValueError, KeyError, TypeError):
        return HttpResponseBadRequest()
    if (
        type(subtitle_id) is not int
        or not isinstance(texts, list)
        # A selected word and the line it came from.
        or not 1 <= len(texts) <= 2
        or not all(
            isinstance(text, str)
            and text.strip()
            and len(text) <= translation.MAX_TEXT_LENGTH
            for text in texts
        )
    ):
        return HttpResponseBadRequest()

    subtitle = get_object_or_404(
        content.subtitle_tracks.select_related("language"), pk=subtitle_id
    )
    language = subtitle.language.bcp47
    if language not in translation.supported_languages():
        return HttpResponseBadRequest()
    try:
        translations = translation.translate_to_english(texts, language)
    except translation.TranslationUnavailable:
        logger.exception("Could not translate from %s", language)
        return HttpResponse(status=503)
    return JsonResponse({"translations": translations})


@require_GET
@content_read_required
def player(request, content):
    """Render the video player page."""
    resource_file_key = request.user.get_resource_filekey(content)
    content_source_url = request.user.get_content_source_url(content)
    if not resource_file_key and not content_source_url:
        return deny(
            request,
            "User does not have permission to view this content",
            page_message=NO_ACCESS_PAGE_MESSAGE,
        )

    # Editors reach the player through Details' Preview link, so their visits are
    # checks on their own content rather than views to count.
    can_edit = content.can_be_edited_by(request.user)
    # Back loads this page again, so each session counts a video at most once a day.
    views_counted = request.session.get("views_counted", {})
    today = timezone.localdate().isoformat()
    if not can_edit and views_counted.get(str(content.pk)) != today:
        try:
            content.views += 1
            content.save()
            content.resource.views += 1
            content.resource.save()
            request.session["views_counted"] = {
                **views_counted,
                str(content.pk): today,
            }

        except Exception as e:
            # log the error, but still provide the video in case of failure
            logger.error(
                "Failed to update views for content and associated resource. "
                f"Exception: {e}"
            )

    context = {
        "content": content,
        "resource_file_key_id": resource_file_key.id if resource_file_key else None,
        "content_source_url": content_source_url,
        "youtube_video_id": youtube_video_id_for_content(content, content_source_url),
        **player_media_context(content, resource_file_key),
        "allow_events": True,
        "breadcrumbs": (
            content_details_trail(content, ("Preview", None))
            if can_edit
            else breadcrumb_trail(
                *content_parent_crumbs(content), (content.title, None)
            )
        ),
    }

    return render(request, "core/player.html", context)


@require_GET
def stream_file(request, resource_file_key_id):
    """Stream file content with support for HTTP Range requests (partial content)."""
    # Keys are minted per playback by User.get_resource_filekey, which is where
    # the permission check happens. Binding the key to its user and expiring it
    # stops a key id -- sequential, and visible in the page source -- from being
    # a durable capability anyone can replay (#320).
    resource_file_key_obj = get_object_or_404(ResourceFileKey, id=resource_file_key_id)
    if not resource_file_key_obj.can_be_used_by(request.user):
        return forbidden("This media key is not valid for you, or has expired.")
    file_obj = resource_file_key_obj.resource_file

    if not file_obj.file or not os.path.exists(file_obj.file.path):
        raise Http404("File not found")

    try:
        return _file_response(request, file_obj)
    except Exception:
        logger.exception(
            "Error streaming resource file %s (key %s)",
            file_obj.pk,
            resource_file_key_id,
        )
        return HttpResponseServerError("Error streaming file.")


@require_GET
def stream_waveform(request, resource_file_key_id):
    """The audio file's waveform as an SVG that stretches to fill whatever box shows it."""
    resource_file_key_obj = get_object_or_404(ResourceFileKey, id=resource_file_key_id)
    if not resource_file_key_obj.can_be_used_by(request.user):
        return forbidden("This media key is not valid for you, or has expired.")
    peaks = resource_file_key_obj.resource_file.waveform_peaks
    if not peaks:
        raise Http404("No waveform for this file.")
    # One bar per peak, mirrored about the middle of a 256-high box. Silence still
    # gets a thin line so the waveform reads as one continuous track.
    bars = "".join(
        f"M{x} {128 - half}v{2 * half}h1v-{2 * half}z"
        for x, half in enumerate(peak // 2 + 1 for peak in bytes(peaks))
    )
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" '
        f'viewBox="0 0 {len(peaks)} 256" preserveAspectRatio="none">'
        f'<path fill="#8fb3dc" d="{bars}"/></svg>'
    )
    response = HttpResponse(svg, content_type="image/svg+xml")
    response["Cache-Control"] = MEDIA_CACHE_CONTROL
    return response


def player_media_context(content, resource_file_key):
    """What partials/player-wrapper.html needs to show audio instead of video."""
    is_audio = content.resource.media_type == Resource.MediaType.AUDIO
    has_waveform = (
        is_audio
        and resource_file_key is not None
        and resource_file_key.resource_file.waveform_peaks
    )
    return {
        "is_audio": is_audio,
        "waveform_url": reverse("stream_waveform", args=[resource_file_key.pk])
        if has_waveform
        else None,
    }


def _stream_content_type(file_obj, file_path):
    content_type, _ = mimetypes.guess_type(file_path)
    if content_type:
        return content_type
    name = file_obj.file.name.lower()
    if name.endswith((".mp4", ".m4v")):
        return "video/mp4"
    if name.endswith(".webm"):
        return "video/webm"
    if name.endswith((".mov", ".qt")):
        return "video/quicktime"
    if name.endswith(".mp3"):
        return "audio/mpeg"
    if name.endswith(".m4a"):
        return "audio/mp4"
    if name.endswith(".wav"):
        return "audio/wav"
    return "application/octet-stream"


# Largest slice of a file sent for one Range request. Browsers open video with
# "bytes=0-" (the whole file); answering that with a capped 206 makes them come
# back for the next slice as playback needs it, so no request holds a worker for
# a whole video. Range-capable clients, Safari/AVFoundation included, read
# Content-Range and continue from where the response ended.
MAX_RANGE_RESPONSE_BYTES = 8 * 1024 * 1024
STREAM_CHUNK_BYTES = 64 * 1024


def _iter_file(file_path, start=0, length=None, chunk_size=STREAM_CHUNK_BYTES):
    """Yield the file from ``start`` in chunks: ``length`` bytes, or to EOF."""
    with open(file_path, "rb") as f:
        f.seek(start)
        remaining = length
        while remaining is None or remaining > 0:
            size = chunk_size if remaining is None else min(chunk_size, remaining)
            chunk = f.read(size)
            if not chunk:
                break
            if remaining is not None:
                remaining -= len(chunk)
            yield chunk


# private: the media key is bound to one user (#320), so shared caches must not store
# the bytes and serve them to anyone else.
MEDIA_CACHE_CONTROL = "private, max-age=3600"


def _xsendfile_path(file_path):
    """Where Apache finds the file, or None when this server streams it itself."""
    for root, apache_root in settings.XSENDFILE_ROOTS.items():
        if Path(file_path).is_relative_to(root):
            return apache_root / Path(file_path).relative_to(root)
    return None


def _file_response(request, file_obj):
    file_path = file_obj.file.path
    content_type = _stream_content_type(file_obj, file_path)

    if apache_path := _xsendfile_path(file_path):
        # Apache answers Range requests and sets Content-Length and ETag itself.
        response = HttpResponse(content_type=content_type)
        # mod_xsendfile URL-decodes this header. Encoding it also lets file names with
        # accents or other non-ASCII characters survive the trip through HTTP headers.
        response["X-Sendfile"] = quote(str(apache_path))
        response["Cache-Control"] = MEDIA_CACHE_CONTROL
        return response

    file_size = os.path.getsize(file_path)

    # Parse a Range header like "bytes=0-1023" or "bytes=1024-".
    range_match = re.match(r"bytes=(\d+)-(\d*)", request.META.get("HTTP_RANGE", ""))
    if range_match:
        start = int(range_match.group(1))
        end = int(range_match.group(2)) if range_match.group(2) else file_size - 1

        # A start past EOF, or a reversed range such as "bytes=5-2", cannot be
        # served. Without the reversed check, the negative read length below
        # would turn a bad client header into a garbage response or a 500.
        if start >= file_size or end < start:
            response = HttpResponse(status=416)  # Range Not Satisfiable
            response["Content-Range"] = f"bytes */{file_size}"
            return response

        end = min(end, file_size - 1, start + MAX_RANGE_RESPONSE_BYTES - 1)
        length = end - start + 1
        response = StreamingHttpResponse(
            _iter_file(file_path, start, length),
            status=206,
            content_type=content_type,
        )
        response["Content-Range"] = f"bytes {start}-{end}/{file_size}"
        response["Content-Length"] = str(length)
    else:
        response = StreamingHttpResponse(
            _iter_file(file_path), content_type=content_type
        )
        response["Content-Length"] = str(file_size)

    response["Accept-Ranges"] = "bytes"
    response["Cache-Control"] = MEDIA_CACHE_CONTROL
    response["ETag"] = f'"{file_size}-{os.path.getmtime(file_path)}"'
    return response


@require_GET
def playlists(request):
    owned = list(Playlist.objects.filter(owner=request.user))
    collaborating = request.user.get_collaborator_playlists()

    # Course and individual access expire with the term, so only terms whose grace
    # window is still open can contribute a playlist the user could actually open.
    active = active_yearterms()
    enrollments = (
        UserCourses.objects.filter(user=request.user, course__yearterm__in=active)
        .select_related("course")
        .order_by("course__yearterm", "course")
    )
    playlists_by_course = defaultdict(list)
    for link in (
        Playlist.courses.through.objects.filter(
            course__usercourses__user=request.user,
            course__yearterm__in=active,
            playlist__published=True,
            playlist__archived=False,
        )
        .select_related("playlist")
        .order_by("playlist")
    ):
        playlists_by_course[link.course_id].append(link.playlist)
    direct_playlists_by_yearterm = defaultdict(list)
    for access in (
        PlaylistUserAccess.objects.filter(
            user=request.user,
            yearterm__in=active,
            playlist_role=PlaylistRole.STUDENT,
            playlist__published=True,
            playlist__archived=False,
        )
        .select_related("playlist")
        .order_by("yearterm", "playlist")
    ):
        direct_playlists_by_yearterm[access.yearterm].append(access.playlist)

    # Each playlist is listed once: owned and collaborator playlists first, then
    # course assignments, then direct assignments.
    listed = {playlist.pk for playlist in owned + collaborating}

    def not_yet_listed(playlists):
        fresh = [playlist for playlist in playlists if playlist.pk not in listed]
        listed.update(playlist.pk for playlist in fresh)
        return fresh

    groups_by_yearterm = defaultdict(list)
    for enrollment in enrollments:
        course = enrollment.course
        course_playlists = playlists_by_course[course.pk]
        fresh = not_yet_listed(course_playlists)
        # Skip a course whose playlists are all shown elsewhere, but keep one that
        # has none so students can see their course is set up without playlists.
        if fresh or not course_playlists:
            groups_by_yearterm[course.yearterm].append((str(course), fresh))
    for yearterm, playlists in direct_playlists_by_yearterm.items():
        if fresh := not_yet_listed(playlists):
            groups_by_yearterm[yearterm].append(
                ("Individually assigned playlists", fresh)
            )

    tiles = prepare_playlists_for_display(
        owned
        + collaborating
        + [
            playlist
            for groups in groups_by_yearterm.values()
            for _, playlists in groups
            for playlist in playlists
        ]
    )
    assigned_playlists_by_yearterm = [
        {
            "yearterm_display": display_yearterm(yearterm),
            "assigned_playlists": [
                {
                    "heading": heading,
                    "playlists": [tiles[playlist.pk] for playlist in playlists],
                }
                for heading, playlists in groups_by_yearterm[yearterm]
            ],
        }
        for yearterm in sorted(groups_by_yearterm)
    ]

    context = {
        "user": request.user,
        "is_instructor": request.user.is_instructor,
        "owned_playlists": [tiles[playlist.pk] for playlist in owned],
        "collaborator_playlists": [tiles[playlist.pk] for playlist in collaborating],
        "assigned_courses_by_yearterm": assigned_playlists_by_yearterm,
        # Lab assistants act on an instructor's behalf, so the legacy differences are
        # theirs to know too.
        "show_whats_new": request.user.is_instructor or request.user.is_lab_assistant,
        "breadcrumbs": breadcrumb_trail(),
    }
    return render(request, "core/playlists.html", context)


def get_playlist_types(user):
    playlists = Playlist.objects.filter(owner=user)

    archived = playlists.filter(archived=True)
    published = playlists.filter(archived=False, published=True)
    unpublished = playlists.filter(archived=False, published=False)
    return {"archived": archived, "published": published, "unpublished": unpublished}


@require_POST
@instructor_required
def create_playlist(request):
    data = json.loads(request.body)
    if data and "name" in data:
        try:
            playlist = Playlist.objects.create(name=data["name"], owner=request.user)
            messages.success(request, "Playlist created.")
            playlist_url = reverse("playlist_info", args=[playlist.pk])
            return JsonResponse({"url": f"{playlist_url}?new_playlist=true"})
        except Exception as e:
            logger.error(
                f"An error occured when the user: {request.user} attempted to create a playlist. Exception: {e}"
            )

            return HttpResponseServerError()

    else:
        return HttpResponseBadRequest()


def get_assigned_courses(playlist, yearterm):
    courses = playlist.courses.filter(yearterm=yearterm)
    # aggregate the section numbers under the course title (course.dept course.catalog_number)
    assigned_courses_map = {}
    for course in courses:
        course_map_key = f"{course.dept} {course.catalog_number}"
        if course_map_key not in assigned_courses_map:
            assigned_courses_map[course_map_key] = {
                "sections": [],
                "dept": course.dept,
                "catalog_number": course.catalog_number,
            }
        if (
            course.section_number
            not in assigned_courses_map[course_map_key]["sections"]
        ):
            assigned_courses_map[course_map_key]["sections"].append(
                course.section_number
            )

    # prepare assigned course information for easy integration into the course_assignment.html template

    assigned_courses = []
    for title, course_info in assigned_courses_map.items():
        assigned_courses.append(
            {
                "dept": course_info["dept"],
                "catalog_number": course_info["catalog_number"],
                "section_list": ", ".join(course_info["sections"]),
            }
        )
    return assigned_courses


@require_GET
@playlist_read_required
def playlist_info(request, playlist):
    try:
        can_edit = playlist.can_be_edited_by(request.user)
        contents = Content.objects.filter(playlist=playlist).select_related("resource")
        if not can_edit:
            contents = contents.filter(published=True)
        contents = list(contents)
        contents = list(zip(contents, Thumbnail.for_items(contents), strict=True))

        context = {
            "playlist": playlist,
            "contents": contents,
            "thumbnail": Thumbnail.for_item(playlist) if can_edit else None,
            "can_edit": can_edit,
            "form": PlaylistSettingsForm(instance=playlist),
            "breadcrumbs": breadcrumb_trail((playlist.name, None)),
        }
        if can_edit:
            context_or_error = _playlist_editing_context(request, playlist)
            if isinstance(context_or_error, HttpResponse):
                return context_or_error
            context.update(context_or_error)
            if request.user.is_instructor:
                context["request_resource_url"] = reverse(
                    "request_resource", query={"playlist_id": playlist.pk}
                )
        return render(request, "core/playlist_info.html", context)
    except Exception as e:
        logger.error(f"Failed to retrieve playlist info. Exception: {e}")
        return HttpResponseServerError()


def _playlist_editing_context(request, playlist):
    """The course and people panels, which only editors see."""
    now = timezone.now()

    # If the user refreshes the page after selecting yearterm, we want to preserve that selection
    yearterm = request.GET.get("yearterm")

    yearterms = active_yearterm_objects(now, lookahead=timedelta(days=365))
    if yearterm is None:
        # Between semesters, instructors are preparing for the next one.
        unfinished = [term for term in yearterms if now < term.end_date_time]
        if unfinished:
            yearterm = min(unfinished, key=lambda term: term.start_date_time).yearterm
        else:
            yearterm = estimate_current_yearterm(timezone.localdate(now))

    if not re.fullmatch(r"[0-9]{4}[1345]", yearterm):
        return HttpResponseBadRequest("Select a valid semester.")
    available_yearterms = [
        {
            "value": value,
            "label": display_yearterm(value),
            "short_label": display_yearterm(value, short=True),
        }
        for value in sorted({term.yearterm for term in yearterms} | {yearterm})
    ]

    student_accesses = []
    collaborator_accesses = []
    accesses = (
        PlaylistUserAccess.objects.filter(playlist=playlist)
        .filter(Q(yearterm=yearterm) | Q(playlist_role=PlaylistRole.COLLABORATOR))
        .exclude(user_id=playlist.owner_id)
        .select_related("user")
        .order_by("user__last_name", "user__username")
    )
    for access in accesses:
        if access.playlist_role == PlaylistRole.STUDENT:
            student_accesses.append(access)
        elif access.playlist_role == PlaylistRole.COLLABORATOR:
            collaborator_accesses.append(access)

    can_administer = playlist.can_be_administered_by(request.user)
    return {
        "can_administer": can_administer,
        "assigned_courses": get_assigned_courses(playlist, yearterm),
        "student_accesses": student_accesses,
        "collaborator_accesses": collaborator_accesses,
        "assign_student_form": AssignMemberForm(
            playlist=playlist,
            initial={"yearterm": yearterm},
            auto_id="assign-student-%s",
        ),
        "assign_collaborator_form": AssignMemberForm(
            playlist=playlist,
            allow_reassignment=True,
            auto_id="assign-collaborator-%s",
        )
        if can_administer
        else None,
        "available_yearterms": available_yearterms,
        "selected_yearterm": yearterm,
        "assign_courses_form": AssignCoursesForm(auto_id="assign-courses-%s"),
    }


@require_POST
@playlist_write_required
def assign_playlist_to_course(request, playlist):
    form = AssignCoursesForm(request.POST, auto_id="assign-courses-%s")
    if not form.is_valid():
        return render(
            request,
            "core/partials/assign_courses_to_playlist_form.html",
            {
                "playlist": playlist,
                "assign_courses_form": form,
                "dialog_id": "add-assigned-course-modal",
            },
            status=400,
        )

    try:
        form.save(playlist=playlist)
    except Exception:
        logger.exception("Failed to assign courses to playlist %s", playlist.pk)
        return HttpResponseServerError()
    return HttpResponse(status=204)


@require_GET
@playlist_write_required
def prepare_playlist_course_edit_form(request, playlist):
    courses = list(
        playlist.courses.filter(
            dept=request.GET.get("dept"),
            catalog_number=request.GET.get("catalog_number"),
            yearterm=request.GET.get("yearterm"),
        )
    )
    if not courses:
        return HttpResponse(status=404)
    course = courses[0]
    form = EditAssignedCoursesForm(
        initial={
            "dept": course.dept,
            "catalog_number": course.catalog_number,
            "sections": ", ".join(course.section_number for course in courses),
            "yearterm": course.yearterm,
            "original_dept": course.dept,
            "original_catalog_number": course.catalog_number,
        },
        auto_id="edit-courses-%s",
    )
    return render_edit_playlist_courses_form(request, playlist, form)


@require_POST
@playlist_write_required
def update_playlist_course_sections(request, playlist):
    form = EditAssignedCoursesForm(request.POST, auto_id="edit-courses-%s")
    if not form.is_valid():
        return render_edit_playlist_courses_form(request, playlist, form, status=400)

    original_course_ids = set(
        playlist.courses.filter(
            dept=form.cleaned_data["original_dept"],
            catalog_number=form.cleaned_data["original_catalog_number"],
            yearterm=form.cleaned_data["yearterm"],
        ).values_list("pk", flat=True)
    )
    if not original_course_ids:
        form.add_error(
            None,
            "This course is not assigned to this playlist. If you believe this is an error, please refresh the page and try again or re-assign the course.",
        )
        return render_edit_playlist_courses_form(request, playlist, form, status=400)

    # save new additions and then remove any missing sections
    try:
        with transaction.atomic():
            courses = form.save(playlist=playlist)
            playlist.courses.remove(
                *(original_course_ids - {course.pk for course in courses})
            )
    except Exception:
        logger.exception(
            "Failed to update assigned courses for playlist %s", playlist.pk
        )
        return HttpResponseServerError()

    return HttpResponse(status=204)


def render_edit_playlist_courses_form(request, playlist, form, *, status=200):
    return render(
        request,
        "core/partials/assign_courses_to_playlist_form.html",
        {
            "playlist": playlist,
            "assign_courses_form": form,
            "editing_courses": True,
            "course_form_prefix": "edit-courses",
            "dialog_id": "edit-assigned-course",
        },
        status=status,
    )


@require_POST
@playlist_write_required
def unassign_playlist_from_course(request, playlist):
    error_message = (
        "The course could not be removed from the playlist. Please try again."
    )
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        logger.error(
            "Failed to unassign course from playlist because of invalid JSON in request body"
        )
        messages.error(request, error_message)
        return HttpResponseBadRequest()
    if not isinstance(data, dict) or not all(
        isinstance(data.get(field), str) and data[field]
        for field in ("dept", "catalog_number", "yearterm")
    ):
        missing_data_msg = "Failed to unassign course from playlist because of a missing dept, catalog_number and/or yearterm value"
        logger.error(missing_data_msg)
        messages.error(request, error_message)
        return HttpResponseBadRequest()
    if not re.fullmatch(r"[0-9]{4}[1345]", data["yearterm"]):
        bad_yearterm_msg = "Failed to unassign course from playlist because of an invalid yearterm value"
        logger.error(bad_yearterm_msg)
        messages.error(request, error_message)
        return HttpResponseBadRequest()

    try:
        courses = playlist.courses.filter(
            dept=data["dept"],
            catalog_number=data["catalog_number"],
            yearterm=data["yearterm"],
        )
        playlist.courses.remove(*courses)
    except Exception:
        logger.exception("Failed to unassign courses from playlist %s", playlist.pk)
        messages.error(request, error_message)
        return HttpResponseServerError()
    messages.success(
        request,
        f"{data['dept']} {data['catalog_number']} and its sections were removed from the playlist.",
    )
    return HttpResponse(status=204)


def _render_playlist_settings(request, playlist):
    return render(
        request,
        "core/partials/playlist_settings.html",
        {
            "playlist": playlist,
            "form": PlaylistSettingsForm(instance=playlist),
            "can_edit": playlist.can_be_edited_by(request.user),
        },
    )


@require_POST
@playlist_write_required
def update_playlist_settings(request, playlist):
    form = PlaylistSettingsForm(request.POST)
    if form.is_valid():
        try:
            playlist.archived = form.cleaned_data["archived"]
            if form.cleaned_data["archived"]:
                playlist.published = False
            else:
                playlist.published = form.cleaned_data["published"]
            # the ic_editor is only allowed to mark their own playlists as an IC playlist
            if playlist.owner == request.user and request.user.is_ic_editor:
                playlist.is_ic = form.cleaned_data["is_ic"]
            playlist.save()
            return _render_playlist_settings(request, playlist)
        except Exception:
            logger.exception("Failed to update settings for playlist %s", playlist.pk)
            return HttpResponseServerError()
    else:
        return HttpResponseBadRequest()


def _update_item_name(
    request,
    item,
    field_name,
    *,
    item_label,
    duplicate_message,
    extra_update_fields=(),
):
    """Save an in-place name edit, returning an error response or None on success."""
    # see utils.js::setupInPlaceFieldEdit
    try:
        new_name = json.loads(request.body)["new_value"]
    except (json.JSONDecodeError, UnicodeDecodeError, KeyError, TypeError):
        return HttpResponseBadRequest()
    if not isinstance(new_name, str):
        return HttpResponseBadRequest()
    new_name = new_name.strip()
    # Messages go in the body because the page does not reload; utils.js shows text/plain bodies.
    if not new_name:
        return HttpResponseBadRequest(
            f"A {item_label} name cannot be blank.", content_type="text/plain"
        )
    max_length = item._meta.get_field(field_name).max_length
    setattr(item, field_name, new_name[:max_length])

    try:
        with transaction.atomic():
            item.save(update_fields=[field_name, *extra_update_fields])
    except IntegrityError:
        return HttpResponseBadRequest(duplicate_message, content_type="text/plain")
    except Exception:
        logger.exception("Failed to rename %s %s", item_label, item.pk)
        return HttpResponseServerError(
            f"The {item_label} could not be renamed. Please try again.",
            content_type="text/plain",
        )
    return None


@require_POST
@playlist_write_required
def update_playlist_name(request, playlist):
    error = _update_item_name(
        request,
        playlist,
        "name",
        item_label="playlist",
        duplicate_message="The playlist owner already has a playlist with that name.",
    )
    if error is not None:
        return error
    return JsonResponse({"name": playlist.name})


def scheduled_in_ic_programs(subject):
    """409 explaining why: ICProgramItem protects its Content, so deleting one that an
    International Cinema program shows would otherwise surface as a generic failure."""
    return HttpResponse(
        f"{subject} is scheduled in an International Cinema program. "
        "Remove it from the program first.",
        status=409,
        content_type="text/plain",
    )


def _playlist_member_search(request, playlist, *, collaborators=False):
    query = request.POST.get("search", "").strip()
    users = User.objects.none()
    if query:
        assigned = PlaylistUserAccess.objects.filter(playlist=playlist)
        if collaborators:
            assigned = assigned.filter(playlist_role=PlaylistRole.COLLABORATOR)
        else:
            assigned = assigned.filter(
                Q(playlist_role=PlaylistRole.COLLABORATOR)
                | Q(yearterm=request.POST.get("yearterm"))
            )
        users = (
            User.objects.filter(
                Q(first_name__icontains=query)
                | Q(last_name__icontains=query)
                | Q(username__icontains=query)
                | Q(netid__icontains=query)
            )
            .exclude(pk=playlist.owner_id)
            .exclude(pk__in=assigned.values("user_id"))
            .order_by("last_name", "username")[:25]
        )
    return render(
        request,
        "core/partials/playlist_member_search_results.html",
        {
            "users": users,
            "query": query,
        },
    )


@require_POST
@playlist_write_required
def playlist_student_search(request, playlist):
    """Find people who do not already have a direct assignment."""
    return _playlist_member_search(request, playlist)


@require_POST
@playlist_admin_required
def playlist_collaborator_search(request, playlist):
    """Include existing students so owners can promote them to collaborators."""
    return _playlist_member_search(request, playlist, collaborators=True)


MEMBER_TEXT_CONTENT_TYPE = "text/plain; charset=utf-8"


def _member_forbidden(message):
    """403 the panel can show verbatim.

    text/plain rather than the default text/html, because the client shows a body only
    when the content type says we wrote it -- an HTML body could be Django's own error
    page, and announcing one of those reads an entire document into a live region.
    """
    return forbidden(message, content_type=MEMBER_TEXT_CONTENT_TYPE)


def _member_access_or_404(playlist, access_id):
    """The membership row these endpoints may act on.

    The owner is excluded rather than special-cased later: their authority comes from
    Playlist.owner, so any row they happen to also hold is not what grants it, and
    editing that row would suggest otherwise.
    """
    return get_object_or_404(
        PlaylistUserAccess.objects.exclude(user_id=playlist.owner_id),
        playlist=playlist,
        pk=access_id,
    )


def _assign_playlist_member(request, playlist, *, collaborator=False):
    assignment_kind = "collaborator" if collaborator else "student"
    form = AssignMemberForm(
        request.POST,
        playlist=playlist,
        allow_reassignment=collaborator,
        auto_id=f"assign-{assignment_kind}-%s",
    )
    if form.is_valid():
        user = form.cleaned_data["user_id"]
        if collaborator:
            with transaction.atomic():
                PlaylistUserAccess.objects.filter(
                    playlist=playlist, user=user, playlist_role=PlaylistRole.STUDENT
                ).delete()
                PlaylistUserAccess.objects.get_or_create(
                    playlist=playlist,
                    user=user,
                    playlist_role=PlaylistRole.COLLABORATOR,
                )
        else:
            PlaylistUserAccess.objects.get_or_create(
                playlist=playlist,
                user=user,
                playlist_role=PlaylistRole.STUDENT,
                yearterm=form.cleaned_data["yearterm"],
            )
        return HttpResponse(status=204)
    return render(
        request,
        "core/partials/assign_member_to_playlist_form.html",
        {
            "playlist": playlist,
            "assign_member_form": form,
            "assignment_kind": assignment_kind,
        },
        status=400,
    )


@require_POST
@playlist_write_required
def add_playlist_student(request, playlist):
    """Assign a student without changing any existing direct membership."""
    return _assign_playlist_member(request, playlist)


@require_POST
@playlist_admin_required
def add_playlist_collaborator(request, playlist):
    """Assign editing access, promoting an existing student if necessary."""
    return _assign_playlist_member(request, playlist, collaborator=True)


@require_POST
@playlist_write_required
def remove_playlist_member(request, playlist, access_id):
    access = _member_access_or_404(playlist, access_id)
    if not playlist.can_grant_role(request.user, access.playlist_role):
        return _member_forbidden("Only the playlist owner can remove that person.")

    access.delete()
    return HttpResponse(status=204)


def get_playlist_contents(playlist):
    contents = Content.objects.filter(playlist=playlist)
    published = contents.filter(published=True)
    unpublished = contents.filter(published=False)
    return {"published": published, "unpublished": unpublished}


@require_http_methods(["DELETE"])
@playlist_admin_required
def delete_playlist(request, playlist):
    try:
        playlist.delete()
        messages.success(request, "Playlist deleted.")
        return HttpResponse()
    except ProtectedError:
        return scheduled_in_ic_programs("This playlist")
    except Exception as e:
        logger.error(
            f"An error occured while deleting the playlist with id: {playlist.pk}. Exception: {e}"
        )
        return HttpResponseServerError()


@require_POST
@playlist_write_required
def create_content(request, playlist):
    try:
        parsed_data = json.loads(request.body)
        if "title" not in parsed_data or "resource_file_id" not in parsed_data:
            logger.error(
                "Failed to create new content because of invalid data provided."
            )
            return HttpResponseBadRequest()

        resource_file = ResourceFile.objects.get(pk=parsed_data["resource_file_id"])
        if not request.user.can_access_resource(resource_file.resource):
            return forbidden("You do not have access to that resource.")
        if resource_file.is_projection_file:
            return forbidden(
                "Projection masters are for the International Cinema booth only."
            )
        content, created = Content.objects.get_or_create(
            playlist=playlist,
            title=parsed_data["title"],
            defaults={"resource_file": resource_file},
        )
        if not created:
            return HttpResponse(
                "This playlist already has a content with that title.",
                status=409,
                content_type="text/plain",
            )
        messages.success(request, "Video added to playlist.")
        return thumbnail_editor_response("content_thumbnail_editor", content)
    except ResourceFile.DoesNotExist:
        logger.error("Failed to create new content due to missing ResourceFile")
        return HttpResponseBadRequest()
    except Exception as e:
        logger.error(f"An error occured while creating a new Content. Exception: {e}")
        return HttpResponseServerError()


@require_POST
@playlist_write_required
def create_content_from_youtube_url(request, playlist):
    """Create URL-only Content from a YouTube URL, self-serve (no lab-assistant/
    admin gate) - see core/youtube_utils.py for the Resource get-or-create logic."""
    try:
        parsed_data = json.loads(request.body)
        if "title" not in parsed_data or "url" not in parsed_data:
            logger.error(
                "Failed to create new content from URL because of invalid data provided."
            )
            return HttpResponseBadRequest()

        video_id = parse_youtube_video_id(parsed_data["url"])
        if not video_id:
            logger.error(
                "Failed to create new content because the URL was not a "
                "recognized YouTube URL"
            )
            return HttpResponseBadRequest(
                "That is not a YouTube video URL we can use. Regular video and "
                "youtu.be links work; Shorts do not."
            )

        resource = get_or_create_youtube_resource(video_id, request.user.username)
        content = Content.objects.create(
            playlist=playlist,
            title=parsed_data["title"],
            url=parsed_data["url"],
            resource=resource,
        )
        messages.success(request, "YouTube video added to playlist.")
        return thumbnail_editor_response("content_thumbnail_editor", content)
    except json.JSONDecodeError:
        logger.error(
            "Failed to create new content from URL because of a malformed body"
        )
        return HttpResponseBadRequest()
    except Playlist.DoesNotExist:
        logger.error("Failed to create new content due to missing Playlist")
        return HttpResponseBadRequest()
    except IntegrityError as e:
        logger.error(f"Could not add YouTube video {video_id}: {e}")
        return HttpResponse(
            "This playlist already has a content with that title.", status=409
        )
    except Exception as e:
        logger.error(
            f"An error occured while creating new YouTube content. Exception: {e}"
        )
        return HttpResponseServerError()


@require_GET
@playlist_write_required
def render_create_from_resource_resources(request, playlist):
    return render(
        request,
        "core/partials/resource_list.html",
        {
            # YouTube videos are added by URL and have no files to pick from.
            "resources": request.user.accessible_resources()
            .exclude(imdb_id__startswith=YOUTUBE_RESOURCE_ID_PREFIX)
            .order_by(title_sort("name"), Lower("name_disambiguator"), "pk")
            .prefetch_related(_barcoded_files("resource_files"))
        },
    )


@require_POST
@playlist_write_required
def render_create_from_resource_form(request, playlist, resource_id):
    try:
        resource = get_object_or_404(Resource, pk=resource_id)
        if not request.user.can_access_resource(resource):
            return forbidden("You do not have access to that resource.")

        context = {
            "playlist_id": playlist.pk,
            "title": str(resource),
            "options": resource.resource_files.filter(is_projection_file=False),
        }
        return render(request, "core/partials/create_from_resource_form.html", context)
    except Exception as e:
        logger.error(f"Failed to render the create from resource form. Exception: {e}")
        return HttpResponseServerError()


@require_http_methods(["DELETE"])
@content_write_required
def delete_content(request, content):
    try:
        contents_count = Content.objects.filter(playlist=content.playlist).count()
        content.delete()
        messages.success(request, "Video removed from playlist.")
        if contents_count <= 1:
            return HttpResponse(
                "There is no published content for this playlist", status=200
            )
        else:
            return HttpResponse("", status=200)
    except ProtectedError:
        return scheduled_in_ic_programs("This video")
    except Exception as e:
        logger.error(
            f"An error occured while deleting content with id: {content.pk}. Exception: {e}"
        )
        return HttpResponseServerError()


@require_GET
@content_read_required
def display_content_info(request, content):
    try:
        resource_file_key = request.user.get_resource_filekey(content)
        content_source_url = request.user.get_content_source_url(content)
        context = {
            "content": content,
            "content_id": content.pk,
            "can_edit": content.can_be_edited_by(request.user),
            "resource_file_key_id": resource_file_key.pk if resource_file_key else None,
            "content_source_url": content_source_url,
            "youtube_video_id": youtube_video_id_for_content(
                content, content_source_url
            ),
            **player_media_context(content, resource_file_key),
            "content_has_clips": content.has_clips(),
            "subtitle_options": content.get_subtitles(),
            "breadcrumbs": content_details_trail(content),
        }
        return render(request, "core/content_info.html", context)
    except Exception as e:
        logger.error(f"Failed to display content settings. Exception: {e}")
        return HttpResponseServerError()


@require_POST
@content_write_required
def update_content_title(request, content):
    error = _update_item_name(
        request,
        content,
        "title",
        item_label="content",
        duplicate_message="This playlist already has a content with that title.",
        extra_update_fields=("updated_at",),
    )
    if error is not None:
        return error
    return JsonResponse({"title": content.title})


@require_http_methods(["PATCH"])
@content_write_required
def update_content(request, content):
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return HttpResponseBadRequest()

    allowed_fields = {
        "published",
        "allow_translations",
        "allow_captions",
        "allow_fast_playback",
        "clips_only",
        "description",
        "default_subtitle_track_id",
    }
    if (
        not isinstance(data, dict)
        or not data
        or not set(data).issubset(allowed_fields)
        or any(
            not isinstance(value, str if field == "description" else bool)
            for field, value in data.items()
            if field != "default_subtitle_track_id"
        )
    ):
        return HttpResponseBadRequest()

    if "default_subtitle_track_id" in data:
        subtitle_id = data["default_subtitle_track_id"]
        if subtitle_id is not None and (
            type(subtitle_id) is not int
            or subtitle_id <= 0
            or not content.subtitle_tracks.filter(pk=subtitle_id).exists()
        ):
            return HttpResponseBadRequest()

    playlist = content.playlist
    publish_playlist = (
        data.get("published") and not playlist.published and not playlist.archived
    )
    try:
        with transaction.atomic():
            for field, value in data.items():
                setattr(content, field, value)
            content.save(update_fields=[*data, "updated_at"])
            if publish_playlist:
                playlist.published = True
                playlist.save(update_fields=["published", "updated_at"])
    except Exception:
        logger.exception("Failed to update settings for content %s", content.pk)
        return HttpResponseServerError()
    if publish_playlist:
        return _render_playlist_settings(request, playlist)
    return HttpResponse(status=204)


@require_GET
@login_not_required
def invalid_login(request):
    return render(request, "core/invalid_login.html", {})


@require_GET
@login_not_required
def logged_out(request):
    return render(request, "core/logged_out.html")


@require_POST
@spoof_permission_required
def spoof_user_start(request):
    spoof_user_id = request.POST.get("spoof_user_id")
    if spoof_user_id:
        actor = _spoof_actor(request)
        target_user = (
            User.objects.filter(pk=spoof_user_id).first()
            if spoof_user_id.isdigit()
            else None
        )
        if target_user and actor.can_spoof_as(target_user):
            request.session["spoof_user_id"] = target_user.pk
        else:
            target_desc = (
                f"{target_user.first_name} {target_user.last_name} "
                f"({target_user.netid} {target_user.username})"
                if target_user
                else f"unknown user id {spoof_user_id}"
            )
            logger.warning(
                f"SPOOF DENIED: {actor.first_name} {actor.last_name} "
                f"({actor.netid} {actor.username}) attempted to spoof as {target_desc}"
            )
    return redirect(request.POST.get("next") or request.headers.get("Referer") or "/")


@require_POST
@spoof_permission_required
def spoof_user_stop(request):
    request.session.pop("spoof_user_id", None)
    return redirect(request.POST.get("next") or request.headers.get("Referer") or "/")


@require_POST
@spoof_permission_required
def spoof_user_search(request):
    actor = _spoof_actor(request)
    query = request.POST.get("search", "").strip()
    users = User.objects.filter(
        (
            Q(first_name__icontains=query)
            | Q(last_name__icontains=query)
            | Q(username__icontains=query)
        )
        & ~Q(id=actor.id)
    )
    if not actor.is_superuser:
        # Lab assistants may spoof any non-admin user, but never an admin.
        users = users.exclude(is_superuser=True)
    users = users.order_by("last_name")[:25]
    html = render_to_string(
        "core/partials/spoof_user_options_for_select.html", {"users": users}
    )
    return HttpResponse(html)


SEARCH_RESULT_LIMIT = 25


def _barcoded_files(lookup):
    return Prefetch(
        lookup,
        queryset=ResourceFile.objects.filter(
            is_projection_file=False, barcode__gt=""
        ).only("resource", "barcode"),
        to_attr="barcoded_files",
    )


def _files_and_subtitles(prefix=""):
    """Prefetches for core/partials/resource_files.html."""
    return (
        Prefetch(
            f"{prefix}resource_files",
            queryset=ResourceFile.objects.filter(is_projection_file=False)
            .select_related("audio_language", "burned_in_subtitles_language")
            .order_by("version", "pk"),
            to_attr="viewable_files",
        ),
        Prefetch(
            f"{prefix}subtitles",
            queryset=Subtitle.objects.select_related("language").order_by(
                "language__language", "name"
            ),
            to_attr="subtitle_tracks",
        ),
    )


def _search_resources(user, query):
    """Library resources matching a title or barcode, flagged with the user's status."""
    resources = list(
        Resource.objects.exclude(media_type=Resource.MediaType.WEB)
        .filter(
            Q(name__icontains=query)
            | Q(name_disambiguator__icontains=query)
            | Q(resource_files__barcode=query)
        )
        .distinct()
        .order_by(title_sort("name"), Lower("name_disambiguator"), "pk")
        .prefetch_related(_barcoded_files("resource_files"), *_files_and_subtitles())[
            :SEARCH_RESULT_LIMIT
        ]
    )
    accessible_ids = set(
        user.accessible_resources()
        .filter(pk__in=[r.pk for r in resources])
        .values_list("pk", flat=True)
    )
    pending = dict(
        ResourceAccessRequest.objects.filter(
            user=user,
            resource__in=resources,
            status=ResourceAccessRequest.Status.PENDING,
        ).values_list("resource_id", "needs_new_file")
    )
    for resource in resources:
        resource.user_has_access = resource.pk in accessible_ids
        resource.already_requested = resource.pk in pending
        resource.file_requested = pending.get(resource.pk, False)
    return resources


@require_POST
@instructor_required
def request_resource_access(request, resource_id):
    resource = get_object_or_404(
        Resource.objects.exclude(media_type=Resource.MediaType.WEB), pk=resource_id
    )
    form = ResourceAccessRequestForm(request.POST)
    requests = ResourceAccessRequest.objects.filter(
        user=request.user, resource=resource
    )
    pending = requests.filter(status=ResourceAccessRequest.Status.PENDING)
    if form.has_error("acknowledged_compliance") or form.has_error(
        "acknowledged_fair_use_limitation"
    ):
        messages.error(
            request,
            "Please agree to the legal compliance terms before requesting access.",
        )
    elif not form.is_valid():
        field_name, errors = next(iter(form.errors.items()))
        messages.error(
            request,
            f"Your request was not sent. {form[field_name].label}: {errors[0]}",
        )
    elif not pending.filter(needs_new_file=True).exists() and (
        form.cleaned_data["needs_new_file"]
        or not (pending.exists() or request.user.can_access_resource(resource))
    ):
        # A new request replaces a decided one, or one that only asked for access. The
        # revision keeps a record of who agreed to the terms.
        with transaction.atomic(), reversion.create_revision():
            requests.delete()
            access_request = form.save(commit=False)
            access_request.user = request.user
            access_request.resource = resource
            access_request.save()
            form.save_m2m()
            reversion.set_user(_spoof_actor(request))
        wanted = "a new file of" if access_request.needs_new_file else "access to"
        messages.success(
            request,
            f"Your request for {wanted} {resource} has been submitted. Please bring "
            "your physical copy of this resource to the Humanities Learning Commons "
            "(HLC) in 1141 JFSB as proof of ownership. If BYU owns the copy, please "
            "bring us that copy.",
        )
    elif pending.exists():
        messages.info(request, f"You already have a pending request for {resource}.")
    params = {"q": request.POST.get("q") or resource.name}
    if playlist_id := request.POST.get("playlist_id"):
        params["playlist_id"] = playlist_id
    return redirect(reverse("request_resource", query=params))


@require_GET
@lab_assistant_required
def resource_access_requests(request):
    pending = (
        ResourceAccessRequest.objects.filter(
            status=ResourceAccessRequest.Status.PENDING
        )
        .select_related("user", "resource", "audio_language", "subtitle_language")
        .prefetch_related(
            _barcoded_files("resource__resource_files"), "subtitle_track_languages"
        )
        .order_by("created_at")
    )
    for access_request in pending:
        # Only a request for a new file can come from someone who already has access.
        access_request.has_access = (
            access_request.needs_new_file
            and access_request.user.can_access_resource(access_request.resource)
        )
    intake_requests = (
        ResourceIntakeRequest.objects.filter(
            status=ResourceIntakeRequest.Status.PENDING
        )
        .select_related("owner", "audio_language", "subtitle_language")
        .prefetch_related("subtitle_track_languages")
        .order_by("date_needed", "created_at")
    )
    return render(
        request,
        "core/resource_access_requests.html",
        {
            "access_requests": pending,
            "intake_requests": intake_requests,
            "breadcrumbs": breadcrumb_trail(("Resource Requests", None)),
        },
    )


REASON_REQUIRED_MESSAGE = "Give a reason, so the instructor knows why."
ALREADY_PROCESSED_MESSAGE = "That request has already been processed."


def explain_already_processed(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        try:
            return view(request, *args, **kwargs)
        except RequestAlreadyProcessed:
            return _back_to_resource_requests(request, ALREADY_PROCESSED_MESSAGE)

    return wrapper


def _pending_request(model, pk):
    # An instructor's newer request replaces the old one, so it may also be gone.
    pending = model.objects.filter(pk=pk, status=model.Status.PENDING).first()
    if pending is None:
        raise RequestAlreadyProcessed
    return pending


@require_POST
@lab_assistant_required
@explain_already_processed
def approve_resource_access_request(request, access_request_id):
    access_request = _pending_request(ResourceAccessRequest, access_request_id)
    reason = request.POST.get("denial_reason", "").strip()
    if access_request.needs_new_file and not reason:
        return _back_to_resource_requests(
            request, REASON_REQUIRED_MESSAGE, level=messages.ERROR
        )
    with reversion.create_revision():
        access_request.approve_access(
            file_denial_reason=reason if access_request.needs_new_file else ""
        )
        reversion.set_user(_spoof_actor(request))
        reversion.set_comment("Approved resource access request")
    declined = " and declined the new file" if access_request.needs_new_file else ""
    messages.success(
        request,
        f"Granted {access_request.user.get_full_name()} access to "
        f"{access_request.resource}{declined}.",
    )
    return redirect("resource_access_requests")


def _deny_request(request, pending_request, description):
    reason = request.POST.get("denial_reason", "").strip()
    if not reason:
        return _back_to_resource_requests(
            request, REASON_REQUIRED_MESSAGE, level=messages.ERROR
        )
    with reversion.create_revision():
        pending_request.deny(reason)
        reversion.set_user(_spoof_actor(request))
        reversion.set_comment(f"Denied {pending_request._meta.verbose_name}")
    messages.success(request, f"Denied {description}.")
    return redirect("resource_access_requests")


@require_POST
@lab_assistant_required
@explain_already_processed
def deny_resource_access_request(request, access_request_id):
    access_request = _pending_request(ResourceAccessRequest, access_request_id)
    return _deny_request(
        request,
        access_request,
        f"{access_request.user.get_full_name()}'s "
        f"{'request for a new file of' if access_request.needs_new_file else 'access to'} "
        f"{access_request.resource}",
    )


@require_POST
@lab_assistant_required
@explain_already_processed
def deny_resource_intake_request(request, intake_request_id):
    intake_request = _pending_request(ResourceIntakeRequest, intake_request_id)
    return _deny_request(
        request, intake_request, f"the request for {intake_request.resource_title}"
    )


@require_http_methods(["GET", "POST"])
@lab_assistant_required
@keep_form_on_back
def approve_resource_intake_request(request, intake_request_id):
    intake_request = get_object_or_404(
        ResourceIntakeRequest.objects.select_related(
            "owner", "audio_language", "subtitle_language"
        ),
        pk=intake_request_id,
    )
    return _process_file_request(
        request,
        intake_request,
        ResourceIntakeApprovalForm,
        intake_request.resource_title,
    )


@require_http_methods(["GET", "POST"])
@lab_assistant_required
@keep_form_on_back
def process_resource_access_request(request, access_request_id):
    access_request = get_object_or_404(
        ResourceAccessRequest.objects.select_related(
            "user", "resource", "audio_language", "subtitle_language"
        ).prefetch_related(*_files_and_subtitles("resource__")),
        pk=access_request_id,
    )
    return _process_file_request(
        request, access_request, FileApprovalForm, str(access_request.resource)
    )


def _process_file_request(request, file_request, form_class, title):
    if file_request.status != file_request.Status.PENDING:
        return _back_to_resource_requests(request, ALREADY_PROCESSED_MESSAGE)
    if "save_draft" in request.POST:
        file_request.approval_draft = form_class.draft_from(request.POST)
        file_request.save(update_fields=["approval_draft"])
        return HttpResponse(
            f"Progress saved at {date_format(timezone.localtime(), 'TIME_FORMAT')}."
        )
    form = form_class(
        request.POST if request.method == "POST" else None,
        request.FILES if request.method == "POST" else None,
        initial=file_request.approval_draft,
        file_request=file_request,
    )
    if form.is_bound and form.is_valid():
        if form.checking:
            return HttpResponse(status=204)
        try:
            with transaction.atomic(), reversion.create_revision():
                resource, _ = form.approve()
                reversion.set_user(_spoof_actor(request))
                reversion.set_comment(f"Approved {file_request.kind.lower()} request")
        except RequestAlreadyProcessed:
            return _back_to_resource_requests(request, ALREADY_PROCESSED_MESSAGE)
        except IntegrityError:
            logger.exception(
                "Could not approve %s %s",
                file_request._meta.verbose_name,
                file_request.pk,
            )
            form.add_error(
                None,
                "Something else changed while this was being approved. Try again.",
            )
        else:
            return _back_to_resource_requests(
                request,
                f"Approved the request for {title}. The file was added, and "
                f"{file_request.requester.get_full_name()} has access to {resource}.",
                level=messages.SUCCESS,
            )
    context = {"form": form, "file_request": file_request}
    if request.method == "POST":
        return render(request, "core/partials/intake_approval_form.html", context)
    return render(
        request,
        "core/intake_approval.html",
        context
        | {
            "breadcrumbs": breadcrumb_trail(
                ("Resource Requests", reverse("resource_access_requests")),
                (f"Process {title}", None),
            ),
        },
    )


def _back_to_resource_requests(request, message, level=messages.INFO):
    messages.add_message(request, level, message)
    url = reverse("resource_access_requests")
    if "HX-Request" not in request.headers:
        return redirect(url)
    # Without this, htmx would swap the list page into the approval form.
    response = HttpResponse(status=204)
    response["HX-Redirect"] = url
    return response


def _requests_by(user):
    access_requests = ResourceAccessRequest.objects.filter(user=user).select_related(
        "resource"
    )
    intake_requests = ResourceIntakeRequest.objects.filter(owner=user)
    return sorted(
        [*access_requests, *intake_requests],
        key=lambda r: r.created_at,
        reverse=True,
    )


def _resource_request_playlist_id(request):
    try:
        playlist_id = int(request.GET.get("playlist_id", ""))
    except ValueError:
        return None
    playlist = Playlist.objects.filter(pk=playlist_id).first()
    if playlist and playlist.can_be_edited_by(request.user):
        return playlist.pk
    return None


@require_http_methods(["GET", "POST"])
@instructor_required
@keep_form_on_back
def request_resource(request):
    playlist_id = _resource_request_playlist_id(request)
    query = normalize_whitespace(request.GET.get("q", ""))
    if request.method == "POST":
        form = ResourceIntakeRequestForm(request.POST)
        if form.is_valid():
            content_request = form.save(commit=False)
            content_request.owner = request.user
            content_request.save()
            form.save_m2m()
            messages.success(
                request,
                "Your resource request has been submitted. Please bring your VHS, "
                "DVD, Blu-ray, or other physical copy of this resource to the "
                "Humanities Learning Commons (HLC) in 1141 JFSB so we can begin "
                "processing it. If BYU owns the copy, please bring us that copy.",
            )
            params = {"playlist_id": playlist_id} if playlist_id else None
            return redirect(reverse("request_resource", query=params))
    else:
        form = ResourceIntakeRequestForm(initial={"resource_title": query})

    conflicts = intake_conflicts(
        form["resource_title"].value() or "",
        form["resource_name_disambiguator"].value() or "",
        form["imdb_link"].value() or "",
    )
    invalid_fields = {name for name in form.errors if name in form.fields}
    if request.method == "POST" and (
        conflicts["title"]["invalid"] or conflicts["imdb_link"]["invalid"]
    ):
        # The page reloads at the top, far from the form.
        first_invalid = (
            "resource_title" if conflicts["title"]["invalid"] else "imdb_link"
        )
        form.fields[first_invalid].widget.attrs["autofocus"] = True
    if conflicts["title"]["invalid"]:
        invalid_fields |= {"resource_title", "resource_name_disambiguator"}
    if conflicts["imdb_link"]["invalid"]:
        invalid_fields.add("imdb_link")
    for field_name in invalid_fields:
        form.fields[field_name].widget.attrs.update(
            {"class": "invalid-input", "aria-invalid": "true"}
        )

    results = _search_resources(request.user, query) if query else []
    return render(
        request,
        "core/partials/resource_intake_request.html",
        {
            "form": form,
            "conflicts": conflicts,
            "query": query,
            "playlist_id": playlist_id,
            "results": results,
            "any_requestable": any(not r.file_requested for r in results),
            # Its ids must differ from the intake form's copy of the same fields.
            "access_form": ResourceAccessRequestForm(auto_id="access-%s"),
            "my_requests": _requests_by(request.user),
            "breadcrumbs": breadcrumb_trail(("Request a resource", None)),
        },
    )


@require_GET
@instructor_required
def resource_intake_conflicts(request):
    conflicts = intake_conflicts(
        request.GET.get("resource_title", ""),
        request.GET.get("resource_name_disambiguator", ""),
        request.GET.get("imdb_link", ""),
    )
    return JsonResponse(
        {
            name: {
                "html": render_to_string(
                    "core/partials/intake_conflict.html", {"conflict": conflict}
                ),
                "invalid": conflict["invalid"],
            }
            for name, conflict in conflicts.items()
        }
    )


def _thumbnail_youtube_video_id(request, item):
    if not isinstance(item, Content):
        return None
    return youtube_video_id_for_content(item, request.user.get_content_source_url(item))


def _youtube_thumbnail_url(video_id):
    return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"


# Thumbnails saved before these palettes existed may use some other color. Offering it
# as an extra choice keeps it from being replaced when the user saves other changes.
def _thumbnail_palette(colors, current):
    if current.lower() in (hexcode for _, hexcode in colors):
        return colors
    return [*colors, ("Current color", current)]


def _render_thumbnail_editor(request, item, save_url):
    stream_url = None
    if (
        isinstance(item, Content)
        and item.resource_file_id
        and item.resource.media_type != Resource.MediaType.AUDIO
    ):
        key = request.user.get_resource_filekey(item)
        stream_url = reverse("stream_file", args=[key.pk]) if key else None
    video_id = _thumbnail_youtube_video_id(request, item)
    thumbnail = Thumbnail.for_item(item)
    context = {
        "dialog_id": "thumbnail-editor-dialog",
        "thumbnail": thumbnail,
        "background_palette": _thumbnail_palette(
            THUMBNAIL_COLORS, thumbnail.background_color
        ),
        "text_palette": _thumbnail_palette(
            THUMBNAIL_TEXT_COLORS, thumbnail.text_settings["color"]
        ),
        "save_url": save_url,
        "stream_url": stream_url,
        "youtube_image_url": _youtube_thumbnail_url(video_id) if video_id else None,
    }
    return render(request, "core/partials/modals/thumbnail_editor.html", context)


def _save_thumbnail(request, item):
    field = Thumbnail.field_for(item)
    thumbnail = getattr(item, "thumbnail", None) or Thumbnail(**{field: item})

    background_color = request.POST.get("background_color", "")
    text_color = request.POST.get("text_color", "")
    # Browsers send each line break as two characters, which would count double
    # against the length limit.
    text = request.POST.get("text", "").replace("\r\n", "\n").strip()
    try:
        text_size = float(request.POST.get("text_size", ""))
    except ValueError:
        text_size = -1
    if not 0.75 <= text_size <= 4:
        return HttpResponseBadRequest("Invalid text size.")
    if not (
        THUMBNAIL_HEX_COLOR_RE.fullmatch(background_color)
        and THUMBNAIL_HEX_COLOR_RE.fullmatch(text_color)
    ):
        return HttpResponseBadRequest("Invalid color.")
    if len(text) > THUMBNAIL_MAX_TEXT_LENGTH:
        return HttpResponseBadRequest(
            f"Text must be {THUMBNAIL_MAX_TEXT_LENGTH} characters or fewer."
        )

    image_source = request.POST.get("image_source", "keep")
    if image_source == "upload":
        upload = request.FILES.get("image")
        if upload is None or upload.size > THUMBNAIL_MAX_IMAGE_BYTES:
            return HttpResponseBadRequest("Image is missing or too large.")
        image = upload.read()
        if not image.startswith(JPEG_FILE_SIGNATURE):
            return HttpResponseBadRequest("Image must be a JPEG.")
        thumbnail.image = image
    elif image_source == "youtube":
        video_id = _thumbnail_youtube_video_id(request, item)
        if not video_id:
            return HttpResponseBadRequest("This content has no YouTube video.")
        try:
            response = requests.get(_youtube_thumbnail_url(video_id), timeout=10)
            response.raise_for_status()
            thumbnail.image = response.content
        except requests.RequestException as e:
            logger.warning(f"Could not fetch YouTube thumbnail for {video_id}: {e}")
            return HttpResponse(
                "Could not get the YouTube thumbnail. Try again later.", status=502
            )
    elif image_source == "none":
        thumbnail.image = None
    elif image_source != "keep":
        logger.warning(f"Invalid thumbnail image source: {image_source!r}")
        return HttpResponseBadRequest()

    thumbnail.background_color = background_color
    thumbnail.text = {
        "color": text_color,
        "size": text_size,
    }
    # Default text is left unsaved so the tile keeps following renames.
    if request.POST.get("use_default_text") != "true":
        thumbnail.text["text"] = text
    thumbnail.save()
    return HttpResponse(status=204)


def _thumbnail_image(item):
    thumbnail = getattr(item, "thumbnail", None)
    if thumbnail is None or thumbnail.image is None:
        return HttpResponse(status=404)
    response = HttpResponse(bytes(thumbnail.image), content_type="image/jpeg")
    # Image URLs carry a version, so a stored copy never goes stale.
    response["Cache-Control"] = "private, max-age=31536000, immutable"
    return response


@require_GET
@playlist_write_required
def playlist_thumbnail_editor(request, playlist):
    return _render_thumbnail_editor(
        request, playlist, reverse("save_playlist_thumbnail", args=[playlist.pk])
    )


@require_POST
@playlist_write_required
def save_playlist_thumbnail(request, playlist):
    return _save_thumbnail(request, playlist)


@require_GET
@content_write_required
def content_thumbnail_editor(request, content):
    return _render_thumbnail_editor(
        request, content, reverse("save_content_thumbnail", args=[content.pk])
    )


@require_POST
@content_write_required
def save_content_thumbnail(request, content):
    return _save_thumbnail(request, content)


@require_GET
@playlist_read_required
def playlist_thumbnail_image(request, playlist):
    return _thumbnail_image(playlist)


@require_GET
@content_read_required
def content_thumbnail_image(request, content):
    return _thumbnail_image(content)

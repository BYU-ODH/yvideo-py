"""Object-level permission decorators for the view layer.

Every decorator here resolves the object named in the URL, checks one predicate on
it, and hands the object to the view in place of its id. Views therefore cannot
reach an object they were not authorized for, which is what makes the checks
structural rather than remembered. test_view_permissions.py walks the URL registry
and asserts every view carries one of these or is on an explicit exempt list.

Ids belong in the URL rather than the request body for the same reason: a decorator
cannot read a JSON body without consuming it.
"""

from functools import wraps

from django.contrib import messages
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.html import format_html

from .models import Content
from .models import Overlay
from .models import Playlist
from .models import Subtitle
from .models import Track

# 403 for an object that exists but is not yours, everywhere. A 404 would leak less
# but makes every genuine bug indistinguishable from a permission problem, and the
# ids are sequential and enumerable anyway (#320).
FORBIDDEN_MESSAGE = "You do not have permission to do that."


def forbidden(message=FORBIDDEN_MESSAGE, content_type=None):
    """403 with `message` as the body.

    content_type is worth setting for endpoints whose client shows the body to the user:
    it lets that client tell a message we wrote from an error page Django rendered, which
    it otherwise cannot do and must not guess at.
    """
    return HttpResponseForbidden(message, content_type=content_type)


NO_ACCESS_PAGE_MESSAGE = (
    "You don't have access to that page. If you think you should, ask the "
    "instructor or person who shared the link to give you access."
)


def _is_page_navigation(request):
    return (
        request.method == "GET"
        and "HX-Request" not in request.headers
        and "text/html" in request.headers.get("Accept", "")
    )


def deny(request, message=FORBIDDEN_MESSAGE, page_message=None):
    """Refuse the request in a way that suits how it was made.

    People who followed a link or typed a URL are sent to their playlists with an
    explanation and places to get help, because a bare 403 page leaves them stranded.
    Requests made by our own scripts keep the short 403, which those scripts show inline.
    """
    if not _is_page_navigation(request):
        return forbidden(message)
    messages.warning(
        request,
        format_html(
            '{} For more help, see the <a href="{}">User Guide</a> or contact us '
            'through <button class="link-button" command="show-modal" '
            'commandfor="help-and-feedback-dialog">Help and Feedback</button>.',
            page_message or message,
            reverse("user_guide"),
        ),
    )
    return redirect("playlists")


def _object_permission_required(model, id_kwarg, predicate_name, check_name):
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            if id_kwarg not in kwargs:
                # Never a request problem: the route did not capture the id this
                # decorator needs, so it would otherwise look up pk=None and 404.
                raise ImproperlyConfigured(
                    f"{view_func.__name__} is wrapped in a decorator expecting "
                    f"<int:{id_kwarg}> in its URL, but the route did not capture it."
                )
            instance = get_object_or_404(model, pk=kwargs.pop(id_kwarg))
            if not getattr(instance, predicate_name)(request.user):
                return deny(request, page_message=NO_ACCESS_PAGE_MESSAGE)
            return view_func(request, instance, *args, **kwargs)

        _wrapped.permission_check = check_name
        return _wrapped

    return decorator


playlist_admin_required = _object_permission_required(
    Playlist, "playlist_id", "can_be_administered_by", "playlist_admin"
)
playlist_write_required = _object_permission_required(
    Playlist, "playlist_id", "can_be_edited_by", "playlist_write"
)
playlist_read_required = _object_permission_required(
    Playlist, "playlist_id", "can_be_viewed_by", "playlist_read"
)
content_write_required = _object_permission_required(
    Content, "content_id", "can_be_edited_by", "content_write"
)
content_read_required = _object_permission_required(
    Content, "content_id", "can_be_viewed_by", "content_read"
)
overlay_admin_required = _object_permission_required(
    Overlay, "overlay_id", "can_be_administered_by", "overlay_admin"
)
overlay_write_required = _object_permission_required(
    Overlay, "overlay_id", "can_be_edited_by", "overlay_write"
)
overlay_read_required = _object_permission_required(
    Overlay, "overlay_id", "can_be_read_by", "overlay_read"
)
subtitle_admin_required = _object_permission_required(
    Subtitle, "subtitle_id", "can_be_administered_by", "subtitle_admin"
)
subtitle_write_required = _object_permission_required(
    Subtitle, "subtitle_id", "can_be_edited_by", "subtitle_write"
)
subtitle_read_required = _object_permission_required(
    Subtitle, "subtitle_id", "can_be_read_by", "subtitle_read"
)


def track_write_required(view_func):
    """A track is editable exactly when its overlay is."""

    @wraps(view_func)
    def _wrapped(request, track_id, *args, **kwargs):
        track = get_object_or_404(Track, pk=track_id)
        if not track.overlay.can_be_edited_by(request.user):
            return deny(request, page_message=NO_ACCESS_PAGE_MESSAGE)
        return view_func(request, track, *args, **kwargs)

    _wrapped.permission_check = "track_write"
    return _wrapped


def lab_assistant_required(view_func):
    """For HLC staff tasks, such as granting resource access once proof is shown."""

    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not (request.user.is_superuser or request.user.is_lab_assistant):
            return deny(
                request,
                "Only lab assistants can do that.",
                page_message="That page is only for lab assistants.",
            )
        return view_func(request, *args, **kwargs)

    _wrapped.permission_check = "lab_assistant"
    return _wrapped


def checks_permission_inline(reason):
    """Mark a view whose object cannot be resolved by a decorator.

    The annotation views look their object up through ANNOTATION_MODELS by a type
    string in the URL, so there is no single model for a decorator to fetch. They
    check the owning overlay themselves; this records that for the registry
    test rather than letting them look unprotected.
    """

    def decorator(view_func):
        view_func.permission_check = f"inline: {reason}"
        return view_func

    return decorator


def instructor_required(view_func):
    """For views that create objects, where there is no object to check yet."""

    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_instructor:
            return deny(
                request,
                "Only instructors can do that.",
                page_message="That page is only for instructors.",
            )
        return view_func(request, *args, **kwargs)

    _wrapped.permission_check = "instructor"
    return _wrapped

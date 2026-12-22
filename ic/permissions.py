"""Permission decorators for International Cinema views, in core.permissions' style.

Each checks one predicate and records `permission_check` for the URL-registry test.
IC editors are trusted with every film, so nothing here needs access to a resource.
"""

from functools import wraps

from django.shortcuts import get_object_or_404

from core.permissions import forbidden

from .models import ICUpload


def ic_editor_required(view_func):
    """Every IC editor may manage every program, so IC views need only the role."""

    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_ic_editor:
            return forbidden("Only International Cinema editors can do that.")
        return view_func(request, *args, **kwargs)

    _wrapped.permission_check = "ic_editor"
    return _wrapped


def ic_upload_owner_required(view_func):
    """Continuing an upload: the uploader (or a superuser)."""

    @wraps(view_func)
    def _wrapped(request, upload_id, *args, **kwargs):
        upload = get_object_or_404(ICUpload, pk=upload_id)
        user = request.user
        if not (
            user.is_ic_editor and (upload.owner_id == user.pk or user.is_superuser)
        ):
            return forbidden("This upload belongs to someone else.")
        return view_func(request, upload, *args, **kwargs)

    _wrapped.permission_check = "ic_upload_owner"
    return _wrapped

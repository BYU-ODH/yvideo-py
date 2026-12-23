"""IC management on production: standard Y-Video pages."""

from datetime import timedelta
import json
import shutil

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import NON_FIELD_ERRORS
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse
from django.http import HttpResponseBadRequest
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.shortcuts import redirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET
from django.views.decorators.http import require_http_methods
from django.views.decorators.http import require_POST
import reversion

from core.middleware import keep_form_on_back
from core.models import Content
from core.models import Playlist
from core.models import Resource
from core.utils import normalize_whitespace
from core.views import _search_resources

from . import readiness
from .films import add_to_playlist
from .films import grant_access
from .forms import ICAddToPlaylistForm
from .forms import ICFilmForm
from .forms import ICFilmUploadForm
from .forms import ICProgramForm
from .forms import ICProgramItemForm
from .forms import ICVideoUploadForm
from .jobs import UNUSED_VIDEO_GRACE
from .jobs import release_blockers
from .models import CHECK_INTERVAL_SECONDS
from .models import ICBoothReport
from .models import ICProgram
from .models import ICProgramItem
from .models import ICUpload
from .models import MediaJob
from .permissions import ic_editor_required
from .permissions import ic_upload_owner_required
from .sync.bundle import build_bundle

# Free space an upload needs: the .part itself, plus headroom for the SD file.
UPLOAD_SPACE_FACTOR = 1.2
# The upload page slices files into chunks of this size; each is one PUT.
UPLOAD_CHUNK_BYTES = 16 * 1024 * 1024


def ic_trail(*crumbs):
    return [
        {"label": label, "url": url}
        for label, url in (
            ("International Cinema", reverse("ic_manage_dashboard")),
            *crumbs,
        )
    ]


def _record(request, program, comment):
    reversion.set_user(getattr(request, "original_user", request.user))
    reversion.set_comment(comment)
    # Every revision holds the whole program with its items, so reorders (queryset
    # updates) and deletes are in the history too.
    reversion.add_to_revision(program)


def _program_row(program):
    problems = readiness.program_problems(program)
    return {
        "program": program,
        "problems": problems,
        "status": readiness.rollup(problems),
    }


@require_GET
@ic_editor_required
def dashboard(request):
    today = timezone.localdate()
    programs = list(ICProgram.objects.filter(end_date__gte=today - timedelta(days=30)))
    booth = ICBoothReport.get()
    jobs = MediaJob.objects.order_by("-created_at")[:10]

    def rows(programs):
        return [_program_row(p) for p in programs]

    return render(
        request,
        "ic/manage/dashboard.html",
        {
            "breadcrumbs": ic_trail(),
            "active": rows(p for p in programs if p.is_active(today)),
            "upcoming": rows(p for p in programs if p.is_upcoming(today)),
            "past": [{"program": p} for p in programs if p.is_past(today)],
            "booth": booth,
            "matches": booth.applied_manifest_hash == build_bundle()[1],
            "in_contact": booth.checked_in_recently(),
            "check_interval": CHECK_INTERVAL_SECONDS,
            "jobs": jobs,
            # The job list refreshes itself only while there's progress to show.
            "jobs_pending": any(job.is_pending for job in jobs),
        },
    )


# ---------------------------------------------------------------------------
# Programs
# ---------------------------------------------------------------------------


@require_http_methods(["GET", "POST"])
@ic_editor_required
@keep_form_on_back
def program_new(request):
    today = timezone.localdate()
    form = ICProgramForm(
        request.POST or None, initial={"start_date": today, "end_date": today}
    )
    if not form.is_valid():
        return render(
            request,
            "ic/manage/program_new.html",
            {"form": form, "breadcrumbs": ic_trail(("New program", None))},
            status=400 if form.is_bound else 200,
        )
    with transaction.atomic(), reversion.create_revision():
        program = form.save()
        _record(request, program, "Created IC program")
    messages.success(
        request, f'Program "{program.name}" created. Now add what it shows.'
    )
    return redirect("ic_program_edit", program.pk)


def _available_contents():
    return (
        Content.objects.filter(playlist__is_ic=True)
        .select_related("playlist", "resource")
        .order_by("playlist__name", "title")
    )


def _available_videos():
    """Slideshows and trailers production still has, each as its newest program item."""
    items = (
        ICProgramItem.objects.filter(video__isnull=False)
        .select_related("program", "video")
        .order_by("pk")
    )
    newest = {item.video_id: item for item in items}.values()
    return sorted(
        (item for item in newest if item.video.bytes_on_this_server),
        key=lambda item: item.title.casefold(),
    )


def _item_row(item, form=None):
    problems = readiness.item_problems(item)
    return {
        "item": item,
        "form": form or ICProgramItemForm(instance=item, prefix=f"item-{item.pk}"),
        "problems": problems,
        "status": readiness.rollup(problems),
    }


def _program_edit_context(program, item_form=None):
    rows = [
        _item_row(item, item_form if item_form and item_form.instance == item else None)
        for item in program.ordered_items()
    ]
    uploads = program.uploads.exclude(status=ICUpload.Status.DONE)
    # An empty program isn't ready (readiness.program_problems).
    status = (
        readiness.rollup([p for row in rows for p in row["problems"]])
        if rows
        else readiness.ERROR
    )
    return {
        "program": program,
        "form": ICProgramForm(instance=program),
        "rows": rows,
        "status": status,
        "available_contents": _available_contents(),
        "available_videos": _available_videos(),
        "uploads": uploads,
        "uploads_processing": sum(
            upload.status == ICUpload.Status.PROCESSING for upload in uploads
        ),
        "upload_form": ICVideoUploadForm(auto_id="ic-upload-%s"),
        "chunk_bytes": UPLOAD_CHUNK_BYTES,
        "retention_days": settings.IC_VIDEO_RETENTION_DAYS,
        "unused_days": UNUSED_VIDEO_GRACE.days,
        "breadcrumbs": ic_trail((program.name, None)),
    }


@require_http_methods(["GET", "POST"])
@ic_editor_required
def program_edit(request, program_id):
    program = get_object_or_404(ICProgram, pk=program_id)
    if "checking" in request.GET:
        # The page polls while uploads are checked; it needs nothing until one finishes.
        processing = program.uploads.filter(status=ICUpload.Status.PROCESSING)
        if request.GET["checking"] == str(processing.count()):
            return HttpResponse(status=204)
    if request.method == "GET":
        return render(
            request, "ic/manage/program_edit.html", _program_edit_context(program)
        )
    form = ICProgramForm(request.POST, instance=program)
    if not form.is_valid():
        reasons = [
            error if name == NON_FIELD_ERRORS else f"{form[name].label}: {error}"
            for name, errors in form.errors.items()
            for error in errors
        ]
        return HttpResponseBadRequest(" ".join(reasons), content_type="text/plain")
    with transaction.atomic(), reversion.create_revision():
        form.save()
        _record(request, program, "Updated IC program")
    return HttpResponse(status=204)


@require_POST
@ic_editor_required
def program_delete(request, program_id):
    program = get_object_or_404(ICProgram, pk=program_id)
    name = program.name
    with transaction.atomic(), reversion.create_revision():
        _record(request, program, "Deleted IC program")
        program.delete()
    messages.success(request, f'Program "{name}" deleted.')
    return redirect("ic_manage_dashboard")


def _program_item(program, item_id):
    return get_object_or_404(ICProgramItem, pk=item_id, program=program)


@require_POST
@ic_editor_required
def item_add(request, program_id):
    program = get_object_or_404(ICProgram, pk=program_id)
    content = get_object_or_404(
        Content.objects.filter(playlist__is_ic=True), pk=request.POST.get("content_id")
    )
    mode = request.POST.get("mode", ICProgramItem.Mode.ONCE)
    if mode not in ICProgramItem.Mode.values:
        return HttpResponseBadRequest("Unknown mode.")
    position = program.items.count()
    # VTT is the preferred kind of subtitles; a content without a default track is
    # most likely an announcement or has burned-in subtitles, which the editor sets.
    subtitles = (
        ICProgramItem.Subtitles.VTT
        if content.default_subtitle_track_id
        else ICProgramItem.Subtitles.NONE
    )
    with transaction.atomic(), reversion.create_revision():
        ICProgramItem.objects.create(
            program=program,
            content=content,
            position=position,
            mode=mode,
            subtitles=subtitles,
        )
        _record(request, program, "Added IC program item")
    return redirect("ic_program_edit", program.pk)


@require_POST
@ic_editor_required
def video_item_add(request, program_id):
    """Show another program's slideshow or trailer in this one too."""
    program = get_object_or_404(ICProgram, pk=program_id)
    source = get_object_or_404(
        ICProgramItem, pk=request.POST.get("item_id"), video__isnull=False
    )
    mode = request.POST.get("mode")
    if mode not in ICProgramItem.Mode.values:
        return HttpResponseBadRequest("Unknown mode.")
    if not source.video.bytes_on_this_server:
        messages.error(request, f'"{source.title}" has been deleted. Upload it again.')
        return redirect("ic_program_edit", program.pk)
    with transaction.atomic(), reversion.create_revision():
        ICProgramItem.objects.create(
            program=program,
            video=source.video,
            title=source.title,
            position=program.items.count(),
            mode=mode,
            subtitles=ICProgramItem.Subtitles.NONE,
        )
        _record(request, program, "Added IC slideshow or trailer")
    return redirect("ic_program_edit", program.pk)


@require_POST
@ic_editor_required
def disc_item_add(request, program_id):
    """Add a DVD or Blu-ray, which the projectionist plays on the booth's disc player."""
    program = get_object_or_404(ICProgram, pk=program_id)
    title = normalize_whitespace(request.POST.get("title", ""))[:255]
    if not title:
        return HttpResponseBadRequest("Enter the film's title.")
    with transaction.atomic(), reversion.create_revision():
        ICProgramItem.objects.create(
            program=program,
            title=title,
            position=program.items.count(),
            subtitles=ICProgramItem.Subtitles.NONE,
        )
        _record(request, program, "Added DVD/Blu-ray")
    return redirect("ic_program_edit", program.pk)


@require_POST
@ic_editor_required
def item_update(request, program_id, item_id):
    program = get_object_or_404(ICProgram, pk=program_id)
    item = _program_item(program, item_id)
    form = ICProgramItemForm(request.POST, instance=item, prefix=f"item-{item.pk}")
    if not form.is_valid():
        # Status 200, because htmx doesn't swap in error responses.
        return render(
            request,
            "ic/manage/program_edit.html",
            _program_edit_context(program, item_form=form),
        )
    with transaction.atomic(), reversion.create_revision():
        form.save()
        _record(request, program, "Updated IC program item")
    # The program page posts here as soon as a setting changes (htmx follows the
    # redirect and swaps in the item and the page header, with fresh readiness); without
    # JavaScript the item form has a Save button.
    return redirect("ic_program_edit", program.pk)


@require_POST
@ic_editor_required
def item_delete(request, program_id, item_id):
    program = get_object_or_404(ICProgram, pk=program_id)
    item = _program_item(program, item_id)
    with transaction.atomic(), reversion.create_revision():
        item.delete()
        program.renumber_items()
        _record(request, program, "Removed IC program item")
    return redirect("ic_program_edit", program.pk)


@require_POST
@ic_editor_required
def item_move(request, program_id, item_id):
    """Reorder: move one item up or down."""
    program = get_object_or_404(ICProgram, pk=program_id)
    item = _program_item(program, item_id)
    items = list(program.items.order_by("position", "id"))
    index = items.index(item)
    target = index - 1 if request.POST.get("direction") == "up" else index + 1
    if 0 <= target < len(items):
        items[index], items[target] = items[target], items[index]
        with transaction.atomic(), reversion.create_revision():
            for position, each in enumerate(items):
                if each.position != position:
                    ICProgramItem.objects.filter(pk=each.pk).update(position=position)
            _record(request, program, "Reordered IC program items")
    return redirect("ic_program_edit", program.pk)


# ---------------------------------------------------------------------------
# Resources and projection masters
# ---------------------------------------------------------------------------


def _ic_resources():
    """Films IC works with: used by an IC content, with a master, or being uploaded."""
    ic_resource_ids = Content.objects.filter(playlist__is_ic=True).values_list(
        "resource_id", flat=True
    )
    return Resource.objects.filter(
        Q(pk__in=ic_resource_ids)
        | Q(resource_files__is_projection_file=True)
        | Q(ic_uploads__isnull=False)
    ).distinct()


def _playlists_to_join(resource, transcode, processing_upload):
    """The playlists a film joins once its upload is checked and its SD file is made."""
    ids = []
    if transcode and transcode.is_pending:
        ids += transcode.payload.get("playlist_ids") or []
    if processing_upload:
        ids.append(processing_upload.playlist_id)
    return Playlist.objects.filter(pk__in=ids).exclude(contents__resource=resource)


def _resource_rows(resources):
    rows = []
    for resource in resources:
        master = resource.resource_files.filter(is_projection_file=True).first()
        derived = master.derivatives.first() if master else None
        transcode = (
            MediaJob.objects.filter(kind=MediaJob.Kind.TRANSCODE, resource_file=master)
            .order_by("-created_at")
            .first()
            if master
            else None
        )
        processing_upload = resource.ic_uploads.filter(
            status=ICUpload.Status.PROCESSING
        ).first()
        ic_contents = Content.objects.filter(resource=resource, playlist__is_ic=True)
        rows.append(
            {
                "resource": resource,
                "master": master,
                "derived": derived,
                "transcode": transcode,
                "release_blockers": release_blockers(master) if master else [],
                "uploads": resource.ic_uploads.exclude(status=ICUpload.Status.DONE)[:3],
                "ic_contents": ic_contents,
                "contents_not_on_sd": [
                    c
                    for c in ic_contents
                    if derived and c.resource_file_id != derived.pk
                ],
                "processing": bool(
                    processing_upload or (transcode and transcode.is_pending)
                ),
                "joining": _playlists_to_join(resource, transcode, processing_upload),
            }
        )
    return rows


@require_GET
@ic_editor_required
def resources(request):
    rows = _resource_rows(_ic_resources().order_by("name"))
    return render(
        request,
        "ic/manage/resources.html",
        {
            "rows": rows,
            "processing": any(row["processing"] for row in rows),
            "breadcrumbs": ic_trail(("Films and masters", None)),
        },
    )


@require_http_methods(["GET", "POST"])
@ic_editor_required
@keep_form_on_back
def film_add(request):
    """Find a film in Y-Video, or describe a new one. Either way, its upload comes next."""
    query = normalize_whitespace(request.GET.get("q", ""))
    form = ICFilmForm(request.POST or None, initial={"name": query})
    if form.is_valid():
        film = form.save(commit=False)
        film.media_type = Resource.MediaType.VIDEO
        film.physical_copy_exists = True
        film.requester_username = request.user.username
        film.save()
        return redirect("ic_projection_upload", film.pk)
    results = [
        resource
        for resource in (_search_resources(request.user, query) if query else [])
        if resource.media_type != Resource.MediaType.AUDIO
    ]
    return render(
        request,
        "ic/manage/film_add.html",
        {
            "query": query,
            "results": results,
            "form": form,
            "breadcrumbs": ic_trail(
                ("Films and masters", reverse("ic_manage_resources")),
                ("Add a film", None),
            ),
        },
        status=400 if form.is_bound else 200,
    )


@require_POST
@ic_editor_required
def resource_use_sd(request, resource_id):
    resource = get_object_or_404(Resource, pk=resource_id)
    master = resource.resource_files.filter(is_projection_file=True).first()
    derived = master.derivatives.first() if master else None
    if derived is None:
        messages.error(request, "There's no SD file made from the master yet.")
        return redirect("ic_manage_resources")
    count = (
        Content.objects.filter(resource=resource, playlist__is_ic=True)
        .exclude(resource_file=derived)
        .update(resource_file=derived)
    )
    messages.success(
        request,
        f"{count} IC playlist video{' now uses' if count == 1 else 's now use'} the "
        "SD file made from the master. Check that "
        "existing overlays still line up if the old file came from a different source.",
    )
    return redirect("ic_manage_resources")


def _in_ic_playlist(resource):
    return Content.objects.filter(resource=resource, playlist__is_ic=True).exists()


def _film_upload_page(request, resource, add_form=None):
    master = resource.resource_files.filter(is_projection_file=True).first()
    derived = master.derivatives.first() if master else None
    initial = {}
    if master:
        initial = {
            "audio_language": master.audio_language_id,
            "burned_in_subtitles_language": master.burned_in_subtitles_language_id,
        }
    form = ICFilmUploadForm(
        user=request.user,
        in_playlist=_in_ic_playlist(resource),
        initial=initial,
        auto_id="ic-upload-%s",
    )
    if derived and add_form is None:
        add_form = ICAddToPlaylistForm(user=request.user, auto_id="ic-add-%s")
    page_title = f"{'Manage film' if master else 'Upload master'}: {resource}"
    return render(
        request,
        "ic/manage/projection_upload.html",
        {
            "page_title": page_title,
            "resource": resource,
            "master": master,
            "form": form,
            "add_form": add_form,
            "has_playlists": form.fields["playlist"].queryset.exists(),
            "chunk_bytes": UPLOAD_CHUNK_BYTES,
            "breadcrumbs": ic_trail(
                ("Films and masters", reverse("ic_manage_resources")),
                (page_title, None),
            ),
        },
        status=400 if add_form is not None and add_form.is_bound else 200,
    )


@require_GET
@ic_editor_required
def projection_upload_page(request, resource_id):
    return _film_upload_page(request, get_object_or_404(Resource, pk=resource_id))


@require_POST
@ic_editor_required
def film_add_to_playlist(request, resource_id):
    """Put a film that already has its SD file in a playlist; there's nothing to upload."""
    resource = get_object_or_404(Resource, pk=resource_id)
    sd_file = get_object_or_404(
        resource.resource_files, derived_from__is_projection_file=True
    )
    form = ICAddToPlaylistForm(request.POST, user=request.user, auto_id="ic-add-%s")
    if not form.is_valid():
        return _film_upload_page(request, resource, form)
    playlist = form.cleaned_data["playlist"]
    with transaction.atomic():
        grant_access(resource, request.user, playlist.owner)
        content = add_to_playlist(sd_file, playlist)
    if content.resource_file_id == sd_file.pk:
        messages.success(request, f'"{content.title}" is in {playlist.name}.')
    else:
        messages.warning(
            request,
            f'"{content.title}" was already in {playlist.name}, but it uses a file that '
            "wasn't made from the master. You can switch it under Films and masters.",
        )
    return redirect("playlist_info", playlist.pk)


def _upload_json(upload):
    return {
        "id": str(upload.pk),
        "filename": upload.filename,
        "expected_size": upload.expected_size,
        "received_bytes": upload.received_bytes,
        "status": upload.status,
        "chunk_url": reverse("ic_upload_chunk", args=[upload.pk]),
        "finalize_url": reverse("ic_upload_finalize", args=[upload.pk]),
    }


def _form_error_text(form):
    return " ".join(
        f"{form.fields[name].label or name.replace('_', ' ').capitalize()}: {error}"
        for name, errors in form.errors.items()
        for error in errors
    )


def _upload_request(request):
    """The JSON an upload page posts to start: the file, and the page's form."""
    try:
        data = json.loads(request.body)
        return str(data["filename"])[:255], int(data["size"]), data["form"]
    except (ValueError, KeyError, TypeError):
        return None


@require_POST
@ic_editor_required
def upload_create(request, resource_id):
    resource = get_object_or_404(Resource, pk=resource_id)
    parsed = _upload_request(request)
    if parsed is None:
        return HttpResponseBadRequest("Expected a filename, a size and a form.")
    filename, size, data = parsed
    form = ICFilmUploadForm(
        data, user=request.user, in_playlist=_in_ic_playlist(resource)
    )
    if not form.is_valid():
        return HttpResponseBadRequest(_form_error_text(form))
    playlist = form.cleaned_data["playlist"]
    response = _start_upload(
        request.user,
        filename,
        size,
        {"resource": resource},
        {
            name: form.cleaned_data[name]
            for name in ("playlist", "audio_language", "burned_in_subtitles_language")
        },
    )
    if response.status_code < 400:
        grant_access(resource, request.user, *([playlist.owner] if playlist else []))
    return response


@require_POST
@ic_editor_required
def video_upload_create(request, program_id):
    program = get_object_or_404(ICProgram, pk=program_id)
    parsed = _upload_request(request)
    if parsed is None:
        return HttpResponseBadRequest("Expected a filename, a size and a form.")
    filename, size, data = parsed
    form = ICVideoUploadForm(data)
    if not form.is_valid():
        return HttpResponseBadRequest(_form_error_text(form))
    return _start_upload(
        request.user, filename, size, {"program": program}, form.cleaned_data
    )


def _start_upload(user, filename, size, target, details):
    if size <= 0:
        return HttpResponseBadRequest("The file is empty.")
    if not filename.lower().endswith((".mp4", ".m4v")):
        return HttpResponseBadRequest("The file must be an .mp4 or .m4v.")

    # Resume an unfinished upload of the same file instead of starting over.
    existing = ICUpload.objects.filter(
        **target,
        owner=user,
        filename=filename,
        expected_size=size,
        status=ICUpload.Status.UPLOADING,
    ).first()
    if existing is not None and existing.part_path.exists():
        for name, value in details.items():
            setattr(existing, name, value)
        existing.save()
        return JsonResponse(_upload_json(existing))

    root = settings.IC_PROJECTION_ROOT
    root.mkdir(parents=True, exist_ok=True)
    needed = int(size * UPLOAD_SPACE_FACTOR)
    free = shutil.disk_usage(root).free
    if free < needed:
        return HttpResponse(
            f"Not enough space on the server: {free / 1e9:.1f} GB free, about "
            f"{needed / 1e9:.1f} GB needed. Ask an administrator to free space.",
            status=507,
            content_type="text/plain",
        )
    upload = ICUpload.objects.create(
        **target, **details, owner=user, filename=filename, expected_size=size
    )
    upload.part_path.parent.mkdir(parents=True, exist_ok=True)
    upload.part_path.touch()
    return JsonResponse(_upload_json(upload), status=201)


@require_http_methods(["PUT"])
@ic_upload_owner_required
def upload_chunk(request, upload):
    if upload.status != ICUpload.Status.UPLOADING:
        return HttpResponse("This upload is no longer accepting data.", status=409)
    try:
        offset = int(request.GET["offset"])
    except (KeyError, ValueError):
        return HttpResponseBadRequest("Missing ?offset=.")
    part = upload.part_path
    current = part.stat().st_size if part.exists() else 0
    if offset != current:
        return JsonResponse(
            {"error": "offset mismatch", "received_bytes": current}, status=409
        )
    written = 0
    # request.read() streams the body; request.body would load it into memory and
    # trip DATA_UPLOAD_MAX_MEMORY_SIZE.
    with open(part, "ab") as handle:
        while True:
            chunk = request.read(1024 * 1024)
            if not chunk:
                break
            if current + written + len(chunk) > upload.expected_size:
                handle.truncate(current)
                return HttpResponseBadRequest(
                    "More data than the file's declared size."
                )
            handle.write(chunk)
            written += len(chunk)
    # Touch updated_at: idle uploads are cleaned up after a week.
    upload.save(update_fields=["updated_at"])
    return JsonResponse({"received_bytes": current + written})


@require_POST
@ic_upload_owner_required
def upload_finalize(request, upload):
    if upload.status != ICUpload.Status.UPLOADING:
        return JsonResponse(_upload_json(upload))
    size = upload.part_path.stat().st_size if upload.part_path.exists() else 0
    if size != upload.expected_size:
        return JsonResponse(
            {
                "error": f"Received {size} of {upload.expected_size} bytes.",
                "received_bytes": size,
            },
            status=409,
        )
    upload.status = ICUpload.Status.PROCESSING
    upload.save(update_fields=["status", "updated_at"])
    MediaJob.objects.create(
        kind=MediaJob.Kind.INGEST, payload={"upload_id": str(upload.pk)}
    )
    if upload.program_id:
        message = (
            f"{upload.filename} received. It joins the program once it has been "
            "checked, which may take a while if a film is being processed."
        )
    elif upload.playlist:
        message = (
            f"{upload.filename} received. It may take a while before the film appears "
            f"in {upload.playlist.name}: the file is checked, then an SD copy is made "
            "from it. You can leave this page; the film is added by itself."
        )
    else:
        message = (
            f"{upload.filename} received. It is checked, then a new SD file is made "
            "from it, which may take a while."
        )
    messages.success(request, message)
    return JsonResponse(_upload_json(upload))

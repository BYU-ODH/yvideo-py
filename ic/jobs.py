"""Handlers for MediaJob, run by `manage.py process_media_jobs` on production."""

from datetime import timedelta
import logging
import os
from pathlib import Path
import time
import uuid

from django.conf import settings
from django.db import transaction
from django.utils import timezone
import reversion

from core.models import PROJECTION_FILE_PREFIX
from core.models import Content
from core.models import Playlist
from core.models import ResourceFile
from core.models import projection_file_name

from . import media
from .films import add_to_playlist
from .models import ICBoothReport
from .models import ICProgramItem
from .models import ICUpload
from .models import ICVideo
from .models import MediaJob
from .sync.bundle import file_xxh64

logger = logging.getLogger(__name__)

ABANDONED_UPLOAD_AGE = timedelta(days=7)
# Time to undo removing a slideshow or trailer from its only program.
UNUSED_VIDEO_GRACE = timedelta(days=4)


class JobFailed(Exception):
    """A job that cannot succeed; the message is shown to IC editors."""


def _set_progress(job, fraction):
    """Record a running job's progress, at most every 2 seconds."""
    now = time.monotonic()
    if now - getattr(job, "_progress_saved_at", 0.0) < 2 and fraction < 1:
        return
    job._progress_saved_at = now
    MediaJob.objects.filter(pk=job.pk).update(progress=round(fraction, 4))


# ---------------------------------------------------------------------------
# Ingest: an uploaded .part becomes a projection master, or a slideshow or trailer
# ---------------------------------------------------------------------------


def ingest(job):
    """Probe, hash and store an upload: a film's master, which then gets an SD file, or a
    slideshow or trailer, which goes straight into its program.

    Whatever goes wrong, the upload is marked failed with the reason and its bytes are
    deleted. The bytes move into place (a rename within IC_PROJECTION_ROOT) as the last
    step of the transaction, so a failure never leaves a half-made master behind, and
    the previous master's bytes are deleted only after the commit.
    """
    upload = (
        ICUpload.objects.select_related("resource", "program", "owner")
        .filter(pk=job.payload["upload_id"])
        .first()
    )
    if upload is None:
        raise JobFailed("The program or film this was uploaded for has been deleted.")
    if upload.status == ICUpload.Status.DONE:
        # The worker stopped after storing the file, before recording the job's success.
        return "Already stored."
    try:
        return _ingest(upload)
    except Exception as exc:
        upload.status = ICUpload.Status.FAILED
        upload.error = (
            str(exc) if isinstance(exc, JobFailed) else f"Unexpected error: {exc}"
        )
        upload.save(update_fields=["status", "error", "updated_at"])
        upload.part_path.unlink(missing_ok=True)
        raise


def _move_into_place(part, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    os.replace(part, destination)


def _unfinished_work(master):
    """What a master's unfinished transcodes had left to do, for a new one to take over:
    (SD files to replace, playlists to join). Any still queued are dropped."""
    if master.derivatives.exists():
        return [], []
    unfinished = MediaJob.objects.filter(
        kind=MediaJob.Kind.TRANSCODE, resource_file=master
    ).exclude(status=MediaJob.Status.SUCCEEDED)
    replaces, playlists = [], []
    for job in unfinished:
        replaces += job.payload.get("replaces_file_ids") or []
        playlists += job.payload.get("playlist_ids") or []
    unfinished.filter(status=MediaJob.Status.QUEUED).delete()
    return replaces, playlists


def _queue_transcode(master, replaces, playlists):
    MediaJob.objects.create(
        kind=MediaJob.Kind.TRANSCODE,
        resource_file=master,
        payload={
            "master_id": master.pk,
            "replaces_file_ids": replaces,
            "playlist_ids": playlists,
        },
    )


def _delete_video(video):
    # The row first: a program that just listed the video again stops its deletion.
    video.delete()
    video.file.storage.delete(video.file.name)


def _ingest(upload):
    part = upload.part_path
    if not part.exists():
        raise JobFailed(
            "The uploaded data is missing on the server; please upload again."
        )
    try:
        probe = media.probe(part)
    except media.MediaError as exc:
        raise JobFailed(str(exc)) from exc

    checksum = file_xxh64(part)
    if upload.program_id:
        return _ingest_video(upload, probe, checksum)
    resource = upload.resource
    playlist_ids = [upload.playlist_id] if upload.playlist_id else []
    video = ICVideo.objects.filter(checksum=checksum).first()
    if video is not None:
        item = video.items.select_related("program").first()
        if item is not None:
            raise JobFailed(
                f'This file is the slideshow or trailer "{item.title}" in '
                f"{item.program.name}. Remove it there first."
            )
        _delete_video(video)
    existing = ResourceFile.objects.filter(checksum=checksum).first()
    if existing is not None:
        if not (existing.is_projection_file and existing.resource_id == resource.pk):
            raise JobFailed(
                f"A file with the same content already exists: {existing.file.name}."
            )
        # The same master again: keep its row, so the booth's copy, its media URL and
        # derivative links all stay valid. This restores a released master, and
        # retries a transcode that failed.
        with transaction.atomic():
            existing.master_released_at = None
            existing.audio_language = upload.audio_language
            existing.burned_in_subtitles_language = upload.burned_in_subtitles_language
            existing.save()
            upload.status = ICUpload.Status.DONE
            upload.save(update_fields=["status", "updated_at"])
            derived = existing.derivatives.first()
            if derived is None:
                replaces, playlists = _unfinished_work(existing)
                _queue_transcode(existing, replaces, playlists + playlist_ids)
            else:
                derived.audio_language = existing.audio_language
                derived.burned_in_subtitles_language = (
                    existing.burned_in_subtitles_language
                )
                derived.save()
                if upload.playlist_id:
                    add_to_playlist(derived, upload.playlist)
            _move_into_place(part, Path(existing.file.path))
        return f"Stored master {existing.pk} again."

    size = part.stat().st_size
    master = ResourceFile(
        resource=resource,
        is_projection_file=True,
        version=f"ic-master-{checksum[:8]}",
        checksum=checksum,
        checksum_at=timezone.now(),
        size_bytes=size,
        full_video=True,
        audio_language=upload.audio_language,
        burned_in_subtitles_language=upload.burned_in_subtitles_language,
    )
    probe.apply_to(master)
    # The name contains the checksum, so it can't collide with the previous master.
    master.file.name = projection_file_name(resource.pk, checksum, upload.filename)
    with transaction.atomic():
        previous = ResourceFile.objects.filter(
            resource=resource, is_projection_file=True
        ).first()
        replaced_ids = []
        if previous is not None:
            replaced_ids, waiting_playlist_ids = _unfinished_work(previous)
            replaced_ids += previous.derivatives.values_list("pk", flat=True)
            playlist_ids = waiting_playlist_ids + playlist_ids
            previous.delete()
        master.save()
        upload.status = ICUpload.Status.DONE
        upload.save(update_fields=["status", "updated_at"])
        _queue_transcode(master, replaced_ids, playlist_ids)
        _move_into_place(part, Path(master.file.storage.path(master.file.name)))
    return f"Created master {master.pk} ({size} bytes)."


def _ingest_video(upload, probe, checksum):
    """Add an uploaded slideshow or trailer to the end of its program."""
    part = upload.part_path
    if ResourceFile.objects.filter(checksum=checksum).exists():
        raise JobFailed(
            "This file is already in Y-Video as a film. Add it from an IC playlist."
        )
    # The same trailer can be in several programs.
    video = ICVideo.objects.filter(checksum=checksum).first()
    with transaction.atomic(), reversion.create_revision():
        if video is None:
            extension = Path(upload.filename).suffix.lower()
            video = ICVideo(
                checksum=checksum,
                size_bytes=part.stat().st_size,
                file=f"{PROJECTION_FILE_PREFIX}videos/{checksum}{extension}",
            )
            probe.apply_to(video)
            video.save()
        ICProgramItem.objects.create(
            program=upload.program,
            video=video,
            title=upload.title,
            mode=upload.mode,
            position=upload.program.items.count(),
            subtitles=ICProgramItem.Subtitles.NONE,
        )
        if upload.owner:
            reversion.set_user(upload.owner)
        reversion.set_comment("Uploaded IC slideshow or trailer")
        reversion.add_to_revision(upload.program)
        upload.status = ICUpload.Status.DONE
        upload.save(update_fields=["status", "updated_at"])
        _move_into_place(part, Path(video.file.path))
    return f"Added {upload.title} to {upload.program.name}."


# ---------------------------------------------------------------------------
# Transcode: master → SD editing file on the same timeline
# ---------------------------------------------------------------------------


def transcode(job):
    master = ResourceFile.objects.select_related("resource").get(
        pk=job.payload["master_id"]
    )
    if not master.bytes_on_this_server:
        raise JobFailed(
            "The master's bytes are not on this server; re-upload it first."
        )
    source = Path(master.file.path)
    master_probe = media.probe(source)

    version = f"ic-sd-{master.checksum[:8]}"
    relative = f"{master.resource_id}/{version}.mp4"
    final_path = Path(settings.MEDIA_ROOT) / relative
    temp_path = final_path.with_name(f".{final_path.stem}.{uuid.uuid4().hex}.mp4")
    try:
        try:
            media.transcode_sd(
                source,
                temp_path,
                duration_seconds=master_probe.duration_seconds,
                on_progress=lambda fraction: _set_progress(job, fraction),
            )
            derived_probe = media.probe(temp_path)
            media.assert_same_timeline(master_probe, derived_probe)
        except media.MediaError as exc:
            raise JobFailed(str(exc)) from exc
        checksum = file_xxh64(temp_path)
        with transaction.atomic():
            derived = ResourceFile.objects.filter(
                resource=master.resource, version=version
            ).first()
            if derived is None:
                derived = ResourceFile(resource=master.resource, version=version)
            elif derived.file and derived.file.name != relative:
                derived.file.delete(save=False)
            final_path.parent.mkdir(parents=True, exist_ok=True)
            os.replace(temp_path, final_path)
            derived.file.name = relative
            derived.checksum = checksum
            derived.checksum_at = timezone.now()
            derived.derived_from = master
            derived.size_bytes = final_path.stat().st_size
            derived.audio_language = master.audio_language
            derived.burned_in_subtitles_language = master.burned_in_subtitles_language
            derived_probe.apply_to(derived)
            derived.save()

            # Contents on the replaced master's SD files move to the new one, and the
            # old SD files go: nothing else uses them.
            replaced_ids = job.payload.get("replaces_file_ids") or []
            Content.objects.filter(resource_file_id__in=replaced_ids).update(
                resource_file=derived
            )
            ResourceFile.objects.filter(pk__in=replaced_ids).exclude(
                pk=derived.pk
            ).delete()

            for playlist in Playlist.objects.filter(
                pk__in=job.payload.get("playlist_ids") or []
            ):
                add_to_playlist(derived, playlist)
    finally:
        # A failed or interrupted transcode leaves no partial file in MEDIA_ROOT.
        temp_path.unlink(missing_ok=True)
    release_if_ready(master)
    return (
        f"Created SD file {derived.pk} ({derived_probe.width}x{derived_probe.height})."
    )


# ---------------------------------------------------------------------------
# Release: delete production's copy once the booth holds a verified one
# ---------------------------------------------------------------------------


def release_blockers(master):
    """Why production must keep this master's bytes; empty when it may release them."""
    blockers = []
    if master.master_released_at:
        return ["already released"]
    if not master.derivatives.exists():
        blockers.append("the SD transcode has not finished")
    if not ICBoothReport.get().holds_verified_copy(master):
        blockers.append("the booth has not verified its copy yet")
    return blockers


def release_if_ready(master):
    """Delete production's copy of a master once nothing blocks it (see release_blockers)."""
    with transaction.atomic():
        master = ResourceFile.objects.select_for_update().get(pk=master.pk)
        if release_blockers(master):
            return False
        name = master.file.name
        transaction.on_commit(lambda: master.file.storage.delete(name))
        master.master_released_at = timezone.now()
        master.save(update_fields=["master_released_at", "updated_at"])
    logger.info("Released production's copy of master %s.", master.pk)
    return True


# ---------------------------------------------------------------------------
# Clean up abandoned uploads
# ---------------------------------------------------------------------------


def cleanup_uploads(now=None):
    """Delete uploads that failed or went idle a week ago, with their partial data.

    Called by the media worker every few hours. Not a MediaJob: it isn't something an
    IC editor asked for, so it stays out of the dashboard's job list.
    """
    cutoff = (now or timezone.now()) - ABANDONED_UPLOAD_AGE
    stale = ICUpload.objects.filter(
        status__in=[ICUpload.Status.UPLOADING, ICUpload.Status.FAILED],
        updated_at__lt=cutoff,
    )
    count = 0
    for upload in stale:
        upload.delete()
        count += 1
    return count


def cleanup_videos(now=None):
    """Delete slideshow and trailer files IC_VIDEO_RETENTION_DAYS after their last program,
    or UNUSED_VIDEO_GRACE after they're removed from every program.

    The row stays while a program lists it, so ended programs still show what they had.
    """
    now = now or timezone.now()
    ICVideo.objects.filter(items__isnull=False).update(unused_since=None)
    count = 0
    for video in ICVideo.objects.all():
        deletion_date = video.deletion_date
        if deletion_date is not None:
            if timezone.localdate(now) >= deletion_date:
                count += video.bytes_on_this_server
                video.file.storage.delete(video.file.name)
        elif video.unused_since is None:
            video.unused_since = now
            video.save(update_fields=["unused_since"])
        elif now - video.unused_since >= UNUSED_VIDEO_GRACE:
            count += video.bytes_on_this_server
            _delete_video(video)
    return count


HANDLERS = {
    MediaJob.Kind.INGEST: ingest,
    MediaJob.Kind.TRANSCODE: transcode,
}


def claim_next():
    """Claim the next queued job, or None. One media worker runs per server.

    Checking an upload is quick and can put a trailer in tonight's program, so it goes
    ahead of transcodes, which can take hours.
    """
    queued = MediaJob.objects.filter(status=MediaJob.Status.QUEUED)
    job = queued.filter(kind=MediaJob.Kind.INGEST).first() or queued.first()
    if job is not None:
        job.status = MediaJob.Status.RUNNING
        job.started_at = timezone.now()
        job.save(update_fields=["status", "started_at"])
    return job


def run(job):
    handler = HANDLERS[job.kind]
    try:
        message = handler(job)
    except JobFailed as exc:
        job.status = MediaJob.Status.FAILED
        job.error = str(exc)
    except Exception as exc:  # noqa: BLE001 - recorded on the job for IC editors
        logger.exception("Media job %s failed", job.pk)
        job.status = MediaJob.Status.FAILED
        job.error = f"Unexpected error: {exc}"
    else:
        job.status = MediaJob.Status.SUCCEEDED
        job.log = message or ""
        job.progress = 1.0
    job.finished_at = timezone.now()
    job.save()
    return job


def recover_interrupted_jobs():
    """Jobs left RUNNING by a crashed worker are retried; every handler is restartable."""
    return MediaJob.objects.filter(status=MediaJob.Status.RUNNING).update(
        status=MediaJob.Status.QUEUED, started_at=None
    )

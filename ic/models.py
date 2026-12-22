"""International Cinema (#246): programs, the media pipeline, and booth sync.

Production-side tables: ICProgram, ICVideo, ICProgramItem, ICUpload, MediaJob, ICBoothReport.

Booth-side tables: ICSyncRun, ICLocalFile, ICBoothState (which holds the bundle the
booth plays, ic.sync.bundle). The booth has no program rows.
"""

from datetime import timedelta
import uuid

from django.conf import settings
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils import timezone

from core.models import Content
from core.models import Language
from core.models import Playlist
from core.models import Resource
from core.models import ResourceFile
from core.models import resource_file_storage

# A program stays on the booth, and playable, through the night after its last day.
LATE_SHOW_GRACE = timedelta(days=1)


class ICProgram(models.Model):
    """A run of a film (or several) between two dates, in playback order."""

    name = models.CharField(max_length=255)
    start_date = models.DateField()
    end_date = models.DateField()
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["start_date", "name", "id"]
        verbose_name = "IC program"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(end_date__gte=models.F("start_date")),
                name="ic_program_end_on_or_after_start",
                violation_error_message="The program can't end before it starts.",
            )
        ]

    def __str__(self):
        return f"{self.name} ({self.start_date} – {self.end_date})"

    @classmethod
    def syncable(cls, on=None):
        """Active and upcoming programs, plus yesterday's, so a late show is not pulled."""
        on = on or timezone.localdate()
        return cls.objects.filter(end_date__gte=on - LATE_SHOW_GRACE)

    def is_syncable(self, on=None):
        """The same rule as syncable(): what the booth holds and will play."""
        on = on or timezone.localdate()
        return self.end_date >= on - LATE_SHOW_GRACE

    def is_active(self, on=None):
        on = on or timezone.localdate()
        return self.start_date <= on <= self.end_date

    def is_upcoming(self, on=None):
        on = on or timezone.localdate()
        return self.start_date > on

    def is_past(self, on=None):
        on = on or timezone.localdate()
        return self.end_date < on

    def ordered_items(self):
        return self.items.select_related(
            "content",
            "content__resource",
            "content__resource_file",
            "content__playlist",
            "content__default_subtitle_track",
            "video",
        ).order_by("position", "id")

    def renumber_items(self):
        for position, item in enumerate(self.items.order_by("position", "id")):
            if item.position != position:
                item.position = position
                item.save(update_fields=["position"])


class ICVideo(models.Model):
    """A slideshow or trailer: a file for the booth, with no Resource or Content.

    Production keeps the bytes, for the booth to fetch and for the preview, until
    settings.IC_VIDEO_RETENTION_DAYS after its last program ends, or UNUSED_VIDEO_GRACE
    after it's removed from every program (jobs.cleanup_videos).
    """

    file = models.FileField(storage=resource_file_storage, max_length=255)
    checksum = models.CharField(max_length=16, unique=True, editable=False)
    size_bytes = models.PositiveBigIntegerField(editable=False)
    probe = models.JSONField(default=dict, blank=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    # When the media worker first found that no program lists this video.
    unused_since = models.DateTimeField(null=True, blank=True, editable=False)
    # Only films' masters are released early (ResourceFile.master_released_at).
    master_released_at = None

    class Meta:
        verbose_name = "IC video"

    def __str__(self):
        return self.file.name

    @property
    def is_hdr(self):
        return self.probe.get("color_transfer") in ResourceFile.HDR_TRANSFERS

    @property
    def deletion_date(self):
        """The day production deletes the file, or None if no program lists it."""
        last_day = self.items.aggregate(last=models.Max("program__end_date"))["last"]
        if last_day is None:
            return None
        # Never while the booth may still fetch it (ICProgram.syncable).
        return last_day + max(
            timedelta(days=settings.IC_VIDEO_RETENTION_DAYS),
            LATE_SHOW_GRACE + timedelta(days=1),
        )

    @property
    def bytes_on_this_server(self):
        return self.file.storage.exists(self.file.name)


class ICProgramItem(models.Model):
    """One thing the audience sees: a film (content), a slideshow or trailer (video), or a
    DVD or Blu-ray that the projectionist plays on the booth's disc player (neither)."""

    class Mode(models.TextChoices):
        ONCE = "once", "Play once"
        LOOP = "loop", "Loop until advanced"

    class Subtitles(models.TextChoices):
        VTT = "vtt", "Show the content's default subtitle track"
        BURNED_IN = "burned_in", "Burned into the master"
        NONE = "none", "No subtitles"

    program = models.ForeignKey(
        ICProgram, on_delete=models.CASCADE, related_name="items"
    )
    content = models.ForeignKey(
        Content,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="ic_program_items",
        limit_choices_to={"playlist__is_ic": True},
    )
    video = models.ForeignKey(
        ICVideo, on_delete=models.PROTECT, null=True, blank=True, related_name="items"
    )
    title = models.CharField(
        max_length=255,
        blank=True,
        help_text="For slideshows, trailers and discs. A film shows its content's title.",
    )
    position = models.PositiveIntegerField(default=0)
    mode = models.CharField(max_length=4, choices=Mode.choices, default=Mode.ONCE)
    auto_advance = models.BooleanField(
        default=False, help_text="When a play-once item ends, start the next one."
    )
    subtitles = models.CharField(
        max_length=9, choices=Subtitles.choices, default=Subtitles.VTT
    )
    timing_verified = models.BooleanField(
        default=False,
        help_text=(
            "An IC editor checked that the overlay lines up with the projection "
            "master, even though the editing file was not transcoded from it."
        ),
    )

    class Meta:
        ordering = ["position", "id"]
        verbose_name = "IC program item"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(content__isnull=False, video__isnull=True)
                | (models.Q(content__isnull=True) & ~models.Q(title="")),
                name="ic_program_item_content_or_title",
                violation_error_message="An item needs either a content or a title.",
            )
        ]

    def __str__(self):
        return f"{self.program.name} #{self.position + 1}: {self.display_title}"

    @property
    def is_disc(self):
        return self.content_id is None and self.video_id is None

    @property
    def display_title(self):
        return self.content.title if self.content_id else self.title

    def projection_file(self):
        """What the booth plays: the film's master, or the video itself. A disc has none."""
        if not self.content_id:
            return self.video
        return ResourceFile.objects.filter(
            resource_id=self.content.resource_id, is_projection_file=True
        ).first()

    def preview_file(self):
        """What production's preview plays: the film's SD file, or the video itself."""
        return self.content.resource_file if self.content_id else self.video


class MediaJob(models.Model):
    """Background work on production, run by `manage.py process_media_jobs`."""

    class Kind(models.TextChoices):
        INGEST = "ingest", "Check uploaded file"
        TRANSCODE = "transcode", "Transcode SD editing file"

    class Status(models.TextChoices):
        QUEUED = "queued"
        RUNNING = "running"
        SUCCEEDED = "succeeded"
        FAILED = "failed"

    kind = models.CharField(max_length=20, choices=Kind.choices)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.QUEUED
    )
    payload = models.JSONField(default=dict, blank=True)
    resource_file = models.ForeignKey(
        ResourceFile,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="media_jobs",
    )
    progress = models.FloatField(null=True, blank=True)
    log = models.TextField(blank=True)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"{self.get_kind_display()} [{self.status}] #{self.pk}"

    @property
    def is_pending(self):
        return self.status in (self.Status.QUEUED, self.Status.RUNNING)


class ICUpload(models.Model):
    """A chunked, resumable upload: a film's projection master (resource), or a slideshow
    or trailer (program)."""

    class Status(models.TextChoices):
        UPLOADING = "uploading"
        PROCESSING = "processing"
        DONE = "done"
        FAILED = "failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    resource = models.ForeignKey(
        Resource, on_delete=models.CASCADE, null=True, related_name="ic_uploads"
    )
    # Films: the playlist to add the film to once its SD file exists, and the
    # languages to record on the master.
    playlist = models.ForeignKey(
        Playlist, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    audio_language = models.ForeignKey(
        Language, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    burned_in_subtitles_language = models.ForeignKey(
        Language, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    # Slideshows and trailers: the program item to make from the file.
    program = models.ForeignKey(
        ICProgram, on_delete=models.CASCADE, null=True, related_name="uploads"
    )
    title = models.CharField(max_length=255, blank=True)
    mode = models.CharField(
        max_length=4,
        choices=ICProgramItem.Mode.choices,
        default=ICProgramItem.Mode.ONCE,
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="ic_uploads",
    )
    filename = models.CharField(max_length=255)
    expected_size = models.PositiveBigIntegerField()
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.UPLOADING
    )
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(resource__isnull=False, program__isnull=True)
                | models.Q(resource__isnull=True, program__isnull=False),
                name="ic_upload_resource_or_program",
            )
        ]

    def __str__(self):
        return f"{self.filename} → {self.resource or self.program} ({self.status})"

    @property
    def part_path(self):
        return settings.IC_PROJECTION_ROOT / ".incoming" / f"{self.pk}.part"

    @property
    def received_bytes(self):
        """What has arrived so far: the .part file is the record."""
        try:
            return self.part_path.stat().st_size
        except FileNotFoundError:
            return 0


@receiver(post_delete, sender=ICUpload)
def delete_partial_data(sender, instance, **kwargs):
    """Uploads also go when their program or film is deleted, which skips delete()."""
    instance.part_path.unlink(missing_ok=True)


# How often a booth asks production whether anything changed (a cheap request).
CHECK_INTERVAL_SECONDS = 30
# An instance that has missed this many checks in a row counts as out of contact.
CHECK_IN_GRACE_INTERVALS = 4


class ICBoothReport(models.Model):
    """Singleton on production: when the booth last called, and its last run report.

    There is one booth. It authenticates with settings.IC_SYNC_TOKEN, checks for changes
    every CHECK_INTERVAL_SECONDS, and reports each run's outcome, including every
    projection master it holds a verified copy of. Production never connects to it.
    """

    last_seen_at = models.DateTimeField(null=True, blank=True)
    report = models.JSONField(default=dict, blank=True)

    @classmethod
    def get(cls):
        """The booth's record (unsaved and empty if it has never called)."""
        return cls.objects.filter(pk=1).first() or cls(pk=1)

    @classmethod
    def seen(cls):
        cls.objects.update_or_create(pk=1, defaults={"last_seen_at": timezone.now()})

    @property
    def applied_manifest_hash(self):
        return self.report.get("applied_manifest_hash", "")

    def checked_in_recently(self, now=None):
        """Whether the booth has called production within a few check intervals."""
        if self.last_seen_at is None:
            return False
        now = now or timezone.now()
        return now - self.last_seen_at <= timedelta(
            seconds=CHECK_INTERVAL_SECONDS * CHECK_IN_GRACE_INTERVALS
        )

    def holds_verified_copy(self, master):
        """Whether the booth's last report lists a copy of master with its checksum.

        The booth records a file only after hashing its bytes and finding a match, and
        drops the record when a re-hash fails.
        """
        return master.checksum in self.report.get("verified", ())


# ---------------------------------------------------------------------------
# Booth-local tables
# ---------------------------------------------------------------------------


class ICSyncRun(models.Model):
    """One sync on the booth, whatever started it (the agent's check, or Sync now):
    every run does the same work."""

    class Status(models.TextChoices):
        QUEUED = "queued"
        RUNNING = "running"
        SUCCEEDED = "succeeded"
        PARTIAL = "partial"
        FAILED = "failed"

    FINAL_STATUSES = (Status.SUCCEEDED, Status.PARTIAL, Status.FAILED)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # Hash every file on disk instead of trusting earlier verification. Only the
    # agent's weekly morning re-hash of released masters sets this.
    full_rehash = models.BooleanField(default=False)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.QUEUED
    )
    # What the run is doing now, for the operator ("Downloading", ...).
    phase = models.CharField(max_length=40, blank=True)
    bytes_done = models.BigIntegerField(default=0)
    bytes_total = models.BigIntegerField(default=0)
    manifest_hash = models.CharField(max_length=64, blank=True)
    report = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True)
    requested_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-requested_at"]

    def __str__(self):
        return f"{self.status} {self.requested_at:%Y-%m-%d %H:%M}"

    @property
    def is_final(self):
        return self.status in self.FINAL_STATUSES

    @classmethod
    def latest_finished(cls, **filters):
        return (
            cls.objects.filter(finished_at__isnull=False, **filters)
            .order_by("-finished_at")
            .first()
        )


class ICLocalFile(models.Model):
    """Verified bytes of one projection master on this disk, at `name`.

    A row exists only while the file is there and its bytes hashed to `xxh64`, the
    master's checksum, which is also its identity everywhere in sync.
    """

    xxh64 = models.CharField(max_length=16, unique=True)
    name = models.CharField(max_length=255)
    size = models.BigIntegerField()
    verified_at = models.DateTimeField()
    # Released masters exist nowhere else, which changes how they may be pruned.
    available_from_parent = models.BooleanField(default=True)
    last_program_end = models.DateField()

    def __str__(self):
        return self.name


# The kiosk counts the sync agent as running if it beat its heartbeat this recently.
AGENT_ALIVE_SECONDS = 30


class ICBoothState(models.Model):
    """Singleton: what the booth last applied, what production last said, and whether
    the sync agent is running."""

    # The bundle the booth plays (ic.sync.bundle.build_bundle) with its "manifest_hash",
    # replaced whole by a sync.
    bundle = models.JSONField(default=dict, blank=True)
    applied_at = models.DateTimeField(null=True, blank=True)
    # What production's manifest hash was at the agent's last check, so the controller
    # can say whether production has changes the booth doesn't have yet.
    parent_manifest_hash = models.CharField(max_length=64, blank=True)
    parent_checked_at = models.DateTimeField(null=True, blank=True)
    parent_check_error = models.TextField(blank=True)
    agent_seen_at = models.DateTimeField(null=True, blank=True)

    @property
    def applied_manifest_hash(self):
        return self.bundle.get("manifest_hash", "")

    @property
    def production_has_newer_changes(self):
        return bool(self.parent_manifest_hash) and (
            self.parent_manifest_hash != self.applied_manifest_hash
        )

    @property
    def agent_alive(self):
        return self.agent_seen_at is not None and (
            timezone.now() - self.agent_seen_at
            <= timedelta(seconds=AGENT_ALIVE_SECONDS)
        )

    @classmethod
    def get(cls):
        state, _ = cls.objects.get_or_create(pk=1)
        return state

    @classmethod
    def record_agent_heartbeat(cls):
        cls.objects.update_or_create(pk=1, defaults={"agent_seen_at": timezone.now()})

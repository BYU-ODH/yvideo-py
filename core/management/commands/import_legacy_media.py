from collections import Counter
import json
import os
from pathlib import Path
from stat import S_ISREG

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand
from django.core.management.base import CommandError
from django.db import transaction
from django.utils import timezone

from core.legacy_migration import LegacySourceMap
from core.legacy_migration import io_limits
from core.legacy_migration.file_index import compute_checksum
from core.legacy_migration.io_limits import lower_process_priority
from core.models import Content
from core.models import Resource
from core.models import ResourceFile
from core.models import Subtitle
from core.subtitle_uploads import build_subtitle_vtt


def _regular_files(root):
    for directory, _, names in os.walk(root):
        for name in names:
            file = Path(directory) / name
            stat = file.lstat()
            if S_ISREG(stat.st_mode):
                yield file, stat


class SkipItem(Exception):
    def __init__(self, message, **details):
        super().__init__(message)
        self.details = details


def _storage_destination(source_path, resource, version):
    relative_name = f"{resource.pk}/{version}{source_path.suffix.lower()}"
    destination = Path(settings.MEDIA_ROOT) / relative_name
    if destination.exists():
        if ResourceFile.objects.filter(file=relative_name).exists():
            # The path belongs to another resource file; never clobber it.
            relative_name = default_storage.get_available_name(relative_name)
            destination = Path(settings.MEDIA_ROOT) / relative_name
        else:
            # Stale leftover from an earlier failed import attempt.
            destination.unlink()
    destination.parent.mkdir(parents=True, exist_ok=True)
    return relative_name, destination


class Command(BaseCommand):
    help = (
        "Transfer media for files and subtitles left pending by import_legacy_data. "
        "Dry run unless --commit is supplied. Safe to stop and rerun."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--commit",
            action="store_true",
            help="Place files in MEDIA_ROOT, write subtitles, and update the database.",
        )
        parser.add_argument(
            "--linked-list",
            default="linked-legacy-files.txt",
            help="Where to list legacy files that are hardlinked into MEDIA_ROOT "
            "and so are safe to delete. Default: linked-legacy-files.txt.",
        )
        parser.add_argument(
            "--skipped-list",
            default="legacy-media-skipped.json",
            help="Where to list, as JSON, the files and subtitles this run skipped. "
            "Default: legacy-media-skipped.json.",
        )
        parser.add_argument(
            "--max-read-mbps",
            type=float,
            default=100,
            help="Disk read limit in MB/s (0 = unlimited). Default: 100.",
        )

    def handle(self, *args, **options):
        lower_process_priority()
        previous_limit = io_limits.max_read_mbps
        io_limits.max_read_mbps = options["max_read_mbps"]
        try:
            self._run(options)
        finally:
            io_limits.max_read_mbps = previous_limit

    def _run(self, options):
        self.legacy_root = Path(settings.LEGACY_MIGRATION_MEDIA_ROOT)
        if not settings.LEGACY_MIGRATION_MEDIA_ROOT or not self.legacy_root.is_dir():
            raise CommandError(
                "LEGACY_MIGRATION_MEDIA_ROOT must be a local path to an existing "
                "directory on the same filesystem as MEDIA_ROOT."
            )
        self.commit = options["commit"]
        self.stdout.write(
            "COMMIT: transferring legacy media."
            if self.commit
            else "DRY RUN: no files or database rows will change."
        )

        counts = Counter()
        skipped = []
        pending_ids = list(
            LegacySourceMap.objects.filter(
                source_system="legacy",
                source_type__in=["file", "subtitle"],
                metadata__media_pending=True,
            )
            .order_by("source_type", "pk")
            .values_list("pk", flat=True)
        )
        for pk in pending_ids:
            mapping = LegacySourceMap.objects.get(pk=pk)
            label = f"{mapping.source_type} {mapping.source_id}"
            try:
                if mapping.source_type == "file":
                    outcome = self._file(mapping)
                else:
                    outcome = self._subtitle(mapping)
            except (SkipItem, OSError, ValidationError) as exc:
                counts["skipped"] += 1
                self.stderr.write(self.style.WARNING(f"{label}: skipped: {exc}"))
                skipped.append(
                    {
                        "source_type": mapping.source_type,
                        "legacy_id": mapping.source_id,
                        "target_model": mapping.target_model,
                        "target_id": mapping.target_id,
                        "filepath": mapping.metadata.get("source_row", {}).get(
                            "filepath"
                        ),
                        "reason": str(exc),
                        **getattr(exc, "details", {}),
                    }
                )
                continue
            counts[outcome] += 1
            self.stdout.write(f"{label}: {outcome}")

        summary = ", ".join(f"{count} {name}" for name, count in sorted(counts.items()))
        self.stdout.write(f"Summary: {summary or 'nothing pending'}.")
        skipped_path = Path(options["skipped_list"])
        skipped_path.write_text(
            json.dumps(
                {"committed": self.commit, "skipped": skipped},
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        self.stdout.write(
            f"{len(skipped)} skipped item(s) are listed in {skipped_path.absolute()}"
        )
        self._write_linked_list(Path(options["linked_list"]))

    def _write_linked_list(self, path):
        media = {
            (stat.st_dev, stat.st_ino)
            for _, stat in _regular_files(settings.MEDIA_ROOT)
        }
        linked = sorted(
            str(file.absolute())
            for file, stat in _regular_files(self.legacy_root)
            if (stat.st_dev, stat.st_ino) in media
        )
        path.write_text("".join(f"{line}\n" for line in linked), encoding="utf-8")
        self.stdout.write(
            f"{len(linked)} legacy file(s) share their data with a file in MEDIA_ROOT "
            f"and can be deleted; listed in {path.absolute()}"
        )

    def _file(self, mapping):
        resource_file = (
            ResourceFile.objects.select_related("resource")
            .filter(pk=mapping.target_id)
            .first()
        )
        if resource_file is None:
            raise SkipItem(f"ResourceFile {mapping.target_id} no longer exists.")
        if resource_file.file:
            self._mark_done(mapping)
            return "already has media"

        filepath = mapping.metadata.get("source_row", {}).get("filepath")
        if not filepath:
            raise SkipItem("Legacy row has no filepath.")
        source = self.legacy_root / filepath
        self._check_source(source)
        if not self.commit:
            return "would link"

        checksum = compute_checksum(source)
        existing = (
            ResourceFile.objects.filter(checksum=checksum)
            .exclude(pk=resource_file.pk)
            .first()
        )
        if existing and existing.resource_id != resource_file.resource_id:
            # Repointing would move the content to another resource and
            # detach it from its subtitles and overlays.
            raise SkipItem(
                f"Same bytes as ResourceFile {existing.pk} in another "
                "resource; needs manual review.",
                same_bytes_as_resource_file=existing.pk,
            )
        if existing:
            with transaction.atomic():
                Content.objects.filter(resource_file=resource_file).update(
                    resource_file=existing
                )
                resource_file.delete()
                mapping.target_id = existing.pk
                self._mark_done(mapping)
            return f"duplicate of ResourceFile {existing.pk}"

        relative_name, destination = _storage_destination(
            source, resource_file.resource, resource_file.version
        )
        os.link(source, destination)
        with transaction.atomic():
            resource_file.file.name = relative_name
            resource_file.checksum = checksum
            resource_file.checksum_at = timezone.now()
            resource_file.save()
            self._mark_done(mapping)
        if (
            resource_file.resource.media_type == Resource.MediaType.AUDIO
            and not resource_file.update_waveform_peaks()
        ):
            return "link without waveform"
        return "link"

    def _check_source(self, path):
        if not path.is_file():
            raise SkipItem(f"Missing legacy file {path}.")
        if not os.access(path, os.R_OK):
            raise SkipItem(f"Unreadable legacy file {path}.")
        # Same-device checks aren't enough: Linux's fs.protected_hardlinks
        # refuses links to files this user doesn't own or can't write, so
        # try a real one. Doing it before hashing avoids reading a file that
        # can't be placed.
        probe = Path(settings.MEDIA_ROOT) / ".import_legacy_media-probe"
        probe.unlink(missing_ok=True)
        try:
            os.link(path, probe)
        except OSError as exc:
            raise SkipItem(
                f"Cannot hardlink {path} into MEDIA_ROOT ({exc}); check "
                "permissions and that both are on the same mount."
            ) from exc
        probe.unlink()

    def _subtitle(self, mapping):
        subtitle = Subtitle.objects.filter(pk=mapping.target_id).first()
        if subtitle is None:
            raise SkipItem(f"Subtitle {mapping.target_id} no longer exists.")
        if subtitle.subtitles_file:
            self._mark_done(mapping)
            return "already has media"
        vtt = build_subtitle_vtt(mapping.metadata.get("source_row", {}).get("content"))
        if not self.commit:
            return "would write subtitle"
        with transaction.atomic():
            subtitle.subtitles_file.save(
                f"legacy-{mapping.source_id}.vtt",
                ContentFile(vtt.encode("utf-8")),
                save=True,
            )
            self._mark_done(mapping)
        return "subtitle"

    def _mark_done(self, mapping):
        if self.commit:
            mapping.metadata["media_pending"] = False
            mapping.save(update_fields=["target_id", "metadata", "updated_at"])

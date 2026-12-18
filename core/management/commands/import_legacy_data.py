from django.core.management.base import BaseCommand
from django.core.management.base import CommandError

from core.legacy_migration.bulk_import import BulkImportError
from core.legacy_migration.bulk_import import LegacyBulkImporter
from core.legacy_migration.io_limits import lower_process_priority

# Report sections, in the order shown: (description, whether to warn).
REPORT_SECTIONS = {
    "existing_users_without_netid": (
        "existing user(s) have no netid, so the import can't match them to a "
        "legacy user; map any legacy user among them with --user-map",
        True,
    ),
    "kept_owners": (
        "collection owner(s) marked as students or without a valid BYU Person ID "
        "in legacy were kept, with an 18-month instructor override",
        False,
    ),
    "kept_tas": (
        "TA(s) marked as students or without a valid BYU Person ID in legacy "
        "were kept so they keep their collection access",
        False,
    ),
    "unmatched_access": (
        "TA or resource access grant(s) were left out because no imported user "
        "has their netid",
        True,
    ),
    "long_netids": (
        "legacy user(s) have a netid longer than eight characters and were left "
        "out with their collections; map them with --user-map to keep them",
        True,
    ),
    "invalid_courses": ("course(s) failed validation and were left out", True),
    "unusable_url_contents": (
        "URL-only content(s) were left out because their URL is not a usable "
        "YouTube video URL",
        True,
    ),
    "renamed": (
        "collection(s)/video(s) got a number added to their name because the "
        "owner or collection already had one by that name",
        False,
    ),
    "untitled_youtube_videos": (
        "YouTube video(s) are named 'Untitled' because YouTube didn't return "
        "their title",
        True,
    ),
    "empty_subtitles": ("empty subtitle track(s) were left out", False),
    "shared": (
        "overlay(s)/subtitle track(s) are shared by videos that had identical "
        "copies; each belongs to the owner of the oldest video, and other owners "
        "can copy it but not edit it",
        False,
    ),
    "near_identical": (
        "pair(s) of nearly identical overlays/subtitle tracks were kept separate",
        True,
    ),
    "relabelled_subtitles": (
        "subtitle track(s) had a missing, default, or unrecognized legacy "
        "language label and were given a detected language or Unknown",
        False,
    ),
    "file_choices": (
        "video(s) had no single file with their version; each got the file "
        "legacy played",
        False,
    ),
    "cue_timing_repairs": (
        "subtitle track(s) had cues ending before they start; those now end at "
        "the next cue, at most 7 seconds later",
        False,
    ),
}


class Command(BaseCommand):
    help = (
        "Import the supported old_db tables from a PostgreSQL .sql dump (or SQLite snapshot); no media I/O. "
        "Dry run unless --commit is supplied. Department maps and a JSON report are written even during dry runs."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--source",
            required=True,
            help="Plain-text PostgreSQL .sql dump using COPY, or a legacy SQLite snapshot.",
        )
        parser.add_argument(
            "--yearterm",
            required=True,
            help="Year/term for legacy courses, e.g. 20265 (Fall 2026).",
        )

        parser.add_argument(
            "--user-map",
            help="Optional JSON object mapping legacy user UUIDs to existing target usernames.",
        )
        parser.add_argument(
            "--commit",
            action="store_true",
            help="Persist database rows (no media transfer).",
        )

    def handle(self, *args, **options):
        lower_process_priority()
        self.stdout.write(
            "COMMIT: importing into the configured default database."
            if options["commit"]
            else "DRY RUN: database changes will roll back; no media will be written."
        )
        importer = None
        try:
            importer = LegacyBulkImporter(
                source=options["source"],
                yearterm=options["yearterm"],
                user_map=options["user_map"],
                commit=options["commit"],
            )
            counts = importer.run()
        except BulkImportError as exc:
            raise CommandError(str(exc)) from exc
        finally:
            if importer is not None and importer.dept_map_written:
                self.stdout.write(f"Department map written: {importer.dept_map_path}")
        for table, totals in counts.items():
            shared = (
                f"{totals['shared']} joined an identical copy, "
                if totals["shared"]
                else ""
            )
            self.stdout.write(
                f"{table}: {totals['created']} created, {totals['reused']} reused, "
                f"{shared}{totals['deleted']} soft-deleted excluded, "
                f"{totals['skipped']} filtered out"
            )
        self.stdout.write(
            "New source mappings retain legacy-only fields in metadata, not as app behavior. "
            "Users with account_type=3 (students), an invalid BYU Person ID, no netid, or a netid over eight characters are filtered out, "
            "along with their access rows, unless --user-map names them or (for the first two) they own a collection or are a TA on one. "
            "Student and auditor collection access is filtered out because it has no semester. "
            "Their owned collections and collection-specific data are also filtered out. "
            "Legacy global privileges are NOT imported. "
            "Resources with no imported content, media file, or access grant are filtered out. "
            "File versions with legacy's default label (Cakchiquel) are named 'Unlabeled'. "
            "New resource IMDb IDs (other than YouTube videos'), resource-file barcodes, and checksums are left NULL. "
            "Media fields are empty; legacy file paths and subtitle content are retained in source mappings."
        )
        if importer.detection_skipped:
            self.stdout.write(
                self.style.WARNING(
                    "Subtitle language detection skipped; tracks without a usable "
                    f"legacy label are assigned Unknown: {importer.detection_skipped}"
                )
            )
        listed = [
            (key, len(items), description, warn)
            for key, (description, warn) in REPORT_SECTIONS.items()
            if (items := importer.report.get(key))
        ]
        self.stdout.write(f"Details are in {importer.report_path}:")
        for key, count, description, warn in listed:
            line = f"  {key}: {count} {description}"
            self.stdout.write(self.style.WARNING(line) if warn else line)
        self.stdout.write(
            self.style.SUCCESS(
                "Import committed. Run import_legacy_media to transfer files and subtitles."
                if options["commit"]
                else "Dry run passed; all database changes rolled back."
            )
        )

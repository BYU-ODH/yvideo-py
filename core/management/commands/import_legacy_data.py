from django.core.management.base import BaseCommand
from django.core.management.base import CommandError
from django.db.models import Q

from core.legacy_migration.bulk_import import BulkImportError
from core.legacy_migration.bulk_import import LegacyBulkImporter
from core.legacy_migration.io_limits import lower_process_priority
from core.models import User


class Command(BaseCommand):
    help = (
        "Import the supported old_db tables from a PostgreSQL .sql dump (or SQLite snapshot); no media I/O. "
        "Dry run unless --commit is supplied. A .dept_map report is written even during dry runs."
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
            "Users with account_type=3 (students), an invalid BYU Person ID, or no netid are filtered out, "
            "along with their access rows, unless --user-map names them or (for the first two) they own a collection. "
            "Student and auditor collection access is filtered out because it has no semester. "
            "Their owned collections and collection-specific data are also filtered out. "
            "Legacy global privileges are NOT imported. "
            "Resources with no imported content, media file, or access grant are filtered out. "
            "File versions with legacy's default label (Cakchiquel) are named 'Unlabeled'. "
            "New resource IMDb IDs (other than YouTube videos'), resource-file barcodes, and checksums are left NULL. "
            "Media fields are empty; legacy file paths and subtitle content are retained in source mappings."
        )
        self._warn_users_without_netid()
        if importer.kept_owners:
            self.stdout.write(
                f"{len(importer.kept_owners)} collection owner(s) marked as students or "
                "without a valid BYU Person ID in legacy were kept, with an 18-month "
                "instructor override: "
                + ", ".join(sorted(importer.kept_owners.values()))
            )
        if importer.long_netids:
            self.stdout.write(
                self.style.WARNING(
                    f"{len(importer.long_netids)} legacy user(s) have a netid longer "
                    "than eight characters and were left out with their collections; "
                    "map them with --user-map to keep them: "
                    + ", ".join(sorted(importer.long_netids))
                )
            )
        if importer.invalid_courses:
            self.stdout.write(
                self.style.WARNING(
                    f"{len(importer.invalid_courses)} course(s) failed validation and "
                    "were left out:\n"
                    + "\n".join(f"  {course}" for course in importer.invalid_courses)
                )
            )
        self._warn_unusable_url_contents(importer.unusable_url_contents)
        self._warn_untitled_youtube_videos(importer.untitled_youtube_videos)
        self._report_shared(importer.shared)
        self._report_near_misses(importer.near_misses)
        self._report_subtitle_languages(importer)
        self._report_duplicate_files(importer.duplicate_files)
        self.stdout.write(
            f"{len(importer.review_items)} guess(es) the import made are listed for "
            f"a follow-up script in {importer.review_path}"
        )
        self.stdout.write(
            self.style.SUCCESS(
                "Import committed. Run import_legacy_media to transfer files and subtitles."
                if options["commit"]
                else "Dry run passed; all database changes rolled back."
            )
        )

    def _warn_users_without_netid(self):
        # The import matches existing users by netid. A user with no netid gets
        # a second, imported account, and the next import fails once they log in.
        usernames = list(
            User.objects.filter(Q(netid__isnull=True) | Q(netid=""))
            .order_by("username")
            .values_list("username", flat=True)
        )
        if usernames:
            self.stdout.write(
                self.style.WARNING(
                    f"{len(usernames)} existing user(s) have no netid, so the import "
                    "can't match them to a legacy user. If any of them is a legacy "
                    "user, map them with --user-map: " + ", ".join(usernames)
                )
            )

    def _warn_unusable_url_contents(self, contents):
        if contents:
            self.stdout.write(
                self.style.WARNING(
                    f"{len(contents)} URL-only content(s) were filtered out because their "
                    "URL is not a usable YouTube video URL (only YouTube links can play "
                    "without a file):\n"
                    + "\n".join(
                        f"  {legacy_id} {title!r}: {url}"
                        for legacy_id, title, url in contents
                    )
                )
            )

    def _warn_untitled_youtube_videos(self, video_ids):
        if video_ids:
            self.stdout.write(
                self.style.WARNING(
                    f"{len(video_ids)} YouTube video(s) are named 'Untitled' because "
                    "YouTube didn't return their title (unreachable, private, or "
                    "removed): " + ", ".join(sorted(video_ids))
                )
            )

    def _report_shared(self, shared):
        if not shared:
            return
        lines = []
        for group in shared:
            line = (
                f"  {group['kind']} {group['name']!r} on {group['resource']!r} "
                f"({group['videos']} videos): owner {group['owner']}"
            )
            if group["read_only"]:
                line += "; read-only for " + ", ".join(group["read_only"])
            lines.append(line)
        self.stdout.write(
            f"{len(shared)} overlay(s)/subtitle track(s) are shared by videos that had "
            "identical copies. Each belongs to the owner of the oldest video; other "
            "owners can copy it but not edit it:\n" + "\n".join(lines)
        )

    def _report_near_misses(self, near_misses):
        if not near_misses:
            return
        self.stdout.write(
            self.style.WARNING(
                f"{len(near_misses)} pair(s) of nearly identical overlays/subtitle "
                "tracks were kept separate; merge them by hand if appropriate:\n"
                + "\n".join(
                    f"  {pair['kind']} on {pair['resource']!r}: "
                    + " and ".join(
                        f"{path} (legacy {legacy_id})"
                        for path, legacy_id in pair["pair"]
                    )
                    + f": {pair['difference']}"
                    for pair in near_misses
                )
            )
        )

    def _report_subtitle_languages(self, importer):
        if importer.detection_skipped:
            self.stdout.write(
                self.style.WARNING(
                    "Subtitle language detection skipped; tracks without a usable "
                    "legacy label are assigned Unknown: "
                    f"{importer.detection_skipped}"
                )
            )
        if importer.relabelled:
            lines = []
            for track in importer.relabelled:
                confidence = (
                    "language unavailable"
                    if track["confidence"] == "unavailable"
                    else f"{track['confidence']} confidence"
                )
                lines.append(
                    f"  subtitle {track['id']} on {track['editor']} (legacy content "
                    f"{track['legacy_content']}): {track['from']} -> {track['to']} "
                    f"({confidence})"
                )
            self.stdout.write(
                f"{len(importer.relabelled)} subtitle track(s) had a missing, "
                "default, or unrecognized legacy language label:\n" + "\n".join(lines)
            )
        if importer.empty_subtitles:
            self.stdout.write(
                f"{len(importer.empty_subtitles)} empty subtitle track(s) were left "
                "out: " + ", ".join(importer.empty_subtitles)
            )
        flags = importer.subtitle_language_flags()
        if not flags:
            return
        lines = []
        for flag in flags:
            labels = ", ".join(repr(label) for label in flag["labels"])
            suggestion = (
                "looks like {} ({} confidence)".format(*flag["suggestion"])
                if flag["suggestion"]
                else "no suggestion"
            )
            lines.append(f"  {flag['resource']!r} labelled {labels}: {suggestion}")
            lines.extend(
                f"    subtitle {subtitle_id} on {path} (legacy content {legacy_content})"
                for subtitle_id, path, legacy_content in flag["subtitles"]
            )
        self.stdout.write(
            self.style.WARNING(
                f"{len(flags)} subtitle track(s) may have the wrong language label "
                "(tracks with no usable label are imported as Unknown):\n"
                + "\n".join(lines)
            )
        )

    def _report_duplicate_files(self, duplicates):
        if duplicates:
            self.stdout.write(
                self.style.WARNING(
                    f"{len(duplicates)} legacy file path(s) belong to more than one "
                    "resource, so their videos can't share overlays or subtitles; "
                    "consider merging the resources:\n"
                    + "\n".join(
                        f"  {path}: " + ", ".join(repr(name) for name in names)
                        for path, names in duplicates
                    )
                )
            )

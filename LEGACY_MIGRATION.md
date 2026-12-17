# Legacy Migration Guide

Legacy Y-Video data is moved into this app in one bulk import, using two
management commands.

## Bulk Import

`import_legacy_data` copies database rows only. Imported files and subtitles
have no media until you run `import_legacy_media`.

Run both commands on the host, not inside the app container (where the legacy
folder is not mounted, so don't use `deploy/manage.sh`). Run them as the deploy
user from the repo root, with the app stopped so nothing else writes to the
database at the same time. Stop the deploy timer too, or a new commit would
restart the app in the middle of the run, and wait for any deploy already in
progress to finish. The host needs `uv` installed.

### Getting the source snapshot

`import_legacy_data` reads a SQLite snapshot of the legacy PostgreSQL
database. To create it, copy `scripts/dump_legacy_to_sqlite_settings_template.py`
to `scripts/dump_legacy_to_sqlite_settings.py`, fill in read-only credentials
for the legacy database, and run `uv run scripts/dump_legacy_to_sqlite.py`. It
copies only the tables the import needs into
`var/legacy_migration/legacy_dump.sqlite3`. Take the snapshot right before the
import: anything added to the legacy app afterwards is not migrated. The import
writes its `.dept_map` and `.cleaned-map` reports next to the snapshot, plus
`<snapshot>.report.json` (`<snapshot>.report.dry-run.json` for a dry run, whose
primary keys are rolled back). A later committed run writes
`<snapshot>.report.<timestamp>.json` instead, so the first committed report is
kept. The command's output gives counts and names the
report sections; the JSON holds every listed item, naming imported objects by
primary key and recording what the import chose, so a follow-up script can act
on them and skip anything edited since.

### Running the import

```bash
systemctl --user stop <app>-deploy.timer
systemctl --user is-active <app>-deploy.service   # wait until this prints "inactive"
systemctl --user stop <app>.service               # also stops <app>-media-worker.service, if present
export YVIDEO_DB_DIR="$PWD/data"   # the container's database; without this the host uses ./db.sqlite3

uv run scripts/dump_legacy_to_sqlite.py
SNAPSHOT=var/legacy_migration/legacy_dump.sqlite3
uv run python manage.py import_legacy_data --source "$SNAPSHOT" --yearterm <YYYYT>            # dry run
uv run python manage.py import_legacy_data --source "$SNAPSHOT" --yearterm <YYYYT> --commit
uv run python manage.py import_legacy_media            # dry run: shows link/skip per file
uv run python manage.py import_legacy_media --commit

systemctl --user start <app>.service <app>-deploy.timer   # plus <app>-media-worker.service if IC_MEDIA_WORKER=1
```

Videos on the same resource whose legacy overlays or subtitle tracks are
identical share one overlay or subtitle track. It belongs to the owner of the
oldest of those videos, and other owners can copy it but not edit it. Subtitle tracks with no label, an unrecognized label,
or legacy's default label (Cakchiquel) are given their detected language when
it matches a language in the app; otherwise they use the `Unknown` language.
Empty subtitle tracks are left out. Detection comes
from `scripts/detect_subtitle_languages.py`, which `uv` runs with its own
dependencies, so the host needs network access to PyPI (or a warm uv cache).
If detection is skipped, tracks without a usable label are still imported as
`Unknown`.

Each video gets the file legacy played: the first file in legacy database order
whose version matches, or the resource's only file. File versions with the
default label (Cakchiquel) are named `Unlabeled`. Collection owners that legacy marks
as students or without a valid BYU Person ID are kept, with an 18-month
instructor override. TAs marked that way are kept without an override, so they
keep their TA access. Access grants are matched to users by netid ignoring case,
spaces, and a trailing `@byu.edu`; grants that match no imported user are listed. Resources no video uses are kept if they have a media file
or an access grant. Courses that fail validation are listed and left out, as are users whose netid
is longer than eight characters (unless `--user-map` names them).

Subtitle cues that end before they start are ended at the next cue, at most 7
seconds later, and listed in the report.

`import_legacy_media` only hardlinks legacy files into `MEDIA_ROOT`; it never
copies them. It also draws a waveform for each audio file with ffmpeg; files
reported as `link without waveform` play without one until
`uv run python manage.py compute_waveform_peaks` succeeds for them. Requirements:

- `LEGACY_MIGRATION_MEDIA_ROOT` must be an existing local directory on the
  same filesystem *and mount* as `MEDIA_ROOT`.
  Check that `findmnt -T <path>` shows the same target for both. A bind mount
  counts as a different mount and breaks hardlinks; a symlink does not.
- The deploy user must be able to read *and* write the legacy files (for
  example, through group write permission). Most Linux systems enable
  `fs.protected_hardlinks`, which refuses links to files the user doesn't own
  unless it has both.
- Apache sends `media/` files (through X-Sendfile), and hardlinked files keep
  the legacy owner and permissions, so the legacy files must be readable by
  Apache's user.

The dry run makes a real test link for each file. Files that can't be linked
are reported and skipped. The dry run does not hash files, so duplicates (below) are
only detected with `--commit`.

- Each file and subtitle is committed on its own, so the command is safe to
  stop and rerun. Finished items are not touched again.
- Missing, unreadable, or unlinkable legacy files are reported and skipped.
  They stay pending, so a later run retries them.
- Each file is hashed before it is placed. If it has the same bytes as an
  existing file in the same resource, its contents are pointed at the existing
  file and the duplicate placeholder is deleted. A match in a *different*
  resource is reported and left pending for manual review.
- A hardlinked file is shared by both apps: editing it in place changes it for
  both, but deleting either path is safe.
- Each run lists the items it skipped, with the reason, in
  `legacy-media-skipped.json` (or `--skipped-list PATH`).
- Each run lists, in `linked-legacy-files.txt` (or `--linked-list PATH`), the
  absolute path of every legacy file whose data is also a file under
  `MEDIA_ROOT`. Once the legacy app is retired, deleting those paths loses
  nothing, and keeps backups from storing the data twice.

### Keeping migration I/O from slowing other services

This app is stopped during the import, but the legacy Y-Video app and anything
else on the same disks are still running. Both commands lower their own CPU
priority (`nice 19`) and request idle I/O priority (`ionice -c3`).
`import_legacy_media` must read every file once to hash it, so it also limits
reads to 100 MB/s; change it with `--max-read-mbps N` (`0` means unlimited).
At 100 MB/s, 3.3 TB takes about 9 hours.

`ionice -c3` is ignored by the `none` I/O scheduler (common for NVMe and VM
disks) and honored by `mq-deadline` (kernel 5.14+) and `bfq`. Software RAID can
drop the priority for some reads. Check with
`cat /sys/block/<dev>/queue/scheduler` on the physical disks under the legacy
media (`lsblk -s <device>`). The read limit works everywhere.

On spinning disks, watch the run with `iostat -x 5 <disks>` (from `sysstat`).
If `%util` stays near 100% or `r_await` stays above about 20–30 ms, stop the
command and rerun it with a lower `--max-read-mbps`; if the disks look idle,
raise it.

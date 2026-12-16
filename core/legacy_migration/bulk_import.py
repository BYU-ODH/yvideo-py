"""SQL-data-only bulk import from a PostgreSQL dump or legacy SQLite snapshot."""

from collections import Counter
from collections import defaultdict
from contextlib import closing
import datetime
import itertools
import json
import math
from pathlib import Path
import re
import sqlite3

from django.core.exceptions import ValidationError
from django.db import connection
from django.db import transaction
from django.db.models import Model
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from ..models import Content
from ..models import Course
from ..models import Language
from ..models import Overlay
from ..models import Playlist
from ..models import PlaylistRole
from ..models import PlaylistUserAccess
from ..models import PrivilegeLevel
from ..models import Resource
from ..models import ResourceAccess
from ..models import ResourceFile
from ..models import Subtitle
from ..models import User
from ..models import default_override_expiry
from ..utils import normalize_whitespace
from ..youtube_utils import UNTITLED_NAME
from ..youtube_utils import get_or_create_youtube_resource
from ..youtube_utils import parse_youtube_video_id
from . import LEGACY_USERNAME_PREFIX
from .annotations import annotation_model_for_type
from .annotations import import_annotations
from .legacy_roles import map_legacy_collection_role
from .models import LegacySourceMap
from .parsers import LEGACY_URL_ONLY_RESOURCE_ID
from .parsers import map_legacy_media_type
from .sharing import DEFAULT_LABEL
from .sharing import DEFAULT_LABEL_CODES
from .sharing import PLACEHOLDER_LANGUAGE_CODES
from .sharing import confidence_level
from .sharing import describe_overlay_difference
from .sharing import describe_subtitle_difference
from .sharing import detect_languages
from .sharing import detected_code
from .sharing import has_cues
from .sharing import overlay_items
from .sharing import repaired_cues
from .sharing import subtitle_cues
from .sharing import subtitle_text
from .sql_dump import iter_postgres_copy_rows

# Keep the source scope explicit: do not import Django's old auth_user table.
REQUIRED_COLUMNS = {
    "users": {"username", "byu_person_id", "email", "account_name", "account_type"},
    "collections": {"collection_name", "owner", "published", "archived"},
    "user_collections_assoc": {"username", "collection_id", "account_role"},
    "courses": {"department", "catalog_number", "section_number"},
    "resources": {
        "resource_name",
        "resource_type",
        "requester_email",
        "copyrighted",
        "physical_copy_exists",
        "full_video",
        "views",
        "metadata",
    },
    "resource_access": {"username", "resource_id", "last_verified"},
    "files": {"resource_id", "filepath", "file_version", "metadata"},
    "contents": {
        "title",
        "collection_id",
        "resource_id",
        "file_id",
        "file_version",
        "url",
        "description",
        "allow_definitions",
        "allow_captions",
        "views",
        "published",
        "annotations",
        "clips",
    },
    "subtitles": {"title", "language", "content", "content_id"},
}


_LEGACY_DEPARTMENT_ALIASES = {
    "CS": "C S",
    "COMPSTDS": "CMPST",
    "ENGLSASDF": "ENGL",
    "ENG": "ENGL",
    "EURO": "EUROP",
    "GERMAN AND RUSSIAN": "GERM",
    "GERMAN&RUSSIAN": "GERM",
    "HONORS": "HONRS",
    "KOR": "KOREA",
    "KOREAN": "KOREA",
    "LINGT": "LING",
    "LINGUISTICS": "LING",
    "NORWEGIAN": "NORWE",
    "PHILOSOPHY": "PHIL",
    "PHYS": "PHY S",
    "PORTUGUESE": "PORT",
    "RELC": "REL C",
    "RUSSIAN": "RUSS",
    "SCAN": "SCAND",
    "SCANDINAVIAN": "SCAND",
    "SPANISH": "SPAN",
}


_LEGACY_TEXT_TIMESTAMP = re.compile(
    r"^(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+)?"
    r"(?P<month>[A-Za-z]{3})\s+(?P<day>\d{1,2})\s+"
    r"(?P<time>\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?)\s+"
    r"(?P<zone>\S+)\s+(?P<year>\d{4})$",
    re.IGNORECASE,
)
_LEGACY_MONTHS = {
    name: index
    for index, name in enumerate(
        (
            "jan",
            "feb",
            "mar",
            "apr",
            "may",
            "jun",
            "jul",
            "aug",
            "sep",
            "oct",
            "nov",
            "dec",
        ),
        start=1,
    )
}
# The legacy BYU app emitted North American abbreviations. Fixed offsets
# preserve MST versus MDT independently of this machine's timezone or DST.
_LEGACY_ZONE_MINUTES = {
    "UTC": 0,
    "GMT": 0,
    "UT": 0,
    "Z": 0,
    "EST": -300,
    "EDT": -240,
    "CST": -360,
    "CDT": -300,
    "MST": -420,
    "MDT": -360,
    "PST": -480,
    "PDT": -420,
    "AKST": -540,
    "AKDT": -480,
    "HST": -600,
    "AST": -240,
    "ADT": -180,
    "NST": -210,
    "NDT": -150,
}


UNLABELED_VERSION = "Unlabeled"

# Handlers return created=None for a row that joined a shared object.
OUTCOMES = {True: "created", False: "reused", None: "shared"}


class BulkImportError(ValueError):
    pass


class LegacyBulkImporter:
    def __init__(self, *, source, yearterm, user_map=None, commit=False):
        self.source = Path(source).expanduser().resolve()
        self.dept_map_path = self.source.with_name(self.source.name + ".dept_map")
        self.dept_map_written = False
        self.cleaned_map_path = self.source.with_name(self.source.name + ".cleaned-map")
        self.cleaned_map_written = False
        # Dry-run keys are rolled back, so they must not replace a real run's file.
        # A later commit must not replace the first committed run's report either.
        report_suffix = ".report.json" if commit else ".report.dry-run.json"
        self.report_path = self.source.with_name(self.source.name + report_suffix)
        if commit and self.report_path.exists():
            stamp = timezone.now().strftime("%Y%m%dT%H%M%S")
            self.report_path = self.source.with_name(
                f"{self.source.name}.report.{stamp}.json"
            )
        self.report = {}
        self.yearterm = yearterm
        self.user_map_path = user_map
        self.commit = commit
        self.rows = {}
        self.objects = defaultdict(dict)
        self.users_by_netid = defaultdict(list)
        self.source_files_by_version = defaultdict(list)
        self.source_files_by_resource = defaultdict(list)
        self.counts = {
            name: {"created": 0, "reused": 0, "shared": 0, "deleted": 0, "skipped": 0}
            for name in REQUIRED_COLUMNS
        }
        self.skipped_users = {}
        self.kept_owners = {}
        self.long_netids = []
        self.file_guesses = []
        self.invalid_courses = []
        self.unusable_url_contents = []
        self.untitled_youtube_videos = set()
        self._overlay_has_retired_column = None
        # Contents whose overlay or subtitle track is identical on the same
        # resource share one, keyed by resource and the normalized items or cues.
        self.shared_overlays = {}
        self.shared_subtitles = {}
        self.subtitle_entries = []
        self.language_guesses = {}
        self.supported_languages = set()
        self.detection_skipped = None
        self.relabelled = []
        self.empty_subtitles = []
        self.shared = []
        self.near_misses = []
        self.duplicate_files = []
        self.context = "configuration"

    def run(self):
        """Transfer database records only; roll back unless commit was requested."""
        try:
            if not re.fullmatch(r"\d{4}[1345]", self.yearterm or ""):
                raise BulkImportError(
                    "--yearterm must be YYYY plus 1, 3, 4, or 5 (e.g. 20265)."
                )
            if not self.source.is_file():
                raise BulkImportError(
                    f"Legacy source file does not exist: {self.source}"
                )

            target = connection.settings_dict.get("NAME")
            if (
                target
                and str(target) != ":memory:"
                and Path(target).resolve() == self.source
            ):
                raise BulkImportError(
                    "Source file and target database must be different files."
                )
            user_map = self._read_user_map()
            self._read_source()
            self._write_dept_map()
            self.context = "user mapping"
            unknown = set(user_map) - set(self.rows["users"])
            if unknown:
                raise BulkImportError(
                    f"--user-map contains unknown/deleted legacy user IDs: {sorted(unknown)}"
                )
            self.user_map = user_map
            self._filter_excluded_users()
            self._filter_excluded_owned_collections()
            self._filter_unreferenced_resources()
            self._expand_course_sections()
            self._detect_subtitle_languages()
            with transaction.atomic(durable=True):
                self._transfer()
                self._assign_shared_owners()
                self._find_near_misses()
                self._find_duplicate_files()
                self._write_cleaned_dept_map()
                self._write_report()
                if not self.commit:
                    transaction.set_rollback(True)
            return self.counts
        except Exception as exc:
            raise BulkImportError(f"{self.context}: {exc}") from exc

    def _read_user_map(self):
        if not self.user_map_path:
            return {}
        data = json.loads(Path(self.user_map_path).read_text())
        if not isinstance(data, dict) or any(
            not isinstance(key, str) or not isinstance(value, str) or not value.strip()
            for key, value in data.items()
        ):
            raise BulkImportError(
                "--user-map must be a JSON object: legacy user UUID -> existing username."
            )
        return data

    def _read_source(self):
        self.context = "source data"
        with self.source.open("rb") as handle:
            signature = handle.read(16)
        if signature == b"SQLite format 3\x00":
            with closing(
                sqlite3.connect(self.source.as_uri() + "?mode=ro", uri=True)
            ) as source:
                source.row_factory = sqlite3.Row
                source.execute("PRAGMA query_only=ON")
                source.execute("BEGIN")
                self._read_snapshot(source)
        elif signature.startswith(b"PGDMP"):
            raise BulkImportError(
                "Custom-format PostgreSQL archives are not supported; supply a plain-text .sql dump."
            )
        else:
            self._read_sql_dump()
        # Legacy played the first matching file in database order, so these
        # lists keep source order rather than ID order.
        for row in self.rows["files"].values():
            self.source_files_by_version[
                (row["resource_id"], row["file_version"] or "")
            ].append(row)
            self.source_files_by_resource[row["resource_id"]].append(row)
        for table in self.rows:
            self.rows[table] = dict(sorted(self.rows[table].items()))

    def _write_dept_map(self):
        self.context = f"department map ({self.dept_map_path})"
        # Count original names before normalization or multi-section expansion.
        counts = Counter(
            row["department"]
            for row in self.rows["courses"].values()
            if row["department"] is not None
        )
        self.dept_map_path.write_text(
            json.dumps(dict(counts), indent=2, sort_keys=True, ensure_ascii=False)
            + "\n",
            encoding="utf-8",
        )
        self.dept_map_written = True

    def _write_cleaned_dept_map(self):
        self.context = f"cleaned department map ({self.cleaned_map_path})"
        # Count each destination course once, including expanded sections but
        # not duplicate legacy rows that resolve to the same destination.
        courses = {course.pk: course for course in self.objects["courses"].values()}
        counts = Counter(course.dept for course in courses.values())
        self.cleaned_map_path.write_text(
            json.dumps(dict(counts), indent=2, sort_keys=True, ensure_ascii=False)
            + "\n",
            encoding="utf-8",
        )
        self.cleaned_map_written = True

    def _check_columns(self, table, columns):
        missing = (
            REQUIRED_COLUMNS[table] | {"id", "deleted", "created", "updated"}
        ) - set(columns)
        if missing:
            raise BulkImportError(
                f"{table} is missing columns: {', '.join(sorted(missing))}"
            )
        self.rows[table] = {}

    def _add_source_row(self, table, row):
        if row["deleted"] is not None:
            self.counts[table]["deleted"] += 1
            return
        identifier = row["id"]
        if not isinstance(identifier, str) or not identifier or len(identifier) > 100:
            raise BulkImportError(f"{table} has an invalid source ID: {identifier!r}")
        if identifier in self.rows[table]:
            raise BulkImportError(f"{table} has duplicate ID {identifier}")
        self.rows[table][identifier] = row

    def _read_sql_dump(self):
        self.context = "PostgreSQL SQL dump"
        for table, columns, row in iter_postgres_copy_rows(
            self.source, REQUIRED_COLUMNS
        ):
            if row is None:
                self._check_columns(table, columns)
            else:
                self._add_source_row(table, row)

    def _read_snapshot(self, source):
        self.context = "source snapshot"
        for table in REQUIRED_COLUMNS:
            columns = {
                row["name"] for row in source.execute(f'PRAGMA table_info("{table}")')
            }
            self._check_columns(table, columns)
            for raw in source.execute(f'SELECT * FROM "{table}" ORDER BY rowid'):
                self._add_source_row(table, dict(raw))

    @staticmethod
    def _valid_byu_id(raw):
        byu_id = (raw or "").strip()
        return bool(re.fullmatch(r"\d{9}", byu_id)) and byu_id != "000000000"

    def _filter_excluded_users(self):
        users = self.rows["users"]
        # Legacy marks some faculty as students or without a BYU ID; owning a
        # collection is better evidence that they teach.
        owners = {row["owner"] for row in self.rows["collections"].values()}
        excluded = set()
        for identifier, row in users.items():
            if identifier in self.user_map:
                continue
            netid = (row["username"] or "").strip()
            unlikely_teacher = (
                not self._valid_byu_id(row["byu_person_id"])
                or str(row["account_type"]).strip() == "3"
            )
            if not netid or (unlikely_teacher and identifier not in owners):
                excluded.add(identifier)
            elif len(netid) > 8:
                self.long_netids.append({"legacy_user": identifier, "netid": netid})
                excluded.add(identifier)
            elif unlikely_teacher:
                self.kept_owners[identifier] = netid
        self.skipped_users = {
            identifier: {
                "netid": users[identifier]["username"],
                "byu_person_id": users[identifier]["byu_person_id"],
                "account_type": users[identifier]["account_type"],
            }
            for identifier in excluded
        }

        # Associations identify users by netid, so do not exclude associations
        # when another retained legacy account has the same netid.
        retained_netids = {
            row["username"]
            for identifier, row in users.items()
            if identifier not in excluded
        }
        excluded_netids = {
            users[identifier]["username"] for identifier in excluded
        } - retained_netids
        for identifier in excluded:
            del users[identifier]
        self.counts["users"]["skipped"] = len(excluded)
        for table in ("user_collections_assoc", "resource_access"):
            identifiers = [
                identifier
                for identifier, row in self.rows[table].items()
                if row["username"] in excluded_netids
            ]
            for identifier in identifiers:
                del self.rows[table][identifier]
            self.counts[table]["skipped"] = len(identifiers)

    def _filter_excluded_owned_collections(self):
        excluded_collections = {
            identifier
            for identifier, row in self.rows["collections"].items()
            if row["owner"] in self.skipped_users
        }
        excluded_contents = {
            identifier
            for identifier, row in self.rows["contents"].items()
            if row["collection_id"] in excluded_collections
        }
        excluded = {
            "collections": excluded_collections,
            "contents": excluded_contents,
        }
        for table, field, parent_ids in (
            ("subtitles", "content_id", excluded_contents),
            ("user_collections_assoc", "collection_id", excluded_collections),
        ):
            excluded[table] = {
                identifier
                for identifier, row in self.rows[table].items()
                if row[field] in parent_ids
            }
        for table, identifiers in excluded.items():
            for identifier in identifiers:
                del self.rows[table][identifier]
            self.counts[table]["skipped"] += len(identifiers)

    def _filter_unreferenced_resources(self):
        """Leave out resources with no imported content, media file, or access grant.

        YouTube content gets per-video resources instead of its legacy one.
        """
        referenced = {
            row["resource_id"]
            for row in self.rows["files"].values()
            if (row["filepath"] or "").strip() not in ("", "empty")
        } | {row["resource_id"] for row in self.rows["resource_access"].values()}
        for row in self.rows["contents"].values():
            if row["collection_id"] not in self.rows["collections"]:
                continue
            if parse_youtube_video_id((row["url"] or "").strip()):
                continue
            source_file = self.rows["files"].get(row["file_id"])
            if source_file is not None:
                referenced.add(source_file["resource_id"])
            if row["resource_id"] != LEGACY_URL_ONLY_RESOURCE_ID:
                referenced.add(row["resource_id"])
        referenced.discard(LEGACY_URL_ONLY_RESOURCE_ID)
        unreferenced = set(self.rows["resources"]) - referenced
        for identifier in unreferenced:
            del self.rows["resources"][identifier]
        self.counts["resources"]["skipped"] += len(unreferenced)

    def _expand_course_sections(self):
        courses = {}
        for identifier, row in self.rows["courses"].items():
            self.context = f"courses[{identifier}]"
            raw_sections = row["section_number"] or ""
            if not re.search(r"[,-]", raw_sections):
                courses[identifier] = row

                continue
            raw_list = re.split(r"[,-]", raw_sections)
            if any(not raw_section.strip() for raw_section in raw_list):
                self.invalid_courses.append(
                    {
                        "legacy_course": identifier,
                        "department": row["department"],
                        "catalog_number": row["catalog_number"],
                        "section_number": raw_sections,
                        "error": "empty section",
                    }
                )
                continue
            sections = []
            for raw_section in raw_list:
                section = raw_section.strip().replace("O", "0").zfill(3)
                if section not in sections:
                    sections.append(section)

            for index, section in enumerate(sections):
                # Keep the original mapping for the first section; additional
                # sections get stable IDs so course reruns are safe.
                source_id = (
                    identifier if index == 0 else f"{identifier}:section:{section}"
                )
                courses[source_id] = {
                    **row,
                    "id": source_id,
                    "section_number": section,
                    "_source_row": row,
                }

        self.rows["courses"] = courses

    def mapped(self, source_type, source_id, model):
        mapping = LegacySourceMap.objects.filter(
            source_system="legacy", source_type=source_type, source_id=str(source_id)
        ).first()
        if mapping is None:
            return None
        if mapping.target_model != model.__name__:
            raise BulkImportError(
                f"Source map {source_type}/{source_id} targets {mapping.target_model}, expected {model.__name__}."
            )
        target = model.objects.filter(pk=mapping.target_id).first()
        if target is None:
            raise BulkImportError(
                f"Stale source map {source_type}/{source_id}: target {mapping.target_id} no longer exists."
            )
        if source_type == "course" and target.yearterm != self.yearterm:
            raise BulkImportError(
                f"Course {source_id} was already mapped to term {target.yearterm}; refusing to change its term."
            )
        return target

    def record(self, source_type, source_id, target, metadata):
        LegacySourceMap.objects.create(
            source_system="legacy",
            source_type=source_type,
            source_id=str(source_id),
            target_model=type(target).__name__,
            target_id=target.pk,
            metadata=metadata,
        )

    def _transfer(self):
        steps = [
            ("users", "user", User, self._user),
            ("courses", "course", Course, self._course),
            ("resources", "resource", Resource, self._resource),
            ("collections", "collection", Playlist, self._collection),
            ("files", "file", ResourceFile, self._file),
            ("contents", "content", Content, self._content),
            ("subtitles", "subtitle", Subtitle, self._subtitle),
            (
                "user_collections_assoc",
                "collection_access",
                PlaylistUserAccess,
                self._collection_access,
            ),
            (
                "resource_access",
                "resource_access",
                ResourceAccess,
                self._resource_access,
            ),
        ]
        for table, source_type, model, handler in steps:
            for identifier, row in self.rows[table].items():
                self.context = f"{table}[{identifier}]"
                if table in {"files", "resource_access"} and (
                    row["resource_id"] not in self.objects["resources"]
                ):
                    self.counts[table]["skipped"] += 1
                    continue
                if (
                    table == "contents"
                    and row["collection_id"] not in self.objects["collections"]
                ):
                    self.counts[table]["skipped"] += 1
                    continue
                if table == "subtitles":
                    content = self.objects["contents"].get(row["content_id"])
                    if content is not None and not has_cues(
                        subtitle_cues(row["content"])
                    ):
                        self.empty_subtitles.append(row["id"])
                        content = None
                    if content is None:
                        self.counts[table]["skipped"] += 1
                        continue
                if table in {"user_collections_assoc", "resource_access"} and (
                    not self.users_by_netid.get(row["username"])
                ):
                    self.counts[table]["skipped"] += 1
                    continue
                target = self.mapped(source_type, identifier, model)
                created = False
                if target is None:
                    target, created = handler(row)
                    if target is None:
                        self.counts[table]["skipped"] += 1
                        continue
                    self.record(
                        source_type,
                        identifier,
                        target,
                        {
                            "bulk_import": True,
                            "table": table,
                            "source_row": row.get("_source_row", row),
                            "yearterm": self.yearterm if table == "courses" else None,
                            "media_pending": table in {"files", "subtitles"},
                        },
                    )
                    self.counts[table][OUTCOMES[created]] += 1
                    if created:
                        self._timestamps(target, row)
                else:
                    if table == "users" and identifier in self.user_map:
                        if target.username != self.user_map[identifier]:
                            raise BulkImportError(
                                "--user-map conflicts with the existing source mapping."
                            )
                    if table == "contents":
                        events = self._events(row["annotations"], annotations=True)
                        clips = self._events(row["clips"])
                        if (events or clips) and target.overlay_id is None:
                            raise BulkImportError(
                                "Mapped content has legacy tool items/clips but no overlay. "
                                "Review the incomplete prior import before rerunning."
                            )
                    self.counts[table]["reused"] += 1

                self.objects[table][identifier] = target
                if table == "users" and row["username"]:
                    self.users_by_netid[row["username"]].append(target)

    def _require(self, table, identifier):
        target = self.objects[table].get(identifier)
        if target is None:
            if table == "users" and identifier in self.skipped_users:
                skipped_user = self.skipped_users[identifier]
                raise BulkImportError(
                    f"Required owner with netid {skipped_user['netid']!r} "
                    f"({identifier}) was excluded (BYU Person ID "
                    f"{skipped_user['byu_person_id']!r}, "
                    f"account_type={skipped_user['account_type']!r}); "
                    "cannot import this collection without an owner."
                )
            raise BulkImportError(
                f"Missing, deleted, or unimported {table} reference: {identifier!r}."
            )
        return target

    def _user_by_netid(self, netid):
        users = {user.pk: user for user in self.users_by_netid.get(netid, [])}
        if len(users) != 1:
            raise BulkImportError(
                f"Legacy username {netid!r} resolves to {len(users)} users; resolve users with --user-map."
            )
        return next(iter(users.values()))

    def _save(self, target):
        if isinstance(target, Resource):
            target.normalize_text_fields()
        for field in target._meta.fields:
            value = getattr(target, field.attname)
            if (
                field.max_length
                and isinstance(value, str)
                and len(value) > field.max_length
            ):
                raise BulkImportError(
                    f"{type(target).__name__}.{field.name} exceeds {field.max_length} characters."
                )
        if isinstance(target, (Resource, ResourceFile)):
            # SQL-only import: bypass identifier generation and file/checksum I/O.
            if isinstance(target, Resource):
                target.imdb_id = None
            else:
                target.barcode = None
            Model.save(target)
        else:
            target.save()
        return target

    def _timestamps(self, target, row):
        values = {}
        for old, new in (("created", "created_at"), ("updated", "updated_at")):
            if hasattr(target, new) and row.get(old) not in (None, ""):
                values[new] = self._datetime(row[old])
        if isinstance(target, User):
            if row.get("created"):
                values["date_joined"] = self._datetime(row["created"])
            if row.get("last_login"):
                values["last_login"] = self._datetime(row["last_login"])
        if isinstance(target, ResourceAccess) and row.get("last_verified"):
            values["last_verified"] = self._datetime(row["last_verified"])
        if values:
            type(target).objects.filter(pk=target.pk).update(**values)

    @staticmethod
    def _datetime(raw):
        if raw is None or (isinstance(raw, str) and raw.strip().casefold() == "na"):
            return None
        try:
            if isinstance(raw, datetime.datetime):
                value = raw
            elif isinstance(raw, (int, float)) or re.fullmatch(
                r"[+-]?\d+(?:\.\d+)?", str(raw).strip()
            ):
                value = datetime.datetime.fromtimestamp(float(raw), tz=datetime.UTC)
            else:
                text = str(raw).strip()
                value = parse_datetime(text)
                if value is None:
                    value = LegacyBulkImporter._text_datetime(text)
        except (ValueError, OverflowError, OSError) as exc:
            raise BulkImportError(f"Invalid legacy timestamp {raw!r}: {exc}") from exc
        if value is None:
            raise BulkImportError(f"Invalid legacy timestamp: {raw!r}")
        # Only timestamps without an explicit timezone inherit Django TIME_ZONE.
        return timezone.make_aware(value) if timezone.is_naive(value) else value

    @staticmethod
    def _text_datetime(text):
        match = _LEGACY_TEXT_TIMESTAMP.fullmatch(text)
        if match is None:
            return None
        month = _LEGACY_MONTHS.get(match["month"].lower())
        if month is None:
            raise ValueError(f"Unknown month {match['month']!r}.")
        zone = match["zone"].upper()
        minutes = _LEGACY_ZONE_MINUTES.get(zone)
        if minutes is None:
            offset = re.fullmatch(r"(?:GMT|UTC)?([+-])(\d{2}):?(\d{2})", zone)
            if offset is None:
                raise ValueError(
                    f"Unsupported timezone {zone!r}; refusing to guess its offset."
                )
            hours, remainder = int(offset[2]), int(offset[3])
            if hours > 23 or remainder > 59:
                raise ValueError(f"Invalid timezone offset {zone!r}.")
            minutes = (hours * 60 + remainder) * (-1 if offset[1] == "-" else 1)
        value = datetime.datetime.fromisoformat(
            f"{match['year']}-{month:02d}-{int(match['day']):02d}T{match['time']}"
        )
        return value.replace(
            tzinfo=datetime.timezone(datetime.timedelta(minutes=minutes))
        )

    @staticmethod
    def _boolean(raw, default=False):
        if raw is None:
            return default
        if raw in (True, 1, "1", "t", "true"):
            return True
        if raw in (False, 0, "0", "f", "false"):
            return False
        raise BulkImportError(f"Invalid legacy boolean: {raw!r}")

    @staticmethod
    def _name(queryset, field, raw, identifier, limit):
        base = (raw or "Untitled").strip() or "Untitled"
        base = base[:limit]
        if not queryset.filter(**{field: base}).exists():
            return base
        suffix = f" [legacy {identifier}]"
        candidate = base[: limit - len(suffix)] + suffix
        if queryset.filter(**{field: candidate}).exists():
            raise BulkImportError(
                f"Name collision even after legacy-ID suffix: {candidate!r}"
            )
        return candidate

    def _user(self, row):
        if row["id"] in self.user_map:
            target = User.objects.filter(username=self.user_map[row["id"]]).first()
            if target is None:
                raise BulkImportError("--user-map must name an existing target user.")
            return target, False
        netid = (row["username"] or "").strip()
        candidates = list(User.objects.filter(netid__iexact=netid).order_by("pk"))
        if len(candidates) > 1:
            identifiers = ", ".join(str(user.pk) for user in candidates)
            raise BulkImportError(
                f"Netid {netid!r} belongs to multiple target users ({identifiers}); "
                "supply --user-map to choose one."
            )
        if candidates:
            return candidates[0], False
        first, _, last = (row["account_name"] or "").strip().partition(" ")
        # Legacy stores the BYU Person ID, not the BYU ID that login matches on,
        # so login renames this account once the user first signs in.
        user = User(
            username=LEGACY_USERNAME_PREFIX + netid,
            netid=netid,
            email=row["email"] or "",
            first_name=first,
            last_name=last,
            privilege_level=PrivilegeLevel.STUDENT,
            is_superuser=False,
        )
        user.set_unusable_password()
        return self._save(user), True

    def _create_overlay(self, *, name, resource, owner):
        values = {"name": name, "resource": resource, "owner": owner}
        if any(
            field.name == "retired" for field in Overlay._meta.local_concrete_fields
        ):
            return Overlay.objects.create(**values, retired=False)

        table = Overlay._meta.db_table
        if self._overlay_has_retired_column is None:
            with connection.cursor() as cursor:
                columns = connection.introspection.get_table_description(cursor, table)
            self._overlay_has_retired_column = any(
                column.name == "retired" for column in columns
            )
        if not self._overlay_has_retired_column:
            return Overlay.objects.create(**values)

        # Some target databases retain this required column after the model has
        # dropped it. Supply False without changing model or migration state.
        overlay = Overlay(**values)
        fields = [
            field
            for field in Overlay._meta.local_concrete_fields
            if not field.primary_key
        ]
        params = [
            field.get_db_prep_save(field.pre_save(overlay, add=True), connection)
            for field in fields
        ] + [False]
        quote = connection.ops.quote_name
        columns = ", ".join(quote(field.column) for field in fields)
        placeholders = ", ".join("%s" for _ in params)
        with connection.cursor() as cursor:
            cursor.execute(
                f"INSERT INTO {quote(table)} ({columns}, {quote('retired')}) "
                f"VALUES ({placeholders})",
                params,
            )
        return Overlay.objects.get(**values)

    def _course(self, row):
        department = (row["department"] or "").strip().upper()
        # Remove separate course-number tokens with their suffixes, then any
        # remaining digits, before matching complete legacy department names.
        department = re.sub(r"\b\d+[A-Z]?\b", "", department)
        department = re.sub(r"\d+", "", department)
        department_parts = department.split()
        if len(department_parts) > 1:
            department_parts = [
                part for part in department_parts if re.fullmatch(r"[A-Z&]+", part)
            ]
        department = " ".join(department_parts)
        department = _LEGACY_DEPARTMENT_ALIASES.get(department, department)
        department_parts = department.split()
        if len(department_parts) > 1 and department not in {"PHY S", "C S"}:
            if department_parts[0] == "REL":
                department = "REL " + "".join(department_parts[1:])
            else:
                department = "".join(department_parts)
        catalog_number = (row["catalog_number"] or "").strip().upper()
        # Correct numeric tokens without turning department text like SOC into S0C.
        catalog_number = re.sub(
            r"(?<![A-Z0-9])[0-9O]+[A-Z]?(?![A-Z0-9])",
            lambda match: match.group().replace("O", "0"),
            catalog_number,
        )
        catalog_match = re.search(r"\d[\dO]*[A-Z]?", catalog_number)
        if catalog_match:
            catalog_number = catalog_match.group().replace("O", "0")
        suffixed = re.fullmatch(r"(\d{1,3})([A-Z])", catalog_number)
        if suffixed:
            catalog_number = suffixed[1].zfill(3) + suffixed[2]
        else:
            catalog_number = catalog_number.zfill(3)
        values = {
            "dept": department,
            "catalog_number": catalog_number,
            "section_number": (row["section_number"] or "")
            .strip()
            .replace("O", "0")
            .zfill(3),
            "yearterm": self.yearterm,
        }
        course = Course(**values)
        try:
            course.full_clean(validate_unique=False, validate_constraints=False)
        except ValidationError as exc:
            self.invalid_courses.append(
                {
                    "legacy_course": row["id"],
                    "department": row["department"],
                    "catalog_number": row["catalog_number"],
                    "section_number": row["section_number"],
                    "normalized": values,
                    "error": "; ".join(exc.messages),
                }
            )
            return None, False
        existing = Course.objects.filter(**values).first()
        return (existing, False) if existing else (self._save(course), True)

    def _resource(self, row):
        media_type = (row["resource_type"] or "").strip().lower()
        if media_type not in {
            "vid",
            "video",
            "aud",
            "audio",
            "txt",
            "text",
            "www",
            "web",
            "online-media",
        }:
            raise BulkImportError(f"Unknown resource_type: {media_type!r}")
        name = (
            normalize_whitespace(row["resource_name"] or "")[:255].rstrip()
            or "Untitled"
        )
        disambiguator = ""
        if Resource.objects.filter(name=name, name_disambiguator="").exists():
            disambiguator = f"legacy {row['id']}"
        if Resource.objects.filter(
            name=name, name_disambiguator=disambiguator
        ).exists():
            raise BulkImportError(f"Resource name/disambiguator collision: {name!r}")
        requester = ""
        email = row["requester_email"]
        if email:
            matches = [
                user
                for user in self.objects["users"].values()
                if user.email.lower() == email.lower()
            ]
            usernames = {user.username for user in matches}
            if len(usernames) == 1:
                candidate = next(iter(usernames))
                # An imported user's placeholder username changes at first login,
                # so it can't identify the requester later.
                if len(candidate) <= 9 and not candidate.startswith(
                    LEGACY_USERNAME_PREFIX
                ):
                    requester = candidate
        resource = Resource(
            name=name,
            name_disambiguator=disambiguator,
            media_type=map_legacy_media_type(media_type),
            requester_username=requester,
            copyrighted=self._boolean(row["copyrighted"], default=True),
            physical_copy_exists=self._boolean(row["physical_copy_exists"]),
            views=int(row["views"] or 0),
            notes="",
        )
        return self._save(resource), True

    def _collection(self, row):
        owner = self._require("users", row["owner"])
        # Legacy let staff own collections, but only instructors can own
        # playlists here. A student override means an admin chose to keep this
        # person a student.
        if (
            not owner.is_instructor
            and owner.privilege_level_override != PrivilegeLevel.STUDENT
        ):
            owner.privilege_level_override = PrivilegeLevel.INSTRUCTOR
            owner.privilege_level_override_expires_at = (
                timezone.now() + datetime.timedelta(days=548)
                if row["owner"] in self.kept_owners
                else default_override_expiry()
            )
            owner.save(
                update_fields=[
                    "privilege_level_override",
                    "privilege_level_override_expires_at",
                ]
            )
        return self._save(
            Playlist(
                owner=owner,
                name=self._name(
                    Playlist.objects.filter(owner=owner),
                    "name",
                    row["collection_name"],
                    row["id"],
                    255,
                ),
                published=self._boolean(row["published"]),
                archived=self._boolean(row["archived"]),
            )
        ), True

    def _file(self, row):
        resource = self._require("resources", row["resource_id"])
        files = ResourceFile.objects.filter(resource=resource)
        if (row["file_version"] or "").strip() == DEFAULT_LABEL:
            # The plain name goes to the file legacy played for this label.
            first = self.source_files_by_version[
                (row["resource_id"], row["file_version"] or "")
            ][0]
            version = UNLABELED_VERSION
            if first["id"] != row["id"]:
                version += f" [legacy {row['id']}]"
        else:
            version = self._name(files, "version", row["file_version"], row["id"], 100)
        source_resource = self.rows["resources"][row["resource_id"]]
        target = ResourceFile(
            resource=resource,
            version=version,
            file="",
            checksum=None,
            checksum_at=None,
            full_video=self._boolean(source_resource["full_video"], default=True),
            notes="",
        )
        return self._save(target), True

    def _content(self, row):
        playlist = self._require("collections", row["collection_id"])
        resource_id = row["resource_id"]
        file_id = row["file_id"]
        url = (row["url"] or "").strip()
        video_id = parse_youtube_video_id(url)
        file = None
        file_guess = None
        resource = self.objects["resources"].get(resource_id)
        if not video_id and file_id and file_id != LEGACY_URL_ONLY_RESOURCE_ID:
            file = self.objects["files"].get(file_id)
            if file is None:
                return None, False
            source_file = self.rows["files"][file_id]
            if resource_id not in (
                None,
                "",
                LEGACY_URL_ONLY_RESOURCE_ID,
                source_file["resource_id"],
            ):
                return None, False
        elif not video_id and resource is not None:
            candidates = self.source_files_by_version[
                (resource_id, row["file_version"] or "")
            ]
            if len(candidates) > 1:
                file_guess = "first of several files with the content's version"
            if not candidates and len(self.source_files_by_resource[resource_id]) == 1:
                candidates = self.source_files_by_resource[resource_id]
                file_guess = "only file on the resource; its version differs"
            if candidates:
                file = self.objects["files"].get(candidates[0]["id"])
        if video_id:
            # The same video shares one resource across playlists, as in the app.
            resource = get_or_create_youtube_resource(video_id, playlist.owner.username)
            if resource.name == UNTITLED_NAME:
                self.untitled_youtube_videos.add(video_id)
        elif file is not None:
            resource = file.resource
        else:
            if url:
                self.unusable_url_contents.append((row["id"], row["title"], url))
            return None, False
        target = self._save(
            Content(
                playlist=playlist,
                resource=resource,
                resource_file=file,
                title=self._name(
                    Content.objects.filter(playlist=playlist),
                    "title",
                    row["title"],
                    row["id"],
                    255,
                ),
                url=url,
                description=row["description"] or "",
                allow_definitions=self._boolean(row["allow_definitions"], default=True),
                allow_captions=self._boolean(row["allow_captions"], default=True),
                published=self._boolean(row["published"]),
                views=int(row["views"] or 0),
            )
        )
        if file_guess:
            self.file_guesses.append(
                {
                    "reason": file_guess,
                    "legacy_content": row["id"],
                    "content": target.pk,
                    "content_version": row["file_version"],
                    "imported_resource_file": file.pk,
                    "candidates": [
                        {
                            "legacy_file": source["id"],
                            "resource_file": self.objects["files"][source["id"]].pk,
                            "version": source["file_version"],
                            "filepath": source["filepath"],
                        }
                        for source in self.source_files_by_resource[resource_id]
                        if source["id"] in self.objects["files"]
                    ],
                }
            )
        annotations = self._events(row["annotations"], annotations=True)
        clips = self._events(row["clips"])
        if annotations or clips:
            for event in annotations:
                if annotation_model_for_type(event.get("type")) is None:
                    raise BulkImportError(
                        f"Unsupported tool type: {event.get('type')!r}"
                    )
            items = overlay_items(annotations, clips)
            for event in annotations:
                label = (
                    event.get("title") or event.get("label") or event.get("type", "")
                )
                event["title"] = str(label)[:255]
            untitled = sorted(
                (
                    clip
                    for clip in clips
                    if not (clip.get("title") or clip.get("label"))
                ),
                key=lambda clip: float(clip.get("start") or 0),
            )
            for number, clip in enumerate(untitled, start=1):
                clip["title"] = f"Clip {number}"
            for clip in clips:
                clip["title"] = str(clip.get("title") or clip["label"])[:255]
            group_key = (target.resource.pk, json.dumps(items, sort_keys=True))
            shared = self.shared_overlays.get(group_key)
            if shared is None:
                # Overlay names are unique per resource/owner, not per playlist.
                overlay = self._create_overlay(
                    name=self._name(
                        Overlay.objects.filter(
                            resource=target.resource, owner=playlist.owner
                        ),
                        "name",
                        f"Imported {target.title} Overlay",
                        row["id"],
                        255,
                    ),
                    resource=target.resource,
                    owner=playlist.owner,
                )
                import_annotations(overlay, target, annotations, clips)
                self.shared_overlays[group_key] = {
                    "target": overlay,
                    "items": items,
                    "content": target,
                    "legacy_id": row["id"],
                }
            else:
                overlay = shared["target"]
                target.overlay = overlay
                target.save(update_fields=["overlay", "updated_at"])
            self.record("overlay", str(target.pk), overlay, {})
        return target, True

    @staticmethod
    def _events(raw, annotations=False):
        if raw in (None, ""):
            return []
        try:
            events = json.loads(raw) if isinstance(raw, str) else raw
        except json.JSONDecodeError:
            if not annotations:
                raise BulkImportError("clips must contain valid JSON.") from None
            # Decode objects rather than splitting text, since comments may
            # themselves contain semicolons followed by spaces.
            events = []
            remaining = raw.strip()
            decoder = json.JSONDecoder()
            while remaining:
                event, end = decoder.raw_decode(remaining)
                events.append(event)
                remaining = remaining[end:].lstrip()
                if remaining:
                    if not remaining.startswith(";"):
                        raise BulkImportError(
                            "Expected ';' between legacy tool item objects."
                        )
                    remaining = remaining[1:].lstrip()
        if events is None:
            return []
        if isinstance(events, dict) and all(str(key).isdigit() for key in events):
            # Legacy saved some clip lists as objects keyed by position.
            events = [events[key] for key in sorted(events, key=int)]
        if isinstance(events, dict):
            events = [events]
        if not isinstance(events, list) or any(
            not isinstance(event, dict) for event in events
        ):
            raise BulkImportError(
                "Tool items/clips must be an object, a list of objects, or null."
            )
        for event in events:
            start = float(event.get("start", 0) or 0)
            end = float(event.get("end", start) or start)
            if (
                not math.isfinite(start)
                or not math.isfinite(end)
                or start < 0
                or end < start
            ):
                raise BulkImportError(
                    "Tool item/clip times must be finite, nonnegative, and end >= start."
                )
        return events

    def _guessed_language(self, row):
        guess = self.language_guesses.get(subtitle_cues(row["content"]))
        if guess is None:
            return None
        return Language.objects.filter(
            bcp47__in=[guess["iso639_1"], guess["iso639_3"]]
        ).first()

    @staticmethod
    def _unknown_language():
        language = Language.objects.filter(bcp47="und").first()
        if language is not None:
            return language
        name = "Unknown"
        suffix = 2
        while Language.objects.filter(language=name).exists():
            name = f"Unknown {suffix}"
            suffix += 1
        return Language.objects.create(language=name, bcp47="und")

    def _subtitle(self, row):
        content = self._require("contents", row["content_id"])
        language_code = (row["language"] or "").strip()
        language = None
        if language_code:
            languages = list(
                Language.objects.filter(
                    Q(bcp47__iexact=language_code) | Q(language__iexact=language_code)
                )
            )
            if len(languages) == 1:
                language = languages[0]
        detected = None
        if language is None or language.bcp47 in DEFAULT_LABEL_CODES:
            detected = self._guessed_language(row)
            if detected is not None:
                guess = self.language_guesses[subtitle_cues(row["content"])]
                self.relabelled.append(
                    {
                        "id": row["id"],
                        "from": (
                            language.language
                            if language
                            else language_code or "no label"
                        ),
                        "to": detected.language,
                        "confidence": confidence_level(guess["confidence"], True),
                        "editor": reverse("video_editor", args=[content.pk]),
                        "legacy_content": row["content_id"],
                    }
                )
                language = detected
        if language is None or (
            language.bcp47 in DEFAULT_LABEL_CODES and detected is None
        ):
            original_label = (
                language.language if language else language_code or "no label"
            )
            language = self._unknown_language()
            self.relabelled.append(
                {
                    "id": row["id"],
                    "from": original_label,
                    "to": language.language,
                    "confidence": "unavailable",
                    "editor": reverse("video_editor", args=[content.pk]),
                    "legacy_content": row["content_id"],
                }
            )
        owner = content.playlist.owner
        cues = self._add_subtitle_entry(row, content, language)
        group_key = (content.resource.pk, language.pk, cues)
        shared = self.shared_subtitles.get(group_key)
        if shared is not None:
            content.subtitle_tracks.add(shared["target"])
            return shared["target"], None

        target = Subtitle(
            resource=content.resource,
            owner=owner,
            language=language,
            name=self._name(
                Subtitle.objects.filter(
                    resource=content.resource, owner=owner, language=language
                ),
                "name",
                row["title"] or language.language,
                row["id"],
                255,
            ),
        )
        # Inline legacy cues remain in the source mapping until media is migrated.
        target.subtitles_file.name = ""
        subtitle = self._save(target)
        content.subtitle_tracks.add(subtitle)
        self.shared_subtitles[group_key] = {
            "target": subtitle,
            "items": cues,
            "content": content,
            "legacy_id": row["id"],
        }
        return subtitle, True

    def _add_subtitle_entry(self, row, content, language):
        cues = subtitle_cues(row["content"])
        self.subtitle_entries.append(
            {
                "id": row["id"],
                "label": language.language if language else "",
                "bcp47": language.bcp47 if language else None,
                "cues": cues,
                "resource_pk": content.resource.pk,
                "resource": content.resource.name,
                "editor": reverse("video_editor", args=[content.pk]),
                "legacy_content": row["content_id"],
            }
        )
        return cues

    @staticmethod
    def _user_label(user):
        name = user.get_full_name()
        return (
            f"{name} ({user.netid})" if name and user.netid else name or user.username
        )

    def _assign_shared_owners(self):
        """Give each shared overlay or subtitle to the owner of its oldest content."""
        self.context = "shared overlays and subtitles"
        for kind, groups in (
            ("overlay", self.shared_overlays),
            ("subtitles", self.shared_subtitles),
        ):
            for group in groups.values():
                target = group["target"]
                contents = list(
                    target.contents.select_related("playlist__owner").order_by(
                        "created_at", "pk"
                    )
                )
                if len(contents) < 2:
                    continue
                owner = contents[0].playlist.owner
                if target.owner_id != owner.pk:
                    siblings = type(target).objects.filter(
                        resource=target.resource, owner=owner
                    )
                    if isinstance(target, Subtitle):
                        siblings = siblings.filter(language=target.language)
                    target.name = self._name(
                        siblings, "name", target.name, group["legacy_id"], 255
                    )
                    target.owner = owner
                    target.save(update_fields=["name", "owner", "updated_at"])
                owner_label = self._user_label(owner)
                self.shared.append(
                    {
                        "kind": kind,
                        "target": target.pk,
                        "name": target.name,
                        "resource": target.resource.name,
                        "owner": owner_label,
                        "read_only": sorted(
                            {self._user_label(c.playlist.owner) for c in contents}
                            - {owner_label}
                        ),
                        "videos": len(contents),
                    }
                )

    def _find_near_misses(self):
        """Pairs of overlays or subtitle tracks on one resource that differ only slightly."""
        self.context = "near-identical overlays and subtitles"
        candidates = defaultdict(list)
        for (resource_pk, _), group in self.shared_overlays.items():
            candidates[("overlay", resource_pk)].append(group)
        for (resource_pk, language_pk, _), group in self.shared_subtitles.items():
            candidates[("subtitles", resource_pk, language_pk)].append(group)
        for (kind, *_), groups in candidates.items():
            describe = (
                describe_overlay_difference
                if kind == "overlay"
                else describe_subtitle_difference
            )
            for first, second in itertools.combinations(groups, 2):
                difference = describe(first["items"], second["items"])
                if difference:
                    self.near_misses.append(
                        {
                            "kind": kind,
                            "resource": first["target"].resource.name,
                            "difference": difference,
                            "targets": [g["target"].pk for g in (first, second)],
                            "pair": [
                                (
                                    reverse("video_editor", args=[g["content"].pk]),
                                    g["legacy_id"],
                                )
                                for g in (first, second)
                            ],
                        }
                    )

    def _write_report(self):
        """Everything the import listed or guessed, as JSON for people and scripts.

        Items name imported objects by primary key and record what the import
        chose, so a follow-up script can skip anything edited since.
        """
        self.context = f"report ({self.report_path})"
        subtitles = self.objects["subtitles"]
        cue_repairs = {}
        for legacy_id, subtitle in subtitles.items():
            cues = repaired_cues(self.rows["subtitles"][legacy_id]["content"])
            if cues and subtitle.pk not in cue_repairs:
                cue_repairs[subtitle.pk] = {
                    "legacy_subtitle": legacy_id,
                    "subtitle": subtitle.pk,
                    "cues": cues,
                }
        self.report = {
            "existing_users_without_netid": list(
                User.objects.filter(Q(netid__isnull=True) | Q(netid=""))
                .order_by("username")
                .values_list("username", flat=True)
            ),
            "kept_owners": [
                {
                    "legacy_user": legacy_id,
                    "user": self.objects["users"][legacy_id].pk,
                    "netid": netid,
                }
                for legacy_id, netid in sorted(self.kept_owners.items())
                if legacy_id in self.objects["users"]
            ],
            "long_netids": self.long_netids,
            "invalid_courses": self.invalid_courses,
            "unusable_url_contents": [
                {"legacy_content": legacy_id, "title": title, "url": url}
                for legacy_id, title, url in self.unusable_url_contents
            ],
            "untitled_youtube_videos": sorted(self.untitled_youtube_videos),
            "empty_subtitles": self.empty_subtitles,
            "shared": self.shared,
            "near_identical": [
                {
                    "kind": pair["kind"],
                    "resource": pair["resource"],
                    "difference": pair["difference"],
                    "items": [
                        {"legacy_id": legacy_id, "editor": editor, "target": target}
                        for (editor, legacy_id), target in zip(
                            pair["pair"], pair["targets"]
                        )
                    ],
                }
                for pair in self.near_misses
            ],
            "relabelled_subtitles": [
                {
                    "legacy_subtitle": track["id"],
                    "subtitle": subtitles[track["id"]].pk,
                    "legacy_content": track["legacy_content"],
                    "editor": track["editor"],
                    "legacy_label": track["from"],
                    "imported_language": track["to"],
                    "confidence": track["confidence"],
                }
                for track in self.relabelled
                if track["id"] in subtitles
            ],
            "subtitle_label_flags": [
                {
                    "resource": flag["resource"],
                    "labels": flag["labels"],
                    "subtitles": [
                        {
                            "legacy_subtitle": legacy_id,
                            "subtitle": subtitles[legacy_id].pk,
                            "imported_language": subtitles[legacy_id].language.language,
                            "editor": editor,
                            "legacy_content": legacy_content,
                        }
                        for legacy_id, editor, legacy_content in flag["subtitles"]
                    ],
                    "suggestion": flag["suggestion"],
                }
                for flag in self.subtitle_language_flags()
            ],
            "file_choices": self.file_guesses,
            "cue_timing_repairs": list(cue_repairs.values()),
            "duplicate_files": self.duplicate_files,
        }
        self.report_path.write_text(
            json.dumps(
                {
                    "written_at": timezone.now().isoformat(),
                    "committed": self.commit,
                    "subtitle_language_detection_skipped": self.detection_skipped,
                    **self.report,
                },
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )

    def _find_duplicate_files(self):
        """Legacy files in different resources that point at the same media file."""
        self.context = "duplicate legacy files"
        resources_by_path = defaultdict(set)
        for identifier in self.objects["files"]:
            row = self.rows["files"][identifier]
            path = (row["filepath"] or "").strip()
            if path:
                resources_by_path[path].add(row["resource_id"])
        self.duplicate_files = [
            {
                "path": path,
                "resources": [
                    {"resource": resource.pk, "name": resource.name}
                    for resource in sorted(
                        (self.objects["resources"][r] for r in resource_ids),
                        key=lambda resource: resource.name,
                    )
                ],
            }
            for path, resource_ids in sorted(resources_by_path.items())
            if len(resource_ids) > 1
        ]

    def _subtitle_cue_groups(self):
        groups = defaultdict(list)
        for entry in self.subtitle_entries:
            groups[(entry["resource_pk"], entry["cues"])].append(entry)
        return groups.values()

    def _detect_subtitle_languages(self):
        """Guess the language of each distinct set of subtitle cues."""
        self.context = "subtitle language detection"
        first_with_cues = {}
        for identifier, row in self.rows["subtitles"].items():
            first_with_cues.setdefault(subtitle_cues(row["content"]), identifier)
        texts = {
            identifier: subtitle_text(cues)
            for cues, identifier in first_with_cues.items()
            if subtitle_text(cues).strip()
        }
        detection, self.detection_skipped = detect_languages(texts)
        if detection is None:
            return
        self.supported_languages = set(detection["supported"])
        self.language_guesses = {
            cues: detection["detected"][identifier]
            for cues, identifier in first_with_cues.items()
            if identifier in detection["detected"]
        }

    def subtitle_language_flags(self):
        """Subtitle tracks whose language label looks wrong, with a suggested label.

        Identical cues labelled differently, a blank label, a label the detector
        can't recognize, or a label that disagrees with the detected language all
        get flagged.
        """
        supported = self.supported_languages
        flags = []
        for entries in self._subtitle_cue_groups():
            labels = {entry["label"] for entry in entries}
            guess = self.language_guesses.get(entries[0]["cues"])
            label_codes = {entry["bcp47"] for entry in entries if entry["bcp47"]}
            labels_supported = not supported or (
                label_codes - DEFAULT_LABEL_CODES - PLACEHOLDER_LANGUAGE_CODES
                <= supported
            )
            disagrees = guess is not None and any(
                detected_code(guess, code) != code for code in label_codes
            )
            resolved = {entry["bcp47"] or "" for entry in entries}
            if (
                len(resolved) < 2
                and "" not in resolved
                and labels_supported
                and not disagrees
            ):
                continue
            suggestion = None
            if guess is not None:
                language = Language.objects.filter(
                    bcp47__in=[guess["iso639_1"], guess["iso639_3"]]
                ).first()
                suggestion = (
                    language.language if language else guess["iso639_3"],
                    confidence_level(
                        guess["confidence"],
                        label_codes - DEFAULT_LABEL_CODES - PLACEHOLDER_LANGUAGE_CODES
                        <= supported,
                    ),
                )
            flags.append(
                {
                    "resource": entries[0]["resource"],
                    "labels": sorted(labels),
                    "subtitles": [
                        (entry["id"], entry["editor"], entry["legacy_content"])
                        for entry in entries
                    ],
                    "suggestion": suggestion,
                }
            )
        return flags

    def _collection_access(self, row):
        user = self._user_by_netid(row["username"])
        playlist = self._require("collections", row["collection_id"])
        role = map_legacy_collection_role(row["account_role"])
        if role is None:
            raise BulkImportError(
                f"Unknown collection account_role: {row['account_role']!r}"
            )
        # Legacy student assignments have no term to scope them to.
        if role == PlaylistRole.STUDENT:
            return None, False
        return PlaylistUserAccess.objects.get_or_create(
            playlist=playlist, user=user, playlist_role=role
        )

    def _resource_access(self, row):
        user = self._user_by_netid(row["username"])
        resource = self._require("resources", row["resource_id"])
        return ResourceAccess.objects.get_or_create(user=user, resource=resource)

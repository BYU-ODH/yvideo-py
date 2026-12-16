from io import StringIO
import json
import sqlite3
from unittest import mock

from django.core.management import call_command
from django.test import TransactionTestCase

from core.factories import LanguageFactory
from core.models import Clip
from core.models import Content
from core.models import Overlay
from core.models import Subtitle
from core.testing import make_legacy_source
from core.testing import read_import_report

SKIP = {"type": "Skip", "start": 10, "end": 20, "layer": 0}
MUTE = {"type": "Mute", "start": 30, "end": 40, "layer": 1}
CUES = [{"start": 1.0, "end": 2.0, "text": f"line {n}"} for n in range(40)]


def add_resource(db, resource_id, filepath):
    db.execute(
        "INSERT INTO resources (id, resource_name, resource_type, requester_email,"
        " copyrighted, physical_copy_exists, full_video, views, metadata)"
        " VALUES (?, ?, 'video', '', 'false', 'false', 'true', 0, '')",
        (resource_id, f"Film {resource_id}"),
    )
    db.execute(
        "INSERT INTO files (id, resource_id, filepath, file_version, metadata)"
        " VALUES (?, ?, ?, 'v1', '')",
        (f"f-{resource_id}", resource_id, filepath),
    )


def add_content(db, content_id, collection_id, created, annotations=None):
    db.execute(
        "INSERT INTO contents (id, created, title, collection_id, resource_id, file_id,"
        " file_version, url, description, allow_definitions, allow_captions, views,"
        " published, annotations, clips)"
        " VALUES (?, ?, ?, ?, 'r1', 'f-r1', 'v1', '', '', 'true', 'true', 0, 'true', ?, NULL)",
        (
            content_id,
            created,
            f"Video {content_id}",
            collection_id,
            json.dumps(annotations) if annotations else None,
        ),
    )


def add_subtitle(db, subtitle_id, content_id, language, cues):
    db.execute(
        "INSERT INTO subtitles (id, title, language, content, content_id)"
        " VALUES (?, 'Subtitles', ?, ?, ?)",
        (subtitle_id, language, json.dumps(cues), content_id),
    )


class LegacySharingTests(TransactionTestCase):
    def setUp(self):
        self.source = make_legacy_source(self)
        with sqlite3.connect(self.source) as db:
            db.execute(
                "INSERT INTO users (id, username, byu_person_id, email, account_name,"
                " account_type) VALUES ('u2', 'rroe', '111222333', '', 'Rita Roe', 2)"
            )
            db.execute(
                "INSERT INTO collections (id, collection_name, owner, published, archived)"
                " VALUES ('c2', 'French 101', 'u2', 'true', 'false')"
            )
            add_resource(db, "r1", "films/one.mp4")

    def import_source(self, detected=None):
        output = StringIO()
        detection = {"supported": ["en", "es"], "detected": detected or {}}
        with mock.patch(
            "core.legacy_migration.bulk_import.detect_languages",
            return_value=(detection, None),
        ):
            call_command(
                "import_legacy_data",
                source=str(self.source),
                yearterm="20265",
                commit=True,
                stdout=output,
            )
        return output.getvalue()

    def test_identical_overlays_are_shared_and_owned_by_the_oldest_video(self):
        with sqlite3.connect(self.source) as db:
            add_content(db, "k1", "c1", "2022-01-01", [SKIP, MUTE])
            # Same tool items, but with legacy editor bookkeeping and time formats that differ.
            add_content(
                db,
                "k2",
                "c2",
                "2020-01-01",
                [
                    {**MUTE, "icon": "x.svg", "layer": 4},
                    {**SKIP, "active": True, "start": "10"},
                ],
            )

        self.import_source()

        overlay = Overlay.objects.get()
        self.assertEqual(overlay.contents.count(), 2)
        self.assertEqual(overlay.owner.netid, "rroe")
        (shared,) = read_import_report(self.source)["shared"]
        self.assertEqual(shared["target"], overlay.pk)
        self.assertEqual(shared["read_only"], ["Jane Doe (jdoe)"])

    def test_an_overlay_with_extra_items_is_kept_separate_and_reported(self):
        with sqlite3.connect(self.source) as db:
            add_content(db, "k1", "c1", "2022-01-01", [SKIP])
            add_content(db, "k2", "c2", "2020-01-01", [SKIP, MUTE])

        self.import_source()

        self.assertEqual(Overlay.objects.count(), 2)
        (pair,) = read_import_report(self.source)["near_identical"]
        self.assertIn("adds 1 tool item(s)", pair["difference"])
        self.assertEqual(
            {item["target"] for item in pair["items"]},
            set(Overlay.objects.values_list("pk", flat=True)),
        )

    def test_subtitles_are_shared_but_a_typo_fixed_copy_is_kept_and_reported(self):
        LanguageFactory(bcp47="en", language="English")
        fixed = [*CUES[:-1], {**CUES[-1], "text": "line 39 fixed"}]
        with sqlite3.connect(self.source) as db:
            for content_id, collection_id in (("k1", "c1"), ("k2", "c2"), ("k3", "c2")):
                add_content(db, content_id, collection_id, "2021-01-01")
            add_subtitle(db, "s1", "k1", "English", CUES)
            add_subtitle(db, "s2", "k2", "en", CUES)
            add_subtitle(db, "s3", "k3", "English", fixed)

        output = self.import_source()

        self.assertEqual(Subtitle.objects.count(), 2)
        k1, k2 = (Content.objects.get(title=f"Video {k}") for k in ("k1", "k2"))
        self.assertEqual(list(k1.subtitle_tracks.all()), list(k2.subtitle_tracks.all()))
        (pair,) = read_import_report(self.source)["near_identical"]
        self.assertIn("text differs in 1 of 40 cues", pair["difference"])
        self.assertIn(
            "subtitles: 2 created, 0 reused, 1 joined an identical copy", output
        )

    def test_a_label_that_disagrees_with_the_detected_language_is_reported(self):
        LanguageFactory(bcp47="en", language="English")
        LanguageFactory(bcp47="es", language="Spanish")
        with sqlite3.connect(self.source) as db:
            add_content(db, "k1", "c1", "2021-01-01")
            add_subtitle(db, "s1", "k1", "English", CUES)

        detected = {"s1": {"iso639_1": "es", "iso639_3": "spa", "confidence": 0.97}}
        self.import_source(detected)

        (flag,) = read_import_report(self.source)["subtitle_label_flags"]
        self.assertEqual(flag["labels"], ["English"])
        self.assertEqual(flag["suggestion"], ["Spanish", "high"])
        self.assertEqual(flag["subtitles"][0]["subtitle"], Subtitle.objects.get().pk)

    def test_unlabelled_and_default_labelled_tracks_get_detected_or_unknown_language(
        self,
    ):
        LanguageFactory(bcp47="en", language="English")
        LanguageFactory(bcp47="es", language="Spanish")
        LanguageFactory(bcp47="cak", language="Cakchiquel")
        spanish = [{**cue, "text": f"línea {n}"} for n, cue in enumerate(CUES)]
        unplaceable = [{"start": 1.0, "end": 2.0, "text": "..."}]
        with sqlite3.connect(self.source) as db:
            add_content(db, "k1", "c1", "2021-01-01")
            add_subtitle(db, "s1", "k1", "Cakchiquel", CUES)
            add_subtitle(db, "s2", "k1", "", spanish)
            add_subtitle(db, "s3", "k1", "Cakchiquel", unplaceable)
            add_subtitle(db, "s4", "k1", "", [{"start": 3.0, "end": 4.0, "text": "?"}])

        detected = {
            "s1": {"iso639_1": "en", "iso639_3": "eng", "confidence": 0.95},
            "s2": {"iso639_1": "es", "iso639_3": "spa", "confidence": 0.95},
        }
        self.import_source(detected)

        self.assertEqual(
            sorted(Subtitle.objects.values_list("language__language", flat=True)),
            ["English", "Spanish", "Unknown", "Unknown"],
        )
        self.assertEqual(
            sorted(
                (track["legacy_label"], track["imported_language"], track["confidence"])
                for track in read_import_report(self.source)["relabelled_subtitles"]
            ),
            [
                ("Cakchiquel", "English", "high"),
                ("Cakchiquel", "Unknown", "unavailable"),
                ("no label", "Spanish", "high"),
                ("no label", "Unknown", "unavailable"),
            ],
        )

    def test_guesses_about_subtitles_are_listed_for_a_follow_up_script(self):
        LanguageFactory(bcp47="en", language="English")
        LanguageFactory(bcp47="es", language="Spanish")
        backwards = [{"start": 5, "end": 1, "text": "Hola"}, *CUES[1:]]
        with sqlite3.connect(self.source) as db:
            add_content(db, "k1", "c1", "2021-01-01")
            add_subtitle(db, "s1", "k1", "", backwards)

        detected = {"s1": {"iso639_1": "es", "iso639_3": "spa", "confidence": 0.7}}
        self.import_source(detected)

        subtitle = Subtitle.objects.get()
        report = read_import_report(self.source)
        (track,) = report["relabelled_subtitles"]
        self.assertEqual(track["subtitle"], subtitle.pk)
        self.assertEqual(
            (track["imported_language"], track["confidence"]), ("Spanish", "medium")
        )
        (repair,) = report["cue_timing_repairs"]
        self.assertEqual(repair["subtitle"], subtitle.pk)
        (cue,) = repair["cues"]
        self.assertEqual((cue["start"], cue["legacy_end"], cue["text"]), (5, 1, "Hola"))
        self.assertEqual(cue["imported_end"], 12)

    def test_short_subtitle_text_that_is_not_json_is_imported(self):
        with sqlite3.connect(self.source) as db:
            add_content(db, "k1", "c1", "2021-01-01")
            db.execute(
                "INSERT INTO subtitles (id, title, language, content, content_id)"
                " VALUES ('s1', 'Subtitles', '', '[1]', 'k1')"
            )

        self.import_source()

        self.assertTrue(Subtitle.objects.exists())

    def test_empty_subtitle_tracks_are_left_out(self):
        LanguageFactory(bcp47="en", language="English")
        with sqlite3.connect(self.source) as db:
            add_content(db, "k1", "c1", "2021-01-01")
            add_subtitle(db, "s1", "k1", "English", [])
            add_subtitle(
                db, "s2", "k1", "English", [{"start": 1, "end": 2, "text": " "}]
            )

        self.import_source()

        self.assertFalse(Subtitle.objects.exists())
        self.assertEqual(
            read_import_report(self.source)["empty_subtitles"], ["s1", "s2"]
        )

    def test_untitled_clips_are_numbered_in_chronological_order(self):
        with sqlite3.connect(self.source) as db:
            add_content(db, "k1", "c1", "2021-01-01")
            clips = [
                {"start": 50, "end": 60, "title": ""},
                {"start": 5, "end": 10},
                {"start": 20, "end": 30, "title": "Opening"},
            ]
            # Legacy stored some clip lists as objects keyed by position.
            keyed = {str(index): clip for index, clip in enumerate(clips)}
            db.execute("UPDATE contents SET clips = ?", (json.dumps(keyed),))

        self.import_source()

        self.assertEqual(
            list(Clip.objects.order_by("start_time").values_list("name", flat=True)),
            ["Clip 1", "Opening", "Clip 2"],
        )

    def test_a_file_path_used_by_two_resources_is_reported(self):
        with sqlite3.connect(self.source) as db:
            add_resource(db, "r2", "films/one.mp4")
            add_content(db, "k1", "c1", "2021-01-01")
            db.execute(
                "INSERT INTO contents (id, title, collection_id, resource_id, file_id,"
                " file_version, url, description, allow_definitions, allow_captions,"
                " views, published, annotations, clips)"
                " VALUES ('k2', 'Other', 'c2', 'r2', 'f-r2', 'v1', '', '', 'true',"
                " 'true', 0, 'true', NULL, NULL)"
            )

        self.import_source()

        (duplicate,) = read_import_report(self.source)["duplicate_files"]
        self.assertEqual(duplicate["path"], "films/one.mp4")
        self.assertEqual(
            [resource["name"] for resource in duplicate["resources"]],
            ["Film r1", "Film r2"],
        )

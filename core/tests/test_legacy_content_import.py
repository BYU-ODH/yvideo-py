import datetime
from io import StringIO
import sqlite3

from django.core.management import call_command
from django.test import TransactionTestCase
from django.utils import timezone

from core.legacy_migration.models import LegacySourceMap
from core.models import Content
from core.models import Playlist
from core.models import PlaylistRole
from core.models import PlaylistUserAccess
from core.models import PrivilegeLevel
from core.models import Resource
from core.models import ResourceAccess
from core.models import ResourceFile
from core.models import User
from core.testing import make_legacy_source
from core.testing import read_import_report


def add_url_content(db, content_id, collection_id, url, resource_id=""):
    db.execute(
        "INSERT INTO contents (id, title, collection_id, resource_id, file_id,"
        " file_version, url, description, allow_definitions, allow_captions, views,"
        " published, annotations, clips)"
        " VALUES (?, ?, ?, ?, '', '', ?, '', 'true', 'true', 0, 'true', NULL, NULL)",
        (content_id, f"Video {content_id}", collection_id, resource_id, url),
    )


def add_resource(db, resource_id):
    db.execute(
        "INSERT INTO resources (id, resource_name, resource_type, requester_email,"
        " copyrighted, physical_copy_exists, full_video, views, metadata)"
        " VALUES (?, ?, 'video', '', 'false', 'false', 'true', 0, '')",
        (resource_id, f"Film {resource_id}"),
    )


def add_file(db, file_id, resource_id, version, filepath):
    db.execute(
        "INSERT INTO files (id, resource_id, filepath, file_version, metadata)"
        " VALUES (?, ?, ?, ?, '')",
        (file_id, resource_id, filepath, version),
    )


def add_file_content(db, content_id, resource_id, version):
    db.execute(
        "INSERT INTO contents (id, title, collection_id, resource_id, file_id,"
        " file_version, url, description, allow_definitions, allow_captions, views,"
        " published, annotations, clips)"
        " VALUES (?, ?, 'c1', ?, '00000000-0000-0000-0000-000000000000', ?, '', '',"
        " 'true', 'true', 0, 'true', NULL, NULL)",
        (content_id, f"Video {content_id}", resource_id, version),
    )


class LegacyContentImportTests(TransactionTestCase):
    def import_source(self, source):
        output = StringIO()
        call_command(
            "import_legacy_data",
            source=str(source),
            yearterm="20265",
            commit=True,
            stdout=output,
        )
        return output.getvalue()

    def test_a_youtube_video_shares_one_resource_across_playlists(self):
        source = make_legacy_source(self)
        with sqlite3.connect(source) as db:
            db.execute(
                "INSERT INTO resources (id, resource_name, resource_type, requester_email,"
                " copyrighted, physical_copy_exists, full_video, views, metadata)"
                " VALUES ('r1', 'Lecture', 'video', '', 'false', 'false', 'true', 0, '')"
            )
            db.execute(
                "INSERT INTO collections (id, collection_name, owner, published, archived)"
                " VALUES ('c2', 'Spanish 102', 'u1', 'true', 'false')"
            )
            add_url_content(
                db, "k1", "c1", "https://www.youtube.com/watch?v=eHEsJyVQn3w", "r1"
            )
            add_url_content(db, "k2", "c2", "https://youtu.be/eHEsJyVQn3w")

        self.import_source(source)

        resources = {content.resource for content in Content.objects.all()}
        self.assertEqual(len(resources), 1)
        self.assertEqual(resources.pop().imdb_id, "YTeHEsJyVQn3w")

    def test_videos_youtube_has_no_title_for_are_reported(self):
        source = make_legacy_source(self)
        with sqlite3.connect(source) as db:
            add_url_content(db, "k1", "c1", "https://youtu.be/eHEsJyVQn3w")

        self.import_source(source)

        self.assertEqual(
            read_import_report(source)["untitled_youtube_videos"], ["eHEsJyVQn3w"]
        )

    def test_unused_resources_are_kept_only_with_media_or_access(self):
        source = make_legacy_source(self)
        with sqlite3.connect(source) as db:
            for resource_id in ("r1", "r2", "r3"):
                add_resource(db, resource_id)
            add_file(db, "f2", "r2", "Cakchiquel", "films/two.mp4")
            add_file(db, "f3", "r3", "English", "empty")
            db.execute(
                "INSERT INTO resource_access (id, username, resource_id, last_verified)"
                " VALUES ('a1', 'jdoe', 'r1', NULL)"
            )

        self.import_source(source)

        self.assertEqual(
            set(Resource.objects.values_list("name", flat=True)),
            {"Film r1", "Film r2"},
        )
        self.assertTrue(
            ResourceAccess.objects.filter(resource__name="Film r1").exists()
        )

    def test_video_plays_the_file_legacy_played(self):
        source = make_legacy_source(self)
        with sqlite3.connect(source) as db:
            add_resource(db, "r1")
            # Legacy played the first matching file in database order.
            add_file(db, "f-b", "r1", "Cakchiquel", "films/played.mp4")
            add_file(db, "f-a", "r1", "Cakchiquel", "films/other.mp4")
            add_file_content(db, "k1", "r1", "Cakchiquel")

        self.import_source(source)

        content = Content.objects.get()
        played = LegacySourceMap.objects.get(
            source_type="file", target_id=content.resource_file_id
        )
        self.assertEqual(played.source_id, "f-b")
        self.assertEqual(content.resource_file.version, "Unlabeled")
        self.assertEqual(
            set(ResourceFile.objects.values_list("version", flat=True)),
            {"Unlabeled", "Unlabeled [legacy f-a]"},
        )
        (guess,) = read_import_report(source)["file_choices"]
        self.assertEqual(guess["content"], content.pk)
        self.assertEqual(len(guess["candidates"]), 2)

    def test_url_content_on_the_legacy_placeholder_is_reported_not_imported(self):
        source = make_legacy_source(self)
        placeholder = "00000000-0000-0000-0000-000000000000"
        with sqlite3.connect(source) as db:
            add_resource(db, placeholder)
            add_file(db, placeholder, placeholder, "English", "empty")
            add_file_content(db, "k1", placeholder, "Spanish")
            db.execute("UPDATE contents SET url = 'https://www.kanopy.com/x'")

        self.import_source(source)

        self.assertFalse(Resource.objects.exists())
        self.assertEqual(
            read_import_report(source)["unusable_url_contents"],
            [
                {
                    "legacy_content": "k1",
                    "title": "Video k1",
                    "url": "https://www.kanopy.com/x",
                }
            ],
        )

    def test_video_whose_language_matches_no_file_uses_the_only_file(self):
        source = make_legacy_source(self)
        with sqlite3.connect(source) as db:
            add_resource(db, "r1")
            add_file(db, "f1", "r1", "German", "films/one.mp4")
            add_file_content(db, "k1", "r1", "Cakchiquel")

        self.import_source(source)

        self.assertEqual(Content.objects.get().resource_file.version, "German")

    def test_collection_owner_marked_as_student_is_kept_as_an_instructor(self):
        source = make_legacy_source(self)
        with sqlite3.connect(source) as db:
            db.execute("UPDATE users SET account_type = 3, byu_person_id = '000000000'")

        self.import_source(source)

        owner = Playlist.objects.get().owner
        self.assertEqual(owner.privilege_level_override, PrivilegeLevel.INSTRUCTOR)
        self.assertGreater(
            owner.privilege_level_override_expires_at,
            timezone.now() + datetime.timedelta(days=540),
        )
        (kept,) = read_import_report(source)["kept_owners"]
        self.assertEqual((kept["netid"], kept["user"]), ("jdoe", owner.pk))

    def test_ta_access_survives_student_accounts_and_netid_typing(self):
        source = make_legacy_source(self)
        with sqlite3.connect(source) as db:
            db.execute(
                "INSERT INTO users (id, username, byu_person_id, email, account_name,"
                " account_type) VALUES ('u2', 'tstu', '111222333', '', 'Ty Stu', 3),"
                " ('u3', 'kcase', '222333444', '', 'Kay Case', 3),"
                " ('u4', 'pupil', '333444555', '', 'Pu Pil', 3)"
            )
            db.execute(
                "INSERT INTO user_collections_assoc (id, username, collection_id,"
                " account_role) VALUES ('a1', 'tstu', 'c1', 1), ('a2', ' KCase@byu.edu', 'c1', 1),"
                " ('a3', 'Abi McEuen', 'c1', 1), ('a4', 'pupil', 'c1', 2)"
            )
            add_resource(db, "r1")
            add_file(db, "f1", "r1", "English", "films/one.mp4")
            db.execute(
                "INSERT INTO resource_access (id, username, resource_id) VALUES"
                " ('g1', 'nobody', 'r1')"
            )

        self.import_source(source)

        self.assertEqual(
            set(PlaylistUserAccess.objects.values_list("user__netid", "playlist_role")),
            {("tstu", PlaylistRole.COLLABORATOR), ("kcase", PlaylistRole.COLLABORATOR)},
        )
        self.assertFalse(User.objects.filter(netid="pupil").exists())
        self.assertIsNone(User.objects.get(netid="tstu").privilege_level_override)
        report = read_import_report(source)
        self.assertEqual(
            [kept["netid"] for kept in report["kept_tas"]], ["tstu", "kcase"]
        )
        self.assertEqual(
            [
                (grant["netid"], grant["kind"], grant["name"])
                for grant in report["unmatched_access"]
            ],
            [
                ("Abi McEuen", "collection", "Spanish 101"),
                ("nobody", "resource", "Film r1"),
            ],
        )

    def test_a_placeholder_account_does_not_take_a_real_tas_place(self):
        source = make_legacy_source(self)
        with sqlite3.connect(source) as db:
            db.execute(
                "INSERT INTO users (id, username, byu_person_id, email, account_name,"
                " account_type) VALUES ('u0', 'RVS2 ', '000000000', '', 'rvs2 no_name', 4),"
                " ('u2', 'rvs2', '111222333', '', 'Raissa Solovieva', 2)"
            )
            db.execute(
                "INSERT INTO user_collections_assoc (id, username, collection_id,"
                " account_role) VALUES ('a1', 'rvs2', 'c1', 1)"
            )

        self.import_source(source)

        self.assertEqual(PlaylistUserAccess.objects.get().user.first_name, "Raissa")
        self.assertEqual(read_import_report(source)["kept_tas"], [])

    def test_videos_with_the_same_title_are_numbered_and_reported(self):
        source = make_legacy_source(self)
        with sqlite3.connect(source) as db:
            add_url_content(
                db, "k1", "c1", "https://www.youtube.com/watch?v=aaaaaaaaaaa"
            )
            add_url_content(
                db, "k2", "c1", "https://www.youtube.com/watch?v=bbbbbbbbbbb"
            )
            db.execute("UPDATE contents SET title = 'Lecture'")

        self.import_source(source)

        self.assertEqual(
            sorted(Content.objects.values_list("title", flat=True)),
            ["Lecture", "Lecture (2)"],
        )
        (renamed,) = read_import_report(source)["renamed"]
        self.assertEqual(
            (renamed["imported_name"], renamed["target"]),
            ("Lecture (2)", Content.objects.get(title="Lecture (2)").pk),
        )

    def test_a_course_that_fails_validation_is_reported_not_fatal(self):
        source = make_legacy_source(self)
        with sqlite3.connect(source) as db:
            db.execute(
                "INSERT INTO courses (id, department, catalog_number, section_number)"
                " VALUES ('co1', 'LTAM', 'LAS', '211'), ('co2', 'SPAN', '101', '001,')"
            )

        output = self.import_source(source)

        self.assertTrue(Playlist.objects.exists())
        self.assertEqual(
            [
                course["legacy_course"]
                for course in read_import_report(source)["invalid_courses"]
            ],
            ["co1", "co2"],
        )
        self.assertIn("invalid_courses: 2 course(s) failed validation", output)

    def test_a_user_with_a_long_netid_is_reported_not_fatal(self):
        source = make_legacy_source(self)
        with sqlite3.connect(source) as db:
            db.execute(
                "INSERT INTO users (id, username, byu_person_id, email, account_name,"
                " account_type) VALUES ('u2', 'toolongnetid', '111222333', '', 'Al Ng', 2)"
            )
            db.execute(
                "INSERT INTO collections (id, collection_name, owner, published, archived)"
                " VALUES ('c2', 'French 101', 'u2', 'true', 'false')"
            )

        self.import_source(source)

        self.assertEqual(
            list(Playlist.objects.values_list("name", flat=True)), ["Spanish 101"]
        )
        self.assertEqual(
            read_import_report(source)["long_netids"],
            [{"legacy_user": "u2", "netid": "toolongnetid"}],
        )

    def test_a_second_committed_import_keeps_the_first_report(self):
        source = make_legacy_source(self)
        with sqlite3.connect(source) as db:
            add_url_content(db, "k1", "c1", "https://vimeo.com/12345")
        self.import_source(source)
        first = read_import_report(source)

        output = self.import_source(source)

        self.assertEqual(read_import_report(source), first)
        self.assertRegex(output, r"legacy\.sqlite\.report\.\d{8}T\d{6}\.json")

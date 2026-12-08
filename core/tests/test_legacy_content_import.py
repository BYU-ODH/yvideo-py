from io import StringIO
import sqlite3

from django.core.management import call_command
from django.test import TransactionTestCase

from core.models import Content
from core.models import Resource
from core.models import ResourceAccess
from core.testing import make_legacy_source


def add_url_content(db, content_id, collection_id, url, resource_id=""):
    db.execute(
        "INSERT INTO contents (id, title, collection_id, resource_id, file_id,"
        " file_version, url, description, allow_definitions, allow_captions, views,"
        " published, annotations, clips)"
        " VALUES (?, ?, ?, ?, '', '', ?, '', 'true', 'true', 0, 'true', NULL, NULL)",
        (content_id, f"Video {content_id}", collection_id, resource_id, url),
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

        output = self.import_source(source)

        self.assertIn("named 'Untitled'", output)
        self.assertIn("eHEsJyVQn3w", output)

    def test_resources_no_content_uses_are_left_out(self):
        source = make_legacy_source(self)
        with sqlite3.connect(source) as db:
            db.execute(
                "INSERT INTO resources (id, resource_name, resource_type, requester_email,"
                " copyrighted, physical_copy_exists, full_video, views, metadata)"
                " VALUES ('r1', 'Unused Film', 'video', '', 'false', 'false', 'true', 0, '')"
            )
            db.execute(
                "INSERT INTO resource_access (id, username, resource_id, last_verified)"
                " VALUES ('a1', 'jdoe', 'r1', NULL)"
            )

        self.import_source(source)

        self.assertFalse(Resource.objects.filter(name="Unused Film").exists())
        self.assertFalse(ResourceAccess.objects.exists())

    def test_url_content_without_a_youtube_video_is_reported_and_left_out(self):
        source = make_legacy_source(self)
        with sqlite3.connect(source) as db:
            add_url_content(db, "k1", "c1", "https://vimeo.com/12345")

        output = self.import_source(source)

        self.assertFalse(Content.objects.exists())
        self.assertIn("k1 'Video k1': https://vimeo.com/12345", output)

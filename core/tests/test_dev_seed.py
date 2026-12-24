from pathlib import Path
import shutil
import tempfile
import unittest

from django.test import Client
from django.test import TestCase
from django.test import override_settings
from django.urls import reverse

from core.dev_features import DEMO_ADMIN_USERNAME
from core.dev_seed import seed_demo_data
from core.factories import ResourceFactory
from core.models import BlurAnnotation
from core.models import CommentAnnotation
from core.models import Content
from core.models import MuteAnnotation
from core.models import Overlay
from core.models import Playlist
from core.models import PlaylistRole
from core.models import PlaylistUserAccess
from core.models import Resource
from core.models import ResourceAccess
from core.models import ResourceFile
from core.models import ResourceFileKey
from core.models import Track
from core.models import User


class DemoSeedDataTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._media_root = tempfile.mkdtemp()
        cls._settings = override_settings(
            DEBUG=True,
            DEV_QUICK_LOGIN_ENABLED=True,
            MEDIA_ROOT=cls._media_root,
            DEMO_FILMS_DIR=Path(cls._media_root) / "no-films",
            ALLOWED_HOSTS=["localhost", "127.0.0.1", "example.com", "testserver"],
            SECRET_KEY="test-secret-key",
        )
        cls._settings.enable()

    @classmethod
    def tearDownClass(cls):
        cls._settings.disable()
        shutil.rmtree(cls._media_root, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        seed_demo_data()

    def test_seed_creates_expected_accounts_and_access(self):
        admin_user = User.objects.get(username=DEMO_ADMIN_USERNAME)
        birds_content = Content.objects.get(title="Birds Overview")
        alice = User.objects.get(username="111227777")
        lab_assistant_user = User.objects.get(username="111226666")
        admin_owned_playlists = Playlist.objects.filter(owner=admin_user)

        self.assertTrue(admin_user.is_superuser)
        self.assertFalse(alice.is_superuser)
        self.assertTrue(lab_assistant_user.is_lab_assistant)
        self.assertFalse(alice.is_lab_assistant)
        self.assertEqual(admin_owned_playlists.count(), 2)
        self.assertTrue(admin_owned_playlists.filter(name="Demo Review Shelf").exists())
        self.assertTrue(admin_owned_playlists.filter(name="Draft Sandbox").exists())
        self.assertEqual(
            PlaylistUserAccess.objects.filter(
                user=admin_user,
                playlist__owner=admin_user,
                playlist_role=PlaylistRole.COLLABORATOR,
            ).count(),
            2,
        )
        self.assertTrue(
            ResourceAccess.objects.filter(
                user=birds_content.playlist.owner,
                resource=birds_content.resource_file.resource,
            ).exists()
        )
        self.assertTrue(
            PlaylistUserAccess.objects.filter(
                playlist=birds_content.playlist,
                user=alice,
            ).exists()
        )
        self.assertTrue(birds_content.can_be_viewed_by(alice))

    def test_seed_creates_track_based_editor_data_for_fixture_covered_models(self):
        admin_user = User.objects.get(username=DEMO_ADMIN_USERNAME)
        birds_overlay = Overlay.objects.get(name="Professor Ada Birds Overlay")
        grid_overlay = Overlay.objects.get(name="Professor Ben Grid Overlay")
        birds_track = Track.objects.get(
            overlay=birds_overlay,
            name="Track 1",
        )
        grid_track = Track.objects.get(overlay=grid_overlay, name="Track 1")

        self.assertEqual(Overlay.objects.count(), 3)
        self.assertEqual(Track.objects.count(), 3)
        self.assertEqual(MuteAnnotation.objects.filter(active=True).count(), 3)
        self.assertEqual(
            CommentAnnotation.objects.filter(active=True, track=birds_track).count(), 3
        )
        self.assertEqual(
            CommentAnnotation.objects.filter(
                active=True,
                track=birds_track,
            ).count(),
            3,
        )
        self.assertEqual(
            CommentAnnotation.objects.filter(active=True, track=grid_track).count(), 1
        )
        # Edit rights are derived, not stored: the seeded TA holds PlaylistRole.COLLABORATOR
        # on a playlist Professor Ada owns, which is what makes this overlay editable for them.
        teaching_assistant = User.objects.get(username="111225555")
        self.assertTrue(birds_overlay.can_be_edited_by(teaching_assistant))
        self.assertTrue(birds_overlay.can_be_edited_by(admin_user))
        # The two seeded blurs are the fixture the blur geometry and editing work is verified
        # against, so assert their shape here: one stationary, one moving.
        watermark_blur = BlurAnnotation.objects.get(
            active=True, track=birds_track, name="Bird Watermark"
        )
        flight_blur = BlurAnnotation.objects.get(
            active=True, track=birds_track, name="Bird Flight Path"
        )
        self.assertEqual(
            list(
                watermark_blur.blur_anchor_points.order_by("time").values_list(
                    "time", "x", "y", "width", "height"
                )
            ),
            [(1.0, 68.0, 72.0, 26.0, 12.0)],
        )
        self.assertEqual(
            list(
                flight_blur.blur_anchor_points.order_by("time").values_list(
                    "time", "x", "y", "width", "height"
                )
            ),
            [
                (3.0, 12.5, 30.0, 22.0, 14.0),
                (7.0, 40.0, 22.0, 26.0, 17.0),
                (11.0, 66.5, 44.0, 18.0, 11.0),
            ],
        )
        for blur in (watermark_blur, flight_blur):
            with self.subTest(blur=blur.name):
                blur_anchor_points = list(blur.blur_anchor_points.order_by("time"))
                # The first anchor point is the geometry in effect when the blur begins.
                self.assertEqual(blur_anchor_points[0].time, blur.start_time)
                for blur_anchor_point in blur_anchor_points:
                    self.assertGreaterEqual(blur_anchor_point.time, blur.start_time)
                    self.assertLessEqual(blur_anchor_point.time, blur.end_time)
                    # Asymmetric on both axes, so an x/y or width/height mix-up anywhere
                    # downstream cannot cancel itself out and pass unnoticed.
                    self.assertNotEqual(blur_anchor_point.x, blur_anchor_point.y)
                    self.assertNotEqual(
                        blur_anchor_point.width, blur_anchor_point.height
                    )
                    # Fully inside the frame.
                    self.assertGreaterEqual(blur_anchor_point.x, 0)
                    self.assertGreaterEqual(blur_anchor_point.y, 0)
                    self.assertLessEqual(
                        blur_anchor_point.x + blur_anchor_point.width, 100
                    )
                    self.assertLessEqual(
                        blur_anchor_point.y + blur_anchor_point.height, 100
                    )
        self.assertFalse(
            grid_overlay.can_be_edited_by(User.objects.get(username="111227777"))
        )
        self.assertTrue(
            ResourceFile.objects.filter(
                resource__name="Grid Border",
                burned_in_subtitles_language__bcp47="es",
            ).exists()
        )
        self.assertTrue(ResourceFileKey.objects.filter(user=admin_user).exists())

    def test_seed_is_repeatable(self):
        first_counts = {
            "users": User.objects.count(),
            "contents": Content.objects.count(),
            "resource_files": ResourceFile.objects.count(),
        }

        seed_demo_data()

        second_counts = {
            "users": User.objects.count(),
            "contents": Content.objects.count(),
            "resource_files": ResourceFile.objects.count(),
        }
        self.assertEqual(first_counts, second_counts)

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_every_playlist_has_audio_with_a_waveform(self):
        films_dir = Path(self._media_root) / "films-for-audio-test"
        films_dir.mkdir()
        (films_dir / "his_girl_friday.mp4").write_bytes(b"stand-in for the film")
        with (
            self.settings(DEMO_FILMS_DIR=films_dir),
            self.captureOnCommitCallbacks(execute=True),
        ):
            seed_demo_data()

        for playlist in Playlist.objects.all():
            with self.subTest(playlist=playlist.name):
                audio = playlist.contents.filter(
                    resource__media_type=Resource.MediaType.AUDIO
                )
                self.assertTrue(audio.exists())
                self.assertTrue(all(c.resource_file.waveform_peaks for c in audio))

    def test_dev_quick_login_logs_in_seeded_admin(self):
        client = Client(HTTP_HOST="localhost")
        response = client.get(reverse("dev_quick_login"))

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/")
        self.assertEqual(
            client.session["_auth_user_id"],
            str(User.objects.get(username=DEMO_ADMIN_USERNAME).pk),
        )

    def test_dev_quick_login_is_disabled_without_flag(self):
        client = Client(HTTP_HOST="localhost")
        with self.settings(DEV_QUICK_LOGIN_ENABLED=False):
            response = client.get(reverse("dev_quick_login"))
        self.assertEqual(response.status_code, 404)

    def test_dev_quick_login_rejects_non_local_host(self):
        client = Client(HTTP_HOST="example.com")
        response = client.get(reverse("dev_quick_login"))
        self.assertEqual(response.status_code, 404)

    def test_seed_works_when_a_real_resource_has_a_demo_films_imdb_id(self):
        films_dir = Path(self._media_root) / "films-in-library"
        films_dir.mkdir()
        (films_dir / "his_girl_friday.mp4").write_bytes(b"stand-in for the film")
        ResourceFactory(name="His Girl Friday", imdb_id="tt0032599")

        with self.settings(DEMO_FILMS_DIR=films_dir):
            seed_demo_data()

        self.assertTrue(
            Resource.objects.filter(
                name="His Girl Friday", name_disambiguator="1940, public-domain demo"
            ).exists()
        )

    def test_seed_links_cached_demo_films_and_skips_missing_ones(self):
        films_dir = Path(self._media_root) / "films"
        films_dir.mkdir()
        (films_dir / "his_girl_friday.mp4").write_bytes(b"stand-in for the film")

        with self.settings(DEMO_FILMS_DIR=films_dir):
            seed_demo_data()
            seed_demo_data()

        playlist = Playlist.objects.get(name="Classic Films")
        content = Content.objects.get(
            playlist=playlist, resource__media_type=Resource.MediaType.VIDEO
        )
        self.assertEqual(content.title, "His Girl Friday")
        self.assertEqual(
            str(content.resource_file.resource),
            "His Girl Friday (1940, public-domain demo)",
        )
        self.assertEqual(content.resource.imdb_id, "tt0032599")
        self.assertEqual(
            set(
                PlaylistUserAccess.objects.filter(playlist=playlist).values_list(
                    "user__netid", "playlist_role"
                )
            ),
            {
                ("profben", PlaylistRole.COLLABORATOR),
                ("caseyta", PlaylistRole.COLLABORATOR),
                ("studbob", PlaylistRole.STUDENT),
                ("studivy", PlaylistRole.STUDENT),
            },
        )

        media_path = Path(content.resource_file.file.path)
        self.assertTrue(media_path.is_symlink())
        self.assertEqual(
            media_path.resolve(), (films_dir / "his_girl_friday.mp4").resolve()
        )

        subtitle = content.default_subtitle_track
        self.assertEqual(subtitle.name, "English (auto-generated by archive.org)")
        with subtitle.subtitles_file.open("rb") as handle:
            self.assertTrue(handle.read().startswith(b"WEBVTT\n\n00:01:01.950 --> "))

"""Audio content: waveforms, the player, and the editor (#315)."""

from io import StringIO
from pathlib import Path
import shutil
import tempfile
import time
import unittest

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from django.test import override_settings
from django.urls import reverse

from core.factories import ContentFactory
from core.factories import PlaylistFactory
from core.factories import ResourceFactory
from core.factories import ResourceFileFactory
from core.factories import UserFactory
from core.models import Resource
from core.models import ResourceFile

POEM = Path(settings.BASE_DIR) / "demo_media" / "audio" / "the_eagle.mp3"
needs_ffmpeg = unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")


def login(client, user):
    client.force_login(user)
    session = client.session
    session["oidc_id_token_expiration"] = time.time() + 3600
    session.save()


class AudioTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._media_root = tempfile.mkdtemp(prefix="audio-media-")
        cls._settings = override_settings(MEDIA_ROOT=cls._media_root)
        cls._settings.enable()

    @classmethod
    def tearDownClass(cls):
        cls._settings.disable()
        shutil.rmtree(cls._media_root, ignore_errors=True)
        super().tearDownClass()

    def upload_audio(self, name="poem.mp3", payload=None):
        with self.captureOnCommitCallbacks(execute=True):
            return ResourceFileFactory(
                resource=ResourceFactory(media_type=Resource.MediaType.AUDIO),
                file=SimpleUploadedFile(name, payload or POEM.read_bytes()),
            )

    def audio_content(self, waveform_peaks=b"\x00\x80\xff"):
        # Saved as video first, so ffmpeg isn't run on the factory's stand-in bytes.
        resource_file = ResourceFileFactory()
        Resource.objects.filter(pk=resource_file.resource_id).update(
            media_type=Resource.MediaType.AUDIO
        )
        ResourceFile.objects.filter(pk=resource_file.pk).update(
            waveform_peaks=waveform_peaks
        )
        self.owner = UserFactory(instructor=True)
        login(self.client, self.owner)
        return ContentFactory(
            playlist=PlaylistFactory(owner=self.owner),
            resource_file=resource_file,
            published=True,
        )

    def waveform_url(self, html):
        start = html.index("--waveform: url('") + len("--waveform: url('")
        return html[start : html.index("'", start)]

    @needs_ffmpeg
    def test_uploaded_audio_gets_a_waveform(self):
        resource_file = self.upload_audio()
        resource_file.refresh_from_db()
        self.assertGreater(len(resource_file.waveform_peaks), 100)
        self.assertEqual(max(resource_file.waveform_peaks), 255)

    def test_undecodable_audio_still_uploads_without_a_waveform(self):
        with self.assertLogs("core.models", "WARNING"):
            resource_file = self.upload_audio(payload=b"not really audio")
        resource_file.refresh_from_db()
        self.assertTrue(resource_file.file)
        self.assertIsNone(resource_file.waveform_peaks)

    def test_player_shows_the_waveform(self):
        content = self.audio_content()
        page = self.client.get(reverse("player", args=[content.pk])).content.decode()
        self.assertIn('data-audio="true"', page)

        response = self.client.get(self.waveform_url(page))
        self.assertEqual(response["Content-Type"], "image/svg+xml")
        self.assertIn(b'viewBox="0 0 3 256"', response.content)

    def test_waveform_is_only_for_the_key_holder(self):
        content = self.audio_content()
        page = self.client.get(reverse("player", args=[content.pk])).content.decode()
        login(self.client, UserFactory(instructor=True))
        self.assertEqual(self.client.get(self.waveform_url(page)).status_code, 403)

    def test_audio_without_a_waveform_plays_without_one(self):
        content = self.audio_content(waveform_peaks=None)
        page = self.client.get(reverse("player", args=[content.pk])).content.decode()
        self.assertIn('data-audio="true"', page)
        self.assertNotIn("--waveform", page)

    def test_editor_leaves_out_blur_and_blank_and_shows_the_waveform(self):
        content = self.audio_content()
        page = self.client.get(
            reverse("video_editor", args=[content.pk])
        ).content.decode()
        for tool in ("skip", "mute", "pause", "clip", "comment"):
            self.assertIn(f'data-annotation-type="{tool}"', page)
        for tool in ("blur", "blank"):
            self.assertNotIn(f'data-annotation-type="{tool}"', page)
        self.assertIn('id="timeline-wrapper"', page)
        self.assertEqual(page.count("--waveform: url("), 2)

    @needs_ffmpeg
    def test_compute_waveform_peaks_fills_in_missing_waveforms(self):
        resource_file = self.upload_audio()
        ResourceFile.objects.filter(pk=resource_file.pk).update(waveform_peaks=None)

        out = StringIO()
        call_command("compute_waveform_peaks", stdout=out)

        resource_file.refresh_from_db()
        self.assertTrue(resource_file.waveform_peaks)
        self.assertIn("1 computed, 0 failed", out.getvalue())

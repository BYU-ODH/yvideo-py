import json
from unittest.mock import patch

from django.test import TestCase
from django.test import override_settings
from django.urls import reverse
import requests

from core.factories import ContentFactory
from core.factories import PlaylistFactory
from core.factories import PlaylistUserAccessFactory
from core.factories import ResourceFileFactory
from core.factories import SubtitleFactory
from core.factories import UserFactory
from core.models import Language
from core.models import PlaylistRole


@override_settings(
    LIBRETRANSLATE_URL="http://libretranslate",
    LIBRETRANSLATE_LANGUAGES=["en", "es"],
)
class TranslateSubtitleTextTests(TestCase):
    def setUp(self):
        owner = UserFactory(instructor=True)
        playlist = PlaylistFactory(owner=owner, published=True)
        resource_file = ResourceFileFactory()
        self.content = ContentFactory(
            playlist=playlist, resource_file=resource_file, published=True
        )
        self.subtitle = SubtitleFactory(
            resource=resource_file.resource,
            owner=owner,
            language=Language.objects.get(bcp47="es"),
        )
        self.content.subtitle_tracks.add(self.subtitle)
        student = UserFactory(student=True)
        PlaylistUserAccessFactory(
            user=student, playlist=playlist, playlist_role=PlaylistRole.STUDENT
        )
        self.client.force_login(student)

        patcher = patch("core.translation.requests.post")
        self.libretranslate = patcher.start()
        self.addCleanup(patcher.stop)
        self.libretranslate.return_value.json.return_value = {
            "translatedText": ["bird", "The bird sings."]
        }

    def _translate(self, texts=("pájaro", "El pájaro canta."), subtitle=None):
        return self.client.post(
            reverse("translate_subtitle_text", args=[self.content.pk]),
            data=json.dumps(
                {"subtitle_id": (subtitle or self.subtitle).pk, "texts": texts}
            ),
            content_type="application/json",
        )

    def _languages_offered_by_player(self):
        response = self.client.post(reverse("get_player_data", args=[self.content.pk]))
        return response.json()["translationLanguages"]

    def _assert_refused(self, response, status):
        self.assertEqual(response.status_code, status)
        self.libretranslate.assert_not_called()

    def test_student_translates_a_word_and_its_line(self):
        response = self._translate()

        self.assertEqual(response.json(), {"translations": ["bird", "The bird sings."]})
        self.assertEqual(self.libretranslate.call_args.kwargs["json"]["source"], "es")
        self.assertEqual(self._languages_offered_by_player(), ["es"])

    def test_refused_when_translations_or_captions_are_off(self):
        for field in ("allow_translations", "allow_captions"):
            with self.subTest(field=field):
                setattr(self.content, field, False)
                self.content.save()
                self._assert_refused(self._translate(), 403)
                setattr(self.content, field, True)

    def test_player_offers_no_languages_when_translations_are_off(self):
        self.content.allow_translations = False
        self.content.save()

        self.assertEqual(self._languages_offered_by_player(), [])

    @override_settings(LIBRETRANSLATE_URL="")
    def test_not_offered_without_a_libretranslate_server(self):
        self.assertEqual(self._languages_offered_by_player(), [])
        self._assert_refused(self._translate(), 400)

    def test_refuses_subtitles_from_another_video(self):
        self._assert_refused(self._translate(subtitle=SubtitleFactory()), 404)

    def test_refuses_an_unsupported_language(self):
        self.subtitle.language = Language.objects.get(bcp47="is")
        self.subtitle.save()

        self._assert_refused(self._translate(), 400)

    def test_refuses_malformed_or_overlong_text(self):
        for texts in ([], ["a", "b", "c"], [" "], ["a" * 501], "a", None, [1]):
            with self.subTest(texts=texts):
                self._assert_refused(self._translate(texts), 400)

    def test_outage_is_reported_as_unavailable(self):
        self.libretranslate.side_effect = requests.ConnectionError

        self.assertEqual(self._translate().status_code, 503)

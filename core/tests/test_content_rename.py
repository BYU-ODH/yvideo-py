import json
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from core.factories import ContentFactory
from core.factories import PlaylistFactory
from core.factories import PlaylistUserAccessFactory
from core.factories import UserFactory
from core.models import Content
from core.models import PlaylistRole


class UpdateContentTitleTests(TestCase):
    def setUp(self):
        self.owner = UserFactory(instructor=True)
        self.playlist = PlaylistFactory(owner=self.owner, published=True)
        self.content = ContentFactory(
            playlist=self.playlist, title="Original title", published=True
        )
        self.url = reverse("update_content_title", args=[self.content.pk])
        self.client.force_login(
            self.owner, backend="django.contrib.auth.backends.ModelBackend"
        )

    def rename(self, value):
        return self.client.post(
            self.url,
            data=json.dumps({"new_value": value}),
            content_type="application/json",
        )

    def test_rename_returns_saved_title_and_changes_no_other_settings(self):
        original = Content.objects.filter(pk=self.content.pk).values().get()

        response = self.rename("  Nouveau café <content>  ")

        self.assertEqual(response.status_code, 200)
        self.content.refresh_from_db()
        self.assertEqual(
            response.json(),
            {"title": "Nouveau café <content>"},
        )
        actual = Content.objects.filter(pk=self.content.pk).values().get()
        original["title"] = "Nouveau café <content>"
        original.pop("updated_at")
        actual.pop("updated_at")
        self.assertEqual(actual, original)

    def test_titles_at_or_over_maximum_length_are_accepted(self):
        for value in ("a" * 255, "a" * 256, "  " + "é" * 300 + "  "):
            with self.subTest(value=value):
                expected_title = value.strip()[:255]
                response = self.rename(value)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {"title": expected_title})
                self.content.refresh_from_db()
                self.assertEqual(self.content.title, expected_title)

    def test_invalid_titles_are_rejected_without_saving(self):
        for value in ("", " \n\t ", None, True, 42, [], {}):
            with self.subTest(value=value):
                self.assertEqual(self.rename(value).status_code, 400)
                self.content.refresh_from_db()
                self.assertEqual(self.content.title, "Original title")

    def test_malformed_or_missing_values_are_rejected(self):
        for body in ("{", b"\xff", "{}", "[]", "null", '"text"'):
            with self.subTest(body=body):
                response = self.client.post(
                    self.url, data=body, content_type="application/json"
                )
                self.assertEqual(response.status_code, 400)
                self.content.refresh_from_db()
                self.assertEqual(self.content.title, "Original title")

    def test_duplicate_title_in_same_playlist_is_rejected(self):
        ContentFactory(playlist=self.playlist, title="Existing title")

        response = self.rename("Existing title")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response["Content-Type"], "text/plain")
        self.assertIn(
            b"This playlist already has a content with that title.", response.content
        )
        self.content.refresh_from_db()
        self.assertEqual(self.content.title, "Original title")

    def test_same_title_in_another_playlist_is_allowed(self):
        ContentFactory(title="Existing title")
        self.assertEqual(self.rename("Existing title").status_code, 200)

    def test_collaborator_can_rename(self):
        collaborator = UserFactory(instructor=True)
        PlaylistUserAccessFactory(
            playlist=self.playlist,
            user=collaborator,
            playlist_role=PlaylistRole.COLLABORATOR,
        )
        self.client.force_login(collaborator)
        self.assertEqual(self.rename("Collaborator title").status_code, 200)

    def test_viewer_and_stranger_cannot_rename(self):
        viewer = UserFactory(student=True)
        PlaylistUserAccessFactory(
            playlist=self.playlist,
            user=viewer,
            playlist_role=PlaylistRole.STUDENT,
        )
        for user in (viewer, UserFactory(instructor=True)):
            with self.subTest(user=user.pk):
                self.client.force_login(user)
                self.assertEqual(self.rename("Not allowed").status_code, 403)
                self.content.refresh_from_db()
                self.assertEqual(self.content.title, "Original title")

    def test_anonymous_user_cannot_rename(self):
        self.client.logout()
        self.assertEqual(self.rename("Not allowed").status_code, 302)
        self.content.refresh_from_db()
        self.assertEqual(self.content.title, "Original title")

    def test_failed_save_preserves_title_and_returns_user_message(self):
        with patch.object(Content, "save", side_effect=RuntimeError("Save failed")):
            response = self.rename("Unsaved title")

        self.assertEqual(response.status_code, 500)
        self.assertEqual(response["Content-Type"], "text/plain")
        self.content.refresh_from_db()
        self.assertEqual(self.content.title, "Original title")

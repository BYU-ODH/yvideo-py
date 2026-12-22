import time

from django.test import TestCase
from django.urls import reverse

from core.factories import PlaylistFactory
from core.factories import UserFactory


def login(client, user):
    client.force_login(user)
    session = client.session
    session["oidc_id_token_expiration"] = time.time() + 3600
    session.save()


class PermissionDenialTests(TestCase):
    def setUp(self):
        self.playlist = PlaylistFactory(owner=UserFactory(instructor=True))
        self.url = reverse("playlist_info", args=[self.playlist.pk])
        login(self.client, UserFactory(student=True))

    def test_following_a_link_without_access_lands_on_playlists_with_help(self):
        response = self.client.get(self.url, HTTP_ACCEPT="text/html", follow=True)

        self.assertRedirects(response, reverse("playlists"))
        self.assertContains(response, "You don&#x27;t have access to that page.")
        self.assertContains(response, f'href="{reverse("user_guide")}"')
        self.assertContains(response, 'commandfor="help-and-feedback-dialog"')

    def test_staff_only_page_explains_who_it_is_for(self):
        response = self.client.get(
            reverse("resource_access_requests"), HTTP_ACCEPT="text/html", follow=True
        )

        self.assertRedirects(response, reverse("playlists"))
        self.assertContains(response, "That page is only for lab assistants.")

    def test_script_requests_still_get_a_plain_403(self):
        response = self.client.get(
            self.url, HTTP_ACCEPT="text/html", HTTP_HX_REQUEST="true"
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.content, b"You do not have permission to do that.")

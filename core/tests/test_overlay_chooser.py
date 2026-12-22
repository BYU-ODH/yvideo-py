"""The overlay chooser disables options it cannot offer and says why (#668)."""

import time

from django.test import TestCase
from django.urls import reverse

from core.factories import ContentFactory
from core.factories import OverlayFactory
from core.factories import PlaylistFactory
from core.factories import ResourceAccessFactory
from core.factories import ResourceFileFactory
from core.factories import UserFactory

USE_EXISTING_DISABLED = (
    'disabled aria-describedby="overlay-view-existing-reason">'
    "Use an existing overlay</button>"
)
COPY_DISABLED = (
    'disabled aria-describedby="overlay-view-copy-reason">'
    "Copy an existing overlay</button>"
)


class OverlayChooserTests(TestCase):
    def setUp(self):
        resource_file = ResourceFileFactory()
        self.resource = resource_file.resource
        self.user = UserFactory(instructor=True)
        ResourceAccessFactory(user=self.user, resource=self.resource)
        self.content = ContentFactory(
            playlist=PlaylistFactory(owner=self.user), resource_file=resource_file
        )

    def open_editor(self):
        self.client.force_login(self.user)
        session = self.client.session
        session["oidc_id_token_expiration"] = time.time() + 3600
        session.save()
        return self.client.get(reverse("video_editor", args=[self.content.pk]))

    def test_use_and_copy_are_disabled_with_a_reason_when_no_overlays_exist(self):
        response = self.open_editor()

        self.assertContains(response, USE_EXISTING_DISABLED)
        self.assertContains(response, COPY_DISABLED)
        self.assertContains(response, "No overlays exist for this video yet.", count=2)

    def test_use_existing_is_disabled_when_the_only_overlay_is_already_in_use(self):
        self.content.overlay = OverlayFactory(resource=self.resource, owner=self.user)
        self.content.save()

        response = self.open_editor()

        self.assertContains(response, USE_EXISTING_DISABLED)
        self.assertContains(
            response, "The only overlay you can use is already on this video."
        )
        self.assertNotContains(response, COPY_DISABLED)

    def test_use_and_copy_are_enabled_when_another_instructors_overlay_is_available(
        self,
    ):
        self.content.overlay = OverlayFactory(resource=self.resource, owner=self.user)
        self.content.save()
        OverlayFactory(resource=self.resource, owner=UserFactory(instructor=True))

        response = self.open_editor()

        self.assertNotContains(response, USE_EXISTING_DISABLED)
        self.assertNotContains(response, COPY_DISABLED)
        self.assertContains(response, 'id="overlay-use-existing-pane"')
        self.assertContains(response, 'id="overlay-copy-pane"')

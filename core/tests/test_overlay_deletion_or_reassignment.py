from django.test import TestCase

from core.factories import ContentFactory
from core.factories import OverlayFactory
from core.factories import PlaylistFactory
from core.factories import UserFactory
from core.models import Overlay


class OverlayDeletionOrReassignmentTests(TestCase):
    def setUp(self):
        self.owner = UserFactory(instructor=True)
        self.overlay = OverlayFactory(owner=self.owner)
        self.owner_content = self._content_using_overlay(self.owner)

    def _content_using_overlay(self, user):
        return ContentFactory(
            playlist=PlaylistFactory(owner=user),
            resource_file__resource=self.overlay.resource,
            overlay=self.overlay,
        )

    def test_deletes_overlay_when_only_the_owner_uses_it(self):
        overlay_id = self.overlay.pk

        result = self.overlay.delete_or_reassign_ownership(self.owner)

        self.assertEqual(result, {"deleted": True, "reassigned": False})
        self.assertFalse(Overlay.objects.filter(pk=overlay_id).exists())
        self.owner_content.refresh_from_db()
        self.assertIsNone(self.owner_content.overlay_id)

    def test_reassigns_overlay_to_the_only_other_user(self):
        other_user = UserFactory(instructor=True)
        other_content = self._content_using_overlay(other_user)

        result = self.overlay.delete_or_reassign_ownership(self.owner)

        self.assertEqual(result, {"deleted": False, "reassigned": True})
        self.overlay.refresh_from_db()
        self.assertEqual(self.overlay.owner, other_user)
        self.owner_content.refresh_from_db()
        self.assertIsNone(self.owner_content.overlay_id)
        other_content.refresh_from_db()
        self.assertEqual(other_content.overlay_id, self.overlay.pk)

    def test_reassigns_overlay_to_the_named_new_owner_among_multiple_users(self):
        other_user = UserFactory(instructor=True)
        other_content = self._content_using_overlay(other_user)
        # Choose the later-created user so the default first candidate is not enough.
        new_owner = UserFactory(instructor=True)
        new_owner_content = self._content_using_overlay(new_owner)

        result = self.overlay.delete_or_reassign_ownership(
            self.owner, new_owner=new_owner
        )

        self.assertEqual(result, {"deleted": False, "reassigned": True})
        self.overlay.refresh_from_db()
        self.assertEqual(self.overlay.owner, new_owner)
        self.owner_content.refresh_from_db()
        self.assertIsNone(self.owner_content.overlay_id)
        for content in (other_content, new_owner_content):
            with self.subTest(content_id=content.pk):
                content.refresh_from_db()
                self.assertEqual(content.overlay_id, self.overlay.pk)

    def test_renames_transferred_overlay_when_new_owner_has_same_name_and_resource(
        self,
    ):
        new_owner = UserFactory(instructor=True)
        new_owner_content = self._content_using_overlay(new_owner)
        original_name = self.overlay.name
        existing_overlay = OverlayFactory(
            owner=new_owner,
            resource=self.overlay.resource,
            name=original_name,
        )

        result = self.overlay.delete_or_reassign_ownership(
            self.owner, new_owner=new_owner
        )

        self.assertEqual(result, {"deleted": False, "reassigned": True})
        self.overlay.refresh_from_db()
        self.assertEqual(self.overlay.owner, new_owner)
        self.assertEqual(self.overlay.resource_id, existing_overlay.resource_id)
        existing_overlay.refresh_from_db()
        self.assertNotEqual(self.overlay.name, existing_overlay.name)
        self.assertEqual(existing_overlay.name, original_name)
        self.assertEqual(existing_overlay.owner, new_owner)
        self.owner_content.refresh_from_db()
        self.assertIsNone(self.owner_content.overlay_id)
        new_owner_content.refresh_from_db()
        self.assertEqual(new_owner_content.overlay_id, self.overlay.pk)

"""Tests for the 0041 data migration that dates overrides saved before 0038."""

from datetime import timedelta
import importlib

from django.apps import apps
from django.test import TestCase
from django.utils import timezone

from core.factories import UserFactory
from core.models import PrivilegeLevel
from core.models import User

MIGRATION = importlib.import_module(
    "core.migrations.0041_backfill_privilege_override_expiry"
)


class BackfillOverrideExpiryTests(TestCase):
    def test_undated_instructor_override_grants_instructor_access_again(self):
        imported_owner = UserFactory(student=True)
        User.objects.filter(pk=imported_owner.pk).update(
            privilege_level_override=PrivilegeLevel.INSTRUCTOR
        )
        lapsed_at = timezone.now() - timedelta(days=1)
        lapsed = UserFactory(
            student=True,
            privilege_level_override=PrivilegeLevel.INSTRUCTOR,
            privilege_level_override_expires_at=lapsed_at,
        )

        MIGRATION.backfill_override_expiry(apps, None)

        for user in (imported_owner, lapsed):
            user.refresh_from_db()
        self.assertTrue(imported_owner.is_instructor)
        self.assertEqual(lapsed.privilege_level_override_expires_at, lapsed_at)
        self.assertFalse(lapsed.is_instructor)

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import Group
from django.contrib.messages import get_messages
from django.contrib.messages.storage.cookie import CookieStorage
from django.test import RequestFactory
from django.test import TestCase
from django.test import override_settings
from django.utils import timezone

from core.models import PrivilegeLevel
from core.models import User
from yvideo.odhOIDCAuthenticationBackend import OIDCUserAuth

try:
    from yvideo import secret_settings
except ImportError:
    from yvideo import secret_settings_template as secret_settings


class CreateUserTests(TestCase):
    """Covers the account-creation path exercised the first time a user logs in."""

    def setUp(self):
        self.request = RequestFactory().get("/")
        self.request._messages = CookieStorage(self.request)
        self.backend = OIDCUserAuth()
        self.backend.request = self.request

    def _worker_summary(self, **overrides):
        summary = {
            "first_name": "Jane",
            "last_name": "Doe",
            "email": "",
            "is_faculty": False,
            "is_student": False,
            "is_odh_employee": False,
        }
        summary.update(overrides)
        return summary

    @patch("core.model_utils.Api")
    def test_faculty_user_gets_netid_from_worker_id(self, MockApi):
        api = MockApi.return_value
        api.get_worker_id_from_byu_id.return_value = "W123"
        api.get_worker_summary.return_value = self._worker_summary(is_faculty=True)
        api.get_net_id_from_worker_id.return_value = "jdoe42"

        with patch.object(secret_settings, "ADMIN_BYUID_WHITELIST", []):
            user = self.backend.create_user({"byu_id": "byu-1"})

        self.assertIsNotNone(user)
        self.assertEqual(user.netid, "jdoe42")
        self.assertEqual(user.privilege_level, PrivilegeLevel.INSTRUCTOR)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        # Guards against regressing the bug where the bound method was called as
        # get_net_id_from_worker_id(self, worker_id).
        api.get_net_id_from_worker_id.assert_called_once_with("W123")
        self.assertTrue(User.objects.filter(username="byu-1").exists())

    @patch("core.model_utils.Api")
    def test_student_user_gets_netid_from_student_summary(self, MockApi):
        api = MockApi.return_value
        api.get_worker_id_from_byu_id.return_value = False
        api.get_student_summary.return_value = {
            "first_name": "Sam",
            "last_name": "Student",
            "net_id": "sstudent",
        }

        with patch.object(secret_settings, "ADMIN_BYUID_WHITELIST", []):
            user = self.backend.create_user({"byu_id": "byu-3"})

        self.assertIsNotNone(user)
        self.assertEqual(user.netid, "sstudent")
        self.assertEqual(user.privilege_level, PrivilegeLevel.STUDENT)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        api.get_net_id_from_worker_id.assert_not_called()

    @patch("core.model_utils.Api")
    def test_odh_employee_who_is_not_faculty_or_student_gets_no_account(self, MockApi):
        api = MockApi.return_value
        api.get_worker_id_from_byu_id.return_value = "W123"
        api.get_worker_summary.return_value = self._worker_summary(is_odh_employee=True)
        api.get_student_summary.return_value = None

        with patch.object(secret_settings, "ADMIN_BYUID_WHITELIST", []):
            user = self.backend.create_user({"byu_id": "byu-4"})

        self.assertIsNone(user)

    @patch("core.model_utils.Api")
    def test_whitelisted_worker_who_is_not_faculty_or_student_gets_admin_account(
        self, MockApi
    ):
        api = MockApi.return_value
        api.get_worker_id_from_byu_id.return_value = "W123"
        api.get_student_summary.return_value = None
        api.get_worker_summary.return_value = self._worker_summary()
        api.get_net_id_from_worker_id.return_value = "jdoe42"

        with patch.object(secret_settings, "ADMIN_BYUID_WHITELIST", ["byu-admin"]):
            user = self.backend.create_user({"byu_id": "byu-admin"})

        self.assertTrue(user.is_superuser)
        self.assertTrue(user.is_staff)

    @patch("core.model_utils.Api")
    def test_whitelisted_byu_id_without_byu_record_gets_no_account(self, MockApi):
        api = MockApi.return_value
        api.get_worker_id_from_byu_id.return_value = False
        api.get_student_summary.return_value = None

        with patch.object(secret_settings, "ADMIN_BYUID_WHITELIST", ["byu-admin"]):
            user = self.backend.create_user({"byu_id": "byu-admin"})

        self.assertIsNone(user)
        self.assertFalse(User.objects.exists())

    @patch("core.model_utils.update_user_enrollment")
    @patch("core.model_utils.Api")
    def test_new_student_is_warned_when_enrollment_sync_fails(self, MockApi, mock_sync):
        mock_sync.return_value = {"result_message": "Failed to update"}
        api = MockApi.return_value
        api.get_worker_id_from_byu_id.return_value = False
        api.get_student_summary.return_value = {
            "first_name": "Sam",
            "last_name": "Student",
            "net_id": "sstudent",
        }

        with patch.object(secret_settings, "ADMIN_BYUID_WHITELIST", []):
            user = self.backend.create_user({"byu_id": "byu-6"})

        self.assertIsNotNone(user)
        self.assertEqual(len(list(get_messages(self.request))), 1)


class UpdateUserTests(TestCase):
    """Covers the path exercised when an existing user logs in."""

    def setUp(self):
        self.request = RequestFactory().get("/")
        self.request._messages = CookieStorage(self.request)
        self.backend = OIDCUserAuth()
        self.backend.request = self.request

    def _warnings(self):
        return [m.message for m in get_messages(self.request)]

    def _login(self, user, MockApi, worker_summary=None, whitelist=()):
        api = MockApi.return_value
        student_record = {
            "first_name": "Sam",
            "last_name": "Student",
            "net_id": "sstudent",
        }
        if worker_summary is None:
            api.get_worker_id_from_byu_id.return_value = False
            api.get_student_summary.return_value = student_record
        else:
            api.get_worker_id_from_byu_id.return_value = "W123"
            api.get_net_id_from_worker_id.return_value = "jdoe42"
            api.get_student_summary.return_value = (
                student_record if worker_summary.get("is_student") else None
            )
            api.get_worker_summary.return_value = {
                "first_name": "Jane",
                "last_name": "Doe",
                "is_faculty": False,
                "is_student": False,
                "is_odh_employee": False,
                **worker_summary,
            }
        with patch.object(secret_settings, "ADMIN_BYUID_WHITELIST", list(whitelist)):
            logged_in = self.backend.update_user(user, {"byu_id": user.username})
        user.refresh_from_db()
        return logged_in

    @patch("core.model_utils.Api")
    def test_whitelisted_existing_user_is_elevated(self, MockApi):
        user = User.objects.create_user(username="byu-admin")

        self._login(user, MockApi, worker_summary={}, whitelist=["byu-admin"])

        self.assertTrue(user.is_staff)
        self.assertTrue(user.is_superuser)

    @patch("core.model_utils.Api")
    def test_hand_granted_admin_survives_faculty_login(self, MockApi):
        user = User.objects.create_user(
            username="byu-1",
            privilege_level=PrivilegeLevel.INSTRUCTOR,
            is_staff=True,
            is_superuser=True,
        )

        self._login(user, MockApi, worker_summary={"is_faculty": True})

        self.assertEqual(user.privilege_level, PrivilegeLevel.INSTRUCTOR)
        self.assertTrue(user.is_staff)
        self.assertTrue(user.is_superuser)

    @patch("core.model_utils.Api")
    def test_odh_faculty_becomes_staff_at_login(self, MockApi):
        user = User.objects.create_user(
            username="byu-3", privilege_level=PrivilegeLevel.INSTRUCTOR
        )

        self._login(
            user, MockApi, worker_summary={"is_faculty": True, "is_odh_employee": True}
        )

        self.assertTrue(user.is_staff)
        self.assertFalse(user.is_superuser)

    @patch("core.model_utils.Api")
    def test_faculty_who_is_also_student_becomes_instructor(self, MockApi):
        user = User.objects.create_user(username="byu-5")

        self._login(
            user, MockApi, worker_summary={"is_faculty": True, "is_student": True}
        )

        self.assertEqual(user.privilege_level, PrivilegeLevel.INSTRUCTOR)

    @patch("core.model_utils.Api")
    def test_missing_admin_whitelist_does_not_block_login(self, MockApi):
        user = User.objects.create_user(username="byu-9")

        with patch("core.model_utils.secret_settings", SimpleNamespace()):
            self._login(user, MockApi, worker_summary={"is_faculty": True})

        self.assertEqual(user.privilege_level, PrivilegeLevel.INSTRUCTOR)

    @patch("core.model_utils.Api")
    def test_faculty_marked_inactive_becomes_instructor(self, MockApi):
        user = User.objects.create_user(username="byu-10")

        self._login(
            user, MockApi, worker_summary={"is_faculty": True, "is_active": False}
        )

        self.assertEqual(user.privilege_level, PrivilegeLevel.INSTRUCTOR)

    @patch("core.model_utils.Api")
    def test_account_that_no_longer_qualifies_is_refused(self, MockApi):
        user = User.objects.create_user(
            username="byu-11", privilege_level=PrivilegeLevel.INSTRUCTOR
        )

        logged_in = self._login(user, MockApi, worker_summary={"is_odh_employee": True})

        self.assertIsNone(logged_in)
        self.assertEqual(user.privilege_level, PrivilegeLevel.INSTRUCTOR)

    @patch("core.model_utils.Api")
    def test_access_granted_by_hand_still_allows_login(self, MockApi):
        admin = User.objects.create_user(username="byu-12", is_superuser=True)
        override_holder = User.objects.create_user(
            username="byu-13",
            privilege_level_override=PrivilegeLevel.INSTRUCTOR,
            privilege_level_override_expires_at=timezone.now() + timedelta(days=1),
        )
        group_member = User.objects.create_user(username="byu-14")
        group_member.groups.add(Group.objects.create(name="Some group"))

        for user in (admin, override_holder, group_member):
            with self.subTest(user=user.username):
                self.assertIsNotNone(self._login(user, MockApi, worker_summary={}))

    @patch("core.model_utils.Api")
    def test_existing_user_logs_in_unchanged_when_byu_is_unreachable(self, MockApi):
        user = User.objects.create_user(username="byu-15", first_name="Old")
        MockApi.return_value.get_worker_id_from_byu_id.return_value = None

        logged_in = self.backend.update_user(user, {"byu_id": user.username})

        self.assertEqual(logged_in, user)
        user.refresh_from_db()
        self.assertEqual(user.first_name, "Old")
        self.assertEqual(len(self._warnings()), 1)

    @patch("core.model_utils.update_user_enrollment")
    @patch("core.model_utils.Api")
    def test_enrollments_sync_at_every_login(self, MockApi, mock_sync):
        mock_sync.return_value = {"result_message": ""}
        user = User.objects.create_user(
            username="byu-16", privilege_level=PrivilegeLevel.INSTRUCTOR
        )

        self._login(user, MockApi, worker_summary={"is_faculty": True})

        mock_sync.assert_called_once_with(user)
        self.assertEqual(self._warnings(), [])

    @patch("core.model_utils.update_user_enrollment", side_effect=KeyError("yearterm"))
    @patch("core.model_utils.Api")
    def test_failed_enrollment_sync_does_not_block_login(self, MockApi, mock_sync):
        user = User.objects.create_user(username="byu-17")

        logged_in = self._login(user, MockApi, worker_summary={"is_faculty": True})

        self.assertEqual(logged_in, user)
        self.assertEqual(len(self._warnings()), 1)

    @patch("core.model_utils.update_user_enrollment")
    @patch("core.model_utils.Api")
    def test_partly_failed_enrollment_sync_warns_user(self, MockApi, mock_sync):
        mock_sync.return_value = {"result_message": "Failed to update"}
        user = User.objects.create_user(username="byu-18")

        logged_in = self._login(user, MockApi, worker_summary={"is_faculty": True})

        self.assertEqual(logged_in, user)
        self.assertEqual(len(self._warnings()), 1)


@override_settings(
    OIDC_OP_LOGOUT_ENDPOINT="https://byu.example/logout", OIDC_RP_CLIENT_ID="yvideo"
)
class LogOutTests(TestCase):
    def test_log_out_sends_user_to_byu_and_back_to_logged_out_page(self):
        response = self.client.post("/oidc/logout/")

        self.assertRedirects(
            response,
            "https://byu.example/logout?client_id=yvideo&post_logout_redirect_uri="
            "http%3A%2F%2Ftestserver%2Flogged-out%2F",
            fetch_redirect_response=False,
        )

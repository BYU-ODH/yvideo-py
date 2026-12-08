import logging

from django.contrib import messages
from mozilla_django_oidc.auth import OIDCAuthenticationBackend

from core.api import Api
from core.api import ApiUnavailable
from core.legacy_migration import LEGACY_USERNAME_PREFIX
from core.model_utils import apply_byu_records
from core.models import User

logger = logging.getLogger(__name__)


class OIDCUserAuth(OIDCAuthenticationBackend):
    def verify_claims(self, claims):
        if "byu_id" in claims:
            return True
        logger.warning(
            "OIDC claims missing byu_id; received claims: %s",
            sorted(claims.keys()),
        )
        return False

    def create_user(self, claims):
        byu_id = claims["byu_id"]
        user = User(username=byu_id)
        enrollment_result = apply_byu_records(user)
        if enrollment_result is None:
            logger.info("Account not created for %s: does not qualify.", byu_id)
            return None
        self.warn_if_enrollment_failed(user, enrollment_result)
        return user

    def update_user(self, user, claims):
        try:
            enrollment_result = apply_byu_records(user)
        # BYU's APIs fail in many ways (timeouts, bad responses, term gaps), and
        # none of them should lock out people who already have an account.
        except Exception:
            logger.exception(
                "Could not check %s against BYU's records; letting them in "
                "without updating their account.",
                user.username,
            )
            self.warn_enrollment_not_updated()
            return user
        if enrollment_result is None:
            logger.info("Login refused for %s: no longer qualifies.", user.username)
            return None
        self.warn_if_enrollment_failed(user, enrollment_result)
        return user

    def warn_if_enrollment_failed(self, user, enrollment_result):
        if user.netid and enrollment_result["result_message"]:
            self.warn_enrollment_not_updated()

    def warn_enrollment_not_updated(self):
        messages.warning(
            self.request,
            "We couldn't update your course enrollments from BYU, so playlists "
            "for some of your courses may be missing. Try signing out and back in later.",
        )

    def filter_users_by_claims(self, claims):
        byu_id = claims.get("byu_id")
        if not byu_id:
            return User.objects.none()
        user = User.objects.filter(username=byu_id).first() or self.adopt_imported_user(
            byu_id
        )
        return [user] if user else User.objects.none()

    @staticmethod
    def adopt_imported_user(byu_id):
        """Give this person the legacy-imported account that matches their netid.

        Imported accounts carry a placeholder username, so they can only be found
        by netid. Accounts with a real username are never matched this way.
        """
        imported = User.objects.filter(username__startswith=LEGACY_USERNAME_PREFIX)
        if not imported.exists():
            return None
        api = Api()
        # If BYU's API fails here, stop rather than let the caller create a new
        # account, because that account would hide the imported one for good.
        worker_id = api.get_worker_id_from_byu_id(byu_id)
        if worker_id is None:
            raise ApiUnavailable("Could not look up this user's worker ID.")
        if worker_id:
            netid = api.get_net_id_from_worker_id(worker_id)
            if not netid:
                raise ApiUnavailable("Could not look up this worker's netid.")
        else:
            netid = (api.get_student_summary(byu_id) or {}).get("net_id")
            if not netid:
                return None
        matches = list(imported.filter(netid__iexact=netid)[:2])
        if len(matches) != 1:
            return None
        user = matches[0]
        user.username = byu_id
        user.save(update_fields=["username"])
        return user

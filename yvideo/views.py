from urllib.parse import urlencode

from django.conf import settings
from django.contrib import auth
from django.contrib.auth import login as django_login
from django.contrib.auth.decorators import login_not_required
from django.http import HttpResponse
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from core.dev_features import DEMO_ADMIN_USERNAME
from core.dev_features import is_dev_quick_login_enabled
from core.dev_features import is_local_dev_host
from core.models import User

django_login = login_not_required(django_login)


def oidc_login(request):
    if request.user.is_authenticated:
        return HttpResponseRedirect("/playlists")
    return HttpResponseRedirect(reverse("oidc_authentication_init"))


# Ending only the Y-Video session would leave BYU sign-in active, and the next visit
# would sign the user straight back in. So without BYU's logout endpoint, nothing is
# logged out. The user does not need to be signed in, so a stale tab can still log
# out of BYU.
@require_POST
@login_not_required
def log_out(request):
    if not settings.OIDC_OP_LOGOUT_ENDPOINT:
        return render(request, "core/logout_failed.html")
    auth.logout(request)
    query = urlencode(
        {
            "client_id": settings.OIDC_RP_CLIENT_ID,
            "post_logout_redirect_uri": request.build_absolute_uri(
                reverse("logged_out")
            ),
        }
    )
    return HttpResponseRedirect(f"{settings.OIDC_OP_LOGOUT_ENDPOINT}?{query}")


@login_not_required
def dev_quick_login(request):
    if not is_dev_quick_login_enabled() or not is_local_dev_host(request.get_host()):
        return HttpResponse(status=404)

    try:
        admin_user = User.objects.get(
            username=DEMO_ADMIN_USERNAME,
            is_active=True,
            is_staff=True,
            is_superuser=True,
        )
    except User.DoesNotExist:
        return HttpResponse(
            "Demo admin account not found. Run `uv run manage.py seed_demo_data` first.",
            status=409,
        )

    next_url = request.GET.get("next") or "/"
    if not url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        next_url = "/"

    request.session.flush()
    django_login(
        request=request,
        user=admin_user,
        backend="django.contrib.auth.backends.ModelBackend",
    )
    return HttpResponseRedirect(next_url)

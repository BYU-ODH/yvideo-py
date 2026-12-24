# Copy this file to secret_settings.py
# NEVER COMMIT secret_settings.py to the repository!
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "testserver"]
DEBUG = True
DEV_QUICK_LOGIN_ENABLED = False
# Development-only fallback so local runs and CI tests work without secret_settings.py.
SECRET_KEY = "dev-only-insecure-secret-key"
TIME_ZONE = "America/Denver"
# How many days ahead an instructor must ask for a new file.
# FILE_REQUEST_MIN_DAYS = 5
API_CLIENT_ID = ""
API_CLIENT_SECRET = ""

# Login grants admin to these BYU IDs but never revokes it; remove admin by
# hand in Django admin.
ADMIN_BYUID_WHITELIST = []

# For URLs that contain query string variables that differ based on logged in user,
# provide the entire url up to the '?', exclusive.
# example: api.example.com/v1/?some_variable=some_value should be recorded here as:
# API_EXAMPLE = "api.example.com/v1/"
# a method using this url will append the ?some_variable=some_value to the end of the url
API_AUTH_TOKEN_URL = ""
API_YEARTERM_URL = ""
API_WORKER_ID_IAM_URL = ""
API_NET_ID_IAM_URL = ""
API_WORKER_SUMMARY_URL = ""
API_STUDENT_SUMMARY_URL = ""
API_STUDENT_ENROLLMENTS_URL = ""
# Local directory holding legacy media; read only by import_legacy_media.
LEGACY_MIGRATION_MEDIA_ROOT = ""


# Required when behind a reverse proxy (Apache, nginx).
# Uncomment both lines for deployed environments.
# WARNING Modifying this setting can compromise your site’s security. Ensure you fully understand your setup before changing it.
# Make sure ALL of the following are true before setting this (assuming the values from the example above):
# * Your Django app is behind a proxy.
# * Your proxy strips the X-Forwarded-Proto header from all incoming requests, even when it contains a comma-separated list of protocols. In other words, if end users include that header in their requests, the proxy will discard it.
# * Your proxy sets the X-Forwarded-Proto header and sends it to Django, but only for requests that originally come in via HTTPS.
# If any of those are not true, you should keep this setting set to its default None and find another way of determining HTTPS, perhaps via custom middleware.
# SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
# CSRF_TRUSTED_ORIGINS = ["https://example.com"]

# OIDC (open Id Connect) based SSO (Single sign on) settings
OIDC_RP_CLIENT_ID = ""
OIDC_RP_CLIENT_SECRET = ""
OIDC_RP_SIGN_ALGO = ""
OIDC_OP_AUTHORIZATION_ENDPOINT = ""
OIDC_OP_TOKEN_ENDPOINT = ""
OIDC_OP_USER_ENDPOINT = ""
OIDC_OP_JWKS_ENDPOINT = ""
OIDC_OP_LOGOUT_ENDPOINT = ""
LOGIN_REDIRECT_URL = ""
OIDC_USE_PKCE = False  # typically True for dev/stage and False for production. check with credential provider
OIDC_PKCE_CODE_CHALLENGE_METHOD = ""
OIDC_RENEW_ID_TOKEN_EXPIRY_SECONDS = 43200

# Subtitle translation in local development. Deployments set LIBRETRANSLATE in .env instead.
# docker run --rm -p 5055:5000 -e LT_LOAD_ONLY=en,es libretranslate/libretranslate:v1.11.0
# LIBRETRANSLATE_URL = "http://localhost:5055"
# LIBRETRANSLATE_LANGUAGES = "en,es"

# --- International Cinema (#246; see DEPLOY_IC.md) ---------------------------------
#
# Sync is pull-only: the booth calls production, never the reverse.
#
# Both production and the booth: the booth's sync token, the same long random value on
# each (e.g. `python -c "import secrets; print(secrets.token_urlsafe(32))"`).
# IC_SYNC_TOKEN = "<shared secret>"
#
# Where projection masters live. Defaults to <repo>/ic_projection; in containers the
# quadlet mounts it at /app/ic_projection and sets this through the environment.
# IC_PROJECTION_ROOT = "ic_projection"
#
# Production: days to keep slideshow and trailer files after their last program ends.
# IC_VIDEO_RETENTION_DAYS = 30
#
# What the booth's Chrome is verified to decode (set from the booth spike):
# IC_BOOTH_VIDEO_CODECS = ["h264"]            # add "hevc" once hardware decode is confirmed
#
# Booth only. The booth is a userless, read-only mirror: set DEBUG = False and
# ALLOWED_HOSTS = ["localhost", "127.0.0.1"].
# IS_IC_INSTANCE = True
# IC_PARENT_URL = "https://yvideo.example.edu"

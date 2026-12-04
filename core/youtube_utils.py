"""Helpers for detecting and provisioning YouTube-backed Content."""

from datetime import timedelta
import logging
import re
import time
from urllib.parse import parse_qs
from urllib.parse import urlparse

from django.conf import settings
from django.utils import timezone
import requests

from .models import YOUTUBE_RESOURCE_ID_PREFIX
from .models import YOUTUBE_VIDEO_ID_PATTERN
from .models import Resource

logger = logging.getLogger(__name__)

_ID_RE = re.compile(YOUTUBE_VIDEO_ID_PATTERN)


# A YouTube Resource's name when YouTube couldn't tell us the video's title.
UNTITLED_NAME = "Untitled"
UNTITLED_RETRY_INTERVAL = timedelta(days=1)

# Spacing title requests out keeps bulk work like the legacy import from being
# rate-limited or blocked by YouTube.
SECONDS_BETWEEN_TITLE_REQUESTS = 1
_last_title_request = None


def parse_youtube_video_id(url):
    """Extract a YouTube video id from a URL, or return None if unrecognized.

    Handles ``watch?v=<id>``, ``youtu.be/<id>``, and ``/embed/<id>``, ignoring extraneous
    query params (timestamps, share tracking, etc).

    ``/shorts/<id>`` is deliberately *not* accepted. A Short is vertical, and the player
    reports a constant 16:9 as its intrinsic size (the IFrame API exposes no real
    resolution - see YouTubeVideoElement.videoWidth), which is what AnnotationPlayer feeds
    to contentRect() to decide where the picture sits inside the element box. For a 9:16
    video that computed frame is roughly three times too wide, so every blur would be
    stored and drawn against a rectangle the video does not occupy. Refusing the URL is
    honest; silently misplacing blurs is not. Accepting Shorts means carrying a real aspect
    ratio through to the element first.
    """
    if not url:
        return None

    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[len("www.") :]
    elif host.startswith("m."):
        host = host[len("m.") :]

    video_id = None
    if host == "youtu.be":
        video_id = parsed.path.lstrip("/").split("/")[0]
    elif host in ("youtube.com", "youtube-nocookie.com"):
        if parsed.path == "/watch":
            video_id = parse_qs(parsed.query).get("v", [None])[0]
        else:
            match = re.match(r"^/embed/([^/]+)", parsed.path)
            if match:
                video_id = match.group(1)

    if video_id and _ID_RE.fullmatch(video_id):
        return video_id
    return None


def youtube_watch_url(video_id):
    return f"https://www.youtube.com/watch?v={video_id}"


def fetch_youtube_title(video_id):
    """The video's title on YouTube, or None if YouTube can't be reached or won't say."""
    global _last_title_request
    if not settings.YOUTUBE_TITLE_LOOKUP:
        return None
    if _last_title_request is not None:
        time.sleep(
            max(
                0,
                _last_title_request + SECONDS_BETWEEN_TITLE_REQUESTS - time.monotonic(),
            )
        )
    _last_title_request = time.monotonic()
    try:
        response = requests.get(
            "https://www.youtube.com/oembed",
            params={"url": youtube_watch_url(video_id), "format": "json"},
            timeout=5,
        )
        response.raise_for_status()
        title = (response.json().get("title") or "").strip()[:255]
        return title or None
    except requests.RequestException as e:
        logger.warning(f"Could not fetch YouTube title for {video_id}: {e}")
        return None


def retry_untitled_youtube_resource(resource):
    """Look up the title again for a YouTube resource left Untitled, at most once a day."""
    video_id = youtube_video_id_for_resource(resource)
    if (
        not video_id
        or resource.name != UNTITLED_NAME
        or resource.updated_at > timezone.now() - UNTITLED_RETRY_INTERVAL
    ):
        return
    resource.name = fetch_youtube_title(video_id) or UNTITLED_NAME
    # Saving even without a title restarts the wait before the next try.
    resource.save(update_fields=["name", "updated_at"])


def youtube_video_id_for_resource(resource):
    """The video id a Resource is the YouTube-backed record for, or None if it isn't one."""
    imdb_id = resource.imdb_id or ""
    if not imdb_id.startswith(YOUTUBE_RESOURCE_ID_PREFIX):
        return None
    video_id = imdb_id[len(YOUTUBE_RESOURCE_ID_PREFIX) :]
    return video_id if _ID_RE.fullmatch(video_id) else None


def youtube_video_id_for_content(content, source_url):
    """The video to embed for `content`, or None if it isn't YouTube-backed.

    `source_url` must be the caller's already permission-checked source URL
    (``User.get_content_source_url``), and a falsy one short-circuits to None: the Resource
    is readable without any such check, so consulting it first would hand the video id to
    users who are not allowed to view the content.

    Past that gate the Resource wins over the URL, because annotations belong to the
    Resource's annotation sets. Falling back to the URL covers YouTube Content saved on a
    Resource that isn't the video's own, which older dev databases still have.
    """
    if not source_url:
        return None
    return youtube_video_id_for_resource(content.resource) or parse_youtube_video_id(
        source_url
    )


def get_or_create_youtube_resource(video_id, requester_username):
    """Get-or-create the per-video Resource that backs a YouTube Content.

    Deduped by ``imdb_id`` (not ``name``, which is just a human-facing label an
    admin could rename, and not by Content row), so the same video reused
    across multiple playlists shares one Resource - and therefore one
    annotation-set pool - while different videos never share.
    """
    imdb_id = f"{YOUTUBE_RESOURCE_ID_PREFIX}{video_id}"
    resource = Resource.objects.filter(imdb_id=imdb_id).first()
    if resource is not None:
        retry_untitled_youtube_resource(resource)
    else:
        resource, _ = Resource.objects.get_or_create(
            imdb_id=imdb_id,
            defaults={
                "name": fetch_youtube_title(video_id) or UNTITLED_NAME,
                # Video titles aren't unique, so the id keeps the name unique.
                "name_disambiguator": f"YouTube {video_id}",
                "media_type": Resource.MediaType.WEB,
                "requester_username": requester_username,
            },
        )
    return resource

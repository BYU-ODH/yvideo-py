"""Helpers for detecting and provisioning YouTube-backed Content."""

import logging
import re
from urllib.parse import parse_qs
from urllib.parse import urlparse

from django.conf import settings
import requests

from .models import YOUTUBE_VIDEO_ID_PATTERN
from .models import Resource

logger = logging.getLogger(__name__)

_ID_RE = re.compile(YOUTUBE_VIDEO_ID_PATTERN)

# The prefix a YouTube-backed Resource's imdb_id carries, ahead of the video id itself.
RESOURCE_ID_PREFIX = "YT"

# A YouTube Resource's name when YouTube couldn't tell us the video's title.
UNTITLED_NAME = "Untitled"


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
    if not settings.YOUTUBE_TITLE_LOOKUP:
        return None
    try:
        response = requests.get(
            "https://www.youtube.com/oembed",
            params={"url": youtube_watch_url(video_id), "format": "json"},
            timeout=5,
        )
        response.raise_for_status()
        return response.json().get("title")
    except requests.RequestException as e:
        logger.warning(f"Could not fetch YouTube title for {video_id}: {e}")
        return None


def youtube_video_id_for_resource(resource):
    """The video id a Resource is the YouTube-backed record for, or None if it isn't one."""
    imdb_id = resource.imdb_id or ""
    if not imdb_id.startswith(RESOURCE_ID_PREFIX):
        return None
    video_id = imdb_id[len(RESOURCE_ID_PREFIX) :]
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
    imdb_id = f"{RESOURCE_ID_PREFIX}{video_id}"
    resource = Resource.objects.filter(imdb_id=imdb_id).first()
    if resource is None:
        title = fetch_youtube_title(video_id)
        resource, _ = Resource.objects.get_or_create(
            imdb_id=imdb_id,
            defaults={
                "name": (title or "").strip()[:255] or UNTITLED_NAME,
                # Video titles aren't unique, so the id keeps the name unique.
                "name_disambiguator": f"YouTube {video_id}",
                "media_type": Resource.MediaType.WEB,
                "requester_username": requester_username,
            },
        )
    return resource

import logging

from django.db.models import Case
from django.db.models import When
from django.db.models.functions import Lower
from django.db.models.functions import Substr
from django.utils import timezone

logger = logging.getLogger(__name__)

ANNOTATION_DESCRIPTIONS = {
    "skip": "Sets the video to the end time. Any scrubber clicks between the start and end of a skip are automatically moved to the end time.",
    "mute": "Turns off the audio during between the start and end times.",
    "blank": "Places a black box over the video display (a mute for visual content).",
    "pause": "Forces the video to pause playback. If a message is defined, that message will display until the video resumes. The video will not resume until the viewer clicks play.",
    "blur": "Creates a movable, re-sizable box that blurs any content behind it. The box will change location and size based on anchor point times and dimensions. Multiple blurs can be active at the same time. To place a blur in a new location, simply click where the center of the blur should be or click and drag the blur into position. If the blur needs to change every frame or nearly every frame, push the right arrow key to advance the video 1 frame and click where the blur should be centered at, then adjust the size of the blur as needed. If you find you need to blur a large part of the video, consider using a blank or skip tool.",
    "comment": "Creates a movable, re-sizable box that contains a text field. The color of the text can be changed if black text doesn't provide enough contrast with the background video scene.",
    "clip": "Creates a snippet of a video and includes all tool items that would normally be played during the viewing of the entire content.",
}

# Map annotation type strings to their timeline/panel icon's static path.
ANNOTATION_ICONS = {
    "skip": "img/skip-icon.svg",
    "mute": "img/mute-icon.svg",
    "blank": "img/blank-icon.svg",
    "pause": "img/pause-icon.svg",
    "blur": "img/blur-icon.svg",
    "comment": "img/comment-icon.svg",
    "clip": "img/clip-icon.svg",
}


def estimate_current_yearterm(today=None):
    """Estimate the current BYU yearterm code (e.g. "20264") from the date.

    Term cutoffs approximate the BYU academic calendar
    (https://academiccalendar.byu.edu/), whose exact dates shift a few days
    each year (2026: Winter Jan 5 - Apr 15, Spring Apr 27 - Jun 15,
    Summer Jun 22 - Aug 10, Fall Sep 2 - Dec 10). Days in the gap between
    two terms are split at the midpoint, except that the winter break through
    December belongs to Fall. For the authoritative answer, use
    Api.get_current_year_term, which requires a BYU API credential.
    """
    if today is None:
        today = timezone.localdate()
    if (today.month, today.day) >= (8, 22):
        term = "5"  # Fall
    elif (today.month, today.day) >= (6, 19):
        term = "4"  # Summer
    elif (today.month, today.day) >= (4, 22):
        term = "3"  # Spring
    else:
        term = "1"  # Winter
    return f"{today.year}{term}"


TERM_NAMES = {"1": "Winter", "3": "Spring", "4": "Summer", "5": "Fall"}
SHORT_TERM_NAMES = {"1": "Wint", "3": "Spr", "4": "Sum", "5": "Fall"}


def display_yearterm(yearterm, short=False):
    """Human-readable yearterm, e.g. "20261" -> "Winter 2026", or "Wint 2026" if short."""
    if not yearterm:
        return ""
    try:
        term_name = (SHORT_TERM_NAMES if short else TERM_NAMES)[yearterm[4:]]
    except KeyError:
        logger.error(f"Invalid yearterm: {yearterm}")
        return yearterm
    return f"{term_name} {yearterm[:4]}"


def hms2seconds(hms):
    """Convert a time string in 'HH:MM:SS.SS' format to total seconds."""
    parts = hms.split(":")
    if len(parts) == 3:
        hours, minutes, seconds = map(float, parts)
        return (hours * 3600) + (minutes * 60) + seconds
    elif len(parts) == 2:
        minutes, seconds = map(float, parts)
        return (minutes * 60) + seconds
    else:
        raise ValueError("Time format must be 'HH:MM:SS.SS'")


def time2seconds(value):
    """Seconds from a time as the editor sends it: 'H:MM:SS.SS' from a field, a number from a drag.

    The editor's time fields show what seconds2hms wrote and post back what they show, while the
    timeline sends the numbers it works in. Mirrors parseTimeStringToSeconds in static/js/utils.js.
    """
    if isinstance(value, str) and ":" in value:
        return hms2seconds(value)
    return float(value)


def seconds2hms(seconds):
    """Convert total seconds to an 'H:MM:SS.SS' string. Negative input renders as 0."""
    # Display helper: never crash a page over bad stored data. Invalid times are
    # rejected where they are written (update_annotation), not here.
    seconds = max(0, seconds)
    seconds = round(seconds, 2)
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = seconds - (hours * 3600 + minutes * 60)
    return f"{hours}:{minutes:02d}:{secs:05.2f}"


def title_sort(field):
    """Sorts a text field ignoring case and a leading "a", "an", or "the"."""
    lowered = Lower(field)
    return Case(
        When(**{f"{field}__istartswith": "the "}, then=Substr(lowered, 5)),
        When(**{f"{field}__istartswith": "an "}, then=Substr(lowered, 4)),
        When(**{f"{field}__istartswith": "a "}, then=Substr(lowered, 3)),
        default=lowered,
    )


def normalize_whitespace(value):
    return " ".join(value.split())

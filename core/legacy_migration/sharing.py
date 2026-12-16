"""Find legacy overlays and subtitles that several contents can share."""

from collections import Counter
import json
from pathlib import Path
import subprocess

from ..subtitle_uploads import repaired_cue_end

# Legacy editor bookkeeping that doesn't change what viewers see.
COSMETIC_KEYS = {"icon", "active", "layer", "halfLayer"}
DRIFT_SECONDS = 2
TYPO_CUE_SHARE = 0.05
HIGH_CONFIDENCE = 0.9
# Legacy's default subtitle label (Cakchiquel), almost never the real language.
DEFAULT_LABEL = "Cakchiquel"
DEFAULT_LABEL_CODES = {"cak"}
PLACEHOLDER_LANGUAGE_CODES = {"und"}
DETECTION_SAMPLE_CHARS = 5000
DETECTOR = (
    Path(__file__).resolve().parents[2] / "scripts" / "detect_subtitle_languages.py"
)


def _dump(item):
    return json.dumps(item, sort_keys=True)


def _without_cosmetics(item):
    item = {k: v for k, v in item.items() if k not in COSMETIC_KEYS}
    # Legacy stored times both as numbers and as strings.
    for field in ("start", "end"):
        if field in item:
            item[field] = round(float(item[field] or 0), 3)
    return item


def overlay_items(events, clips):
    """Tool items and clips with cosmetic fields removed, in a stable order."""
    items = [_without_cosmetics(event) for event in events]
    items += [_without_cosmetics({**clip, "type": "clip"}) for clip in clips]
    return sorted(items, key=_dump)


def subtitle_cues(raw):
    """Cues with whitespace and timing noise removed, or the raw text if it isn't JSON."""
    try:
        cues = json.loads(raw or "[]")
        return tuple(
            (
                round(float(cue.get("start") or 0), 3),
                round(float(cue.get("end") or 0), 3),
                " ".join(str(cue.get("text") or "").split()),
            )
            for cue in cues
        )
    except (TypeError, ValueError, AttributeError):
        return (raw,)


def repaired_cues(raw):
    """Cues with text that end before they start, with the end the import gives them."""
    cues = subtitle_cues(raw)
    if any(not isinstance(cue, tuple) for cue in cues):
        return []
    starts = [cue[0] for cue in cues]
    return [
        {
            "index": index,
            "start": start,
            "legacy_end": end,
            "imported_end": repaired_cue_end(start, starts),
            "text": text,
        }
        for index, (start, end, text) in enumerate(cues)
        if end <= start and text
    ]


def has_cues(cues):
    """Whether a track has anything to show; text that isn't JSON counts."""
    return any(not isinstance(cue, tuple) or cue[2] for cue in cues)


def subtitle_text(cues):
    return " ".join(cue[2] for cue in cues if isinstance(cue, tuple))[
        :DETECTION_SAMPLE_CHARS
    ]


def _by_time(item):
    return str(item.get("type")), float(item.get("start") or 0)


def _untimed(item):
    timed = {"start", "end"}
    if str(item.get("type")).lower() == "censor":
        # Blur boxes carry their own keyframe times, so a retimed blur differs there too.
        timed.add("position")
    return {k: v for k, v in item.items() if k not in timed}


def describe_overlay_difference(a, b):
    """How b differs from a when they are near-identical, otherwise None."""
    count_a, count_b = Counter(map(_dump, a)), Counter(map(_dump, b))
    if count_a < count_b:
        return f"the second adds {len(b) - len(a)} tool item(s) to the first"
    if count_b < count_a:
        return f"the first adds {len(a) - len(b)} tool item(s) to the second"
    if len(a) != len(b):
        return None
    drift = 0.0
    for item_a, item_b in zip(sorted(a, key=_by_time), sorted(b, key=_by_time)):
        if _untimed(item_a) != _untimed(item_b):
            return None
        for field in ("start", "end"):
            drift = max(
                drift,
                abs(float(item_a.get(field) or 0) - float(item_b.get(field) or 0)),
            )
    if drift > DRIFT_SECONDS:
        return None
    if not drift:
        return f"same {len(a)} tool item(s), blur positions differ"
    return f"same {len(a)} tool item(s), times differ by up to {drift:.2f}s"


def describe_subtitle_difference(a, b):
    """How two cue lists differ when only a few cues' text was edited, otherwise None."""
    if len(a) != len(b) or any(not isinstance(cue, tuple) for cue in (*a, *b)):
        return None
    if any(cue_a[:2] != cue_b[:2] for cue_a, cue_b in zip(a, b)):
        return None
    changed = sum(cue_a[2] != cue_b[2] for cue_a, cue_b in zip(a, b))
    if changed > len(a) * TYPO_CUE_SHARE:
        return None
    return f"text differs in {changed} of {len(a)} cues"


def detect_languages(texts):
    """Run the detector script; returns (results, None) or (None, why it was skipped)."""
    if not texts:
        return {"supported": [], "detected": {}}, None
    try:
        completed = subprocess.run(
            ["uv", "run", "--quiet", str(DETECTOR)],
            input=json.dumps(texts),
            capture_output=True,
            text=True,
            timeout=1800,
            check=True,
        )
        return json.loads(completed.stdout), None
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        stderr = getattr(exc, "stderr", "") or ""
        if isinstance(stderr, bytes):
            stderr = stderr.decode(errors="replace")
        return None, (stderr.strip().splitlines() or [str(exc)])[-1]


def confidence_level(confidence, labels_supported):
    # The detector only picks among languages it knows, so when a label names a
    # language it can't recognize, even a confident guess could be wrong.
    if confidence >= HIGH_CONFIDENCE:
        return "high" if labels_supported else "medium"
    return "medium" if confidence >= 0.6 and labels_supported else "low"


def detected_code(detection, bcp47):
    """The detected code in the same ISO 639 form as a Language's bcp47."""
    return detection["iso639_1" if len(bcp47) == 2 else "iso639_3"]

"""The geometry constants the browser keeps its own copy of, held to the values in core/models.py.

The rig has to clamp, snap and predict between animation frames, without a round trip, so a handful
of the numbers in core/models.py are re-declared in JavaScript. Two copies of one number drift in
silence: the browser files a drag under a point the server files somewhere else, or clamps a box the
server then clamps differently, and every test still passes.

The *behavioural* mirrors are already held together by shared case tables - geometry_at/rectAtTime
and reconcile_blur_anchor_points/blurAnchorPointsLostByRetiming, in core/tests/test_blur_anchor_points.py and
tests/js/blur-retiming.test.js. This module holds the raw numbers underneath them, which no case
table pins: a table written against 0.05 keeps passing when one side becomes 0.06.

Parsed out of the source rather than asserted in a JS test because Python is where the source of
truth lives, and because `manage.py test core` is the suite that always runs.

Deliberately not listed here: NUDGE_PERCENT, SCRUB_SECONDS, SAME_TIME_SECONDS and the like. Those
are properties of the browser's input handling with no server counterpart, so there is nothing for
them to disagree with.
"""

from pathlib import Path
import re

from django.test import SimpleTestCase

from core.models import BLUR_MIN_HEIGHT
from core.models import BLUR_MIN_WIDTH
from core.models import BLUR_RETIME_TOLERANCE_SECONDS
from core.models import BLUR_SNAP_SECONDS
from core.models import BLUR_TIME_PRECISION
from core.models import COMMENT_MIN_HEIGHT
from core.models import COMMENT_MIN_WIDTH
from core.translation import MAX_TEXT_LENGTH

REPO_ROOT = Path(__file__).resolve().parents[2]

# (js module, js constant, python value it mirrors)
MIRRORED_CONSTANTS = [
    ("core/static/js/BlurEditor.js", "MIN_WIDTH", BLUR_MIN_WIDTH),
    ("core/static/js/BlurEditor.js", "MIN_HEIGHT", BLUR_MIN_HEIGHT),
    ("core/static/js/BlurEditor.js", "SNAP_SECONDS", BLUR_SNAP_SECONDS),
    ("core/static/js/editor.js", "COMMENT_MIN_WIDTH", COMMENT_MIN_WIDTH),
    ("core/static/js/editor.js", "COMMENT_MIN_HEIGHT", COMMENT_MIN_HEIGHT),
    (
        "core/static/js/SubtitleTranslationPanel.js",
        "MAX_TEXT_LENGTH",
        MAX_TEXT_LENGTH,
    ),
    ("core/static/js/video-geometry.js", "TIME_PRECISION", BLUR_TIME_PRECISION),
    (
        "core/static/js/video-geometry.js",
        "RETIME_TOLERANCE_SECONDS",
        BLUR_RETIME_TOLERANCE_SECONDS,
    ),
]


def read_js_constant(module_path, name):
    """The numeric literal `name` is declared with, or None if it is not declared at all.

    Returning None rather than raising lets the test report a renamed constant as its own failure:
    a rename is the same drift as a changed value, and it must not read as "nothing to check".
    """
    source = (REPO_ROOT / module_path).read_text()
    match = re.search(
        rf"^(?:export\s+)?const\s+{re.escape(name)}\s*=\s*(-?\d+(?:\.\d+)?)\s*;",
        source,
        re.MULTILINE,
    )
    return float(match.group(1)) if match else None


class JsConstantParityTests(SimpleTestCase):
    def test_mirrored_constants_match_the_python_values(self):
        for module_path, name, expected in MIRRORED_CONSTANTS:
            with self.subTest(module=module_path, constant=name):
                found = read_js_constant(module_path, name)
                self.assertIsNotNone(
                    found,
                    f"{name} is no longer declared as a plain numeric const in {module_path}. "
                    f"If it moved or was renamed, update MIRRORED_CONSTANTS; if the browser no "
                    f"longer needs it, drop the entry.",
                )
                self.assertEqual(
                    found,
                    float(expected),
                    f"{module_path} has {name} = {found}, but core/models.py says {expected}. "
                    f"The browser and the server have to agree on this number.",
                )

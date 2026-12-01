# Create your tests here.
import copy
from datetime import date
from functools import cmp_to_key
import json
import re
import unittest
import unittest.mock

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.test import override_settings
from django.urls import reverse

from .. import api
from ..factories import AnnotationSetFactory
from ..factories import BlankAnnotationFactory
from ..factories import ClipFactory
from ..factories import CommentAnnotationFactory
from ..factories import ContentFactory
from ..factories import CourseFactory
from ..factories import LanguageFactory
from ..factories import MuteAnnotationFactory
from ..factories import PlaylistFactory
from ..factories import PlaylistUserAccessFactory
from ..factories import ResourceFactory
from ..factories import ResourceFileFactory
from ..factories import SubtitleFactory
from ..factories import TrackFactory
from ..factories import UserFactory
from ..models import AnnotationSet
from ..models import BlurAnchorPoint
from ..models import BlurAnnotation
from ..models import Content
from ..models import PauseAnnotation
from ..models import PlaylistRole
from ..models import Resource
from ..models import ResourceFileKey
from ..models import SkipAnnotation
from ..models import validate_font_color
from ..subtitle_uploads import VTTCue
from ..subtitle_uploads import build_vtt_file_string_from_cues
from ..subtitle_uploads import nudge_cue_times
from ..subtitle_uploads import parse_subtitle_text
from ..utils import estimate_current_yearterm
from ..utils import seconds2hms
from ..utils import time2seconds


class ResourceImdbIdGenerationTests(TestCase):
    def test_omitted_imdb_id_is_auto_generated(self):
        resource = Resource.objects.create(
            name="Test Resource", requester_username="req00001"
        )
        self.assertRegex(resource.imdb_id, r"^BYU\d{10}$")

    def test_blank_imdb_id_is_auto_generated(self):
        resource = Resource.objects.create(
            name="Test Resource 2", requester_username="req00002", imdb_id=""
        )
        self.assertRegex(resource.imdb_id, r"^BYU\d{10}$")

    def test_field_allows_null_so_blank_placeholders_never_collide(self):
        # Resource.save() normalizes a missing/blank imdb_id to None before the
        # initial insert (rather than saving ""), so two Resources created
        # without an explicit imdb_id can't collide on the unique constraint
        # before generate_internal_imdb_id assigns each its real, pk-derived
        # value. That requires the field itself to allow NULL.
        self.assertTrue(Resource._meta.get_field("imdb_id").null)


_LIVE_OIT_API_CONFIGURED = bool(api.secret_settings.API_AUTH_TOKEN_URL)


@unittest.skipUnless(
    _LIVE_OIT_API_CONFIGURED,
    "needs real OIT API credentials in yvideo/secret_settings.py (absent in CI)",
)
class LiveOitApiTests(TestCase):
    """Calls BYU's real OIT APIs, so these only run where credentials are configured."""

    def test_live_api_build_auth_header(self):
        new_api = api.Api()
        pattern = r"Bearer[ ]\S*"
        result = new_api.build_auth_header()
        self.assertRegex(result, pattern)

    def test_live_api_get_current_year_term(self):
        pattern = r"[0-9]{4}[1-6]"
        new_api = api.Api()
        result = new_api.get_current_year_term()
        self.assertRegex(result["yearterm"], pattern)


class ApiTests(TestCase):
    def test_calculate_next_year_term(self):
        # Pure date arithmetic; bypasses __init__, which would fetch a live auth token.
        new_api = api.Api.__new__(api.Api)
        fall_to_winter = new_api.calculate_next_year_term("20255")
        self.assertEqual(fall_to_winter, "20261")
        winter_to_spring = new_api.calculate_next_year_term("20261")
        self.assertEqual(winter_to_spring, "20263")
        spring_to_summer = new_api.calculate_next_year_term("20263")
        self.assertEqual(spring_to_summer, "20264")
        summer_to_fall = new_api.calculate_next_year_term("20264")
        self.assertEqual(summer_to_fall, "20265")


class EstimateCurrentYeartermTests(TestCase):
    """Boundaries approximate the BYU academic calendar; see utils.py."""

    def test_term_boundaries(self):
        cases = [
            (date(2026, 1, 1), "20261"),  # winter break -> Winter
            (date(2026, 2, 14), "20261"),  # mid Winter semester
            (date(2026, 4, 21), "20261"),  # last day counted as Winter
            (date(2026, 4, 22), "20263"),  # first day counted as Spring
            (date(2026, 5, 15), "20263"),  # mid Spring term
            (date(2026, 6, 18), "20263"),  # last day counted as Spring
            (date(2026, 6, 19), "20264"),  # first day counted as Summer
            (date(2026, 7, 17), "20264"),  # mid Summer term
            (date(2026, 8, 21), "20264"),  # last day counted as Summer
            (date(2026, 8, 22), "20265"),  # first day counted as Fall
            (date(2026, 10, 31), "20265"),  # mid Fall semester
            (date(2026, 12, 31), "20265"),  # winter break stays Fall
            (date(2027, 1, 1), "20271"),  # year rolls over at Jan 1
        ]
        for today, expected in cases:
            with self.subTest(today=today):
                self.assertEqual(estimate_current_yearterm(today), expected)

    def test_defaults_to_current_date(self):
        yearterm = estimate_current_yearterm()
        self.assertRegex(yearterm, r"^\d{4}[1345]$")

    def test_course_factory_uses_estimate(self):
        course = CourseFactory()
        self.assertEqual(course.yearterm, estimate_current_yearterm())


class DisplayYeartermTests(TestCase):
    def test_course_valid_yearterm(self):
        course = CourseFactory(yearterm="20261")
        self.assertEqual(course.display_yearterm(), "Winter 2026")
        self.assertIn("Winter 2026", str(course))

    def test_course_invalid_term_returns_raw_yearterm(self):
        course = CourseFactory(yearterm="20269")
        self.assertEqual(course.display_yearterm(), "20269")

    def test_course_empty_yearterm_does_not_raise(self):
        course = CourseFactory(yearterm="")
        self.assertEqual(course.display_yearterm(), "")
        str(course)  # must not raise UnboundLocalError


class Seconds2HMSTests(TestCase):
    def test_zero_seconds(self):
        """Test conversion when input is 0 seconds."""
        self.assertEqual(seconds2hms(0), "0:00:00.00")

    def test_fractional_seconds(self):
        """Test conversion with fractional seconds."""
        self.assertEqual(seconds2hms(59.999), "0:01:00.00")  # rounds to 2 decimals

    def test_multiple_hours(self):
        """Test conversion for more than 1 hour."""
        self.assertEqual(seconds2hms(3723.5), "1:02:03.50")  # 1h 2m 3.5s

    def test_minute_carry(self):
        """Test that minutes carry correctly into hours."""
        self.assertEqual(seconds2hms(7200), "2:00:00.00")  # 1h + 60m → 2h 0m

    def test_seconds_carry(self):
        """Test that seconds carry correctly into minutes."""
        self.assertEqual(seconds2hms(3660), "1:01:00.00")

    def test_exact_hour_and_minutes(self):
        """Test exact hour and minute boundary."""
        self.assertEqual(seconds2hms(3720), "1:02:00.00")  # 1h 2m 0s

    def test_negative_seconds_goes_to_zero(self):
        """Negative input is rendered as zero rather than raising."""
        self.assertEqual(seconds2hms(-1), "0:00:00.00")


class Time2SecondsTests(TestCase):
    """The editor posts times in whichever shape the gesture produced them."""

    def test_a_formatted_time_from_a_form_field(self):
        self.assertEqual(time2seconds("1:02:03.50"), 3723.5)

    def test_a_number_from_a_timeline_drag(self):
        self.assertEqual(time2seconds(8.5), 8.5)

    def test_a_number_that_arrived_as_a_string(self):
        self.assertEqual(time2seconds("8.5"), 8.5)


class SubtitlesTests(TestCase):
    def setUp(self):
        self.UNSUPPORTED_VTT_METADATA = {
            "REGION": "id:fred\nwidth:40%\nlines:3\nregionanchor:0%,100%\nviewportanchor:10%,90%\nscroll:up",
            "STYLE": "::cue {\nbackground-image: linear-gradient(to bottom, dimgray, lightgray);\ncolor: papayawhip;\n}",
            "NOTE": "This is an example of a note",
        }
        self.TEST_VTT_DATA = [
            {
                "type": "CUE",
                "payload": "Hildy! How are you?",
                "start_time": "00:00:00.123",
                "end_time": "00:00:00.907",
            },
            {
                "type": "CUE",
                "payload": "",
                "start_time": "00:00:01.000",
                "end_time": "00:00:01.400",
            },
            {
                "type": "CUE",
                "payload": "Tell me, is the lord of the universe in?",
                "start_time": "00:00:01.501",
                "end_time": "00:00:02.905",
            },
            {
                "type": "CUE",
                "payload": "Yes, he's in - in a bad humor",
                "start_time": "00:00:03.000",
                "end_time": "00:00:04.200",
            },
            {
                "type": "CUE",
                "payload": "Somebody must've stolen the crown jewels",
                "start_time": "00:00:04.300",
                "end_time": "00:00:06.000",
            },
        ]
        self.TEST_VTT = "WEBVTT\n\n"
        cue_index = 0
        num_cues = len(self.TEST_VTT_DATA)
        for vtt_data in self.TEST_VTT_DATA:
            cue_index += 1
            self.TEST_VTT += f"{vtt_data['start_time']} --> {vtt_data['end_time']}"
            self.TEST_VTT += f"\n{vtt_data['payload']}"
            if cue_index < num_cues:
                self.TEST_VTT += "\n\n"

        self.TEST_VTT_CUES = [
            VTTCue(
                type=entry["type"],
                payload=entry["payload"],
                start_time=entry["start_time"],
                end_time=entry["end_time"],
            )
            for entry in self.TEST_VTT_DATA
        ]

    def test_build_vtt_file_string_from_cues(self):
        translated_string = build_vtt_file_string_from_cues(self.TEST_VTT_CUES)
        self.assertEqual(translated_string, self.TEST_VTT)
        self.assertEqual(build_vtt_file_string_from_cues([]), "WEBVTT\n\n")
        for cue, entry in zip(self.TEST_VTT_CUES, self.TEST_VTT_DATA):
            self.assertEqual(cue.display_start_time(), entry["start_time"])
            self.assertEqual(cue.display_end_time(), entry["end_time"])

        for start_time, end_time, expected_start, expected_end in (
            ("0:00:00.90", 1.234, "00.900", "01.234"),
            ("0", "1", "00.000", "01.000"),
            ("00", "01", "00.000", "01.000"),
            ("0.00", "1.2", "00.000", "01.200"),
            ("0:0:0", "0:0:1.2", "00.000", "01.200"),
            ("0:00:0.01", "0:00:1.", "00.010", "01.000"),
        ):
            with self.subTest(start_time=start_time, end_time=end_time):
                cue = VTTCue(
                    type="CUE",
                    payload="",
                    start_time=start_time,
                    end_time=end_time,
                )
                self.assertEqual(
                    build_vtt_file_string_from_cues([cue]),
                    f"WEBVTT\n\n00:00:{expected_start} --> 00:00:{expected_end}\n",
                )

    def test_parse_subtitle_text(self):
        cues = parse_subtitle_text(self.TEST_VTT)
        new_cues_count = len(cues)
        old_cues_count = len(self.TEST_VTT_CUES)
        self.assertEqual(new_cues_count, old_cues_count)
        for index in range(0, new_cues_count):
            new_cue = cues[index]
            old_cue = self.TEST_VTT_CUES[index]
            self.assertEqual(new_cue.type, old_cue.type)
            self.assertEqual(new_cue.payload, old_cue.payload)
            self.assertEqual(new_cue.start_time, old_cue.start_time)
            self.assertEqual(new_cue.end_time, old_cue.end_time)

        for header in ("WEBVTT\n\n", "WEBVTT\n \t\n"):
            with self.subTest(header=header):
                self.assertEqual(parse_subtitle_text(header), [])
        for cue_type, payload in self.UNSUPPORTED_VTT_METADATA.items():
            with self.subTest(cue_type=cue_type):
                self.assertEqual(
                    parse_subtitle_text(f"WEBVTT\n\n{cue_type}\n{payload}"),
                    [],
                )

    def test_nudge_cue_times(self):
        cues_copy = copy.deepcopy(self.TEST_VTT_CUES)

        forward_nudge = 5
        nudge_cue_times(self.TEST_VTT_CUES, [], forward_nudge)
        for cue_index in range(0, len(cues_copy)):
            cue_copy = cues_copy[cue_index]
            test_cue = self.TEST_VTT_CUES[cue_index]
            if cue_copy.type != "CUE" or test_cue.type != "CUE":
                continue
            self.assertAlmostEqual(
                cue_copy.start_time + forward_nudge, test_cue.start_time
            )
            self.assertAlmostEqual(cue_copy.end_time + forward_nudge, test_cue.end_time)

        backward_nudge = -1 * forward_nudge
        nudge_cue_times(self.TEST_VTT_CUES, [], backward_nudge)
        for cue_index in range(0, len(cues_copy)):
            cue_copy = cues_copy[cue_index]
            test_cue = self.TEST_VTT_CUES[cue_index]
            if cue_copy.type != "CUE" or test_cue.type != "CUE":
                continue
            self.assertAlmostEqual(cue_copy.start_time, test_cue.start_time)
            self.assertAlmostEqual(cue_copy.end_time, test_cue.end_time)

        excluded_cues = [2, 3]
        nudge_cue_times(self.TEST_VTT_CUES, excluded_cues, forward_nudge)
        for cue_index in range(0, len(cues_copy)):
            cue_copy = cues_copy[cue_index]
            test_cue = self.TEST_VTT_CUES[cue_index]
            if cue_copy.type != "CUE" or test_cue.type != "CUE":
                continue
            if cue_index in excluded_cues:
                self.assertAlmostEqual(cue_copy.start_time, test_cue.start_time)
                self.assertAlmostEqual(cue_copy.end_time, test_cue.end_time)
            else:
                self.assertAlmostEqual(
                    cue_copy.start_time + forward_nudge, test_cue.start_time
                )
                self.assertAlmostEqual(
                    cue_copy.end_time + forward_nudge, test_cue.end_time
                )


class FontColorValidationTests(TestCase):
    def setUp(self):
        self.invalid_hexcodes = [
            "G12B34",
            "Z99999",
            "FF@000",
            "123L56",
            "??FF00",
            "FF00",
            "ABC12",
            "#ABC12",
            "A1",
            "A",
            "CC00FF1",
        ]
        self.valid_hexcodes = [
            "FFFFFF",
            "000000",
            "FF0000",
            "00FF00",
            "0000FF",
            "FFFF00",
            "FFA500",
            "800080",
            "FFC0CB",
            "FFF",
            "000",
            "F00",
            "0F0",
            "00F",
            "CCC",
            "abc123",
            "def456",
            "a1b2c3",
            "d4e5f6",
            "abcdef",
            "f0e1d2",
            "c3b2a1",
            "af0123",
            "be4567",
            "cf8901",
            "ace",
            "bdf",
            "fba",
            "ead",
            "cba",
        ]

    def test_invalid_hexcodes(self):
        for code in self.invalid_hexcodes:
            with self.assertRaises(ValidationError):
                validate_font_color(code)

    def test_valid_hexcodes(self):
        for code in self.valid_hexcodes:
            try:
                validate_font_color(code)
            except Exception:
                self.fail("Failed to validate valid hexcode")


# The tests in AnnotationSetCreateForContentTests were created by Claude and reviewed by BDR 4/24/2026
# Except then it I realized the tests were bad and I had to refactor them. AI did write the test setup though. BDR 4/30/2026
class AnnotationSetCreateForContentTests(TestCase):
    def setUp(self):
        self.owner = UserFactory(instructor=True)
        self.resource = ResourceFactory()
        self.resource_file = ResourceFileFactory(resource=self.resource)
        self.playlist = PlaylistFactory(owner=self.owner)
        self.content = ContentFactory(
            playlist=self.playlist,
            resource_file=self.resource_file,
        )

        self.original_set = AnnotationSetFactory(
            name="Original Set",
            resource=self.resource,
            owner=self.owner,
        )
        # the last track stays empty, so copies and imports must keep empty tracks
        self.tracks = [
            TrackFactory(
                annotation_set=self.original_set,
                name=f"Track {i + 1}",
                stack_position=i,
            )
            for i in range(6)
        ]

        # Track 0 holds an example of every annotation subclass so per-track
        # copy/serialization paths are exercised for all types on a single track.
        full_coverage_track = self.tracks[0]

        self.mute_annotation = MuteAnnotationFactory(
            track=full_coverage_track,
            name="Mute 1",
            start_time=0.0,
            end_time=2.0,
            description="mute opening",
        )
        self.comment_annotation = CommentAnnotationFactory(
            track=full_coverage_track,
            name="Comment 1",
            start_time=3.0,
            end_time=5.0,
            description="opening comment",
            text="Observe the framing",
            x=20.0,
            y=30.0,
            width=20.0,
            font_size_in_rem=1.0,
            font_color="abcdef",
        )
        self.blank_annotation = BlankAnnotationFactory(
            track=full_coverage_track,
            name="Blank 1",
            start_time=6.0,
            end_time=8.0,
            description="blank interlude",
        )
        self.skip_annotation = SkipAnnotation.objects.create(
            track=full_coverage_track,
            name="Skip 1",
            start_time=9.0,
            end_time=12.0,
            description="skip intro",
        )
        self.pause_annotation = PauseAnnotation.objects.create(
            track=full_coverage_track,
            name="Pause 1",
            start_time=13.0,
            end_time=13.0,
            description="pause for prompt",
            message="Discuss what you saw",
        )
        self.blur_annotation = BlurAnnotation.objects.create(
            track=full_coverage_track,
            name="Blur 1",
            start_time=15.0,
            end_time=20.0,
            description="blur face on screen",
        )
        for time, x, y in [(15.0, 10.0, 20.0), (17.5, 15.0, 25.0), (20.0, 20.0, 30.0)]:
            BlurAnchorPoint.objects.create(
                blur_annotation=self.blur_annotation,
                time=time,
                x=x,
                y=y,
                width=100.0,
                height=80.0,
            )
        ClipFactory(
            track=full_coverage_track,
            name="Clip 1",
            start_time=21.0,
            end_time=25.0,
            description="opening scene",
        )

        # Tracks 1-4 collectively cover every annotation type at least once so
        # distributed-across-tracks copy/serialization paths are also exercised.
        MuteAnnotationFactory(
            track=self.tracks[1],
            name="Mute 2",
            start_time=22.0,
            end_time=26.0,
            description="mute second section",
        )
        BlankAnnotationFactory(
            track=self.tracks[2],
            name="Blank 2",
            start_time=27.0,
            end_time=30.0,
            description="blank second section",
        )
        SkipAnnotation.objects.create(
            track=self.tracks[2],
            name="Skip 2",
            start_time=31.0,
            end_time=34.0,
            description="skip interlude",
        )
        PauseAnnotation.objects.create(
            track=self.tracks[3],
            name="Pause 2",
            start_time=35.0,
            end_time=35.0,
            description="pause for reflection",
            message="Reflect before continuing",
        )
        CommentAnnotationFactory(
            track=self.tracks[3],
            name="Comment 2",
            start_time=36.0,
            end_time=40.0,
            description="closing comment",
            text="Note the composition",
            x=20.0,
            y=30.0,
            width=20.0,
            font_size_in_rem=1.0,
            font_color="abcdef",
        )
        distributed_blur = BlurAnnotation.objects.create(
            track=self.tracks[4],
            name="Blur 2",
            start_time=42.0,
            end_time=48.0,
            description="blur logo",
        )
        for time, x, y in [(42.0, 5.0, 10.0), (45.0, 6.0, 11.0), (48.0, 7.0, 12.0)]:
            BlurAnchorPoint.objects.create(
                blur_annotation=distributed_blur,
                time=time,
                x=x,
                y=y,
                width=50.0,
                height=50.0,
            )

    def _assert_annotation_set_json_is_correct(self, original_set_json, new_set_json):
        self.assertTrue("tracks" in original_set_json and "tracks" in new_set_json)
        self.assertTrue(len(original_set_json["tracks"]) == len(new_set_json["tracks"]))

        # check that the tracks are equivalent except for id values, indicating successful copy
        for i in range(0, len(original_set_json["tracks"])):
            orig_track = original_set_json["tracks"][i]
            new_track = new_set_json["tracks"][i]
            self.assertTrue(orig_track["name"] == new_track["name"])
            self.assertTrue(orig_track["stack_position"] == new_track["stack_position"])
            self.assertTrue(orig_track["id"] != new_track["id"])

        # check that the annotations are equivalent except for ids and each maps to a real track
        self.assertTrue(
            "annotations" in original_set_json and "annotations" in new_set_json
        )
        self.assertTrue(
            len(original_set_json["annotations"]) == len(new_set_json["annotations"])
        )

        def sort_annotations(a, b):
            a_name = a["name"]
            b_name = b["name"]
            if a_name < b_name:
                return -1
            elif a_name > b_name:
                return 1
            else:
                return 0

        orig_annotations = original_set_json["annotations"]
        orig_annotations.sort(key=cmp_to_key(sort_annotations))
        new_annotations = new_set_json["annotations"]
        new_annotations.sort(key=cmp_to_key(sort_annotations))
        for i in range(0, len(orig_annotations)):
            # check inherited BaseAnnotation attributes
            orig_annotation = orig_annotations[i]
            new_annotation = new_annotations[i]
            self.assertTrue(orig_annotation["name"] == new_annotation["name"])
            self.assertTrue(
                orig_annotation["track_name"] == new_annotation["track_name"]
            )
            self.assertTrue(orig_annotation["start"] == new_annotation["start"])
            self.assertTrue(orig_annotation["end"] == new_annotation["end"])
            self.assertTrue(
                orig_annotation["description"] == new_annotation["description"]
            )
            self.assertTrue(new_annotation["active"])
            orig_type = orig_annotation["type"]
            self.assertTrue(orig_type == new_annotation["type"])

            # check for annotation type specific attributes
            if orig_type == "pause":
                self.assertTrue(orig_annotation["message"] == new_annotation["message"])
            elif orig_type == "comment":
                self.assertTrue(orig_annotation["text"] == new_annotation["text"])
                for field in ("x", "y", "width"):
                    self.assertEqual(orig_annotation[field], new_annotation[field])
                self.assertTrue(
                    orig_annotation["font_size_in_rem"]
                    == new_annotation["font_size_in_rem"]
                )
                self.assertTrue(
                    orig_annotation["font_color"] == new_annotation["font_color"]
                )
            elif orig_type == "blur":
                self.assertTrue(
                    len(orig_annotation["positions"])
                    == len(new_annotation["positions"])
                )
                # check that the anchor points are correct
                for j in range(0, len(orig_annotation["positions"])):
                    orig_blur_anchor_point = orig_annotation["positions"][j]
                    new_blur_anchor_point = new_annotation["positions"][j]
                    self.assertTrue(
                        orig_blur_anchor_point["id"] != new_blur_anchor_point["id"]
                    )
                    self.assertTrue(
                        orig_blur_anchor_point["time"] == new_blur_anchor_point["time"]
                    )
                    self.assertTrue(
                        orig_blur_anchor_point["x"] == new_blur_anchor_point["x"]
                    )
                    self.assertTrue(
                        orig_blur_anchor_point["y"] == new_blur_anchor_point["y"]
                    )
                    self.assertTrue(
                        orig_blur_anchor_point["width"]
                        == new_blur_anchor_point["width"]
                    )
                    self.assertTrue(
                        orig_blur_anchor_point["height"]
                        == new_blur_anchor_point["height"]
                    )

    def test_create_for_content_with_annotations_json(self):
        original_set_json = self.original_set.to_player_json()
        annotation_set_json = json.dumps(original_set_json)

        new_set = AnnotationSet.create_for_content(
            content=self.content,
            user=self.owner,
            set_name="Copied From JSON",
            annotation_set_json=annotation_set_json,
        )

        self.assertIsNotNone(new_set)

        # compare to_player_json output of both sets
        new_set_json = new_set.to_player_json()
        self._assert_annotation_set_json_is_correct(original_set_json, new_set_json)

    def test_create_for_content_with_annotation_set_id_to_copy(self):
        original_json = self.original_set.to_player_json()

        new_set = AnnotationSet.create_for_content(
            content=self.content,
            user=self.owner,
            set_name="Copied From Existing Set",
            annotation_set_id_to_copy=self.original_set.pk,
        )

        self.assertIsNotNone(new_set)
        self.assertEqual(new_set.resource, self.resource)
        self.assertEqual(new_set.owner, self.owner)

        self._assert_annotation_set_json_is_correct(
            original_json, new_set.to_player_json()
        )

    def test_copy_without_name_is_named_after_source_and_copier(self):
        self.owner.first_name, self.owner.last_name = "Ada", "Lovelace"
        self.owner.save()

        names = [
            AnnotationSet.create_for_content(
                content=self.content,
                user=self.owner,
                annotation_set_id_to_copy=self.original_set.pk,
            ).name
            for _ in range(2)
        ]

        self.assertEqual(
            names,
            [
                "Original Set (copied by Ada Lovelace)",
                "Original Set (copied by Ada Lovelace) (2)",
            ],
        )

    def test_import_skips_malformed_annotations_and_keeps_the_rest(self):
        annotation_set_json = json.dumps(
            {
                "tracks": [{"name": "Track 1", "stack_position": 0}],
                "annotations": [
                    {"class_type": "MuteAnnotation", "track_name": "Track 1"},
                    {"class_type": "NoSuchAnnotation", "track_name": "Track 1"},
                    {"track_name": "Track 1"},
                    {"class_type": "MuteAnnotation", "track_name": "Missing"},
                ],
            }
        )

        new_set = AnnotationSet.create_for_content(
            content=self.content,
            user=self.owner,
            annotation_set_json=annotation_set_json,
        )

        self.assertIsNotNone(new_set)
        self.assertEqual(len(new_set.get_active_annotations_from_tracks()), 1)

    def test_import_of_repeated_track_names_keeps_every_track(self):
        annotation_set_json = json.dumps(
            {
                "tracks": [
                    {"name": "Track 1", "stack_position": 0},
                    {"name": "Track 1", "stack_position": 1},
                ],
                "annotations": [],
            }
        )

        new_set = AnnotationSet.create_for_content(
            content=self.content,
            user=self.owner,
            annotation_set_json=annotation_set_json,
        )

        self.assertEqual(
            [track.name for track in new_set.get_tracks()], ["Track 1", "Track 2"]
        )

    def test_import_keeps_annotations_on_a_blank_named_track(self):
        annotation_set_json = json.dumps(
            {
                "tracks": [{"name": "  ", "stack_position": 0}],
                "annotations": [{"class_type": "MuteAnnotation", "track_name": "  "}],
            }
        )

        new_set = AnnotationSet.create_for_content(
            content=self.content,
            user=self.owner,
            annotation_set_json=annotation_set_json,
        )

        [track] = new_set.get_tracks()
        self.assertEqual(track.name, "Track 1")
        self.assertEqual(len(track.get_active_annotations()), 1)


class ContentClipsOnlyViewTests(TestCase):
    """Tests for the clips_only field in the get_player_data and update_content views."""

    def setUp(self):
        self.user = UserFactory(instructor=True)
        self.client.force_login(self.user)
        self.playlist = PlaylistFactory(owner=self.user)
        self.resource_file = ResourceFileFactory()
        self.content_clips_only = ContentFactory(
            playlist=self.playlist,
            resource_file=self.resource_file,
            clips_only=True,
        )
        self.content_no_clips_only = ContentFactory(
            playlist=self.playlist,
            resource_file=self.resource_file,
            clips_only=False,
        )

        # Create a ResourceFileKey so the player endpoint can be accessed
        ResourceFileKey.objects.create(
            user=self.user,
            resource_file=self.resource_file,
        )

        # Set up an annotation set with a clip
        self.annotation_set = AnnotationSetFactory(
            resource=self.resource_file.resource,
            owner=self.user,
        )
        track = TrackFactory(annotation_set=self.annotation_set)
        ClipFactory(
            track=track,
            start_time=10.0,
            end_time=30.0,
        )
        self.content_clips_only.annotation_set = self.annotation_set
        self.content_clips_only.save()

    def _get_player_data(self, content):
        return self.client.post(reverse("get_player_data", args=[content.pk]))

    def _patch_content(self, content, **fields):
        return self.client.patch(
            reverse("update_content", args=[content.pk]),
            data=json.dumps(fields),
            content_type="application/json",
        )

    def test_player_data_reflects_the_content_clips_only_flag(self):
        clips_only_response = self._get_player_data(self.content_clips_only)
        no_clips_only_response = self._get_player_data(self.content_no_clips_only)

        self.assertTrue(clips_only_response.json()["clipsOnly"])
        self.assertFalse(no_clips_only_response.json()["clipsOnly"])

    def test_player_data_returns_clips_list(self):
        response = self._get_player_data(self.content_clips_only)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn("clips", data)
        self.assertEqual(len(data["clips"]), 1)
        clip = data["clips"][0]
        self.assertEqual(clip["class_type"], "Clip")
        self.assertAlmostEqual(clip["start"], 10.0)
        self.assertAlmostEqual(clip["end"], 30.0)

    def test_player_data_does_not_duplicate_clips_in_annotations(self):
        response = self._get_player_data(self.content_clips_only)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        annotation_class_types = [a["class_type"] for a in data["annotations"]]
        self.assertNotIn("Clip", annotation_class_types)

    def test_patch_content_toggles_clips_only(self):
        set_response = self._patch_content(self.content_no_clips_only, clips_only=True)
        clear_response = self._patch_content(self.content_clips_only, clips_only=False)

        self.assertEqual(set_response.status_code, 204)
        self.assertEqual(clear_response.status_code, 204)
        self.content_no_clips_only.refresh_from_db()
        self.content_clips_only.refresh_from_db()
        self.assertTrue(self.content_no_clips_only.clips_only)
        self.assertFalse(self.content_clips_only.clips_only)


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    }
)
class ContentAllowCaptionsViewTests(TestCase):
    """Tests for how Content.allow_captions shapes get_player_data."""

    def setUp(self):
        self.owner = UserFactory(instructor=True)
        self.playlist = PlaylistFactory(owner=self.owner, published=True)
        self.resource_file = ResourceFileFactory()
        SubtitleFactory(resource=self.resource_file.resource, owner=self.owner)
        self.student = UserFactory(student=True)
        PlaylistUserAccessFactory(
            user=self.student,
            playlist=self.playlist,
            playlist_role=PlaylistRole.STUDENT,
        )

    def _player_data(self, user, allow_captions):
        content = ContentFactory(
            playlist=self.playlist,
            resource_file=self.resource_file,
            published=True,
            allow_captions=allow_captions,
        )
        self.client.force_login(user)
        response = self.client.post(reverse("get_player_data", args=[content.pk]))
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_student_gets_subtitles_when_captions_are_allowed(self):
        data = self._player_data(self.student, allow_captions=True)
        self.assertTrue(data["allowCaptions"])
        self.assertEqual(len(data["subtitleTracks"]), 1)
        self.assertTrue(data["has_subtitles"])

    def test_student_gets_no_subtitles_when_captions_are_disallowed(self):
        data = self._player_data(self.student, allow_captions=False)
        self.assertFalse(data["allowCaptions"])
        self.assertEqual(data["subtitleTracks"], [])
        self.assertFalse(data["has_subtitles"])

    def test_student_request_skips_reading_subtitles_when_captions_are_disallowed(self):
        with unittest.mock.patch.object(Content, "get_subtitles") as get_subtitles:
            self._player_data(self.student, allow_captions=False)
        get_subtitles.assert_not_called()

    def test_editor_still_gets_subtitles_when_captions_are_disallowed(self):
        data = self._player_data(self.owner, allow_captions=False)
        self.assertFalse(data["allowCaptions"])
        self.assertEqual(len(data["subtitleTracks"]), 1)


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    }
)
class ContentHasClipsWarningTests(TestCase):
    """Tests for Content.has_clips() and the overlay settings no-clips warning."""

    def setUp(self):
        self.user = UserFactory(instructor=True)
        # Rendering the settings form is a GET request, which
        # mozilla_django_oidc's SessionRefresh middleware intercepts unless the
        # session's auth backend is explicitly non-OIDC.
        self.client.force_login(
            self.user, backend="django.contrib.auth.backends.ModelBackend"
        )
        self.playlist = PlaylistFactory(owner=self.user)
        self.resource_file = ResourceFileFactory()
        self.annotation_set = AnnotationSetFactory(
            resource=self.resource_file.resource,
            owner=self.user,
        )
        track = TrackFactory(annotation_set=self.annotation_set)
        ClipFactory(track=track, start_time=5.0, end_time=15.0)

    def test_has_clips_is_true_when_an_active_clip_exists(self):
        content = ContentFactory(
            playlist=self.playlist,
            resource_file=self.resource_file,
            annotation_set=self.annotation_set,
        )
        self.assertTrue(content.has_clips())

    def test_has_clips_is_false_without_an_annotation_set(self):
        content = ContentFactory(
            playlist=self.playlist,
            resource_file=self.resource_file,
        )
        self.assertFalse(content.has_clips())

    def _clips_only_warning_is_visible(self, content):
        # The warning <div> is always rendered (so updateContentSettings.js can
        # toggle it live as the button changes) - whether it's shown or not
        # comes down to the "hidden" attribute on that element, not whether its
        # text appears in the response at all.
        response = self.client.get(
            reverse("render_overlay_settings_form", args=[content.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "core/partials/overlay_settings_form.html")
        warning_tag = re.search(
            rb'<div id="clips-only-warning"[^>]*>', response.content
        )
        self.assertIsNotNone(warning_tag, "clips-only-warning element not rendered")
        return b"hidden" not in warning_tag.group()

    def test_overlay_settings_form_warns_when_clips_only_is_on_with_no_clips(self):
        content = ContentFactory(
            playlist=self.playlist,
            resource_file=self.resource_file,
            clips_only=True,
        )
        self.assertTrue(self._clips_only_warning_is_visible(content))

    def test_overlay_settings_form_does_not_warn_when_clips_exist(self):
        content = ContentFactory(
            playlist=self.playlist,
            resource_file=self.resource_file,
            annotation_set=self.annotation_set,
            clips_only=True,
        )
        self.assertFalse(self._clips_only_warning_is_visible(content))

    def test_overlay_settings_form_does_not_warn_when_clips_only_is_off(self):
        content = ContentFactory(
            playlist=self.playlist,
            resource_file=self.resource_file,
            clips_only=False,
        )
        self.assertFalse(self._clips_only_warning_is_visible(content))


class DefaultSubtitleTrackTests(TestCase):
    """Tests for the instructor-chosen default subtitle track on Content."""

    def setUp(self):
        self.owner = UserFactory(instructor=True)
        self.resource = ResourceFactory()
        self.resource_file = ResourceFileFactory(resource=self.resource)
        self.playlist = PlaylistFactory(owner=self.owner)
        self.content = ContentFactory(
            playlist=self.playlist,
            resource_file=self.resource_file,
        )
        self.subtitle_en = SubtitleFactory(resource=self.resource, owner=self.owner)
        self.subtitle_es = SubtitleFactory(resource=self.resource, owner=self.owner)

    def test_default_subtitle_track_is_null_by_default(self):
        content = Content.objects.get(pk=self.content.pk)
        self.assertIsNone(content.default_subtitle_track)

    def test_get_subtitles_default_flag_false_when_no_default_set(self):
        subtitles = self.content.get_subtitles()
        self.assertEqual(len(subtitles), 2)
        for sub in subtitles:
            self.assertFalse(sub["default"])

    def test_get_subtitles_marks_exactly_one_default(self):
        self.content.default_subtitle_track = self.subtitle_en
        self.content.save()
        subtitles = self.content.get_subtitles()
        defaults = [s for s in subtitles if s["default"]]
        non_defaults = [s for s in subtitles if not s["default"]]
        self.assertEqual(len(defaults), 1)
        self.assertEqual(len(non_defaults), 1)
        self.assertEqual(defaults[0]["id"], self.subtitle_en.pk)

    def test_get_subtitles_default_flag_in_player_json(self):
        self.content.default_subtitle_track = self.subtitle_es
        self.content.save()
        player_json = self.content.get_player_json()
        subtitle_tracks = player_json["subtitleTracks"]
        defaults = [s for s in subtitle_tracks if s["default"]]
        self.assertEqual(len(defaults), 1)
        self.assertEqual(defaults[0]["id"], self.subtitle_es.pk)

    def test_set_null_clears_default(self):
        self.content.default_subtitle_track = self.subtitle_en
        self.content.save()
        self.content.default_subtitle_track = None
        self.content.save()
        content = Content.objects.get(pk=self.content.pk)
        self.assertIsNone(content.default_subtitle_track)
        subtitles = content.get_subtitles()
        for sub in subtitles:
            self.assertFalse(sub["default"])


class GetSubtitlesSrclangTests(TestCase):
    """srclang must be a real BCP 47 tag: browsers generate a <track>'s
    native fallback label and do language matching from `srclang` alone, and
    BCP 47's preferred form for a language with an ISO 639-1 code is that
    2-letter code, not a 3-letter ISO 639-3 form."""

    def setUp(self):
        self.owner = UserFactory(instructor=True)
        self.resource = ResourceFactory()
        self.resource_file = ResourceFileFactory(resource=self.resource)
        self.playlist = PlaylistFactory(owner=self.owner)
        self.content = ContentFactory(
            playlist=self.playlist,
            resource_file=self.resource_file,
        )

    def test_srclang_is_the_two_letter_code_for_a_major_language(self):
        english = LanguageFactory(bcp47="en")
        SubtitleFactory(resource=self.resource, owner=self.owner, language=english)

        subtitles = self.content.get_subtitles()

        self.assertEqual(len(subtitles), 1)
        self.assertEqual(subtitles[0]["srclang"], "en")

    def test_srclang_is_the_three_letter_code_with_no_iso_639_1_code(self):
        asl = LanguageFactory(bcp47="ase")
        SubtitleFactory(resource=self.resource, owner=self.owner, language=asl)

        subtitles = self.content.get_subtitles()

        self.assertEqual(subtitles[0]["srclang"], "ase")


class CreateFromResourceFormTitleTests(TestCase):
    def test_title_is_prefilled_from_the_chosen_resource(self):
        owner = UserFactory(admin=True)
        playlist = PlaylistFactory(owner=owner)
        self.client.force_login(owner)

        for disambiguator, expected in (("", "Hamlet"), ("1996", "Hamlet (1996)")):
            with self.subTest(disambiguator=disambiguator):
                resource = ResourceFactory(
                    name="Hamlet", name_disambiguator=disambiguator
                )
                response = self.client.post(
                    reverse(
                        "render_create_from_resource_form",
                        args=[playlist.pk, resource.pk],
                    )
                )

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, f'value="{expected}"')


class UpdateContentSettingsPatchTests(TestCase):
    """Overlay settings PATCH requests change only the supplied content fields."""

    toggle_fields = (
        "published",
        "allow_definitions",
        "allow_captions",
        "allow_fast_playback",
        "clips_only",
    )

    def setUp(self):
        self.owner = UserFactory(instructor=True)
        playlist = PlaylistFactory(owner=self.owner)
        resource_file = ResourceFileFactory()
        subtitle = SubtitleFactory(resource=resource_file.resource, owner=self.owner)
        self.content = ContentFactory(
            playlist=playlist,
            resource_file=resource_file,
            title="Original title",
            description="Original saved description",
            default_subtitle_track=subtitle,
            **{field: False for field in self.toggle_fields},
        )
        self.client.force_login(self.owner)
        self.url = reverse("update_content", args=[self.content.pk])
        self.original_values = Content.objects.filter(pk=self.content.pk).values().get()

    def _patch_content(self, fields):
        return self.client.patch(
            self.url,
            data=json.dumps(fields),
            content_type="application/json",
        )

    def _assert_only_supplied_fields_changed(self, **fields):
        expected = {**self.original_values, **fields}
        actual = Content.objects.filter(pk=self.content.pk).values().get()
        # A successful PATCH also advances updated_at; all other fields must
        # retain their persisted values unless explicitly supplied.
        expected.pop("updated_at")
        actual.pop("updated_at")
        self.assertEqual(actual, expected)

    def _assert_rejected_patch(self, response, status=400):
        self.assertEqual(response.status_code, status)
        self.assertEqual(
            response.json(),
            {"saved_description": self.original_values["description"]},
        )
        self.assertEqual(
            Content.objects.filter(pk=self.content.pk).values().get(),
            self.original_values,
        )

    def test_patch_updates_published_status(self):
        for published in (True, False):
            with self.subTest(published=published):
                response = self._patch_content({"published": published})

                self.assertEqual(response.status_code, 204)
                self.assertEqual(response.content, b"")
                self._assert_only_supplied_fields_changed(published=published)

    def test_patch_updates_each_overlay_toggle_without_changing_other_fields(self):
        for field in self.toggle_fields[1:]:
            for enabled in (True, False):
                with self.subTest(field=field, enabled=enabled):
                    response = self._patch_content({field: enabled})

                    self.assertEqual(response.status_code, 204)
                    self.assertEqual(response.content, b"")
                    self._assert_only_supplied_fields_changed(**{field: enabled})

    def test_patch_updates_description_without_changing_other_fields(self):
        for description in ("Updated café description\nSecond line", "  ", ""):
            with self.subTest(description=description):
                response = self._patch_content({"description": description})

                self.assertEqual(response.status_code, 204)
                self.assertEqual(response.content, b"")
                self._assert_only_supplied_fields_changed(description=description)

    def test_patch_saves_only_supplied_fields_and_updated_at(self):
        fields = {"description": "Updated description", "allow_captions": True}
        with unittest.mock.patch.object(
            Content, "save", autospec=True, side_effect=Content.save
        ) as save:
            response = self._patch_content(fields)

        self.assertEqual(response.status_code, 204)
        save.assert_called_once()
        self.assertEqual(save.call_args.args[0].pk, self.content.pk)
        self.assertCountEqual(
            save.call_args.kwargs["update_fields"], [*fields, "updated_at"]
        )
        self._assert_only_supplied_fields_changed(**fields)

    def test_patch_rejects_invalid_toggle_values_without_saving(self):
        for field in self.toggle_fields:
            for value in (None, 0, 1, "false", [], {}):
                with self.subTest(field=field, value=value):
                    response = self._patch_content(
                        {"description": "Must not be saved", field: value}
                    )
                    self._assert_rejected_patch(response)

    def test_patch_rejects_non_string_descriptions_without_saving(self):
        for description in (None, False, 0, [], {}):
            with self.subTest(description=description):
                response = self._patch_content(
                    {"published": True, "description": description}
                )
                self._assert_rejected_patch(response)

    def test_patch_rejects_unknown_and_legacy_post_fields_without_saving(self):
        for field, value in (
            ("unknown_setting", True),
            ("title", "Must not be saved"),
            ("default_subtitle_track_id", None),
        ):
            with self.subTest(field=field):
                response = self._patch_content(
                    {"description": "Must not be saved", field: value}
                )
                self._assert_rejected_patch(response)

    def test_patch_rejects_invalid_json_and_empty_or_non_object_payloads(self):
        for body in ("", "{", b"\xff", "{}", "null", "[]", '"text"', "true", "1"):
            with self.subTest(body=body):
                response = self.client.patch(
                    self.url, data=body, content_type="application/json"
                )
                self._assert_rejected_patch(response)

    def test_patch_rolls_back_failed_save_and_returns_saved_description(self):
        original_save = Content.save

        def save_then_fail(content, *args, **kwargs):
            original_save(content, *args, **kwargs)
            raise RuntimeError("Settings save failed")

        with unittest.mock.patch.object(
            Content, "save", autospec=True, side_effect=save_then_fail
        ):
            response = self._patch_content(
                {"description": "Must be rolled back", "published": True}
            )

        self._assert_rejected_patch(response, status=500)


class UpdateContentDefaultSubtitleTrackTests(TestCase):
    """The legacy full-settings POST still supports the default subtitle track."""

    def setUp(self):
        self.owner = UserFactory(instructor=True)
        self.resource = ResourceFactory()
        self.resource_file = ResourceFileFactory(resource=self.resource)
        self.playlist = PlaylistFactory(owner=self.owner)
        self.content = ContentFactory(
            playlist=self.playlist,
            resource_file=self.resource_file,
        )
        self.subtitle = SubtitleFactory(resource=self.resource, owner=self.owner)
        self.client.force_login(self.owner)

    def _post_update_content(self, **field_overrides):
        content = self.content
        payload = {
            "title": self.content.title,
            "description": self.content.description,
            "allow_definitions": self.content.allow_definitions,
            "allow_captions": self.content.allow_captions,
            "allow_fast_playback": self.content.allow_fast_playback,
            "clips_only": self.content.clips_only,
            "published": self.content.published,
        }
        payload.update(field_overrides)
        return self.client.post(
            reverse("update_content", args=[content.pk]),
            data=json.dumps(payload),
            content_type="application/json",
        )

    def test_post_saves_default_subtitle_track_and_legacy_settings(self):
        fields = {
            "title": "Legacy title",
            "description": "Legacy description",
            "allow_definitions": not self.content.allow_definitions,
            "allow_captions": not self.content.allow_captions,
            "allow_fast_playback": not self.content.allow_fast_playback,
            "clips_only": not self.content.clips_only,
            "published": not self.content.published,
        }
        response = self._post_update_content(
            default_subtitle_track_id=self.subtitle.pk, **fields
        )

        self.assertEqual(response.status_code, 200)
        content = Content.objects.get(pk=self.content.pk)
        self.assertEqual(content.default_subtitle_track_id, self.subtitle.pk)
        for field, value in fields.items():
            with self.subTest(field=field):
                self.assertEqual(getattr(content, field), value)

    def test_omitting_default_subtitle_track_id_leaves_default_unset(self):
        response = self._post_update_content()
        self.assertEqual(response.status_code, 200)
        content = Content.objects.get(pk=self.content.pk)
        self.assertIsNone(content.default_subtitle_track_id)

    def test_sending_empty_default_subtitle_track_id_clears_existing_default(self):
        self.content.default_subtitle_track = self.subtitle
        self.content.save()

        response = self._post_update_content(default_subtitle_track_id="")

        self.assertEqual(response.status_code, 200)
        content = Content.objects.get(pk=self.content.pk)
        self.assertIsNone(content.default_subtitle_track_id)

    def test_subtitle_from_a_different_resource_is_not_saved_as_default(self):
        other_resource = ResourceFactory()
        subtitle_from_other_resource = SubtitleFactory(
            resource=other_resource, owner=self.owner
        )

        response = self._post_update_content(
            default_subtitle_track_id=subtitle_from_other_resource.pk
        )

        self.assertEqual(response.status_code, 200)
        content = Content.objects.get(pk=self.content.pk)
        self.assertIsNone(content.default_subtitle_track_id)


class UpdateSubtitleCuesSentIndexTests(TestCase):
    """update-cues sorts the cues it is sent; each rendered cue names its position in the request
    so the editor can keep focus on the cue the user was in."""

    def setUp(self):
        import time

        self.owner = UserFactory(instructor=True)
        self.subtitle = SubtitleFactory(resource=ResourceFactory(), owner=self.owner)
        self.client.force_login(self.owner)
        session = self.client.session
        session["oidc_id_token_expiration"] = time.time() + 3600
        session.save()

    def _cue(self, payload, start, end):
        return {"type": "CUE", "payload": payload, "start_time": start, "end_time": end}

    def test_rendered_cues_carry_their_index_in_the_request(self):
        response = self.client.post(
            reverse("update_subtitle_content", args=[self.subtitle.pk]),
            data=json.dumps(
                {
                    "cues": [
                        self._cue("later", "00:00:05.000", "00:00:06.000"),
                        self._cue("earlier", "00:00:01.000", "00:00:02.000"),
                        self._cue("same start", "00:00:01.000", "00:00:03.000"),
                    ],
                    "seconds_nudge": 0,
                    "nudge_excluded_cues": [],
                }
            ),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200, response.content[:200])
        html = response.content.decode()
        sent_indexes = re.findall(r'data-sent-index="(\d+)"', html)
        # Sorted by start time, stably: "earlier" (1), "same start" (2), then "later" (0).
        self.assertEqual(sent_indexes, ["1", "2", "0"])

    def test_editable_subtitles_have_no_sent_index(self):
        response = self.client.get(
            reverse("get_editable_subtitles", args=[self.subtitle.pk])
        )

        self.assertEqual(response.status_code, 200, response.content[:200])
        self.assertNotIn("data-sent-index", response.content.decode())

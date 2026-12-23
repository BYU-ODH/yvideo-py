"""Takes the user guide's screenshots from the running app, using made-up demo data.

To replace screenshots after a UI change:

1. Find the image's name in the guide template, such as `tools/blur-area`, then find the test
   below that shoots it. Names built from a tool, such as `tools/skip-add`, come from
   `test_adding_each_tool`.
2. Run that test, or leave out `-k` to retake every screenshot. This needs Google Chrome, because
   Playwright's default headless browser does not draw blurs correctly:

       uv run pytest tests/e2e/capture_user_guide.py --browser-channel chrome -k test_blur

3. Look over the changed images in core/static/img/user_guide/shots before committing them.

To add a screenshot, call `shoot` with a new name in one of the tests, then include
core/user_guide/partials/screenshot.html with that name as `image`.

Pytest only collects this file when it is named, so CI does not run it.
"""

from pathlib import Path

from django.conf import settings
from django.core.files.base import ContentFile
from django.test import Client
import pytest

from core.factories import BlankAnnotationFactory
from core.factories import BlurAnchorPointFactory
from core.factories import BlurAnnotationFactory
from core.factories import ClipFactory
from core.factories import CommentAnnotationFactory
from core.factories import MuteAnnotationFactory
from core.models import Overlay
from core.models import PauseAnnotation
from core.models import Playlist
from core.models import PlaylistUserAccess
from core.models import SkipAnnotation
from core.models import Track
from core.models import User
from tests.e2e.conftest import _EDITOR_READY
from tests.e2e.conftest import VIDEO_SELECTOR
from tests.e2e.conftest import _drain_requests

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]

SHOTS_DIR = Path(settings.BASE_DIR) / "core/static/img/user_guide/shots"

# Shots wider than this are shrunk to fit the page, so they stay sharp at normal resolution.
FULL_RESOLUTION_MAX_WIDTH = 700

FLUSH = (0, 0, 0, 0)

# Outlines each box, and puts a numbered badge on it when `badges` has a label for it.
ADD_MARKS = """([boxes, badges, badgeSize, badgesAbove]) => boxes.forEach((box, index) => {
    const mark = document.createElement("div");
    mark.className = "guide-mark";
    mark.popover = "manual";
    mark.style.cssText = `position: fixed; inset: auto; margin: 0; padding: 0; overflow: visible;
        left: ${box.x - 4}px; top: ${box.y - 4}px; width: ${box.width + 8}px;
        height: ${box.height + 8}px; box-sizing: border-box; background: none;
        border: 3px solid #e4572e; border-radius: 6px; pointer-events: none;`;
    if (badges[index]) {
        const badge = document.createElement("span");
        badge.textContent = badges[index];
        const place = badgesAbove
            ? `top: ${-badgeSize - 6}px; translate: -50% 0;`
            : "top: 50%; translate: -50% -50%;";
        badge.style.cssText = `position: absolute; left: 50%; ${place} padding: 0 ${badgeSize / 5}px;
            min-width: ${badgeSize}px; height: ${badgeSize}px; border-radius: ${badgeSize}px;
            box-sizing: border-box; background: #c63f18; color: white; text-align: center;
            white-space: nowrap; font: 700 ${badgeSize * 0.6}px/${badgeSize}px sans-serif;`;
        mark.append(badge);
    }
    document.body.append(mark);
    mark.showPopover();
})"""

CAPTIONS = """WEBVTT

00:00:00.000 --> 00:00:03.000
Seagulls gather at sunset.

00:00:03.500 --> 00:00:07.000
Watch how each bird follows its neighbors.

00:00:08.000 --> 00:00:11.500
No single bird leads the flock.
"""


class Camera:
    def __init__(self, page):
        self.page = page

    def box(self, selector):
        return self.page.locator(selector).locator("visible=true").first.bounding_box()

    def shoot(
        self,
        name,
        *selectors,
        mark=(),
        extend=(12, 12, 12, 12),
        badges=(),
        badge_size=26,
        badges_above=False,
    ):
        """Photograph the smallest area that covers every selector, outlining the `mark` ones.

        `extend` adds (left, top, right, bottom) pixels around that area.
        """
        self.page.wait_for_timeout(350)
        boxes = [self.box(selector) for selector in selectors]
        left, top, right, bottom = extend
        viewport = self.page.viewport_size
        x = max(min(box["x"] for box in boxes) - left, 0)
        y = max(min(box["y"] for box in boxes) - top, 0)
        x_end = max(box["x"] + box["width"] for box in boxes) + right
        y_end = max(box["y"] + box["height"] for box in boxes) + bottom
        width = min(x_end, viewport["width"]) - x
        height = min(y_end, viewport["height"]) - y
        marks = [mark] if isinstance(mark, str) else mark
        self.page.evaluate(
            ADD_MARKS,
            [[self.box(m) for m in marks], list(badges), badge_size, badges_above],
        )
        path = SHOTS_DIR / f"{name}.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        self.page.screenshot(
            path=path,
            type="jpeg",
            quality=85,
            clip={"x": x, "y": y, "width": width, "height": height},
            scale="css" if width > FULL_RESOLUTION_MAX_WIDTH else "device",
        )
        self.page.evaluate(
            "document.querySelectorAll('.guide-mark').forEach((mark) => mark.remove())"
        )


@pytest.fixture
def instructor(seeded_demo_data):
    return User.objects.get(netid="profada")


@pytest.fixture
def camera(browser, live_server, instructor):
    client = Client()
    client.force_login(instructor, backend="django.contrib.auth.backends.ModelBackend")
    context = browser.new_context(
        base_url=live_server.url,
        viewport={"width": 1440, "height": 900},
        device_scale_factor=2,
    )
    context.add_cookies(
        [
            {
                "name": settings.SESSION_COOKIE_NAME,
                "value": client.cookies[settings.SESSION_COOKIE_NAME].value,
                "url": live_server.url,
            }
        ]
    )
    context.set_default_timeout(10_000)
    page = context.new_page()
    yield Camera(page)
    _drain_requests(page, set())
    page.goto("about:blank")
    context.close()


@pytest.fixture
def playlist(instructor):
    playlist = Playlist.objects.get(name="Birds of a Feather")
    PlaylistUserAccess.objects.filter(playlist=playlist, user=instructor).delete()
    return playlist


@pytest.fixture
def lesson(playlist):
    """The birds video with an overlay holding one item of each tool on two tracks."""
    content = playlist.contents.get(title="Birds Overview")
    content.description = "Watch before Tuesday’s discussion of flocking."
    overlay = Overlay.objects.create(
        name="Birds lesson", resource=content.resource, owner=playlist.owner
    )
    first = Track.objects.create(overlay=overlay, name="Track 1", stack_position=0)
    second = Track.objects.create(overlay=overlay, name="Track 2", stack_position=1)
    blur = BlurAnnotationFactory(
        track=first, name="Blur 1", start_time=1, end_time=7, description=""
    )
    for time, x, y in ((1, 12, 30), (4, 34, 24), (7, 58, 40)):
        BlurAnchorPointFactory(
            blur_annotation=blur, time=time, x=x, y=y, width=24, height=26
        )
    CommentAnnotationFactory(
        track=first,
        name="Comment 1",
        start_time=9,
        end_time=14,
        description="",
        text="How does the flock stay together?",
        x=30,
        y=20,
        width=40,
        font_size_in_rem=2,
        font_color="ffffff",
    )
    SkipAnnotation.objects.create(
        track=first, name="Skip 1", start_time=16, end_time=19, description=""
    )
    MuteAnnotationFactory(
        track=second, name="Mute 1", start_time=0.5, end_time=2.5, description=""
    )
    ClipFactory(track=second, name="Clip 1", start_time=8, end_time=13, description="")
    PauseAnnotation.objects.create(
        track=second, name="Pause 1", start_time=15, description=""
    )
    BlankAnnotationFactory(
        track=second, name="Blank 1", start_time=3, end_time=5, description=""
    )
    content.overlay = overlay
    content.save()
    content.default_subtitle_track.subtitles_file.save(
        "captions.vtt", ContentFile(CAPTIONS.encode())
    )
    return content


@pytest.fixture
def editor(camera, lesson):
    open_editor(camera.page, f"/video-editor/{lesson.pk}/")
    return camera


def open_editor(page, url):
    page.goto(url)
    page.wait_for_function(_EDITOR_READY, arg=VIDEO_SELECTOR)
    page.wait_for_timeout(1000)


def seek(page, seconds):
    page.evaluate(
        "([video, time]) => { document.querySelector(video).currentTime = time; }",
        [VIDEO_SELECTOR, seconds],
    )
    page.wait_for_timeout(600)


def select_item(page, tool, seconds):
    page.locator(f".{tool}-type-track-item .track-item-label").click()
    page.locator(
        f"#existing-item-form[data-annotation-type='{tool}'] #annotation-update-form"
    ).wait_for()
    seek(page, seconds)


def drag(page, box, right, down):
    """Drag from the middle of a box, leaving the mouse button pressed."""
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + right, y + down, steps=8)


def open_overlay_menu(page):
    page.locator("#overlay-menu-button").click()
    page.locator("#open-overlay-options-modal").wait_for()


def test_playlist_pages(camera, playlist):
    page = camera.page
    page.goto("/playlists/")
    create = "#add-new-playlist-button"
    second_card = ".playlist-card >> nth=1"
    camera.shoot("playlists/my-playlists", create, second_card, extend=(20, 75, 20, 12))
    camera.shoot("playlists/create-button", create, mark=create, extend=(20, 75, 80, 8))
    camera.shoot("playlists/select-playlist", ".playlist-card", mark=".playlist-card")
    page.locator(create).click()
    page.locator("#new-playlist-name-input").fill("Bird Behavior")
    camera.shoot("playlists/name-field", "#add-new-playlist-dialog", extend=FLUSH)

    page.goto(f"/playlists/{playlist.pk}/")
    title = ("#playlist-name-wrapper h3", "#playlist-name-wrapper button")
    camera.shoot("playlists/title", *title, mark=title[1], extend=(20, 45, 60, 4))
    camera.shoot(
        "playlists/archive-button",
        "#playlist-settings",
        mark="label[for='id_archived']",
    )
    camera.shoot(
        "playlists/published",
        *title,
        "#playlist-settings",
        mark="label[for='id_published']",
        extend=(20, 45, 20, 8),
    )
    buttons = ("#add-new-video-button", "#playlist-settings-thumbnail")
    camera.shoot("playlists/add-video-button", *buttons, mark=buttons[0])
    camera.shoot("playlists/thumbnail-button", *buttons, mark=buttons[1])
    page.locator("#playlist-settings-thumbnail").click()
    page.locator("#thumbnail-editor-form").wait_for()
    camera.shoot("playlists/thumbnail-editor", "dialog[open]", extend=FLUSH)
    page.keyboard.press("Escape")
    page.locator("#add-new-video-button").click()
    page.set_viewport_size({"width": 1000, "height": 900})
    camera.shoot("playlists/add-video", "dialog[open]", extend=FLUSH)


def test_publishing_pages(camera, playlist):
    page = camera.page
    page.goto(f"/playlists/{playlist.pk}/")
    details = ".playlist-settings-card"
    camera.shoot("playlists/publishing-details", details)
    camera.shoot(
        "playlists/semester",
        ".playlist-settings-card-header",
        "#assigned-courses",
        mark="#playlist-semester-picker",
    )
    camera.shoot(
        "playlists/remove-course",
        ".semester-course",
        mark=".assigned-course-delete",
        extend=(4, 45, 4, 60),
    )
    camera.shoot(
        "playlists/publish-video",
        ".playlist-item-tile",
        mark=".playlist-item-tile .setting-toggle",
    )
    page.locator("#assign-student-search").press_sequentially("ivy")
    page.locator("#assigned-students .assignment-search-result").first.wait_for()
    camera.shoot(
        "playlists/add-student",
        "#assigned-students",
        "#assigned-students .assignment-search-result",
    )
    page.locator("#assign-student-search").fill("")
    page.locator("#assign-collaborator-search").press_sequentially("ben")
    page.locator("#assigned-collaborators .assignment-search-result").first.wait_for()
    page.locator("#assigned-collaborators").scroll_into_view_if_needed()
    camera.shoot(
        "playlists/add-collaborator",
        "#assigned-collaborators",
        "#assigned-collaborators .assignment-search-result",
    )
    page.locator("#assign-collaborator-search").fill("")
    camera.shoot(
        "playlists/remove-collaborator",
        "#assigned-collaborators",
        mark="#assigned-collaborators .assigned-member-delete",
    )
    page.locator("#assigned-courses .playlist-assignment-button").click()
    for field, value in (
        ("dept", "ENGL"),
        ("catalog_number", "101"),
        ("sections", "001, 003"),
    ):
        page.locator(f"#assign-courses-form [name={field}]").fill(value)
    camera.shoot("playlists/add-course", "dialog[open]", extend=FLUSH)


def test_video_details_page(camera, lesson):
    page = camera.page
    page.goto(f"/playlists/{lesson.playlist_id}/")
    camera.shoot(
        "edit-video/video-in-playlist",
        ".playlist-item-tile",
        mark=".playlist-item-tile .playlist-thumbnail-link",
    )
    page.goto(f"/content/{lesson.pk}/display-settings/")
    page.wait_for_function(
        "(video) => document.querySelector(video)?.duration > 0", arg=VIDEO_SELECTOR
    )
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    title = "#content-name-wrapper h3"
    edit, preview = (f"#content-actions a >> nth={n}" for n in (0, 1))
    camera.shoot("edit-video/edit-content-button", title, edit, preview, mark=edit)
    camera.shoot(
        "playlists/video-settings",
        "#content-description",
        "#content-default-subtitle-track",
        "#clips-only",
        extend=(20, 75, 20, 15),
    )
    camera.shoot(
        "tools/clips-only",
        "label[for='content-allow-fast-playback-setting']",
        "#content-allow-fast-playback-setting",
        "#clips-only",
        mark="#clips-only",
        extend=(20, 15, 60, 15),
    )
    page.set_viewport_size({"width": 800, "height": 900})
    page.locator("#content-actions").scroll_into_view_if_needed()
    camera.shoot("playlists/video-details", title, "#content-actions")
    page.set_viewport_size({"width": 1440, "height": 900})
    page.locator("#content-settings-thumbnail").click()
    page.locator("#thumbnail-tab-frame").click()
    page.wait_for_timeout(1000)
    camera.shoot("playlists/video-thumbnail-editor", "dialog[open]", extend=FLUSH)


def test_editor_panels(editor):
    page = editor.page
    select_item(page, "comment", 10)
    timeline, item = "#timeline-wrapper", ".comment-type-track-item"
    editor.shoot(
        "edit-video/editor",
        "#editor-container",
        extend=FLUSH,
        mark=(
            "#editor-annotation-panel",
            "#video-section",
            ".detail-form-section",
            timeline,
        ),
        badges=("1, 2", "3", "4", "5"),
        badge_size=72,
    )
    editor.shoot("edit-video/tool-panel", "#editor-annotation-panel", extend=FLUSH)
    editor.shoot("edit-video/preview-window", "#video-section", extend=FLUSH)
    editor.shoot("edit-video/properties-panel", ".detail-form-section", extend=FLUSH)
    editor.shoot(
        "edit-video/scrub-head",
        "#editor-scrubber",
        extend=(300, 6, 300, 0),
    )
    names = [f".track-row >> nth={n} >> .timeline-row-left" for n in (0, 1)]
    names.append("#timeline-new-track-wrapper")
    editor.shoot("edit-video/tracks", *names, mark=names, extend=(0, 45, 400, 0))
    editor.shoot("edit-video/selected-item", item, mark=item, extend=(140, 40, 140, 45))
    editor.shoot(
        "edit-video/item-handles",
        item,
        mark=(f"{item} .resize-handle-left", f"{item} .resize-handle-right"),
        extend=(140, 40, 140, 45),
    )
    editor.shoot(
        "edit-video/show-subtitle-editor", "#annotation-panel-switch", extend=(15,) * 4
    )
    editor.shoot(
        "edit-video/zoom",
        "#zoom-in-button",
        mark="#zoom-in-button",
        extend=(400, 120, 10, 5),
    )


def test_whole_timeline(editor):
    page = editor.page
    page.set_viewport_size({"width": 1000, "height": 900})
    open_editor(page, page.url)
    editor.shoot("edit-video/timeline", "#timeline-wrapper", extend=FLUSH)
    page.locator("#zoom-in-button").click()
    page.wait_for_timeout(500)
    editor.shoot(
        "edit-video/scroll-bar",
        "#timeline-wrapper",
        extend=FLUSH,
        mark="#timeline-scroll-slider",
    )


def test_editor_drag_to_track(editor):
    drag(editor.page, editor.box(".skip-type-track-item .track-item-content"), 130, 34)
    editor.shoot(
        "edit-video/drag-to-track",
        ".skip-type-track-item",
        ".pause-type-track-item",
        extend=(80, 40, 80, 20),
    )
    editor.page.mouse.up()


def test_properties_panel(editor):
    page = editor.page
    page.locator("#mute-annotation-type-header .annotation-type-header-text").click()
    editor.shoot(
        "edit-video/tool-items",
        "#mute-annotation-type-wrapper",
        mark="#mute-annotation-type-header-arrow",
    )
    editor.shoot(
        "edit-video/delete-item",
        "#mute-annotation-type-wrapper",
        mark=".mute-list-item-wrapper .annotation-item-delete",
    )
    select_item(page, "mute", 1)
    page.locator("#description").fill("Mute the background music.")
    page.locator("#annotation_name").click()
    page.wait_for_timeout(1500)
    header = ".item-form-header"
    for name, mark in (
        ("tool-name", ".item-form-header h3"),
        ("undo-redo", ".undo-redo-toolbar"),
        ("delete", "#annotation-form-delete-button"),
    ):
        editor.shoot(f"edit-video/{name}", header, ".form-group", mark=mark)
    editor.shoot("edit-video/item-name", header, ".form-group", mark="#annotation_name")
    editor.shoot(
        "edit-video/item-times",
        header,
        "#end_time",
        mark=("#start_time", "#end_time"),
    )
    editor.shoot(
        "edit-video/item-description", header, "#description", mark="#description"
    )


@pytest.mark.parametrize(
    "tool", ["skip", "mute", "blank", "pause", "blur", "comment", "clip"]
)
def test_adding_each_tool(editor, tool):
    page = editor.page
    row = f"#{tool}-annotation-type-header"
    editor.shoot(
        f"tools/{tool}-add",
        row,
        mark=f"{row} .annotation-type-add-button",
        extend=(0, 34, 4, 34),
    )
    start = float(page.locator(f".{tool}-type-track-item").get_attribute("data-start"))
    select_item(page, tool, start + 0.5)
    marks = ["#start_time"] if tool == "pause" else ["#start_time", "#end_time"]
    editor.shoot(
        f"tools/{tool}-times",
        ".item-form-header",
        "#start_time",
        mark=marks,
        extend=(12, 12, 190 if tool == "pause" else 12, 12),
    )
    if tool == "clip":
        editor.shoot(
            "tools/clip-buttons",
            ".item-form-header",
            "#clip-next-last-buttons",
            mark=("#last-clip-button", "#next-clip-button"),
        )


def test_blur(editor):
    page = editor.page
    select_item(page, "blur", 1)
    around = (90, 90, 160, 60)
    editor.shoot("tools/blur-area", ".edit-rig", extend=around)
    points, point = "#blur-anchor-points-table", ".blur-anchor-point-entry"
    close = (12, 0, 12, 8)
    editor.shoot("tools/blur-anchor-points", points, extend=close)
    editor.shoot("tools/blur-first-anchor-point", points, mark=point, extend=close)
    item = ".blur-type-track-item"
    editor.shoot(
        "tools/blur-timeline",
        item,
        mark=(f"{item} .resize-handle-left", f"{item} .resize-handle-right"),
        extend=(50, 40, 50, 45),
    )
    page.locator(point).nth(1).locator("input").nth(1).click()
    editor.shoot(
        "tools/blur-delete-anchor-point",
        points,
        mark=f"{point} >> nth=1 >> button",
        extend=close,
    )
    seek(page, 1)
    drag(page, editor.box(".edit-rig"), 60, -50)
    editor.shoot("tools/blur-move", ".edit-rig", extend=around)
    page.mouse.up()
    page.wait_for_timeout(1000)
    seek(page, 5.5)
    drag(page, editor.box(".edit-rig"), 40, 30)
    page.mouse.up()
    page.wait_for_timeout(1500)
    editor.shoot(
        "tools/blur-later",
        "#blur-anchor-points-table",
        mark=f"{point} >> nth=2",
        extend=(12, 0, 12, 0),
    )


def test_comment(editor):
    page = editor.page
    select_item(page, "comment", 10)
    around = (90, 70, 90, 110)
    editor.shoot("tools/comment-box", ".edit-rig", extend=around)
    editor.shoot("tools/comment-text", ".item-form-header", "#text", mark="#text")
    size, color = "label[for='font-size']", ".color-combobox"
    editor.shoot("tools/comment-size", size, "#font-size", color, mark="#font-size")
    editor.shoot(
        "tools/comment-position",
        "#comment-geometry h4",
        "#comment-geometry-table",
        extend=(12, 12, 12, 0),
    )
    page.locator(".color-combobox-toggle").click()
    editor.shoot("tools/comment-color", size, color, "#font-color-options")
    page.keyboard.press("Escape")
    drag(page, editor.box(".edit-rig"), -50, 70)
    editor.shoot("tools/comment-move", ".edit-rig", extend=around)
    page.mouse.up()


def test_overlay_menu(editor, tmp_path):
    page = editor.page
    editor.shoot(
        "overlays/name",
        "#annotation-panel-header",
        extend=(4, 0, 4, 4),
        mark=("#overlay-edit-button", "#overlay-menu-button"),
    )
    page.locator("#overlay-edit-button").click()
    editor.shoot(
        "overlays/rename",
        "#annotation-panel-header",
        mark="#overlay-title-input",
        extend=(4, 0, 4, 4),
    )
    page.keyboard.press("Escape")
    open_overlay_menu(page)
    menu = ("#annotation-panel-header", "#overlay-settings-menu")
    below_header = (4, 0, 8, 8)
    editor.shoot("overlays/menu", *menu, extend=below_header)
    editor.shoot(
        "overlays/export",
        *menu,
        mark="#overlay-export-open-button",
        extend=below_header,
    )
    editor.shoot(
        "overlays/delete",
        *menu,
        mark="#overlay-settings-menu button >> nth=2",
        extend=below_header,
    )
    page.locator("#open-overlay-options-modal").click()
    editor.shoot("overlays/options", "#overlay-options-modal", extend=FLUSH)
    page.locator("#overlay-view-import").click()
    page.locator("#new-overlay-name").fill("Birds lesson for BIO 205")
    export = tmp_path / "birds-lesson.json"
    export.write_text("{}")
    page.locator("#overlay-import-file-input").set_input_files(export)
    editor.shoot("overlays/import", "#overlay-options-modal", extend=FLUSH)


def test_subtitles(editor):
    page = editor.page
    seek(page, 4)
    page.locator("#annotation-panel-switch").click()
    panel = "#subtitle-editor-panel"
    page.locator("#subtitles-track-selector").select_option(index=1)
    page.locator(".editor-subtitle-cue").first.wait_for()
    editor.shoot("subtitles/panel", panel, extend=FLUSH)
    editor.shoot(
        "subtitles/track",
        "#subtitle-panel-header",
        "#subtitle-editor-panel-track-info",
        mark="#subtitles-track-selector",
    )
    editor.shoot(
        "subtitles/times",
        ".editor-subtitle-cue",
        mark=(".editor-subtitle-cue-start", ".editor-subtitle-cue-end"),
    )
    editor.shoot(
        "subtitles/text",
        ".editor-subtitle-cue",
        mark=".editor-subtitle-cue-content",
    )
    editor.shoot(
        "subtitles/add",
        "#subtitle-editor-panel-track-info",
        "#add-new-subtitle-button",
        ".editor-subtitle-cue",
        mark="#add-new-subtitle-button",
    )
    editor.shoot(
        "subtitles/show-overlay-editor", "#subtitle-panel-switch", extend=(15,) * 4
    )
    page.locator("#subtitle-track-menu-button").click()
    editor.shoot(
        "subtitles/remove",
        "#subtitle-panel-header",
        "#subtitle-track-settings-menu",
        "#subtitles-track-selector",
        mark="#open-remove-subtitle-track-modal",
    )
    page.locator("#open-subtitle-track-options-modal").click()
    editor.shoot("subtitles/options", "#subtitle-track-options-modal", extend=FLUSH)


def test_preview(editor):
    page = editor.page
    seek(page, 7.4)
    editor.shoot(
        "edit-video/control-bar",
        ".video-controls",
        extend=(0, 42, 0, 6),
        mark=(
            ".scrubber",
            ".scrubber-dot",
            ".play-pause-btn",
            ".volume-btn",
            ".play-time",
            ".speed-btn",
            ".clips-btn",
            ".captions-btn",
            ".subtitle-sidebar-btn",
            ".fullscreen-btn",
        ),
        badges="5 4 1 2 3 6 7 8 9 10".split(),
        badges_above=True,
    )
    page.locator(".clips-btn").click()
    editor.shoot(
        "edit-video/clip-menu",
        ".clips-menu",
        ".clips-btn",
        ".fullscreen-btn",
        mark=".clips-btn",
        extend=(120, 30, 5, 10),
    )
    page.locator(".clip-option[data-clip='0']").click()
    page.wait_for_timeout(800)
    editor.shoot("edit-video/clip-selected", ".video-controls", extend=(0, 60, 0, 6))
    page.locator(".subtitle-sidebar-btn").click()
    page.wait_for_timeout(500)
    editor.shoot("edit-video/transcript", ".subtitle-sidebar", extend=(260, 0, 0, -250))

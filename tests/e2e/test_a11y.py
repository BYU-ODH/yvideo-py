"""axe-core sweeps over every template this app can render.

Three things make a template invisible to an accessibility audit, and each one is why a test
below exists rather than just a list of URLs:

* axe skips anything hidden, so a <dialog> that is never opened, a menu that is never
  unrolled and a panel that is never switched to are all audited as if they did not exist.
  Hence the dialog, menu and panel tests: they open the thing first.
* a template only renders the branches its context data reaches. The annotation form is
  seven different forms depending on the annotation type; the editor draws nothing at all
  without an overlay; the clips-only warning needs a content that has no clips. Hence
  `content_with_every_annotation_type` and the deliberately awkward contents built alongside it.
* a rule can only fail against the state that is on screen. The spoofing banner, a selected
  item and a form's error state are each a different set of colours and elements from the
  resting page, so they are visited on purpose. Hover styles are the exception:
  assert_no_violations checks them in every state it is given.

test_every_template_is_audited_or_explained is the guard that keeps this honest: it fails when
a template exists that no test here renders and no exclusion explains.
"""

from contextlib import contextmanager
from pathlib import Path

from playwright.sync_api import Page
from playwright.sync_api import expect
import pytest

from core.models import Content
from core.models import Playlist
from core.models import Resource
from core.models import ResourceIntakeRequest
from core.models import User
from core.user_guide import PAGES as USER_GUIDE_PAGES
from ic.testing import FFMPEG_AVAILABLE
from ic.testing import make_video_item

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
]

# axe-core is pinned in package.json and installed via `npm ci`. Injecting it
# ourselves (rather than via a wrapper package) lets us control the axe-core
# version directly.
AXE_MIN_JS = (
    Path(__file__).resolve().parents[2] / "node_modules" / "axe-core" / "axe.min.js"
)

TEMPLATE_ROOTS = (
    Path(__file__).resolve().parents[2] / "core" / "templates",
    Path(__file__).resolve().parents[2] / "templates",
)

PLAYER_READY = (
    "() => Boolean(window.videoPlayer && "
    "document.querySelector('.annotation-player-container video')?.duration > 0)"
)
# The editor additionally has to have drawn its timeline: an audit that runs before
# renderTickMarksAndLabels would miss every track item on the page.
EDITOR_READY = (
    "() => Boolean(window.videoPlayer && "
    "document.getElementById('tick-marks-container')?.children.length > 0)"
)
# YouTube-backed pages report a duration once the IFrame API is ready, which is also when
# the <iframe> it builds - and the accessible name we give it - exists.
YOUTUBE_READY = (
    "() => { const yt = document.querySelector('youtube-video');"
    " return Boolean(yt && !isNaN(yt.duration) && yt.duration > 0); }"
)

READY_TIMEOUT_MS = 10_000


def _run_axe(page: Page, include=None, exclude=None) -> dict:
    page.add_script_tag(content=AXE_MIN_JS.read_text(encoding="utf-8"))
    context = {"include": [[selector] for selector in include or ["html"]]}
    if exclude:
        context["exclude"] = [[selector] for selector in exclude]
    # A colour that is still fading in is neither the old state's nor the new one's.
    return page.evaluate(
        """async (context) => {
            for (const animation of document.getAnimations()) {
                if (animation instanceof CSSTransition) animation.finish();
            }
            return await axe.run(context);
        }""",
        context,
    )


@contextmanager
def _everything_hovered(page: Page):
    """Apply every :hover style at once, like ticking :hover in the browser's dev tools."""
    devtools = page.context.new_cdp_session(page)
    try:
        devtools.send("DOM.enable")
        devtools.send("CSS.enable")
        root = devtools.send("DOM.getDocument")["root"]["nodeId"]
        elements = devtools.send(
            "DOM.querySelectorAll", {"nodeId": root, "selector": "body *"}
        )["nodeIds"]
        for element in elements:
            devtools.send(
                "CSS.forcePseudoState",
                {"nodeId": element, "forcedPseudoClasses": ["hover"]},
            )
        yield
    finally:
        devtools.detach()


def _format_violations(violations: list[dict], where: str) -> str:
    lines = [f"{len(violations)} accessibility violation(s) found in {where}:"]
    for v in violations:
        targets = ", ".join(t for node in v["nodes"] for t in node["target"])
        lines.append(f"  [{v['impact']}] {v['id']}: {v['help']} ({v['helpUrl']})")
        lines.append(f"    affected: {targets}")
        reasons = {
            check["message"]
            for node in v["nodes"]
            for check in node["any"] + node["all"] + node["none"]
        }
        for reason in sorted(reasons)[:3]:
            lines.append(f"    why: {reason}")
    return "\n".join(lines)


def assert_no_violations(page: Page, where: str, include=None, exclude=None) -> None:
    """Audit what is on screen, first with nothing hovered and then with everything hovered."""
    # After a click the mouse is still over what it clicked, and that element's hover style
    # would hide its selected or open style from the audit.
    page.mouse.move(0, 0)
    violations = _run_axe(page, include=include, exclude=exclude)["violations"]
    assert not violations, _format_violations(violations, where)

    with _everything_hovered(page):
        violations = _run_axe(page, include=include, exclude=exclude)["violations"]
    assert not violations, _format_violations(violations, f"{where} (hovered)")


# ---------------------------------------------------------------------------- fixtures


@pytest.fixture
def content_with_every_annotation_type(seeded_demo_data):
    """One content carrying every annotation type, spread over three tracks.

    The editor's detail form, its panel groups and its timeline items are all per-type
    templates, so each type needs an instance to be audited. Three tracks because a single
    track hides every "is this the first/last track" branch in the track menu.
    """
    from core.factories import BlankAnnotationFactory
    from core.factories import BlurAnchorPointFactory
    from core.factories import BlurAnnotationFactory
    from core.factories import ClipFactory
    from core.factories import CommentAnnotationFactory
    from core.factories import ContentFactory
    from core.factories import MuteAnnotationFactory
    from core.factories import OverlayFactory
    from core.factories import TrackFactory
    from core.models import PauseAnnotation
    from core.models import SkipAnnotation

    playlist = Playlist.objects.get(name="Demo Review Shelf")
    birds = Content.objects.get(title="Birds Overview")

    overlay = OverlayFactory(
        name="A11y Every Annotation Type",
        resource=birds.resource_file.resource,
        owner=playlist.owner,
    )
    first = TrackFactory(overlay=overlay, name="Track 1", stack_position=0)
    second = TrackFactory(overlay=overlay, name="Track 2", stack_position=1)
    third = TrackFactory(overlay=overlay, name="Track 3", stack_position=2)

    ClipFactory(track=first, name="A11y Clip", start_time=1.0, end_time=8.0)
    MuteAnnotationFactory(track=first, name="A11y Mute", start_time=2.0, end_time=4.0)
    SkipAnnotation.objects.create(
        track=first,
        name="A11y Skip",
        start_time=9.0,
        end_time=10.0,
    )
    BlankAnnotationFactory(
        track=second, name="A11y Blank", start_time=3.0, end_time=4.0
    )
    PauseAnnotation.objects.create(
        track=second,
        name="A11y Pause",
        start_time=6.5,
        end_time=6.5,
    )
    CommentAnnotationFactory(
        track=third,
        name="A11y Comment",
        start_time=1.0,
        end_time=9.0,
        text="A comment that is drawn over the video.",
    )
    blur = BlurAnnotationFactory(
        track=third, name="A11y Blur", start_time=2.0, end_time=7.0
    )
    for time, x, y, width, height in (
        (2.0, 10.0, 20.0, 15.0, 12.0),
        (7.0, 50.0, 40.0, 20.0, 9.0),
    ):
        BlurAnchorPointFactory(
            blur_annotation=blur, time=time, x=x, y=y, width=width, height=height
        )

    content = ContentFactory(
        playlist=playlist,
        resource_file=birds.resource_file,
        overlay=overlay,
        title="A11y Everything",
        description="Carries one of every annotation type.",
        published=True,
    )
    content.subtitle_tracks.set(birds.subtitle_tracks.all())
    return content


@pytest.fixture
def awkward_data(seeded_demo_data):
    """The states the demo seed has no reason to contain, keyed for the page sweep.

    Empty and missing things are their own templates - "no videos here", the editor's
    no-overlay path, the clips-only warning that only paints when a content has no
    clips - and none of them render on the seeded happy path.
    """
    from types import SimpleNamespace

    from core.factories import ContentFactory
    from core.factories import PlaylistFactory
    from core.models import Language
    from core.models import ResourceAccessRequest

    playlist = Playlist.objects.get(name="Demo Review Shelf")
    birds = Content.objects.get(title="Birds Overview")

    return SimpleNamespace(
        playlist=playlist,
        birds=birds,
        empty_playlist=PlaylistFactory(
            owner=playlist.owner, name="Empty Shelf", published=False
        ),
        content_without_overlay=ContentFactory(
            playlist=playlist,
            resource_file=birds.resource_file,
            title="A11y No Overlay",
            published=True,
        ),
        clips_only_content_without_clips=ContentFactory(
            playlist=playlist,
            resource_file=birds.resource_file,
            title="A11y Clips Only Without Clips",
            published=True,
            clips_only=True,
        ),
        resource_intake_request=ResourceIntakeRequest.objects.create(
            owner=playlist.owner,
            resource_title="A11y Intake Request",
            audio_language=Language.objects.get(bcp47="en"),
            acknowledged_compliance=True,
            acknowledged_fair_use_limitation=True,
        ),
        resource_access_request=ResourceAccessRequest.objects.create(
            user=playlist.owner,
            resource=birds.resource_file.resource,
            acknowledged_compliance=True,
            acknowledged_fair_use_limitation=True,
        ),
        new_file_request=ResourceAccessRequest.objects.create(
            user=User.objects.get(netid="profada"),
            resource=birds.resource_file.resource,
            needs_new_file=True,
            audio_language=Language.objects.get(bcp47="en"),
            acknowledged_compliance=True,
            acknowledged_fair_use_limitation=True,
        ),
    )


# ------------------------------------------------------------------------- full pages

# Every view that renders a complete document, plus the data shapes that change what it
# draws. Anything not here is an HTMX fragment or a POST/redirect endpoint, and is audited
# through the page that swaps it in. `index` is a redirect to `playlists`.
FULL_PAGE_VIEWS = {
    "about": lambda d, everything: "/about/",
    "whats_new": lambda d, everything: "/whats-new/",
    **{
        f"user_guide:{page.slug or 'index'}": lambda d, everything, slug=page.slug: (
            f"/user-guide/{slug}/" if slug else "/user-guide/"
        )
        for page in USER_GUIDE_PAGES
    },
    "playlists": lambda d, everything: "/playlists/",
    "playlist_info": lambda d, everything: f"/playlists/{d.playlist.id}/",
    "playlist_info_with_no_videos": lambda d, everything: (
        f"/playlists/{d.empty_playlist.id}/"
    ),
    "content_info": lambda d, everything: f"/content/{d.birds.id}/display-settings/",
    "content_info_warning_about_clips_only": lambda d, everything: (
        f"/content/{d.clips_only_content_without_clips.id}/display-settings/"
    ),
    "player": lambda d, everything: f"/player/{d.birds.id}/",
    "player_with_every_annotation_type": lambda d, everything: (
        f"/player/{everything.pk}/"
    ),
    "player_showing_nothing_because_clips_only": lambda d, everything: (
        f"/player/{d.clips_only_content_without_clips.id}/"
    ),
    "video_editor": lambda d, everything: f"/video-editor/{everything.pk}/",
    "video_editor_without_an_overlay": lambda d, everything: (
        f"/video-editor/{d.content_without_overlay.pk}/"
    ),
    "invalid_login": lambda d, everything: "/invalid-login",
    "logged_out": lambda d, everything: "/logged-out/",
    "request_resource": lambda d, everything: "/resource-intake-request/?q=Grid",
    "resource_access_requests": lambda d, everything: "/resource-access-requests/",
    "process_resource_access_request": lambda d, everything: (
        f"/resource-access-requests/{d.new_file_request.pk}/process/"
    ),
    "approve_resource_intake_request": lambda d, everything: (
        f"/resource-intake-requests/{d.resource_intake_request.pk}/approve/"
    ),
}

# Pages whose content is drawn by JS after load: auditing them any earlier audits an
# empty <video> and a timeline with no items on it.
READY_CONDITIONS = {
    "player": PLAYER_READY,
    "player_with_every_annotation_type": PLAYER_READY,
    "video_editor": EDITOR_READY,
}


@pytest.mark.parametrize("view_name", sorted(FULL_PAGE_VIEWS))
def test_full_page_view_has_no_a11y_violations(
    view_name: str,
    logged_in_page: Page,
    live_server,
    awkward_data,
    content_with_every_annotation_type,
):
    page = logged_in_page
    path = FULL_PAGE_VIEWS[view_name](awkward_data, content_with_every_annotation_type)

    response = page.goto(f"{live_server.url}{path}")
    assert response is not None and response.ok, f"{view_name} did not load"
    ready = READY_CONDITIONS.get(view_name)
    if ready:
        page.wait_for_function(ready, timeout=READY_TIMEOUT_MS)

    assert_no_violations(page, view_name)


def test_the_youtube_editor_has_no_a11y_violations(
    fake_youtube, live_server, youtube_content, page: Page
):
    """The editor as YouTube-backed content draws it: warning banner, no subtitle editor.

    A different page from the file-backed editor above rather than a variation of it - the
    banner renders nowhere else, and the subtitle panel and its switch button are absent.
    """
    content = youtube_content("A11y - YouTube Editor")

    page.goto(f"{live_server.url}/login/dev/quick/")
    page.goto(f"{live_server.url}/video-editor/{content.pk}/")
    page.wait_for_selector("#youtube-editor-warning-banner")
    # The <iframe> is the API's, not ours, and only exists once the player is ready - audit
    # any earlier and the frame that needs an accessible name is not on the page yet.
    page.wait_for_function(YOUTUBE_READY, timeout=READY_TIMEOUT_MS)

    assert_no_violations(page, "youtube video editor")


def test_the_youtube_player_has_no_a11y_violations(
    fake_youtube, live_server, youtube_content, page: Page
):
    """The player with a <youtube-video> element in place of the <video>."""
    content = youtube_content("A11y - YouTube Player")

    page.goto(f"{live_server.url}/login/dev/quick/")
    page.goto(f"{live_server.url}/player/{content.pk}/")
    page.wait_for_function(YOUTUBE_READY, timeout=READY_TIMEOUT_MS)

    assert_no_violations(page, "youtube player")


# ------------------------------------------------------------------------ page states


@pytest.mark.parametrize("level", ["debug", "info", "success", "warning", "error"])
def test_message_levels_have_no_color_contrast_violations(
    logged_in_page: Page, live_server, level
):
    page = logged_in_page
    page.goto(f"{live_server.url}/about/")
    page.evaluate(
        """async (level) => {
            const { displayUserMessage } = await import('/static/js/utils.js');
            await displayUserMessage(level, `A ${level} message`);
        }""",
        level,
    )
    message = page.locator(f"#django-messages-container .django-message.{level}")
    message.wait_for(state="visible")

    assert_no_violations(
        page, f"the {level} message", include=["#django-messages-container"]
    )


def test_the_playlists_page_states_have_no_a11y_violations(
    logged_in_page: Page, live_server, awkward_data
):
    """The banner, the sidebar and the dialogs, none of which start on screen.

    The what's-new banner ships `hidden` and is unhidden only for a viewer who has not
    dismissed it, so clearing localStorage is what makes it auditable at all.
    """
    page = logged_in_page
    page.goto(f"{live_server.url}/playlists/")
    page.evaluate("() => localStorage.clear()")
    page.reload()

    page.wait_for_selector("#whats-new-banner:not([hidden])")
    assert_no_violations(page, "playlists with the what's-new banner")

    page.locator(".sidebar-toggle").click()
    page.wait_for_selector(".sidebar.show")
    assert_no_violations(page, "playlists with the sidebar open")

    page.locator(".sidebar [commandfor='help-and-feedback-dialog']").click()
    page.wait_for_selector("#help-and-feedback-dialog", state="visible")
    assert_no_violations(page, "the help-and-feedback dialog", include=["dialog[open]"])
    page.keyboard.press("Escape")

    page.locator(".sidebar [commandfor='log-out-dialog']").click()
    page.wait_for_selector("#log-out-dialog", state="visible")
    assert_no_violations(page, "the log-out dialog", include=["dialog[open]"])
    page.keyboard.press("Escape")
    page.locator("#sidebar-close").click()

    page.locator("[commandfor='add-new-playlist-dialog'][command='show-modal']").click()
    page.wait_for_selector("#new-playlist-form", state="visible")
    assert_no_violations(page, "the add-playlist dialog", include=["dialog[open]"])


def test_the_playlist_page_dialogs_have_no_a11y_violations(
    logged_in_page: Page, live_server, awkward_data
):
    """The delete confirmation and the student/collaborator assignment searches."""
    page = logged_in_page
    page.goto(f"{live_server.url}/playlists/{awkward_data.playlist.id}/")

    page.locator("#playlist-settings-delete").click()
    page.wait_for_selector("#playlist-confirm-delete", state="visible")
    assert_no_violations(page, "the delete-playlist dialog", include=["dialog[open]"])
    page.keyboard.press("Escape")

    students = page.locator("#assigned-students")
    students.locator("input[name='search']").fill("prof")
    expect(students.locator("[data-member-user-id]").first).to_be_visible()
    assert_no_violations(
        page, "the student search results", include=["#assigned-students"]
    )

    collaborators = page.locator("#assigned-collaborators")
    collaborators.locator("input[name='search']").fill("prof")
    expect(collaborators.locator("[data-member-user-id]").first).to_be_visible()
    assert_no_violations(
        page, "the collaborator search results", include=["#assigned-collaborators"]
    )


def test_the_playlist_course_dialogs_have_no_a11y_violations(
    logged_in_page: Page, live_server, awkward_data
):
    from core.factories import CourseFactory

    course = CourseFactory(yearterm="20265")
    playlist = awkward_data.playlist
    playlist.courses.add(course)
    page = logged_in_page
    page.goto(f"{live_server.url}/playlists/{playlist.pk}/?yearterm={course.yearterm}")
    assert_no_violations(page, "the playlist with an assigned course")

    for dialog_id, trigger, ready_selector in (
        (
            "add-assigned-course-modal",
            "[commandfor='add-assigned-course-modal'][command='show-modal']",
            "form[data-course-assignment-form]",
        ),
        (
            "edit-assigned-course",
            "#assigned-courses .edit-course-button",
            "form[data-course-assignment-form]",
        ),
        (
            "delete-assigned-course-modal",
            "#assigned-courses .assigned-course-delete",
            "#unassign-course-confirm:not([disabled])",
        ),
    ):
        page.locator(trigger).first.click()
        dialog = page.locator(f"#{dialog_id}")
        expect(dialog.locator(ready_selector)).to_be_visible()
        assert_no_violations(page, dialog_id, include=["dialog[open]"])
        dialog.get_by_role("button", name="Close", exact=True).click()
        expect(dialog).to_be_hidden()


def test_the_add_video_modal_chain_has_no_a11y_violations(
    logged_in_page: Page, live_server, awkward_data
):
    """The add-a-video dialogs, which the playlist_info sweep above cannot reach.

    axe skips hidden content, and a <dialog> is hidden until it is opened - so the YouTube
    form and resource forms inside them are invisible to the page-level audit.
    """
    page = logged_in_page
    page.goto(f"{live_server.url}/playlists/{awkward_data.playlist.id}/")

    page.locator("[commandfor='add-video-dialog'][command='show-modal']").click()
    page.wait_for_selector("#add-youtube-video-form", state="visible")
    assert_no_violations(page, "the add-video dialog", include=["dialog[open]"])

    page.locator("#add-from-resource-button").click()
    page.wait_for_selector("#select-resource-dialog", state="visible")
    assert_no_violations(page, "the resource picker", include=["dialog[open]"])

    page.locator("#modal-resource-list .resource-details").first.click()
    page.wait_for_selector("#create-from-resource-form-submit", state="visible")
    assert_no_violations(page, "the new-video details form", include=["dialog[open]"])


def test_the_content_delete_dialog_has_no_a11y_violations(
    logged_in_page: Page, live_server, awkward_data
):
    page = logged_in_page
    page.goto(f"{live_server.url}/content/{awkward_data.birds.id}/display-settings/")

    page.locator("#content-details-delete-button").click()
    page.wait_for_selector("#content-confirm-delete", state="visible")
    assert_no_violations(page, "the delete-content dialog", include=["dialog[open]"])


def test_the_thumbnail_editor_has_no_a11y_violations(
    logged_in_page: Page, live_server, awkward_data
):
    page = logged_in_page
    page.goto(f"{live_server.url}/content/{awkward_data.birds.id}/display-settings/")

    page.get_by_role("button", name="Change thumbnail").click()
    page.wait_for_selector("#thumbnail-editor-form", state="visible")
    assert_no_violations(page, "the thumbnail editor", include=["dialog[open]"])


def test_the_clips_only_info_popover_has_no_a11y_violations(
    logged_in_page: Page, live_server, awkward_data
):
    page = logged_in_page
    page.goto(f"{live_server.url}/content/{awkward_data.birds.id}/display-settings/")

    page.locator("#clips-only-info-button").click()
    page.wait_for_selector("#clips-only-info", state="visible")
    assert_no_violations(
        page, "the clips-only info popover", include=["#clips-only-form-group"]
    )


def test_the_resource_request_form_has_no_a11y_violations_when_it_rejects_a_submission(
    logged_in_page: Page, live_server, awkward_data
):
    """The invalid state, where fields grow an error class and messages appear.

    Error text and the styles that mark a field invalid exist nowhere on the resting page,
    and a field marked invalid only by colour is exactly the kind of thing axe catches.
    """
    page = logged_in_page
    page.goto(f"{live_server.url}/resource-intake-request/?q=Grid")

    page.locator("#resource-intake-details > summary").click()
    page.locator("#resource-intake-form button[type=submit]").click()
    page.wait_for_selector("#resource-intake-form .resource-intake-field-error")

    assert_no_violations(page, "the rejected resource request form")


def test_the_library_matches_have_no_a11y_violations(logged_in_page: Page, live_server):
    Resource.objects.filter(name="Grid").update(imdb_id="tt7654321")
    page = logged_in_page
    page.goto(f"{live_server.url}/resource-intake-request/?q=No such film")
    form = page.locator("#resource-intake-form")
    form.get_by_label("Resource Title").fill("Grid")
    form.get_by_label("IMDb Link").fill("https://www.imdb.com/title/tt7654321/")
    form.get_by_label("IMDb Link").press("Tab")
    expect(form.get_by_role("table")).to_have_count(2)

    assert_no_violations(page, "the library matches", include=["#resource-intake-form"])


def test_the_title_disambiguator_info_popover_has_no_a11y_violations(
    logged_in_page: Page, live_server, awkward_data
):
    page = logged_in_page
    page.goto(f"{live_server.url}/resource-intake-request/?q=Grid")

    page.locator("#resource-intake-details > summary").click()
    page.get_by_role("button", name="About title disambiguator").click()
    expect(page.locator("#title-disambiguator-info")).to_be_visible()

    assert_no_violations(
        page, "the title disambiguator info popover", include=["#resource-intake-form"]
    )


# ---------------------------------------------------------------------- player states


def test_the_player_controls_and_menus_have_no_a11y_violations(
    logged_in_page: Page, live_server, content_with_every_annotation_type
):
    """The control bar's three pop-up menus and the subtitle sidebar.

    All four are built by AnnotationPlayer.js and kept `display: none` until opened, so a
    plain page audit sees the buttons and none of what they open.
    """
    page = logged_in_page
    page.goto(f"{live_server.url}/player/{content_with_every_annotation_type.pk}/")
    page.wait_for_function(PLAYER_READY, timeout=READY_TIMEOUT_MS)

    page.locator(".speed-btn").click()
    assert_no_violations(page, "the playback speed menu")
    page.keyboard.press("Escape")

    page.locator(".clips-btn").click()
    assert_no_violations(page, "the clips menu")

    page.locator(".captions-btn").click()
    assert_no_violations(page, "the captions menu")

    # the test after this requires a caption track to be loaded
    page.locator(".available-track").first.click()

    page.locator(".subtitle-sidebar-btn").click()
    assert_no_violations(page, "the subtitle sidebar")

    page.locator(".subtitle-cue-seek").nth(1).click()
    page.wait_for_selector(".subtitle-cue.active")
    # Seeking starts playback, which would soon move past the cue.
    page.evaluate("() => window.videoPlayer.videoElem.pause()")
    assert_no_violations(page, "the subtitle sidebar with a current cue")


def test_the_clips_only_notice_has_no_a11y_violations(
    logged_in_page: Page, live_server, awkward_data
):
    """The notice drawn over the video when it is limited to clips but has none.

    It does not exist until the viewer presses play, so no page-level sweep can reach it.
    """
    page = logged_in_page

    page.goto(
        f"{live_server.url}/player/{awkward_data.clips_only_content_without_clips.id}/"
    )
    page.wait_for_function(PLAYER_READY, timeout=READY_TIMEOUT_MS)
    page.evaluate("() => window.videoPlayer.videoElem.play()")
    page.wait_for_function(
        "() => window.videoPlayer.messageIsShowing", timeout=READY_TIMEOUT_MS
    )
    assert_no_violations(page, "the player refusing to show a clips-only video")


def test_the_unplayable_video_notices_have_no_a11y_violations(
    fake_youtube, live_server, youtube_content, page: Page
):
    """The two failure notices for a video that will not play.

    Both are built in JS and appear only after the player reports an error, so no page-level
    sweep can reach them: the player swaps the frame for a link out, and the editor prepends
    a banner explaining why it never started.
    """
    from tests.e2e.fake_youtube import ERROR_VIDEO_ID

    player_content = youtube_content("A11y - Unplayable Player", ERROR_VIDEO_ID)
    editor_content = youtube_content("A11y - Unplayable Editor", ERROR_VIDEO_ID)

    page.goto(f"{live_server.url}/login/dev/quick/")

    page.goto(f"{live_server.url}/player/{player_content.pk}/")
    page.wait_for_selector(".youtube-video-error")
    assert_no_violations(page, "the player's unplayable video notice")

    page.goto(f"{live_server.url}/video-editor/{editor_content.pk}/")
    page.wait_for_selector("#editor-video-error-banner")
    assert_no_violations(page, "the editor's unplayable video banner")


def _spoof_as_ada(page):
    page.locator("#spoof-user-input").fill("Ada")
    page.wait_for_selector("#spoof-user-select option")
    value = page.locator("#spoof-user-select option").first.get_attribute("value")
    page.select_option("#spoof-user-select", value)
    page.locator("#spoof-user-submit").click()
    page.wait_for_selector("#spoof-warning")


def test_a_read_only_overlay_has_no_a11y_violations(
    logged_in_page: Page, live_server, read_only_overlay_content
):
    """The editor for someone who may edit the video but not the annotations on it.

    The overlay picker renders `disabled` here, and every control in the editor is intercepted
    by the offer to make your own copy - a dialog built in JS that exists in no template and
    appears on no other page.
    """
    page = logged_in_page
    page.goto(f"{live_server.url}/playlists/")

    # Spoofing is the only way to be a non-superuser here: an admin can edit any overlay, so
    # the read-only branch never renders for the account the other tests use.
    _spoof_as_ada(page)

    page.goto(f"{live_server.url}/video-editor/{read_only_overlay_content.pk}/")
    page.wait_for_function(EDITOR_READY, timeout=READY_TIMEOUT_MS)
    assert_no_violations(page, "the editor with a read-only overlay")

    page.locator("#timeline-new-track-button").click()
    page.wait_for_selector("#overlay-copy-prompt", state="visible")
    assert_no_violations(
        page, "the offer to copy someone else's overlay", include=["dialog[open]"]
    )


def test_the_player_has_no_a11y_violations_while_annotations_are_on_screen(
    logged_in_page: Page, live_server, content_with_every_annotation_type
):
    """A comment box and a blur drawn over the video.

    Both are appended to the annotation box while their annotation is active and removed
    when it is not, so they only exist at the right playhead position.
    """
    page = logged_in_page
    page.goto(f"{live_server.url}/player/{content_with_every_annotation_type.pk}/")
    page.wait_for_function(PLAYER_READY, timeout=READY_TIMEOUT_MS)

    page.evaluate("() => { window.videoPlayer.videoElem.currentTime = 3; }")
    page.wait_for_selector("#annotation-box [id^=comment-text-box]")
    page.wait_for_selector("#annotation-box .blur-position")

    assert_no_violations(page, "the player with a comment and a blur on screen")


# ---------------------------------------------------------------------- editor states

ANNOTATION_TYPES = ["blank", "blur", "clip", "comment", "mute", "pause", "skip"]


@pytest.mark.parametrize("annotation_type", ANNOTATION_TYPES)
def test_the_annotation_form_has_no_a11y_violations(
    annotation_type: str,
    logged_in_page: Page,
    live_server,
    content_with_every_annotation_type,
):
    """annotation_form.html is seven forms in one template, and each is only reachable by
    selecting an annotation of that type: pause has no end time, comment has the text and
    geometry fields, blur carries the whole points table."""
    page = logged_in_page
    page.goto(
        f"{live_server.url}/video-editor/{content_with_every_annotation_type.pk}/"
    )
    page.wait_for_function(EDITOR_READY, timeout=READY_TIMEOUT_MS)

    page.locator(
        f'.track-item[data-annotation-type="{annotation_type}"] .track-item-content'
    ).first.click()
    page.wait_for_selector(
        f'#existing-item-form[data-annotation-type="{annotation_type}"]'
    )

    assert_no_violations(page, f"the {annotation_type} form", include=["#detail-form"])


def test_the_blur_editing_ui_has_no_a11y_violations(page: Page, open_editor):
    """The blur anchor points panel and the editable video frame, with a blur selected.

    Worth its own test even though the blur form is audited above, because a blur is placed
    by dragging, and dragging is the one interaction a keyboard user cannot perform: the
    rig's arrow keys, the focusable timeline dots and the panel's numeric fields are the
    whole of their access to the feature.
    """
    from core.models import BlurAnnotation

    open_editor()

    blur = BlurAnnotation.objects.get(name="Bird Flight Path")
    item = page.locator(
        f'.track-item[data-annotation-type="blur"][data-annotation-id="{blur.pk}"]'
    )
    item.locator(".track-item-content").click()
    page.wait_for_selector("#blur-edit-rig", state="attached")

    # Select a row, because a point's delete button is `display: none` until its row is the
    # active one - and axe skips hidden elements, so without this the buttons are never
    # audited at all.
    page.locator("#blur-anchor-points-wrapper .blur-anchor-point-entry").nth(1).click()
    page.wait_for_selector(
        ".active-blur-anchor-point-entry .blur-anchor-point-delete-button"
    )

    assert_no_violations(
        page,
        "the blur editing UI",
        include=["#blur-anchor-points-wrapper", "#annotation-box"],
    )


def test_the_save_status_has_no_a11y_violations(page: Page, open_editor):
    """The autosave line under the overlay title, in each state, and its help dialog.

    The line is empty until something is saved, and its failed state and help button only
    exist after a save is refused, so neither is reached by the panel audits above.
    """
    from core.models import MuteAnnotation

    content = open_editor()
    mute = MuteAnnotation.objects.filter(
        track__overlay=content.overlay, active=True
    ).first()
    page.locator(f"#mute-{mute.pk} .track-item-content").click()
    status = page.locator("#annotation-save-status")

    page.locator("#annotation_name").fill("Saved name")
    page.locator("#description").click()
    expect(status).to_contain_text("Changes saved")
    assert_no_violations(page, "the saved status", include=["#annotation-save-status"])

    page.route("**/annotations/mute/*/update/", lambda route: route.fulfill(status=500))
    page.locator("#annotation_name").fill("Refused name")
    page.locator("#description").click()
    expect(status).to_contain_text("Save failed")
    assert_no_violations(page, "the failed status", include=["#annotation-save-status"])

    status.locator(".save-status-help").click()
    expect(page.locator("#save-failed-help-modal")).to_be_visible()
    assert_no_violations(
        page, "the save failed help dialog", include=["#save-failed-help-modal"]
    )


def test_the_editor_overlay_dialogs_have_no_a11y_violations(
    logged_in_page: Page, live_server, content_with_every_annotation_type
):
    """The overlay menu and every dialog it opens, including all four option views.

    The options modal shows one pane at a time, so each has to be opened in turn.
    """
    page = logged_in_page
    page.goto(
        f"{live_server.url}/video-editor/{content_with_every_annotation_type.pk}/"
    )
    page.wait_for_function(EDITOR_READY, timeout=READY_TIMEOUT_MS)

    page.locator("#overlay-menu-button").click()
    page.wait_for_selector("#overlay-settings-menu", state="visible")
    assert_no_violations(page, "the overlay menu", include=["#annotation-panel-header"])

    # Clicked through JS rather than Playwright: the menu that holds these buttons overlaps
    # the button that opened it, so a real click lands on the wrong element.
    page.evaluate("() => document.getElementById('overlay-export-open-button').click()")
    assert_no_violations(page, "the export dialog", include=["dialog[open]"])
    page.keyboard.press("Escape")

    page.evaluate("() => document.getElementById('open-overlay-options-modal').click()")
    page.wait_for_selector("#overlay-options-modal .chooser-options", state="visible")
    assert_no_violations(page, "the overlay options dialog", include=["dialog[open]"])

    for button_id, description in (
        ("#overlay-view-existing", "use an existing overlay"),
        ("#overlay-view-copy", "copy from an overlay"),
        ("#overlay-view-import", "import from a file"),
        ("#overlay-view-create", "create a new overlay"),
    ):
        page.locator(button_id).click()
        page.wait_for_selector(
            "#overlay-options-modal .chooser-pane:not(.hidden)", state="visible"
        )
        assert_no_violations(page, f"the {description} view", include=["dialog[open]"])
        page.locator(
            "#overlay-options-modal .chooser-pane:not(.hidden) .chooser-back"
        ).click()

    page.locator("#overlay-info-open-button").click()
    page.wait_for_selector("#overlay-info-modal", state="visible")
    assert_no_violations(
        page, "the overlay info dialog", include=["#overlay-info-modal"]
    )


def test_the_editor_tools_info_dialog_has_no_a11y_violations(
    logged_in_page: Page, live_server, content_with_every_annotation_type
):
    page = logged_in_page
    page.goto(
        f"{live_server.url}/video-editor/{content_with_every_annotation_type.pk}/"
    )
    page.wait_for_function(EDITOR_READY, timeout=READY_TIMEOUT_MS)

    page.locator("#tools-info-open-button").click()
    page.wait_for_selector("#tools-info-modal", state="visible")
    assert_no_violations(page, "the tools info dialog", include=["dialog[open]"])


def test_the_editor_timeline_controls_have_no_a11y_violations(
    logged_in_page: Page, live_server, content_with_every_annotation_type
):
    """The new-track dialog, a track's options menu, and its rename field.

    The track menu is `display: none` until opened and the rename field is hidden until the
    menu's Rename is chosen, so both are invisible to the page sweep. Three tracks exist, so
    the menu renders its Move up / Move down / Delete branches too.
    """
    page = logged_in_page
    page.goto(
        f"{live_server.url}/video-editor/{content_with_every_annotation_type.pk}/"
    )
    page.wait_for_function(EDITOR_READY, timeout=READY_TIMEOUT_MS)

    page.locator("#timeline-new-track-button").click()
    page.wait_for_selector("#new-track-form", state="visible")
    assert_no_violations(page, "the new track dialog", include=["dialog[open]"])
    page.keyboard.press("Escape")

    # The middle row of three, so the menu renders every branch at once: the first stack
    # position hides Move up and Delete, and the last hides Move down.
    track_row = page.locator(".track-row").nth(1)
    track_row.locator(".open-multi-option-menu").click()
    assert_no_violations(page, "a track's options menu", include=[".track-row"])

    track_row.locator(".track-menu-rename").click()
    page.wait_for_selector(".track-rename-input:visible")
    assert_no_violations(page, "a track's rename field", include=[".track-row"])


def test_the_editor_panel_items_have_no_a11y_violations(
    logged_in_page: Page, live_server, content_with_every_annotation_type
):
    """Panel items before and after they are selected.

    Hovering or selecting an item blends its annotation type's colour into the dark panel, so
    the white label sits on a colour that exists in no other state.
    """
    page = logged_in_page
    page.goto(
        f"{live_server.url}/video-editor/{content_with_every_annotation_type.pk}/"
    )
    page.wait_for_function(EDITOR_READY, timeout=READY_TIMEOUT_MS)

    # Every type in turn: the blend differs per colour, so one passing says nothing about
    # the rest.
    for annotation_type in ANNOTATION_TYPES:
        page.locator(f"#{annotation_type}-annotation-type-header").click()
        panel_item = page.locator(
            f"#{annotation_type}-annotation-items-list .panel-item"
        ).first
        expect(panel_item).to_be_visible()
        assert_no_violations(
            page,
            f"an unselected {annotation_type} panel item",
            include=["#editor-annotation-panel"],
        )

        panel_item.click()
        page.wait_for_selector(f".{annotation_type}-list-item-wrapper-selected")
        assert_no_violations(
            page,
            f"a selected {annotation_type} panel item",
            include=["#editor-annotation-panel"],
        )


def test_the_subtitle_editor_panel_has_no_a11y_violations(
    logged_in_page: Page, live_server, awkward_data
):
    """The subtitle half of the editor: the panel, its settings dialog, and loaded cues.

    The panel starts hidden behind the annotation panel, and its cue list is empty until a
    track is chosen - so neither the cue rows nor their delete buttons exist before that.
    """
    page = logged_in_page
    page.goto(f"{live_server.url}/video-editor/{awkward_data.birds.pk}/")
    page.wait_for_function(EDITOR_READY, timeout=READY_TIMEOUT_MS)

    page.locator("#annotation-panel-switch").click()
    assert_no_violations(
        page, "the empty subtitle panel", include=["#subtitle-editor-panel"]
    )

    page.locator("#subtitle-track-menu-button").click()
    page.wait_for_selector("#subtitle-track-settings-menu", state="visible")
    assert_no_violations(
        page,
        "visible subtitle multi option menu",
        include=["#subtitle-track-settings-menu"],
    )

    page.locator("#open-subtitle-track-options-modal").click()
    chooser = page.locator("#subtitle-track-options-modal")
    expect(chooser.locator(".chooser-options")).to_be_visible()
    assert_no_violations(page, "the subtitle options dialog", include=["dialog[open]"])
    for button_id in chooser.locator("[data-chooser-pane]:enabled").evaluate_all(
        "buttons => buttons.map(button => button.id)"
    ):
        chooser.locator(f"#{button_id}").click()
        open_pane = chooser.locator(".chooser-pane:not(.hidden)")
        expect(open_pane).to_be_visible()
        assert_no_violations(page, f"the {button_id} pane", include=["dialog[open]"])
        open_pane.locator(".chooser-back").click()
    page.keyboard.press("Escape")

    track_value = page.locator(
        "#subtitles-track-selector option.subtitles-track-option"
    ).first.get_attribute("value")
    page.select_option("#subtitles-track-selector", track_value)
    page.wait_for_selector(".editor-subtitle-cue")
    assert_no_violations(
        page, "the subtitle cue editor", include=["#subtitle-editor-panel"]
    )

    page.locator(".editor-subtitle-cue").first.evaluate(
        "cue => { window.videoPlayer.videoElem.currentTime = Number(cue.dataset.startTime) + 0.1; }"
    )
    page.wait_for_selector(".editor-subtitle-cue-active")
    assert_no_violations(
        page, "the current subtitle cue", include=["#subtitle-editor-panel"]
    )

    page.locator("#subtitle-track-menu-button").click()
    page.locator("#open-remove-subtitle-track-modal").click()
    page.wait_for_selector("#remove-subtitle-track", state="visible")
    assert_no_violations(
        page, "the remove subtitle track dialog", include=["#remove-subtitle-track"]
    )


def test_find_replace_interface_has_no_a11y_violations(
    page: Page, open_editor, demo_content
):
    """Audit the visible controls, without keyboard-disclosure or live-region checks."""
    from core.factories import SubtitleFactory

    subtitle_track = SubtitleFactory(
        resource=demo_content.resource,
        owner=demo_content.playlist.owner,
    )
    demo_content.subtitle_tracks.add(subtitle_track)
    open_editor()
    page.locator("#annotation-panel-switch").click()
    page.select_option("#subtitles-track-selector", str(subtitle_track.pk))
    expect(page.locator(".editor-subtitle-cue-content")).to_have_value("Demo subtitle")
    page.locator("#cue-far-header").click()
    expect(page.locator("#cue-far-content")).to_be_visible()
    expect(page.get_by_role("textbox", name="Search word", exact=True)).to_be_visible()
    expect(page.get_by_role("textbox", name="Replace word", exact=True)).to_be_visible()
    replace = page.get_by_role("button", name="Replace all", exact=True)
    expect(replace).to_be_disabled()
    assert_no_violations(
        page, "expanded subtitle find/replace", include=["#cue-far-wrapper"]
    )

    page.get_by_role("textbox", name="Search word", exact=True).fill("Demo")
    expect(page.locator("#cue-find-match-count")).to_have_text("1 match")
    expect(replace).to_be_enabled()
    assert_no_violations(
        page, "subtitle find/replace with matches", include=["#cue-far-wrapper"]
    )


def test_the_request_access_modal_has_no_a11y_violations(
    logged_in_page: Page, live_server
):
    """Admins can already access every resource, so "Request access" only shows for an
    instructor without access - here, Ada searching for Ben's resource."""
    page = logged_in_page
    page.goto(f"{live_server.url}/playlists/")
    _spoof_as_ada(page)

    page.goto(f"{live_server.url}/resource-intake-request/?q=Grid")
    page.get_by_role("button", name="Request access").first.click()
    modal = page.locator("#request-access-modal")
    confirm = modal.get_by_role("button", name="Request access")

    assert_no_violations(
        page, "request access modal before agreeing", include=["#request-access-modal"]
    )

    flagged = modal.locator(".resource-intake-field-error")
    confirm.click()
    expect(flagged).to_have_count(3)
    assert_no_violations(
        page, "request access modal with errors", include=["#request-access-modal"]
    )

    for checkbox in modal.locator("input[type=checkbox]").all():
        checkbox.check()
    modal.get_by_role("combobox", name="Audio Language").select_option(index=1)
    expect(flagged).to_have_count(0)
    assert_no_violations(
        page, "request access modal after agreeing", include=["#request-access-modal"]
    )

    confirm.click()
    expect(page.get_by_text("Your request for a new file")).to_be_visible()


def test_the_deny_request_modal_has_no_a11y_violations(
    logged_in_page: Page, live_server, awkward_data
):
    page = logged_in_page
    page.goto(f"{live_server.url}/resource-access-requests/")
    page.get_by_role("button", name="Deny", exact=False).first.click()
    modal = page.locator("#deny-request-modal")

    expect(
        modal.get_by_text("the instructor will see exactly what you write")
    ).to_be_visible()
    expect(modal.get_by_role("button", name="Deny")).to_be_enabled()
    modal.get_by_label("Reason").fill("No proof of ownership")
    assert_no_violations(page, "deny request modal", include=["#deny-request-modal"])

    modal.get_by_role("button", name="Deny").click()
    expect(page.get_by_text("Denied ")).to_be_visible()


# -------------------------------------------------------------------------- spoofing


def test_the_spoofing_states_have_no_a11y_violations(
    logged_in_page: Page, live_server, awkward_data
):
    """The user search, its results, and every page drawn while spoofing.

    Two templates render only here - the results <option> list, which arrives over HTMX, and
    the warning banner, which replaces the search form for the whole session. Spoofing a
    student also gives the only view of the assigned-courses accordion, which an
    instructor's own playlists page never shows.
    """
    page = logged_in_page
    page.goto(f"{live_server.url}/playlists/")

    page.locator("#spoof-user-input").fill("Student")
    page.wait_for_selector("#spoof-user-select option")
    assert_no_violations(page, "the spoof user search results", include=[".spoof-form"])

    value = page.locator("#spoof-user-select option").first.get_attribute("value")
    page.select_option("#spoof-user-select", value)
    page.locator("#spoof-user-submit").click()
    page.wait_for_selector("#spoof-warning")
    assert_no_violations(page, "the playlists page while spoofing a student")

    page.locator(".playlists-list-content a").first.click()
    page.wait_for_selector("#playlist-video-list")
    assert_no_violations(page, "a playlist as a student sees it")


# ----------------------------------------------------------------------- django admin

# Our own admin templates: the branding and spoof bar every admin page inherits from
# base_site.html, the add-user form, the change form we extend, and the file widget
# that shows a stored file's name.
ADMIN_PAGES = {
    "admin_index": lambda d: "/admin/",
    "admin_add_user": lambda d: "/admin/core/user/add/",
    "admin_resource_file": lambda d: (
        f"/admin/core/resourcefile/{d.birds.resource_file.pk}/change/"
    ),
}

# Django's own admin furniture, which these pages inherit and this project does not write:
# the breadcrumb trail's link styling, the inline formset tables' blank header cells, and
# the split date/time widgets' unlabelled inputs. Auditing them would report Django's bugs
# as ours and could never go green; everything else on these pages is still audited.
DJANGO_ADMIN_CHROME = [
    ".breadcrumbs",
    ".inline-group",
    ".form-row.field-last_login",
    ".form-row.field-date_joined",
]


@pytest.mark.parametrize("page_name", sorted(ADMIN_PAGES))
def test_admin_page_has_no_a11y_violations(
    page_name: str, logged_in_page: Page, live_server, awkward_data
):
    page = logged_in_page
    response = page.goto(f"{live_server.url}{ADMIN_PAGES[page_name](awkward_data)}")
    assert response is not None and response.ok, f"{page_name} did not load"

    assert_no_violations(page, page_name, exclude=DJANGO_ADMIN_CHROME)


# ------------------------------------------------------------------- coverage guard

# All templates in UNAUDITED_TEMPLATES will not be rendered directly by the tests above.
# Unreachable/unused templates may be listed here also, but such templates should only
# be deleted by a person after careful consideration, not an agent. All templates in this
# list should be provided in the following format: "template path": "reason for exclusion"
# e.g. "core/partials/unaudited.html": "Never seen in UI"
UNAUDITED_TEMPLATES = {
    "core/partials/modals/delete_assigned_member.html": (
        "the audited Demo Review Shelf has no direct assignments to open this dialog"
    ),
    "core/partials/action_link.html": "Used as a component of other templates: will be audited automatically as other pages are audited so there is no need to explicitly audit this one.",
    "core/partials/setting_toggle.html": "Used as a component of other templates so it is already audited when used by them",
    "core/partials/no_playlists_text.html": "unreferenced by any view or template",
    "core/partials/editable_thumbnail.html": "unreferenced by any view or template",
    "core/partials/vtt_cues.html": (
        "unreferenced: the subtitle editor renders partials/subtitle_cues.html"
    ),
    "core/partials/search_wrapper.html": "Used as a component, it is already tested",
    "core/logout_failed.html": (
        "only shown in reply to a logout POST; same layout as the audited logged_out.html"
    ),
}


def test_every_template_is_audited_or_explained():
    """Fails when a template exists that nothing above renders and nothing here excuses.

    The point of this file is that axe sees every template, and the way that quietly stops
    being true is a new template that no test happens to reach. This does not prove a
    template was rendered - it forces whoever adds one to say which test covers it, or to
    write down why none can.
    """
    on_disk = {
        str(path.relative_to(root)).replace("\\", "/")
        for root in TEMPLATE_ROOTS
        for path in root.rglob("*.html")
    }
    accounted_for = AUDITED_TEMPLATES | set(UNAUDITED_TEMPLATES)

    unaccounted = on_disk - accounted_for
    assert not unaccounted, (
        "these templates are audited by no test in this file and explained by no entry in "
        "UNAUDITED_TEMPLATES:\n  " + "\n  ".join(sorted(unaccounted))
    )

    stale = accounted_for - on_disk
    assert not stale, (
        "these templates no longer exist, so their entry here is stale:\n  "
        + "\n  ".join(sorted(stale))
    )


# Which test above renders each template. Kept beside the tests rather than derived from
# them because there is no way to ask a rendered page which templates it came from.
AUDITED_TEMPLATES = {
    # every page
    "core/base.html",
    "core/noncsrf_base.html",
    "core/partials/breadcrumbs.html",
    "core/partials/header.html",
    "core/partials/spoof_form.html",
    "core/partials/spoof_warning.html",
    "core/partials/spoof_user_options_for_select.html",
    # full page sweep
    "core/about.html",
    "core/content_info.html",
    "core/invalid_login.html",
    "core/logged_out.html",
    "core/player.html",
    "core/playlist_info.html",
    "core/playlists.html",
    "core/video_editor.html",
    "core/whats_new.html",
    "core/partials/content_settings_form.html",
    "core/user_guide/base.html",
    "core/user_guide/partials/add_tool_steps.html",
    "core/user_guide/partials/cards.html",
    "core/user_guide/partials/nav_items.html",
    "core/user_guide/partials/screenshot.html",
    *(page.template for page in USER_GUIDE_PAGES),
    "core/partials/landing_page_playlist.html",
    "core/partials/player-wrapper.html",
    "core/partials/thumbnail.html",
    "core/partials/playlist_settings.html",
    "core/partials/search_wrapper.html",
    "core/partials/member_assignment_list.html",
    "core/partials/course_assignment_list.html",
    "core/partials/intake_conflict.html",
    "core/partials/intake_approval_resource.html",
    "core/partials/file_request_fields.html",
    "core/partials/file_request_details.html",
    "core/partials/resource_files.html",
    "core/partials/resource_intake_request.html",
    "core/partials/legal_compliance_checkboxes.html",
    "core/resource_access_requests.html",
    "core/partials/modals/deny_request.html",
    "core/intake_approval.html",
    "core/partials/intake_approval_form.html",
    "core/partials/modals/request_access.html",
    "core/partials/whats_new_banner.html",
    # message-level color-contrast sweep
    "core/partials/user_message.html",
    # dialogs
    "core/partials/course_assignment.html",
    "core/partials/assign_courses_to_playlist_form.html",
    "core/partials/modals/add_assigned_courses.html",
    "core/partials/modals/edit_assigned_course.html",
    "core/partials/modals/delete_assigned_course.html",
    "core/partials/create_from_resource_form.html",
    "core/partials/modals/add_new_playlist.html",
    "core/partials/modals/add_video.html",
    "core/partials/modals/content_delete.html",
    "core/partials/modals/create_from_resource.html",
    "core/partials/modals/help_and_feedback.html",
    "core/partials/modals/log_out.html",
    "core/partials/modals/playlist_delete.html",
    "core/partials/assign_member_to_playlist_form.html",
    "core/partials/playlist_member_search_results.html",
    "core/partials/modals/chooser/base.html",
    "core/partials/modals/chooser/option.html",
    "core/partials/modals/chooser/pane.html",
    "core/partials/modals/subtitle_track_options/base_modal.html",
    "core/partials/modals/subtitle_track_options/copy_from_track.html",
    "core/partials/modals/subtitle_track_options/create_new.html",
    "core/partials/modals/subtitle_track_options/import_from_file.html",
    "core/partials/modals/subtitle_track_options/use_existing_track.html",
    "core/partials/modals/edit_subtitle_track.html",
    "core/partials/modals/delete_or_transfer.html",
    "core/partials/modals/remove_subtitle_track.html",
    "core/partials/modals/select_resource.html",
    "core/partials/modals/tools_info.html",
    "core/partials/modals/thumbnail_editor.html",
    "core/partials/thumbnail_palette.html",
    "core/partials/resource_details.html",
    "core/partials/resource_list.html",
    "core/partials/modals/user_view_modal.html",
    # editor
    "core/partials/annotation_form.html",
    "core/partials/annotation_list_item.html",
    "core/partials/annotation_panel.html",
    "core/partials/overlay_export_modal.html",
    "core/partials/modals/overlay_options/base_modal.html",
    "core/partials/modals/overlay_info.html",
    "core/partials/modals/overlay_options/copy_from_overlay.html",
    "core/partials/modals/overlay_options/create_new.html",
    "core/partials/modals/overlay_options/import_from_file.html",
    "core/partials/modals/overlay_options/use_existing_overlay.html",
    "core/partials/overlay_selector.html",
    "core/partials/blur_anchor_points.html",
    "core/partials/modals/save_failed_help.html",
    "core/partials/save_status.html",
    "core/partials/item.html",
    "core/partials/item_form_placeholder.html",
    "core/partials/item_undo_redo_buttons.html",
    "core/partials/subtitle_cues.html",
    "core/partials/subtitle_editor_panel.html",
    "core/partials/subtitle_panel_content.html",
    "core/partials/subtitle_track_option_label.html",
    "core/partials/timeline-track-row.html",
    "core/partials/timeline_base.html",
    # django admin
    "admin/base_site.html",
    "admin/core/user/add_form.html",
    "admin/widgets/file_name_input.html",
}


@pytest.mark.parametrize(
    "path",
    [
        "/ic/",
        "/ic/program/{program}/",
        "/ic/manage/",
        "/ic/manage/programs/new/",
        "/ic/manage/programs/{program}/",
        "/ic/manage/resources/",
        "/ic/manage/resources/add/?q=birds",
        "/ic/manage/resources/{resource}/projection-upload/",
    ],
)
@pytest.mark.skipif(not FFMPEG_AVAILABLE, reason="needs ffmpeg to make playable videos")
def test_ic_pages_are_accessible(logged_in_page, live_server, ic_program, path):
    """International Cinema's templates live in ic/templates, outside TEMPLATE_ROOTS."""
    make_video_item(ic_program["program"], "Trailer")
    url = path.format(
        program=ic_program["program"].pk, resource=ic_program["feature"].resource_id
    )
    logged_in_page.goto(f"{live_server.url}{url}")
    assert_no_violations(logged_in_page, url)

import re

from playwright.sync_api import expect
import pytest

from core.models import CommentAnnotation
from core.models import MuteAnnotation

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
]

# Seeded on the birds track at 8.0-15.0s. Clicking its item seeks the video into that range, which
# is what makes the player draw the comment's box.
SEEDED_COMMENT = "Bird Notes 1"


def _select(page, annotation):
    """Open an annotation in the detail form the way a user does - from the timeline."""
    annotation_type = annotation.annotation_type
    page.locator(f"#{annotation_type}-{annotation.id} .track-item-content").click()
    expect(page.locator("#existing-item-form")).to_have_attribute(
        "data-annotation-id", str(annotation.id)
    )
    return annotation


def _active_form_id(page):
    return page.locator("#existing-item-form").get_attribute("data-annotation-id")


def _seek(page, seconds):
    page.evaluate("(t) => window.videoPlayer.setCurrentTime(t)", seconds)
    # `seeking` and not `currentTime` alone: the property reports the requested time as soon as it
    # is assigned, while the seek - and so the `seeked` handler everything here is waiting on - is
    # still in flight.
    page.wait_for_function(
        """(t) => {
            const video = document.querySelector('.annotation-player-container video');
            return !video.seeking && Math.abs(video.currentTime - t) < 0.2;
        }""",
        arg=seconds,
        timeout=5000,
    )
    # One frame for the seeked handler to settle the rig's visibility.
    page.wait_for_timeout(150)


def _commit_name(page, name, previous_id):
    """Type a name and commit it, then wait for the save to advance the form to a new version.

    There is no save button: fields save themselves on `change`, which fires when focus leaves.
    """
    page.locator("#annotation_name").fill(name)
    page.locator("#description").click()
    page.wait_for_function(
        "(previous) => document.querySelector('#existing-item-form')?.dataset.annotationId"
        " !== previous",
        arg=str(previous_id),
    )
    return _active_form_id(page)


def test_edit_undo_redo_and_branching_stay_in_sync(page, open_editor):
    content = open_editor()
    annotation = _select(
        page,
        MuteAnnotation.objects.filter(
            track__overlay=content.overlay, active=True
        ).first(),
    )
    original_id = str(annotation.id)
    original_name = annotation.name

    toolbar = page.locator(".item-form-header .undo-redo-toolbar")
    expect(toolbar).to_be_visible()
    expect(toolbar.locator(".undo-btn img")).to_have_attribute(
        "src", re.compile(r"undo(?:\.[a-z0-9]+)?\.svg$")
    )
    expect(toolbar.locator(".redo-btn img")).to_have_attribute(
        "src", re.compile(r"redo(?:\.[a-z0-9]+)?\.svg$")
    )
    # Document order rather than coordinates: the requirement is that the controls come before the
    # fields they act on, and a bounding box also fails for reasons that have nothing to do with
    # that - a wrapped header, a scrolled panel, a font that renders a pixel taller.
    assert page.evaluate(
        """() => {
            const toolbar = document.querySelector('.item-form-header .undo-redo-toolbar');
            const form = document.getElementById('annotation-update-form');
            return Boolean(toolbar.compareDocumentPosition(form)
                & Node.DOCUMENT_POSITION_FOLLOWING);
        }"""
    ), "the history controls should precede the fields they act on"
    expect(toolbar.locator(".undo-btn")).to_be_disabled()
    expect(toolbar.locator(".redo-btn")).to_be_disabled()

    edited_id = _commit_name(page, "History edit", original_id)

    expect(page.locator(f"#mute-{original_id}")).to_have_count(0)
    expect(page.locator(f"#mute-{edited_id}")).to_be_visible()
    expect(page.locator(f"#mute-panel-item-{edited_id}")).to_contain_text(
        "History edit"
    )
    expect(page.locator(".undo-btn")).to_be_enabled()
    expect(page.locator(".redo-btn")).to_be_disabled()

    page.locator(".undo-btn").click()
    expect(page.locator("#existing-item-form")).to_have_attribute(
        "data-annotation-id", original_id
    )
    expect(page.locator("#annotation_name")).to_have_value(original_name)
    expect(page.locator(f"#mute-{original_id}")).to_be_visible()
    expect(page.locator(".redo-btn")).to_be_enabled()

    page.locator(".redo-btn").click()
    expect(page.locator("#existing-item-form")).to_have_attribute(
        "data-annotation-id", edited_id
    )
    expect(page.locator("#annotation_name")).to_have_value("History edit")

    # Editing after an undo creates a new linear branch and clears redo.
    page.locator(".undo-btn").click()
    expect(page.locator("#existing-item-form")).to_have_attribute(
        "data-annotation-id", original_id
    )
    replacement_id = _commit_name(page, "Replacement edit", original_id)

    assert replacement_id != edited_id
    expect(page.locator("#annotation_name")).to_have_value("Replacement edit")
    expect(page.locator(".redo-btn")).to_be_disabled()


def test_keyboard_shortcut_undoes_the_open_annotation(page, open_editor):
    content = open_editor()
    annotation = _select(
        page,
        MuteAnnotation.objects.filter(
            track__overlay=content.overlay, active=True
        ).first(),
    )
    original_id = str(annotation.id)
    _commit_name(page, "Undone by keyboard", original_id)

    # Off the text fields on purpose: inside one, Ctrl+Z has to stay the browser's own undo.
    page.locator(".item-form-header h3").click()
    page.keyboard.press("Control+z")

    expect(page.locator("#existing-item-form")).to_have_attribute(
        "data-annotation-id", original_id
    )
    expect(page.locator("#annotation_name")).to_have_value(annotation.name)


def test_autosave_does_not_move_the_playhead(page, open_editor):
    """A background save must not double as "go to this annotation".

    Saving re-renders the timeline item and panel item under a new id, so their active styling has
    to be re-applied - but re-applying it by way of the full selection path also seeks the video to
    the annotation's start, throwing away the frame the user is working at. BlurEditor avoids this
    by re-applying the class by hand; the version-response path has to avoid it too.
    """
    content = open_editor()
    annotation = _select(
        page,
        CommentAnnotation.objects.get(
            name=SEEDED_COMMENT,
            track__overlay=content.overlay,
            active=True,
        ),
    )

    # Part-way into the annotation rather than at its start, so a seek back to the start is
    # measurable at all.
    target = float(annotation.start_time) + 3
    page.evaluate("(t) => { document.querySelector('video').currentTime = t; }", target)
    page.wait_for_function(
        "(t) => Math.abs(document.querySelector('video').currentTime - t) < 0.3",
        arg=target,
    )

    _commit_name(page, "Renamed without seeking", str(annotation.id))

    assert page.evaluate(
        "() => document.querySelector('video').currentTime"
    ) == pytest.approx(target, abs=0.5), (
        "the autosave seeked the video away from the frame being edited"
    )


def test_editing_a_comment_field_creates_exactly_one_version(page, open_editor):
    """The comment inputs save on `input` (debounced) and the form saves on `change`.

    Both commit the same edit, so unless they share one save path a single change to one of these
    fields writes two identical versions - and the user has to press undo twice to take back what
    they did once.
    """
    content = open_editor()
    annotation = _select(
        page,
        CommentAnnotation.objects.get(
            name=SEEDED_COMMENT,
            track__overlay=content.overlay,
            active=True,
        ),
    )
    original_id = str(annotation.id)

    def version_count():
        return CommentAnnotation.objects.filter(
            track__overlay=content.overlay, name=annotation.name
        ).count()

    expect(page.locator(f"#comment-text-box-{original_id}")).to_be_visible()
    before = version_count()

    # Typed, then left alone long enough for the 250 ms debounce to commit, and only then blurred.
    # The pause is the point: it separates the two save paths, so the `change` that follows is
    # judged against whatever baseline the debounced save left behind. Blurring immediately
    # instead overlaps the two requests, and the second is then rejected for addressing a
    # superseded id - a different bug, and one that hides this one.
    page.locator("#font-size").fill("2.5")
    page.wait_for_timeout(800)
    page.locator("#description").click()
    page.wait_for_timeout(1200)

    added = version_count() - before
    assert added == 1, f"one edit should add one version, added {added}"

    # And one undo is enough to get back to where they started.
    page.locator(".undo-btn").click()
    expect(page.locator("#existing-item-form")).to_have_attribute(
        "data-annotation-id", original_id
    )


def test_comment_box_is_still_editable_after_a_save_makes_a_new_version(
    page, open_editor
):
    content = open_editor()
    annotation = _select(
        page,
        CommentAnnotation.objects.get(
            name=SEEDED_COMMENT,
            track__overlay=content.overlay,
            active=True,
        ),
    )
    original_id = str(annotation.id)

    expect(page.locator(f"#comment-text-box-{original_id}")).to_be_visible()
    rig = page.locator("#comment-edit-rig")
    expect(rig).to_be_visible()
    expect(rig.locator(".comment-rig-handle")).to_have_count(2)

    new_id = _commit_name(page, "Renamed comment", original_id)

    # The player keys its box by annotation id, so the save leaves the old one to be removed and a
    # bare one built under the new id. The rig is the editor's own element and is keyed by nothing,
    # so it survives that untouched - which is the whole point of it. Before, the controls lived on
    # the player's box and the box the user was looking at silently stopped responding.
    expect(page.locator(f"#comment-text-box-{new_id}")).to_be_visible()
    expect(rig).to_be_visible()
    expect(rig.locator(".comment-rig-handle")).to_have_count(2)


def test_comment_rig_is_hidden_while_the_playhead_is_outside_the_comment(
    page, open_editor
):
    """The rig is an editable outline, so it may only be on screen where the box it edits is.

    The player draws its comment box only within [start, end); a rig that outlived it would offer a
    grip on nothing, and a drag there would write geometry the user could not see.
    """
    content = open_editor()
    _select(
        page,
        CommentAnnotation.objects.get(
            name=SEEDED_COMMENT,
            track__overlay=content.overlay,
            active=True,
        ),
    )
    rig = page.locator("#comment-edit-rig")
    expect(rig).to_be_visible()

    # Seeded at 8.0-15.0, so 2.0 is before it and 20.0 after.
    _seek(page, 2.0)
    expect(rig).to_be_hidden()
    expect(page.locator(".comment-text-box")).to_have_count(0)

    _seek(page, 20.0)
    expect(rig).to_be_hidden()

    # And it comes back, rather than needing the annotation reselected.
    _seek(page, 10.0)
    expect(rig).to_be_visible()
    expect(rig.locator(".comment-rig-handle")).to_have_count(2)


def test_selecting_another_annotation_type_takes_the_comment_rig_away(
    page, open_editor
):
    """Nothing used to remove the controls when focus moved to a different type of annotation.

    They were children of the player's comment box, so they stayed on screen - still dragging and
    saving the comment they were built for, from a form that no longer described it.
    """
    content = open_editor()
    _select(
        page,
        CommentAnnotation.objects.get(
            name=SEEDED_COMMENT,
            track__overlay=content.overlay,
            active=True,
        ),
    )
    expect(page.locator("#comment-edit-rig")).to_be_visible()

    _select(
        page,
        MuteAnnotation.objects.filter(
            track__overlay=content.overlay, active=True
        ).first(),
    )
    expect(page.locator("#comment-edit-rig")).to_have_count(0)


def _drag_grip(page, handle_name, by=None, to=None, measure=False):
    """Drag one of the open comment box's two grips and wait out the save it commits.

    `by` is a pixel offset, `to` a fraction of the video frame. `measure` reports the box while the
    pointer is still down - the editor's own arithmetic, before the server has had its say.

    Pointer-up writes a new version, so the box afterwards is a fresh element under a new id.
    Waiting for the form to advance *and* the grips to come back is what stops the next step from
    addressing a box that is about to be replaced.
    """
    previous_id = _active_form_id(page)
    grip = page.locator(f'#comment-edit-rig [data-handle="{handle_name}"]')
    # The rig is hidden until the player has drawn the box it takes its height from.
    expect(grip).to_be_visible()
    grip = grip.bounding_box()
    start_x = grip["x"] + grip["width"] / 2
    start_y = grip["y"] + grip["height"] / 2
    if to is not None:
        frame = page.locator("#annotation-box").bounding_box()
        end_x = frame["x"] + frame["width"] * to[0]
        end_y = frame["y"] + frame["height"] * to[1]
    else:
        end_x, end_y = start_x + by[0], start_y + by[1]

    page.mouse.move(start_x, start_y)
    page.mouse.down()
    page.mouse.move(end_x, end_y, steps=5)
    dragged = _box_rect(page) if measure else None
    page.mouse.up()

    page.wait_for_function(
        "(previous) => document.querySelector('#existing-item-form')?.dataset.annotationId"
        " !== previous",
        arg=str(previous_id),
    )
    handles = page.locator("#comment-edit-rig .comment-rig-handle")
    expect(handles).to_have_count(2)
    for handle in handles.all():
        expect(handle).to_be_visible()
    return dragged


def _resize_box(page, previous_id):
    """Drag the right edge, which saves a new version on pointer-up."""
    _drag_grip(page, "e", by=(40, 0))
    return _active_form_id(page)


def _box_rect(page):
    """The rig's rect - the editor's own arithmetic, and what a release writes to the form."""
    return page.evaluate(
        """() => {
            const rig = document.querySelector('#comment-edit-rig');
            return {
                left: parseFloat(rig.style.left),
                top: parseFloat(rig.style.top),
                width: parseFloat(rig.style.width),
                height: parseFloat(rig.style.height),
            };
        }"""
    )


def _player_box_height(page):
    """The player's box height as a percentage of the frame, to compare with the rig's."""
    return page.evaluate(
        """() => {
            const frame = document.querySelector('#annotation-box').getBoundingClientRect();
            const box = document.querySelector('.comment-text-box').getBoundingClientRect();
            return box.height / frame.height * 100;
        }"""
    )


def test_comment_box_height_follows_its_text(page, open_editor):
    """The user sets only the width; the height is whatever the wrapped text needs."""
    content = open_editor()
    _select(
        page,
        CommentAnnotation.objects.get(
            name=SEEDED_COMMENT,
            track__overlay=content.overlay,
            active=True,
        ),
    )
    # The rig takes its height from the player's box, so it appears once that box has been drawn.
    expect(page.locator("#comment-edit-rig")).to_be_visible()
    # Dragged to points rather than by offsets, so the widths do not depend on the seeded one.
    _drag_grip(page, "e", to=(0.95, 0.5))
    wide = _box_rect(page)
    assert wide["height"] == pytest.approx(_player_box_height(page), abs=0.5)

    narrow = _drag_grip(page, "e", to=(0.55, 0.5), measure=True)

    assert narrow["width"] < wide["width"] - 2, (wide, narrow)
    assert narrow["left"] == pytest.approx(wide["left"], abs=0.5)
    assert narrow["top"] == pytest.approx(wide["top"], abs=0.5)
    assert narrow["height"] > wide["height"] + 1, (wide, narrow)
    assert _box_rect(page)["height"] == pytest.approx(_player_box_height(page), abs=0.5)


def test_a_comment_with_no_text_can_still_be_dragged(page, open_editor):
    content = open_editor()
    comment = _select(
        page,
        CommentAnnotation.objects.get(
            name=SEEDED_COMMENT,
            track__overlay=content.overlay,
            active=True,
        ),
    )
    page.locator("#text").fill("")
    page.locator("#description").click()
    page.wait_for_function(
        "(previous) => document.querySelector('#existing-item-form')?.dataset.annotationId"
        " !== previous",
        arg=str(comment.id),
    )
    rig = page.locator("#comment-edit-rig")
    expect(rig).to_be_visible()
    body = rig.bounding_box()
    assert body["height"] >= 10

    before = _box_rect(page)
    previous_id = _active_form_id(page)
    page.mouse.move(body["x"] + body["width"] / 2, body["y"] + body["height"] / 2)
    page.mouse.down()
    page.mouse.move(
        body["x"] + body["width"] / 2 - 40, body["y"] + body["height"] / 2, steps=5
    )
    page.mouse.up()
    page.wait_for_function(
        "(previous) => document.querySelector('#existing-item-form')?.dataset.annotationId"
        " !== previous",
        arg=str(previous_id),
    )

    assert _box_rect(page)["left"] < before["left"] - 1


def _open_seeded_comment(page, open_editor):
    content = open_editor()
    _select(
        page,
        CommentAnnotation.objects.get(
            name=SEEDED_COMMENT,
            track__overlay=content.overlay,
            active=True,
        ),
    )
    rig = page.locator("#comment-edit-rig")
    expect(rig).to_be_visible()
    return rig


def _press_on_rig_body(page, rig):
    """Put the pointer down on the middle of the rig, clear of its side grips."""
    body = rig.bounding_box()
    start = (body["x"] + body["width"] / 2, body["y"] + body["height"] / 2)
    page.mouse.move(*start)
    page.mouse.down()
    return start


def test_a_comment_dragged_past_the_edge_keeps_its_grip(page, open_editor):
    rig = _open_seeded_comment(page, open_editor)
    before = _box_rect(page)
    previous_id = _active_form_id(page)
    frame = page.locator("#annotation-box").bounding_box()

    start = _press_on_rig_body(page, rig)
    page.mouse.move(frame["x"] + frame["width"] + 200, start[1], steps=5)
    against_the_edge = _box_rect(page)
    page.mouse.move(*start, steps=5)
    returned = _box_rect(page)
    page.mouse.up()
    page.wait_for_function(
        "(previous) => document.querySelector('#existing-item-form')?.dataset.annotationId"
        " !== previous",
        arg=str(previous_id),
    )

    assert against_the_edge["left"] + against_the_edge["width"] == pytest.approx(
        100, abs=0.5
    )
    assert returned["left"] == pytest.approx(before["left"], abs=0.5)


def test_escape_cancels_a_comment_drag(page, open_editor):
    rig = _open_seeded_comment(page, open_editor)
    before = _box_rect(page)
    previous_id = _active_form_id(page)

    start = _press_on_rig_body(page, rig)
    page.mouse.move(start[0] - 60, start[1] + 30, steps=5)
    assert _box_rect(page)["left"] < before["left"] - 1
    page.keyboard.press("Escape")
    page.mouse.up()
    # Long enough for a save, had the release started one.
    page.wait_for_timeout(500)

    assert _active_form_id(page) == previous_id
    after = _box_rect(page)
    assert after["left"] == pytest.approx(before["left"], abs=0.01)
    assert after["top"] == pytest.approx(before["top"], abs=0.01)


def test_arrow_keys_nudge_a_comment_and_save_once(page, open_editor):
    rig = _open_seeded_comment(page, open_editor)
    previous_id = _active_form_id(page)
    x = float(page.locator("#comment-x").input_value())

    rig.focus()
    for _ in range(3):
        page.keyboard.press("ArrowRight")
    page.keyboard.press("Shift+ArrowDown")
    y_before_save = _box_rect(page)["top"]
    page.wait_for_function(
        "(previous) => document.querySelector('#existing-item-form')?.dataset.annotationId"
        " !== previous",
        arg=str(previous_id),
    )

    saved = CommentAnnotation.objects.get(pk=_active_form_id(page))
    assert saved.x == pytest.approx(x + 1.5)
    # The save rounds to hundredths of a percent.
    assert saved.y == pytest.approx(y_before_save, abs=0.005)
    # One version for the whole burst of keys.
    assert saved.prev_id == int(previous_id)


def test_undo_during_a_pending_comment_nudge_drops_only_the_nudge(page, open_editor):
    """An undo request would let the nudge save on top of the undone version and clear redo."""
    rig = _open_seeded_comment(page, open_editor)
    _drag_grip(page, "e", by=(-40, 0))
    dragged_id = _active_form_id(page)
    before = _box_rect(page)

    rig.focus()
    for _ in range(3):
        page.keyboard.press("ArrowRight")
    page.keyboard.press("Control+z")
    # Long enough for the nudge to have saved, had it still been pending.
    page.wait_for_timeout(600)

    assert _active_form_id(page) == dragged_id
    assert _box_rect(page)["left"] == pytest.approx(before["left"], abs=0.01)
    dragged = CommentAnnotation.objects.get(pk=dragged_id)
    assert dragged.active and dragged.next_id is None


def test_a_comment_position_that_is_not_a_number_is_not_saved(page, open_editor):
    _open_seeded_comment(page, open_editor)
    previous_id = _active_form_id(page)
    x_input = page.locator("#comment-x")

    x_input.fill("12%")
    # Long enough for the autosave, had it gone out.
    page.wait_for_timeout(600)
    assert _active_form_id(page) == previous_id
    expect(x_input).to_have_attribute("aria-invalid", "true")

    x_input.fill("12")
    page.wait_for_function(
        "(previous) => document.querySelector('#existing-item-form')?.dataset.annotationId"
        " !== previous",
        arg=str(previous_id),
    )
    expect(x_input).to_have_attribute("aria-invalid", "false")
    assert CommentAnnotation.objects.get(pk=_active_form_id(page)).x == 12.0


def test_superseded_comment_versions_leave_no_box_behind(page, open_editor):
    """Each save is a new annotation id, and the player draws one box per id.

    Nothing on screen distinguishes a superseded version's box from the live one, so leaving them
    behind stacks copies of the comment over the video. Ids are handed out per annotation table, so
    the cleanup has to match on type as well - a comment sharing a number with some blur is still a
    dead comment.
    """
    content = open_editor()
    annotation = _select(
        page,
        CommentAnnotation.objects.get(
            name=SEEDED_COMMENT,
            track__overlay=content.overlay,
            active=True,
        ),
    )

    current_id = _commit_name(page, "Renamed once", str(annotation.id))
    for _ in range(3):
        current_id = _resize_box(page, current_id)

    expect(page.locator(".comment-text-box")).to_have_count(1)
    expect(page.locator(f"#comment-text-box-{current_id}")).to_be_visible()
    # Every blur or comment still on screen belongs to an annotation the player considers live.
    assert page.evaluate(
        """() => {
            const live = new Set((window.videoPlayer.annotations || [])
                .map((a) => `${a.type}:${a.id}`));
            return [...document.querySelectorAll('#annotation-box [data-annotation-id]')]
                .every((el) => live.has(
                    `${el.dataset.annotationType}:${el.dataset.annotationId}`));
        }"""
    ), "a drawn item outlived the annotation version it was drawn for"


def _drag_comment_later_in_timeline(page, annotation, seconds):
    """Drag a comment along its track, leaving the playhead where it was."""
    item = page.locator(f"#comment-{annotation.id}")
    box = item.bounding_box()
    pixels = seconds * box["width"] / (annotation.end_time - annotation.start_time)
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + pixels, y, steps=10)
    page.mouse.up()
    page.wait_for_function(
        "(previous) => { const id = document.querySelector('#existing-item-form')"
        "?.dataset.annotationId; return id && id !== previous; }",
        arg=str(annotation.id),
    )


def _expect_style_edits_to_save(page):
    form = page.locator("#existing-item-form")
    for selector, value in (("#font-size", "3.5"), ("#font-color", "123abc")):
        previous_id = form.get_attribute("data-annotation-id")
        page.locator(selector).fill(value)
        expect(form).not_to_have_attribute("data-annotation-id", previous_id)
    expect(page.locator(".django-message")).to_have_count(0)


def test_a_comment_moved_away_from_the_playhead_can_still_be_styled(page, open_editor):
    content = open_editor()
    annotation = _select(
        page,
        CommentAnnotation.objects.get(
            name=SEEDED_COMMENT, track__overlay=content.overlay, active=True
        ),
    )
    expect(page.locator(f"#comment-text-box-{annotation.id}")).to_be_visible()

    _drag_comment_later_in_timeline(page, annotation, seconds=4)
    expect(page.locator(".comment-text-box")).to_have_count(0)

    _expect_style_edits_to_save(page)

    current_id = _active_form_id(page)
    _seek(
        page,
        float(page.locator(f"#comment-{current_id}").get_attribute("data-start")) + 1,
    )
    box = page.locator(f"#comment-text-box-{current_id}")
    expect(box).to_have_css("color", "rgb(18, 58, 188)")
    assert box.evaluate("el => el.style.fontSize") == "3.5rem"


def test_a_comment_can_be_styled_before_the_player_draws_its_new_version(
    page, open_editor
):
    content = open_editor()
    annotation = _select(
        page,
        CommentAnnotation.objects.get(
            name=SEEDED_COMMENT, track__overlay=content.overlay, active=True
        ),
    )
    expect(page.locator(f"#comment-text-box-{annotation.id}")).to_be_visible()

    held = []
    page.route("**/player-data/", lambda route: held.append(route))
    rig = page.locator("#comment-edit-rig")
    rig.press("ArrowRight")
    rig.press("Enter")
    expect(page.locator("#existing-item-form")).not_to_have_attribute(
        "data-annotation-id", str(annotation.id)
    )
    _expect_style_edits_to_save(page)

    for route in held:
        route.continue_()
    page.unroute("**/player-data/")
    box = page.locator(f"#comment-text-box-{_active_form_id(page)}")
    expect(box).to_have_css("color", "rgb(18, 58, 188)")


def test_deleting_an_annotation_asks_first(page, open_editor):
    content = open_editor()
    annotation = _select(
        page,
        MuteAnnotation.objects.filter(
            track__overlay=content.overlay, active=True
        ).first(),
    )

    page.once("dialog", lambda dialog: dialog.dismiss())
    page.locator("#annotation-form-delete-button").click()

    # Dismissed, so nothing was deleted: the item is still on the timeline and still open.
    expect(page.locator(f"#mute-{annotation.id}")).to_be_visible()
    expect(page.locator("#existing-item-form")).to_have_attribute(
        "data-annotation-id", str(annotation.id)
    )

    page.once("dialog", lambda dialog: dialog.accept())
    page.locator("#annotation-form-delete-button").click()

    expect(page.locator(f"#mute-{annotation.id}")).to_have_count(0)
    expect(page.locator(f"#mute-panel-item-{annotation.id}")).to_have_count(0)

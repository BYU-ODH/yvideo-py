# Manual testing

Things this project cannot verify automatically, and how to check them by hand.

An item belongs here only if automating it is impossible or misleading — not merely
inconvenient. Most of these fail that way for the same reason: the behaviour lives in a
platform integration (iOS media handling, a screen reader, real display hardware) that our
headless browsers do not have, so a test would pass whether or not the code is correct.
**A test that cannot fail is worse than no test**, because it reads as coverage.

Where a cheap automated test can guard *part* of an item — usually that the relevant markup or
CSS is still present — it exists and is linked below. Those tests are noted as guarding
presence, not behaviour, so nobody mistakes one for the other.

## Status

| # | Item | Severity | Last verified |
|---|------|----------|---------------|
| 1 | [Inline playback and blur compositing on iOS](#1-inline-playback-and-blur-compositing-on-ios) | **Critical** | Never |
| 2 | [Remote playback is refused (AirPlay / Cast)](#2-remote-playback-is-refused-airplay--cast) | Medium | Never |
| 3 | [Blur editing by touch](#3-blur-editing-by-touch) | Medium | Never |
| 4 | [Blur announcements in a screen reader](#4-blur-announcements-in-a-screen-reader) | Medium | Never |
| 5 | [A blur actually obscures what is under it](#5-a-blur-actually-obscures-what-is-under-it) | **Critical** | Never |
| 6 | [Imported legacy blurs land on their subjects](#6-imported-legacy-blurs-land-on-their-subjects) | **Critical** | Never |
| 7 | [What YouTube itself draws over an embed](#7-what-youtube-itself-draws-over-an-embed) | **Critical** | Never |
| 8 | [Adding a person who has never signed in](#8-adding-a-person-who-has-never-signed-in) | Medium | Never |
| 9 | [International Cinema: a showing in the real booth](#9-international-cinema-a-showing-in-the-real-booth) | **Critical** | Never |
| 10 | [International Cinema: sync and its indicators against real machines](#10-international-cinema-sync-and-its-indicators-against-real-machines) | **Critical** | Never |
| 11 | [Fullscreen on Android](#11-fullscreen-on-android) | Medium | Never |
| 12 | [Picture-in-picture is refused](#12-picture-in-picture-is-refused) | Medium | Never |

Severity reflects what a silent failure would expose. Blurs exist to cover copyrighted,
violent, and explicit content, so a blur that does not render — or renders but does not
conceal — is worse than no blur at all, because the person publishing the content believes it
is covered.

## Running the app on a real device

Items 1–3 need a phone or tablet pointed at a local server, which takes two changes:

1. Serve on the LAN: `uv run manage.py runserver 0.0.0.0:8000`
2. Add the machine's LAN address to `ALLOWED_HOSTS` in `yvideo/secret_settings.py`
   (it defaults to `localhost`/`127.0.0.1` only, so a phone otherwise gets a 400
   `DisallowedHost`)

`/login/dev/quick/` will **not** work from the phone — it is restricted to `localhost` and
`127.0.0.1` — so sign in through the normal form as `devadmin` / `devadmin`.

All of the steps below use the deterministic demo seed (`uv run manage.py seed_demo_data`) and
the *Birds Overview* content, which carries two seeded blurs: **Bird Watermark** (stationary,
one point) and **Bird Flight Path** (moving, three points).

---

## 1. Inline playback and blur compositing on iOS

Without `playsinline`, iOS hands playback to the OS fullscreen player, where our
`#annotation-box` is not composited — **blur annotations silently do not apply.** No
error, no layout glitch, just no blur. This is the highest-severity untested item in the
project.

**Why it cannot be automated:** Playwright's `webkit` browser is WebKit built for the host OS.
Delegating playback to the system player is an iOS platform media-stack integration, not a
WebKit engine behaviour — desktop WebKit plays inline either way, so a browser test would pass
identically with `playsinline` deleted. Playwright's device emulation
(`playwright.devices["iPhone 13"]`) sets viewport, user agent, touch and device scale factor,
none of which affect media delegation. The iOS Simulator is not a substitute either; its media
stack differs from a physical device.

**Guarded automatically:** `InlinePlaybackAttributeTests` in
[core/tests/test_templates.py](core/tests/test_templates.py) asserts `playsinline`,
`webkit-playsinline` and `disableRemotePlayback` are still on the `<video>` in
[core/templates/core/partials/player-wrapper.html](core/templates/core/partials/player-wrapper.html).
That catches the realistic regression — an attribute dropped during an unrelated edit — but
proves nothing about iOS.

**On a physical iPhone**, at `/player/<content_id>/` for *Birds Overview*:

- [ ] Before you tap play, the first frame and the video's length are showing.
- [ ] Tap play. Playback stays **inside the page**; iOS does not take over the screen.
- [ ] The *Bird Watermark* blur is visible over the video while it plays.
- [ ] The *Bird Flight Path* blur **moves** with the bird rather than jumping between three
      fixed spots — this is the interpolation from `rectAtTime`, and it is what makes three
      points enough to keep a moving subject covered.
- [ ] Scrub the timeline. The blur keeps up while scrubbing, including while paused.
- [ ] Tap the fullscreen button. iPhone Safari has no element Fullscreen API, so the player
      instead **fills the browser viewport** (Safari's address bar may stay visible). The
      blur is **still composited and still aligned** with the video. If the annotation box is ever
      offset, this transition is where it will show. (iPad uses the real Fullscreen API.)
- [ ] Leave fullscreen. Still aligned.
- [ ] Out of fullscreen, turn the phone sideways: the player enters fullscreen on its own.
      Turn it upright: it leaves. The blur stays aligned with the picture throughout.
- [ ] Open a video with no overlay and no playback restrictions, and tap fullscreen. It opens in
      the iPhone's own player, and any subtitles you turned on still show. Close it: the video is
      back in the page and still plays. Repeat, turning the phone sideways before closing it: the
      video is back in the page, not in a second fullscreen.
- [ ] On a video like that one with subtitles turned on, tap fullscreen, then change the speed,
      mute the sound and turn subtitles off in the iPhone's player. Close it: the player's speed
      button, volume button, captions menu and subtitle sidebar button match what you chose.
      Repeat, changing the speed while paused. The phone's volume buttons do not count: they change
      the phone's volume, which the page cannot see. The iPhone's subtitle menu may say subtitles
      are off or automatic while they are showing, until you choose something in it. It follows the
      phone's own caption setting, which the page cannot change.
- [ ] Upright, open the subtitle sidebar. It sits under the picture, with the player's controls still
      in reach.
- [ ] On the same video, turn the phone sideways and leave the fullscreen this starts. Open the
      subtitle sidebar and tap fullscreen. The player fills the page, with the sidebar still open.
- [ ] Turn off *Allow captions*, *Allow translations* or *Allow fast playback*, or turn on *Clips
      only*, for that video. Upright, fullscreen fills the page instead of opening the iPhone's player.

---

## 2. Remote playback is refused (AirPlay / Cast)

`disableRemotePlayback` exists for the same reason as `playsinline`: a video routed to an Apple
TV or Chromecast is composited by the receiving device, which has never seen our annotation box, so
blurs would not apply there either.

**Why it cannot be automated:** it needs a real receiver on the network. Headless browsers
expose no remote playback targets, so the code path is never entered.

**Guarded automatically:** attribute presence only, same test as item 1.

**With an Apple TV or Chromecast on the same network:**

- [ ] The AirPlay / Cast button does not appear in the video controls for this element, or is
      disabled.
- [ ] If the OS offers screen mirroring anyway (which `disableRemotePlayback` cannot prevent —
      it mirrors the whole display rather than routing the video), the blur is still visible,
      because the page itself is what is being mirrored.

---

## 3. Blur editing by touch

Placing a blur is a drag gesture. The editor uses Pointer Events with `setPointerCapture`, which
is the right API for this. Without `touch-action` a browser may still claim a touch drag as a page
scroll and fire `pointercancel` instead; `BlurEditor` handles that event and cancels the gesture
cleanly, so nothing is corrupted, but the drag silently does nothing. `preventDefault()` on
`pointerdown` is not a reliable substitute — the spec makes `touch-action` the mechanism, and
scroll arbitration happens before the handler runs.

`touch-action: none` is therefore set on all three drag surfaces: `#blur-edit-rig`,
`.blur-rig-handle`, and `.blur-anchor-point-dot`. What remains to verify on real hardware is
whether that is sufficient in practice, and whether the hit targets are usable with a fingertip.

**Why it cannot be automated:** Playwright can synthesise touch events, but the
scroll-vs-drag arbitration that would break this is done by the browser's compositor thread
against real touch input. Synthesised events bypass it, so the test would pass while a finger
fails — which is also why the `touch-action` rules above are not covered by the suite.

**On a phone or tablet**, at `/video-editor/<content_id>/`, with a blur selected:

- [ ] Drag the blur box with a finger. It moves; the page does not scroll instead.
- [ ] Drag each of the eight handles. They resize; the handles are large enough to hit with a
      fingertip. (They are deliberately small — 5px painted with a transparent border extending
      the hit target — because they sit on top of the content the blur exists to conceal, so
      this is a genuine trade-off to evaluate rather than a bug to fix reflexively.)
- [ ] Drag a blur anchor point dot along the timeline bar to retime it.
- [ ] Drag the item's left and right edges on the timeline.
- [ ] Edit a number in the blur anchor points table. The on-screen keyboard does not obscure the field
      being edited, and the value saves on commit.

---

## 4. Blur announcements in a screen reader

A blur is placed by dragging, and dragging is the one interaction a keyboard-only user cannot
perform. Their entire access to the feature is the rig's arrow keys, the focusable timeline
dots, and the numeric fields in the points table — so whether those are *announced* is not a
nicety.

**Why it cannot be automated:** axe-core checks that accessible names, roles and relationships
are present in the DOM. It cannot check what a screen reader actually says, which depends on the
pairing of reader and browser. In particular nothing automated verifies that the
`aria-live="polite"` status region
([blur_anchor_points.html:125](core/templates/core/partials/blur_anchor_points.html#L125)) is announced
when it changes, and a live region that never announces is indistinguishable from a correct one
in the markup.

**Guarded automatically:** `test_the_blur_editing_ui_has_no_a11y_violations` in
[tests/e2e/test_a11y.py](tests/e2e/test_a11y.py) runs axe over the points panel and the
editable video frame with a blur selected and a row active. That covers names, roles and
contrast — the static half.

**With VoiceOver (macOS/iOS) or NVDA (Windows)**, at `/video-editor/<content_id>/`:

- [ ] Selecting a blur announces the editing rig, its role and its label.
- [ ] Nudging the box with the arrow keys, then pressing Enter, announces the resulting status
      — *"Anchor point added at 17.40s"*, *"Anchor point updated at 17.40s"*, *"Anchor point moved to 17.40s"* or
      *"Anchor point deleted"*, depending on what the write did.
- [ ] The blur anchor points table is navigable as a table: column headers (Time, X, Y, W, H) are
      announced with their cells, and each row's number is announced as its row header.
- [ ] The first point's Time field is announced as read-only, and its explanatory title is
      reachable.
- [ ] Each timeline dot is announced with its time, and Delete on a focused dot announces the
      removal.

---

## 5. A blur actually obscures what is under it

Everything automated about blurs verifies *geometry and plumbing*: that the box is at the right
percentage of the video frame, that its CSS is applied, that the numbers round-trip through the
database. **Nothing asserts that the pixels under the box are unreadable.** For the one feature
in this app whose whole purpose is concealment, that gap is worth a human eye.

**Why it cannot be automated:** the effect is `backdrop-filter: blur()`
([AnnotationPlayer.css:250](core/static/css/AnnotationPlayer.css#L250)), which is composited by
the GPU. Headless screenshots frequently do not render `backdrop-filter` at all — so a
pixel-diff assertion would either compare unblurred output (and pass a broken blur) or be
disabled as flaky. Judging "is this face still recognisable" is also not a threshold a test can
hold.

**In a real browser window** — repeat per browser the audience uses (Safari, Chrome, Firefox):

- [ ] Play a video with a blur over legible text. The text is **unreadable**, not merely soft.
- [ ] The blur strength holds up in fullscreen. The radius is `frame.height * 0.1` via
      `--blur-radius`, so it should scale with the frame rather than thinning out as the video
      gets larger.
- [ ] Nothing legible leaks at the blur's edges.
- [ ] With the subtitle sidebar open, the blur stays over the subject rather than shifting by
      the sidebar width.
- [ ] Confirm on a wide window and a narrow one that the blur still covers the subject — this
      exercises the pillarbox and letterbox padding, which is where a coordinate-space error
      would show up as a blur sliding off its target.

---

## 6. Imported legacy blurs land on their subjects

The legacy app anchored a censor's geometry at the box's **center**; this app stores the
**top-left** corner. Nothing converted between the two until Phase 6 of the blur work, so every
blur imported before that sits `width/2` percent right and `height/2` percent down from where
its author put it — the bottom-right of whatever it covered is exposed.

**Why it cannot be automated:** the arithmetic *is* automated, thoroughly — see
[core/tests/test_legacy_annotations.py](core/tests/test_legacy_annotations.py). What no test can
do is confirm that the resulting box covers **the thing the original author meant to cover**.
That requires the real legacy video, the real legacy censor, and someone who can look at the
frame and say whether the face is hidden. Our fixtures assert coordinates against expected
numbers; they cannot assert intent.

**After running a legacy migration**, for a sample of imported blurs:

- [ ] Open each in the video editor and play through its time range. The blur covers its subject
      for the whole range, not just at the first point.
- [ ] Compare against the same censor in the legacy app if it is still reachable. The box is in
      the same place, not offset down-and-right.
- [ ] Check a censor whose box sat near an edge of the frame. Converting can push the corner
      negative, and `BlurAnchorPoint.save()` clamps it back onto the frame — so the box
      may be a little larger or shifted relative to the original. Confirm it still covers the
      subject rather than having slid off it.
- [ ] Check a censor that had several keyframes. It glides between them rather than jumping, and
      the timeline shows one dot per point after the first.

**No back-fill is needed.** The conversion landed before any content had been imported from the
legacy server, so there is no corpus of offset blurs in the database and nothing to correct. That
also means **the first real migration is the first time this code meets real legacy data** — the
checks above have only ever run against fixtures, which is exactly why they are worth doing by
hand rather than trusting the arithmetic tests alone.

---

## 7. What YouTube itself draws over an embed

A YouTube-backed video is an `<iframe>` this app does not control the inside of. The annotation
box sits *above* that iframe, so blurs still cover the area they are aimed at — but the
player paints its own UI **inside** the frame, and everything about it belongs to YouTube:

- a title bar with the video title and a link to the channel, shown while paused
- a share button, and a "More videos" strip of suggested-video thumbnails
- the end screen, once the video finishes

None of it can be blurred, skipped, muted or hidden by an annotation, and the links are live: a
student can click through from a curated playlist to arbitrary YouTube content. `rel=0` does not
prevent this — since 2018 it only restricts suggestions to the same channel — and
`modestbranding` is a no-op on the current player. For a tool whose purpose includes controlling
what a class sees, this is the sharpest edge of YouTube-backed content, which is why the editor
banner says so ([video_editor.html](core/templates/core/video_editor.html)).

**Why it cannot be automated:** it is third-party UI inside a cross-origin iframe. Browsers
forbid reading into it, so no test can assert what it contains or where; and YouTube changes it
whenever they like, so a test written against today's layout would fail for reasons that have
nothing to do with this code.

**In a real browser window, on a YouTube-backed content:**

- [ ] Pause mid-video. Note everything YouTube draws over the frame, and whether any of it sits
      over something a blur was meant to conceal.
- [ ] Click the title bar and the "More videos" thumbnails. Confirm where they take the user
      (new tab, or navigation inside the embed) and decide whether that is acceptable for the
      classes using this.
- [ ] Let a video play to the end. The end screen is suggested content chosen by YouTube, not by
      the instructor.
- [ ] Check whether a blur placed over the top or bottom strip still conceals during playback,
      when YouTube's chrome is hidden — the annotation box is above the iframe, so it should.

**What is guarded automatically:** nothing about the chrome itself.
[tests/e2e/test_youtube_video_controls.py](tests/e2e/test_youtube_video_controls.py) asserts only
that we ask for `controls=0` and `disablekb=1` on the embed URL, which is a request to YouTube,
not a guarantee about what it renders.

---

## 8. Adding a person who has never signed in

Admins can create an account for someone who has never opened Y-Video, from their NetID or
9-digit BYU ID, using BYU's directory. This is the case the feature exists for: an
instructor sets up a TA in August, and the TA has never signed in. Manage People only lists
existing accounts, so the TA has to be added here first.

**What to verify**, as an admin, in Django admin → Users → **Add user**:

- [ ] Enter the BYU ID of a faculty member or student with no Y-Video account. You land on
      their user page with their real name filled in, which is how you know the directory
      answered rather than a row being invented.
- [ ] Repeat with a student's NetID. Same result.
- [ ] Enter the NetID of someone with no BYU student record. The error explains that they
      need to be added by BYU ID or sign in themselves.
- [ ] Enter the BYU ID of a BYU employee who isn't faculty (and isn't on the admin
      whitelist). The error says BYU has no record that qualifies them for an account.
- [ ] Enter a malformed identifier (`zzz!!`). The form asks for a BYU ID or NetID.
- [ ] Add someone whose enrollment can't be synced. The user is created *and* a warning
      says some courses may be missing, rather than reporting a clean success.
- [ ] On a playlist you own, open Settings → Manage People. The new person now appears in
      the search results and can be added.
- [ ] Have that person sign in. They land on the playlist with the access you granted: the
      account you created is the one SSO resolves them to, not a duplicate.

**Why it cannot be automated.** The lookup calls BYU's directory and student-summary APIs
through `AddUserLookupForm` (`core/forms.py`), which reaches `apply_byu_records`
(`core/model_utils.py`). A test can only stub those, and a stub proves that our code calls
a function we wrote, not that the real directory returns what we expect for a real person,
that a NetID resolves to the same account SSO will later hand us, or that eligibility rules
(faculty, active student, whitelisted admin) behave as documented. Those are the parts
that break, and they break in BYU's systems rather than ours.

**What is guarded automatically.** `AddUserAdminViewTests` in
`core/tests/test_admin_add_user.py` covers everything either side of the lookup, with BYU's
APIs stubbed: a malformed identifier refused, an existing BYU ID or NetID found without
calling the directory, a new person created from the directory, someone who doesn't
qualify explained rather than created, an unreachable directory reported as worth retrying,
and the enrollment warning reaching the admin, including when the sync fails outright.
`AddingSelectedPersonTests` in `core/tests/test_playlist_members.py` covers adding an
existing account in Manage People. None of it touches the network, so none of it proves a
real person can be added, which is what the checklist above is for.

## 9. International Cinema: a showing in the real booth

The booth plays full-resolution masters in Google Chrome on Ubuntu, with the operator's
controller on one screen and the output on a second screen mirrored to the projector
(DEPLOY_IC.md). Run this in the booth, with the lights down, before the first showing and
after any Chrome or graphics-driver update.

**What to verify**, with a program containing a looping announcement and a feature that has
skips, mutes, blanks, blurs and VTT subtitles:

- [ ] The controller is readable in the dark and doesn't light up the room.
- [ ] *Open projection window* puts the output on the projector screen; it fills the screen (after one
      click on it, at most), with no cursor, controls or browser UI visible to the audience.
- [ ] Between items the projector shows black, then the IC logo and *INTERNATIONAL CINEMA*.
- [ ] The announcement loops until **N**; the feature then starts.
- [ ] A DVD/Blu-ray item leaves the IC logo in the projection window until **N**; the
      projector switches to the disc player and back.
- [ ] Every skip, mute, blank and blur fires on the projector at the right moment, and blurs
      cover their subjects (see also item 5).
- [ ] VTT subtitles are legible from the back row; the *Subtitle size* slider changes them.
- [ ] **B** blacks out the projector immediately, and **B** again restores it; **M** mutes
      and stays muted through the end of a mute annotation.
- [ ] `chrome://media-internals` shows a hardware decoder and almost no dropped frames for
      the whole feature; there is no visible stutter, including while a sync downloads.
- [ ] Sound comes out of the booth's speakers, at the right level, in sync with the picture.
- [ ] Close the output window mid-film: the controller says *Projection window lost* within two
      seconds; *Reopen and resume* continues from about the same moment.
- [ ] Unplug the network, reboot the booth, and run the whole program: it plays normally,
      and the badge says the last sync failed but playback is from the local copy.

**Why it cannot be automated.** Hardware decode, window placement on a second physical
screen under Wayland/X11, projector legibility and audio routing exist only on the booth's
own hardware. Headless Chromium has no second screen, no VA-API, no projector and no
speakers, so a test there would pass whether or not any of this works.

**What is guarded automatically.** `tests/e2e/test_ic_player.py` drives the controller and a
real output window in Chromium: looping, advancing, a skip firing, VTT tracks, emergency
blank, recovery from a closed output, and *Open projection window* or a controller reload leaving a
playing film alone. None of it proves the picture on the projector is right.

## 10. International Cinema: sync and its indicators against real machines

**What to verify**, between production and the booth:

- [ ] Edit an annotation on production; within about a minute the booth's badge goes from
      *Production has changes the booth doesn't have yet* to *matches production*.
- [ ] Stop `<app>-ic-sync-agent`: within about two minutes production's dashboard says the
      booth hasn't checked in recently, and *Sync now* says ❌ *Sync agent isn't running*.
      Start it again: it syncs at once.
- [ ] Merge a commit during `IC_PLAYBACK_HOURS`: the booth doesn't redeploy until the first
      deploy-timer poll after them.
- [ ] Unplug the booth's network and press *Sync now*: ❌ *Production unreachable*, the badge
      says *Can't reach production*, and the film that is playing is unaffected.
- [ ] Replace a film's master on production while it plays on the booth and press *Sync
      now*: the old master plays through without a glitch; the new one is used the next
      time the item is loaded.
- [ ] Corrupt a byte of a master on the booth's disk (`printf x | dd of=… bs=1 seek=100
      conv=notrunc`) and queue a re-hash outside a showing (DEPLOY_IC.md, *Operating*): it
      is downloaded again (or, for a released master, the program shows ❌ *re-upload
      required*). A film playing meanwhile doesn't stutter.
- [ ] Upload a ~10 GB master over the campus network; close the tab partway and reopen the
      page: choosing the same file continues where it stopped. After the booth verifies it,
      *Films and masters* shows it as released and its bytes are gone from production.

- [ ] Upload a slideshow on a program's page: within about a minute of it joining the
      program, the booth has it and plays it.

**Why it cannot be automated.** These depend on two real machines, a real network that can
be cut, systemd services, and multi-gigabyte files moving between them.

**What is guarded automatically.** `ic/tests/test_sync.py` runs the booth's sync pipeline
against a fake production (and the real HTTP client against a live server): checksum
failures, damaged and lost files, a player data format mismatch, the bundle applying
before later programs' masters, when a run is due, and pruning. `ic/tests/test_booth.py`
covers the kiosk and file-addressed media; `ic/tests/test_media_pipeline.py` runs real
ffmpeg for ingest, replacement and the SD transcode.

## 11. Fullscreen on Android

Tapping fullscreen on a phone held upright should turn the picture sideways for a widescreen
video, as phone video apps do. The player asks the browser to lock the screen orientation to
match the video, but only when the phone is held the other way. While the screen is locked
sideways it no longer follows the phone, so the player watches the motion sensor and leaves
fullscreen once the phone has been held upright for half a second.

**Why it cannot be automated:** orientation locking and the motion sensor only work on a real
phone. In a desktop browser the lock is refused and the sensor is silent, so the tests replace
both with stand-ins.

**Guarded automatically:** the `test_android_*` tests in
[tests/e2e/test_blur_annotation_positioning.py](tests/e2e/test_blur_annotation_positioning.py)
check that the right lock is *asked for*, that the rotation our own lock causes is not
mistaken for the user leaving, and that steady upright readings leave fullscreen. They prove
nothing about whether Chrome honours the lock or whether the upright angles feel right in hand.

**On a physical Android phone in Chrome**, at `/player/<content_id>/` for *Birds Overview*:

- [ ] Holding the phone upright, tap fullscreen. The screen turns sideways and the video fills
      it. The blur is aligned.
- [ ] Tap fullscreen and keep the phone upright for a few seconds, tipping it back and forth
      as you would while seated. Fullscreen stays (the screen is sideways, waiting for you to
      turn the phone).
- [ ] Turn the phone sideways to watch, then turn it back upright. Fullscreen ends after about
      half a second and the screen returns upright.
- [ ] Enter fullscreen the same way, then tap the button again (or press Back). The screen
      returns upright.
- [ ] While watching sideways, tip the phone around naturally, lay it flat on a table, and
      watch lying on your back. Fullscreen should **not** end. (Watching while lying on your
      side holds the phone upright relative to gravity, so it may end, as in the YouTube
      app with auto-rotate on.)
- [ ] Out of fullscreen, turn the phone sideways: the player enters fullscreen (Chrome may
      show its address bar). Turn it upright: it leaves.
- [ ] With a **vertical** video (taller than wide), hold the phone sideways and tap
      fullscreen. The screen turns upright and stays in fullscreen.
- [ ] Still with the vertical video, tap the button to leave while holding the phone sideways:
      fullscreen does not come straight back. The video and title are visible in the page.
      Enter again, turn the phone upright to watch, leave, then turn the phone sideways: it
      enters fullscreen.
- [ ] In the video editor, turning the phone sideways does **not** enter fullscreen.
- [ ] In split-screen, resizing the browser's half does **not** enter fullscreen.

---

## 12. Picture-in-picture is refused

Picture-in-picture shows the bare video, so blurs, blanks and comments would not appear in it.

**Why it cannot be automated:** each browser starts it from its own menus, shortcuts and buttons,
which a test page cannot reach.

**Guarded automatically:** [tests/e2e/test_playing_outside_the_page.py](tests/e2e/test_playing_outside_the_page.py)
checks that the video asks browsers to disable picture-in-picture and that right-clicking it does
not open the browser's menu. It also checks that fullscreen of the bare video closes, and that the
speed limit holds when something other than the player's own controls changes the speed.

**Not covered: YouTube videos.** YouTube's player runs in its own frame, where the page cannot
block the right-click menu or picture-in-picture. Viewers can watch a YouTube video there without
its overlay or playback restrictions, just as they can on YouTube itself.

**Not covered: Firefox's Shift + right-click.** It opens the browser's menu even when the page blocks
it, and that menu can open the bare video in a new tab.

Play a video that has an overlay and is longer than 45 seconds (Firefox does not offer
picture-in-picture for shorter ones):

- [ ] **Chrome:** right-click does nothing. The toolbar's media control button does not offer
      picture-in-picture.
- [ ] **Safari:** right-click (twice) does nothing. Right-click the sound icon in the address bar
      or tab: picture-in-picture is not offered, or closes as soon as it opens. Open the page menu
      in the address bar: Video Viewer is not offered, or closes as soon as it opens.
- [ ] **Firefox:** right-click does nothing, and hovering over the video shows no
      picture-in-picture button. Start it with the keyboard shortcut (Ctrl+Shift+], or
      Cmd+Option+Shift+] on a Mac) or the address bar button: in Firefox 153 or later it should
      close as soon as it opens. Older versions give the page no way to close it.
- [ ] **Firefox**, with *Allow fast playback* off: Shift + right-click and choose a faster speed. The
      video returns to 1x.
- [ ] A video with no overlay and no playback restrictions still offers picture-in-picture.

---

## Adding to this file

When you find something that resists automation, add it here with:

1. **What to verify** — as a checklist someone else can follow without your context.
2. **Why it cannot be automated** — the specific mechanism, not "it's hard". This is the part
   that stops a future contributor from replacing the item with a test that cannot fail.
3. **What is guarded automatically**, if anything, and what that guard does *not* prove.
4. A row in the status table, with the severity of a silent failure.

If you verify an item, put the date and the device/browser in the *Last verified* column.

import { formatSecondsToString, parseTimeStringToSeconds, createElementFromHTMLString, getCSRFToken, makePostRequest, animateDuringPlayback, applyRect, displayUserMessage, failedResponseMessage, setupMultiOptionMenu, setupInPlaceFieldEdit } from "./utils.js";
import { BlurEditor, placeBlurAnchorPointDots } from "./BlurEditor.js";
import { saveStatus } from "./save-status.js";
import { isHexColor, setUpColorCombobox } from "./ColorCombobox.js";
import { PendingNudge, beginRectGesture, createRig, nudgeDelta } from "./edit-rig.js";
import {
  clampRect,
  blurAnchorPointsLostByRetiming,
} from "./video-geometry.js";
import { nearestEdge, pickSnapEdge } from "./timeline-snap.js";

// makePostRequest for a request that persists an edit, so the save indicator sees it.
const saveFetch = (...args) => saveStatus.fetch(...args);
const savePost = (url, body, contentType) => makePostRequest(url, body, contentType, saveFetch);

// collectCues tags each cue with its element's position in the list. A symbol key keeps the tag
// out of JSON.stringify, so it is neither sent to the server nor part of the saved-state checks.
const CUE_LIST_INDEX = Symbol("cueListIndex");
const CUE_FIELD_SELECTOR =
  ".editor-subtitle-cue-start, .editor-subtitle-cue-end, .editor-subtitle-cue-content, .editor-subtitle-cue-delete";

const SEEK_REGION_SELECTOR = '#timeline-row-ticks-and-scrubbers, .timeline-track-row-right';
// Mirror COMMENT_MIN_WIDTH / COMMENT_MIN_HEIGHT in core/models.py. A comment has no stored height,
// so the minimum is only what keeps a strip of the box on the frame.
const COMMENT_MIN_WIDTH = 3;
const COMMENT_MIN_HEIGHT = 3;
const COMMENT_CLAMP_LIMITS = {minWidth: COMMENT_MIN_WIDTH, minHeight: COMMENT_MIN_HEIGHT};
const MIN_ITEM_SECONDS = 0.1;
const MIN_ZOOM_LEVEL = 1;
const MIN_VIEWPORT_SECONDS = 5;
const ZOOM_STEP_FACTOR = 1.5;
const INITIAL_ZOOM_MAX_SECONDS = 120;
// How far across the visible timeline the playhead gets before playback scrolls it.
export const FOLLOW_POSITION = 0.5;
// While the playhead is past that point, scroll this many times faster than it moves.
const FOLLOW_CATCH_UP_RATE = 2;
// How much of the gap between the smoothed playback time and the video's own is closed each frame.
const CLOCK_CORRECTION = 0.1;
// A gap bigger than this is a jump in the video, not unevenness to smooth over.
const CLOCK_MAX_ERROR_SECONDS = 0.5;
const TIMELINE_GLIDE_MS = 250;
// Stricter than parseFloat, which reads "12%" as 12: the form sends the text itself, and the server
// rejects anything float() cannot read.
const COMMENT_GEOMETRY_PATTERN = /^\s*[-+]?(\d+\.?\d*|\.\d+)\s*$/;
const COMMENT_GEOMETRY_FIELDS = ["x", "y", "width"];

function readCommentGeometry(form) {
  return COMMENT_GEOMETRY_FIELDS.map((field) => {
    const value = form.querySelector(`#comment-${field}`)?.value ?? "";
    return COMMENT_GEOMETRY_PATTERN.test(value) ? parseFloat(value) : NaN;
  });
}

function convertPercentStringToDecimal(percentString) {
  if (typeof(percentString) === 'string') {
    const newString = percentString.replace('%', '');
    return parseFloat(newString) / 100;
  }

  return;
}

export class Editor {
    constructor() {
        this.video = document.querySelector('#video-player');
        this.duration = this.video.duration;
        this.dragState = null;
        this.contentId = null;
        this.listenForNewItemCreation();
        this.typeOfAnnotationInFocus = null;
        this.annotationIdInFocus = null;
        this.tickMarksContainer = document.querySelector('#tick-marks-container');
        this.timelineTicksContent = document.getElementById('timeline-ticks-content');
        this.timelineWrapper = document.getElementById('timeline-wrapper');
        this.zoomSliderInput = document.getElementById('timeline-scroll-input');
        this.editorScrubber = document.querySelector('#editor-scrubber');
        this.editorShadowScrubber = document.querySelector('#editor-shadow-scrubber');
        // Set while an item or handle is being dragged; see beginDragPreview.
        this.dragPreview = null;
        // Same-track move state, carried from dragover to drop: which edge (0 start, 1 end) is
        // snapped to the playhead, and the start time the drop should save.
        this.moveSnapIndex = -1;
        this.moveDropStartTime = null;
        // See scrubVideoTo
        this.scrubTarget = 0;
        this.scrubSeekInFlight = false;
        this.preserveTimelineScrollOnSeek = false;
        this.playbackClock = null;
        this.timelineShift = 0;
        this.timelineGlide = null;
        this.zoomLevel = 1;
        this.timelineScrollRatio = 0;
        this.timelineScrollLeft = 0;
        this.scrubberBounds = null;
        this.timelineScrubber = null;
        this.isDragging = false;
        this.wasPlayingBeforeDrag = false;
        this.annotationUpdatedEvent = new CustomEvent("annotationUpdated");
        this.lastSavedItemFormState = null;
        this.itemFormPlaceholderHTML = document.getElementById("detail-form").innerHTML;
        this.historyRequestInFlight = false;
        this.saveItemForm = null;
        this.selectedSubtitleTrackId = null;
        this.subtitleTrackEditBusy = false;
        this.subtitleCueSaves = new Set();
        // The cues as last sent to (or rendered by) the server; see setupSubtitleEditor input watcher
        this.sentCueState = null;
        this.itemBeingDragged = null;
        this.dragGrabOffsetX = 0;
        this.activeTrackId = null;
        this.dragGhostImage = new Image();  // Used to avoid browser's default globe icon
        this.dragGhostImage.src = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";

        // The comment editor's own rig - see _ensureCommentRig for why it is not the player's box.
        this.commentRig = null;
        this.commentRigAnnotationId = null;
        this.commentRigWindow = null;
        // Set while a pointer is down, so the render below cannot overwrite the geometry the user is
        // actively dragging.
        this.commentGesture = null;
        this.commentNudge = new PendingNudge((rect) => this._saveCommentRect(rect));
        this.renderCommentRig = this.renderCommentRig.bind(this);
        // The same two cadences BlurEditor uses: timeupdate/seeked cover scrubbing and the paused
        // case, while animateDuringPlayback runs every animation frame, the rate at which the player
        // adds and removes the comment box the rig is drawn around.
        this.video.addEventListener("timeupdate", this.renderCommentRig);
        this.video.addEventListener("seeked", this.renderCommentRig);
        animateDuringPlayback(this.video, this.renderCommentRig);

        this.annotationBox = window.videoPlayer.annotationBox;
        // The rig's height is the comment box's rendered height, so it has to be redrawn whenever
        // the player adds a box or the box reflows (font size, width, frame size). Neither fires a
        // video event while paused.
        new MutationObserver(this.renderCommentRig).observe(this.annotationBox, {childList: true});
        this.commentBoxObserver = new ResizeObserver(this.renderCommentRig);
        this.observedCommentBox = null;

        this.blurEditor = new BlurEditor({
          video: this.video,
          player: window.videoPlayer,
          timelineWrapper: this.timelineWrapper,
          onBlurAnchorPointsSaved: (previousAnnotationId, responseData) => {
            if (String(responseData.annotation_id) !== String(previousAnnotationId)) {
              window.dispatchEvent(this.annotationUpdatedEvent);
            }
            this.applyAnnotationVersionResponse(responseData, previousAnnotationId, false, {seek: false});
          },
        });

        this.init();
    }

    init() {
        const playerContainer = document.getElementById("annotation-player-container");
        this.contentId = playerContainer.dataset["contentid"];
        this.canEditOverlay = this.timelineWrapper.dataset["canEdit"] === "true";
        this.watchForEditsToSomeoneElsesOverlay();
        // Event delegation for drag/resize - selection is handled by HTMX attributes
        this.updateTracks();
        document.addEventListener('mousemove', this.handleMouseMove.bind(this));
        document.addEventListener('mouseup', this.handleMouseUp.bind(this));
        // Capture phase, so the player's bare-key seeking and Escape-to-deselect do not see it.
        document.addEventListener('keydown', this.handleResizeKeyDown.bind(this), true);

        document.body.addEventListener('htmx:afterSettle', this.handleTrackItemPlacementAfterEvent.bind(this));

        this.createtimelineScrubber();
        this.setInitialZoomLevel();
        this.attachZoomListener();
        this.attachTimelineListeners();
        this.attachVideoListeners();
        this.setupTracks();
        this.watchForClickOnEmptySpace();
        this.watchForEscapeToDeselect();
        this.watchForTrackCreation();
        this.watchForTimelineScrollChangeAndHandleIt();
        this.keepTimelineRowsScrolledTogether();
        this.watchAndHandleOverlayMenuOpen();
        this.watchForDeleteOrTransfer(
          "delete-overlay",
          () => `/overlay/${this.timelineWrapper.dataset.overlayId}/delete/`
        );
        this.watchChooserPanes();
        this.setupOverlayOptionsModal();
        this.listenForHistoryControls();
        this.watchAndHandleOverlayExport();
        this.watchAndHandleEditorPanelSwitch();
        this.setupSubtitleEditor();
        this.watchAndHandleSubtitleTrackChange();
        this.watchForSubtitleTrackCreation();

        this.watchForSubtitleTrackEditing();
        this.watchForSubtitleTrackAdding();
        this.watchForSubtitleTrackRemoval();
        this.watchForSubtitleTrackDeletion();

        const pageUrl = new URL(window.location.href);
        const preDefinedSeek = pageUrl.searchParams.get("videoTime");
        if (preDefinedSeek !== null && this.video) {
          const time = Number(preDefinedSeek);
          if (preDefinedSeek.trim() && Number.isFinite(time)) {
            this.seekVideoTo(time);
          }
          pageUrl.searchParams.delete("videoTime");
          window.history.replaceState(window.history.state, "", pageUrl);
        }

        this.checkForAndLoadSubtitleTrack();
        this.handleNoOverlay();
    }

    updateTracks() {
      const tracks = document.querySelectorAll('.track-row-annotations-container');
      tracks.forEach(container => {
          container.addEventListener('mousedown', this.handleMouseDown.bind(this));
      });
      this.tracks = tracks;
      this.setActiveTrack(this.activeTrackId);  // Re-apply active track highlight after tracks are rebuilt
    }

    setActiveTrack(trackId) {
      const trackRows = document.getElementsByClassName("track-row");
      const activeTrackExists = Array.from(trackRows).some(row => row.dataset["trackId"] == trackId);
      this.activeTrackId = activeTrackExists ? trackId : trackRows[0]?.dataset["trackId"];
      for (let trackRow of trackRows) {
        trackRow.classList.toggle("active-track", trackRow.dataset["trackId"] == this.activeTrackId);
      }
    }

    startResize(trackItem, handle, e) {
        const isLeft = handle.classList.contains('resize-handle-left');
        const itemContainer = trackItem.closest('.track-row-annotations-container');
        const containerWidth = itemContainer.getBoundingClientRect().width;
        const itemLeft = this.calculateItemLeftAsDecimal(trackItem);
        const itemWidth = this.calculateItemWidthAsDecimal(trackItem);

        this.dragState = {
            type: 'resize',
            item: trackItem,
            container: itemContainer,
            handle,
            isLeft,
            startX: e.clientX,
            startLeft: itemLeft * 100,
            startWidth: itemWidth * 100,
            containerWidth,
            hasMoved: false,
            originalLeft: itemLeft,
            originalWidth: itemWidth,
            // Whether the dragged edge is snapped to the playhead (kept between moves for hysteresis)
            snapped: false,
        };

        // Reset deltas
        trackItem.dataset.deltaLeft = '0';
        trackItem.dataset.deltaWidth = '0';

        document.body.classList.add('resizing', 'resizing-item');

        // Hide the hover scrubber for the duration of the resize
        if (this.timelineScrubber) this.timelineScrubber.style.opacity = '0';

        // Show the frame under the handle being dragged, leaving the playhead where it is
        this.beginDragPreview();
        this.dragState.parkedTime = this.dragPreview.parkedTime;
        const edgeRatio = isLeft ? itemLeft : itemLeft + itemWidth;
        this.showDragPreview(edgeRatio * this.duration, false);
    }

    handleMouseDown(e) {
        const trackItem = e.target.closest('.track-item');
        if (!trackItem) return;

        const resizeHandle = e.target.closest('.resize-handle');

        if (resizeHandle) {
            e.preventDefault();
            e.stopPropagation();
            if (!this.canEditOverlay) {
                this.promptToCopyOverlay();
                return;
            }
            this.startResize(trackItem, resizeHandle, e);
        }
    }

    calculateItemLeftAsDecimal(item) {
      const startTime = parseFloat(item.dataset["start"]);
      return startTime / this.duration;

    }

    calculateItemWidthAsDecimal(item) {
      const startTime = parseFloat(item.dataset["start"]);
      const endTime = parseFloat(item.dataset["end"]);
      return (endTime - startTime) / this.duration;
    }

    hideOrShowResizeHandles(itemElement) {
      // we have to explicitly check for "track-item" class because other class names
      // contain the string "track-item". Otherwise we could have just checked for the
      // "track-item" substring in element.className
      let isTrackItem = false;
      for (let cl of itemElement.classList) {
        if (cl == "track-item") {
          isTrackItem = true;
          break;
        }
      }

      if (!isTrackItem) return;

      const narrowClass = "resize-handle-narrow";
      const resizeHandles = itemElement.querySelectorAll(".resize-handle");
      // getBoundingClientRect provides size values in px.
      const triggerWidth = 60;
      const shouldNarrowHandles = itemElement.getBoundingClientRect().width < triggerWidth;
      for (let handle of resizeHandles) {
        if (shouldNarrowHandles) {
          handle.classList.add(narrowClass);
        }
        else {
          handle.classList.remove(narrowClass);
        }
      }
    }

    handleMouseMove(e) {
        if (!this.dragState) return;

        // Define a threshold (in pixels) to determine if this is a real drag
        const DRAG_THRESHOLD = 3;

        const deltaX = Math.abs(e.clientX - this.dragState.startX);

        // Only mark as moved if we've exceeded the threshold
        if (deltaX > DRAG_THRESHOLD) {
            this.dragState.hasMoved = true;
        }

        // Only update position if we've started moving
        if (this.dragState.hasMoved) {
            if (this.dragState.type === 'resize') {
                this.updateResizePosition(e);
                this.hideOrShowResizeHandles(this.dragState.item);
            }
        }

        e.preventDefault();
    }

    updateResizePosition(e) {
        const state = this.dragState;
        const deltaX = e.clientX - state.startX;
        // Don't account for zoom in percent calculation - container width is already adjusted
        const deltaPercent = (deltaX / state.containerWidth) * 100;
        const minWidthPercent = (MIN_ITEM_SECONDS / this.duration) * 100;
        const percentToPx = (percent) => (percent / 100) * state.containerWidth;
        const parkedTime = state.parkedTime;
        const parkedPercent = (parkedTime / this.duration) * 100;
        const startRight = state.startLeft + state.startWidth;

        // Where the pointer puts the edge, before snapping or clamping. Snapping is judged from
        // this, so leaving a snap takes the same pointer movement however the edge was drawn.
        const rawEdgePercent = (state.isLeft ? state.startLeft : startRight) + deltaPercent;
        // Only offer the snap if it leaves the item at least MIN_ITEM_SECONDS long.
        const snapAllowed = state.isLeft
            ? startRight - parkedPercent >= minWidthPercent
            : parkedPercent - state.startLeft >= minWidthPercent;
        state.snapped = pickSnapEdge(
            [snapAllowed ? percentToPx(rawEdgePercent) : null],
            percentToPx(parkedPercent),
            state.snapped ? 0 : -1,
        ) === 0;

        let newLeft;
        let newWidth;
        if (state.isLeft) {
            if (state.snapped) {
                newLeft = parkedPercent;
                newWidth = startRight - parkedPercent;
            } else {
                newLeft = Math.max(0, state.startLeft + deltaPercent);
                newWidth = Math.max(minWidthPercent, state.startWidth - deltaPercent);
                if (newLeft + newWidth > 100) {
                    newWidth = 100 - newLeft;
                }
            }

            state.item.style.left = `${newLeft}%`;
            state.item.style.width = `${newWidth}%`;

            const deltaLeft = newLeft - state.originalLeft;
            const deltaWidth = newWidth - state.originalWidth;
            state.item.dataset.deltaLeft = deltaLeft.toFixed(2);
            state.item.dataset.deltaWidth = deltaWidth.toFixed(2);
        } else {
            newLeft = state.startLeft;
            if (state.snapped) {
                newWidth = parkedPercent - state.startLeft;
            } else {
                newWidth = Math.max(minWidthPercent, state.startWidth + deltaPercent);
                newWidth = Math.min(newWidth, 100 - state.startLeft);
            }

            state.item.style.width = `${newWidth}%`;

            const deltaWidth = newWidth - state.originalWidth;
            state.item.dataset.deltaWidth = deltaWidth.toFixed(2);
        }

        const edgePercent = state.isLeft ? newLeft : newLeft + newWidth;
        this.showDragPreview(state.snapped ? parkedTime : (edgePercent / 100) * this.duration, state.snapped);

        this.updateBlurAnchorPointDotsDuringResize();
    }

    updateBlurAnchorPointDotsDuringResize() {
        const item = this.dragState?.item;
        if (!item || item.dataset.annotationType !== "blur") return;

        const leftPercent = parseFloat(item.style.left);
        const widthPercent = parseFloat(item.style.width);
        if (!Number.isFinite(leftPercent) || !Number.isFinite(widthPercent)) return;

        placeBlurAnchorPointDots(item, {
            start: (leftPercent / 100) * this.duration,
            end: ((leftPercent + widthPercent) / 100) * this.duration,
        });
    }

    handleMouseUp(e) {
        if (!this.dragState) return;

        const state = this.dragState;
        this.dragState = null;

        document.body.classList.remove('resizing', 'resizing-item');
        // The player goes back to the parked time; the drag only previewed frames.
        this.endDragPreview();

        if (state.hasMoved) {
            this.triggerSave(state);
            // Prevent the click event from firing if we actually dragged
            e.preventDefault();
            e.stopPropagation();

            // Also prevent the next click event (for better browser compatibility)
            const preventNextClick = (clickEvent) => {
                clickEvent.preventDefault();
                clickEvent.stopPropagation();
                document.removeEventListener('click', preventNextClick, true);
            };
            document.addEventListener('click', preventNextClick, true);
        }
        // If !hasMoved, don't prevent - let the click bubble to HTMX
    }

    // Escape mid-resize puts the item back where it was, saves nothing, and returns the player to
    // the parked time. The button is still down, so the click that follows the release is
    // swallowed too: it would select the item and seek to its start.
    handleResizeKeyDown(e) {
        if (e.key !== 'Escape' || !this.dragState) return;
        e.preventDefault();
        e.stopPropagation();

        const state = this.dragState;
        this.dragState = null;
        document.body.classList.remove('resizing', 'resizing-item');
        state.item.dataset.deltaLeft = '0';
        state.item.dataset.deltaWidth = '0';
        // Re-lays out every item from its saved times, blur anchor point dots included.
        this.placeTrackItems();
        this.endDragPreview();

        const swallowClick = (clickEvent) => {
            clickEvent.preventDefault();
            clickEvent.stopPropagation();
        };
        document.addEventListener('mouseup', () => {
            document.addEventListener('click', swallowClick, {capture: true, once: true});
            // A release that produces no click (off the item) must not eat a later, real one.
            setTimeout(() => document.removeEventListener('click', swallowClick, true), 0);
        }, {capture: true, once: true});
    }

    setUpItemElevationOnMousedown(item) {
      item.addEventListener("mousedown", () => {
        const parent = item.closest(".track-row-annotations-container");
        for (let sibling of parent.querySelectorAll(".track-item")) {
          if (sibling != item) {
            sibling.classList.remove("elevated");
          } else {
            sibling.classList.add("elevated");
          }
        }
      });
    }

    setUpItemClickListeners(element) {
      if (element.dataset.clickSetup === "true") {
        return;
      }
      const annotationType = element.dataset["annotationType"];
      const annotationId = element.dataset["annotationId"];
      element.addEventListener("click", async (e) => {
        e.preventDefault();
        // An item clicked in the timeline stays under the pointer; one picked in the panel is scrolled to.
        const seekOptions = { preserveTimelineScroll: element.classList.contains("track-item") };
        this.getItemFormDetails(annotationType, annotationId, this.contentId, seekOptions);
        this.markItemAsActive(annotationType, annotationId, {seekOptions});
      });

      const annotationItemDeleteButton = element.querySelector(".annotation-item-delete");
      if (annotationItemDeleteButton) {
        annotationItemDeleteButton.addEventListener("click", async (e) => {
          e.preventDefault();
          // Keeps the parent panel item's click handler from reloading the deleted item's form
          e.stopPropagation();
          await this.deleteItem(annotationType, annotationId);
        });
      }
      element.dataset.clickSetup = "true";
    }

    blockTrackItemPointerEvents() {
      const containers = document.getElementsByClassName("track-row-annotations-container");
      for (let container of containers) {
        container.classList.add("annotations-container-no-child-pointer-events");
      }
    }

    allowTrackItemPointerEvents() {
      const containers = document.getElementsByClassName("track-row-annotations-container");
      for (let container of containers) {
        container.classList.remove("annotations-container-no-child-pointer-events");
      }
    }

    resetTrackItemProjectionsStyle() {
      const projections = this.timelineWrapper.querySelectorAll(".track-item-projection");
      for (let projection of projections) {
        projection.style.width = "";
        projection.style.left = "";
        projection.style.top = "5px";
      }
    }

    // Where a same-track move puts an item whose left edge the pointer has at `leftRatio` of a
    // track `trackWidthPx` wide. Either edge snaps to the playhead (see timeline-snap.js), and the
    // whole item, at its original length, stays inside the video: dropping an item grabbed near its
    // right edge close to the start of the track would otherwise put its left edge before 0.
    // Returns the start time to save and the time to show in the player: the snapped edge, or
    // failing that the edge nearest the playhead, since that is the one being lined up.
    placeMovedItem(item, leftRatio, trackWidthPx) {
      const duration = this.video.duration;
      const itemStart = parseFloat(item.dataset["start"]);
      const itemEnd = parseFloat(item.dataset["end"]);
      const itemDuration = Number.isFinite(itemEnd) ? itemEnd - itemStart : 0;
      const hasEnd = itemDuration > 0;
      const maxStartTime = Math.max(0, duration - itemDuration);
      const parkedTime = this.dragPreview ? this.dragPreview.parkedTime : this.video.currentTime;
      const timeToPx = (time) => (time / duration) * trackWidthPx;

      const rawStart = duration * leftRatio;
      // The start time that would put each edge on the playhead; only offered if it fits.
      const snapStarts = [parkedTime, hasEnd ? parkedTime - itemDuration : null];
      const rawEdges = [rawStart, hasEnd ? rawStart + itemDuration : null].map((edge, index) => {
        const snapStart = snapStarts[index];
        const fits = snapStart !== null && snapStart >= 0 && snapStart <= maxStartTime;
        return fits ? timeToPx(edge) : null;
      });
      this.moveSnapIndex = pickSnapEdge(rawEdges, timeToPx(parkedTime), this.moveSnapIndex);

      const snapped = this.moveSnapIndex >= 0;
      const startTime = snapped
        ? snapStarts[this.moveSnapIndex]
        : Math.min(maxStartTime, Math.max(0, rawStart));
      const edges = [startTime, hasEnd ? startTime + itemDuration : null];
      const previewIndex = snapped ? this.moveSnapIndex : nearestEdge(edges.map((edge) => edge === null ? null : timeToPx(edge)), timeToPx(parkedTime));
      return { startTime, previewTime: snapped ? parkedTime : edges[previewIndex], snapped };
    }

    setupItemDragListeners(item) {
      // setup the data stored in the drag event
      item.addEventListener("dragstart", (event) => {
        if (!this.canEditOverlay) {
          event.preventDefault();
          this.promptToCopyOverlay();
          return;
        }
        this.itemBeingDragged = item;
        this.dragGrabOffsetX = event.clientX - item.getBoundingClientRect().left;
        this.resetTrackItemProjectionsStyle();
        this.blockTrackItemPointerEvents();
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("text/html", item.outerHTML);
        event.dataTransfer.setData("text/plain", item.id);
        event.dataTransfer.setDragImage(this.dragGhostImage, 0, 0);
        item.classList.add("is-dragging");
        this.moveSnapIndex = -1;
        this.moveDropStartTime = null;
        this.beginDragPreview();
      });

      // Fires after drop, and also when the drag is abandoned (Escape, or released off the timeline).
      item.addEventListener("dragend", () => {
        this.itemBeingDragged = null;
        item.classList.remove("is-dragging");
        this.allowTrackItemPointerEvents();
        this.moveSnapIndex = -1;
        this.moveDropStartTime = null;
        this.endDragPreview();
      })
    }

    setupItems() {
      const itemsToSetUp = document.querySelectorAll(".track-item[data-setup='false']");
      for (let item of itemsToSetUp) {
        this.setUpItemElevationOnMousedown(item);
        this.setUpItemClickListeners(item);
        this.setupItemDragListeners(item);
        item.dataset["setup"] = "true";
      }
    }

    serializeItemForm(itemForm) {
      return new URLSearchParams(new FormData(itemForm)).toString();
    }

    autoSaveItemForm() {
      const itemForm = document.getElementById("annotation-update-form");
      saveStatus.settle("item-form");
      if (!itemForm) {
        this.saveItemForm = null;
        return;
      }
      this.lastSavedItemFormState = this.serializeItemForm(itemForm);

      let saveInFlight = false;
      let saveQueued = false;

      const save = this.saveItemForm = async () => {
        saveStatus.settle("item-form");
        if (saveInFlight) {
          saveQueued = true;
          return;
        }
        saveInFlight = true;
        try {
          const state = this.serializeItemForm(itemForm);
          if (state === this.lastSavedItemFormState) return;

          // A blur point save in flight is about to give the annotation a new id.
          await this.blurEditor.writes;
          const annotationId = itemForm.dataset["annotationId"];
          const annotationType = itemForm.dataset["annotationType"];

          // Held until the field is fixed; the field is marked invalid and the rig is hidden.
          if (annotationType == "comment" && !readCommentGeometry(itemForm).every(Number.isFinite)) {
            return;
          }

          if (annotationType == "blur") {
            const item = this.timelineWrapper.querySelector(`.track-item[data-annotation-type="blur"][data-annotation-id="${annotationId}"]`);
            const newStart = parseTimeStringToSeconds(itemForm.querySelector("#start_time")?.value);
            const newEnd = parseTimeStringToSeconds(itemForm.querySelector("#end_time")?.value);
            if (item && Number.isFinite(newStart) && Number.isFinite(newEnd) &&
                !this.confirmBlurAnchorPointLoss(item, newStart, newEnd)) {
              itemForm.querySelector("#start_time").value = formatSecondsToString(item.dataset["start"]);
              itemForm.querySelector("#end_time").value = formatSecondsToString(item.dataset["end"]);
              return;
            }
          }

          this.lastSavedItemFormState = state;
          // The form itself, because a deselect while waiting above takes it off the page.
          const updated = await this.updateAnnotation({annotationType, annotationId, autoUpdateForm: false, form: itemForm});
          if (!updated) {
            this.lastSavedItemFormState = null;
            return;
          }
          this.refreshItemFormFromServerState(itemForm, updated);
        } finally {
          saveInFlight = false;
          if (saveQueued) {
            saveQueued = false;
            save();
          }
        }
      };

      itemForm.addEventListener("input", (e) => {
        if (!e.target.name) return;
        if (this.serializeItemForm(itemForm) === this.lastSavedItemFormState) {
          saveStatus.settle("item-form");
        } else {
          saveStatus.wait("item-form");
        }
      });

      itemForm.addEventListener("change", (e) => {
        if (!e.target.name) return;
        save();
      });

      itemForm.addEventListener("submit", (e) => {
        e.preventDefault();
        if (e.submitter?.classList.contains("blur-anchor-point-delete-button")) {
          return;
        }
        save();
      });
    }

    refreshItemFormFromServerState(itemForm, responseData) {
      const annotationType = responseData["annotation_type"];
      const annotationId = responseData["annotation_id"];
      const item = document.getElementById(`${annotationType}-${annotationId}`);
      for (const [fieldId, datasetKey] of [["start_time", "start"], ["end_time", "end"]]) {
        const input = itemForm.querySelector(`#${fieldId}`);
        const stored = item?.dataset[datasetKey];
        if (input && stored !== undefined && input !== document.activeElement) {
          input.value = formatSecondsToString(stored);
        }
      }

      if (annotationType != "blur") return;
      const incoming = createElementFromHTMLString(responseData["form_html"]);
      const rows = incoming?.querySelector("#blur-anchor-points-list");
      const list = document.getElementById("blur-anchor-points-list");
      if (rows && list) list.replaceWith(rows);
      this.blurEditor.syncFromPanel();
    }

    async deleteItem(annotationType, annotationId) {
      if (!window.confirm(`Delete this ${annotationType} item? This cannot be undone.`)) {
        return;
      }

      const response = await saveStatus.fetch(`/annotations/${annotationType}/${annotationId}/delete`, {
        method: "delete",
        headers: {"X-CSRFToken": getCSRFToken()}
      });

      if (!response.ok) {
        displayUserMessage("error", "Failed to delete item!");
        return;
      }

      if(this.typeOfAnnotationInFocus == "blur") {
        this.blurEditor.deselect();
      }
      window.dispatchEvent(this.annotationUpdatedEvent);

      // remove item from panel
      const panelItemToRemove = document.getElementById(`${annotationType}-panel-item-${annotationId}`);
      if (panelItemToRemove) {
        panelItemToRemove.remove();
      } else {
        displayUserMessage("error", "Failed to remove a tool panel item because it could not be found. Try refreshing the page.");
      }

      // remove item from track
      const trackItemToRemove = this.timelineWrapper.querySelector(`.track-item[data-annotation-type="${annotationType}"][data-annotation-id="${annotationId}"]`);
      if (trackItemToRemove) {
        trackItemToRemove.remove();
      } else {
        displayUserMessage("error", "Failed to remove item from its track because it could not be found. Try refreshing the page.");
      }

      // check if right side panel form should be emptied
      const itemForm = document.getElementById("existing-item-form");
      if (itemForm) {
        const itemFormType = itemForm.dataset["annotationType"];
        const itemFormId = itemForm.dataset["annotationId"];
        if (annotationType == itemFormType && annotationId == itemFormId) {
          this.deselectItem();
        }
      }
      this.placeTrackItems();
    }

    async setUpItemFormDeleteButton() {
      const itemForm = document.getElementById("existing-item-form");
      if (!itemForm) {
        return;
      }
      const deleteItemButton = itemForm.querySelector("#annotation-form-delete-button");
      if (!deleteItemButton) {
        return;
      }

      deleteItemButton.addEventListener("click", async (e) => {
        e.preventDefault();
        const annotationType = itemForm.dataset["annotationType"];
        const annotationId = itemForm.dataset["annotationId"];

        await this.deleteItem(annotationType, annotationId);
      });
    }

    setUpItemForm(seekOptions) {
      this.autoSaveItemForm();
      this.setUpItemFormDeleteButton();
      this.changeAnnotationInFocus(seekOptions);
    }

    changeAnnotationInFocus(seekOptions) {
      const previousTypeInFocus = this.typeOfAnnotationInFocus;
      const itemForm = document.getElementById("existing-item-form");
      if (itemForm == null) {
        this.typeOfAnnotationInFocus = null;
        this.blurEditor.deselect();
        this.removeCommentRig();
        return;
      }

      this.typeOfAnnotationInFocus = itemForm.dataset["annotationType"];
      this.annotationIdInFocus = itemForm.dataset["annotationId"];

      if (previousTypeInFocus == "blur") {
        this.blurEditor.deselect();
      }

      if (previousTypeInFocus == "comment" && this.typeOfAnnotationInFocus != "comment") {
        this.removeCommentRig();
      }

      if (this.typeOfAnnotationInFocus == "blur" ) {
        this.blurEditor.select(this.annotationIdInFocus, seekOptions);
      }
    }

    listenForHistoryControls() {
      document.addEventListener("click", (event) => {
        const button = event.target.closest(".annotation-history-button");
        if (!button || button.disabled) {
          return;
        }
        event.preventDefault();
        this.changeAnnotationVersion(button);
      });

      document.addEventListener("keydown", (event) => {
        const target = event.target;
        const isTextEntry = target.matches?.("input, textarea, select, [contenteditable='true']");
        if (isTextEntry || !(event.ctrlKey || event.metaKey) || event.key?.toLowerCase() !== "z") {
          return;
        }

        // An unsaved nudge is the newest edit, so undo drops it and there is nothing to redo. Sending
        // either request instead would let the nudge save on top of the version it lands on.
        if (this.commentNudge.value || this.blurEditor.nudge.value) {
          event.preventDefault();
          if (!event.shiftKey) {
            this._discardCommentNudge();
            this.blurEditor.discardNudge();
          }
          return;
        }

        // Scoped to the open form rather than the document: the shortcut has to act on the
        // annotation the user is looking at, not on whichever toolbar happens to be first.
        const action = event.shiftKey ? "redo" : "undo";
        const button = document.querySelector(
          `#existing-item-form .annotation-history-button[data-history-action="${action}"]:not(:disabled)`
        );
        if (!button) {
          return;
        }
        event.preventDefault();
        this.changeAnnotationVersion(button);
      });
    }

    async changeAnnotationVersion(button) {
      if (this.historyRequestInFlight) {
        return false;
      }
      this.historyRequestInFlight = true;

      try {
        // Undo has to apply to the version a blur point save in flight is about to create, and that
        // save can leave nothing to redo or the user can have moved on to another annotation.
        await this.blurEditor.writes;
        if (button.disabled || !button.isConnected) {
          return false;
        }
        button.disabled = true;
        const response = await savePost(
          button.dataset.historyUrl,
          new URLSearchParams({
            annotation_id: button.dataset.annotationId,
            annotation_type: button.dataset.annotationType,
          }),
          "application/x-www-form-urlencoded"
        );

        if (!response.ok) {
          displayUserMessage("error", `Failed to ${button.dataset.historyAction} item history`);
          if (button.isConnected) {
            button.disabled = false;
          }
          return false;
        }

        const responseData = await response.json();
        window.dispatchEvent(this.annotationUpdatedEvent);
        const applied = this.applyAnnotationVersionResponse(
          responseData,
          button.dataset.annotationId,
          true,
          // Blurs are edited frame by frame, so keep the frame; the blur editor moves the playhead
          // itself if the restored version no longer covers it.
          {seek: responseData.annotation_type !== "blur"},
        );
        if (!applied && button.isConnected) {
          // The version did change on the server, but the timeline could not be updated to show
          // it. Leaving the button disabled would strand the user in a state they cannot undo
          // their way out of.
          button.disabled = false;
        }
        return applied;
      } catch {
        displayUserMessage("error", `Failed to ${button.dataset.historyAction} item history`);
        if (button.isConnected) {
          button.disabled = false;
        }
        return false;
      } finally {
        this.historyRequestInFlight = false;
      }
    }

    replaceAnnotationVersionElements(responseData, previousAnnotationId) {
      const annotationType = responseData.annotation_type;
      const annotationId = String(responseData.annotation_id);
      const trackId = String(responseData.track_id);
      const previousItem = document.getElementById(`${annotationType}-${previousAnnotationId}`);
      const destination = document.querySelector(
        `.track-row[data-track-id="${trackId}"] .track-row-annotations-container`
      );

      if (!destination) {
        displayUserMessage("error", "Could not place the active item version in the timeline");
        return false;
      }

      // A missing previous item is not fatal: the new version still belongs on the timeline, and
      // dropping it would leave the annotation invisible even though the save succeeded.
      const newItem = createElementFromHTMLString(responseData.item_html);
      if (previousItem?.parentElement === destination) {
        previousItem.replaceWith(newItem);
      } else {
        previousItem?.remove();
        destination.appendChild(newItem);
      }

      const previousPanelItem = document.getElementById(
        `${annotationType}-panel-item-${previousAnnotationId}`
      );
      if (previousPanelItem) {
        previousPanelItem.replaceWith(
          createElementFromHTMLString(responseData.panel_item_html)
        );
      }

      this.placeTrackItems();
      return annotationId;
    }

    syncOpenFormToVersion(responseData, previousAnnotationId) {
      const itemForm = document.getElementById("existing-item-form");
      const updateForm = document.getElementById("annotation-update-form");
      if (!itemForm || !updateForm) {
        return false;
      }

      if (String(itemForm.dataset.annotationId) !== String(previousAnnotationId)) {
        return false;
      }

      const annotationType = responseData.annotation_type;
      const annotationId = String(responseData.annotation_id);
      // Asked of the rig rather than of the player's box, which is why this no longer has to wait:
      // the rig is this module's own element and outlives the save, so whether controls were on
      // screen is a fact already in hand instead of one the player's next reload decides.
      const hadCommentRig =
        annotationType == "comment" &&
        this.commentRigAnnotationId === String(previousAnnotationId);

      itemForm.dataset.annotationId = annotationId;
      updateForm.dataset.annotationId = annotationId;
      this.annotationIdInFocus = annotationId;

      const renderedToolbar = responseData.form_html
        ? createElementFromHTMLString(responseData.form_html).querySelector(".undo-redo-toolbar")
        : null;
      const currentToolbar = itemForm.querySelector(".undo-redo-toolbar");
      if (renderedToolbar && currentToolbar) {
        currentToolbar.replaceWith(renderedToolbar);
      } else if (currentToolbar) {
        // Blur anchor point saves reply without a form, so the existing buttons are repointed.
        for (const button of currentToolbar.querySelectorAll(".annotation-history-button")) {
          button.dataset.annotationId = annotationId;
          button.disabled = !responseData[`can_${button.dataset.historyAction}`];
        }
      }

      if (annotationType == "blur") {
        this.blurEditor.retarget(annotationId);
      }
      if (hadCommentRig) {
        this.presentCommentBoxPositionAndSizeControls(annotationId);
      }
      return true;
    }

    applyAnnotationVersionResponse(responseData, previousAnnotationId, replaceForm, {seek = replaceForm, seekOptions} = {}) {
      const placed = this.replaceAnnotationVersionElements(
        responseData,
        previousAnnotationId,
      );

      const annotationType = responseData.annotation_type;
      const annotationId = String(responseData.annotation_id);
      const detailForm = document.getElementById("detail-form");
      // A save can land after the user has deselected or moved to another item, and that
      // newer selection has to keep its highlight.
      const formShowsThisItem = replaceForm || this.syncOpenFormToVersion(responseData, previousAnnotationId);
      if (replaceForm) {
        detailForm.innerHTML = responseData.form_html;
        this.setUpLoadedItemForm(annotationType, annotationId, seekOptions);
      }

      if (!placed) {
        return false;
      }
      if (formShowsThisItem) {
        this.markItemAsActive(annotationType, annotationId, {navigate: replaceForm, seek, seekOptions});
      }
      return true;
    }

    // `seek: false` leaves the player where it is instead of jumping to the item's start. Timeline
    // drags use it: the playhead goes back to where the user parked it (see beginDragPreview).
    async updateAnnotation({annotationType, annotationId, name=undefined, description=undefined, startTime=undefined, endTime=undefined, trackId=undefined, isFromItem=false, autoUpdateForm=true, seek=autoUpdateForm, form=document.getElementById("annotation-update-form")}) {

      let requestBody, contentType;
      if (isFromItem) {
        requestBody = JSON.stringify({
          "annotation_name": name,
          "description": description,
          "start_time": startTime,
          "end_time": endTime,
          "track_id": trackId,
        });
        contentType = "application/json";
      } else {
        const formData = new FormData(form);
        requestBody = {};
        for (let pair of formData.entries()) {
          const key = pair[0];
          const value = pair[1];
          requestBody[key] = value;
        }
        requestBody = JSON.stringify(requestBody);
        contentType = "application/json";
      }

      const response = await savePost(
        `/content/${this.contentId}/annotations/${annotationType}/${annotationId}/update/`,
        requestBody,
        contentType
      );

      if (!response.ok) {
        if (response.status === 403) {
          this.promptToCopyOverlay();
        } else {
          displayUserMessage("error", "An error occurred while updating an item");
        }
        return false;
      }

      const responseData = await response.json();
      window.dispatchEvent(this.annotationUpdatedEvent);
      // An item dragged in the timeline stays under the pointer.
      const seekOptions = {preserveTimelineScroll: isFromItem};
      this.applyAnnotationVersionResponse(responseData, annotationId, autoUpdateForm, {seek, seekOptions});
      return responseData;
    }

    async triggerSave(state) {
        const item = state.item;
        const annotationType = item.dataset["annotationType"];
        const annotationId = item.dataset["annotationId"];

        const stateTypeIsUnknown = state.type !== "resize" && state.type !== "drag";
        const startAndEndTimesAreUnknown = !item.style.left || item.style.left == '' || !item.style.width || item.style.width == '';

        if (stateTypeIsUnknown) {
          displayUserMessage("warning", "Unable to save the item change. The item may have been deleted. The item has been restored to its original position.");
        }

        if (startAndEndTimesAreUnknown) {
          displayUserMessage("warning", "Unable to save the item change. The start and/or end times could not be determined; was the item deleted? The item has been restored to its original position.");
        }

        if (stateTypeIsUnknown || startAndEndTimesAreUnknown) {
          // Revert on error
          item.style.left = `${state.originalLeft}%`;
          item.style.width = `${state.originalWidth}%`;
          item.dataset.deltaLeft = '0';
          item.dataset.deltaWidth = '0';
          return;
        }

        const leftAsDecimal = convertPercentStringToDecimal(item.style.left)
        if (isNaN(leftAsDecimal)) {
          displayUserMessage("warning", "The item could not be saved because its left position is in an invalid format. Try refreshing the page.");
          return;
        }
        let newStartTime = leftAsDecimal * this.duration;
        const widthAsDecimal = convertPercentStringToDecimal(item.style.width)
        if (isNaN(widthAsDecimal)) {
          displayUserMessage("warning", "The item could not be saved because its right position is in an invalid format. Try refreshing the page.");
          return;
        }
        let newEndTime = (leftAsDecimal + widthAsDecimal) * this.duration;
        // An edge snapped to the playhead saves the playhead's exact time rather than a round trip
        // through the item's percentage position.
        if (state.snapped) {
          if (state.isLeft) {
            newStartTime = state.parkedTime;
          } else {
            newEndTime = state.parkedTime;
          }
        }

        if (!this.confirmBlurAnchorPointLoss(item, newStartTime, newEndTime)) {
          item.dataset.deltaLeft = '0';
          item.dataset.deltaWidth = '0';
          this.placeTrackItems();
          return;
        }

        const saved = await this.updateAnnotation({annotationType, annotationId, startTime: newStartTime, endTime: newEndTime, isFromItem: true, seek: false});
        if (!saved) {
          item.dataset.deltaLeft = '0';
          item.dataset.deltaWidth = '0';
          this.placeTrackItems();
        }
    }

    countBlurAnchorPointsLost(item, newStart, newEnd) {
      if (item.dataset["annotationType"] !== "blur") return 0;
      const oldStart = parseFloat(item.dataset["start"]);
      const oldEnd = parseFloat(item.dataset["end"]);
      const blurAnchorPointDots = item.querySelectorAll(".blur-anchor-point-dot");
      const times = [oldStart, ...Array.from(blurAnchorPointDots, (blurAnchorPointDot) => parseFloat(blurAnchorPointDot.dataset["blurAnchorPointTime"]))];
      return blurAnchorPointsLostByRetiming(times, oldStart, oldEnd, newStart, newEnd);
    }

    confirmBlurAnchorPointLoss(item, newStart, newEnd) {
      const lost = this.countBlurAnchorPointsLost(item, newStart, newEnd);
      if (lost === 0) return true;
      const subject = lost === 1 ? "1 blur anchor point falls" : `${lost} blur anchor points fall`;
      return window.confirm(`${subject} outside the new time range and will be removed. Continue?`);
    }

    setUpCommentChangeListeners(formElement) {
      const itemForm = formElement.querySelector("#existing-item-form");
      const fontSizeInput = formElement.querySelector("#font-size");
      function getCommentBoxOrWriteError() {
        const annotationId = itemForm.dataset["annotationId"];
        const commentTextBox = document.getElementById("comment-text-box-" + annotationId);
        if (!commentTextBox) {
          displayUserMessage("warning", "Could not set up comment item because it could not be found. If you believe this is an error, try refreshing the page.");
          return undefined;
        }
        return commentTextBox;
      }
      let updateTimerId;
      const update = () => {
        clearTimeout(updateTimerId);
        updateTimerId = setTimeout(() => {
          if (!itemForm.isConnected) {
            saveStatus.settle("item-form");
            return;
          }
          this.saveItemForm?.();
        }, 250);
      }

      // handle font size change
      fontSizeInput.addEventListener("input", () => {
        const commentTextBox = getCommentBoxOrWriteError();
        if (!commentTextBox) return;

        const newFontSize = fontSizeInput.value;
        if (newFontSize != undefined && newFontSize != '') {
          commentTextBox.style.fontSize = newFontSize + 'rem';
          update();
        }
      });

      // handle font color change
      const fontColorInput = itemForm.querySelector("#font-color");
      setUpColorCombobox(fontColorInput);
      fontColorInput.addEventListener("input", () => {
        const commentTextBox = getCommentBoxOrWriteError();
        if (!commentTextBox) return;

        if (isHexColor(fontColorInput.value)) {
          commentTextBox.style.color = "#" + fontColorInput.value;
          update();
        }
      });

      const repaintFromForm = () => {
        const values = readCommentGeometry(itemForm);
        COMMENT_GEOMETRY_FIELDS.forEach((field, i) => {
          itemForm.querySelector(`#comment-${field}`)
            ?.setAttribute("aria-invalid", String(!Number.isFinite(values[i])));
        });
        this._restoreCommentRig();
        update();
      };
      for (const field of COMMENT_GEOMETRY_FIELDS) {
        itemForm.querySelector(`#comment-${field}`)?.addEventListener("input", repaintFromForm);
      }
    }

    removeCommentRig() {
      this.commentNudge.discard();
      this.commentGesture?.cancel();
      this.commentRig?.remove();
      this.commentRig = null;
      this.commentRigAnnotationId = null;
      this.commentRigWindow = null;
      this.commentBoxObserver.disconnect();
      this.observedCommentBox = null;
    }

    _saveCommentRect(rect) {
      const updateForm = document.getElementById("annotation-update-form");
      if (!updateForm) return;
      const annotationId = updateForm.dataset["annotationId"];
      if (this.commentRigAnnotationId !== String(annotationId)) return;

      const inputs = COMMENT_GEOMETRY_FIELDS.map((field) => [field, updateForm.querySelector(`#comment-${field}`)]);
      if (inputs.some(([, input]) => !input)) {
        displayUserMessage("warning", "Check that the comment item's update fields are correct. If they are not, try refreshing the page.");
        return;
      }
      for (const [field, input] of inputs) input.value = rect[field].toFixed(2);

      this.updateAnnotation({annotationType:"comment", annotationId});
    }

    _ensureCommentRig() {
      if (this.commentRig?.isConnected) return this.commentRig;

      const rig = createRig({
        id: "comment-edit-rig",
        label: "Comment box",
        title: "Drag to move, side handles to resize. Arrow keys nudge (Shift for bigger steps).",
        keyShortcuts: "ArrowUp ArrowDown ArrowLeft ArrowRight",
        // Only the side grips: the height follows the text.
        handles: ["w", "e"],
        handleClass: "comment-rig-handle",
      });
      rig.addEventListener("pointerdown", (event) => this._onCommentRigPointerDown(event));
      rig.addEventListener("keydown", (event) => this._onCommentRigKeyDown(event));
      // Written as soon as focus leaves rather than after the delay, because leaving usually means
      // selecting something else, and the form the nudge saves through goes with the selection.
      rig.addEventListener("focusout", () => this.commentNudge.flush());

      this.annotationBox.appendChild(rig);
      this.commentRig = rig;
      return rig;
    }

    _onCommentRigPointerDown(event) {
      if (event.button !== 0) return;
      // A gesture started on top of a nudge carries it along and writes it on release.
      const origin = this.commentNudge.value ?? this._commentRigRect();
      if (!origin) return;

      const done = () => {
        this.commentGesture = null;
      };
      const gesture = beginRectGesture(event, {
        frame: this.annotationBox.getBoundingClientRect(),
        origin,
        handleName: event.target.closest(".comment-rig-handle")?.dataset["handle"],
        limits: COMMENT_CLAMP_LIMITS,
        onPaint: (rect) => this._paintComment(rect),
        onCommit: (rect) => {
          done();
          this._saveCommentRect(rect);
        },
        onCancel: () => {
          done();
          this._restoreCommentRig();
        },
      });
      if (!gesture) return;
      this.commentNudge.discard();
      this.commentGesture = gesture;
    }

    _onCommentRigKeyDown(event) {
      if (event.altKey || event.ctrlKey || event.metaKey) return;
      const delta = nudgeDelta(event);
      if (delta) {
        const origin = this.commentNudge.value ?? this._commentRigRect();
        if (!origin || this.commentRig.hidden) return;
        const rect = clampRect(
          {...origin, x: origin.x + delta.dx, y: origin.y + delta.dy},
          COMMENT_CLAMP_LIMITS,
        );
        this._paintComment(rect);
        this.commentNudge.hold(rect);
      } else if (event.key === "Enter") {
        this.commentNudge.flush();
      } else if (event.key === "Escape") {
        this._discardCommentNudge();
        this.commentRig.blur();
      } else {
        return;
      }
      // The player binds these keys from a listener on `document`.
      event.preventDefault();
      event.stopPropagation();
    }

    /** Drop an unsaved nudge and repaint from the form. */
    _discardCommentNudge() {
      if (!this.commentNudge.value) return;
      this.commentNudge.discard();
      this._restoreCommentRig();
    }

    _commentBox() {
      return document.getElementById("comment-text-box-" + this.commentRigAnnotationId);
    }

    _commentBoxHeight(box) {
      const frameHeight = this.annotationBox.getBoundingClientRect().height;
      if (!(frameHeight > 0)) return null;
      return box.getBoundingClientRect().height / frameHeight * 100;
    }

    _observeCommentBox(box) {
      if (box === this.observedCommentBox) return;
      this.commentBoxObserver.disconnect();
      if (box) this.commentBoxObserver.observe(box);
      this.observedCommentBox = box;
    }

    // The player's box only learns the stored geometry, so a drag, nudge or typed value is
    // previewed by writing the box directly.
    _paintComment(rect) {
      const rig = this._ensureCommentRig();
      const box = this._commentBox();
      if (box) {
        box.style.left = `${rect.x}%`;
        box.style.top = `${rect.y}%`;
        box.style.width = `${rect.width}%`;
      }
      // Measured after the width is written, since the width is what reflows the text.
      const height = box ? this._commentBoxHeight(box) : null;
      applyRect(rig, {...rect, height: height ?? rect.height});
    }

    // The form's x/y/width, clamped as the server clamps them, with the height the player's box
    // has at that width. Null until the box is drawn.
    _commentRigRect() {
      const updateForm = document.getElementById("annotation-update-form");
      if (!updateForm) return null;
      const [x, y, width] = readCommentGeometry(updateForm);
      if (![x, y, width].every(Number.isFinite)) return null;
      const box = this._commentBox();
      this._observeCommentBox(box);
      const height = box ? this._commentBoxHeight(box) : null;
      if (height === null) return null;
      // Clamped as a box of no height, as the server does: the player draws it at the stored y.
      const clamped = clampRect({x, y, width, height: 0}, COMMENT_CLAMP_LIMITS);
      return {...clamped, height};
    }

    _readCommentWindow(annotationId) {
      const item = this.timelineWrapper?.querySelector(
        `.track-item[data-annotation-type="comment"][data-annotation-id="${annotationId}"]`,
      );
      const start = parseFloat(item?.dataset["start"]);
      const end = parseFloat(item?.dataset["end"]);
      this.commentRigWindow =
        Number.isFinite(start) && Number.isFinite(end) ? {start, end} : null;
    }

    presentCommentBoxPositionAndSizeControls(annotationId) {
      this.commentRigAnnotationId = String(annotationId);
      this._readCommentWindow(this.commentRigAnnotationId);
      this.renderCommentRig();
    }

    renderCommentRig() {
      if (!this.commentRigAnnotationId || this.commentGesture || this.commentNudge.value) return;
      const rig = this._ensureCommentRig();
      const rect = this._commentRigRect();
      const time = this.video.currentTime;
      const range = this.commentRigWindow;
      const inRange = range !== null && time >= range.start && time < range.end;
      rig.hidden = !inRange || rect === null;
      if (!rig.hidden) applyRect(rig, rect);
    }

    // Puts the rig and the player's box back on the form's geometry after a preview.
    _restoreCommentRig() {
      this.renderCommentRig();
      const rect = this._commentRigRect();
      if (rect && this.commentRig && !this.commentRig.hidden) this._paintComment(rect);
    }

    setUpLoadedItemForm(annotationType, annotationId, seekOptions) {
      const detailForm = document.getElementById("detail-form");
      this.setUpItemForm(seekOptions);
      if (annotationType == "comment") {
        this.setUpCommentChangeListeners(detailForm);
        this.presentCommentBoxPositionAndSizeControls(annotationId);
      }
      else if (annotationType == "clip") {
        // set up the next/previous clip buttons each time the form is generated
        function handleClipChange(isAdvancing) {
          // use 1 to advance forward, -1 to advance backward
          const advanceValue = isAdvancing ? 1 : -1;

          // The panel list is in creation order, so order by timeline position instead.
          const clipIds = [...document.querySelectorAll('.track-item[data-annotation-type="clip"]')]
            .sort((a, b) => parseFloat(a.dataset["start"]) - parseFloat(b.dataset["start"]))
            .map((item) => item.dataset["annotationId"]);
          const clipLen = clipIds.length;
          const currentIndex = clipIds.findIndex((id) => id == annotationId);

          if (currentIndex === -1) {
            displayUserMessage("error", "Failed to find the requested clip; was it deleted? Try refreshing the page.");
            return;
          }

          // wrap around at either end of the timeline
          const nextId = clipIds[(currentIndex + advanceValue + clipLen) % clipLen];
          const clipList = document.getElementById("clip-annotation-items-list");
          clipList.querySelector(`[data-annotation-id="${nextId}"]`)?.click();
        }
        const nextClipButton = document.getElementById("next-clip-button");
        if (nextClipButton) {
          nextClipButton.addEventListener("click", () => handleClipChange(true));
        }
        const lastClipButton = document.getElementById("last-clip-button");
        if (lastClipButton) {
          lastClipButton.addEventListener("click", () => handleClipChange(false));
        }
      }
    }

    async getItemFormDetails(annotationType, annotationId, contentId, seekOptions) {
      const response = await fetch(`/annotations/${annotationType}/${annotationId}/form/?content_id=${contentId}`, {
        method: "GET"
      });
      if (!response.ok) {
        if (response.status === 403) {
          displayUserMessage("warning", "You do not have permission to view this item.");
        } else {
          displayUserMessage("error", "Failed to load the item detail form");
        }
        return false;
      }
      const detailForm = document.getElementById("detail-form");
      detailForm.innerHTML = await response.text();
      this.setUpLoadedItemForm(annotationType, annotationId, seekOptions);
      return true;
    }

    markItemAsActive(annotationType, annotationId, {navigate = true, seek = navigate, seekOptions} = {}) {
      if (!annotationType || !annotationId) {
        displayUserMessage("error", "The item you tried to select is invalid. Please refresh the page.");
        return;
      }

      // handle panel item style
      const activePanelItemClass = "active-panel-item";
      const itemListExpansionClass = "annotation-type-list-expanded";
      const arrowRotationClass = "annotation-header-arrow-rotated";
      const thisPanelItem = document.getElementById(`${annotationType}-panel-item-${annotationId}`);

      if (!thisPanelItem) {
        displayUserMessage("error", "The item you tried to select cannot be found in the tool panel. Please refresh the page.");
        return;
      }

      const activePanelItems = document.getElementsByClassName(activePanelItemClass);
      for (let activePanelItem of activePanelItems) {
        const activePanelItemType = activePanelItem.dataset["annotationType"];
        const panelTypeClassToDisable = `${activePanelItemType}-list-item-wrapper-selected`;
        activePanelItem.classList.remove(panelTypeClassToDisable, activePanelItemClass);
        // we want to collapse the item panel if the new active item is not the same type as the old one.
        if (activePanelItemType != annotationType) {
          const parentItemList = activePanelItem.closest(".annotation-type-list");
          if(parentItemList) {
            parentItemList.classList.remove(itemListExpansionClass);
          }
          const annotationGroupWrapper = activePanelItem.closest(".annotation-type-wrapper");
          const groupWrapperArrow = annotationGroupWrapper.querySelector(".annotation-type-header-arrow");
          groupWrapperArrow.classList.remove(arrowRotationClass);
        }
      }

      // we are ready to add the active item's style
      thisPanelItem.classList.add(`${annotationType}-list-item-wrapper-selected`, activePanelItemClass);
      const thisItemList = thisPanelItem.closest(".annotation-type-list");
      thisItemList.classList.add(itemListExpansionClass);
      const thisGroupWrapper = thisPanelItem.closest(".annotation-type-wrapper");
      const thisGroupArrow = thisGroupWrapper.querySelector(".annotation-type-header-arrow");
      thisGroupArrow.classList.add(arrowRotationClass);
      if (navigate) {
        thisPanelItem.scrollIntoView({behavior: "smooth", block: "nearest"});
      }

      // handle track item style
      const activeTrackItemCSSClass = "active-track-item";
      // first turn off styling of current active element
      const currentActiveTrackItem = this.timelineWrapper.querySelector(`.${activeTrackItemCSSClass}`);
      if (currentActiveTrackItem) {
        currentActiveTrackItem.classList.remove(activeTrackItemCSSClass);
      }

      const trackItem = this.timelineWrapper.querySelector(`.track-item[data-annotation-type="${annotationType}"][data-annotation-id="${annotationId}"]`);
      if (!trackItem) {
        displayUserMessage("error", "The item you tried to select cannot be found in the timeline tracks; it may have been deleted. Please refresh the page.");
        return;
      }
      trackItem.classList.add(activeTrackItemCSSClass);

      if (!navigate) {
        return;
      }

      const parentTrackRow = trackItem.closest(".track-row");
      if (parentTrackRow) {
        this.setActiveTrack(parentTrackRow.dataset["trackId"]);
      }

      // skip to start of this annotation in video
      const startTime = Number(trackItem.dataset["start"]);
      if (seek && startTime && !isNaN(startTime)) {
        window.videoPlayer.seekMediaTo(startTime, seekOptions);
      }
    }

    deselectItem() {
      // The form is about to be replaced, so any edit it was holding for autosave goes with it.
      saveStatus.settle("item-form");
      if (!document.getElementById("existing-item-form")) {
        return;
      }

      // querySelectorAll returns a static list. getElementsByClassName's list is live, so removing
      // the class mid-loop would drop items from it and skip some.
      for (let panelItem of document.querySelectorAll(".active-panel-item")) {
        const annotationType = panelItem.dataset["annotationType"];
        panelItem.classList.remove(`${annotationType}-list-item-wrapper-selected`, "active-panel-item");
      }
      this.timelineWrapper.querySelector(".active-track-item")?.classList.remove("active-track-item");

      document.getElementById("detail-form").innerHTML = this.itemFormPlaceholderHTML;
      this.setUpItemForm();
    }

    watchForClickOnEmptySpace() {
      // Matched against the click target itself, so clicks on items, buttons, menus, and
      // dialogs nested inside these containers keep their own behavior.
      const emptySpaceSelector = [
        ".track-row-annotations-container",
        ".timeline-track-row-right",
        "#editor-annotation-panel",
        "#annotation-groups-wrapper",
        ".annotation-type-wrapper",
        ".annotation-type-list",
        ".annotation-items-list",
      ].join(", ");
      document.addEventListener("click", (e) => {
        if (e.target.matches(emptySpaceSelector)) {
          this.deselectItem();
        }
      });
    }

    watchForEscapeToDeselect() {
      document.addEventListener("keydown", (e) => {
        // Anything else that uses Escape (menus, comboboxes, rigs) handles it first and calls
        // preventDefault(), so it closes that thing instead of also deselecting. New Escape
        // handlers should do the same rather than being added to the checks below.
        if (e.key !== "Escape" || e.defaultPrevented) {
          return;
        }
        // Escape already means "cancel this edit" in text fields and "close" in dialogs.
        const isTextEntry = e.target.matches?.("input, textarea, select, [contenteditable='true']");
        if (isTextEntry || document.querySelector("dialog[open]")) {
          return;
        }
        // Mid-gesture, Escape abandons the gesture; BlurEditor's handler for that runs after this one.
        if (this.blurEditor.gesture || this.commentRigDragging || this.dragState || this.isDragging) {
          return;
        }
        this.deselectItem();
      });
    }

    setUpPanelItemClickListeners() {
      const annotationPanelItems = document.getElementsByClassName("panel-item");
      for (let panelItem of annotationPanelItems) {
        this.setUpItemClickListeners(panelItem);
      }
    }

    setUpAnnotationPanelClickListeners() {
      // in place overlay name edit click listener
      const overlayTitleWrapper = document.getElementById("overlay-title-wrapper");
      if (!overlayTitleWrapper) {
        displayUserMessage("warning", "Cannot find the overlay title element. You won't be able to change this overlay's title using the in place title editor.");
        return;
      }
      const overlayId = overlayTitleWrapper.dataset["overlayId"];
      const overlayNameEl = document.getElementById("overlay-title");
      const editButton = document.getElementById("overlay-edit-button");
      const overlayNameInput = document.getElementById("overlay-title-input");
      // these elements aren't created if the user doesn't have edit permissions
      if (!editButton || !overlayNameInput) {
        return;
      }
      let originalNameValue = overlayNameEl.innerText;

      function displayEdit() {
        editButton.classList.add("hidden");
        overlayNameEl.classList.add("hidden");
        overlayNameInput.classList.remove("hidden");
        overlayNameInput.select();
      }

      function displayText(newText) {
        overlayNameInput.classList.add("hidden");
        overlayNameInput.value = newText;
        overlayNameEl.innerText = newText;
        editButton.classList.remove("hidden");
        overlayNameEl.classList.remove("hidden");
      }

      editButton.addEventListener("click", () => {
        originalNameValue = overlayNameEl.innerText;
        displayEdit();
      });

      overlayNameInput.addEventListener("keydown", async (e) => {
        if (e.key == "Enter") {
          const payload = overlayNameInput.value.trim();
          if (!payload) {
            displayText(originalNameValue);
            return;
          }
          const response = await savePost(
            `/overlay/${overlayId}/update-name/`,
            JSON.stringify({name: payload})
          );
          if (response.ok) {
            displayText(payload);
          } else {
            displayText(originalNameValue);
            displayUserMessage(
              "error",
              await failedResponseMessage(response, "Failed to update overlay name")
            );
          }
        }
        else if (e.key == "Escape") {
          displayText(originalNameValue);
        }
      });

      // panel item group entry click listeners
      const annotationPanelGroupHeaders = document.getElementsByClassName("annotation-type-header");
      const panelLists = document.getElementsByClassName("annotation-type-list");
      const panelArrows = document.getElementsByClassName("annotation-type-header-arrow");
      for (let panel of annotationPanelGroupHeaders) {
        const thisPanelList = panel.parentElement.querySelector(".annotation-type-list");
        const listClassName = "annotation-type-list-expanded";
        const thisPanelArrow = panel.querySelector(".annotation-type-header-arrow");
        const arrowClassName = "annotation-header-arrow-rotated";
        panel.addEventListener("click", () => {
          if (thisPanelList.className.includes(listClassName)) {
            thisPanelList.classList.remove(listClassName)
            thisPanelArrow.classList.remove(arrowClassName)
          }
          else {
            for (const arrow of panelArrows) {
              arrow.classList.remove(arrowClassName);
            }
            for (const panelList of panelLists) {
              panelList.classList.remove(listClassName);
            }
            thisPanelArrow.classList.add(arrowClassName);
            thisPanelList.classList.add(listClassName);
          }
        });
      }
    }

    adjustScrubberHeight() {
      const scrubberContainer = document.getElementById("timeline-row-ticks-and-scrubbers");
      const trackRows = document.getElementsByClassName("track-row")
      const scrubberContainerDim = scrubberContainer.getBoundingClientRect();
      const topOfScrubber = scrubberContainerDim.top;
      let bottomOfBottomTrack = scrubberContainerDim.bottom;
      for (let trackRow of trackRows) {
        const trackRowDim = trackRow.getBoundingClientRect();
        if (bottomOfBottomTrack < trackRowDim.bottom) {
          bottomOfBottomTrack = trackRowDim.bottom;
        }
      }
      const scrubbers = document.getElementsByClassName("vertical-scrubber");
      const newScrubberHeight = (bottomOfBottomTrack - topOfScrubber) + "px";
      for (let scrubber of scrubbers) {
        scrubber.style.height = newScrubberHeight;
      }
    }

    /* TRACK EVENT WATCHERS AND HANDLERS */
    setupTracks() {
      const trackRows = document.getElementsByClassName("track-row");
      for (let trackRow of trackRows) {
        this.setupTrackWatchers(trackRow);
      }

      const trackRowAnnotationContainers = document.getElementsByClassName("track-row-annotations-container");
      for (let annotationContainer of trackRowAnnotationContainers) {
        this.setupTrackDragListeners(annotationContainer);
      }
    }

    setupTrackDragListeners(annotationContainer) {
      // set up dragover behavior
      const timelineRow = annotationContainer.closest(".timeline-row");
      const thisContainerTrackId = timelineRow.dataset["trackId"];
      const projectionEl = document.createElement("div");
      projectionEl.classList.add("track-item-projection");
      projectionEl.style.visibility = "hidden";
      annotationContainer.appendChild(projectionEl);
      annotationContainer.addEventListener("dragenter", () => {
        projectionEl.style.visibility = "visible";
      });

      annotationContainer.addEventListener("dragover", (event) => {
        event.preventDefault();
        event.dataTransfer.dropEffect = "move";
        if (!this.itemBeingDragged) {
          console.error("No item is being dragged!");
          return;
        }
        const itemOriginalTrackId = this.itemBeingDragged.dataset["originalTrackId"];
        // Pause items have no `style.width` (they render at a content-driven,
        // shrink-to-fit size - see placeTrackItems), so fall back to their
        // actual rendered width to keep the drag shadow the same size as the
        // item being dragged.
        projectionEl.style.width = this.itemBeingDragged.style.width || `${this.itemBeingDragged.getBoundingClientRect().width}px`;
        if (itemOriginalTrackId == thisContainerTrackId) {
          // show the projection moving in concert with the mouse (with offset)
          const containerDim = annotationContainer.getBoundingClientRect();
          const newLeftRatio = (event.clientX - this.dragGrabOffsetX - containerDim.left) / containerDim.width;
          const { startTime, previewTime, snapped } = this.placeMovedItem(this.itemBeingDragged, newLeftRatio, containerDim.width);
          this.moveDropStartTime = startTime;
          this.showDragPreview(previewTime, snapped);
          projectionEl.style.left = (startTime / this.video.duration * 100) + '%';
          projectionEl.style.top = this.itemBeingDragged.style.top;
        }
        else {
          // show the projection statically placed with same position as itemBeingDragged.
          this.moveSnapIndex = -1;
          this.moveDropStartTime = null;
          this.showDragPreview(parseFloat(this.itemBeingDragged.dataset["start"]), false);
          projectionEl.style.left = this.itemBeingDragged.style.left;
        }
      });

      annotationContainer.addEventListener("dragleave", (event) => {
        // check if executing on self or on this annotationContainer
        const fromItem = event.fromElement?.closest(".track-item");
        if (fromItem?.id == this.itemBeingDragged.id || event?.fromElement == annotationContainer) {
          return;
        }
        projectionEl.style.visibility = "hidden";
      });

      // set up drop behavior, should reject anything that isn't a trackItem
      const itemIdRegEx = new RegExp("[a-z]+-[0-9]+");
      annotationContainer.addEventListener("drop", async (event) => {
        event.preventDefault();
        this.itemBeingDragged = null;
        projectionEl.style.visibility = "hidden";
        const itemId = event.dataTransfer.getData("text");
        if (!itemId || !itemIdRegEx.test(itemId)) {
          return;
        }
        const originalItem = document.getElementById(itemId);

        const trackRowParent = event.target.closest(".track-row");
        const trackId = trackRowParent.dataset["trackId"];
        const originalTrackId = originalItem.dataset["originalTrackId"];
        const annotationType = originalItem.dataset["annotationType"];
        const annotationId = originalItem.dataset["annotationId"];
        const originalStartTime = parseFloat(originalItem.dataset["start"]);
        let originalEndTime;
        if (originalItem.dataset["end"]) {
          originalEndTime = parseFloat(originalItem.dataset["end"]);
        }
        if (trackId != originalTrackId) {
          // transfer item to new track
          await this.updateAnnotation({annotationType, annotationId, "isFromItem": true, "trackId": trackId, "startTime": originalStartTime, "endTime": originalEndTime, seek: false});
        } else {
          // move item to new position within same track (with offset), where the last dragover
          // placed it, snap included
          const itemDuration = originalEndTime ? originalEndTime - originalStartTime : 0;
          let startTime = this.moveDropStartTime;
          if (startTime === null) {
            const containerDim = annotationContainer.getBoundingClientRect();
            const newLeftRatio = (event.clientX - this.dragGrabOffsetX - containerDim.left) / containerDim.width;
            startTime = this.placeMovedItem(originalItem, newLeftRatio, containerDim.width).startTime;
          }
          let endTime;
          if (originalEndTime) {
            endTime = startTime + itemDuration;
          }
          // The dropped item is replaced from the response rather than from the drag payload:
          // applyAnnotationVersionResponse renders the new version, moves it to the destination
          // track, and marks it active.
          await this.updateAnnotation({annotationType, annotationId, "isFromItem": true, "startTime": startTime, "endTime": endTime, seek: false});
        }
      });
    }

    // use this method to apply all relevant watchers (event listeners) to
    // tracks that are new to the DOM.
    setupTrackWatchers(trackRootElement) {
      setupMultiOptionMenu(trackRootElement);
      setupInPlaceFieldEdit(
        trackRootElement.querySelector(".timeline-track-name-wrapper"),
        `/track/${trackRootElement.dataset.trackId}/update-name/`,
        {
          onSuccess: async (response) => {
            const jsonData = await response.json();
            this.replaceTracksWithNewHTML(jsonData["tracks_html"]);
            this.updateTracks();
            this.placeTrackItems();
          },
          fetchImpl: saveFetch,
          button: trackRootElement.querySelector(".track-menu-rename"),
        },
      );
      this.watchForTrackMovement(trackRootElement);
      this.watchForTrackDelete(trackRootElement);
      this.watchForTrackActivation(trackRootElement);
    }

    watchForTrackActivation(trackRootElement) {
      const trackId = trackRootElement.dataset["trackId"];
      trackRootElement.addEventListener("click", () => this.setActiveTrack(trackId));
    }

    replaceTracksWithNewHTML(newTracksHTML) {
      // remove old tracks
      const trackRows = document.getElementsByClassName("track-row");

      for (let i = trackRows.length - 1; i >= 0; i--) {
        trackRows[i].remove();
      }

      // place new tracks in appropriate positions
      const timelineZoomRow = document.getElementById("timeline-new-track-and-zoom-row");
      for (let newTrackHTML of newTracksHTML) {
        const trackParentNode = createElementFromHTMLString(newTrackHTML);
        this.setupTrackWatchers(trackParentNode);
        this.timelineWrapper.insertBefore(trackParentNode, timelineZoomRow);
        const annotationContainer = trackParentNode.querySelector(".track-row-annotations-container");
        this.setupTrackDragListeners(annotationContainer);
      }
      // New rows start scrolled to the beginning.
      this.scrollTracksToPoint(this.timelineScrollLeft);
    }

    /* track delete */
    async deleteTrack(e) {
      const trackRow = e.target.closest(".track-row");
      const trackId = trackRow.dataset["trackId"];
      const trackItems = Array.from(trackRow.querySelectorAll(".track-item"));
      const itemCount = trackItems.length;
      if (itemCount > 0) {
        const items = itemCount === 1 ? "1 item" : `${itemCount} items`;
        const message = `Delete track "${trackRow.querySelector(".track-name").innerText}" and its ${items}? This cannot be undone.`;
        if (!window.confirm(message)) {
          return;
        }
      }
      const trackDeleteResponse = await saveStatus.fetch(`/track/${trackId}/delete/`, {
        method: "delete",
        headers: {
          "X-CSRFToken": getCSRFToken(),
          "Content-Type": "application/json"
        }
      });

      if (!trackDeleteResponse.ok) {
        displayUserMessage("error", "Failed to delete track");
        return;
      }
      // Only change the page after the server has confirmed the delete.
      const jsonData = await trackDeleteResponse.json();
      window.dispatchEvent(this.annotationUpdatedEvent);

      // The annotation panel lists the same items as the tracks, but it is not
      // redrawn with the tracks. Remove the deleted items from it here so the two stay in sync.
      for (const item of trackItems) {
        document.getElementById(`${item.dataset["annotationType"]}-panel-item-${item.dataset["annotationId"]}`)?.remove();
      }
      const itemForm = document.getElementById("existing-item-form");
      const formItemWasDeleted = itemForm && trackItems.some(item =>
        item.dataset["annotationType"] == itemForm.dataset["annotationType"]
        && item.dataset["annotationId"] == itemForm.dataset["annotationId"]
      );
      if (formItemWasDeleted) {
        document.getElementById("detail-form").innerHTML = "";
        saveStatus.settle("item-form");
        this.changeAnnotationInFocus();
      }

      this.replaceTracksWithNewHTML(jsonData["tracks_html"]);
      this.updateTracks();
      this.placeTrackItems();
      this.adjustScrubberHeight();
    }

    watchForTrackDelete(trackRootElement) {
      const deleteButton = trackRootElement.querySelector(".track-menu-delete");
      if (deleteButton) {
        deleteButton.addEventListener("click", this.deleteTrack.bind(this))
      }
    }

    /* Track order reassignment */
    async handleTrackOrderReassignment(trackIdToMove, isMoveUp) {
      if (typeof(isMoveUp) != "boolean") {
        displayUserMessage("error", "An error occurred while attempting to move the track up. Please try again or refresh the page.");
        return;
      }
      const overlayId = this.timelineWrapper.dataset["overlayId"];
      const trackRows = document.getElementsByClassName("track-row");
      const trackIdOrder = [];
      for (let trackRow of trackRows) {
        trackIdOrder.push(trackRow.dataset["trackId"]);
      }

      // we don't want to attempt to move the first track up, or the last track down
      if ((isMoveUp && trackIdOrder[0] == trackIdToMove) || (!isMoveUp && trackIdOrder[trackIdOrder.length - 1] == trackIdToMove)) {
        return;
      }

      // use isMoveUp to iterate over only the parts of the array that we care about.
      // Remember - we don't care to move the top row up, or the bottom row down
      for (let i = Number(isMoveUp); i < trackIdOrder.length - Number(!isMoveUp); i++) {
        const currentTrackId = trackIdOrder[i];
        if (currentTrackId == trackIdToMove) {
          if (isMoveUp) {
            const swappingTrackId = trackIdOrder[i - 1];
            trackIdOrder[i - 1] = currentTrackId;
            trackIdOrder[i] = swappingTrackId;
          }
          else {
            const swappingTrackId = trackIdOrder[i + 1];
            trackIdOrder[i + 1] = currentTrackId;
            trackIdOrder[i] = swappingTrackId
          }
          break;
        }
      }

      const orderUpdateResponse = await savePost(
        `/overlay/${overlayId}/tracks/update_stack_positions/`,
        JSON.stringify({
          track_ids: trackIdOrder
        })
      );

      if (!orderUpdateResponse.ok) {
        displayUserMessage("error", "Failed to reorder tracks");
        return;
      }
      const jsonData = await orderUpdateResponse.json();
      const newTracksHTML = jsonData["tracks_html"];

      this.replaceTracksWithNewHTML(newTracksHTML);
      this.updateTracks();
      this.placeTrackItems();
    }

    watchForTrackMovement(trackRootElement) {
      const trackId = trackRootElement.dataset["trackId"];
      const moveUpButton = trackRootElement.querySelector(".track-menu-move-up");

      if (moveUpButton) {
        const handleMoveUp = () => {this.handleTrackOrderReassignment(trackId, true)};
        moveUpButton.addEventListener("click", handleMoveUp.bind(this));
      }

      const moveDownButton = trackRootElement.querySelector(".track-menu-move-down");
      if (moveDownButton) {
        const handleMoveDown = () => {this.handleTrackOrderReassignment(trackId, false)};
        moveDownButton.addEventListener("click", handleMoveDown.bind(this));
      }
    }

    /* track creation */
    watchForTrackCreation() {
      const addNewTrackForm = document.getElementById("new-track-form");
      const addNewTrackInput = document.getElementById("new-track-name");
      const dialog = document.getElementById("new-track-dialog");
      const overlayId = this.timelineWrapper.dataset["overlayId"];

      async function handleTrackCreation(e) {
        e.preventDefault();
        e.stopPropagation();
        const newTrackName = addNewTrackInput.value.trim();
        const newTrackResponse = await savePost(
          `/overlay/${overlayId}/track/create/`,
          JSON.stringify({
            "track_name": newTrackName
          })
        );

        dialog.close();

        if (!newTrackResponse.ok) {
          displayUserMessage(
            "error",
            await failedResponseMessage(newTrackResponse, "Failed to create new track!")
          );
          return;
        }

        addNewTrackInput.value = "";

        const responseData = await newTrackResponse.json();
        const newTracksHTML = responseData["tracks_html"];

        this.replaceTracksWithNewHTML(newTracksHTML);
        this.updateTracks();
        this.placeTrackItems();
        this.adjustScrubberHeight();
      }
      addNewTrackForm.addEventListener("submit", handleTrackCreation.bind(this));
    }

    placeTrackItems() {
        // Process each track container separately
        this.tracks.forEach(track => {
            const trackItems = Array.from(track.children)
                .filter(el => el.classList.contains('track-item'))
                .sort((a, b) => parseFloat(a.dataset.start) - parseFloat(b.dataset.start));
            for (let item of trackItems) {
              const itemStart = parseFloat(item.dataset["start"]);
              const itemEnd = parseFloat(item.dataset["end"]);
              const itemDuration = itemEnd - itemStart;

              if (item.dataset.annotationType != "pause") {
                const itemWidthValue = itemDuration / this.duration * 100;
                item.style.setProperty("width", `${itemWidthValue}%`);
                this.hideOrShowResizeHandles(item);
              }
              else {
                // Pause items have no real duration
                const containerWidth = track.getBoundingClientRect().width;
                const itemWidth = item.getBoundingClientRect().width;
                const virtualDuration = containerWidth > 0 ? (itemWidth / containerWidth) * this.duration : 0;
                item.dataset.virtualEnd = itemStart + virtualDuration;
              }
              const itemLeftValue = parseFloat(item.dataset["start"]) / this.duration * 100
              item.style.setProperty("left", `${itemLeftValue}%`);

              if (item.dataset.annotationType == "blur") {
                placeBlurAnchorPointDots(item);
              }
            }
            // Assign each item (already sorted by start time above) to the first row
            // - top to bottom - whose last item ends before this one starts. This is
            // recomputed from scratch every call, purely from start/end times (never
            // from a sibling's previously-rendered position), so a start/end change on
            // any single item correctly reflows every item's row in the track.
            const ROW_HEIGHT = 35;
            const rowEndTimes = [];
            for (let item of trackItems) {
                const itemStart = Number(item.dataset.start);
                const itemEnd = item.dataset.annotationType === "pause" ? Number(item.dataset.virtualEnd) : Number(item.dataset.end);
                let rowIndex = rowEndTimes.findIndex(rowEndTime => itemStart > rowEndTime);
                if (rowIndex === -1) {
                    rowIndex = rowEndTimes.length;
                }
                rowEndTimes[rowIndex] = itemEnd;
                item.style.top = `${(rowIndex * ROW_HEIGHT) + 5}px`;
            }

            const maxStack = trackItems.length > 0 ? rowEndTimes.length : 1;

            // Set min-height on the parent track (timeline-row)
            const trackContainer = track.closest('.timeline-row');
            if (trackContainer) {
                // 1 item = 40px; 2 = 75px; 3 = 110px; 4 = 145px; etc.
                const minHeight = (maxStack * ROW_HEIGHT) + 5;
                trackContainer.style.minHeight = `${minHeight}px`;
            }
        });
      this.adjustScrubberHeight();
      this.setupItems();
      this.setUpPanelItemClickListeners();
    }

    handleTrackItemPlacementAfterEvent(e) {
        const classList = e.detail.target.classList;
        const id = e.detail.target.id;
        if (classList.contains('track-items') || classList.contains("track-item") || classList.contains("detail-form") || id.includes("item-")) {
            this.placeTrackItems();
        }
    }

    listenForNewItemCreation() {
      const assignListeners = (elements) => {
        for (let button of elements) {
          const annotationType = button.dataset["annotationType"];
          button.addEventListener("click", async (e) => {
            e.preventDefault();
            // Stop this button's click (which may live inside the collapsible
            // .annotation-type-header) from also toggling the header's expansion.
            e.stopPropagation();
            const trackRow = document.querySelector(`.track-row[data-track-id="${this.activeTrackId}"]`) || document.querySelector(".track-row");
            if (!trackRow) {
              console.error("Unable to assign listeners to new item creation buttons. Invalid track row.");
              return;
            }
            const trackId = trackRow.dataset["trackId"];

            let startTime = 0;
            let endTime = 0;
            if (this.video) {
                startTime = Math.floor(this.video.currentTime * 100) / 100;
                // Make sure new item can fit on the page
                const itemDuration = Math.min(this.duration * 0.2, 10);
                endTime = Math.min(startTime + itemDuration, this.duration);
            }

            const response = await savePost(
              `/track/${trackId}/annotations/${annotationType}/create/`,
              JSON.stringify({
                "start_time": startTime,
                "end_time": endTime
              })
            );
            if (response.ok) {
              const parsedResponse = await response.json();
              const newPanelItemHtml = parsedResponse["panel_item_html"];
              const panel = document.getElementById(`${annotationType}-annotation-items-list`);
              panel.insertAdjacentHTML("beforeend", newPanelItemHtml);

              const newTrackItemHtml = parsedResponse["track_item_html"];
              const trackContainer = document.querySelector(`.track-row[data-track-id="${trackId}"] .track-row-annotations-container`);
              const newNode = createElementFromHTMLString(newTrackItemHtml);
              trackContainer.appendChild(newNode);
              this.placeTrackItems();

              // Immediately select and focus the newly created annotation.
              const newAnnotationId = newNode.dataset["annotationId"];
              this.markItemAsActive(annotationType, newAnnotationId);
              this.getItemFormDetails(annotationType, newAnnotationId, this.contentId);
              newNode.focus();

              window.dispatchEvent(this.annotationUpdatedEvent);
            }
            else {
              displayUserMessage("error", "Failed to create item");
            }
          })
        }
      };
      const panelCreateItemButtons = document.getElementsByClassName("annotation-type-add-button");
      assignListeners(panelCreateItemButtons);
    }

    /* TIMELINE FUNCTIONS */
    // This is the tick line on the timeline
    createTickMark(time, isMajor) {
        const tick = document.createElement('div');
        tick.className = `tick-mark ${isMajor ? 'major' : 'minor'}`;

        const percent = (time / this.duration) * 100;
        tick.style.left = `${percent}%`;

        return tick;
    }

    formatTime(seconds) {
        const hours = Math.floor(seconds / 3600);
        const minutes = Math.floor((seconds % 3600) / 60);
        const secs = Math.floor(seconds % 60);

        if (hours > 0) {
            return `${hours}:${String(minutes).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
        } else if (minutes > 0) {
            return `${minutes}:${String(secs).padStart(2, '0')}`;
        } else {
            return `0:${String(secs).padStart(2, '0')}`;
        }
    }

    // this is for the time stamp above each labeled tick line on the timeline
    createTickLabel(time) {
        const label = document.createElement('div');
        label.className = 'tick-label';
        label.textContent = this.formatTime(time);

        const percent = (time / this.duration) * 100;
        if (percent == 0) {
          label.className += " first-tick";
        }
        else {
          label.style.left = `${percent}%`;
        }

        return label;
    }

    calculateTickInterval() {
        // Calculate how many seconds fit in viewport at current zoom
        const viewportSeconds = this.duration / this.zoomLevel;

        // Choose interval to show 4-6 labels
        const targetLabels = 5;
        const rawInterval = viewportSeconds / targetLabels;

        // Ticks are drawn across the whole duration (not just the visible
        // window), so deep zoom on a long video can demand an enormous
        // number of minor ticks. Cap the total so it stays cheap to render.
        const MAX_MINOR_TICKS = 4000;
        const fitsTickBudget = (interval) => (this.duration / (interval / 5)) <= MAX_MINOR_TICKS;

        // Snap to nice intervals: 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, etc.
        const niceIntervals = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1200, 1800, 3600];

        for (const interval of niceIntervals) {
            if (interval >= rawInterval && fitsTickBudget(interval)) {
                return interval;
            }
        }

        // For very long videos, use multiples of an hour, still respecting the tick budget
        let interval = Math.max(3600, Math.ceil(rawInterval / 3600) * 3600);
        while (!fitsTickBudget(interval)) {
            interval += 3600;
        }
        return interval;
    }

    renderTickMarksAndLabels() {
        if (!this.tickMarksContainer) return;

        // Clear existing tick marks
        this.tickMarksContainer.innerHTML = '';

        // Calculate appropriate interval based on zoom and duration
        const interval = this.calculateTickInterval();
        const minorInterval = interval / 5;

        // Generate tick marks
        for (let time = 0; time <= this.duration; time += minorInterval) {
            const compTime = time.toFixed(2);
            const isMajor = Math.abs(compTime % interval) < 0.01;
            const tick = this.createTickMark(compTime, isMajor);
            this.tickMarksContainer.appendChild(tick);

            // Add label for major ticks
            if (isMajor) {
                const label = this.createTickLabel(compTime);
                this.tickMarksContainer.appendChild(label);
            }
        }
    }

    // Recompute cached timeline geometry, then position the scrubber. This reads
    // layout (getBoundingClientRect/scrollLeft), so it is only called on the
    // events that can change the geometry (zoom, scroll, seek, resize, and the
    // periodic timeupdate) — never per animation frame.
    adjustScrubberPosition() {
      this.refreshScrubberBounds();
      this.paintScrubber();
    }

    /* The scrubber is bound between the left and right edges of the visible
    window; it never goes off the page. Its position depends on the current time
    and how far the timeline is zoomed/scrolled. We can think of the currently
    displayed time as a window on the full timeline. These bounds only change on
    zoom/scroll/resize, so we cache them and let paintScrubber() interpolate. */
    refreshScrubberBounds() {
      const totalTimeline = this.tickMarksContainer;
      const visibleTimeline = this.timelineTicksContent;
      if (!totalTimeline || !visibleTimeline) return;

      const contentWidth = totalTimeline.getBoundingClientRect().width;
      const windowWidth = visibleTimeline.getBoundingClientRect().width;
      const duration = this.video.duration;
      this.scrubberBounds = {
        contentWidth,
        pixelsPerSecond: duration > 0 ? contentWidth / duration : 0,
        windowWidth,
        scrollLeft: visibleTimeline.scrollLeft,
        // Not from scrollWidth, which changes when shiftTimelineContents moves the contents.
        maxScrollLeft: Math.max(0, Math.floor(contentWidth - windowWidth)),
      };
    }

    // Use cached dimensions to scroll and paint in the same animation frame.
    paintScrubber() {
      if (!this.scrubberBounds || !this.editorScrubber) return;
      // During a drag preview the video shows the dragged edge's frame, but the playhead stays parked.
      let time = this.video.currentTime;
      if (this.dragPreview) {
        time = this.dragPreview.parkedTime;
      } else if (this.isDragging || this.scrubSeekInFlight) {
        time = this.scrubTarget;
      }
      const isPlaying = !this.video.paused && !this.video.seeking && !this.isDragging &&
          !this.dragPreview && !this.scrubSeekInFlight;
      const isFollowing = isPlaying && !this.timelineGlide;
      if (!isFollowing) this.stopFollowingPlayhead();
      const offset = isFollowing ? this.followPlayhead() : this.scrubberOffsetFor(time);
      this.editorScrubber.style.transform = `translateX(${offset}px)`;
    }

    // The video's reported time advances unevenly from frame to frame, which would make the timeline
    // judder. Advance by the time between frames instead, easing toward the video's own time.
    smoothedPlaybackTime() {
      const now = document.timeline.currentTime / 1000;
      let time = this.video.currentTime;
      if (this.playbackClock) {
        const expected = this.playbackClock.time + (now - this.playbackClock.now) * this.video.playbackRate;
        const error = time - expected;
        if (Math.abs(error) < CLOCK_MAX_ERROR_SECONDS) {
          // Never backward, even if the video stalls and this gets ahead of it.
          time = Math.max(this.playbackClock.time, expected + error * CLOCK_CORRECTION);
        }
      }
      this.playbackClock = { now, time };
      return time;
    }

    // Scroll the timeline to suit the playhead, and return the playhead's offset in the window.
    // The browser rounds scroll positions to whole pixels, which would make slow scrolling tick, so
    // the leftover fraction is made up by shifting the timeline's contents.
    followPlayhead() {
      const { windowWidth, pixelsPerSecond, scrollLeft, maxScrollLeft } = this.scrubberBounds;
      const previousTime = this.playbackClock?.time ?? this.video.currentTime;
      const time = this.smoothedPlaybackTime();
      const playheadX = time * pixelsPerSecond;
      const currentLeft = scrollLeft - this.timelineShift;
      const pastFollowPosition = playheadX - currentLeft - windowWidth * FOLLOW_POSITION;
      const maxStep = (time - previousTime) * pixelsPerSecond * FOLLOW_CATCH_UP_RATE;
      const targetLeft = Math.min(maxScrollLeft, currentLeft + Math.max(0, Math.min(pastFollowPosition, maxStep)));

      if (targetLeft - scrollLeft >= 1) this.scrollTracksToPoint(targetLeft, this.scrubberBounds);
      this.shiftTimelineContents(this.scrubberBounds.scrollLeft - targetLeft);
      if (playheadX - targetLeft > windowWidth && targetLeft < maxScrollLeft) this.glideTimelineToPlayhead();
      return Math.max(0, Math.min(windowWidth, playheadX - targetLeft));
    }

    stopFollowingPlayhead() {
      if (this.timelineShift) this.shiftTimelineContents(0);
      this.playbackClock = null;
    }

    shiftTimelineContents(pixels) {
      this.timelineShift = pixels;
      const translate = pixels ? `${pixels}px` : "";
      this.tickMarksContainer.style.translate = translate;
      for (const container of document.getElementsByClassName("track-row-annotations-container")) {
        container.style.translate = translate;
      }
    }

    // Pixel offset of a time within the visible timeline window, pinned to its edges.
    scrubberOffsetFor(time) {
      const { windowWidth, pixelsPerSecond, scrollLeft } = this.scrubberBounds;
      return Math.max(0, Math.min(windowWidth, time * pixelsPerSecond - scrollLeft));
    }

    /* DRAG PREVIEW (#443)
    While an item or one of its handles is dragged, the player shows the frame under the dragged
    edge, but the playhead stays where the user parked it (typically with `,` / `.`). A dashed
    "shadow" scrubber follows the edge, and turns solid when the edge snaps to the playhead. On
    release the player goes back to the parked time, whether or not the edge snapped. */
    beginDragPreview() {
      if (this.dragPreview) return;
      const wasPlaying = !this.video.paused;
      if (wasPlaying) this.video.pause();
      this.dragPreview = { parkedTime: this.video.currentTime, wasPlaying, shownTime: null };
      this.refreshScrubberBounds();
      this.editorShadowScrubber?.classList.add("visible");
    }

    showDragPreview(time, snapped) {
      const preview = this.dragPreview;
      if (!preview) return;
      // dragover fires continuously even when the pointer is still; only seek on a change.
      if (preview.shownTime !== time) {
        preview.shownTime = time;
        this.scrubVideoTo(time);
      }
      if (this.editorShadowScrubber && this.scrubberBounds) {
        this.editorShadowScrubber.style.transform = `translateX(${this.scrubberOffsetFor(time)}px)`;
        this.editorShadowScrubber.classList.toggle("snapped", snapped);
      }
    }

    endDragPreview() {
      const preview = this.dragPreview;
      if (!preview) return;
      this.dragPreview = null;
      this.editorShadowScrubber?.classList.remove("visible", "snapped");
      // Also when the last preview *was* the parked time (a snapped edge) but an earlier preview
      // seek is still in flight and would otherwise land last.
      if (preview.shownTime !== null && (preview.shownTime !== preview.parkedTime || this.scrubSeekInFlight)) {
        // At once rather than queued behind a preview seek; one still in flight sees the new
        // target when it lands and seeks here again, which is harmless.
        this.scrubTarget = preview.parkedTime;
        this.seekVideoTo(preview.parkedTime, { preserveTimelineScroll: true });
      }
      if (preview.wasPlaying) this.video.play();
      this.paintScrubber();
    }

    handleZoom() {
      const zoomSliderWidth = `${100 / this.zoomLevel}%`;
      document.documentElement.style.setProperty("--zoom-thumb-width", zoomSliderWidth);
      // One variable sizes the ruler and every track, so they cannot be zoomed differently.
      this.timelineWrapper.style.setProperty("--timeline-content-width", `${100 * this.zoomLevel}%`);

      this.centerTimelineOnTime(this.video.currentTime);
      this.renderTickMarksAndLabels();
      // Zoom changes the visible time window, so recompute the scrubber bounds.
      this.adjustScrubberPosition();

      this.placeTrackItems();
    }

    getMaxZoomLevel() {
      // Cap zoom so the visible window can shrink to a few seconds no matter
      // how long the video is, instead of a fixed zoom level that leaves long
      // videos unable to zoom in past several minutes of visible width.
      return Math.max(10, this.duration / MIN_VIEWPORT_SECONDS);
    }

    attachZoomListener() {
      const zoomInButton = document.getElementById("zoom-in-button");
      if (zoomInButton) {
        zoomInButton.addEventListener("click", () => {
          this.zoomLevel = Math.min(this.getMaxZoomLevel(), this.zoomLevel * ZOOM_STEP_FACTOR);
          this.handleZoom();
        });
      }

      const zoomOutButton = document.getElementById("zoom-out-button");
      if (zoomOutButton) {
        zoomOutButton.addEventListener("click", () => {
          this.zoomLevel = Math.max(MIN_ZOOM_LEVEL, this.zoomLevel / ZOOM_STEP_FACTOR);
          this.handleZoom();
        });
      }
    }

    // Steps by the zoom buttons' own factor, so zooming out lands back on exactly 1.
    setInitialZoomLevel() {
      while (this.duration / this.zoomLevel > INITIAL_ZOOM_MAX_SECONDS) {
        this.zoomLevel *= ZOOM_STEP_FACTOR;
      }
      this.handleZoom();
    }

    centerTimelineOnTime(time) {
      const contentWidth = this.tickMarksContainer.getBoundingClientRect().width;
      const viewportWidth = this.timelineTicksContent.getBoundingClientRect().width;
      this.scrollTracksToPoint((time / this.video.duration) * contentWidth - viewportWidth / 2);
    }

    // Center the timeline on the playhead quickly, but not so quickly that it looks like a jump.
    glideTimelineToPlayhead() {
      if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
        this.centerTimelineOnTime(this.video.currentTime);
        return;
      }
      const startLeft = this.timelineTicksContent.scrollLeft;
      const startTime = document.timeline.currentTime;
      const step = (now) => {
        const { windowWidth, pixelsPerSecond, maxScrollLeft } = this.scrubberBounds;
        // Worked out every frame, because the playhead moves during playback.
        const centeredLeft = this.video.currentTime * pixelsPerSecond - windowWidth / 2;
        const targetLeft = Math.max(0, Math.min(maxScrollLeft, centeredLeft));
        const progress = Math.min(1, (now - startTime) / TIMELINE_GLIDE_MS);
        const eased = 1 - (1 - progress) ** 3;
        this.scrollTracksToPoint(startLeft + (targetLeft - startLeft) * eased, this.scrubberBounds);
        if (progress < 1) this.timelineGlide = requestAnimationFrame(step);
        this.paintScrubber();
      };
      this.stopTimelineGlide();
      this.timelineGlide = requestAnimationFrame(step);
    }

    stopTimelineGlide() {
      cancelAnimationFrame(this.timelineGlide);
      this.timelineGlide = null;
    }

    scrollTracksToPoint(scrollValue, bounds) {
      // Whatever scrolls the timeline next takes over from a glide.
      this.stopTimelineGlide();
      const tracksToAdjust = document.getElementsByClassName("timeline-track-row-right");
      const tickMarksWrapper = this.timelineTicksContent;
      // Tracks copy the ruler's clamped offset rather than scrollValue, so a track whose item
      // overhangs its end (e.g. a pause near the end of the video) can't scroll past the ruler.
      tickMarksWrapper.scrollLeft = scrollValue;
      this.timelineScrollLeft = tickMarksWrapper.scrollLeft;
      if (this.scrubberBounds) this.scrubberBounds.scrollLeft = this.timelineScrollLeft;
      for (let track of tracksToAdjust) {
        track.scrollLeft = this.timelineScrollLeft;
      }

      const contentWidth = bounds?.contentWidth ?? this.tickMarksContainer?.getBoundingClientRect().width;
      if (contentWidth > 0) {
        this.timelineScrollRatio = this.timelineScrollLeft / contentWidth;
      }
      if (this.zoomSliderInput) {
        const maxScrollLeft = bounds?.maxScrollLeft ?? (tickMarksWrapper.scrollWidth - tickMarksWrapper.clientWidth);
        this.zoomSliderInput.value = maxScrollLeft > 0
          ? (this.timelineScrollLeft / maxScrollLeft) * 100
          : 0;
      }
    }

    restoreTimelineScroll() {
      const contentWidth = this.tickMarksContainer?.getBoundingClientRect().width;
      if (!contentWidth || !this.timelineScrollRatio) return;
      this.scrollTracksToPoint(contentWidth * this.timelineScrollRatio);
    }

    // Prevent rows from scrolling out of sync. Each row is its own scroll container, so whichever
    // row scrolls, the rest follow.
    keepTimelineRowsScrolledTogether() {
      this.timelineWrapper.addEventListener("scroll", (e) => {
        const scroller = e.target;
        if (scroller !== this.timelineTicksContent && !scroller.classList?.contains("timeline-track-row-right")) return;
        if (scroller.scrollLeft === this.timelineScrollLeft) return;
        this.scrollTracksToPoint(scroller.scrollLeft);
        this.adjustScrubberPosition();
      }, true);
    }

    watchForTimelineScrollChangeAndHandleIt() {
      this.zoomSliderInput.addEventListener("input", (e) => {
        const newValue = e.target.value;
        const maxScrollLeft = this.timelineTicksContent.scrollWidth - this.timelineTicksContent.clientWidth;
        const newScrollLeft = maxScrollLeft * (newValue / 100);
        this.scrollTracksToPoint(newScrollLeft);
        this.adjustScrubberPosition();
      });
    }

    createtimelineScrubber() {
        this.timelineScrubber = document.querySelector('#timeline-hover-scrubber');
        if (!this.timelineScrubber) {
            this.timelineScrubber = document.createElement('div');
            this.timelineScrubber.id = 'timeline-hover-scrubber';
            if (this.timelineTicksContent) {
                this.timelineTicksContent.appendChild(this.timelineScrubber);
            }
        }
    }

    // Position the hover scrubber (the preview line) under the cursor. `left` is
    // a percentage of the ticks row, which spans the same width as the viewport.
    updatetimelineScrubber(e) {
        if (!this.timelineScrubber) return;

        const rect = this.timelineTicksContent.getBoundingClientRect();
        const x = e.clientX - rect.left;
        const percent = Math.max(0, Math.min(100, (x / rect.width) * 100));

        this.timelineScrubber.style.left = `${percent}%`;
    }

    // Convert a viewport x-coordinate into a video time, accounting for the
    // current zoom (the scaled full-timeline width) and horizontal scroll.
    timeFromClientX(clientX) {
        const totalWidth = this.tickMarksContainer.getBoundingClientRect().width;
        if (!totalWidth) return 0;
        const viewport = this.timelineTicksContent.getBoundingClientRect();
        const xInContent = (clientX - viewport.left) + this.timelineTicksContent.scrollLeft;
        const ratio = Math.max(0, Math.min(1, xInContent / totalWidth));
        return ratio * this.video.duration;
    }

    seekVideoTo(time, seekOptions) {
        // The player API seeks the same element and also re-applies annotations; setting
        // currentTime as well would start a second seek that aborts the first.
        window.videoPlayer.skipTo(time, seekOptions);
    }

    // Seek for a drag. A new seek aborts an unfinished one, so seeking on every mousemove lets a
    // fast drag abort seek after seek: the frame freezes, then jumps. Instead keep one seek in
    // flight and, when it lands, chase the latest requested time.
    scrubVideoTo(time) {
        this.scrubTarget = time;
        if (this.scrubSeekInFlight) return;
        this.scrubSeekInFlight = true;
        const landed = () => {
            clearTimeout(backstop);
            this.video.removeEventListener('seeked', landed);
            this.scrubSeekInFlight = false;
            if (this.scrubTarget !== time) this.scrubVideoTo(this.scrubTarget);
        };
        // In case a seek never reports back, so later seeks are not held up forever
        const backstop = setTimeout(landed, 500);
        this.video.addEventListener('seeked', landed);
        this.seekVideoTo(time, { preserveTimelineScroll: true });
    }

    // Whether an event target is somewhere a click should seek: inside a seek
    // region but not on an annotation's content (which selects the annotation).
    isSeekTarget(target) {
        if (!target.closest(SEEK_REGION_SELECTOR)) return false;
        if (target.closest('.track-item')) return false;
        return true;
    }

    startTimelineDrag(e) {
        this.isDragging = true;

        // Pause during the scrub, remembering whether to resume afterwards.
        this.wasPlayingBeforeDrag = !this.video.paused;
        if (this.wasPlayingBeforeDrag) {
            this.video.pause();
        }

        // Hide hover scrubber during drag
        if (this.timelineScrubber) {
            this.timelineScrubber.style.opacity = '0';
        }

        // Seek to initial position at once: a click is a fresh request, not part of a drag
        // already being chased (see scrubVideoTo, which a seek still in flight hands over to).
        this.scrubTarget = this.timeFromClientX(e.clientX);
        this.seekVideoTo(this.scrubTarget, { preserveTimelineScroll: true });
        this.paintScrubber();

        e.preventDefault();
    }

    // The scrubber follows the pointer directly rather than waiting for each seek to land.
    scrubTimelineTo(time) {
        this.scrubVideoTo(time);
        this.paintScrubber();
    }

    endTimelineDrag() {
        this.isDragging = false;

        // Resume playback if it was playing before
        if (this.wasPlayingBeforeDrag) {
            this.video.play();
        }

        this.wasPlayingBeforeDrag = false;
    }

    attachTimelineListeners() {
        if (!this.timelineWrapper) return;

        // Track the cursor and show the hover scrubber across the seek regions.
        this.timelineWrapper.addEventListener('mousemove', (e) => {
            if (this.isDragging || this.dragState) return;
            if (!this.isSeekTarget(e.target)) {
                if (this.timelineScrubber) this.timelineScrubber.style.opacity = '0';
                return;
            }
            this.updatetimelineScrubber(e);
            if (this.timelineScrubber) this.timelineScrubber.style.opacity = '1';
        });

        this.timelineWrapper.addEventListener('mouseleave', () => {
            if (this.timelineScrubber && !this.isDragging) {
                this.timelineScrubber.style.opacity = '0';
            }
        });

        // Begin scrubbing on a left mousedown inside a seek region. Resize handles
        // stop propagation before this fires, so they still resize rather than seek.
        this.timelineWrapper.addEventListener('mousedown', (e) => {
            if (e.button !== 0) return;
            if (!this.isSeekTarget(e.target)) return;
            this.startTimelineDrag(e);
        });

        document.addEventListener('mousemove', (e) => {
            if (this.isDragging) {
                this.scrubTimelineTo(this.timeFromClientX(e.clientX));
                e.preventDefault();
            }
        });

        document.addEventListener('mouseup', () => {
            if (this.isDragging) {
                this.endTimelineDrag();
            }
        });
    }

    attachVideoListeners() {
        // timeupdate fires only a few times a second, so it drives the periodic
        // geometry refresh and keeps the scrubber correct while paused/seeking.
        this.video.addEventListener('timeupdate', () => this.adjustScrubberPosition());
        // A seek can finish after mouseup, or be replaced before it finishes. Track the request,
        // not the current pointer state, to tell timeline scrubs apart from video player seeks.
        this.video.addEventListener('playerseekrequest', (e) => {
            this.preserveTimelineScrollOnSeek = e.detail.preserveTimelineScroll;
            if (this.preserveTimelineScrollOnSeek) this.stopTimelineGlide();
        });
        this.video.addEventListener('seeking', () => this.stopFollowingPlayhead());
        this.video.addEventListener('seeked', () => {
            // While a newer seek is under way, the scroll request belongs to that one.
            if (!this.video.seeking) {
                const preserveScroll = this.preserveTimelineScrollOnSeek;
                this.preserveTimelineScrollOnSeek = false;
                if (!preserveScroll && !this.isDragging && !this.dragPreview) {
                    this.glideTimelineToPlayhead();
                }
            }
            this.adjustScrubberPosition();
        });
        window.addEventListener('resize', () => {
            this.restoreTimelineScroll();
            this.adjustScrubberPosition();
        });
        this.adjustScrubberPosition();
        // Follow and position the playhead every frame for smooth playback scrolling.
        animateDuringPlayback(this.video, () => this.paintScrubber());
    }

    watchAndHandleOverlayMenuOpen() {
      const overlayMenuWrapper = document.getElementById("overlay-settings-menu-wrapper");
      setupMultiOptionMenu(overlayMenuWrapper);
    }

    async handleOverlayCreation(overlayName, overlayIdToCopy = undefined, overlayJson = undefined) {
      const createResponse = await makePostRequest(
        `/content/${this.contentId}/overlay/create/`,
        JSON.stringify({
          name: overlayName,
          overlay_id_to_copy: overlayIdToCopy,
          overlay_json: overlayJson
        })
      );

      if (!createResponse.ok) {
        displayUserMessage("error", "Failed to create new overlay");
        return;
      }
      if (this.video) {
        const pageUrl = new URL(window.location.href);
        pageUrl.searchParams.set("videoTime", this.video.currentTime);
        window.history.replaceState(window.history.state, "", pageUrl);
      }
      window.location.reload();
    }

    // Choosers (chooser/base.html) show one pane at a time in place of their option list.
    watchChooserPanes() {
      const showPane = (dialog, paneId) => {
        const openPane = dialog.querySelector(".chooser-pane:not(.hidden)");
        dialog.querySelector(".chooser-options").classList.toggle("hidden", Boolean(paneId));
        for (const pane of dialog.querySelectorAll(".chooser-pane")) {
          pane.classList.toggle("hidden", pane.id !== paneId);
        }
        // Going back returns focus to the option the user came from.
        const focusTarget = paneId
          ? document.getElementById(paneId).querySelector(
            "input:not([type=hidden]), select, textarea, button:not(.chooser-back)"
          )
          : dialog.querySelector(`[data-chooser-pane="${openPane?.id}"]`)
            || dialog.querySelector("[data-chooser-pane]");
        if (dialog.open) focusTarget?.focus();
      };
      document.addEventListener("click", (event) => {
        const control = event.target.closest(".chooser [data-chooser-pane], .chooser .chooser-back");
        if (control) showPane(control.closest("dialog"), control.dataset.chooserPane);
      });
      const clearFields = (dialog) => {
        for (const field of dialog.querySelectorAll("input:not([type=hidden]), select, textarea")) {
          if (field.tagName === "SELECT") {
            for (const option of field.options) option.selected = option.defaultSelected;
          } else {
            field.value = field.defaultValue;
          }
          field.classList.remove("invalid-input");
        }
      };
      // "close" doesn't bubble, so catch it on the way down.
      document.addEventListener("close", (event) => {
        if (!event.target.matches?.(".chooser")) return;
        showPane(event.target, null);
        clearFields(event.target);
      }, true);
    }

    setupOverlayOptionsModal() {
      document.getElementById("overlay-use-existing-button")?.addEventListener("click", async (event) => {
        const parent = event.target.closest("#overlay-use-existing-pane");
        const overlaySelector = parent.querySelector(".overlay-selector");
        if (overlaySelector.value == undefined || overlaySelector.value == "") {
          overlaySelector.classList.add("invalid-input");
          return;
        } else {
          overlaySelector.classList.remove("invalid-input");
        }
        const contentSetAssignmentResponse = await makePostRequest(
          `/content/${this.contentId}/select-overlay/`,
          JSON.stringify({ "overlay_id": overlaySelector.value })
        );
        if (!contentSetAssignmentResponse.ok) {
          displayUserMessage("error", "Failed to use this overlay for this video");
          return;
        }
        window.location.reload();
      });

      document.getElementById("overlay-copy-from-button")?.addEventListener("click", (event) => {
        const parent = event.target.closest("#overlay-copy-pane");
        const nameInput = parent.querySelector("#copy-from-overlay-name");
        let isInvalid = false;
        if (!nameInput.value) {
          isInvalid = true;
          nameInput.classList.add("invalid-input");
        } else {
          nameInput.classList.remove("invalid-input");
        }
        const overlaySelection = parent.querySelector(".overlay-selector");
        if (overlaySelection.value == undefined || overlaySelection.value == '') {
          isInvalid = true;
          overlaySelection.classList.add("invalid-input");
        } else {
          overlaySelection.classList.remove("invalid-input");
        }
        if (isInvalid) return;
        this.handleOverlayCreation(nameInput.value, overlaySelection.value);
      });

      document.getElementById("create-overlay-from-import-button")?.addEventListener("click", async (event) => {
        const parent = event.target.closest("#overlay-import-pane");
        let isInvalid = false;
        const nameInput = parent.querySelector("#new-overlay-name");
        if (!nameInput.value) {
          isInvalid = true;
          nameInput.classList.add("invalid-input");
        } else {
          nameInput.classList.remove("invalid-input");
        }
        const fileInput = parent.querySelector("#overlay-import-file-input");
        if (fileInput.files.length <= 0) {
          isInvalid = true;
          fileInput.classList.add("invalid-input");
        } else {
          fileInput.classList.remove("invalid-input");
        }
        if (isInvalid) return;
        const jsonFile = await fileInput.files[0].text();
        try {
          JSON.parse(jsonFile);
        } catch {
          displayUserMessage("error", "The selected file contains invalid JSON. Please choose a valid overlay file.");
          return;
        }

        this.handleOverlayCreation(nameInput.value, undefined, jsonFile);
      });

      document.getElementById("overlay-create-button")?.addEventListener("click", (event) => {
        const parent = event.target.closest("#overlay-create-pane");
        const overlayName = parent.querySelector("#create-overlay-name");
        if (!overlayName.value) {
          overlayName.classList.add("invalid-input");
          return;
        } else {
          overlayName.classList.remove("invalid-input");
        }
        this.handleOverlayCreation(overlayName.value);
      });
    }



    // Listens on the document because the subtitle track dialog is re-rendered with
    // each loaded track.
    watchForDeleteOrTransfer(dialogId, getUrl, { showSubtitles = false } = {}) {
      document.addEventListener("click", async (event) => {
        const confirmButton = event.target.closest(`#${dialogId}-confirm`);
        if (!confirmButton || confirmButton.disabled) return;
        confirmButton.disabled = true;
        const newOwnerId = document.getElementById(`${dialogId}-new-owner`)?.value;
        await this.requestAndReload(getUrl(), "Failed to delete. Please try again or refresh the page.", {
          method: "DELETE",
          body: JSON.stringify(newOwnerId ? { new_owner_id: Number(newOwnerId) } : {}),
          showSubtitles
        });
        confirmButton.disabled = false;
      });
    }

    watchAndHandleOverlayExport() {
      const exportOverlayModal = document.getElementById("export-overlay");
      const exportButton = document.getElementById("overlay-export-button");
      exportButton.addEventListener("click", async () => {
        const exportLink = document.getElementById("export-overlay-link");
        const overlaySelector = exportOverlayModal.querySelector(".overlay-selector");
        const overlayId = overlaySelector.value;
        if (isNaN(Number(overlayId)) || overlayId == '' || overlayId == undefined) {
          // prevent any non-number value from being injected into link
          return;
        }
        exportLink.href = `/overlay/${Number(overlayId)}/export/`;
        exportLink.click();
      });
    }

    handleNoOverlay() {
      if (this.timelineWrapper.dataset["overlayId"]) {
        return;
      }
      // Capture phase, so the add-item and new-track handlers never run against a missing overlay.
      document.getElementById("editor-container").addEventListener("click", (e) => {
        if (!e.target.closest(".annotation-type-add-button, #timeline-new-track-button")) {
          return;
        }
        e.preventDefault();
        e.stopPropagation();
        document.getElementById("overlay-options-modal").showModal();
      }, true);
    }

    watchForEditsToSomeoneElsesOverlay() {
      /* Reference semantics mean a readable overlay is not necessarily an editable one, and the
      server answers 403 either way. Offering a copy here is what turns that refusal into
      something the user can act on. */
      if (this.canEditOverlay) {
        return;
      }
      const editorContainer = document.getElementById("editor-container");
      editorContainer.addEventListener("click", (e) => {
        // Keep the menu and its dialogs usable, along with the copy prompt and playback controls.
        if (e.target.closest(`#overlay-copy-prompt, .overlay-selector-wrapper,
          #overlay-settings-menu-wrapper,
          #export-overlay, #video-section, .editor-panel-switch, #subtitle-editor-panel`)) {
          return;
        }
        // Selecting an annotation is a read: its form renders read-only for borrowers
        // (annotation_form.html), so only real edit controls are intercepted here.
        if (!e.target.closest("button, input, select, textarea")) {
          return;
        }
        e.preventDefault();
        e.stopPropagation();
        this.promptToCopyOverlay();
      }, true);
    }

    promptToCopyOverlay() {
      const existing = document.getElementById("overlay-copy-prompt");
      if (existing) {
        existing.showModal();
        return;
      }
      const overlayName = this.timelineWrapper.dataset["overlayName"] || "this overlay";
      const dialog = document.createElement("dialog");
      dialog.id = "overlay-copy-prompt";
      dialog.innerHTML = `
        <h3>This overlay belongs to someone else</h3>
        <p>You are trying to edit "${overlayName}", which you do not own. Would you like to
           make your own copy to edit?</p>
        <div class="row-flex">
          <button id="overlay-copy-prompt-confirm" class="blue-button">Make my own copy</button>
          <button id="overlay-copy-prompt-cancel" class="cancel-button">Cancel</button>
        </div>`;
      document.body.appendChild(dialog);
      dialog.querySelector("#overlay-copy-prompt-cancel").addEventListener("click", () => dialog.close());
      dialog.querySelector("#overlay-copy-prompt-confirm").addEventListener("click", async () => {
        dialog.close();
        const sourceId = this.timelineWrapper.dataset["overlayId"];
        await this.handleOverlayCreation(`Copy of ${overlayName}`, sourceId);
      });
      dialog.showModal();
    }

    watchAndHandleEditorPanelSwitch() {
      const annotationPanel = document.getElementById("editor-annotation-panel");
      const subtitlesPanel = document.getElementById("subtitle-editor-panel");
      const annotationPanelSwitchButton = document.getElementById("annotation-panel-switch");
      const subtitlePanelSwitchButton = document.getElementById("subtitle-panel-switch");
      const togglePanelVisiblity = () => {
        annotationPanel.classList.toggle("editor-annotation-panel-hidden");
        annotationPanel.classList.toggle("editor-annotation-panel-visible");
        subtitlesPanel.classList.toggle("subtitle-editor-panel-visible");
        subtitlesPanel.classList.toggle("subtitle-editor-panel-hidden");
        // A hidden cue list can't scroll, so catch up to the active cue once it is shown.
        subtitlesPanel.querySelector(".editor-subtitle-cue-active")
          ?.scrollIntoView({ behavior: "instant", block: "nearest" });
      }
      annotationPanelSwitchButton.addEventListener("click", () => {
        togglePanelVisiblity();
      });
      subtitlePanelSwitchButton.addEventListener("click", togglePanelVisiblity);
    }

    watchForActiveSubtitleCue(subtitlePanel) {
      const scrollToActiveCue = ({ currentTarget: track }) => {
        if (track.id !== this.selectedSubtitleTrackId) return;
        subtitlePanel.querySelector(".editor-subtitle-cue-active")
          ?.classList.remove("editor-subtitle-cue-active");
        const cue = track.activeCues?.[0];
        const list = subtitlePanel.querySelector("#subtitle-panel-list");
        if (!cue || !list) return;

        // Match the saved WebVTT times, not the values the user might still be editing.
        const milliseconds = (time) => Math.round(Number(time) * 1000);
        const row = Array.from(list.querySelectorAll(".editor-subtitle-cue")).find((el) =>
          milliseconds(el.dataset.startTime) === milliseconds(cue.startTime) &&
          milliseconds(el.querySelector(".editor-subtitle-cue-end").dataset.endTime) === milliseconds(cue.endTime)
        );
        // Don't pull a cue the user is typing in out of view.
        if (!list.contains(document.activeElement)) {
          row?.scrollIntoView({ behavior: "instant", block: "nearest" });
        }
        row?.classList.add("editor-subtitle-cue-active");
      };

      const watchTracks = () => {
        for (const track of this.video.textTracks) {
          track.addEventListener("cuechange", scrollToActiveCue);
        }
      };
      // The player replaces its <track> children after cue edits.
      new MutationObserver(watchTracks).observe(this.video, {childList: true});
      watchTracks();
    }

    setupSubtitleEditor() {
      // NFC-normalized so composed (é) and decomposed (e + ◌́) accents match each other.
      // see https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Global_Objects/String/normalize
      const normalizeCueSearchText = (text) => text.trim().normalize("NFC");

      // Expects text that has already been through normalizeCueSearchText.
      const buildCueWordPattern = (text) => {
        const escapedText = text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
        return new RegExp(
          `(?<![\\p{L}\\p{M}\\p{N}\\p{Pc}])${escapedText}(?![\\p{L}\\p{M}\\p{N}\\p{Pc}])`,
          "gu"
        );
      };

      // The panel content can change so use this to check if editing it allowed.
      const canEditCues = () =>
        document.getElementById("subtitle-panel-content")?.dataset.canEdit === "true";

      const subtitlePanel = document.getElementById("subtitle-editor-panel");
      if (!subtitlePanel) {
        displayUserMessage("error", "Failed to setup subtitle editor, you will not be able to make edits to subtitle tracks during this session.");
        return;
      }
      this.watchForActiveSubtitleCue(subtitlePanel);

      // multi option menu
      const subtitleTrackMenu = document.getElementById("subtitle-track-settings-menu-wrapper");
      setupMultiOptionMenu(subtitleTrackMenu);
      document.getElementById("export-subtitle-track-button")?.addEventListener("click", async () => {
        if (this.selectedSubtitleTrackId) {
          await Promise.allSettled(this.subtitleCueSaves);
          window.location.assign(`/subtitles/${this.selectedSubtitleTrackId}/export/`);
        }
      });

      // We don't want to use the replace all function for deleting words, so
      // this function only enables the button if matches is != 0 and won't
      // match on whitespace or empty string.
      // Handles whole word find only.
      const updateCueFindCount = () => {
        const cueFindInput = document.getElementById("cue-find-input");
        const cueMatchCountEl = document.getElementById("cue-find-match-count");
        const cueReplaceButton = document.getElementById("execute-far-button");
        if (!cueFindInput || !cueMatchCountEl || !cueReplaceButton) return;

        const findText = normalizeCueSearchText(cueFindInput.value);
        if (findText == "") {
          cueMatchCountEl.textContent = "";
          cueReplaceButton.disabled = true;
          return;
        }

        const pattern = buildCueWordPattern(findText);
        let matches = 0;
        for (let cueText of subtitlePanel.querySelectorAll(".editor-subtitle-cue-content")) {
          // Use value, not textContent: textContent is the text the server rendered
          // and misses edits, while replace works on value (via collectCues).
          matches += (cueText.value.normalize("NFC").match(pattern) || []).length;
        }
        const plural = matches == 1 ? "match" : "matches";
        cueMatchCountEl.textContent = `${matches} ${plural}`;
        cueReplaceButton.disabled = matches <= 0;
      };

      // Debounced input wrapper for updateCueFindCount.
      // replace button is enabled by updateCueFindCount
      let cueTextFindTimerRef;
      const searchCuesForText = () => {
        clearTimeout(cueTextFindTimerRef);
        const pendingReplaceButton = document.getElementById("execute-far-button");
        if (pendingReplaceButton) pendingReplaceButton.disabled = true;
        cueTextFindTimerRef = setTimeout(updateCueFindCount, 500);
      };

      // click watcher
      subtitlePanel.addEventListener("click", async (e) => {
        // adding a new subtitle cue
        if (e?.target?.closest("#add-new-subtitle-button")) {
          e.preventDefault();
          const cues = this.collectCues();
          // build new cue and append it to cues array
          const time = this.video.currentTime;
          const startTime = Math.round(time * 1000) / 1000;
          const endTime = Math.round((time + 2) * 1000) / 1000;
          // the back end sorts cues, so this will go in its correct place.
          cues.push(
            {
              start_time: startTime,
              end_time: endTime,
              type: "CUE",
              payload: "",
            }
          )
          if (!await this.saveCues(cues)) return;

          // Normalize the lookup time string so it will always find the right cue
          // python rounds the float 3.0 to "3.0" and JS will round the same to "3".
          // A cue's end and start time values are to 3 decimal places, the video's
          // current time has no decimal place limiter. Both of these cases should
          // be handled here.
          const cueLookupTime = parseFloat(startTime);
          let lookupTimeString = cueLookupTime.toString();
          const lookupStringSplit = lookupTimeString.split('.');

          if (lookupStringSplit.length == 1) {
            lookupTimeString = lookupTimeString + ".0";
          }
          else if (lookupStringSplit[1].length > 3) {
            lookupTimeString = cueLookupTime.toFixed(3);
          }
          const newCue = subtitlePanel.querySelector(`.editor-subtitle-cue[data-start-time='${lookupTimeString}']`);
          if (!newCue) {
            displayUserMessage("warning", "Unable to automatically find the new cue, this may be because it has the same start time as another cue, or something went wrong while creating the cue.");
            return;
          }
          const cueTA = newCue.querySelector(".editor-subtitle-cue-content");
          if (cueTA) {
            cueTA.focus();
          }
          else {
            displayUserMessage("warning", "Unable to automatically focus on the new cue's content textbox. This may be because the cue has the same start time as another cue.");
          }
          return;
        }

        // handle cue deletion
        if (e?.target?.closest('.editor-subtitle-cue-delete')) {
          e.preventDefault();
          const editorSubtitleCueEl = e.target.closest('.editor-subtitle-cue');
          const cueElements = Array.from(subtitlePanel.querySelectorAll(".editor-subtitle-cue"));
          const cues = this.collectCues();
          // use splice to allow cue marked for deletion to still appear unless the deletion is successful
          cues.splice(cueElements.indexOf(editorSubtitleCueEl), 1);
          this.saveCues(cues);
          return;
        }

        // handle video time seek on cue start or text content input selection
        if (e?.target?.closest(".editor-subtitle-cue-start, .editor-subtitle-cue-content")) {
          const parentCueWrapper = e.target.closest(".editor-subtitle-cue");
          const cueStartTime = parentCueWrapper.dataset["startTime"];
          this.seekVideoTo(parseFloat(cueStartTime));
          return;
        }

        // handle video time seek to cue end time on end time input selection
        if (e?.target?.closest(".editor-subtitle-cue-end")) {
          const cueEndTimeInput = e.target.closest(".editor-subtitle-cue-end");
          this.seekVideoTo(parseFloat(cueEndTimeInput.dataset["endTime"]));
          return;
        }

        // handle find and replace header click. Don't use closest because if the user clicks empty space in
        // the header's content, it will unexpectedly hide find and replace.
        const targetId = e?.target?.id;
        if (targetId == "cue-far-header" || targetId == "cue-far-header-text" || targetId == "cue-far-header-img") {
          const header = document.getElementById("cue-far-wrapper");
          header.classList.toggle("cue-far-hidden");
          return;
        }

        // handle the replace function of the find and replace feature
        // handles whole word replace only
        if (e?.target?.id == "execute-far-button") {
          const replaceButton = e.target;
          if (replaceButton.disabled == true) {
            return;
          }
          const findInput = document.getElementById("cue-find-input");
          const replaceInput = document.getElementById("cue-replace-input");
          if (!findInput || !replaceInput) {
            displayUserMessage("error", "Failed to locate the inputs for the find and replace function.");
            return;
          }
          // I don't think most users will want to use this tool to
          // delete words or replace words with whitespace.
          if (replaceInput.value.trim() == "") {
            return;
          }
          const findWord = normalizeCueSearchText(findInput.value);
          // An empty pattern matches between every pair of non-word characters,
          // so replacing with it would insert the replacement all over every cue.
          if (findWord == "") {
            replaceButton.disabled = true;
            return;
          }
          // Unlike the search text, the replacement is used exactly as typed (not trimmed),
          // so a user can deliberately include spacing around it.
          const replaceWord = replaceInput.value;
          const pattern = buildCueWordPattern(findWord);
          const cues = this.collectCues();
          for (const cue of cues) {
            const normalizedPayload = cue.payload.normalize("NFC");
            // Only rewrite cues that match, so cues without a match keep their stored text
            // (including its Unicode form) untouched. search() ignores the g flag's lastIndex.
            if (normalizedPayload.search(pattern) !== -1) {
              cue.payload = normalizedPayload.replace(pattern, () => replaceWord);
            }
          }

          // Disable straight away so a second click (e.g. a double-click) can't start
          // another replace while this one saves. Cancel any pending count, which could
          // otherwise re-enable the button mid-save.
          clearTimeout(cueTextFindTimerRef);
          replaceButton.disabled = true;
          const searchedText = findInput.value;
          const saved = await this.saveCues(cues);

          // Loading another track replaces these elements; leave the new panel alone.
          if (!findInput.isConnected) return;
          // The user started a new search during the save; its own count handles the button.
          if (findInput.value !== searchedText) return;
          if (saved) {
            // Setting the value in code fires no input event, so clear the count here too.
            findInput.value = "";
            const cueMatchCountEl = document.getElementById("cue-find-match-count");
            if (cueMatchCountEl) cueMatchCountEl.textContent = "";
          } else {
            // Keep the search so the user can retry; recount against the unchanged cues.
            updateCueFindCount();
          }
          return;
        }
      });

      function isACueInput(targetEl) {
        return targetEl?.closest(".editor-subtitle-cue-start, .editor-subtitle-cue-end, .editor-subtitle-cue-content");
      }

      // focusout watcher: leaving a cue field saves any unsent edits. Unlike "change", this
      // also catches an edit that returns a field to the value it had when focused, e.g.
      // after a failed Enter save (which leaves the field in place) the user undoes the edit.
      subtitlePanel.addEventListener("focusout", (e) => {
        const cueInput = e?.target;
        if (!canEditCues() || !isACueInput(cueInput)) return;
        // Defer until any in-progress re-render of the cue list finishes, so a field that
        // loses focus because it was replaced isn't compared against a half-built list.
        queueMicrotask(() => {
          if (!cueInput.isConnected) return;
          const cues = this.collectCues();
          if (JSON.stringify(cues) === this.sentCueState) return;
          this.saveCues(cues);
        });
      });

      // keydown watcher
      subtitlePanel.addEventListener("keydown", (e) => {
        if (canEditCues() && isACueInput(e?.target) && e.key == "Enter" && !e.shiftKey) {
          e.preventDefault();
          this.saveCues(this.collectCues());
          return;
        }
      });

      // input watcher
      subtitlePanel.addEventListener("input", (e) => {
        // cue autosave updater
        if (canEditCues() && isACueInput(e?.target)) {
          e.preventDefault();
          if (JSON.stringify(this.collectCues()) === this.sentCueState) {
            saveStatus.settle("subtitle-cues");
          } else {
            saveStatus.wait("subtitle-cues");
          }
          return;
        }

        // cue find and replace search input
        if (e?.target?.id == "cue-find-input") {
          searchCuesForText();
          return;
        }
      });
    }

    async loadSubtitleTrack(trackId) {
      try {
        const subtitlesResponse = await fetch(
          `/subtitles/${trackId}/editable/?content_id=${encodeURIComponent(this.contentId)}`
        );
        if (!subtitlesResponse.ok) {
          displayUserMessage("error", "An error occurred while retrieving the subtitle cues. Please try again or refresh the page.");
          return false;
        }
        const subtitlesPanelContentHTML = await subtitlesResponse.text();
        document.getElementById("subtitle-panel-content").outerHTML = subtitlesPanelContentHTML;
        this.selectedSubtitleTrackId = trackId;
        this.sentCueState = JSON.stringify(this.collectCues());
        saveStatus.settle("subtitle-cues");
        document.getElementById(`cap-track-${trackId}-button`)?.click();
        document.getElementById("open-subtitle-track-edit-modal").disabled = false;
        document.getElementById("export-subtitle-track-button").disabled = false;
        document.getElementById("open-remove-subtitle-track-modal").disabled = false;
        document.getElementById("open-delete-subtitle-track-modal").disabled =
          !document.getElementById("delete-subtitle-track");
        return true;
      } catch {
        displayUserMessage("error", "Failed to load subtitle track");
        return false;
      } finally {
        const subtitleSelectInput = document.getElementById("subtitles-track-selector");
        if (subtitleSelectInput) subtitleSelectInput.value = this.selectedSubtitleTrackId || "";
      }
    }

    async checkForAndLoadSubtitleTrack() {
      const pageUrl = new URL(window.location.href);
      const trackId = pageUrl.searchParams.get("subtitle_track");
      const showSubtitles = trackId || pageUrl.searchParams.get("panel") === "subtitles";
      const subtitlePanel = document.getElementById("subtitle-editor-panel");
      if (!showSubtitles || !subtitlePanel) return;
      pageUrl.searchParams.delete("panel");
      window.history.replaceState(window.history.state, "", pageUrl);

      try {
        if (subtitlePanel.classList.contains("subtitle-editor-panel-hidden")) {
          document.getElementById("annotation-panel-switch")?.click();
        }
        if (!trackId) return;
        if (!await this.loadSubtitleTrack(trackId)) return;
        pageUrl.searchParams.delete("subtitle_track");
        window.history.replaceState(window.history.state, "", pageUrl);
      } catch {
        displayUserMessage("warning", "An error occurred while trying to load the selected subtitle track. Please select the track again.");
      }
    }

    watchAndHandleSubtitleTrackChange() {
      const subtitleSelectInput = document.getElementById("subtitles-track-selector");
      if (!subtitleSelectInput) return;

      subtitleSelectInput.addEventListener("change", async () => {
        const trackId = subtitleSelectInput.value;
        if (!trackId || subtitleSelectInput.disabled) return;
        subtitleSelectInput.disabled = true;
        try {
          if (!await this.loadSubtitleTrack(trackId)) return;
        } catch {
          displayUserMessage("error", "Failed to select subtitle track.");
        } finally {
          subtitleSelectInput.disabled = false;
        }
      });
    }


    watchForSubtitleTrackCreation() {
      const dialog = document.getElementById("subtitle-track-options-modal");
      if (!dialog) return;

      // A form re-rendered with errors keeps the rejected values as its defaults,
      // so closing puts back the forms as they first loaded.
      const pristineForms = Array.from(
        dialog.querySelectorAll(".subtitle-track-creation-form"), (form) => form.cloneNode(true)
      );
      dialog.addEventListener("close", () => {
        for (const form of pristineForms) {
          document.getElementById(form.id)?.replaceWith(form.cloneNode(true));
        }
      });

      dialog.addEventListener("submit", async (event) => {
        const form = event.target;
        if (!form.classList.contains("subtitle-track-creation-form")) return;
        event.preventDefault();
        if (form.dataset.submitting === "true") return;

        const body = new FormData(form);
        const controls = Array.from(form.elements);
        const disabledStates = controls.map((control) => control.disabled);
        form.dataset.submitting = "true";
        controls.forEach((control) => { control.disabled = true; });
        try {
          await Promise.allSettled(this.subtitleCueSaves);
          const response = await fetch(form.action, {
            method: "POST",
            headers: { "X-CSRFToken": getCSRFToken() },
            body
          });
          if (!response.ok) {
            if (response.status === 400 && response.headers.get("Content-Type")?.includes("text/html")) {
              const html = new DOMParser().parseFromString(await response.text(), "text/html");
              const renderedForm = html.getElementById(form.id);
              if (renderedForm) {
                form.replaceWith(renderedForm);
                renderedForm.querySelector('[aria-invalid="true"]')?.focus();
              }
            } else {
              displayUserMessage("error", "Failed to create subtitle track.");
            }
            return;
          }
          const track = await response.json();
          const reloadUrl = new URL(window.location.href);
          reloadUrl.searchParams.set("subtitle_track", track.id);
          window.location.replace(reloadUrl.href);
        } catch {
          displayUserMessage("error", "Failed to create subtitle track");
        } finally {
          controls.forEach((control, index) => { control.disabled = disabledStates[index]; });
          delete form.dataset.submitting;
        }
      });
    }

    // The edit dialog is re-rendered with each loaded track, so listen on the panel.
    watchForSubtitleTrackEditing() {
      const panel = document.getElementById("subtitle-editor-panel");
      if (!panel) return;

      // "cancel" doesn't bubble, so catch it on the way down.
      panel.addEventListener("cancel", (event) => {
        if (event.target.id === "edit-subtitle-track-modal" && this.subtitleTrackEditBusy) {
          event.preventDefault();
        }
      }, true);
      panel.addEventListener("submit", (event) => {
        if (event.target.id !== "subtitle-track-edit-form") return;
        event.preventDefault();
        const form = event.target;
        this.submitSubtitleTrackEdit(form.action, new FormData(form));
      });
      panel.addEventListener("click", (event) => {
        const copyButton = event.target.closest("#subtitle-track-copy");
        if (copyButton) this.submitSubtitleTrackEdit(copyButton.dataset.copyUrl, null, true);
      });
    }

    async submitSubtitleTrackEdit(url, body, copying = false) {
      if (this.subtitleTrackEditBusy) return;
      this.subtitleTrackEditBusy = true;

      const dialog = document.getElementById("edit-subtitle-track-modal");
      const status = document.getElementById("subtitle-track-edit-status");
      const controls = Array.from(dialog.querySelectorAll("button, input, select"));
      const disabledStates = controls.map((control) => control.disabled);
      controls.forEach((control) => { control.disabled = true; });
      status.textContent = copying ? "Copying track…" : "Saving changes…";
      dialog.setAttribute("aria-busy", "true");
      try {
        // A queued cue save must finish before a replacement or copy can start.
        await Promise.allSettled(this.subtitleCueSaves);
        const response = await fetch(url, {
          method: "POST",
          headers: { "X-CSRFToken": getCSRFToken() },
          body
        });
        if (!response.ok) {
          const form = document.getElementById("subtitle-track-edit-form");
          if (form && response.status === 400 && response.headers.get("Content-Type")?.includes("text/html")) {
            const html = new DOMParser().parseFromString(await response.text(), "text/html");
            const renderedForm = html.getElementById(form.id);
            if (renderedForm) {
              form.replaceWith(renderedForm);
              renderedForm.querySelector('[aria-invalid="true"]')?.focus();
              return;
            }
          }
          displayUserMessage("error", "Failed to edit subtitle track.");
          return;
        }
        const track = await response.json();
        const reloadUrl = new URL(window.location.href);
        reloadUrl.searchParams.set("subtitle_track", track.id);
        window.location.replace(reloadUrl.href);
      } catch {
        displayUserMessage("error", "Failed to edit subtitle track.");
      } finally {
        controls.forEach((control, index) => { control.disabled = disabledStates[index]; });
        this.subtitleTrackEditBusy = false;
        status.textContent = "";
        dialog.removeAttribute("aria-busy");
      }
    }

    // Reopens `trackId` in the subtitle editor after the reload, if given.
    async requestAndReload(url, failureMessage, { method = "POST", body, trackId, showSubtitles = trackId != null } = {}) {
      try {
        // Reloading mid-save would lose the user's latest cue edits.
        await Promise.allSettled(this.subtitleCueSaves);
        const response = await fetch(url, {
          method,
          headers: { "X-CSRFToken": getCSRFToken(), "Content-Type": "application/json" },
          body
        });
        if (!response.ok) {
          displayUserMessage("error", failureMessage);
          return;
        }
        if (!showSubtitles) {
          window.location.reload();
          return;
        }
        const reloadUrl = new URL(window.location.href);
        reloadUrl.searchParams.set("panel", "subtitles");
        if (trackId != null) reloadUrl.searchParams.set("subtitle_track", trackId);
        window.location.replace(reloadUrl.href);
      } catch {
        displayUserMessage("error", failureMessage);
      }
    }

    watchForSubtitleTrackAdding() {
      const form = document.getElementById("subtitle-track-use-existing-form");
      if (!form) return;

      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const button = document.getElementById("subtitle-track-use-existing-button");
        const option = document.getElementById("subtitle-track-use-existing-selector").selectedOptions[0];
        if (!option?.value || button.disabled) return;
        button.disabled = true;
        await this.requestAndReload(
          `/content/${this.contentId}/subtitles/${option.value}/attach/`,
          "Failed to add the subtitle track.",
          { trackId: option.value }
        );
        button.disabled = false;
      });
    }

    watchForSubtitleTrackRemoval() {
      // The dialog is re-rendered with each loaded track, so listen on the panel.
      document.getElementById("subtitle-editor-panel")?.addEventListener("click", async (event) => {
        const button = event.target.closest("#remove-subtitle-track-confirm");
        const trackId = this.selectedSubtitleTrackId;
        if (!button || !trackId || button.disabled) return;
        button.disabled = true;
        await this.requestAndReload(
          `/content/${this.contentId}/subtitles/${trackId}/detach/`,
          "Failed to remove the subtitle track from this video.",
          { showSubtitles: true }
        );
        button.disabled = false;
      });
    }

    watchForSubtitleTrackDeletion() {
      this.watchForDeleteOrTransfer(
        "delete-subtitle-track",
        () => `/subtitles/${this.selectedSubtitleTrackId}/delete/`,
        { showSubtitles: true }
      );
    }

    collectCues() {
      const rawCues = document.getElementsByClassName("editor-subtitle-cue");
      const cues = [];
      for (let cue of rawCues) {
        const listIndex = cues.length;
        // gather elements to extract data from
        const payloadEl = cue.querySelector(".editor-subtitle-cue-content");
        const startTimeEl = cue.querySelector(".editor-subtitle-cue-start");
        const endTimeEl = cue.querySelector(".editor-subtitle-cue-end");

        // extract the data and package into array to send to backend
        cues.push({
          type: "CUE",
          payload: payloadEl.value,
          start_time: startTimeEl.value,
          end_time: endTimeEl.value,
          [CUE_LIST_INDEX]: listIndex,
        });
      }
      return cues;
    }

    // Replaces the cue list with the server's rendering of `sentCues` and puts focus back on
    // the matching field. The server sorts cues by start time and renders each with
    // data-sent-index (its position in `sentCues`), and each sent cue still carries the position
    // collectCues gave its element, so the focused field's cue can be followed even if it moved.
    replaceCueListKeepingFocus(listEl, html, sentCues) {
      const focused = document.activeElement;
      const field = listEl.contains(focused) ? focused.closest(CUE_FIELD_SELECTOR) : null;
      let restore = null;
      if (field) {
        const cueEls = Array.from(listEl.querySelectorAll(".editor-subtitle-cue"));
        const listIndex = cueEls.indexOf(field.closest(".editor-subtitle-cue"));
        const textField = field.matches("input, textarea");
        restore = {
          listIndex,
          sentIndex: sentCues.findIndex((cue) => cue[CUE_LIST_INDEX] === listIndex),
          fieldClass: CUE_FIELD_SELECTOR.split(", ").find((selector) => field.matches(selector)),
          selection: textField
            ? [field.selectionStart, field.selectionEnd, field.selectionDirection]
            : null,
          fieldScrollTop: field.scrollTop,
        };
      }
      const listScrollTop = listEl.scrollTop;

      listEl.innerHTML = html;
      listEl.scrollTop = listScrollTop;
      if (!restore) return;

      // The focused cue was sent, so follow it to wherever the sort put it. Otherwise it was the
      // deleted cue: move to the cue that took its place, or the new last cue, keeping the same
      // kind of field so that, e.g., repeated deletes can walk down the list.
      let cueEl = restore.sentIndex !== -1
        ? listEl.querySelector(`.editor-subtitle-cue[data-sent-index="${restore.sentIndex}"]`)
        : null;
      if (!cueEl) {
        const cueEls = listEl.querySelectorAll(".editor-subtitle-cue");
        cueEl = cueEls[Math.min(restore.listIndex, cueEls.length - 1)] ?? null;
      }
      const target = cueEl?.querySelector(restore.fieldClass)
        ?? document.getElementById("add-new-subtitle-button");
      if (!target) return;
      target.focus();
      if (restore.sentIndex !== -1 && restore.selection && target.matches("input, textarea")) {
        // The value can differ from the one sent (e.g. times are reformatted); clamp to it.
        const [start, end, direction] = restore.selection;
        const length = target.value.length;
        target.setSelectionRange(Math.min(start, length), Math.min(end, length), direction);
        target.scrollTop = restore.fieldScrollTop;
      }
    }

    async saveCues(cues) {
      if (document.getElementById("subtitle-panel-content")?.dataset.canEdit !== "true") return false;
      const trackId = this.selectedSubtitleTrackId;
      const originalCueState = JSON.stringify(this.collectCues());
      this.sentCueState = originalCueState;
      // sentCueState stands for what the server has. After a failure that is unknown: the edit
      // may or may not have been stored (e.g. the response was lost). Forget it, so leaving a cue
      // field saves whatever the cues are then, and the input watcher never shows them as saved.
      // If sentCueState no longer matches, a later save replaced it and will settle it itself.
      const forgetSentCueState = () => {
        if (this.selectedSubtitleTrackId !== trackId) return;
        if (this.sentCueState === originalCueState) this.sentCueState = null;
      };
      saveStatus.settle("subtitle-cues");
      const save = (async () => {
        try {
          const updateResponse = await savePost(
            `/subtitles/${trackId}/update-cues/`,
            JSON.stringify({
              cues: cues,
              seconds_nudge: 0,
              nudge_excluded_cues: [],
            })
          );
          if (this.selectedSubtitleTrackId !== trackId) return false;
          if (!updateResponse.ok) {
            forgetSentCueState();
            displayUserMessage("error", "Failed to save changes to subtitle cues.");
            return false;
          }
          const html = await updateResponse.text();
          if (this.selectedSubtitleTrackId !== trackId) return false;
          // The sentCueState should be updated to the most recent change. But if there
          // was a change made while the save was in progress, we don't want to save the
          // current state because it is now out of date.
          if (JSON.stringify(this.collectCues()) !== originalCueState) return true;
          this.replaceCueListKeepingFocus(document.getElementById("subtitle-panel-list"), html, cues);
          this.sentCueState = JSON.stringify(this.collectCues());
          saveStatus.settle("subtitle-cues");
          window.dispatchEvent(this.annotationUpdatedEvent);

          return true;
        } catch {
          forgetSentCueState();
          displayUserMessage("error", "Failed to save changes to subtitle cues");
          return false;
        }
      })();
      this.subtitleCueSaves.add(save);
      try {
        return await save;
      } finally {
        this.subtitleCueSaves.delete(save);
      }
    }
}

function editorInit() {
  // Initialize when DOM is ready
  let editor;
  if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', () => {
          editor = new Editor();
      });
  } else {
      editor = new Editor();
  }
  editor.setUpAnnotationPanelClickListeners();
}

function showUnplayableVideoNotice(video) {
    if (document.getElementById('editor-video-error-banner')) return;
    const banner = document.createElement('div');
    banner.id = 'editor-video-error-banner';
    banner.className = 'editor-video-error-banner';
    banner.setAttribute('role', 'alert');
    const label = document.createElement('strong');
    label.textContent = 'This video cannot be played, so the editor could not start.';
    const youtubeDetail = video?.tagName === 'YOUTUBE-VIDEO'
        ? ' A YouTube video can be removed, made private, or have embedding turned off by its ' +
          'owner at any time.'
        : '';
    banner.append(
        label,
        document.createTextNode(
            `${youtubeDetail} Tool items already saved for it are unaffected.`
        )
    );
    document.body.prepend(banner);
}

const checkVideo = setInterval(() => {
    const video = document.querySelector('#video-player');
    if (video?.error) {
      clearInterval(checkVideo);
      showUnplayableVideoNotice(video);
      return;
    }
    if (video && !isNaN(video.duration) && window?.videoPlayer) {
      clearInterval(checkVideo);
      editorInit();
    }
}, 100);

import { SubtitleSidebar } from "./SubtitleSidebar.js";
import { formatSecondsToString, animateDuringPlayback, applyBlurMaskRect, drawCues } from "./utils.js";
import { rectAtTime } from "./video-geometry.js";

export class AnnotationPlayer {
  constructor(options = {}) {
    this.container = this._getElement(options.container);
    if (!this.container) {
      throw new Error('AnnotationPlayer requires a container element');
    }
    if (
      !this.container.classList.contains('annotation-player-container')
    ) {
      throw new Error(
       'AnnotationPlayer container must have the "annotation-player-container" class.'
      );
    }

    this.videoElem = this._getElement(options.video) || this.container.querySelector('video');
    if (!this.videoElem) {
      this.videoElem = document.createElement('video');
    }

    let videoWrapper = this.videoElem.closest('.video-wrapper');
    if (!videoWrapper) {
      videoWrapper = document.createElement('div');
      videoWrapper.className = 'video-wrapper';
      if (this.videoElem.parentNode === this.container) {
        this.container.insertBefore(videoWrapper, this.videoElem);
      } else {
        this.container.appendChild(videoWrapper);
      }
      videoWrapper.appendChild(this.videoElem);
    }
    this.videoWrapper = videoWrapper;

    // CSS sizes the frame to the picture. The video and everything drawn over it fill the frame,
    // so blurs line up with the picture.
    this.videoFrame = document.createElement('div');
    this.videoFrame.className = 'video-frame';
    this.videoElem.replaceWith(this.videoFrame);
    this.videoFrame.appendChild(this.videoElem);

    this.annotationBox = this._getElement(options.annotationBox) ||
                               this.videoWrapper.querySelector('.annotation-box');
    if (!this.annotationBox) {
      this.annotationBox = document.createElement('div');
      this.annotationBox.className = 'annotation-box';
      this.annotationBox.id = "annotation-box";
    }
    this.videoFrame.appendChild(this.annotationBox);
    this.messageIsShowing = false;

    // Shown during a blank, and always for audio (see AnnotationPlayer.css); YouTube content has its own layer.
    if (this.videoElem.tagName === 'VIDEO') {
      this.captionLayer = document.createElement('div');
      this.captionLayer.className = 'caption-layer';
      this.videoElem.after(this.captionLayer);
      const drawShowingCues = () => drawCues(
        this.captionLayer,
        Array.from(this.videoElem.textTracks)
          .filter((track) => track.mode === 'showing')
          .flatMap((track) => Array.from(track.activeCues)),
      );
      // cuechange doesn't bubble, but capturing on the <video> catches it from each <track> child.
      this.videoElem.addEventListener('cuechange', drawShowingCues, true);
      this.videoElem.textTracks.addEventListener('change', drawShowingCues);
      this.videoElem.textTracks.addEventListener('removetrack', drawShowingCues);
    }

    if (!this.annotationBox.querySelector('.bezel-icon')) {
      const bezelIcon = document.createElement('div');
      bezelIcon.className = 'bezel-icon';
      this.annotationBox.appendChild(bezelIcon);
    }
    if (!this.annotationBox.querySelector('.bezel-text')) {
      const bezelText = document.createElement('div');
      bezelText.className = 'bezel-text';
      this.annotationBox.appendChild(bezelText);
    }

    this.editorMode = options.editorMode === true;
    this.disabledControls = options.disabledControls || [];
    this._createControls();
    this.videoElem.controls = false;

    this.allowFastPlayback = options.allowFastPlayback !== false;
    // Ignore allow_captions restriction in editor mode so subtitles can still be edited/previewed.
    this.allowCaptions = options.allowCaptions !== false || this.editorMode;
    this.allowTranslations = options.allowTranslations !== false || this.editorMode;
    // Ignore clips_only restriction in editor mode.
    this.clipsOnly = options.clipsOnly === true && !this.editorMode;
    this.translationOptions = this.editorMode
      ? {}
      : { translationLanguages: options.translationLanguages, translate: options.translate };
    this.playbackRates = options.playbackRates || [0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0];
    if (!this.allowFastPlayback) {
      this.playbackRates = this.playbackRates.filter(rate => rate <= 1.0);
    }
    this.state = {
      playing: false,
      started: false,
      currentTime: 0,
      playbackRate: 1.0,
      volume: 1.0,
      muted: false,
      fullscreen: false,
      mouseInactive: false,
      hovering: false,
      controlsHovering: false,
    };

    if (this.controls.volumeBtn) {
      this._updateVolumeIcon();
    }

    this.annotations = [];
    this.subtitleTrackBlobUrls = []; // Store subtitle track blob URLs for cleanup
    this.currently = { muting: -1, blanking: -1, screenBlurring: -1, pausing: new Set() };

    this.mouseTimer = null;
    this.controlsTimeout = null;
    this.timeCache = 0;
    this.lastFrameTime = null; // Null after a seek, when no playback led up to the current time
    this.isDragging = false;
    this.wasPlayingBeforeDrag = false;
    this.draggingRAF = null; // Track requestAnimationFrame for dragging

    if (options.tracks && Array.isArray(options.tracks)) {
      this._loadSubtitleTracks(this._allowedSubtitleTracks(options.tracks));
    }

    this.subtitleSidebar = null;
    this._enableSubtitleSidebar = options.subtitleSidebar === true && this.allowCaptions;

    this.clips = options.clips || [];

    this.setupEventListeners();
  }

  static NO_CLIPS_DEFINED_MESSAGE = "This video's settings have been limited to pre-defined clips, but no clips have been defined by the instructor. The instructor must either remove the setting or define clips in the editor.";

  static icons = {
    playPauseBtn: {
      play: `<svg height="100%" version="1.1" viewBox="0 0 36 36" width="100%"><path d="M 12,26 18.5,22 18.5,14 12,10 z M 18.5,22 25,18 25,18 18.5,14 z"></path></svg>`,
      pause: `<svg height="100%" version="1.1" viewBox="0 0 36 36" width="100%"><path d="M 12,26 16,26 16,10 12,10 z M 21,26 25,26 25,10 21,10 z"></path></svg>`,
      replay: `<svg height="100%" version="1.1" viewBox="0 0 36 36" width="100%"><path d="M 18,11 V 7 l -5,5 5,5 v -4 c 3.3,0 6,2.7 6,6 0,3.3 -2.7,6 -6,6 -3.3,0 -6,-2.7 -6,-6 H 10 c 0,4.4 3.6,8 8,8 4.4,0 8,-3.6 8,-8 0,-4.4 -3.6,-8 -8,-8 z"></path></svg>`
    },
    volume: {
      mute: `<svg height="100%" version="1.1" viewBox="0 0 36 36" width="100%"><path d="m 21.48,17.98 c 0,-1.77 -1.02,-3.29 -2.5,-4.03 v 2.21 l 2.45,2.45 c .03,-0.2 .05,-0.41 .05,-0.63 z m 2.5,0 c 0,.94 -0.2,1.82 -0.54,2.64 l 1.51,1.51 c .66,-1.24 1.03,-2.65 1.03,-4.15 0,-4.28 -2.99,-7.86 -7,-8.76 v 2.05 c 2.89,.86 5,3.54 5,6.71 z M 9.25,8.98 l -1.27,1.26 4.72,4.73 H 7.98 v 6 H 11.98 l 5,5 v -6.73 l 4.25,4.25 c -0.67,.52 -1.42,.93 -2.25,1.18 v 2.06 c 1.38,-0.31 2.63,-0.95 3.69,-1.81 l 2.04,2.05 1.27,-1.27 -9,-9 -7.72,-7.72 z m 7.72,.99 -2.09,2.08 2.09,2.09 V 9.98 z"></path></svg>`,
      low: `<svg height="100%" version="1.1" viewBox="0 0 36 36" width="100%"><path d="M8,21 L12,21 L17,26 L17,10 L12,15 L8,15 L8,21 Z M19,14 L19,22 C20.48,21.32 21.5,19.77 21.5,18 C21.5,16.26 20.48,14.74 19,14 Z"></path></svg>`,
      medium: `<svg height="100%" version="1.1" viewBox="0 0 36 36" width="100%"><path d="M8,21 L12,21 L17,26 L17,10 L12,15 L8,15 L8,21 Z M19,14 L19,22 C20.48,21.32 21.5,19.77 21.5,18 C21.5,16.26 20.48,14.74 19,14 Z"></path></svg>`,
      high: `<svg height="100%" version="1.1" viewBox="0 0 36 36" width="100%"><path d="M8,21 L12,21 L17,26 L17,10 L12,15 L8,15 L8,21 Z M19,14 L19,22 C20.48,21.32 21.5,19.77 21.5,18 C21.5,16.26 20.48,14.74 19,14 ZM19,11.29 C21.89,12.15 24,14.83 24,18 C24,21.17 21.89,23.85 19,24.71 L19,26.77 C23.01,25.86 26,22.28 26,18 C26,13.72 23.01,10.14 19,9.23 L19,11.29 Z"></path></svg>`
    },
    speed: `<svg height="100%" version="1.1" viewBox="0 0 36 36" width="100%"><path d="M 10,24 18.5,18 10,12 V 24 z M 19,12 V 24 L 27.5,18 19,12 z"></path></svg>`,
    speedLeft: `<svg height="100%" version="1.1" viewBox="0 0 36 36" width="100%"><path d="M 26,24 17.5,18 26,12 V 24 z M 17,12 V 24 L 8.5,18 17,12 z"></path></svg>`,
    captionsBtn: `<svg height="100%" version="1.1" viewBox="0 0 36 36" width="100%"><path d="M11,11 C9.89,11 9,11.9 9,13 L9,23 C9,24.1 9.89,25 11,25 L25,25 C26.1,25 27,24.1 27,23 L27,13 C27,11.9 26.1,11 25,11 L11,11 Z M17,17 L15.5,17 L15.5,16.5 L13.5,16.5 L13.5,19.5 L15.5,19.5 L15.5,19 L17,19 L17,20 C17,20.55 16.55,21 16,21 L13,21 C12.45,21 12,20.55 12,20 L12,16 C12,15.45 12.45,15 13,15 L16,15 C16.55,15 17,15.45 17,16 L17,17 L17,17 Z M24,17 L22.5,17 L22.5,16.5 L20.5,16.5 L20.5,19.5 L22.5,19.5 L22.5,19 L24,19 L24,20 C24,20.55 23.55,21 23,21 L20,21 C19.45,21 19,20.55 19,20 L19,16 C19,15.45 19.45,15 20,15 L23,15 C23.55,15 24,15.45 24,16 L24,17 L24,17 Z"></path></svg>`,
    subtitleSidebarBtn: `<svg viewBox="-6 -6 36 36" fill="currentColor"><rect x="4" y="4" width="16" height="16" rx="2" fill="none" stroke="currentColor" stroke-width="2"/><path d="M8 8h8M8 12h8M8 16h5" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>`,
    clipsBtn: `<svg viewBox="-8 -8 40 40" fill="currentColor" width="100%" height="100%"><path d="M9.64,7.64c0.23-0.5,0.36-1.05,0.36-1.64c0-2.21-1.79-4-4-4S2,3.79,2,6s1.79,4,4,4c0.59,0,1.14-0.13,1.64-0.36L10,12l-2.36,2.36 C7.14,14.13,6.59,14,6,14c-2.21,0-4,1.79-4,4s1.79,4,4,4s4-1.79,4-4c0-0.59-0.13-1.14-0.36-1.64L12,14l7,7h3v-1L9.64,7.64z M6,8 C4.9,8,4,7.11,4,6s0.9-2,2-2s2,0.89,2,2S7.1,8,6,8z M6,20c-1.1,0-2-0.89-2-2s0.9-2,2-2s2,0.89,2,2S7.1,20,6,20z M12,12.5 c-0.28,0-0.5-0.22-0.5-0.5s0.22-0.5,0.5-0.5s0.5,0.22,0.5,0.5S12.28,12.5,12,12.5z M19,3l-6,6l2,2l7-7V3H19z"/></svg>`,
    fullscreenBtn: {
      enter: `<svg height="100%" version="1.1" viewBox="0 0 36 36" width="100%"><g><path d="m 10,16 2,0 0,-4 4,0 0,-2 L 10,10 l 0,6 0,0 z"></path></g><g><path d="m 20,10 0,2 4,0 0,4 2,0 L 26,10 l -6,0 0,0 z"></path></g><g><path d="m 24,24 -4,0 0,2 L 26,26 l 0,-6 -2,0 0,4 0,0 z"></path></g><g><path d="M 12,20 10,20 10,26 l 6,0 0,-2 -4,0 0,-4 0,0 z"></path></g></svg>`,
      exit: `<svg height="100%" version="1.1" viewBox="0 0 36 36" width="100%"><g><path d="m 14,14 -4,0 0,2 6,0 0,-6 -2,0 0,4 0,0 z"></path></g><g><path d="m 22,14 0,-4 -2,0 0,6 6,0 0,-2 -4,0 0,0 z"></path></g><g><path d="m 20,26 2,0 0,-4 4,0 0,-2 -6,0 0,6 0,0 z"></path></g><g><path d="m 10,22 4,0 0,4 2,0 0,-6 -6,0 0,2 0,0 z"></path></g></svg>`
    }
  };

  _setVideoAspect() {
    const aspect = this.videoElem.videoWidth / this.videoElem.videoHeight;
    if (aspect > 0 && Number.isFinite(aspect)) {
      this.videoWrapper.style.setProperty('--video-aspect', aspect);
    }
  }

  _getElement(selector) {
    if (!selector) return null;
    if (selector instanceof HTMLElement) return selector;
    if (typeof selector === 'string') return document.querySelector(selector);
    return null;
  }

  _createControls() {
    this.controls = {};

    const controlBarHTML = `
      <div class="video-controls">
        <div class="scrubber">
          <div class="scrubber-buffered"></div>
          <div class="scrubber-progress"></div>
          <div class="scrubber-dot"></div>
        </div>
        <div class="bottom-controls">
          <div class="left-controls">
            <button class="play-pause-btn" aria-label="Play/Pause"></button>
            <div class="volume-controls">
              <button class="volume-btn" aria-label="Mute/Unmute"></button>
              <input type="range" class="volume-slider" min="0" max="1" step="0.1" value="1" aria-label="Volume">
            </div>
            <div class="play-time">0:00 / 0:00</div>
          </div>
          <div class="right-controls">
            <div class="speed-btn-wrapper" style="position:relative;display:inline-block;">
              <button class="speed-btn" aria-label="Playback Speed"><span class="speed-text">1x</span></button>
              <div class="speed-menu" style="display:none;position:absolute;bottom:100%;right:0;z-index:100;background:#222;color:#fff;border-radius:4px;box-shadow:0 2px 8px rgba(0,0,0,0.2);padding:4px 0;min-width:60px;"></div>
            </div>
            <div class="clips-btn-wrapper" style="position:relative;display:inline-block;display:none;">
              <button class="clips-btn" aria-label="Clips"></button>
              <div class="clips-menu" style="display:none;position:absolute;bottom:100%;right:0;z-index:100;background:#222;color:#fff;border-radius:4px;box-shadow:0 2px 8px rgba(0,0,0,0.2);padding:4px 0;min-width:150px;"></div>
            </div>
            <div class="captions-btn-wrapper" style="position:relative;display:inline-block;display:none;">
              <button class="captions-btn" aria-label="Captions"></button>
              <div class="captions-menu" style="display:none;position:absolute;bottom:100%;right:0;z-index:100;background:#222;color:#fff;border-radius:4px;box-shadow:0 2px 8px rgba(0,0,0,0.2);padding:4px 0;min-width:100px;"></div>
            </div>
            <button class="subtitle-sidebar-btn" aria-label="Subtitle sidebar" style="display:none;"></button>
            <button class="fullscreen-btn" aria-label="Fullscreen"></button>
          </div>
        </div>
      </div>
    `;

    // The player overlays its controls on the picture; the editor shows them below it.
    const controlsRoot = this.editorMode ? this.container : this.videoFrame;
    const tempControlsDiv = document.createElement('div');
    tempControlsDiv.innerHTML = controlBarHTML;
    while (tempControlsDiv.firstChild) {
      controlsRoot.appendChild(tempControlsDiv.firstChild);
    }

    // Store references to controls (skip disabled ones)
    if (!this.disabledControls.includes('playPauseBtn')) {
      this.controls.playPauseBtn = controlsRoot.querySelector('.play-pause-btn');
      this.controls.playPauseBtn.innerHTML = AnnotationPlayer.icons.playPauseBtn.play;
    }
    if (!this.disabledControls.includes('volume')) {
        this.controls.volumeBtn = controlsRoot.querySelector('.volume-btn');
        this.controls.volumeSlider = controlsRoot.querySelector('.volume-slider');
    }
    if (!this.disabledControls.includes('scrubber')) {
      this.controls.scrubber = controlsRoot.querySelector('.scrubber');
      this.controls.scrubberBuffered = controlsRoot.querySelector('.scrubber-buffered');
      this.controls.scrubberProgress = controlsRoot.querySelector('.scrubber-progress');
      this.controls.scrubberDot = controlsRoot.querySelector('.scrubber-dot');
    }
    if (!this.disabledControls.includes('playTime')) {
      this.controls.playTime = controlsRoot.querySelector('.play-time');
    }
    if (!this.disabledControls.includes('speedBtn')) {
      this.controls.speedBtnWrapper = controlsRoot.querySelector('.speed-btn-wrapper');
      this.controls.speedBtn = controlsRoot.querySelector('.speed-btn');
      this.controls.speedMenu = controlsRoot.querySelector('.speed-menu');
    }
    if (!this.disabledControls.includes('clipsBtn')) {
      this.controls.clipsBtnWrapper = controlsRoot.querySelector('.clips-btn-wrapper');
      this.controls.clipsBtn = controlsRoot.querySelector('.clips-btn');
      this.controls.clipsMenu = controlsRoot.querySelector('.clips-menu');
      this.controls.clipsBtn.innerHTML = AnnotationPlayer.icons.clipsBtn;
    }
    if (!this.disabledControls.includes('captionsBtn')) {
      this.controls.captionsBtnWrapper = controlsRoot.querySelector('.captions-btn-wrapper');
      this.controls.captionsBtn = controlsRoot.querySelector('.captions-btn');
      this.controls.captionsMenu = controlsRoot.querySelector('.captions-menu');
      this.controls.captionsBtn.innerHTML = AnnotationPlayer.icons.captionsBtn;
    }
    if (!this.disabledControls.includes('subtitleSidebarBtn')) {
      this.controls.subtitleSidebarBtn = controlsRoot.querySelector('.subtitle-sidebar-btn');
      this.controls.subtitleSidebarBtn.innerHTML = AnnotationPlayer.icons.subtitleSidebarBtn;
    }
    if (!this.disabledControls.includes('fullscreenBtn')) {
      this.controls.fullscreenBtn = controlsRoot.querySelector('.fullscreen-btn');
      this.controls.fullscreenBtn.innerHTML = AnnotationPlayer.icons.fullscreenBtn.enter;
    }

    this.bezelIcon = this.annotationBox.querySelector('.bezel-icon');
    this.bezelText = this.annotationBox.querySelector('.bezel-text');

    this.disabledControls.forEach(controlName => {
      const classMap = {
        'playPauseBtn': '.play-pause-btn',
        'volume': '.volume-controls',
        'scrubber': '.scrubber',
        'playTime': '.play-time',
        'speedBtn': '.speed-btn-wrapper',
        'clipsBtn': '.clips-btn-wrapper',
        'captionsBtn': '.captions-btn-wrapper',
        'subtitleSidebarBtn': '.subtitle-sidebar-btn',
        'fullscreenBtn': '.fullscreen-btn',
      };
      const selector = classMap[controlName];
      if (selector) {
        const element = controlsRoot.querySelector(selector);
        if (element) element.remove();
      }
    });

    // Set container reference for fullscreen and other operations
    this.controls.container = this.container;
  }

  _conditionallyUpdateControlsIconVisibility() {
    if (this.controls.captionsBtnWrapper && !this.disabledControls.includes('captionsBtn')) {
      const hasTracks = this.videoElem.textTracks.length > 0;
      this.controls.captionsBtnWrapper.style.display = hasTracks ? 'inline-block' : 'none';
    }

    if (this.controls.subtitleSidebarBtn && !this.disabledControls.includes('subtitleSidebarBtn')) {
      this.controls.subtitleSidebarBtn.style.display = this._enableSubtitleSidebar ? 'inline-block' : 'none';
      this._updateSubtitleSidebarButtonDisplay();
    }

    this._updateClipsControls();
  }

  _updateClipsControls() {
    if (this.controls.clipsBtnWrapper && !this.disabledControls.includes('clipsBtn')) {
      const hasClips = this.clips && this.clips.length > 0;
      this.controls.clipsBtnWrapper.style.display = hasClips ? 'inline-block' : 'none';
      if (hasClips) {
        this._renderClipsMenu();
      }
    }
  }

  _updateSubtitleSidebarButtonDisplay() {
    if (!this.controls.subtitleSidebarBtn) return;

    const hasActiveTrack = this._getActiveTrack() !== null;

    if (hasActiveTrack) {
      this.controls.subtitleSidebarBtn.classList.remove('inactive');
      this.controls.subtitleSidebarBtn.disabled = false;
      this.controls.subtitleSidebarBtn.style.cursor = 'pointer';
    } else {
      this.controls.subtitleSidebarBtn.classList.add('inactive');
      this.controls.subtitleSidebarBtn.disabled = true;
      this.controls.subtitleSidebarBtn.style.cursor = 'not-allowed';
    }
  }

  _getActiveTrack() {
    const subtitleTracks = Array.from(this.videoElem.textTracks);
    return subtitleTracks.find(subtitleTrack => subtitleTrack.mode === 'showing' || subtitleTrack.mode === 'hidden') || null;
  }

  _showBezel(icon, text) {
    if (this.bezelTimeout) {
      clearTimeout(this.bezelTimeout);
    }

    if (icon && this.bezelIcon) {
      this.bezelIcon.innerHTML = icon;
      this.bezelIcon.classList.add('show');
    }

    if (text && this.bezelText) {
      this.bezelText.textContent = text;
      this.bezelText.classList.add('show');
    }

    this.bezelTimeout = setTimeout(() => {
      if (this.bezelIcon) this.bezelIcon.classList.remove('show');
      if (this.bezelText) this.bezelText.classList.remove('show');
    }, 800);
  }

  parseHummediaAnnotations(annotationObj) {
    const annotations = [];
    const innerObj = annotationObj["media"][0]["tracks"][0]["trackEvents"];
    for (const humAnno of innerObj) {
      let annotation = {
        label: humAnno.popcornOptions["label"],
        start: humAnno.popcornOptions["start"],
        end: humAnno.popcornOptions["end"],
        details: humAnno.popcornOptions["details"],
        type: humAnno["type"],
      };
      annotations.push(annotation);
    }
    return annotations;
  }

  parseICLegacyAnnotations(annotationObj) {
    const annotations = [];
    for (const icAnno of annotationObj) {
      // The legacy IC format uses "censor" for positional blur boxes and a
      // separate top-level "blur" for whole-screen blur; translate both so
      // they don't collide once "censor" becomes "blur" in the new schema.
      let legacyType = icAnno.options["type"];
      let type = legacyType;
      if (legacyType === "censor") {
        type = "blur";
      } else if (legacyType === "blur") {
        type = "screenBlur";
      }
      let annotation = {
        label: icAnno.options["label"],
        start: icAnno.options["start"],
        end: icAnno.options["end"],
        type: type,
        details: icAnno.options["details"],
      };
      if (annotation.type === "blur") {
        annotation.positions = this.icPositionsToBlurAnchorPoints(
          annotation.details.position,
        );
      }
      annotations.push(annotation);
    }
    return annotations;
  }

  icPositionsToBlurAnchorPoints(positionMap) {
    const times = Object.keys(positionMap || {}).sort(
      (a, b) => parseFloat(a) - parseFloat(b),
    );
    const blurAnchorPoints = [];
    for (const timeKey of times) {
      const [x, y, width, height] = positionMap[timeKey];
      const previous = blurAnchorPoints[blurAnchorPoints.length - 1];
      blurAnchorPoints.push({
        time: parseFloat(timeKey),
        x,
        y,
        width: width ?? previous?.width ?? 15,
        height: height ?? previous?.height ?? 15,
      });
    }
    return blurAnchorPoints;
  }

  parseYvideoV1Annotations(annotationObj) {
    // YVideo v1 (old React app) annotations are typically an array of objects like:
    // { type: "mute", start: 12.5, end: 15.2, label: "Mute", details: { ... } }
    // Sometimes details may be missing or minimal.
    const annotations = [];
    for (const anno of annotationObj) {
      annotations.push({
        label: anno.label || "",
        start: anno.start,
        end: anno.end,
        type: anno.type,
        details: anno.details || {},
        positions: anno.positions || [],
        id: anno.id,
        x: anno.x,
        y: anno.y,
        width: anno.width,
        font_color: anno.font_color,
        font_size_in_rem: anno.font_size_in_rem,
        text: anno.text,
      });
    }
    return annotations;
  }

  loadData(data) {
    if (!data.annotations && Array.isArray(data)) {
      this.annotations = data;
    } else {
      this.annotations = data.annotations || [];

      if (data.clips) {
        // Clip ids change on every edit, so an edited active clip is deselected rather than
        // left pointing at whichever clip now occupies its index.
        const activeClipId = this.clips?.[this.activeClipIndex]?.id;
        this.clips = data.clips;
        const activeIndex = activeClipId === undefined ? -1 : this.clips.findIndex((clip) => clip.id === activeClipId);
        this.activeClipIndex = activeIndex === -1 ? null : activeIndex;
      }

      if (Array.isArray(data.subtitles)) {
        this._replaceSubtitleTracks(this._allowedSubtitleTracks(data.subtitles));
      }
    }

    if (this.annotations.length > 0) {
      const firstAnnotation = this.annotations[0];
      if (firstAnnotation.options) {
        this.annotations = this.parseICLegacyAnnotations(this.annotations);
      } else if (firstAnnotation.type && firstAnnotation.start !== undefined) {
        this.annotations = this.parseYvideoV1Annotations(this.annotations);
      } else if (firstAnnotation.media) {
        this.annotations = this.parseHummediaAnnotations(this.annotations);
      } else {
        console.warn("Unknown annotation format:", firstAnnotation);
        this.annotations = [];
      }
    }
    this.videoElem.disablePictureInPicture = this._mustPlayInPage;
    this._removeDeletedAnnotationElements();
    this._clearAnnotationEffects();
    this.setupVideoElemAnnotations();
    this.renderSkipsOnScrubber();
    this._updateClipHighlighting();
    this._updateClipsControls();
    this.applyAnnotations();

    // Before metadata loads the duration is unknown, so the scrubber marks above were skipped.
    if (this.videoElem.readyState < HTMLMediaElement.HAVE_METADATA) {
      this.videoElem.addEventListener('loadedmetadata', () => {
        this.renderSkipsOnScrubber();
        this.renderClipsOnScrubber();
      }, { once: true });
    }
  }

  // The browser's own players (picture-in-picture, a separate tab, iPhone fullscreen) show the bare
  // video, without the overlay or the instructor's playback limits. Some can also generate and
  // translate subtitles themselves, even for a video that has none.
  get _mustPlayInPage() {
    return this.annotations.length > 0 || this.clips.length > 0 ||
      this.clipsOnly || !this.allowFastPlayback || !this.allowCaptions || !this.allowTranslations;
  }

  // The annotation that muted, blanked, or blurred the screen may no longer exist, so its effect is
  // undone here and applyAnnotations re-applies whatever the new data still calls for.
  _clearAnnotationEffects() {
    this.videoElem.removeEventListener("playing", this._onPlaying);
    if (this.currently.muting !== -1) this.unmute(true);
    if (this.currently.blanking !== -1) this.unblank();
    if (this.currently.screenBlurring !== -1) this.unscreenBlur();
  }

  renderSkipsOnScrubber() {
    if (!this.controls.scrubber || !this.annotations || !this.videoElem.duration) return;

    this.controls.scrubber.querySelectorAll('.skip-on-scrubber').forEach(el => el.remove());

    const skipEvents = this.annotations.filter(event =>
      event.type === 'Skip' || event.type === 'skip'
    );

    skipEvents.forEach(event => {
      const startPercent = (parseFloat(event.start) / this.videoElem.duration) * 100;
      const endPercent = (parseFloat(event.end) / this.videoElem.duration) * 100;

      const skipElement = document.createElement('div');
      skipElement.className = 'skip-on-scrubber';
      skipElement.style.left = `${startPercent}%`;
      skipElement.style.width = `${endPercent - startPercent}%`;

      this.controls.scrubber.appendChild(skipElement);
    });
  }

  renderClipsOnScrubber() {
    if (!this.controls.scrubber || !this.clips || !this.videoElem.duration) return;

    this.controls.scrubber.querySelectorAll('.clip-on-scrubber').forEach(el => el.remove());

    this.clips.forEach((clip, index) => {
      const startPercent = (parseFloat(clip.start) / this.videoElem.duration) * 100;
      const endPercent = (parseFloat(clip.end) / this.videoElem.duration) * 100;

      const clipElement = document.createElement('div');
      clipElement.className = 'clip-on-scrubber' + (index === this.activeClipIndex ? ' active' : '');
      clipElement.dataset.clipIndex = index;
      clipElement.style.left = `${startPercent}%`;
      clipElement.style.width = `${endPercent - startPercent}%`;

      this.controls.scrubber.appendChild(clipElement);
    });
  }

  _renderClipsMenu() {
    if (!this.controls.clipsMenu) return;

    if (this.clipsOnly) {
      this.controls.clipsMenu.innerHTML = '<div class="clips-menu-message" style="padding:8px 16px;white-space:nowrap;color:#aaa;">Instructor has allowed only these clips:</div>';
    } else {
      this.controls.clipsMenu.innerHTML = '<div class="clip-option" data-clip="off" style="padding:8px 16px;cursor:pointer;white-space:nowrap;">None</div>';
    }

    this.clips.forEach((clip, index) => {
      const option = document.createElement('div');
      option.className = 'clip-option';
      option.dataset.clip = index;
      option.style.cssText = 'padding:8px 16px;cursor:pointer;white-space:nowrap;';
      option.textContent = clip.label || `Clip ${index + 1}`;
      this.controls.clipsMenu.appendChild(option);
    });

    this._updateClipsMenuHighlight();
  }

  _updateClipsMenuHighlight() {
    if (!this.controls.clipsMenu) return;

    this.controls.clipsMenu.querySelectorAll('.clip-option').forEach(option => {
      option.classList.remove('active-value');
    });

    if (this.activeClipIndex !== null) {
      const activeOption = this.controls.clipsMenu.querySelector(`[data-clip="${this.activeClipIndex}"]`);
      if (activeOption) {
        activeOption.classList.add('active-value');
      }
    } else {
      const offOption = this.controls.clipsMenu.querySelector('[data-clip="off"]');
      if (offOption) {
        offOption.classList.add('active-value');
      }
    }
  }

  setActiveClip(clipIndex) {
    if (clipIndex === 'off') {
      this.activeClipIndex = null;
      this._updateClipHighlighting();
      this._updateClipsMenuHighlight();
      return;
    }

    const index = parseInt(clipIndex);
    if (index < 0 || index >= this.clips.length) return;

    this.activeClipIndex = index;
    const clip = this.clips[index];

    this.skipTo(clip.start);
    if (!this.videoElem.paused) {
      this.pause();
    }

    this._updateClipHighlighting();
    this._updateClipsMenuHighlight();
  }

  _updateClipHighlighting() {
    if (this.controls.clipsBtn) {
      if (this.activeClipIndex !== null) {
        this.controls.clipsBtn.classList.add('clip-active');
      } else {
        this.controls.clipsBtn.classList.remove('clip-active');
      }
    }
    this.renderClipsOnScrubber();
  }

  play() {
    this.videoElem.play();
    this.paused = false;
    this.state.playing = true;
    this.state.started = true;
  }

  presentMessage(message) {
    this.annotationBox.classList.add("annotation-box-showing-message");
    this.annotationBox.innerText = message;
    this.messageIsShowing = true;
  }

  removeMessage() {
    this.annotationBox.classList.remove("annotation-box-showing-message");
    this.annotationBox.innerText = "";
    this.messageIsShowing = false;
  }

  pause(optionalMessage) {
    this.videoElem.pause();
    this.paused = true;
    this.state.playing = false;
    if (this.container) {
      this.container.classList.remove("controls-hidden");
    }
    if (optionalMessage) {
      this.presentMessage(optionalMessage);
    }
  }

  togglePlayPause() {
    if (this.videoElem.paused) {
      this.play();
    } else {
      this.pause();
    }
    this._updatePlayPauseIcon();
  }

  _updatePlayPauseIcon() {
    if (!this.controls.playPauseBtn) return;

    if (this.state.playing) {
      this.controls.playPauseBtn.innerHTML = AnnotationPlayer.icons.playPauseBtn.pause;
    } else {
      this.controls.playPauseBtn.innerHTML = AnnotationPlayer.icons.playPauseBtn.play;
    }
  }

  seekMediaTo(time, { preserveTimelineScroll = false } = {}) {
    if (this.editorMode) {
      this.videoElem.dispatchEvent(new CustomEvent('playerseekrequest', {
        detail: { preserveTimelineScroll },
      }));
    }
    this.videoElem.currentTime = time;
  }

  skipTo(time, options) {
    this.seekMediaTo(time, options);
    this.timeCache = time;
    cancelAnimationFrame(this._pendingSkipApply);
    this._pendingSkipApply = requestAnimationFrame(() => {
        this._pendingSkipApply = null;
        this.applyAnnotations();
    });
  }

  setVideoSource(src) {
    this.videoElem.src = src;
  }

  getCurrentTime() {
    return this.videoElem.currentTime;
  }

  setCurrentTime(time) {
    this.skipTo(time);
  }

  playFromCue(cue) {
    if (this._getClipsOnlyBoundary(cue.startTime) !== null) {
      this._flashClipRestrictionWarning();
      return;
    }

    const clip = this.clips?.[this.activeClipIndex];
    if (clip && cue.startTime >= clip.end) {
      this.setActiveClip('off');
    }

    let time = Math.max(0, cue.startTime - 0.08); // Slightly before cue start for context
    if (this._getClipsOnlyBoundary(time) !== null) {
      time = cue.startTime;
    }
    this.videoElem.currentTime = time;
    this.play();
  }

  isPaused() {
    return this.videoElem.paused;
  }

  setupVideoElemAnnotations() {
    this._onPlaying = () => this.applyAnnotations();
    this.currently = { muting: -1, blanking: -1, screenBlurring: -1, pausing: new Set() };
    this.videoElem.addEventListener("playing", this._onPlaying);
  }

  applyAnnotations() {
    if (!this.annotations) return;
    let time = this.videoElem.currentTime;
    const previousTime = this.lastFrameTime;
    this.lastFrameTime = this.videoElem.seeking ? null : time;
    this.timeCache = time;
    this.state.currentTime = time;

    // Check if we've passed the end of the selected clip
    if (this.activeClipIndex !== null && this.clips && this.clips[this.activeClipIndex]) {
      const clip = this.clips[this.activeClipIndex];
      if (time >= clip.end) {
        // Auto-deselect clip and pause
        this.activeClipIndex = null;
        this._updateClipHighlighting();
        this._updateClipsMenuHighlight();
        this.pause();
      }
    }

    if (this.clipsOnly && (!this.clips || this.clips.length === 0)) {
      this.pause(AnnotationPlayer.NO_CLIPS_DEFINED_MESSAGE);
      return;
    }

    if (this.clipsOnly && this.clips.length > 0) {
      const clipsOnlyBoundary = this._getClipsOnlyBoundary(time);
      if (clipsOnlyBoundary !== null) {
        this.pause();
        this.videoElem.currentTime = clipsOnlyBoundary;
        this.timeCache = clipsOnlyBoundary;
        return;
      }
    }

    let numAnnotations = this.annotations.length;
    let isMuteAnnotationActive = false;
    for (let i = 0; i < numAnnotations; i++) {
      let vMuted = this.videoElem.muted;
      let vBlanked = this.videoElem.classList.contains("blanked");
      let vScreenBlurred = this.videoElem.classList.contains("screen-blurred");
      let a = this.annotations[i];
      let aStart = a["start"];
      let aEnd = a["end"];
      let aType = a["type"];
      let blurAnchorPoints = a["positions"];
      const isActiveNow = time >= aStart && time < aEnd
      switch (aType) {
        case "skip":
          if (isActiveNow && this._skipsAreHonored()) {
            this.skipTo(aEnd);
          }
          break;
        case "pause":
          {
            const pauseRange = 0.01;
            let startRange = aStart - pauseRange;
            if (startRange < 0) {
              startRange = 0;
            }
            let endRange = aStart + pauseRange;
            // Slow frames can step right over the range. The one-second limit ignores the
            // jump after a background tab, where frames stop but the video plays on.
            const steppedOver = previousTime !== null && previousTime < aStart
              && time > endRange && time - previousTime < 1;
            if ((time < startRange || time > endRange) && !steppedOver) {
              this.currently.pausing.delete(i);
            } else if (!this.currently.pausing.has(i)) {
              // Once per visit, so that pressing play here resumes the video.
              this.currently.pausing.add(i);
              this.pause();
            }
          }
          break;
        case "mute":
        case "mutePlugin":
          if (this.currently.muting === -1 || this.currently.muting === i) {
            if (isActiveNow) {
              isMuteAnnotationActive = true;
              if (!vMuted) {
                this.currently.muting = i;
                this.mute(true); // pass true for annotation mute
              }
            } else {
              // Only end a mute this annotation started, never the viewer's own.
              if (vMuted && this.currently.muting === i) {
                this.currently.muting = -1;
                this.unmute(true); // pass true for annotation mute
              }
            }
          }
          break;
        case "blank":
          if (this.currently.blanking === -1 || this.currently.blanking === i) {
            if (isActiveNow) {
              if (!vBlanked) {
                this.currently.blanking = i;
                this.blank();
              }
            } else {
              if (vBlanked) {
                this.currently.blanking = -1;
                this.unblank();
              }
            }
          }
          break;
        case "screenBlur":
          if (this.currently.screenBlurring === -1 || this.currently.screenBlurring === i) {
            if (isActiveNow) {
              if (!vScreenBlurred) {
                this.currently.screenBlurring = i;
                this.screenBlur();
              }
            } else {
              if (vScreenBlurred) {
                this.currently.screenBlurring = -1;
                this.unscreenBlur();
              }
            }
          }
          break;
        case "blur": {
          const blurId = "blur-mask-" + a.id;
          const existingBlur = this.annotationBox.querySelector("#" + blurId);
          const isBlurVisible = time >= aStart && time <= aEnd;
          const rect = isBlurVisible ? rectAtTime(blurAnchorPoints, time) : null;

          if (!rect) {
            if (existingBlur) {
              existingBlur.remove();
            }
            break;
          }

          const blur = existingBlur || document.createElement("div");
          if (!existingBlur) {
            blur.id = blurId;
            blur.className = "blur-position blur";
            blur.style.position = "absolute";
            this.annotationBox.appendChild(blur);
          }
          blur.dataset["annotationId"] = a.id;
          blur.dataset["annotationType"] = a.type;
          applyBlurMaskRect(blur, rect);
          break;
        }
        case "comment":
          if (isActiveNow) {
            let commentTextBox = this.annotationBox.querySelector("#comment-text-box-" + a.id);
            if (!commentTextBox) {
              commentTextBox = document.createElement("div");
              commentTextBox.dataset["setup"] = "false";
              const commentPara = document.createElement('p');
              commentPara.innerText = a.text;
              commentTextBox.appendChild(commentPara);
              commentTextBox.id = "comment-text-box-" + a.id;
              commentTextBox.dataset["annotationId"] = a.id;
              commentTextBox.dataset["annotationType"] = a.type;
              commentTextBox.classList.add("comment-text-box");
              commentTextBox.style.top = a.y + '%';
              commentTextBox.style.left = a.x + '%';
              commentTextBox.style.width = a.width + '%';
              commentTextBox.style.fontSize = a.font_size_in_rem + 'rem';
              commentTextBox.style.color = "#" + a.font_color;
              this.annotationBox.appendChild(commentTextBox);
            }
          }
          else {
            const commentTextBox = this.annotationBox.querySelector("#comment-text-box-" + a.id);
            if (commentTextBox) {
              commentTextBox.remove();
            }
          }
      }
    }
    this.isMuteAnnotationActive = isMuteAnnotationActive;
    this._updateVolumeControlsDisplay();

    if (this.videoElem.paused) return;
    // Cancelled first so callers outside the per-frame loop (loadData, skipTo, "playing") cannot
    // start a second loop alongside it.
    cancelAnimationFrame(this._applyAnnotationsFrame);
    this._applyAnnotationsFrame = requestAnimationFrame(() => this.applyAnnotations());
  }

  static _renderedKey(annotationType, annotationId) {
    return `${annotationType}:${annotationId}`;
  }

  _removeDeletedAnnotationElements() {
    if (!this.annotationBox) return;
    const live = new Set(
      (this.annotations || []).map((a) =>
        AnnotationPlayer._renderedKey(a["type"], a["id"])
      )
    );
    for (const element of this.annotationBox.querySelectorAll("[data-annotation-id]")) {
      const key = AnnotationPlayer._renderedKey(
        element.dataset["annotationType"],
        element.dataset["annotationId"]
      );
      if (!live.has(key)) {
        element.remove();
      }
    }
  }

  replaceBlurAnchorPoints(annotationId, blurAnchorPoints) {
    const annotation = this.annotations?.find(
      (candidate) =>
        candidate["type"] === "blur" &&
        String(candidate["id"]) === String(annotationId),
    );
    if (!annotation) return false;
    annotation["positions"] = blurAnchorPoints;
    this.applyAnnotations();
    return true;
  }

  resetAnnotations() {
    this.videoElem.removeEventListener("playing", this._onPlaying);
    this.videoElem.classList.remove("blanked");
    this.videoElem.classList.remove("screen-blurred");
    Array.from(
      this.annotationBox.querySelectorAll(".blur-position"),
    ).forEach((el) => el.remove());
    this.unmute();
  }

  blank() {
    this.videoElem.classList.add("blanked");
  }

  unblank() {
    this.videoElem.classList.remove("blanked");
  }

  screenBlur() {  // Blur the whole screen (not the individual blur-position boxes)
    this.videoElem.classList.add("screen-blurred");
  }

  unscreenBlur() {
    this.videoElem.classList.remove("screen-blurred");
  }

  mute(isAnnotation = false) {
    if (!isAnnotation) {
      this.previousVolume = this.state.volume;
    }
    this.videoElem.muted = true;
    this.state.muted = true;
    if (this.controls.volumeSlider) {
      this.controls.volumeSlider.value = 0;
    }
    this._updateVolumeIcon();
  }

  unmute(isAnnotation = false) {
    this.videoElem.muted = false;
    this.state.muted = false;
    if (this.controls.volumeSlider) {
      // Restore previous volume only if not annotation mute
      this.controls.volumeSlider.value = isAnnotation ? this.previousVolume : this.state.volume;
    }
    this._updateVolumeIcon();
    if (!isAnnotation && this.previousVolume !== undefined) {
      this.setVolume(this.previousVolume);
    }
  }

  toggleMute() {
    if (this.isMuteAnnotationActive) return;

    if (this.videoElem.muted) {
      this.unmute();
      if (this.state.volume < 0.05) {
        this.setVolume(0.05);
      }
    } else {
      this.mute();
    }
  }

  setVolume(value) {
    if (this.isMuteAnnotationActive) return;

    // Quantize to nearest 0.1 step
    let volume = Math.round(Math.max(0, Math.min(1, value)) * 10) / 10;
    this.state.volume = volume;
    this.videoElem.volume = volume;
    if (volume > 0) {
      this.state.muted = false;
      this.videoElem.muted = false;
    } else {
      this.state.muted = true;
      this.videoElem.muted = true;
    }
    this._updateVolumeIcon();
    if (this.controls.volumeSlider) {
      this.controls.volumeSlider.value = volume;
    }
  }

  _getVolumeIcon() {
    if (this.state.muted || this.state.volume === 0) {
      return AnnotationPlayer.icons.volume.mute;
    }
    if (this.state.volume < 0.5) {
      return AnnotationPlayer.icons.volume.low;
    }
    return AnnotationPlayer.icons.volume.high;
  }

  _updateVolumeIcon() {
    if (!this.controls.volumeBtn) return;
    this.controls.volumeBtn.innerHTML = this._getVolumeIcon();
  }

  _updateVolumeControlsDisplay() {
    if (this.controls.volumeBtn) {
      if (this.isMuteAnnotationActive) {
        this.controls.volumeBtn.classList.add('inactive');
      } else {
        this.controls.volumeBtn.classList.remove('inactive');
      }
    }
    if (this.controls.volumeSlider) {
      if (this.isMuteAnnotationActive) {
        this.controls.volumeSlider.classList.add('inactive');
        this.controls.volumeSlider.disabled = true;
      } else {
        this.controls.volumeSlider.classList.remove('inactive');
        this.controls.volumeSlider.disabled = false;
      }
    }
  }

  onProgress() {
    this.state.currentTime = this.videoElem.currentTime;
    this.timeCache = this.state.currentTime;

    if (this.videoElem.duration > 0) {
      const played = this.state.currentTime / this.videoElem.duration;
      this.updateTimeDisplay();
      this.updateScrubber(played);
      this.updateBufferedBar();
    }

    this.applyAnnotations();
  }

  updateBufferedBar() {
    if (!this.controls.scrubberBuffered || !this.videoElem.duration) return;
    const buffered = this.videoElem.buffered;
    let maxBuffered = 0;
    for (let i = 0; i < buffered.length; i++) {
      if (buffered.end(i) > maxBuffered) {
        maxBuffered = buffered.end(i);
      }
    }
    const percent = Math.max(0, Math.min(1, maxBuffered / this.videoElem.duration));
    this.controls.scrubberBuffered.style.width = `${percent * 100}%`;
  }

  updateTimeDisplay() {
    if (!this.controls.playTime) return;

    const currentTimeStr = formatSecondsToString(this.state.currentTime);
    const durationStr = formatSecondsToString(this.videoElem.duration || 0);

    this.controls.playTime.textContent = `${currentTimeStr} / ${durationStr}`;
  }

  // Paint only the scrubber position. Called every animation frame during
  // playback (via animateDuringPlayback) for smooth motion; the heavier work
  // (time display, buffered bar, annotations) stays on the less-frequent
  // timeupdate handler and the annotation loop.
  paintProgress() {
    if (this.videoElem.duration > 0) {
      this.updateScrubber(this.videoElem.currentTime / this.videoElem.duration);
    }
  }

  updateScrubber(played) {
    // Set a single custom property on the scrubber; the progress fill and dot
    // both read it in CSS (via transform/left), so no per-frame layout reads
    // are needed here.
    if (this.controls.scrubber) {
      const clamped = Math.max(0, Math.min(1, played));
      this.controls.scrubber.style.setProperty("--played", clamped);
    }
  }

  onScrubberClick(e) {
    if (!this.controls.scrubber) return;
    if (this.isDragging) return;

    const rect = this.controls.scrubber.getBoundingClientRect();
    const percent = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
    const newTime = this._redirectTimeOutsideClip(percent * (this.videoElem.duration || 0));

    this.skipTo(newTime);
  }

  onScrubberDrag(e) {
    if (!this.controls.scrubber) return;
    const rect = this.controls.scrubber.getBoundingClientRect();
    const percent = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
    let newTime = percent * (this.videoElem.duration || 0);

    const skipBoundary = this._getSkipBoundary(newTime);
    if (skipBoundary !== null) {
      newTime = skipBoundary;
    }

    newTime = this._redirectTimeOutsideClip(newTime, { debounceFlash: true });

    const adjustedPercent = newTime / (this.videoElem.duration || 1);
    this.updateScrubber(adjustedPercent);
    this.state.currentTime = newTime;
    this.updateTimeDisplay();

    this.seekMediaTo(newTime);
    this.timeCache = newTime;
  }

  // Editors need to inspect and scrub through skipped footage while paused, but still see
  // skips take effect during playback.
  _skipsAreHonored() {
    if (!this.editorMode) return true;
    // Dragging pauses the video, so the pre-drag state decides.
    return this.isDragging ? this.wasPlayingBeforeDrag : !this.videoElem.paused;
  }

  _getSkipBoundary(time, direction = 'nearest') {
    if (!this.annotations || !this._skipsAreHonored()) return null;

    const skipEvents = this.annotations.filter(event =>
      (event.type === 'Skip' || event.type === 'skip')
    );

    for (const skip of skipEvents) {
      const start = parseFloat(skip.start);
      const end = parseFloat(skip.end);

      if (time > start && time < end) {
        if (direction === 'forward') {
          return end;
        } else if (direction === 'backward') {
          return start;
        } else {
          // For dragging (nearest), snap to closest boundary
          const distToStart = time - start;
          const distToEnd = end - time;
          return distToStart < distToEnd ? start : end;
        }
      }
    }

    return null;
  }

  /**
   * When clipsOnly mode is active, returns the time the player should seek to
   * if the requested `time` is outside all defined clip ranges: whichever
   * clip boundary (a clip's start, or its end) is numerically nearest to
   * `time`.
   * Returns null if `time` is already within a clip (no redirect needed) or
   * if clipsOnly is disabled / no clips are defined.
   */
  _getClipsOnlyBoundary(time) {
    if (!this.clipsOnly || !this.clips || this.clips.length === 0) return null;

    const ranges = this.clips.map(clip => [parseFloat(clip.start), parseFloat(clip.end)]);

    // Browsers can report a time very slightly before the one they were asked to seek to.
    if (ranges.some(([start, end]) => time >= start - 0.001 && time < end)) return null; // already inside a clip

    // A clip's end is exclusive, so landing exactly on one wouldn't count as
    // "inside" it - nudge just inside instead.
    const boundaries = ranges.flatMap(([start, end]) => [start, Math.max(start, end - 0.05)]);
    return boundaries.reduce((nearest, boundary) =>
      Math.abs(boundary - time) < Math.abs(nearest - time) ? boundary : nearest
    );
  }

  /**
   * For a scrubber click/drag: returns `time` unchanged if it's a valid seek
   * target, or the nearest clip boundary (see `_getClipsOnlyBoundary`) if the
   * student tried to seek outside every clip - flashing the restriction
   * warning in that case, since this path is always a deliberate seek.
   * With `debounceFlash`, the warning only flashes on the first out-of-clip
   * position of a drag, not on every mousemove tick until the drag re-enters
   * a clip.
   */
  _redirectTimeOutsideClip(time, { debounceFlash = false } = {}) {
    const clipsOnlyBoundary = this._getClipsOnlyBoundary(time);
    if (clipsOnlyBoundary === null) {
      if (debounceFlash) this._draggedOutsideClip = false;
      return time;
    }

    if (debounceFlash) {
      if (!this._draggedOutsideClip) {
        this._draggedOutsideClip = true;
        this._flashClipRestrictionWarning();
      }
    } else {
      this._flashClipRestrictionWarning();
    }
    return clipsOnlyBoundary;
  }

  // Fades the clips button and every clip-on-scrubber marker to yellow, then
  // fades them back to normal, to warn that a requested seek fell outside
  // every clip.
  _flashClipRestrictionWarning() {
    if (!this.controls.scrubber) return;

    const elements = [
      this.controls.clipsBtn,
      ...this.controls.scrubber.querySelectorAll('.clip-on-scrubber'),
    ].filter(Boolean);

    elements.forEach(el => {
      clearTimeout(el._clipRestrictionFlashTimeout);
      el.classList.add('clip-restriction-flash');
      el._clipRestrictionFlashTimeout = setTimeout(() => {
        el.classList.remove('clip-restriction-flash');
      }, 300);
    });
  }

  beginScrubberDrag(e) {
    if (!this.controls.scrubber) return;
    this.isDragging = true;
    this._draggedOutsideClip = false;
    this.wasPlayingBeforeDrag = !this.videoElem.paused;
    if (this.wasPlayingBeforeDrag) {
      this.videoElem.pause();
    }
    this.controls.scrubber.classList.add('scrubber-dragging');
    this.onScrubberDrag(e);

    // Prevent text selection while dragging
    e.preventDefault();

    // Start following mouse movement with RAF for smoothness
    const moveHandler = (moveEvent) => {
      this.onScrubberDrag(moveEvent);
    };
    const upHandler = () => {
      this.endScrubberDrag();
      document.removeEventListener('mousemove', moveHandler);
      document.removeEventListener('mouseup', upHandler);
    };
    document.addEventListener('mousemove', moveHandler);
    document.addEventListener('mouseup', upHandler);
  }

  endScrubberDrag() {
    if (this.isDragging && this.wasPlayingBeforeDrag) {
      this.videoElem.play();
    }
    if (this.controls.scrubber) {
      this.controls.scrubber.classList.remove('scrubber-dragging');
    }
    this.isDragging = false;
    this.wasPlayingBeforeDrag = false;
  }

  toggleFullscreen(fromTap = true) {
    if (!this.controls.container) return;

    const elem = this.controls.container;

    if (elem.classList.contains('viewport-fullscreen')) {
      this._setViewportFullscreen(false);
      return;
    }

    if (!this.state.fullscreen) {
      // iPhone Safari can only fullscreen a bare <video> through the system player. When that will
      // not do, we stretch the player over the page instead.
      const enabled = document.fullscreenEnabled || document.webkitFullscreenEnabled ||
        document.mozFullScreenEnabled || document.msFullscreenEnabled;
      if (!enabled) {
        // The system player opens only from a tap, has nothing to show for audio, and would hide
        // the subtitle sidebar.
        if (fromTap && !this._mustPlayInPage && !this.subtitleSidebar?.visible &&
            this.videoElem.webkitSupportsFullscreen && this.videoElem.videoWidth > 0) {
          this.videoElem.webkitEnterFullscreen();
          return;
        }
        this._setViewportFullscreen(true);
        return;
      }
      if (elem.requestFullscreen) {
        elem.requestFullscreen().then(
          () => { if (fromTap) this._rotateToFitVideo(); },
          () => { if (this.state.fullscreen) this._setViewportFullscreen(true); },
        );
      }
      else if (elem.mozRequestFullScreen) elem.mozRequestFullScreen();
      else if (elem.webkitRequestFullscreen) elem.webkitRequestFullscreen();
      else if (elem.msRequestFullscreen) elem.msRequestFullscreen();
    } else {
      if (document.exitFullscreen) document.exitFullscreen();
      else if (document.mozCancelFullScreen) document.mozCancelFullScreen();
      else if (document.webkitExitFullscreen) document.webkitExitFullscreen();
      else if (document.msExitFullscreen) document.msExitFullscreen();
    }

    this.state.fullscreen = !this.state.fullscreen;
    this._updateFullscreenIcon();
  }

  onFullscreenChange() {
    // Our own fullscreen shows the whole player. Safari's Video Viewer shows only the video.
    if (this._mustPlayInPage && document.fullscreenElement === this.videoElem) {
      document.exitFullscreen().catch(() => {});
    }

    const isFullscreen = !!(document.fullscreenElement || document.webkitIsFullScreen ||
      document.mozFullScreen || document.msFullscreenElement);

    if (this.state.fullscreen !== isFullscreen) {
      this.state.fullscreen = isFullscreen;
      this._updateFullscreenIcon();
    }
    if (!isFullscreen && this._lockedOrientation) {
      // Releasing a portrait lock may turn the screen back sideways; that is not the user rotating.
      // It may also turn nothing, so this lapses rather than waiting for a rotation.
      if (this._lockedOrientation === 'portrait') this._ignoreRotationsUntil = performance.now() + 1000;
      this._forgetOrientationLock();
    }
  }

  // Only when the phone is held the "wrong" way for the video, since a lock stops the screen
  // following the phone. Only Android honours the lock.
  _rotateToFitVideo() {
    const target = this.videoElem.videoHeight > this.videoElem.videoWidth ? 'portrait' : 'landscape';
    const orientation = screen.orientation;
    if (!orientation?.lock || orientation.type.startsWith(target)) return;
    this._lockedOrientation = target;
    orientation.lock(target).catch(() => this._forgetOrientationLock());
    if (target === 'landscape') {
      window.addEventListener('deviceorientation', this._onDeviceOrientation);
    }
  }

  // The browser releases the lock itself when fullscreen ends.
  _forgetOrientationLock() {
    this._lockedOrientation = null;
    this._uprightSince = null;
    this._turnedSideways = false;
    window.removeEventListener('deviceorientation', this._onDeviceOrientation);
  }

  // While locked sideways the screen no longer turns with the phone, so the motion sensor is the
  // only way to notice the user turning it upright to leave. The phone is still upright when the
  // lock starts, so only an upright hold after it has been turned counts, and only for half a
  // second so a wobble does not.
  _onDeviceOrientation = (e) => {
    if (e.beta === null || e.gamma === null) return;
    if (Math.abs(e.gamma) > 45) this._turnedSideways = true;
    if (!(e.beta > 60 && Math.abs(e.gamma) < 30)) {
      this._uprightSince = null;
      return;
    }
    if (!this._turnedSideways) return;
    this._uprightSince ??= e.timeStamp;
    if (e.timeStamp - this._uprightSince > 500) {
      this._forgetOrientationLock();
      this.toggleFullscreen();
    }
  };

  _onScreenRotated() {
    // Our own lock turned the screen, not the user.
    if (this._lockedOrientation || performance.now() < this._ignoreRotationsUntil) return;
    // The iPhone's system player is covering the page and turns with the phone by itself.
    if (this.videoElem.webkitDisplayingFullscreen) return;
    const landscape = screen.orientation.type.startsWith('landscape');
    if (landscape !== this.state.fullscreen) this.toggleFullscreen(false);
  }

  _setViewportFullscreen(on) {
    this.controls.container.classList.toggle('viewport-fullscreen', on);
    this.state.fullscreen = on;
    this._updateFullscreenIcon();
  }

  _updateFullscreenIcon() {
    if (!this.controls.fullscreenBtn) return;

    if (this.state.fullscreen) {
      this.controls.fullscreenBtn.innerHTML = AnnotationPlayer.icons.fullscreenBtn.exit;
    } else {
      this.controls.fullscreenBtn.innerHTML = AnnotationPlayer.icons.fullscreenBtn.enter;
    }
  }

  _renderSpeedMenu() {
    if (!this.controls.speedMenu) return;
    this.controls.speedMenu.innerHTML = this.playbackRates.map(rate =>
      `<div class="speed-option${rate === this.state.playbackRate ? ' active-value' : ''}" data-speed="${rate}" style="padding:4px 16px;cursor:pointer;">${rate}x</div>`
    ).join('');
  }

  setPlaybackRate(rate) {
    if (!this.allowFastPlayback && rate > 1.0) {
      rate = 1.0;
    }
    this.state.playbackRate = rate;
    this.videoElem.playbackRate = rate;
    // The iPhone's system player shows this as the current speed.
    this.videoElem.defaultPlaybackRate = rate;

    if (this.controls.speedBtn) {
      const speedText = this.controls.speedBtn.querySelector('.speed-text');
      if (speedText) {
        speedText.textContent = `${rate}x`;
      }
    }
    this._renderSpeedMenu();
  }

  // With captions disallowed no tracks are attached at all, which also hides the captions
  // button and subtitle sidebar since both only appear when tracks exist.
  _allowedSubtitleTracks(subtitleObjs) {
    return this.allowCaptions ? subtitleObjs : [];
  }

    _replaceSubtitleTracks(subtitleObjs) {
    // Every annotation edit refreshes the player, so unchanged subtitles are skipped to avoid
    // reloading cues and the sidebar each time.
    if (JSON.stringify(subtitleObjs) === this._subtitleTracksSignature) return;

    // Kept from the first of several quick replacements, since later ones would capture tracks the
    // browser auto-selected rather than the viewer's choice.
    this._pendingTrackModes ??= Array.from(this.videoElem.textTracks, (track) => track.mode);
    this.videoElem.querySelectorAll('track').forEach((trackElem) => trackElem.remove());
    this.subtitleTrackBlobUrls.forEach((url) => URL.revokeObjectURL(url));
    this.subtitleTrackBlobUrls = [];
    this._enableSubtitleSidebar = subtitleObjs.length > 0;
    this._loadSubtitleTracks(subtitleObjs);
  }

  // Applied from onTracksReady rather than right after the tracks are added: the browser runs its
  // automatic track selection on added tracks in a later task, which would turn on extra tracks.
  _restorePendingTrackModes() {
    if (!this._pendingTrackModes) return;
    Array.from(this.videoElem.textTracks).forEach((track, index) => {
      if (this._pendingTrackModes[index]) track.mode = this._pendingTrackModes[index];
    });
    this._pendingTrackModes = null;
    this.subtitleSidebar?.onTrackChanged();
  }

  _loadSubtitleTracks(subtitleObjs) {
    this._subtitleTracksSignature = JSON.stringify(subtitleObjs);
    // True once the captions menu, sidebar, and control visibility reflect the loaded tracks.
    this.subtitleTracksReady = false;
    subtitleObjs.forEach((trackData) => {
      const subtitleTrackElem = document.createElement('track');
      subtitleTrackElem.id = trackData.id;
      subtitleTrackElem.kind = trackData.kind || 'subtitles';

      if (trackData.name) {
        subtitleTrackElem.label = trackData.name;
      } else if (trackData.label) {
        subtitleTrackElem.label = trackData.label;
      }
      if (trackData.srclang) subtitleTrackElem.srclang = trackData.srclang;
      subtitleTrackElem.default = trackData.default === true;  // honor instructor-chosen default track

      // Set src - either from url or vtt content
      if (trackData.url) {
        subtitleTrackElem.src = trackData.url;
      } else if (trackData.vtt) {
        if (!trackData.vtt.trim().startsWith('WEBVTT')) {
          console.error(`Subtitle track ${trackData.id}: VTT content must start with 'WEBVTT'. Provided content:`, trackData.vtt.substring(0, 50));
          return;
        }

        // Create blob URL for inline VTT content
        const blob = new Blob([trackData.vtt], { type: 'text/vtt' });
        const blobUrl = URL.createObjectURL(blob);
        subtitleTrackElem.src = blobUrl;
        this.subtitleTrackBlobUrls.push(blobUrl);  // Keep subtitle track for cleanup
      } else {
        console.error(`Subtitle track ${trackData.id}: Subtitle object must have either 'url' or 'vtt' property`);
        return;
      }

      this.videoElem.appendChild(subtitleTrackElem);
    });

    const onTracksReady = () => {
      this._restorePendingTrackModes();

      if (this.controls.captionsMenu) {
        this._renderCaptionsMenu();
      }

      if (this._enableSubtitleSidebar && !this.subtitleSidebar) {
        this.subtitleSidebar = new SubtitleSidebar(this.videoElem, (cue) => this.playFromCue(cue), this.translationOptions);
      }

      this._conditionallyUpdateControlsIconVisibility();
      this.subtitleTracksReady = true;
    };

    if (this.videoElem.readyState >= 1) {
      setTimeout(onTracksReady, 50);
    } else {
      this.videoElem.addEventListener('loadedmetadata', () => {
        setTimeout(onTracksReady, 50);
      }, { once: true });
    }
  }

  _renderCaptionTrackOptionIdFromTextTrack(textTrack) {
    return textTrack?.id ? `cap-track-${textTrack.id}-button` : "";
  }

  _renderCaptionsMenu() {
    if (!this.controls.captionsMenu) return;

    const subtitleTrackElems = Array.from(this.videoElem.textTracks);

    const makeOption = (text) => {
      const option = document.createElement('div');
      option.className = 'caption-option';
      option.style.cssText = 'padding:8px 16px;cursor:pointer;white-space:nowrap;';
      option.textContent = text;
      return option;
    };

    const offOption = makeOption('Off');
    offOption.dataset.subtitleTrack = 'off';
    const trackOptions = subtitleTrackElems.map((trackElem) => {
      let label = trackElem.label || `Subtitle track ${trackElem.id}`;
      if (trackElem.language) {
        label += ` (${trackElem.language})`;
      }
      const option = makeOption(label);
      option.id = this._renderCaptionTrackOptionIdFromTextTrack(trackElem);
      option.classList.add('available-track');
      return option;
    });

    this.controls.captionsMenu.replaceChildren(offOption, ...trackOptions);
    this.controls.captionsMenu.style.minWidth = '180px';

    this._updateCaptionsMenuHighlight();
  }

  _updateCaptionsMenuHighlight() {
    if (!this.controls.captionsMenu) return;

    this.controls.captionsMenu.querySelectorAll('.caption-option').forEach(option => {
      option.classList.remove('active-value');
    });

    const activeTrack = this._getActiveTrack();

    if (activeTrack && activeTrack.id !== '') {
      const activeOption = this.controls.captionsMenu.querySelector(`#${this._renderCaptionTrackOptionIdFromTextTrack(activeTrack)}`);
      if (activeOption) {
        activeOption.classList.add('active-value');
      }
    } else {
      const offOption = this.controls.captionsMenu.querySelector('[data-subtitle-track="off"]');
      if (offOption) {
        offOption.classList.add('active-value');
      }
    }
  }

  setCaptionTrack(trackId) {
    const subtitleTrackElems = Array.from(this.videoElem.textTracks);
    for (let subTrackEl of subtitleTrackElems) {
      subTrackEl.mode = "disabled";
    }

    if (trackId != '') {
      for (let subTrackEl of subtitleTrackElems) {
        if (this._renderCaptionTrackOptionIdFromTextTrack(subTrackEl) == trackId) {
          subTrackEl.mode = "showing";
        }
      }
    }

    this._updateCaptionsMenuHighlight();
    this._updateSubtitleSidebarButtonDisplay();

    if (this.subtitleSidebar) {
      this.subtitleSidebar.onTrackChanged();
    }
  }

  getCurrentVttTrack() {
    const tracks = Array.from(this.videoElem.textTracks);
    for (let track of tracks) {
      if (track.mode == "showing") {
        return track;
      }
    }
    return;
  }

  destroy() {
    this.subtitleTrackBlobUrls.forEach(url => {
      URL.revokeObjectURL(url);
    });
    this.subtitleTrackBlobUrls = [];

    if (this.subtitleSidebar) {
      this.subtitleSidebar.destroy();
      this.subtitleSidebar = null;
    }

    this.resetAnnotations();
  }

  onMouseMove() {
    this.state.mouseInactive = false;

    if (this.controls.container) {
      this.controls.container.classList.remove('cursor-hidden');
    }

    this.refreshControlsVisibility();

    if (this.mouseTimer) clearTimeout(this.mouseTimer);

    this.mouseTimer = setTimeout(() => {
      this.state.mouseInactive = true;
      if (this.controls.container) {
        this.controls.container.classList.add('cursor-hidden');
      }
      this.refreshControlsVisibility();
    }, 3000);
  }

  refreshControlsVisibility() {
    const shouldShow = (!this.state.mouseInactive && this.state.hovering) ||
                       !this.state.playing ||
                       this.state.controlsHovering;
    if (this.container) {
      if (shouldShow) {
        this.container.classList.remove('controls-hidden');
      } else {
        this.container.classList.add('controls-hidden');
      }
    }
  }

  onKeydown(e) {
    if (e.target.localName == "input" || e.target.localName == "textarea") {
      e.stopPropagation();
      return;
    }

    this.onMouseMove();  // to trigger controls visibility/fade
    const playedTime = this.state.currentTime;

    if (this.isMuteAnnotationActive && (
      e.code === 'ArrowUp' ||
      e.code === 'ArrowDown' ||
      e.code === 'KeyM'
    )) {
      e.preventDefault();
      return;
    }

    switch (e.code) {
      // adding this event listener makes it impossible to use the space key when editing subtitles, or entering
      // other text while the Annotation player is on the page. - BDR 12/16/2025
      // case 'Space':
      //   e.preventDefault();
      //   this.togglePlayPause();
      //   if (this.videoElem.paused) {
      //     this._showBezel(AnnotationPlayer.icons.playPauseBtn.pause);
      //   } else {
      //     this._showBezel(AnnotationPlayer.icons.playPauseBtn.play);
      //   }
      //   break;
      case 'ArrowRight': {
        e.preventDefault();
        let newTimeRight = this.videoElem.paused ? playedTime + 0.1 : playedTime + 5;
        const skipBoundaryRight = this._getSkipBoundary(newTimeRight, 'forward');
        if (skipBoundaryRight !== null) {
          newTimeRight = skipBoundaryRight;
        }
        this.skipTo(newTimeRight);
        this._showBezel(AnnotationPlayer.icons.speed);
        break;
      }
      case 'ArrowLeft': {
        e.preventDefault();
        let skipAmount = this.videoElem.paused ? 0.1 : 5;
        let newTimeLeft = playedTime - skipAmount;
        const skipBoundaryLeft = this._getSkipBoundary(newTimeLeft, 'backward');
        if (skipBoundaryLeft !== null) {
          // If paused, go to start of skip; if playing, go 5 seconds before skip
          newTimeLeft = this.videoElem.paused ? skipBoundaryLeft : Math.max(0, skipBoundaryLeft - 5);
        }
        this.skipTo(newTimeLeft);
        this._showBezel(AnnotationPlayer.icons.speedLeft);
        break;
      }
      case 'ArrowUp':
        e.preventDefault();
        this.setVolume(this.state.volume + 0.1);
        this._showBezel(this._getVolumeIcon(), `${Math.round(this.state.volume * 100)}%`);
        break;
      case 'ArrowDown':
        e.preventDefault();
        this.setVolume(this.state.volume - 0.1);
        this._showBezel(this._getVolumeIcon(), `${Math.round(this.state.volume * 100)}%`);
        break;
      case 'KeyM':
        e.preventDefault();
        this.toggleMute();
        this._showBezel(this.videoElem.muted ? AnnotationPlayer.icons.volume.mute : this._getVolumeIcon());
        break;
      case 'Period':
        e.preventDefault();
        if (e.shiftKey) { // '>'
          const currentIndex = this.playbackRates.indexOf(this.state.playbackRate);
          if (currentIndex < this.playbackRates.length - 1) {
            this.setPlaybackRate(this.playbackRates[currentIndex + 1]);
            this._showBezel(AnnotationPlayer.icons.speed, `${this.playbackRates[currentIndex + 1]}x`);
          }
        } else if (this.paused) { // '.'
          let newTimeRight = playedTime + 0.1 * this.state.playbackRate;
          const skipBoundaryRight = this._getSkipBoundary(newTimeRight, 'forward');
          if (skipBoundaryRight !== null) {
            newTimeRight = skipBoundaryRight;
          }
          this.skipTo(newTimeRight);
        }
        break;
      case 'Comma':
        e.preventDefault();
        if (e.shiftKey) {  // '<'
          const currentIndex = this.playbackRates.indexOf(this.state.playbackRate);
          if (currentIndex > 0) {
            this.setPlaybackRate(this.playbackRates[currentIndex - 1]);
            this._showBezel(AnnotationPlayer.icons.speed, `${this.playbackRates[currentIndex - 1]}x`);
          }
        } else if (this.paused) { // ','
          let newTimeLeft = playedTime - 0.1 * this.state.playbackRate;
          const skipBoundaryLeft = this._getSkipBoundary(newTimeLeft, 'backward');
          if (skipBoundaryLeft !== null) {
            newTimeLeft = skipBoundaryLeft;
          }
          this.skipTo(newTimeLeft);
        }
        break;
      case 'KeyF':
        e.preventDefault();
        this.toggleFullscreen();
        break;
    }
  }

  setupEventListeners() {
    this.videoElem.addEventListener('loadedmetadata', () => {
      this.renderSkipsOnScrubber();
      this._conditionallyUpdateControlsIconVisibility();
      this._setVideoAspect();
    });

    this.videoElem.addEventListener('timeupdate', () => this.onProgress());
    this.videoElem.addEventListener('seeking', () => { this.lastFrameTime = null; });
    this.videoElem.addEventListener('seeked', () => {
      if (this.videoElem.paused) this.applyAnnotations();
    });
    animateDuringPlayback(this.videoElem, () => this.paintProgress());

    this.videoElem.addEventListener('play', () => {
      this.paused = false;
      this.state.playing = true;
      this.state.started = true;

      if (this.messageIsShowing) {
        this.removeMessage();
      }

      if (this.controls.playPauseBtn) {
        this.controls.playPauseBtn.classList.add('playing');
        this._updatePlayPauseIcon();
      }
    });

    this.videoElem.addEventListener('pause', () => {
      this.paused = true;
      this.state.playing = false;

      if (this.controls.playPauseBtn) {
        this.controls.playPauseBtn.classList.remove('playing');
        this._updatePlayPauseIcon();
      }
    });

    this.videoElem.addEventListener('click', (e) => {
      e.preventDefault();
      this.togglePlayPause();
      this.onMouseMove();  // to trigger controls visibility/fade
    });

    // The browser's menu offers picture-in-picture and opening the video in a new tab.
    this.videoFrame.addEventListener('contextmenu', (e) => {
      if (this._mustPlayInPage) e.preventDefault();
    });
    // Some browser menus and shortcuts start picture-in-picture even when it is disabled.
    this.videoElem.addEventListener('enterpictureinpicture', () => {
      if (this._mustPlayInPage) document.exitPictureInPicture().catch(() => {});
    });
    // Browser menus and the iPhone's system player can change the speed without our controls.
    this.videoElem.addEventListener('ratechange', () => {
      // Fast-forwarding in the iPhone's player leaves the default speed alone, and returns to it.
      if (this.videoElem.webkitDisplayingFullscreen &&
          this.videoElem.defaultPlaybackRate === this.state.playbackRate) return;
      // While paused, the iPhone's player changes only the default speed.
      const newRate = [this.videoElem.defaultPlaybackRate, this.videoElem.playbackRate]
        .find((rate) => rate !== this.state.playbackRate);
      if (newRate !== undefined) this.setPlaybackRate(newRate);
    });
    // The iPhone's system player has its own mute button and subtitle menu.
    this.videoElem.addEventListener('volumechange', () => {
      if (this._mustPlayInPage || this.videoElem.muted === this.state.muted) return;
      if (this.videoElem.muted) this.mute();
      else this.unmute();
    });
    if (this.videoElem.tagName === 'VIDEO') {
      this.videoElem.textTracks.addEventListener('change', () => {
        this._updateCaptionsMenuHighlight();
        this._updateSubtitleSidebarButtonDisplay();
      });
    }

    if (this.controls.playPauseBtn) {
      this.controls.playPauseBtn.addEventListener('click', (e) => {
        e.preventDefault();
        this.togglePlayPause();
      });
    }

    if (this.controls.volumeBtn) {
        this.controls.volumeBtn.addEventListener('click', () => this.toggleMute());
    }

    if (this.controls.volumeSlider) {
        this.controls.volumeSlider.addEventListener('input', (e) => {
            if (!this.isMuteAnnotationActive) {
              // Quantize slider value to nearest 0.1
              const quantized = Math.round(parseFloat(e.target.value) * 10) / 10;
              this.setVolume(quantized);
            }
        });
    }

    if (this.controls.scrubber) {
      this.controls.scrubber.addEventListener('click', (e) => this.onScrubberClick(e));

      this.controls.scrubber.addEventListener('mousedown', (e) => {
        this.beginScrubberDrag(e);
      });
    }

    if (this.controls.fullscreenBtn) {
      this.controls.fullscreenBtn.addEventListener('click', () => this.toggleFullscreen());

      // Turning a phone upright leaves fullscreen. Turning it sideways enters fullscreen unless
      // the page keeps the player inline. The editor keeps its layout in either orientation.
      const isPhone = window.matchMedia('(pointer: coarse)').matches &&
        Math.min(screen.width, screen.height) <= 500;
      if (isPhone && !this.editorMode) {
        screen.orientation?.addEventListener('change', () => this._onScreenRotated());
      }
    }

    document.addEventListener('fullscreenchange', () => this.onFullscreenChange());
    document.addEventListener('webkitfullscreenchange', () => this.onFullscreenChange());
    document.addEventListener('mozfullscreenchange', () => this.onFullscreenChange());
    document.addEventListener('MSFullscreenChange', () => this.onFullscreenChange());

    if (this.controls.container) {
      this.controls.container.addEventListener('mousemove', () => this.onMouseMove());

      this.controls.container.addEventListener('mouseenter', () => {
        this.state.hovering = true;
        this.state.mouseInactive = false; // Reset inactive state on enter
        if (this.mouseTimer) clearTimeout(this.mouseTimer); // Clear any pending timer
        if (this.controls.container) {
          this.controls.container.classList.remove('cursor-hidden');
        }
        this.refreshControlsVisibility();

        // Restart the inactivity timer
        this.mouseTimer = setTimeout(() => {
          this.state.mouseInactive = true;
          if (this.controls.container) {
            this.controls.container.classList.add('cursor-hidden');
          }
          this.refreshControlsVisibility();
        }, 3000);
      });

      this.controls.container.addEventListener('mouseleave', () => {
        this.state.hovering = false;
        if (this.mouseTimer) clearTimeout(this.mouseTimer); // Clear timer when leaving
        this.refreshControlsVisibility();
      });

      const controlButtons = this.controls.container.querySelectorAll('#return-btn, #reload-annotations-btn, .video-controls');
      controlButtons.forEach(button => {
        button.addEventListener('mouseenter', () => {
          this.state.controlsHovering = true;
          this.refreshControlsVisibility();
        });
        button.addEventListener('mouseleave', () => {
          this.state.controlsHovering = false;
          this.refreshControlsVisibility();
        });
      });
    }

    this.videoElem.addEventListener('mousemove', () => this.onMouseMove());
    this.annotationBox.addEventListener('mousemove', () => this.onMouseMove());

    // Add document-level mousemove listener to catch mouse movement that might be missed
    // This ensures controls can always be triggered even if state gets out of sync
    document.addEventListener('mousemove', (e) => {
      if (this.container && this.container.contains(e.target)) {
        if (!this.state.hovering) {
          this.state.hovering = true;
        }
        this.onMouseMove();
      }
    });

    document.addEventListener('keydown', (e) => this.onKeydown(e));

    this._setVideoAspect();
    this.videoElem.addEventListener('resize', () => this._setVideoAspect());

    if (this.controls.speedBtn && this.controls.speedMenu) {
      this._renderSpeedMenu();
      this.controls.speedBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        const menu = this.controls.speedMenu;
        menu.style.display = (menu.style.display === 'none' || !menu.style.display) ? 'block' : 'none';
        if (this.controls.captionsMenu) {
          this.controls.captionsMenu.style.display = 'none';
        }
      });
      this.controls.speedMenu.addEventListener('click', (e) => {
        const target = e.target.closest('.speed-option');
        if (target) {
          const rate = parseFloat(target.dataset.speed);
          this.setPlaybackRate(rate);
          this.controls.speedMenu.style.display = 'none';
        }
      });
    }

    if (this.controls.clipsBtn && this.controls.clipsMenu) {
      this.controls.clipsBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        const menu = this.controls.clipsMenu;
        menu.style.display = (menu.style.display === 'none' || !menu.style.display) ? 'block' : 'none';
        if (this.controls.speedMenu) {
          this.controls.speedMenu.style.display = 'none';
        }
        if (this.controls.captionsMenu) {
          this.controls.captionsMenu.style.display = 'none';
        }
      });
      this.controls.clipsMenu.addEventListener('click', (e) => {
        const target = e.target.closest('.clip-option');
        if (target) {
          const clipIndex = target.dataset.clip;
          this.setActiveClip(clipIndex === 'off' ? 'off' : parseInt(clipIndex));
          this.controls.clipsMenu.style.display = 'none';
        }
      });
    }

    if (this.controls.captionsBtn && this.controls.captionsMenu) {
      this.controls.captionsBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        const menu = this.controls.captionsMenu;
        menu.style.display = (menu.style.display === 'none' || !menu.style.display) ? 'block' : 'none';
        if (this.controls.speedMenu) {
          this.controls.speedMenu.style.display = 'none';
        }
      });
      this.controls.captionsMenu.addEventListener('click', (e) => {
        const target = e.target.closest('.caption-option');
        if (!target) return;
        this.setCaptionTrack(target.id);
        this.controls.captionsMenu.style.display = "none";
      });
    }

    if (this.controls.subtitleSidebarBtn) {
      this.controls.subtitleSidebarBtn.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();

        if (this.controls.subtitleSidebarBtn.classList.contains('inactive') || this.controls.subtitleSidebarBtn.disabled) {
          return;
        }

        if (this.subtitleSidebar) {
          this.subtitleSidebar.toggle();
        }
      });
    }

    // Hide menus on outside click
    document.addEventListener('click', () => {
      if (this.controls.speedMenu) {
        this.controls.speedMenu.style.display = 'none';
      }
      if (this.controls.clipsMenu) {
        this.controls.clipsMenu.style.display = 'none';
      }
      if (this.controls.captionsMenu) {
        this.controls.captionsMenu.style.display = 'none';
      }
    });
  }
}

// A custom element that wraps the YouTube IFrame Player API and exposes the
// small subset of the HTMLVideoElement surface that AnnotationPlayer.js
// actually touches (currentTime/duration/paused/muted/volume/playbackRate,
// readyState/seeking/ended, play()/pause(), textTracks, a buffered stub, and the
// events AnnotationPlayer listens for). This lets AnnotationPlayer treat a
// YouTube embed exactly like a <video> element without any changes to
// AnnotationPlayer.js itself.
//
// The IFrame API's event surface is narrower than a media element's, so some of
// those events are synthesized here rather than forwarded - see `_beginSeek`,
// which is the difference between annotations that follow a scrub and
// annotations that silently describe the wrong frame.

import { animateDuringPlayback, drawCues } from "./utils.js";

const IFRAME_API_SRC = "https://www.youtube.com/iframe_api";
const POLL_INTERVAL_MS = 250;
const DEFAULT_WIDTH = 1280;
const DEFAULT_HEIGHT = 720;

// How the synthetic seeking/seeked pair below is timed. The IFrame API has no seek-complete
// callback, so a seek is considered finished once the player reports a time near the one asked
// for. The timeout is the backstop: seeking past the end, or to a spot the player snaps away
// from, would otherwise leave `seeked` pending forever - and every consumer of it waiting.
const SEEK_POLL_INTERVAL_MS = 50;
const SEEK_TOLERANCE_SECONDS = 0.5;
const SEEK_TIMEOUT_MS = 1000;

const PRIME_TIMEOUT_MS = 5000;

// Mirrors HTMLMediaElement's readyState constants, the only two values this element can honestly
// distinguish: the player object exists (so duration and seeking work) or it does not.
const HAVE_NOTHING = 0;
const HAVE_METADATA = 1;

// MediaError.MEDIA_ERR_SRC_NOT_SUPPORTED: the closest match for "YouTube will not play this",
// which covers a removed, private or embedding-disabled video alike.
const MEDIA_ERR_SRC_NOT_SUPPORTED = 4;

let iframeApiPromise = null;

const VTT_TIMESTAMP = /^\s*(?:(\d+):)?(\d{2}):(\d{2})\.(\d{3})/;

function parseVttTimestamp(text) {
  const match = VTT_TIMESTAMP.exec(text);
  if (!match) return null;
  const [, hours = "0", minutes, seconds, millis] = match;
  return Number(hours) * 3600 + Number(minutes) * 60 + Number(seconds) + Number(millis) / 1000;
}

// Only start/end times and text are read: captions are drawn in one fixed spot, so
// positioning settings would have nothing to act on.
function parseVtt(text) {
  const cues = [];
  for (const block of text.replace(/\r\n?/g, "\n").split(/\n{2,}/)) {
    const lines = block.split("\n");
    const timingIndex = lines.findIndex((line) => line.includes("-->"));
    if (timingIndex === -1) continue;
    const [start, end] = lines[timingIndex].split("-->").map(parseVttTimestamp);
    if (start === null || end === null) continue;
    cues.push(new VTTCue(start, end, lines.slice(timingIndex + 1).join("\n").trimEnd()));
  }
  return cues.sort((a, b) => a.startTime - b.startTime);
}

// Stands in for the TextTrack a <track> child would produce on a <video>, covering what
// AnnotationPlayer and SubtitleSidebar use.
class YouTubeTextTrack extends EventTarget {
  constructor(trackElem, honorDefault, onModeChange) {
    super();
    this.trackElem = trackElem;
    this.id = trackElem.id;
    this.label = trackElem.label;
    this.language = trackElem.srclang;
    this.kind = trackElem.kind;
    this.cues = [];
    this.activeCues = [];
    this._mode = honorDefault && trackElem.default ? "showing" : "disabled";
    this._onModeChange = onModeChange;
  }

  get mode() {
    return this._mode;
  }

  set mode(mode) {
    if (mode === this._mode) return;
    this._mode = mode;
    this._onModeChange();
  }
}

function loadIframeApi() {
  if (!iframeApiPromise) {
    iframeApiPromise = new Promise((resolve) => {
      if (window.YT && window.YT.Player) {
        resolve(window.YT);
        return;
      }
      const previousCallback = window.onYouTubeIframeAPIReady;
      window.onYouTubeIframeAPIReady = () => {
        previousCallback?.();
        resolve(window.YT);
      };
      const script = document.createElement("script");
      script.src = IFRAME_API_SRC;
      document.head.appendChild(script);
    });
  }
  return iframeApiPromise;
}

export class YouTubeVideoElement extends HTMLElement {
  constructor() {
    super();
    this._state = {
      currentTime: 0,
      duration: NaN,
      paused: true,
      muted: false,
      volume: 1,
      playbackRate: 1,
      loadedFraction: 0,
      seeking: false,
      ended: false,
      error: null,
    };
    this._player = null;
    this._ready = false;
    this._pending = [];
    this._pollTimer = null;
    this._seekTimer = null;
    this._initialized = false;
    this._priming = false;
    this._primeTimer = null;
    this._playRequested = false;
    this._requestedTime = 0;
    this._textTracks = [];
    // Like a <video>, only the first tracks added may turn themselves on: later ones replace
    // tracks the viewer has already chosen between, and AnnotationPlayer restores that choice.
    this._defaultTrackHonored = false;
    this._shownCues = [];
    this._captionLayer = document.createElement("div");
    this._captionLayer.className = "caption-layer";

    new MutationObserver(() => this._syncTextTracks()).observe(this, { childList: true });
    // Every frame during playback rather than on the 250ms timeupdate, so cues appear when
    // they start instead of up to a poll late.
    animateDuringPlayback(this, () => this._updateActiveCues());
    this.addEventListener("timeupdate", () => this._updateActiveCues());
  }

  connectedCallback() {
    // AnnotationPlayer's constructor wraps the video element in a
    // `.video-frame` div, which reparents this (already
    // connected) element and fires disconnectedCallback/connectedCallback
    // again per the custom-elements spec. Guard so we don't tear down and
    // recreate the player on that reparent.
    if (this._initialized) return;
    this._initialized = true;

    const videoId = this.dataset.videoId;
    const mount = document.createElement("div");
    this.prepend(mount, this._captionLayer);

    loadIframeApi().then((YT) => {
      this._player = new YT.Player(mount, {
        videoId: videoId,
        host: "https://www.youtube-nocookie.com",
        width: "100%",
        height: "100%",
        // controls:0 hides YouTube's own control bar entirely - AnnotationPlayer
        // provides all playback UI. disablekb:1 stops YouTube from also handling
        // keyboard shortcuts (space/arrows) that AnnotationPlayer.js already
        // listens for. iv_load_policy:3 suppresses YouTube's video annotation
        // cards, which would otherwise overlay the video the same way.
        playerVars: {
          playsinline: 1,
          rel: 0,
          controls: 0,
          disablekb: 1,
          iv_load_policy: 3,
        },
        events: {
          onReady: () => this._onReady(),
          onStateChange: (event) => this._onStateChange(event),
          onError: () => this._onError(),
        },
      });
    });
  }

  disconnectedCallback() {
    // Reparenting (see connectedCallback above) also triggers a
    // disconnect/reconnect pair synchronously within the same call, so by
    // the time this microtask runs, `isConnected` is back to `true` if this
    // was just a move. Only tear down on a genuine removal from the document.
    queueMicrotask(() => {
      if (this.isConnected) return;
      this._stopPolling();
      this._clearSeekTimer();
      this._clearPrimeTimer();
      this._priming = false;
      this._player?.destroy();
      this._player = null;
      this._ready = false;
      this._pending = [];
      this._initialized = false;
    });
  }

  _onReady() {
    this._ready = true;
    // The API replaces our mount with an <iframe> of its own, and a frame with no
    // accessible name is announced as nothing more than "frame". Only set it if the API
    // did not, so a real title from YouTube wins over this generic one.
    const iframe = this.querySelector("iframe");
    if (iframe && !iframe.title) {
      iframe.title = "YouTube video player";
    }
    this._state.duration = this._player.getDuration();
    this._player.setVolume(this._state.volume * 100);
    if (this._state.muted) {
      this._player.mute();
    }

    const pending = this._pending;
    this._pending = [];
    pending.forEach((fn) => fn());

    this.dispatchEvent(new Event("loadedmetadata"));
    this._primeFirstFrame();
  }

  _primeFirstFrame() {
    if (this._playRequested) return;
    this._priming = true;
    this._player.mute();  // Youtube does not allow autoplay with sound.
    this._player.playVideo();
    this._primeTimer = setTimeout(() => this._cancelPriming(), PRIME_TIMEOUT_MS);
  }

  _clearPrimeTimer() {
    if (this._primeTimer) {
      clearTimeout(this._primeTimer);
      this._primeTimer = null;
    }
  }

  _restoreMuteAfterPriming() {
    if (this._state.muted) {
      this._player.mute();
    } else {
      this._player.unMute();
    }
  }

  _finishPriming() {
    this._clearPrimeTimer();
    this._priming = false;
    // _state.currentTime can hold a time read before a seek made during startup has landed.
    this._player.seekTo(this._requestedTime, true);
    this._restoreMuteAfterPriming();
  }

  _cancelPriming() {
    if (!this._priming) return;
    this._clearPrimeTimer();
    this._priming = false;
    this._restoreMuteAfterPriming();
    if (this._player.getPlayerState() === window.YT.PlayerState.PLAYING) {
      this._onStateChange({ data: window.YT.PlayerState.PLAYING });
    }
  }

  _onStateChange(event) {
    const YT = window.YT;
    // YouTube's own captions can't be offered alongside ours, and a viewer whose YouTube account
    // always shows captions would otherwise see them even where captions are disallowed. The
    // captions module loads when playback starts, so it is unloaded on each play.
    if (event.data === YT.PlayerState.PLAYING) {
      this._player.unloadModule?.("captions");
    }
    if (this._priming) {
      if (event.data === YT.PlayerState.PLAYING) {
        this._player.pauseVideo();
      } else if (event.data === YT.PlayerState.PAUSED) {
        this._finishPriming();
      }
      return;
    }
    if (event.data === YT.PlayerState.PLAYING) {
      this._state.paused = false;
      this._state.ended = false;
      this._startPolling();
      this.dispatchEvent(new Event("play"));
      this.dispatchEvent(new Event("playing"));
    } else if (event.data === YT.PlayerState.PAUSED) {
      this._state.paused = true;
      this._state.ended = false;
      this._stopPolling();
      this.dispatchEvent(new Event("pause"));
    } else if (event.data === YT.PlayerState.ENDED) {
      this._state.paused = true;
      this._state.ended = true;
      this._stopPolling();
      // Both, in the order a <video> emits them. `pause` is what stops the animation loops in
      // utils.js; `ended` is what tells the UI this is a finished video rather than a paused
      // one, which is the difference between a replay affordance and a play one.
      this.dispatchEvent(new Event("pause"));
      this.dispatchEvent(new Event("ended"));
    }
  }

  _onError() {
    this._stopPolling();
    this._clearSeekTimer();
    this._clearPrimeTimer();
    this._priming = false;
    // Nothing about this player will ever resolve now: duration stays NaN, so anything waiting on
    // metadata (the editor's boot poll, for one) waits forever unless it can find out. Recorded as
    // state *and* announced as an event, in that order, because the event can fire before a later
    // module has attached a listener - a media element's `error` property is what survives that
    // race, and it lets the same check cover a <video> whose file will not load.
    this._state.error = {
      code: MEDIA_ERR_SRC_NOT_SUPPORTED,
      message: "The YouTube player could not play this video.",
    };
    this.dispatchEvent(new Event("error"));
    const videoId = this.dataset.videoId;

    const container = document.createElement("div");
    container.className = "youtube-video-error";

    const message = document.createElement("p");
    message.textContent = "This video can't be played here.";

    const link = document.createElement("a");
    link.href = `https://www.youtube.com/watch?v=${encodeURIComponent(videoId)}`;
    link.target = "_blank";
    link.rel = "noopener";
    link.textContent = "Watch on YouTube";

    container.append(message, link);
    this.replaceChildren(container);
  }

  _startPolling() {
    this._stopPolling();
    this._pollTimer = setInterval(() => {
      this._state.currentTime = this._player.getCurrentTime();
      this._state.loadedFraction = this._player.getVideoLoadedFraction();
      this.dispatchEvent(new Event("timeupdate"));
    }, POLL_INTERVAL_MS);
  }

  _stopPolling() {
    if (this._pollTimer) {
      clearInterval(this._pollTimer);
      this._pollTimer = null;
    }
  }

  _clearSeekTimer() {
    if (this._seekTimer) {
      clearTimeout(this._seekTimer);
      this._seekTimer = null;
    }
  }

  // Synthesize the seeking/timeupdate/seeked sequence a <video> emits, because the IFrame API
  // emits nothing at all for a seek - and, while paused, nothing at any other time either
  // (`_startPolling` only runs during playback). Without this the whole app keeps painting the
  // time the playhead used to be at: AnnotationPlayer re-applies annotations on `seeked`,
  // BlurEditor's rig and active-point highlight track `timeupdate`/`seeked`, its keyboard nudge
  // is flushed on `seeking`, and the editor's comment rig and scrubber use the same pair. A
  // stale blur box is not a cosmetic problem: it is an editable box drawn for the wrong frame.
  _beginSeek(target) {
    this._clearSeekTimer();
    this._state.seeking = true;
    this.dispatchEvent(new Event("seeking"));

    const startedAt = performance.now();
    const poll = () => {
      this._state.currentTime = this._player.getCurrentTime();
      // Every poll, not just the last one, so a slow seek still repaints within ~50ms instead of
      // holding the old frame's blurs and comments until the whole seek settles.
      this.dispatchEvent(new Event("timeupdate"));

      const arrived =
        Math.abs(this._state.currentTime - target) <= SEEK_TOLERANCE_SECONDS;
      if (!arrived && performance.now() - startedAt < SEEK_TIMEOUT_MS) {
        this._seekTimer = setTimeout(poll, SEEK_POLL_INTERVAL_MS);
        return;
      }
      this._seekTimer = null;
      this._state.seeking = false;
      this.dispatchEvent(new Event("seeked"));
    };
    // Deferred rather than called here, so `seeked` is always asynchronous - a listener attached
    // right after assigning currentTime still sees it, the way it would on a <video>.
    this._seekTimer = setTimeout(poll, SEEK_POLL_INTERVAL_MS);
  }

  _whenReady(fn) {
    if (this._ready) {
      fn();
    } else {
      this._pending.push(fn);
    }
  }

  play() {
    this._playRequested = true;
    this._cancelPriming();
    this._whenReady(() => this._player.playVideo());
  }

  pause() {
    this._whenReady(() => this._player.pauseVideo());
  }

  get currentTime() {
    // Like a <video>, report where a seek is going until it lands. YouTube still gives the old
    // time, which could be outside the allowed clips and send the viewer to the wrong one.
    if (this._state.seeking) return this._requestedTime;
    return this._ready ? this._player.getCurrentTime() : this._state.currentTime;
  }

  set currentTime(time) {
    this._requestedTime = time;
    this._state.currentTime = time;
    this._whenReady(() => {
      this._player.seekTo(time, true);
      this._beginSeek(time);
    });
  }

  get duration() {
    return this._state.duration;
  }

  get paused() {
    return this._state.paused;
  }

  get seeking() {
    return this._state.seeking;
  }

  get ended() {
    return this._state.ended;
  }

  get error() {
    return this._state.error;
  }

  get readyState() {
    // Only ever HAVE_NOTHING or HAVE_METADATA: the IFrame API reports nothing about how much of
    // the video is buffered, so claiming more than "duration and seeking work" would be a guess.
    return this._ready ? HAVE_METADATA : HAVE_NOTHING;
  }

  get muted() {
    // While priming, the player is muted for reasons of its own (see `_primeFirstFrame`), so the
    // app's own intent is the honest answer.
    if (!this._ready || this._priming) return this._state.muted;
    return this._player.isMuted();
  }

  set muted(muted) {
    this._state.muted = muted;
    this._whenReady(() => (muted ? this._player.mute() : this._player.unMute()));
  }

  get volume() {
    return this._state.volume;
  }

  set volume(volume) {
    this._state.volume = volume;
    this._whenReady(() => this._player.setVolume(volume * 100));
  }

  get playbackRate() {
    return this._state.playbackRate;
  }

  set playbackRate(rate) {
    this._state.playbackRate = rate;
    this._whenReady(() => this._player.setPlaybackRate(rate));
  }

  // AnnotationPlayer treats these as a real <video>'s intrinsic size and shapes
  // the annotation box to match. The IFrame Player API exposes no
  // getter for the underlying video's resolution, so report a constant 16:9 -
  // the shape of a standard YouTube upload - which is also how the YouTube
  // player itself fits the picture into the iframe, so the annotation box lands on it.
  // A non-16:9 video (a Short, say) gets an annotation box aligned to a 16:9 frame
  // instead of its real one.
  get videoWidth() {
    return DEFAULT_WIDTH;
  }

  get videoHeight() {
    return DEFAULT_HEIGHT;
  }

  get textTracks() {
    return this._textTracks;
  }

  get buffered() {
    const duration = this._state.duration || 0;
    const end = (this._state.loadedFraction || 0) * duration;
    return {
      length: end > 0 ? 1 : 0,
      start: () => 0,
      end: () => end,
    };
  }

  _syncTextTracks() {
    const existing = new Map(this._textTracks.map((track) => [track.trackElem, track]));
    this._textTracks = Array.from(this.querySelectorAll(":scope > track"), (trackElem) => {
      if (existing.has(trackElem)) return existing.get(trackElem);
      const track = new YouTubeTextTrack(
        trackElem, !this._defaultTrackHonored, () => this._updateActiveCues(),
      );
      this._loadCues(track);
      return track;
    });
    if (this._textTracks.length > 0) this._defaultTrackHonored = true;
    this._updateActiveCues();
  }

  async _loadCues(track) {
    try {
      const response = await fetch(track.trackElem.src);
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      track.cues = parseVtt(await response.text());
    } catch (error) {
      console.error(`Could not load subtitle track ${track.id}:`, error);
    }
    track.dispatchEvent(new Event("load"));
    this._updateActiveCues();
  }

  _updateActiveCues() {
    const time = this.currentTime;
    const shownCues = [];
    for (const track of this._textTracks) {
      const active = track.mode === "disabled"
        ? []
        : track.cues.filter((cue) => cue.startTime <= time && time < cue.endTime);
      if (!sameCues(active, track.activeCues)) {
        track.activeCues = active;
        track.dispatchEvent(new Event("cuechange"));
      }
      if (track.mode === "showing") shownCues.push(...active);
    }
    if (sameCues(shownCues, this._shownCues)) return;
    this._shownCues = shownCues;
    drawCues(this._captionLayer, shownCues);
  }

  set src(_value) {
    // no-op: the video source is set via the data-video-id attribute
  }
}

function sameCues(a, b) {
  return a.length === b.length && a.every((cue, i) => cue === b[i]);
}

customElements.define("youtube-video", YouTubeVideoElement);

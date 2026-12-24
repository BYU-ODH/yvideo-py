// Y-video Core Player Main JS

// This file should NEVER directly manipulate AnnotationPlayer or SubtitleSidebar.
// All interactions should go through the player object's exposed API.


import { AnnotationPlayer } from './AnnotationPlayer.js';
import { getCSRFToken } from './utils.js';

async function getPlayerData(contentId) {
  const playerDataResponse = await fetch(`/content/${contentId}/player-data/`, {
      method: "POST",
      headers: {"X-CSRFToken": getCSRFToken()},
      mode: "same-origin"
  });
  if (!playerDataResponse.ok) {
    return false;
  }
  return await playerDataResponse.json();
}

async function translateSubtitleText(contentId, subtitleId, texts) {
  const response = await fetch(`/content/${contentId}/translate/`, {
      method: "POST",
      headers: {"X-CSRFToken": getCSRFToken(), "Content-Type": "application/json"},
      mode: "same-origin",
      body: JSON.stringify({ subtitle_id: subtitleId, texts }),
  });
  if (!response.ok) {
    throw new Error(`Translation failed with status ${response.status}`);
  }
  return (await response.json()).translations;
}

function subtitleTracksFor(playerData) {
  if (!playerData.subtitleTracks) {
    return [];
  }
  const subtitles = playerData.subtitleTracks;
  const subtitleArray = Array.isArray(subtitles) ? subtitles : [subtitles];
  return subtitleArray.filter(sub => sub.vtt || sub.url);
}

// The browser hands history.state back on Back, Forward, and refresh, but not when the video is
// opened from a link, so those visits start from the beginning.
function keepPositionOnBack(player) {
  const savedTime = history.state?.videoTime;
  if (savedTime) {
    player.setCurrentTime(savedTime);
  }
  const saveTime = () => {
    history.replaceState({ ...history.state, videoTime: player.getCurrentTime() }, "");
  };
  // When leaving for another site, pagehide is too late to save. Not every browser sends
  // beforeunload, so both are needed.
  window.addEventListener("beforeunload", saveTime);
  window.addEventListener("pagehide", saveTime);
}

// iPhones load no picture until the video plays or seeks, which leaves the player black. This tiny
// seek loads the first frame, and also shows the video's length when it loaded before the player did.
// It only works with preload="metadata": with "auto", Safari on iPhone does not load more for a seek.
function showFirstFrame(videoElem) {
  const seek = () => {
    if (videoElem.currentTime === 0) videoElem.currentTime = 0.001;
  };
  if (videoElem.readyState >= HTMLMediaElement.HAVE_METADATA) seek();
  else videoElem.addEventListener("loadedmetadata", seek, { once: true });
}

let playerReady;

function attachAnnotationPlayer() {
    'use strict';

    let annotationPlayer = null;

    async function init() {
        const container = document.querySelector('.annotation-player-container');
        if (!container) {
            console.error('Player container not found');
            return;
        }

        // fetch player subtitles, annotations, and clips
        const contentId = container.dataset.contentid;
        const playerData = await getPlayerData(contentId);
        if (playerData === false) {
          return;
        }

        const videoElem = container.querySelector('#video-player');
        const tracks = subtitleTracksFor(playerData);

        let clips = [];
        if (playerData && playerData.clips) {
            clips = playerData.clips;
        }

        const enableSubtitleSidebar = tracks.length > 0;

        annotationPlayer = new AnnotationPlayer({
            container: container,
            video: videoElem,
            disabledControls: [],
            tracks: tracks,
            clips: clips,
            subtitleSidebar: enableSubtitleSidebar,
            allowFastPlayback: playerData.allowFastPlayback !== false,
            allowCaptions: playerData.allowCaptions !== false,
            allowTranslations: playerData.allowTranslations !== false,
            clipsOnly: playerData.clipsOnly === true,
            translationLanguages: playerData.translationLanguages,
            translate: (subtitleId, texts) => translateSubtitleText(contentId, subtitleId, texts),
            editorMode: container.dataset.editorMode === 'true'
        });

        if (playerData) {
            const data = {
                annotations: playerData.annotations || [],
            };
            annotationPlayer.loadData(data);
        }

        if (container.dataset.editorMode !== 'true') {
            keepPositionOnBack(annotationPlayer);
        }
        // Seeking a YouTube video can start it playing.
        if (videoElem.tagName === 'VIDEO') {
            showFirstFrame(videoElem);
        }

        window.videoPlayer = annotationPlayer;
    }

    if (document.readyState === 'loading') {
        playerReady = new Promise((resolve) => {
            document.addEventListener('DOMContentLoaded', () => resolve(init()));
        });
    } else {
        playerReady = init();
    }
}

attachAnnotationPlayer();

// watch for changes in video section. reload annotation player if changes occur

let latestRefreshId = 0;

async function handleVideoSectionChanges() {
  await playerReady;
  const player = window.videoPlayer;
  if (!player) return;

  // Saves often land in quick succession; only the newest refresh is applied so a slower, older
  // response cannot overwrite the player with stale data.
  const refreshId = ++latestRefreshId;
  const contentId = player.container.dataset["contentid"];
  const playerData = await getPlayerData(contentId);
  if (playerData === false || refreshId !== latestRefreshId) return;

  player.loadData({
    annotations: playerData.annotations || [],
    clips: playerData.clips || [],
    subtitles: subtitleTracksFor(playerData),
  });
}

function listenForChangesToAnnotations() {
  window.addEventListener("annotationUpdated", async () => {
    await handleVideoSectionChanges()
  });
}

listenForChangesToAnnotations();

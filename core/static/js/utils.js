// This file is not intended to be imported into an html page,
// use this as a module to extend functionality of other js scripts

export function formatSecondsToString(timeInSeconds) {
  const numericTime = Number(timeInSeconds);
  const safeTime = Number.isFinite(numericTime) ? Math.max(0, numericTime) : 0;
  // Rounded before it is split apart, so 59.999 reaches the next minute instead of reading 0:00:60.00.
  const seconds = Number(safeTime.toFixed(2));

  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const remainder = (seconds % 60).toFixed(2).padStart(5, "0");
  return `${hours}:${String(minutes).padStart(2, "0")}:${remainder}`;
}

export function parseTimeStringToSeconds(time) {
  const parts = String(time).trim().split(":");
  if (parts.length > 3 || parts.some((part) => part.trim() === "")) return NaN;
  return parts.reduce((seconds, part) => seconds * 60 + Number(part), 0);
}

export function createElementFromHTMLString(html, nodeIndex=0) {
  const template = document.createElement("template");
  template.innerHTML = html.trim();
  return template.content.children[nodeIndex];
}

export function applyRect(element, rect) {
  element.style.left = `${rect.x}%`;
  element.style.top = `${rect.y}%`;
  element.style.width = `${rect.width}%`;
  element.style.height = `${rect.height}%`;
}

// Browsers round where they paint the video's edges separately from the masks over it, which can
// leave a sliver of picture showing. A mask that reaches an edge of the picture extends past it.
const BLUR_EDGE_OVERHANG_PX = 2;

export function applyBlurMaskRect(mask, rect) {
  applyRect(mask, rect);
  const left = rect.x < 1e-6 ? BLUR_EDGE_OVERHANG_PX : 0;
  const top = rect.y < 1e-6 ? BLUR_EDGE_OVERHANG_PX : 0;
  const right = rect.x + rect.width > 100 - 1e-6 ? BLUR_EDGE_OVERHANG_PX : 0;
  const bottom = rect.y + rect.height > 100 - 1e-6 ? BLUR_EDGE_OVERHANG_PX : 0;
  if (left) mask.style.left = `calc(${rect.x}% - ${left}px)`;
  if (top) mask.style.top = `calc(${rect.y}% - ${top}px)`;
  if (left || right) mask.style.width = `calc(${rect.width}% + ${left + right}px)`;
  if (top || bottom) mask.style.height = `calc(${rect.height}% + ${top + bottom}px)`;
}

export function drawCues(layer, cues) {
  layer.replaceChildren(...cues.map((cue) => {
    const line = document.createElement("div");
    line.append(cue.getCueAsHTML());
    return line;
  }));
}

// Calls `onFrame` on every animation frame while `video` is playing, so UI
// bound to playback (scrubbers, progress bars) moves smoothly instead of
// lurching between the infrequent `timeupdate` events. `onFrame` also runs once
// when playback stops, to settle on the exact final position. Returns a cleanup
// function that detaches the listeners and cancels any pending frame.
export function animateDuringPlayback(video, onFrame) {
  let rafId = null;

  const step = () => {
    onFrame();
    rafId = requestAnimationFrame(step);
  };
  const start = () => {
    if (rafId === null) {
      rafId = requestAnimationFrame(step);
    }
  };
  const stop = () => {
    if (rafId !== null) {
      cancelAnimationFrame(rafId);
      rafId = null;
    }
    onFrame();
  };

  video.addEventListener("play", start);
  video.addEventListener("pause", stop);
  video.addEventListener("ended", stop);
  if (!video.paused) {
    start();
  }

  return () => {
    video.removeEventListener("play", start);
    video.removeEventListener("pause", stop);
    video.removeEventListener("ended", stop);
    if (rafId !== null) {
      cancelAnimationFrame(rafId);
      rafId = null;
    }
  };
}

export function getPlaylistIdValue() {
  const settingsEl = document.getElementById("playlist-settings");
  const idValue = settingsEl?.dataset.playlistId;
  if (!idValue) {
    console.error("Failed to get playlist id from the settings panel");
    return;
  }
  return idValue;
}

export function getCSRFToken() {
  const cookieValue = document.cookie
      .split("; ")
      .find((row) => row.startsWith("csrftoken="))
      ?.split("=")[1];
  if (!cookieValue) {
    console.error("Unable to get csrftoken from cookie");
    return;
  }
  return cookieValue;
}

// Render and display a user message. A message cannot be empty
// and if the level is not a valid value, the resulting message will be
// an error type message.
export async function displayUserMessage(level, message) {
  if (!message.trim()) {
    console.error("Django Messages cannot be empty");
    return;
  }

  if (level?.toLowerCase() === "error") {
    console.error(message);
  }

  const container = document.getElementById("django-messages-container");
  if (!container) {
    console.error("The Django messages container is missing.");
    return;
  }

  const url = new URL("/messages/render/", window.location.origin);
  url.searchParams.set("message", message);
  url.searchParams.set("level", level);

  const response = await fetch(url, {
    headers: { Accept: "text/html" },
  });
  if (!response.ok || response.redirected) {
    console.log("Failed to render user message.");
    return;
  }

  const html = await response.text();
  if (html === "") {
    console.error("Received empty HTML while rendering a user message.");
    return;
  }

  container.insertAdjacentHTML("beforeend", html);
}

// Views send messages meant for the user as text/plain; other bodies are error pages.
export async function failedResponseMessage(response, fallback) {
  const contentType = response.headers.get("content-type") ?? "";
  if (!contentType.startsWith("text/plain")) {
    return fallback;
  }
  const text = (await response.text()).trim();
  return text || fallback;
}

/* makePostRequest
* handles csrf token and conent type placement. Returns the result of the request.
* fetchImpl lets callers route the request through a wrapper such as saveStatus.fetch.
*/
export async function makePostRequest(URL, body, contentType = "application/json", fetchImpl = fetch) {
  return fetchImpl(URL, {
    method: "post",
    headers: {
      "X-CSRFToken": getCSRFToken(),
      "Content-Type": contentType
    },
    body: body
  });
}

/* setupInPlaceFieldEdit
* May be used to edit any field that can be represented by an input or textarea element.
* A button switches the value from display mode to edit mode. Enter saves, Escape or moving
* focus away cancels. The trimmed new value is POSTed to editEndpointURL as JSON with the
* structure {"new_value": VALUE}. An empty or unchanged value cancels without a request.
* The server is the source of truth for the saved value, so the helper never writes the typed
* value into the page itself. Options:
* - onSuccess(response) is required. It receives the successful response and renders the
*   server's version of the field (and anything else that shows it). It is not called on
*   failed saves, which leave the page as it was.
* - fetchImpl is passed through to makePostRequest. Pass saveStatus.fetch (or a wrapper of it)
*   so the save indicator reports the save, including failures.
* - button supplies the edit button when it lives outside wrapperElement (e.g. inside a
*   multi-option menu). Defaults to the first <button> in wrapperElement.
*/
export function setupInPlaceFieldEdit(wrapperElement, editEndpointURL, { onSuccess = null, fetchImpl = fetch, button = null } = {}) {
  const titleElement = wrapperElement.querySelector("p, h1, h2, h3, h4, h5, h6, span");
  const inputElement = wrapperElement.querySelector("input, textarea, select");
  const editButton = button ?? wrapperElement.querySelector("button");

  if (typeof onSuccess !== "function") {
    console.error("Cannot set up in-place field edit. onSuccess must render the server's response.");
    return;
  }

  const missingTitle = !titleElement;
  const missingInput = !inputElement;
  const missingButton = !editButton;
  if (missingTitle || missingInput || missingButton) {
    let reason = "Missing the following:";
    if (missingTitle) reason += " title";
    if (missingInput) reason += " input";
    if (missingButton) reason += " button";
    console.error(`Cannot set up in-place field edit. ${reason}.`);
    return;
  }

  // True while a save request is in flight, so a second Enter or the blur caused by
  // hiding the input cannot act on the same edit.
  let saving = false;

  function hideInput() {
    inputElement.classList.add("hidden");
    titleElement.classList.remove("hidden");
    editButton.classList.remove("hidden");
  }

  function cancelEdit() {
    inputElement.value = titleElement.innerText;
    hideInput();
  }

  editButton.addEventListener("click", () => {
    titleElement.classList.add("hidden");
    editButton.classList.add("hidden");
    inputElement.classList.remove("hidden");
    inputElement.focus();
    inputElement.select?.();
  });

  inputElement.addEventListener("keydown", async (e) => {
    if (e.key === "Escape") {
      cancelEdit();
      return;
    }
    if (e.key !== "Enter" || saving) {
      return;
    }

    const originalTitle = titleElement.innerText;
    const newValue = inputElement.value.trim();
    if (!newValue || newValue === originalTitle) {
      cancelEdit();
      return;
    }

    saving = true;
    try {
      const response = await makePostRequest(
        editEndpointURL, JSON.stringify({ new_value: newValue }), undefined, fetchImpl
      );
      if (!response.ok) {
        const message = await failedResponseMessage(response, "Failed to save your change.");
        displayUserMessage("error", message);
        throw new Error(`${response.status} ${message}`);
      }
      await onSuccess(response);
    } catch (err) {
      inputElement.value = originalTitle;
      console.error("In-place edit failed:", err);
    } finally {
      // Harmless if onSuccess replaced these elements with the server's rendering.
      hideInput();
      saving = false;
    }
  });

  // Clicking elsewhere, including another field's edit button, abandons the edit.
  inputElement.addEventListener("blur", () => {
    if (saving || inputElement.classList.contains("hidden")) {
      return;
    }
    cancelEdit();
  });
}

/* setupMultiOptionMenu
* Handles positioning, 'opening' and 'closing' of multi option menus. The menu is positioned
* where ever it has space to be displayed and is placed relative to the menu open button.
* The menu will be left aligned to the menu open button if possible; if not, then right aligned.
* document.documentElement is used to determine where the menu fits.
* The HTML structure to use is as follows:
* <div class="multi-option-menu-wrapper">
*   <button class="open-multi-option-menu">
*   <div class="multi-option-menu">
*/
export function setupMultiOptionMenu(menuOptionComponentWrapper) {
  if (!menuOptionComponentWrapper || !(menuOptionComponentWrapper instanceof HTMLElement)) {
    console.error("The menuOptionComponentWrapper must be an HTMLElement to set up a multi option menu.");
    return;
  }

  // attempt to find menu wrapper element if the element provided isn't the wrapper
  if (!menuOptionComponentWrapper.className.includes("multi-option-menu-wrapper")) {
    const findResult = menuOptionComponentWrapper.querySelector(".multi-option-menu-wrapper");
    if (!findResult) {
      return;
    }
    menuOptionComponentWrapper = findResult;
  }

  const menuOpenButtonEl = menuOptionComponentWrapper.querySelector(".open-multi-option-menu");
  const menuOptionsWrapperEl = menuOptionComponentWrapper.querySelector(".multi-option-menu");

  if (!(menuOpenButtonEl instanceof HTMLElement) || !(menuOptionsWrapperEl instanceof HTMLElement)) {
    console.error("The menuOptionsButtonEl and menuOptionsWrapperEl must be HTMLElements to set up a multi option menu.");
    return;
  }

  // Helps with accessibility
  menuOpenButtonEl.setAttribute("aria-expanded", String(menuOptionsWrapperEl.style.visibility === "visible"));

  const closeMenu = () => {
    menuOptionsWrapperEl.style.visibility = "hidden";
    // helps with accessibility
    menuOpenButtonEl.setAttribute("aria-expanded", "false");
  };

  // close the menu when anywhere else is clicked to prevent UI clutter.
  // We exclude the menuOpenButton because it has its own way to close the menu
  document.addEventListener("click", (e) => {
    if (!menuOpenButtonEl.contains(e.target)) {
      closeMenu();
    }
  }, true);

  menuOptionComponentWrapper.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && menuOptionsWrapperEl.style.visibility === "visible") {
      e.preventDefault();
      e.stopPropagation();
      closeMenu();
      // prevent keyboard navigation from focusing on a now invisible element
      menuOpenButtonEl.focus();
    }
  });

  menuOpenButtonEl.addEventListener("click", (e) => {
    e.stopPropagation();
    if (menuOptionsWrapperEl.style.visibility === "visible") {
      closeMenu();
      return;
    }

    // we want to avoid placing the menu outside of visible user space.
    // Ideally, the menu will be left aligned with the open button,
    // but the function is designed to open right aligned if there isn't
    // enough room. All repositioning happens while the element is invisible
    // so the user doesn't see the menu jumping around on screen.
    menuOptionsWrapperEl.style.visibility = "hidden";
    const referenceDimensions = document.documentElement.getBoundingClientRect();
    const openButtonPosition = menuOpenButtonEl.getBoundingClientRect();
    const menuPosition = menuOptionsWrapperEl.getBoundingClientRect();
    const isLeftAligned = (openButtonPosition.left + menuPosition.width) < referenceDimensions.right;

    // opening down is favored because that is what is typically seen on other websites
    const isSpaceToOpenDown = (openButtonPosition.bottom + menuPosition.height) < referenceDimensions.bottom;

    // positioning is relative to parent div
    if (!isLeftAligned) {
      menuOptionsWrapperEl.style.right = "0px";
    }
    if (!isSpaceToOpenDown) {
      menuOptionsWrapperEl.style.bottom = openButtonPosition.height + "px";
    }

    menuOptionsWrapperEl.style.visibility = "visible";
    menuOpenButtonEl.setAttribute("aria-expanded", "true");
  });
}

// BYU owns a copy either through a library or through another collection, so
// checking one box unchecks the other.
export function keepOneByuOwner({ target }) {
  const { owned_by_byu_library: library, owned_by_byu_collection: collection } = target.form.elements;
  if (target.checked && (target === library || target === collection)) {
    (target === library ? collection : library).checked = false;
  }
}

export function flagField(field, invalid) {
  field
    .closest(".resource-intake-form-group, .resource-intake-choice-group")
    ?.classList.toggle("resource-intake-field-error", invalid);
  if (invalid) {
    field.setAttribute("aria-invalid", "true");
  } else {
    field.removeAttribute("aria-invalid");
    // The server adds this class to fields it rejects.
    field.classList.remove("invalid-input");
  }
}

// Catch missing required answers before submitting, so a rejected form does not
// reload the page and lose the user's place. The form needs novalidate, or the
// browser blocks the submit event.
export function flagInvalidFields(form) {
  let submitting = false;
  // Going back can restore the page as it was when it was submitted.
  window.addEventListener("pageshow", () => {
    submitting = false;
  });
  form.addEventListener("submit", (event) => {
    const fields = [...form.elements].filter((field) => field.willValidate);
    for (const field of fields) {
      if (!field.checkValidity()) flagField(field, true);
    }
    const firstInvalid = fields.find((field) => !field.checkValidity());
    if (firstInvalid) {
      event.preventDefault();
      // Shows the browser's own message, which screen readers announce too.
      firstInvalid.reportValidity();
    } else if (submitting) {
      // A second click would send the request again.
      event.preventDefault();
    } else {
      submitting = true;
    }
  });
  form.addEventListener("input", (event) => {
    if (event.target.getAttribute("aria-invalid") && event.target.checkValidity()) {
      flagField(event.target, false);
    }
  });
  form.addEventListener("reset", () => {
    for (const field of form.querySelectorAll("[aria-invalid]")) {
      flagField(field, false);
    }
  });
}

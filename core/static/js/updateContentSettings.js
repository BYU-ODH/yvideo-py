import { getCSRFToken, displayUserMessage } from "./utils.js";

const toggleFields = {
  "overlay-allow-defs-setting": "allow_definitions",
  "overlay-allow-captions-setting": "allow_captions",
  "overlay-allow-fast-playback-setting": "allow_fast_playback",
  "clips-only": "clips_only",
};

function updateSettings(url, data) {
  return fetch(url, {
    method: "PATCH",
    headers: {
      "X-CSRFToken": getCSRFToken(),
      "Content-Type": "application/json",
    },
    body: JSON.stringify(data),
  });
}

function updateClipsOnlyWarning(form) {
  const toggle = form.querySelector("#clips-only");
  const group = form.querySelector("#clips-only-form-group");
  const warning = form.querySelector("#clips-only-warning");
  if (!toggle || !group || !warning) return;

  const shouldWarn = toggle.getAttribute("aria-checked") === "true"
    && form.dataset.contentHasClips !== "true";
  group.classList.toggle("clips-only-invalid", shouldWarn);
  warning.hidden = !shouldWarn;
}

async function saveToggle(toggle, field) {
  const checked = toggle.getAttribute("aria-checked") !== "true";
  const label = toggle.getAttribute("aria-label");
  toggle.disabled = true;
  toggle.setAttribute("aria-busy", "true");

  try {
    const body = { [field]: checked };
    const response = await updateSettings(toggle.dataset.updateUrl, body);
    if (!response.ok || response.redirected) throw new Error("Settings update failed");

    toggle.setAttribute("aria-checked", String(checked));

    updateClipsOnlyWarning(toggle.closest("#content-settings-form"));
    displayUserMessage("success", `${label} updated successfully.`);
  } catch {
    displayUserMessage("error", `Could not update "${label}". Please try again.`);
  } finally {
    toggle.disabled = false;
    toggle.removeAttribute("aria-busy");
  }
}

async function saveDescription(description) {
  if (description.getAttribute("aria-busy") === "true"
    || description.value === description.defaultValue) return;

  const value = description.value;
  const form = description.closest("#content-settings-form");
  let restored = false;
  description.setAttribute("aria-busy", "true");

  try {
    const response = await updateSettings(form.dataset.updateUrl, { description: value });
    if (!response.ok || response.redirected) {
      if (!response.redirected && response.headers.get("content-type")?.includes("application/json")) {
        const data = await response.json();
        // Text typed while this save was running is newer than the saved copy, so keep it.
        if (typeof data.saved_description === "string" && description.value === value) {
          description.value = data.saved_description;
          description.defaultValue = data.saved_description;
          restored = true;
        }
      }
      throw new Error("Description update failed");
    }

    description.defaultValue = value;
    displayUserMessage("success", "Description updated successfully.");
  } catch {
    displayUserMessage("error", restored
      ? "Could not update the description. The saved description has been restored to the text before your change was attempted."
      : "Could not confirm the description was saved. Please check your network connection and refresh the page.");
  } finally {
    description.removeAttribute("aria-busy");
  }
  if (description.value !== value && description.value !== description.defaultValue) {
    saveDescription(description);
  }
}

function initialize() {
  const wrapper = document.getElementById("overlay-settings-wrapper");
  if (!wrapper) return;

  let descriptionTimeout;
  wrapper.addEventListener("click", (event) => {
    const toggle = event.target.closest(".setting-toggle[data-update-url]");
    const field = toggleFields[toggle?.id];
    if (!field || toggle.disabled) return;
    saveToggle(toggle, field);
  });

  wrapper.addEventListener("input", (event) => {
    const description = event.target.closest("#overlay-description");
    if (!description) return;

    clearTimeout(descriptionTimeout);
    descriptionTimeout = setTimeout(() => {
      if (wrapper.contains(description)) saveDescription(description);
    }, 500);
  });

  const form = wrapper.querySelector("#content-settings-form");
  if (form) updateClipsOnlyWarning(form);
}

initialize();

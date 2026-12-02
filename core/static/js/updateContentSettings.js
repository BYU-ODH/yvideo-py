import { getCSRFToken, displayUserMessage } from "./utils.js";

const toggleFields = {
  "content-allow-defs-setting": "allow_definitions",
  "content-allow-captions-setting": "allow_captions",
  "content-allow-fast-playback-setting": "allow_fast_playback",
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
  description.setAttribute("aria-busy", "true");

  try {
    const response = await updateSettings(form.dataset.updateUrl, { description: value });
    if (!response.ok || response.redirected) throw new Error("Description update failed");

    description.defaultValue = value;
    displayUserMessage("success", "Description updated successfully.");
  } catch {
    displayUserMessage("error", "Could not save the description. Your text has been kept; edit it to try again.");
  } finally {
    description.removeAttribute("aria-busy");
  }
  if (description.value !== value && description.value !== description.defaultValue) {
    saveDescription(description);
  }
}

function initialize() {
  const wrapper = document.getElementById("content-settings-wrapper");
  if (!wrapper) return;

  let descriptionTimeout;
  wrapper.addEventListener("click", (event) => {
    const toggle = event.target.closest(".setting-toggle[data-update-url]");
    const field = toggleFields[toggle?.id];
    if (!field || toggle.disabled) return;
    saveToggle(toggle, field);
  });

  wrapper.addEventListener("input", (event) => {
    const description = event.target.closest("#content-description");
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

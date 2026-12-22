// Saves a program's details as they change.

import { displayUserMessage, failedResponseMessage } from "../../js/utils.js";

const form = document.getElementById("ic-program-details");
const currentValues = () => new URLSearchParams(new FormData(form)).toString();

let savedValues = currentValues();
let saving = false;
let saveTimeout;

async function save() {
  const values = currentValues();
  if (saving || values === savedValues) return;

  saving = true;
  try {
    const response = await fetch(form.action, { method: "POST", body: new FormData(form) });
    if (response.ok && !response.redirected) {
      savedValues = values;
      showSavedDetails(new URLSearchParams(values).get("name").trim());
      displayUserMessage("success", "Program details updated successfully.");
    } else {
      const reason = await failedResponseMessage(response, "Please try again.");
      displayUserMessage("error", `Could not save the program details. ${reason}`);
    }
  } catch {
    displayUserMessage("error", "Could not save the program details. Your changes have been kept; edit them to try again.");
  } finally {
    saving = false;
  }
  if (currentValues() !== values) save();
}

function showSavedDetails(name) {
  const breadcrumb = document.querySelector('.breadcrumbs [aria-current="page"]');
  if (breadcrumb) breadcrumb.textContent = name;
  form.dispatchEvent(new Event("ic-details-saved"));
}

form.addEventListener("input", () => {
  clearTimeout(saveTimeout);
  saveTimeout = setTimeout(save, 500);
});

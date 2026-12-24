import { setupFileRequestFields } from "./file_request_fields.js";
import { flagInvalidFields } from "./utils.js";

// One modal serves every row: fill it from the button that opened it.
for (const dialog of document.querySelectorAll("dialog.request-modal")) {
  const form = dialog.querySelector("form");
  flagInvalidFields(form);
  if (form.elements.needs_new_file) {
    setupFileRequestFields(form);
  }
  dialog.addEventListener("command", (event) => {
    if (event.command !== "show-modal") {
      return;
    }
    const details = event.source.dataset;
    form.reset();
    form.action = details.action;
    for (const field of dialog.querySelectorAll("[data-field]")) {
      field.textContent = details[field.dataset.field];
    }
    if (details.submitClass) {
      form.querySelector('[type="submit"]').className = details.submitClass;
    }
    const files = dialog.querySelector("[data-files]");
    if (files) {
      files.replaceChildren(document.getElementById(details.files).content.cloneNode(true));
      // Someone who already has access can only be asking for a new file.
      dialog.querySelector("[data-file-question]").hidden = "fileOnly" in details;
    }
  });
}

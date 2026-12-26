import { setupFileRequestFields } from "./file_request_fields.js";
import { flagField, flagInvalidFields, keepOneByuOwner } from "./utils.js";

const form = document.getElementById("resource-intake-form");
if (form) {
  const groupSelector = ".resource-intake-form-group, .resource-intake-choice-group";
  setupFileRequestFields(form);
  const otherCollection = form.elements.owned_by_byu_collection;
  const collectionName = form.elements.byu_call_number;
  const syncCollectionName = () => {
    collectionName.closest(groupSelector).hidden = !otherCollection.checked;
    collectionName.required = otherCollection.checked;
  };
  form.addEventListener("change", (event) => {
    keepOneByuOwner(event);
    syncCollectionName();
  });
  syncCollectionName();
  flagInvalidFields(form);

  const { resource_title: title, resource_name_disambiguator: disambiguator, imdb_link: imdbLink } = form.elements;
  const checkedFields = [title, disambiguator, imdbLink];
  const showConflict = (containerId, { html, invalid }, fields) => {
    const container = document.getElementById(containerId);
    const updated = container.cloneNode();
    updated.innerHTML = html;
    // Rewriting the same content would make screen readers repeat it.
    if (container.innerHTML.trim() !== updated.innerHTML.trim()) container.innerHTML = html;
    for (const field of fields) {
      if (invalid) {
        flagField(field, true);
        field.classList.add("invalid-input");
      } else if (field.checkValidity()) {
        flagField(field, false);
      }
    }
  };
  const conflictsUrl = () => {
    const answers = new URLSearchParams(checkedFields.map((field) => [field.name, field.value]));
    return `${form.dataset.conflictsUrl}?${answers}`;
  };
  const checkConflicts = async () => {
    const url = conflictsUrl();
    // Submitting checks again, so a failed check here needs no message.
    const response = await fetch(url).catch(() => null);
    if (!response?.ok) return;
    const conflicts = await response.json();
    // A message appearing mid-click would move the button or checkbox being clicked.
    if (form.matches(":active")) {
      await new Promise((resolve) => {
        const afterClick = () => setTimeout(resolve);
        document.addEventListener("pointerup", afterClick, { once: true });
        document.addEventListener("pointercancel", afterClick, { once: true });
      });
    }
    // The answers may have changed while waiting.
    if (url !== conflictsUrl()) return;
    showConflict("title-conflict", conflicts.title, [title, disambiguator]);
    showConflict("imdb-link-conflict", conflicts.imdb_link, [imdbLink]);
  };
  for (const field of checkedFields) {
    field.addEventListener("blur", checkConflicts);
  }
}

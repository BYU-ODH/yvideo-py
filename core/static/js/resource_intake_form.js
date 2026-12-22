import { keepOneByuOwner } from "./utils.js";

// Catch missing required answers before submitting, so a rejected form does not
// reload the page and lose the user's place.
const form = document.getElementById("resource-intake-form");
if (form) {
  const groupSelector = ".resource-intake-form-group, .resource-intake-choice-group";
  const flag = (field, invalid) => {
    field.closest(groupSelector)?.classList.toggle("resource-intake-field-error", invalid);
    if (invalid) {
      field.setAttribute("aria-invalid", "true");
    } else {
      field.removeAttribute("aria-invalid");
    }
  };
  for (const name of ["audio_language", "subtitle_language"]) {
    const select = form.elements[name];
    const other = form.elements[`${name}_other`];
    const sync = () => {
      const choseOther = select.value === "other";
      other.closest(groupSelector).hidden = !choseOther;
      other.required = choseOther;
    };
    select.addEventListener("change", sync);
    sync();
  }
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
  form.addEventListener("submit", (event) => {
    const fields = [...form.elements].filter((field) => field.willValidate);
    for (const field of fields) {
      flag(field, !field.checkValidity());
    }
    const firstInvalid = fields.find((field) => !field.checkValidity());
    if (firstInvalid) {
      event.preventDefault();
      // Shows the browser's own message, which screen readers announce too.
      firstInvalid.reportValidity();
    }
  });
  form.addEventListener("input", (event) => {
    if (event.target.getAttribute("aria-invalid") && event.target.checkValidity()) {
      flag(event.target, false);
    }
  });
}

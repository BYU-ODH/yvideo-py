import { flagInvalidFields, keepOneByuOwner } from "./utils.js";

const form = document.getElementById("resource-intake-form");
if (form) {
  const groupSelector = ".resource-intake-form-group, .resource-intake-choice-group";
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
  flagInvalidFields(form);
}

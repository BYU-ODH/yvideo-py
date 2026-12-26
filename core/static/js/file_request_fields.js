// The questions about a new file, shared by the new resource form and the modal for
// resources already in the library.
export function setupFileRequestFields(form) {
  const { elements } = form;
  const section = form.querySelector("[data-file-section]");
  const rows = form.querySelector(".file-request-track-rows");
  const sync = () => {
    for (const name of ["audio_language", "subtitle_language"]) {
      const other = elements[`${name}_other`];
      const choseOther = elements[name].value === "other";
      other.closest(".resource-intake-form-group").hidden = !choseOther;
      other.required = choseOther;
    }
    if (elements.needs_new_file) {
      // Disabling the section keeps its required fields from blocking the submission.
      section.disabled = elements.needs_new_file.value !== "yes";
      section.hidden = section.disabled;
    }
  };
  form.addEventListener("change", sync);
  form.querySelector("[data-add-track]").addEventListener("click", () => {
    const row = rows.lastElementChild.cloneNode(true);
    row.value = "";
    row.setAttribute("aria-label", `Subtitle track language ${rows.childElementCount + 1}`);
    rows.append(row);
    row.focus();
  });
  form.addEventListener("reset", () => {
    rows.replaceChildren(rows.firstElementChild);
    // The fields only take their starting values after this event.
    setTimeout(sync);
  });
  sync();
}

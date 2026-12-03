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
  form.addEventListener("submit", (event) => {
    for (const group of form.querySelectorAll(groupSelector)) {
      group.classList.remove("resource-intake-field-error");
    }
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

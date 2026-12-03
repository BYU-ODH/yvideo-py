// Catch missing required answers before submitting, so a rejected form does not
// reload the page and lose the user's place.
const form = document.getElementById("resource-intake-form");
if (form) {
  const groupSelector = ".resource-intake-form-group, .resource-intake-choice-group";
  form.addEventListener("submit", (event) => {
    for (const group of form.querySelectorAll(groupSelector)) {
      group.classList.remove("resource-intake-field-error");
    }
    const invalid = [...form.elements].filter((field) => !field.checkValidity());
    if (invalid.length === 0) {
      return;
    }
    event.preventDefault();
    for (const field of invalid) {
      field.closest(groupSelector)?.classList.add("resource-intake-field-error");
    }
    invalid[0].focus();
  });
}

// One modal serves every row: fill it from the button that opened it.
for (const dialog of document.querySelectorAll("dialog.request-modal")) {
  const form = dialog.querySelector("form");
  const submit = form.querySelector('button[type="submit"]');
  const updateSubmit = () => {
    submit.disabled = !form.checkValidity();
  };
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
    updateSubmit();
  });
  form.addEventListener("input", updateSubmit);
}

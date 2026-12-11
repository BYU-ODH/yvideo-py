// Shows only the parts of the approval form that apply to the choices made so far.
// Disabling a hidden section keeps the browser from requiring or submitting its fields.
const content = document.getElementById("intake-approval-content");
const failure = document.getElementById("intake-approval-failure");
const showFailure = (message) => {
  failure.textContent = message;
  failure.hidden = !message;
  if (message) {
    failure.focus();
  }
  content.querySelector("#intake-approval-progress")?.setAttribute("hidden", "");
};

const show = (element, visible) => {
  element.hidden = !visible;
  element.disabled = !visible;
};

const sync = (form) => {
  const { elements } = form;
  show(
    form.querySelector("#intake-approval-call-number"),
    elements.checked_out_from_hbll.checked || elements.checked_out_from_other_byu_library.checked,
  );

  // A lone "create" choice is sent as a hidden input instead of a radio button.
  const resource = form.querySelector('input[name="resource_to_use"]:is(:checked, [type="hidden"])')?.value;
  const creating = resource === "create-resource";
  show(form.querySelector("#intake-approval-new-resource"), creating);
  show(form.querySelector("#intake-approval-imdb-id"), creating && !elements.new_resource_not_in_imdb.checked);

  // Only the chosen resource's own files can be reused.
  let reusableFileShown = false;
  for (const option of form.querySelectorAll("label[data-resource]")) {
    const input = option.querySelector("input");
    option.hidden = option.dataset.resource !== resource;
    input.disabled = option.hidden || input.hasAttribute("data-mismatch");
    reusableFileShown ||= !option.hidden;
  }
  const upload = form.querySelector('input[name="file_to_use"][value="upload-file"]');
  if (upload.type === "radio") {
    if (!form.querySelector('input[name="file_to_use"]:checked:enabled')) {
      upload.checked = true;
    }
    // With no other file to pick, a lone radio button would suggest missing choices.
    upload.hidden = !reusableFileShown;
  }
  const uploading = upload.type === "hidden" || upload.checked;
  show(form.querySelector("#intake-approval-upload"), uploading);
  show(form.querySelector("#intake-approval-barcode"), uploading && !elements.new_resource_file_has_no_barcode.checked);
};

content.addEventListener("change", (event) => {
  sync(event.target.form);
  // An old "Progress saved" would suggest this change was saved too.
  content.querySelector("#intake-approval-save-status").textContent = "";
});
// Saving keeps the answers in hidden sections too, so they are switched on just
// long enough to be sent. The file stays off: it is too large to save.
content.addEventListener(
  "click",
  (event) => {
    if (event.target.name !== "save_draft") {
      return;
    }
    const { form } = event.target;
    for (const element of form.querySelectorAll("fieldset:disabled, input:disabled")) {
      element.disabled = false;
    }
    form.elements.new_resource_file.disabled = true;
  },
  true,
);
// The values have been read by now, so the form can go back to how it looked.
content.addEventListener("htmx:configRequest", (event) => {
  if (event.detail.elt.name === "save_draft") {
    const { form } = event.detail.elt;
    form.elements.new_resource_file.disabled = false;
    sync(form);
  }
});
content.addEventListener("htmx:afterRequest", (event) => {
  if (event.detail.successful) {
    showFailure("");
  }
});
content.addEventListener("htmx:afterSwap", (event) => {
  if (event.detail.target === content) {
    sync(content.querySelector("form"));
    // The swap removed the button that had focus, so keyboard users start again at the errors.
    content.querySelector('[role="alert"]')?.focus();
  }
});
// htmx leaves the page as it was when the server fails or cannot be reached.
content.addEventListener("htmx:responseError", () => {
  showFailure("The server could not process this request. Try again, or reload the page.");
});
content.addEventListener("htmx:sendError", () => {
  showFailure("Could not reach the server. Check your connection and try again.");
});
content.addEventListener("htmx:xhr:progress", (event) => {
  const progress = content.querySelector("#intake-approval-progress");
  if (progress && event.detail.lengthComputable && event.target.name !== "save_draft") {
    progress.hidden = false;
    progress.value = (100 * event.detail.loaded) / event.detail.total;
  }
});
sync(content.querySelector("form"));

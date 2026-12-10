// Shows only the parts of the approval form that apply to the choices made so far.
// Disabling a hidden section keeps the browser from requiring or submitting its fields.
const dialog = document.getElementById("intake-approval-modal");
if (dialog) {
  const content = dialog.querySelector("#intake-approval-content");
  const loadingMarkup = content.innerHTML;
  const failure = dialog.querySelector("#intake-approval-failure");
  const showFailure = (message) => {
    failure.textContent = message;
    failure.hidden = !message;
    if (message) {
      if (!content.querySelector("form")) {
        content.replaceChildren();
      }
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

    const resource = form.querySelector('input[name="resource_to_use"]:checked')?.value;
    const creating = resource === "create-resource";
    show(form.querySelector("#intake-approval-new-resource"), creating);
    show(form.querySelector("#intake-approval-imdb-id"), creating && !elements.new_resource_not_in_imdb.checked);

    // Only the chosen resource's own files can be reused.
    for (const option of form.querySelectorAll("label[data-resource]")) {
      const input = option.querySelector("input");
      option.hidden = option.dataset.resource !== resource;
      input.disabled = option.hidden || input.hasAttribute("data-mismatch");
    }
    const upload = form.querySelector('input[name="file_to_use"][value="upload-file"]');
    if (!form.querySelector('input[name="file_to_use"]:checked:enabled')) {
      upload.checked = true;
    }
    show(form.querySelector("#intake-approval-upload"), upload.checked);
    show(
      form.querySelector("#intake-approval-barcode"),
      upload.checked && !elements.new_resource_file_has_no_barcode.checked,
    );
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
    if (event.detail.elt.name === "save_draft" && event.detail.successful) {
      showFailure("");
    }
  });
  content.addEventListener("htmx:afterSwap", (event) => {
    if (event.detail.target !== content) {
      return;
    }
    showFailure("");
    const form = content.querySelector("form");
    if (form) {
      sync(form);
      // The swap removed the button that had focus, so keyboard users start again at the errors.
      content.querySelector('[role="alert"]')?.focus();
    }
  });
  // htmx leaves the modal as it was when the server refuses or cannot be reached.
  // Listened for on the document because the Process buttons sit outside the modal.
  document.addEventListener("htmx:responseError", (event) => {
    if (!dialog.contains(event.detail.target)) {
      return;
    }
    showFailure(
      event.detail.xhr.status === 404
        ? "This request has already been processed. Reload the page to see the current requests."
        : "The server could not process this request. Try again, or reload the page.",
    );
  });
  document.addEventListener("htmx:sendError", (event) => {
    if (!dialog.contains(event.detail.target)) {
      return;
    }
    showFailure("Could not reach the server. Check your connection and try again.");
  });
  content.addEventListener("htmx:xhr:progress", (event) => {
    const progress = content.querySelector("#intake-approval-progress");
    if (progress && event.detail.lengthComputable && event.target.name !== "save_draft") {
      progress.hidden = false;
      progress.value = (100 * event.detail.loaded) / event.detail.total;
    }
  });
  dialog.addEventListener("close", () => {
    // The Process buttons' requests are queued on the content element.
    window.htmx.trigger(content, "htmx:abort");
    const form = content.querySelector("form");
    if (form) {
      window.htmx.trigger(form, "htmx:abort");
    }
    content.innerHTML = loadingMarkup;
    showFailure("");
  });
}

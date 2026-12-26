import { displayUserMessage, keepOneByuOwner } from "./utils.js";

// Keeps the approval form showing only the parts that apply as the choices change.
// The server renders the starting state, but the browser may restore earlier answers
// on reload or Back without restoring what was hidden. Disabling a hidden section
// keeps the browser from requiring or submitting its fields.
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
  show(form.querySelector("#intake-approval-barcode"), !elements.new_resource_file_has_no_barcode.checked);
  // Only requests for a new resource have a resource section.
  if (!elements.resource_to_use) return;

  show(
    form.querySelector("#intake-approval-call-number"),
    elements.owned_by_byu_library.checked || elements.owned_by_byu_collection.checked,
  );

  // A lone "create" choice is sent as a hidden input instead of a radio button.
  const resource = form.querySelector('input[name="resource_to_use"]:is(:checked, [type="hidden"])')?.value;
  const creating = resource === "create-resource";
  show(form.querySelector("#intake-approval-new-resource"), creating);
  show(form.querySelector("#intake-approval-imdb-id"), creating && !elements.new_resource_not_in_imdb.checked);
};

content.addEventListener("change", (event) => {
  if (event.target.form.elements.resource_to_use) keepOneByuOwner(event);
  sync(event.target.form);
  // An old "Progress saved" would suggest this change was saved too.
  content.querySelector("#intake-approval-save-status").textContent = "";
});
const fileInputs = (form) => form.querySelectorAll('input[type="file"]');
// Disabled fields are left out of a form's data, so the hidden sections are switched
// on just long enough to read them.
const allAnswers = (form) => {
  for (const fieldset of form.querySelectorAll("fieldset:disabled")) {
    fieldset.disabled = false;
  }
  const answers = new FormData(form);
  sync(form);
  return answers;
};
// Answers in hidden sections are sent too, so saved progress and a failed attempt
// keep them. The server ignores them otherwise.
content.addEventListener("htmx:configRequest", (event) => {
  const { elt, parameters } = event.detail;
  for (const [name, value] of allAnswers(elt.form ?? elt)) {
    if (!parameters.has(name)) {
      parameters.append(name, value);
    }
  }
  // Files are not saved with the other answers.
  if (elt.name === "save_draft") {
    for (const { name } of fileInputs(elt.form)) {
      parameters.delete(name);
    }
  }
});
const serverError = "The server could not process this request. Try again, or reload the page.";
const networkError = "Could not reach the server. Check your connection and try again.";
// Approving first checks the other answers without the file, so a mistake costs neither
// a long upload nor the chosen file, which a browser cannot put back into a new form.
content.addEventListener("htmx:confirm", async (event) => {
  const form = event.detail.elt;
  if (form.id !== "intake-approval-form") {
    return;
  }
  event.preventDefault();
  const answers = allAnswers(form);
  answers.set("new_resource_file_name", answers.get("new_resource_file")?.name ?? "");
  answers.delete("new_resource_file");
  answers.set("check_only", "1");
  const submit = form.querySelector('button[type="submit"]');
  submit.disabled = true;
  let response;
  try {
    response = await fetch(event.detail.path, { method: "POST", body: answers, headers: { "HX-Request": "true" } });
  } catch {
    submit.disabled = false;
    showFailure(networkError);
    return;
  }
  const redirect = response.headers.get("HX-Redirect") ?? (response.redirected && response.url);
  if (redirect) {
    window.location.assign(redirect);
  } else if (response.status === 204) {
    submit.disabled = false;
    event.detail.issueRequest(true);
  } else if (!response.ok) {
    submit.disabled = false;
    showFailure(serverError);
  } else {
    const chosenFiles = fileInputs(form);
    content.innerHTML = await response.text();
    window.htmx.process(content);
    for (const input of chosenFiles) {
      content.querySelector(`input[name="${input.name}"]`).replaceWith(input);
    }
    showFailure("");
    content.querySelector('[role="alert"]')?.focus();
  }
});
content.addEventListener("htmx:afterRequest", (event) => {
  if (event.detail.successful) {
    showFailure("");
    if (event.detail.elt.name === "save_draft") {
      displayUserMessage("success", "Your progress was saved.");
    }
  }
});
content.addEventListener("htmx:afterSwap", (event) => {
  if (event.detail.target === content) {
    // The swap removed the button that had focus, so keyboard users start again at the errors.
    content.querySelector('[role="alert"]')?.focus();
  }
});
// htmx leaves the page as it was when the server fails or cannot be reached.
content.addEventListener("htmx:responseError", () => {
  showFailure(serverError);
});
content.addEventListener("htmx:sendError", () => {
  showFailure(networkError);
});
content.addEventListener("htmx:xhr:progress", (event) => {
  const progress = content.querySelector("#intake-approval-progress");
  if (progress && event.detail.lengthComputable && event.target.name !== "save_draft") {
    progress.hidden = false;
    progress.value = (100 * event.detail.loaded) / event.detail.total;
  }
});
sync(content.querySelector("form"));

import { getCSRFToken, displayUserMessage } from "./utils.js";
import { getPlaylistIdValue } from "./utils.js";
import { openThumbnailEditor } from "./thumbnailEditor.js";

async function displayCreateFromResourceForm(
  resourceDetail,
  playlistId,
  formModal,
  resourcePickerModal,
) {
  const resourceId = resourceDetail.dataset.resourceId;
  if (!resourceId || !playlistId) {
    console.error("Failed to get create from resource form because of invalid resourceId or playlistId");
    return;
  }

  const response = await fetch(
    `/playlists/${playlistId}/create-from-resource/${resourceId}/form/`,
    {
      method: "POST",
      headers: { "X-CSRFToken": getCSRFToken() },
    },
  );
  if (!response.ok) {
    displayUserMessage("error", "Failed to load the create from resource form");
    return;
  }

  const formHTML = await response.text();
  if (!resourcePickerModal.open) {
    return;
  }

  const formContainer = formModal.querySelector("#create-from-resource-form");
  formContainer.outerHTML = formHTML;
  setupCreateResourceForm(formModal);

  resourcePickerModal.close();
  formModal.showModal();
}

function setupResourceDetailHandlers(
  resourceList,
  playlistId,
  formModal,
  resourcePickerModal,
) {
  const resourceDetails = resourceList.querySelectorAll(".resource-details");
  for (const resourceDetail of resourceDetails) {
    resourceDetail.addEventListener("click", () => {
      displayCreateFromResourceForm(
        resourceDetail,
        playlistId,
        formModal,
        resourcePickerModal,
      );
    });
  }
}

function filterResources(searchInput, resourceList, searchStatus) {
  const searchText = searchInput.value.toLowerCase();
  const resourceDetails = resourceList.querySelectorAll(".resource-details");
  let anyMatch = false;
  for (const resourceDetail of resourceDetails) {
    const name = resourceDetail.querySelector(".resource-detail-title").textContent.toLowerCase();
    const barcodes = resourceDetail.dataset.barcodes.toLowerCase().split(" ");
    resourceDetail.hidden = !name.includes(searchText) && !barcodes.includes(searchText);
    anyMatch ||= !resourceDetail.hidden;
  }
  searchStatus.textContent = anyMatch || resourceDetails.length === 0 ? "" : "No matching resources.";
}

// A title search would also show resources whose titles contain this one's.
function showOnlyResource(resourceId, searchInput, resourceList) {
  const resourceDetails = resourceList.querySelectorAll(".resource-details");
  const match = [...resourceDetails].find((detail) => detail.dataset.resourceId === resourceId);
  if (!match) {
    return;
  }
  for (const resourceDetail of resourceDetails) {
    resourceDetail.hidden = resourceDetail !== match;
  }
  searchInput.value = match.querySelector(".resource-detail-title").textContent;
}

function setupPlaylistResourcePicker() {
  const openButton = document.getElementById("add-from-resource-button");
  if (!openButton) {
    return;
  }

  const playlistId = getPlaylistIdValue();
  const addVideoModal = document.getElementById("add-video-dialog");
  const resourcePickerModal = document.getElementById("select-resource-dialog");
  const resourceList = document.getElementById("modal-resource-list");
  const formModal = document.getElementById("create-from-resource-modal");
  const searchInput = document.getElementById("resource-search");
  const searchStatus = document.getElementById("resource-search-status");
  let initialResourceId = new URLSearchParams(window.location.search).get("resource_id");
  searchInput.addEventListener("input", () => filterResources(searchInput, resourceList, searchStatus));

  openButton.addEventListener("click", async () => {
    const response = await fetch(
      `/playlists/${playlistId}/create-from-resource/resources/`,
    );
    if (!response.ok) {
      displayUserMessage("error", "Failed to load resources");
      return;
    }

    const resourceListHTML = await response.text();
    if (!addVideoModal.open) {
      return;
    }

    resourceList.innerHTML = resourceListHTML;
    searchInput.value = "";
    filterResources(searchInput, resourceList, searchStatus);
    if (initialResourceId !== null) {
      showOnlyResource(initialResourceId, searchInput, resourceList);
    }
    setupResourceDetailHandlers(
      resourceList,
      playlistId,
      formModal,
      resourcePickerModal,
    );
    addVideoModal.close();
    resourcePickerModal.showModal();

    if (initialResourceId !== null) {
      initialResourceId = null;
      const url = new URL(window.location.href);
      url.searchParams.delete("resource_id");
      window.history.replaceState(window.history.state, "", url);
    }
  });

  if (initialResourceId !== null) {
    document.getElementById("add-new-video-button").click();
    openButton.click();
  }
}

function validateForm(playlistIdInput, titleInput, resourceFileInput) {
  let formIsValid = true;
  function markElAsInvalid(el) {
    formIsValid = false;
    el.classList.add("invalid-input");
  }

  if (!playlistIdInput?.value) {
    formIsValid = false;
  }
  if (!titleInput?.value) {
    markElAsInvalid(titleInput);
  }
  if (!resourceFileInput?.value) {
    markElAsInvalid(resourceFileInput);
  }

  return formIsValid;
}

function setupCreateResourceForm(formRoot) {
  const createButton = formRoot.querySelector("#create-from-resource-form-submit");
  const titleInput = formRoot.querySelector("#content-title-input");
  const titleError = formRoot.querySelector("#content-title-error");
  titleInput.addEventListener("input", () => {
    titleError.textContent = "";
    titleInput.classList.remove("invalid-input");
    titleInput.removeAttribute("aria-invalid");
  });

  createButton.addEventListener("click", async (event) => {
    event.preventDefault();
    const playlistIdInput = formRoot.querySelector("#playlist-id");
    const resourceFileInput = formRoot.querySelector("#resource-file-input");
    if (!validateForm(playlistIdInput, titleInput, resourceFileInput)) {
      return;
    }

    const title = titleInput.value;
    const response = await fetch(
      `/playlists/${playlistIdInput.value}/content/create/`,
      {
        method: "POST",
        headers: {
          "X-CSRFToken": getCSRFToken(),
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          title,
          resource_file_id: resourceFileInput.value,
        }),
      },
    );
    if (response.status === 409) {
      const message = await response.text();
      if (titleInput.value === title) {
        titleInput.classList.add("invalid-input");
        titleInput.setAttribute("aria-invalid", "true");
        titleError.textContent = message;
      }
      return;
    }
    if (!response.ok) {
      displayUserMessage("error", "Failed to create content from resource");
      return;
    }
    formRoot.close();
    await openThumbnailEditor((await response.json()).thumbnail_editor_url);

    window.location.replace(`/playlists/${playlistIdInput.value}/`);
  });
}

setupPlaylistResourcePicker();

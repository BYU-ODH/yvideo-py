import { getCSRFToken, displayUserMessage, setupInPlaceFieldEdit } from "./utils.js";

function setupDeleteFromPlaylist() {
  const confirmDeleteButton = document.getElementById("content-confirm-delete");
  const contentIdInput = document.getElementById("content-id-input");
  const playlistIdInput = document.getElementById("playlist-id-input");
  if (!confirmDeleteButton || !contentIdInput || !playlistIdInput) {
    console.error("confirmDeleteButton, contentIdInput and/or playlistIdInput were undefined");
    return;
  }
  confirmDeleteButton.addEventListener("click", async () => {
    const deleteResponse = await fetch(`/content/${contentIdInput.value}/delete/`, {
      method: "DELETE",
      headers: { "X-CSRFToken": getCSRFToken() },
    });
    if (!deleteResponse.ok) {
      // A plain-text body is a message written for the user (e.g. "scheduled in an IC
      // program"); anything else is an error page and gets the generic message.
      const isMessage = (deleteResponse.headers.get("content-type") ?? "").startsWith("text/plain");
      displayUserMessage("error", isMessage ? (await deleteResponse.text()) : "Failed to delete content from playlist");
      return;
    }
    window.location.replace(`/playlists/${playlistIdInput.value}/`);
  });
}

function initialize() {
  setupDeleteFromPlaylist();

  const nameWrapper = document.getElementById("overlay-name-wrapper");
  if (nameWrapper?.querySelector("button") && nameWrapper.dataset.renameUrl) {
    setupInPlaceFieldEdit(nameWrapper, nameWrapper.dataset.renameUrl, {
      onSuccess: async (response) => {
        const data = await response.json();
        nameWrapper.querySelector("h3").textContent = data.title;
        const input = nameWrapper.querySelector("input");
        input.value = data.title;
        input.defaultValue = data.title;
        input.placeholder = data.title;
        document.getElementById("overlay-display-name").textContent = data.title;
        document.getElementById("content-delete-title").textContent = data.title;
        const breadcrumb = document.querySelector('.breadcrumbs [aria-current="page"]');
        if (breadcrumb) breadcrumb.textContent = `${data.title} Details`;
      },
    });
  }
}

initialize();

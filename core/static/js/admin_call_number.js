document.addEventListener("DOMContentLoaded", function () {
  var ownedByLibrary = document.querySelector("#id_owned_by_byu_library");
  var ownedByCollection = document.querySelector(
    "#id_owned_by_byu_collection"
  );
  var callNumberRow = document.querySelector(".form-row.field-byu_call_number");

  if (!callNumberRow) {
    return;
  }

  function syncCallNumberRow() {
    var isOwnedByByu =
      (ownedByLibrary && ownedByLibrary.checked) ||
      (ownedByCollection && ownedByCollection.checked);
    callNumberRow.classList.toggle("hidden", !isOwnedByByu);
  }

  if (ownedByLibrary) {
    ownedByLibrary.addEventListener("change", syncCallNumberRow);
  }
  if (ownedByCollection) {
    ownedByCollection.addEventListener("change", syncCallNumberRow);
  }
  syncCallNumberRow();
});

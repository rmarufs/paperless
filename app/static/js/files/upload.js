import { apiJson, validateClientFile } from "./utils.js";

export function createUploadController(ctx) {
  var uploadInput = ctx.uploadInput;
  var replaceInput = ctx.replaceInput;
  var maxFileSizeBytes = ctx.maxFileSizeBytes;
  var state = ctx.state;
  var t = ctx.t;
  var showAlert = ctx.showAlert;
  var hideAlert = ctx.hideAlert;
  var renderCounter = ctx.renderCounter;
  var renderFilesList = ctx.renderFilesList;
  var syncPolling = ctx.syncPolling;
  var fetchCollections = ctx.fetchCollections;

  async function handleUploadFiles(fileList) {
    if (!fileList || fileList.length === 0) {
      return;
    }
    hideAlert();
    var filesToUpload = Array.prototype.slice.call(fileList);
    var errors = [];
    var anyUploaded = false;
    var targetCollectionId = state.activeCollectionId;

    for (var i = 0; i < filesToUpload.length; i += 1) {
      var file = filesToUpload[i];
      var clientError = validateClientFile(file, maxFileSizeBytes, t);
      if (clientError) {
        errors.push(clientError);
        continue;
      }

      var formData = new FormData();
      formData.append("file", file, file.name);
      if (targetCollectionId) {
        formData.append("collection_id", targetCollectionId);
      }

      try {
        var res = await apiJson("/api/files", {
          method: "POST",
          body: formData,
        });
        if (!res.ok || !res.data) {
          errors.push((res.data && res.data.detail) || t("files.error.network"));
          continue;
        }
        anyUploaded = true;
        var accepted = res.data;
        var optimisticItem = {
          id: accepted.id,
          title: accepted.title,
          format: accepted.format,
          size_bytes: accepted.size_bytes,
          status: accepted.status || "processing",
          error_message: null,
          replace_status: accepted.replace_status || null,
          replace_error_message: null,
          collection_id: accepted.collection_id,
          created_at: new Date().toISOString(),
          updated_at: new Date().toISOString(),
          last_opened_at: null,
        };
        if (
          !state.searchQuery.trim() &&
          (!state.activeCollectionId ||
            state.activeCollectionId === optimisticItem.collection_id)
        ) {
          state.files = [optimisticItem].concat(
            state.files.filter(function (existing) {
              return existing.id !== optimisticItem.id;
            })
          );
        }
        state.used += 1;
        state.loaded = true;
        renderCounter();
        renderFilesList();
        syncPolling();
      } catch (_err) {
        errors.push(t("files.error.network"));
      }
    }

    if (errors.length > 0) {
      showAlert(errors.join(" "));
    }
    if (anyUploaded) {
      fetchCollections();
      syncPolling();
    }
  }

  function startReplaceFile(file) {
    state.pendingReplaceFileId = file.id;
    if (replaceInput) {
      replaceInput.value = "";
      replaceInput.click();
    }
  }

  async function handleReplaceSelected(file) {
    var fileId = state.pendingReplaceFileId;
    state.pendingReplaceFileId = null;
    if (!fileId || !file) {
      return;
    }
    hideAlert();
    var clientError = validateClientFile(file, maxFileSizeBytes, t);
    if (clientError) {
      showAlert(clientError);
      return;
    }

    var formData = new FormData();
    formData.append("file", file, file.name);

    try {
      var res = await apiJson(
        "/api/files/" + encodeURIComponent(fileId) + "/replace",
        {
          method: "POST",
          body: formData,
        }
      );
      if (!res.ok || !res.data) {
        showAlert((res.data && res.data.detail) || t("files.error.network"));
        return;
      }
      for (var i = 0; i < state.files.length; i += 1) {
        if (state.files[i].id === fileId) {
          state.files[i] = Object.assign({}, state.files[i], {
            replace_status: res.data.replace_status || "processing",
            replace_error_message: null,
          });
          break;
        }
      }
      renderFilesList();
      syncPolling();
    } catch (_err) {
      showAlert(t("files.error.network"));
    }
  }

  function triggerFilePicker() {
    hideAlert();
    if (uploadInput) {
      uploadInput.value = "";
      uploadInput.click();
    }
  }

  return {
    handleUploadFiles: handleUploadFiles,
    startReplaceFile: startReplaceFile,
    handleReplaceSelected: handleReplaceSelected,
    triggerFilePicker: triggerFilePicker,
  };
}

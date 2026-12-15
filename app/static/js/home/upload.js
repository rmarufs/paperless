import { ALLOWED_EXTENSIONS, getCookie, getFileExtension } from "./utils.js";

export function createHomeUploadController(ctx) {
  var config = ctx.config;
  var state = ctx.state;
  var tr = ctx.tr;
  var showAlert = ctx.showAlert;
  var hideAlert = ctx.hideAlert;
  var emptyUploadBtn = ctx.emptyUploadBtn;
  var uploadInput = ctx.uploadInput;
  var onboardingEl = ctx.onboardingEl;
  var processingEl = ctx.processingEl;
  var processingFileEl = ctx.processingFileEl;
  var loadAllData = ctx.loadAllData;
  var renderView = ctx.renderView;

  function uploadFilesFromHome(fileList) {
    if (!fileList || fileList.length === 0) {
      return;
    }
    hideAlert();
    var files = Array.prototype.slice.call(fileList);
    var maxBytes = Number(config.maxFileSizeBytes || 9 * 1024 * 1024);
    var csrf = getCookie("csrf_token");

    var hasReadyAlready = state.allFiles.some(function (f) {
      return f.status === "ready";
    });
    var chain = Promise.resolve();
    var uploadedAny = false;
    var uploadedIds = [];

    var isGuest = Boolean(document.body && document.body.getAttribute("data-guest") === "true");
    files.forEach(function (file) {
      chain = chain.then(function () {
        var ext = getFileExtension(file.name);
        if (!ALLOWED_EXTENSIONS[ext]) {
          showAlert(tr("ingestion.error.unsupported_format"));
          return;
        }
        if (file.size > maxBytes) {
          if (isGuest) {
            var maxMb = Math.max(1, Math.round(maxBytes / (1024 * 1024)));
            showAlert(tr("files.error.guest_file_too_large", { max_mb: maxMb }), {
              showRegister: true,
            });
          } else {
            showAlert(tr("ingestion.error.file_too_large"));
          }
          return;
        }

        // Immediately show processing state while first upload runs.
        if (!hasReadyAlready) {
          onboardingEl.hidden = true;
          processingEl.hidden = false;
          if (processingFileEl) {
            processingFileEl.textContent = file.name;
          }
        }

        var formData = new FormData();
        formData.append("file", file, file.name);
        if (state.selectedCollectionId) {
          formData.append("collection_id", state.selectedCollectionId);
        }
        return fetch("/api/files", {
          method: "POST",
          headers: {
            "X-CSRF-Token": csrf,
          },
          body: formData,
        })
          .then(function (resp) {
            if (!resp.ok) {
              return resp
                .json()
                .catch(function () {
                  return {};
                })
                .then(function (body) {
                  var errCode = body && body.code ? body.code : "";
                  var isGuestLimit =
                    errCode === "guest_file_limit_exceeded" ||
                    errCode === "guest_file_too_large";
                  showAlert((body && body.detail) || tr("files.error.network"), {
                    showRegister: isGuestLimit,
                  });
                });
            }
            uploadedAny = true;
            return resp
              .json()
              .catch(function () {
                return null;
              })
              .then(function (created) {
                if (created && created.id) {
                  uploadedIds.push(created.id);
                }
              });
          })
          .catch(function () {
            showAlert(tr("files.error.network"));
          });
      });
    });

    chain.then(function () {
      if (uploadInput) {
        uploadInput.value = "";
      }
      if (uploadedAny) {
        window.dispatchEvent(new CustomEvent("paperless:guest-action"));
        state.uploadedFromHome = true;
        state.uploadedFileIds = uploadedIds;
        loadAllData();
      } else {
        renderView();
      }
    });
  }

  if (emptyUploadBtn && uploadInput) {
    emptyUploadBtn.addEventListener("click", function () {
      uploadInput.click();
    });
    uploadInput.addEventListener("change", function () {
      if (uploadInput.files && uploadInput.files.length > 0) {
        uploadFilesFromHome(uploadInput.files);
      }
    });
  }

  return {
    uploadFilesFromHome: uploadFilesFromHome,
  };
}

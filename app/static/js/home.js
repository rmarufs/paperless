import { createHomeChatActions } from "./home/chat_actions.js";
import { createHomeRenderer } from "./home/render.js";
import { createHomeUploadController } from "./home/upload.js";
import {
  POLL_INTERVAL_MS,
  createTranslator,
  readJsonScript,
  updateUrlCollectionParam,
} from "./home/utils.js";

function initHomePage() {
  var root = document.getElementById("home-page");
  if (!root) {
    return;
  }

  var config = readJsonScript("home-state");
  var i18n = readJsonScript("home-i18n");
  var lang = (root.getAttribute("data-lang") || "ru").toLowerCase();
  var locale = lang === "en" ? "en-US" : "ru-RU";
  var pluralRules =
    typeof Intl !== "undefined" && typeof Intl.PluralRules === "function"
      ? new Intl.PluralRules(locale)
      : null;
  var tr = createTranslator(i18n);

  var alertEl = document.getElementById("home-alert");
  var alertTextEl = document.getElementById("home-alert-text");
  var alertCtaEl = document.getElementById("home-alert-cta");
  var alertDismissBtn = document.getElementById("home-alert-dismiss");
  var chipsEl = document.getElementById("home-chips");
  var onboardingEl = document.getElementById("home-empty-onboarding");
  var processingEl = document.getElementById("home-empty-processing");
  var processingFileEl = document.getElementById("home-processing-file");
  var collectionEmptyEl = document.getElementById("home-collection-empty");
  var collectionAllBtn = document.getElementById("home-collection-all-btn");
  var recentSectionEl = document.getElementById("home-recent-section");
  var recentListEl = document.getElementById("home-recent-list");
  var chatsSectionEl = document.getElementById("home-chats-section");
  var chatsCounterEl = document.getElementById("home-chats-counter");
  var noChatsEl = document.getElementById("home-no-chats");
  var chatsListEl = document.getElementById("home-chats-list");
  var emptyUploadBtn = document.getElementById("home-empty-upload-btn");
  var uploadInput = document.getElementById("home-upload-input");
  var fabEl = document.getElementById("home-chat-fab");

  var menuPopover = document.getElementById("home-chat-menu");
  var menuListEl = document.getElementById("home-chat-menu-list");
  var renameDialog = document.getElementById("home-rename-dialog");
  var renameForm = document.getElementById("home-rename-form");
  var renameInput = document.getElementById("home-rename-input");
  var renameErrorEl = document.getElementById("home-rename-error");
  var renameCancelBtn = document.getElementById("home-rename-cancel");
  var renameSaveBtn = document.getElementById("home-rename-save");
  var deleteDialog = document.getElementById("home-delete-dialog");
  var deleteBodyEl = document.getElementById("home-delete-body");
  var deleteCancelBtn = document.getElementById("home-delete-cancel");

  var state = {
    selectedCollectionId: config.initialCollectionId || "",
    collections: [],
    allFiles: [],
    recentFiles: [],
    chats: [],
    totalChatsAll: 0,
    chatsLimit: config.maxChatsLimit || 14,
    pollTimer: null,
    activeMenuTrigger: null,
    pendingRenameChat: null,
    pendingDeleteChat: null,
    dialogReturnFocus: null,
    uploadedFromHome: false,
    uploadedFileIds: [],
  };

  function showAlert(message, options) {
    if (!alertEl || !alertTextEl) {
      return;
    }
    alertTextEl.textContent = message;
    if (alertCtaEl) {
      alertCtaEl.hidden = !(options && options.showRegister);
    }
    alertEl.hidden = false;
  }

  function hideAlert() {
    if (!alertEl) {
      return;
    }
    alertEl.hidden = true;
    if (alertTextEl) {
      alertTextEl.textContent = "";
    }
    if (alertCtaEl) {
      alertCtaEl.hidden = true;
    }
  }

  function applyRenamedChatLocally(chatId, newTitle) {
    var changed = false;
    for (var i = 0; i < state.chats.length; i += 1) {
      if (state.chats[i].id === chatId) {
        state.chats[i].title = newTitle;
        changed = true;
        break;
      }
    }
    if (changed) {
      renderer.renderChats();
    }
  }

  function stopPolling() {
    if (state.pollTimer !== null) {
      window.clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function schedulePolling() {
    stopPolling();
    state.pollTimer = window.setTimeout(function () {
      state.pollTimer = null;
      loadAllData();
    }, POLL_INTERVAL_MS);
  }

  function renderView() {
    var readyFiles = state.allFiles.filter(function (f) {
      return f.status === "ready";
    });
    var processingFiles = state.allFiles.filter(function (f) {
      return f.status === "processing";
    });

    // Empty state 2: No ready files yet, at least one file processing
    if (readyFiles.length === 0 && processingFiles.length > 0) {
      chipsEl.hidden = true;
      onboardingEl.hidden = true;
      collectionEmptyEl.hidden = true;
      recentSectionEl.hidden = true;
      chatsSectionEl.hidden = true;
      fabEl.hidden = true;
      processingEl.hidden = false;
      if (processingFileEl) {
        processingFileEl.textContent = processingFiles
          .map(function (f) {
            return f.title;
          })
          .join(", ");
      }
      schedulePolling();
      return;
    }

    stopPolling();

    // Empty state 1: No ready files and none processing (first login / all deleted)
    if (readyFiles.length === 0) {
      if (state.uploadedFromHome) {
        state.uploadedFromHome = false;
        var errFile = state.allFiles.find(function (f) {
          return f.status === "error";
        });
        if (errFile) {
          var errKey = errFile.error_message
            ? "ingestion.error." + errFile.error_message
            : "files.item_error.default";
          showAlert(
            Object.prototype.hasOwnProperty.call(i18n, errKey)
              ? tr(errKey)
              : tr("files.item_error.default")
          );
        }
      }
      chipsEl.hidden = true;
      processingEl.hidden = true;
      collectionEmptyEl.hidden = true;
      recentSectionEl.hidden = true;
      chatsSectionEl.hidden = true;
      fabEl.hidden = true;
      onboardingEl.hidden = false;
      return;
    }

    // Normal state: user has ready files
    if (processingFiles.length > 0) {
      schedulePolling();
    } else if (state.uploadedFromHome) {
      state.uploadedFromHome = false;
      var trackedIds = state.uploadedFileIds || [];
      state.uploadedFileIds = [];
      var failedUpload = state.allFiles.find(function (f) {
        return (
          f.status === "error" &&
          (trackedIds.length === 0 || trackedIds.indexOf(f.id) !== -1)
        );
      });
      if (failedUpload) {
        var failedKey = failedUpload.error_message
          ? "ingestion.error." + failedUpload.error_message
          : "files.item_error.default";
        showAlert(
          Object.prototype.hasOwnProperty.call(i18n, failedKey)
            ? tr(failedKey)
            : tr("files.item_error.default")
        );
      }
    }

    onboardingEl.hidden = true;
    processingEl.hidden = true;
    chipsEl.hidden = false;
    fabEl.hidden = false;
    renderer.renderChips();

    // Empty state 4: Selected collection has neither files nor chats
    if (
      state.selectedCollectionId !== "" &&
      state.recentFiles.length === 0 &&
      state.chats.length === 0
    ) {
      recentSectionEl.hidden = true;
      chatsSectionEl.hidden = true;
      collectionEmptyEl.hidden = false;
      return;
    }

    collectionEmptyEl.hidden = true;

    if (state.recentFiles.length > 0) {
      recentSectionEl.hidden = false;
      renderer.renderRecentFiles();
    } else {
      recentSectionEl.hidden = true;
    }

    chatsSectionEl.hidden = false;
    renderer.renderChats();
  }

  function selectCollection(collectionId) {
    if (state.selectedCollectionId === collectionId) {
      return;
    }
    state.selectedCollectionId = collectionId;
    updateUrlCollectionParam(state.selectedCollectionId);
    loadFilteredSections();
  }

  function loadFilteredSections() {
    var colParam = state.selectedCollectionId
      ? "?collection_id=" + encodeURIComponent(state.selectedCollectionId)
      : "";
    return Promise.all([
      fetch("/api/files/recent" + colParam, { headers: { Accept: "application/json" } }).then(
        function (r) {
          return r.ok ? r.json() : { items: [] };
        }
      ),
      fetch("/api/chats" + colParam, { headers: { Accept: "application/json" } }).then(
        function (r) {
          return r.ok ? r.json() : { items: [], total: 0, total_all: 0, limit: 14 };
        }
      ),
    ])
      .then(function (results) {
        state.recentFiles = Array.isArray(results[0].items) ? results[0].items : [];
        state.chats = Array.isArray(results[1].items) ? results[1].items : [];
        state.totalChatsAll =
          typeof results[1].total_all === "number"
            ? results[1].total_all
            : Number(results[1].total || 0);
        state.chatsLimit = Number(results[1].limit || config.maxChatsLimit || 14);
        renderView();
      })
      .catch(function () {
        showAlert(tr("files.error.network"));
      });
  }

  function loadAllData() {
    return Promise.all([
      fetch("/api/collections", { headers: { Accept: "application/json" } }).then(function (r) {
        return r.ok ? r.json() : { items: [] };
      }),
      fetch("/api/files", { headers: { Accept: "application/json" } }).then(function (r) {
        return r.ok ? r.json() : { items: [], used: 0, limit: 100 };
      }),
    ])
      .then(function (results) {
        state.collections = Array.isArray(results[0].items) ? results[0].items : [];
        state.allFiles = Array.isArray(results[1].items) ? results[1].items : [];

        // If ?c= refers to a non-existent collection, fall back cleanly to "All".
        if (state.selectedCollectionId) {
          var exists = state.collections.some(function (c) {
            return c.id === state.selectedCollectionId;
          });
          if (!exists) {
            state.selectedCollectionId = "";
            updateUrlCollectionParam(state.selectedCollectionId);
          }
        }

        var hasReady = state.allFiles.some(function (f) {
          return f.status === "ready";
        });
        if (!hasReady) {
          state.recentFiles = [];
          state.chats = [];
          renderView();
          return;
        }
        return loadFilteredSections();
      })
      .catch(function () {
        showAlert(tr("files.error.network"));
      });
  }

  var chatActions = createHomeChatActions({
    menuPopover: menuPopover,
    menuListEl: menuListEl,
    renameDialog: renameDialog,
    renameForm: renameForm,
    renameInput: renameInput,
    renameErrorEl: renameErrorEl,
    renameCancelBtn: renameCancelBtn,
    renameSaveBtn: renameSaveBtn,
    deleteDialog: deleteDialog,
    deleteBodyEl: deleteBodyEl,
    deleteCancelBtn: deleteCancelBtn,
    state: state,
    tr: tr,
    showAlert: showAlert,
    applyRenamedChatLocally: applyRenamedChatLocally,
    loadAllData: loadAllData,
  });

  var renderer = createHomeRenderer({
    chipsEl: chipsEl,
    recentListEl: recentListEl,
    chatsCounterEl: chatsCounterEl,
    noChatsEl: noChatsEl,
    chatsListEl: chatsListEl,
    uploadInput: uploadInput,
    state: state,
    locale: locale,
    pluralRules: pluralRules,
    i18n: i18n,
    tr: tr,
    selectCollection: selectCollection,
    openChatMenu: chatActions.openChatMenu,
  });

  createHomeUploadController({
    config: config,
    state: state,
    tr: tr,
    showAlert: showAlert,
    hideAlert: hideAlert,
    emptyUploadBtn: emptyUploadBtn,
    uploadInput: uploadInput,
    onboardingEl: onboardingEl,
    processingEl: processingEl,
    processingFileEl: processingFileEl,
    loadAllData: loadAllData,
    renderView: renderView,
  });

  // Event wiring
  if (alertDismissBtn) {
    alertDismissBtn.addEventListener("click", hideAlert);
  }

  if (collectionAllBtn) {
    collectionAllBtn.addEventListener("click", function () {
      selectCollection("");
    });
  }

  window.addEventListener("paperless:chat-renamed", function (event) {
    var detail = event && event.detail;
    if (detail && detail.chatId && detail.title) {
      applyRenamedChatLocally(detail.chatId, detail.title);
    }
  });

  loadAllData();
}

initHomePage();

import {
  createCollectionsController,
  formatCollectionName,
} from "./files/collections.js";
import { createFilesDialogs } from "./files/dialogs.js";
import { createActionMenu } from "./files/menu.js";
import { createUploadController } from "./files/upload.js";
import {
  POLL_INTERVAL_MS,
  SEARCH_DEBOUNCE_MS,
  apiJson,
  createDotsIcon,
  formatDate,
  formatItemError,
  formatSize,
} from "./files/utils.js";

function initFilesPage() {
  var pageEl = document.getElementById("files-page");
  if (!pageEl) {
    return;
  }

  var MAX_FILE_SIZE_BYTES = Number(pageEl.getAttribute("data-max-file-size"));
  if (!Number.isFinite(MAX_FILE_SIZE_BYTES) || MAX_FILE_SIZE_BYTES <= 0) {
    MAX_FILE_SIZE_BYTES = 9437184;
  }

  var i18nEl = document.getElementById("files-i18n");
  var I18N = {};
  if (i18nEl && i18nEl.textContent) {
    try {
      I18N = JSON.parse(i18nEl.textContent);
    } catch (_err) {
      I18N = {};
    }
  }

  var lang = pageEl.getAttribute("data-lang") || "ru";
  var locale = lang === "en" ? "en-US" : "ru-RU";

  function t(key, vars) {
    var text = Object.prototype.hasOwnProperty.call(I18N, key) ? I18N[key] : key;
    if (vars) {
      Object.keys(vars).forEach(function (name) {
        text = text.replace(new RegExp("\\{" + name + "\\}", "g"), String(vars[name]));
      });
    }
    return text;
  }

  var searchInput = document.getElementById("files-search");
  var searchClearBtn = document.getElementById("files-search-clear");
  var chipsEl = document.getElementById("files-chips");
  var counterEl = document.getElementById("files-counter");
  var sortToggleBtn = document.getElementById("files-sort-toggle");
  var uploadBtn = document.getElementById("files-upload-btn");
  var emptyUploadBtn = document.getElementById("files-empty-upload-btn");
  var uploadInput = document.getElementById("files-upload-input");
  var replaceInput = document.getElementById("files-replace-input");
  var alertEl = document.getElementById("files-alert");
  var alertTextEl = document.getElementById("files-alert-text");
  var alertCtaEl = document.getElementById("files-alert-cta");
  var alertDismissBtn = document.getElementById("files-alert-dismiss");
  var listCardEl = document.getElementById("files-list");
  var listBodyEl = document.getElementById("files-list-body");
  var emptyCardEl = document.getElementById("files-empty");
  var emptyTitleEl = document.getElementById("files-empty-title");
  var emptySubEl = document.getElementById("files-empty-sub");

  var menuPopover = document.getElementById("files-action-menu");
  var menuListEl = document.getElementById("files-action-menu-list");
  var confirmDialog = document.getElementById("files-confirm-dialog");
  var confirmTitleEl = document.getElementById("confirm-dialog-title");
  var confirmBodyEl = document.getElementById("confirm-dialog-body");
  var moveDialog = document.getElementById("files-move-dialog");
  var moveBodyEl = document.getElementById("move-dialog-body");
  var moveListEl = document.getElementById("move-dialog-list");

  var state = {
    collections: [],
    collectionsLimit: 20,
    files: [],
    used: 0,
    limit: 100,
    activeCollectionId: "",
    searchQuery: "",
    sortBy: "date",
    inlineMode: null,
    pollTimer: null,
    pollInFlight: false,
    searchTimer: null,
    fetchSeq: 0,
    loaded: false,
    pendingReplaceFileId: null,
    pendingConfirmAction: null,
    activeMenuTrigger: null,
    enterMenuOnOpen: false,
    lastPointerTrigger: null,
    dialogReturnFocus: null,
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
    if (!alertEl || !alertTextEl) {
      return;
    }
    alertTextEl.textContent = "";
    if (alertCtaEl) {
      alertCtaEl.hidden = true;
    }
    alertEl.hidden = true;
  }

  function renderCounter() {
    if (!counterEl) {
      return;
    }
    counterEl.textContent = t("files.counter", {
      used: state.used,
      limit: state.limit,
    });
  }

  function renderSortToggle() {
    if (!sortToggleBtn) {
      return;
    }
    sortToggleBtn.setAttribute("data-sort", state.sortBy);
    sortToggleBtn.textContent =
      state.sortBy === "name" ? t("files.sort.name") : t("files.sort.date");
  }

  function getSortedFiles() {
    var copy = state.files.slice();
    if (state.sortBy === "name") {
      copy.sort(function (a, b) {
        return a.title.localeCompare(b.title, locale, { sensitivity: "base" });
      });
    } else if (!state.searchQuery.trim()) {
      copy.sort(function (a, b) {
        return new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
      });
    }
    return copy;
  }

  function renderStatusBadge(file) {
    var wrap = document.createElement("div");
    wrap.className = "file-status-wrap";

    var badge = document.createElement("span");
    if (file.status === "ready") {
      badge.className = "st ok";
      badge.textContent = t("status.ready");
    } else if (file.status === "error") {
      badge.className = "st err";
      badge.textContent = t("status.error");
    } else {
      badge.className = "st wait";
      badge.textContent = t("status.processing");
    }
    wrap.appendChild(badge);

    if (file.replace_status === "processing") {
      var updating = document.createElement("span");
      updating.className = "st-updating";
      updating.textContent = t("files.status.updating");
      wrap.appendChild(updating);
    }

    return wrap;
  }

  function buildFileMenuItems(file) {
    var busy = file.status === "processing" || file.replace_status === "processing";
    return [
      {
        actionId: "replace",
        label: t("files.action.replace"),
        disabled: busy,
        onSelect: function () {
          upload.startReplaceFile(file);
        },
      },
      {
        actionId: "move",
        label: t("files.action.move"),
        disabled: false,
        onSelect: function () {
          dialogs.openMoveDialog(file);
        },
      },
      {
        actionId: "delete",
        label: t("files.action.delete"),
        danger: true,
        disabled: false,
        onSelect: function () {
          dialogs.openConfirmDialog(
            t("files.dialog.delete_file_title"),
            t("files.dialog.delete_file_body", { title: file.title }),
            function () {
              return deleteFile(file.id);
            }
          );
        },
      },
    ];
  }

  function renderFilesList() {
    if (!listCardEl || !listBodyEl || !emptyCardEl) {
      return;
    }
    var sorted = getSortedFiles();

    if (sorted.length === 0) {
      listCardEl.hidden = true;
      if (!state.loaded) {
        emptyCardEl.hidden = true;
        return;
      }
      emptyCardEl.hidden = false;
      var hasQuery = state.searchQuery.trim() !== "";
      if (hasQuery) {
        emptyTitleEl.textContent = t("files.empty.search_title");
        emptySubEl.hidden = true;
        emptyUploadBtn.hidden = true;
      } else if (state.used === 0) {
        emptyTitleEl.textContent = t("files.empty.title");
        emptySubEl.textContent = t("files.empty.subtitle");
        emptySubEl.hidden = false;
        emptyUploadBtn.hidden = false;
      } else {
        emptyTitleEl.textContent = t("files.empty.collection_title");
        emptySubEl.hidden = true;
        emptyUploadBtn.hidden = false;
      }
      return;
    }

    emptyCardEl.hidden = true;
    listCardEl.hidden = false;
    listBodyEl.innerHTML = "";

    sorted.forEach(function (file) {
      var row = document.createElement("div");
      row.className = file.status === "ready" ? "file-row is-ready" : "file-row";
      row.setAttribute("role", "listitem");
      row.setAttribute("data-file-id", file.id);
      row.setAttribute("data-status", file.status);

      var fmt = document.createElement("span");
      fmt.className = "fmt";
      fmt.textContent = String(file.format || "").toUpperCase();

      var main = document.createElement("div");
      main.className = "file-main";

      if (file.status === "ready") {
        var link = document.createElement("a");
        link.className = "fn fn-link";
        link.href = "/files/" + encodeURIComponent(file.id);
        link.textContent = file.title;
        main.appendChild(link);
      } else {
        var titleSpan = document.createElement("span");
        titleSpan.className = "fn";
        titleSpan.textContent = file.title;
        main.appendChild(titleSpan);
      }

      var colObj = collections.getCollectionById(file.collection_id);
      var colName = formatCollectionName(colObj, t) || t("collection.default");
      var formattedDate = formatDate(file.created_at, locale, t);

      if (file.status === "error") {
        var errSub = document.createElement("span");
        errSub.className = "file-sub err";
        errSub.textContent = formatItemError(file.error_message, I18N, t);
        main.appendChild(errSub);
      } else if (file.replace_status === "error") {
        var repErrSub = document.createElement("span");
        repErrSub.className = "file-sub err";
        repErrSub.textContent = t("files.item_error.replace_prefix", {
          reason: formatItemError(file.replace_error_message, I18N, t),
        });
        main.appendChild(repErrSub);
      } else {
        var mobSub = document.createElement("span");
        mobSub.className = "file-sub file-sub-mobile";
        mobSub.textContent = colName + " · " + formattedDate;
        main.appendChild(mobSub);
      }

      var colCell = document.createElement("span");
      colCell.className = "file-col";
      colCell.textContent = colName;

      var sizeCell = document.createElement("span");
      sizeCell.className = "file-size";
      sizeCell.textContent = formatSize(file.size_bytes, locale, t);

      var dateCell = document.createElement("span");
      dateCell.className = "file-date";
      dateCell.textContent = formattedDate;

      var statusWrap = renderStatusBadge(file);

      var menuBtn = document.createElement("button");
      menuBtn.type = "button";
      menuBtn.className = "row-menu-btn";
      menuBtn.setAttribute("data-action", "file-menu");
      menuBtn.setAttribute("data-file-id", file.id);
      menuBtn.setAttribute("aria-haspopup", "menu");
      menuBtn.setAttribute("aria-expanded", "false");
      menuBtn.setAttribute("aria-label", t("files.action.menu_aria", { title: file.title }));
      menuBtn.appendChild(createDotsIcon());
      menu.wireMenuTrigger(menuBtn, function () {
        return buildFileMenuItems(file);
      });

      if (file.status === "ready") {
        row.addEventListener("click", function (event) {
          var target = event.target;
          if (target instanceof Element) {
            if (target.closest("button") || target.closest("a")) {
              return;
            }
          }
          window.location.href = "/files/" + encodeURIComponent(file.id);
        });
      }

      row.appendChild(fmt);
      row.appendChild(main);
      row.appendChild(colCell);
      row.appendChild(sizeCell);
      row.appendChild(dateCell);
      row.appendChild(statusWrap);
      row.appendChild(menuBtn);
      listBodyEl.appendChild(row);
    });
  }

  function buildFilesUrl() {
    var params = new URLSearchParams();
    if (state.activeCollectionId) {
      params.set("collection_id", state.activeCollectionId);
    }
    var trimmed = state.searchQuery.trim();
    if (trimmed) {
      params.set("q", trimmed);
    }
    var qs = params.toString();
    return qs ? "/api/files?" + qs : "/api/files";
  }

  function hasProcessingFiles() {
    for (var i = 0; i < state.files.length; i += 1) {
      var item = state.files[i];
      if (item.status === "processing" || item.replace_status === "processing") {
        return true;
      }
    }
    return false;
  }

  function stopPolling() {
    if (state.pollTimer !== null) {
      window.clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function syncPolling() {
    if (hasProcessingFiles()) {
      if (state.pollTimer === null && !state.pollInFlight) {
        state.pollTimer = window.setTimeout(runPoll, POLL_INTERVAL_MS);
      }
    } else {
      stopPolling();
    }
  }

  async function runPoll() {
    state.pollTimer = null;
    if (!hasProcessingFiles()) {
      return;
    }
    state.pollInFlight = true;
    var seqBefore = state.fetchSeq;
    try {
      var res = await apiJson(buildFilesUrl(), { method: "GET" });
      if (res.ok && res.data && seqBefore === state.fetchSeq) {
        var wasProcessing = hasProcessingFiles();
        state.files = Array.isArray(res.data.items) ? res.data.items : [];
        if (typeof res.data.used === "number") {
          state.used = res.data.used;
        }
        if (typeof res.data.limit === "number") {
          state.limit = res.data.limit;
        }
        state.loaded = true;
        renderCounter();
        renderFilesList();
        if (wasProcessing && !hasProcessingFiles()) {
          collections.fetchCollections();
        }
      }
    } catch (_err) {
      // Transient polling error; retry on next tick if still processing
    } finally {
      state.pollInFlight = false;
      syncPolling();
    }
  }

  async function fetchFiles() {
    var mySeq = state.fetchSeq + 1;
    state.fetchSeq = mySeq;
    try {
      var res = await apiJson(buildFilesUrl(), { method: "GET" });
      if (mySeq !== state.fetchSeq) {
        return;
      }
      if (!res.ok || !res.data) {
        showAlert(
          (res.data && res.data.detail) || t("files.error.network")
        );
        return;
      }
      state.files = Array.isArray(res.data.items) ? res.data.items : [];
      if (typeof res.data.used === "number") {
        state.used = res.data.used;
      }
      if (typeof res.data.limit === "number") {
        state.limit = res.data.limit;
      }
      state.loaded = true;
      renderCounter();
      renderFilesList();
      syncPolling();
    } catch (_err) {
      if (mySeq === state.fetchSeq) {
        showAlert(t("files.error.network"));
      }
    }
  }

  async function moveFileToCollection(fileId, targetCollectionId) {
    hideAlert();
    try {
      var res = await apiJson("/api/files/" + encodeURIComponent(fileId), {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ collection_id: targetCollectionId }),
      });
      if (!res.ok) {
        showAlert((res.data && res.data.detail) || t("files.error.network"));
        return;
      }
      await Promise.all([collections.fetchCollections(), fetchFiles()]);
    } catch (_err) {
      showAlert(t("files.error.network"));
    }
  }

  async function deleteFile(fileId) {
    hideAlert();
    try {
      var res = await apiJson("/api/files/" + encodeURIComponent(fileId), {
        method: "DELETE",
      });
      if (!res.ok) {
        showAlert((res.data && res.data.detail) || t("files.error.network"));
        return;
      }
      await Promise.all([collections.fetchCollections(), fetchFiles()]);
    } catch (_err) {
      showAlert(t("files.error.network"));
    }
  }

  var menu = createActionMenu({
    menuPopover: menuPopover,
    menuListEl: menuListEl,
    state: state,
  });

  var dialogs = createFilesDialogs({
    confirmDialog: confirmDialog,
    confirmTitleEl: confirmTitleEl,
    confirmBodyEl: confirmBodyEl,
    moveDialog: moveDialog,
    moveBodyEl: moveBodyEl,
    moveListEl: moveListEl,
    state: state,
    t: t,
    formatCollectionName: function (col) {
      return formatCollectionName(col, t);
    },
    moveFileToCollection: moveFileToCollection,
  });

  var collections = createCollectionsController({
    chipsEl: chipsEl,
    state: state,
    t: t,
    showAlert: showAlert,
    hideAlert: hideAlert,
    wireMenuTrigger: menu.wireMenuTrigger,
    openConfirmDialog: dialogs.openConfirmDialog,
    renderFilesList: renderFilesList,
    fetchFiles: fetchFiles,
  });

  var upload = createUploadController({
    uploadInput: uploadInput,
    replaceInput: replaceInput,
    maxFileSizeBytes: MAX_FILE_SIZE_BYTES,
    state: state,
    t: t,
    showAlert: showAlert,
    hideAlert: hideAlert,
    renderCounter: renderCounter,
    renderFilesList: renderFilesList,
    syncPolling: syncPolling,
    fetchCollections: collections.fetchCollections,
  });

  /* Event bindings */
  if (uploadBtn) {
    uploadBtn.addEventListener("click", upload.triggerFilePicker);
  }
  if (emptyUploadBtn) {
    emptyUploadBtn.addEventListener("click", upload.triggerFilePicker);
  }
  if (uploadInput) {
    uploadInput.addEventListener("change", function () {
      var selected = uploadInput.files;
      upload.handleUploadFiles(selected).finally(function () {
        uploadInput.value = "";
      });
    });
  }
  if (replaceInput) {
    replaceInput.addEventListener("change", function () {
      var selected = replaceInput.files && replaceInput.files[0];
      upload.handleReplaceSelected(selected).finally(function () {
        replaceInput.value = "";
      });
    });
  }

  if (alertDismissBtn) {
    alertDismissBtn.addEventListener("click", hideAlert);
  }

  if (sortToggleBtn) {
    sortToggleBtn.addEventListener("click", function () {
      state.sortBy = state.sortBy === "date" ? "name" : "date";
      renderSortToggle();
      renderFilesList();
    });
  }

  if (searchInput) {
    searchInput.addEventListener("input", function () {
      state.searchQuery = searchInput.value;
      if (searchClearBtn) {
        searchClearBtn.hidden = state.searchQuery.length === 0;
      }
      if (state.searchTimer !== null) {
        window.clearTimeout(state.searchTimer);
      }
      state.searchTimer = window.setTimeout(function () {
        state.searchTimer = null;
        fetchFiles();
      }, SEARCH_DEBOUNCE_MS);
    });

    searchInput.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && searchInput.value) {
        event.preventDefault();
        searchInput.value = "";
        state.searchQuery = "";
        if (searchClearBtn) {
          searchClearBtn.hidden = true;
        }
        if (state.searchTimer !== null) {
          window.clearTimeout(state.searchTimer);
          state.searchTimer = null;
        }
        fetchFiles();
      } else if (event.key === "Enter") {
        if (event.isComposing || event.keyCode === 229) {
          return;
        }
        event.preventDefault();
        if (state.searchTimer !== null) {
          window.clearTimeout(state.searchTimer);
          state.searchTimer = null;
        }
        fetchFiles();
      }
    });
  }

  if (searchClearBtn) {
    searchClearBtn.addEventListener("click", function () {
      if (searchInput) {
        searchInput.value = "";
        searchInput.focus();
      }
      state.searchQuery = "";
      searchClearBtn.hidden = true;
      if (state.searchTimer !== null) {
        window.clearTimeout(state.searchTimer);
        state.searchTimer = null;
      }
      fetchFiles();
    });
  }

  /* Initial load */
  renderSortToggle();
  Promise.all([collections.fetchCollections(), fetchFiles()]);
}

initFilesPage();

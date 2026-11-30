(function () {
  "use strict";

  var root = document.getElementById("home-page");
  if (!root) {
    return;
  }

  var POLL_INTERVAL_MS = 1200;
  var SIDE_STORAGE_KEY = "paperless_side_chat";
  var ALLOWED_EXTENSIONS = {
    pdf: true,
    doc: true,
    docx: true,
    txt: true,
    xls: true,
    xlsx: true,
    csv: true,
  };

  function readJsonScript(id) {
    var el = document.getElementById(id);
    if (!el || !el.textContent) {
      return {};
    }
    try {
      return JSON.parse(el.textContent);
    } catch (_err) {
      return {};
    }
  }

  var config = readJsonScript("home-state");
  var i18n = readJsonScript("home-i18n");
  var lang = (root.getAttribute("data-lang") || "ru").toLowerCase();
  var locale = lang === "en" ? "en-US" : "ru-RU";
  var pluralRules =
    typeof Intl !== "undefined" && typeof Intl.PluralRules === "function"
      ? new Intl.PluralRules(locale)
      : null;

  var alertEl = document.getElementById("home-alert");
  var alertTextEl = document.getElementById("home-alert-text");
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

  var SUPPORTS_NATIVE_POPOVER =
    Boolean(menuPopover) && typeof menuPopover.showPopover === "function";
  var USE_NATIVE_ANCHOR =
    typeof CSS !== "undefined" &&
    typeof CSS.supports === "function" &&
    CSS.supports("position-area", "block-end");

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
    uploadedFromHome: false,
    uploadedFileIds: [],
  };

  function tr(key, vars) {
    var template = i18n[key] || key;
    if (!vars) {
      return template;
    }
    return template.replace(/\{(\w+)\}/g, function (_m, name) {
      return Object.prototype.hasOwnProperty.call(vars, name) ? String(vars[name]) : "";
    });
  }

  function getCookie(name) {
    var pattern = new RegExp("(?:^|;\\s*)" + name + "=([^;]*)");
    var match = document.cookie.match(pattern);
    return match ? decodeURIComponent(match[1]) : "";
  }

  function showAlert(message) {
    if (!alertEl || !alertTextEl) {
      return;
    }
    alertTextEl.textContent = message;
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
  }

  function collectionDisplayName(col) {
    if (col && col.is_default) {
      return tr("collection.default");
    }
    return col ? col.name : "";
  }

  function formatTimeOnly(date) {
    return date.toLocaleTimeString(locale, {
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
  }

  function formatFileWhen(isoString) {
    if (!isoString) {
      return "";
    }
    var date = new Date(isoString);
    if (Number.isNaN(date.getTime())) {
      return "";
    }
    var now = new Date();
    var startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    var startYesterday = new Date(startToday.getTime() - 86400000);
    var startTarget = new Date(date.getFullYear(), date.getMonth(), date.getDate());
    if (startTarget.getTime() === startToday.getTime()) {
      return formatTimeOnly(date);
    }
    if (startTarget.getTime() === startYesterday.getTime()) {
      return tr("chat.date.yesterday").toLowerCase();
    }
    return date.toLocaleDateString(locale, {
      day: "numeric",
      month: "short",
    });
  }

  function formatChatDate(isoString, lowercase) {
    if (!isoString) {
      return "";
    }
    var date = new Date(isoString);
    if (Number.isNaN(date.getTime())) {
      return "";
    }
    var now = new Date();
    var startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    var startYesterday = new Date(startToday.getTime() - 86400000);
    var startTarget = new Date(date.getFullYear(), date.getMonth(), date.getDate());

    var label = "";
    if (startTarget.getTime() === startToday.getTime()) {
      label = tr("chat.date.today", { time: formatTimeOnly(date) });
    } else if (startTarget.getTime() === startYesterday.getTime()) {
      label = tr("chat.date.yesterday");
    } else {
      label = date.toLocaleDateString(locale, {
        day: "numeric",
        month: "short",
      });
    }
    if (lowercase && label) {
      return label.charAt(0).toLowerCase() + label.slice(1);
    }
    return label;
  }

  function formatSourcesCount(count) {
    var category = pluralRules ? pluralRules.select(count) : count === 1 ? "one" : "other";
    var key = "home.chats.sources_" + category;
    if (!Object.prototype.hasOwnProperty.call(i18n, key)) {
      key = "home.chats.sources_other";
    }
    return tr(key, { count: count });
  }

  function createDotsSvg() {
    var ns = "http://www.w3.org/2000/svg";
    var svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 16 16");
    svg.setAttribute("fill", "currentColor");
    svg.setAttribute("aria-hidden", "true");
    [3.5, 8, 12.5].forEach(function (cx) {
      var circle = document.createElementNS(ns, "circle");
      circle.setAttribute("cx", String(cx));
      circle.setAttribute("cy", "8");
      circle.setAttribute("r", "1.25");
      svg.appendChild(circle);
    });
    return svg;
  }

  function updateUrlCollectionParam() {
    var url = new URL(window.location.href);
    if (state.selectedCollectionId) {
      url.searchParams.set("c", state.selectedCollectionId);
    } else {
      url.searchParams.delete("c");
    }
    var nextUrl = url.pathname + (url.search ? url.search : "");
    window.history.replaceState(null, "", nextUrl);
  }

  function closeMenu() {
    if (!menuPopover) {
      return;
    }
    if (SUPPORTS_NATIVE_POPOVER) {
      try {
        if (menuPopover.matches(":popover-open")) {
          menuPopover.hidePopover();
        }
      } catch (_err) {
        // Ignore if not open.
      }
    } else {
      menuPopover.hidden = true;
    }
    if (state.activeMenuTrigger) {
      state.activeMenuTrigger.setAttribute("aria-expanded", "false");
      state.activeMenuTrigger = null;
    }
  }

  function positionMenuFallback(trigger) {
    if (!menuPopover || !trigger) {
      return;
    }
    var rect = trigger.getBoundingClientRect();
    var menuRect = menuPopover.getBoundingClientRect();
    var left = Math.min(
      window.innerWidth - menuRect.width - 12,
      Math.max(12, rect.right - menuRect.width)
    );
    var top = rect.bottom + 6;
    if (top + menuRect.height > window.innerHeight - 12) {
      top = Math.max(12, rect.top - menuRect.height - 6);
    }
    menuPopover.style.left = Math.round(left) + "px";
    menuPopover.style.top = Math.round(top) + "px";
  }

  function openChatMenu(trigger, chat) {
    if (!menuPopover || !menuListEl) {
      return;
    }
    if (state.activeMenuTrigger === trigger) {
      closeMenu();
      return;
    }
    closeMenu();

    menuListEl.textContent = "";

    var renameBtn = document.createElement("button");
    renameBtn.type = "button";
    renameBtn.className = "action-menu-item";
    renameBtn.textContent = tr("home.chats.rename");
    renameBtn.addEventListener("click", function () {
      state.dialogReturnFocus = trigger;
      closeMenu();
      openRenameDialog(chat);
    });
    menuListEl.appendChild(renameBtn);

    var delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "action-menu-item danger";
    delBtn.textContent = tr("home.chats.delete");
    delBtn.addEventListener("click", function () {
      state.dialogReturnFocus = trigger;
      closeMenu();
      openDeleteDialog(chat);
    });
    menuListEl.appendChild(delBtn);

    state.activeMenuTrigger = trigger;
    trigger.setAttribute("aria-expanded", "true");

    if (SUPPORTS_NATIVE_POPOVER) {
      menuPopover.style.left = "";
      menuPopover.style.top = "";
      try {
        menuPopover.showPopover({ source: trigger });
      } catch (_err) {
        menuPopover.showPopover();
      }
      if (!USE_NATIVE_ANCHOR) {
        positionMenuFallback(trigger);
      }
    } else {
      menuPopover.hidden = false;
      positionMenuFallback(trigger);
    }
  }

  function clearSidePanelIfDeleted(chatId) {
    try {
      var raw = window.sessionStorage.getItem(SIDE_STORAGE_KEY);
      if (!raw) {
        return;
      }
      var parsed = JSON.parse(raw);
      if (parsed && parsed.chatId === chatId) {
        window.sessionStorage.setItem(
          SIDE_STORAGE_KEY,
          JSON.stringify({ open: false, chatId: null })
        );
        var panel = document.getElementById("chat-side-panel");
        if (panel) {
          panel.hidden = true;
          document.body.classList.remove("has-side-chat");
        }
      }
    } catch (_err) {
      // Ignore storage errors.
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
      renderChats();
    }
  }

  function openRenameDialog(chat) {
    if (!renameDialog || !renameInput) {
      return;
    }
    state.pendingRenameChat = chat;
    renameInput.value = chat.title || "";
    if (renameErrorEl) {
      renameErrorEl.hidden = true;
      renameErrorEl.textContent = "";
    }
    if (renameSaveBtn) {
      renameSaveBtn.disabled = false;
    }
    renameDialog.showModal();
    renameInput.focus();
    renameInput.select();
  }

  function submitRenameDialog() {
    var chat = state.pendingRenameChat;
    if (!chat || !renameInput) {
      return;
    }
    var trimmed = renameInput.value.trim();
    if (!trimmed || trimmed.length > 60) {
      if (renameErrorEl) {
        renameErrorEl.textContent = tr("chat.error.title_invalid");
        renameErrorEl.hidden = false;
      }
      renameInput.focus();
      return;
    }
    if (trimmed === chat.title) {
      renameDialog.close("cancel");
      return;
    }
    if (renameSaveBtn) {
      renameSaveBtn.disabled = true;
    }
    var csrf = getCookie("csrf_token");
    fetch("/api/chats/" + encodeURIComponent(chat.id), {
      method: "PATCH",
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": csrf,
      },
      body: JSON.stringify({ title: trimmed }),
    })
      .then(function (resp) {
        if (!resp.ok) {
          return resp
            .json()
            .catch(function () {
              return {};
            })
            .then(function (body) {
              throw new Error((body && body.detail) || tr("files.error.network"));
            });
        }
        return resp.json();
      })
      .then(function (updated) {
        var finalTitle = (updated && updated.title) || trimmed;
        applyRenamedChatLocally(chat.id, finalTitle);
        window.dispatchEvent(
          new CustomEvent("paperless:chat-renamed", {
            detail: { chatId: chat.id, title: finalTitle },
          })
        );
        renameDialog.close("saved");
      })
      .catch(function (err) {
        if (renameErrorEl) {
          renameErrorEl.textContent = (err && err.message) || tr("files.error.network");
          renameErrorEl.hidden = false;
        }
        if (renameSaveBtn) {
          renameSaveBtn.disabled = false;
        }
        renameInput.focus();
      });
  }

  function openDeleteDialog(chat) {
    if (!deleteDialog || !deleteBodyEl) {
      return;
    }
    state.pendingDeleteChat = chat;
    deleteBodyEl.textContent = tr("home.chats.delete_dialog_body", {
      title: chat.title,
    });
    deleteDialog.returnValue = "cancel";
    deleteDialog.showModal();
    if (deleteCancelBtn) {
      deleteCancelBtn.focus();
    }
  }

  function deleteChat(chatId) {
    var csrf = getCookie("csrf_token");
    return fetch("/api/chats/" + encodeURIComponent(chatId), {
      method: "DELETE",
      headers: {
        "X-CSRF-Token": csrf,
      },
    })
      .then(function (resp) {
        if (!resp.ok && resp.status !== 204) {
          throw new Error("delete_failed");
        }
        clearSidePanelIfDeleted(chatId);
        return loadAllData();
      })
      .catch(function () {
        showAlert(tr("files.error.network"));
      });
  }

  function renderChips() {
    if (!chipsEl) {
      return;
    }
    chipsEl.textContent = "";

    var allBtn = document.createElement("button");
    allBtn.type = "button";
    allBtn.className = "chip" + (state.selectedCollectionId === "" ? " on" : "");
    allBtn.setAttribute("data-collection-id", "");
    allBtn.textContent = tr("files.chip.all");
    allBtn.addEventListener("click", function () {
      selectCollection("");
    });
    chipsEl.appendChild(allBtn);

    for (var i = 0; i < state.collections.length; i += 1) {
      var col = state.collections[i];
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "chip" + (state.selectedCollectionId === col.id ? " on" : "");
      btn.setAttribute("data-collection-id", col.id);
      btn.textContent = collectionDisplayName(col);
      (function (colId) {
        btn.addEventListener("click", function () {
          selectCollection(colId);
        });
      })(col.id);
      chipsEl.appendChild(btn);
    }
  }

  function renderRecentFiles() {
    if (!recentListEl) {
      return;
    }
    recentListEl.textContent = "";

    for (var i = 0; i < state.recentFiles.length; i += 1) {
      var item = state.recentFiles[i];
      var link = document.createElement("a");
      link.href = "/files/" + encodeURIComponent(item.id) + "?from=home";
      link.className = "rf-item";
      link.setAttribute("data-file-id", item.id);
      link.title = item.title;

      var fmt = document.createElement("span");
      fmt.className = "fmt";
      fmt.textContent = String(item.format || "").toUpperCase();

      var tx = document.createElement("span");
      tx.className = "tx";

      var fn = document.createElement("span");
      fn.className = "fn";
      fn.textContent = item.title;
      fn.title = item.title;

      var sub = document.createElement("span");
      sub.className = "sub";
      if (item.last_opened_at) {
        var openedKey =
          item.last_opened_from === "chat"
            ? "home.recent.opened_chat"
            : "home.recent.opened_files";
        sub.textContent = tr(openedKey, { when: formatFileWhen(item.last_opened_at) });
      } else {
        sub.textContent = tr("home.recent.uploaded", {
          when: formatFileWhen(item.created_at),
        });
      }

      tx.appendChild(fn);
      tx.appendChild(sub);
      link.appendChild(fmt);
      link.appendChild(tx);

      var tag = document.createElement("span");
      tag.className = "tagc";
      tag.textContent = item.collection_is_default
        ? tr("collection.default")
        : item.collection_name;
      link.appendChild(tag);

      recentListEl.appendChild(link);
    }

    if (state.recentFiles.length === 1) {
      var uploadCard = document.createElement("button");
      uploadCard.type = "button";
      uploadCard.className = "rf-upload-card";
      uploadCard.id = "home-recent-upload-card";

      var plus = document.createElement("span");
      plus.className = "plus";
      plus.setAttribute("aria-hidden", "true");
      plus.textContent = "+";

      var uploadTx = document.createElement("span");
      uploadTx.className = "rf-upload-tx";

      var titleEl = document.createElement("b");
      titleEl.textContent = tr("home.recent.upload_title");

      var formatsEl = document.createElement("small");
      formatsEl.textContent = tr("home.recent.upload_formats");

      uploadTx.appendChild(titleEl);
      uploadTx.appendChild(formatsEl);
      uploadCard.appendChild(plus);
      uploadCard.appendChild(uploadTx);

      uploadCard.addEventListener("click", function () {
        if (uploadInput) {
          uploadInput.click();
        }
      });

      recentListEl.appendChild(uploadCard);
    }
  }

  function renderChats() {
    if (chatsCounterEl) {
      chatsCounterEl.textContent = tr("home.chats.counter", {
        used: state.totalChatsAll,
        limit: state.chatsLimit,
      });
    }

    if (!chatsListEl || !noChatsEl) {
      return;
    }

    if (state.chats.length === 0) {
      chatsListEl.hidden = true;
      noChatsEl.hidden = false;
      return;
    }

    noChatsEl.hidden = true;
    chatsListEl.hidden = false;
    chatsListEl.textContent = "";

    // Desktop first card: dashed "New chat"
    var newCard = document.createElement("a");
    newCard.href = "/chat";
    newCard.className = "cc new";

    var plus = document.createElement("span");
    plus.className = "plus";
    plus.setAttribute("aria-hidden", "true");
    plus.textContent = "+";

    var b = document.createElement("b");
    b.textContent = tr("home.chats.new_title");

    var small = document.createElement("small");
    small.textContent = tr("home.chats.new_subtitle");

    newCard.appendChild(plus);
    newCard.appendChild(b);
    newCard.appendChild(small);
    chatsListEl.appendChild(newCard);

    for (var i = 0; i < state.chats.length; i += 1) {
      var chat = state.chats[i];
      var row = document.createElement("div");
      row.className = "ch-row";
      row.setAttribute("data-chat-id", chat.id);

      var top = document.createElement("div");
      top.className = "ch-top";

      var link = document.createElement("a");
      link.href = "/chat/" + encodeURIComponent(chat.id);
      link.className = "ch-link";

      var title = document.createElement("span");
      title.className = "ch-title";
      title.textContent = chat.title;
      title.title = chat.title;

      link.appendChild(title);

      var previewText = typeof chat.preview === "string" ? chat.preview.trim() : "";
      if (previewText) {
        var previewEl = document.createElement("span");
        previewEl.className = "ch-preview";
        previewEl.textContent = previewText;
        link.appendChild(previewEl);
      }

      var subMobile = document.createElement("span");
      subMobile.className = "ch-sub-mobile";
      var sourcesCount = Number(chat.sources_count || 0);
      if (sourcesCount > 0) {
        subMobile.textContent =
          formatSourcesCount(sourcesCount) + " · " + formatChatDate(chat.updated_at, true);
      } else {
        subMobile.textContent = formatChatDate(chat.updated_at, false);
      }

      link.appendChild(subMobile);

      var menuBtn = document.createElement("button");
      menuBtn.type = "button";
      menuBtn.className = "chat-menu-btn";
      menuBtn.setAttribute("aria-haspopup", "menu");
      menuBtn.setAttribute("aria-expanded", "false");
      menuBtn.setAttribute("aria-label", tr("home.chats.menu_aria", { title: chat.title }));
      menuBtn.appendChild(createDotsSvg());
      (function (btnEl, chatObj) {
        btnEl.addEventListener("click", function (event) {
          event.preventDefault();
          event.stopPropagation();
          openChatMenu(btnEl, chatObj);
        });
      })(menuBtn, chat);

      top.appendChild(link);
      top.appendChild(menuBtn);
      row.appendChild(top);

      var foot = document.createElement("div");
      foot.className = "ch-foot-desktop";

      var minis = document.createElement("span");
      minis.className = "minis";
      var formats = Array.isArray(chat.formats) ? chat.formats : [];
      for (var j = 0; j < formats.length; j += 1) {
        var badge = document.createElement("span");
        badge.className = "mini";
        badge.textContent = String(formats[j]).toUpperCase();
        minis.appendChild(badge);
      }

      var dateEl = document.createElement("small");
      dateEl.textContent = formatChatDate(chat.updated_at, false);

      foot.appendChild(minis);
      foot.appendChild(dateEl);
      row.appendChild(foot);

      // Clicking card background on desktop navigates to the chat.
      (function (chatId) {
        row.addEventListener("click", function (event) {
          var target = event.target;
          if (target instanceof Element && target.closest("a, button")) {
            return;
          }
          window.location.href = "/chat/" + encodeURIComponent(chatId);
        });
      })(chat.id);

      chatsListEl.appendChild(row);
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
    renderChips();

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
      renderRecentFiles();
    } else {
      recentSectionEl.hidden = true;
    }

    chatsSectionEl.hidden = false;
    renderChats();
  }

  function selectCollection(collectionId) {
    if (state.selectedCollectionId === collectionId) {
      return;
    }
    state.selectedCollectionId = collectionId;
    updateUrlCollectionParam();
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
            updateUrlCollectionParam();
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

  function getFileExtension(name) {
    var dot = String(name || "").lastIndexOf(".");
    if (dot <= 0) {
      return "";
    }
    return String(name).slice(dot + 1).toLowerCase();
  }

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

    files.forEach(function (file) {
      chain = chain.then(function () {
        var ext = getFileExtension(file.name);
        if (!ALLOWED_EXTENSIONS[ext]) {
          showAlert(tr("ingestion.error.unsupported_format"));
          return;
        }
        if (file.size > maxBytes) {
          showAlert(tr("ingestion.error.file_too_large"));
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
                  showAlert((body && body.detail) || tr("files.error.network"));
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
        state.uploadedFromHome = true;
        state.uploadedFileIds = uploadedIds;
        loadAllData();
      } else {
        renderView();
      }
    });
  }

  // Event wiring
  if (alertDismissBtn) {
    alertDismissBtn.addEventListener("click", hideAlert);
  }

  if (collectionAllBtn) {
    collectionAllBtn.addEventListener("click", function () {
      selectCollection("");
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

  if (renameDialog) {
    renameDialog.addEventListener("click", function (event) {
      if (event.target !== renameDialog) {
        return;
      }
      var rect = renameDialog.getBoundingClientRect();
      var inside =
        event.clientX >= rect.left &&
        event.clientX <= rect.right &&
        event.clientY >= rect.top &&
        event.clientY <= rect.bottom;
      if (!inside) {
        renameDialog.close("cancel");
      }
    });
    renameDialog.addEventListener("close", function () {
      state.pendingRenameChat = null;
      var returnTarget = state.dialogReturnFocus;
      state.dialogReturnFocus = null;
      if (returnTarget && document.contains(returnTarget)) {
        returnTarget.focus();
      }
    });
  }

  if (renameCancelBtn && renameDialog) {
    renameCancelBtn.addEventListener("click", function () {
      renameDialog.close("cancel");
    });
  }

  if (renameForm) {
    renameForm.addEventListener("submit", function (event) {
      event.preventDefault();
      submitRenameDialog();
    });
  }

  if (renameInput) {
    renameInput.addEventListener("keydown", function (event) {
      if (event.key === "Enter" && (event.isComposing || event.keyCode === 229)) {
        event.preventDefault();
      }
    });
  }

  window.addEventListener("paperless:chat-renamed", function (event) {
    var detail = event && event.detail;
    if (detail && detail.chatId && detail.title) {
      applyRenamedChatLocally(detail.chatId, detail.title);
    }
  });

  if (deleteDialog) {
    deleteDialog.addEventListener("click", function (event) {
      if (event.target !== deleteDialog) {
        return;
      }
      var rect = deleteDialog.getBoundingClientRect();
      var inside =
        event.clientX >= rect.left &&
        event.clientX <= rect.right &&
        event.clientY >= rect.top &&
        event.clientY <= rect.bottom;
      if (!inside) {
        deleteDialog.close("cancel");
      }
    });
    deleteDialog.addEventListener("close", function () {
      var pending = state.pendingDeleteChat;
      state.pendingDeleteChat = null;
      var returnTarget = state.dialogReturnFocus;
      state.dialogReturnFocus = null;
      if (deleteDialog.returnValue === "confirm" && pending) {
        deleteChat(pending.id);
      } else if (returnTarget && document.contains(returnTarget)) {
        returnTarget.focus();
      }
    });
  }

  if (menuPopover && SUPPORTS_NATIVE_POPOVER) {
    menuPopover.addEventListener("toggle", function (event) {
      if (event.newState === "closed" && state.activeMenuTrigger) {
        state.activeMenuTrigger.setAttribute("aria-expanded", "false");
        state.activeMenuTrigger = null;
      }
    });
  } else {
    document.addEventListener("click", function (event) {
      if (!state.activeMenuTrigger || !menuPopover || menuPopover.hidden) {
        return;
      }
      var target = event.target;
      if (
        target instanceof Element &&
        !menuPopover.contains(target) &&
        !state.activeMenuTrigger.contains(target)
      ) {
        closeMenu();
      }
    });
  }

  loadAllData();
})();

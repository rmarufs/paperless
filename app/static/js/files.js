(function () {
  "use strict";

  var POLL_INTERVAL_MS = 2000;
  var SEARCH_DEBOUNCE_MS = 300;
  var ALLOWED_EXTS = {
    pdf: true,
    doc: true,
    docx: true,
    txt: true,
    xls: true,
    xlsx: true,
    csv: true,
  };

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

  function getCookie(name) {
    var pattern = new RegExp("(?:^|;\\s*)" + name + "=([^;]*)");
    var match = document.cookie.match(pattern);
    return match ? decodeURIComponent(match[1]) : "";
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
  };

  var SUPPORTS_NATIVE_POPOVER = Object.prototype.hasOwnProperty.call(
    HTMLElement.prototype,
    "popover"
  );
  var SUPPORTS_FOCUSGROUP = "focusGroup" in HTMLElement.prototype;
  var SUPPORTS_ANCHOR_POS =
    typeof CSS !== "undefined" &&
    typeof CSS.supports === "function" &&
    CSS.supports("position-area", "block-end");
  var SUPPORTS_TOGGLE_SOURCE =
    typeof ToggleEvent !== "undefined" && "source" in ToggleEvent.prototype;
  var USE_NATIVE_ANCHOR = SUPPORTS_NATIVE_POPOVER && SUPPORTS_ANCHOR_POS && SUPPORTS_TOGGLE_SOURCE;

  function showAlert(message) {
    if (!alertEl || !alertTextEl) {
      return;
    }
    alertTextEl.textContent = message;
    alertEl.hidden = false;
  }

  function hideAlert() {
    if (!alertEl || !alertTextEl) {
      return;
    }
    alertTextEl.textContent = "";
    alertEl.hidden = true;
  }

  function formatCollectionName(col) {
    if (!col) {
      return "";
    }
    return col.is_default ? t("collection.default") : col.name;
  }

  function getCollectionById(collectionId) {
    for (var i = 0; i < state.collections.length; i += 1) {
      if (state.collections[i].id === collectionId) {
        return state.collections[i];
      }
    }
    return null;
  }

  function formatSize(bytes) {
    if (typeof bytes !== "number" || bytes < 0) {
      return "";
    }
    if (bytes < 1024) {
      return bytes + " " + t("files.size.b");
    }
    if (bytes < 1024 * 1024) {
      return Math.max(1, Math.round(bytes / 1024)) + " " + t("files.size.kb");
    }
    var mb = bytes / (1024 * 1024);
    var formatted = mb.toLocaleString(locale, {
      minimumFractionDigits: 1,
      maximumFractionDigits: 1,
    });
    return formatted + " " + t("files.size.mb");
  }

  function formatDate(isoString) {
    if (!isoString) {
      return "";
    }
    var date = new Date(isoString);
    if (Number.isNaN(date.getTime())) {
      return "";
    }
    var now = new Date();
    var diffMs = now.getTime() - date.getTime();
    if (diffMs < 120000 && diffMs >= -60000) {
      return t("files.date.now");
    }
    if (date.getFullYear() === now.getFullYear()) {
      return new Intl.DateTimeFormat(locale, {
        day: "numeric",
        month: "short",
      }).format(date);
    }
    return new Intl.DateTimeFormat(locale, {
      day: "numeric",
      month: "short",
      year: "numeric",
    }).format(date);
  }

  function formatItemError(code) {
    if (!code) {
      return t("files.item_error.default");
    }
    var key = "files.item_error." + code;
    if (Object.prototype.hasOwnProperty.call(I18N, key)) {
      return I18N[key];
    }
    return t("files.item_error.default");
  }

  function createSvgIcon(paths, viewBox) {
    var ns = "http://www.w3.org/2000/svg";
    var svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", viewBox || "0 0 16 16");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.7");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    paths.forEach(function (spec) {
      var node = document.createElementNS(ns, spec.tag);
      Object.keys(spec.attrs).forEach(function (attr) {
        node.setAttribute(attr, spec.attrs[attr]);
      });
      svg.appendChild(node);
    });
    return svg;
  }

  function createDotsIcon() {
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

  function buildInlineCollectionForm(initialValue, onSubmit, onCancel) {
    var form = document.createElement("form");
    form.className = "chip-inline-form";
    form.setAttribute("data-inline-collection-form", "true");

    var input = document.createElement("input");
    input.type = "text";
    input.className = "chip-inline-input";
    input.maxLength = 40;
    input.value = initialValue || "";
    input.placeholder = t("files.collection.name_placeholder");
    input.setAttribute("aria-label", t("files.collection.name_aria"));
    input.autocomplete = "off";

    var saveBtn = document.createElement("button");
    saveBtn.type = "submit";
    saveBtn.className = "chip-inline-btn save";
    saveBtn.setAttribute("aria-label", t("files.collection.save_aria"));
    saveBtn.appendChild(
      createSvgIcon([{ tag: "path", attrs: { d: "M3 8.5 6.5 12 13 4.5" } }])
    );

    var cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.className = "chip-inline-btn cancel";
    cancelBtn.setAttribute("aria-label", t("files.collection.cancel_aria"));
    cancelBtn.appendChild(
      createSvgIcon([{ tag: "path", attrs: { d: "M4 4 12 12M12 4 4 12" } }])
    );

    input.addEventListener("keydown", function (event) {
      if (event.key === "Escape") {
        event.preventDefault();
        onCancel();
        return;
      }
      if (event.key === "Enter") {
        event.preventDefault();
        if (event.isComposing || event.keyCode === 229) {
          return;
        }
        form.requestSubmit();
      }
    });

    cancelBtn.addEventListener("click", function () {
      onCancel();
    });

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      onSubmit(input.value, input);
    });

    form.appendChild(input);
    form.appendChild(saveBtn);
    form.appendChild(cancelBtn);
    return { form: form, input: input };
  }

  function renderChips() {
    if (!chipsEl) {
      return;
    }
    chipsEl.innerHTML = "";
    var inputToFocus = null;

    var allBtn = document.createElement("button");
    allBtn.type = "button";
    allBtn.className = state.activeCollectionId === "" ? "chip on" : "chip";
    allBtn.setAttribute("data-collection-id", "");
    allBtn.setAttribute("aria-pressed", state.activeCollectionId === "" ? "true" : "false");
    allBtn.textContent = t("files.chip.all");
    allBtn.addEventListener("click", function () {
      selectCollection("");
    });
    chipsEl.appendChild(allBtn);

    state.collections.forEach(function (col) {
      var label = formatCollectionName(col);
      var isActive = state.activeCollectionId === col.id;

      if (
        state.inlineMode &&
        state.inlineMode.type === "rename" &&
        state.inlineMode.collectionId === col.id
      ) {
        var renameInline = buildInlineCollectionForm(
          state.inlineMode.initialName,
          function (value) {
            submitRenameCollection(col.id, value);
          },
          function () {
            state.inlineMode = null;
            renderChips();
          }
        );
        chipsEl.appendChild(renameInline.form);
        inputToFocus = renameInline.input;
        return;
      }

      if (isActive && !col.is_default) {
        var group = document.createElement("span");
        group.className = "chip-active-group";
        group.setAttribute("data-collection-id", col.id);

        var labelBtn = document.createElement("button");
        labelBtn.type = "button";
        labelBtn.className = "chip-label-btn";
        labelBtn.setAttribute("aria-pressed", "true");
        labelBtn.textContent = label;
        labelBtn.addEventListener("click", function () {
          selectCollection(col.id);
        });

        var moreBtn = document.createElement("button");
        moreBtn.type = "button";
        moreBtn.className = "chip-menu-btn";
        moreBtn.setAttribute("data-action", "collection-menu");
        moreBtn.setAttribute("data-collection-id", col.id);
        moreBtn.setAttribute("aria-haspopup", "menu");
        moreBtn.setAttribute("aria-expanded", "false");
        moreBtn.setAttribute("aria-label", t("files.collection.menu_aria", { name: label }));
        moreBtn.appendChild(createDotsIcon());
        wireMenuTrigger(moreBtn, function () {
          return buildCollectionMenuItems(col);
        });

        group.appendChild(labelBtn);
        group.appendChild(moreBtn);
        chipsEl.appendChild(group);
        return;
      }

      var chipBtn = document.createElement("button");
      chipBtn.type = "button";
      chipBtn.className = isActive ? "chip on" : "chip";
      chipBtn.setAttribute("data-collection-id", col.id);
      chipBtn.setAttribute("aria-pressed", isActive ? "true" : "false");
      chipBtn.textContent = label;
      chipBtn.addEventListener("click", function () {
        selectCollection(col.id);
      });
      chipsEl.appendChild(chipBtn);
    });

    if (state.inlineMode && state.inlineMode.type === "create") {
      var createInline = buildInlineCollectionForm(
        "",
        function (value) {
          submitCreateCollection(value);
        },
        function () {
          state.inlineMode = null;
          renderChips();
          var addBtnEl = chipsEl.querySelector(".chip-add");
          if (addBtnEl) {
            addBtnEl.focus();
          }
        }
      );
      chipsEl.appendChild(createInline.form);
      inputToFocus = createInline.input;
    } else {
      var addBtn = document.createElement("button");
      addBtn.type = "button";
      addBtn.className = "chip-add";
      addBtn.id = "add-collection-btn";
      addBtn.setAttribute("aria-label", t("files.collection.add_aria"));
      addBtn.title = t("files.collection.add_aria");
      addBtn.textContent = "+";
      addBtn.addEventListener("click", function () {
        hideAlert();
        state.inlineMode = { type: "create" };
        renderChips();
      });
      chipsEl.appendChild(addBtn);
    }

    if (inputToFocus) {
      inputToFocus.focus();
      inputToFocus.select();
    }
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

      var colObj = getCollectionById(file.collection_id);
      var colName = formatCollectionName(colObj) || t("collection.default");
      var formattedDate = formatDate(file.created_at);

      if (file.status === "error") {
        var errSub = document.createElement("span");
        errSub.className = "file-sub err";
        errSub.textContent = formatItemError(file.error_message);
        main.appendChild(errSub);
      } else if (file.replace_status === "error") {
        var repErrSub = document.createElement("span");
        repErrSub.className = "file-sub err";
        repErrSub.textContent = t("files.item_error.replace_prefix", {
          reason: formatItemError(file.replace_error_message),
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
      sizeCell.textContent = formatSize(file.size_bytes);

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
      wireMenuTrigger(menuBtn, function () {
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

  /* Popup menu (Popover API + focusgroup + fallbacks) */
  function isMenuOpen() {
    if (!menuPopover) {
      return false;
    }
    if (SUPPORTS_NATIVE_POPOVER) {
      return menuPopover.matches(":popover-open");
    }
    return !menuPopover.hidden;
  }

  function closeMenu(restoreFocus) {
    var prevTrigger = state.activeMenuTrigger;
    if (!menuPopover || !isMenuOpen()) {
      return;
    }
    if (SUPPORTS_NATIVE_POPOVER) {
      try {
        menuPopover.hidePopover();
      } catch (_err) {
        // Ignore if already hidden
      }
    } else {
      menuPopover.hidden = true;
      if (prevTrigger) {
        prevTrigger.setAttribute("aria-expanded", "false");
      }
      state.activeMenuTrigger = null;
    }
    if (restoreFocus && prevTrigger && document.contains(prevTrigger)) {
      prevTrigger.focus();
    }
  }

  function positionMenuFallback(trigger) {
    if (!menuPopover || !trigger) {
      return;
    }
    var triggerRect = trigger.getBoundingClientRect();
    var menuRect = menuPopover.getBoundingClientRect();
    var pad = 8;
    var top = triggerRect.bottom + 6;
    if (top + menuRect.height > window.innerHeight - pad) {
      var aboveTop = triggerRect.top - menuRect.height - 6;
      top = aboveTop >= pad ? aboveTop : Math.max(pad, window.innerHeight - menuRect.height - pad);
    }
    var left = triggerRect.right - menuRect.width;
    if (left < pad) {
      left = triggerRect.left;
    }
    if (left + menuRect.width > window.innerWidth - pad) {
      left = Math.max(pad, window.innerWidth - menuRect.width - pad);
    }
    menuPopover.style.position = "fixed";
    menuPopover.style.inset = "auto";
    menuPopover.style.margin = "0";
    menuPopover.style.top = Math.round(top) + "px";
    menuPopover.style.left = Math.round(left) + "px";
  }

  function populateMenu(trigger, items) {
    if (!menuListEl) {
      return;
    }
    menuListEl.innerHTML = "";
    if (!SUPPORTS_FOCUSGROUP) {
      menuListEl.setAttribute("role", "menu");
    }
    if (trigger.id) {
      menuListEl.setAttribute("aria-labelledby", trigger.id);
    } else {
      menuListEl.removeAttribute("aria-labelledby");
      var triggerAria = trigger.getAttribute("aria-label");
      if (triggerAria) {
        menuListEl.setAttribute("aria-label", triggerAria);
      }
    }

    items.forEach(function (item) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = item.danger ? "action-menu-item danger" : "action-menu-item";
      btn.textContent = item.label;
      if (!SUPPORTS_FOCUSGROUP) {
        btn.setAttribute("role", "menuitem");
      }
      if (item.disabled) {
        btn.disabled = true;
      }
      if (item.actionId) {
        btn.setAttribute("data-menu-action", item.actionId);
      }
      btn.addEventListener("click", function () {
        if (btn.disabled) {
          return;
        }
        state.dialogReturnFocus = trigger;
        closeMenu(false);
        item.onSelect();
      });
      menuListEl.appendChild(btn);
    });
  }

  function openMenu(trigger, items, fromKeyboard) {
    if (!menuPopover || !menuListEl) {
      return;
    }
    if (isMenuOpen() && state.activeMenuTrigger === trigger) {
      closeMenu(fromKeyboard);
      return;
    }
    if (isMenuOpen()) {
      closeMenu(false);
    }

    populateMenu(trigger, items);
    state.activeMenuTrigger = trigger;
    state.enterMenuOnOpen = Boolean(fromKeyboard);

    if (SUPPORTS_NATIVE_POPOVER) {
      menuPopover.style.top = "";
      menuPopover.style.left = "";
      menuPopover.style.position = "";
      menuPopover.style.inset = "";
      menuPopover.style.margin = "";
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
      trigger.setAttribute("aria-expanded", "true");
      positionMenuFallback(trigger);
      if (fromKeyboard) {
        focusFirstMenuItem();
      }
    }
  }

  function getEnabledMenuItems() {
    if (!menuListEl) {
      return [];
    }
    return Array.prototype.slice.call(menuListEl.querySelectorAll("button:not(:disabled)"));
  }

  function focusFirstMenuItem() {
    var items = getEnabledMenuItems();
    if (items.length > 0) {
      items[0].focus({ preventScroll: true });
    }
  }

  function wireMenuTrigger(trigger, itemsFactory) {
    trigger.addEventListener("pointerdown", function () {
      state.lastPointerTrigger = trigger;
    });
    trigger.addEventListener("click", function (event) {
      event.stopPropagation();
      var fromKeyboard = state.lastPointerTrigger !== trigger;
      state.lastPointerTrigger = null;
      openMenu(trigger, itemsFactory(), fromKeyboard);
    });
    trigger.addEventListener("keydown", function (event) {
      if (event.key === "ArrowDown") {
        event.preventDefault();
        if (!isMenuOpen() || state.activeMenuTrigger !== trigger) {
          openMenu(trigger, itemsFactory(), true);
        } else {
          focusFirstMenuItem();
        }
      }
    });
  }

  if (menuPopover && SUPPORTS_NATIVE_POPOVER) {
    menuPopover.addEventListener("toggle", function (event) {
      var trigger = state.activeMenuTrigger;
      if (event.newState === "open") {
        if (trigger) {
          trigger.setAttribute("aria-expanded", "true");
          if (!USE_NATIVE_ANCHOR) {
            positionMenuFallback(trigger);
          }
        }
        if (state.enterMenuOnOpen) {
          state.enterMenuOnOpen = false;
          focusFirstMenuItem();
        }
      } else {
        if (trigger) {
          trigger.setAttribute("aria-expanded", "false");
        }
        state.activeMenuTrigger = null;
        state.enterMenuOnOpen = false;
      }
    });
  } else if (menuPopover) {
    menuPopover.hidden = true;
    document.addEventListener("click", function (event) {
      if (!isMenuOpen()) {
        return;
      }
      var target = event.target;
      if (
        target instanceof Node &&
        !menuPopover.contains(target) &&
        !(state.activeMenuTrigger && state.activeMenuTrigger.contains(target))
      ) {
        closeMenu(false);
      }
    });
  }

  if (menuListEl) {
    menuListEl.addEventListener("keydown", function (event) {
      if (event.key === "Escape") {
        event.preventDefault();
        closeMenu(true);
        return;
      }
      if (event.key === "Tab") {
        closeMenu(false);
        return;
      }
      if (
        !SUPPORTS_FOCUSGROUP &&
        (event.key === "ArrowDown" ||
          event.key === "ArrowUp" ||
          event.key === "Home" ||
          event.key === "End")
      ) {
        var items = getEnabledMenuItems();
        if (items.length === 0) {
          return;
        }
        var current = items.indexOf(document.activeElement);
        var next = 0;
        if (event.key === "Home") {
          next = 0;
        } else if (event.key === "End") {
          next = items.length - 1;
        } else if (event.key === "ArrowUp") {
          next = current <= 0 ? items.length - 1 : current - 1;
        } else {
          next = current < 0 || current >= items.length - 1 ? 0 : current + 1;
        }
        event.preventDefault();
        items[next].focus({ preventScroll: true });
      }
    });
  }

  document.addEventListener("focusin", function (event) {
    if (!isMenuOpen() || !menuPopover) {
      return;
    }
    var target = event.target;
    if (
      target instanceof Node &&
      !menuPopover.contains(target) &&
      !(state.activeMenuTrigger && state.activeMenuTrigger.contains(target))
    ) {
      closeMenu(false);
    }
  });

  function buildFileMenuItems(file) {
    var busy = file.status === "processing" || file.replace_status === "processing";
    return [
      {
        actionId: "replace",
        label: t("files.action.replace"),
        disabled: busy,
        onSelect: function () {
          startReplaceFile(file);
        },
      },
      {
        actionId: "move",
        label: t("files.action.move"),
        disabled: false,
        onSelect: function () {
          openMoveDialog(file);
        },
      },
      {
        actionId: "delete",
        label: t("files.action.delete"),
        danger: true,
        disabled: false,
        onSelect: function () {
          openConfirmDialog(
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

  function buildCollectionMenuItems(col) {
    return [
      {
        actionId: "rename-collection",
        label: t("files.collection.rename"),
        disabled: false,
        onSelect: function () {
          hideAlert();
          state.inlineMode = {
            type: "rename",
            collectionId: col.id,
            initialName: col.name,
          };
          renderChips();
        },
      },
      {
        actionId: "delete-collection",
        label: t("files.collection.delete"),
        danger: true,
        disabled: false,
        onSelect: function () {
          openConfirmDialog(
            t("files.dialog.delete_collection_title"),
            t("files.dialog.delete_collection_body", { name: col.name }),
            function () {
              return deleteCollection(col.id);
            }
          );
        },
      },
    ];
  }

  /* Native <dialog> helpers + closedby fallback */
  function attachClosedByFallback(dialog) {
    if (!dialog || "closedBy" in HTMLDialogElement.prototype) {
      return;
    }
    var pressedOutside = false;
    function isOutside(event) {
      var rect = dialog.getBoundingClientRect();
      return (
        event.clientX < rect.left ||
        event.clientX > rect.right ||
        event.clientY < rect.top ||
        event.clientY > rect.bottom
      );
    }
    dialog.addEventListener("pointerdown", function (event) {
      pressedOutside = isOutside(event);
    });
    dialog.addEventListener("pointerup", function (event) {
      if (pressedOutside && isOutside(event)) {
        dialog.close();
      }
      pressedOutside = false;
    });
  }

  attachClosedByFallback(confirmDialog);
  attachClosedByFallback(moveDialog);

  function openConfirmDialog(title, body, onConfirm) {
    if (!confirmDialog || !confirmTitleEl || !confirmBodyEl) {
      return;
    }
    confirmTitleEl.textContent = title;
    confirmBodyEl.textContent = body;
    state.pendingConfirmAction = onConfirm;
    confirmDialog.returnValue = "";
    confirmDialog.showModal();
  }

  if (confirmDialog) {
    confirmDialog.addEventListener("close", function () {
      var decision = confirmDialog.returnValue;
      confirmDialog.returnValue = "";
      var action = state.pendingConfirmAction;
      state.pendingConfirmAction = null;
      var returnTarget = state.dialogReturnFocus;
      state.dialogReturnFocus = null;
      if (decision === "confirm" && typeof action === "function") {
        action();
      } else if (returnTarget && document.contains(returnTarget)) {
        returnTarget.focus();
      }
    });
  }

  function openMoveDialog(file) {
    if (!moveDialog || !moveBodyEl || !moveListEl) {
      return;
    }
    moveBodyEl.textContent = t("files.dialog.move_body", { title: file.title });
    moveListEl.innerHTML = "";

    state.collections.forEach(function (col) {
      var btn = document.createElement("button");
      btn.type = "button";
      var isCurrent = col.id === file.collection_id;
      btn.className = isCurrent ? "dialog-choice-btn is-current" : "dialog-choice-btn";
      btn.setAttribute("data-target-collection-id", col.id);

      var nameSpan = document.createElement("span");
      nameSpan.textContent = formatCollectionName(col);

      var countSpan = document.createElement("span");
      countSpan.className = "dialog-choice-count";
      countSpan.textContent = String(col.file_count);

      btn.appendChild(nameSpan);
      btn.appendChild(countSpan);

      btn.addEventListener("click", function () {
        moveDialog.close();
        if (!isCurrent) {
          moveFileToCollection(file.id, col.id);
        }
      });

      moveListEl.appendChild(btn);
    });

    moveDialog.returnValue = "";
    moveDialog.showModal();
  }

  if (moveDialog) {
    moveDialog.addEventListener("close", function () {
      moveDialog.returnValue = "";
      var returnTarget = state.dialogReturnFocus;
      state.dialogReturnFocus = null;
      if (returnTarget && document.contains(returnTarget)) {
        returnTarget.focus();
      }
    });
  }

  /* API actions */
  async function apiJson(url, options) {
    var headers = Object.assign({}, options && options.headers ? options.headers : {});
    var method = (options && options.method ? options.method : "GET").toUpperCase();
    if (method !== "GET" && method !== "HEAD") {
      headers["X-CSRF-Token"] = getCookie("csrf_token");
    }
    var response = await fetch(
      url,
      Object.assign({}, options, {
        headers: headers,
      })
    );
    var data = null;
    if (response.status !== 204) {
      try {
        data = await response.json();
      } catch (_err) {
        data = null;
      }
    }
    return { ok: response.ok, status: response.status, data: data };
  }

  async function fetchCollections() {
    try {
      var res = await apiJson("/api/collections", { method: "GET" });
      if (!res.ok || !res.data) {
        return;
      }
      state.collections = Array.isArray(res.data.items) ? res.data.items : [];
      if (typeof res.data.limit === "number") {
        state.collectionsLimit = res.data.limit;
      }
      if (
        state.activeCollectionId &&
        !getCollectionById(state.activeCollectionId)
      ) {
        state.activeCollectionId = "";
      }
      renderChips();
      if (state.loaded) {
        renderFilesList();
      }
    } catch (_err) {
      showAlert(t("files.error.network"));
    }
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
          fetchCollections();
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

  function selectCollection(collectionId) {
    if (state.activeCollectionId === collectionId && !state.inlineMode) {
      return;
    }
    state.activeCollectionId = collectionId;
    state.inlineMode = null;
    hideAlert();
    renderChips();
    fetchFiles();
  }

  async function submitCreateCollection(rawName) {
    var trimmed = String(rawName || "").trim();
    if (!trimmed || trimmed.length > 40) {
      showAlert(t("collections.error.collection_name_invalid"));
      return;
    }
    hideAlert();
    try {
      var res = await apiJson("/api/collections", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: trimmed }),
      });
      if (!res.ok) {
        showAlert((res.data && res.data.detail) || t("files.error.network"));
        return;
      }
      state.inlineMode = null;
      await fetchCollections();
    } catch (_err) {
      showAlert(t("files.error.network"));
    }
  }

  async function submitRenameCollection(collectionId, rawName) {
    var trimmed = String(rawName || "").trim();
    if (!trimmed || trimmed.length > 40) {
      showAlert(t("collections.error.collection_name_invalid"));
      return;
    }
    hideAlert();
    try {
      var res = await apiJson("/api/collections/" + encodeURIComponent(collectionId), {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: trimmed }),
      });
      if (!res.ok) {
        showAlert((res.data && res.data.detail) || t("files.error.network"));
        return;
      }
      state.inlineMode = null;
      await fetchCollections();
      renderFilesList();
    } catch (_err) {
      showAlert(t("files.error.network"));
    }
  }

  async function deleteCollection(collectionId) {
    hideAlert();
    try {
      var res = await apiJson("/api/collections/" + encodeURIComponent(collectionId), {
        method: "DELETE",
      });
      if (!res.ok) {
        showAlert((res.data && res.data.detail) || t("files.error.network"));
        return;
      }
      if (state.activeCollectionId === collectionId) {
        state.activeCollectionId = "";
      }
      state.inlineMode = null;
      await Promise.all([fetchCollections(), fetchFiles()]);
    } catch (_err) {
      showAlert(t("files.error.network"));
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
      await Promise.all([fetchCollections(), fetchFiles()]);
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
      await Promise.all([fetchCollections(), fetchFiles()]);
    } catch (_err) {
      showAlert(t("files.error.network"));
    }
  }

  /* Client-side file validation + Upload / Replace */
  function validateClientFile(file) {
    var name = String(file.name || "");
    var parts = name.split(".");
    var ext = parts.length > 1 ? parts[parts.length - 1].toLowerCase() : "";
    if (!ALLOWED_EXTS[ext]) {
      return t("ingestion.error.unsupported_format");
    }
    if (file.size > MAX_FILE_SIZE_BYTES) {
      return t("ingestion.error.file_too_large");
    }
    if (file.size === 0) {
      return t("ingestion.error.no_text");
    }
    return null;
  }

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
      var clientError = validateClientFile(file);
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
    var clientError = validateClientFile(file);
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

  /* Event bindings */
  function triggerFilePicker() {
    hideAlert();
    if (uploadInput) {
      uploadInput.value = "";
      uploadInput.click();
    }
  }

  if (uploadBtn) {
    uploadBtn.addEventListener("click", triggerFilePicker);
  }
  if (emptyUploadBtn) {
    emptyUploadBtn.addEventListener("click", triggerFilePicker);
  }
  if (uploadInput) {
    uploadInput.addEventListener("change", function () {
      var selected = uploadInput.files;
      handleUploadFiles(selected).finally(function () {
        uploadInput.value = "";
      });
    });
  }
  if (replaceInput) {
    replaceInput.addEventListener("change", function () {
      var selected = replaceInput.files && replaceInput.files[0];
      handleReplaceSelected(selected).finally(function () {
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
  Promise.all([fetchCollections(), fetchFiles()]);
})();

import {
  collectionDisplayName,
  createDotsSvg,
  formatChatDate,
  formatFileWhen,
  formatSourcesCount,
} from "./utils.js";

export function createHomeRenderer(ctx) {
  var chipsEl = ctx.chipsEl;
  var recentListEl = ctx.recentListEl;
  var chatsCounterEl = ctx.chatsCounterEl;
  var noChatsEl = ctx.noChatsEl;
  var chatsListEl = ctx.chatsListEl;
  var uploadInput = ctx.uploadInput;
  var state = ctx.state;
  var locale = ctx.locale;
  var pluralRules = ctx.pluralRules;
  var i18n = ctx.i18n;
  var tr = ctx.tr;
  var selectCollection = ctx.selectCollection;
  var openChatMenu = ctx.openChatMenu;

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
      btn.textContent = collectionDisplayName(col, tr);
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
        sub.textContent = tr(openedKey, {
          when: formatFileWhen(item.last_opened_at, locale, tr),
        });
      } else {
        sub.textContent = tr("home.recent.uploaded", {
          when: formatFileWhen(item.created_at, locale, tr),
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
          formatSourcesCount(sourcesCount, pluralRules, i18n, tr) +
          " · " +
          formatChatDate(chat.updated_at, true, locale, tr);
      } else {
        subMobile.textContent = formatChatDate(chat.updated_at, false, locale, tr);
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
      dateEl.textContent = formatChatDate(chat.updated_at, false, locale, tr);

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

  return {
    renderChips: renderChips,
    renderRecentFiles: renderRecentFiles,
    renderChats: renderChats,
  };
}

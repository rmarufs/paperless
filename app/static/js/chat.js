(function () {
  "use strict";

  var MAX_CHARS = 2000;
  var COUNTER_THRESHOLD = 1600;
  var DESKTOP_SIDE_MIN_WIDTH = 1024;
  var SIDE_STORAGE_KEY = "paperless_side_chat";
  var SCROLL_STORAGE_PREFIX = "paperless_chat_scroll_";

  var NOT_FOUND_TEXTS = {
    "в ваших файлах этого нет": true,
    "в ваших файлах этого нет.": true,
    "this is not in your files": true,
    "this is not in your files.": true,
  };

  function getCookie(name) {
    var pattern = new RegExp("(?:^|;\\s*)" + name + "=([^;]*)");
    var match = document.cookie.match(pattern);
    return match ? decodeURIComponent(match[1]) : "";
  }

  function readJsonScript(id) {
    var el = document.getElementById(id);
    if (!el || !el.textContent) {
      return null;
    }
    try {
      return JSON.parse(el.textContent);
    } catch (_err) {
      return null;
    }
  }

  function getLang() {
    return (document.documentElement.getAttribute("lang") || "ru").toLowerCase();
  }

  function isRussianOne(count) {
    var abs = Math.abs(Number(count) || 0);
    return abs % 10 === 1 && abs % 100 !== 11;
  }

  function isEnglishOne(count) {
    return Math.abs(Number(count) || 0) === 1;
  }

  function readSideState() {
    try {
      var raw = window.sessionStorage.getItem(SIDE_STORAGE_KEY);
      if (!raw) {
        return { open: false, chatId: null };
      }
      var parsed = JSON.parse(raw);
      return {
        open: Boolean(parsed && parsed.open),
        chatId: parsed && typeof parsed.chatId === "string" ? parsed.chatId : null,
      };
    } catch (_err) {
      return { open: false, chatId: null };
    }
  }

  function writeSideState(open, chatId) {
    try {
      window.sessionStorage.setItem(
        SIDE_STORAGE_KEY,
        JSON.stringify({ open: Boolean(open), chatId: chatId || null })
      );
    } catch (_err) {
      // Ignore storage quota or private mode errors.
    }
  }

  function saveMobileScroll(chatId, scrollTop) {
    if (!chatId) {
      return;
    }
    try {
      window.sessionStorage.setItem(
        SCROLL_STORAGE_PREFIX + chatId,
        String(Math.max(0, Math.round(scrollTop || 0)))
      );
    } catch (_err) {
      // Ignore storage errors.
    }
  }

  function consumeMobileScroll(chatId) {
    if (!chatId) {
      return null;
    }
    try {
      var key = SCROLL_STORAGE_PREFIX + chatId;
      var raw = window.sessionStorage.getItem(key);
      if (raw === null) {
        return null;
      }
      window.sessionStorage.removeItem(key);
      var parsed = Number(raw);
      return Number.isFinite(parsed) ? parsed : null;
    } catch (_err) {
      return null;
    }
  }

  function splitCitationLabel(label) {
    var text = String(label || "").trim();
    var idx = text.indexOf(", ");
    if (idx <= 0) {
      return { fn: text, loc: "" };
    }
    var fn = text.slice(0, idx).trim();
    var rawLoc = text.slice(idx + 2).trim();
    var loc = rawLoc
      ? rawLoc.charAt(0).toUpperCase() + rawLoc.slice(1)
      : "";
    return { fn: fn, loc: loc };
  }

  function countDistinctFiles(citations) {
    if (!Array.isArray(citations) || citations.length === 0) {
      return 0;
    }
    var seen = Object.create(null);
    var count = 0;
    for (var i = 0; i < citations.length; i += 1) {
      var cit = citations[i];
      var key = cit && cit.file_id ? "f:" + cit.file_id : "u:" + (cit ? cit.position : i);
      if (!seen[key]) {
        seen[key] = true;
        count += 1;
      }
    }
    return count;
  }

  function getActiveViewerTarget() {
    var path = window.location.pathname || "";
    var match = path.match(/^\/files\/([^/]+)$/);
    if (!match) {
      return { fileId: null, chunks: Object.create(null) };
    }
    var chunks = Object.create(null);
    var params = new URLSearchParams(window.location.search || "");
    params.getAll("chunk").forEach(function (cid) {
      if (cid) {
        chunks[cid] = true;
      }
    });
    return { fileId: decodeURIComponent(match[1]), chunks: chunks };
  }

  function getChatIdFromPath() {
    var path = window.location.pathname || "";
    var match = path.match(/^\/chat\/([^/]+)$/);
    return match ? decodeURIComponent(match[1]) : null;
  }

  function isNotInFilesMessage(content, citations) {
    if (Array.isArray(citations) && citations.length > 0) {
      return false;
    }
    var normalized = String(content || "").trim().toLowerCase();
    return Boolean(NOT_FOUND_TEXTS[normalized]);
  }

  function createChatWidget(rootEl, options) {
    var mode = options.mode; // "full" | "panel"
    var i18n = options.i18n || {};
    var lang = getLang();
    var supportsFieldSizing =
      typeof CSS !== "undefined" &&
      typeof CSS.supports === "function" &&
      CSS.supports("field-sizing", "content");

    var titleWrapEl = rootEl.querySelector("[data-chat-title-wrap]");
    var titleTriggerEl = rootEl.querySelector("[data-chat-title-trigger]");
    var titleInputEl = rootEl.querySelector("[data-chat-title-input]");
    var titleEl = rootEl.querySelector("[data-chat-title]");
    var titleRenameErrEl = rootEl.querySelector("[data-chat-rename-error]");
    var subtitleEl = rootEl.querySelector("[data-chat-subtitle]");
    var emptyEl = rootEl.querySelector("[data-chat-empty]");
    var msgsEl = rootEl.querySelector("[data-chat-msgs]");
    var formEl = rootEl.querySelector("[data-chat-form]");
    var inputEl = rootEl.querySelector("[data-chat-input]");
    var wrapEl = inputEl ? inputEl.parentElement : null;
    var counterEl = rootEl.querySelector("[data-chat-counter]");
    var sendBtn = rootEl.querySelector("[data-chat-send]");
    var quotaEl = rootEl.querySelector("[data-chat-quota]");

    var state = {
      chatId: options.chatId || null,
      title: options.title || null,
      updatedAt: options.updatedAt || null,
      readyFilesCount:
        typeof options.readyFilesCount === "number" ? options.readyFilesCount : null,
      backUrl: options.backUrl || "/",
      hasMessages: false,
      isStreaming: false,
      abortController: null,
      autoScroll: true,
      lastFailedTurn: null,
      isRenamingTitle: false,
      isSavingTitle: false,
      hasLocalRename: false,
      ignoreTitleBlur: false,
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

    function formatSubtitleDate(isoString) {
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
      var locale = lang === "en" ? "en-US" : "ru-RU";

      if (startTarget.getTime() === startToday.getTime()) {
        var timeStr = date.toLocaleTimeString(locale, {
          hour: "2-digit",
          minute: "2-digit",
          hour12: false,
        });
        return tr("chat.date.today", { time: timeStr });
      }
      if (startTarget.getTime() === startYesterday.getTime()) {
        return tr("chat.date.yesterday");
      }
      return date.toLocaleDateString(locale, {
        day: "numeric",
        month: "short",
      });
    }

    function formatFilesSubtitle() {
      if (typeof state.readyFilesCount === "number") {
        var one = lang === "en"
          ? isEnglishOne(state.readyFilesCount)
          : isRussianOne(state.readyFilesCount);
        return tr(one ? "chat.subtitle.files_one" : "chat.subtitle.files_many", {
          count: state.readyFilesCount,
        });
      }
      return tr("chat.subtitle.files_generic");
    }

    function formatSearchedFiles(count) {
      var one = lang === "en" ? isEnglishOne(count) : isRussianOne(count);
      return tr(one ? "chat.status.searched_one" : "chat.status.searched_many", {
        count: count,
      });
    }

    function updateHeader() {
      if (titleEl) {
        titleEl.textContent = state.title || tr("chat.new_title");
      }
      if (titleWrapEl) {
        titleWrapEl.setAttribute("data-can-rename", state.chatId ? "true" : "false");
      }
      if (titleTriggerEl) {
        titleTriggerEl.tabIndex = state.chatId ? 0 : -1;
      }
      if (subtitleEl) {
        if (state.chatId && state.updatedAt) {
          subtitleEl.textContent = formatSubtitleDate(state.updatedAt);
        } else if (state.chatId) {
          subtitleEl.textContent = formatSubtitleDate(new Date().toISOString());
        } else {
          subtitleEl.textContent = formatFilesSubtitle();
        }
      }
      if (mode === "full") {
        var pageTitle = state.title || tr("chat.new_title");
        document.title = pageTitle + " — Paperless";
      }
    }

    function clearRenameError() {
      if (titleRenameErrEl) {
        titleRenameErrEl.textContent = "";
        titleRenameErrEl.hidden = true;
      }
    }

    function showRenameError(message) {
      if (titleRenameErrEl) {
        titleRenameErrEl.textContent = message || tr("chat.error.network");
        titleRenameErrEl.hidden = false;
      }
    }

    function closeInlineRename() {
      state.isRenamingTitle = false;
      state.isSavingTitle = false;
      if (titleInputEl) {
        titleInputEl.disabled = false;
        titleInputEl.hidden = true;
      }
      if (titleTriggerEl) {
        titleTriggerEl.hidden = false;
      }
    }

    function startInlineRename() {
      if (
        !state.chatId ||
        !titleTriggerEl ||
        !titleInputEl ||
        state.isRenamingTitle ||
        state.isSavingTitle
      ) {
        return;
      }
      clearRenameError();
      state.isRenamingTitle = true;
      state.ignoreTitleBlur = false;
      titleInputEl.disabled = false;
      titleInputEl.value = state.title || "";
      titleTriggerEl.hidden = true;
      titleInputEl.hidden = false;
      titleInputEl.focus();
      titleInputEl.select();
    }

    function cancelInlineRename() {
      if (state.isSavingTitle) {
        return;
      }
      state.ignoreTitleBlur = true;
      closeInlineRename();
      updateHeader();
    }

    function commitInlineRename() {
      if (
        !state.isRenamingTitle ||
        state.isSavingTitle ||
        !titleInputEl ||
        !state.chatId
      ) {
        return;
      }
      var targetChatId = state.chatId;
      var oldTitle = state.title || "";
      var trimmed = titleInputEl.value.trim();

      if (!trimmed || trimmed === oldTitle) {
        closeInlineRename();
        updateHeader();
        return;
      }

      if (trimmed.length > 60) {
        closeInlineRename();
        updateHeader();
        showRenameError(tr("chat.error.title_invalid"));
        return;
      }

      clearRenameError();
      state.isSavingTitle = true;
      state.ignoreTitleBlur = true;
      titleInputEl.disabled = true;

      var csrf = getCookie("csrf_token");
      fetch("/api/chats/" + encodeURIComponent(targetChatId), {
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
                var apiErr = new Error(
                  (body && body.detail) || tr("chat.error.unavailable")
                );
                apiErr.isApiError = true;
                throw apiErr;
              });
          }
          return resp.json();
        })
        .then(function (updated) {
          if (state.chatId !== targetChatId) {
            return;
          }
          var finalTitle = (updated && updated.title) || trimmed;
          state.title = finalTitle;
          state.hasLocalRename = true;
          closeInlineRename();
          updateHeader();
          window.dispatchEvent(
            new CustomEvent("paperless:chat-renamed", {
              detail: { chatId: targetChatId, title: finalTitle },
            })
          );
        })
        .catch(function (err) {
          if (state.chatId !== targetChatId) {
            return;
          }
          state.title = oldTitle;
          closeInlineRename();
          updateHeader();
          showRenameError(
            err && err.isApiError && err.message
              ? err.message
              : tr("chat.error.network")
          );
        });
    }

    function updatePlaceholder() {
      if (!inputEl) {
        return;
      }
      inputEl.placeholder = state.hasMessages
        ? tr("chat.input.placeholder_more")
        : tr("chat.input.placeholder");
    }

    function syncTextareaMirror() {
      if (!supportsFieldSizing && wrapEl && inputEl) {
        wrapEl.setAttribute("data-replicated-value", inputEl.value);
      }
    }

    function updateInputControls() {
      if (!inputEl || !sendBtn) {
        return;
      }
      syncTextareaMirror();
      var len = inputEl.value.length;
      var trimmedLen = inputEl.value.trim().length;

      if (counterEl) {
        if (len >= COUNTER_THRESHOLD) {
          counterEl.hidden = false;
          counterEl.textContent = tr("chat.counter", { used: len, limit: MAX_CHARS });
          counterEl.classList.toggle("is-over", len > MAX_CHARS);
        } else {
          counterEl.hidden = true;
          counterEl.classList.remove("is-over");
        }
      }

      if (state.isStreaming) {
        sendBtn.disabled = false;
        sendBtn.setAttribute("data-state", "stop");
        sendBtn.classList.remove("off");
        sendBtn.setAttribute("aria-label", tr("chat.btn.stop_aria"));
        sendBtn.setAttribute("title", tr("chat.btn.stop_aria"));
        return;
      }

      var canSend = trimmedLen > 0 && len <= MAX_CHARS;
      sendBtn.setAttribute("data-state", "send");
      sendBtn.disabled = !canSend;
      sendBtn.classList.toggle("off", !canSend);
      sendBtn.setAttribute("aria-label", tr("chat.btn.send_aria"));
      sendBtn.setAttribute("title", tr("chat.btn.send_aria"));
    }

    function setMessagesVisible(visible) {
      if (emptyEl) {
        emptyEl.hidden = visible;
      }
      if (msgsEl) {
        msgsEl.hidden = !visible;
      }
    }

    function scrollToBottom(force) {
      if (!msgsEl) {
        return;
      }
      if (force || state.autoScroll) {
        msgsEl.scrollTop = msgsEl.scrollHeight;
      }
    }

    function buildSourceUrl(cit) {
      var params = new URLSearchParams();
      if (cit.chunk_id) {
        params.set("chunk", cit.chunk_id);
      }
      params.set("from", "chat");
      if (state.chatId) {
        params.set("chat", state.chatId);
      }
      return "/files/" + encodeURIComponent(cit.file_id) + "?" + params.toString();
    }

    function highlightActiveSourceCards() {
      if (!msgsEl) {
        return;
      }
      var target = getActiveViewerTarget();
      var cards = msgsEl.querySelectorAll(".src[data-file-id][data-chunk-id]");
      for (var i = 0; i < cards.length; i += 1) {
        var card = cards[i];
        var isMatch =
          Boolean(target.fileId) &&
          card.getAttribute("data-file-id") === target.fileId &&
          Boolean(target.chunks[card.getAttribute("data-chunk-id")]);
        card.classList.toggle("on", isMatch);
      }
    }

    function openCitation(cit, clickedCard) {
      if (!cit || cit.unavailable || !cit.file_id || !cit.chunk_id) {
        return;
      }
      var targetUrl = buildSourceUrl(cit);
      var isDesktopSide = window.innerWidth >= DESKTOP_SIDE_MIN_WIDTH;

      if (mode === "full") {
        if (isDesktopSide) {
          writeSideState(true, state.chatId);
        } else if (msgsEl && state.chatId) {
          saveMobileScroll(state.chatId, msgsEl.scrollTop);
        }
        window.location.href = targetUrl;
        return;
      }

      // Panel mode: keep panel open and switch document.
      writeSideState(true, state.chatId);
      if (msgsEl) {
        msgsEl.querySelectorAll(".src.on").forEach(function (el) {
          el.classList.remove("on");
        });
      }
      if (clickedCard) {
        clickedCard.classList.add("on");
      }

      var active = getActiveViewerTarget();
      if (active.fileId === cit.file_id && active.chunks[cit.chunk_id]) {
        var mark = document.querySelector("mark.hl");
        if (mark) {
          mark.scrollIntoView({ behavior: "smooth", block: "center" });
        }
        return;
      }
      window.location.href = targetUrl;
    }

    function createPendingElement(text) {
      var pendingEl = document.createElement("div");
      pendingEl.className = "chat-pending";
      pendingEl.setAttribute("role", "status");
      pendingEl.setAttribute("aria-live", "polite");

      var dotsEl = document.createElement("span");
      dotsEl.className = "chat-pending-dots";
      dotsEl.setAttribute("aria-hidden", "true");
      for (var i = 0; i < 3; i += 1) {
        dotsEl.appendChild(document.createElement("span"));
      }

      var labelEl = document.createElement("span");
      labelEl.className = "chat-pending-text";
      labelEl.textContent = text;

      pendingEl.appendChild(dotsEl);
      pendingEl.appendChild(labelEl);
      return {
        el: pendingEl,
        textEl: labelEl,
      };
    }

    function createStatusElement(text, isSearching) {
      var statusEl = document.createElement("div");
      statusEl.className = "chat-status" + (isSearching ? " is-searching" : "");
      var dot = document.createElement("span");
      dot.className = "dot";
      dot.setAttribute("aria-hidden", "true");
      var label = document.createElement("span");
      label.textContent = text;
      statusEl.appendChild(dot);
      statusEl.appendChild(label);
      return statusEl;
    }

    function buildSourcesContainer(citations) {
      var listEl = document.createElement("div");
      listEl.className = "srcs";
      var active = getActiveViewerTarget();

      for (var i = 0; i < citations.length; i += 1) {
        var cit = citations[i];
        var parts = splitCitationLabel(cit.label);
        var isUnavailable = Boolean(cit.unavailable || !cit.file_id || !cit.chunk_id);
        var cardEl = document.createElement(isUnavailable ? "div" : "button");
        if (!isUnavailable) {
          cardEl.type = "button";
        }
        cardEl.className = "src" + (isUnavailable ? " is-unavailable" : "");
        cardEl.setAttribute("data-citation-pos", String(cit.position));

        if (!isUnavailable) {
          cardEl.setAttribute("data-file-id", cit.file_id);
          cardEl.setAttribute("data-chunk-id", cit.chunk_id);
          if (active.fileId === cit.file_id && active.chunks[cit.chunk_id]) {
            cardEl.classList.add("on");
          }
          (function (citationObj, btnEl) {
            btnEl.addEventListener("click", function () {
              openCitation(citationObj, btnEl);
            });
          })(cit, cardEl);
        } else {
          cardEl.setAttribute("aria-disabled", "true");
        }

        var numEl = document.createElement("span");
        numEl.className = "n";
        numEl.textContent = String(cit.position);

        var txEl = document.createElement("span");
        txEl.className = "tx";

        var fnEl = document.createElement("span");
        fnEl.className = "fn";
        fnEl.textContent = parts.fn || cit.label;

        var locEl = document.createElement("span");
        locEl.className = "loc";
        locEl.textContent = isUnavailable
          ? tr("chat.citation.unavailable")
          : parts.loc;

        txEl.appendChild(fnEl);
        if (locEl.textContent) {
          txEl.appendChild(locEl);
        }
        cardEl.appendChild(numEl);
        cardEl.appendChild(txEl);
        listEl.appendChild(cardEl);
      }

      return listEl;
    }

    function wireInlineCitations(containerEl, citations, srcsEl) {
      var byPos = Object.create(null);
      for (var i = 0; i < citations.length; i += 1) {
        byPos[String(citations[i].position)] = citations[i];
      }
      containerEl.querySelectorAll("button.ref[data-citation-pos]").forEach(function (btn) {
        var pos = btn.getAttribute("data-citation-pos");
        var cit = byPos[pos];
        if (!cit || cit.unavailable || !cit.file_id || !cit.chunk_id) {
          btn.disabled = true;
          btn.classList.add("is-unavailable");
          return;
        }
        btn.addEventListener("click", function () {
          var card = srcsEl
            ? srcsEl.querySelector('.src[data-citation-pos="' + pos + '"]')
            : null;
          openCitation(cit, card);
        });
      });
    }

    function appendUserBubble(text) {
      var qEl = document.createElement("div");
      qEl.className = "q";
      qEl.textContent = text;
      msgsEl.appendChild(qEl);
      return qEl;
    }

    function renderCompletedAssistantTurn(turnEl, payload, animateSources) {
      turnEl.textContent = "";
      var citations = Array.isArray(payload.citations) ? payload.citations : [];
      var content = String(payload.content || "");
      var safeHtml = String(payload.html || "");

      if (isNotInFilesMessage(content, citations)) {
        var noneEl = document.createElement("div");
        noneEl.className = "none";
        noneEl.textContent = content;
        turnEl.appendChild(noneEl);
        return;
      }

      var fileCount = countDistinctFiles(citations);
      if (fileCount > 0) {
        turnEl.appendChild(createStatusElement(formatSearchedFiles(fileCount), false));
      }

      var answerEl = document.createElement("div");
      answerEl.className = "a";

      var contentEl = document.createElement("div");
      contentEl.className = "a-content";
      if (safeHtml) {
        contentEl.innerHTML = safeHtml;
      } else {
        contentEl.textContent = content;
      }
      answerEl.appendChild(contentEl);

      var srcsEl = null;
      if (citations.length > 0) {
        srcsEl = buildSourcesContainer(citations);
        if (animateSources) {
          srcsEl.classList.add("is-entering");
        }
        answerEl.appendChild(srcsEl);
        wireInlineCitations(contentEl, citations, srcsEl);
      }

      turnEl.appendChild(answerEl);
    }

    function renderErrorBlock(turnEl, userBubbleEl, questionText, messageText, canRetry) {
      turnEl.textContent = "";
      var errEl = document.createElement("div");
      errEl.className = "chat-err";
      errEl.setAttribute("role", "alert");

      var pEl = document.createElement("p");
      pEl.className = "chat-err-text";
      pEl.textContent = messageText;
      errEl.appendChild(pEl);

      if (canRetry) {
        var retryBtn = document.createElement("button");
        retryBtn.type = "button";
        retryBtn.className = "btn-retry";
        retryBtn.textContent = tr("chat.btn.retry");
        retryBtn.addEventListener("click", function () {
          if (state.isStreaming) {
            return;
          }
          clearFailedTurn();
          sendQuestion(questionText);
        });
        errEl.appendChild(retryBtn);
      }

      turnEl.appendChild(errEl);
      state.lastFailedTurn = {
        userBubbleEl: userBubbleEl,
        turnEl: turnEl,
        text: questionText,
      };

      if (inputEl) {
        inputEl.value = questionText;
        updateInputControls();
        inputEl.focus();
      }
      scrollToBottom(false);
    }

    function clearFailedTurn() {
      if (!state.lastFailedTurn) {
        return;
      }
      if (state.lastFailedTurn.turnEl && state.lastFailedTurn.turnEl.parentNode) {
        state.lastFailedTurn.turnEl.parentNode.removeChild(state.lastFailedTurn.turnEl);
      }
      if (state.lastFailedTurn.userBubbleEl && state.lastFailedTurn.userBubbleEl.parentNode) {
        state.lastFailedTurn.userBubbleEl.parentNode.removeChild(
          state.lastFailedTurn.userBubbleEl
        );
      }
      state.lastFailedTurn = null;
    }

    function fetchQuota() {
      if (!quotaEl) {
        return Promise.resolve();
      }
      return fetch("/api/chats/quota", {
        headers: { Accept: "application/json" },
      })
        .then(function (resp) {
          if (!resp.ok) {
            return null;
          }
          return resp.json();
        })
        .then(function (data) {
          if (!data || typeof data.limit !== "number") {
            return;
          }
          var remaining = Math.max(0, data.limit - (data.used || 0));
          quotaEl.textContent = tr("chat.quota.line", {
            remaining: remaining,
            limit: data.limit,
          });
        })
        .catch(function () {
          // Leave quota line quiet on transient error.
        });
    }

    function loadSavedChat(chatId) {
      if (!chatId) {
        resetToNewChat(false);
        return Promise.resolve();
      }
      return fetch("/api/chats/" + encodeURIComponent(chatId), {
        headers: { Accept: "application/json" },
      })
        .then(function (resp) {
          if (!resp.ok) {
            if (mode === "panel") {
              writeSideState(true, null);
              resetToNewChat(false);
            }
            return null;
          }
          return resp.json();
        })
        .then(function (data) {
          if (!data) {
            return;
          }
          var isSameChat = state.chatId === data.id;
          state.chatId = data.id;
          if (!isSameChat) {
            state.hasLocalRename = false;
            clearRenameError();
          }
          if (!state.isRenamingTitle && !state.isSavingTitle && !(isSameChat && state.hasLocalRename)) {
            state.title = data.title;
          }
          state.updatedAt = data.updated_at;
          state.hasMessages = Array.isArray(data.messages) && data.messages.length > 0;
          state.lastFailedTurn = null;

          if (msgsEl) {
            msgsEl.textContent = "";
            for (var i = 0; i < data.messages.length; i += 1) {
              var msg = data.messages[i];
              if (msg.role === "user") {
                appendUserBubble(msg.content);
              } else {
                var turnEl = document.createElement("div");
                turnEl.className = "chat-turn";
                renderCompletedAssistantTurn(turnEl, msg);
                msgsEl.appendChild(turnEl);
              }
            }
          }

          setMessagesVisible(state.hasMessages);
          if (!state.isRenamingTitle && !state.isSavingTitle) {
            updateHeader();
          }
          updatePlaceholder();
          highlightActiveSourceCards();

          var restoredScroll = mode === "full" ? consumeMobileScroll(state.chatId) : null;
          if (msgsEl && restoredScroll !== null) {
            msgsEl.scrollTop = restoredScroll;
          } else {
            scrollToBottom(true);
          }
        })
        .catch(function () {
          // Keep current view if fetch fails.
        });
    }

    function stopActiveStream() {
      if (typeof state.stopTypewriter === "function") {
        state.stopTypewriter();
      }
      if (state.abortController) {
        state.abortController.abort();
      }
    }

    function resetToNewChat(shouldFocus) {
      if (state.isStreaming) {
        stopActiveStream();
      }
      closeInlineRename();
      clearRenameError();
      state.chatId = null;
      state.title = null;
      state.hasLocalRename = false;
      state.updatedAt = null;
      state.hasMessages = false;
      state.lastFailedTurn = null;
      state.autoScroll = true;

      if (msgsEl) {
        msgsEl.textContent = "";
      }
      setMessagesVisible(false);
      updateHeader();
      updatePlaceholder();

      if (mode === "full") {
        if (window.location.pathname !== "/chat") {
          window.history.replaceState(null, "", "/chat");
        }
      } else {
        writeSideState(true, null);
      }

      if (shouldFocus && inputEl) {
        inputEl.focus();
      }
    }

    function parseSseChunk(buffer, onEvent) {
      var normalized = buffer.replace(/\r\n/g, "\n");
      var parts = normalized.split("\n\n");
      var remainder = parts.pop();

      for (var i = 0; i < parts.length; i += 1) {
        var block = parts[i].trim();
        if (!block) {
          continue;
        }
        var eventName = "message";
        var dataLines = [];
        var lines = block.split("\n");
        for (var j = 0; j < lines.length; j += 1) {
          var line = lines[j];
          if (!line || line.charAt(0) === ":") {
            continue;
          }
          if (line.indexOf("event:") === 0) {
            eventName = line.slice(6).trim();
          } else if (line.indexOf("data:") === 0) {
            dataLines.push(line.slice(5).trimStart());
          }
        }
        if (dataLines.length > 0) {
          var rawData = dataLines.join("\n");
          try {
            onEvent(eventName, JSON.parse(rawData));
          } catch (_err) {
            // Ignore malformed JSON frame.
          }
        }
      }
      return remainder;
    }

    function prefersReducedMotion() {
      return Boolean(
        window.matchMedia &&
          window.matchMedia("(prefers-reduced-motion: reduce)").matches
      );
    }

    function sendQuestion(rawText) {
      var text = String(rawText || "").trim();
      if (!text || text.length > MAX_CHARS || state.isStreaming) {
        return;
      }

      var BASE_TYPEWRITER_CPS = 60;
      var MAX_TYPEWRITER_LAG_SEC = 1.5;
      var reducedMotion = prefersReducedMotion();

      clearFailedTurn();
      setMessagesVisible(true);
      state.autoScroll = true;
      state.isStreaming = true;
      var abortController = new AbortController();
      state.abortController = abortController;

      if (inputEl) {
        inputEl.value = "";
      }
      updateInputControls();

      var userBubbleEl = appendUserBubble(text);
      var turnEl = document.createElement("div");
      turnEl.className = "chat-turn";

      var pending = createPendingElement(tr("chat.status.thinking"));
      var pendingHideTimer = null;
      var hasReceivedDelta = false;
      turnEl.appendChild(pending.el);

      var answerEl = document.createElement("div");
      answerEl.className = "a";
      answerEl.hidden = true;
      var streamContentEl = document.createElement("div");
      streamContentEl.className = "a-content is-streaming";
      var streamTextEl = document.createElement("span");
      streamTextEl.className = "stream-text";
      streamContentEl.appendChild(streamTextEl);
      var cursorEl = null;
      if (!reducedMotion) {
        cursorEl = document.createElement("span");
        cursorEl.className = "stream-cursor";
        cursorEl.setAttribute("aria-hidden", "true");
        streamContentEl.appendChild(cursorEl);
      }
      answerEl.appendChild(streamContentEl);
      turnEl.appendChild(answerEl);
      msgsEl.appendChild(turnEl);
      scrollToBottom(true);

      var queuedText = "";
      var displayedCount = 0;
      var carry = 0;
      var rafId = null;
      var lastFrameTs = 0;
      var donePayload = null;
      var finished = false;
      var finalized = false;
      var stopped = false;
      var hadError = false;
      var createdChatId = state.chatId;

      function dismissPending(immediate) {
        if (pendingHideTimer !== null) {
          window.clearTimeout(pendingHideTimer);
          pendingHideTimer = null;
        }
        if (!pending.el || !pending.el.parentNode) {
          return;
        }
        if (immediate || reducedMotion) {
          pending.el.parentNode.removeChild(pending.el);
          return;
        }
        pending.el.classList.add("is-hiding");
        pendingHideTimer = window.setTimeout(function () {
          pendingHideTimer = null;
          if (pending.el && pending.el.parentNode) {
            pending.el.parentNode.removeChild(pending.el);
          }
        }, 170);
      }

      function clearCursorAndRaf() {
        dismissPending(true);
        if (rafId !== null) {
          window.cancelAnimationFrame(rafId);
          rafId = null;
        }
        if (cursorEl && cursorEl.parentNode) {
          cursorEl.parentNode.removeChild(cursorEl);
        }
      }

      function finishStreamState() {
        state.isStreaming = false;
        state.abortController = null;
        state.stopTypewriter = null;
        updateInputControls();
      }

      function finalizeCompletedTurn(payload) {
        if (finalized || stopped) {
          return;
        }
        finalized = true;
        clearCursorAndRaf();

        state.chatId = payload.chat_id || createdChatId;
        state.hasMessages = true;
        state.updatedAt = new Date().toISOString();

        renderCompletedAssistantTurn(turnEl, payload, !reducedMotion);
        updateHeader();
        updatePlaceholder();

        if (mode === "full" && state.chatId) {
          var nextPath = "/chat/" + encodeURIComponent(state.chatId);
          if (window.location.pathname !== nextPath) {
            window.history.replaceState(null, "", nextPath);
          }
        } else if (mode === "panel") {
          writeSideState(true, state.chatId);
        }

        scrollToBottom(false);
        fetchQuota();
        finishStreamState();
      }

      function stepTypewriter(ts) {
        rafId = null;
        if (stopped || finalized) {
          return;
        }
        if (lastFrameTs === 0) {
          lastFrameTs = ts;
        }
        var dt = Math.min(0.05, Math.max(0.004, (ts - lastFrameTs) / 1000));
        lastFrameTs = ts;

        var backlog = queuedText.length - displayedCount;
        if (backlog > 0) {
          var rate = Math.max(BASE_TYPEWRITER_CPS, backlog / MAX_TYPEWRITER_LAG_SEC);
          carry += rate * dt;
          var take = Math.min(backlog, Math.floor(carry));
          if (take > 0) {
            carry -= take;
            var nextCount = displayedCount + take;
            var lastCode = queuedText.charCodeAt(nextCount - 1);
            if (lastCode >= 0xd800 && lastCode <= 0xdbff && nextCount < queuedText.length) {
              nextCount += 1;
            }
            displayedCount = nextCount;
            streamTextEl.textContent = queuedText.slice(0, displayedCount);
            scrollToBottom(false);
          }
        }

        if (displayedCount < queuedText.length) {
          rafId = window.requestAnimationFrame(stepTypewriter);
        } else if (donePayload !== null) {
          finalizeCompletedTurn(donePayload);
        }
      }

      function scheduleTypewriter() {
        if (stopped || finalized || rafId !== null) {
          return;
        }
        lastFrameTs = 0;
        rafId = window.requestAnimationFrame(stepTypewriter);
      }

      state.stopTypewriter = function () {
        stopped = true;
        clearCursorAndRaf();
        if (finished && !finalized) {
          finalized = true;
          streamContentEl.classList.remove("is-streaming");
          finishStreamState();
        }
      };

      var csrf = getCookie("csrf_token");
      fetch("/api/chats/messages", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "text/event-stream",
          "X-CSRF-Token": csrf,
        },
        body: JSON.stringify({
          chat_id: state.chatId,
          text: text,
        }),
        signal: abortController.signal,
      })
        .then(function (resp) {
          if (!resp.ok) {
            return resp
              .json()
              .catch(function () {
                return {};
              })
              .then(function (body) {
                var code = body && body.code ? body.code : "";
                var detail =
                  (body && body.detail) ||
                  (resp.status === 429
                    ? tr("chat.error.daily_limit_exceeded")
                    : resp.status === 409
                    ? tr("chat.error.chat_in_progress")
                    : tr("chat.error.unavailable"));
                var canRetry = resp.status !== 429 && code !== "daily_limit_exceeded";
                hadError = true;
                clearCursorAndRaf();
                renderErrorBlock(turnEl, userBubbleEl, text, detail, canRetry);
                return null;
              });
          }

          if (!resp.body || !resp.body.getReader) {
            hadError = true;
            clearCursorAndRaf();
            renderErrorBlock(
              turnEl,
              userBubbleEl,
              text,
              tr("chat.error.stream_interrupted"),
              true
            );
            return null;
          }

          var reader = resp.body.getReader();
          var decoder = new TextDecoder("utf-8");
          var buffer = "";

          function handleEvent(eventName, payload) {
            if (stopped) {
              return;
            }
            if (eventName === "chat" && payload) {
              createdChatId = payload.chat_id || createdChatId;
              if (!state.title && payload.title) {
                state.title = payload.title;
              }
              state.updatedAt = new Date().toISOString();
              updateHeader();
            } else if (eventName === "status" && payload) {
              var statusText =
                payload.text ||
                tr("chat.status.searching", {
                  query: payload.query || "",
                });
              if (pending.el && pending.el.parentNode && !hasReceivedDelta) {
                pending.textEl.textContent = statusText;
              }
              scrollToBottom(false);
            } else if (eventName === "delta" && payload && typeof payload.text === "string") {
              if (!hasReceivedDelta) {
                hasReceivedDelta = true;
                dismissPending(false);
                answerEl.hidden = false;
              }
              queuedText += payload.text;
              if (reducedMotion) {
                displayedCount = queuedText.length;
                streamTextEl.textContent = queuedText;
                scrollToBottom(false);
              } else {
                scheduleTypewriter();
              }
            } else if (eventName === "done" && payload) {
              finished = true;
              donePayload = payload;
              if (payload.chat_id) {
                state.chatId = payload.chat_id;
                if (mode === "panel") {
                  writeSideState(true, state.chatId);
                }
              }
              if (reducedMotion || displayedCount >= queuedText.length) {
                finalizeCompletedTurn(payload);
              } else {
                scheduleTypewriter();
              }
            } else if (eventName === "error" && payload) {
              hadError = true;
              clearCursorAndRaf();
              var errCode = payload.code || "";
              var errDetail = payload.detail || tr("chat.error.unavailable");
              var allowRetry = errCode !== "daily_limit_exceeded";
              renderErrorBlock(turnEl, userBubbleEl, text, errDetail, allowRetry);
            }
          }

          function pump() {
            return reader.read().then(function (chunk) {
              if (chunk.done) {
                buffer += decoder.decode();
                if (buffer.trim()) {
                  parseSseChunk(buffer + "\n\n", handleEvent);
                }
                if (!finished && !hadError && !stopped) {
                  hadError = true;
                  clearCursorAndRaf();
                  renderErrorBlock(
                    turnEl,
                    userBubbleEl,
                    text,
                    tr("chat.error.stream_interrupted"),
                    true
                  );
                }
                return;
              }
              buffer += decoder.decode(chunk.value, { stream: true });
              buffer = parseSseChunk(buffer, handleEvent);
              return pump();
            });
          }

          return pump();
        })
        .catch(function (err) {
          clearCursorAndRaf();
          if (err && err.name === "AbortError") {
            if (!finished) {
              if (turnEl.parentNode) {
                turnEl.parentNode.removeChild(turnEl);
              }
              if (userBubbleEl.parentNode) {
                userBubbleEl.parentNode.removeChild(userBubbleEl);
              }
              if (!state.hasMessages) {
                state.title = null;
                state.updatedAt = null;
                setMessagesVisible(false);
                updateHeader();
              }
            }
            return;
          }
          hadError = true;
          renderErrorBlock(turnEl, userBubbleEl, text, tr("chat.error.network"), true);
        })
        .finally(function () {
          if (hadError || stopped || finalized || !finished) {
            clearCursorAndRaf();
            finishStreamState();
          }
        });
    }

    // Event wiring
    if (titleTriggerEl) {
      titleTriggerEl.addEventListener("click", function () {
        startInlineRename();
      });
    }

    if (titleInputEl) {
      titleInputEl.addEventListener("keydown", function (event) {
        if (event.key === "Escape") {
          event.preventDefault();
          cancelInlineRename();
          return;
        }
        if (event.key === "Enter") {
          if (event.isComposing || event.keyCode === 229) {
            return;
          }
          event.preventDefault();
          if (state.isSavingTitle) {
            return;
          }
          state.ignoreTitleBlur = true;
          commitInlineRename();
        }
      });
      titleInputEl.addEventListener("blur", function () {
        if (state.ignoreTitleBlur || state.isSavingTitle) {
          state.ignoreTitleBlur = false;
          return;
        }
        commitInlineRename();
      });
    }

    window.addEventListener("paperless:chat-renamed", function (event) {
      var detail = event && event.detail;
      if (detail && detail.chatId && detail.title && state.chatId === detail.chatId) {
        state.title = detail.title;
        updateHeader();
      }
    });

    if (msgsEl) {
      msgsEl.addEventListener("scroll", function () {
        var distanceFromBottom =
          msgsEl.scrollHeight - msgsEl.scrollTop - msgsEl.clientHeight;
        state.autoScroll = distanceFromBottom < 60;
      });
    }

    if (inputEl) {
      inputEl.addEventListener("input", updateInputControls);
      inputEl.addEventListener("keydown", function (event) {
        if (event.key !== "Enter") {
          return;
        }
        if (event.isComposing || event.keyCode === 229 || event.shiftKey) {
          return;
        }
        event.preventDefault();
        if (!state.isStreaming) {
          sendQuestion(inputEl.value);
        }
      });
    }

    if (formEl) {
      formEl.addEventListener("submit", function (event) {
        event.preventDefault();
        if (state.isStreaming) {
          stopActiveStream();
          return;
        }
        if (inputEl) {
          sendQuestion(inputEl.value);
        }
      });
    }

    rootEl.addEventListener("click", function (event) {
      var target = event.target;
      if (!(target instanceof Element)) {
        return;
      }
      var actionBtn = target.closest("[data-chat-action]");
      if (!actionBtn) {
        return;
      }
      var action = actionBtn.getAttribute("data-chat-action");
      if (action === "new") {
        resetToNewChat(true);
      } else if (action === "side") {
        writeSideState(true, state.chatId);
        window.location.href = state.backUrl || "/";
      } else if (action === "expand") {
        writeSideState(false, state.chatId);
        window.location.href = state.chatId
          ? "/chat/" + encodeURIComponent(state.chatId)
          : "/chat";
      } else if (action === "close") {
        if (state.isStreaming) {
          stopActiveStream();
        }
        writeSideState(false, null);
        rootEl.hidden = true;
        document.body.classList.remove("has-side-chat");
      }
    });

    // Initial render
    updateHeader();
    updatePlaceholder();
    updateInputControls();
    fetchQuota();

    if (state.chatId) {
      loadSavedChat(state.chatId);
    }

    return {
      loadSavedChat: loadSavedChat,
      resetToNewChat: resetToNewChat,
      highlightActiveSourceCards: highlightActiveSourceCards,
    };
  }

  function bootstrap() {
    var fullRoot = document.getElementById("chat-full-root");
    if (fullRoot) {
      var fullState = readJsonScript("chat-state") || {};
      var fullI18n = readJsonScript("chat-i18n") || {};
      createChatWidget(fullRoot, {
        mode: "full",
        i18n: fullI18n,
        chatId: fullState.chatId || getChatIdFromPath() || null,
        title: fullState.title || null,
        updatedAt: fullState.updatedAt || null,
        readyFilesCount:
          typeof fullState.readyFilesCount === "number"
            ? fullState.readyFilesCount
            : null,
        backUrl: fullState.backUrl || "/",
      });
      return;
    }

    var panelRoot = document.getElementById("chat-side-panel");
    if (!panelRoot) {
      return;
    }

    var panelI18n = readJsonScript("chat-panel-i18n") || {};
    var panelWidget = null;

    function syncPanelVisibility() {
      var saved = readSideState();
      var canShow = saved.open && window.innerWidth >= DESKTOP_SIDE_MIN_WIDTH;
      if (!canShow) {
        panelRoot.hidden = true;
        document.body.classList.remove("has-side-chat");
        return;
      }
      panelRoot.hidden = false;
      document.body.classList.add("has-side-chat");
      if (!panelWidget) {
        panelWidget = createChatWidget(panelRoot, {
          mode: "panel",
          i18n: panelI18n,
          chatId: saved.chatId,
          title: null,
          updatedAt: null,
          readyFilesCount: null,
          backUrl: "/",
        });
      }
    }

    syncPanelVisibility();
    window.addEventListener("resize", syncPanelVisibility);

    window.PaperlessChat = {
      openSidePanel: function (chatId) {
        var hadWidget = Boolean(panelWidget);
        writeSideState(true, chatId || null);
        syncPanelVisibility();
        if (panelWidget && hadWidget) {
          if (chatId) {
            panelWidget.loadSavedChat(chatId);
          } else {
            panelWidget.resetToNewChat(true);
          }
        }
      },
    };
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bootstrap);
  } else {
    bootstrap();
  }
})();

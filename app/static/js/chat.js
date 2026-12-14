import { createRenameController } from "./chat/rename.js";
import { createChatRenderer } from "./chat/render.js";
import { createChatStreamer } from "./chat/stream.js";
import {
  COUNTER_THRESHOLD,
  DESKTOP_SIDE_MIN_WIDTH,
  MAX_CHARS,
  consumeMobileScroll,
  createTranslator,
  getChatIdFromPath,
  getLang,
  readJsonScript,
  readSideState,
  writeSideState,
} from "./chat/utils.js";

function createChatWidget(rootEl, options) {
  var mode = options.mode; // "full" | "panel"
  var i18n = options.i18n || {};
  var lang = getLang();
  var tr = createTranslator(i18n);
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

  function formatGuestQuota(remaining, limit) {
    var locale = lang === "en" ? "en-US" : "ru-RU";
    var form = "other";
    if (typeof Intl !== "undefined" && typeof Intl.PluralRules === "function") {
      form = new Intl.PluralRules(locale).select(remaining);
    } else if (remaining === 1) {
      form = "one";
    }
    var key = "chat.quota.guest_" + form;
    if (!Object.prototype.hasOwnProperty.call(i18n, key)) {
      key = "chat.quota.guest_other";
    }
    return tr(key, {
      remaining: remaining,
      limit: limit,
    });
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
        if (data.is_guest) {
          quotaEl.textContent = formatGuestQuota(remaining, data.limit);
        } else {
          quotaEl.textContent = tr("chat.quota.line", {
            remaining: remaining,
            limit: data.limit,
          });
        }
      })
      .catch(function () {
        // Leave quota line quiet on transient error.
      });
  }

  var rename = createRenameController({
    mode: mode,
    lang: lang,
    tr: tr,
    state: state,
    titleWrapEl: titleWrapEl,
    titleTriggerEl: titleTriggerEl,
    titleInputEl: titleInputEl,
    titleEl: titleEl,
    titleRenameErrEl: titleRenameErrEl,
    subtitleEl: subtitleEl,
  });

  var streamer = null;

  var renderer = createChatRenderer({
    mode: mode,
    lang: lang,
    tr: tr,
    state: state,
    msgsEl: msgsEl,
    inputEl: inputEl,
    updateInputControls: updateInputControls,
    scrollToBottom: scrollToBottom,
    onRetry: function (questionText) {
      if (streamer) {
        streamer.sendQuestion(questionText);
      }
    },
  });

  streamer = createChatStreamer({
    mode: mode,
    tr: tr,
    state: state,
    msgsEl: msgsEl,
    inputEl: inputEl,
    setMessagesVisible: setMessagesVisible,
    updateInputControls: updateInputControls,
    scrollToBottom: scrollToBottom,
    updateHeader: rename.updateHeader,
    updatePlaceholder: updatePlaceholder,
    fetchQuota: fetchQuota,
    renderer: renderer,
  });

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
          rename.clearRenameError();
        }
        if (
          !state.isRenamingTitle &&
          !state.isSavingTitle &&
          !(isSameChat && state.hasLocalRename)
        ) {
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
              renderer.appendUserBubble(msg.content);
            } else {
              var turnEl = document.createElement("div");
              turnEl.className = "chat-turn";
              renderer.renderCompletedAssistantTurn(turnEl, msg);
              msgsEl.appendChild(turnEl);
            }
          }
        }

        setMessagesVisible(state.hasMessages);
        if (!state.isRenamingTitle && !state.isSavingTitle) {
          rename.updateHeader();
        }
        updatePlaceholder();
        renderer.highlightActiveSourceCards();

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

  function resetToNewChat(shouldFocus) {
    if (state.isStreaming) {
      streamer.stopActiveStream();
    }
    rename.closeInlineRename();
    rename.clearRenameError();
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
    rename.updateHeader();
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

  // Event wiring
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
        streamer.sendQuestion(inputEl.value);
      }
    });
  }

  if (formEl) {
    formEl.addEventListener("submit", function (event) {
      event.preventDefault();
      if (state.isStreaming) {
        streamer.stopActiveStream();
        return;
      }
      if (inputEl) {
        streamer.sendQuestion(inputEl.value);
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
        streamer.stopActiveStream();
      }
      writeSideState(false, null);
      rootEl.hidden = true;
      document.body.classList.remove("has-side-chat");
    }
  });

  // Initial render
  rename.updateHeader();
  updatePlaceholder();
  updateInputControls();
  fetchQuota();

  if (state.chatId) {
    loadSavedChat(state.chatId);
  }

  return {
    loadSavedChat: loadSavedChat,
    resetToNewChat: resetToNewChat,
    highlightActiveSourceCards: renderer.highlightActiveSourceCards,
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

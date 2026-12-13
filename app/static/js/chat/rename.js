import {
  formatSubtitleDate,
  getCookie,
  isEnglishOne,
  isRussianOne,
} from "./utils.js";

export function createRenameController(ctx) {
  var mode = ctx.mode;
  var lang = ctx.lang;
  var tr = ctx.tr;
  var state = ctx.state;
  var titleWrapEl = ctx.titleWrapEl;
  var titleTriggerEl = ctx.titleTriggerEl;
  var titleInputEl = ctx.titleInputEl;
  var titleEl = ctx.titleEl;
  var titleRenameErrEl = ctx.titleRenameErrEl;
  var subtitleEl = ctx.subtitleEl;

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
        subtitleEl.textContent = formatSubtitleDate(state.updatedAt, lang, tr);
      } else if (state.chatId) {
        subtitleEl.textContent = formatSubtitleDate(new Date().toISOString(), lang, tr);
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

  return {
    updateHeader: updateHeader,
    clearRenameError: clearRenameError,
    showRenameError: showRenameError,
    closeInlineRename: closeInlineRename,
    startInlineRename: startInlineRename,
    cancelInlineRename: cancelInlineRename,
    commitInlineRename: commitInlineRename,
  };
}

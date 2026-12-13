import { clearSidePanelIfDeleted, getCookie } from "./utils.js";

export function createHomeChatActions(ctx) {
  var menuPopover = ctx.menuPopover;
  var menuListEl = ctx.menuListEl;
  var renameDialog = ctx.renameDialog;
  var renameForm = ctx.renameForm;
  var renameInput = ctx.renameInput;
  var renameErrorEl = ctx.renameErrorEl;
  var renameCancelBtn = ctx.renameCancelBtn;
  var renameSaveBtn = ctx.renameSaveBtn;
  var deleteDialog = ctx.deleteDialog;
  var deleteBodyEl = ctx.deleteBodyEl;
  var deleteCancelBtn = ctx.deleteCancelBtn;
  var state = ctx.state;
  var tr = ctx.tr;
  var showAlert = ctx.showAlert;
  var applyRenamedChatLocally = ctx.applyRenamedChatLocally;
  var loadAllData = ctx.loadAllData;

  var SUPPORTS_NATIVE_POPOVER =
    Boolean(menuPopover) && typeof menuPopover.showPopover === "function";
  var USE_NATIVE_ANCHOR =
    typeof CSS !== "undefined" &&
    typeof CSS.supports === "function" &&
    CSS.supports("position-area", "block-end");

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

  return {
    closeMenu: closeMenu,
    openChatMenu: openChatMenu,
    openRenameDialog: openRenameDialog,
    openDeleteDialog: openDeleteDialog,
  };
}

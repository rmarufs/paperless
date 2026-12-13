export function createActionMenu(ctx) {
  var menuPopover = ctx.menuPopover;
  var menuListEl = ctx.menuListEl;
  var state = ctx.state;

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

  return {
    isMenuOpen: isMenuOpen,
    closeMenu: closeMenu,
    openMenu: openMenu,
    wireMenuTrigger: wireMenuTrigger,
  };
}

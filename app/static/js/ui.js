(function () {
  "use strict";

  var COOKIE_MAX_AGE = 31536000; // 1 year in seconds
  var PRESS_DURATION_MS = 120;
  var TOAST_DURATION_MS = 1500;
  var LANG_SWITCH_STORAGE_KEY = "paperless_lang_switched";
  var GUEST_BANNER_STORAGE_KEY = "paperless_guest_banner_dismissed";
  var NEXT_THEME = {
    system: "light",
    light: "dark",
    dark: "system",
  };
  var toastTimer = null;

  function triggerPressFeedback(btn) {
    if (!btn) {
      return;
    }
    btn.classList.remove("is-pressed");
    // Force reflow so repeated fast clicks re-trigger the 120ms dip
    void btn.offsetWidth;
    btn.classList.add("is-pressed");
    window.setTimeout(function () {
      btn.classList.remove("is-pressed");
    }, PRESS_DURATION_MS);
  }

  function showToolToast(message) {
    var toast = document.getElementById("header-tool-toast");
    if (!toast || !message) {
      return;
    }
    if (toastTimer !== null) {
      window.clearTimeout(toastTimer);
      toastTimer = null;
    }
    toast.textContent = message;
    toast.classList.add("is-visible");
    toastTimer = window.setTimeout(function () {
      toast.classList.remove("is-visible");
      toastTimer = null;
    }, TOAST_DURATION_MS);
  }

  function setCookie(name, value) {
    var secureAttr = window.location.protocol === "https:" ? "; Secure" : "";
    document.cookie =
      name +
      "=" +
      encodeURIComponent(value) +
      "; Path=/; Max-Age=" +
      COOKIE_MAX_AGE +
      "; SameSite=Lax" +
      secureAttr;
  }

  function getCookie(name) {
    var pattern = new RegExp("(?:^|;\\s*)" + name + "=([^;]*)");
    var match = document.cookie.match(pattern);
    return match ? decodeURIComponent(match[1]) : "";
  }

  function isAuthenticated() {
    return (
      document.body &&
      document.body.getAttribute("data-authenticated") === "true"
    );
  }

  function isGuest() {
    return (
      document.body && document.body.getAttribute("data-guest") === "true"
    );
  }

  function syncUserSettings(payload) {
    if (!isAuthenticated() || isGuest()) {
      return Promise.resolve();
    }
    var csrf = getCookie("csrf_token");
    return fetch("/auth/me/settings", {
      method: "PATCH",
      keepalive: true,
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": csrf,
      },
      body: JSON.stringify(payload),
    }).catch(function () {
      // Ignore network failure after cookie fallback
    });
  }

  function updateThemeButtonLabel(btn, theme) {
    var labelMap = {
      system: btn.getAttribute("data-label-system"),
      light: btn.getAttribute("data-label-light"),
      dark: btn.getAttribute("data-label-dark"),
    };
    var nextLabel = labelMap[theme];
    if (nextLabel) {
      btn.setAttribute("aria-label", nextLabel);
      btn.setAttribute("title", nextLabel);
    }
    btn.setAttribute("data-theme-icon", theme);
  }

  function getThemeToastText(btn, theme) {
    var toastMap = {
      system: btn.getAttribute("data-toast-system"),
      light: btn.getAttribute("data-toast-light"),
      dark: btn.getAttribute("data-toast-dark"),
    };
    return toastMap[theme] || "";
  }

  function handleThemeToggle(btn) {
    var root = document.documentElement;
    var current = root.getAttribute("data-theme") || "system";
    var next = NEXT_THEME[current] || "light";
    triggerPressFeedback(btn);
    root.setAttribute("data-theme", next);
    setCookie("theme", next);
    updateThemeButtonLabel(btn, next);
    showToolToast(getThemeToastText(btn, next));
    syncUserSettings({ theme: next });
  }

  function handleLangToggle(btn) {
    var root = document.documentElement;
    var current = root.getAttribute("lang") || "ru";
    var next = current === "ru" ? "en" : "ru";
    triggerPressFeedback(btn);
    setCookie("lang", next);
    try {
      window.sessionStorage.setItem(LANG_SWITCH_STORAGE_KEY, next);
    } catch (_err) {
      // Ignore storage failures in restricted contexts
    }
    syncUserSettings({ language: next });
    window.location.reload();
  }

  function handlePostLangReloadFeedback() {
    var switchedTo = "";
    try {
      switchedTo = window.sessionStorage.getItem(LANG_SWITCH_STORAGE_KEY) || "";
      if (switchedTo) {
        window.sessionStorage.removeItem(LANG_SWITCH_STORAGE_KEY);
      }
    } catch (_err) {
      return;
    }
    if (!switchedTo) {
      return;
    }
    var langBtn = document.getElementById("lang-toggle");
    if (!langBtn) {
      return;
    }
    var labelEl = langBtn.querySelector(".lang-code-label");
    if (labelEl) {
      labelEl.classList.add("is-entering");
      window.setTimeout(function () {
        labelEl.classList.remove("is-entering");
      }, 240);
    }
    showToolToast(langBtn.getAttribute("data-toast-label") || "");
  }

  function isGuestBannerDismissed() {
    try {
      return window.sessionStorage.getItem(GUEST_BANNER_STORAGE_KEY) === "1";
    } catch (_err) {
      return false;
    }
  }

  function markGuestBannerDismissed() {
    try {
      window.sessionStorage.setItem(GUEST_BANNER_STORAGE_KEY, "1");
    } catch (_err) {
      // Ignore storage failures in restricted contexts
    }
  }

  function clearGuestBannerDismissed() {
    try {
      window.sessionStorage.removeItem(GUEST_BANNER_STORAGE_KEY);
    } catch (_err) {
      // Ignore storage failures in restricted contexts
    }
  }

  function showGuestBannerIfNeeded() {
    var banner = document.getElementById("guest-notice-banner");
    if (!banner || !isGuest() || isGuestBannerDismissed()) {
      return;
    }
    banner.hidden = false;
  }

  function dismissGuestBanner() {
    markGuestBannerDismissed();
    var banner = document.getElementById("guest-notice-banner");
    if (banner) {
      banner.hidden = true;
    }
  }

  function performLogout(btn) {
    if (btn) {
      btn.disabled = true;
    }
    if (isGuest()) {
      clearGuestBannerDismissed();
    }
    var csrf = getCookie("csrf_token");
    var redirectTarget = isGuest() ? "/" : "/login";
    fetch("/auth/logout", {
      method: "POST",
      headers: {
        "X-CSRF-Token": csrf,
      },
    })
      .catch(function () {})
      .then(function () {
        window.location.href = redirectTarget;
      });
  }

  function handleLogout(btn) {
    var dialog = document.getElementById("logout-confirm-dialog");
    if (!dialog || typeof dialog.showModal !== "function") {
      performLogout(btn);
      return;
    }

    if (!dialog.dataset.wired) {
      dialog.dataset.wired = "true";
      dialog.addEventListener("click", function (event) {
        if (event.target !== dialog) {
          return;
        }
        var rect = dialog.getBoundingClientRect();
        var inside =
          event.clientX >= rect.left &&
          event.clientX <= rect.right &&
          event.clientY >= rect.top &&
          event.clientY <= rect.bottom;
        if (!inside) {
          dialog.close("cancel");
        }
      });
    }

    dialog.returnValue = "cancel";
    dialog.addEventListener(
      "close",
      function () {
        if (dialog.returnValue === "confirm") {
          performLogout(btn);
        } else if (btn && document.contains(btn)) {
          btn.focus();
        }
      },
      { once: true }
    );
    dialog.showModal();
    var cancelBtn = document.getElementById("logout-cancel-btn");
    if (cancelBtn) {
      cancelBtn.focus();
    }
  }

  document.addEventListener("click", function (event) {
    var target = event.target;
    if (!(target instanceof Element)) {
      return;
    }
    var themeBtn = target.closest('[data-action="toggle-theme"]');
    if (themeBtn) {
      event.preventDefault();
      handleThemeToggle(themeBtn);
      return;
    }
    var langBtn = target.closest('[data-action="toggle-lang"]');
    if (langBtn) {
      event.preventDefault();
      handleLangToggle(langBtn);
      return;
    }
    var logoutBtn = target.closest('[data-action="logout"]');
    if (logoutBtn) {
      event.preventDefault();
      handleLogout(logoutBtn);
      return;
    }
    var dismissBannerBtn = target.closest('[data-action="dismiss-guest-banner"]');
    if (dismissBannerBtn) {
      event.preventDefault();
      dismissGuestBanner();
    }
  });

  window.addEventListener("paperless:guest-action", showGuestBannerIfNeeded);

  if (
    document.body &&
    document.body.getAttribute("data-active-section") === "home"
  ) {
    showGuestBannerIfNeeded();
  }

  handlePostLangReloadFeedback();
})();

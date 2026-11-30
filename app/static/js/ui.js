(function () {
  "use strict";

  var COOKIE_MAX_AGE = 31536000; // 1 year in seconds
  var NEXT_THEME = {
    system: "light",
    light: "dark",
    dark: "system",
  };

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

  function syncUserSettings(payload) {
    if (!isAuthenticated()) {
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
  }

  function handleThemeToggle(btn) {
    var root = document.documentElement;
    var current = root.getAttribute("data-theme") || "system";
    var next = NEXT_THEME[current] || "light";
    root.setAttribute("data-theme", next);
    setCookie("theme", next);
    updateThemeButtonLabel(btn, next);
    syncUserSettings({ theme: next });
  }

  function handleLangToggle() {
    var root = document.documentElement;
    var current = root.getAttribute("lang") || "ru";
    var next = current === "ru" ? "en" : "ru";
    setCookie("lang", next);
    syncUserSettings({ language: next });
    window.location.reload();
  }

  function performLogout(btn) {
    if (btn) {
      btn.disabled = true;
    }
    var csrf = getCookie("csrf_token");
    fetch("/auth/logout", {
      method: "POST",
      headers: {
        "X-CSRF-Token": csrf,
      },
    })
      .catch(function () {})
      .then(function () {
        window.location.href = "/login";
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
      handleLangToggle();
      return;
    }
    var logoutBtn = target.closest('[data-action="logout"]');
    if (logoutBtn) {
      event.preventDefault();
      handleLogout(logoutBtn);
    }
  });
})();

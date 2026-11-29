(function () {
  "use strict";

  var COOKIE_MAX_AGE = 31536000; // 1 year in seconds
  var NEXT_THEME = {
    system: "light",
    light: "dark",
    dark: "system",
  };

  function setCookie(name, value) {
    document.cookie =
      name +
      "=" +
      encodeURIComponent(value) +
      "; Path=/; Max-Age=" +
      COOKIE_MAX_AGE +
      "; SameSite=Lax";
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
  }

  function handleLangToggle() {
    var root = document.documentElement;
    var current = root.getAttribute("lang") || "ru";
    var next = current === "ru" ? "en" : "ru";
    setCookie("lang", next);
    window.location.reload();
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
    }
  });
})();

export var POLL_INTERVAL_MS = 1200;
export var SIDE_STORAGE_KEY = "paperless_side_chat";
export var ALLOWED_EXTENSIONS = {
  pdf: true,
  doc: true,
  docx: true,
  txt: true,
  xls: true,
  xlsx: true,
  csv: true,
};

export function readJsonScript(id) {
  var el = document.getElementById(id);
  if (!el || !el.textContent) {
    return {};
  }
  try {
    return JSON.parse(el.textContent);
  } catch (_err) {
    return {};
  }
}

export function getCookie(name) {
  var pattern = new RegExp("(?:^|;\\s*)" + name + "=([^;]*)");
  var match = document.cookie.match(pattern);
  return match ? decodeURIComponent(match[1]) : "";
}

export function createTranslator(i18n) {
  var catalog = i18n || {};
  return function tr(key, vars) {
    var template = catalog[key] || key;
    if (!vars) {
      return template;
    }
    return template.replace(/\{(\w+)\}/g, function (_m, name) {
      return Object.prototype.hasOwnProperty.call(vars, name) ? String(vars[name]) : "";
    });
  };
}

export function collectionDisplayName(col, tr) {
  if (col && col.is_default) {
    return tr("collection.default");
  }
  return col ? col.name : "";
}

export function formatTimeOnly(date, locale) {
  return date.toLocaleTimeString(locale, {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

export function formatFileWhen(isoString, locale, tr) {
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
  if (startTarget.getTime() === startToday.getTime()) {
    return formatTimeOnly(date, locale);
  }
  if (startTarget.getTime() === startYesterday.getTime()) {
    return tr("chat.date.yesterday").toLowerCase();
  }
  return date.toLocaleDateString(locale, {
    day: "numeric",
    month: "short",
  });
}

export function formatChatDate(isoString, lowercase, locale, tr) {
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

  var label = "";
  if (startTarget.getTime() === startToday.getTime()) {
    label = tr("chat.date.today", { time: formatTimeOnly(date, locale) });
  } else if (startTarget.getTime() === startYesterday.getTime()) {
    label = tr("chat.date.yesterday");
  } else {
    label = date.toLocaleDateString(locale, {
      day: "numeric",
      month: "short",
    });
  }
  if (lowercase && label) {
    return label.charAt(0).toLowerCase() + label.slice(1);
  }
  return label;
}

export function formatSourcesCount(count, pluralRules, i18n, tr) {
  var category = pluralRules ? pluralRules.select(count) : count === 1 ? "one" : "other";
  var key = "home.chats.sources_" + category;
  if (!Object.prototype.hasOwnProperty.call(i18n, key)) {
    key = "home.chats.sources_other";
  }
  return tr(key, { count: count });
}

export function createDotsSvg() {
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

export function getFileExtension(name) {
  var dot = String(name || "").lastIndexOf(".");
  if (dot <= 0) {
    return "";
  }
  return String(name).slice(dot + 1).toLowerCase();
}

export function clearSidePanelIfDeleted(chatId) {
  try {
    var raw = window.sessionStorage.getItem(SIDE_STORAGE_KEY);
    if (!raw) {
      return;
    }
    var parsed = JSON.parse(raw);
    if (parsed && parsed.chatId === chatId) {
      window.sessionStorage.setItem(
        SIDE_STORAGE_KEY,
        JSON.stringify({ open: false, chatId: null })
      );
      var panel = document.getElementById("chat-side-panel");
      if (panel) {
        panel.hidden = true;
        document.body.classList.remove("has-side-chat");
      }
    }
  } catch (_err) {
    // Ignore storage errors.
  }
}

export function updateUrlCollectionParam(selectedCollectionId) {
  var url = new URL(window.location.href);
  if (selectedCollectionId) {
    url.searchParams.set("c", selectedCollectionId);
  } else {
    url.searchParams.delete("c");
  }
  var nextUrl = url.pathname + (url.search ? url.search : "");
  window.history.replaceState(null, "", nextUrl);
}

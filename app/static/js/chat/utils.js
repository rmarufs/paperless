export var MAX_CHARS = 2000;
export var COUNTER_THRESHOLD = 1600;
export var DESKTOP_SIDE_MIN_WIDTH = 1024;
export var SIDE_STORAGE_KEY = "paperless_side_chat";
export var SCROLL_STORAGE_PREFIX = "paperless_chat_scroll_";

export var NOT_FOUND_TEXTS = {
  "в ваших файлах этого нет": true,
  "в ваших файлах этого нет.": true,
  "this is not in your files": true,
  "this is not in your files.": true,
};

export function getCookie(name) {
  var pattern = new RegExp("(?:^|;\\s*)" + name + "=([^;]*)");
  var match = document.cookie.match(pattern);
  return match ? decodeURIComponent(match[1]) : "";
}

export function readJsonScript(id) {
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

export function getLang() {
  return (document.documentElement.getAttribute("lang") || "ru").toLowerCase();
}

export function isRussianOne(count) {
  var abs = Math.abs(Number(count) || 0);
  return abs % 10 === 1 && abs % 100 !== 11;
}

export function isEnglishOne(count) {
  return Math.abs(Number(count) || 0) === 1;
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

export function readSideState() {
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

export function writeSideState(open, chatId) {
  try {
    window.sessionStorage.setItem(
      SIDE_STORAGE_KEY,
      JSON.stringify({ open: Boolean(open), chatId: chatId || null })
    );
  } catch (_err) {
    // Ignore storage quota or private mode errors.
  }
}

export function saveMobileScroll(chatId, scrollTop) {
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

export function consumeMobileScroll(chatId) {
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

export function splitCitationLabel(label) {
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

export function countDistinctFiles(citations) {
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

export function getActiveViewerTarget() {
  var path = window.location.pathname || "";
  var match = path.match(/^\/files\/([^/]+)$/);
  if (!match) {
    return { fileId: null, chunks: Object.create(null), row: null };
  }
  var chunks = Object.create(null);
  var params = new URLSearchParams(window.location.search || "");
  params.getAll("chunk").forEach(function (cid) {
    if (cid) {
      chunks[cid] = true;
    }
  });
  return {
    fileId: decodeURIComponent(match[1]),
    chunks: chunks,
    row: params.get("row") || null,
  };
}

export function getChatIdFromPath() {
  var path = window.location.pathname || "";
  var match = path.match(/^\/chat\/([^/]+)$/);
  return match ? decodeURIComponent(match[1]) : null;
}

export function isNotInFilesMessage(content, citations) {
  if (Array.isArray(citations) && citations.length > 0) {
    return false;
  }
  var normalized = String(content || "").trim().toLowerCase();
  return Boolean(NOT_FOUND_TEXTS[normalized]);
}

export function prefersReducedMotion() {
  return Boolean(
    window.matchMedia &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}

export function formatSubtitleDate(isoString, lang, tr) {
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

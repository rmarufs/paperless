export var POLL_INTERVAL_MS = 2000;
export var SEARCH_DEBOUNCE_MS = 300;
export var ALLOWED_EXTS = {
  pdf: true,
  doc: true,
  docx: true,
  txt: true,
  xls: true,
  xlsx: true,
  csv: true,
};

export function getCookie(name) {
  var pattern = new RegExp("(?:^|;\\s*)" + name + "=([^;]*)");
  var match = document.cookie.match(pattern);
  return match ? decodeURIComponent(match[1]) : "";
}

export async function apiJson(url, options) {
  var headers = Object.assign({}, options && options.headers ? options.headers : {});
  var method = (options && options.method ? options.method : "GET").toUpperCase();
  if (method !== "GET" && method !== "HEAD") {
    headers["X-CSRF-Token"] = getCookie("csrf_token");
  }
  var response = await fetch(
    url,
    Object.assign({}, options, {
      headers: headers,
    })
  );
  var data = null;
  if (response.status !== 204) {
    try {
      data = await response.json();
    } catch (_err) {
      data = null;
    }
  }
  return { ok: response.ok, status: response.status, data: data };
}

export function formatSize(bytes, locale, t) {
  if (typeof bytes !== "number" || bytes < 0) {
    return "";
  }
  if (bytes < 1024) {
    return bytes + " " + t("files.size.b");
  }
  if (bytes < 1024 * 1024) {
    return Math.max(1, Math.round(bytes / 1024)) + " " + t("files.size.kb");
  }
  var mb = bytes / (1024 * 1024);
  var formatted = mb.toLocaleString(locale, {
    minimumFractionDigits: 1,
    maximumFractionDigits: 1,
  });
  return formatted + " " + t("files.size.mb");
}

export function formatDate(isoString, locale, t) {
  if (!isoString) {
    return "";
  }
  var date = new Date(isoString);
  if (Number.isNaN(date.getTime())) {
    return "";
  }
  var now = new Date();
  var diffMs = now.getTime() - date.getTime();
  if (diffMs < 120000 && diffMs >= -60000) {
    return t("files.date.now");
  }
  if (date.getFullYear() === now.getFullYear()) {
    return new Intl.DateTimeFormat(locale, {
      day: "numeric",
      month: "short",
    }).format(date);
  }
  return new Intl.DateTimeFormat(locale, {
    day: "numeric",
    month: "short",
    year: "numeric",
  }).format(date);
}

export function formatItemError(code, i18n, t) {
  if (!code) {
    return t("files.item_error.default");
  }
  var key = "files.item_error." + code;
  if (Object.prototype.hasOwnProperty.call(i18n, key)) {
    return i18n[key];
  }
  return t("files.item_error.default");
}

export function createSvgIcon(paths, viewBox) {
  var ns = "http://www.w3.org/2000/svg";
  var svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", viewBox || "0 0 16 16");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.7");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  paths.forEach(function (spec) {
    var node = document.createElementNS(ns, spec.tag);
    Object.keys(spec.attrs).forEach(function (attr) {
      node.setAttribute(attr, spec.attrs[attr]);
    });
    svg.appendChild(node);
  });
  return svg;
}

export function createDotsIcon() {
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

export function validateClientFile(file, maxFileSizeBytes, t, isGuest) {
  var name = String(file.name || "");
  var parts = name.split(".");
  var ext = parts.length > 1 ? parts[parts.length - 1].toLowerCase() : "";
  if (!ALLOWED_EXTS[ext]) {
    return { message: t("ingestion.error.unsupported_format"), showRegister: false };
  }
  if (file.size > maxFileSizeBytes) {
    if (isGuest) {
      var maxMb = Math.max(1, Math.round(maxFileSizeBytes / (1024 * 1024)));
      return {
        message: t("files.error.guest_file_too_large", { max_mb: maxMb }),
        showRegister: true,
      };
    }
    return { message: t("ingestion.error.file_too_large"), showRegister: false };
  }
  if (file.size === 0) {
    return { message: t("ingestion.error.no_text"), showRegister: false };
  }
  return null;
}

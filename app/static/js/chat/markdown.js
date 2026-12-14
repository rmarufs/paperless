var ALLOWED_TAGS = {
  p: true,
  br: true,
  h1: true,
  h2: true,
  h3: true,
  h4: true,
  h5: true,
  h6: true,
  ul: true,
  ol: true,
  li: true,
  blockquote: true,
  pre: true,
  code: true,
  em: true,
  strong: true,
  hr: true,
  a: true,
  table: true,
  thead: true,
  tbody: true,
  tr: true,
  th: true,
  td: true,
  div: true,
  span: true,
};

export function escapeHtml(raw) {
  return String(raw || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function sanitizeHref(rawUrl) {
  var trimmed = String(rawUrl || "").trim();
  if (!/^https?:\/\//i.test(trimmed)) {
    return null;
  }
  return trimmed;
}

function splitTableCells(line, isIncompleteLastLine) {
  var trimmed = line.trim();
  var hadTrailingPipe = trimmed.length > 1 && trimmed.endsWith("|") && !trimmed.endsWith("\\|");
  if (trimmed.startsWith("|")) {
    trimmed = trimmed.slice(1);
  }
  if (hadTrailingPipe) {
    trimmed = trimmed.slice(0, -1);
  }

  var cells = [];
  var cur = "";
  for (var i = 0; i < trimmed.length; i += 1) {
    var ch = trimmed.charAt(i);
    if (ch === "\\" && i + 1 < trimmed.length && trimmed.charAt(i + 1) === "|") {
      cur += "|";
      i += 1;
    } else if (ch === "|") {
      cells.push(cur.trim());
      cur = "";
    } else {
      cur += ch;
    }
  }
  cells.push(cur.trim());

  if (isIncompleteLastLine && hadTrailingPipe && cells.length > 1 && cells[cells.length - 1] === "") {
    // Keep cells as-is when closed with pipe; only drop trailing empty if mid-typing after pipe
  }
  return cells;
}

function isTableSeparatorLine(line, allowPartial) {
  var trimmed = line.trim();
  if (!trimmed.startsWith("|")) {
    return false;
  }
  if (/^\|(?:\s*:?-+:?\s*\|)+\s*:?-+:?\s*\|?\s*$/.test(trimmed)) {
    return true;
  }
  if (allowPartial && /^\|[\s|:-]*$/.test(trimmed)) {
    return true;
  }
  return false;
}

function healInlineSegment(raw, isAtStreamEnd) {
  var text = raw;

  if (isAtStreamEnd) {
    // Hide trailing incomplete citation bracket like "[" or "[12" right at stream end
    text = text.replace(/\[\d{0,3}$/, "");
    // Hide incomplete link destination "[label](https://..." -> keep "label"
    text = text.replace(/\[([^\]\n]+)\]\([^)\n]*$/, "$1");
    // Hide trailing bare opening markers with no text after them yet (e.g. "word **", "word *")
    text = text.replace(/(^|\s)(\*{1,3}|_{1,2}|~{1,2})$/, "$1");
  }

  // Balance unclosed bold "**..." (including "**text*" where first closing * just arrived)
  var boldMatches = text.match(/\*\*/g);
  var boldCount = boldMatches ? boldMatches.length : 0;
  if (boldCount % 2 === 1) {
    var lastOpenBold = text.lastIndexOf("**");
    var afterBold = text.slice(lastOpenBold + 2);
    if (afterBold.trim().length > 0) {
      if (text.endsWith("*") && !text.endsWith("**")) {
        text += "*";
      } else {
        text += "**";
      }
    } else if (isAtStreamEnd) {
      text = text.slice(0, lastOpenBold);
    }
  }

  // Balance unclosed "__...__"
  var underBoldMatches = text.match(/__/g);
  var underBoldCount = underBoldMatches ? underBoldMatches.length : 0;
  if (underBoldCount % 2 === 1) {
    var lastOpenUnder = text.lastIndexOf("__");
    var afterUnder = text.slice(lastOpenUnder + 2);
    if (afterUnder.trim().length > 0) {
      text += text.endsWith("_") && !text.endsWith("__") ? "_" : "__";
    } else if (isAtStreamEnd) {
      text = text.slice(0, lastOpenUnder);
    }
  }

  // Balance remaining single "*" italic markers outside "**"
  var strippedBold = text.replace(/\*\*/g, "");
  var starMatches = strippedBold.match(/\*/g);
  var starCount = starMatches ? starMatches.length : 0;
  if (starCount % 2 === 1) {
    var idx = text.lastIndexOf("*");
    var afterStar = text.slice(idx + 1);
    if (afterStar.trim().length > 0) {
      text += "*";
    } else if (isAtStreamEnd && idx >= 0) {
      text = text.slice(0, idx);
    }
  }

  return text;
}

function formatInlineNonCode(raw, isAtStreamEnd) {
  var healed = healInlineSegment(raw, isAtStreamEnd);

  // Tokenize links and citations before escaping so generated tags stay clean and safe.
  var tokens = [];
  function stash(htmlSnippet) {
    var key = "\u0000T" + tokens.length + "\u0000";
    tokens.push(htmlSnippet);
    return key;
  }

  // 1. Markdown links [label](url)
  var withLinks = healed.replace(/\[([^\]\n]+)\]\(([^)\n]+)\)/g, function (_m, label, url) {
    var safeHref = sanitizeHref(url);
    var safeLabel = escapeHtml(label);
    if (!safeHref) {
      return safeLabel;
    }
    return stash(
      '<a href="' +
        escapeHtml(safeHref) +
        '" target="_blank" rel="noopener noreferrer nofollow">' +
        safeLabel +
        "</a>"
    );
  });

  // 2. Multi-citations [1, 2] and single citations [1] -> non-interactive .ref badges
  var withMultiRefs = withLinks.replace(/\[(\d+(?:\s*,\s*\d+)+)\]/g, function (_m, listStr) {
    var parts = listStr.split(",");
    var badges = [];
    for (var i = 0; i < parts.length; i += 1) {
      var num = parts[i].trim();
      if (/^\d+$/.test(num)) {
        badges.push('<span class="ref" aria-hidden="true">' + num + "</span>");
      }
    }
    return stash(badges.join(" "));
  });

  var withRefs = withMultiRefs.replace(/\[(\d+)\]/g, function (_m, num) {
    return stash('<span class="ref" aria-hidden="true">' + num + "</span>");
  });

  // 3. Escape all remaining text
  var escaped = escapeHtml(withRefs);

  // 4. Bold & italic formatting on escaped text
  escaped = escaped.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  escaped = escaped.replace(/__([^_]+)__/g, "<strong>$1</strong>");
  escaped = escaped.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
  escaped = escaped.replace(/(^|[^\w])_([^_\n]+)_(?!\w)/g, "$1<em>$2</em>");

  // 5. Restore stashed safe tokens
  return escaped.replace(/\u0000T(\d+)\u0000/g, function (_m, idxStr) {
    return tokens[Number(idxStr)] || "";
  });
}

export function renderStreamingInline(rawText, isAtStreamEnd) {
  var src = String(rawText || "");
  if (!src) {
    return "";
  }

  // Split by inline backtick code spans; auto-close trailing unclosed `code
  var parts = src.split("`");
  if (parts.length === 1) {
    return formatInlineNonCode(src, isAtStreamEnd);
  }

  var out = [];
  var hasOddBackticks = parts.length % 2 === 0;
  for (var i = 0; i < parts.length; i += 1) {
    var isLast = i === parts.length - 1;
    if (i % 2 === 0) {
      out.push(formatInlineNonCode(parts[i], isAtStreamEnd && isLast && !hasOddBackticks));
    } else if (isLast && hasOddBackticks) {
      // Unclosed trailing `...
      if (parts[i].length === 0 && isAtStreamEnd) {
        // Hide bare trailing backtick right at stream end
      } else {
        out.push("<code>" + escapeHtml(parts[i]) + "</code>");
      }
    } else {
      out.push("<code>" + escapeHtml(parts[i]) + "</code>");
    }
  }
  return out.join("");
}

export function renderStreamingMarkdown(rawMarkdown, options) {
  var tableAriaLabel = (options && options.tableAriaLabel) || "Таблица";
  var normalized = String(rawMarkdown || "").replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  if (!normalized.trim()) {
    return "";
  }

  var lines = normalized.split("\n");
  var n = lines.length;
  var htmlBlocks = [];
  var i = 0;

  while (i < n) {
    var line = lines[i];
    var trimmed = line.trim();
    var isLastLine = i === n - 1;

    if (!trimmed) {
      i += 1;
      continue;
    }

    // Hide partial opening fence (` or ``) at very end of stream
    if (isLastLine && /^ {0,3}`{1,2}$/.test(line)) {
      break;
    }

    // 1. Fenced code block (```...) — auto-closed if still streaming
    if (/^ {0,3}```/.test(line)) {
      var codeLines = [];
      i += 1;
      while (i < n && !/^ {0,3}```\s*$/.test(lines[i])) {
        codeLines.push(lines[i]);
        i += 1;
      }
      if (i < n) {
        i += 1; // skip closing ```
      }
      htmlBlocks.push("<pre><code>" + escapeHtml(codeLines.join("\n")) + "</code></pre>");
      continue;
    }

    // 2. Heading (# .. ######)
    var headingMatch = line.match(/^ {0,3}(#{1,6})(?:\s+(.*))?$/);
    if (headingMatch) {
      var level = headingMatch[1].length;
      var rawHeading = (headingMatch[2] || "").replace(/\s+#+\s*$/, "").trim();
      if (!rawHeading && isLastLine) {
        // Bare "#" or "## " at stream end: wait for first character of heading
        break;
      }
      if (rawHeading) {
        htmlBlocks.push(
          "<h" + level + ">" + renderStreamingInline(rawHeading, isLastLine) + "</h" + level + ">"
        );
      }
      i += 1;
      continue;
    }

    // 3. Horizontal rule
    if (/^ {0,3}(?:---+|\*\*\*+|___+)\s*$/.test(line) && !isLastLine) {
      htmlBlocks.push("<hr>");
      i += 1;
      continue;
    }

    // 4. Markdown pipe table (including half-typed header, separator, or rows)
    if (trimmed.startsWith("|")) {
      var tableLines = [];
      while (i < n && lines[i].trim().startsWith("|")) {
        tableLines.push(lines[i]);
        i += 1;
      }
      var atEnd = i === n;
      var headerCells = splitTableCells(tableLines[0], atEnd && tableLines.length === 1);
      if (
        atEnd &&
        tableLines.length === 1 &&
        headerCells.length > 1 &&
        headerCells[headerCells.length - 1] === "" &&
        !tableLines[0].trim().endsWith("|")
      ) {
        headerCells.pop();
      }
      headerCells = headerCells.filter(function (c, idx) {
        return !(tableLines.length === 1 && atEnd && idx === headerCells.length - 1 && c === "");
      });
      if (headerCells.length === 0) {
        continue;
      }

      var colCount = headerCells.length;
      var rowStartIdx = 1;
      if (tableLines.length >= 2 && isTableSeparatorLine(tableLines[1], atEnd && tableLines.length === 2)) {
        rowStartIdx = 2;
      }

      var tbl = [];
      tbl.push(
        '<div class="doc-table-wrap" tabindex="0" role="region" aria-label="' +
          escapeHtml(tableAriaLabel) +
          '"><table><thead><tr>'
      );
      for (var h = 0; h < colCount; h += 1) {
        var hLast = atEnd && tableLines.length === 1 && h === colCount - 1;
        tbl.push("<th>" + renderStreamingInline(headerCells[h], hLast) + "</th>");
      }
      tbl.push("</tr></thead>");

      if (rowStartIdx < tableLines.length) {
        tbl.push("<tbody>");
        for (var r = rowStartIdx; r < tableLines.length; r += 1) {
          var rowIsLast = atEnd && r === tableLines.length - 1;
          if (rowIsLast && /^\|[\s|]*$/.test(tableLines[r].trim())) {
            // Just typed "|" at start of new row; wait for first cell character
            continue;
          }
          var cells = splitTableCells(tableLines[r], rowIsLast);
          tbl.push("<tr>");
          for (var c = 0; c < colCount; c += 1) {
            var val = c < cells.length ? cells[c] : "";
            var cellIsLast = rowIsLast && c === Math.min(cells.length - 1, colCount - 1);
            tbl.push("<td>" + renderStreamingInline(val, cellIsLast) + "</td>");
          }
          tbl.push("</tr>");
        }
        tbl.push("</tbody>");
      }

      tbl.push("</table></div>");
      htmlBlocks.push(tbl.join(""));
      continue;
    }

    // 5. Hide bare trailing list marker ("-", "*", "1.") before space arrives
    if (isLastLine && /^ {0,3}(?:[-*+]|\d+\.)$/.test(line)) {
      break;
    }

    // 6. Unordered list
    if (/^ {0,3}[-*+]\s+/.test(line)) {
      var ulItems = [];
      while (i < n && /^ {0,3}[-*+]\s+/.test(lines[i])) {
        var itemText = lines[i].replace(/^ {0,3}[-*+]\s+/, "");
        var itemLast = i === n - 1;
        ulItems.push("<li>" + renderStreamingInline(itemText, itemLast) + "</li>");
        i += 1;
      }
      htmlBlocks.push("<ul>" + ulItems.join("") + "</ul>");
      continue;
    }

    // 7. Ordered list
    if (/^ {0,3}\d+\.\s+/.test(line)) {
      var olItems = [];
      while (i < n && /^ {0,3}\d+\.\s+/.test(lines[i])) {
        var oText = lines[i].replace(/^ {0,3}\d+\.\s+/, "");
        var oLast = i === n - 1;
        olItems.push("<li>" + renderStreamingInline(oText, oLast) + "</li>");
        i += 1;
      }
      htmlBlocks.push("<ol>" + olItems.join("") + "</ol>");
      continue;
    }

    // 8. Blockquote
    if (/^ {0,3}>\s?/.test(line)) {
      var bqLines = [];
      while (i < n && /^ {0,3}>\s?/.test(lines[i])) {
        bqLines.push(lines[i].replace(/^ {0,3}>\s?/, ""));
        i += 1;
      }
      var bqText = bqLines.join(" ").trim();
      if (bqText) {
        htmlBlocks.push(
          "<blockquote><p>" + renderStreamingInline(bqText, i === n) + "</p></blockquote>"
        );
      }
      continue;
    }

    // 9. Paragraph (collect until blank line or block starter)
    var paraLines = [];
    while (i < n) {
      var pLine = lines[i];
      var pTrim = pLine.trim();
      if (
        !pTrim ||
        /^ {0,3}```/.test(pLine) ||
        /^ {0,3}#{1,6}(?:\s|$)/.test(pLine) ||
        pTrim.startsWith("|") ||
        /^ {0,3}[-*+]\s+/.test(pLine) ||
        /^ {0,3}\d+\.\s+/.test(pLine) ||
        /^ {0,3}>\s?/.test(pLine)
      ) {
        break;
      }
      if (i === n - 1 && /^ {0,3}(?:`{1,2}|[-*+]|\d+\.)$/.test(pLine)) {
        i += 1;
        break;
      }
      paraLines.push(pTrim);
      i += 1;
    }
    if (paraLines.length > 0) {
      var paraContent = renderStreamingInline(paraLines.join(" "), i === n);
      if (paraContent) {
        htmlBlocks.push("<p>" + paraContent + "</p>");
      }
    }
  }

  return htmlBlocks.join("");
}

function sanitizeNode(node, doc) {
  if (node.nodeType === 3) {
    return doc.createTextNode(node.nodeValue || "");
  }
  if (node.nodeType !== 1) {
    return null;
  }
  var tag = node.tagName.toLowerCase();
  if (!ALLOWED_TAGS[tag]) {
    var frag = doc.createDocumentFragment();
    for (var c = 0; c < node.childNodes.length; c += 1) {
      var cleanChild = sanitizeNode(node.childNodes[c], doc);
      if (cleanChild) {
        frag.appendChild(cleanChild);
      }
    }
    return frag;
  }

  // Only allow safe structural classes/attributes matching server nh3 + _ChatAnswerHTMLParser
  if (tag === "div" && node.getAttribute("class") !== "doc-table-wrap") {
    tag = "p";
  }
  if (tag === "span" && node.getAttribute("class") !== "ref") {
    var spanFrag = doc.createDocumentFragment();
    for (var s = 0; s < node.childNodes.length; s += 1) {
      var sc = sanitizeNode(node.childNodes[s], doc);
      if (sc) {
        spanFrag.appendChild(sc);
      }
    }
    return spanFrag;
  }

  var el = doc.createElement(tag);
  if (tag === "a") {
    var safeHref = sanitizeHref(node.getAttribute("href"));
    if (safeHref) {
      el.setAttribute("href", safeHref);
      el.setAttribute("target", "_blank");
      el.setAttribute("rel", "noopener noreferrer nofollow");
    }
  } else if (tag === "div") {
    el.className = "doc-table-wrap";
    el.setAttribute("tabindex", "0");
    el.setAttribute("role", "region");
    var aria = node.getAttribute("aria-label");
    if (aria) {
      el.setAttribute("aria-label", aria);
    }
  } else if (tag === "span") {
    el.className = "ref";
    el.setAttribute("aria-hidden", "true");
  }

  for (var i = 0; i < node.childNodes.length; i += 1) {
    var child = sanitizeNode(node.childNodes[i], doc);
    if (child) {
      el.appendChild(child);
    }
  }
  return el;
}

export function buildSanitizedStreamFragment(rawMarkdown, cursorEl, options) {
  var doc = document;
  var htmlString = renderStreamingMarkdown(rawMarkdown, options);
  var tmpl = doc.createElement("template");
  tmpl.innerHTML = htmlString;

  var cleanFrag = doc.createDocumentFragment();
  var sourceNodes = tmpl.content.childNodes;
  for (var i = 0; i < sourceNodes.length; i += 1) {
    var cleaned = sanitizeNode(sourceNodes[i], doc);
    if (cleaned) {
      cleanFrag.appendChild(cleaned);
    }
  }

  if (cursorEl) {
    var host = findCursorHost(cleanFrag);
    if (host) {
      host.appendChild(cursorEl);
    } else {
      cleanFrag.appendChild(cursorEl);
    }
  }
  return cleanFrag;
}

function findCursorHost(root) {
  var lastEl = root.lastElementChild;
  if (!lastEl) {
    return null;
  }
  var tag = lastEl.tagName.toLowerCase();
  if (tag === "p" || /^h[1-6]$/.test(tag)) {
    return lastEl;
  }
  if (tag === "ul" || tag === "ol") {
    return lastEl.lastElementChild || lastEl;
  }
  if (tag === "blockquote") {
    return lastEl.lastElementChild || lastEl;
  }
  if (tag === "pre") {
    return lastEl.querySelector("code") || lastEl;
  }
  if (tag === "div" && lastEl.classList.contains("doc-table-wrap")) {
    var cells = lastEl.querySelectorAll("td, th");
    if (cells.length > 0) {
      return cells[cells.length - 1];
    }
  }
  return lastEl;
}

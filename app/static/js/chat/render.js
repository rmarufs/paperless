import {
  DESKTOP_SIDE_MIN_WIDTH,
  countDistinctFiles,
  getActiveViewerTarget,
  isEnglishOne,
  isNotInFilesMessage,
  isRussianOne,
  saveMobileScroll,
  splitCitationLabel,
  writeSideState,
} from "./utils.js";

export function createChatRenderer(ctx) {
  var mode = ctx.mode;
  var lang = ctx.lang;
  var tr = ctx.tr;
  var state = ctx.state;
  var msgsEl = ctx.msgsEl;
  var inputEl = ctx.inputEl;
  var updateInputControls = ctx.updateInputControls;
  var scrollToBottom = ctx.scrollToBottom;
  var onRetry = ctx.onRetry;

  function formatSearchedFiles(count) {
    var one = lang === "en" ? isEnglishOne(count) : isRussianOne(count);
    return tr(one ? "chat.status.searched_one" : "chat.status.searched_many", {
      count: count,
    });
  }

  function buildSourceUrl(cit) {
    var params = new URLSearchParams();
    if (cit.chunk_id) {
      params.set("chunk", cit.chunk_id);
    }
    params.set("from", "chat");
    if (state.chatId) {
      params.set("chat", state.chatId);
    }
    return "/files/" + encodeURIComponent(cit.file_id) + "?" + params.toString();
  }

  function highlightActiveSourceCards() {
    if (!msgsEl) {
      return;
    }
    var target = getActiveViewerTarget();
    var cards = msgsEl.querySelectorAll(".src[data-file-id][data-chunk-id]");
    for (var i = 0; i < cards.length; i += 1) {
      var card = cards[i];
      var isMatch =
        Boolean(target.fileId) &&
        card.getAttribute("data-file-id") === target.fileId &&
        Boolean(target.chunks[card.getAttribute("data-chunk-id")]);
      card.classList.toggle("on", isMatch);
    }
  }

  function openCitation(cit, clickedCard) {
    if (!cit || cit.unavailable || !cit.file_id || !cit.chunk_id) {
      return;
    }
    var targetUrl = buildSourceUrl(cit);
    var isDesktopSide = window.innerWidth >= DESKTOP_SIDE_MIN_WIDTH;

    if (mode === "full") {
      if (isDesktopSide) {
        writeSideState(true, state.chatId);
      } else if (msgsEl && state.chatId) {
        saveMobileScroll(state.chatId, msgsEl.scrollTop);
      }
      window.location.href = targetUrl;
      return;
    }

    // Panel mode: keep panel open and switch document.
    writeSideState(true, state.chatId);
    if (msgsEl) {
      msgsEl.querySelectorAll(".src.on").forEach(function (el) {
        el.classList.remove("on");
      });
    }
    if (clickedCard) {
      clickedCard.classList.add("on");
    }

    var active = getActiveViewerTarget();
    var targetRow = cit.row !== undefined && cit.row !== null ? String(cit.row) : null;
    if (
      active.fileId === cit.file_id &&
      active.chunks[cit.chunk_id] &&
      active.row === targetRow
    ) {
      var mark = document.querySelector("mark.hl");
      if (mark) {
        mark.scrollIntoView({ behavior: "smooth", block: "center" });
        return;
      }
    }
    window.location.href = targetUrl;
  }

  function createPendingElement(text) {
    var pendingEl = document.createElement("div");
    pendingEl.className = "chat-pending";
    pendingEl.setAttribute("role", "status");
    pendingEl.setAttribute("aria-live", "polite");

    var dotsEl = document.createElement("span");
    dotsEl.className = "chat-pending-dots";
    dotsEl.setAttribute("aria-hidden", "true");
    for (var i = 0; i < 3; i += 1) {
      dotsEl.appendChild(document.createElement("span"));
    }

    var labelEl = document.createElement("span");
    labelEl.className = "chat-pending-text";
    labelEl.textContent = text;

    pendingEl.appendChild(dotsEl);
    pendingEl.appendChild(labelEl);
    return {
      el: pendingEl,
      textEl: labelEl,
    };
  }

  function createStatusElement(text, isSearching) {
    var statusEl = document.createElement("div");
    statusEl.className = "chat-status" + (isSearching ? " is-searching" : "");
    var dot = document.createElement("span");
    dot.className = "dot";
    dot.setAttribute("aria-hidden", "true");
    var label = document.createElement("span");
    label.textContent = text;
    statusEl.appendChild(dot);
    statusEl.appendChild(label);
    return statusEl;
  }

  function buildSourcesContainer(citations) {
    var listEl = document.createElement("div");
    listEl.className = "srcs";
    var active = getActiveViewerTarget();

    for (var i = 0; i < citations.length; i += 1) {
      var cit = citations[i];
      var parts = splitCitationLabel(cit.label);
      var isUnavailable = Boolean(cit.unavailable || !cit.file_id || !cit.chunk_id);
      var cardEl = document.createElement(isUnavailable ? "div" : "button");
      if (!isUnavailable) {
        cardEl.type = "button";
      }
      cardEl.className = "src" + (isUnavailable ? " is-unavailable" : "");
      cardEl.setAttribute("data-citation-pos", String(cit.position));

      if (!isUnavailable) {
        cardEl.setAttribute("data-file-id", cit.file_id);
        cardEl.setAttribute("data-chunk-id", cit.chunk_id);
        if (active.fileId === cit.file_id && active.chunks[cit.chunk_id]) {
          cardEl.classList.add("on");
        }
        (function (citationObj, btnEl) {
          btnEl.addEventListener("click", function () {
            openCitation(citationObj, btnEl);
          });
        })(cit, cardEl);
      } else {
        cardEl.setAttribute("aria-disabled", "true");
      }

      var numEl = document.createElement("span");
      numEl.className = "n";
      numEl.textContent = String(cit.position);

      var txEl = document.createElement("span");
      txEl.className = "tx";

      var fnEl = document.createElement("span");
      fnEl.className = "fn";
      fnEl.textContent = parts.fn || cit.label;

      var locEl = document.createElement("span");
      locEl.className = "loc";
      locEl.textContent = isUnavailable
        ? tr("chat.citation.unavailable")
        : parts.loc;

      txEl.appendChild(fnEl);
      if (locEl.textContent) {
        txEl.appendChild(locEl);
      }
      cardEl.appendChild(numEl);
      cardEl.appendChild(txEl);
      listEl.appendChild(cardEl);
    }

    return listEl;
  }

  function wireInlineCitations(containerEl, citations, srcsEl) {
    var byPos = Object.create(null);
    for (var i = 0; i < citations.length; i += 1) {
      byPos[String(citations[i].position)] = citations[i];
    }
    containerEl.querySelectorAll("button.ref[data-citation-pos]").forEach(function (btn) {
      var pos = btn.getAttribute("data-citation-pos");
      var cit = byPos[pos];
      if (!cit || cit.unavailable || !cit.file_id || !cit.chunk_id) {
        btn.disabled = true;
        btn.classList.add("is-unavailable");
        return;
      }
      btn.addEventListener("click", function () {
        var card = srcsEl
          ? srcsEl.querySelector('.src[data-citation-pos="' + pos + '"]')
          : null;
        openCitation(cit, card);
      });
    });
  }

  function appendUserBubble(text) {
    var qEl = document.createElement("div");
    qEl.className = "q";
    qEl.textContent = text;
    msgsEl.appendChild(qEl);
    return qEl;
  }

  function renderCompletedAssistantTurn(turnEl, payload, animateSources) {
    turnEl.textContent = "";
    var citations = Array.isArray(payload.citations) ? payload.citations : [];
    var content = String(payload.content || "");
    var safeHtml = String(payload.html || "");

    if (isNotInFilesMessage(content, citations)) {
      var noneEl = document.createElement("div");
      noneEl.className = "none";
      noneEl.textContent = content;
      turnEl.appendChild(noneEl);
      return;
    }

    var fileCount = countDistinctFiles(citations);
    if (fileCount > 0) {
      turnEl.appendChild(createStatusElement(formatSearchedFiles(fileCount), false));
    }

    var answerEl = document.createElement("div");
    answerEl.className = "a";

    var contentEl = document.createElement("div");
    contentEl.className = "a-content";
    if (safeHtml) {
      contentEl.innerHTML = safeHtml;
    } else {
      contentEl.textContent = content;
    }
    answerEl.appendChild(contentEl);

    var srcsEl = null;
    if (citations.length > 0) {
      srcsEl = buildSourcesContainer(citations);
      if (animateSources) {
        srcsEl.classList.add("is-entering");
      }
      answerEl.appendChild(srcsEl);
      wireInlineCitations(contentEl, citations, srcsEl);
    }

    turnEl.appendChild(answerEl);
  }

  function clearFailedTurn() {
    if (!state.lastFailedTurn) {
      return;
    }
    if (state.lastFailedTurn.turnEl && state.lastFailedTurn.turnEl.parentNode) {
      state.lastFailedTurn.turnEl.parentNode.removeChild(state.lastFailedTurn.turnEl);
    }
    if (state.lastFailedTurn.userBubbleEl && state.lastFailedTurn.userBubbleEl.parentNode) {
      state.lastFailedTurn.userBubbleEl.parentNode.removeChild(
        state.lastFailedTurn.userBubbleEl
      );
    }
    state.lastFailedTurn = null;
  }

  function renderErrorBlock(turnEl, userBubbleEl, questionText, messageText, canRetry) {
    turnEl.textContent = "";
    var errEl = document.createElement("div");
    errEl.className = "chat-err";
    errEl.setAttribute("role", "alert");

    var pEl = document.createElement("p");
    pEl.className = "chat-err-text";
    pEl.textContent = messageText;
    errEl.appendChild(pEl);

    if (canRetry) {
      var retryBtn = document.createElement("button");
      retryBtn.type = "button";
      retryBtn.className = "btn-retry";
      retryBtn.textContent = tr("chat.btn.retry");
      retryBtn.addEventListener("click", function () {
        if (state.isStreaming) {
          return;
        }
        clearFailedTurn();
        onRetry(questionText);
      });
      errEl.appendChild(retryBtn);
    }

    turnEl.appendChild(errEl);
    state.lastFailedTurn = {
      userBubbleEl: userBubbleEl,
      turnEl: turnEl,
      text: questionText,
    };

    if (inputEl) {
      inputEl.value = questionText;
      updateInputControls();
      inputEl.focus();
    }
    scrollToBottom(false);
  }

  return {
    buildSourceUrl: buildSourceUrl,
    highlightActiveSourceCards: highlightActiveSourceCards,
    openCitation: openCitation,
    createPendingElement: createPendingElement,
    createStatusElement: createStatusElement,
    buildSourcesContainer: buildSourcesContainer,
    wireInlineCitations: wireInlineCitations,
    appendUserBubble: appendUserBubble,
    renderCompletedAssistantTurn: renderCompletedAssistantTurn,
    renderErrorBlock: renderErrorBlock,
    clearFailedTurn: clearFailedTurn,
  };
}

import {
  DESKTOP_SIDE_MIN_WIDTH,
  countDistinctFiles,
  getActiveViewerTarget,
  groupCitationsByFile,
  isEnglishOne,
  isNotInFilesMessage,
  isRussianOne,
  saveMobileScroll,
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

  function hasValidHighlightSpan(cit) {
    return (
      cit &&
      typeof cit.hl_start === "number" &&
      typeof cit.hl_end === "number" &&
      cit.hl_start >= 0 &&
      cit.hl_end > cit.hl_start
    );
  }

  function buildSourceUrl(cit, messageId) {
    var params = new URLSearchParams();
    if (messageId) {
      params.set("msg", messageId);
    } else {
      if (cit.chunk_id) {
        params.set("chunk", cit.chunk_id);
      }
      if (hasValidHighlightSpan(cit)) {
        params.set("hl_start", String(cit.hl_start));
        params.set("hl_end", String(cit.hl_end));
      }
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
    var cards = msgsEl.querySelectorAll(".src[data-file-id]");
    for (var i = 0; i < cards.length; i += 1) {
      var card = cards[i];
      var cardFileId = card.getAttribute("data-file-id");
      var cardMsgId = card.getAttribute("data-msg-id");
      var cardChunkId = card.getAttribute("data-chunk-id");
      var cardHlStart = card.getAttribute("data-hl-start");
      var cardHlEnd = card.getAttribute("data-hl-end");
      var isMatch = false;
      if (target.fileId && cardFileId === target.fileId) {
        if (target.msg && cardMsgId) {
          isMatch = cardMsgId === target.msg;
        } else if (cardChunkId && target.chunks[cardChunkId]) {
          isMatch = cardHlStart === target.hlStart && cardHlEnd === target.hlEnd;
        }
      }
      card.classList.toggle("on", isMatch);
    }
  }

  function openCitation(cit, clickedCard, messageId) {
    if (!cit || cit.unavailable || !cit.file_id || !cit.chunk_id) {
      return;
    }
    var targetUrl = buildSourceUrl(cit, messageId);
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
    var isSameTarget = false;
    if (active.fileId === cit.file_id) {
      if (messageId) {
        isSameTarget = active.msg === messageId;
      } else {
        var targetRow = cit.row !== undefined && cit.row !== null ? String(cit.row) : null;
        var targetHlStart = hasValidHighlightSpan(cit) ? String(cit.hl_start) : null;
        var targetHlEnd = hasValidHighlightSpan(cit) ? String(cit.hl_end) : null;
        isSameTarget =
          Boolean(active.chunks[cit.chunk_id]) &&
          active.row === targetRow &&
          active.hlStart === targetHlStart &&
          active.hlEnd === targetHlEnd;
      }
    }
    if (isSameTarget) {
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

  function buildSourcesContainer(citations, messageId) {
    var listEl = document.createElement("div");
    listEl.className = "srcs";
    var active = getActiveViewerTarget();
    var groups = groupCitationsByFile(citations);

    for (var i = 0; i < groups.length; i += 1) {
      var group = groups[i];
      var cit = group.firstCitation;
      var isUnavailable = group.unavailable;
      var cardEl = document.createElement(isUnavailable ? "div" : "button");
      if (!isUnavailable) {
        cardEl.type = "button";
      }
      cardEl.className = "src" + (isUnavailable ? " is-unavailable" : "");
      cardEl.setAttribute("data-citation-pos", String(group.positions[0]));

      if (!isUnavailable) {
        cardEl.setAttribute("data-file-id", group.file_id);
        if (messageId) {
          cardEl.setAttribute("data-msg-id", messageId);
        } else {
          cardEl.setAttribute("data-chunk-id", group.chunk_id);
          var cardHlStart = hasValidHighlightSpan(cit) ? String(cit.hl_start) : null;
          var cardHlEnd = hasValidHighlightSpan(cit) ? String(cit.hl_end) : null;
          if (cardHlStart !== null && cardHlEnd !== null) {
            cardEl.setAttribute("data-hl-start", cardHlStart);
            cardEl.setAttribute("data-hl-end", cardHlEnd);
          }
        }
        var isActive =
          active.fileId === group.file_id &&
          (messageId
            ? active.msg === messageId
            : Boolean(active.chunks[group.chunk_id]));
        if (isActive) {
          cardEl.classList.add("on");
        }
        (function (citationObj, btnEl, msgId) {
          btnEl.addEventListener("click", function () {
            openCitation(citationObj, btnEl, msgId);
          });
        })(cit, cardEl, messageId);
      } else {
        cardEl.setAttribute("aria-disabled", "true");
      }

      var numEl = document.createElement("span");
      numEl.className = "n";
      numEl.textContent = String(group.index);

      var txEl = document.createElement("span");
      txEl.className = "tx";

      var fnEl = document.createElement("span");
      fnEl.className = "fn";
      fnEl.textContent = group.fn || cit.label;

      var locEl = document.createElement("span");
      locEl.className = "loc";
      locEl.textContent = isUnavailable
        ? tr("chat.citation.unavailable")
        : group.loc;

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

  function wireInlineCitations(containerEl, citations, srcsEl, messageId) {
    var byPos = Object.create(null);
    for (var i = 0; i < citations.length; i += 1) {
      var candidate = citations[i];
      var key = String(candidate.position);
      if (
        !byPos[key] ||
        ((byPos[key].unavailable || !byPos[key].file_id || !byPos[key].chunk_id) &&
          !candidate.unavailable &&
          candidate.file_id &&
          candidate.chunk_id)
      ) {
        byPos[key] = candidate;
      }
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
        var card = null;
        if (srcsEl && cit.file_id) {
          card = srcsEl.querySelector('.src[data-file-id="' + cit.file_id + '"]');
        }
        openCitation(cit, card, messageId);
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

    var messageId = payload.id || payload.message_id || null;
    var srcsEl = null;
    if (citations.length > 0) {
      srcsEl = buildSourcesContainer(citations, messageId);
      if (animateSources) {
        srcsEl.classList.add("is-entering");
      }
      answerEl.appendChild(srcsEl);
      wireInlineCitations(contentEl, citations, srcsEl, messageId);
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

  function renderErrorBlock(
    turnEl,
    userBubbleEl,
    questionText,
    messageText,
    canRetry,
    showRegister
  ) {
    turnEl.textContent = "";
    var errEl = document.createElement("div");
    errEl.className = "chat-err";
    errEl.setAttribute("role", "alert");

    var pEl = document.createElement("p");
    pEl.className = "chat-err-text";
    pEl.textContent = messageText;
    errEl.appendChild(pEl);

    if (showRegister) {
      var registerLink = document.createElement("a");
      registerLink.href = "/register";
      registerLink.className = "btn-register-cta";
      registerLink.textContent = tr("chat.btn.register");
      errEl.appendChild(registerLink);
    }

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

import { buildSanitizedStreamFragment } from "./markdown.js";
import {
  MAX_CHARS,
  getCookie,
  getLang,
  prefersReducedMotion,
  writeSideState,
} from "./utils.js";

export function parseSseChunk(buffer, onEvent) {
  var normalized = buffer.replace(/\r\n/g, "\n");
  var parts = normalized.split("\n\n");
  var remainder = parts.pop();

  for (var i = 0; i < parts.length; i += 1) {
    var block = parts[i].trim();
    if (!block) {
      continue;
    }
    var eventName = "message";
    var dataLines = [];
    var lines = block.split("\n");
    for (var j = 0; j < lines.length; j += 1) {
      var line = lines[j];
      if (!line || line.charAt(0) === ":") {
        continue;
      }
      if (line.indexOf("event:") === 0) {
        eventName = line.slice(6).trim();
      } else if (line.indexOf("data:") === 0) {
        dataLines.push(line.slice(5).trimStart());
      }
    }
    if (dataLines.length > 0) {
      var rawData = dataLines.join("\n");
      try {
        onEvent(eventName, JSON.parse(rawData));
      } catch (_err) {
        // Ignore malformed JSON frame.
      }
    }
  }
  return remainder;
}

export function createChatStreamer(ctx) {
  var mode = ctx.mode;
  var tr = ctx.tr;
  var state = ctx.state;
  var msgsEl = ctx.msgsEl;
  var inputEl = ctx.inputEl;
  var setMessagesVisible = ctx.setMessagesVisible;
  var updateInputControls = ctx.updateInputControls;
  var scrollToBottom = ctx.scrollToBottom;
  var updateHeader = ctx.updateHeader;
  var updatePlaceholder = ctx.updatePlaceholder;
  var fetchQuota = ctx.fetchQuota;
  var renderer = ctx.renderer;

  function stopActiveStream() {
    if (typeof state.stopTypewriter === "function") {
      state.stopTypewriter();
    }
    if (state.abortController) {
      state.abortController.abort();
    }
  }

  function sendQuestion(rawText) {
    var text = String(rawText || "").trim();
    if (!text || text.length > MAX_CHARS || state.isStreaming) {
      return;
    }

    var BASE_TYPEWRITER_CPS = 60;
    var MAX_TYPEWRITER_LAG_SEC = 1.5;
    var RENDER_THROTTLE_MS = 65;
    var reducedMotion = prefersReducedMotion();
    var tableAriaLabel = getLang() === "en" ? "Document table" : "Таблица документа";

    renderer.clearFailedTurn();
    window.dispatchEvent(new CustomEvent("paperless:guest-action"));
    setMessagesVisible(true);
    state.autoScroll = true;
    state.isStreaming = true;
    var abortController = new AbortController();
    state.abortController = abortController;

    if (inputEl) {
      inputEl.value = "";
    }
    updateInputControls();

    var userBubbleEl = renderer.appendUserBubble(text);
    var turnEl = document.createElement("div");
    turnEl.className = "chat-turn";

    var pending = renderer.createPendingElement(tr("chat.status.thinking"));
    var pendingHideTimer = null;
    var hasReceivedDelta = false;
    turnEl.appendChild(pending.el);

    var answerEl = document.createElement("div");
    answerEl.className = "a";
    answerEl.hidden = true;
    var streamContentEl = document.createElement("div");
    streamContentEl.className = "a-content is-streaming";
    var cursorEl = null;
    if (!reducedMotion) {
      cursorEl = document.createElement("span");
      cursorEl.className = "stream-cursor";
      cursorEl.setAttribute("aria-hidden", "true");
      streamContentEl.appendChild(cursorEl);
    }
    answerEl.appendChild(streamContentEl);
    turnEl.appendChild(answerEl);
    msgsEl.appendChild(turnEl);
    scrollToBottom(true);

    var queuedText = "";
    var displayedCount = 0;
    var renderedCount = -1;
    var lastRenderTs = 0;
    var carry = 0;
    var rafId = null;
    var lastFrameTs = 0;
    var donePayload = null;
    var finished = false;
    var finalized = false;
    var stopped = false;
    var hadError = false;
    var createdChatId = state.chatId;

    function paintStreamingMarkdown(nowTs, forcePaint) {
      if (renderedCount === displayedCount) {
        return;
      }
      if (!forcePaint && lastRenderTs > 0 && nowTs - lastRenderTs < RENDER_THROTTLE_MS) {
        return;
      }
      lastRenderTs = nowTs;
      renderedCount = displayedCount;

      var wasAutoScroll = state.autoScroll;
      var savedScrollTop = msgsEl ? msgsEl.scrollTop : 0;
      var activeCursor = !finalized && !stopped ? cursorEl : null;
      var frag = buildSanitizedStreamFragment(
        queuedText.slice(0, displayedCount),
        activeCursor,
        { tableAriaLabel: tableAriaLabel }
      );
      streamContentEl.replaceChildren(frag);

      if (wasAutoScroll) {
        scrollToBottom(false);
      } else if (msgsEl) {
        msgsEl.scrollTop = savedScrollTop;
      }
    }

    function dismissPending(immediate) {
      if (pendingHideTimer !== null) {
        window.clearTimeout(pendingHideTimer);
        pendingHideTimer = null;
      }
      if (!pending.el || !pending.el.parentNode) {
        return;
      }
      if (immediate || reducedMotion) {
        pending.el.parentNode.removeChild(pending.el);
        return;
      }
      pending.el.classList.add("is-hiding");
      pendingHideTimer = window.setTimeout(function () {
        pendingHideTimer = null;
        if (pending.el && pending.el.parentNode) {
          pending.el.parentNode.removeChild(pending.el);
        }
      }, 170);
    }

    function clearCursorAndRaf() {
      dismissPending(true);
      if (rafId !== null) {
        window.cancelAnimationFrame(rafId);
        rafId = null;
      }
      if (cursorEl && cursorEl.parentNode) {
        cursorEl.parentNode.removeChild(cursorEl);
      }
    }

    function finishStreamState() {
      state.isStreaming = false;
      state.abortController = null;
      state.stopTypewriter = null;
      updateInputControls();
    }

    function finalizeCompletedTurn(payload) {
      if (finalized || stopped) {
        return;
      }
      finalized = true;
      clearCursorAndRaf();

      state.chatId = payload.chat_id || createdChatId;
      state.hasMessages = true;
      state.updatedAt = new Date().toISOString();

      renderer.renderCompletedAssistantTurn(turnEl, payload, !reducedMotion);
      updateHeader();
      updatePlaceholder();

      if (mode === "full" && state.chatId) {
        var nextPath = "/chat/" + encodeURIComponent(state.chatId);
        if (window.location.pathname !== nextPath) {
          window.history.replaceState(null, "", nextPath);
        }
      } else if (mode === "panel") {
        writeSideState(true, state.chatId);
      }

      scrollToBottom(false);
      fetchQuota();
      finishStreamState();
    }

    function stepTypewriter(ts) {
      rafId = null;
      if (stopped || finalized) {
        return;
      }
      if (lastFrameTs === 0) {
        lastFrameTs = ts;
      }
      var dt = Math.min(0.05, Math.max(0.004, (ts - lastFrameTs) / 1000));
      lastFrameTs = ts;

      var backlog = queuedText.length - displayedCount;
      if (backlog > 0) {
        var rate = Math.max(BASE_TYPEWRITER_CPS, backlog / MAX_TYPEWRITER_LAG_SEC);
        carry += rate * dt;
        var take = Math.min(backlog, Math.floor(carry));
        if (take > 0) {
          carry -= take;
          var nextCount = displayedCount + take;
          var lastCode = queuedText.charCodeAt(nextCount - 1);
          if (lastCode >= 0xd800 && lastCode <= 0xdbff && nextCount < queuedText.length) {
            nextCount += 1;
          }
          displayedCount = nextCount;
          paintStreamingMarkdown(ts, displayedCount >= queuedText.length);
        }
      } else if (renderedCount !== displayedCount) {
        paintStreamingMarkdown(ts, true);
      }

      if (displayedCount < queuedText.length) {
        rafId = window.requestAnimationFrame(stepTypewriter);
      } else if (donePayload !== null) {
        finalizeCompletedTurn(donePayload);
      }
    }

    function scheduleTypewriter() {
      if (stopped || finalized || rafId !== null) {
        return;
      }
      lastFrameTs = 0;
      rafId = window.requestAnimationFrame(stepTypewriter);
    }

    state.stopTypewriter = function () {
      if (donePayload !== null && !finalized) {
        finalizeCompletedTurn(donePayload);
        stopped = true;
        return;
      }
      stopped = true;
      clearCursorAndRaf();
      if (finished && !finalized) {
        finalized = true;
        streamContentEl.classList.remove("is-streaming");
        finishStreamState();
      }
    };

    var csrf = getCookie("csrf_token");
    fetch("/api/chats/messages", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "text/event-stream",
        "X-CSRF-Token": csrf,
      },
      body: JSON.stringify({
        chat_id: state.chatId,
        text: text,
      }),
      signal: abortController.signal,
    })
      .then(function (resp) {
        if (!resp.ok) {
          return resp
            .json()
            .catch(function () {
              return {};
            })
            .then(function (body) {
              var code = body && body.code ? body.code : "";
              var detail =
                (body && body.detail) ||
                (resp.status === 429
                  ? tr("chat.error.daily_limit_exceeded")
                  : resp.status === 409
                  ? tr("chat.error.chat_in_progress")
                  : tr("chat.error.unavailable"));
              var isGuestLimit =
                code === "guest_session_limit_exceeded" ||
                code === "guest_daily_limit_exceeded" ||
                code === "guest_chat_limit_exceeded";
              var canRetry =
                resp.status !== 429 &&
                code !== "daily_limit_exceeded" &&
                !isGuestLimit;
              hadError = true;
              clearCursorAndRaf();
              renderer.renderErrorBlock(
                turnEl,
                userBubbleEl,
                text,
                detail,
                canRetry,
                isGuestLimit
              );
              return null;
            });
        }

        if (!resp.body || !resp.body.getReader) {
          hadError = true;
          clearCursorAndRaf();
          renderer.renderErrorBlock(
            turnEl,
            userBubbleEl,
            text,
            tr("chat.error.stream_interrupted"),
            true
          );
          return null;
        }

        var reader = resp.body.getReader();
        var decoder = new TextDecoder("utf-8");
        var buffer = "";

        function handleEvent(eventName, payload) {
          if (stopped) {
            return;
          }
          if (eventName === "chat" && payload) {
            createdChatId = payload.chat_id || createdChatId;
            if (!state.title && payload.title) {
              state.title = payload.title;
            }
            state.updatedAt = new Date().toISOString();
            updateHeader();
          } else if (eventName === "status" && payload) {
            var statusText =
              payload.text ||
              tr("chat.status.searching", {
                query: payload.query || "",
              });
            if (pending.el && pending.el.parentNode && !hasReceivedDelta) {
              pending.textEl.textContent = statusText;
            }
            scrollToBottom(false);
          } else if (eventName === "delta" && payload && typeof payload.text === "string") {
            if (!hasReceivedDelta) {
              hasReceivedDelta = true;
              dismissPending(false);
              answerEl.hidden = false;
            }
            queuedText += payload.text;
            if (reducedMotion) {
              displayedCount = queuedText.length;
              paintStreamingMarkdown(
                typeof performance !== "undefined" ? performance.now() : Date.now(),
                false
              );
            } else {
              scheduleTypewriter();
            }
          } else if (eventName === "done" && payload) {
            finished = true;
            donePayload = payload;
            if (payload.chat_id) {
              state.chatId = payload.chat_id;
              if (mode === "panel") {
                writeSideState(true, state.chatId);
              }
            }
            if (reducedMotion || displayedCount >= queuedText.length) {
              finalizeCompletedTurn(payload);
            } else {
              scheduleTypewriter();
            }
          } else if (eventName === "error" && payload) {
            hadError = true;
            clearCursorAndRaf();
            var errCode = payload.code || "";
            var errDetail = payload.detail || tr("chat.error.unavailable");
            var isGuestErr =
              errCode === "guest_session_limit_exceeded" ||
              errCode === "guest_daily_limit_exceeded" ||
              errCode === "guest_chat_limit_exceeded";
            var allowRetry = errCode !== "daily_limit_exceeded" && !isGuestErr;
            renderer.renderErrorBlock(
              turnEl,
              userBubbleEl,
              text,
              errDetail,
              allowRetry,
              isGuestErr
            );
          }
        }

        function pump() {
          return reader.read().then(function (chunk) {
            if (chunk.done) {
              buffer += decoder.decode();
              if (buffer.trim()) {
                parseSseChunk(buffer + "\n\n", handleEvent);
              }
              if (!finished && !hadError && !stopped) {
                hadError = true;
                clearCursorAndRaf();
                renderer.renderErrorBlock(
                  turnEl,
                  userBubbleEl,
                  text,
                  tr("chat.error.stream_interrupted"),
                  true
                );
              }
              return;
            }
            buffer += decoder.decode(chunk.value, { stream: true });
            buffer = parseSseChunk(buffer, handleEvent);
            return pump();
          });
        }

        return pump();
      })
      .catch(function (err) {
        clearCursorAndRaf();
        if (err && err.name === "AbortError") {
          if (!finished) {
            if (turnEl.parentNode) {
              turnEl.parentNode.removeChild(turnEl);
            }
            if (userBubbleEl.parentNode) {
              userBubbleEl.parentNode.removeChild(userBubbleEl);
            }
            if (!state.hasMessages) {
              state.title = null;
              state.updatedAt = null;
              setMessagesVisible(false);
              updateHeader();
            }
          }
          return;
        }
        hadError = true;
        renderer.renderErrorBlock(turnEl, userBubbleEl, text, tr("chat.error.network"), true);
      })
      .finally(function () {
        if (hadError || stopped || finalized || !finished) {
          clearCursorAndRaf();
          finishStreamState();
        }
      });
  }

  return {
    sendQuestion: sendQuestion,
    stopActiveStream: stopActiveStream,
  };
}

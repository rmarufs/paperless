(function () {
  "use strict";

  var shellEl = document.getElementById("viewer-shell");
  if (!shellEl) {
    return;
  }

  var stateEl = document.getElementById("viewer-state");
  var i18nEl = document.getElementById("viewer-i18n");
  var state = {};
  var I18N = {};

  if (stateEl && stateEl.textContent) {
    try {
      state = JSON.parse(stateEl.textContent);
    } catch (_err) {
      state = {};
    }
  }
  if (i18nEl && i18nEl.textContent) {
    try {
      I18N = JSON.parse(i18nEl.textContent);
    } catch (_err) {
      I18N = {};
    }
  }

  function t(key, vars) {
    var text = Object.prototype.hasOwnProperty.call(I18N, key) ? I18N[key] : key;
    if (vars) {
      Object.keys(vars).forEach(function (name) {
        text = text.replace(new RegExp("\\{" + name + "\\}", "g"), String(vars[name]));
      });
    }
    return text;
  }

  var docEl = document.getElementById("viewer-doc");
  var locationEl = document.getElementById("viewer-location");
  var desktopFragBtn = document.getElementById("viewer-desktop-frag");
  var mobileFragBtn = document.getElementById("viewer-mobile-frag");
  var tocOpenBtn = document.getElementById("viewer-toc-open");
  var tocDialog = document.getElementById("viewer-toc-dialog");
  var tocCloseBtn = document.getElementById("viewer-toc-close");

  var fragments = Array.isArray(state.fragments) ? state.fragments : [];
  var outline = Array.isArray(state.outline) ? state.outline : [];
  var chunkIds = Array.isArray(state.chunkIds) ? state.chunkIds : [];
  var totalParts = typeof state.totalParts === "number" ? state.totalParts : 1;
  var initialPart = typeof state.initialPart === "number" ? state.initialPart : 0;

  var activeFragmentIndex = 0;
  var currentPage = state.initialPage;
  var currentSheet = state.initialSheet;
  var loadingPromises = {};
  var scrollRafPending = false;
  var suppressScrollSyncUntil = 0;

  function updateHeaderLocation() {
    if (locationEl) {
      if (state.totalPages !== null && state.totalPages !== undefined && currentPage) {
        locationEl.textContent = t("viewer.page_of", {
          page: currentPage,
          total: state.totalPages,
        });
        locationEl.hidden = false;
      } else if (currentSheet) {
        locationEl.textContent = t("viewer.sheet_label", {
          sheet: currentSheet,
        });
        locationEl.hidden = false;
      }
    }

    if (fragments.length > 0) {
      var hasLoc = Boolean(
        (state.totalPages !== null && state.totalPages !== undefined && currentPage) || currentSheet
      );
      var currentNum = activeFragmentIndex + 1;
      if (desktopFragBtn) {
        desktopFragBtn.textContent = t(
          hasLoc ? "viewer.fragment_of" : "viewer.fragment_of_cap",
          { current: currentNum, total: fragments.length }
        );
      }
      if (mobileFragBtn) {
        mobileFragBtn.textContent = t("viewer.fragment_of_cap", {
          current: currentNum,
          total: fragments.length,
        });
      }
    }
  }

  function setActiveTocAnchor(anchorId) {
    if (!anchorId) {
      return;
    }
    var buttons = document.querySelectorAll(".toc-item[data-anchor]");
    buttons.forEach(function (btn) {
      if (btn.getAttribute("data-anchor") === anchorId) {
        btn.classList.add("on");
        btn.setAttribute("aria-current", "location");
      } else {
        btn.classList.remove("on");
        btn.removeAttribute("aria-current");
      }
    });
  }

  function getPartSlot(partIndex) {
    if (!docEl) {
      return null;
    }
    return docEl.querySelector('.doc-part-slot[data-part="' + partIndex + '"]');
  }

  function buildPartUrl(partIndex) {
    var params = new URLSearchParams();
    params.set("part", String(partIndex));
    if (state.messageId) {
      params.set("msg", state.messageId);
    } else {
      chunkIds.forEach(function (cid) {
        params.append("chunk", cid);
      });
      if (
        typeof state.hlStart === "number" &&
        typeof state.hlEnd === "number" &&
        state.hlStart >= 0 &&
        state.hlEnd > state.hlStart
      ) {
        params.set("hl_start", String(state.hlStart));
        params.set("hl_end", String(state.hlEnd));
      }
    }
    return "/api/files/" + encodeURIComponent(state.fileId) + "/content?" + params.toString();
  }

  function ensurePartLoaded(partIndex) {
    if (partIndex < 0 || partIndex >= totalParts) {
      return Promise.resolve();
    }
    var slot = getPartSlot(partIndex);
    if (!slot || slot.getAttribute("data-loaded") === "true") {
      return Promise.resolve();
    }
    if (loadingPromises[partIndex]) {
      return loadingPromises[partIndex];
    }

    var loadingNote = document.createElement("div");
    loadingNote.className = "doc-part-loading";
    loadingNote.textContent = t("viewer.loading_part");
    slot.innerHTML = "";
    slot.appendChild(loadingNote);

    var promise = fetch(buildPartUrl(partIndex))
      .then(function (resp) {
        if (!resp.ok) {
          throw new Error("Failed to load part " + partIndex);
        }
        return resp.json();
      })
      .then(function (data) {
        var rectBefore = slot.getBoundingClientRect();
        var heightBefore = slot.offsetHeight;
        var isAboveViewport = rectBefore.bottom <= 0;

        slot.innerHTML = data.html || "";
        slot.setAttribute("data-loaded", "true");

        if (isAboveViewport) {
          var delta = slot.offsetHeight - heightBefore;
          if (delta !== 0) {
            window.scrollBy(0, delta);
          }
        }

        if (fragments.length > 0) {
          applyActiveHighlightClass();
        }
      })
      .catch(function () {
        slot.innerHTML = "";
      })
      .finally(function () {
        delete loadingPromises[partIndex];
      });

    loadingPromises[partIndex] = promise;
    return promise;
  }

  function findMarksForFragment(fragIndex) {
    if (!docEl) {
      return [];
    }
    var selector = 'mark.hl[data-hl-indices~="' + fragIndex + '"]';
    return Array.prototype.slice.call(docEl.querySelectorAll(selector));
  }

  function applyActiveHighlightClass() {
    if (!docEl) {
      return;
    }
    docEl.querySelectorAll("mark.hl.is-active").forEach(function (el) {
      el.classList.remove("is-active");
    });
    var activeMarks = findMarksForFragment(activeFragmentIndex);
    activeMarks.forEach(function (el) {
      el.classList.add("is-active");
    });
  }

  async function scrollToFragment(fragIndex, behavior) {
    if (fragments.length === 0) {
      return;
    }
    var normalized = ((fragIndex % fragments.length) + fragments.length) % fragments.length;
    var frag = fragments[normalized];
    activeFragmentIndex = normalized;

    await ensurePartLoaded(frag.part);
    applyActiveHighlightClass();

    if (frag.pageFrom) {
      currentPage = frag.pageFrom;
    }
    if (frag.sheet) {
      currentSheet = frag.sheet;
    }
    updateHeaderLocation();

    var marks = findMarksForFragment(normalized);
    if (marks.length > 0) {
      suppressScrollSyncUntil = Date.now() + 400;
      marks[0].scrollIntoView({
        behavior: behavior || "smooth",
        block: "center",
      });

      var vhdEl = shellEl.querySelector(".vhd");
      if (vhdEl) {
        var stickyBottom = vhdEl.getBoundingClientRect().bottom;
        var markTop = marks[0].getBoundingClientRect().top;
        if (markTop < stickyBottom + 12) {
          window.scrollBy({
            top: markTop - stickyBottom - 16,
            behavior: behavior || "smooth",
          });
        }
      }

      var parentPage = marks[0].closest(".doc-page[data-page]");
      if (parentPage) {
        var pageNum = Number(parentPage.getAttribute("data-page"));
        if (!Number.isNaN(pageNum)) {
          currentPage = pageNum;
          updateHeaderLocation();
        }
      }
      syncActiveTocFromElement(marks[0]);
    }
  }

  function syncActiveTocFromElement(targetEl) {
    if (!docEl || outline.length === 0 || !targetEl) {
      return;
    }
    var targetTop = targetEl.getBoundingClientRect().top;
    var matchedAnchor = null;
    for (var i = 0; i < outline.length; i += 1) {
      var el = document.getElementById(outline[i].anchorId);
      if (el && el.getBoundingClientRect().top <= targetTop + 8) {
        matchedAnchor = outline[i].anchorId;
      }
    }
    if (matchedAnchor) {
      setActiveTocAnchor(matchedAnchor);
    }
  }

  async function jumpToOutlineItem(anchorId, partIndex) {
    var closedDialog = false;
    if (tocDialog && tocDialog.open) {
      tocDialog.close();
      closedDialog = true;
    }
    await ensurePartLoaded(partIndex);
    var performJump = function () {
      var target = document.getElementById(anchorId);
      if (!target) {
        return;
      }
      suppressScrollSyncUntil = Date.now() + 500;
      target.scrollIntoView({ behavior: "smooth", block: "start" });
      setActiveTocAnchor(anchorId);

      if (target.hasAttribute("data-page")) {
        var p = Number(target.getAttribute("data-page"));
        if (!Number.isNaN(p)) {
          currentPage = p;
        }
      }
      if (target.hasAttribute("data-sheet")) {
        currentSheet = target.getAttribute("data-sheet");
      }
      updateHeaderLocation();
    };
    if (closedDialog) {
      window.requestAnimationFrame(performJump);
    } else {
      performJump();
    }
  }

  function syncLocationOnScroll() {
    scrollRafPending = false;
    if (!docEl) {
      return;
    }

    var threshold = 96;

    if (Date.now() >= suppressScrollSyncUntil) {
      var pageNodes = docEl.querySelectorAll(".doc-page[data-page]");
      if (pageNodes.length > 0) {
        var activePage = Number(pageNodes[0].getAttribute("data-page"));
        for (var i = 0; i < pageNodes.length; i += 1) {
          if (pageNodes[i].getBoundingClientRect().top <= threshold) {
            activePage = Number(pageNodes[i].getAttribute("data-page"));
          } else {
            break;
          }
        }
        if (!Number.isNaN(activePage) && activePage !== currentPage) {
          currentPage = activePage;
          updateHeaderLocation();
        }
      }

      var sheetNodes = docEl.querySelectorAll("[data-sheet]");
      if (sheetNodes.length > 0) {
        var activeSheet = sheetNodes[0].getAttribute("data-sheet");
        for (var s = 0; s < sheetNodes.length; s += 1) {
          if (sheetNodes[s].getBoundingClientRect().top <= threshold) {
            activeSheet = sheetNodes[s].getAttribute("data-sheet");
          } else {
            break;
          }
        }
        if (activeSheet && activeSheet !== currentSheet) {
          currentSheet = activeSheet;
          updateHeaderLocation();
        }
      }

      if (outline.length > 0) {
        var bestAnchor = null;
        for (var o = 0; o < outline.length; o += 1) {
          var anchorEl = document.getElementById(outline[o].anchorId);
          if (anchorEl && anchorEl.getBoundingClientRect().top <= threshold + 16) {
            bestAnchor = outline[o].anchorId;
          }
        }
        if (bestAnchor) {
          setActiveTocAnchor(bestAnchor);
        }
      }
    }

    // Fallback check to ensure nearby unloaded parts load on fast scroll
    if (totalParts > 1) {
      var slots = docEl.querySelectorAll('.doc-part-slot[data-loaded="false"]');
      slots.forEach(function (slot) {
        var rect = slot.getBoundingClientRect();
        if (rect.top <= window.innerHeight + 600 && rect.bottom >= -600) {
          var partIdx = Number(slot.getAttribute("data-part"));
          if (!Number.isNaN(partIdx)) {
            ensurePartLoaded(partIdx);
          }
        }
      });
    }
  }

  window.addEventListener(
    "scroll",
    function () {
      if (!scrollRafPending) {
        scrollRafPending = true;
        window.requestAnimationFrame(syncLocationOnScroll);
      }
    },
    { passive: true }
  );

  // IntersectionObserver for progressive loading of document parts
  if (totalParts > 1 && "IntersectionObserver" in window && docEl) {
    var partObserver = new IntersectionObserver(
      function (entries) {
        entries.forEach(function (entry) {
          if (!entry.isIntersecting) {
            return;
          }
          var slot = entry.target;
          if (slot.getAttribute("data-loaded") === "true") {
            partObserver.unobserve(slot);
            return;
          }
          var partIdx = Number(slot.getAttribute("data-part"));
          if (!Number.isNaN(partIdx)) {
            ensurePartLoaded(partIdx).then(function () {
              if (slot.getAttribute("data-loaded") === "true") {
                partObserver.unobserve(slot);
              }
            });
          }
        });
      },
      { rootMargin: "600px 0px" }
    );

    docEl.querySelectorAll('.doc-part-slot[data-loaded="false"]').forEach(function (slot) {
      partObserver.observe(slot);
    });
  }

  // Click delegation for fragment switcher and TOC items
  document.addEventListener("click", function (event) {
    var target = event.target;
    if (!(target instanceof Element)) {
      return;
    }

    var prevBtn = target.closest('[data-action="prev-fragment"]');
    if (prevBtn) {
      event.preventDefault();
      scrollToFragment(activeFragmentIndex - 1, "smooth");
      return;
    }

    var nextBtn = target.closest('[data-action="next-fragment"]');
    if (nextBtn) {
      event.preventDefault();
      if (fragments.length === 1) {
        scrollToFragment(0, "smooth");
      } else {
        scrollToFragment(activeFragmentIndex + 1, "smooth");
      }
      return;
    }

    var tocBtn = target.closest(".toc-item[data-anchor]");
    if (tocBtn) {
      event.preventDefault();
      var anchorId = tocBtn.getAttribute("data-anchor");
      var partIdx = Number(tocBtn.getAttribute("data-part") || "0");
      if (anchorId) {
        jumpToOutlineItem(anchorId, Number.isNaN(partIdx) ? 0 : partIdx);
      }
    }
  });

  // Mobile TOC <dialog>
  if (tocOpenBtn && tocDialog) {
    tocOpenBtn.addEventListener("click", function () {
      tocDialog.returnValue = "";
      tocDialog.showModal();
    });
  }

  if (tocCloseBtn && tocDialog) {
    tocCloseBtn.addEventListener("click", function () {
      tocDialog.close();
    });
  }

  if (tocDialog) {
    tocDialog.addEventListener("close", function () {
      tocDialog.returnValue = "";
      if (tocOpenBtn && document.contains(tocOpenBtn)) {
        tocOpenBtn.focus();
      }
    });
    if (!("closedBy" in HTMLDialogElement.prototype)) {
      var pressedOutside = false;
      var isOutside = function (event) {
        var r = tocDialog.getBoundingClientRect();
        return (
          event.clientX < r.left ||
          event.clientX > r.right ||
          event.clientY < r.top ||
          event.clientY > r.bottom
        );
      };
      tocDialog.addEventListener("pointerdown", function (event) {
        pressedOutside = isOutside(event);
      });
      tocDialog.addEventListener("pointerup", function (event) {
        if (pressedOutside && isOutside(event)) {
          tocDialog.close();
        }
        pressedOutside = false;
      });
    }
  }

  // Initial state: scroll to first highlight after fonts & side-chat layout settle
  function waitForInitialLayout() {
    var domReady =
      document.readyState === "loading"
        ? new Promise(function (resolve) {
            document.addEventListener("DOMContentLoaded", resolve, { once: true });
          })
        : Promise.resolve();

    var fontsReady =
      document.fonts && document.fonts.ready
        ? Promise.race([
            document.fonts.ready.catch(function () {}),
            new Promise(function (resolve) {
              window.setTimeout(resolve, 1500);
            }),
          ])
        : Promise.resolve();

    return Promise.all([domReady, fontsReady]).then(function () {
      return new Promise(function (resolve) {
        window.requestAnimationFrame(function () {
          window.requestAnimationFrame(resolve);
        });
      });
    });
  }

  function watchInitialLayoutShift() {
    var userInteracted = false;
    var resizeObserver = null;
    var classObserver = null;
    var cleanupTimer = null;
    var lastHeight = docEl ? docEl.scrollHeight : 0;

    function cleanup() {
      if (cleanupTimer !== null) {
        window.clearTimeout(cleanupTimer);
        cleanupTimer = null;
      }
      if (resizeObserver) {
        resizeObserver.disconnect();
        resizeObserver = null;
      }
      if (classObserver) {
        classObserver.disconnect();
        classObserver = null;
      }
      window.removeEventListener("wheel", onUserInteract);
      window.removeEventListener("touchstart", onUserInteract);
      window.removeEventListener("pointerdown", onUserInteract);
      window.removeEventListener("keydown", onUserInteract);
    }

    function onUserInteract() {
      userInteracted = true;
      cleanup();
    }

    function recenterIfShifted() {
      if (userInteracted) {
        return;
      }
      var currentHeight = docEl ? docEl.scrollHeight : 0;
      if (Math.abs(currentHeight - lastHeight) >= 8) {
        lastHeight = currentHeight;
        scrollToFragment(activeFragmentIndex, "instant");
      }
    }

    window.addEventListener("wheel", onUserInteract, { passive: true, once: true });
    window.addEventListener("touchstart", onUserInteract, { passive: true, once: true });
    window.addEventListener("pointerdown", onUserInteract, { passive: true, once: true });
    window.addEventListener("keydown", onUserInteract, { passive: true, once: true });

    if (docEl && "ResizeObserver" in window) {
      resizeObserver = new ResizeObserver(function () {
        window.requestAnimationFrame(recenterIfShifted);
      });
      resizeObserver.observe(docEl);
    }

    if ("MutationObserver" in window && document.body) {
      classObserver = new MutationObserver(function () {
        if (!userInteracted) {
          window.requestAnimationFrame(function () {
            if (!userInteracted) {
              scrollToFragment(activeFragmentIndex, "instant");
            }
          });
        }
      });
      classObserver.observe(document.body, {
        attributes: true,
        attributeFilter: ["class"],
      });
    }

    cleanupTimer = window.setTimeout(cleanup, 800);
  }

  updateHeaderLocation();
  if (fragments.length > 0) {
    waitForInitialLayout().then(function () {
      scrollToFragment(0, "instant").then(function () {
        watchInitialLayoutShift();
      });
    });
  } else if (initialPart > 0) {
    var initSlot = getPartSlot(initialPart);
    if (initSlot) {
      initSlot.scrollIntoView({ behavior: "instant", block: "start" });
    }
  }
})();

export function createFilesDialogs(ctx) {
  var confirmDialog = ctx.confirmDialog;
  var confirmTitleEl = ctx.confirmTitleEl;
  var confirmBodyEl = ctx.confirmBodyEl;
  var moveDialog = ctx.moveDialog;
  var moveBodyEl = ctx.moveBodyEl;
  var moveListEl = ctx.moveListEl;
  var state = ctx.state;
  var t = ctx.t;
  var formatCollectionName = ctx.formatCollectionName;
  var moveFileToCollection = ctx.moveFileToCollection;

  /* Native <dialog> helpers + closedby fallback */
  function attachClosedByFallback(dialog) {
    if (!dialog || "closedBy" in HTMLDialogElement.prototype) {
      return;
    }
    var pressedOutside = false;
    function isOutside(event) {
      var rect = dialog.getBoundingClientRect();
      return (
        event.clientX < rect.left ||
        event.clientX > rect.right ||
        event.clientY < rect.top ||
        event.clientY > rect.bottom
      );
    }
    dialog.addEventListener("pointerdown", function (event) {
      pressedOutside = isOutside(event);
    });
    dialog.addEventListener("pointerup", function (event) {
      if (pressedOutside && isOutside(event)) {
        dialog.close();
      }
      pressedOutside = false;
    });
  }

  attachClosedByFallback(confirmDialog);
  attachClosedByFallback(moveDialog);

  function openConfirmDialog(title, body, onConfirm) {
    if (!confirmDialog || !confirmTitleEl || !confirmBodyEl) {
      return;
    }
    confirmTitleEl.textContent = title;
    confirmBodyEl.textContent = body;
    state.pendingConfirmAction = onConfirm;
    confirmDialog.returnValue = "";
    confirmDialog.showModal();
  }

  if (confirmDialog) {
    confirmDialog.addEventListener("close", function () {
      var decision = confirmDialog.returnValue;
      confirmDialog.returnValue = "";
      var action = state.pendingConfirmAction;
      state.pendingConfirmAction = null;
      var returnTarget = state.dialogReturnFocus;
      state.dialogReturnFocus = null;
      if (decision === "confirm" && typeof action === "function") {
        action();
      } else if (returnTarget && document.contains(returnTarget)) {
        returnTarget.focus();
      }
    });
  }

  function openMoveDialog(file) {
    if (!moveDialog || !moveBodyEl || !moveListEl) {
      return;
    }
    moveBodyEl.textContent = t("files.dialog.move_body", { title: file.title });
    moveListEl.innerHTML = "";

    state.collections.forEach(function (col) {
      var btn = document.createElement("button");
      btn.type = "button";
      var isCurrent = col.id === file.collection_id;
      btn.className = isCurrent ? "dialog-choice-btn is-current" : "dialog-choice-btn";
      btn.setAttribute("data-target-collection-id", col.id);

      var nameSpan = document.createElement("span");
      nameSpan.textContent = formatCollectionName(col);

      var countSpan = document.createElement("span");
      countSpan.className = "dialog-choice-count";
      countSpan.textContent = String(col.file_count);

      btn.appendChild(nameSpan);
      btn.appendChild(countSpan);

      btn.addEventListener("click", function () {
        moveDialog.close();
        if (!isCurrent) {
          moveFileToCollection(file.id, col.id);
        }
      });

      moveListEl.appendChild(btn);
    });

    moveDialog.returnValue = "";
    moveDialog.showModal();
  }

  if (moveDialog) {
    moveDialog.addEventListener("close", function () {
      moveDialog.returnValue = "";
      var returnTarget = state.dialogReturnFocus;
      state.dialogReturnFocus = null;
      if (returnTarget && document.contains(returnTarget)) {
        returnTarget.focus();
      }
    });
  }

  return {
    openConfirmDialog: openConfirmDialog,
    openMoveDialog: openMoveDialog,
  };
}

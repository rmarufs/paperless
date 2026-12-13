import { apiJson, createDotsIcon, createSvgIcon } from "./utils.js";

export function formatCollectionName(col, t) {
  if (!col) {
    return "";
  }
  return col.is_default ? t("collection.default") : col.name;
}

export function createCollectionsController(ctx) {
  var chipsEl = ctx.chipsEl;
  var state = ctx.state;
  var t = ctx.t;
  var showAlert = ctx.showAlert;
  var hideAlert = ctx.hideAlert;
  var wireMenuTrigger = ctx.wireMenuTrigger;
  var openConfirmDialog = ctx.openConfirmDialog;
  var renderFilesList = ctx.renderFilesList;
  var fetchFiles = ctx.fetchFiles;

  function getCollectionById(collectionId) {
    for (var i = 0; i < state.collections.length; i += 1) {
      if (state.collections[i].id === collectionId) {
        return state.collections[i];
      }
    }
    return null;
  }

  function buildInlineCollectionForm(initialValue, onSubmit, onCancel) {
    var form = document.createElement("form");
    form.className = "chip-inline-form";
    form.setAttribute("data-inline-collection-form", "true");

    var input = document.createElement("input");
    input.type = "text";
    input.className = "chip-inline-input";
    input.maxLength = 40;
    input.value = initialValue || "";
    input.placeholder = t("files.collection.name_placeholder");
    input.setAttribute("aria-label", t("files.collection.name_aria"));
    input.autocomplete = "off";

    var saveBtn = document.createElement("button");
    saveBtn.type = "submit";
    saveBtn.className = "chip-inline-btn save";
    saveBtn.setAttribute("aria-label", t("files.collection.save_aria"));
    saveBtn.appendChild(
      createSvgIcon([{ tag: "path", attrs: { d: "M3 8.5 6.5 12 13 4.5" } }])
    );

    var cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.className = "chip-inline-btn cancel";
    cancelBtn.setAttribute("aria-label", t("files.collection.cancel_aria"));
    cancelBtn.appendChild(
      createSvgIcon([{ tag: "path", attrs: { d: "M4 4 12 12M12 4 4 12" } }])
    );

    input.addEventListener("keydown", function (event) {
      if (event.key === "Escape") {
        event.preventDefault();
        onCancel();
        return;
      }
      if (event.key === "Enter") {
        event.preventDefault();
        if (event.isComposing || event.keyCode === 229) {
          return;
        }
        form.requestSubmit();
      }
    });

    cancelBtn.addEventListener("click", function () {
      onCancel();
    });

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      onSubmit(input.value, input);
    });

    form.appendChild(input);
    form.appendChild(saveBtn);
    form.appendChild(cancelBtn);
    return { form: form, input: input };
  }

  function buildCollectionMenuItems(col) {
    return [
      {
        actionId: "rename-collection",
        label: t("files.collection.rename"),
        disabled: false,
        onSelect: function () {
          hideAlert();
          state.inlineMode = {
            type: "rename",
            collectionId: col.id,
            initialName: col.name,
          };
          renderChips();
        },
      },
      {
        actionId: "delete-collection",
        label: t("files.collection.delete"),
        danger: true,
        disabled: false,
        onSelect: function () {
          openConfirmDialog(
            t("files.dialog.delete_collection_title"),
            t("files.dialog.delete_collection_body", { name: col.name }),
            function () {
              return deleteCollection(col.id);
            }
          );
        },
      },
    ];
  }

  function renderChips() {
    if (!chipsEl) {
      return;
    }
    chipsEl.innerHTML = "";
    var inputToFocus = null;

    var allBtn = document.createElement("button");
    allBtn.type = "button";
    allBtn.className = state.activeCollectionId === "" ? "chip on" : "chip";
    allBtn.setAttribute("data-collection-id", "");
    allBtn.setAttribute("aria-pressed", state.activeCollectionId === "" ? "true" : "false");
    allBtn.textContent = t("files.chip.all");
    allBtn.addEventListener("click", function () {
      selectCollection("");
    });
    chipsEl.appendChild(allBtn);

    state.collections.forEach(function (col) {
      var label = formatCollectionName(col, t);
      var isActive = state.activeCollectionId === col.id;

      if (
        state.inlineMode &&
        state.inlineMode.type === "rename" &&
        state.inlineMode.collectionId === col.id
      ) {
        var renameInline = buildInlineCollectionForm(
          state.inlineMode.initialName,
          function (value) {
            submitRenameCollection(col.id, value);
          },
          function () {
            state.inlineMode = null;
            renderChips();
          }
        );
        chipsEl.appendChild(renameInline.form);
        inputToFocus = renameInline.input;
        return;
      }

      if (isActive && !col.is_default) {
        var group = document.createElement("span");
        group.className = "chip-active-group";
        group.setAttribute("data-collection-id", col.id);

        var labelBtn = document.createElement("button");
        labelBtn.type = "button";
        labelBtn.className = "chip-label-btn";
        labelBtn.setAttribute("aria-pressed", "true");
        labelBtn.textContent = label;
        labelBtn.addEventListener("click", function () {
          selectCollection(col.id);
        });

        var moreBtn = document.createElement("button");
        moreBtn.type = "button";
        moreBtn.className = "chip-menu-btn";
        moreBtn.setAttribute("data-action", "collection-menu");
        moreBtn.setAttribute("data-collection-id", col.id);
        moreBtn.setAttribute("aria-haspopup", "menu");
        moreBtn.setAttribute("aria-expanded", "false");
        moreBtn.setAttribute("aria-label", t("files.collection.menu_aria", { name: label }));
        moreBtn.appendChild(createDotsIcon());
        wireMenuTrigger(moreBtn, function () {
          return buildCollectionMenuItems(col);
        });

        group.appendChild(labelBtn);
        group.appendChild(moreBtn);
        chipsEl.appendChild(group);
        return;
      }

      var chipBtn = document.createElement("button");
      chipBtn.type = "button";
      chipBtn.className = isActive ? "chip on" : "chip";
      chipBtn.setAttribute("data-collection-id", col.id);
      chipBtn.setAttribute("aria-pressed", isActive ? "true" : "false");
      chipBtn.textContent = label;
      chipBtn.addEventListener("click", function () {
        selectCollection(col.id);
      });
      chipsEl.appendChild(chipBtn);
    });

    if (state.inlineMode && state.inlineMode.type === "create") {
      var createInline = buildInlineCollectionForm(
        "",
        function (value) {
          submitCreateCollection(value);
        },
        function () {
          state.inlineMode = null;
          renderChips();
          var addBtnEl = chipsEl.querySelector(".chip-add");
          if (addBtnEl) {
            addBtnEl.focus();
          }
        }
      );
      chipsEl.appendChild(createInline.form);
      inputToFocus = createInline.input;
    } else {
      var addBtn = document.createElement("button");
      addBtn.type = "button";
      addBtn.className = "chip-add";
      addBtn.id = "add-collection-btn";
      addBtn.setAttribute("aria-label", t("files.collection.add_aria"));
      addBtn.title = t("files.collection.add_aria");
      addBtn.textContent = "+";
      addBtn.addEventListener("click", function () {
        hideAlert();
        state.inlineMode = { type: "create" };
        renderChips();
      });
      chipsEl.appendChild(addBtn);
    }

    if (inputToFocus) {
      inputToFocus.focus();
      inputToFocus.select();
    }
  }

  async function fetchCollections() {
    try {
      var res = await apiJson("/api/collections", { method: "GET" });
      if (!res.ok || !res.data) {
        return;
      }
      state.collections = Array.isArray(res.data.items) ? res.data.items : [];
      if (typeof res.data.limit === "number") {
        state.collectionsLimit = res.data.limit;
      }
      if (
        state.activeCollectionId &&
        !getCollectionById(state.activeCollectionId)
      ) {
        state.activeCollectionId = "";
      }
      renderChips();
      if (state.loaded) {
        renderFilesList();
      }
    } catch (_err) {
      showAlert(t("files.error.network"));
    }
  }

  function selectCollection(collectionId) {
    if (state.activeCollectionId === collectionId && !state.inlineMode) {
      return;
    }
    state.activeCollectionId = collectionId;
    state.inlineMode = null;
    hideAlert();
    renderChips();
    fetchFiles();
  }

  async function submitCreateCollection(rawName) {
    var trimmed = String(rawName || "").trim();
    if (!trimmed || trimmed.length > 40) {
      showAlert(t("collections.error.collection_name_invalid"));
      return;
    }
    hideAlert();
    try {
      var res = await apiJson("/api/collections", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: trimmed }),
      });
      if (!res.ok) {
        showAlert((res.data && res.data.detail) || t("files.error.network"));
        return;
      }
      state.inlineMode = null;
      await fetchCollections();
    } catch (_err) {
      showAlert(t("files.error.network"));
    }
  }

  async function submitRenameCollection(collectionId, rawName) {
    var trimmed = String(rawName || "").trim();
    if (!trimmed || trimmed.length > 40) {
      showAlert(t("collections.error.collection_name_invalid"));
      return;
    }
    hideAlert();
    try {
      var res = await apiJson("/api/collections/" + encodeURIComponent(collectionId), {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: trimmed }),
      });
      if (!res.ok) {
        showAlert((res.data && res.data.detail) || t("files.error.network"));
        return;
      }
      state.inlineMode = null;
      await fetchCollections();
      renderFilesList();
    } catch (_err) {
      showAlert(t("files.error.network"));
    }
  }

  async function deleteCollection(collectionId) {
    hideAlert();
    try {
      var res = await apiJson("/api/collections/" + encodeURIComponent(collectionId), {
        method: "DELETE",
      });
      if (!res.ok) {
        showAlert((res.data && res.data.detail) || t("files.error.network"));
        return;
      }
      if (state.activeCollectionId === collectionId) {
        state.activeCollectionId = "";
      }
      state.inlineMode = null;
      await Promise.all([fetchCollections(), fetchFiles()]);
    } catch (_err) {
      showAlert(t("files.error.network"));
    }
  }

  return {
    getCollectionById: getCollectionById,
    renderChips: renderChips,
    fetchCollections: fetchCollections,
    selectCollection: selectCollection,
    submitCreateCollection: submitCreateCollection,
    submitRenameCollection: submitRenameCollection,
    deleteCollection: deleteCollection,
  };
}

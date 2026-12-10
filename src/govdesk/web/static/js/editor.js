// SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
//
// SPDX-License-Identifier: EUPL-1.2

// Dokumenteditor mit Autospeichern, Versionsabgleich und Textformatierung.
(function () {
  "use strict";

  var root = document.getElementById("gd-editor");
  if (!root || root.dataset.gdInit) return;
  root.dataset.gdInit = "1";

  var rte = document.getElementById("editor-rte");
  var statusEl = document.getElementById("editor-status");
  var presenceEl = document.getElementById("editor-presence");
  var conflictEl = document.getElementById("editor-conflict");
  var pid = root.dataset.pid, did = root.dataset.did;
  var canEdit = root.dataset.canEdit === "1";
  var version = parseInt(root.dataset.version, 10);
  var lastSeen = version;
  var dirty = false, changeCount = 0, saving = null, serverContent = null, timer = null;
  var wordCount = document.getElementById("editor-word-count");
  var docPath = "/projects/" + pid + "/editor/" + did;

  function csrf() {
    var e = document.getElementById("gd-csrf");
    return e ? e.getAttribute("data-token") : "";
  }
  function setStatus(text) {
    if (statusEl.textContent !== text) statusEl.textContent = text;
  }
  var outlineList = document.getElementById("editor-outline-list");
  var outlineEmpty = document.getElementById("editor-outline-empty");
  var outlineCount = document.getElementById("editor-outline-count");
  var outlineActions = document.getElementById("editor-outline-actions");
  var headings = [];

  function pointAt(element) {
    rte.focus({ preventScroll: true });
    var range = document.createRange();
    range.selectNodeContents(element);
    range.collapse(true);
    var selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  }

  function highlightActiveOutline() {
    var selection = window.getSelection();
    var activeIdx = -1;
    if (selection && selection.anchorNode && rte.contains(selection.anchorNode) && headings.length) {
      var anchor = selection.anchorNode;
      for (var i = 0; i < headings.length; i++) {
        var pos = headings[i].compareDocumentPosition(anchor);
        if (
          headings[i] === anchor ||
          headings[i].contains(anchor) ||
          (pos & Node.DOCUMENT_POSITION_FOLLOWING) !== 0
        ) {
          activeIdx = i;
        }
      }
    }
    outlineList.querySelectorAll("[data-outline-index]").forEach(function (btn) {
      if (Number(btn.dataset.outlineIndex) === activeIdx) {
        btn.setAttribute("aria-current", "location");
      } else {
        btn.removeAttribute("aria-current");
      }
    });
  }

  function updateDocumentInfo() {
    var text = rte.innerText.trim();
    var count = text ? text.split(/\s+/).length : 0;
    wordCount.textContent = count + (count === 1 ? " Wort" : " Wörter");
    headings = Array.from(rte.querySelectorAll("h1, h2, h3, h4")).filter(function (heading) {
      return heading.textContent.trim();
    });
    if (outlineCount) outlineCount.textContent = headings.length ? "(" + headings.length + ")" : "";
    outlineEmpty.hidden = headings.length > 0;
    if (outlineActions) outlineActions.hidden = headings.length === 0;
    outlineList.replaceChildren(...headings.map(function (heading, index) {
      var item = document.createElement("li");
      var level = heading.tagName.slice(1);
      item.dataset.level = level;
      var button = document.createElement("button");
      button.type = "button";
      button.dataset.outlineIndex = index;
      var badge = document.createElement("span");
      badge.className = "gd-outline-lvl";
      badge.textContent = "H" + level;
      button.appendChild(badge);
      button.appendChild(document.createTextNode(heading.textContent.trim()));
      item.appendChild(button);
      return item;
    }));
    highlightActiveOutline();
  }

  outlineList.addEventListener("click", function (event) {
    var button = event.target.closest("[data-outline-index]");
    if (!button) return;
    var heading = headings[Number(button.dataset.outlineIndex)];
    if (canEdit) {
      pointAt(heading);
    } else {
      heading.tabIndex = -1;
      heading.focus({ preventScroll: true });
    }
    heading.scrollIntoView({ block: "start" });
  });

  function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  function markDirty() {
    changeCount++;
    dirty = true;
    updateDocumentInfo();
    if (conflictEl.hidden) setStatus("Ungespeichert");
    clearTimeout(timer);
    timer = setTimeout(save, 1200);
  }

  async function saveSnapshot(snapshot, changes) {
    setStatus("Speichert …");
    try {
      var r = await fetch(docPath + "/save", {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded", "X-CSRF-Token": csrf() },
        body: new URLSearchParams({ content: snapshot, base_version: String(version) }),
      });
      if (r.status === 409) {
        var conflict = await r.json();
        serverContent = conflict.content;
        conflictEl.dataset.sv = conflict.version;
        conflictEl.hidden = false;
        setStatus("Bearbeitungskonflikt");
        return false;
      }
      if (r.status === 413) {
        setStatus("Das Dokument überschreitet die Speichergrenze von 8 MB.");
        return false;
      }
      if (!r.ok) throw new Error("HTTP " + r.status);
      var data = await r.json();
      version = data.version;
      if (version >= lastSeen) presenceEl.textContent = "";
      lastSeen = Math.max(lastSeen, version);
      dirty = changes !== changeCount;
      setStatus(dirty ? "Ungespeichert" : "Gespeichert");
      return true;
    } catch (e) {
      setStatus("Speichern fehlgeschlagen");
      return false;
    } finally {
      saving = null;
    }
  }

  async function save() {
    clearTimeout(timer);
    while (saving) {
      if (!(await saving)) return false;
    }
    if (!conflictEl.hidden) return false;
    if (!canEdit || !dirty) return true;
    saving = saveSnapshot(rte.innerHTML, changeCount);
    return saving;
  }

  function applyContent(html, revision) {
    rte.innerHTML = html;
    version = revision;
    updateDocumentInfo();
  }

  async function poll() {
    while (root.isConnected) {
      try {
        var r = await fetch(docPath + "/poll?since=" + lastSeen);
        if (!root.isConnected) return;
        if (r.status === 204) continue;
        if (r.status === 200) {
          var data = await r.json();
          if (data.version <= lastSeen) continue;
          lastSeen = data.version;
          if (!dirty) {
            applyContent(data.content, data.version);
            presenceEl.textContent = data.updated_by ? ("zuletzt geändert von " + data.updated_by) : "";
            setStatus("Aktualisiert");
          } else {
            presenceEl.textContent = "Neue Änderungen von " + (data.updated_by || "jemandem")
              + ". Beim Speichern können Sie eine Fassung auswählen.";
          }
        } else { await sleep(3000); }
      } catch (e) { await sleep(3000); }
    }
  }

  if (canEdit) {
    var title = document.getElementById("editor-titel");
    var lastTitle = title.value;
    var titleSuffix = document.title.slice(lastTitle.length);
    var renaming = null;

    async function renameTitle(name) {
      try {
        var r = await fetch(docPath + "/umbenennen", {
          method: "POST",
          headers: { "Content-Type": "application/x-www-form-urlencoded", "X-CSRF-Token": csrf() },
          body: new URLSearchParams({ title: name }),
        });
        if (!r.ok) throw new Error("HTTP " + r.status);
        lastTitle = name;
        document.getElementById("editor-heading").textContent = name;
        document.title = name + titleSuffix;
        return true;
      } catch (e) {
        setStatus("Umbenennen fehlgeschlagen");
        return false;
      } finally {
        renaming = null;
      }
    }

    async function rename() {
      while (renaming) {
        if (!(await renaming)) return false;
      }
      var name = title.value.trim() || lastTitle;
      title.value = name;
      if (name === lastTitle) return true;
      renaming = renameTitle(name);
      return renaming;
    }

    async function saveDocument() {
      if (!(await rename())) return false;
      do {
        if (!(await save())) return false;
      } while (dirty);
      setStatus("Gespeichert");
      return true;
    }

    function hasUnsavedChanges() {
      return dirty || renaming || title.value.trim() !== lastTitle;
    }

    function warnBeforeLeaving(event) {
      if (root.isConnected && hasUnsavedChanges()) {
        event.preventDefault();
        event.returnValue = "";
      }
    }
    async function saveBeforeNavigation(event) {
      if (!root.isConnected || event.defaultPrevented || event.detail.target !== document.body ||
          !hasUnsavedChanges()) return;
      event.preventDefault();
      if (await saveDocument()) event.detail.issueRequest(true);
    }
    window.addEventListener("beforeunload", warnBeforeLeaving);
    document.body.addEventListener("htmx:confirm", saveBeforeNavigation);
    root.addEventListener("htmx:beforeCleanupElement", function () {
      window.removeEventListener("beforeunload", warnBeforeLeaving);
      document.body.removeEventListener("htmx:confirm", saveBeforeNavigation);
    }, { once: true });

    title.addEventListener("blur", rename);
    title.addEventListener("keydown", function (event) {
      if (event.key === "Enter" && !event.isComposing) {
        event.preventDefault();
        rename();
      }
    });
    rte.addEventListener("input", markDirty);
    document.getElementById("editor-save").addEventListener("click", saveDocument);
    root.addEventListener("keydown", function (event) {
      if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === "s") {
        event.preventDefault();
        saveDocument();
      }
    });
    root.querySelectorAll("[data-save-before]").forEach(function (link) {
      link.addEventListener("click", async function (event) {
        if (!hasUnsavedChanges()) return;
        event.preventDefault();
        if (await saveDocument()) window.location.assign(link.href);
      });
    });

    document.getElementById("conflict-theirs").addEventListener("click", function () {
      lastSeen = Number(conflictEl.dataset.sv);
      applyContent(serverContent, lastSeen);
      dirty = false;
      conflictEl.hidden = true;
      setStatus("Neuere Fassung geladen");
      rte.focus();
    });
    document.getElementById("conflict-mine").addEventListener("click", function () {
      version = Number(conflictEl.dataset.sv);
      conflictEl.hidden = true;
      saveDocument();
      rte.focus();
    });
  }

  // --- Formatierung ---------------------------------------------------------
  if (canEdit) {
    var tools = root.querySelector(".gd-editor-tools");
    var wideTools = window.matchMedia("(width > 45rem)");
    function updateToolsLayout() { tools.open = wideTools.matches; }
    updateToolsLayout();
    wideTools.addEventListener("change", updateToolsLayout);
    root.addEventListener("htmx:beforeCleanupElement", function () {
      wideTools.removeEventListener("change", updateToolsLayout);
    }, { once: true });
    var format = document.getElementById("ribbon-format");
    var formatButtons = root.querySelectorAll(".gd-ribbon [data-zustand]");
    var editorRange = null;

    function rememberEditorRange() {
      var selection = window.getSelection();
      if (selection.rangeCount && rte.contains(selection.getRangeAt(0).commonAncestorContainer)) {
        editorRange = selection.getRangeAt(0).cloneRange();
      }
    }

    function restoreEditorRange() {
      var range = editorRange;
      rte.focus();
      if (!range || !rte.contains(range.commonAncestorContainer)) {
        range = document.createRange();
        range.selectNodeContents(rte);
        range.collapse(false);
      }
      var selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      return selection;
    }

    function updateFormatState() {
      var selection = window.getSelection();
      if (!selection.anchorNode || !rte.contains(selection.anchorNode)) return;
      var anchor = selection.anchorNode;
      var element = anchor.nodeType === 1 ? anchor : anchor.parentElement;
      var block = element.closest("h1, h2, h3, h4, blockquote, pre, p");
      format.value = block ? block.tagName.toLowerCase() : "p";
      formatButtons.forEach(function (button) {
        button.setAttribute("aria-pressed", String(document.queryCommandState(button.dataset.zustand)));
      });
    }

    function runCommand(command, value) {
      var changes = changeCount;
      if (document.execCommand(command, false, value) && changes === changeCount) markDirty();
      rememberEditorRange();
      updateFormatState();
    }

    function onSelectionChange() {
      if (root.isConnected) {
        rememberEditorRange();
        updateFormatState();
        highlightActiveOutline();
        updateTableToolbar();
      }
    }
    document.addEventListener("selectionchange", onSelectionChange);
    root.addEventListener("htmx:beforeCleanupElement", function () {
      document.removeEventListener("selectionchange", onSelectionChange);
    }, { once: true });
    rte.addEventListener("focusout", rememberEditorRange);

    root.querySelectorAll(".gd-ribbon [data-cmd]").forEach(function (button) {
      button.addEventListener("mousedown", function (event) { event.preventDefault(); });
      button.addEventListener("click", function () {
        restoreEditorRange();
        runCommand(button.dataset.cmd, null);
      });
    });
    format.addEventListener("change", function () {
      var chosen = format.value;
      restoreEditorRange();
      runCommand("formatBlock", chosen);
      format.focus({ preventScroll: true });
    });

    var linkDialog = document.getElementById("editor-link-dialog");
    var linkInput = document.getElementById("editor-link-url");
    function openLinkDialog() {
      rememberEditorRange();
      linkInput.value = "";
      linkInput.setCustomValidity("");
      linkDialog.showModal();
    }
    document.getElementById("editor-add-link").addEventListener("click", openLinkDialog);
    rte.addEventListener("keydown", function (event) {
      if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === "k") {
        event.preventDefault();
        openLinkDialog();
      }
    });
    document.getElementById("editor-link-cancel").addEventListener("click", function () {
      linkDialog.close();
    });
    linkInput.addEventListener("input", function () { linkInput.setCustomValidity(""); });
    linkDialog.querySelector("form").addEventListener("submit", function (event) {
      event.preventDefault();
      var url = URL.canParse(linkInput.value) ? new URL(linkInput.value) : null;
      if (!url || !["https:", "http:", "mailto:"].includes(url.protocol)) {
        linkInput.setCustomValidity("Verwenden Sie eine Webadresse oder einen E-Mail-Link.");
        linkInput.reportValidity();
        return;
      }
      linkDialog.close();
      var selection = restoreEditorRange();
      if (selection.isCollapsed) {
        var link = document.createElement("a");
        link.href = url.href;
        link.textContent = linkInput.value.trim();
        runCommand("insertHTML", link.outerHTML);
      } else {
        runCommand("createLink", url.href);
      }
    });

    var insertTocBtn = document.getElementById("editor-insert-toc");
    if (insertTocBtn) {
      insertTocBtn.addEventListener("click", function () {
        if (!headings.length) return;
        var wrapper = document.createElement("div");
        var tocHeading = document.createElement("h2");
        tocHeading.textContent = "Inhaltsverzeichnis";
        var list = document.createElement("ul");
        headings.forEach(function (h) {
          var txt = h.textContent.trim();
          if (!txt || txt.toLowerCase() === "inhaltsverzeichnis") return;
          var li = document.createElement("li");
          var lvl = Number(h.tagName.slice(1));
          li.textContent = (lvl > 2 ? "— ".repeat(lvl - 2) : "") + txt;
          list.appendChild(li);
        });
        if (!list.children.length) return;
        wrapper.appendChild(tocHeading);
        wrapper.appendChild(list);
        var selection = restoreEditorRange();
        selection.collapseToStart();
        runCommand("insertHTML", wrapper.innerHTML + "<p><br></p>");
        updateDocumentInfo();
      });
    }

    var imageGeneration = 0;
    var imageDialog = document.getElementById("editor-image-dialog");
    var imageForm = imageDialog.querySelector("form");
    var imageFileInput = document.getElementById("editor-image-file");
    var imageAltInput = document.getElementById("editor-image-alt");
    var imagePreviewWrap = document.getElementById("editor-image-preview-wrap");
    var imagePreview = document.getElementById("editor-image-preview");
    var imageMeta = document.getElementById("editor-image-meta");
    var imageError = document.getElementById("editor-image-error");
    var imageSubmit = imageForm.querySelector("[type=submit]");
    var stagedImageFile = null;

    function resetImageDialog() {
      imageGeneration++;
      stagedImageFile = null;
      imageForm.reset();
      imageError.textContent = "";
      imageSubmit.disabled = false;
      if (imagePreviewWrap) imagePreviewWrap.hidden = true;
      if (imagePreview) imagePreview.removeAttribute("src");
      if (imageMeta) imageMeta.textContent = "";
    }

    function imageSource(file) {
      return new Promise(function (resolve, reject) {
        var reader = new FileReader();
        reader.addEventListener("load", function () { resolve(reader.result); });
        reader.addEventListener("error", reject);
        reader.readAsDataURL(file);
      });
    }

    async function convertToSupportedDataUrl(file) {
      var rawUrl = await imageSource(file);
      var probe = new Image();
      probe.src = rawUrl;
      await probe.decode();
      if (probe.naturalWidth * probe.naturalHeight > 12000000) {
        throw new Error("Das Bild darf höchstens 12 Megapixel groß sein.");
      }
      if (["image/png", "image/jpeg"].includes(file.type) && file.size <= 2 * 1024 * 1024) {
        return { dataUrl: rawUrl, width: probe.naturalWidth, height: probe.naturalHeight };
      }
      // WebP oder andere Rasterbilder (z. B. Zwischenablage) sauber zu PNG/JPEG konvertieren.
      var canvas = document.createElement("canvas");
      canvas.width = probe.naturalWidth;
      canvas.height = probe.naturalHeight;
      var ctx = canvas.getContext("2d");
      ctx.drawImage(probe, 0, 0);
      var outUrl = canvas.toDataURL("image/png");
      if (outUrl.length > Math.floor((4 * 2 * 1024 * 1024) / 3)) {
        outUrl = canvas.toDataURL("image/jpeg", 0.88);
      }
      if (outUrl.length > Math.floor((4 * 2 * 1024 * 1024) / 3)) {
        throw new Error("Das Bild überschreitet auch nach Komprimierung das Limit von 2 MB.");
      }
      return { dataUrl: outUrl, width: probe.naturalWidth, height: probe.naturalHeight };
    }

    async function previewImageFile(file) {
      if (!file || !imagePreviewWrap || !imagePreview || !imageMeta) return;
      imageError.textContent = "";
      try {
        var url = await imageSource(file);
        var probe = new Image();
        probe.src = url;
        await probe.decode();
        imagePreview.src = url;
        var kb = Math.max(1, Math.round(file.size / 1024));
        imageMeta.textContent = probe.naturalWidth + " × " + probe.naturalHeight + " px · " + kb + " KB";
        imagePreviewWrap.hidden = false;
      } catch (_) {
        imagePreviewWrap.hidden = true;
      }
    }

    function openImageDialogWithFile(file) {
      rememberEditorRange();
      resetImageDialog();
      stagedImageFile = file;
      try {
        var dt = new DataTransfer();
        dt.items.add(file);
        imageFileInput.files = dt.files;
      } catch (_) { /* Fallback über stagedImageFile */ }
      imageDialog.showModal();
      previewImageFile(file);
      imageAltInput.focus();
    }

    imageFileInput.addEventListener("change", function () {
      stagedImageFile = imageFileInput.files[0] || null;
      if (stagedImageFile) previewImageFile(stagedImageFile);
    });

    root.querySelectorAll("[data-insert-dialog]").forEach(function (button) {
      button.addEventListener("click", function () {
        rememberEditorRange();
        var dialog = document.getElementById(button.dataset.insertDialog);
        if (dialog === imageDialog) resetImageDialog();
        dialog.showModal();
      });
    });
    root.querySelectorAll("[data-insert-cancel]").forEach(function (button) {
      button.addEventListener("click", function () { button.closest("dialog").close(); });
    });

    // Copy & Paste sowie Drag & Drop von Bildern direkt ins Dokument → Bild-Dialog mit Alt-Text.
    rte.addEventListener("paste", function (event) {
      var cd = event.clipboardData;
      if (!cd) return;
      var imgFile = null;
      if (cd.files && cd.files.length) {
        for (var i = 0; i < cd.files.length; i++) {
          if (cd.files[i].type && cd.files[i].type.indexOf("image/") === 0) {
            imgFile = cd.files[i];
            break;
          }
        }
      }
      if (imgFile) {
        event.preventDefault();
        openImageDialogWithFile(imgFile);
      }
    });
    rte.addEventListener("drop", function (event) {
      var files = event.dataTransfer && event.dataTransfer.files;
      if (!files || !files.length) return;
      for (var i = 0; i < files.length; i++) {
        if (files[i].type && files[i].type.indexOf("image/") === 0) {
          event.preventDefault();
          openImageDialogWithFile(files[i]);
          return;
        }
      }
    });

    imageForm.addEventListener("submit", async function (event) {
      event.preventDefault();
      var file = imageFileInput.files[0] || stagedImageFile;
      var alt = imageAltInput.value.trim();
      imageError.textContent = "";
      var allowedTypes = ["image/png", "image/jpeg", "image/webp"];
      if (!file || !allowedTypes.includes(file.type)) {
        imageError.textContent = "Wählen Sie ein PNG-, JPEG- oder WebP-Bild.";
        return;
      }
      if (file.type !== "image/webp" && file.size > 2 * 1024 * 1024) {
        imageError.textContent = "Das Bild darf höchstens 2 MB groß sein.";
        return;
      }
      if (!alt) {
        imageError.textContent = "Beschreiben Sie das Bild im Alternativtext.";
        imageAltInput.focus();
        return;
      }
      imageSubmit.disabled = true;
      var generation = imageGeneration;
      try {
        var prepared = await convertToSupportedDataUrl(file);
        if (!imageDialog.open || generation !== imageGeneration) return;
        var picture = document.createElement("img");
        picture.src = prepared.dataUrl;
        picture.alt = alt;
        imageDialog.close();
        var selection = restoreEditorRange();
        selection.collapseToEnd();
        runCommand("insertHTML", picture.outerHTML);
      } catch (error) {
        if (imageDialog.open && generation === imageGeneration) {
          imageError.textContent = (error && error.message) || "Das Bild konnte nicht gelesen werden.";
        }
      } finally {
        if (generation === imageGeneration) imageSubmit.disabled = false;
      }
    });

    // Bild-Kontextleiste (Alt-Text bearbeiten / Bild entfernen)
    var imageToolbar = document.getElementById("editor-image-toolbar");
    var imageAltEdit = document.getElementById("editor-image-alt-edit");
    var imageAltSave = document.getElementById("editor-image-alt-save");
    var imageRemoveBtn = document.getElementById("editor-image-remove");
    var selectedImage = null;

    function selectEditorImage(img) {
      if (selectedImage && selectedImage !== img) {
        selectedImage.classList.remove("gd-img-selected");
      }
      selectedImage = img || null;
      if (selectedImage) {
        selectedImage.classList.add("gd-img-selected");
        if (imageAltEdit) imageAltEdit.value = selectedImage.getAttribute("alt") || "";
        if (imageToolbar) imageToolbar.hidden = false;
      } else if (imageToolbar) {
        imageToolbar.hidden = true;
      }
    }

    rte.addEventListener("click", function (event) {
      var img = event.target && event.target.tagName === "IMG" ? event.target : null;
      selectEditorImage(img);
    });
    if (imageAltSave && imageAltEdit) {
      imageAltSave.addEventListener("click", function () {
        if (!selectedImage || !rte.contains(selectedImage)) return;
        var cleaned = imageAltEdit.value.trim();
        if (!cleaned) {
          imageAltEdit.focus();
          return;
        }
        selectedImage.setAttribute("alt", cleaned);
        markDirty();
        selectEditorImage(null);
      });
    }
    if (imageRemoveBtn) {
      imageRemoveBtn.addEventListener("click", function () {
        if (!selectedImage || !rte.contains(selectedImage)) return;
        selectedImage.remove();
        selectEditorImage(null);
        markDirty();
      });
    }

    var tableDialog = document.getElementById("editor-table-dialog");
    var tableForm = tableDialog.querySelector("form");
    var tableToolbar = document.getElementById("editor-table-toolbar");
    var activeTableCell = null;

    function currentTableCell() {
      var selection = window.getSelection();
      if (!selection || !selection.anchorNode || !rte.contains(selection.anchorNode)) return null;
      var node = selection.anchorNode;
      var el = node.nodeType === 1 ? node : node.parentElement;
      return el ? el.closest("td, th") : null;
    }

    function updateTableToolbar() {
      if (!tableToolbar) return;
      var cell = currentTableCell();
      activeTableCell = cell && rte.contains(cell) ? cell : null;
      tableToolbar.hidden = !activeTableCell;
    }

    function appendBodyRow(table, colCount) {
      var body = table.tBodies[0] || table.createTBody();
      var row = body.insertRow();
      for (var c = 0; c < colCount; c++) {
        var td = document.createElement("td");
        td.appendChild(document.createElement("br"));
        row.appendChild(td);
      }
      return row;
    }

    if (tableToolbar) {
      tableToolbar.addEventListener("mousedown", function (event) { event.preventDefault(); });
      tableToolbar.addEventListener("click", function (event) {
        var btn = event.target.closest("[data-table-op]");
        if (!btn) return;
        var cell = currentTableCell() || activeTableCell;
        if (!cell || !rte.contains(cell)) return;
        var row = cell.closest("tr");
        var table = cell.closest("table");
        if (!row || !table) return;
        var colIdx = cell.cellIndex;
        var colCount = Math.max.apply(
          null,
          Array.from(table.rows).map(function (r) { return r.cells.length; })
        ) || 1;
        var op = btn.dataset.tableOp;

        if (op === "row-above" || op === "row-below") {
          var inHead = row.parentElement && row.parentElement.tagName === "THEAD";
          var newRow = document.createElement("tr");
          for (var i = 0; i < colCount; i++) {
            var newCell = document.createElement(inHead && op === "row-above" ? "th" : "td");
            if (newCell.tagName === "TH") newCell.scope = "col";
            newCell.appendChild(document.createElement("br"));
            newRow.appendChild(newCell);
          }
          if (inHead && op === "row-below") {
            var tbody = table.tBodies[0] || table.createTBody();
            tbody.insertBefore(newRow, tbody.firstChild);
          } else if (op === "row-above") {
            row.parentNode.insertBefore(newRow, row);
          } else {
            row.parentNode.insertBefore(newRow, row.nextSibling);
          }
          pointAt(newRow.cells[Math.min(colIdx, newRow.cells.length - 1)]);
        } else if (op === "col-left" || op === "col-right") {
          var insertAt = op === "col-left" ? colIdx : colIdx + 1;
          Array.from(table.rows).forEach(function (r) {
            var isHeaderRow = r.parentElement && r.parentElement.tagName === "THEAD";
            var nc = document.createElement(isHeaderRow ? "th" : "td");
            if (isHeaderRow) nc.scope = "col";
            nc.appendChild(document.createElement("br"));
            var ref = r.cells[insertAt] || null;
            r.insertBefore(nc, ref);
          });
          pointAt(row.cells[Math.min(insertAt, row.cells.length - 1)]);
        } else if (op === "del-row") {
          if (table.rows.length <= 1) {
            table.remove();
          } else {
            var targetRow = row.nextElementSibling || row.previousElementSibling;
            row.remove();
            if (targetRow && targetRow.cells[0]) pointAt(targetRow.cells[0]);
          }
        } else if (op === "del-col") {
          if (colCount <= 1) {
            table.remove();
          } else {
            Array.from(table.rows).forEach(function (r) {
              if (r.cells[colIdx]) r.cells[colIdx].remove();
            });
            var focusCell = row.cells[Math.max(0, colIdx - 1)] || row.cells[0];
            if (focusCell) pointAt(focusCell);
          }
        } else if (op === "del-table") {
          table.remove();
        }
        markDirty();
        updateTableToolbar();
      });
    }

    tableForm.addEventListener("submit", function (event) {
      event.preventDefault();
      var rows = document.getElementById("editor-table-rows").valueAsNumber;
      var columns = document.getElementById("editor-table-columns").valueAsNumber;
      var label = document.getElementById("editor-table-caption").value.trim();
      var header = document.getElementById("editor-table-header").checked;
      var table = document.createElement("table");
      if (label) table.createCaption().textContent = label;
      var body = table.createTBody();
      for (var y = 0; y < rows; y++) {
        var isHeader = header && y === 0;
        var row = isHeader ? table.createTHead().insertRow() : body.insertRow();
        for (var x = 0; x < columns; x++) {
          var cell = document.createElement(isHeader ? "th" : "td");
          if (isHeader) cell.scope = "col";
          cell.appendChild(document.createElement("br"));
          row.appendChild(cell);
        }
      }
      var previousTables = new Set(rte.querySelectorAll("table"));
      tableDialog.close();
      var selection = restoreEditorRange();
      selection.collapseToEnd();
      var node = selection.anchorNode;
      var surroundingTable = (node.nodeType === 1 ? node : node.parentElement).closest("table");
      if (surroundingTable && rte.contains(surroundingTable)) {
        selection.collapse(surroundingTable.parentNode, Array.from(surroundingTable.parentNode.childNodes)
          .indexOf(surroundingTable) + 1);
      }
      runCommand("insertHTML", table.outerHTML + "<p><br></p>");
      var inserted = Array.from(rte.querySelectorAll("table")).find(function (candidate) {
        return !previousTables.has(candidate);
      });
      if (inserted) {
        pointAt(inserted.rows[0].cells[0]);
        updateTableToolbar();
      }
    });

    rte.addEventListener("keydown", function (event) {
      if (event.key !== "Tab" || event.ctrlKey || event.altKey || event.metaKey) return;
      var node = window.getSelection().anchorNode;
      if (!node) return;
      var cell = (node.nodeType === 1 ? node : node.parentElement).closest("td, th");
      if (!cell) return;
      var table = cell.closest("table");
      var cells = Array.from(table.rows).flatMap(function (row) {
        return Array.from(row.cells);
      });
      var idx = cells.indexOf(cell);
      var next = cells[idx + (event.shiftKey ? -1 : 1)];
      if (next) {
        event.preventDefault();
        pointAt(next);
      } else if (!event.shiftKey && idx === cells.length - 1) {
        // Tab in der letzten Zelle hängt automatisch eine neue Datenzeile an.
        event.preventDefault();
        var cols = Math.max.apply(
          null,
          Array.from(table.rows).map(function (r) { return r.cells.length; })
        ) || 1;
        var newRow = appendBodyRow(table, cols);
        pointAt(newRow.cells[0]);
        markDirty();
      }
    });
  }

  var exportMenu = root.querySelector(".gd-editor-export");
  exportMenu.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && exportMenu.open) {
      exportMenu.open = false;
      exportMenu.querySelector("summary").focus();
    }
  });

  // --- KI-Assistent -----------------------------------------------------------
  var kiPanel = document.getElementById("ki-panel");
  if (canEdit && kiPanel) {
    var layout = document.getElementById("editor-layout");
    var verlauf = document.getElementById("ki-verlauf");
    var frageFeld = document.getElementById("ki-frage");
    var senden = document.getElementById("ki-senden");
    var auswahlHinweis = document.getElementById("ki-auswahl");
    var auswahlText = document.getElementById("ki-auswahl-text");
    var modus = "frage";
    var laeuft = false;
    var auswahlRange = null;

    // Panel ein-/ausblenden (persistiert je Browser).
    var panelToggle = document.getElementById("ki-toggle");
    function setPanel(offen) {
      layout.classList.toggle("gd-ki-zu", !offen);
      panelToggle.setAttribute("aria-expanded", String(offen));
      try { localStorage.setItem("govdesk-ki-panel", offen ? "offen" : "zu"); } catch (e) { /* egal */ }
    }
    var gespeichert = null;
    try { gespeichert = localStorage.getItem("govdesk-ki-panel"); } catch (e) { /* egal */ }
    if (gespeichert === "offen") setPanel(true);
    panelToggle.addEventListener("click", function () {
      var open = layout.classList.contains("gd-ki-zu");
      setPanel(open);
      if (open) frageFeld.focus();
    });
    function closePanel() {
      setPanel(false);
      panelToggle.focus();
    }
    document.getElementById("ki-schliessen").addEventListener("click", closePanel);
    kiPanel.addEventListener("keydown", function (event) {
      if (event.key === "Escape") closePanel();
    });

    // Modus-Umschalter
    kiPanel.querySelectorAll("[data-ki-modus]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        modus = btn.dataset.kiModus;
        kiPanel.querySelectorAll("[data-ki-modus]").forEach(function (b) {
          b.setAttribute("aria-pressed", b === btn ? "true" : "false");
        });
        frageFeld.placeholder = modus === "frage"
          ? "Frage oder Anweisung …"
          : "z. B. „Formuliere das bürgernäher“ …";
        auswahlAnzeigen();
      });
    });

    // Auswahl bzw. Einfügemarke im Editor merken — beides geht beim Klick ins
    // Panel verloren.
    var cursorRange = null;
    function auswahlMerken() {
      var sel = window.getSelection();
      if (!sel || !sel.rangeCount) return;
      var range = sel.getRangeAt(0);
      if (!rte.contains(range.commonAncestorContainer)) return;
      if (sel.isCollapsed) {
        cursorRange = range.cloneRange();
        auswahlRange = null;
      } else {
        auswahlRange = range.cloneRange();
      }
      auswahlAnzeigen();
    }
    rte.addEventListener("mouseup", auswahlMerken);
    rte.addEventListener("keyup", auswahlMerken);

    function auswahlAnzeigen() {
      var laenge = auswahlRange ? auswahlRange.toString().length : 0;
      if (modus === "bearbeiten") {
        auswahlHinweis.hidden = false;
        auswahlText.textContent = laenge
          ? "Ersetzt die Auswahl (" + laenge + " Zeichen)"
          : "Keine Auswahl — fügt neuen Inhalt an der Einfügemarke ein";
      } else {
        auswahlHinweis.hidden = laenge === 0;
        auswahlText.textContent = laenge ? "Auswahl (" + laenge + " Zeichen) wird mitgesendet" : "";
      }
    }

    function auswahlHtml() {
      if (!auswahlRange) return "";
      var box = document.createElement("div");
      box.appendChild(auswahlRange.cloneContents());
      box.querySelectorAll("img").forEach(function (image) { image.removeAttribute("src"); });
      return box.innerHTML;
    }

    function nachricht(klasse, inhalt, alsHtml) {
      var el = document.createElement("div");
      el.className = "gd-ki-msg " + klasse;
      if (alsHtml) { el.innerHTML = inhalt; } else { el.textContent = inhalt; }
      verlauf.appendChild(el);
      verlauf.scrollTop = verlauf.scrollHeight;
      return el;
    }

    // Antwort-HTML rückgängig-fähig anwenden: insertHTML läuft über den
    // execCommand-Undo-Stack (Strg+Z stellt den vorherigen Stand wieder her).
    // Mit Auswahl wird ersetzt; ohne Auswahl an der Einfügemarke (bzw. am
    // Dokumentende) EINGEFÜGT — nie das ganze Dokument überschrieben.
    function ersatzAnwenden(html) {
      rte.focus();
      var sel = window.getSelection();
      sel.removeAllRanges();
      if (auswahlRange) {
        sel.addRange(auswahlRange);
      } else if (cursorRange) {
        cursorRange.collapse(false);
        sel.addRange(cursorRange);
      } else {
        var ende = document.createRange();
        ende.selectNodeContents(rte);
        ende.collapse(false);
        sel.addRange(ende);
      }
      document.execCommand("insertHTML", false, html);
      auswahlRange = null;
      cursorRange = null;
      auswahlAnzeigen();
      markDirty();
    }

    function statusAnzeigen(el, text) {
      el.innerHTML = "";
      var spinner = document.createElement("span");
      spinner.className = "gd-spinner";
      el.appendChild(spinner);
      el.appendChild(document.createTextNode(" " + text));
      verlauf.scrollTop = verlauf.scrollHeight;
    }

    async function kiSenden() {
      var frage = frageFeld.value.trim();
      if (!frage || laeuft) return;
      laeuft = true;
      senden.disabled = true;
      frageFeld.value = "";
      nachricht("gd-ki-msg--nutzer", frage, false);
      var antwortEl = nachricht("gd-ki-msg--ki", "", false);
      var auswahl = auswahlHtml();
      // Modus zum Sendezeitpunkt einfrieren — Umschalten während des Streams
      // darf die laufende Antwort nicht umdeuten.
      var sendModus = modus;
      var bearbeitet = sendModus === "bearbeiten";
      if (bearbeitet) {
        // Im Bearbeiten-Modus wäre der Token-Strom rohes HTML — statt ihn
        // anzuzeigen, gibt es nur einen Arbeitsstatus.
        statusAnzeigen(antwortEl, auswahl ? "Überarbeitet die Auswahl …" : "Formuliert neuen Inhalt …");
      } else {
        antwortEl.textContent = "…";
      }

      try {
        var r = await fetch("/projects/" + pid + "/editor/" + did + "/ki", {
          method: "POST",
          headers: { "Content-Type": "application/x-www-form-urlencoded", "X-CSRF-Token": csrf() },
          body: new URLSearchParams({ frage: frage, modus: sendModus, auswahl: auswahl }),
        });
        if (!r.ok || !r.body) throw new Error("HTTP " + r.status);

        // SSE über fetch lesen: Events sind durch Leerzeilen getrennt.
        var reader = r.body.getReader();
        var decoder = new TextDecoder();
        var puffer = "";
        var text = "";
        for (;;) {
          var teil = await reader.read();
          if (teil.done) break;
          puffer += decoder.decode(teil.value, { stream: true });
          var grenze;
          while ((grenze = puffer.indexOf("\n\n")) >= 0) {
            var block = puffer.slice(0, grenze);
            puffer = puffer.slice(grenze + 2);
            var event = "message";
            var daten = [];
            block.split("\n").forEach(function (zeile) {
              if (zeile.startsWith("event: ")) event = zeile.slice(7);
              else if (zeile.startsWith("data: ")) daten.push(zeile.slice(6));
              else if (zeile === "data:") daten.push("");
            });
            var wert = daten.join("\n");
            if (event === "token") {
              // Token sind HTML-escaped — als Text dekodieren und anhängen.
              var tmp = document.createElement("textarea");
              tmp.innerHTML = wert;
              text += tmp.value;
              if (bearbeitet) {
                // Kein HTML-Rohtext im Panel — nur Fortschritt zeigen.
                statusAnzeigen(
                  antwortEl,
                  (auswahl ? "Überarbeitet die Auswahl … " : "Formuliert neuen Inhalt … ")
                    + text.length + " Zeichen"
                );
              } else {
                // Live-Markdown statt Rohtext (final rendert der Server).
                if (window.gdMarkdownLight) {
                  antwortEl.innerHTML = window.gdMarkdownLight(text);
                } else {
                  antwortEl.textContent = text;
                }
                verlauf.scrollTop = verlauf.scrollHeight;
              }
            } else if (event === "done") {
              antwortEl.innerHTML = wert;  // serverseitig gerendert & gesäubert
              verlauf.scrollTop = verlauf.scrollHeight;
            } else if (event === "ersatz") {
              ersatzAnwenden(wert);        // serverseitig gesäubertes HTML
              antwortEl.innerHTML = "<p><i aria-hidden=\"true\">check_circle</i> Änderung eingefügt — rückgängig mit Strg+Z.</p>";
            } else if (event === "fehler") {
              antwortEl.textContent = wert;
            }
          }
        }
      } catch (e) {
        antwortEl.textContent = "Der Assistent ist gerade nicht erreichbar.";
      }
      laeuft = false;
      senden.disabled = false;
    }

    senden.addEventListener("click", kiSenden);
    frageFeld.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); kiSenden(); }
    });
    auswahlAnzeigen();
  }

  updateDocumentInfo();
  poll();
})();

// SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
//
// SPDX-License-Identifier: EUPL-1.2

// Explorer der Dokumentenbibliothek: Kontextmenü, Umbenennen, Löschen,
// Drag & Drop zum Verschieben in Ordner bzw. auf die Pfadleiste.
// Delegierte Listener werden nur einmal registriert (Guard), damit
// HTMX-Boost-Swaps, die dieses Script erneut ausführen, nichts doppeln.
(function () {
  "use strict";
  if (window.gdExplorerInit) return;
  window.gdExplorerInit = true;

  function explorer() { return document.getElementById("gd-explorer"); }
  function canEdit() {
    var ex = explorer();
    return ex && ex.dataset.canEdit === "1";
  }
  function pid() { return explorer().dataset.pid; }
  function csrf() {
    var e = document.getElementById("gd-csrf");
    return e ? e.getAttribute("data-token") : "";
  }

  async function post(url, felder) {
    var r = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded", "X-CSRF-Token": csrf() },
      body: new URLSearchParams(felder || {}),
    });
    if (!r.ok && r.status !== 204) throw new Error("HTTP " + r.status);
    return r;
  }

  function neuLaden() { window.location.reload(); }

  // --- Dialoge -------------------------------------------------------------
  function dialogOeffnen(id, fokusId) {
    var dlg = document.getElementById(id);
    if (!dlg) return null;
    dlg.showModal();
    if (fokusId) {
      var f = document.getElementById(fokusId);
      if (f) {
        f.focus();
        if (typeof f.select === "function") f.select();
      }
    }
    return dlg;
  }

  document.addEventListener("click", function (e) {
    if (!e.target.closest) return;
    if (e.target.closest("#btn-neues-dokument")) dialogOeffnen("dlg-neues-dokument", "dlg-dok-titel");
    if (e.target.closest("#btn-neuer-ordner")) dialogOeffnen("dlg-neuer-ordner", "dlg-ordner-name");
    var zu = e.target.closest("[data-dlg-schliessen]");
    if (zu) {
      var dlg = zu.closest("dialog");
      if (dlg) dlg.close();
    }
  });

  // --- Eintragsaktionen und Suche -------------------------------------------
  var ctxKachel = null;

  function moveTargets(tile) {
    var current = explorer().dataset.ordner;
    return Array.from(document.querySelectorAll(".gd-crumbs [data-drop-ordner], #gd-explorer [data-drop-ordner]"))
      .filter(function (target) { return target !== tile && target.dataset.dropOrdner !== current; });
  }

  function openActions(tile, trigger) {
    if (!tile || !canEdit()) return;
    ctxKachel = tile;
    var menu = document.getElementById("gd-ctx-menu");
    document.getElementById("gd-ctx-name").textContent = tile.dataset.name;
    menu.querySelector('[data-ctx="verschieben"]').disabled = moveTargets(tile).length === 0;
    trigger.focus({ preventScroll: true });
    menu.showModal();
  }

  document.addEventListener("contextmenu", function (event) {
    var tile = event.target.closest(".gd-tile");
    if (!tile || !canEdit()) return;
    event.preventDefault();
    openActions(tile, tile);
  });

  document.addEventListener("input", function (event) {
    if (event.target.id !== "gd-dok-suche") return;
    var query = event.target.value.trim().toLocaleLowerCase("de");
    var count = 0;
    explorer().querySelectorAll(".gd-tile-row").forEach(function (row) {
      var name = row.querySelector(".gd-tile").dataset.name.toLocaleLowerCase("de");
      row.hidden = !name.includes(query);
      if (!row.hidden) count++;
    });
    document.getElementById("gd-dok-treffer").textContent =
      query ? (count === 0 ? "Keine Treffer" : (count + " Treffer")) : "";
  });

  document.addEventListener("click", function (event) {
    var actionTrigger = event.target.closest("[data-doc-actions]");
    if (actionTrigger) {
      openActions(actionTrigger.closest(".gd-tile-row").querySelector(".gd-tile"), actionTrigger);
      return;
    }
    var action = event.target.closest("[data-ctx]");
    var menu = document.getElementById("gd-ctx-menu");
    if (!action || !menu.open || !ctxKachel) return;
    var tile = ctxKachel;
    menu.close();
    var type = tile.dataset.typ, id = tile.dataset.id, name = tile.dataset.name;

    if (action.dataset.ctx === "oeffnen") {
      window.location.assign(tile.href);
    } else if (action.dataset.ctx === "umbenennen") {
      var input = document.getElementById("dlg-umbenennen-name");
      input.value = name;
      var form = document.getElementById("form-umbenennen");
      form.dataset.url = type === "ordner"
        ? "/projects/" + pid() + "/editor/ordner/" + id + "/umbenennen"
        : "/projects/" + pid() + "/editor/" + id + "/umbenennen";
      form.dataset.feld = type === "ordner" ? "name" : "title";
      dialogOeffnen("dlg-umbenennen", "dlg-umbenennen-name");
    } else if (action.dataset.ctx === "verschieben") {
      var select = document.getElementById("dlg-verschieben-ziel");
      select.replaceChildren(...moveTargets(tile).map(function (target) {
        return new Option(target.dataset.dropName || target.dataset.name, target.dataset.dropOrdner);
      }));
      dialogOeffnen("dlg-verschieben", "dlg-verschieben-ziel");
    } else if (action.dataset.ctx === "loeschen") {
      var question = type === "ordner"
        ? "Ordner „" + name + "“ löschen? Enthaltene Einträge wandern eine Ebene nach oben."
        : "Dokument „" + name + "“ mitsamt Historie löschen?";
      if (window.gdConfirm) {
        window.gdConfirm(question, function () { loeschen(type, id); });
      } else if (window.confirm(question)) {
        loeschen(type, id);
      }
    }
  });

  document.addEventListener("submit", function (event) {
    if (event.target.id !== "form-verschieben") return;
    event.preventDefault();
    verschieben(ctxKachel, document.getElementById("dlg-verschieben-ziel").value);
  });

  async function loeschen(typ, id) {
    var url = typ === "ordner"
      ? "/projects/" + pid() + "/editor/ordner/" + id + "/loeschen"
      : "/projects/" + pid() + "/editor/" + id + "/loeschen";
    try { await post(url); neuLaden(); } catch (err) { (window.gdAlert || window.alert)("Löschen fehlgeschlagen."); }
  }

  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (!form.matches || !form.matches("#form-umbenennen")) return;
    e.preventDefault();
    var name = document.getElementById("dlg-umbenennen-name").value.trim();
    if (!name) return;
    var felder = {};
    felder[form.dataset.feld] = name;
    post(form.dataset.url, felder)
      .then(neuLaden)
      .catch(function () { (window.gdAlert || window.alert)("Umbenennen fehlgeschlagen."); });
  });

  // --- Drag & Drop ----------------------------------------------------------
  var gezogen = null;

  document.addEventListener("dragstart", function (e) {
    if (!e.target.closest || !canEdit()) return;
    var kachel = e.target.closest(".gd-tile[draggable]");
    if (!kachel) return;
    gezogen = kachel;
    kachel.classList.add("gd-tile--dragging");
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", kachel.dataset.id);
  });

  document.addEventListener("dragend", function () {
    if (gezogen) gezogen.classList.remove("gd-tile--dragging");
    gezogen = null;
    document.querySelectorAll(".gd-tile--dragover, .gd-crumb-dragover").forEach(function (el) {
      el.classList.remove("gd-tile--dragover", "gd-crumb-dragover");
    });
  });

  function dropZiel(e) {
    if (!e.target.closest) return null;
    var ziel = e.target.closest("[data-drop-ordner]");
    if (!ziel || !gezogen || ziel === gezogen) return null;
    // Ordner nicht auf sich selbst ziehen.
    if (gezogen.dataset.typ === "ordner" && ziel.dataset.dropOrdner === gezogen.dataset.id) return null;
    return ziel;
  }

  document.addEventListener("dragover", function (e) {
    var ziel = dropZiel(e);
    if (!ziel) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
    ziel.classList.add(ziel.classList.contains("gd-tile") ? "gd-tile--dragover" : "gd-crumb-dragover");
  });

  document.addEventListener("dragleave", function (e) {
    if (!e.target.closest) return;
    var ziel = e.target.closest("[data-drop-ordner]");
    if (ziel) ziel.classList.remove("gd-tile--dragover", "gd-crumb-dragover");
  });

  document.addEventListener("drop", function (e) {
    var ziel = dropZiel(e);
    if (!ziel) return;
    e.preventDefault();
    var kachel = gezogen;
    gezogen = null;
    verschieben(kachel, ziel.dataset.dropOrdner);
  });

  async function verschieben(kachel, zielOrdner) {
    var url = kachel.dataset.typ === "ordner"
      ? "/projects/" + pid() + "/editor/ordner/" + kachel.dataset.id + "/verschieben"
      : "/projects/" + pid() + "/editor/" + kachel.dataset.id + "/verschieben";
    try {
      await post(url, zielOrdner ? { ziel: zielOrdner } : {});
      neuLaden();
    } catch (err) {
      (window.gdAlert || window.alert)("Verschieben fehlgeschlagen.");
    }
  }
})();

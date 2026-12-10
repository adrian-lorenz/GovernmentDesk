// SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
//
// SPDX-License-Identifier: EUPL-1.2

// Hell/Dunkel-Umschaltung: persistiert in localStorage + Cookie (für SSR).
(function () {
  "use strict";

  function currentMode() {
    return document.body.classList.contains("kern-dark") ? "dark" : "light";
  }

  function applyMode(mode) {
    document.body.classList.remove("kern-dark", "kern-light");
    document.body.classList.add(mode === "dark" ? "kern-dark" : "kern-light");
    document.querySelectorAll("[data-theme-toggle]").forEach(function (button) {
      button.setAttribute("aria-pressed", String(mode === "dark"));
      button.querySelector("[data-theme-icon]").textContent =
        mode === "dark" ? "light_mode" : "dark_mode";
    });
  }

  function applyConfiguredUI() {
    var config = document.getElementById("gd-ui-config");
    if (!config) return;
    refreshVersionedStyles(config.dataset.assetVersion);
    var scale = parseInt(config.dataset.uiScale || "100", 10);
    document.documentElement.style.fontSize =
      Math.max(80, Math.min(Number.isFinite(scale) ? scale : 100, 115)) + "%";
    document.documentElement.style.setProperty(
      "--gd-primary-color", config.dataset.primaryColor || "#3154b8"
    );
    document.documentElement.style.setProperty(
      "--gd-primary-on-color", config.dataset.primaryOnColor || "#ffffff"
    );
    document.documentElement.style.setProperty(
      "--gd-accent-color", config.dataset.accentColor || "#0f7b6c"
    );
    applyMode(config.dataset.theme === "dark" ? "dark" : "light");
  }

  function refreshVersionedStyles(version) {
    if (!version) return;
    document.querySelectorAll("link[data-gd-versioned-style]").forEach(function (link) {
      var url = new URL(link.href, window.location.href);
      if (url.searchParams.get("v") !== version) {
        url.searchParams.set("v", version);
        link.href = url.toString();
      }
    });
  }

  window.gdToggleTheme = function () {
    var config = document.getElementById("gd-ui-config");
    if (config && config.dataset.themePolicy !== "both") return;
    var mode = currentMode() === "dark" ? "light" : "dark";
    applyMode(mode);
    if (config) config.dataset.theme = mode;
    try {
      localStorage.setItem("govdesk-theme", mode);
    } catch (e) { /* Speicher gesperrt — Cookie reicht */ }
    document.cookie =
      "govdesk_theme=" + mode + "; Path=/; Max-Age=31536000; SameSite=Lax";
  };

  var wideChatLayout = window.matchMedia("(width > 51rem)");

  function syncChatHistory() {
    var history = document.querySelector("[data-gd-chat-history]");
    if (history) history.open = wideChatLayout.matches;
  }

  wideChatLayout.addEventListener("change", syncChatHistory);

  function initPage() {
    applyConfiguredUI();
    initSidenav(document);
    initBrandingPreview(document);
    initModelFilters(document);
    initChatFilters(document);
    initPasswordToggles(document);
    syncChatHistory();
  }

  document.addEventListener("DOMContentLoaded", initPage);

  function initBrandingPreview(root) {
    var form = (root.querySelector ? root : document).querySelector("[data-gd-branding-form]");
    if (!form || form.dataset.gdBrandingInit) return;
    form.dataset.gdBrandingInit = "1";
    var preview = form.querySelector("[data-gd-branding-preview]");
    var namePreview = form.querySelector("[data-gd-branding-name-preview]");
    var subtitlePreview = form.querySelector("[data-gd-branding-subtitle-preview]");
    var logoPreview = form.querySelector("[data-gd-branding-logo-preview]");
    var logoFallback = form.querySelector("[data-gd-branding-logo-fallback]");
    var logoUrl = null;

    form.addEventListener("input", function (event) {
      var target = event.target;
      if (target.name === "platform_name" && namePreview) {
        namePreview.textContent = target.value.trim() || "GovDesk";
      }
      if (target.name === "platform_subtitle" && subtitlePreview) {
        subtitlePreview.textContent = target.value.trim() || "Ihre souveräne KI-Plattform";
      }
      if (target.name === "primary_color") {
        document.documentElement.style.setProperty("--gd-primary-color", target.value);
        var code = target.closest(".gd-color-control").querySelector("code");
        if (code) code.textContent = target.value;
      }
      if (target.name === "accent_color") {
        document.documentElement.style.setProperty("--gd-accent-color", target.value);
        var accentCode = target.closest(".gd-color-control").querySelector("code");
        if (accentCode) accentCode.textContent = target.value;
      }
    });
    form.addEventListener("change", function (event) {
      var target = event.target;
      if (target.name === "ui_scale") {
        document.documentElement.style.fontSize = target.value + "%";
      }
      if (target.name === "theme_policy" && target.checked) {
        if (target.value === "light" || target.value === "dark") {
          applyMode(target.value);
        } else {
          var config = document.getElementById("gd-ui-config");
          applyMode(config && config.dataset.theme === "dark" ? "dark" : "light");
        }
      }
      if (target.name === "logo" && target.files && target.files[0] && logoPreview) {
        if (logoUrl) URL.revokeObjectURL(logoUrl);
        logoUrl = URL.createObjectURL(target.files[0]);
        logoPreview.src = logoUrl;
        logoPreview.hidden = false;
        if (logoFallback) logoFallback.hidden = true;
      }
      if (preview) preview.dataset.previewActive = "1";
    });
  }

  // Projekt-Seitenleiste: einklappbare Minibar. Nutzerwahl in localStorage;
  // ohne Nutzerwahl gilt der Seiten-Default (data-gd-mini-default, z. B. Editor).
  function initSidenav(root) {
    var nav = (root.querySelector ? root : document).querySelector("#gd-projekt-sidenav");
    if (!nav || nav.dataset.gdMiniInit) return;
    nav.dataset.gdMiniInit = "1";
    var gespeichert = null;
    try { gespeichert = localStorage.getItem("govdesk-sidenav"); } catch (e) { /* egal */ }
    var mini = gespeichert !== null
      ? gespeichert === "mini"
      : nav.dataset.gdMiniDefault === "1";
    var toggle = nav.querySelector("[data-gd-sidenav-toggle]");
    setMini(mini);
    if (toggle) {
      toggle.addEventListener("click", function () {
        mini = !nav.classList.contains("gd-sidenav--mini");
        setMini(mini);
        try { localStorage.setItem("govdesk-sidenav", mini ? "mini" : "voll"); } catch (e) { /* egal */ }
      });
    }
    function setMini(an) {
      nav.classList.toggle("gd-sidenav--mini", an);
      if (!toggle) return;
      var label = an ? "Projektmenü ausklappen" : "Projektmenü einklappen";
      toggle.setAttribute("aria-expanded", String(!an));
      toggle.setAttribute("aria-label", label);
      toggle.title = label;
      toggle.querySelector("[data-gd-sidenav-icon]").textContent = an ? "chevron_right" : "chevron_left";
    }
  }

  // Filter für lange Modell-Auswahllisten (z. B. Melious AI, TrustedTokens, Mistral).
  function initModelFilters(root) {
    var scope = root && root.querySelectorAll ? root : document;
    scope.querySelectorAll("[data-gd-model-filter]").forEach(function (input) {
      if (input.dataset.gdFilterInit) return;
      input.dataset.gdFilterInit = "1";
      var select = document.querySelector(input.getAttribute("data-gd-model-filter"));
      if (!select) return;
      var allOptions = Array.prototype.slice.call(select.options).map(function (opt) {
        return { value: opt.value, text: opt.text };
      });
      input.addEventListener("input", function () {
        var term = input.value.trim().toLowerCase();
        var current = select.value;
        var matches = term
          ? allOptions.filter(function (o) {
              return o.value.toLowerCase().indexOf(term) !== -1 ||
                     o.text.toLowerCase().indexOf(term) !== -1;
            })
          : allOptions;
        select.innerHTML = "";
        matches.forEach(function (o) {
          var opt = document.createElement("option");
          opt.value = o.value;
          opt.textContent = o.text;
          if (o.value === current) opt.selected = true;
          select.appendChild(opt);
        });
      });
    });
  }

  // Filter für die Chat-Liste in der linken Seitenleiste.
  function initChatFilters(root) {
    var scope = root && root.querySelectorAll ? root : document;
    scope.querySelectorAll("[data-gd-chat-filter]").forEach(function (input) {
      if (input.dataset.gdChatFilterInit) return;
      input.dataset.gdChatFilterInit = "1";
      var list = document.querySelector(input.getAttribute("data-gd-chat-filter"));
      if (!list) return;
      input.addEventListener("input", function () {
        var term = input.value.trim().toLowerCase();
        list.querySelectorAll(":scope > li").forEach(function (li) {
          var titleEl = li.querySelector(".chat-titel");
          var title = titleEl ? titleEl.textContent.toLowerCase() : li.textContent.toLowerCase();
          li.hidden = !!term && title.indexOf(term) === -1;
        });
      });
    });
  }

  // Passwort ein-/ausblenden (Login & Setup-Wizard), CSP-konform ohne inline onclick.
  function initPasswordToggles(root) {
    var scope = root && root.querySelectorAll ? root : document;
    scope.querySelectorAll("[data-gd-password-toggle]").forEach(function (btn) {
      if (btn.dataset.gdPwToggleInit) return;
      btn.dataset.gdPwToggleInit = "1";
      btn.addEventListener("click", function () {
        var target = document.getElementById(btn.getAttribute("data-gd-password-toggle") || "");
        if (!target) return;
        var show = target.type === "password";
        target.type = show ? "text" : "password";
        btn.setAttribute("aria-pressed", show ? "true" : "false");
        btn.setAttribute("aria-label", show ? "Passwort verbergen" : "Passwort anzeigen");
        btn.title = show ? "Passwort verbergen" : "Passwort anzeigen";
        var icon = btn.querySelector("i");
        if (icon) icon.textContent = show ? "visibility_off" : "visibility";
      });
    });
  }

  // Nach HTMX-Boost-Swaps neu initialisieren (Body-Inhalt wurde ersetzt).
  document.body.addEventListener("htmx:afterSettle", function (e) {
    if (e.target === document.body) {
      initPage();
      if (e.detail.boosted) focusMain();
      return;
    }
    initModelFilters(e.target);
    initChatFilters(e.target);
    initPasswordToggles(e.target);
  });

  function focusMain() {
    var main = document.getElementById("gd-main-content");
    if (main) main.focus({ preventScroll: true });
  }
  document.body.addEventListener("htmx:historyRestore", function () {
    initPage();
    focusMain();
  });

  // CSRF-Header für ALLE HTMX-Requests aus #gd-csrf setzen. Das Element liegt
  // im Body und wird bei Boost-Swaps miterneuert — anders als <body>-Attribute,
  // die nach einem Boost-Login veralten würden (führte zu 403 bei allen POSTs).
  document.body.addEventListener("htmx:configRequest", function (e) {
    var el = document.getElementById("gd-csrf");
    var token = el && el.getAttribute("data-token");
    if (token) {
      e.detail.headers["X-CSRF-Token"] = token;
    }
  });

  // Globales Feedback: Fortschrittsbalken oben + Warte-Cursor, solange ein
  // HTMX-Request läuft (Zähler für parallele Requests).
  var active = 0;
  function setBusy(delta) {
    active = Math.max(0, active + delta);
    document.body.classList.toggle("gd-loading", active > 0);
  }
  function gdConfirm(question, onOk) {
    var dialog = document.getElementById("gd-confirm-overlay");
    if (!dialog) { if (window.confirm(question)) onOk(); return; }
    if (dialog.open) return;
    document.getElementById("gd-confirm-text").textContent = question;
    var form = dialog.querySelector("form");
    form.onsubmit = function (event) {
      if (!event.submitter || event.submitter.value !== "confirm") return;
      event.preventDefault();
      dialog.close();
      onOk();
    };
    dialog.onclose = function () {
      if (!dialog.open) form.onsubmit = null;
    };
    dialog.showModal();
  }

  function gdAlert(text) {
    var dialog = document.getElementById("gd-alert-overlay");
    if (!dialog) { window.alert(text); return; }
    document.getElementById("gd-alert-text").textContent = text;
    if (!dialog.open) dialog.showModal();
  }

  // Auch für Seiten-Skripte nutzbar (z. B. Explorer-Kontextmenü).
  window.gdConfirm = gdConfirm;
  window.gdAlert = gdAlert;

  // Leichter Markdown-Renderer für LIVE-Vorschau während des Token-Streamings
  // (Chat + Editor-KI-Panel). Die fertige Antwort rendert weiterhin der Server
  // (markdown-it + nh3) — das hier überbrückt nur die Streaming-Phase.
  // Eingabe wird zuerst escaped; es entsteht ausschließlich eigenes Markup.
  window.gdMarkdownLight = function (src) {
    function esc(s) {
      return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    }
    function inline(s) {
      s = esc(s);
      s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
      s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
      s = s.replace(/(^|[^*\w])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>");
      return s;
    }
    var out = [], para = [], codeBuf = [];
    var inCode = false, listTyp = null;
    function closePara() {
      if (para.length) { out.push("<p>" + inline(para.join(" ")) + "</p>"); para = []; }
    }
    function closeList() {
      if (listTyp) { out.push("</" + listTyp + ">"); listTyp = null; }
    }
    var lines = String(src).split("\n");
    for (var i = 0; i < lines.length; i++) {
      var l = lines[i];
      if (/^\s*```/.test(l)) {
        if (inCode) {
          out.push("<pre><code>" + esc(codeBuf.join("\n")) + "</code></pre>");
          codeBuf = []; inCode = false;
        } else { closePara(); closeList(); inCode = true; }
        continue;
      }
      if (inCode) { codeBuf.push(l); continue; }
      var h = l.match(/^(#{1,4})\s+(.*)/);
      if (h) {
        closePara(); closeList();
        var stufe = Math.min(h[1].length + 2, 6);
        out.push("<h" + stufe + ">" + inline(h[2]) + "</h" + stufe + ">");
        continue;
      }
      var ul = l.match(/^\s*[-*+]\s+(.*)/);
      var ol = ul ? null : l.match(/^\s*\d+[.)]\s+(.*)/);
      if (ul || ol) {
        closePara();
        var typ = ul ? "ul" : "ol";
        if (listTyp !== typ) { closeList(); out.push("<" + typ + ">"); listTyp = typ; }
        out.push("<li>" + inline((ul || ol)[1]) + "</li>");
        continue;
      }
      var bq = l.match(/^\s*&gt;\s?(.*)/) || l.match(/^\s*>\s?(.*)/);
      if (bq) { closePara(); closeList(); out.push("<blockquote><p>" + inline(bq[1]) + "</p></blockquote>"); continue; }
      if (/^\s*$/.test(l)) { closePara(); closeList(); continue; }
      para.push(l.trim());
    }
    // Offener Codeblock am Streaming-Ende: trotzdem schon als Code zeigen.
    if (inCode) out.push("<pre><code>" + esc(codeBuf.join("\n")) + "</code></pre>");
    closePara(); closeList();
    return out.join("\n");
  };

  document.body.addEventListener("htmx:confirm", function (e) {
    if (!e.detail.question) { return; }  // kein hx-confirm → normal weiter
    e.preventDefault();
    gdConfirm(e.detail.question, function () { e.detail.issueRequest(true); });
  });

  document.body.addEventListener("htmx:afterSwap", function (e) {
    if (e.target === document.body) return;
    var dialog = e.target.querySelector("dialog[data-gd-preview]");
    if (!dialog || dialog.open) return;
    var trigger = e.detail.requestConfig.elt;
    dialog.addEventListener("close", function () {
      dialog.remove();
      if (trigger && trigger.isConnected) trigger.focus({ preventScroll: true });
    }, { once: true });
    dialog.showModal();
  });

  document.body.addEventListener("click", function (e) {
    var dismiss = e.target.closest("[data-gd-dismiss]");
    if (dismiss) {
      dismiss.closest("dialog").close();
      return;
    }
    if (!e.target.matches("dialog[open]")) return;
    var bounds = e.target.getBoundingClientRect();
    if (e.clientX < bounds.left || e.clientX > bounds.right ||
        e.clientY < bounds.top || e.clientY > bounds.bottom) {
      e.target.close();
    }
  });

  document.body.addEventListener("htmx:beforeRequest", function () { setBusy(1); });
  document.body.addEventListener("htmx:afterRequest", function (e) {
    setBusy(-1);
    // Formulare mit data-reset-on-success nach erfolgreichem Senden leeren.
    // (Ersetzt hx-on, das per new Function() gegen die CSP verstoßen würde.)
    var form = e.target;
    if (
      e.detail && e.detail.successful &&
      form && form.matches && form.matches("form[data-reset-on-success]")
    ) {
      form.reset();
      window.scrollTo(0, document.body.scrollHeight);
    }
  });
})();

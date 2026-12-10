// SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
//
// SPDX-License-Identifier: EUPL-1.2

import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { createInterface } from "node:readline";
import { after, before, test } from "node:test";
import axe from "axe-core";
import { chromium } from "playwright";

const projectPath = "/projects";
const chatPath = "/projects/demo/chats/akten";
const libraryPath = "/projects/demo/editor";
const editorPath = `${libraryPath}/leitfaden`;
const wcagTags = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
let server, origin, browser;

before(async () => {
  server = spawn(process.env.GOVDESK_TEST_PYTHON ?? "python", ["fixture_app.py"], {
    stdio: ["ignore", "pipe", "inherit"],
  });
  const lines = createInterface({ input: server.stdout });
  [origin] = await Promise.race([
    once(lines, "line"),
    once(server, "exit").then(([code]) => {
      throw new Error(`Fixture-Server wurde vorzeitig beendet (${code}).`);
    }),
  ]);
  assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
  browser = await chromium.launch();
}, { timeout: 15_000 });

after(async () => {
  try {
    await browser?.close();
  } finally {
    if (server?.pid && server.exitCode === null && server.signalCode === null) {
      const exited = once(server, "exit");
      server.kill();
      await exited;
    }
  }
});

async function visit(t, path, options = {}) {
  const page = await browser.newPage({ baseURL: origin, ...options });
  t.after(() => page.close());
  page.setDefaultTimeout(5000);
  const response = await page.goto(path);
  assert.equal(response.status(), 200);
  return page;
}

async function assertNoAxeViolations(page) {
  await page.evaluate(axe.source);
  const violations = await page.evaluate(async (tags) => {
    await document.fonts.ready;
    const result = await window.axe.run({
      runOnly: { type: "tag", values: tags },
      resultTypes: ["violations"],
    });
    return result.violations.map(({ id, nodes }) => ({
      rule: id,
      elements: nodes.map(({ target, failureSummary }) => ({
        selectors: target,
        details: failureSummary,
      })),
    }));
  }, wcagTags);
  assert.deepEqual(violations, [], `axe-Verstöße auf ${page.url()}`);
}

async function focusIs(locator) {
  await locator.and(locator.page().locator(":focus")).waitFor();
}

for (const theme of ["light", "dark"]) {
  for (const [label, path] of [
    ["Startseite", "/"],
    ["Anmeldung", "/login"],
    ["Projektübersicht", projectPath],
    ["Chat", chatPath],
    ["Dokumentbibliothek", libraryPath],
    ["Dokumenteditor", editorPath],
  ]) {
    test(`axe · ${label} · ${theme}`, { timeout: 15_000 }, async (t) => {
      const page = await visit(t, path);
      if (theme === "dark") {
        const toggle = page.getByRole("button", { name: "Dunkelmodus" });
        await toggle.click();
        assert.equal(await toggle.getAttribute("aria-pressed"), "true");
      }
      await assertNoAxeViolations(page);
    });
  }
}

test("Sprunglink und Fokus nach HTMX-Seitenwechsel", { timeout: 15_000 }, async (t) => {
  const page = await visit(t, "/");
  await page.keyboard.press("Tab");
  await focusIs(page.getByRole("link", { name: "Zum Hauptinhalt" }));
  await page.keyboard.press("Enter");
  await focusIs(page.getByRole("main"));

  const projects = page.getByRole("link", { name: "Zu den Projekten" });
  await projects.focus();
  await page.keyboard.press("Enter");
  await page.waitForURL(projectPath);
  await focusIs(page.getByRole("main"));
  assert.equal(await page.getByRole("heading", { name: "Projekte", level: 1 }).count(), 1);
});

test("Quellenvorschau lässt sich mit der Tastatur öffnen und schließen", {
  timeout: 15_000,
}, async (t) => {
  const page = await visit(t, chatPath);
  const source = page.getByRole("button", {
    name: /Leitfaden\.pdf.*Fundstelle anzeigen/,
  });
  await source.focus();
  await page.keyboard.press("Enter");

  const dialog = page.getByRole("dialog", { name: "Leitfaden.pdf" });
  await dialog.waitFor();
  await focusIs(dialog.getByRole("button", { name: "Vorschau schließen" }));
  assert.match(await dialog.innerText(), /Ein digitaler Vorgang/);
  await assertNoAxeViolations(page);

  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "hidden" });
  await focusIs(source);
});

test("Bestätigungsdialog beginnt bei Abbrechen und Escape löst keine Aktion aus", {
  timeout: 15_000,
}, async (t) => {
  const page = await visit(t, chatPath);
  const requests = [];
  page.on("request", (request) => {
    if (request.method() === "POST") requests.push(new URL(request.url()).pathname);
  });

  const remove = page.getByRole("button", { name: "Chat löschen" });
  await remove.focus();
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("alertdialog", { name: "Bestätigung" });
  await focusIs(dialog.getByRole("button", { name: "Abbrechen" }));

  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "hidden" });
  await focusIs(remove);
  assert.deepEqual(requests, []);

  await page.keyboard.press("Enter");
  await focusIs(dialog.getByRole("button", { name: "Abbrechen" }));
  await page.keyboard.press("Tab");
  await focusIs(dialog.getByRole("button", { name: "Bestätigen" }));
  const deletePath = `${chatPath}/delete`;
  const confirmed = page.waitForResponse((response) =>
    new URL(response.url()).pathname === deletePath && response.request().method() === "POST"
  );
  await page.keyboard.press("Enter");
  assert.equal((await confirmed).status(), 204);
  assert.deepEqual(requests, [deletePath]);
});

test("Chat bei 320 Pixeln ohne horizontales Scrollen", { timeout: 15_000 }, async (t) => {
  const page = await visit(t, chatPath, { viewport: { width: 320, height: 900 } });
  const history = page.locator("details").filter({ hasText: "Meine Chats" });
  const toggle = history.locator("summary");
  assert.equal(await history.evaluate((element) => element.open), false);
  await toggle.focus();
  await page.keyboard.press("Enter");
  assert.equal(await history.evaluate((element) => element.open), true);
  await page.keyboard.press("Enter");
  assert.equal(await history.evaluate((element) => element.open), false);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await assertNoAxeViolations(page);
});

test("Editor formatiert eine Auswahl per Tastatur und fügt einen Link ein", {
  timeout: 15_000,
}, async (t) => {
  const page = await visit(t, editorPath);
  const content = page.getByRole("textbox", { name: "Dokumentinhalt" });
  const paragraph = content.locator("p");
  await paragraph.evaluate((p) => {
    p.closest("[contenteditable]").focus();
    const range = document.createRange();
    range.selectNodeContents(p);
    window.getSelection().removeAllRanges();
    window.getSelection().addRange(range);
  });
  const bold = page.getByRole("button", { name: "Fett" });
  await bold.focus();
  await page.keyboard.press("Space");
  assert.match(await paragraph.innerHTML(), /<(b|strong)>Eingehende Schreiben/);
  assert.equal(await bold.getAttribute("aria-pressed"), "true");

  await content.press("ControlOrMeta+k");
  const dialog = page.getByRole("dialog", { name: "Link einfügen" });
  const url = dialog.getByRole("textbox", { name: "Link-Adresse" });
  await focusIs(url);
  await url.fill("https://example.com/akten");
  await page.keyboard.press("Enter");
  await dialog.waitFor({ state: "hidden" });
  assert.equal(await paragraph.getByRole("link").getAttribute("href"), "https://example.com/akten");
  await focusIs(content);
});

test("Speichern übernimmt Änderungen, die während einer laufenden Anfrage entstehen", {
  timeout: 15_000,
}, async (t) => {
  const page = await visit(t, editorPath);
  const received = [];
  let releaseFirst;
  const firstWaits = new Promise((resolve) => { releaseFirst = resolve; });
  t.after(releaseFirst);
  await page.route(`**${editorPath}/save`, async (route) => {
    const fields = new URLSearchParams(route.request().postData());
    received.push({ version: fields.get("base_version"), content: fields.get("content") });
    const revision = received.length + 1;
    if (revision === 2) await firstWaits;
    await route.fulfill({ json: { version: revision } });
  });
  const content = page.getByRole("textbox", { name: "Dokumentinhalt" });
  const first = page.waitForRequest(`**${editorPath}/save`);
  await content.fill("Erster Entwurf");
  const firstHtml = await content.innerHTML();
  await content.press("ControlOrMeta+s");
  await first;
  await content.fill("Zweiter Entwurf");
  const secondHtml = await content.innerHTML();
  const second = page.waitForResponse((response) =>
    response.url().endsWith(`${editorPath}/save`) &&
    new URLSearchParams(response.request().postData()).get("base_version") === "2"
  );
  await page.getByRole("button", { name: "Speichern" }).click();
  releaseFirst();
  await second;
  await page.getByRole("status").filter({ hasText: /^Gespeichert$/ }).waitFor();
  assert.deepEqual(received, [
    { version: "1", content: firstHtml },
    { version: "2", content: secondHtml },
  ]);
});

test("Bibliothek filtert Einträge und bietet Verschieben per Tastatur an", {
  timeout: 15_000,
}, async (t) => {
  const page = await visit(t, libraryPath, { viewport: { width: 320, height: 900 } });
  const search = page.getByRole("searchbox", { name: "In diesem Ordner suchen" });
  await search.fill("Leitfaden");
  await page.getByRole("status").filter({ hasText: /^1 Treffer$/ }).waitFor();
  assert.equal(await page.getByRole("link", { name: "Archiv Ordner" }).count(), 0);

  const actions = page.getByRole("button", { name: "Aktionen für Leitfaden zur Aktenführung" });
  await actions.focus();
  await page.keyboard.press("Enter");
  const menu = page.getByRole("dialog", { name: "Aktionen" });
  await menu.waitFor();
  await page.keyboard.press("Escape");
  await menu.waitFor({ state: "hidden" });
  await focusIs(actions);

  await page.keyboard.press("Enter");
  await menu.getByRole("button", { name: "Verschieben" }).press("Enter");
  const move = page.getByRole("dialog", { name: "Eintrag verschieben" });
  await focusIs(move.getByRole("combobox", { name: "Zielordner" }));
  assert.equal(await move.getByRole("combobox").inputValue(), "archiv");
  await page.keyboard.press("Escape");
  await focusIs(actions);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
});

test("Die Rückkehr zur Bibliothek speichert den offenen Entwurf", { timeout: 15_000 }, async (t) => {
  const page = await visit(t, editorPath);
  let release;
  const pause = new Promise((resolve) => { release = resolve; });
  t.after(release);
  await page.route(`**${editorPath}/save`, async (route) => {
    await pause;
    await route.fulfill({ json: { version: 2 } });
  });
  const request = page.waitForRequest(`**${editorPath}/save`);
  await page.getByRole("textbox", { name: "Dokumentinhalt" }).fill("Entwurf vor dem Wechsel");
  await page.getByRole("navigation", { name: "Dokumentpfad" })
    .getByRole("link", { name: "Dokumente" }).press("Enter");
  const payload = new URLSearchParams((await request).postData());
  assert.match(payload.get("content"), /Entwurf vor dem Wechsel/);
  assert.equal(new URL(page.url()).pathname, editorPath);
  release();
  await page.waitForURL(libraryPath);
  await page.getByRole("heading", { name: "Dokumentbibliothek" }).waitFor();
});

test("Schmale Editor-Ansicht hat einklappbare Werkzeuge und Export im Lesemodus", {
  timeout: 15_000,
}, async (t) => {
  const page = await visit(t, editorPath, {
    viewport: { width: 320, height: 900 },
  });
  const tools = page.locator("details").filter({ has: page.locator("summary", { hasText: "Formatierung" }) });
  const toggle = tools.locator("summary");
  assert.equal(await tools.evaluate((element) => element.open), false);
  await toggle.press("Enter");
  await page.getByRole("button", { name: "Fett" }).waitFor();
  await toggle.press("Enter");
  await page.getByRole("button", { name: "Fett" }).waitFor({ state: "hidden" });
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));

  const assistant = page.getByRole("button", { name: "KI-Assistent", exact: true });
  await assistant.press("Enter");
  await focusIs(page.getByRole("textbox", { name: "Frage an den KI-Assistenten" }));
  await page.keyboard.press("Escape");
  await focusIs(assistant);

  assert.equal((await page.goto(`${editorPath}?read_only=true`)).status(), 200);
  assert.equal(await page.getByRole("textbox", { name: "Dokumentinhalt" }).count(), 0);
  await page.locator("summary").filter({ hasText: "Exportieren" }).press("Enter");
  const word = page.getByRole("link", { name: "Word (DOCX)" });
  await word.waitFor();
  assert.equal(await word.getAttribute("href"), `${editorPath}/export?format=docx`);
  await assertNoAxeViolations(page);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
});

test("Die Dokumentgliederung führt per Tastatur zur Überschrift", { timeout: 15_000 }, async (t) => {
  const page = await visit(t, editorPath);
  await page.locator("summary", { hasText: "Dokumentgliederung" }).press("Enter");
  const outline = page.getByRole("navigation", { name: "Dokumentgliederung" });
  await outline.getByRole("button", { name: "Digitale Aktenführung" }).press("Enter");
  const content = page.getByRole("textbox", { name: "Dokumentinhalt" });
  await focusIs(content);
  assert.equal(await page.evaluate(() => getSelection().anchorNode.textContent), "Digitale Aktenführung");
});

test("Tabellen und Bilder bleiben nach dem Speichern im Dokument", { timeout: 15_000 }, async (t) => {
  const page = await visit(t, editorPath);
  const saved = [];
  await page.route(`**${editorPath}/save`, async (route) => {
    saved.push(new URLSearchParams(route.request().postData()).get("content"));
    await route.fulfill({ json: { version: saved.length + 1 } });
  });

  await page.getByRole("button", { name: "Tabelle", exact: true }).press("Enter");
  const tableDialog = page.getByRole("dialog", { name: "Tabelle einfügen" });
  await tableDialog.getByRole("spinbutton", { name: "Spalten" }).fill("2");
  await tableDialog.getByRole("spinbutton", { name: "Zeilen" }).fill("2");
  await tableDialog.getByRole("textbox", { name: "Tabellenbeschriftung (optional)" }).fill("Aktenstatus");
  await tableDialog.getByRole("button", { name: "Tabelle einfügen" }).press("Enter");
  const table = page.locator("#editor-rte table");
  await table.waitFor();
  assert.equal(await table.locator("caption").textContent(), "Aktenstatus");
  assert.equal(await table.locator('th[scope="col"]').count(), 2);
  assert.equal(await table.locator("tbody td").count(), 2);
  await page.keyboard.insertText("Vorgang");
  await page.keyboard.press("Tab");
  await page.keyboard.insertText("Status");
  await page.keyboard.press("Tab");
  await page.keyboard.insertText("Akte prüfen");
  assert.equal(await table.locator("th").nth(1).textContent(), "Status");
  assert.equal(await table.locator("td").first().textContent(), "Akte prüfen");

  await page.locator("#editor-rte h1").click();
  await page.getByRole("button", { name: "Bild", exact: true }).press("Enter");
  const imageDialog = page.getByRole("dialog", { name: "Bild einfügen" });
  await imageDialog.getByLabel("Bilddatei").setInputFiles({
    name: "beispiel.png",
    mimeType: "image/png",
    buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAABAAAAAMCAIAAADkharWAAAAGklEQVR4nGNkcKtgIAUwkaSaYVQDcWA4BCsA0F8A1qeR/qoAAAAASUVORK5CYII=", "base64"),
  });
  await imageDialog.getByRole("textbox", { name: "Alternativtext" }).fill("Blaue Musterfläche");
  await imageDialog.getByRole("button", { name: "Bild einfügen" }).press("Enter");
  const image = page.getByRole("img", { name: "Blaue Musterfläche" });
  await image.waitFor();
  assert.ok(await image.evaluate((img) => img.complete && img.naturalWidth === 16));

  await page.getByRole("button", { name: "Speichern" }).press("Enter");
  await page.getByRole("status").filter({ hasText: /^Gespeichert$/ }).waitFor();
  assert.match(saved.at(-1), /<caption>Aktenstatus<\/caption>/);
  assert.match(saved.at(-1), /<th scope="col">Status<\/th>/);
  assert.match(saved.at(-1), /alt="Blaue Musterfläche"/);
  assert.match(saved.at(-1), /src="data:image\/png;base64,/);
});

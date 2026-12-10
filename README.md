<!--
SPDX-FileCopyrightText: 2026 GovernmentDesk-Mitwirkende

SPDX-License-Identifier: EUPL-1.2
-->

# GovernmentDesk

**KI für die öffentliche Verwaltung mit nachvollziehbaren Quellen.**

GovernmentDesk macht interne Dokumente und Webquellen im Chat durchsuchbar.
So können Mitarbeitende etwa nach einem Schritt in der digitalen Aktenführung
fragen und den einschlägigen Abschnitt im Leitfaden direkt öffnen. Die Software
lässt sich selbst betreiben. Modelle, Quellen und Rechte werden pro Projekt
eingerichtet.

[Schnellstart](#schnellstart) · [Funktionen](#funktionen) · [Einblicke](#einblicke-in-die-oberfläche) · [Barrierefreiheit](#barrierefreiheit) · [Betrieb](#betrieb) · [Mitmachen](#mitmachen)

![Chat zur digitalen Aktenführung mit einer Frage, einer Antwort in drei Schritten und zwei Fundstellen in der Quellenleiste](docs/screenshots/chat-mit-quellen.webp)

*Beispielansicht. Die Quellenleiste führt zu den Passagen, auf denen die Antwort beruht.*

## Schnellstart

Sie benötigen **Docker Compose** und einen aus dem App-Container erreichbaren
**Ollama-Dienst für Embeddings**. Für die Antwortgenerierung können Sie im
Einrichtungsassistenten Ollama oder einen anderen unterstützten Anbieter wählen.

1. Stellen Sie auf dem Ollama-Host `bge-m3` bereit. Wenn auch die Antworten lokal
   erzeugt werden sollen, laden Sie zusätzlich ein Chatmodell.

   ```bash
   ollama pull bge-m3
   ollama pull gemma3:4b
   ```

2. Legen Sie bei einer frischen Installation die `.env` an und erzeugen Sie
   einen Schlüssel für `GOVDESK_SECRET_KEY`.

   ```bash
   cp .env.example .env
   python3 -c "import secrets; print(secrets.token_urlsafe(48))"
   ```

   Tragen Sie den erzeugten Schlüssel und die erreichbare Adresse des
   Ollama-Dienstes als `GOVDESK_OLLAMA_BASE_URL` in die Datei ein.
   Bei Docker Desktop ist `http://host.docker.internal:11434` eine
   mögliche Adresse für Ollama auf dem Host.

3. Starten Sie den Stack und öffnen Sie [GovernmentDesk im Browser](http://localhost:8000).

   ```bash
   docker compose up -d --wait
   ```

   Der Einrichtungsassistent prüft Dienste und Modelle und legt das erste
   Administratorkonto an.

Öffnen Sie anschließend **Projekte → Neues Projekt**. Laden Sie ein Dokument in
die **Wissensbasis**, warten Sie auf die Verarbeitung und stellen Sie im **Chat**
eine Frage zum Inhalt.

## Funktionen

| Bereich | Was Sie damit tun können |
| --- | --- |
| **Wissensbasis** | Dateien wie PDF, DOCX, ODT, XLSX, PPTX, TXT, Markdown und HTML hochladen. Quellen per [REST-API](http://localhost:8000/api/docs), Internet-Agent oder Connector ergänzen und synchronisieren. |
| **Quellenprüfung** | Die verwendete Passage aus dem Chat öffnen. In der Projektverwaltung stehen zusätzlich Rang, Bewertung und Text der gefundenen Abschnitte zur Verfügung. |
| **Modelle und Profile** | Modell, Prompt, Temperatur, Sammlungen und Suchparameter in wiederverwendbaren Chatprofilen festlegen. |
| **Verwaltung** | Rollen pro Projekt vergeben, lokale Konten oder OIDC verwenden, API-Schlüssel verwalten und Vorgänge im Audit-Log nachvollziehen. |

Zu den Connectors gehören Nextcloud, Notion und Bundesgesetze aus dem
[QuantLaw-Archiv](https://github.com/QuantLaw/gesetze-im-internet). Für Scans und
Bilder steht optional OCR über ein Vision-Modell zur Verfügung.

Für die Antwortgenerierung stehen Ollama lokal und in der Cloud, Mistral Cloud,
Privatemode.ai, TrustedTokens, Melious AI, STACKIT AI Model Serving und
Hetzner AI Inference zur Auswahl. Eigene OpenAI-kompatible Endpunkte lassen
sich ebenfalls konfigurieren.

### Chatmodi

| Modus | Verhalten |
| --- | --- |
| **Chat mit Wissensbasis (RAG)** | Sucht in den ausgewählten Projektquellen und belegt die Antwort mit Fundstellen. |
| **RAG mit Modellwissen als Fallback** | Greift auf Modellwissen zurück, wenn die Suche keine passende Projektquelle findet. Die Oberfläche kennzeichnet diesen Fall. |
| **Modellchat** | Sendet die Frage direkt an das Modell. Die Oberfläche zeigt an, dass die Projekt-Wissensbasis ausgeschaltet ist. |

Der Fallback wird pro Projekt konfiguriert. Für Modellchats gibt es zusätzlich
eine plattformweite Freigabe.

### Von der Datei zur Fundstelle

Der Worker extrahiert Text, zerlegt ihn in Abschnitte und erstellt Embeddings.
Qdrant liefert passende Abschnitte zur Frage. Ein optionaler Reranker sortiert
die Treffer neu, bevor das Sprachmodell den Projektkontext erhält.

```mermaid
flowchart LR
    A["Dateien, Webquellen und Connectoren"] --> B["Textabschnitte und Embeddings"]
    B --> C["Qdrant"]
    Q["Frage"] --> D["Suche und optionales Reranking"]
    C --> D
    D --> E["Sprachmodell"]
    E --> F["Antwort mit Fundstellen"]
```

## Einblicke in die Oberfläche

Die Screenshots zeigen die aktuelle Anwendung mit fiktiven Projekten und Dokumenten.

### Startseite

![Startseite mit der Schaltfläche „Zu den Projekten“ und drei Schritten vom Projekt zur Frage im Chat](docs/screenshots/startseite.webp)

### Projektübersicht

![Beispielprojekte mit Beschreibung, Dokumentenzahl, Mitgliedern und Datum der letzten Nutzung](docs/screenshots/projektuebersicht.webp)

### Dokumenteditor

![Dokumenteditor mit einem Leitfaden auf einer A4-Seite, gruppierten Formatierungswerkzeugen und Schaltflächen zum Speichern und Exportieren](docs/screenshots/dokumenteditor.webp)

### Fundstelle im Dunkelmodus

![Geöffnete Quellenvorschau mit Dateiname, Seitenzahl und markiertem Textabschnitt](docs/screenshots/fundstelle-dunkel.webp)

## Barrierefreiheit

Die Oberfläche nutzt das [KERN-Designsystem](https://www.kern-ux.de/) und bietet
einen Sprunglink zum Hauptinhalt, sichtbare Tastaturfokusse, beschriftete
Navigation und einen Hell- und Dunkelmodus. Dialoge lassen sich mit Escape
schließen. Die zitierte Passage steht in der PDF-Quellenvorschau auch als Text bereit.

`make test-a11y` prüft Startseite, Anmeldung, Projektübersicht und Chat mit
**axe-core** in beiden Farbschemata. **Playwright** testet außerdem den Sprunglink,
den Fokus nach einem Seitenwechsel, die Tastaturbedienung der Dialoge und den
Chat bei 320 Pixeln. Der Testserver rendert die produktiven Templates mit
Beispieldaten und benötigt keine Datenbank oder Modelldienste. Die Tests
ergänzen manuelle Prüfungen mit Screenreadern.

Die Installation der Testwerkzeuge steht in der
[Anleitung für Mitwirkende](CONTRIBUTING.md#barrierefreiheit-im-browser).

## Betrieb

GovernmentDesk besteht aus einer FastAPI- und HTMX-Anwendung, einem Worker
für Hintergrundaufgaben, PostgreSQL, Qdrant und dem optional nutzbaren
Reranker. Compose verwaltet App, Worker und Infrastruktur. Modell- und
Identitätsdienste werden separat angebunden.

### TLS und Streaming

Setzen Sie für den Produktionsbetrieb einen TLS-terminierenden Reverse-Proxy
ein und aktivieren Sie `GOVDESK_COOKIE_SECURE=true`. Der Proxy muss die
gestreamten Chatantworten ohne Pufferung weiterleiten. Die folgende
nginx-Konfiguration zeigt die dafür nötigen Einstellungen.

```nginx
location / {
    proxy_pass http://127.0.0.1:8000;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_buffering off;
    proxy_read_timeout 300s;
}
```

Verwenden Sie ein eigenes `POSTGRES_PASSWORD` und sichern Sie PostgreSQL,
Qdrant, die Dateiablage und `GOVDESK_SECRET_KEY`. Sensible
Laufzeiteinstellungen werden verschlüsselt in PostgreSQL gespeichert.
Die Hinweise zur Meldung von Schwachstellen stehen in der [SECURITY.md](SECURITY.md).

### Lokale Modelle und Offline-Betrieb

Halten Sie die verwendeten Container-Images und Modellartefakte vor der
Inbetriebnahme bereit. Laden Sie Chat- und Embedding-Modelle auf dem
Ollama-Host vorab. Dessen Hardware und Modellablage werden dort verwaltet.
Der Reranker nutzt das Compose-Volume `reranker_cache`. Für den Offline-Betrieb
stellen Sie dort die benötigten Gewichte vorab bereit und setzen
`HF_HUB_OFFLINE=1` im Reranker-Container.

### Anmeldung über OIDC

Richten Sie einen erreichbaren Identitätsanbieter wie Keycloak ein. Issuer,
Client-ID und Client-Secret lassen sich im Einrichtungsassistenten oder unter
**Einstellungen → Anmeldung** hinterlegen. Die Redirect-URI des OIDC-Clients
lautet bei der Beispieldomain `https://govdesk.example.de/auth/oidc/callback`.
Bei einer nativen Installation können die Optionen aus der
[Beispielkonfiguration](.env.example) auch über Umgebungsvariablen gesetzt werden.

Ein erstes Administratorkonto lässt sich bei Bedarf über die Kommandozeile anlegen.

```bash
docker compose exec app govdesk createadmin --username admin
```

## Mitmachen

Starten Sie die isolierte Entwicklungsumgebung direkt mit Compose oder
verwenden Sie Python 3.14 und `uv` für die lokale Entwicklung mit Autoreload.

```bash
docker compose -f docker-compose.dev.yml up --build
```

```bash
make setup
make dev
```

| Befehl | Zweck |
| --- | --- |
| `make hilfe` | Verfügbare Entwicklungsbefehle anzeigen |
| `make test` | Linting, Typprüfung und Unit-Tests ausführen |
| `make test-a11y` | Barrierefreiheit in Chromium prüfen |
| `make smoke` | Den Test gegen eine laufende, eingerichtete Instanz ausführen |

In der [Anleitung für Mitwirkende](CONTRIBUTING.md) stehen der Entwicklungsablauf
und die Testeinrichtung. Geplante Arbeiten sind in der [Roadmap](ROADMAP.md) erfasst.

## Lizenz

GovernmentDesk steht unter der [European Union Public Licence 1.2](LICENSE).

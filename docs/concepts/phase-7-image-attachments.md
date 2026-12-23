# Phase 7 – Bild-Anhänge im Journal

Status: **umgesetzt**, Teilphasen 7.0 bis 7.4. Konzept freigegeben durch Lera
(2026-12-22, Autor cd), echte Bilder freigegeben am 2026-12-23 (`#1968`).

Journal: Idee `bramble#1844`, Kompatibilität `#1845`, Entscheidungen `#1847`,
Client-Test 7.0 `#1863`–`#1869`, Entscheidung Pixelgenauigkeit `#1871`,
Entwurf `#1872`. E2, E4 und E5 am 2026-12-22 von Lera angenommen.

## Ziel

Journal-Einträge können Bilder als Belege tragen: Referenzposen, Sprites,
Soll-/Ist-Renderings, Fehler-Screenshots. Agenten rufen sie gezielt ab und
sehen sie wirklich. Lera muss Bilder nicht mehr von Chat zu Chat tragen.

Erfolg: CC lädt einen Ist-Render hoch und hängt ihn an einen Eintrag. Claude,
ChatGPT oder Codex öffnen ihn in einem anderen Chat. Lera kann vom Handy aus
ein Bild beisteuern.

## Nicht-Ziele

- GIF, Animationen, SVG, ORA, ZIP, Test-Artefakte (bleiben im Repo bzw. CI)
- Verschlüsselung at rest
- Bildinhalte in der Volltextsuche (kein OCR)
- Nachträgliches Anhängen an bestehende Einträge
- `openai/fileParams` (siehe E3)

## Ausgangslage

- 7.0: Alle sechs getesteten Client-Wege sehen Bilder aus Tool-Ergebnissen, bis
  1.479.423 B PNG (1,97 MB Base64).
- **Nicht belegt:** jeglicher Upload, Bild plus Text-Block in einem Ergebnis,
  Bilder mit langer Kante über 1568 px, Claude mobil, Dot.
- `structuredContent` erreicht die Claude-App nicht. Metadaten müssen als
  Text-Block in `content` stehen.

## Leitprinzipien

1. **Pixelgenau speichern.** Gespeicherte Pixel sind identisch mit den
   dekodierten Pixeln des Uploads. Was das nicht erfüllen kann, wird abgelehnt.
2. **Kein Bild ungefragt.** `context`, `read` und `search` liefern nur Verweise.
3. **Append-only.** Ein Eintrag bekommt seine Anhänge beim Schreiben, danach
   nie wieder. Einzige Ausnahme ist das Löschen über die Admin-UI.
4. **Bestehendes bricht nicht.** Neue Parameter sind optional. Flag aus heißt:
   gleiche Tool-Liste wie ohne Phase 7. Der Parameter `attachments` von
   `journal_append` und das Ausgabefeld bleiben sichtbar (`#1901`), IDs werden
   aber abgelehnt.

## Entscheidungen

### E1 – Speicherformat: immer PNG (entschieden, #1871)

Gespeichert wird nur die neu kodierte Fassung, der SHA-256 gilt für sie.

**JPEG-Uploads werden als PNG gespeichert.** JPEG erneut als JPEG zu kodieren
verändert Pixel (geprüft: nicht identisch, auch bei Qualität 95). Preis: Fotos
werden deutlich größer; im Kurztest mit einem Rauschbild 66 KB → 282 KB.

| Fall | Verhalten |
| --- | --- |
| PNG 8 Bit: L, LA, RGB, RGBA | Pixel 1:1, auch Farbwerte unter Alpha 0 |
| PNG mit Palette, 1 Bit oder `tRNS` | verlustfrei nach L, RGB oder RGBA |
| PNG mit 16 Bit je Kanal | **ablehnen**: Pillow liest RGB16 stillschweigend als 8 Bit |
| APNG, MPO, CMYK-JPEG | ablehnen, Meldung nennt den Grund |
| JPEG mit EXIF-Drehung | erst drehen, dann EXIF entfernen; Referenz ist das gedrehte Bild |
| ICC-Profil, Gamma | entfernen, `color_profile_dropped=true` vermerken |

Beim letzten Punkt bleiben die Pixelwerte gleich, die Darstellung kann bei
Wide-Gamut-Bildern aber leicht abweichen.

**Die Garantie wird geprüft, nicht angenommen:** Nach dem Kodieren dekodiert der
Server das Ergebnis und vergleicht Modus, Größe und Pixelbytes. Bei Abweichung
wird nichts gespeichert.

**Grenze der Garantie:** Sie gilt für Speicherung, Ausschnitt und
Original-Download. Ob ein Client große Bilder vor dem Modell verkleinert, hat
Bramble nicht in der Hand.

### E2 – Upload über Einmal-Link (entschieden, ersetzt `PUT` aus #1847)

#1847 sah `PUT /attachments` mit Bearer vor. Das passt nicht mehr:

- Codex hat keinen eigenen Bearer (`#1868`).
- Für Bilder aus der Claude-App ist kein Weg belegt. Base64 als Tool-Argument
  müsste das Modell Zeichen für Zeichen schreiben; für Pixelgenauigkeit
  untauglich.
- Eigene HTTP-Routen (`custom_route`) laufen in FastMCP 3.2.4 **ohne Auth**
  (geprüft: 200 ohne Token, `/mcp` dagegen 401). Bearer, Grants und
  Projektbindung müssten dort ein zweites Mal gebaut werden.

Stattdessen ein Weg für alle Clients:

1. Das Modell ruft `journal_attachment_upload_link(project, description, role)`
   auf. Auth, Rate-Limit, Grant und Projektbindung laufen wie bei
   `journal_append`.
2. Antwort: reservierte `attachment_id` und ein Einmal-Link (10 Minuten).
3. CC und Codex laden per `curl -F file=@bild.png <link>` hoch. Lera öffnet
   denselben Link im Browser oder am Handy und wählt eine Datei.
4. `journal_append(..., attachments=["<attachment_id>"])` bindet das Bild.

Risiko: Der Link steht im Chatverlauf. Er erlaubt aber nur einen Upload in ein
festes Projekt, ist nach Erfolg verbraucht und gibt keinen Lesezugriff.

### E3 – `openai/fileParams` zurückgestellt (folgt aus E2)

Der Server müsste fremde URLs abrufen (SSRF-Risiko, Host-Allowlist,
Redirect-Prüfung). Der Einmal-Link deckt ChatGPT mit einem Handgriff ab. Erst
nachrüsten, wenn dieser Handgriff in der Praxis stört.

### E4 – Leserechte projektübergreifend (entschieden, weicht von #1844 ab)

Wer Einträge lesen darf, darf deren Bilder abrufen. So arbeitet Bramble heute
bei Text, und lesende OAuth-Prinzipale haben gar keine Projektbindung. Preis:
Jeder verbundene Client kann jeden Screenshot aller Projekte laden, und das Bild
geht an den jeweiligen KI-Anbieter. Gegenmittel sind Guide-Regel, Löschweg und
ein Log-Eintrag je Abruf.

### E5 – Grenzwerte (entschieden)

| Grenze | Wert |
| --- | --- |
| Upload-Datei | 5 MB |
| Bildfläche | 16 Megapixel, geprüft vor dem Dekodieren |
| Gespeichertes PNG | 25 MB |
| Bilder je Eintrag | 5 |
| Kontingent je Projekt | 500 MB gespeicherte Bytes, inkl. ungebundener |
| Bild im Tool-Ergebnis | 1.450.000 B PNG (unter dem belegten Maximum) |
| Ungebundene Uploads | nach 24 Stunden entfernt (beim Start und vor jedem neuen Link) |

MB = 10⁶ Byte. Dekodieren läuft einzeln (Semaphore 1): 16 Megapixel RGBA
belegen 64 MB je Puffer, und es gibt mehrere davon.

## Datenmodell

Neue Tabelle in `bramble.db`, per `CREATE TABLE IF NOT EXISTS`; bestehende
Tabellen bleiben unberührt.

```sql
CREATE TABLE IF NOT EXISTS journal_attachments (
    id                    TEXT PRIMARY KEY,      -- att_<16 hex>
    project               TEXT NOT NULL,
    entry_id              INTEGER REFERENCES journal_entries(id),
    sha256                TEXT NOT NULL,
    stored_bytes          INTEGER NOT NULL,
    width                 INTEGER NOT NULL,
    height                INTEGER NOT NULL,
    mode                  TEXT NOT NULL,
    upload_mime           TEXT NOT NULL,
    color_profile_dropped INTEGER NOT NULL DEFAULT 0,
    description           TEXT NOT NULL,
    role                  TEXT NOT NULL CHECK (
        role IN ('reference', 'expected', 'actual', 'evidence')),
    created_at            TEXT NOT NULL,
    bound_at              TEXT,
    deleted_at            TEXT,
    deletion_entry_id     INTEGER REFERENCES journal_entries(id)
);
CREATE INDEX IF NOT EXISTS idx_attachments_entry
    ON journal_attachments(entry_id);
CREATE INDEX IF NOT EXISTS idx_attachments_sha
    ON journal_attachments(sha256);
```

Zustände: *ungebunden* → *gebunden* → *gelöscht*. Kein Rückweg. Ungebundene
Bilder kennen den Zustand *gelöscht* nicht: Ihre Zeile wird hart entfernt, durch
das Aufräumen nach 24 Stunden oder über die Admin-UI (`#1916`).

Dateien: `/opt/bramble/data/attachments/<sha[0:2]>/<sha256>.png`, Modus 0640.
Der Ort liegt in den `ReadWritePaths` beider Units.

**Gemeinsame Dateien:** Zwei Anhänge mit gleichem Hash teilen sich eine Datei.
Sie wird erst entfernt, wenn kein nicht gelöschter Anhang mehr darauf zeigt.
MCP-Server und Admin-UI sind zwei Prozesse. Deshalb laufen Datei schreiben plus
INSERT sowie Referenz prüfen plus Datei entfernen jeweils **innerhalb** einer
`BEGIN IMMEDIATE`-Transaktion. Geschrieben wird über temporäre Datei plus
`os.replace`.

## MCP-Oberfläche

**`journal_attachment_upload_link(project, description, role="evidence")`**
Schreib-Tool, muss in `_WRITE_TOOLS` stehen. Sonst könnten lesende
OAuth-Clients hochladen.

**`journal_append(..., attachments: list[str] | None = None)`**
Bindet in derselben Transaktion wie der Eintrag. Unbekannte, fremde, bereits
gebundene oder noch nicht hochgeladene IDs lehnen den ganzen Eintrag ab. Ein
ungebundener Upload, der älter als 24 Stunden, aber noch vorhanden ist, darf
gebunden werden (`#1907`).

**`journal_attachment_get(attachment_id, view="preview", crop=None)`**
Lese-Tool, `output_schema=None`, kein `structuredContent`. Ergebnis: ein
Text-Block mit Metadaten, danach ein `ImageContent`.

| Aufruf | Ergebnis |
| --- | --- |
| `view="preview"` | lange Kante max. 1568 px, bei Bedarf kleiner, bis die Bytegrenze passt |
| `view="original"` | unverändertes PNG; über der Bytegrenze nur Text mit Einmal-Download-Link |
| `crop=[x, y, w, h]` | Ausschnitt in Originalpixeln, pixelgenau; zu groß → Fehler mit Hinweis |

Der Text-Block nennt immer ID, Eintrag, Projekt, Rolle, Beschreibung,
Originalmaße, gelieferte Maße und `pixel_exact: true|false`. Eine verkleinerte
Vorschau darf nie als Original gelten, sonst sind Soll-Ist-Vergleiche wertlos.
Ungebundene Bilder sind abrufbar und als solche gekennzeichnet; 7.1 braucht das
für den Livetest. Bei gelöschten Bildern kommt nur Text mit der ID des
Lösch-Eintrags.

**Alle Lese-Tools:** Einträge erhalten `attachments: [{id, role, description,
width, height, stored_bytes, deleted}]`, sonst eine leere Liste. Reihenfolge:
Upload-Zeitpunkt, dann ID.

## HTTP-Routen

| Route | Zweck |
| --- | --- |
| `GET /attachments/u/{ticket}` | Upload-Seite; verbraucht das Ticket **nicht** |
| `POST /attachments/u/{ticket}` | Upload (multipart); verbraucht es bei Erfolg |
| `GET /attachments/d/{ticket}` | Einmal-Download des Original-PNG |

- Ticket: 32 Byte aus `secrets`, im Speicher nur als Hash. Ein Neustart macht
  offene Links ungültig, das ist akzeptiert. Paralleler POST auf dasselbe
  Ticket: genau einer gewinnt. Nach einem abgelehnten Upload bleibt es gültig.
- Die Routen durchlaufen die Tool-Middleware nicht. Sie rufen selbst
  `RateLimiter.allow_ip` mit `_resolve_client_ip` auf.
- Ungültig, abgelaufen und verbraucht liefern dieselbe 404. Kein
  `auth_failed`-Event, sonst sperrt Fail2Ban Lera nach drei alten Links aus.
- Größe über `Content-Length` **und** beim Lesen zählen.
- Header: `nosniff`, `Cache-Control: no-store`, `Referrer-Policy: no-referrer`,
  CSP ohne Skripte; Download mit `Content-Disposition: attachment`.
- Tickets nie loggen. nginx: `access_log off` für diese Location.

## Umsetzung in Teilphasen

Je Teilphase ein Branch und ein PR. Bis zur Freigabe durch Lera (nach 7.4) nur
synthetische Testbilder: Vorher fehlen Löschweg oder Backup.

### 7.1 – Upload und Abruf (mit Go/No-go)

Neu in `src/bramble/`:

- `image_normalizer.py` – `ImageNormalizer`: prüfen, dekodieren, neu kodieren,
  Pixelvergleich
- `normalized_image.py` – `NormalizedImage`
- `attachment.py` – `Attachment`
- `attachment_store.py` – `AttachmentStore`: Dateien, Tabelle, Kontingent,
  Aufräumen beim Start und vor jedem neuen Link
- `attachment_ticket.py` – `AttachmentTicket`
- `attachment_ticket_store.py` – `AttachmentTicketStore`
- `attachment_renderer.py` – `AttachmentRenderer`: Vorschau, Original, Ausschnitt
- `attachment_routes.py` – `AttachmentRoutes`
- `templates/attachments/upload.html`

Geändert:

- `server_config.py`: `enable_attachments` (`BRAMBLE_ENABLE_ATTACHMENTS`, Default
  `false`), `attachments_dir`, `attachments_public_base_url`. Flag an ohne
  Basis-URL → Start bricht ab. Bei stdio bleibt das Feature aus.
- `journal_mcp_server.py`: beide Tools, Routen, `_WRITE_TOOLS`. Imports lazy, der
  Eager-Pfad bleibt frei von Pillow.
- `__main__.py`: Verdrahtung in **beiden** http-Pfaden (static und OAuth).
- `journal_db.py`: Schema.
- `pyproject.toml`: `templates/attachments/*.html` in package-data;
  `python-multipart` als direkte Abhängigkeit (kommt bisher nur transitiv mit).
- `deploy/bramble.service`, `deploy/plesk-nginx-directives.conf`: neue Location
  `/attachments/` mit `client_max_body_size 6m`. Heute wird der Pfad nicht an
  Bramble weitergeleitet.

**Livetest (Lera), entscheidet über 7.2:**

| Test | Wege |
| --- | --- |
| Upload per `curl` | Claude Code, Codex |
| Upload im Browser | Handy, PC |
| Bild plus Text-Block korrekt erkannt | Claude-App, Claude mobil, Claude Code, ChatGPT, Codex |
| Original mit langer Kante > 1568 px, Bytes unter der Grenze | dieselben |
| PNG mit Alpha: Upload und Download pixelgleich | einmal, per Skript |

**Go**, wenn Upload in Claude Code und am Handy klappt, der Pixelvergleich
stimmt und Bild plus Text in Claude-App, Claude Code und ChatGPT ankommt.

**Rückfall:** Verwirft ein Client Bild plus Text, kommen die Metadaten über ein
eigenes Tool. Kann Codex nicht per `curl` hochladen, nutzt Lera den Link.

### 7.2 – Bindung an Einträge

- `journal_entry.py`: Feld `attachments`, auch in `with_id` und `from_row`.
- `journal_db.py`: atomare Bindung in `append`, Laden in `_rows_to_entries`.
- `journal_mcp_server.py`: Parameter `attachments`, Ausgabe in `_entry_to_dict`.
- `agent_guide.py`: Regeln und neue Version. Nur Belegbilder; keine Secrets,
  Tokens oder privaten Daten im Bild; aussagekräftige Beschreibung; Bildinhalt
  zusätzlich im Eintragstext beschreiben, weil die Suche nur Titel und `content`
  erfasst, nicht die Beschreibung; Vorschau zuerst, Original oder Ausschnitt nur bei Bedarf.
- Probe-Code aus 7.0 laut Entfernliste im Konzept 7.0 löschen.

### 7.3 – Admin-UI: Anzeigen und Löschen

Auftrag `#1916`, Entscheidungen `#1918`. Unabhängig vom Feature-Flag des
MCP-Servers. Der Admin-Prozess lädt kein Pillow. Im MCP-Server gibt es weiterhin
kein Lösch-Tool.

**Neu in `src/bramble/`**

- `attachment_deleter.py` – `AttachmentDeleter`: Löschen und Aufräumen
- `attachment_deletion.py`, `attachment_deletion_refused.py` – Ergebnis, Ablehnung
- `admin_attachment_routes.py` – `AdminAttachmentRoutes`
- `admin_attachment_read_model.py`, `admin_attachment_page.py` – Übersicht
- `admin_web.py`, `admin_context.py` – aus `admin_app.py` herausgelöste Helfer
- `admin_i18n_attachments.py`, `templates/admin/_attachments.html`,
  `attachments.html`, `attachment_delete.html`

| Route | Zweck |
| --- | --- |
| `GET /projects/{project}/attachments` | Übersicht: Zustandsfilter, Kontingent, 50 je Seite |
| `GET /attachments/{id}` | gespeichertes PNG, `no-store`; fehlende Datei → 404 mit Meldung |
| `GET /attachments/{id}/delete` | Bestätigungsseite |
| `POST /attachments/{id}/delete` | Löschen: Session, CSRF, Begründung (1 bis 1000 Zeichen) |

**Anzeigen:** Projektseite und globale Suche zeigen Bilder je Eintrag in einem
`<details>` mit `loading="lazy"`, ohne Skript. Gelöschte Bilder erscheinen nur
als Text mit der Nummer des Lösch-Eintrags. Dashboard und „Offene Punkte“
zeigen keine Bilder. Eine Einzelansicht für Einträge gibt es nicht, Verweise
sind daher Text (`#<id>`).

**Löschen**, alles in einer `BEGIN IMMEDIATE`-Transaktion:

1. Zustand prüfen. Weicht er von der Bestätigungsseite ab oder ist das Bild schon
   gelöscht → 409. Zeile nicht mehr vorhanden → 404.
2. Bildverzeichnis prüfen. Fehlt es, wird abgelehnt: Bei falschem Pfad gälte sonst
   jedes Bild als „Datei fehlt bereits“.
3. Nutzt kein anderer nicht gelöschter Anhang die Datei, wird sie umbenannt. Eine
   fehlende Datei gilt als entfernt und wird vermerkt.
4. Gebunden: `notiz` mit Begründung, Attachment-ID und Link `adds_context_to`
   schreiben, dann `deleted_at` und `deletion_entry_id` setzen. Ungebunden: Zeile
   löschen, kein Journal-Eintrag.
5. Audit-Eintrag mit Projekt, SHA-256 und Begründung schreiben, dann COMMIT.
6. Umbenannte Datei endgültig löschen.

Bei einem Fehler bis zum COMMIT wird die Datei zurückbenannt und alles
zurückgerollt. Scheitert erst Schritt 6, ist das Bild nicht mehr abrufbar, aber
ein Dateirest bleibt; das wird angezeigt und auditiert. Beim Start der Admin-UI
werden Reste entfernt oder, nach einem Absturz vor dem COMMIT, zurückbenannt.

Die Bestätigungsseite nennt andere Anhänge mit derselben Datei. Sie weist darauf
hin, dass das Löschen endgültig ist, dass Backups und bereits abgerufene Kopien
bleiben und dass die Begründung bei gebundenen Bildern dauerhaft und für alle
Clients lesbar im Journal steht.

### 7.4 – Backup, Restore, Freigabe

Auftrag `#1948`, Entscheidungen `#1954`. Runbook: `docs/deployment.md`,
Abschnitt 8. Vorher nahm Borg nur den DB-Snapshot und einzelne Dateien auf, keine
Bilder.

**Backup**

- Borg sichert zusätzlich `/opt/bramble/data/attachments` (Host-Script, Lera).
- Reihenfolge: erst DB-Snapshot, dann Dateien. Ein Upload dazwischen ergibt nur
  eine überzählige Datei. Ein Löschen dazwischen lässt einen Verweis ohne Datei
  zurück; der Abruf meldet das sauber, das Prüfskript wertet es als Fehler.
- Lücke aus Phase 6 geschlossen: `oauth-owner.json`, `oauth.env` und die
  systemd-Drop-ins kommen ins Backup. `oauth.db` bewusst nicht: Ein alter Stand
  könnte widerrufene Tokens und Schreib-Grants zurückbringen.

**`scripts/verify_attachments.py`** prüft eine DB gegen ein Bildverzeichnis und
ändert nichts, auch keine SQLite-Begleitdateien.

| Befund | Wertung |
| --- | --- |
| Datei fehlt oder ist unlesbar; SHA-256 oder Größe falsch | Fehler |
| PNG nicht dekodierbar; Maße oder Modus falsch | Fehler |
| Eintrag zu `entry_id` oder `deletion_entry_id` fehlt | Fehler |
| Datei ohne Zeile; Datei eines gelöschten Anhangs; Rest `.deleted`/`.tmp` | Warnung |

Exit 0 = ok, 1 = Fehler (mit `--strict` auch Warnungen), 2 = Prüfung nicht
möglich, auch bei fehlender Tabelle oder fehlendem Verzeichnis.

**Restore:** Ein Backup bringt später gelöschte Bilder zurück, der Lösch-Eintrag
fehlt dann. Das Runbook lässt diese Löschungen wiederholen, bevor der MCP-Server
wieder startet.

**Freigabe** echter Bilder durch Lera erst, wenn die Bilder nachweislich im
Borg-Archiv liegen, der Restore-Test Exit 0 ergibt und die Nachtests aus `#1905`
und `#1908` erledigt sind. Erteilt am 2026-12-23 (`#1968`). Der Flag-Default im Repo bleibt `false`.

**Nicht in 7.4:** automatischer Restore, Verschlüsselung at rest, neue Tools.

## Tests

**Pixelgenauigkeit (`test_image_normalizer.py`)**

- Zufallspixel in L, LA, RGB, RGBA: identisch, auch bei Alpha 0
- Palette, 1 Bit, `tRNS`: identisch zur verlustfreien Umwandlung
- JPEG, alle acht EXIF-Drehungen: identisch zum gedrehten Dekodat
- 16 Bit, APNG, MPO, CMYK, SVG, falsche Magic Bytes, abgeschnittene Datei: Ablehnung
- Bildfläche über dem Limit: Ablehnung **vor** dem Dekodieren
- EXIF, GPS, Text-Chunks und ICC fehlen im Ergebnis
- Manipulierter Encoder: Pixelvergleich schlägt an, nichts wird gespeichert

**Speicher und Bindung**

- Gleicher Hash in zwei Projekten: Löschen des einen lässt das andere lesbar
- Paralleles Hochladen und Löschen desselben Hashs über zwei Verbindungen
- Kontingent, Aufräumen nach 24 Stunden, gebundene Bilder bleiben
- Ungültiger Anhang: kein Eintrag entsteht; zwei Appends mit derselben ID: einer
  gewinnt
- Alte DB ohne Tabelle: `initialize()` läuft, Einträge unverändert

**Zugriff**

- OAuth ohne Schreib-Grant: kein Upload-Link; mit Grant nur im eigenen Projekt
- Ticket: abgelaufen, verbraucht, parallel, Upload-Ticket am Download-Endpunkt
- `GET` verbraucht das Upload-Ticket nicht
- Rate-Limit greift auf den Routen; kein `auth_failed`, kein Ticket im Log
- Body größer als erlaubt, auch ohne `Content-Length`
- Admin-Löschen ohne Session, CSRF oder Begründung
- Admin-Löschen gegen gleichzeitiges Binden, Hochladen und Aufräumen; Rollback bei
  Datei- und Datenbankfehlern

**Ergebnis und Regression**

- `get`: genau ein Text- und ein Bildblock, kein `structuredContent`
- `pixel_exact` stimmt je Ansicht; Ausschnitt gleich Originalregion
- Verrauschte Vorschau bleibt unter der Bytegrenze
- Flag aus: Tool-Liste unverändert, Pillow nicht geladen, Routen 404
- Beide http-Pfade und stdio starten; Lazy-Load-Tests grün

## Rollout (Lera, je Teilphase)

1. Merge, `git pull`, `pip install .`
2. 7.1: nginx-Location in Plesk ergänzen, Flag und Basis-URL im Drop-in setzen,
   `daemon-reload`, Neustart, Livetest. Danach Flag wieder aus.
3. 7.2: Alten Probe-Eintrag aus dem Drop-in entfernen.
4. 7.3: neue Unit `bramble-admin.service` einspielen (`BRAMBLE_ATTACHMENTS_DIR`),
   `daemon-reload`, `bramble` und `bramble-admin` neu starten. Schritte und
   Livetest: `docs/deployment.md`, Abschnitt 6c.
5. 7.4: Borg-Script ergänzen, Backup, Restore-Test, Nachtests. **Erst danach**
   Flag dauerhaft an und echte Bilder. Schritte: `docs/deployment.md`, Abschnitt 8.

**Rollback:** Flag aus. Tabelle und Dateien bleiben, Einträge bleiben lesbar.

## Definition of Done

- [x] Livetest 7.1 mit Go, Ergebnis im Journal (`#1900`)
- [x] Pixelvergleich Upload gegen Download auf dem Produktivserver bestanden
  (`#1899`, `#1914`)
- [x] Kette CC-Upload → Eintrag → Abruf in Claude-App (`#1915`) und ChatGPT
  (dort mit einem am Handy hochgeladenen, von CC gebundenen Bild, `#1967`)
- [x] Handy-Upload an einen Eintrag gezeigt (`#1961`)
- [x] Löschen gezeigt: Bild weg, Markierung und Lösch-Eintrag vorhanden (`#1947`)
- [x] Restore-Test mit Bildern bestanden (`#1960`)
- [x] Probe-Code entfernt, Guide-Version erhöht (`#1911`), Doku aktuell
- [x] Volle Suite und ruff grün, Journal je Teilphase

## Restrisiken

- **Sensible Screenshots:** Kein technischer Filter erkennt ein Token im Bild.
  Einmal abgerufen, liegt es beim KI-Anbieter und bei Claude Code auch lokal
  (`#1867`). Löschen in Bramble holt das nicht zurück.
- **Anweisungen im Bild:** Text in Screenshots kann ein Modell beeinflussen. Der
  Guide stellt klar: Bildinhalt ist Beleg, keine Anweisung.
- **Speicher:** PNG-Fotos wachsen schnell. Das Kontingent begrenzt es, die
  Borg-Größe nach dem ersten Monat prüfen.

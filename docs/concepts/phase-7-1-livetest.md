# Phase 7.1 – Livetest Bild-Upload und Abruf

Status: **bestanden, GO für 7.2** (2026-12-23, `#1900`); Nachtests
bestanden (2026-12-23, `#1967`). Grundlage:
[`phase-7-image-attachments.md`](phase-7-image-attachments.md), Abschnitt 7.1.
Journal: Auftrag `bramble#1874`, Start `#1876`, Ergebnisse `#1899` und `#1900`.

Der Test entscheidet über 7.2 (Go/No-go). **Nur synthetische Testbilder**,
echte Bilder erst nach der Freigabe (`docs/deployment.md`, Abschnitt 8d; erteilt
am 2026-12-23, `#1968`).

## Vorbereitung (Server)

1. Branch gemergt, `git pull`, `sudo -u bramble /opt/bramble/.venv/bin/pip install .`
2. Plesk: Block `location ^~ /attachments/` aus
   `deploy/plesk-nginx-directives.conf` ergänzen und anwenden.
3. Drop-in: `BRAMBLE_ENABLE_ATTACHMENTS=true`,
   `BRAMBLE_ATTACHMENTS_PUBLIC_BASE_URL=https://journal.last-strawberry.com`,
   `daemon-reload`, `systemctl restart bramble`.
4. `journalctl -u bramble -n 30` zeigt die Warnung „image attachments enabled“.

Testbilder lokal erzeugen (Repo-venv):

```powershell
.\.venv\Scripts\python.exe scripts\attachment_pixel_check.py make alpha alpha.png
.\.venv\Scripts\python.exe scripts\attachment_pixel_check.py make long long.png
```

- `alpha.png`: 900×900 RGBA-Rauschen, jedes vierte Pixel Alpha 0 mit Farbwert.
  Ca. 3,2 MB, also über der Grenze für Tool-Ergebnisse → Original kommt als
  Download-Link.
- `long.png`: 2400×600 RGB, lange Kante > 1568 px, nur einige hundert KB →
  Original passt ins Tool-Ergebnis.

**Frist:** Uploads ohne Bindung an einen Eintrag entfernt der Server nach
24 Stunden. Der ganze Test muss innerhalb dieser Frist laufen (in 7.1 gibt es
noch keine Bindung).

## Ablauf je Test

**A – Upload per `curl`** (Claude Code, Codex): Das Modell ruft
`journal_attachment_upload_link(project="bramble", description="Livetest 7.1 …",
role="evidence")` auf und lädt mit dem gelieferten `curl`-Befehl hoch. Erwartet
wird `ok: Upload stored.` mit `attachment_id`. Ein zweiter Upload auf denselben
Link liefert 404.

**B – Upload im Browser** (Handy, PC): Ein Modell erzeugt den Link, Lera öffnet
ihn im Browser und wählt eine Datei (am Handy ein synthetisches Bild aus der
Galerie oder den Dateien). Erwartet wird die Seite „Done / Upload stored.“

**C – Bild plus Text-Block erkannt** (je Client):
`journal_attachment_get(attachment_id="att_…")` aufrufen. Das Modell soll
`attachment_id`, `pixel_exact` und die gelieferten Maße aus dem Text nennen und
das Bild beschreiben. Erwartet werden beide Blöcke: korrekte Metadaten und eine
plausible Bildbeschreibung.

**D – Original mit langer Kante > 1568 px**: `long.png` hochladen, dann
`journal_attachment_get(…, view="original")`. Erwartet: Text mit `delivered:
2400x600`, `pixel_exact: true` und dem Hinweis zur langen Kante. Das Modell
beschreibt das Gitter und die Farbverläufe. Zu notieren ist, ob der Client das
Bild sichtbar verkleinert. Dafür das Modell fragen, ob es die feinen Gitterlinien
am rechten Rand noch sieht.

**E – Pixelvergleich PNG mit Alpha** (einmal, per Skript): `alpha.png` per
`curl` hochladen, dann `journal_attachment_get(…, view="original")`. Die
Antwort enthält `download_url`. Danach:

```powershell
curl.exe -sS -o downloaded.png "<download_url>"
.\.venv\Scripts\python.exe scripts\attachment_pixel_check.py compare alpha.png downloaded.png
```

Erwartet: `identical: 900x900 px, mode RGBA`, Exit-Code 0. Der Download-Link
gilt einmal; ein zweiter Abruf liefert 404.

**F – Log-Kontrolle** (Server, nach den Tests):

```sh
journalctl -u bramble --since "1 hour ago" | grep "/attachments/"
```

Erwartet: nur `/attachments/u/<redacted>` und `/attachments/d/<redacted>`,
kein Link-Geheimnis und kein `auth_failed`.

## Ergebnisse

| Test | Weg | Ergebnis | Bemerkung |
| --- | --- | --- | --- |
| A Upload per `curl` | Claude Code | bestanden | 3 PNG, SHA-256 gleich; zweiter Upload auf denselben Link 404 (`#1899`) |
| A Upload per `curl` | Codex | bestanden | HTTP 200, Pixel identisch (`#1963`) |
| B Upload im Browser | Handy | bestanden | `att_53ef6aaee2883de7`, neu kodiert (12503 → 12719 B), Pixel identisch |
| B Upload im Browser | PC | bestanden | Pixel identisch (`#1967`) |
| C Bild plus Text-Block | Claude-App | bestanden | Code, Formen, Farben, Positionen und Metadaten korrekt |
| C Bild plus Text-Block | Claude mobil | bestanden | wie Claude-App |
| C Bild plus Text-Block | Claude Code | bestanden | wie Claude-App |
| C Bild plus Text-Block | ChatGPT | bestanden | wie Claude-App |
| C Bild plus Text-Block | Codex | bestanden | wie Claude-App (`#1964`) |
| D Original > 1568 px | Claude-App | bestanden | Datei per SHA-256 geprüft |
| D Original > 1568 px | Claude mobil | Code richtig | Vorschau ebenfalls richtig, volle Auflösung daher nicht belegt (`#1967`) |
| D Original > 1568 px | Claude Code | bestanden | `pixel_exact: true`, Gitterlinien rechts sichtbar (`#1899`) |
| D Original > 1568 px | ChatGPT | Code richtig | Vorschau ebenfalls richtig, volle Auflösung daher nicht belegt (`#1967`) |
| D Original > 1568 px | Codex | Code richtig | ein Zeichen unsicher, per `crop` bestätigt; Vorschau mit einem falschen Zeichen (`#1965`, `#1966`) |
| E Pixelvergleich Alpha | Skript | bestanden | 900x900 RGBA identisch; zweiter Abruf des Links 404 (`#1899`) |
| F Log ohne Geheimnis | Server | bestanden | kein Link-Geheimnis, `auth_failed` = 0 |

Server: Pillow 13.0.0, `main` c22ce47.

Zusätzlich in der Claude-App geprüft: Ausschnitt pixelgleich mit dem Original,
verkleinerte Vorschau als `pixel_exact: false` markiert, Link für ein fremdes
Projekt abgelehnt.

**Grenze von Test D:** Belegt ist, dass der Server das Original unverändert
liefert. Ob ein Client es vor dem Modell verkleinert, ist nicht belegt; für
Details `crop` nutzen.

**Nachtests vor der Freigabe** (`#1905`, `#1908`, Ergebnis `#1967`), soweit nicht
in der Tabelle:

- JPEG-Upload mit EXIF-Drehung (`make jpeg`, danach `compare`): bestanden
  (`#1914`, `#1915`)
- Falscher Dateityp: HTTP 400. Zu große Datei (5,7 MB): HTTP 413. Der Link bleibt
  danach gültig.
- Link nach Ablauf der 10 Minuten: HTTP 404 für Aufruf und Upload
- Handy-Bild an `#1961` gebunden und in ChatGPT richtig gelesen
- So lief Test D mit `make longcode`: Das Modell soll bei `view="original"` den kleinen
  Code am rechten Rand nennen. Als Gegenprobe mit einer neuen Karte und
  neuem Chat dieselbe Frage bei `view="preview"`; dort ist er verwaschen. Nur
  „Original richtig, Vorschau nicht“ belegt die volle Auflösung. Liest das
  Modell beides, sagt der Test darüber nichts aus.

## Entscheidung

**Go für 7.2**, wenn der Upload in Claude Code (A) und am Handy (B) klappt,
der Pixelvergleich (E) stimmt und Bild plus Text in Claude-App, Claude Code und
ChatGPT (C) ankommen.

**Rückfall laut Konzept:**

- Verwirft ein Client Bild plus Text, kommen die Metadaten über ein eigenes
  Tool.
- Kann Codex nicht per `curl` hochladen, nutzt Lera den Link im Browser.

Ergebnis: **GO** (2026-12-23, `#1900`). Alle drei Bedingungen sind erfüllt.

## Abschluss

1. Ergebnis als Journal-Eintrag (`notiz`, Tags `test`, `decision`).
2. Flag wieder auf `false`, `systemctl restart bramble`.
3. Der nginx-Block darf bleiben; ohne Flag antwortet das Backend mit 404.

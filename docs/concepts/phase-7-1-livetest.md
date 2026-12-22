# Phase 7.1 – Livetest Bild-Upload und Abruf

Status: **offen** (Durchführung: Lera). Grundlage:
[`phase-7-image-attachments.md`](phase-7-image-attachments.md), Abschnitt 7.1.
Journal: Auftrag `bramble#1874`, Start `#1876`.

Der Test entscheidet über 7.2 (Go/No-go). **Nur synthetische Testbilder**,
echte Bilder erst nach 7.4.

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
| A Upload per `curl` | Claude Code | | |
| A Upload per `curl` | Codex | | |
| B Upload im Browser | Handy | | |
| B Upload im Browser | PC | | |
| C Bild plus Text-Block | Claude-App | | |
| C Bild plus Text-Block | Claude mobil | | |
| C Bild plus Text-Block | Claude Code | | |
| C Bild plus Text-Block | ChatGPT | | |
| C Bild plus Text-Block | Codex | | |
| D Original > 1568 px | Claude-App | | |
| D Original > 1568 px | Claude mobil | | |
| D Original > 1568 px | Claude Code | | |
| D Original > 1568 px | ChatGPT | | |
| D Original > 1568 px | Codex | | |
| E Pixelvergleich Alpha | Skript | | |
| F Log ohne Geheimnis | Server | | |

## Entscheidung

**Go für 7.2**, wenn der Upload in Claude Code (A) und am Handy (B) klappt,
der Pixelvergleich (E) stimmt und Bild plus Text in Claude-App, Claude Code und
ChatGPT (C) ankommen.

**Rückfall laut Konzept:**

- Verwirft ein Client Bild plus Text, kommen die Metadaten über ein eigenes
  Tool.
- Kann Codex nicht per `curl` hochladen, nutzt Lera den Link im Browser.

Ergebnis: _offen_

## Abschluss

1. Ergebnis als Journal-Eintrag (`notiz`, Tags `test`, `decision`).
2. Flag wieder auf `false`, `systemctl restart bramble`.
3. Der nginx-Block darf bleiben; ohne Flag antwortet das Backend mit 404.

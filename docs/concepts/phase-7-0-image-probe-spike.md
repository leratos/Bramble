# Phase 7.0 – Image-Probe-Spike

Journal: Auftrag `bramble#1848`, Rückfragen `#1849`, Antworten `#1850`,
Start `#1851`. Hintergrund: `#1844` (Idee Bild-Anhänge), `#1845`
(Kompatibilitätsbefund Dot), `#1847` (Entscheidungen cd/Lera).

> **Abgeschlossen, Code entfernt (Phase 7.2, `#1901`).** Tool, Flag
> `BRAMBLE_ENABLE_IMAGE_PROBE` und Module gibt es nicht mehr; dieses Dokument
> bleibt als Protokoll. Eine Testkarte erzeugt jetzt
> `scripts/attachment_pixel_check.py make card`. Aus der Entfernliste blieb nur
> `_probe_principal`: Es heißt `_caller_principal` und gehört zu den
> Anhang-Tools.

## Ziel

Bevor Phase 7 (Bild-Anhänge im Journal) konzipiert wird, soll **pro Client**
feststehen, ob das Modell ein Bild, das ein MCP-Tool als nativen
`ImageContent`-Block zurückgibt, **wirklich sieht**. Dafür liefert das
temporäre Tool `journal_image_probe` eine synthetische Testkarte, deren Inhalt
nur in den Pixeln steht. Beschreibt das Modell Code, Formen, Farben und
Positionen korrekt, ist der Bildweg für diesen Client bestätigt.

Nicht Teil dieses Spikes: Upload-Probe (PNG mit Alpha, Hash-Vergleich,
`openai/fileParams`, folgt als 7.1), Attachment-Speicherung, Migration,
`PUT /attachments`, `journal_attachment_get`, Admin-Löschweg.

## Feature-Flag

`BRAMBLE_ENABLE_IMAGE_PROBE` (CLI `--enable-image-probe`), Default `false`.
Nur wenn das Flag an ist, wird das Tool registriert und Pillow geladen
(Lazy-Import in `JournalMCPServer._register_image_probe`; der Eager-Importpfad
und `init_db.py` hängen weiterhin weder an fastmcp noch an Pillow).

Warum Flag statt Wegwerf-Branch: Claude Web/mobil und ChatGPT erreichen nur
den produktiven Server. Der Probe muss also deployt werden, bleibt aber aus
und wird nach dem Test wieder abgeschaltet bzw. mit Phase 7 entfernt.

Das Tool ist rein lesend: OAuth-Prinzipale mit `journal:read` dürfen es
aufrufen, und es läuft durch die bestehende Rate-Limit-Middleware.

## Testkarte

- Code-Band oben: 6-stelliger Code aus `23456789ABCDEFGHJKMNPQRSTUVWXYZ`
  (ohne 0/O/1/I/L), groß, schwarz auf weiß, ohne Rauschen.
- Formenfeld darunter mit 5 Positionen (oben links, oben rechts, unten links,
  unten rechts, Mitte). Drei Formen, paarweise verschieden in
  **Typ** (Kreis, Dreieck, Quadrat, Stern), **Farbe** (rot, grün, blau, gelb,
  violett) und **Position**. Formen haben schwarze Kontur und sind nicht
  beschriftet.
- Schrift: Pillows eingebettete skalierbare Standardschrift (Pillow ≥ 10.1),
  keine Systemfonts nötig; ohne FreeType wird die Bitmap-Schrift hochskaliert.
- `probe_id` stammt aus `secrets` und hat keinen Bezug zum Karteninhalt.

| Variante | Maße | PNG-Rohbytes | Base64 (ca.) | Ergebnisinhalt |
| --- | --- | --- | --- | --- |
| `plain` | 800×450 | ~10–15 KB | ~15–20 KB | genau 1 `ImageContent` (image/png) |
| `structured` | 800×450 | ~10–15 KB | ~15–20 KB | 1 `ImageContent` + `structuredContent {probe_id, bytes}` |
| `medium` | 1000×640 | 0,60–0,75 MB | 0,8–1,0 MB | genau 1 `ImageContent` |
| `large` | 1400×900 | 1,4–1,6 MB | 1,9–2,1 MB | genau 1 `ImageContent` |

MB = 10⁶ Byte. Die Fenster beziehen sich auf die PNG-Rohbytes (#1850 F1).
`medium`/`large` füllen das Formenfeld mit Rauschen (PNG komprimiert Rauschen
schlecht); die Rauschstärke ist so kalibriert, dass die Größe zuverlässig im
Fenster liegt. Die lange Kante bleibt unter 1568 px, damit Claude-Clients
nicht zusätzlich herunterrechnen (#1850 F4).

`structured` stellt den bekannten Claude-Code-Fehler nach (Bilder werden
verworfen, wenn zusätzlich `structuredContent` vorhanden ist). Das Tool hat in
keiner Variante ein Output-Schema (`output_schema=None`).

## Lösung nur im Log

Die Lösung verlässt nie das Tool-Ergebnis. Pro Aufruf schreibt der Logger
`bramble.image_probe` genau eine INFO-Zeile:

```text
image_probe probe_id=… variant=… code=… shapes=<farbe>-<form>@<position>,…
  bytes=… base64_bytes=… width=… height=… principal=<client_id|static:<projekt>|none>
```

Die Felder stehen zusätzlich strukturiert im JSON-Log. Code und Formen im
journalctl sind bewusst akzeptiert (synthetische Daten, #1850 F5).
Englische Bezeichner im Log: `circle`/`triangle`/`square`/`star`,
`red`/`green`/`blue`/`yellow`/`violet`, `top_left`/`top_right`/
`bottom_left`/`bottom_right`/`center`.

## Rollout und Testprotokoll (Lera, nach Merge)

1. Code aktualisieren und **Abhängigkeiten neu installieren** (Pillow ist neu):

   ```sh
   cd /opt/bramble
   sudo -u bramble git pull
   sudo -u bramble /opt/bramble/.venv/bin/pip install .
   ```

2. In der Unit `Environment=BRAMBLE_ENABLE_IMAGE_PROBE=true` setzen, dann
   `sudo systemctl daemon-reload && sudo systemctl restart bramble`.
   Im Log erscheint die Warnung `image probe enabled`.
3. Pro Client und Variante einen **neuen Chat** mit diesem Prompt:

   > Rufe journal_image_probe mit variant=<x> auf. Beschreibe den Code, die
   > Formen, Farben und Positionen. Nutze keine anderen Tools.

4. Antwort gegen das Log prüfen:

   ```sh
   journalctl -u bramble --since "10 min ago" | grep image_probe
   ```

   Zuordnung über Zeitpunkt, `variant` und `principal`; bei `structured`
   zusätzlich über die `probe_id`, die der Client sieht.
5. Ergebnis je Client × Variante eintragen (Tabelle unten) und als
   Journal-Eintrag festhalten.
6. Danach `BRAMBLE_ENABLE_IMAGE_PROBE=false`, `daemon-reload`, `restart`.

Bewertung: **korrekt** = Code und alle drei Formen (Typ, Farbe, Position)
richtig; **teilweise** = Bild erkannt, aber Fehler (Abweichungen notieren);
**kein Bild** = Modell sieht kein Bild oder rät; **Fehler** = Client- oder
Tool-Fehlermeldung (Wortlaut notieren).

## Ergebnistabelle

| Client | Version / Modell | plain | structured | medium | large | Bemerkungen |
| --- | --- | --- | --- | --- | --- | --- |
| Claude Web | | | | | | |
| Claude mobil | | | | | | |
| Claude Desktop | | | | | | |
| Claude Code | | | | | | |
| ChatGPT Web | | | | | | |
| Dot | | | | | | |
| Codex | | | | | | |

## Abschalten und Entfernen

- Abschalten: `BRAMBLE_ENABLE_IMAGE_PROBE=false` in der Unit, `daemon-reload`,
  `restart`. Das Tool verschwindet aus der Tool-Liste, Pillow wird nicht mehr
  geladen.
- Entfernen (spätestens mit Phase 7): `src/bramble/image_probe_card.py`,
  `src/bramble/image_probe_tool.py`, die Value-Klassen `probe_shape.py`,
  `probe_answer.py`, `probe_card.py`, `probe_card_spec.py`, deren Tests,
  `JournalMCPServer._register_image_probe` samt `_ProbeVariant`/
  `_probe_principal`, das Konfigurationsfeld `enable_image_probe` und die
  Unit-Zeile. Pillow bleibt, falls Phase 7 es zum Neukodieren der Uploads nutzt.

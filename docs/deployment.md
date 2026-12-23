# Bramble – Deployment-Runbook (Phase 3)

Dieses Runbook beschreibt, wie Bramble als abgesicherter,
öffentlich erreichbarer Dienst auf dem Ubuntu-/Plesk-Host
`journal.last-strawberry.com` in Betrieb genommen wird.

**Nicht** Teil von Phase 3 (→ Phase 4): Import bestehender
`journal.txt`-Dateien, Connector-Einrichtung in Claude.ai / Claude
Code. Hier geht es ausschließlich um Deployment und Härtung.

Die Designentscheidungen hinter den einzelnen Schritten stehen in
[`docs/concepts/phase-3-deployment.md`](concepts/phase-3-deployment.md).

Alle Befehle laufen als `root` bzw. via `sudo`, sofern nicht anders
angegeben.

---

## 0. Voraussetzungen

* Ubuntu-Host mit Plesk; die Domain `journal.last-strawberry.com` ist
  in Plesk angelegt und hat ein gültiges Let's-Encrypt-Zertifikat.
* Python ≥ 3.12 mit FTS5-fähigem `sqlite3`-Modul.
* Kommandozeilen-Tool `sqlite3` (Paket `sqlite3`) – für den
  Backup-Snapshot.
* `fail2ban` sowie `python3-systemd` (für das `systemd`-Backend von
  Fail2Ban).
* `borgbackup` ist bereits eingerichtet (bestehendes Backup-Script).

---

## 1. Service-User und Verzeichnisse

Ein dedizierter, nicht-privilegierter Service-User (Entscheidung H):

```sh
useradd --system --home-dir /opt/bramble --shell /usr/sbin/nologin bramble
```

Verzeichnis-Layout unter `/opt/bramble`:

| Pfad | Inhalt |
| --- | --- |
| `/opt/bramble/` | Repository (Code, `scripts/`, `deploy/`) |
| `/opt/bramble/.venv/` | virtuelle Python-Umgebung |
| `/opt/bramble/data/` | SQLite-DB `bramble.db` (+ WAL-Sidecars) |
| `/opt/bramble/secrets/` | `tokens.json`, `admin-ui.json` – **nie** im Repo |

---

## 2. Code und virtuelle Umgebung

Repository nach `/opt/bramble` bringen (klonen oder kopieren). Bei
privatem Repo bevorzugt per SSH-Deploy-Key:

```sh
git clone git@github.com:leratos/Bramble.git /opt/bramble
cd /opt/bramble
mkdir -p data secrets
python3 -m venv .venv
.venv/bin/pip install .
```

`pip install .` (nicht `-e`) installiert das Paket samt
Laufzeit-Abhängigkeiten (`fastmcp`, `python-json-logger`, ab Phase 7.0 auch
`pillow`, ab Phase 7.1 `python-multipart` als direkte Abhängigkeit) fest in
die venv – passend zur schreibgeschützten Härtung der `systemd`-Unit. Kommt
eine neue Laufzeit-Abhängigkeit hinzu (z. B. `pillow` mit Phase 7.0) oder
ein neues Template (Phase 7.1: `templates/attachments/`), muss
`pip install .` nach dem Code-Update erneut laufen, sonst startet der Dienst
bzw. das betroffene Feature nicht.

Abschließend gehören alle Dateien dem Service-User:

```sh
chown -R bramble:bramble /opt/bramble
chmod 700 /opt/bramble/secrets
chmod 750 /opt/bramble/data
```

---

## 3. Datenbank initialisieren

```sh
sudo -u bramble BRAMBLE_DB_PATH=/opt/bramble/data/bramble.db \
    /opt/bramble/.venv/bin/python /opt/bramble/scripts/init_db.py
```

`JournalDB.initialize()` legt das Schema an und schaltet die DB auf
**WAL-Mode** (Entscheidung I). WAL bleibt im DB-Header gespeichert –
einmalig genügt. Das Script prüft außerdem die FTS5-Verfügbarkeit und
bricht mit Exit-Code 2 ab, falls FTS5 fehlt.

Danach die DB-Datei auf owner/group-readable beschränken:

```sh
chmod 640 /opt/bramble/data/bramble.db
chown bramble:bramble /opt/bramble/data/bramble.db
```

---

## 4. Projekt-Tokens erzeugen

Pro Projekt ein eigenes Bearer-Token (Entscheidung A). Für jedes
Projekt einmal aufrufen:

```sh
sudo -u bramble BRAMBLE_TOKENS_FILE=/opt/bramble/secrets/tokens.json \
    /opt/bramble/.venv/bin/python /opt/bramble/scripts/gen_token.py bramble
```

Das Script gibt das erzeugte Token **einmalig** auf stdout aus – dieser
Wert wird in die MCP-Konfiguration des jeweiligen KI-Tools eingetragen.
`tokens.json` wird mit Modus `600` angelegt; ein erneuter Aufruf für ein
bestehendes Projekt **rotiert** dessen Token.

Kontrolle:

```sh
ls -l /opt/bramble/secrets/tokens.json   # -> -rw------- bramble bramble
```

---

## 5. systemd-Unit installieren

```sh
cp /opt/bramble/deploy/bramble.service /etc/systemd/system/bramble.service
systemctl daemon-reload
systemctl enable --now bramble
```

Status und Logs prüfen:

```sh
systemctl status bramble
journalctl -u bramble -n 50 --no-pager
```

Der Prozess bindet laut Unit nur an `127.0.0.1:8765`; sämtliche
Konfiguration kommt aus den `Environment=`-Zeilen der Unit
(`BRAMBLE_*`-Variablen, aufgelöst über `CLI > Env > Default`). Logs
gehen als JSON auf stderr → journald.

Die Unit setzt zusätzlich `FASTMCP_ENV_FILE=/opt/bramble/nonexistent.env`.
Das verhindert, dass FastMCP bzw. `pydantic-settings` versehentlich
eine `.env` aus dem WorkingDirectory lädt und damit Brambles explizite
systemd-Konfiguration überlagert.

---

## 5b. Admin-UI systemd-Unit installieren (Phase 4b)

Die Admin-UI ist ein eigener Server und wird **nicht** in Plesk/Nginx
eingetragen. Zugriff erfolgt nur per SSH-Tunnel auf den Loopback-Bind
`127.0.0.1:8770`.

Nach einem Pull der Phase-4b-Änderungen die venv aktualisieren, damit
`bramble-admin`, Starlette/Jinja2/Uvicorn und `argon2-cffi` installiert
sind:

```sh
cd /opt/bramble
sudo -u bramble /opt/bramble/.venv/bin/pip install .
```

Admin-Secret erzeugen. Das Passwort wird interaktiv abgefragt und nicht
in die Shell-History geschrieben:

```sh
sudo -u bramble /opt/bramble/.venv/bin/python \
    /opt/bramble/scripts/gen_admin_secret.py \
    --output /opt/bramble/secrets/admin-ui.json
chmod 600 /opt/bramble/secrets/admin-ui.json
chown bramble:bramble /opt/bramble/secrets/admin-ui.json
```

Die Admin-UI verwendet dieselbe Token-Datei wie der MCP-Service:
`/opt/bramble/secrets/tokens.json`. Sie wird in Abschnitt 4 angelegt
und bleibt Besitzer `bramble:bramble`, damit die Tokenverwaltung
atomar ueber eine temporaere Nachbardatei schreiben kann.

Zeitstempel bleiben in der Datenbank UTC. Die Admin-UI formatiert sie
nur fuer die Anzeige in `BRAMBLE_ADMIN_TIME_ZONE` (Default in der Unit:
`Europe/Berlin`) und kuerzt auf Minute plus Zeitzonenkuerzel, z. B.
`2026-05-28 22:41 CEST`.

Unit installieren und starten:

```sh
cp /opt/bramble/deploy/bramble-admin.service \
    /etc/systemd/system/bramble-admin.service
systemctl daemon-reload
systemctl enable --now bramble-admin
```

Status, Logs und Loopback-Bind prüfen:

```sh
systemctl status bramble-admin
journalctl -u bramble-admin -n 50 --no-pager
ss -ltnp | grep ':8770'
curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' \
    http://127.0.0.1:8770/
curl -s -o /dev/null -w '%{http_code}\n' \
    http://127.0.0.1:8770/login
```

Erwartung:

* `ss` zeigt ausschließlich `127.0.0.1:8770`, nicht `0.0.0.0:8770`.
* `/` antwortet ohne Login mit `303` nach `/login?next=/`.
* `/login` antwortet mit `200`.
* Nach Login ist `/tokens` erreichbar; bestehende Tokenwerte werden
  nicht angezeigt.
* Es gibt keinen Plesk-/Nginx-Pfad wie `/admin`.

Lokaler Zugriff vom eigenen Rechner:

```sh
ssh -L 8770:127.0.0.1:8770 lera@h2724315.stratoserver.net
```

Danach lokal im Browser öffnen:

```text
http://127.0.0.1:8770
```

Bei Produktivbetrieb soll SSH zusätzlich per `nftables` auf die
NordVPN Dedicated IP und dokumentierte Break-Glass-Ausnahmen
eingeschränkt werden. Firewall-Änderungen nur mit zweiter offener
SSH-Session und Rollback-Fenster ausrollen.

### 5c. Phase-4d Kontextfeatures verifizieren

Nach Deploy der Phase-4d-Aenderungen (journal_context,
journal_digest, journal_open_items plus Admin-Kontextpanel) gezielt
verifizieren:

```sh
cd /opt/bramble
sudo -u bramble /opt/bramble/.venv/bin/python scripts/smoke_http.py \
    --url https://journal.last-strawberry.com/mcp/ \
    --token <bramble-token> \
    --project bramble \
    --mode read-only
```

Erwartung read-only Smoke:

* Tool-Discovery zeigt alle acht MCP-Tools.
* `journal_context`, `journal_digest` und `journal_open_items`
  antworten in stabiler Form.
* Negativcheck non-kebab Projektname wird sauber abgelehnt.

Optional write-light Smoke (schreibt Testeintraege):

```sh
cd /opt/bramble
sudo -u bramble /opt/bramble/.venv/bin/python scripts/smoke_http.py \
    --url https://journal.last-strawberry.com/mcp/ \
    --token <bramble-token> \
    --project bramble \
    --mode write-light
```

Admin-UI Kurzchecks fuer Kontextpanel:

* Dashboard zeigt die Snapshot-Karten fuer offene Punkte,
  7-Tage-Bugfixes und 7-Tage-Entscheidungen.
* Projektansicht zeigt das neue Kontextpanel (offene Punkte, letzte
  Bugfixes, letzte Entscheidungen).

---

## 6. Nginx-Reverse-Proxy über Plesk

Plesk verwaltet vHost und TLS; Bramble liefert nur Zusatzanweisungen
(Entscheidung G). Den `location`-Block aus
[`deploy/plesk-nginx-directives.conf`](../deploy/plesk-nginx-directives.conf)
in Plesk eintragen:

> Domains → `journal.last-strawberry.com` → **Apache & nginx Settings**
> → Feld **„Additional nginx directives"**

Danach in Plesk übernehmen/anwenden. Der MCP-Endpunkt ist anschließend
unter `https://journal.last-strawberry.com/mcp/` erreichbar.

**Wichtig (X-Forwarded-For):** Die Direktiven setzen
`X-Forwarded-For` bewusst auf `$remote_addr` und **nicht** auf
`$proxy_add_x_forwarded_for`. So enthält der Header genau die echte
Client-IP; ein vom Client mitgeschickter, gefälschter Header wird
überschrieben. Bramble vertraut dem Header nur, weil der Request von
`127.0.0.1` (diesem Proxy) kommt.

### 6b. Bild-Anhänge (Phase 7, nur mit Feature-Flag)

Die Upload- und Download-Links (`/attachments/u/…`, `/attachments/d/…`)
leitet nginx bisher **nicht** weiter. Für den Livetest den Block
`location ^~ /attachments/` aus
[`deploy/plesk-nginx-directives.conf`](../deploy/plesk-nginx-directives.conf)
zusätzlich in Plesk eintragen. Er enthält `access_log off` und
`error_log /dev/null` (das Link-Geheimnis steht im Pfad, und nginx schreibt
die Anfragezeile z. B. bei zu großen Uploads ins Error-Log) sowie
`client_max_body_size 6m` (5 MB Datei plus Multipart-Rahmen). Ohne Flag antwortet das Backend dort mit 404; der Block
darf also stehen bleiben.

Aktivieren (Drop-in, nicht die Unit-Datei editieren):

```sh
sudo -u bramble /opt/bramble/.venv/bin/pip install .   # neue Dep + Templates
sudo systemctl edit bramble
#   [Service]
#   Environment=BRAMBLE_ENABLE_ATTACHMENTS=true
#   Environment=BRAMBLE_ATTACHMENTS_PUBLIC_BASE_URL=https://journal.last-strawberry.com
sudo systemctl daemon-reload
sudo systemctl restart bramble
journalctl -u bramble -n 30 --no-pager   # Warnung "image attachments enabled"
```

`BRAMBLE_ATTACHMENTS_DIR` steht in der Unit auf
`/opt/bramble/data/attachments` und liegt damit in `ReadWritePaths`; der
Server legt das Verzeichnis beim Start an (Modus 0750, Dateien 0640). Ohne
Basis-URL bricht der Start mit Flag ab (gewollt). Es gibt **keinen** Rückfall
auf `BRAMBLE_OAUTH_PUBLIC_BASE_URL`.

Seit Phase 7.2 gibt es `BRAMBLE_ENABLE_IMAGE_PROBE` nicht mehr. Ein alter
Eintrag im Drop-in ist wirkungslos und kann entfernt werden.

Prüfen, dass kein Link-Geheimnis im Log landet:

```sh
journalctl -u bramble --since "10 min ago" | grep "/attachments/"
#   erwartet: nur "/attachments/u/<redacted>" bzw. "/attachments/d/<redacted>"
```

**Echte Bilder sind auf diesem Server seit 2026-12-23 freigegeben** (`#1968`), das
Flag bleibt an. Keine Bilder mit Secrets oder privaten Daten. Auf einem neuen
Server gilt zuerst die Checkliste in Abschnitt 8d: bis dahin nur synthetische
Testbilder und das Flag nach jedem Test wieder auf `false`. Rollback: Flag
aus; Tabelle und Dateien bleiben, Einträge bleiben lesbar. Ungebundene
Uploads entfernt der Server nach 24 Stunden selbst, aber nur mit Flag an. Testprotokoll:
[`docs/concepts/phase-7-1-livetest.md`](concepts/phase-7-1-livetest.md).

### 6c. Bilder in der Admin-UI anzeigen und löschen (Phase 7.3)

Die Admin-UI braucht dasselbe Bildverzeichnis wie der MCP-Server. Überschreibt
ein Drop-in von `bramble` den Wert `BRAMBLE_ATTACHMENTS_DIR`, muss
`bramble-admin` denselben Wert bekommen.

```sh
cd /opt/bramble
sudo -u bramble git pull
sudo -u bramble /opt/bramble/.venv/bin/pip install .   # neue Templates
sudo cp deploy/bramble-admin.service /etc/systemd/system/bramble-admin.service
sudo systemctl daemon-reload
sudo systemctl restart bramble bramble-admin
systemctl show bramble bramble-admin -p Environment | tr ' ' '\n' | grep ATTACHMENTS_DIR
#   erwartet: zweimal derselbe Pfad
journalctl -u bramble-admin -n 30 --no-pager
```

Anzeigen und Löschen funktionieren auch mit `BRAMBLE_ENABLE_ATTACHMENTS=false`.
Nginx bleibt unverändert: Die Admin-UI ist weiter nur per SSH-Tunnel erreichbar.

Livetest (Lera), mit dem Testbild `att_ba7cc8a3f1346a69` aus `#1914`:

1. `/projects/bramble/attachments`: Beide Bilder aus `#1914` sind da und lassen
   sich aufklappen.
2. „Bild löschen …“ bei `att_ba7cc8a3f1346a69`, Begründung eingeben, löschen.
3. Übersicht zeigt „gelöscht“ mit der Nummer des Lösch-Eintrags. Im Journal steht
   eine neue `notiz` mit Link auf `#1914`.
4. Auf dem Server ist die Datei weg (`<sha256>` steht im Audit-Eintrag):

   ```sh
   sudo -u bramble sqlite3 /opt/bramble/data/bramble.db \
       "SELECT details_json FROM admin_audit_events ORDER BY id DESC LIMIT 1"
   ls /opt/bramble/data/attachments/<sha[0:2]>/<sha256>.png   # erwartet: fehlt
   ```

5. Im MCP-Client meldet `journal_read` das Bild mit `deleted: true`. Soll auch
   `journal_attachment_get` geprüft werden (`status: deleted`), muss das Flag
   dafür kurz an sein.

Eine Meldung über einen Dateirest heißt: Das Bild ist nicht mehr abrufbar, eine
umbenannte Datei (`.<sha256>.png.….deleted`) liegt aber noch im Verzeichnis.
Ursache im Log beheben und `bramble-admin` neu starten; der Start räumt sie weg.

---

## 7. Fail2Ban

```sh
cp /opt/bramble/deploy/fail2ban/bramble-filter.conf /etc/fail2ban/filter.d/bramble.conf
cp /opt/bramble/deploy/fail2ban/bramble-jail.conf   /etc/fail2ban/jail.d/bramble.conf
systemctl restart fail2ban
```

Kontrolle:

```sh
fail2ban-client status bramble
```

Der Filter matcht das JSON-Event `auth_failed`, das `AuthValidator`
bei jedem fehlgeschlagenen Auth-Versuch inklusive Client-IP loggt. Der
Jail liest per `backend = systemd` direkt das `bramble.service`-Journal
– deshalb wird `python3-systemd` benötigt.

Politik (Entscheidung F): `maxretry = 3`; erste Sperre **1 Stunde**,
danach eskalierend (`bantime.increment`) bis `bantime.maxtime` (hier
1 Jahr – Fail2Ban kennt keine echte Dauersperre, ein Jahr ist das
praktische Äquivalent).

Test des Filters gegen das Journal:

```sh
fail2ban-regex "journalctl -u bramble" /etc/fail2ban/filter.d/bramble.conf
```

---

## 8. Borg-Backup erweitern (WAL-sicher)

Eine reine Datei-Kopie einer **aktiven** WAL-Datenbank kann
inkonsistent sein (Entscheidung J). Das bestehende Borg-Script bekommt
daher einen **Pre-Backup-Schritt**, der einen konsistenten Snapshot
zieht; Borg sichert dann den Snapshot, nicht die Live-Datei.

Das Snapshot-Script ist seit Phase 7.4 im Repo ausführbar. Einmalig ein
Staging-Verzeichnis anlegen:

```sh
install -d -o bramble -g bramble -m 0750 /opt/bramble/backup-staging
```

Im Borg-Script **vor** dem `borg create`-Aufruf einfügen:

```sh
# Konsistenter Snapshot der (WAL-)Live-DB via SQLite-Online-Backup-API.
BRAMBLE_SNAPSHOT=$(/opt/bramble/deploy/bramble-backup-snapshot.sh)
```

Im `borg create`-Aufruf statt der Live-DB den Snapshot sichern:
`"$BRAMBLE_SNAPSHOT"` bzw. `/opt/bramble/backup-staging/bramble.db`
statt `/opt/bramble/data/bramble.db`. Die WAL-Sidecars
(`bramble.db-wal`, `bramble.db-shm`) werden **nicht** mitgesichert –
der `.backup`-Snapshot ist bereits ein vollständiger, in sich
konsistenter Stand.

**Bilder:** `/opt/bramble/data/attachments` gehört in dasselbe Archiv.
Reihenfolge: **erst der DB-Snapshot, dann die Dateien.** So ergibt ein Upload
dazwischen nur eine überzählige Datei. Umgekehrt stünde in der DB ein Bild,
dessen Datei im Archiv fehlt. Wird dazwischen ein Bild gelöscht (Admin-UI oder
Aufräumen nach 24 Stunden), fehlt seine Datei trotzdem; das Prüfskript meldet
dann einen Fehler, obwohl das Backup in Ordnung ist.

Zusätzlich gehören in das verschlüsselte Borg-Backup:

| Pfad | Ohne ihn nach einem Restore |
| --- | --- |
| `secrets/tokens.json`, `secrets/admin-ui.json` | siehe unten |
| `secrets/oauth-owner.json` | Server startet im OAuth-Modus nicht |
| `secrets/oauth.env` (falls vorhanden) | statischer OAuth-Client fehlt |
| `/etc/systemd/system/bramble.service.d/` und `bramble-admin.service.d/` (falls vorhanden) | Dienst läuft mit den Defaults der Unit, also z. B. ohne OAuth |

`/opt/bramble/data/oauth.db` wird **bewusst nicht** gesichert: Sie enthält
gültige Tokens im Klartext, und ein alter Stand könnte widerrufene Tokens und
Schreib-Grants zurückbringen. Fehlt sie nach einem Restore, müssen alle
OAuth-Connectoren neu verbunden und die Schreibprojekte beim Consent neu gewählt
werden.

Ohne `tokens.json` bleiben die
Journal-Daten zwar restaurierbar, aber alle eingerichteten
Connector-Tokens müssten nach einem Restore rotiert und in den Clients
neu eingetragen werden. Ohne `admin-ui.json` muss das Admin-Passwort
nach einem Restore neu gesetzt werden.

### Einbau in das aktuelle `/usr/local/bin/borg-backup.sh`

Stand 2026-12-23 läuft auf dem Host ein zentrales Script für alle Dienste mit
einem einzigen `borg create`. Es liegt bewusst nicht im Repo. Änderungen für
Bramble:

1. Im Konfigurationsblock `BRAMBLE_SNAPSHOT` und `BRAMBLE_TOKENS` ersetzen:

```sh
# Bramble (SQLite-Snapshot, Bilder, Secrets, Units)
BRAMBLE_SNAPSHOT=""
BRAMBLE_PATHS=(
    /opt/bramble/data/attachments
    /opt/bramble/secrets/tokens.json
    /opt/bramble/secrets/admin-ui.json
    /opt/bramble/secrets/oauth-owner.json
    /etc/systemd/system/bramble.service
    /etc/systemd/system/bramble-admin.service
    /etc/fail2ban/filter.d/bramble.conf
    /etc/fail2ban/jail.d/bramble.conf
)
BRAMBLE_OPTIONAL_PATHS=(
    /opt/bramble/secrets/oauth.env
    /etc/systemd/system/bramble.service.d
    /etc/systemd/system/bramble-admin.service.d
)
```

2. Den Archivnamen beim Start festlegen. Borgs Platzhalter `{now}` wird bei jedem
   Aufruf neu berechnet; die Kontrolle in Schritt 5 fände das Archiv dann nicht:

```sh
ARCHIVE_NAME="server-$(date '+%Y-%m-%d_%H:%M')"
```

3. Den Snapshot als **letzten** Dump ziehen, direkt vor
   `log "DB-Dumps abgeschlossen:"`:

```sh
log "SQLite Snapshot: bramble..."
if BRAMBLE_SNAPSHOT=$(/opt/bramble/deploy/bramble-backup-snapshot.sh 2>>"$LOG_FILE"); then
    BRAMBLE_PATHS=("$BRAMBLE_SNAPSHOT" "${BRAMBLE_PATHS[@]}")
    log "Bramble Snapshot: ${BRAMBLE_SNAPSHOT}"
else
    log "FEHLER: Bramble Snapshot fehlgeschlagen – DB NICHT im Archiv"
    notify_error "Bramble-SQLite-Snapshot fehlgeschlagen. Siehe ${LOG_FILE}"
fi
for f in "${BRAMBLE_OPTIONAL_PATHS[@]}"; do
    if [[ -e "$f" ]]; then
        BRAMBLE_PATHS+=("$f")
    else
        log "Bramble: optionaler Pfad nicht vorhanden: $f"
    fi
done
```

4. In `borg create` die bisherigen Bramble-Zeilen entfernen und als **ersten** Pfad
   nach dem Archivnamen einsetzen. Borg liest die Pfade der Reihe nach; so liegt
   zwischen Snapshot und Bildern wenig Zeit:

```sh
    "${BRAMBLE_PATHS[@]}"                               \
```

5. Nach `log "Backup erfolgreich erstellt"` prüfen, ob alles im Archiv liegt.
   Fehlende Pfade sind für Borg nur eine Warnung:

```sh
BRAMBLE_ARCHIVED=$(borg list --short "${BORG_REPO}::${ARCHIVE_NAME}" \
    "${BRAMBLE_PATHS[@]#/}" 2>>"$LOG_FILE" || true)
BRAMBLE_MISSING=""
for f in "${BRAMBLE_PATHS[@]}"; do
    if ! grep -Fxq -- "${f#/}" <<< "$BRAMBLE_ARCHIVED"; then
        log "FEHLER: Bramble-Pfad nicht im Archiv: $f"
        BRAMBLE_MISSING+="\n$f"
    fi
done
if [[ -n "$BRAMBLE_MISSING" ]]; then
    notify_error "Diese Bramble-Pfade fehlen im Archiv ${ARCHIVE_NAME}:${BRAMBLE_MISSING}"
fi
```

Arrays und `<<<` brauchen Bash (`#!/bin/bash`), nicht `sh`. Der Grund für das
Array: In einer langen Liste mit `\` am Zeilenende beendet schon eine Leerzeile
oder ein Leerzeichen nach dem `\` den Befehl. Alle weiteren Pfade fehlen dann im
Archiv. Nach der Änderung `bash -n /usr/local/bin/borg-backup.sh` ausführen.

Die Live-Datei `/opt/bramble/data/bramble.db` bleibt bewusst **nicht**
in der Borg-Pfadliste. Auch `/opt/bramble/` als Ganzes sollte nicht
gesichert werden, weil dadurch die virtuelle Umgebung unter
`/opt/bramble/.venv/` unnötig ins Backup wandern würde.

### 8a. Rollout Phase 7.4

Auf dem Server ist `bramble-backup-snapshot.sh` lokal ausführbar gemacht worden.
Das Repo bringt jetzt dieselbe Änderung mit, und `git pull` bricht deshalb ab.
Die lokale Änderung vorher verwerfen:

```sh
cd /opt/bramble
sudo -u bramble git status --short     # erwartet: nur diese Datei (und imports/, .cache/)
sudo -u bramble git checkout -- deploy/bramble-backup-snapshot.sh
sudo -u bramble git pull
ls -l deploy/bramble-backup-snapshot.sh   # erwartet: -rwxr-xr-x
sudo -u bramble /opt/bramble/.venv/bin/pip install .
sudo systemctl restart bramble
```

An `bramble.service` haben sich nur Kommentare geändert, neu einspielen ist nicht
nötig. Danach das Borg-Script wie oben anpassen, ein Backup laufen lassen und den
Restore-Test machen.

### 8b. Restore-Test (DB und Bilder)

Holt DB und Bilder aus dem Archiv in ein eigenes Verzeichnis und prüft sie dort.
Der laufende Betrieb bleibt unberührt. Zwischen Backup-Start und Backup-Ende kein
Bild löschen, sonst meldet die Prüfung eine fehlende Datei.

```sh
sudo bash -c '
set -euo pipefail

export BORG_REPO="ssh://u570858@u570858.your-storagebox.de:23/./backups/server"
export BORG_RSH="ssh -i /root/.ssh/hetzner_storage_box"
export BORG_PASSPHRASE
BORG_PASSPHRASE=$(cat /root/.borg-passphrase)

T=$(mktemp -d /tmp/bramble-restore-test.XXXXXX)
cd "$T"
borg extract "$BORG_REPO::<archive>" \
    opt/bramble/backup-staging/bramble.db opt/bramble/data/attachments
chown -R bramble:bramble "$T"

sudo -u bramble /opt/bramble/.venv/bin/python \
    /opt/bramble/scripts/verify_attachments.py \
    --db "$T/opt/bramble/backup-staging/bramble.db" \
    --attachments-dir "$T/opt/bramble/data/attachments" \
    && echo "Exit 0" || echo "Exit $?"

DB="$T/opt/bramble/backup-staging/bramble.db"
sqlite3 "$DB" "PRAGMA integrity_check;"
sqlite3 "$DB" "SELECT COUNT(*) FROM journal_entries;"
sqlite3 "$DB" "SELECT COUNT(*) FROM journal_fts;"
echo "Testverzeichnis: $T"
'
```

Erwartung: Prüfskript mit Exit 0 und mindestens einem geprüften Bild,
`integrity_check` gibt `ok` aus, die Counts laufen ohne Fehler (sie müssen nicht
gleich sein). Warnungen über Dateien ohne Zeile sind nach einem Upload während des
Backups normal. Danach das ausgegebene Testverzeichnis löschen: Es enthält das
ganze Journal.

Verifizierter Lauf am 2026-12-23 gegen `server-2026-12-23_21:59` (`#1960`):
6 Anhänge, 5 Dateien, 0 Fehler, 0 Warnungen, Exit 0; `integrity_check` → `ok`,
beide Counts `1957`. Der Restore im Ernstfall (8c) ist noch nicht geprobt.

### 8c. Restore im Ernstfall (DB plus Bilder)

Ein Restore holt Bilder zurück, die **nach** dem Backup gelöscht wurden, und der
zugehörige Lösch-Eintrag fehlt. Der MCP-Server startet deshalb erst, wenn diese
Löschungen wiederholt sind.

1. Dienste stoppen und den alten Stand **komplett** beiseitelegen, samt `-wal` und
   `-shm`. Ein altes WAL neben der neuen DB kann sie beschädigen.

   ```sh
   systemctl stop bramble bramble-admin
   install -d -m 0700 /root/bramble-alt
   mv /opt/bramble/data/bramble.db* /opt/bramble/data/attachments /root/bramble-alt/
   ```

2. Aus dem Archiv holen wie in 8b und einspielen (`$T` = Zielverzeichnis des
   Extrakts):

   ```sh
   install -o bramble -g bramble -m 0640 \
       "$T/opt/bramble/backup-staging/bramble.db" /opt/bramble/data/bramble.db
   cp -a "$T/opt/bramble/data/attachments" /opt/bramble/data/attachments
   chown -R bramble:bramble /opt/bramble/data/attachments
   ```

   Auf einem neuen Host zusätzlich Secrets (Modus 0600, Besitzer `bramble`),
   Units und Drop-ins zurückspielen, dann `systemctl daemon-reload`.

3. Spätere Löschungen ermitteln. Zeiten stehen in UTC (03:00 Uhr in Deutschland
   ist 01:00 oder 02:00 UTC); im Zweifel früher ansetzen.

   ```sh
   sqlite3 /root/bramble-alt/bramble.db "
       SELECT timestamp, target, json_extract(details_json, '$.reason')
       FROM admin_audit_events
       WHERE action = 'attachment.delete' AND result = 'success'
         AND timestamp >= '<Backup-Zeitpunkt, z. B. 2026-12-23T02:00>'
       ORDER BY id"
   ```

   Ist die alte DB nicht mehr lesbar, nennt das Log der Admin-UI wenigstens die
   IDs, solange der Host noch da ist:

   ```sh
   journalctl -u bramble-admin --since "<Backup-Zeitpunkt>" | grep "attachment deleted id="
   ```

   Fehlt beides, sind die Löschungen nicht rekonstruierbar. Dann die Bilder in der
   Admin-UI je Projekt durchsehen.

4. Nur die Admin-UI starten (`systemctl start bramble-admin`) und jede gefundene ID
   unter `/attachments/<id>/delete` erneut löschen. „Nicht gefunden“ heißt: Das Bild
   kam erst nach dem Snapshot in die DB. Seine Datei kann trotzdem im Archiv sein und
   erscheint in Schritt 5 als Datei ohne Zeile.

5. Prüfen und Dateien ohne Zeile von Hand entfernen:

   ```sh
   sudo -u bramble /opt/bramble/.venv/bin/python \
       /opt/bramble/scripts/verify_attachments.py --strict \
       --db /opt/bramble/data/bramble.db \
       --attachments-dir /opt/bramble/data/attachments
   ```

6. `systemctl start bramble`. Fehlt `oauth.db`, die Connectoren neu verbinden und
   die Schreibprojekte neu wählen.

7. Restore als Journal-Eintrag festhalten, mit dem Zeitpunkt des Backups. Einträge
   danach sind verloren und ihre Nummern werden neu vergeben: `bramble#<id>` in
   neueren Commits kann dann auf einen falschen Eintrag zeigen.

8. `/root/bramble-alt` löschen, sobald es nicht mehr gebraucht wird. Es enthält auch
   die gelöschten Bilder, soweit ihre Dateien noch da waren.

### 8d. Freigabe echter Bilder (Lera)

Erst wenn alle Punkte belegt sind, das Flag dauerhaft einschalten (Abschnitt 6b)
und die Freigabe als `notiz` ins Journal schreiben. Für diesen Server erteilt am
2026-12-23 (`#1968`):

- [x] Bilder liegen im Borg-Archiv
      (`borg list "$BORG_REPO::<archive>" opt/bramble/data/attachments`)
- [x] Restore-Test nach 8b: Prüfskript mit Exit 0 und mindestens einem Bild
- [x] Nachtests aus `#1905` und `#1908` erledigt
      ([Liste](concepts/phase-7-1-livetest.md))

Auch danach gilt: keine Bilder mit Secrets, Tokens oder privaten Daten.

---

## 9. Verifikation

End-to-End-Smoke-Test gegen den deployten Endpunkt (mit gültigem
Token eines Projekts):

```sh
python /opt/bramble/scripts/smoke_http.py \
    --url https://journal.last-strawberry.com/mcp/ \
    --token <bramble-token>
```

Erwartet: alle Checks grün, inklusive der Negativ-Tests (Aufruf ohne
Token sowie `journal_append` in ein fremdes Projekt werden
abgewiesen).

Zusätzlich kurz prüfen, dass ein Request **ohne** Token scheitert:

```sh
curl -s -X POST https://journal.last-strawberry.com/mcp/ \
    -H 'Content-Type: application/json' \
    -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

---

## 10. Token-Rotation und -Sperre

Bevorzugter Weg ab Phase 4b: per SSH-Tunnel in der Admin-UI unter
`/tokens`.

* **Erzeugen:** Projektname eintragen. Der neue Token wird genau in
  dieser Antwort einmalig angezeigt.
* **Rotieren:** Projekt in der Liste waehlen und "Rotieren" ausloesen.
  Der neue Token wird einmalig angezeigt.
* **Sperren:** Projekt in der Liste waehlen und "Entfernen" ausloesen.
* **Aktivieren:** Danach immer `systemctl restart bramble`, weil der
  MCP-Service `/opt/bramble/secrets/tokens.json` beim Start liest.

Fallback ohne Admin-UI:

```sh
sudo -u bramble BRAMBLE_TOKENS_FILE=/opt/bramble/secrets/tokens.json \
    /opt/bramble/.venv/bin/python /opt/bramble/scripts/gen_token.py <projekt>
systemctl restart bramble
```

---

## Sicherheitshinweise

* `tokens.json` und Zertifikate gehören **nie** ins Repository
  (`.gitignore` deckt `secrets/` und DB-Dateien ab).
* Das Rate-Limit ist in-memory: ein Neustart des Dienstes setzt alle
  Buckets zurück – bewusst akzeptiert.
* Deployment-Artefakte sind Linux-spezifisch und können auf einem
  Windows-Entwicklungsrechner nicht vollständig getestet werden;
  Schritte 5–9 immer auf dem Host verifizieren.

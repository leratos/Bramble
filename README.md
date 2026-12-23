# Bramble

[![CI](https://github.com/leratos/Bramble/actions/workflows/ci.yml/badge.svg)](https://github.com/leratos/Bramble/actions/workflows/ci.yml)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/downloads/)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)

> 🌐 **Deutsche Version: [README.de.md](README.de.md).** English is the
> authoritative version of this README.

Self-hosted MCP server for a cross-project development journal.

Bramble is the central "bramble bush" that all the berry projects
(Elder-Berry, Bull-Berry, Berry-Gym, Last-Strawberry, …) hang on. Instead
of keeping a separate `docs/journal.txt` in every repo, all projects write
their journal entries over the Model Context Protocol to one shared server,
which stores the data in a SQLite database and makes it searchable across
projects.

> **Security model (read this first):** Bramble is a single-owner tool.
> Reading and searching are cross-project — **any valid token reads the
> entries of all projects**; only writing is project-bound. There is **no
> tenant isolation**, and the tool is not meant to serve mutually distrusting
> users on one instance. Append-only also means no deletion. See
> [SECURITY.md](SECURITY.md) for details and operational guidance.

## Status

Actively developed and running in production. Bramble runs as a systemd
service behind a reverse proxy with bearer-token auth, per-token/per-IP rate
limiting, Fail2Ban, and WAL-mode SQLite; the Borg backup including a restore
test is verified. The journal itself is Bramble's active project memory —
`docs/journal.txt` remains only as a historical import source and is no
longer used for new entries.

## Architecture

- Python 3.12, SQLite (FTS5 for full-text search), FastMCP 3.x
- OOP, one class per file
- Dependency injection through the constructor
- Append-only: no `update`/`delete` tools — corrections are new entries

### Data model

```sql
CREATE TABLE journal_entries (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    project   TEXT NOT NULL,
    timestamp TEXT NOT NULL,        -- ISO 8601, UTC
    status    TEXT NOT NULL,        -- in_arbeit | abgeschlossen | notiz | bugfix
    phase     TEXT,
    title     TEXT,
    content   TEXT NOT NULL
);
```

Plus an `idx_project_ts` index for fast `read` queries and an FTS5 table
`journal_fts` (indexing `content` and `title`), kept in sync by three
triggers (insert/update/delete). Tags, links and actor/client/source
metadata live in additional tables (see `src/bramble/journal_db.py`).

> Note: the status values are stored verbatim as `in_arbeit`,
> `abgeschlossen`, `notiz`, `bugfix` (German: in-progress, done, note,
> bugfix). They are part of the data contract and are not translated.

### MCP tools

Ten tools on the `JournalMCPServer`, each with `ToolError`-conformant error
translation:

| Tool | Purpose |
| --- | --- |
| `journal_guide()` | Canonical, project-agnostic working conventions (single source of truth, call at session start) |
| `journal_read(project, n=80)` | Newest `n` entries for a project, newest first |
| `journal_append(project, status, content, phase=None, title=None, tags=None, links=None, attachments=None, ...)` | Write a new entry; the timestamp is set server-side. `attachments` binds uploaded images by id |
| `journal_search(project, query, limit=20)` | FTS5 full-text search, MATCH syntax passed through |
| `journal_search_all(...)` | Cross-project FTS5 search with optional filters, at most 100 hits |
| `journal_context(project, n_recent=10, include_cross_project=True, full=False)` | Curated session-start context (open items, bugfixes, decisions, related projects); `content` is previewed (truncated) by default (+ `content_chars`/`content_truncated`), `full=True` for the full body |
| `journal_digest(...)` | Structured time-range digest with counts and curated entry lists |
| `journal_open_items(project=None, limit=50, include_resolved=False, stale_after_days=30)` | Open work items with append-only closure inference; per item `open_state` (`open`/`stale`/`resolved`), `resolution_reason`, `resolved_by_id`, `age_days`. Resolved items hidden by default |
| `journal_resolve(project, resolves=[ids], title=None, content=None)` | Close open `in_arbeit` entries: writes one append-only entry with `resolves` links to the ids and reports `resolved`/`skipped` (missing / other project / not in_arbeit / already resolved) |
| `journal_list_projects()` | `(project, entry_count, last_timestamp)` per project, most recent activity first |

Two more tools exist only while `BRAMBLE_ENABLE_ATTACHMENTS=true` (see
[Image attachments](#image-attachments-phase-7)):
`journal_attachment_upload_link(project, description, role="evidence")` (write
tool) and `journal_attachment_get(attachment_id, view="preview", crop=None)`.

### Open items in the append-only model

The journal never edits entries; a completion is a new entry. A raw
`status="in_arbeit"` filter would therefore report every started entry as
open forever. `journal_open_items` and the `open_items` slice of
`journal_context` instead infer which items are effectively done, and
return the reasoning:

- The most reliable close signal is an explicit `resolves -> <open entry>`
  link from the closing entry (relation `resolves`). `corrects` /
  `supersedes` / `implements` and a `#<open> -> #<new>` text reference also
  close explicitly. The `journal_resolve` tool is the easiest way to write
  these links.
- Without an explicit reference, a conservative heuristic applies (a later
  `abgeschlossen`/`bugfix` entry with the same phase or title).
- Unresolved items older than `stale_after_days` are flagged `stale` (not
  hidden).

Details and decisions: `docs/concepts/phase-4f-open-items-resolution.md`
(internal, German).

Project identifiers must be kebab-case at the MCP layer
(`^[a-z0-9][a-z0-9-]*$`). `JournalDB` itself stays project-agnostic.

## Setup

```bash
# Linux/macOS
cd /opt/bramble
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest
```

```powershell
# Windows
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
pytest
```

## Running the server

After `pip install -e .` the console-script entry point `bramble-server`
is available.

### stdio transport (for Claude Desktop / Claude Code)

```bash
bramble-server --transport stdio
```

### HTTP transport (authenticated)

```bash
bramble-server --transport http --host 127.0.0.1 --port 8765 \
    --tokens-file ./secrets/tokens.json --log-level INFO
```

The HTTP transport is authenticated: every tool call needs an
`Authorization: Bearer <token>` header. Tokens are created with
`scripts/gen_token.py <project>`. `journal_append` is bound to the token's
project; reading and searching remain cross-project.

### Configuration

Priority: CLI argument > environment variable > default.

| CLI | Env | Default |
| --- | --- | --- |
| `--db PATH` | `BRAMBLE_DB_PATH` | `./data/bramble.db` |
| `--transport stdio\|http` | `BRAMBLE_TRANSPORT` | `stdio` |
| `--host HOST` | `BRAMBLE_HOST` | `127.0.0.1` |
| `--port PORT` | `BRAMBLE_PORT` | `8765` |
| `--log-level LEVEL` | `BRAMBLE_LOG_LEVEL` | `INFO` |
| `--tokens-file PATH` | `BRAMBLE_TOKENS_FILE` | `./secrets/tokens.json` |
| `--rate-limit-per-token N` | `BRAMBLE_RATE_LIMIT_PER_TOKEN` | `60` |
| `--rate-limit-per-ip N` | `BRAMBLE_RATE_LIMIT_PER_IP` | `120` |
| `--enable-oauth` | `BRAMBLE_ENABLE_OAUTH` | `false` |
| `--enable-attachments` | `BRAMBLE_ENABLE_ATTACHMENTS` | `false` |
| `--attachments-dir PATH` | `BRAMBLE_ATTACHMENTS_DIR` | `./data/attachments` |
| `--attachments-public-base-url URL` | `BRAMBLE_ATTACHMENTS_PUBLIC_BASE_URL` | – (required when attachments are on, http) |

Logs are written as JSON to stderr (stdout is reserved for the MCP protocol
on the stdio transport).

### OAuth 2.1 connector (Phase 6)

Claude Web/Mobile custom connectors only speak OAuth, so the HTTP transport
can optionally run a self-hosted OAuth 2.1 Authorization Server in front of
`/mcp`. It is **off by default**; enabling it does not change the existing
static-bearer path, which keeps working through the same endpoint (both are
accepted via `MultiAuth`). The OAuth path reads across all projects; **write**
is off unless `BRAMBLE_OAUTH_ALLOW_WRITE=true`, in which case the owner picks —
on the consent screen — the one project a connector may write to (the grant is
stored per client and enforced by the MCP-layer middleware).

Enable it by setting `BRAMBLE_ENABLE_OAUTH=true` plus:

| Env | Default | Notes |
| --- | --- | --- |
| `BRAMBLE_OAUTH_PUBLIC_BASE_URL` | – (required) | e.g. `https://journal.last-strawberry.com` |
| `BRAMBLE_OAUTH_DB_PATH` | `./data/oauth.db` | mutable token store, separate from `bramble.db` |
| `BRAMBLE_OAUTH_SCOPES` | `journal:read` | advertised/grantable scopes |
| `BRAMBLE_OAUTH_ENABLE_DCR` | `true` | RFC 7591 dynamic client registration |
| `BRAMBLE_OAUTH_ACCESS_TOKEN_TTL` | `3600` | seconds |
| `BRAMBLE_OAUTH_REFRESH_TOKEN_TTL` | `2592000` | seconds; `none` for no expiry |
| `BRAMBLE_OAUTH_AUTH_CODE_TTL` | `300` | seconds |
| `BRAMBLE_OAUTH_OWNER_SECRET_FILE` | `./secrets/oauth-owner.json` | dedicated owner-login Argon2id secret |
| `BRAMBLE_OAUTH_ALLOW_WRITE` | `false` | allow per-connector write to one owner-chosen project |

Tokens are opaque (no signing key) and persisted in `oauth.db`. Claude usually
self-registers via DCR; a confidential fallback client can be provisioned with
`scripts/gen_oauth_client.py`.

`/authorize` is gated: the resource owner must log in (a dedicated Argon2id
secret, separate from the admin UI) and explicitly consent before a code is
issued, so a self-registered client cannot mint a token on its own. Create the
owner secret with `python scripts/gen_admin_secret.py --output
secrets/oauth-owner.json --username owner`. nginx must pass the root well-known
and `/authorize` `/oauth/login` `/oauth/consent` `/token` `/register` `/revoke`
paths through to the backend (see `deploy/plesk-nginx-directives.conf`). Full
design and the rollout/compliance gate are in
[`docs/concepts/phase-6-oauth-authorization-server.md`](docs/concepts/phase-6-oauth-authorization-server.md).

### Image attachments (Phase 7)

Journal entries can carry images as evidence (reference poses, expected vs.
actual renders, error screenshots). Upload, retrieval (7.1) and binding to
entries (7.2) sit behind `BRAMBLE_ENABLE_ATTACHMENTS` (**off by default**).
Flag off = the two attachment tools and the `/attachments/` routes are missing,
Pillow is never imported and `journal_append` refuses a non-empty
`attachments` list; references on existing entries stay readable. Images
can be deleted in the [admin UI](#admin-ui) only. Real images are fine once the
operator has released the feature (backup and restore test passed, checklist in
[`docs/deployment.md`](docs/deployment.md), section 8d), but never images that
show secrets or private data.
Concept:
[`docs/concepts/phase-7-image-attachments.md`](docs/concepts/phase-7-image-attachments.md).

Flow (one way for every client):

1. `journal_attachment_upload_link(project, description, role)` reserves an
   `att_<16 hex>` id and returns a one-time upload link (10 minutes, one
   successful upload, bound to the project, no read access). It is a write
   tool: same auth, grant and project binding as `journal_append`.
2. Upload: `curl -F "file=@image.png" <upload_url>` (Claude Code, Codex), or
   open the link in a browser / on a phone and pick a file. PNG or JPEG, at
   most 5 MB and 16 megapixels.
3. `journal_append(..., attachments=["att_…"])` binds up to 5 images to the new
   entry, in one transaction: if an id is unknown, deleted, already bound or
   belongs to another project, no entry is written. Images cannot be added to
   an entry later.
4. `journal_attachment_get(attachment_id, view="preview"|"original",
   crop=[x, y, w, h])` returns a text block with metadata followed by the image
   (no `structuredContent`). The text states `pixel_exact`; a scaled preview is
   never presented as the original. Originals above 1,450,000 B come back as a
   one-time download link.

Every tool that returns entries adds `attachments: [{id, role, description,
width, height, stored_bytes, deleted}]` in upload order (empty list without
images), never the images themselves. Full-text search covers only title and
content, not the image description, so describe the image in the entry too.

Storage is pixel-exact: every upload is decoded, converted losslessly
(palette, 1-bit, `tRNS` become real channels; JPEG is rotated per EXIF) and
stored as a freshly encoded PNG without metadata; the server decodes the
result again and compares the pixels before storing. 16-bit PNG, APNG, MPO
and CMYK are rejected. Files live under
`<attachments_dir>/<sha[0:2]>/<sha256>.png` (identical images share a file),
rows in `journal_attachments`. Limits: 500 MB per project, uploads never bound
to an entry are removed after 24 hours.

Back up the image directory together with the database: first the snapshot, then
the files. `scripts/verify_attachments.py` checks a database or a restored
snapshot against the files without changing anything (exit code 0 = ok,
1 = errors, 2 = check not possible; `--strict` also fails on warnings):

```bash
python scripts/verify_attachments.py --db ./data/bramble.db \
    --attachments-dir ./data/attachments
```

The `/attachments/` routes run without MCP auth (FastMCP custom routes); the
link secret and the per-IP rate limit protect them, invalid/expired/used links
all answer the same 404 without an `auth_failed` event. Link secrets are never
logged: nginx has `access_log off` for the location, and the backend redacts
them in the uvicorn access log.

### Admin UI

The separate admin server renders Starlette/Jinja2 views and binds by
default only to `127.0.0.1:8770`. Access is meant to go through an SSH
tunnel for operations, **not** through a public Nginx/Plesk path.

An Argon2id secret must exist before starting. There is deliberately no
default password:

```bash
python scripts/gen_admin_secret.py --output ./secrets/admin-ui.json
```

Then:

```bash
bramble-admin --db ./data/bramble.db \
    --admin-secret-file ./secrets/admin-ui.json \
    --tokens-file ./secrets/tokens.json \
    --attachments-dir ./data/attachments
```

`--attachments-dir` (env `BRAMBLE_ATTACHMENTS_DIR`) must be the same directory as
for `bramble-server`.

The UI shows a dashboard, project list, project view and project search.
Entries show their images, and `/projects/<project>/attachments` lists all images
of a project with the storage used. An image can be deleted there with a
mandatory reason: a bound image leaves its description and a linked `notiz` entry
behind, an unbound upload only an audit event. This works independently of
`BRAMBLE_ENABLE_ATTACHMENTS`; there is no MCP tool for deletion.
Timestamps stay UTC in the database but are formatted in the admin UI with
the display time zone (`--time-zone`, env `BRAMBLE_ADMIN_TIME_ZONE`, default
`Europe/Berlin`), without seconds. The UI is English by default; pass
`--language de` (env `BRAMBLE_ADMIN_LANGUAGE`) for German. It can also
create, rotate and remove
project tokens. Existing token values are never shown; new or rotated tokens
appear only directly in that action's response. After token changes,
`bramble.service` must be restarted because the MCP server reads the token
file at startup.

Writing admin actions are CSRF-protected and logged to the append-only
`admin_audit_events` table. Login sessions are kept server-side, the cookie
is `HttpOnly` and `SameSite=Strict`; missing or invalid secrets abort
startup.

### Preparing the DB without a server

```bash
python scripts/init_db.py                # default ./data/bramble.db
python scripts/init_db.py /tmp/test.db   # explicit
BRAMBLE_DB_PATH=/tmp/test.db python scripts/init_db.py  # via env
```

`init_db.py` is idempotent. The server calls `db.initialize()` on startup
anyway; the script is only for setups where the DB is created separately
from the server lifecycle.

## Manual end-to-end smoke testing

`scripts/smoke_http.py` checks the MCP tools against a real running HTTP
server (not part of the pytest suite).

```bash
# Terminal 1
bramble-server --transport http --host 127.0.0.1 --port 8765 \
    --tokens-file ./secrets/tokens.json --log-level INFO

# Terminal 2
python scripts/smoke_http.py --token <bramble-token>
# or against a different endpoint:
python scripts/smoke_http.py --url http://127.0.0.1:9000/mcp/ \
    --token <bramble-token>
# read-only variant without a test append:
python scripts/smoke_http.py --token <bramble-token> --mode read-only
```

By default (`--mode write-light`) the smoke test writes two entries to the
real DB, reads them back, searches via FTS5, checks
`journal_context`/`journal_digest`/`journal_open_items`, the auth gate and
token scope, and fires negative tests (unknown status, non-kebab project
name). With `--mode read-only` only read checks run, without a test append.

## Importing legacy journals

`docs/journal.txt` is already imported for Bramble itself and is no longer
maintained. This section only covers importing old text journals from
Bramble or other projects.

`scripts/import_journal_txt.py` imports existing `docs/journal.txt` files
straight into the SQLite DB. The default is a dry run; it only writes with
`--execute`.

```bash
python scripts/import_journal_txt.py \
    --project bramble \
    --source docs/journal.txt \
    --db data/bramble.db \
    --execute
```

The import preserves the journal date where it is unambiguously parseable.
Date entries without a time are set to `12:00:00+00:00`. Identical entries
are skipped in execute mode.

## Connecting AI clients

MCP-capable AI clients connect over the HTTP endpoint and a project-scoped
bearer token. Working rules, the correction model and a system-prompt
snippet are in [docs/ai-client-setup.md](docs/ai-client-setup.md).

For this repo, the operational agent rules also live in
[AGENTS.md](AGENTS.md).

## Repository layout

```text
Bramble/
├── docs/
│   ├── concepts/        # phase concepts (internal, German)
│   ├── ai-client-setup.md
│   └── journal.txt      # legacy import source; no new entries
├── deploy/              # example systemd/Nginx/Fail2Ban configs (adapt to your host)
├── scripts/
│   ├── attachment_pixel_check.py  # attachment live tests: test images, pixel compare
│   ├── gen_admin_secret.py
│   ├── gen_token.py     # create/rotate project tokens
│   ├── import_journal_txt.py
│   ├── init_db.py       # migration / DB bootstrap
│   ├── smoke_http.py    # manual HTTP smoke script
│   └── verify_attachments.py  # check database against image files (restore test)
├── src/bramble/         # source (one class per file)
└── tests/               # pytest tests
```

## License

Apache-2.0 — see [LICENSE](LICENSE) and [NOTICE](NOTICE). Contributions are
accepted under the same terms.

Note on `deploy/`: the systemd units, Nginx directives and Fail2Ban rules
there are **examples** for the reference host (domain, paths like
`/opt/bramble`). Adapt them to your environment.

"""Journal entry data class with validation.

The :class:`JournalEntry` represents a single, immutable record in the
Bramble journal. The class is deliberately small and project-agnostic:
it knows about its own fields and how to validate them, but it does
**not** know how to persist itself. Persistence is the responsibility
of :class:`bramble.journal_db.JournalDB`.

Design notes (Phase 1, see ``docs/journal.txt``):

* ``id`` is ``None`` for entries that have not been written to the
  database yet. ``JournalDB.append()`` returns a new entry with the
  assigned row id.
* ``timestamp`` is a :class:`datetime.datetime` with timezone ``UTC``.
  Naive datetimes are rejected to prevent silent timezone bugs. The
  database stores the value as an ISO-8601 string.
* ``status`` is a :class:`JournalStatus` (``StrEnum``). Callers may
  pass either the enum member or the underlying string – the
  constructor normalises both to the enum.
* The class is ``frozen`` to make accidental mutation of journal
  entries impossible. Bramble is append-only.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from bramble.attachment import Attachment

_TAG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_MAX_TAGS = 5


class JournalStatus(StrEnum):
    """Allowed values for the ``status`` column of ``journal_entries``."""

    IN_ARBEIT = "in_arbeit"
    ABGESCHLOSSEN = "abgeschlossen"
    NOTIZ = "notiz"
    BUGFIX = "bugfix"


class JournalLinkRelation(StrEnum):
    """Allowed semantic relations between journal entries."""

    CORRECTS = "corrects"
    ADDS_CONTEXT_TO = "adds_context_to"
    SUPERSEDES = "supersedes"
    IMPLEMENTS = "implements"
    RELATES_TO = "relates_to"
    # ``resolves`` is the explicit, append-only way to mark a prior
    # ``in_arbeit`` entry as done from a later entry: the closing entry
    # links ``resolves -> <open entry>``. It is the highest-confidence
    # closing signal used by :meth:`JournalDB.open_items` (Phase 4f).
    RESOLVES = "resolves"


@dataclass(frozen=True, slots=True)
class JournalEntryLink:
    """A typed relation from one journal entry to another."""

    entry_id: int
    relation: JournalLinkRelation

    def __post_init__(self) -> None:
        if isinstance(self.entry_id, bool) or not isinstance(self.entry_id, int):
            raise TypeError("link entry_id must be an int")
        if self.entry_id <= 0:
            raise ValueError("link entry_id must be positive")
        if isinstance(self.relation, JournalLinkRelation):
            return
        if isinstance(self.relation, str):
            try:
                normalised = JournalLinkRelation(self.relation)
            except ValueError as exc:
                allowed = ", ".join(r.value for r in JournalLinkRelation)
                raise ValueError(
                    f"link relation {self.relation!r} is not allowed; "
                    f"must be one of: {allowed}"
                ) from exc
            object.__setattr__(self, "relation", normalised)
            return
        raise TypeError("link relation must be a JournalLinkRelation or string")


def _utc_now() -> datetime:
    """Return the current time as a timezone-aware UTC ``datetime``."""

    return datetime.now(tz=UTC)


@dataclass(frozen=True, slots=True)
class JournalEntry:
    """A single, immutable journal record.

    Parameters
    ----------
    project:
        Short identifier of the project the entry belongs to. Must be
        non-empty after stripping whitespace. Convention: lowercase
        ``kebab-case`` (e.g. ``"elder-berry"``).
    status:
        One of :class:`JournalStatus`. Strings are accepted and
        normalised to the corresponding enum member.
    content:
        The free-text body of the entry. Must be non-empty after
        stripping whitespace.
    phase:
        Optional phase label (e.g. ``"Phase 1"``).
    title:
        Optional short title.
    actor:
        Optional human or agent acting on the work, for audit context.
    client:
        Optional technical client identifier.
    source:
        Optional broad origin such as ``"mcp"``, ``"admin-ui"``, or
        ``"import"``. This is metadata only, not an auth source.
    tags:
        Optional lowercase kebab-case labels. Duplicates are removed
        and at most five tags are allowed.
    links:
        Optional outgoing links to existing journal entries.
    backlinks:
        Optional incoming links from other entries. These are a
        read-side view derived from persisted links.
    timestamp:
        Timezone-aware ``datetime`` in UTC. Defaults to "now".
    id:
        Database row id. ``None`` until the entry has been persisted.
    attachments:
        Image attachments bound to the entry (Phase 7.2). A read-side view
        of ``journal_attachments`` rows: new entries are bound by id via
        ``JournalDB.append(entry, attachment_ids=...)``, never by setting
        this field.
    """

    project: str
    status: JournalStatus
    content: str
    phase: str | None = None
    title: str | None = None
    actor: str | None = None
    client: str | None = None
    source: str | None = None
    tags: tuple[str, ...] = field(default_factory=tuple)
    links: tuple[JournalEntryLink, ...] = field(default_factory=tuple)
    backlinks: tuple[JournalEntryLink, ...] = field(default_factory=tuple)
    timestamp: datetime = field(default_factory=_utc_now)
    id: int | None = None
    attachments: tuple[Attachment, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        # ``frozen=True`` means we use ``object.__setattr__`` to
        # normalise fields. This is the documented pattern.
        self._validate_project()
        self._validate_status()
        self._validate_content()
        self._validate_optional_text("phase")
        self._validate_optional_text("title")
        self._validate_optional_text("actor")
        self._validate_optional_text("client")
        self._validate_optional_text("source")
        self._validate_tags()
        self._validate_links("links", id_keys=("to_entry_id", "entry_id"))
        self._validate_links("backlinks", id_keys=("from_entry_id", "entry_id"))
        self._validate_timestamp()
        self._validate_attachments()

    # ------------------------------------------------------------------
    # Validation helpers
    # ------------------------------------------------------------------
    def _validate_project(self) -> None:
        if not isinstance(self.project, str):
            raise TypeError("project must be a string")
        stripped = self.project.strip()
        if not stripped:
            raise ValueError("project must not be empty")
        if stripped != self.project:
            object.__setattr__(self, "project", stripped)

    def _validate_status(self) -> None:
        # Accept both enum members and raw strings for caller
        # convenience, but always store the enum.
        if isinstance(self.status, JournalStatus):
            return
        if isinstance(self.status, str):
            try:
                normalised = JournalStatus(self.status)
            except ValueError as exc:
                allowed = ", ".join(s.value for s in JournalStatus)
                raise ValueError(
                    f"status {self.status!r} is not allowed; "
                    f"must be one of: {allowed}"
                ) from exc
            object.__setattr__(self, "status", normalised)
            return
        raise TypeError(
            "status must be a JournalStatus or a string, "
            f"got {type(self.status).__name__}"
        )

    def _validate_content(self) -> None:
        if not isinstance(self.content, str):
            raise TypeError("content must be a string")
        if not self.content.strip():
            raise ValueError("content must not be empty")

    def _validate_optional_text(self, attr: str) -> None:
        value = getattr(self, attr)
        if value is None:
            return
        if not isinstance(value, str):
            raise TypeError(f"{attr} must be a string or None")
        stripped = value.strip()
        if not stripped:
            # Empty / whitespace-only strings are normalised to None to
            # keep the DB clean.
            object.__setattr__(self, attr, None)
            return
        if stripped != value:
            object.__setattr__(self, attr, stripped)

    def _validate_tags(self) -> None:
        if self.tags is None:
            object.__setattr__(self, "tags", ())
            return
        if isinstance(self.tags, (str, bytes)):
            raise TypeError("tags must be an iterable of strings, not a string")

        try:
            iterator = iter(self.tags)
        except TypeError as exc:
            raise TypeError("tags must be an iterable of strings") from exc

        normalised: set[str] = set()
        for tag in iterator:
            if not isinstance(tag, str):
                raise TypeError("tags must contain only strings")
            tag = tag.strip().lower()
            if not tag:
                raise ValueError("tags must not contain empty values")
            if not _TAG_RE.fullmatch(tag):
                raise ValueError(
                    f"tag {tag!r} must match kebab-case pattern "
                    "^[a-z0-9][a-z0-9-]*$"
                )
            normalised.add(tag)

        if len(normalised) > _MAX_TAGS:
            raise ValueError(f"entries may have at most {_MAX_TAGS} tags")
        object.__setattr__(self, "tags", tuple(sorted(normalised)))

    def _validate_links(self, attr: str, *, id_keys: tuple[str, ...]) -> None:
        value = getattr(self, attr)
        if value is None:
            object.__setattr__(self, attr, ())
            return
        if isinstance(value, (str, bytes)):
            raise TypeError(f"{attr} must be an iterable of links, not a string")

        try:
            iterator = iter(value)
        except TypeError as exc:
            raise TypeError(f"{attr} must be an iterable of links") from exc

        normalised: set[JournalEntryLink] = set()
        for raw_link in iterator:
            normalised.add(_coerce_link(raw_link, attr=attr, id_keys=id_keys))
        object.__setattr__(
            self,
            attr,
            tuple(sorted(normalised, key=lambda link: (link.relation.value, link.entry_id))),
        )

    def _validate_timestamp(self) -> None:
        if not isinstance(self.timestamp, datetime):
            raise TypeError("timestamp must be a datetime")
        if self.timestamp.tzinfo is None or self.timestamp.tzinfo.utcoffset(
            self.timestamp
        ) is None:
            raise ValueError(
                "timestamp must be timezone-aware; pass datetime.now(tz=UTC)"
            )
        # Normalise to UTC so persisted strings always have the +00:00
        # offset. We intentionally do not strip the tzinfo; ISO-8601
        # strings include the offset.
        if self.timestamp.utcoffset() != UTC.utcoffset(self.timestamp):
            object.__setattr__(self, "timestamp", self.timestamp.astimezone(UTC))

    def _validate_attachments(self) -> None:
        if isinstance(self.attachments, (str, bytes)):
            raise TypeError("attachments must be an iterable of Attachment values")
        try:
            normalised = tuple(self.attachments)
        except TypeError as exc:
            raise TypeError(
                "attachments must be an iterable of Attachment values"
            ) from exc
        if not all(isinstance(item, Attachment) for item in normalised):
            raise TypeError("attachments must contain only Attachment values")
        object.__setattr__(self, "attachments", normalised)

    # ------------------------------------------------------------------
    # Serialisation helpers (used by JournalDB)
    # ------------------------------------------------------------------
    def timestamp_iso(self) -> str:
        """Return the timestamp as an ISO-8601 string (UTC)."""

        return self.timestamp.isoformat()

    def with_id(self, new_id: int) -> JournalEntry:
        """Return a copy of this entry with ``id`` set to ``new_id``.

        Used by :class:`JournalDB` after a successful insert.
        """

        if not isinstance(new_id, int) or new_id <= 0:
            raise ValueError("new_id must be a positive int")
        return JournalEntry(
            project=self.project,
            status=self.status,
            content=self.content,
            phase=self.phase,
            title=self.title,
            actor=self.actor,
            client=self.client,
            source=self.source,
            tags=self.tags,
            links=self.links,
            backlinks=self.backlinks,
            timestamp=self.timestamp,
            id=new_id,
            attachments=self.attachments,
        )

    @classmethod
    def from_row(
        cls,
        *,
        id: int,
        project: str,
        timestamp: str,
        status: str,
        phase: str | None,
        title: str | None,
        content: str,
        actor: str | None = None,
        client: str | None = None,
        source: str | None = None,
        tags: tuple[str, ...] = (),
        links: tuple[JournalEntryLink, ...] = (),
        backlinks: tuple[JournalEntryLink, ...] = (),
        attachments: tuple[Attachment, ...] = (),
    ) -> JournalEntry:
        """Build an entry from a DB row.

        The DB stores ``timestamp`` as an ISO-8601 string; this method
        parses it back into a timezone-aware ``datetime``.
        """

        ts = datetime.fromisoformat(timestamp)
        if ts.tzinfo is None:
            # Defensive: legacy rows might be naive. Treat as UTC.
            ts = ts.replace(tzinfo=UTC)
        return cls(
            project=project,
            status=status,
            content=content,
            phase=phase,
            title=title,
            actor=actor,
            client=client,
            source=source,
            tags=tags,
            links=links,
            backlinks=backlinks,
            timestamp=ts,
            id=id,
            attachments=attachments,
        )


def _coerce_link(
    raw_link: object,
    *,
    attr: str,
    id_keys: tuple[str, ...],
) -> JournalEntryLink:
    if isinstance(raw_link, JournalEntryLink):
        return raw_link
    if isinstance(raw_link, Mapping):
        entry_id = _first_mapping_value(raw_link, id_keys)
        if entry_id is _MISSING:
            keys = ", ".join(id_keys)
            raise ValueError(f"{attr} must include one of these id keys: {keys}")
        relation = raw_link.get("relation")
        if relation is None:
            raise ValueError(f"{attr} must include a relation")
        return JournalEntryLink(entry_id=entry_id, relation=relation)
    raise TypeError(f"{attr} must contain JournalEntryLink values or mappings")


_MISSING = object()


def _first_mapping_value(mapping: Mapping[str, Any], keys: tuple[str, ...]) -> object:
    for key in keys:
        if key in mapping:
            return mapping[key]
    return _MISSING

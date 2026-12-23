"""Exception raised when an attachment was not deleted."""

from __future__ import annotations


class AttachmentDeletionRefused(Exception):
    """Nothing was changed; ``code`` says why.

    Codes: ``not_found``, ``already_deleted``, ``state_changed``,
    ``reason_missing``, ``reason_too_long``, ``directory_missing``,
    ``file_error``, ``database_error``. The admin UI translates them via the
    i18n keys ``att_error_<code>``.
    """

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code

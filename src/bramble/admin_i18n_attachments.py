"""Attachment texts for the admin UI catalog (Phase 7.3).

Merged into :mod:`bramble.admin_i18n`; same format (key -> language -> text).
Roles (``reference``/``expected``/``actual``/``evidence``) are data and are
displayed verbatim.
"""

from __future__ import annotations

ATTACHMENT_STRINGS: dict[str, dict[str, str]] = {
    "page_attachments": {"en": "Images", "de": "Bilder"},
    "aria_attachments": {"en": "Images of this entry", "de": "Bilder dieses Eintrags"},
    "action_all_attachments": {
        "en": "All images of this project",
        "de": "Alle Bilder dieses Projekts",
    },
    "action_delete_image": {"en": "Delete image …", "de": "Bild löschen …"},
    "action_open_image": {"en": "Open original", "de": "Original öffnen"},
    "action_previous": {"en": "Previous page", "de": "Vorherige Seite"},
    "action_next": {"en": "Next page", "de": "Nächste Seite"},
    "label_page": {"en": "Page", "de": "Seite"},
    "aria_pagination": {"en": "Pages", "de": "Seiten"},
    "aria_state_filter": {"en": "Filter by state", "de": "Nach Zustand filtern"},
    "metric_quota": {"en": "Storage used", "de": "Belegter Speicher"},
    "text_quota_of": {"en": "of", "de": "von"},
    "att_state_all": {"en": "all", "de": "alle"},
    "att_state_bound": {"en": "bound", "de": "gebunden"},
    "att_state_unbound": {"en": "unbound", "de": "ungebunden"},
    "att_state_deleted": {"en": "deleted", "de": "gelöscht"},
    "att_entry": {"en": "Entry", "de": "Eintrag"},
    "att_uploaded": {"en": "Uploaded", "de": "Hochgeladen"},
    "att_see_entry": {"en": "See entry", "de": "Siehe Eintrag"},
    "att_deleted_text": {"en": "Image deleted.", "de": "Bild gelöscht."},
    "text_unbound_help": {
        "en": (
            "Unbound uploads are removed after 24 hours, but only while image "
            "attachments are enabled on the MCP server."
        ),
        "de": (
            "Ungebundene Uploads werden nach 24 Stunden entfernt, aber nur, solange "
            "Bild-Anhänge im MCP-Server aktiviert sind."
        ),
    },
    "empty_no_attachments": {"en": "No images.", "de": "Keine Bilder."},
    # Confirmation page
    "page_delete_image": {"en": "Delete image", "de": "Bild löschen"},
    "heading_before_delete": {"en": "Before you delete", "de": "Vor dem Löschen"},
    "att_hint_final": {
        "en": "This cannot be undone.",
        "de": "Das Löschen ist nicht umkehrbar.",
    },
    "att_hint_backup": {
        "en": (
            "If the file is already in a Borg backup, it stays there until the "
            "end of the retention period."
        ),
        "de": (
            "Falls die Datei bereits in einem Borg-Backup liegt, bleibt sie dort bis "
            "zum Ende der Aufbewahrungsfrist."
        ),
    },
    "att_hint_text_stays": {
        "en": "The image description and the text of the entry remain.",
        "de": "Die Bildbeschreibung und der Text des Eintrags bleiben stehen.",
    },
    "att_hint_unbound": {
        "en": (
            "This image belongs to no entry. It disappears completely, including "
            "its description; only the audit log records the deletion."
        ),
        "de": (
            "Dieses Bild gehört zu keinem Eintrag. Es verschwindet vollständig, samt "
            "Beschreibung; nur das Audit-Log hält die Löschung fest."
        ),
    },
    "att_hint_copies": {
        "en": (
            "Copies already retrieved remain with the AI providers and locally in "
            "Claude Code."
        ),
        "de": (
            "Bereits abgerufene Kopien bleiben bei den KI-Anbietern und lokal in "
            "Claude Code bestehen."
        ),
    },
    "att_shared_warning": {
        "en": (
            "The same image is also stored under the attachments below. It remains "
            "retrievable there until they are deleted as well:"
        ),
        "de": (
            "Dasselbe Bild ist auch unter den folgenden Anhängen gespeichert. Dort "
            "bleibt es weiter abrufbar, bis auch sie gelöscht sind:"
        ),
    },
    "label_reason": {"en": "Reason (required)", "de": "Begründung (Pflicht)"},
    "att_reason_public": {
        "en": (
            "The reason is stored permanently in the journal and is readable by "
            "every connected client. Do not include secrets."
        ),
        "de": (
            "Die Begründung steht dauerhaft im Journal und ist für jeden verbundenen "
            "Client lesbar. Keine Geheimnisse hineinschreiben."
        ),
    },
    "att_reason_audit": {
        "en": "The reason is stored in the audit log. Do not include secrets.",
        "de": "Die Begründung steht im Audit-Log. Keine Geheimnisse hineinschreiben.",
    },
    "action_delete_final": {"en": "Delete permanently", "de": "Endgültig löschen"},
    "action_cancel": {"en": "Cancel", "de": "Abbrechen"},
    # File state
    "att_file_missing": {
        "en": "The image file is missing on the server.",
        "de": "Die Bilddatei fehlt auf dem Server.",
    },
    "att_file_unreadable": {
        "en": "The image file could not be read; see the server log.",
        "de": "Die Bilddatei konnte nicht gelesen werden; siehe Server-Log.",
    },
    "att_file_missing_delete": {
        "en": (
            "If you delete anyway, the file counts as already removed. Check first "
            "that BRAMBLE_ATTACHMENTS_DIR is the same as on the MCP server."
        ),
        "de": (
            "Beim Löschen gilt die Datei als bereits entfernt. Vorher prüfen, ob "
            "BRAMBLE_ATTACHMENTS_DIR mit dem MCP-Server übereinstimmt."
        ),
    },
    # Refusals (AttachmentDeletionRefused.code)
    "att_error_not_found": {"en": "Unknown image.", "de": "Unbekanntes Bild."},
    "att_error_already_deleted": {
        "en": "This image has already been deleted.",
        "de": "Dieses Bild ist bereits gelöscht.",
    },
    "att_error_state_changed": {
        "en": (
            "Nothing was deleted: the image was bound to an entry or changed in the "
            "meantime. Please check the current state and confirm again."
        ),
        "de": (
            "Nichts wurde gelöscht: Das Bild wurde inzwischen an einen Eintrag gebunden "
            "oder geändert. Bitte den aktuellen Stand prüfen und erneut bestätigen."
        ),
    },
    "att_error_reason_missing": {
        "en": "Please give a reason.",
        "de": "Bitte eine Begründung angeben.",
    },
    "att_error_reason_too_long": {
        "en": "The reason is too long (at most 1000 characters).",
        "de": "Die Begründung ist zu lang (höchstens 1000 Zeichen).",
    },
    "att_error_directory_missing": {
        "en": (
            "Deleting is not possible: the image directory does not exist. Check "
            "BRAMBLE_ATTACHMENTS_DIR of the admin service."
        ),
        "de": (
            "Löschen nicht möglich: Das Bildverzeichnis existiert nicht. "
            "BRAMBLE_ATTACHMENTS_DIR des Admin-Dienstes prüfen."
        ),
    },
    "att_error_file_error": {
        "en": "Nothing was deleted: the file could not be removed. See the server log.",
        "de": (
            "Nichts wurde gelöscht: Die Datei konnte nicht entfernt werden. Siehe "
            "Server-Log."
        ),
    },
    "att_error_database_error": {
        "en": "Nothing was deleted: database error. See the server log.",
        "de": "Nichts wurde gelöscht: Datenbankfehler. Siehe Server-Log.",
    },
    # Result after deletion
    "att_notice_deleted": {"en": "Image deleted", "de": "Bild gelöscht"},
    "att_notice_entry": {"en": "Deletion entry", "de": "Lösch-Eintrag"},
    "att_notice_file_removed": {
        "en": "The file has been removed.",
        "de": "Die Datei ist entfernt.",
    },
    "att_notice_file_kept": {
        "en": "The file stays because another attachment still uses it.",
        "de": "Die Datei bleibt, weil ein anderer Anhang sie noch nutzt.",
    },
    "att_notice_file_missing": {
        "en": "The file was already missing.",
        "de": "Die Datei fehlte bereits.",
    },
    "att_notice_file_leftover": {
        "en": (
            "The image is no longer retrievable, but a renamed file is still on the "
            "server. The admin UI removes it at its next start; see the server log."
        ),
        "de": (
            "Das Bild ist nicht mehr abrufbar, aber eine umbenannte Datei liegt noch auf "
            "dem Server. Die Admin-UI entfernt sie beim nächsten Start; siehe Server-Log."
        ),
    },
    # Text of the journal entry written for a deleted image
    "att_entry_title": {"en": "Image attachment deleted", "de": "Bild-Anhang gelöscht"},
    "att_entry_attachment": {"en": "Attachment", "de": "Anhang"},
    "att_entry_origin": {"en": "Original entry", "de": "Ursprungseintrag"},
    "att_entry_reason": {"en": "Reason", "de": "Begründung"},
    "att_entry_file": {"en": "File", "de": "Datei"},
    "att_entry_file_removed": {"en": "removed", "de": "entfernt"},
    "att_entry_file_kept": {
        "en": "kept, another attachment uses the same image",
        "de": "bleibt, ein anderer Anhang nutzt dasselbe Bild",
    },
    "att_entry_file_missing": {"en": "was already missing", "de": "fehlte bereits"},
}

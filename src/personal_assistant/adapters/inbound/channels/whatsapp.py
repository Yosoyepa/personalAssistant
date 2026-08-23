"""WhatsApp Cloud API webhook normalization."""

from __future__ import annotations

from typing import Any

from personal_assistant.application.dto.channels import ChannelName, NormalizedMessage

_SUPPORTED_MEDIA_TYPES = frozenset({"audio", "voice", "image", "document", "video"})


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _extract_first_message_and_contact(
    payload: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    entries = payload.get("entry") or []
    entry = _mapping(entries[0]) if entries else {}
    changes = entry.get("changes") or []
    change = _mapping(changes[0]) if changes else {}
    value = _mapping(change.get("value"))
    messages = value.get("messages") or []
    message = _mapping(messages[0]) if messages else {}
    contacts = value.get("contacts") or []
    contact = _mapping(contacts[0]) if contacts else {}
    return message, contact


def _extract_media_dict(
    message: dict[str, Any],
) -> tuple[str | None, dict[str, Any]]:
    raw_type = str(message.get("type") or "").strip().lower()
    if raw_type in _SUPPORTED_MEDIA_TYPES:
        return raw_type, _mapping(message.get(raw_type))
    for kind in ("voice", "audio", "image", "document", "video"):
        candidate = _mapping(message.get(kind))
        if candidate:
            return kind, candidate
    return None, {}


def _extract_media_metadata(
    media_dict: dict[str, Any],
) -> tuple[str | None, str | None, int | None]:
    media_file_id = str(media_dict.get("id") or "").strip() or None
    media_mime_type = str(media_dict.get("mime_type") or "").strip() or None
    raw_file_size = media_dict.get("file_size")
    media_file_size = int(raw_file_size) if raw_file_size is not None else None
    return media_file_id, media_mime_type, media_file_size


def _extract_whatsapp_text(
    message: dict[str, Any],
    media_dict: dict[str, Any],
    media_kind: str | None,
) -> str:
    caption = str(media_dict.get("caption") or "")
    text_dict = _mapping(message.get("text"))
    text = str(text_dict.get("body") or caption or "")
    if not text and media_kind:
        return f"[{media_kind} message]"
    return text


class WhatsAppAdapter:
    """Normalizes WhatsApp webhook payloads for the conversation pipeline."""

    channel = ChannelName.whatsapp

    def normalize_webhook(
        self, payload: dict[str, Any], *, tenant_id: str
    ) -> NormalizedMessage:
        if not tenant_id:
            raise ValueError("tenant_id is required from authenticated channel config")

        message, contact = _extract_first_message_and_contact(payload)
        media_kind, media_dict = _extract_media_dict(message)
        media_file_id, media_mime_type, media_file_size = _extract_media_metadata(
            media_dict
        )
        text = _extract_whatsapp_text(message, media_dict, media_kind)

        actor_id = str(contact.get("wa_id") or message.get("from") or "")
        message_id = str(message.get("id") or "")
        idempotency_key = f"whatsapp:{message_id}" if message_id else None
        return NormalizedMessage(
            channel=self.channel,
            actor_id=actor_id,
            conversation_id=actor_id,
            message_id=message_id,
            source_event_id=message_id,
            text=text,
            idempotency_key=idempotency_key,
            media_kind=media_kind,
            media_file_id=media_file_id,
            media_mime_type=media_mime_type,
            media_file_size=media_file_size,
        )

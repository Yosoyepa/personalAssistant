"""Telegram webhook normalization."""

from __future__ import annotations

import re
from typing import Any

from personal_assistant.application.dto.channels import ChannelName, NormalizedMessage

_COMMAND_RE = re.compile(r"^[A-Za-z0-9_]+$")


class TelegramActorNotVerifiableError(ValueError):
    """Raised when an update has no Telegram user identity."""


def _parse_command(text: str) -> tuple[str | None, str]:
    stripped = text.strip()
    if not stripped.startswith("/"):
        return None, ""
    token, _, args = stripped.partition(" ")
    command = token[1:].split("@", 1)[0].strip().lower()
    if not command or _COMMAND_RE.fullmatch(command) is None:
        return None, ""
    return command, args.strip()


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _extract_message_and_callback(
    payload: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    callback_query = _mapping(payload.get("callback_query"))
    message = (
        _mapping(payload.get("message"))
        or _mapping(payload.get("edited_message"))
        or _mapping(callback_query.get("message"))
    )
    return message, callback_query


def _extract_media(
    message: dict[str, Any],
) -> tuple[str | None, str | None, str | None, int | None]:
    voice = _mapping(message.get("voice"))
    audio = _mapping(message.get("audio"))
    media = voice or audio
    if not media:
        return None, None, None, None
    media_kind = "voice" if voice else "audio"
    media_file_id = str(media.get("file_id") or "") or None
    media_mime = str(media.get("mime_type") or "audio/ogg")
    raw_size = media.get("file_size")
    media_size = int(raw_size) if raw_size is not None else None
    return media_kind, media_file_id, media_mime, media_size


def _extract_text(
    callback_query: dict[str, Any],
    message: dict[str, Any],
    media_kind: str | None,
    media_file_id: str | None,
) -> str:
    raw_text = (
        callback_query.get("data")
        or message.get("text")
        or message.get("caption")
        or ""
    )
    if not raw_text and media_file_id and media_kind:
        return f"[{media_kind} message]"
    return str(raw_text)


def _resolve_identifiers(
    payload: dict[str, Any],
    message: dict[str, Any],
    callback_query: dict[str, Any],
) -> tuple[str, str, str, str]:
    raw_user = callback_query.get("from") if callback_query else message.get("from")
    user = _mapping(raw_user)
    actor_id = str(user.get("id") or "").strip()
    if not actor_id:
        raise TelegramActorNotVerifiableError("telegram update has no verifiable actor")
    chat = _mapping(message.get("chat"))
    conversation_id = str(chat.get("id") or "")
    callback_event_id = str(callback_query.get("id") or "")
    message_id = str(
        message.get("message_id") or callback_event_id or payload.get("update_id") or ""
    )
    update_id = payload.get("update_id")
    source_event_id = (
        str(update_id)
        if update_id is not None
        else callback_event_id or f"message:{conversation_id}:{message_id}"
    )
    return actor_id, conversation_id, message_id, source_event_id


class TelegramAdapter:
    """Normalizes Telegram updates without owning external send side effects."""

    channel = ChannelName.telegram

    def normalize_webhook(
        self, payload: dict[str, Any], *, tenant_id: str
    ) -> NormalizedMessage:
        if not tenant_id:
            raise ValueError("tenant_id is required from authenticated channel config")
        message, callback_query = _extract_message_and_callback(payload)
        actor_id, conversation_id, message_id, source_event_id = _resolve_identifiers(
            payload, message, callback_query
        )
        media_kind, media_file_id, media_mime, media_size = _extract_media(message)
        text = _extract_text(callback_query, message, media_kind, media_file_id)
        command, command_args = _parse_command(text)
        return NormalizedMessage(
            channel=self.channel,
            actor_id=actor_id,
            conversation_id=conversation_id,
            message_id=message_id,
            source_event_id=source_event_id,
            text=text,
            idempotency_key=f"telegram:{source_event_id}",
            command=command,
            command_args=command_args,
            media_kind=media_kind,
            media_file_id=media_file_id,
            media_mime_type=media_mime,
            media_file_size=media_size,
        )

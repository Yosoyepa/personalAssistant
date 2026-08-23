"""Tests for Telegram and WhatsApp webhook normalization adapters."""

from __future__ import annotations

import pytest

from personal_assistant.adapters.inbound.channels.telegram import (
    TelegramActorNotVerifiableError,
    TelegramAdapter,
)
from personal_assistant.adapters.inbound.channels.whatsapp import WhatsAppAdapter
from personal_assistant.application.dto.channels import ChannelName


def test_telegram_normalize_standard_text_message() -> None:
    adapter = TelegramAdapter()
    payload = {
        "update_id": 1001,
        "message": {
            "message_id": 42,
            "from": {"id": 12345, "first_name": "Test"},
            "chat": {"id": 67890},
            "text": "/remind tomorrow at 9am to buy milk",
        },
    }
    normalized = adapter.normalize_webhook(payload, tenant_id="tenant-1")

    assert normalized.channel == ChannelName.telegram
    assert normalized.actor_id == "12345"
    assert normalized.conversation_id == "67890"
    assert normalized.message_id == "42"
    assert normalized.source_event_id == "1001"
    assert normalized.idempotency_key == "telegram:1001"
    assert normalized.command == "remind"
    assert normalized.command_args == "tomorrow at 9am to buy milk"
    assert normalized.text == "/remind tomorrow at 9am to buy milk"


def test_telegram_normalize_callback_query_fallback_event_id() -> None:
    adapter = TelegramAdapter()
    payload = {
        "callback_query": {
            "id": "cb-999",
            "from": {"id": 12345},
            "message": {
                "message_id": 42,
                "chat": {"id": 67890},
            },
            "data": "button_clicked",
        }
    }
    normalized = adapter.normalize_webhook(payload, tenant_id="tenant-1")

    assert normalized.actor_id == "12345"
    assert normalized.source_event_id == "cb-999"
    assert normalized.idempotency_key == "telegram:cb-999"
    assert normalized.text == "button_clicked"


def test_telegram_normalize_voice_message_placeholder() -> None:
    adapter = TelegramAdapter()
    payload = {
        "update_id": 1002,
        "message": {
            "message_id": 43,
            "from": {"id": 12345},
            "chat": {"id": 67890},
            "voice": {
                "file_id": "voice-file-id-123",
                "mime_type": "audio/ogg",
                "file_size": 2048,
            },
        },
    }
    normalized = adapter.normalize_webhook(payload, tenant_id="tenant-1")

    assert normalized.text == "[voice message]"
    assert normalized.media_kind == "voice"
    assert normalized.media_file_id == "voice-file-id-123"
    assert normalized.media_mime_type == "audio/ogg"
    assert normalized.media_file_size == 2048


def test_telegram_normalize_audio_message_with_caption() -> None:
    adapter = TelegramAdapter()
    payload = {
        "update_id": 1003,
        "message": {
            "message_id": 44,
            "from": {"id": 12345},
            "chat": {"id": 67890},
            "caption": "Listen to this audio",
            "audio": {
                "file_id": "audio-file-id-456",
                "mime_type": "audio/mp3",
                "file_size": 4096,
            },
        },
    }
    normalized = adapter.normalize_webhook(payload, tenant_id="tenant-1")

    assert normalized.text == "Listen to this audio"
    assert normalized.media_kind == "audio"
    assert normalized.media_file_id == "audio-file-id-456"
    assert normalized.media_file_size == 4096


def test_telegram_normalize_missing_actor_raises_error() -> None:
    adapter = TelegramAdapter()
    payload = {
        "update_id": 1004,
        "message": {
            "message_id": 45,
            "chat": {"id": 67890},
            "text": "Hello",
        },
    }
    with pytest.raises(TelegramActorNotVerifiableError):
        adapter.normalize_webhook(payload, tenant_id="tenant-1")


def test_telegram_normalize_missing_tenant_raises_error() -> None:
    adapter = TelegramAdapter()
    payload = {
        "update_id": 1005,
        "message": {
            "message_id": 46,
            "from": {"id": 12345},
            "chat": {"id": 67890},
            "text": "Hello",
        },
    }
    with pytest.raises(ValueError, match="tenant_id is required"):
        adapter.normalize_webhook(payload, tenant_id="")


def test_whatsapp_normalize_standard_text_message() -> None:
    adapter = WhatsAppAdapter()
    payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "messages": [
                                {
                                    "id": "wamid.123",
                                    "from": "5215512345678",
                                    "type": "text",
                                    "text": {"body": "Hello assistant"},
                                }
                            ],
                            "contacts": [{"wa_id": "5215512345678"}],
                        }
                    }
                ]
            }
        ]
    }
    normalized = adapter.normalize_webhook(payload, tenant_id="tenant-1")

    assert normalized.channel == ChannelName.whatsapp
    assert normalized.actor_id == "5215512345678"
    assert normalized.conversation_id == "5215512345678"
    assert normalized.message_id == "wamid.123"
    assert normalized.idempotency_key == "whatsapp:wamid.123"
    assert normalized.text == "Hello assistant"
    assert normalized.media_kind is None


def test_whatsapp_normalize_audio_message() -> None:
    adapter = WhatsAppAdapter()
    payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "messages": [
                                {
                                    "id": "wamid.audio123",
                                    "from": "5215512345678",
                                    "type": "audio",
                                    "audio": {
                                        "id": "media-audio-id",
                                        "mime_type": "audio/ogg; codecs=opus",
                                        "file_size": 15000,
                                    },
                                }
                            ],
                            "contacts": [{"wa_id": "5215512345678"}],
                        }
                    }
                ]
            }
        ]
    }
    normalized = adapter.normalize_webhook(payload, tenant_id="tenant-1")

    assert normalized.media_kind == "audio"
    assert normalized.media_file_id == "media-audio-id"
    assert normalized.media_mime_type == "audio/ogg; codecs=opus"
    assert normalized.media_file_size == 15000
    assert normalized.text == "[audio message]"


def test_whatsapp_normalize_image_with_caption() -> None:
    adapter = WhatsAppAdapter()
    payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "messages": [
                                {
                                    "id": "wamid.img123",
                                    "from": "5215512345678",
                                    "type": "image",
                                    "image": {
                                        "id": "media-img-id",
                                        "mime_type": "image/jpeg",
                                        "caption": "Photo receipt",
                                    },
                                }
                            ],
                            "contacts": [{"wa_id": "5215512345678"}],
                        }
                    }
                ]
            }
        ]
    }
    normalized = adapter.normalize_webhook(payload, tenant_id="tenant-1")

    assert normalized.media_kind == "image"
    assert normalized.media_file_id == "media-img-id"
    assert normalized.text == "Photo receipt"


def test_whatsapp_normalize_missing_tenant_raises_error() -> None:
    adapter = WhatsAppAdapter()
    payload = {"entry": []}
    with pytest.raises(ValueError, match="tenant_id is required"):
        adapter.normalize_webhook(payload, tenant_id="")

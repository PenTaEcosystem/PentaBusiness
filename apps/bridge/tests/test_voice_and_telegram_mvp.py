"""Unit tests for the Web AI Voice + Telegram deep-link + cross-channel phone merge MVP."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

import erpnext_client
from app import create_app
from config import BridgeConfig
from erpnext_client import ERPNextClient
from llm_client import BridgeAnalysis, apply_deterministic_guardrails
from phone_utils import is_valid_e164, normalize_phone, phone_variants
from state_store import BridgeStateStore

SECRET = "test-webhook-secret"


class FakeLLM:
    def __init__(self, responses: dict[str, BridgeAnalysis] | None = None) -> None:
        self.responses = responses or {}

    async def analyze_message(self, message_text: str, history=None) -> BridgeAnalysis:
        for key, value in self.responses.items():
            if key in message_text.lower():
                return apply_deterministic_guardrails(value, message_text)
        answer = BridgeAnalysis(intent="product_info", language="vi", reply_text="B200 Plus là sản phẩm chống thấm của Công ty Mẫu.")
        return apply_deterministic_guardrails(answer, message_text)


class FakeVoice:
    def __init__(self, transcript: str = "Cho anh hỏi sản phẩm A100", audio: tuple[bytes, str] | None = (b"RIFFfake", "audio/wav")) -> None:
        self.is_configured = True
        self.transcript = transcript
        self.audio = audio
        self.transcribed_calls: list[tuple[bytes, str]] = []
        self.synthesized_texts: list[str] = []

    async def transcribe(self, audio_bytes: bytes, mime_type: str = "audio/webm") -> str:
        self.transcribed_calls.append((audio_bytes, mime_type))
        return self.transcript

    async def synthesize(self, text: str, language: str = "vi") -> tuple[bytes, str] | None:
        self.synthesized_texts.append(text)
        return self.audio


class FakeERP:
    def __init__(self) -> None:
        self.leads: list[dict[str, Any]] = []
        self.comments: list[tuple[str, str]] = []
        self.tags: dict[str, list[str]] = {}
        self.by_phone: dict[str, str] = {}

    async def create_or_update_lead(self, **kwargs: Any) -> str:
        phone = kwargs.get("phone")
        if phone and phone in self.by_phone:
            lead_id = self.by_phone[phone]
            self.leads.append({"merged": True, "lead_id": lead_id, **kwargs})
            return lead_id
        lead_id = f"CRM-LEAD-2026-000{len(self.leads) + 1}"
        if phone:
            self.by_phone[phone] = lead_id
        self.leads.append({"merged": False, "lead_id": lead_id, **kwargs})
        return lead_id

    async def add_lead_comment(self, lead_id: str, content: str) -> None:
        self.comments.append((lead_id, content))

    async def tag_lead(self, lead_id: str, tags: list[str]) -> None:
        self.tags[lead_id] = tags


class FakeChatwoot:
    is_configured = True
    voice_inbox_configured = True

    def __init__(self) -> None:
        self.contacts: list[dict[str, Any]] = []
        self.conversations: list[dict[str, Any]] = []
        self.incoming_voice: list[dict[str, Any]] = []
        self.messages: list[dict[str, Any]] = []
        self.conv_attrs: list[tuple[str, dict[str, Any]]] = []
        self.contact_links: list[tuple[str, str]] = []
        self.status_updates: list[tuple[str, str]] = []
        self.downloaded: tuple[bytes, str] | None = (b"ogg-voice-bytes", "audio/ogg")

    async def create_voice_contact(self, **kwargs: Any):
        self.contacts.append(kwargs)
        return {"source_id": kwargs["source_id"], "id": 501}

    async def create_voice_conversation(self, source_id: str, **kwargs: Any):
        conv_id = 700 + len(self.conversations) + 1
        self.conversations.append({"id": conv_id, "source_id": source_id, **kwargs})
        return {"id": conv_id}

    async def send_voice_incoming(self, source_id: str, conversation_id, content: str, **kwargs: Any):
        self.incoming_voice.append({"source_id": source_id, "conversation_id": str(conversation_id), "content": content, **kwargs})
        return {"id": 8000 + len(self.incoming_voice)}

    async def send_message(self, conversation_id, content: str, *, private: bool = False):
        self.messages.append({"conversation_id": str(conversation_id), "content": content, "private": private})
        return {"id": 9000 + len(self.messages)}

    async def set_conversation_custom_attributes(self, conversation_id, custom_attributes: dict[str, Any]):
        self.conv_attrs.append((str(conversation_id), custom_attributes))
        return {"ok": True}

    async def update_contact_erpnext_link(self, contact_id, erpnext_lead_id: str, erpnext_url: str):
        self.contact_links.append((str(contact_id), erpnext_lead_id))
        return {"ok": True}

    async def toggle_status(self, conversation_id, status: str = "open"):
        self.status_updates.append((str(conversation_id), status))
        return {"ok": True}

    async def download_attachment(self, data_url: str):
        return self.downloaded


def _cfg(tmp_path: Path) -> BridgeConfig:
    return BridgeConfig(
        openai_base_url="https://example.invalid/v1",
        openai_api_key="test",
        openai_model="gpt-6-luna",
        erpnext_url="http://localhost:8080",
        erpnext_api_key="k",
        erpnext_api_secret="s",
        chatwoot_url="http://localhost:3000",
        chatwoot_api_token="cw-tok",
        chatwoot_account_id=3,
        db_path=tmp_path / "mvp.db",
        chatwoot_webhook_secret=SECRET,
        erpnext_company="Cong Ty Mau",
        telegram_bot_username="penta_demo_bot",
        voice_inbox_identifier="voice-inbox-id",
        voice_max_turns=3,
        gemini_api_key="gk",
    )


def _signed_webhook(client: TestClient, payload: dict[str, Any]):
    body = json.dumps(payload).encode()
    stamp = str(int(time.time()))
    sig = "sha256=" + hmac.new(SECRET.encode(), f"{stamp}.".encode() + body, hashlib.sha256).hexdigest()
    return client.post(
        "/webhooks/chatwoot",
        content=body,
        headers={"X-Chatwoot-Timestamp": stamp, "X-Chatwoot-Signature": sig},
    )


def test_phone_normalization_and_variants() -> None:
    assert normalize_phone("0909 123 456", "84") == "+84909123456"
    assert normalize_phone("+855 979 08 9999", "84") == "+855979089999"
    assert normalize_phone("0084909123456", "84") == "+84909123456"
    assert is_valid_e164("+84909123456")
    assert not is_valid_e164("0909123456")
    assert normalize_phone("12345") is None

    variants = phone_variants("+84909123456", "84")
    assert "+84909123456" in variants
    assert "84909123456" in variants
    assert "0909123456" in variants


def test_erpnext_client_merges_lead_by_phone_without_overwriting_channel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    saved: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path.endswith("/Lead"):
            filters = request.url.params.get("filters", "")
            if "custom_chatwoot_conversation_id" in filters:
                return httpx.Response(200, json={"data": []})
            return httpx.Response(200, json={"data": [{"name": "CRM-LEAD-OLD"}]})
        if request.method == "GET":
            return httpx.Response(
                200,
                json={"data": {"first_name": "Anh Minh", "mobile_no": "+84909123456", "phone": "+84909123456", "company_name": "ABC"}},
            )
        if request.method == "POST" and path.endswith("/Comment"):
            return httpx.Response(200, json={"data": {}})
        body = json.loads(request.content)
        saved.append((request.method, body))
        return httpx.Response(200, json={"data": {"name": "CRM-LEAD-OLD"}})

    real = httpx.AsyncClient
    monkeypatch.setattr(erpnext_client.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    cfg = _cfg(tmp_path)
    lead_id = asyncio.run(
        ERPNextClient(cfg).create_or_update_lead(
            conversation_id="tg-99",
            channel="Telegram",
            customer_name="Minh",
            phone="0909123456",
            product_note="Hỏi A100",
        )
    )
    assert lead_id == "CRM-LEAD-OLD"
    assert saved[0][0] == "PUT"
    assert "custom_chatwoot_conversation_id" not in saved[0][1]
    assert "custom_chatwoot_channel" not in saved[0][1]
    assert "first_name" not in saved[0][1]


def test_voice_session_turn_and_end_e2e(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    store = BridgeStateStore(cfg.db_path)
    llm = FakeLLM({"báo giá": BridgeAnalysis(intent="price_or_order", language="vi", needs_human=True, reply_text="Em chuyển sales.")})
    erp, cw, voice = FakeERP(), FakeChatwoot(), FakeVoice()
    client = TestClient(create_app(cfg, store=store, llm=llm, erp=erp, cw=cw, voice=voice))

    bad = client.post("/api/voice/session", json={"phone": "0909123456", "consent": False})
    assert bad.status_code == 400

    res = client.post(
        "/api/voice/session",
        json={"phone": "0909 123 456", "consent": True, "customer_name": "Anh Minh", "product_interest": "A100", "language": "vi"},
    )
    assert res.status_code == 200
    data = res.json()
    assert data["phone"] == "+84909123456"
    assert data["erpnext_lead_id"] == "CRM-LEAD-2026-0001"
    assert data["chatwoot_conversation_id"] == "701"
    assert data["telegram_url"] == f"https://t.me/penta_demo_bot?start={data['session_token']}"
    assert base64.b64decode(data["greeting_audio_b64"]) == b"RIFFfake"

    # Audio turn with silence triggers retry without consuming a turn
    voice.transcript = ""
    retry = client.post("/api/voice/turn", data={"session_token": data["session_token"]}, files={"file": ("v.webm", b"abc", "audio/webm")})
    assert retry.status_code == 200 and retry.json()["retry"] is True and retry.json()["turn_count"] == 0

    # Audio turn with speech pushes attachment to Chatwoot and enforces guardrails
    voice.transcript = "Báo giá A100 cho anh nhé"
    turn = client.post("/api/voice/turn", data={"session_token": data["session_token"]}, files={"file": ("v.webm", b"audio123", "audio/webm;codecs=opus")})
    assert turn.status_code == 200
    t_json = turn.json()
    assert t_json["retry"] is False
    assert t_json["needs_human"] is True
    assert t_json["turn_count"] == 1
    assert cw.incoming_voice[0]["audio_bytes"] == b"audio123"
    assert cw.incoming_voice[0]["mime_type"] == "audio/webm"
    assert ("701", "open") in cw.status_updates

    # Text turn inside the same call session when TTS fails gracefully
    voice.audio = None
    txt_turn = client.post("/api/voice/turn", data={"session_token": data["session_token"], "text": "Cảm ơn em"})
    assert txt_turn.status_code == 200 and txt_turn.json()["reply_audio_b64"] is None

    # Max turns enforced (voice_max_turns=3)
    client.post("/api/voice/turn", data={"session_token": data["session_token"], "text": "Lượt 3"})
    over = client.post("/api/voice/turn", data={"session_token": data["session_token"], "text": "Lượt 4"})
    assert over.status_code == 429

    end = client.post("/api/voice/end", json={"session_token": data["session_token"]})
    assert end.status_code == 200 and end.json()["turn_count"] == 3
    gone = client.post("/api/voice/turn", data={"session_token": data["session_token"], "text": "Sau kết thúc"})
    assert gone.status_code == 410


def test_telegram_deeplink_contact_card_and_voice_note(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    store = BridgeStateStore(cfg.db_path)
    erp, cw, voice = FakeERP(), FakeChatwoot(), FakeVoice(transcript="Bên em có phụ gia chống thấm không?")
    client = TestClient(create_app(cfg, store=store, llm=FakeLLM(), erp=erp, cw=cw, voice=voice))

    sess = client.post("/api/voice/session", json={"phone": "0909123456", "consent": True, "product_interest": "A100"}).json()
    token = sess["session_token"]

    # 1. Telegram /start <token> links conversation to existing Lead
    r1 = _signed_webhook(
        client,
        {
            "event": "message_created",
            "id": 11,
            "content": f"/start {token}",
            "message_type": "incoming",
            "private": False,
            "sender": {"id": 88, "type": "contact"},
            "conversation": {"id": 202, "channel": "Channel::Telegram", "status": "pending"},
        },
    )
    assert r1.status_code == 200 and r1.json()["reason"] == "telegram_deep_link"
    link = store.get_link("202")
    assert link and link["erpnext_lead_id"] == "CRM-LEAD-2026-0001" and link["phone"] == "+84909123456"
    assert any(c[0] == "CRM-LEAD-2026-0001" for c in erp.comments)

    # 2. Telegram shared contact card syncs phone without blind attachment handoff
    r2 = _signed_webhook(
        client,
        {
            "event": "message_created",
            "id": 12,
            "content": "",
            "message_type": "incoming",
            "private": False,
            "attachments": [{"file_type": "contact", "fallback_title": "0912345678", "meta": {"first_name": "Lan", "last_name": "Nguyen"}}],
            "sender": {"id": 89, "type": "contact"},
            "conversation": {"id": 203, "channel": "Channel::Telegram", "status": "pending"},
        },
    )
    assert r2.status_code == 200 and r2.json()["reason"] == "contact_card"
    assert store.get_link("203")["phone"] == "+84912345678"
    assert ("203", "open") not in cw.status_updates

    # 3. Telegram voice note is transcribed & answered; fallback works when audio download fails
    r3 = _signed_webhook(
        client,
        {
            "event": "message_created",
            "id": 13,
            "content": "",
            "message_type": "incoming",
            "private": False,
            "attachments": [{"file_type": "audio", "data_url": "http://localhost:3000/rails/active_storage/blobs/voice.ogg"}],
            "sender": {"id": 90, "type": "contact"},
            "conversation": {"id": 204, "channel": "Channel::Telegram", "status": "pending"},
        },
    )
    assert r3.status_code == 200 and r3.json()["reason"] == "voice_note"
    assert any("B200 Plus" in m["content"] for m in cw.messages if m["conversation_id"] == "204" and not m["private"])

    cw.downloaded = None
    r4 = _signed_webhook(
        client,
        {
            "event": "message_created",
            "id": 14,
            "content": "",
            "message_type": "incoming",
            "private": False,
            "attachments": [{"file_type": "audio", "data_url": "http://localhost:3000/rails/active_storage/blobs/voice2.ogg"}],
            "sender": {"id": 91, "type": "contact"},
            "conversation": {"id": 205, "channel": "Channel::Telegram", "status": "pending"},
        },
    )
    assert r4.status_code == 200 and ("205", "open") in cw.status_updates

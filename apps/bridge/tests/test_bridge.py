"""Unit tests for the Chatwoot <-> AI <-> ERPNext bridge. No network is used."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import re
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import create_app, verify_signature
from config import BridgeConfig
from intent_labels import IntentAnalyzer, IntentResult, all_labels, merge_labels, product_labels
from internal_bot import InternalBot
from llm_client import BridgeAnalysis, LunaLLMClient, apply_deterministic_guardrails
from state_store import BridgeStateStore

SECRET = "test-webhook-secret"


class FakeLLM:
    def __init__(self, responses: dict[str, BridgeAnalysis]) -> None:
        self.responses = responses
        self.histories: list[list[dict[str, str]]] = []
        self.fail = False

    async def analyze_message(self, message_text: str, history=None) -> BridgeAnalysis:
        if self.fail:
            raise TimeoutError("gateway down")
        self.histories.append(list(history or []))
        for key, value in self.responses.items():
            if key in message_text.lower():
                return apply_deterministic_guardrails(value, message_text)
        answer = BridgeAnalysis(intent="product_info", reply_text="B200 Plus is our waterproofing product.")
        return apply_deterministic_guardrails(answer, message_text)


class FakeIntent:
    is_configured = True

    def __init__(self) -> None:
        self.result = IntentResult("product_info", 0.9, 1.0)
        self.fail = False

    async def classify(self, text: str) -> IntentResult:
        if self.fail:
            raise TimeoutError("decision model down")
        return self.result


class FakeERP:
    async def tag_lead(self, lead_id: str, tags: list[str]) -> None:
        self.tags[lead_id] = tags

    def __init__(self) -> None:
        self.tags: dict[str, list[str]] = {}
        self.leads: list[dict[str, Any]] = []
        self.fail = False

    async def create_or_update_lead(self, **kwargs: Any) -> str:
        if self.fail:
            raise RuntimeError("ERPNext down")
        self.leads.append(kwargs)
        return f"CRM-LEAD-2026-000{len(self.leads)}"


class FakeChatwoot:
    is_configured = True

    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self.status_updates: list[tuple[str, str]] = []
        self.contact_error = False
        self.contact_links: list[tuple[str, str]] = []
        self.labels: dict[str, list[str]] = {}
        self.priorities: list[tuple[str, str]] = []

    async def send_message(self, conversation_id, content: str, *, private: bool = False):
        self.messages.append({"conversation_id": str(conversation_id), "content": content, "private": private})
        return {"id": 9000 + len(self.messages)}

    async def toggle_status(self, conversation_id, status: str = "open"):
        self.status_updates.append((str(conversation_id), status))
        return {"ok": True}

    async def update_contact_erpnext_link(self, contact_id, erpnext_lead_id: str, erpnext_url: str):
        if self.contact_error:
            raise PermissionError("bot may not edit contacts")
        self.contact_links.append((str(contact_id), erpnext_lead_id))
        return {"ok": True}

    async def add_labels(self, conversation_id, merge) -> list[str]:
        self.labels[str(conversation_id)] = merge(self.labels.get(str(conversation_id), []))
        return self.labels[str(conversation_id)]

    async def set_priority(self, conversation_id, priority: str) -> None:
        self.priorities.append((str(conversation_id), priority))

    def public(self) -> list[str]:
        return [m["content"] for m in self.messages if not m["private"]]


def _config(tmp_path: Path, **overrides: Any) -> BridgeConfig:
    values: dict[str, Any] = dict(
        openai_base_url="https://example.invalid/v1",
        openai_api_key="test",
        openai_model="test-model",
        erpnext_url="http://localhost:8080",
        erpnext_api_key="k",
        erpnext_api_secret="s",
        chatwoot_url="http://localhost:3000",
        chatwoot_api_token="cw-tok",
        chatwoot_account_id=3,
        db_path=tmp_path / "test_bridge.db",
        chatwoot_webhook_secret=SECRET,
        erpnext_company="Test Co",
    )
    values.update(overrides)
    return BridgeConfig(**values)


class Harness:
    def __init__(self, tmp_path: Path, **overrides: Any) -> None:
        cfg = _config(tmp_path, **overrides)
        self.store = BridgeStateStore(cfg.db_path)
        self.llm = FakeLLM(
            {
                "rồng bay": BridgeAnalysis(intent="other", is_spam=True, phone="0999999999", reply_text="OK"),
                "0909123456": BridgeAnalysis(
                    intent="contact_info", customer_name="Anh Minh", company="ABC Concrete",
                    phone="0909123456", reply_text="Em đã ghi nhận thông tin.",
                ),
            }
        )
        self.erp, self.cw = FakeERP(), FakeChatwoot()
        self.intent = FakeIntent()
        self.client = TestClient(
            create_app(cfg, store=self.store, llm=self.llm, erp=self.erp, cw=self.cw, intent=self.intent)
        )

    def send(self, content: str, *, msg_id: int = 1, conv_id: int = 101, status: str = "pending",
             msg_type: str = "incoming", sender: str = "contact", secret: str = SECRET, age: int = 0, **extra: Any):
        payload = {
            "event": "message_created", "id": msg_id, "content": content, "message_type": msg_type,
            "private": False, "sender": {"id": 88, "type": sender},
            "conversation": {"id": conv_id, "channel": "Channel::WebWidget", "status": status}, **extra,
        }
        body = json.dumps(payload).encode()
        stamp = str(int(time.time()) - age)
        signature = "sha256=" + hmac.new(secret.encode(), f"{stamp}.".encode() + body, hashlib.sha256).hexdigest()
        return self.client.post(
            "/webhooks/chatwoot", content=body,
            headers={"X-Chatwoot-Timestamp": stamp, "X-Chatwoot-Signature": signature},
        )


def test_product_question_is_answered_without_lead(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    assert h.send("Do you have a waterproofing admixture?").json()["status"] == "accepted"
    assert h.cw.public() == ["B200 Plus is our waterproofing product."]
    assert h.erp.leads == [] and h.cw.status_updates == []


def test_unsigned_wrong_and_old_webhooks_are_refused(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    assert h.client.post("/webhooks/chatwoot", json={"event": "message_created"}).status_code == 401
    assert h.send("hello", secret="wrong").status_code == 401
    assert h.send("hello", age=3600).status_code == 401
    assert h.cw.messages == []


def test_webhook_is_closed_when_secret_missing(tmp_path: Path) -> None:
    h = Harness(tmp_path, chatwoot_webhook_secret="")
    assert h.send("hello").status_code == 503


def test_signature_matches_chatwoot_format() -> None:
    body = b'{"a":1}'
    good = "sha256=" + hmac.new(b"s", b"1000." + body, hashlib.sha256).hexdigest()
    assert verify_signature(body, "1000", good, "s", now=1001)
    assert not verify_signature(body + b" ", "1000", good, "s", now=1001)
    assert not verify_signature(body, "abc", good, "s", now=1001)


def test_chat_test_endpoint_is_off_by_default(tmp_path: Path) -> None:
    assert Harness(tmp_path).client.post("/chat/test", json={"message_text": "hi"}).status_code == 404
    on = Harness(tmp_path, enable_chat_test=True)
    assert on.client.post("/chat/test", json={"message_text": "hi"}).status_code == 200
    assert on.llm.histories[-1] == []  # the current message is not repeated as history
    assert on.cw.messages == []


def test_spam_gets_no_reply_and_no_lead(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.send("Đặt 1000 con rồng bay")
    assert h.cw.messages == [] and h.erp.leads == []


def test_contact_info_creates_lead_once(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    text = "Anh Minh, công ty ABC, số 0909123456"
    h.send(text, msg_id=3)
    assert h.send(text, msg_id=3).json()["status"] == "duplicate_ignored"
    assert len(h.erp.leads) == 1 and "ABC Concrete" in h.erp.leads[0]["product_note"]
    assert h.cw.contact_links == [("88", "CRM-LEAD-2026-0001")]


@pytest.mark.parametrize("part", ["erp", "contact"])
def test_reply_survives_erpnext_or_contact_errors(tmp_path: Path, part: str) -> None:
    h = Harness(tmp_path)
    h.erp.fail = part == "erp"
    h.cw.contact_error = part == "contact"
    h.send("Anh Minh 0909123456")
    assert h.cw.public() == ["Em đã ghi nhận thông tin."]


def test_no_lead_when_company_is_not_set(tmp_path: Path) -> None:
    h = Harness(tmp_path, erpnext_company="")
    h.send("Anh Minh 0909123456")
    assert h.erp.leads == [] and len(h.cw.public()) == 1


def test_lead_payload_names_the_company(tmp_path: Path) -> None:
    import httpx
    from erpnext_client import ERPNextClient

    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"data": []})
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"data": {"name": "L1"}})

    real = httpx.AsyncClient
    httpx.AsyncClient = lambda *a, **k: real(*a, transport=httpx.MockTransport(handler), **k)  # type: ignore[misc]
    try:
        client = ERPNextClient(_config(tmp_path))
        asyncio.run(client.create_or_update_lead(conversation_id="1", channel="Web", customer_name="A", phone="1", product_note=None))
    finally:
        httpx.AsyncClient = real  # type: ignore[misc]
    assert sent[0]["company"] == "Test Co"


def test_price_question_hands_over(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.send("Giá A100 bao nhiêu?")
    assert h.cw.status_updates == [("101", "open")]
    assert any(m["private"] for m in h.cw.messages)


def test_ai_failure_still_reaches_a_person(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.llm.fail = True
    h.send("Do you have grinding aids?")
    assert h.cw.status_updates == [("101", "open")] and len(h.cw.public()) == 1


def test_open_conversation_and_staff_messages_are_not_answered(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.send("customer talking to staff", msg_id=6, status="open")
    h.send("staff reply", msg_id=7, msg_type="outgoing", sender="user")
    assert h.cw.messages == []
    h.send("one more question", msg_id=8)
    assert h.llm.histories[-1] == [
        {"role": "user", "content": "customer talking to staff"},
        {"role": "assistant", "content": "staff reply"},
    ]


def test_bot_echo_is_not_stored_twice(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.send("first", msg_id=1)
    h.send("B200 Plus is our waterproofing product.", msg_id=9001, msg_type="outgoing", sender="agent_bot")
    h.send("second", msg_id=2)
    assert [m["role"] for m in h.llm.histories[-1]] == ["user", "assistant"]


def test_history_keeps_replies_sent_between_two_quick_messages(tmp_path: Path) -> None:
    store = BridgeStateStore(tmp_path / "h.db")
    store.add_message("1", "a", "user", "m1")
    store.add_message("1", "b", "user", "m2")
    store.add_message("1", "r", "assistant", "reply to m1")
    assert [m["content"] for m in store.history("1", 10, exclude_id="b")] == ["m1", "reply to m1"]


def test_attachment_without_text_goes_to_a_person(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.send("", attachments=[{"file_type": "image"}])
    assert h.cw.status_updates == [("101", "open")]


def test_conversation_and_lead_get_labels(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.intent.result = IntentResult("price_quote", 0.99, 1.9)
    h.cw.labels["101"] = ["vip"]
    h.send("Anh Minh 0909123456, báo giá A100M")
    assert h.cw.labels["101"] == ["vip", "y-dinh-bao-gia", "khach-nong", "sp-a100m"]
    assert h.erp.tags["CRM-LEAD-2026-0001"] == ["y-dinh-bao-gia", "khach-nong", "sp-a100m"]


def test_labels_follow_the_customer_while_staff_are_handling(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.send("C 300 dùng sao", status="open")
    assert "sp-c300" in h.cw.labels["101"] and h.cw.messages == []


def test_decision_model_failure_does_not_stop_the_reply(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.intent.fail = True
    h.send("Do you have a waterproofing admixture?")
    assert len(h.cw.public()) == 1 and h.cw.labels == {}


def test_clear_complaint_is_always_handed_over_as_urgent(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.intent.result = IntentResult("complaint", 0.95, 1.0)
    h.send("The concrete from yesterday is separating")
    assert h.cw.status_updates == [("101", "open")] and h.cw.priorities == [("101", "urgent")]


def test_heat_only_moves_up_and_unsure_is_marked() -> None:
    hot = ["khach-nong", "mine"]
    assert merge_labels(hot, IntentResult("technical", 0.9, 0.2), "x", 0.6) == ["mine", "y-dinh-ky-thuat", "khach-nong"]
    assert merge_labels([], IntentResult("complaint", 0.4, 2.0), "x", 0.6) == ["y-dinh-chua-ro"]
    assert merge_labels([], IntentResult("greeting_other", 0.9, 0.1), "hello", 0.6) == []


def test_product_labels_and_label_names() -> None:
    assert product_labels("so sánh A100 và a 100m, C300") == ["sp-a100m", "sp-a100", "sp-c300"]
    assert all(re.fullmatch(r"[a-z0-9-]+", label) for label in all_labels())


def test_decision_api_request_and_answer(tmp_path: Path) -> None:
    import httpx

    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(url=str(request.url), key=request.headers["x-goog-api-key"], body=json.loads(request.content))
        return httpx.Response(200, json={"answers": {
            "intent": {"type": "choice", "choice": "technical", "confidence": 0.96},
            "buy_readiness": {"type": "score", "score": 0.93, "confidence": 0.8}}})

    cfg = _config(tmp_path, intent_labels=True, gemini_api_key="g-test")
    result = asyncio.run(IntentAnalyzer(cfg, transport=httpx.MockTransport(handler)).classify("dosage?"))
    assert (result.intent, result.heat()) == ("technical", "khach-am")
    assert seen["body"]["model"] == "gemini-decision-1" and seen["key"] == "g-test" and "g-test" not in seen["url"]


def test_start_command_gets_fixed_welcome_without_ai(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.send("/start")
    assert "AI assistant" in h.cw.public()[0] and "trợ lý AI" in h.cw.public()[0]
    assert h.llm.histories == [] and h.cw.status_updates == [] and h.cw.labels == {}


def test_too_many_messages_hand_over_and_stop_calling_ai(tmp_path: Path) -> None:
    h = Harness(tmp_path, hourly_message_limit=3)
    for n in range(1, 5):
        h.send(f"question {n}", msg_id=n)
    assert len(h.llm.histories) == 3
    assert h.cw.status_updates == [("101", "open")]
    labels_before = list(h.cw.labels.get("101", []))
    h.send("C 300 again", msg_id=5, status="open")
    assert h.cw.labels.get("101", []) == labels_before


def _internal(tmp_path: Path, status: int = 200, **overrides: Any):
    import httpx

    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(status, json={"ok": status == 200})

    cfg = _config(tmp_path, internal_bot_token="123:SECRET", internal_chat_ids=("-100",), **overrides)
    store = BridgeStateStore(cfg.db_path)
    return InternalBot(cfg, store, transport=httpx.MockTransport(handler)), store, sent


def test_internal_bot_alerts_once_without_personal_data(tmp_path: Path) -> None:
    bot, _, sent = _internal(tmp_path)
    for _ in range(2):
        asyncio.run(bot.on_message_handled("101", "Telegram", "complaint", True, ["khach-nong", "sp-c300"], "CRM-LEAD-1"))
    assert len(sent) == 2 and all(m["chat_id"] == "-100" for m in sent)
    assert "KHẨN" in sent[0]["text"] and "C300" in sent[0]["text"] and "CRM-LEAD-1" in sent[0]["text"]
    assert "NÓNG" in sent[1]["text"]


def test_internal_bot_reminds_when_staff_have_not_answered(tmp_path: Path) -> None:
    bot, store, sent = _internal(tmp_path, wait_alert_minutes=0)
    store.start_waiting("7")
    store.start_waiting("8")
    store.stop_waiting("8")
    asyncio.run(bot.alert_waiting())
    asyncio.run(bot.alert_waiting())
    assert len(sent) == 1 and "/conversations/7" in sent[0]["text"]


def test_internal_bot_retries_after_failure_and_never_logs_token(tmp_path: Path, caplog) -> None:
    bot, store, _ = _internal(tmp_path, status=401)
    asyncio.run(bot.send_once("k", "x"))
    assert not store.has_event("k") and "SECRET" not in caplog.text


def test_internal_bot_idle_without_settings_and_staff_reply_clears_waiting(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    assert not InternalBot(_config(tmp_path), h.store).is_configured
    h.send("Giá A100 bao nhiêu?")
    assert h.store.count_waiting() == 1
    h.send("Chào anh, em gửi báo giá", msg_id=2, msg_type="outgoing", sender="user")
    assert h.store.count_waiting() == 0


def test_daily_report_does_not_invent_numbers(tmp_path: Path) -> None:
    bot, _, _ = _internal(tmp_path)
    text = asyncio.run(bot.daily_report_text())
    assert "không đọc được" in text and "chưa được cấp quyền" in text


def test_details_given_after_handoff_are_answered_and_saved(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.send("Giá A100 bao nhiêu?", msg_id=1)
    assert h.cw.status_updates == [("101", "open")]
    h.send("Anh Minh, 0909123456", msg_id=2, status="open")
    assert h.cw.public()[-1] == "Em đã ghi nhận thông tin."
    assert len(h.erp.leads) == 1 and h.cw.status_updates == [("101", "open")]  # not reopened again
    assert h.llm.histories[-1][0]["role"] == "system" and "already been handed" in h.llm.histories[-1][0]["content"]
    assert any("nhắn thêm" in m["content"] for m in h.cw.messages if m["private"])


def test_ai_is_silent_once_staff_has_answered(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.send("Giá A100 bao nhiêu?", msg_id=1)
    h.send("Chào anh, em là Lan", msg_id=2, status="open", msg_type="outgoing", sender="user")
    before = list(h.cw.public())
    h.send("Anh Minh, 0909123456", msg_id=3, status="open")
    assert h.cw.public() == before and h.erp.leads == []


def test_no_reply_if_staff_answers_while_ai_is_thinking(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.send("Giá A100 bao nhiêu?", msg_id=1)
    real = h.llm.analyze_message

    async def slow(text, history=None):
        h.store.stop_waiting("101")
        return await real(text, history=history)

    h.llm.analyze_message = slow  # type: ignore[method-assign]
    before = list(h.cw.public())
    h.send("Anh Minh, 0909123456", msg_id=2, status="open")
    assert h.cw.public() == before


def test_company_and_email_are_passed_to_the_lead(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    real = h.llm.analyze_message

    async def with_details(text, history=None):
        return (await real(text, history=history)).model_copy(update={"company": "Penta AI", "email": "a@penta.vn", "phone": "0909123456"})

    h.llm.analyze_message = with_details  # type: ignore[method-assign]
    h.send("Anh bên Penta AI", msg_id=1)
    assert h.erp.leads[0]["company_name"] == "Penta AI" and h.erp.leads[0]["email"] == "a@penta.vn"


def test_note_never_calls_the_raw_message_a_need() -> None:
    base = BridgeAnalysis(intent="contact_info", reply_text="ok", company="Penta AI")
    assert base.lead_note("tên công ty penta AI") == "Công ty: Penta AI | Tin khách nhắn: tên công ty penta AI"
    assert base.model_copy(update={"product_note": "C300"}).lead_note("x") == "Công ty: Penta AI | Nhu cầu: C300"


def _guard(message: str, reply: str, intent: str = "product_info", **more: Any) -> BridgeAnalysis:
    return apply_deterministic_guardrails(BridgeAnalysis(intent=intent, reply_text=reply, **more), message)


@pytest.mark.parametrize(
    "message,reply,intent",
    [
        ("How much per m3?", "Use 500 ml / 100 kg of cement.", "dosage_or_technical"),
        ("pha thế nào", "Pha 1 lít cho mỗi 100 kg xi măng.", "dosage_or_technical"),
        ("giá sao", "Khoảng 25,000 VND mỗi lít.", "price_or_order"),
        ("price?", "It costs USD 3 per litre.", "price_or_order"),
        ("Can B200 be used for drinking water tanks?", "Yes, it is approved.", "documents_certificates"),
    ],
)
def test_forbidden_replies_are_replaced(message: str, reply: str, intent: str) -> None:
    result = _guard(message, reply)
    assert result.needs_human and result.intent == intent and reply not in result.reply_text


@pytest.mark.parametrize(
    "reply",
    [
        "One litre weighs about 1.07 kg ± 0.02 kg.",
        "C300 can reduce water by up to 40%.",
        "It complies with BS 5075: Part 1: 1982.",
    ],
)
def test_facts_from_datasheets_are_not_blocked(reply: str) -> None:
    result = _guard("Tell me about the product", reply)
    assert not result.needs_human and result.reply_text == reply


@pytest.mark.parametrize(
    "message",
    ["Hóa chất văng vào mắt rồi", "my worker got it in his eyes", "con tôi uống phải phụ gia", "someone swallowed it"],
)
def test_safety_always_gives_emergency_advice(message: str) -> None:
    result = _guard(message, "Please rinse and wait.", is_spam=True)
    assert result.needs_human and result.intent == "safety_emergency" and not result.is_spam
    assert "NOW" in result.reply_text or "NGAY" in result.reply_text


def _fake_llm(tmp_path: Path, content: str) -> tuple[LunaLLMClient, dict]:
    llm = LunaLLMClient(_config(tmp_path))
    seen: dict[str, Any] = {}

    async def create(**kwargs: Any) -> Any:
        seen.update(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

    llm.client.chat.completions.create = create  # type: ignore[method-assign]
    return llm, seen


def test_prompt_carries_company_knowledge_and_history(tmp_path: Path) -> None:
    llm, seen = _fake_llm(tmp_path, '```json\n{"intent":"product_info","reply_text":"Yes"}\n```')
    result = asyncio.run(llm.analyze_message("and for precast?", history=[{"role": "user", "content": "hi"}]))
    assert result.reply_text == "Yes"
    assert "B200 Plus" in seen["messages"][0]["content"] and "Tuyệt đối không" in seen["messages"][0]["content"]
    assert [m["role"] for m in seen["messages"]] == ["system", "user", "user"]
    # the gateway refuses JSON mode without this word in the input messages
    assert "json" in seen["messages"][-1]["content"] and seen["messages"][-1]["content"].endswith("and for precast?")


def test_unreadable_ai_output_goes_to_a_person(tmp_path: Path) -> None:
    llm, _ = _fake_llm(tmp_path, "not json")
    result = asyncio.run(llm.analyze_message("Xin chào, tôi cần tư vấn"))
    assert result.needs_human and result.reply_text


def test_missing_knowledge_stops_startup(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError):
        LunaLLMClient(_config(tmp_path, knowledge_dir=tmp_path))

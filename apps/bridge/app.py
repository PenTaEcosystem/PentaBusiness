"""FastAPI Integration Bridge: Chatwoot agent bot <-> AI (company knowledge) <-> ERPNext."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager, suppress
from typing import Any

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel

from chatwoot_client import ChatwootClient
from config import BridgeConfig
from erpnext_client import ERPNextClient
from flow_bot import FlowTelegramBot
from intent_labels import IntentAnalyzer, IntentResult, all_labels, load_product_labels, merge_labels
from internal_bot import InternalBot
from llm_client import BridgeAnalysis, LunaLLMClient, guess_language, template
from phone_utils import normalize_phone
from state_store import BridgeStateStore
from voice_client import VoiceClient

log = logging.getLogger("bridge")
SIGNATURE_MAX_AGE = 300  # seconds
VOICE_MAX_UPLOAD_BYTES = 4 * 1024 * 1024  # 4 MB per turn

AUDIO_MIME_NORMALIZE = {
    "audio/x-wav": "audio/wav",
    "audio/wave": "audio/wav",
    "audio/vnd.wave": "audio/wav",
    "audio/mpeg": "audio/mp3",
    "audio/x-m4a": "audio/mp4",
}
EXT_TO_AUDIO_MIME = {
    ".webm": "audio/webm",
    ".wav": "audio/wav",
    ".mp3": "audio/mp3",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
}

# Extra instruction while the chat is already with staff but nobody has answered yet
FOLLOWUP_NOTE = (
    "This conversation has already been handed to a colleague, who has not replied yet. "
    "Keep following all rules. Read the history: record what the customer now gives (name, company, phone, project, volume). "
    "Reply briefly: confirm what you noted, and ask only for contact details that are still missing, one short question at most. "
    "Never ask again for something already given. If nothing is missing, say a colleague will follow up."
)

def welcome_text(cfg: BridgeConfig) -> str:
    """Sent when a customer presses Start (Telegram sends "/start"). Fixed text, no AI call."""
    return (
        f"Hello! I am {cfg.brand_name}'s AI assistant for {cfg.business_topic_en}. "
        "Your messages are processed by AI services, so please do not send sensitive personal data. "
        "Ask for a person at any time.\n\n"
        f"Xin chào! Em là trợ lý AI của {cfg.brand_name}, hỗ trợ về {cfg.business_topic_vi}. "
        "Tin nhắn được xử lý bằng dịch vụ AI, anh/chị đừng gửi thông tin cá nhân nhạy cảm. "
        "Cần gặp nhân viên, anh/chị cứ nhắn."
    )


def is_start_command(text: str) -> bool:
    return text.split(maxsplit=1)[0].lower() == "/start" if text else False


def extract_start_token(text: str) -> str | None:
    if not is_start_command(text):
        return None
    parts = text.strip().split(maxsplit=1)
    if len(parts) < 2:
        return None
    arg = parts[1].strip()
    return arg if arg.startswith("tok_") else None


def telegram_deep_link(bot_username: str, token: str) -> str | None:
    clean = (bot_username or "").strip().lstrip("@")
    return f"https://t.me/{clean}?start={token}" if clean and token else None


def _clean_audio_mime(upload: UploadFile) -> str:
    raw = (upload.content_type or "").split(";")[0].strip().lower()
    raw = AUDIO_MIME_NORMALIZE.get(raw, raw)
    if raw.startswith("audio/") and raw != "audio/octet-stream":
        return raw
    name = (upload.filename or "").lower()
    for ext, mime in EXT_TO_AUDIO_MIME.items():
        if name.endswith(ext):
            return mime
    return "audio/webm"


def _voice_greeting(cfg: BridgeConfig, language: str, product_interest: str | None) -> str:
    if language.startswith("en"):
        topic = f"about {product_interest}" if product_interest else f"with {cfg.business_topic_en}"
        return (
            f"Hello! I am {cfg.brand_name}'s AI assistant. How can I help you {topic} today? "
            "You can speak directly or ask for a colleague at any time."
        )
    topic = f"về sản phẩm {product_interest}" if product_interest else f"về {cfg.business_topic_vi}"
    return (
        f"Xin chào! Em là trợ lý AI của {cfg.brand_name}. Anh/chị cần tư vấn gì {topic} hôm nay ạ? "
        "Anh/chị cứ nói trực tiếp hoặc nhắn khi cần gặp nhân viên nhé."
    )


def _voice_retry_text(language: str) -> str:
    if language.startswith("en"):
        return "Sorry, I didn't catch that clearly. Please try speaking again or type your message below."
    return "Dạ em chưa nghe rõ, anh/chị nói lại giúp em hoặc gõ tin nhắn bên dưới nhé."


class VoiceSessionRequest(BaseModel):
    phone: str
    consent: bool = False
    customer_name: str | None = None
    company: str | None = None
    product_interest: str | None = None
    language: str = "vi"


class VoiceEndRequest(BaseModel):
    session_token: str


class DirectChatInput(BaseModel):
    """Test payload to check AI answers without Chatwoot. Writes nothing to Chatwoot."""

    conversation_id: str = "test-conv-1"
    channel: str = "Web"
    message_text: str
    contact_id: str | None = None
    message_id: str | None = None


def _normalize_channel(raw_channel: str | None) -> str:
    val = (raw_channel or "").lower()
    if "telegram" in val:
        return "Telegram"
    if "whatsapp" in val:
        return "WhatsApp"
    if "facebook" in val:
        return "Facebook"
    return "Web"


def verify_signature(
    body: bytes, timestamp: str | None, signature: str | None, secret: str, now: float | None = None
) -> bool:
    """Chatwoot signs "<timestamp>.<raw body>" with HMAC-SHA256 using the bot's secret."""
    if not (secret and timestamp and signature and timestamp.isdigit()):
        return False
    if abs((time.time() if now is None else now) - int(timestamp)) > SIGNATURE_MAX_AGE:
        return False
    expected = "sha256=" + hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())


async def process_incoming_message(
    *,
    conversation_id: str,
    message_id: str | None,
    message_text: str,
    channel: str,
    contact_id: str | None,
    config: BridgeConfig,
    store: BridgeStateStore,
    llm: LunaLLMClient,
    erp: ERPNextClient,
    cw: ChatwootClient,
    intent: IntentAnalyzer | None = None,
    notifier: InternalBot | None = None,
    push_chatwoot: bool = True,
    followup: bool = False,
) -> dict[str, Any]:
    """Answer one customer message. The caller has already removed duplicates."""
    history = store.history(conversation_id, config.history_limit, exclude_id=message_id)
    if followup:
        history = [{"role": "system", "content": FOLLOWUP_NOTE}, *history]
    try:
        analysis: BridgeAnalysis = await llm.analyze_message(message_text, history=history)
    except Exception as exc:  # the customer must not be left without a person
        log.error("Không gọi được AI cho hội thoại %s: %s", conversation_id, type(exc).__name__)
        language = guess_language(message_text)
        analysis = BridgeAnalysis(
            intent="other",
            language=language,
            needs_human=True,
            confidence=0.0,
            reply_text=template("default", language),
            handoff_reason=f"Không gọi được AI ({type(exc).__name__}).",
        )

    detected = await classify_safely(intent, message_text, conversation_id)
    # the second opinion can only add caution: a clear complaint always reaches a person
    if detected and detected.intent == "complaint" and detected.confidence >= 0.8 and not analysis.needs_human:
        analysis = analysis.model_copy(
            update={
                "needs_human": True,
                "is_spam": False,
                "handoff_reason": "Phân tích ý định: khách đang khiếu nại.",
                "reply_text": template("default", analysis.language),
            }
        )

    actions: list[str] = ["followup"] if followup else []
    lead_id: str | None = None
    # a person may have answered while the AI was thinking: then the AI must stay silent
    still_waiting = not followup or store.is_waiting(conversation_id)

    if analysis.is_spam:
        actions.append("ignored_spam")
    else:
        existing_link = store.get_link(conversation_id)
        if config.sync_erpnext_lead and config.erpnext_company and (analysis.has_contact_info() or existing_link):
            # ERPNext being down must not stop the reply or the handoff
            try:
                lead_id = await erp.create_or_update_lead(
                    conversation_id=conversation_id,
                    channel=channel,
                    customer_name=analysis.customer_name,
                    phone=analysis.phone,
                    product_note=analysis.lead_note(message_text),
                    address=None,
                    company_name=analysis.company,
                    email=analysis.email,
                )
                store.upsert_link(
                    conversation_id,
                    contact_id=contact_id,
                    channel=channel,
                    erpnext_lead_id=lead_id,
                    phone=analysis.phone,
                )
                actions.append("synced_erpnext_lead")
            except Exception as exc:
                log.error("Không ghi được khách vào ERPNext (hội thoại %s): %s", conversation_id, exc)
                actions.append("erpnext_failed")
            if lead_id and push_chatwoot and contact_id:
                # agent bot tokens may not be allowed to edit contacts
                try:
                    await cw.update_contact_erpnext_link(contact_id, lead_id, config.erpnext_url)
                except Exception as exc:
                    log.warning("Không gắn được liên kết ERPNext vào liên hệ: %s", type(exc).__name__)
            if lead_id and push_chatwoot and hasattr(cw, "set_conversation_custom_attributes"):
                try:
                    await cw.set_conversation_custom_attributes(
                        conversation_id,
                        {
                            "erpnext_lead_id": lead_id,
                            "erpnext_lead_url": f"{config.public_erp_url}/app/lead/{lead_id}",
                        },
                    )
                except Exception as exc:
                    log.warning("Không gắn được thuộc tính ERPNext vào hội thoại: %s", type(exc).__name__)

        if push_chatwoot and analysis.reply_text and still_waiting:
            sent = await cw.send_message(conversation_id, analysis.reply_text, private=False)
            sent_id = (sent or {}).get("id")
            store.add_message(conversation_id, str(sent_id) if sent_id else None, "assistant", analysis.reply_text)
        elif analysis.reply_text:
            store.add_message(conversation_id, None, "assistant", analysis.reply_text)

        if followup:
            # already with staff: only tell them what is new, do not reopen
            if push_chatwoot and (analysis.has_contact_info() or analysis.company or analysis.needs_human):
                note = (
                    f"[AI Bridge] Khách nhắn thêm trong lúc chờ.\n- Tin nhắn: {message_text}\n"
                    f"- Thông tin khách: {analysis.lead_note(message_text)}\n- ERPNext Lead: {lead_id or 'Chưa tạo'}"
                )
                await cw.send_message(conversation_id, note, private=True)
        elif analysis.needs_human:
            actions.append("handoff_human")
            if push_chatwoot:
                note = (
                    f"[AI Bridge] {analysis.handoff_reason or 'Cần nhân viên tiếp quản'}\n"
                    f"- Tin nhắn: {message_text}\n"
                    f"- Thông tin khách: {analysis.lead_note(message_text)}\n"
                    f"- ERPNext Lead: {lead_id or 'Chưa tạo'}"
                )
                try:
                    await cw.send_message(conversation_id, note, private=True)
                finally:
                    await cw.toggle_status(conversation_id, status="open")
        elif not actions:
            actions.append("replied_auto")

    labels: list[str] = []
    if detected and push_chatwoot:
        labels = await label_safely(conversation_id, message_text, detected, config, cw, actions)
        await tag_lead_safely(conversation_id, labels, store, erp)

    if notifier and push_chatwoot and not analysis.is_spam:
        if followup:
            if lead_id and analysis.has_contact_info():
                await notifier.on_contact_added(conversation_id, channel, lead_id)
            if analysis.intent in ("complaint", "safety_emergency"):
                await notifier.on_message_handled(conversation_id, channel, analysis.intent, True, labels, lead_id)
        else:
            await notifier.on_message_handled(
                conversation_id, channel, analysis.intent, analysis.needs_human, labels, lead_id
            )

    action_taken = "+".join(actions)
    store.log_decision(
        conversation_id=conversation_id,
        message_text=message_text,
        intent=analysis.intent,
        is_spam=analysis.is_spam,
        needs_human=analysis.needs_human,
        requested_discount_pct=None,
        confidence=analysis.confidence,
        extracted={
            **analysis.model_dump(),
            "decision_model": None
            if detected is None
            else {"intent": detected.intent, "confidence": detected.confidence, "readiness": detected.readiness},
            "labels": labels,
        },
        action_taken=action_taken,
    )
    return {
        "status": "processed",
        "conversation_id": conversation_id,
        "channel": channel,
        "action_taken": action_taken,
        "erpnext_lead_id": lead_id,
        "analysis": analysis.model_dump(),
        "labels": labels,
    }


async def classify_safely(intent: IntentAnalyzer | None, text: str, conversation_id: str) -> IntentResult | None:
    """Labels are extra information: if the decision model fails, the chat goes on without them."""
    if intent is None or not intent.is_configured:
        return None
    try:
        return await intent.classify(text)
    except Exception as exc:
        log.warning("Không phân tích được ý định (hội thoại %s): %s", conversation_id, type(exc).__name__)
        return None


async def label_safely(
    conversation_id: str, text: str, detected: IntentResult, config: BridgeConfig, cw: ChatwootClient, actions: list[str]
) -> list[str]:
    try:
        labels = await cw.add_labels(
            conversation_id, lambda current: merge_labels(current, detected, text, config.intent_min_confidence)
        )
        if detected.intent == "complaint" and detected.confidence >= 0.8:
            await cw.set_priority(conversation_id, "urgent")
        actions.append("labelled")
        return labels
    except Exception as exc:
        log.warning("Không gắn được nhãn (hội thoại %s): %s", conversation_id, type(exc).__name__)
        return []


async def tag_lead_safely(conversation_id: str, labels: list[str], store: BridgeStateStore, erp: ERPNextClient) -> None:
    """Only the labels this bridge owns go to ERPNext; staff labels stay in Chatwoot."""
    link = store.get_link(conversation_id)
    tags = [x for x in labels if x in all_labels()]
    if tags and link and link.get("erpnext_lead_id"):
        try:
            await erp.tag_lead(link["erpnext_lead_id"], tags)
        except Exception as exc:
            log.warning("Không gắn được tag vào khách tiềm năng: %s", type(exc).__name__)


async def hand_over_attachment(conversation_id: str, language_hint: str, cw: ChatwootClient) -> None:
    """A message with no text (photo, file, voice) goes straight to a person."""
    await cw.send_message(conversation_id, template("default", language_hint), private=False)
    await cw.send_message(conversation_id, "[AI Bridge] Khách gửi tệp / ảnh / ghi âm, AI không đọc được.", private=True)
    await cw.toggle_status(conversation_id, status="open")


def create_app(
    config: BridgeConfig | None = None,
    *,
    store: BridgeStateStore | None = None,
    llm: LunaLLMClient | None = None,
    erp: ERPNextClient | None = None,
    cw: ChatwootClient | None = None,
    intent: IntentAnalyzer | None = None,
    notifier: InternalBot | None = None,
    voice: VoiceClient | None = None,
) -> FastAPI:
    """Application factory supporting dependency injection in tests."""
    cfg = config or BridgeConfig.load()
    load_product_labels(cfg.product_labels_file)
    state_store = store or BridgeStateStore(cfg.db_path)
    llm_client = llm or LunaLLMClient(cfg)
    erp_client = erp or ERPNextClient(cfg)
    cw_client = cw or ChatwootClient(cfg)
    intent_client = intent or IntentAnalyzer(cfg)
    voice_client = voice or VoiceClient(cfg)
    # one message at a time per conversation, so replies keep their order
    locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    internal = notifier or InternalBot(cfg, state_store, erp=erp_client)

    flow_bot = FlowTelegramBot(cfg, state_store)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        # staff notifications and Flow questions; each stays idle until it is configured
        tasks = [asyncio.create_task(bot.run_forever()) for bot in (internal, flow_bot) if bot.is_configured]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(title=f"{cfg.brand_name} AI Bridge (Chatwoot <-> AI <-> ERPNext)", version="2.0.0", lifespan=lifespan)

    @app.get("/")
    async def about() -> dict[str, str]:
        return {"service": f"{cfg.brand_name} AI bridge", "note": "Không có giao diện web. Kiểm tra tại /health"}

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "ok": True,
            "model": cfg.openai_model,
            "chatwoot_configured": cw_client.is_configured,
            "webhook_secret_set": bool(cfg.chatwoot_webhook_secret),
            "intent_labels": intent_client.is_configured,
            "internal_bot": internal.is_configured,
            "flow_bot": flow_bot.is_configured,
            "voice_stt_tts": voice_client.is_configured,
            "voice_inbox_configured": cw_client.voice_inbox_configured,
            "telegram_bot_username": cfg.telegram_bot_username,
        }

    async def run_locked(conversation_id: str, job) -> None:
        async with locks[conversation_id]:
            try:
                await job()
            except Exception as exc:
                log.error("Lỗi khi xử lý hội thoại %s: %s: %s", conversation_id, type(exc).__name__, exc)

    async def label_only(conversation_id: str, text: str) -> None:
        detected = await classify_safely(intent_client, text, conversation_id)
        if detected is not None:
            labels = await label_safely(conversation_id, text, detected, cfg, cw_client, [])
            await tag_lead_safely(conversation_id, labels, state_store, erp_client)

    async def send_welcome(conversation_id: str) -> None:
        welcome = welcome_text(cfg)
        sent = await cw_client.send_message(conversation_id, welcome, private=False)
        sent_id = (sent or {}).get("id")
        state_store.add_message(conversation_id, str(sent_id) if sent_id else None, "assistant", welcome)

    async def handle_telegram_deep_link(
        conversation_id: str,
        contact_id: str | None,
        channel: str,
        session: dict[str, Any],
    ) -> None:
        token = session["token"]
        phone = session.get("phone")
        lead_id = session.get("erpnext_lead_id")
        product = session.get("product_interest")
        lang = (session.get("language") or "vi")[:2].lower()

        if cfg.sync_erpnext_lead and cfg.erpnext_company and not lead_id and phone:
            try:
                lead_id = await erp_client.create_or_update_lead(
                    conversation_id=conversation_id,
                    channel=channel,
                    customer_name=session.get("customer_name"),
                    phone=phone,
                    product_note=f"Kết nối Telegram từ Web Voice ({product or 'chung'})",
                    company_name=session.get("company_name"),
                )
            except Exception as exc:
                log.warning("Không đồng bộ được Lead khi nhận deep-link Telegram: %s", type(exc).__name__)

        if lead_id:
            try:
                await erp_client.add_lead_comment(
                    lead_id,
                    f"[Telegram #{conversation_id}] Khách mở bot từ phiên Web ({token}) · SĐT: {phone or 'N/A'}",
                )
            except Exception as exc:
                log.warning("Không ghi được Comment vào Lead: %s", type(exc).__name__)

        state_store.claim_voice_session_for_telegram(token, conversation_id)
        state_store.upsert_link(
            conversation_id,
            contact_id=contact_id,
            channel=channel,
            erpnext_lead_id=lead_id,
            phone=phone,
        )
        if hasattr(cw_client, "set_conversation_custom_attributes"):
            attrs: dict[str, Any] = {"voice_session_token": token}
            if phone:
                attrs["phone"] = phone
            if lead_id:
                attrs["erpnext_lead_id"] = lead_id
                attrs["erpnext_lead_url"] = f"{cfg.public_erp_url}/app/lead/{lead_id}"
            if session.get("chatwoot_conversation_id"):
                attrs["source_voice_conversation_id"] = session["chatwoot_conversation_id"]
            try:
                await cw_client.set_conversation_custom_attributes(conversation_id, attrs)
            except Exception as exc:
                log.warning("Không gắn được thuộc tính deep-link vào Chatwoot: %s", type(exc).__name__)
        if lead_id and contact_id:
            try:
                await cw_client.update_contact_erpnext_link(contact_id, lead_id, cfg.erpnext_url)
            except Exception as exc:
                log.warning("Không gắn được liên kết ERPNext vào liên hệ: %s", type(exc).__name__)

        note = (
            f"[AI Bridge] Khách kết nối Telegram từ phiên Website.\n"
            f"- SĐT đã xác nhận: {phone}\n"
            f"- Sản phẩm quan tâm: {product or 'Chưa chọn'}\n"
            f"- ERPNext Lead: {lead_id or 'Chưa tạo'}"
        )
        await cw_client.send_message(conversation_id, note, private=True)

        if lang == "en":
            topic = f" regarding {product}" if product else ""
            reply = (
                f"Hello! {cfg.brand_name}'s AI assistant has received your website request{topic}. "
                "You can type your questions or send a voice message here, or ask for a colleague at any time."
            )
        else:
            topic = f" về sản phẩm {product}" if product else ""
            reply = (
                f"Xin chào! Em là trợ lý AI của {cfg.brand_name}, đã nhận yêu cầu tư vấn từ website{topic}. "
                "Anh/chị có thể nhắn tin hoặc gửi tin thoại trực tiếp tại đây, hoặc nhắn khi cần gặp nhân viên ạ."
            )
        sent = await cw_client.send_message(conversation_id, reply, private=False)
        sent_id = (sent or {}).get("id")
        state_store.add_message(conversation_id, str(sent_id) if sent_id else None, "assistant", reply)

    async def handle_shared_contact(
        conversation_id: str,
        contact_id: str | None,
        channel: str,
        attachments: list[dict[str, Any]],
    ) -> None:
        contact_att = next(
            (a for a in attachments if a.get("file_type") == "contact" and a.get("fallback_title")),
            None,
        )
        if not contact_att:
            await hand_over_attachment(conversation_id, "en", cw_client)
            return
        raw_phone = str(contact_att.get("fallback_title") or "").strip()
        phone = normalize_phone(raw_phone, cfg.default_phone_country_code) or raw_phone
        meta = contact_att.get("meta") or {}
        full_name = " ".join(
            x for x in (str(meta.get("first_name") or "").strip(), str(meta.get("last_name") or "").strip()) if x
        ) or None

        lead_id: str | None = None
        if cfg.sync_erpnext_lead and cfg.erpnext_company and phone:
            try:
                lead_id = await erp_client.create_or_update_lead(
                    conversation_id=conversation_id,
                    channel=channel,
                    customer_name=full_name,
                    phone=phone,
                    product_note=f"Khách chia sẻ thẻ liên hệ Telegram: {phone}",
                )
            except Exception as exc:
                log.warning("Không lưu được Lead từ thẻ liên hệ: %s", type(exc).__name__)
        state_store.upsert_link(
            conversation_id,
            contact_id=contact_id,
            channel=channel,
            erpnext_lead_id=lead_id,
            phone=phone,
        )
        if hasattr(cw_client, "set_conversation_custom_attributes"):
            attrs: dict[str, Any] = {"phone": phone}
            if lead_id:
                attrs["erpnext_lead_id"] = lead_id
                attrs["erpnext_lead_url"] = f"{cfg.public_erp_url}/app/lead/{lead_id}"
            try:
                await cw_client.set_conversation_custom_attributes(conversation_id, attrs)
            except Exception:
                pass
        if lead_id and contact_id:
            try:
                await cw_client.update_contact_erpnext_link(contact_id, lead_id, cfg.erpnext_url)
            except Exception:
                pass

        await cw_client.send_message(
            conversation_id,
            f"[AI Bridge] Khách chia sẻ SĐT xác thực qua Telegram: {phone}\n- ERPNext Lead: {lead_id or 'Chưa tạo'}",
            private=True,
        )
        reply = (
            "Cảm ơn anh/chị, em đã ghi nhận số điện thoại liên hệ. Anh/chị cần tư vấn sản phẩm hay dự án nào ạ? / "
            "Thank you, we have noted your phone number. How can we help with your project?"
        )
        sent = await cw_client.send_message(conversation_id, reply, private=False)
        sent_id = (sent or {}).get("id")
        state_store.add_message(conversation_id, str(sent_id) if sent_id else None, "assistant", reply)

    async def handle_voice_attachment(
        conversation_id: str,
        message_id: str | None,
        contact_id: str | None,
        channel: str,
        attachments: list[dict[str, Any]],
        followup: bool = False,
    ) -> None:
        audio_att = next(
            (a for a in attachments if a.get("file_type") == "audio" and a.get("data_url")),
            None,
        )
        if not audio_att or not voice_client.is_configured:
            await hand_over_attachment(conversation_id, "en", cw_client)
            return
        downloaded = await cw_client.download_attachment(str(audio_att["data_url"]))
        if not downloaded:
            await hand_over_attachment(conversation_id, "en", cw_client)
            return
        audio_bytes, ctype = downloaded
        try:
            transcript = await voice_client.transcribe(audio_bytes, ctype)
        except Exception as exc:
            log.warning("Không phiên âm được tin thoại: %s", type(exc).__name__)
            transcript = ""
        if not transcript:
            await hand_over_attachment(conversation_id, "en", cw_client)
            return
        state_store.add_message(conversation_id, message_id, "user", transcript)
        await cw_client.send_message(
            conversation_id,
            f"[AI Bridge] Nội dung tin thoại khách gửi: \"{transcript}\"",
            private=True,
        )
        await process_incoming_message(
            conversation_id=conversation_id,
            message_id=message_id,
            message_text=transcript,
            channel=channel,
            contact_id=contact_id,
            config=cfg,
            store=state_store,
            llm=llm_client,
            erp=erp_client,
            cw=cw_client,
            intent=intent_client,
            notifier=internal,
            followup=followup,
        )

    async def hand_over_flood(conversation_id: str, text: str) -> None:
        """Too many messages in an hour: stop calling the AI and give the chat to a person."""
        await cw_client.send_message(conversation_id, template("default", guess_language(text)), private=False)
        await cw_client.send_message(
            conversation_id,
            f"[AI Bridge] Quá {cfg.hourly_message_limit} tin trong một giờ. AI ngừng trả lời hội thoại này.",
            private=True,
        )
        await cw_client.toggle_status(conversation_id, status="open")

    @app.post("/webhooks/chatwoot")
    async def chatwoot_webhook(request: Request, background: BackgroundTasks) -> dict[str, Any]:
        if not cfg.chatwoot_webhook_secret:
            raise HTTPException(status_code=503, detail="CHATWOOT_WEBHOOK_SECRET is not set")
        body = await request.body()
        if not verify_signature(
            body,
            request.headers.get("x-chatwoot-timestamp"),
            request.headers.get("x-chatwoot-signature"),
            cfg.chatwoot_webhook_secret,
        ):
            raise HTTPException(status_code=401, detail="Bad signature")
        try:
            payload = json.loads(body)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid JSON") from None

        event = payload.get("event")
        if event == "conversation_resolved" and payload.get("id") is not None:
            state_store.stop_waiting(str(payload["id"]))
        if event != "message_created":
            return {"status": "ignored", "reason": f"event={event}"}
        if payload.get("private"):
            return {"status": "ignored", "reason": "private_note"}

        conversation = payload.get("conversation") or {}
        conversation_id = str(conversation.get("id") or "")
        if not conversation_id:
            raise HTTPException(status_code=400, detail="Missing conversation.id")
        if (conversation.get("channel") or "").lower() == "channel::api":
            return {"status": "ignored", "reason": "api_channel_managed_directly"}
        content = (payload.get("content") or "").strip()
        message_id = str(payload.get("id")) if payload.get("id") is not None else None
        msg_type = payload.get("message_type")

        if msg_type == "outgoing":
            # replies from staff are context for later turns
            if content:
                state_store.add_message(conversation_id, message_id, "assistant", content)
            if (payload.get("sender") or {}).get("type") == "user":
                state_store.stop_waiting(conversation_id)  # a person has answered
            return {"status": "ignored", "reason": "outgoing_recorded"}
        sender = payload.get("sender") or {}
        if msg_type != "incoming" or sender.get("type") in ("user", "agent_bot"):
            return {"status": "ignored", "reason": f"message_type={msg_type}"}

        if message_id and not state_store.mark_event_if_new(f"msg:{message_id}", source="chatwoot"):
            return {"status": "duplicate_ignored"}
        if content:
            state_store.add_message(conversation_id, message_id, "user", content)

        over_limit = state_store.customer_messages_last_hour(conversation_id) > cfg.hourly_message_limit

        # With staff: the AI stays quiet once a person has answered. Until then it keeps taking the
        # customer's details, otherwise it would ask for them and then ignore the answer.
        attachments = payload.get("attachments") or []
        followup = (
            conversation.get("status") == "open"
            and (bool(content) or bool(attachments))
            and not over_limit
            and not is_start_command(content)
            and state_store.is_waiting(conversation_id)
        )
        if conversation.get("status") == "open" and not followup:
            if content and intent_client.is_configured and not over_limit and not is_start_command(content):
                background.add_task(run_locked, conversation_id, lambda: label_only(conversation_id, content))
            return {"status": "ignored", "reason": "human_handling_open_conversation"}

        channel = _normalize_channel(conversation.get("channel") or (payload.get("inbox") or {}).get("name"))
        contact_id = str(sender.get("id")) if sender.get("id") is not None else None

        if not content:
            if attachments:
                if any(a.get("file_type") == "contact" and a.get("fallback_title") for a in attachments):
                    background.add_task(
                        run_locked,
                        conversation_id,
                        lambda: handle_shared_contact(conversation_id, contact_id, channel, attachments),
                    )
                    return {"status": "accepted", "reason": "contact_card"}
                if voice_client.is_configured and any(
                    a.get("file_type") == "audio" and a.get("data_url") for a in attachments
                ):
                    background.add_task(
                        run_locked,
                        conversation_id,
                        lambda: handle_voice_attachment(
                            conversation_id, message_id, contact_id, channel, attachments, followup=followup
                        ),
                    )
                    return {"status": "accepted", "reason": "voice_note"}
                background.add_task(run_locked, conversation_id, lambda: hand_over_attachment(conversation_id, "en", cw_client))
                return {"status": "accepted", "reason": "attachment_handoff"}
            return {"status": "ignored", "reason": "empty_text_content"}

        if over_limit:
            background.add_task(run_locked, conversation_id, lambda: hand_over_flood(conversation_id, content))
            return {"status": "accepted", "reason": "hourly_limit_handoff"}

        if is_start_command(content):
            start_token = extract_start_token(content)
            if start_token:
                session = state_store.get_voice_session(start_token)
                if session and not state_store.is_voice_session_expired(session):
                    background.add_task(
                        run_locked,
                        conversation_id,
                        lambda: handle_telegram_deep_link(conversation_id, contact_id, channel, session),
                    )
                    return {"status": "accepted", "reason": "telegram_deep_link"}
            background.add_task(run_locked, conversation_id, lambda: send_welcome(conversation_id))
            return {"status": "accepted", "reason": "welcome"}

        # Chatwoot waits only a few seconds, so answer now and call the AI afterwards
        background.add_task(
            run_locked,
            conversation_id,
            lambda: process_incoming_message(
                conversation_id=conversation_id,
                message_id=message_id,
                message_text=content,
                channel=channel,
                contact_id=contact_id,
                config=cfg,
                store=state_store,
                llm=llm_client,
                erp=erp_client,
                cw=cw_client,
                intent=intent_client,
                notifier=internal,
                followup=followup,
            ),
        )
        return {"status": "accepted"}

    @app.post("/api/voice/session")
    async def create_voice_session_endpoint(body: VoiceSessionRequest) -> dict[str, Any]:
        if not body.consent:
            raise HTTPException(status_code=400, detail="Cần đồng ý cung cấp thông tin trước khi bắt đầu.")
        norm_phone = normalize_phone(body.phone, cfg.default_phone_country_code)
        if not norm_phone:
            raise HTTPException(status_code=400, detail="Số điện thoại không hợp lệ.")

        lang = "en" if (body.language or "").strip().lower().startswith("en") else "vi"
        token = f"tok_{secrets.token_hex(8)}"
        source_id = f"voice:{norm_phone}"
        product_interest = (body.product_interest or "").strip() or None
        customer_name = (body.customer_name or "").strip() or None
        company_name = (body.company or "").strip() or None

        cw_conv_id: str | None = None
        if cw_client.voice_inbox_configured:
            try:
                await cw_client.create_voice_contact(
                    source_id=source_id,
                    name=customer_name or f"Khách Web ({norm_phone})",
                    phone_number=norm_phone,
                    custom_attributes={"voice_source": "website"},
                )
                conv = await cw_client.create_voice_conversation(
                    source_id,
                    custom_attributes={"product_interest": product_interest} if product_interest else None,
                )
                if conv and conv.get("id") is not None:
                    cw_conv_id = str(conv["id"])
            except Exception as exc:
                log.warning("Không khởi tạo được hội thoại Chatwoot Web Voice: %s", type(exc).__name__)

        lead_id: str | None = None
        if cfg.sync_erpnext_lead and cfg.erpnext_company:
            note_parts = ["Khách đồng ý tư vấn qua Website AI Voice / Telegram"]
            if product_interest:
                note_parts.append(f"Sản phẩm quan tâm: {product_interest}")
            try:
                lead_id = await erp_client.create_or_update_lead(
                    conversation_id=cw_conv_id or f"voice-init-{norm_phone}",
                    channel="Web Voice",
                    customer_name=customer_name,
                    phone=norm_phone,
                    product_note=" | ".join(note_parts),
                    company_name=company_name,
                )
            except Exception as exc:
                log.warning("Không tạo/cập nhật được Lead cho Web Voice: %s", type(exc).__name__)

        state_store.create_voice_session(
            token=token,
            phone=norm_phone,
            customer_name=customer_name,
            company_name=company_name,
            product_interest=product_interest,
            language=lang,
            consent=True,
            erpnext_lead_id=lead_id,
            chatwoot_source_id=source_id,
            chatwoot_conversation_id=cw_conv_id,
        )

        conv_key = cw_conv_id or f"voice:{token}"
        if cw_conv_id:
            state_store.upsert_link(
                cw_conv_id,
                channel="Web Voice",
                erpnext_lead_id=lead_id,
                phone=norm_phone,
            )
            if hasattr(cw_client, "set_conversation_custom_attributes"):
                conv_attrs: dict[str, Any] = {"phone": norm_phone, "voice_session_token": token}
                if product_interest:
                    conv_attrs["product_interest"] = product_interest
                if lead_id:
                    conv_attrs["erpnext_lead_id"] = lead_id
                    conv_attrs["erpnext_lead_url"] = f"{cfg.public_erp_url}/app/lead/{lead_id}"
                try:
                    await cw_client.set_conversation_custom_attributes(cw_conv_id, conv_attrs)
                except Exception as exc:
                    log.warning("Không gắn được thuộc tính cuộc gọi lên Chatwoot: %s", type(exc).__name__)
            try:
                await cw_client.send_message(
                    cw_conv_id,
                    (
                        f"[Web Voice] Khách bắt đầu phiên gọi AI.\n"
                        f"- SĐT: {norm_phone}\n"
                        f"- Tên/Công ty: {customer_name or 'Chưa nhập'} / {company_name or 'Chưa nhập'}\n"
                        f"- Sản phẩm quan tâm: {product_interest or 'Chưa chọn'}\n"
                        f"- ERPNext Lead: {lead_id or 'Chưa tạo'}"
                    ),
                    private=True,
                )
            except Exception:
                pass

        greeting_text = _voice_greeting(cfg, lang, product_interest)
        sent_id: str | None = None
        if cw_conv_id:
            try:
                sent = await cw_client.send_message(cw_conv_id, greeting_text, private=False)
                if sent and sent.get("id") is not None:
                    sent_id = str(sent["id"])
            except Exception:
                pass
        state_store.add_message(conv_key, sent_id, "assistant", greeting_text)

        audio_out = await voice_client.synthesize(greeting_text, language=lang)
        audio_b64 = base64.b64encode(audio_out[0]).decode("ascii") if audio_out else None
        audio_mime = audio_out[1] if audio_out else None

        return {
            "session_token": token,
            "phone": norm_phone,
            "erpnext_lead_id": lead_id,
            "chatwoot_conversation_id": cw_conv_id,
            "telegram_url": telegram_deep_link(cfg.telegram_bot_username, token),
            "greeting_text": greeting_text,
            "greeting_audio_b64": audio_b64,
            "greeting_audio_mime": audio_mime,
            "max_turns": cfg.voice_max_turns,
        }

    @app.post("/api/voice/turn")
    async def voice_turn_endpoint(
        session_token: str = Form(...),
        file: UploadFile | None = File(None),
        text: str | None = Form(None),
        synthesize_audio: bool = Form(True),
    ) -> dict[str, Any]:
        session = state_store.get_voice_session(session_token)
        if not session:
            raise HTTPException(status_code=404, detail="Phiên gọi không tồn tại.")
        if session.get("status") != "active" or state_store.is_voice_session_expired(session):
            raise HTTPException(status_code=410, detail="Phiên gọi đã kết thúc hoặc hết hạn.")

        lang = (session.get("language") or "vi")[:2].lower()
        tg_url = telegram_deep_link(cfg.telegram_bot_username, session_token)
        if int(session.get("turn_count") or 0) >= cfg.voice_max_turns:
            raise HTTPException(
                status_code=429,
                detail=f"Đã đạt giới hạn {cfg.voice_max_turns} lượt cho một cuộc gọi. Anh/chị tiếp tục qua Telegram nhé.",
            )

        conv_key = session.get("chatwoot_conversation_id") or f"voice:{session_token}"
        cw_conv_id = session.get("chatwoot_conversation_id")
        cw_source_id = session.get("chatwoot_source_id")

        audio_bytes: bytes | None = None
        audio_mime = "audio/webm"
        audio_filename = "voice.webm"

        async with locks[conv_key]:
            latest = state_store.get_voice_session(session_token)
            if not latest or latest.get("status") != "active":
                raise HTTPException(status_code=410, detail="Phiên gọi đã kết thúc.")
            if int(latest.get("turn_count") or 0) >= cfg.voice_max_turns:
                raise HTTPException(status_code=429, detail="Đã đạt giới hạn lượt gọi.")

            if file is not None:
                audio_bytes = await file.read()
                if len(audio_bytes) > VOICE_MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="Đoạn ghi âm vượt quá 4 MB.")
                if not audio_bytes:
                    raise HTTPException(status_code=400, detail="Tệp âm thanh trống.")
                audio_mime = _clean_audio_mime(file)
                audio_filename = file.filename or "voice.webm"
                try:
                    transcript = await voice_client.transcribe(audio_bytes, audio_mime)
                except Exception as exc:
                    log.warning("STT failed for voice turn: %s", type(exc).__name__)
                    raise HTTPException(status_code=502, detail="Không nhận dạng được giọng nói lúc này.") from None
                if not transcript:
                    return {
                        "retry": True,
                        "transcript": "",
                        "reply_text": _voice_retry_text(lang),
                        "reply_audio_b64": None,
                        "reply_audio_mime": None,
                        "intent": "retry",
                        "needs_human": False,
                        "labels": [],
                        "erpnext_lead_id": latest.get("erpnext_lead_id"),
                        "telegram_url": tg_url,
                        "turn_count": int(latest.get("turn_count") or 0),
                        "max_turns": cfg.voice_max_turns,
                    }
            else:
                transcript = (text or "").strip()
                if not transcript:
                    raise HTTPException(status_code=400, detail="Thiếu tệp âm thanh hoặc nội dung tin nhắn.")

            turn_count = state_store.increment_voice_turn(session_token)

            incoming_msg_id: str | None = None
            if cw_conv_id and cw_source_id and cw_client.voice_inbox_configured:
                try:
                    created = await cw_client.send_voice_incoming(
                        cw_source_id,
                        cw_conv_id,
                        transcript,
                        audio_bytes=audio_bytes,
                        filename=audio_filename,
                        mime_type=audio_mime,
                    )
                    if created and created.get("id") is not None:
                        incoming_msg_id = str(created["id"])
                except Exception as exc:
                    log.warning("Không đẩy được tin nhắn thoại lên Chatwoot: %s", type(exc).__name__)

            state_store.add_message(conv_key, incoming_msg_id, "user", transcript)
            followup = bool(cw_conv_id and state_store.is_waiting(conv_key))

            result = await process_incoming_message(
                conversation_id=conv_key,
                message_id=incoming_msg_id,
                message_text=transcript,
                channel="Web Voice",
                contact_id=None,
                config=cfg,
                store=state_store,
                llm=llm_client,
                erp=erp_client,
                cw=cw_client,
                intent=intent_client,
                notifier=internal,
                push_chatwoot=bool(cw_conv_id),
                followup=followup,
            )

        lead_id = result.get("erpnext_lead_id") or session.get("erpnext_lead_id")
        if result.get("erpnext_lead_id") and not session.get("erpnext_lead_id"):
            state_store.update_voice_session(session_token, erpnext_lead_id=result["erpnext_lead_id"])

        analysis = result.get("analysis") or {}
        reply_text = str(analysis.get("reply_text") or "").strip()
        reply_lang = str(analysis.get("language") or lang)
        audio_b64: str | None = None
        audio_mime_out: str | None = None
        if synthesize_audio and reply_text:
            audio_out = await voice_client.synthesize(reply_text, language=reply_lang)
            if audio_out:
                audio_b64 = base64.b64encode(audio_out[0]).decode("ascii")
                audio_mime_out = audio_out[1]

        return {
            "retry": False,
            "transcript": transcript,
            "reply_text": reply_text,
            "reply_audio_b64": audio_b64,
            "reply_audio_mime": audio_mime_out,
            "intent": analysis.get("intent", "other"),
            "needs_human": bool(analysis.get("needs_human")),
            "labels": result.get("labels", []),
            "erpnext_lead_id": lead_id,
            "telegram_url": tg_url,
            "turn_count": turn_count,
            "max_turns": cfg.voice_max_turns,
        }

    @app.post("/api/voice/end")
    async def end_voice_session_endpoint(body: VoiceEndRequest) -> dict[str, Any]:
        session = state_store.get_voice_session(body.session_token)
        if not session:
            raise HTTPException(status_code=404, detail="Phiên gọi không tồn tại.")
        turn_count = state_store.end_voice_session(body.session_token)
        cw_conv_id = session.get("chatwoot_conversation_id")
        lead_id = session.get("erpnext_lead_id")
        if cw_conv_id:
            try:
                await cw_client.send_message(
                    cw_conv_id,
                    f"[Web Voice] Khách kết thúc cuộc gọi AI (Tổng cộng {turn_count} lượt trao đổi).",
                    private=True,
                )
            except Exception:
                pass
        if lead_id:
            try:
                await erp_client.add_lead_comment(
                    lead_id,
                    f"[Web Voice] Kết thúc phiên gọi AI trên website ({turn_count} lượt).",
                )
            except Exception:
                pass
        return {
            "ok": True,
            "turn_count": turn_count,
            "erpnext_lead_id": lead_id,
            "telegram_url": telegram_deep_link(cfg.telegram_bot_username, body.session_token),
        }

    if cfg.enable_chat_test:

        @app.post("/chat/test")
        async def direct_chat_test(body: DirectChatInput) -> dict[str, Any]:
            message_id = body.message_id or f"test-{uuid.uuid4().hex}"
            state_store.add_message(body.conversation_id, message_id, "user", body.message_text)
            return await process_incoming_message(
                conversation_id=body.conversation_id,
                message_id=message_id,
                message_text=body.message_text,
                channel=body.channel,
                contact_id=body.contact_id,
                config=cfg,
                store=state_store,
                llm=llm_client,
                erp=erp_client,
                cw=cw_client,
                push_chatwoot=False,
            )

    return app


app = create_app()

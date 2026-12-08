"""Internal Telegram bot for staff: notifications. This part only sends; questions to Flow are in flow_bot.py.

Nothing personal goes to Telegram: no phone numbers, no names, no customer message text.
A notification says what happened and links to the record, where ERP/Chatwoot check access.

Command line (inside the container):
    python internal_bot.py chats   - list chats the bot has been added to, to fill the allow list
    python internal_bot.py test    - send a test message to the allowed chats
    python internal_bot.py report  - send the daily report now
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from datetime import datetime, timedelta, timezone

import httpx

from config import BridgeConfig
from state_store import BridgeStateStore

log = logging.getLogger("bridge.internal")
# the bot token is part of the request address: request logging must stay off
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

HANDOFF_TITLES = {
    "complaint": "🔴 KHẨN: khách khiếu nại / báo sự cố",
    "safety_emergency": "🆘 KHẨN: tai nạn hoặc phơi nhiễm hóa chất",
    "price_or_order": "💰 Khách hỏi giá / đặt hàng",
    "dosage_or_technical": "🧪 Khách hỏi kỹ thuật / liều lượng",
    "documents_certificates": "📄 Khách hỏi chứng chỉ / tài liệu",
}
URGENT = {"complaint", "safety_emergency"}


class InternalBot:
    def __init__(
        self, config: BridgeConfig, store: BridgeStateStore, erp=None, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.config = config
        self.store = store
        self.erp = erp
        self.transport = transport

    @property
    def is_configured(self) -> bool:
        return bool(self.config.internal_bot_token and self.config.internal_chat_ids)

    async def _call(self, method: str, payload: dict | None = None) -> dict | None:
        url = f"https://api.telegram.org/bot{self.config.internal_bot_token}/{method}"
        try:
            async with httpx.AsyncClient(timeout=15.0, transport=self.transport) as client:
                r = await client.post(url, json=payload or {})
            if r.status_code != 200:
                log.warning("Telegram nội bộ từ chối %s: HTTP %s", method, r.status_code)
                return None
            return r.json()
        except Exception as exc:  # never log the exception text: it can contain the token
            log.warning("Không gọi được Telegram nội bộ (%s): %s", method, type(exc).__name__)
            return None

    async def send(self, text: str) -> int:
        """Send to the allowed chats only. Returns how many accepted it."""
        if not self.is_configured:
            return 0
        sent = 0
        for chat_id in self.config.internal_chat_ids:
            if await self._call("sendMessage", {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}):
                sent += 1
        return sent

    async def send_once(self, key: str, text: str) -> None:
        """One notification per event. If Telegram refuses it, it may be tried again later."""
        if not self.is_configured or self.store.has_event(key):
            return
        if await self.send(text):
            self.store.mark_event_if_new(key, source="internal_bot")

    def conversation_link(self, conversation_id: str) -> str:
        return f"{self.config.public_chatwoot_url}/app/accounts/{self.config.chatwoot_account_id}/conversations/{conversation_id}"

    def lead_link(self, lead_id: str) -> str:
        return f"{self.config.public_erp_url}/app/lead/{lead_id}"

    async def on_message_handled(
        self, conversation_id: str, channel: str, intent: str, needs_human: bool, labels: list[str], lead_id: str | None
    ) -> None:
        links = f"\nChat: {self.conversation_link(conversation_id)}"
        if lead_id:
            links += f"\nKhách tiềm năng: {self.lead_link(lead_id)}"
        products = ", ".join(x[3:].upper() for x in labels if x.startswith("sp-"))
        about = f"\nKênh: {channel}" + (f" · Sản phẩm nhắc tới: {products}" if products else "")
        urgent = intent in URGENT or "y-dinh-khieu-nai" in labels
        if needs_human:
            self.store.start_waiting(conversation_id)
            title = HANDOFF_TITLES.get(intent) or ("🔴 KHẨN: khách khiếu nại" if urgent else "🙋 Khách cần nhân viên trả lời")
            await self.send_once(f"notify:handoff:{conversation_id}:{intent}", f"{title}{about}{links}")
        if "khach-nong" in labels:
            await self.send_once(f"notify:hot:{conversation_id}", f"🔥 Khách NÓNG (sẵn sàng mua){about}{links}")

    async def on_contact_added(self, conversation_id: str, channel: str, lead_id: str) -> None:
        await self.send_once(
            f"notify:contact:{conversation_id}",
            f"📇 Khách đang chờ đã để lại thông tin liên hệ\nKênh: {channel}"
            f"\nChat: {self.conversation_link(conversation_id)}\nKhách tiềm năng: {self.lead_link(lead_id)}",
        )

    async def alert_waiting(self) -> None:
        for conversation_id in self.store.overdue_waiting(self.config.wait_alert_minutes):
            text = (
                f"⏰ Chat đã chuyển cho nhân viên hơn {self.config.wait_alert_minutes} phút mà chưa ai trả lời."
                f"\nChat: {self.conversation_link(conversation_id)}"
            )
            if await self.send(text):
                self.store.mark_waiting_alerted(conversation_id)

    def local_now(self) -> datetime:
        return datetime.now(timezone(timedelta(hours=self.config.internal_utc_offset)))

    async def daily_report_text(self) -> str:
        stats = self.store.stats_since(24)
        lines = [
            f"📊 {self.config.brand_name} · báo cáo {self.local_now():%d/%m/%Y %H:%M}",
            "Trong 24 giờ qua:",
            f"• Hội thoại có tin được AI xử lý: {stats['conversations']}",
            f"• Hội thoại chuyển cho nhân viên: {stats['handoffs']}",
            f"• Hội thoại khách nóng: {stats['hot']}",
            f"• Đang chờ nhân viên trả lời: {self.store.count_waiting()}",
        ]
        try:
            count = await self.erp.count_new_leads(24) if self.erp else None
        except Exception as exc:
            log.warning("Không đọc được khách tiềm năng: %s", type(exc).__name__)
            count = None
        lines.append("• Khách tiềm năng mới trong ERP: " + ("không đọc được" if count is None else str(count)))
        lines.append("• Doanh thu và công việc quá hạn: chưa có (bot chưa được cấp quyền đọc)")
        return "\n".join(lines)

    async def maybe_daily_report(self) -> None:
        now = self.local_now()
        if now.hour == self.config.daily_report_hour:
            await self.send_once(f"notify:daily:{now:%Y-%m-%d}", await self.daily_report_text())

    async def run_forever(self, interval_seconds: int = 60) -> None:
        while True:
            try:
                await self.alert_waiting()
                await self.maybe_daily_report()
            except Exception as exc:
                log.error("Lỗi vòng lặp bot nội bộ: %s", type(exc).__name__)
            await asyncio.sleep(interval_seconds)


async def _cli(command: str) -> None:
    from erpnext_client import ERPNextClient

    config = BridgeConfig.load()
    bot = InternalBot(config, BridgeStateStore(config.db_path), erp=ERPNextClient(config))
    if not config.internal_bot_token:
        print("Chưa có INTERNAL_TELEGRAM_BOT_TOKEN trong bridge/.env")
        return
    if command == "chats":
        data = await bot._call("getUpdates")
        if data is None:
            print("Không đọc được tin: token sai, mạng lỗi, hoặc bot hỏi Flow đang chạy (tạm để trống FLOW_TELEGRAM_USERS rồi khởi động lại).")
            return
        chats = {}
        for update in data.get("result", []):
            for key in ("message", "my_chat_member", "channel_post"):
                chat = (update.get(key) or {}).get("chat")
                if chat:
                    chats[chat["id"]] = (chat.get("type"), chat.get("title") or "(chat riêng)")
        if not chats:
            print("Chưa thấy chat nào. Thêm bot vào nhóm (hoặc bấm Start), gửi /start trong đó rồi chạy lại.")
        for chat_id, (kind, title) in chats.items():
            print(f"{chat_id}\t{kind}\t{title}")
        return
    if not config.internal_chat_ids:
        print("Chưa có INTERNAL_TELEGRAM_CHAT_IDS trong bridge/.env")
        return
    text = await bot.daily_report_text() if command == "report" else f"✅ {config.brand_name}: bot nội bộ đã kết nối. Đây là tin thử."
    print(f"đã gửi tới {await bot.send(text)}/{len(config.internal_chat_ids)} nơi nhận")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(_cli(sys.argv[1] if len(sys.argv) > 1 else "test"))

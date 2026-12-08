"""Staff ask ERPNext Flow agents from Telegram. Read-only.

Who may ask: only Telegram users listed in FLOW_TELEGRAM_USERS, in a private chat. Each one is tied
to their own ERP API key, so Flow runs with that person's ERP permissions. Disable the ERP user and
the bot stops answering them.

Nothing is ever changed in ERP: every chat is opened in "Ask" mode, where Flow stops before any tool
that needs confirmation, and this bot never approves. A stopped run is cancelled.

Uses long polling, so no public webhook is needed. Message text is not logged.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import httpx

from config import BridgeConfig
from state_store import BridgeStateStore

log = logging.getLogger("bridge.flow")
# the bot token is part of the request address: request logging must stay off
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

API = "/api/method/frappe.flow.api.api."
IDLE_NEW_CHAT_SECONDS = 2 * 3600
TELEGRAM_LIMIT = 3900
HINT = "[Câu hỏi gửi qua Telegram. Trả lời ngắn gọn, không dùng bảng. Không nêu số điện thoại hay email của ai.]\n"
HELP = (
    "Em là trợ lý ERP (Flow) qua Telegram. Em chỉ ĐỌC dữ liệu, theo đúng quyền ERP của bạn.\n"
    "Cứ nhắn câu hỏi bằng chữ.\n"
    "/troly - xem và đổi trợ lý\n"
    "/moi - mở cuộc chat mới\n"
    "Việc tạo, sửa, duyệt, xóa: làm trong ERP."
)
# a date such as 2026-12-01 must survive, so a number only counts as a phone with 9 digits or more
PHONE = re.compile(r"(?<![\w.,/-])(?:\+|0)\d(?:[ .-]?\d){7,13}(?!\w)")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]*\w")


class FlowError(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status


def clean_reply(text: str) -> str:
    """Telegram shows plain text. Contact details do not go through Telegram's servers."""
    text = re.sub(r"\*\*|__", "", text)
    text = re.sub(r"(?m)^#{1,6}\s*", "", text)
    text = EMAIL.sub("[email ẩn]", text)
    return PHONE.sub("[số ẩn]", text).strip()


def split_message(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    parts: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        cut = cut if cut > limit // 2 else limit
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    return [*parts, text] if text else parts


def final_text(entries: list[dict]) -> str:
    """The text of the last assistant message that said anything."""
    for entry in reversed(entries):
        if entry.get("type") != "assistant_message":
            continue
        content = entry.get("content")
        if isinstance(content, str):
            text = content
        else:
            text = "\n".join(b.get("text", "") for b in content or [] if b.get("type") == "text")
        if text.strip():
            return text.strip()
    return ""


@dataclass
class UserState:
    agent: str | None = None
    session: str | None = None
    day: str = ""
    last_used: float = 0.0
    busy: bool = False
    asked: list[float] = field(default_factory=list)


class FlowTelegramBot:
    def __init__(
        self,
        config: BridgeConfig,
        store: BridgeStateStore,
        transport: httpx.AsyncBaseTransport | None = None,
        poll_seconds: float = 2.0,
        run_timeout: float = 180.0,
    ) -> None:
        self.config = config
        self.store = store
        self.transport = transport
        self.poll_seconds = poll_seconds
        self.run_timeout = run_timeout
        self.users = {uid: (key, secret) for uid, key, secret in config.flow_users}
        self.states: dict[str, UserState] = {}
        self._tasks: set[asyncio.Task] = set()

    @property
    def is_configured(self) -> bool:
        return bool(self.config.internal_bot_token and self.users)

    # ---- Telegram ----
    async def _telegram(self, method: str, payload: dict, timeout: float = 15.0) -> dict | None:
        url = f"https://api.telegram.org/bot{self.config.internal_bot_token}/{method}"
        try:
            async with httpx.AsyncClient(timeout=timeout, transport=self.transport) as client:
                r = await client.post(url, json=payload)
            if r.status_code != 200:
                log.warning("Telegram từ chối %s: HTTP %s", method, r.status_code)
                return None
            return r.json()
        except Exception as exc:  # never log the exception text: it can contain the token
            log.warning("Không gọi được Telegram (%s): %s", method, type(exc).__name__)
            return None

    async def reply(self, chat_id: int | str, text: str) -> None:
        for part in split_message(text):
            await self._telegram("sendMessage", {"chat_id": chat_id, "text": part, "disable_web_page_preview": True})

    # ---- ERPNext Flow, always as the asking person ----
    async def _flow(self, uid: str, method: str, data: dict | None = None, params: dict | None = None):
        key, secret = self.users[uid]
        headers = {"Authorization": f"token {key}:{secret}", "Accept": "application/json"}
        async with httpx.AsyncClient(timeout=60.0, headers=headers, transport=self.transport) as client:
            url = self.config.erpnext_url + API + method
            r = await client.post(url, json=data) if data is not None else await client.get(url, params=params or {})
        if r.status_code != 200:
            raise FlowError(r.status_code)
        return r.json().get("message")

    async def available_agents(self, uid: str) -> list[str]:
        """Agents on the read-only list that this person's ERP roles also allow."""
        boot = await self._flow(uid, "boot")
        mine = {a["name"] for a in boot.get("agents", [])}
        return [name for name in self.config.flow_agents if name in mine]

    # ---- handling ----
    def today(self) -> str:
        return f"{datetime.now(timezone(timedelta(hours=self.config.internal_utc_offset))):%Y-%m-%d}"

    async def handle_update(self, update: dict) -> None:
        message = update.get("message") or {}
        chat = message.get("chat") or {}
        sender = message.get("from") or {}
        if chat.get("type") != "private" or sender.get("is_bot") or not sender.get("id"):
            return  # groups only receive notifications; they cannot ask
        uid, chat_id = str(sender["id"]), chat["id"]
        if uid not in self.users:
            if self.store.mark_event_if_new(f"flowbot:unknown:{uid}:{self.today()}", source="flow_bot"):
                await self.reply(chat_id, f"Bạn chưa được cấp quyền dùng bot này.\nMã Telegram của bạn: {uid}\nGửi mã này cho quản trị viên.")
            return
        text = (message.get("text") or "").strip()
        state = self.states.setdefault(uid, UserState())
        if not text:
            await self.reply(chat_id, "Bot chỉ đọc được tin nhắn chữ.")
            return
        command, _, argument = text.partition(" ")
        command = command.split("@")[0].lower()
        if command in ("/start", "/help"):
            await self.reply(chat_id, HELP)
            return
        if command == "/moi":
            state.session = None
            await self.reply(chat_id, "Đã mở cuộc chat mới. Bạn hỏi đi.")
            return
        if state.busy:
            await self.reply(chat_id, "Em đang trả lời câu trước, chờ em một chút.")
            return
        state.busy = True
        try:
            if command == "/troly":
                await self._choose_agent(uid, chat_id, state, argument.strip())
            elif command.startswith("/"):
                await self.reply(chat_id, HELP)
            else:
                await self._ask(uid, chat_id, state, text)
        except FlowError as exc:
            log.warning("Flow từ chối người dùng Telegram %s: HTTP %s", uid, exc.status)
            state.session = None
            await self.reply(chat_id, {
                401: "ERP không nhận khóa của bạn (đã đổi khóa hoặc tài khoản đã tắt). Báo quản trị viên.",
                403: "Tài khoản ERP của bạn không có quyền dùng Flow hoặc trợ lý này.",
            }.get(exc.status, f"ERP báo lỗi (HTTP {exc.status}). Thử lại, hoặc gửi /moi."))
        except Exception as exc:
            log.error("Lỗi khi hỏi Flow: %s", type(exc).__name__)
            state.session = None
            await self.reply(chat_id, "Không gọi được ERP. Thử lại sau.")
        finally:
            state.busy = False

    async def _choose_agent(self, uid: str, chat_id, state: UserState, argument: str) -> None:
        agents = await self.available_agents(uid)
        if not agents:
            await self.reply(chat_id, "Tài khoản ERP của bạn chưa có trợ lý chỉ đọc nào.")
            return
        if argument.isdigit() and 1 <= int(argument) <= len(agents):
            state.agent, state.session = agents[int(argument) - 1], None
            await self.reply(chat_id, f"Đã chọn: {state.agent}")
            return
        current = state.agent if state.agent in agents else agents[0]
        lines = [f"{i}. {name}{'  ← đang dùng' if name == current else ''}" for i, name in enumerate(agents, 1)]
        await self.reply(chat_id, "Trợ lý bạn dùng được:\n" + "\n".join(lines) + "\n\nĐổi bằng: /troly 2")

    async def _ask(self, uid: str, chat_id, state: UserState, text: str) -> None:
        now = time.monotonic()
        state.asked = [t for t in state.asked if now - t < 3600]
        if len(state.asked) >= self.config.hourly_message_limit:
            await self.reply(chat_id, "Bạn đã hỏi quá nhiều trong một giờ. Thử lại sau.")
            return
        state.asked.append(now)

        # Flow fixes the date when a chat is opened, so a new day needs a new chat
        if state.session and (state.day != self.today() or now - state.last_used > IDLE_NEW_CHAT_SECONDS):
            state.session = None
        first = state.session is None
        if first:
            agents = await self.available_agents(uid)
            if not agents:
                await self.reply(chat_id, "Tài khoản ERP của bạn chưa có trợ lý chỉ đọc nào.")
                return
            state.agent = state.agent if state.agent in agents else agents[0]
            created = await self._flow(uid, "create_session", {"agent": state.agent, "approval_mode": "Ask", "title": "Telegram"})
            if created.get("approval_mode") != "Ask":
                log.error("Flow không mở phiên ở chế độ Ask: dừng")
                await self.reply(chat_id, "Không mở được cuộc chat ở chế độ an toàn nên em dừng. Báo quản trị viên.")
                return
            state.session, state.day = created["name"], self.today()
        state.last_used = now

        await self._telegram("sendChatAction", {"chat_id": chat_id, "action": "typing"})
        session = state.session
        before = (await self._flow(uid, "entries", params={"session": session, "since": 0}))["latest_seq"]
        started = await self._flow(uid, "run", {"session": session, "message": HINT + text if first else text})
        status = await self._wait(uid, chat_id, session, started["run"])
        log.info("Flow: người dùng %s, trợ lý %s, kết quả %s", uid, state.agent, status)

        if status == "Completed":
            rows = (await self._flow(uid, "entries", params={"session": session, "since": before}))["entries"]
            answer = clean_reply(final_text(rows))
            await self.reply(chat_id, answer or "Trợ lý không trả lời gì. Thử hỏi lại.")
            return
        state.session = None
        if status == "Paused":
            await self._flow(uid, "cancel_pending", {"session": session})
            await self.reply(chat_id, "Trợ lý muốn làm một thao tác cần duyệt. Bot Telegram chỉ đọc nên đã hủy, không có gì thay đổi. Nếu cần làm, mở Flow trong ERP.")
        elif status == "Timeout":
            await self._flow(uid, "abort", {"session": session})
            await self.reply(chat_id, "Trợ lý trả lời quá lâu nên em đã dừng. Thử câu hỏi ngắn hơn.")
        else:
            await self.reply(chat_id, "Flow không trả lời được câu này. Thử lại, hoặc xem trong ERP.")

    async def _wait(self, uid: str, chat_id, session: str, run: str) -> str:
        deadline = time.monotonic() + self.run_timeout
        ticks = 0
        while time.monotonic() < deadline:
            # POST, so ERPNext keeps what it syncs from the Flow server
            payload = await self._flow(uid, "session", {"session": session})
            status = next((r["status"] for r in payload.get("runs", []) if r["name"] == run), "Running")
            if status != "Running":
                return status
            await asyncio.sleep(self.poll_seconds)
            ticks += 1
            if ticks % 3 == 0:
                await self._telegram("sendChatAction", {"chat_id": chat_id, "action": "typing"})
        return "Timeout"

    async def run_forever(self) -> None:
        # drop what piled up while the bridge was off: old questions are not answered late
        offset = 0
        backlog = await self._telegram("getUpdates", {"offset": -1, "timeout": 0})
        if backlog and backlog.get("result"):
            offset = backlog["result"][-1]["update_id"] + 1
        while True:
            data = await self._telegram("getUpdates", {"offset": offset, "timeout": 30, "allowed_updates": ["message"]}, timeout=40.0)
            if data is None:
                await asyncio.sleep(10)
                continue
            for update in data.get("result", []):
                offset = update["update_id"] + 1
                task = asyncio.create_task(self.handle_update(update))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

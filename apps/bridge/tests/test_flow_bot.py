"""Flow questions over Telegram, with Telegram and ERPNext both faked."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx

from config import READ_ONLY_AGENTS, BridgeConfig, _flow_users
from flow_bot import FlowTelegramBot, clean_reply, final_text, split_message
from state_store import BridgeStateStore

GUIDE = "Trợ lý hướng dẫn"


class World:
    def __init__(self, tmp_path: Path, status: str = "Completed", mode: str = "Ask", erp_status: int = 200, **kw) -> None:
        self.status, self.mode, self.erp_status = status, mode, erp_status
        self.sent: list[str] = []
        self.calls: list[tuple[str, dict, str]] = []  # (method, data, authorization)
        self.agents = [GUIDE, "Sales Copilot", "frappe/Flow", "Chief of Staff Agent"]
        self.answer = "**Có 2** khách tiềm năng. Gọi 0909 123 456, mail a@b.vn. Từ 2026-10-01 2026-12-01."
        config = BridgeConfig(
            openai_base_url="http://llm", openai_api_key="k", openai_model="m", erpnext_url="http://erp",
            erpnext_api_key="bot", erpnext_api_secret="bot", chatwoot_url="http://cw", chatwoot_api_token="t",
            chatwoot_account_id=3, db_path=tmp_path / "f.db", internal_bot_token="TOKEN",
            flow_users=(("111", "KEY111", "SEC111"),), **kw,
        )
        self.bot = FlowTelegramBot(config, BridgeStateStore(config.db_path), transport=httpx.MockTransport(self.handle), poll_seconds=0, run_timeout=0.05)

    def handle(self, request: httpx.Request) -> httpx.Response:
        data = json.loads(request.content) if request.content else {}
        if request.url.host == "api.telegram.org":
            if request.url.path.endswith("sendMessage"):
                self.sent.append(data["text"])
            return httpx.Response(200, json={"ok": True, "result": []})
        method = request.url.path.rsplit(".", 1)[-1]
        self.calls.append((method, data, request.headers.get("authorization", "")))
        if self.erp_status != 200:
            return httpx.Response(self.erp_status, json={})
        message = {
            "boot": {"agents": [{"name": n} for n in self.agents]},
            "create_session": {"name": "S1", "approval_mode": self.mode},
            "run": {"run": "R1", "status": "started"},
            "session": {"runs": [{"name": "R1", "status": self.status}]},
            "entries": {"latest_seq": 7, "entries": [
                {"type": "assistant_message", "content": [{"type": "tool_call", "name": "read"}]},
                {"type": "assistant_message", "content": [{"type": "text", "text": self.answer}]},
                {"type": "run_ended"},
            ]},
            "cancel_pending": {"status": "cancelled"},
            "abort": {"status": "aborted"},
        }[method]
        return httpx.Response(200, json={"message": message})

    def say(self, text: str, user: int = 111, chat_type: str = "private") -> None:
        update = {"update_id": 1, "message": {"text": text, "chat": {"id": user, "type": chat_type}, "from": {"id": user}}}
        asyncio.run(self.bot.handle_update(update))

    def methods(self) -> list[str]:
        return [c[0] for c in self.calls]


def test_question_runs_as_that_person_in_ask_mode(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.say("Có bao nhiêu khách tiềm năng?")
    create = next(c for c in w.calls if c[0] == "create_session")
    assert create[1] == {"agent": GUIDE, "approval_mode": "Ask", "title": "Telegram"}
    assert {c[2] for c in w.calls} == {"token KEY111:SEC111"}  # never the service account
    assert w.sent == ["Có 2 khách tiềm năng. Gọi [số ẩn], mail [email ẩn]. Từ 2026-10-01 2026-12-01."]
    w.say("Còn tuần này?")
    assert w.methods().count("create_session") == 1  # same chat continues


def test_stranger_gets_only_their_id_once_and_groups_cannot_ask(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.say("doanh thu?", user=999)
    w.say("doanh thu?", user=999)
    w.say("doanh thu?", user=111, chat_type="group")
    assert len(w.sent) == 1 and "999" in w.sent[0] and w.calls == []


def test_paused_run_is_cancelled_and_never_approved(tmp_path: Path) -> None:
    w = World(tmp_path, status="Paused")
    w.say("Xóa hết khách tiềm năng đi")
    assert "cancel_pending" in w.methods() and "resume" not in w.methods()
    assert "đã hủy" in w.sent[-1] and w.bot.states["111"].session is None


def test_session_not_in_ask_mode_is_never_run(tmp_path: Path) -> None:
    w = World(tmp_path, mode="Auto-approve")
    w.say("xin chào")
    assert "run" not in w.methods()


def test_slow_run_is_aborted(tmp_path: Path) -> None:
    w = World(tmp_path, status="Running")
    w.say("phân tích")
    assert "abort" in w.methods() and "quá lâu" in w.sent[-1]


def test_agents_with_write_tools_cannot_be_chosen(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.say("/troly")
    assert GUIDE in w.sent[-1] and "Sales Copilot" not in w.sent[-1] and "frappe/Flow" not in w.sent[-1]
    w.say("/troly 2")
    w.say("hỏi")
    assert next(c for c in w.calls if c[0] == "create_session")[1]["agent"] == "Chief of Staff Agent"
    assert "Sales Copilot" not in READ_ONLY_AGENTS and "frappe/Flow" not in READ_ONLY_AGENTS


def test_disabled_erp_user_gets_no_answer_from_flow(tmp_path: Path) -> None:
    w = World(tmp_path, erp_status=401)
    w.say("hỏi")
    assert "ERP không nhận khóa" in w.sent[-1]


def test_hourly_limit_and_new_day_opens_new_chat(tmp_path: Path) -> None:
    w = World(tmp_path, hourly_message_limit=2)
    w.say("một")
    w.bot.states["111"].day = "2000-01-01"
    w.say("hai")
    assert w.methods().count("create_session") == 2
    w.say("ba")
    assert "quá nhiều" in w.sent[-1] and w.methods().count("run") == 2


def test_settings_and_text_helpers(tmp_path: Path) -> None:
    assert _flow_users("111:k:s, abc:k:s, 222:onlykey, 333:k2:s2") == (("111", "k", "s"), ("333", "k2", "s2"))
    assert "SEC111" not in repr(World(tmp_path).bot.config)
    assert clean_reply("## Doanh thu 150000000, ngày 01-12-2026") == "Doanh thu 150000000, ngày 01-12-2026"
    assert clean_reply("SĐT +855 12 345 678") == "SĐT [số ẩn]"
    assert [len(p) <= 3900 for p in split_message("a\n" * 5000)] == [True, True, True]
    assert final_text([{"type": "user_message", "content": "x"}]) == ""

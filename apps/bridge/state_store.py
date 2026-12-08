"""SQLite WAL state store for webhook idempotency, links, and AI decision logs."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


class BridgeStateStore:
    """Persist processed webhook keys, Chatwoot<->ERPNext mappings, and AI audits."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_schema(self) -> None:
        with closing(self._connect()) as conn, conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS processed_events (
                    idempotency_key TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS waiting_for_staff (
                    chatwoot_conversation_id TEXT PRIMARY KEY,
                    since TEXT NOT NULL,
                    alerted INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS chat_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chatwoot_conversation_id TEXT NOT NULL,
                    message_id TEXT UNIQUE,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS conversation_links (
                    chatwoot_conversation_id TEXT PRIMARY KEY,
                    chatwoot_contact_id TEXT,
                    channel TEXT,
                    erpnext_lead_id TEXT,
                    phone TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ai_decisions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chatwoot_conversation_id TEXT NOT NULL,
                    message_text TEXT NOT NULL,
                    intent TEXT NOT NULL,
                    is_spam BOOLEAN NOT NULL,
                    needs_human BOOLEAN NOT NULL,
                    requested_discount_pct REAL,
                    confidence REAL,
                    extracted_json TEXT NOT NULL,
                    action_taken TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS voice_sessions (
                    token TEXT PRIMARY KEY,
                    phone TEXT NOT NULL,
                    customer_name TEXT,
                    company_name TEXT,
                    product_interest TEXT,
                    language TEXT NOT NULL DEFAULT 'vi',
                    consent INTEGER NOT NULL DEFAULT 1,
                    erpnext_lead_id TEXT,
                    chatwoot_source_id TEXT,
                    chatwoot_conversation_id TEXT,
                    telegram_conversation_id TEXT,
                    turn_count INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                );
                """
            )

    def mark_event_if_new(self, idempotency_key: str, source: str = "chatwoot") -> bool:
        """Return True if key is newly recorded; False if duplicate."""
        with closing(self._connect()) as conn, conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO processed_events (idempotency_key, source, created_at)
                VALUES (?, ?, ?)
                """,
                (idempotency_key, source, _utc_now()),
            )
            return cur.rowcount == 1

    def add_message(
        self, conversation_id: str, message_id: str | None, role: str, content: str
    ) -> None:
        """Remember one turn. A message id seen before is kept only once."""
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO chat_messages
                    (chatwoot_conversation_id, message_id, role, content, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (str(conversation_id), message_id, role, content, _utc_now()),
            )

    @staticmethod
    def _hours_ago(hours: float) -> str:
        return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S UTC")

    def has_event(self, idempotency_key: str) -> bool:
        with closing(self._connect()) as conn:
            return conn.execute("SELECT 1 FROM processed_events WHERE idempotency_key = ?", (idempotency_key,)).fetchone() is not None

    def start_waiting(self, conversation_id: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT OR IGNORE INTO waiting_for_staff (chatwoot_conversation_id, since) VALUES (?, ?)",
                (str(conversation_id), _utc_now()),
            )

    def is_waiting(self, conversation_id: str) -> bool:
        """The AI handed this chat to staff and nobody has answered yet."""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT 1 FROM waiting_for_staff WHERE chatwoot_conversation_id = ?", (str(conversation_id),)
            ).fetchone()
        return row is not None

    def stop_waiting(self, conversation_id: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM waiting_for_staff WHERE chatwoot_conversation_id = ?", (str(conversation_id),))

    def overdue_waiting(self, minutes: int) -> list[str]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT chatwoot_conversation_id FROM waiting_for_staff WHERE alerted = 0 AND since <= ? ORDER BY since",
                (self._hours_ago(minutes / 60),),
            ).fetchall()
        return [r[0] for r in rows]

    def mark_waiting_alerted(self, conversation_id: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("UPDATE waiting_for_staff SET alerted = 1 WHERE chatwoot_conversation_id = ?", (str(conversation_id),))

    def count_waiting(self) -> int:
        with closing(self._connect()) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM waiting_for_staff").fetchone()[0])

    def stats_since(self, hours: int) -> dict[str, int]:
        since = self._hours_ago(hours)
        base = "SELECT COUNT(DISTINCT chatwoot_conversation_id) FROM ai_decisions WHERE created_at >= ?"
        with closing(self._connect()) as conn:
            def count(extra: str) -> int:
                return int(conn.execute(base + extra, (since,)).fetchone()[0])

            return {
                "conversations": count(""),
                "handoffs": count(" AND needs_human = 1"),
                "hot": count(" AND extracted_json LIKE '%khach-nong%'"),
            }

    def customer_messages_last_hour(self, conversation_id: str) -> int:
        since = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S UTC")
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM chat_messages WHERE chatwoot_conversation_id = ? AND role = 'user' AND created_at >= ?",
                (str(conversation_id), since),
            ).fetchone()
        return int(row[0])

    def history(
        self, conversation_id: str, limit: int, exclude_id: str | None = None
    ) -> list[dict[str, str]]:
        """Earlier turns, oldest first.

        With exclude_id, that customer message and any customer message that arrived
        after it are left out; replies are kept even if they were sent in between.
        """
        query = "SELECT role, content FROM chat_messages WHERE chatwoot_conversation_id = ?"
        args: list[Any] = [str(conversation_id)]
        if exclude_id:
            query += (
                " AND NOT (role = 'user' AND id >= COALESCE("
                "(SELECT id FROM chat_messages WHERE message_id = ?), 9223372036854775807))"
            )
            args.append(exclude_id)
        query += " ORDER BY id DESC LIMIT ?"
        args.append(max(limit, 0))
        with closing(self._connect()) as conn:
            rows = conn.execute(query, args).fetchall()
        return [dict(r) for r in reversed(rows)]

    def get_link(self, conversation_id: str) -> dict[str, Any] | None:
        """Fetch existing ERPNext mapping for a Chatwoot conversation."""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM conversation_links WHERE chatwoot_conversation_id = ?",
                (str(conversation_id),),
            ).fetchone()
            return dict(row) if row else None

    def upsert_link(
        self,
        conversation_id: str,
        *,
        contact_id: str | None = None,
        channel: str | None = None,
        erpnext_lead_id: str | None = None,
        phone: str | None = None,
    ) -> None:
        """Create or update Chatwoot <-> ERPNext mapping."""
        existing = self.get_link(conversation_id) or {}
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO conversation_links (
                    chatwoot_conversation_id, chatwoot_contact_id, channel,
                    erpnext_lead_id, phone, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(chatwoot_conversation_id) DO UPDATE SET
                    chatwoot_contact_id = COALESCE(excluded.chatwoot_contact_id, conversation_links.chatwoot_contact_id),
                    channel = COALESCE(excluded.channel, conversation_links.channel),
                    erpnext_lead_id = COALESCE(excluded.erpnext_lead_id, conversation_links.erpnext_lead_id),
                    phone = COALESCE(excluded.phone, conversation_links.phone),
                    updated_at = excluded.updated_at
                """,
                (
                    str(conversation_id),
                    contact_id or existing.get("chatwoot_contact_id"),
                    channel or existing.get("channel"),
                    erpnext_lead_id or existing.get("erpnext_lead_id"),
                    phone or existing.get("phone"),
                    _utc_now(),
                ),
            )

    def log_decision(
        self,
        *,
        conversation_id: str,
        message_text: str,
        intent: str,
        is_spam: bool,
        needs_human: bool,
        requested_discount_pct: float | None,
        confidence: float | None,
        extracted: dict[str, Any],
        action_taken: str,
    ) -> None:
        """Record an auditable AI decision entry."""
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO ai_decisions (
                    chatwoot_conversation_id, message_text, intent, is_spam,
                    needs_human, requested_discount_pct, confidence,
                    extracted_json, action_taken, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(conversation_id),
                    message_text,
                    intent,
                    int(is_spam),
                    int(needs_human),
                    requested_discount_pct,
                    confidence,
                    json.dumps(extracted, ensure_ascii=False),
                    action_taken,
                    _utc_now(),
                ),
            )

    def list_decisions(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return recent AI decisions for inspection and tests."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM ai_decisions ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def create_voice_session(
        self,
        *,
        token: str,
        phone: str,
        customer_name: str | None = None,
        company_name: str | None = None,
        product_interest: str | None = None,
        language: str = "vi",
        consent: bool = True,
        erpnext_lead_id: str | None = None,
        chatwoot_source_id: str | None = None,
        chatwoot_conversation_id: str | None = None,
        ttl_hours: int = 24,
    ) -> dict[str, Any]:
        """Store a web voice / Telegram deep-link session with expiration."""
        now = datetime.now(timezone.utc)
        created_at = now.strftime("%Y-%m-%d %H:%M:%S UTC")
        expires_at = (now + timedelta(hours=ttl_hours)).strftime("%Y-%m-%d %H:%M:%S UTC")
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO voice_sessions (
                    token, phone, customer_name, company_name, product_interest,
                    language, consent, erpnext_lead_id, chatwoot_source_id,
                    chatwoot_conversation_id, turn_count, status, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'active', ?, ?)
                """,
                (
                    token,
                    phone,
                    customer_name,
                    company_name,
                    product_interest,
                    language,
                    int(consent),
                    erpnext_lead_id,
                    chatwoot_source_id,
                    chatwoot_conversation_id,
                    created_at,
                    expires_at,
                ),
            )
        return self.get_voice_session(token)  # type: ignore[return-value]

    def get_voice_session(self, token: str) -> dict[str, Any] | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM voice_sessions WHERE token = ?",
                (token,),
            ).fetchone()
            return dict(row) if row else None

    def is_voice_session_expired(self, session: dict[str, Any]) -> bool:
        expires_at = session.get("expires_at") or ""
        return bool(expires_at and _utc_now() > expires_at)

    def update_voice_session(self, token: str, **fields: Any) -> None:
        allowed = {
            "erpnext_lead_id",
            "chatwoot_source_id",
            "chatwoot_conversation_id",
            "telegram_conversation_id",
            "status",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        with closing(self._connect()) as conn, conn:
            conn.execute(
                f"UPDATE voice_sessions SET {set_clause} WHERE token = ?",
                [*updates.values(), token],
            )

    def increment_voice_turn(self, token: str) -> int:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE voice_sessions SET turn_count = turn_count + 1 WHERE token = ?",
                (token,),
            )
            row = conn.execute(
                "SELECT turn_count FROM voice_sessions WHERE token = ?",
                (token,),
            ).fetchone()
            return int(row[0]) if row else 0

    def end_voice_session(self, token: str) -> int:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE voice_sessions SET status = 'ended' WHERE token = ?",
                (token,),
            )
            row = conn.execute(
                "SELECT turn_count FROM voice_sessions WHERE token = ?",
                (token,),
            ).fetchone()
            return int(row[0]) if row else 0

    def claim_voice_session_for_telegram(self, token: str, telegram_conversation_id: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE voice_sessions SET telegram_conversation_id = ? WHERE token = ?",
                (str(telegram_conversation_id), token),
            )

"""Runtime configuration for the Chatwoot <-> ERPNext FastAPI Bridge."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path

from dotenv import load_dotenv

BRIDGE_ROOT = Path(__file__).resolve().parent
COMPANY_DIR = BRIDGE_ROOT.parent.parent / "companies" / "mau"
DEFAULT_KNOWLEDGE_DIR = COMPANY_DIR / "tai_lieu_AI"
DEFAULT_PRODUCT_LABELS = COMPANY_DIR / "nhan_san_pham.txt"


def _read_one(path: Path, name: str) -> str:
    """Read a single value from another module's .env, without loading its other settings."""
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() == name:
                return value.strip().strip('"').strip("'")
    return ""


# Flow agents that only read. Agents holding create/update/delete tools are left out on purpose.
READ_ONLY_AGENTS = (
    "Trợ lý hướng dẫn",
    "Chief of Staff Agent",
    "Sales Manager Analyst",
    "Finance & AR Assistant",
    "Ops & Inventory Helper",
)


def _flow_users(value: str) -> tuple[tuple[str, str, str], ...]:
    """"<telegram id>:<ERP api key>:<ERP api secret>", comma separated. Incomplete entries are ignored."""
    users = []
    for item in value.split(","):
        parts = [x.strip() for x in item.split(":")]
        if len(parts) == 3 and parts[0].isdigit() and parts[1] and parts[2]:
            users.append((parts[0], parts[1], parts[2]))
    return tuple(users)


def _flag(name: str, default: str) -> bool:
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class BridgeConfig:
    """Settings loaded from bridge/.env and process environment."""

    openai_base_url: str
    openai_api_key: str
    openai_model: str
    erpnext_url: str
    erpnext_api_key: str
    erpnext_api_secret: str
    chatwoot_url: str
    chatwoot_api_token: str
    chatwoot_account_id: int
    db_path: Path
    # Secret Chatwoot uses to sign bot webhooks. Without it every webhook is refused.
    chatwoot_webhook_secret: str = ""
    knowledge_dir: Path = DEFAULT_KNOWLEDGE_DIR
    # Tên công ty, lĩnh vực và nhãn sản phẩm: lấy từ cấu hình của từng công ty, không ghi trong code
    brand_name: str = "Penta Business"
    business_topic_vi: str = "sản phẩm và dịch vụ của công ty"
    business_topic_en: str = "our products and services"
    product_labels_file: Path = DEFAULT_PRODUCT_LABELS
    history_limit: int = 12
    # AI calls allowed per conversation per hour, so a stranger cannot run up the bill
    hourly_message_limit: int = 25
    # Internal staff bot (one-way notifications). Idle until a token and chat ids are set.
    internal_bot_token: str = ""
    internal_chat_ids: tuple[str, ...] = ()
    public_erp_url: str = "http://localhost:8080"
    public_chatwoot_url: str = "http://localhost:3000"
    wait_alert_minutes: int = 15
    daily_report_hour: int = 8
    internal_utc_offset: int = 7
    # Staff who may ask Flow from Telegram, each with their own ERP key. Never printed.
    flow_users: tuple[tuple[str, str, str], ...] = field(default=(), repr=False)
    flow_agents: tuple[str, ...] = READ_ONLY_AGENTS
    sync_erpnext_lead: bool = True
    # /chat/test has no login and spends AI credit, so it only exists when switched on
    enable_chat_test: bool = False
    # ERPNext holds several companies; leads from this bot must go to this one
    erpnext_company: str = ""
    # Intent analysis (Google Decisions API). The key is read from CRM/.env when not set here.
    intent_labels: bool = False
    gemini_api_key: str = ""
    gemini_model: str = "gemini-decision-1"
    intent_min_confidence: float = 0.6
    # Web Voice + Telegram Bot deep-link MVP
    telegram_bot_username: str = ""
    voice_inbox_identifier: str = ""
    voice_stt_model: str = "gemini-2.5-flash"
    voice_tts_model: str = "gemini-3.8-flash-lite-tts"
    voice_max_turns: int = 20
    default_phone_country_code: str = "84"

    @classmethod
    def load(cls, env_path: Path | None = None) -> "BridgeConfig":
        """Load configuration from .env without overriding explicit environment vars."""
        target = env_path or (BRIDGE_ROOT / ".env")
        if target.is_file():
            load_dotenv(target, override=False)

        def text(name: str, default: str = "") -> str:
            return os.environ.get(name, default).strip()

        def path(name: str, default: str) -> Path:
            value = Path(text(name) or default)
            return value if value.is_absolute() else BRIDGE_ROOT / value

        return cls(
            openai_base_url=text("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
            openai_api_key=text("OPENAI_API_KEY"),
            openai_model=text("OPENAI_MODEL", "gpt-6-luna"),
            erpnext_url=text("ERPNEXT_URL", "http://localhost:8080").rstrip("/"),
            erpnext_api_key=text("ERPNEXT_API_KEY"),
            erpnext_api_secret=text("ERPNEXT_API_SECRET"),
            chatwoot_url=text("CHATWOOT_URL", "http://localhost:3000").rstrip("/"),
            chatwoot_api_token=text("CHATWOOT_API_TOKEN"),
            chatwoot_account_id=int(text("CHATWOOT_ACCOUNT_ID", "1") or 1),
            db_path=path("BRIDGE_DB_PATH", "bridge_events.db"),
            chatwoot_webhook_secret=text("CHATWOOT_WEBHOOK_SECRET"),
            knowledge_dir=path("KNOWLEDGE_DIR", str(DEFAULT_KNOWLEDGE_DIR)),
            brand_name=text("BRAND_NAME", "Penta Business") or "Penta Business",
            business_topic_vi=text("BUSINESS_TOPIC_VI", "sản phẩm và dịch vụ của công ty") or "sản phẩm và dịch vụ của công ty",
            business_topic_en=text("BUSINESS_TOPIC_EN", "our products and services") or "our products and services",
            product_labels_file=path("PRODUCT_LABELS_FILE", str(DEFAULT_PRODUCT_LABELS)),
            history_limit=int(text("HISTORY_LIMIT", "12") or 12),
            hourly_message_limit=int(text("HOURLY_MESSAGE_LIMIT", "25") or 25),
            internal_bot_token=text("INTERNAL_TELEGRAM_BOT_TOKEN"),
            internal_chat_ids=tuple(x.strip() for x in text("INTERNAL_TELEGRAM_CHAT_IDS").split(",") if x.strip()),
            public_erp_url=text("PUBLIC_ERP_URL", "http://localhost:8080").rstrip("/"),
            public_chatwoot_url=text("PUBLIC_CHATWOOT_URL", "http://localhost:3000").rstrip("/"),
            wait_alert_minutes=int(text("WAIT_ALERT_MINUTES", "15") or 15),
            daily_report_hour=int(text("DAILY_REPORT_HOUR", "8") or 8),
            internal_utc_offset=int(text("INTERNAL_UTC_OFFSET", "7") or 7),
            flow_users=_flow_users(text("FLOW_TELEGRAM_USERS")),
            flow_agents=tuple(x.strip() for x in text("FLOW_TELEGRAM_AGENTS").split(",") if x.strip()) or READ_ONLY_AGENTS,
            sync_erpnext_lead=_flag("SYNC_ERPNEXT_LEAD", "true"),
            enable_chat_test=_flag("ENABLE_CHAT_TEST", "false"),
            erpnext_company=text("ERPNEXT_COMPANY"),
            intent_labels=_flag("INTENT_LABELS", "true"),
            gemini_api_key=text("GEMINI_API_KEY") or _read_one(BRIDGE_ROOT.parent / "CRM" / ".env", "GEMINI_API_KEY"),
            gemini_model=text("GEMINI_MODEL", "gemini-decision-1"),
            intent_min_confidence=float(text("INTENT_MIN_CONFIDENCE", "0.6") or 0.6),
            telegram_bot_username=text("TELEGRAM_BOT_USERNAME").lstrip("@"),
            voice_inbox_identifier=text("CHATWOOT_VOICE_INBOX_IDENTIFIER"),
            voice_stt_model=text("GEMINI_STT_MODEL", "gemini-2.5-flash"),
            voice_tts_model=text("GEMINI_TTS_MODEL", "gemini-3.8-flash-lite-tts"),
            voice_max_turns=int(text("VOICE_MAX_TURNS", "20") or 20),
            default_phone_country_code=text("DEFAULT_PHONE_COUNTRY_CODE", "84") or "84",
        )

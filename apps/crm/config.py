"""Configuration for the CRM audio decision pipeline."""

from dataclasses import dataclass
import os
from pathlib import Path

CRM_ROOT = Path(__file__).resolve().parent
AUDIO_DIR = CRM_ROOT / "audio"
SAMPLES_DIR = CRM_ROOT / "samples"
CUSTOMERS_DB_PATH = CRM_ROOT / "customers.db"

REPLY_ORDER_RECEIVED = "em đã nhận được thông tin của anh rồi ạ"
REPLY_NO_INFO = "em chưa nhận thông tin và em có thể giúp gì cho anh"

AUDIO_ORDER_RECEIVED = AUDIO_DIR / "01_da_nhan_thong_tin.mp3"
AUDIO_NO_INFO = AUDIO_DIR / "02_chua_nhan_thong_tin.mp3"

SAMPLE_WITH_ORDER = SAMPLES_DIR / "sample_co_dat_hang.mp3"
SAMPLE_WITHOUT_ORDER = SAMPLES_DIR / "sample_khong_dat_hang.mp3"


def _load_dotenv_file(env_path: Path) -> None:
    """Load key=value pairs from .env into os.environ without overriding set vars."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


@dataclass(frozen=True)
class CRMConfig:
    """Runtime settings loaded from CRM/.env and process environment."""

    api_key: str
    model: str
    api_version: str
    tts_voice: str
    order_threshold: float
    extractor_model: str = "gemini-3.1-flash-lite"

    @classmethod
    def load(cls, env_file: Path | None = None) -> "CRMConfig":
        """Load CRMConfig from the given or default .env file."""
        _load_dotenv_file(env_file or (CRM_ROOT / ".env"))
        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise ValueError("Missing GEMINI_API_KEY in CRM/.env or environment.")
        return cls(
            api_key=api_key,
            model=os.environ.get("GEMINI_MODEL", "gemini-decision-1").strip(),
            api_version=os.environ.get("GEMINI_API_VERSION", "v1beta").strip(),
            tts_voice=os.environ.get(
                "EDGE_TTS_VOICE", "fr-FR-VivienneMultilingualNeural"
            ).strip(),
            order_threshold=float(os.environ.get("ORDER_CONFIDENCE_THRESHOLD", "0.5")),
            extractor_model=os.environ.get(
                "GEMINI_EXTRACTOR_MODEL", "gemini-3.1-flash-lite"
            ).strip(),
        )

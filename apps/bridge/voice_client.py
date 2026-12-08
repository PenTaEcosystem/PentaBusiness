"""Gemini Voice client: STT (gemini-2.5-flash) and TTS (gemini-3.8-flash-lite-tts)."""

from __future__ import annotations

import base64
import io
import logging
import re
import wave
from typing import Any

import httpx

from config import BridgeConfig

log = logging.getLogger("bridge.voice")
# Keep API keys in headers, never in URLs or logs.
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"
RATE_PATTERN = re.compile(r"rate=(\d+)", re.I)

VOICE_PREBUILT_BY_LANG = {
    "vi": "Kore",
    "en": "Kore",
}


def _pcm_to_wav(pcm_bytes: bytes, sample_rate: int = 24000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


class VoiceClient:
    """Async wrapper for Gemini speech-to-text and text-to-speech."""

    def __init__(
        self,
        config: BridgeConfig,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = config
        self.transport = transport

    @property
    def is_configured(self) -> bool:
        return bool(self.config.gemini_api_key)

    async def transcribe(self, audio_bytes: bytes, mime_type: str = "audio/webm") -> str:
        """Transcribe customer speech verbatim. Returns empty string on silence/noise."""
        if not self.is_configured or not audio_bytes:
            return ""
        url = f"{GEMINI_BASE_URL}/{self.config.voice_stt_model}:generateContent"
        payload: dict[str, Any] = {
            "contents": [
                {
                    "parts": [
                        {
                            "text": (
                                "Transcribe the customer's speech verbatim in its original language "
                                "(Vietnamese, English, or Khmer). Output ONLY the plain transcript text. "
                                "If there is only silence or noise with no intelligible speech, "
                                "output an empty string."
                            )
                        },
                        {
                            "inline_data": {
                                "mime_type": mime_type,
                                "data": base64.b64encode(audio_bytes).decode("ascii"),
                            }
                        },
                    ]
                }
            ]
        }
        async with httpx.AsyncClient(timeout=25.0, transport=self.transport) as client:
            r = await client.post(
                url,
                headers={"x-goog-api-key": self.config.gemini_api_key},
                json=payload,
            )
            r.raise_for_status()
            data = r.json()

        parts = (
            data.get("candidates", [{}])[0]
            .get("content", {})
            .get("parts", [])
        )
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
        if text in ('""', "''", "[silence]", "(silence)"):
            return ""
        return " ".join(text.split())

    async def synthesize(self, text: str, language: str = "vi") -> tuple[bytes, str] | None:
        """Synthesize `text` into playable audio bytes + MIME type, or None on failure."""
        clean = (text or "").strip()
        if not self.is_configured or not clean:
            return None

        voice_name = VOICE_PREBUILT_BY_LANG.get(language[:2].lower(), "Kore")
        url = f"{GEMINI_BASE_URL}/{self.config.voice_tts_model}:generateContent"
        payload: dict[str, Any] = {
            "contents": [{"parts": [{"text": clean}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {
                    "voiceConfig": {
                        "prebuiltVoiceConfig": {"voiceName": voice_name},
                    }
                },
            },
        }
        try:
            async with httpx.AsyncClient(timeout=25.0, transport=self.transport) as client:
                r = await client.post(
                    url,
                    headers={"x-goog-api-key": self.config.gemini_api_key},
                    json=payload,
                )
                r.raise_for_status()
                data = r.json()

            parts = (
                data.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [])
            )
            for part in parts:
                inline = part.get("inlineData") if isinstance(part, dict) else None
                if not inline or not inline.get("data"):
                    continue
                raw_bytes = base64.b64decode(inline["data"])
                mime = (inline.get("mimeType") or "audio/wav").strip()
                lower = mime.lower()
                if lower.startswith("audio/l16") or lower.startswith("audio/pcm"):
                    rate_match = RATE_PATTERN.search(mime)
                    rate = int(rate_match.group(1)) if rate_match else 24000
                    return _pcm_to_wav(raw_bytes, sample_rate=rate), "audio/wav"
                if lower.startswith("audio/wav") or lower.startswith("audio/x-wav"):
                    return raw_bytes, "audio/wav"
                if lower.startswith("audio/mp3") or lower.startswith("audio/mpeg"):
                    return raw_bytes, "audio/mpeg"
                return raw_bytes, mime
        except Exception as exc:
            log.warning("TTS synthesis unavailable (%s)", type(exc).__name__)
        return None

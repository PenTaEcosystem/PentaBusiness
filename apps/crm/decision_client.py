"""Client wrapper for Google Gemini Decisions API (gemini-decision-1)."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any
import urllib.error
import urllib.request

from config import CRMConfig

AUDIO_MIME_TYPES: dict[str, str] = {
    ".mp3": "audio/mp3",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
    ".m4a": "audio/m4a",
    ".aac": "audio/aac",
    ".opus": "audio/opus",
    ".webm": "audio/webm",
    ".aiff": "audio/aiff",
}


@dataclass(frozen=True)
class ProbeResult:
    """HTTP response summary from probing a Gemini API endpoint."""

    endpoint: str
    status_code: int
    ok: bool
    body: dict[str, Any]


@dataclass(frozen=True)
class DecisionAnswer:
    """Normalized answer for a single Decisions API question."""

    type: str
    confidence: float
    noul: float | None = None
    choice: str | None = None
    score: float | None = None
    probabilities: dict[str, float] | None = None
    legend: dict[str, str] | None = None


@dataclass(frozen=True)
class DecisionResponse:
    """Normalized Decisions API response including token usage."""

    answers: dict[str, DecisionAnswer]
    usage: dict[str, Any]
    transport: str


def infer_audio_mime_type(audio_path: Path) -> str:
    """Infer a Decisions-API-supported MIME type from an audio file extension."""
    mime = AUDIO_MIME_TYPES.get(audio_path.suffix.lower())
    if not mime:
        supported = ", ".join(sorted(AUDIO_MIME_TYPES))
        raise ValueError(
            f"Unsupported audio extension '{audio_path.suffix}'. Supported: {supported}"
        )
    return mime


def _normalize_sdk_answer(raw: Any) -> DecisionAnswer:
    """Convert either a dict or google-genai SDK answer object into DecisionAnswer."""
    if isinstance(raw, dict):
        return DecisionAnswer(
            type=raw["type"],
            confidence=float(raw["confidence"]),
            noul=raw.get("noul"),
            choice=raw.get("choice"),
            score=raw.get("score"),
            probabilities=raw.get("probabilities"),
            legend=raw.get("legend"),
        )
    return DecisionAnswer(
        type=getattr(raw, "type"),
        confidence=float(getattr(raw, "confidence")),
        noul=getattr(raw, "noul", None),
        choice=getattr(raw, "choice", None),
        score=getattr(raw, "score", None),
        probabilities=getattr(raw, "probabilities", None),
        legend=getattr(raw, "legend", None),
    )


class GeminiDecisionClient:
    """Thin client for gemini-decision-1 using google-genai >=3.2 or v1beta REST."""

    BASE_URL = "https://generativelanguage.googleapis.com"

    def __init__(self, config: CRMConfig, timeout_seconds: float = 30.0) -> None:
        self.config = config
        self.timeout_seconds = timeout_seconds

    def request_json(
        self,
        path: str,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
    ) -> ProbeResult:
        """Send an authenticated JSON request to the Gemini API and decode the reply."""
        url = f"{self.BASE_URL}/{self.config.api_version}/{path.lstrip('/')}"
        headers = {"x-goog-api-key": self.config.api_key}
        data: bytes | None = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode("utf-8")

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                raw = resp.read().decode("utf-8")
                return ProbeResult(
                    endpoint=url,
                    status_code=resp.status,
                    ok=True,
                    body=json.loads(raw) if raw else {},
                )
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = {"raw_error": raw}
            return ProbeResult(
                endpoint=url,
                status_code=exc.code,
                ok=False,
                body=parsed,
            )

    def get_model_metadata(self) -> ProbeResult:
        """Fetch metadata for the configured model via GET /v1beta/models/<model>."""
        return self.request_json(f"models/{self.config.model}", method="GET")

    def create_decision(
        self,
        input_data: str | list[dict[str, Any]],
        questions: dict[str, dict[str, Any]],
    ) -> DecisionResponse:
        """Evaluate typed questions on text or multimodal blocks with gemini-decision-1."""
        # Prefer official google-genai >= 3.2 SDK when present; fall back to v1beta REST
        # so older environments (e.g. google-genai 2.x) work with zero breakage.
        sdk_result = self._try_sdk_decisions(input_data, questions)
        if sdk_result is not None:
            return sdk_result

        payload = {
            "model": self.config.model,
            "input": input_data,
            "questions": questions,
        }
        res = self.request_json("decisions", method="POST", payload=payload)
        if not res.ok:
            raise RuntimeError(
                f"Decisions API failed ({res.status_code}): {json.dumps(res.body, ensure_ascii=False)}"
            )
        answers = {
            key: _normalize_sdk_answer(val)
            for key, val in res.body.get("answers", {}).items()
        }
        return DecisionResponse(
            answers=answers,
            usage=res.body.get("usage", {}),
            transport="rest_v1beta",
        )

    def create_audio_bytes_decision(
        self,
        audio_bytes: bytes,
        mime_type: str,
        questions: dict[str, dict[str, Any]],
    ) -> DecisionResponse:
        """Send raw audio bytes as inline base64 to gemini-decision-1."""
        if not audio_bytes:
            raise ValueError("Audio payload cannot be empty.")
        audio_b64 = base64.b64encode(audio_bytes).decode("ascii")
        input_blocks = [
            {
                "type": "audio",
                "data": audio_b64,
                "mime_type": mime_type,
            }
        ]
        return self.create_decision(input_blocks, questions)

    def create_audio_decision(
        self,
        audio_path: Path,
        questions: dict[str, dict[str, Any]],
        mime_type: str | None = None,
    ) -> DecisionResponse:
        """Send an audio file as inline base64 to gemini-decision-1."""
        resolved = Path(audio_path)
        if not resolved.is_file():
            raise FileNotFoundError(f"Audio file not found: {resolved}")
        audio_mime = mime_type or infer_audio_mime_type(resolved)
        return self.create_audio_bytes_decision(
            resolved.read_bytes(), audio_mime, questions
        )

    def _try_sdk_decisions(
        self,
        input_data: str | list[dict[str, Any]],
        questions: dict[str, dict[str, Any]],
    ) -> DecisionResponse | None:
        try:
            from google import genai
        except ImportError:
            return None

        client = genai.Client(
            api_key=self.config.api_key,
            http_options={"api_version": self.config.api_version},
        )
        decisions_resource = getattr(client, "decisions", None)
        if decisions_resource is None:
            return None

        result = decisions_resource.create(
            model=self.config.model,
            input=input_data,
            questions=questions,
        )
        answers = {
            key: _normalize_sdk_answer(val)
            for key, val in (getattr(result, "answers", None) or {}).items()
        }
        usage_obj = getattr(result, "usage", None)
        if hasattr(usage_obj, "model_dump"):
            usage = usage_obj.model_dump()
        elif isinstance(usage_obj, dict):
            usage = usage_obj
        else:
            usage = {}
        return DecisionResponse(
            answers=answers,
            usage=usage,
            transport="google_genai_sdk",
        )

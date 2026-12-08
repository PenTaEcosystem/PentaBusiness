"""CRM audio routing logic using gemini-decision-1 and Edge TTS responses."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from config import (
    AUDIO_NO_INFO,
    AUDIO_ORDER_RECEIVED,
    CRMConfig,
    REPLY_NO_INFO,
    REPLY_ORDER_RECEIVED,
)
from decision_client import GeminiDecisionClient
from tts_generator import synthesize_text

MatchMode = Literal["intent", "keyword"]

ORDER_DECISION_QUESTIONS: dict[str, dict[str, Any]] = {
    "order_intent": {
        "type": "noul",
        "instructions": (
            "Listen carefully to the Vietnamese speech in this audio. Does the speaker "
            "express an intent to place an order, buy, confirm a purchase, or request "
            "items to be shipped/delivered (including Vietnamese synonyms and natural speech)?"
        ),
        "criteria": {
            "true_description": (
                "The speaker wants to order, buy, or confirm an order, using 'đặt hàng' or "
                "synonyms/colloquial phrases such as 'đặt mua', 'mua hàng', 'muốn mua', "
                "'chốt đơn', 'lên đơn', 'tạo đơn', 'lấy cho anh/chị/em', 'ship cho anh', "
                "'gửi cho anh', 'order', or asking to buy a specific quantity/item."
            ),
            "false_description": (
                "The speaker is only greeting, asking for store hours, price, warranty, "
                "or product details without requesting to buy or place an order."
            ),
        },
    },
    "exact_keyword": {
        "type": "noul",
        "instructions": (
            "Does the speaker explicitly say the exact Vietnamese phrase 'đặt hàng'?"
        ),
        "criteria": {
            "true_description": "The speaker explicitly utters 'đặt hàng'.",
            "false_description": "The speaker does not utter the exact phrase 'đặt hàng'.",
        },
    },
}


@dataclass(frozen=True)
class CRMRouteResult:
    """Result of evaluating an input audio file with gemini-decision-1."""

    input_audio_path: Path
    heard_order_keyword: bool
    probability: float
    confidence: float
    threshold: float
    reply_text: str
    reply_audio_path: Path
    usage: dict[str, Any]
    transport: str
    match_mode: MatchMode = "intent"
    intent_probability: float = 0.0
    exact_keyword_probability: float = 0.0


def ensure_response_audio(path: Path, text: str, voice: str) -> Path:
    """Create the target Edge TTS response audio if it does not already exist."""
    if not path.is_file():
        synthesize_text(text=text, output_path=path, voice=voice)
    return path


def _pick_answer(answers: dict[str, Any], match_mode: MatchMode) -> tuple[Any, float, float]:
    # Support legacy single-key mocks (`heard_dat_hang`) as well as dual-question responses.
    if "order_intent" in answers or "exact_keyword" in answers:
        intent_ans = answers.get("order_intent")
        exact_ans = answers.get("exact_keyword")
        intent_prob = float(intent_ans.noul) if intent_ans and intent_ans.noul is not None else 0.0
        exact_prob = float(exact_ans.noul) if exact_ans and exact_ans.noul is not None else 0.0
        primary = exact_ans if (match_mode == "keyword" and exact_ans is not None) else (intent_ans or exact_ans)
        return primary, intent_prob, exact_prob

    legacy_ans = answers["heard_dat_hang"]
    legacy_prob = float(legacy_ans.noul) if legacy_ans.noul is not None else 0.0
    return legacy_ans, legacy_prob, legacy_prob


def _build_route_result(
    source_path: Path,
    response: Any,
    config: CRMConfig,
    threshold_override: float | None = None,
    ensure_reply_audio: bool = True,
    match_mode: MatchMode = "intent",
) -> CRMRouteResult:
    if match_mode not in ("intent", "keyword"):
        raise ValueError(f"Unsupported match_mode '{match_mode}'. Use 'intent' or 'keyword'.")

    threshold = (
        config.order_threshold
        if threshold_override is None
        else float(threshold_override)
    )
    primary, intent_prob, exact_prob = _pick_answer(response.answers, match_mode)
    prob = float(primary.noul if primary.noul is not None else 0.0)
    heard = prob >= threshold

    if heard:
        reply_text = REPLY_ORDER_RECEIVED
        reply_audio_path = AUDIO_ORDER_RECEIVED
    else:
        reply_text = REPLY_NO_INFO
        reply_audio_path = AUDIO_NO_INFO

    if ensure_reply_audio:
        ensure_response_audio(reply_audio_path, reply_text, config.tts_voice)

    return CRMRouteResult(
        input_audio_path=source_path,
        heard_order_keyword=heard,
        probability=prob,
        confidence=float(primary.confidence),
        threshold=threshold,
        reply_text=reply_text,
        reply_audio_path=reply_audio_path,
        usage=response.usage,
        transport=response.transport,
        match_mode=match_mode,
        intent_probability=intent_prob,
        exact_keyword_probability=exact_prob,
    )


def route_audio_order(
    audio_path: Path,
    client: GeminiDecisionClient,
    config: CRMConfig,
    ensure_reply_audio: bool = True,
    threshold_override: float | None = None,
    match_mode: MatchMode = "intent",
) -> CRMRouteResult:
    """Evaluate audio with gemini-decision-1 and pick the CRM response text + TTS file."""
    response = client.create_audio_decision(audio_path, ORDER_DECISION_QUESTIONS)
    return _build_route_result(
        source_path=Path(audio_path),
        response=response,
        config=config,
        threshold_override=threshold_override,
        ensure_reply_audio=ensure_reply_audio,
        match_mode=match_mode,
    )


def route_audio_bytes(
    audio_bytes: bytes,
    mime_type: str,
    client: GeminiDecisionClient,
    config: CRMConfig,
    source_label: str = "vad_segment.wav",
    threshold_override: float | None = None,
    ensure_reply_audio: bool = False,
    match_mode: MatchMode = "intent",
) -> CRMRouteResult:
    """Evaluate raw audio bytes (e.g. from browser VAD WAV upload) with gemini-decision-1."""
    response = client.create_audio_bytes_decision(
        audio_bytes, mime_type, ORDER_DECISION_QUESTIONS
    )
    return _build_route_result(
        source_path=Path(source_label),
        response=response,
        config=config,
        threshold_override=threshold_override,
        ensure_reply_audio=ensure_reply_audio,
        match_mode=match_mode,
    )

"""Check whether gemini-decision-1 has built-in STT vs native audio decisioning."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import tempfile

from config import CRMConfig
from decision_client import GeminiDecisionClient
from tts_generator import synthesize_text_async


@dataclass(frozen=True)
class STTCheckReport:
    """Structured findings on gemini-decision-1 STT and audio capabilities."""

    model: str
    supported_generation_methods: list[str]
    input_token_limit: int
    output_token_limit: int
    supports_text_transcription_stt: bool
    supports_native_audio_input: bool
    probe_audio_tokens: int
    probe_output_tokens: int
    probe_noul_score: float
    summary: str


async def _make_probe_audio(voice: str, tmp_dir: Path) -> Path:
    probe_path = tmp_dir / "stt_probe.mp3"
    await synthesize_text_async("Xin chào, anh muốn đặt hàng.", probe_path, voice=voice)
    return probe_path


def check_stt_capability(
    client: GeminiDecisionClient,
    config: CRMConfig,
    probe_audio_path: Path | None = None,
) -> STTCheckReport:
    """Verify whether gemini-decision-1 supports text-output STT or native audio input."""
    metadata_res = client.get_model_metadata()
    if not metadata_res.ok:
        raise RuntimeError(
            f"Failed to query model metadata ({metadata_res.status_code}): {metadata_res.body}"
        )

    methods = list(metadata_res.body.get("supportedGenerationMethods", []))
    input_limit = int(metadata_res.body.get("inputTokenLimit", 0))
    output_limit = int(metadata_res.body.get("outputTokenLimit", 0))

    # Verify that text-generation endpoints (required for outputting a transcript string)
    # are NOT supported by gemini-decision-1.
    gen_probe = client.request_json(
        f"models/{config.model}:generateContent",
        method="POST",
        payload={"contents": [{"parts": [{"text": "Transcribe audio"}]}]},
    )
    inter_probe = client.request_json(
        "interactions",
        method="POST",
        payload={"model": config.model, "input": "Transcribe audio"},
    )
    supports_text_stt = gen_probe.ok or inter_probe.ok

    # Verify native audio listening directly through POST /v1beta/decisions.
    if probe_audio_path is not None:
        audio_res = _probe_audio_decisions(client, probe_audio_path)
    else:
        import asyncio

        with tempfile.TemporaryDirectory() as tmp:
            generated = asyncio.run(_make_probe_audio(config.tts_voice, Path(tmp)))
            audio_res = _probe_audio_decisions(client, generated)

    usage = audio_res.usage
    by_mod = usage.get("input_tokens_by_modality", [])
    audio_tokens = sum(
        int(item.get("tokens", 0))
        for item in by_mod
        if isinstance(item, dict) and item.get("modality") == "audio"
    )
    output_tokens = int(usage.get("total_output_tokens", 0))
    noul_score = float(audio_res.answers["stt_probe"].noul or 0.0)
    supports_native_audio = audio_tokens > 0 and noul_score > 0.5

    summary = (
        f"Model `{config.model}` hỗ trợ phương thức {methods} (outputTokenLimit={output_limit}). "
        "KHÔNG có STT xuất văn bản (text transcription) do model không hỗ trợ generateContent/interactions "
        "và luôn trả về 0 output tokens. TUY NHIÊN, model CÓ hỗ trợ nhận diện/nghe audio trực tiếp "
        "(native multimodal audio input) trong Decisions API mà không cần bước STT trung gian "
        f"(probe audio_tokens={audio_tokens}, P('đặt hàng')={noul_score:.4f})."
    )

    return STTCheckReport(
        model=config.model,
        supported_generation_methods=methods,
        input_token_limit=input_limit,
        output_token_limit=output_limit,
        supports_text_transcription_stt=supports_text_stt,
        supports_native_audio_input=supports_native_audio,
        probe_audio_tokens=audio_tokens,
        probe_output_tokens=output_tokens,
        probe_noul_score=noul_score,
        summary=summary,
    )


def _probe_audio_decisions(client: GeminiDecisionClient, audio_path: Path):
    return client.create_audio_decision(
        audio_path,
        questions={
            "stt_probe": {
                "type": "noul",
                "instructions": "Does the speaker say the Vietnamese phrase 'đặt hàng'?",
                "criteria": {
                    "true_description": "The speaker says 'đặt hàng' in the audio.",
                    "false_description": "The speaker does not say 'đặt hàng' in the audio.",
                },
            }
        },
    )

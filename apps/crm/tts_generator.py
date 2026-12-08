"""Microsoft Edge TTS audio generator using Vivienne Multilingual."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

import edge_tts

from config import (
    AUDIO_DIR,
    AUDIO_NO_INFO,
    AUDIO_ORDER_RECEIVED,
    REPLY_NO_INFO,
    REPLY_ORDER_RECEIVED,
    SAMPLE_WITH_ORDER,
    SAMPLE_WITHOUT_ORDER,
)

DEFAULT_VOICE = "fr-FR-VivienneMultilingualNeural"

SAMPLE_WITH_ORDER_TEXT = "Xin chào, anh muốn đặt hàng sản phẩm này nhé."
SAMPLE_WITHOUT_ORDER_TEXT = "Xin chào, cho anh hỏi cửa hàng mở cửa mấy giờ ạ?"


@dataclass(frozen=True)
class GeneratedAudio:
    """Metadata for a synthesized Edge TTS MP3 file."""

    name: str
    path: Path
    text: str
    voice: str
    size_bytes: int


async def synthesize_text_async(
    text: str,
    output_path: Path,
    voice: str = DEFAULT_VOICE,
) -> GeneratedAudio:
    """Synthesize a single text string into an MP3 file via Edge TTS."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    communicator = edge_tts.Communicate(text=text, voice=voice)
    await communicator.save(str(output_path))
    return GeneratedAudio(
        name=output_path.stem,
        path=output_path,
        text=text,
        voice=voice,
        size_bytes=output_path.stat().st_size,
    )


def synthesize_text(
    text: str,
    output_path: Path,
    voice: str = DEFAULT_VOICE,
) -> GeneratedAudio:
    """Synchronous wrapper around synthesize_text_async."""
    return asyncio.run(synthesize_text_async(text, output_path, voice=voice))


async def generate_crm_audio_assets_async(
    voice: str = DEFAULT_VOICE,
    include_samples: bool = True,
) -> dict[str, list[GeneratedAudio]]:
    """Generate the 2 CRM response MP3 files (and optional test input MP3s)."""
    responses = [
        await synthesize_text_async(
            REPLY_ORDER_RECEIVED, AUDIO_ORDER_RECEIVED, voice=voice
        ),
        await synthesize_text_async(REPLY_NO_INFO, AUDIO_NO_INFO, voice=voice),
    ]
    samples: list[GeneratedAudio] = []
    if include_samples:
        samples = [
            await synthesize_text_async(
                SAMPLE_WITH_ORDER_TEXT, SAMPLE_WITH_ORDER, voice=voice
            ),
            await synthesize_text_async(
                SAMPLE_WITHOUT_ORDER_TEXT, SAMPLE_WITHOUT_ORDER, voice=voice
            ),
        ]
    return {"responses": responses, "samples": samples}


def generate_crm_audio_assets(
    voice: str = DEFAULT_VOICE,
    include_samples: bool = True,
) -> dict[str, list[GeneratedAudio]]:
    """Synchronous entry point to generate CRM Edge TTS audio files."""
    return asyncio.run(
        generate_crm_audio_assets_async(voice=voice, include_samples=include_samples)
    )


async def ensure_scenario_tree_audio_async(
    branches: dict[str, object],
    voice: str = DEFAULT_VOICE,
) -> list[GeneratedAudio]:
    """Generate missing Edge TTS MP3 files for every branch in the CRM scenario tree."""
    generated: list[GeneratedAudio] = []
    for branch in branches.values():
        audio_filename = getattr(branch, "audio_filename")
        reply_text = getattr(branch, "reply_text")
        target_path = AUDIO_DIR / audio_filename
        if not target_path.is_file():
            generated.append(
                await synthesize_text_async(reply_text, target_path, voice=voice)
            )
    return generated

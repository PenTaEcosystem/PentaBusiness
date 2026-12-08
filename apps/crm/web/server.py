"""Starlette web server for the CRM VAD -> WAV -> gemini-decision-1 voice studio."""

from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
from dataclasses import asdict
import json
import mimetypes
from pathlib import Path
import sys
import tempfile
import time
from typing import Any

CRM_ROOT = Path(__file__).resolve().parents[1]
if str(CRM_ROOT) not in sys.path:
    sys.path.insert(0, str(CRM_ROOT))

# Ensure Windows serves WebAssembly and ES module files with standard MIME types.
mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("application/javascript", ".mjs")

from starlette.applications import Starlette
from starlette.datastructures import UploadFile
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from config import (
    AUDIO_DIR,
    AUDIO_NO_INFO,
    AUDIO_ORDER_RECEIVED,
    CRMConfig,
    SAMPLES_DIR,
    SAMPLE_WITH_ORDER,
    SAMPLE_WITHOUT_ORDER,
)
from crm_router import CRMRouteResult, route_audio_bytes, route_audio_order
from customer_db import clear_customers, init_db, list_customers
from decision_client import GeminiDecisionClient, infer_audio_mime_type
from scenario_tree import (
    ALL_TREE_BRANCHES,
    TreeDecisionResult,
    evaluate_tree_audio_bytes,
    get_scenario_tree_manifest,
)
from stt_checker import check_stt_capability
from tts_generator import (
    ensure_scenario_tree_audio_async,
    generate_crm_audio_assets_async,
    synthesize_text_async,
)

WEB_DIR = Path(__file__).resolve().parent
STATIC_DIR = WEB_DIR / "static"

_NORMALIZED_MIME_MAP = {
    "audio/wave": "audio/wav",
    "audio/x-wav": "audio/wav",
    "audio/vnd.wave": "audio/wav",
    "audio/mpeg": "audio/mp3",
}


def _resolve_upload_mime(upload: UploadFile) -> str:
    content_type = (upload.content_type or "").split(";")[0].strip().lower()
    if content_type in _NORMALIZED_MIME_MAP:
        return _NORMALIZED_MIME_MAP[content_type]
    if content_type.startswith("audio/") and content_type != "audio/octet-stream":
        return content_type
    if upload.filename:
        return infer_audio_mime_type(Path(upload.filename))
    return "audio/wav"


def _parse_threshold(raw_value: Any) -> float | None:
    if raw_value is None or str(raw_value).strip() == "":
        return None
    val = float(raw_value)
    if not (0.01 <= val <= 0.99):
        raise ValueError("threshold must be between 0.01 and 0.99.")
    return val


def _parse_mode(raw_value: Any) -> str:
    mode = str(raw_value or "intent").strip().lower()
    if mode not in ("intent", "keyword"):
        raise ValueError("mode must be 'intent' or 'keyword'.")
    return mode


def _serialize_route_result(
    result: CRMRouteResult,
    latency_ms: float,
    audio_bytes_len: int,
    duration_ms: float | None = None,
) -> dict[str, Any]:
    reply_filename = result.reply_audio_path.name
    usage = result.usage or {}
    audio_tokens = sum(
        int(item.get("tokens", 0))
        for item in usage.get("input_tokens_by_modality", [])
        if isinstance(item, dict) and item.get("modality") == "audio"
    )
    return {
        "heard_order_keyword": result.heard_order_keyword,
        "match_mode": result.match_mode,
        "probability": result.probability,
        "intent_probability": result.intent_probability,
        "exact_keyword_probability": result.exact_keyword_probability,
        "confidence": result.confidence,
        "threshold": result.threshold,
        "reply_text": result.reply_text,
        "reply_audio_url": f"/audio/{reply_filename}",
        "reply_audio_name": reply_filename,
        "audio_tokens": audio_tokens,
        "total_input_tokens": int(usage.get("total_input_tokens", 0)),
        "total_output_tokens": int(usage.get("total_output_tokens", 0)),
        "latency_ms": round(latency_ms, 1),
        "audio_size_bytes": audio_bytes_len,
        "duration_ms": round(duration_ms, 1) if duration_ms is not None else None,
        "transport": result.transport,
    }


def _serialize_tree_result(
    result: TreeDecisionResult,
    latency_ms: float,
    audio_bytes_len: int,
    duration_ms: float | None = None,
) -> dict[str, Any]:
    usage = result.usage or {}
    audio_tokens = sum(
        int(item.get("tokens", 0))
        for item in usage.get("input_tokens_by_modality", [])
        if isinstance(item, dict) and item.get("modality") == "audio"
    )
    payload = result.to_dict()
    payload.update(
        {
            "audio_tokens": audio_tokens,
            "total_input_tokens": int(usage.get("total_input_tokens", 0)),
            "total_output_tokens": int(usage.get("total_output_tokens", 0)),
            "latency_ms": round(latency_ms, 1),
            "audio_size_bytes": audio_bytes_len,
            "duration_ms": round(duration_ms, 1) if duration_ms is not None else None,
        }
    )
    return payload


def create_app() -> Starlette:
    """Construct the Starlette app for the CRM Voice VAD interface."""
    config = CRMConfig.load()
    client = GeminiDecisionClient(config)
    state: dict[str, Any] = {"stt_report": None}

    @asynccontextmanager
    async def lifespan(_app: Starlette):
        init_db()
        if (
            not AUDIO_ORDER_RECEIVED.is_file()
            or not AUDIO_NO_INFO.is_file()
            or not SAMPLE_WITH_ORDER.is_file()
            or not SAMPLE_WITHOUT_ORDER.is_file()
        ):
            await generate_crm_audio_assets_async(
                voice=config.tts_voice, include_samples=True
            )
        await ensure_scenario_tree_audio_async(
            ALL_TREE_BRANCHES, voice=config.tts_voice
        )
        yield

    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    STATIC_DIR.mkdir(parents=True, exist_ok=True)

    async def index(_request: Request) -> FileResponse:
        return FileResponse(
            STATIC_DIR / "index.html",
            headers={"Cache-Control": "no-store"},
        )

    async def health(_request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "status": "ok",
                "model": config.model,
                "api_version": config.api_version,
                "tts_voice": config.tts_voice,
                "default_threshold": config.order_threshold,
                "silero_v5_ready": (
                    STATIC_DIR / "vendor" / "vad" / "silero_vad_v5.onnx"
                ).is_file(),
                "responses_ready": (
                    AUDIO_ORDER_RECEIVED.is_file() and AUDIO_NO_INFO.is_file()
                ),
            }
        )

    async def stt_status(request: Request) -> JSONResponse:
        refresh = request.query_params.get("refresh", "").lower() == "true"
        if state["stt_report"] is None or refresh:
            report = await asyncio.to_thread(
                check_stt_capability,
                client,
                config,
                SAMPLE_WITH_ORDER if SAMPLE_WITH_ORDER.is_file() else None,
            )
            state["stt_report"] = asdict(report)
        return JSONResponse(state["stt_report"])

    async def vad_turn(request: Request) -> JSONResponse:
        form = await request.form()
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            return JSONResponse({"detail": "Missing 'file' upload."}, status_code=400)

        audio_bytes = await upload.read()
        if not audio_bytes:
            return JSONResponse({"detail": "Uploaded audio file is empty."}, status_code=400)

        try:
            threshold = _parse_threshold(form.get("threshold"))
            mode = _parse_mode(form.get("mode"))
            raw_dur = form.get("duration_ms")
            duration_ms = float(raw_dur) if raw_dur not in (None, "") else None
            mime_type = _resolve_upload_mime(upload)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

        t0 = time.perf_counter()
        try:
            result = await asyncio.to_thread(
                route_audio_bytes,
                audio_bytes,
                mime_type,
                client,
                config,
                upload.filename or "vad_segment.wav",
                threshold,
                False,
                mode,
            )
        except Exception as exc:
            return JSONResponse({"detail": str(exc)}, status_code=502)
        latency_ms = (time.perf_counter() - t0) * 1000.0

        return JSONResponse(
            _serialize_route_result(
                result=result,
                latency_ms=latency_ms,
                audio_bytes_len=len(audio_bytes),
                duration_ms=duration_ms,
            )
        )

    async def test_tts(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except json.JSONDecodeError:
            return JSONResponse({"detail": "Invalid JSON body."}, status_code=400)

        text = str(body.get("text", "")).strip()
        if not text:
            return JSONResponse({"detail": "text cannot be empty."}, status_code=400)
        try:
            threshold = _parse_threshold(body.get("threshold"))
            mode = _parse_mode(body.get("mode"))
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_mp3 = Path(tmp) / "tts_test.mp3"
            await synthesize_text_async(
                text=text, output_path=tmp_mp3, voice=config.tts_voice
            )
            audio_bytes = tmp_mp3.read_bytes()

        t0 = time.perf_counter()
        try:
            result = await asyncio.to_thread(
                route_audio_bytes,
                audio_bytes,
                "audio/mp3",
                client,
                config,
                "tts_test.mp3",
                threshold,
                False,
                mode,
            )
        except Exception as exc:
            return JSONResponse({"detail": str(exc)}, status_code=502)
        latency_ms = (time.perf_counter() - t0) * 1000.0

        data = _serialize_route_result(
            result=result,
            latency_ms=latency_ms,
            audio_bytes_len=len(audio_bytes),
        )
        data["input_text"] = text
        data["input_audio_url"] = (
            "data:audio/mp3;base64," + base64.b64encode(audio_bytes).decode("ascii")
        )
        return JSONResponse(data)

    async def test_sample(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except json.JSONDecodeError:
            return JSONResponse({"detail": "Invalid JSON body."}, status_code=400)

        sample_key = str(body.get("sample", "")).strip()
        if sample_key not in ("co_dat_hang", "khong_dat_hang"):
            return JSONResponse(
                {"detail": "sample must be 'co_dat_hang' or 'khong_dat_hang'."},
                status_code=400,
            )
        try:
            threshold = _parse_threshold(body.get("threshold"))
            mode = _parse_mode(body.get("mode"))
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

        sample_path = (
            SAMPLE_WITH_ORDER if sample_key == "co_dat_hang" else SAMPLE_WITHOUT_ORDER
        )
        if not sample_path.is_file():
            await generate_crm_audio_assets_async(
                voice=config.tts_voice, include_samples=True
            )

        t0 = time.perf_counter()
        try:
            result = await asyncio.to_thread(
                route_audio_order,
                sample_path,
                client,
                config,
                False,
                threshold,
                mode,
            )
        except Exception as exc:
            return JSONResponse({"detail": str(exc)}, status_code=502)
        latency_ms = (time.perf_counter() - t0) * 1000.0

        data = _serialize_route_result(
            result=result,
            latency_ms=latency_ms,
            audio_bytes_len=sample_path.stat().st_size,
        )
        data["input_audio_url"] = f"/samples/{sample_path.name}"
        return JSONResponse(data)

    async def tree_manifest(_request: Request) -> JSONResponse:
        return JSONResponse(get_scenario_tree_manifest())

    async def customers_endpoint(request: Request) -> JSONResponse:
        if request.method == "DELETE":
            deleted = await asyncio.to_thread(clear_customers)
            return JSONResponse({"deleted": deleted, "customers": []})
        records = await asyncio.to_thread(list_customers)
        return JSONResponse({"customers": [r.to_dict() for r in records]})

    async def tree_turn(request: Request) -> JSONResponse:
        form = await request.form()
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            return JSONResponse({"detail": "Missing 'file' upload."}, status_code=400)
        audio_bytes = await upload.read()
        if not audio_bytes:
            return JSONResponse({"detail": "Uploaded audio file is empty."}, status_code=400)
        try:
            joke_thresh = _parse_threshold(form.get("joke_threshold")) or 0.50
            serious_thresh = _parse_threshold(form.get("serious_threshold")) or 0.50
            current_node = str(form.get("current_node") or "root").strip() or "root"
            raw_dur = form.get("duration_ms")
            duration_ms = float(raw_dur) if raw_dur not in (None, "") else None
            mime_type = _resolve_upload_mime(upload)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

        t0 = time.perf_counter()
        try:
            result = await asyncio.to_thread(
                evaluate_tree_audio_bytes,
                audio_bytes,
                mime_type,
                client,
                joke_thresh,
                serious_thresh,
                current_node,
                config,
            )
        except Exception as exc:
            return JSONResponse({"detail": str(exc)}, status_code=502)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        return JSONResponse(
            _serialize_tree_result(
                result=result,
                latency_ms=latency_ms,
                audio_bytes_len=len(audio_bytes),
                duration_ms=duration_ms,
            )
        )

    async def tree_tts(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except json.JSONDecodeError:
            return JSONResponse({"detail": "Invalid JSON body."}, status_code=400)
        text = str(body.get("text", "")).strip()
        if not text:
            return JSONResponse({"detail": "text cannot be empty."}, status_code=400)
        try:
            joke_thresh = _parse_threshold(body.get("joke_threshold")) or 0.50
            serious_thresh = _parse_threshold(body.get("serious_threshold")) or 0.50
            current_node = str(body.get("current_node") or "root").strip() or "root"
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_mp3 = Path(tmp) / "tree_tts_test.mp3"
            await synthesize_text_async(
                text=text, output_path=tmp_mp3, voice=config.tts_voice
            )
            audio_bytes = tmp_mp3.read_bytes()

        t0 = time.perf_counter()
        try:
            result = await asyncio.to_thread(
                evaluate_tree_audio_bytes,
                audio_bytes,
                "audio/mp3",
                client,
                joke_thresh,
                serious_thresh,
                current_node,
                config,
            )
        except Exception as exc:
            return JSONResponse({"detail": str(exc)}, status_code=502)
        latency_ms = (time.perf_counter() - t0) * 1000.0

        data = _serialize_tree_result(
            result=result,
            latency_ms=latency_ms,
            audio_bytes_len=len(audio_bytes),
        )
        data["input_text"] = text
        data["input_audio_url"] = (
            "data:audio/mp3;base64," + base64.b64encode(audio_bytes).decode("ascii")
        )
        return JSONResponse(data)

    routes = [
        Route("/", index, methods=["GET"]),
        Route("/api/health", health, methods=["GET"]),
        Route("/api/stt-status", stt_status, methods=["GET"]),
        Route("/api/vad-turn", vad_turn, methods=["POST"]),
        Route("/api/test-tts", test_tts, methods=["POST"]),
        Route("/api/test-sample", test_sample, methods=["POST"]),
        Route("/api/tree-manifest", tree_manifest, methods=["GET"]),
        Route("/api/tree-turn", tree_turn, methods=["POST"]),
        Route("/api/tree-tts", tree_tts, methods=["POST"]),
        Route("/api/customers", customers_endpoint, methods=["GET", "DELETE"]),
        Mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static"),
        Mount("/audio", StaticFiles(directory=str(AUDIO_DIR)), name="audio"),
        Mount("/samples", StaticFiles(directory=str(SAMPLES_DIR)), name="samples"),
    ]
    return Starlette(routes=routes, lifespan=lifespan)


app = create_app()


def run_server(host: str = "127.0.0.1", port: int = 8787) -> None:
    """Launch the uvicorn server for CRM Voice VAD."""
    import uvicorn

    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    run_server()

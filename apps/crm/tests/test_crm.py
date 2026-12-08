"""Unit and verification tests for the CRM audio decision pipeline."""

from __future__ import annotations

from pathlib import Path
import sys
from unittest.mock import MagicMock, patch

import pytest
from starlette.testclient import TestClient

CRM_DIR = Path(__file__).resolve().parents[1]
if str(CRM_DIR) not in sys.path:
    sys.path.insert(0, str(CRM_DIR))

from config import (
    AUDIO_NO_INFO,
    AUDIO_ORDER_RECEIVED,
    CRMConfig,
    REPLY_NO_INFO,
    REPLY_ORDER_RECEIVED,
)
from crm_router import route_audio_bytes, route_audio_order
from decision_client import (
    DecisionAnswer,
    DecisionResponse,
    GeminiDecisionClient,
    infer_audio_mime_type,
)
from customer_db import list_customers
from scenario_tree import NULL_CRM_FIELDS, build_tree_result, evaluate_tree_audio_bytes
from stt_checker import check_stt_capability
from web.server import create_app


def _make_config() -> CRMConfig:
    return CRMConfig(
        api_key="AQ.test_key",
        model="gemini-decision-1",
        api_version="v1beta",
        tts_voice="fr-FR-VivienneMultilingualNeural",
        order_threshold=0.5,
    )


def test_infer_audio_mime_type_supports_standard_extensions() -> None:
    assert infer_audio_mime_type(Path("clip.mp3")) == "audio/mp3"
    assert infer_audio_mime_type(Path("clip.WAV")) == "audio/wav"
    with pytest.raises(ValueError, match="Unsupported audio extension"):
        infer_audio_mime_type(Path("clip.txt"))


def test_route_audio_order_returns_received_when_dat_hang_detected(tmp_path: Path) -> None:
    dummy_audio = tmp_path / "in.mp3"
    dummy_audio.write_bytes(b"fake-mp3")

    client = MagicMock(spec=GeminiDecisionClient)
    client.create_audio_decision.return_value = DecisionResponse(
        answers={
            "heard_dat_hang": DecisionAnswer(
                type="noul", confidence=0.97, noul=0.97
            )
        },
        usage={"total_input_tokens": 200, "total_output_tokens": 0},
        transport="rest_v1beta",
    )

    result = route_audio_order(
        dummy_audio, client, _make_config(), ensure_reply_audio=False
    )
    assert result.heard_order_keyword is True
    assert result.reply_text == REPLY_ORDER_RECEIVED
    assert result.reply_audio_path == AUDIO_ORDER_RECEIVED
    assert result.probability == pytest.approx(0.97)


def test_route_audio_order_returns_no_info_when_dat_hang_absent(tmp_path: Path) -> None:
    dummy_audio = tmp_path / "in.mp3"
    dummy_audio.write_bytes(b"fake-mp3")

    client = MagicMock(spec=GeminiDecisionClient)
    client.create_audio_decision.return_value = DecisionResponse(
        answers={
            "heard_dat_hang": DecisionAnswer(
                type="noul", confidence=0.86, noul=0.14
            )
        },
        usage={"total_input_tokens": 200, "total_output_tokens": 0},
        transport="rest_v1beta",
    )

    result = route_audio_order(
        dummy_audio, client, _make_config(), ensure_reply_audio=False
    )
    assert result.heard_order_keyword is False
    assert result.reply_text == REPLY_NO_INFO
    assert result.reply_audio_path == AUDIO_NO_INFO
    assert result.probability == pytest.approx(0.14)


def test_check_stt_capability_reports_native_audio_without_text_stt(tmp_path: Path) -> None:
    probe_audio = tmp_path / "probe.mp3"
    probe_audio.write_bytes(b"fake-mp3")

    client = MagicMock(spec=GeminiDecisionClient)
    client.get_model_metadata.return_value = MagicMock(
        ok=True,
        status_code=200,
        body={
            "supportedGenerationMethods": ["createDecision"],
            "inputTokenLimit": 262144,
            "outputTokenLimit": 1,
        },
    )
    client.request_json.return_value = MagicMock(ok=False, status_code=404, body={})
    client.create_audio_decision.return_value = DecisionResponse(
        answers={
            "stt_probe": DecisionAnswer(type="noul", confidence=0.96, noul=0.96)
        },
        usage={
            "input_tokens_by_modality": [
                {"modality": "text", "tokens": 120},
                {"modality": "audio", "tokens": 75},
            ],
            "total_output_tokens": 0,
        },
        transport="rest_v1beta",
    )

    report = check_stt_capability(client, _make_config(), probe_audio_path=probe_audio)
    assert report.supports_text_transcription_stt is False
    assert report.supports_native_audio_input is True
    assert report.probe_audio_tokens == 75
    assert report.probe_output_tokens == 0


def test_route_audio_bytes_respects_threshold_override() -> None:
    client = MagicMock(spec=GeminiDecisionClient)
    client.create_audio_bytes_decision.return_value = DecisionResponse(
        answers={
            "heard_dat_hang": DecisionAnswer(
                type="noul", confidence=0.65, noul=0.65
            )
        },
        usage={"total_input_tokens": 180, "total_output_tokens": 0},
        transport="rest_v1beta",
    )

    result = route_audio_bytes(
        b"RIFF....WAVE",
        "audio/wav",
        client,
        _make_config(),
        threshold_override=0.75,
        ensure_reply_audio=False,
    )
    assert result.heard_order_keyword is False
    assert result.threshold == pytest.approx(0.75)
    assert result.reply_text == REPLY_NO_INFO


def test_web_app_health_vendor_and_vad_turn_endpoint() -> None:
    app = create_app()
    test_client = TestClient(app)

    home = test_client.get("/")
    assert home.status_code == 200
    assert "Silero VAD" in home.text

    health = test_client.get("/api/health")
    assert health.status_code == 200
    health_json = health.json()
    assert health_json["model"] == "gemini-decision-1"
    assert health_json["silero_v5_ready"] is True

    wasm_check = test_client.get("/static/vendor/ort/ort-wasm-simd-threaded.wasm")
    assert wasm_check.status_code == 200
    assert "wasm" in wasm_check.headers.get("content-type", "")

    mock_decision = DecisionResponse(
        answers={
            "heard_dat_hang": DecisionAnswer(
                type="noul", confidence=0.94, noul=0.94
            )
        },
        usage={
            "total_input_tokens": 220,
            "input_tokens_by_modality": [
                {"modality": "text", "tokens": 160},
                {"modality": "audio", "tokens": 60},
            ],
            "total_output_tokens": 0,
        },
        transport="rest_v1beta",
    )
    with patch(
        "decision_client.GeminiDecisionClient.create_audio_bytes_decision",
        return_value=mock_decision,
    ):
        resp = test_client.post(
            "/api/vad-turn",
            files={"file": ("mic.wav", b"RIFFfakewav", "audio/wav")},
            data={"threshold": "0.5", "duration_ms": "1250"},
        )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["heard_order_keyword"] is True
    assert payload["reply_text"] == REPLY_ORDER_RECEIVED
    assert payload["reply_audio_url"] == "/audio/01_da_nhan_thong_tin.mp3"
    assert payload["audio_tokens"] == 60
    assert payload["duration_ms"] == 1250.0


def test_route_audio_bytes_supports_synonym_intent_vs_exact_keyword_mode() -> None:
    client = MagicMock(spec=GeminiDecisionClient)
    client.create_audio_bytes_decision.return_value = DecisionResponse(
        answers={
            "order_intent": DecisionAnswer(
                type="noul", confidence=0.95, noul=0.95
            ),
            "exact_keyword": DecisionAnswer(
                type="noul", confidence=0.70, noul=0.30
            ),
        },
        usage={"total_input_tokens": 420, "total_output_tokens": 0},
        transport="rest_v1beta",
    )

    intent_res = route_audio_bytes(
        b"RIFF....WAVE",
        "audio/wav",
        client,
        _make_config(),
        ensure_reply_audio=False,
        match_mode="intent",
    )
    assert intent_res.heard_order_keyword is True
    assert intent_res.probability == pytest.approx(0.95)
    assert intent_res.intent_probability == pytest.approx(0.95)
    assert intent_res.exact_keyword_probability == pytest.approx(0.30)
    assert intent_res.reply_text == REPLY_ORDER_RECEIVED

    keyword_res = route_audio_bytes(
        b"RIFF....WAVE",
        "audio/wav",
        client,
        _make_config(),
        ensure_reply_audio=False,
        match_mode="keyword",
    )
    assert keyword_res.heard_order_keyword is False
    assert keyword_res.probability == pytest.approx(0.30)
    assert keyword_res.reply_text == REPLY_NO_INFO


def test_scenario_tree_forces_all_fields_to_null_when_joking_even_if_choice_is_dat_hang() -> None:
    raw = DecisionResponse(
        answers={
            "is_joking_or_prank": DecisionAnswer(type="noul", confidence=0.87, noul=0.87),
            "is_serious_crm": DecisionAnswer(type="noul", confidence=0.68, noul=0.32),
            "scenario": DecisionAnswer(
                type="choice",
                confidence=0.74,
                choice="dat_hang",
                probabilities={"dat_hang": 0.74, "other": 0.26},
            ),
            "urgency_score": DecisionAnswer(
                type="score",
                confidence=0.80,
                score=1.0,
                probabilities={"0": 0.1, "1": 0.8, "2": 0.1},
            ),
        },
        usage={"total_input_tokens": 350, "total_output_tokens": 0},
        transport="rest_v1beta",
    )

    res = build_tree_result(raw)
    assert res.status == "NULL_JOKE_DETECTED"
    assert res.is_joke_or_non_serious is True
    assert res.fields == NULL_CRM_FIELDS
    assert all(val is None for val in res.to_dict()["fields"].values())


def test_scenario_tree_selects_branch_when_serious_and_valid() -> None:
    raw = DecisionResponse(
        answers={
            "is_joking_or_prank": DecisionAnswer(type="noul", confidence=0.89, noul=0.11),
            "is_serious_crm": DecisionAnswer(type="noul", confidence=0.92, noul=0.92),
            "scenario": DecisionAnswer(
                type="choice",
                confidence=0.87,
                choice="bao_hanh",
                probabilities={"bao_hanh": 0.87, "other": 0.13},
            ),
            "urgency_score": DecisionAnswer(
                type="score",
                confidence=0.82,
                score=1.4,
                probabilities={"0": 0.05, "1": 0.50, "2": 0.45},
            ),
        },
        usage={"total_input_tokens": 360, "total_output_tokens": 0},
        transport="rest_v1beta",
    )

    res = build_tree_result(raw)
    assert res.status == "MATCHED_BRANCH"
    assert res.is_joke_or_non_serious is False
    assert res.fields.scenario == "bao_hanh"
    assert res.fields.department == "support"
    assert res.fields.crm_action == "open_warranty_ticket"
    assert res.fields.urgency_level == "high"
    assert res.fields.reply_audio_url == "/audio/05_bao_hanh.mp3"


def test_web_tree_turn_endpoint_returns_all_null_fields_on_joke() -> None:
    app = create_app()
    test_client = TestClient(app)

    manifest = test_client.get("/api/tree-manifest")
    assert manifest.status_code == 200
    assert len(manifest.json()["root_branches"]) == 5
    assert len(manifest.json()["followup_branches"]) == 6

    joke_decision = DecisionResponse(
        answers={
            "is_joking_or_prank": DecisionAnswer(type="noul", confidence=0.96, noul=0.96),
            "is_serious_crm": DecisionAnswer(type="noul", confidence=0.91, noul=0.09),
            "scenario": DecisionAnswer(
                type="choice",
                confidence=0.89,
                choice="other",
                probabilities={"other": 0.89, "dat_hang": 0.11},
            ),
            "urgency_score": DecisionAnswer(type="score", confidence=0.9, score=0.1),
        },
        usage={
            "total_input_tokens": 380,
            "input_tokens_by_modality": [{"modality": "audio", "tokens": 80}],
            "total_output_tokens": 0,
        },
        transport="rest_v1beta",
    )
    with patch(
        "decision_client.GeminiDecisionClient.create_audio_bytes_decision",
        return_value=joke_decision,
    ):
        resp = test_client.post(
            "/api/tree-turn",
            files={"file": ("joke.wav", b"RIFFfakewav", "audio/wav")},
            data={"joke_threshold": "0.5", "serious_threshold": "0.5", "duration_ms": "980"},
        )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["status"] == "NULL_JOKE_DETECTED"
    assert payload["is_joke_or_non_serious"] is True
    assert all(val is None for val in payload["fields"].values())


def test_followup_provide_customer_info_calls_flash_lite_and_saves_to_db(tmp_path: Path) -> None:
    db_path = tmp_path / "test_customers.db"
    cfg = _make_config()

    client = MagicMock(spec=GeminiDecisionClient)
    client.config = cfg
    client.create_audio_bytes_decision.return_value = DecisionResponse(
        answers={
            "is_joking_or_prank": DecisionAnswer(type="noul", confidence=0.92, noul=0.08),
            "is_serious_crm": DecisionAnswer(type="noul", confidence=0.94, noul=0.94),
            "scenario": DecisionAnswer(
                type="choice",
                confidence=0.96,
                choice="provide_customer_info",
                probabilities={"provide_customer_info": 0.96, "other": 0.04},
            ),
            "urgency_score": DecisionAnswer(type="score", confidence=0.88, score=1.0),
        },
        usage={"total_input_tokens": 300, "total_output_tokens": 0},
        transport="rest_v1beta",
    )
    client.request_json.return_value = MagicMock(
        ok=True,
        status_code=200,
        body={
            "steps": [
                {
                    "type": "model_output",
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                '{"customer_name": "Nguyễn Tuấn", "phone": "0901234567", '
                                '"address": "quận 1", "product_note": "hai hộp sữa", '
                                '"transcript": "Anh tên Nguyễn Tuấn, SĐT 0901234567"}'
                            ),
                        }
                    ],
                }
            ],
            "usage": {"total_tokens": 250},
        },
    )

    res = evaluate_tree_audio_bytes(
        audio_bytes=b"RIFFfakewav",
        mime_type="audio/wav",
        client=client,
        current_node="dat_hang_collect_info",
        config=cfg,
        db_path=db_path,
    )
    assert res.status == "CUSTOMER_RECORDED"
    assert res.fields.scenario == "provide_customer_info"
    assert res.fields.reply_audio_url == "/audio/07_dang_ghi_nhan_khach.mp3"
    assert res.extracted_customer["customer_name"] == "Nguyễn Tuấn"
    assert res.saved_customer is not None
    assert res.saved_customer["phone"] == "0901234567"

    rows = list_customers(db_path=db_path)
    assert len(rows) == 1
    assert rows[0].customer_name == "Nguyễn Tuấn"
    assert rows[0].extractor_model == "gemini-3.1-flash-lite"


def test_followup_joke_does_not_call_flash_lite_or_save_to_db(tmp_path: Path) -> None:
    db_path = tmp_path / "test_customers.db"
    cfg = _make_config()

    client = MagicMock(spec=GeminiDecisionClient)
    client.config = cfg
    client.create_audio_bytes_decision.return_value = DecisionResponse(
        answers={
            "is_joking_or_prank": DecisionAnswer(type="noul", confidence=0.95, noul=0.95),
            "is_serious_crm": DecisionAnswer(type="noul", confidence=0.88, noul=0.12),
            "scenario": DecisionAnswer(
                type="choice",
                confidence=0.82,
                choice="provide_customer_info",
                probabilities={"provide_customer_info": 0.82, "other": 0.18},
            ),
            "urgency_score": DecisionAnswer(type="score", confidence=0.9, score=0.1),
        },
        usage={"total_input_tokens": 300, "total_output_tokens": 0},
        transport="rest_v1beta",
    )

    res = evaluate_tree_audio_bytes(
        audio_bytes=b"RIFFfakewav",
        mime_type="audio/wav",
        client=client,
        current_node="dat_hang_collect_info",
        config=cfg,
        db_path=db_path,
    )
    assert res.status == "NULL_JOKE_DETECTED"
    assert res.is_joke_or_non_serious is True
    assert all(val is None for val in res.to_dict()["fields"].values())
    assert res.extracted_customer is None
    assert res.saved_customer is None
    client.request_json.assert_not_called()
    assert list_customers(db_path=db_path) == []





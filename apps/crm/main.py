"""CLI entrypoint for the CRM gemini-decision-1 + Edge TTS Vivienne Multilingual pipeline."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys
import tempfile

from config import (
    CRMConfig,
    SAMPLE_WITH_ORDER,
    SAMPLE_WITHOUT_ORDER,
)
from crm_router import route_audio_order
from decision_client import GeminiDecisionClient
from scenario_tree import ALL_TREE_BRANCHES, evaluate_tree_audio_file
from stt_checker import check_stt_capability
from tts_generator import (
    ensure_scenario_tree_audio_async,
    generate_crm_audio_assets,
    synthesize_text,
)


def _json_default(obj: object) -> str:
    if isinstance(obj, Path):
        return str(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=_json_default))


def cmd_check_stt(client: GeminiDecisionClient, config: CRMConfig) -> int:
    report = check_stt_capability(client, config)
    _print_json(asdict(report))
    return 0


def cmd_generate_audio(config: CRMConfig, include_samples: bool) -> int:
    assets = generate_crm_audio_assets(
        voice=config.tts_voice,
        include_samples=include_samples,
    )
    _print_json(
        {
            "voice": config.tts_voice,
            "responses": [asdict(item) for item in assets["responses"]],
            "samples": [asdict(item) for item in assets["samples"]],
        }
    )
    return 0


def cmd_route_audio(
    audio_path: Path, client: GeminiDecisionClient, config: CRMConfig, match_mode: str = "intent"
) -> int:
    result = route_audio_order(audio_path, client, config, match_mode=match_mode)
    _print_json(asdict(result))
    return 0


def cmd_route_tts(
    text: str, client: GeminiDecisionClient, config: CRMConfig, match_mode: str = "intent"
) -> int:
    with tempfile.TemporaryDirectory() as tmp:
        tts_input = Path(tmp) / "tts_input.mp3"
        synthesize_text(text=text, output_path=tts_input, voice=config.tts_voice)
        result = route_audio_order(tts_input, client, config, match_mode=match_mode)
        payload = asdict(result)
        payload["synthesized_input_text"] = text
        payload["tts_voice"] = config.tts_voice
        _print_json(payload)
    return 0


def cmd_demo(client: GeminiDecisionClient, config: CRMConfig) -> int:
    assets = generate_crm_audio_assets(voice=config.tts_voice, include_samples=True)
    stt_report = check_stt_capability(
        client, config, probe_audio_path=SAMPLE_WITH_ORDER
    )
    sample_results = [
        asdict(route_audio_order(SAMPLE_WITH_ORDER, client, config)),
        asdict(route_audio_order(SAMPLE_WITHOUT_ORDER, client, config)),
    ]
    _print_json(
        {
            "stt_check": asdict(stt_report),
            "generated_responses": [asdict(item) for item in assets["responses"]],
            "generated_samples": [asdict(item) for item in assets["samples"]],
            "routing_tests": sample_results,
        }
    )
    return 0


def cmd_demo_joke(client: GeminiDecisionClient, config: CRMConfig) -> int:
    import asyncio

    asyncio.run(ensure_scenario_tree_audio_async(ALL_TREE_BRANCHES, voice=config.tts_voice))
    cases = [
        ("root", "joke_dinosaur", "Cho anh đặt hàng một con khủng long bạo chúa ship lên sao Hỏa nha em."),
        ("root", "joke_million", "Thôi chốt đơn cho anh một triệu cái luôn đi em ơi haha."),
        ("root", "real_order", "Chốt đơn cho anh hai cái áo màu đen gửi về Hà Nội nhé."),
        ("dat_hang_collect_info", "followup_qa_ship", "Ship mấy ngày nhận được và có được kiểm tra hàng không em?"),
        ("dat_hang_collect_info", "followup_customer_info", "Anh tên Nguyễn Tuấn, số điện thoại 0901234567, giao về quận 1, đặt hai hộp sữa nhé."),
        ("dat_hang_collect_info", "followup_joke_fake_name", "Haha đùa thôi anh tên Siêu Nhân đặt một triệu cái nha."),
    ]
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        for node, label, text in cases:
            clip = Path(tmp) / f"{label}.mp3"
            synthesize_text(text=text, output_path=clip, voice=config.tts_voice)
            res = evaluate_tree_audio_file(
                clip, client, current_node=node, config=config
            ).to_dict()
            res["case"] = label
            res["input_text"] = text
            results.append(res)
    _print_json(results)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="CRM audio decision pipeline (gemini-decision-1 + Edge TTS Vivienne Multilingual)"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("check-stt", help="Check gemini-decision-1 STT and native audio support.")

    gen = sub.add_parser(
        "generate-audio",
        help="Generate the 2 Vivienne Multilingual response audio MP3 files.",
    )
    gen.add_argument(
        "--no-samples",
        action="store_true",
        help="Skip generating sample input MP3 files.",
    )

    route = sub.add_parser(
        "route",
        help="Evaluate an audio file with gemini-decision-1 and pick the CRM response.",
    )
    route.add_argument("audio_path", type=Path, help="Path to an audio file (.mp3/.wav/...).")
    route.add_argument(
        "--mode",
        choices=["intent", "keyword"],
        default="intent",
        help="Match order intent + synonyms (default) or exact 'đặt hàng' phrase.",
    )

    route_tts = sub.add_parser(
        "route-tts",
        help="Synthesize text via Edge TTS Vivienne Multilingual and route it with gemini-decision-1.",
    )
    route_tts.add_argument("text", type=str, help="Vietnamese/multilingual text to synthesize and test.")
    route_tts.add_argument(
        "--mode",
        choices=["intent", "keyword"],
        default="intent",
        help="Match order intent + synonyms (default) or exact 'đặt hàng' phrase.",
    )

    sub.add_parser(
        "demo",
        help="Run STT check, generate Edge TTS files, and test both order/non-order routing.",
    )
    sub.add_parser(
        "demo-joke",
        help="Run decision-tree CRM demo proving joke/non-serious audio returns null for all fields.",
    )

    web = sub.add_parser(
        "web",
        help="Start the interactive VAD -> WAV -> gemini-decision-1 web studio.",
    )
    web.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    web.add_argument("--port", type=int, default=8787, help="Bind port (default: 8787)")
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "web":
        from web.server import run_server

        run_server(host=args.host, port=args.port)
        return 0

    config = CRMConfig.load()
    client = GeminiDecisionClient(config)

    if args.command == "check-stt":
        return cmd_check_stt(client, config)
    if args.command == "generate-audio":
        return cmd_generate_audio(config, include_samples=not args.no_samples)
    if args.command == "route":
        return cmd_route_audio(args.audio_path, client, config, match_mode=args.mode)
    if args.command == "route-tts":
        return cmd_route_tts(args.text, client, config, match_mode=args.mode)
    if args.command == "demo":
        return cmd_demo(client, config)
    if args.command == "demo-joke":
        return cmd_demo_joke(client, config)
    parser.error(f"Unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

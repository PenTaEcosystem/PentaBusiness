"""System 2 audio customer extractor powered by gemini-3.1-flash-lite."""

from __future__ import annotations

import base64
from dataclasses import asdict, dataclass
import json
from typing import Any

from config import CRMConfig
from decision_client import GeminiDecisionClient

CUSTOMER_EXTRACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "customer_name": {
            "type": ["string", "null"],
            "description": "Full name or first name of the customer if spoken; otherwise null.",
        },
        "phone": {
            "type": ["string", "null"],
            "description": "Phone number spoken by the customer (digits only if possible); otherwise null.",
        },
        "address": {
            "type": ["string", "null"],
            "description": "Delivery address, district, or city if spoken; otherwise null.",
        },
        "product_note": {
            "type": ["string", "null"],
            "description": "Product name, quantity, or order/warranty note if spoken; otherwise null.",
        },
        "transcript": {
            "type": "string",
            "description": "Exact verbatim Vietnamese transcript of the spoken audio.",
        },
    },
    "required": [
        "customer_name",
        "phone",
        "address",
        "product_note",
        "transcript",
    ],
}


@dataclass(frozen=True)
class ExtractedCustomerInfo:
    """Structured customer attributes extracted from WAV/MP3 audio."""

    customer_name: str | None
    phone: str | None
    address: str | None
    product_note: str | None
    transcript: str
    model: str
    usage: dict[str, Any]

    def has_contact_info(self) -> bool:
        """True if at least a customer name or phone number was extracted."""
        return bool(
            (self.customer_name and self.customer_name.strip())
            or (self.phone and self.phone.strip())
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize extraction payload to JSON-ready dict."""
        return asdict(self)


def _extract_text_from_interaction(body: dict[str, Any]) -> str:
    for step in reversed(body.get("steps", [])):
        if step.get("type") == "model_output":
            texts = [
                part.get("text", "")
                for part in step.get("content", [])
                if part.get("type") == "text"
            ]
            joined = "".join(texts).strip()
            if joined:
                return joined
    raise RuntimeError(
        f"No model_output text returned from interactions API: {json.dumps(body, ensure_ascii=False)}"
    )


def _clean_optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() == "null":
        return None
    return text


def extract_customer_from_audio_bytes(
    audio_bytes: bytes,
    mime_type: str,
    client: GeminiDecisionClient,
    config: CRMConfig,
) -> ExtractedCustomerInfo:
    """Send WAV/MP3 audio to gemini-3.1-flash-lite and extract customer info JSON."""
    if not audio_bytes:
        raise ValueError("Audio payload cannot be empty.")

    audio_b64 = base64.b64encode(audio_bytes).decode("ascii")
    payload = {
        "model": config.extractor_model,
        "store": False,
        "input": [
            {
                "type": "text",
                "text": (
                    "Nghe kỹ đoạn âm thanh tiếng Việt này. Trích xuất tên khách hàng, "
                    "số điện thoại, địa chỉ giao hàng và sản phẩm/ghi chú khách đọc. "
                    "Trường nào khách chưa nói thì để null. Không bịa thêm thông tin."
                ),
            },
            {
                "type": "audio",
                "data": audio_b64,
                "mime_type": mime_type,
            },
        ],
        "response_format": {
            "type": "text",
            "mime_type": "application/json",
            "schema": CUSTOMER_EXTRACTION_SCHEMA,
        },
    }

    res = client.request_json("interactions", method="POST", payload=payload)
    if not res.ok:
        raise RuntimeError(
            f"Customer extractor ({config.extractor_model}) failed ({res.status_code}): "
            f"{json.dumps(res.body, ensure_ascii=False)}"
        )

    raw_json = _extract_text_from_interaction(res.body)
    parsed = json.loads(raw_json)
    return ExtractedCustomerInfo(
        customer_name=_clean_optional_str(parsed.get("customer_name")),
        phone=_clean_optional_str(parsed.get("phone")),
        address=_clean_optional_str(parsed.get("address")),
        product_note=_clean_optional_str(parsed.get("product_note")),
        transcript=str(parsed.get("transcript", "")).strip(),
        model=config.extractor_model,
        usage=res.body.get("usage", {}),
    )

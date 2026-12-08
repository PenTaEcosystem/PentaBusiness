"""Customer intent analysis with Google's Decisions API (gemini-decision-1) and CRM labels.

The model does not write text. It scores fixed questions, which is turned into labels.
Labels never relax a rule: they can only send a conversation to a person.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import httpx

from config import DEFAULT_PRODUCT_LABELS, BridgeConfig

API_URL = "https://generativelanguage.googleapis.com/v1beta/decisions"

# intent key -> (label, description given to the model)
INTENTS: dict[str, tuple[str, str]] = {
    "price_quote": ("y-dinh-bao-gia", "Asks about price, quotation or discount, or wants to buy or order."),
    "technical": ("y-dinh-ky-thuat", "Asks about dosage, mix design, product properties, standards or documents."),
    "product_info": ("y-dinh-san-pham", "Asks which product exists or which product suits an application."),
    "complaint": ("y-dinh-khieu-nai", "Reports a problem with a product or delivery, or complains."),
    "greeting_other": ("", "Greeting, thanks, contact details only, or something unrelated."),
    "spam": ("y-dinh-spam", "Advertising, nonsense or a joke."),
}
UNSURE_LABEL = "y-dinh-chua-ro"
# one heat label per conversation, coldest first
HEAT_LABELS = ("khach-lanh", "khach-am", "khach-nong")
# Product labels come from the company's own file (companies/<cty>/nhan_san_pham.txt), never from code.
PRODUCT_LABELS: tuple[tuple[str, re.Pattern[str]], ...] = ()
BASE_LABELS = tuple([label for label, _ in INTENTS.values() if label] + [UNSURE_LABEL, *HEAT_LABELS])


def parse_product_labels(text: str) -> tuple[tuple[str, re.Pattern[str]], ...]:
    """Lines "<label>|<display name>|<regex>". Blank lines and lines starting with # are skipped."""
    rules = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [x.strip() for x in line.split("|", 2)]
        if len(parts) == 3 and re.fullmatch(r"sp-[a-z0-9-]+", parts[0]) and parts[2]:
            rules.append((parts[0], re.compile(parts[2], re.I)))
    return tuple(rules)


def load_product_labels(path: Path | None) -> None:
    """Load the company's product labels. A missing file means no product labels."""
    global PRODUCT_LABELS
    PRODUCT_LABELS = parse_product_labels(path.read_text(encoding="utf-8-sig")) if path and path.is_file() else ()


def all_labels() -> tuple[str, ...]:
    return BASE_LABELS + tuple(label for label, _ in PRODUCT_LABELS)


# Until the app loads its own config, use the template company's labels
load_product_labels(DEFAULT_PRODUCT_LABELS)

QUESTIONS = {
    "intent": {
        "type": "choice",
        "instructions": "A customer of a business wrote this message in any language. Which one intent fits best?",
        "criteria": {key: description for key, (_, description) in INTENTS.items()},
    },
    "buy_readiness": {
        "type": "score",
        "instructions": "How close is this customer to buying?",
        "criteria": [
            "Only browsing, greeting or unrelated.",
            "Evaluating for a real project.",
            "Ready to order, or asks for a quotation with a quantity or schedule.",
        ],
    },
}


@dataclass(frozen=True)
class IntentResult:
    intent: str
    confidence: float
    readiness: float  # 0 (browsing) .. 2 (ready to buy)

    def heat(self) -> str | None:
        if self.intent in ("spam", "greeting_other"):
            return None
        if self.readiness >= 1.5:
            return "khach-nong"
        return "khach-am" if self.readiness >= 0.75 else "khach-lanh"


def product_labels(text: str) -> list[str]:
    return [label for label, pattern in PRODUCT_LABELS if pattern.search(text)]


def merge_labels(current: list[str], result: IntentResult | None, text: str, min_confidence: float) -> list[str]:
    """Add the new labels to the conversation's labels. Staff labels are kept untouched,
    and the heat label only ever moves up."""
    labels = list(dict.fromkeys(current))
    new: list[str] = []
    if result is not None:
        sure = result.confidence >= min_confidence
        label = INTENTS.get(result.intent, ("", ""))[0] if sure else UNSURE_LABEL
        if label:
            new.append(label)
        heat = result.heat() if sure else None
        if heat:
            rank = max([HEAT_LABELS.index(x) for x in [*labels, heat] if x in HEAT_LABELS])
            labels = [x for x in labels if x not in HEAT_LABELS]
            new.append(HEAT_LABELS[rank])
    new += product_labels(text)
    return labels + [x for x in new if x not in labels]


class IntentAnalyzer:
    def __init__(self, config: BridgeConfig, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.config = config
        self.transport = transport

    @property
    def is_configured(self) -> bool:
        return bool(self.config.intent_labels and self.config.gemini_api_key)

    async def classify(self, text: str) -> IntentResult:
        async with httpx.AsyncClient(timeout=15.0, transport=self.transport) as client:
            r = await client.post(
                API_URL,
                headers={"x-goog-api-key": self.config.gemini_api_key},
                json={"model": self.config.gemini_model, "input": text, "questions": QUESTIONS},
            )
            r.raise_for_status()
        answers = r.json()["answers"]
        return IntentResult(
            intent=str(answers["intent"]["choice"]),
            confidence=float(answers["intent"]["confidence"]),
            readiness=float(answers["buy_readiness"]["score"]),
        )

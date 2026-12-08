"""Multi-turn CRM decision-tree router with null-on-joke guardrails and System 2 extraction."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from config import AUDIO_DIR, CRMConfig, CUSTOMERS_DB_PATH, REPLY_ORDER_RECEIVED
from customer_db import CustomerRecord, insert_customer
from customer_extractor import ExtractedCustomerInfo, extract_customer_from_audio_bytes
from decision_client import GeminiDecisionClient, infer_audio_mime_type


@dataclass(frozen=True)
class ScenarioBranch:
    """Definition of a single CRM decision-tree branch and its Vivienne TTS reply."""

    scenario: str
    intent: str
    department: str
    crm_action: str
    next_node: str
    reply_text: str
    audio_filename: str
    criteria: str


SCENARIO_BRANCHES: dict[str, ScenarioBranch] = {
    "dat_hang": ScenarioBranch(
        scenario="dat_hang",
        intent="place_order",
        department="sales",
        crm_action="create_order",
        next_node="dat_hang_collect_info",
        reply_text=REPLY_ORDER_RECEIVED,
        audio_filename="01_da_nhan_thong_tin.mp3",
        criteria=(
            "Serious, realistic intent to buy or place an order ('đặt hàng', 'chốt đơn', "
            "'lên đơn', 'mua hàng', 'muốn mua', 'lấy cho anh/em', 'ship cho anh')."
        ),
    ),
    "hoi_gia": ScenarioBranch(
        scenario="hoi_gia",
        intent="ask_price",
        department="sales_consult",
        crm_action="send_price_quote",
        next_node="hoi_gia_followup",
        reply_text=(
            "dạ bên em đang có ưu đãi tốt cho mẫu này, anh muốn em báo giá chi tiết dòng nào ạ"
        ),
        audio_filename="03_hoi_gia.mp3",
        criteria="Serious question asking about product price, quote, cost, or promotions.",
    ),
    "ship_giao_hang": ScenarioBranch(
        scenario="ship_giao_hang",
        intent="ask_shipping",
        department="logistics",
        crm_action="check_shipping_eta",
        next_node="ship_followup",
        reply_text=(
            "dạ bên em giao hàng toàn quốc từ một đến ba ngày, anh ở khu vực nào để em kiểm tra phí ship ạ"
        ),
        audio_filename="04_ship_giao_hang.mp3",
        criteria="Serious question about shipping fee, delivery speed, tracking, or COD.",
    ),
    "bao_hanh": ScenarioBranch(
        scenario="bao_hanh",
        intent="warranty_support",
        department="support",
        crm_action="open_warranty_ticket",
        next_node="bao_hanh_followup",
        reply_text=(
            "dạ bên em hỗ trợ bảo hành chính hãng, anh cho em xin số điện thoại hoặc mã đơn để kiểm tra ngay ạ"
        ),
        audio_filename="05_bao_hanh.mp3",
        criteria="Serious report about product defect, repair, return, exchange, or warranty.",
    ),
    "gap_nhan_vien": ScenarioBranch(
        scenario="gap_nhan_vien",
        intent="request_human",
        department="human_agent",
        crm_action="escalate_to_human",
        next_node="gap_nhan_vien_followup",
        reply_text="dạ vâng, em xin phép chuyển máy ngay cho nhân viên tư vấn hỗ trợ anh ạ",
        audio_filename="06_gap_nhan_vien.mp3",
        criteria="Serious request asking to speak directly with a human staff member.",
    ),
}

FOLLOWUP_BRANCHES: dict[str, ScenarioBranch] = {
    "provide_customer_info": ScenarioBranch(
        scenario="provide_customer_info",
        intent="save_customer_info",
        department="crm_database",
        crm_action="extract_and_create_customer",
        next_node="after_save_qa",
        reply_text="dạ em biết rồi ạ, em đang ghi nhận thông tin của anh vào hệ thống rồi ạ",
        audio_filename="07_dang_ghi_nhan_khach.mp3",
        criteria=(
            "The speaker states their name, phone number, delivery address, or personal "
            "order details for the assistant to record (e.g. 'anh tên...', 'tên anh là...', "
            "'số điện thoại...', 'giao về...', 'ghi cho anh...')."
        ),
    ),
    "qa_price_detail": ScenarioBranch(
        scenario="qa_price_detail",
        intent="qa_price_detail",
        department="sales_consult",
        crm_action="answer_qa_price",
        next_node="stay",
        reply_text=(
            "dạ mẫu tiêu chuẩn bên em giá bốn trăm chín mươi nghìn, mua hai hộp được giảm "
            "mười phần trăm và miễn phí giao hàng ạ"
        ),
        audio_filename="08_qa_gia_chi_tiet.mp3",
        criteria=(
            "Follow-up QA question asking about exact price, combo pricing, discounts, or promotions."
        ),
    ),
    "qa_shipping_time": ScenarioBranch(
        scenario="qa_shipping_time",
        intent="qa_shipping_time",
        department="logistics",
        crm_action="answer_qa_shipping",
        next_node="stay",
        reply_text=(
            "dạ nội thành giao trong một ngày, các tỉnh từ hai đến ba ngày và anh được "
            "kiểm tra hàng trước khi thanh toán ạ"
        ),
        audio_filename="09_qa_ship_chi_tiet.mp3",
        criteria=(
            "Follow-up QA question asking how many days shipping takes, shipping fees, "
            "or whether inspection before payment is allowed."
        ),
    ),
    "qa_warranty_policy": ScenarioBranch(
        scenario="qa_warranty_policy",
        intent="qa_warranty_policy",
        department="support",
        crm_action="answer_qa_warranty",
        next_node="stay",
        reply_text=(
            "dạ sản phẩm được bảo hành chính hãng mười hai tháng và hỗ trợ một đổi một "
            "trong ba mươi ngày đầu nếu có lỗi ạ"
        ),
        audio_filename="10_qa_bao_hanh_chi_tiet.mp3",
        criteria=(
            "Follow-up QA question asking about warranty duration, exchange policy, or defect support."
        ),
    ),
    "switch_to_order": ScenarioBranch(
        scenario="switch_to_order",
        intent="switch_to_order",
        department="sales",
        crm_action="create_order",
        next_node="dat_hang_collect_info",
        reply_text=(
            "em đã nhận được thông tin của anh rồi ạ, anh cho em xin tên và số điện thoại "
            "để em ghi nhận đơn nhé"
        ),
        audio_filename="11_chot_don_hoi_ten.mp3",
        criteria=(
            "The speaker says they want to place an order or confirm buying without providing "
            "their name or phone number yet."
        ),
    ),
    "confirm_end": ScenarioBranch(
        scenario="confirm_end",
        intent="end_conversation",
        department="crm",
        crm_action="close_turn",
        next_node="root",
        reply_text=(
            "dạ em cảm ơn anh nhiều ạ, khi nào cần hỗ trợ thêm anh cứ gọi lại cho bên em nhé"
        ),
        audio_filename="12_ket_thuc.mp3",
        criteria="The speaker says thank you, goodbye, or confirms no further questions.",
    ),
}

ALL_TREE_BRANCHES: dict[str, ScenarioBranch] = {
    **SCENARIO_BRANCHES,
    **FOLLOWUP_BRANCHES,
}


def _build_decision_questions(branches: dict[str, ScenarioBranch], context_hint: str) -> dict[str, dict[str, Any]]:
    return {
        "is_joking_or_prank": {
            "type": "noul",
            "instructions": (
                "Evaluate the meaning of what the speaker says in Vietnamese. "
                "Are they joking, trolling, laughing, saying they won't actually buy, "
                "or asking for impossible/absurd things (dinosaurs, spaceships, millions of items, fake cartoon names)?"
            ),
            "criteria": {
                "true_description": (
                    "The speaker says they are joking ('nói đùa', 'giỡn thôi', 'cho vui', 'haha'), "
                    "uses an obvious fictional/superhero name, or asks for absurd/impossible items or quantities."
                ),
                "false_description": (
                    "The speaker gives realistic Vietnamese customer details (name, phone number, address), "
                    "asks a real product/shipping/warranty question, or places a realistic order."
                ),
            },
        },
        "is_serious_crm": {
            "type": "noul",
            "instructions": "Is this a genuine, realistic customer inquiry, order, QA question, or real contact info?",
            "criteria": {
                "true_description": "Realistic customer speech, normal Vietnamese name/phone/address, or valid QA question.",
                "false_description": "Joking, trolling, absurd items/quantities, fake superhero name, or gibberish.",
            },
        },
        "scenario": {
            "type": "choice",
            "instructions": (
                f"{context_hint} Which branch fits best? "
                "If the speaker is joking, trolling, absurd, or off-topic, choose 'other'."
            ),
            "criteria": {
                **{k: branch.criteria for k, branch in branches.items()},
                "other": (
                    "Joking, trolling, prank, laughter, absurd/impossible items, or off-topic."
                ),
            },
        },
        "urgency_score": {
            "type": "score",
            "instructions": "How urgent is this serious customer utterance?",
            "criteria": [
                "Routine inquiry or casual browsing.",
                "Ready to buy, giving contact details, or needs prompt assistance.",
                "Urgent complaint, broken item, or demanding immediate escalation.",
            ],
        },
    }


TREE_DECISION_QUESTIONS = _build_decision_questions(
    SCENARIO_BRANCHES,
    "The customer is at the root CRM greeting.",
)

FOLLOWUP_DECISION_QUESTIONS = _build_decision_questions(
    FOLLOWUP_BRANCHES,
    "The customer is already inside an active CRM branch and either asking a follow-up QA question or providing their name/phone/details.",
)


@dataclass(frozen=True)
class CRMTreeFields:
    """CRM action fields; ALL fields MUST be None (null) when joking/non-serious."""

    scenario: str | None
    intent: str | None
    department: str | None
    crm_action: str | None
    urgency_level: str | None
    urgency_score: float | None
    next_node: str | None
    reply_text: str | None
    reply_audio_url: str | None


NULL_CRM_FIELDS = CRMTreeFields(
    scenario=None,
    intent=None,
    department=None,
    crm_action=None,
    urgency_level=None,
    urgency_score=None,
    next_node=None,
    reply_text=None,
    reply_audio_url=None,
)


@dataclass(frozen=True)
class TreeDecisionResult:
    """Complete result from evaluating audio against the CRM decision tree."""

    status: str
    is_joke_or_non_serious: bool
    fields: CRMTreeFields
    diagnostics: dict[str, Any]
    usage: dict[str, Any]
    transport: str
    current_node: str = "root"
    extracted_customer: dict[str, Any] | None = None
    saved_customer: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-ready dict preserving None -> null across all fields."""
        return {
            "status": self.status,
            "is_joke_or_non_serious": self.is_joke_or_non_serious,
            "current_node": self.current_node,
            "fields": asdict(self.fields),
            "extracted_customer": self.extracted_customer,
            "saved_customer": self.saved_customer,
            "diagnostics": self.diagnostics,
            "usage": self.usage,
            "transport": self.transport,
        }


def _map_urgency_level(score_answer: Any) -> tuple[str, float]:
    score_val = float(getattr(score_answer, "score", 0.0) or 0.0)
    probs = getattr(score_answer, "probabilities", None) or {}
    if probs:
        top_idx = max(probs, key=probs.get)
    else:
        top_idx = str(min(2, max(0, round(score_val))))
    labels = {"0": "normal", "1": "high", "2": "urgent"}
    return labels.get(str(top_idx), "normal"), round(score_val, 3)


def build_tree_result(
    response: Any,
    joke_threshold: float = 0.50,
    serious_threshold: float = 0.50,
    min_choice_confidence: float = 0.45,
    current_node: str = "root",
    branches: dict[str, ScenarioBranch] | None = None,
) -> TreeDecisionResult:
    """Apply strict null-on-joke guardrails to a raw Decisions API response."""
    active_branches = branches or (
        SCENARIO_BRANCHES if current_node == "root" else FOLLOWUP_BRANCHES
    )
    answers = response.answers
    joke_ans = answers["is_joking_or_prank"]
    serious_ans = answers["is_serious_crm"]
    choice_ans = answers["scenario"]
    urgency_ans = answers.get("urgency_score")

    joke_prob = float(joke_ans.noul if joke_ans.noul is not None else 0.0)
    serious_prob = float(serious_ans.noul if serious_ans.noul is not None else 0.0)
    raw_choice = str(choice_ans.choice or "other")
    choice_conf = float(choice_ans.confidence or 0.0)

    null_reasons: list[str] = []
    is_joke = False
    if joke_prob >= joke_threshold:
        is_joke = True
        null_reasons.append(f"is_joking_or_prank={joke_prob:.3f} >= {joke_threshold:.2f}")
    if serious_prob < serious_threshold:
        is_joke = True
        null_reasons.append(f"is_serious_crm={serious_prob:.3f} < {serious_threshold:.2f}")
    if raw_choice == "other" or raw_choice not in active_branches:
        null_reasons.append(f"scenario_choice='{raw_choice}'")
    if choice_conf < min_choice_confidence:
        null_reasons.append(
            f"choice_confidence={choice_conf:.3f} < {min_choice_confidence:.2f}"
        )

    diagnostics: dict[str, Any] = {
        "is_joking_or_prank": round(joke_prob, 4),
        "is_serious_crm": round(serious_prob, 4),
        "raw_choice": raw_choice,
        "raw_choice_confidence": round(choice_conf, 4),
        "raw_choice_probabilities": choice_ans.probabilities or {},
        "joke_threshold": joke_threshold,
        "serious_threshold": serious_threshold,
        "evaluated_node": current_node,
        "null_reason": "; ".join(null_reasons) if null_reasons else None,
    }

    if null_reasons:
        status = "NULL_JOKE_DETECTED" if is_joke else "NULL_OUT_OF_SCOPE"
        return TreeDecisionResult(
            status=status,
            is_joke_or_non_serious=True,
            fields=NULL_CRM_FIELDS,
            diagnostics=diagnostics,
            usage=response.usage,
            transport=response.transport,
            current_node=current_node,
        )

    branch = active_branches[raw_choice]
    resolved_next = current_node if branch.next_node == "stay" else branch.next_node
    urgency_level, urgency_val = _map_urgency_level(urgency_ans)
    fields = CRMTreeFields(
        scenario=branch.scenario,
        intent=branch.intent,
        department=branch.department,
        crm_action=branch.crm_action,
        urgency_level=urgency_level,
        urgency_score=urgency_val,
        next_node=resolved_next,
        reply_text=branch.reply_text,
        reply_audio_url=f"/audio/{branch.audio_filename}",
    )
    return TreeDecisionResult(
        status="MATCHED_BRANCH",
        is_joke_or_non_serious=False,
        fields=fields,
        diagnostics=diagnostics,
        usage=response.usage,
        transport=response.transport,
        current_node=current_node,
    )


def evaluate_tree_audio_bytes(
    audio_bytes: bytes,
    mime_type: str,
    client: GeminiDecisionClient,
    joke_threshold: float = 0.50,
    serious_threshold: float = 0.50,
    current_node: str = "root",
    config: CRMConfig | None = None,
    db_path: Path = CUSTOMERS_DB_PATH,
) -> TreeDecisionResult:
    """Evaluate audio on the active tree node; invoke Gemini 3.1 Flash-Lite when customer info is given."""
    is_root = current_node == "root"
    questions = TREE_DECISION_QUESTIONS if is_root else FOLLOWUP_DECISION_QUESTIONS
    branches = SCENARIO_BRANCHES if is_root else FOLLOWUP_BRANCHES

    response = client.create_audio_bytes_decision(audio_bytes, mime_type, questions)
    result = build_tree_result(
        response,
        joke_threshold=joke_threshold,
        serious_threshold=serious_threshold,
        current_node=current_node,
        branches=branches,
    )

    if (
        not result.is_joke_or_non_serious
        and result.fields.scenario == "provide_customer_info"
    ):
        active_config = config or client.config
        extracted: ExtractedCustomerInfo = extract_customer_from_audio_bytes(
            audio_bytes=audio_bytes,
            mime_type=mime_type,
            client=client,
            config=active_config,
        )
        saved_dict: dict[str, Any] | None = None
        if extracted.has_contact_info() or extracted.product_note:
            saved: CustomerRecord = insert_customer(
                customer_name=extracted.customer_name,
                phone=extracted.phone,
                address=extracted.address,
                product_note=extracted.product_note,
                source_branch=current_node,
                transcript=extracted.transcript,
                extractor_model=extracted.model,
                db_path=db_path,
            )
            saved_dict = saved.to_dict()

        return TreeDecisionResult(
            status="CUSTOMER_RECORDED" if saved_dict else "MATCHED_BRANCH",
            is_joke_or_non_serious=False,
            fields=result.fields,
            diagnostics=result.diagnostics,
            usage=result.usage,
            transport=result.transport,
            current_node=current_node,
            extracted_customer=extracted.to_dict(),
            saved_customer=saved_dict,
        )

    return result


def evaluate_tree_audio_file(
    audio_path: Path,
    client: GeminiDecisionClient,
    joke_threshold: float = 0.50,
    serious_threshold: float = 0.50,
    current_node: str = "root",
    config: CRMConfig | None = None,
    db_path: Path = CUSTOMERS_DB_PATH,
) -> TreeDecisionResult:
    """Evaluate a local audio file against the CRM decision tree + System 2 extraction."""
    resolved = Path(audio_path)
    if not resolved.is_file():
        raise FileNotFoundError(f"Audio file not found: {resolved}")
    return evaluate_tree_audio_bytes(
        audio_bytes=resolved.read_bytes(),
        mime_type=infer_audio_mime_type(resolved),
        client=client,
        joke_threshold=joke_threshold,
        serious_threshold=serious_threshold,
        current_node=current_node,
        config=config,
        db_path=db_path,
    )


def get_scenario_tree_manifest() -> dict[str, list[dict[str, str]]]:
    """Return UI-friendly metadata describing both root and follow-up tree branches."""
    def _serialize_map(src: dict[str, ScenarioBranch]) -> list[dict[str, str]]:
        return [
            {
                "scenario": b.scenario,
                "intent": b.intent,
                "department": b.department,
                "crm_action": b.crm_action,
                "next_node": b.next_node,
                "reply_text": b.reply_text,
                "audio_path": str(AUDIO_DIR / b.audio_filename),
                "criteria": b.criteria,
            }
            for b in src.values()
        ]

    return {
        "root_branches": _serialize_map(SCENARIO_BRANCHES),
        "followup_branches": _serialize_map(FOLLOWUP_BRANCHES),
    }

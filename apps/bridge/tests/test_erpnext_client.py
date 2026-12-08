"""What the bridge sends to ERPNext for a Lead, with ERPNext faked."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

import erpnext_client
from config import BridgeConfig
from erpnext_client import ERPNextClient


def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, existing: dict | None = None, refuse_email: int = 0, **fields):
    saved: list[tuple[str, dict]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET":
            if path.endswith("/Lead"):
                return httpx.Response(200, json={"data": [{"name": "L1"}] if existing is not None else []})
            return httpx.Response(200, json={"data": existing})
        body = json.loads(request.content)
        if path.endswith("/Comment"):
            return httpx.Response(200, json={"data": {}})
        saved.append((request.method, body))
        if refuse_email and "email_id" in body:
            return httpx.Response(refuse_email, json={})
        return httpx.Response(200, json={"data": {"name": "L1"}})

    real = httpx.AsyncClient
    monkeypatch.setattr(erpnext_client.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handle), **kw))
    config = BridgeConfig(
        openai_base_url="x", openai_api_key="x", openai_model="x", erpnext_url="http://erp", erpnext_api_key="k",
        erpnext_api_secret="s", chatwoot_url="x", chatwoot_api_token="x", chatwoot_account_id=3,
        db_path=tmp_path / "e.db", erpnext_company="Cong Ty Mau",
    )
    args = {"conversation_id": "9", "channel": "Telegram", "customer_name": None, "phone": "0909123456", "product_note": None}
    lead = asyncio.run(ERPNextClient(config).create_or_update_lead(**{**args, **fields}))
    return lead, saved


def test_new_lead_gets_company_and_email_in_their_own_fields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lead, saved = run(tmp_path, monkeypatch, company_name=" Penta  AI ", email="A@Penta.vn")
    assert lead == "L1" and saved[0][0] == "POST"
    assert saved[0][1]["company_name"] == "Penta AI" and saved[0][1]["email_id"] == "a@penta.vn"
    assert saved[0][1]["company"] == "Cong Ty Mau"


def test_what_staff_already_filled_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, saved = run(tmp_path, monkeypatch, existing={"company_name": "Penta AI JSC", "email_id": None}, company_name="penta", email="a@penta.vn")
    assert saved[0][0] == "PUT" and "company_name" not in saved[0][1] and saved[0][1]["email_id"] == "a@penta.vn"


@pytest.mark.parametrize("status", [409, 417])
def test_refused_email_does_not_lose_the_customer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    lead, saved = run(tmp_path, monkeypatch, refuse_email=status, company_name="Penta AI", email="a@penta.vn")
    assert lead == "L1" and len(saved) == 2
    assert "email_id" not in saved[1][1] and saved[1][1]["company_name"] == "Penta AI"


def test_bad_email_and_our_own_name_are_left_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, saved = run(tmp_path, monkeypatch, company_name="Cong ty mau", email="a@ b")
    assert "company_name" not in saved[0][1] and "email_id" not in saved[0][1]

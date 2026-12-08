"""Async REST client for ERPNext v16 (Lead, Comment, Item, Item Price)."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from config import BridgeConfig
from phone_utils import normalize_phone, phone_variants


EMAIL_ADDRESS = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")


class ERPNextClient:
    """Thin client using Bot API Key:Secret with least-privilege permissions."""

    def __init__(self, config: BridgeConfig) -> None:
        self.config = config
        self.base_url = config.erpnext_url
        self.headers = {
            "Authorization": f"token {config.erpnext_api_key}:{config.erpnext_api_secret}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def ping(self) -> bool:
        """Return True if ERPNext responds pong."""
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.get(f"{self.base_url}/api/method/ping")
            return r.status_code == 200 and r.json().get("message") == "pong"

    async def get_catalog_summary(self, limit: int = 10) -> str:
        """Fetch active selling items & prices for prompt grounding."""
        if not self.config.erpnext_api_key or not self.config.erpnext_api_secret:
            return "Chưa cấu hình token ERPNext."
        async with httpx.AsyncClient(timeout=10.0, headers=self.headers) as client:
            items_res = await client.get(
                f"{self.base_url}/api/resource/Item",
                params={
                    "fields": json.dumps(["item_code", "item_name", "stock_uom"]),
                    "limit_page_length": limit,
                },
            )
            if items_res.status_code != 200:
                return "Chưa đọc được danh mục Item."
            items = items_res.json().get("data", [])
            if not items:
                return "ERPNext hiện chưa khai báo sản phẩm (Item) nào."

            prices_res = await client.get(
                f"{self.base_url}/api/resource/Item Price",
                params={
                    "fields": json.dumps(["item_code", "price_list_rate", "currency"]),
                    "filters": json.dumps([["selling", "=", 1]]),
                    "limit_page_length": limit * 2,
                },
            )
            price_map: dict[str, str] = {}
            if prices_res.status_code == 200:
                for p in prices_res.json().get("data", []):
                    price_map[p["item_code"]] = (
                        f"{p.get('price_list_rate', 0):,.0f} {p.get('currency', 'VND')}"
                    )

            lines = []
            for it in items:
                code = it.get("item_code", "")
                name = it.get("item_name", code)
                price_str = price_map.get(code, "Liên hệ báo giá")
                lines.append(f"- {name} ({code}): {price_str}")
            return "\n".join(lines)

    async def find_lead_by_conversation(self, conversation_id: str) -> str | None:
        """Check if a Lead already exists in ERPNext for this Chatwoot conversation."""
        async with httpx.AsyncClient(timeout=10.0, headers=self.headers) as client:
            r = await client.get(
                f"{self.base_url}/api/resource/Lead",
                params={
                    "fields": json.dumps(["name"]),
                    "filters": json.dumps(
                        [["custom_chatwoot_conversation_id", "=", str(conversation_id)]]
                    ),
                    "limit_page_length": 1,
                },
            )
            if r.status_code == 200:
                data = r.json().get("data", [])
                if data:
                    return data[0]["name"]
        return None

    async def find_lead_by_phone(self, phone: str) -> str | None:
        """Check if a Lead already exists in ERPNext for any variant of `phone`."""
        variants = phone_variants(phone, self.config.default_phone_country_code)
        if not variants:
            return None
        base_filters: list[Any] = []
        if self.config.erpnext_company:
            base_filters.append(["company", "=", self.config.erpnext_company])

        async with httpx.AsyncClient(timeout=10.0, headers=self.headers) as client:
            params: dict[str, str] = {
                "fields": json.dumps(["name"]),
                "or_filters": json.dumps([["mobile_no", "in", variants], ["phone", "in", variants]]),
                "limit_page_length": "1",
            }
            if base_filters:
                params["filters"] = json.dumps(base_filters)
            r = await client.get(f"{self.base_url}/api/resource/Lead", params=params)
            if r.status_code == 200:
                data = r.json().get("data", [])
                if data:
                    return data[0]["name"]
                return None

            # Fallback if ERPNext restricts or_filters for the bot role
            for field in ("mobile_no", "phone"):
                r = await client.get(
                    f"{self.base_url}/api/resource/Lead",
                    params={
                        "fields": json.dumps(["name"]),
                        "filters": json.dumps([*base_filters, [field, "in", variants]]),
                        "limit_page_length": "1",
                    },
                )
                if r.status_code == 200:
                    data = r.json().get("data", [])
                    if data:
                        return data[0]["name"]
        return None

    async def create_or_update_lead(
        self,
        *,
        conversation_id: str,
        channel: str,
        customer_name: str | None,
        phone: str | None,
        product_note: str | None,
        address: str | None = None,
        company_name: str | None = None,
        email: str | None = None,
    ) -> str:
        """Create a new Lead in ERPNext or update/merge existing mapped Lead."""
        existing = await self.find_lead_by_conversation(conversation_id)
        matched_by_phone = False
        if not existing and phone:
            existing = await self.find_lead_by_phone(phone)
            matched_by_phone = bool(existing)

        norm_phone = normalize_phone(phone, self.config.default_phone_country_code) or phone

        payload: dict[str, Any] = {}
        if not matched_by_phone:
            payload["custom_chatwoot_conversation_id"] = str(conversation_id)
            payload["custom_chatwoot_channel"] = (
                channel if channel in ("Telegram", "WhatsApp", "Facebook", "Web") else "Web"
            )
            payload["utm_source"] = channel if channel in ("Telegram", "WhatsApp", "Facebook") else "Website"
        if self.config.erpnext_company:
            payload["company"] = self.config.erpnext_company
        if customer_name:
            payload["first_name"] = customer_name
        elif not existing:
            payload["first_name"] = f"Khách {channel} #{conversation_id}"
        if norm_phone and not matched_by_phone:
            payload["mobile_no"] = norm_phone
            payload["phone"] = norm_phone
        if address:
            payload["city"] = address

        async with httpx.AsyncClient(timeout=12.0, headers=self.headers) as client:
            extra = self._customer_fields(company_name, email)
            if existing and (extra or matched_by_phone):
                # staff may have corrected these by hand: only fill what is still empty
                r = await client.get(f"{self.base_url}/api/resource/Lead/{existing}")
                r.raise_for_status()
                current = r.json().get("data", {})
                extra = {k: v for k, v in extra.items() if not current.get(k)}
                if matched_by_phone:
                    if current.get("first_name") and not str(current["first_name"]).startswith("Khách "):
                        payload.pop("first_name", None)
                    if norm_phone:
                        if not current.get("mobile_no"):
                            payload["mobile_no"] = norm_phone
                        if not current.get("phone"):
                            payload["phone"] = norm_phone

            async def save(body: dict[str, Any]) -> httpx.Response:
                if existing:
                    return await client.put(f"{self.base_url}/api/resource/Lead/{existing}", json=body)
                return await client.post(f"{self.base_url}/api/resource/Lead", json=body)

            r = await save({**payload, **extra})
            # ERPNext refuses the whole Lead over an email another Lead already has (409) or
            # one it finds invalid (417). The customer matters more: save without it.
            if r.status_code in (409, 417) and "email_id" in extra:
                extra.pop("email_id")
                r = await save({**payload, **extra})
            r.raise_for_status()
            lead_id = existing or r.json()["data"]["name"]

            if product_note:
                await self.add_lead_comment(
                    lead_id,
                    f"[{channel} #{conversation_id}] Nhu cầu khách hàng: {product_note}",
                    client=client,
                )
            return lead_id

    def _customer_fields(self, company_name: str | None, email: str | None) -> dict[str, str]:
        fields: dict[str, str] = {}
        name = " ".join((company_name or "").split())[:140]
        # the customer may mention us: our own name is not their company
        own = self.config.erpnext_company.split("(")[0].strip().lower()
        if name and not (own and own in name.lower()):
            fields["company_name"] = name
        address = (email or "").strip().lower()
        if EMAIL_ADDRESS.fullmatch(address):
            fields["email_id"] = address
        return fields

    async def count_new_leads(self, hours: int, offset_hours: int = 7) -> int:
        """Leads of the configured company created in the last `hours` (ERPNext stores local time)."""
        since = (datetime.now(timezone(timedelta(hours=offset_hours))) - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")
        filters: list = [["creation", ">=", since]]
        if self.config.erpnext_company:
            filters.append(["company", "=", self.config.erpnext_company])
        async with httpx.AsyncClient(timeout=12.0, headers=self.headers) as client:
            r = await client.get(
                f"{self.base_url}/api/resource/Lead",
                params={"fields": json.dumps(["name"]), "filters": json.dumps(filters), "limit_page_length": 500},
            )
            r.raise_for_status()
            return len(r.json().get("data", []))

    async def tag_lead(self, lead_id: str, tags: list[str]) -> None:
        """Mirror conversation labels onto the Lead as ERPNext tags."""
        async with httpx.AsyncClient(timeout=12.0, headers=self.headers) as client:
            for tag in tags:
                r = await client.post(
                    f"{self.base_url}/api/method/frappe.desk.doctype.tag.tag.add_tag",
                    json={"tag": tag, "dt": "Lead", "dn": lead_id},
                )
                r.raise_for_status()

    async def add_lead_comment(
        self,
        lead_id: str,
        content: str,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        """Append an auditable note/comment onto an ERPNext Lead."""
        body = {
            "comment_type": "Comment",
            "reference_doctype": "Lead",
            "reference_name": lead_id,
            "content": content,
        }
        if client is not None:
            r = await client.post(f"{self.base_url}/api/resource/Comment", json=body)
            r.raise_for_status()
            return
        async with httpx.AsyncClient(timeout=10.0, headers=self.headers) as owned:
            r = await owned.post(f"{self.base_url}/api/resource/Comment", json=body)
            r.raise_for_status()

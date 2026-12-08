"""Async REST client for Chatwoot (reply, private note, status handoff, contact attributes)."""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlparse, urlunparse

import httpx

from config import BridgeConfig
from phone_utils import is_valid_e164

log = logging.getLogger("bridge.chatwoot")


class ChatwootClient:
    """Interact with Chatwoot Application API using User API Access Token."""

    def __init__(self, config: BridgeConfig) -> None:
        self.config = config
        self.base_url = config.chatwoot_url
        self.account_id = config.chatwoot_account_id
        self.headers = {
            "api_access_token": config.chatwoot_api_token,
            "Content-Type": "application/json",
        }

    @property
    def is_configured(self) -> bool:
        return bool(self.config.chatwoot_api_token)

    @property
    def voice_inbox_configured(self) -> bool:
        return bool(self.config.voice_inbox_identifier)

    async def send_message(
        self,
        conversation_id: int | str,
        content: str,
        *,
        private: bool = False,
    ) -> dict[str, Any] | None:
        """Send a public reply or internal Sales private note to a conversation."""
        if not self.is_configured or not content:
            return None
        url = (
            f"{self.base_url}/api/v1/accounts/{self.account_id}"
            f"/conversations/{conversation_id}/messages"
        )
        payload = {
            "content": content,
            "message_type": "outgoing",
            "private": private,
        }
        async with httpx.AsyncClient(timeout=10.0, headers=self.headers) as client:
            r = await client.post(url, json=payload)
            r.raise_for_status()
            return r.json()

    async def toggle_status(
        self, conversation_id: int | str, status: str = "open"
    ) -> dict[str, Any] | None:
        """Switch conversation status (e.g. 'open' to hand off from Bot to Human Sales)."""
        if not self.is_configured:
            return None
        url = (
            f"{self.base_url}/api/v1/accounts/{self.account_id}"
            f"/conversations/{conversation_id}/toggle_status"
        )
        async with httpx.AsyncClient(timeout=10.0, headers=self.headers) as client:
            r = await client.post(url, json={"status": status})
            r.raise_for_status()
            return r.json()

    async def add_labels(self, conversation_id: int | str, merge) -> list[str]:
        """Read the conversation's labels, apply `merge` and save. The API replaces the whole list."""
        url = f"{self.base_url}/api/v1/accounts/{self.account_id}/conversations/{conversation_id}/labels"
        async with httpx.AsyncClient(timeout=10.0, headers=self.headers) as client:
            r = await client.get(url)
            r.raise_for_status()
            current = r.json().get("payload", [])
            wanted = merge(current)
            if wanted != current:
                r = await client.post(url, json={"labels": wanted})
                r.raise_for_status()
        return wanted

    async def set_priority(self, conversation_id: int | str, priority: str) -> None:
        url = f"{self.base_url}/api/v1/accounts/{self.account_id}/conversations/{conversation_id}/toggle_priority"
        async with httpx.AsyncClient(timeout=10.0, headers=self.headers) as client:
            r = await client.post(url, json={"priority": priority})
            r.raise_for_status()

    async def update_contact_erpnext_link(
        self,
        contact_id: int | str,
        erpnext_lead_id: str,
        erpnext_url: str,
    ) -> dict[str, Any] | None:
        """Attach ERPNext Lead ID and direct URL onto Chatwoot Contact custom_attributes."""
        if not self.is_configured or not contact_id:
            return None
        url = f"{self.base_url}/api/v1/accounts/{self.account_id}/contacts/{contact_id}"
        payload = {
            "custom_attributes": {
                "erpnext_lead_id": erpnext_lead_id,
                "erpnext_lead_url": f"{erpnext_url}/app/lead/{erpnext_lead_id}",
            }
        }
        async with httpx.AsyncClient(timeout=10.0, headers=self.headers) as client:
            r = await client.put(url, json=payload)
            r.raise_for_status()
            return r.json()

    async def set_conversation_custom_attributes(
        self,
        conversation_id: int | str,
        custom_attributes: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Attach custom attributes to a conversation (permitted for AgentBot tokens)."""
        if not self.is_configured or not custom_attributes:
            return None
        url = (
            f"{self.base_url}/api/v1/accounts/{self.account_id}"
            f"/conversations/{conversation_id}/custom_attributes"
        )
        async with httpx.AsyncClient(timeout=10.0, headers=self.headers) as client:
            r = await client.post(url, json={"custom_attributes": custom_attributes})
            r.raise_for_status()
            return r.json()

    # ------------------------------------------------------------------
    # Public Client API for Channel::Api ("Web Voice")
    # ------------------------------------------------------------------

    def _public_base(self) -> str:
        return f"{self.base_url}/public/api/v1/inboxes/{self.config.voice_inbox_identifier}"

    async def create_voice_contact(
        self,
        *,
        source_id: str,
        name: str | None = None,
        phone_number: str | None = None,
        custom_attributes: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if not self.voice_inbox_configured:
            return None
        payload: dict[str, Any] = {"source_id": source_id}
        if name:
            payload["name"] = name
        if is_valid_e164(phone_number):
            payload["phone_number"] = phone_number
        if custom_attributes:
            payload["custom_attributes"] = custom_attributes
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.post(f"{self._public_base()}/contacts", json=payload)
            r.raise_for_status()
            return r.json()

    async def create_voice_conversation(
        self,
        source_id: str,
        *,
        custom_attributes: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if not self.voice_inbox_configured:
            return None
        payload: dict[str, Any] = {}
        if custom_attributes:
            payload["custom_attributes"] = custom_attributes
        url = f"{self._public_base()}/contacts/{source_id}/conversations"
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.post(url, json=payload)
            r.raise_for_status()
            return r.json()

    async def send_voice_incoming(
        self,
        source_id: str,
        conversation_id: int | str,
        content: str,
        *,
        audio_bytes: bytes | None = None,
        filename: str = "voice.webm",
        mime_type: str = "audio/webm",
    ) -> dict[str, Any] | None:
        if not self.voice_inbox_configured:
            return None
        url = f"{self._public_base()}/contacts/{source_id}/conversations/{conversation_id}/messages"
        async with httpx.AsyncClient(timeout=15.0) as client:
            if audio_bytes:
                r = await client.post(
                    url,
                    data={"content": content},
                    files=[("attachments[]", (filename, audio_bytes, mime_type))],
                )
            else:
                r = await client.post(url, json={"content": content})
            r.raise_for_status()
            return r.json()

    async def download_attachment(
        self,
        data_url: str,
        *,
        max_bytes: int = 5 * 1024 * 1024,
    ) -> tuple[bytes, str] | None:
        """Download an attachment hosted on this Chatwoot instance (blocks arbitrary SSRF hosts)."""
        if not data_url:
            return None
        parsed = urlparse(data_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return None

        allowed_hosts = {"localhost", "127.0.0.1", "host.docker.internal"}
        for origin in (self.base_url, self.config.public_chatwoot_url):
            host = urlparse(origin).hostname
            if host:
                allowed_hosts.add(host.lower())

        if parsed.hostname.lower() not in allowed_hosts:
            log.warning("Refused attachment download from untrusted host %s", parsed.hostname)
            return None

        internal = urlparse(self.base_url)
        target_url = urlunparse(parsed._replace(scheme=internal.scheme, netloc=internal.netloc))
        try:
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
                r = await client.get(target_url, headers={"api_access_token": self.config.chatwoot_api_token})
                r.raise_for_status()
                if len(r.content) > max_bytes:
                    log.warning("Attachment exceeded %d bytes", max_bytes)
                    return None
                ctype = (r.headers.get("content-type") or "audio/ogg").split(";")[0].strip().lower()
                return r.content, ctype
        except Exception as exc:
            log.warning("Failed to download Chatwoot attachment: %s", type(exc).__name__)
            return None

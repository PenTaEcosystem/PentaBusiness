"""Single Sign-On helpers for launching Chatwoot and Mattermost directly from ERPNext."""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlparse, urlunparse

import frappe
import requests

ALLOWED_CHATWOOT_ROLES = frozenset({
    "System Manager",
    "Sales User",
    "Sales Manager",
    "Support Team",
    "HR Manager",
})

ADMIN_CHATWOOT_ROLES = frozenset({
    "System Manager",
    "HR Manager",
    "Sales Manager",
})


def _resolve_chatwoot_identity(user: str, user_roles: set[str]) -> tuple[str, str, bool]:
    """Map the current Frappe session user to Chatwoot email, display name, and admin flag."""
    if user == "Administrator":
        admin_email = (frappe.conf.get("penta_chatwoot_admin_email") or "admin@example.com").strip().lower()
        full_name = frappe.db.get_value("User", admin_email, "full_name") or "Administrator"
        return admin_email, full_name, True

    user_doc = frappe.get_cached_doc("User", user)
    email = (user_doc.email or user).strip().lower()
    full_name = user_doc.full_name or user_doc.first_name or email.split("@", 1)[0]
    is_admin = bool(user_roles & ADMIN_CHATWOOT_ROLES)
    return email, full_name, is_admin


def build_chatwoot_sso_url(conversation_id: str | int | None = None) -> str:
    """Provision/sync the user in Chatwoot via Platform API and return a one-time SSO login URL."""
    user = frappe.session.user
    if not user or user == "Guest":
        frappe.throw("Vui lòng đăng nhập ERPNext trước khi mở Chatwoot.", frappe.AuthenticationError)

    user_roles = set(frappe.get_roles(user))
    if not (user_roles & ALLOWED_CHATWOOT_ROLES):
        frappe.throw("Tài khoản của bạn chưa được cấp quyền truy cập Chatwoot.", frappe.PermissionError)

    platform_token = (frappe.conf.get("penta_chatwoot_platform_token") or "").strip()
    if not platform_token:
        frappe.throw("Chưa cấu hình penta_chatwoot_platform_token trong site_config.json.")

    internal_url = (frappe.conf.get("penta_chatwoot_internal_url") or "http://host.docker.internal:3000").rstrip("/")
    public_url = (frappe.conf.get("penta_chatwoot_url") or "http://localhost:3000").rstrip("/")
    account_id = int(frappe.conf.get("penta_chatwoot_account_id") or 3)

    email, full_name, is_admin = _resolve_chatwoot_identity(user, user_roles)
    headers = {
        "api_access_token": platform_token,
        "Content-Type": "application/json",
    }

    create_resp = requests.post(
        f"{internal_url}/platform/api/v1/users",
        headers=headers,
        json={
            "name": full_name,
            "email": email,
            "custom_attributes": {"erpnext_user": user},
        },
        timeout=10,
    )
    if create_resp.status_code >= 400:
        frappe.throw(f"Chatwoot Platform API từ chối đồng bộ người dùng (HTTP {create_resp.status_code}).")

    cw_user_id = create_resp.json().get("id")
    if not cw_user_id:
        frappe.throw("Chatwoot Platform API không trả về user id hợp lệ.")

    role_resp = requests.post(
        f"{internal_url}/platform/api/v1/accounts/{account_id}/account_users",
        headers=headers,
        json={
            "user_id": cw_user_id,
            "role": "administrator" if is_admin else "agent",
        },
        timeout=10,
    )
    if role_resp.status_code >= 400:
        frappe.throw(f"Không thể cập nhật quyền tài khoản Chatwoot (HTTP {role_resp.status_code}).")

    login_resp = requests.get(
        f"{internal_url}/platform/api/v1/users/{cw_user_id}/login",
        headers=headers,
        timeout=10,
    )
    if login_resp.status_code >= 400:
        frappe.throw(f"Không thể lấy liên kết SSO Chatwoot (HTTP {login_resp.status_code}).")

    raw_url = login_resp.json().get("url") or ""
    if not raw_url:
        frappe.throw("Chatwoot không trả về liên kết SSO.")

    parsed_raw = urlparse(raw_url)
    parsed_pub = urlparse(public_url)
    query_params = dict(parse_qsl(parsed_raw.query, keep_blank_values=True))
    query_params["ssoAccountId"] = str(account_id)
    if conversation_id:
        query_params["ssoConversationId"] = str(conversation_id)

    return urlunparse((
        parsed_pub.scheme or parsed_raw.scheme,
        parsed_pub.netloc or parsed_raw.netloc,
        parsed_raw.path or "/app/login",
        "",
        urlencode(query_params),
        "",
    ))


@frappe.whitelist()
def open_chatwoot(conversation_id: str | None = None) -> dict[str, str]:
    """Return a one-time Chatwoot SSO redirect URL for the current authenticated ERPNext user."""
    return {"url": build_chatwoot_sso_url(conversation_id=conversation_id)}


ALLOWED_MATTERMOST_ROLES = frozenset({
    "Employee",
    "Employee Self Service",
    "System Manager",
    "HR Manager",
    "HR User",
    "Sales User",
    "Sales Manager",
    "Support Team",
    "Stock User",
    "Accounts User",
    "Accounts Manager",
})


def _derive_mattermost_password(secret: str, email: str) -> str:
    digest = hmac.new(
        secret.encode("utf-8"),
        email.strip().lower().encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:24]
    # prefix keeps Mattermost's password rules happy; set penta_mattermost_password_prefix to keep old accounts working
    prefix = (frappe.conf.get("penta_mattermost_password_prefix") or "Pb!9A").strip() or "Pb!9A"
    return f"{prefix}{digest}"


def _sanitize_mm_username(email: str) -> str:
    local = re.sub(r"[^a-z0-9._-]", "_", email.split("@", 1)[0].lower()).strip("._-")
    if not local or not local[0].isalpha():
        local = "u_" + (local or "staff")
    return local[:22]


def _resolve_mattermost_identity(user: str) -> tuple[str, str]:
    if user == "Administrator":
        admin_email = (frappe.conf.get("penta_mattermost_admin_email") or "admin@example.com").strip().lower()
        full_name = frappe.db.get_value("User", admin_email, "full_name") or "Administrator"
        return admin_email, full_name

    user_doc = frappe.get_cached_doc("User", user)
    email = (user_doc.email or user).strip().lower()
    full_name = user_doc.full_name or user_doc.first_name or email.split("@", 1)[0]
    return email, full_name


def create_mattermost_sso_session(channel: str = "town-square") -> dict[str, Any]:
    """Ensure the authenticated ERPNext staff member exists in Mattermost and create a session."""
    user = frappe.session.user
    if not user or user == "Guest":
        frappe.throw("Vui lòng đăng nhập ERPNext trước khi mở Chat Nội bộ.", frappe.AuthenticationError)

    user_roles = set(frappe.get_roles(user))
    if not (user_roles & ALLOWED_MATTERMOST_ROLES):
        frappe.throw("Tài khoản của bạn chưa được cấp quyền truy cập Chat Nội bộ.", frappe.PermissionError)

    admin_token = (frappe.conf.get("penta_mattermost_admin_token") or "").strip()
    sso_secret = (frappe.conf.get("penta_mattermost_sso_secret") or "").strip()
    if not admin_token or not sso_secret:
        frappe.throw("Chưa cấu hình SSO Mattermost trong site_config.json.")

    internal_url = (frappe.conf.get("penta_mattermost_internal_url") or "http://host.docker.internal:8065/team").rstrip("/")
    public_url = (frappe.conf.get("penta_mattermost_url") or "/team").rstrip("/")
    team_slug = (frappe.conf.get("penta_mattermost_team") or "team").strip() or "team"

    clean_channel = re.sub(r"[^a-z0-9_-]", "", (channel or "town-square").strip().lower()) or "town-square"
    email, full_name = _resolve_mattermost_identity(user)
    managed_pw = _derive_mattermost_password(sso_secret, email)

    admin_headers = {
        "Authorization": f"Bearer {admin_token}",
        "Content-Type": "application/json",
    }

    user_resp = requests.get(
        f"{internal_url}/api/v4/users/email/{quote(email)}",
        headers=admin_headers,
        timeout=10,
    )
    if user_resp.status_code == 404:
        username = _sanitize_mm_username(email)
        create_payload = {
            "email": email,
            "username": username,
            "first_name": full_name,
            "password": managed_pw,
            "locale": "vi",
        }
        create_resp = requests.post(
            f"{internal_url}/api/v4/users",
            headers=admin_headers,
            json=create_payload,
            timeout=10,
        )
        if create_resp.status_code >= 400:
            suffix = hashlib.sha256(email.encode("utf-8")).hexdigest()[:4]
            create_payload["username"] = f"{username[:17]}_{suffix}"
            create_resp = requests.post(
                f"{internal_url}/api/v4/users",
                headers=admin_headers,
                json=create_payload,
                timeout=10,
            )
        if create_resp.status_code >= 400:
            frappe.throw(f"Mattermost từ chối tạo tài khoản nhân viên (HTTP {create_resp.status_code}).")
        mm_user_id = create_resp.json().get("id")

        team_resp = requests.get(
            f"{internal_url}/api/v4/teams/name/{team_slug}",
            headers=admin_headers,
            timeout=10,
        )
        if team_resp.status_code == 200 and mm_user_id:
            team_id = team_resp.json().get("id")
            requests.post(
                f"{internal_url}/api/v4/teams/{team_id}/members",
                headers=admin_headers,
                json={"team_id": team_id, "user_id": mm_user_id},
                timeout=10,
            )
    elif user_resp.status_code == 200:
        mm_user_id = user_resp.json().get("id")
    else:
        frappe.throw(f"Không thể tra cứu tài khoản Mattermost (HTTP {user_resp.status_code}).")

    login_resp = requests.post(
        f"{internal_url}/api/v4/users/login",
        json={"login_id": email, "password": managed_pw},
        timeout=10,
    )
    if login_resp.status_code == 401 and mm_user_id:
        reset_resp = requests.put(
            f"{internal_url}/api/v4/users/{mm_user_id}/password",
            headers=admin_headers,
            json={"new_password": managed_pw},
            timeout=10,
        )
        if reset_resp.status_code < 400:
            login_resp = requests.post(
                f"{internal_url}/api/v4/users/login",
                json={"login_id": email, "password": managed_pw},
                timeout=10,
            )

    if login_resp.status_code >= 400:
        frappe.throw(f"Mattermost từ chối tạo phiên đăng nhập SSO (HTTP {login_resp.status_code}).")

    token = (login_resp.headers.get("Token") or "").strip()
    logged_id = (login_resp.json().get("id") or mm_user_id or "").strip()
    csrf = (login_resp.cookies.get("MMCSRF") or "").strip()
    if not csrf:
        set_cookie_hdr = login_resp.headers.get("Set-Cookie") or ""
        m = re.search(r"MMCSRF=([^;\s,]+)", set_cookie_hdr)
        if m:
            csrf = m.group(1)

    if not token or not logged_id:
        frappe.throw("Mattermost không trả về phiên đăng nhập hợp lệ.")

    return {
        "token": token,
        "user_id": logged_id,
        "csrf": csrf,
        "redirect_url": f"{public_url}/{team_slug}/channels/{clean_channel}",
    }

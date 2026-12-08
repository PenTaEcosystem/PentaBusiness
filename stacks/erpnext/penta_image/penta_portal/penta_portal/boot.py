"""Thêm biểu tượng "AI Flow" và "Chatwoot" vào màn hình ứng dụng của ERPNext.

Chỉ thêm lối vào. Không cấp quyền gì: mỗi nơi vẫn tự kiểm tra đăng nhập và quyền của nó.
Chatwoot là hệ thống riêng, người dùng đăng nhập bằng tài khoản Chatwoot.
"""

from urllib.parse import quote

import frappe


def _icon(background: str, shape: str) -> str:
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        f'<rect width="64" height="64" rx="15" fill="{background}"/>{shape}</svg>'
    )
    return "data:image/svg+xml;charset=utf-8," + quote(svg)


FLOW_ICON = _icon("#6d28d9", '<path d="M35 10 17 36h13l-3 18 20-28H33z" fill="#fff"/>')
CHAT_ICON = _icon(
    "#1f93ff",
    '<path d="M32 15c-11 0-20 7-20 17 0 4 1 7 4 10l-3 9 11-4c3 1 5 2 8 2 11 0 20-7 20-17s-9-17-20-17z" fill="#fff"/>',
)
HRMS_ICON = _icon(
    "#16a34a",
    '<circle cx="26" cy="24" r="6" fill="#fff"/><path d="M15 44c0-6 5-10 11-10s11 4 11 10z" fill="#fff"/><path d="M41 24h10M41 31h10M41 38h7" stroke="#fff" stroke-width="3.5" stroke-linecap="round"/>',
)
MM_ICON = _icon(
    "#0f766e",
    '<path d="M18 18h28a4 4 0 0 1 4 4v18a4 4 0 0 1-4 4H28l-9 7v-7h-1a4 4 0 0 1-4-4V22a4 4 0 0 1 4-4z" fill="#fff"/><circle cx="25" cy="31" r="2.6" fill="#0f766e"/><circle cx="32" cy="31" r="2.6" fill="#0f766e"/><circle cx="39" cy="31" r="2.6" fill="#0f766e"/>',
)


def tiles() -> list[dict]:
    return [
        {"app_name": "penta_ai_flow", "app_title": "AI Flow", "app_route": "/flow", "app_logo_url": FLOW_ICON,
         "sequence_id": 20, "roles": {"Flow User", "System Manager"}},
        {"app_name": "penta_chatwoot", "app_title": "Chatwoot", "app_route": "/chatwoot_sso", "app_logo_url": CHAT_ICON,
         "sequence_id": 21, "roles": {"Support Team", "Sales User", "Sales Manager", "HR Manager", "System Manager"}},
        {"app_name": "penta_hrms", "app_title": "HRMS", "app_route": "/hrms", "app_logo_url": HRMS_ICON,
         "sequence_id": 22, "roles": {"Employee", "Employee Self Service", "HR User", "HR Manager", "System Manager"}},
        {"app_name": "penta_mattermost", "app_title": "Chat Nội bộ", "app_route": "/mattermost_sso", "app_logo_url": MM_ICON,
         "sequence_id": 23, "roles": {"Employee", "Employee Self Service", "HR User", "HR Manager", "Sales User", "Sales Manager", "Support Team", "Stock User", "Accounts User", "System Manager"}},
    ]


def add_tiles(bootinfo) -> None:
    if frappe.session.user == "Guest" or bootinfo.get("app_data") is None:
        return
    roles = set(frappe.get_roles())
    for tile in tiles():
        allowed = tile.pop("roles")
        if roles & allowed:
            bootinfo.app_data.append({**tile, "on_apps_screen": True, "desk_route": "", "dock": []})

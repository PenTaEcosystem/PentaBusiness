"""Web route /mattermost_sso that signs ERPNext staff into internal Mattermost chat via same-origin cookies."""

from __future__ import annotations

import frappe

from penta_portal.sso import create_mattermost_sso_session

no_cache = 1


def get_context(context):
    context.title = "Kết nối Chat Nội bộ (Mattermost SSO)"
    if frappe.session.user == "Guest":
        frappe.local.flags.redirect_location = "/login?redirect-to=/mattermost_sso"
        raise frappe.Redirect(http_status_code=302)

    try:
        channel = frappe.form_dict.get("channel") or "town-square"
        session_data = create_mattermost_sso_session(channel=channel)

        req = getattr(frappe.local, "request", None)
        is_https = bool(
            (req and req.scheme == "https")
            or frappe.get_request_header("X-Forwarded-Proto") == "https"
        )
        max_age = 60 * 60 * 24 * 7

        frappe.local.cookie_manager.set_cookie(
            "MMAUTHTOKEN",
            session_data["token"],
            httponly=True,
            secure=is_https,
            samesite="Lax",
            max_age=max_age,
        )
        frappe.local.cookie_manager.set_cookie(
            "MMUSERID",
            session_data["user_id"],
            httponly=False,
            secure=is_https,
            samesite="Lax",
            max_age=max_age,
        )
        if session_data.get("csrf"):
            frappe.local.cookie_manager.set_cookie(
                "MMCSRF",
                session_data["csrf"],
                httponly=False,
                secure=is_https,
                samesite="Lax",
                max_age=max_age,
            )

        frappe.local.flags.redirect_location = session_data["redirect_url"]
        raise frappe.Redirect(http_status_code=302)
    except frappe.Redirect:
        raise
    except frappe.PermissionError:
        frappe.local.response["http_status_code"] = 403
        context.error_title = "Chưa có quyền truy cập Chat Nội bộ"
        context.error_message = (
            "Tài khoản ERPNext hiện tại chưa được cấp vai trò nhân viên để mở hệ thống Chat Nội bộ Mattermost."
        )
    except Exception:
        frappe.log_error(frappe.get_traceback(), "Mattermost SSO Error")
        frappe.local.response["http_status_code"] = 502
        context.error_title = "Không thể kết nối Chat Nội bộ"
        context.error_message = (
            "Hệ thống không thể tạo phiên đăng nhập tự động tới Mattermost lúc này. "
            "Vui lòng thử lại sau hoặc quay lại ERPNext."
        )

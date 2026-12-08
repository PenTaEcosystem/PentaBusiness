"""Web route /chatwoot_sso that redirects authenticated ERPNext staff straight into Chatwoot."""

from __future__ import annotations

import frappe

from penta_portal.sso import build_chatwoot_sso_url

no_cache = 1


def get_context(context):
    context.title = "Kết nối Chatwoot SSO"
    if frappe.session.user == "Guest":
        frappe.local.flags.redirect_location = "/login?redirect-to=/chatwoot_sso"
        raise frappe.Redirect(http_status_code=302)

    try:
        conversation_id = frappe.form_dict.get("conversation_id")
        sso_url = build_chatwoot_sso_url(conversation_id=conversation_id)
        frappe.local.flags.redirect_location = sso_url
        raise frappe.Redirect(http_status_code=302)
    except frappe.Redirect:
        raise
    except frappe.PermissionError:
        frappe.local.response["http_status_code"] = 403
        context.error_title = "Chưa có quyền truy cập Chatwoot"
        context.error_message = (
            "Tài khoản ERPNext hiện tại chưa được cấp vai trò Support Team, Sales hoặc System Manager để mở Chatwoot."
        )
    except Exception:
        frappe.log_error(frappe.get_traceback(), "Chatwoot SSO Error")
        frappe.local.response["http_status_code"] = 502
        context.error_title = "Không thể kết nối SSO tới Chatwoot"
        context.error_message = (
            "Hệ thống không thể tạo phiên đăng nhập tự động tới Chatwoot lúc này. "
            "Vui lòng thử lại sau hoặc quay lại ERPNext."
        )

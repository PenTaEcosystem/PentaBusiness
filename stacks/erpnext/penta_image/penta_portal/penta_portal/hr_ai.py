"""Deterministic HR & Payroll helpers for HRMS AI Flow Bots and Triggers.

Rules:
- Never submit, cancel, or delete contracts or salary slips.
- All monetary amounts are computed by Frappe HR (Salary Structure / Salary Slip), never by an LLM.
- Enforce role checks and document permissions on every whitelisted entrypoint.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

import frappe
from frappe.utils import add_days, flt, get_first_day, get_last_day, getdate, nowdate

CONTRACT_ROLES = ("HR Manager", "HR User", "HR Automation Bot", "System Manager")
PAYROLL_ROLES = ("HR Manager", "HR User", "Accounts Manager", "HR Automation Bot", "System Manager")


def _default_company() -> str:
    company = frappe.conf.get("penta_hr_company")
    if company and frappe.db.exists("Company", company):
        return company
    return frappe.defaults.get_global_default("company") or frappe.db.get_value("Company", {}, "name") or ""


def _resolve_period(start_date: str | None, end_date: str | None) -> tuple[str, str]:
    base = getdate(nowdate())
    s = str(getdate(start_date) if start_date else get_first_day(base))
    e = str(getdate(end_date) if end_date else get_last_day(base))
    return s, e


@frappe.whitelist()
def create_draft_employee_contract(
    employee: str,
    template_name: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    """Create a Draft Contract for an Employee from a Contract Template (idempotent)."""
    frappe.only_for(CONTRACT_ROLES)
    if not employee or not frappe.db.exists("Employee", employee):
        frappe.throw(f"Không tìm thấy nhân viên: {employee}", frappe.DoesNotExistError)
    if not frappe.has_permission("Employee", "read", employee):
        frappe.throw("Không có quyền đọc hồ sơ nhân viên này.", frappe.PermissionError)
    if not frappe.has_permission("Contract", "create"):
        frappe.throw("Không có quyền tạo Hợp đồng.", frappe.PermissionError)

    emp = frappe.get_doc("Employee", employee)
    eff_start = str(getdate(start_date or emp.date_of_joining or nowdate()))

    chosen_template = template_name
    if chosen_template and not frappe.db.exists("Contract Template", chosen_template):
        chosen_template = None
    if not chosen_template:
        preferred = frappe.conf.get("penta_hr_contract_template")
        if preferred and frappe.db.exists("Contract Template", preferred):
            chosen_template = preferred
        else:
            chosen_template = frappe.db.get_value("Contract Template", {}, "name")

    if end_date:
        eff_end = str(getdate(end_date))
    else:
        is_probation = bool(chosen_template and ("thu viec" in chosen_template.lower() or "thử việc" in chosen_template.lower()))
        eff_end = str(add_days(eff_start, 60 if is_probation else 365))

    existing = frappe.db.get_value(
        "Contract",
        {
            "party_type": "Employee",
            "party_name": emp.name,
            "start_date": eff_start,
            "docstatus": ["<", 2],
        },
        "name",
    )
    if existing:
        return {
            "already_exists": True,
            "contract_name": existing,
            "status": "Existing",
            "party_name": emp.name,
            "party_full_name": emp.employee_name,
            "start_date": eff_start,
            "end_date": eff_end,
        }

    rendered_terms = f"Hợp đồng lao động cho nhân viên {emp.employee_name} từ {eff_start} đến {eff_end}."
    if chosen_template:
        tpl = frappe.get_doc("Contract Template", chosen_template)
        ctx = {
            "party_name": emp.name,
            "party_full_name": emp.employee_name,
            "start_date": eff_start,
            "end_date": eff_end,
            "company": emp.company,
            "designation": emp.designation or "Nhân viên",
            "department": emp.department or "Chung",
            "ctc": flt(emp.ctc),
            "date_of_joining": str(emp.date_of_joining or eff_start),
        }
        if tpl.contract_terms:
            rendered_terms = frappe.render_template(tpl.contract_terms, ctx)

    contract = frappe.get_doc(
        {
            "doctype": "Contract",
            "party_type": "Employee",
            "party_name": emp.name,
            "party_full_name": emp.employee_name,
            "party_user": emp.user_id,
            "start_date": eff_start,
            "end_date": eff_end,
            "contract_template": chosen_template,
            "contract_terms": rendered_terms,
        }
    )
    contract.insert()
    return {
        "already_exists": False,
        "contract_name": contract.name,
        "status": "Draft",
        "party_name": emp.name,
        "party_full_name": emp.employee_name,
        "template_used": chosen_template,
        "start_date": eff_start,
        "end_date": eff_end,
    }


@frappe.whitelist()
def generate_draft_salary_slips(
    company: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    """Generate Draft Salary Slips using HRMS's Salary Structure formulas. Never submits."""
    frappe.only_for(PAYROLL_ROLES)
    if not frappe.has_permission("Salary Slip", "create"):
        frappe.throw("Không có quyền tạo Phiếu lương.", frappe.PermissionError)

    comp = company or _default_company()
    s_date, e_date = _resolve_period(start_date, end_date)

    employees = frappe.get_all(
        "Employee",
        filters={"company": comp, "status": "Active"},
        fields=["name", "employee_name", "designation", "department"],
        order_by="name asc",
    )

    created: list[dict[str, Any]] = []
    skipped_existing: list[dict[str, Any]] = []
    missing_structure: list[dict[str, Any]] = []

    for emp in employees:
        existing_slip = frappe.db.sql(
            """
            SELECT name FROM `tabSalary Slip`
            WHERE employee = %s AND docstatus < 2
              AND start_date <= %s AND end_date >= %s
            LIMIT 1
            """,
            (emp["name"], e_date, s_date),
            as_dict=True,
        )
        if existing_slip:
            skipped_existing.append(
                {"employee": emp["name"], "employee_name": emp["employee_name"], "salary_slip": existing_slip[0]["name"]}
            )
            continue

        ssa = frappe.get_all(
            "Salary Structure Assignment",
            filters={"employee": emp["name"], "docstatus": 1, "from_date": ["<=", e_date]},
            fields=["name", "salary_structure", "currency", "base"],
            order_by="from_date desc, creation desc",
            limit_page_length=1,
        )
        if not ssa:
            missing_structure.append({"employee": emp["name"], "employee_name": emp["employee_name"]})
            continue

        slip = frappe.new_doc("Salary Slip")
        slip.employee = emp["name"]
        slip.company = comp
        slip.start_date = s_date
        slip.end_date = e_date
        slip.posting_date = nowdate()
        slip.payroll_frequency = "Monthly"
        slip.salary_structure = ssa[0]["salary_structure"]
        if ssa[0].get("currency"):
            slip.currency = ssa[0]["currency"]
        slip.insert()

        created.append(
            {
                "salary_slip": slip.name,
                "employee": emp["name"],
                "employee_name": emp["employee_name"],
                "gross_pay": flt(slip.gross_pay, 2),
                "total_deduction": flt(slip.total_deduction, 2),
                "net_pay": flt(slip.net_pay, 2),
                "currency": slip.currency,
            }
        )

    return {
        "company": comp,
        "start_date": s_date,
        "end_date": e_date,
        "created": created,
        "skipped_existing": skipped_existing,
        "missing_structure": missing_structure,
    }


@frappe.whitelist()
def review_payroll(
    company: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    """Audit Salary Slips for variance, duplicates, inactive staff, missing data, and expiring contracts."""
    frappe.only_for(PAYROLL_ROLES)
    if not frappe.has_permission("Salary Slip", "read"):
        frappe.throw("Không có quyền đọc Phiếu lương.", frappe.PermissionError)

    comp = company or _default_company()
    s_date, e_date = _resolve_period(start_date, end_date)
    today = str(getdate(nowdate()))
    in_30_days = str(add_days(today, 30))

    slips = frappe.db.sql(
        """
        SELECT name, employee, employee_name, docstatus, gross_pay, total_deduction, net_pay, currency, start_date, end_date
        FROM `tabSalary Slip`
        WHERE company = %s AND docstatus < 2
          AND start_date <= %s AND end_date >= %s
        ORDER BY employee ASC, creation ASC
        """,
        (comp, e_date, s_date),
        as_dict=True,
    )

    emp_rows = frappe.get_all(
        "Employee",
        filters={"company": comp},
        fields=["name", "employee_name", "status", "bank_ac_no", "department"],
    )
    emp_map = {e["name"]: e for e in emp_rows}

    red_flags: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    counts = Counter(s["employee"] for s in slips)
    for emp_id, cnt in counts.items():
        if cnt > 1:
            red_flags.append(
                {
                    "type": "duplicate_salary_slip",
                    "employee": emp_id,
                    "employee_name": emp_map.get(emp_id, {}).get("employee_name", emp_id),
                    "detail": f"Có {cnt} phiếu lương trùng trong kỳ {s_date}..{e_date}.",
                }
            )

    slip_summaries: list[dict[str, Any]] = []
    for s in slips:
        emp = emp_map.get(s["employee"], {})
        net_pay = flt(s["net_pay"], 2)
        gross_pay = flt(s["gross_pay"], 2)

        if emp and emp.get("status") != "Active":
            red_flags.append(
                {
                    "type": "inactive_employee_on_payroll",
                    "salary_slip": s["name"],
                    "employee": s["employee"],
                    "employee_name": s["employee_name"],
                    "detail": f"Nhân viên đang ở trạng thái {emp.get('status')}, không phải Active.",
                }
            )

        if net_pay <= 0:
            red_flags.append(
                {
                    "type": "non_positive_net_pay",
                    "salary_slip": s["name"],
                    "employee": s["employee"],
                    "employee_name": s["employee_name"],
                    "detail": f"Thực lĩnh <= 0 ({net_pay} {s['currency']}).",
                }
            )

        prior_slips = frappe.get_all(
            "Salary Slip",
            filters={
                "employee": s["employee"],
                "docstatus": 1,
                "end_date": ["<", s_date],
            },
            fields=["net_pay"],
            order_by="end_date desc",
            limit_page_length=3,
        )
        variance_pct: float | None = None
        if prior_slips:
            prev_avg = sum(flt(p["net_pay"]) for p in prior_slips) / len(prior_slips)
            if prev_avg > 0:
                variance_pct = round(((net_pay - prev_avg) / prev_avg) * 100.0, 2)
                if abs(variance_pct) >= 15.0:
                    red_flags.append(
                        {
                            "type": "salary_variance_over_15pct",
                            "salary_slip": s["name"],
                            "employee": s["employee"],
                            "employee_name": s["employee_name"],
                            "previous_avg": round(prev_avg, 2),
                            "current_net_pay": net_pay,
                            "variance_pct": variance_pct,
                            "detail": f"Thực lĩnh biến động {variance_pct:+.2f}% so với trung bình {len(prior_slips)} kỳ trước ({round(prev_avg, 2)} -> {net_pay}).",
                        }
                    )

        if emp and not emp.get("bank_ac_no"):
            warnings.append(
                {
                    "type": "missing_bank_account",
                    "salary_slip": s["name"],
                    "employee": s["employee"],
                    "employee_name": s["employee_name"],
                    "detail": "Chưa có số tài khoản ngân hàng (bank_ac_no).",
                }
            )

        slip_summaries.append(
            {
                "salary_slip": s["name"],
                "employee": s["employee"],
                "employee_name": s["employee_name"],
                "status": "Submitted" if s["docstatus"] == 1 else "Draft",
                "gross_pay": gross_pay,
                "total_deduction": flt(s["total_deduction"], 2),
                "net_pay": net_pay,
                "currency": s["currency"],
                "variance_pct": variance_pct,
            }
        )

    slip_emp_ids = set(counts)
    for emp in emp_rows:
        if emp["status"] == "Active" and emp["name"] not in slip_emp_ids:
            warnings.append(
                {
                    "type": "missing_salary_slip",
                    "employee": emp["name"],
                    "employee_name": emp["employee_name"],
                    "detail": "Nhân viên Active chưa có phiếu lương trong kỳ.",
                }
            )

    open_leaves = frappe.db.sql(
        """
        SELECT name, employee, employee_name, from_date, to_date, total_leave_days
        FROM `tabLeave Application`
        WHERE company = %s AND status = 'Open' AND docstatus < 2
          AND from_date <= %s AND to_date >= %s
        ORDER BY from_date ASC
        """,
        (comp, e_date, s_date),
        as_dict=True,
    )
    for lv in open_leaves:
        warnings.append(
            {
                "type": "pending_leave_application",
                "leave_application": lv["name"],
                "employee": lv["employee"],
                "employee_name": lv["employee_name"],
                "detail": f"Đơn nghỉ phép {lv['name']} ({lv['from_date']}..{lv['to_date']}) đang chờ duyệt.",
            }
        )

    expiring_contracts = frappe.db.sql(
        """
        SELECT c.name, c.party_name AS employee, c.party_full_name AS employee_name, c.end_date, c.docstatus
        FROM `tabContract` c
        JOIN `tabEmployee` e ON e.name = c.party_name
        WHERE c.party_type = 'Employee'
          AND e.company = %s
          AND e.status = 'Active'
          AND c.docstatus < 2
          AND c.end_date IS NOT NULL
          AND c.end_date BETWEEN %s AND %s
        ORDER BY c.end_date ASC
        """,
        (comp, today, in_30_days),
        as_dict=True,
    )

    draft_count = sum(1 for s in slips if s["docstatus"] == 0)
    submitted_count = sum(1 for s in slips if s["docstatus"] == 1)

    return {
        "company": comp,
        "period": {"start_date": s_date, "end_date": e_date},
        "summary": {
            "total_slips": len(slips),
            "draft_slips": draft_count,
            "submitted_slips": submitted_count,
            "total_gross_pay": round(sum(flt(s["gross_pay"]) for s in slips), 2),
            "total_net_pay": round(sum(flt(s["net_pay"]) for s in slips), 2),
            "red_flag_count": len(red_flags),
            "warning_count": len(warnings),
        },
        "red_flags": red_flags,
        "warnings": warnings,
        "contracts_expiring_soon": [
            {
                "contract": c["name"],
                "employee": c["employee"],
                "employee_name": c["employee_name"],
                "end_date": str(c["end_date"]),
                "status": "Submitted" if c["docstatus"] == 1 else "Draft",
            }
            for c in expiring_contracts
        ],
        "slips": slip_summaries,
    }


def _resolve_appraisal_cycle(company: str, appraisal_cycle: str | None) -> dict[str, Any] | None:
    fields = ["name", "cycle_name", "status", "start_date", "end_date", "kra_evaluation_method"]
    if appraisal_cycle:
        if not frappe.db.exists("Appraisal Cycle", appraisal_cycle):
            frappe.throw(f"Không tìm thấy kỳ đánh giá: {appraisal_cycle}", frappe.DoesNotExistError)
        row = frappe.db.get_value("Appraisal Cycle", appraisal_cycle, fields, as_dict=True)
        return dict(row) if row else None

    rows = frappe.get_all(
        "Appraisal Cycle",
        filters={"company": company, "status": "In Progress"},
        fields=fields,
        order_by="start_date desc",
        limit_page_length=1,
    )
    if not rows:
        rows = frappe.get_all(
            "Appraisal Cycle",
            filters={"company": company},
            fields=fields,
            order_by="start_date desc",
            limit_page_length=1,
        )
    return dict(rows[0]) if rows else None


@frappe.whitelist()
def get_performance_review(
    employee: str | None = None,
    appraisal_cycle: str | None = None,
    company: str | None = None,
) -> dict[str, Any]:
    """Return structured HRMS Appraisal, Goal, Feedback, and 30-day Attendance metrics with strict RBAC."""
    user = frappe.session.user
    if not user or user == "Guest":
        frappe.throw("Vui lòng đăng nhập ERPNext trước khi xem đánh giá hiệu suất.", frappe.AuthenticationError)

    roles = set(frappe.get_roles(user))
    is_hr = bool(roles & set(PAYROLL_ROLES))

    if not is_hr:
        own_emp = frappe.db.get_value("Employee", {"user_id": user}, "name")
        if not own_emp:
            frappe.throw("Tài khoản chưa được liên kết hồ sơ Employee.", frappe.PermissionError)
        if employee and employee != own_emp:
            frappe.throw("Bạn chỉ được xem đánh giá hiệu suất của chính mình.", frappe.PermissionError)
        target_employees = [own_emp]
        comp = frappe.db.get_value("Employee", own_emp, "company") or company or _default_company()
    else:
        comp = company or _default_company()
        if employee:
            if not frappe.db.exists("Employee", employee):
                frappe.throw(f"Không tìm thấy nhân viên: {employee}", frappe.DoesNotExistError)
            target_employees = [employee]
            comp = frappe.db.get_value("Employee", employee, "company") or comp
        else:
            target_employees = frappe.get_all(
                "Employee",
                filters={"company": comp, "status": "Active"},
                pluck="name",
                order_by="name asc",
            )

    cycle = _resolve_appraisal_cycle(comp, appraisal_cycle)
    cycle_name = cycle["name"] if cycle else None
    cycle_info = (
        {
            "name": cycle["name"],
            "cycle_name": cycle.get("cycle_name") or cycle["name"],
            "status": cycle.get("status"),
            "start_date": str(cycle["start_date"]) if cycle.get("start_date") else None,
            "end_date": str(cycle["end_date"]) if cycle.get("end_date") else None,
        }
        if cycle
        else None
    )

    if not target_employees:
        return {
            "scope": "company" if is_hr and not employee else "employee",
            "company": comp,
            "appraisal_cycle": cycle_info,
            "summary": {
                "employees_reviewed": 0,
                "appraisals_found": 0,
                "avg_goal_score_pct": 0.0,
                "avg_final_score": 0.0,
                "attention_flag_count": 0,
            },
            "attention_flags": [],
            "employees": [],
        }

    emp_rows = frappe.get_all(
        "Employee",
        filters={"name": ["in", target_employees]},
        fields=["name", "employee_name", "department", "designation"],
        order_by="name asc",
    )

    apr_filters: dict[str, Any] = {"employee": ["in", target_employees], "docstatus": ["<", 2]}
    goal_filters: dict[str, Any] = {"employee": ["in", target_employees]}
    fb_filters: dict[str, Any] = {"employee": ["in", target_employees], "docstatus": ["<", 2]}
    if cycle_name:
        apr_filters["appraisal_cycle"] = cycle_name
        goal_filters["appraisal_cycle"] = cycle_name
        fb_filters["appraisal_cycle"] = cycle_name

    appraisals = frappe.get_all(
        "Appraisal",
        filters=apr_filters,
        fields=[
            "name",
            "employee",
            "employee_name",
            "appraisal_cycle",
            "docstatus",
            "goal_score_percentage",
            "avg_feedback_score",
            "self_score",
            "total_score",
            "final_score",
            "start_date",
            "end_date",
        ],
        order_by="modified desc",
    )
    apr_by_emp: dict[str, dict[str, Any]] = {}
    for apr in appraisals:
        apr_by_emp.setdefault(apr["employee"], apr)

    goals = frappe.get_all(
        "Goal",
        filters=goal_filters,
        fields=["name", "goal_name", "employee", "kra", "progress", "status", "start_date", "end_date"],
        order_by="creation asc",
    )
    goals_by_emp: dict[str, list[dict[str, Any]]] = {e: [] for e in target_employees}
    for g in goals:
        goals_by_emp.setdefault(g["employee"], []).append(
            {
                "name": g["name"],
                "goal_name": g["goal_name"],
                "kra": g.get("kra"),
                "progress": flt(g.get("progress"), 2),
                "status": g.get("status"),
            }
        )

    feedbacks = frappe.get_all(
        "Employee Performance Feedback",
        filters=fb_filters,
        fields=["name", "employee", "reviewer", "total_score", "docstatus"],
    )
    fb_count_by_emp = Counter(fb["employee"] for fb in feedbacks)

    since_30d = str(add_days(nowdate(), -30))
    att_rows = frappe.db.sql(
        """
        SELECT employee, status, COUNT(*) AS cnt
        FROM `tabAttendance`
        WHERE docstatus = 1
          AND attendance_date >= %s
          AND employee IN %s
        GROUP BY employee, status
        """,
        (since_30d, tuple(target_employees)),
        as_dict=True,
    )
    att_by_emp: dict[str, dict[str, int]] = {
        e: {"Present": 0, "Absent": 0, "Half Day": 0, "On Leave": 0} for e in target_employees
    }
    for row in att_rows:
        bucket = att_by_emp.setdefault(row["employee"], {"Present": 0, "Absent": 0, "Half Day": 0, "On Leave": 0})
        if row["status"] in bucket:
            bucket[row["status"]] = int(row["cnt"] or 0)

    employees_out: list[dict[str, Any]] = []
    attention_flags: list[dict[str, Any]] = []
    goal_scores: list[float] = []
    final_scores: list[float] = []

    for emp in emp_rows:
        emp_id = emp["name"]
        apr = apr_by_emp.get(emp_id)
        emp_goals = goals_by_emp.get(emp_id, [])
        avg_goal_progress = (
            round(sum(g["progress"] for g in emp_goals) / len(emp_goals), 2) if emp_goals else 0.0
        )
        goal_score_pct = flt(apr.get("goal_score_percentage"), 2) if apr else 0.0
        final_score = flt(apr.get("final_score"), 2) if apr else 0.0
        att = att_by_emp.get(emp_id, {"Present": 0, "Absent": 0, "Half Day": 0, "On Leave": 0})

        if apr:
            goal_scores.append(goal_score_pct)
            final_scores.append(final_score)
        elif cycle_name:
            attention_flags.append(
                {
                    "type": "missing_appraisal",
                    "employee": emp_id,
                    "employee_name": emp["employee_name"],
                    "detail": f"Chưa có phiếu Appraisal trong kỳ {cycle_name}.",
                }
            )

        if apr and goal_score_pct < 60.0:
            attention_flags.append(
                {
                    "type": "low_goal_score",
                    "employee": emp_id,
                    "employee_name": emp["employee_name"],
                    "detail": f"Điểm mục tiêu ({goal_score_pct}%) dưới ngưỡng 60%.",
                }
            )
        elif emp_goals and avg_goal_progress < 60.0:
            attention_flags.append(
                {
                    "type": "low_goal_progress",
                    "employee": emp_id,
                    "employee_name": emp["employee_name"],
                    "detail": f"Tiến độ trung bình các Goal ({avg_goal_progress}%) dưới ngưỡng 60%.",
                }
            )

        if att.get("Absent", 0) >= 3:
            attention_flags.append(
                {
                    "type": "high_absence_30d",
                    "employee": emp_id,
                    "employee_name": emp["employee_name"],
                    "detail": f"Vắng mặt {att['Absent']} buổi trong 30 ngày qua.",
                }
            )

        employees_out.append(
            {
                "employee": emp_id,
                "employee_name": emp["employee_name"],
                "department": emp.get("department"),
                "designation": emp.get("designation"),
                "appraisal": (
                    {
                        "name": apr["name"],
                        "status": "Submitted" if apr["docstatus"] == 1 else "Draft",
                        "appraisal_cycle": apr.get("appraisal_cycle"),
                        "goal_score_percentage": goal_score_pct,
                        "avg_feedback_score": flt(apr.get("avg_feedback_score"), 2),
                        "self_score": flt(apr.get("self_score"), 2),
                        "total_score": flt(apr.get("total_score"), 2),
                        "final_score": final_score,
                    }
                    if apr
                    else None
                ),
                "goal_score_percentage": goal_score_pct,
                "final_score": final_score,
                "avg_goal_progress": avg_goal_progress,
                "goals_count": len(emp_goals),
                "goals": emp_goals,
                "feedback_count": fb_count_by_emp.get(emp_id, 0),
                "attendance_30d": att,
            }
        )

    return {
        "scope": "company" if is_hr and not employee else "employee",
        "company": comp,
        "appraisal_cycle": cycle_info,
        "summary": {
            "employees_reviewed": len(employees_out),
            "appraisals_found": len(apr_by_emp),
            "avg_goal_score_pct": round(sum(goal_scores) / len(goal_scores), 2) if goal_scores else 0.0,
            "avg_final_score": round(sum(final_scores) / len(final_scores), 2) if final_scores else 0.0,
            "attention_flag_count": len(attention_flags),
        },
        "attention_flags": attention_flags,
        "employees": employees_out,
    }


@frappe.whitelist()
def create_draft_appraisal(
    employee: str,
    appraisal_cycle: str | None = None,
    appraisal_template: str | None = None,
) -> dict[str, Any]:
    """Create a Draft Appraisal for an Active Employee (idempotent). Never submits."""
    frappe.only_for(CONTRACT_ROLES)
    if not frappe.has_permission("Appraisal", "create"):
        frappe.throw("Không có quyền tạo Phiếu đánh giá năng suất.", frappe.PermissionError)
    if not employee or not frappe.db.exists("Employee", employee):
        frappe.throw(f"Không tìm thấy nhân viên: {employee}", frappe.DoesNotExistError)

    emp = frappe.get_doc("Employee", employee)
    if emp.status != "Active":
        frappe.throw(f"Nhân viên {emp.employee_name} đang ở trạng thái {emp.status}, không thể tạo đánh giá.")

    cycle = _resolve_appraisal_cycle(emp.company, appraisal_cycle)
    if not cycle:
        frappe.throw(f"Chưa có Appraisal Cycle nào đang mở cho công ty {emp.company}.")
    cycle_name = cycle["name"]

    existing = frappe.db.get_value(
        "Appraisal",
        {"employee": emp.name, "appraisal_cycle": cycle_name, "docstatus": ["<", 2]},
        "name",
    )
    if existing:
        return {
            "already_exists": True,
            "appraisal": existing,
            "employee": emp.name,
            "appraisal_cycle": cycle_name,
        }

    chosen_template = appraisal_template
    if chosen_template and not frappe.db.exists("Appraisal Template", chosen_template):
        chosen_template = None
    if not chosen_template and emp.designation:
        chosen_template = frappe.db.get_value("Designation", emp.designation, "appraisal_template")
    preferred = frappe.conf.get("penta_hr_appraisal_template")
    if not chosen_template and preferred and frappe.db.exists("Appraisal Template", preferred):
        chosen_template = preferred
    if not chosen_template:
        chosen_template = frappe.db.get_value("Appraisal Template", {}, "name")

    doc = frappe.get_doc(
        {
            "doctype": "Appraisal",
            "company": emp.company,
            "employee": emp.name,
            "appraisal_cycle": cycle_name,
            "appraisal_template": chosen_template,
            "rate_goals_manually": 1 if cycle.get("kra_evaluation_method") == "Manual Rating" else 0,
        }
    )
    if chosen_template:
        doc.set_kras_and_rating_criteria()
    doc.insert()

    return {
        "already_exists": False,
        "appraisal": doc.name,
        "status": "Draft",
        "employee": emp.name,
        "employee_name": emp.employee_name,
        "appraisal_cycle": cycle_name,
        "appraisal_template": chosen_template,
        "goal_score_percentage": flt(doc.goal_score_percentage, 2),
        "final_score": flt(doc.final_score, 2),
    }


def _eval_salary_detail_rows(rows: list[Any], eval_locals: dict[str, Any]) -> float:
    total = 0.0
    for row in rows or []:
        if getattr(row, "do_not_include_in_total", 0):
            continue
        if getattr(row, "amount_based_on_formula", 0) and getattr(row, "formula", None):
            total += flt(frappe.safe_eval(row.formula, eval_locals=eval_locals))
        else:
            total += flt(getattr(row, "amount", 0))
    return flt(total, 2)


@frappe.whitelist()
def create_draft_salary_adjustment(
    employee: str,
    new_base: float | None = None,
    target_gross: float | None = None,
    from_date: str | None = None,
    reason: str | None = None,
    salary_structure: str | None = None,
) -> dict[str, Any]:
    """Create or update a Draft Salary Structure Assignment for a raise/reduction. Never submits."""
    frappe.only_for(PAYROLL_ROLES)
    if not frappe.has_permission("Salary Structure Assignment", "create"):
        frappe.throw("Không có quyền tạo điều chỉnh lương (Salary Structure Assignment).", frappe.PermissionError)
    if not employee or not frappe.db.exists("Employee", employee):
        frappe.throw(f"Không tìm thấy nhân viên: {employee}", frappe.DoesNotExistError)

    emp = frappe.get_doc("Employee", employee)
    if emp.status != "Active":
        frappe.throw(f"Nhân viên {emp.employee_name} đang ở trạng thái {emp.status}, không thể điều chỉnh lương.")

    eff_from_date = str(getdate(from_date)) if from_date else str(getdate(nowdate()))
    if emp.date_of_joining and getdate(eff_from_date) < getdate(emp.date_of_joining):
        frappe.throw(
            f"Ngày hiệu lực {eff_from_date} không được trước ngày vào làm ({emp.date_of_joining})."
        )

    prev_rows = frappe.get_all(
        "Salary Structure Assignment",
        filters={"employee": emp.name, "docstatus": 1},
        fields=["name", "base", "salary_structure", "currency", "from_date"],
        order_by="from_date desc, creation desc",
        limit_page_length=1,
    )
    prev_ssa = prev_rows[0] if prev_rows else None

    chosen_ss = (
        salary_structure
        or (prev_ssa["salary_structure"] if prev_ssa else None)
        or frappe.conf.get("penta_hr_salary_structure")
    )
    if not chosen_ss or not frappe.db.exists("Salary Structure", chosen_ss):
        frappe.throw(f"Không tìm thấy Cơ cấu lương: {chosen_ss}", frappe.DoesNotExistError)

    ss = frappe.get_doc("Salary Structure", chosen_ss)
    currency = ss.currency or (prev_ssa["currency"] if prev_ssa else "USD")
    fixed_allowance = sum(
        flt(e.amount)
        for e in (ss.earnings or [])
        if not e.amount_based_on_formula and not e.do_not_include_in_total
    )

    if new_base is not None and str(new_base).strip() != "":
        base_val = flt(new_base, 2)
    elif target_gross is not None and str(target_gross).strip() != "":
        base_val = flt(flt(target_gross) - fixed_allowance, 2)
        if base_val <= 0:
            frappe.throw(
                f"Tổng thu nhập gross mục tiêu ({flt(target_gross, 2)} {currency}) phải lớn hơn khoản phụ cấp cố định ({flt(fixed_allowance, 2)} {currency})."
            )
    else:
        frappe.throw("Vui lòng truyền new_base (lương cơ bản mới) hoặc target_gross (tổng thu nhập gross mục tiêu).")

    if base_val <= 0:
        frappe.throw("Mức lương cơ bản (base) phải lớn hơn 0.")

    submitted_same_day = frappe.db.exists(
        "Salary Structure Assignment",
        {"employee": emp.name, "from_date": eff_from_date, "docstatus": 1},
    )
    if submitted_same_day:
        next_day = str(add_days(eff_from_date, 1))
        frappe.throw(
            f"Đã có Salary Structure Assignment ({submitted_same_day}) đã Submit vào ngày {eff_from_date}. "
            f"Vui lòng chọn from_date khác (gợi ý: {next_day})."
        )

    existing_draft_name = frappe.db.get_value(
        "Salary Structure Assignment",
        {"employee": emp.name, "from_date": eff_from_date, "docstatus": 0},
        "name",
    )
    already_exists_draft = bool(existing_draft_name)
    if existing_draft_name:
        ssa = frappe.get_doc("Salary Structure Assignment", existing_draft_name)
        ssa.company = emp.company
        ssa.salary_structure = chosen_ss
        ssa.currency = currency
        ssa.base = base_val
        ssa.save()
    else:
        ssa = frappe.get_doc(
            {
                "doctype": "Salary Structure Assignment",
                "employee": emp.name,
                "company": emp.company,
                "salary_structure": chosen_ss,
                "from_date": eff_from_date,
                "currency": currency,
                "base": base_val,
            }
        )
        ssa.insert()

    expected_gross_pay = _eval_salary_detail_rows(ss.earnings, {"base": base_val})
    expected_deduction = _eval_salary_detail_rows(
        ss.deductions, {"base": base_val, "gross_pay": expected_gross_pay}
    )
    expected_net_pay = flt(expected_gross_pay - expected_deduction, 2)

    prev_base = flt(prev_ssa["base"], 2) if prev_ssa else None
    variance_pct = (
        round(((base_val - prev_base) / prev_base) * 100.0, 2)
        if prev_base and prev_base > 0
        else None
    )

    comment_text = (
        f"[AI Flow Draft Salary Adjustment] Ngày hiệu lực: {eff_from_date} | "
        f"Base cũ: {prev_base if prev_base is not None else 'N/A'} -> Base mới: {base_val} {currency} | "
        f"Dự kiến Gross: {expected_gross_pay}, Net: {expected_net_pay} {currency} | "
        f"Lý do: {reason or 'Điều chỉnh lương theo yêu cầu'} | Người tạo: {frappe.session.user}"
    )
    ssa.add_comment("Comment", comment_text)

    draft_slips = frappe.get_all(
        "Salary Slip",
        filters={
            "employee": emp.name,
            "docstatus": 0,
            "end_date": [">=", eff_from_date],
        },
        fields=["name", "start_date", "end_date", "gross_pay", "net_pay"],
        order_by="start_date asc",
    )
    active_contracts = frappe.get_all(
        "Contract",
        filters={"party_type": "Employee", "party_name": emp.name, "docstatus": ["<", 2]},
        fields=["name", "start_date", "end_date", "docstatus", "workflow_state"],
        order_by="creation desc",
    )

    return {
        "already_exists_draft": already_exists_draft,
        "salary_structure_assignment": ssa.name,
        "status": "Draft",
        "server_today": str(nowdate()),
        "employee": emp.name,
        "employee_name": emp.employee_name,
        "salary_structure": chosen_ss,
        "from_date": eff_from_date,
        "currency": currency,
        "previous_assignment": prev_ssa["name"] if prev_ssa else None,
        "previous_base": prev_base,
        "new_base": base_val,
        "fixed_allowance": flt(fixed_allowance, 2),
        "expected_gross_pay": expected_gross_pay,
        "expected_deduction": expected_deduction,
        "expected_net_pay": expected_net_pay,
        "annual_gross_earning": flt(ssa.annual_gross_earning, 2),
        "variance_pct": variance_pct,
        "reason": reason or "",
        "related_records": {
            "draft_salary_slips": draft_slips,
            "active_contracts": active_contracts,
        },
        "next_action": (
            "Nhân sự/CEO cần kiểm tra và Submit bản nháp Salary Structure Assignment này để áp dụng chính thức "
            "(và rà soát Hợp đồng/Phiếu lương nháp nếu cần)."
        ),
    }

"""Thêm hoặc gỡ các bản dịch tiếng Việt trong ban_dich_vi.csv (DocType Translation).

Script chạy bên trong container ERPNext. Dữ liệu CSV được nhúng qua biến CSV_TEXT
do lệnh gọi truyền vào (xem DOC_TRUOC.md). MODE = "apply" hoặc "rollback".
Chỉ đụng tới đúng các dòng trong CSV; không ghi đè bản dịch người khác đã tạo.
"""
import csv
import io

import frappe

LANG = "vi"


def run(csv_text, mode):
    frappe.init(site="frontend", sites_path=".")
    frappe.connect()
    frappe.set_user("Administrator")
    done = skipped = 0
    for row in csv.DictReader(io.StringIO(csv_text)):
        key = {"language": LANG, "source_text": row["source_text"]}
        same_key = [
            t
            for t in frappe.get_all(
                "Translation", filters=key, fields=["name", "translated_text", "context"]
            )
            if (t.context or "") == (row["context"] or "")
        ]
        if mode == "apply":
            if same_key:
                skipped += 1
                continue
            frappe.get_doc(
                {
                    "doctype": "Translation",
                    **key,
                    "translated_text": row["translated_text"],
                    "context": row["context"] or None,
                }
            ).insert()
            done += 1
        elif mode == "rollback":
            for t in same_key:
                if t.translated_text == row["translated_text"]:
                    frappe.delete_doc("Translation", t.name)
                    done += 1
        else:
            raise SystemExit("MODE phải là apply hoặc rollback")
    frappe.db.commit()
    frappe.clear_cache()
    print(f"{mode}: thay đổi {done}, bỏ qua {skipped}")
    frappe.destroy()

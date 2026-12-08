"""Chạy trên máy Windows: python chay.py apply   hoặc   python chay.py rollback"""
import pathlib
import subprocess
import sys

here = pathlib.Path(__file__).parent
mode = sys.argv[1] if len(sys.argv) > 1 else ""
if mode not in ("apply", "rollback"):
    raise SystemExit("Dùng: python chay.py apply | rollback")

payload = (
    (here / "ap_dung.py").read_text(encoding="utf-8")
    + f"\nrun({(here / 'ban_dich_vi.csv').read_text(encoding='utf-8')!r}, {mode!r})\n"
)
result = subprocess.run(
    [
        "docker", "exec", "-i", "-e", "PYTHONIOENCODING=utf-8",
        "-w", "/home/frappe/frappe-bench/sites",
        "erpnext-backend-1", "../env/bin/python", "-",
    ],
    input=payload.encode("utf-8"),
)
sys.exit(result.returncode)

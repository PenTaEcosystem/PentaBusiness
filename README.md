# Penta Business

Bộ ứng dụng doanh nghiệp chuẩn của **PentaOS**: ERP, chat chăm sóc khách hàng, chat nội bộ, CRM và trợ lý AI nối tất cả lại với nhau. Cài qua [Penta Store](https://github.com/PenTaEcosystem/PentaStore) dưới dạng một **bộ (suite)**; người dùng chọn thành phần nào cần.

## Thành phần

| Thành phần | Vai trò | Nguồn | Giấy phép | Thư mục |
|---|---|---|---|---|
| **ERPNext** + Frappe HR | Kế toán, bán hàng, kho, nhân sự | Image `frappe/erpnext:v16.61.0` + app `penta_portal` (đăng nhập một lần sang Chatwoot, Mattermost) | GPL-3.0 | `stacks/erpnext` |
| **Chatwoot** | Hộp thư chung chăm sóc khách hàng (web, Facebook, Zalo, Telegram, gọi thoại) | Image chính thức `chatwoot/chatwoot`, chỉ thêm file ghi đè | MIT (trừ `enterprise/`) | `stacks/chatwoot` |
| **Mattermost** | Chat nội bộ nhân viên | Image `mattermost/mattermost-team-edition:10.11` | MIT / AGPL | `stacks/mattermost` |
| **Bridge** | Bot AI: trả lời khách trên Chatwoot, ghi khách tiềm năng sang ERPNext, bot Telegram nội bộ, nhận cuộc gọi thoại | Code PentaOS (Python, FastAPI) | MIT | `apps/bridge` |
| **CRM thoại** | Nghe ghi âm cuộc gọi, nhận diện khách đặt hàng, trả lời bằng giọng nói | Code PentaOS (Python, Gemini, edge-tts) | MIT | `apps/crm` |

```
Khách (web, Facebook, Zalo, Telegram, điện thoại)
        │
        ▼
   Chatwoot ──webhook──► Bridge (AI) ──► ERPNext (khách tiềm năng, đơn hàng)
        ▲                    │
        └──── trả lời ───────┘
Nhân viên: ERPNext ──đăng nhập một lần──► Chatwoot, Mattermost
```

## Cài đặt

Qua PentaOS:

```
penta suite add business                 # cài mặc định: ERPNext, Chatwoot, Bridge
penta suite add business --with mattermost,crm
```

Thủ công (cần Docker hoặc Podman):

```bash
# 1. ERPNext
cd stacks/erpnext && cp .env.example .env   # sửa mật khẩu
docker compose up -d --build

# 2. Chatwoot: dùng compose gốc kèm file ghi đè
git clone --depth 1 https://github.com/chatwoot/chatwoot
cp stacks/chatwoot/compose.override.yaml chatwoot/
cd chatwoot && docker compose -f docker-compose.production.yaml -f compose.override.yaml up -d

# 3. Bridge
cd apps/bridge && cp .env.example .env      # điền token Chatwoot, ERPNext, khóa AI
docker compose up -d --build

# 4. Mattermost (tùy chọn)
cd stacks/mattermost && cp .env.example .env && docker compose up -d
```

## Nhiều công ty

Code dùng chung, dữ liệu tách riêng: không có tên, sản phẩm hay dữ liệu của công ty nào nằm trong code.

Mỗi công ty có thư mục riêng trong `companies/`, chép từ `companies/mau/`:

- `tai_lieu_AI/`: tài liệu để AI trả lời khách. Bắt buộc có `00_quy_tac.md`.
- `nhan_san_pham.txt`: nhãn sản phẩm cho Chatwoot và ERPNext.

Tên công ty và lĩnh vực trong lời chào của bot nằm trong `apps/bridge/.env` (`BRAND_NAME`, `BUSINESS_TOPIC_VI`, `BUSINESS_TOPIC_EN`). Chạy bridge cho một công ty: `COMPANY=<tên thư mục> docker compose up -d --build`.

ERPNext đọc thêm các khóa trong `site_config.json`:

- **Đăng nhập một lần:** `penta_chatwoot_*` và `penta_mattermost_*`.
- **Nhân sự:** công ty mặc định `penta_hr_company`. Mẫu hợp đồng, mẫu đánh giá và cơ cấu lương mặc định lần lượt là `penta_hr_contract_template`, `penta_hr_appraisal_template`, `penta_hr_salary_structure`.

Thư mục công ty thật **không được commit** (`.gitignore` đã chặn).

## Cấu trúc

```
penta.toml            khai báo bộ cho Penta Store
apps/bridge/          bot AI nối Chatwoot với ERPNext
apps/crm/             CRM thoại
stacks/erpnext/       compose, image tùy biến, bản dịch tiếng Việt
stacks/chatwoot/      file ghi đè cho compose gốc
stacks/mattermost/    compose
companies/mau/        mẫu cấu hình cho một công ty
```

## Nhánh

`main` ổn định · `dev` phát triển · `lab` thử nghiệm. Thay đổi đi theo `lab` → `dev` → `main`.

## Kiểm thử

```bash
cd apps/bridge && pip install -r requirements.txt
OPENAI_API_KEY=test python -m pytest tests -q
```

# Cấu hình mẫu cho một công ty

Mỗi công ty dùng Penta Business có một thư mục riêng trong `companies/`, chép từ thư mục `mau/` này.

- `tai_lieu_AI/`: tài liệu sản phẩm, giá, chính sách để AI trả lời khách (Markdown).
- `nhan_san_pham.txt`: nhãn sản phẩm cho Chatwoot và ERPNext.
- Tên công ty và lĩnh vực trong lời chào của bot: `BRAND_NAME`, `BUSINESS_TOPIC_VI`, `BUSINESS_TOPIC_EN` trong `apps/bridge/.env`.
- Chạy bridge cho công ty: `COMPANY=<tên thư mục> docker compose up -d --build` trong `apps/bridge/`.
- Các file `.env` của từng app và stack điền theo `.env.example` tương ứng.

**Không commit thư mục của công ty thật.** `.gitignore` đã chặn mọi thư mục trong `companies/` trừ `mau/`.

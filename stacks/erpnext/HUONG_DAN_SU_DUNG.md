# Hướng dẫn sử dụng ERPNext v16 (thay thế NocoBase CRM)

Hệ thống NocoBase / NocoCRM cũ đã được gỡ bỏ hoàn toàn (mã nguồn và dữ liệu Docker) và thay thế bằng **ERPNext v16** (`frappe/erpnext:v16.61.0`) chạy trên Docker Compose.

---

## 1. Tổng quan hệ thống mới

### Thông tin truy cập nhanh
- **Địa chỉ web:** `http://localhost:8080`
- **Tài khoản quản trị mặc định:** `Administrator`
- **Mật khẩu mặc định:** `admin` *(lưu tại `erpnext/.env`, nên đổi ngay sau lần đăng nhập đầu tiên)*
- **Tên site Frappe:** `frontend`
- **Thư mục cấu hình:** `erpnext/` (`compose.yaml`, `.env`)

### Kiến trúc các container Docker (`name: erpnext`)
| Dịch vụ | Vai trò | Trạng thái hoạt động |
|---|---|---|
| `frontend` | Nginx reverse proxy phục vụ giao diện web và định tuyến API (cổng `8080`) | Chạy nền (`Up`) |
| `backend` | Máy chủ ứng dụng Python/Frappe xử lý nghiệp vụ & REST API | Chạy nền (`Up`) |
| `websocket` | Kết nối realtime (thông báo, cập nhật trạng thái tức thời) | Chạy nền (`Up`) |
| `db` | Cơ sở dữ liệu `mariadb:11.8` lưu toàn bộ dữ liệu ERPNext | Chạy nền (`Up`) |
| `redis-cache` | Bộ nhớ đệm (`redis:6.2-alpine`) tăng tốc truy vấn và phiên đăng nhập | Chạy nền (`Up`) |
| `redis-queue` | Hàng đợi tác vụ nền (`redis:6.2-alpine`, có volume lưu trữ riêng) | Chạy nền (`Up`) |
| `queue-short` | Worker xử lý các tác vụ nền ngắn | Chạy nền (`Up`) |
| `queue-long` | Worker xử lý các tác vụ nền nặng (báo cáo, đồng bộ, gửi email hàng loạt) | Chạy nền (`Up`) |
| `scheduler` | Bộ lập lịch chạy định kỳ (cron/background jobs của ERPNext) | Chạy nền (`Up`) |
| `configurator` | Khởi tạo cấu hình chung `common_site_config.json` khi bật stack | Chạy 1 lần (`Exited 0`) |
| `create-site` | Tự động tạo site `frontend` và cài app `erpnext` nếu chưa có | Chạy 1 lần (`Exited 0`) |

---

## 2. Truy cập & Thiết lập ban đầu (Setup Wizard)

### Bước 1: Đăng nhập lần đầu
1. Mở trình duyệt và truy cập `http://localhost:8080`.
2. Nhấn **Login** (hoặc truy cập thẳng `http://localhost:8080/login`).
3. Nhập:
   - **Email / Username:** `Administrator`
   - **Password:** `admin`

### Bước 2: Hoàn tất Setup Wizard
Ngay sau lần đăng nhập đầu tiên, ERPNext mở trình hướng dẫn **Setup Wizard** để cấu hình doanh nghiệp:
1. **Language (Ngôn ngữ):** Chọn **Tiếng Việt** *(hoặc **English** nếu muốn dùng thuật ngữ chuẩn quốc tế — có thể đổi lại từng tài khoản trong User Settings)*.
2. **Country (Quốc gia):** Chọn **Vietnam** *(tự động gợi ý hệ thống tiền tệ và định dạng phù hợp)*.
3. **Currency (Tiền tệ):** Chọn **VND**.
4. **Time Zone (Múi giờ):** Chọn **Asia/Ho_Chi_Minh**.
5. **Thông tin quản trị & Công ty:**
   - Nhập tên công ty (Company Name), viết tắt (Company Abbr, ví dụ: `CTY`), lĩnh vực hoạt động (Domain).
   - Thiết lập **Fiscal Year** (Năm tài chính, thường `01-01` đến `31-12` hàng năm).
   - Nhấn **Complete Setup** và đợi vài giây để hệ thống khởi tạo hệ thống tài khoản kế toán & workspace mặc định.

### Bước 3: Đổi mật khẩu Administrator ngay lập tức
1. Nhấp vào avatar ở góc trên bên phải → chọn **My Settings**.
2. Mở mục **Change Password**, nhập mật khẩu mới đủ mạnh rồi nhấn **Save**.
3. *(Tùy chọn)* Cập nhật lại `ADMIN_PASSWORD` trong `erpnext/.env` để ghi nhớ nếu cần quản trị về sau (chú ý biến này chỉ dùng khi tạo site mới từ đầu).

---

## 3. Hướng dẫn sử dụng theo quy trình nghiệp vụ

ERPNext tổ chức giao diện theo các **Workspace** ở thanh bên trái. Quy trình khép kín từ tiếp cận khách hàng đến thu tiền diễn ra như sau:

```text
Lead (Khách tiềm năng)
  └─▶ Opportunity (Cơ hội bán hàng)
        └─▶ Quotation (Báo giá)
              └─▶ Customer (Khách hàng) + Sales Order (Đơn hàng bán)
                    ├─▶ Delivery Note (Phiếu giao hàng)
                    └─▶ Sales Invoice (Hóa đơn bán hàng)
                          └─▶ Payment Entry (Phiếu thu & theo dõi công nợ)
```

### 3.1. Phân hệ CRM (Quản lý quan hệ khách hàng)
Vào workspace **CRM** ở thanh menu trái:

1. **Quản lý nguồn khách hàng (`Lead Source`):**
   - Khai báo các nguồn như: `Telegram`, `Website`, `Facebook`, `Hotline`, `Giới thiệu` để thống kê hiệu quả từng kênh.
2. **Tạo và chăm sóc `Lead` (Khách tiềm năng):**
   - Vào **CRM → Lead → + Add Lead**.
   - Nhập họ tên, số điện thoại/Zalo/Telegram, email, tên công ty (nếu B2B), `Source` (nguồn đến), `Lead Owner` (nhân viên phụ trách).
   - Trạng thái chính: `Lead` → `Open` → `Replied` → `Opportunity` → `Quotation` → `Converted` / `Do Not Contact`.
   - Trong trang chi tiết Lead có thể tạo **ToDo** (việc cần làm), **Event** (lịch hẹn gọi lại), hoặc thêm **Note / Comment** để lưu lịch sử chăm sóc.
3. **Chuyển đổi thành `Opportunity` (Cơ hội bán hàng):**
   - Khi khách có nhu cầu rõ ràng, ở trang chi tiết Lead nhấn **Create → Opportunity**.
   - Theo dõi giai đoạn bán hàng (`Sales Stage`: Prospecting, Qualification, Proposal/Price Quote, Negotiation...), xác suất chốt (`Probability %`) và giá trị dự kiến (`Opportunity Amount`).
4. **Lập `Quotation` (Báo giá) và chốt `Customer` (Khách hàng):**
   - Từ **Opportunity**, nhấn **Create → Quotation**.
   - Chọn sản phẩm/dịch vụ, số lượng, đơn giá, chiết khấu, điều khoản thanh toán → nhấn **Save** rồi **Submit** để chốt báo giá gửi khách.
   - Khi khách đồng ý mua, chuyển **Lead** thành **Customer** (**Create → Customer**) hoặc hệ thống tự liên kết khi tạo đơn từ báo giá.

### 3.2. Phân hệ Bán hàng (`Selling`) & Kho (`Stock`)
Vào workspace **Selling** và **Stock**:

1. **Khai báo Sản phẩm / Dịch vụ (`Item`):**
   - Vào **Stock → Item → + Add Item**.
   - Nhập `Item Code`, `Item Name`, `Item Group`, đơn vị tính (`Default Unit of Measure`).
   - Nếu là **dịch vụ** không quản lý tồn kho: bỏ chọn **Maintain Stock**. Nếu là hàng hóa vật lý có theo dõi xuất/nhập tồn: giữ chọn **Maintain Stock**.
2. **Thiết lập Bảng giá (`Price List` & `Item Price`):**
   - Vào **Selling → Price List** (mặc định có `Standard Selling`), sau đó vào **Item Price** để gắn giá bán cho từng `Item`.
3. **Tạo Đơn hàng bán (`Sales Order`):**
   - Từ `Quotation` đã Submit, nhấn **Create → Sales Order** (hoặc tạo trực tiếp tại **Selling → Sales Order**).
   - Kiểm tra ngày giao hàng dự kiến (`Delivery Date`), danh sách hàng hóa, thuế/giảm giá → nhấn **Save** → **Submit**.
4. **Xuất kho / Giao hàng (`Delivery Note`):** *(dùng cho hàng hóa có quản lý kho)*
   - Từ `Sales Order` đã Submit, nhấn **Create → Delivery Note**, xác nhận số lượng thực xuất → **Save** → **Submit**.

### 3.3. Phân hệ Kế toán & Công nợ (`Accounting`)
Vào workspace **Accounting**:

1. **Xuất Hóa đơn bán hàng (`Sales Invoice`):**
   - Từ `Sales Order` hoặc `Delivery Note`, nhấn **Create → Sales Invoice**.
   - Kiểm tra hạn thanh toán (`Due Date`), tổng tiền phải thu → **Save** → **Submit**.
   - Khi hóa đơn được Submit, công nợ phải thu của khách hàng tự động được ghi nhận.
2. **Ghi nhận Phiếu thu (`Payment Entry`):**
   - Ngay trên `Sales Invoice` chưa thanh toán hết, nhấn **Create → Payment**.
   - Chọn hình thức thu (`Mode of Payment`: Tiền mặt, Chuyển khoản ngân hàng...), nhập số tiền khách thanh toán (`Paid Amount`), mã giao dịch (`Reference No`) và ngày chứng từ → **Save** → **Submit**.
   - Trạng thái hóa đơn tự động chuyển sang **Partly Paid** (thu một phần) hoặc **Paid** (đã thu đủ).
3. **Theo dõi Công nợ & Hóa đơn quá hạn:**
   - Vào **Accounting → Accounts Receivable** (Báo cáo công nợ phải thu) để lọc theo khách hàng, theo nhóm tuổi nợ (`Ageing`: 0–30, 31–60, 61–90, >90 ngày).
   - Vào danh sách **Sales Invoice** và lọc trạng thái `Overdue` để kiểm tra các hóa đơn đã quá hạn thanh toán.

### 3.4. Quản lý Nhân sự, Phân quyền & Quy trình Phê duyệt (`Workflow`)
Vào **Users** (hoặc tìm `User` trên thanh tìm kiếm `Ctrl + K`):

1. **Tạo tài khoản nhân viên (`User`):**
   - Vào **User → + Add User**, nhập Email, Họ tên, đặt mật khẩu trong mục **Change Password**.
2. **Gán vai trò (`Roles`):**
   - **Sales:** `Sales User` (tạo/xem Lead, Opportunity, Quotation, Sales Order của mình hoặc theo phạm vi được cấp).
   - **Quản lý kinh doanh:** `Sales Manager` (xem báo cáo toàn đội, quản lý Sales Master Data, duyệt giao dịch).
   - **Kế toán:** `Accounts User` / `Accounts Manager` (xử lý Sales Invoice, Payment Entry, xem báo cáo công nợ).
   - **Quản trị hệ thống:** `System Manager` (cấu hình người dùng, phân quyền, Workflow, API).
3. **Thiết lập Quy trình phê duyệt (`Workflow`) — ví dụ: Duyệt giảm giá vượt trần:**
   - Tìm `Workflow` trên thanh tìm kiếm (`Ctrl + K`) → **+ Add Workflow**.
   - **Document Type:** chọn `Quotation` hoặc `Sales Order`.
   - Khai báo các trạng thái (`States`), ví dụ: `Draft` → `Pending Approval` (do `Sales User` gửi) → `Approved` / `Rejected` (chỉ `Sales Manager` mới có quyền chuyển).
   - Khai báo các chuyển đổi (`Transitions`) kèm **Condition** (ví dụ: `doc.additional_discount_percentage > 10` mới bắt buộc chuyển qua `Pending Approval`).

---

## 4. Kết nối API / Webhook (tích hợp AI / Telegram sau này)

ERPNext cung cấp sẵn REST API chuẩn Frappe cho mọi DocType (`Lead`, `Opportunity`, `Customer`, `Sales Order`, `Sales Invoice`...), thuận tiện để kết nối với bot Telegram hoặc pipeline AI trong thư mục `CRM/`.

### Bước 1: Tạo API Key & API Secret
1. Đăng nhập bằng tài khoản dùng để tích hợp (hoặc tạo một User riêng cho bot, ví dụ `bot@company.local`, gán quyền `Sales User`).
2. Vào **User → chọn tài khoản → mục API Access**.
3. Nhấn **Generate Keys**.
4. Sao chép và lưu lại ngay **API Secret** *(chỉ hiển thị một lần)* cùng với **API Key**.

Header xác thực cho mọi request:
```http
Authorization: token <API_KEY>:<API_SECRET>
```

### Bước 2: Ví dụ gọi REST API (PowerShell / curl)

- **Kiểm tra kết nối (`ping`):**
  ```powershell
  Invoke-RestMethod "http://localhost:8080/api/method/ping"
  ```

- **Tạo mới một `Lead` từ bot Telegram / AI:**
  ```powershell
  $headers = @{
    "Authorization" = "token <API_KEY>:<API_SECRET>"
    "Content-Type"  = "application/json"
  }
  $body = @{
    first_name = "Nguyễn Văn A"
    mobile_no  = "0901234567"
    source     = "Telegram"
    status     = "Lead"
    notes      = @(@{ note = "Khách hỏi báo giá qua Telegram" })
  } | ConvertTo-Json -Depth 4

  Invoke-RestMethod -Uri "http://localhost:8080/api/resource/Lead" -Method Post -Headers $headers -Body $body
  ```

- **Lấy danh sách `Opportunity` đang mở:**
  ```powershell
  $headers = @{ "Authorization" = "token <API_KEY>:<API_SECRET>" }
  Invoke-RestMethod -Uri 'http://localhost:8080/api/resource/Opportunity?fields=["name","party_name","status","opportunity_amount"]&limit_page_length=20' -Headers $headers
  ```

- **Cấu hình Webhook đẩy sự kiện ra ngoài:**
  - Tìm `Webhook` trên thanh tìm kiếm `Ctrl + K` → **+ Add Webhook**.
  - Chọn `Webhook DocType` (ví dụ `Lead` hoặc `Sales Order`), sự kiện (`after_insert`, `on_submit`, `on_update`), nhập URL nhận của dịch vụ ngoài (như FastAPI/Telegram service) và chọn các trường JSON cần gửi.

---

## 5. Vận hành Docker, Sao lưu & Xử lý sự cố

Mọi lệnh dưới đây chạy trong PowerShell tại thư mục `erpnext/` (hoặc truyền `-f erpnext/compose.yaml` từ thư mục gốc workspace).

### Các lệnh vận hành hằng ngày
```powershell
cd stacks/erpnext

# Khởi động toàn bộ hệ thống (chạy nền)
docker compose up -d

# Kiểm tra trạng thái các container
docker compose ps -a

# Xem log của backend hoặc create-site
docker compose logs -f backend
docker compose logs --tail 100 create-site

# Tạm dừng hệ thống (GIỮ NGUYÊN toàn bộ dữ liệu)
docker compose stop

# Tắt và gỡ container nhưng GIỮ NGUYÊN volume dữ liệu
docker compose down
```

> **Cảnh báo:** Tuyệt đối **không** chạy `docker compose down -v` trên môi trường đang có dữ liệu thật vì tham số `-v` sẽ xóa sạch toàn bộ volume `db-data`, `sites`, `logs` và `redis-queue-data`.

### Sao lưu dữ liệu (`Backup`)
Chạy lệnh `bench backup` bên trong container `backend` rồi chép file sao lưu ra máy host:

```powershell
# 1. Tạo bản sao lưu database + file đính kèm trong container
docker compose exec backend bench --site frontend backup --with-files

# 2. Liệt kê file backup vừa tạo
docker compose exec backend ls -lh /home/frappe/frappe-bench/sites/frontend/private/backups

# 3. Copy toàn bộ thư mục backups ra máy host (thư mục erpnext/backups)
New-Item -ItemType Directory -Force -Path .\backups | Out-Null
docker cp erpnext-backend-1:/home/frappe/frappe-bench/sites/frontend/private/backups/. .\backups\
```

### Đổi mật khẩu Administrator bằng CLI (khi quên mật khẩu)
```powershell
docker compose exec backend bench --site frontend set-admin-password "MatKhauMoiCuaBan"
```

### Reset sạch hệ thống để cài lại từ đầu (chỉ dùng khi thử nghiệm)
```powershell
cd stacks/erpnext
docker compose down -v
docker compose up -d
```

### Xử lý các lỗi thường gặp
| Hiện tượng | Nguyên nhân thường gặp | Cách xử lý |
|---|---|---|
| Mở `http://localhost:8080` báo lỗi kết nối hoặc `502 Bad Gateway` | Lần khởi tạo đầu tiên `create-site` đang cài database hoặc `backend` vừa khởi động | Chạy `docker compose ps -a` và `docker compose logs -f create-site`; đợi `create-site` thoát với mã `0` rồi tải lại trang |
| Cổng `8080` báo `port is already allocated` | Có ứng dụng khác trên máy đang dùng cổng `8080` | Sửa `ERPNEXT_PORT=8088` trong `erpnext/.env`, sau đó chạy lại `docker compose up -d` và truy cập `http://localhost:8088` |
| Không đăng nhập được bằng `admin` | Đã đổi mật khẩu trước đó hoặc gõ sai | Chạy lệnh `bench --site frontend set-admin-password ...` ở mục trên |
| Quên thao tác tìm màn hình nào trong ERPNext | Giao diện ERPNext rất nhiều DocType | Bấm `Ctrl + K` (hoặc ô Search trên cùng) và gõ tên tiếng Anh/tiếng Việt như `Lead`, `Opportunity`, `Workflow`, `User` |

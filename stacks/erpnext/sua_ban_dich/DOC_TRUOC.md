# Sửa bản dịch tiếng Việt sai trên ERPNext

Dùng tính năng **Bản dịch (Translation)** có sẵn, không sửa mã nguồn. Áp dụng cho mọi người dùng chọn tiếng Việt.

Danh sách từ nằm trong `ban_dich_vi.csv`.

Thêm bản dịch (dòng đã có bản dịch riêng sẽ được giữ nguyên):

```powershell
python chay.py apply
```

Gỡ đúng những bản dịch trong danh sách:

```powershell
python chay.py rollback
```

Chạy hai lệnh trên khi đang đứng trong thư mục này và container `erpnext-backend-1` đang chạy. Sau đó tải lại trang (Ctrl + Shift + R).

Sửa lẻ trên giao diện: Ctrl + K → `Translation`.

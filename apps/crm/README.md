# CRM — Gemini Decision 1 + Edge TTS (Vivienne Multilingual)

## 1. Kết quả kiểm tra chức năng STT của `gemini-decision-1`

- **Model:** `gemini-decision-1` (endpoint `v1beta/decisions`, method `createDecision`)
- **Giới hạn token:** `inputTokenLimit = 262,144`, `outputTokenLimit = 1` (Decisions API luôn trả `total_output_tokens = 0`)
- **STT xuất văn bản (Text Transcription):** **Không hỗ trợ** (`generateContent` và `interactions` đều trả HTTP `404` với `gemini-decision-1`; model không sinh text transcript). Nếu cần xuất nguyên văn text STT, dùng `gemini-3.5-transcribe` hoặc `gemini-4-hydrogen`.
- **Nghe & phân loại Audio trực tiếp (Native Audio Input):** **Có sẵn**. `gemini-decision-1` nhận trực tiếp file audio (`audio/mp3`, `audio/wav`, v.v.) trong `input` và đánh giá lời nói bên trong audio trong một lượt prefill duy nhất mà **không cần bước STT trung gian**.

## 2. Cấu trúc thư mục `CRM`

- `.env` / `.env.example` / `config.py`: Cấu hình API key, model `gemini-decision-1`, giọng Edge TTS `fr-FR-VivienneMultilingualNeural` và ngưỡng quyết định (`ORDER_CONFIDENCE_THRESHOLD=0.5`).
- `decision_client.py`: Client gọi `gemini-decision-1` (tự dùng `google-genai >= 3.2.0` `client.decisions.create` nếu có, hoặc fallback chuẩn sang REST `POST /v1beta/decisions`).
- `stt_checker.py`: Script/hàm kiểm tra khả năng STT truyền thống vs native audio input của `gemini-decision-1`.
- `tts_generator.py`: Tạo audio bằng `edge-tts` với giọng **Vivienne Multilingual** (`fr-FR-VivienneMultilingualNeural`).
- `crm_router.py`: Nhận audio đầu vào, hỏi `gemini-decision-1` đồng thời 2 câu `noul` trong 1 lượt (`order_intent` hiểu cả từ đồng nghĩa như *"chốt đơn"*, *"lên đơn"*, *"muốn mua"*, *"lấy cho anh"* và `exact_keyword` kiểm tra khớp đúng cụm *"đặt hàng"*), mặc định dùng chế độ **`intent`** (có thể chuyển sang `keyword`) và chọn câu trả lời + file audio tương ứng:
  - Nghe thấy **`đặt hàng`** → `"em đã nhận được thông tin của anh rồi ạ"` ([`audio/01_da_nhan_thong_tin.mp3`](audio/01_da_nhan_thong_tin.mp3))
  - Không nghe thấy **`đặt hàng`** → `"em chưa nhận thông tin và em có thể giúp gì cho anh"` ([`audio/02_chua_nhan_thong_tin.mp3`](audio/02_chua_nhan_thong_tin.mp3))
- `audio/`: 2 file audio phản hồi Edge TTS Vivienne Multilingual đã tạo sẵn.
- `samples/`: 2 file audio mẫu Edge TTS Vivienne Multilingual dùng để test nhánh có / không có từ `"đặt hàng"`.
- `scenario_tree.py`: Cây kịch bản đa tầng gồm 5 nhánh gốc (`dat_hang`, `hoi_gia`, `ship_giao_hang`, `bao_hanh`, `gap_nhan_vien`) và 6 nhánh con QA / ghi nhận thông tin (`provide_customer_info`, `qa_price_detail`, `qa_shipping_time`, `qa_warranty_policy`, `switch_to_order`, `confirm_end`), kèm lớp bảo vệ chống nói đùa ép toàn bộ trường CRM về `null`.
- `customer_extractor.py` & `customer_db.py`: Khi `gemini-decision-1` xác nhận khách đang đọc tên / SĐT (`provide_customer_info`), file WAV/MP3 được đẩy xuống **System 2 (`gemini-3.1-flash-lite`)** để trích xuất JSON (`customer_name`, `phone`, `address`, `product_note`, `transcript`) và tự động lưu vào `customers.db`.
- `main.py`: CLI chạy kiểm tra STT, tạo audio, định tuyến file audio, test chuỗi TTS, chạy demo chống nói đùa (`demo-joke`) hoặc chạy web server.
- `web/server.py` & `web/static/index.html`: Giao diện web nói chuyện thử trực tiếp dùng **Silero VAD** mã nguồn mở (`@ricky0123/vad-web` + `onnxruntime-web`, kèm chế độ fallback **Energy/RMS VAD**), cho phép chỉnh **khoảng lặng (`redemptionMs`)**, ngưỡng phát hiện giọng nói, cắt đoạn 16kHz PCM WAV gửi `gemini-decision-1` và phát lại audio **Vivienne Multilingual**.
- `tests/test_crm.py`: Unit test bằng `pytest`.

## 3. Lệnh sử dụng

```powershell
cd apps/crm

# Khởi chạy trang web nói chuyện thử (VAD -> WAV -> gemini-decision-1 -> Edge TTS)
python main.py web --port 8787
# Sau đó mở trình duyệt tại: http://127.0.0.1:8787

# Kiểm tra STT & native audio của gemini-decision-1
python main.py check-stt

# Tạo 2 file audio phản hồi Vivienne Multilingual (và 2 file mẫu)
python main.py generate-audio

# Chạy demo đầy đủ (check STT + tạo audio + test cả 2 nhánh)
python main.py demo

# Kiểm tra một file audio bất kỳ
python main.py route samples/sample_co_dat_hang.mp3

# Tổng hợp TTS từ câu bất kỳ rồi cho gemini-decision-1 nghe & phản hồi
python main.py route-tts "Anh muốn đặt hàng hai hộp nhé"

# Chạy unit test
pytest -v
```

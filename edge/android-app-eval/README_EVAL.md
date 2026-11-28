# README_EVAL

- Tên đội: BKMEETING
- Cặp ngôn ngữ đăng ký: VI⇄EN, VI⇄KO, VI⇄ZH (app hỗ trợ cả 6 chiều: vi2en, en2vi, vi2ko, ko2vi, vi2zh, zh2vi)
- Cách đóng gói: apk (kèm models.zip)
- Thiết bị và hệ điều hành trong video demo: tablet họp Qualcomm QCS8550 "Tablet_Meeting" (Android 13) và Samsung Galaxy S25 Ultra SM-S938B (Snapdragon 8 Elite SM8750, Android 17). Hai video dùng cùng một APK.
- Tổng thời gian chạy hết bộ observe data (phút), để BGK sắp lịch chấm: khoảng 15 phút cho 905 câu (cả 6 chiều) trên tablet QCS8550, đo được 14.9 phút gồm cả 27 s nạp model; trung bình khoảng 0.95 s mỗi câu. Lần chạy đầu cộng thêm vài phút giải nén models.zip.

## Riêng cho app
- Package ID hoặc Bundle ID: `vn.cabin.translate`
- Tên activity chính (Android): `vn.cabin.translate/.MainActivity` (LAUNCHER). Mở dự phòng: `adb shell am start -n vn.cabin.translate/.MainActivity`
- Có nộp kèm models.zip không, nếu có thì đẩy vào đường dẫn nào: **Có.** Đẩy vào **`/sdcard/CabinTranslation/models.zip`**:
  ```bash
  adb shell mkdir -p /sdcard/CabinTranslation
  adb push models.zip /sdcard/CabinTranslation/models.zip
  ```
  Lần mở đầu tiên, app tự giải nén ra `/sdcard/CabinTranslation/models/` (zip không nén, mất khoảng 1–3 phút, màn hình hiện tiến độ), sau đó mới vào vòng dịch. Nếu muốn, BGK có thể tự giải nén trước: `unzip models.zip` rồi `adb push models/. /sdcard/CabinTranslation/models/`. Danh sách SHA-256 của từng file model nằm trong `models_sha256.txt` (có cả trong zip). App không tải gì từ mạng.
- Có nhận input.zip không (iOS): Không áp dụng (Android).
- Phiên bản Xcode và phiên bản iOS dùng để build và thử (iOS): Không áp dụng.
- Đã nhận UDID của iPhone chấm chưa (iOS): Không áp dụng.

## Riêng cho container
Không áp dụng.

## Riêng cho gói CLI
Không áp dụng.

## Ghi chú thêm
- **Yêu cầu thiết bị:** Android 11 trở lên, chip Qualcomm Snapdragon có GPU Adreno (Gemma 4 E2B chạy trên GPU qua LiteRT-LM), RAM từ 8 GB, trống khoảng 6 GB bộ nhớ (2.8 GB models.zip + 2.8 GB sau khi giải nén; có thể xoá models.zip sau lần chạy đầu). Đã thử: QCS8550 (Android 13) và SM8750 (Android 17).
- **Quyền:** chỉ cần `MANAGE_EXTERNAL_STORAGE` (BGK cấp bằng `adb shell appops set --uid vn.cabin.translate MANAGE_EXTERNAL_STORAGE allow`). Trong eval mode app không xin quyền micro, không mở mic, không phát loa.
- **Pipeline và model giữ nguyên như bản demo v1.1:** cùng engine `libcabin_edge.so`, cùng thư viện (LiteRT-LM, sherpa-onnx 1.13.8, ONNX Runtime, ViFastTts), cùng config và prompt, cùng các file model. Bản này (1.2-eval) chỉ thêm phần đọc file âm thanh và ghi kết quả ra file. Vì APK được build lại nên SHA-256 của APK khác bản quay video; SHA-256 của từng file model nằm trong `models_sha256.txt` để đối chiếu.
  - ASR: Zipformer-30M RNNT (VI), X-ASR Zipformer zh-en (EN, ZH), Zipformer Korean (KO); sherpa-onnx int8 trên CPU.
  - Dịch: Gemma 4 E2B (LiteRT-LM, GPU), mỗi câu một lần gọi, không dùng ngữ cảnh câu trước.
  - TTS: ViFastTts (VI), Piper lessac-medium (EN), Supertonic-2 (KO), Matcha zh-baker + Vocos (ZH); CPU.
- **Âm thanh đầu ra:** WAV PCM 16-bit mono, giữ tần số mẫu gốc của TTS (22.05 kHz, 24 kHz hoặc 44.1 kHz). Âm lượng được chuẩn hoá về −23 LUFS (BS.1770, có gating), đỉnh luôn ≤ −1 dBFS, không clipping.
- **Đầu vào:** đọc được mọi WAV PCM 8/16/24/32-bit hoặc float, mono hoặc stereo; nếu không phải 16 kHz mono thì app tự chuyển trước khi đưa vào pipeline.
- **Trạng thái:** `empty` khi ASR không nhận ra lời nói hoặc TTS không sinh ra âm thanh; `error` khi file đầu vào hỏng hoặc thiếu, hoặc engine lỗi; `timeout` khi một câu quá 60 s (app kill engine, nạp lại model rồi chạy tiếp câu sau); `unsupported` khi chiều dịch không nằm trong 6 chiều trên.
- **duration_ms** tính từ lúc đọc file âm thanh đầu vào đến lúc ghi xong file WAV đầu ra; không tính thời gian nạp model và ghi CSV/log. `elapsed_s` trong `DONE` là tổng thời gian chạy thực, đo bằng đồng hồ đơn điệu và cộng dồn qua các lần chạy lại (không phụ thuộc giờ hệ thống), nên có cả thời gian nạp model.
- **Chạy lại sau sự cố:** nếu `output/STARTED` đã có, app giữ nguyên kết quả cũ và chạy tiếp từ id đầu tiên chưa có trong `result.csv`; dòng ghi dở (nếu có) bị cắt bỏ. Mỗi file WAV được fsync (cả file lẫn thư mục) trước khi ghi dòng vào `result.csv`; nếu một dòng `ok` cũ bị mất file WAV sau sự cố thì app tạo lại file đó, không sửa dòng. Model giải nén từ `models.zip` cũng được fsync; chỉ khi đã có file đánh dấu `models/.complete` app mới coi là giải nén xong, và nếu engine không nạp được model thì app tự giải nén lại. Đã thử bằng một lần mất điện thật giữa lượt chạy: sau khi bật máy, app chạy tiếp và đủ kết quả. Eval chạy trong luồng riêng, có cờ chống chạy trùng ở mức tiến trình, có wake lock, `FLAG_KEEP_SCREEN_ON`, và activity khai báo `configChanges` nên xoay máy hay đổi cấu hình không làm mất kết quả.
- **Script tự chạy thử:** `selftest.sh` trong gói chạy đúng 4 bước adb của BTC: cài APK và cấp quyền, đẩy `models.zip` nếu máy chưa có model, đẩy input, mở app, chờ `DONE` rồi kéo `output/` về. Cách dùng: `bash selftest.sh [thư_mục_input] [thư_mục_output]` (mặc định `./input` và `./output`). Nếu tự đẩy input bằng tay trong lúc app đang mở, cần `adb shell am force-stop vn.cabin.translate` rồi mở lại, vì app chỉ kiểm tra `manifest.csv` lúc khởi động.
- Màn hình hiện tiến độ dạng `37/905`, câu đang chạy và số câu ok. Không có `ovac_eval/input/manifest.csv` thì app chạy bình thường như bản demo.
- Khi chạy thử, chúng tôi lấy id theo mẫu `<chiều>_<mã câu gốc>` (ví dụ `vi2ko_VK_0170`), vì bộ VI-KO dùng chung mã cho hai chiều. App không phụ thuộc vào cách đặt id này.
- Giấy phép model: hynt Zipformer VI là CC BY-NC-ND 4.0, giọng ViFastTts là CC BY-NC 4.0; gói chỉ dùng để chấm thi, không thương mại.

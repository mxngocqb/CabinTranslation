# README_EVAL

- Tên đội: BKMEETING
- Cặp ngôn ngữ đăng ký: VI⇄EN, VI⇄KO, VI⇄ZH (hỗ trợ cả 6 chiều: vi2en, en2vi, vi2ko, ko2vi, vi2zh, zh2vi)
- Cách đóng gói: cli (gói `CabinTranslation-VentunoQ-v1.2-eval.tar`). Đội cũng nộp gói apk riêng cho Android (QCS8550, Galaxy S25 Ultra).
- Thiết bị và hệ điều hành trong video demo: Arduino VENTUNO Q (Qualcomm QCS8275, NPU Hexagon, 16 GB RAM), Ubuntu 24.04 LTS aarch64 (video `VentunoQ.mov`, `VentunoQ_LiveTranslation.mov`).
- Tổng thời gian chạy hết bộ observe data (phút), để BGK sắp lịch chấm: khoảng 16 phút cho 905 câu (cả 6 chiều) trên VENTUNO Q với NPU: đo được 977.7 s (16.3 phút) gồm cả thời gian nạp model, trung bình khoảng 1.0 s mỗi câu.

## Riêng cho app
Không áp dụng (gói CLI).

## Riêng cho container
Không áp dụng. Gemma 4 E2B chạy trên NPU Hexagon qua QAIRT/FastRPC, container không dùng được NPU nên đội nộp gói CLI.

## Riêng cho gói CLI
- Thiết bị và hệ điều hành cần chuẩn bị: Arduino VENTUNO Q (QCS8275) với Ubuntu 24.04 aarch64 như khi xuất xưởng, có driver FastRPC/DSP của Qualcomm (`/lib/aarch64-linux-gnu/libcdsprpc.so.1`, có sẵn trên image). Cần `python3` (có sẵn, chỉ dùng thư viện chuẩn) và khoảng 8 GB trống (gói 3.7 GB + giải nén). Không cần mạng.
- Có bước setup không, có cần quyền quản trị không: Không có bước setup, không cần quyền root. Giải nén rồi chạy:
  ```bash
  tar -xf CabinTranslation-VentunoQ-v1.2-eval.tar
  cd CabinTranslation-VentunoQ-v1.2-eval
  ./run_eval.sh "/duong dan/input" "/duong dan/output"
  echo "ma thoat: $?"
  ```
  User chạy phải có quyền dùng NPU (trên image Arduino, user mặc định `arduino` đã có). Kiểm tra nhanh trước khi chấm (tuỳ chọn): `sh check.sh` → `CHECK PASSED` (kiểm SoC, NPU, thư viện và SHA-256 của mọi file).

## Ghi chú thêm
- **Lệnh chạy:** `./run_eval.sh <input> <output>`, nhận đường dẫn có dấu cách. Tiến độ in ra màn hình dạng `[ovac] 37/905 <id> <status> <ms>` (stdout không đệm). Mã thoát 0 khi đã ghi `output/DONE`. Chỉ một lượt chạy cho mỗi thư mục output tại một thời điểm.
- **Pipeline và model giữ nguyên như bản demo v1.1 trên VENTUNO Q:** cùng engine `cabin_edge_npu`, cùng thư viện (LiteRT-LM 0.18 NPU runtime, QAIRT 2.50, sherpa-onnx 1.13.8, ONNX Runtime, ViFastTts), cùng `config_npu.json`, `prompts.json` và các file model. `run_eval.sh` khởi động engine ở chế độ server trên 127.0.0.1 (cổng ngẫu nhiên) và gửi từng câu vào `/api/translate`, đúng đường đi của một câu nói trên giao diện demo. Bản 1.2-eval chỉ thêm `run_eval.sh` + `eval/run_eval.py` (đọc file âm thanh, ghi kết quả ra file) và để sẵn thư viện QAIRT 2.50 trong `lib_npu/` để chạy offline không cần tải gì.
  - ASR: Zipformer-30M RNNT (VI), X-ASR Zipformer zh-en (EN, ZH), Zipformer Korean (KO); sherpa-onnx int8 trên CPU.
  - Dịch: Gemma 4 E2B (`gemma-4-E2B-it_Qualcomm_QCS8275.litertlm`) trên NPU Hexagon, mỗi câu một lần gọi, không dùng ngữ cảnh câu trước.
  - TTS: ViFastTts (VI), Piper lessac-medium (EN), Supertonic-2 (KO), Matcha zh-baker + Vocos (ZH); CPU.
- **Âm thanh đầu ra:** WAV PCM 16-bit mono, giữ tần số mẫu gốc của TTS (22.05/24/44.1 kHz). Âm lượng chuẩn hoá về −23 LUFS (BS.1770, có gating), đỉnh luôn ≤ −1 dBFS.
- **Đầu vào:** mọi WAV PCM 8/16/24/32-bit hoặc float, mono hoặc stereo; không phải 16 kHz mono thì tự chuyển trước khi vào pipeline.
- **Trạng thái:** `empty` khi ASR không nhận ra lời nói hoặc TTS không sinh âm thanh; `error` khi file đầu vào hỏng/thiếu hoặc engine lỗi; `timeout` khi một câu quá 60 s (kill engine, nạp lại model, chạy tiếp câu sau); `unsupported` khi chiều dịch không nằm trong 6 chiều trên.
- **duration_ms** tính từ lúc đọc file âm thanh đầu vào đến lúc ghi xong file WAV đầu ra, không tính nạp model. `elapsed_s` trong `DONE` là tổng thời gian chạy thực (đồng hồ đơn điệu, cộng dồn qua các lần chạy lại), có cả thời gian nạp model.
- **Chạy lại sau sự cố:** chạy lại đúng lệnh cũ. Nếu `output/STARTED` đã có, chương trình giữ kết quả cũ, cắt dòng ghi dở (nếu có), chạy tiếp từ câu chưa có trong `result.csv`; dòng `ok` mất file WAV thì tạo lại file WAV, không sửa dòng. Mỗi WAV và mỗi dòng CSV đều được fsync.
- Khi chạy thử, đội đặt id theo mẫu `<chiều>_<mã câu gốc>` (ví dụ `vi2ko_VK_0170`) vì bộ VI-KO dùng chung mã cho hai chiều. Chương trình không phụ thuộc cách đặt id.
- **Tự kiểm thử offline:** lượt self-test trong `selftest_output/` chạy trên VENTUNO Q với Wi-Fi đã tắt suốt lượt (Wi-Fi là đường internet duy nhất của board; ssh điều khiển đi qua cổng có dây `end0`). `offline_evidence/network.log` ghi trạng thái mạng mỗi 15 s: không có default route ra ngoài, không có IPv4 ngoài, ping 1.1.1.1 và 8.8.8.8 thất bại, github không truy cập được, socket mạng không phải loopback của engine luôn bằng 0; Wi-Fi được bật lại sau khi xong. Kết quả: 905/905 dòng, 904 `ok` + 1 `empty` (EV-2748, ASR không nhận ra lời nói), mã thoát 0.
- Thư viện QAIRT 2.50 (`lib_npu/libQnn*.so`) là của Qualcomm, theo điều khoản của Qualcomm, chỉ để chấm thi. Giấy phép model: hynt Zipformer VI là CC BY-NC-ND 4.0, giọng ViFastTts là CC BY-NC 4.0; gói chỉ dùng để chấm thi, không thương mại.

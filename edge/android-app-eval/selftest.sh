#!/usr/bin/env bash
# Chạy thử eval mode trên Android, theo các lệnh adb của BTC.
# Cách dùng (chạy trong thư mục gói, cạnh CabinTranslation-eval.apk và models.zip):
#   bash selftest.sh [thư_mục_input] [thư_mục_output]
#   mặc định: input = ./input (chứa manifest.csv và audio/), output = ./output
# Nhiều thiết bị cùng cắm: export ANDROID_SERIAL=<serial> trước khi chạy.
set -e
D="$(cd "$(dirname "$0")" && pwd)"   # thư mục gói
IN="${1:-input}"
OUT="${2:-output}"

# 1. Cài app, cấp quyền, đẩy models (models.zip chỉ đẩy nếu máy chưa có)
adb install -r "$D/CabinTranslation-eval.apk"
adb shell appops set --uid vn.cabin.translate MANAGE_EXTERNAL_STORAGE allow
adb shell mkdir -p /sdcard/CabinTranslation
if ! adb shell "[ -d /sdcard/CabinTranslation/models ] || [ -f /sdcard/CabinTranslation/models.zip ]"; then
  adb push "$D/models.zip" /sdcard/CabinTranslation/models.zip
fi

# 2. Chuẩn bị input. Có manifest.csv thì app vào eval mode
adb shell rm -rf /sdcard/ovac_eval
adb shell mkdir -p /sdcard/ovac_eval/input /sdcard/ovac_eval/output
adb push "$IN/manifest.csv" /sdcard/ovac_eval/input/
adb push "$IN/audio" /sdcard/ovac_eval/input/

# 3. Mở app (tắt hẳn trước, vì app chỉ kiểm tra manifest.csv lúc khởi động)
adb shell am force-stop vn.cabin.translate
adb shell monkey -p vn.cabin.translate -c android.intent.category.LAUNCHER 1
# hoặc: adb shell am start -n vn.cabin.translate/.MainActivity

# 4. Chờ đến khi có file DONE rồi lấy kết quả về
until adb shell "[ -f /sdcard/ovac_eval/output/DONE ]"; do sleep 5; done
rm -rf "$OUT"
adb pull /sdcard/ovac_eval/output "$OUT"
cat "$OUT/DONE"

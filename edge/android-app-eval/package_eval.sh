#!/usr/bin/env bash
# Assemble the OneVoice Phase 3 eval package (guide, Step 4):
#   <out>/CabinTranslation-eval.apk   app with eval mode
#   <out>/models.zip                   models (APK would exceed 2 GB), pushed to /sdcard/CabinTranslation/models.zip
#   <out>/README_EVAL.md               (copied from edge/android-app-eval/README_EVAL.md)
#   <out>/manifest.csv + selftest_output/
#   <out>/checksums.txt                SHA-256 of every submitted file
#
#   SERIAL=<adb-serial> bash edge/android-app-eval/package_eval.sh <apk> <selftest_input_dir> <selftest_output_dir> <out_dir>
# Models are taken from MODELS_DIR if set, otherwise pulled from the device's /sdcard/CabinTranslation/models.
set -euo pipefail
APK="$1"; IN="$2"; SOUT="$3"; OUT="$4"
HERE="$(cd "$(dirname "$0")" && pwd)"
A="adb ${SERIAL:+-s $SERIAL}"
# exactly the model entries referenced by assets/config.template.json (the device pipeline)
ENTRIES=$(grep -o '/data/local/tmp/cabin/models/[^/"]*' "$HERE/app/src/main/assets/config.template.json" | sed 's|.*/models/||' | sort -u)
mkdir -p "$OUT"
cp "$APK" "$OUT/CabinTranslation-eval.apk"

STAGE="$OUT/.stage"
if [ ! -f "$OUT/models.zip" ]; then
  mkdir -p "$STAGE/models"
  for e in $ENTRIES; do
    if [ -e "$STAGE/models/$e" ]; then continue                 # already staged by an earlier attempt
    elif [ -n "${MODELS_DIR:-}" ]; then cp -R "$MODELS_DIR/$e" "$STAGE/models/"
    else $A pull "/sdcard/CabinTranslation/models/$e" "$STAGE/models/" >/dev/null; fi
  done
  ( cd "$STAGE" && find models -type f -print0 | sort -z | xargs -0 shasum -a 256 > models_sha256.txt \
    && zip -q -0 -r -X ../models.zip models models_sha256.txt )
  cp "$STAGE/models_sha256.txt" "$OUT/models_sha256.txt"
  rm -rf "$STAGE"
fi

cp "$HERE/README_EVAL.md" "$OUT/README_EVAL.md"; cp "$HERE/selftest.sh" "$OUT/selftest.sh"
cp "$IN/manifest.csv" "$OUT/manifest.csv"
rm -rf "$OUT/selftest_output"; cp -R "$SOUT" "$OUT/selftest_output"

( cd "$OUT" && { shasum -a 256 CabinTranslation-eval.apk models.zip README_EVAL.md selftest.sh manifest.csv models_sha256.txt
                 find selftest_output -type f -print0 | sort -z | xargs -0 shasum -a 256; } > checksums.txt )
du -sh "$OUT"/*; head -3 "$OUT/checksums.txt"

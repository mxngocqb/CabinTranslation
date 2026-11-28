#!/usr/bin/env bash
# Build an ovac_eval input folder (manifest.csv + audio/) from per-pair folders of sample WAVs.
#   bash edge/android-app-eval/make_selftest_input.sh <src_root> <out_input_dir> [max_per_pair]
# <src_root>/<pair>/<ID>.wav with pair in vi-en en-vi vi-ko ko-vi vi-zh zh-vi (e.g. adb pull of /data/local/tmp/cabin/data).
# Every file is converted with the organizer's ffmpeg command (mono, 16 kHz, PCM16). id = <direction>_<ID>, '-' -> '_'
# (vi-ko and ko-vi share file IDs, so the direction prefix keeps the audio files apart).
set -euo pipefail
SRC="$1"; OUT="$2"; MAX="${3:-100000}"
mkdir -p "$OUT/audio"
printf 'id,audio,direction\n' > "$OUT/manifest.csv"
for pair in vi-en en-vi vi-ko ko-vi vi-zh zh-vi; do
  [ -d "$SRC/$pair" ] || continue
  dir="${pair/-/2}"
  n=0
  for f in $(ls "$SRC/$pair" | grep -i '\.wav$' | sort); do
    [ "$n" -lt "$MAX" ] || break
    id="${dir}_$(basename "$f" .wav | tr -c 'A-Za-z0-9_\n' '_')"
    ffmpeg -nostdin -loglevel error -y -i "$SRC/$pair/$f" -ac 1 -ar 16000 -c:a pcm_s16le "$OUT/audio/$id.wav"
    printf '%s,audio/%s.wav,%s\n' "$id" "$id" "$dir" >> "$OUT/manifest.csv"
    n=$((n + 1))
  done
done
echo "$(($(wc -l < "$OUT/manifest.csv") - 1)) rows -> $OUT/manifest.csv"

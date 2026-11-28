#!/bin/bash
# Build the eval-mode CLI package for VENTUNO Q (run ON the board, from a copy of edge/ventunoq-linux/).
#   bash eval/make_eval_package.sh [SRC=~/cabin] [OUT_DIR=~] [VERSION=v1.2-eval]
#   -> OUT_DIR/CabinTranslation-VentunoQ-<VERSION>/ (+ .tar): the v1.1 NPU package (same engine, models, configs,
#      prompts) + run_eval.sh + eval/run_eval.py, with the QAIRT 2.50 libs inside lib_npu/ so it runs fully offline.
set -euo pipefail
SRC=${1:-$HOME/cabin}; OUTD=${2:-$HOME}; VER=${3:-v1.2-eval}
HERE=$(cd "$(dirname "$0")/.." && pwd)
bash "$HERE/package.sh" "$SRC" "$OUTD" "$VER" --with-qairt
P=$OUTD/CabinTranslation-VentunoQ-$VER
mkdir -p "$P/eval"
cp "$HERE/eval/run_eval.sh" "$P/run_eval.sh"
cp "$HERE/eval/run_eval.py" "$P/eval/run_eval.py"
[ -f "$HERE/eval/README_EVAL.md" ] && cp "$HERE/eval/README_EVAL.md" "$P/README_EVAL.md"
chmod +x "$P/run_eval.sh" "$P/eval/run_eval.py"
rm -f "$OUTD/CabinTranslation-VentunoQ-$VER.tar"
( cd "$P" && find . -type f ! -name SHA256SUMS ! -path './out/*' ! -path './cache/*' -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS )
( cd "$OUTD" && tar -cf "CabinTranslation-VentunoQ-$VER.tar" "CabinTranslation-VentunoQ-$VER" )
du -sh "$P" "$OUTD/CabinTranslation-VentunoQ-$VER.tar"

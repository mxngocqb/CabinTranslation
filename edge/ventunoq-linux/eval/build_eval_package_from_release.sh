#!/bin/bash
# Build the VENTUNO Q eval-mode CLI package on any host from the v1.1 release assets (no board needed):
#   bash edge/ventunoq-linux/eval/build_eval_package_from_release.sh <release_dir> <out_dir>
# <release_dir> holds CabinTranslation-VentunoQ-v1.1.tar.part-* and qairt-2.50-libs.tar (GitHub release v1.1).
# Result: <out_dir>/CabinTranslation-VentunoQ-v1.2-eval/ = the unchanged v1.1 NPU package (engine, libs, models,
# configs, prompts) + QAIRT 2.50 libs in lib_npu/ (offline: nothing to download) + run_eval.sh + eval/run_eval.py
# + README_EVAL.md, and <out_dir>/CabinTranslation-VentunoQ-v1.2-eval.tar.
set -euo pipefail
REL="$1"; OUT="$2"; VER=v1.2-eval
HERE=$(cd "$(dirname "$0")" && pwd)
P="$OUT/CabinTranslation-VentunoQ-$VER"
mkdir -p "$OUT"; rm -rf "$P" "$OUT/CabinTranslation-VentunoQ-v1.1"
cat "$REL"/CabinTranslation-VentunoQ-v1.1.tar.part-* | tar -xf - -C "$OUT"
mv "$OUT/CabinTranslation-VentunoQ-v1.1" "$P"
tar -xf "$REL/qairt-2.50-libs.tar" -C "$P/lib_npu"
mkdir -p "$P/eval"
cp "$HERE/run_eval.sh" "$P/run_eval.sh"; cp "$HERE/run_eval.py" "$P/eval/run_eval.py"
[ -f "$HERE/README_EVAL.md" ] && cp "$HERE/README_EVAL.md" "$P/README_EVAL.md"
chmod +x "$P/run_eval.sh" "$P/eval/run_eval.py" "$P"/*.sh "$P/cabin_edge" "$P/cabin_edge_npu"
echo "v1.1 package + eval mode ($VER), built $(date -u +%Y-%m-%dT%H:%MZ)" >> "$P/VERSION"
rm -rf "$P/out" "$P/cache"; mkdir -p "$P/out" "$P/cache"
SHA=$(command -v sha256sum >/dev/null && echo "sha256sum" || echo "shasum -a 256")
( cd "$P" && find . -type f ! -name SHA256SUMS ! -name .DS_Store ! -path './out/*' ! -path './cache/*' -print0 | LC_ALL=C sort -z | xargs -0 $SHA > SHA256SUMS )
if tar --version 2>/dev/null | grep -q bsdtar; then TF="--no-xattrs --no-mac-metadata"; else TF=""; fi   # macOS: no Apple metadata
( cd "$OUT" && COPYFILE_DISABLE=1 tar $TF -cf "CabinTranslation-VentunoQ-$VER.tar" "CabinTranslation-VentunoQ-$VER" )
du -sh "$P" "$OUT/CabinTranslation-VentunoQ-$VER.tar"

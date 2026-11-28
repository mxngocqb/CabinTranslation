#!/bin/sh
# OneVoice AI Challenge Phase 3, eval mode (CLI package) for Arduino VENTUNO Q.
#   ./run_eval.sh /path/to/input /path/to/output
# input/manifest.csv + input/audio/*.wav -> output/STARTED, audio/<id>.wav, result.csv, log.txt, DONE.
# Runs the unchanged demo pipeline (cabin_edge_npu: Gemma 4 E2B on the Hexagon NPU, ASR/TTS on CPU), offline.
# Progress is printed to stdout; exit code 0 when output/DONE is written. Re-running resumes after a crash.
# CABIN_BACKEND=gpu|cpu selects the other Gemma builds if they are in the package (default npu).
D=$(cd "$(dirname "$0")" && pwd)
if [ $# -ne 2 ]; then echo "usage: $0 <input_dir> <output_dir>" >&2; exit 2; fi
export PYTHONUNBUFFERED=1
exec python3 -u "$D/eval/run_eval.py" "$1" "$2"

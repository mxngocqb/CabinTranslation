#!/usr/bin/env python3
"""Check an ovac_eval output folder against the organizer checklist (guide, Step 3).

    python3 edge/android-app-eval/check_selftest.py <input_dir> <output_dir>

Checks: result.csv header/rows/order/encoding, wav per ok row (PCM16 mono >=16 kHz, >0 s, peak <= -1 dBFS),
no wav for non-ok rows, STARTED/log.txt/DONE present and DONE format, sum(duration_ms) vs elapsed.
Loudness (LUFS) is measured with ffmpeg ebur128 when ffmpeg is on PATH.
"""
import csv, os, re, shutil, subprocess, sys, wave, array

inp, out = sys.argv[1], sys.argv[2]
fail = []
def check(cond, msg):
    if not cond: fail.append(msg)

man = list(csv.DictReader(open(os.path.join(inp, "manifest.csv"), encoding="utf-8")))
raw = open(os.path.join(out, "result.csv"), "rb").read()
check(not raw.startswith(b"\xef\xbb\xbf"), "result.csv has a BOM")
check(b"\r" not in raw, "result.csv has CR characters")
check(b"\t" not in raw, "result.csv has tab characters")
check(raw.endswith(b"\n"), "result.csv does not end with LF")
lines = raw.decode("utf-8").split("\n")
check(lines[0] == "id,status,output_text,message,duration_ms", f"bad header: {lines[0]!r}")
rows = list(csv.DictReader(raw.decode("utf-8").splitlines()))
check(len(raw.decode("utf-8").rstrip("\n").split("\n")) == len(rows) + 1, "a cell contains a newline")
check([r["id"] for r in rows] == [m["id"] for m in man], f"ids/order differ from manifest ({len(rows)} vs {len(man)} rows)")

stat, peaks, srs, lufs = {}, [], set(), []
for r in rows:
    stat[r["status"]] = stat.get(r["status"], 0) + 1
    check(r["status"] in ("ok", "empty", "error", "timeout", "unsupported"), f"{r['id']}: bad status {r['status']}")
    check(re.fullmatch(r"\d+", r["duration_ms"] or "") is not None, f"{r['id']}: duration_ms not an integer")
    check(len(r["message"]) <= 200, f"{r['id']}: message > 200 chars")
    w = os.path.join(out, "audio", r["id"] + ".wav")
    if r["status"] == "ok":
        if not os.path.exists(w):
            fail.append(f"{r['id']}: ok but no wav"); continue
        with wave.open(w) as f:
            ok_fmt = f.getsampwidth() == 2 and f.getnchannels() == 1 and f.getframerate() >= 16000 and f.getnframes() > 0
            check(ok_fmt, f"{r['id']}: wav not PCM16 mono >=16k or empty")
            srs.add(f.getframerate())
            a = array.array("h", f.readframes(f.getnframes()))
            pk = max(abs(min(a)), abs(max(a))) / 32768 if a else 0
            peaks.append(pk)
            check(0 < pk <= 10 ** (-1 / 20), f"{r['id']}: peak {pk:.3f} above -1 dBFS or silent")
    else:
        check(not os.path.exists(w), f"{r['id']}: status {r['status']} but a wav exists")
        check(bool(r["message"]), f"{r['id']}: status {r['status']} without a message")

for f in ("STARTED", "log.txt", "DONE"):
    check(os.path.exists(os.path.join(out, f)), f"missing output/{f}")
done = open(os.path.join(out, "DONE")).read() if os.path.exists(os.path.join(out, "DONE")) else ""
m = re.fullmatch(r"team=(\S+) total=(\d+) ok=(\d+) elapsed_s=([\d.]+)\n?", done)
check(m is not None, f"DONE line malformed: {done!r}")
if m:
    check(int(m.group(2)) == len(man), "DONE total != manifest rows")
    check(int(m.group(3)) == stat.get("ok", 0), "DONE ok != ok rows")

if shutil.which("ffmpeg"):
    for r in rows[:: max(1, len(rows) // 40)]:
        if r["status"] != "ok": continue
        p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-i", os.path.join(out, "audio", r["id"] + ".wav"),
                            "-af", "ebur128", "-f", "null", "-"], capture_output=True, text=True).stderr
        v = re.findall(r"I:\s+(-?[\d.]+) LUFS", p)
        if v: lufs.append(float(v[-1]))

tot = sum(int(r["duration_ms"] or 0) for r in rows) / 1000
print(f"rows {len(rows)}/{len(man)}  status {stat}")
print(f"sum duration_ms {tot:.1f} s  DONE elapsed_s {m.group(4) if m else '?'}")
if peaks: print(f"peak max {20 * __import__('math').log10(max(peaks)):.1f} dBFS  sample rates {sorted(srs)}")
if lufs: print(f"loudness (ffmpeg ebur128, {len(lufs)} files) min {min(lufs):.1f} max {max(lufs):.1f} LUFS")
print("PASS" if not fail else "FAIL:\n  " + "\n  ".join(fail[:30]))
sys.exit(1 if fail else 0)

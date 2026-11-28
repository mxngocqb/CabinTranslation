#!/usr/bin/env python3
"""OneVoice AI Challenge Phase 3 eval mode, CLI package for Arduino VENTUNO Q (QCS8275, Ubuntu 24.04).

    ./run_eval.sh <input_dir> <output_dir>

Same contract as the Android app (edge/android-app-eval/.../EvalMode.kt), ported 1:1:
  input/manifest.csv (id,audio,direction) + input/audio/*.wav  ->  output/STARTED, audio/<id>.wav, result.csv, log.txt, DONE
Every utterance goes through the unchanged demo pipeline: the cabin_edge_npu engine (Gemma 4 E2B on the Hexagon NPU,
ASR/TTS on CPU) in --serve mode, POST /api/translate exactly as the live demo UI does. Python standard library only
(numpy is used when present, for speed). Exit code 0 when DONE is written.
"""
import base64, csv, fcntl, hashlib, io, json, math, os, re, signal, socket, struct, subprocess, sys, threading, time
import urllib.error, urllib.request
from array import array

try:
    import numpy as np
    if os.environ.get("CABIN_EVAL_NO_NUMPY"): np = None   # test switch for the pure-Python path
except Exception:  # the board image may not have numpy: pure-Python fallback
    np = None

TEAM = "BKMEETING"
HEADER = "id,status,output_text,message,duration_ms"
BUDGET_S = float(os.environ.get("CABIN_EVAL_BUDGET_S", "60"))   # 60 s per sentence (guide); env only for testing
DIRECTIONS = {"vi2en": ("vi", "en"), "en2vi": ("en", "vi"), "vi2zh": ("vi", "zh"),
              "zh2vi": ("zh", "vi"), "vi2ko": ("vi", "ko"), "ko2vi": ("ko", "vi")}
ID_RE = re.compile(r"^[A-Za-z0-9_]+$")
PKG = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # package root (run_eval.sh lives there)
BACKEND = os.environ.get("CABIN_BACKEND", "npu")
TARGET_LUFS = -23.0
PEAK_MAX = 10 ** (-1 / 20) * 0.98            # a hair under -1 dBFS after PCM16 rounding


# ------------------------------------------------------------------------------------------------ files
def fsync_dir(d):
    try:
        fd = os.open(d, os.O_RDONLY)
        try: os.fsync(fd)
        finally: os.close(fd)
    except OSError:
        pass


def write_sync(path, data, append=False):
    with open(path, "ab" if append else "wb") as f:
        f.write(data.encode("utf-8") if isinstance(data, str) else data)
        f.flush(); os.fsync(f.fileno())


def one_line(s, mx=None):
    t = (s or "").replace("\r", " ").replace("\n", " ").replace("\t", " ").strip()
    return t[:mx] if mx and len(t) > mx else t


def csv_field(s):
    return '"' + s.replace('"', '""') + '"' if ("," in s or '"' in s) else s


def csv_rows(text):
    return [r for r in csv.reader(io.StringIO(text))]


# ------------------------------------------------------------------------------------------------ wav
def read_wav(b):
    """Any RIFF/WAVE (PCM 8/16/24/32 or float32, any channels, any chunk order) -> (mono float list/array, sr)."""
    if len(b) < 12 or b[0:4] != b"RIFF" or b[8:12] != b"WAVE":
        raise ValueError("not a RIFF/WAVE file")
    pos, fmt, ch, sr, bits, off, ln = 12, -1, 0, 0, 0, -1, 0
    while pos + 8 <= len(b):
        cid = b[pos:pos + 4]; size = struct.unpack_from("<i", b, pos + 4)[0]; body = pos + 8
        if cid == b"fmt ":
            if size < 16 or body + 16 > len(b): raise ValueError("bad fmt chunk")
            fmt, ch, sr = struct.unpack_from("<HHI", b, body); bits = struct.unpack_from("<H", b, body + 14)[0]
            if fmt == 0xFFFE and size >= 26: fmt = struct.unpack_from("<H", b, body + 24)[0]
        elif cid == b"data":
            off = body; ln = len(b) - body if (size < 0 or body + size > len(b)) else size
            break
        if size < 0: break
        pos = body + size + (size & 1)
    if fmt < 0: raise ValueError("no fmt chunk")
    if off < 0: raise ValueError("no data chunk")
    if not (1 <= ch <= 8 and 4000 <= sr <= 192000): raise ValueError(f"unsupported wav: channels={ch} sr={sr}")
    if not ((fmt == 1 and bits in (8, 16, 24, 32)) or (fmt == 3 and bits == 32)):
        raise ValueError(f"unsupported wav encoding fmt={fmt} bits={bits}")
    bps = bits // 8; frames = ln // (bps * ch); raw = b[off:off + frames * bps * ch]
    if np is not None:
        if fmt == 3: x = np.frombuffer(raw, "<f4").astype(np.float64)
        elif bits == 16: x = np.frombuffer(raw, "<i2") / 32768.0
        elif bits == 8: x = (np.frombuffer(raw, np.uint8).astype(np.float64) - 128) / 128.0
        elif bits == 32: x = np.frombuffer(raw, "<i4") / 2147483648.0
        else:
            u = np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(np.int32)
            v = u[:, 0] | (u[:, 1] << 8) | (u[:, 2] << 16); v = np.where(v >= 1 << 23, v - (1 << 24), v)
            x = v / 8388608.0
        return x.reshape(-1, ch).mean(axis=1), sr
    if fmt == 3: v = array("f"); v.frombytes(raw); sc = 1.0
    elif bits == 16: v = array("h"); v.frombytes(raw); sc = 1 / 32768.0
    elif bits == 32: v = array("i"); v.frombytes(raw); sc = 1 / 2147483648.0
    elif bits == 8: v = [c - 128 for c in raw]; sc = 1 / 128.0
    else:
        v = [int.from_bytes(raw[i:i + 3], "little", signed=True) for i in range(0, len(raw), 3)]; sc = 1 / 8388608.0
    if sys.byteorder != "little" and isinstance(v, array): v.byteswap()
    if ch == 1: return [s * sc for s in v], sr
    return [sum(v[k * ch:(k + 1) * ch]) * sc / ch for k in range(frames)], sr


def resample(x, frm, to):
    if frm == to or len(x) == 0: return x
    n = max(1, len(x) * to // frm)
    if np is not None:
        x = np.asarray(x, np.float64)
        if frm > to and frm // to > 1:
            w = frm // to; k = np.ones(2 * (w // 2) + 1); x = np.convolve(x, k, "same") / np.convolve(np.ones_like(x), k, "same")
        p = np.arange(n) * (frm / to); return np.interp(p, np.arange(len(x)), x)
    src = x
    if frm > to and frm // to > 1:
        w = frm // to; h = w // 2; L = len(x); src = []
        for i in range(L):
            a, b2 = max(0, i - h), min(L, i + h + 1); src.append(sum(x[a:b2]) / (b2 - a))
    out = []; L = len(src)
    for i in range(n):
        p = i * frm / to; k = int(p); fr = p - k
        a = src[min(k, L - 1)]; b2 = src[min(k + 1, L - 1)]; out.append(a + (b2 - a) * fr)
    return out


def wav_bytes(x, sr):
    if np is not None:
        pcm = np.round(np.clip(np.asarray(x, np.float64), -1, 1) * 32767).astype("<i2").tobytes()
    else:
        a = array("h", (int(round(max(-1.0, min(1.0, v)) * 32767)) for v in x))
        if sys.byteorder != "little": a.byteswap()
        pcm = a.tobytes()
    n = len(pcm)
    return b"RIFF" + struct.pack("<I", 36 + n) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, sr, sr * 2, 2, 16) \
        + b"data" + struct.pack("<I", n) + pcm


# ------------------------------------------------------------------------------------------------ loudness (BS.1770)
def _biquad(x, b0, b1, b2, a0, a1, a2):
    b0, b1, b2, a1, a2 = b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0
    if np is not None:
        try:
            from scipy.signal import lfilter  # optional
            return lfilter([b0, b1, b2], [1, a1, a2], x)
        except Exception:
            pass
        x = list(map(float, x))
    o = [0.0] * len(x); x1 = x2 = y1 = y2 = 0.0
    for i, v in enumerate(x):
        y = b0 * v + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
        x2, x1, y2, y1 = x1, v, y1, y; o[i] = y
    return o


def k_weight(x, sr):
    g, q, fc = 4.0, 1 / math.sqrt(2), 1500.0
    a = 10 ** (g / 40); w0 = 2 * math.pi * fc / sr; al = math.sin(w0) / (2 * q); cw = math.cos(w0); sa = 2 * math.sqrt(a) * al
    y = _biquad(x, a * ((a + 1) + (a - 1) * cw + sa), -2 * a * ((a - 1) + (a + 1) * cw), a * ((a + 1) + (a - 1) * cw - sa),
                (a + 1) - (a - 1) * cw + sa, 2 * ((a - 1) - (a + 1) * cw), (a + 1) - (a - 1) * cw - sa)
    q, fc = 0.5, 38.0
    w0 = 2 * math.pi * fc / sr; al = math.sin(w0) / (2 * q); cw = math.cos(w0)
    return _biquad(y, (1 + cw) / 2, -(1 + cw), (1 + cw) / 2, 1 + al, -2 * cw, 1 - al)


def integrated_loudness(x, sr):
    y = k_weight(x, sr); block = int(0.4 * sr); step = max(1, int(0.1 * sr)); z = []
    if np is not None:
        y2 = np.asarray(y, np.float64) ** 2
        if len(y2) < block: z = [float(y2.mean())]
        else:
            c = np.concatenate([[0.0], np.cumsum(y2)]); st = np.arange(0, len(y2) - block + 1, step)
            z = list((c[st + block] - c[st]) / block)
    else:
        y2 = [v * v for v in y]
        if len(y2) < block: z = [sum(y2) / len(y2)]
        else:
            c = [0.0]
            for v in y2: c.append(c[-1] + v)
            z = [(c[s + block] - c[s]) / block for s in range(0, len(y2) - block + 1, step)]
    lk = lambda v: -0.691 + 10 * math.log10(v)
    ab = [v for v in z if v > 0 and lk(v) > -70]
    if not ab: return float("-inf")
    rel = lk(sum(ab) / len(ab)) - 10
    gt = [v for v in ab if lk(v) > rel]
    return lk(sum(gt) / len(gt)) if gt else float("-inf")


def normalize(x, sr):
    peak = float(np.max(np.abs(x))) if np is not None else max(abs(v) for v in x)
    if peak < 1e-5: return None, 0.0
    l = integrated_loudness(x, sr)
    gain = 10 ** ((TARGET_LUFS - l) / 20) if math.isfinite(l) else PEAK_MAX / peak
    gain = min(gain, 31.6)
    if peak * gain > PEAK_MAX: gain = PEAK_MAX / peak
    y = (np.asarray(x) * gain) if np is not None else [v * gain for v in x]
    return y, (l + 20 * math.log10(gain) if math.isfinite(l) else float("nan"))


# ------------------------------------------------------------------------------------------------ engine (cabin_edge --serve)
class Engine:
    def __init__(self, out_dir):
        self.proc = None
        self.port = None
        self.log_path = os.path.join("/tmp", f"cabin_eval_engine_{os.getpid()}.log")

    def _free_port(self):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p

    def start(self, langs, timeout=300):
        self.kill()
        self.port = self._free_port()
        env = dict(os.environ)
        if BACKEND == "npu":
            libnpu = os.path.join(PKG, "lib_npu")
            link = os.path.join(libnpu, "libcdsprpc.so")
            if not os.path.exists(link):
                try: os.symlink("/lib/aarch64-linux-gnu/libcdsprpc.so.1", link)
                except OSError: pass
            env["LD_LIBRARY_PATH"] = f"{libnpu}:{os.path.join(PKG, 'lib')}"; env["ADSP_LIBRARY_PATH"] = libnpu
            binp = os.path.join(PKG, "cabin_edge_npu")
        else:
            env["LD_LIBRARY_PATH"] = os.path.join(PKG, "lib"); binp = os.path.join(PKG, "cabin_edge")
        cfg = os.path.join(PKG, f"config_{BACKEND}.json")
        self.logf = open(self.log_path, "ab")
        self.proc = subprocess.Popen([binp, "--config", cfg, "--serve", str(self.port), "--host", "127.0.0.1", "--langs", langs],
                                     cwd=PKG, env=env, stdout=self.logf, stderr=subprocess.STDOUT, start_new_session=True)
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            if self.proc.poll() is not None: return False
            if self.healthy(): return True
            time.sleep(0.5)
        return False

    def healthy(self):
        try:   # the server only listens once every language is loaded and warmed up
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/health", timeout=2) as r: return r.status == 200
        except Exception:
            return False

    def translate(self, wav, src, tgt, timeout):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/translate?src={src}&tgt={tgt}", data=wav,
                                     headers={"Content-Type": "audio/wav"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r: return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try: err = json.loads(e.read().decode("utf-8") or "{}").get("error")
            except Exception: err = None
            return {"error": err or f"HTTP {e.code}"}

    def tail(self, n=600):
        try:
            with open(self.log_path, "rb") as f: return f.read()[-n:].decode("utf-8", "replace")
        except OSError:
            return ""

    def kill(self):
        if self.proc and self.proc.poll() is None:
            try: os.killpg(self.proc.pid, signal.SIGKILL)
            except OSError: pass
            try: self.proc.wait(10)
            except Exception: pass
        self.proc = None


# ------------------------------------------------------------------------------------------------ runner
class Runner:
    def __init__(self, inp, out):
        self.inp, self.out = os.path.abspath(inp), os.path.abspath(out)
        self.audio = os.path.join(self.out, "audio")
        self.logp = os.path.join(self.out, "log.txt"); self.result = os.path.join(self.out, "result.csv")
        self.started = os.path.join(self.out, "STARTED")
        self.engine = Engine(self.out)
        self.session = time.monotonic(); self.prior_ms = 0; self.started_ms = int(time.time() * 1000)

    def log(self, i, what):
        t = time.time(); lt = time.localtime(t)
        line = time.strftime("%Y-%m-%dT%H:%M:%S", lt) + f".{int(t * 1000) % 1000:03d}" + time.strftime("%z", lt) \
            + f" [{i or '-'}] {one_line(what)}\n"
        try: write_sync(self.logp, line, append=True)
        except OSError: pass

    def elapsed_ms(self): return self.prior_ms + int((time.monotonic() - self.session) * 1000)
    def save_elapsed(self): write_sync(self.started, f"started_ms={self.started_ms}\nelapsed_ms={self.elapsed_ms()}\n")

    def repair_result(self):
        if not os.path.exists(self.result) or os.path.getsize(self.result) == 0:
            write_sync(self.result, HEADER + "\n"); return
        b = open(self.result, "rb").read()
        if not b.endswith(b"\n"):
            keep = b.rfind(b"\n") + 1
            with open(self.result, "r+b") as f: f.truncate(keep); f.flush(); os.fsync(f.fileno())
            self.log("", "result.csv: removed a partial last line")
            if keep == 0: write_sync(self.result, HEADER + "\n")

    def count_ok(self):
        try: return sum(1 for r in csv_rows(open(self.result, encoding="utf-8").read())[1:] if len(r) > 1 and r[1] == "ok")
        except OSError: return 0

    def start_engine(self, langs):
        lg = ",".join(langs if "vi" in langs else ["vi"] + langs)
        for attempt in (1, 2):
            self.log("", f"engine start (backend={BACKEND}, langs={lg}, attempt {attempt})")
            t0 = time.monotonic()
            if self.engine.start(lg):
                self.log("", f"engine ready in {int((time.monotonic() - t0) * 1000)} ms"); return True
            self.log("", "engine start failed: " + one_line(self.engine.tail(), 600)); self.engine.kill()
        return False

    def process_one(self, i, rel, d):
        """-> (status, text, message, ms, restart_engine)"""
        if d not in DIRECTIONS: return "unsupported", "", f"unsupported direction '{d}'", 0, False
        if not ID_RE.match(i): self.log(i, "warning: id has characters outside [A-Za-z0-9_]")
        src, tgt = DIRECTIONS[d]
        inf = os.path.join(self.inp, rel); outf = os.path.join(self.audio, i + ".wav")
        t0 = time.monotonic()                                   # start: reading the input audio
        self.log(i, f"read {rel} ({d})")
        box = {}

        def work():
            try:
                try:
                    with open(inf, "rb") as f: x, sr = read_wav(f.read())
                except Exception as e:
                    box["r"] = ("error", "", f"cannot read input audio: {e}"); return
                if len(x) == 0: box["r"] = ("error", "", "input audio has no samples"); return
                x16 = resample(x, sr, 16000)
                self.log(i, f"pipeline ASR->MT->TTS {src}->{tgt}, {len(x16) / 16000:.2f} s audio")
                r = self.engine.translate(wav_bytes(x16, 16000), src, tgt, BUDGET_S + 5)
                if "error" in r: box["r"] = ("error", "", f"engine: {r['error']}"); return
                asr = (r.get("mt_in") or r.get("asr") or "").strip(); hyp = (r.get("hyp") or "").strip()
                self.log(i, f"asr=[{asr[:150]}] hyp=[{hyp[:150]}] asr_ms={int(r.get('asr_ms', 0))} "
                            f"mt_ms={int(r.get('mt_ms', 0))} tts_ms={int(r.get('tts_ms', 0))}")
                if not asr: box["r"] = ("empty", "", "ASR recognized no speech"); return
                if not hyp: box["r"] = ("empty", "", "translation is empty"); return
                b64 = r.get("audio_b64") or ""
                if not b64: box["r"] = ("empty", hyp, "TTS produced no audio"); return
                y, osr = read_wav(base64.b64decode(b64))
                if len(y) == 0: box["r"] = ("empty", hyp, "TTS produced no audio"); return
                if osr < 16000: y = resample(y, osr, 16000); osr = 16000
                g, lufs = normalize(y, osr)
                if g is None: box["r"] = ("empty", hyp, "TTS produced silence"); return
                write_sync(outf, wav_bytes(g, osr)); fsync_dir(self.audio)
                self.log(i, f"wrote audio/{i}.wav sr={osr} {len(g) / osr:.2f} s, loudness {lufs:.1f} LUFS")
                box["r"] = ("ok", hyp, "")
            except Exception as e:
                box["exc"] = e

        th = threading.Thread(target=work, daemon=True); th.start(); th.join(BUDGET_S)
        ms = int((time.monotonic() - t0) * 1000)                # end: output wav written
        if th.is_alive():
            self.log(i, f"timeout after {int(BUDGET_S * 1000)} ms: killing and restarting the engine")
            self.engine.kill()
            try: os.remove(outf)
            except OSError: pass
            return "timeout", "", "sentence exceeded 60 s", ms, True
        if "exc" in box:
            e = box["exc"]; self.log(i, f"error: {type(e).__name__}: {e}")
            try: os.remove(outf)
            except OSError: pass
            restart = not self.engine.healthy()
            if restart: self.log(i, "engine not healthy, restarting"); self.engine.kill()
            return "error", "", f"{type(e).__name__}: {e}", ms, restart
        st, text, msg = box["r"]
        restart = st == "error" and msg.startswith("engine:") and not self.engine.healthy()
        return st, text, msg, ms, restart

    def append_row(self, i, st, text, msg, ms):
        t = text if st == "ok" else ""
        write_sync(self.result, ",".join([i, st, csv_field(one_line(t)), csv_field(one_line(msg, 200)), str(ms)]) + "\n", append=True)
        if st != "ok":
            try: os.remove(os.path.join(self.audio, i + ".wav"))
            except OSError: pass

    def run(self):
        os.makedirs(self.out, exist_ok=True)
        done_ids, ok_ids = [], set()
        if not os.path.exists(self.started):                  # fresh run: clear only the contents of output/
            for n in os.listdir(self.out):
                p = os.path.join(self.out, n)
                if os.path.isdir(p) and not os.path.islink(p):
                    import shutil; shutil.rmtree(p)
                else: os.remove(p)
            os.makedirs(self.audio, exist_ok=True)
            write_sync(self.logp, ""); write_sync(self.result, HEADER + "\n")
            self.save_elapsed()
            ver = open(os.path.join(PKG, "VERSION")).read().strip() if os.path.exists(os.path.join(PKG, "VERSION")) else "?"
            un = os.uname()
            self.log("", f"eval start (fresh run), CabinTranslation VENTUNO Q CLI {ver}, team {TEAM}, host {un.nodename} "
                         f"{un.sysname} {un.release} {un.machine}, backend {BACKEND}")
        else:
            os.makedirs(self.audio, exist_ok=True)
            st = open(self.started).read()
            m = re.search(r"started_ms=(\d+)", st); self.started_ms = int(m.group(1)) if m else self.started_ms
            m = re.search(r"elapsed_ms=(\d+)", st); self.prior_ms = int(m.group(1)) if m else 0
            for n in os.listdir(self.audio):
                if n.endswith(".part"): os.remove(os.path.join(self.audio, n))
            self.repair_result()
            for r in csv_rows(open(self.result, encoding="utf-8").read())[1:]:
                if r: done_ids.append(r[0]); (ok_ids.add(r[0]) if len(r) > 1 and r[1] == "ok" else None)
            self.log("", f"eval resume: STARTED exists, {len(done_ids)} rows already in result.csv, {self.prior_ms // 1000} s elapsed before")
        done_set = set(done_ids)

        rows = [r for r in csv_rows(open(os.path.join(self.inp, "manifest.csv"), encoding="utf-8-sig").read()) if any(c.strip() for c in r)]
        if not rows: raise SystemExit("manifest.csv is empty")
        head = [c.strip().lower() for c in rows[0]]
        try: ci, ca, cd = head.index("id"), head.index("audio"), head.index("direction")
        except ValueError: raise SystemExit("manifest header must be id,audio,direction")
        g = lambda r, k: r[k].strip() if k < len(r) else ""
        items = [(g(r, ci), g(r, ca), g(r, cd).lower()) for r in rows[1:]]
        # result.csv is written in manifest order: the first len(done_ids) manifest rows are done (robust to repeated
        # ids); fall back to matching by id if the order does not line up
        k = len(done_ids)
        if k <= len(items) and all(items[j][0] == done_ids[j] for j in range(k)):
            todo = items[k:]
        else:
            todo = [it for it in items if it[0] not in done_set]
        repair = [it for it in items[:len(items) - len(todo)] if it[0] in ok_ids and (not os.path.isfile(os.path.join(self.audio, it[0] + ".wav"))
                                                             or os.path.getsize(os.path.join(self.audio, it[0] + ".wav")) <= 44)]
        self.log("", f"manifest: {len(items)} rows, {len(todo)} to run" + (f", {len(repair)} ok rows lack their wav" if repair else ""))
        total, done, ok = len(items), len(items) - len(todo), self.count_ok()

        if todo or repair:
            langs = []
            for it in repair + todo:
                for l in DIRECTIONS.get(it[2], ()):
                    if l not in langs: langs.append(l)
            eng_ok = self.start_engine(langs) if langs else False
            for i, rel, d in repair:
                if not eng_ok: break
                st, *_r, restart = self.process_one(i, rel, d)
                self.log(i, f"re-synthesized missing wav: {st}")
                if st != "ok":
                    try: os.remove(os.path.join(self.audio, i + ".wav"))
                    except OSError: pass
                if restart: eng_ok = self.start_engine(langs)
            for i, rel, d in todo:
                try: os.remove(os.path.join(self.audio, i + ".wav"))      # leftover of an interrupted sentence
                except OSError: pass
                if not eng_ok and d in DIRECTIONS: st, text, msg, ms, restart = "error", "", "engine failed to start (see log.txt)", 0, False
                else: st, text, msg, ms, restart = self.process_one(i, rel, d)
                self.append_row(i, st, text, msg, ms)
                done += 1; ok += st == "ok"
                print(f"[ovac] {done}/{total} {i} {st} {ms} ms {text[:60]}", flush=True)
                self.log(i, f"result {st} {ms} ms" + (f" msg={msg}" if msg else ""))
                self.save_elapsed()
                if restart: eng_ok = self.start_engine(langs)
            self.engine.kill()

        ok = self.count_ok(); self.save_elapsed(); el = self.elapsed_ms() / 1000
        write_sync(os.path.join(self.out, "DONE"), f"team={TEAM} total={total} ok={ok} elapsed_s={el:.1f}\n")
        fsync_dir(self.out)
        self.log("", f"eval done: total={total} ok={ok} elapsed_s={el:.1f}")
        print(f"DONE team={TEAM} total={total} ok={ok} elapsed_s={el:.1f}", flush=True)


def main():
    if len(sys.argv) != 3:
        print("usage: run_eval.sh <input_dir> <output_dir>", file=sys.stderr); return 2
    inp, out = sys.argv[1], sys.argv[2]
    if not os.path.isfile(os.path.join(inp, "manifest.csv")):
        print(f"no manifest.csv in {inp}", file=sys.stderr); return 2
    os.makedirs(out, exist_ok=True)
    # one run per output folder at a time
    lock = open(os.path.join("/tmp", "cabin_eval_" + hashlib.sha1(os.path.abspath(out).encode()).hexdigest()[:12] + ".lock"), "w")
    try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("another run_eval.sh is already writing to this output folder", file=sys.stderr); return 3
    r = Runner(inp, out)
    def bye(sig, frm):
        r.engine.kill(); sys.exit(130)
    signal.signal(signal.SIGTERM, bye); signal.signal(signal.SIGINT, bye)
    try:
        r.run()
    finally:
        r.engine.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())

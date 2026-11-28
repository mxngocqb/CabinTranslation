package vn.cabin.translate

import android.content.Context
import android.os.Environment
import android.os.PowerManager
import android.util.Base64
import android.util.Log
import java.io.File
import java.io.FileOutputStream
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException
import java.util.concurrent.atomic.AtomicBoolean
import java.util.zip.ZipInputStream
import kotlin.math.abs
import kotlin.math.cos
import kotlin.math.log10
import kotlin.math.pow
import kotlin.math.sin
import kotlin.math.sqrt

/**
 * OneVoice AI Challenge Phase 3 eval mode (organizer guide "Hướng dẫn đóng gói eval mode").
 *
 * If /sdcard/ovac_eval/input/manifest.csv exists at start-up, the app translates every manifest row with exactly the
 * demo pipeline (the same cabin_edge engine, models and config; the WAV goes through the same floatsToWav path as a
 * microphone utterance) and writes output/audio/<id>.wav + output/result.csv instead of using mic and speaker.
 *
 * Runs once per process ([running] flag), on its own threads, never on the UI thread. Inference runs in a worker
 * thread against the engine child process; a sentence over 60 s is abandoned, the engine is killed and restarted.
 */
object EvalMode {
    const val TEAM = "BKMEETING"
    private const val TAG = "CabinEval"
    private const val SENTENCE_BUDGET_MS = 60_000L
    private const val HEADER = "id,status,output_text,message,duration_ms"
    private val DIRECTIONS = mapOf(
        "vi2en" to ("vi" to "en"), "en2vi" to ("en" to "vi"),
        "vi2zh" to ("vi" to "zh"), "zh2vi" to ("zh" to "vi"),
        "vi2ko" to ("vi" to "ko"), "ko2vi" to ("ko" to "vi"))
    private val ID_RE = Regex("^[A-Za-z0-9_]+$")

    val root: File get() = File(Environment.getExternalStorageDirectory(), "ovac_eval")
    private val inDir get() = File(root, "input")
    private val outDir get() = File(root, "output")
    val manifest: File get() = File(inDir, "manifest.csv")

    /** True when the app must start in eval mode (needs "All files access", which the judges grant via appops). */
    fun requested(): Boolean = try { manifest.isFile } catch (_: Exception) { false }

    // ---- progress, read by the UI every 500 ms
    private val running = AtomicBoolean(false)
    @Volatile var total = 0; private set
    @Volatile var done = 0; private set
    @Volatile var ok = 0; private set
    @Volatile var phase = "Đang chuẩn bị"; private set
    @Volatile var current = ""; private set
    @Volatile var lastLine = ""; private set
    @Volatile var finished = false; private set
    @Volatile var fatal: String? = null; private set

    /** Idempotent: a recreated activity calls this again and nothing restarts. */
    fun start(ctx: Context) {
        if (!running.compareAndSet(false, true)) return
        val app = ctx.applicationContext
        Thread({
            val pm = app.getSystemService(Context.POWER_SERVICE) as PowerManager
            val wl = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "cabin:eval").apply { setReferenceCounted(false) }
            try { wl.acquire(12 * 3600_000L) } catch (_: Exception) {}
            try { Runner(app).run() } catch (t: Throwable) {
                Log.e(TAG, "eval crashed", t); fatal = oneLine(t.toString(), 200); phase = "Lỗi: $fatal"
            } finally { try { wl.release() } catch (_: Exception) {} }
        }, "ovac-eval").apply { isDaemon = false }.start()
    }

    // =================================================================================================== runner
    private class Runner(val ctx: Context) {
        val engine = Engine(ctx)
        val log = File(outDir, "log.txt")
        val result = File(outDir, "result.csv")
        val started = File(outDir, "STARTED")
        var worker: ExecutorService = Executors.newSingleThreadExecutor()
        val ts = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss.SSSZ", Locale.US)

        fun log(id: String, what: String) {
            val line = "${ts.format(Date())} [${id.ifEmpty { "-" }}] ${what.replace('\n', ' ').replace('\r', ' ')}\n"
            Log.i(TAG, line.trim())
            try { FileOutputStream(log, true).use { it.write(line.toByteArray()); it.flush(); it.fd.sync() } } catch (_: Exception) {}
        }

        fun run() {
            outDir.mkdirs()
            val tRun = System.currentTimeMillis()
            sessionStart = android.os.SystemClock.elapsedRealtime()
            // ---- 1. fresh run or resume
            val doneIds = LinkedHashSet<String>()
            val okIds = LinkedHashSet<String>()
            if (!started.exists()) {
                outDir.listFiles()?.forEach { it.deleteRecursively() }     // only the contents: output may be a mount point
                File(outDir, "audio").mkdirs()
                log.writeText("")
                writeSync(result, "$HEADER\n", append = false)
                startedMs = tRun; priorMs = 0
                saveElapsed()
                val ver = try { ctx.packageManager.getPackageInfo(ctx.packageName, 0).versionName } catch (_: Exception) { "?" }
                log("", "eval start (fresh run), app ${ctx.packageName} $ver, team $TEAM, device ${android.os.Build.MODEL} Android ${android.os.Build.VERSION.RELEASE}")
            } else {
                File(outDir, "audio").mkdirs()
                val st = started.readText()
                startedMs = Regex("started_ms=(\\d+)").find(st)?.groupValues?.get(1)?.toLongOrNull() ?: tRun
                priorMs = Regex("elapsed_ms=(\\d+)").find(st)?.groupValues?.get(1)?.toLongOrNull() ?: 0
                File(outDir, "audio").listFiles()?.filter { it.name.endsWith(".part") }?.forEach { it.delete() }
                repairResult()
                csvRows(result.readText()).drop(1).forEach { if (it.isNotEmpty()) { doneIds.add(it[0]); if (it.getOrNull(1) == "ok") okIds.add(it[0]) } }
                log("", "eval resume: STARTED exists, ${doneIds.size} rows already in result.csv, ${priorMs / 1000} s elapsed before")
            }

            // ---- 2. manifest
            val rows = csvRows(manifest.readText(Charsets.UTF_8).removePrefix("﻿")).filter { r -> r.any { it.isNotBlank() } }
            require(rows.isNotEmpty()) { "manifest.csv is empty" }
            val head = rows[0].map { it.trim().lowercase() }
            val ci = head.indexOf("id"); val ca = head.indexOf("audio"); val cd = head.indexOf("direction")
            require(ci >= 0 && ca >= 0 && cd >= 0) { "manifest header must be id,audio,direction" }
            val items = rows.drop(1).map { r ->
                Triple(r.getOrElse(ci) { "" }.trim(), r.getOrElse(ca) { "" }.trim(), r.getOrElse(cd) { "" }.trim().lowercase())
            }
            total = items.size
            done = items.count { it.first in doneIds }
            ok = countOk()
            val todo = items.filter { it.first !in doneIds }
            // rows already "ok" whose wav did not survive (power loss before the file reached the disk): synthesize
            // the wav again; the result row itself is never rewritten
            val repair = items.filter { it.first in okIds && File(outDir, "audio/${it.first}.wav").let { f -> !f.isFile || f.length() <= 44 } }
            log("", "manifest: ${items.size} rows, ${todo.size} to run" + (if (repair.isNotEmpty()) ", ${repair.size} ok rows lack their wav" else ""))

            // ---- 3. models + engine, loaded once before the loop (not part of any duration_ms)
            if (todo.isNotEmpty() || repair.isNotEmpty()) {
                val langs = (repair + todo).mapNotNull { DIRECTIONS[it.third] }.flatMap { listOf(it.first, it.second) }.distinct()
                var engineOk = false
                if (langs.isNotEmpty()) {
                    phase = "Đang nạp model"
                    try { ensureModels(ctx) { msg -> phase = msg; log("", msg) } } catch (e: Exception) { log("", "models.zip unpack failed: $e") }
                    engineOk = startEngine(langs)
                }
                for ((id, audio, dir) in repair) {
                    if (!engineOk) break
                    current = id; phase = "Đang tạo lại wav"
                    val r = processOne(id, audio, dir)
                    log(id, "re-synthesized missing wav: ${r.status}${if (r.msg.isNotEmpty()) " " + r.msg else ""}")
                    if (r.status != "ok") File(outDir, "audio/$id.wav").delete()
                    if (r.restartEngine) engineOk = startEngine(langs)
                }
                // ---- 4. the loop
                for ((id, audio, dir) in todo) {
                    current = id
                    phase = "Đang dịch"
                    // leftover wav of a sentence interrupted before its result row was written
                    File(outDir, "audio/$id.wav").takeIf { it.exists() }?.delete()
                    val r = if (!engineOk && dir in DIRECTIONS) Res("error", "", "engine failed to start (see log.txt)", 0)
                            else processOne(id, audio, dir)
                    appendRow(id, r)
                    done++; if (r.status == "ok") ok++
                    lastLine = "$id ${r.status} ${r.ms} ms ${r.text.take(80)}"
                    println("[ovac] $done/$total $id ${r.status} ${r.ms}ms")
                    log(id, "result ${r.status} ${r.ms} ms${if (r.msg.isNotEmpty()) " msg=" + r.msg else ""}")
                    saveElapsed()
                    if (r.restartEngine) { phase = "Đang khởi động lại engine"; engineOk = startEngine(langs) }
                }
                worker.shutdownNow()
                engine.stop()
            }

            // ---- 5. DONE
            ok = countOk()
            saveElapsed()
            val elapsed = elapsedMs() / 1000.0
            writeSync(File(outDir, "DONE"),
                "team=$TEAM total=${items.size} ok=$ok elapsed_s=${String.format(Locale.US, "%.1f", elapsed)}\n", append = false)
            log("", "eval done: total=${items.size} ok=$ok elapsed_s=$elapsed")
            current = ""; phase = "Hoàn tất"; finished = true
        }

        var startedMs = 0L; var priorMs = 0L; var sessionStart = 0L
        fun elapsedMs() = priorMs + (android.os.SystemClock.elapsedRealtime() - sessionStart)
        fun saveElapsed() = writeSync(started, "started_ms=$startedMs\nelapsed_ms=${elapsedMs()}\n", append = false)

        fun startEngine(langs: List<String>): Boolean {
            if (startEngineTry(langs)) return true
            // a damaged model file (e.g. power loss during the unpack) -> unpack models.zip again once and retry
            val zip = File(engine.modelsDir.parentFile, "models.zip")
            if (!zip.isFile) return false
            log("", "engine failed twice: unpacking models.zip again")
            try { ensureModels(ctx, force = true) { msg -> phase = msg; log("", msg) } } catch (e: Exception) { log("", "models.zip unpack failed: $e"); return false }
            return startEngineTry(langs)
        }

        fun startEngineTry(langs: List<String>): Boolean {
            val lg = langs.toMutableList().apply { if (!contains("vi")) add(0, "vi") }.joinToString(",")
            for (attempt in 1..2) {
                log("", "engine start (langs=$lg, attempt $attempt)")
                val t0 = System.currentTimeMillis()
                val okStart = try { engine.start(lg) { phase = it } } catch (e: Exception) { log("", "engine start exception: $e"); false }
                if (okStart) { log("", "engine ready in ${System.currentTimeMillis() - t0} ms"); return true }
                log("", "engine start failed: " + oneLine(try { engine.logFile.readText().takeLast(600) } catch (_: Exception) { "" }, 600))
                engine.kill()
            }
            return false
        }

        fun processOne(id: String, audioRel: String, dir: String): Res {
            val pair = DIRECTIONS[dir] ?: return Res("unsupported", "", "unsupported direction '$dir'", 0)
            if (!ID_RE.matches(id)) log(id, "warning: id has characters outside [A-Za-z0-9_]")
            val (src, tgt) = pair
            val inFile = File(inDir, audioRel)
            val outFile = File(outDir, "audio/$id.wav")
            val t0 = System.currentTimeMillis()                       // start: reading the input audio
            log(id, "read $audioRel ($dir)")
            val fut = worker.submit<Res> {
                val pcm = try { readWav(inFile.readBytes()) } catch (e: Exception) {
                    return@submit Res("error", "", "cannot read input audio: ${e.message}", 0)
                }
                if (pcm.samples.isEmpty()) return@submit Res("error", "", "input audio has no samples", 0)
                val x16 = resample(pcm.samples, pcm.sr, 16000)
                log(id, "pipeline ASR->MT->TTS ${src}->${tgt}, ${"%.2f".format(x16.size / 16000.0)} s audio")
                // identical to a microphone utterance in the demo: float PCM -> floatsToWav -> /api/translate
                val r = engine.translate(floatsToWav(x16), src, tgt, readTimeoutMs = (SENTENCE_BUDGET_MS + 5000).toInt())
                if (r.has("error")) return@submit Res("error", "", "engine: ${r.optString("error")}", 0)
                val asr = r.optString("mt_in").ifEmpty { r.optString("asr") }.trim()
                val hyp = r.optString("hyp").trim()
                log(id, "asr=[${asr.take(150)}] hyp=[${hyp.take(150)}] asr_ms=${r.optDouble("asr_ms").toInt()} " +
                        "mt_ms=${r.optDouble("mt_ms").toInt()} tts_ms=${r.optDouble("tts_ms").toInt()}")
                if (asr.isEmpty()) return@submit Res("empty", "", "ASR recognized no speech", 0)
                if (hyp.isEmpty()) return@submit Res("empty", "", "translation is empty", 0)
                val b64 = r.optString("audio_b64")
                if (b64.isEmpty()) return@submit Res("empty", hyp, "TTS produced no audio", 0)
                val out = readWav(Base64.decode(b64, Base64.DEFAULT))
                if (out.samples.isEmpty()) return@submit Res("empty", hyp, "TTS produced no audio", 0)
                var y = out.samples; var sr = out.sr
                if (sr < 16000) { y = resample(y, sr, 16000); sr = 16000 }
                val (g, lufs) = normalize(y, sr)
                if (g == null) return@submit Res("empty", hyp, "TTS produced silence", 0)
                writeWavPcm16(outFile, g, sr)
                syncDir(outFile.parentFile!!)
                log(id, "wrote audio/$id.wav sr=$sr ${"%.2f".format(g.size / sr.toDouble())} s, loudness ${"%.1f".format(lufs)} LUFS")
                Res("ok", hyp, "", 0)
            }
            return try {
                val r = fut.get(SENTENCE_BUDGET_MS, TimeUnit.MILLISECONDS)
                r.copy(ms = System.currentTimeMillis() - t0)          // end: output wav written
            } catch (e: TimeoutException) {
                log(id, "timeout after ${SENTENCE_BUDGET_MS} ms: killing and restarting the engine")
                fut.cancel(true); worker.shutdownNow(); worker = Executors.newSingleThreadExecutor()
                val ms = System.currentTimeMillis() - t0
                engine.kill()
                outFile.delete()
                Res("timeout", "", "sentence exceeded 60 s", ms, restartEngine = true)
            } catch (e: Exception) {
                val cause = (e as? java.util.concurrent.ExecutionException)?.cause ?: e
                log(id, "error: ${cause.stackTraceToString()}")
                outFile.delete()
                val restart = !engine.healthy()
                if (restart) { log(id, "engine not healthy, restarting"); engine.kill() }
                Res("error", "", "${cause.javaClass.simpleName}: ${cause.message ?: ""}", System.currentTimeMillis() - t0, restartEngine = restart)
            }
        }

        fun appendRow(id: String, r: Res) {
            val text = if (r.status == "ok") r.text else ""
            val line = listOf(id, r.status, csvField(oneLine(text, Int.MAX_VALUE)), csvField(oneLine(r.msg, 200)), r.ms.toString())
                .joinToString(",") + "\n"
            writeSync(result, line, append = true)
            if (r.status != "ok") File(outDir, "audio/$id.wav").delete()
        }

        /** A crash in the middle of a write can leave a partial last line: cut it so the file is clean. */
        fun repairResult() {
            if (!result.exists() || result.length() == 0L) { writeSync(result, "$HEADER\n", append = false); return }
            val b = result.readBytes()
            if (b.last() != '\n'.code.toByte()) {
                val keep = b.lastIndexOf('\n'.code.toByte()) + 1
                RandomAccessFile(result, "rw").use { it.setLength(keep.toLong()); it.fd.sync() }
                log("", "result.csv: removed a partial last line")
                if (keep == 0) writeSync(result, "$HEADER\n", append = false)
            }
        }

        fun countOk(): Int = try { csvRows(result.readText()).drop(1).count { it.size > 1 && it[1] == "ok" } } catch (_: Exception) { 0 }
    }

    data class Res(val status: String, val text: String, val msg: String, val ms: Long, val restartEngine: Boolean = false)

    // =================================================================================================== models.zip
    /**
     * The models (2.9 GB) do not fit in an APK (2 GB limit), so they ship as models.zip. The judges push it to
     * /sdcard/CabinTranslation/models.zip; it is unpacked once to /sdcard/CabinTranslation/models.
     */
    fun ensureModels(ctx: Context, force: Boolean = false, progress: (String) -> Unit) {
        val e = Engine(ctx)
        val base = e.modelsDir.parentFile!!
        val zip = File(base, "models.zip")
        val marker = File(e.modelsDir, ".complete")
        // models pushed as a folder (no zip) are used as they are; an unpack is trusted only once its marker exists
        if (!zip.isFile) { if (!e.modelsPresent()) progress("models missing: ${e.modelsDir} (and no ${zip.path})"); return }
        if (!force && e.modelsPresent() && marker.isFile) return
        progress("Đang giải nén models.zip (một lần)…")
        val tmp = File(base, "models.unzip").apply { deleteRecursively(); mkdirs() }
        val canon = tmp.canonicalPath + File.separator
        var bytes = 0L; var lastMb = 0L
        ZipInputStream(zip.inputStream().buffered(1 shl 20)).use { zin ->
            while (true) {
                val en = zin.nextEntry ?: break
                val name = en.name.removePrefix("models/").removePrefix("./")
                if (name.isEmpty()) continue
                val f = File(tmp, name)
                require(f.canonicalPath.startsWith(canon)) { "bad zip entry ${en.name}" }
                if (en.isDirectory) { f.mkdirs(); continue }
                f.parentFile?.mkdirs()
                FileOutputStream(f).use { o -> bytes += zin.copyTo(o, 1 shl 20); o.flush(); o.fd.sync() }
                val mb = bytes / (1 shl 20)
                if (mb / 256 != lastMb / 256) progress("Đang giải nén models.zip… $mb MB")
                lastMb = mb
            }
        }
        writeSync(File(tmp, ".complete"), "unpacked_bytes=$bytes\n", append = false)
        syncDir(tmp)
        if (e.modelsDir.exists()) {
            val old = File(base, "models.old").apply { deleteRecursively() }
            if (!e.modelsDir.renameTo(old)) e.modelsDir.deleteRecursively()
            old.deleteRecursively()
        }
        if (!tmp.renameTo(e.modelsDir)) throw IllegalStateException("cannot move ${tmp} -> ${e.modelsDir}")
        syncDir(base)
        progress("models.zip unpacked: ${bytes / (1 shl 20)} MB")
    }

    // =================================================================================================== CSV
    fun csvField(s: String): String = if (s.contains(',') || s.contains('"')) "\"" + s.replace("\"", "\"\"") + "\"" else s

    fun oneLine(s: String, max: Int): String {
        val t = s.replace('\r', ' ').replace('\n', ' ').replace('\t', ' ').trim()
        return if (t.length > max) t.take(max) else t
    }

    /** RFC 4180 reader (quoted fields, doubled quotes, CRLF or LF). */
    fun csvRows(text: String): List<List<String>> {
        val rows = ArrayList<List<String>>()
        var row = ArrayList<String>(); val f = StringBuilder()
        var q = false; var i = 0; var any = false
        while (i < text.length) {
            val c = text[i]
            if (q) {
                if (c == '"') { if (i + 1 < text.length && text[i + 1] == '"') { f.append('"'); i++ } else q = false }
                else f.append(c)
            } else when (c) {
                '"' -> { q = true; any = true }
                ',' -> { row.add(f.toString()); f.setLength(0); any = true }
                '\r' -> {}
                '\n' -> { row.add(f.toString()); f.setLength(0); rows.add(row); row = ArrayList(); any = false }
                else -> { f.append(c); any = true }
            }
            i++
        }
        if (any || f.isNotEmpty()) { row.add(f.toString()); rows.add(row) }
        return rows
    }

    /** fsync a directory so a new or renamed entry survives a power loss (best effort). */
    fun syncDir(d: File) {
        try {
            val fd = android.system.Os.open(d.absolutePath, android.system.OsConstants.O_RDONLY, 0)
            try { android.system.Os.fsync(fd) } finally { android.system.Os.close(fd) }
        } catch (_: Exception) {}
    }

    fun writeSync(f: File, s: String, append: Boolean) {
        FileOutputStream(f, append).use { it.write(s.toByteArray(Charsets.UTF_8)); it.flush(); it.fd.sync() }
    }

    // =================================================================================================== WAV
    class Pcm(val samples: FloatArray, val sr: Int)

    /** Any RIFF/WAVE (PCM 8/16/24/32 or float32, any channel count, any chunk order) -> mono float. */
    fun readWav(b: ByteArray): Pcm {
        val bb = ByteBuffer.wrap(b).order(ByteOrder.LITTLE_ENDIAN)
        require(b.size >= 12 && String(b, 0, 4, Charsets.US_ASCII) == "RIFF" && String(b, 8, 4, Charsets.US_ASCII) == "WAVE") { "not a RIFF/WAVE file" }
        var pos = 12; var fmt = -1; var ch = 0; var sr = 0; var bits = 0; var dataOff = -1; var dataLen = 0
        while (pos + 8 <= b.size) {
            val id = String(b, pos, 4, Charsets.US_ASCII); val len = bb.getInt(pos + 4)
            val body = pos + 8
            if (id == "fmt ") {
                require(len >= 16 && body + 16 <= b.size) { "bad fmt chunk" }
                fmt = bb.getShort(body).toInt() and 0xffff; ch = bb.getShort(body + 2).toInt(); sr = bb.getInt(body + 4)
                bits = bb.getShort(body + 14).toInt()
                if (fmt == 0xFFFE && len >= 26) fmt = bb.getShort(body + 24).toInt() and 0xffff
            } else if (id == "data") {
                dataOff = body
                dataLen = if (len < 0 || body.toLong() + len > b.size) b.size - body else len
                break
            }
            if (len < 0) break
            pos = body + len + (len and 1)
        }
        require(fmt >= 0) { "no fmt chunk" }
        require(dataOff >= 0) { "no data chunk" }
        require(ch in 1..8 && sr in 4000..192000) { "unsupported wav: channels=$ch sr=$sr" }
        require((fmt == 1 && bits in listOf(8, 16, 24, 32)) || (fmt == 3 && bits == 32)) { "unsupported wav encoding fmt=$fmt bits=$bits" }
        val bps = bits / 8; val frames = dataLen / (bps * ch)
        val out = FloatArray(frames)
        for (k in 0 until frames) {
            var s = 0f
            for (c in 0 until ch) {
                val o = dataOff + (k * ch + c) * bps
                s += when {
                    fmt == 3 -> bb.getFloat(o)
                    bits == 16 -> bb.getShort(o) / 32768f
                    bits == 8 -> ((b[o].toInt() and 255) - 128) / 128f
                    bits == 24 -> (((b[o].toInt() and 255) or ((b[o + 1].toInt() and 255) shl 8) or (b[o + 2].toInt() shl 16))) / 8388608f
                    else -> bb.getInt(o) / 2147483648f
                }
            }
            out[k] = s / ch
        }
        return Pcm(out, sr)
    }

    fun resample(x: FloatArray, from: Int, to: Int): FloatArray {
        if (from == to || x.isEmpty()) return x
        val n = (x.size.toLong() * to / from).toInt().coerceAtLeast(1)
        // light anti-alias when downsampling: moving average over the decimation ratio
        val src = if (from > to) {
            val w = (from / to).coerceAtLeast(1)
            if (w <= 1) x else FloatArray(x.size) { i ->
                var s = 0f; var c = 0
                for (j in i - w / 2..i + w / 2) if (j in x.indices) { s += x[j]; c++ }
                s / c
            }
        } else x
        return FloatArray(n) { i ->
            val p = i.toDouble() * from / to; val k = p.toInt(); val fr = (p - k).toFloat()
            val a = src[k.coerceAtMost(src.size - 1)]; val b2 = src[(k + 1).coerceAtMost(src.size - 1)]
            a + (b2 - a) * fr
        }
    }

    fun writeWavPcm16(f: File, x: FloatArray, sr: Int) {
        val n = x.size
        val bb = ByteBuffer.allocate(44 + n * 2).order(ByteOrder.LITTLE_ENDIAN)
        bb.put("RIFF".toByteArray()); bb.putInt(36 + n * 2); bb.put("WAVE".toByteArray())
        bb.put("fmt ".toByteArray()); bb.putInt(16); bb.putShort(1); bb.putShort(1); bb.putInt(sr); bb.putInt(sr * 2)
        bb.putShort(2); bb.putShort(16)
        bb.put("data".toByteArray()); bb.putInt(n * 2)
        for (v in x) bb.putShort(Math.round(v.coerceIn(-1f, 1f) * 32767f).toShort())
        FileOutputStream(f).use { it.write(bb.array()); it.flush(); it.fd.sync() }
    }

    // =================================================================================================== loudness
    private const val TARGET_LUFS = -23.0
    private val PEAK_MAX = 10.0.pow(-1.0 / 20).toFloat() * 0.98f      // a hair under -1 dBFS after PCM16 rounding

    /**
     * Gain to about -23 LUFS (ITU-R BS.1770 K-weighting with gating), limited so the sample peak stays below -1 dBFS.
     * Returns (normalized samples, measured loudness after gain), or (null, 0) for silence.
     */
    fun normalize(x: FloatArray, sr: Int): Pair<FloatArray?, Double> {
        var peak = 0f; for (v in x) peak = maxOf(peak, abs(v))
        if (peak < 1e-5f) return null to 0.0
        val l = integratedLoudness(x, sr)
        var gain = if (l.isFinite()) 10.0.pow((TARGET_LUFS - l) / 20).toFloat() else PEAK_MAX / peak
        gain = minOf(gain, 31.6f)                         // at most +30 dB
        if (peak * gain > PEAK_MAX) gain = PEAK_MAX / peak
        val y = FloatArray(x.size) { x[it] * gain }
        return y to (if (l.isFinite()) l + 20 * log10(gain.toDouble()) else Double.NaN)
    }

    fun integratedLoudness(x: FloatArray, sr: Int): Double {
        val y = kWeight(x, sr)
        val block = (0.4 * sr).toInt(); val step = (0.1 * sr).toInt().coerceAtLeast(1)
        val z = ArrayList<Double>()
        if (y.size < block) {
            var s = 0.0; for (v in y) s += v * v; z.add(s / y.size)
        } else {
            var st = 0
            while (st + block <= y.size) {
                var s = 0.0; for (i in st until st + block) s += y[i] * y[i]
                z.add(s / block); st += step
            }
        }
        fun lk(v: Double) = -0.691 + 10 * log10(v)
        val absG = z.filter { it > 0 && lk(it) > -70.0 }
        if (absG.isEmpty()) return Double.NEGATIVE_INFINITY
        val rel = lk(absG.average()) - 10.0
        val gated = absG.filter { lk(it) > rel }
        return if (gated.isEmpty()) Double.NEGATIVE_INFINITY else lk(gated.average())
    }

    /** K-weighting: high shelf (+4 dB, 1.5 kHz) then high pass (38 Hz), designed for the actual sample rate. */
    private fun kWeight(x: FloatArray, sr: Int): DoubleArray {
        fun biquad(inp: DoubleArray, b0: Double, b1: Double, b2: Double, a0: Double, a1: Double, a2: Double): DoubleArray {
            val o = DoubleArray(inp.size); var x1 = 0.0; var x2 = 0.0; var y1 = 0.0; var y2 = 0.0
            for (i in inp.indices) {
                val v = (b0 * inp[i] + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2) / a0
                x2 = x1; x1 = inp[i]; y2 = y1; y1 = v; o[i] = v
            }
            return o
        }
        val d = DoubleArray(x.size) { x[it].toDouble() }
        // high shelf
        run {
            val g = 4.0; val q = 1 / sqrt(2.0); val fc = 1500.0
            val a = 10.0.pow(g / 40); val w0 = 2 * Math.PI * fc / sr; val al = sin(w0) / (2 * q); val cw = cos(w0); val sa = 2 * sqrt(a) * al
            val s = biquad(d, a * ((a + 1) + (a - 1) * cw + sa), -2 * a * ((a - 1) + (a + 1) * cw), a * ((a + 1) + (a - 1) * cw - sa),
                (a + 1) - (a - 1) * cw + sa, 2 * ((a - 1) - (a + 1) * cw), (a + 1) - (a - 1) * cw - sa)
            System.arraycopy(s, 0, d, 0, d.size)
        }
        // high pass
        val q = 0.5; val fc = 38.0
        val w0 = 2 * Math.PI * fc / sr; val al = sin(w0) / (2 * q); val cw = cos(w0)
        return biquad(d, (1 + cw) / 2, -(1 + cw), (1 + cw) / 2, 1 + al, -2 * cw, 1 - al)
    }
}

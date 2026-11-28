# Eval-mode run on a Qualcomm SM8750 reference device (2026-11-28)

- Device: Qualcomm SM8750 reference device ("Sun for arm64"), Snapdragon 8 Elite SoC, 16 GB RAM, Android 16 userdebug (`device.txt`). This is an additional device, not the Galaxy S25 Ultra listed in the submission; it has the same SoC.
- App: `CabinTranslation-eval.apk` 1.2-eval (same engine, models, config and prompts as the v1.1 demo build), driven by the organizer eval-mode flow: `/sdcard/ovac_eval/input/manifest.csv` + audio, fresh run (output folder deleted before launch).
- Input: the organizer Round 3 sample set, 905 utterances, all six directions (`manifest.csv`, ids `<direction>_<sample id>`).
- Result: 905/905 rows, 904 `ok` + 1 `empty` (EV-2748, no speech recognised), 0 error / timeout, engine started once, no crash. `check_selftest.py`: PASS (peak <= -2.3 dBFS, loudness -23.0 to -22.6 LUFS).
- Time: wall 596 s from launch (includes model loading), DONE `elapsed_s=580.8`, sum of per-utterance `duration_ms` 563.0 s.
- Per-stage latency per direction (ASR / MT / TTS / total, p50 and p95): `stage_latency.csv`, parsed from `log.txt` (`asr_ms`, `mt_ms`, `tts_ms` per utterance) and `result.csv` (`duration_ms`).
- Thermal (`thermal.log`, `dumpsys thermalservice` every ~30 s): skin max 50.1 °C; Android thermal status reached 3; latency stayed in range.
- Network state was not logged for this run; the engine makes no network calls (see the offline runs of the submission).

Files: `result.csv`, `log.txt`, `DONE`, `STARTED` (pulled from `/sdcard/ovac_eval/output`), `manifest.csv`, `stage_latency.csv`, `thermal.log`, `device.txt`. The 904 output WAVs (126 MB) are not committed.

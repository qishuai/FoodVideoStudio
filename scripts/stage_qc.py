#!/usr/bin/env python3
"""Stage 8 (QC): Validate rendered_candidate.mp4 and write output/validation_report.json."""
from __future__ import annotations

import argparse
import re
import shutil
from pathlib import Path
from typing import Any

from fvs_common import (
    detect_task_muted,
    detect_task_target_duration,
    ensure_project_dirs,
    find_tool,
    load_config,
    parse_fraction,
    parse_srt,
    probe_media,
    read_json,
    resolve_project,
    run_cmd,
    safe_float,
    safe_int,
    update_state,
    utc_now_iso,
    write_json,
)


def _check(name: str, status: str, detail: str, required: bool = True) -> dict[str, Any]:
    return {"name": name, "status": status, "required": required, "detail": detail}


def _detect_black_and_freeze(
    ffmpeg: str,
    video_path: Path,
    black_min: float,
    black_pix_th: float,
    freeze_min: float,
    freeze_noise_db: float,
    log_file: Path,
) -> tuple[list[dict[str, float]], list[dict[str, float]], bool]:
    vf = (
        f"blackdetect=d={black_min}:pix_th={black_pix_th},"
        f"freezedetect=n={freeze_noise_db}dB:d={freeze_min}"
    )
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-i",
        str(video_path),
        "-vf",
        vf,
        "-an",
        "-f",
        "null",
        "-",
    ]
    res = run_cmd(cmd, log_file=log_file)
    ok = res.returncode == 0
    text = (res.stderr or "") + "\n" + (res.stdout or "")

    blacks: list[dict[str, float]] = []
    for m in re.finditer(
        r"black_start:([\d.]+)\s+black_end:([\d.]+)\s+black_duration:([\d.]+)", text
    ):
        blacks.append(
            {
                "start": float(m.group(1)),
                "end": float(m.group(2)),
                "duration": float(m.group(3)),
            }
        )

    freezes: list[dict[str, float]] = []
    for m in re.finditer(r"freeze_duration:\s*([\d.]+)", text):
        freezes.append({"duration": float(m.group(1))})

    return blacks, freezes, ok


def _extract_qc_frame(ffmpeg: str, video_path: Path, ts: float, out_path: Path, log_file: Path) -> bool:
    cmd = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{max(0.0, ts):.3f}",
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        "-q:v",
        "3",
        str(out_path),
    ]
    res = run_cmd(cmd, log_file=log_file)
    return res.returncode == 0 and out_path.exists() and out_path.stat().st_size > 0


def run_qc(project: Path, config_path: Path | None = None) -> int:
    cfg = load_config(config_path)
    video_cfg = cfg.get("video", {})
    q_cfg = cfg.get("quality", {})

    dirs = ensure_project_dirs(project)
    log_file = dirs["logs"] / "stage_qc.log"
    update_state(project, "QC", "RUNNING", "Running media, decode, subtitle, and visual QC checks")

    ffmpeg = find_tool("ffmpeg")
    candidate = dirs["work"] / "rendered_candidate.mp4"
    checks: list[dict[str, Any]] = []

    if not candidate.exists() or candidate.stat().st_size == 0:
        checks.append(_check("candidate_exists", "FAILED", "work/rendered_candidate.mp4 missing or empty"))
        report = {
            "checked_at": utc_now_iso(),
            "overall_status": "FAILED",
            "candidate": str(candidate),
            "checks": checks,
            "qc_frames": [],
        }
        write_json(dirs["output"] / "validation_report.json", report)
        update_state(project, "QC", "FAILED", "rendered_candidate.mp4 missing or empty")
        print("[QC] FAILED: candidate missing")
        return 1

    checks.append(_check("candidate_exists", "PASSED", f"size={candidate.stat().st_size} bytes"))

    probe, err = probe_media(candidate, log_file=log_file)
    if err or not probe:
        checks.append(_check("ffprobe_parse", "FAILED", err or "probe failed"))
        report = {
            "checked_at": utc_now_iso(),
            "overall_status": "FAILED",
            "candidate": str(candidate),
            "checks": checks,
            "qc_frames": [],
        }
        write_json(dirs["output"] / "validation_report.json", report)
        update_state(project, "QC", "FAILED", "ffprobe failed on candidate")
        print("[QC] FAILED: ffprobe failed")
        return 1

    streams = probe.get("streams") or []
    v_streams = [s for s in streams if s.get("codec_type") == "video"]
    a_streams = [s for s in streams if s.get("codec_type") == "audio"]
    fmt = probe.get("format") or {}

    if not v_streams:
        checks.append(_check("video_stream", "FAILED", "No video stream present"))
        v_primary = {}
        duration = 0.0
    else:
        v_primary = v_streams[0]
        duration = safe_float(fmt.get("duration")) or safe_float(v_primary.get("duration")) or 0.0
        w = safe_int(v_primary.get("width"))
        h = safe_int(v_primary.get("height"))
        fps = parse_fraction(v_primary.get("avg_frame_rate")) or parse_fraction(v_primary.get("r_frame_rate"))
        codec = str(v_primary.get("codec_name", ""))
        pix_fmt = str(v_primary.get("pix_fmt", ""))

        exp_w = int(video_cfg.get("width", 1080))
        exp_h = int(video_cfg.get("height", 1920))
        exp_fps = float(video_cfg.get("fps", 30))

        checks.append(
            _check(
                "resolution",
                "PASSED" if (w == exp_w and h == exp_h) else "FAILED",
                f"{w}x{h} (expected {exp_w}x{exp_h})",
            )
        )
        checks.append(
            _check(
                "fps",
                "PASSED" if (fps is not None and abs(fps - exp_fps) <= 0.2) else "FAILED",
                f"{fps} (expected {exp_fps})",
            )
        )
        checks.append(
            _check(
                "video_codec",
                "PASSED" if codec == "h264" else "FAILED",
                f"{codec} (expected h264), pix_fmt={pix_fmt}",
            )
        )

    must_mute = detect_task_muted(project, cfg)
    if must_mute:
        checks.append(
            _check(
                "audio_stream_zero",
                "PASSED" if len(a_streams) == 0 else "FAILED",
                f"audio_stream_count={len(a_streams)} (TASK requires 0)",
            )
        )
    else:
        checks.append(
            _check("audio_stream_zero", "PASSED", f"audio_stream_count={len(a_streams)} (not muted)", required=False)
        )

    target_dur = detect_task_target_duration(project)
    plan = read_json(dirs["output"] / "edit_plan.json") or read_json(dirs["work"] / "edit_plan.draft.json")
    if target_dur is None and isinstance(plan, dict):
        target_dur = safe_float((plan.get("output") or {}).get("target_duration_sec"))
    tol = float(q_cfg.get("duration_tolerance_sec", 2.0))
    if target_dur is not None:
        diff = abs(duration - target_dur)
        checks.append(
            _check(
                "target_duration",
                "PASSED" if diff <= tol else "FAILED",
                f"actual={duration:.2f}s, target={target_dur:.2f}s, tol=±{tol:.1f}s",
                required=False,
            )
        )
    else:
        checks.append(_check("target_duration", "NOT_VERIFIED", "No target duration specified", required=False))

    # Full decode check
    if ffmpeg:
        dec = run_cmd([ffmpeg, "-v", "error", "-i", str(candidate), "-f", "null", "-"], log_file=log_file)
        dec_ok = dec.returncode == 0 and not (dec.stderr or "").strip()
        checks.append(
            _check(
                "full_decode",
                "PASSED" if dec_ok else "FAILED",
                "Clean full decode" if dec_ok else (dec.stderr or f"exit {dec.returncode}").strip()[:300],
            )
        )

        blacks, freezes, bf_ok = _detect_black_and_freeze(
            ffmpeg=ffmpeg,
            video_path=candidate,
            black_min=float(q_cfg.get("blackdetect_min_duration", 0.25)),
            black_pix_th=float(q_cfg.get("blackdetect_pix_th", 0.1)),
            freeze_min=float(q_cfg.get("freezedetect_min_duration", 2.5)),
            freeze_noise_db=float(q_cfg.get("freezedetect_noise_db", -50)),
            log_file=log_file,
        )
        if not bf_ok:
            checks.append(_check("black_detect", "NOT_VERIFIED", "blackdetect command failed", required=False))
            checks.append(_check("freeze_detect", "NOT_VERIFIED", "freezedetect command failed", required=False))
        else:
            checks.append(
                _check(
                    "black_detect",
                    "PASSED" if len(blacks) == 0 else "FAILED",
                    f"black_segments={len(blacks)}" + (f" {blacks[:3]}" if blacks else ""),
                )
            )
            checks.append(
                _check(
                    "freeze_detect",
                    "PASSED" if len(freezes) == 0 else "FAILED",
                    f"freeze_segments={len(freezes)}" + (f" {freezes[:3]}" if freezes else ""),
                    required=False,
                )
            )
    else:
        checks.append(_check("full_decode", "NOT_VERIFIED", "ffmpeg not found"))

    # Subtitle timestamp check against actual duration
    srt_path = dirs["output"] / "subtitles.srt"
    srt_items: list[dict[str, Any]] = []
    if srt_path.exists():
        try:
            srt_items = parse_srt(srt_path.read_text(encoding="utf-8"))
            out_of_range = [i for i in srt_items if i["end"] > duration + 0.15]
            checks.append(
                _check(
                    "subtitle_timestamps",
                    "PASSED" if not out_of_range else "FAILED",
                    f"entries={len(srt_items)}, out_of_range={len(out_of_range)} (duration={duration:.2f}s)",
                )
            )
        except Exception as exc:
            checks.append(_check("subtitle_timestamps", "FAILED", f"SRT parse error: {exc}"))
    else:
        checks.append(_check("subtitle_timestamps", "NOT_VERIFIED", "output/subtitles.srt not found", required=False))

    # Extract QC verification frames (start, mid, end, plus one per subtitle)
    if dirs["qc_frames"].exists():
        shutil.rmtree(dirs["qc_frames"])
    dirs["qc_frames"].mkdir(parents=True, exist_ok=True)
    qc_frames: list[dict[str, Any]] = []
    if ffmpeg and duration > 0:
        sample_points: list[tuple[str, float]] = [
            ("start", min(0.5, duration * 0.1)),
            ("mid", duration * 0.5),
            ("end", max(0.0, duration - 0.5)),
        ]
        for idx, sub in enumerate(srt_items[:12], start=1):
            mid_t = (sub["start"] + sub["end"]) / 2.0
            sample_points.append((f"sub_{idx:02d}", mid_t))
        for label, ts in sample_points:
            out_img = dirs["qc_frames"] / f"{label}_{ts:05.2f}s.jpg"
            if _extract_qc_frame(ffmpeg, candidate, ts, out_img, log_file=log_file):
                qc_frames.append({"label": label, "time_sec": round(ts, 3), "path": str(out_img)})

    checks.append(
        _check(
            "visual_subtitle_readability",
            "NOT_VERIFIED",
            "Requires human/agent visual review of work/qc_frames/ before final sign-off",
            required=False,
        )
    )

    required_failed = [c for c in checks if c["required"] and c["status"] != "PASSED"]
    overall = "PASSED" if not required_failed else "FAILED"

    report = {
        "checked_at": utc_now_iso(),
        "overall_status": overall,
        "candidate": str(candidate),
        "duration_sec": round(duration, 3),
        "audio_stream_count": len(a_streams),
        "required_failed_count": len(required_failed),
        "checks": checks,
        "qc_frames": qc_frames,
    }
    write_json(dirs["output"] / "validation_report.json", report)

    if overall == "PASSED":
        note = f"all required checks passed ({len(checks)} checks, {len(qc_frames)} qc frames)"
        update_state(project, "QC", "PASSED", note)
        print(f"[QC] PASSED ({note})")
        return 0

    failed_names = ", ".join(c["name"] for c in required_failed)
    update_state(project, "QC", "FAILED", f"failed required checks: {failed_names}")
    print(f"[QC] FAILED: {failed_names}")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="FoodVideoStudio QC stage")
    parser.add_argument("--project", required=True, help="Path to dish project directory")
    parser.add_argument("--config", type=Path, default=None, help="Optional config JSON path")
    args = parser.parse_args()
    return run_qc(resolve_project(args.project), config_path=args.config)


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Stage 8 (QC): Validate rendered_candidate.mp4 and write output/validation_report.json."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fvs_common import (
    config_sha256,
    copy_file_sha256,
    detect_audio_mode,
    detect_task_target_duration,
    ensure_project_dirs,
    export_canvas,
    input_fingerprint,
    load_config,
    locate_edit_plan,
    probe_media,
    read_project_settings,
    parse_fraction,
    parse_srt,
    read_json,
    resolve_project,
    resolve_srt_path,
    run_cmd,
    safe_rmtree as _safe_rmtree,
    scaled_bitrates,
    safe_float,
    safe_int,
    sha256_file,
    update_state,
    utc_now_iso,
    validated_tool,
    write_json,
)
from fvs_safety import compute_config_fingerprint, fingerprint_components_diff


def _check(name: str, status: str, detail: str, required: bool = True) -> dict[str, Any]:
    return {"name": name, "status": status, "required": required, "detail": detail}


def qc_duration_range(
    target_dur: float | None,
    tol: float,
    settings: dict[str, Any] | None = None,
    q_cfg: dict[str, Any] | None = None,
) -> tuple[float, float]:
    """Allowed total duration for QC.

    With a target (project.json target_duration_sec, desktop choices
    15/28/45/60) the range is target ± duration_tolerance_sec (default 2s),
    so a 45s project is not failed by the legacy 25-30s window. Explicit
    duration_min_sec/duration_max_sec in project.json still win. Without a
    target, fall back to config quality range (default 25-30s).
    """
    settings = settings or {}
    q_cfg = q_cfg or {}
    explicit_min = safe_float(settings.get("duration_min_sec"))
    explicit_max = safe_float(settings.get("duration_max_sec"))
    if target_dur is not None and target_dur > 0:
        dur_min = explicit_min if explicit_min is not None else max(0.0, target_dur - tol)
        dur_max = explicit_max if explicit_max is not None else target_dur + tol
        return dur_min, dur_max
    dur_min = explicit_min if explicit_min is not None else float(q_cfg.get("duration_min_sec", 25.0))
    dur_max = explicit_max if explicit_max is not None else float(q_cfg.get("duration_max_sec", 30.0))
    return dur_min, dur_max


def _validated_tool(name: str, cfg: dict[str, Any], log_file: Path) -> str | None:
    """Thin wrapper over fvs_common.validated_tool (single source of truth)."""
    path, _ = validated_tool(name, cfg, log_file)
    return path


def _probe_with_config(path: Path, cfg: dict[str, Any], log_file: Path):
    return probe_media(path, log_file=log_file, config=cfg)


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
    res = run_cmd(cmd, log_file=log_file, timeout=300)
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
    res = run_cmd(cmd, log_file=log_file, timeout=60)
    return res.returncode == 0 and out_path.exists() and out_path.stat().st_size > 0


def _run_qc_inner(project: Path, config_path: Path | None = None) -> int:
    cfg = load_config(config_path)
    video_cfg = cfg.get("video", {})
    q_cfg = cfg.get("quality", {})

    dirs = ensure_project_dirs(project)
    log_file = dirs["logs"] / "stage_qc.log"
    update_state(project, "QC", "RUNNING", "Running media, decode, subtitle, and visual QC checks")

    ffmpeg = _validated_tool("ffmpeg", cfg, log_file)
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

    probe, err = _probe_with_config(candidate, cfg, log_file)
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
        duration = safe_float(v_primary.get("duration")) or safe_float(fmt.get("duration")) or 0.0
        w = safe_int(v_primary.get("width"))
        h = safe_int(v_primary.get("height"))
        fps = parse_fraction(v_primary.get("avg_frame_rate")) or parse_fraction(v_primary.get("r_frame_rate"))
        codec = str(v_primary.get("codec_name", ""))
        pix_fmt = str(v_primary.get("pix_fmt", ""))

        plan_path_spec = locate_edit_plan(project)
        plan_for_spec = read_json(plan_path_spec) if plan_path_spec else None
        plan_out = (plan_for_spec or {}).get("output") or {} if isinstance(plan_for_spec, dict) else {}
        exp_w = int(plan_out.get("width", video_cfg.get("width", 2160)))
        exp_h = int(plan_out.get("height", video_cfg.get("height", 3840)))
        # An explicit export_mode dictates the render canvas, so it also
        # dictates the expected resolution here; judging a 1080-mode render
        # against a stale 4K plan canvas would fail a correct candidate.
        try:
            canvas = export_canvas(cfg, read_project_settings(project))
        except ValueError as exc:
            canvas = None
            checks.append(_check("export_mode", "FAILED", str(exc)))
        if canvas is not None:
            exp_w, exp_h = canvas
        exp_fps = float(plan_out.get("fps", video_cfg.get("fps", 30)))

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
                "PASSED" if codec == "h264" and pix_fmt == "yuv420p" else "FAILED",
                f"{codec}/{pix_fmt} (expected h264/yuv420p)",
            )
        )
        color_space = str(v_primary.get("color_space") or "")
        color_primaries = str(v_primary.get("color_primaries") or "")
        color_transfer = str(v_primary.get("color_transfer") or "")
        color_range = str(v_primary.get("color_range") or "")
        checks.append(
            _check(
                "color_metadata_bt709",
                "PASSED" if color_space == "bt709" and color_primaries == "bt709"
                and color_transfer == "bt709" and color_range == "tv" else "FAILED",
                f"space={color_space} primaries={color_primaries} transfer={color_transfer} "
                f"range={color_range} (expected bt709/tv)",
            )
        )
        real_videos = [s for s in v_streams if not (s.get("disposition") or {}).get("attached_pic")]
        checks.append(
            _check(
                "stream_counts",
                "PASSED" if len(real_videos) == 1 and len(v_streams) == 1
                and len(a_streams) <= 1 else "FAILED",
                f"video={len(v_streams)} audio={len(a_streams)} (expected 1 video, <=1 audio)",
            )
        )
        bit_rate = safe_float(fmt.get("bit_rate"))
        if bit_rate is None and duration > 0:
            bit_rate = candidate.stat().st_size * 8 / duration
        bitrate_mbps = (bit_rate or 0.0) / 1_000_000
        # Floor scales with canvas: 4K master floor is export.master minrate,
        # 1080 platform floor is export.platform minrate (quality factor inside).
        _, min_mbps = scaled_bitrates(cfg, w or 1080, h or 1920)
        target_mbps = float(q_cfg.get("target_bitrate_mbps", 15.0)) * (
            ((w or 1080) * (h or 1920)) / float(1080 * 1920)) ** 0.5
        checks.append(
            _check(
                "bitrate_floor",
                "PASSED" if bitrate_mbps >= min_mbps else "FAILED",
                f"{bitrate_mbps:.2f} Mbps (floor {min_mbps:g}, target {target_mbps:g}; "
                "platforms recompress, low source bitrate turns to mush)",
            )
        )

    plan_for_audio = read_json(locate_edit_plan(project)) if locate_edit_plan(project) else None
    must_mute, mute_source = detect_audio_mode(
        project, cfg, plan_for_audio if isinstance(plan_for_audio, dict) else None
    )
    if must_mute:
        checks.append(
            _check(
                "audio_stream_zero",
                "PASSED" if len(a_streams) == 0 else "FAILED",
                f"audio_stream_count={len(a_streams)} (muted via {mute_source}, requires 0)",
            )
        )
    else:
        a_dur = safe_float(a_streams[0].get("duration")) if a_streams else None
        checks.append(
            _check(
                "audio_video_sync",
                "PASSED" if a_dur is not None and duration > 0 and abs(a_dur - duration) <= 0.5 else "FAILED",
                f"audio={a_dur}s video={duration:.2f}s (diff must be <=0.5s)",
            )
        )
        checks.append(
            _check(
                "audio_stream_present",
                "PASSED" if len(a_streams) == 1 else "FAILED",
                f"audio_stream_count={len(a_streams)} (retain mode via {mute_source}, requires exactly 1)",
            )
        )

    if not must_mute and a_streams and ffmpeg:
        # Single audio decode pass: run volumedetect and ebur128 together
        # instead of decoding the whole 4K file twice.
        audio_qc = run_cmd(
            [ffmpeg, "-hide_banner", "-i", str(candidate), "-vn",
             "-af", "volumedetect,ebur128=peak=true", "-f", "null", "-"],
            log_file=log_file, timeout=300,
        )
        audio_text = (audio_qc.stderr or "") + (audio_qc.stdout or "")
        m_max = re.search(r"max_volume:\s*(-?[\d.]+) dB", audio_text)
        m_mean = re.search(r"mean_volume:\s*(-?[\d.]+) dB", audio_text)
        if m_max:
            max_db = float(m_max.group(1))
            mean_db = float(m_mean.group(1)) if m_mean else None
            checks.append(
                _check(
                    "loudness_peak",
                    "PASSED" if max_db <= -0.5 else "FAILED",
                    f"max_volume={max_db:.1f}dB mean_volume={mean_db}dB "
                    "(loudnorm target -16 LUFS, true peak -1.5dB)",
                )
            )
        else:
            checks.append(_check("loudness_peak", "FAILED", "volumedetect produced no max_volume"))
        m_lufs = re.findall(r"I:\s*(-?[\d.]+) LUFS", audio_text)
        loudnorm_cfg = (cfg.get("audio") or {}).get("loudnorm") or {}
        target_lufs = float(loudnorm_cfg.get("integrated_lufs", -16))
        if m_lufs:
            lufs = float(m_lufs[-1])
            checks.append(
                _check(
                    "loudness_integrated",
                    "PASSED" if abs(lufs - target_lufs) <= 3.0 else "FAILED",
                    f"integrated={lufs:.1f} LUFS (target {target_lufs:g} ±3)",
                )
            )
        else:
            checks.append(_check("loudness_integrated", "FAILED",
                                 "ebur128 produced no integrated loudness"))

    target_dur = detect_task_target_duration(project)
    plan = read_json(locate_edit_plan(project))
    if target_dur is None and isinstance(plan, dict):
        target_dur = safe_float((plan.get("output") or {}).get("target_duration_sec"))
    settings = read_project_settings(project)
    tol = float(settings.get("duration_tolerance_sec",
                             q_cfg.get("duration_tolerance_sec", 2.0)))
    dur_min, dur_max = qc_duration_range(target_dur, tol, settings, q_cfg)
    checks.append(
        _check(
            "duration_range",
            "PASSED" if dur_min <= duration <= dur_max else "FAILED",
            f"actual={duration:.2f}s, allowed {dur_min:g}-{dur_max:g}s",
        )
    )
    if target_dur is not None:
        diff = abs(duration - target_dur)
        checks.append(
            _check(
                "target_duration",
                "PASSED" if diff <= tol else "FAILED",
                f"actual={duration:.2f}s, target={target_dur:.2f}s, tol=±{tol:.1f}s",
            )
        )

    # Full decode + black/freeze detection in a single video decode pass
    # (cuts 4K QC time roughly in half while keeping every check identical).
    if ffmpeg:
        black_min = float(q_cfg.get("blackdetect_min_duration", 0.25))
        black_pix_th = float(q_cfg.get("blackdetect_pix_th", 0.1))
        freeze_min = float(q_cfg.get("freezedetect_min_duration", 2.5))
        freeze_noise_db = float(q_cfg.get("freezedetect_noise_db", -50))
        vf_qc = (
            f"blackdetect=d={black_min}:pix_th={black_pix_th},"
            f"freezedetect=n={freeze_noise_db}dB:d={freeze_min}"
        )
        qc_dec = run_cmd(
            [ffmpeg, "-hide_banner", "-i", str(candidate), "-vf", vf_qc, "-an", "-f", "null", "-"],
            log_file=log_file, timeout=300,
        )
        dec_ok = qc_dec.returncode == 0
        dec_text = (qc_dec.stderr or "") + "\n" + (qc_dec.stdout or "")
        blacks: list[dict[str, float]] = [
            {"start": float(m.group(1)), "end": float(m.group(2)), "duration": float(m.group(3))}
            for m in re.finditer(
                r"black_start:([\d.]+)\s+black_end:([\d.]+)\s+black_duration:([\d.]+)", dec_text
            )
        ]
        freezes: list[dict[str, float]] = [
            {"duration": float(m.group(1))}
            for m in re.finditer(r"freeze_duration:\s*([\d.]+)", dec_text)
        ]
        checks.append(
            _check(
                "full_decode",
                "PASSED" if dec_ok else "FAILED",
                "Clean full decode" if dec_ok else (qc_dec.stderr or f"exit {qc_dec.returncode}").strip()[:300],
            )
        )
        if not dec_ok:
            checks.append(_check("black_detect", "FAILED", "blackdetect command failed; cannot verify"))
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
                    f"freeze_segments={len(freezes)} (advisory only: static dish shots "
                    "can legitimately freeze; visual sign-off decides)"
                    + (f" {freezes[:3]}" if freezes else ""),
                    required=False,
                )
            )
    else:
        checks.append(_check("full_decode", "NOT_VERIFIED", "ffmpeg not found"))

    # Subtitle timestamp check against actual duration
    srt_path = resolve_srt_path(project, plan)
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
        sub_enabled = True
        if isinstance(plan, dict):
            sub_enabled = bool((plan.get("subtitles") or {}).get("enabled", True))
        checks.append(
            _check(
                "subtitle_timestamps",
                "FAILED" if sub_enabled else "NOT_VERIFIED",
                f"{srt_path.name} not found" + (" (subtitles enabled in edit_plan)" if sub_enabled else " (subtitles disabled)"),
                required=sub_enabled,
            )
        )

    # Subtitle entry count must match the plan's bound subtitles (merged).
    sub_enabled = True
    if isinstance(plan, dict):
        sub_enabled = bool((plan.get("subtitles") or {}).get("enabled", True))
    if sub_enabled:
        expected_entries: int | None = None
        if isinstance(plan, dict) and any(
            str(c.get("subtitle_text") or "").strip()
            for c in plan.get("clips") or [] if isinstance(c, dict)
        ):
            try:
                from fvs_common import plan_bound_subtitles

                expected_entries = len(plan_bound_subtitles(plan))
            except Exception:
                expected_entries = None
        count_ok = len(srt_items) > 0 and (expected_entries is None or len(srt_items) == expected_entries)
        checks.append(
            _check(
                "subtitle_entry_count",
                "PASSED" if count_ok else "FAILED",
                f"srt_entries={len(srt_items)} expected={expected_entries} "
                "(subtitles enabled: must be >0 and match plan)",
            )
        )

    # Extract QC verification frames (start, mid, end, plus one per subtitle)
    if dirs["qc_frames"].exists():
        _safe_rmtree(project, dirs["qc_frames"])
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

    candidate_sha = sha256_file(candidate)
    review = read_json(dirs["work"] / "visual_qc_review.json")
    reviewer_ok = isinstance(review, dict) and bool(str(review.get("reviewer") or "").strip())
    checked_ok = False
    if isinstance(review, dict):
        try:
            checked_at = datetime.fromisoformat(str(review.get("checked_at") or "").replace("Z", "+00:00"))
            if checked_at.tzinfo is None:
                checked_at = checked_at.replace(tzinfo=timezone.utc)
            checked_ok = checked_at <= datetime.now(timezone.utc)
        except ValueError:
            checked_ok = False
    if (
        isinstance(review, dict)
        and str(review.get("status", "")).upper() == "PASSED"
        and review.get("candidate_sha256") == candidate_sha
        and reviewer_ok and checked_ok
    ):
        checks.append(
            _check(
                "visual_subtitle_readability",
                "PASSED",
                f"signed off by {review.get('reviewer', 'unknown')} at {review.get('checked_at', 'unknown')}",
            )
        )
    else:
        checks.append(
            _check(
                "visual_subtitle_readability",
                "NOT_VERIFIED",
                "Review work/qc_frames/ (contact sheet), then write work/visual_qc_review.json "
                f'{{"status": "PASSED", "candidate_sha256": "{candidate_sha}", '
                '"reviewer": "<name/agent>", "checked_at": "<ISO time>"} and re-run QC',
            )
        )

    # Freshness: candidate must match the render that produced it, and the
    # plan/subtitles/inputs must not have changed since that render.
    meta = read_json(dirs["work"] / "render_meta.json")
    current_fp = compute_config_fingerprint(project, cfg=cfg)
    stale_reasons: list[str] = []
    if not isinstance(meta, dict):
        stale_reasons.append("work/render_meta.json missing; re-run RENDER")
    else:
        if meta.get("candidate_sha256") != candidate_sha:
            stale_reasons.append("candidate changed since RENDER")
        plan_path_now = locate_edit_plan(project)
        if meta.get("edit_plan_sha256") != (sha256_file(plan_path_now) if plan_path_now else None):
            stale_reasons.append("edit_plan.json changed since RENDER")
        if meta.get("subtitles_sha256") is not None and meta.get("subtitles_sha256") != sha256_file(srt_path):
            stale_reasons.append("subtitles.srt changed since RENDER")
        if meta.get("input_fingerprint") != input_fingerprint(project):
            stale_reasons.append("input/original changed since RENDER")
        if meta.get("config_sha256") is not None:
            if meta.get("config_sha256") != config_sha256(cfg):
                stale_reasons.append("config changed since RENDER")
        if meta.get("project_json_sha256") != sha256_file(project / "project.json"):
            stale_reasons.append("project.json changed since RENDER")
        if meta.get("copy_sha256") != copy_file_sha256(project):
            stale_reasons.append("fixed copy changed since RENDER")
        # V2 unified config fingerprint (materials SHA-256, plan, copy,
        # subtitles, grade, audio, resolution, fps, export mode, render params)
        if not meta.get("config_fingerprint"):
            stale_reasons.append(
                "work/render_meta.json 缺少 config_fingerprint（旧版渲染结果，需重跑 RENDER）")
        elif meta.get("config_fingerprint") != current_fp["fingerprint"]:
            diffs = fingerprint_components_diff(
                meta.get("config_fingerprint_components"), current_fp["components"])
            stale_reasons.append("配置指纹变化（" + "；".join(diffs) + "）")
    checks.append(
        _check(
            "render_freshness",
            "FAILED" if stale_reasons else "PASSED",
            "; ".join(stale_reasons) if stale_reasons else "candidate matches render_meta fingerprints",
        )
    )

    required_failed = [c for c in checks if c["required"] and c["status"] != "PASSED"]
    overall = "PASSED" if not required_failed else "FAILED"

    report = {
        "checked_at": utc_now_iso(),
        "overall_status": overall,
        "candidate": str(candidate),
        "candidate_sha256": candidate_sha,
        "edit_plan_sha256": sha256_file(locate_edit_plan(project)) if locate_edit_plan(project) else None,
        "subtitles_sha256": sha256_file(srt_path),
        "input_fingerprint": input_fingerprint(project),
        "config_sha256": config_sha256(cfg),
        "config_fingerprint": current_fp["fingerprint"],
        "project_json_sha256": sha256_file(project / "project.json"),
        "copy_sha256": copy_file_sha256(project),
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


def run_qc(project: Path, config_path: Path | None = None) -> int:
    """Invalidate any previous report up front and turn crashes into a
    FAILED report, so a stale PASSED can never survive a broken QC run."""
    dirs = ensure_project_dirs(project)
    write_json(dirs["output"] / "validation_report.json", {
        "checked_at": utc_now_iso(),
        "overall_status": "FAILED",
        "candidate": str(dirs["work"] / "rendered_candidate.mp4"),
        "checks": [_check("qc_running", "FAILED", "QC in progress or crashed; previous report invalidated")],
        "qc_frames": [],
    })
    try:
        return _run_qc_inner(project, config_path=config_path)
    except Exception as exc:
        write_json(dirs["output"] / "validation_report.json", {
            "checked_at": utc_now_iso(),
            "overall_status": "FAILED",
            "candidate": str(dirs["work"] / "rendered_candidate.mp4"),
            "checks": [_check("qc_exception", "FAILED", f"{type(exc).__name__}: {exc}")],
            "qc_frames": [],
        })
        update_state(project, "QC", "FAILED", f"QC crashed: {type(exc).__name__}: {exc}")
        print(f"[QC] FAILED: crashed: {exc}")
        return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="FoodVideoStudio QC stage")
    parser.add_argument("--project", required=True, help="Path to dish project directory")
    parser.add_argument("--config", type=Path, default=None, help="Optional config JSON path")
    args = parser.parse_args()
    return run_qc(resolve_project(args.project), config_path=args.config)


if __name__ == "__main__":
    raise SystemExit(main())

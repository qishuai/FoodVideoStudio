#!/usr/bin/env python3
"""Stage 1 (ENV): Verify Python, FFmpeg, FFprobe, and run real H.264 test encodes."""
from __future__ import annotations

import argparse
import os
import platform
import sys
import tempfile
from pathlib import Path
from typing import Any

from fvs_common import (
    ensure_project_dirs,
    find_tool,
    load_config,
    resolve_project,
    run_cmd,
    update_state,
    utc_now_iso,
    write_json,
)

DEFAULT_ENCODER_PRIORITY = ["h264_nvenc", "h264_qsv", "h264_amf", "libx264", "libopenh264"]


def _detect_hardware(log_file: Path) -> dict[str, Any]:
    cpu_name = platform.processor() or "unknown"
    cpu_cores = os.cpu_count()
    gpus: list[str] = []

    if platform.system().lower() == "windows":
        res_cpu = run_cmd(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-CimInstance Win32_Processor | Select-Object -First 1 -ExpandProperty Name)",
            ],
            log_file=log_file,
            timeout=10,
        )
        if res_cpu.returncode == 0 and res_cpu.stdout.strip():
            cpu_name = res_cpu.stdout.strip().splitlines()[0].strip()

        res_gpu = run_cmd(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name",
            ],
            log_file=log_file,
            timeout=10,
        )
        if res_gpu.returncode == 0 and res_gpu.stdout.strip():
            gpus = [line.strip() for line in res_gpu.stdout.splitlines() if line.strip()]

    return {
        "cpu": cpu_name,
        "cpu_logical_cores": cpu_cores,
        "gpus": gpus,
    }


def _get_first_line(cmd: list[str], log_file: Path) -> str | None:
    res = run_cmd(cmd, log_file=log_file)
    if res.returncode != 0:
        return None
    output = (res.stdout or res.stderr or "").strip()
    return output.splitlines()[0] if output else None


def _list_available_encoders(ffmpeg: str, log_file: Path) -> set[str]:
    res = run_cmd([ffmpeg, "-hide_banner", "-encoders"], log_file=log_file)
    if res.returncode != 0:
        return set()
    found: set[str] = set()
    for line in res.stdout.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[0].startswith("V"):
            found.add(parts[1])
    return found


def _test_encode(ffmpeg: str, encoder: str, log_file: Path) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="fvs_env_test_") as td:
        out_path = Path(td) / f"test_{encoder}.mp4"
        cmd = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=orange:s=320x568:r=30:d=0.5",
            "-c:v",
            encoder,
            "-pix_fmt",
            "yuv420p",
            "-an",
            "-movflags",
            "+faststart",
            str(out_path),
        ]
        res = run_cmd(cmd, log_file=log_file, timeout=30)
        ok = res.returncode == 0 and out_path.exists() and out_path.stat().st_size > 0
        return {
            "encoder": encoder,
            "passed": ok,
            "size_bytes": out_path.stat().st_size if out_path.exists() else 0,
            "error": None if ok else (res.stderr or res.stdout or f"exit {res.returncode}").strip(),
        }


def _choose_preferred_encoder(
    working_encoders: list[str],
    priority: list[str],
    prefer_hw: bool,
) -> tuple[str | None, str]:
    if not working_encoders:
        return None, "No H.264 encoder passed real test encode"
    hw_set = {"h264_nvenc", "h264_qsv", "h264_amf"}
    ordered = priority + [e for e in working_encoders if e not in priority]
    if prefer_hw:
        for enc in ordered:
            if enc in hw_set and enc in working_encoders:
                return enc, f"Hardware encoder '{enc}' passed real test encode (lower CPU & fan noise)"
    for enc in ordered:
        if enc in working_encoders:
            return enc, f"Selected '{enc}' by priority (hardware encoder unavailable or disabled)"
    return working_encoders[0], f"Fallback to '{working_encoders[0]}'"


def run_env(project: Path, config_path: Path | None = None) -> int:
    cfg = load_config(config_path)
    v_cfg = cfg.get("video", {})
    priority = list(v_cfg.get("encoder_priority") or DEFAULT_ENCODER_PRIORITY)
    prefer_hw = bool(v_cfg.get("prefer_hardware_encoder", True))

    dirs = ensure_project_dirs(project)
    log_file = dirs["logs"] / "stage_env.log"
    update_state(project, "ENV", "RUNNING", "Checking hardware, tools, and H.264 encoders")

    hardware = _detect_hardware(log_file)
    ffmpeg = find_tool("ffmpeg")
    ffprobe = find_tool("ffprobe")
    ffmpeg_version = _get_first_line([ffmpeg, "-version"], log_file) if ffmpeg else None
    ffprobe_version = _get_first_line([ffprobe, "-version"], log_file) if ffprobe else None

    encoder_tests: list[dict[str, Any]] = []
    listed_encoders: list[str] = []
    if ffmpeg:
        available = _list_available_encoders(ffmpeg, log_file)
        listed_encoders = [e for e in priority if e in available]
        for enc in listed_encoders:
            encoder_tests.append(_test_encode(ffmpeg, enc, log_file))

    working_encoders = [t["encoder"] for t in encoder_tests if t["passed"]]
    preferred, selection_reason = _choose_preferred_encoder(working_encoders, priority, prefer_hw)

    ok = bool(ffmpeg and ffprobe and working_encoders)
    report: dict[str, Any] = {
        "checked_at": utc_now_iso(),
        "status": "PASSED" if ok else "FAILED",
        "hostname": platform.node(),
        "platform": platform.platform(),
        "hardware": hardware,
        "python": {
            "executable": sys.executable,
            "version": platform.python_version(),
        },
        "tools": {
            "ffmpeg": {"path": ffmpeg, "version": ffmpeg_version},
            "ffprobe": {"path": ffprobe, "version": ffprobe_version},
        },
        "prefer_hardware_encoder": prefer_hw,
        "encoder_priority": priority,
        "listed_h264_encoders": listed_encoders,
        "encoder_tests": encoder_tests,
        "working_h264_encoders": working_encoders,
        "preferred_h264_encoder": preferred,
        "encoder_selection_reason": selection_reason,
    }
    write_json(dirs["work"] / "environment.json", report)

    if ok:
        gpu_summary = ", ".join(hardware["gpus"]) if hardware["gpus"] else "none detected"
        update_state(project, "ENV", "PASSED", f"preferred={preferred} (gpus={gpu_summary})")
        print(f"[ENV] PASSED (preferred={preferred}, working={working_encoders}, gpus={gpu_summary})")
        return 0

    update_state(project, "ENV", "FAILED", "Missing ffmpeg/ffprobe or no working H.264 encoder")
    print("[ENV] FAILED: see work/environment.json and logs/stage_env.log")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="FoodVideoStudio ENV stage")
    parser.add_argument("--project", required=True, help="Path to dish project directory")
    parser.add_argument("--config", type=Path, default=None, help="Optional config JSON path")
    args = parser.parse_args()
    return run_env(resolve_project(args.project), config_path=args.config)


if __name__ == "__main__":
    raise SystemExit(main())

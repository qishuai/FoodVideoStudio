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
    load_config,
    resolve_project,
    run_cmd,
    update_state,
    utc_now_iso,
    validated_tool,
    write_json,
)

# QSV first: proven on the target machine (Intel iGPU); NVENC/AMF trial
# encodes fail there and only waste time. Config can override per machine.
DEFAULT_ENCODER_PRIORITY = ["h264_qsv", "h264_nvenc", "h264_amf", "libx264", "libopenh264"]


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


def _validated_tool(name: str, cfg: dict[str, Any], log_file: Path) -> tuple[str | None, str | None]:
    """Resolve a tool and prove it runs; returns (path, version_or_error)."""
    path, err = validated_tool(name, cfg, log_file)
    if err:
        return None, err
    version = _get_first_line([path, "-version"], log_file)
    return path, version or f"{name} at {path} failed -version check"


def _get_first_line(cmd: list[str], log_file: Path) -> str | None:
    res = run_cmd(cmd, log_file=log_file, timeout=30)
    if res.returncode != 0:
        return None
    output = (res.stdout or res.stderr or "").strip()
    return output.splitlines()[0] if output else None


def _list_available_encoders(ffmpeg: str, log_file: Path) -> set[str]:
    res = run_cmd([ffmpeg, "-hide_banner", "-encoders"], log_file=log_file, timeout=30)
    if res.returncode != 0:
        return set()
    found: set[str] = set()
    for line in res.stdout.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[0].startswith("V"):
            found.add(parts[1])
    return found


def _test_encode(ffmpeg: str, encoder: str, log_file: Path | None,
                 width: int = 1080, height: int = 1920, fps: int = 30,
                 preset: str = "medium", crf: int = 18, hw_quality: int = 18) -> dict[str, Any]:
    """Trial-encode at the real output spec; some HW encoders pass tiny
    frames but fail at 1080x1920 with production quality parameters."""
    quality: list[str] = []
    if encoder == "libx264":
        quality = ["-preset", preset, "-crf", str(crf)]
    elif encoder == "h264_qsv":
        quality = ["-global_quality", str(hw_quality), "-preset", "medium"]
    elif encoder == "h264_nvenc":
        quality = ["-rc", "vbr", "-cq", str(hw_quality), "-b:v", "0", "-preset", "p5"]
    elif encoder == "h264_amf":
        quality = ["-rc", "cqp", "-qp_i", str(hw_quality), "-qp_p", str(hw_quality)]
    elif encoder == "libopenh264":
        quality = ["-b:v", "12M"]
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
            f"color=c=orange:s={width}x{height}:r={fps}:d=0.5",
            "-c:v",
            encoder,
            *quality,
            "-pix_fmt",
            "yuv420p",
            "-an",
            "-movflags",
            "+faststart",
            str(out_path),
        ]
        res = run_cmd(cmd, log_file=log_file, timeout=60)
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
    else:
        # prefer_hardware_encoder=false must actually take effect: software
        # encoders first, hardware only when no software encoder works.
        for enc in ordered:
            if enc not in hw_set and enc in working_encoders:
                return enc, f"Selected software encoder '{enc}' (prefer_hardware_encoder=false)"
    for enc in ordered:
        if enc in working_encoders:
            return enc, f"Selected '{enc}' by priority (hardware encoder unavailable or disabled)"
    return working_encoders[0], f"Fallback to '{working_encoders[0]}'"


def run_env(project: Path, config_path: Path | None = None) -> int:
    cfg = load_config(config_path)
    v_cfg = cfg.get("video", {})
    raw_priority = v_cfg.get("encoder_priority", DEFAULT_ENCODER_PRIORITY)
    priority_valid = (
        isinstance(raw_priority, list) and bool(raw_priority)
        and all(isinstance(e, str) and e.strip() for e in raw_priority)
    )
    priority = list(raw_priority) if priority_valid else []
    prefer_hw = bool(v_cfg.get("prefer_hardware_encoder", True))

    dirs = ensure_project_dirs(project)
    log_file = dirs["logs"] / "stage_env.log"
    update_state(project, "ENV", "RUNNING", "Checking hardware, tools, and H.264 encoders")

    hardware = _detect_hardware(log_file)
    ffmpeg, ffmpeg_version = _validated_tool("ffmpeg", cfg, log_file)
    ffprobe, ffprobe_version = _validated_tool("ffprobe", cfg, log_file)
    # Collect tool error messages BEFORE nulling version fields, so the
    # report can show why ffmpeg/ffprobe is unavailable while still
    # presenting version as None in the tools section.
    tool_errors = [v for v in (ffmpeg_version, ffprobe_version)
                   if v and ("not found" in v or "not a file" in v or "failed" in v)]
    if ffmpeg is None:
        ffmpeg_version = None
    if ffprobe is None:
        ffprobe_version = None

    encoder_tests: list[dict[str, Any]] = []
    listed_encoders: list[str] = []
    if ffmpeg:
        available = _list_available_encoders(ffmpeg, log_file)
        listed_encoders = [e for e in priority if e in available]
        for enc in listed_encoders:
            encoder_tests.append(_test_encode(
                ffmpeg, enc, log_file,
                width=int(v_cfg.get("width", 2160)), height=int(v_cfg.get("height", 3840)),
                fps=int(v_cfg.get("fps", 30)), preset=str(v_cfg.get("preset", "medium")),
                crf=int(v_cfg.get("crf", 18)), hw_quality=int(v_cfg.get("hw_quality", 18)),
            ))

    filters: dict[str, bool] = {}
    if ffmpeg:
        res_f = run_cmd([ffmpeg, "-hide_banner", "-filters"], log_file=log_file, timeout=30)
        listed_f = {line.split()[1] for line in res_f.stdout.splitlines() if len(line.split()) >= 2}
        filters = {name: name in listed_f for name in ("zscale", "tonemap", "loudnorm", "ass")}
    working_encoders = [t["encoder"] for t in encoder_tests if t["passed"]]
    preferred, selection_reason = _choose_preferred_encoder(working_encoders, priority, prefer_hw)

    required_filters = ("zscale", "tonemap", "loudnorm", "ass")
    missing_filters = [name for name in required_filters if not filters.get(name)]
    python_ok = sys.version_info >= (3, 10)
    ok = bool(ffmpeg and ffprobe and working_encoders and priority_valid
              and not missing_filters and python_ok)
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
        "filters": filters,
        "missing_filters": missing_filters,
        "tool_errors": tool_errors,
        "encoder_priority_valid": priority_valid,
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

    reasons = []
    if not priority_valid:
        reasons.append("video.encoder_priority must be a non-empty list of strings")
    if tool_errors:
        reasons.append("; ".join(tool_errors))
    if missing_filters:
        reasons.append(f"missing ffmpeg filters: {missing_filters}")
    if not python_ok:
        reasons.append("Python 3.10+ required")
    if not working_encoders:
        reasons.append("no working H.264 encoder")
    update_state(project, "ENV", "FAILED", "; ".join(reasons) or "environment check failed")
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

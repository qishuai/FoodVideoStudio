#!/usr/bin/env python3
"""Stage 2 (MEDIA): Inspect all original videos in input/original/ (read-only)."""
from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from fvs_common import (
    ensure_project_dirs,
    list_input_videos,
    parse_fraction,
    probe_media,
    resolve_project,
    safe_float,
    safe_int,
    update_state,
    utc_now_iso,
    write_json,
)


def _extract_rotation(stream: dict[str, Any]) -> int:
    tags = stream.get("tags") or {}
    if "rotate" in tags:
        rot = safe_int(tags.get("rotate"), 0) or 0
        return rot % 360
    for side in stream.get("side_data_list") or []:
        if "rotation" in side:
            rot = safe_int(side.get("rotation"), 0) or 0
            return (-rot) % 360
    return 0


def _summarize_probe(path: Path, data: dict[str, Any]) -> dict[str, Any]:
    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    video_streams = [s for s in streams if s.get("codec_type") == "video"]
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]

    primary_v = video_streams[0] if video_streams else None
    width = safe_int(primary_v.get("width")) if primary_v else None
    height = safe_int(primary_v.get("height")) if primary_v else None
    rotation = _extract_rotation(primary_v) if primary_v else 0
    if width and height and rotation in (90, 270):
        display_w, display_h = height, width
    else:
        display_w, display_h = width, height

    fps = None
    if primary_v:
        fps = parse_fraction(primary_v.get("avg_frame_rate")) or parse_fraction(
            primary_v.get("r_frame_rate")
        )

    duration = safe_float(fmt.get("duration"))
    if duration is None and primary_v:
        duration = safe_float(primary_v.get("duration"))

    audio_info = [
        {
            "index": s.get("index"),
            "codec": s.get("codec_name"),
            "channels": safe_int(s.get("channels")),
            "sample_rate": safe_int(s.get("sample_rate")),
            "duration": safe_float(s.get("duration")),
        }
        for s in audio_streams
    ]

    return {
        "filename": path.name,
        "path": str(path),
        "size_bytes": path.stat().st_size,
        "status": "OK" if primary_v else "ERROR",
        "error": None if primary_v else "No video stream found",
        "format_name": fmt.get("format_name"),
        "duration_sec": round(duration, 4) if duration is not None else None,
        "bit_rate": safe_int(fmt.get("bit_rate")),
        "video": {
            "codec": primary_v.get("codec_name") if primary_v else None,
            "pix_fmt": primary_v.get("pix_fmt") if primary_v else None,
            "coded_width": width,
            "coded_height": height,
            "rotation": rotation,
            "display_width": display_w,
            "display_height": display_h,
            "fps": fps,
        }
        if primary_v
        else None,
        "audio_stream_count": len(audio_streams),
        "audio_streams": audio_info,
    }


def run_media(project: Path) -> int:
    dirs = ensure_project_dirs(project)
    log_file = dirs["logs"] / "stage_media.log"
    update_state(project, "MEDIA", "RUNNING", "Scanning input/original/")

    videos = list_input_videos(project)
    if not videos:
        inventory = {
            "scanned_at": utc_now_iso(),
            "project": project.name,
            "input_dir": str(dirs["input"]),
            "total_files": 0,
            "valid_files": 0,
            "failed_files": 0,
            "total_duration_sec": 0.0,
            "files": [],
            "error": "No video files found in input/original/",
        }
        write_json(dirs["work"] / "media_inventory.json", inventory)
        update_state(project, "MEDIA", "BLOCKED", "input/original/ contains no video files")
        print("[MEDIA] BLOCKED: no video files found in input/original/")
        return 1

    records: list[dict[str, Any]] = []
    valid_count = 0
    failed_count = 0
    total_duration = 0.0

    for path in videos:
        probe, err = probe_media(path, log_file=log_file)
        if err or probe is None:
            failed_count += 1
            records.append(
                {
                    "filename": path.name,
                    "path": str(path),
                    "size_bytes": path.stat().st_size,
                    "status": "ERROR",
                    "error": err or "Unknown ffprobe error",
                }
            )
            continue

        rec = _summarize_probe(path, probe)
        records.append(rec)
        if rec["status"] == "OK":
            valid_count += 1
            total_duration += float(rec.get("duration_sec") or 0.0)
        else:
            failed_count += 1

    inventory = {
        "scanned_at": utc_now_iso(),
        "project": project.name,
        "input_dir": str(dirs["input"]),
        "total_files": len(records),
        "valid_files": valid_count,
        "failed_files": failed_count,
        "total_duration_sec": round(total_duration, 3),
        "files": records,
    }
    write_json(dirs["work"] / "media_inventory.json", inventory)

    if valid_count == 0:
        update_state(project, "MEDIA", "FAILED", "All input files failed to parse")
        print("[MEDIA] FAILED: all input files failed to parse")
        return 1

    status_note = f"valid={valid_count}, failed={failed_count}, duration={total_duration:.2f}s"
    if failed_count > 0:
        update_state(project, "MEDIA", "PASSED", status_note + " (check failed_files)")
    else:
        update_state(project, "MEDIA", "PASSED", status_note)
    print(f"[MEDIA] PASSED ({status_note})")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="FoodVideoStudio MEDIA stage")
    parser.add_argument("--project", required=True, help="Path to dish project directory")
    args = parser.parse_args()
    return run_media(resolve_project(args.project))


if __name__ == "__main__":
    raise SystemExit(main())

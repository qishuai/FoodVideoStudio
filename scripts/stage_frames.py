#!/usr/bin/env python3
"""Stage 3 (FRAMES): Extract representative frames and generate contact_sheet.jpg."""
from __future__ import annotations

import argparse
import math
import shutil
from pathlib import Path
from typing import Any

from fvs_common import (
    ensure_project_dirs,
    find_tool,
    load_config,
    read_json,
    resolve_project,
    run_cmd,
    update_state,
    utc_now_iso,
    write_json,
)


def _sample_timestamps(duration: float, interval: float, min_n: int, max_n: int) -> list[float]:
    if duration <= 0:
        return [0.0]
    count = max(min_n, min(max_n, int(math.floor(duration / max(interval, 0.25))) + 1))
    if count == 1:
        return [round(duration / 2.0, 3)]
    step = duration / (count + 1)
    return [round(step * (i + 1), 3) for i in range(count)]


def _build_contact_sheet(
    ffmpeg: str,
    image_paths: list[Path],
    output_path: Path,
    cols: int,
    tile_w: int,
    log_file: Path,
) -> tuple[bool, str | None]:
    if not image_paths:
        return False, "No frames available for contact sheet"
    rows = math.ceil(len(image_paths) / cols)
    list_file = output_path.with_suffix(".concat.txt")
    with list_file.open("w", encoding="utf-8") as f:
        for img in image_paths:
            escaped = img.resolve().as_posix().replace("'", r"'\''")
            f.write(f"file '{escaped}'\n")
    tile_h = int(round(tile_w * 16 / 9))
    vf = (
        f"scale={tile_w}:{tile_h}:force_original_aspect_ratio=decrease,"
        f"pad={tile_w}:{tile_h}:(ow-iw)/2:(oh-ih)/2:color=black,"
        f"tile={cols}x{rows}:margin=6:padding=6:color=0x1f1f1f"
    )
    cmd = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(list_file),
        "-vf",
        vf,
        "-frames:v",
        "1",
        "-q:v",
        "3",
        str(output_path),
    ]
    res = run_cmd(cmd, log_file=log_file)
    try:
        list_file.unlink(missing_ok=True)
    except OSError:
        pass
    if res.returncode != 0 or not output_path.exists():
        return False, (res.stderr or res.stdout or f"exit {res.returncode}").strip()
    return True, None


def run_frames(project: Path, config_path: Path | None = None) -> int:
    cfg = load_config(config_path)
    frames_cfg = cfg.get("frames", {})
    interval = float(frames_cfg.get("interval_sec", 1.0))
    min_n = int(frames_cfg.get("min_frames_per_clip", 2))
    max_n = int(frames_cfg.get("max_frames_per_clip", 12))
    thumb_w = int(frames_cfg.get("thumb_width", 360))
    cols = int(frames_cfg.get("contact_sheet_cols", 4))
    max_tiles = int(frames_cfg.get("contact_sheet_max_tiles", 48))

    dirs = ensure_project_dirs(project)
    log_file = dirs["logs"] / "stage_frames.log"
    update_state(project, "FRAMES", "RUNNING", "Extracting representative frames")

    ffmpeg = find_tool("ffmpeg")
    if not ffmpeg:
        update_state(project, "FRAMES", "FAILED", "ffmpeg not found in PATH")
        print("[FRAMES] FAILED: ffmpeg not found")
        return 1

    inv_path = dirs["work"] / "media_inventory.json"
    inventory = read_json(inv_path)
    if not inventory or not inventory.get("files"):
        update_state(project, "FRAMES", "FAILED", "media_inventory.json missing or empty; run MEDIA first")
        print("[FRAMES] FAILED: run MEDIA stage first")
        return 1

    valid_files = [f for f in inventory["files"] if f.get("status") == "OK"]
    if not valid_files:
        update_state(project, "FRAMES", "FAILED", "No valid files in media_inventory.json")
        print("[FRAMES] FAILED: no valid files")
        return 1

    # Reset previous extracted frames cleanly
    if dirs["frames"].exists():
        shutil.rmtree(dirs["frames"])
    dirs["frames"].mkdir(parents=True, exist_ok=True)

    manifest_clips: list[dict[str, Any]] = []
    all_frames: list[Path] = []
    errors: list[dict[str, str]] = []

    for rec in valid_files:
        src = Path(rec["path"])
        duration = float(rec.get("duration_sec") or 0.0)
        clip_dir = dirs["frames"] / src.stem
        clip_dir.mkdir(parents=True, exist_ok=True)
        timestamps = _sample_timestamps(duration, interval, min_n, max_n)
        extracted: list[dict[str, Any]] = []

        for idx, ts in enumerate(timestamps, start=1):
            out_img = clip_dir / f"f_{idx:02d}_{ts:06.2f}s.jpg"
            cmd = [
                ffmpeg,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                f"{ts:.3f}",
                "-i",
                str(src),
                "-frames:v",
                "1",
                "-vf",
                f"scale={thumb_w}:-2",
                "-q:v",
                "4",
                str(out_img),
            ]
            res = run_cmd(cmd, log_file=log_file)
            if res.returncode == 0 and out_img.exists() and out_img.stat().st_size > 0:
                extracted.append({"time_sec": ts, "path": str(out_img)})
                all_frames.append(out_img)
            else:
                errors.append(
                    {
                        "source": src.name,
                        "time_sec": str(ts),
                        "error": (res.stderr or res.stdout or f"exit {res.returncode}").strip(),
                    }
                )

        manifest_clips.append(
            {
                "filename": rec["filename"],
                "duration_sec": duration,
                "frame_count": len(extracted),
                "frames": extracted,
            }
        )

    # Pick evenly spaced subset for contact sheet if too many frames
    sheet_frames = all_frames
    if len(all_frames) > max_tiles:
        step = len(all_frames) / max_tiles
        sheet_frames = [all_frames[int(i * step)] for i in range(max_tiles)]

    contact_sheet = dirs["work"] / "contact_sheet.jpg"
    sheet_ok, sheet_err = _build_contact_sheet(
        ffmpeg, sheet_frames, contact_sheet, cols=cols, tile_w=thumb_w, log_file=log_file
    )

    manifest = {
        "generated_at": utc_now_iso(),
        "total_clips": len(manifest_clips),
        "total_frames": len(all_frames),
        "contact_sheet": str(contact_sheet) if sheet_ok else None,
        "contact_sheet_tiles": len(sheet_frames) if sheet_ok else 0,
        "contact_sheet_error": sheet_err,
        "errors": errors,
        "clips": manifest_clips,
    }
    write_json(dirs["work"] / "frames_manifest.json", manifest)

    ok = len(all_frames) > 0 and sheet_ok
    if ok:
        note = f"clips={len(manifest_clips)}, frames={len(all_frames)}, errors={len(errors)}"
        update_state(project, "FRAMES", "PASSED", note)
        print(f"[FRAMES] PASSED ({note})")
        return 0

    update_state(project, "FRAMES", "FAILED", sheet_err or "Frame extraction failed")
    print(f"[FRAMES] FAILED: {sheet_err or 'no frames extracted'}")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="FoodVideoStudio FRAMES stage")
    parser.add_argument("--project", required=True, help="Path to dish project directory")
    parser.add_argument("--config", type=Path, default=None, help="Optional config JSON path")
    args = parser.parse_args()
    return run_frames(resolve_project(args.project), config_path=args.config)


if __name__ == "__main__":
    raise SystemExit(main())

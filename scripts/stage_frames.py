#!/usr/bin/env python3
"""Stage 3 (FRAMES): Extract representative frames and generate contact_sheet.jpg."""
from __future__ import annotations

import argparse
import hashlib
import math
import os
import re
import shutil
from pathlib import Path
from typing import Any

from fvs_common import (
    ensure_project_dirs,
    is_link as _is_link,
    load_config,
    read_json,
    resolve_project,
    run_cmd,
    safe_float,
    safe_rmtree as _safe_rmtree,
    update_state,
    utc_now_iso,
    validated_tool,
    write_json,
)
from shot_screen import candidate_timestamps_for_profile, screen_clip


def _sample_timestamps(duration: float, interval: float, min_n: int, max_n: int) -> list[float]:
    if duration <= 0:
        return [0.0]
    count = max(min_n, min(max_n, int(math.floor(duration / max(interval, 0.25))) + 1))
    if count == 1:
        return [round(duration / 2.0, 3)]
    step = duration / (count + 1)
    return [round(step * (i + 1), 3) for i in range(count)]


def _merge_ts(points: list[float], tol: float = 0.15) -> list[float]:
    out: list[float] = []
    for p in sorted(points):
        if not out or abs(p - out[-1]) > tol:
            out.append(round(p, 3))
    return out


def _frame_targets(timestamps: list[float], fps: float) -> list[tuple[int, float]]:
    """Map requested timestamps to (frame_index, exact_frame_time) pairs.

    Frames are selected by index in the extraction pass, so the label written
    next to each image is the frame's real time (idx / fps), never a guess.
    """
    targets: dict[int, float] = {}
    for ts in timestamps:
        idx = max(0, int(round(ts * fps)))
        if idx not in targets:
            targets[idx] = round(idx / fps, 3)
    return sorted(targets.items())


def _hdr_to_sdr_filter() -> str:
    """HDR (PQ/HLG) -> SDR BT.709 tone-map chain used for extracted frames."""
    return ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
            "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p")


def _batch_filter(select_expr: str, is_hdr: bool, thumb_w: int) -> str:
    """Filter chain for batched frame extraction.

    select runs FIRST so only the chosen frames are tone-mapped/scaled; a 4K
    HDR source would otherwise be tone-mapped at full resolution for every
    frame just to keep a handful of thumbnails (same output, several times
    faster)."""
    parts = [f"select={select_expr}"]
    if is_hdr:
        parts.append(_hdr_to_sdr_filter())
    parts.append(f"scale={thumb_w}:-2")
    return ",".join(parts)


def _drawtext_escape(text: str) -> str:
    text = re.sub(r"[^A-Za-z0-9_ .\-]", "_", text)
    return text.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def _build_contact_sheet(
    ffmpeg: str,
    image_paths: list[Path],
    output_path: Path,
    cols: int,
    tile_w: int,
    log_file: Path,
    labels: list[str] | None = None,
) -> tuple[bool, str | None]:
    """Contact sheet with filename+timestamp burned under each tile, so the
    agent can map a tile back to (source, time) without guessing order."""
    if not image_paths:
        return False, "No frames available for contact sheet"
    rows = math.ceil(len(image_paths) / cols)
    tile_h = int(round(tile_w * 16 / 9))
    labels = labels or [""] * len(image_paths)
    inputs: list[str] = []
    for img in image_paths:
        inputs.extend(["-i", str(img)])
    parts: list[str] = []
    for i, label in enumerate(labels):
        chain = (f"[{i}:v]scale={tile_w}:{tile_h}:force_original_aspect_ratio=decrease,"
                 f"pad={tile_w}:{tile_h}:(ow-iw)/2:(oh-ih)/2:color=black")
        if label:
            chain += (f",drawtext=text='{_drawtext_escape(label)}':fontsize=20:"
                      "fontcolor=white:borderw=2:bordercolor=black:x=6:y=h-28")
        parts.append(chain + f"[t{i}]")
    layout = "|".join(f"{(i % cols) * tile_w}_{(i // cols) * tile_h}" for i in range(len(image_paths)))
    grid_inputs = "".join(f"[t{i}]" for i in range(len(image_paths)))
    parts.append(f"{grid_inputs}xstack=inputs={len(image_paths)}:layout={layout}[sheet]")
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        *inputs,
        "-filter_complex", ";".join(parts),
        "-map", "[sheet]",
        "-frames:v", "1", "-q:v", "3", str(output_path),
    ]
    res = run_cmd(cmd, log_file=log_file, timeout=120)
    if res.returncode != 0 or not output_path.exists():
        return False, (res.stderr or res.stdout or f"exit {res.returncode}").strip()
    return True, None


def run_frames(project: Path, config_path: Path | None = None) -> int:
    cfg = load_config(config_path)
    frames_cfg = cfg.get("frames", {})
    try:
        interval = float(frames_cfg.get("interval_sec", 1.0))
        min_n = int(frames_cfg.get("min_frames_per_clip", 2))
        max_n = int(frames_cfg.get("max_frames_per_clip", 12))
        thumb_w = int(frames_cfg.get("thumb_width", 360))
        cols = int(frames_cfg.get("contact_sheet_cols", 4))
        max_tiles = int(frames_cfg.get("contact_sheet_max_tiles", 48))
    except (TypeError, ValueError):
        interval, min_n, max_n, thumb_w, cols, max_tiles = -1.0, 0, 0, 0, 0, 0
    config_ok = (0.1 <= interval <= 10.0 and 1 <= min_n <= max_n <= 120
                 and 64 <= thumb_w <= 1920 and 1 <= cols <= 12 and cols <= max_tiles <= 400)
    from fvs_common import plan_mode

    try:
        mode = plan_mode(project)
    except ValueError:
        mode = "model"
    if mode == "model":
        # Denser sampling so the agent can locate action timestamps precisely.
        interval = min(interval, 0.5)
        max_n = max(max_n, 24)
    dirs = ensure_project_dirs(project)
    if not config_ok:
        update_state(project, "FRAMES", "FAILED",
                     "invalid frames config (interval/min/max/thumb/cols/max_tiles out of range)")
        print("[FRAMES] FAILED: invalid frames config values")
        return 1
    log_file = dirs["logs"] / "stage_frames.log"
    update_state(project, "FRAMES", "RUNNING", "Extracting representative frames")

    ffmpeg, tool_err = validated_tool("ffmpeg", cfg, log_file)
    if not ffmpeg:
        update_state(project, "FRAMES", "FAILED", tool_err or "ffmpeg not found")
        print(f"[FRAMES] FAILED: {tool_err or 'ffmpeg not found'}")
        return 1

    inv_path = dirs["work"] / "media_inventory.json"
    inventory = read_json(inv_path)
    if not inventory or not inventory.get("files"):
        update_state(project, "FRAMES", "FAILED", "media_inventory.json missing or empty; run MEDIA first")
        print("[FRAMES] FAILED: run MEDIA stage first")
        return 1

    valid_files = [f for f in inventory["files"] if isinstance(f, dict) and f.get("status") == "OK"]
    if not valid_files:
        update_state(project, "FRAMES", "FAILED", "No valid files in media_inventory.json")
        print("[FRAMES] FAILED: no valid files")
        return 1
    # Validate every record BEFORE touching previous frames: sources must be
    # inside input/original, exist, and match the inventory fingerprint.
    input_dir = (project / "input" / "original").resolve()
    sources: list[Path] = []
    for rec in valid_files:
        raw_path = str(rec.get("path") or "")
        src = Path(raw_path)
        src = src if src.is_absolute() else project / src
        try:
            resolved = src.resolve()
        except OSError:
            resolved = src
        if input_dir not in resolved.parents or not resolved.is_file():
            update_state(project, "FRAMES", "FAILED",
                         f"inventory source missing/outside input: {raw_path}; re-run MEDIA")
            print(f"[FRAMES] FAILED: stale inventory entry {raw_path}; re-run MEDIA")
            return 1
        if rec.get("size_bytes") is not None and resolved.stat().st_size != rec["size_bytes"]:
            update_state(project, "FRAMES", "FAILED",
                         f"source changed since MEDIA: {resolved.name}; re-run MEDIA")
            print(f"[FRAMES] FAILED: {resolved.name} changed since MEDIA; re-run MEDIA")
            return 1
        if rec.get("mtime_ns") is not None and resolved.stat().st_mtime_ns != rec["mtime_ns"]:
            update_state(project, "FRAMES", "FAILED",
                         f"source changed since MEDIA: {resolved.name}; re-run MEDIA")
            print(f"[FRAMES] FAILED: {resolved.name} changed since MEDIA; re-run MEDIA")
            return 1
        sources.append(resolved)

    # Extract into a temp sibling; swap in only on success so a failed run
    # never destroys the previous usable frames.
    tmp_frames = dirs["work"] / f"frames.tmp.{os.getpid()}"
    if tmp_frames.exists():
        _safe_rmtree(project, tmp_frames)
    tmp_frames.mkdir(parents=True)

    manifest_clips: list[dict[str, Any]] = []
    all_frames: list[Path] = []
    frame_labels: list[str] = []
    frames_by_clip: list[list[tuple[Path, str]]] = []
    errors: list[dict[str, str]] = []
    attempted = 0
    screen_profiles: list[dict[str, Any]] = []

    for clip_idx, (rec, src) in enumerate(zip(valid_files, sources), start=1):
        duration = float(rec.get("duration_sec") or 0.0)
        digest = hashlib.sha256(src.name.encode("utf-8")).hexdigest()[:8]
        safe_stem = re.sub(r"[^A-Za-z0-9_\-]", "_", src.stem)[:40] or "clip"
        clip_dir = tmp_frames / f"{clip_idx:02d}_{safe_stem}_{digest}"
        clip_dir.mkdir(parents=True, exist_ok=True)
        video_info = rec.get("video") or {}
        stream_index = video_info.get("stream_index")
        transfer = str(video_info.get("color_transfer") or "")
        is_hdr = transfer in {"smpte2084", "arib-std-b67"}
        clip_frames: list[tuple[Path, str]] = []

        # Local screening (one decode pass) -> adaptive candidate timestamps.
        # Falls back to fixed grid if screening is disabled or fails.
        # rule mode does not use frame positions (plan is deterministic), so
        # screening there would only double the decode cost for nothing.
        sc_enabled = bool((cfg.get("shot_screen") or {}).get("enabled", True))
        if sc_enabled and duration > 0 and mode != "rule":
            try:
                profile = screen_clip(ffmpeg, src, duration, is_hdr, cfg, log_file)
                timestamps = candidate_timestamps_for_profile(
                    profile, cfg, base_interval=interval, min_frames=min_n,
                    max_frames=max_n)
                if profile.stats.get("screening_ok", 0.0) < 1.0:
                    errors.append({"source": src.name, "time_sec": "-",
                                   "error": "shot_screen failed; fell back to fixed grid"})
                # honour model-mode density floor (already capped by max_frames)
                if mode == "model" and len(timestamps) < min_n:
                    ts_fixed = _sample_timestamps(duration, min(interval, 0.5),
                                                  min_n, max_n)
                    timestamps = _merge_ts(timestamps + ts_fixed)[:max_n]
                profile.candidate_timestamps = timestamps
                screen_profiles.append(profile.to_dict())
            except Exception as exc:  # screening must never break FRAMES
                errors.append({"source": src.name, "time_sec": "-",
                               "error": f"shot_screen failed: {exc}"})
                timestamps = _sample_timestamps(duration, interval, min_n, max_n)
        else:
            timestamps = _sample_timestamps(duration, interval, min_n, max_n)
        extracted: list[dict[str, Any]] = []

        # Batch extraction: one ffmpeg process selects the exact frames by
        # frame index (select=eq(n,..)+..) with -fps_mode passthrough, so the
        # image at each position really is the frame at that timestamp. The
        # old fps= filter resampled to a uniform grid and mislabelled every
        # frame whenever the timestamp list was not uniform.
        # Falls back to per-timestamp seek only if batch fails or under-produces.
        fps = safe_float(video_info.get("fps")) or 0.0
        batch_ok = False
        targets: list[tuple[int, float]] = []
        if duration > 0 and len(timestamps) >= 2 and fps > 0:
            targets = _frame_targets(timestamps, fps)
            select_expr = "+".join(f"eq(n\\,{n})" for n, _ in targets)
            map_args = ["-map", f"0:{stream_index}"] if isinstance(stream_index, int) else ["-map", "0:v:0"]
            batch_pattern = clip_dir / "b_%03d.jpg"
            cmd_batch = [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(src), *map_args,
                "-vf", _batch_filter(select_expr, is_hdr, thumb_w),
                "-fps_mode", "passthrough",
                "-frames:v", str(len(targets)),
                "-q:v", "4", str(batch_pattern),
            ]
            res_batch = run_cmd(cmd_batch, log_file=log_file, timeout=180)
            batch_files = sorted(clip_dir.glob("b_*.jpg"))
            if res_batch.returncode == 0 and len(batch_files) == len(targets):
                batch_ok = True
                for idx, (bimg, (_, ts)) in enumerate(zip(batch_files, targets), start=1):
                    out_img = clip_dir / f"f_{idx:02d}_{ts:06.2f}s.jpg"
                    bimg.replace(out_img)
                    extracted.append({"time_sec": ts, "path": str(out_img)})
                    all_frames.append(out_img)
                    label = f"{src.name} {ts:.1f}s"
                    frame_labels.append(label)
                    clip_frames.append((out_img, label))
            else:
                for bimg in batch_files:
                    bimg.unlink(missing_ok=True)

        if not batch_ok:
            for idx, ts in enumerate(timestamps, start=1):
                attempted += 1
                out_img = clip_dir / f"f_{idx:02d}_{ts:06.2f}s.jpg"
                vf_parts = []
                if is_hdr:
                    # Tone-map HDR frames; raw PQ JPEGs look washed out and the
                    # agent misjudges the shot.
                    vf_parts.append(_hdr_to_sdr_filter())
                vf_parts.append(f"scale={thumb_w}:-2")
                map_args = ["-map", f"0:{stream_index}"] if isinstance(stream_index, int) else ["-map", "0:v:0"]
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
                    *map_args,
                    "-frames:v",
                    "1",
                    "-vf",
                    ",".join(vf_parts),
                    "-q:v",
                    "4",
                    str(out_img),
                ]
                res = run_cmd(cmd, log_file=log_file, timeout=60)
                if res.returncode == 0 and out_img.exists() and out_img.stat().st_size > 0:
                    extracted.append({"time_sec": ts, "path": str(out_img)})
                    all_frames.append(out_img)
                    label = f"{src.name} {ts:.1f}s"
                    frame_labels.append(label)
                    clip_frames.append((out_img, label))
                else:
                    errors.append(
                        {
                            "source": src.name,
                            "time_sec": str(ts),
                            "error": (res.stderr or res.stdout or f"exit {res.returncode}").strip(),
                        }
                    )
        else:
            attempted += len(timestamps)

        manifest_clips.append(
            {
                "index": clip_idx,
                "source": rec["filename"],
                "filename": rec["filename"],
                "duration_sec": duration,
                "frame_count": len(extracted),
                "attempted": len(timestamps),
                "frames": extracted,
            }
        )
        frames_by_clip.append(clip_frames)

    # Contact sheet subset: round-robin per clip so every source is
    # represented even when the tile cap kicks in.
    sheet_pairs: list[tuple[Path, str]] = []
    if len(all_frames) <= max_tiles:
        sheet_pairs = list(zip(all_frames, frame_labels))
    else:
        depth = 0
        while len(sheet_pairs) < max_tiles:
            progressed = False
            for clip_frames in frames_by_clip:
                if depth < len(clip_frames) and len(sheet_pairs) < max_tiles:
                    sheet_pairs.append(clip_frames[depth])
                    progressed = True
            if not progressed:
                break
            depth += 1
    sheet_frames = [p for p, _ in sheet_pairs]
    sheet_labels = [label for _, label in sheet_pairs]

    contact_sheet = dirs["work"] / "contact_sheet.jpg"
    if _is_link(contact_sheet):
        _safe_rmtree(project, tmp_frames)
        update_state(project, "FRAMES", "FAILED", "work/contact_sheet.jpg is a link; refusing to overwrite")
        print("[FRAMES] FAILED: contact_sheet.jpg is a link")
        return 1
    sheet_tmp = dirs["work"] / f"contact_sheet.tmp.{os.getpid()}.jpg"
    sheet_ok, sheet_err = _build_contact_sheet(
        ffmpeg, sheet_frames, sheet_tmp, cols=cols, tile_w=thumb_w,
        log_file=log_file, labels=sheet_labels,
    )

    # Manifest paths use the final frames dir (temp dir is swapped into it).
    for clip in manifest_clips:
        for frame in clip["frames"]:
            frame["path"] = str(dirs["frames"] / Path(frame["path"]).relative_to(tmp_frames))
    manifest = {
        "generated_at": utc_now_iso(),
        "total_clips": len(manifest_clips),
        "total_frames": len(all_frames),
        "contact_sheet": str(contact_sheet) if sheet_ok else None,
        "contact_sheet_tiles": len(sheet_frames) if sheet_ok else 0,
        "contact_sheet_error": sheet_err,
        "errors": errors,
        "clips": manifest_clips,
        "shot_screen": screen_profiles,
    }
    write_json(dirs["work"] / "frames_manifest.json", manifest)

    uncovered = [c["filename"] for c in manifest_clips if c["frame_count"] == 0]
    if uncovered:
        sheet_ok = False
        sheet_err = f"No frames extracted for: {uncovered}"
    # Success-rate gate: a clip with most frames missing misaligns model
    # shot selection, so partial extraction is a failure, not a pass.
    weak = [c["filename"] for c in manifest_clips
            if c["attempted"] and c["frame_count"] / c["attempted"] < 0.8]
    if weak:
        sheet_ok = False
        sheet_err = f"frame extraction below 80% for: {weak}"
    if attempted and len(all_frames) / attempted < 0.9:
        sheet_ok = False
        sheet_err = f"overall frame extraction {len(all_frames)}/{attempted} below 90%"
    ok = len(all_frames) > 0 and sheet_ok
    if ok:
        # Swap temp frames in only now that extraction is proven good.
        try:
            if dirs["frames"].exists():
                _safe_rmtree(project, dirs["frames"])
            tmp_frames.replace(dirs["frames"])
            sheet_tmp.replace(contact_sheet)
        except (OSError, ValueError) as exc:
            update_state(project, "FRAMES", "FAILED", f"frames swap failed: {exc}")
            print(f"[FRAMES] FAILED: {exc}")
            return 1
        note = f"clips={len(manifest_clips)}, frames={len(all_frames)}, errors={len(errors)}"
        update_state(project, "FRAMES", "PASSED", note)
        print(f"[FRAMES] PASSED ({note})")
        return 0

    sheet_tmp.unlink(missing_ok=True)
    try:
        _safe_rmtree(project, tmp_frames)
    except (OSError, ValueError):
        pass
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

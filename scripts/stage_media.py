#!/usr/bin/env python3
"""Stage 2 (MEDIA): Inspect all original videos in input/original/ (read-only)."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

from fvs_common import (
    ensure_project_dirs,
    extract_rotation,
    list_input_videos,
    load_config,
    parse_fraction,
    probe_media,
    read_project_settings,
    resolve_project,
    safe_float,
    safe_int,
    update_state,
    utc_now_iso,
    write_json,
)
from fvs_safety import build_material_manifest


def _probe_with_config(path: Path, cfg: dict, log_file: Path):
    """Thin wrapper over fvs_common.probe_media honoring config.tools.ffprobe."""
    return probe_media(path, log_file=log_file, config=cfg)


def _primary_video_stream(streams: list[dict]) -> dict | None:
    """Largest real video stream; attached_pic cover art is not video."""
    candidates = [
        s for s in streams
        if s.get("codec_type") == "video"
        and not (s.get("disposition") or {}).get("attached_pic")
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda s: (safe_int(s.get("width")) or 0) * (safe_int(s.get("height")) or 0))


def _extract_rotation(stream: dict[str, Any]) -> int:
    """Thin wrapper over fvs_common.extract_rotation (single source of truth)."""
    return extract_rotation(stream)


def _summarize_probe(path: Path, data: dict[str, Any], project: Path | None = None) -> dict[str, Any]:
    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    primary_v = _primary_video_stream(streams)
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
    if (duration is None or duration <= 0) and primary_v:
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

    problems: list[str] = []
    if not primary_v:
        problems.append("No video stream found")
    else:
        if not duration or duration <= 0:
            problems.append("duration missing or zero")
        if not width or not height:
            problems.append("width/height missing")
        if not fps or fps <= 0:
            problems.append("fps missing")
    try:
        stat = path.stat()
        size_bytes, mtime_ns = stat.st_size, stat.st_mtime_ns
    except OSError:
        size_bytes, mtime_ns = 0, 0
    rel_path = f"input/original/{path.name}"
    fingerprint = hashlib.sha256(
        f"{path.name}\0{size_bytes}\0{mtime_ns}".encode("utf-8")).hexdigest()
    return {
        "filename": path.name,
        "path": rel_path,
        "size_bytes": size_bytes,
        "mtime_ns": mtime_ns,
        "fingerprint": fingerprint,
        "status": "OK" if not problems else "ERROR",
        "error": "; ".join(problems) if problems else None,
        "format_name": fmt.get("format_name"),
        "duration_sec": round(duration, 4) if duration is not None else None,
        "bit_rate": safe_int(fmt.get("bit_rate")),
        "video": {
            "stream_index": primary_v.get("index") if primary_v else None,
            "codec": primary_v.get("codec_name") if primary_v else None,
            "pix_fmt": primary_v.get("pix_fmt") if primary_v else None,
            "coded_width": width,
            "coded_height": height,
            "rotation": rotation,
            "display_width": display_w,
            "display_height": display_h,
            "fps": fps,
            "color_space": primary_v.get("color_space"),
            "color_primaries": primary_v.get("color_primaries"),
            "color_transfer": primary_v.get("color_transfer"),
            "color_range": primary_v.get("color_range"),
        }
        if primary_v
        else None,
        "audio_stream_count": len(audio_streams),
        "audio_streams": audio_info,
    }


def run_media(project: Path, config_path: Path | None = None) -> int:
    cfg = load_config(config_path)
    dirs = ensure_project_dirs(project)
    log_file = dirs["logs"] / "stage_media.log"
    update_state(project, "MEDIA", "RUNNING", "Scanning input/original/")

    videos = list_input_videos(project)
    if not videos:
        inventory = {
            "scanned_at": utc_now_iso(),
            "project": project.name,
            "input_dir": "input/original",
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
        try:
            probe, err = _probe_with_config(path, cfg, log_file)
            if err or probe is None:
                raise ValueError(err or "Unknown ffprobe error")
            rec = _summarize_probe(path, probe, project)
        except Exception as exc:  # one bad/vanished file must not kill MEDIA
            failed_count += 1
            try:
                size_bytes = path.stat().st_size
            except OSError:
                size_bytes = 0
            records.append(
                {
                    "filename": path.name,
                    "path": f"input/original/{path.name}",
                    "size_bytes": size_bytes,
                    "status": "ERROR",
                    "error": str(exc),
                }
            )
            continue
        records.append(rec)
        if rec["status"] == "OK":
            valid_count += 1
            total_duration += float(rec.get("duration_sec") or 0.0)
        else:
            failed_count += 1

    valid_recs = [r for r in records if r.get("status") == "OK"]
    max_short = 0
    max_long = 0
    hdr_count = 0
    for r in valid_recs:
        v = r.get("video") or {}
        dw = int(v.get("display_width") or v.get("width") or 0)
        dh = int(v.get("display_height") or v.get("height") or 0)
        if dw > 0 and dh > 0:
            max_short = max(max_short, min(dw, dh))
            max_long = max(max_long, max(dw, dh))
        if str(v.get("color_transfer") or "") in {"smpte2084", "arib-std-b67"}:
            hdr_count += 1
    has_true_4k = max_short >= 2000 or max_long >= 3600
    source_profile = {
        "max_short_side": max_short,
        "max_long_side": max_long,
        "has_true_4k": has_true_4k,
        "has_hdr": hdr_count > 0,
        "hdr_clip_count": hdr_count,
        "recommended_export_mode": "dual" if has_true_4k else "1080",
    }

    inventory = {
        "scanned_at": utc_now_iso(),
        "project": project.name,
        "input_dir": "input/original",
        "total_files": len(records),
        "valid_files": valid_count,
        "failed_files": failed_count,
        "total_duration_sec": round(total_duration, 3),
        "source_profile": source_profile,
        "files": records,
    }
    # V2 data safety: SHA-256 manifest, filename normalisation index,
    # cross-project duplicate warning (warning only, never deletes).
    material_manifest = build_material_manifest(project, write=True)
    isolation_errors = list(material_manifest.get("isolation_errors") or [])
    isolation_warnings = list(material_manifest.get("isolation_warnings") or [])
    duplicates = list(material_manifest.get("cross_project_duplicates") or [])
    inventory["materials_manifest"] = "work/materials_manifest.json"
    inventory["material_sha256"] = {
        f["filename"]: f["sha256"] for f in material_manifest.get("files") or []}
    inventory["material_normalized_names"] = {
        f["filename"]: f["normalized_name"] for f in material_manifest.get("files") or []}
    inventory["material_isolation_errors"] = isolation_errors
    inventory["material_isolation_warnings"] = isolation_warnings
    inventory["material_duplicate_warnings"] = duplicates
    write_json(dirs["work"] / "media_inventory.json", inventory)

    if isolation_errors:
        detail = "；".join(isolation_errors)
        update_state(project, "MEDIA", "FAILED", f"素材隔离检查未通过：{detail}")
        print(f"[MEDIA] FAILED: {detail}")
        return 1

    if valid_count == 0:
        update_state(project, "MEDIA", "FAILED", "All input files failed to parse")
        print("[MEDIA] FAILED: all input files failed to parse")
        return 1

    status_note = f"valid={valid_count}, failed={failed_count}, duration={total_duration:.2f}s"
    proj_export = str(read_project_settings(project).get("export_mode") or "").strip().lower()
    if valid_recs and not has_true_4k and proj_export in {"dual", "4k"}:
        warn_4k = (
            f"源素材最高仅 {max_short}x{max_long}，并非真 4K；"
            f"当前 export_mode={proj_export} 会上采样浪费算力和体积，建议改为 1080"
        )
        status_note += f"; WARNING {warn_4k}"
        print(f"[MEDIA] WARNING: {warn_4k}")
    if hdr_count > 0:
        status_note += f"; HDR={hdr_count}条(将自动 tone-map 转 SDR BT.709)"
    if duplicates:
        dup_desc = "；".join(
            f"{d.get('file')} 与项目 {d.get('other_project')} 的 {d.get('other_file')} 完全相同"
            for d in duplicates[:5])
        status_note += f"; WARNING 跨项目重复素材: {dup_desc}"
        print(f"[MEDIA] WARNING: 跨项目重复素材（不会自动删除，请人工确认）：{dup_desc}")
    for warning in isolation_warnings[:5]:
        status_note += f"; WARNING {warning}"
        print(f"[MEDIA] WARNING: {warning}")
    if failed_count > 0:
        raw_allow = read_project_settings(project).get("allow_failed_media") or []
        if not isinstance(raw_allow, list) or not all(isinstance(x, str) for x in raw_allow):
            update_state(project, "MEDIA", "FAILED",
                         "project.json allow_failed_media must be a list of filenames")
            print("[MEDIA] FAILED: allow_failed_media must be a list of filenames")
            return 1
        acknowledged = set(raw_allow)
        failed_names = {r["filename"] for r in records if r.get("status") != "OK"}
        unacknowledged = sorted(failed_names - acknowledged)
        if unacknowledged:
            update_state(
                project, "MEDIA", "BLOCKED",
                status_note + f"; unparseable: {unacknowledged}. Replace them, or list them in "
                "project.json allow_failed_media to proceed without them.",
            )
            print(f"[MEDIA] BLOCKED: unparseable files {unacknowledged} (see work/media_inventory.json)")
            return 1
        status_note += " (failed files acknowledged in project.json)"
    update_state(project, "MEDIA", "PASSED", status_note)
    print(f"[MEDIA] PASSED ({status_note})")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="FoodVideoStudio MEDIA stage")
    parser.add_argument("--project", required=True, help="Path to dish project directory")
    parser.add_argument("--config", type=Path, default=None, help="Optional config JSON path")
    args = parser.parse_args()
    return run_media(resolve_project(args.project), config_path=args.config)


if __name__ == "__main__":
    raise SystemExit(main())

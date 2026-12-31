#!/usr/bin/env python3
"""Quick-cut & grade preview tool for FoodVideoStudio.

Designed for daily family cooking videos that only need:
  concat in order + HDR->SDR BT.709 + color grade preset + loudness norm -> export.

Safety & isolation rules:
- Strictly reads input/original/ (never modifies or deletes original clips).
- Writes outputs to output/quick_cut.mp4 (or output/grade_preview.jpg) so it
  never overwrites or pretends to be a full 9-stage QC-verified deliverable
  (output/final.mp4 / output/final_4k.mp4).
- Reuses fvs_common / stage_render color helpers so TD-01 HDR fix applies here too.
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from fvs_common import (  # noqa: E402
    detect_audio_mode,
    ensure_project_dirs,
    export_mode,
    export_profile,
    extract_rotation,
    grade_preset_name,
    grade_preset_params,
    load_config,
    probe_media,
    read_project_settings,
    resolve_project,
    run_cmd,
    safe_float,
    scaled_bitrates,
    usable_input_videos,
    validated_tool,
)
from fvs_safety import material_sort_key  # noqa: E402
from stage_render import (  # noqa: E402
    _build_encoder_opts,
    _color_prefix,
    _is_hdr,
    _render_segment,
    _resolve_encoder,
    _select_streams,
    _video_chain,
)


def _source_max_size(sources: list[Path], cfg: dict[str, Any], log_file: Path) -> tuple[int, int, bool]:
    max_short = 0
    max_long = 0
    has_hdr = False
    for src in sources:
        probe, err = probe_media(src, log_file=log_file, config=cfg)
        if err or not probe:
            continue
        v_stream, _ = _select_streams(probe.get("streams") or [])
        w = int(v_stream.get("width") or 0)
        h = int(v_stream.get("height") or 0)
        rot = extract_rotation(v_stream)
        if rot in (90, 270):
            w, h = h, w
        if w > 0 and h > 0:
            max_short = max(max_short, min(w, h))
            max_long = max(max_long, max(w, h))
        if _is_hdr(v_stream):
            has_hdr = True
    return max_short, max_long, has_hdr


def build_grade_preview(
    project: Path,
    preset: str | None = None,
    config_path: Path | None = None,
    out_path: Path | None = None,
    timestamp_sec: float = 1.0,
) -> Path:
    """Generate a side-by-side JPEG comparing original vs color-graded frame."""
    cfg = load_config(config_path)
    dirs = ensure_project_dirs(project)
    log_file = dirs["logs"] / "quick_cut.log"
    ffmpeg, err = validated_tool("ffmpeg", cfg, log_file)
    if not ffmpeg:
        raise RuntimeError(err or "ffmpeg not found")

    sources = sorted(usable_input_videos(project), key=lambda p: material_sort_key(p.name))
    if not sources:
        raise RuntimeError("input/original/ has no usable video files")

    settings = read_project_settings(project)
    preset_name = (preset or grade_preset_name(settings) or "food").strip().lower()
    if preset_name == "off":
        preset_name = "food"
    grade = grade_preset_params(preset_name)

    src = sources[0]
    probe, perr = probe_media(src, log_file=log_file, config=cfg)
    if perr or not probe:
        raise RuntimeError(f"cannot probe {src.name}: {perr}")
    v_stream, _ = _select_streams(probe.get("streams") or [])
    dur = safe_float((probe.get("format") or {}).get("duration")) or 2.0
    ts = max(0.0, min(timestamp_sec, max(0.0, dur - 0.1)))
    rot = extract_rotation(v_stream)

    pw, ph = 540, 960
    prefix = _color_prefix(v_stream, rot)
    orig_chain = _video_chain(
        "cover", pw, ph, 30, 1.0, {}, 0.0, 0.0, 1.0,
        color_prefix=prefix, stream=v_stream,
    )
    graded_chain = _video_chain(
        "cover", pw, ph, 30, 1.0, grade, 0.0, 0.0, 1.0,
        color_prefix=prefix, stream=v_stream,
    )
    dest = out_path or (dirs["output"] / "grade_preview.jpg")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = dest.with_name(f".{dest.name}.tmp.{os.getpid()}.jpg")

    fc = (
        f"[0:v:0]split=2[a][b];"
        f"[a]{orig_chain}[left];"
        f"[b]{graded_chain}[right];"
        f"[left][right]hstack=inputs=2[out]"
    )
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-noautorotate", "-ss", f"{ts:.3f}", "-i", str(src),
        "-filter_complex", fc, "-map", "[out]",
        "-frames:v", "1", "-q:v", "2", str(tmp_out),
    ]
    res = run_cmd(cmd, log_file=log_file, timeout=60)
    if res.returncode != 0 or not tmp_out.is_file() or tmp_out.stat().st_size == 0:
        tmp_out.unlink(missing_ok=True)
        raise RuntimeError(f"grade preview failed: {(res.stderr or res.stdout).strip()}")
    tmp_out.replace(dest)
    return dest


def run_quick_cut(
    project: Path,
    preset: str | None = None,
    mode: str | None = None,
    audio_mode_override: str | None = None,
    config_path: Path | None = None,
) -> int:
    """Concatenate all usable clips in filename order with a single encode pass per clip
    and stream-copy concat (no extra whole-video re-encode, no AI wait)."""
    cfg = load_config(config_path)
    video_cfg = cfg.get("video", {})
    audio_cfg = cfg.get("audio", {})
    dirs = ensure_project_dirs(project)
    log_file = dirs["logs"] / "quick_cut.log"

    ffmpeg, err = validated_tool("ffmpeg", cfg, log_file)
    if not ffmpeg:
        print(f"[QUICK-CUT] FAILED: {err or 'ffmpeg not found'}")
        return 1
    ffprobe, _ = validated_tool("ffprobe", cfg, log_file)

    sources = sorted(usable_input_videos(project), key=lambda p: material_sort_key(p.name))
    if not sources:
        print("[QUICK-CUT] FAILED: input/original/ has no usable video files")
        return 1

    settings = read_project_settings(project)
    preset_name = (preset or grade_preset_name(settings) or "off").strip().lower()
    grade = grade_preset_params(preset_name)
    max_short, max_long, has_hdr = _source_max_size(sources, cfg, log_file)
    has_true_4k = max_short >= 2000 or max_long >= 3600

    req_mode = (mode or export_mode(settings) or "auto").strip().lower()
    if req_mode in ("auto", "dual"):
        target_profile = "master" if has_true_4k else "platform"
    elif req_mode == "4k":
        target_profile = "master"
    else:
        target_profile = "platform"
    prof = export_profile(cfg, target_profile)
    width, height = int(prof["width"]), int(prof["height"])
    fps = int(video_cfg.get("fps", 30))
    crf = int(video_cfg.get("crf", 18))
    hw_quality = int(video_cfg.get("hw_quality", 18))
    enc_preset = str(video_cfg.get("preset", "medium"))
    pix_fmt = str(video_cfg.get("pixel_format", "yuv420p"))
    default_fit = str(video_cfg.get("default_fit", "cover"))
    audio_bitrate = str(audio_cfg.get("bitrate", "192k"))

    if audio_mode_override in ("muted", "retain"):
        muted = audio_mode_override == "muted"
    else:
        muted, _ = detect_audio_mode(project, cfg, None)

    encoder = _resolve_encoder(project, config_path=config_path)
    out_name = "quick_cut_4k.mp4" if target_profile == "master" else "quick_cut.mp4"
    out_path = dirs["output"] / out_name
    tmp_out = dirs["output"] / f".{out_name}.tmp.{os.getpid()}.mp4"

    print(
        f"[QUICK-CUT] clips={len(sources)}, canvas={width}x{height} "
        f"(true_4k={has_true_4k}, hdr={has_hdr}), grade={preset_name}, "
        f"muted={muted}, encoder={encoder}"
    )

    with tempfile.TemporaryDirectory(prefix="fvs_quick_") as td:
        tmp_dir = Path(td)
        seg_paths: list[Path] = []
        for idx, src in enumerate(sources, start=1):
            probe, perr = probe_media(src, log_file=log_file, config=cfg)
            if perr or not probe:
                print(f"[QUICK-CUT] FAILED probing {src.name}: {perr}")
                return 1
            v_stream, a_stream = _select_streams(probe.get("streams") or [])
            dur = safe_float((probe.get("format") or {}).get("duration"))
            if not dur or dur <= 0:
                print(f"[QUICK-CUT] FAILED invalid duration for {src.name}")
                return 1
            rot = extract_rotation(v_stream)
            seg_out = tmp_dir / f"seg_{idx:03d}.mp4"
            ok, _, serr = _render_segment(
                ffmpeg=ffmpeg, src=src, out_path=seg_out, start=0.0, end=dur,
                speed=1.0, fit=default_fit, width=width, height=height, fps=fps,
                color_grade=grade, fade_in=0.0, fade_out=0.0,
                encoder=encoder, preset=enc_preset, crf=crf, hw_quality=hw_quality,
                pix_fmt=pix_fmt, muted=muted, has_audio=(a_stream is not None),
                audio_bitrate=audio_bitrate, log_file=log_file,
                stream=v_stream, rotation=rot,
                loudnorm_cfg=(audio_cfg.get("loudnorm") or {}),
                video_index=v_stream.get("index") if isinstance(v_stream.get("index"), int) else None,
                audio_index=(a_stream.get("index") if a_stream and isinstance(a_stream.get("index"), int) else None),
                ffprobe=ffprobe, cfg=cfg,
            )
            if not ok:
                print(f"[QUICK-CUT] FAILED segment {idx} ({src.name}): {serr}")
                return 1
            seg_paths.append(seg_out)

        list_file = tmp_dir / "concat.txt"
        with list_file.open("w", encoding="utf-8") as f:
            for p in seg_paths:
                escaped = p.resolve().as_posix().replace("'", r"'\''")
                f.write(f"file '{escaped}'\n")
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", str(list_file),
            "-map", "0:v:0", *([] if muted else ["-map", "0:a:0"]),
            "-c", "copy", "-map_metadata", "-1", "-map_chapters", "-1",
            "-movflags", "+faststart", str(tmp_out),
        ]
        res = run_cmd(cmd, log_file=log_file, timeout=900)
        if res.returncode != 0 or not tmp_out.is_file() or tmp_out.stat().st_size == 0:
            tmp_out.unlink(missing_ok=True)
            print(f"[QUICK-CUT] FAILED concat: {(res.stderr or res.stdout).strip()}")
            return 1
        tmp_out.replace(out_path)

    print(f"[QUICK-CUT] PASSED -> {out_path} ({out_path.stat().st_size} bytes)")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="FoodVideoStudio Quick-Cut & Grade Preview")
    parser.add_argument("--project", required=True, help="Path to dish project directory")
    parser.add_argument("--preset", choices=["off", "food", "light"], default=None)
    parser.add_argument("--mode", choices=["auto", "1080", "4k", "dual"], default=None)
    parser.add_argument("--audio", choices=["retain", "muted"], default=None)
    parser.add_argument("--preview-only", action="store_true", help="Only generate grade_preview.jpg")
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args()

    project = resolve_project(args.project)
    if args.preview_only:
        out = build_grade_preview(project, preset=args.preset, config_path=args.config)
        print(f"[PREVIEW] PASSED -> {out}")
        return 0
    return run_quick_cut(
        project, preset=args.preset, mode=args.mode,
        audio_mode_override=args.audio, config_path=args.config,
    )


if __name__ == "__main__":
    raise SystemExit(main())

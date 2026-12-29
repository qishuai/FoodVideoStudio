#!/usr/bin/env python3
"""Stage 7 (RENDER): Render work/rendered_candidate.mp4 from edit_plan.json."""
from __future__ import annotations

import argparse
import platform
import shutil
import tempfile
from pathlib import Path
from typing import Any

from fvs_common import (
    detect_task_muted,
    ensure_project_dirs,
    escape_ffmpeg_filter_path,
    find_tool,
    load_config,
    parse_srt,
    probe_media,
    read_json,
    resolve_project,
    run_cmd,
    safe_float,
    srt_items_to_ass,
    update_state,
    utc_now_iso,
    write_json,
)


def _locate_edit_plan(project: Path) -> Path | None:
    for rel in ("output/edit_plan.json", "work/edit_plan.draft.json"):
        p = project / rel
        if p.exists():
            return p
    return None


def _resolve_encoder(project: Path, ffmpeg: str, config_path: Path | None = None) -> str:
    env = read_json(project / "work" / "environment.json")
    current_host = platform.node()
    # Automatically re-run ENV when missing or when moved to a different computer
    if (
        not isinstance(env, dict)
        or not env.get("preferred_h264_encoder")
        or env.get("hostname") != current_host
    ):
        from stage_env import run_env

        print(f"[RENDER] Re-running ENV for current host ({current_host})...")
        run_env(project, config_path=config_path)
        env = read_json(project / "work" / "environment.json")

    if isinstance(env, dict) and env.get("preferred_h264_encoder"):
        return str(env["preferred_h264_encoder"])
    return "libx264"


def _build_fit_filter(width: int, height: int, fit: str) -> str:
    if fit == "blur-pad":
        return (
            f"split=2[bg][fg];"
            f"[bg]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},boxblur=20:5[bgb];"
            f"[fg]scale={width}:{height}:force_original_aspect_ratio=decrease[fgs];"
            f"[bgb][fgs]overlay=(W-w)/2:(H-h)/2,setsar=1"
        )
    # Default: cover (center crop to exact 9:16)
    return (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},setsar=1"
    )


def _build_encoder_opts(
    encoder: str,
    pix_fmt: str,
    preset: str,
    crf: int,
    hw_quality: int,
) -> list[str]:
    opts = ["-c:v", encoder, "-pix_fmt", pix_fmt]
    if encoder == "libx264":
        opts.extend(["-preset", preset, "-crf", str(crf)])
    elif encoder == "h264_nvenc":
        opts.extend(["-rc", "vbr", "-cq", str(hw_quality), "-b:v", "0", "-preset", "p4"])
    elif encoder == "h264_qsv":
        opts.extend(["-global_quality", str(hw_quality), "-preset", "medium"])
    elif encoder == "h264_amf":
        opts.extend(["-rc", "cqp", "-qp_i", str(hw_quality), "-qp_p", str(hw_quality), "-quality", "balanced"])
    return opts


def _render_segment(
    ffmpeg: str,
    src: Path,
    out_path: Path,
    start: float,
    end: float,
    speed: float,
    fit: str,
    width: int,
    height: int,
    fps: int,
    color_grade: dict[str, Any],
    fade_in: float,
    fade_out: float,
    encoder: str,
    preset: str,
    crf: int,
    hw_quality: int,
    pix_fmt: str,
    log_file: Path,
) -> tuple[bool, float, str | None]:
    raw_dur = end - start
    if raw_dur <= 0:
        return False, 0.0, f"Invalid clip range: {start} -> {end}"
    speed = max(0.25, min(4.0, speed))
    out_dur = raw_dur / speed

    filters: list[str] = []
    if fit == "blur-pad":
        chain = _build_fit_filter(width, height, fit)
        # Apply speed/grade/fps/fade on the composed stream
        post = []
        if abs(speed - 1.0) > 1e-3:
            post.append(f"setpts={1.0/speed:.6f}*PTS")
        post.append(f"fps={fps}")
        b = safe_float(color_grade.get("brightness"), 0.0) or 0.0
        c = safe_float(color_grade.get("contrast"), 1.0) or 1.0
        s = safe_float(color_grade.get("saturation"), 1.0) or 1.0
        if abs(b) > 1e-4 or abs(c - 1.0) > 1e-4 or abs(s - 1.0) > 1e-4:
            post.append(f"eq=brightness={b:.3f}:contrast={c:.3f}:saturation={s:.3f}")
        if fade_in > 0:
            post.append(f"fade=t=in:st=0:d={fade_in:.3f}")
        if fade_out > 0 and out_dur > fade_out:
            post.append(f"fade=t=out:st={out_dur - fade_out:.3f}:d={fade_out:.3f}")
        vf_complex = f"[0:v]{chain},{','.join(post)}[vout]"
        filter_args = ["-filter_complex", vf_complex, "-map", "[vout]"]
    else:
        if abs(speed - 1.0) > 1e-3:
            filters.append(f"setpts={1.0/speed:.6f}*PTS")
        filters.append(_build_fit_filter(width, height, fit))
        filters.append(f"fps={fps}")
        b = safe_float(color_grade.get("brightness"), 0.0) or 0.0
        c = safe_float(color_grade.get("contrast"), 1.0) or 1.0
        s = safe_float(color_grade.get("saturation"), 1.0) or 1.0
        if abs(b) > 1e-4 or abs(c - 1.0) > 1e-4 or abs(s - 1.0) > 1e-4:
            filters.append(f"eq=brightness={b:.3f}:contrast={c:.3f}:saturation={s:.3f}")
        if fade_in > 0:
            filters.append(f"fade=t=in:st=0:d={fade_in:.3f}")
        if fade_out > 0 and out_dur > fade_out:
            filters.append(f"fade=t=out:st={out_dur - fade_out:.3f}:d={fade_out:.3f}")
        filter_args = ["-vf", ",".join(filters)]

    enc_opts = _build_encoder_opts(encoder, pix_fmt, preset, crf, hw_quality)

    cmd = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{start:.3f}",
        "-t",
        f"{raw_dur:.3f}",
        "-i",
        str(src),
        *filter_args,
        *enc_opts,
        "-an",
        "-movflags",
        "+faststart",
        str(out_path),
    ]
    res = run_cmd(cmd, log_file=log_file)
    if res.returncode != 0 or not out_path.exists() or out_path.stat().st_size == 0:
        return False, 0.0, (res.stderr or res.stdout or f"exit {res.returncode}").strip()
    return True, out_dur, None


def _concat_segments(
    ffmpeg: str,
    seg_paths: list[Path],
    seg_durations: list[float],
    transitions: list[dict[str, Any]],
    out_path: Path,
    encoder: str,
    preset: str,
    crf: int,
    hw_quality: int,
    pix_fmt: str,
    log_file: Path,
) -> tuple[bool, str | None]:
    has_xfade = any(
        str(t.get("type", "cut")).lower() == "xfade" and (safe_float(t.get("duration"), 0.0) or 0.0) > 0
        for t in transitions[:-1]
    )
    if len(seg_paths) == 1:
        shutil.copy2(seg_paths[0], out_path)
        return True, None

    if not has_xfade:
        list_file = out_path.with_suffix(".concat.txt")
        with list_file.open("w", encoding="utf-8") as f:
            for p in seg_paths:
                escaped = p.resolve().as_posix().replace("'", r"'\''")
                f.write(f"file '{escaped}'\n")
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
            "-c",
            "copy",
            "-an",
            "-movflags",
            "+faststart",
            str(out_path),
        ]
        res = run_cmd(cmd, log_file=log_file)
        list_file.unlink(missing_ok=True)
        if res.returncode != 0 or not out_path.exists():
            return False, (res.stderr or res.stdout or f"exit {res.returncode}").strip()
        return True, None

    # Build xfade filter graph
    inputs: list[str] = []
    for p in seg_paths:
        inputs.extend(["-i", str(p)])
    filter_parts: list[str] = []
    prev_label = "[0:v]"
    running_dur = seg_durations[0]
    for i in range(1, len(seg_paths)):
        tr = transitions[i - 1]
        tr_type = str(tr.get("type", "cut")).lower()
        tr_dur = safe_float(tr.get("duration"), 0.0) or 0.0
        if tr_type != "xfade" or tr_dur <= 0:
            tr_name = "fade"
            tr_dur = 0.01
        else:
            tr_name = str(tr.get("xfade_transition", "fade"))
        tr_dur = min(tr_dur, running_dur * 0.45, seg_durations[i] * 0.45)
        offset = max(0.0, running_dur - tr_dur)
        out_label = f"[vx{i}]"
        filter_parts.append(
            f"{prev_label}[{i}:v]xfade=transition={tr_name}:duration={tr_dur:.3f}:offset={offset:.3f}{out_label}"
        )
        running_dur = running_dur + seg_durations[i] - tr_dur
        prev_label = out_label

    enc_opts = _build_encoder_opts(encoder, pix_fmt, preset, crf, hw_quality)

    cmd = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        *inputs,
        "-filter_complex",
        ";".join(filter_parts),
        "-map",
        prev_label,
        *enc_opts,
        "-an",
        "-movflags",
        "+faststart",
        str(out_path),
    ]
    res = run_cmd(cmd, log_file=log_file)
    if res.returncode != 0 or not out_path.exists():
        return False, (res.stderr or res.stdout or f"exit {res.returncode}").strip()
    return True, None


def run_render(project: Path, config_path: Path | None = None) -> int:
    cfg = load_config(config_path)
    video_cfg = cfg.get("video", {})
    sub_cfg = cfg.get("subtitle", {})
    style_cfg = sub_cfg.get("style", {})

    dirs = ensure_project_dirs(project)
    log_file = dirs["logs"] / "stage_render.log"
    update_state(project, "RENDER", "RUNNING", "Rendering candidate video")

    ffmpeg = find_tool("ffmpeg")
    if not ffmpeg:
        update_state(project, "RENDER", "FAILED", "ffmpeg not found in PATH")
        print("[RENDER] FAILED: ffmpeg not found")
        return 1

    plan_path = _locate_edit_plan(project)
    if not plan_path:
        update_state(project, "RENDER", "BLOCKED", "Missing output/edit_plan.json or work/edit_plan.draft.json")
        print("[RENDER] BLOCKED: missing edit_plan.json")
        return 1

    plan = read_json(plan_path)
    clips = plan.get("clips") if isinstance(plan, dict) else None
    if not isinstance(clips, list) or not clips:
        update_state(project, "RENDER", "FAILED", "edit_plan.json contains no clips")
        print("[RENDER] FAILED: edit_plan.json contains no clips")
        return 1

    out_cfg = plan.get("output") or {}
    width = int(out_cfg.get("width", video_cfg.get("width", 1080)))
    height = int(out_cfg.get("height", video_cfg.get("height", 1920)))
    fps = int(out_cfg.get("fps", video_cfg.get("fps", 30)))
    crf = int(out_cfg.get("crf", video_cfg.get("crf", 20)))
    hw_quality = int(out_cfg.get("hw_quality", video_cfg.get("hw_quality", 21)))
    preset = str(out_cfg.get("preset", video_cfg.get("preset", "veryfast")))
    pix_fmt = str(video_cfg.get("pixel_format", "yuv420p"))
    default_fit = str(video_cfg.get("default_fit", "cover"))
    muted = bool(out_cfg.get("muted", detect_task_muted(project, cfg)))
    if detect_task_muted(project, cfg):
        muted = True  # stricter TASK rule wins

    global_grade = plan.get("color_grade") or {}
    encoder = _resolve_encoder(project, ffmpeg, config_path=config_path)
    candidate_path = dirs["work"] / "rendered_candidate.mp4"

    sub_plan = plan.get("subtitles") or {}
    burn_subtitles = bool(sub_plan.get("enabled", True) and sub_plan.get("burn_in", True))
    srt_rel = sub_plan.get("srt_path", "output/subtitles.srt")
    srt_path = (project / srt_rel).resolve()

    if burn_subtitles and not srt_path.exists():
        update_state(project, "RENDER", "FAILED", f"Subtitle file not found: {srt_path}")
        print(f"[RENDER] FAILED: subtitle file not found: {srt_path}")
        return 1

    with tempfile.TemporaryDirectory(prefix="fvs_render_") as td:
        tmp_dir = Path(td)
        seg_paths: list[Path] = []
        seg_durations: list[float] = []
        transitions: list[dict[str, Any]] = []

        for idx, clip in enumerate(clips, start=1):
            src_name = str(clip.get("source", "")).strip()
            src = (dirs["input"] / src_name).resolve()
            # Prevent path traversal / cross-project reads
            if dirs["input"].resolve() not in src.parents:
                update_state(project, "RENDER", "FAILED", f"Forbidden source path outside input/original/: {src_name}")
                print(f"[RENDER] FAILED: forbidden source path: {src_name}")
                return 1
            if not src.exists():
                update_state(project, "RENDER", "FAILED", f"Source clip not found: {src_name}")
                print(f"[RENDER] FAILED: source clip not found: {src_name}")
                return 1

            start = safe_float(clip.get("start"), 0.0) or 0.0
            end = safe_float(clip.get("end"))
            if end is None:
                probe, _ = probe_media(src, log_file=log_file)
                end = safe_float((probe or {}).get("format", {}).get("duration"))
            if end is None or end <= start:
                update_state(project, "RENDER", "FAILED", f"Invalid time range in clip {idx}: {start} -> {end}")
                print(f"[RENDER] FAILED: invalid time range in clip {idx}")
                return 1

            speed = safe_float(clip.get("speed"), 1.0) or 1.0
            fit = str(clip.get("fit", default_fit))
            clip_grade = dict(global_grade)
            if isinstance(clip.get("color_grade"), dict):
                clip_grade.update(clip["color_grade"])

            tr = clip.get("transition_after") or {"type": "cut", "duration": 0.0}
            fade_in = float(clip.get("fade_in", 0.0) or 0.0)
            fade_out = float(clip.get("fade_out", 0.0) or 0.0)
            if str(tr.get("type", "cut")).lower() == "fade":
                fade_out = max(fade_out, float(tr.get("duration", 0.25) or 0.25))

            seg_out = tmp_dir / f"seg_{idx:03d}.mp4"
            ok, out_dur, err = _render_segment(
                ffmpeg=ffmpeg,
                src=src,
                out_path=seg_out,
                start=start,
                end=end,
                speed=speed,
                fit=fit,
                width=width,
                height=height,
                fps=fps,
                color_grade=clip_grade,
                fade_in=fade_in,
                fade_out=fade_out,
                encoder=encoder,
                preset=preset,
                crf=crf,
                hw_quality=hw_quality,
                pix_fmt=pix_fmt,
                log_file=log_file,
            )
            if not ok:
                update_state(project, "RENDER", "FAILED", f"Segment {idx} failed: {err}")
                print(f"[RENDER] FAILED segment {idx}: {err}")
                return 1
            seg_paths.append(seg_out)
            seg_durations.append(out_dur)
            transitions.append(tr)

        joined_path = tmp_dir / "joined.mp4"
        ok, err = _concat_segments(
            ffmpeg=ffmpeg,
            seg_paths=seg_paths,
            seg_durations=seg_durations,
            transitions=transitions,
            out_path=joined_path,
            encoder=encoder,
            preset=preset,
            crf=crf,
            hw_quality=hw_quality,
            pix_fmt=pix_fmt,
            log_file=log_file,
        )
        if not ok:
            update_state(project, "RENDER", "FAILED", f"Concat failed: {err}")
            print(f"[RENDER] FAILED concat: {err}")
            return 1

        if burn_subtitles:
            srt_items = parse_srt(srt_path.read_text(encoding="utf-8"))
            if srt_items:
                ass_path = tmp_dir / "subtitles.ass"
                ass_text = srt_items_to_ass(srt_items, width=width, height=height, style_cfg=style_cfg)
                ass_path.write_text(ass_text, encoding="utf-8")
                escaped_ass = escape_ffmpeg_filter_path(ass_path)

                enc_opts = _build_encoder_opts(encoder, pix_fmt, preset, crf, hw_quality)

                cmd = [
                    ffmpeg,
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(joined_path),
                    "-vf",
                    f"ass='{escaped_ass}'",
                    *enc_opts,
                    "-an" if muted else "-c:a",
                    *([] if muted else ["copy"]),
                    "-movflags",
                    "+faststart",
                    str(candidate_path),
                ]
                res = run_cmd(cmd, log_file=log_file)
                if res.returncode != 0 or not candidate_path.exists() or candidate_path.stat().st_size == 0:
                    err_msg = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
                    update_state(project, "RENDER", "FAILED", f"Subtitle burn-in failed: {err_msg}")
                    print(f"[RENDER] FAILED subtitle burn-in: {err_msg}")
                    return 1
            else:
                shutil.copy2(joined_path, candidate_path)
        else:
            shutil.copy2(joined_path, candidate_path)

    meta = {
        "rendered_at": utc_now_iso(),
        "edit_plan": str(plan_path),
        "candidate": str(candidate_path),
        "size_bytes": candidate_path.stat().st_size,
        "encoder": encoder,
        "width": width,
        "height": height,
        "fps": fps,
        "muted": muted,
        "burn_subtitles": burn_subtitles,
        "clip_count": len(clips),
    }
    write_json(dirs["work"] / "render_meta.json", meta)
    update_state(project, "RENDER", "PASSED", f"candidate={candidate_path.name}, clips={len(clips)}")
    print(f"[RENDER] PASSED ({candidate_path}, size={candidate_path.stat().st_size} bytes)")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="FoodVideoStudio RENDER stage")
    parser.add_argument("--project", required=True, help="Path to dish project directory")
    parser.add_argument("--config", type=Path, default=None, help="Optional config JSON path")
    args = parser.parse_args()
    return run_render(resolve_project(args.project), config_path=args.config)


if __name__ == "__main__":
    raise SystemExit(main())

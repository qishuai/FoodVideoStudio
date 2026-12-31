#!/usr/bin/env python3
"""Stage 7 (RENDER): Render work/rendered_candidate.mp4 from edit_plan.json.

Audio modes:
- muted:  no audio stream at all in the candidate (TASK requirement).
- retain: original audio is carried through every segment (atempo for speed,
  silence generated for clips without an audio stream), acrossfade on xfade
  transitions, AAC 48kHz in the candidate.

Segments and xfade joins are encoded near-lossless (intermediate quality);
only the subtitle burn-in pass uses final quality, so the picture is not
degraded by repeated final-quality encodes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import tempfile
from pathlib import Path
from typing import Any

from fvs_common import (
    SUBTITLE_FONT_SIZES,
    _VALID_XFADE_TRANSITIONS,
    config_sha256,
    copy_file_sha256,
    detect_audio_mode,
    effective_transition_durations,
    ensure_project_dirs,
    escape_ffmpeg_filter_path,
    extract_rotation,
    export_canvas,
    export_mode,
    grade_preset_name,
    grade_preset_params,
    input_fingerprint,
    load_config,
    locate_edit_plan,
    parse_srt,
    probe_media,
    read_json,
    read_project_settings,
    resolve_project,
    resolve_srt_path,
    run_cmd,
    safe_float,
    safe_int,
    scaled_bitrates,
    sha256_file,
    srt_items_to_ass,
    update_state,
    utc_now_iso,
    validated_tool,
    validate_edit_plan,
    validate_project_settings,
    write_json,
)
from fvs_safety import compute_config_fingerprint

RENDER_TIMEOUT_SEC = 900
_KNOWN_ENCODERS = {"libx264", "h264_nvenc", "h264_qsv", "h264_amf", "libopenh264"}
_XFADE_TRANSITIONS = _VALID_XFADE_TRANSITIONS


def _validated_tool(name: str, cfg: dict[str, Any], log_file: Path) -> tuple[str | None, str | None]:
    """Thin wrapper over fvs_common.validated_tool (single source of truth)."""
    return validated_tool(name, cfg, log_file)


def _probe_with_config(path: Path, cfg: dict[str, Any], log_file: Path):
    """Thin wrapper over fvs_common.probe_media honoring config.tools.ffprobe."""
    return probe_media(path, log_file=log_file, config=cfg)


def _select_streams(streams: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Main video = largest non-attached_pic stream; main audio = default
    disposition first, then most channels. Returns (video, audio|None)."""
    videos = [s for s in streams if s.get("codec_type") == "video"
              and not (s.get("disposition") or {}).get("attached_pic")]
    video = max(videos, key=lambda s: (safe_int(s.get("width")) or 0)
                * (safe_int(s.get("height")) or 0)) if videos else {}
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    audio = None
    if audios:
        audio = max(audios, key=lambda s: (bool((s.get("disposition") or {}).get("default")),
                                           s.get("channels") or 0))
    return video, audio


def _extract_rotation(stream: dict[str, Any]) -> int:
    """Thin wrapper over fvs_common.extract_rotation (single source of truth)."""
    return extract_rotation(stream)



def _resolve_encoder(project: Path, config_path: Path | None = None) -> str:
    env = read_json(project / "work" / "environment.json")
    current_host = platform.node()
    ffmpeg_path = ""
    if isinstance(env, dict):
        ffmpeg_path = str((env.get("tools") or {}).get("ffmpeg", {}).get("path") or "")
    # Re-run ENV when missing, moved to a different computer, or the recorded
    # ffmpeg no longer exists (e.g. WinGet upgraded it to a new folder).
    if (
        not isinstance(env, dict)
        or not env.get("preferred_h264_encoder")
        or env.get("hostname") != current_host
        or (ffmpeg_path and not Path(ffmpeg_path).exists())
    ):
        from stage_env import run_env

        print(f"[RENDER] Re-running ENV for current host ({current_host})...")
        if run_env(project, config_path=config_path) != 0:
            raise RuntimeError("ENV check failed while resolving encoder; see work/environment.json")
        env = read_json(project / "work" / "environment.json")
    if isinstance(env, dict) and env.get("preferred_h264_encoder"):
        return str(env["preferred_h264_encoder"])
    return "libx264"


def _build_fit_filter(width: int, height: int, fit: str,
                      stream: dict[str, Any] | None = None,
                      already_bt709: bool = False) -> str:
    stream = stream or {}
    if already_bt709:
        in_matrix = "bt709"
        in_range = "tv"
    else:
        matrix_map = {"bt709": "bt709", "smpte170m": "bt601", "bt470bg": "bt601",
                      "fcc": "fcc", "smpte240m": "smpte240m",
                      "bt2020nc": "bt2020", "bt2020c": "bt2020"}
        in_matrix = matrix_map.get(str(stream.get("color_space") or ""), "bt709")
        in_range = "pc" if str(stream.get("color_range") or "") == "pc" else "tv"
    scale_opts = (f"flags=lanczos:in_color_matrix={in_matrix}:in_range={in_range}"
                  ":out_color_matrix=bt709:out_range=tv")
    if fit == "blur-pad":
        return (
            f"split=2[bg][fg];"
            f"[bg]scale={width}:{height}:force_original_aspect_ratio=increase:{scale_opts},"
            f"crop={width}:{height},boxblur=20:5[bgb];"
            f"[fg]scale={width}:{height}:force_original_aspect_ratio=decrease:{scale_opts}[fgs];"
            f"[bgb][fgs]overlay=(W-w)/2:(H-h)/2,setsar=1"
        )
    # Default: cover (center crop to exact 9:16)
    return (
        f"scale={width}:{height}:force_original_aspect_ratio=increase:{scale_opts},"
        f"crop={width}:{height},setsar=1"
    )


def _build_encoder_opts(
    encoder: str,
    pix_fmt: str,
    preset: str,
    crf: int,
    hw_quality: int,
    maxrate_mbps: float = 20.0,
    minrate_mbps: float = 0.0,
) -> list[str]:
    """Encoder options with VBV cap; final pass also gets a minrate floor so
    static scenes still meet the QC bitrate floor instead of looping."""
    if encoder not in _KNOWN_ENCODERS:
        raise ValueError(f"unknown encoder {encoder!r}; refusing to encode without quality parameters")
    maxrate = f"{maxrate_mbps:g}M"
    bufsize = f"{maxrate_mbps * 2:g}M"
    minrate = f"{min(minrate_mbps, maxrate_mbps):g}M" if minrate_mbps > 0 else None
    opts = ["-c:v", encoder, "-pix_fmt", pix_fmt,
            "-color_primaries", "bt709", "-color_trc", "bt709",
            "-colorspace", "bt709", "-color_range", "tv"]
    if encoder == "libx264":
        opts.extend(["-preset", preset, "-crf", str(crf), "-maxrate", maxrate, "-bufsize", bufsize])
        if minrate:
            opts.extend(["-minrate", minrate])
    elif encoder == "h264_nvenc":
        opts.extend(["-rc", "vbr", "-cq", str(hw_quality), "-b:v", "0",
                     "-maxrate", maxrate, "-bufsize", bufsize, "-preset", "p5"])
        if minrate:
            opts.extend(["-minrate", minrate])
    elif encoder == "h264_qsv":
        opts.extend(["-global_quality", str(hw_quality), "-maxrate", maxrate,
                     "-bufsize", bufsize, "-preset", "medium"])
        if minrate:
            opts.extend(["-minrate", minrate])
    elif encoder == "h264_amf":
        opts.extend(["-rc", "cqp", "-qp_i", str(hw_quality), "-qp_p", str(hw_quality),
                     "-quality", "balanced", "-maxrate", maxrate, "-bufsize", bufsize])
        if minrate:
            opts.extend(["-minrate", minrate])
    elif encoder == "libopenh264":
        opts.extend(["-b:v", maxrate])
    return opts


def _atempo_chain(speed: float) -> str:
    """atempo only accepts 0.5..100 per instance in modern ffmpeg; chain to be safe."""
    factors: list[float] = []
    remaining = speed
    while remaining > 2.0:
        factors.append(2.0)
        remaining /= 2.0
    while remaining < 0.5:
        factors.append(0.5)
        remaining /= 0.5
    factors.append(remaining)
    return ",".join(f"atempo={f:.6f}" for f in factors)


def _is_hdr(stream: dict[str, Any]) -> bool:
    """HDR is defined by transfer function (PQ/HLG) only. 10-bit or BT.2020
    primaries alone can be SDR and must not be tone-mapped (goes dark)."""
    return str(stream.get("color_transfer") or "") in {"smpte2084", "arib-std-b67"}


def _color_prefix(stream: dict[str, Any], rotation: int) -> str:
    """Filter prefix normalizing rotation + color to SDR BT.709 limited range.

    HDR (BT.2020/PQ/HLG, e.g. Xiaomi 4K HDR) is tone-mapped with zscale;
    SDR passes through with explicit matrix/range conversion in the scaler.
    """
    parts: list[str] = []
    if rotation == 90:
        parts.append("transpose=1")
    elif rotation == 270:
        parts.append("transpose=2")
    elif rotation == 180:
        parts.append("hflip,vflip")
    if _is_hdr(stream):
        transfer = str(stream.get("color_transfer") or "smpte2084")
        primaries = str(stream.get("color_primaries") or "bt2020")
        matrix = str(stream.get("color_space") or "bt2020nc")
        if matrix not in {"bt2020nc", "bt2020c", "bt709"}:
            matrix = "bt2020nc"
        in_range = "pc" if str(stream.get("color_range") or "") == "pc" else "tv"
        parts.append(
            f"zscale=pin={primaries}:tin={transfer}:min={matrix}:rin={in_range}"
            ":t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
            "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p"
        )
    return (",".join(parts) + ",") if parts else ""


def _audio_chain(speed: float, out_dur: float, loudnorm_cfg: dict[str, Any]) -> str:
    parts = [f"aresample=48000", _atempo_chain(speed)]
    if loudnorm_cfg.get("enabled", True):
        integrated = float(loudnorm_cfg.get("integrated_lufs", -16))
        true_peak = float(loudnorm_cfg.get("true_peak_db", -1.5))
        lra = float(loudnorm_cfg.get("lra", 11))
        parts.append(f"loudnorm=I={integrated:g}:TP={true_peak:g}:LRA={lra:g}")
        parts.append("aresample=48000")  # loudnorm upsamples to 192k internally
    parts.append("apad")  # pad short audio so every segment is exactly out_dur
    parts.append(f"atrim=0:{out_dur:.3f}")
    parts.append("asetpts=PTS-STARTPTS")
    return ",".join(parts)


def _grade_is_neutral(grade: Any) -> bool:
    """True when a color_grade dict carries no actual adjustment (missing
    keys count as their neutral defaults)."""
    if not isinstance(grade, dict):
        return True
    b = safe_float(grade.get("brightness"), 0.0) or 0.0
    c = safe_float(grade.get("contrast"), 1.0)
    s = safe_float(grade.get("saturation"), 1.0)
    sharpen = safe_float(grade.get("sharpen"), 0.0) or 0.0
    return (abs(b) <= 1e-4
            and abs((1.0 if c is None else c) - 1.0) <= 1e-4
            and abs((1.0 if s is None else s) - 1.0) <= 1e-4
            and grade.get("warm") is not True
            and abs(sharpen) <= 1e-4)


def _video_chain(fit: str, width: int, height: int, fps: int, speed: float,
                 color_grade: dict[str, Any], fade_in: float, fade_out: float,
                 out_dur: float, color_prefix: str = "",
                 stream: dict[str, Any] | None = None) -> str:
    """Filter chain (without input/output labels) for one segment's video."""
    parts: list[str] = []
    if color_prefix:
        parts.append(color_prefix.rstrip(","))
    if fit != "blur-pad" and abs(speed - 1.0) > 1e-3:
        parts.append(f"setpts={1.0 / speed:.6f}*PTS")
    parts.append(_build_fit_filter(
        width, height, fit, stream,
        already_bt709=_is_hdr(stream or {}),
    ))
    if fit == "blur-pad" and abs(speed - 1.0) > 1e-3:
        parts.append(f"setpts={1.0 / speed:.6f}*PTS")
    parts.append(f"fps={fps}")
    b = safe_float(color_grade.get("brightness"), 0.0) or 0.0
    c = safe_float(color_grade.get("contrast"), 1.0)
    c = 1.0 if c is None else c
    s = safe_float(color_grade.get("saturation"), 1.0)
    s = 1.0 if s is None else s
    if abs(b) > 1e-4 or abs(c - 1.0) > 1e-4 or abs(s - 1.0) > 1e-4:
        parts.append(f"eq=brightness={b:.3f}:contrast={c:.3f}:saturation={s:.3f}")
    if color_grade.get("warm") is True:
        # Gentle warm shift: lift red, pull blue, strongest in shadows.
        parts.append("colorbalance=rs=0.08:gs=0.02:bs=-0.08"
                     ":rm=0.04:gm=0.01:bm=-0.04:rh=0.02:gh=0.00:bh=-0.02")
    sharpen = safe_float(color_grade.get("sharpen"), 0.0) or 0.0
    if sharpen > 1e-4:
        amount = min(sharpen, 1.5)  # unsharp luma amount range is [-1.5, 1.5]
        parts.append(f"unsharp=5:5:{amount:.3f}:5:5:0.000")
    if fade_in > 0:
        parts.append(f"fade=t=in:st=0:d={fade_in:.3f}")
    if fade_out > 0 and out_dur > fade_out:
        parts.append(f"fade=t=out:st={out_dur - fade_out:.3f}:d={fade_out:.3f}")
    # Tag frames as SDR BT.709 limited range (encoder options alone do not
    # reliably write primaries/transfer, e.g. libx264 drops them).
    parts.append("setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv")
    return ",".join(parts)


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
    muted: bool,
    has_audio: bool,
    audio_bitrate: str,
    log_file: Path,
    stream: dict[str, Any] | None = None,
    rotation: int = 0,
    loudnorm_cfg: dict[str, Any] | None = None,
    video_index: int | None = None,
    audio_index: int | None = None,
    ffprobe: str | None = None,
    cfg: dict[str, Any] | None = None,
) -> tuple[bool, float, str | None]:
    raw_dur = end - start
    if raw_dur <= 0:
        return False, 0.0, f"Invalid clip range: {start} -> {end}"
    speed = max(0.25, min(4.0, speed))
    out_dur = raw_dur / speed
    chain = _video_chain(fit, width, height, fps, speed, color_grade, fade_in, fade_out, out_dur,
                         color_prefix=_color_prefix(stream or {}, rotation), stream=stream)
    v_label = f"0:{video_index}" if isinstance(video_index, int) else "0:v:0"
    a_label = f"0:{audio_index}" if isinstance(audio_index, int) else "0:a:0"
    seg_maxrate, _ = scaled_bitrates(cfg or {}, width, height)
    enc_opts = _build_encoder_opts(encoder, pix_fmt, preset, crf, hw_quality,
                                   maxrate_mbps=seg_maxrate * 2)

    inputs = ["-noautorotate", "-ss", f"{start:.3f}", "-t", f"{raw_dur:.3f}", "-i", str(src)]
    if muted:
        filter_args = ["-filter_complex", f"[{v_label}]{chain}[vout]", "-map", "[vout]"]
        audio_args = ["-an"]
    else:
        if has_audio:
            audio_chain = f"[{a_label}]{_audio_chain(speed, out_dur, loudnorm_cfg or {})}[aout]"
        else:
            # Clip has no audio stream: generate silence so every segment has
            # identical audio parameters for concat/acrossfade.
            inputs += ["-f", "lavfi", "-t", f"{out_dur:.3f}",
                       "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
            audio_chain = f"[1:a]apad,atrim=0:{out_dur:.3f},asetpts=PTS-STARTPTS[aout]"
        filter_args = [
            "-filter_complex", f"[{v_label}]{chain}[vout];{audio_chain}",
            "-map", "[vout]", "-map", "[aout]",
        ]
        audio_args = ["-c:a", "aac", "-b:a", audio_bitrate, "-ar", "48000", "-ac", "2"]

    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        *inputs, *filter_args, *enc_opts, *audio_args,
        "-map_metadata", "-1", "-map_chapters", "-1",
        "-movflags", "+faststart", str(out_path),
    ]
    res = run_cmd(cmd, log_file=log_file, timeout=RENDER_TIMEOUT_SEC)
    if res.returncode != 0 or not out_path.exists() or out_path.stat().st_size == 0:
        return False, 0.0, (res.stderr or res.stdout or f"exit {res.returncode}").strip()
    # Probe the actual segment duration (frame quantization / AAC priming
    # make theory drift); xfade offsets and subtitle timing depend on it.
    actual_dur = out_dur
    if ffprobe:
        probe_res = run_cmd(
            [ffprobe, "-v", "error", "-print_format", "json",
             "-show_format", "-show_streams", str(out_path)],
            log_file=log_file, timeout=60)
        if probe_res.returncode == 0:
            try:
                data = json.loads(probe_res.stdout)
                v_dur = next((safe_float(st.get("duration")) for st in data.get("streams") or []
                              if st.get("codec_type") == "video"), None)
                actual_dur = v_dur or safe_float((data.get("format") or {}).get("duration")) or out_dur
            except (json.JSONDecodeError, StopIteration):
                pass
    return True, float(actual_dur), None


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
    muted: bool,
    audio_bitrate: str,
    fps: int,
    log_file: Path,
    width: int = 1080,
    height: int = 1920,
    cfg: dict[str, Any] | None = None,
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
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", str(list_file),
            "-map", "0:v:0", *([] if muted else ["-map", "0:a:0"]),
            "-c", "copy", "-map_metadata", "-1", "-map_chapters", "-1",
            "-movflags", "+faststart", str(out_path),
        ]
        res = run_cmd(cmd, log_file=log_file, timeout=RENDER_TIMEOUT_SEC)
        list_file.unlink(missing_ok=True)
        if res.returncode != 0 or not out_path.exists():
            return False, (res.stderr or res.stdout or f"exit {res.returncode}").strip()
        return True, None

    # xfade video chain + acrossfade audio chain (same overlap durations)
    inputs: list[str] = []
    for p in seg_paths:
        inputs.extend(["-i", str(p)])
    eff_durations = effective_transition_durations(transitions, seg_durations, fps)
    filter_parts: list[str] = []
    prev_v = "[0:v]"
    prev_a = "[0:a]"
    running_dur = seg_durations[0]
    for i in range(1, len(seg_paths)):
        tr = transitions[i - 1]
        tr_type = str(tr.get("type", "cut")).lower()
        tr_name = str(tr.get("xfade_transition", "fade")) if tr_type == "xfade" else "fade"
        if tr_name not in _XFADE_TRANSITIONS:
            return False, f"invalid xfade_transition {tr_name!r} (not in whitelist)"
        tr_dur = eff_durations[i - 1]
        offset = max(0.0, running_dur - tr_dur)
        out_v = f"[vx{i}]"
        filter_parts.append(
            f"{prev_v}[{i}:v]xfade=transition={tr_name}:duration={tr_dur:.3f}:offset={offset:.3f}{out_v}"
        )
        prev_v = out_v
        if not muted:
            out_a = f"[ax{i}]"
            filter_parts.append(f"{prev_a}[{i}:a]acrossfade=d={tr_dur:.3f}{out_a}")
            prev_a = out_a
        running_dur = running_dur + seg_durations[i] - tr_dur

    join_maxrate, _ = scaled_bitrates(cfg or {}, width, height)
    enc_opts = _build_encoder_opts(encoder, pix_fmt, preset, crf, hw_quality,
                                   maxrate_mbps=join_maxrate * 2)
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        *inputs,
        "-filter_complex", ";".join(filter_parts),
        "-map", prev_v,
        *([] if muted else ["-map", prev_a]),
        *enc_opts,
        *(["-an"] if muted else ["-c:a", "aac", "-b:a", audio_bitrate, "-ar", "48000", "-ac", "2"]),
        "-map_metadata", "-1", "-map_chapters", "-1",
        "-movflags", "+faststart", str(out_path),
    ]
    res = run_cmd(cmd, log_file=log_file, timeout=RENDER_TIMEOUT_SEC)
    if res.returncode != 0 or not out_path.exists():
        return False, (res.stderr or res.stdout or f"exit {res.returncode}").strip()
    return True, None


def run_render(project: Path, config_path: Path | None = None) -> int:
    cfg = load_config(config_path)
    video_cfg = cfg.get("video", {})
    audio_cfg = cfg.get("audio", {})
    sub_cfg = cfg.get("subtitle", {})
    style_cfg = sub_cfg.get("style", {})

    dirs = ensure_project_dirs(project)
    log_file = dirs["logs"] / "stage_render.log"
    update_state(project, "RENDER", "RUNNING", "Rendering candidate video")

    ffmpeg, tool_err = _validated_tool("ffmpeg", cfg, log_file)
    if not ffmpeg:
        update_state(project, "RENDER", "FAILED", tool_err or "ffmpeg not found")
        print(f"[RENDER] FAILED: {tool_err}; run scripts/doctor.py")
        return 1
    ffprobe, _ = _validated_tool("ffprobe", cfg, log_file)

    plan_path = locate_edit_plan(project)
    if not plan_path:
        update_state(project, "RENDER", "BLOCKED", "Missing output/edit_plan.json")
        print("[RENDER] BLOCKED: missing edit_plan.json")
        return 1

    plan = read_json(plan_path)
    plan_errors = validate_edit_plan(plan, project)
    if plan_errors:
        detail = "; ".join(plan_errors[:8])
        update_state(project, "RENDER", "FAILED", f"Invalid edit_plan.json: {detail}")
        print(f"[RENDER] FAILED: invalid edit_plan.json: {detail}")
        return 1
    clips = plan["clips"]

    settings_errors = validate_project_settings(project)
    if settings_errors:
        detail = "; ".join(settings_errors[:8])
        update_state(project, "RENDER", "FAILED", f"Invalid project.json: {detail}")
        print(f"[RENDER] FAILED: invalid project.json: {detail}")
        return 1
    settings = read_project_settings(project)
    mode = export_mode(settings)
    preset_name = grade_preset_name(settings)
    preset_params = grade_preset_params(preset_name)
    subtitle_setting = settings.get("subtitle_enabled", True)
    subtitle_size = str(settings.get("subtitle_size") or "").strip().lower()
    title_text = str(settings.get("title_text") or "").strip()

    out_cfg = plan.get("output") or {}
    width = int(out_cfg.get("width", video_cfg.get("width", 2160)))
    height = int(out_cfg.get("height", video_cfg.get("height", 3840)))
    # An explicit export_mode overrides the plan canvas (1080 -> platform,
    # 4k/dual -> master); absent export_mode keeps the plan canvas as-is.
    canvas = export_canvas(cfg, settings)
    if canvas is not None:
        width, height = canvas
    fps = int(out_cfg.get("fps", video_cfg.get("fps", 30)))
    crf = int(out_cfg.get("crf", video_cfg.get("crf", 18)))
    hw_quality = int(out_cfg.get("hw_quality", video_cfg.get("hw_quality", 18)))
    preset = str(out_cfg.get("preset", video_cfg.get("preset", "medium")))
    pix_fmt = str(video_cfg.get("pixel_format", "yuv420p"))
    default_fit = str(video_cfg.get("default_fit", "cover"))
    muted, muted_source = detect_audio_mode(project, cfg, plan)
    audio_bitrate = str(audio_cfg.get("bitrate", "192k"))
    # Intermediate segments near-lossless; final pass at crf/hw_quality.
    crf_intermediate = max(10, crf - 6)
    hw_intermediate = max(10, hw_quality - 6)

    global_grade = plan.get("color_grade") if isinstance(plan.get("color_grade"), dict) else {}
    try:
        encoder = _resolve_encoder(project, config_path=config_path)
    except RuntimeError as exc:
        update_state(project, "RENDER", "FAILED", str(exc))
        print(f"[RENDER] FAILED: {exc}")
        return 1
    candidate_path = dirs["work"] / "rendered_candidate.mp4"

    sub_plan = plan.get("subtitles") or {}
    # subtitle_enabled=False in project.json stops burn-in even if the plan
    # says burn (model plans predate the setting); subtitles.srt is still
    # generated by SUBTITLES and delivered as a file.
    burn_subtitles = bool(sub_plan.get("enabled", True) and sub_plan.get("burn_in", True)
                          and subtitle_setting)
    # One canonical subtitle path resolver for SUBTITLES/RENDER/QC/DELIVER;
    # honors plan.subtitles.srt_path while keeping freshness checks in sync.
    srt_path = resolve_srt_path(project, plan)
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
            probe, probe_err = _probe_with_config(src, cfg, log_file)
            if probe_err or not probe:
                update_state(project, "RENDER", "FAILED", f"Cannot probe clip {idx} ({src_name}): {probe_err}")
                print(f"[RENDER] FAILED: cannot probe {src_name}: {probe_err}")
                return 1
            streams = probe.get("streams") or []
            v_stream, a_stream = _select_streams(streams)
            has_audio = a_stream is not None
            rotation = _extract_rotation(v_stream)
            if _is_hdr(v_stream):
                env = read_json(project / "work" / "environment.json") or {}
                if not (env.get("filters") or {}).get("zscale"):
                    update_state(project, "RENDER", "FAILED",
                                 f"{src_name} is HDR/BT.2020 but ffmpeg lacks zscale; "
                                 "install a full ffmpeg build instead of producing washed-out SDR")
                    print(f"[RENDER] FAILED: HDR source {src_name} needs ffmpeg zscale filter")
                    return 1
            src_duration = safe_float((probe.get("format") or {}).get("duration"))

            start = safe_float(clip.get("start"), 0.0) or 0.0
            end = safe_float(clip.get("end"))
            if end is None:
                end = src_duration
            if end is None or end <= start:
                update_state(project, "RENDER", "FAILED", f"Invalid time range in clip {idx}: {start} -> {end}")
                print(f"[RENDER] FAILED: invalid time range in clip {idx}")
                return 1
            if src_duration is not None and end > src_duration + 0.5:
                update_state(
                    project, "RENDER", "FAILED",
                    f"Clip {idx} end {end:.2f}s exceeds source duration {src_duration:.2f}s ({src_name})",
                )
                print(f"[RENDER] FAILED: clip {idx} end beyond source duration")
                return 1
            end = min(end, src_duration) if src_duration is not None else end

            speed = safe_float(clip.get("speed"), 1.0) or 1.0
            fit = str(clip.get("fit", default_fit))
            clip_grade = dict(global_grade)
            if isinstance(clip.get("color_grade"), dict):
                clip_grade.update(clip["color_grade"])
            # grade_preset applies only where the plan itself is neutral:
            # a non-neutral global or per-clip grade is the author's call
            # and must not get the preset stacked on top. Preset values win
            # over explicit neutral plan values (brightness 0.0 etc.).
            if preset_name != "off" and _grade_is_neutral(global_grade) \
                    and _grade_is_neutral(clip.get("color_grade")):
                clip_grade.update(preset_params)
            tr = clip.get("transition_after") or {"type": "cut", "duration": 0.0}
            fade_in = float(clip.get("fade_in", 0.0) or 0.0)
            fade_out = float(clip.get("fade_out", 0.0) or 0.0)
            if str(tr.get("type", "cut")).lower() == "fade":
                fade_out = max(fade_out, float(tr.get("duration", 0.25) or 0.25))

            seg_out = tmp_dir / f"seg_{idx:03d}.mp4"
            ok, out_dur, err = _render_segment(
                ffmpeg=ffmpeg, src=src, out_path=seg_out, start=start, end=end,
                speed=speed, fit=fit, width=width, height=height, fps=fps,
                color_grade=clip_grade, fade_in=fade_in, fade_out=fade_out,
                encoder=encoder, preset=preset, crf=crf_intermediate,
                hw_quality=hw_intermediate, pix_fmt=pix_fmt, muted=muted,
                has_audio=has_audio, audio_bitrate=audio_bitrate, log_file=log_file,
                stream=v_stream, rotation=rotation,
                loudnorm_cfg=(audio_cfg.get("loudnorm") or {}),
                video_index=v_stream.get("index") if isinstance(v_stream.get("index"), int) else None,
                audio_index=(a_stream.get("index") if a_stream and isinstance(a_stream.get("index"), int) else None),
                ffprobe=ffprobe,
                cfg=cfg,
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
            ffmpeg=ffmpeg, seg_paths=seg_paths, seg_durations=seg_durations,
            transitions=transitions, out_path=joined_path, encoder=encoder,
            preset=preset, crf=crf_intermediate, hw_quality=hw_intermediate,
            pix_fmt=pix_fmt, muted=muted, audio_bitrate=audio_bitrate, fps=fps,
            log_file=log_file, width=width, height=height, cfg=cfg,
        )
        if not ok:
            update_state(project, "RENDER", "FAILED", f"Concat failed: {err}")
            print(f"[RENDER] FAILED concat: {err}")
            return 1

        # Overall loudness pass on the joined audio: per-segment loudnorm
        # alone leaves acrossfade peaks and segment-to-segment jumps, and
        # the integrated loudness of the whole piece is what QC measures.
        loudnorm_cfg = audio_cfg.get("loudnorm") or {}
        if not muted and loudnorm_cfg.get("enabled", True):
            integrated = float(loudnorm_cfg.get("integrated_lufs", -16))
            true_peak = float(loudnorm_cfg.get("true_peak_db", -1.5))
            lra = float(loudnorm_cfg.get("lra", 11))
            normalized_path = tmp_dir / "joined_normalized.mp4"
            joined_probe, _ = _probe_with_config(joined_path, cfg, log_file)
            joined_dur = safe_float(((joined_probe or {}).get("format") or {}).get("duration"))
            af = (f"loudnorm=I={integrated:g}:TP={true_peak:g}:LRA={lra:g},"
                  "aresample=48000,apad")
            if joined_dur:
                af += f",atrim=0:{joined_dur:.3f}"
            af += ",asetpts=PTS-STARTPTS"
            res = run_cmd(
                [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                 "-i", str(joined_path), "-map", "0:v:0", "-map", "0:a:0",
                 "-c:v", "copy", "-af", af,
                 "-c:a", "aac", "-b:a", audio_bitrate, "-ar", "48000", "-ac", "2",
                 "-map_metadata", "-1", "-map_chapters", "-1",
                 "-movflags", "+faststart", str(normalized_path)],
                log_file=log_file, timeout=RENDER_TIMEOUT_SEC)
            if res.returncode != 0 or not normalized_path.exists() or normalized_path.stat().st_size == 0:
                err_msg = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
                update_state(project, "RENDER", "FAILED", f"Overall loudnorm failed: {err_msg}")
                print(f"[RENDER] FAILED overall loudnorm: {err_msg}")
                return 1
            joined_path = normalized_path

        # Final pass ALWAYS re-encodes at final quality (with minrate floor),
        # whether or not subtitles are burned, so candidate spec is uniform.
        candidate_tmp = dirs["work"] / f"rendered_candidate.tmp.{os.getpid()}.mp4"
        vf = "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv"
        srt_items = parse_srt(srt_path.read_text(encoding="utf-8")) if burn_subtitles else []
        if srt_items or title_text:
            # Title burns over the opening shot even with subtitles off, so
            # the ASS is generated whenever either is present.
            effective_style = dict(style_cfg) if isinstance(style_cfg, dict) else {}
            if subtitle_size in SUBTITLE_FONT_SIZES:
                effective_style["font_size"] = SUBTITLE_FONT_SIZES[subtitle_size]
            ass_path = tmp_dir / "subtitles.ass"
            ass_text = srt_items_to_ass(
                srt_items, width=width, height=height, style_cfg=effective_style,
                title_text=title_text,
                title_duration=seg_durations[0] if seg_durations else None)
            ass_path.write_text(ass_text, encoding="utf-8")
            vf = f"ass='{escape_ffmpeg_filter_path(ass_path)}'," + vf
        maxrate, minrate = scaled_bitrates(cfg, width, height)
        try:
            enc_opts = _build_encoder_opts(encoder, pix_fmt, preset, crf, hw_quality,
                                           maxrate_mbps=maxrate, minrate_mbps=minrate)
        except ValueError as exc:
            update_state(project, "RENDER", "FAILED", str(exc))
            print(f"[RENDER] FAILED: {exc}")
            return 1
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(joined_path),
            "-map", "0:v:0", *([] if muted else ["-map", "0:a:0"]),
            "-vf", vf,
            *enc_opts,
            *(["-an"] if muted else ["-c:a", "copy"]),
            "-map_metadata", "-1", "-map_chapters", "-1",
            "-movflags", "+faststart", str(candidate_tmp),
        ]
        res = run_cmd(cmd, log_file=log_file, timeout=RENDER_TIMEOUT_SEC)
        if res.returncode != 0 or not candidate_tmp.exists() or candidate_tmp.stat().st_size == 0:
            err_msg = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
            candidate_tmp.unlink(missing_ok=True)
            update_state(project, "RENDER", "FAILED", f"Final encode failed: {err_msg}")
            print(f"[RENDER] FAILED final encode: {err_msg}")
            return 1
        candidate_tmp.replace(candidate_path)

    meta = {
        "rendered_at": utc_now_iso(),
        "edit_plan": str(plan_path),
        "edit_plan_sha256": sha256_file(plan_path),
        "subtitles_sha256": sha256_file(srt_path) if burn_subtitles else None,
        "input_fingerprint": input_fingerprint(project),
        "config_sha256": config_sha256(cfg),
        "project_json_sha256": sha256_file(project / "project.json"),
        "copy_sha256": copy_file_sha256(project),
        "candidate": str(candidate_path),
        "candidate_sha256": sha256_file(candidate_path),
        "size_bytes": candidate_path.stat().st_size,
        "encoder": encoder,
        "width": width,
        "height": height,
        "fps": fps,
        "muted": muted,
        "audio_mode_source": muted_source,
        "burn_subtitles": burn_subtitles,
        "export_mode": mode,
        "grade_preset": preset_name,
        "subtitle_enabled": bool(subtitle_setting),
        "subtitle_size": subtitle_size or None,
        "title_text": title_text,
        "clip_count": len(clips),
        "expected_duration_sec": round(
            sum(seg_durations)
            - (
                sum(effective_transition_durations(transitions, seg_durations, fps))
                if any(
                    str(t.get("type", "cut")).lower() == "xfade"
                    and (safe_float(t.get("duration"), 0.0) or 0.0) > 0
                    for t in transitions[:-1]
                )
                else 0.0
            ),
            3,
        ),
    }
    # V2 config fingerprint: binds this render to materials SHA-256, plan,
    # copy/subtitles, grade, audio, output spec, export mode and render params.
    fp = compute_config_fingerprint(project, cfg=cfg)
    meta["config_fingerprint"] = fp["fingerprint"]
    meta["config_fingerprint_components"] = fp["components"]
    write_json(dirs["work"] / "render_meta.json", meta)
    update_state(project, "RENDER", "PASSED", f"candidate={candidate_path.name}, clips={len(clips)}, muted={muted}")
    print(f"[RENDER] PASSED ({candidate_path}, size={candidate_path.stat().st_size} bytes, muted={muted})")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="FoodVideoStudio RENDER stage")
    parser.add_argument("--project", required=True, help="Path to dish project directory")
    parser.add_argument("--config", type=Path, default=None, help="Optional config JSON path")
    args = parser.parse_args()
    return run_render(resolve_project(args.project), config_path=args.config)


if __name__ == "__main__":
    raise SystemExit(main())

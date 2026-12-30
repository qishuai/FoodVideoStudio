#!/usr/bin/env python3
"""Stage 9 (DELIVER): Publish exports only after QC passes on THIS candidate.

Export modes (project.json export_mode, default dual):
- dual: final_4k.mp4 (the rendered master itself, 2160x3840, for Douyin/
  Xiaohongshu/Bilibili/YouTube, web upload recommended) + final.mp4 (lanczos
  downscale to platform size 1080x1920 for Kuaishou/archive). Legacy 1080
  candidates publish only final.mp4; no fake 4K is generated.
- 1080: only final.mp4 (downscaled when the candidate is bigger than the
  platform size, copied when equal/smaller); stale final_4k.mp4 is removed.
- 4k: only final_4k.mp4, and only from a true master-size candidate (a
  smaller candidate fails instead of being upscaled into a fake 4K); stale
  final.mp4 is removed.

Safety rules:
- validation_report.json must be PASSED and its candidate/plan/subtitle/input
  fingerprints must still match the files on disk (no stale deliveries).
- Both exports are prepared as temp files, verified, then replaced together;
  a failed delivery never leaves new finals behind, and leaves
  STALE_WARNING.txt if older finals exist.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Any

from fvs_common import (
    config_sha256,
    copy_file_sha256,
    ensure_project_dirs,
    export_mode,
    export_profile,
    input_fingerprint,
    load_config,
    locate_edit_plan,
    read_json,
    read_project_settings,
    resolve_project,
    resolve_srt_path,
    run_cmd,
    sha256_file,
    update_state,
    utc_now_iso,
    validated_tool,
)

REQUIRED_OUTPUTS = [
    "final.mp4",
    "subtitles.srt",
    "edit_plan.json",
    "preview.jpg",
    "report.txt",
    "validation_report.json",
]


def _required_outputs(produce_final: bool, produce_4k: bool) -> list[str]:
    """Deliverables for the exports actually being published: 1080 mode has
    no final_4k.mp4, 4k mode has no final.mp4, dual has both (legacy small
    candidates publish final.mp4 only)."""
    outputs = []
    if produce_final:
        outputs.append("final.mp4")
    if produce_4k:
        outputs.append("final_4k.mp4")
    outputs += ["subtitles.srt", "edit_plan.json", "preview.jpg",
                "report.txt", "validation_report.json"]
    return outputs


def _build_preview(ffmpeg: str, video_path: Path, out_path: Path, duration: float, log_file: Path) -> bool:
    if duration <= 0:
        return False
    vf = (
        f"fps={max(0.1, 4.0 / duration):.4f},"
        "scale=540:960:force_original_aspect_ratio=decrease,"
        "pad=540:960:(ow-iw)/2:(oh-ih)/2:color=black,"
        "tile=2x2:margin=8:padding=8:color=0x141414"
    )
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(video_path), "-vf", vf,
        "-frames:v", "1", "-q:v", "3", str(out_path),
    ]
    res = run_cmd(cmd, log_file=log_file, timeout=120)
    return res.returncode == 0 and out_path.exists() and out_path.stat().st_size > 0


def _probe_info(cfg: dict[str, Any], video_path: Path, log_file: Path) -> dict[str, Any]:
    """Duration/size/audio of a video via ffprobe ({} when unavailable)."""
    ffprobe, _ = validated_tool("ffprobe", cfg)
    if not ffprobe:
        return {}
    res = run_cmd([ffprobe, "-v", "error", "-show_entries",
                   "format=duration:stream=codec_type,width,height",
                   "-of", "json", str(video_path)], log_file=log_file, timeout=60)
    if res.returncode != 0:
        return {}
    try:
        data = json.loads(res.stdout)
    except Exception:
        return {}
    info: dict[str, Any] = {"has_audio": False}
    try:
        info["duration"] = float(data["format"]["duration"])
    except Exception:
        pass
    for stream in data.get("streams") or []:
        if stream.get("codec_type") == "video" and "width" not in info:
            info["width"] = int(stream.get("width") or 0)
            info["height"] = int(stream.get("height") or 0)
        if stream.get("codec_type") == "audio":
            info["has_audio"] = True
    return info


def _downscale_platform(ffmpeg: str, src: Path, out_path: Path, cfg: dict[str, Any],
                        has_audio: bool, log_file: Path) -> bool:
    """Master -> platform size, lanczos, bt709 tags, metadata stripped.

    Deliberately uses libx264 here: h264_qsv ignores -minrate on this host,
    so a hardware-encoder platform export can fall below the 12Mbps bitrate
    floor on static food shots. Keep -minrate effective on the platform copy.
    """
    enc_res = run_cmd([ffmpeg, "-hide_banner", "-encoders"], log_file=log_file, timeout=30)
    if enc_res.returncode != 0 or "libx264" not in (enc_res.stdout or ""):
        print("[DELIVER] ERROR: ffmpeg build lacks libx264, which is required for "
              "platform downscale minrate enforcement; install a full ffmpeg build.",
              flush=True)
        return False
    platform = export_profile(cfg, "platform")
    video_cfg = cfg.get("video") or {}
    vf = (f"scale={platform['width']}:{platform['height']}:flags=lanczos"
          ":in_color_matrix=bt709:in_range=tv:out_color_matrix=bt709:out_range=tv,"
          "setsar=1,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv")
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(src), "-map", "0:v:0", *([] if not has_audio else ["-map", "0:a:0"]),
        "-vf", vf,
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-preset", str(video_cfg.get("preset", "medium")),
        "-crf", str(int(video_cfg.get("crf", 18))),
        "-maxrate", f"{platform['maxrate_mbps']:g}M",
        "-minrate", f"{platform['minrate_mbps']:g}M",
        "-bufsize", f"{platform['maxrate_mbps'] * 2:g}M",
        "-color_primaries", "bt709", "-color_trc", "bt709",
        "-colorspace", "bt709", "-color_range", "tv",
        *([ "-c:a", "copy"] if has_audio else ["-an"]),
        "-map_metadata", "-1", "-map_chapters", "-1",
        "-movflags", "+faststart", str(out_path),
    ]
    res = run_cmd(cmd, log_file=log_file, timeout=900)
    return res.returncode == 0 and out_path.exists() and out_path.stat().st_size > 0


def _stale_reasons(project: Path, dirs: dict[str, Path], val: dict[str, Any], candidate: Path,
                   cfg: dict[str, Any] | None = None,
                   plan: dict[str, Any] | None = None) -> list[str]:
    reasons: list[str] = []
    if val.get("candidate_sha256") != sha256_file(candidate):
        reasons.append("candidate changed since QC")
    plan_path = locate_edit_plan(project)
    if val.get("edit_plan_sha256") != (sha256_file(plan_path) if plan_path else None):
        reasons.append("edit_plan.json changed since QC")
    srt_path = resolve_srt_path(project, plan)
    if val.get("subtitles_sha256") is not None and val.get("subtitles_sha256") != sha256_file(srt_path):
        reasons.append(f"{srt_path.name} changed since QC")
    if val.get("input_fingerprint") != input_fingerprint(project):
        reasons.append("input/original changed since QC")
    if cfg is not None and val.get("config_sha256") is not None:
        if val.get("config_sha256") != config_sha256(cfg):
            reasons.append("config changed since QC")
    if val.get("project_json_sha256") != sha256_file(project / "project.json"):
        reasons.append("project.json changed since QC")
    if val.get("copy_sha256") != copy_file_sha256(project):
        reasons.append("fixed copy changed since QC")
    return reasons


def run_deliver(project: Path, config_path: Path | None = None) -> int:
    cfg = load_config(config_path)  # default config too (tools paths etc.)
    dirs = ensure_project_dirs(project)
    log_file = dirs["logs"] / "stage_deliver.log"
    update_state(project, "DELIVER", "RUNNING", "Publishing final deliverables")
    final_mp4 = dirs["output"] / "final.mp4"
    final_4k = dirs["output"] / "final_4k.mp4"
    warning_path = dirs["output"] / "STALE_WARNING.txt"

    def fail(status: str, msg: str) -> int:
        update_state(project, "DELIVER", status, msg)
        print(f"[DELIVER] {status}: {msg}")
        if final_mp4.exists() or final_4k.exists():
            warning_path.write_text(
                "警告：本次交付未通过，output/final.mp4 与 output/final_4k.mp4 是旧版本，不要发布。\n"
                f"原因：{msg}\n时间：{utc_now_iso()}\n",
                encoding="utf-8",
            )
        return 1

    val = read_json(dirs["output"] / "validation_report.json")
    if not isinstance(val, dict) or val.get("overall_status") != "PASSED":
        return fail("BLOCKED", "QC validation_report.json is missing or not PASSED; run QC first")

    candidate = dirs["work"] / "rendered_candidate.mp4"
    if not candidate.exists() or candidate.stat().st_size == 0:
        return fail("FAILED", "work/rendered_candidate.mp4 missing or empty")

    plan_data = read_json(locate_edit_plan(project))
    plan = plan_data if isinstance(plan_data, dict) else None
    stale = _stale_reasons(project, dirs, val, candidate, cfg, plan)
    if stale:
        return fail("BLOCKED", "Stale QC result (" + "; ".join(stale) + "); re-run RENDER and QC")

    # Only output/edit_plan.json is a formal plan; work/edit_plan.draft.json
    # is never promoted. Everything that can fail happens BEFORE final.mp4
    # is touched.
    ffmpeg, _ = validated_tool("ffmpeg", cfg, log_file)
    cand_info = _probe_info(cfg, candidate, log_file)
    duration = cand_info.get("duration") or float(val.get("duration_sec") or 0.0)
    cand_w = int(cand_info.get("width") or 0)
    cand_h = int(cand_info.get("height") or 0)
    platform = export_profile(cfg, "platform")
    master = export_profile(cfg, "master")
    try:
        mode = export_mode(read_project_settings(project))
    except ValueError as exc:
        return fail("FAILED", f"Invalid project.json: {exc}")
    bigger_than_platform = cand_w > platform["width"] and cand_h > platform["height"]
    if mode == "4k":
        # Only a true master-size candidate may become final_4k.mp4; never
        # upscale a smaller render into a fake 4K.
        if (cand_w, cand_h) != (master["width"], master["height"]):
            return fail("FAILED",
                        f"export_mode=4k requires a master-size candidate "
                        f"{master['width']}x{master['height']}, got {cand_w}x{cand_h}; "
                        "re-render instead of upscaling")
        produce_final, produce_4k, downscale = False, True, False
    elif mode == "1080":
        # Bigger than platform -> downscale; equal/smaller -> copy as-is
        # (never upscale). No final_4k.mp4 in this mode.
        produce_final, produce_4k = True, False
        downscale = bigger_than_platform
    else:
        # Dual export only when the candidate is bigger than platform size;
        # legacy 1080 plans must not be upscaled into a fake 4K master.
        produce_4k = bigger_than_platform
        produce_final, downscale = True, produce_4k
    required_outputs = _required_outputs(produce_final, produce_4k)
    preview_tmp = dirs["output"] / f"preview.tmp.{os.getpid()}.jpg"
    preview_ok = bool(ffmpeg) and _build_preview(ffmpeg, candidate, preview_tmp, duration, log_file)
    if not preview_ok:
        preview_tmp.unlink(missing_ok=True)
        return fail("FAILED", "preview.jpg generation failed (ffmpeg missing or error)")

    # Files this stage itself produces need not pre-exist; the rest must.
    produced = {"preview.jpg", "report.txt"}
    if produce_final:
        produced.add("final.mp4")
    if produce_4k:
        produced.add("final_4k.mp4")
    missing = [
        name for name in required_outputs
        if name not in produced
        and not ((dirs["output"] / name).exists() and (dirs["output"] / name).stat().st_size > 0)
    ]
    if missing:
        preview_tmp.unlink(missing_ok=True)
        return fail("FAILED", f"missing required outputs: {missing}")

    # Prepare every artifact as a temp file first (both exports, preview,
    # report), verify, then replace them all together.
    final_tmp = dirs["output"] / f"final.tmp.{os.getpid()}.mp4"
    final_4k_tmp = dirs["output"] / f"final_4k.tmp.{os.getpid()}.mp4"
    report_tmp = dirs["output"] / f"report.tmp.{os.getpid()}.txt"
    tmps = [final_tmp, final_4k_tmp, preview_tmp, report_tmp]
    try:
        if produce_4k:
            shutil.copy2(candidate, final_4k_tmp)
            if sha256_file(final_4k_tmp) != sha256_file(candidate):
                for tmp in tmps:
                    tmp.unlink(missing_ok=True)
                return fail("FAILED", "final_4k.mp4 copy verification failed (sha256 mismatch)")
        if produce_final and downscale:
            if not ffmpeg or not _downscale_platform(ffmpeg, candidate, final_tmp, cfg,
                                                     bool(cand_info.get("has_audio")), log_file):
                for tmp in tmps:
                    tmp.unlink(missing_ok=True)
                return fail("FAILED", "platform downscale (final.mp4) failed")
            plat_info = _probe_info(cfg, final_tmp, log_file)
            if (plat_info.get("width"), plat_info.get("height")) != (platform["width"], platform["height"]):
                for tmp in tmps:
                    tmp.unlink(missing_ok=True)
                return fail("FAILED", f"platform export size mismatch: {plat_info}")
        elif produce_final:
            shutil.copy2(candidate, final_tmp)
            if sha256_file(final_tmp) != sha256_file(candidate):
                for tmp in tmps:
                    tmp.unlink(missing_ok=True)
                return fail("FAILED", "final.mp4 copy verification failed (sha256 mismatch)")
        sub_review = read_json(dirs["work"] / "subtitle_review.json") or {}
        checks: list[dict[str, Any]] = val.get("checks") or []
        mode_label = {"dual": "dual（双导出）", "1080": "1080（仅平台版）",
                      "4k": "4k（仅4K母版）"}[mode]
        lines = [
            "FoodVideoStudio 交付报告",
            f"项目：{project.name}",
            f"生成时间：{utc_now_iso()}",
            f"质检结果：{val.get('overall_status')}",
            f"成片时长：{duration:.2f} 秒",
            f"音频流数量：{val.get('audio_stream_count')}",
            f"导出模式：{mode_label}",
            "",
            "导出版本：",
        ]
        if produce_4k:
            lines.append(
                f"- output/final_4k.mp4：4K 母版 {cand_w}x{cand_h}，{final_4k_tmp.stat().st_size} 字节，"
                f"SHA-256 {sha256_file(final_4k_tmp)}；传抖音/小红书/B站/YouTube（用电脑网页端/创作者后台上传，勿用手机 App）")
        if produce_final and downscale:
            lines.append(
                f"- output/final.mp4：平台版 {platform['width']}x{platform['height']}，"
                f"{final_tmp.stat().st_size} 字节，SHA-256 {sha256_file(final_tmp)}；传快手/存档")
        elif produce_final:
            lines.append(
                f"- output/final.mp4：{cand_w}x{cand_h}，{final_tmp.stat().st_size} 字节，"
                f"SHA-256 {sha256_file(final_tmp)}")
        if mode == "1080":
            lines.append("- 未生成 final_4k.mp4：export_mode=1080 只交付平台版，残留母版已删除。")
        elif mode == "4k":
            lines.append("- 未生成 final.mp4：export_mode=4k 只交付4K母版，残留平台版已删除。")
        elif not produce_4k:
            lines.append(
                "- 未生成 final_4k.mp4：候选片为旧计划尺寸（非 4K 母版），不做假放大；"
                "新项目默认渲染 2160x3840 母版后自动双导出。")
        lines += [
            f"字幕条数：{sub_review.get('entry_count', 'N/A')}",
            f"字幕警告：{sub_review.get('warning_count', 'N/A')}",
            "",
            "质检明细（REQ=必须通过，OPT=参考）：",
        ]
        for c in checks:
            req = "REQ" if c.get("required") else "OPT"
            lines.append(f"- [{c.get('status')}] ({req}) {c.get('name')}: {c.get('detail')}")
        lines += ["", "交付文件："]
        for name in required_outputs:
            if name in produced:
                lines.append(f"- [OK] output/{name}")
            else:
                pth = dirs["output"] / name
                if pth.exists() and pth.stat().st_size > 0:
                    lines.append(f"- [OK] output/{name} ({pth.stat().st_size} bytes)")
                else:
                    lines.append(f"- [MISSING] output/{name}")
        report_tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")

        # Publish: replaces only from here; warning cleared last. Exports
        # this mode does not produce are removed so a stale file from an
        # older delivery can never be published by mistake.
        if produce_4k:
            final_4k_tmp.replace(final_4k)
        else:
            final_4k.unlink(missing_ok=True)
        if produce_final:
            final_tmp.replace(final_mp4)
        else:
            final_mp4.unlink(missing_ok=True)
        preview_tmp.replace(dirs["output"] / "preview.jpg")
        report_tmp.replace(dirs["output"] / "report.txt")
        warning_path.unlink(missing_ok=True)
    except Exception as exc:
        for tmp in tmps:
            tmp.unlink(missing_ok=True)
        return fail("FAILED", f"publish failed: {type(exc).__name__}: {exc}")

    published = [str(p) for p, keep in ((final_mp4, produce_final), (final_4k, produce_4k)) if keep]
    update_state(project, "DELIVER", "PASSED",
                 f"export_mode={mode}; all required deliverables published")
    print(f"[DELIVER] PASSED (export_mode={mode}): " + " + ".join(published))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="FoodVideoStudio DELIVER stage")
    parser.add_argument("--project", required=True, help="Path to dish project directory")
    parser.add_argument("--config", type=Path, default=None, help="Optional config JSON path")
    args = parser.parse_args()
    return run_deliver(resolve_project(args.project), config_path=args.config)


if __name__ == "__main__":
    raise SystemExit(main())

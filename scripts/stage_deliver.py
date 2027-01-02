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
from fvs_safety import (
    compute_config_fingerprint,
    delivery_output_plan,
    fingerprint_components_diff,
    record_delivery_manifest,
    validate_delivery,
    validate_output_artifacts,
)

REQUIRED_OUTPUTS = [
    "final.mp4",
    "subtitles.srt",
    "edit_plan.json",
    "preview.jpg",
    "report.txt",
    "validation_report.json",
]


def _plan_has_subtitles(plan: Any) -> bool:
    """True when the plan actually carries subtitles.

    Mirrors stage_subtitles: subtitles.enabled=false writes an empty SRT, and
    no bound subtitle_text also yields an empty SRT (字幕可空). An empty SRT is
    then a legitimate deliverable, so only its existence is required.
    """
    if not isinstance(plan, dict):
        return True
    sub = plan.get("subtitles") or {}
    if isinstance(sub, dict) and sub.get("enabled") is False:
        return False
    return any(isinstance(c, dict) and str(c.get("subtitle_text") or "").strip()
               for c in (plan.get("clips") or []))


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


def _backup_for_rollback(path: Path) -> Path | None:
    """Keep an existing output recoverable without a window where the
    published name is missing. Prefers a same-volume hard link (cheap and
    atomic); falls back to copy2 on filesystems without hard links.

    Returns None when *path* does not exist; raises OSError when a backup of
    an existing file cannot be created (caller must abort before publishing).
    """
    if not path.is_file():
        return None
    bak = path.with_name(f".{path.name}.bak.{os.getpid()}")
    try:
        if bak.exists():
            bak.unlink()
    except OSError:
        pass
    try:
        os.link(path, bak)
        return bak
    except OSError:
        shutil.copy2(path, bak)
        return bak


def run_deliver(project: Path, config_path: Path | None = None) -> int:
    cfg = load_config(config_path)  # default config too (tools paths etc.)
    dirs = ensure_project_dirs(project)
    log_file = dirs["logs"] / "stage_deliver.log"
    update_state(project, "DELIVER", "RUNNING", "Publishing final deliverables")
    output_dir = dirs["output"]
    final_mp4 = output_dir / "final.mp4"
    final_4k = output_dir / "final_4k.mp4"
    warning_path = output_dir / "STALE_WARNING.txt"
    manifest_path = output_dir / "delivery_manifest.json"

    def _existing_delivery_valid() -> bool:
        try:
            return bool(validate_delivery(project, cfg=cfg, read_only=True).get("valid"))
        except Exception:
            return False

    def fail(status: str, msg: str) -> int:
        update_state(project, "DELIVER", status, msg)
        print(f"[DELIVER] {status}: {msg}")
        if not (final_mp4.exists() or final_4k.exists()):
            return 1
        if _existing_delivery_valid():
            # This attempt failed BEFORE touching output; the old delivery is
            # still valid for the current config, so do not label it stale.
            try:
                warning_path.unlink(missing_ok=True)
            except OSError:
                pass
            return 1
        warning_path.write_text(
            "警告：本次交付未通过，output/final.mp4 与 output/final_4k.mp4 是旧版本，不要发布。\n"
            f"原因：{msg}\n时间：{utc_now_iso()}\n",
            encoding="utf-8",
        )
        return 1

    val = read_json(output_dir / "validation_report.json")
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
    # is never promoted. Everything that can fail happens BEFORE output/ is
    # touched (temp build + pre-publish FFprobe/spec validation).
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
    # V2: the render must still match the current config fingerprint before
    # anything is published (materials SHA-256, plan, copy/subtitles, grade,
    # audio, resolution, fps, export mode, render params). A render_meta
    # without the fingerprint is a pre-V2 render and must be re-rendered;
    # a missing render_meta (legacy/manual validation) records the current
    # fingerprint at delivery time and is still checked afterwards.
    fp_now = compute_config_fingerprint(project, cfg=cfg)
    render_meta = read_json(dirs["work"] / "render_meta.json")
    if isinstance(render_meta, dict):
        if not render_meta.get("config_fingerprint"):
            return fail("BLOCKED",
                        "work/render_meta.json 缺少 config_fingerprint（旧版渲染结果），"
                        "请重跑 RENDER 和 QC 后再交付")
        if render_meta.get("config_fingerprint") != fp_now["fingerprint"]:
            diffs = fingerprint_components_diff(
                render_meta.get("config_fingerprint_components"), fp_now["components"])
            return fail("BLOCKED",
                        "配置指纹自 RENDER 后已变化（" + "；".join(diffs) + "），"
                        "请重跑 RENDER 和 QC 后再交付")
    # Single source of truth for which exports this mode/candidate produces
    # (shared with validate_delivery/record_delivery_manifest).
    try:
        specs = delivery_output_plan(mode, cfg, (cand_w, cand_h))
    except ValueError as exc:
        return fail("FAILED", str(exc))
    produce_final = any(spec["name"] == "final.mp4" for spec in specs)
    produce_4k = any(spec["name"] == "final_4k.mp4" for spec in specs)
    downscale = any(spec["name"] == "final.mp4" and spec.get("action") == "downscale"
                    for spec in specs)
    required_outputs = _required_outputs(produce_final, produce_4k)
    preview_tmp = output_dir / f"preview.tmp.{os.getpid()}.jpg"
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
    # 字幕可空：无字幕项目 SUBTITLES 写 0 字节空 SRT（合法交付物），只要求存在；
    # 有字幕时仍要求非空。
    subtitles_active = _plan_has_subtitles(plan)
    missing: list[str] = []
    for name in required_outputs:
        if name in produced:
            continue
        path = output_dir / name
        if not path.exists():
            missing.append(name)
        elif name == "subtitles.srt" and not subtitles_active:
            continue
        elif path.stat().st_size <= 0:
            missing.append(name)
    if missing:
        preview_tmp.unlink(missing_ok=True)
        return fail("FAILED", f"missing required outputs: {missing}")

    # Prepare every artifact as a temp file in output/ (same volume as the
    # final names, so Windows replace() never crosses disks), validate the
    # temp files, then publish transactionally.
    final_tmp = output_dir / f"final.tmp.{os.getpid()}.mp4"
    final_4k_tmp = output_dir / f"final_4k.tmp.{os.getpid()}.mp4"
    report_tmp = output_dir / f"report.tmp.{os.getpid()}.txt"
    tmps = [final_tmp, final_4k_tmp, preview_tmp, report_tmp]

    def cleanup_tmps() -> None:
        for tmp in tmps:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    temp_paths: dict[str, Path] = {}
    try:
        if produce_4k:
            shutil.copy2(candidate, final_4k_tmp)
            if sha256_file(final_4k_tmp) != sha256_file(candidate):
                cleanup_tmps()
                return fail("FAILED", "final_4k.mp4 copy verification failed (sha256 mismatch)")
            temp_paths["final_4k.mp4"] = final_4k_tmp
        if produce_final and downscale:
            if not ffmpeg or not _downscale_platform(ffmpeg, candidate, final_tmp, cfg,
                                                     bool(cand_info.get("has_audio")), log_file):
                cleanup_tmps()
                return fail("FAILED", "platform downscale (final.mp4) failed")
            temp_paths["final.mp4"] = final_tmp
        elif produce_final:
            shutil.copy2(candidate, final_tmp)
            if sha256_file(final_tmp) != sha256_file(candidate):
                cleanup_tmps()
                return fail("FAILED", "final.mp4 copy verification failed (sha256 mismatch)")
            temp_paths["final.mp4"] = final_tmp

        # P0-2: pre-publish self-check on the TEMP files (FFprobe, resolution,
        # fps, audio policy). Nothing in output/ has been touched yet.
        fps_expected = float((fp_now["components"].get("output") or {}).get("fps") or 0)
        audio_mode = str((fp_now["components"].get("audio") or {}).get("audio_mode") or "")
        _pre_checks, pre_reasons, _pre_files = validate_output_artifacts(
            cfg, specs, temp_paths, fps_expected, audio_mode, manifest_files=None, mode=mode)
        if pre_reasons:
            cleanup_tmps()
            return fail("FAILED", "交付前自检失败：" + "；".join(pre_reasons))

        sub_review = read_json(dirs["work"] / "subtitle_review.json") or {}
        checks: list[dict[str, Any]] = val.get("checks") or []
        if mode == "dual" and not produce_4k:
            mode_label = "dual（候选未超过平台尺寸，仅发布平台版，不上采样 4K）"
        else:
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
                "- 未生成 final_4k.mp4：候选片未超过平台尺寸（1080P 候选不做假 4K 上采样），"
                "仅发布平台版 final.mp4。")
        lines += [
            f"字幕条数：{sub_review.get('entry_count', 'N/A')}",
            f"字幕警告：{sub_review.get('warning_count', 'N/A')}",
            f"配置指纹：{fp_now['fingerprint']}",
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
                pth = output_dir / name
                if pth.exists() and pth.stat().st_size > 0:
                    lines.append(f"- [OK] output/{name} ({pth.stat().st_size} bytes)")
                else:
                    lines.append(f"- [MISSING] output/{name}")
        report_tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")

        # Publish transaction: keep old files as same-volume backups; replace
        # all outputs, write delivery_manifest.json last, then verify. Any
        # failure rolls output/ back to the previous state.
        targets = [final_4k, final_mp4, output_dir / "preview.jpg",
                   output_dir / "report.txt", manifest_path]
        prev: dict[Path, Path | None] = {}
        backups_ready = False
        try:
            for dst in targets:
                prev[dst] = _backup_for_rollback(dst)
            backups_ready = True
            if produce_4k:
                final_4k_tmp.replace(final_4k)
            else:
                final_4k.unlink(missing_ok=True)
            if produce_final:
                final_tmp.replace(final_mp4)
            else:
                final_mp4.unlink(missing_ok=True)
            preview_tmp.replace(output_dir / "preview.jpg")
            report_tmp.replace(output_dir / "report.txt")
            # Manifest is generated only after every output file is in place.
            record_delivery_manifest(project, cfg, fingerprint=fp_now, mode=mode,
                                     candidate_size=(cand_w, cand_h))
            self_check = validate_delivery(
                project, cfg=cfg, fp=fp_now, read_only=True,
                candidate_size=(cand_w, cand_h))
            if not self_check.get("valid"):
                raise RuntimeError("发布后交付自检失败："
                                   + "；".join(self_check.get("reasons") or []))
        except Exception as exc:
            if backups_ready:
                for dst in targets:
                    bak = prev.get(dst)
                    try:
                        if bak is not None and bak.exists():
                            bak.replace(dst)
                        elif bak is None:
                            dst.unlink(missing_ok=True)
                    except OSError:
                        pass
            else:
                for bak in prev.values():
                    if bak is not None:
                        try:
                            bak.unlink(missing_ok=True)
                        except OSError:
                            pass
            cleanup_tmps()
            return fail("FAILED", f"交付发布失败：{type(exc).__name__}: {exc}")
        for bak in prev.values():
            if bak is not None:
                try:
                    bak.unlink(missing_ok=True)
                except OSError:
                    pass
    except Exception as exc:
        cleanup_tmps()
        return fail("FAILED", f"publish failed: {type(exc).__name__}: {exc}")

    warning_path.unlink(missing_ok=True)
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

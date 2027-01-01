#!/usr/bin/env python3
"""Apply human-confirmed shot choices to output/edit_plan.json.

Closed loop:
    work/shot_candidates.json  (FRAMES screening + ANALYSIS scoring)
  + work/shot_choices.json     (desktop confirmation: kept / removed / order /
                                time_overrides / confirmed / candidates_sig)
  -> output/edit_plan.json     (same guardrails as model mode)

The plan is validated with validate_edit_plan + validate_model_plan before it
is written, so a hand-edited selection can never bypass the pipeline gates:
opening = first source, closing = last source, middle sources in filename
order and used at least once (unless allow_skip_sources), every clip
0.8-3.5s, total duration within target +/- tolerance, copy.txt lines bound
in order to the middle clips (opening/closing carry none).

After a successful apply run `pipeline.py stage PLAN` (it freezes the plan
into copy.txt and switches the project to rule mode), then SUBTITLES ->
RENDER -> QC -> DELIVER.

Usage: python scripts/apply_shot_choices.py --project projects/<dish>
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fvs_common import (  # noqa: E402
    _numeric_sort_key,
    export_canvas,
    find_copy_path,
    load_config,
    parse_copy,
    plan_input_fingerprint,
    plan_mode,
    read_json,
    read_project_settings,
    resolve_project,
    safe_float,
    usable_input_videos,
    utc_now_iso,
    validate_edit_plan,
    validate_model_plan,
    write_json,
)
from shot_scoring import find_overlapping_pairs  # noqa: E402

# Written next to the plan when a human-confirmed plan is applied. PLAN refuses
# to let a model-mode run overwrite output/edit_plan.json while this lock exists.
LOCK_FILENAME = "shot_plan.locked.json"


def lock_path(project: Path) -> Path:
    return project / "work" / LOCK_FILENAME


def _candidate_id(c: dict[str, Any]) -> str:
    return str(c.get("id") or f"{c.get('source', '')}@{c.get('start_sec', 0)}")


def _source_durations(project: Path) -> dict[str, float]:
    inv = read_json(project / "work" / "media_inventory.json")
    out: dict[str, float] = {}
    if isinstance(inv, dict):
        for rec in inv.get("files") or []:
            if isinstance(rec, dict) and rec.get("filename"):
                dur = safe_float(rec.get("duration_sec"))
                if dur is not None:
                    out[str(rec["filename"])] = dur
    return out


def copy_lines(project: Path) -> list[str]:
    copy_file = find_copy_path(project)
    if not copy_file:
        return []
    entries = parse_copy(copy_file.read_text(encoding="utf-8-sig"))
    return [str(e["text"]).strip() for e in entries if str(e["text"]).strip()]


def build_plan_from_choices(project: Path, config_path: Path | None = None) -> dict[str, Any]:
    """Build a validated edit_plan dict from shot_choices.json. Raises ValueError."""
    cand_path = project / "work" / "shot_candidates.json"
    choices_path = project / "work" / "shot_choices.json"
    if not cand_path.is_file():
        raise ValueError("缺少 work/shot_candidates.json，请先跑完 FRAMES 和 ANALYSIS")
    if not choices_path.is_file():
        raise ValueError("还没有保存人工选择（work/shot_choices.json 不存在）")
    if plan_mode(project) == "rule":
        raise ValueError("项目已冻结为 rule 模式，不能再应用人工选镜")

    cand_data = read_json(cand_path)
    choices = read_json(choices_path)
    if not isinstance(cand_data, dict) or not isinstance(choices, dict):
        raise ValueError("shot_candidates.json 或 shot_choices.json 格式不对")
    if not choices.get("confirmed"):
        raise ValueError("人工选择尚未确认（confirmed=false），请先在桌面端点「确认并锁定」")

    sig = hashlib.sha256(cand_path.read_bytes()).hexdigest()
    if str(choices.get("candidates_sig") or "") != sig:
        raise ValueError("候选镜头已更新（重新跑了 ANALYSIS），请重新确认后再锁定")
    # Candidates must come from the current frames: if FRAMES was re-run the
    # thumbnails/timestamps they were built from may have changed.
    manifest_path = project / "work" / "frames_manifest.json"
    stamped_manifest = cand_data.get("manifest_sig")
    if manifest_path.is_file() and stamped_manifest:
        current_manifest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
        if current_manifest != str(stamped_manifest):
            raise ValueError("候选镜头已过期（FRAMES 重跑后没有重跑 ANALYSIS），请重跑 ANALYSIS 后再确认")

    candidates = [c for c in (cand_data.get("all_candidates") or []) if isinstance(c, dict)]
    if not candidates:
        raise ValueError("shot_candidates.json 没有候选镜头")
    by_id = {_candidate_id(c): c for c in candidates}

    kept = [str(x) for x in (choices.get("kept") or [])]
    removed = {str(x) for x in (choices.get("removed") or [])}
    order = [str(x) for x in (choices.get("order") or [])]
    overrides = choices.get("time_overrides") or {}
    if not isinstance(overrides, dict):
        raise ValueError("time_overrides 必须是对象")

    for key in kept + order + list(overrides.keys()):
        if key not in by_id:
            raise ValueError(f"选择引用了不存在的候选：{key}（候选已更新？请刷新后重新确认）")

    kept_set = set(kept) if kept else {cid for cid in by_id if cid not in removed}
    chosen = [c for c in candidates if _candidate_id(c) in kept_set]
    if not chosen:
        raise ValueError("没有保留任何候选镜头")
    if order:
        if set(order) != kept_set:
            raise ValueError("order 与 kept 不一致（必须一一对应）")
        chosen = [by_id[cid] for cid in order]
    else:
        src_order = {p.name: i for i, p in enumerate(
            sorted(usable_input_videos(project), key=lambda x: _numeric_sort_key(x.name)))}
        chosen = sorted(chosen, key=lambda c: (src_order.get(str(c.get("source")), 9999),
                                               float(c.get("start_sec") or 0.0)))

    durations = _source_durations(project)
    cfg = load_config(config_path)
    video_cfg = cfg.get("video", {}) if isinstance(cfg.get("video"), dict) else {}
    default_fit = str(video_cfg.get("default_fit", "cover"))
    clips: list[dict[str, Any]] = []
    windows: list[dict[str, Any]] = []
    for pos, c in enumerate(chosen, start=1):
        cid = _candidate_id(c)
        ov = overrides.get(cid) or {}
        if not isinstance(ov, dict):
            raise ValueError(f"{cid} 的 time_overrides 格式不对")
        start = safe_float(ov.get("start", c.get("start_sec")))
        end = safe_float(ov.get("end", c.get("end_sec")))
        if start is None or end is None or start < 0 or end <= start:
            raise ValueError(f"{cid} 的时间范围不合法：{start}-{end}")
        dur = durations.get(str(c.get("source")))
        if dur is not None and end > dur + 0.05:
            raise ValueError(f"{cid} 的结束时间 {end:.3f}s 超过素材时长 {dur:.3f}s")
        clip_len = end - start
        if not 0.8 <= clip_len <= 3.5:
            raise ValueError(f"{cid} 时长 {clip_len:.2f}s 不在 [0.8, 3.5] 秒内")
        clip_start = round(start, 3)
        clip_end = round(min(end, dur) if dur is not None else end, 3)
        clips.append({
            "id": f"shot_{pos:02d}",
            "source": str(c["source"]),
            "start": clip_start,
            "end": clip_end,
            "speed": 1.0,
            "fit": default_fit,
            "transition_after": {"type": "cut", "duration": 0.0},
            "note": f"human-confirmed candidate {cid}",
        })
        windows.append({"id": cid, "source": str(c["source"]),
                        "start_sec": clip_start, "end_sec": clip_end})

    overlaps = find_overlapping_pairs(windows)
    if overlaps:
        a, b, overlap = overlaps[0]
        raise ValueError(
            f"镜头 {a['id']} 与 {b['id']} 在素材 {a['source']} 上重叠 {overlap:.2f}s；"
            "同一素材不能重复使用同一段画面（成片会出现重复镜头），请删掉其中一个或调整起止时间")

    # Copy lines bind in order to the middle clips; opening/closing carry none.
    copy_texts = copy_lines(project)
    if copy_texts:
        middle = clips[1:-1]
        if len(middle) != len(copy_texts):
            raise ValueError(
                f"文案 {len(copy_texts)} 句，但首尾镜头之外只有 {len(middle)} 个片段；"
                "有文案时中间片段数必须与文案句数一致（首尾镜头不带字幕）")
        for clip, text in zip(middle, copy_texts):
            clip["subtitle_text"] = text

    settings = read_project_settings(project)
    audio_mode = settings.get("audio_mode") or "muted"
    target = safe_float(settings.get("target_duration_sec"), 28.0) or 28.0
    output: dict[str, Any] = {
        "width": int(video_cfg.get("width", 2160)),
        "height": int(video_cfg.get("height", 3840)),
        "fps": int(video_cfg.get("fps", 30)),
        "audio_mode": audio_mode,
        "muted": audio_mode == "muted",
        "crf": int(video_cfg.get("crf", 18)),
        "hw_quality": int(video_cfg.get("hw_quality", 18)),
        "preset": str(video_cfg.get("preset", "medium")),
        "target_duration_sec": target,
    }
    canvas = export_canvas(cfg, settings)
    if canvas is not None:
        output["width"], output["height"] = canvas
    subtitle_enabled = settings.get("subtitle_enabled", True)
    plan: dict[str, Any] = {
        "version": "1.0",
        "project": project.name,
        "generated_by": "scripts/apply_shot_choices.py (human-confirmed)",
        "output": output,
        "color_grade": {"brightness": 0.0, "contrast": 1.0, "saturation": 1.0},
        "subtitles": {"enabled": bool(copy_texts),
                      "srt_path": "output/subtitles.srt",
                      "burn_in": bool(copy_texts and subtitle_enabled)},
        "clips": clips,
        "_input_fingerprint": plan_input_fingerprint(project),
    }
    errors = validate_edit_plan(plan, project)
    if not errors:
        errors = validate_model_plan(plan, project, copy_texts)
    if errors:
        raise ValueError("人工选择不满足剪辑护栏：" + "；".join(errors[:6]))
    return plan


def apply_shot_choices(project: Path, config_path: Path | None = None) -> Path:
    plan = build_plan_from_choices(project, config_path=config_path)
    out_path = project / "output" / "edit_plan.json"
    write_json(out_path, plan)
    # Lock the confirmed plan: pipeline.PLAN refuses to let a model-mode run
    # replace it while the lock matches (see fvs pipeline._check_manual_stage).
    cand_path = project / "work" / "shot_candidates.json"
    write_json(lock_path(project), {
        "plan_sha256": hashlib.sha256(out_path.read_bytes()).hexdigest(),
        "candidates_sig": hashlib.sha256(cand_path.read_bytes()).hexdigest()
        if cand_path.is_file() else "",
        "locked_at": utc_now_iso(),
        "project": project.name,
    })
    return out_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply human-confirmed shot choices")
    parser.add_argument("--project", required=True)
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args()
    try:
        out = apply_shot_choices(resolve_project(args.project), config_path=args.config)
    except (ValueError, OSError) as exc:
        print(f"[APPLY] FAILED: {exc}")
        return 1
    print(f"[APPLY] PASSED: {out}")
    print("下一步：python scripts/pipeline.py stage PLAN --project <项目>  (冻结) → SUBTITLES → RENDER → QC → DELIVER")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

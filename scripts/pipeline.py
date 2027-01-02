#!/usr/bin/env python3
"""Unified CLI runner for FoodVideoStudio deterministic workflow stages."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

# Ensure sibling scripts are importable regardless of current working directory
SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from fvs_common import (
    STAGES,
    find_copy_path,
    locate_edit_plan,
    parse_copy,
    plan_input_fingerprint,
    plan_mode,
    read_json,
    read_json_checked,
    resolve_project,
    update_state,
    validate_edit_plan,
    validate_model_plan,
    validate_project_settings,
    validate_visual_analysis,
    write_json,
)
from stage_deliver import run_deliver
from stage_env import run_env
from stage_frames import run_frames
from stage_media import run_media
from stage_qc import run_qc
from stage_render import run_render
from stage_subtitles import run_subtitles


def _fail(project: Path, stage: str, detail: str) -> int:
    update_state(project, stage, "FAILED", detail)
    print(f"[{stage}] FAILED: {detail}")
    return 1


def _blocked(project: Path, stage: str, detail: str) -> int:
    update_state(project, stage, "BLOCKED", detail)
    print(f"[{stage}] BLOCKED: {detail}")
    return 1


def _copy_texts(project: Path) -> tuple[list[str] | None, str | None]:
    """(fixed copy lines, error). None lines = no copy file at all."""
    copy_file = find_copy_path(project)
    if not copy_file:
        return None, None
    try:
        entries = parse_copy(copy_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return None, f"invalid {copy_file.name}: {exc}"
    return [e["text"].strip() for e in entries if e["text"].strip()], None


def _check_manual_stage(project: Path, stage: str, config_path: Path | None = None) -> int:
    """ANALYSIS/PLAN honor plan_mode: model (default; agent selects shots
    inside guardrails, then ranges freeze to rule) or rule (exact ranges
    from a frozen copy.txt, model not involved)."""
    settings_errors = validate_project_settings(project)
    if settings_errors:
        return _fail(project, stage, "Invalid project.json: " + "; ".join(settings_errors))
    try:
        mode = plan_mode(project)
    except ValueError as exc:
        return _fail(project, stage, str(exc))

    if stage == "ANALYSIS":
        copy_texts, copy_err = _copy_texts(project)
        if copy_err:
            return _fail(project, stage, copy_err)
        if mode == "rule":
            # Deterministic workflow: visual analysis is irrelevant (a stale
            # file must not fail the stage). 字幕可空：没有 copy.txt 时
            # generate_plan 走「中间素材等分」分支，同样是确定性的。
            update_state(project, "ANALYSIS", "PASSED",
                         "deterministic workflow (copy.txt fixed copy); visual analysis not required")
            print("[ANALYSIS] PASSED (deterministic copy.txt workflow)")
            return 0
        # 字幕可空：copy.txt 可以没有文案行，此时模型只按画面选镜，
        # 计划里不允许出现任何 subtitle_text（validate_model_plan 会兜住）。
        visual = project / "work" / "visual_analysis.json"
        if not visual.exists():
            return _blocked(project, stage,
                            "plan_mode=model requires the agent to inspect work/frames "
                            "and write work/visual_analysis.json first")
        data, err = read_json_checked(visual)
        if err:
            return _fail(project, stage, err)
        errors = validate_visual_analysis(data, project)
        if errors:
            return _fail(project, stage, "; ".join(errors[:8]))
        # Auto-generate shot_candidates.json (advisory, not gate-keeping) so
        # the user sees ranked candidates with per-dimension scores.
        try:
            import hashlib

            from shot_scoring import (DEFAULT_WEIGHTS, build_ai_task_package,
                                      build_candidates, narrative_coverage)
            from fvs_common import load_config
            cfg = load_config(config_path)
            weights = dict(DEFAULT_WEIGHTS)
            weights.update(cfg.get("scoring") or {})
            manifest_path = project / "work" / "frames_manifest.json"
            if manifest_path.exists():
                manifest = read_json(manifest_path)
                cands = build_candidates(manifest, data, weights)
                try:
                    top_n = int(weights.get("top_n_shots", 8))
                except (TypeError, ValueError):
                    top_n = 8
                cov = narrative_coverage(cands, top_n=top_n)
                manifest_sig = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
                write_json(project / "work" / "shot_candidates.json", {
                    "weights": weights,
                    "manifest_sig": manifest_sig,
                    "total_candidates": len(cands),
                    "all_candidates": [c.to_dict() for c in cands],
                    "coverage": cov,
                })
                build_ai_task_package(
                    manifest, project / "work" / "ai_task_package.json", weights)
                print(f"[ANALYSIS] shot_candidates.json generated "
                      f"(candidates={len(cands)}, stages={len(cov['stages_covered'])})")
        except Exception as exc:  # advisory only; never block ANALYSIS
            print(f"[ANALYSIS] shot_scoring skipped: {exc}")
        update_state(project, "ANALYSIS", "PASSED", "work/visual_analysis.json validated")
        print("[ANALYSIS] PASSED (visual_analysis.json validated)")
        return 0

    if stage == "PLAN":
        copy_texts, copy_err = _copy_texts(project)
        if copy_err:
            return _fail(project, stage, copy_err)
        plan_path = locate_edit_plan(project)
        generated = False
        if not plan_path:
            draft = project / "work" / "edit_plan.draft.json"
            if draft.exists():
                return _blocked(project, stage,
                                "work/edit_plan.draft.json is a draft and is not accepted; "
                                "promote it to output/edit_plan.json explicitly")
            if mode == "model":
                return _blocked(project, stage,
                                "plan_mode=model - inspect frames, then write "
                                "output/edit_plan.json (opening=first source, closing=last source, "
                                "process shots in filename order, every middle source at least once, clips 0.8-3.5s, subtitle_text "
                                "must match copy.txt exactly, total within target_duration_sec ±2s)")
            # 字幕可空：没有 copy.txt 时 generate_plan 走「中间素材等分」分支。
            from generate_plan import generate_plan

            try:
                plan_path = generate_plan(project, config_path=config_path)
                generated = True
                print(f"[PLAN] generated by fixed rules: {plan_path}")
            except (ValueError, OSError) as exc:
                return _fail(project, stage, f"Rule-based plan generation failed: {exc}")
        plan_data, err = read_json_checked(plan_path)
        if err:
            return _fail(project, stage, err)
        if mode == "model" and not generated:
            # A human-confirmed plan is locked (work/shot_plan.locked.json):
            # a model-mode plan written over it must not silently replace it.
            import hashlib as _hashlib

            lock_file = project / "work" / "shot_plan.locked.json"
            if lock_file.is_file():
                lock = read_json(lock_file, {})
                expected = lock.get("plan_sha256") if isinstance(lock, dict) else None
                actual = _hashlib.sha256(plan_path.read_bytes()).hexdigest()
                if expected and expected != actual:
                    return _blocked(
                        project, stage,
                        "output/edit_plan.json 与人工确认时的锁定记录不一致"
                        "（work/shot_plan.locked.json）：人工确认的方案不允许被模型改写。"
                        "请恢复人工确认生成的 edit_plan（重新在桌面端点「确认并锁定」），"
                        "或在桌面端「解除人工锁定」后改用模型选镜")
                lock_sig = str(lock.get("candidates_sig") or "") if isinstance(lock, dict) else ""
                if lock_sig:
                    cand_file = project / "work" / "shot_candidates.json"
                    cur_sig = (_hashlib.sha256(cand_file.read_bytes()).hexdigest()
                               if cand_file.is_file() else "")
                    if cur_sig != lock_sig:
                        return _blocked(
                            project, stage,
                            "人工锁定后候选镜头已更新（重新跑过 FRAMES/ANALYSIS），原确认"
                            "对应的候选已过期：请在桌面端重新确认并锁定，或在桌面端"
                            "「解除人工锁定」后改用模型选镜")
        errors = validate_edit_plan(plan_data, project)
        if not errors and not generated:
            # Guardrails apply in both modes: an existing/hand-written plan
            # gets no free pass in rule mode either.
            bound_texts = [str(c.get("subtitle_text") or "").strip()
                           for c in plan_data.get("clips") or []
                           if isinstance(c, dict) and str(c.get("subtitle_text") or "").strip()]
            # 字幕可空：copy.txt 没有文案行是允许的；但计划带了字幕却没有
            # copy.txt 仍然是模型自创文案，必须拦下。
            if bound_texts and copy_texts is None:
                return _blocked(project, stage,
                                "plan carries subtitle_text but copy.txt is missing; "
                                "fixed copy must come from the user")
            errors = validate_model_plan(plan_data, project, copy_texts or [])
        if errors:
            return _fail(project, stage, "; ".join(errors[:8]))
        # Input fingerprint: a plan is only valid for the copy/settings/
        # materials it was made from.
        stamped = plan_data.get("_input_fingerprint")
        current = plan_input_fingerprint(project)
        if stamped is not None and stamped != current:
            return _blocked(project, stage,
                            "edit_plan.json is stale: copy.txt, project.json or "
                            "input materials changed since it was made; delete it "
                            "and regenerate (rule) or re-select shots (model)")
        if stamped is None and mode == "rule":
            # Legacy unstamped plan: accept only if rule regeneration
            # reproduces it exactly.
            from generate_plan import build_plan

            try:
                rebuilt = build_plan(project, config_path=config_path)
            except (ValueError, OSError) as exc:
                return _fail(project, stage, f"cannot verify existing plan: {exc}")
            def clip_key(c: dict) -> tuple:
                return (c.get("source"), c.get("start"), c.get("end"),
                        c.get("speed"), str(c.get("subtitle_text") or "").strip())
            if [clip_key(c) for c in rebuilt["clips"]] != [clip_key(c) for c in plan_data["clips"]]:
                return _blocked(project, stage,
                                "existing edit_plan.json does not match current "
                                "copy.txt/project.json/materials; delete it and "
                                "regenerate by rules")
        if mode == "model":
            from generate_plan import freeze_model_plan

            try:
                frozen = freeze_model_plan(project, plan_data)
            except (ValueError, OSError, KeyError, TypeError) as exc:
                return _fail(project, stage, f"freeze failed: {exc}")
            print(f"[PLAN] model-selected ranges frozen into {frozen.name}; "
                  "project switched to plan_mode=rule for exact reproduction")
        # Stamp (post-freeze) so later input edits are detected as stale.
        plan_data["_input_fingerprint"] = plan_input_fingerprint(project)
        try:
            write_json(plan_path, plan_data)
        except OSError as exc:
            return _fail(project, stage, f"cannot stamp plan fingerprint: {exc}")
        update_state(project, "PLAN", "PASSED", f"{plan_path.name} validated (plan_mode={mode})")
        print(f"[PLAN] PASSED ({plan_path.name} validated, plan_mode={mode})")
        return 0

    raise ValueError(f"Unsupported manual stage: {stage}")


def _prerequisite_error(project: Path, stage: str) -> str | None:
    """Every stage except ENV requires the previous stage PASSED."""
    idx = STAGES.index(stage)
    if idx == 0:
        return None
    prev = STAGES[idx - 1]
    state = read_json(project / "work" / "state.json")
    status = None
    if isinstance(state, dict) and isinstance(state.get("stages"), dict):
        status = (state["stages"].get(prev) or {}).get("status")
    if status != "PASSED":
        return (f"stage {stage} requires {prev} PASSED first "
                f"(current: {status or 'PENDING'}); run the pipeline in order")
    return None


def run_stage(project: Path, stage: str, config_path: Path | None = None) -> int:
    if stage not in STAGES:
        raise ValueError(f"Unknown stage: {stage}")
    prereq = _prerequisite_error(project, stage)
    if prereq:
        update_state(project, stage, "BLOCKED", prereq)
        print(f"[{stage}] BLOCKED: {prereq}")
        return 1
    if stage == "ENV":
        return run_env(project, config_path=config_path)
    if stage == "MEDIA":
        return run_media(project, config_path=config_path)
    if stage == "FRAMES":
        return run_frames(project, config_path=config_path)
    if stage in ("ANALYSIS", "PLAN"):
        return _check_manual_stage(project, stage, config_path=config_path)
    if stage == "SUBTITLES":
        return run_subtitles(project, config_path=config_path)
    if stage == "RENDER":
        return run_render(project, config_path=config_path)
    if stage == "QC":
        return run_qc(project, config_path=config_path)
    if stage == "DELIVER":
        return run_deliver(project, config_path=config_path)
    raise ValueError(f"Unknown stage: {stage}")  # pragma: no cover


def print_status(project: Path) -> int:
    state = read_json(project / "work" / "state.json")
    if not state:
        print(f"No state.json found for project: {project}")
        return 0
    print(f"Project: {state.get('project', project.name)}")
    print(f"Updated: {state.get('updated_at', 'N/A')}")
    stages = state.get("stages") or {}
    for s in STAGES:
        info = stages.get(s) or {}
        st = info.get("status", "PENDING")
        note = info.get("note", "")
        suffix = f" — {note}" if note else ""
        print(f"  {s:<10} {st:<12}{suffix}")
    # V2 delivery validity: fingerprints + files + ffprobe + spec + dual.
    try:
        from fvs_safety import validate_delivery

        delivery = validate_delivery(project, read_only=True)
        verdict = "VALID" if delivery["valid"] else "STALE"
        print(f"  DELIVERY: {verdict}（config_fingerprint={delivery['current_fingerprint'][:16]}…）")
        for reason in delivery["reasons"]:
            print(f"    - 失效原因：{reason}")
    except Exception as exc:  # status must never crash on a broken project
        print(f"  DELIVERY: 无法检查（{type(exc).__name__}: {exc}）")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="FoodVideoStudio pipeline runner")
    sub = parser.add_subparsers(dest="command", required=True)

    p_stage = sub.add_parser("stage", help="Run a single workflow stage")
    p_stage.add_argument("stage_name", choices=STAGES)
    p_stage.add_argument("--project", required=True, help="Path to dish project directory")
    p_stage.add_argument("--config", type=Path, default=None, help="Optional config JSON path")

    p_run = sub.add_parser("run", help="Run a contiguous range of stages")
    p_run.add_argument("--project", required=True, help="Path to dish project directory")
    p_run.add_argument("--from", dest="start_stage", choices=STAGES, default="ENV")
    p_run.add_argument("--to", dest="end_stage", choices=STAGES, default="DELIVER")
    p_run.add_argument("--config", type=Path, default=None, help="Optional config JSON path")

    p_status = sub.add_parser("status", help="Show project stage status")
    p_status.add_argument("--project", required=True, help="Path to dish project directory")

    args = parser.parse_args()
    project = resolve_project(args.project)

    if args.command == "status":
        return print_status(project)

    if args.command == "stage":
        return run_stage(project, args.stage_name, config_path=args.config)

    i_start = STAGES.index(args.start_stage)
    i_end = STAGES.index(args.end_stage)
    if i_end < i_start:
        print(f"Invalid range: {args.start_stage} -> {args.end_stage}")
        return 1

    for stage in STAGES[i_start : i_end + 1]:
        rc = run_stage(project, stage, config_path=args.config)
        if rc != 0:
            print(f"[PIPELINE] Stopped at stage {stage} (exit={rc})")
            return rc

    print(f"[PIPELINE] Completed stages {args.start_stage} -> {args.end_stage}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

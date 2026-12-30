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
    locate_edit_plan,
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
    from generate_plan import find_copy_file, parse_copy

    copy_file = find_copy_file(project)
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
            # file must not fail the stage), but copy must exist and parse.
            if copy_texts is None:
                return _blocked(project, stage,
                                "plan_mode=rule requires copy.txt with exact ranges; "
                                "add it or switch plan_mode to model")
            update_state(project, "ANALYSIS", "PASSED",
                         "deterministic workflow (copy.txt fixed copy); visual analysis not required")
            print("[ANALYSIS] PASSED (deterministic copy.txt workflow)")
            return 0
        if not copy_texts:
            return _blocked(project, stage,
                            "plan_mode=model requires copy.txt with fixed copy lines first; "
                            "the model must not invent subtitle copy")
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
                if not copy_texts:
                    return _blocked(project, stage,
                                    "plan_mode=model requires copy.txt with fixed copy lines; "
                                    "the model must not invent subtitle copy")
                return _blocked(project, stage,
                                "plan_mode=model - inspect frames, then write "
                                "output/edit_plan.json (opening=first source, closing=last source, "
                                "process shots in filename order, every middle source at least once, clips 0.8-3.5s, subtitle_text "
                                "must match copy.txt exactly, total within target_duration_sec ±2s)")
            if copy_texts is None:
                return _blocked(project, stage,
                                "plan_mode=rule requires copy.txt; add fixed copy "
                                "or switch plan_mode to model")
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
        errors = validate_edit_plan(plan_data, project)
        if not errors and not generated:
            # Guardrails apply in both modes: an existing/hand-written plan
            # gets no free pass in rule mode either.
            bound_texts = [str(c.get("subtitle_text") or "").strip()
                           for c in plan_data.get("clips") or []
                           if isinstance(c, dict) and str(c.get("subtitle_text") or "").strip()]
            if mode == "model" and not copy_texts:
                return _blocked(project, stage,
                                "plan_mode=model requires copy.txt with fixed copy lines; "
                                "refusing to freeze model-invented subtitle copy")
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

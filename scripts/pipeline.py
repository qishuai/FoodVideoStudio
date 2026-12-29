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

from fvs_common import STAGES, read_json, resolve_project, update_state
from stage_deliver import run_deliver
from stage_env import run_env
from stage_frames import run_frames
from stage_media import run_media
from stage_qc import run_qc
from stage_render import run_render
from stage_subtitles import run_subtitles


def _check_manual_stage(project: Path, stage: str) -> int:
    if stage == "ANALYSIS":
        visual = project / "work" / "visual_analysis.json"
        if visual.exists():
            update_state(project, "ANALYSIS", "PASSED", "work/visual_analysis.json present")
            print("[ANALYSIS] PASSED (found work/visual_analysis.json)")
            return 0
        update_state(project, "ANALYSIS", "BLOCKED", "Awaiting work/visual_analysis.json from agent/human")
        print("[ANALYSIS] BLOCKED: create work/visual_analysis.json before proceeding")
        return 1

    if stage == "PLAN":
        out_plan = project / "output" / "edit_plan.json"
        draft_plan = project / "work" / "edit_plan.draft.json"
        if out_plan.exists() or draft_plan.exists():
            found = out_plan.name if out_plan.exists() else draft_plan.name
            update_state(project, "PLAN", "PASSED", f"{found} present")
            print(f"[PLAN] PASSED (found {found})")
            return 0
        update_state(project, "PLAN", "BLOCKED", "Awaiting edit_plan.json from agent/human")
        print("[PLAN] BLOCKED: create output/edit_plan.json or work/edit_plan.draft.json before proceeding")
        return 1

    raise ValueError(f"Unsupported manual stage: {stage}")


def run_stage(project: Path, stage: str, config_path: Path | None = None) -> int:
    if stage == "ENV":
        return run_env(project, config_path=config_path)
    if stage == "MEDIA":
        return run_media(project)
    if stage == "FRAMES":
        return run_frames(project, config_path=config_path)
    if stage in ("ANALYSIS", "PLAN"):
        return _check_manual_stage(project, stage)
    if stage == "SUBTITLES":
        return run_subtitles(project, config_path=config_path)
    if stage == "RENDER":
        return run_render(project, config_path=config_path)
    if stage == "QC":
        return run_qc(project, config_path=config_path)
    if stage == "DELIVER":
        return run_deliver(project)
    raise ValueError(f"Unknown stage: {stage}")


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

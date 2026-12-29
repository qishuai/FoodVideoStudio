#!/usr/bin/env python3
"""Stage 9 (DELIVER): Publish final.mp4, preview.jpg, and report.txt after QC passes."""
from __future__ import annotations

import argparse
import shutil
from pathlib import Path
from typing import Any

from fvs_common import (
    ensure_project_dirs,
    find_tool,
    read_json,
    resolve_project,
    run_cmd,
    update_state,
    utc_now_iso,
)


REQUIRED_OUTPUTS = [
    "final.mp4",
    "subtitles.srt",
    "edit_plan.json",
    "preview.jpg",
    "report.txt",
    "validation_report.json",
]


def _build_preview(ffmpeg: str, video_path: Path, out_path: Path, duration: float, log_file: Path) -> bool:
    if duration <= 0:
        return False
    # Pick 4 evenly spaced frames into a 2x2 grid preview.jpg
    vf = (
        f"fps={max(0.1, 4.0 / duration):.4f},"
        "scale=540:960:force_original_aspect_ratio=decrease,"
        "pad=540:960:(ow-iw)/2:(oh-ih)/2:color=black,"
        "tile=2x2:margin=8:padding=8:color=0x141414"
    )
    cmd = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(video_path),
        "-vf",
        vf,
        "-frames:v",
        "1",
        "-q:v",
        "3",
        str(out_path),
    ]
    res = run_cmd(cmd, log_file=log_file)
    return res.returncode == 0 and out_path.exists() and out_path.stat().st_size > 0


def run_deliver(project: Path) -> int:
    dirs = ensure_project_dirs(project)
    log_file = dirs["logs"] / "stage_deliver.log"
    update_state(project, "DELIVER", "RUNNING", "Publishing final deliverables")

    val_path = dirs["output"] / "validation_report.json"
    val = read_json(val_path)
    if not val or val.get("overall_status") != "PASSED":
        update_state(project, "DELIVER", "BLOCKED", "QC validation_report.json is missing or not PASSED")
        print("[DELIVER] BLOCKED: QC has not PASSED")
        return 1

    candidate = dirs["work"] / "rendered_candidate.mp4"
    if not candidate.exists() or candidate.stat().st_size == 0:
        update_state(project, "DELIVER", "FAILED", "work/rendered_candidate.mp4 missing or empty")
        print("[DELIVER] FAILED: rendered_candidate.mp4 missing")
        return 1

    # Promote edit_plan draft if output/edit_plan.json does not exist yet
    out_plan = dirs["output"] / "edit_plan.json"
    draft_plan = dirs["work"] / "edit_plan.draft.json"
    if not out_plan.exists() and draft_plan.exists():
        shutil.copy2(draft_plan, out_plan)

    final_mp4 = dirs["output"] / "final.mp4"
    shutil.copy2(candidate, final_mp4)

    ffmpeg = find_tool("ffmpeg")
    duration = float(val.get("duration_sec") or 0.0)
    preview_path = dirs["output"] / "preview.jpg"
    preview_ok = False
    if ffmpeg:
        preview_ok = _build_preview(ffmpeg, final_mp4, preview_path, duration, log_file=log_file)

    sub_review = read_json(dirs["work"] / "subtitle_review.json") or {}
    checks: list[dict[str, Any]] = val.get("checks") or []

    lines = [
        f"FoodVideoStudio Delivery Report",
        f"Project: {project.name}",
        f"Generated At: {utc_now_iso()}",
        f"Overall QC: {val.get('overall_status')}",
        f"Duration: {duration:.2f}s",
        f"Audio Stream Count: {val.get('audio_stream_count')}",
        f"Final Video Size: {final_mp4.stat().st_size} bytes",
        f"Subtitle Entries: {sub_review.get('entry_count', 'N/A')}",
        f"Subtitle Warnings: {sub_review.get('warning_count', 'N/A')}",
        "",
        "QC Checks:",
    ]
    for c in checks:
        req = "REQ" if c.get("required") else "OPT"
        lines.append(f"- [{c.get('status')}] ({req}) {c.get('name')}: {c.get('detail')}")

    lines.append("")
    lines.append("Deliverables:")
    missing: list[str] = []
    for name in REQUIRED_OUTPUTS:
        p = dirs["output"] / name
        if name == "report.txt":
            lines.append(f"- [OK] output/{name}")
            continue
        if p.exists() and p.stat().st_size > 0:
            lines.append(f"- [OK] output/{name} ({p.stat().st_size} bytes)")
        else:
            lines.append(f"- [MISSING] output/{name}")
            missing.append(name)

    report_path = dirs["output"] / "report.txt"
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    if not preview_ok or missing:
        msg = f"missing={missing}, preview_ok={preview_ok}"
        update_state(project, "DELIVER", "FAILED", msg)
        print(f"[DELIVER] FAILED ({msg})")
        return 1

    update_state(project, "DELIVER", "PASSED", "All required deliverables published")
    print(f"[DELIVER] PASSED: {final_mp4}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="FoodVideoStudio DELIVER stage")
    parser.add_argument("--project", required=True, help="Path to dish project directory")
    args = parser.parse_args()
    return run_deliver(resolve_project(args.project))


if __name__ == "__main__":
    raise SystemExit(main())

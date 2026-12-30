#!/usr/bin/env python3
"""Create a new dish project folder from the shared template (stdlib only)."""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "templates" / "TASK.template.md"


_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}


def slugify(name: str) -> str:
    name = re.sub(r"[\\/:*?\"<>|]+", "_", name.strip())
    name = re.sub(r"\s+", "_", name).strip("._ ")
    slug = name[:60].strip("._ ") or "new_dish"
    if slug.upper() in _RESERVED:
        slug += "_dish"
    return slug


def main() -> int:
    parser = argparse.ArgumentParser(description="Create a new FoodVideoStudio dish project")
    parser.add_argument("dish", help="Dish name, e.g. 蒜蓉虾 or garlic shrimp")
    parser.add_argument("--date", default=date.today().isoformat(), help="Project date YYYY-MM-DD")
    parser.add_argument("--audio", choices=["muted", "retain"], default=None,
                        help="Audio mode recorded in project.json (default: decide in TASK.md)")
    parser.add_argument("--duration", type=float, default=28.0, help="Target duration seconds")
    parser.add_argument("--plan-mode", choices=["rule", "model"], default="model",
                        help="model: agent aligns copy to actions, then freezes to rule (default); rule: fixed ranges from copy.txt")
    parser.add_argument("--export-mode", choices=["dual", "1080", "4k"], default="dual",
                        help="dual: 4K master + platform copy (default); 1080: platform only; 4k: master only")
    parser.add_argument("--grade", dest="grade_preset", choices=["off", "food", "light"],
                        default="off", help="Color grade preset applied at render (default off)")
    parser.add_argument("--subtitle", choices=["on", "off"], default="on",
                        help="Burn subtitles into the picture (default on; srt is always generated)")
    parser.add_argument("--subtitle-size", choices=["large", "medium", "small"],
                        default="medium", help="Burned subtitle size (default medium)")
    parser.add_argument("--title", default="",
                        help="Dish title burned over the opening shot (default none)")
    parser.add_argument("--platforms", default="",
                        help="Comma-separated publish platforms, e.g. 抖音,小红书,快手")
    args = parser.parse_args()
    dish = args.dish.strip()
    if not dish or any(ord(c) < 32 or ord(c) == 127 for c in dish):
        parser.error("dish name must be non-empty and contain no newline/control characters")
    if not math.isfinite(args.duration) or not (1.0 <= args.duration <= 600.0):
        parser.error(f"--duration must be a finite number in [1, 600], got {args.duration!r}")
    try:
        date.fromisoformat(args.date)
    except ValueError:
        parser.error(f"--date must be YYYY-MM-DD, got {args.date!r}")
    title_text = args.title.strip()
    if any(ord(c) < 32 or ord(c) == 127 for c in title_text):
        parser.error("--title must contain no newline/control characters")
    platforms = [p.strip() for p in args.platforms.split(",") if p.strip()]
    copy_template = ROOT / "templates" / "copy.template.txt"
    for template in (TEMPLATE, copy_template):
        if not template.is_file():
            raise SystemExit(f"Required template missing: {template}")

    projects_dir = ROOT / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    folder = projects_dir / f"{args.date}_{slugify(dish)}"
    if folder.exists():
        raise SystemExit(f"Project already exists: {folder}")
    # Build in a temp sibling and rename, so a failure never leaves a
    # half-created project that blocks re-running.
    tmp_folder = projects_dir / f".tmp_{folder.name}_{os.getpid()}"
    if tmp_folder.exists():
        raise SystemExit(f"Temp folder already exists: {tmp_folder}")
    try:
        for sub in ("input/original", "work/frames", "output", "logs"):
            (tmp_folder / sub).mkdir(parents=True, exist_ok=True)
        task = (
            TEMPLATE.read_text(encoding="utf-8")
            .replace("- 菜名：", f"- 菜名：{dish}")
            .replace("- 项目日期：", f"- 项目日期：{args.date}")
        )
        (tmp_folder / "TASK.md").write_text(task, encoding="utf-8")

        # Structured settings the pipeline reads directly (no TASK.md regex needed).
        settings = {
            "dish": dish,
            "date": args.date,
            "audio_mode": args.audio,
            "plan_mode": args.plan_mode,
            "target_duration_sec": args.duration,
            "allow_failed_media": [],
            "export_mode": args.export_mode,
            "grade_preset": args.grade_preset,
            "subtitle_enabled": args.subtitle == "on",
            "subtitle_size": args.subtitle_size,
            "title_text": title_text,
            "platforms": platforms,
        }
        (tmp_folder / "project.json").write_text(
            json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        shutil.copy2(copy_template, tmp_folder / "copy.txt")
        (tmp_folder / "input" / "original" / "请把本菜品原视频放在这里.txt").write_text(
            "把这道菜拍摄的原始视频全部放在这个文件夹里，不要混入其他菜的视频，不要删除或改名原视频。\n",
            encoding="utf-8",
        )
        tmp_folder.rename(folder)
    except BaseException:
        shutil.rmtree(tmp_folder, ignore_errors=True)
        raise
    print(f"Created: {folder}")
    print("Next: copy original videos into input/original, write fixed copy into copy.txt, then ask WorkBuddy to process this project.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

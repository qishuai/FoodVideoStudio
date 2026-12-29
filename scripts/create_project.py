#!/usr/bin/env python3
"""Create a new dish project folder from the shared template (Python standard library only)."""
from pathlib import Path
from datetime import date
import argparse, re, shutil

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "templates" / "TASK.template.md"

def slugify(name: str) -> str:
    name = re.sub(r"[\\/:*?\"<>|]+", "_", name.strip())
    name = re.sub(r"\s+", "_", name)
    return name[:60] or "new_dish"

def main():
    p = argparse.ArgumentParser(description="Create a new FoodVideoStudio dish project")
    p.add_argument("dish", help="Dish name, e.g. garlic shrimp")
    p.add_argument("--date", default=date.today().isoformat(), help="Project date YYYY-MM-DD")
    args = p.parse_args()
    folder = ROOT / "projects" / f"{args.date}_{slugify(args.dish)}"
    if folder.exists():
        raise SystemExit(f"Project already exists: {folder}")
    for sub in ("input/original", "work/frames", "output", "logs"):
        (folder / sub).mkdir(parents=True, exist_ok=True)
    task = TEMPLATE.read_text(encoding="utf-8").replace("- 菜名：", f"- 菜名：{args.dish}").replace("- 项目日期：", f"- 项目日期：{args.date}")
    (folder / "TASK.md").write_text(task, encoding="utf-8")
    print(f"Created: {folder}")
    print("Next: copy this dish's original videos into input/original, then ask WorkBuddy to process this project.")

if __name__ == "__main__":
    main()

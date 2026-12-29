#!/usr/bin/env python3
"""Small state tracker. It records status; it does NOT perform video editing or QC."""
from pathlib import Path
import argparse, json
from datetime import datetime, timezone

STAGES = ["ENV", "MEDIA", "FRAMES", "ANALYSIS", "PLAN", "SUBTITLES", "RENDER", "QC", "DELIVER"]
STATUSES = ["PENDING", "RUNNING", "PASSED", "FAILED", "BLOCKED", "NOT_VERIFIED"]

def main():
    p = argparse.ArgumentParser()
    p.add_argument("project", help="Path to a project folder")
    p.add_argument("stage", choices=STAGES)
    p.add_argument("status", choices=STATUSES)
    p.add_argument("--note", default="")
    a = p.parse_args()
    project = Path(a.project).resolve()
    work = project / "work"
    logs = project / "logs"
    work.mkdir(parents=True, exist_ok=True)
    logs.mkdir(parents=True, exist_ok=True)
    state_path = work / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {
        "project": project.name, "stages": {s: {"status": "PENDING"} for s in STAGES}
    }
    state["stages"][a.stage] = {"status": a.status, "note": a.note, "updated_at": datetime.now(timezone.utc).isoformat()}
    state["updated_at"] = datetime.now(timezone.utc).isoformat()
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    with (logs / "stage_log.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"stage": a.stage, "status": a.status, "note": a.note, "time": state["updated_at"]}, ensure_ascii=False) + "\n")
    print(f"{a.stage} -> {a.status}")

if __name__ == "__main__":
    main()

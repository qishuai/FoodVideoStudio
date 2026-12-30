#!/usr/bin/env python3
"""Clean regenerable intermediate files of one dish project.

Dry-run by default; pass --apply to actually delete. Never touches
input/original, output deliverables, TASK.md or project.json.
    python scripts/cleanup_project.py --project projects/<dish> [--apply]
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fvs_common import is_link as _is_link, resolve_project, update_state  # noqa: E402

# Regenerable intermediates: frames, QC frames, candidate, contact sheets.
TARGETS = [
    "work/frames",
    "work/qc_frames",
    "work/analysis_sheets",
    "work/contact_sheet.jpg",
    "work/rendered_candidate.mp4",
]


def _safe_target(project: Path, rel: str) -> Path:
    """Resolve a cleanup target, refusing links and anything outside work/."""
    work = (project / "work").resolve()
    path = project / rel
    # Reject a link at the target or any component below the project root.
    cursor = project
    for part in Path(rel).parts:
        cursor = cursor / part
        if _is_link(cursor):
            raise ValueError(f"refusing to delete through link/junction: {cursor}")
    resolved = path.resolve()
    if resolved != work and work not in resolved.parents:
        raise ValueError(f"refusing to delete outside project work dir: {resolved}")
    return path


def _size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def main() -> int:
    parser = argparse.ArgumentParser(description="Clean regenerable intermediates of a dish project")
    parser.add_argument("--project", required=True)
    parser.add_argument("--apply", action="store_true", help="Actually delete (default: dry-run)")
    args = parser.parse_args()
    project = resolve_project(args.project)
    if not ((project / "project.json").is_file() or (project / "TASK.md").is_file()):
        print(f"ERROR: {project} has no project.json/TASK.md marker; refusing cleanup")
        return 1
    print(f"Project: {project}")
    total = 0
    deleted: list[str] = []
    for rel in TARGETS:
        path = project / rel
        if not path.exists() and not _is_link(path):
            continue
        try:
            path = _safe_target(project, rel)
        except ValueError as exc:
            print(f"ERROR: {exc}")
            return 1
        size = _size(path)
        total += size
        print(f"{'DELETE' if args.apply else 'would delete'} {path.resolve()} ({size / 1e6:.1f} MB)")
        if args.apply:
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
            deleted.append(rel)
    print(f"Total {'freed' if args.apply else 'reclaimable'}: {total / 1e6:.1f} MB")
    if args.apply and deleted:
        # update_state invalidates every downstream stage, so a single call
        # on the earliest affected stage is sufficient (and avoids repeated
        # log entries / redundant state rewrites).
        if "work/frames" in deleted:
            update_state(project, "FRAMES", "PENDING", "frames cleaned by cleanup_project")
        elif "work/rendered_candidate.mp4" in deleted or "work/qc_frames" in deleted:
            update_state(project, "RENDER", "PENDING",
                         "candidate/qc frames cleaned by cleanup_project")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

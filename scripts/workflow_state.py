#!/usr/bin/env python3
"""Record a stage status manually. Thin wrapper over fvs_common.update_state
(single source of truth for state.json + stage_log.jsonl)."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fvs_common import STAGES, STATUSES, resolve_project, update_state  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Manually record a workflow stage status")
    parser.add_argument("project", help="Path to a project folder")
    parser.add_argument("stage", choices=STAGES)
    parser.add_argument("status", choices=STATUSES)
    parser.add_argument("--note", default="")
    parser.add_argument("--force", action="store_true",
                        help="Required to manually mark a stage PASSED")
    args = parser.parse_args()
    if args.status == "PASSED" and not args.force:
        parser.error("manually marking PASSED requires --force and a --note explaining the evidence")
    if args.status == "PASSED" and not args.note.strip():
        parser.error("manually marking PASSED requires a non-empty --note")
    update_state(resolve_project(args.project), args.stage, args.status, args.note)
    print(f"{args.stage} -> {args.status}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

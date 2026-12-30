#!/usr/bin/env python3
"""Stage 6 (SUBTITLES): Validate subtitle_evidence.json and generate/verify subtitles.srt."""
from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from fvs_common import (
    EVIDENCE_TYPES,
    ensure_project_dirs,
    load_config,
    locate_edit_plan,
    parse_srt,
    plan_bound_subtitles,
    read_json,
    read_json_checked,
    render_srt,
    resolve_project,
    resolve_srt_path,
    safe_float,
    sha256_file,
    update_state,
    utc_now_iso,
    validate_edit_plan,
    write_json,
)


def _extract_entries(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for key in ("items", "subtitles", "entries"):
            if isinstance(raw.get(key), list):
                return raw[key]
    raise ValueError("subtitle_evidence.json must be a JSON array or an object with 'items'/'subtitles'")


def run_subtitles(project: Path, config_path: Path | None = None) -> int:
    cfg = load_config(config_path)
    sub_cfg = cfg.get("subtitle", {})
    max_lines = int(sub_cfg.get("max_lines", 1))
    max_chars = int(sub_cfg.get("max_chars_per_line", 16))
    med_thresh = float(sub_cfg.get("medium_confidence_threshold", 0.60))
    high_thresh = float(sub_cfg.get("high_confidence_threshold", 0.85))
    evidence_required = bool(sub_cfg.get("evidence_required", True))

    dirs = ensure_project_dirs(project)
    update_state(project, "SUBTITLES", "RUNNING", "Validating subtitle evidence and generating SRT")

    evidence_path = dirs["work"] / "subtitle_evidence.json"

    def backup_evidence(keep: int = 5) -> None:
        if evidence_path.exists():
            stamp = utc_now_iso().replace(":", "").replace("-", "").replace(".", "")
            backup = evidence_path.with_name(f"subtitle_evidence.backup-{stamp}.json")
            backup.write_bytes(evidence_path.read_bytes())
        backups = sorted(
            evidence_path.parent.glob("subtitle_evidence.backup-*.json"),
            key=lambda p: p.name,
        )
        for old in backups[:-keep]:
            old.unlink(missing_ok=True)

    def fail(detail: str) -> int:
        update_state(project, "SUBTITLES", "FAILED", detail)
        print(f"[SUBTITLES] FAILED: {detail}")
        return 1

    # Plan-bound subtitles (fixed copy attached to clips) win, but only
    # after proving the plan's copy is exactly the user's copy.txt copy.
    # USER evidence is never synthesized for unverified plan text.
    plan_path = locate_edit_plan(project)
    plan = None
    if plan_path:
        plan, plan_err = read_json_checked(plan_path)
        if plan_err:
            return fail(plan_err)
        plan_errors = validate_edit_plan(plan, project)
        if plan_errors:
            return fail("invalid edit_plan.json: " + "; ".join(plan_errors[:8]))
    if isinstance(plan, dict):
        sub_plan = plan.get("subtitles") or {}
        if sub_plan.get("enabled") is False:
            backup_evidence()
            write_json(evidence_path, [])
            srt_path = resolve_srt_path(project, plan)
            srt_path.parent.mkdir(parents=True, exist_ok=True)
            srt_path.write_text("", encoding="utf-8")
            write_json(dirs["work"] / "subtitle_review.json", {
                "reviewed_at": utc_now_iso(), "status": "PASSED",
                "note": "subtitles disabled in edit_plan", "entry_count": 0,
                "blocking_count": 0, "warning_count": 0,
                "blocking_issues": [], "warnings": [],
                "srt_output": str(srt_path), "srt_sha256": sha256_file(srt_path),
            })
            update_state(project, "SUBTITLES", "PASSED", "subtitles disabled in edit_plan")
            print("[SUBTITLES] PASSED (subtitles disabled in edit_plan)")
            return 0
        from generate_plan import find_copy_file, parse_copy

        bound = plan_bound_subtitles(plan)
        copy_file = find_copy_file(project)
        copy_texts: list[str] | None = None
        if copy_file:
            try:
                copy_texts = [e["text"].strip()
                              for e in parse_copy(copy_file.read_text(encoding="utf-8-sig"))
                              if e["text"].strip()]
            except (OSError, ValueError) as exc:
                return fail(f"invalid {copy_file.name}: {exc}")
        clip_texts = [str(c.get("subtitle_text") or "").strip()
                      for c in plan.get("clips") or []
                      if isinstance(c, dict) and str(c.get("subtitle_text") or "").strip()]
        if bound:
            if copy_texts is None:
                return fail("plan carries subtitle_text but copy.txt is missing; "
                            "refusing to synthesize USER evidence")
            if clip_texts != copy_texts:
                return fail("plan subtitle_text does not match copy.txt fixed copy; "
                            "re-run PLAN instead of editing subtitles by hand")
            entries = [
                {
                    "text": e["text"],
                    "start": e["start"],
                    "end": e["end"],
                    "confidence": 1.0,
                    "needs_user_confirmation": False,
                    "evidence": [{"type": "USER", "source": f"copy.txt fixed copy bound to {e['source']}"}],
                }
                for e in bound
            ]
            backup_evidence()
            write_json(evidence_path, entries)
        else:
            if copy_texts:
                return fail("copy.txt has fixed copy but the plan binds no "
                            "subtitle_text; re-run PLAN")
            # No bound subtitles: stale evidence must not resurrect old
            # subtitles. Archive it and record an explicit empty set.
            backup_evidence()
            write_json(evidence_path, [])
    if not evidence_path.exists():
        update_state(project, "SUBTITLES", "BLOCKED", "Missing work/subtitle_evidence.json")
        print("[SUBTITLES] BLOCKED: missing work/subtitle_evidence.json")
        return 1

    try:
        raw = read_json(evidence_path)
        entries = _extract_entries(raw)
    except Exception as exc:
        update_state(project, "SUBTITLES", "FAILED", f"Invalid subtitle_evidence.json: {exc}")
        print(f"[SUBTITLES] FAILED: {exc}")
        return 1

    blocking_issues: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    cleaned: list[dict[str, Any]] = []

    prev_end = -1.0
    for idx, item in enumerate(entries, start=1):
        if not isinstance(item, dict):
            blocking_issues.append({"index": idx, "code": "INVALID_ENTRY", "message": "Entry is not an object"})
            continue

        text = str(item.get("text", "")).strip()
        start = safe_float(item.get("start"))
        end = safe_float(item.get("end"))
        confidence = safe_float(item.get("confidence"))
        needs_confirm = bool(item.get("needs_user_confirmation", False))
        evidence = item.get("evidence")

        if not text:
            blocking_issues.append({"index": idx, "code": "EMPTY_TEXT", "message": "Subtitle text is empty"})
        if start is None or end is None:
            blocking_issues.append({"index": idx, "code": "INVALID_TIME", "message": "Missing start or end time"})
            continue
        if start < 0 or end <= start:
            blocking_issues.append(
                {"index": idx, "code": "BAD_DURATION", "message": f"Invalid time range {start} -> {end}"}
            )
        if prev_end >= 0 and start < prev_end - 0.001:
            blocking_issues.append(
                {
                    "index": idx,
                    "code": "OVERLAP_OR_ORDER",
                    "message": f"Start {start:.3f} precedes previous end {prev_end:.3f}",
                }
            )
        prev_end = max(prev_end, end)

        lines = text.splitlines()
        if len(lines) > max_lines:
            warnings.append(
                {
                    "index": idx,
                    "code": "TOO_MANY_LINES",
                    "message": f"{len(lines)} lines exceeds max_lines={max_lines}",
                    "text": text,
                }
            )
        for ln in lines:
            if len(ln.strip()) > max_chars:
                warnings.append(
                    {
                        "index": idx,
                        "code": "LINE_TOO_LONG",
                        "message": f"Line length {len(ln.strip())} exceeds max_chars_per_line={max_chars}",
                        "text": ln.strip(),
                    }
                )

        if needs_confirm:
            blocking_issues.append(
                {
                    "index": idx,
                    "code": "NEEDS_USER_CONFIRMATION",
                    "message": "Entry requires user confirmation before publishing",
                    "text": text,
                }
            )

        if evidence_required:
            if not isinstance(evidence, list) or len(evidence) == 0:
                blocking_issues.append(
                    {"index": idx, "code": "MISSING_EVIDENCE", "message": "No evidence items provided", "text": text}
                )
            else:
                non_inference = 0
                for ev in evidence:
                    if not isinstance(ev, dict):
                        blocking_issues.append(
                            {"index": idx, "code": "INVALID_EVIDENCE", "message": "Evidence item is not an object"}
                        )
                        continue
                    ev_type = str(ev.get("type", "")).upper()
                    if ev_type not in EVIDENCE_TYPES:
                        blocking_issues.append(
                            {
                                "index": idx,
                                "code": "UNKNOWN_EVIDENCE_TYPE",
                                "message": f"Unknown evidence type: {ev_type!r}",
                            }
                        )
                    elif ev_type != "INFERENCE":
                        non_inference += 1
                    if not str(ev.get("source", "")).strip():
                        warnings.append(
                            {
                                "index": idx,
                                "code": "MISSING_EVIDENCE_SOURCE",
                                "message": f"Evidence ({ev_type}) missing source",
                            }
                        )
                if non_inference == 0:
                    blocking_issues.append(
                        {
                            "index": idx,
                            "code": "INFERENCE_ONLY",
                            "message": "Subtitle relies solely on INFERENCE; confirm with user or remove",
                            "text": text,
                        }
                    )

        if confidence is None:
            warnings.append({"index": idx, "code": "MISSING_CONFIDENCE", "message": "Confidence score not recorded"})
        elif confidence < 0 or confidence > 1:
            blocking_issues.append(
                {"index": idx, "code": "INVALID_CONFIDENCE",
                 "message": f"Confidence {confidence} outside [0, 1]", "text": text})
        elif confidence < med_thresh:
            blocking_issues.append(
                {
                    "index": idx,
                    "code": "LOW_CONFIDENCE",
                    "message": f"Confidence {confidence:.2f} < {med_thresh:.2f}",
                    "text": text,
                }
            )
        elif confidence < high_thresh:
            warnings.append(
                {
                    "index": idx,
                    "code": "MEDIUM_CONFIDENCE",
                    "message": f"Confidence {confidence:.2f} in review range [{med_thresh:.2f}, {high_thresh:.2f})",
                    "text": text,
                }
            )

        cleaned.append({"start": round(start, 3), "end": round(end, 3), "text": text})

    srt_path = resolve_srt_path(project, plan)
    srt_roundtrip_error: str | None = None
    passed = len(blocking_issues) == 0

    if passed:
        srt_text = render_srt(cleaned)
        srt_path.parent.mkdir(parents=True, exist_ok=True)
        srt_path.write_text(srt_text, encoding="utf-8")
        try:
            parsed = parse_srt(srt_text)
            if len(parsed) != len(cleaned):
                srt_roundtrip_error = f"SRT roundtrip count mismatch: {len(parsed)} != {len(cleaned)}"
                passed = False
        except Exception as exc:
            srt_roundtrip_error = str(exc)
            passed = False

    review = {
        "reviewed_at": utc_now_iso(),
        "status": "PASSED" if passed else "FAILED",
        "evidence_file": str(evidence_path),
        "srt_output": str(srt_path) if passed else None,
        "entry_count": len(entries),
        "blocking_count": len(blocking_issues),
        "warning_count": len(warnings),
        "blocking_issues": blocking_issues,
        "warnings": warnings,
        "srt_roundtrip_error": srt_roundtrip_error,
        "evidence_sha256": sha256_file(evidence_path),
        "srt_sha256": sha256_file(srt_path) if passed else None,
    }
    write_json(dirs["work"] / "subtitle_review.json", review)

    if passed:
        note = f"entries={len(cleaned)}, warnings={len(warnings)}"
        update_state(project, "SUBTITLES", "PASSED", note)
        print(f"[SUBTITLES] PASSED ({note})")
        return 0

    if srt_path.exists():
        srt_path.unlink()  # never leave a stale SRT for RENDER to burn
    note = f"blocking={len(blocking_issues)}, warnings={len(warnings)}"
    update_state(project, "SUBTITLES", "FAILED", note)
    print(f"[SUBTITLES] FAILED ({note}); see work/subtitle_review.json")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="FoodVideoStudio SUBTITLES stage")
    parser.add_argument("--project", required=True, help="Path to dish project directory")
    parser.add_argument("--config", type=Path, default=None, help="Optional config JSON path")
    args = parser.parse_args()
    return run_subtitles(resolve_project(args.project), config_path=args.config)


if __name__ == "__main__":
    raise SystemExit(main())

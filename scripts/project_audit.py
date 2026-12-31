#!/usr/bin/env python3
"""V2 project audit: material isolation / filename anomalies / config
fingerprint / delivery validity for one or all projects.

Read-only by default. Never deletes, renames, overwrites or merges footage.

  python scripts/project_audit.py --project projects/<dish>
  python scripts/project_audit.py --all --log
  python scripts/project_audit.py --all --fix --log

--fix  only invalidates a stale DELIVER PASSED state: state.json is backed up
       to work/backups/, DELIVER becomes STALE with explicit reasons,
       output/STALE_WARNING.txt is written and logs/delivery_validation.jsonl
       gets an audit record. Footage and finals are left untouched.
--log  saves the diagnosis JSON to logs/v2_audit_<timestamp>.json.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from fvs_common import ROOT, resolve_project, utc_now_iso  # noqa: E402
from fvs_safety import audit_project, invalidate_delivery, validate_delivery  # noqa: E402


def _print_report(report: dict[str, Any]) -> None:
    print("=" * 72)
    print(f"项目：{report['project']}  ({report['path']})")
    materials = report.get("materials") or {}
    print(f"素材：{materials.get('count', 0)} 个")
    anomalies = materials.get("filename_anomalies") or []
    if anomalies:
        print(f"  文件名异常 {len(anomalies)} 个（只记录，不改磁盘文件）：")
        for item in anomalies:
            notes = "；".join(item.get("notes") or [])
            print(f"    - {item.get('filename')} → 规范化名称 {item.get('normalized_name')}"
                  + (f"（{notes}）" if notes else ""))
    iso = materials.get("isolation_errors") or []
    if iso:
        print("  素材隔离错误：")
        for err in iso:
            print(f"    - {err}")
    iso_warn = materials.get("isolation_warnings") or []
    if iso_warn:
        print(f"  素材隔离警告 {len(iso_warn)} 条（不阻断，但需人工确认）：")
        for warning in iso_warn:
            print(f"    - {warning}")
    dups = materials.get("cross_project_duplicates") or []
    if dups:
        print(f"  跨项目重复素材警告 {len(dups)} 条（不自动删除，请人工确认）：")
        for dup in dups:
            print(f"    - {dup.get('file')} == {dup.get('other_project')}/{dup.get('other_file')} "
                  f"(SHA256 {str(dup.get('sha256'))[:16]}…)")
    print(f"配置指纹：{report.get('config_fingerprint')}")
    delivery = report.get("delivery") or {}
    verdict = "有效" if delivery.get("valid") else "已失效"
    print(f"交付校验：{verdict}（export_mode={delivery.get('mode')}，"
          f"交付记录={'有' if delivery.get('manifest_present') else '无'}）")
    for i, reason in enumerate(delivery.get("reasons") or [], start=1):
        print(f"    {i}. {reason}")
    for warning in delivery.get("warnings") or []:
        print(f"    ! 警告：{warning}")
    stage = report.get("state_deliver")
    if isinstance(stage, dict):
        print(f"state.json DELIVER：{stage.get('status')} — {stage.get('note', '')}")
    else:
        print("state.json DELIVER：（无状态文件）")
    print(f"STALE_WARNING.txt：{'存在' if report.get('stale_warning_present') else '不存在'}")


def _fix_project(project: Path, config_path: Path | None, auditor: str = "project_audit") -> dict[str, Any]:
    """Invalidate stale DELIVER PASSED state if validation fails (backed up)."""
    report = audit_project(project, projects_dir=project.parent, config_path=config_path)
    stage = report.get("state_deliver")
    if report["delivery"]["valid"]:
        return {"project": project.name, "action": "none", "detail": "交付仍然有效"}
    if not (isinstance(stage, dict) and str(stage.get("status") or "") == "PASSED"):
        return {"project": project.name, "action": "none",
                "detail": f"DELIVER 不是 PASSED（当前 {stage.get('status') if isinstance(stage, dict) else '无'}），无需失效"}
    result = validate_delivery(project, config_path=config_path, read_only=True)
    inv = invalidate_delivery(project, validation=result, auditor=auditor)
    return {"project": project.name, "action": "invalidated", **inv}


def _write_audit_log(project: Path, report: dict[str, Any]) -> Path:
    logs = project / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = logs / f"v2_audit_{stamp}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description="FoodVideoStudio V2 project audit")
    parser.add_argument("--project", action="append", default=[],
                        help="Project directory (repeatable)")
    parser.add_argument("--all", action="store_true", help="Audit every project under projects/")
    parser.add_argument("--config", type=Path, default=None, help="Optional config JSON path")
    parser.add_argument("--fix", action="store_true",
                        help="Invalidate stale DELIVER PASSED state (state backed up first)")
    parser.add_argument("--log", action="store_true",
                        help="Save diagnosis JSON into <project>/logs/v2_audit_<ts>.json")
    args = parser.parse_args()

    targets: list[Path] = []
    if args.all:
        projects_dir = ROOT / "projects"
        if projects_dir.is_dir():
            for entry in sorted(projects_dir.iterdir(), key=lambda p: p.name):
                if entry.is_dir() and not entry.name.startswith((".", "_")):
                    targets.append(entry.resolve())
    for raw in args.project:
        targets.append(resolve_project(raw))
    if not targets:
        print("没有指定项目：用 --project <目录> 或 --all")
        return 1

    summaries: list[dict[str, Any]] = []
    for project in targets:
        report = audit_project(project, projects_dir=project.parent, config_path=args.config)
        _print_report(report)
        entry: dict[str, Any] = {"project": project.name, "valid": report["delivery"]["valid"]}
        if args.log:
            entry["audit_log"] = str(_write_audit_log(project, report))
            print(f"诊断已写入：{entry['audit_log']}")
        if args.fix:
            fixed = _fix_project(project, args.config)
            entry["fix"] = fixed
            if fixed.get("action") == "invalidated":
                print(f"已失效旧交付（state 备份 {fixed.get('backup')}）："
                      + "；".join(fixed.get("reasons") or []))
            else:
                print(f"未修改交付状态：{fixed.get('detail')}")
        summaries.append(entry)
    print("=" * 72)
    print(f"审计完成：{len(summaries)} 个项目；时间 {utc_now_iso()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

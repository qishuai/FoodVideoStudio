#!/usr/bin/env python3
"""V2 data-safety layer (stdlib only).

Covers four things, all without touching/deleting original footage:
1. Material isolation: SHA-256 manifest per project, cross-project duplicate
   warning (never auto-deletes), symlink/junction escape detection.
2. Filename normalisation: full-width characters, spaces, duplicated numeric
   prefixes (``01_01＿成品展示.mp4``) mapped to unique sequential names while
   the original filename stays recorded verbatim. Files are never renamed here.
3. Config fingerprint: one SHA-256 over every input that can change the
   delivered video (materials, edit plan, copy/subtitles, colour grade, audio,
   resolution, fps, export mode, render parameters, render config sections).
4. Delivery validation: delivered files must exist, be FFprobe-readable,
   match the current configuration and (for dual) include both exports; any
   mismatch returns explicit reasons and can invalidate stale delivery state
   with a state.json backup, STALE_WARNING.txt and an audit log entry.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import unicodedata
from typing import Any

from fvs_common import (
    copy_file_sha256,
    detect_audio_mode,
    export_canvas,
    export_mode,
    export_profile,
    grade_preset_name,
    grade_preset_params,
    is_link,
    list_input_videos,
    load_config,
    locate_edit_plan,
    parse_fraction,
    probe_media,
    read_json,
    read_project_settings,
    resolve_srt_path,
    safe_int,
    scaled_bitrates,
    sha256_file,
    update_state,
    utc_now_iso,
    write_json,
)

SAFETY_VERSION = "2.0"
MATERIALS_MANIFEST = "materials_manifest.json"
DELIVERY_MANIFEST = "delivery_manifest.json"
STALE_WARNING = "STALE_WARNING.txt"
DELIVERY_LOG = "delivery_validation.jsonl"

# ---------------------------------------------------------------------------
# 1. Filename normalisation (logical only; disk files are never renamed here)
# ---------------------------------------------------------------------------

# Leading numeric prefix: "01_", "1-", "02、", "3 步..." (after NFKC).
_NUM_PREFIX_RE = re.compile(r"^\s*(\d{1,3})(?:[\s_\-、]+)(.+)$")


def _nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


def _clean_body(body: str) -> str:
    """Normalise separators inside a filename body (spaces → '_', collapse)."""
    body = re.sub(r"[\s\u3000]+", "_", body.strip())
    body = re.sub(r"_+", "_", body)
    return body.strip("._- ")


def split_media_name(name: str) -> dict[str, Any]:
    """Parse a filename into (numbers, body, ext) after NFKC cleanup.

    ``numbers`` holds every leading numeric prefix that was peeled off, so
    ``01_01＿成品展示.mp4`` yields numbers=[1, 1], body='成品展示', ext='.mp4'.
    Pure punctuation/empty remainders never get treated as a prefix.
    """
    original = Path(name).name
    normalized_full = _nfkc(original)
    notes: list[str] = []
    if normalized_full != original:
        notes.append("全角字符转半角")
    stem, ext = os.path.splitext(normalized_full)
    numbers: list[int] = []
    rest = stem
    while True:
        m = _NUM_PREFIX_RE.match(rest)
        if not m:
            break
        candidate = m.group(2)
        if not candidate.strip(" ._\u3000"):
            break
        numbers.append(int(m.group(1)))
        rest = candidate
    body = _clean_body(rest)
    if not body:
        body = _clean_body(stem) or stem
    if rest != body:
        if re.search(r"[\s\u3000]", rest):
            notes.append("空格转下划线")
        elif re.search(r"_{2,}", rest):
            notes.append("合并多余下划线")
    return {"original": original, "numbers": numbers,
            "prefix": numbers[0] if numbers else None,
            "body": body, "ext": ext, "notes": notes}


def normalize_media_name(name: str) -> dict[str, Any]:
    """Single-file normalised name (no project-wide renumbering)."""
    info = split_media_name(name)
    prefix = info["prefix"]
    normalized = (f"{prefix:02d}_{info['body']}" if prefix is not None
                  else info["body"]) + info["ext"]
    notes = list(info["notes"])
    if len(info["numbers"]) > 1:
        notes.append("去除重复编号")
    changed = normalized != info["original"]
    if changed and not notes:
        notes = ["文件名规范化"]
    return {"original_name": info["original"], "normalized_name": normalized,
            "changed": changed, "notes": notes}


def material_sort_key(name: str) -> tuple[int, str]:
    """Sort key driven by the first numeric prefix (NFKC aware)."""
    info = split_media_name(name)
    prefix = info["prefix"]
    return (prefix if prefix is not None else 9999, _nfkc(name).lower())


def build_material_index(names: list[str]) -> list[dict[str, Any]]:
    """Canonical index for a project's material names.

    Numbers are re-assigned 01..N in sorted order so duplicate/double numbers
    can never survive; colliding bodies get a deterministic ``_2``/``_3``
    suffix. ``original_name`` keeps the on-disk filename verbatim.
    """
    ordered = sorted(names, key=material_sort_key)
    used: set[str] = set()
    index: list[dict[str, Any]] = []
    for i, name in enumerate(ordered, start=1):
        info = split_media_name(name)
        base = f"{i:02d}_{info['body']}"
        candidate = base + info["ext"]
        n = 2
        suffix_note = ""
        while candidate.lower() in used:
            candidate = f"{base}_{n}{info['ext']}"
            suffix_note = f"重名去重→{n}"
            n += 1
        used.add(candidate.lower())
        notes = list(info["notes"])
        if len(info["numbers"]) > 1:
            notes.append("去除重复编号 " + "_".join(f"{x:02d}" for x in info["numbers"])
                         + f"→{i:02d}")
        elif info["prefix"] is not None and info["prefix"] != i:
            notes.append(f"编号重排 {info['prefix']:02d}→{i:02d}")
        if suffix_note:
            notes.append(suffix_note)
        index.append({
            "original_name": name,
            "normalized_name": candidate,
            "body": info["body"],
            "ext": info["ext"],
            "changed": candidate != name,
            "notes": notes,
        })
    return index


def resolve_source_reference(ref: str, index: list[dict[str, Any]]) -> str | None:
    """Map a copy.txt/plan reference (old or normalised name) to a real file.

    Exact match first, then NFKC-normalised name, then unique body match.
    Returns the actual on-disk filename or None.
    """
    ref_text = str(ref or "").strip()
    if not ref_text:
        return None
    for item in index:
        if item["original_name"] == ref_text:
            return item["original_name"]
    ref_norm = _nfkc(ref_text).lower()
    for item in index:
        if str(item["normalized_name"]).lower() == ref_norm:
            return item["original_name"]
    info = split_media_name(ref_text)
    key = (info["body"].lower(), info["ext"].lower())
    matches = [item["original_name"] for item in index
               if (str(item["body"]).lower(), str(item["ext"]).lower()) == key]
    if len(matches) == 1:
        return matches[0]
    return None

# ---------------------------------------------------------------------------
# 2. Material manifest + isolation / duplicate checks
# ---------------------------------------------------------------------------


def _hash_records(project: Path, videos: list[Path]) -> list[dict[str, Any]]:
    """SHA-256 per video (always recomputed).

    size/mtime are recorded for diagnostics only and are NEVER trusted as a
    content identity: a replacement with the same size and mtime (copy2,
    archive restore, same-second re-export) must still change the digest.
    """
    records: list[dict[str, Any]] = []
    for path in videos:
        try:
            st = path.stat()
            size, mtime = st.st_size, st.st_mtime_ns
        except OSError:
            size, mtime = 0, 0
        sha = sha256_file(path) or ""
        records.append({"filename": path.name, "sha256": sha,
                        "size_bytes": size, "mtime_ns": mtime})
    return records


def _resolve_projects_dir(project: Path, projects_dir: Path | None) -> Path | None:
    if projects_dir is not None:
        pdir = Path(projects_dir)
    elif project.parent.name == "projects":
        pdir = project.parent
    else:
        pdir = None
    return pdir if pdir is not None and pdir.is_dir() else None


def _other_project_hardlink(project: Path, video: Path,
                            projects_dir: Path | None) -> tuple[str, str] | None:
    """Find an identical inode (same dev+ino) in another project's materials."""
    try:
        st = os.lstat(video)
        dev, ino = int(getattr(st, "st_dev", 0)), int(getattr(st, "st_ino", 0))
    except OSError:
        return None
    if not ino:
        return None
    pdir = _resolve_projects_dir(project, projects_dir)
    if pdir is None:
        return None
    try:
        me = project.resolve()
    except OSError:
        me = project
    for other in sorted(pdir.iterdir(), key=lambda p: p.name):
        if not other.is_dir() or other.name.startswith((".", "_")):
            continue
        try:
            if other.resolve() == me:
                continue
        except OSError:
            continue
        for path in list_input_videos(other):
            try:
                st2 = os.lstat(path)
            except OSError:
                continue
            if (int(getattr(st2, "st_dev", 0)) == dev
                    and int(getattr(st2, "st_ino", 0)) == ino):
                return other.name, path.name
    return None


def _material_isolation_report(project: Path, projects_dir: Path | None = None
                               ) -> tuple[list[str], list[str]]:
    """(errors, warnings) for material isolation of one project.

    Errors block MEDIA/delivery: symlink/junction, path escape, or a hard link
    shared with another project. Warnings are unverified hard-link cases that
    cannot be resolved safely; they are never silently treated as safe.
    """
    errors: list[str] = []
    warnings: list[str] = []
    project = Path(project)
    original = project / "input" / "original"
    # Check link-ness BEFORE is_dir(): a broken link/junction must not read as
    # "no materials found => safe".
    if is_link(original):
        try:
            target = original.resolve()
        except OSError:
            target = original
        errors.append(
            f"input/original 是链接/联接，指向项目外目录 {target}；"
            "禁止跨项目静默引用素材")
        return errors, warnings
    if not original.is_dir():
        return errors, warnings
    try:
        project_root = project.resolve()
    except OSError:
        return [f"项目路径无法解析：{project}"], warnings

    videos = list_input_videos(project)
    # (dev, ino) -> count inside this project, used to avoid false alarms when
    # every hard link of a file lives legitimately inside the same project.
    inode_counts: dict[tuple[int, int], int] = {}
    for video in videos:
        if is_link(video):
            continue
        try:
            st = os.lstat(video)
        except OSError:
            continue
        ident = (int(getattr(st, "st_dev", 0)), int(getattr(st, "st_ino", 0)))
        if ident[1]:
            inode_counts[ident] = inode_counts.get(ident, 0) + 1

    for video in videos:
        if is_link(video):
            errors.append(f"素材 {video.name} 是链接/联接；禁止引用项目外文件")
            continue
        try:
            resolved = video.resolve()
        except OSError:
            errors.append(f"素材 {video.name} 路径无法解析")
            continue
        if project_root not in resolved.parents:
            errors.append(f"素材 {video.name} 指向项目目录之外：{resolved}")
            continue
        try:
            st = os.lstat(video)
        except OSError:
            warnings.append(f"素材 {video.name} 无法检查硬链接状态（stat 失败）")
            continue
        nlink = int(getattr(st, "st_nlink", 1) or 1)
        if nlink <= 1:
            continue
        dev = int(getattr(st, "st_dev", 0))
        ino = int(getattr(st, "st_ino", 0))
        if not ino:
            warnings.append(
                f"素材 {video.name} 有 {nlink} 个硬链接，但当前平台无法读取 inode，"
                "无法确认其他链接是否在项目外，请人工确认")
            continue
        inside = inode_counts.get((dev, ino), 1)
        if inside >= nlink:
            # Every hard link of this inode lives inside this project.
            continue
        other = _other_project_hardlink(project, video, projects_dir)
        if other is not None:
            other_project, other_file = other
            errors.append(
                f"素材 {video.name} 与项目 {other_project} 的素材 {other_file} "
                "是同一硬链接（跨项目引用）；禁止跨项目共享素材 inode")
        else:
            warnings.append(
                f"素材 {video.name} 有 {nlink} 个硬链接（项目内可见 {inside} 个），"
                "其余链接位置无法确认；不能静默判定为安全，请人工确认")
    return errors, warnings


def project_material_isolation_errors(project: Path,
                                      projects_dir: Path | None = None) -> list[str]:
    """Blocking isolation errors when input/original references files outside."""
    errors, _warnings = _material_isolation_report(project, projects_dir)
    return errors


def project_material_isolation_warnings(project: Path,
                                        projects_dir: Path | None = None) -> list[str]:
    """Unverified hard-link situations that are warned, not silently passed."""
    _errors, warnings = _material_isolation_report(project, projects_dir)
    return warnings


def find_cross_project_duplicates(project: Path, projects_dir: Path | None = None,
                                  records: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Identical-bytes materials living in another project (warning only).

    Read-only: never deletes, moves or merges anything. Other files are
    pre-filtered by size so unrelated GBs are never hashed.
    """
    project = Path(project)
    if records is None:
        records = _hash_records(project, list_input_videos(project))
    mine = {r["sha256"]: r["filename"] for r in records if r.get("sha256")}
    if not mine:
        return []
    if projects_dir is not None:
        pdir: Path | None = Path(projects_dir)
    elif project.parent.name == "projects":
        pdir = project.parent
    else:
        pdir = None
    if pdir is None or not pdir.is_dir():
        return []
    my_sizes = {r["size_bytes"] for r in records if r.get("sha256")}
    try:
        me = project.resolve()
    except OSError:
        me = project
    duplicates: list[dict[str, Any]] = []
    for other in sorted(pdir.iterdir(), key=lambda p: p.name):
        if not other.is_dir() or other.name.startswith((".", "_")):
            continue
        try:
            if other.resolve() == me:
                continue
        except OSError:
            continue
        for path in list_input_videos(other):
            try:
                if path.stat().st_size not in my_sizes:
                    continue
            except OSError:
                continue
            sha = sha256_file(path)
            if sha and sha in mine:
                duplicates.append({
                    "sha256": sha,
                    "file": mine[sha],
                    "other_project": other.name,
                    "other_file": path.name,
                })
    return duplicates


def build_material_manifest(project: Path, write: bool = True,
                            projects_dir: Path | None = None,
                            check_duplicates: bool = True) -> dict[str, Any]:
    """Material manifest bound to one project: SHA-256 + canonical names."""
    project = Path(project)
    videos = list_input_videos(project)
    index = build_material_index([v.name for v in videos])
    by_name = {item["original_name"]: item for item in index}
    hashed = _hash_records(project, videos)
    files: list[dict[str, Any]] = []
    for rec in hashed:
        item = by_name.get(rec["filename"], {})
        files.append({
            "filename": rec["filename"],
            "project": project.name,
            "sha256": rec["sha256"],
            "size_bytes": rec["size_bytes"],
            "mtime_ns": rec["mtime_ns"],
            "original_name": rec["filename"],
            "normalized_name": item.get("normalized_name", rec["filename"]),
            "name_changed": bool(item.get("changed")),
            "name_notes": list(item.get("notes") or []),
        })
    isolation_errors, isolation_warnings = _material_isolation_report(project, projects_dir)
    if check_duplicates:
        duplicates = find_cross_project_duplicates(project, projects_dir, records=hashed)
    else:
        # keep previously detected warnings when only refreshing the hash cache
        previous = read_json(project / "work" / MATERIALS_MANIFEST, {})
        duplicates = (previous.get("cross_project_duplicates")
                      if isinstance(previous, dict)
                      and isinstance(previous.get("cross_project_duplicates"), list)
                      else [])
    manifest = {
        "version": SAFETY_VERSION,
        "project": project.name,
        "generated_at": utc_now_iso(),
        "files": files,
        "isolation_errors": isolation_errors,
        "isolation_warnings": isolation_warnings,
        "cross_project_duplicates": duplicates,
    }
    if write:
        try:
            write_json(project / "work" / MATERIALS_MANIFEST, manifest)
        except OSError:
            pass
    return manifest


def duplicate_warning_texts(duplicates: list[dict[str, Any]]) -> list[str]:
    """Human-readable duplicate-material warnings (Chinese)."""
    warnings: list[str] = []
    for dup in duplicates or []:
        if not isinstance(dup, dict):
            continue
        warnings.append(
            f"素材 {dup.get('file')} 与项目 {dup.get('other_project')} 的 "
            f"{dup.get('other_file')} 内容完全相同（SHA256 {str(dup.get('sha256'))[:12]}…）；"
            "请确认不是误传了别的菜品的素材（不会自动删除）")
    return warnings


def manifest_warning_texts(manifest: dict[str, Any]) -> list[str]:
    """All non-blocking material warnings (isolation warnings + duplicates)."""
    warnings: list[str] = []
    if isinstance(manifest, dict):
        warnings.extend(str(w) for w in (manifest.get("isolation_warnings") or []))
        warnings.extend(duplicate_warning_texts(
            manifest.get("cross_project_duplicates") or []))
    return warnings

# ---------------------------------------------------------------------------
# 3. Config fingerprint
# ---------------------------------------------------------------------------

COMPONENT_LABELS = {
    "materials": "素材 SHA256",
    "edit_plan": "剪辑计划 edit_plan.json",
    "copy": "固定文案 copy.txt",
    "subtitles": "字幕配置/字幕文件",
    "color_grade": "调色参数",
    "audio": "音频配置",
    "output": "输出规格/导出模式",
    "render": "渲染参数",
    "config": "渲染配置 config",
}


def _canonical_digest(obj: Any) -> str:
    payload = json.dumps(obj, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def compute_config_fingerprint(project: Path, config_path: Path | None = None,
                               cfg: dict[str, Any] | None = None,
                               write_manifest: bool = False) -> dict[str, Any]:
    """Fingerprint every setting that can change the delivered video.

    Returns {"fingerprint": sha256hex, "components": {name: {digest, ...}}}.
    """
    project = Path(project)
    cfg = dict(cfg) if isinstance(cfg, dict) else load_config(config_path)
    settings = read_project_settings(project)
    plan_path = locate_edit_plan(project)
    plan_raw = read_json(plan_path, {}) if plan_path else {}
    plan: dict[str, Any] = plan_raw if isinstance(plan_raw, dict) else {}
    out_cfg = plan.get("output") if isinstance(plan.get("output"), dict) else {}
    video_cfg = cfg.get("video") if isinstance(cfg.get("video"), dict) else {}
    audio_cfg = cfg.get("audio") if isinstance(cfg.get("audio"), dict) else {}

    manifest = build_material_manifest(project, write=write_manifest,
                                       check_duplicates=False)
    materials = [[f["filename"], f["sha256"]] for f in manifest["files"]]

    plan_sha = sha256_file(plan_path) if plan_path else None
    copy_sha = copy_file_sha256(project)
    srt_path = resolve_srt_path(project, plan)
    srt_sha = sha256_file(srt_path)
    sub_plan = plan.get("subtitles") if isinstance(plan.get("subtitles"), dict) else {}
    subtitle_enabled = bool(settings.get("subtitle_enabled", True))
    burn_in = bool(sub_plan.get("enabled", True) and sub_plan.get("burn_in", True)
                   and subtitle_enabled)
    subtitle_size = str(settings.get("subtitle_size") or "").strip().lower() or None
    title_text = str(settings.get("title_text") or "").strip()

    try:
        preset_name = grade_preset_name(settings)
        preset_params = grade_preset_params(preset_name)
    except ValueError:
        preset_name, preset_params = "invalid", {}
    plan_grade = plan.get("color_grade") if isinstance(plan.get("color_grade"), dict) else {}
    clip_grades = [[i, c.get("color_grade")] for i, c in enumerate(plan.get("clips") or [])
                   if isinstance(c, dict) and c.get("color_grade") is not None]

    try:
        muted, _audio_src = detect_audio_mode(project, cfg, plan)
        audio_mode = "muted" if muted else "retain"
    except Exception:
        audio_mode = "unknown"
    loudnorm = audio_cfg.get("loudnorm") if isinstance(audio_cfg.get("loudnorm"), dict) else {}
    audio_summary = {
        "audio_mode": audio_mode,
        "codec": audio_cfg.get("codec"),
        "bitrate": audio_cfg.get("bitrate"),
        "sample_rate": audio_cfg.get("sample_rate"),
        "loudnorm": loudnorm,
    }

    try:
        mode = export_mode(settings)
    except ValueError:
        mode = "invalid"
    platform = export_profile(cfg, "platform")
    master = export_profile(cfg, "master")
    canvas = export_canvas(cfg, settings) if mode != "invalid" else None
    if canvas is not None:
        width, height = int(canvas[0]), int(canvas[1])
    else:
        width = int(safe_int(out_cfg.get("width", video_cfg.get("width", 2160)), 2160) or 2160)
        height = int(safe_int(out_cfg.get("height", video_cfg.get("height", 3840)), 3840) or 3840)
    fps = int(safe_int(out_cfg.get("fps", video_cfg.get("fps", 30)), 30) or 30)
    crf = int(safe_int(out_cfg.get("crf", video_cfg.get("crf", 18)), 18) or 18)
    hw_quality = int(safe_int(out_cfg.get("hw_quality", video_cfg.get("hw_quality", 18)), 18) or 18)
    preset = str(out_cfg.get("preset", video_cfg.get("preset", "medium")))
    pix_fmt = str(video_cfg.get("pixel_format", "yuv420p"))
    try:
        maxrate, minrate = scaled_bitrates(cfg, width, height)
    except Exception:
        maxrate, minrate = 0.0, 0.0
    env = read_json(project / "work" / "environment.json", {})
    encoder = ""
    if isinstance(env, dict):
        encoder = str(env.get("preferred_h264_encoder") or "")
    render_summary = {
        "width": width, "height": height, "fps": fps,
        "crf": crf, "hw_quality": hw_quality, "preset": preset, "pix_fmt": pix_fmt,
        "encoder": encoder,
        "maxrate_mbps": round(float(maxrate), 3),
        "minrate_mbps": round(float(minrate), 3),
    }
    quality_cfg = cfg.get("quality") if isinstance(cfg.get("quality"), dict) else {}
    config_summary = {
        "video": video_cfg,
        "audio": audio_cfg,
        "subtitle": cfg.get("subtitle"),
        "export": cfg.get("export"),
        "quality_min_bitrate_mbps": quality_cfg.get("min_bitrate_mbps"),
    }
    output_summary = {
        "export_mode": mode, "width": width, "height": height, "fps": fps,
        "master": master, "platform": platform,
    }
    subtitle_summary = {
        "srt_sha256": srt_sha, "burn_in": burn_in,
        "subtitle_enabled": subtitle_enabled, "subtitle_size": subtitle_size,
        "title_text": title_text,
    }
    grade_summary = {
        "preset": preset_name, "preset_params": preset_params,
        "plan_color_grade": plan_grade, "clip_color_grades": clip_grades,
    }
    components: dict[str, dict[str, Any]] = {}

    def add(name: str, digest_obj: Any, **summary: Any) -> None:
        comp: dict[str, Any] = {"digest": _canonical_digest(digest_obj)}
        comp.update(summary)
        components[name] = comp

    add("materials", materials, count=len(materials), files=materials)
    add("edit_plan", plan_sha, sha256=plan_sha)
    add("copy", copy_sha, sha256=copy_sha)
    add("subtitles", subtitle_summary, **subtitle_summary)
    add("color_grade", grade_summary, **grade_summary)
    add("audio", audio_summary, **audio_summary)
    add("output", output_summary, **output_summary)
    add("render", render_summary, **render_summary)
    add("config", config_summary)
    fingerprint = _canonical_digest({k: v["digest"] for k, v in sorted(components.items())})
    return {"fingerprint": fingerprint, "components": components}


def fingerprint_components_diff(old: Any, new: Any) -> list[str]:
    """Human-readable list of fingerprint components that changed."""
    if not isinstance(old, dict) or not isinstance(new, dict):
        return ["交付记录缺少指纹明细，无法定位变化项"]
    reasons: list[str] = []
    for name in sorted(set(old) | set(new)):
        o = old.get(name) if isinstance(old.get(name), dict) else {}
        n = new.get(name) if isinstance(new.get(name), dict) else {}
        if o.get("digest") and o.get("digest") == n.get("digest"):
            continue
        label = COMPONENT_LABELS.get(name, name)
        detail = ""
        if name == "materials":
            def _as_map(comp: dict[str, Any]) -> dict[str, Any]:
                out: dict[str, Any] = {}
                for item in comp.get("files") or []:
                    if isinstance(item, (list, tuple)) and len(item) == 2:
                        out[str(item[0])] = item[1]
                return out
            old_files, new_files = _as_map(o), _as_map(n)
            changed = sorted(k for k in set(old_files) | set(new_files)
                             if old_files.get(k) != new_files.get(k))
            if changed:
                detail = "（" + "、".join(changed[:5]) + ("…" if len(changed) > 5 else "") + "）"
        elif name == "color_grade":
            detail = f"（grade_preset {o.get('preset', '?')} → {n.get('preset', '?')}）"
        elif name == "audio":
            detail = f"（audio_mode {o.get('audio_mode', '?')} → {n.get('audio_mode', '?')}）"
        elif name == "output":
            detail = (f"（export_mode {o.get('export_mode', '?')} → {n.get('export_mode', '?')}，"
                      f"{o.get('width')}x{o.get('height')} → {n.get('width')}x{n.get('height')}）")
        elif name == "subtitles":
            detail = f"（burn_in {o.get('burn_in', '?')} → {n.get('burn_in', '?')}）"
        reasons.append(f"{label}已变化{detail}")
    if not reasons:
        reasons.append("配置指纹不一致")
    return reasons

# ---------------------------------------------------------------------------
# 4. Delivery validation / invalidation
# ---------------------------------------------------------------------------


def delivery_output_plan(mode: str, cfg: dict[str, Any],
                         candidate_size: tuple[int, int] | None = None
                         ) -> list[dict[str, Any]]:
    """Single source of truth for which files DELIVER publishes.

    Mirrors the real publish rules (shared by stage_deliver and validation):
    - 4k: only final_4k.mp4, candidate must be the exact master size (never
      upscale a smaller candidate into a fake 4K).
    - 1080: only final.mp4; downscale when candidate is bigger than platform,
      otherwise copy candidate as-is (never upscale).
    - dual: candidate bigger than platform -> final_4k.mp4 (candidate copy) +
      final.mp4 (platform downscale); candidate not bigger -> only final.mp4
      copy (legacy 1080 candidate; no fake 4K upscale).
    candidate_size=None keeps the conservative legacy requirement (both files
    for dual) when size information is unavailable.
    """
    master = export_profile(cfg, "master")
    platform = export_profile(cfg, "platform")
    mw, mh = int(master["width"]), int(master["height"])
    pw, ph = int(platform["width"]), int(platform["height"])
    cw = ch = None
    if candidate_size is not None:
        try:
            cw, ch = int(candidate_size[0]), int(candidate_size[1])
        except (TypeError, ValueError, IndexError):
            cw = ch = None
    if cw is not None and (cw <= 0 or ch <= 0):
        cw = ch = None
    if mode == "4k":
        if cw is not None and (cw, ch) != (mw, mh):
            raise ValueError(
                f"export_mode=4k requires a master-size candidate {mw}x{mh}, "
                f"got {cw}x{ch}; re-render instead of upscaling")
        return [{"name": "final_4k.mp4", "kind": "master",
                 "width": mw, "height": mh, "action": "copy"}]
    if mode == "1080":
        if cw is not None and cw > pw and ch > ph:
            return [{"name": "final.mp4", "kind": "platform",
                     "width": pw, "height": ph, "action": "downscale"}]
        if cw is not None:
            return [{"name": "final.mp4", "kind": "platform",
                     "width": cw, "height": ch, "action": "copy"}]
        return [{"name": "final.mp4", "kind": "platform",
                 "width": pw, "height": ph, "action": "downscale-or-copy"}]
    # dual
    if cw is None:
        return [
            {"name": "final_4k.mp4", "kind": "master",
             "width": mw, "height": mh, "action": "copy"},
            {"name": "final.mp4", "kind": "platform",
             "width": pw, "height": ph, "action": "downscale"},
        ]
    if cw > pw and ch > ph:
        return [
            {"name": "final_4k.mp4", "kind": "master",
             "width": cw, "height": ch, "action": "copy"},
            {"name": "final.mp4", "kind": "platform",
             "width": pw, "height": ph, "action": "downscale"},
        ]
    return [{"name": "final.mp4", "kind": "platform",
             "width": cw, "height": ch, "action": "copy"}]


def expected_delivery_files(mode: str, cfg: dict[str, Any],
                            candidate_size: tuple[int, int] | None = None
                            ) -> list[dict[str, Any]]:
    """Backwards-compatible alias for delivery_output_plan."""
    return delivery_output_plan(mode, cfg, candidate_size)


def _primary_video_stream(streams: list[dict[str, Any]]) -> dict[str, Any] | None:
    videos = [s for s in streams
              if isinstance(s, dict) and s.get("codec_type") == "video"
              and not (s.get("disposition") or {}).get("attached_pic")]
    if not videos:
        return None
    return max(videos, key=lambda s: (safe_int(s.get("width")) or 0)
               * (safe_int(s.get("height")) or 0))


def _fps_of(stream: dict[str, Any] | None) -> float | None:
    if not isinstance(stream, dict):
        return None
    return (parse_fraction(stream.get("avg_frame_rate"))
            or parse_fraction(stream.get("r_frame_rate")))


def infer_candidate_size(project: Path, cfg: dict[str, Any],
                         manifest: dict[str, Any] | None = None,
                         explicit: tuple[int, int] | None = None
                         ) -> tuple[int, int] | None:
    """Best-effort candidate size from trusted project artefacts."""
    if explicit is not None:
        try:
            w, h = int(explicit[0]), int(explicit[1])
            if w > 0 and h > 0:
                return w, h
        except (TypeError, ValueError, IndexError):
            pass
    meta = read_json(project / "work" / "render_meta.json", {})
    if isinstance(meta, dict):
        w, h = safe_int(meta.get("width")), safe_int(meta.get("height"))
        if w and h and w > 0 and h > 0:
            return int(w), int(h)
    candidate = project / "work" / "rendered_candidate.mp4"
    if candidate.is_file():
        probe, err = probe_media(candidate, config=cfg)
        if not err and isinstance(probe, dict):
            v_stream = _primary_video_stream(probe.get("streams") or [])
            if v_stream:
                w, h = safe_int(v_stream.get("width")), safe_int(v_stream.get("height"))
                if w and h and w > 0 and h > 0:
                    return int(w), int(h)
    if isinstance(manifest, dict):
        cand = manifest.get("candidate")
        if isinstance(cand, dict):
            w, h = safe_int(cand.get("width")), safe_int(cand.get("height"))
            if w and h and w > 0 and h > 0:
                return int(w), int(h)
        files = manifest.get("files") if isinstance(manifest.get("files"), dict) else {}
        for name in ("final_4k.mp4", "final.mp4"):
            rec = files.get(name)
            if isinstance(rec, dict):
                w, h = safe_int(rec.get("width")), safe_int(rec.get("height"))
                if w and h and w > 0 and h > 0:
                    return int(w), int(h)
    return None


def validate_output_artifacts(cfg: dict[str, Any],
                              specs: list[dict[str, Any]],
                              file_paths: dict[str, Path],
                              fps_expected: float,
                              audio_mode: str,
                              manifest_files: dict[str, Any] | None = None,
                              mode: str | None = None,
                              ) -> tuple[list[dict[str, Any]], list[str], dict[str, Any]]:
    """Validate output files (published or temp) against expected specs.

    Shared by DELIVER pre-publish self-check and validate_delivery so both use
    the same checks: existence, non-empty, SHA-256 vs delivery record,
    FFprobe-readable video stream, resolution, fps, audio policy.
    """
    checks: list[dict[str, Any]] = []
    reasons: list[str] = []
    files: dict[str, Any] = {}

    def record(name: str, ok: bool, detail: str) -> bool:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        if not ok:
            reasons.append(detail)
        return bool(ok)

    for spec in specs:
        name = spec["name"]
        exp_w, exp_h = int(spec["width"]), int(spec["height"])
        role = "4K 母版" if spec["kind"] == "master" else "平台版"
        path = file_paths.get(name)
        if path is None or not path.is_file():
            extra = ("；dual 必须同时存在 final_4k.mp4 与 final.mp4"
                     if mode == "dual" and len(specs) > 1 else "")
            record(f"file_exists:{name}", False,
                   f"缺少必需成片 output/{name}（{role} {exp_w}x{exp_h}，"
                   f"export_mode={mode}{extra}）")
            continue
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        if size <= 0:
            record(f"file_exists:{name}", False, f"output/{name} 是空文件（0 字节）")
            continue
        record(f"file_exists:{name}", True, f"output/{name} 存在（{size} 字节）")

        actual_sha: str | None = None
        if manifest_files is not None:
            rec = manifest_files.get(name) if isinstance(manifest_files, dict) else None
            recorded_sha = rec.get("sha256") if isinstance(rec, dict) else None
            recorded_size = safe_int(rec.get("size_bytes")) if isinstance(rec, dict) else None
            if not recorded_sha:
                record(f"file_sha256:{name}", False,
                       f"交付记录中没有 output/{name} 的 SHA256，无法确认文件未被替换")
            elif recorded_size is not None and recorded_size != size:
                # Metadata already proves the file changed; skip the expensive
                # hash but never treat it as valid.
                record(f"file_sha256:{name}", False,
                       f"output/{name} 大小与交付记录不一致（记录 {recorded_size} 字节，"
                       f"实际 {size} 字节）；未再计算完整 SHA256，文件已变化/被替换")
            else:
                actual_sha = sha256_file(path)
                if recorded_sha != actual_sha:
                    record(f"file_sha256:{name}", False,
                           f"output/{name} 内容与交付记录不一致（SHA256 变化，文件被替换或改动过）")
                else:
                    record(f"file_sha256:{name}", True, "文件 SHA256 与交付记录一致")
        else:
            actual_sha = sha256_file(path)

        probe, err = probe_media(path, config=cfg)
        if err or not isinstance(probe, dict):
            record(f"ffprobe:{name}", False,
                   f"output/{name} 无法被 FFprobe 读取（文件损坏或不是有效视频）：{str(err)[:160]}")
            continue
        streams = probe.get("streams") or []
        v_stream = _primary_video_stream(streams)
        a_streams = [s for s in streams
                     if isinstance(s, dict) and s.get("codec_type") == "audio"]
        if v_stream is None:
            record(f"ffprobe:{name}", False, f"output/{name} 没有视频流")
            continue
        w = safe_int(v_stream.get("width")) or 0
        h = safe_int(v_stream.get("height")) or 0
        if (w, h) != (exp_w, exp_h):
            record(f"spec_resolution:{name}", False,
                   f"output/{name} 分辨率 {w}x{h} 与当前配置 {exp_w}x{exp_h} 不一致"
                   f"（export_mode={mode}）")
        else:
            record(f"spec_resolution:{name}", True, f"{w}x{h} 符合当前配置")
        fps_val = _fps_of(v_stream)
        if fps_expected:
            if fps_val is None:
                record(f"spec_fps:{name}", False,
                       f"output/{name} 无法读取帧率（ffprobe 未返回 avg_frame_rate/r_frame_rate）")
            elif abs(float(fps_val) - fps_expected) > 0.01:
                record(f"spec_fps:{name}", False,
                       f"output/{name} 帧率 {fps_val} 与当前配置 {fps_expected:g} 不一致")
            else:
                record(f"spec_fps:{name}", True, f"帧率 {fps_val} 符合当前配置")
        else:
            record(f"spec_fps:{name}", True, f"帧率 {fps_val}（未配置期望帧率）")
        if audio_mode == "muted":
            if a_streams:
                record(f"spec_audio:{name}", False,
                       f"output/{name} 含 {len(a_streams)} 条音轨，但 audio_mode=muted 要求无音轨")
            else:
                record(f"spec_audio:{name}", True, "无音轨，符合 muted")
        elif audio_mode == "retain":
            if not a_streams:
                record(f"spec_audio:{name}", False,
                       f"output/{name} 没有音轨，但 audio_mode=retain 要求保留原声")
            else:
                record(f"spec_audio:{name}", True, f"音轨 {len(a_streams)} 条，符合 retain")
        files[name] = {
            "sha256": actual_sha, "size_bytes": size,
            "width": w, "height": h, "fps": fps_val,
            "audio_stream_count": len(a_streams),
        }
    return checks, reasons, files


def validate_delivery(project: Path, config_path: Path | None = None,
                      cfg: dict[str, Any] | None = None,
                      fp: dict[str, Any] | None = None,
                      read_only: bool = False,
                      candidate_size: tuple[int, int] | None = None,
                      projects_dir: Path | None = None) -> dict[str, Any]:
    """Validate that the delivered files are still valid for current settings.

    Checks: material isolation, delivery manifest present, config fingerprint
    matches, required outputs per unified delivery plan exist and are
    non-empty, match recorded SHA-256, are FFprobe-readable, match configured
    resolution/fps/audio policy. dual requires BOTH exports only when the
    candidate is bigger than the platform canvas (real dual); a legacy 1080
    candidate validates as final.mp4 only.

    read_only=True never writes into the project (no materials_manifest,
    state, warning or log updates). It is used by desktop list refresh and
    `pipeline status`.
    """
    project = Path(project)
    cfg = dict(cfg) if isinstance(cfg, dict) else load_config(config_path)
    output_dir = project / "output"
    reasons: list[str] = []
    checks: list[dict[str, Any]] = []
    warnings: list[str] = []

    def record(name: str, ok: bool, detail: str) -> bool:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        if not ok:
            reasons.append(detail)
        return bool(ok)

    settings = read_project_settings(project)
    mode: str | None
    try:
        mode = export_mode(settings)
    except ValueError as exc:
        mode = None
        record("export_mode", False, f"project.json 导出模式非法：{exc}")

    # Material isolation must be checked at delivery validation too: a
    # project whose materials escape the project (symlink/junction/cross-
    # project hard link/outside path) can never be a valid delivery, even if
    # the old delivery manifest/fingerprint still matches.
    try:
        iso_errors, iso_warnings = _material_isolation_report(project, projects_dir)
    except Exception as exc:  # pragma: no cover - defensive
        iso_errors, iso_warnings = [f"素材隔离检查异常：{type(exc).__name__}: {exc}"], []
    warnings.extend(iso_warnings)
    record("material_isolation", not iso_errors,
           "素材隔离检查通过" if not iso_errors
           else "素材隔离检查未通过：" + "；".join(iso_errors))

    current_fp = fp or compute_config_fingerprint(
        project, cfg=cfg, write_manifest=not read_only)
    manifest_path = output_dir / DELIVERY_MANIFEST
    manifest = read_json(manifest_path, None)
    manifest_ok = isinstance(manifest, dict)
    if not manifest_ok:
        record("delivery_manifest", False,
               "缺少交付记录 output/delivery_manifest.json（旧版本交付或未通过 V2 交付，"
               "无法证明成片与当前配置一致；需要重跑 RENDER→QC→DELIVER）")
    else:
        recorded_fp = str(manifest.get("config_fingerprint") or "")
        if recorded_fp != current_fp["fingerprint"]:
            diffs = fingerprint_components_diff(manifest.get("components"),
                                                current_fp["components"])
            record("config_fingerprint", False,
                   "配置指纹不一致（成片对应的配置已改变）：" + "；".join(diffs))
        else:
            record("config_fingerprint", True, "成片配置指纹与当前配置一致")

    result: dict[str, Any] = {
        "valid": False,
        "reasons": reasons,
        "warnings": warnings,
        "checks": checks,
        "mode": mode,
        "expected_files": [],
        "candidate_size": None,
        "current_fingerprint": current_fp["fingerprint"],
        "recorded_fingerprint": (manifest.get("config_fingerprint")
                                 if manifest_ok else None),
        "manifest_present": manifest_ok,
        "files": {},
        "read_only": bool(read_only),
    }
    if mode is None:
        return result

    cand_size = infer_candidate_size(
        project, cfg, manifest if manifest_ok else None, candidate_size)
    result["candidate_size"] = list(cand_size) if cand_size else None
    try:
        specs = delivery_output_plan(mode, cfg, cand_size)
    except ValueError as exc:
        record("delivery_spec", False, str(exc))
        return result
    result["expected_files"] = [spec["name"] for spec in specs]
    expected_names = {spec["name"] for spec in specs}
    size_text = f"，候选片 {cand_size[0]}x{cand_size[1]}" if cand_size else ""
    for extra_name in ("final_4k.mp4", "final.mp4"):
        if extra_name not in expected_names and (output_dir / extra_name).is_file():
            record(f"unexpected_final:{extra_name}", False,
                   f"output/{extra_name} 不应出现在当前交付中（export_mode={mode}"
                   f"{size_text}），请重跑 DELIVER 清理")

    audio_mode = str((current_fp["components"].get("audio") or {}).get("audio_mode") or "")
    fps_expected = float((current_fp["components"].get("output") or {}).get("fps") or 0)
    manifest_files = (manifest.get("files")
                      if manifest_ok and isinstance(manifest.get("files"), dict) else None)
    file_paths = {spec["name"]: output_dir / spec["name"] for spec in specs}
    artifact_checks, artifact_reasons, files = validate_output_artifacts(
        cfg, specs, file_paths, fps_expected, audio_mode,
        manifest_files=manifest_files, mode=mode)
    checks.extend(artifact_checks)
    reasons.extend(artifact_reasons)
    result["files"] = files
    result["valid"] = not reasons
    return result


def record_delivery_manifest(project: Path, cfg: dict[str, Any],
                             fingerprint: dict[str, Any] | None = None,
                             mode: str | None = None,
                             candidate_size: tuple[int, int] | None = None
                             ) -> dict[str, Any]:
    """Write output/delivery_manifest.json tying delivered files to config."""
    project = Path(project)
    fp = fingerprint or compute_config_fingerprint(project, cfg=cfg)
    if mode is None:
        mode = export_mode(read_project_settings(project))
    specs = delivery_output_plan(mode, cfg, candidate_size)
    files: dict[str, Any] = {}
    for spec in specs:
        path = project / "output" / spec["name"]
        if not path.is_file():
            continue
        try:
            st = path.stat()
            size, mtime = st.st_size, st.st_mtime_ns
        except OSError:
            size, mtime = 0, 0
        info: dict[str, Any] = {
            "sha256": sha256_file(path),
            "size_bytes": size,
            "mtime_ns": mtime,
        }
        probe, _ = probe_media(path, config=cfg)
        if isinstance(probe, dict):
            streams = probe.get("streams") or []
            v_stream = _primary_video_stream(streams)
            if v_stream:
                info["width"] = safe_int(v_stream.get("width"))
                info["height"] = safe_int(v_stream.get("height"))
                info["fps"] = _fps_of(v_stream)
            info["audio_stream_count"] = len(
                [s for s in streams if isinstance(s, dict)
                 and s.get("codec_type") == "audio"])
        files[spec["name"]] = info
    manifest = {
        "manifest_version": SAFETY_VERSION,
        "project": project.name,
        "delivered_at": utc_now_iso(),
        "export_mode": mode,
        "config_fingerprint": fp["fingerprint"],
        "components": fp["components"],
        "candidate": ({"width": int(candidate_size[0]), "height": int(candidate_size[1])}
                      if candidate_size else None),
        "files": files,
    }
    write_json(project / "output" / DELIVERY_MANIFEST, manifest)
    return manifest


def _backup_file(project: Path, path: Path, tag: str) -> str | None:
    if not path.is_file():
        return None
    backups = project / "work" / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = backups / f"{path.stem}_{tag}_{stamp}{path.suffix}"
    n = 2
    while target.exists():
        target = backups / f"{path.stem}_{tag}_{stamp}_{n}{path.suffix}"
        n += 1
    shutil.copy2(path, target)
    return str(target)


def invalidate_delivery(project: Path, validation: dict[str, Any] | None = None,
                        auditor: str = "fvs-safety",
                        config_path: Path | None = None) -> dict[str, Any]:
    """Mark an invalid delivery stale WITHOUT touching footage/finals.

    state.json is backed up first; DELIVER becomes STALE with explicit
    reasons; output/STALE_WARNING.txt lists every reason; an append-only
    record goes to logs/delivery_validation.jsonl.
    """
    project = Path(project)
    result = validation or validate_delivery(
        project, config_path=config_path, read_only=True)
    if result.get("valid"):
        return {"invalidated": False, "reasons": [], "backup": None}
    reasons = list(result.get("reasons") or [])
    summary = "；".join(reasons)
    backup = _backup_file(project, project / "work" / "state.json", "before-stale")
    update_state(project, "DELIVER", "STALE", "旧成片失效：" + summary[:900])
    warning = project / "output" / STALE_WARNING
    warning.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "警告：当前交付状态已失效，output/ 下的旧成片不要发布。",
        f"失效原因（共 {len(reasons)} 项）：",
    ]
    lines += [f"  {i}. {r}" for i, r in enumerate(reasons, start=1)]
    lines += [
        f"当前配置指纹：{result.get('current_fingerprint')}",
        "成片记录指纹：" + (str(result.get("recorded_fingerprint"))
                          if result.get("recorded_fingerprint") else "无（缺少交付记录）"),
        f"检查时间：{utc_now_iso()}",
        "处理：确认设置/素材/文案后按 ENV→MEDIA→FRAMES→ANALYSIS→PLAN→SUBTITLES→"
        "RENDER→QC→DELIVER 重跑，新成片通过 QC 并重新交付后才会清除本警告。",
    ]
    warning.write_text("\n".join(lines) + "\n", encoding="utf-8")
    record = {
        "time": utc_now_iso(),
        "action": "invalidated_delivery",
        "auditor": auditor,
        "reasons": reasons,
        "state_backup": backup,
        "current_fingerprint": result.get("current_fingerprint"),
        "recorded_fingerprint": result.get("recorded_fingerprint"),
    }
    logs = project / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    with (logs / DELIVERY_LOG).open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return {"invalidated": True, "reasons": reasons, "backup": backup,
            "warning_path": str(warning), "state_status": "STALE"}


def refresh_delivery_state(project: Path, config_path: Path | None = None,
                           auditor: str = "auto-refresh") -> dict[str, Any] | None:
    """Invalidate stale deliveries based on the ACTUAL config fingerprint.

    Runs when there are delivered files or state says DELIVER PASSED, even if
    a preceding save already moved DELIVER to PENDING (copy/media edits).
    Validation is read-only; only when invalid does it back up state, mark
    DELIVER=STALE, write STALE_WARNING and log the audit record.
    """
    project = Path(project)
    output_dir = project / "output"
    has_finals = any((output_dir / name).is_file()
                     for name in ("final.mp4", "final_4k.mp4"))
    state = read_json(project / "work" / "state.json", {})
    deliver_status = ""
    if isinstance(state, dict) and isinstance(state.get("stages"), dict):
        deliver = state["stages"].get("DELIVER")
        if isinstance(deliver, dict):
            deliver_status = str(deliver.get("status") or "")
    if not has_finals and deliver_status != "PASSED":
        return None
    result = validate_delivery(project, config_path=config_path, read_only=True)
    if result.get("valid"):
        return {"invalidated": False, "validation": result}
    if deliver_status == "STALE" and (output_dir / STALE_WARNING).is_file():
        return {"invalidated": False, "already_stale": True, "validation": result}
    inv = invalidate_delivery(project, validation=result, auditor=auditor)
    return {"invalidated": True, "validation": result, **inv}


def audit_project(project: Path, projects_dir: Path | None = None,
                  config_path: Path | None = None) -> dict[str, Any]:
    """Read-only diagnosis report for one project (V2 audit)."""
    project = Path(project)
    cfg = load_config(config_path)
    manifest = build_material_manifest(project, write=False, projects_dir=projects_dir)
    fp = compute_config_fingerprint(project, cfg=cfg)
    delivery = validate_delivery(project, cfg=cfg, fp=fp, read_only=True,
                                 projects_dir=projects_dir)
    state = read_json(project / "work" / "state.json", {})
    deliver_stage: Any = None
    if isinstance(state, dict) and isinstance(state.get("stages"), dict):
        deliver_stage = state["stages"].get("DELIVER")
    anomalies = [
        {"filename": f["filename"], "normalized_name": f["normalized_name"],
         "notes": f["name_notes"]}
        for f in manifest["files"] if f.get("name_changed")
    ]
    return {
        "audited_at": utc_now_iso(),
        "project": project.name,
        "path": str(project),
        "materials": {
            "count": len(manifest["files"]),
            "files": [
                {"filename": f["filename"], "sha256": f["sha256"],
                 "normalized_name": f["normalized_name"],
                 "original_name": f["original_name"],
                 "name_changed": f["name_changed"], "name_notes": f["name_notes"]}
                for f in manifest["files"]
            ],
            "filename_anomalies": anomalies,
            "isolation_errors": manifest["isolation_errors"],
            "isolation_warnings": manifest.get("isolation_warnings") or [],
            "cross_project_duplicates": manifest["cross_project_duplicates"],
        },
        "config_fingerprint": fp["fingerprint"],
        "delivery": {
            "valid": delivery["valid"],
            "mode": delivery["mode"],
            "reasons": delivery["reasons"],
            "warnings": delivery.get("warnings") or [],
            "manifest_present": delivery["manifest_present"],
            "current_fingerprint": delivery["current_fingerprint"],
            "recorded_fingerprint": delivery["recorded_fingerprint"],
        },
        "state_deliver": deliver_stage,
        "stale_warning_present": (project / "output" / STALE_WARNING).is_file(),
    }

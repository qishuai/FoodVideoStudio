#!/usr/bin/env python3
"""Deterministic edit-plan generator: same inputs -> same plan, any model.

Rules (no creative decisions left to the agent):
- Sources sorted by numeric filename prefix (01_, 02_, ...), then name.
- First source = opening finished-dish shot, last source = closing shot,
  everything between = process shots in filename order.
- Durations from project.json (opening_sec / closing_sec / segment_sec /
  target_duration_sec), speed 1.0, cut transitions unless configured.
- Fixed copy in copy.txt, one subtitle line per line:
      放主食贝贝南瓜                                  (plain: assigned in order)
      03_素菜食材下锅.mp4 | 放主食贝贝南瓜            (tagged to a source)
      03_素菜食材下锅.mp4 | 2.0-4.0 | 放主食贝贝南瓜  (tagged + exact range)
  Tagged lines become clips of that source (exact range, or sequential
  segment_sec windows). Plain lines split middle sources into sub-clips.
- Subtitle text is bound to clips (subtitle_text); SUBTITLES derives times
  from the clip timeline, so timing can never drift from the shots.

Usage: python scripts/generate_plan.py --project projects/<dish>
Writes output/edit_plan.json (refuses to overwrite without --force).
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fvs_common import (  # noqa: E402
    VIDEO_EXTENSIONS,
    ensure_project_dirs,
    export_canvas,
    find_copy_path,
    list_input_videos,
    load_config,
    plan_input_fingerprint,
    probe_media,
    read_json,
    read_project_settings,
    resolve_project,
    safe_float,
    usable_input_videos,
    validate_edit_plan,
    validate_project_settings,
    write_json,
)

COPY_NAMES = ("copy.txt", "文案.txt")


def find_copy_file(project: Path) -> Path | None:
    return find_copy_path(project)


_RANGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)(?:@(\d+(?:\.\d+)?))?")


def _looks_like_source(name: str) -> bool:
    return Path(name).suffix.lower() in VIDEO_EXTENSIONS


def parse_copy(text: str) -> list[dict[str, Any]]:
    """Parse copy.txt. A line is tagged only when it starts with a video
    filename; otherwise the whole line is plain copy, so '|' inside copy
    text is preserved. Tagged text may also contain '|'."""
    entries: list[dict[str, Any]] = []
    for raw in text.lstrip("\ufeff").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        entry: dict[str, Any] = {"text": line, "source": None, "start": None,
                                 "end": None, "speed": None}
        if "|" in line:
            head, rest = line.split("|", 1)
            head, rest = head.strip(), rest.strip()
            if _looks_like_source(head):
                entry["source"] = head
                if "|" in rest:
                    range_part, text_part = rest.split("|", 1)
                    range_part, text_part = range_part.strip(), text_part.strip()
                    m = _RANGE_RE.fullmatch(range_part)
                    if not m:
                        raise ValueError(
                            f"copy.txt range must look like 2.0-4.0: {line!r}")
                    entry["start"], entry["end"] = float(m.group(1)), float(m.group(2))
                    if entry["end"] <= entry["start"]:
                        raise ValueError(f"copy.txt range end must be after start: {line!r}")
                    if m.group(3):
                        entry["speed"] = float(m.group(3))
                        if not 0.25 <= entry["speed"] <= 4.0:
                            raise ValueError(
                                f"copy.txt speed must be in [0.25, 4.0]: {line!r}")
                    entry["text"] = text_part
                else:
                    entry["text"] = rest
        # Tagged empty text = process shot without subtitle (freeze output).
        if not entry["text"] and not entry["source"]:
            raise ValueError(f"copy.txt line has empty text: {line!r}")
        entries.append(entry)
    return entries


def _sort_key(path: Path) -> tuple[int, str]:
    m = re.match(r"(\d+)", path.name)
    return (int(m.group(1)) if m else 9999, path.name)


def _source_durations(project: Path, config: dict[str, Any] | None = None) -> dict[str, float]:
    durations: dict[str, float] = {}
    inventory = read_json(project / "work" / "media_inventory.json")
    actual_sizes = {p.name: p.stat().st_size for p in usable_input_videos(project)
                    if p.exists()}
    if isinstance(inventory, dict) and isinstance(inventory.get("files"), list):
        for rec in inventory["files"]:
            if not isinstance(rec, dict) or rec.get("status") != "OK":
                continue
            name = rec.get("filename")
            dur = safe_float(rec.get("duration_sec"))
            if not isinstance(name, str) or dur is None or dur <= 0:
                continue
            recorded_size = rec.get("size_bytes")
            if (isinstance(recorded_size, (int, float))
                    and name in actual_sizes
                    and int(recorded_size) != actual_sizes[name]):
                continue  # stale inventory for a replaced file; probe instead
            durations[name] = dur
    for path in usable_input_videos(project):
        if path.name not in durations:
            probe, err = probe_media(path, config=config)
            dur = safe_float(((probe or {}).get("format") or {}).get("duration")) if not err else None
            if dur:
                durations[path.name] = dur
    return durations


def build_plan(project: Path, config_path: Path | None = None) -> dict[str, Any]:
    settings_errors = validate_project_settings(project)
    if settings_errors:
        raise ValueError("Invalid project.json: " + "; ".join(settings_errors))
    cfg = load_config(config_path)
    video_cfg = cfg.get("video", {}) if isinstance(cfg.get("video"), dict) else {}
    plan_cfg = cfg.get("plan", {}) if isinstance(cfg.get("plan"), dict) else {}
    settings = read_project_settings(project)

    def setting(key: str, default: Any) -> Any:
        return settings.get(key, plan_cfg.get(key, default))

    def num_setting(key: str, default: float) -> float:
        value = safe_float(setting(key, default))
        if value is None or value < 0:
            raise ValueError(f"setting {key} must be a non-negative number")
        return value

    opening_sec = num_setting("opening_sec", 3.0)
    closing_sec = num_setting("closing_sec", 3.0)
    opening_start = num_setting("opening_start", 0.0)
    closing_start = num_setting("closing_start", 0.0)
    opening_speed = num_setting("opening_speed", 1.0) or 1.0
    closing_speed = num_setting("closing_speed", 1.0) or 1.0
    segment_sec = num_setting("segment_sec", 2.0)
    speed = num_setting("speed", 1.0) or 1.0
    target = safe_float(settings.get("target_duration_sec"), 28.0) or 28.0
    audio_mode = settings.get("audio_mode") or "muted"

    sources = sorted(usable_input_videos(project), key=_sort_key)
    if not sources:
        raise ValueError("input/original/ has no video files")
    durations = _source_durations(project, config=cfg)
    names = [p.name for p in sources]
    for name in names:
        if name not in durations:
            raise ValueError(f"Cannot determine duration of {name}; run MEDIA stage first")

    copy_file = find_copy_file(project)
    copy_entries = parse_copy(copy_file.read_text(encoding="utf-8-sig")) if copy_file else []
    tagged = [e for e in copy_entries if e["source"]]
    plain = [e for e in copy_entries if not e["source"]]
    if tagged and plain:
        raise ValueError("copy.txt mixes tagged and plain lines; use one style")

    opening, closing = names[0], names[-1]
    middle = names[1:-1]  # len==2 -> no middle; len==1 -> opening/closing same source

    clips: list[dict[str, Any]] = []

    def add_clip(source: str, start: float, end: float, subtitle: str = "", note: str = "",
                 clip_speed: float | None = None) -> None:
        if start < 0 or end <= start:
            raise ValueError(f"invalid clip range {start}-{end} for {source}")
        if end > durations[source] + 0.05:
            raise ValueError(
                f"clip range {start}-{end} exceeds {source} duration "
                f"{durations[source]:.3f}s; fix copy.txt instead of clamping")
        end = min(end, durations[source])
        clip: dict[str, Any] = {
            "id": f"shot_{len(clips) + 1:02d}",
            "source": source,
            "start": round(start, 3),
            "end": round(end, 3),
            "speed": clip_speed if clip_speed else speed,
            "fit": str(video_cfg.get("default_fit", "cover")),
            "transition_after": {"type": "cut", "duration": 0.0},
        }
        if subtitle:
            clip["subtitle_text"] = subtitle
        if note:
            clip["note"] = note
        clips.append(clip)

    add_clip(opening, opening_start, opening_start + opening_sec * opening_speed,
             note="opening finished dish (rule: first source)", clip_speed=opening_speed)

    if tagged:
        cursors: dict[str, float] = {}
        normalized = {name.replace("＿", "_"): name for name in durations}
        order_index = {name: i for i, name in enumerate(names)}
        last_tagged_index = -1
        for entry in tagged:
            source = normalized.get(str(entry["source"]).replace("＿", "_"), entry["source"])
            if source not in durations:
                raise ValueError(f"copy.txt references unknown source: {entry['source']}")
            if order_index.get(source, 9999) < last_tagged_index:
                raise ValueError(
                    f"copy.txt tagged lines out of filename order at {source}")
            last_tagged_index = max(last_tagged_index, order_index.get(source, 9999))
            if entry["start"] is not None:
                start, end = entry["start"], entry["end"]
            else:
                start = cursors.get(source, 0.0)
                end = start + segment_sec
            cursors[source] = end
            add_clip(source, start, end, subtitle=entry["text"], note="fixed copy (tagged)",
                     clip_speed=entry.get("speed"))
    elif plain:
        # Split middle sources into one sub-clip per copy line, in order.
        # Lines are distributed across middle sources proportionally to each
        # source's segment capacity (duration // segment_sec), so a 20s source
        # gets far more lines than a 2s source. Equal-count distribution could
        # assign 2 lines to a source that only holds 1 segment, causing
        # add_clip range-overflow errors downstream.
        if not middle:
            raise ValueError(
                "copy.txt plain lines need middle sources; with <=2 sources "
                "use tagged lines with exact ranges or model mode")
        # True capacity per source: a clip shorter than segment_sec holds no
        # full segment. Inflating it to 1 would assign a line that overflows
        # the source duration downstream.
        capacities = {name: int(durations[name] // segment_sec) for name in middle}
        total_cap = sum(capacities.values())
        if len(plain) > total_cap:
            raise ValueError(
                f"copy.txt has {len(plain)} plain lines but middle sources hold "
                f"only {total_cap} segments of {segment_sec}s; shorten copy or "
                "tag exact ranges")
        # Proportional allocation using integer thresholds: line i belongs to
        # threshold (i+1)*total_cap (step = total_cap/len(plain) >= 1 in
        # integer units), advanced past cumulative capacities. Float division
        # could drift across a boundary (7/25*25 == 7.000000000000001) and
        # overflow a source by one line; integer comparison cannot.
        per_source: dict[str, list[str]] = {name: [] for name in middle}
        running_cap = 0
        source_idx = 0
        for i, entry in enumerate(plain):
            # (running_cap + cap) < (i+1)*total_cap / len(plain), with both
            # sides multiplied by len(plain) to stay in exact integers.
            threshold = (i + 1) * total_cap
            while (source_idx < len(middle) - 1
                   and (running_cap + capacities[middle[source_idx]]) * len(plain) < threshold):
                running_cap += capacities[middle[source_idx]]
                source_idx += 1
            per_source[middle[source_idx]].append(entry["text"])
        for source in middle:
            lines = per_source[source]
            if not lines:
                add_clip(source, 0.0, min(segment_sec, durations[source]),
                         note="process shot (rule: filename order)")
                continue
            cursor = 0.0
            for text in lines:
                add_clip(source, cursor, cursor + segment_sec, subtitle=text,
                         note="fixed copy (plain, in order)")
                cursor += segment_sec
    else:
        remaining = max(0.0, target - opening_sec - closing_sec)
        alloc = remaining / len(middle) if middle else 0.0
        for source in middle:
            dur = alloc or segment_sec
            if dur > durations[source] + 0.05:
                raise ValueError(
                    f"equal-split segment {dur:.2f}s exceeds {source} duration "
                    f"{durations[source]:.3f}s; add copy.txt ranges or more sources")
            add_clip(source, 0.0, dur, note="process shot (rule: filename order, equal split)")

    if len(names) == 1:
        close_end = durations[closing]
        close_start = close_end - closing_sec * closing_speed
        if close_start < opening_start + opening_sec * opening_speed:
            raise ValueError(
                "single source too short for opening+closing shots; "
                "shorten opening_sec/closing_sec")
        add_clip(closing, close_start, close_end,
                 note="closing shot (rule: end of only source)", clip_speed=closing_speed)
    else:
        add_clip(closing, closing_start, closing_start + closing_sec * closing_speed,
                 note="closing finished dish (rule: last source)", clip_speed=closing_speed)

    # Frozen model-plan extras (fit/transition/fade/color per clip) are
    # reapplied by position when sources still line up exactly.
    frozen_clips = settings.get("frozen_clips")
    frozen_sources = settings.get("frozen_sources")
    if (isinstance(frozen_clips, list) and isinstance(frozen_sources, list)
            and len(frozen_clips) == len(clips)
            and frozen_sources == [c["source"] for c in clips]):
        for clip, extra in zip(clips, frozen_clips):
            if isinstance(extra, dict):
                for key in ("fit", "transition_after", "fade_in", "fade_out", "color_grade"):
                    if key in extra:
                        clip[key] = extra[key]
    frozen_output = settings.get("frozen_output")
    output: dict[str, Any] = {
        "width": int(video_cfg.get("width", 2160)),
        "height": int(video_cfg.get("height", 3840)),
        "fps": int(video_cfg.get("fps", 30)),
        "audio_mode": audio_mode,
        "muted": audio_mode == "muted",
        "crf": int(video_cfg.get("crf", 18)),
        "hw_quality": int(video_cfg.get("hw_quality", 18)),
        "preset": str(video_cfg.get("preset", "medium")),
        "target_duration_sec": target,
    }
    if isinstance(frozen_output, dict):
        for key in ("width", "height", "fps", "crf", "hw_quality", "preset"):
            if key in frozen_output:
                output[key] = frozen_output[key]
    # An explicit export_mode wins over the frozen canvas: switching a frozen
    # project to 1080/4k must change what RENDER produces. No export_mode in
    # settings keeps the legacy frozen/config canvas untouched.
    canvas = export_canvas(cfg, settings)
    if canvas is not None:
        output["width"], output["height"] = canvas
    frozen_grade = settings.get("frozen_color_grade")
    # subtitle_enabled (default True) controls burn-in only: enabled stays
    # tied to having fixed copy, so SUBTITLES still generates subtitles.srt
    # for delivery even when nothing is burned into the picture. With no
    # copy both are False. Color grade is unchanged here (frozen grade wins,
    # otherwise neutral); grade_preset is applied at RENDER time.
    has_copy = any(e["text"].strip() for e in copy_entries)
    subtitle_enabled = settings.get("subtitle_enabled", True)
    plan: dict[str, Any] = {
        "version": "1.0",
        "project": project.name,
        "generated_by": "scripts/generate_plan.py (deterministic rules)",
        "output": output,
        "color_grade": frozen_grade if isinstance(frozen_grade, dict)
                       else {"brightness": 0.0, "contrast": 1.0, "saturation": 1.0},
        "subtitles": {"enabled": has_copy,
                      "srt_path": "output/subtitles.srt",
                      "burn_in": bool(has_copy and subtitle_enabled)},
        "clips": clips,
        "_input_fingerprint": plan_input_fingerprint(project),
    }
    errors = validate_edit_plan(plan, project)
    if errors:
        raise ValueError("Generated plan is invalid: " + "; ".join(errors))
    return plan


def _atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def freeze_model_plan(project: Path, plan: dict[str, Any]) -> Path:
    """Freeze a model-selected plan into copy.txt + project.json, then switch
    the project to rule mode so every later run reproduces the same timeline
    without the model. Original copy is kept as copy.original.txt.

    Both files are fully constructed and validated before either is written,
    and each write is atomic (tmp + replace), so a crash cannot leave a
    half-frozen project. Per-clip fit/transition/fade/color and the plan
    output/color_grade are stored in project.json frozen_* fields and
    reapplied by generate_plan, making the round-trip exact."""
    import json as _json
    from datetime import datetime, timezone

    clips = plan.get("clips") or []
    if len(clips) < 2:
        raise ValueError("cannot freeze a plan with fewer than 2 clips")
    settings_errors = validate_project_settings(project)
    if settings_errors:
        raise ValueError("Invalid project.json: " + "; ".join(settings_errors))
    copy_file = find_copy_file(project) or (project / "copy.txt")
    lines = ["# 已冻结：模型选镜的时间点回写于此，之后按 rule 模式精确复现。",
             "# 原始文案见 copy.original.txt。改时间直接改这里的区间。"]
    for clip in clips[1:-1]:
        start, end = float(clip["start"]), float(clip["end"])
        speed = float(clip.get("speed") or 1.0)
        rng = f"{start:.3f}-{end:.3f}" + (f"@{speed:g}" if speed != 1.0 else "")
        lines.append(f"{clip['source']} | {rng} | {str(clip.get('subtitle_text') or '').strip()}")
    new_copy_text = "\n".join(lines) + "\n"
    parse_copy(new_copy_text)  # must round-trip before touching disk

    settings_path = project / "project.json"
    settings = read_project_settings(project)
    opening, closing = clips[0], clips[-1]
    opening_speed = float(opening.get("speed") or 1.0)
    closing_speed = float(closing.get("speed") or 1.0)
    settings.update({
        "plan_mode": "rule",
        "plan_frozen_from": "model",
        "opening_start": float(opening["start"]),
        "opening_speed": opening_speed,
        "opening_sec": round((float(opening["end"]) - float(opening["start"]))
                             / opening_speed, 3),
        "closing_start": float(closing["start"]),
        "closing_speed": closing_speed,
        "closing_sec": round((float(closing["end"]) - float(closing["start"]))
                             / closing_speed, 3),
        "frozen_sources": [str(c.get("source", "")) for c in clips],
        "frozen_clips": [
            {k: c[k] for k in ("fit", "transition_after", "fade_in", "fade_out",
                               "color_grade") if k in c}
            for c in clips
        ],
        "frozen_output": {k: (plan.get("output") or {})[k]
                          for k in ("width", "height", "fps", "crf",
                                    "hw_quality", "preset")
                          if k in (plan.get("output") or {})},
        "frozen_color_grade": plan.get("color_grade") or {},
    })
    new_settings_text = _json.dumps(settings, ensure_ascii=False, indent=2) + "\n"

    # Backup original copy (timestamped if a previous backup exists).
    if copy_file.exists():
        backup = project / "copy.original.txt"
        if backup.exists() and backup.read_text(encoding="utf-8-sig") != copy_file.read_text(encoding="utf-8-sig"):
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
            backup = project / f"copy.original.{stamp}.txt"
        if not backup.exists():
            _atomic_write_text(backup, copy_file.read_text(encoding="utf-8-sig"))
    _atomic_write_text(copy_file, new_copy_text)
    _atomic_write_text(settings_path, new_settings_text)
    return copy_file


def generate_plan(project: Path, config_path: Path | None = None, force: bool = False) -> Path:
    dirs = ensure_project_dirs(project)
    out_path = dirs["output"] / "edit_plan.json"
    if out_path.exists() and not force:
        raise ValueError(f"{out_path} already exists; pass --force to regenerate")
    plan = build_plan(project, config_path=config_path)
    write_json(out_path, plan)
    return out_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate edit_plan.json by fixed rules")
    parser.add_argument("--project", required=True)
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--force", action="store_true", help="Overwrite existing edit_plan.json")
    args = parser.parse_args()
    try:
        out = generate_plan(resolve_project(args.project), config_path=args.config, force=args.force)
    except (ValueError, OSError) as exc:
        print(f"[PLAN-GEN] FAILED: {exc}")
        return 1
    print(f"[PLAN-GEN] PASSED: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

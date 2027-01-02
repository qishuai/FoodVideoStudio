#!/usr/bin/env python3
"""Shared utilities for FoodVideoStudio pipeline scripts (Python 3 stdlib only)."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = ROOT / "config" / "default.json"

STAGES = [
    "ENV",
    "MEDIA",
    "FRAMES",
    "ANALYSIS",
    "PLAN",
    "SUBTITLES",
    "RENDER",
    "QC",
    "DELIVER",
]
STATUSES = ["PENDING", "RUNNING", "PASSED", "FAILED", "BLOCKED", "NOT_VERIFIED", "STALE"]
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".m4v", ".webm", ".mts", ".m2ts"}
EVIDENCE_TYPES = {"ASR", "VISUAL", "USER", "INFERENCE"}


def _numeric_sort_key(name: str) -> tuple[int, str]:
    """Numeric-prefix aware ordering: 2_x before 10_x, unnumbered last."""
    m = re.match(r"(\d+)", name)
    return (int(m.group(1)) if m else 9999, name.lower())


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_config(config_path: Path | None = None) -> dict[str, Any]:
    path = config_path or DEFAULT_CONFIG_PATH
    with path.open("r", encoding="utf-8-sig") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError(f"config must be a JSON object: {path}")
    return data


def resolve_project(project_arg: str | Path) -> Path:
    project = Path(project_arg).expanduser().resolve()
    if not project.exists() or not project.is_dir():
        raise FileNotFoundError(f"Project directory does not exist: {project}")
    return project


def ensure_project_dirs(project: Path) -> dict[str, Path]:
    dirs = {
        "input": project / "input" / "original",
        "work": project / "work",
        "frames": project / "work" / "frames",
        "qc_frames": project / "work" / "qc_frames",
        "output": project / "output",
        "logs": project / "logs",
    }
    for key, path in dirs.items():
        if key == "input":
            continue  # input/original is read-only
        path.mkdir(parents=True, exist_ok=True)
    return dirs


def read_json_checked(path: Path, default: Any = None) -> tuple[Any, str | None]:
    """(data, error). Corrupt/unreadable JSON yields (default, message)
    instead of raising, so stages can record FAILED explicitly."""
    if not path.exists():
        return default, None
    try:
        with path.open("r", encoding="utf-8-sig") as f:
            return json.load(f), None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return default, f"cannot parse {path.name}: {exc}"


def read_json(path: Path, default: Any = None) -> Any:
    data, _ = read_json_checked(path, default)
    return data


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f"{path.suffix}.tmp.{os.getpid()}")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    tmp.replace(path)


def update_state(project: Path, stage: str, status: str, note: str = "") -> None:
    if stage not in STAGES:
        raise ValueError(f"Invalid stage: {stage}")
    if status not in STATUSES:
        raise ValueError(f"Invalid status: {status}")
    work = project / "work"
    logs = project / "logs"
    work.mkdir(parents=True, exist_ok=True)
    logs.mkdir(parents=True, exist_ok=True)

    state_path = work / "state.json"
    state = read_json(
        state_path,
        {
            "project": project.name,
            "stages": {s: {"status": "PENDING"} for s in STAGES},
        },
    )
    if not isinstance(state, dict):
        state = {"project": project.name,
                 "stages": {s: {"status": "PENDING"} for s in STAGES}}
    if "stages" not in state or not isinstance(state["stages"], dict):
        state["stages"] = {s: {"status": "PENDING"} for s in STAGES}
    for s in STAGES:
        state["stages"].setdefault(s, {"status": "PENDING"})

    now = utc_now_iso()
    # Re-running a stage invalidates everything downstream of it.
    for later in STAGES[STAGES.index(stage) + 1:]:
        if state["stages"].get(later, {}).get("status") != "PENDING":
            state["stages"][later] = {
                "status": "PENDING",
                "note": f"invalidated by {stage} re-run",
                "updated_at": now,
            }
    state["stages"][stage] = {
        "status": status,
        "note": note,
        "updated_at": now,
    }
    state["updated_at"] = now
    write_json(state_path, state)

    log_line = {"stage": stage, "status": status, "note": note, "time": now}
    with (logs / "stage_log.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(log_line, ensure_ascii=False) + "\n")


def run_cmd(
    cmd: list[str],
    log_file: Path | None = None,
    timeout: int | None = None,
) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        result = subprocess.CompletedProcess(
            cmd,
            124,
            stdout=(exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")),
            stderr=f"Command timed out after {timeout}s: {' '.join(cmd)}",
        )
    except OSError as exc:
        result = subprocess.CompletedProcess(cmd, 127, stdout="", stderr=f"Cannot execute {cmd[0]}: {exc}")
    if log_file is not None:
        try:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            with log_file.open("a", encoding="utf-8") as f:
                f.write(f"\n=== [{utc_now_iso()}] CMD ===\n")
                f.write(" ".join(cmd) + "\n")
                f.write(f"EXIT: {result.returncode}\n")
                if result.stdout:
                    f.write("--- STDOUT ---\n" + result.stdout + "\n")
                if result.stderr:
                    f.write("--- STDERR ---\n" + result.stderr + "\n")
        except OSError:
            pass  # logging must never mask the command result
    return result


_TOOL_ENV_VARS = {
    "ffmpeg": "FVS_FFMPEG",
    "ffprobe": "FVS_FFPROBE",
    "python": "FVS_PYTHON",
}

# Common install locations checked after PATH. The pipeline must not depend on
# which account or launcher (WorkBuddy / PowerShell / scheduled task) started
# it, so PATH alone is not enough on Windows.
_COMMON_TOOL_DIRS = [
    r"C:\Program Files\ffmpeg\bin",
    r"D:\Program Files\ffmpeg\bin",
    r"C:\ffmpeg\bin",
    r"D:\ffmpeg\bin",
    r"C:\ProgramData\chocolatey\bin",
    r"D:\ProgramData\chocolatey\bin",
]


def find_tool(name: str, config: dict[str, Any] | None = None) -> str | None:
    """Locate ffmpeg/ffprobe/python via env var, config, PATH, common dirs."""
    env_var = _TOOL_ENV_VARS.get(name)
    if env_var:
        candidate = os.environ.get(env_var, "").strip()
        if candidate and Path(candidate).exists():
            return candidate
    if config:
        configured = str((config.get("tools") or {}).get(name) or "").strip()
        if configured and Path(configured).exists():
            return configured
    found = shutil.which(name)
    if found:
        return found
    exe = name + (".exe" if os.name == "nt" else "")
    search_dirs = list(_COMMON_TOOL_DIRS)
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    if local_app_data:
        search_dirs.append(str(Path(local_app_data) / "FoodVideoStudio" / "ffmpeg" / "bin"))
        search_dirs.append(str(Path(local_app_data) / "Microsoft" / "WinGet" / "Links"))
        winget_pkgs = Path(local_app_data) / "Microsoft" / "WinGet" / "Packages"
        if winget_pkgs.exists():
            search_dirs.extend(str(d) for d in winget_pkgs.glob("*FFmpeg*/**/bin") if d.is_dir())
    user_profile = os.environ.get("USERPROFILE", "")
    if user_profile:
        search_dirs.append(str(Path(user_profile) / "scoop" / "shims"))
    for directory in search_dirs:
        candidate = Path(directory) / exe
        if candidate.exists():
            return str(candidate)
    # ffprobe usually sits next to ffmpeg (and vice versa).
    sibling = {"ffmpeg": "ffprobe", "ffprobe": "ffmpeg"}.get(name)
    if sibling:
        sibling_path = shutil.which(sibling)
        if sibling_path:
            candidate = Path(sibling_path).parent / exe
            if candidate.exists():
                return str(candidate)
    return None


def validated_tool(
    name: str,
    config: dict[str, Any] | None = None,
    log_file: Path | None = None,
) -> tuple[str | None, str | None]:
    """Resolve a tool and prove it runs (-version). An explicitly configured
    (FVS_* env / config.tools) but invalid path is an error, never a silent
    fallback to a different binary. Returns (path, error)."""
    env_var = _TOOL_ENV_VARS.get(name)
    explicit = os.environ.get(env_var, "").strip() if env_var else ""
    if not explicit and isinstance(config, dict):
        explicit = str((config.get("tools") or {}).get(name) or "").strip()
    path = explicit or find_tool(name, config)
    if not path:
        return None, f"{name} not found"
    if not Path(path).is_file():
        return None, f"{name} configured path is not a file: {path}"
    res = run_cmd([path, "-version"], log_file=log_file, timeout=30)
    if res.returncode != 0:
        return None, f"{name} at {path} failed -version check"
    return path, None


def list_input_videos(project: Path) -> list[Path]:
    input_dir = project / "input" / "original"
    if not input_dir.exists():
        return []
    files = [
        p
        for p in sorted(input_dir.iterdir(),
                        key=lambda x: (_numeric_sort_key(x.name)[0], x.name.lower()))
        if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS
    ]
    return files


def usable_input_videos(project: Path) -> list[Path]:
    """Input videos excluding files acknowledged as unparseable in
    project.json allow_failed_media.

    MEDIA can pass with acknowledged bad files, so PLAN and analysis must
    skip them too; otherwise generate_plan/validate_model_plan would still
    require a duration for a file the pipeline deliberately ignores.
    Fingerprints (input_fingerprint / plan_input_fingerprint) intentionally
    keep using list_input_videos so replacing a bad file is still detected.
    """
    videos = list_input_videos(project)
    allow = read_project_settings(project).get("allow_failed_media")
    if not isinstance(allow, list) or not allow:
        return videos
    allow_set = {str(x) for x in allow}
    inventory = read_json(project / "work" / "media_inventory.json")
    ok_names = set()
    if isinstance(inventory, dict) and isinstance(inventory.get("files"), list):
        ok_names = {rec.get("filename") for rec in inventory["files"]
                    if isinstance(rec, dict) and rec.get("status") == "OK"}
    excluded = {name for name in allow_set
                if name not in ok_names and any(p.name == name for p in videos)}
    return [p for p in videos if p.name not in excluded]


def extract_rotation(stream: dict[str, Any]) -> int:
    """Clockwise rotation (0/90/180/270) from ffprobe stream metadata.

    side_data_list.rotation is the modern representation and takes priority;
    tags.rotate is the legacy fallback. Single source of truth for FRAMES
    previews and RENDER so a shot cannot be rotated differently in the two.
    """
    for side in stream.get("side_data_list") or []:
        if isinstance(side, dict) and "rotation" in side:
            rot = safe_int(side.get("rotation"), 0) or 0
            return (-rot) % 360
    tags = stream.get("tags") or {}
    if "rotate" in tags:
        rot = safe_int(tags.get("rotate"), 0) or 0
        return rot % 360
    return 0


def is_junction(path: Path) -> bool:
    """True when path is a Windows NTFS directory junction.

    ``Path.is_junction`` only exists on Python 3.12+; on 3.10/3.11 (still a
    supported runtime) fall back to the reparse-point tag from ``os.lstat``.
    """
    try:
        method = getattr(path, "is_junction", None)
        if method is not None and method():
            return True
    except OSError:
        pass
    if os.name != "nt":
        return False
    try:
        st = os.lstat(path)
    except OSError:
        return False
    tag = int(getattr(st, "st_reparse_tag", 0) or 0)
    mount_tag = int(getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003))
    if tag:
        return tag == mount_tag
    # No tag information available: a directory marked as a reparse point is
    # treated conservatively as a junction so link escape is never silent.
    attrs = int(getattr(st, "st_file_attributes", 0) or 0)
    reparse_flag = int(getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    if attrs & reparse_flag:
        # lstat mode never follows the reparse point, so a broken junction is
        # still classified as a directory link instead of silently "safe".
        return stat.S_ISDIR(int(getattr(st, "st_mode", 0) or 0))
    return False


def is_link(path: Path) -> bool:
    """True when path is a symlink or Windows NTFS junction (Python 3.10+)."""
    try:
        if path.is_symlink():
            return True
    except OSError:
        pass
    return is_junction(path)


def safe_rmtree(project: Path, target: Path) -> None:
    """Delete a directory only if it truly lives under <project>/work, with no links."""
    work = (project / "work").resolve()
    cursor = project
    for part in target.relative_to(project).parts:
        cursor = cursor / part
        if is_link(cursor):
            raise ValueError(f"refusing to delete through link/junction: {cursor}")
    resolved = target.resolve()
    if resolved == work or work not in resolved.parents:
        raise ValueError(f"refusing to delete outside project work dir: {resolved}")
    shutil.rmtree(target)


def config_sha256(cfg: dict[str, Any]) -> str:
    """Deterministic SHA-256 hash of a loaded config dict."""
    return hashlib.sha256(
        json.dumps(cfg, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def probe_media(
    path: Path,
    log_file: Path | None = None,
    config: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    if config is not None:
        ffprobe, err = validated_tool("ffprobe", config, log_file)
        if err or not ffprobe:
            return None, err or "ffprobe not found"
    else:
        ffprobe = find_tool("ffprobe")
        if not ffprobe:
            return None, "ffprobe not found in PATH"
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    res = run_cmd(cmd, log_file=log_file, timeout=60)
    if res.returncode != 0:
        return None, (res.stderr or res.stdout or f"ffprobe exit {res.returncode}").strip()
    try:
        return json.loads(res.stdout), None
    except json.JSONDecodeError as exc:
        return None, f"Invalid JSON from ffprobe: {exc}"


def parse_fraction(value: str | None) -> float | None:
    if not value or value in {"0/0", "N/A"}:
        return None
    if "/" in value:
        num_s, den_s = value.split("/", 1)
        try:
            num, den = float(num_s), float(den_s)
            if den == 0 or not (math.isfinite(num) and math.isfinite(den)):
                return None
            return round(num / den, 4)
        except ValueError:
            return None
    try:
        return round(float(value), 4)
    except ValueError:
        return None


def safe_float(value: Any, default: float | None = None) -> float | None:
    if value is None or value == "" or value == "N/A":
        return default
    if isinstance(value, bool):
        return default
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def safe_int(value: Any, default: int | None = None) -> int | None:
    if value is None or value == "" or value == "N/A":
        return default
    if isinstance(value, bool):
        return default
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(result):
        return default
    return int(result)


def format_srt_time(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000)))
    hours, rem = divmod(ms_total, 3600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def format_ass_time(seconds: float) -> str:
    cs_total = max(0, int(round(seconds * 100)))
    hours, rem = divmod(cs_total, 360_000)
    minutes, rem = divmod(rem, 6000)
    secs, cs = divmod(rem, 100)
    return f"{hours:d}:{minutes:02d}:{secs:02d}.{cs:02d}"


def parse_srt_time(text: str) -> float:
    m = re.fullmatch(r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})", text.strip())
    if not m:
        raise ValueError(f"Invalid SRT timestamp: {text!r}")
    h, mn, s, ms = (int(g) for g in m.groups())
    if mn >= 60 or s >= 60:
        raise ValueError(f"Out-of-range SRT timestamp: {text!r}")
    return h * 3600 + mn * 60 + s + ms / 1000.0


def parse_srt(srt_text: str) -> list[dict[str, Any]]:
    text = srt_text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []
    blocks = re.split(r"\n\s*\n", text)
    items: list[dict[str, Any]] = []
    for block in blocks:
        lines = [ln.rstrip() for ln in block.split("\n") if ln.strip() != ""]
        if len(lines) < 2:
            raise ValueError(f"Malformed SRT block: {block!r}")
        idx_line = lines[0].strip()
        time_line_idx = 1 if idx_line.isdigit() else 0
        index = int(idx_line) if time_line_idx == 1 else len(items) + 1
        if time_line_idx >= len(lines) or "-->" not in lines[time_line_idx]:
            raise ValueError(f"Missing timing line in SRT block: {block!r}")
        start_s, end_s = [p.strip() for p in lines[time_line_idx].split("-->", 1)]
        sub_text = "\n".join(lines[time_line_idx + 1 :]).strip()
        items.append(
            {
                "index": index,
                "start": parse_srt_time(start_s),
                "end": parse_srt_time(end_s),
                "start_raw": start_s,
                "end_raw": end_s,
                "text": sub_text,
            }
        )
    return items


def render_srt(items: list[dict[str, Any]]) -> str:
    blocks: list[str] = []
    for i, item in enumerate(items, start=1):
        start = format_srt_time(float(item["start"]))
        end = format_srt_time(float(item["end"]))
        text = str(item["text"]).strip()
        blocks.append(f"{i}\n{start} --> {end}\n{text}")
    return ("\n\n".join(blocks) + "\n") if blocks else ""


def escape_ass_text(text: str) -> str:
    return text.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}").replace("\n", r"\N")


EXPORT_MODES = ("dual", "1080", "4k")
GRADE_PRESETS = ("off", "food", "light")
SUBTITLE_SIZES = ("large", "medium", "small")
# Subtitle font size per size name, authored for a 1080-wide canvas
# (srt_items_to_ass scales it to the actual canvas width).
SUBTITLE_FONT_SIZES = {"large": 88, "medium": 76, "small": 64}

_GRADE_PRESET_PARAMS: dict[str, dict[str, Any]] = {
    "off": {"brightness": 0.0, "contrast": 1.0, "saturation": 1.0,
            "warm": False, "sharpen": 0.0},
    "food": {"brightness": 0.01, "contrast": 1.05, "saturation": 1.12,
             "warm": True, "sharpen": 0.6},
    "light": {"brightness": 0.005, "contrast": 1.02, "saturation": 1.05,
              "warm": False, "sharpen": 0.4},
}


def export_mode(settings: dict[str, Any] | None) -> str:
    """Export mode from project settings: "dual" (default), "1080" or "4k".

    Absent/empty means dual (legacy projects keep dual export); an explicit
    invalid value is an error, never silently reinterpreted."""
    raw = settings.get("export_mode") if isinstance(settings, dict) else None
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return "dual"
    mode = str(raw).strip().lower()
    if mode not in EXPORT_MODES:
        raise ValueError(f"export_mode must be one of {list(EXPORT_MODES)}, got {raw!r}")
    return mode


def export_canvas(cfg: dict[str, Any],
                  settings: dict[str, Any] | None) -> tuple[int, int] | None:
    """Canvas (width, height) dictated by an explicit export_mode, or None.

    None when settings carry no export_mode at all, so legacy plans keep
    their frozen/config canvas. 1080 renders at platform size; 4k and dual
    render the master (dual derives the platform copy at DELIVER)."""
    if not isinstance(settings, dict):
        return None
    raw = settings.get("export_mode")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    profile = export_profile(cfg, "platform" if export_mode(settings) == "1080" else "master")
    return int(profile["width"]), int(profile["height"])


def grade_preset_params(name: str | None) -> dict[str, Any]:
    """Color-grade parameters for a preset name (fresh dict each call).

    off = neutral; food = appetizing (slight lift, warm, sharpened);
    light = gentle lift without warm shift. Absent/empty means off."""
    if name is None or (isinstance(name, str) and not name.strip()):
        key = "off"
    else:
        key = str(name).strip().lower()
    if key not in _GRADE_PRESET_PARAMS:
        raise ValueError(f"grade_preset must be one of {list(GRADE_PRESETS)}, got {name!r}")
    return dict(_GRADE_PRESET_PARAMS[key])


def grade_preset_name(settings: dict[str, Any] | None) -> str:
    """Validated grade preset name from settings ("off" when absent)."""
    raw = settings.get("grade_preset") if isinstance(settings, dict) else None
    grade_preset_params(raw)  # raises on an invalid explicit value
    return str(raw).strip().lower() if isinstance(raw, str) and raw.strip() else "off"


def export_profile(cfg: dict[str, Any], name: str) -> dict[str, Any]:
    """Export profile (master/platform) with sane defaults."""
    defaults = {
        "master": {"width": 2160, "height": 3840, "maxrate_mbps": 45.0, "minrate_mbps": 24.0},
        "platform": {"width": 1080, "height": 1920, "maxrate_mbps": 25.0, "minrate_mbps": 12.0},
    }
    prof = dict(defaults.get(name, defaults["platform"]))
    raw = ((cfg.get("export") or {}).get(name) or {}) if isinstance(cfg, dict) else {}
    if isinstance(raw, dict):
        for key in prof:
            val = safe_float(raw.get(key))
            if val and val > 0:
                prof[key] = int(val) if key in ("width", "height") else float(val)
    return prof


def scaled_bitrates(cfg: dict[str, Any], width: int, height: int) -> tuple[float, float]:
    """(maxrate, minrate) Mbps for a canvas size.

    Exact master/platform canvases use config export rates; other sizes scale
    by pixel count from the 1080x1920 platform baseline (25/12 Mbps), capped
    at the master rates. quality.min_bitrate_mbps (default 8) acts as a
    global floor factor so tests/small configs can lower the floor.
    """
    master = export_profile(cfg, "master")
    platform = export_profile(cfg, "platform")
    if width == master["width"] and height == master["height"]:
        maxrate, minrate = master["maxrate_mbps"], master["minrate_mbps"]
    elif width == platform["width"] and height == platform["height"]:
        maxrate, minrate = platform["maxrate_mbps"], platform["minrate_mbps"]
    else:
        ratio = (width * height) / float(platform["width"] * platform["height"]) if width and height else 1.0
        maxrate = min(master["maxrate_mbps"], platform["maxrate_mbps"] * ratio)
        minrate = min(master["minrate_mbps"], platform["minrate_mbps"] * ratio)
    q_min = safe_float((cfg.get("quality") or {}).get("min_bitrate_mbps")) if isinstance(cfg, dict) else None
    if q_min is not None and q_min >= 0:
        minrate = minrate * (q_min / 8.0) if q_min < 8.0 else minrate
    return float(maxrate), float(min(minrate, maxrate))


def srt_items_to_ass(
    items: list[dict[str, Any]],
    width: int,
    height: int,
    style_cfg: dict[str, Any],
    title_text: str = "",
    title_duration: float | None = None,
) -> str:
    """ASS with the Default subtitle style, plus an optional Title event.

    title_text (dish title) is shown large, centered near the top, from 0
    until title_duration seconds (the opening shot); it works with an empty
    items list so a title can burn in even when subtitles are off."""
    # Style values are authored for a 1080-wide canvas; scale to actual width
    # so 4K master subtitles keep the same relative size (76px -> 152px).
    scale = width / 1080.0 if width else 1.0
    font_name = style_cfg.get("font_name", "Microsoft YaHei")
    font_size = max(1, round(int(style_cfg.get("font_size", 76)) * scale))
    bold = -1 if style_cfg.get("bold", True) else 0
    primary = style_cfg.get("primary_color", "&H00FFFFFF")
    outline_color = style_cfg.get("outline_color", "&H00141414")
    back_color = style_cfg.get("back_color", "&H80000000")
    outline = round(float(style_cfg.get("outline", 4)) * scale, 2)
    shadow = round(float(style_cfg.get("shadow", 2)) * scale, 2)
    alignment = int(style_cfg.get("alignment", 2))
    margin_l = round(int(style_cfg.get("margin_l", 60)) * scale)
    margin_r = round(int(style_cfg.get("margin_r", 60)) * scale)
    margin_v = round(int(style_cfg.get("margin_v", 240)) * scale)

    title = str(title_text or "").strip()
    # Title: bigger than subtitles, top-center (alignment 8), all values
    # authored for a 1080-wide canvas and scaled like the subtitle style.
    title_font_size = max(1, round(96 * scale))
    title_outline = round(5 * scale, 2)
    title_shadow = round(2 * scale, 2)
    title_margin_l = round(60 * scale)
    title_margin_r = round(60 * scale)
    title_margin_v = round(180 * scale)
    title_style = (
        f"Style: Title,{font_name},{title_font_size},{primary},&H000000FF,"
        f"{outline_color},{back_color},-1,0,0,0,100,100,0,0,1,"
        f"{title_outline},{title_shadow},8,{title_margin_l},{title_margin_r},"
        f"{title_margin_v},1\n"
    ) if title else ""

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font_name},{font_size},{primary},&H000000FF,{outline_color},{back_color},{bold},0,0,0,100,100,0,0,1,{outline},{shadow},{alignment},{margin_l},{margin_r},{margin_v},1
{title_style}
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events: list[str] = []
    if title:
        dur = safe_float(title_duration)
        end = format_ass_time(dur if dur is not None and dur > 0 else 3.0)
        events.append(
            f"Dialogue: 1,0:00:00.00,{end},Title,,0,0,0,,{escape_ass_text(title)}")
    for item in items:
        start = format_ass_time(float(item["start"]))
        end = format_ass_time(float(item["end"]))
        text = escape_ass_text(str(item["text"]).strip())
        events.append(f"Dialogue: 0,{start},{end},Default,,0,0,0,,{text}")
    return header + "\n".join(events) + "\n"


def escape_ffmpeg_filter_path(path: Path) -> str:
    """Escape a filesystem path for use inside FFmpeg filter arguments (Windows-safe)."""
    posix = path.resolve().as_posix()
    posix = posix.replace(":", r"\:")
    posix = posix.replace("'", r"\'")
    return posix


def sha256_file(path: Path) -> str | None:
    """SHA-256 of a file, or None when it does not exist."""
    if not path.exists() or not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def input_fingerprint(project: Path) -> str:
    """Fingerprint of input/original (name+size+mtime; hashing GBs is wasteful)."""
    digest = hashlib.sha256()
    for path in list_input_videos(project):
        stat = path.stat()
        digest.update(f"{path.name}\0{stat.st_size}\0{stat.st_mtime_ns}\n".encode("utf-8"))
    return digest.hexdigest()


def locate_edit_plan(project: Path) -> Path | None:
    """Only the formal plan counts; work/edit_plan.draft.json is never
    accepted as a plan (promote it to output/edit_plan.json explicitly)."""
    candidate = project / "output" / "edit_plan.json"
    return candidate if candidate.exists() else None


def resolve_srt_path(project: Path, plan: dict[str, Any] | None) -> Path:
    """Canonical SRT path for a plan, honoring plan.subtitles.srt_path.

    validate_edit_plan guarantees any custom path stays inside the project;
    default to output/subtitles.srt when absent or unset. SUBTITLES, RENDER,
    QC and DELIVER must all use this helper so a custom path cannot desync
    freshness checks.
    """
    sub = (plan or {}).get("subtitles") or {}
    raw = sub.get("srt_path") if isinstance(sub, dict) else None
    if isinstance(raw, str) and raw.strip():
        path = (project / raw.strip()).resolve()
        if project.resolve() in path.parents:
            return path
    return project / "output" / "subtitles.srt"


COPY_FILE_NAMES = ("copy.txt", "文案.txt")


def find_copy_path(project: Path) -> Path | None:
    for name in COPY_FILE_NAMES:
        candidate = project / name
        if candidate.exists():
            return candidate
    return None


def copy_file_sha256(project: Path) -> str | None:
    """SHA-256 of whichever copy file actually exists (copy.txt or 文案.txt).

    Single source of truth for fingerprint binding: RENDER/QC/DELIVER must
    never hard-code ``project / "copy.txt"``, otherwise a project that stores
    its fixed copy under ``文案.txt`` produces a ``None`` fingerprint and the
    staleness check silently stops detecting copy edits (old videos could be
    re-published as new). Returns None when no copy file exists at all."""
    copy_path = find_copy_path(project)
    return sha256_file(copy_path) if copy_path else None


_COPY_RANGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)(?:@(\d+(?:\.\d+)?))?")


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
                    m = _COPY_RANGE_RE.fullmatch(range_part)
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


def plan_input_fingerprint(project: Path) -> str:
    """Bind a plan to its inputs: copy.txt content + project.json content +
    input material names/sizes. Any later edit changes the fingerprint."""
    digest = hashlib.sha256()
    copy_path = find_copy_path(project)
    digest.update(b"copy\0")
    digest.update(copy_path.read_bytes() if copy_path else b"<missing>")
    settings_path = project / "project.json"
    digest.update(b"\0settings\0")
    digest.update(settings_path.read_bytes() if settings_path.exists() else b"<missing>")
    digest.update(b"\0materials\0")
    for path in list_input_videos(project):
        try:
            size = path.stat().st_size
        except OSError:
            size = -1
        digest.update(f"{path.name}\0{size}\n".encode("utf-8"))
    return digest.hexdigest()


def read_project_settings(project: Path) -> dict[str, Any]:
    """Structured per-dish settings from project.json ({} when absent/corrupt)."""
    data = read_json(project / "project.json", {})
    return data if isinstance(data, dict) else {}


def validate_project_settings(project: Path) -> list[str]:
    """Type/range-check project.json; corrupt JSON is an explicit error."""
    path = project / "project.json"
    if not path.exists():
        return []
    data, err = read_json_checked(path, {})
    if err:
        return [err]
    if not isinstance(data, dict):
        return ["project.json must be a JSON object"]
    errors: list[str] = []
    if data.get("plan_mode") is not None and str(data["plan_mode"]).strip().lower() not in ("rule", "model"):
        errors.append(f"plan_mode must be 'rule' or 'model', got {data['plan_mode']!r}")
    if data.get("audio_mode") is not None and str(data["audio_mode"]) not in ("muted", "retain"):
        errors.append(f"audio_mode must be 'muted' or 'retain', got {data['audio_mode']!r}")
    for key in ("target_duration_sec", "opening_sec", "closing_sec", "segment_sec", "speed"):
        if data.get(key) is not None:
            value = safe_float(data[key])
            if value is None or value <= 0:
                errors.append(f"{key} must be a positive number, got {data[key]!r}")
    for key in ("opening_start", "closing_start", "opening_speed", "closing_speed"):
        if data.get(key) is not None:
            value = safe_float(data[key])
            if value is None or value < 0 or (key.endswith("speed") and value == 0):
                errors.append(f"{key} must be a non-negative number, got {data[key]!r}")
    allow = data.get("allow_failed_media")
    if allow is not None and not (isinstance(allow, list)
                                   and all(isinstance(x, str) for x in allow)):
        errors.append("allow_failed_media must be an array of filenames")
    if data.get("export_mode") is not None:
        try:
            export_mode(data)
        except ValueError as exc:
            errors.append(str(exc))
    if data.get("grade_preset") is not None:
        try:
            grade_preset_params(data["grade_preset"])
        except ValueError as exc:
            errors.append(str(exc))
    if data.get("subtitle_enabled") is not None and not isinstance(data["subtitle_enabled"], bool):
        errors.append(f"subtitle_enabled must be true or false, got {data['subtitle_enabled']!r}")
    if data.get("allow_skip_sources") is not None and not isinstance(data["allow_skip_sources"], bool):
        errors.append(
            f"allow_skip_sources must be true or false, got {data['allow_skip_sources']!r}")
    if data.get("subtitle_size") is not None and (
            not isinstance(data["subtitle_size"], str)
            or data["subtitle_size"].strip().lower() not in SUBTITLE_SIZES):
        errors.append(f"subtitle_size must be one of {list(SUBTITLE_SIZES)}, "
                      f"got {data['subtitle_size']!r}")
    if data.get("title_text") is not None and not isinstance(data["title_text"], str):
        errors.append(f"title_text must be a string, got {data['title_text']!r}")
    platforms = data.get("platforms")
    if platforms is not None and not (isinstance(platforms, list)
                                      and all(isinstance(x, str) for x in platforms)):
        errors.append("platforms must be an array of platform names (strings)")
    return errors


def plan_mode(project: Path) -> str:
    """Shot-selection mode from project.json: "model" (default) or "rule".

    model: agent inspects frames, aligns fixed copy to action timestamps and
           writes edit_plan.json inside validate_model_plan() guardrails.
           Once PLAN passes, the chosen ranges are frozen back into copy.txt
           and the project switches to rule mode automatically.
    rule:  generate_plan.py decides shots by fixed rules (exact ranges from
           a frozen copy.txt), model not involved. Rule mode without exact
           ranges cannot align copy to actions, so it is not the default.
    """
    raw = read_project_settings(project).get("plan_mode")
    if raw is None or str(raw).strip() == "":
        return "model"
    mode = str(raw).strip().lower()
    if mode not in ("rule", "model"):
        raise ValueError(f"plan_mode must be 'rule' or 'model', got {raw!r}")
    return mode



def validate_model_plan(plan: Any, project: Path, copy_texts: list[str] | None = None) -> list[str]:
    """Guardrails for model-selected shots (plan_mode=model).

    The model may choose which moments to use, but may not change the dish
    structure: opening = first source, closing = last source, process shots
    in filename order, every middle source used at least once (no skipped
    process shots), each clip 0.8-3.5s, speed 0.5-2.0, subtitle text must
    match the user's fixed copy.txt lines exactly and in order, and total
    duration must land within target_duration_sec ± tolerance when a target
    is set. Same guardrails cover hand-written/frozen plans in rule mode;
    a frozen plan passed these when selected, so reproduction keeps every
    middle source.

    Two opt-outs, both off by default so existing projects keep their
    current behavior:
    - 字幕可空：copy.txt 缺失或没有文案行时不再拒绝整个计划，但计划里
      不允许出现任何 subtitle_text（下面的逐字一致校验会兜住）。
    - project.json 的 allow_skip_sources=true：允许模型整条丢弃不用的
      中间素材，「每条中间素材至少一次」不再强制。
    """
    errors: list[str] = []
    if not isinstance(plan, dict) or not isinstance(plan.get("clips"), list) or len(plan["clips"]) < 2:
        return ["model plan must contain at least 2 clips (opening + closing)"]
    # 字幕可空：None（没有 copy.txt）和 []（copy.txt 没有文案行）等价。
    # 计划若仍带 subtitle_text，下面的逐字一致校验会判它不合格。
    copy_texts = [str(t).strip() for t in (copy_texts or []) if str(t).strip()]
    clips = plan["clips"]
    sources = sorted((p.name for p in usable_input_videos(project)), key=_numeric_sort_key)
    if not sources:
        return ["input/original/ has no video files"]
    index = {name: i for i, name in enumerate(sources)}
    settings = read_project_settings(project)
    allow_skip = bool(settings.get("allow_skip_sources"))

    def clip_source(clip: Any) -> str:
        return str(clip.get("source") or "") if isinstance(clip, dict) else ""

    if clip_source(clips[0]) != sources[0]:
        errors.append(f"opening clip must use first source {sources[0]}, got {clip_source(clips[0])!r}")
    if len(sources) > 1 and clip_source(clips[-1]) != sources[-1]:
        errors.append(f"closing clip must use last source {sources[-1]}, got {clip_source(clips[-1])!r}")
    if isinstance(clips[0], dict) and str(clips[0].get("subtitle_text") or "").strip():
        errors.append("opening clip must not carry subtitle_text")
    if (len(clips) > 1 and isinstance(clips[-1], dict)
            and str(clips[-1].get("subtitle_text") or "").strip()):
        errors.append("closing clip must not carry subtitle_text")

    last_index = -1
    for pos, clip in enumerate(clips, 1):
        if not isinstance(clip, dict):
            errors.append(f"clip {pos} must be an object")
            continue
        source = clip_source(clip)
        if source not in index:
            errors.append(f"clip {pos} source {source!r} is not in input/original")
            continue
        if index[source] < last_index:
            errors.append(f"clip {pos} source {source} breaks filename order")
        last_index = max(last_index, index[source])
        start, end = safe_float(clip.get("start")), safe_float(clip.get("end"))
        speed = safe_float(clip.get("speed")) or 1.0
        if start is None or end is None or end <= start:
            errors.append(f"clip {pos} has invalid start/end")
            continue
        duration = (end - start) / speed
        if not 0.8 <= duration <= 3.5:
            errors.append(f"clip {pos} duration {duration:.2f}s outside [0.8, 3.5]")
        if not 0.5 <= speed <= 2.0:
            errors.append(f"clip {pos} speed {speed} outside [0.5, 2.0]")

    # No skipped process shots: every middle source at least once.
    # allow_skip_sources=true（project.json）时放开，允许模型整条丢弃。
    if not allow_skip:
        used = {clip_source(c) for c in clips if isinstance(c, dict)}
        missing_middle = [name for name in sources[1:-1] if name not in used]
        if missing_middle:
            errors.append(
                "每条中间素材至少出现一次，缺少以下中间素材的镜头："
                f"{', '.join(missing_middle)}")
            errors.append(
                "确实要整条跳过某条素材：在桌面端项目设置勾选「允许整条丢弃不用的素材」，"
                "或把 project.json 的 allow_skip_sources 设为 true")

    # Total duration vs target (same criterion as QC: target ± tolerance).
    target_dur = safe_float(settings.get("target_duration_sec"))
    if target_dur is None:
        target_dur = safe_float((plan.get("output") or {}).get("target_duration_sec"))
    if target_dur is not None and target_dur > 0 and all(isinstance(c, dict) for c in clips):
        tol = safe_float(settings.get("duration_tolerance_sec"))
        tol = 2.0 if tol is None else tol
        timeline = clip_timeline(plan)
        total = timeline[-1][1] if timeline else 0.0
        if abs(total - target_dur) > tol:
            errors.append(
                f"plan total duration {total:.2f}s not within target "
                f"{target_dur:g}s ±{tol:g}s; split sources into more clips "
                "or adjust clip lengths")

    bound = [str(c.get("subtitle_text") or "").strip() for c in clips
             if isinstance(c, dict) and str(c.get("subtitle_text") or "").strip()]
    if bound != [t.strip() for t in copy_texts]:
        errors.append(
            "subtitle_text sequence must match copy.txt fixed copy exactly and in order; "
            f"plan has {bound!r}, copy.txt has {copy_texts!r}")
    return errors


_VALID_FITS = {"cover", "blur-pad"}
_VALID_TRANSITIONS = {"cut", "fade", "xfade"}
# ffmpeg xfade transition names; anything else is rejected so a plan can
# never inject arbitrary filtergraph syntax via xfade_transition.
_VALID_XFADE_TRANSITIONS = {
    "fade", "fadeblack", "fadewhite", "fadegrays", "dissolve", "pixelize",
    "radial", "circleopen", "circleclose", "circlecrop", "rectcrop",
    "wipeleft", "wiperight", "wipeup", "wipedown",
    "slideleft", "slideright", "slideup", "slidedown",
    "smoothleft", "smoothright", "smoothup", "smoothdown",
    "horzopen", "horzclose", "vertopen", "vertclose",
    "diagbl", "diagbr", "diagtl", "diagtr",
    "hlslice", "hrslice", "vuslice", "vdslice", "distance",
}
_VALID_PRESETS = {
    "ultrafast", "superfast", "veryfast", "faster", "fast",
    "medium", "slow", "slower", "veryslow",
}


def validate_edit_plan(plan: Any, project: Path) -> list[str]:
    """Validate an edit_plan dict; return human-readable errors (empty = ok)."""
    errors: list[str] = []
    if not isinstance(plan, dict):
        return ["edit_plan.json must be a JSON object"]
    out_cfg = plan.get("output") or {}
    if not isinstance(out_cfg, dict):
        errors.append("output must be an object")
        out_cfg = {}
    for key in ("width", "height"):
        value = out_cfg.get(key)
        if value is not None and (not isinstance(value, int) or value < 16 or value > 4096 or value % 2):
            errors.append(f"output.{key} must be an even integer in [16, 4096], got {value!r}")
    fps = out_cfg.get("fps")
    if fps is not None and (safe_float(fps) is None or not 1 <= float(fps) <= 60):
        errors.append(f"output.fps must be in [1, 60], got {fps!r}")
    crf = out_cfg.get("crf")
    if crf is not None and (safe_int(crf) is None or not 0 <= int(crf) <= 51):
        errors.append(f"output.crf must be in [0, 51], got {crf!r}")
    preset = out_cfg.get("preset")
    if preset is not None and str(preset) not in _VALID_PRESETS:
        errors.append(f"output.preset must be one of {sorted(_VALID_PRESETS)}, got {preset!r}")
    if "muted" in out_cfg and not isinstance(out_cfg["muted"], bool):
        errors.append("output.muted must be true or false")
    audio_mode = out_cfg.get("audio_mode") or plan.get("audio_mode")
    if audio_mode is not None and str(audio_mode) not in {"muted", "retain"}:
        errors.append(f"audio_mode must be 'muted' or 'retain', got {audio_mode!r}")
    grade = plan.get("color_grade") or {}
    if isinstance(grade, dict):
        for key, lo, hi in (("brightness", -0.3, 0.3), ("contrast", 0.5, 1.5), ("saturation", 0.0, 2.0)):
            value = grade.get(key)
            if value is not None and (safe_float(value) is None or not lo <= float(value) <= hi):
                errors.append(f"color_grade.{key} must be in [{lo}, {hi}], got {value!r}")
    hw_quality = out_cfg.get("hw_quality")
    if hw_quality is not None and (safe_int(hw_quality) is None or not 0 <= int(hw_quality) <= 51):
        errors.append(f"output.hw_quality must be in [0, 51], got {hw_quality!r}")
    pix_fmt = out_cfg.get("pix_fmt") or out_cfg.get("pixel_format")
    if pix_fmt is not None and str(pix_fmt) not in {"yuv420p", "yuv422p", "yuv444p", "nv12"}:
        errors.append(f"output pix_fmt not allowed: {pix_fmt!r}")
    sub_plan = plan.get("subtitles") or {}
    if not isinstance(sub_plan, dict):
        errors.append("subtitles must be an object")
        sub_plan = {}
    if "enabled" in sub_plan and not isinstance(sub_plan["enabled"], bool):
        errors.append("subtitles.enabled must be true or false")
    if isinstance(sub_plan, dict) and sub_plan.get("srt_path"):
        srt_path = (project / str(sub_plan["srt_path"])).resolve()
        if project.resolve() not in srt_path.parents:
            errors.append("subtitles.srt_path must stay inside the project directory")
    clips = plan.get("clips")
    if not isinstance(clips, list) or not clips:
        errors.append("clips must be a non-empty array")
        return errors
    input_dir = (project / "input" / "original").resolve()
    for idx, clip in enumerate(clips, start=1):
        if not isinstance(clip, dict):
            errors.append(f"clips[{idx}] must be an object")
            continue
        source = str(clip.get("source", "")).strip()
        if not source:
            errors.append(f"clips[{idx}].source is missing")
        else:
            resolved = (input_dir / source).resolve()
            if input_dir not in resolved.parents:
                errors.append(f"clips[{idx}].source escapes input/original/: {source}")
            elif not resolved.exists():
                errors.append(f"clips[{idx}].source not found in input/original/: {source}")
        start = safe_float(clip.get("start"), 0.0)
        end = safe_float(clip.get("end"))
        if start is None or start < 0:
            errors.append(f"clips[{idx}].start must be >= 0, got {clip.get('start')!r}")
        if end is not None and start is not None and end <= start:
            errors.append(f"clips[{idx}] end ({end}) must be after start ({start})")
        speed = safe_float(clip.get("speed"), 1.0)
        if speed is None or not 0.25 <= speed <= 4.0:
            errors.append(f"clips[{idx}].speed must be in [0.25, 4.0], got {clip.get('speed')!r}")
        fit = str(clip.get("fit", "cover"))
        if fit not in _VALID_FITS:
            errors.append(f"clips[{idx}].fit must be one of {sorted(_VALID_FITS)}, got {fit!r}")
        clip_dur = None
        if end is not None and start is not None and speed:
            clip_dur = (end - start) / speed
        for key in ("fade_in", "fade_out"):
            value = clip.get(key)
            if value is not None and (safe_float(value) is None or float(value) < 0
                                      or (clip_dur is not None and float(value) > clip_dur)):
                errors.append(f"clips[{idx}].{key} must be in [0, clip duration], got {value!r}")
        clip_grade = clip.get("color_grade")
        if clip_grade is not None:
            if not isinstance(clip_grade, dict):
                errors.append(f"clips[{idx}].color_grade must be an object")
            else:
                for key, lo, hi in (("brightness", -0.3, 0.3), ("contrast", 0.5, 1.5),
                                    ("saturation", 0.0, 2.0)):
                    value = clip_grade.get(key)
                    if value is not None and (safe_float(value) is None
                                              or not lo <= float(value) <= hi):
                        errors.append(f"clips[{idx}].color_grade.{key} must be in [{lo}, {hi}]")
        if "subtitle_text" in clip and not isinstance(clip["subtitle_text"], str):
            errors.append(f"clips[{idx}].subtitle_text must be a string")
        transition = clip.get("transition_after") or {}
        if not isinstance(transition, dict):
            errors.append(f"clips[{idx}].transition_after must be an object")
        else:
            t_type = str(transition.get("type", "cut")).lower()
            if t_type not in _VALID_TRANSITIONS:
                errors.append(f"clips[{idx}].transition_after.type must be one of {sorted(_VALID_TRANSITIONS)}")
            t_dur = transition.get("duration", 0.0)
            if safe_float(t_dur) is None or float(t_dur) < 0:
                errors.append(f"clips[{idx}].transition_after.duration must be a number >= 0")
            xfade_name = transition.get("xfade_transition")
            if xfade_name is not None and str(xfade_name) not in _VALID_XFADE_TRANSITIONS:
                errors.append(
                    f"clips[{idx}].transition_after.xfade_transition not allowed: {xfade_name!r}")
    return errors


def validate_visual_analysis(data: Any, project: Path | None = None) -> list[str]:
    """visual_analysis.json must carry per-clip observations, not just exist."""
    if not isinstance(data, dict):
        return ["visual_analysis.json must be a JSON object"]
    clips = None
    for key in ("clips", "items", "videos", "analysis"):
        if isinstance(data.get(key), list):
            clips = data[key]
            break
    if not clips:
        return ["visual_analysis.json needs a non-empty 'clips' array with per-clip observations"]
    errors: list[str] = []
    for idx, clip in enumerate(clips, start=1):
        if not isinstance(clip, dict):
            errors.append(f"clips[{idx}] must be an object")
            continue
        if not str(clip.get("source") or clip.get("filename") or clip.get("file") or "").strip():
            errors.append(f"clips[{idx}] is missing source/filename")
        if not str(clip.get("description") or clip.get("content") or clip.get("action") or "").strip():
            errors.append(f"clips[{idx}] is missing description/content")
    if project is not None and not errors:
        expected = {p.name for p in list_input_videos(project)}
        seen = {str(c.get("source") or c.get("filename") or c.get("file") or "").strip()
                for c in clips if isinstance(c, dict)}
        missing = sorted(expected - seen)
        unknown = sorted(seen - expected)
        if missing:
            errors.append(f"visual_analysis missing sources: {', '.join(missing)}")
        if unknown:
            errors.append(f"visual_analysis has unknown sources: {', '.join(unknown)}")
    return errors



def effective_transition_durations(
    transitions: list[dict[str, Any]], seg_durations: list[float], fps: int
) -> list[float]:
    """Overlap duration per join. xfade durations below ~2 frames never
    switch to the next clip (verified: 0.01s at 30fps truncates the video),
    so cut joins become a minimum-length fade instead."""
    frame = 1.0 / max(fps, 1)
    durations: list[float] = []
    running = seg_durations[0] if seg_durations else 0.0
    for i in range(1, len(seg_durations)):
        tr = transitions[i - 1] if i - 1 < len(transitions) else {}
        tr_type = str(tr.get("type", "cut")).lower()
        tr_dur = safe_float(tr.get("duration"), 0.0) or 0.0
        if tr_type != "xfade" or tr_dur <= 0:
            tr_dur = frame  # cut join: one-frame minimum overlap only
            floor = frame
        else:
            floor = 2.0 * frame  # xfade below ~2 frames truncates the video
        tr_dur = max(floor, min(tr_dur, running * 0.45, seg_durations[i] * 0.45))
        durations.append(tr_dur)
        running = running + seg_durations[i] - tr_dur
    return durations


def clip_timeline(plan: dict[str, Any]) -> list[tuple[float, float]]:
    """(start, end) of every clip on the output timeline, transitions included."""
    clips = plan.get("clips") or []
    fps = int((plan.get("output") or {}).get("fps", 30))
    durations: list[float] = []
    transitions: list[dict[str, Any]] = []
    for clip in clips:
        start = safe_float(clip.get("start"), 0.0) or 0.0
        end = safe_float(clip.get("end"))
        speed = safe_float(clip.get("speed"), 1.0) or 1.0
        durations.append(max(0.0, ((end or start) - start) / speed))
        transitions.append(clip.get("transition_after") or {"type": "cut", "duration": 0.0})
    has_xfade = any(
        str(t.get("type", "cut")).lower() == "xfade" and (safe_float(t.get("duration"), 0.0) or 0.0) > 0
        for t in transitions[:-1]
    )
    overlaps = effective_transition_durations(transitions, durations, fps) if has_xfade else [0.0] * max(0, len(clips) - 1)
    timeline: list[tuple[float, float]] = []
    cursor = 0.0
    for i, dur in enumerate(durations):
        timeline.append((round(cursor, 3), round(cursor + dur, 3)))
        cursor += dur - (overlaps[i] if i < len(overlaps) else 0.0)
    return timeline


def plan_bound_subtitles(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Subtitle entries derived from clips' subtitle_text (bound to shots).

    Consecutive clips carrying the same text merge into one entry, so a line
    can span two short clips. Times follow the clip timeline automatically.
    """
    clips = plan.get("clips") or []
    timeline = clip_timeline(plan)
    entries: list[dict[str, Any]] = []
    for i, (clip, (start, end)) in enumerate(zip(clips, timeline)):
        text = str(clip.get("subtitle_text") or "").strip()
        if not text:
            continue
        # Clamp to the next clip's start (= transition start) so xfade
        # overlaps never make consecutive subtitles overlap.
        next_start = timeline[i + 1][0] if i + 1 < len(timeline) else end
        clamped_end = min(end, next_start) if next_start > start else end
        if entries and entries[-1]["text"] == text and abs(entries[-1]["end"] - start) < 0.15:
            entries[-1]["end"] = clamped_end
        else:
            entries.append({"text": text, "start": start, "end": clamped_end,
                            "source": str(clip.get("source", ""))})
    return entries


def _read_task_texts(project: Path) -> list[str]:
    """Return [project_task_text, root_task_text] (whichever exist) so project overrides root."""
    texts: list[str] = []
    for candidate in (project / "TASK.md", ROOT / "TASK.md"):
        if candidate.exists():
            texts.append(candidate.read_text(encoding="utf-8", errors="replace"))
    return texts


def detect_audio_mode(
    project: Path,
    config: dict[str, Any],
    plan: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Return (muted, source). The user's project.json always wins over a
    plan the model wrote; a conflicting plan is overridden with a warning.

    Precedence: project.json audio_mode/muted > edit_plan > TASK.md > config.
    """
    settings = read_project_settings(project)
    project_muted: bool | None = None
    mode = str(settings.get("audio_mode") or "")
    if mode in {"muted", "retain"}:
        project_muted = mode == "muted"
    elif isinstance(settings.get("muted"), bool):
        project_muted = bool(settings["muted"])
    plan_muted: bool | None = None
    if isinstance(plan, dict):
        out_cfg = plan.get("output") or {}
        if isinstance(out_cfg.get("muted"), bool):
            plan_muted = bool(out_cfg["muted"])
        else:
            pmode = str(out_cfg.get("audio_mode") or plan.get("audio_mode") or "")
            if pmode in {"muted", "retain"}:
                plan_muted = pmode == "muted"
    if project_muted is not None:
        if plan_muted is not None and plan_muted != project_muted:
            print("[audio] WARNING: edit_plan audio mode conflicts with "
                  "project.json; project.json wins", flush=True)
        return project_muted, "project.json.audio_mode"
    if plan_muted is not None:
        return plan_muted, "edit_plan.output.muted"
    mute_re = re.compile(r"音频[^。\n]*完全静音|必须没有音频流|删除音频流|音轨数量为\s*0|无音频流")
    unmute_re = re.compile(r"音频[^。\n]*(?:保留原声|保留音频)")
    for text in _read_task_texts(project):
        # Ignore option lists containing both "保留原声" and "完全静音"
        lines = [ln for ln in text.splitlines() if not ("保留原声" in ln and "完全静音" in ln)]
        filtered = "\n".join(lines)
        if mute_re.search(filtered):
            return True, "TASK.md"
        if unmute_re.search(filtered):
            return False, "TASK.md"
    return bool(config.get("audio", {}).get("default_mode") == "muted"), "config"


def detect_task_muted(project: Path, config: dict[str, Any]) -> bool:
    return detect_audio_mode(project, config)[0]


def detect_task_target_duration(project: Path) -> float | None:
    settings = read_project_settings(project)
    value = safe_float(settings.get("target_duration_sec"))
    if value is not None and value > 0:
        return value
    for text in _read_task_texts(project):
        m = re.search(r"目标时长[：:]\s*(?:约\s*)?(\d+(?:\.\d+)?)\s*秒", text)
        if m:
            return float(m.group(1))
    return None

#!/usr/bin/env python3
"""Shared utilities for FoodVideoStudio pipeline scripts (Python 3 stdlib only)."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import json
import re
import shutil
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
STATUSES = ["PENDING", "RUNNING", "PASSED", "FAILED", "BLOCKED", "NOT_VERIFIED"]
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".m4v", ".webm", ".mts", ".m2ts"}
EVIDENCE_TYPES = {"ASR", "VISUAL", "USER", "INFERENCE"}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_config(config_path: Path | None = None) -> dict[str, Any]:
    path = config_path or DEFAULT_CONFIG_PATH
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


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


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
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
    if "stages" not in state or not isinstance(state["stages"], dict):
        state["stages"] = {s: {"status": "PENDING"} for s in STAGES}
    for s in STAGES:
        state["stages"].setdefault(s, {"status": "PENDING"})

    now = utc_now_iso()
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
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        with log_file.open("a", encoding="utf-8") as f:
            f.write(f"\n=== [{utc_now_iso()}] CMD ===\n")
            f.write(" ".join(cmd) + "\n")
            f.write(f"EXIT: {result.returncode}\n")
            if result.stdout:
                f.write("--- STDOUT ---\n" + result.stdout + "\n")
            if result.stderr:
                f.write("--- STDERR ---\n" + result.stderr + "\n")
    return result


def find_tool(name: str) -> str | None:
    return shutil.which(name)


def list_input_videos(project: Path) -> list[Path]:
    input_dir = project / "input" / "original"
    if not input_dir.exists():
        return []
    files = [
        p
        for p in sorted(input_dir.iterdir(), key=lambda x: x.name.lower())
        if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS
    ]
    return files


def probe_media(path: Path, log_file: Path | None = None) -> tuple[dict[str, Any] | None, str | None]:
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
    res = run_cmd(cmd, log_file=log_file)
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
            return round(num / den, 4) if den != 0 else None
        except ValueError:
            return None
    try:
        return round(float(value), 4)
    except ValueError:
        return None


def safe_float(value: Any, default: float | None = None) -> float | None:
    if value is None or value == "" or value == "N/A":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def safe_int(value: Any, default: int | None = None) -> int | None:
    if value is None or value == "" or value == "N/A":
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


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


def srt_items_to_ass(
    items: list[dict[str, Any]],
    width: int,
    height: int,
    style_cfg: dict[str, Any],
) -> str:
    font_name = style_cfg.get("font_name", "Microsoft YaHei")
    font_size = int(style_cfg.get("font_size", 72))
    bold = -1 if style_cfg.get("bold", True) else 0
    primary = style_cfg.get("primary_color", "&H00FFFFFF")
    outline_color = style_cfg.get("outline_color", "&H00141414")
    back_color = style_cfg.get("back_color", "&H80000000")
    outline = float(style_cfg.get("outline", 4))
    shadow = float(style_cfg.get("shadow", 2))
    alignment = int(style_cfg.get("alignment", 2))
    margin_l = int(style_cfg.get("margin_l", 60))
    margin_r = int(style_cfg.get("margin_r", 60))
    margin_v = int(style_cfg.get("margin_v", 260))

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font_name},{font_size},{primary},&H000000FF,{outline_color},{back_color},{bold},0,0,0,100,100,0,0,1,{outline},{shadow},{alignment},{margin_l},{margin_r},{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events: list[str] = []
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


def _read_task_texts(project: Path) -> list[str]:
    """Return [project_task_text, root_task_text] (whichever exist) so project overrides root."""
    texts: list[str] = []
    for candidate in (project / "TASK.md", ROOT / "TASK.md"):
        if candidate.exists():
            texts.append(candidate.read_text(encoding="utf-8", errors="replace"))
    return texts


def detect_task_muted(project: Path, config: dict[str, Any]) -> bool:
    """Detect audio mode from project TASK.md first, then root TASK.md, then config."""
    mute_re = re.compile(r"音频[^。\n]*完全静音|必须没有音频流|删除音频流|音轨数量为\s*0|无音频流")
    unmute_re = re.compile(r"音频[^。\n]*(?:保留原声|保留音频)")
    for text in _read_task_texts(project):
        # Ignore option lists containing both "保留原声" and "完全静音"
        lines = [ln for ln in text.splitlines() if not ("保留原声" in ln and "完全静音" in ln)]
        filtered = "\n".join(lines)
        if mute_re.search(filtered):
            return True
        if unmute_re.search(filtered):
            return False
    return bool(config.get("audio", {}).get("default_mode") == "muted")


def detect_task_target_duration(project: Path) -> float | None:
    for text in _read_task_texts(project):
        m = re.search(r"目标时长[：:]\s*(?:约\s*)?(\d+(?:\.\d+)?)\s*秒", text)
        if m:
            return float(m.group(1))
    return None

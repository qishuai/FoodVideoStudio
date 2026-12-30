#!/usr/bin/env python3
"""Environment self-check: python, ffmpeg, ffprobe, encoders, config.

Run this first when the pipeline fails on a new machine or launcher:
    python scripts/doctor.py [--config path]
Exit code 0 = ready to render, 1 = something required is missing.
"""
from __future__ import annotations

import argparse
import platform
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fvs_common import load_config, run_cmd, validated_tool  # noqa: E402
from stage_env import DEFAULT_ENCODER_PRIORITY, _test_encode  # noqa: E402


def _validated_tool(name: str, cfg: dict) -> tuple[str | None, str]:
    """Resolve a tool; an explicitly configured but invalid path is an error,
    never a silent fallback to a different binary."""
    path, err = validated_tool(name, cfg)
    if err:
        return None, err
    res = run_cmd([path, "-version"], timeout=30)
    first = ((res.stdout or res.stderr or "").strip().splitlines() or ["?"])[0]
    return path, first


def main() -> int:
    parser = argparse.ArgumentParser(description="FoodVideoStudio environment self-check")
    parser.add_argument("--config", type=Path, default=None, help="Optional config JSON path")
    args = parser.parse_args()
    try:
        cfg = load_config(args.config)
    except Exception as exc:
        print(f"Config: FAILED to load ({exc})")
        return 1
    ok = True
    print(f"Python : {platform.python_version()} ({sys.executable})")
    if sys.version_info < (3, 10):
        print("  !! Python 3.10+ required")
        ok = False
    tools: dict[str, str | None] = {}
    for name in ("ffmpeg", "ffprobe"):
        path, detail = _validated_tool(name, cfg)
        tools[name] = path
        if not path:
            print(f"{name:7}: {detail} (set FVS_{name.upper()} env var or config.tools.{name})")
            ok = False
        else:
            print(f"{name:7}: {path}\n         {detail}")
    ffmpeg = tools.get("ffmpeg")
    if ffmpeg:
        video_cfg = cfg.get("video") or {}
        priority = video_cfg.get("encoder_priority", DEFAULT_ENCODER_PRIORITY)
        if not isinstance(priority, list) or not priority or not all(isinstance(e, str) for e in priority):
            print("Encoders: config video.encoder_priority must be a non-empty list of strings")
            ok = False
            priority = []
        res = run_cmd([ffmpeg, "-hide_banner", "-encoders"], timeout=30)
        if res.returncode != 0:
            print(f"Encoders: ffmpeg -encoders failed (exit {res.returncode})")
            ok = False
            listed: set[str] = set()
        else:
            listed = {line.split()[1] for line in res.stdout.splitlines()
                      if len(line.split()) >= 2 and line.split()[0].startswith("V")}
        print(f"Encoders (priority order): {[(e, e in listed) for e in priority]}")
        # Trial-encode at the real output resolution: listed != working, and
        # some hardware encoders pass small sizes but fail at 1080x1920.
        width = int(video_cfg.get("width", 2160))
        height = int(video_cfg.get("height", 3840))
        fps = int(video_cfg.get("fps", 30))
        working: list[str] = []
        for enc in priority:
            if enc not in listed:
                continue
            # Same production-spec trial encode as ENV so doctor and the
            # pipeline never disagree about which encoders actually work.
            result = _test_encode(
                ffmpeg, enc, None, width=width, height=height, fps=fps,
                preset=str(video_cfg.get("preset", "medium")),
                crf=int(video_cfg.get("crf", 18)),
                hw_quality=int(video_cfg.get("hw_quality", 18)),
            )
            passed = bool(result["passed"])
            print(f"Trial encode {enc} @{width}x{height}: {'ok' if passed else 'FAILED'}")
            if passed:
                working.append(enc)
        if not working:
            print("Encoders: no H.264 encoder passed a real trial encode")
            ok = False
        res_f = run_cmd([ffmpeg, "-hide_banner", "-filters"], timeout=30)
        if res_f.returncode != 0:
            print(f"Filters: ffmpeg -filters failed (exit {res_f.returncode})")
            ok = False
            listed_f: set[str] = set()
        else:
            listed_f = {line.split()[1] for line in res_f.stdout.splitlines() if len(line.split()) >= 2}
        for name in ("zscale", "tonemap", "loudnorm", "ass"):
            print(f"Filter {name}: {'ok' if name in listed_f else 'MISSING'}")
            if name not in listed_f:
                ok = False
    print("READY" if ok else "NOT READY")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

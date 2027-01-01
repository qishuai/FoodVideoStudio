#!/usr/bin/env python3
"""Local-shot screening & adaptive frame candidate selection (stdlib only).

Runs ONE ffmpeg decode pass per source video that combines:
  - blackdetect  -> black / near-black intervals
  - freezedetect -> frozen (near-identical) intervals
  - signalstats  -> per-frame luma/contrast profile (YAVG, YMIN, YMAX)
  - scdet        -> scene-change score (threshold triggers a log line)

From that single pass it derives:
  - bad ranges (black, freeze, over/under-exposure) that should be skipped
    when picking AI candidate frames;
  - scene-change timestamps that deserve extra candidate frames;
  - an adaptive candidate-timestamp list: denser around action/scene-change,
    sparser in long static stretches, still covering the whole clip so the
    model never loses a shot.

Design contract (AGENTS.md §5):
  - Local algorithms only PRE-FILTER; they never replace AI understanding.
  - Static shots (finished-dish display, plating close-ups) are NOT dropped
    just because they are static; freeze detection only thins candidate
    density inside long frozen stretches, it never marks the whole clip bad.
  - Every candidate keeps its source filename + accurate timestamp so the
    mapping frame -> (source, t) is always recoverable.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any

from fvs_common import (
    probe_media,
    safe_float,
)


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class ScreenInterval:
    """A continuous interval flagged by a local detector."""
    start: float
    end: float
    kind: str  # "black" | "freeze" | "overexposed" | "underexposed"
    detail: str = ""

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass
class ScreenProfile:
    """Per-clip screening result, ready to JSON-serialise."""
    filename: str
    duration_sec: float
    black: list[dict[str, Any]] = field(default_factory=list)
    freeze: list[dict[str, Any]] = field(default_factory=list)
    scene_changes: list[float] = field(default_factory=list)
    yavg_samples: list[dict[str, float]] = field(default_factory=list)
    overexposed: list[dict[str, Any]] = field(default_factory=list)
    underexposed: list[dict[str, Any]] = field(default_factory=list)
    candidate_timestamps: list[float] = field(default_factory=list)
    stats: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# ffmpeg output parsers
# ---------------------------------------------------------------------------

_BLACK_RE = re.compile(
    r"black_start:(?P<start>[\d.]+)\s+black_end:(?P<end>[\d.]+)"
)
# Real ffmpeg (vf_scdet) log line:
#   [Parsed_scdet_3 @ ..] lavfi.scd.score: 15.625, lavfi.scd.time: 2
_SCDET_RE = re.compile(
    r"lavfi\.scd\.score:\s*(?P<score>[\d.]+)\s*,\s*lavfi\.scd\.time:\s*(?P<time>[\d.]+)"
)


def _parse_blackdetect(stderr: str) -> list[ScreenInterval]:
    out: list[ScreenInterval] = []
    for m in _BLACK_RE.finditer(stderr):
        s = safe_float(m.group("start"))
        e = safe_float(m.group("end"))
        if s is not None and e is not None and e > s:
            out.append(ScreenInterval(s, e, "black"))
    return out


def _parse_freezedetect(stderr: str, duration: float | None = None) -> list[ScreenInterval]:
    """Reconstruct [start,end] freeze intervals from freeze_start/freeze_end
    log lines. A freeze that runs to the end of the clip never emits
    freeze_end, so an open interval is closed at `duration` when known."""
    intervals: list[ScreenInterval] = []
    cur_start: float | None = None
    for line in stderr.splitlines():
        if "freeze_start" in line:
            m = re.search(r"freeze_start:\s*(?P<t>[\d.]+)", line)
            if m:
                cur_start = safe_float(m.group("t"))
        elif "freeze_end" in line and cur_start is not None:
            m = re.search(r"freeze_end:\s*(?P<t>[\d.]+)", line)
            if m:
                end = safe_float(m.group("t"))
                if end is not None and end > cur_start:
                    intervals.append(ScreenInterval(cur_start, end, "freeze"))
                cur_start = None
    if cur_start is not None and duration is not None and duration > cur_start:
        intervals.append(ScreenInterval(cur_start, duration, "freeze"))
    return intervals


def _parse_scdet(stderr: str) -> list[float]:
    out: list[float] = []
    for m in _SCDET_RE.finditer(stderr):
        t = safe_float(m.group("time"))
        if t is not None:
            out.append(round(t, 3))
    return sorted(set(out))


def _parse_signalstats(text: str) -> list[dict[str, float]]:
    """Parse metadata=print output.

    Real ffmpeg format (each frame spans 2+ lines):
        [Parsed_metadata_1 @ ..] frame:0    pts:0       pts_time:0
        [Parsed_metadata_1 @ ..] lavfi.signalstats.YAVG=126.497
        [Parsed_metadata_1 @ ..] lavfi.signalstats.YMIN=10.0
        [Parsed_metadata_1 @ ..] lavfi.signalstats.YMAX=240.0
    """
    samples: list[dict[str, float]] = []
    frame_ts: float | None = None
    yavg = ymin = ymax = None

    def _flush() -> None:
        nonlocal frame_ts, yavg, ymin, ymax
        if frame_ts is not None and yavg is not None:
            samples.append({
                "t": round(frame_ts, 3),
                "yavg": round(yavg, 2),
                "ymin": round(ymin or 0.0, 2),
                "ymax": round(ymax or 255.0, 2),
            })
        frame_ts, yavg, ymin, ymax = None, None, None, None

    for raw in text.splitlines():
        line = raw.strip()
        if "frame:" in line and "pts_time:" in line:
            _flush()
            m2 = re.search(r"pts_time:([\d.]+)", line)
            frame_ts = safe_float(m2.group(1)) if m2 else None
            continue
        m = re.search(r"lavfi\.signalstats\.YAVG=([\d.]+)", line)
        if m:
            yavg = safe_float(m.group(1))
            continue
        m = re.search(r"lavfi\.signalstats\.YMIN=([\d.]+)", line)
        if m:
            ymin = safe_float(m.group(1))
            continue
        m = re.search(r"lavfi\.signalstats\.YMAX=([\d.]+)", line)
        if m:
            ymax = safe_float(m.group(1))
            continue
    _flush()
    return samples


# ---------------------------------------------------------------------------
# Exposure classification from signalstats samples
# ---------------------------------------------------------------------------

def _exposure_intervals(
    samples: list[dict[str, float]],
    over_yavg: float = 235.0,
    under_yavg: float = 18.0,
    min_dur: float = 0.4,
) -> tuple[list[ScreenInterval], list[ScreenInterval]]:
    """Group consecutive frames whose YAVG is outside [under, over].
    signalstats YAVG is on 0-255 scale for SDR. HDR source is tone-mapped
    upstream (in stage_frames), so the numbers here are SDR-representative."""
    over: list[ScreenInterval] = []
    under: list[ScreenInterval] = []
    cur_over_start: float | None = None
    cur_under_start: float | None = None
    prev_t: float | None = None
    for s in samples:
        t = s["t"]
        yavg = s["yavg"]
        if yavg >= over_yavg:
            if cur_over_start is None:
                cur_over_start = t
        else:
            if cur_over_start is not None and t - cur_over_start >= min_dur:
                over.append(ScreenInterval(cur_over_start, t, "overexposed"))
            cur_over_start = None
        if yavg <= under_yavg:
            if cur_under_start is None:
                cur_under_start = t
        else:
            if cur_under_start is not None and t - cur_under_start >= min_dur:
                under.append(ScreenInterval(cur_under_start, t, "underexposed"))
            cur_under_start = None
        prev_t = t
    # flush tails (end of clip)
    if cur_over_start is not None and prev_t is not None and prev_t - cur_over_start >= min_dur:
        over.append(ScreenInterval(cur_over_start, prev_t, "overexposed"))
    if cur_under_start is not None and prev_t is not None and prev_t - cur_under_start >= min_dur:
        under.append(ScreenInterval(cur_under_start, prev_t, "underexposed"))
    return over, under


# ---------------------------------------------------------------------------
# Adaptive candidate timestamps
# ---------------------------------------------------------------------------

def _merge_sorted(points: list[float], tol: float = 0.15) -> list[float]:
    out: list[float] = []
    for p in sorted(points):
        if not out or abs(p - out[-1]) > tol:
            out.append(round(p, 3))
    return out


def adaptive_timestamps(
    duration: float,
    scene_changes: list[float],
    bad_intervals: list[ScreenInterval],
    base_interval: float = 1.0,
    min_frames: int = 2,
    max_frames: int = 24,
    scene_radius: float = 0.6,
    static_sparsify: float = 2.5,
) -> list[float]:
    """Pick candidate timestamps covering the clip.

    Rules:
      1. Base grid every base_interval seconds.
      2. Around each scene-change, add a frame ±scene_radius (clamped).
      3. Inside long frozen stretches (>2s), keep only 1 frame per
         static_sparsify seconds (static dish shots still represented,
         just not densely re-sampled).
      4. Never place a candidate inside a pure-black interval.
      5. Clamp to [0, duration]; dedupe within 0.15s; cap at max_frames.
    """
    if duration <= 0:
        return [0.0]

    # 1. base grid
    grid: list[float] = []
    step = max(base_interval, 0.25)
    t = step * 0.5  # offset so we don't always land on the very edge
    while t < duration:
        grid.append(t)
        t += step

    # 2. scene-change neighbours
    pts: list[float] = list(grid)
    for sc in scene_changes:
        for offset in (-scene_radius, scene_radius * 0.5):
            cand = sc + offset
            if 0.0 <= cand <= duration:
                pts.append(cand)

    # 3. sparsify inside frozen stretches: keep the first point, then one
    #    point per static_sparsify seconds (static dish shots stay covered).
    freeze = sorted([iv for iv in bad_intervals if iv.kind == "freeze"],
                    key=lambda iv: iv.start)
    if freeze:
        sparse: list[float] = []
        last_kept: dict[int, float] = {}
        for p in pts:
            hit = next((iv for iv in freeze if iv.start <= p <= iv.end), None)
            if hit is None:
                sparse.append(p)
                continue
            last = last_kept.get(id(hit))
            if last is None or (p - last) >= static_sparsify - 1e-9:
                sparse.append(p)
                last_kept[id(hit)] = p
        pts = sparse

    # 4. drop candidates inside pure-black intervals
    black = [iv for iv in bad_intervals if iv.kind == "black"]
    if black:
        pts = [p for p in pts
               if not any(iv.start <= p <= iv.end for iv in black)]

    # always keep first & last so opening/closing framing stays available,
    # nudged out of black ranges so the forced endpoint is never a black frame
    first_pt = _nudge_out_of_black(0.0, black, duration)
    last_pt = _nudge_out_of_black(max(0.0, duration - 0.1), black, duration)
    pts.extend([first_pt, last_pt])
    pts = _merge_sorted(pts, tol=0.15)
    # merge drops a point within 0.15s of the previous one; keep the forced
    # endpoints by replacing the near-duplicate instead of losing the endpoint
    if pts and first_pt not in pts and abs(pts[0] - first_pt) <= 0.15 + 1e-9:
        pts[0] = first_pt
    if (len(pts) > 1 and last_pt not in pts and pts[-1] != first_pt
            and abs(pts[-1] - last_pt) <= 0.15 + 1e-9):
        pts[-1] = last_pt
    pts = sorted(set(pts))

    # 5. cap: endpoints and the points nearest to each scene change are
    #    forced in first, remaining slots are filled evenly.
    if len(pts) > max_frames:
        forced_idx: list[int] = []
        for value in [pts[0], pts[-1]]:
            i = pts.index(value)
            if i not in forced_idx:
                forced_idx.append(i)
        for sc in sorted(scene_changes):
            i = min(range(len(pts)), key=lambda k: abs(pts[k] - sc))
            if i not in forced_idx:
                forced_idx.append(i)
        forced_idx = forced_idx[:max_frames]
        slots = max_frames - len(forced_idx)
        rest_idx = [i for i in range(len(pts)) if i not in forced_idx]
        pick = list(forced_idx)
        if slots > 0 and rest_idx:
            step = len(rest_idx) / slots
            for k in range(slots):
                j = min(len(rest_idx) - 1, int(k * step))
                if rest_idx[j] not in pick:
                    pick.append(rest_idx[j])
        pts = [pts[i] for i in sorted(set(pick))][:max_frames]

    # enforce min (keep the added point out of pure-black as well)
    while len(pts) < min_frames and duration > 0.2:
        extra = round(duration * (len(pts) + 1) / (min_frames + 1), 3)
        extra = _nudge_out_of_black(extra, black, duration)
        if extra in pts:
            break
        pts.append(extra)
        pts = sorted(pts)

    return [round(p, 3) for p in sorted(pts)]


def _nudge_out_of_black(p: float, black: list[ScreenInterval], duration: float) -> float:
    """Move a forced endpoint out of a black range: after the range if there is
    room, else just before it, else leave as-is (clip is all black)."""
    for iv in black:
        if iv.start <= p <= iv.end:
            if iv.end + 0.1 <= duration:
                return round(iv.end + 0.1, 3)
            if iv.start - 0.1 >= 0:
                return round(iv.start - 0.1, 3)
    return p


# ---------------------------------------------------------------------------
# Main screening entry
# ---------------------------------------------------------------------------

_HDR_TO_SDR = (
    "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
    "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p"
)


def build_filter_chain(is_hdr: bool, config: dict[str, Any] | None = None) -> str:
    """Single-pass analysis filter chain (blackdetect + freezedetect +
    signalstats + scdet + YAVG metadata print).

    scale runs BEFORE the HDR tone-map so a 4K HDR source is not tone-mapped
    at full resolution for every frame just to analyse it at analysis_width.
    The metrics (YAVG / difference based) are scale-insensitive.
    """
    sc = (config or {}).get("shot_screen") or {}
    black_d = float(sc.get("black_min_duration", 0.2))
    black_pix = float(sc.get("black_pix_th", 0.10))
    freeze_noise = str(sc.get("freeze_noise_db", "-50"))
    freeze_dur = float(sc.get("freeze_min_duration", 2.0))
    scdet_th = float(sc.get("scdet_threshold", 10.0))
    analysis_w = int(sc.get("analysis_width", 320))
    parts: list[str] = []
    if analysis_w > 0:
        parts.append(f"scale={analysis_w}:-2")
    if is_hdr:
        parts.append(_HDR_TO_SDR)
    # format=yuv420p keeps signalstats YAVG on the 0-255 scale even for
    # untagged 10-bit sources.
    parts.append("format=yuv420p")
    parts.append(f"blackdetect=d={black_d}:pix_th={black_pix}")
    parts.append(f"freezedetect=n={freeze_noise}dB:d={freeze_dur}")
    parts.append("signalstats")
    parts.append(f"scdet=threshold={scdet_th}")
    # Only YAVG is consumed; printing all ~28 signalstats keys per frame
    # bloats stderr (and any log it lands in) by an order of magnitude.
    parts.append("metadata=print:key=lavfi.signalstats.YAVG")
    return ",".join(parts)


def screen_clip(
    ffmpeg: str,
    src: Path,
    duration: float,
    is_hdr: bool,
    config: dict[str, Any] | None = None,
    log_file: Path | None = None,
) -> ScreenProfile:
    """Run the single-pass local screening on one source video."""
    from fvs_common import run_cmd  # local import to avoid cycle

    cfg = config or {}
    sc = cfg.get("shot_screen") or {}
    over_yavg = float(sc.get("over_yavg", 235.0))
    under_yavg = float(sc.get("under_yavg", 18.0))

    cmd = [
        ffmpeg, "-hide_banner", "-nostats",
        "-i", str(src),
        "-vf", build_filter_chain(is_hdr, cfg),
        "-f", "null", "-",
    ]
    res = run_cmd(cmd, log_file=None, timeout=max(120, int(duration * 4) + 60))
    if log_file is not None:
        try:
            from fvs_common import utc_now_iso
            with log_file.open("a", encoding="utf-8") as f:
                f.write(f"\n=== [{utc_now_iso()}] SHOT_SCREEN ===\n")
                f.write(" ".join(cmd) + f"\nEXIT: {res.returncode}\n")
                if res.returncode != 0:
                    f.write((res.stderr or "")[-2000:] + "\n")
        except OSError:
            pass

    profile = ScreenProfile(
        filename=src.name,
        duration_sec=round(duration, 3),
    )
    if res.returncode != 0:
        # screening failed -> fall back to neutral timestamps; never block FRAMES.
        profile.stats = {"screening_ok": 0.0, "error": 1.0}
        return profile

    black = _parse_blackdetect(res.stderr or "")
    freeze = _parse_freezedetect(res.stderr or "", duration=duration)
    sc_changes = _parse_scdet(res.stderr or "")
    # metadata=print emits to stderr (merged with other filter logs), so
    # parse from combined output instead of stdout.
    combined = (res.stdout or "") + "\n" + (res.stderr or "")
    samples = _parse_signalstats(combined)
    over, under = _exposure_intervals(samples, over_yavg=over_yavg,
                                      under_yavg=under_yavg)

    profile.black = [asdict(iv) for iv in black]
    profile.freeze = [asdict(iv) for iv in freeze]
    profile.scene_changes = sc_changes
    profile.yavg_samples = samples[:: max(1, len(samples) // 200)]  # cap stored samples
    profile.overexposed = [asdict(iv) for iv in over]
    profile.underexposed = [asdict(iv) for iv in under]
    profile.stats = {
        "screening_ok": 1.0,
        "black_intervals": float(len(black)),
        "freeze_intervals": float(len(freeze)),
        "scene_changes": float(len(sc_changes)),
        "overexposed_intervals": float(len(over)),
        "underexposed_intervals": float(len(under)),
        "samples": float(len(samples)),
    }
    return profile


def candidate_timestamps_for_profile(
    profile: ScreenProfile,
    cfg: dict[str, Any] | None = None,
    base_interval: float | None = None,
    min_frames: int | None = None,
    max_frames: int | None = None,
) -> list[float]:
    """Derive adaptive candidate timestamps from a ScreenProfile.

    base_interval/min_frames/max_frames override the config values (stage_frames
    raises the density in model mode and must pass those effective numbers).
    """
    fcfg = (cfg or {}).get("frames") or {}
    sc = (cfg or {}).get("shot_screen") or {}
    interval = float(base_interval if base_interval is not None
                     else fcfg.get("interval_sec", 1.0))
    min_n = int(min_frames if min_frames is not None
                else fcfg.get("min_frames_per_clip", 2))
    max_n = int(max_frames if max_frames is not None
                else fcfg.get("max_frames_per_clip", 12))
    bad = [ScreenInterval(**iv) for iv in (profile.black + profile.freeze
                                         + profile.overexposed + profile.underexposed)]
    return adaptive_timestamps(
        profile.duration_sec,
        profile.scene_changes,
        bad,
        base_interval=interval,
        min_frames=min_n,
        max_frames=max_n,
        scene_radius=float(sc.get("scene_radius_sec", 0.6)),
        static_sparsify=float(sc.get("static_sparsify_sec", 2.5)),
    )


# ---------------------------------------------------------------------------
# CLI self-test
# ---------------------------------------------------------------------------

def main() -> int:  # pragma: no cover
    import argparse
    import sys
    from fvs_common import find_tool
    ap = argparse.ArgumentParser(description="Local shot screening probe")
    ap.add_argument("video", type=Path)
    ap.add_argument("--config", type=Path, default=None)
    args = ap.parse_args()
    cfg = json.loads(args.config.read_text(encoding="utf-8-sig")) if args.config else {}
    ffmpeg = find_tool("ffmpeg", cfg)
    if not ffmpeg:
        print("ffmpeg not found")
        return 1
    probe, err = probe_media(args.video, config=cfg)
    if err or not probe:
        print(f"probe failed: {err}")
        return 1
    streams = probe.get("streams") or []
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    dur = safe_float((probe.get("format") or {}).get("duration")) or 0.0
    transfer = str((v_stream or {}).get("color_transfer") or "")
    is_hdr = transfer in {"smpte2084", "arib-std-b67"}
    prof = screen_clip(ffmpeg, args.video, dur, is_hdr, cfg)
    ts = candidate_timestamps_for_profile(prof, cfg)
    prof.candidate_timestamps = ts
    print(json.dumps(prof.to_dict(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

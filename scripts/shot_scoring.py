#!/usr/bin/env python3
"""Unified shot scoring & candidate ranking.

Input:
  - frames_manifest.json (from FRAMES stage, now includes shot_screen profiles)
  - visual_analysis.json (optional AI understanding, if present)

Output:
  - work/shot_candidates.json: ranked candidate shots with per-dimension scores,
    reasons, and a narrative-coverage score (so we don't just pick top-N by
    score but preserve cooking-story completeness).

Weights are configurable via project.json / default.json under "scoring".
Defaults follow the spec:
  action_completeness 25, clarity 20, appeal 20, step_value 15,
  stability 10, diversity 10.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any

from fvs_common import read_json, write_json


DEFAULT_WEIGHTS: dict[str, float] = {
    "action_completeness": 0.25,
    "clarity": 0.20,
    "appeal": 0.20,
    "step_value": 0.15,
    "stability": 0.10,
    "diversity": 0.10,
}

# Cooking narrative stages (ordered) — used to compute story coverage.
NARRATIVE_STAGES = [
    "ingredient_prep",   # 食材准备
    "cutting",            # 切菜
    "washing",            # 清洗
    "heating_pan",        # 热锅
    "pour_ingredient",   # 倒入食材
    "stir_fry",           # 翻炒
    "seasoning",          # 调味
    "cooking_done",       # 烹饪完成
    "plating",            # 装盘
    "final_dish",         # 成品展示
    "other",              # 其他
]


@dataclass
class CandidateShot:
    source: str
    clip_index: int
    start_sec: float
    end_sec: float
    duration_sec: float
    thumbnail: str | None = None
    id: str = ""  # stable unique key: "<source>@<frame_time>"
    # local-screening derived scores (0..1)
    local_scores: dict[str, float] = field(default_factory=dict)
    # AI-derived scores (0..1), if AI analysis is available
    ai_scores: dict[str, float] = field(default_factory=dict)
    # combined final score
    final_score: float = 0.0
    reasons: list[str] = field(default_factory=list)
    narrative_stage: str = "other"
    duplicate_of: str | None = None  # id of a near-duplicate shot

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# Guardrail floor for a usable clip (AGENTS.md §5: each clip 0.8-3.5s).
MIN_CLIP_SEC = 0.8
MAX_CLIP_SEC = 3.5
# Same-source clips overlapping more than this share the same footage.
OVERLAP_TOL_SEC = 0.3
# Dimensions an AI observation may score (0..1).
SCORE_KEYS = ("clarity", "appeal", "stability", "action_completeness",
              "step_value", "diversity")


def _valid_score(raw: Any) -> float | None:
    """AI scores must be finite numbers in [0, 1]; anything else is ignored
    (a 0-100 scale or garbage text would otherwise dominate the ranking)."""
    if isinstance(raw, bool) or raw is None:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if value != value or not 0.0 <= value <= 1.0:
        return None
    return value


def find_overlapping_pairs(
    candidates: list[dict[str, Any]], tol: float = OVERLAP_TOL_SEC
) -> list[tuple[dict[str, Any], dict[str, Any], float]]:
    """(a, b, overlap_sec) for same-source windows overlapping more than tol.

    Candidates are dicts with id/source/start_sec/end_sec. Overlapping windows
    of one source mean the same moment would appear twice in the final video.
    """
    out: list[tuple[dict[str, Any], dict[str, Any], float]] = []
    for i, a in enumerate(candidates):
        a_s = float(a.get("start_sec") or 0.0)
        a_e = float(a.get("end_sec") or 0.0)
        for b in candidates[i + 1:]:
            if str(a.get("source") or "") != str(b.get("source") or ""):
                continue
            b_s = float(b.get("start_sec") or 0.0)
            b_e = float(b.get("end_sec") or 0.0)
            overlap = min(a_e, b_e) - max(a_s, b_s)
            if overlap > tol + 1e-9:
                out.append((a, b, round(overlap, 3)))
    return out


def analysis_clips(visual_analysis: Any) -> list[dict[str, Any]]:
    """Per-clip list from visual_analysis.json under whichever top-level key.

    Mirrors validate_visual_analysis (clips/items/videos/analysis) so AI
    scores are never silently dropped when the model uses another key name.
    """
    if not isinstance(visual_analysis, dict):
        return []
    for key in ("clips", "items", "videos", "analysis"):
        if isinstance(visual_analysis.get(key), list):
            return [c for c in visual_analysis[key] if isinstance(c, dict)]
    return []


def _cand_id(c: dict[str, Any]) -> str:
    return str(c.get("id") or f"{c.get('source', '')}@{float(c.get('start_sec') or 0):.2f}")


def _window(c: dict[str, Any]) -> tuple[float, float]:
    return float(c.get("start_sec") or 0.0), float(c.get("end_sec") or 0.0)


def recommend_selection(
    candidates: list[dict[str, Any]],
    source_order: list[str],
    target_duration: float | None,
    tolerance: float = 2.0,
    copy_count: int = 0,
    allow_skip: bool = False,
    overlap_tol: float = OVERLAP_TOL_SEC,
) -> tuple[list[str] | None, str]:
    """Default selection that already satisfies the model-plan guardrails.

    opening = first source, closing = last source, every middle source at
    least once (unless allow_skip), clips in filename order, no same-source
    overlap, total duration within target +/- tolerance, and with copy lines
    the middle clip count equals the line count (apply_shot_choices binds one
    line per middle clip). Returns (ordered ids, reason); ids is None when no
    guardrail-compatible default exists.
    """
    srcs = [str(s) for s in (source_order or []) if str(s)]
    if not srcs:
        seen: list[str] = []
        for c in candidates:
            s = str(c.get("source") or "")
            if s and s not in seen:
                seen.append(s)
        srcs = seen
    if not srcs:
        return None, "没有候选镜头"
    by_source: dict[str, list[dict[str, Any]]] = {s: [] for s in srcs}
    for c in candidates:
        by_source.setdefault(str(c.get("source") or ""), []).append(c)
    missing = [s for s in srcs if not by_source.get(s)]
    if missing:
        return None, f"素材缺少候选镜头：{', '.join(missing)}"
    for s in by_source:
        by_source[s].sort(key=lambda c: (-float(c.get("final_score") or 0.0),
                                         float(c.get("start_sec") or 0.0)))
    durs = [max(0.0, _window(c)[1] - _window(c)[0]) for c in candidates]
    avg = (sum(durs) / len(durs)) if durs else 1.0
    avg = avg if avg > 0 else 1.0
    required_middle = 0 if allow_skip else max(0, len(srcs) - 2)

    def build(total_clips: int) -> list[dict[str, Any]] | None:
        picked: list[dict[str, Any]] = []
        picked_ids: set[str] = set()

        def try_pick(src: str) -> bool:
            for c in by_source.get(src, []):
                cid = _cand_id(c)
                if cid in picked_ids:
                    continue
                s0, e0 = _window(c)
                clash = False
                for p in picked:
                    if str(p.get("source") or "") != src:
                        continue
                    ps, pe = _window(p)
                    if min(e0, pe) - max(s0, ps) > overlap_tol + 1e-9:
                        clash = True
                        break
                if clash:
                    continue
                picked.append(c)
                picked_ids.add(cid)
                return True
            return False

        if not try_pick(srcs[0]):
            return None
        if len(srcs) > 1:
            if not try_pick(srcs[-1]):
                return None
        elif not try_pick(srcs[0]):  # single source still needs 2 clips
            return None
        for s in srcs[1:-1]:
            if not allow_skip and not try_pick(s):
                return None
        if len(picked) > total_clips:
            return None
        guard = 0
        idx = 0
        while len(picked) < total_clips and guard <= len(candidates) + 1:
            guard += 1
            try_pick(srcs[idx % len(srcs)])
            idx += 1
        return picked if len(picked) == total_clips else None

    picked: list[dict[str, Any]] | None = None
    if copy_count > 0:
        picked = build(copy_count + 2)
        if picked is None:
            return None, (f"文案 {copy_count} 句 + 首尾镜头需要 {copy_count + 2} 段，"
                          f"且每条中间素材 {required_middle} 条都至少要出现一次；"
                          "现有候选凑不齐")
    else:
        required = 2 + required_middle
        k0 = required
        if target_duration and target_duration > 0:
            k0 = max(required, int(round(target_duration / avg)))
        for delta in (0, 1, -1, 2, -2, 3, -3):
            k = k0 + delta
            if k < required or k <= 0:
                continue
            cand = build(k)
            if cand is None:
                continue
            total = sum(max(0.0, _window(c)[1] - _window(c)[0]) for c in cand)
            if not target_duration or abs(total - target_duration) <= tolerance + 1e-9:
                picked = cand
                break
        if picked is None:
            return None, f"候选凑不出目标时长 {target_duration:g}s ±{tolerance:g}s 的默认方案"
    if target_duration:
        total = sum(max(0.0, _window(c)[1] - _window(c)[0]) for c in picked)
        if abs(total - target_duration) > tolerance + 1e-9:
            return None, (f"默认方案总时长 {total:.1f}s 不在目标 "
                          f"{target_duration:g}s ±{tolerance:g}s 内")
    order = {s: i for i, s in enumerate(srcs)}
    picked.sort(key=lambda c: (order.get(str(c.get("source") or ""), 9999),
                               float(c.get("start_sec") or 0.0), _cand_id(c)))
    return [_cand_id(c) for c in picked], "ok"


# ---------------------------------------------------------------------------
# Local scoring heuristics (no AI needed)
# ---------------------------------------------------------------------------

def _local_scores_from_screen(profile: dict[str, Any], start: float, end: float) -> dict[str, float]:
    """Derive 0..1 scores from shot_screen profile for a given time range.

    Only evidence the local pass really has is used:
      - clarity: black / over-exposed / under-exposed overlap, and hard cuts
        inside the window (a window spanning a cut is two shots, not one);
      - appeal: YAVG (too dark / too bright = less appetising);
      - action_completeness: frozen stretches are less active;
      - stability: no local shake evidence -> neutral 1.0 (AI overrides).
    A frozen stretch is a legitimate static food shot (finished-dish beauty
    shot), so it only lowers action, never clarity or stability.
    """
    dur = max(0.1, end - start)
    mid = (start + end) / 2.0

    overlap_black = _max_overlap(profile.get("black") or [], start, end)
    overlap_freeze = _max_overlap(profile.get("freeze") or [], start, end)
    overlap_over = _max_overlap(profile.get("overexposed") or [], start, end)
    overlap_under = _max_overlap(profile.get("underexposed") or [], start, end)

    clarity = 1.0
    clarity -= 0.7 * (overlap_black / dur)
    clarity -= 0.5 * (overlap_over / dur)
    clarity -= 0.5 * (overlap_under / dur)
    scene_changes = profile.get("scene_changes") or []
    cuts_inside = sum(1 for t in scene_changes if start + 0.05 < t < end - 0.05)
    clarity -= 0.5 * min(1.0, float(cuts_inside))

    # stability: neutral locally (no shake metric available); AI overrides
    stability = 1.0

    # action: frozen stretches are static, everything else is neutral
    action = 0.5 - 0.25 * min(1.0, overlap_freeze / dur)

    # appeal: heuristic from YAVG (too dark/bright = less appealing)
    yavg = _yavg_at(profile.get("yavg_samples") or [], mid)
    appeal = 1.0
    if yavg is not None:
        if yavg < 40 or yavg > 230:
            appeal = 0.4
        elif yavg < 70 or yavg > 210:
            appeal = 0.7

    return {
        "clarity": round(max(0.0, clarity), 3),
        "stability": round(max(0.0, stability), 3),
        "action_completeness": round(max(0.0, action), 3),
        "appeal": round(max(0.0, appeal), 3),
    }


def _max_overlap(intervals: list[dict[str, Any]], start: float, end: float) -> float:
    total = 0.0
    for iv in intervals:
        s = max(start, float(iv.get("start", 0)))
        e = min(end, float(iv.get("end", 0)))
        if e > s:
            total += e - s
    return total


def _yavg_at(samples: list[dict[str, float]], t: float) -> float | None:
    if not samples:
        return None
    nearest = min(samples, key=lambda s: abs(s.get("t", 0) - t))
    return nearest.get("yavg")


# ---------------------------------------------------------------------------
# Combined scoring
# ---------------------------------------------------------------------------

def compute_final_score(
    local: dict[str, float],
    ai: dict[str, float],
    weights: dict[str, float],
) -> tuple[float, list[str]]:
    """Blend local + AI scores. AI overrides when available; local fills gaps."""
    reasons: list[str] = []
    total = 0.0
    w_sum = 0.0
    for key, w in weights.items():
        if key not in DEFAULT_WEIGHTS:
            continue  # ignore non-score keys such as top_n_shots
        ai_v = _valid_score(ai.get(key))
        local_v = local.get(key)
        if ai_v is not None:
            v = float(ai_v)
            reasons.append(f"{key}=AI:{v:.2f}")
        elif local_v is not None:
            v = float(local_v)
            reasons.append(f"{key}=local:{v:.2f}")
        else:
            continue
        total += v * w
        w_sum += w
    if w_sum > 0:
        total = total / w_sum  # normalise if some dims missing
    return round(total, 3), reasons


def _candidate_window(
    t: float,
    duration: float,
    scene_changes: list[float],
    min_dur: float = MIN_CLIP_SEC,
    half: float = 0.5,
) -> tuple[float, float] | None:
    """A usable clip window around frame time t.

    - at least `min_dur` long (guardrail 0.8s) unless the source is shorter;
    - never spans a hard cut: the window stays inside the shot that contains
      t (bounded by the nearest scene changes on both sides), grows inside
      that shot when it needs more length, and returns None when the shot
      itself is shorter than min_dur (no cut-free window exists).
    """
    if duration <= 0:
        return 0.0, max(min_dur, 0.0)
    if duration <= min_dur:
        return 0.0, round(duration, 3)
    t = min(max(t, 0.0), duration)
    cuts = sorted(float(c) for c in (scene_changes or [])
                  if 0.0 < float(c) < duration)
    shot_start = max([c for c in cuts if c <= t + 1e-9], default=0.0)
    shot_end = min([c for c in cuts if c > t + 1e-9], default=duration)
    if shot_end - shot_start < min_dur - 1e-9:
        return None
    start = max(shot_start, t - half)
    end = min(shot_end, t + half)
    if end - start < min_dur - 1e-9:
        need = min_dur - (end - start)
        right = min(need, shot_end - end)
        end += right
        need -= right
        start -= min(need, start - shot_start)
        if end - start < min_dur - 1e-9:
            return None
    if end - start > MAX_CLIP_SEC:
        end = start + MAX_CLIP_SEC
    return round(start, 3), round(end, 3)


def build_candidates(
    manifest: dict[str, Any],
    visual_analysis: dict[str, Any] | None,
    weights: dict[str, float],
) -> list[CandidateShot]:
    """Turn FRAMES manifest (+ optional AI analysis) into ranked candidates."""
    profiles_by_name = {p["filename"]: p for p in (manifest.get("shot_screen") or [])}
    clips = manifest.get("clips") or []

    # index AI visual analysis by filename/source if present
    ai_by_clip: dict[str, dict[str, Any]] = {}
    if visual_analysis:
        for clip in analysis_clips(visual_analysis):
            for key in ("filename", "source", "file"):
                name = str(clip.get(key) or "").strip()
                if name:
                    ai_by_clip.setdefault(name, clip)

    candidates: list[CandidateShot] = []
    for pos, clip in enumerate(clips, start=1):
        # stage_frames writes both source and filename; older manifests only
        # had filename. Accept either so the screening profile always joins.
        src = str(clip.get("source") or clip.get("filename") or "").strip()
        if not src:
            raise ValueError(f"frames_manifest clip #{pos} has neither 'source' nor 'filename'")
        clip_idx = int(clip.get("index") or pos)
        profile = profiles_by_name.get(src, {})
        ai_clip = ai_by_clip.get(src, {})
        dur = float(clip.get("duration_sec") or 0.0)
        scene_changes = profile.get("scene_changes") or []

        # each frame in this clip becomes a candidate shot (window around frame time)
        for frame in clip.get("frames") or []:
            t = float(frame.get("time_sec") or 0.0)
            window = _candidate_window(t, dur, scene_changes)
            if window is None:
                # the shot around this frame is shorter than MIN_CLIP_SEC:
                # there is no cut-free window, so it cannot become a candidate
                continue
            start, end = window
            local = _local_scores_from_screen(profile, start, end)
            ai = _extract_ai_scores(ai_clip, t)
            score, reasons = compute_final_score(local, ai, weights)
            stage = ai.get("narrative_stage") or "other"
            candidates.append(CandidateShot(
                source=src,
                clip_index=clip_idx,
                start_sec=start,
                end_sec=end,
                duration_sec=round(end - start, 3),
                thumbnail=frame.get("path"),
                id=f"{src}@{t:.2f}",
                local_scores=local,
                ai_scores=ai,
                final_score=score,
                reasons=reasons,
                narrative_stage=stage,
            ))

    # mark near-duplicates (same source, overlapping time, close score)
    _mark_duplicates(candidates)

    # rank by final_score desc, but keep narrative coverage bias
    candidates.sort(key=lambda c: c.final_score, reverse=True)
    return candidates


def _extract_ai_scores(ai_clip: dict[str, Any], t: float) -> dict[str, float]:
    """Pull per-dimension scores from AI analysis if it mentions this timestamp.

    Robust against malformed AI output: observations must be a list of dicts
    with a parseable time_sec; out-of-range or non-numeric scores are dropped
    (the local heuristic fills that dimension instead of corrupting ranking).
    """
    if not isinstance(ai_clip, dict) or not ai_clip:
        return {}
    out: dict[str, Any] = {}
    observations = ai_clip.get("observations")
    if isinstance(observations, list):
        for obs in observations:
            if not isinstance(obs, dict):
                continue
            try:
                obs_t = float(obs.get("time_sec"))
            except (TypeError, ValueError):
                continue
            if abs(obs_t - t) < 0.5:
                for k in SCORE_KEYS:
                    v = _valid_score(obs.get(k))
                    if v is not None:
                        out[k] = v
                stage = obs.get("narrative_stage")
                if isinstance(stage, str) and stage.strip():
                    out["narrative_stage"] = stage.strip()
                break
    # also copy overall clip-level scores
    for k in SCORE_KEYS:
        if k not in out:
            v = _valid_score(ai_clip.get(k))
            if v is not None:
                out[k] = v
    return out


def _shot_id(c: CandidateShot) -> str:
    return c.id or f"{c.source}@{c.start_sec}"


def _mark_duplicates(cands: list[CandidateShot]) -> None:
    """If two shots share source & overlap > 0.5s, the lower-score one is dup."""
    for i, a in enumerate(cands):
        for b in cands[i + 1:]:
            if a.source != b.source:
                continue
            overlap = min(a.end_sec, b.end_sec) - max(a.start_sec, b.start_sec)
            if overlap > 0.5:
                if a.final_score >= b.final_score:
                    b.duplicate_of = _shot_id(a)
                else:
                    a.duplicate_of = _shot_id(b)


# ---------------------------------------------------------------------------
# Story coverage
# ---------------------------------------------------------------------------

def narrative_coverage(cands: list[CandidateShot], top_n: int = 8) -> dict[str, Any]:
    """Pick top N shots while ensuring each narrative stage is represented.

    Near-duplicates (duplicate_of set by _mark_duplicates) are never picked:
    overlapping windows of the same moment would otherwise both be selected.
    Only stages that actually occur are represented — nothing is fabricated.
    """
    cands = [c for c in cands if not c.duplicate_of]
    by_stage: dict[str, list[CandidateShot]] = {s: [] for s in NARRATIVE_STAGES}
    for c in cands:
        by_stage.setdefault(c.narrative_stage, []).append(c)
    for s in by_stage:
        by_stage[s].sort(key=lambda x: x.final_score, reverse=True)

    picked: list[CandidateShot] = []
    picked_ids: set[str] = set()

    # first pass: best shot per narrative stage (in narrative order)
    for stage in NARRATIVE_STAGES:
        if by_stage.get(stage):
            c = by_stage[stage][0]
            key = _shot_id(c)
            if key not in picked_ids:
                picked.append(c)
                picked_ids.add(key)

    # second pass: fill remaining slots by score
    rest = sorted(
        [c for c in cands if _shot_id(c) not in picked_ids],
        key=lambda x: x.final_score, reverse=True,
    )
    for c in rest:
        if len(picked) >= top_n:
            break
        picked.append(c)

    stages_covered = sorted({c.narrative_stage for c in picked})
    return {
        "picked": [c.to_dict() for c in picked],
        "stages_covered": stages_covered,
        "missing_stages": [s for s in NARRATIVE_STAGES[:-1] if s not in stages_covered],
    }


# ---------------------------------------------------------------------------
# AI task package (for WorkBuddy manual trigger)
# ---------------------------------------------------------------------------

def build_ai_task_package(
    manifest: dict[str, Any],
    out_path: Path,
    weights: dict[str, float],
) -> dict[str, Any]:
    """Emit a structured JSON describing what the AI should look at.

    This is consumed by WorkBuddy (or any human/AI operator) — it lists
    contact sheet tiles, per-clip frames, and the exact scoring dimensions
    the model should fill in. No paid API is assumed.

    Ingestion is a second pass: the model writes the scores into
    work/visual_analysis.json (clips[].observations[], keyed by time_sec)
    and ANALYSIS is re-run so build_candidates picks them up. Without that
    pass every dimension falls back to the local heuristics (4 dimensions:
    clarity/stability/action_completeness/appeal; step_value and diversity
    only exist when the AI supplies them).
    """
    clips = []
    for clip in manifest.get("clips") or []:
        src = clip.get("source") or clip.get("filename")
        clips.append({
            "source": src,
            "duration_sec": clip.get("duration_sec"),
            "frames": [
                {"candidate_id": f"{src}@{float(f.get('time_sec') or 0):.2f}",
                 "time_sec": f.get("time_sec"), "path": f.get("path")}
                for f in (clip.get("frames") or [])
            ],
        })
    package = {
        "version": 1,
        "instruction": (
            "Look at each frame and assign scores 0..1 for: "
            "action_completeness, clarity, appeal, step_value, stability, "
            "diversity. Also label narrative_stage from: "
            + ", ".join(NARRATIVE_STAGES) +
            ". Give a one-line reason per frame. Output as JSON following "
            "output_schema (write into work/visual_analysis.json, then re-run "
            "ANALYSIS to re-rank candidates with these AI scores)."
        ),
        "output_schema": {
            "file": "work/visual_analysis.json",
            "path": "clips[].observations[]",
            "fields": {
                "time_sec": "same time_sec as the frame you scored (aligns to candidate)",
                "clarity": "0..1", "appeal": "0..1", "stability": "0..1",
                "action_completeness": "0..1", "step_value": "0..1",
                "diversity": "0..1", "narrative_stage": " | ".join(NARRATIVE_STAGES),
                "reason": "one line",
            },
            "aligns_within_sec": 0.5,
            "then": "python scripts/pipeline.py stage ANALYSIS --project <project>",
        },
        "weights": weights,
        "contact_sheet": manifest.get("contact_sheet"),
        "clips": clips,
    }
    write_json(out_path, package)
    return package


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(manifest_path: str, visual_analysis_path: str | None, out_path: str,
         weights_path: str | None = None) -> int:
    manifest = read_json(Path(manifest_path))
    va = read_json(Path(visual_analysis_path)) if visual_analysis_path else None
    weights = dict(DEFAULT_WEIGHTS)
    if weights_path:
        wcfg = read_json(Path(weights_path))
        if "scoring" in wcfg:
            weights.update(wcfg["scoring"])
    cands = build_candidates(manifest, va, weights)
    try:
        top_n = int(weights.get("top_n_shots", 8))
    except (TypeError, ValueError):
        top_n = 8
    coverage = narrative_coverage(cands, top_n=top_n)
    out = {
        "weights": weights,
        "total_candidates": len(cands),
        "all_candidates": [c.to_dict() for c in cands],
        "coverage": coverage,
    }
    write_json(Path(out_path), out)
    print(f"[scoring] wrote {out_path} candidates={len(cands)} "
          f"stages={len(coverage['stages_covered'])}/10")
    return 0


if __name__ == "__main__":  # pragma: no cover
    import sys
    if len(sys.argv) < 3:
        print("usage: shot_scoring.py <manifest.json> <out.json> [visual_analysis.json]")
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1], sys.argv[3] if len(sys.argv) > 3 else None,
                         sys.argv[2], None))

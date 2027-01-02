"""Tests for scripts/shot_scoring.py."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from shot_scoring import (  # noqa: E402
    DEFAULT_WEIGHTS,
    _candidate_window,
    _local_scores_from_screen,
    analysis_clips,
    build_ai_task_package,
    compute_final_score,
    build_candidates,
    find_overlapping_pairs,
    narrative_coverage,
    recommend_selection,
    _mark_duplicates,
    CandidateShot,
)


def _profile(**kw):
    base = {"black": [], "freeze": [], "overexposed": [], "underexposed": [],
            "scene_changes": [], "yavg_samples": [{"t": 2.0, "yavg": 150.0}]}
    base.update(kw)
    return base


class TestLocalScores(unittest.TestCase):
    def test_black_overlap_penalises_clarity(self):
        profile = _profile(black=[{"start": 4.0, "end": 6.0}],
                           yavg_samples=[{"t": 5.0, "yavg": 150.0}])
        s = _local_scores_from_screen(profile, 4.2, 5.8)
        self.assertLess(s["clarity"], 0.5)

    def test_clean_clip_high_clarity(self):
        s = _local_scores_from_screen(_profile(), 1.5, 2.5)
        self.assertGreater(s["clarity"], 0.8)

    def test_cut_inside_window_penalises_clarity(self):
        # a window spanning a hard cut is two shots, not one clean shot
        clean = _local_scores_from_screen(_profile(), 1.5, 2.5)
        cut = _local_scores_from_screen(_profile(scene_changes=[2.0]), 1.5, 2.5)
        self.assertLess(cut["clarity"], clean["clarity"] - 0.3)

    def test_freeze_is_static_not_bad(self):
        # a tripod static dish shot is legitimate: only action drops
        s = _local_scores_from_screen(
            _profile(freeze=[{"start": 1.0, "end": 4.0}]), 1.5, 3.5)
        self.assertGreaterEqual(s["clarity"], 0.9)
        self.assertGreaterEqual(s["stability"], 0.9)
        self.assertLess(s["action_completeness"], 0.5)
        score, _ = compute_final_score(s, {}, DEFAULT_WEIGHTS)
        self.assertGreater(score, 0.7)


class TestFinalScore(unittest.TestCase):
    def test_ai_overrides_local(self):
        local = {"clarity": 0.5}
        ai = {"clarity": 0.9, "appeal": 0.8}
        score, reasons = compute_final_score(local, ai, DEFAULT_WEIGHTS)
        self.assertGreater(score, 0.6)
        self.assertTrue(any("AI:0.9" in r for r in reasons))

    def test_missing_dims_normalised(self):
        local = {"clarity": 1.0}
        score, _ = compute_final_score(local, {}, {"clarity": 0.5, "appeal": 0.5})
        self.assertAlmostEqual(score, 1.0)

    def test_non_score_weight_keys_ignored(self):
        weights = dict(DEFAULT_WEIGHTS)
        weights["top_n_shots"] = 8
        score, reasons = compute_final_score({"clarity": 1.0}, {}, weights)
        self.assertAlmostEqual(score, 1.0)
        self.assertFalse(any("top_n_shots" in r for r in reasons))

    def test_ai_scores_out_of_range_are_ignored(self):
        # a 0-100 scale or negative value must not dominate the ranking
        score, reasons = compute_final_score({"clarity": 1.0}, {"clarity": 80.0}, DEFAULT_WEIGHTS)
        self.assertAlmostEqual(score, 1.0)
        self.assertTrue(any("clarity=local" in r for r in reasons), reasons)
        score, _ = compute_final_score({"clarity": 1.0}, {"clarity": -1.0}, DEFAULT_WEIGHTS)
        self.assertAlmostEqual(score, 1.0)

    def test_ai_score_strings(self):
        score, reasons = compute_final_score({"clarity": 1.0}, {"clarity": "0.8"}, DEFAULT_WEIGHTS)
        self.assertAlmostEqual(score, 0.8)
        self.assertTrue(any("clarity=AI:0.80" in r for r in reasons), reasons)
        # garbage text is ignored, not an exception
        score, reasons = compute_final_score({"clarity": 1.0}, {"clarity": "high"}, DEFAULT_WEIGHTS)
        self.assertAlmostEqual(score, 1.0)
        self.assertTrue(any("clarity=local" in r for r in reasons), reasons)


class TestCandidateWindow(unittest.TestCase):
    def test_min_duration_at_edges(self):
        for t, dur in ((0.0, 10.0), (9.9, 10.0), (0.3, 10.0)):
            s, e = _candidate_window(t, dur, [])
            self.assertGreaterEqual(e - s, 0.8 - 1e-6, (t, s, e))
            self.assertGreaterEqual(s, 0.0)
            self.assertLessEqual(e, dur + 1e-6)
            self.assertTrue(s <= t <= e)

    def test_window_never_spans_cut(self):
        s, e = _candidate_window(5.3, 10.0, [5.0])
        self.assertGreaterEqual(s, 5.0 - 1e-6)
        self.assertGreaterEqual(e - s, 0.8 - 1e-6)
        s2, e2 = _candidate_window(4.8, 10.0, [5.0])
        self.assertLessEqual(e2, 5.0 + 1e-6)

    def test_short_source_uses_whole_clip(self):
        s, e = _candidate_window(0.2, 0.5, [])
        self.assertEqual((s, e), (0.0, 0.5))

    def test_growth_never_crosses_second_cut(self):
        # shot [0.5, 1.6] is 1.1s: a frame near its end must grow left, not cross 0.5
        w = _candidate_window(1.4, 10.0, [0.5, 1.6])
        self.assertIsNotNone(w)
        s, e = w
        self.assertGreaterEqual(s, 0.5 - 1e-9)
        self.assertLessEqual(e, 1.6 + 1e-9)
        self.assertGreaterEqual(e - s, 0.8 - 1e-9)

    def test_dense_cuts_no_window_between_them(self):
        # shot [0.8, 1.5] is only 0.7s -> cannot reach 0.8s without crossing a cut
        self.assertIsNone(_candidate_window(1.4, 10.0, [0.8, 1.5]))

    def test_window_inside_shot_bounded_by_two_cuts(self):
        w = _candidate_window(1.0, 10.0, [0.5, 1.5])
        self.assertIsNotNone(w)
        s, e = w
        self.assertGreaterEqual(s, 0.5 - 1e-9)
        self.assertLessEqual(e, 1.5 + 1e-9)
        self.assertGreaterEqual(e - s, 0.8 - 1e-9)

    def test_frame_after_cut_does_not_reach_back(self):
        w = _candidate_window(3.0, 6.0, [3.0])
        self.assertIsNotNone(w)
        self.assertGreaterEqual(w[0], 3.0 - 1e-9)

    def test_shot_shorter_than_floor_returns_none(self):
        self.assertIsNone(_candidate_window(0.1, 10.0, [0.3]))
        self.assertIsNone(_candidate_window(1.2, 10.0, [1.0, 1.5]))


class TestBuildCandidates(unittest.TestCase):
    def _manifest(self, **clip_extra):
        clip = {"index": 1, "source": "a.mp4", "duration_sec": 10.0,
                "frames": [{"time_sec": 5.0, "path": "f1.jpg"},
                           {"time_sec": 9.9, "path": "f2.jpg"}]}
        clip.update(clip_extra)
        return {
            "clips": [clip],
            "shot_screen": [{
                "filename": "a.mp4", "duration_sec": 10.0,
                "black": [{"start": 4.5, "end": 5.5}], "freeze": [],
                "scene_changes": [], "overexposed": [], "underexposed": [],
                "yavg_samples": [{"t": 5.0, "yavg": 150}],
            }],
        }

    def test_builds_one_candidate_per_frame_with_black_penalty(self):
        cands = build_candidates(self._manifest(), None, DEFAULT_WEIGHTS)
        self.assertEqual(len(cands), 2)
        by_t = {c.id: c for c in cands}
        self.assertLess(by_t["a.mp4@5.00"].local_scores["clarity"], 0.5)
        self.assertGreater(by_t["a.mp4@9.90"].local_scores["clarity"], 0.9)

    def test_manifest_without_source_or_index_still_joins(self):
        # legacy/FRAMES manifest shape: only filename, no source/index
        m = self._manifest()
        clip = m["clips"][0]
        clip.pop("source")
        clip.pop("index")
        clip["filename"] = "a.mp4"
        cands = build_candidates(m, None, DEFAULT_WEIGHTS)
        self.assertEqual([c.source for c in cands], ["a.mp4", "a.mp4"])
        self.assertEqual([c.clip_index for c in cands], [1, 1])
        self.assertLess(min(c.local_scores["clarity"] for c in cands), 0.5)

    def test_candidate_duration_respects_guardrail(self):
        for c in build_candidates(self._manifest(), None, DEFAULT_WEIGHTS):
            self.assertGreaterEqual(c.duration_sec, 0.8 - 1e-6)
            self.assertLessEqual(c.duration_sec, 3.5 + 1e-6)

    def test_candidate_ids_are_unique(self):
        m = self._manifest()
        m["clips"][0]["frames"] = [{"time_sec": 0.0, "path": "a"},
                                   {"time_sec": 0.3, "path": "b"}]
        cands = build_candidates(m, None, DEFAULT_WEIGHTS)
        ids = [c.id for c in cands]
        self.assertEqual(len(ids), len(set(ids)))

    def test_frames_without_cut_free_window_are_skipped(self):
        m = self._manifest()
        # shot [0, 0.2] is shorter than the 0.8s floor -> no candidate at 0.0
        m["shot_screen"][0]["scene_changes"] = [0.2]
        m["clips"][0]["frames"] = [{"time_sec": 0.0, "path": "a"},
                                   {"time_sec": 5.0, "path": "b"}]
        cands = build_candidates(m, None, DEFAULT_WEIGHTS)
        self.assertEqual([c.id for c in cands], ["a.mp4@5.00"])
        self.assertGreaterEqual(cands[0].start_sec, 0.2 - 1e-9)

    def test_ai_observations_with_bad_values_fall_back_to_local(self):
        va = {"clips": [{"source": "a.mp4", "description": "x", "observations": [
            {"time_sec": 5.0, "clarity": 80.0, "appeal": "bad", "step_value": 0.7}]}]}
        cands = build_candidates(self._manifest(), va, DEFAULT_WEIGHTS)
        c5 = next(c for c in cands if c.id == "a.mp4@5.00")
        self.assertNotIn("clarity", c5.ai_scores)
        self.assertNotIn("appeal", c5.ai_scores)
        self.assertEqual(c5.ai_scores["step_value"], 0.7)
        self.assertLess(c5.local_scores["clarity"], 0.5)
        self.assertTrue(any(r.startswith("clarity=local") for r in c5.reasons), c5.reasons)


class TestNarrativeCoverage(unittest.TestCase):
    def test_picks_one_per_stage(self):
        cands = [
            CandidateShot(source="a.mp4", clip_index=1, start_sec=0, end_sec=1,
                          duration_sec=1, narrative_stage="cutting", final_score=0.9),
            CandidateShot(source="b.mp4", clip_index=2, start_sec=0, end_sec=1,
                          duration_sec=1, narrative_stage="stir_fry", final_score=0.8),
            CandidateShot(source="c.mp4", clip_index=3, start_sec=0, end_sec=1,
                          duration_sec=1, narrative_stage="final_dish", final_score=0.7),
        ]
        cov = narrative_coverage(cands, top_n=5)
        self.assertIn("cutting", cov["stages_covered"])
        self.assertIn("stir_fry", cov["stages_covered"])
        self.assertIn("final_dish", cov["stages_covered"])

    def test_duplicates_are_never_picked(self):
        a = CandidateShot("a.mp4", 1, 1.0, 2.0, 1.0, final_score=0.9, id="a.mp4@1.50")
        b = CandidateShot("a.mp4", 1, 1.3, 2.3, 1.0, final_score=0.85, id="a.mp4@1.80")
        c = CandidateShot("b.mp4", 2, 1.0, 2.0, 1.0, final_score=0.3, id="b.mp4@1.50")
        _mark_duplicates([a, b, c])
        self.assertIsNotNone(b.duplicate_of)
        cov = narrative_coverage([a, b, c], top_n=3)
        picked = {(p["source"], p["start_sec"]) for p in cov["picked"]}
        self.assertNotIn(("a.mp4", 1.3), picked)


class TestDuplicates(unittest.TestCase):
    def test_overlapping_marks_duplicate(self):
        a = CandidateShot(source="a.mp4", clip_index=1, start_sec=1.0, end_sec=2.0,
                          duration_sec=1.0, final_score=0.9, id="a.mp4@1.50")
        b = CandidateShot(source="a.mp4", clip_index=1, start_sec=1.3, end_sec=2.3,
                          duration_sec=1.0, final_score=0.5, id="a.mp4@1.80")
        _mark_duplicates([a, b])
        self.assertIsNone(a.duplicate_of)
        self.assertEqual(b.duplicate_of, "a.mp4@1.50")


def _cand(src, t, score=0.5):
    return {"id": f"{src}@{t:.2f}", "source": src, "start_sec": round(t - 0.5, 3),
            "end_sec": round(t + 0.5, 3), "duration_sec": 1.0, "final_score": score}


class TestRecommendSelection(unittest.TestCase):
    SRC = ["01_a.mp4", "02_b.mp4", "03_c.mp4"]

    def _cands(self, per_source=8):
        out = []
        for s in self.SRC:
            for k in range(per_source):
                out.append(_cand(s, 0.5 + k))
        return out

    def test_default_meets_guardrails(self):
        cands = self._cands()
        ids, reason = recommend_selection(cands, self.SRC, 10.0)
        self.assertIsNotNone(ids, reason)
        self.assertEqual(len(ids), 10)
        by_id = {c["id"]: c for c in cands}
        picked = [by_id[i] for i in ids]
        self.assertEqual([p["source"] for p in picked],
                         sorted(p["source"] for p in picked))
        self.assertEqual(picked[0]["source"], "01_a.mp4")
        self.assertEqual(picked[-1]["source"], "03_c.mp4")
        self.assertEqual({p["source"] for p in picked}, set(self.SRC))
        self.assertEqual(find_overlapping_pairs(picked), [])
        total = sum(p["end_sec"] - p["start_sec"] for p in picked)
        self.assertLessEqual(abs(total - 10.0), 2.0)

    def test_copy_lines_fix_middle_clip_count(self):
        ids, reason = recommend_selection(self._cands(), self.SRC, 6.0, copy_count=4)
        self.assertIsNotNone(ids, reason)
        self.assertEqual(len(ids), 6)  # 4 copy lines + opening + closing

    def test_copy_lines_shorter_than_middle_sources_refused(self):
        src = ["01_a.mp4", "02_b.mp4", "03_c.mp4", "04_d.mp4"]
        cands = []
        for s in src:
            for k in range(4):
                cands.append(_cand(s, 0.5 + k))
        ids, reason = recommend_selection(cands, src, 4.0, copy_count=1)
        self.assertIsNone(ids)
        self.assertIn("中间素材", reason)
        ids2, reason2 = recommend_selection(cands, src, 4.0, copy_count=1, allow_skip=True)
        self.assertIsNotNone(ids2, reason2)
        self.assertEqual(len(ids2), 3)

    def test_unreachable_target_refused(self):
        cands = [_cand("01_a.mp4", 0.5), _cand("01_a.mp4", 3.0)]
        ids, reason = recommend_selection(cands, ["01_a.mp4"], 30.0)
        self.assertIsNone(ids)
        self.assertTrue(reason)


class TestAiIngest(unittest.TestCase):
    def _manifest(self):
        return {
            "clips": [{"index": 1, "source": "a.mp4", "duration_sec": 10.0,
                       "frames": [{"time_sec": 5.0, "path": "f1.jpg"},
                                  {"time_sec": 9.9, "path": "f2.jpg"}]}],
            "shot_screen": [{"filename": "a.mp4", "duration_sec": 10.0, "black": [],
                             "freeze": [], "scene_changes": [], "overexposed": [],
                             "underexposed": [], "yavg_samples": [{"t": 5.0, "yavg": 150}]}],
        }

    def test_observations_under_items_key_override_local(self):
        va = {"items": [{
            "source": "a.mp4", "description": "切菜",
            "observations": [{"time_sec": 5.0, "clarity": 0.2, "appeal": 0.9,
                              "step_value": 1.0, "narrative_stage": "cutting"}]}]}
        cands = build_candidates(self._manifest(), va, DEFAULT_WEIGHTS)
        by_id = {c.id: c for c in cands}
        self.assertEqual(by_id["a.mp4@5.00"].ai_scores["step_value"], 1.0)
        self.assertEqual(by_id["a.mp4@5.00"].narrative_stage, "cutting")
        self.assertTrue(any(r.startswith("step_value=AI") for r in by_id["a.mp4@5.00"].reasons))
        self.assertEqual(by_id["a.mp4@9.90"].ai_scores, {})

    def test_analysis_clips_accepts_all_top_level_keys(self):
        for key in ("clips", "items", "videos", "analysis"):
            self.assertEqual(len(analysis_clips({key: [{"x": 1}]})), 1)
        self.assertEqual(analysis_clips(None), [])

    def test_task_package_carries_output_schema_and_candidate_id(self):
        manifest = {"clips": [{"source": "a.mp4", "duration_sec": 10.0,
                               "frames": [{"time_sec": 1.0, "path": "f.jpg"}]}],
                    "contact_sheet": None}
        with tempfile.TemporaryDirectory() as td:
            pkg = build_ai_task_package(manifest, Path(td) / "pkg.json", DEFAULT_WEIGHTS)
        self.assertIn("output_schema", pkg)
        self.assertEqual(pkg["output_schema"]["path"], "clips[].observations[]")
        self.assertEqual(pkg["clips"][0]["frames"][0]["candidate_id"], "a.mp4@1.00")


if __name__ == "__main__":
    unittest.main()

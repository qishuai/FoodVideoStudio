"""End-to-end tests for the human-confirmation loop:
shot_candidates.json + shot_choices.json -> edit_plan.json -> PLAN freeze."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

import apply_shot_choices  # noqa: E402
import fvs_common as common  # noqa: E402
import pipeline  # noqa: E402

SOURCES = ["01_open.mp4", "02_mid.mp4", "03_close.mp4"]


def _make_project(tmp: Path, copy_text: str = "# 无文案\n", target: float = 3.0,
                  durations=(10.0, 10.0, 10.0)) -> Path:
    proj = tmp / "projects" / "2026-01-01_test_dish"
    (proj / "input" / "original").mkdir(parents=True)
    work = proj / "work"
    (work / "frames").mkdir(parents=True)
    (proj / "output").mkdir(parents=True)
    inv_files = []
    for name, dur in zip(SOURCES, durations):
        (proj / "input" / "original" / name).write_bytes(b"fake video bytes")
        inv_files.append({"filename": name, "duration_sec": dur, "status": "OK"})
    (work / "media_inventory.json").write_text(
        json.dumps({"files": inv_files}), encoding="utf-8")
    (proj / "project.json").write_text(json.dumps({
        "dish": "测试菜", "date": "2026-01-01", "pinyin": "test",
        "plan_mode": "model", "audio_mode": "muted", "export_mode": "1080",
        "grade_preset": "food", "subtitle_enabled": False, "subtitle_size": "medium",
        "target_duration_sec": target, "title_text": "",
        "allow_skip_sources": False, "platforms": ["xhs"],
    }, ensure_ascii=False), encoding="utf-8")
    (proj / "copy.txt").write_text(copy_text, encoding="utf-8")
    cands = []
    for i, name in enumerate(SOURCES, start=1):
        for t in (1.0, 4.0, 7.0):
            cands.append({
                "id": f"{name}@{t:.2f}", "source": name, "clip_index": i,
                "start_sec": round(t - 0.5, 3), "end_sec": round(t + 0.5, 3),
                "duration_sec": 1.0, "thumbnail": str(work / "frames" / f"f_{i}_{t}.jpg"),
                "final_score": 0.8, "narrative_stage": "other", "reasons": [],
                "local_scores": {}, "ai_scores": {}, "duplicate_of": None,
            })
    (work / "shot_candidates.json").write_text(json.dumps({
        "weights": {}, "manifest_sig": "sig", "total_candidates": len(cands),
        "all_candidates": cands, "coverage": {"stages_covered": ["other"], "picked": []},
    }, ensure_ascii=False), encoding="utf-8")
    return proj


def _save_choices(proj: Path, kept: list[str], confirmed: bool = True,
                  order: list[str] | None = None, overrides: dict | None = None,
                  sig: str | None = None) -> None:
    if sig is None:
        sig = __import__("hashlib").sha256(
            (proj / "work" / "shot_candidates.json").read_bytes()).hexdigest()
    (proj / "work" / "shot_choices.json").write_text(json.dumps({
        "kept": kept, "removed": [], "order": order if order is not None else kept,
        "time_overrides": overrides or {}, "confirmed": confirmed,
        "candidates_sig": sig,
    }, ensure_ascii=False), encoding="utf-8")


class TestApplyShotChoices(unittest.TestCase):
    def test_apply_builds_plan_and_plan_stage_freezes(self):
        with tempfile.TemporaryDirectory() as td:
            proj = _make_project(Path(td))
            _save_choices(proj, ["01_open.mp4@1.00", "02_mid.mp4@4.00", "03_close.mp4@7.00"])
            out = apply_shot_choices.apply_shot_choices(proj)
            self.assertTrue(out.is_file())
            plan = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual([c["source"] for c in plan["clips"]],
                             ["01_open.mp4", "02_mid.mp4", "03_close.mp4"])
            self.assertTrue(all(0.8 <= c["end"] - c["start"] <= 3.5 for c in plan["clips"]))
            # PLAN stage accepts the human plan and freezes it into rule mode
            common.update_state(proj, "ANALYSIS", "PASSED", "test")
            rc = pipeline.run_stage(proj, "PLAN")
            self.assertEqual(rc, 0)
            settings = json.loads((proj / "project.json").read_text(encoding="utf-8"))
            self.assertEqual(settings["plan_mode"], "rule")
            self.assertIn("02_mid.mp4", (proj / "copy.txt").read_text(encoding="utf-8"))

    def test_time_override_changes_plan(self):
        with tempfile.TemporaryDirectory() as td:
            proj = _make_project(Path(td))
            _save_choices(
                proj, ["01_open.mp4@1.00", "02_mid.mp4@4.00", "03_close.mp4@7.00"],
                overrides={"02_mid.mp4@4.00": {"start": 2.5, "end": 4.5}})
            plan = apply_shot_choices.build_plan_from_choices(proj)
            mid = plan["clips"][1]
            self.assertEqual((mid["start"], mid["end"]), (2.5, 4.5))

    def test_removed_candidates_are_dropped(self):
        with tempfile.TemporaryDirectory() as td:
            proj = _make_project(Path(td))
            # keep only the 3 needed clips; 02_mid's other candidates stay unselected
            _save_choices(proj, ["01_open.mp4@1.00", "02_mid.mp4@4.00", "03_close.mp4@7.00"])
            data = json.loads((proj / "work" / "shot_choices.json").read_text(encoding="utf-8"))
            data["removed"] = ["02_mid.mp4@1.00", "03_close.mp4@1.00"]
            (proj / "work" / "shot_choices.json").write_text(
                json.dumps(data, ensure_ascii=False), encoding="utf-8")
            plan = apply_shot_choices.build_plan_from_choices(proj)
            self.assertEqual(len(plan["clips"]), 3)

    def test_unconfirmed_choices_refused(self):
        with tempfile.TemporaryDirectory() as td:
            proj = _make_project(Path(td))
            _save_choices(proj, ["01_open.mp4@1.00", "02_mid.mp4@4.00", "03_close.mp4@7.00"],
                          confirmed=False)
            with self.assertRaises(ValueError):
                apply_shot_choices.apply_shot_choices(proj)

    def test_stale_choices_refused(self):
        with tempfile.TemporaryDirectory() as td:
            proj = _make_project(Path(td))
            _save_choices(proj, ["01_open.mp4@1.00", "02_mid.mp4@4.00", "03_close.mp4@7.00"],
                          sig="deadbeef")
            with self.assertRaises(ValueError):
                apply_shot_choices.apply_shot_choices(proj)

    def test_guardrail_violations_reported(self):
        with tempfile.TemporaryDirectory() as td:
            proj = _make_project(Path(td), target=30.0)  # 3s plan cannot reach 30s
            _save_choices(proj, ["01_open.mp4@1.00", "02_mid.mp4@4.00", "03_close.mp4@7.00"])
            with self.assertRaises(ValueError) as ctx:
                apply_shot_choices.apply_shot_choices(proj)
            self.assertIn("total duration", str(ctx.exception))

    def test_order_must_respect_filename_order(self):
        with tempfile.TemporaryDirectory() as td:
            proj = _make_project(Path(td))
            _save_choices(proj, ["01_open.mp4@1.00", "02_mid.mp4@4.00", "03_close.mp4@7.00"],
                          order=["03_close.mp4@7.00", "02_mid.mp4@4.00", "01_open.mp4@1.00"])
            with self.assertRaises(ValueError) as ctx:
                apply_shot_choices.apply_shot_choices(proj)
            self.assertIn("order", str(ctx.exception).lower())

    def test_copy_lines_bind_to_middle_clips(self):
        with tempfile.TemporaryDirectory() as td:
            proj = _make_project(Path(td), copy_text="翻面煎香\n")
            _save_choices(proj, ["01_open.mp4@1.00", "02_mid.mp4@4.00", "03_close.mp4@7.00"])
            plan = apply_shot_choices.build_plan_from_choices(proj)
            self.assertNotIn("subtitle_text", plan["clips"][0])
            self.assertEqual(plan["clips"][1]["subtitle_text"], "翻面煎香")
            self.assertNotIn("subtitle_text", plan["clips"][2])

    def test_copy_line_count_mismatch_refused(self):
        with tempfile.TemporaryDirectory() as td:
            proj = _make_project(Path(td), copy_text="第一句\n第二句\n")
            _save_choices(proj, ["01_open.mp4@1.00", "02_mid.mp4@4.00", "03_close.mp4@7.00"])
            with self.assertRaises(ValueError):
                apply_shot_choices.build_plan_from_choices(proj)

    def test_override_beyond_source_duration_refused(self):
        with tempfile.TemporaryDirectory() as td:
            proj = _make_project(Path(td))
            _save_choices(
                proj, ["01_open.mp4@1.00", "02_mid.mp4@4.00", "03_close.mp4@7.00"],
                overrides={"03_close.mp4@7.00": {"start": 9.5, "end": 10.5}})
            with self.assertRaises(ValueError):
                apply_shot_choices.build_plan_from_choices(proj)

    def test_frozen_rule_project_refused(self):
        with tempfile.TemporaryDirectory() as td:
            proj = _make_project(Path(td))
            settings = json.loads((proj / "project.json").read_text(encoding="utf-8"))
            settings["plan_mode"] = "rule"
            (proj / "project.json").write_text(json.dumps(settings), encoding="utf-8")
            _save_choices(proj, ["01_open.mp4@1.00", "02_mid.mp4@4.00", "03_close.mp4@7.00"])
            with self.assertRaises(ValueError):
                apply_shot_choices.apply_shot_choices(proj)

    def test_desktop_api_apply(self):
        import importlib
        desktop = importlib.import_module("桌面端")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            proj = _make_project(tmp)
            _save_choices(proj, ["01_open.mp4@1.00", "02_mid.mp4@4.00", "03_close.mp4@7.00"])
            r = desktop.shot_choices_apply(tmp, proj.name)
            self.assertTrue(r["ok"])
            self.assertTrue(Path(r["plan_path"]).is_file())

    def test_overlapping_candidates_refused(self):
        with tempfile.TemporaryDirectory() as td:
            proj = _make_project(Path(td))
            cand_path = proj / "work" / "shot_candidates.json"
            data = json.loads(cand_path.read_text(encoding="utf-8"))
            data["all_candidates"].append({
                "id": "02_mid.mp4@4.40", "source": "02_mid.mp4", "clip_index": 2,
                "start_sec": 3.9, "end_sec": 4.9, "duration_sec": 1.0,
                "thumbnail": "", "final_score": 0.8, "narrative_stage": "other",
                "reasons": [], "local_scores": {}, "ai_scores": {}, "duplicate_of": None})
            data["total_candidates"] = len(data["all_candidates"])
            cand_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            _save_choices(proj, ["01_open.mp4@1.00", "02_mid.mp4@4.00",
                                 "02_mid.mp4@4.40", "03_close.mp4@7.00"])
            with self.assertRaises(ValueError) as ctx:
                apply_shot_choices.apply_shot_choices(proj)
            self.assertIn("重叠", str(ctx.exception))

    def test_stale_candidates_when_frames_manifest_changed(self):
        with tempfile.TemporaryDirectory() as td:
            proj = _make_project(Path(td))
            (proj / "work" / "frames_manifest.json").write_text(
                '{"clips": []}', encoding="utf-8")
            _save_choices(proj, ["01_open.mp4@1.00", "02_mid.mp4@4.00", "03_close.mp4@7.00"])
            with self.assertRaises(ValueError) as ctx:
                apply_shot_choices.apply_shot_choices(proj)
            self.assertIn("过期", str(ctx.exception))

    def test_human_plan_locked_against_model_overwrite(self):
        with tempfile.TemporaryDirectory() as td:
            proj = _make_project(Path(td))
            _save_choices(proj, ["01_open.mp4@1.00", "02_mid.mp4@4.00", "03_close.mp4@7.00"])
            out = apply_shot_choices.apply_shot_choices(proj)
            self.assertTrue((proj / "work" / "shot_plan.locked.json").is_file())
            common.update_state(proj, "ANALYSIS", "PASSED", "test")
            # simulate a model rewriting the plan (still guardrail-valid ranges)
            plan = json.loads(out.read_text(encoding="utf-8"))
            plan["clips"][1]["start"], plan["clips"][1]["end"] = 4.1, 5.1
            out.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(pipeline.run_stage(proj, "PLAN"), 1)
            state = json.loads((proj / "work" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["stages"]["PLAN"]["status"], "BLOCKED")
            self.assertIn("锁定", state["stages"]["PLAN"]["note"])
            # unlocking explicitly lets the model plan through
            (proj / "work" / "shot_plan.locked.json").unlink()
            self.assertEqual(pipeline.run_stage(proj, "PLAN"), 0)

    def test_lock_rejects_stale_candidates(self):
        with tempfile.TemporaryDirectory() as td:
            proj = _make_project(Path(td))
            _save_choices(proj, ["01_open.mp4@1.00", "02_mid.mp4@4.00", "03_close.mp4@7.00"])
            apply_shot_choices.apply_shot_choices(proj)
            # ANALYSIS re-run after the human lock: candidates change, plan file does not
            cand_path = proj / "work" / "shot_candidates.json"
            data = json.loads(cand_path.read_text(encoding="utf-8"))
            data["total_candidates"] = int(data["total_candidates"]) + 1
            cand_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            common.update_state(proj, "ANALYSIS", "PASSED", "test")
            self.assertEqual(pipeline.run_stage(proj, "PLAN"), 1)
            state = json.loads((proj / "work" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["stages"]["PLAN"]["status"], "BLOCKED")
            self.assertIn("候选镜头已更新", state["stages"]["PLAN"]["note"])

    def test_desktop_unlock_clears_lock(self):
        import importlib
        desktop = importlib.import_module("桌面端")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            proj = _make_project(tmp)
            _save_choices(proj, ["01_open.mp4@1.00", "02_mid.mp4@4.00", "03_close.mp4@7.00"])
            desktop.shot_choices_apply(tmp, proj.name)
            got = desktop.shot_candidates_get(tmp, proj.name)
            self.assertTrue(got["has_lock"])
            self.assertFalse(got["lock_stale"])
            r = desktop.shot_plan_unlock(tmp, proj.name)
            self.assertTrue(r["unlocked"])
            got2 = desktop.shot_candidates_get(tmp, proj.name)
            self.assertFalse(got2["has_lock"])
            # unlocking is idempotent
            self.assertFalse(desktop.shot_plan_unlock(tmp, proj.name)["unlocked"])


if __name__ == "__main__":
    unittest.main()

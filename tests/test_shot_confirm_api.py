"""Tests for shot_candidates desktop API."""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class TestShotCandidatesAPI(unittest.TestCase):
    def _make_project(self, tmp: Path) -> Path:
        proj = tmp / "projects" / "2026-01-01_test_dish"
        (proj / "input" / "original").mkdir(parents=True)
        (proj / "work").mkdir(parents=True)
        (proj / "output").mkdir(parents=True)
        (proj / "project.json").write_text(json.dumps({
            "dish": "测试菜", "date": "2026-01-01", "pinyin": "test",
            "plan_mode": "model", "audio_mode": "muted",
            "export_mode": "1080", "grade_preset": "food",
            "subtitle_enabled": False, "subtitle_size": "medium",
            "target_duration_sec": 30, "title_text": "",
            "allow_skip_sources": False, "platforms": ["xhs"],
        }), encoding="utf-8")
        return proj

    def _write_candidates(self, proj: Path, frames_dir: Path | None = None) -> Path:
        frames_dir = frames_dir or (proj / "work" / "frames")
        frames_dir.mkdir(parents=True, exist_ok=True)
        (proj / "work" / "media_inventory.json").write_text(json.dumps({
            "files": [{"filename": "01_a.mp4", "duration_sec": 10.0, "status": "OK"},
                      {"filename": "02_b.mp4", "duration_sec": 10.0, "status": "OK"}]}),
            encoding="utf-8")
        img = frames_dir / "01_a" / "f_01_0001.00s.jpg"
        img.parent.mkdir(parents=True, exist_ok=True)
        img.write_bytes(b"\xff\xd8fakejpeg")
        cands = {
            "weights": {}, "manifest_sig": "x", "total_candidates": 2,
            "all_candidates": [
                {"id": "01_a.mp4@1.00", "source": "01_a.mp4", "clip_index": 1,
                 "start_sec": 0.5, "end_sec": 1.5, "duration_sec": 1.0,
                 "thumbnail": str(img), "final_score": 0.8, "narrative_stage": "other",
                 "reasons": ["clarity=local:1.00"]},
                {"id": "02_b.mp4@2.00", "source": "02_b.mp4", "clip_index": 2,
                 "start_sec": 1.5, "end_sec": 2.5, "duration_sec": 1.0,
                 "thumbnail": str(frames_dir / "02_b" / "f_01_0002.00s.jpg"),
                 "final_score": 0.7, "narrative_stage": "other", "reasons": []},
            ],
            "coverage": {"stages_covered": ["other"], "picked": []},
        }
        path = proj / "work" / "shot_candidates.json"
        path.write_text(json.dumps(cands, ensure_ascii=False), encoding="utf-8")
        return path

    def test_get_returns_defaults_when_no_files(self):
        import importlib
        desktop = importlib.import_module("桌面端")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            proj = self._make_project(tmp)
            r = desktop.shot_candidates_get(tmp, proj.name)
            self.assertEqual(r["candidates"]["all_candidates"], [])
            self.assertFalse(r["choices"]["confirmed"])

    def test_save_and_reload(self):
        import importlib
        desktop = importlib.import_module("桌面端")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            proj = self._make_project(tmp)
            r = desktop.shot_candidates_save(tmp, proj.name, {
                "removed": ["a.mp4@1.0"],
                "kept": ["b.mp4@2.0"],
                "order": ["b.mp4@2.0"],
                "time_overrides": {"b.mp4@2.0": {"start": 1.5, "end": 3.5}},
                "confirmed": True,
            })
            self.assertTrue(r["ok"])
            self.assertTrue(r["choices"]["confirmed"])
            # reload
            r2 = desktop.shot_candidates_get(tmp, proj.name)
            self.assertIn("a.mp4@1.0", r2["choices"]["removed"])
            self.assertEqual(r2["choices"]["time_overrides"]["b.mp4@2.0"]["start"], 1.5)

    def _write_rich_candidates(self, proj: Path, sources=("01_a.mp4", "02_b.mp4", "03_c.mp4"),
                               per_source: int = 8, step: float = 1.0, dur: float = 10.0) -> Path:
        for s in sources:
            (proj / "input" / "original" / s).write_bytes(b"x")
        (proj / "work" / "media_inventory.json").write_text(json.dumps({
            "files": [{"filename": s, "duration_sec": dur, "status": "OK"} for s in sources]}),
            encoding="utf-8")
        (proj / "work" / "frames").mkdir(parents=True, exist_ok=True)
        cands = []
        for i, s in enumerate(sources, 1):
            for k in range(per_source):
                t = 0.5 + k * step
                cands.append({
                    "id": f"{s}@{t:.2f}", "source": s, "clip_index": i,
                    "start_sec": round(t - 0.5, 3), "end_sec": round(t + 0.5, 3),
                    "duration_sec": 1.0, "thumbnail": "",
                    "final_score": round(0.9 - 0.05 * k, 3),
                    "narrative_stage": "other", "reasons": [], "local_scores": {},
                    "ai_scores": {}, "duplicate_of": None})
        path = proj / "work" / "shot_candidates.json"
        path.write_text(json.dumps({
            "weights": {}, "manifest_sig": "x", "total_candidates": len(cands),
            "all_candidates": cands, "coverage": {}}, ensure_ascii=False), encoding="utf-8")
        return path

    def test_get_recommends_guardrail_valid_default_that_applies(self):
        import importlib
        desktop = importlib.import_module("桌面端")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            proj = self._make_project(tmp)
            pj = json.loads((proj / "project.json").read_text(encoding="utf-8"))
            pj["target_duration_sec"] = 10.0
            (proj / "project.json").write_text(json.dumps(pj, ensure_ascii=False), encoding="utf-8")
            self._write_rich_candidates(proj)
            r = desktop.shot_candidates_get(tmp, proj.name)
            self.assertFalse(r["has_saved_choices"])
            self.assertEqual(r["source_order"], ["01_a.mp4", "02_b.mp4", "03_c.mp4"])
            rec = r["recommended"]["order"]
            self.assertEqual(len(rec), 10)
            by_id = {c["id"]: c for c in r["candidates"]["all_candidates"]}
            self.assertEqual(by_id[rec[0]]["source"], "01_a.mp4")
            self.assertEqual(by_id[rec[-1]]["source"], "03_c.mp4")
            # the UI default (recommended kept, everything else removed) applies
            removed = [c["id"] for c in r["candidates"]["all_candidates"] if c["id"] not in set(rec)]
            desktop.shot_candidates_save(tmp, proj.name, {
                "removed": removed, "kept": rec, "order": rec,
                "time_overrides": {}, "confirmed": True})
            applied = desktop.shot_choices_apply(tmp, proj.name)
            self.assertTrue(Path(applied["plan_path"]).is_file())

    def test_confirm_rejects_overlapping_kept_but_draft_saves(self):
        import importlib
        desktop = importlib.import_module("桌面端")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            proj = self._make_project(tmp)
            self._write_rich_candidates(proj, per_source=4, step=0.3)
            both = ["01_a.mp4@0.50", "01_a.mp4@0.80"]  # 0-1s 与 0.3-1.3s 重叠 0.7s
            r = desktop.shot_candidates_save(tmp, proj.name, {
                "kept": both, "order": both, "time_overrides": {}, "confirmed": False})
            self.assertTrue(r["ok"])
            with self.assertRaises(ValueError) as ctx:
                desktop.shot_candidates_save(tmp, proj.name, {
                    "kept": both, "order": both, "time_overrides": {}, "confirmed": True})
            self.assertIn("重叠", str(ctx.exception))

    def test_get_exposes_thumb_rel_sig_and_durations(self):
        import importlib
        desktop = importlib.import_module("桌面端")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            proj = self._make_project(tmp)
            self._write_candidates(proj)
            r = desktop.shot_candidates_get(tmp, proj.name)
            c0 = r["candidates"]["all_candidates"][0]
            self.assertEqual(c0["thumb_rel"], "01_a/f_01_0001.00s.jpg")
            self.assertEqual(r["durations"]["01_a.mp4"], 10.0)
            self.assertEqual(r["candidates_sig"],
                             hashlib.sha256((proj / "work" / "shot_candidates.json").read_bytes()).hexdigest())
            self.assertFalse(r["choices_stale"])

    def test_save_validates_time_override_bounds(self):
        import importlib
        desktop = importlib.import_module("桌面端")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            proj = self._make_project(tmp)
            self._write_candidates(proj)
            base = {"kept": ["01_a.mp4@1.00"], "order": ["01_a.mp4@1.00"], "confirmed": False}
            bad_cases = [
                {"start": 2.0, "end": 1.0},      # end <= start
                {"start": -1.0, "end": 0.5},     # negative
                {"start": 0.0, "end": 0.3},      # shorter than 0.8s guardrail
                {"start": 0.0, "end": 5.0},      # longer than 3.5s guardrail
                {"start": 0.0, "end": 12.0},     # beyond source duration (10s)
                {"start": "abc", "end": 1.0},    # not a number
                {"start": None, "end": 1.0},     # not a number
            ]
            for ov in bad_cases:
                with self.assertRaises(ValueError, msg=str(ov)):
                    desktop.shot_candidates_save(tmp, proj.name, {
                        **base, "time_overrides": {"01_a.mp4@1.00": ov}})

    def test_save_rejects_unknown_candidate_key(self):
        import importlib
        desktop = importlib.import_module("桌面端")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            proj = self._make_project(tmp)
            self._write_candidates(proj)
            with self.assertRaises(ValueError):
                desktop.shot_candidates_save(tmp, proj.name, {
                    "kept": ["nope.mp4@9.9"], "order": [], "time_overrides": {},
                    "confirmed": False})
            with self.assertRaises(ValueError):
                desktop.shot_candidates_save(tmp, proj.name, {
                    "kept": ["01_a.mp4@1.00"], "order": [],
                    "time_overrides": {"nope.mp4@9.9": {"start": 0, "end": 1}},
                    "confirmed": False})

    def test_remove_restore_and_order_persist(self):
        import importlib
        desktop = importlib.import_module("桌面端")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            proj = self._make_project(tmp)
            self._write_candidates(proj)
            # remove one, reorder the rest
            r = desktop.shot_candidates_save(tmp, proj.name, {
                "removed": ["02_b.mp4@2.00"], "kept": ["01_a.mp4@1.00"],
                "order": ["01_a.mp4@1.00"], "time_overrides": {}, "confirmed": False})
            self.assertEqual(r["choices"]["removed"], ["02_b.mp4@2.00"])
            # restore: removed list empty again, both kept
            r2 = desktop.shot_candidates_save(tmp, proj.name, {
                "removed": [], "kept": ["02_b.mp4@2.00", "01_a.mp4@1.00"],
                "order": ["02_b.mp4@2.00", "01_a.mp4@1.00"],
                "time_overrides": {}, "confirmed": False})
            self.assertEqual(r2["choices"]["removed"], [])
            self.assertEqual(r2["choices"]["order"], ["02_b.mp4@2.00", "01_a.mp4@1.00"])
            r3 = desktop.shot_candidates_get(tmp, proj.name)
            self.assertEqual(r3["choices"]["order"], ["02_b.mp4@2.00", "01_a.mp4@1.00"])

    def test_choices_stale_when_candidates_regenerated(self):
        import importlib
        desktop = importlib.import_module("桌面端")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            proj = self._make_project(tmp)
            path = self._write_candidates(proj)
            desktop.shot_candidates_save(tmp, proj.name, {
                "kept": ["01_a.mp4@1.00"], "order": ["01_a.mp4@1.00"],
                "time_overrides": {}, "confirmed": True})
            self.assertFalse(desktop.shot_candidates_get(tmp, proj.name)["choices_stale"])
            data = json.loads(path.read_text(encoding="utf-8"))
            data["total_candidates"] = 99
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            self.assertTrue(desktop.shot_candidates_get(tmp, proj.name)["choices_stale"])


class TestFrameRoute(unittest.TestCase):
    """GET /frame serves only this project's work/frames images, with token."""

    def setUp(self):
        import importlib
        self.desktop = importlib.import_module("桌面端")
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.proj = self.root / "projects" / "2026-01-01_test_dish"
        (self.proj / "work" / "frames" / "01_a").mkdir(parents=True)
        self.img = self.proj / "work" / "frames" / "01_a" / "f_01.jpg"
        self.img.write_bytes(b"\xff\xd8jpegdata")
        (self.root / "secret.jpg").write_bytes(b"secret")
        self.server, self.token = self.desktop.make_server(self.root, 0, token="tok")
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.td.cleanup()

    def _get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as r:
            return r.status, r.read()

    def test_serves_project_frame_with_token(self):
        status, body = self._get(
            f"/frame?folder={self.proj.name}&name=01_a/f_01.jpg&token=tok")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"\xff\xd8jpegdata")

    def test_frame_requires_token(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._get(f"/frame?folder={self.proj.name}&name=01_a/f_01.jpg")
        self.assertEqual(ctx.exception.code, 403)

    def test_frame_rejects_traversal_and_outside_files(self):
        for name in ("../secret.jpg", "..%2F..%2Fsecret.jpg", "C:/Windows/win.ini",
                     "/etc/passwd", "01_a/missing.jpg", "01_a/../../project.json"):
            with self.assertRaises(urllib.error.HTTPError, msg=name) as ctx:
                self._get(f"/frame?folder={self.proj.name}&name={name}&token=tok")
            self.assertEqual(ctx.exception.code, 404, name)

    def test_frame_rejects_bad_folder(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._get("/frame?folder=../..&name=01_a/f_01.jpg&token=tok")
        self.assertEqual(ctx.exception.code, 404)


if __name__ == "__main__":
    unittest.main()

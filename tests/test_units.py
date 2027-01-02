"""Unit tests (stdlib only, no ffmpeg required except where skipped)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fvs_common as common  # noqa: E402
import stage_deliver  # noqa: E402
import stage_qc  # noqa: E402
import stage_render  # noqa: E402
import stage_subtitles  # noqa: E402


def make_project(tmp: Path) -> Path:
    project = tmp / "2026-01-01_test_dish"
    (project / "input" / "original").mkdir(parents=True)
    (project / "work").mkdir()
    (project / "output").mkdir()
    (project / "logs").mkdir()
    (project / "input" / "original" / "01.mp4").write_bytes(b"fake")
    return project


class TestSrt(unittest.TestCase):
    def test_roundtrip(self):
        items = [{"start": 0.0, "end": 1.5, "text": "热锅"}, {"start": 2.0, "end": 3.25, "text": "下锅"}]
        parsed = common.parse_srt(common.render_srt(items))
        self.assertEqual([p["text"] for p in parsed], ["热锅", "下锅"])
        self.assertAlmostEqual(parsed[1]["end"], 3.25)

    def test_bad_timestamp(self):
        with self.assertRaises(ValueError):
            common.parse_srt("1\n00:99:00,000 --> 00:00:02,000\nx\n")


class TestValidation(unittest.TestCase):
    def test_edit_plan_ok_and_bad(self):
        with tempfile.TemporaryDirectory() as td:
            project = make_project(Path(td))
            good = {"output": {"width": 1080, "height": 1920, "fps": 30, "audio_mode": "retain"},
                    "clips": [{"source": "01.mp4", "start": 0, "end": 3}]}
            self.assertEqual(common.validate_edit_plan(good, project), [])
            bad = {"output": {"width": 1081, "fps": 99, "preset": "ludicrous"},
                   "clips": [{"source": "../escape.mp4", "start": -1, "end": 0, "speed": 9, "fit": "stretch"}]}
            errors = common.validate_edit_plan(bad, project)
            self.assertGreaterEqual(len(errors), 5)

    def test_visual_analysis(self):
        self.assertTrue(common.validate_visual_analysis({}))
        self.assertTrue(common.validate_visual_analysis({"clips": [{"source": "01.mp4"}]}))
        self.assertEqual(
            common.validate_visual_analysis({"clips": [{"source": "01.mp4", "description": "热锅"}]}), []
        )


class TestAudioMode(unittest.TestCase):
    def test_precedence(self):
        with tempfile.TemporaryDirectory() as td:
            project = make_project(Path(td))
            (project / "TASK.md").write_text("音频要求：完全静音，删除音频流", encoding="utf-8")
            cfg = {"audio": {"default_mode": "task_defined"}}
            self.assertEqual(common.detect_audio_mode(project, cfg), (True, "TASK.md"))
            (project / "project.json").write_text(json.dumps({"audio_mode": "retain"}), encoding="utf-8")
            self.assertEqual(common.detect_audio_mode(project, cfg), (False, "project.json.audio_mode"))
            # project.json wins over edit_plan (user setting beats model plan)
            plan = {"output": {"muted": True}}
            self.assertEqual(common.detect_audio_mode(project, cfg, plan), (False, "project.json.audio_mode"))


class TestRenderHelpers(unittest.TestCase):
    def test_atempo_chain(self):
        self.assertEqual(stage_render._atempo_chain(1.0), "atempo=1.000000")
        self.assertIn("atempo=2.000000", stage_render._atempo_chain(4.0))
        self.assertIn("atempo=0.500000", stage_render._atempo_chain(0.25))

    def test_encoder_opts_bitrate_cap(self):
        opts = stage_render._build_encoder_opts("libx264", "yuv420p", "medium", 18, 18)
        self.assertIn("-maxrate", opts)
        qsv = stage_render._build_encoder_opts("h264_qsv", "yuv420p", "medium", 18, 18)
        self.assertIn("-global_quality", qsv)


class TestFindTool(unittest.TestCase):
    def test_env_var_wins(self):
        with tempfile.NamedTemporaryFile(delete=False) as f:
            path = f.name
        try:
            os.environ["FVS_FFMPEG"] = path
            self.assertEqual(common.find_tool("ffmpeg"), path)
        finally:
            os.environ.pop("FVS_FFMPEG", None)
            os.unlink(path)

    def test_validated_tool_rejects_explicit_invalid_path(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = {"tools": {"ffmpeg": str(Path(td) / "missing.exe")}}
            path, err = common.validated_tool("ffmpeg", cfg)
            self.assertIsNone(path)
            self.assertIn("not a file", err)


class TestSubtitleGate(unittest.TestCase):
    def test_inference_only_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            project = make_project(Path(td))
            evidence = [{"text": "加牛肉", "start": 0, "end": 1, "confidence": 0.9,
                         "evidence": [{"type": "INFERENCE", "source": "菜谱"}]}]
            (project / "work" / "subtitle_evidence.json").write_text(
                json.dumps(evidence, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(stage_subtitles.run_subtitles(project), 1)
            self.assertFalse((project / "output" / "subtitles.srt").exists())

    def test_visual_evidence_passes(self):
        with tempfile.TemporaryDirectory() as td:
            project = make_project(Path(td))
            evidence = [{"text": "热锅", "start": 0, "end": 1, "confidence": 0.95,
                         "evidence": [{"type": "VISUAL", "source": "01.mp4", "time": "00:00:01"}]}]
            (project / "work" / "subtitle_evidence.json").write_text(
                json.dumps(evidence, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(stage_subtitles.run_subtitles(project), 0)
            self.assertTrue((project / "output" / "subtitles.srt").exists())


class TestDeliverStale(unittest.TestCase):
    def test_stale_candidate_blocked_and_no_final(self):
        with tempfile.TemporaryDirectory() as td:
            project = make_project(Path(td))
            candidate = project / "work" / "rendered_candidate.mp4"
            candidate.write_bytes(b"candidate-v2")
            (project / "output" / "edit_plan.json").write_text("{}", encoding="utf-8")
            (project / "output" / "subtitles.srt").write_text(
                "1\n00:00:00,000 --> 00:00:01,000\nx\n", encoding="utf-8")
            val = {
                "overall_status": "PASSED",
                "candidate_sha256": "0" * 64,  # QC was for a different candidate
                "edit_plan_sha256": common.sha256_file(project / "output" / "edit_plan.json"),
                "subtitles_sha256": common.sha256_file(project / "output" / "subtitles.srt"),
                "input_fingerprint": common.input_fingerprint(project),
                "duration_sec": 1.0,
                "audio_stream_count": 0,
                "checks": [],
            }
            (project / "output" / "validation_report.json").write_text(json.dumps(val), encoding="utf-8")
            self.assertEqual(stage_deliver.run_deliver(project), 1)
            self.assertFalse((project / "output" / "final.mp4").exists())


class TestDeterministicPlan(unittest.TestCase):
    def _project_with_inventory(self, tmp: Path) -> Path:
        project = make_project(tmp)
        for name in ("01_open.mp4", "02_step.mp4", "03_close.mp4"):
            (project / "input" / "original" / name).write_bytes(b"fake")
        (project / "input" / "original" / "01.mp4").unlink()
        inventory = {"files": [
            {"filename": n, "status": "OK", "duration_sec": 10.0}
            for n in ("01_open.mp4", "02_step.mp4", "03_close.mp4")]}
        (project / "work" / "media_inventory.json").write_text(json.dumps(inventory), encoding="utf-8")
        (project / "project.json").write_text(json.dumps(
            {"audio_mode": "muted", "target_duration_sec": 8.0}), encoding="utf-8")
        return project

    def test_parse_copy_styles(self):
        import generate_plan
        plain = generate_plan.parse_copy("# comment\n放南瓜\n")
        self.assertEqual(plain[0]["text"], "放南瓜")
        tagged = generate_plan.parse_copy("03_a.mp4 | 2.0-4.0 | 放南瓜\n")
        self.assertEqual((tagged[0]["source"], tagged[0]["start"], tagged[0]["end"]),
                         ("03_a.mp4", 2.0, 4.0))

    def test_generate_plan_tagged_copy(self):
        import generate_plan
        with tempfile.TemporaryDirectory() as td:
            project = self._project_with_inventory(Path(td))
            (project / "copy.txt").write_text(
                "02_step.mp4 | 1.0-3.0 | 第一步\n02_step.mp4 | 3.0-4.0 | 第一步\n", encoding="utf-8")
            plan = generate_plan.build_plan(project)
            self.assertEqual([c["source"] for c in plan["clips"]],
                             ["01_open.mp4", "02_step.mp4", "02_step.mp4", "03_close.mp4"])
            self.assertEqual(plan["output"]["crf"], 18)
            bound = common.plan_bound_subtitles(plan)
            # same text on consecutive clips merges, times follow timeline
            self.assertEqual(len(bound), 1)
            self.assertEqual((bound[0]["start"], bound[0]["end"]), (3.0, 6.0))

    def test_generate_plan_plain_copy_and_no_copy(self):
        import generate_plan
        with tempfile.TemporaryDirectory() as td:
            project = self._project_with_inventory(Path(td))
            plan = generate_plan.build_plan(project)  # no copy: equal split
            self.assertEqual(len(plan["clips"]), 3)
            (project / "copy.txt").write_text("第一步\n", encoding="utf-8")
            plan = generate_plan.build_plan(project)
            self.assertEqual(plan["clips"][1]["subtitle_text"], "第一步")

    def _plain_capacity_project(self, tmp: Path, durations: dict[str, float]) -> Path:
        project = make_project(tmp)
        names = ["01_open.mp4", *list(durations), "06_close.mp4"]
        for name in names:
            (project / "input" / "original" / name).write_bytes(b"fake")
        (project / "input" / "original" / "01.mp4").unlink()
        all_durations = {"01_open.mp4": 10.0, **durations, "06_close.mp4": 10.0}
        (project / "work" / "media_inventory.json").write_text(json.dumps(
            {"files": [{"filename": n, "status": "OK", "duration_sec": d}
                       for n, d in all_durations.items()]}), encoding="utf-8")
        (project / "project.json").write_text(json.dumps(
            {"audio_mode": "muted", "target_duration_sec": 60.0}), encoding="utf-8")
        return project

    def test_plain_copy_integer_threshold_no_overflow(self):
        """Regression: 7/25*25 == 7.000000000000001 drifted one line into
        the 8-capacity source, overflowing its 16s duration."""
        import generate_plan
        with tempfile.TemporaryDirectory() as td:
            project = self._plain_capacity_project(Path(td), {
                "02_a.mp4": 14.0, "03_b.mp4": 16.0,
                "04_c.mp4": 14.0, "05_d.mp4": 6.0})
            (project / "copy.txt").write_text(
                "\n".join(f"第{i}句" for i in range(1, 26)) + "\n", encoding="utf-8")
            plan = generate_plan.build_plan(project)
            counts = {n: sum(1 for c in plan["clips"]
                             if c["source"] == n and c.get("subtitle_text"))
                      for n in ("02_a.mp4", "03_b.mp4", "04_c.mp4", "05_d.mp4")}
            self.assertEqual(counts, {"02_a.mp4": 7, "03_b.mp4": 8,
                                      "04_c.mp4": 7, "05_d.mp4": 3})
            durations = {"01_open.mp4": 10.0, "02_a.mp4": 14.0, "03_b.mp4": 16.0,
                         "04_c.mp4": 14.0, "05_d.mp4": 6.0, "06_close.mp4": 10.0}
            for c in plan["clips"]:
                self.assertLessEqual(c["end"], durations[c["source"]] + 0.05)

    def test_plain_copy_short_source_no_overflow(self):
        import generate_plan
        with tempfile.TemporaryDirectory() as td:
            project = self._plain_capacity_project(Path(td), {
                "02_a.mp4": 1.0, "03_b.mp4": 10.0})
            (project / "copy.txt").write_text(
                "\n".join(f"第{i}句" for i in range(1, 6)) + "\n", encoding="utf-8")
            plan = generate_plan.build_plan(project)
            for c in plan["clips"]:
                self.assertLessEqual(c["end"], 10.0)
            short_clips = [c for c in plan["clips"] if c["source"] == "02_a.mp4"]
            self.assertEqual(len(short_clips), 1)
            self.assertEqual(short_clips[0]["end"], 1.0)

    def test_allow_failed_media_ignored_by_plan(self):
        import generate_plan
        with tempfile.TemporaryDirectory() as td:
            project = self._project_with_inventory(Path(td))
            (project / "input" / "original" / "04_bad.mp4").write_bytes(b"broken")
            (project / "project.json").write_text(json.dumps(
                {"audio_mode": "muted", "target_duration_sec": 8.0,
                 "allow_failed_media": ["04_bad.mp4"]}), encoding="utf-8")
            plan = generate_plan.build_plan(project)
            self.assertEqual([c["source"] for c in plan["clips"]],
                             ["01_open.mp4", "02_step.mp4", "03_close.mp4"])
            self.assertEqual(common.validate_model_plan(plan, project, []), [])

    def test_custom_srt_path_respected(self):
        with tempfile.TemporaryDirectory() as td:
            project = make_project(Path(td))
            (project / "copy.txt").write_text("第一步\n", encoding="utf-8")
            plan = {"output": {"width": 1080, "height": 1920, "fps": 30},
                    "subtitles": {"enabled": True, "srt_path": "output/custom.srt"},
                    "clips": [{"source": "01.mp4", "start": 0, "end": 1,
                               "subtitle_text": "第一步"}]}
            (project / "output" / "edit_plan.json").write_text(
                json.dumps(plan, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(stage_subtitles.run_subtitles(project), 0)
            self.assertTrue((project / "output" / "custom.srt").is_file())
            self.assertFalse((project / "output" / "subtitles.srt").exists())

    def test_rotation_single_source(self):
        import stage_media
        stream = {"side_data_list": [{"rotation": -90}], "tags": {"rotate": "180"}}
        self.assertEqual(common.extract_rotation(stream), 90)
        self.assertEqual(stage_media._extract_rotation(stream), 90)
        self.assertEqual(stage_render._extract_rotation(stream), 90)


class TestColorAndLoudness(unittest.TestCase):
    def test_hdr_detection_and_prefix(self):
        hdr = {"color_transfer": "smpte2084", "color_primaries": "bt2020", "pix_fmt": "yuv420p10le"}
        self.assertTrue(stage_render._is_hdr(hdr))
        self.assertIn("zscale", stage_render._color_prefix(hdr, 0))
        self.assertIn("transpose=1", stage_render._color_prefix({}, 90))
        self.assertEqual(stage_render._color_prefix({"color_primaries": "bt709"}, 0), "")

    def test_audio_chain_loudnorm(self):
        chain = stage_render._audio_chain(1.0, 2.0, {"enabled": True})
        self.assertIn("loudnorm=I=-16:TP=-1.5", chain)
        chain_off = stage_render._audio_chain(1.0, 2.0, {"enabled": False})
        self.assertNotIn("loudnorm", chain_off)


class TestPlanModes(unittest.TestCase):
    def _project(self, tmp: Path, mode: str) -> Path:
        project = make_project(tmp)
        for name in ("01_open.mp4", "02_step.mp4", "03_close.mp4"):
            (project / "input" / "original" / name).write_bytes(b"fake")
        (project / "input" / "original" / "01.mp4").unlink()
        (project / "project.json").write_text(json.dumps(
            {"audio_mode": "muted", "target_duration_sec": 8.0, "plan_mode": mode}), encoding="utf-8")
        (project / "copy.txt").write_text("第一步\n", encoding="utf-8")
        return project

    def _model_plan(self, subtitle="第一步", opening="01_open.mp4", dur=2.0):
        return {"version": "1.0", "output": {"width": 1080, "height": 1920, "fps": 30,
                                             "muted": True, "target_duration_sec": 8.0},
                "clips": [
                    {"id": "shot_01", "source": opening, "start": 1.0, "end": 1.0 + 3.0,
                     "speed": 1.0, "fit": "cover", "transition_after": {"type": "cut", "duration": 0}},
                    {"id": "shot_02", "source": "02_step.mp4", "start": 5.0, "end": 5.0 + dur,
                     "speed": 1.0, "fit": "cover", "transition_after": {"type": "cut", "duration": 0},
                     "subtitle_text": subtitle},
                    {"id": "shot_03", "source": "03_close.mp4", "start": 0.0, "end": 3.0,
                     "speed": 1.0, "fit": "cover", "transition_after": {"type": "cut", "duration": 0}},
                ]}

    def test_plan_mode_default_model(self):
        with tempfile.TemporaryDirectory() as td:
            project = make_project(Path(td))
            self.assertEqual(common.plan_mode(project), "model")

    def test_model_guardrails(self):
        with tempfile.TemporaryDirectory() as td:
            project = self._project(Path(td), "model")
            self.assertEqual(common.validate_model_plan(self._model_plan(), project, ["第一步"]), [])
            self.assertTrue(common.validate_model_plan(
                self._model_plan(subtitle="改掉的文案"), project, ["第一步"]))
            self.assertTrue(common.validate_model_plan(
                self._model_plan(opening="02_step.mp4"), project, ["第一步"]))
            self.assertTrue(common.validate_model_plan(
                self._model_plan(dur=5.0), project, ["第一步"]))

    def test_qc_duration_range_follows_target(self):
        # Desktop choices 15/28/45/60: range = target ±2, not legacy 25-30.
        for target in (15, 28, 45, 60):
            self.assertEqual(
                stage_qc.qc_duration_range(float(target), 2.0, {}, {}),
                (target - 2.0, target + 2.0))
        # No target: legacy/config window.
        self.assertEqual(stage_qc.qc_duration_range(None, 2.0, {}, {}), (25.0, 30.0))
        self.assertEqual(
            stage_qc.qc_duration_range(None, 2.0, {},
                                       {"duration_min_sec": 5, "duration_max_sec": 15}),
            (5.0, 15.0))
        # Explicit project.json range wins over target-derived range.
        self.assertEqual(
            stage_qc.qc_duration_range(45.0, 2.0,
                                       {"duration_min_sec": 40, "duration_max_sec": 50}, {}),
            (40.0, 50.0))

    def test_model_guardrail_no_skipped_middle_and_total(self):
        with tempfile.TemporaryDirectory() as td:
            project = self._project(Path(td), "model")
            (project / "input" / "original" / "02b_extra.mp4").write_bytes(b"fake")
            # sources: 01_open, 02_step, 02b_extra, 03_close; plan skips 02b.
            errors = common.validate_model_plan(self._model_plan(), project, ["第一步"])
            self.assertTrue(any("02b_extra.mp4" in e and "至少出现一次" in e
                                for e in errors), errors)
            # Total far from target (8s) is rejected even with all middles used.
            with tempfile.TemporaryDirectory() as td2:
                project2 = self._project(Path(td2), "model")
                plan = self._model_plan(dur=3.5)
                plan["clips"][0]["end"] = 1.0 + 3.5
                plan["clips"][2]["end"] = 3.5
                errors = common.validate_model_plan(plan, project2, ["第一步"])
                self.assertTrue(any("total duration" in e for e in errors), errors)

    def test_pipeline_model_mode_blocks_then_passes(self):
        import pipeline
        with tempfile.TemporaryDirectory() as td:
            project = self._project(Path(td), "model")
            for stage in ("ENV", "MEDIA", "FRAMES"):
                common.update_state(project, stage, "PASSED", "test setup")
            # No visual analysis yet: ANALYSIS blocked even though copy.txt exists
            self.assertEqual(pipeline.run_stage(project, "ANALYSIS"), 1)
            (project / "work" / "visual_analysis.json").write_text(json.dumps(
                {"clips": [{"source": n, "description": "shot"} for n in
                           ("01_open.mp4", "02_step.mp4", "03_close.mp4")]}),
                encoding="utf-8")
            self.assertEqual(pipeline.run_stage(project, "ANALYSIS"), 0)
            # No plan: PLAN blocked, must not auto-generate in model mode
            self.assertEqual(pipeline.run_stage(project, "PLAN"), 1)
            self.assertFalse((project / "output" / "edit_plan.json").exists())
            (project / "output" / "edit_plan.json").write_text(
                json.dumps(self._model_plan(), ensure_ascii=False), encoding="utf-8")
            self.assertEqual(pipeline.run_stage(project, "PLAN"), 0)
            # PLAN pass froze ranges into copy.txt and switched to rule
            self.assertEqual(common.plan_mode(project), "rule")
            frozen = (project / "copy.txt").read_text(encoding="utf-8")
            self.assertIn("02_step.mp4 | 5.000-7.000 | 第一步", frozen)
            self.assertTrue((project / "copy.original.txt").exists())
            # Rule regeneration reproduces the model-selected timeline exactly
            import generate_plan
            inventory = {"files": [{"filename": n, "status": "OK", "duration_sec": 10.0}
                                   for n in ("01_open.mp4", "02_step.mp4", "03_close.mp4")]}
            (project / "work" / "media_inventory.json").write_text(
                json.dumps(inventory), encoding="utf-8")
            rebuilt = generate_plan.build_plan(project)
            self.assertEqual(
                [(c["source"], c["start"], c["end"]) for c in rebuilt["clips"]],
                [("01_open.mp4", 1.0, 4.0), ("02_step.mp4", 5.0, 7.0), ("03_close.mp4", 0.0, 3.0)])


class TestAuditRegressions(unittest.TestCase):
    def test_model_without_copy_blocked(self):
        """字幕可空：没有 copy.txt 时 ANALYSIS 仍要求 visual_analysis.json。"""
        import pipeline
        with tempfile.TemporaryDirectory() as td:
            project = TestPlanModes()._project(Path(td), "model")
            (project / "copy.txt").unlink()
            for stage in ("ENV", "MEDIA", "FRAMES"):
                common.update_state(project, stage, "PASSED", "test setup")
            # 阻塞原因只剩「没写 visual_analysis.json」，不再是因为缺文案
            self.assertEqual(pipeline.run_stage(project, "ANALYSIS"), 1)
            state = json.loads((project / "work" / "state.json").read_text(encoding="utf-8"))
            note = state["stages"]["ANALYSIS"].get("note") or ""
            self.assertIn("visual_analysis.json", note)
            self.assertNotIn("copy.txt", note)

    def test_model_without_copy_passes_when_plan_has_no_subtitle(self):
        """字幕可空：无 copy.txt + 计划不带 subtitle_text → ANALYSIS/PLAN 通过。"""
        import pipeline
        with tempfile.TemporaryDirectory() as td:
            project = TestPlanModes()._project(Path(td), "model")
            (project / "copy.txt").unlink()
            for stage in ("ENV", "MEDIA", "FRAMES"):
                common.update_state(project, stage, "PASSED", "test setup")
            (project / "work" / "visual_analysis.json").write_text(json.dumps(
                {"clips": [{"source": n, "description": "shot"} for n in
                           ("01_open.mp4", "02_step.mp4", "03_close.mp4")]}),
                encoding="utf-8")
            self.assertEqual(pipeline.run_stage(project, "ANALYSIS"), 0)
            plan = TestPlanModes()._model_plan(subtitle="")
            (project / "output" / "edit_plan.json").write_text(
                json.dumps(plan, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(pipeline.run_stage(project, "PLAN"), 0)
            self.assertEqual(common.plan_mode(project), "rule")
            frozen = (project / "copy.txt").read_text(encoding="utf-8")
            self.assertIn("02_step.mp4 | 5.000-7.000 |", frozen)
            self.assertFalse((project / "copy.original.txt").exists())

    def test_model_plan_with_subtitle_but_no_copy_still_blocked(self):
        """模型自创字幕仍然必须拦下：计划带 subtitle_text 但没有 copy.txt。"""
        import pipeline
        with tempfile.TemporaryDirectory() as td:
            project = TestPlanModes()._project(Path(td), "model")
            (project / "copy.txt").unlink()
            for stage in ("ENV", "MEDIA", "FRAMES"):
                common.update_state(project, stage, "PASSED", "test setup")
            (project / "work" / "visual_analysis.json").write_text(json.dumps(
                {"clips": [{"source": n, "description": "shot"} for n in
                           ("01_open.mp4", "02_step.mp4", "03_close.mp4")]}),
                encoding="utf-8")
            self.assertEqual(pipeline.run_stage(project, "ANALYSIS"), 0)
            (project / "output" / "edit_plan.json").write_text(
                json.dumps(TestPlanModes()._model_plan(), ensure_ascii=False),
                encoding="utf-8")
            self.assertEqual(pipeline.run_stage(project, "PLAN"), 1)

    def test_allow_skip_sources_lets_model_drop_a_middle_source(self):
        """allow_skip_sources=true 时允许整条丢弃中间素材。"""
        with tempfile.TemporaryDirectory() as td:
            project = TestPlanModes()._project(Path(td), "model")
            # 排在 02_step 之前的中间素材（不能放最后，否则会变成结尾素材）
            (project / "input" / "original" / "02_extra.mp4").write_bytes(b"fake")
            plan = TestPlanModes()._model_plan()
            # 默认严格：多出来的中间素材没用上 → 报错
            errors = common.validate_model_plan(plan, project, ["第一步"])
            self.assertTrue(any("缺少以下中间素材" in e and "02_extra.mp4" in e
                                for e in errors), errors)
            self.assertTrue(any("allow_skip_sources" in e for e in errors), errors)
            # 打开开关后同一份计划通过
            (project / "project.json").write_text(json.dumps(
                {"audio_mode": "muted", "target_duration_sec": 8.0,
                 "plan_mode": "model", "allow_skip_sources": True}), encoding="utf-8")
            self.assertEqual(common.validate_model_plan(plan, project, ["第一步"]), [])

    def test_allow_skip_sources_must_be_bool(self):
        with tempfile.TemporaryDirectory() as td:
            project = TestPlanModes()._project(Path(td), "model")
            (project / "project.json").write_text(json.dumps(
                {"plan_mode": "model", "allow_skip_sources": "yes"}), encoding="utf-8")
            errors = common.validate_project_settings(project)
            self.assertTrue(any("allow_skip_sources" in e for e in errors), errors)

    def test_xfade_injection_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            project = make_project(Path(td))
            plan = TestPlanModes()._model_plan()
            plan["clips"][0]["transition_after"] = {
                "type": "xfade", "duration": 0.5, "xfade_transition": "fade,negate"}
            self.assertTrue(common.validate_edit_plan(plan, project))

    def test_parse_copy_pipe_in_text(self):
        import generate_plan
        entries = generate_plan.parse_copy("放|南瓜\n")
        self.assertEqual(entries[0]["text"], "放|南瓜")
        with self.assertRaises(ValueError):
            generate_plan.parse_copy("02_a.mp4 | 4.0-2.0 | 倒置\n")

    def test_stage_order_enforced(self):
        import pipeline
        with tempfile.TemporaryDirectory() as td:
            project = make_project(Path(td))
            self.assertEqual(pipeline.run_stage(project, "RENDER"), 1)

    def test_model_plan_non_dict_clips_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            project = make_project(Path(td))
            for clips in (["bad", "also-bad"], [{"source": "01.mp4"}, "bad"]):
                errors = common.validate_model_plan({"clips": clips}, project, ["x"])
                self.assertTrue(any("must be an object" in e for e in errors), errors)


class TestDualExport(unittest.TestCase):
    def test_subtitle_style_scales_with_canvas(self):
        items = [{"start": 0.0, "end": 2.0, "text": "放南瓜"}]
        style = {"font_size": 76, "outline": 4, "shadow": 2,
                 "margin_l": 60, "margin_r": 60, "margin_v": 240}
        ass_1080 = common.srt_items_to_ass(items, width=1080, height=1920, style_cfg=style)
        ass_4k = common.srt_items_to_ass(items, width=2160, height=3840, style_cfg=style)
        self.assertIn(",76,", ass_1080)
        self.assertIn(",152,", ass_4k)  # font doubles on 4K canvas
        self.assertIn(",120,120,480,", ass_4k)  # margins double too

    def test_scaled_bitrates(self):
        cfg = json.loads((ROOT / "config" / "default.json").read_text(encoding="utf-8"))
        self.assertEqual(common.scaled_bitrates(cfg, 2160, 3840), (45.0, 24.0))
        self.assertEqual(common.scaled_bitrates(cfg, 1080, 1920), (25.0, 12.0))
        maxrate, minrate = common.scaled_bitrates(cfg, 540, 960)
        self.assertLess(maxrate, 25.0)
        self.assertLess(minrate, 12.0)

    def test_default_canvas_is_4k_master(self):
        cfg = json.loads((ROOT / "config" / "default.json").read_text(encoding="utf-8"))
        self.assertEqual((cfg["video"]["width"], cfg["video"]["height"]), (2160, 3840))
        self.assertEqual(cfg["export"]["master"]["width"], 2160)
        self.assertEqual(cfg["export"]["platform"]["width"], 1080)


class TestPipelineFields(unittest.TestCase):
    def test_grade_preset_params(self):
        self.assertEqual(common.grade_preset_params("off"),
                         {"brightness": 0.0, "contrast": 1.0, "saturation": 1.0,
                          "warm": False, "sharpen": 0.0})
        self.assertEqual(common.grade_preset_params(None), common.grade_preset_params("off"))
        self.assertEqual(common.grade_preset_params("food"),
                         {"brightness": 0.01, "contrast": 1.05, "saturation": 1.12,
                          "warm": True, "sharpen": 0.6})
        self.assertEqual(common.grade_preset_params("light"),
                         {"brightness": 0.005, "contrast": 1.02, "saturation": 1.05,
                          "warm": False, "sharpen": 0.4})
        with self.assertRaises(ValueError):
            common.grade_preset_params("vivid")
        # Returned dict is a copy: mutating it must not poison the preset.
        common.grade_preset_params("food")["saturation"] = 9.9
        self.assertEqual(common.grade_preset_params("food")["saturation"], 1.12)

    def test_export_mode_and_canvas(self):
        cfg = json.loads((ROOT / "config" / "default.json").read_text(encoding="utf-8"))
        self.assertEqual(common.export_mode({}), "dual")
        self.assertEqual(common.export_mode(None), "dual")
        self.assertEqual(common.export_mode({"export_mode": "1080"}), "1080")
        with self.assertRaises(ValueError):
            common.export_mode({"export_mode": "720"})
        # No explicit export_mode -> no canvas override (legacy behavior).
        self.assertIsNone(common.export_canvas(cfg, {}))
        self.assertIsNone(common.export_canvas(cfg, None))
        self.assertEqual(common.export_canvas(cfg, {"export_mode": "1080"}), (1080, 1920))
        self.assertEqual(common.export_canvas(cfg, {"export_mode": "4k"}), (2160, 3840))
        self.assertEqual(common.export_canvas(cfg, {"export_mode": "dual"}), (2160, 3840))
        small = {"export": {"master": {"width": 540, "height": 960},
                            "platform": {"width": 270, "height": 480}}}
        self.assertEqual(common.export_canvas(small, {"export_mode": "1080"}), (270, 480))
        with self.assertRaises(ValueError):
            common.export_canvas(cfg, {"export_mode": "bogus"})

    def test_validate_project_settings_new_fields(self):
        with tempfile.TemporaryDirectory() as td:
            project = make_project(Path(td))
            good = {"export_mode": "1080", "grade_preset": "food",
                    "subtitle_enabled": False, "subtitle_size": "large",
                    "title_text": "贝贝南瓜炖牛肉", "platforms": ["抖音", "快手"]}
            (project / "project.json").write_text(
                json.dumps(good, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(common.validate_project_settings(project), [])
            bad_cases = [
                ({"export_mode": "720"}, "export_mode"),
                ({"grade_preset": "vivid"}, "grade_preset"),
                ({"subtitle_enabled": "off"}, "subtitle_enabled"),
                ({"subtitle_size": "huge"}, "subtitle_size"),
                ({"title_text": 42}, "title_text"),
                ({"platforms": "抖音"}, "platforms"),
                ({"platforms": ["抖音", 3]}, "platforms"),
            ]
            for settings, key in bad_cases:
                (project / "project.json").write_text(json.dumps(settings), encoding="utf-8")
                errors = common.validate_project_settings(project)
                self.assertTrue(any(key in e for e in errors), (settings, errors))

    def test_title_ass(self):
        style = {"font_size": 76, "outline": 4, "shadow": 2,
                 "margin_l": 60, "margin_r": 60, "margin_v": 240}
        ass = common.srt_items_to_ass([], width=1080, height=1920, style_cfg=style,
                                      title_text="南瓜{炖}牛肉", title_duration=3.0)
        self.assertIn("Style: Title,", ass)
        self.assertIn(",96,", ass)  # title font at 1080 baseline
        self.assertIn("Dialogue: 1,0:00:00.00,0:00:03.00,Title,", ass)
        self.assertIn(r"南瓜\{炖\}牛肉", ass)  # ASS-escaped
        ass_4k = common.srt_items_to_ass([], width=2160, height=3840, style_cfg=style,
                                         title_text="南瓜牛肉", title_duration=2.5)
        self.assertIn(",192,", ass_4k)  # title font scales with canvas
        # No title -> no Title style/event (legacy output unchanged).
        plain = common.srt_items_to_ass(
            [{"start": 0.0, "end": 1.0, "text": "热锅"}],
            width=1080, height=1920, style_cfg=style)
        self.assertNotIn("Title", plain)

    def test_video_chain_warm_and_sharpen(self):
        chain = stage_render._video_chain(
            "cover", 1080, 1920, 30, 1.0, common.grade_preset_params("food"), 0, 0, 3.0)
        self.assertIn("eq=brightness=0.010:contrast=1.050:saturation=1.120", chain)
        self.assertIn("colorbalance=", chain)
        self.assertIn("unsharp=5:5:0.600:5:5:0.000", chain)
        neutral = stage_render._video_chain(
            "cover", 1080, 1920, 30, 1.0, common.grade_preset_params("off"), 0, 0, 3.0)
        self.assertNotIn("colorbalance", neutral)
        self.assertNotIn("unsharp", neutral)
        self.assertNotIn("eq=", neutral)
        self.assertTrue(stage_render._grade_is_neutral({"brightness": 0.0, "contrast": 1.0}))
        self.assertTrue(stage_render._grade_is_neutral(None))
        self.assertFalse(stage_render._grade_is_neutral({"saturation": 1.1}))
        self.assertFalse(stage_render._grade_is_neutral({"warm": True}))

    def test_generate_plan_export_and_subtitle_settings(self):
        import generate_plan
        with tempfile.TemporaryDirectory() as td:
            project = TestDeterministicPlan()._project_with_inventory(Path(td))
            (project / "copy.txt").write_text("第一步\n", encoding="utf-8")
            (project / "project.json").write_text(json.dumps(
                {"audio_mode": "muted", "target_duration_sec": 8.0,
                 "export_mode": "1080", "subtitle_enabled": False,
                 "frozen_output": {"width": 2160, "height": 3840}}), encoding="utf-8")
            plan = generate_plan.build_plan(project)
            # Explicit export_mode overrides the frozen canvas.
            self.assertEqual((plan["output"]["width"], plan["output"]["height"]), (1080, 1920))
            # Subtitles off: srt still generated (enabled), just not burned.
            self.assertEqual(plan["subtitles"]["enabled"], True)
            self.assertEqual(plan["subtitles"]["burn_in"], False)
            self.assertEqual(plan["color_grade"],
                             {"brightness": 0.0, "contrast": 1.0, "saturation": 1.0})
            # 4k mode + subtitles on.
            (project / "project.json").write_text(json.dumps(
                {"audio_mode": "muted", "target_duration_sec": 8.0,
                 "export_mode": "4k", "subtitle_enabled": True,
                 "frozen_output": {"width": 1080, "height": 1920}}), encoding="utf-8")
            plan = generate_plan.build_plan(project)
            self.assertEqual((plan["output"]["width"], plan["output"]["height"]), (2160, 3840))
            self.assertEqual(plan["subtitles"]["burn_in"], True)
            # No copy: enabled and burn_in both False.
            (project / "copy.txt").unlink()
            plan = generate_plan.build_plan(project)
            self.assertEqual(plan["subtitles"]["enabled"], False)
            self.assertEqual(plan["subtitles"]["burn_in"], False)

    def test_xfade_whitelist_single_source_of_truth(self):
        import fvs_common
        import stage_render
        self.assertEqual(fvs_common._VALID_XFADE_TRANSITIONS, stage_render._XFADE_TRANSITIONS)

    def test_pipeline_forwards_config_path_to_media(self):
        import pipeline
        with tempfile.TemporaryDirectory() as td:
            project = Path(td)
            (project / "work").mkdir()
            (project / "work" / "state.json").write_text(
                json.dumps({"stages": {"ENV": {"status": "PASSED"}}}),
                encoding="utf-8",
            )
            fake_cfg = project / "custom.json"
            fake_cfg.write_text("{}", encoding="utf-8")
            seen = {}
            def fake_run_media(proj, config_path=None):
                seen["project"] = proj
                seen["config_path"] = config_path
                return 0
            orig = pipeline.run_media
            pipeline.run_media = fake_run_media
            try:
                rc = pipeline.run_stage(project, "MEDIA", config_path=fake_cfg)
            finally:
                pipeline.run_media = orig
            self.assertEqual(rc, 0)
            self.assertEqual(seen["config_path"], fake_cfg)

    def test_config_sha256_deterministic(self):
        import fvs_common
        h1 = fvs_common.config_sha256({"b": 2, "a": 1})
        h2 = fvs_common.config_sha256({"a": 1, "b": 2})
        self.assertEqual(h1, h2)
        self.assertEqual(len(h1), 64)


if __name__ == "__main__":
    unittest.main()

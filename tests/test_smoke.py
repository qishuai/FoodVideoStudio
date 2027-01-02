"""Synthetic end-to-end smoke test: generated clips, no family footage.

Covers retain-audio and muted modes, xfade+acrossfade, subtitle burn-in,
visual sign-off gate, fingerprint freshness and atomic delivery.
Skipped when ffmpeg/ffprobe are unavailable.
"""
from __future__ import annotations

import json
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fvs_common as common  # noqa: E402
import pipeline  # noqa: E402


def run(cmd):
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, f"{cmd}\n{res.stderr[-2000:]}"
    return res


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe required")
class TestSmoke(unittest.TestCase):
    def test_retain_then_muted(self):
        ffmpeg = shutil.which("ffmpeg")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            project = tmp / "2026-01-01_smoke_dish"
            (project / "input" / "original").mkdir(parents=True)
            # 3 clips: two with sine audio, one silent (no audio stream)
            for i, freq in enumerate([440, 660, None], start=1):
                out = project / "input" / "original" / f"0{i}_clip.mp4"
                cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                       "-f", "lavfi", "-i", "testsrc2=size=540x960:rate=30:duration=3"]
                if freq:
                    cmd += ["-f", "lavfi", "-i", f"sine=frequency={freq}:duration=3",
                            "-c:a", "aac", "-shortest"]
                cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(out)]
                run(cmd)

            cfg = json.loads((ROOT / "config" / "default.json").read_text(encoding="utf-8"))
            cfg["video"].update({"width": 540, "height": 960, "encoder_priority": ["libx264"]})
            # Small dual-export sizes so smoke stays fast: master 540, platform 270
            cfg["export"] = {
                "master": {"width": 540, "height": 960, "maxrate_mbps": 6, "minrate_mbps": 2},
                "platform": {"width": 270, "height": 480, "maxrate_mbps": 3, "minrate_mbps": 1},
            }
            cfg["quality"].update({"duration_min_sec": 5, "duration_max_sec": 15,
                                   "min_bitrate_mbps": 0.1})
            cfg["subtitle"]["style"]["font_name"] = (
                "Microsoft YaHei" if platform.system() == "Windows" else "DejaVu Sans")
            cfg_path = tmp / "config.json"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

            (project / "project.json").write_text(json.dumps(
                {"dish": "smoke", "audio_mode": "retain", "target_duration_sec": 8.0, "plan_mode": "rule"}), encoding="utf-8")
            (project / "TASK.md").write_text("# smoke\n", encoding="utf-8")
            # Deterministic workflow: fixed copy bound to the middle shot.
            # Opening 3s + middle 2s + closing 3s = 8s, subtitle 3-5s.
            (project / "copy.txt").write_text(
                "02_clip.mp4 | 0.0-2.0 | Step one\n", encoding="utf-8")
            (project / "output").mkdir(exist_ok=True)
            (project / "work").mkdir(exist_ok=True)

            for stage in ["ENV", "MEDIA", "FRAMES", "ANALYSIS", "PLAN", "SUBTITLES", "RENDER"]:
                self.assertEqual(pipeline.run_stage(project, stage, config_path=cfg_path), 0, stage)

            # QC must fail before visual sign-off
            self.assertEqual(pipeline.run_stage(project, "QC", config_path=cfg_path), 1)
            candidate = project / "work" / "rendered_candidate.mp4"
            (project / "work" / "visual_qc_review.json").write_text(json.dumps({
                "status": "PASSED", "candidate_sha256": common.sha256_file(candidate),
                "reviewer": "smoke-test", "checked_at": common.utc_now_iso()}), encoding="utf-8")
            self.assertEqual(pipeline.run_stage(project, "QC", config_path=cfg_path), 0)
            self.assertEqual(pipeline.run_stage(project, "DELIVER", config_path=cfg_path), 0)

            final = project / "output" / "final.mp4"
            final_4k = project / "output" / "final_4k.mp4"
            self.assertTrue(final.exists() and final.stat().st_size > 0)
            self.assertTrue(final_4k.exists() and final_4k.stat().st_size > 0,
                            "dual export must publish master final_4k.mp4")
            probe, err = common.probe_media(final)
            self.assertIsNone(err)
            v = next(s for s in probe["streams"] if s["codec_type"] == "video")
            self.assertEqual((v["width"], v["height"]), (270, 480), "platform export size")
            probe4k, err = common.probe_media(final_4k)
            self.assertIsNone(err)
            v4k = next(s for s in probe4k["streams"] if s["codec_type"] == "video")
            self.assertEqual((v4k["width"], v4k["height"]), (540, 960), "master export size")
            audio = [s for s in probe["streams"] if s["codec_type"] == "audio"]
            self.assertGreaterEqual(len(audio), 1, "retain mode must keep an audio stream")

            # Switch to muted: change project.json, regenerate plan by rules
            (project / "project.json").write_text(json.dumps(
                {"dish": "smoke", "audio_mode": "muted", "target_duration_sec": 8.0, "plan_mode": "rule"}), encoding="utf-8")
            import generate_plan
            generate_plan.generate_plan(project, config_path=cfg_path, force=True)
            self.assertEqual(pipeline.run_stage(project, "RENDER", config_path=cfg_path), 0)
            (project / "work" / "visual_qc_review.json").write_text(json.dumps({
                "status": "PASSED", "candidate_sha256": common.sha256_file(candidate),
                "reviewer": "smoke-test", "checked_at": common.utc_now_iso()}), encoding="utf-8")
            rc = pipeline.run_stage(project, "QC", config_path=cfg_path)
            if rc != 0:
                print((project / "output" / "validation_report.json").read_text())
            self.assertEqual(rc, 0)
            self.assertEqual(pipeline.run_stage(project, "DELIVER", config_path=cfg_path), 0)
            probe, err = common.probe_media(final)
            self.assertIsNone(err)
            audio = [s for s in probe["streams"] if s["codec_type"] == "audio"]
            self.assertEqual(len(audio), 0, "muted mode must have no audio stream")
            probe4k, err = common.probe_media(project / "output" / "final_4k.mp4")
            self.assertIsNone(err)
            audio4k = [s for s in probe4k["streams"] if s["codec_type"] == "audio"]
            self.assertEqual(len(audio4k), 0, "muted master must have no audio stream")

    def test_no_copy_project_delivers(self):
        """字幕可空：copy.txt 没有文案行时 SUBTITLES 写 0 字节空 SRT，
        DELIVER 仍应交付成片（不能把空 SRT 当成缺失产物）。"""
        ffmpeg = shutil.which("ffmpeg")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            project = tmp / "2026-01-01_nocopy_dish"
            (project / "input" / "original").mkdir(parents=True)
            for i in range(1, 4):
                run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                     "-f", "lavfi", "-i", "testsrc2=size=540x960:rate=30:duration=3",
                     "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                     str(project / "input" / "original" / f"0{i}_clip.mp4")])
            cfg = json.loads((ROOT / "config" / "default.json").read_text(encoding="utf-8"))
            cfg["video"].update({"width": 540, "height": 960, "encoder_priority": ["libx264"]})
            cfg["export"] = {
                "master": {"width": 540, "height": 960, "maxrate_mbps": 6, "minrate_mbps": 2},
                "platform": {"width": 270, "height": 480, "maxrate_mbps": 3, "minrate_mbps": 1},
            }
            cfg["quality"].update({"duration_min_sec": 5, "duration_max_sec": 15,
                                   "min_bitrate_mbps": 0.1})
            cfg_path = tmp / "config.json"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            (project / "project.json").write_text(json.dumps({
                "dish": "nocopy", "audio_mode": "muted", "target_duration_sec": 8.0,
                "plan_mode": "rule", "export_mode": "1080"}), encoding="utf-8")
            (project / "copy.txt").write_text("# 无文案\n", encoding="utf-8")
            (project / "TASK.md").write_text("# nocopy\n", encoding="utf-8")
            (project / "output").mkdir(); (project / "work").mkdir()
            for stage in ["ENV", "MEDIA", "FRAMES", "ANALYSIS", "PLAN",
                          "SUBTITLES", "RENDER"]:
                self.assertEqual(pipeline.run_stage(project, stage, config_path=cfg_path), 0, stage)
            candidate = project / "work" / "rendered_candidate.mp4"
            (project / "work" / "visual_qc_review.json").write_text(json.dumps({
                "status": "PASSED", "candidate_sha256": common.sha256_file(candidate),
                "reviewer": "smoke-test", "checked_at": common.utc_now_iso()}), encoding="utf-8")
            self.assertEqual(pipeline.run_stage(project, "QC", config_path=cfg_path), 0)
            self.assertEqual(pipeline.run_stage(project, "DELIVER", config_path=cfg_path), 0)
            final = project / "output" / "final.mp4"
            self.assertTrue(final.is_file() and final.stat().st_size > 0)
            srt = project / "output" / "subtitles.srt"
            self.assertTrue(srt.is_file(), "empty SRT is still a deliverable")
            self.assertEqual(srt.stat().st_size, 0)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe required")
class TestHdrColor(unittest.TestCase):
    def test_hdr_segment_becomes_bt709(self):
        ffmpeg = shutil.which("ffmpeg")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            hdr_src = tmp / "hdr.mp4"
            run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                 "-f", "lavfi", "-i", "testsrc2=size=540x960:rate=30:duration=2",
                 "-vf", "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv,"
                        "zscale=t=smpte2084:p=bt2020:m=bt2020nc:r=tv,format=yuv420p10le",
                 "-c:v", "libx265", "-preset", "ultrafast",
                 "-color_primaries", "bt2020", "-color_trc", "smpte2084",
                 "-colorspace", "bt2020nc", str(hdr_src)])
            probe, err = common.probe_media(hdr_src)
            self.assertIsNone(err)
            v_stream = next(s for s in probe["streams"] if s["codec_type"] == "video")
            self.assertTrue(__import__("stage_render")._is_hdr(v_stream), v_stream)
            out = tmp / "seg.mp4"
            import stage_render
            ok, _, err = stage_render._render_segment(
                ffmpeg=ffmpeg, src=hdr_src, out_path=out, start=0, end=2, speed=1.0,
                fit="cover", width=540, height=960, fps=30, color_grade={},
                fade_in=0, fade_out=0, encoder="libx264", preset="ultrafast",
                crf=23, hw_quality=23, pix_fmt="yuv420p", muted=True, has_audio=False,
                audio_bitrate="192k", log_file=tmp / "render.log",
                stream=v_stream, rotation=0, loudnorm_cfg={})
            self.assertTrue(ok, err)
            probe, err = common.probe_media(out)
            self.assertIsNone(err)
            v_out = next(s for s in probe["streams"] if s["codec_type"] == "video")
            self.assertEqual(v_out.get("color_space"), "bt709")
            self.assertEqual(v_out.get("color_primaries"), "bt709")
            self.assertEqual(v_out.get("pix_fmt"), "yuv420p")

    def test_hdr_no_double_matrix_shift(self):
        """HDR -> BT.709 color_prefix must NOT be re-interpreted as bt2020 in
        _build_fit_filter (TD-01), for both cover and blur-pad paths."""
        import stage_render

        hdr_stream = {"color_space": "bt2020nc", "color_range": "pc"}
        f_cover = stage_render._build_fit_filter(540, 960, "cover", hdr_stream, already_bt709=True)
        f_blur = stage_render._build_fit_filter(540, 960, "blur-pad", hdr_stream, already_bt709=True)
        self.assertIn("in_color_matrix=bt709:in_range=tv", f_cover)
        self.assertNotIn("in_color_matrix=bt2020", f_cover)
        self.assertIn("in_color_matrix=bt709:in_range=tv", f_blur)
        self.assertNotIn("in_color_matrix=bt2020", f_blur)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe required")
class TestDeliverExport1080(unittest.TestCase):
    def test_1080_mode_publishes_only_final_mp4(self):
        """export_mode=1080 with a bigger-than-platform candidate: downscale
        to platform size, publish only final.mp4, remove stale final_4k."""
        import hashlib

        import stage_deliver

        ffmpeg = shutil.which("ffmpeg")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            project = tmp / "2026-01-01_export1080_dish"
            (project / "input" / "original").mkdir(parents=True)
            (project / "work").mkdir()
            (project / "output").mkdir()
            (project / "logs").mkdir()
            (project / "input" / "original" / "01_clip.mp4").write_bytes(b"fake-source")
            (project / "copy.txt").write_text("Step one\n", encoding="utf-8")
            (project / "project.json").write_text(json.dumps(
                {"dish": "smoke", "audio_mode": "muted", "plan_mode": "rule",
                 "export_mode": "1080"}), encoding="utf-8")

            cfg = json.loads((ROOT / "config" / "default.json").read_text(encoding="utf-8"))
            cfg["export"] = {
                "master": {"width": 540, "height": 960, "maxrate_mbps": 6, "minrate_mbps": 2},
                "platform": {"width": 270, "height": 480, "maxrate_mbps": 3, "minrate_mbps": 1},
            }
            cfg_path = tmp / "config.json"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

            # Candidate at master size (540x960) > platform (270x480).
            candidate = project / "work" / "rendered_candidate.mp4"
            run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                 "-f", "lavfi", "-i", "testsrc2=size=540x960:rate=30:duration=2",
                 "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                 "-color_primaries", "bt709", "-color_trc", "bt709",
                 "-colorspace", "bt709", "-color_range", "tv", str(candidate)])
            (project / "output" / "edit_plan.json").write_text("{}", encoding="utf-8")
            (project / "output" / "subtitles.srt").write_text(
                "1\n00:00:00,000 --> 00:00:01,000\nStep one\n", encoding="utf-8")
            # Stale master from an older dual delivery must be removed.
            (project / "output" / "final_4k.mp4").write_bytes(b"stale-master")
            val = {
                "overall_status": "PASSED",
                "candidate_sha256": common.sha256_file(candidate),
                "edit_plan_sha256": common.sha256_file(project / "output" / "edit_plan.json"),
                "subtitles_sha256": common.sha256_file(project / "output" / "subtitles.srt"),
                "input_fingerprint": common.input_fingerprint(project),
                "config_sha256": hashlib.sha256(json.dumps(
                    cfg, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest(),
                "project_json_sha256": common.sha256_file(project / "project.json"),
                "copy_sha256": common.sha256_file(project / "copy.txt"),
                "duration_sec": 2.0,
                "audio_stream_count": 0,
                "checks": [],
            }
            (project / "output" / "validation_report.json").write_text(
                json.dumps(val), encoding="utf-8")

            self.assertEqual(stage_deliver.run_deliver(project, config_path=cfg_path), 0)
            final = project / "output" / "final.mp4"
            self.assertTrue(final.exists() and final.stat().st_size > 0)
            self.assertFalse((project / "output" / "final_4k.mp4").exists(),
                             "1080 mode must not leave a final_4k.mp4 behind")
            probe, err = common.probe_media(final)
            self.assertIsNone(err)
            v = next(s for s in probe["streams"] if s["codec_type"] == "video")
            self.assertEqual((v["width"], v["height"]), (270, 480),
                             "candidate bigger than platform must be downscaled")
            report = (project / "output" / "report.txt").read_text(encoding="utf-8")
            self.assertIn("导出模式：1080", report)


if __name__ == "__main__":
    unittest.main()

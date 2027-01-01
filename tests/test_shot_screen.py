"""Tests for scripts/shot_screen.py (stdlib only)."""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import shot_screen  # noqa: E402
from shot_screen import (  # noqa: E402
    ScreenInterval,
    adaptive_timestamps,
    candidate_timestamps_for_profile,
    _exposure_intervals,
    _merge_sorted,
    _parse_blackdetect,
    _parse_freezedetect,
    _parse_scdet,
    _parse_signalstats,
)


class TestParsers(unittest.TestCase):
    def test_parse_blackdetect(self):
        stderr = (
            "[blackdetect @ 0x..] black_start:0.5 black_end:1.2\n"
            "[blackdetect @ 0x..] black_start:3.0 black_end:3.4\n"
        )
        ivs = _parse_blackdetect(stderr)
        self.assertEqual(len(ivs), 2)
        self.assertAlmostEqual(ivs[0].start, 0.5)
        self.assertAlmostEqual(ivs[0].end, 1.2)

    def test_parse_freezedetect_pairs(self):
        stderr = (
            "[freezedetect @ 0x..] lavfi.freezedetect.freeze_start: 2.0\n"
            "[freezedetect @ 0x..] lavfi.freezedetect.freeze_end: 5.5\n"
        )
        ivs = _parse_freezedetect(stderr)
        self.assertEqual(len(ivs), 1)
        self.assertAlmostEqual(ivs[0].start, 2.0)
        self.assertAlmostEqual(ivs[0].end, 5.5)
        self.assertEqual(ivs[0].kind, "freeze")

    def test_parse_freezedetect_closes_open_freeze_at_eof(self):
        # freezedetect never emits freeze_end when the freeze runs to EOF
        stderr = "[freezedetect @ 0x..] lavfi.freezedetect.freeze_start: 3.0\n"
        ivs = _parse_freezedetect(stderr, duration=7.0)
        self.assertEqual(len(ivs), 1)
        self.assertAlmostEqual(ivs[0].start, 3.0)
        self.assertAlmostEqual(ivs[0].end, 7.0)

    def test_parse_scdet_real_ffmpeg_format(self):
        # real vf_scdet log line (ffmpeg 7/8/9): "lavfi.scd.score: X, lavfi.scd.time: T"
        stderr = (
            "[Parsed_scdet_3 @ 0x..] lavfi.scd.score: 15.625, lavfi.scd.time: 2\n"
            "[Parsed_scdet_3 @ 0x..] lavfi.scd.score: 66.016, lavfi.scd.time: 3.5\n"
        )
        ts = _parse_scdet(stderr)
        self.assertEqual(ts, [2.0, 3.5])

    def test_parse_signalstats_metadata(self):
        # real metadata=print output: one key per line, frame header line
        stdout = (
            "[Parsed_metadata_1 @ 0x..] frame:10    pts:1000    pts_time:1.0\n"
            "[Parsed_metadata_1 @ 0x..] lavfi.signalstats.YAVG=128.0\n"
            "[Parsed_metadata_1 @ 0x..] frame:20    pts:2000    pts_time:2.0\n"
            "[Parsed_metadata_1 @ 0x..] lavfi.signalstats.YAVG=250.0\n"
        )
        samples = _parse_signalstats(stdout)
        self.assertEqual(len(samples), 2)
        self.assertAlmostEqual(samples[0]["yavg"], 128.0)
        self.assertAlmostEqual(samples[1]["yavg"], 250.0)


class TestExposure(unittest.TestCase):
    def test_overexposed_interval(self):
        samples = [
            {"t": 0.0, "yavg": 120.0, "ymin": 50, "ymax": 200},
            {"t": 1.0, "yavg": 245.0, "ymin": 200, "ymax": 255},
            {"t": 2.0, "yavg": 246.0, "ymin": 210, "ymax": 255},
            {"t": 3.0, "yavg": 130.0, "ymin": 50, "ymax": 200},
        ]
        over, under = _exposure_intervals(samples, over_yavg=235, under_yavg=18, min_dur=0.4)
        self.assertEqual(len(over), 1)
        self.assertAlmostEqual(over[0].start, 1.0)
        self.assertAlmostEqual(over[0].end, 3.0)
        self.assertEqual(under, [])

    def test_short_exposure_not_flagged(self):
        samples = [
            {"t": 0.0, "yavg": 245.0, "ymin": 200, "ymax": 255},
            {"t": 0.2, "yavg": 130.0, "ymin": 50, "ymax": 200},
        ]
        over, _ = _exposure_intervals(samples, over_yavg=235, min_dur=0.4)
        self.assertEqual(over, [])


class TestAdaptiveTimestamps(unittest.TestCase):
    def test_basic_grid(self):
        ts = adaptive_timestamps(10.0, [], [], base_interval=1.0, min_frames=2, max_frames=24)
        self.assertGreaterEqual(len(ts), 5)
        # endpoints included
        self.assertEqual(ts[0], 0.0)

    def test_scene_change_adds_neighbours(self):
        ts = adaptive_timestamps(
            10.0, [5.0], [], base_interval=2.0, min_frames=2, max_frames=24
        )
        near = [t for t in ts if abs(t - 5.0) < 1.0]
        self.assertGreaterEqual(len(near), 1)

    def test_black_intervals_skip_candidates(self):
        black = [ScreenInterval(4.0, 6.0, "black")]
        ts = adaptive_timestamps(10.0, [], black, base_interval=1.0, min_frames=2, max_frames=24)
        for t in ts:
            self.assertFalse(4.0 <= t <= 6.0, f"candidate {t} inside black interval")

    def test_black_at_start_does_not_keep_black_endpoint(self):
        black = [ScreenInterval(0.0, 1.0, "black")]
        ts = adaptive_timestamps(10.0, [], black, base_interval=1.0, min_frames=2, max_frames=12)
        for t in ts:
            self.assertFalse(0.0 <= t <= 1.0, f"candidate {t} inside black interval")
        self.assertTrue(any(abs(t - 1.1) < 1e-6 for t in ts))

    def test_freeze_sparsify_one_point_per_interval(self):
        freeze = [ScreenInterval(2.0, 10.0, "freeze")]
        ts = adaptive_timestamps(
            12.0, [], freeze, base_interval=1.0, min_frames=2, max_frames=24,
            static_sparsify=2.5,
        )
        inside = [t for t in ts if 2.0 <= t <= 10.0]
        self.assertGreaterEqual(len(inside), 2)   # static shot stays covered
        self.assertLessEqual(len(inside), 4)      # but thinned out
        for a, b in zip(inside, inside[1:]):
            self.assertGreaterEqual(b - a, 2.5 - 1e-6)

    def test_cap_keeps_endpoint_and_scene_changes(self):
        sc = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0]
        ts = adaptive_timestamps(60.0, sc, [], base_interval=0.5, min_frames=2, max_frames=12)
        self.assertLessEqual(len(ts), 12)
        self.assertAlmostEqual(ts[-1], 59.9, delta=0.2)  # closing frame survives the cap
        for cut in sc:
            self.assertTrue(any(abs(t - cut) <= 0.7 for t in ts),
                            f"no candidate near scene change {cut}: {ts}")

    def test_max_frames_cap(self):
        ts = adaptive_timestamps(60.0, [10.0, 20.0, 30.0, 40.0, 50.0], [],
                                 base_interval=1.0, min_frames=2, max_frames=10)
        self.assertLessEqual(len(ts), 10)

    def test_merge_sorted(self):
        self.assertEqual(_merge_sorted([1.0, 1.05, 1.3, 5.0]), [1.0, 1.3, 5.0])

    def test_short_video(self):
        ts = adaptive_timestamps(0.15, [], [], base_interval=1.0, min_frames=2, max_frames=12)
        self.assertEqual(ts, [0.0])


class TestFilterChain(unittest.TestCase):
    def test_hdr_scale_runs_before_tonemap(self):
        chain = shot_screen.build_filter_chain(True, {})
        parts = chain.split(",")
        self.assertLess(parts.index("scale=320:-2"),
                        parts.index("zscale=t=linear:npl=100"))
        for key in ("blackdetect", "freezedetect", "signalstats", "scdet"):
            self.assertIn(key, chain)

    def test_sdr_chain_has_no_tonemap(self):
        chain = shot_screen.build_filter_chain(False, {})
        self.assertNotIn("zscale", chain)
        self.assertTrue(chain.startswith("scale="))


class TestCandidateTimestampsForProfile(unittest.TestCase):
    def test_uses_profile_fields(self):
        from shot_screen import ScreenProfile
        prof = ScreenProfile(
            filename="01.mp4",
            duration_sec=10.0,
            scene_changes=[5.0],
            black=[{"start": 4.0, "end": 4.5, "kind": "black", "detail": ""}],
        )
        cfg = {"frames": {"interval_sec": 1.0, "min_frames_per_clip": 2,
                           "max_frames_per_clip": 12}}
        ts = candidate_timestamps_for_profile(prof, cfg)
        self.assertIsInstance(ts, list)
        self.assertGreater(len(ts), 0)


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg required")
class TestScreenClipRealFfmpeg(unittest.TestCase):
    """screen_clip against REAL ffmpeg output (no hand-written log fixtures)."""

    def test_scene_changes_and_freeze_detected(self):
        ffmpeg = shutil.which("ffmpeg")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            # 6s: testsrc2 (moving) 2s + solid gray 4s (freeze to EOF)
            src = tmp / "mix.mp4"
            r = subprocess.run([
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc2=s=320x568:d=2:r=30",
                "-f", "lavfi", "-i", "color=c=gray:s=320x568:d=4:r=30",
                "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
                "-map", "[v]", "-c:v", "libx264", "-preset", "ultrafast",
                "-pix_fmt", "yuv420p", str(src)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr[-500:])
            prof = shot_screen.screen_clip(ffmpeg, src, 6.0, False, {}, None)
            self.assertEqual(prof.stats.get("screening_ok"), 1.0)
            # the hard cut at 2.0s must be detected by scdet
            self.assertTrue(any(abs(t - 2.0) <= 0.1 for t in prof.scene_changes),
                            f"scene_changes={prof.scene_changes}")
            # the 4s static tail must be detected as a freeze running to EOF
            self.assertEqual(len(prof.freeze), 1, prof.freeze)
            self.assertAlmostEqual(prof.freeze[0]["start"], 2.0, delta=0.15)
            self.assertAlmostEqual(prof.freeze[0]["end"], 6.0, delta=0.15)
            # YAVG samples: one per frame on the 0-255 scale
            self.assertEqual(int(prof.stats["samples"]), 180)
            self.assertTrue(all(0 <= s["yavg"] <= 255 for s in prof.yavg_samples))

    def test_hdr_source_screened_with_scale_before_tonemap(self):
        ffmpeg = shutil.which("ffmpeg")
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "hdr.mp4"
            r = subprocess.run([
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc2=s=360x640:d=1:r=30",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le",
                "-x264-params", "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc",
                "-color_trc", "smpte2084", "-color_primaries", "bt2020",
                "-colorspace", "bt2020nc", str(src)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr[-500:])
            prof = shot_screen.screen_clip(ffmpeg, src, 1.0, True, {}, None)
            self.assertEqual(prof.stats.get("screening_ok"), 1.0)
            self.assertEqual(int(prof.stats["samples"]), 30)


if __name__ == "__main__":
    unittest.main()

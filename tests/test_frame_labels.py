"""Regression test for exact frame extraction (P0-1).

Every extracted frame's label (time_sec / filename / contact sheet) must equal
the real time of the frame in the source video. Uses a 10s video made of ten
1-second solid-colour segments, so the actual frame content tells us its time.
Skipped when ffmpeg/ffprobe are unavailable.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import stage_frames  # noqa: E402
import stage_media  # noqa: E402

COLORS = ["red", "green", "blue", "yellow", "magenta", "cyan", "white",
          "0xFF8000", "0x8000FF", "0x808080"]
RGB = {
    "red": (254, 0, 0), "green": (0, 128, 0), "blue": (0, 0, 254),
    "yellow": (254, 255, 0), "magenta": (254, 0, 254), "cyan": (0, 255, 255),
    "white": (255, 255, 255), "0xFF8000": (255, 128, 0),
    "0x8000FF": (128, 0, 255), "0x808080": (128, 128, 128),
}


def _make_color_video(ffmpeg: str, out: Path) -> None:
    inputs = []
    for c in COLORS:
        inputs += ["-f", "lavfi", "-i", f"color=c={c}:s=360x640:d=1:r=30"]
    fc = "".join(f"[{i}:v]" for i in range(len(COLORS))) + f"concat=n={len(COLORS)}:v=1:a=0[v]"
    r = subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", *inputs,
                        "-filter_complex", fc, "-map", "[v]", "-c:v", "libx264",
                        "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(out)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-500:]


def _frame_rgb(ffmpeg: str, path: Path) -> tuple[int, int, int]:
    r = subprocess.run([ffmpeg, "-v", "error", "-i", str(path), "-vf", "scale=1:1",
                        "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                       capture_output=True)
    b = r.stdout
    assert len(b) >= 3, f"cannot decode {path}"
    return b[0], b[1], b[2]


def _segment_of(rgb: tuple[int, int, int]) -> int:
    best_i, best_d = -1, 1e9
    for i, c in enumerate(COLORS):
        ref = RGB[c]
        d = sum((a - b) ** 2 for a, b in zip(ref, rgb))
        if d < best_d:
            best_i, best_d = i, d
    assert best_d < 6000, f"unexpected colour {rgb}"
    return best_i


class TestFrameTargets(unittest.TestCase):
    def test_targets_use_exact_frame_time(self):
        targets = stage_frames._frame_targets([0.0, 0.5, 1.5, 9.9], 30.0)
        self.assertEqual(targets, [(0, 0.0), (15, 0.5), (45, 1.5), (297, 9.9)])

    def test_duplicate_frame_index_collapsed(self):
        targets = stage_frames._frame_targets([0.0, 0.001, 0.01], 30.0)
        self.assertEqual(len(targets), 1)


class TestBatchFilter(unittest.TestCase):
    def test_select_runs_before_tonemap_and_scale(self):
        chain = stage_frames._batch_filter("eq(n\\,15)", True, 360)
        self.assertTrue(chain.startswith("select=eq(n\\,15),"))
        self.assertLess(chain.index("select="), chain.index("zscale=t=linear"))
        self.assertTrue(chain.endswith("scale=360:-2"))

    def test_sdr_has_no_tonemap(self):
        self.assertNotIn("zscale", stage_frames._batch_filter("eq(n\\,1)", False, 360))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                     "ffmpeg/ffprobe required")
class TestFramesLabelsMatchContent(unittest.TestCase):
    def test_manifest_labels_match_real_frames(self):
        ffmpeg = shutil.which("ffmpeg")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            proj = tmp / "2026-01-01_color_dish"
            src_dir = proj / "input" / "original"
            src_dir.mkdir(parents=True)
            (proj / "work").mkdir(parents=True)
            (proj / "output").mkdir(parents=True)
            (proj / "project.json").write_text(json.dumps({
                "dish": "测试菜", "date": "2026-01-01", "pinyin": "test",
                "plan_mode": "model", "audio_mode": "muted", "export_mode": "1080",
                "grade_preset": "food", "subtitle_enabled": False,
                "subtitle_size": "medium", "target_duration_sec": 30,
                "title_text": "", "allow_skip_sources": False, "platforms": ["xhs"],
            }, ensure_ascii=False), encoding="utf-8")
            (proj / "copy.txt").write_text("# 无文案\n", encoding="utf-8")
            _make_color_video(ffmpeg, src_dir / "01_colors.mp4")

            self.assertEqual(stage_media.run_media(proj), 0)
            self.assertEqual(stage_frames.run_frames(proj), 0)

            manifest = json.loads(
                (proj / "work" / "frames_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["errors"], [])
            clip = manifest["clips"][0]
            self.assertEqual(clip["source"], "01_colors.mp4")
            self.assertEqual(clip["index"], 1)
            frames = clip["frames"]
            self.assertGreaterEqual(len(frames), 10)
            for f in frames:
                t = float(f["time_sec"])
                seg = _segment_of(_frame_rgb(ffmpeg, Path(f["path"])))
                self.assertEqual(int(t // 1), seg,
                                 f"label t={t:.2f}s but frame shows segment {seg}")
                # filename carries the same time as the manifest label
                self.assertIn(f"{t:06.2f}s", Path(f["path"]).name)
            # labels come from the adaptive list: starts at 0, ends near the clip end
            self.assertAlmostEqual(frames[0]["time_sec"], 0.0, delta=1e-6)
            self.assertAlmostEqual(frames[-1]["time_sec"], 9.9, delta=0.1)
            # screening profile was recorded and the scene cuts were parsed
            self.assertEqual(len(manifest["shot_screen"]), 1)
            sc = manifest["shot_screen"][0]["scene_changes"]
            self.assertGreaterEqual(len(sc), 5)


if __name__ == "__main__":
    unittest.main()

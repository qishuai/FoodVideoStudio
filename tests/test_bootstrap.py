#!/usr/bin/env python3
"""Unit tests for scripts/bootstrap_env.py (no network access)."""
from __future__ import annotations

import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import bootstrap_env  # noqa: E402


class TestBootstrapEnv(unittest.TestCase):
    def test_check_media_env_ready(self) -> None:
        status = bootstrap_env.check_media_env(
            find_tool_fn=lambda name: f"C:/ffmpeg/bin/{name}.exe",
            list_filters_fn=lambda _p: {"zscale", "tonemap", "loudnorm", "ass", "scale"},
        )
        self.assertTrue(status["ready"])
        self.assertEqual(status["missing_tools"], [])
        self.assertEqual(status["missing_filters"], [])

    def test_check_media_env_missing_tools(self) -> None:
        status = bootstrap_env.check_media_env(
            find_tool_fn=lambda _name: None,
            list_filters_fn=lambda _p: set(),
        )
        self.assertFalse(status["ready"])
        self.assertEqual(status["missing_tools"], ["ffmpeg", "ffprobe"])

    def test_check_media_env_missing_filters(self) -> None:
        status = bootstrap_env.check_media_env(
            find_tool_fn=lambda name: f"C:/ffmpeg/bin/{name}.exe",
            list_filters_fn=lambda _p: {"scale", "loudnorm"},
        )
        self.assertFalse(status["ready"])
        self.assertEqual(status["missing_tools"], [])
        self.assertEqual(status["missing_filters"], ["zscale", "tonemap", "ass"])

    def test_extract_ffmpeg_bin_from_zip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            zip_path = tmp_path / "ffmpeg.zip"
            out_dir = tmp_path / "out_bin"
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("ffmpeg-master/bin/ffmpeg.exe", b"FFMPEG")
                zf.writestr("ffmpeg-master/bin/ffprobe.exe", b"FFPROBE")
                zf.writestr("ffmpeg-master/bin/avutil-59.dll", b"DLL")
                zf.writestr("ffmpeg-master/README.txt", b"IGNORE")
            ok = bootstrap_env.extract_ffmpeg_bin_from_zip(zip_path, out_dir)
            self.assertTrue(ok)
            self.assertEqual((out_dir / "ffmpeg.exe").read_bytes(), b"FFMPEG")
            self.assertEqual((out_dir / "ffprobe.exe").read_bytes(), b"FFPROBE")
            self.assertEqual((out_dir / "avutil-59.dll").read_bytes(), b"DLL")
            self.assertFalse((out_dir / "README.txt").exists())


if __name__ == "__main__":
    unittest.main()

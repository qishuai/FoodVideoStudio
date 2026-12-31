"""V2 data-safety tests: material isolation, filename normalisation,
config fingerprint, delivery validation and stale-delivery invalidation.

Covers the V2 requirements:
- two projects importing the same material (cross-project duplicate warning)
- material isolation between projects (no silent cross-project reference)
- duplicated numbering filenames / full-width filenames
- fingerprint changes after editing plan / grade / export_mode / audio / material
- old delivery invalidated after export_mode change
- dual mode missing one output fails; missing output file fails; corrupt file fails
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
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
import fvs_safety as safety  # noqa: E402
import generate_plan  # noqa: E402
import pipeline  # noqa: E402
import stage_deliver  # noqa: E402

FFMPEG = shutil.which("ffmpeg") or common.find_tool("ffmpeg")
FFPROBE = shutil.which("ffprobe") or common.find_tool("ffprobe")


def load_desktop():
    spec = importlib.util.spec_from_file_location("fvs_desktop_v2", ROOT / "桌面端.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


desktop = load_desktop()


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def make_project(root: Path, folder: str, files: dict[str, bytes],
                 settings: dict | None = None, copy_text: str = "第一步\n") -> Path:
    project = root / "projects" / folder
    original = project / "input" / "original"
    original.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (original / name).write_bytes(content)
    (project / "work").mkdir(parents=True, exist_ok=True)
    (project / "output").mkdir(exist_ok=True)
    (project / "logs").mkdir(exist_ok=True)
    data = {
        "dish": "测试菜", "date": "2026-12-30", "audio_mode": "muted",
        "plan_mode": "rule", "export_mode": "dual", "grade_preset": "off",
        "target_duration_sec": 6, "subtitle_enabled": True,
        "subtitle_size": "medium", "title_text": "", "platforms": ["抖音"],
    }
    data.update(settings or {})
    (project / "project.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    (project / "copy.txt").write_text(copy_text, encoding="utf-8")
    return project


def write_small_config(tmp: Path) -> tuple[Path, dict]:
    cfg = json.loads((ROOT / "config" / "default.json").read_text(encoding="utf-8"))
    cfg["export"] = {
        "master": {"width": 360, "height": 640, "maxrate_mbps": 6, "minrate_mbps": 2},
        "platform": {"width": 180, "height": 320, "maxrate_mbps": 3, "minrate_mbps": 1},
    }
    cfg["video"]["width"] = 360
    cfg["video"]["height"] = 640
    cfg["quality"].update({"duration_min_sec": 1, "duration_max_sec": 20,
                           "min_bitrate_mbps": 0.1})
    cfg["video"]["encoder_priority"] = ["libx264"]
    if platform.system() != "Windows":
        cfg["subtitle"]["style"]["font_name"] = "DejaVu Sans"
    cfg_path = tmp / "config.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    return cfg_path, cfg


def _run(cmd: list[str]) -> None:
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"{cmd}\n{res.stderr[-800:]}")


def make_video(path: Path, width: int, height: int, seconds: float = 1.0,
               audio: bool = False) -> None:
    if not FFMPEG:
        raise RuntimeError("ffmpeg required")
    cmd = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
           "-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate=30:duration={seconds}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
                "-c:a", "aac", "-shortest"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-color_primaries", "bt709", "-color_trc", "bt709",
            "-colorspace", "bt709", "-color_range", "tv", str(path)]
    _run(cmd)


def make_delivery_project(root: Path, mode: str = "dual", *,
                          audio_mode: str = "muted",
                          platform_video: tuple[int, int] | None = None,
                          master_video: tuple[int, int] | None = None,
                          platform_audio: bool | None = None,
                          master_audio: bool | None = None) -> Path:
    project = make_project(
        root, "2026-12-30_test_dish",
        {"01_open.mp4": b"clip-1", "02_step.mp4": b"clip-2", "03_close.mp4": b"clip-3"},
        settings={"export_mode": mode, "audio_mode": audio_mode})
    (project / "output" / "edit_plan.json").write_text(json.dumps({
        "version": "1.0",
        "output": {"width": 360, "height": 640, "fps": 30,
                   "muted": audio_mode == "muted"},
        "color_grade": {"brightness": 0.0, "contrast": 1.0, "saturation": 1.0},
        "subtitles": {"enabled": True, "burn_in": True},
        "clips": [
            {"source": "01_open.mp4", "start": 0.0, "end": 1.0},
            {"source": "02_step.mp4", "start": 0.0, "end": 1.0,
             "subtitle_text": "第一步"},
            {"source": "03_close.mp4", "start": 0.0, "end": 1.0},
        ],
    }, ensure_ascii=False), encoding="utf-8")
    (project / "output" / "subtitles.srt").write_text(
        "1\n00:00:01,000 --> 00:00:02,000\n第一步\n", encoding="utf-8")

    has_audio = audio_mode == "retain"
    mw, mh = master_video or (360, 640)
    pw, ph = platform_video or (180, 320)
    ma = has_audio if master_audio is None else master_audio
    pa = has_audio if platform_audio is None else platform_audio
    output = project / "output"
    if mode in ("dual", "4k"):
        make_video(output / "final_4k.mp4", mw, mh, audio=ma)
    if mode in ("dual", "1080"):
        make_video(output / "final.mp4", pw, ph, audio=pa)
    _, cfg = write_small_config(root)
    fp = safety.compute_config_fingerprint(project, cfg=cfg)
    safety.record_delivery_manifest(project, cfg, fingerprint=fp, mode=mode)
    return project


def write_state(project: Path, deliver_status: str = "PASSED",
                deliver_note: str = "all required deliverables published") -> Path:
    stages = {s: {"status": "PASSED"} for s in common.STAGES}
    stages["DELIVER"] = {"status": deliver_status, "note": deliver_note}
    state_path = project / "work" / "state.json"
    state_path.write_text(json.dumps({"project": project.name, "stages": stages},
                                     ensure_ascii=False), encoding="utf-8")
    return state_path


def reasons_text(validation: dict) -> str:
    return "\n".join(validation.get("reasons") or [])


def snapshot_tree(root: Path) -> dict[str, tuple[int, int, bytes]]:
    """(size, mtime_ns, sha256) for every file under root (read-only probe)."""
    snap: dict[str, tuple[int, int, bytes]] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        st = path.stat()
        snap[str(path.relative_to(root))] = (
            st.st_size, st.st_mtime_ns, (common.sha256_file(path) or "").encode())
    return snap


def make_deliverable_project(root: Path, *, mode: str = "dual",
                             candidate_size: tuple[int, int] = (360, 640),
                             audio_mode: str = "muted",
                             candidate_audio: bool | None = None,
                             folder: str = "2026-12-30_deliver",
                             settings_extra: dict | None = None
                             ) -> tuple[Path, Path, dict]:
    """Project at DELIVER preconditions with a REAL rendered candidate video
    and matching validation_report/render_meta (ready for run_deliver)."""
    settings = {"export_mode": mode, "audio_mode": audio_mode,
                "target_duration_sec": 6}
    if settings_extra:
        settings.update(settings_extra)
    project = make_project(
        root, folder,
        {"01_open.mp4": b"open-bytes", "02_step.mp4": b"step-bytes",
         "03_close.mp4": b"close-bytes"},
        settings=settings)
    plan = {
        "version": "1.0",
        "output": {"width": candidate_size[0], "height": candidate_size[1],
                   "fps": 30, "muted": audio_mode == "muted"},
        "color_grade": {"brightness": 0.0, "contrast": 1.0, "saturation": 1.0},
        "subtitles": {"enabled": True, "burn_in": True},
        "clips": [
            {"source": "01_open.mp4", "start": 0.0, "end": 1.0},
            {"source": "02_step.mp4", "start": 0.0, "end": 1.0,
             "subtitle_text": "第一步"},
            {"source": "03_close.mp4", "start": 0.0, "end": 1.0},
        ],
    }
    plan_path = project / "output" / "edit_plan.json"
    plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    srt_path = project / "output" / "subtitles.srt"
    srt_path.write_text("1\n00:00:01,000 --> 00:00:02,000\n第一步\n", encoding="utf-8")
    (project / "work").mkdir(exist_ok=True)
    candidate = project / "work" / "rendered_candidate.mp4"
    use_audio = (audio_mode == "retain") if candidate_audio is None else candidate_audio
    make_video(candidate, candidate_size[0], candidate_size[1],
               seconds=1.5, audio=use_audio)
    cfg_path, cfg = write_small_config(root)
    fp = safety.compute_config_fingerprint(project, cfg=cfg)
    cand_sha = common.sha256_file(candidate)
    meta = {
        "rendered_at": common.utc_now_iso(),
        "candidate": str(candidate), "candidate_sha256": cand_sha,
        "edit_plan_sha256": common.sha256_file(plan_path),
        "subtitles_sha256": common.sha256_file(srt_path),
        "input_fingerprint": common.input_fingerprint(project),
        "config_sha256": common.config_sha256(cfg),
        "project_json_sha256": common.sha256_file(project / "project.json"),
        "copy_sha256": common.copy_file_sha256(project),
        "config_fingerprint": fp["fingerprint"],
        "config_fingerprint_components": fp["components"],
        "width": candidate_size[0], "height": candidate_size[1], "fps": 30,
        "muted": audio_mode == "muted", "burn_subtitles": True,
        "export_mode": mode,
    }
    (project / "work" / "render_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    val = {
        "checked_at": common.utc_now_iso(),
        "overall_status": "PASSED",
        "candidate_sha256": cand_sha,
        "edit_plan_sha256": common.sha256_file(plan_path),
        "subtitles_sha256": common.sha256_file(srt_path),
        "input_fingerprint": common.input_fingerprint(project),
        "config_sha256": common.config_sha256(cfg),
        "project_json_sha256": common.sha256_file(project / "project.json"),
        "copy_sha256": common.copy_file_sha256(project),
        "duration_sec": 1.5,
        "audio_stream_count": 1 if audio_mode == "retain" else 0,
        "checks": [],
    }
    (project / "output" / "validation_report.json").write_text(
        json.dumps(val, ensure_ascii=False), encoding="utf-8")
    return project, cfg_path, cfg


def _make_hardlink(src: Path, dst: Path) -> None:
    try:
        if dst.exists():
            dst.unlink()
        os.link(src, dst)
    except (OSError, NotImplementedError) as exc:
        raise unittest.SkipTest(f"hard links unavailable on this platform: {exc}")


# ---------------------------------------------------------------------------
# Task 1: material isolation
# ---------------------------------------------------------------------------


class TestMaterialIsolation(unittest.TestCase):
    def test_same_material_in_two_projects_warns_without_deleting(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project_a = make_project(root, "2026-12-29_beibei", {
                "01_成品展示.mp4": b"identical-footage-bytes",
                "02_热锅.mp4": b"unique-a",
            })
            project_b = make_project(root, "2026-12-30_hongshaorou", {
                "01_01＿成品展示.mp4": b"identical-footage-bytes",
                "02_02＿热锅.mp4": b"unique-b",
            })
            manifest = safety.build_material_manifest(project_b, write=True)
            dups = manifest["cross_project_duplicates"]
            self.assertEqual(len(dups), 1)
            self.assertEqual(dups[0]["file"], "01_01＿成品展示.mp4")
            self.assertEqual(dups[0]["other_project"], project_a.name)
            self.assertEqual(dups[0]["other_file"], "01_成品展示.mp4")
            self.assertEqual(dups[0]["sha256"], common.sha256_file(
                project_a / "input" / "original" / "01_成品展示.mp4"))
            # 只警告，不删除、不改名：两边原始素材都还在
            self.assertTrue((project_a / "input" / "original" / "01_成品展示.mp4").is_file())
            self.assertTrue((project_b / "input" / "original" / "01_01＿成品展示.mp4").is_file())
            self.assertEqual((project_b / "input" / "original" / "01_01＿成品展示.mp4").read_bytes(),
                             b"identical-footage-bytes")
            warnings = safety.duplicate_warning_texts(dups)
            self.assertEqual(len(warnings), 1)
            self.assertIn("完全相同", warnings[0])
            self.assertIn(project_a.name, warnings[0])

    def test_manifest_binds_project_and_sha256(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = make_project(root, "2026-12-30_only", {
                "01_a.mp4": b"aaa", "02_b.mp4": b"bbb"})
            manifest = safety.build_material_manifest(project, write=True)
            self.assertEqual(manifest["cross_project_duplicates"], [])
            self.assertEqual(manifest["isolation_errors"], [])
            self.assertEqual([f["filename"] for f in manifest["files"]], ["01_a.mp4", "02_b.mp4"])
            for rec in manifest["files"]:
                self.assertEqual(rec["project"], project.name)
                self.assertEqual(rec["sha256"], common.sha256_file(
                    project / "input" / "original" / rec["filename"]))
            on_disk = json.loads((project / "work" / "materials_manifest.json")
                                 .read_text(encoding="utf-8"))
            self.assertEqual(on_disk["project"], project.name)
            self.assertEqual(len(on_disk["files"]), 2)

    def test_different_projects_are_isolated(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            make_project(root, "2026-12-29_a", {"01_a.mp4": b"project-a-bytes"})
            project_b = make_project(root, "2026-12-30_b", {"01_b.mp4": b"project-b-bytes"})
            manifest = safety.build_material_manifest(project_b, write=True)
            self.assertEqual(manifest["cross_project_duplicates"], [])
            self.assertEqual(safety.project_material_isolation_errors(project_b), [])
            # 清单只包含本项目素材
            self.assertEqual([f["filename"] for f in manifest["files"]], ["01_b.mp4"])

    def test_plan_cannot_silently_reference_other_project_material(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project_a = make_project(root, "2026-12-29_a", {"01_a.mp4": b"a" * 10})
            project_b = make_project(root, "2026-12-30_b", {"01_b.mp4": b"b" * 10})
            escaped = f"../{project_a.name}/input/original/01_a.mp4"
            plan = {"output": {"width": 360, "height": 640, "fps": 30}, "clips": [
                {"source": escaped, "start": 0, "end": 1},
                {"source": "01_b.mp4", "start": 0, "end": 1},
            ]}
            errors = common.validate_edit_plan(plan, project_b)
            self.assertTrue(any("escapes input/original" in e for e in errors), errors)
            # 路径穿越引用也解析不到本项目索引
            index = safety.build_material_index(["01_b.mp4"])
            self.assertIsNone(safety.resolve_source_reference(escaped, index))

    def test_desktop_generate_warns_on_cross_project_duplicate(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "templates").mkdir()
            (root / "templates" / "TASK.template.md").write_text(
                "# 任务\n\n- 菜名：\n- 项目日期：\n", encoding="utf-8")
            src = root / "素材"
            src.mkdir()
            media = []
            for name in ("成品展示.mp4", "下锅.mp4", "特写.mp4"):
                f = src / name
                f.write_bytes(b"shared-bytes-" + name.encode("utf-8"))
                media.append(f)
            first = desktop.generate_project(
                root, "贝贝南瓜", "2026-12-29", "beibei", media, "第一句\n第二句",
                {"export_mode": "1080", "target_duration_sec": 45})
            second = desktop.generate_project(
                root, "红烧肉", "2026-12-30", "hongshaorou", media, "第一句\n第二句",
                {"export_mode": "1080", "target_duration_sec": 45})
            manifest = json.loads((second / "work" / "materials_manifest.json")
                                  .read_text(encoding="utf-8"))
            dups = manifest["cross_project_duplicates"]
            self.assertEqual(len(dups), 3)
            self.assertTrue(all(d["other_project"] == first.name for d in dups))
            # 两个项目的原始素材都还在、没被自动删除
            self.assertEqual(len(list((first / "input" / "original").glob("*.mp4"))), 3)
            self.assertEqual(len(list((second / "input" / "original").glob("*.mp4"))), 3)


# ---------------------------------------------------------------------------
# Task 2: filename normalisation
# ---------------------------------------------------------------------------


class TestFilenameNormalisation(unittest.TestCase):
    def test_duplicate_numbering_normalized(self):
        info = safety.normalize_media_name("01_01＿成品展示.mp4")
        self.assertEqual(info["normalized_name"], "01_成品展示.mp4")
        self.assertTrue(info["changed"])
        self.assertTrue(any("重复编号" in n for n in info["notes"]))
        info2 = safety.normalize_media_name("02_02＿热锅.mp4")
        self.assertEqual(info2["normalized_name"], "02_热锅.mp4")

    def test_fullwidth_characters_and_spaces(self):
        info = safety.normalize_media_name("０１＿成品 展示.mp4")
        self.assertEqual(info["normalized_name"], "01_成品_展示.mp4")
        self.assertTrue(info["changed"])
        info2 = safety.normalize_media_name("０３　下锅.mp4")
        self.assertEqual(info2["normalized_name"], "03_下锅.mp4")

    def test_index_numbers_unique_and_original_kept(self):
        names = ["01_成品.mp4", "01_01_成品.mp4", "02_热锅.mp4", "02_02 热锅.mp4"]
        index = safety.build_material_index(names)
        normalized = [item["normalized_name"] for item in index]
        self.assertEqual(len(set(normalized)), len(normalized))
        numbers = [n.split("_", 1)[0] for n in normalized]
        self.assertEqual(len(set(numbers)), len(numbers), numbers)
        self.assertEqual([n.split("_", 1)[0] for n in normalized],
                         ["01", "02", "03", "04"])
        self.assertEqual(sorted(item["original_name"] for item in index), sorted(names))
        by_original = {item["original_name"]: item for item in index}
        self.assertEqual(by_original["01_01_成品.mp4"]["normalized_name"], "01_成品.mp4")
        self.assertIn("01_成品.mp4", normalized)

    def test_desktop_stripped_name_handles_messy_names(self):
        self.assertEqual(desktop.stripped_media_name("01_01＿成品展示.mp4"), "成品展示.mp4")
        self.assertEqual(desktop.stripped_media_name("02_02 热锅.mp4"), "热锅.mp4")
        self.assertEqual(desktop.stripped_media_name("01＿成品 展示.mp4"), "成品_展示.mp4")
        self.assertEqual(desktop.stripped_media_name("０１＿成品.mp4"), "成品.mp4")
        self.assertEqual(desktop.stripped_media_name("01.mp4"), "01.mp4")
        self.assertEqual(desktop.stripped_media_name("成品.mp4"), "成品.mp4")

    def test_desktop_generate_numbers_unique_and_keeps_sources(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "templates").mkdir()
            (root / "templates" / "TASK.template.md").write_text(
                "# 任务\n\n- 菜名：\n- 项目日期：\n", encoding="utf-8")
            src = root / "素材"
            src.mkdir()
            original_names = ["01_01＿成品展示.mp4", "02_02 热锅.mp4", "０３＿下锅 翻炒.mp4"]
            media = []
            for name in original_names:
                f = src / name
                f.write_bytes(b"video-" + name.encode("utf-8"))
                media.append(f)
            project = desktop.generate_project(
                root, "测试菜", "2026-12-30", "testdish", media, "第一句\n第二句",
                {"export_mode": "1080", "target_duration_sec": 30})
            got = sorted(p.name for p in (project / "input" / "original").glob("*.mp4"))
            self.assertEqual(got, ["01_成品展示.mp4", "02_热锅.mp4", "03_下锅_翻炒.mp4"])
            # 源文件原名保留、内容不变（只复制不移动）
            for name in original_names:
                self.assertTrue((src / name).is_file())
            index = json.loads((project / "work" / "materials_manifest.json")
                               .read_text(encoding="utf-8"))["files"]
            self.assertEqual([f["normalized_name"] for f in index], got)
            # 生成项目时已按规范名落盘，清单里记录的原名=现名、无需再改
            self.assertFalse(any(f["name_changed"] for f in index))
            # 源文件内容与项目内副本 SHA256 一致（只复制不改动原文件）
            self.assertEqual(index[0]["sha256"], common.sha256_file(
                src / original_names[0]))

    def test_generate_plan_resolves_normalised_source_reference(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = make_project(root, "2026-12-30_messy", {
                "01_01＿成品展示.mp4": b"open",
                "02_02＿热锅.mp4": b"step",
                "03_03＿下锅.mp4": b"close",
            }, settings={"audio_mode": "muted", "target_duration_sec": 8})
            (project / "work" / "media_inventory.json").write_text(json.dumps({
                "files": [
                    {"filename": n, "status": "OK", "duration_sec": 10.0}
                    for n in ("01_01＿成品展示.mp4", "02_02＿热锅.mp4", "03_03＿下锅.mp4")
                ]}, ensure_ascii=False), encoding="utf-8")
            # copy.txt 写规范化后的素材名，也要能回溯到磁盘真实文件名
            (project / "copy.txt").write_text(
                "02_热锅.mp4 | 0.0-2.0 | 第一句\n", encoding="utf-8")
            plan = generate_plan.build_plan(project)
            sources = [c["source"] for c in plan["clips"]]
            self.assertEqual(sources, ["01_01＿成品展示.mp4", "02_02＿热锅.mp4",
                                       "03_03＿下锅.mp4"])
            self.assertEqual(plan["clips"][1]["subtitle_text"], "第一句")


# ---------------------------------------------------------------------------
# Task 3: config fingerprint
# ---------------------------------------------------------------------------


class TestConfigFingerprint(unittest.TestCase):
    def _project(self, root: Path) -> Path:
        project = make_project(root, "2026-12-30_fp", {
            "01_open.mp4": b"open", "02_step.mp4": b"step", "03_close.mp4": b"close"})
        (project / "output" / "edit_plan.json").write_text(json.dumps({
            "output": {"width": 360, "height": 640, "fps": 30, "muted": True},
            "color_grade": {"brightness": 0.0, "contrast": 1.0, "saturation": 1.0},
            "subtitles": {"enabled": True, "burn_in": True},
            "clips": [{"source": "01_open.mp4", "start": 0, "end": 1}],
        }, ensure_ascii=False), encoding="utf-8")
        (project / "output" / "subtitles.srt").write_text(
            "1\n00:00:00,000 --> 00:00:01,000\n第一步\n", encoding="utf-8")
        return project

    def test_fingerprint_stable_without_changes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = self._project(root)
            _, cfg = write_small_config(root)
            fp1 = safety.compute_config_fingerprint(project, cfg=cfg)
            fp2 = safety.compute_config_fingerprint(project, cfg=cfg)
            self.assertEqual(fp1["fingerprint"], fp2["fingerprint"])
            self.assertEqual(len(fp1["fingerprint"]), 64)
            for name in ("materials", "edit_plan", "copy", "subtitles",
                         "color_grade", "audio", "output", "render", "config"):
                self.assertIn(name, fp1["components"])

    def test_fingerprint_changes_when_edit_plan_changes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = self._project(root)
            _, cfg = write_small_config(root)
            fp1 = safety.compute_config_fingerprint(project, cfg=cfg)
            plan_path = project / "output" / "edit_plan.json"
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            plan["clips"][0]["end"] = 1.5
            plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
            fp2 = safety.compute_config_fingerprint(project, cfg=cfg)
            self.assertNotEqual(fp1["fingerprint"], fp2["fingerprint"])
            diffs = safety.fingerprint_components_diff(fp1["components"], fp2["components"])
            self.assertTrue(any("剪辑计划" in d for d in diffs), diffs)

    def test_fingerprint_changes_when_grade_changes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = self._project(root)
            _, cfg = write_small_config(root)
            fp_off = safety.compute_config_fingerprint(project, cfg=cfg)
            pj = project / "project.json"
            data = json.loads(pj.read_text(encoding="utf-8"))
            data["grade_preset"] = "food"
            pj.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            fp_food = safety.compute_config_fingerprint(project, cfg=cfg)
            self.assertNotEqual(fp_off["fingerprint"], fp_food["fingerprint"])
            diffs = safety.fingerprint_components_diff(fp_off["components"],
                                                       fp_food["components"])
            self.assertTrue(any("调色参数" in d and "off → food" in d for d in diffs), diffs)
            # 剪辑计划里的逐镜头调色同样改变指纹
            plan_path = project / "output" / "edit_plan.json"
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            plan["clips"][0]["color_grade"] = {"saturation": 1.2}
            plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
            fp_clip_grade = safety.compute_config_fingerprint(project, cfg=cfg)
            self.assertNotEqual(fp_food["fingerprint"], fp_clip_grade["fingerprint"])

    def test_fingerprint_changes_for_output_audio_render_and_material(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = self._project(root)
            cfg_path, cfg = write_small_config(root)
            base_fp = safety.compute_config_fingerprint(project, cfg=cfg)
            base = base_fp["fingerprint"]

            # export_mode
            pj = project / "project.json"
            original_pj = pj.read_text(encoding="utf-8")
            data = json.loads(original_pj)
            data["export_mode"] = "1080"
            pj.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            fp_mode = safety.compute_config_fingerprint(project, cfg=cfg)
            self.assertNotEqual(base, fp_mode["fingerprint"])
            diffs = safety.fingerprint_components_diff(base_fp["components"],
                                                       fp_mode["components"])
            self.assertTrue(any("输出规格/导出模式" in d and "export_mode dual → 1080" in d
                                for d in diffs), diffs)
            pj.write_text(original_pj, encoding="utf-8")

            # audio_mode
            data = json.loads(original_pj)
            data["audio_mode"] = "retain"
            pj.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            fp_audio = safety.compute_config_fingerprint(project, cfg=cfg)
            self.assertNotEqual(base, fp_audio["fingerprint"])
            pj.write_text(original_pj, encoding="utf-8")

            # 素材字节变化
            mat = project / "input" / "original" / "02_step.mp4"
            mat.write_bytes(b"step-changed-content")
            fp_mat = safety.compute_config_fingerprint(project, cfg=cfg)
            self.assertNotEqual(base, fp_mat["fingerprint"])
            self.assertTrue(any("素材 SHA256" in d and "02_step.mp4" in d
                                for d in safety.fingerprint_components_diff(
                                    {"materials": {"digest": "x",
                                                   "files": [["01_open.mp4", "a"],
                                                             ["02_step.mp4", "b"]]}},
                                    fp_mat["components"])))
            mat.write_bytes(b"step")

            # 文案变化
            copy_path = project / "copy.txt"
            copy_path.write_text("改过的文案\n", encoding="utf-8")
            fp_copy = safety.compute_config_fingerprint(project, cfg=cfg)
            self.assertNotEqual(base, fp_copy["fingerprint"])
            copy_path.write_text("第一步\n", encoding="utf-8")

            # 渲染参数（config.video.crf）
            cfg2 = json.loads(json.dumps(cfg))
            cfg2["video"]["crf"] = 20
            fp_cfg = safety.compute_config_fingerprint(project, cfg=cfg2)
            self.assertNotEqual(base, fp_cfg["fingerprint"])
            # 指纹基线与恢复后一致
            self.assertEqual(base, safety.compute_config_fingerprint(project, cfg=cfg)["fingerprint"])


# ---------------------------------------------------------------------------
# Task 4: delivery validation / stale delivery state
# ---------------------------------------------------------------------------


@unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg/ffprobe required")
class TestDeliveryValidation(unittest.TestCase):
    def test_valid_dual_delivery_passes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = make_delivery_project(root, "dual")
            _, cfg = write_small_config(root)
            result = safety.validate_delivery(project, cfg=cfg)
            self.assertTrue(result["valid"], result["reasons"])
            self.assertEqual(result["reasons"], [])
            self.assertEqual(result["expected_files"], ["final_4k.mp4", "final.mp4"])

    def test_dual_missing_one_output_fails(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = make_delivery_project(root, "dual")
            _, cfg = write_small_config(root)
            (project / "output" / "final_4k.mp4").unlink()
            result = safety.validate_delivery(project, cfg=cfg)
            self.assertFalse(result["valid"])
            text = reasons_text(result)
            self.assertIn("缺少必需成片 output/final_4k.mp4", text)
            self.assertIn("dual", text)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = make_delivery_project(root, "dual")
            _, cfg = write_small_config(root)
            (project / "output" / "final.mp4").unlink()
            result = safety.validate_delivery(project, cfg=cfg)
            self.assertFalse(result["valid"])
            self.assertIn("缺少必需成片 output/final.mp4", reasons_text(result))

    def test_single_output_missing_fails(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = make_delivery_project(root, "1080")
            _, cfg = write_small_config(root)
            self.assertTrue(safety.validate_delivery(project, cfg=cfg)["valid"])
            (project / "output" / "final.mp4").unlink()
            result = safety.validate_delivery(project, cfg=cfg)
            self.assertFalse(result["valid"])
            self.assertIn("缺少必需成片 output/final.mp4", reasons_text(result))

    def test_corrupt_output_fails(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = make_delivery_project(root, "dual")
            _, cfg = write_small_config(root)
            target = project / "output" / "final.mp4"
            target.write_bytes(b"this-is-not-a-valid-video-file")
            result = safety.validate_delivery(project, cfg=cfg)
            self.assertFalse(result["valid"])
            text = reasons_text(result)
            self.assertIn("FFprobe", text)
            self.assertIn("SHA256", text)

    def test_export_mode_change_invalidates_old_delivery(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = make_delivery_project(root, "dual")
            _, cfg = write_small_config(root)
            self.assertTrue(safety.validate_delivery(project, cfg=cfg)["valid"])
            pj = project / "project.json"
            data = json.loads(pj.read_text(encoding="utf-8"))
            data["export_mode"] = "1080"
            pj.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            result = safety.validate_delivery(project, cfg=cfg)
            self.assertFalse(result["valid"])
            text = reasons_text(result)
            self.assertIn("配置指纹不一致", text)
            self.assertIn("export_mode dual → 1080", text)

    def test_spec_mismatch_resolution_fails(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # final.mp4 错做成母版分辨率
            project = make_delivery_project(root, "dual", platform_video=(360, 640))
            _, cfg = write_small_config(root)
            result = safety.validate_delivery(project, cfg=cfg)
            self.assertFalse(result["valid"])
            text = reasons_text(result)
            self.assertIn("分辨率 360x640 与当前配置 180x320 不一致", text)

    def test_audio_policy_mismatch_fails(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = make_delivery_project(root, "dual", audio_mode="muted",
                                            master_audio=True)
            _, cfg = write_small_config(root)
            result = safety.validate_delivery(project, cfg=cfg)
            self.assertFalse(result["valid"])
            self.assertIn("audio_mode=muted 要求无音轨", reasons_text(result))

    def test_invalidate_backs_up_state_and_writes_reasoned_warning(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = make_delivery_project(root, "dual")
            _, cfg = write_small_config(root)
            state_path = write_state(project, "PASSED", "all required deliverables published")
            (project / "output" / "final_4k.mp4").unlink()
            validation = safety.validate_delivery(project, cfg=cfg)
            inv = safety.invalidate_delivery(project, validation=validation, auditor="unit-test")
            self.assertTrue(inv["invalidated"])
            self.assertTrue(inv["backup"] and Path(inv["backup"]).is_file())
            backup_state = json.loads(Path(inv["backup"]).read_text(encoding="utf-8"))
            self.assertEqual(backup_state["stages"]["DELIVER"]["status"], "PASSED")
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["stages"]["DELIVER"]["status"], "STALE")
            self.assertIn("final_4k.mp4", state["stages"]["DELIVER"]["note"])
            warning = project / "output" / "STALE_WARNING.txt"
            self.assertTrue(warning.is_file())
            warning_text = warning.read_text(encoding="utf-8")
            self.assertIn("缺少必需成片 output/final_4k.mp4", warning_text)
            log_lines = (project / "logs" / "delivery_validation.jsonl") \
                .read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(log_lines), 1)
            record = json.loads(log_lines[0])
            self.assertEqual(record["action"], "invalidated_delivery")
            self.assertEqual(record["auditor"], "unit-test")
            self.assertTrue(record["reasons"])
            # 旧成片文件与原始素材都未被删除
            self.assertTrue((project / "output" / "final.mp4").is_file())
            self.assertTrue((project / "input" / "original" / "01_open.mp4").is_file())

    def test_refresh_delivery_state_only_flags_stale_passed_state(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = make_delivery_project(root, "dual")
            cfg_path, cfg = write_small_config(root)
            state_path = write_state(project)
            valid = safety.refresh_delivery_state(project, config_path=cfg_path)
            self.assertIsNotNone(valid)
            self.assertFalse(valid["invalidated"])
            self.assertEqual(json.loads(state_path.read_text(encoding="utf-8"))
                             ["stages"]["DELIVER"]["status"], "PASSED")
            # 删掉一个输出 → 上次 PASSED 状态必须失效
            (project / "output" / "final_4k.mp4").unlink()
            refreshed = safety.refresh_delivery_state(project, config_path=cfg_path)
            self.assertTrue(refreshed["invalidated"])
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["stages"]["DELIVER"]["status"], "STALE")
            self.assertTrue((project / "output" / "STALE_WARNING.txt").is_file())

    def test_desktop_scan_reports_stale_delivery_and_invalidated_settings(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "templates").mkdir()
            (root / "templates" / "TASK.template.md").write_text(
                "# 任务\n\n- 菜名：\n- 项目日期：\n", encoding="utf-8")
            src = root / "素材"
            src.mkdir()
            media = []
            for name in ("成品展示.mp4", "下锅.mp4", "特写.mp4"):
                f = src / name
                f.write_bytes(b"clip-" + name.encode("utf-8"))
                media.append(f)
            project = desktop.generate_project(
                root, "红烧肉", "2026-12-30", "hongshaorou", media,
                "第一步\n第二步", {"export_mode": "1080", "target_duration_sec": 45})
            # 伪造旧交付状态（state 显示 DELIVER PASSED 但没有任何交付记录/成片）
            write_state(project, "PASSED", "all required deliverables published")
            (project / "output" / "final.mp4").write_bytes(b"fake-old-final")
            listed = {p["folder"]: p for p in desktop.scan_projects(root)}
            entry = listed[project.name]
            self.assertEqual(entry["status"], "成片已失效")
            self.assertFalse(entry["delivered"])
            self.assertTrue(entry["delivery_reasons"])
            # 改设置保存 → 旧交付状态被失效（有备份 + STALE_WARNING）
            detail = desktop.project_detail(root, project.name)
            payload = {
                "copy": detail["copy"],
                "settings": dict(detail["settings"], export_mode="dual"),
                "media": [{"existing": m["existing"]} for m in detail["media"]],
            }
            result = desktop.save_project(root, project.name, payload)
            self.assertTrue(result["invalidated_delivery"])
            self.assertIn("export_mode", result["changed_settings"])
            state = json.loads((project / "work" / "state.json")
                               .read_text(encoding="utf-8"))
            self.assertEqual(state["stages"]["DELIVER"]["status"], "STALE")
            self.assertTrue((project / "output" / "STALE_WARNING.txt").is_file())
            backups = list((project / "work" / "backups").glob("state_before-stale_*.json"))
            self.assertEqual(len(backups), 1)


# ---------------------------------------------------------------------------
# End-to-end: RENDER fingerprint → QC → DELIVER manifest → validate
# ---------------------------------------------------------------------------


@unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg/ffprobe required")
class TestDeliveryE2E(unittest.TestCase):
    def test_pipeline_records_fingerprint_and_rejects_tampering(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            root = tmp / "proj_root"
            cfg_path, cfg = write_small_config(tmp)
            project = root / "projects" / "2026-01-01_e2e_dish"
            (project / "input" / "original").mkdir(parents=True)
            for i, freq in enumerate([440, 660, None], start=1):
                out = project / "input" / "original" / f"0{i}_clip.mp4"
                cmd = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
                       "-f", "lavfi", "-i", "testsrc2=size=360x640:rate=30:duration=3.5"]
                if freq:
                    cmd += ["-f", "lavfi", "-i", f"sine=frequency={freq}:duration=3.5",
                            "-c:a", "aac", "-shortest"]
                cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(out)]
                _run(cmd)
            (project / "work").mkdir()
            (project / "output").mkdir()
            (project / "logs").mkdir()
            (project / "project.json").write_text(json.dumps({
                "dish": "e2e", "date": "2026-01-01", "audio_mode": "muted",
                "plan_mode": "rule", "export_mode": "dual", "grade_preset": "off",
                "target_duration_sec": 7, "subtitle_enabled": True,
                "subtitle_size": "medium", "title_text": "", "platforms": ["抖音"],
            }, ensure_ascii=False), encoding="utf-8")
            # opening 3s + middle 1s + closing 3s = 7s (tagged copy lines)
            # opening/closing come from config plan defaults (3s each)
            (project / "copy.txt").write_text("02_clip.mp4 | 0.0-1.0 | 第一步\n",
                                              encoding="utf-8")
            stages = ["ENV", "MEDIA", "FRAMES", "ANALYSIS", "PLAN",
                      "SUBTITLES", "RENDER"]
            for stage in stages:
                self.assertEqual(pipeline.run_stage(project, stage, config_path=cfg_path), 0, stage)
            meta = json.loads((project / "work" / "render_meta.json").read_text(encoding="utf-8"))
            self.assertIn("config_fingerprint", meta)
            # QC 需要视觉签核
            self.assertEqual(pipeline.run_stage(project, "QC", config_path=cfg_path), 1)
            candidate = project / "work" / "rendered_candidate.mp4"
            (project / "work" / "visual_qc_review.json").write_text(json.dumps({
                "status": "PASSED", "candidate_sha256": common.sha256_file(candidate),
                "reviewer": "v2-test", "checked_at": common.utc_now_iso()}), encoding="utf-8")
            self.assertEqual(pipeline.run_stage(project, "QC", config_path=cfg_path), 0)
            self.assertEqual(pipeline.run_stage(project, "DELIVER", config_path=cfg_path), 0)

            manifest = json.loads((project / "output" / "delivery_manifest.json")
                                  .read_text(encoding="utf-8"))
            self.assertEqual(manifest["export_mode"], "dual")
            self.assertIn("final_4k.mp4", manifest["files"])
            self.assertIn("final.mp4", manifest["files"])
            self.assertEqual(manifest["config_fingerprint"], meta["config_fingerprint"])
            state = json.loads((project / "work" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["stages"]["DELIVER"]["status"], "PASSED")

            verdict = safety.validate_delivery(project, cfg=cfg)
            self.assertTrue(verdict["valid"], verdict["reasons"])

            # 改调色预设 → 旧成片失效，原因写清楚
            pj = project / "project.json"
            original_pj = pj.read_text(encoding="utf-8")
            data = json.loads(original_pj)
            data["grade_preset"] = "food"
            pj.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            verdict2 = safety.validate_delivery(project, cfg=cfg)
            self.assertFalse(verdict2["valid"])
            self.assertIn("调色参数已变化", reasons_text(verdict2))
            self.assertIn("off → food", reasons_text(verdict2))

            # 还原设置但删掉一个输出 → dual 缺一不可
            pj.write_text(original_pj, encoding="utf-8")
            (project / "output" / "final_4k.mp4").unlink()
            verdict3 = safety.validate_delivery(project, cfg=cfg)
            self.assertFalse(verdict3["valid"])
            self.assertIn("缺少必需成片 output/final_4k.mp4", reasons_text(verdict3))


# ---------------------------------------------------------------------------
# Round 2 regression tests (P0/P1 fixes)
# ---------------------------------------------------------------------------


class TestMaterialCacheIdentity(unittest.TestCase):
    def test_fingerprint_changes_when_content_changes_same_size_and_mtime(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = make_project(root, "2026-12-30_cache", {
                "01_open.mp4": b"open", "02_step.mp4": b"step", "03_close.mp4": b"close"})
            cfg_path, cfg = write_small_config(root)
            # Build the manifest first (old implementation would reuse its sha).
            safety.build_material_manifest(project, write=True)
            self.assertTrue((project / "work" / "materials_manifest.json").is_file())
            fp1 = safety.compute_config_fingerprint(project, cfg=cfg)["fingerprint"]
            material = project / "input" / "original" / "01_open.mp4"
            st = material.stat()
            # Same size, same mtime_ns, different bytes (copy2/archive restore).
            material.write_bytes(b"XXXX")
            os.utime(material, ns=(st.st_atime_ns, st.st_mtime_ns))
            fp2 = safety.compute_config_fingerprint(project, cfg=cfg)["fingerprint"]
            self.assertNotEqual(fp1, fp2,
                                "content change with identical size+mtime must change fingerprint")
            manifest = safety.build_material_manifest(project, write=False)
            record = next(f for f in manifest["files"] if f["filename"] == "01_open.mp4")
            self.assertEqual(record["sha256"], common.sha256_file(material))
            self.assertEqual(record["sha256"], hashlib.sha256(b"XXXX").hexdigest())
            self.assertNotEqual(record["sha256"], hashlib.sha256(b"open").hexdigest())


class TestIsolationLinks(unittest.TestCase):
    def test_symlink_material_is_isolation_error(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project_a = make_project(root, "2026-12-29_a", {"01_a.mp4": b"bytes-a"})
            project_b = make_project(root, "2026-12-30_b", {"01_b.mp4": b"bytes-b"})
            target = project_b / "input" / "original" / "01_b.mp4"
            target.unlink()
            try:
                os.symlink(project_a / "input" / "original" / "01_a.mp4", target)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symlink not permitted on this platform: {exc}")
            errors = safety.project_material_isolation_errors(project_b)
            self.assertTrue(any("链接" in e for e in errors), errors)

    def test_symlinked_input_dir_is_isolation_error(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project_a = make_project(root, "2026-12-29_a", {"01_a.mp4": b"bytes-a"})
            project_b = make_project(root, "2026-12-30_b", {"01_b.mp4": b"bytes-b"})
            shutil.rmtree(project_b / "input")
            try:
                os.symlink(project_a / "input", project_b / "input")
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symlink not permitted on this platform: {exc}")
            errors = safety.project_material_isolation_errors(project_b)
            self.assertTrue(errors, "symlinked input dir must be rejected")
            self.assertTrue(any("链接" in e or "指向项目目录之外" in e for e in errors), errors)

    @unittest.skipUnless(os.name == "nt", "Windows junction test")
    def test_windows_junction_is_detected_and_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project_a = make_project(root, "2026-12-29_a", {"01_a.mp4": b"bytes-a"})
            project_b = make_project(root, "2026-12-30_b", {"01_b.mp4": b"bytes-b"})
            link = project_b / "input" / "original"
            target = project_a / "input" / "original"
            shutil.rmtree(link)
            res = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link), str(target)],
                capture_output=True, text=True)
            if res.returncode != 0:
                self.skipTest("cannot create junction on this machine: "
                              + (res.stderr or res.stdout).strip())
            try:
                self.assertTrue(common.is_link(link), "junction must be reported as a link")
                self.assertTrue(common.is_junction(link))
                errors = safety.project_material_isolation_errors(project_b)
                self.assertTrue(any("链接/联接" in e for e in errors), errors)
            finally:
                try:
                    os.rmdir(link)
                except OSError:
                    pass

    def test_cross_project_hardlink_is_isolation_error(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project_a = make_project(root, "2026-12-29_a", {"01_a.mp4": b"same-bytes"})
            project_b = make_project(root, "2026-12-30_b", {"01_b.mp4": b"same-bytes"})
            _make_hardlink(project_a / "input" / "original" / "01_a.mp4",
                           project_b / "input" / "original" / "01_b.mp4")
            errors = safety.project_material_isolation_errors(project_b)
            self.assertTrue(any("硬链接" in e and "跨项目" in e for e in errors), errors)
            warnings = safety.project_material_isolation_warnings(project_b)
            self.assertFalse(any("无法确认" in w for w in warnings), warnings)

    def test_internal_hardlink_is_not_flagged(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = make_project(root, "2026-12-30_internal", {
                "01_a.mp4": b"0123456789", "02_b.mp4": b"zz"})
            _make_hardlink(project / "input" / "original" / "01_a.mp4",
                           project / "input" / "original" / "02_b.mp4")
            self.assertEqual(safety.project_material_isolation_errors(project), [])
            warnings = safety.project_material_isolation_warnings(project)
            self.assertFalse(any("硬链接" in w for w in warnings), warnings)

    def test_unverified_external_hardlink_warns_not_silent(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = make_project(root, "2026-12-30_ext", {"01_a.mp4": b"0123456789"})
            outside = root / "outside_link.mp4"
            _make_hardlink(project / "input" / "original" / "01_a.mp4", outside)
            self.assertEqual(safety.project_material_isolation_errors(project), [])
            warnings = safety.project_material_isolation_warnings(project)
            self.assertTrue(any("硬链接" in w and "无法确认" in w for w in warnings), warnings)
            manifest = safety.build_material_manifest(project, write=False)
            self.assertTrue(manifest["isolation_warnings"])


@unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg/ffprobe required")
class TestDeliverPrePublish(unittest.TestCase):
    def _assert_no_temp_leftovers(self, output: Path) -> None:
        leftovers = [p.name for p in output.iterdir()
                     if ".tmp." in p.name or ".bak." in p.name]
        self.assertEqual(leftovers, [], f"temp/backup files left behind: {leftovers}")

    def _state_deliver(self, project: Path) -> dict:
        state = json.loads((project / "work" / "state.json").read_text(encoding="utf-8"))
        return state["stages"]["DELIVER"]

    def test_dual_1080p_candidate_delivers_final_only(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project, cfg_path, cfg = make_deliverable_project(
                root, mode="dual", candidate_size=(180, 320))
            rc = stage_deliver.run_deliver(project, config_path=cfg_path)
            self.assertEqual(rc, 0)
            output = project / "output"
            self.assertTrue((output / "final.mp4").is_file())
            self.assertFalse((output / "final_4k.mp4").exists(),
                             "1080P candidate must not be upscaled into a fake 4K master")
            manifest = json.loads((output / "delivery_manifest.json")
                                  .read_text(encoding="utf-8"))
            self.assertEqual(list(manifest["files"]), ["final.mp4"])
            self.assertEqual(manifest["candidate"], {"width": 180, "height": 320})
            verdict = safety.validate_delivery(project, cfg=cfg, read_only=True)
            self.assertTrue(verdict["valid"], verdict["reasons"])
            self.assertEqual(verdict["expected_files"], ["final.mp4"])
            self.assertEqual(self._state_deliver(project)["status"], "PASSED")
            self.assertFalse((output / "STALE_WARNING.txt").exists())
            self._assert_no_temp_leftovers(output)

    def test_dual_master_candidate_delivers_both_and_replaces_stale(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project, cfg_path, cfg = make_deliverable_project(
                root, mode="dual", candidate_size=(360, 640))
            output = project / "output"
            # stale files from an older delivery must be replaced atomically
            (output / "final.mp4").write_bytes(b"stale-old-platform")
            (output / "final_4k.mp4").write_bytes(b"stale-old-master")
            (output / "delivery_manifest.json").write_text("{}", encoding="utf-8")
            rc = stage_deliver.run_deliver(project, config_path=cfg_path)
            self.assertEqual(rc, 0)
            self.assertTrue((output / "final.mp4").is_file())
            self.assertTrue((output / "final_4k.mp4").is_file())
            self.assertNotEqual((output / "final.mp4").read_bytes(), b"stale-old-platform")
            manifest = json.loads((output / "delivery_manifest.json")
                                  .read_text(encoding="utf-8"))
            self.assertEqual(sorted(manifest["files"]), ["final.mp4", "final_4k.mp4"])
            self.assertEqual(manifest["candidate"], {"width": 360, "height": 640})
            for name, dims in (("final_4k.mp4", (360, 640)), ("final.mp4", (180, 320))):
                probe, err = common.probe_media(output / name)
                self.assertIsNone(err)
                v = next(s for s in probe["streams"] if s["codec_type"] == "video")
                self.assertEqual((v["width"], v["height"]), dims)
            verdict = safety.validate_delivery(project, cfg=cfg, read_only=True)
            self.assertTrue(verdict["valid"], verdict["reasons"])
            self.assertEqual(self._state_deliver(project)["status"], "PASSED")
            self._assert_no_temp_leftovers(output)

    def test_prepublish_selfcheck_failure_leaves_no_new_finals_or_temps(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # audio_mode=muted but candidate carries an audio stream → the
            # pre-publish FFprobe/audio policy check must fail before publish.
            project, cfg_path, _cfg = make_deliverable_project(
                root, mode="dual", candidate_size=(180, 320),
                audio_mode="muted", candidate_audio=True)
            output = project / "output"
            rc = stage_deliver.run_deliver(project, config_path=cfg_path)
            self.assertEqual(rc, 1)
            self.assertFalse((output / "final.mp4").exists())
            self.assertFalse((output / "final_4k.mp4").exists())
            self.assertFalse((output / "delivery_manifest.json").exists())
            self.assertFalse((output / "STALE_WARNING.txt").exists())
            self.assertFalse((output / "preview.jpg").exists())
            self.assertFalse((output / "report.txt").exists())
            stage = self._state_deliver(project)
            self.assertEqual(stage["status"], "FAILED")
            self.assertIn("交付前自检失败", stage["note"])
            self.assertIn("音轨", stage["note"])
            self._assert_no_temp_leftovers(output)

    def test_prepublish_failure_preserves_previous_outputs(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project, cfg_path, _cfg = make_deliverable_project(
                root, mode="dual", candidate_size=(180, 320),
                audio_mode="muted", candidate_audio=True)
            output = project / "output"
            old_files = {
                "final.mp4": b"OLD-FINAL-BYTES",
                "final_4k.mp4": b"OLD-MASTER-BYTES",
                "preview.jpg": b"OLD-PREVIEW-BYTES",
                "report.txt": b"OLD-REPORT-BYTES",
                "delivery_manifest.json": b"{\"old\": true}",
            }
            for name, payload in old_files.items():
                (output / name).write_bytes(payload)
            rc = stage_deliver.run_deliver(project, config_path=cfg_path)
            self.assertEqual(rc, 1)
            for name, payload in old_files.items():
                self.assertEqual((output / name).read_bytes(), payload,
                                 f"old output/{name} must stay untouched on failure")
            self.assertTrue((output / "STALE_WARNING.txt").is_file())
            self.assertEqual(self._state_deliver(project)["status"], "FAILED")
            self._assert_no_temp_leftovers(output)

    def test_failed_attempt_keeps_valid_existing_delivery_not_stale(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project, cfg_path, cfg = make_deliverable_project(
                root, mode="dual", candidate_size=(360, 640))
            self.assertEqual(stage_deliver.run_deliver(project, config_path=cfg_path), 0)
            output = project / "output"
            before = {p.name: p.read_bytes() for p in output.iterdir() if p.is_file()}
            candidate = project / "work" / "rendered_candidate.mp4"
            candidate.write_bytes(b"corrupt-candidate-after-qc")
            rc = stage_deliver.run_deliver(project, config_path=cfg_path)
            self.assertEqual(rc, 1)
            after = {p.name: p.read_bytes() for p in output.iterdir() if p.is_file()}
            self.assertEqual(before, after, "valid existing delivery must stay untouched")
            self.assertFalse((output / "STALE_WARNING.txt").exists(),
                             "valid old delivery must not be labelled stale")
            self.assertEqual(safety.validate_delivery(project, cfg=cfg, read_only=True)["valid"],
                             True)

    def test_dual_outputs_tamper_same_size_is_detected(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = make_delivery_project(root, "dual")
            _cfg_path, cfg = write_small_config(root)
            target = project / "output" / "final.mp4"
            data = bytearray(target.read_bytes())
            data[-1] ^= 0x01
            target.write_bytes(bytes(data))  # same size, different content
            verdict = safety.validate_delivery(project, cfg=cfg, read_only=True)
            self.assertFalse(verdict["valid"])
            self.assertIn("SHA256", reasons_text(verdict))
            self.assertTrue((project / "output" / "final_4k.mp4").is_file())

    def test_cross_project_hardlink_invalidates_delivery(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project_a = make_project(root, "2026-12-29_a", {
                "01_open.mp4": b"open-bytes", "02_step.mp4": b"step-bytes",
                "03_close.mp4": b"close-bytes"})
            project_b, cfg_path, cfg = make_deliverable_project(
                root, mode="1080", candidate_size=(180, 320),
                folder="2026-12-30_b")
            self.assertEqual(stage_deliver.run_deliver(project_b, config_path=cfg_path), 0)
            self.assertTrue(safety.validate_delivery(project_b, cfg=cfg, read_only=True)["valid"])
            # Same bytes → same material sha → fingerprint unchanged, yet the
            # file is now a cross-project hard link and must be rejected.
            _make_hardlink(project_a / "input" / "original" / "01_open.mp4",
                           project_b / "input" / "original" / "01_open.mp4")
            verdict = safety.validate_delivery(project_b, cfg=cfg, read_only=True)
            self.assertFalse(verdict["valid"])
            text = reasons_text(verdict)
            self.assertIn("素材隔离", text)
            self.assertIn("硬链接", text)

    def test_readonly_validation_writes_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = make_delivery_project(root, "dual")
            _cfg_path, cfg = write_small_config(root)
            manifest = project / "work" / "materials_manifest.json"
            self.assertFalse(manifest.exists())
            before = snapshot_tree(project)
            verdict = safety.validate_delivery(project, cfg=cfg, read_only=True)
            self.assertTrue(verdict["valid"], verdict["reasons"])
            self.assertTrue(verdict["read_only"])
            after = snapshot_tree(project)
            self.assertEqual(before.keys(), after.keys(),
                             "read_only validation must not create files")
            self.assertEqual(before, after, "read_only validation must not modify files")

    def test_desktop_scan_and_pipeline_status_are_readonly(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = make_delivery_project(root, "dual")
            write_state(project, "PASSED", "all required deliverables published")
            manifest = project / "work" / "materials_manifest.json"
            self.assertFalse(manifest.exists())
            before = snapshot_tree(project)
            with contextlib.redirect_stdout(io.StringIO()):
                listed = {p["folder"]: p for p in desktop.scan_projects(root)}
                pipeline.print_status(project)
            after = snapshot_tree(project)
            self.assertEqual(before.keys(), after.keys(),
                             "list refresh/status must not write project files")
            self.assertEqual(before, after)
            # scan validates against the default config; this fixture was
            # rendered with a small test config, so it reports stale (still
            # proves validation ran) — the key assertion is zero writes above.
            self.assertEqual(listed[project.name]["status"], "成片已失效")
            self.assertFalse(listed[project.name]["delivered"])
            self.assertTrue(listed[project.name]["delivery_reasons"])


@unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg/ffprobe required")
class TestDesktopInvalidationOnAnyChange(unittest.TestCase):
    def _delivered(self, root: Path) -> Path:
        project = make_delivery_project(root, "dual")
        write_state(project, "PASSED", "all required deliverables published")
        return project

    def _payload(self, root: Path, project: Path, copy_text: str | None = None) -> dict:
        detail = desktop.project_detail(root, project.name)
        return {
            "copy": detail["copy"] if copy_text is None else copy_text,
            "settings": detail["settings"],
            "media": [{"existing": m["existing"]} for m in detail["media"]],
        }

    def test_copy_change_invalidates_old_delivery(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = self._delivered(root)
            result = desktop.save_project(
                root, project.name, self._payload(root, project, copy_text="改过的文案\n"))
            self.assertTrue(result["copy_changed"])
            self.assertTrue(result["invalidated_delivery"])
            state = json.loads((project / "work" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["stages"]["DELIVER"]["status"], "STALE")
            self.assertTrue((project / "output" / "STALE_WARNING.txt").is_file())
            self.assertTrue((project / "output" / "final.mp4").is_file())

    def test_material_content_change_invalidates_old_delivery(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = self._delivered(root)
            material = project / "input" / "original" / "02_step.mp4"
            material.write_bytes(b"replaced-material-bytes")
            result = desktop.save_project(
                root, project.name, self._payload(root, project))
            self.assertFalse(result["copy_changed"])
            self.assertTrue(result["invalidated_delivery"])
            state = json.loads((project / "work" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["stages"]["DELIVER"]["status"], "STALE")
            warning = (project / "output" / "STALE_WARNING.txt").read_text(encoding="utf-8")
            self.assertIn("素材 SHA256", warning)

    def test_subtitle_file_change_invalidates_old_delivery(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = self._delivered(root)
            (project / "output" / "subtitles.srt").write_text(
                "1\n00:00:01,000 --> 00:00:02,000\n改过的字幕\n", encoding="utf-8")
            result = desktop.save_project(
                root, project.name, self._payload(root, project))
            self.assertTrue(result["invalidated_delivery"])
            state = json.loads((project / "work" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["stages"]["DELIVER"]["status"], "STALE")
            self.assertTrue((project / "output" / "STALE_WARNING.txt").is_file())


class TestCIConfig(unittest.TestCase):
    def test_ci_runs_all_test_suites(self):
        ci_path = ROOT / ".github" / "workflows" / "ci.yml"
        ci = ci_path.read_text(encoding="utf-8")
        for pattern in ("test_units.py", "test_desktop.py", "test_smoke.py",
                        "test_v2_safety.py", "test_bootstrap.py"):
            self.assertIn(f'-p "{pattern}"', ci)
        self.assertIn("python-version:", ci)
        self.assertIn("3.10", ci)


if __name__ == "__main__":
    unittest.main()

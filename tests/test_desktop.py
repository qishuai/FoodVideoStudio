"""桌面端（桌面端.py）核心逻辑测试：手动拼音 / 指令生成 / 项目生成落盘。

中文文件名用 importlib 加载；不需要显示器、不需要真视频，
素材用小文件假 mp4（ffmpeg 截封面失败也不阻塞生成）。
"""
from __future__ import annotations

import importlib.util
import json
import io
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_desktop():
    spec = importlib.util.spec_from_file_location("fvs_desktop", ROOT / "桌面端.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


desktop = load_desktop()


class TestManualPinyin(unittest.TestCase):
    """拼音不自动生成：无拼音表/转换函数，必须手动填写并校验格式。"""

    def test_no_auto_pinyin(self):
        self.assertFalse(hasattr(desktop, "PINYIN_MAP"))
        self.assertFalse(hasattr(desktop, "to_pinyin"))
        self.assertFalse(hasattr(desktop, "unknown_chars"))
        self.assertNotIn('api("pinyin"', desktop.PAGE_HTML)
        self.assertIn("拼音（手动填写）", desktop.PAGE_HTML)
        self.assertIn("请填写拼音", desktop.PAGE_HTML)

    def test_pinyin_error(self):
        self.assertEqual(desktop.pinyin_error("hongshaorou"), "")
        self.assertEqual(desktop.pinyin_error("hong_shao_rou2"), "")
        self.assertEqual(desktop.pinyin_error(""), "请填写拼音")
        self.assertEqual(desktop.pinyin_error("   "), "请填写拼音")
        for bad in ("HongShaoRou", "hong shao", "hong-shao", "红烧肉", "hong/shao", "___"):
            with self.subTest(bad=bad):
                self.assertEqual(desktop.pinyin_error(bad),
                                 "拼音只能用小写字母、数字和下划线")

    def test_folder_name_uses_manual_pinyin(self):
        self.assertEqual(desktop.folder_name("2026-12-30", "hongshaorou"),
                         "2026-12-30_hongshaorou")
        self.assertEqual(desktop.sanitize_slug(" Hong_Shao/Rou "), "hong_shao_rou")

    def test_validate_inputs_requires_manual_pinyin(self):
        media = ["a.mp4", "b.mp4", "c.mp4"]  # 不存在也会报错，只看拼音相关错误
        errs = desktop.validate_inputs("红烧肉", "2026-12-30", "", media, "一句")
        self.assertTrue(any("请填写拼音" in e for e in errs), errs)
        errs = desktop.validate_inputs("红烧肉", "2026-12-30", "红烧肉", media, "一句")
        self.assertTrue(any("只能用小写字母" in e for e in errs), errs)
        errs = desktop.validate_inputs("红烧肉", "2026-12-30", "hongshaorou", media, "一句")
        self.assertFalse(any("拼音" in e for e in errs), errs)


class TestInstruction(unittest.TestCase):
    def test_instruction_contains_key_info(self):
        settings = {
            "audio_mode": "muted",
            "export_mode": "dual",
            "grade_preset": "food",
            "target_duration_sec": 28,
            "subtitle_enabled": True,
            "subtitle_size": "large",
            "title_text": "红烧肉",
            "platforms": ["小红书", "抖音", "快手", "B站", "YouTube"],
        }
        text = desktop.build_instruction(
            Path("/tmp/projects/2026-12-30_hongshaorou"), "红烧肉", settings, copy_count=5)
        for needle in (
            "2026-12-30_hongshaorou", "红烧肉", "文案固定不可改", "copy.txt",
            "ENV", "MEDIA", "FRAMES", "ANALYSIS", "PLAN", "SUBTITLES",
            "RENDER", "QC", "DELIVER",
            "final_4k.mp4", "final.mp4", "2160×3840", "1080×1920",
            "audio_mode=muted", "export_mode=dual", "grade_preset=food",
            "28 秒", "字号大", "开头标题字：红烧肉",
            "小红书", "抖音", "快手", "B站", "YouTube",
            "网页端", "抖音可用网页端定时发布", "小红书网页端",
            "每条中间素材至少出现一次，不许漏剪", "总时长必须接近目标",
            "同一素材可以拆成多段凑时长", "逐句写明每句文案对齐",
            "shot_plan.locked.json", "解除人工锁定",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)

    def test_instruction_single_export_modes(self):
        only_1080 = desktop.build_instruction(
            Path("/tmp/p"), "蒜蓉虾", {"export_mode": "1080"})
        self.assertIn("只交付 final.mp4", only_1080)
        self.assertIn("不要生成或冒充 final_4k.mp4", only_1080)
        only_4k = desktop.build_instruction(
            Path("/tmp/p"), "蒜蓉虾", {"export_mode": "4k", "subtitle_enabled": False})
        self.assertIn("只交付 final_4k.mp4", only_4k)
        self.assertIn("subtitle_enabled=false", only_4k)


class TestGenerateProject(unittest.TestCase):
    def make_root(self, tmp: Path) -> Path:
        (tmp / "templates").mkdir(parents=True)
        (tmp / "templates" / "TASK.template.md").write_text(
            "# 本菜品特化任务\n\n- 菜名：\n- 项目日期：\n- 固定文案：copy.txt\n",
            encoding="utf-8",
        )
        return tmp

    def make_media(self, tmp: Path, names: list[str]) -> list[Path]:
        media_dir = tmp / "素材"
        media_dir.mkdir(exist_ok=True)
        files = []
        for name in names:
            path = media_dir / name
            path.write_bytes(b"fake mp4, not a real video")
            files.append(path)
        return files

    def test_generate_project_on_disk(self):
        with tempfile.TemporaryDirectory() as td:
            root = self.make_root(Path(td))
            media = self.make_media(root, ["成品.mp4", "03_下锅.mp4", "结尾特写.mp4"])
            settings = {
                "audio_mode": "retain",
                "export_mode": "dual",
                "grade_preset": "light",
                "target_duration_sec": 45,
                "subtitle_enabled": True,
                "subtitle_size": "small",
                "title_text": "家常红烧肉",
                "platforms": ["抖音", "小红书"],
            }
            folder = desktop.generate_project(
                root, "红烧肉", "2026-12-30", "hongshaorou", media,
                "五花肉切块\n下锅煸炒\n", settings)

            self.assertEqual(folder, root / "projects" / "2026-12-30_hongshaorou")
            copied = sorted(p.name for p in (folder / "input" / "original").iterdir())
            # 按序重命名且去掉旧编号前缀 03_
            self.assertEqual(copied, ["01_成品.mp4", "02_下锅.mp4", "03_结尾特写.mp4"])
            self.assertEqual((folder / "copy.txt").read_text(encoding="utf-8"),
                             "五花肉切块\n下锅煸炒\n")
            task = (folder / "TASK.md").read_text(encoding="utf-8")
            self.assertIn("- 菜名：红烧肉", task)
            self.assertIn("- 项目日期：2026-12-30", task)

            data = json.loads((folder / "project.json").read_text(encoding="utf-8"))
            self.assertEqual(data, {
                "dish": "红烧肉",
                "date": "2026-12-30",
                "audio_mode": "retain",
                "plan_mode": "model",
                "target_duration_sec": 45,
                "export_mode": "dual",
                "grade_preset": "light",
                "subtitle_enabled": True,
                "subtitle_size": "small",
                "title_text": "家常红烧肉",
                "allow_skip_sources": False,
                "platforms": ["小红书", "抖音"],  # 按固定平台顺序规范化
                "allow_failed_media": [],
            })
            for sub in ("input/original", "work/frames", "output", "logs"):
                self.assertTrue((folder / sub).is_dir(), sub)
            # 假 mp4 截不到封面帧也不阻塞：要么没有 cover.jpg，要么是非空文件
            cover = folder / "output" / "cover.jpg"
            if cover.exists():
                self.assertGreater(cover.stat().st_size, 0)

    def test_existing_project_not_overwritten(self):
        with tempfile.TemporaryDirectory() as td:
            root = self.make_root(Path(td))
            media = self.make_media(root, ["a.mp4", "b.mp4", "c.mp4"])
            desktop.generate_project(root, "红烧肉", "2026-12-30", "hongshaorou",
                                     media, "一句文案", None)
            with self.assertRaises(FileExistsError):
                desktop.generate_project(root, "红烧肉", "2026-12-30", "hongshaorou",
                                         media, "一句文案", None)

    def test_validation_errors(self):
        with tempfile.TemporaryDirectory() as td:
            root = self.make_root(Path(td))
            media = self.make_media(root, ["a.mp4", "b.mp4"])
            with self.assertRaises(ValueError):  # 素材 < 3
                desktop.generate_project(root, "红烧肉", "2026-12-30", "hongshaorou",
                                         media, "一句文案", None)
            media += self.make_media(root, ["c.mp4"])
            with self.assertRaises(ValueError):  # 菜名空
                desktop.generate_project(root, "  ", "2026-12-30", "hongshaorou",
                                         media, "一句文案", None)
            # 字幕可空：空文案不再报错（= 不要字幕）
            folder = desktop.generate_project(root, "红烧肉", "2026-12-30", "hongshaorou",
                                             media, "  \n\n", None)
            self.assertEqual((folder / "copy.txt").read_text(encoding="utf-8").strip(), "")
            with self.assertRaises(FileExistsError):  # 同名项目不覆盖
                desktop.generate_project(root, "红烧肉", "2026-12-30", "hongshaorou",
                                         media, "  \n\n", None)
            with self.assertRaises(ValueError):  # 日期非法
                desktop.generate_project(root, "红烧肉", "2026-13-40", "hongshaorou",
                                         media, "一句文案", None)
            # 校验失败的日期项目不应留下文件夹（同名项目是上面成功建的那个）
            self.assertFalse((root / "projects" / "2026-13-40_hongshaorou").exists())
            self.assertTrue((root / "projects" / "2026-12-30_hongshaorou").exists())


class TestScanAndRestore(unittest.TestCase):
    def test_scan_projects_and_instruction_from_project(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            done = root / "projects" / "2026-12-29_suanrongxia"
            (done / "output").mkdir(parents=True)
            (done / "output" / "final.mp4").write_bytes(b"x")
            (done / "project.json").write_text(json.dumps({
                "dish": "蒜蓉虾", "date": "2026-12-29", "audio_mode": "muted",
                "export_mode": "1080", "grade_preset": "off",
                "target_duration_sec": 15, "subtitle_enabled": True,
                "subtitle_size": "medium", "title_text": "",
                "platforms": ["快手"],
            }, ensure_ascii=False), encoding="utf-8")
            (done / "copy.txt").write_text("蒜蓉下锅\n大虾开背\n", encoding="utf-8")
            todo = root / "projects" / "2026-12-30_hongshaorou"
            (todo / "output").mkdir(parents=True)

            projects = desktop.scan_projects(root)
            self.assertEqual([p["folder"] for p in projects],
                             ["2026-12-30_hongshaorou", "2026-12-29_suanrongxia"])
            by_folder = {p["folder"]: p for p in projects}
            self.assertEqual(by_folder["2026-12-29_suanrongxia"]["dish"], "蒜蓉虾")
            self.assertEqual(by_folder["2026-12-29_suanrongxia"]["status"], "已交付")
            self.assertEqual(by_folder["2026-12-30_hongshaorou"]["status"], "未完成")
            # 无 project.json 时菜名回落文件夹名
            self.assertEqual(by_folder["2026-12-30_hongshaorou"]["dish"],
                             "2026-12-30_hongshaorou")

            text = desktop.instruction_from_project(done)
            self.assertIn("蒜蓉虾", text)
            self.assertIn("audio_mode=muted", text)
            self.assertIn("export_mode=1080", text)
            self.assertIn("共 2 句", text)
            self.assertIn("快手", text)

    def test_state_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertEqual(desktop.load_state(root), {})
            desktop.save_state({"settings": {"audio_mode": "muted"}}, root)
            self.assertEqual(desktop.load_state(root),
                             {"settings": {"audio_mode": "muted"}})

    def test_probe_fake_file_warns_not_raises(self):
        with tempfile.TemporaryDirectory() as td:
            fake = Path(td) / "fake.mp4"
            fake.write_bytes(b"not a video")
            info, warning = desktop.probe_media(fake)
            # ffprobe 缺失或读不了都应是警告而不是异常
            self.assertTrue(warning.startswith("⚠") or info is not None)
            self.assertIsInstance(desktop.probe_summary(fake), str)

    def test_media_role_and_stripped_name(self):
        self.assertEqual(desktop.media_role(0, 5), "开头成品")
        self.assertEqual(desktop.media_role(2, 5), "制作过程")
        self.assertEqual(desktop.media_role(4, 5), "结尾成品")
        self.assertEqual(desktop.stripped_media_name("03_素菜下锅.mp4"), "素菜下锅.mp4")
        self.assertEqual(desktop.stripped_media_name("1-成品.mp4"), "成品.mp4")
        self.assertEqual(desktop.stripped_media_name("成品.mp4"), "成品.mp4")
        self.assertEqual(desktop.stripped_media_name("01.mp4"), "01.mp4")
        # Fullwidth underscore + double old prefix: no double numbering.
        self.assertEqual(desktop.stripped_media_name("01＿成品展示.mp4"), "成品展示.mp4")
        self.assertEqual(desktop.stripped_media_name("01_01＿成品展示.mp4"), "成品展示.mp4")
        self.assertEqual(desktop.stripped_media_name("02_02＿热锅.mp4"), "热锅.mp4")

    def test_page_confirm_on_copy_media_mismatch(self):
        self.assertIn("nCopy !== nMid", desktop.PAGE_HTML)
        self.assertIn("confirm(", desktop.PAGE_HTML)
        self.assertIn("句数和素材数不一致", desktop.PAGE_HTML)


class TestWebUI(unittest.TestCase):
    """本地网页界面冒烟：起服务请求首页与生成接口（无 tkinter 依赖）。"""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        (self.root / "templates").mkdir(parents=True)
        (self.root / "templates" / "TASK.template.md").write_text(
            "# 任务\n\n- 菜名：\n- 项目日期：\n", encoding="utf-8")
        self.server, self.token = desktop.make_server(self.root, 0, token="test-token")
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.td.cleanup()

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as r:
            return r.status, r.read().decode("utf-8")

    def post(self, action, payload, token="test-token"):
        req = urllib.request.Request(
            f"{self.base}/api/{action}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-FVS-Token": token})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))

    def upload(self, name, data=b"fake mp4", token="test-token"):
        req = urllib.request.Request(
            f"{self.base}/api/upload", data=data, method="POST",
            headers={"Content-Type": "application/octet-stream",
                     "X-FVS-Token": token,
                     "X-Filename": urllib.parse.quote(name)})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))

    def test_homepage_and_token_guard(self):
        status, html = self.get("/?token=test-token")
        self.assertEqual(status, 200)
        for needle in ("FoodVideoStudio", "生成项目", "上传素材", 'accept="video/*"', "文案", "调色", "分辨率", "拼音（手动填写）", "请填写拼音"):
            self.assertIn(needle, html)
        self.assertNotIn("粘贴视频文件完整路径", html)
        self.assertNotIn("浏览选择", html)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.get("/")
        self.assertEqual(ctx.exception.code, 403)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("state", {}, token="wrong")
        self.assertEqual(ctx.exception.code, 403)

    def test_no_browse_or_pinyin_api(self):
        # 目录树浏览与拼音自动生成接口都已删除
        for action in ("browse", "probe"):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self.post(action, {"path": ""})
            self.assertEqual(ctx.exception.code, 400)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("pinyin", {"dish": "红烧肉"})
        self.assertEqual(ctx.exception.code, 400)
        state = self.post("state", {})
        self.assertEqual(state["settings"]["export_mode"], "dual")
        self.assertIn("小红书", state["platforms"])

    def test_upload_then_generate_via_http(self):
        ids = []
        for name in ("成品.mp4", "03_下锅.mp4", "特写.mp4"):
            up = self.upload(name, b"fake mp4 " + name.encode("utf-8"))
            self.assertEqual(up["name"], name)
            self.assertGreater(up["size"], 0)
            self.assertIn("summary", up)
            ids.append(up["id"])
            # 临时文件在 .desktop_uploads/<id>/原名
            self.assertTrue((self.root / ".desktop_uploads" / up["id"] / name).is_file())
        r = self.post("generate", {
            "dish": "红烧肉", "date": "2026-12-30", "pinyin": "hongshaorou",
            "media": ids, "copy": "五花肉切块\n下锅煸炒",
            "settings": {"audio_mode": "muted", "grade_preset": "food"},
        })
        # 生成成功后临时上传已清理
        for uid in ids:
            self.assertFalse((self.root / ".desktop_uploads" / uid).exists())
        self.assertEqual(r["folder_name"], "2026-12-30_hongshaorou")
        self.assertIn("文案固定不可改", r["instruction"])
        folder = self.root / "projects" / "2026-12-30_hongshaorou"
        copied = sorted(p.name for p in (folder / "input" / "original").iterdir())
        self.assertEqual(copied, ["01_成品.mp4", "02_下锅.mp4", "03_特写.mp4"])
        data = json.loads((folder / "project.json").read_text(encoding="utf-8"))
        self.assertEqual(data["audio_mode"], "muted")
        self.assertEqual(data["grade_preset"], "food")
        # 记住选择 + 项目列表 + 重新生成指令
        self.assertEqual(desktop.load_state(self.root)["settings"]["audio_mode"], "muted")
        self.assertEqual(r["projects"][0]["folder"], "2026-12-30_hongshaorou")
        again = self.post("instruction", {"folder": "2026-12-30_hongshaorou"})
        self.assertIn("红烧肉", again["instruction"])

    def test_upload_rejects_non_video_and_traversal(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.upload("恶意.txt", b"x")
        self.assertEqual(ctx.exception.code, 400)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.upload("空.mp4", b"")
        self.assertEqual(ctx.exception.code, 400)
        # 路径穿越文件名只取 basename，落点仍在 .desktop_uploads 内
        up = self.upload("../../evil.mp4", b"fake")
        self.assertEqual(up["name"], "evil.mp4")
        landed = (self.root / ".desktop_uploads" / up["id"] / "evil.mp4")
        self.assertTrue(landed.is_file())
        self.assertFalse((self.root / "evil.mp4").exists())
        # 无 token 上传被拒
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.upload("a.mp4", b"x", token="wrong")
        self.assertEqual(ctx.exception.code, 403)
        # 非法 id 生成被拒，不留项目
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("generate", {"dish": "红烧肉", "date": "2026-12-30",
                                   "pinyin": "hongshaorou",
                                   "media": ["../x", "a", "b"], "copy": "一句"})
        self.assertEqual(ctx.exception.code, 400)
        self.assertFalse((self.root / "projects").exists())
        # discard 清理临时
        self.post("discard_uploads", {"ids": [up["id"], "../evil"]})
        self.assertFalse(landed.exists())

    def test_store_upload_streaming_and_failure_cleanup(self):
        data = b"x" * (2 * 1024 * 1024 + 123)  # 跨分块
        up = desktop.store_upload(self.root, "大素材.mov", io.BytesIO(data), len(data))
        landed = self.root / ".desktop_uploads" / up["id"] / "大素材.mov"
        self.assertEqual(landed.stat().st_size, len(data))
        # 数据不完整 → 抛错且不留残片
        with self.assertRaises(ValueError):
            desktop.store_upload(self.root, "坏.mp4", io.BytesIO(b"short"), 9999)
        leftovers = [d.name for d in (self.root / ".desktop_uploads").iterdir()]
        self.assertEqual(leftovers, [up["id"]])

    def test_generate_error_via_http(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("generate", {"dish": "", "date": "2026-12-30",
                                   "pinyin": "", "media": [], "copy": ""})
        self.assertEqual(ctx.exception.code, 400)
        body = json.loads(ctx.exception.read().decode("utf-8"))
        self.assertIn("菜名不能为空", body["error"])


    def test_project_detail_and_save_via_http(self):
        ids = [self.upload(n, b"fake")["id"]
               for n in ("成品.mp4", "下锅.mp4", "特写.mp4")]
        self.post("generate", {"dish": "红烧肉", "date": "2026-12-30",
                               "pinyin": "hongshaorou", "media": ids,
                               "copy": "切块\n下锅", "settings": {}})
        d = self.post("project_detail", {"folder": "2026-12-30_hongshaorou"})
        self.assertEqual(d["dish"], "红烧肉")
        self.assertEqual(len(d["media"]), 3)
        r = self.post("save_project", {
            "folder": d["folder"], "copy": d["copy"],
            "settings": dict(d["settings"], grade_preset="food"),
            "media": [{"existing": m["existing"]} for m in d["media"]]})
        self.assertIn("grade_preset=food", r["instruction"])
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("project_detail", {"folder": "../etc"})
        self.assertEqual(ctx.exception.code, 400)


class TestClientDisconnect(unittest.TestCase):
    """浏览器在回包前断开（WinError 10053 / ConnectionAbortedError）不能冒成 traceback。"""

    def _stub_handler(self):
        with tempfile.TemporaryDirectory() as td:
            server, _ = desktop.make_server(Path(td), 0, token="tok")
            handler_cls = server.RequestHandlerClass
            server.server_close()
        handler = object.__new__(handler_cls)
        handler.send_response = lambda code: None
        handler.send_header = lambda key, value: None
        handler.end_headers = lambda: None
        return handler

    def test_send_swallows_connection_aborted(self):
        class DeadWriter:
            def write(self, data):
                raise ConnectionAbortedError(
                    "[WinError 10053] 你的主机中的软件中止了一个已建立的连接")

        handler = self._stub_handler()
        handler.wfile = DeadWriter()
        handler._send(200, b"{}", "application/json")  # 不得抛异常
        handler._json(200, {"ok": True})

    def test_post_returns_quietly_when_client_drops_mid_body(self):
        class DeadReader:
            def read(self, n=-1):
                raise ConnectionAbortedError("[WinError 10053]")

        handler = self._stub_handler()
        handler._authorized = lambda: True
        handler.path = "/api/hardware"
        handler.headers = {"Content-Length": "10"}
        handler.rfile = DeadReader()
        answered = []
        handler._json = lambda code, data: answered.append(code)
        handler.do_POST()  # 不得抛异常
        self.assertEqual(answered, [], "断开的连接不应再收到 400 回包")

    def test_post_returns_quietly_when_response_write_fails(self):
        handler = self._stub_handler()
        handler._authorized = lambda: True
        handler.path = "/api/hardware"
        handler.headers = {"Content-Length": "2"}
        handler.rfile = io.BytesIO(b"{}")

        def dead_json(code, data):
            raise ConnectionAbortedError("[WinError 10053]")

        handler._json = dead_json
        with mock.patch.object(desktop, "handle_api", return_value={"ok": True}):
            handler.do_POST()  # 不得抛异常

    def test_post_still_reports_real_errors(self):
        handler = self._stub_handler()
        handler._authorized = lambda: True
        handler.path = "/api/hardware"
        handler.headers = {"Content-Length": "2"}
        handler.rfile = io.BytesIO(b"{}")
        answered = []
        handler._json = lambda code, data: answered.append((code, data))
        with mock.patch.object(desktop, "handle_api", side_effect=ValueError("坏参数")):
            handler.do_POST()
        self.assertEqual(answered[0][0], 400)
        self.assertIn("坏参数", answered[0][1]["error"])


class TestEditProject(unittest.TestCase):
    """已有项目恢复/编辑：详情完整、保存设置/文案、素材同步、冻结保护。"""

    def make_project(self, root: Path):
        (root / "templates").mkdir(parents=True, exist_ok=True)
        (root / "templates" / "TASK.template.md").write_text(
            "# 任务\n\n- 菜名：\n- 项目日期：\n", encoding="utf-8")
        src = root / "素材"
        src.mkdir(exist_ok=True)
        media = []
        for name in ("成品展示.mp4", "下锅.mp4", "焖煮.mp4", "特写.mp4"):
            f = src / name
            f.write_bytes(b"fake " + name.encode("utf-8"))
            media.append(f)
        return desktop.generate_project(
            root, "红烧肉", "2026-12-30", "hongshaorou", media,
            "五花肉切块\n下锅煸炒", {"export_mode": "1080", "target_duration_sec": 45})

    def payload(self, detail, **over):
        base = {
            "copy": detail["copy"], "settings": detail["settings"],
            "media": [{"existing": m["existing"]} for m in detail["media"]],
        }
        base.update(over)
        return base

    def test_detail_restores_everything(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.make_project(root)
            d = desktop.project_detail(root, "2026-12-30_hongshaorou")
            self.assertEqual(d["dish"], "红烧肉")
            self.assertEqual(d["pinyin"], "hongshaorou")
            self.assertEqual(d["date"], "2026-12-30")
            self.assertEqual(d["copy"], "五花肉切块\n下锅煸炒")
            self.assertEqual(d["settings"]["export_mode"], "1080")
            self.assertEqual(d["settings"]["target_duration_sec"], 45)
            self.assertEqual([m["existing"] for m in d["media"]],
                             ["01_成品展示.mp4", "02_下锅.mp4", "03_焖煮.mp4", "04_特写.mp4"])
            self.assertEqual([m["role"] for m in d["media"]],
                             ["开头成品", "制作过程", "制作过程", "结尾成品"])
            self.assertTrue(all(m["size"] > 0 for m in d["media"]))

    def test_save_unchanged_keeps_frozen_copy(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            folder = self.make_project(root)
            frozen = ("02_下锅.mp4 | 1.0-3.0 | 五花肉切块\n"
                      "03_焖煮.mp4 | 0.5-2.5 | \n"
                      "03_焖煮.mp4 | 3.0-5.0@1.5 | 下锅煸炒\n")
            (folder / "copy.txt").write_text(frozen, encoding="utf-8")
            data = json.loads((folder / "project.json").read_text(encoding="utf-8"))
            data["plan_mode"] = "rule"
            data["frozen_opening_sec"] = 3
            (folder / "project.json").write_text(
                json.dumps(data, ensure_ascii=False), encoding="utf-8")
            (folder / "output" / "edit_plan.json").write_text("{}", encoding="utf-8")

            d = desktop.project_detail(root, folder.name)
            self.assertEqual(d["copy"], "五花肉切块\n下锅煸炒")  # 只取文案文本
            self.assertEqual(d["plan_mode"], "rule")
            settings = dict(d["settings"], grade_preset="food")
            r = desktop.save_project(root, folder.name,
                                     self.payload(d, settings=settings))
            self.assertFalse(r["copy_changed"])
            self.assertFalse(r["media_changed"])
            # 冻结 copy.txt 原样保留、plan_mode 不切、edit_plan 不删、未知字段保留
            self.assertEqual((folder / "copy.txt").read_text(encoding="utf-8"), frozen)
            saved = json.loads((folder / "project.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["plan_mode"], "rule")
            self.assertEqual(saved["grade_preset"], "food")
            self.assertEqual(saved["frozen_opening_sec"], 3)
            self.assertTrue((folder / "output" / "edit_plan.json").is_file())
            self.assertIn("plan_mode=rule", r["instruction"])
            self.assertIn("每条中间素材至少出现一次，不许漏剪", r["instruction"])

    def make_double_numbered(self, root: Path):
        """存量双编号项目：01_01＿成品展示.mp4 这种修复前落盘的文件名。"""
        folder = self.make_project(root)
        original = folder / "input" / "original"
        doubles = []
        for f in sorted(original.iterdir()):
            num, rest = f.name.split("_", 1)
            double = original / f"{num}_{num}＿{rest}"
            f.rename(double)
            doubles.append(double.name)
        return folder, doubles

    def test_save_normalizes_double_numbering(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            folder, doubles = self.make_double_numbered(root)
            self.assertEqual(doubles[0], "01_01＿成品展示.mp4")
            d = desktop.project_detail(root, folder.name)
            r = desktop.save_project(root, folder.name, self.payload(d))
            names = sorted(p.name for p in (folder / "input" / "original").iterdir())
            self.assertEqual(names, ["01_成品展示.mp4", "02_下锅.mp4",
                                     "03_焖煮.mp4", "04_特写.mp4"])
            # 纯规范化不算素材变更、不切 model、文案不动
            self.assertFalse(r["media_changed"])
            self.assertFalse(r["copy_changed"])
            self.assertEqual(r["media_renamed"]["01_01＿成品展示.mp4"],
                             "01_成品展示.mp4")
            saved = json.loads((folder / "project.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["plan_mode"], "model")
            self.assertEqual((folder / "copy.txt").read_text(encoding="utf-8"),
                             "五花肉切块\n下锅煸炒\n")
            self.assertEqual([m["existing"] for m in r["detail"]["media"]], names)

    def test_save_normalize_syncs_frozen_references(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            folder, doubles = self.make_double_numbered(root)
            frozen = (f"{doubles[1]} | 1.0-3.0 | 五花肉切块\n"
                      f"{doubles[2]} | 0.5-2.5 | \n"
                      f"{doubles[2]} | 3.0-5.0@1.5 | 下锅煸炒\n")
            (folder / "copy.txt").write_text(frozen, encoding="utf-8")
            data = json.loads((folder / "project.json").read_text(encoding="utf-8"))
            data["plan_mode"] = "rule"
            data["frozen_sources"] = doubles
            (folder / "project.json").write_text(
                json.dumps(data, ensure_ascii=False), encoding="utf-8")
            plan = {"clips": [{"source": name, "start": 0, "end": 2}
                              for name in doubles]}
            (folder / "output" / "edit_plan.json").write_text(
                json.dumps(plan, ensure_ascii=False), encoding="utf-8")

            d = desktop.project_detail(root, folder.name)
            r = desktop.save_project(root, folder.name, self.payload(d))
            names = ["01_成品展示.mp4", "02_下锅.mp4", "03_焖煮.mp4", "04_特写.mp4"]
            self.assertEqual(
                sorted(p.name for p in (folder / "input" / "original").iterdir()),
                names)
            self.assertFalse(r["media_changed"])
            self.assertFalse(r["copy_changed"])
            # 冻结 copy 引用同步、区间文案原样；edit_plan source 同步且不删
            self.assertEqual((folder / "copy.txt").read_text(encoding="utf-8"),
                             "02_下锅.mp4 | 1.0-3.0 | 五花肉切块\n"
                             "03_焖煮.mp4 | 0.5-2.5 | \n"
                             "03_焖煮.mp4 | 3.0-5.0@1.5 | 下锅煸炒\n")
            saved_plan = json.loads(
                (folder / "output" / "edit_plan.json").read_text(encoding="utf-8"))
            self.assertEqual([c["source"] for c in saved_plan["clips"]], names)
            # 不切 model，frozen_sources 同步
            saved = json.loads((folder / "project.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["plan_mode"], "rule")
            self.assertEqual(saved["frozen_sources"], names)
            self.assertIn("plan_mode=rule", r["instruction"])

    def test_save_copy_change_switches_to_model(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            folder = self.make_project(root)
            data = json.loads((folder / "project.json").read_text(encoding="utf-8"))
            data["plan_mode"] = "rule"
            (folder / "project.json").write_text(
                json.dumps(data, ensure_ascii=False), encoding="utf-8")
            (folder / "output" / "edit_plan.json").write_text("{}", encoding="utf-8")
            d = desktop.project_detail(root, folder.name)
            r = desktop.save_project(root, folder.name, self.payload(
                d, copy="五花肉切块\n冰糖炒糖色\n下锅煸炒",
                dish="改名", pinyin="gaiming", date="2027-01-01"))
            self.assertTrue(r["copy_changed"])
            self.assertEqual((folder / "copy.txt").read_text(encoding="utf-8"),
                             "五花肉切块\n冰糖炒糖色\n下锅煸炒\n")
            saved = json.loads((folder / "project.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["plan_mode"], "model")
            self.assertFalse((folder / "output" / "edit_plan.json").exists())
            # 锁定字段不被 payload 改掉
            self.assertEqual(saved["dish"], "红烧肉")
            self.assertEqual(saved["date"], "2026-12-30")
            self.assertIn("plan_mode=model", r["instruction"])
            self.assertIn("共 3 句", r["instruction"])

    def test_save_media_add_remove_renumber(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            folder = self.make_project(root)
            d = desktop.project_detail(root, folder.name)
            up = desktop.store_upload(root, "收汁.mp4", io.BytesIO(b"new clip"), 8)
            items = ([{"existing": d["media"][0]["existing"]},
                      {"existing": d["media"][2]["existing"]},
                      {"id": up["id"]},
                      {"existing": d["media"][3]["existing"]}])
            r = desktop.save_project(root, folder.name, self.payload(d, media=items))
            self.assertTrue(r["media_changed"])
            names = sorted(p.name for p in (folder / "input" / "original").iterdir())
            self.assertEqual(names, ["01_成品展示.mp4", "02_焖煮.mp4",
                                     "03_收汁.mp4", "04_特写.mp4"])
            # 被删副本没了、临时上传清理、内容对得上
            self.assertEqual((folder / "input" / "original" / "03_收汁.mp4").read_bytes(),
                             b"new clip")
            self.assertFalse((root / ".desktop_uploads" / up["id"]).exists())
            self.assertEqual([m["existing"] for m in r["detail"]["media"]], names)

    def test_traversal_and_bad_media_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            folder = self.make_project(root)
            for bad in ("../2026-12-30_hongshaorou", "..", "a/b", "a\\b", ".hidden", ""):
                with self.subTest(bad=bad):
                    with self.assertRaises(ValueError):
                        desktop.project_detail(root, bad)
            with self.assertRaises(ValueError):
                desktop.project_detail(root, "2026-01-01_nope")
            d = desktop.project_detail(root, folder.name)
            items = [{"existing": "../copy.txt"}] + self.payload(d)["media"][1:]
            with self.assertRaises(ValueError):
                desktop.save_project(root, folder.name, self.payload(d, media=items))
            # 校验失败不动原素材
            names = sorted(p.name for p in (folder / "input" / "original").iterdir())
            self.assertEqual(len(names), 4)
            with self.assertRaises(ValueError):  # 素材 < 3
                desktop.save_project(root, folder.name,
                                     self.payload(d, media=items[:2]))

    def test_probe_summary_full_params(self):
        import shutil as _sh
        import subprocess as _sp
        ffmpeg = _sh.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("no ffmpeg")
        with tempfile.TemporaryDirectory() as td:
            clip = Path(td) / "clip.mp4"
            _sp.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f",
                     "lavfi", "-i", "testsrc2=size=720x1280:rate=30:duration=2",
                     "-c:v", "libx264", "-b:v", "4M", str(clip)],
                    check=True, timeout=60)
            summary = desktop.probe_summary(clip)
            self.assertIn("720×1280", summary)
            self.assertIn("30fps", summary)
            self.assertIn("Mbps", summary)
            self.assertIn("H.264", summary)

    def test_hardware_detect_cached(self):
        desktop._hardware_cache = None
        try:
            hw = desktop.detect_hardware()
            self.assertTrue(hw["cpu"])
            self.assertIn("encoder_label", hw)
            self.assertIs(desktop.detect_hardware(), hw)  # 缓存
            self.assertIn("hwInfo", desktop.PAGE_HTML)
            self.assertIn('api("hardware")', desktop.PAGE_HTML)
        finally:
            desktop._hardware_cache = None

    def test_hide_restore_projects_display_only(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            a = self.make_project(root)
            import shutil as _sh
            b = root / "projects" / "2026-12-31_test2"
            _sh.copytree(a, b)
            # 旧版回收站迁移：移回 projects 并隐藏
            trash = root / "projects" / "_已删除" / "2026-12-29_old__20261230-160000"
            _sh.copytree(a, trash)
            visible, hidden = desktop._project_lists(root)
            self.assertEqual({p["folder"] for p in visible}, {a.name, b.name})
            self.assertEqual([p["folder"] for p in hidden], ["2026-12-29_old"])
            self.assertTrue((root / "projects" / "2026-12-29_old").is_dir())
            self.assertFalse((root / "projects" / "_已删除").exists())
            # 隐藏只影响展示，文件夹不动
            r = desktop.hide_project(root, a.name)
            self.assertTrue(a.is_dir())
            self.assertEqual([p["folder"] for p in r["projects"]], [b.name])
            self.assertEqual(len(r["hidden_projects"]), 2)
            # 一键清除展示
            r = desktop.clear_projects(root)
            self.assertEqual(r["projects"], [])
            self.assertEqual(len(r["hidden_projects"]), 3)
            self.assertTrue(b.is_dir())
            # 恢复单个 + 全部恢复
            r = desktop.restore_project(root, a.name)
            self.assertEqual([p["folder"] for p in r["projects"]], [a.name])
            r = desktop.restore_all_projects(root)
            self.assertEqual(len(r["projects"]), 3)
            self.assertEqual(r["hidden_projects"], [])
            # 手动删文件夹后隐藏记录自动清理
            desktop.hide_project(root, a.name)
            _sh.rmtree(a)
            visible, hidden = desktop._project_lists(root)
            self.assertNotIn(a.name, [p["folder"] for p in hidden])
            with self.assertRaises(ValueError):
                desktop.hide_project(root, "../etc")
            for needle in ("hideProject", "restoreProject", "一键清除",
                           "已隐藏", "移除展示", "恢复展示"):
                self.assertIn(needle, desktop.PAGE_HTML)
            self.assertNotIn("重新生成指令</button>", desktop.PAGE_HTML)

    def test_duration_default30_custom_clamped(self):
        self.assertEqual(desktop.DEFAULT_SETTINGS["target_duration_sec"], 30)
        self.assertEqual(desktop.normalize_settings({})["target_duration_sec"], 30)
        self.assertEqual(
            desktop.normalize_settings({"target_duration_sec": 100})
            ["target_duration_sec"], 100)
        self.assertEqual(
            desktop.normalize_settings({"target_duration_sec": 999})
            ["target_duration_sec"], 180)
        self.assertEqual(
            desktop.normalize_settings({"target_duration_sec": 3})
            ["target_duration_sec"], 10)
        self.assertIn(30, desktop.DURATIONS)
        self.assertIn(120, desktop.DURATIONS)
        self.assertIn('type="number" id="target_duration_sec"',
                      desktop.PAGE_HTML)
        self.assertIn("durationPresets", desktop.PAGE_HTML)

    def test_save_media_blocked_after_pipeline_started(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            folder = self.make_project(root)
            d = desktop.project_detail(root, folder.name)
            media = [{"existing": m["existing"]} for m in d["media"]]
            media[0], media[1] = media[1], media[0]
            (folder / "work" / "state.json").write_text(json.dumps(
                {"stages": {"ENV": {"status": "PASSED"}}}), encoding="utf-8")
            before = sorted(p.name for p in (folder / "input" / "original").iterdir())
            with self.assertRaises(ValueError) as ctx:
                desktop.save_project(root, folder.name, self.payload(d, media=media))
            self.assertIn("冻结", str(ctx.exception))
            after = sorted(p.name for p in (folder / "input" / "original").iterdir())
            self.assertEqual(before, after)

    def test_page_escapes_folder_in_onclick(self):
        self.assertIn("function escJs(s)", desktop.PAGE_HTML)
        self.assertIn("loadProject('${escJs(p.folder)}')", desktop.PAGE_HTML)
        self.assertNotIn("loadProject('${p.folder}')", desktop.PAGE_HTML)

    def test_page_edit_ui(self):
        for needle in ("loadProject", "project_detail", "save_project",
                       "保存修改并生成指令", "新建菜品", "编辑：",
                       "菜名/拼音/日期已锁定", "切回模型选镜"):
            self.assertIn(needle, desktop.PAGE_HTML)

    def test_sync_project_media_removes_collision_on_windows(self):
        """Regression: removing 01_a.mp4 while moving 02_a.mp4 into slot 1
        (also named 01_a.mp4) must not raise FileExistsError on Windows."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            folder = root / "projects" / "2026-12-30_collision"
            orig = folder / "input" / "original"
            orig.mkdir(parents=True)
            (orig / "01_a.mp4").write_bytes(b"old-first")
            (orig / "02_a.mp4").write_bytes(b"keep-second")
            (orig / "03_b.mp4").write_bytes(b"keep-third")
            (orig / "04_c.mp4").write_bytes(b"keep-fourth")

            changed, _ = desktop._sync_project_media(
                folder,
                [{"existing": "02_a.mp4"}, {"existing": "03_b.mp4"}, {"existing": "04_c.mp4"}],
                root,
            )
            self.assertTrue(changed)
            self.assertEqual(
                sorted(p.name for p in orig.iterdir()),
                ["01_a.mp4", "02_b.mp4", "03_c.mp4"],
            )
            self.assertEqual((orig / "01_a.mp4").read_bytes(), b"keep-second")

    def test_save_project_invalidates_state_on_copy_change(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            folder = self.make_project(root)
            d = desktop.project_detail(root, folder.name)
            state_path = folder / "work" / "state.json"
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(json.dumps({
                "project": folder.name,
                "stages": {
                    "ENV": {"status": "PASSED"},
                    "MEDIA": {"status": "PASSED"},
                    "FRAMES": {"status": "PASSED"},
                    "ANALYSIS": {"status": "PASSED"},
                    "PLAN": {"status": "PASSED"},
                    "SUBTITLES": {"status": "PASSED"},
                    "RENDER": {"status": "PASSED"},
                    "QC": {"status": "PASSED"},
                    "DELIVER": {"status": "PASSED"},
                },
            }), encoding="utf-8")
            desktop.save_project(
                root, folder.name, self.payload(d, copy="修改后的新文案"),
            )
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["stages"]["ANALYSIS"]["status"], "PENDING")
            self.assertEqual(state["stages"]["DELIVER"]["status"], "PENDING")


class TestQuickCut(unittest.TestCase):
    """一键快剪：不要文案、1 条素材起、产物叫 quick_cut*.mp4 不冒充 final。"""

    def make_root(self, tmp: Path) -> Path:
        (tmp / "templates").mkdir(parents=True)
        (tmp / "templates" / "TASK.template.md").write_text(
            "# 本菜品特化任务\n\n- 菜名：\n- 项目日期：\n- 固定文案：copy.txt\n",
            encoding="utf-8",
        )
        (tmp / "projects").mkdir()
        return tmp

    def make_media(self, tmp: Path, names: list[str]) -> list[Path]:
        media_dir = tmp / "素材"
        media_dir.mkdir(exist_ok=True)
        files = []
        for name in names:
            path = media_dir / name
            path.write_bytes(b"fake mp4, not a real video")
            files.append(path)
        return files

    def test_validate_inputs_quick_cut_relaxes_copy_and_media(self):
        media = ["a.mp4"]
        errs = desktop.validate_inputs("红烧肉", "2026-12-31", "hongshaorou",
                                       media, "", quick_cut=True)
        self.assertFalse(any("文案" in e for e in errs), errs)
        self.assertFalse(any("至少要 3 个" in e for e in errs), errs)
        # 正式项目仍要求 3 条素材，但字幕可空（不再强制文案）
        errs = desktop.validate_inputs("红烧肉", "2026-12-31", "hongshaorou",
                                       media, "", quick_cut=False)
        self.assertTrue(any("至少要 3 个" in e for e in errs), errs)
        self.assertFalse(any("文案" in e for e in errs), errs)

    def test_generate_quick_project_writes_marker_and_no_copy(self):
        with tempfile.TemporaryDirectory() as td:
            root = self.make_root(Path(td))
            media = self.make_media(root, ["成品.mp4"])
            folder = desktop.generate_project(
                root, "快剪菜", "2026-12-31", "kuaijian", media, "",
                {"grade_preset": "food"}, quick_cut=True)
            copy_text = (folder / "copy.txt").read_text(encoding="utf-8")
            self.assertTrue(all(line.startswith("#") or not line.strip()
                                for line in copy_text.splitlines()), copy_text)
            data = json.loads((folder / "project.json").read_text(encoding="utf-8"))
            self.assertTrue(data["quick_cut"])
            self.assertFalse(data["subtitle_enabled"])
            self.assertEqual(data["grade_preset"], "food")

    def test_normal_project_has_no_quick_cut_key(self):
        data = desktop.build_project_json("红烧肉", "2026-12-31", None)
        self.assertNotIn("quick_cut", data)
        self.assertTrue(data["subtitle_enabled"])

    def test_quick_cut_rejects_bad_arguments(self):
        with tempfile.TemporaryDirectory() as td:
            root = self.make_root(Path(td))
            media = self.make_media(root, ["成品.mp4"])
            folder = desktop.generate_project(
                root, "快剪菜", "2026-12-31", "kuaijian", media, "",
                None, quick_cut=True)
            with self.assertRaises(ValueError):
                desktop.start_quick_cut(root, folder.name, preset="nope")
            with self.assertRaises(ValueError):
                desktop.start_quick_cut(root, folder.name, mode="8k")
            with self.assertRaises(ValueError):
                desktop.start_quick_cut(root, folder.name, audio="loud")
            with self.assertRaises(ValueError):
                desktop.start_quick_cut(root, "../escape")
            with self.assertRaises(ValueError):
                desktop.quick_cut_status(root, "no-such-job")

    def test_quick_cut_api_rejects_unknown_folder(self):
        with tempfile.TemporaryDirectory() as td:
            root = self.make_root(Path(td))
            with self.assertRaises(ValueError):
                desktop.handle_api(root, "quick_cut", {"folder": "不存在"})
            with self.assertRaises(ValueError):
                desktop.handle_api(root, "quick_cut_status", {"job_id": "x"})

    def test_page_has_quick_cut_entry(self):
        self.assertIn("只拼接 + 调色", desktop.PAGE_HTML)
        self.assertIn("quickCutProject", desktop.PAGE_HTML)
        self.assertIn("quick_cut_status", desktop.PAGE_HTML)


if __name__ == "__main__":
    unittest.main()

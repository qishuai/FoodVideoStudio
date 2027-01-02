#!/usr/bin/env python3
# FVS_DESKTOP_GUI
"""FoodVideoStudio 桌面端（本地网页界面，零第三方依赖）。

用户电脑无 PATH Python、WorkBuddy 自带 Python 无 tkinter，故不用 GUI 库：
用标准库 http.server 在 127.0.0.1 起服务并自动打开浏览器，页面完成
建项目/编号素材/写文案/生成 WorkBuddy 指令。核心逻辑写成可独立 import
的函数，只有 ``if __name__ == "__main__"`` 时才起服务，便于单元测试。

用法：双击 启动桌面端.bat，或 python 桌面端.py
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import secrets
import threading
import time
import unicodedata
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote
from datetime import date
from pathlib import Path
from typing import Any, Iterable, Sequence

ROOT = Path(__file__).resolve().parent
STATE_FILENAME = ".desktop_state.json"


def _safety_module():
    """Lazy import of scripts/fvs_safety.py (V2 material/fingerprint/delivery checks)."""
    scripts_dir = ROOT / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import fvs_safety  # type: ignore

    return fvs_safety


def _quick_cut_module():
    """Lazy import of scripts/quick_cut.py (一键快剪：拼接 + 调色 + 导出)."""
    scripts_dir = ROOT / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import quick_cut  # type: ignore

    return quick_cut

PLATFORMS = ["小红书", "抖音", "快手", "B站", "YouTube"]
DURATIONS = [15, 30, 45, 60, 75, 90, 120]  # 预设，可自定义 10-180

AUDIO_LABELS = {"retain": "保留原声", "muted": "静音（删除音频流）"}
EXPORT_LABELS = {
    "dual": "双版 4K+1080",
    "1080": "只 1080 平台版",
    "4k": "只 4K 母版",
}
GRADE_LABELS = {"off": "关（不调色）", "food": "美食轻预设", "light": "清淡减弱"}
SUBTITLE_SIZE_LABELS = {"large": "大", "medium": "中", "small": "小"}

DEFAULT_SETTINGS: dict[str, Any] = {
    "audio_mode": "retain",
    "export_mode": "dual",
    "grade_preset": "off",
    "target_duration_sec": 30,
    "subtitle_enabled": True,
    "subtitle_size": "medium",
    "title_text": "",
    "allow_skip_sources": False,
    "platforms": list(PLATFORMS),
}

# ---------------------------------------------------------------------------
# 手动拼音（文件夹名片段）：用户明确要求不自动生成，必须手动填写。
# 只允许小写字母、数字、下划线；菜名与拼音互不联动。
# ---------------------------------------------------------------------------
PINYIN_RE = re.compile(r"^[a-z0-9_]+$")


def pinyin_error(pinyin: str) -> str:
    """手动拼音校验：合法返回空串，否则返回给用户看的提示。"""
    value = (pinyin or "").strip()
    if not value:
        return "请填写拼音"
    if not PINYIN_RE.fullmatch(value) or not any(ch.isalnum() for ch in value):
        return "拼音只能用小写字母、数字和下划线"
    return ""


def sanitize_slug(slug: str) -> str:
    """把手动拼音清成安全的文件夹名片段（小写；非法字符转下划线）。"""
    slug = re.sub(r"[^a-z0-9_]+", "_", (slug or "").strip().lower())
    slug = re.sub(r"_+", "_", slug).strip("._ ")
    return slug[:60].strip("._ ")


def folder_name(date_str: str, pinyin: str) -> str:
    return f"{date_str}_{sanitize_slug(pinyin)}"


# ---------------------------------------------------------------------------
# 设置规范化 / project.json
# ---------------------------------------------------------------------------

def normalize_settings(raw: dict[str, Any] | None) -> dict[str, Any]:
    """把任意来源的设置 dict 规范化为合法值（非法值回落默认）。"""
    raw = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULT_SETTINGS)
    out["platforms"] = list(PLATFORMS)

    if raw.get("audio_mode") in AUDIO_LABELS:
        out["audio_mode"] = raw["audio_mode"]
    if raw.get("export_mode") in EXPORT_LABELS:
        out["export_mode"] = raw["export_mode"]
    if raw.get("grade_preset") in GRADE_LABELS:
        out["grade_preset"] = raw["grade_preset"]
    if raw.get("subtitle_size") in SUBTITLE_SIZE_LABELS:
        out["subtitle_size"] = raw["subtitle_size"]
    if isinstance(raw.get("subtitle_enabled"), bool):
        out["subtitle_enabled"] = raw["subtitle_enabled"]
    if isinstance(raw.get("allow_skip_sources"), bool):
        out["allow_skip_sources"] = raw["allow_skip_sources"]

    duration = raw.get("target_duration_sec")
    if isinstance(duration, (int, float)) and not isinstance(duration, bool) and duration > 0:
        duration = min(max(float(duration), 10.0), 180.0)
        out["target_duration_sec"] = int(duration) if duration.is_integer() else duration

    if isinstance(raw.get("title_text"), str):
        out["title_text"] = raw["title_text"].strip()

    platforms = raw.get("platforms")
    if isinstance(platforms, list):
        out["platforms"] = [p for p in PLATFORMS if p in platforms]
    return out


def build_project_json(dish: str, date_str: str, settings: dict[str, Any] | None,
                       quick_cut: bool = False) -> dict[str, Any]:
    s = normalize_settings(settings)
    data: dict[str, Any] = {
        "dish": dish.strip(),
        "date": date_str,
        "audio_mode": s["audio_mode"],
        "plan_mode": "model",
        "target_duration_sec": s["target_duration_sec"],
        "export_mode": s["export_mode"],
        "grade_preset": s["grade_preset"],
        "subtitle_enabled": s["subtitle_enabled"],
        "subtitle_size": s["subtitle_size"],
        "title_text": s["title_text"],
        "allow_skip_sources": s["allow_skip_sources"],
        "platforms": s["platforms"],
        "allow_failed_media": [],
    }
    # 快剪项目只写标记，不改其他字段：九阶段流水线读到它也不会误当成正式交付。
    if quick_cut:
        data["quick_cut"] = True
        # 快剪不烧字幕：强制关掉，避免 project.json 留下自相矛盾的设置
        data["subtitle_enabled"] = False
    return data


def copy_lines(copy_text: str | Iterable[str] | None) -> list[str]:
    """文案 → 非空行列表（一行一句，去首尾空白）。"""
    if copy_text is None:
        return []
    lines = copy_text.splitlines() if isinstance(copy_text, str) else list(copy_text)
    return [str(line).strip() for line in lines if str(line).strip()]


def media_role(index: int, total: int) -> str:
    if total <= 0:
        return ""
    if index == 0:
        return "开头成品"
    if index == total - 1:
        return "结尾成品"
    return "制作过程"


# ---------------------------------------------------------------------------
# 给 WorkBuddy 的指令文本
# ---------------------------------------------------------------------------

def build_instruction(
    project_path: str | Path,
    dish: str,
    settings: dict[str, Any] | None = None,
    copy_count: int | None = None,
    cover_exists: bool = False,
    plan_mode: str = "model",
) -> str:
    s = normalize_settings(settings)
    path = Path(project_path)
    duration = s["target_duration_sec"]
    duration_text = f"{duration:g} 秒" if isinstance(duration, float) else f"{duration} 秒"

    if s["export_mode"] == "dual":
        export_text = (
            "双版 dual：output/final_4k.mp4（2160×3840 4K 母版）+ "
            "output/final.mp4（1080×1920 平台版），两版都要交付"
        )
        deliver_text = (
            "双版交付：final_4k.mp4 传抖音/小红书/B站/YouTube，"
            "final.mp4 传快手/存档；不要只交一版"
        )
    elif s["export_mode"] == "1080":
        export_text = "只 1080 平台版：只交付 output/final.mp4（1080×1920），不要生成假 4K"
        deliver_text = "只交付 final.mp4（1080×1920），不要生成或冒充 final_4k.mp4"
    else:
        export_text = "只 4K 母版：只交付 output/final_4k.mp4（2160×3840），不要降出 1080 版"
        deliver_text = "只交付 final_4k.mp4（2160×3840），不要额外生成 final.mp4"

    # copy_count=None 是「未知」（旧调用/测试），按有文案处理；0 才是明确不要字幕
    no_copy = copy_count is not None and copy_count == 0
    if no_copy:
        subtitle_text = "无（copy.txt 没有文案，成片不带字幕）"
    elif s["subtitle_enabled"]:
        subtitle_text = f"开，字号{SUBTITLE_SIZE_LABELS[s['subtitle_size']]}（subtitle_size={s['subtitle_size']}）"
    else:
        subtitle_text = "关（subtitle_enabled=false，不烧字幕，但 copy.txt 文案仍固定不可改）"

    platforms = s["platforms"]
    platforms_text = "、".join(platforms) if platforms else "（未勾选，先问我再定）"
    title_text = s["title_text"] or "（无，不加开头标题字）"
    cover_line = (
        "封面帧已截好：output/cover.jpg（首素材 1 秒处），发布时可用作封面。\n"
        if cover_exists else ""
    )

    allow_skip = bool(s.get("allow_skip_sources"))
    skip_text = (
        "允许整条丢弃拍得不好的中间素材（allow_skip_sources=true），"
        "但开头仍必须是第一个素材、结尾仍必须是最后一个素材、中间仍按编号顺序；"
        if allow_skip else
        "每条中间素材至少出现一次，不许漏剪；"
    )
    # 字幕可空：有文案才要求逐字对齐，没有文案就一个 subtitle_text 都不许写。
    if not no_copy:
        subtitle_guard = "字幕文案与 copy.txt 逐字一致且顺序相同"
        evidence_text = (
            "ANALYSIS 阶段要在 visual_analysis.json 里逐句写明每句文案对齐的是"
            "哪个素材的什么动作、在第几秒，写不出依据就不要硬对齐。")
    else:
        subtitle_guard = "任何 clip 都不许写 subtitle_text（本项目不要字幕）"
        evidence_text = (
            "ANALYSIS 阶段要在 visual_analysis.json 里逐镜头写明看到了什么动作、"
            "在第几秒，这是你选镜的依据；看不见的操作不要写。")
    if plan_mode == "rule":
        plan_text = (
            "选镜已冻结 plan_mode=rule：copy.txt 里已带每句文案的素材区间，"
            "按冻结区间精确复现，不要重新选镜、不要改区间；"
            f"{skip_text}"
            f"成片总时长必须接近目标{duration_text}（±2 秒内）。模式不许你自己切换。"
        )
    else:
        plan_text = (
            "选镜模式 plan_mode=model：你看抽帧挑镜头，"
            "必须守护栏（开头=第一个素材、结尾=最后一个素材、中间按编号顺序、"
            f"{skip_text}每段 0.8-3.5 秒、{subtitle_guard}）；"
            f"成片总时长必须接近目标{duration_text}（±2 秒内），"
            f"同一素材可以拆成多段凑时长；{evidence_text}"
            "PLAN 通过后系统会自动把时间冻结回写 copy.txt 并切到 rule，模式不许你自己切换。"
        )
    if not no_copy:
        copy_line = (
            f"文案固定不可改：copy.txt {f'共 {copy_count} 句，' if copy_count else ''}一行一句，是用户写死的固定文案，"
            f"模型不得改字、增删或自创字幕。{plan_text}\n"
        )
    else:
        copy_line = (
            "本项目不要字幕：copy.txt 没有文案，模型只按画面挑镜头，"
            "edit_plan.json 里任何 clip 都不许写 subtitle_text（写了会被门禁判不合格）。"
            f"{plan_text}\n"
        )
    return (
        f"请处理 FoodVideoStudio 项目：{path}\n"
        f"菜名：{dish}\n"
        f"项目目录：projects/{path.name}（只处理这一个项目，不要混用其他项目素材，"
        f"不要修改 input/original/ 里的原始视频）\n"
        f"\n"
        f"先读取根目录 AGENTS.md、WORKFLOW.md、SUBTITLE_GUIDE.md 和 README.md，"
        f"再运行 python scripts/doctor.py 确认环境，然后检查本项目的 project.json、"
        f"TASK.md、copy.txt 和 input/original/。\n"
        f"\n"
        f"{copy_line}"
        f"\n"
        f"本次设置（以 project.json 为准，不要自行更改）：\n"
        f"- 声音：{AUDIO_LABELS[s['audio_mode']]}（audio_mode={s['audio_mode']}）\n"
        f"- 分辨率/导出：{export_text}（export_mode={s['export_mode']}）\n"
        f"- 调色：{GRADE_LABELS[s['grade_preset']]}（grade_preset={s['grade_preset']}）\n"
        f"- 目标时长：{duration_text}（target_duration_sec={duration}）\n"
        f"- 字幕：{subtitle_text}\n"
        f"- 允许丢弃素材：{'是' if allow_skip else '否'}（allow_skip_sources={str(allow_skip).lower()}）\n"
        f"- 开头标题字：{title_text}\n"
        f"- 发布平台：{platforms_text}\n"
        f"{cover_line}"
        f"\n"
        f"按全程九阶段执行：ENV → MEDIA → FRAMES → ANALYSIS → PLAN → SUBTITLES → "
        f"RENDER → QC → DELIVER。每阶段写实际产物和结果，不能只改状态；"
        f"QC 阶段生成 work/qc_frames/ 后必须实际查看画面（开头成品、字幕可读不遮挡、"
        f"结尾特写、无黑屏拉伸），把签核写进 work/visual_qc_review.json 再重跑 QC；"
        f"无法验证的项目写 NOT_VERIFIED，不要伪报 PASS；失败最多自动修复 3 轮，"
        f"仍失败就停下说明原因。\n"
        f"\n"
        f"人工确认：如果项目里已经存在 work/shot_plan.locked.json，说明用户已在桌面端"
        f"人工确认并锁定了镜头——不要改写 output/edit_plan.json，直接跑 PLAN 冻结即可"
        f"（PLAN 会校验锁定哈希和候选指纹）；要改回模型选镜必须由用户先在桌面端点「解除人工锁定」。\n"
        f"\n"
        f"交付说明：{deliver_text}。只有 QC 通过才能发布成片，"
        f"不要把旧成片当新成片；完成后报告成片路径、QC 结果和未验证项。\n"
        f"平台上传提醒：优先用网页端上传（画质更稳）；抖音可用网页端定时发布；"
        f"小红书用小红书网页端上传；4K 版传抖音/小红书/B站/YouTube，"
        f"1080 版传快手/存档。本次勾选平台：{platforms_text}，交付时按勾选平台逐个提醒我上传。\n"
    )


# ---------------------------------------------------------------------------
# ffmpeg/ffprobe 定位与素材体检
# ---------------------------------------------------------------------------

_COMMON_TOOL_DIRS = [
    r"C:\Program Files\ffmpeg\bin",
    r"D:\Program Files\ffmpeg\bin",
    r"C:\ffmpeg\bin",
    r"D:\ffmpeg\bin",
    r"C:\ProgramData\chocolatey\bin",
    r"D:\ProgramData\chocolatey\bin",
]


def find_tool(name: str) -> str | None:
    """定位 ffmpeg/ffprobe：环境变量 → PATH → 常见目录/WinGet → 同目录兄弟工具。

    优先复用 scripts/fvs_common.find_tool（与流水线一致），失败时用本文件
    内置的等价查找，保证桌面端单独 import 时也能工作。
    """
    try:
        scripts_dir = ROOT / "scripts"
        if (scripts_dir / "fvs_common.py").is_file():
            if str(scripts_dir) not in sys.path:
                sys.path.insert(0, str(scripts_dir))
            import fvs_common  # type: ignore

            found = fvs_common.find_tool(name)
            if found:
                return found
    except Exception:
        pass

    env_var = {"ffmpeg": "FVS_FFMPEG", "ffprobe": "FVS_FFPROBE"}.get(name)
    if env_var:
        candidate = os.environ.get(env_var, "").strip()
        if candidate and Path(candidate).exists():
            return candidate
    found = shutil.which(name)
    if found:
        return found
    exe = name + (".exe" if os.name == "nt" else "")
    search_dirs = list(_COMMON_TOOL_DIRS)
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    if local_app_data:
        search_dirs.append(str(Path(local_app_data) / "FoodVideoStudio" / "ffmpeg" / "bin"))
        search_dirs.append(str(Path(local_app_data) / "Microsoft" / "WinGet" / "Links"))
        winget_pkgs = Path(local_app_data) / "Microsoft" / "WinGet" / "Packages"
        if winget_pkgs.exists():
            search_dirs.extend(str(d) for d in winget_pkgs.glob("*FFmpeg*/**/bin") if d.is_dir())
    user_profile = os.environ.get("USERPROFILE", "")
    if user_profile:
        search_dirs.append(str(Path(user_profile) / "scoop" / "shims"))
    for directory in search_dirs:
        candidate = Path(directory) / exe
        if candidate.exists():
            return str(candidate)
    sibling = {"ffmpeg": "ffprobe", "ffprobe": "ffmpeg"}.get(name)
    if sibling:
        sibling_path = shutil.which(sibling)
        if sibling_path:
            candidate = Path(sibling_path).parent / exe
            if candidate.exists():
                return str(candidate)
    return None


def probe_media(path: str | Path, timeout: float = 10.0) -> tuple[dict[str, Any] | None, str]:
    """素材体检：返回 (信息 dict 或 None, 警告文本)。

    探不到（无 ffprobe / 文件损坏 / 超时）不抛异常，警告文本说明原因，
    调用方不应因此阻塞生成项目。
    """
    p = Path(path)
    if not p.is_file():
        return None, "⚠ 文件不存在"
    ffprobe = find_tool("ffprobe")
    if not ffprobe:
        return None, "⚠ 未找到 ffprobe，未体检"
    cmd = [
        ffprobe, "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(p),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None, "⚠ 体检超时/失败，未确认"
    if res.returncode != 0:
        return None, "⚠ ffprobe 读不了（可能损坏或不是视频）"
    try:
        data = json.loads(res.stdout)
    except (json.JSONDecodeError, TypeError):
        return None, "⚠ 体检结果异常，未确认"

    video = next(
        (s for s in data.get("streams", []) if s.get("codec_type") == "video"), None
    )
    if not video:
        return None, "⚠ 没有视频流"
    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    # 旋转元数据：90/270 度时宽高互换看竖屏
    rotation = 0
    for side in video.get("side_data_list") or []:
        if isinstance(side, dict) and side.get("rotation") is not None:
            try:
                rotation = abs(int(side["rotation"])) % 360
            except (TypeError, ValueError):
                rotation = 0
    if rotation in (90, 270):
        width, height = height, width
    try:
        duration = float((data.get("format") or {}).get("duration") or video.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0

    warnings: list[str] = []
    if width and height and width > height:
        warnings.append("横屏（建议竖屏 9:16）")
    if duration and duration < 1.0:
        warnings.append(f"时长太短（{duration:.1f} 秒）")
    if duration > 180:
        warnings.append(f"时长很长（{duration:.0f} 秒）")
    if not duration:
        warnings.append("时长未知")
    fps = 0.0
    for key in ("avg_frame_rate", "r_frame_rate"):
        raw = str(video.get(key) or "")
        if "/" in raw:
            num, _, den = raw.partition("/")
            try:
                if float(den):
                    fps = float(num) / float(den)
                    break
            except ValueError:
                pass
    fmt = data.get("format") or {}
    try:
        bit_rate = int(fmt.get("bit_rate") or video.get("bit_rate") or 0)
    except (TypeError, ValueError):
        bit_rate = 0
    if not bit_rate and duration > 0:
        try:
            bit_rate = int(int(fmt.get("size") or 0) * 8 / duration)
        except (TypeError, ValueError):
            bit_rate = 0
    transfer = str(video.get("color_transfer") or "")
    info = {
        "width": width, "height": height, "duration": duration,
        "fps": fps, "bit_rate": bit_rate,
        "codec": str(video.get("codec_name") or ""),
        "hdr": transfer in ("smpte2084", "arib-std-b67"),
    }
    return info, ("⚠ " + "；".join(warnings)) if warnings else ""


def probe_summary(path: str | Path) -> str:
    """一行参数摘要，如 '2160×3840 · 30fps · 48.2 Mbps · 12.5 秒 · HEVC · HDR'。"""
    info, warning = probe_media(path)
    if info is None:
        return warning
    parts = [f"{info['width']}×{info['height']}"]
    if info.get("fps"):
        parts.append(f"{info['fps']:.0f}fps")
    if info.get("bit_rate"):
        parts.append(f"{info['bit_rate'] / 1_000_000:.1f} Mbps")
    parts.append(f"{info['duration']:.1f} 秒")
    codec = {"h264": "H.264", "hevc": "HEVC", "av1": "AV1"}.get(
        info.get("codec") or "", (info.get("codec") or "").upper())
    if codec:
        parts.append(codec)
    if info.get("hdr"):
        parts.append("HDR")
    return (" · ".join(parts) + f" {warning}").strip()


def make_cover(first_media: Path, cover_path: Path, timeout: float = 30.0) -> bool:
    """从首素材 1 秒处截封面帧；HDR 素材先 tone-map 转 SDR，避免封面发灰。"""
    ffmpeg = find_tool("ffmpeg")
    if not ffmpeg:
        return False
    cover_path.parent.mkdir(parents=True, exist_ok=True)
    vf_args: list[str] = []
    ffprobe = find_tool("ffprobe")
    if ffprobe:
        try:
            pr = subprocess.run(
                [ffprobe, "-v", "error", "-select_streams", "v:0",
                 "-show_entries", "stream=color_transfer,color_primaries,color_space,color_range",
                 "-of", "json", str(first_media)],
                capture_output=True, text=True, timeout=10.0,
            )
            if pr.returncode == 0:
                streams = (json.loads(pr.stdout or "{}").get("streams") or [])
                vs = streams[0] if streams else {}
                tr = str(vs.get("color_transfer") or "")
                if tr in {"smpte2084", "arib-std-b67"}:
                    prim = str(vs.get("color_primaries") or "bt2020")
                    mat = str(vs.get("color_space") or "bt2020nc")
                    if mat not in {"bt2020nc", "bt2020c", "bt709"}:
                        mat = "bt2020nc"
                    rng = "pc" if str(vs.get("color_range") or "") == "pc" else "tv"
                    vf_args = [
                        "-vf",
                        f"zscale=pin={prim}:tin={tr}:min={mat}:rin={rng}"
                        ":t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
                        "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p",
                    ]
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, ValueError):
            vf_args = []
    cmd = [
        ffmpeg, "-y", "-ss", "1", "-i", str(first_media),
        *vf_args, "-frames:v", "1", "-q:v", "2", str(cover_path),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return False
    # 若 HDR 滤镜不可用导致截帧失败，回退基础截帧，保证不丢封面
    if vf_args and (res.returncode != 0 or not cover_path.is_file() or cover_path.stat().st_size == 0):
        cmd_fb = [
            ffmpeg, "-y", "-ss", "1", "-i", str(first_media),
            "-frames:v", "1", "-q:v", "2", str(cover_path),
        ]
        try:
            res = subprocess.run(cmd_fb, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired):
            return False
    if res.returncode != 0 or not cover_path.is_file() or cover_path.stat().st_size == 0:
        try:
            cover_path.unlink(missing_ok=True)
        except OSError:
            pass
        return False
    return True


# ---------------------------------------------------------------------------
# 项目生成
# ---------------------------------------------------------------------------

_OLD_PREFIX_RE = re.compile(r"^\d{1,3}(?:[\s_＿\-、]+|\.\s+)(?=\S)")


def stripped_media_name(filename: str) -> str:
    """去掉旧编号前缀并规范化文件名：全角转半角、空格转下划线、合并重复下划线。

    '03_素菜下锅.mp4' → '素菜下锅.mp4'；'01_01＿成品展示.mp4' → '成品展示.mp4'
    （全角下划线 + 双编号都去掉）；'01＿成品 展示.mp4' → '成品_展示.mp4'。
    纯数字文件名（'01.mp4'）不是编号前缀，保留原名。
    """
    raw = Path(filename).name
    name = unicodedata.normalize("NFKC", raw)
    stripped = name
    # Loop: '01_01＿成品展示.mp4' carries two old prefixes, strip both so
    # renumbering yields '01_成品展示.mp4', never a double number.
    while True:
        nxt = _OLD_PREFIX_RE.sub("", stripped, count=1)
        if nxt == stripped or not Path(nxt).stem.strip("._- "):
            break
        stripped = nxt
    stem = Path(stripped).stem
    cleaned_stem = re.sub(r"[\s\u3000]+", "_", stem.strip())
    cleaned_stem = re.sub(r"_+", "_", cleaned_stem).strip("._- ")
    # 去掉后只剩扩展名、或扩展名被吃掉时保留原名，避免出现 '01_.mp4'
    if not cleaned_stem:
        return raw
    if Path(raw).suffix and Path(stripped).suffix.lower() != Path(raw).suffix.lower():
        return raw
    return cleaned_stem + Path(stripped).suffix


def validate_inputs(
    dish: str,
    date_str: str,
    pinyin: str,
    media_files: Sequence[str | Path],
    copy_text: str | Iterable[str] | None,
    quick_cut: bool = False,
) -> list[str]:
    """建项目输入校验。

    字幕可空：copy.txt 可以不写（模型只按画面选镜，成片不带字幕）。
    quick_cut=True 是「只拼接 + 调色」的一键快剪项目：素材 1 条起
    （九阶段正式项目仍然要求 3 条）。
    """
    errors: list[str] = []
    if not (dish or "").strip():
        errors.append("菜名不能为空")
    try:
        date.fromisoformat((date_str or "").strip())
    except ValueError:
        errors.append(f"日期格式不对（应为 YYYY-MM-DD）：{date_str!r}")
    err = pinyin_error(pinyin or "")
    if err:
        errors.append(err + "（文件夹名要用，手动填写）" if err == "请填写拼音" else err)
    min_media = 1 if quick_cut else 3
    if len(media_files) < min_media:
        if quick_cut:
            errors.append("快剪至少要 1 条素材，现在 0 条")
        else:
            errors.append(
                f"素材至少要 3 个（开头成品 + 制作过程 + 结尾成品），现在 {len(media_files)} 个")
    else:
        missing = [str(m) for m in media_files if not Path(m).is_file()]
        if missing:
            errors.append("这些素材文件不存在：" + "、".join(Path(m).name for m in missing))
    # 字幕可空：copy.txt 不写文案也允许（模型只按画面选镜，成片不带字幕）。
    return errors


def generate_project(
    root: str | Path,
    dish: str,
    date_str: str,
    pinyin: str,
    media_files: Sequence[str | Path],
    copy_text: str | Iterable[str] | None,
    settings: dict[str, Any] | None = None,
    make_cover_frame: bool = True,
    quick_cut: bool = False,
) -> Path:
    """在 root/projects/日期_拼音 下生成完整项目，返回项目目录。

    校验失败抛 ValueError；目标已存在抛 FileExistsError（不覆盖）。
    先在临时目录组装再改名，失败不留半成品。封面帧失败不阻塞。
    quick_cut=True 时不要求文案，copy.txt 只写说明注释（parse_copy 会跳过 # 行，
    因此不会凭空造出字幕），project.json 记 quick_cut=true。
    """
    root = Path(root)
    dish = (dish or "").strip()
    date_str = (date_str or "").strip()
    errors = validate_inputs(dish, date_str, pinyin, media_files, copy_text,
                             quick_cut=quick_cut)
    if errors:
        raise ValueError("；".join(errors))

    lines = copy_lines(copy_text)
    projects_dir = root / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    folder = projects_dir / folder_name(date_str, pinyin)
    if folder.exists():
        raise FileExistsError(f"项目已存在，不覆盖：{folder}")

    tmp_folder = projects_dir / f".tmp_{folder.name}_{os.getpid()}"
    if tmp_folder.exists():
        raise FileExistsError(f"临时文件夹已存在：{tmp_folder}")
    try:
        for sub in ("input/original", "work/frames", "output", "logs"):
            (tmp_folder / sub).mkdir(parents=True, exist_ok=True)

        # 素材按序复制重命名 01_原名（去旧编号前缀）
        copied: list[Path] = []
        for i, media in enumerate(media_files, start=1):
            src = Path(media)
            dest = tmp_folder / "input" / "original" / f"{i:02d}_{stripped_media_name(src.name)}"
            shutil.copy2(src, dest)
            copied.append(dest)

        # 固定文案。字幕可空：没有文案时 copy.txt 留空即可（parse_copy 会跳过
        # 空行，不会凭空造字幕）；只有快剪项目才写说明注释。
        if lines:
            copy_body = "\n".join(lines) + "\n"
        elif quick_cut:
            copy_body = (
                "# 快剪项目（quick_cut）：只做拼接 + 调色 + 导出，没有字幕文案。\n"
                "# 需要字幕时在桌面端取消勾选「只拼接 + 调色」重新建项目。\n"
            )
        else:
            copy_body = ""
        (tmp_folder / "copy.txt").write_text(copy_body, encoding="utf-8")

        # TASK.md：模板替换菜名/日期（模板缺失时用最小兜底文本）
        template = root / "templates" / "TASK.template.md"
        if template.is_file():
            task = (
                template.read_text(encoding="utf-8")
                .replace("- 菜名：", f"- 菜名：{dish}", 1)
                .replace("- 项目日期：", f"- 项目日期：{date_str}", 1)
            )
        else:
            task = (
                f"# 本菜品特化任务\n\n## 基本信息\n- 菜名：{dish}\n"
                f"- 项目日期：{date_str}\n"
                f"- 固定文案：写在项目 copy.txt，一行一条，模型不得改字、增删。\n"
            )
        (tmp_folder / "TASK.md").write_text(task, encoding="utf-8")

        # project.json：流水线直接读的结构化设置
        project_json = build_project_json(dish, date_str, settings, quick_cut=quick_cut)
        (tmp_folder / "project.json").write_text(
            json.dumps(project_json, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        # 封面帧：ffmpeg 可用时从首素材 1 秒截，失败不阻塞
        if make_cover_frame and copied:
            make_cover(copied[0], tmp_folder / "output" / "cover.jpg")

        tmp_folder.rename(folder)
    except BaseException:
        shutil.rmtree(tmp_folder, ignore_errors=True)
        raise
    # V2: material SHA-256 manifest + cross-project duplicate warning
    # (warning only; never deletes or renames anything).
    try:
        _safety_module().build_material_manifest(folder, write=True,
                                                 projects_dir=projects_dir)
    except Exception:
        pass
    return folder


# ---------------------------------------------------------------------------
# 项目列表 / 从已有项目还原指令
# ---------------------------------------------------------------------------

def scan_projects(root: str | Path) -> list[dict[str, Any]]:
    """扫描 projects/，返回 [{path, folder, dish, date, status, delivered, settings}]，
    按文件夹名倒序（新项目在前）。"""
    projects_dir = Path(root) / "projects"
    results: list[dict[str, Any]] = []
    if not projects_dir.is_dir():
        return results
    for entry in sorted(projects_dir.iterdir(), key=lambda p: p.name, reverse=True):
        if not entry.is_dir() or entry.name.startswith((".", "_")):
            continue
        settings: dict[str, Any] = {}
        pj = entry / "project.json"
        if pj.is_file():
            try:
                data = json.loads(pj.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict):
                    settings = data
            except (OSError, json.JSONDecodeError):
                settings = {}
        dish = str(settings.get("dish") or "").strip() or entry.name
        date_str = str(settings.get("date") or "").strip()
        output_dir = entry / "output"
        has_finals = output_dir.is_dir() and any(output_dir.glob("final*.mp4"))
        # V2: projects that went through the pipeline (state/plan/delivery
        # manifest present) must pass delivery validation: current config
        # fingerprint, files exist, ffprobe-readable, spec matches, dual both.
        has_pipeline_data = (
            (entry / "work" / "state.json").is_file()
            or (output_dir / "edit_plan.json").is_file()
            or (output_dir / "delivery_manifest.json").is_file())
        delivered = has_finals
        status = "已交付" if delivered else "未完成"
        delivery_reasons: list[str] = []
        if has_finals and has_pipeline_data:
            try:
                # read_only: listing projects must never write into the project.
                verdict = _safety_module().validate_delivery(entry, read_only=True)
                delivered = bool(verdict.get("valid"))
                if delivered:
                    status = "已交付"
                else:
                    status = "成片已失效"
                    delivery_reasons = list(verdict.get("reasons") or [])
            except Exception as exc:  # 校验异常时宁可标失效也不误报已交付
                delivered = False
                status = "成片已失效"
                delivery_reasons = [f"交付校验失败：{type(exc).__name__}: {exc}"]
        results.append({
            "path": entry,
            "folder": entry.name,
            "dish": dish,
            "date": date_str,
            "status": status,
            "delivered": delivered,
            "delivery_reasons": delivery_reasons,
            "settings": settings,
        })
    return results


def instruction_from_project(project_path: str | Path) -> str:
    """读已有项目的 project.json / copy.txt，还原设置重新生成指令文本。"""
    project = Path(project_path)
    raw: dict[str, Any] = {}
    pj = project / "project.json"
    if pj.is_file():
        try:
            data = json.loads(pj.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                raw = data
        except (OSError, json.JSONDecodeError):
            raw = {}
    dish = str(raw.get("dish") or "").strip() or project.name
    lines = extract_copy_texts(project)
    return build_instruction(
        project,
        dish,
        normalize_settings(raw),
        copy_count=len(lines) or None,
        cover_exists=(project / "output" / "cover.jpg").is_file(),
        plan_mode=str(raw.get("plan_mode") or "model"),
    )


# ---------------------------------------------------------------------------
# 记住上次选择（根目录 .desktop_state.json，已加入 .gitignore）
# ---------------------------------------------------------------------------

def load_state(root: str | Path = ROOT) -> dict[str, Any]:
    path = Path(root) / STATE_FILENAME
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                return data
        except (OSError, json.JSONDecodeError):
            pass
    return {}


_state_lock = threading.Lock()
_MAX_JSON_BODY = 1024 * 1024


def save_state(state: dict[str, Any], root: str | Path = ROOT) -> None:
    path = Path(root) / STATE_FILENAME
    with _state_lock:
        merged = load_state(root)
        merged.update(state)
        try:
            tmp = path.with_suffix(f"{path.suffix}.tmp.{os.getpid()}.{threading.get_ident()}")
            tmp.write_text(
                json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            tmp.replace(path)
        except OSError:
            pass  # 记不住选择不阻塞使用


def open_folder(path: str | Path) -> bool:
    """打开文件夹（Windows os.startfile，macOS/Linux 用系统命令）。"""
    p = Path(path)
    if not p.exists():
        return False
    try:
        if hasattr(os, "startfile"):  # Windows
            os.startfile(str(p))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(p)])
        else:
            subprocess.Popen(["xdg-open", str(p)])
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# 本地网页界面（http.server，零依赖；只绑 127.0.0.1 + 随机 token 防跨站调用）
# ---------------------------------------------------------------------------

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".mts", ".m2ts"}
UPLOAD_DIRNAME = ".desktop_uploads"
_UPLOAD_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def safe_upload_name(filename: str) -> str:
    """上传文件名清洗：只取 basename 防路径穿越，只收视频扩展名。"""
    raw = unquote(str(filename or "")).replace("\\", "/")
    name = raw.rsplit("/", 1)[-1].strip()
    name = re.sub(r"[\x00-\x1f<>:\"\|?*]", "_", name).strip(". ")
    if not name or Path(name).suffix.lower() not in VIDEO_EXTS:
        raise ValueError(f"只接受视频文件（{'/'.join(sorted(VIDEO_EXTS))}）：{filename!r}")
    if not Path(name).stem.strip("._ "):
        raise ValueError(f"文件名不对：{filename!r}")
    return name


def store_upload(root: str | Path, filename: str, stream: Any,
                 length: int) -> dict[str, Any]:
    """流式保存一个上传文件到 root/.desktop_uploads/<随机id>/原名。

    分块读写，大文件不进内存。失败清理该 id 目录，不留残片。
    返回 {id, name, size, summary}，summary 为 ffprobe 体检摘要。
    """
    name = safe_upload_name(filename)
    if length is None or int(length) <= 0:
        raise ValueError("上传文件为空")
    length = int(length)
    upload_id = secrets.token_urlsafe(16)
    folder = Path(root) / UPLOAD_DIRNAME / upload_id
    folder.mkdir(parents=True, exist_ok=False)
    dest = folder / name
    try:
        remaining = length
        with open(dest, "wb") as out:
            while remaining > 0:
                chunk = stream.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise ValueError("上传中断（数据不完整）")
                out.write(chunk)
                remaining -= len(chunk)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return {"id": upload_id, "name": name, "size": dest.stat().st_size,
            "summary": probe_summary(dest)}


def resolve_upload(root: str | Path, upload_id: str) -> Path:
    """id → 临时文件路径；id 非法/穿越/不存在抛 ValueError。"""
    uid = str(upload_id or "")
    if not _UPLOAD_ID_RE.fullmatch(uid):
        raise ValueError(f"素材 id 不对：{uid!r}")
    base = (Path(root) / UPLOAD_DIRNAME).resolve()
    folder = (base / uid).resolve()
    if folder.parent != base or not folder.is_dir():
        raise ValueError("上传的素材不存在（可能已清理），请重新上传")
    files = [f for f in folder.iterdir() if f.is_file()]
    if len(files) != 1:
        raise ValueError("上传的素材不存在（可能已清理），请重新上传")
    return files[0]


def discard_uploads(root: str | Path, upload_ids: Iterable[str]) -> None:
    """清理临时上传目录（只删 .desktop_uploads 内的合法 id）。"""
    base = (Path(root) / UPLOAD_DIRNAME).resolve()
    for uid in upload_ids:
        uid = str(uid or "")
        if not _UPLOAD_ID_RE.fullmatch(uid):
            continue
        folder = (base / uid).resolve()
        if folder.parent == base:
            shutil.rmtree(folder, ignore_errors=True)


def _hidden_folders(root: Path) -> set[str]:
    raw = load_state(root).get("hidden_projects")
    return {str(x) for x in raw} if isinstance(raw, list) else set()


def _save_hidden(root: Path, hidden: set[str]) -> None:
    save_state({"hidden_projects": sorted(hidden)}, root)


def _migrate_trash(root: Path) -> None:
    """旧版移到 projects/_已删除 的项目移回 projects 并设为隐藏展示。"""
    trash = Path(root) / "projects" / "_已删除"
    if not trash.is_dir():
        return
    hidden = _hidden_folders(root)
    changed = False
    for entry in sorted(trash.iterdir()):
        if not entry.is_dir():
            continue
        name = re.sub(r"__\d{8}-\d{6}(_\d+)?$", "", entry.name)
        dest = Path(root) / "projects" / name
        if dest.exists():
            continue  # 同名已存在就不动，留给用户手动处理
        shutil.move(str(entry), str(dest))
        hidden.add(name)
        changed = True
    if changed:
        _save_hidden(root, hidden)
    try:
        trash.rmdir()  # 空了就删掉回收站文件夹
    except OSError:
        pass


def _project_lists(root: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(可见项目, 已隐藏项目)；文件夹被手动删除的隐藏记录自动清理。"""
    _migrate_trash(root)
    hidden = _hidden_folders(root)
    visible, hidden_list, existing = [], [], set()
    for proj in scan_projects(root):
        existing.add(proj["folder"])
        item = {
            "folder": proj["folder"], "dish": proj["dish"],
            "date": proj["date"], "status": proj["status"],
            "path": str(proj["path"]),
        }
        (hidden_list if proj["folder"] in hidden else visible).append(item)
    stale = hidden - existing
    if stale:
        _save_hidden(root, hidden - stale)
    return visible, hidden_list


def _project_payload(root: Path) -> list[dict[str, Any]]:
    return _project_lists(root)[0]


def _hidden_payload(root: Path) -> list[dict[str, Any]]:
    return _project_lists(root)[1]



# ---------------------------------------------------------------------------
# 本机硬件信息（页面顶部展示，探测一次缓存）
# ---------------------------------------------------------------------------

_ENCODER_PRIORITY = ["h264_qsv", "h264_nvenc", "h264_amf", "libx264"]
_ENCODER_LABELS = {
    "h264_qsv": "h264_qsv（Intel 核显硬件编码）",
    "h264_nvenc": "h264_nvenc（NVIDIA 显卡硬件编码）",
    "h264_amf": "h264_amf（AMD 显卡硬件编码）",
    "libx264": "libx264（CPU 软件编码）",
}
_hardware_cache: dict[str, Any] | None = None
_hardware_lock = threading.Lock()


def _ps_query(script: str) -> list[str]:
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if res.returncode != 0:
        return []
    return [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]


def _detect_encoder() -> str:
    """按流水线优先级实际试编码一小段，返回第一个真能用的编码器。"""
    ffmpeg = find_tool("ffmpeg")
    if not ffmpeg:
        return ""
    try:
        res = subprocess.run([ffmpeg, "-hide_banner", "-encoders"],
                             capture_output=True, text=True, timeout=15)
        listed = res.stdout if res.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        listed = ""
    for enc in _ENCODER_PRIORITY:
        if enc not in listed:
            continue
        try:
            # Quick preview probe with the same quality flags as ENV's trial
            # encode (smaller frame for UI responsiveness); ENV remains the
            # authoritative encoder check at the real 4K canvas.
            quality = {
                "libx264": ["-preset", "medium", "-crf", "18"],
                "h264_qsv": ["-global_quality", "18", "-preset", "medium"],
                "h264_nvenc": ["-rc", "vbr", "-cq", "18", "-b:v", "0", "-preset", "p5"],
                "h264_amf": ["-rc", "cqp", "-qp_i", "18", "-qp_p", "18"],
            }.get(enc, [])
            trial = subprocess.run(
                [ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                 "-i", "testsrc2=size=320x568:rate=30:duration=0.2",
                 "-c:v", enc, *quality, "-pix_fmt", "yuv420p", "-f", "null", "-"],
                capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if trial.returncode == 0:
            return enc
    return ""


def detect_hardware() -> dict[str, Any]:
    """CPU / GPU / 渲染编码器，进程内缓存，只探测一次。"""
    global _hardware_cache
    with _hardware_lock:
        if _hardware_cache is not None:
            return _hardware_cache
        cpu, gpus = "", []
        if os.name == "nt":
            names = _ps_query(
                "(Get-CimInstance Win32_Processor).Name")
            cpu = names[0] if names else ""
            gpus = _ps_query(
                "Get-CimInstance Win32_VideoController | "
                "ForEach-Object { $_.Name }")
        if not cpu:
            import platform
            cpu = platform.processor() or "未知 CPU"
        encoder = _detect_encoder()
        _hardware_cache = {
            "cpu": cpu, "gpus": gpus, "encoder": encoder,
            "encoder_label": _ENCODER_LABELS.get(encoder, encoder or "未探测到"),
        }
        return _hardware_cache



# ---------------------------------------------------------------------------
# 已有项目恢复 / 编辑
# ---------------------------------------------------------------------------

_FOLDER_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})_(.+)$")
_RANGE_PART_RE = re.compile(r"\d+(?:\.\d+)?\s*-\s*\d+(?:\.\d+)?(?:@\d+(?:\.\d+)?)?")


def resolve_project_folder(root: str | Path, folder: str) -> Path:
    """项目名 → projects/ 下现有目录；穿越/不存在抛 ValueError。"""
    name = str(folder or "").strip()
    if (not name or name.startswith((".", "_")) or "/" in name or "\\" in name
            or name in (".", "..")):
        raise ValueError(f"项目名不对：{folder!r}")
    base = (Path(root) / "projects").resolve()
    target = (base / name).resolve()
    if target.parent != base or not target.is_dir():
        raise ValueError(f"项目不存在：{name}")
    return target


def _copy_file(project: Path) -> Path | None:
    for name in ("copy.txt", "文案.txt"):
        candidate = project / name
        if candidate.is_file():
            return candidate
    return None


def extract_copy_texts(project: str | Path) -> list[str]:
    """copy.txt → 纯文案行。冻结格式（素材 | 区间 | 文案）只取文案，
    空文案的过程镜头行跳过；纯文案行原样保留（含 |）。"""
    copy_file = _copy_file(Path(project))
    if copy_file is None:
        return []
    try:
        raw = copy_file.read_text(encoding="utf-8-sig")
    except OSError:
        return []
    texts: list[str] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "|" in line:
            head, rest = line.split("|", 1)
            head, rest = head.strip(), rest.strip()
            if Path(head).suffix.lower() in VIDEO_EXTS:
                if "|" in rest:
                    range_part, text_part = rest.split("|", 1)
                    if _RANGE_PART_RE.fullmatch(range_part.strip()):
                        rest = text_part.strip()
                if rest:
                    texts.append(rest)
                continue
        texts.append(line)
    return texts


def _read_project_json(project: Path) -> dict[str, Any]:
    pj = project / "project.json"
    if pj.is_file():
        try:
            data = json.loads(pj.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                return data
        except (OSError, json.JSONDecodeError):
            pass
    return {}


def _media_sort_key(path: Path) -> tuple[int, str]:
    m = re.match(r"(\d+)", path.name)
    return (int(m.group(1)) if m else 9999, path.name)


def list_project_media(project: Path) -> list[Path]:
    original = project / "input" / "original"
    if not original.is_dir():
        return []
    return sorted(
        (f for f in original.iterdir()
         if f.is_file()
         and not f.name.startswith(".fvs_tmp_")  # 同步失败的临时残留，不当作素材
         and f.suffix.lower() in VIDEO_EXTS),
        key=_media_sort_key)



def hide_project(root: str | Path, folder: str) -> dict[str, Any]:
    """只把项目从左侧列表隐藏展示，文件夹原地不动。"""
    project = resolve_project_folder(root, folder)
    root = Path(root)
    hidden = _hidden_folders(root)
    hidden.add(project.name)
    _save_hidden(root, hidden)
    visible, hidden_list = _project_lists(root)
    return {"hidden": project.name, "projects": visible,
            "hidden_projects": hidden_list}


def clear_projects(root: str | Path) -> dict[str, Any]:
    """一键清除展示：当前可见项目全部隐藏，文件夹原地不动。"""
    root = Path(root)
    visible, _ = _project_lists(root)
    hidden = _hidden_folders(root) | {p["folder"] for p in visible}
    _save_hidden(root, hidden)
    visible, hidden_list = _project_lists(root)
    return {"projects": visible, "hidden_projects": hidden_list}


def restore_project(root: str | Path, folder: str) -> dict[str, Any]:
    """把已隐藏项目恢复到左侧列表展示。"""
    project = resolve_project_folder(root, folder)
    root = Path(root)
    hidden = _hidden_folders(root)
    hidden.discard(project.name)
    _save_hidden(root, hidden)
    visible, hidden_list = _project_lists(root)
    return {"restored": project.name, "projects": visible,
            "hidden_projects": hidden_list}


def restore_all_projects(root: str | Path) -> dict[str, Any]:
    """全部已隐藏项目恢复展示。"""
    root = Path(root)
    _save_hidden(root, set())
    visible, hidden_list = _project_lists(root)
    return {"projects": visible, "hidden_projects": hidden_list}


def project_detail(root: str | Path, folder: str) -> dict[str, Any]:
    """已有项目完整数据，供表单恢复。"""
    project = resolve_project_folder(root, folder)
    raw = _read_project_json(project)
    match = _FOLDER_RE.match(project.name)
    date_str = match.group(1) if match else str(raw.get("date") or "")
    pinyin = match.group(2) if match else project.name
    media_files = list_project_media(project)
    return {
        "folder": project.name,
        "path": str(project),
        "dish": str(raw.get("dish") or "").strip() or project.name,
        "pinyin": pinyin,
        "date": date_str,
        "copy": "\n".join(extract_copy_texts(project)),
        "settings": normalize_settings(raw),
        "plan_mode": str(raw.get("plan_mode") or "model"),
        "quick_cut": bool(raw.get("quick_cut")),
        "media": [{
            "existing": f.name, "name": f.name, "size": f.stat().st_size,
            "role": media_role(i, len(media_files)),
            "summary": probe_summary(f),
        } for i, f in enumerate(media_files)],
        "cover": (project / "output" / "cover.jpg").is_file(),
    }


def _pipeline_started(project: Path) -> bool:
    """项目是否已进入剪辑流水线；是则 input/original 视为冻结。

    准备阶段允许桌面端编号/重排素材；一旦有阶段 PASSED、已产出 edit_plan
    或成片，增删/重排原素材会破坏冻结区间与渲染指纹，必须拒绝。
    """
    state = project / "work" / "state.json"
    if state.is_file():
        try:
            data = json.loads(state.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict) and isinstance(data.get("stages"), dict):
                if any(isinstance(v, dict) and v.get("status") == "PASSED"
                       for v in data["stages"].values()):
                    return True
        except (OSError, json.JSONDecodeError):
            pass
    output = project / "output"
    return ((output / "edit_plan.json").is_file()
            or any(output.glob("final*.mp4")))


def _sync_project_media(project: Path, items: list[dict[str, Any]],
                        root: Path) -> tuple[bool, dict[str, str]]:
    """按 items 顺序同步 input/original 并重新编号。

    返回 (素材是否实质变化, 已有素材改名映射 旧名→新名)。实质变化指
    增删/排序/新上传；仅去双编号这类纯规范化改名不算实质变化，
    调用方据此同步引用且不切 model。items 每项 {"existing": 文件名}
    或 {"id": 上传id}。两阶段改名防冲突；被移除的项目内副本删除
    （只删 input/original 内的文件）。
    """
    original = project / "input" / "original"
    original.mkdir(parents=True, exist_ok=True)
    current = list_project_media(project)
    current_names = [f.name for f in current]

    # 先全部校验，校验不过不动文件
    sources: list[tuple[str, Path]] = []  # (kind, path)
    seen_existing: set[str] = set()
    seen_uploads: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("素材格式不对")
        existing = str(item.get("existing") or "")
        upload_id = str(item.get("id") or "")
        if existing:
            if existing in seen_existing:
                raise ValueError(f"素材重复添加了：{existing}")
            seen_existing.add(existing)
            if Path(existing).name != existing or existing not in current_names:
                raise ValueError(f"项目素材不存在：{existing}")
            sources.append(("existing", original / existing))
        elif upload_id:
            if upload_id in seen_uploads:
                raise ValueError("素材重复添加了")
            seen_uploads.add(upload_id)
            sources.append(("upload", resolve_upload(root, upload_id)))
        else:
            raise ValueError("素材格式不对")

    final_names: list[str] = []
    used: set[str] = set()
    for i, (_kind, src) in enumerate(sources, start=1):
        base = f"{i:02d}_{stripped_media_name(src.name)}"
        name, n = base, 2
        while name in used:
            name = f"{Path(base).stem}_{n}{Path(base).suffix}"
            n += 1
        used.add(name)
        final_names.append(name)

    substantive = (
        [src.name for kind, src in sources if kind == "existing"] != current_names
        or any(kind == "upload" for kind, _ in sources))
    if not substantive and final_names == current_names:
        return False, {}
    rename_map = {src.name: final for (kind, src), final
                  in zip(sources, final_names)
                  if kind == "existing" and src.name != final}

    token = secrets.token_hex(6)
    staged: list[Path] = []
    try:
        # 阶段一：全部搬到临时名（上传的复制进来，已有的改名）
        for i, (kind, src) in enumerate(sources):
            tmp = original / f".fvs_tmp_{token}_{i:02d}{src.suffix.lower()}"
            if kind == "upload":
                shutil.copy2(src, tmp)
            else:
                src.rename(tmp)
            staged.append(tmp)
        # 删除被移除的旧副本（阶段一已将保留的已有素材改名为 .fvs_tmp_*，
        # 因此此时仍在原名上的非临时文件全部属于被移除项；必须先删掉，
        # 否则 Windows 下旧 01_a.mp4 会挡住新重编号的 01_a.mp4）。
        for f in list_project_media(project):
            if f.name.startswith(".fvs_tmp_"):
                continue
            f.unlink()
        # 阶段二：临时名 → 最终编号名（replace 原子覆盖，跨平台安全）
        for tmp, final in zip(staged, final_names):
            tmp.replace(original / final)
    except BaseException:
        # 尽力把已暂存的已有素材改回原名，避免素材丢失；
        # upload 类型的临时副本是项目内复制件，源文件还在上传区，直接删除
        # 残留，避免下次 list_project_media 把 .fvs_tmp_* 当成正常素材列出。
        for (kind, src), tmp in zip(sources, staged):
            if kind == "existing" and tmp.exists() and not src.exists():
                try:
                    tmp.rename(src)
                except OSError:
                    pass
            elif kind == "upload" and tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        raise
    return substantive, rename_map


def _sync_renamed_references(project: Path, rename_map: dict[str, str]) -> None:
    """纯规范化改名后同步引用旧文件名的冻结 copy.txt 与 edit_plan。

    copy.txt 只替换行首素材名（冻结/标注格式），文案正文不动；
    edit_plan.json 递归替换 clips 等处的 source 字段。单趟替换，
    改名链（A→B、B→C）不会二次命中。
    """
    if not rename_map:
        return
    copy_file = _copy_file(project)
    if copy_file is not None:
        try:
            text = copy_file.read_text(encoding="utf-8-sig")
        except OSError:
            text = None
        if text is not None:
            pattern = re.compile(
                r"^(\s*)(" + "|".join(
                    re.escape(name) for name in
                    sorted(rename_map, key=len, reverse=True))
                + r")(\s*\|)", re.MULTILINE)
            new_text = pattern.sub(
                lambda m: m.group(1) + rename_map[m.group(2)] + m.group(3),
                text)
            if new_text != text:
                copy_file.write_text(new_text, encoding="utf-8")
    edit_plan = project / "output" / "edit_plan.json"
    if edit_plan.is_file():
        try:
            plan = json.loads(edit_plan.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            plan = None
        if plan is not None:
            def fix(node: Any) -> bool:
                changed = False
                if isinstance(node, dict):
                    for key, value in node.items():
                        if key == "source" and value in rename_map:
                            node[key] = rename_map[value]
                            changed = True
                        else:
                            changed = fix(value) or changed
                elif isinstance(node, list):
                    for value in node:
                        changed = fix(value) or changed
                return changed
            if fix(plan):
                edit_plan.write_text(
                    json.dumps(plan, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")


def save_project(root: str | Path, folder: str,
                 payload: dict[str, Any]) -> dict[str, Any]:
    """保存已有项目修改并生成指令。菜名/拼音/日期锁定，忽略 payload 里的。

    文案或素材变更 → 写纯文案 copy.txt、plan_mode 切 model、删旧 edit_plan
    （需重新选镜）；都没变则不碰 copy.txt，冻结状态原样保留。
    """
    root = Path(root)
    project = resolve_project_folder(root, folder)
    raw = _read_project_json(project)
    settings_before = {k: raw.get(k) for k in DEFAULT_SETTINGS}
    settings = normalize_settings(payload.get("settings"))
    new_lines = copy_lines(str(payload.get("copy") or ""))
    # 字幕可空：允许把文案清空（= 不要字幕），不再强制至少一句。
    items = payload.get("media") or []
    if not isinstance(items, list) or len(items) < 3:
        raise ValueError(f"素材至少要 3 个（开头成品 + 制作过程 + 结尾成品），现在 {len(items) if isinstance(items, list) else 0} 个")

    if _pipeline_started(project):
        current_media = [f.name for f in list_project_media(project)]
        requested = [str(i.get("existing") or "") for i in items
                     if isinstance(i, dict) and i.get("existing")]
        has_upload = any(isinstance(i, dict) and i.get("id") for i in items)
        if has_upload or requested != current_media:
            raise ValueError(
                "项目已进入剪辑流水线，input/original 已冻结；不能增删或重排原素材。"
                "请新建项目重做，或在桌面端只修改文案/设置并重跑流水线。")

    copy_changed = new_lines != extract_copy_texts(project)
    media_changed, rename_map = _sync_project_media(project, items, root)
    if rename_map and not copy_changed and not media_changed:
        # 纯规范化改名（如去双编号）：同步冻结引用，不切 model、不删 plan
        _sync_renamed_references(project, rename_map)
    if rename_map and isinstance(raw.get("frozen_sources"), list):
        raw["frozen_sources"] = [rename_map.get(str(name), name)
                                 for name in raw["frozen_sources"]]
    upload_ids = [str(i.get("id")) for i in items
                  if isinstance(i, dict) and i.get("id")]
    discard_uploads(root, upload_ids)

    plan_mode = str(raw.get("plan_mode") or "model")
    if copy_changed or media_changed:
        # 写回用户原来的文案文件（copy.txt 或 文案.txt），避免双写并存后
        # find_copy_path 永远只认 copy.txt，导致用户改的 文案.txt 被静默忽略。
        # 都不存在时才新建 copy.txt（与 create_project / create_from_paths 保持一致）。
        copy_file = _copy_file(project) or (project / "copy.txt")
        tmp_copy = copy_file.with_suffix(f"{copy_file.suffix}.tmp.{os.getpid()}")
        tmp_copy.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
        tmp_copy.replace(copy_file)
        # 清理冗余的另一文案文件，保持单一事实源：否则双文件并存时
        # find_copy_path 永远返回 copy.txt，UI 读的旧文案与写入的新文案永久分叉。
        for name in ("copy.txt", "文案.txt"):
            stray = project / name
            if stray != copy_file and stray.is_file():
                stray.unlink()
        plan_mode = "model"
        edit_plan = project / "output" / "edit_plan.json"
        if edit_plan.is_file():
            edit_plan.unlink()
        lock_file = project / "work" / "shot_plan.locked.json"
        if lock_file.is_file():
            lock_file.unlink()
        # 同步失效流水线状态，避免文案/素材已改但 state.json 仍显示 DELIVER PASSED。
        if (project / "work" / "state.json").is_file():
            try:
                scripts_dir = ROOT / "scripts"
                if (scripts_dir / "fvs_common.py").is_file():
                    if str(scripts_dir) not in sys.path:
                        sys.path.insert(0, str(scripts_dir))
                    import fvs_common  # type: ignore

                    stage_to_reset = "MEDIA" if media_changed else "ANALYSIS"
                    fvs_common.update_state(
                        project, stage_to_reset, "PENDING",
                        "invalidated by desktop project edit")
            except Exception:
                pass

    # 更新设置字段，保留 frozen_* 等未知字段；锁定字段以原值为准
    match = _FOLDER_RE.match(project.name)
    raw.update(settings)
    raw["dish"] = str(raw.get("dish") or "").strip() or project.name
    raw["date"] = match.group(1) if match else str(raw.get("date") or "")
    raw["plan_mode"] = plan_mode
    raw.setdefault("allow_failed_media", [])
    (project / "project.json").write_text(
        json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    save_state({"settings": settings}, root)

    # V2: any change (settings, copy, materials, subtitles) is judged by the
    # ACTUAL config fingerprint — not only changed_settings. Validate on every
    # save; if stale, back up state.json, mark DELIVER STALE and write
    # STALE_WARNING.txt. Validation itself is read-only.
    changed_settings = sorted(k for k in DEFAULT_SETTINGS
                              if settings_before.get(k) != settings.get(k))
    invalidated_delivery = False
    try:
        refreshed = _safety_module().refresh_delivery_state(
            project, auditor="desktop-save")
        invalidated_delivery = bool(refreshed and refreshed.get("invalidated"))
    except Exception:
        invalidated_delivery = False

    # V2: material warnings (isolation warnings + cross-project duplicates;
    # never deletes anything).
    material_warnings: list[str] = []
    try:
        safety = _safety_module()
        manifest_after = safety.build_material_manifest(project, write=True)
        material_warnings = safety.manifest_warning_texts(manifest_after)
    except Exception:
        material_warnings = []

    detail = project_detail(root, project.name)
    return {
        "folder": str(project), "folder_name": project.name,
        "cover": detail["cover"], "detail": detail,
        "copy_changed": copy_changed, "media_changed": media_changed,
        "media_renamed": rename_map,
        "changed_settings": changed_settings,
        "invalidated_delivery": invalidated_delivery,
        "material_warnings": material_warnings,
        "instruction": build_instruction(
            project, detail["dish"], settings,
            copy_count=len(new_lines), cover_exists=detail["cover"],
            plan_mode=plan_mode),
        "projects": _project_payload(root),
        "hidden_projects": _hidden_payload(root),
    }


# ---------------------------------------------------------------------------
# 人工确认选镜：读取 work/shot_candidates.json，允许用户删除/恢复/排序/
# 调整时间，保存到 work/shot_choices.json（不覆盖 edit_plan.json）。
# ---------------------------------------------------------------------------

def _shot_file_sig(path: Path) -> str:
    """sha256 of shot_candidates.json: choices are bound to this snapshot."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _source_durations(project: Path) -> dict[str, float]:
    inv = json.loads((project / "work" / "media_inventory.json").read_text(encoding="utf-8-sig")) \
        if (project / "work" / "media_inventory.json").is_file() else {}
    out: dict[str, float] = {}
    for rec in (inv.get("files") or []) if isinstance(inv, dict) else []:
        if isinstance(rec, dict) and rec.get("filename") and rec.get("duration_sec") is not None:
            try:
                out[str(rec["filename"])] = float(rec["duration_sec"])
            except (TypeError, ValueError):
                pass
    return out


def _scripts_module(name: str):
    scripts_dir = Path(__file__).resolve().parent / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import importlib
    return importlib.import_module(name)


def _source_order(project: Path) -> list[str]:
    """Input sources in filename order (same order the plan guardrails use)."""
    try:
        common = _scripts_module("fvs_common")
        names = [p.name for p in sorted(common.usable_input_videos(project),
                                        key=lambda x: common._numeric_sort_key(x.name))]
        if names:
            return names
    except Exception:
        pass
    return list(_source_durations(project).keys())


def _recommended_choices(project: Path, candidates: list[dict[str, Any]],
                         source_order: list[str]) -> dict[str, Any]:
    """Default selection that satisfies the model-plan guardrails."""
    try:
        scoring = _scripts_module("shot_scoring")
        apply_mod = _scripts_module("apply_shot_choices")
        settings = _read_project_json(project)
        target = settings.get("target_duration_sec")
        try:
            target = float(target) if target is not None else 28.0
        except (TypeError, ValueError):
            target = 28.0
        try:
            tol = float(settings.get("duration_tolerance_sec", 2.0))
        except (TypeError, ValueError):
            tol = 2.0
        copy_count = len(apply_mod.copy_lines(project))
        ids, reason = scoring.recommend_selection(
            candidates, source_order, target, tolerance=tol,
            copy_count=copy_count,
            allow_skip=bool(settings.get("allow_skip_sources")))
        return {"order": ids or [], "reason": reason, "copy_count": copy_count}
    except Exception as exc:  # recommendation is advisory; never block the panel
        return {"order": [], "reason": f"无法生成默认方案：{exc}", "copy_count": 0}


def shot_candidates_get(root: str | Path, folder: str) -> dict[str, Any]:
    """返回候选镜头列表 + 用户已保存的人工选择 + 缩略图相对路径。"""
    project = resolve_project_folder(root, folder)
    sc_path = project / "work" / "shot_candidates.json"
    choices_path = project / "work" / "shot_choices.json"
    candidates: dict[str, Any] = {"all_candidates": [], "coverage": {}, "weights": {}}
    if sc_path.is_file():
        try:
            candidates = json.loads(sc_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            candidates = {"all_candidates": [], "coverage": {}, "weights": {}}
    choices: dict[str, Any] = {"kept": [], "removed": [], "order": [],
                               "time_overrides": {}, "confirmed": False}
    if choices_path.is_file():
        try:
            choices = json.loads(choices_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            pass
    sig = _shot_file_sig(sc_path)
    frames_dir = (project / "work" / "frames").resolve()
    all_cands: list[dict[str, Any]] = []
    for c in candidates.get("all_candidates") or []:
        if not isinstance(c, dict):
            continue
        c["id"] = str(c.get("id") or f"{c.get('source', '')}@{c.get('start_sec', 0)}")
        try:
            c["thumb_rel"] = Path(str(c.get("thumbnail") or "")).resolve().relative_to(frames_dir).as_posix()
        except (ValueError, OSError):
            c["thumb_rel"] = ""
        all_cands.append(c)
    source_order = _source_order(project)
    recommended = _recommended_choices(project, all_cands, source_order)
    lock_file = project / "work" / "shot_plan.locked.json"
    has_lock = lock_file.is_file()
    lock_stale = False
    if has_lock:
        try:
            lock_data = json.loads(lock_file.read_text(encoding="utf-8-sig"))
            lock_sig = str(lock_data.get("candidates_sig") or "") if isinstance(lock_data, dict) else ""
            lock_stale = bool(lock_sig) and lock_sig != sig
        except (OSError, json.JSONDecodeError):
            pass
    return {"candidates": candidates, "choices": choices,
            "candidates_sig": sig,
            "choices_stale": bool(choices.get("candidates_sig")) and choices.get("candidates_sig") != sig,
            "has_saved_choices": choices_path.is_file(),
            "has_lock": has_lock,
            "lock_stale": lock_stale,
            "source_order": source_order,
            "recommended": recommended,
            "durations": _source_durations(project),
            "folder": project.name}


def shot_candidates_save(root: str | Path, folder: str,
                         payload: dict[str, Any]) -> dict[str, Any]:
    """保存用户对候选镜头的人工选择（不渲染、不自动生成 edit_plan）。

    校验：键必须属于当前候选；起止时间必须是有限数字、0 <= start < end <=
    素材时长、时长在 0.8-3.5 秒护栏内。非法输入抛 ValueError（API 返回 400）。
    """
    project = resolve_project_folder(root, folder)
    sc_path = project / "work" / "shot_candidates.json"
    choices_path = project / "work" / "shot_choices.json"
    candidates: list[dict[str, Any]] = []
    if sc_path.is_file():
        try:
            data = json.loads(sc_path.read_text(encoding="utf-8-sig"))
            candidates = [c for c in (data.get("all_candidates") or []) if isinstance(c, dict)]
        except (OSError, json.JSONDecodeError):
            candidates = []
    known = {str(c.get("id") or f"{c.get('source', '')}@{c.get('start_sec', 0)}"): c
             for c in candidates}
    durations = _source_durations(project)

    def _id_list(value: Any, field: str) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError(f"{field} 必须是列表")
        out = [str(k) for k in value]
        if known:
            unknown = [k for k in out if k not in known]
            if unknown:
                raise ValueError(f"{field} 引用了不存在的候选：{unknown[0]}（候选已更新，请刷新）")
        return out

    kept = _id_list(payload.get("kept"), "kept")
    removed = _id_list(payload.get("removed"), "removed")
    order = _id_list(payload.get("order"), "order")
    raw_overrides = payload.get("time_overrides") or {}
    if not isinstance(raw_overrides, dict):
        raise ValueError("time_overrides 必须是对象")
    time_overrides: dict[str, dict[str, float]] = {}
    for key, v in raw_overrides.items():
        key = str(key)
        if not isinstance(v, dict):
            raise ValueError(f"{key} 的时间设置格式不对")
        if known and key not in known:
            raise ValueError(f"time_overrides 引用了不存在的候选：{key}")
        try:
            start = float(v.get("start"))
            end = float(v.get("end"))
        except (TypeError, ValueError):
            raise ValueError(f"{key} 的起止时间必须是数字")
        if not (math.isfinite(start) and math.isfinite(end)):
            raise ValueError(f"{key} 的起止时间必须是有限数字")
        if start < 0 or end <= start:
            raise ValueError(f"{key} 的时间范围不合法：{start}-{end}（需要 0 <= start < end）")
        dur = durations.get(str((known.get(key) or {}).get("source") or ""))
        if dur is not None and end > dur + 0.05:
            raise ValueError(f"{key} 的结束时间 {end:.2f}s 超过素材时长 {dur:.2f}s")
        length = end - start
        if not 0.8 <= length <= 3.5:
            raise ValueError(f"{key} 时长 {length:.2f}s 不在 0.8-3.5 秒护栏内")
        time_overrides[key] = {"start": round(start, 3), "end": round(end, 3)}
    # 同素材的两段不能重叠（否则成片重复同一段画面）。用调整后的实际起止时间判断。
    # 草稿（confirmed=false）允许先保存；确认锁定和 apply 时强制校验。
    confirmed = bool(payload.get("confirmed"))
    effective_kept = kept if kept else [k for k in known if k not in set(removed)]
    if confirmed and known and effective_kept:
        scoring = _scripts_module("shot_scoring")
        windows: list[dict[str, Any]] = []
        for cid in effective_kept:
            c = known.get(cid) or {}
            ov = time_overrides.get(cid) or {}
            windows.append({
                "id": cid, "source": str(c.get("source") or ""),
                "start_sec": ov.get("start", c.get("start_sec")),
                "end_sec": ov.get("end", c.get("end_sec")),
            })
        overlaps = scoring.find_overlapping_pairs(windows)
        if overlaps:
            a, b, overlap = overlaps[0]
            raise ValueError(
                f"{a['id']} 与 {b['id']} 在素材 {a['source']} 上重叠 {overlap:.2f}s；"
                "同一素材不能重复使用同一段画面，请删掉其中一个或调整起止时间")
    choices = {
        "kept": kept, "removed": removed, "order": order,
        "time_overrides": time_overrides,
        "confirmed": confirmed,
        "candidates_sig": _shot_file_sig(sc_path),
        "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    choices_path.parent.mkdir(parents=True, exist_ok=True)
    choices_path.write_text(json.dumps(choices, ensure_ascii=False, indent=2),
                            encoding="utf-8")
    return {"ok": True, "choices": choices, "folder": project.name}


def shot_plan_unlock(root: str | Path, folder: str) -> dict[str, Any]:
    """解除人工确认锁定（work/shot_plan.locked.json），之后模型可重新选镜。

    只删除锁定文件，不删除已生成的 output/edit_plan.json（模型重新选镜时
    按指令覆盖它；直接跑 PLAN 仍会冻结现有计划）。"""
    project = resolve_project_folder(root, folder)
    lock_file = project / "work" / "shot_plan.locked.json"
    existed = lock_file.is_file()
    if existed:
        lock_file.unlink()
    return {"ok": True, "unlocked": existed, "folder": project.name}


def shot_choices_apply(root: str | Path, folder: str) -> dict[str, Any]:
    """把已确认的人工选择落成 output/edit_plan.json（过同一套剪辑护栏）。"""
    project = resolve_project_folder(root, folder)
    scripts_dir = Path(__file__).resolve().parent / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import apply_shot_choices  # type: ignore
    out = apply_shot_choices.apply_shot_choices(project)
    return {"ok": True, "plan_path": str(out), "folder": project.name}


# ---------------------------------------------------------------------------
# 一键快剪（scripts/quick_cut.py）：拼接 + 调色 + 导出，不走九阶段门禁。
# 产物固定叫 output/quick_cut*.mp4，绝不冒充 final.mp4 / final_4k.mp4。
# 渲染可能跑几分钟，所以放后台线程 + 前端轮询状态，不阻塞页面。
# ---------------------------------------------------------------------------

_QUICK_JOBS: dict[str, dict[str, Any]] = {}
_QUICK_JOBS_LOCK = threading.Lock()
_QUICK_JOB_KEEP = 20  # 只保留最近若干条任务记录，避免内存无限增长


def _quick_job_snapshot(job: dict[str, Any]) -> dict[str, Any]:
    snap = {k: v for k, v in job.items() if k != "thread"}
    if job.get("started_at"):
        end = job.get("finished_at") or time.time()
        snap["elapsed_sec"] = round(max(0.0, end - job["started_at"]), 1)
    return snap


def start_quick_cut(root: str | Path, folder: str, preset: str | None = None,
                    mode: str | None = None, audio: str | None = None) -> dict[str, Any]:
    """启动一次快剪后台任务，返回 {job_id, folder, state}。

    同一项目同时只允许一个任务；参数非法直接抛 ValueError（不建任务）。
    """
    project = resolve_project_folder(root, folder)
    if preset not in (None, "", "off", "food", "light"):
        raise ValueError(f"调色预设不对：{preset!r}")
    if mode not in (None, "", "auto", "1080", "4k", "dual"):
        raise ValueError(f"导出模式不对：{mode!r}")
    if audio not in (None, "", "retain", "muted"):
        raise ValueError(f"声音模式不对：{audio!r}")

    with _QUICK_JOBS_LOCK:
        for job in _QUICK_JOBS.values():
            if job["folder"] == project.name and job["state"] == "running":
                raise ValueError(f"「{project.name}」正在快剪中，等它跑完再试")
        job_id = secrets.token_urlsafe(12)
        job: dict[str, Any] = {
            "id": job_id, "folder": project.name, "state": "running",
            "message": "正在拼接与调色…", "out_path": "", "size_bytes": 0,
            "started_at": time.time(), "finished_at": None, "thread": None,
        }
        _QUICK_JOBS[job_id] = job
        # 只保留最近的记录，丢掉早已结束的老任务
        if len(_QUICK_JOBS) > _QUICK_JOB_KEEP:
            for old_id in [j["id"] for j in sorted(
                    _QUICK_JOBS.values(), key=lambda j: j["started_at"])
                    if j["state"] != "running"][:-_QUICK_JOB_KEEP]:
                _QUICK_JOBS.pop(old_id, None)

        def runner() -> None:
            buf = io.StringIO()
            try:
                with contextlib.redirect_stdout(buf):
                    rc = _quick_cut_module().run_quick_cut(
                        project, preset=preset or None, mode=mode or None,
                        audio_mode_override=audio or None)
                out_dir = project / "output"
                produced = sorted(
                    (p for p in out_dir.glob("quick_cut*.mp4") if p.is_file()),
                    key=lambda p: p.stat().st_mtime, reverse=True)
                with _QUICK_JOBS_LOCK:
                    job["finished_at"] = time.time()
                    if rc == 0 and produced:
                        job["state"] = "done"
                        job["out_path"] = str(produced[0])
                        job["size_bytes"] = produced[0].stat().st_size
                        job["message"] = f"完成：{produced[0].name}"
                    else:
                        job["state"] = "failed"
                        tail = (buf.getvalue() or "").strip().splitlines()[-6:]
                        job["message"] = "快剪失败：" + (" / ".join(tail) or f"退出码 {rc}")
            except Exception as exc:  # 后台线程不能把异常吞掉
                with _QUICK_JOBS_LOCK:
                    job["finished_at"] = time.time()
                    job["state"] = "failed"
                    job["message"] = f"快剪出错：{type(exc).__name__}: {exc}"

        thread = threading.Thread(target=runner, name=f"fvs-quick-{job_id}",
                                  daemon=True)
        job["thread"] = thread
        thread.start()
        return _quick_job_snapshot(job)


def quick_cut_status(root: str | Path, job_id: str) -> dict[str, Any]:
    """查快剪任务状态；job_id 不存在抛 ValueError。"""
    with _QUICK_JOBS_LOCK:
        job = _QUICK_JOBS.get(str(job_id or ""))
        if job is None:
            raise ValueError("快剪任务不存在或已过期，请重新开始")
        return _quick_job_snapshot(job)


def handle_api(root: Path, action: str, payload: dict[str, Any]) -> dict[str, Any]:
    """API 分发（纯函数式，便于测试直接调用）。"""
    if action == "state":
        state = load_state(root)
        return {
            "settings": normalize_settings(state.get("settings")),
            "projects": _project_payload(root),
            "hidden_projects": _hidden_payload(root),
            "today": date.today().isoformat(),
            "root": str(root),
            "platforms": PLATFORMS, "durations": DURATIONS,
            "labels": {"audio": AUDIO_LABELS, "export": EXPORT_LABELS,
                       "grade": GRADE_LABELS, "subtitle_size": SUBTITLE_SIZE_LABELS},
        }
    if action == "discard_uploads":
        discard_uploads(root, [str(i) for i in payload.get("ids") or []])
        return {"ok": True}
    if action == "save_state":
        save_state({"settings": normalize_settings(payload.get("settings"))}, root)
        return {"ok": True}
    if action == "generate":
        quick_cut = bool(payload.get("quick_cut"))
        settings = normalize_settings(payload.get("settings"))
        if quick_cut:
            # 快剪不烧字幕：强制关掉，避免 project.json 留下自相矛盾的设置
            settings["subtitle_enabled"] = False
        upload_ids = [str(m) for m in payload.get("media") or []]
        if len(set(upload_ids)) != len(upload_ids):
            raise ValueError("素材重复添加了")
        media = [resolve_upload(root, uid) for uid in upload_ids]
        folder = generate_project(
            root, str(payload.get("dish") or ""), str(payload.get("date") or ""),
            str(payload.get("pinyin") or ""), media,
            str(payload.get("copy") or ""), settings, quick_cut=quick_cut)
        discard_uploads(root, upload_ids)  # 成功才清理临时，失败保留可重试
        save_state({"settings": settings}, root)
        cover = (folder / "output" / "cover.jpg").is_file()
        material_warnings: list[str] = []
        try:
            safety = _safety_module()
            manifest = safety.build_material_manifest(folder, write=True)
            material_warnings = safety.manifest_warning_texts(manifest)
        except Exception:
            material_warnings = []
        return {
            "folder": str(folder), "folder_name": folder.name, "cover": cover,
            "quick_cut": quick_cut,
            # 快剪项目不需要 WorkBuddy 指令：桌面端直接出片
            "instruction": "" if quick_cut else build_instruction(
                folder, str(payload.get("dish") or "").strip(), settings,
                copy_count=len(copy_lines(str(payload.get("copy") or ""))),
                cover_exists=cover),
            "material_warnings": material_warnings,
            "projects": _project_payload(root),
            "hidden_projects": _hidden_payload(root),
        }
    if action == "quick_cut":
        return start_quick_cut(
            root, str(payload.get("folder") or ""),
            preset=str(payload.get("preset") or "") or None,
            mode=str(payload.get("mode") or "") or None,
            audio=str(payload.get("audio") or "") or None)
    if action == "quick_cut_status":
        return quick_cut_status(root, str(payload.get("job_id") or ""))
    if action == "hardware":
        return detect_hardware()
    if action == "hide_project":
        return hide_project(root, str(payload.get("folder") or ""))
    if action == "clear_projects":
        return clear_projects(root)
    if action == "restore_project":
        return restore_project(root, str(payload.get("folder") or ""))
    if action == "restore_all_projects":
        return restore_all_projects(root)
    if action == "project_detail":
        return project_detail(root, str(payload.get("folder") or ""))
    if action == "save_project":
        return save_project(root, str(payload.get("folder") or ""), payload)
    if action == "shot_candidates":
        return shot_candidates_get(root, str(payload.get("folder") or ""))
    if action == "save_shot_choices":
        return shot_candidates_save(root, str(payload.get("folder") or ""), payload)
    if action == "apply_shot_choices":
        return shot_choices_apply(root, str(payload.get("folder") or ""))
    if action == "unlock_shot_plan":
        return shot_plan_unlock(root, str(payload.get("folder") or ""))
    if action in ("instruction", "open"):
        folder = resolve_project_folder(root, str(payload.get("folder") or ""))
        if action == "instruction":
            return {"instruction": instruction_from_project(folder)}
        target = folder / "output"
        return {"ok": open_folder(target if target.is_dir() else folder)}
    raise ValueError(f"未知接口：{action}")


PAGE_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>FoodVideoStudio 桌面端</title>
<style>
*{box-sizing:border-box}
body{font-family:"Microsoft YaHei","PingFang SC",sans-serif;margin:0;background:#faf3e7;color:#3d2c1e}
.wrap{display:flex;gap:18px;max-width:1180px;margin:0 auto;padding:20px 16px 32px;align-items:flex-start}
.side{width:262px;flex:none;position:sticky;top:20px}.main{flex:1;min-width:0}
.card{background:#fffdf8;border:1px solid #f0e2cc;border-radius:14px;padding:18px 20px;margin-bottom:16px;box-shadow:0 2px 10px rgba(120,72,20,.08)}
.card.invalid{border-color:#e03131;box-shadow:0 0 0 2px rgba(224,49,49,.15)}
h1{font-size:22px;margin:2px 0 16px;color:#5b3a1a}
h2{font-size:16px;margin:0 0 12px;color:#5b3a1a;display:flex;align-items:center;gap:9px}
.badge{display:inline-flex;align-items:center;justify-content:center;width:24px;height:24px;border-radius:50%;background:#e8dcc4;color:#8a6d3b;font-size:13px;font-weight:bold;flex:none}
.badge.done{background:#2f9e44;color:#fff}
.req{color:#e03131;font-weight:bold}
label{font-size:13px;color:#7a5c3d;display:block;margin-bottom:5px}
input[type=text],input[type=date],input[type=number],textarea,select{width:100%;padding:9px 11px;border:1px solid #ddc9a8;border-radius:8px;font-size:14px;background:#fff;color:#3d2c1e}
input:focus,textarea:focus,select:focus{outline:2px solid #f2b26b;border-color:#e8890c}
input:disabled{background:#f3ead8;color:#8a6d3b;cursor:not-allowed}
.proj{cursor:pointer}.proj:hover{border-color:#e0b978}
input.invalid{border-color:#e03131;box-shadow:0 0 0 2px rgba(224,49,49,.15)}
textarea{height:112px;resize:vertical;line-height:1.6}
textarea::placeholder{color:#bfae94}
.row{display:flex;gap:12px}.row>*{flex:1;min-width:0}
button{padding:8px 15px;border:1px solid #ddc9a8;background:#fff8ec;border-radius:8px;cursor:pointer;font-size:13px;color:#5b3a1a}
button:hover{background:#fdeed3}
.primary{background:linear-gradient(180deg,#f07300,#e8590c);color:#fff;border:none;font-size:17px;font-weight:bold;padding:15px 28px;width:100%;border-radius:12px;box-shadow:0 4px 14px rgba(232,89,12,.35)}
.primary:hover{background:linear-gradient(180deg,#e8590c,#d9480f)}
.primary:disabled{background:#d8cbb4;box-shadow:none;cursor:not-allowed;color:#fff8ec}
.item{display:flex;align-items:center;gap:8px;padding:7px 9px;border:1px solid #f0e2cc;border-radius:8px;margin-bottom:7px;font-size:13px;word-break:break-all;background:#fff}
.tag{flex:none;background:#fff0db;color:#c2570a;border-radius:20px;padding:2px 10px;font-size:12px;font-weight:bold}
.tag.ok{background:#e6f4ea;color:#1e7e34}.tag.wait{background:#fdf0d5;color:#a86a00}
.warn{color:#c92a2a;font-size:12px;margin-top:6px}
.hint{color:#a08b6d;font-size:12px;margin-top:6px}
.field-err{color:#e03131;font-size:13px;margin-top:7px;display:none;font-weight:bold}
.proj{padding:11px;border:1px solid #f0e2cc;border-radius:10px;margin-bottom:10px;font-size:13px;background:#fff}
.proj button{margin:7px 6px 0 0;padding:6px 11px}
.chk{display:inline-block;margin-right:14px;font-size:14px;color:#3d2c1e}
.chk input{accent-color:#e8590c;width:16px;height:16px;vertical-align:-2px}
#dropZone{border:2px dashed #e0b978;border-radius:12px;padding:26px 16px;text-align:center;background:#fff8ec;transition:background .15s,border-color .15s}
#dropZone.drag{background:#fdeed3;border-color:#e8590c}
.uploadBtn{background:linear-gradient(180deg,#f07300,#e8590c);color:#fff;border:none;font-size:16px;font-weight:bold;padding:13px 34px;border-radius:10px;box-shadow:0 3px 10px rgba(232,89,12,.3)}
.uploadBtn:hover{background:linear-gradient(180deg,#e8590c,#d9480f)}
.progress{height:7px;background:#f0e2cc;border-radius:4px;overflow:hidden;margin-top:6px}
.progress>div{height:100%;background:#e8590c;width:0;transition:width .15s}
#result{display:none}#instruction{height:260px;font-size:13px}
.err{color:#c92a2a;white-space:pre-wrap;margin-top:10px;font-size:14px}
.linkbtn{background:none;border:none;color:#c2570a;cursor:pointer;font-size:12px;padding:0;text-decoration:underline}
#dateWrap{display:none;margin-top:8px;max-width:200px}
select{text-overflow:ellipsis;white-space:nowrap;overflow:hidden}
</style></head><body><div class="wrap">
<div class="side"><div class="card"><h2>已有项目<button id="clearProjectsBtn" style="margin-left:auto;font-size:12px;padding:5px 10px" onclick="clearProjects()">一键清除</button></h2><div id="projects"></div><div class="hint">移除只隐藏左侧展示，项目文件夹原地不动；真删文件夹请手动删</div><div id="hiddenWrap" style="display:none;margin-top:10px"><button class="linkbtn" id="hiddenToggle" onclick="toggleHidden()"></button><div id="hiddenProjects" style="display:none;margin-top:8px"></div></div></div></div>
<div class="main">
<h1 id="pageTitle">🍳 FoodVideoStudio 新建菜品</h1>
<div class="hint" id="hwInfo" style="margin:-8px 0 14px"></div>
<div style="margin-bottom:12px"><button id="newBtn" onclick="newProject()" style="display:none">＋ 新建菜品</button></div>
<div class="card" id="cardDish"><h2><span class="badge" id="badge1">1</span>菜名 <span class="req">*</span></h2><div class="row">
<div><label>菜名 <span class="req">*</span></label><input type="text" id="dish" placeholder="如：红烧肉"></div>
<div><label>拼音（手动填写） <span class="req">*</span></label><input type="text" id="pinyin" placeholder="如：hongshaorou（小写字母/数字/下划线）" autocomplete="off" spellcheck="false"></div></div>
<div class="hint"><span id="folderPreview"></span> <button class="linkbtn" onclick="toggleDate()">改日期</button></div>
<div id="dateWrap"><label>日期</label><input type="date" id="date"></div>
<div class="field-err" id="dishErr">请填写菜名</div>
<div class="field-err" id="pinyinErr">请填写拼音</div></div>

<div class="card" id="cardMedia"><h2><span class="badge" id="badge2">2</span>素材 <span class="req">*</span><span style="font-size:13px;color:#a08b6d;font-weight:normal">首条=开头成品，末条=结尾成品，中间=制作过程，至少 3 条</span></h2>
<div id="dropZone">
<button class="uploadBtn" onclick="document.getElementById('fileInput').click()">⬆ 上传素材</button>
<div class="hint" style="margin-top:9px">点击选择视频（可多选），或把视频文件直接拖到这里<br>按选择顺序编号，生成时自动存进项目 input\original 文件夹</div>
<input type="file" id="fileInput" accept="video/*" multiple style="display:none"></div>
<div id="mediaList" style="margin-top:12px"></div>
<div style="text-align:right"><button id="clearMediaBtn" onclick="clearMedia()" style="display:none">清空素材</button></div>
<div class="field-err" id="mediaErr">请添加至少 3 条素材</div></div>

<div class="card" id="cardCopy"><h2><span class="badge" id="badge3">3</span>文案 <span style="font-size:13px;color:#a08b6d;font-weight:normal" id="copySub">一行一句，固定不可改；留空 = 不要字幕</span></h2>
<div style="margin-bottom:10px"><label class="chk"><input type="checkbox" id="quickMode" onchange="onQuickMode()"> <b>只拼接 + 调色（一键快剪，不用 AI 选镜）</b></label>
<div class="hint" id="quickHint" style="margin-top:4px">勾上后不需要文案，生成项目后直接在本机出片（output/quick_cut.mp4），不用再粘贴指令给 WorkBuddy。素材会整条拼接，不做裁剪。</div></div>
<div id="copyBody">
<textarea id="copy" placeholder="留空就是不要字幕（AI 只按画面挑镜头）。要字幕就一行一句写：&#10;五花肉切大块，冷水下锅焯水&#10;冰糖小火炒出枣红色&#10;下肉翻炒上色"></textarea>
<div class="hint" id="copyHint"></div>
<div class="field-err" id="copyErr">请填写文案（一行一句）</div></div></div>

<div class="card"><h2><span class="badge">4</span>设置<span style="font-size:13px;color:#a08b6d;font-weight:normal">都有默认值，不改也能直接生成</span></h2><div class="row">
<div><label>声音</label><select id="audio_mode"></select></div>
<div><label>分辨率/导出</label><select id="export_mode"></select></div>
<div><label>调色</label><select id="grade_preset"></select></div>
<div><label>目标时长(秒，可自定义 10–180)</label><input type="number" id="target_duration_sec" min="10" max="180" step="1" list="durationPresets"><datalist id="durationPresets"></datalist></div></div>
<div class="row" style="margin-top:12px">
<div><label class="chk"><input type="checkbox" id="subtitle_enabled"> 烧录字幕</label>
<select id="subtitle_size" style="width:90px;display:inline-block"></select></div>
<div><label>开头标题字（可空）</label><input type="text" id="title_text" placeholder="如：红烧肉"></div></div>
<div style="margin-top:12px"><label class="chk"><input type="checkbox" id="allow_skip_sources"> <b>允许整条丢弃不用的素材</b>（AI 选镜和人工确认都生效）</label>
<div class="hint" style="margin-top:4px">默认每条中间素材都必须至少出现一次（AI 选镜和人工确认都一样）。勾上后可以把拍得不好的整条扔掉——想「只挑需要的」就勾上。</div></div>
<div style="margin-top:12px"><label>发布平台</label><div id="platforms"></div></div></div>

<button class="primary" id="generateBtn" onclick="generate()" disabled>生成项目 + WorkBuddy 指令</button>
<div class="hint" id="genHint" style="text-align:center"></div>
<div class="err" id="error"></div>
<div class="card" id="result"><h2 id="resultTitle">✅ 项目已生成</h2>
<div class="hint" id="resultInfo"></div>
<div id="quickBox" style="display:none">
<div class="hint" id="quickStatus" style="font-size:14px;color:#5b3a1a;margin:8px 0"></div>
<div class="row" style="margin-top:10px"><button id="quickOpenBtn" onclick="openOutput()" disabled>打开成片文件夹</button>
<button onclick="quickRetry()">重新快剪</button></div>
<div class="hint">快剪成片叫 quick_cut.mp4（4K 素材会出 quick_cut_4k.mp4），可以直接上传；它不走九阶段质检，也不叫 final.mp4。</div>
</div>
<div id="instrBox">
<textarea id="instruction" readonly></textarea>
<div class="row" style="margin-top:10px"><button onclick="copyInstruction()">📋 一键复制指令</button>
<button onclick="openOutput()">打开成片文件夹</button></div>
<div class="hint">把指令粘贴到 WorkBuddy 即可开跑。模型建议：验收期 DeepSeek-V4.1-flash 全程，日常跑量 Hy4.1-flash 全程，中途不要切换。</div></div>
<div id="shotBox" style="display:none;margin-top:14px">
<h2 style="font-size:15px;margin:0 0 8px">🎬 候选镜头确认（AI 已初筛）</h2>
<div class="hint" id="shotSummary" style="margin-bottom:8px"></div>
<div id="shotList" style="max-height:340px;overflow-y:auto;border:1px solid #f0e2cc;border-radius:8px;padding:8px;background:#fffdf8"></div>
<div class="row" style="margin-top:10px">
<button onclick="shotSave(false)">💾 保存选择</button>
<button onclick="shotSave(true)" style="background:#2b8a3e;color:#fff">✅ 确认并锁定剪辑计划</button>
<button onclick="shotReload()">🔄 刷新</button>
<button onclick="shotUseRecommended(false)">♻ 恢复推荐默认</button>
<button onclick="shotUnlock()" id="shotUnlockBtn" style="display:none">🔓 解除人工锁定（改用模型选镜）</button>
</div>
<div class="hint" style="margin-top:6px">删除不喜欢的镜头、调整顺序和起止时间（每段 0.8-3.5 秒）；确认后生成剪辑计划，再让流水线跑 PLAN → SUBTITLES → RENDER → QC → DELIVER。</div>
</div>
</div></div>
<script>
const TOKEN = new URLSearchParams(location.search).get("token") || "";
let media = [], lastFolder = "", editingFolder = "", originalCopy = "", todayStr = "", initData = null;
let touched = {dish:false, pinyin:false, media:false, copy:false};
async function api(action, payload) {
  const r = await fetch("/api/" + action, {method:"POST",
    headers:{"Content-Type":"application/json","X-FVS-Token":TOKEN},
    body: JSON.stringify(payload || {})});
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || ("请求失败 " + r.status));
  return data;
}
const $ = id => document.getElementById(id);
function fillSelect(id, labels, value) {
  $(id).innerHTML = Object.entries(labels).map(([k,v]) =>
    `<option value="${k}" ${k===String(value)?"selected":""}>${v}</option>`).join("");
}
function applySettings(st) {
  $("audio_mode").value = st.audio_mode; $("export_mode").value = st.export_mode;
  $("grade_preset").value = st.grade_preset; $("subtitle_size").value = st.subtitle_size;
  $("target_duration_sec").value = String(st.target_duration_sec);
  $("subtitle_enabled").checked = st.subtitle_enabled;
  $("allow_skip_sources").checked = !!st.allow_skip_sources;
  $("title_text").value = st.title_text || "";
  document.querySelectorAll(".plat").forEach(c => c.checked = st.platforms.includes(c.value));
}
async function init() {
  const s = await api("state");
  initData = s; todayStr = s.today;
  $("date").value = s.today;
  fillSelect("audio_mode", s.labels.audio, s.settings.audio_mode);
  fillSelect("export_mode", s.labels.export, s.settings.export_mode);
  fillSelect("grade_preset", s.labels.grade, s.settings.grade_preset);
  fillSelect("subtitle_size", s.labels.subtitle_size, s.settings.subtitle_size);
  $("durationPresets").innerHTML = s.durations.map(d =>
    `<option value="${d}">`).join("");
  $("target_duration_sec").value = s.settings.target_duration_sec;
  $("subtitle_enabled").checked = s.settings.subtitle_enabled;
  $("allow_skip_sources").checked = !!s.settings.allow_skip_sources;
  $("title_text").value = s.settings.title_text || "";
  $("platforms").innerHTML = s.platforms.map(p =>
    `<label class="chk"><input type="checkbox" class="plat" value="${p}"
     ${s.settings.platforms.includes(p)?"checked":""}> ${p}</label>`).join("");
  renderProjects(s.projects); renderHidden(s.hidden_projects); updatePreview(); updateCopyHint(); validate();
}
function renderProjects(list) {
  projectList = list;
  $("clearProjectsBtn").style.display = list.length ? "" : "none";
  $("projects").innerHTML = list.length ? list.map(p => `
    <div class="proj" onclick="loadProject('${escJs(p.folder)}')" title="点击恢复到表单编辑">
    <b>${escHtml(p.dish)}</b> <span class="tag ${p.status==="已交付"?"ok":"wait"}">${p.status}</span>
    <div class="hint">${escHtml(p.folder)}</div>
    ${(p.delivery_reasons && p.delivery_reasons.length) ? '<div class="hint" style="color:#c92a2a">⚠ ' + escHtml(p.delivery_reasons[0]) + (p.delivery_reasons.length > 1 ? " 等 " + p.delivery_reasons.length + " 项" : "") + '</div>' : ""}
    <div style="display:flex;justify-content:space-between;margin-top:7px">
    <button style="margin:0" onclick="event.stopPropagation();openProj('${escJs(p.folder)}')">打开成片文件夹</button>
    <button style="margin:0" onclick="event.stopPropagation();hideProject('${escJs(p.folder)}')">移除展示</button></div>
    <button style="margin:7px 0 0;width:100%" onclick="event.stopPropagation();quickCutProject('${escJs(p.folder)}')">⚡ 快剪（拼接 + 调色出片）</button></div>`).join("")
    : '<div class="hint">暂无项目</div>';
}
let projectList = [], hiddenList = [], hiddenOpen = false;
function renderHidden(list) {
  hiddenList = list || [];
  $("hiddenWrap").style.display = hiddenList.length ? "" : "none";
  $("hiddenToggle").textContent = (hiddenOpen ? "▾" : "▸") + " 已隐藏（" + hiddenList.length + "）";
  $("hiddenProjects").style.display = hiddenOpen ? "" : "none";
  $("hiddenProjects").innerHTML = hiddenList.map(p => `
    <div class="proj"><b>${escHtml(p.dish)}</b> <span class="tag ${p.status==="已交付"?"ok":"wait"}">${p.status}</span>
    <div class="hint">${escHtml(p.folder)}</div>
    <button onclick="restoreProject('${escJs(p.folder)}')">恢复展示</button></div>`).join("") +
    (hiddenList.length > 1 ? '<button onclick="restoreAll()">全部恢复</button>' : "");
}
function toggleHidden() { hiddenOpen = !hiddenOpen; renderHidden(hiddenList); }
async function hideProject(folder) {
  try {
    const r = await api("hide_project", {folder});
    renderProjects(r.projects); renderHidden(r.hidden_projects);
  } catch(e) { $("error").textContent = "⚠ " + e.message; }
}
async function clearProjects() {
  if (!projectList.length) { alert("暂无项目"); return; }
  if (!confirm("一键清除左侧展示？共 " + projectList.length +
      " 个项目将隐藏，文件夹原地不动，可在「已隐藏」里恢复。")) return;
  try {
    const r = await api("clear_projects");
    renderProjects(r.projects); renderHidden(r.hidden_projects);
  } catch(e) { $("error").textContent = "⚠ " + e.message; }
}
async function restoreProject(folder) {
  try {
    const r = await api("restore_project", {folder});
    renderProjects(r.projects); renderHidden(r.hidden_projects);
  } catch(e) { $("error").textContent = "⚠ " + e.message; }
}
async function restoreAll() {
  try {
    const r = await api("restore_all_projects");
    renderProjects(r.projects); renderHidden(r.hidden_projects);
  } catch(e) { $("error").textContent = "⚠ " + e.message; }
}
async function loadProject(folder) {
  try {
    discard(media.map(m=>m.id));
    const d = await api("project_detail", {folder});
    editingFolder = d.folder; lastFolder = d.folder; originalCopy = d.copy;
    $("dish").value = d.dish; $("pinyin").value = d.pinyin; $("date").value = d.date;
    $("dish").disabled = $("pinyin").disabled = $("date").disabled = true;
    $("copy").value = d.copy;
    applySettings(d.settings);
    media = d.media.map(m => ({existing:m.existing, name:m.name, size:m.size,
      summary:m.summary || "", id:null, uploading:false, error:""}));
    touched = {dish:false, pinyin:false, media:false, copy:false};
    $("pageTitle").textContent = "🍳 编辑：" + d.dish;
    $("generateBtn").textContent = "保存修改并生成指令";
    // 已有项目不走「新建快剪」：重跑快剪用左侧项目上的「⚡ 快剪」按钮
    $("quickMode").checked = false; $("quickMode").disabled = true;
    onQuickMode();
    $("newBtn").style.display = "inline-block";
    $("result").style.display = "none"; $("error").textContent = "";
    updatePreview(); renderMedia();
    shotReload();
    window.scrollTo({top:0, behavior:"smooth"});
  } catch(e) { $("error").textContent = "⚠ " + e.message; }
}
async function newProject() {
  discard(media.map(m=>m.id));
  editingFolder = ""; originalCopy = ""; media = [];
  $("dish").value = ""; $("pinyin").value = ""; $("copy").value = "";
  $("date").value = todayStr;
  $("dish").disabled = $("pinyin").disabled = $("date").disabled = false;
  try { const s = await api("state"); initData = s; applySettings(s.settings);
    renderProjects(s.projects); renderHidden(s.hidden_projects); } catch(e) {}
  touched = {dish:false, pinyin:false, media:false, copy:false};
  $("pageTitle").textContent = "🍳 FoodVideoStudio 新建菜品";
  $("generateBtn").textContent = "生成项目 + WorkBuddy 指令";
  $("quickMode").disabled = false;
  onQuickMode();
  $("newBtn").style.display = "none";
  $("result").style.display = "none"; $("error").textContent = "";
  shotData = null; if ($("shotBox")) $("shotBox").style.display = "none";
  updatePreview(); renderMedia();
}
function toggleDate(){ const w=$("dateWrap");
  w.style.display = w.style.display==="block" ? "none" : "block"; }
$("dish").addEventListener("input", () => { touched.dish = true; validate(); });
$("pinyin").addEventListener("input", () => {
  touched.pinyin = true;
  const el = $("pinyin"), pos = el.selectionStart;
  el.value = el.value.toLowerCase();  // 输入自动转小写
  try { el.setSelectionRange(pos, pos); } catch(e) {}
  updatePreview(); validate(); });
$("date").addEventListener("change", updatePreview);
function updatePreview() {
  $("folderPreview").textContent = editingFolder
    ? "编辑项目 projects\\" + editingFolder + "（菜名/拼音/日期已锁定，素材在 input\\original）"
    : "将创建文件夹 projects\\" + ($("date").value || "今天") +
      "_" + ($("pinyin").value || "拼音") + "，素材自动复制进去";
}
function copyCount(){ return $("copy").value.split(/\n/).filter(x=>x.trim()).length; }
function isQuick(){ return $("quickMode").checked; }
function onQuickMode() {
  const q = isQuick();
  $("copyBody").style.display = q ? "none" : "";
  $("copySub").textContent = q ? "快剪模式：不需要文案" : "一行一句，固定不可改；留空 = 不要字幕";
  $("mediaErr").textContent = q ? "请添加至少 1 条素材" : "请添加至少 3 条素材";
  if (q) $("subtitle_enabled").checked = false;
  $("subtitle_enabled").disabled = q;
  $("subtitle_size").disabled = q;
  $("title_text").disabled = q;
  $("target_duration_sec").disabled = q;
  $("allow_skip_sources").disabled = q;
  touched.copy = false;
  validate();
}
function validate() {
  const dishOk = !!$("dish").value.trim();
  const py = $("pinyin").value.trim();
  const pinyinOk = /^[a-z0-9_]+$/.test(py) && /[a-z0-9]/.test(py);
  const quick = isQuick();
  const minMedia = quick ? 1 : 3;
  const mediaOk = media.length >= minMedia && media.every(m=>(m.id||m.existing) && !m.uploading && !m.error);
  // 字幕可空：文案留空是允许的（= 不要字幕），不再算缺项
  const copyOk = true;
  const show = (card, err, ok, isTouched) => {
    const bad = !ok && isTouched;
    $(card).classList.toggle("invalid", bad);
    $(err).style.display = bad ? "block" : "none"; };
  // 菜名与拼音同卡：任一已触碰且不合法，卡片红框；各自红字/红框单独提示
  const dishBad = !dishOk && touched.dish, pyBad = !pinyinOk && touched.pinyin;
  $("cardDish").classList.toggle("invalid", dishBad || pyBad);
  $("dishErr").style.display = dishBad ? "block" : "none";
  $("dish").classList.toggle("invalid", dishBad);
  $("pinyin").classList.toggle("invalid", pyBad);
  $("pinyinErr").textContent = !py ? "请填写拼音" : "拼音只能用小写字母、数字和下划线";
  $("pinyinErr").style.display = pyBad ? "block" : "none";
  show("cardMedia","mediaErr",mediaOk,touched.media);
  show("cardCopy","copyErr",copyOk,touched.copy);
  const badge = (id, ok, n) => { $(id).className = "badge" + (ok ? " done" : "");
    $(id).textContent = ok ? "✓" : n; };
  badge("badge1", dishOk && pinyinOk, 1); badge("badge2", mediaOk, 2); badge("badge3", copyOk, 3);
  const allOk = dishOk && pinyinOk && mediaOk && copyOk;
  $("generateBtn").disabled = !allOk;
  if (!editingFolder) {
    $("generateBtn").textContent = quick ? "生成项目 + 一键快剪" : "生成项目 + WorkBuddy 指令";
  }
  const missing = [!dishOk&&"菜名", !py&&"拼音", (py&&!pinyinOk)&&"拼音格式（小写字母/数字/下划线）",
    !mediaOk&&(quick?"至少1条素材":"至少3条素材"), !copyOk&&"文案"].filter(Boolean);
  $("genHint").textContent = allOk ? "" : "还差：" + missing.join("、");
  return allOk;
}
function role(i) { return media.length && i===0 ? "开头成品" :
  (i===media.length-1 ? "结尾成品" : "制作过程"); }
function escHtml(s){ return String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;")
  .replace(/>/g,"&gt;").replace(/"/g,"&quot;"); }
function escJs(s){ return String(s).replace(/\\/g,"\\\\").replace(/'/g,"\\'")
  .replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;")
  .replace(/"/g,"&quot;"); }
function fmtSize(n){ if(!n && n!==0) return "";
  return n>=1048576 ? (n/1048576).toFixed(1)+" MB" : Math.max(1,Math.round(n/1024))+" KB"; }
function renderMedia() {
  $("mediaList").innerHTML = media.map((m,i) => `
    <div class="item"><span class="tag">${String(i+1).padStart(2,"0")} ${role(i)}</span>
    <span style="flex:1">${escHtml(m.name)} <span class="hint">${fmtSize(m.size)}</span>
    <div class="hint">${m.error ? '<span class="warn">⚠ '+escHtml(m.error)+'</span>' :
      m.uploading ? "上传中 "+(m.progress||0)+"%" : escHtml(m.summary||"")}</div>
    ${m.uploading ? `<div class="progress"><div style="width:${m.progress||0}%"></div></div>` : ""}</span>
    <button onclick="move(${i},-1)">↑</button><button onclick="move(${i},1)">↓</button>
    <button onclick="removeMedia(${i})">删除</button></div>`).join("") ||
    '<div class="hint">还没有素材：点「上传素材」选择，或把视频拖进来</div>';
  $("clearMediaBtn").style.display = media.length ? "inline-block" : "none";
  updateCopyHint(); validate();
}
const VIDEO_EXTS = [".mp4",".mov",".mkv",".avi",".webm",".m4v",".mts",".m2ts"];
function uploadOne(item, file) {
  return new Promise(resolve => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/upload");
    xhr.setRequestHeader("X-FVS-Token", TOKEN);
    xhr.setRequestHeader("X-Filename", encodeURIComponent(file.name));
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.upload.onprogress = e => { if (e.lengthComputable) {
      item.progress = Math.round(e.loaded / e.total * 100); renderMedia(); } };
    xhr.onload = () => {
      try { const data = JSON.parse(xhr.responseText);
        if (xhr.status === 200) { item.id = data.id; item.name = data.name;
          item.size = data.size; item.summary = data.summary; }
        else item.error = data.error || ("上传失败 " + xhr.status);
      } catch(e) { item.error = "上传失败"; }
      item.uploading = false; renderMedia(); resolve(); };
    xhr.onerror = () => { item.error = "上传失败（连接中断）";
      item.uploading = false; renderMedia(); resolve(); };
    xhr.send(file);
  });
}
async function addFiles(fileList) {
  const files = [...fileList];
  if (!files.length) return;
  touched.media = true;
  const items = files.map(f => {
    const ext = f.name.slice(f.name.lastIndexOf(".")).toLowerCase();
    return {name:f.name, size:f.size, summary:"", id:null,
      uploading: VIDEO_EXTS.includes(ext), progress:0,
      error: VIDEO_EXTS.includes(ext) ? "" : "不是支持的视频格式"};
  });
  media.push(...items); renderMedia();
  for (let i=0;i<files.length;i++)
    if (items[i].uploading) await uploadOne(items[i], files[i]);
  renderMedia();
}
$("fileInput").addEventListener("change", e => { addFiles(e.target.files); e.target.value=""; });
const dz = $("dropZone");
["dragenter","dragover"].forEach(ev => dz.addEventListener(ev, e => {
  e.preventDefault(); dz.classList.add("drag"); }));
["dragleave","drop"].forEach(ev => dz.addEventListener(ev, e => {
  e.preventDefault(); dz.classList.remove("drag"); }));
dz.addEventListener("drop", e => addFiles(e.dataTransfer.files));
function move(i,d){ const j=i+d; if(j<0||j>=media.length) return;
  [media[i],media[j]]=[media[j],media[i]]; renderMedia(); }
function discard(ids){ ids = ids.filter(Boolean);
  if (ids.length) api("discard_uploads", {ids}).catch(()=>{}); }
function removeMedia(i){ touched.media = true;
  if (media[i].existing && !confirm(
      "删除项目里的素材副本「" + media[i].name + "」？\n原文件不受影响，保存后项目文件夹里这条会被删掉并重新编号。")) return;
  discard([media[i].id]); media.splice(i,1); renderMedia(); }
function clearMedia(){ touched.media = true;
  if (media.some(m=>m.existing) && !confirm(
      "清空全部素材？项目里的素材副本保存后会被删掉，原文件不受影响。")) return;
  discard(media.map(m=>m.id)); media = []; renderMedia(); }
$("copy").addEventListener("input", () => { touched.copy = true; updateCopyHint(); validate(); });
function updateCopyHint() {
  const n = copyCount();
  const mid = Math.max(media.length - 2, 0);
  $("copyHint").textContent = n === 0
    ? "没写文案 = 成片不要字幕，AI 只按画面挑镜头"
    : `文案 ${n} 句，中间制作素材 ${mid} 个` +
      (media.length>=3 && n!==mid ? "（不一致也可以，生成时会弹窗确认；模型按动作对齐）" : "");
}
$("target_duration_sec").addEventListener("change", () => {
  const el = $("target_duration_sec");
  let v = Number(el.value);
  if (!v || v < 10) v = 10;
  if (v > 180) v = 180;
  el.value = Math.round(v);
});
function settings() { return {
  audio_mode: $("audio_mode").value, export_mode: $("export_mode").value,
  grade_preset: $("grade_preset").value,
  target_duration_sec: Number($("target_duration_sec").value),
  subtitle_enabled: $("subtitle_enabled").checked,
  allow_skip_sources: $("allow_skip_sources").checked,
  subtitle_size: $("subtitle_size").value, title_text: $("title_text").value,
  platforms: [...document.querySelectorAll(".plat:checked")].map(c=>c.value) }; }
async function generate() {
  touched = {dish:true, pinyin:true, media:true, copy:true};
  if (!validate()) return;
  const quick = isQuick();
  const nCopy = copyCount(), nMid = Math.max(media.length - 2, 0);
  if (!quick && nCopy > 0 && nCopy !== nMid && !confirm(
      `文案 ${nCopy} 句，中间制作素材 ${nMid} 个，句数和素材数不一致。\n` +
      "不一致也可以生成：模型会按动作把文案对齐到素材，同一素材可拆多段，" +
      "没有文案的素材会无字幕出现。\n确定继续生成吗？")) return;
  $("error").textContent = "";
  try {
    if (editingFolder) {
      const copyChanged = $("copy").value.split(/\n/).map(x=>x.trim()).filter(Boolean).join("\n")
        !== originalCopy.split(/\n/).map(x=>x.trim()).filter(Boolean).join("\n");
      if (copyChanged && !confirm(
          "文案改了：保存后将切回模型选镜模式（plan_mode=model），旧选镜计划删除，WorkBuddy 需重新选镜对齐。\n确定保存吗？")) return;
      const r = await api("save_project", {folder:editingFolder,
        media:media.map(m=>m.existing ? {existing:m.existing} : {id:m.id}),
        copy:$("copy").value, settings:settings()});
      lastFolder = r.folder_name; originalCopy = r.detail.copy;
      media = r.detail.media.map(m => ({existing:m.existing, name:m.name,
        size:m.size, summary:m.summary || "", id:null, uploading:false, error:""}));
      $("result").style.display = "block";
      $("resultTitle").textContent = "✅ 已保存";
      $("resultInfo").textContent = "项目目录：" + r.folder +
        (r.copy_changed || r.media_changed ? "（文案/素材已变更，需重新选镜）" : "（未改文案/素材，冻结状态保留）");
      $("instruction").value = r.instruction;
      if (r.material_warnings && r.material_warnings.length) {
        $("error").textContent = "⚠ 素材提醒：" + r.material_warnings.join("；");
      }
      if (r.invalidated_delivery) {
        $("resultInfo").textContent += "（设置已变更，旧成片已标记失效，需重跑流水线）";
      }
      renderProjects(r.projects); renderHidden(r.hidden_projects); renderMedia();
      $("result").scrollIntoView({behavior:"smooth"});
      return;
    }
    const r = await api("generate", {dish:$("dish").value, date:$("date").value,
      pinyin:$("pinyin").value, media:media.map(m=>m.id),
      copy: quick ? "" : $("copy").value, settings:settings(), quick_cut: quick});
    lastFolder = r.folder_name;
    $("result").style.display = "block";
    $("resultTitle").textContent = quick ? "⚡ 快剪项目已生成" : "✅ 项目已生成";
    $("resultInfo").textContent = "项目目录：" + r.folder +
      (r.cover ? "（封面帧 output/cover.jpg 已截好）" : "");
    $("instruction").value = r.instruction || "";
    if (r.material_warnings && r.material_warnings.length) {
      $("error").textContent = "⚠ 素材提醒：" + r.material_warnings.join("；");
    }
    renderProjects(r.projects); renderHidden(r.hidden_projects);
    media = []; renderMedia();
    if (quick) {
      showQuickPanel(r.folder_name);
      await startQuick(r.folder_name);
    } else {
      $("quickBox").style.display = "none";
      $("instrBox").style.display = "block";
      shotReload();
    }
    $("result").scrollIntoView({behavior:"smooth"});
  } catch(e) { $("error").textContent = "⚠ " + e.message; }
}
let quickJob = "", quickTimer = null, quickFolder = "";
function showQuickPanel(folder) {
  quickFolder = folder; lastFolder = folder;
  $("result").style.display = "block";
  $("quickBox").style.display = "block";
  $("instrBox").style.display = "none";
  $("quickOpenBtn").disabled = true;
  $("quickStatus").textContent = "⏳ 正在启动快剪…";
}
async function startQuick(folder) {
  try {
    const r = await api("quick_cut", {folder});
    quickJob = r.id;
    pollQuick();
  } catch(e) { $("quickStatus").textContent = "❌ " + e.message; }
}
function pollQuick() {
  clearTimeout(quickTimer);
  quickTimer = setTimeout(async () => {
    try {
      const s = await api("quick_cut_status", {job_id: quickJob});
      renderQuick(s);
      if (s.state === "running") pollQuick();
    } catch(e) { $("quickStatus").textContent = "❌ " + e.message; }
  }, 1500);
}
function renderQuick(s) {
  const el = $("quickStatus");
  if (s.state === "running") {
    el.textContent = "⏳ " + s.message + "（已用 " + (s.elapsed_sec || 0) + " 秒，素材多或 4K 会久一点）";
  } else if (s.state === "done") {
    el.textContent = "✅ " + s.message + "（" + fmtSize(s.size_bytes) + "，用时 " + s.elapsed_sec + " 秒）";
    $("quickOpenBtn").disabled = false;
  } else {
    el.textContent = "❌ " + s.message;
  }
}
function quickRetry() { if (quickFolder) { showQuickPanel(quickFolder); startQuick(quickFolder); } }
async function quickCutProject(folder) {
  $("error").textContent = "";
  showQuickPanel(folder);
  $("resultTitle").textContent = "⚡ 快剪：" + folder;
  $("resultInfo").textContent = "按项目 project.json 的设置拼接 + 调色 + 导出";
  $("result").scrollIntoView({behavior:"smooth"});
  await startQuick(folder);
}
async function copyInstruction() {
  try { await navigator.clipboard.writeText($("instruction").value);
    alert("指令已复制，去 WorkBuddy 粘贴吧"); }
  catch(e) { $("instruction").select(); document.execCommand("copy");
    alert("指令已复制，去 WorkBuddy 粘贴吧"); }
}
async function regen(folder) { loadProject(folder); }
async function openProj(folder){ await api("open", {folder}); }
function openOutput(){ if(lastFolder) openProj(lastFolder); }

// ---- 候选镜头确认 ----
let shotData = null;
function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, m => (
  {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[m])); }
async function shotReload() {
  if (!lastFolder) { shotData = null; if ($("shotBox")) $("shotBox").style.display = "none"; return; }
  try {
    const r = await api("shot_candidates", {folder: lastFolder});
    shotData = r;
    if (!shotData.choices) shotData.choices = {kept:[], removed:[], order:[], time_overrides:{}, confirmed:false};
    if (!shotData.has_saved_choices && shotData.recommended && (shotData.recommended.order || []).length) {
      shotUseRecommended(true);  // 默认只选中满足护栏的推荐方案，其余在「已删除」里可恢复
    }
    renderShotBox();
  } catch(e) {
    shotData = null;
    if ($("shotBox")) $("shotBox").style.display = "none";
    if ($("shotSummary")) $("shotSummary").textContent = "❌ " + e.message;
  }
}
function shotKey(c) { return c.id || (c.source + "@" + c.start_sec); }
function shotSrcIndex(s) {
  const so = (shotData && shotData.source_order) || [];
  const i = so.indexOf(s);
  return i < 0 ? 1e6 : i;
}
function shotOrderBySourceTime(list) {
  return list.slice().sort((a, b) =>
    (shotSrcIndex(a.source) - shotSrcIndex(b.source)) || ((a.start_sec || 0) - (b.start_sec || 0)));
}
function shotStableBySource(list) {  // 保留同素材内的手动顺序，跨素材强制按文件名顺序
  return list.map((c, i) => [c, i])
             .sort((a, b) => (shotSrcIndex(a[0].source) - shotSrcIndex(b[0].source)) || (a[1] - b[1]))
             .map(x => x[0]);
}
function shotUseRecommended(silent) {
  const rec = (shotData.recommended && shotData.recommended.order) || [];
  if (!rec.length) {
    if (!silent) alert("⚠ 无法生成默认方案：" + ((shotData.recommended && shotData.recommended.reason) || "候选不足"));
    return;
  }
  const keep = new Set(rec);
  shotData.choices.removed = (shotData.candidates.all_candidates || [])
    .map(shotKey).filter(k => !keep.has(k));
  shotData.choices.order = rec.slice();
  shotData.choices.time_overrides = {};
  if (!silent) renderShotBox();
}
function shotFrameUrl(rel) {
  return "/frame?folder=" + encodeURIComponent(lastFolder) +
         "&name=" + encodeURIComponent(rel) + "&token=" + encodeURIComponent(TOKEN);
}
function shotRemovedList() {
  const cs = shotData.candidates, ch = shotData.choices || {};
  const removed = new Set(ch.removed || []);
  return cs.all_candidates.filter(c => removed.has(shotKey(c)));
}
function shotKeptList() {
  const cs = shotData.candidates, ch = shotData.choices || {};
  const removed = new Set(ch.removed || []);
  let kept = cs.all_candidates.filter(c => !removed.has(shotKey(c)));
  const order = ch.order || [];
  const pos = {}; order.forEach((k, i) => pos[k] = i);
  kept.sort((a, b) => {
    const pa = pos[shotKey(a)], pb = pos[shotKey(b)];
    if (pa !== undefined && pb !== undefined) return pa - pb;
    if (pa !== undefined) return -1;
    if (pb !== undefined) return 1;
    return (shotSrcIndex(a.source) - shotSrcIndex(b.source)) || ((a.start_sec || 0) - (b.start_sec || 0));
  });
  return kept;
}
function renderShotBox() {
  if (!shotData || !shotData.candidates || !shotData.candidates.all_candidates ||
      shotData.candidates.all_candidates.length === 0) {
    $("shotBox").style.display = "none"; return;
  }
  $("shotBox").style.display = "block";
  const cs = shotData.candidates, ch = shotData.choices || {};
  const kept = shotKeptList(), gone = shotRemovedList();
  const total = kept.reduce((s, c) => {
    const lv = ch.time_overrides && ch.time_overrides[shotKey(c)];
    return s + ((lv ? lv.end : c.end_sec) - (lv ? lv.start : c.start_sec));
  }, 0);
  const rec = shotData.recommended || {};
  const recNote = (rec.order && rec.order.length)
    ? `推荐默认 ${rec.order.length} 段；`
    : (rec.reason ? `无默认方案（${rec.reason}）；` : "");
  $("shotSummary").textContent =
    `共 ${cs.all_candidates.length} 个候选，保留 ${kept.length} 段约 ${total.toFixed(1)}s，已删除 ${gone.length} 个；` +
    recNote +
    `覆盖步骤：${(cs.coverage && cs.coverage.stages_covered || []).join(", ") || "无"}` +
    (shotData.choices_stale ? "（⚠ 候选已更新，请刷新后重新确认）" : "") +
    (shotData.lock_stale ? "（⚠ 人工锁定已过期：候选已更新，请重新确认或解除锁定）"
                         : (shotData.has_lock ? "（剪辑计划已人工锁定）" : "")) +
    (ch.confirmed ? "（已确认）" : "");
  if ($("shotUnlockBtn")) $("shotUnlockBtn").style.display = shotData.has_lock ? "inline-block" : "none";
  const row = (c, i) => {
    const key = shotKey(c);
    const lv = ch.time_overrides && ch.time_overrides[key];
    const start = lv ? lv.start : c.start_sec;
    const end = lv ? lv.end : c.end_sec;
    const img = c.thumb_rel
      ? `<img src="${shotFrameUrl(c.thumb_rel)}" style="width:80px;height:142px;object-fit:cover;border-radius:4px;vertical-align:middle;margin-right:8px">`
      : "";
    return `<div style="display:flex;align-items:center;padding:6px;border-bottom:1px dashed #f0e2cc">
      ${img}
      <div style="flex:1;min-width:0">
        <div style="font-size:13px"><b>${esc(c.source)}</b> · ${esc(c.narrative_stage || "other")} · 得分 <b style="color:#2b8a3e">${esc(c.final_score)}</b></div>
        <div style="font-size:11px;color:#8a6a3a">${esc((c.reasons || []).slice(0, 3).join("；"))}</div>
        <div style="font-size:12px;margin-top:2px">
          起 <input type="number" step="0.1" min="0" value="${start}" data-key="${esc(key)}" data-role="start" style="width:60px">
          止 <input type="number" step="0.1" min="0" value="${end}" data-key="${esc(key)}" data-role="end" style="width:60px">
          （时长 ${(end - start).toFixed(1)}s）
        </div>
      </div>
      <button onclick="shotMoveAt(${i},-1)" title="上移">↑</button>
      <button onclick="shotMoveAt(${i},1)" title="下移">↓</button>
      <button onclick="shotRemoveAt(${i})" style="margin-left:4px" title="删除">🗑</button>
    </div>`;
  };
  let html = kept.map(row).join("");
  if (gone.length) {
    html += `<div style="font-size:12px;color:#8a6a3a;margin:8px 0 4px">已删除（可恢复）：</div>` +
      gone.map((c, i) => `<div style="display:flex;align-items:center;padding:4px;opacity:.7">
        <div style="flex:1;font-size:12px">${esc(c.source)} · ${esc(c.narrative_stage || "other")} · ${c.start_sec}-${c.end_sec}s</div>
        <button onclick="shotRestoreAt(${i})">↩ 恢复</button></div>`).join("");
  }
  $("shotList").innerHTML = html;
}
function shotRemoveAt(i) {
  const list = shotKeptList(); const c = list[i]; if (!c) return;
  const rem = new Set(shotData.choices.removed || []);
  rem.add(shotKey(c));
  shotData.choices.removed = [...rem];
  shotData.choices.order = list.filter(x => shotKey(x) !== shotKey(c)).map(shotKey);
  renderShotBox();
}
function shotRestoreAt(i) {
  const c = shotRemovedList()[i]; if (!c) return;
  const rem = new Set(shotData.choices.removed || []);
  rem.delete(shotKey(c));
  shotData.choices.removed = [...rem];
  shotData.choices.order = shotOrderBySourceTime(shotKeptList()).map(shotKey);
  renderShotBox();
}
function shotMoveAt(i, d) {
  const list = shotKeptList(); const j = i + d;
  if (j < 0 || j >= list.length) return;
  [list[i], list[j]] = [list[j], list[i]];
  shotData.choices.order = list.map(shotKey);
  renderShotBox();
}
async function shotSave(confirmed) {
  if (!shotData || !lastFolder) return;
  const time_overrides = {};
  let bad = "";
  document.querySelectorAll("#shotList input[data-key]").forEach(inp => {
    const k = inp.dataset.key, role = inp.dataset.role;
    const v = Number(inp.value);
    if (inp.value === "" || !Number.isFinite(v)) { bad = bad || ("时间不是数字：" + inp.value); return; }
    if (!time_overrides[k]) time_overrides[k] = {};
    time_overrides[k][role] = v;
  });
  if (bad) { alert("⚠ " + bad); return; }
  const kept = shotStableBySource(shotKeptList());
  try {
    const r = await api("save_shot_choices", {
      folder: lastFolder,
      removed: shotData.choices.removed || [],
      kept: kept.map(shotKey),
      order: kept.map(shotKey),
      time_overrides,
      confirmed,
    });
    shotData.choices = r.choices;
    shotData.choices_stale = false;
    renderShotBox();
    if (!confirmed) { alert("💾 已保存选择"); return; }
    const a = await api("apply_shot_choices", {folder: lastFolder});
    shotData.has_lock = true;
    shotData.lock_stale = false;
    renderShotBox();
    alert("✅ 已锁定并生成剪辑计划：\n" + a.plan_path +
          "\n\n下一步在 WorkBuddy 让流水线跑 PLAN → SUBTITLES → RENDER → QC → DELIVER");
  } catch(e) { alert("❌ " + e.message); }
}
async function shotUnlock() {
  if (!shotData || !lastFolder) return;
  if (!confirm("解除人工锁定？\\n解除后模型可以重新选镜并改写 output/edit_plan.json（已生成的计划文件不会删除）。")) return;
  try {
    const r = await api("unlock_shot_plan", {folder: lastFolder});
    alert(r.unlocked ? "🔓 已解除人工锁定，可让 WorkBuddy 重新按模型选镜" : "当前没有人工锁定");
    shotReload();
  } catch(e) { alert("❌ " + e.message); }
}
init(); renderMedia();
api("hardware").then(h => {
  const parts = [h.cpu, ...(h.gpus || []), "渲染编码器 " + h.encoder_label];
  $("hwInfo").textContent = "本机：" + parts.filter(Boolean).join(" · ");
}).catch(() => {});
</script></body></html>
"""


def _frame_bytes(root: str | Path, folder: str, rel_name: str) -> tuple[bytes, str]:
    """Read a candidate thumbnail for GET /frame. Only files inside the
    project's work/frames directory are served (no traversal)."""
    project = resolve_project_folder(root, folder)
    frames_dir = (project / "work" / "frames").resolve()
    name = str(rel_name or "").replace("\\", "/")
    if not name or name.startswith("/") or ".." in name.split("/") or ":" in name:
        raise ValueError("bad frame name")
    target = (frames_dir / name).resolve()
    if frames_dir not in target.parents or not target.is_file():
        raise ValueError("frame not found")
    suffix = target.suffix.lower()
    ctype = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}.get(suffix)
    if ctype is None:
        raise ValueError("not an image")
    return target.read_bytes(), ctype


def make_server(root: str | Path = ROOT, port: int = 0,
                token: str | None = None) -> tuple[ThreadingHTTPServer, str]:
    """建本地服务（不启动循环）；返回 (server, token)。port=0 随机端口。"""
    root = Path(root)
    token = token or secrets.token_urlsafe(16)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:  # 静默，不刷控制台
            pass

        def _send(self, code: int, body: bytes, content_type: str) -> None:
            try:
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except ConnectionError:
                # 浏览器在回包前断开（刷新/关页/取消请求，WinError 10053）：
                # 连接已经没了，静默收尾，不刷 traceback。
                pass

        def _json(self, code: int, data: dict[str, Any]) -> None:
            self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")

        def _authorized(self) -> bool:
            query = parse_qs(urlparse(self.path).query)
            header_tok = self.headers.get("X-FVS-Token") or ""
            query_tok = query.get("token", [""])[0] or ""
            return (secrets.compare_digest(header_tok, token)
                    or secrets.compare_digest(query_tok, token))

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path in ("/", "/index.html"):
                if not self._authorized():
                    self._send(403, "Forbidden".encode(), "text/plain")
                    return
                self._send(200, PAGE_HTML.encode("utf-8"),
                           "text/html; charset=utf-8")
            elif parsed.path == "/frame":
                if not self._authorized():
                    self._send(403, "Forbidden".encode(), "text/plain")
                    return
                query = parse_qs(parsed.query)
                try:
                    body, ctype = _frame_bytes(
                        root, (query.get("folder") or [""])[0],
                        (query.get("name") or [""])[0])
                except (ValueError, OSError):
                    self._send(404, b"Not Found", "text/plain")
                    return
                self._send(200, body, ctype)
            else:
                self._send(404, b"Not Found", "text/plain")

        def do_POST(self) -> None:
            if not self._authorized():
                self._json(403, {"error": "token 不对，请从启动窗口打开的页面操作"})
                return
            action = urlparse(self.path).path.removeprefix("/api/")
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if action == "upload":
                    filename = self.headers.get("X-Filename") or ""
                    try:
                        safe_upload_name(filename)
                        if length <= 0:
                            raise ValueError("上传文件为空")
                    except ValueError:
                        remaining = length  # 排空请求体再回错误，避免连接异常
                        while remaining > 0:
                            chunk = self.rfile.read(min(1024 * 1024, remaining))
                            if not chunk:
                                break
                            remaining -= len(chunk)
                        raise
                    self._json(200, store_upload(root, filename, self.rfile, length))
                    return
                if length < 0 or length > _MAX_JSON_BODY:
                    raise ValueError("请求体过大")
                payload = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(payload, dict):
                    raise ValueError("请求格式不对")
                self._json(200, handle_api(root, action, payload))
            except ConnectionError:
                # 客户端已断开（读请求体时被掐断等）：连接没了，不再回 400
                return
            except (ValueError, FileExistsError, OSError) as exc:
                try:
                    self._json(400, {"error": str(exc)})
                except ConnectionError:
                    pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    return server, token


def main() -> int:
    port = int(os.environ.get("FVS_DESKTOP_PORT") or 8765)
    try:
        server, token = make_server(ROOT, port)
    except OSError:
        server, token = make_server(ROOT, 0)  # 固定端口被占就随机
    url = f"http://127.0.0.1:{server.server_address[1]}/?token={token}"
    print(f"FoodVideoStudio 桌面端已启动：{url}")
    print("浏览器应自动打开；没打开就手动复制上面的地址。用完关掉本窗口即可。")
    try:
        webbrowser.open(url)
    except Exception:
        pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

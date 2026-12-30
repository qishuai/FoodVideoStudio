#!/usr/bin/env python3
"""Bootstrap runtime environment for FoodVideoStudio desktop launcher (stdlib only).

Checks whether ffmpeg, ffprobe, and required filters (zscale, tonemap, loudnorm,
ass) are available. When everything is already present, exits immediately with
no network access. When something is missing on Windows, automatically tries:
  1) winget install Gyan.FFmpeg (when winget is available)
  2) Direct download of BtbN win64-gpl zip into
     %LOCALAPPDATA%\\FoodVideoStudio\\ffmpeg\\bin (no admin rights required)
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable, Iterable

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import fvs_common  # noqa: E402

REQUIRED_FILTERS = ("zscale", "tonemap", "loudnorm", "ass")
FFMPEG_ZIP_URL = (
    "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
    "ffmpeg-master-latest-win64-gpl.zip"
)


def portable_ffmpeg_bin_dir() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        return Path(local_app_data) / "FoodVideoStudio" / "ffmpeg" / "bin"
    return Path.home() / ".foodvideostudio" / "ffmpeg" / "bin"


def list_ffmpeg_filters(ffmpeg_path: str, timeout: int = 30) -> set[str]:
    res = subprocess.run(
        [ffmpeg_path, "-hide_banner", "-filters"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if res.returncode != 0:
        return set()
    filters: set[str] = set()
    for line in res.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            filters.add(parts[1])
    return filters


def check_media_env(
    find_tool_fn: Callable[[str], str | None] | None = None,
    list_filters_fn: Callable[[str], set[str]] | None = None,
    required_filters: Iterable[str] = REQUIRED_FILTERS,
) -> dict[str, object]:
    """Return status dict describing ffmpeg, ffprobe, and required filters."""
    finder = find_tool_fn or fvs_common.find_tool
    filter_lister = list_filters_fn or list_ffmpeg_filters

    ffmpeg = finder("ffmpeg")
    ffprobe = finder("ffprobe")
    missing_tools: list[str] = []
    if not ffmpeg:
        missing_tools.append("ffmpeg")
    if not ffprobe:
        missing_tools.append("ffprobe")

    missing_filters: list[str] = []
    if ffmpeg:
        try:
            available = filter_lister(ffmpeg)
        except Exception:
            available = set()
        missing_filters = [name for name in required_filters if name not in available]

    return {
        "ready": not missing_tools and not missing_filters,
        "ffmpeg": ffmpeg,
        "ffprobe": ffprobe,
        "missing_tools": missing_tools,
        "missing_filters": missing_filters,
    }


def _try_winget_install_ffmpeg() -> bool:
    winget = shutil.which("winget")
    if not winget:
        return False
    print("[环境检查] 尝试使用 winget 自动安装 FFmpeg (Gyan.FFmpeg)...")
    cmd = [
        winget,
        "install",
        "--id",
        "Gyan.FFmpeg",
        "-e",
        "--source",
        "winget",
        "--accept-package-agreements",
        "--accept-source-agreements",
    ]
    try:
        res = subprocess.run(cmd, timeout=600)
        return res.returncode == 0
    except Exception as exc:
        print(f"[环境检查] winget 安装失败：{exc}")
        return False


def _download_file(url: str, dest: Path, timeout: int = 120) -> None:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "FoodVideoStudio-Bootstrap/1.0"},
    )
    last_pct = -1
    downloaded = 0
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        total_hdr = resp.headers.get("Content-Length")
        total = int(total_hdr) if total_hdr and total_hdr.isdigit() else 0
        with dest.open("wb") as out:
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                downloaded += len(chunk)
                if total > 0:
                    pct = int(downloaded * 100 / total)
                    if pct >= last_pct + 5 or pct == 100:
                        last_pct = pct
                        mb_done = downloaded / (1024 * 1024)
                        mb_total = total / (1024 * 1024)
                        print(
                            f"\r[环境检查] 正在下载 FFmpeg：{pct:3d}% ({mb_done:.1f}/{mb_total:.1f} MB)",
                            end="",
                            flush=True,
                        )
    if total > 0:
        print()


def extract_ffmpeg_bin_from_zip(zip_path: Path, target_bin_dir: Path) -> bool:
    """Extract ffmpeg/ffprobe binaries (and sibling dlls) from a release zip."""
    target_bin_dir.mkdir(parents=True, exist_ok=True)
    extracted_ffmpeg = False
    extracted_ffprobe = False
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            normalized = info.filename.replace("\\", "/")
            parts = normalized.split("/")
            if "bin" not in parts:
                continue
            filename = parts[-1]
            lower = filename.lower()
            if lower not in ("ffmpeg.exe", "ffprobe.exe") and not lower.endswith(".dll"):
                continue
            dest = target_bin_dir / filename
            with zf.open(info, "r") as src, dest.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            if lower == "ffmpeg.exe":
                extracted_ffmpeg = True
            elif lower == "ffprobe.exe":
                extracted_ffprobe = True
    return extracted_ffmpeg and extracted_ffprobe


def _try_direct_download_ffmpeg() -> bool:
    dest_bin = portable_ffmpeg_bin_dir()
    print(f"[环境检查] 尝试直接下载 FFmpeg 到：{dest_bin}")
    print(f"[环境检查] 下载源：{FFMPEG_ZIP_URL}")
    try:
        with tempfile.TemporaryDirectory(prefix="fvs_ffmpeg_") as tmp:
            zip_path = Path(tmp) / "ffmpeg.zip"
            _download_file(FFMPEG_ZIP_URL, zip_path)
            print("[环境检查] 下载完成，正在解压 ffmpeg / ffprobe...")
            ok = extract_ffmpeg_bin_from_zip(zip_path, dest_bin)
            if not ok:
                print("[环境检查] 压缩包内未找到完整的 ffmpeg.exe / ffprobe.exe。")
                return False
            print(f"[环境检查] 已安装到：{dest_bin}")
            return True
    except (urllib.error.URLError, OSError, zipfile.BadZipFile, TimeoutError) as exc:
        print(f"\n[环境检查] 直接下载失败：{exc}")
        return False


def main() -> int:
    # Ensure Windows console can display Chinese cleanly when possible.
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    status = check_media_env()
    if status["ready"]:
        print("[环境检查] OK：ffmpeg / ffprobe 及必需滤镜已就绪。")
        return 0

    missing_tools = list(status["missing_tools"])  # type: ignore[arg-type]
    missing_filters = list(status["missing_filters"])  # type: ignore[arg-type]
    if missing_tools:
        print(f"[环境检查] 缺少工具：{', '.join(missing_tools)}")
    if missing_filters:
        print(
            f"[环境检查] 当前 ffmpeg 缺少必需滤镜：{', '.join(missing_filters)} "
            f"（需要完整 GPL 版 FFmpeg）"
        )

    if os.name != "nt":
        print("[环境检查] 非 Windows 系统请自行安装完整版 FFmpeg 后重试。")
        return 1

    print("[环境检查] 正在自动下载安装 FFmpeg，请稍候（仅首次需要）...")
    installed = _try_winget_install_ffmpeg()
    if installed:
        status = check_media_env()
        if status["ready"]:
            print("[环境检查] 安装成功：ffmpeg / ffprobe 及必需滤镜已就绪。")
            return 0

    # Fallback: portable download into %LOCALAPPDATA%\FoodVideoStudio\ffmpeg\bin
    if _try_direct_download_ffmpeg():
        dest_bin = portable_ffmpeg_bin_dir()

        def _prefer_portable(name: str) -> str | None:
            candidate = dest_bin / (name + ".exe")
            if candidate.exists():
                return str(candidate)
            return fvs_common.find_tool(name)

        status = check_media_env(find_tool_fn=_prefer_portable)
        if status["ready"]:
            print("[环境检查] 安装成功：ffmpeg / ffprobe 及必需滤镜已就绪。")
            return 0

    print("[环境检查] 自动安装 FFmpeg 未完成。")
    print("  - 请检查网络连接后重新双击 启动桌面端.bat 重试；")
    print("  - 或手动安装完整版 FFmpeg 后运行 python scripts/doctor.py 验证。")
    print("  - 桌面端仍将继续打开（仅素材体检与封面截取暂不可用）。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

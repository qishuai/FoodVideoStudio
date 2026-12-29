# FoodVideoStudio 自动化脚本使用说明

所有脚本均仅依赖 **Python 3 标准库** 与本地 **`ffmpeg` / `ffprobe`**，无第三方 `pip` 依赖。

## 脚本清单
- `scripts/pipeline.py`：统一总控入口（`status` / `stage` / `run`）
- `scripts/fvs_common.py`：公共工具（配置、状态记录、FFprobe、SRT/ASS、路径安全校验）
- `scripts/stage_env.py`：阶段 `ENV` —— 检查 Python/FFmpeg/FFprobe 并执行真实 H.264 试编码 → `work/environment.json`
- `scripts/stage_media.py`：阶段 `MEDIA` —— 只读扫描 `input/original/` → `work/media_inventory.json`
- `scripts/stage_frames.py`：阶段 `FRAMES` —— 抽取代表帧并生成 `work/contact_sheet.jpg` → `work/frames_manifest.json`
- `scripts/stage_subtitles.py`：阶段 `SUBTITLES` —— 校验 `work/subtitle_evidence.json`（拦截缺失证据、纯 `INFERENCE`、低置信度 `<0.60`、`needs_user_confirmation=true`）并生成/验证 `output/subtitles.srt` → `work/subtitle_review.json`
- `scripts/stage_render.py`：阶段 `RENDER` —— 根据 `edit_plan.json` 裁切、9:16 适配（`cover` / `blur-pad`）、调色、变速、转场（`cut` / `fade` / `xfade`）、SRT→临时 ASS 硬烧录、静音去音轨 → `work/rendered_candidate.mp4`
- `scripts/stage_qc.py`：阶段 `QC` —— 完整解码、音轨数量检查、分辨率/帧率/编码、黑屏/静帧检测、字幕时间戳核验、抽查截图 `work/qc_frames/` → `output/validation_report.json`
- `scripts/stage_deliver.py`：阶段 `DELIVER` —— 仅在 QC 必需项全部 `PASSED` 后发布 `output/final.mp4`、生成 `output/preview.jpg` 与 `output/report.txt`

## 常用命令（PowerShell）

将 `python` 替换为你本机的 Python 3 路径（例如 `py -3`）：

```powershell
# 1. 前段检查与抽帧（ENV → MEDIA → FRAMES）
python scripts\pipeline.py run --project projects\2026-12-29_beibei_pumpkin_beef --from ENV --to FRAMES

# 2. 由 Agent/人工查看联系表后，编写：
#    - work\visual_analysis.json
#    - output\edit_plan.json（参考 templates\edit_plan.template.json）
#    - work\subtitle_evidence.json（参考 templates\subtitle_evidence.template.json）

# 3. 后段校验、渲染、质检与交付（SUBTITLES → RENDER → QC → DELIVER）
python scripts\pipeline.py run --project projects\2026-12-29_beibei_pumpkin_beef --from SUBTITLES --to DELIVER

# 单独重跑某个阶段
python scripts\pipeline.py stage QC --project projects\2026-12-29_beibei_pumpkin_beef

# 查看项目阶段状态
python scripts\pipeline.py status --project projects\2026-12-29_beibei_pumpkin_beef
```

## 字幕样式配置
字幕烧录样式在 `config/default.json` 的 `subtitle.style` 中调整（默认 `Microsoft YaHei`、`font_size: 72`、`outline: 4`、`margin_v: 260`）。

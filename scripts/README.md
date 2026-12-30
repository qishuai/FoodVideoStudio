# FoodVideoStudio 自动化脚本使用说明

所有脚本均仅依赖 **Python 3.10+ 标准库** 与本地 **`ffmpeg` / `ffprobe`**，无第三方 `pip` 依赖。
工具定位顺序：环境变量 `FVS_FFMPEG`/`FVS_FFPROBE` > `config/default.json` 的 `tools` > PATH > 常见安装目录（WinGet/Chocolatey/scoop 等），不依赖启动者账户的 PATH。先跑 `python scripts/doctor.py` 自检。

## 脚本清单
- `scripts/pipeline.py`：统一总控入口（`status` / `stage` / `run`）
- `scripts/fvs_common.py`：公共工具（配置、状态记录、FFprobe、`parse_copy`、SRT/ASS、路径与链接安全校验 `is_link`/`safe_rmtree`、`config_sha256`）
- `scripts/stage_env.py`：阶段 `ENV` —— 检查 Python/FFmpeg/FFprobe 并执行真实 H.264 试编码 → `work/environment.json`
- `scripts/stage_media.py`：阶段 `MEDIA` —— 只读扫描 `input/original/` → `work/media_inventory.json`
- `scripts/stage_frames.py`：阶段 `FRAMES` —— 抽取代表帧并生成 `work/contact_sheet.jpg` → `work/frames_manifest.json`
- `scripts/stage_subtitles.py`：阶段 `SUBTITLES` —— 校验 `work/subtitle_evidence.json`（拦截缺失证据、纯 `INFERENCE`、低置信度 `<0.60`、`needs_user_confirmation=true`）并生成/验证 `output/subtitles.srt` → `work/subtitle_review.json`
- `scripts/stage_render.py`：阶段 `RENDER` —— 根据 `edit_plan.json` 裁切、9:16 适配（`cover` / `blur-pad`）、调色、变速、转场（`cut` / `fade` / `xfade`+`acrossfade`）、SRT→临时 ASS 硬烧录（支持 `title_text` 开头标题字与 `subtitle_size` 字号）；`muted` 去音轨 / `retain` 保留原声 AAC；中间段近无损，无论是否烧字幕最终均按最终质量 + `minrate` 重编码；记录指纹到 `work/render_meta.json` → `work/rendered_candidate.mp4`
- `scripts/stage_qc.py`：阶段 `QC` —— 完整解码、音轨模式、分辨率/帧率/编码/码率下限、时长范围、黑屏/静帧、字幕时间戳、渲染指纹新鲜度、视觉签核（`work/visual_qc_review.json`）、抽查截图 `work/qc_frames/` → `output/validation_report.json`
- `scripts/stage_deliver.py`：阶段 `DELIVER` —— QC 必需项全部 `PASSED` 且指纹仍一致时，才按 `export_mode`（`dual`/`1080`/`4k`）原子发布成片（降尺度平台版前会检查 `libx264` 可用性）、生成 `output/preview.jpg` 与中文 `output/report.txt`；旧 1080 计划只出 `final.mp4`；失败不留新成片，并写 `STALE_WARNING.txt`
- `scripts/doctor.py`：环境自检（Python/ffmpeg/ffprobe/编码器/zscale/tonemap/loudnorm/ass 滤镜）
- `scripts/cleanup_project.py`：清理可再生中间文件（默认 dry-run，`--apply` 才删）
- `scripts/create_project.py`：新建菜品项目（TASK.md + project.json + copy.txt + input/original）；`--plan-mode model|rule`，默认 model
- `scripts/generate_plan.py`：rule 模式按固定规则生成 edit_plan（编号排序、首尾成品、copy.txt 精确区间绑镜头），PLAN 阶段缺计划时自动调用；model 模式（默认）不自动生成，模型写计划、校验通过后区间冻结回写 copy.txt 并切 rule

## 常用命令（PowerShell）

将 `python` 替换为你本机的 Python 3 路径（例如 `py -3`）：

```powershell
# 1. 前段检查与抽帧（ENV → MEDIA → FRAMES）
python scripts\pipeline.py run --project projects\2026-12-29_beibei_pumpkin_beef --from ENV --to FRAMES

# 2. 选镜（看 project.json 的 plan_mode，默认 model）：
#    - model：Agent 查看抽帧/联系表，把 copy.txt 每句文案对齐到动作时间点，编写
#      work\visual_analysis.json 和 output\edit_plan.json（参考 templates\edit_plan.template.json，
#      subtitle_text 与 copy.txt 逐字一致）；PLAN 通过后区间自动冻结回写 copy.txt 并切 rule。
#    - rule：copy.txt 已带精确区间时跳过本步，PLAN 阶段自动按规则生成 edit_plan。
#    字幕证据由代码按 copy.txt 自动生成（USER），一般不用手写 subtitle_evidence.json。

# 3. 后段校验、渲染、质检与交付（SUBTITLES → RENDER → QC → DELIVER）
python scripts\pipeline.py run --project projects\2026-12-29_beibei_pumpkin_beef --from SUBTITLES --to DELIVER

# 单独重跑某个阶段
python scripts\pipeline.py stage QC --project projects\2026-12-29_beibei_pumpkin_beef

# 查看项目阶段状态
python scripts\pipeline.py status --project projects\2026-12-29_beibei_pumpkin_beef
```

## 字幕样式配置
字幕烧录样式在 `config/default.json` 的 `subtitle.style` 中调整（默认 `Microsoft YaHei`、`font_size: 76`、`outline: 4`、`margin_v: 240`，按 1080 画布基准编写，4K 自动按比例 ×2 放大）。

## 测试
```powershell
python -m unittest discover -s tests -p "test_units.py" -v
python -m unittest discover -s tests -p "test_smoke.py" -v   # 合成小视频冒烟，不用真素材
python -m unittest discover -s tests -p "test_desktop.py" -v # 桌面端逻辑与本地网页接口
```

# FoodVideoStudio 通用剪辑任务（总规范）

本文件定义 `projects/` 下**所有菜品项目共用的默认任务规范**。
每个菜品目录（`projects/<日期>_<菜名>/TASK.md`）只需填写该菜品的**特化信息与覆盖项**；未在项目内覆盖的字段，默认继承本文件。

> 优先级：项目内 `TASK.md` 覆盖本文件对应条目；若存在素材安全、真实性或质量要求冲突，以更严格的要求为准（详见 [AGENTS.md](AGENTS.md)）。

## 默认输出规格
- 发布平台：小红书 / 抖音 / 快手 / B站 / YouTube（以项目 `project.json` 的 `platforms` 为准）
- 目标时长：以项目 `project.json` 的 `target_duration_sec` 为准（默认约 25–30 秒，桌面端默认 60 秒、可选 10–180 秒）
- 画幅：9:16
- 输出分辨率：4K 母版 2160×3840 + 平台版 1080×1920（由 `project.json` 的 `export_mode` 决定：dual / 1080 / 4k）
- 帧率：30fps
- 编码：MP4 / H.264（`yuv420p`），SDR BT.709 limited range
- 音频默认：按各项目 `project.json` 的 `audio_mode`（`retain` 保留原声 AAC 48kHz / `muted` 完全静音且删除音频流），其次 edit_plan、TASK.md
- 码率：按画布缩放，4K 母版 QC 下限 24Mbps、1080 平台版下限 12Mbps（详见 `config/default.json` 的 `export.master/platform`）

## 通用素材规则
- 原始素材位于项目内 `input/original/`，只读，不得覆盖、重命名、移动或删除。
- 一道菜一个项目目录，严禁跨项目混用素材。

## 通用成片要求
- 开头优先展示成品吸引观众，结尾展示成品特写。
- 节奏紧凑，删除无意义停顿、等待和重复，保持真实制作顺序。
- 色彩自然：保留食材真实颜色，避免过度饱和、锐化和重滤镜；南瓜金黄、蔬菜自然绿、牛肉真实色泽，显油压高光，控制橙红饱和（细则见 AGENTS.md）
- 不添加未经授权的音乐、音效或第三方素材。

## 通用字幕要求
- 语言：简体中文；风格简短、自然、易读，单行优先，不遮挡主要食物主体。
- 字幕必须基于证据（`ASR` / `VISUAL` / `USER`），详见 [SUBTITLE_GUIDE.md](SUBTITLE_GUIDE.md)。
- 不确定的食材、调料、用量、火候和时长不得猜测，必须标记待确认或删去细节。

## 通用交付清单
每个项目的 `output/` 目录在 QC 通过后必须包含：
- `final_4k.mp4`（4K 母版；`export_mode=1080` 时不生成）
- `final.mp4`（平台版；`export_mode=4k` 时不生成）
- `subtitles.srt`
- `edit_plan.json`
- `preview.jpg`
- `report.txt`
- `validation_report.json`

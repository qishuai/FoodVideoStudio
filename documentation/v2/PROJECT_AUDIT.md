# FoodVideoStudio V2 代码审计报告（PROJECT_AUDIT）

- 审计日期：2026-12-31
- 代码基线：Git commit `ca19b27`（`upd:环境检查`），工作区干净
- 审计方式：只读静态阅读 + 运行现有自动化测试 + 只读读取 `projects/` 样本产物 + 在系统临时目录执行 3 个隔离探针（不改业务代码、不改配置、不改数据）
- 配套文档：
  - [MODULE_MAP.md](./MODULE_MAP.md)（模块职责与依赖）
  - [PIPELINE_REVIEW.md](./PIPELINE_REVIEW.md)（九阶段流水线）
  - [TECH_DEBT.md](./TECH_DEBT.md)（技术债务清单，TD-01 ~ TD-31）
  - [V2_IMPLEMENTATION_PLAN.md](./V2_IMPLEMENTATION_PLAN.md)（V2 实施顺序与依赖）

> 证据分级约定（全文统一）：
> - **【事实】**：已通过读代码、跑测试、查日志/产物或本地探针直接验证。
> - **【推断】**：由代码与证据合理推导，未直接复现。
> - **【无法验证】**：需要真实小米 15 Ultra 素材、真实硬件或用户决策才能确认。

---

## 1. 执行摘要

### 1.1 一句话结论

FoodVideoStudio 目前是一个**“确定性、可校验、测试覆盖较好的 FFmpeg 规则流水线 + 提示词驱动的外部 Agent 操作手册”**：核心剪辑（规则选镜、字幕烧录、调色预设、HDR→SDR、原声/静音、双版交付、QC/指纹门禁）是真实可运行的；但**“非技术用户一键完成剪辑”和“WorkBuddy 自动分析/任务管理”尚未实现**，且**面向小米 15 Ultra 4K HDR 场景存在一个已实测确认的色彩缺陷（HDR 二次色彩矩阵转换）**，**默认导出策略会把 1080 素材上采样成“假 4K 母版”**，**旧项目的交付状态与成片可长期陈旧而不被标记**。

### 1.2 健康度看板

| 维度 | 结论 | 证据等级 | 关键依据 |
|---|---|---|---|
| 自动化测试 | 健康 | 【事实】 | `test_units` 44、`test_desktop` 37、`test_bootstrap` 4、`test_smoke` 3，共 88 个用例全部通过；CI 跑其中 84 个（漏 `test_bootstrap.py`） |
| 规则流水线（rule/model 冻结） | 可跑通 | 【事实】 | 合成冒烟 `test_smoke` 全链路 PASSED；`projects/2026-12-30_test` 真实产出 `final.mp4` 45.03s、20 项 QC 全通过 |
| 确定性剪辑引擎 | 较成熟 | 【事实】 | `generate_plan.py` + `stage_render.py` + `stage_qc.py` + `stage_deliver.py` 逻辑完整，含指纹、原子发布、护栏 |
| HDR/4K 正确性 | **有缺陷** | 【事实】 | 探针实测 HDR 源经当前滤镜链后橙色 RGB 由正确值 (148,82,30) 变为 (142,75.3,26)，绿色通道损失约 9%；红色 (132,37,18)→(125,30,16)。根因见 TD-01 |
| 素材真实性策略 | **缺失** | 【事实】 | 两个样本项目素材均为 1080×1920，桌面端默认 `export_mode=dual`，渲染时 `scale ... force_original_aspect_ratio=increase` 直接放大为 2160×3840，QC 只校验成片等于画布，判 PASSED（TD-02） |
| 旧项目/状态一致性 | **有缺陷** | 【事实】 | `2026-12-29_beibei_pumpkin_beef`：`project.json` 已是 `export_mode=dual`，`output/` 只有 1080 的 `final.mp4`（12-29 生成），无 `final_4k.mp4`、无 `STALE_WARNING.txt`，`state.json` 仍显示 `DELIVER PASSED`（TD-03/TD-04） |
| 并发与恢复 | **薄弱** | 【事实】 | `2026-12-30_test` 日志出现 07:30:20 与 07:30:51 两次 MEDIA/FRAMES 交错；残留 `work/frames.tmp.29196/`、`work/contact_sheet.tmp.29196.jpg`；`pipeline.run_stage` 无异常兜底（除 QC）（TD-05/TD-06） |
| 桌面端界面 | 准备阶段可用 | 【事实】 | `桌面端.py` 1966 行，本地 HTTP 服务 + 单页 HTML，支持上传/排序/文案/设置/编辑已有项目/隐藏展示；**不执行流水线**，只生成 WorkBuddy 指令文本 |
| WorkBuddy 集成/任务管理 | **仅提示词** | 【事实】 | 全仓库无任何 WorkBuddy API 调用、任务队列、执行器、进度回传；`build_instruction()` 只拼文本 |
| ASR/音乐 | **未实现** | 【事实】 | 全仓库无 ASR/语音识别/人声检测代码；无 BGM/配乐/混音代码；`shared/` 仅有说明文件。相关描述仅存在于 AGENTS/SUBTITLE_GUIDE/待办备注 |
| 代码组织 | 两个“巨石文件” | 【事实】 | `桌面端.py` 1966 行（Python + HTML + CSS + JS 内嵌）；`scripts/fvs_common.py` 1316 行（配置/路径/探针/解析/校验/时间线/字幕/指纹全集中） |

### 1.3 真实完成度评估

> 以下百分比为**审计判断【推断】**，用于排期沟通而非精确度量；分项依据见第 3 节。

| 目标层 | 判断 | 说明 |
|---|---|---|
| 剪辑内核（选镜→渲染→QC→交付） | 约 75% | 规则模式完整、门禁真实；HDR 色彩、假 4K、编码器策略、并发/恢复、部分校验缺口拉低完成度 |
| 固定文案字幕链路 | 约 85% | `copy.txt` 解析、冻结回写、USER 证据、ASS 烧录、SRT 交付、时间戳 QC 完整；缺字体打包与人工审阅界面 |
| 桌面端“准备阶段” | 约 70% | 建项目/上传/排序/编辑/隐藏展示扎实；无执行、无进度、无真实状态；上传与建项目双重复制 |
| “一键完成剪辑”（用户愿景） | 约 20% | 仍需把指令粘贴给 WorkBuddy，由 Agent 多轮手工执行各阶段；没有任务队列/自动重试/进度/取消 |
| AI 素材分析与自动选镜 | 约 30% | 抽帧与联系表真实可用、护栏真实强制；但“分析/对齐/写计划”完全由外部 Agent 读图完成，无结构化逐句校验、无成本/任务管理 |
| 音乐/口播/ASR | 0% | 仅有规则约束与待办文档；产品目标中的“音乐”尚未立项决策 |

---

## 2. 审计范围与方法

### 2.1 实际检查的文件与模块

**全部 Python 程序（10,368 行，不含测试）**

| 文件 | 行数 | 是否逐行通读 |
|---|---|---|
| `桌面端.py` | 1966 | 是 |
| `scripts/fvs_common.py` | 1316 | 是 |
| `scripts/stage_render.py` | 813 | 是 |
| `scripts/stage_qc.py` | 647 | 是 |
| `scripts/generate_plan.py` | 430 | 是 |
| `scripts/stage_deliver.py` | 396 | 是 |
| `scripts/stage_subtitles.py` | 349 | 是 |
| `scripts/stage_frames.py` | 347 | 是 |
| `scripts/pipeline.py` | 317 | 是 |
| `scripts/stage_env.py` | 283 | 是 |
| `scripts/bootstrap_env.py` | 258 | 是 |
| `scripts/stage_media.py` | 244 | 是 |
| `scripts/create_project.py` | 123 | 是 |
| `scripts/doctor.py` | 111 | 是 |
| `scripts/cleanup_project.py` | 94 | 是 |
| `scripts/workflow_state.py` | 33 | 是 |

**文档与配置**：`AGENTS.md`(100)、`README.md`(142)、`WORKFLOW.md`(93)、`SUBTITLE_GUIDE.md`(55)、`TASK.md`(41)、`scripts/README.md`(54)、`WorkBuddy模型选择参考.md`(76)、`参考视频学习-待办备注.md`(61)、`美食调色预设-待决策备注.md`(39)、`config/default.json`(97)、`pyproject.toml`(6)、`.github/workflows/ci.yml`(41)、`启动桌面端.bat`(115)、`templates/*`（5 个模板）、`shared/README.md`、`.gitignore`。

**测试**：`tests/test_units.py`(641)、`tests/test_desktop.py`(835)、`tests/test_smoke.py`(237)、`tests/test_bootstrap.py`(63)。

**样本数据（只读）**：
- `projects/2026-12-29_beibei_pumpkin_beef/`：`project.json`、`copy.txt`、`output/edit_plan.json`、`output/validation_report.json`、`output/report.txt`、`work/state.json`、`work/render_meta.json`、`work/environment.json`、`work/media_inventory.json`、`logs/stage_log.jsonl`、目录结构与时间戳。
- `projects/2026-12-30_test/`：同上 + `work/config_libx264.json`、`copy.original.txt`、`work/visual_qc_review.json`、`work/subtitle_review.json`、`output/report.txt`。
- `projects/2026-12-30_hongshaorou/`：`project.json`、`copy.txt`、`TASK.md`、素材文件名与 MD5。
- `.workbuddy/memory/2026-12-31.md`、`.workbuddy-ai/memory/2026-12-30.md`（作为历史记录引用，均标注来源，不单独作为结论依据）。

### 2.2 实际执行的验证

| 动作 | 结果 | 说明 |
|---|---|---|
| `python -m unittest discover -s tests -p "test_units.py"` | 44 tests OK | 使用 WorkBuddy 自带 Python 3.13.14 |
| `... -p "test_desktop.py"` | 37 tests OK | 含本地 HTTP 服务/上传/保存回归 |
| `... -p "test_bootstrap.py"` | 4 tests OK | **CI 未包含此文件** |
| `... -p "test_smoke.py"`（ffmpeg 9.0.1 加入 PATH） | 3 tests OK | 合成 540×960 双导出、retain→muted、HDR 标签、1080 模式交付 |
| 探针 1：HDR 色彩实测 | 已复现缺陷 | 合成 PQ/BT.2020 纯色源，对比当前 `_render_segment` 链与“仅 tone-map 后按 BT.709 缩放”的参考链 |
| 探针 2：音频优先级 | 已复现缺陷 | `project.json.audio_mode=null` + `TASK.md` 写“保留原声” → `build_plan` 产出 `muted=true`，`detect_audio_mode` 返回 `(True, "edit_plan.output.muted")` |
| 探针 3：plan 越界校验 | 已复现缺陷 | `start=995s/end=997s`（源仅 3s 左右）的模型计划，`validate_model_plan` 与 `validate_edit_plan` 均返回 `[]`（无错误） |
| 样本素材 MD5 比对 | 已确认 | `2026-12-29_beibei_pumpkin_beef/input/original/01_成品展示.mp4` 与 `2026-12-30_hongshaorou/input/original/01_01＿成品展示.mp4` MD5 均为 `FDD4E8D1169A4252C2FC4050F8FC3C12`（整项目素材被复制改名且文案张冠李戴） |

### 2.3 未执行 / 无法验证

- 【无法验证】真实小米 15 Ultra 4K HEVC HDR 素材的端到端画质、10-bit 细节、真实色彩偏差幅度（探针使用的是合成 PQ 源；缺陷根因已确认，幅度随素材而变）。
- 【无法验证】老师傅/家人对成片观感、字幕可读性、封面效果的主观验收。
- 【无法验证】WorkBuddy 平台侧能力/计费/模型行为（仓库内只有选型参考文档，无接口集成）。
- 【无法验证】Windows 以外的实际桌面端体验（仅通过 CI 配置与代码静态判断跨平台支持）。
- 未运行涉及真实素材的渲染（避免耗时与写入业务目录）。

---

## 3. 现状全景

### 3.1 12 个审查域的完成度矩阵

| # | 审查域 | 真实实现 | 仅文档/未实现 | 主要问题 |
|---|---|---|---|---|
| 1 | 项目目录与模块职责 | 根目录结构清晰；`scripts/` 一阶段一文件；`config/templates/shared` 齐全 | `shared/` 只有 README；`给WorkBuddy的启动指令.txt` 已不存在但 README 仍引用 | 两个巨石文件；重复实现；见 MODULE_MAP |
| 2 | Python 入口与启动流程 | `scripts/pipeline.py`（stage/run/status）、`doctor.py`、`create_project.py`、`桌面端.py`、`启动桌面端.bat` → `bootstrap_env.py` | 无统一 `fvs` 包/入口；无版本号输出 | 无锁、无恢复、无进度；见 PIPELINE_REVIEW |
| 3 | 前端页面、接口、交互 | `桌面端.py` 内置 HTTP API（token 校验）与单页表单：上传/排序/文案/设置/编辑/隐藏恢复/打开文件夹 | 无“开始剪辑/运行流水线”按钮、无进度、无任务日志、无取消 | 状态仅按 `final*.mp4` 是否存在判断；上传与建项目双拷贝 |
| 4 | 九阶段流水线 | ENV/MEDIA/FRAMES/SUBTITLES/RENDER/QC/DELIVER 为真实执行代码；ANALYSIS/PLAN 为人工/Agent 产物校验 + 自动冻结/规则生成 | “失败自动重试 3 轮”“断点续跑”只在文档；PLAN 的 model 选镜由外部 Agent 完成 | 粗粒度失效、状态倒挂、门禁断点（TD-06/07/11/15） |
| 5 | FFmpeg 调用与视频处理 | 分段裁切/变速/适配(cover、blur-pad)/调色/转场(cut/fade/xfade)/ASS/安静音/原声 loudnorm/拼接/最终重编码/降尺度/封面/抽帧/QC 解码 | 无 BGM；无硬件解码/代理；无分段缓存 | 最终必定全量重编码；逐帧抽帧；HDR 滤镜顺序错误 |
| 6 | HDR/SDR/BT.709 | `_is_hdr`（按 transfer）、`zscale+tonemap`、`extract_rotation`、旋转显式 transpose、写 BT.709 标签、QC 校验标签、缺 zscale 直接失败 | 4K 封面不做 tone-map；桌面端 probe 与流水线不一致；无 10-bit/HDR 保真验收 | **TD-01 二次色彩矩阵转换** |
| 7 | AI 提示词/AGENTS/WORKFLOW | 规则文档完整、护栏参数在代码与提示词中双重写死 | 文档声称的若干能力（逐句证据校验、3 轮重试、抽帧 0.5s）未按字面实现 | 漂移清单见 TD-29 |
| 8 | WorkBuddy 调用与任务管理 | `build_instruction()` 生成中文指令文本 | 无任何 API 调用、无任务记录、无状态同步、无并发任务管理 | 完全依赖用户手工复制粘贴 |
| 9 | edit_plan.json 数据结构 | 结构完整（output/color_grade/subtitles/clips/transition/fade/color_grade/note/_input_fingerprint），校验函数详尽 | 模板仍为 1080 画布；校验不查源时长上限 | TD-07/TD-15/TD-25 |
| 10 | 素材管理、项目管理、文件安全 | 桌面端分阶段临时目录 + 原子改名；路径穿越/链接拒绝；`safe_rmtree`；只读输入校验；指纹；媒体允许名单 | 桌面端编辑会在流水线开始前改名/删除项目内素材副本；引导器下载无校验和 | 假 4K；并发；旧项目残留；数据卫生问题 |
| 11 | 测试与 CI | 88 个测试；CI 矩阵 Ubuntu/Windows × 3.10/3.12；真实编码试编码过滤器检查 | CI 漏 `test_bootstrap.py`；smoke 未测 xfade/model/旋转/色准；无 lint/type/覆盖率 | TD-28 |
| 12 | 错误处理、日志、异常恢复 | 每阶段写 state/running/passed/failed；`run_cmd` 捕获超时/OSError；QC 崩溃落 FAILED 报告；DELIVER 失败写 STALE_WARNING | 仅 QC 有异常兜底；RUNNING 无超时回收；无重试；日志无轮转 | TD-05/TD-06 |

### 3.2 实际运行拓扑

```mermaid
flowchart LR
    subgraph 用户侧
        BAT[启动桌面端.bat] --> BOOT[bootstrap_env.py<br/>检测/安装 FFmpeg]
        BAT --> DESK[桌面端.py<br/>127.0.0.1 本地网页]
        DESK -->|生成项目+复制素材| PROJ[(projects/日期_拼音)]
        DESK -->|复制指令文本| USER[用户]
    end
    USER -->|手工粘贴| WB[WorkBuddy Agent<br/>仓库外]
    WB -->|读写 work/*.json / output/edit_plan.json| PROJ
    WB -->|命令行| PIPE[scripts/pipeline.py]
    PIPE --> S1[stage_env] --> S2[stage_media] --> S3[stage_frames]
    S3 --> S4[ANALYSIS 校验] --> S5[PLAN 校验/冻结] --> S6[stage_subtitles]
    S6 --> S7[stage_render] --> S8[stage_qc] --> S9[stage_deliver]
    S9 --> OUT[(output/final*.mp4 等)]
```

关键事实：**桌面端与流水线之间没有直接调用关系**；`桌面端.py` 只 import `fvs_common` 的 `find_tool` 与 `update_state`（后者仅在保存项目且文案/素材变更时尝试），从不 import `pipeline` 或任何 `stage_*`。

### 3.3 样本项目实测数据（来自 `logs/stage_log.jsonl` 与产物）

| 指标 | `2026-12-29_beibei_pumpkin_beef` | `2026-12-30_test` |
|---|---|---|
| 素材 | 9 段，总 223.86s，**1080×1920** h264/30fps ≈12–15Mbps bt709 | 12 段，总 471.25s，**1080×1920** h264/30fps ≈12–15Mbps bt709 |
| 目标/成片 | 28s（旧计划 1080）；`final.mp4` 26.5MB | 45s，`final.mp4` 1080×1920 45.03s，25.39Mbps，142.9MB |
| FRAMES | 92 帧 / 21s | model 模式 262 帧 / 55s；rule 复跑 132 帧 / 30s |
| RENDER | 15 段，muted，1080，libx264，约 26s/次，共 3 次 | 15 段，retain，1080，QSV 首渲 38s 后 `bitrate_floor` 失败；换 libx264 后 67s |
| QC | 4s/次，3 次 | 首次 6s（bitrate_floor 失败）、二/三次各 13s |
| DELIVER | 约 1s | 约 2.3s（1080 模式，候选即 1080，未降采样） |
| 墙钟总时长 | **约 47 分钟**（UTC 02:29:32→03:16:29） | **约 19 分钟**（UTC 07:14:46→07:33:55） |
| 纯阶段计算合计（由日志时间差相加） | 约 2 分钟（其余为模型/人工间隔，如 15 分钟 ANALYSIS 间隔、21 分钟重跑间隔） | 约 4 分钟（含 11 分 22 秒模型选镜间隔被排除） |
| 当前门禁可复现性 | **不可**：`render_meta.json` 无任何 SHA-256 字段，旧 `edit_plan.json` 无 `subtitle_text`/`_input_fingerprint`，`media_inventory.json` 仍记录 `01＿成品展示.mp4`（全角）而磁盘已是 `01_成品展示.mp4`，`project.json` 已改 `export_mode=dual`，无 `final_4k.mp4`、无 `STALE_WARNING.txt`，`state.json` 仍 `DELIVER PASSED` | 可复现（全部指纹匹配，但在 07:30 曾出现交错运行与残留临时目录） |

---

## 4. 重点分析问题逐项回答

### 4.1 哪些功能已经真实实现？

【事实】以下均有可运行代码与测试/产物支撑：
1. **九阶段编排骨架**与状态机：`scripts/pipeline.py`、`fvs_common.update_state`（含下游失效）。
2. **环境门禁**：FFmpeg/FFprobe 定位（环境变量 > config > PATH > 常见目录）、真实 H.264 试编码、滤镜检查 → `work/environment.json`（`stage_env.py`）。
3. **素材清点**：只读 ffprobe 扫描、旋转校正显示宽高、时长/码率/色彩字段、指纹 → `work/media_inventory.json`（`stage_media.py`）。
4. **抽帧与联系表**：按间隔抽帧（model 模式提高帧上限到 24）、HDR 抽帧 tone-map、临时目录原子替换、80%/90% 成功率门禁 → `work/frames/`、`work/contact_sheet.jpg`、`work/frames_manifest.json`（`stage_frames.py`）。
5. **文案/计划模型**：`copy.txt` 解析（纯文案 / 绑定素材 / 精确区间+倍速）、`edit_plan.json` 结构校验、model 模式护栏校验、rule 模式确定性生成、PLAN 通过后自动冻结回写 `copy.txt` 并切 `rule`（`fvs_common.parse_copy/validate_edit_plan/validate_model_plan`、`generate_plan.py`、`pipeline.py`）。
6. **固定文案字幕链路**：绑定镜头、按时间线生成 SRT、相邻同文案合并、USER 证据自动生成、证据校验门禁（缺失证据/纯 INFERENCE/低置信度/待确认/重叠/时间范围）、SRT 往返校验（`stage_subtitles.py`）。
7. **渲染**：按 clip 裁切、`cover`/`blur-pad` 适配、变速（视频 setpts + 音频 atempo）、调色（eq/colorbalance/unsharp，全局+逐镜头+预设）、转场（cut/fade/xfade + acrossfade）、muted 彻底去音轨、retain 逐段 loudnorm + 无音轨补静音 + 整体 loudnorm、ASS 字幕/标题烧录（含 4K 自动 2× 样式）、最终重编码带 minrate 下限、渲染元数据指纹（`stage_render.py`、`srt_items_to_ass`）。
8. **QC**：存在性/解析/分辨率/帧率/编码/像素格式/BT.709 标签/流数量/码率下限/音轨模式/音画时长差/峰值/整体响度/时长范围/目标时长/全片解码/黑屏/静帧/字幕时间戳/字幕条数/视觉签核/渲染新鲜度 → `output/validation_report.json`（`stage_qc.py`）。
9. **交付**：`dual`/`1080`/`4k` 三模式、原子发布、失败写 `STALE_WARNING.txt`、`preview.jpg`、中文 `report.txt`、旧版本清理（`stage_deliver.py`）。
10. **桌面端准备阶段**：手动拼音校验、上传流式保存、体检摘要、拖拽排序、文案提示、设置（声音/导出/调色/时长/字幕/标题/平台）、生成项目（临时目录+原子改名、复制素材编号、封面）、编辑已有项目、流水线启动后冻结素材、隐藏/恢复展示、token 保护本地 API（`桌面端.py`）。
11. **启动引导**：自动找 Python（PATH/py/WorkBuddy 内置/标准目录）、缺失时 winget 或官方安装器；`bootstrap_env.py` 检查/自动安装 FFmpeg。
12. **辅助工具**：`doctor.py` 自检、`create_project.py` 命令行建项目、`cleanup_project.py` 安全清理（默认 dry-run）、`workflow_state.py` 手动记录状态。
13. **测试/CI**：88 个用例，覆盖单元、桌面 HTTP、合成端到端、引导逻辑。

### 4.2 哪些功能只是文档描述，尚未实现？

【事实】：
1. **WorkBuddy 调用与任务管理**：不存在 API 客户端、任务表、进度同步、重试调度；`build_instruction` 只输出文字。README 中“复制指令粘贴到 WorkBuddy 即可开跑”是唯一的“集成”。
2. **自动失败修复 3 轮**：AGENTS §6 / 指令文本要求模型“最多自动修复 3 轮”，代码无重试与自动修复逻辑。
3. **ASR/人声检测/视觉字幕证据生成（非固定文案流程）**：AGENTS §4 与 SUBTITLE_GUIDE 详述 ASR→二次核验→VISUAL 合并流程，但仓库没有任何音频提取、人声检测、ASR 调用代码；`work/audio_analysis.json` 无任何代码读写。`stage_subtitles` 只校验人工/Agent 写入的 `subtitle_evidence.json`。
4. **ANALYSIS 的“逐句写明对齐依据”校验**：AGENTS/WORKFLOW 要求 `visual_analysis.json` 逐句说明素材/动作/秒数；`validate_visual_analysis` 只检查每个素材有 `source` + 非空 `description`。
5. **model 模式“抽帧加密到 0.5 秒”**：代码只把间隔上限改为 0.5s、每素材最多 24 帧；长素材实际间隔 = `duration/25`（25s→1.0s，60s→2.4s）。
6. **README 引用的 `给WorkBuddy的启动指令.txt`**：文件不存在（已在 commit `2148152` 删除）。
7. **配乐/音乐/混音**：用户背景目标包含“音乐”，`shared/README.md` 提到“背景音乐”，但无实现；`TASK.md` 反而规定“不添加未经授权的音乐”。属于**尚未立项的功能缺口**，不是代码缺陷。
8. **参考视频学习/调色预设决策**：`参考视频学习-待办备注.md`、`美食调色预设-待决策备注.md` 为未实施备忘；其中调色预设的“food/light”已在代码实现，但默认 `grade_preset=off`。

### 4.3 哪些功能存在逻辑缺陷？

【事实】已用代码或探针确认（详见 TECH_DEBT）：
- **TD-01 HDR 色彩二次转换**（探针实测）。
- **TD-02 假 4K 上采样**（代码 + 两个样本项目素材 1080）。
- **TD-03/TD-04 旧项目/仅改设置后的陈旧交付**（beibei 产物实测）。
- **TD-05 无并发锁/残留临时文件**（test 日志与残留文件实测）。
- **TD-06 崩溃不可自愈、RENDER 内嵌 ENV 状态倒挂**（代码）。
- **TD-07 计划不校验源时长越界**（探针实测：995–997s 通过）、ANALYSIS 证据校验过弱、`validate_visual_analysis` 未排除 `allow_failed_media`。
- **TD-08 硬件编码器 QSV 忽略 minrate 导致 `bitrate_floor` 失败**（test 项目 QC 日志实证），且 ENV 不验证 minrate、不验证 libx264 是否可用（影响 1080 平台版交付）。
- **TD-09 `audio_mode=null` 时被 `generate_plan` 默认静音覆盖 TASK.md 的“保留原声”**（探针实测）。
- **TD-11 门禁断点**：`_input_fingerprint` 只在 PLAN 校验；RENDER/QC 不校验；SUBTITLES 与 RENDER 之间无 `subtitle_review` 哈希绑定。
- **TD-15 rule 自动生成计划会跳过 `validate_model_plan`**：tagged 文案可漏剪中间素材；plain 文案不使用 `target_duration_sec`（总时长=首尾+行数×segment_sec），PLAN 仍 PASSED，直到 QC 才因时长失败。
- **TD-25 自定义 `subtitles.srt_path` 与 DELIVER 固定要求 `output/subtitles.srt` 冲突**。
- **TD-23 桌面端纯规范化改名后不重算计划 `_input_fingerprint`**（重跑 PLAN 会被判 stale）。

### 4.4 哪些模块耦合严重？

【事实】：
1. **`scripts/fvs_common.py`（1316 行）是事实上的“上帝模块”**：配置读取、工具定位、ffprobe、SRT/ASS、copy 解析、项目设置校验、两种 plan 校验、视觉分析校验、时间线/转场、字幕绑定、音频模式、导出策略、调色预设、指纹、路径安全全部集中；9 个脚本与 `桌面端.py` 都依赖它。任何修改都可能影响全部阶段。
2. **`桌面端.py`（1966 行）把 HTTP 服务、业务 API、DOM/HTML/CSS/JS、FFmpeg 探测、上传存储、项目 CRUD 混在一个文件**；前端交互与后端逻辑通过字符串模板和全局函数耦合，难以做 UI 迭代/自动化前端测试。
3. **隐式文件契约耦合**：阶段之间靠约定路径（`work/state.json`、`work/media_inventory.json`、`output/edit_plan.json`、`work/render_meta.json`、`output/validation_report.json`）和“键是否存在”耦合；`render_meta`/`validation_report` 字段被三个文件重复按名读取，且无 schema 版本。
4. **常量跨文件重复**：护栏数值（0.8–3.5s、±2s、0.5–2.0）同时写死在 `fvs_common.validate_model_plan` 与 `桌面端.build_instruction` 文本；默认值（目标时长 60/28/25–30）散落于 `桌面端.DEFAULT_SETTINGS`、`config/default.json`、`create_project.py`、`generate_plan.py`、`TASK.md`、`templates`。
5. **环境与配置耦合**：`stage_render._resolve_encoder` 读 `work/environment.json`，缺失时直接回调 `stage_env.run_env`（写全局 state），渲染与环境检查互相侵入。

### 4.5 是否存在重复实现？

【事实】是，详见 MODULE_MAP §5。最值得注意的：
- `find_tool`：`fvs_common.py:210` 与 `桌面端.py:271`（桌面端保留一份等价兜底）。
- `probe_media`：`fvs_common.probe_media`（357）与 `桌面端.probe_media`（324）——后者更简单（不认 attached_pic、只认 side_data 旋转、不读 tags.rotate、只取第一个视频流）。
- 编码器试编码：`stage_env._test_encode`（97，1080×1920 参数化到 4K）、`doctor.py` 复用 `_test_encode`（正确）、`桌面端._detect_encoder`（877，320×568）+ `detect_hardware`（913，与 `stage_env._detect_hardware` 重复）。
- copy 解析：`fvs_common.parse_copy`（766）与 `桌面端.extract_copy_texts`（968，自写正则 `_RANGE_PART_RE`）。
- 排序/编号：`fvs_common._numeric_sort_key`（35） vs `桌面端._media_sort_key`（1010） vs `generate_plan._sort_key`（60）。
- 旋转：`stage_media._extract_rotation`、`stage_render._extract_rotation` 两个空壳包装（可接受，但属重复）。
- 编码器/滤镜探测：`stage_env` 与 `doctor` 各自列 `-encoders`、`-filters`。
- 死代码：`stage_deliver.REQUIRED_OUTPUTS`（52）、`generate_plan.COPY_NAMES`（53）、`stage_deliver._stale_reasons` 的 `dirs` 参数、`stage_deliver` 未用 `hashlib`。

### 4.6 是否存在可能导致原始素材损坏的问题？

【事实】结论：**流水线阶段（ENV/MEDIA/FRAMES/SUBTITLES/RENDER/QC/DELIVER）不会写入 `input/original/`**；风险集中在**桌面端“编辑已有项目”的素材同步**与**并发/异常**：

1. **桌面端会在 `input/original/` 内改名和删除**：`桌面端.py:_sync_project_media`（1117–1213）为已存在素材两阶段改名、对“被移除项”执行 `unlink()`（1190–1193），在失败时尽力回滚。AGENTS §2 规定 `input/original/` “只读，不得覆盖、重命名、移动或删除原视频”。虽然桌面端创建的是项目内副本（用户电脑上的原片在别处），且 `save_project` 在 `_pipeline_started()` 为真时拒绝“增删或重排”（1286–1294），但：
   - **仅规范化改名（如 `01_01＿成品展示.mp4` → `01_成品展示.mp4`）在流水线已启动后仍被允许**（因为 `requested == current_media` 检查通过，改名发生在 `_sync_project_media` 内部），会改变素材名 → 破坏 `input_fingerprint`/`plan_input_fingerprint` 与冻结引用的一致性（虽有 `_sync_renamed_references` 补引用，但不重算计划指纹）。
   - 若 `_pipeline_started()` 判定失灵（例如 `state.json` 损坏、`output` 被手动清空、只跑过 ENV/MEDIA/FRAMES 以外的未完成状态），仍可删改素材副本。
   - 回滚逻辑（1197–1212）依赖逐项 rename 成功；进程被强杀（断电/任务管理器结束）时没有事务日志，可能出现半套改名。
2. **并发/中断**：没有锁；`FRAMES` 会在成功时删除并替换 `work/frames`，旧进程若同时写 `work/frames.tmp.<pid>` 不会被别的进程清理（PID 不同），但 `state.json` 与 `work/contact_sheet.jpg` 等共享文件存在竞争覆盖（已在样本中观测到残留）。
3. **`cleanup_project.py`**：默认 dry-run，只允许 `work/` 下目标且逐级拒绝链接（`_safe_target`），不会触及 `input/original` 和 `output`。
4. **`generate_project` / `create_project.py`**：只读源文件并 `copy2` 到新项目；失败清理临时目录，不删除源；不改源。
5. **原始上传区 `.desktop_uploads`**：`store_upload` 失败清理当前 id 目录；`discard_uploads` 只删合法 id；无残留自动清理。
6. **数据卫生（非代码损坏，但已发生）**：`projects/2026-12-30_hongshaorou/` 的 9 段素材与 beibei 项目 MD5 完全一致、文案仍是贝贝南瓜虾仁的文案、文件名为 `01_01＿成品展示.mp4` 双编号。说明历史上存在“编辑/复制项目串素材”的误操作或旧版缺陷，V2 需要迁移/校验工具。

【推断】桌面端在“先移除后确认新素材上传成功”的顺序下不会丢失用户本机源文件，但会永久删除项目内素材副本；若用户把 `projects/` 当作唯一存档，则存在真实数据丢失风险。

### 4.7 是否存在重复渲染、重复执行 AI 分析的问题？

【事实】存在多类“重复执行”：
1. **粗粒度失效导致上游重跑**：`fvs_common.update_state`（131–137）任何阶段重跑都会把其后所有阶段置 `PENDING`。实测 `2026-12-30_test` 因修改编码器配置重跑 **ENV 3 次**，第二次 ENV 后 `RENDER` 被 `SUBTITLES PENDING` 拦截，被迫重新执行 `MEDIA → FRAMES`（30s 重新抽帧），尽管素材完全未变。
2. **RENDER 内嵌 ENV**：`stage_render._resolve_encoder`（99–121）在 `environment.json` 缺失/主机名变化/ffmpeg 路径失效时自动 `run_env`，会触发 `update_state("ENV", ...)`，把正在渲染的流程及其上游全部置 `PENDING`/状态倒挂（见 TD-06）。
3. **无分段级缓存**：每次 `RENDER` 都会对全部 clip 重新生成片段、重新拼接、重新整体 loudnorm、重新最终编码；即使只改字幕/设置或只换编码器，也要全量重渲。`beibei` 日志显示当天渲染了 3 次（每次 26s），`test` 渲染 2 次（38s + 67s）。
4. **无 AI 分析缓存/复用**：model 模式下，每次重新选镜（例如文案改动后桌面端把项目切回 `model` 并删除 `output/edit_plan.json`）都需要 Agent 重新读抽帧、重写 `visual_analysis.json` 与 `edit_plan.json`；`work/visual_analysis.json` 没有与 `copy.txt`/素材绑定的指纹，改了文案仍可拿旧分析（ANALYSIS 只查结构，不查是否对应新文案）。
5. **抽帧重复**：只要 `FRAMES` 被失效（如 ENV 重跑、cleanup），即使帧目录完好也会重新逐帧跑 ffmpeg。
6. **上传/建项目双拷贝**：上传写入 `.desktop_uploads` 后，`generate_project` 再 `shutil.copy2` 一次到项目（`桌面端.py:551–555`），I/O 与磁盘翻倍；生成成功后上传区才清理。
7. **用户/Agent 侧重复**：`beibei` 墙钟 47 分钟中，纯执行约 2 分钟，其余是模型等待与人工间隔（15 分钟 ANALYSIS 间隔、21 分钟重跑间隔）。重复执行 AI 分析的成本远高于 FFmpeg 成本。

### 4.8 目前最影响剪辑速度的环节是什么？

【事实 + 推断】按影响排序：
1. **Agent/人工环节与粗粒度重跑（最大）**：`beibei` 墙钟 47 分钟 vs 阶段计算约 2 分钟；`test` 墙钟 19 分钟 vs 阶段计算约 4 分钟。触发原因：每个阶段都要模型手动调用命令、等待、读图、改文件；任一上游重跑即整链失效。这是“一键化”的核心瓶颈。
2. **4K 画布上的全量重编码与假 4K**：双导出模式在 1080 素材上仍按 2160×3840 渲染（4 倍像素），`RENDER` 至少包含 N 个片段编码 + 拼接 + 整体 loudnorm（视频 copy）+ 最终整片重编码；`DELIVER` 再对母版整片降采样编码一次。`test` 45s 1080 retain 用 libx264 渲染 67s（QSV 38s 但码率不达标）。
3. **逐帧抽帧进程开销**：`stage_frames` 每个时间点单独启动一次 ffmpeg；262 帧约 55s、132 帧约 30s，且 model 模式抽帧数量大、Agent 还要逐张阅读（成本与延迟）。
4. **QC 多遍全解码**：retain 场景下 QC 对成片做 4 次全片解码（完整解码、blackdetect+freezedetect、volumedetect、ebur128），4K 长片会明显放大；`test`（45s 1080）QC 约 13s。
5. **上传/建项目双拷贝与单请求阻塞**：大素材 9 条×几百 MB 时复制耗时显著，且 `generate` 请求同步等待全部复制完成，浏览器无进度。
6. **重复探测**：MEDIA 探针一次、RENDER 对每个 clip 的源再探针一次（未复用 `media_inventory.json`）。

### 4.9 哪些功能可以直接复用？

【事实】以下模块接口清晰、测试覆盖较好，可作为 V2 的基础能力：
- `fvs_common`：`load_config`、`write_json`（原子写）、`read_json_checked`、`run_cmd`、`find_tool/validated_tool`、`parse_copy`、`parse_srt/render_srt/format_*`、`srt_items_to_ass`、`sha256_file`、`input_fingerprint`、`plan_input_fingerprint`、`resolve_srt_path`、`extract_rotation`、`is_link/safe_rmtree`、`validate_edit_plan`（补齐后）、`effective_transition_durations/clip_timeline`、`plan_bound_subtitles`、`grade_preset_params`、`scaled_bitrates`。
- `generate_plan`：`build_plan`（规则模式，补校验后）、`freeze_model_plan`（冻结往返设计良好）。
- `stage_env` / `doctor`：工具定位、真实试编码、滤镜检查（需扩展 drawtext/libx264/minrate 校验）。
- `stage_media`：媒体清点数据结构（建议加 schema 版本与“源分辨率/建议导出”字段）。
- `stage_render`：分段/转场/音频链/ASS 烧录/最终编码骨架（需修 HDR 矩阵、加入缓存与编码器策略）。
- `stage_qc`：检查项框架、`validation_report.json` 结构与“先失效旧报告再检查”的设计。
- `stage_deliver`：原子双导出、`STALE_WARNING.txt`、平台版降采样（libx264 + minrate）。
- `桌面端.py`：`safe_upload_name/store_upload/resolve_upload/discard_uploads`、`stripped_media_name`、`generate_project` 临时目录+原子改名、`resolve_project_folder`、token 校验本地服务骨架、`write_json/atomic replace` 模式。
- 测试：`test_units`、`test_desktop`、`test_smoke` 可作为回归基线；CI 矩阵直接复用。

### 4.10 哪些功能需要重构？

【推断，基于耦合与缺陷】：
1. **`fvs_common.py` 拆分**为内聚子模块（见 MODULE_MAP §6），并把“规则常量/默认值”集中到带 schema 的配置。
2. **流水线执行器重构**：引入运行锁、阶段输入/输出指纹、增量执行、状态回收、异常兜底、进度事件、重试策略；把“失效下游”从“整链 PENDING”改为“按依赖指纹判定是否需要重跑”。
3. **`桌面端.py` 前后端分离**：后端 API 模块化（projects/uploads/settings/runner/signoff/assets），前端静态文件；增加“运行/进度/取消/重试/打开日志/人工签核”能力。
4. **渲染编排重构**：修复 HDR 滤镜顺序；按源分辨率决策画布；分段级缓存（clip hash → segment）；合并最终 pass；统一编码器策略并验证码率下限；抽帧批量化（一次 ffmpeg 多帧/`fps`/`select`）。
5. **计划与校验重构**：单一校验器覆盖 source 边界、目标时长、护栏、allow_failed_media；rule 生成也强制校验；PLAN/SUBTITLES/RENDER 通过哈希链闭合。
6. **提示词工程化**：规则单一来源生成指令文本与 AGENTS 摘要，避免双份维护。

### 4.11 新增功能应该放在哪里？

【建议，详见 MODULE_MAP §6 与 V2_IMPLEMENTATION_PLAN】：
- **任务编排/一键执行/进度/重试/并发锁** → 新建 `scripts/fvs_runner.py`（或 `fvs_engine/` 包）作为唯一执行入口；`桌面端.py` 只调用它并订阅进度事件。
- **WorkBuddy 协议**：保留 Agent 只做“看帧→写 `visual_analysis.json`/`edit_plan.json`”两件事；其余全部由 runner 命令完成；提示词模板放 `templates/agent_instruction.md` 由代码渲染。
- **素材策略（真 4K/1080/HDR/旋转/建议导出模式）** → `stage_media` 产出扩展字段 + `fvs_common` 的导出策略函数；桌面端表单读取并提示。
- **BGM/混音** → `stage_render` 增加音频混合层 + `shared/music/manifest.json` 授权清单 + `config` 音轨参数；或在 `pipeline` 增加独立 `AUDIO_PREP` 子步骤（需产品先定授权与风格）。
- **ASR/人声** → 新 `scripts/stage_asr.py` 或 `scripts/asr_evidence.py`，产出 `work/audio_analysis.json` 与候选字幕证据，作为 `subtitle_evidence.json` 的来源之一；仍需用户确认门禁。
- **人工 QC/字幕审阅界面** → `桌面端` 新页面（读取 `work/qc_frames`/`contact_sheet`，由人点击“确认通过”写入 `visual_qc_review.json`，记录 reviewer 身份/时间）。
- **项目迁移/数据校验** → 新 `scripts/migrate_project.py`：schema 版本迁移、旧 `render_meta`/`edit_plan` 失效标记、重名/串素材检测。

---

## 5. 最严重的 10 个问题

> 详细证据、影响与修复方向见 `TECH_DEBT.md` 对应编号。

| # | ID | 问题 | 严重度 | 证据 |
|---|---|---|---|---|
| 1 | TD-01 | **HDR 二次色彩矩阵转换**：`_color_prefix` 已用 zscale 转 BT.709，后续 `_build_fit_filter` 仍按源 `bt2020` 解释输入再转一次，导致 HDR 素材颜色变暗/偏色 | P0 | `stage_render.py:124–146, 212–237, 270–280, 345–346`；探针：橙色 G 82→75.3、红色 G 37→30 |
| 2 | TD-02 | **假 4K 母版**：1080 源在默认 `dual` 下被放大到 2160×3840，QC 只验画布不看源，耗时/体积×4 且误导发布 | P0 | `stage_render._build_fit_filter`；`桌面端.DEFAULT_SETTINGS.export_mode="dual"`；两个样本项目素材均 1080×1920；`stage_qc.py:233–239` |
| 3 | TD-03 | **旧项目与现行门禁不兼容且状态陈旧**：beibei 项目 `state=DELIVER PASSED`、`project.json` 已改 `dual`、`output` 仅 1080 `final.mp4`、无 `STALE_WARNING`；其 `render_meta` 无指纹、`edit_plan` 无 `subtitle_text/_input_fingerprint`、`media_inventory` 记录旧全角文件名 → 无法通过当前 PLAN/QC/FRAMES | P0 | `projects/2026-12-29_beibei_pumpkin_beef/*`；`stage_qc.py:549–576`；`pipeline.py:167–190`；`stage_frames.py:136–160` |
| 4 | TD-04 | **仅改设置不失效旧交付**：`save_project` 只在文案/素材变更时失效状态；改 `export_mode/grade_preset/subtitle_*` 后 `state` 仍 PASSED、旧成片留在 `output/`，无 `STALE_WARNING` | P0 | `桌面端.py:1309–1341`；`stage_deliver.py:194–203`；beibei 现状 |
| 5 | TD-05 | **无并发锁/单写者保证**：同一项目可被两个流水线/两次 ENV 同时执行；实测日志交错与 `frames.tmp.29196` 残留 | P0 | `pipeline.py:229–253`；`fvs_common.update_state:103–148`；`projects/2026-12-30_test/logs/stage_log.jsonl:20–26` |
| 6 | TD-06 | **中断/异常不可自愈 + 状态倒挂**：除 QC 外阶段无异常兜底，异常后 `state` 永久 `RUNNING`；`RENDER` 内自动 `run_env` 会把上游置 `PENDING`；无断点续跑/自动重试 | P0 | `pipeline.py:229–253`；`stage_render.py:99–121`；`stage_env.py:170–271`；`fvs_common.py:131–137` |
| 7 | TD-07 | **计划校验缺口**：不校验 clip 结束时间 ≤ 源时长（探针 995–997s 通过）；ANALYSIS 不查逐句对齐证据；`validate_visual_analysis` 不排除 `allow_failed_media`；plan 越界到 RENDER 才失败 | P0 | `fvs_common.py:909–1000, 1023–1137, 1140–1170`；`stage_render.py:610–627` |
| 8 | TD-08 | **编码器策略与码率门禁冲突**：ENV 优先 QSV，但 QSV 忽略 `-minrate`，QC `bitrate_floor` 失败（test 项目实录 3.7Mbps < 12Mbps）；ENV 不验证 minrate/不要求 libx264，可能到 DELIVER 才失败 | P0 | `stage_env.py:145–167, 198–223`；`stage_render.py:177–181`；`stage_deliver.py:122–135`；`test/logs/stage_log.jsonl:14`；`test/work/config_libx264.json` |
| 9 | TD-09 | **音频模式被默认静音覆盖**：CLI 建项目默认 `audio_mode: null`（`--audio` 未传），`generate_plan` 用 `or "muted"`，`detect_audio_mode` 按 `edit_plan > TASK.md` 得到静音，忽略 TASK 的“保留原声” | P0 | `generate_plan.py:120, 280–286`；`fvs_common.py:1257–1300`；`create_project.py:34–35, 91–104`；探针实测 |
| 10 | TD-10 | **上传/建项目双重复制 + 单请求阻塞 + 上传区无清理**：大素材耗时与磁盘翻倍，桌面端无法感知复制进度与磁盘不足 | P1 | `桌面端.py:730–758, 551–555, 1389–1400` |

备选（治理/门禁类，同样高优先级）：TD-11 门禁断点（PLAN/SUB→RENDER 无哈希绑定）、TD-12 视觉签核与 `workflow_state --force` 可自签、TD-16 WorkBuddy 无任务管理、TD-17 无 ASR/BGM。详见 `TECH_DEBT.md`。

---

## 6. 最值得优先优化的 10 项功能

| # | 优化项 | 类型 | 价值 | 对应债务 |
|---|---|---|---|---|
| 1 | **修 HDR 色彩链**（tone-map 后缩放必须用 BT.709 输入矩阵；加 HDR 黄金色卡回归测试；封面一并 tone-map） | 正确性 | 小米 15 Ultra HDR 素材成片颜色正确 | TD-01 |
| 2 | **素材分辨率/HDR 策略与“真实导出模式”**：MEDIA 输出建议（真 4K / 1080 / 需确认）；1080 源默认不造 4K；桌面端提示并默认匹配 | 正确性+成本 | 渲染时间/体积降 4 倍，避免误导母版 | TD-02 |
| 3 | **统一执行器 + 运行锁 + 增量执行**：`fvs_runner` 持锁；阶段按输入指纹决定是否重跑（如改编码器不必重抽帧）；异常回收 `RUNNING`；断点续跑 | 架构/速度 | 墙钟时间与失败恢复质变 | TD-05/TD-06/TD-31 |
| 4 | **桌面端一键执行与实时进度**：选项目→点“开始剪辑”→后台跑 runner→SSE 推送阶段/日志/失败原因→可取消/重试；不再复制粘贴指令 | 体验（核心目标） | 真正实现“非技术用户一键剪辑” | TD-16/TD-10 |
| 5 | **门禁哈希链闭合**：PLAN、SUBTITLES、RENDER、QC、DELIVER 每步校验上游产物哈希；`settings` 任何变更立即标记旧交付失效并写 STALE/状态回退 | 质量/安全 | 杜绝旧成片冒充、绕过证据 | TD-04/TD-11/TD-23 |
| 6 | **完整计划校验 + rule 护栏统一**：clip 源时长边界、逐句对齐证据、rule 自动生成也走统一护栏、tagged 模式强制中间素材全覆盖、目标时长校验前移 | 正确性 | 失败前移到 PLAN，减少无效渲染 | TD-07/TD-15 |
| 7 | **编码器策略修正**：ENV 对候选编码器做“含 minrate 的样片试编码 + 码率实测”；默认选择保证 QC 下限；要求 libx264 可用；项目级配置覆盖并记录指纹 | 正确性+速度 | 消除 QSV 返工；平衡速度与码率 | TD-08 |
| 8 | **旧项目迁移与数据体检工具**：schema version + `migrate_project`（旧产物失效标记、重命名同步、串素材/重复编号/文案与素材一致性检测） | 安全/资产 | 保住存量项目，防止拿错素材 | TD-03/TD-24 |
| 9 | **抽帧/QC 性能优化**：批量抽帧（单 ffmpeg 多帧或 fps/select）、复用 media_inventory 探针、QC 合并 filter 图减少全解码遍数、修复联系表中文标签与 drawtext 预检 | 性能 | 前段与质检耗时减半以上 | TD-13/TD-20/TD-31 |
| 10 | **人工 QC/字幕审阅界面 + 字体打包**：桌面端展示 `qc_frames`/字幕条供人确认签核（记录真人 reviewer）；内置开源中文字体并配置回退，消除系统字体依赖 | 质量/合规 | 签核可信、跨机字幕一致 | TD-12/TD-19 |

> 若产品确认需要“音乐/口播”，把 **BGM/混音与授权清单**、**ASR 人声证据链路** 列为紧随其后的两项（TD-17）。

---

## 7. 复用 / 重构 / 新增落位摘要

| 类别 | 对象 | 处置 |
|---|---|---|
| 直接复用 | `fvs_common` 原子写/探针/解析/校验/SRT-ASS/指纹/安全删除；`generate_plan` 规则生成与冻结；`stage_env` 试编码；`stage_qc` 报告框架；`stage_deliver` 原子发布；桌面端上传清洗/建项目 staging/隐藏展示 | 保持接口，补测试后作为 V2 基础 |
| 小改后复用 | `stage_frames`（批量化、标签、drawtext 预检）；`stage_render`（HDR 顺序、编码器策略、缓存）；`stage_qc`（合并解码、平台版 QC）；`stage_subtitles`（与 RENDER 哈希绑定）；`build_instruction`（模板化） | 在 V2 Phase 1–2 完成 |
| 需要重构 | `桌面端.py`（拆分后端 API/前端/业务）；`fvs_common.py`（拆包）；`pipeline.py`（执行器/锁/增量）；`generate_plan.build_plan`（策略与校验分离） | 在 V2 Phase 2–3 完成 |
| 新建模块 | `scripts/fvs_runner.py`（或 `fvs_engine/` 包）、`project schema + migrate_project.py`、`visual_qc` 人工签核 API、`stage_asr`/BGM 混音（条件立项） | 见 V2_IMPLEMENTATION_PLAN |

---

## 8. 最终风险清单与需用户确认事项

### 8.1 必须先修复才能安全推进 V2（阻断项）
1. TD-01 HDR 色彩（目标机型直接相关）。
2. TD-02 假 4K 策略（成本与成片真实性）。
3. TD-03/TD-04 旧交付/设置变更的失效链（防止旧片当新片发布）。
4. TD-05/TD-06 锁、状态与恢复（自动化的前提，否则一键执行会放大竞争与脏状态）。
5. TD-07/TD-15 校验缺口（避免把错误计划写进冻结文案与成片）。
6. TD-11 哈希链（保证一键执行后门禁不被绕过）。
7. TD-08 编码器策略（否则一键执行会在 QC 处反复失败）。
8. TD-09 音频优先级（静音/原声是用户明确设置）。

### 8.2 需用户/产品确认的开放问题
- **BGM**：是否要做？风格、授权来源、是否默认关闭（当前 `TASK.md` 禁止未授权音乐）。【无法验证】
- **4K 定义**：当源素材只有 1080 时，`dual` 应该改为“仅交付 1080”还是“允许上采样但明确标注”？建议默认不造 4K，需要用户拍板。【推断/待决策】
- **一键执行的边界**：桌面上点击后是否允许在后台直接调用流水线（推荐，rule 模式可全自动；model 模式仍需 Agent 选镜或后续接入多模态模型 API）？【待决策】
- **WorkBuddy 的角色**：继续作为“选镜/签核 Agent”，还是推进为内置多模态分析服务（需评估成本/隐私/离线）？【无法验证】
- **字体授权**：`config/default.json` 使用 `Microsoft YaHei`（系统字体，不可随项目分发）；是否改用可随片分发的开源字体（思源黑体/Noto Sans CJK）？【待决策】
- **ASR/口播**：是否需要；若要，用本地模型还是外部服务（涉及家庭素材不上传外部服务的红线，须先授权）。【无法验证】
- **旧项目处置**：`2026-12-29_beibei_pumpkin_beef` 与 `2026-12-30_test` 是迁移后重剪，还是保留为历史归档；`2026-12-30_hongshaorou` 的串素材项目是否删除/重建。【待决策】

---

## 9. 证据附录

### 9.1 自动化测试（实际运行，2026-12-31）
```
test_units.py     : Ran 44 tests ... OK
test_desktop.py   : Ran 37 tests ... OK
test_bootstrap.py : Ran 4 tests ... OK
test_smoke.py     : 全链路 PASSED（含 QC 必须经视觉签核、dual 交付、retain→muted）
```
注：CI（`.github/workflows/ci.yml`）仅运行 `test_units.py`、`test_smoke.py`、`test_desktop.py`，未包含 `test_bootstrap.py`。

### 9.2 探针输出（系统临时目录执行，不改仓库）
```
# HDR 探针（合成 PQ/BT.2020 纯色 0.5s，libx265）
orange: current_chain=(142.0, 75.3, 26.0)  correct_chain=(148.0, 82.0, 30.0)
green : current_chain=(36.0, 93.0, 42.0)   correct_chain=(36.0, 93.0, 44.0)
red   : current_chain=(125.0, 30.0, 16.0)  correct_chain=(132.0, 37.0, 18.0)
# 音频优先级探针
project.json audio_mode=None, TASK.md="保留原声" -> plan muted=True, detect=(True, "edit_plan.output.muted")
# 计划越界探针（源时长 3s 级）
clip start=995 end=997 -> validate_model_plan=[] ; validate_edit_plan=[]
```

### 9.3 关键产物路径
- 旧项目状态证据：`projects/2026-12-29_beibei_pumpkin_beef/work/state.json`、`project.json`、`work/render_meta.json`、`output/validation_report.json`、`logs/stage_log.jsonl`
- 新项目交错/残留证据：`projects/2026-12-30_test/logs/stage_log.jsonl:20–26`、`work/frames.tmp.29196/`、`work/contact_sheet.tmp.29196.jpg`、`work/config_libx264.json`
- 串素材证据：`projects/2026-12-30_hongshaorou/input/original/01_01＿成品展示.mp4`（MD5 与 beibei 首素材一致）
- 历史记录（仅作参考）：`.workbuddy/memory/2026-12-31.md`、`.workbuddy-ai/memory/2026-12-30.md`

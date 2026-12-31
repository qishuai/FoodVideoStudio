# FoodVideoStudio 模块地图与依赖关系（MODULE_MAP）

- 审计基线：commit `ca19b27`（2026-12-30）
- 说明：行数由脚本逐文件统计；调用关系基于实际 `import` 与函数调用静态阅读（标注了运行期动态 import）。
- 相关文档：[PROJECT_AUDIT.md](./PROJECT_AUDIT.md)、[PIPELINE_REVIEW.md](./PIPELINE_REVIEW.md)、[TECH_DEBT.md](./TECH_DEBT.md)、[V2_IMPLEMENTATION_PLAN.md](./V2_IMPLEMENTATION_PLAN.md)

---

## 1. 目录总览

```text
FoodVideoStudio/
├─ AGENTS.md                     全局规则与门禁（100 行）
├─ WORKFLOW.md                   九阶段说明（93 行）
├─ README.md                     用户说明（142 行）
├─ SUBTITLE_GUIDE.md             字幕证据规范（55 行）
├─ TASK.md / templates/TASK.template.md
├─ 启动桌面端.bat                桌面端启动器（Python 探测/安装 + FFmpeg 引导）（115 行）
├─ 桌面端.py                     本地网页端：HTTP 服务 + API + 内嵌前端（1966 行）
├─ 给WorkBuddy的启动指令.txt     ← 已不存在，但 README 仍在引用（TD-29）
├─ pyproject.toml                元信息（requires-python >=3.10，零依赖）
├─ config/default.json           全局编码/导出/抽帧/字幕/音频/质检/规则默认值（97 行）
├─ scripts/                      流水线与工具（10 个模块 + 5 个辅助）
│  ├─ fvs_common.py              公共工具与校验（1316 行）
│  ├─ pipeline.py                九阶段统一入口（317 行）
│  ├─ generate_plan.py           规则生成计划 / 模型计划冻结（430 行）
│  ├─ stage_env.py               ENV（283 行）
│  ├─ stage_media.py             MEDIA（244 行）
│  ├─ stage_frames.py            FRAMES（347 行）
│  ├─ stage_subtitles.py         SUBTITLES（349 行）
│  ├─ stage_render.py            RENDER（813 行）
│  ├─ stage_qc.py                QC（647 行）
│  ├─ stage_deliver.py           DELIVER（396 行）
│  ├─ bootstrap_env.py           FFmpeg 自动检测/下载（258 行）
│  ├─ doctor.py                  环境自检（111 行）
│  ├─ create_project.py          命令行建项目（123 行）
│  ├─ cleanup_project.py         清理可再生中间文件（94 行）
│  ├─ workflow_state.py          手动记录阶段状态（33 行）
│  └─ README.md                  脚本说明（54 行）
├─ templates/                    TASK / copy / edit_plan / subtitle_evidence / visual_qc_review 模板
├─ tests/                        4 个测试文件（共 1776 行，88 个用例）
├─ shared/                       共享素材占位（仅 README.md，无字体/音乐实体）
├─ documentation/v2/             本审计文档
├─ projects/                     每道菜独立项目（不进 Git）
│  └─ YYYY-MM-DD_<pinyin>/
│     ├─ project.json / TASK.md / copy.txt / copy.original.txt
│     ├─ input/original/         素材副本
│     ├─ work/                   中间产物与状态
│     ├─ output/                 交付物
│     └─ logs/                   阶段日志
├─ .github/workflows/ci.yml      CI 矩阵（Ubuntu/Windows × Python 3.10/3.12）
├─ .desktop_state.json           桌面端“记住上次设置/隐藏项目”（不进 Git）
└─ .desktop_uploads/             上传暂存区（不进 Git）
```

---

## 2. 模块职责表

### 2.1 核心与编排

| 模块 | 角色 | 关键符号（行号） | 被谁依赖 |
|---|---|---|---|
| `scripts/fvs_common.py` | **事实上的公共内核**：常量、配置、原子 JSON、命令执行、工具定位、ffprobe、SRT/ASS、路径安全、指纹、文案解析、项目设置校验、计划校验（结构 + model 护栏）、视觉分析校验、时间线/转场、字幕绑定、音频模式、导出/调色策略 | `STAGES`(19)、`load_config`(45)、`write_json`(94)、`update_state`(103)、`run_cmd`(151)、`find_tool`(210)、`validated_tool`(251)、`usable_input_videos`(287)、`extract_rotation`(312)、`safe_rmtree`(336)、`probe_media`(357)、`srt/ass`(433–681)、`escape_ffmpeg_filter_path`(684)、`sha256_file`(692)、`input_fingerprint`(703)、`resolve_srt_path`(719)、`parse_copy`(766)、`plan_input_fingerprint`(807)、`validate_project_settings`(833)、`plan_mode`(888)、`validate_model_plan`(909)、`validate_edit_plan`(1023)、`validate_visual_analysis`(1140)、`effective_transition_durations`(1174)、`clip_timeline`(1198)、`plan_bound_subtitles`(1223)、`detect_audio_mode`(1257)、`detect_task_target_duration`(1307) | 全部 `stage_*`、`pipeline`、`generate_plan`、`bootstrap_env`、`doctor`、`cleanup_project`、`workflow_state`、`桌面端`（动态） |
| `scripts/pipeline.py` | **阶段调度与门禁**：前置阶段检查；ANALYSIS/PLAN 的模式判定与产物校验；调用各阶段；`status`/`stage`/`run` CLI | `_check_manual_stage`(64)、`_prerequisite_error`(213)、`run_stage`(229)、`print_status`(256)、`main`(273) | CLI、Agent |
| `scripts/generate_plan.py` | **计划生成与冻结**：rule 模式确定性 `build_plan`；model 计划 `freeze_model_plan` 回写 `copy.txt`/`project.json`；CLI `--force` | `_source_durations`(65)、`build_plan`(93)、`freeze_model_plan`(331)、`generate_plan`(404) | `pipeline`（延迟 import）、CLI、测试 |

### 2.2 阶段脚本

| 阶段脚本 | 输入 | 输出 | 关键符号 | 外部依赖 | 被谁调用 |
|---|---|---|---|---|---|
| `scripts/stage_env.py` | `config/default.json`（或 `--config`）、主机硬件 | `work/environment.json`；`state` | `_detect_hardware`(29)、`_test_encode`(97)、`_choose_preferred_encoder`(145)、`run_env`(170) | ffmpeg/ffprobe、PowerShell（Windows 硬件探测） | `pipeline`、`stage_render._resolve_encoder`（延迟）、`doctor`（复用 `_test_encode`） |
| `scripts/stage_media.py` | `input/original/*` | `work/media_inventory.json` | `_summarize_probe`(50)、`run_media`(135) | ffprobe | `pipeline` |
| `scripts/stage_frames.py` | `media_inventory.json`、素材 | `work/frames/`、`work/contact_sheet.jpg`、`work/frames_manifest.json` | `_sample_timestamps`(29)、`_drawtext_escape`(39)、`_build_contact_sheet`(44)、`run_frames`(87) | ffmpeg（每帧一次进程） | `pipeline` |
| `scripts/stage_subtitles.py` | `edit_plan.json`、`copy.txt`、`subtitle_evidence.json`（无计划时） | `work/subtitle_evidence.json`、`work/subtitle_review.json`、`output/subtitles.srt` | `_extract_entries`(32)、`run_subtitles`(42) | 无（纯逻辑） | `pipeline` |
| `scripts/stage_render.py` | `edit_plan.json`、`subtitles.srt`、`project.json`、`environment.json`、`config` | `work/rendered_candidate.mp4`、`work/render_meta.json` | `_resolve_encoder`(99)、`_build_fit_filter`(124)、`_build_encoder_opts`(149)、`_atempo_chain`(192)、`_is_hdr`(206)、`_color_prefix`(212)、`_audio_chain`(240)、`_video_chain`(270)、`_render_segment`(309)、`_concat_segments`(400)、`run_render`(494) | ffmpeg/ffprobe、字体（ASS） | `pipeline` |
| `scripts/stage_qc.py` | `work/rendered_candidate.mp4`、`render_meta.json`、`edit_plan.json`、`subtitles.srt`、`visual_qc_review.json` | `output/validation_report.json`、`work/qc_frames/` | `qc_duration_range`(48)、`_detect_black_and_freeze`(85)、`_run_qc_inner`(154)、`run_qc`(612) | ffmpeg/ffprobe（4~5 次全片解码） | `pipeline` |
| `scripts/stage_deliver.py` | `rendered_candidate.mp4`、`validation_report.json`、`edit_plan.json`、`subtitles.srt`、`project.json` | `output/final.mp4`/`final_4k.mp4`/`preview.jpg`/`report.txt`/`STALE_WARNING.txt` | `_required_outputs`(62)、`_build_preview`(76)、`_probe_info`(94)、`_downscale_platform`(122)、`_stale_reasons`(161)、`run_deliver`(185) | ffmpeg/ffprobe | `pipeline` |

### 2.3 工具与启动

| 模块 | 角色 | 关键符号 | 依赖 |
|---|---|---|---|
| `桌面端.py` | 本地网页端（准备阶段）：品牌化表单、上传暂存、体检摘要、文案/设置、生成项目、编辑已有项目、隐藏/恢复展示、打开文件夹、硬件条、WorkBuddy 指令生成 | `normalize_settings`(87)、`build_project_json`(118)、`build_instruction`(158)、`find_tool`(271)、`probe_media`(324)、`make_cover`(433)、`stripped_media_name`(463)、`validate_inputs`(485)、`generate_project`(513)、`scan_projects`(598)、`store_upload`(730)、`resolve_upload`(761)、`extract_copy_texts`(968)、`_pipeline_started`(1096)、`_sync_project_media`(1117)、`_sync_renamed_references`(1216)、`save_project`(1268)、`handle_api`(1369)、`PAGE_HTML`(1434)、`make_server`(1871)、`main`(1945) | stdlib；动态 import `fvs_common`（`find_tool` 282、`save_project` 1334） |
| `启动桌面端.bat` | 找 Python（PATH → `py -3` → WorkBuddy 内置 → 标准目录）→ 必要时 winget/官网安装 → `bootstrap_env.py` → `桌面端.py` | 标签 `:find_python`(42)、`:install_python`(95)、`:check_media`(34) | Windows shell、网络（安装时） |
| `scripts/bootstrap_env.py` | 启动前检查 FFmpeg/ffprobe/滤镜；缺失时 winget 安装或从 GitHub 下载 BtbN 压缩包解压到 `%LOCALAPPDATA%\FoodVideoStudio\ffmpeg\bin` | `check_media_env`(63)、`list_ffmpeg_filters`(44)、`_try_winget_install_ffmpeg`(97)、`extract_ffmpeg_bin_from_zip`(153)、`_try_direct_download_ffmpeg`(180)、`main`(200) | `fvs_common`、网络 |
| `scripts/doctor.py` | 自检：Python/ffmpeg/ffprobe/编码器（真实试编码）/滤镜；退出码 0/1 | `_validated_tool`(20)、`main`(31) | `fvs_common`、`stage_env._test_encode` |
| `scripts/create_project.py` | 命令行建项目：TASK.md + project.json + copy.txt + input/original | `slugify`(21)、`main`(30) | stdlib（**不依赖 fvs_common**） |
| `scripts/cleanup_project.py` | 清理 `work/` 可再生中间产物（默认 dry-run，`--apply` 才删），链接/越界拒绝 | `_safe_target`(28)、`main`(50) | `fvs_common` |
| `scripts/workflow_state.py` | 手动写阶段状态（PASSED 需 `--force` + `--note`） | `main`(14) | `fvs_common` |

### 2.4 测试与 CI

| 文件 | 行数 | 覆盖范围（实际用例） |
|---|---|---|
| `tests/test_units.py` | 641 | SRT 往返、计划校验、音频优先级、渲染辅助（atempo/编码参数）、工具定位、字幕门禁、交付陈旧拦截、规则生成（plain/tagged/容量边界）、allow_failed_media、自定义 srt_path、旋转、HDR 检测与滤镜前缀字符串、loudnorm 链、plan_mode 护栏、pipeline model 模式阻塞/冻结、xfade 注入、stage 顺序、双导出参数、调色预设、设置校验、标题 ASS、warm/sharpen 链、导出口径/字幕开关、xfade 白名单一致性、config 透传、config_sha256 |
| `tests/test_desktop.py` | 835 | 手动拼音、指令文本、建项目落盘、已有项目不覆盖、校验错误、扫描/恢复、状态读写、假文件体检不抛异常、媒体角色/去编号、页面关键提示、首页 token 守卫、上传/生成 HTTP、上传拒绝非视频/穿越、流式上传失败清理、生成错误、编辑详情/保存/双编号规范化/引用同步/改文案切 model/增删重排/穿越拒绝、体检摘要、硬件缓存、隐藏恢复、时长默认 60/自定义夹取、流水线启动后冻结、页面转义、界面元素、Windows 覆盖冲突、改文案失效 state |
| `tests/test_smoke.py` | 237 | 合成 3 段素材全链路（retain→muted、repair、QC 视觉签核前后、dual 交付、平台版尺寸、音轨），HDR→BT.709 标签，1080 模式只出 `final.mp4` 并删除旧母版 |
| `tests/test_bootstrap.py` | 63 | `check_media_env` 三类分支、zip 解压过滤（**CI 未执行**） |
| `.github/workflows/ci.yml` | 41 | Ubuntu + Windows × Python 3.10/3.12；安装 ffmpeg 并检查 4 个滤镜；运行 units/smoke/desktop（不含 bootstrap） |

---

## 3. 依赖关系图

```mermaid
flowchart TD
    subgraph 入口层
        DESK[桌面端.py]
        BAT[启动桌面端.bat]
        BOOT[bootstrap_env.py]
        CLI[pipeline.py CLI]
        DOC[doctor.py]
        CREATE[create_project.py]
        CLEAN[cleanup_project.py]
        WFS[workflow_state.py]
        GENCLI[generate_plan.py CLI]
    end

    subgraph 调度层
        PIPE[pipeline.py]
        GEN[generate_plan.py]
    end

    subgraph 阶段层
        ENV[stage_env.py]
        MEDIA[stage_media.py]
        FRAMES[stage_frames.py]
        SUBS[stage_subtitles.py]
        REND[stage_render.py]
        QC[stage_qc.py]
        DEL[stage_deliver.py]
    end

    CORE[fvs_common.py]

    BAT --> BOOT --> CORE
    BAT --> DESK
    DESK -. 动态 import .-> CORE
    CLI --> PIPE
    PIPE --> ENV & MEDIA & FRAMES & SUBS & REND & QC & DEL
    PIPE -. 延迟 import .-> GEN
    GEN --> CORE
    REND -. 延迟 import run_env .-> ENV
    DOC --> CORE
    DOC --> ENV
    CLEAN --> CORE
    WFS --> CORE
    CREATE -. stdlib only .-> CREATE
    ENV & MEDIA & FRAMES & SUBS & REND & QC & DEL --> CORE
    QC -. 延迟 import plan_bound_subtitles .-> CORE
```

**依赖特征**
- 拓扑是**星形 + 两条动态边**：几乎全部模块依赖 `fvs_common`；`桌面端` 与流水线仅在 `find_tool`、`update_state` 两处发生弱耦合；`pipeline → generate_plan`、`stage_render → stage_env` 为运行期延迟 import。
- **没有反向依赖**：阶段脚本不 import `pipeline`/`桌面端`，适合被新 runner 复用。
- `create_project.py` 是唯一完全不依赖 `fvs_common` 的业务脚本（模板路径、参数校验、JSON 结构各自维护一份，存在默认值漂移风险）。

### 3.1 函数级 fan-in / fan-out（热点）

| 符号 | 定义 | 被引用处（主要） | 风险 |
|---|---|---|---|
| `fvs_common.update_state` | 103 | 所有 stage、pipeline、cleanup_project、workflow_state、桌面端（动态） | 全局状态单点；无锁；粗粒度失效 |
| `fvs_common.load_config` | 45 | 所有 stage、pipeline、doctor、generate_plan | `--config` 仅 CLI 透传，桌面端无项目级配置 |
| `fvs_common.validated_tool` / `probe_media` | 251 / 357 | 各 stage | 每次调用都 `-version`/ffprobe，无缓存 |
| `fvs_common.validate_edit_plan` | 1023 | pipeline、stage_subtitles、stage_render、generate_plan | 任何字段变更影响多个阶段 |
| `fvs_common.validate_model_plan` | 909 | pipeline（model / 既有 rule 计划） | 常量写死；与桌面提示词重复 |
| `fvs_common.resolve_srt_path` | 719 | subtitles/render/qc/deliver | DELIVER 固定必需 `subtitles.srt`，与自定义路径冲突（TD-25） |
| `stage_render._video_chain` | 270 | `_render_segment` | 串联色彩/几何/调色/淡入淡出/setparams，HDR 顺序缺陷（TD-01） |

---

## 4. 模块间数据契约

> 当前**没有任何 schema 版本字段**；以下为实际读写关系与关键字段。

| 产物（相对项目根） | 写入方 | 读取方 | 关键字段 | 门禁/校验 |
|---|---|---|---|---|
| `project.json` | `桌面端.generate_project/save_project`、`create_project.py`、`generate_plan.freeze_model_plan`、用户手改 | `pipeline`、`generate_plan`、`stage_render/qc/deliver`、`桌面端` | `dish/date/audio_mode/plan_mode/target_duration_sec/export_mode/grade_preset/subtitle_enabled/subtitle_size/title_text/platforms/allow_failed_media/opening_*/closing_*/frozen_*` | `validate_project_settings`；参与 `plan_input_fingerprint` 与 `render_freshness` |
| `copy.txt`（或 `文案.txt`） | 用户、`桌面端.generate/save_project`（纯文案）、`generate_plan.freeze_model_plan`（带区间） | `pipeline`、`generate_plan`、`stage_subtitles`、`桌面端.extract_copy_texts`、指纹函数 | 纯文案 / `源 \| 文案` / `源 \| a-b[@speed] \| 文案`（空文案=无字幕过程镜头） | `parse_copy`；PLAN 要求与 `subtitle_text` 逐字同序；SUB/RENDER/QC/DELIVER 用 SHA 绑定 |
| `input/original/*` | `桌面端`（复制/编号/改名）、用户放入、`create_project` 占位 | 全部阶段只读 | 排序按数字前缀 | `input_fingerprint`（名+大小+mtime）；FRAMES 检查与 inventory 的 size/mtime 一致；RENDER 校验区间不超源时长（+0.5s 容差） |
| `work/state.json` | `fvs_common.update_state` | `pipeline.status`、`_prerequisite_error`、`桌面端._pipeline_started`、cleanup | `stages[9].status/note/updated_at` | 仅检查“上一阶段 PASSED”；重跑置下游 PENDING |
| `work/environment.json` | `stage_env` | `stage_render._resolve_encoder`、`stage_render` HDR zscale 检查、人工/医生 | `tools.ffmpeg/ffprobe`、`encoder_tests`、`filters`、`working/preferred_h264_encoder`、`hostname` | 缺失/主机变化/ffmpeg 路径失效时 RENDER 自动重跑 ENV |
| `work/media_inventory.json` | `stage_media` | `stage_frames`、`usable_input_videos`、`generate_plan._source_durations` | `files[].filename/status/duration_sec/size_bytes/mtime_ns/path/video{...}` | 文件名+大小+mtime 匹配；旧项目格式不含 `mtime_ns/color_*` 字段（见 TD-03） |
| `work/frames_manifest.json`、`work/frames/`、`work/contact_sheet.jpg` | `stage_frames` | Agent/模型（人工看图）；无代码消费者 | 每素材帧列表（时间、路径）、联系表、错误、成功率 | 覆盖率：每素材 ≥80%、整体 ≥90%、至少 1 帧、联系表成功 |
| `work/visual_analysis.json` | Agent/模型 | `pipeline.ANALYSIS` | `clips[]`（也接受 `items/videos/analysis`）：`source/filename/file` + `description/content/action` | `validate_visual_analysis`（只查逐素材非空描述 + 是否覆盖全部输入素材） |
| `output/edit_plan.json` | Agent（model）、`generate_plan.generate_plan`（rule 自动） | `pipeline.PLAN`（校验/冻结/盖章）、`stage_subtitles/render/qc/deliver` | `output{width,height,fps,crf,preset,hw_quality,target_duration_sec,audio_mode,muted}`、`color_grade`、`subtitles{enabled,srt_path,burn_in}`、`clips[]{source,start,end,speed,fit,transition_after,fade_in/out,color_grade,subtitle_text,note}`、`_input_fingerprint` | `validate_edit_plan`（结构）+ `validate_model_plan`（护栏，rule 自动生成时被跳过）+ 指纹比对（仅 PLAN） |
| `work/subtitle_evidence.json` | `stage_subtitles`（计划绑定自动生成 USER 证据）或人工/Agent | `stage_subtitles` | `text/start/end/confidence/needs_user_confirmation/evidence[]{type,source}` | 无证据/纯 INFERENCE/低置信度/待确认/时间非法/重叠拦截；保留 5 份备份 |
| `work/subtitle_review.json` | `stage_subtitles` | `stage_deliver`（仅写入报告） | `status/entry_count/warning_count/srt_sha256/evidence_sha256` | 不参与 RENDER/QC 校验（TD-11） |
| `output/subtitles.srt`（或 `plan.subtitles.srt_path`） | `stage_subtitles` | `stage_render`（烧录）、`stage_qc`（时间戳/条数）、`stage_deliver`（新鲜度/交付） | SRT | SRT 往返校验；QC 检查结束时间 ≤ 成片时长 +0.15；条数 = `plan_bound_subtitles` 合并后条数 |
| `work/rendered_candidate.mp4`、`work/render_meta.json` | `stage_render` | `stage_qc`（候选 + 新鲜度）、`stage_deliver`（复制/降采样） | 指纹：`edit_plan_sha256/subtitles_sha256/input_fingerprint/config_sha256/project_json_sha256/copy_sha256/candidate_sha256`；`encoder/width/height/muted/export_mode/grade_preset/title_text/expected_duration_sec` | QC 逐项比对当前文件；旧版 `render_meta` 无这些字段 → 必失败 |
| `work/qc_frames/*.jpg`、`work/visual_qc_review.json` | `stage_qc`（抽帧）、人工或 Agent（签核） | 人/Agent（查看）；`stage_qc`（校验签核） | `qc_frames[]`；review：`status/candidate_sha256/reviewer/checked_at` | 必须为 PASSED、哈希等于当前候选、reviewer 非空、时间不晚于当前；无法证明“真的看过” |
| `output/validation_report.json` | `stage_qc`（先写 FAILED 占位，再写最终） | `stage_deliver` | `overall_status/checks[]/candidate_sha256/edit_plan_sha256/subtitles_sha256/input_fingerprint/config_sha256/project_json_sha256/copy_sha256/duration_sec/audio_stream_count` | DELIVER 要求 `overall_status=PASSED` 且所有哈希与当前文件一致 |
| `output/final.mp4`、`output/final_4k.mp4`、`preview.jpg`、`report.txt`、`STALE_WARNING.txt`、`cover.jpg` | `stage_deliver`（cover 由桌面端生成） | 用户/发布 | 视 `export_mode` 与候选尺寸决定 | 原子替换；失败写 `STALE_WARNING.txt`；不自动清理旧 `cover.jpg` |
| `logs/stage_log.jsonl`、`logs/stage_*.log` | `update_state`、`run_cmd` | 人/Agent 排障 | 阶段事件；命令与 stdout/stderr | 只会追加，无轮转 |

### 4.1 一次完整任务的数据流

```mermaid
sequenceDiagram
    actor U as 用户
    participant D as 桌面端.py
    participant A as WorkBuddy Agent
    participant P as pipeline.py
    participant S as stages
    U->>D: 填菜名/上传素材/写文案/设置
    D->>D: 上传→.desktop_uploads/<id>/name（ffprobe 摘要）
    D->>D: generate_project：copy2 到 projects/<日期_拼音>/input/original/NN_名 + copy.txt + project.json + TASK.md + cover
    D-->>U: 显示指令文本
    U->>A: 粘贴指令
    A->>P: run --from ENV --to FRAMES
    P->>S: ENV→environment.json；MEDIA→media_inventory.json；FRAMES→frames/contact_sheet
    A->>A: 读 frames 写 work/visual_analysis.json
    A->>A: 写 output/edit_plan.json（text 与 copy.txt 逐字同序）
    A->>P: stage ANALYSIS / PLAN
    P->>P: 校验；model 计划冻结回写 copy.txt + project.json，切 rule；盖章 _input_fingerprint
    A->>P: run --from SUBTITLES --to RENDER
    P->>S: SUBTITLES→subtitles.srt+review；RENDER→candidate+render_meta
    A->>P: stage QC（首次因视觉签核 FAILED，输出 qc_frames）
    A->>A: 看 qc_frames 写 work/visual_qc_review.json
    A->>P: stage QC（通过）→ validation_report.json
    A->>P: stage DELIVER → final_4k/final + preview + report
    A-->>U: 汇报成片路径、QC 结果、未验证项
```

---

## 5. 耦合与重复实现清单

### 5.1 高耦合点（按影响排序）

| # | 耦合点 | 位置 | 表现 | 影响 |
|---|---|---|---|---|
| C1 | 上帝模块 | `scripts/fvs_common.py`（1316 行，60+ 顶层符号） | 常量、I/O、媒体、校验、业务策略混在一起 | 改一处回归面全阶段；难以单测拆分；新功能倾向继续堆进去 |
| C2 | 前后端+业务单体 | `桌面端.py`（1966 行，其中 `PAGE_HTML` 约 434 行含内嵌 JS/CSS） | 后端 API 与浏览器 DOM 逻辑、文案、HTTP 处理同文件 | UI 迭代需改 Python 字符串；无法独立测试前端；无法并行开发 |
| C3 | 隐式文件契约 | 阶段之间（§4） | 依赖固定路径与字典键存在性，无 schema 版本/校验器 | 字段改名静默破坏旧项目；旧 `render_meta`/`edit_plan`/`inventory` 直接失效（TD-03） |
| C4 | 规则常量双重维护 | `fvs_common.validate_model_plan`（909） ↔ `桌面端.build_instruction`（158） ↔ AGENTS/WORKFLOW | “0.8–3.5s / 0.5–2.0 / ±2s / 每条中间素材至少一次”在代码与提示词各写一份 | 护栏调整时提示词不同步 → 模型按旧规则写计划被拒 |
| C5 | 状态副作用外溢 | `update_state`（103）被所有阶段、桌面端、cleanup 调用 | 任何阶段变化都连带清空下游全部状态 | 粗粒度重跑（TD-06）；并发写竞争（TD-05） |
| C6 | 渲染反向驱动环境 | `stage_render._resolve_encoder`（99）→ `stage_env.run_env`（170） | 渲染进程内部触发 ENV 并改全局 state | 状态倒挂（上游 PENDING、下游 PASSED） |
| C7 | 配置单文件全局广播 | `config/default.json` + `--config` | 同一份配置同时含编码、导出、字幕、音频、质检、规则默认值 | 任一项改动都改 `config_sha256` → 旧项目 `render_freshness` 全部失效；无法做项目级覆盖 |
| C8 | 指纹函数与业务耦合 | `plan_input_fingerprint`（807）拼接 `copy.txt`/`project.json`/素材名与大小 | 任何设置/文案/改名都会让已冻结计划变 stale | 纯规范化改名后引用同步了但指纹不重算（TD-23） |

### 5.2 重复实现清单

| 能力 | 实现 A（规范源） | 实现 B（重复） | 差异/风险 | 处理建议 |
|---|---|---|---|---|
| 工具定位 `find_tool` | `fvs_common.py:210` | `桌面端.py:271`（先试 `fvs_common`，失败走内置等价逻辑） | 两套维护；环境变量/目录列表需同步 | 桌面端只保留 import，删内置兜底（或抽小模块） |
| 媒体探针 `probe_media` | `fvs_common.py:357`（完整 JSON、支持 config、attached_pic 由调用方处理） | `桌面端.py:324`（简化：取第一个视频流、只认 `side_data_list` 旋转、不认 `tags.rotate`、不处理 attached_pic、不读 color_space/primaries） | 同一素材桌面显示“横屏/HDR/分辨率”可能与 MEDIA 结论不一致（如旋转元数据只在 tags.rotate） | 桌面端复用 `fvs_common.probe_media` 并做摘要适配 |
| 硬件探测/试编码 | `stage_env._detect_hardware`(29) / `_test_encode`(97，4K 真实规格) | `桌面端.detect_hardware`(913) / `_ps_query`(865) / `_detect_encoder`(877，320×568) | 桌面顶栏显示“渲染编码器 h264_qsv”，ENV/渲染实际可能选 libx264；试编码结论不一致 | 桌面端调用 `doctor`/ENV 结果缓存 |
| 文案解析 `parse_copy` | `fvs_common.py:766`（模板分离、全半角归一在 generate_plan） | `桌面端.py:extract_copy_texts`(968) + `_RANGE_PART_RE`(944) | 桌面端仅解析显示用；若格式边界变化易与流水线解析不一致（如区间不匹配时把 `range|text` 整体当文案） | 统一调用 `parse_copy`（只做展示投影） |
| 素材排序 | `fvs_common._numeric_sort_key`(35) | `generate_plan._sort_key`(60)、`桌面端._media_sort_key`(1010) | `fvs_common` 用 `name.lower()`，另外两处用原名；大小写混合文件名排序可能不同 | 统一到 `fvs_common` |
| 旋转解析 | `fvs_common.extract_rotation`(312) | `stage_media._extract_rotation`(45)、`stage_render._extract_rotation`(93)（空壳包装） | 薄包装可接受，但增加阅读噪音 | 保留或直接在调用处用统一函数 |
| 视频扩展名 | `fvs_common.VIDEO_EXTENSIONS`(31) | `桌面端.VIDEO_EXTS`(713) + 前端 JS `VIDEO_EXTS`(1732) | 三处内容目前一致；改一处即漂移 | 生成前端常量或由 API 下发 |
| copy 文件名列表 | `fvs_common.COPY_FILE_NAMES`(736) | `generate_plan.COPY_NAMES`(53，未使用)、`桌面端._copy_file`(960)、`桌面端.save_project`(1319) 内联 `("copy.txt","文案.txt")` | 新增别名要改多处 | 统一 `find_copy_path` |
| 槽位/转场校验常量 | `fvs_common._VALID_XFADE_TRANSITIONS`(1007) | `stage_render._XFADE_TRANSITIONS`(65，别名) | 单源真相（测试有断言） | 保持 |
| 编码参数构造 | `stage_render._build_encoder_opts`(149) | `stage_env._test_encode`(97)、`桌面端._detect_encoder`(877) 各自写质量参数 | 三套参数（preset/crf/hw_quality/qsv 参数）同步风险；ENV 试编码与成片编码参数可能不一致 | 抽出 `encoder_options()` 供三处共用 |
| 默认目标时长 | `桌面端.DEFAULT_SETTINGS`=60(44) | `config quality`=25–30、`create_project --duration`=28、`generate_plan target` fallback=28、`TASK.template`=25–30 | 入口不同默认不同，文档互相打架 | 单一默认 + 文档同步 |
| 导出模式/画布 | `fvs_common.export_mode/export_canvas`(520–547) | `stage_render`(534–548) 与 `stage_qc`(224–230) 各自再读 `settings`、`generate_plan`(295–297) 再写一次 | 逻辑重复但口径一致；新增模式需改四处 | 保持函数但集中调用 |
| `_validated_tool`/`_probe_with_config` 包装 | 各 stage 各自定义同名薄包装 | `stage_env/stage_media/stage_render/stage_qc` | 纯噪音 | 直接调用 `fvs_common` |
| 死代码 | — | `stage_deliver.REQUIRED_OUTPUTS`(52)、`generate_plan.COPY_NAMES`(53)、`stage_deliver` 未用 `hashlib`、`_stale_reasons` 未用 `dirs` 参数 | 误导读代码的人以为交付清单在此定义 | 删除或标注 |

---

## 6. 新增功能应该放在哪里（V2 目标模块边界）

> 以下是**建议的目标结构**，用于 V2 排期与分工；本次审计不修改任何代码。

```text
scripts/
├─ fvs_common.py            （过渡期保留；逐步 re-export 到 fvs_core，避免一次性大爆炸）
├─ fvs_core/                （新包：内聚、可单测、无副作用）
│  ├─ config.py             配置读取 + schema 校验 + 默认值单一来源 + 项目级覆盖
│  ├─ paths.py              项目路径解析/链接安全/原子写
│  ├─ media.py              ffprobe 封装、旋转/HDR/分辨率分类、封面截取策略
│  ├─ plan.py               copy 解析、edit_plan 校验（统一 source 边界/时长/护栏）、时间线
│  ├─ subtitles.py          SRT/ASS、证据模型、计划绑定
│  ├─ fingerprints.py       所有产物/输入指纹与新鲜度判定（统一定义“哪些变化使什么失效”）
│  ├─ state.py              state 读写 + 运行锁 + 阶段依赖/增量判定
│  └─ ffmpeg.py             工具定位、编码器参数、滤镜图构建（含正确 HDR 链）
├─ fvs_runner.py            （新）唯一执行入口：持锁、按依赖增量执行、异常回收、重试、事件回调/进度、断点续跑
├─ migrate_project.py       （新）项目 schema 版本迁移、旧产物失效标记、串素材/重名/文案一致性体检
├─ stage_asr.py             （条件新增）人声检测/ASR → work/audio_analysis.json（默认关闭，需授权）
├─ stage_audio_mix.py       （条件新增）BGM/音效混音，读取 shared/music/manifest.json 授权清单
├─ stage_*.py               现有阶段（继续被 runner 调用；改为纯函数式、接收上下文/缓存目录）
├─ pipeline.py              保留为 CLI 薄壳，内部转调 fvs_runner
└─ …

桌面端/（新目录，取代单体 桌面端.py；可保留根目录 桌面端.py 作为入口薄壳兼容 .bat）
├─ server.py                HTTP 服务、token 校验、静态资源、SSE 进度流
├─ api/                     projects.py / uploads.py / settings.py / runner.py / signoff.py / assets.py
├─ domain/                  项目详情、指令渲染、项目列表真实状态
└─ static/                  index.html / app.js / styles.css（从 PAGE_HTML 拆出）

templates/
└─ agent_instruction.md     （新）提示词模板单一来源，由代码注入规则常量（不再在 Python 里拼长字符串）
```

### 6.1 功能 → 落位映射

| 新功能 / 改动 | 放置位置 | 依赖的现有能力 | 关联债务 |
|---|---|---|---|
| 运行锁 / 单写者 / 并发拒绝 | `fvs_core/state.py` + `fvs_runner.py` | `state.json` 读写 | TD-05 |
| 增量执行 / 只重跑受影响阶段 | `fvs_core/fingerprints.py` + `fvs_runner.py` | 现有指纹函数（扩展为按阶段输入输出） | TD-06/TD-31 |
| 失败回收 / 重试 / 断点续跑 / 进度事件 | `fvs_runner.py` | 阶段返回值约定（0/1 + state） | TD-06 |
| HDR 色彩修复 + HDR 回归测试 | `fvs_core/ffmpeg.py`（`_color_prefix`/`_build_fit_filter` 合并为一个色彩归一函数） | `stage_render` 现有滤镜链 | TD-01 |
| 源分辨率/HDR 策略与导出建议 | `fvs_core/media.py` + `stage_media` + 桌面端表单 | `media_inventory` | TD-02 |
| 项目 schema 版本 / 旧项目迁移 / 陈旧标记 | 新 `migrate_project.py` + `fvs_core/state.py` | `project.json`、`state.json`、`render_meta` | TD-03/TD-04/TD-23 |
| 设置变更即失效 | `fvs_core/fingerprints.py`（统一“设置变更→旧交付失效+STALE_WARNING”）+ 桌面端 `save_project` | `validation_report` 哈希 | TD-04 |
| 计划校验统一（源边界/时长/护栏/allow_failed_media） | `fvs_core/plan.py`（合并 `validate_edit_plan` + `validate_model_plan` 的边界检查） | 现有两个校验器 | TD-07/TD-15 |
| 音频优先级修复 | `fvs_core/plan.py`（`build_plan` 默认值改为不写 plan 的静音字段/按 project>TASK 解析） | `detect_audio_mode` | TD-09 |
| 门禁哈希链（PLAN/SUB/RENDER/QC/DELIVER） | `fvs_core/fingerprints.py` + `stage_subtitles/render/qc/deliver` | `subtitle_review.srt_sha256`、`plan._input_fingerprint` | TD-11 |
| 编码器策略（含 minrate 实测） | `fvs_core/ffmpeg.py` + `stage_env` | `environment.json` | TD-08 |
| 抽帧批量化 / 联系表标签 / drawtext 预检 | `stage_frames.py`（内部改造）+ `fvs_core/ffmpeg.py` | 现有帧提取 | TD-13 |
| 渲染分段缓存 | `fvs_runner.py` + `stage_render.py`（按 clip 输入哈希缓存 segment） | 现有 `_render_segment` | TD-31 |
| 人工 QC/字幕审阅页面 | 桌面端 `api/signoff.py` + `static/` | `work/qc_frames`、`visual_qc_review.json` | TD-12 |
| 一键“开始剪辑” | 桌面端 `api/runner.py` + `fvs_runner.py`（SSE） | pipeline/stages | TD-10/TD-16 |
| 上传优化（去双拷贝/限额/清理） | 桌面端 `api/uploads.py` | `.desktop_uploads`、`generate_project` | TD-10 |
| BGM/混音（若立项） | 新 `stage_audio_mix.py` + `shared/music/manifest.json` + `config.audio.music` | `stage_render` 音频链 | TD-17 |
| ASR（若立项） | 新 `stage_asr.py` → `work/audio_analysis.json` → 证据候选 | `stage_subtitles` 证据门禁 | TD-17 |
| 指令模板化/单一规则源 | `templates/agent_instruction.md` + 渲染函数 | `build_instruction` | TD-14/TD-29 |
| 字体打包/回退 | `shared/fonts/` + `ASS` 字体名配置 + 预检 | `srt_items_to_ass` | TD-19 |

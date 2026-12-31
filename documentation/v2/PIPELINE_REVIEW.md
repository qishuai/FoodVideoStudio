# 九阶段剪辑流水线审查（PIPELINE_REVIEW）

- 审计基线：commit `ca19b27`
- 审查对象：`scripts/pipeline.py`、`scripts/fvs_common.py`、`scripts/generate_plan.py`、`scripts/stage_*.py`、`scripts/workflow_state.py`
- 相关文档：[PROJECT_AUDIT.md](./PROJECT_AUDIT.md)、[MODULE_MAP.md](./MODULE_MAP.md)、[TECH_DEBT.md](./TECH_DEBT.md)、[V2_IMPLEMENTATION_PLAN.md](./V2_IMPLEMENTATION_PLAN.md)

---

## 1. 总览与状态机

### 1.1 阶段与状态

`fvs_common.py:19–30` 定义：

- 阶段：`ENV → MEDIA → FRAMES → ANALYSIS → PLAN → SUBTITLES → RENDER → QC → DELIVER`
- 状态：`PENDING / RUNNING / PASSED / FAILED / BLOCKED / NOT_VERIFIED`

`fvs_common.update_state(project, stage, status, note)`（103–148）的行为：
1. 读写 `work/state.json`（原子替换），并向 `logs/stage_log.jsonl` 追加一行。
2. **重跑失效**：把位于该阶段之后的所有非 `PENDING` 阶段重置为 `PENDING`，note=`invalidated by {stage} re-run`（131–137）。
3. 写入该阶段的 `status/note/updated_at`。

`pipeline._prerequisite_error`（213–226）只检查**紧邻上一阶段**是否 `PASSED`；不检查更早阶段，也不检查指纹。

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> RUNNING: 阶段开始(update_state RUNNING)
    RUNNING --> PASSED: 强制门禁通过
    RUNNING --> FAILED: 校验/执行失败
    RUNNING --> BLOCKED: 缺上游产物/前置未过/缺 copy
    PASSED --> PENDING: 任意上游阶段重跑
    FAILED --> RUNNING: 修复后重跑
    BLOCKED --> RUNNING: 补齐条件后重跑
    RUNNING --> RUNNING: 进程崩溃/异常未捕获(无回收)
```

### 1.2 门禁的真实来源

| 门禁 | 来源 | 是否代码强制 | 说明 |
|---|---|---|---|
| 环境/编码器/滤镜 | `stage_env.run_env`（222–223） | 是 | 要求 ffmpeg/ffprobe/≥1 编码器/4 滤镜/Python≥3.10/priority 合法 |
| 素材可解析 | `stage_media.run_media`（205–230） | 是 | 全部失败 FAILED；部分失败且未列入 `allow_failed_media` 则 BLOCKED |
| 抽帧覆盖 | `stage_frames.run_frames`（297–311） | 是 | 每素材 ≥80%、整体 ≥90%、联系表成功 |
| ANALYSIS 产物 | `pipeline._check_manual_stage`（76–108） | 是（但较弱） | model：`visual_analysis.json` 逐素材非空描述；rule：直接 PASSED（需 copy.txt） |
| model 选镜护栏 | `validate_model_plan`（909–1000） | 是（仅非自动生成时） | 首尾素材/顺序/中间素材全覆盖/0.8–3.5s/speed 0.5–2.0/文案逐字同序/总时长 ±2s |
| 计划结构 | `validate_edit_plan`（1023–1137） | 是 | 输出参数、源路径在 input 内、速度/适配/转场/调色/字幕路径 |
| 计划输入新鲜度 | `pipeline._check_manual_stage`（167–190） | 是（仅 PLAN 阶段） | 带印章比对 `plan_input_fingerprint`；旧 plan 与 rule 重建比对 clip_key |
| 字幕证据 | `stage_subtitles.run_subtitles`（157–295） | 是 | 证据类型/非 INFERENCE/置信度/待确认/时间/重叠/条数/长度警告 |
| 渲染参数 | `stage_render.run_render`（518–632） | 是 | plan 结构、project.json 校验、HDR 需 zscale、源范围、字幕文件存在 |
| QC 强制项 | `stage_qc._run_qc_inner`（578–579） | 是 | 所有 `required=True` 且非 PASSED 则整体 FAILED |
| 视觉签核 | `stage_qc`（511–545） | 是（形式） | JSON 字段 + 候选哈希 + reviewer 非空 + 时间合法；无法验证“确实看过图” |
| 渲染新鲜度 | `stage_qc`（549–576） | 是 | 候选/计划/字幕/输入/配置/project.json/copy 哈希 |
| 交付新鲜度 | `stage_deliver._stale_reasons`（161–182） | 是 | 与 QC 报告比对候选/计划/字幕/输入/配置/project.json/copy |
| “失败自动修复 3 轮” | AGENTS/提示词 | 否 | 无代码实现 |
| “逐句写明对齐依据” | AGENTS/WORKFLOW | 否（仅结构校验） | 见 TD-07 |
| rule 模式“不许漏剪中间素材” | 文档 | 部分 | plain 模式保证；tagged 模式不保证；自动生成后跳过 `validate_model_plan`（TD-15） |

> 结论：**确有必要性的门禁本身大多是真实代码**，但存在 4 个结构性缺口：
> ①PLAN 校验缺口与 rule 自动生成跳过护栏（TD-07/TD-15）；
> ②跨阶段哈希链在 PLAN 之后断开（TD-11）；
> ③视觉签核与 `workflow_state --force` 是“自签”（TD-12）；
> ④上游状态失效粗粒度、并发/崩溃无保护（TD-05/TD-06）。

---

## 2. 指纹与信任链

### 2.1 现有指纹定义

| 指纹 | 定义位置 | 计算内容 | 使用位置 |
|---|---|---|---|
| 单文件 SHA-256 | `sha256_file`（692） | 文件内容 | `render_meta`、`validation_report`、`subtitle_review`、`DELIVER` 校验 |
| `input_fingerprint` | 703–709 | `input/original` 中每个视频文件名 + 大小 + `mtime_ns` | RENDER → `render_meta` → QC → DELIVER |
| `plan_input_fingerprint` | 807–824 | `copy.txt` 字节 + `project.json` 字节 + 素材名与大小 | PLAN 盖章与校验（**仅 PLAN**） |
| `config_sha256` | 350–354 | 载入后的 config dict 规范化 JSON | RENDER → `render_meta` → QC → DELIVER |
| 候选/计划/字幕/设置等 | `stage_render` 的 `meta`（759–797） | 各文件 SHA-256 | QC `render_freshness`、DELIVER `_stale_reasons` |

### 2.2 信任链现状

```mermaid
flowchart LR
    COPY[copy.txt] -->|plan_input_fingerprint| PLAN[PLAN 盖章/校验]
    PROJ[project.json] --> PLAN
    MAT[input/original 名称+大小] --> PLAN
    PLAN -. 未再校验 .-> REND
    PLAN -->|edit_plan_sha256| REND[RENDER render_meta]
    COPY -->|copy_sha256| REND
    PROJ -->|project_json_sha256| REND
    CFG[config] -->|config_sha256| REND
    SUB[subtitles.srt] -->|subtitles_sha256| REND
    REND -->|candidate_sha256| QC[QC validation_report]
    REND -->|各指纹复算| QC
    QC -->|全部指纹复算| DEL[DELIVER]
    SUBREV[subtitle_review.srt_sha256] -. 未使用 .-> REND
    SUBREV -. 未使用 .-> QC
    VQR[visual_qc_review.json<br/>人工/Agent 自签] --> QC
```

**断点（【事实】）**
1. **PLAN → RENDER 断开**：`_input_fingerprint` 只在 `pipeline._check_manual_stage`（167–190）校验。`stage_render.run_render`（518–524）只跑 `validate_edit_plan`；`stage_qc` 也不读它。若跳过 PLAN 直接改 `copy.txt`/`project.json` 后重跑 RENDER，QC 的新鲜度比对的是“渲染之后”的文件，仍然通过。
2. **SUBTITLES → RENDER 断开**：`stage_subtitles` 写入 `work/subtitle_review.json.srt_sha256`，但 `stage_render`、`stage_qc`、`stage_deliver` 都不读该文件（仅 DELIVER 在 `report.txt` 里读 `entry_count/warning_count`，`stage_deliver.py:305`）。手动改 `output/subtitles.srt` 后直接重跑 RENDER，生成的 render_meta 记录新 SRT 哈希，QC 判“一致”，`subtitle_review.json` 的旧哈希被忽略。
3. **预览/封面/报告无指纹**：`preview.jpg`、`report.txt`、`cover.jpg` 未被任何门禁哈希绑定（次要）。
4. **平台版未进 QC**：`final_4k.mp4` 与候选字节一致；`final.mp4` 由 DELIVER 现场降尺度，仅校验宽高（`stage_deliver.py:294–298`），不检查码率下限/音轨/可解码（TD-20）。
5. **签核可自签**：QC 失败报告会直接给出 `candidate_sha256` 与要写的 JSON 模板（538–544），Agent 无需看图即可写入通过；`workflow_state.py --force --note` 也可直接标 PASSED（TD-12）。

### 2.3 泄漏/绕过路径小结

| 绕过方式 | 能否通过 QC | 证据 |
|---|---|---|
| 改 `copy.txt` 后跳过 PLAN 直接跑 RENDER→QC→DELIVER | 能（只要 `edit_plan.subtitle_text` 仍与 `subtitle_review` 阶段一致；RENDER 只校验结构） | 代码路径 `stage_render.py:518–524`、`stage_qc.py:549–576` |
| 手改 `output/subtitles.srt` 后重跑 RENDER→QC→DELIVER | 能（时间戳/条数合格即可；RENDER/QC 不比对 `subtitle_review.srt_sha256`） | 同上 |
| 改 `project.json` 设置后直接跑 RENDER→QC→DELIVER（不跑 PLAN） | 能；且若只改设置不跑任何阶段，`state` 仍显示旧 `DELIVER PASSED` | `桌面端.py:1309–1341` |
| 用 `workflow_state.py --force` 标阶段 PASSED | 可以伪造状态；但后续实际阶段若执行仍会按真实产物校验（QC/DELIVER 会查文件） | `workflow_state.py:20–27` |
| 不看图直接写 `visual_qc_review.json` | 能 | `stage_qc.py:511–545` |

---

## 3. 逐阶段审查

### 3.1 ENV（`scripts/stage_env.py`）

- **入口**：`run_env(project, config_path)`（170）。
- **产物**：`work/environment.json`（工具路径/版本、硬件、编码器列表、真实试编码结果、滤镜、首选编码器）。
- **代码门禁**：ffmpeg/ffprobe 可运行；`video.encoder_priority` 为非空字符串列表；至少一个编码器在 `2160×3840@30`（config 值）下完成 0.5s 真实试编码；`zscale/tonemap/loudnorm/ass` 四个滤镜存在；Python≥3.10（170–271）。
- **实现核对**：
  - 真实试编码使用 `lavfi color=orange` 0.5s，参数与成片编码器参数一致（`_test_encode` 97–142）；优先硬件编码器可通过 `prefer_hardware_encoder=false` 关闭（158–163）。
  - Windows 用 PowerShell 查询 CPU/GPU 名称（29–65）。
- **缺陷/薄弱点**：
  - **TD-08**：不验证编码器是否遵守 `-minrate`（QSV 忽略），也不要求 `libx264` 可用（而 DELIVER 平台版强依赖 libx264，`stage_deliver.py:130–135`）。实测 `test` 项目因此先在 QC 失败，再手工换配置重跑 ENV。
  - **未检查 `drawtext`**（FRAMES 联系表使用，`stage_frames.py:68`）与 **字体可用性**（ASS 依赖 `Microsoft YaHei`）；ENV 仍 PASSED 后或缺 `drawtext` 时 FRAMES 失败。
  - 硬件探测与 `桌面端.detect_hardware` 重复且结论可能不同（见 MODULE_MAP §5.2）。
  - `environment.json` 没有 `prefer_hardware_encoder`/配置哈希字段的旧版本会被 `stage_render._resolve_encoder` 视为“缺 preferred”重跑（当前样本 `beibei` 即为旧格式）；重跑 ENV 会连带失效全部下游（TD-06）。
- **重跑影响**：重跑 ENV 会把 MEDIA..DELIVER 全部置 PENDING（`update_state`）。

### 3.2 MEDIA（`scripts/stage_media.py`）

- **入口**：`run_media`（135）。
- **产物**：`work/media_inventory.json`。
- **代码门禁**：`input/original` 有视频；至少 1 个可解析；存在解析失败时必须在 `project.json.allow_failed_media` 中逐一确认，否则 BLOCKED（205–230）。
- **实现核对**：
  - 只读 `ffprobe -show_format -show_streams`；选最大非 attached_pic 视频流；旋转后 `display_width/height`；记录 `color_space/primaries/transfer/range`、音轨明细、`mtime_ns`、`fingerprint`（50–132）。
  - 单个损坏文件不会中断整体扫描（164–185）。
- **缺陷/薄弱点**：
  - **TD-02**：虽记录了 `display_width/height` 与 HDR 字段，但**没有任何策略消费它**（不警告“源是 1080 却选 dual”、不计算真实 4K/上采样倍数）。两个样本项目全部素材为 1080×1920。
  - 无跨项目重复素材/串素材检测（`hongshaorou` 与 `beibei` 素材 MD5 相同未被发现，TD-24）。
  - 未记录旋转元数据位置变化对 `tags.rotate` 的旧版本兼容（`fvs_common.extract_rotation` 已兼容；样本旧 inventory 无此字段）。
  - 探针结果不被 RENDER 复用（RENDER 再用 ffprobe 逐 clip 探一次）。
- **重跑影响**：失效 FRAMES 及之后全部阶段。

### 3.3 FRAMES（`scripts/stage_frames.py`）

- **入口**：`run_frames`（87）。
- **产物**：`work/frames/<NN_安全名_哈希>/f_XX_时间s.jpg`、`work/contact_sheet.jpg`、`work/frames_manifest.json`。
- **代码门禁**：
  - 先校验 inventory 的每条源都在 `input/original` 下且 size/mtime 未变（136–160），否则 FAILED 要求重跑 MEDIA。
  - 覆盖率：每素材 ≥80%、整体 ≥90%、无 0 帧素材、联系表生成成功（297–311）。
  - 抽帧写入 `work/frames.tmp.<pid>`，成功后才删除旧 `work/frames` 并替换；`contact_sheet` 同样 tmp+replace（163–168、312–322）。
- **实现核对**：
  - `_sample_timestamps`（29–36）：`count = max(min_n, min(max_n, floor(duration/interval)+1))`，在 `duration/(count+1)` 等距采样（不抽首尾 0 与末尾）。
  - model 模式：`interval=min(interval,0.5)`、`max_n=max(max_n,24)`（101–106）→ 长素材实际间隔 `duration/25`。**与 WORKFLOW“加密到 0.5 秒”不符**（TD-13/TD-29）。
  - HDR 帧先 `zscale+tonemap` 转 SDR 再缩放成 JPEG（185–201），避免灰片误导模型。
  - 联系表用 `xstack` 拼贴，轮询各素材选取最多 48 格（250–267）。
- **缺陷/薄弱点**：
  - **性能**：每个时间点启动一次 ffmpeg（191–237）。实测 262 帧 55s、132 帧 30s；可改为一次 ffmpeg 多帧或 `fps`/`select` 批量输出。
  - **标签中文丢失**：`_drawtext_escape`（39–41）把非 `[A-Za-z0-9_ .-]` 字符替换为 `_`，`网` 等中文名在联系表上变成下划线（如 `01________.mp4 3.0s`），模型只能靠数字前缀+时间映射。
  - **drawtext/字体未预检**：若 ffmpeg 缺 `drawtext` 或找不到字体，联系表失败 → 整个 FRAMES FAILED（无“无标签联系表”降级）。
  - **临时残留**：进程被中断时留下 `frames.tmp.<pid>/` 与 `contact_sheet.tmp.<pid>.jpg`（样本 `2026-12-30_test` 中已出现 `29196`），新运行只清理自己 PID 的目录。
  - **并发竞争**：两个 FRAMES 同时运行时共享 `work/contact_sheet.jpg` 与 `work/frames` 的删除/替换窗口。
- **重跑影响**：失效 ANALYSIS..DELIVER。

### 3.4 ANALYSIS（`pipeline._check_manual_stage`，76–108）

- **入口**：`pipeline.run_stage(..., "ANALYSIS")` → `_check_manual_stage`。
- **模式**：
  - `rule`：要求 `copy.txt` 存在且可解析（不要求带精确区间，虽然 WORKFLOW 说“仅适用于带精确时间的项目”）；直接 PASSED，不检查 `visual_analysis.json`。
  - `model`：要求 `copy.txt` 有固定文案、`work/visual_analysis.json` 存在且通过 `validate_visual_analysis`。
- **代码门禁**：`validate_visual_analysis`（1140–1170）只要求：JSON 对象；`clips/items/videos/analysis` 之一为非空数组；每项有 `source/filename/file` 与 `description/content/action`；若传 project，则覆盖 `list_input_videos(project)` 的全部文件名且无未知源。
- **缺陷/薄弱点**：
  - **TD-07**：未校验 AGENTS 要求的“逐句写明文案对齐的素材、动作与秒数依据”；一条 `description="shot"` 即可通过（`test_units.py:384–388` 正是这么测的）。
  - **allow_failed_media 不一致**：这里用 `list_input_videos`（1161），而 PLAN/生成用 `usable_input_videos`；有已确认坏素材的项目会在 ANALYSIS 被要求分析坏文件，无法通过（除非模型编造条目，而 `validate_visual_analysis` 又不检查该文件可解析）。
  - 没有把 `visual_analysis.json` 与 `copy.txt` 绑定指纹；改文案后旧分析仍算“有效”。
  - `rule` 模式要求 `copy.txt` 存在但可只含纯文案（无精确区间）——此时 generate_plan 会按 plain 规则从头切，字幕与动作对不上（WORKFLOW 已提示该局限，但代码不拦）。
- **重跑影响**：失效 PLAN..DELIVER。

### 3.5 PLAN（`pipeline._check_manual_stage`，110–208 + `scripts/generate_plan.py`）

- **入口**：`pipeline.run_stage(..., "PLAN")`。
- **model 模式流程**：
  1. 无 `output/edit_plan.json` 时：若存在 `work/edit_plan.draft.json` → BLOCKED（草稿永不自动采用）；否则要求 `copy.txt` 存在 → BLOCKED 并提示写计划。
  2. 读取 `output/edit_plan.json`，`validate_edit_plan`（结构）→ `validate_model_plan`（护栏）。
  3. 校验 `_input_fingerprint`：若已盖章且与当前 `copy/project/素材` 不一致 → BLOCKED（stale）。
  4. 全部通过后 `freeze_model_plan`：把中间 clip 写成 `copy.txt` 的 `源 | start-end[@speed] | 文案` 行，把首尾设置/每 clip 的 `fit/transition/fade/color_grade`/`output`/`color_grade` 写入 `project.json` 的 `frozen_*` 字段，`plan_mode` 切为 `rule`，原稿存 `copy.original.txt`（331–401）。
  5. 重新盖 `_input_fingerprint` 并写回 `output/edit_plan.json`。
- **rule 模式流程**：
  - 已有计划：校验 `validate_edit_plan`，再以 `validate_model_plan` 校验文案与护栏（`generated=False`）。旧计划无盖章时用 `build_plan` 重建并比对 `clip_key`（source/start/end/speed/subtitle_text）。
  - 无计划：自动调用 `generate_plan.generate_plan`（仅在 `output/edit_plan.json` 不存在时进入）；生成后**不再跑 `validate_model_plan`**（148：`if not errors and not generated:`）。
- **`build_plan` 规则（`generate_plan.py:93–322`）**：
  - 素材按数字前缀排序；首个=开头（`opening_start`、`opening_sec`、`opening_speed`），最后=结尾（`closing_*`）；中间素材为过程。
  - `copy.txt` 两种写法：**tagged**（每行绑定素材；可带精确区间/倍速；同一素材可多行；必须按文件名非降序）或 **plain**（纯文案行，按各中间素材的 `duration // segment_sec` 容量比例分配，每行一段 `segment_sec`，从 0 开始顺序切）；两种写法不能混用。
  - 无 `copy.txt`（或全空）：按 `target - opening - closing` 均分给中间素材（`alloc` 不可超过源时长 +0.05）。
  - 冻结计划附带的 `frozen_clips/frozen_output/frozen_color_grade` 在 clip 数/素材序列完全一致时按位置回填。
  - 字幕：`subtitles.enabled = 是否有文案`；`burn_in = enabled and subtitle_enabled`；画布优先 `export_canvas(cfg, settings)`（显式 `export_mode`）。
- **缺陷/薄弱点**：
  - **TD-07**：`validate_model_plan` 不校验 `end ≤ 源时长`；不校验首尾 clip 时长是否符合规则（只受统一 0.8–3.5s）；`validate_edit_plan` 同样不查源时长。
  - **TD-15**：自动生成成功后跳过 `validate_model_plan`：
    - tagged 模式只生成被 tag 的素材，**不保证每条中间素材出现**；文档声称“每条中间素材至少出现一次不许漏剪”。
    - plain 模式总时长 = `opening_sec + len(plain)*segment_sec + closing_sec`，**不使用 `target_duration_sec`**；超出目标 ±tol 也要到 QC 才失败。
    - tagged 模式可产生 >3.5s 的单段（`validate_edit_plan` 不限时长）。
  - **TD-09**：`build_plan` 第 120 行 `audio_mode = settings.get("audio_mode") or "muted"`，CLI 建项目不传 `--audio` 时 `audio_mode=None` → 计划写 `muted=true`，按 `detect_audio_mode` 优先级（project > edit_plan > TASK）会盖过 TASK.md 的“保留原声”（探针实测）。
  - tagged 模式允许 tag 到首/尾素材：会在开头/结尾之外再插一段首/尾素材（未禁止）；与“首尾成品不带字幕”的模型护栏不一致。
  - `freeze_model_plan` 单素材（仅 1 个源）时结尾区间由 `duration - closing_sec*speed` 反推，与模型原始 `closing_start` 可能不同（桌面端强制 ≥3 素材，CLI 可触发；低概率）。
  - `work/edit_plan.draft.json` 拒绝逻辑只在 `PLAN` 无正式计划时生效；存在正式计划时草稿被忽略（合理）。
- **重跑影响**：失效 SUBTITLES..DELIVER。

### 3.6 SUBTITLES（`scripts/stage_subtitles.py`）

- **入口**：`run_subtitles`（42）。
- **产物**：`work/subtitle_evidence.json`（计划存在时由代码重建为 USER 证据并备份旧文件，保留 5 份）、`work/subtitle_review.json`、`output/subtitles.srt`（或 `plan.subtitles.srt_path`）。
- **代码门禁**（157–337）：
  - 计划 `subtitles.enabled=false`：写空证据/空 SRT，PASSED。
  - 计划绑定字幕：要求 `copy.txt` 存在且 `plan` 的 `subtitle_text` 序列与 `copy.txt` 逐字同序，否则 FAILED（提示重跑 PLAN）；通过则生成 `confidence=1.0`、`evidence.type=USER`。
  - 无计划绑定：若 `copy.txt` 非空且计划不绑定字幕 → FAILED（要求重跑 PLAN）；否则清空重建证据（防旧证据复活）。
  - 逐条校验：空文本、时间缺失/非法、`end<=start`、与上一条重叠（0.001 容差）、`needs_user_confirmation=true`、缺证据、未知证据类型、纯 INFERENCE、置信度非法/`<0.60` → blocking；`<0.85` 中置信度、多行、单行超 16 字、缺 confidence、缺 evidence.source → warning。
  - 通过后写 SRT 并 `parse_srt` 往返校验条数；失败时删除已有 SRT（“绝不留旧 SRT 给 RENDER 烧”）。
- **实现核对**：SRT 时间来自 `plan_bound_subtitles`（`fvs_common.py:1223–1245`）：按 clip 时间线、相邻同文案且间隔 <0.15s 合并，结束时间截断到下一条字幕开始（避免 xfade 重叠）。
- **缺陷/薄弱点**：
  - **TD-11**：`subtitle_review.json.srt_sha256` 不被后续阶段使用；手动改 SRT 可绕过证据门禁。
  - **无 ASR/视觉证据生成**：非固定文案流程没有工具；`subtitle_evidence.json` 只能由人工/Agent 直接写。`audio_analysis.json` 无人读写（只在 WORKFLOW 里被提及）。
  - 长度超限只是 warning，不阻断（长字幕可能溢出画面；`WrapStyle: 2` 不自动换行，见 `fvs_common.srt_items_to_ass:656–668`）。
  - 自定义 `srt_path` 与 DELIVER 固定清单冲突（TD-25）。
  - `SRT` 写入非原子（`write_text`），虽随后 QC 有校验，但异常中断可能留下半文件。
- **重跑影响**：失效 RENDER..DELIVER。

### 3.7 RENDER（`scripts/stage_render.py`）

- **入口**：`run_render`（494）。
- **产物**：`work/rendered_candidate.mp4`（临时文件 `rendered_candidate.tmp.<pid>.mp4` 成功后原子替换）、`work/render_meta.json`。
- **执行步骤**：
  1. 校验 ffmpeg/ffprobe、`edit_plan`（结构）、`project.json`（设置）、导出模式/画布、调色预设、字幕设置、`burn_subtitles` 判定；`burn_subtitles` 为真但缺 SRT → FAILED（512–582）。
  2. 解析编码器：`_resolve_encoder` 读 `environment.json`；缺失/换主机/ffmpeg 路径失效时**自动重跑 ENV**（99–121）。
  3. 逐 clip：
     - ffprobe 源，选主流（最大非 attached_pic）与主音轨（default 优先、声道多优先）；
     - 若是 HDR 且 `environment.filters.zscale` 为假 → 直接 FAILED；
     - 校验区间不超源时长（+0.5s 容差）失败；超出时截断到源时长；
     - `src` 必须经 `validate_edit_plan` 确认在 `input/original` 内；
     - 调色合并：全局 `color_grade` → 叠加 clip 级 → 若 plan 全局与 clip 级都为中性且 `grade_preset != off`，叠加预设；
     - `transition_after.type=="fade"` 时把本 clip `fade_out` 提到转场时长（无配套 fade_in，是淡出到黑后硬切）；
     - `_render_segment`：`-noautorotate -ss start -t raw_dur -i src` → 旋转/色彩归一 → 适配(cover/blur-pad) → fps → eq/warm/unsharp → fade → `setparams=bt709/tv`；视频中间质量 `crf-6`/`hw_quality-6`；retain 模式音频 `aresample,atempo,loudnorm,apad,atrim,asetpts`（无音轨补 `anullsrc`），AAC 48k 立体声；muted 用 `-an`；探测实际输出时长（384–396）。
  4. 拼接 `_concat_segments`（400–491）：
     - 单段直接复制；
     - 无 xfade：concat demuxer `-c copy`；
     - 有任一 xfade：所有接缝都用 `xfade`（cut 接缝退化为 1 帧 fade，由 `effective_transition_durations` 最小重叠保证），音频 `acrossfade`，整条 filter_complex 重新编码一次。
  5. retain 且 loudnorm 开启：对拼接后音频再做一次整体 `loudnorm`（视频 `-c copy`）（683–712）。
  6. 最终 pass（714–757）：**无论是否烧字幕都整片重编码一次**，应用 `ass` 滤镜（字幕/标题）与 BT.709 标签，带 `maxrate/minrate/bufsize` 与最终 `crf/hw_quality`；muted 用 `-an`，retain `-c:a copy`。
  7. 写 `render_meta.json`（759–798）：计划/字幕/输入/配置/project.json/copy/候选哈希、编码器、画布、muted 来源、导出模式、调色预设、字幕设置、标题、clip 数、预期时长。
- **色彩实现细节与缺陷（TD-01）**：
  - `_is_hdr`（206–209）只看 `color_transfer ∈ {smpte2084, arib-std-b67}`（正确，10-bit/BT.2020 SDR 不误判）。
  - `_color_prefix`（212–237）：旋转（90→transpose=1，270→transpose=2，180→hflip,vflip）；HDR 用 `zscale=pin:tin:min:rin,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p`。
  - `_video_chain`（276–280）先拼 `color_prefix`，再拼 `_build_fit_filter(..., stream)`；而 `_build_fit_filter`（127–133）仍用**源流**的 `color_space` 设置 `scale` 的 `in_color_matrix`（HDR 源为 `bt2020nc`→`bt2020`）。此时输入已被 zscale 转成 BT.709，**scale 又按 BT.2020 解释一次**，导致颜色偏移（探针：橙色 G 82→75.3、红色 G 37→30，约 −5%~−17%）。SDR 源无影响。
  - 旋转同样只作用于源头，之后 `_build_fit_filter` 用原始 stream 宽高无关（不依赖宽高，仅矩阵/范围）。`in_range` 取源 `color_range=="pc"`→pc 否则 tv；HDR 经 zscale 后已是 tv，若源为 pc 还会错一次范围。
  - `blur-pad` 路径的 `split/scale` 两次都对已转 BT.709 的帧套用源矩阵，同样受影响。
- **其他缺陷/薄弱点**：
  - **TD-08**：`_build_encoder_opts` 对 qsv/nvenc/amf 也加 `-minrate`，但 QSV 实际忽略（项目注释 `stage_deliver.py:124–128` 已确认）；RENDER 不验证成片码率，交给 QC 才失败。
  - **TD-02**：`_build_fit_filter` 直接 `scale=W:H:force_original_aspect_ratio=increase`，1080→2160 上采样无提示。
  - **TD-06**：`_resolve_encoder` 调 `run_env` 导致状态倒挂。
  - **无分段缓存**：每次全量重渲染；`RENDER_TIMEOUT_SEC=900` 对所有 ffmpeg 调用（含最终整片 4K 编码）；无进度输出。
  - 最终 pass 在**无字幕且无标题**时仍重编码（设计注释说明为保证统一规格与 minrate 下限，但成本高，V2 可评估按需）。
  - `fade` 转场语义：前一段末尾淡出到黑，后一段直接切入（不是 crossfade）；文档把 `fade` 与 `xfade` 并列为转场可选，未说明差异。
  - 音频：`out_dur` 用理论值（`raw_dur/speed`）裁音频；视频实际时长可能因帧量化差 1~2 帧；QC 容差 0.5s 可覆盖；跨 xfade 接缝 1 帧 fade 也作用于音频（可听感风险低）。
  - 若源音频采样率 44.1k（样本素材即是），链中 `aresample=48000` + `loudnorm` 正常；但 `loudnorm` 单遍动态模式对短片段可能不准，靠整体二遍弥补。
- **重跑影响**：失效 QC..DELIVER。

### 3.8 QC（`scripts/stage_qc.py`）

- **入口**：`run_qc`（612）→ 先写一份 `overall_status=FAILED` 的占位报告，再执行 `_run_qc_inner`（154），任何异常落 `FAILED` 报告并置 state（612–635）——这是全流水线唯一有异常兜底的阶段。
- **产物**：`output/validation_report.json`、`work/qc_frames/*.jpg`（开头 0.5s/中点/结尾 0.5s + 前 12 条字幕中点）。
- **检查项**（按代码顺序）：
  1. `candidate_exists`（167–181）
  2. `ffprobe_parse`（183–196）
  3. `resolution`（对比 plan 画布，若有显式 `export_mode` 则用其画布）（216–239）
  4. `fps`（±0.2）、`video_codec`（h264/yuv420p）、`color_metadata_bt709`（space/primaries/transfer=bt709, range=tv）、`stream_counts`（1 视频、≤1 音频）（240–275）
  5. `bitrate_floor`（`scaled_bitrates` 的 minrate，4K=24M、1080=12M，按 `quality.min_bitrate_mbps/8` 缩放系数）（276–292）
  6. muted：`audio_stream_zero`；retain：`audio_video_sync`（≤0.5s）、`audio_stream_present`（恰好 1）、`loudness_peak`（max_volume ≤ −0.5dB）、`loudness_integrated`（|LUFS−(−16)|≤3）（294–365）
  7. `duration_range`（有目标：target±tol，默认 2s；可被 project.json `duration_min/max_sec` 覆盖；无目标回退 config 25–30s）与 `target_duration`（382–390）
  8. `full_decode`、`black_detect`（required）、`freeze_detect`（optional，仅提示）（392–435）
  9. `subtitle_timestamps`（结束 ≤ 时长+0.15；无 SRT 且字幕启用则 FAILED）、`subtitle_entry_count`（启用时 >0 且等于 `plan_bound_subtitles` 条数）（437–490）
  10. `visual_subtitle_readability`（要求 `work/visual_qc_review.json`：status=PASSED、`candidate_sha256` 等于当前候选、reviewer 非空、`checked_at` 合法且不晚于当前时间；否则 NOT_VERIFIED → 未通过）（511–545）
  11. `render_freshness`（`render_meta` 存在且候选/计划/字幕/输入/配置/project.json/copy 哈希全一致）（549–576）
- **缺陷/薄弱点**：
  - **TD-12**：视觉签核是自签；没有“查看记录/截图哈希绑定/人工确认”机制。
  - **TD-11**：不读 `subtitle_review.json`，不校验计划 `_input_fingerprint`。
  - **TD-20**：retain 场景共 4 次全片解码（full_decode、black+freeze、volumedetect、ebur128），且 black/freeze 与 full_decode 可合并；4K 长片耗时明显。
  - **TD-30**：`qc_frames` 只取前 12 条字幕；`loudness_peak` 阈值（−0.5dB）比 loudnorm 目标（−1.5dB）宽松，与文档“QC 检查峰值”表述略不一致但合理。
  - 分辨率的来源：`export_canvas` 异常时追加 FAILED 项但继续用 plan 画布；`export_mode` 非法在 RENDER 已会失败。
  - 若 `plan.subtitles.enabled=false` 且 `output/subtitles.srt` 不存在，`subtitle_timestamps` 记为 OPT `NOT_VERIFIED`，不计失败；但 `required` 在代码里写死 `sub_enabled` 计算（454–463）——逻辑成立。
  - `visual_qc_review.checked_at` 未来时间会被判失败（合理）；无最大时效限制（旧签核只要 candidate 哈希相同仍有效，候选相同意味着确实是同一文件，可接受）。
- **重跑影响**：失效 DELIVER。

### 3.9 DELIVER（`scripts/stage_deliver.py`）

- **入口**：`run_deliver`（185）。
- **产物**：按 `export_mode` 发布 `output/final_4k.mp4`（候选字节复制）与/或 `output/final.mp4`（候选大于平台画布时用 libx264 降尺度；否则复制）；`preview.jpg`（2×2 拼图）、`report.txt`（中文，含质检明细与交付清单）；失败时若存在旧成片写 `STALE_WARNING.txt`。
- **发布逻辑**（229–253）：
  - `4k`：仅当候选恰为 master 画布（2160×3840）才发布 `final_4k.mp4`，否则 FAILED（不放大）；删除旧 `final.mp4`。
  - `1080`：候选大于平台画布则降尺度，否则复制；删除旧 `final_4k.mp4`。
  - `dual`：候选大于平台画布时双导出（母版+降尺度平台版）；否则只发布 `final.mp4`（旧 1080 计划兼容，不造 4K）。
- **前置校验**（205–217）：
  - `validation_report.overall_status == PASSED`；
  - 候选存在非空；
  - `_stale_reasons` 比对候选/计划/字幕/输入/配置/project.json/copy 哈希；
  - `preview` 先生成、必需输出存在性检查（此处 `subtitles.srt` 固定名，见 TD-25）；
  - 所有新文件先写临时名并校验（4K 复制后哈希比对；平台版探测宽高）再统一 `replace`，最后清 `STALE_WARNING.txt`。
- **缺陷/薄弱点**：
  - **TD-20**：平台版仅校验宽高，无码率/音轨/解码/字幕质量再 QC；`dual` 下游只看 `final_4k` 等同候选。
  - **TD-25**：`_required_outputs`（62–73）固定要求 `output/subtitles.srt`，而自定义 `srt_path` 被允许 → DELIVER 报缺失。
  - **TD-08**：平台降尺度硬依赖 `libx264`（130–135），ENV 不保证其存在。
  - `_downscale_platform` 使用 config 的 `video.crf/preset`，不使用 plan 的 `output.crf`（`test` 项目为了码率把 plan crf 降到 12，但 1080 模式下候选即 1080 未触发降尺度，所以未暴露；若为 4K 候选降 1080，平台版会用 18 + minrate 12M，可能达不到 12M 下限）。
  - `REQUIRED_OUTPUTS` 常量（52–59）未被使用；`_stale_reasons` 的 `dirs` 参数未使用；`hashlib` import 未使用。
  - 旧 `cover.jpg` 不在必需清单，也不在清理范围；`STALE_WARNING.txt` 在成功时清除，但若失败发生在旧成片不存在时不会写（合理）。
- **重跑影响**：无下游；重复运行会重新生成/覆盖交付物。

---

## 4. 横切问题

### 4.1 运行锁与并发（TD-05，【事实】）

- 没有锁文件/单实例检查；`state.json` 的读-改-写没有互斥；`update_state` 在多进程下会相互覆盖（lost update）。
- 实测 `projects/2026-12-30_test/logs/stage_log.jsonl` 第 20–26 行：
  - 07:30:20.033 MEDIA RUNNING → 07:30:20.978 FRAMES RUNNING → 07:30:51.066 MEDIA RUNNING（第二次）→ 07:30:51.976 MEDIA PASSED → 07:30:51.979 FRAMES RUNNING → 07:31:22 FRAMES PASSED。
  - 第一次 FRAMES 从未记录 PASSED；`work/frames.tmp.29196/` 与 `work/contact_sheet.tmp.29196.jpg` 残留，与“进程在生成联系表后、替换前被中断/覆盖”一致。
- 桌面端 `make_server` 是 `ThreadingHTTPServer`，多个 HTTP 请求（如并发保存/生成）可能同时执行；`save_project` 写 `project.json`/改 `input/original` 无项目级锁。

### 4.2 异常与恢复（TD-06，【事实】）

- `pipeline.run_stage`（229–253）没有 try/except；`run_env/run_media/run_frames/run_subtitles/run_render/run_deliver` 内部都先把状态置 `RUNNING`，但只有 QC 在外层包了异常落盘（`stage_qc.run_qc` 612–635）。
- 因此任何未预期异常（磁盘满、权限、编码器崩溃、JSON 结构异常抛 KeyError 等）或进程被杀，都会让阶段**永久停在 `RUNNING`**；下游被 `_prerequisite_error` 拒绝；只能人工重跑该阶段（重跑会先写 RUNNING 再 PASSED/FAILED）。
- 没有“超时回收”（如 RUNNING 超过 N 分钟自动转 FAILED）、没有阶段级自动重试、没有断点续跑（`pipeline run --from X` 是手工指定起点，且会重跑 X 以后的所有阶段）。
- `RENDER` 内 `_resolve_encoder` 触发 `run_env` 会把 MEDIA..DELIVER（含正在运行的 RENDER）置 `PENDING`；RENDER 结束时写回 `RENDER=PASSED`，导致“上游 PENDING、RENDER/QC/DELIVER 可能 PASSED”的状态倒挂；后续任何 `--from MEDIA` 会全量重跑。
- AGENTS 的“失败最多自动尝试 3 轮”没有实现。

### 4.3 增量执行与失效粒度（TD-06/TD-31，【事实】）

- `update_state` 一律把下游全部置 `PENDING`，不区分“本次变化是否影响下游输入”。
- 典型浪费（实测）：
  - 只改编码器配置重跑 ENV → 强制重新 MEDIA/FRAMES（30s 抽帧）与后续。
  - 仅改字幕 → 重新 RENDER（15 段 + 最终整片编码）。
  - 仅改 `grade_preset` → 重新 RENDER 全部。
- 反例：桌面端仅改设置时又不失效任何阶段与旧交付（TD-04）——**过粗与过松同时存在**：阶段重跑时过度失效，而设置修改时完全不失效。

### 4.4 配置与新鲜度（TD-21，【事实】）

- `--config` 只存在于 CLI 参数；项目没有“项目级配置文件/覆盖”概念（`test` 项目手动保存 `work/config_libx264.json` 再传 `--config`，该路径未记录进 `project.json`，只体现在 `render_meta.config_sha256`）。
- `config_sha256` 绑定整个 config dict：改任何无关字段（如字幕样式）都会让旧项目的 `render_freshness`/DELIVER 新鲜度失效，必须重渲。
- `config/default.json` 无 schema/版本；`quality.duration_min_sec/max_sec` 与 `project.json target_duration_sec` 是两套时长来源（QC 中有 target 时用 target±tol，否则回退 config 25–30s）；`quality.min_bitrate_mbps` 被当“全局最低码率系数”复用（`scaled_bitrates` 607：<8 时缩放 minrate），语义不直观。

### 4.5 日志与可观测性（【事实】）

- `logs/stage_log.jsonl` 记录状态事件；`logs/stage_<name>.log` 追加完整命令行与 stdout/stderr（`run_cmd` 151–188），无轮转/大小上限。
- 无阶段耗时统计、无进度百分比、无结构化错误码；`pipeline status` 只打印状态与 note。
- `run_cmd` 超时返回 124 并记录；但在 4K 长片上 900s 的 RENDER 超时可能偏紧（TD-30）。

---

## 5. 阶段耗时与瓶颈（实测 + 推导）

### 5.1 样本实测

| 项目 | 阶段 | 耗时 | 来源 |
|---|---|---|---|
| `beibei`（28s，1080，muted，15 段，92 帧） | ENV | 1.4s | `logs/stage_log.jsonl:1–2` |
| | MEDIA | 0.8s | 同上 3–4 |
| | FRAMES | 20.8s（92 帧） | 同上 5–6 |
| | RENDER | 26.1s / 25.3s / 26.0s（共 3 次） | 同上 11–12, 17–18, 21–22 |
| | QC | 4.2s / 4.2s / 4.1s（共 3 次） | 同上 13–14, 19–20, 23–24 |
| | DELIVER | 0.7s | 同上 25–26 |
| | 墙钟总计 | 约 47 分钟；纯阶段计算 ≈112s | 02:29:32→03:16:29 UTC |
| `test`（45s，1080，retain，15 段） | ENV | 5.6s（含 4 个编码器试编码）+ 5.0s | `stage_log.jsonl:1–2,15–18` |
| | MEDIA | 0.9s | 同上 3–4, 23–24 |
| | FRAMES | 55.6s（262 帧，model 密度）/ 30.2s（132 帧，rule） | 同上 5–6, 22, 25–26 |
| | RENDER | 37.7s（QSV，随后 QC 码率失败）/ 66.9s（libx264） | 同上 11–12, 31–32 |
| | QC | 6.5s（失败）/ 13.4s / 13.3s | 同上 13–14, 33–34, 35–36 |
| | DELIVER | 2.3s | 同上 37–38 |
| | 模型间隔 | ANALYSIS 11m22s；其它人工间隔若干 | 同上 6→7 等 |
| | 墙钟总计 | 约 19 分钟；纯阶段计算 ≈ 3.9 分钟 | 07:14:46→07:33:55 UTC |

### 5.2 瓶颈排序（【事实 + 推断】）

1. **Agent/人工轮次与整链失效**：占墙钟 75%~95%（47min 中 ~45min；19min 中 ~15min）。V2 的最大收益点是“一键执行 + 增量重跑 + 自动重试”，而不是 FFmpeg 参数微调。
2. **假 4K 造成的 4 倍像素渲染**：一旦用户选 `dual`（桌面默认），1080 素材也会按 2160×3840 渲染 + 平台降尺度，RENDER/DELIVER 时间与磁盘成倍增加。
3. **RENDER 全量重编码 + 无缓存**：每个 clip 一次编码、衔接一次编码（xfade 时）、最终整片一次编码、平台版再一次编码；改字幕/调色/设置全量重来。
4. **FRAMES 逐帧进程**：单帧一次 ffmpeg；model 模式要求更多帧，且长素材实际 1–2.4s 间隔（不是 0.5s）。
5. **QC 4 遍全解码**（retain）：可合并 `blackdetect/freezedetect/full_decode/volumedetect/ebur128` 到少数几遍。
6. **上传/建项目双拷贝**：桌面端网络上传一次写盘 + 建项目再 `copy2` 一次；大素材、无进度。
7. **重复 ffprobe**：MEDIA 一次 + RENDER 每 clip 一次。

### 5.3 各阶段“重跑代价”分级（用于 V2 增量设计）

| 阶段 | 重跑代价 | 主要输入依赖 | 可安全跳过的条件（V2 建议） |
|---|---|---|---|
| ENV | 低（~5s，含试编码） | config、主机、ffmpeg 路径 | 同一主机/同一 ffmpeg/同一编码配置 |
| MEDIA | 低（~1s） | `input/original`（名/大小/mtime） | 素材清单未变且 inventory 为当前 schema |
| FRAMES | 中（20–60s） | 素材 + `plan_mode`（影响密度）+ frames 配置 | 素材/密度/配置未变 |
| ANALYSIS | 人工/模型（分钟级） | 抽帧、copy.txt、素材 | copy/素材未变且 `visual_analysis._input_fingerprint` 匹配（需新增） |
| PLAN | 低（生成）或人工（model） | copy/project/素材/inventory | 已有计划印章与输入匹配 |
| SUBTITLES | 极低（<1s） | plan、copy | plan/subtitle_enabled 未变 |
| RENDER | **高**（26–67s 1080；4K 更长） | plan/copy/project/config/encoders/字幕/素材 | 按 clip 输入哈希复用 segment；仅字幕/调色变化时只重跑最终 pass |
| QC | 中（4–14s 1080；4K 更长） | 候选 + 全部指纹 + 签核 | 候选哈希/指纹/设配置未变且签核匹配 |
| DELIVER | 低–中（复制；降尺度时重编码） | 候选 + QC 报告 + 导出模式 | 候选/QC/模式未变且输出文件哈希匹配 |

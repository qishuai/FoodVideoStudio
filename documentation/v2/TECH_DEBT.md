# 技术债务与问题清单（TECH_DEBT）

- 审计基线：commit `ca19b27`（2026-12-30）
- 编号：`TD-01` ~ `TD-31`（按严重度分组，编号按主题固定，后续 V2 排期请引用编号）
- 证据等级：【事实】= 读代码/跑测试/查日志产物/本地探针直接验证；【推断】= 合理推导；【无法验证】= 需真实素材/硬件/用户决策
- 关联文档：[PROJECT_AUDIT.md](./PROJECT_AUDIT.md)、[MODULE_MAP.md](./MODULE_MAP.md)、[PIPELINE_REVIEW.md](./PIPELINE_REVIEW.md)、[V2_IMPLEMENTATION_PLAN.md](./V2_IMPLEMENTATION_PLAN.md)

---

## 0. 总览表

### P0（V2 动工前必须解决）

| ID | 类别 | 问题 | 证据 | 关联 V2 任务 |
|---|---|---|---|---|
| TD-01 | 逻辑缺陷/色彩 | HDR 二次色彩矩阵转换导致偏色变暗 | 探针实测 | V2-102 |
| TD-02 | 逻辑缺陷/成本 | 1080 素材在 dual 下被上采样为假 4K | 代码+样本素材 | V2-101 |
| TD-03 | 数据一致性 | 旧项目与现行门禁不兼容，陈旧交付无标记 | 样本产物 | V2-103 |
| TD-04 | 状态一致性 | 仅改设置不失效 state 与旧成片 | 代码+样本 | V2-104 |
| TD-05 | 并发/安全 | 无运行锁、并发执行竞争、临时目录残留 | 日志+残留文件 | V2-002 |
| TD-06 | 可靠性 | 异常/崩溃不可自愈、状态倒挂、粗粒度失效、无重试/续跑 | 代码+日志 | V2-003、V2-402 |
| TD-07 | 校验缺口 | 计划不校验源时长、ANALYSIS 证据过弱、allow_failed_media 不一致 | 探针+代码 | V2-301 |
| TD-08 | 编码/质量 | 编码器策略与 QC 码率下限冲突（QSV 忽略 minrate、libx264 依赖） | QC 日志+代码 | V2-201 |
| TD-09 | 逻辑缺陷/音频 | `audio_mode=null` 时计划默认静音覆盖 TASK.md | 探针实测 | V2-303 |
| TD-10 | 性能/体验 | 上传与建项目双重复制、单请求阻塞、上传区无清理 | 代码 | V2-503 |

### P1（高优先级）

| ID | 类别 | 问题 | 证据 | 关联 V2 任务 |
|---|---|---|---|---|
| TD-11 | 门禁完整性 | 哈希链断点：PLAN 指纹仅 PLAN 校验；SUBTITLES→RENDER 无绑定 | 代码 | V2-304 |
| TD-12 | 治理/门禁 | 视觉签核与 `workflow_state --force` 可自签 | 代码 | V2-305 |
| TD-13 | 性能/可用性 | 逐帧 ffmpeg 抽帧；model 密度声明不符；中文标签丢失；drawtext 未预检 | 日志+代码 | V2-204 |
| TD-14 | 架构/重复 | 桌面端与流水线两套实现、常量/默认值多处维护 | 代码 | V2-501、V2-403、V2-701 |
| TD-15 | 逻辑缺陷 | rule 自动生成跳过护栏：tagged 可漏剪、plain 忽略目标时长 | 代码 | V2-302 |
| TD-16 | 功能缺失 | 无 WorkBuddy 任务管理/自动执行/进度（纯提示词） | 代码 | V2-401、V2-502 |
| TD-17 | 功能缺口 | 无 ASR/人声检测；无 BGM/混音（产品目标未落地） | 全仓库检索 | V2-306、V2-601、V2-602 |
| TD-18 | 状态展示 | 桌面端“已交付”只看 `final*.mp4` 是否存在 | 代码+样本 | V2-104、V2-504 |
| TD-19 | 渲染/合规 | 字体依赖系统 `Microsoft YaHei`；无打包/回退；`WrapStyle: 2` 不换行 | 代码+config | V2-203 |
| TD-20 | 质量/性能 | QC 多遍全解码；平台版交付无独立 QC | 代码+日志 | V2-207 |
| TD-21 | 配置架构 | 无 config schema/版本/项目级覆盖；`config_sha256` 过宽；时长/码率两套口径 | 代码 | V2-001、V2-402 |
| TD-22 | 安全/供应链 | 引导器自动下载并执行无校验和的二进制 | 代码 | V2-705 |
| TD-23 | 逻辑缺陷 | 桌面端纯规范化改名后不重算计划指纹；设置变更指令不反映 | 代码 | V2-103、V2-304 |
| TD-24 | 数据卫生 | 存量项目串素材（MD5 相同）、双编号/全角下划线、文案张冠李戴 | 文件与实际比对 | V2-105 |

### P2（中低优先级 / 清理）

| ID | 类别 | 问题 | 证据 | 关联 V2 任务 |
|---|---|---|---|---|
| TD-25 | 一致性 | 自定义 `srt_path` 与 DELIVER 固定 `subtitles.srt` 清单冲突 | 代码 | V2-304、V2-701 |
| TD-26 | 代码质量 | 死代码/未用参数/多余薄包装 | 代码 | V2-701 |
| TD-27 | 边角逻辑 | 单素材冻结回放边界；tagged 可 tag 首尾素材 | 代码 | V2-302 |
| TD-28 | 测试/CI | CI 漏 `test_bootstrap`；smoke 未测 xfade/model/旋转/色准；无 lint/type/覆盖率 | 测试文件+CI | V2-004、V2-703 |
| TD-29 | 文档 | 文档宣称与实现漂移（0.5s 抽帧、逐句证据、3 轮修复、ASR、缺失文件、25–30s、1080 模板） | 文档 vs 代码 | V2-702 |
| TD-30 | 工程细节 | 滤镜路径特殊字符、上传尺寸限制、异常未统一 JSON、cleanup 范围、日志轮转、900s 超时、fade 语义 | 代码 | V2-701、V2-404、V2-704 |
| TD-31 | 性能 | 重复 ffprobe；RENDER 全量重编码无分段缓存；无进度输出 | 代码+日志 | V2-202、V2-401、V2-402 |

---

## 1. P0 详细说明

### TD-01 HDR 二次色彩矩阵转换（成片偏色/变暗）

- **证据等级**：【事实】（代码 + 探针）
- **位置**：`scripts/stage_render.py:124–146`（`_build_fit_filter`）、`206–237`（`_is_hdr`/`_color_prefix`）、`270–306`（`_video_chain`）、`345–346`（`_render_segment` 传参）
- **事实**：
  - `_color_prefix` 对 HDR 源用 `zscale` 做 PQ/HLG → linear → BT.709 yuv420p 转换（235）。
  - `_video_chain` 先拼 `color_prefix`，随后调用 `_build_fit_filter(..., stream)`；后者根据**源流** `color_space` 映射 `in_matrix`（HDR 源为 `bt2020nc` → `bt2020`），生成 `scale=...:in_color_matrix=bt2020:in_range=tv:out_color_matrix=bt709:out_range=tv`（127–133）。
  - 此时帧已是 BT.709，却被按 BT.2020 再解释一次，二次转换造成色彩偏差。`blur-pad` 路径的两次 `scale` 同样中招。
  - 探针（合成 PQ/BT.2020 纯色，使用被测 `_render_segment` 与“仅 tone-map 后按 BT.709 缩放”的参考链对比）：
    - 橙色 `0xE08030`：当前 (142.0, 75.3, 26.0) vs 正确 (148.0, 82.0, 30.0)（G −8%）
    - 绿色 `0x3C9A46`：当前 (36.0, 93.0, 42.0) vs 正确 (36.0, 93.0, 44.0)
    - 红色 `0xC03020`：当前 (125.0, 30.0, 16.0) vs 正确 (132.0, 37.0, 18.0)（G −19%，R −5%）
  - 现有测试 `test_smoke.TestHdrColor` 只检查输出 `color_space/primaries == bt709`，不校验色值，因此未发现该缺陷。
- **影响**：小米 15 Ultra HDR 素材（项目核心目标场景）成片颜色偏暖/发暗、食材色泽失真；SDR 素材不受影响。这是“真实食物颜色”规则的直接违背。
- **修复建议**：
  1. 让 `_build_fit_filter` 在“输入已完成色彩归一”时固定使用 `in_color_matrix=bt709:in_range=tv`（或把色彩归一与缩放合并为单一函数，明确“归一后不再按源矩阵解释”）。
  2. 为 SDR 源保留“按源矩阵/范围 → BT.709”的正确转换；为 HDR 源只做一次 zscale 归一。
  3. 新增 HDR 色卡回归测试（比较处理前后平均 RGB/ΔE 容差），并补 `blur-pad` 路径。
  4. 桌面端 `make_cover`（`桌面端.py:433`）对 HDR 首帧也需 tone-map，否则封面发灰。

### TD-02 假 4K 上采样（无源分辨率/导出策略）

- **证据等级**：【事实】
- **位置**：`scripts/stage_render.py:142–146`（`force_original_aspect_ratio=increase`）；`scripts/stage_qc.py:224–239`（只比成片与期望画布）；`scripts/stage_media.py:50–132`（记录了分辨率但不产出建议）；`桌面端.py:44–53`（默认 `export_mode="dual"`）；`config/default.json:6–38`
- **事实**：
  - 桌面端默认 `export_mode=dual`；`export_canvas` 返回 2160×3840；RENDER 用 `scale=2160:3840:force_original_aspect_ratio=increase` 把 1080×1920 源放大到 4K，再以 45Mbps 上限/24Mbps 下限编码。
  - QC 的 `resolution` 只要求成片等于期望画布，因此“1080 源上采样的 4K”判 PASSED。
  - 样本 `2026-12-29_beibei_pumpkin_beef`（9 段）与 `2026-12-30_test`（12 段）的全部素材经 `media_inventory.json` 确认均为 `coded_width=1080, coded_height=1920, h264, 30fps, ~12–15Mbps, bt709`。
  - `2026-12-29_beibei_pumpkin_beef/project.json` 当前 `export_mode=dual`（12-30 修改），其 `output/` 却只有 1080 的 `final.mp4`，无 `final_4k.mp4`、无 `STALE_WARNING.txt`。
- **影响**：4 倍像素渲染与编码耗时、成片体积约 4 倍、所谓“4K 母版”没有真实 4K 细节，误导上传与归档策略；与用户“真实感”的诉求冲突。
- **修复建议**：
  1. MEDIA 产出 `source_profile`（每段分辨率/是否真 4K/是否 HDR）与 `recommended_export_mode`；桌面端表单读取并默认匹配（1080 源默认 `1080`，真 4K 源默认 `dual`）。
  2. `dual` 模式下若源无真 4K，UI 明确警告或降级为 1080；`4k` 模式若源全部低于母版分辨率，应在 PLAN 阶段失败/阻断（类似 DELIVER 现有“不放大”检查）。
  3. QC 增加 `source_resolution_policy` 检查项，防止“假 4K”静默通过。
  4. 同步修正 README/TASK 中“默认双版 4K”的表述与模板。

### TD-03 旧项目与现行门禁不兼容 + 陈旧交付无标记

- **证据等级**：【事实】
- **位置**：`projects/2026-12-29_beibei_pumpkin_beef/*`；`scripts/stage_qc.py:549–576`；`scripts/pipeline.py:167–190`；`scripts/stage_frames.py:136–160`
- **事实**：
  - `beibei` 的 `work/render_meta.json` 仅有 `rendered_at/edit_plan/candidate/size_bytes/encoder/width/height/fps/muted/burn_subtitles/clip_count`，**没有任何 SHA-256 或输入/配置指纹**（旧版本产物）。当前 `render_freshness` 会比较 `meta.get("candidate_sha256") != candidate_sha` → 必判 stale。
  - `beibei` 的 `output/edit_plan.json`（15 段，手写 `notes`）没有 `subtitle_text`、没有 `_input_fingerprint`；`copy.txt` 是带区间的 tagged 格式。当前 PLAN 在 rule 模式下会因 `stamped is None` 触发 `build_plan` 重建并逐 clip 比对 `clip_key`（含 `subtitle_text`），重建结果带字幕文本 → 不匹配 → BLOCKED。
  - `beibei` 的 `work/media_inventory.json` 记录文件名 `01＿成品展示.mp4`（全角下划线）且 `path` 为旧绝对路径；磁盘文件已为 `01_成品展示.mp4` → FRAMES 的“inventory 源缺失/大小/mtime 不符”检查失败。
  - `beibei` 的 `work/state.json` 仍是旧版 note 文案（`"work/visual_analysis.json present"`、`"All required deliverables published"`），且显示 `DELIVER PASSED`；`project.json` 已改为 `export_mode=dual`，但 `output/` 无 `final_4k.mp4`，也无 `STALE_WARNING.txt`。
- **影响**：用户的存量项目看似“已交付”，但在当前门禁下既不能复现也不能重新交付；界面还显示“已交付”。这是典型的“旧成片冒充新成片/设置与成片不一致”风险。
- **修复建议**：
  1. 引入 `schema_version`（`project.json`、`state.json`、inventory、render_meta、validation_report）。
  2. 新增 `migrate_project.py`：检测旧格式产物，明确标记 `LEGACY_INCOMPATIBLE` 或备份后重建；对既有成片写入 `STALE_WARNING.txt` 或迁移说明（不静默保留“已交付”）。
  3. 桌面端列表读取 state/report 新鲜度而非文件存在性（TD-18）。
  4. 对 `beibei` 给出“重剪/归档”二选一的操作提示。

### TD-04 仅改设置不失效 state 与旧成片

- **证据等级**：【事实】
- **位置**：`桌面端.py:save_project`（1268–1366），关键分支 `if copy_changed or media_changed:`（1309–1341）；`stage_deliver.py:194–203`（仅在 DELIVER 失败时写 STALE）；`桌面端.py:scan_projects`（598–630）
- **事实**：
  - `save_project` 只有在 `copy_changed` 或 `media_changed` 时才写回纯文案、切 `plan_mode=model`、删 `edit_plan.json`、调用 `update_state` 失效流水线状态。
  - 修改 `export_mode`、`grade_preset`、`subtitle_enabled`、`subtitle_size`、`title_text`、`platforms`、`audio_mode`、`target_duration_sec` 时不会触发任何失效：`state.json` 仍显示旧 `PASSED`，`output/final*.mp4` 仍在，且不会生成 `STALE_WARNING.txt`。
  - `beibei` 项目（project.json 变为 `dual`、旧 `final.mp4` 仍在、state 仍 `DELIVER PASSED`、无 STALE）与该缺口一致（虽由旧版本代码造成，但当前代码仍会重现同类问题）。
- **影响**：用户改了导出模式/调色/字幕设置后，看到“已交付”与旧成片，误以为新设置已生效并直接发布。
- **修复建议**：
  1. 在 `save_project` 比较“所有影响成片的设置”（或直接用 `plan_input_fingerprint`/新增 `settings_fingerprint`）：只要变化就调用 `update_state(project, 最早受影响阶段, "PENDING")` 并使 `output/validation_report.json` 失效；若已有旧成片，写入 `STALE_WARNING.txt`。
  2. 桌面端保存返回是否“需重新执行/已失效”，UI 明确提示。
  3. `scan_projects`/`project_detail` 读取 state + report 新鲜度判断“已交付”。

### TD-05 无运行锁、并发竞争与临时残留

- **证据等级**：【事实】
- **位置**：`scripts/pipeline.py:229–253`；`scripts/fvs_common.py:103–148`（`update_state` 读改写无锁）；`scripts/stage_frames.py:165–168`（`frames.tmp.<pid>` 仅清理自身 PID 目录）
- **事实**：
  - 全仓库没有锁文件、单实例检查或原子“获取执行权”机制；`state.json` 的读-改-写在多进程下可相互覆盖。
  - `projects/2026-12-30_test/logs/stage_log.jsonl:20–26` 记录到两次 MEDIA/FRAMES 交错（07:30:20 MEDIA→FRAMES；07:30:51 再次 MEDIA→FRAMES），首次 FRAMES 未记录 PASSED。
  - 该目录残留 `work/frames.tmp.29196/` 与 `work/contact_sheet.tmp.29196.jpg`，说明进程在“抽帧完成→联系表生成→替换”之间被中断/覆盖，且下次运行不会清理其他 PID 的临时目录。
  - `桌面端.py` 使用 `ThreadingHTTPServer`，并发保存/生成请求同样无项目级锁。
- **影响**：帧目录、联系表、候选片、`state.json` 可能被写坏或状态倒退；用户/Agent 重试会放大竞争；残留占磁盘并可能被误当作素材/产物。
- **修复建议**：
  1. 引入项目级锁（文件锁/`msvcrt.locking`/`portalocker` 不可用时用原子创建 `.lock` + PID/时间 + 过期回收），同一项目同一时间只允许一个写操作（runner 与桌面保存共用）。
  2. `update_state` 在锁内完成；状态写回带 revision，防止旧写入覆盖新状态。
  3. FRAMES/RENDER 启动时清理过期 `*.tmp.*`（按 PID 存活/时间判断），异常退出写清理日志。

### TD-06 异常/崩溃不可自愈、状态倒挂、粗粒度失效、无重试/断点续跑

- **证据等级**：【事实】（代码 + 日志）+【推断】（实际崩溃概率）
- **位置**：`scripts/pipeline.py:229–253`；`scripts/stage_render.py:99–121`（`_resolve_encoder` 调 `run_env`）、`170–271`（`run_env` 先 `update_state RUNNING`）；`scripts/fvs_common.py:131–137`
- **事实**：
  - `run_stage` 没有 try/except；除 `stage_qc.run_qc`（612–635）外，任何阶段若抛出未捕获异常或进程被终止，`state` 永久停在 `RUNNING`，下游被 `_prerequisite_error` 拒绝；无超时回收、无自动重试、无断点续跑。
  - `stage_render._resolve_encoder` 在 `environment.json` 缺失/主机名不同/ffmpeg 路径失效时调用 `run_env`；`run_env` 第一步 `update_state(project,"ENV","RUNNING")` 会把 MEDIA..DELIVER（包括正在运行的 RENDER）全部置 `PENDING`，随后 RENDER 结束时再把 RENDER 置 `PASSED` → 出现“MEDIA/FRAMES/ANALYSIS/PLAN/SUBTITLES 为 PENDING，RENDER/QC/DELIVER 为 PASSED”的倒挂状态。
  - `update_state` 的失效粒度为“该阶段之后全部置 PENDING”。实测 `test` 项目因改编码器配置重跑 ENV 3 次 → 第二次 ENV 后 RENDER 被 `SUBTITLES PENDING` 拦截 → 被迫重新 MEDIA/FRAMES（30s 重抽帧），素材完全未变。
  - AGENTS 的“失败最多自动尝试 3 轮”无代码实现。
- **影响**：一键化后任何异常都会把用户卡在“RUNNING”；不可恢复状态需要人工理解 json 文件；大量无意义重跑。
- **修复建议**：
  1. 外层统一异常兜底（stage → FAILED + 错误栈日志）；RUNNING 加租约/超时回收（记录 pid/heartbeat）。
  2. 将 ENV 从 RENDER 内部剥离：RENDER 只要求 `environment.json` 可用（缺失即 FAILED 提示先跑 ENV），或由 runner 在执行 RENDER 前按依赖顺序调度 ENV。
  3. 改为按阶段输入指纹决定是否重跑（见 TD-31/V2-402），不再“一刀切 PENDING”。
  4. runner 实现重试策略（可配置次数/退避）与断点续跑（`--resume`）。

### TD-07 计划校验缺口（源时长、逐句证据、allow_failed_media）

- **证据等级**：【事实】（探针 + 代码）
- **位置**：`scripts/fvs_common.py:909–1000`（`validate_model_plan`）、`1023–1137`（`validate_edit_plan`）、`1140–1170`（`validate_visual_analysis`）
- **事实**：
  - **不校验源时长上界**：`validate_edit_plan` 只检查 `end > start`（1090–1095）；`validate_model_plan` 只检查 `(end-start)/speed ∈ [0.8,3.5]`（964–966）。探针构造 `start=995, end=997`（实际源仅 3 秒级）的模型计划，两个校验函数均返回 `[]`（通过）。该计划到 `stage_render.run_render`（610–627）才因 `end > src_duration + 0.5` FAILED。
  - **ANALYSIS 证据过弱**：`validate_visual_analysis` 只要求每个素材有 `source` 与非空 `description`；AGENTS 要求的“逐句写明文案对齐的素材、动作与秒数依据”没有结构化检查。
  - **allow_failed_media 不一致**：`validate_visual_analysis`（1161）用 `list_input_videos` 要求覆盖全部输入（含已确认损坏的 `allow_failed_media` 文件）；PLAN/generate 用 `usable_input_videos` 排除坏文件。坏文件项目在 ANALYSIS 阶段无法通过。
  - `validate_model_plan` 对 `clips[0]`/`clips[-1]` 已做非 dict 防护；但 `validate_edit_plan` 未校验 `transition_after.duration` 与 clip 时长的关系（过长的 xfade 在渲染时被 `effective_transition_durations` 截断到 45%），语义不一致但不致命。
  - `plan.subtitles.srt_path` 只检查在项目内；与 DELIVER 冲突见 TD-25。
- **影响**：错误计划（越界时间、没有可追溯证据的选镜）能通过 PLAN 并被冻结写入 `copy.txt`；失败被推迟到 RENDER；坏素材项目在 ANALYSIS 死锁。
- **修复建议**：
  1. 在统一校验器（V2-301）中按源实际时长（`usable_input_videos` + MEDIA 时长/ffprobe 回退）校验 `end ≤ duration`；允许 ≤1 帧容差并给出明确错误。
  2. `visual_analysis.json` 增加结构化逐句字段（如 `lines:[{text, source, time_start, time_end, action, evidence}]`）并在 `ANALYSIS` 校验：每条 `copy.txt` 文案都有对齐记录且素材在列表内。
  3. `validate_visual_analysis` 改为与 PLAN 相同素材集（`usable_input_videos`）。
  4. 现有测试补“越界 clip 应在 PLAN 失败”的回归用例。

### TD-08 编码器策略与码率下限冲突

- **证据等级**：【事实】（日志 + 代码 + 项目注释）
- **位置**：`scripts/stage_env.py:145–167`（优先硬件）、`198–223`（试编码/滤镜检查）；`scripts/stage_render.py:149–189`（`_build_encoder_opts` 对各编码器都加 `-minrate`）；`scripts/stage_deliver.py:122–135`（平台版强依赖 `libx264` 并注明 QSV 忽略 minrate）；`projects/2026-12-30_test/work/config_libx264.json`
- **事实**：
  - ENV 在多个可用编码器中默认优先 `h264_qsv`（`prefer_hardware_encoder` 默认 true）。
  - `stage_deliver._downscale_platform` 注释明确写道：“Deliberately uses libx264 here: h264_qsv ignores -minrate on this host, so a hardware-encoder platform export can fall below the 12Mbps bitrate floor on static food shots.”
  - `test` 项目日志：07:14 ENV 选 `h264_qsv` → 07:28 QC FAILED `bitrate_floor`（另 `visual_subtitle_readability`）；随后人工写 `work/config_libx264.json`（`prefer_hardware_encoder=false`、`encoder_priority` 把 libx264 放首位）并重跑 ENV 两次，最终 `render_meta.encoder=libx264`；`output/edit_plan.json` 的 `output.crf` 被改为 12；`report.txt` 显示 `bitrate_floor: 25.39 Mbps`。
  - ENV 不验证候选编码器是否遵守 `minrate`、是否能稳定达到码率下限；也不要求 `libx264` 可用（`dual`/`1080` 的平台过滤/降尺度需要它，缺 libx264 时 ENV 仍可 PASSED，直到 DELIVER 才失败）。
  - 项目级配置覆盖没有持久化：`--config` 仅在命令行传入，需在重跑时手工再传；`project.json` 不记录所选 config 路径（只间接体现在 `render_meta.config_sha256`）。
- **影响**：硬件编码器“看起来更快”（test 首次 38s vs libx264 67s），但成片码率不达标导致 QC 失败与整轮返工；手工改配置易遗漏；一键执行场景会反复失败。
- **修复建议**：
  1. ENV 对候选编码器做“带 minrate/maxrate 的静态场景试编码”，解析输出码率是否 ≥ 下限系数，并按“能过码率门槛”筛选；记录 `encoder_capabilities.minrate_enforced`。
  2. 默认策略：`prefer_hardware_encoder=true` 时如果 HW 不能满足码率/质量硬门槛，自动退回 libx264（并记录原因）。
  3. ENV 强制要求 `libx264` 存在（用于平台版降尺度与兜底）。
  4. 支持项目级 `render_config`（保存在 `project.json` 或 `work/project_config.json`），参与指纹并在桌面端可切换。

### TD-09 音频模式默认值覆盖 TASK.md

- **证据等级**：【事实】（探针 + 代码）
- **位置**：`scripts/generate_plan.py:120`（`audio_mode = settings.get("audio_mode") or "muted"`）、`280–286`；`scripts/fvs_common.py:1257–1300`（`detect_audio_mode`）；`scripts/create_project.py:34–35, 91–104`
- **事实**：
  - `create_project.py --audio` 默认 `None`，写入 `project.json` 的 `"audio_mode": null`（模板注释写“default: decide in TASK.md”）。
  - `build_plan` 用 `or "muted"` 把空值变成 `muted`，并在 plan 中写 `muted: true`。
  - `detect_audio_mode` 优先级：`project.json > edit_plan > TASK.md > config`。当 `project.json.audio_mode` 为 `None` 时走 plan 分支，得到 `muted=True, source="edit_plan.output.muted"`，**完全忽略 TASK.md 的“保留原声”**。
  - 探针实测：`TASK.md="音频要求：保留原声"` + `project.json.audio_mode=None` → `build_plan` 输出 `muted=True`，`detect_audio_mode` 返回 `(True, "edit_plan.output.muted")`。
- **影响**：命令行建项目（未显式 `--audio retain`）时，用户按 TASK 写的“保留原声”会被静默压成静音且删音轨；桌面端始终写显式 `audio_mode`（默认 retain），不受影响。这是“设置未确认即被默认值覆盖”的事实错误。
- **修复建议**：
  1. `build_plan` 不再把缺失的 `audio_mode` 默认成 `muted`；若无法判定，则不写 `muted/audio_mode`（让 `detect_audio_mode` 继续按 TASK/config 判定），或直接调用 `detect_audio_mode(project, cfg)` 解析后写入。
  2. `create_project.py` 未传 `--audio` 时给出明确提示；`validate_project_settings` 明确 `audio_mode` 可空语义。
  3. 回归测试覆盖“project audio_mode=None + TASK 保留原声 → retain”。

### TD-10 上传/建项目双重复制、单请求阻塞、上传区无清理

- **证据等级**：【事实】（代码）+【推断】（大文件耗时）
- **位置**：`桌面端.py:730–758`（`store_upload` 写 `.desktop_uploads/<id>/<name>`）、`551–555`（`generate_project` 再 `copy2` 到项目 `input/original`）、`1389–1400`（`handle_api "generate"` 同步执行）、`776–785`（`discard_uploads` 仅在成功/显式未选中时调用）
- **事实**：
  - 上传阶段先写一份完整副本到 `.desktop_uploads`；点击“生成”时 `generate_project` 用 `shutil.copy2` 再复制一份到项目目录；全部成功后才删除上传副本。9 条几 GB 素材会产生 2 倍写入与 2 倍临时磁盘占用。
  - 复制在 HTTP 请求线程内同步执行，浏览器只显示“生成中”，无复制进度；若中途失败，临时目录清理，但已上传副本保留（设计上便于重试），若用户放弃则永久滞留 `.desktop_uploads`（无启动清理/过期清理）。
  - 上传无单文件/总量上限、无剩余磁盘检查（仅校验 `Content-Length > 0`）。
- **影响**：大素材时建项目等待长、磁盘紧张；重复IO拖慢整体流程；残留占空间。
- **修复建议**：
  1. 生成项目时优先“移动/硬链接/重命名”上传副本而非再复制（同盘 rename 零拷贝；跨盘再复制），或上传直接落项目临时目录后再原子改名。
  2. 生成接口改为异步任务 + 进度事件（可复用 V2 runner 事件通道）；返回任务 id，前端轮询/SSE。
  3. 增加单文件/总量上限、可用磁盘检查、上传会话过期清理（启动时清理超过 N 小时且无引用的目录）。
  4. 错误提示区分“空间不足/权限/文件被占用”。

---

## 2. P1 详细说明

### TD-11 门禁哈希链断点

- **证据等级**：【事实】
- **位置**：`scripts/pipeline.py:167–190`（仅 PLAN 校验 `_input_fingerprint`）；`scripts/stage_render.py:518–524`（只跑 `validate_edit_plan`）；`scripts/stage_qc.py:549–576`；`scripts/stage_subtitles.py:310–324`（写 `subtitle_review.srt_sha256`）；`scripts/stage_deliver.py:305`（只读 review 的计数）
- **事实**：`_input_fingerprint` 与 `subtitle_review.srt_sha256` 在后续阶段无人校验；修改 `copy.txt`/`subtitles.srt`/`project.json` 后跳过 PLAN/SUBTITLES 直接运行 RENDER→QC→DELIVER 可通过（QC 比对的是渲染之后生成的新哈希）。
- **影响**：门禁可被“只跑后半段”绕过；Agent 在排障时很容易无意绕过。
- **修复建议**：
  1. RENDER 启动时校验：`plan._input_fingerprint == plan_input_fingerprint(project)`（若不匹配直接 FAILED/BLOCKED，提示重跑 PLAN）。
  2. RENDER 启动时校验：`plan.subtitles` 启用时 `subtitle_review.status == PASSED` 且 `subtitle_review.srt_sha256 == sha256(srt)`（否则提示重跑 SUBTITLES）。
  3. QC 额外校验上述两项，并把证据写入 `validation_report`。
  4. 回归测试：分别覆盖“改 copy 跳 PLAN”“手改 srt 跳 SUBTITLES”应被拦截。

### TD-12 视觉签核与 `workflow_state --force` 可自签

- **证据等级**：【事实】
- **位置**：`scripts/stage_qc.py:511–545`；`templates/visual_qc_review.template.json`；`scripts/workflow_state.py:20–27`
- **事实**：
  - 视觉质检要求 `work/visual_qc_review.json` 含 `status=PASSED`、与候选一致的 `candidate_sha256`、非空 `reviewer`、合法 `checked_at`；QC 失败时会直接给出包含 `candidate_sha256` 的 JSON 模板。任何脚本/模型都可以直接写入该文件，无从证明“真的查看过 `qc_frames`”。
  - `workflow_state.py status PASSED --force --note ...` 可绕过真实执行直接标阶段通过（虽然后续真实阶段仍会校验产物，但 `status` 展示与“从最后真实通过阶段恢复”的约定会被破坏）。
- **影响**：质检签核流于形式；模型“伪报 PASS”在机制上不可拦截（AGENTS 只能靠提示词约束）。
- **修复建议**：
  1. 签核必须由人完成：桌面端展示 `qc_frames`/字幕条/成片预览，点击“确认”后由服务端写入 review（记录操作者、时间、查看的帧清单/哈希）；模型生成的 review 不作为通过依据（可另设 `agent_review` 仅作建议）。
  2. `workflow_state.py` 限制 `--force`（例如仅允许 FAILED→PENDING，或要求交互确认并写入 `manual_override` 审计字段），`pipeline` 读取时对人工标记降低信任（QC/DELIVER 仍强制真实产物）。
  3. 文档明确“签核 = 人”。

### TD-13 抽帧性能、model 密度不符、中文标签丢失、drawtext 未预检

- **证据等级**：【事实】
- **位置**：`scripts/stage_frames.py:29–36`（采样）、`39–41`（`_drawtext_escape`）、`44–84`（联系表 `drawtext`）、`101–106`（model 密度）、`191–237`（逐帧进程）；`scripts/stage_env.py:211–215`（滤镜白名单）
- **事实**：
  - 每个时间点启动一次 ffmpeg（`run_cmd`），实测 262 帧 55.6s、132 帧 30.2s。
  - model 模式仅 `interval=min(interval,0.5)`、`max_n=max(max_n,24)`；`_sample_timestamps` 的 `count` 上限为 `max_n`，长素材实际间隔为 `duration/(count+1)`：25s→≈1.0s、60s→≈2.4s；WORKFLOW“加密到 0.5 秒”只对 ≤11s 素材成立。
  - 联系表标签来自 `src.name`，`_drawtext_escape` 把非 ASCII 替换为 `_`，中文名不可读（只剩数字前缀与时间）。
  - `drawtext` 未在 ENV/doctor 必需的 4 个滤镜中；若缺失或字体不可用，联系表失败导致整个 FRAMES FAILED，无降级。
- **影响**：前段耗时高；模型对长素材动作定位精度低于文档承诺；联系表可读性差；在精简 FFmpeg 构建上 FRAMES 直接失败。
- **修复建议**：
  1. 批量抽帧：单次 ffmpeg 用 `fps=1/interval,scale=...` 输出帧序列（或 `select` + `-vsync vfr`），或按时间段并行（限制并发数），将 262 次进程降为每素材 1 次。
  2. 明确采样策略：长素材 0.5s 间隔需要 `max_frames` 动态随 `duration/interval` 放开，或改用“关键动作候选+固定间隔”两段式；同步修正 WORKFLOW。
  3. 联系表标签保留可映射信息（如 `#05 03.0s` 用纯 ASCII 编号，另在 manifest/图例文件给出编号→中文名映射），或预渲染一张图例。
  4. ENV 预检 `drawtext` + 可用字体；缺失时联系表退回无标签/纯编号拼图而非整体失败。

### TD-14 桌面端与流水线两套实现、常量多处维护

- **证据等级**：【事实】
- **位置**：见 [MODULE_MAP.md](./MODULE_MAP.md) §5.2（`find_tool`、`probe_media`、试编码/硬件探测、`extract_copy_texts`、排序、默认值、`VIDEO_EXTS`）
- **事实**：两套 `find_tool`、两套 `probe_media`（桌面端不认 `tags.rotate`/attached_pic、不读色彩字段）、两套编码器试编码（320×568 vs 4K 真实规格）、两套 copy 解析/排序；护栏常量在 `validate_model_plan` 与 `build_instruction` 文本中各写一份；默认目标时长 60/28/25–30 多处不一致。
- **影响**：同一素材在桌面端与流水线的结论可能不同（如横屏/HDR/编码器）；修改规则时提示词与校验漂移；bug 需修两次。
- **修复建议**：桌面端只做展示投影，复用 `fvs_core`；编码器/硬件探测统一走 ENV 结果（缓存）；规则常量由单一模块导出并注入指令模板；统一默认值。

### TD-15 rule 自动生成跳过护栏

- **证据等级**：【事实】（代码） +【推断】（用户会遇到的典型表现）
- **位置**：`scripts/pipeline.py:136–162`（关键 `if not errors and not generated:`，148）；`scripts/generate_plan.py:170–190`（tagged）、`191–239`（plain）、`241–249`（无文案均分）
- **事实**：
  - 自动生成（`generated=True`）后只跑 `validate_edit_plan`（结构），不跑 `validate_model_plan`。
  - **tagged**：只为出现过的素材建 clip；未保证“每条中间素材至少出现一次”（文档承诺）。也允许 tag 首/尾素材（模型模式禁止）。
  - **plain**：总时长 = `opening_sec + len(plain)×segment_sec + closing_sec`，不使用 `target_duration_sec`。例如目标 45s、10 句文案、默认 3+2s → 26s；PLAN 仍 PASSED，直到 QC `duration_range`（43–47s）才失败。
  - **tagged**：单段可超过 3.5s（结构校验不限时长）；模型模式的 0.8–3.5s 护栏不适用于 rule。
  - 另：`tagged` 的来源必须是已存在素材且按文件名非降序；但全角/半角下划线已被归一。
- **影响**：用户按模板写纯文案 + rule 模式（或旧项目已切 rule）时，成片时长可能远离目标，渲染完成后才被 QC 打回；tagged 漏行会导致过程素材被整体跳过（违背“不要漏剪真实制作步骤”）。
- **修复建议**：
  1. 自动生成计划同样执行统一护栏；tagged 缺失的中间素材要么报错提示补行，要么自动补无字幕过程段（产品决策，建议报错更符合“不许漏剪”）。
  2. plain 模式按目标时长分配段长（或明确提示当前文案数对应的预计时长，超出 ±tol 在 PLAN 直接 FAILED 并给出所需文案行数范围）。
  3. PLAN 校验统一移入 `fvs_core/plan.py`（V2-301）。

### TD-16 WorkBuddy 无任务管理/自动执行/进度

- **证据等级**：【事实】
- **位置**：`桌面端.py:158–254`（`build_instruction`）、`1369–1431`（`handle_api` 无运行类接口）、`PAGE_HTML`（无运行按钮）；`scripts/pipeline.py`（无任务记录/队列/事件）
- **事实**：桌面端仅生成指令文本供用户复制；没有调用 WorkBuddy 的 API、没有后台执行 pipeline、没有进度/日志推送、没有任务状态/历史/取消/重试、没有多项目队列。
- **影响**：核心用户目标（非技术用户一键完成）未达成；操作依赖用户理解“复制指令到 WorkBuddy”；失败需重新对话；任务不可追踪。
- **修复建议**：引入 `fvs_runner` + 本地任务表（JSON/SQLite）+ 桌面端“一键执行”（rule 模式可全自动；model 模式仍需 Agent 选镜或后续接多模态服务），通过 SSE 推送阶段进度；保留“复制指令”作为兼容入口（V2-401/502）。

### TD-17 无 ASR/人声检测实现；无 BGM/混音

- **证据等级**：【事实】
- **位置**：全仓库检索无 `asr/whisper/语音识别/bgm/music` 代码；`AGENTS.md:38–48`、`SUBTITLE_GUIDE.md:16–48`（ASR 流程仅文档）；`shared/README.md`（占位）；`TASK.md:26`（禁止未授权音乐）
- **事实**：非固定文案的字幕流程没有工具支撑；`work/audio_analysis.json` 仅在 WORKFLOW 文档中出现；无音频混合/BGM 功能。
- **影响**：产品背景中的“自动音乐”“口播字幕”未覆盖；若后续要加，需先决策授权来源（家庭素材不得上传外部服务；音乐需可商用）。
- **修复建议**：列为 V2 条件任务（V2-601/602）；先完成“接口预留 + 证据模型 + 授权清单”，再决定本地模型/服务与默认策略。

### TD-18 “已交付”展示只看文件存在

- **证据等级**：【事实】
- **位置**：`桌面端.py:598–630`（`scan_projects` 中 `delivered = output_dir.is_dir() and any(output_dir.glob("final*.mp4"))`，620）
- **事实**：项目列表“已交付”仅取决于 `output/final*.mp4` 是否存在，不读 `state.json`、`validation_report.json`、`STALE_WARNING.txt` 或新鲜度。`beibei` 显示已交付但实际陈旧。
- **影响**：误导用户发布旧片；改设置后仍显示“已交付”。
- **修复建议**：状态由 `state` + `validation_report` + 指纹新鲜度 + `STALE_WARNING` 综合计算：`已交付(新鲜) / 需重跑(陈旧) / 未完成 / 已过期`。配合 V2-104。

### TD-19 字体依赖系统 Microsoft YaHei；无打包/回退/换行

- **证据等级**：【事实】
- **位置**：`config/default.json:53–66`（`font_name: "Microsoft YaHei"`，`font_size: 76`，`margin_v: 240`）；`scripts/fvs_common.py:611–681`（`srt_items_to_ass`，`WrapStyle: 2`，无自动换行）；`shared/` 无字体
- **事实**：ASS 使用系统字体名；跨机/Windows 无该字体时 libass 会回退（可能方块或尺寸变化）；字幕长度超限仅 warning（`stage_subtitles.py:203–212`）；`WrapStyle: 2` 不换行，长句会溢出或贴边。
- **影响**：不同电脑成片字幕样式不一致；合规上“微软雅黑”不可随意随项目分发；长文案可读性下降。
- **修复建议**：选可分发开源中文字体（如思源黑体/Noto Sans CJK）放入 `shared/fonts/`（需确认许可），ASS 用内置字体名 + `fontsdir`（libass 支持）或安装字体；增加行长阻断阈值与手动换行规则/安全区检查（QC 可选 OCR 或按文本宽度估算）。

### TD-20 QC 多遍全解码；平台版无独立 QC

- **证据等级**：【事实】
- **位置**：`scripts/stage_qc.py:392–435`（full_decode + black/freeze）、`323–365`（volumedetect + ebur128）；`scripts/stage_deliver.py:288–298`（仅探测平台版宽高）
- **事实**：retain 模式 QC 对候选执行 4 次全片解码（full_decode、blackdetect+freezedetect、volumedetect、ebur128）；`final.mp4` 降尺度后只测宽高，不测码率下限/音轨/是否能完整解码。
- **影响**：4K 长片 QC 时间线性放大；平台版可能低于 12Mbps 或音轨异常而直接发布。
- **修复建议**：合并 QC 滤镜（一次解码同时 `blackdetect,freezedetect,volumedetect,ebur128`，配合 `-f null`）；平台版在发布前运行轻量校验（解码头尾、码率估算、音轨数/时长、分辨率），或在 DELIVER 后生成 `platform_validation` 字段。

### TD-21 配置体系薄弱

- **证据等级**：【事实】
- **位置**：`scripts/fvs_common.py:45–51, 534–608`；`config/default.json`；各默认值位置见 MODULE_MAP §5.2；`scripts/pipeline.py` `--config` 仅 CLI
- **事实**：无 schema/版本；无项目级配置；`config_sha256` 覆盖整个 dict（改字幕样式也会使旧项目 QC/DELIVER 新鲜度失效）；默认目标时长多套；`quality.min_bitrate_mbps` 兼作下限系数。
- **影响**：升级配置后旧项目纷纷“不新鲜”；用户无法为单项目覆盖参数（如静音项目换编码器）；文档与代码默认值冲突。
- **修复建议**：config 加 `schema_version`；按模块拆分指纹（`video/export/audio/subtitle/quality` 分区哈希，只有相关分区变化才使对应阶段失效）；项目级 override 文件；统一默认值来源。

### TD-22 引导器供应链风险

- **证据等级**：【事实】
- **位置**：`启动桌面端.bat:95–115`（winget 或下载 python-3.12.8-amd64.exe 后 `/quiet` 执行）；`scripts/bootstrap_env.py:31–34`（`FFMPEG_ZIP_URL` 指向 `latest` 的 BtbN win64-gpl.zip）、`97–118`（winget 安装）、`153–197`（无哈希校验的解压/覆盖写入 `%LOCALAPPDATA%\FoodVideoStudio\ffmpeg\bin`）
- **事实**：自动下载并执行/安装二进制，无 SHA-256 固定版本校验、无用户确认（bat 直接执行）；`latest` URL 不可复现；解压仅筛选 `bin` 下 ffmpeg/ffprobe/dll，未校验包完整性。
- **影响**：供应链/中间人风险（HTTPS 降低但无校验和）、企业环境被静默装软件、版本漂移导致行为差异。
- **修复建议**：固定版本 URL + 官方/自持校验和；安装前明确询问用户并显示下载源/大小；winget 失败原因可见；离线安装包支持；记录已安装版本与校验结果。

### TD-23 桌面端编辑与冻结语义缺口

- **证据等级**：【事实】（代码）+【推断】（影响场景）
- **位置**：`桌面端.py:1216–1265`（`_sync_renamed_references`）、`1296–1303`（纯规范化分支）、`1308–1348`；`scripts/pipeline.py:167–173`
- **事实**：
  - 对已冻结项目做“纯规范化改名”（如 `01_01＿成品展示.mp4` → `01_成品展示.mp4`）时，`_sync_renamed_references` 会同步 `copy.txt` 行首与 `edit_plan.clips[].source`，`save_project` 同步 `frozen_sources`；但 **不重算 `edit_plan._input_fingerprint`**。素材文件名变化会改变 `plan_input_fingerprint`，下次 PLAN 判 stale → BLOCKED，即使项目内容完全一致。
  - 仅改设置时，`plan_mode` 与指令文本不会触发状态失效（与 TD-04 同源）；`save_project` 返回的指令仍按旧 `plan_mode` 生成（如果冻结后设置变更，指令仍写 rule，虽然 plan 仍是有效的）。
  - `save_project` 只在 `copy_changed` 时才删 `edit_plan.json`；若用户改了 `copy.txt` 中带区间的冻结文件本身（绕过桌面端直接编辑），桌面端 `extract_copy_texts` 与 `parse_copy` 的差异可能造成“显示文案未变”而实际区间变了（`extract_copy_texts` 只取文案文本比较）。
- **影响**：规范化旧项目后流水线莫名 BLOCKED；用户改区间被桌面端误判为“未改文案”而不切 model/不删计划。
- **修复建议**：
  1. 改名同步后重算并更新 `_input_fingerprint`（或指纹只用素材名无关的稳定 ID/在改名流程中显式刷新）、`validation_report`/`render_meta` 失效标记。
  2. 桌面端文案比较改为比较完整文件内容（或同时比较区间/倍速），区间变化视为文案变更。
  3. 与 TD-04 合并实现“任何影响产物的变更 → 失效链”。

### TD-24 存量数据卫生问题

- **证据等级**：【事实】
- **位置**：`projects/2026-12-30_hongshaorou/`、`projects/2026-12-29_beibei_pumpkin_beef/`
- **事实**：
  - `hongshaorou` 的 9 个素材与 `beibei` 9 个素材 MD5 完全一致（抽查首个：均为 `FDD4E8D1169A4252C2FC4050F8FC3C12`），文件名 `01_01＿成品展示.mp4`…（双编号+全角下划线），`project.json` 菜名“红烧肉”，`copy.txt` 却是贝贝南瓜虾仁文案；无 `work/state.json` 与日志（流水线未跑）。
  - `beibei` 有文件重命名（全角→半角）与旧版 inventory/render_meta 不匹配（详见 TD-03）。
  - `test` 残留 `work/analysis_fine/`、`work/analysis_fine2/`、`work/analysis_sheets/_t07...`、`frames.tmp.29196/`、`contact_sheet.tmp.29196.jpg`（Agent 调试产物与中断残留）。
- **影响**：误用错误素材直接剪出“红烧肉”标题+南瓜画面；磁盘浪费；旧项目复现失败。
- **修复建议**：V2-105 提供只读体检工具：跨项目 MD5 重复告警、菜名/文案/素材名一致性检查（基于 copy 关键词/用户确认）、双编号/全角字符检查、残留临时目录清理建议；修复 `hongshaorou` 需用户确认（删除/重建/替换素材）。

---

## 3. P2 详细说明

### TD-25 自定义 `srt_path` 与 DELIVER 固定清单冲突

- **证据等级**：【事实】
- **位置**：`scripts/fvs_common.py:719–733`（`resolve_srt_path` 支持 `plan.subtitles.srt_path`）；`scripts/stage_deliver.py:62–73`（`_required_outputs` 固定包含 `"subtitles.srt"`），`266–273`（缺失则 FAILED）
- **事实**：`validate_edit_plan` 允许项目内任意 `srt_path`，`test_units.test_custom_srt_path_respected` 也验证 SUBTITLES 会写到 `output/custom.srt`；但 DELIVER 仍要求 `output/subtitles.srt` 存在，否则“missing required outputs”。
- **影响**：使用自定义 SRT 路径的项目在最后一步交付失败（且无参数能修复）。
- **修复建议**：`_required_outputs` 使用 `resolve_srt_path` 的结果名；或在 DELIVER 同时复制/规范化为 `subtitles.srt`；统一 SRT 命名策略（建议固定 `output/subtitles.srt`，`srt_path` 仅内部阶段使用）。

### TD-26 死代码/未用参数/薄包装

- **证据等级**：【事实】
- **位置**：`scripts/stage_deliver.py:52–59`（`REQUIRED_OUTPUTS` 未用）、`161`（`_stale_reasons` 的 `dirs` 参数未用）、`25`（`hashlib` 未用）；`scripts/generate_plan.py:53`（`COPY_NAMES` 未用）；`stage_env/stage_media/stage_render/stage_qc` 的 `_validated_tool`/`_probe_with_config`/`_extract_rotation` 薄包装；`scripts/README.md` 未提 `migrate`（未来）
- **影响**：阅读噪音；误导维护者以为交付清单由 `REQUIRED_OUTPUTS` 控制。
- **修复建议**：随模块拆分清理；保留真正单源包装（如 `stage_render._extract_rotation` 有测试断言可保留）。

### TD-27 单素材冻结回放边界与 tagged 首尾素材

- **证据等级**：【事实】（代码路径）+【推断】（低概率）
- **位置**：`scripts/generate_plan.py:251–259`（单素材 closing 起点重算）、`170–190`（tagged 不禁止首尾素材）
- **事实**：仅 1 个素材时，`build_plan` 的 closing 起点 = `duration - closing_sec*closing_speed`，而 `freeze_model_plan` 写入的是模型原始 `closing_start`；若模型选的结尾段不在素材末尾，冻结后 rule 复现区间会不同。tagged 文案可对首/尾素材建 clip，与“首尾成品镜头不带字幕”的模型护栏不一致。
- **影响**：单素材项目（CLI 可建，桌面端至少 3 条）复现偏差；用户手写 tagged 对首尾加字幕时行为与文档不一致。
- **修复建议**：单素材冻结额外保存 `closing_use_end=false/true` 或直接保存区间；tagged 模式显式禁止首尾素材带字幕（或与产品确认允许）。

### TD-28 测试与 CI 缺口

- **证据等级**：【事实】
- **位置**：`.github/workflows/ci.yml:36–41`（仅 units/smoke/desktop）；`tests/test_smoke.py:3`（docstring 称覆盖 xfade+acrossfade）；`tests/test_smoke.py`（全篇未构造 xfade/fade_in/blur-pad）；`tests/test_units.py:286–298`（HDR 只断言滤镜字符串与色彩标签，不验色值）；`tests/test_bootstrap.py`（4 个用例未进 CI）
- **事实**：CI 漏 bootstrap；smoke 没测 xfade/acrossfade、blur-pad、旋转源、model 模式端到端、真 4K/HDR 渲染色准；单元测试未覆盖 TD-01/TD-07/TD-09/TD-11/TD-15/TD-25 等回归；无 lint/type/coverage。
- **影响**：上述缺陷都能在“88 测试全绿”的情况下存在。
- **修复建议**：补齐（V2-004/703）：bootstrap 入 CI；smoke 增加 xfade+fade+blur-pad+rotated 素材+model 模式；HDR 色卡断言；每个 TD 修复附回归用例；加 `ruff`/`mypy`（可选）与覆盖率阈值。

### TD-29 文档宣称与实现漂移

- **证据等级**：【事实】
- **位置/差异**：
  - `README.md:38, 90` 引用 `给WorkBuddy的启动指令.txt`（文件已删除，commit `2148152`）。
  - `WORKFLOW.md:85` “model 模式抽帧加密到 0.5 秒” vs `stage_frames.py:29–36, 101–106`（长素材 1–2.4s）。
  - `AGENTS.md:34–36, 47` “ANALYSIS 逐句写明依据” vs `validate_visual_analysis` 仅逐素材描述。
  - `AGENTS.md:48` “失败最多自动修复 3 轮”无实现。
  - `AGENTS.md:38–48` / `SUBTITLE_GUIDE.md` 的 ASR 流程无代码。
  - `TASK.md:10`/`templates/TASK.template.md:9` “目标时长默认约 25–30 秒” vs `桌面端.DEFAULT_SETTINGS` 60 秒、`create_project --duration` 28 秒、`generate_plan` fallback 28 秒。
  - `templates/edit_plan.template.json:5–6` 输出画布 1080×1920 vs `config/default.json:6–9` / 桌面默认 4K 母版 2160×3840。
  - `templates/visual_qc_review.template.json:3` 提示“QC 报告或 state 里 candidate SHA”（state 里没有，QC 失败报告里有）。
  - `README.md:63` “未生成假 4K”与桌面默认 dual + 1080 源上采样行为冲突（见 TD-02）。
  - `scripts/README.md:13` 未提字幕与 RENDER 无哈希绑定、未提自定义 srt_path 限制。
- **影响**：用户/模型按文档操作被拒或得到不一致结果；审计/交接误判实现范围。
- **修复建议**：V2-702 统一以代码常量为准生成文档关键数字；删除失效引用；把“文档宣称能力”与“实现状态”做一次对齐（见本审计第 4.2 节）。

### TD-30 边角工程问题

- **证据等级**：【事实】（代码）+【推断】（发生条件）
- **位置/问题**：
  - `escape_ffmpeg_filter_path`（`fvs_common.py:684–689`）只转义 `:` 与 `'`；若项目根路径含 `,`、`[`、`]`、`;`，ASS 滤镜参数可能被解析破坏（当前根 `D:\qishuai\FoodVideoStudio` 无此字符）。
  - `stage_render` 所有 ffmpeg 超时 `RENDER_TIMEOUT_SEC=900`；4K 长片/慢 CPU 下有超时风险且失败后无断点（`stage_render.py:63`）。
  - `fade` 转场语义 = 前段淡出到黑 + 后段硬切（`stage_render.py:644–645`），非交叉淡化；文档未说明（`_VALID_TRANSITIONS` 含 `fade` 与 `xfade`）。
  - `桌面端` `do_POST` 只捕获 `(ValueError, FileExistsError, OSError)`（1938），其他异常会走 BaseHTTPRequestHandler 默认堆栈（连接关闭/500 非 JSON）；上传无大小限制（见 TD-10）。
  - `cleanup_project.TARGETS`（19–25）不含 `work/analysis_*`、`diag_*`、`render_config.json`、`config_*.json`、`*.tmp.*`；样本 `test` 的 `analysis_fine/analysis_sheets` 只能手工清。
  - `logs/*.log`/`stage_log.jsonl` 无轮转；长运行/多次重跑后体积增长。
  - `srt_items_to_ass` 的 `WrapStyle: 2` 不换行，长字幕只 warning（与 TD-19 关联）。
  - `stage_render` 最终 pass 在无字幕/无标题时也重编码（设计取舍，成本考虑见 TD-31）。
  - `stage_deliver._downscale_platform` 用 config `video.crf/preset` 而非 plan 的 `output.crf/preset`（与候选规格不一致）。
- **修复建议**：路径转义统一用 ffmpeg 推荐规则（或把临时文件放到固定短 ASCII 路径再引用）；超时按分辨率/时长动态；明确 `fade` 语义或移除；HTTP 兜底统一 JSON；扩展 cleanup 与日志轮转；最终 pass 可按“无字幕无标题且无需 minrate”评估直出。

### TD-31 性能：重复探针、RENDER 全量重编码无缓存、无进度

- **证据等级**：【事实】（代码 + 日志）
- **位置**：`stage_render.py:590–668`（逐 clip 重新 ffprobe + 重渲染全部）；`stage_media.py` 与 `stage_render.py` 重复探针；`stage_render.py:714–757`（最终整片重编码）；`stage_qc.py`（4 遍解码）；`run_cmd`（无进度）
- **事实**：RENDER 每次对全部 clip 重新探针/生成/拼接/最终编码；改字幕或调色预设就全量重来；MEDIA 探针结果未被复用；CLI 长时间无输出；`QC` 多遍解码（TD-20）。
- **影响**：如 `test` 45s 1080 渲染 67s（libx264）/38s（QSV 但不达标）；4K 长片可能数分钟到十几分钟；一键执行体验差。
- **修复建议**：V2-202 分段缓存（clip 输入哈希 = 源文件指纹 + 起止 + 速度 + 适配 + 调色 + 画布/编码器参数；命中则复用 `seg_*.mp4`）；复用 `media_inventory`；仅字幕/标题变化时跳过片段与拼接，只重跑最终 pass；提供进度解析（ffmpeg `-progress pipe:1`）与取消。

---

## 4. 逐项“文档 vs 代码”核对表（补充）

| 文档宣称 | 实际实现 | 结论 | 关联 |
|---|---|---|---|
| 桌面端“生成项目 + WorkBuddy 指令”后可跑九阶段 | 只生成指令文本；需用户粘贴给 WorkBuddy；桌面端不执行流水线 | 文档（README）未明确“不会自动执行”，易误解 | TD-16 |
| “自动截封面（首素材 1 秒）” | 桌面端 `make_cover` 执行；HDR 不做 tone-map；CLI `create_project` 不生成封面 | 部分实现 | TD-01 |
| “源码拷贝到别的电脑也能用” | 路径动态定位成立；但字体依赖 Windows 雅黑、配置文件需同步、缓存路径在 `%LOCALAPPDATA%` | 基本成立 | TD-19/TD-22 |
| “model 模式总时长 ±2s 校验” | 对 Agent 手写计划成立；对 rule 自动生成不生效 | 部分成立 | TD-15 |
| “每条中间素材至少出现一次” | plain 模式成立；tagged 模式不保证（且自动生成跳过护栏）；model 模式成立 | 部分成立 | TD-15 |
| “ANALYSIS 逐句写明依据” | 只校验逐素材非空描述 | 未按字面实现 | TD-07 |
| “视觉签核后再发布” | 代码强制要求 review 文件；但可自签 | 形式成立、实质薄弱 | TD-12 |
| “1080/4K/dual 导出” | 已实现；但 1080 源 + dual 会放大成假 4K；自定义 srt 路径会交付失败 | 有缺陷 | TD-02/TD-25 |
| “字幕证据规则” | 固定文案 USER 证据链路完整；ASR/VISUAL 流程无工具 | 部分实现 | TD-17 |
| “调色预设（food/light）” | 已实现并在 RENDER 生效（plan 非中性时不叠加）；默认 off | 已实现 | — |
| “旋转显式 transpose” | 已实现并测试；桌面端 probe 只看 side_data | 已实现（桌面展示有小差异） | TD-14 |
| “ffmpeg 缺 zscale 渲染直接失败” | 已实现（RENDER 检查 environment.filters.zscale） | 已实现 | — |
| “QC 码率下限 4K≥24、1080≥12” | 已实现；但 QSV 可能达不到导致失败；平台版无复检 | 已实现（有 TD-08/TD-20） | TD-08/TD-20 |
| “旧成片不冒充新成片” | 有 STALE_WARNING 机制，但仅 DELIVER 失败时写；设置变更/旧项目不写 | 部分成立 | TD-03/TD-04 |
| “失败最多自动修复 3 轮” | 无实现 | 仅文档 | TD-06 |

---

## 5. 无法验证 / 待决策事项

1. **真实小米 15 Ultra HDR 素材**的实际色彩偏差幅度、10-bit 渐变/高光表现（TD-01 根因已确认；需拿真实素材做修复前后对比验收）。【无法验证】
2. **用户家庭环境**的 Windows 版本/GPU/FFmpeg 安装情况对 bootstrap 流程的覆盖度；是否需要离线包。【无法验证】
3. **BGM/音乐**是否需要、来源与授权；**ASR/口播**是否需要、是否允许外部服务。【待决策】
4. **4K 定义**：1080 源是否允许“上采样母版”以及如何命名/提示。【待决策】
5. **字体授权**：是否可引入开源中文字体替换微软雅黑。【待决策】
6. **桌面端一键执行**的边界：是否允许桌面端直接跑流水线（rule 全自动；model 需 Agent 或后续接入模型）。【待决策】
7. **存量项目**（`beibei`、`test`、`hongshaorou`）的处置方式：迁移重剪/归档/删除重建。【待决策】
8. WorkBuddy 平台侧 API/任务能力与计费（仓库内无集成，无法验证）。【无法验证】

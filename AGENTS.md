# FoodVideoStudio 全局执行规则

## 1. 适用范围与优先级
本文件适用于 `projects/` 下所有菜品项目。单次任务细节以项目内 `TASK.md` 为准；若 TASK 与本文件冲突，以更严格的素材安全、真实性和质量要求为准。

## 2. 素材安全与项目隔离
- 一道菜一个项目目录。严禁读取其他项目的素材作为当前项目输入，除非 TASK 明确列出共享素材。
- `input/original/` 是原始素材区：只读。不得覆盖、重命名、移动或删除原视频。
- 中间文件写入当前项目 `work/`，日志写入当前项目 `logs/`，交付写入当前项目 `output/`。
- 输出文件名不得覆盖原始素材。渲染先写临时文件，QC 通过后再双导出发布：`output/final_4k.mp4`（2160×3840 母版）+ `output/final.mp4`（1080×1920 平台版）。
- 不要将家庭素材上传到未获授权的外部服务。若工具或模型需要上传，先停止并请求明确许可。

## 3. 字幕证据规则（强制）
**字幕可空**：项目 `copy.txt` 可以没有文案行，此时成片不带字幕，模型只按画面选镜，
`edit_plan.json` 里任何 clip 都不得写 `subtitle_text`（写了会被 PLAN 门禁判不合格）。
**有文案时走 copy.txt 固定文案流程**：字幕文案由用户写在项目 `copy.txt`（一行一条），
模型只负责把每句对齐到动作时间点（model 选镜）或按冻结区间复现（rule），不得改字、增删或自创。
代码据此自动生成 USER 证据。ASR 仅在没有 copy.txt 且用户明确要求时才做（见 §4）；
有 copy.txt 时不得绕开它自行 ASR 或创作字幕。
以下证据规则适用于 ASR/VISUAL 等非固定文案来源的字幕。
字幕必须标注依据类型：
- `ASR`：来自音频语音识别；
- `VISUAL`：来自实际画面中可观察到的动作/物体；
- `USER`：用户明确提供或纠正的信息；
- `INFERENCE`：推断信息，只能作为待确认候选，不得直接作为确定事实写入成片。

禁止：
- 仅凭菜名或常见菜谱补写没有证据的步骤、食材、调料、用量、火候和时长。
- 将画面中“出现某食材”直接等同于“已加入锅中”。
- 将听不清的词强行替换成貌似合理的食材名。
- 无口播时假装做过语音识别；没有画面证据时假装看到了。
- 把用户未确认的推断写成确定字幕。

每条字幕在 `work/subtitle_evidence.json` 中记录：字幕文本、时间范围、依据类型、来源片段/时间点、置信度、是否需要确认。低置信度或互相矛盾的字幕不得直接发布；先尝试重新听取/抽帧，仍无法确认则标记 `NEEDS_USER_CONFIRMATION`。若无法与用户确认，删去不确定细节，改成不超出证据范围的中性表达。

## 4. 字幕生成流程
**优先级：copy.txt 固定文案 > ASR/VISUAL 生成。**
- copy.txt 没有文案行（字幕可空）：成片不带字幕，模型只按画面选镜，计划里不得出现
  `subtitle_text`；SUBTITLES 阶段会写空 SRT 并 PASSED。不要因为缺文案就停下问用户。
- 有 copy.txt（默认）：文案以 copy.txt 为准，字幕绑在镜头上、时间由镜头时间轴自动生成
  （plan-bound）；model 选镜时把每句对齐到动作时间点，PLAN 通过后区间冻结回写 copy.txt。
  模型不得改文案；有文案时不得自创。
- 无 copy.txt 且用户明确要求 ASR/视觉生成时，才走下面流程：
1. 先判断是否存在可用人声；音乐、锅声、环境声不能当成口播。
2. 有口播时，先做 ASR 原始转写，保留原文，不直接润色覆盖。
3. 对专有词、食材、调料、数量、时间、火候做二次核验；不确定词回听对应音频片段。
4. 无口播或口播信息不足时，基于抽帧和连续镜头动作生成视觉描述，不推断看不见的操作。
5. 将 ASR、VISUAL、USER 证据合并成字幕草稿，生成证据清单。
6. 检查字幕与画面时间同步、句子长度、错别字、重复和事实一致性。
7. 输出 SRT，并验证时间戳合法、顺序正确、无负时长、无不合理重叠。

## 5. 剪辑与画面要求
- 默认竖屏 9:16、4K 母版 2160×3840 + 平台版 1080×1920（按 `export_mode`）、30fps、H.264 MP4；具体以 TASK 为准。
- 保持真实食物颜色，避免过度饱和、锐化和滤镜。
- 剪掉无意义停顿、等待和重复，但不能改变真实制作顺序。
- 字幕短句、易读、与画面同步，避开主要食物主体。
- 音频模式以项目 `project.json` 的 `audio_mode` 为准（`muted` / `retain`），其次 edit_plan、TASK.md。
- `muted`：最终文件必须没有音频流，仅将音量设为 0 不合格。
- `retain`：保留原声（AAC 48kHz），变速镜头同步 atempo，转场 acrossfade；无音轨的镜头补静音段。
- 选镜双模式，由 project.json 的 plan_mode 决定，默认 model（rule 从头顺序切对不准动作时间线）：
  rule=固定规则生成，模型不参与选镜；model=模型看抽帧选镜，但只能在护栏内选
  （开头=第一个素材、结尾=最后一个素材、中间按编号顺序、每条中间素材至少出现一次不许漏剪、
  每段0.8-3.5秒、speed 0.5-2.0、有文案时 subtitle_text 必须与 copy.txt 逐字一致且顺序相同、
  无文案时任何 clip 不得写 subtitle_text、
  同一素材的片段不得重叠（>0.3 秒视为同一段画面重复使用）、
  总时长在 target_duration_sec ±2 秒内，同一素材可拆多段凑时长），PLAN 阶段代码强制校验，越界直接 FAILED。
  **`project.json` 的 `allow_skip_sources=true` 时放开「每条中间素材至少出现一次」**，
  允许模型整条丢弃拍得不好的中间素材；开头/结尾/编号顺序仍强制。默认 false。
  ANALYSIS 必须在 visual_analysis.json 逐镜头写明看到的动作与秒数依据（有文案时还要逐句写明对齐依据）。
  model 模式 PLAN 通过后代码自动把选定区间回写 copy.txt 并切到 rule 冻结复现（原稿存 copy.original.txt）。
  模式只能由用户在 project.json 改，模型不得自己切换模式（冻结自动切换除外）。
- rule 模式下选镜与文案是固定规则，不是模型创作：素材按文件名编号排序，第一个素材=开头成品、最后一个=结尾成品、中间按编号顺序；
  文案由用户写在项目 `copy.txt`（一行一条，可绑定素材和精确时间），`scripts/generate_plan.py` 按规则生成 edit_plan，
  字幕绑在镜头上自动算时间。rule 模式下模型不得改文案、不得增删镜头、不得临场决定顺序和时长；
  model 模式下模型只能在上述护栏内选镜，同样不得改文案。copy.txt 没有文案行是允许的（字幕可空）。
- 人工确认锁定：桌面端「确认并锁定」会写 `work/shot_plan.locked.json`（含 edit_plan 哈希）。该文件存在时
  模型不得改写 `output/edit_plan.json`，PLAN 发现哈希不一致直接 BLOCKED；此时直接跑 PLAN 冻结即可。
  要改回模型选镜，先删除 `work/shot_plan.locked.json`（或在桌面端重新确认覆盖）。
- 色彩：输出固定 SDR BT.709 limited range 并写色彩标签；HDR/BT.2020 素材（小米 4K HDR）用 zscale+tonemap 转 SDR，
  ffmpeg 缺 zscale 时渲染直接失败报错，禁止输出发灰成片。旋转信息显式 transpose 处理。
- 音量：retain 模式每段 loudnorm 到 -16 LUFS / 真峰值 -1.5dB，QC 检查峰值。
- 调色（移植自 FoodVideo 已验证规范）：自然、真实、有食欲，逐镜头微调曝光/对比/饱和。
  南瓜保持自然金黄色，绿色蔬菜保持自然绿色，牛肉保持真实色泽；显油画面压低高光；
  适当控制橙红色饱和度。禁止过度滤镜、过度锐化、严重偏色、镜头间色彩跳变；
  不做无依据的色温偏移。参数记录在 edit_plan 的 color_grade（全局+逐镜头）。

## 6. 阶段门禁
按 `WORKFLOW.md` 阶段顺序执行。每阶段必须写入实际产物和结果；不能只把状态改为 PASSED。
阶段建议：ENV → MEDIA → FRAMES → ANALYSIS → PLAN → SUBTITLES → RENDER → QC → DELIVER。
任何强制检查失败，禁止交付为最终完成。无法检查的项目必须写 `NOT_VERIFIED`，不得伪报 PASS。
失败时保留日志和中间产物；修复最多自动尝试 3 轮，仍失败则停止并说明原因。
上下文中断后先读取当前项目的 `work/state.json`、`logs/` 和已有产物，再从最后一个真实通过的阶段恢复。上游输入或产物变化时，相关下游阶段必须重新执行。
- ANALYSIS / PLAN 必须通过内容校验（visual_analysis 逐镜头观察、edit_plan 结构校验），文件存在不等于通过。
- RENDER 记录 edit_plan/字幕/输入素材/候选片指纹；QC 与 DELIVER 校验指纹，素材或计划变了必须重跑，禁止旧成片冒充新成片。
- QC 的视觉签核是强制项：查看 `work/qc_frames/` 后写 `work/visual_qc_review.json`
  （status=PASSED、candidate_sha256 与候选片一致、reviewer、checked_at），再重跑 QC。
  时长范围、码率下限（按画布缩放：4K 母版 ≥24Mbps、1080 平台版 ≥12Mbps）、黑屏、字幕时间戳均为强制检查。
- 交付失败时不得留下新的 final.mp4/final_4k.mp4；若已有旧成片，会生成 output/STALE_WARNING.txt，看到它不要发布。上传建议：4K 版传抖音/小红书/B站/YouTube 且用网页端上传，1080 版传快手/存档。

## 7. 交付要求
仅在 QC 通过后按 `export_mode` 发布（`dual` 出双版，`1080` 只出 `final.mp4`，`4k` 只出 `final_4k.mp4`）：
- `output/final.mp4`
- `output/final_4k.mp4`
- `output/subtitles.srt`
- `output/edit_plan.json`
- `output/preview.jpg`
- `output/report.txt`
- `output/validation_report.json`
同时保留 `work/subtitle_evidence.json`、素材清单、分析结果和执行日志。

- 桌面端（`桌面端.py`/`启动桌面端.bat`）只做准备阶段：建项目、编号素材、写 copy.txt/project.json、生成指令；不得绕过流水线门禁。project.json 的 export_mode/grade_preset/subtitle_enabled/subtitle_size/title_text/allow_skip_sources/platforms 为用户设置，模型不得自行更改。

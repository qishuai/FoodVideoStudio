# 标准工作流程（每道菜单独执行）

## 阶段 0：定位项目
- 确认用户指定的项目目录和 TASK.md。
- 检查 `input/original/` 非空。
- 确认当前项目路径，禁止跨项目混用素材。

## 阶段 1：ENV
检查 FFmpeg、FFprobe、Python 和可用编码器。编码器必须做短片实际试编码，不能只看列表。
产物：`work/environment.json`。
门禁：工具版本和实际可用编码器有记录；否则 FAILED。

## 阶段 2：MEDIA
对每个输入文件读取时长、分辨率、帧率、编码、音轨信息、文件大小；记录损坏或无法解析的素材。
产物：`work/media_inventory.json`。
门禁：每个文件均有结果；无法解析的文件明确列出。

## 阶段 3：FRAMES
按镜头/时间间隔抽取代表帧，必要时抽取关键动作前后帧；生成联系表。
- `model` 模式：先跑一次本地初筛（`scripts/shot_screen.py`：blackdetect / freezedetect / signalstats /
  scdet，单次解码、降采样分析）得到黑场、冻结、过曝/欠曝区间和场景切点，再据此生成自适应时间戳
  （场景切点附近加密、长冻结段稀疏、黑场跳过、首尾端点避开黑场）；`rule` 模式不跑初筛。
- 抽帧按帧号 `select=eq(n,..)` 精确取帧（`-fps_mode passthrough`），`time_sec` 是帧的真实时间
  （`帧号/fps`），文件名与联系表标签同源，不允许用均匀 fps 重采样再贴自适应标签。
- 解码次数：`model` 模式下每条素材共解码 2 次（初筛 1 次 + 抽帧 1 次；`rule` 模式只抽帧 1 次）。
  HDR 素材 `select`/`scale` 放在 `tonemap` 之前，只对选中帧做色调映射。
- 抽帧记录写入 `work/frames_manifest.json`（含 `clips[].source/index` 与 `shot_screen` 初筛档案）。
产物：`work/frames/`、`work/contact_sheet.jpg`、`work/frames_manifest.json`。
门禁：抽帧覆盖所有素材，抽帧失败有日志；初筛失败自动回退固定栅格并记录 errors，不阻断 FRAMES。

## 阶段 4：ANALYSIS（按 plan_mode 分述）
- `model`（默认）：不可跳过。模型逐个素材分析可见内容、动作、食材、镜头质量、制作顺序，
  把 copy.txt 每句文案对齐到动作发生的时间点，并在 visual_analysis.json 逐句写明
  对齐的素材、动作与秒数依据。音频存在时，先区分人声与环境声。
- `rule`：跳过视觉分析（pipeline 直接 PASSED 并注明）；无 copy.txt 时走「中间素材等分」，同样确定性。
- 字幕可空：copy.txt 没有文案行时 model 模式不再 BLOCKED，模型只按画面选镜，计划里不得出现 subtitle_text。
产物：`work/visual_analysis.json`、`work/audio_analysis.json`（如适用）；
`work/shot_candidates.json`（按评分排序的候选镜头，带 `id`/`manifest_sig`，仅供参考；
本地无 AI 时按 clarity/stability/action_completeness/appeal 4 维评分，step_value、diversity
只在模型回填 `observations` 后才有值）、`work/ai_task_package.json`（给模型看的逐帧清单：
`candidate_id` + 路径 + 时间戳 + 评分维度 + 回填格式 `output_schema`）。
门禁：事实、推断和未知项分开记录；`visual_analysis.json` 必须有逐镜头 source+description，pipeline 做内容校验。
AI 评分回填（可选第二遍，非自动）：模型按 `ai_task_package.json` 的 `output_schema` 把每帧评分写进
`work/visual_analysis.json` 的 `clips[].observations[]`（`time_sec` 与帧一致，±0.5s 对齐，字段
clarity/appeal/stability/action_completeness/step_value/diversity/narrative_stage），再重跑 ANALYSIS
候选才按 AI 评分重排；未回填时只用本地 4 维，不阻塞流程。

人工确认（可选，`桌面端.py` 的「候选镜头确认」）：桌面端默认只选中一份已满足护栏的推荐方案
（首尾素材各一段、每条中间素材至少一次、不重叠、总时长 target±2 秒、有文案时中间段数=文案句数），
其余候选在「已删除」里可一键恢复；列表按素材编号和时间排序。用户在桌面端删除/恢复/排序/调整候选的
起止时间，保存到 `work/shot_choices.json`（记录 `candidates_sig`）。点「确认并锁定」后
`scripts/apply_shot_choices.py` 把选择落成 `output/edit_plan.json` 并过同一套 model 护栏
（首尾素材、编号顺序、每条中间素材至少一次、每段 0.8–3.5 秒、总时长 target±2 秒、同素材两段重叠
超过 0.3 秒直接拒绝；有文案时文案按顺序绑到中间片段），同时写锁定 `work/shot_plan.locked.json`。
护栏不满足会明确报错、不写计划；候选重新生成或 FRAMES 重跑后旧选择失效（指纹不匹配拒绝应用）。
锁定文件存在时，`PLAN` 校验 `output/edit_plan.json` 与锁定哈希一致，模型改写过的计划直接 BLOCKED，
人工确认结果不会被覆盖；要改回模型选镜先删除 `work/shot_plan.locked.json`。

## 阶段 5：PLAN（按 plan_mode 分述）
- `model`（默认）：模型根据 TASK、copy.txt 固定文案和阶段 4 的分析写 `output/edit_plan.json`，
  在护栏内选镜（开头=第一个素材、结尾=最后一个素材、中间按编号顺序、每条中间素材
  至少出现一次不许漏剪、每段 0.8–3.5 秒、speed 0.5–2.0、subtitle_text 与 copy.txt
  逐字一致且顺序相同、首尾镜头不带字幕、总时长在 target_duration_sec ±2 秒内，
  同一素材可拆多段凑时长）。
  没有 edit_plan 时 PLAN 直接 BLOCKED，不会自动生成。校验通过后代码自动把选定区间
  回写 copy.txt（原稿存 copy.original.txt）并把 plan_mode 切为 rule 冻结复现。
- `rule`：PLAN 阶段自动用 generate_plan.py 按固定规则生成计划
  （编号排序、首尾成品、中间顺序、字幕绑镜头），模型不参与选镜；无 copy.txt 时走中间素材等分。
  模型不得自创文案：计划带 subtitle_text 却没有 copy.txt 仍然 BLOCKED。
产物：`output/edit_plan.json`（`work/edit_plan.draft.json` 只是草稿，流水线既不采用也不自动提升，必须显式确认为正式计划）。
门禁：顺序与素材证据一致；没有证据的步骤不得补写；edit_plan 必须通过结构校验（源文件在 input/original 内、时间范围、speed/fit/转场/调色范围、输出参数），model 模式另加护栏校验。

## 阶段 6：SUBTITLES
按 AGENTS.md 的字幕证据规则处理。
产物：`output/subtitles.srt`、`work/subtitle_evidence.json`、`work/subtitle_review.json`。
门禁：所有字幕均有证据来源；低置信度项已确认、删除或改成中性表达。SRT 格式通过检查。

## 阶段 7：RENDER
先输出 `work/rendered_candidate.mp4`。保留原素材不动。
门禁：渲染命令成功、候选文件存在且非空；render_meta.json 记录 edit_plan/字幕/输入/候选片指纹。音频按 project.json 的 audio_mode：muted 无音轨，retain 保留原声。中间段近无损编码，无论是否烧字幕，最终都按最终质量 + minrate 下限重编码一次以保证成片规格统一。

## 阶段 8：QC
检查媒体参数、完整解码、音轨数量、字幕时间戳、时长、黑屏/异常静帧、画面裁切和字幕可读性。抽查开头、中段、结尾及每条字幕对应画面。
产物：`output/validation_report.json`。
门禁：所有强制项 PASS，包括时长范围、码率下限、黑屏、字幕时间戳、音轨模式、渲染指纹新鲜度、视觉签核。
QC 先生成 work/qc_frames/；查看画面后写 work/visual_qc_review.json 签核（模板 templates/visual_qc_review.template.json），再重跑 QC。
无法检查写 NOT_VERIFIED 且强制项未签核时整体不通过；失败项修复后重跑 QC。

## 阶段 9：DELIVER
渲染与 QC 以 `export_mode` 指定的画布为对象（默认 `dual` 为 4K 母版 2160×3840，`config export.master`）。QC 通过且指纹仍一致时，才原子发布对应成片：`dual` 双导出 `output/final_4k.mp4`（母版，传抖音/小红书/B站/YouTube，网页端上传）与 `output/final.mp4`（lanczos 降到 1080×1920 平台版，传快手/存档）；`1080` 只交付 `final.mp4`（不生成假 4K）；`4k` 只交付 `final_4k.mp4`。同时生成 `preview.jpg` 和中文 `report.txt`。旧 1080 计划只发布 `final.mp4`，不生成假 4K。指纹不一致或交付失败时不产生新成片，并写 STALE_WARNING.txt 提醒旧成片不要发布。
最终核对交付文件清单。没有全部必需文件或 QC 未通过，不得报告完成。

## 环境与维护
- V2 数据安全：MEDIA 阶段生成 `work/materials_manifest.json`（素材 SHA-256、规范化名称、跨项目重复素材警告；素材链接指向项目外时 MEDIA 直接 FAILED）。RENDER 把 **配置指纹**（素材 SHA-256、剪辑计划、文案/字幕、调色、音频、分辨率、帧率、导出模式、渲染参数、配置）写入 `work/render_meta.json`；QC 校验指纹新鲜度；DELIVER 发布后写 `output/delivery_manifest.json` 并自检。
- 交付有效性判定（`python scripts/pipeline.py status` / 桌面端项目列表，只读校验、不写项目文件）：当前配置指纹与交付记录一致 + 素材隔离检查通过（链接/联接/跨项目硬链接拒绝）+ 成片真实存在 + FFprobe 可读 + 规格与配置一致；dual 的应有文件由候选片尺寸统一决定（候选大于平台画布时 `final_4k.mp4` + `final.mp4`，1080P 候选只发布 `final.mp4` 且不上采样假 4K）。任一不满足即 `已失效`，`DELIVER` 置 `STALE`，写 `output/STALE_WARNING.txt` 与 `logs/delivery_validation.jsonl`，旧 `state.json` 备份在 `work/backups/`。DELIVER 先在临时文件上完成 FFprobe/规格自检，全部通过后才原子发布并写 `delivery_manifest.json`，失败会回滚旧 output。
- 项目诊断：`python scripts/project_audit.py --project projects/<菜品> [--log] [--fix]`；默认只读，`--fix` 才会把失效的 `DELIVER PASSED` 标为 `STALE`（不删除/不改名任何素材与成片）。
- 换机器/换启动方式先跑 `python scripts/doctor.py`（Python 3.10+、ffmpeg/ffprobe 定位、编码器、
  以及 zscale/tonemap/loudnorm/ass 滤镜是否齐全；缺 zscale 时 HDR 素材无法转 SDR，doctor 会报 NOT READY）。
  工具定位顺序：环境变量 FVS_FFMPEG/FVS_FFPROBE > config/default.json 的 tools > PATH > 常见安装目录。
- 新菜建项目：`python scripts/create_project.py 菜名 [--audio muted|retain] [--plan-mode model|rule]`
  （plan_mode 默认 model），会生成 TASK.md、project.json、copy.txt（固定文案模板）和 input/original。
  建好后把素材编号放进 input/original、把固定文案一行一条写进 copy.txt（纯文案即可，
  精确时间由 model 选镜后自动冻结回写，不用手标）。
- 清理中间文件：`python scripts/cleanup_project.py --project projects/<菜品>`（默认只预览，--apply 才删；不碰原素材和交付物）。

## 确定性规则（任意模型成片一致）
- 选镜：文件名编号排序，首=开头成品（opening_sec，默认3s），尾=结尾成品（closing_sec，默认3s），中间按编号。
- 时长：copy.txt 绑定精确时间 > segment_sec（默认2s）顺序切段 > 目标时长均分；speed 默认1.0，cut转场。
- 字幕：copy.txt 一行一条绑镜头，时间由镜头时间轴自动生成；相邻同文案自动合并。
- 音频：project.json audio_mode 定死；retain 每段 loudnorm -16 LUFS。
- 色彩：HDR/BT.2020 经 zscale+tonemap 转 SDR BT.709 并打标签；旋转显式处理；4K lanczos 降到1080x1920。

## 选镜双模式（plan_mode）
- `rule`：generate_plan.py 按 copy.txt 精确区间生成计划，ANALYSIS 可跳过，模型不参与选镜。只适用于 copy.txt 已带精确时间的项目；无精确时间时从头顺序切，字幕与动作对不上。
- `model`（默认）：模型必须先看 work/frames（此模式抽帧加密到0.5秒）写 visual_analysis.json，再写 output/edit_plan.json 选镜，把每句文案对齐到动作时间点；
  护栏：开头=第一个素材、结尾=最后一个素材、中间按编号顺序、每段0.8-3.5秒、speed 0.5-2.0、
  首尾镜头不带字幕、总时长在 target_duration_sec ±2 秒内；有文案时 subtitle_text 与 copy.txt
  逐字一致且顺序相同，无文案时任何 clip 不得写 subtitle_text。PLAN 校验不过直接 FAILED。
  `project.json` 的 `allow_skip_sources=true` 时放开「每条中间素材至少出现一次」，
  允许模型整条丢弃拍得不好的中间素材（默认 false；开头/结尾/编号顺序仍强制）。
  PLAN 通过后代码自动把区间回写 copy.txt（原稿存 copy.original.txt）并把 plan_mode 切为 rule，
  之后重跑/换模型都按冻结区间精确复现。配强模型跑第一次。
- 切换方式：改项目 project.json 的 plan_mode，或建项目时 `create_project.py 菜名 --plan-mode model`。

桌面端：根目录 `启动桌面端.bat`（`桌面端.py`，本地网页界面 http.server 零依赖，自动开浏览器）负责建项目准备阶段，写 project.json 新字段 export_mode(dual/1080/4k)/grade_preset(off/food/light)/subtitle_enabled/subtitle_size/title_text/allow_skip_sources/platforms 并生成 WorkBuddy 指令；渲染画布、调色、字幕、标题与交付版本均按这些字段生效，plan 已有非中性 color_grade 时调色预设不叠加。

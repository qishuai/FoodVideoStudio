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
产物：`work/frames/`、`work/contact_sheet.jpg`。
门禁：抽帧覆盖所有素材，抽帧失败有日志。

## 阶段 4：ANALYSIS
逐个素材分析可见内容、动作、食材、镜头质量、可能的制作顺序。音频存在时，先区分人声与环境声。
产物：`work/visual_analysis.json`、`work/audio_analysis.json`（如适用）。
门禁：事实、推断和未知项分开记录。

## 阶段 5：PLAN
根据 TASK 和证据制定镜头顺序、裁切区间、节奏、字幕时间段、转场和调色。
产物：`output/edit_plan.json` 或先写 `work/edit_plan.draft.json`，QC 前不发布最终版本。
门禁：顺序与素材证据一致；没有证据的步骤不得补写。

## 阶段 6：SUBTITLES
按 AGENTS.md 的字幕证据规则处理。
产物：`output/subtitles.srt`、`work/subtitle_evidence.json`、`work/subtitle_review.json`。
门禁：所有字幕均有证据来源；低置信度项已确认、删除或改成中性表达。SRT 格式通过检查。

## 阶段 7：RENDER
先输出 `work/rendered_candidate.mp4`。保留原素材不动。
门禁：渲染命令成功、候选文件存在且非空。

## 阶段 8：QC
检查媒体参数、完整解码、音轨数量、字幕时间戳、时长、黑屏/异常静帧、画面裁切和字幕可读性。抽查开头、中段、结尾及每条字幕对应画面。
产物：`output/validation_report.json`。
门禁：所有强制项 PASS。无法检查写 NOT_VERIFIED；失败项修复后重跑 QC。

## 阶段 9：DELIVER
QC 通过后将候选视频发布为 `output/final.mp4`，生成 `preview.jpg` 和 `report.txt`。
最终核对交付文件清单。没有全部必需文件或 QC 未通过，不得报告完成。

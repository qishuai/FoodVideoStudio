# 家庭美食视频剪辑工作台

## 给家里拍美食视频的人看的使用说明

这个文件夹用来整理、剪辑和检查每一道菜的视频。所有路径都是**相对当前文件夹动态获取**的，不绑定某一台电脑或某个盘符——整个文件夹拷到其他电脑也能直接使用。

### 最省事：桌面端（推荐）

双击根目录 **`启动桌面端.bat`** 即可打开本地网页端（零第三方依赖，自动寻找系统 Python 或 WorkBuddy 自带 Python）：

#### 只想拼接 + 调色：一键快剪（不用写字幕、不用 WorkBuddy）

平时只是把拍好的素材按顺序拼起来、调个色就上传的话，勾选第 3 步的 **「只拼接 + 调色（一键快剪，不用写字幕）」**：

1. 填菜名和拼音。
2. 上传素材并排序（1 条起，按页面顺序拼接）。
3. 设置里选声音 / 调色预设即可（字幕、标题、目标时长在快剪里不生效）。
4. 点 **「生成项目 + 一键快剪」**，等进度跑完点「打开成片文件夹」。

成片是 `output/quick_cut.mp4`（素材是真 4K 时出 `output/quick_cut_4k.mp4`），可以直接上传。
它**不走九阶段质检**，也不叫 `final.mp4`——需要字幕和严格质检时，走下面的正式流程。
左侧已有项目上的 **「⚡ 快剪」** 按钮可以按项目当前设置重跑。

命令行等价：`python scripts/quick_cut.py --project projects/<菜品文件夹> [--preset food|light|off]`

#### 正式流程（要字幕、要质检）

1. **填菜名和拼音**（拼音手动填写，生成 `日期_拼音` 文件夹）。
2. **上传素材并排序**（点击选择或拖拽视频；自动体检分辨率/帧率/码率/时长/HDR；第 1 条 = 开头成品，最后 1 条 = 结尾成品，中间 = 制作过程，至少 3 条）。
3. **写固定文案**（一行一句，模型不得改字、增删或自创）。**留空就是不要字幕**，AI 只按画面挑镜头。
4. **选设置**：声音（保留原声/静音）、导出（双版 4K+1080 / 只 1080 / 只 4K）、调色预设（关/美食轻预设/清淡减弱）、目标时长（默认 30 秒，可自定义 10–180 秒）、字幕开关与字号、开头标题字、**允许整条丢弃不用的素材**（AI 选镜和人工确认都生效）、发布平台。
5. 点 **「生成项目 + WorkBuddy 指令」**，复制生成的指令粘贴到 WorkBuddy 即可开跑。

桌面端还支持：
- **编辑已有项目**：点击左侧项目可恢复到表单修改设置/文案/素材（流水线已启动的项目会锁定 `input/original/`，防止破坏指纹与冻结区间）。
- **隐藏/恢复展示**：左侧「移除展示」「一键清除」只隐藏列表显示，**不会删除任何项目文件夹**。
- **自动截封面**：生成项目时如果 FFmpeg 可用，会自动从首素材 1 秒处截取 `output/cover.jpg`。

> 设置保存在每个项目的 `project.json`（`export_mode`、`grade_preset`、`subtitle_enabled`、`subtitle_size`、`title_text`、`platforms` 等），流水线严格按此生效。

---

### 不用桌面端时：命令行 4 步

**第 1 步：建项目并放原视频**

```bash
python scripts/create_project.py 菜名 --audio retain --duration 45 --export-mode dual
```

（静音就把 `retain` 换成 `muted`。）命令会自动创建 `TASK.md`、`project.json`、`copy.txt` 和 `input/original/`。把这道菜拍的所有原视频放进 `projects/<项目目录>/input/original/`，不要混入其他菜，也不要改原视频。

**第 2 步：告诉 WorkBuddy 要剪哪一道菜**

用 WorkBuddy 打开整个 `FoodVideoStudio` 文件夹作为工作目录，发送桌面端生成的指令（或手动参考 `给WorkBuddy的启动指令.txt`）。

**第 3 步：等它按九阶段执行**

流水线按固定门禁顺序执行：

`ENV → MEDIA → FRAMES → ANALYSIS → PLAN → SUBTITLES → RENDER → QC → DELIVER`

- 选镜默认 `plan_mode=model`：模型看抽帧把每句文案对齐到动作发生的时间点，必须满足护栏（首=第 1 条、尾=最后 1 条、中间按编号顺序、**每条中间素材至少出现一次**、每段 0.8–3.5 秒、文案与 `copy.txt` 逐字一致、总时长在目标 ±2 秒内）。
- `PLAN` 通过后，系统自动把时间区间冻结回写到 `copy.txt`（原稿备份为 `copy.original.txt`），并切到 `plan_mode=rule`，之后重跑结果完全可复现。
- 如果 `QC` 报告有需确认项，按实际情况回答，不要猜。

**第 4 步：拿成品**

打开该菜品文件夹里的 `output/`，按 `export_mode` 会产出对应文件：
- `final_4k.mp4`：4K 母版（2160×3840），传抖音、小红书、B站、YouTube（建议用**电脑网页端/创作者后台**上传，避免手机 App 先压一遍）。
- `final.mp4`：平台版（1080×1920），传快手和存档。
- `cover.jpg`：封面帧（首素材 1 秒处，由桌面端生成）。
- `preview.jpg`：成片预览拼图。
- `subtitles.srt`：字幕文字和时间。
- `edit_plan.json`：最终剪辑计划。
- `report.txt`：本次剪辑与交付说明。
- `validation_report.json`：机器质检报告。

注意：
- `export_mode=1080` 只交付 `final.mp4`（不生成假 4K）；`export_mode=4k` 只交付 `final_4k.mp4`。
- 如果 `output/` 里出现 `STALE_WARNING.txt`，说明现有成片是旧版本，**不要发布**。

---

## 原视频拍摄与上传规则

拍完直接上传，**不用提前粗剪，也不用改文件名**。手机直出的 `VID_20261230_xxx.mp4` 可以直接传，桌面端按页面顺序自动编号（`01_原名`、`02_原名`……）。

4 条硬规则：
1. **一步一条、多个文件**：每步单独录一条，不要整道菜录成一个长视频。
2. **顺序必须对**：上传后确认列表顺序就是烹饪顺序，首条成品展示、末条成品特写。
3. **每条拍完整动作，前后多留 2–3 秒**：每条控制在 10–30 秒最佳；不要一条拍两三分钟。
4. **明显拍废的先删**：手抖、严重遮挡、忘开火等直接删掉。

---

## 目录结构

```text
FoodVideoStudio
├─ AGENTS.md                  全局规则与门禁
├─ WORKFLOW.md                九阶段流程说明
├─ SUBTITLE_GUIDE.md          字幕证据规范
├─ README.md                  本使用说明
├─ 启动桌面端.bat              Windows 双击启动桌面端
├─ 桌面端.py                  本地网页端（零第三方依赖）
├─ 给WorkBuddy的启动指令.txt   可选：命令行建项目时的手动指令模板
├─ pyproject.toml             项目元信息（Python >= 3.10，无第三方依赖）
├─ config/default.json        默认编码/导出/字幕/音频/质检参数
├─ templates/                 新菜品 TASK / copy / edit_plan / QC 模板
├─ scripts/
│  ├─ doctor.py               环境自检（Python/FFmpeg/编码器/滤镜）
│  ├─ create_project.py       命令行新建项目
│  ├─ generate_plan.py        规则模式生成 / 模型选镜冻结
│  ├─ pipeline.py             九阶段统一入口
│  ├─ fvs_common.py           公共工具与校验（单一事实源）
│  ├─ stage_*.py              ENV/MEDIA/FRAMES/SUBTITLES/RENDER/QC/DELIVER
│  └─ cleanup_project.py      清理可再生中间文件（默认 dry-run）
├─ tests/                     单元测试、桌面端测试与合成冒烟测试
├─ .github/workflows/ci.yml   CI（Ubuntu + Windows，Python 3.10/3.12）
├─ shared/                    共用字体/媒体（本体不进 Git）
└─ projects/                  每道菜独立项目（不进 Git）
   └─ YYYY-MM-DD_pinyin/
      ├─ project.json         结构化设置
      ├─ TASK.md              本菜品任务说明
      ├─ copy.txt             固定文案（冻结后含时间区间）
      ├─ input/original/      原始视频（只读）
      ├─ work/                中间产物与状态
      ├─ output/              最终交付物
      └─ logs/                阶段执行日志
```

---

## 常见问题与维护

**问：项目挪到别的电脑还能用吗？**  
答：可以。所有脚本和桌面端均基于 `Path(__file__).resolve()` 动态定位根目录，不写死任何盘符或用户路径。新电脑只需确保有 Python 3.10+ 和带 `zscale`/`tonemap`/`loudnorm`/`ass` 滤镜的 FFmpeg。

**问：怎么排查环境或失败原因？**  
```bash
python scripts/doctor.py
python scripts/pipeline.py status --project projects/<菜品文件夹>
```
再查看该项目的 `work/state.json` 和 `logs/`。

**问：怎么清理占磁盘的中间文件？**  
```bash
python scripts/cleanup_project.py --project projects/<菜品文件夹>          # 先预览
python scripts/cleanup_project.py --project projects/<菜品文件夹> --apply  # 确认删除
```
不会删除 `input/original/`、`output/`、`project.json`、`TASK.md`。

**问：怎么运行自动化测试？**  
```bash
python -m unittest discover -s tests -p "test_units.py" -v
python -m unittest discover -s tests -p "test_desktop.py" -v
python -m unittest discover -s tests -p "test_smoke.py" -v
```

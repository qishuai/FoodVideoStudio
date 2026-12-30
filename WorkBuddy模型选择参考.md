# WorkBuddy 模型选择参考（FoodVideoStudio）

> 记录日期：2026-12-29（模型列表与倍率会随 WorkBuddy 更新而变化，以客户端实际显示为准）

WorkBuddy 模型有 快速（0.15x）均衡（0.50x）极致（1.00x）Hy4（0.29x）Hy4.1 flash（0.00x，new / 限时免费）DeepSeek-V4.1-Flash 1214（0.11x，夜间折扣）Kimi-K3.2-Flash（0.10x）MiniMax-M4（0.35x）Qwen4-Max（0.53x）MiniMax-M4-Highspeed（0.7x）GLM-5.4（0.69x）GLM-5.3（0.69x）GLM-5.3-Flash（0.08x）GLM-5.2（0.79x，夜间折扣）
Space-Bunny（0.08x）MiniMax-M3.1-Flash（0.08x）Kimi-K3.1-Pro（0.97x）Kimi-K3（1.62x）Kimi-K2.8-Preview（0.77x）DeepSeek-V4-Pro（0.51x，夜间折扣）
Step-5（0.33x）Xiaomi MiMo-V2.6-Pro（0.13x）

## 选型核心原则

在本项目里，真正考验模型能力的只有 3 件事：
1. **真看图**：打开 `work/frames/` 抽帧，判断每个动作发生的准确秒数。
2. **守规则**：严格遵循 `AGENTS.md`、`WORKFLOW.md` 与 `copy.txt` 护栏（不改文案、不编造步骤）。
3. **视觉 QC 签核**：打开 `work/qc_frames/` 核对字幕可读性、不遮挡食物主体、无黑屏/拉伸。

> 重要前提：无论选哪个模型，首次运行（`plan_mode: model`）后都要确认它**真的打开并读取了本地图片**（`work/frames/` 和 `work/qc_frames/`），而不是只看文件名瞎猜时间点。

---

## 一、成品质量最高 Top 5（只看效果，不看倍率）

1. **`Kimi-K3.1-Pro（0.97x）`** — 长上下文吃透多文档规则 + 多模态看帧定位动作 + 严谨遵循护栏，综合最稳。
2. **`GLM-5.4（0.69x）`** — 最新主力档，指令遵循、工具调用和 JSON 结构稳定性都处于第一梯队。
3. **`极致（1.00x）`** — WorkBuddy 官方高阶旗舰路由档，省心兜底；排第 3 只是因为看不到底层具体型号。
4. **`Qwen4-Max（0.53x）`** — 中文语义理解与视觉综合表现均衡，首次选镜与字幕时间对齐靠谱。
5. **`DeepSeek-V4-Pro（0.51x，夜间折扣）`** — 多阶段工具调用、脚本排障和规则执行非常稳（前提：确认 WorkBuddy 给它开了读图）。

> 备注：`Kimi-K3（1.62x）` 虽然也是旗舰档，但比更新的 `Kimi-K3.1-Pro（0.97x）` 贵近 70%，一般没必要选。

---

## 二、性价比最高 Top 5（效果 ÷ 倍率）

1. **`Hy4.1 flash（0.00x，限时免费）`** — **`rule` 模式（冻结后重跑/渲染/交付）性价比之王**；零成本，跑确定性流水线无敌。
2. **`Xiaomi MiMo-V2.6-Pro（0.13x）`** — 低倍率里的 Pro 档，若 WorkBuddy 里支持读图，非常值得作为首次选镜的低成本主力实测。
3. **`DeepSeek-V4.1-Flash 1214（0.11x，夜间折扣）`** — 跑命令、读日志、排障修脚本、改配置很稳，比 `0.00x` 聪明很多、比旗舰便宜近 9 倍。
4. **`GLM-5.4（0.69x）`** — **首次 `model` 模式选镜性价比最佳**：同价位比 `GLM-5.3` 更新，比 `Kimi-K3.1-Pro` 便宜近 30%。
5. **`Qwen4-Max（0.53x）`** — 价格只有 `1.00x` 档的一半左右，却能稳稳承担首次看图选镜和字幕对齐。

---

## 三、日常最省积分的搭配公式

- **新菜第一次剪（`plan_mode: model` 选镜 + QC 签核）**
  - 求最稳：`Kimi-K3.1-Pro（0.97x）` 或 `GLM-5.4（0.69x）`
  - 想省积分：`Qwen4-Max（0.53x）` 或先实测 `Xiaomi MiMo-V2.6-Pro（0.13x）`
- **时间冻结到 `copy.txt` 切到 `rule` 后重跑 / 调字幕 / 交付**
  - 直接切回：`Hy4.1 flash（0.00x）`
  - 遇到报错需要排障：`DeepSeek-V4.1-Flash 1214（0.11x）`

---

## 四、附录：2026-12-29 完整模型快照（共 22 个）

- 快速（`0.15x`）
- 均衡（`0.50x`）
- 极致（`1.00x`）
- Hy4（`0.29x`）
- Hy4.1 flash（`0.00x`，`new` / `限时免费`）
- DeepSeek-V4.1-Flash 1214（`0.11x`，`夜间折扣`）
- Kimi-K3.2-Flash（`0.10x`）
- MiniMax-M4（`0.35x`）
- Qwen4-Max（`0.53x`）
- MiniMax-M4-Highspeed（`0.7x`）
- GLM-5.4（`0.69x`，`订阅优先`）
- GLM-5.3（`0.69x`，`订阅优先`）
- GLM-5.3-Flash（`0.08x`，`订阅优先`）
- GLM-5.2（`0.79x`，`夜间折扣`）
- Space-Bunny（`0.08x`）
- MiniMax-M3.1-Flash（`0.08x`）
- Kimi-K3.1-Pro（`0.97x`，`订阅优先`）
- Kimi-K3（`1.62x`）
- Kimi-K2.8-Preview（`0.77x`，`订阅优先`）
- DeepSeek-V4-Pro（`0.51x`，`夜间折扣`）
- Step-5（`0.33x`）
- Xiaomi MiMo-V2.6-Pro（`0.13x`）

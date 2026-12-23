# AI 可读 Markdown 规范（`DESIGN.md` & `STYLE.md`）

`snow-card` 产出的 Markdown 不是给人泛读的散文，而是**直接给 AI Agent 挂载消费的风格合同（Style Contract）**。任何 Coding Agent 读完 `DESIGN.md` 就能直接写出神似目标网站/App 的前端界面；任何视觉/视频模型读完 `STYLE.md` 就能稳定复现同一套美学语法。

---

## 规范 A：`DESIGN.md`（用于 `web` / `app`）

推荐完整结构（`scripts/render_card.py --emit-md` 会自动生成对齐模板，Agent 可按需继续丰富细节）：

```markdown
---
name: Apple
slug: apple
domain: web
template: product
theme_mode: light
category: 硬件画廊
source: https://www.apple.com
card_image: ./card.png
primary_colors:
  - "#F5F5F7"
  - "#FFFFFF"
  - "#1D1D1F"
  - "#0066CC"
accent_color: "#0066CC"
fonts:
  display: "SF Pro Display"
  body: "SF Pro Text"
  mono: "SF Mono"
---

# Apple — DESIGN.md

> **美学核心（North Star）**：雾面铝白留白，全站只留一个交互蓝。

## 1. Visual Philosophy & Core Principles
- 3–5 条不可妥协的设计原则（材质感、留白比例、信息优先级、克制规则）。

## 2. Design Tokens (Copy-Ready CSS Variables)
- 完整 `:root` CSS 变量表（色彩、字号/字距、圆角、阴影、间距）+ 色板占比表（HEX、角色、面积比例 %、使用场景）。

## 3. Typography & Form Grammar
- 字体家族、标题/正文/注脚的字号/字重/行高/Tracking，圆角层级、边界与阴影手法、容器最大宽度。

## 4. Component Blueprint
- Navbar、Hero、Primary/Secondary Button、Card、Badge/Input 等核心组件的具体样式规则（背景、边框、内边距、悬停态）。

## 5. Do & Don't Guardrails
- **必做（DO）**：可执行正约束。
- **避坑（DON'T）**：反 AI 幻觉硬红线（明确禁止什么）。

## 6. AI Coding Prompts
- **一句话注入版**（与长图卡片完全一致，适合贴入 Cursor / Claude Code / v0 对话）
- **完整系统约束版**（可直接作为前端页面生成的 System Context）
```

---

## 规范 B：`STYLE.md`（用于 `anime` / `art` / `video`）

推荐完整结构：

```markdown
---
name: 庵野秀明
slug: hideaki-anno
domain: anime
template: visual
theme_mode: dark
style_tag: 工业 · 末世高对比
english_title: HIDEAKI ANNO STYLE
representative_works:
  - 新世纪福音战士
  - 新剧场版系列
card_image: ./card.png
palette:
  - "#141524"
  - "#DF4E30"
  - "#7C8FA6"
  - "#EAE4DA"
best_fit_scenes:
  - 心理末世科幻
  - 巨构工业奇观
  - 高压内心独白
  - 先锋情绪剪辑
---

# 庵野秀明（HIDEAKI ANNO STYLE）— STYLE.md

> **风格内核（Style Essence）**：以工业巨构压迫感与高反差手绘赛璐璐光影，在极度克制的静止空镜中制造心理张力。

## 1. Signature Color Script & Lighting
- 4 色完整色板表（HEX、诗意色名、色彩职责、画面占比建议）+ 光影方向、明暗切面、高光滚落与介质颗粒规范。

## 2. Visual Anatomy（画面与影像语言拆解）
- 逐项拆解构图视角、影调反差、媒介笔触、留白/节奏；对于 `video` 领域额外包含「镜头焦段与运镜规律」「剪辑节奏与声画关系」「调色 LUT 曲线」。

## 3. Best Fit Scenes & Anti-Patterns
- 4 个最适配题材 + 破坏风格还原度的负向约束（Negative Constraints）。

## 4. AI Generation Prompt Recipes
- **中文精炼配方**（与长图卡片完全一致，可直接给可灵 / 即梦 / Seedance / Nano Banana）
- **英文生图模板（MJ / Flux / Nano Banana Ready）**：含 `[SUBJECT]` 占位符与 `--no` 负向词
- **英文/中文生视频运镜模板（Kling / Veo / Seedance Ready）**：明确起幅、运镜速度、光影变化与剪辑张力
```

---

## 一致性校验铁律

无论 `DESIGN.md` 还是 `STYLE.md`，必须满足：
1. **HEX 零漂移**：Markdown 中的主色列表、CSS 变量与长图中的 4 个 HEX 完全一致（统一 6 位大写 `#RRGGBB`）。
2. **提示词同源**：长图底部的「喂给 AI 的风格指令 / AI 风格提示词配方」与 Markdown 中的短提示词区块逐字同步。
3. **无本地隐私路径**：YAML Frontmatter 与正文路径均使用相对路径（`./card.png`、`snow-card/{slug}/DESIGN.md`）。

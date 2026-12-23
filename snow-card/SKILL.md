---
name: snow-card
description: >-
  风格基因拆解与长图标本卡工坊 — 将给定的网站、App、动画风格、画片/绘画/摄影风格或视频/电影风格，精准拆解并输出「高清编辑级长图标本卡 PNG + AI 可直接消费的结构化 Markdown（DESIGN.md / STYLE.md）」。内置两大自适应母版：产品/界面设计卡（致敬 DESIGN.md 体系：品牌视觉标本窗、色板面积比例条、字体与形体参数、必做/避坑红线、AI 编程指令与文件路径底栏）与视觉/影像美学卡（全出血代表画幅、作品角标、代表色系四卡、画面特征拆解、适配题材标签、生图/生视频 AI 提示词配方），卡片自动继承目标对象本身的配色气质（支持浅色/暗黑双向自适应），并附带 Playwright 高清渲染、DOM 溢出与对比度体检以及图片/视频调色板提取脚本。触发词包括：snow-card、风格卡片、设计长图、风格拆解卡、把网站做成设计卡、把电影/动画/画风做成风格卡、DESIGN.md 卡片、STYLE.md 卡片。
---

# Snow Card

把任意**网站、App、动画风格、画片/插画/摄影风格、视频/电影风格**压缩成一对**人眼一秒看懂 + AI 直接照做**的标准资产：

1. **高清长图标本卡（`card.png` + `card.html`）**：适合发 X / 小红书 / 公众号 / 团队规范库的高密度编辑级长图，整张卡片自动继承被拆解对象自身的视觉语言与色彩气压（浅色如 Apple 画廊铝白，暗色如庵野秀明夜幕工业黑）。
2. **AI 可读规范文档（`DESIGN.md` 或 `STYLE.md`）**：机器与大模型可直接挂载执行的结构化 Markdown——UI 类可直接喂给 Claude Code / Cursor / Antigravity 复刻界面；视觉与影像类可直接喂给 Midjourney / Nano Banana / Kling / Seedance / Veo 保持一致画风。

---

## 按需读取资源

- [references/card-archetypes.md](references/card-archetypes.md)：两大母版（`product` 产品界面卡 vs `visual` 视觉影像卡）区块解剖、浅暗主题自适应规则与各槽位字数硬红线。组装文案与排版前必读。
- [references/domain-rubrics.md](references/domain-rubrics.md)：5 大领域（`web` / `app` / `anime` / `art` / `video`）专业提取维度、反套话词汇表与素材采集路径。开始拆解前必读。
- [references/markdown-schemas.md](references/markdown-schemas.md)：`DESIGN.md` 与 `STYLE.md` 的完整结构、Frontmatter 与提示词配方规范。撰写/校对 Markdown 时读取。
- [references/spec-schema.md](references/spec-schema.md)：`spec.json` 字段定义与多模式示例（自定义 Mini-UI HTML、声明式 Web/App 标本、实拍截图、全出血画幅）。生成配置前必读。
- [scripts/render_card.py](scripts/render_card.py)：核心渲染引擎（`spec.json` → `card.html` + 2x Retina `card.png` + `DESIGN.md`/`STYLE.md`），内置 DOM 溢出检查、图片加载检查与 WCAG 对比度提示。
- [scripts/extract_assets.py](scripts/extract_assets.py)：辅助提取脚本，支持从本地图片/截图提取主色板与面积占比、从本地视频抽关键帧取色、以及探测公开网页的计算样式 Token。

---

## 1. 领域路由与母版匹配（5 领域 → 2 母版）

收到用户目标后，先判定所属领域、模板类型与产出 Markdown 文件名：

| 用户输入类型 | `domain` | 卡片母版 (`template`) | AI Markdown 文件名 | 视觉主窗形态 |
| :--- | :--- | :--- | :--- | :--- |
| **网站 / Landing Page / Web 产品 / 设计系统** | `web` | `product` | `DESIGN.md` | 浏览器 Mini-UI 标本窗（精编 HTML 或真实网页截图）+ 底部 Token 栏 |
| **移动 App / 桌面 App / OS 规范** | `app` | `product` | `DESIGN.md` | 移动/桌面 App Mini-UI 标本窗（精编 HTML 或实拍 App 截图）+ 底部 Token 栏 |
| **动画导演 / 番剧 / 动画电影美学** | `anime` | `visual` | `STYLE.md` | 全出血代表性剧照/主视觉画幅 + 作品名/年份/制作公司角标 |
| **画片 / 绘画流派 / 插画师 / 摄影风格** | `art` | `visual` | `STYLE.md` | 全出血代表画作/摄影样本 + 作者/年代/媒介角标 |
| **视频风格 / 电影导演 / 剪辑 / TVC / MV** | `video` | `visual` | `STYLE.md` | 全出血电影静帧/关键帧 + 片名/年份/导演角标 |

> **混合场景判断**：若用户给的是「B 站/YouTube 网站界面」→ `web` (`product`)；若给的是「某个 UP 主/导演的视频画面与剪辑风格」→ `video` (`visual`)；若用户显式要求套用另一模板（如用暗黑画册风做某游戏官网），以用户要求为准。

---

## 2. 素材采集与真实度门禁（Evidence First）

严禁在没看过真实页面或参考图的情况下凭空瞎编 HEX 色值或字体名。按输入类型选择最短可靠路径：

1. **给定网站 URL（`web`）**：
   - **优先使用宿主浏览器工具**（如当前环境存在 `ego-browser` 或内置浏览器，先访问真实页面并执行样式探针与视口截图，避免被登录墙或反爬拦住）。
   - 无浏览器工具时，可运行公开页探针提取计算样式与截图：
     ```bash
     python scripts/extract_assets.py site "https://example.com" --out-dir snow-card/{slug}/_probe
     ```
   - 若网站无法直接访问且为全球知名公开设计系统（如 Apple、Linear、Stripe、Vercel），明确标注基于已验证公开设计规范；若为小众/内网站点且无法访问，直接请用户提供 1–2 张全页截图，不编造参数。
2. **给定 App 名称或截图（`app`）**：
   - 用户给了截图 → 用 `extract_assets.py image <path>` 精确量化主色与面积占比，并结合视觉观察提取字体气质、圆角、阴影层次与交互焦点。
   - 用户只给了 App 名称 → 若能通过网页版/官方文档/截图确认则实测，否则调用搜索确认设计规范；对非官方确认的像素值标注估算范围。
3. **给定动画 / 画片 / 视频风格（`anime` / `art` / `video`）**：
   - **优先真实样本**：
     - 用户给了本地图片/画作/剧照 → 直接作为 `visual` 模板顶部 Hero 图，并用 `extract_assets.py image <path>` 采样真实 4 色系。
     - 用户给了本地视频 → 用 `extract_assets.py video <path> --out-dir snow-card/{slug}/_probe` 抽取代表性关键帧与主色板，挑构图最具代表性的一帧作 Hero 图。
     - 用户给了视频链接或只给了风格名/导演名（无图）→ 可向用户索取代表图，或调用当前环境图像生成工具生成 1 张**高纯度致敬代表画幅**（严格无文字、无水印、竖版 3:4 或 4:5，明确在图注中标注为风格致敬视觉 `STYLE HOMAGE` 而非原片剧照）。
   - **禁止虚构作品事实**：年份、制作公司、导演代表作必须准确；不确定时先检索核实。

---

## 3. 提炼核心参数与编写 `spec.json`

按 [references/domain-rubrics.md](references/domain-rubrics.md) 完成深度拆解，并严格遵守 [references/card-archetypes.md](references/card-archetypes.md) 的**高密度短文案纪律**（绝不写松散的长段落，每个区块都控制在一眼扫完的字数内）：

### 配色自适应铁律（卡片本身就是风格的化身）
- **`product` 卡片**：
  - 画布背景 `canvas` 直接取目标站点的页面底色（如 Apple `#F5F5F7`、Linear `#08090A`、Stripe `#F6F9FC`）。
  - 表面卡片 `surface` 取目标卡片层（浅色通常 `#FFFFFF`，暗色通常比画布亮 `4%–8%` 如 `#121417`）。
  - 强调色 `accent` 取全站唯一或最核心交互色（如 `#0066CC`、`#5E6AD2`、`#635BFF`）。
  - **色板比例必须加总为 100%**（如 `[52, 26, 13, 9]`），且对应真实视觉面积，不做平均 25% 敷衍切分。
- **`visual` 卡片**：
  - 画布背景 `canvas` 取作品最具情绪统治力的暗部底色（暗调如 `#141524`、暖调画作可选纸本底 `#F4EFE6` 并设 `theme.mode: "light"`）。
  - 强调色 `accent` 取画面的高饱和视觉锚点（如暮色警戒橘 `#DF4E30`、吉卜力草木绿、新海诚晚霞粉）。
  - 4 个代表色必须覆盖「基底暗/亮色 + 主视觉情绪色 + 中间氛围色 + 高光/留白色」，形成完整色彩脚本。

### Mini-UI 标本窗制作技巧（`product` 卡片核心亮点）
为了让 `product` 卡片达到 Apple 示例图的质感，优先二选一：
1. **精编 `specimen.mode = "custom_html"`**（最推荐用于设计系统与知名网站/App）：用简洁、零外链的 HTML + 内联 SVG 复刻该品牌最具辨识度的 1 个局部切片（顶部导航 + 标志性 Hero / 卡片 / 组件 + 真实圆角按钮 + 真实字距），视觉干净度远超杂乱整页缩略图。
2. **`specimen.mode = "web_hero"` / `"app_ui"`**：快速声明式生成标准浏览器或移动 App 标本。
3. **`specimen.mode = "screenshot"`**：当用户要求直接展示某个真实网页/App 的现成截图时使用，自动套入设备/窗口边框与底部 Token 参数条。

---

## 4. 一键渲染长图与 AI 可读 Markdown

将组装好的配置写入交付目录 `snow-card/{slug}/spec.json`（若用户指定了目标目录则优先使用用户目录），运行渲染脚本：

```bash
python scripts/render_card.py snow-card/{slug}/spec.json --out-dir snow-card/{slug} --emit-md
```

常用可选参数：
- `--scale 2`（默认 `2`，`540px × 2 = 1080px` 宽高清长图；印刷/超清需求可设 `--scale 3`）
- `--width 540`（逻辑宽度，范围 `440–640`，默认 `540`）
- `--batch <dir>`（批量渲染目录下所有 `*.json`，适合制作 `01/10` ~ `10/10` 系列图鉴）
- `--no-md`（仅重绘长图，保留已手工精修的 `DESIGN.md` / `STYLE.md`）

运行后，目录产出如下：
```text
snow-card/{slug}/
├── spec.json          # 单一真相源配置（随时改字/改色秒级重绘）
├── card.html          # 自包含单文件 HTML（图片已内嵌，浏览器可直接打开）
├── card.png           # 高清 2x Retina 长图标本卡
└── DESIGN.md          # （product 模式）或 STYLE.md（visual 模式）AI 可读完整规范
```

> **Markdown 深度精修**：`--emit-md` 会自动基于 `spec.json` 生成完整规范的 `DESIGN.md` 或 `STYLE.md`（保证与长图 100% 数值一致）。如果目标风格有更细粒度的组件状态、镜头语言、分镜节奏或额外模型提示词，请在 `spec.json` 的 `markdown` 扩展字段中填实，或生成后再对 `DESIGN.md` / `STYLE.md` 做补充增强，切勿破坏其与长图核心 Token 的一致性。

---

## 5. 双重质检与交付（Mandatory QA）

渲染完成后，**必须用图片查看工具实际打开 `card.png` 目视复核**，逐项过关后再交付：

1. **零截断与零溢出**：脚本报告 `overflow_x == 0`，无文字折行爆框、无按钮文字换行挤压、无标签撞边。
2. **对比度与可读性**：所有色卡上的 HEX 文字自动反色清晰可读；暗底卡片无灰蒙低对比文字；浅底卡片无刺眼纯黑/廉价渐变。
3. **风格神似度**：盖住标题只看卡片配色、字体、圆角与标本图，是否一眼就能认出这是目标网站/App/作品的气质？
4. **双产物一致性**：`card.png` 中展示的 HEX 色号、字体名、圆角参数、AI 提示词与 `DESIGN.md` / `STYLE.md` 完全对齐，且底栏文件路径准确指向实际生成文件。
5. **去 AI 味与防穿帮**：严禁在卡片或 Markdown 中残留「赋能」「矩阵」「闭环」「值得注意的是」等 AI 腔，严禁泄露本机绝对盘符（如 `D:\...`）到卡片底栏的 `FILE` 路径中（始终使用相对路径如 `snow-card/{slug}/DESIGN.md`）。

交付时向用户提供：
- `card.png` 与 `DESIGN.md` / `STYLE.md` 的点击链接；
- 一句话概括拆解出的核心视觉 DNA；
- 如需批量做同一系列（如 `01/10` 到 `10/10`）或微调某模块文案/配色，提示可直接改 `spec.json` 秒级重渲。

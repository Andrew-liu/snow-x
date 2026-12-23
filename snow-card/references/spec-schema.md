# `spec.json` 数据结构规范

`scripts/render_card.py` 以 `spec.json` 作为单一真相源，同时产出高清长图 `card.png`、`card.html` 与 AI 可读 `DESIGN.md` / `STYLE.md`。

---

## 顶层公共字段

| 字段 | 类型 | 必填 | 说明 |
| :--- | :--- | :---: | :--- |
| `template` | `"product" \| "visual"` | 是 | 选择卡片母版 |
| `domain` | `"web" \| "app" \| "anime" \| "art" \| "video"` | 是 | 所属细分领域 |
| `slug` | `string` | 是 | 目录与文件名标识（小写字母/数字/连字符，如 `apple`、`hideaki-anno`） |
| `title` | `string` | 是 | 主标题（如 `Apple`、`庵野秀明`） |
| `subtitle` | `string` | 否 | `product` 为一行定位副标题；`visual` 可用于 Markdown 风格内核 |
| `theme` | `object` | 是 | 自适应配色对象：`mode` (`"light" \| "dark"`), `canvas`, `surface`, `surface_alt`, `ink`, `muted`, `border`, `accent`, `accent_soft`（后几项可省略自动派生） |
| `series` | `object` | 否 | 系列角标：`index` (`"01"`), `total` (`"10"`), `volume` (`"VOL.01"`), `figure` (`"FIG.01"`), `label` (`"snow-card · design-md"`), `author` (`"@xueyu1125"`) |

---

## A. `product` 模板专有字段（网站 / App）

```json
{
  "template": "product",
  "domain": "web",
  "slug": "apple",
  "title": "Apple",
  "subtitle": "雾面铝白留白，全站只留一个交互蓝",
  "category": "硬件画廊",
  "source": "https://www.apple.com",
  "logo_svg": "<svg viewBox=\"0 0 24 24\" ...>...</svg>",
  "theme": {
    "mode": "light",
    "canvas": "#F5F5F7",
    "surface": "#FFFFFF",
    "ink": "#1D1D1F",
    "muted": "#6E6E73",
    "accent": "#0066CC"
  },
  "series": {
    "index": "01",
    "total": "10",
    "label": "snow-card · design-md",
    "author": "@xueyu1125"
  },
  "specimen": {
    "mode": "custom_html",
    "frame_bg": "#FFFFFF",
    "custom_html": "...",
    "token_left": "Body 17px · Tracking -0.37px",
    "token_right": "#0066CC"
  },
  "palette": [
    { "hex": "#F5F5F7", "name": "画布铝灰", "ratio": 52, "role": "主页面背景画布" },
    { "hex": "#FFFFFF", "name": "纯白卡片", "ratio": 26, "role": "产品展示卡片与悬浮容器" },
    { "hex": "#1D1D1F", "name": "深炭正文", "ratio": 13, "role": "标题、正文与导航暗底" },
    { "hex": "#0066CC", "name": "唯一交互蓝", "ratio": 9, "role": "主按钮、文字链接与焦点态" }
  ],
  "tokens": [
    { "label": "核心字体", "value": "SF Pro Display" },
    { "label": "圆角规律", "value": "9999px 全圆胶囊" },
    { "label": "层次手法", "value": "零阴影 · 明暗交替" },
    { "label": "适配产品", "value": "硬件官网 · 发布页" }
  ],
  "rules": {
    "do": "链接与主按钮统一只用 #0066CC，正文设 17px、标题收紧负字距。",
    "dont": "不铺彩色渐变背景，也不给导航栏或普通按钮堆厚重阴影。"
  },
  "ai_prompt": {
    "label": "喂给 AI 的风格指令",
    "text": "参考 Apple DESIGN.md：雾面铝灰 #F5F5F7 底色，唯一交互色 #0066CC，紧字距大标题配超大留白。"
  },
  "file_path": "snow-card/apple/DESIGN.md",
  "markdown": {
    "principles": ["..."],
    "css_variables": { "--bg-canvas": "#F5F5F7" },
    "typography": { "display": "SF Pro Display, -apple-system, sans-serif", "body_size": "17px", "tracking": "-0.37px" },
    "components": [{ "name": "Primary Button", "spec": "..." }],
    "system_prompt": "..."
  }
}
```

### `specimen.mode` 4 种模式说明
1. **`custom_html`**：传入 `specimen.custom_html` 精编局部 UI HTML（推荐用于打造博物馆级品牌切片）。
2. **`web_hero`**：声明式浏览器标本，字段：`nav_bg`, `nav_ink`, `nav_items` (`["Store", "Mac", ...]`), `eyebrow`, `headline`, `subheadline`, `primary_cta`, `secondary_cta`, `hero_svg`（可选居中图形）。
3. **`app_ui`**：声明式 App 标本，字段：`app_title`, `status_time`, `cards` (`[{"title": "...", "meta": "...", "accent": true}]`), `tab_items` (`["Home", "Inbox", "Search"]`)。
4. **`screenshot`**：真实截图模式，字段：`image`（本地相对/绝对路径，自动转 base64 内嵌）, `chrome` (`"browser" | "mobile" | "none"`), `url_bar`（可选）, `height`（像素高度，默认 `340`）, `object_position`（默认 `"top center"`）。

---

## B. `visual` 模板专有字段（动画 / 画片 / 视频）

```json
{
  "template": "visual",
  "domain": "anime",
  "slug": "hideaki-anno",
  "title": "庵野秀明",
  "english_title": "HIDEAKI ANNO STYLE",
  "style_tag": "工业 · 末世高对比",
  "subtitle": "以工业巨构压迫感与高反差赛璐璐光影，在超长静止空镜中制造心理张力",
  "theme": {
    "mode": "dark",
    "canvas": "#141524",
    "surface": "#1C1E30",
    "ink": "#EAE4DA",
    "muted": "#8E93A8",
    "accent": "#DF4E30"
  },
  "series": {
    "index": "01",
    "total": "10",
    "volume": "VOL.04",
    "figure": "FIG.01"
  },
  "hero": {
    "image": "./hero.jpg",
    "caption": "THE END OF EVANGELION (1997) · GAINAX",
    "aspect": "4 / 4.6",
    "object_position": "center center"
  },
  "palette": [
    { "hex": "#141524", "name": "工业夜幕黑", "role": "暗夜基底与深阴影切面" },
    { "hex": "#DF4E30", "name": "暮色警戒橘", "role": "炽热逆光与警戒视觉锚点" },
    { "hex": "#7C8FA6", "name": "冷峻铁灰蓝", "role": "工业钢构与冷色中间调" },
    { "hex": "#EAE4DA", "name": "极简留白米", "role": "高光过曝区与字卡反差白" }
  ],
  "anatomy": [
    { "label": "巨物构图", "desc": "极端仰俯透视配高耸工业几何，压迫感十足" },
    { "label": "高反差影", "desc": "硬朗暗部切面与炽热暮橘逆光对撞，情绪凌厉" },
    { "label": "克制留白", "desc": "敢用超长静止空镜与极简字卡剪辑制造张力" }
  ],
  "scenes_title": "适合拍什么题材",
  "scenes": ["心理末世科幻", "巨构工业奇观", "高压内心独白", "先锋情绪剪辑"],
  "ai_prompt": {
    "label": "AI 风格提示词配方",
    "badge": "KLING / MJ / NANO BANANA READY",
    "text": "庵野秀明工业感手绘赛璐璐风格，极端仰俯广角与巨构几何构图，利落硬边暗影配炽热暮橘与冷铁灰高反差，克制空镜留白与胶片颗粒"
  },
  "footer_left": "代表作 · 新世纪福音战士 · 新剧场版系列",
  "file_path": "snow-card/hideaki-anno/STYLE.md",
  "markdown": {
    "medium_dna": "...",
    "lighting_rules": "...",
    "camera_and_edit": "...",
    "negative_constraints": ["..."],
    "english_image_prompt": "...",
    "video_motion_prompt": "..."
  }
}
```

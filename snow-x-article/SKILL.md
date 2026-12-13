---
name: snow-x-article
description: This skill should be used when writing, rewriting, researching, polishing, or packaging long-form X/Twitter articles in Markdown. It preserves the user's voice, applies high-conversion opening hook and action-oriented TOC strategies, incorporates material-first questioning, comic escalation ("升三番"), 70% value pivot, and deep anti-AI editorial passes, and produces a final Hexo-compatible long-form Markdown article. Trigger on "X长文", "推特长文", "写长文", "改长文", "重写文章", "生成X长文", or @command://snow-x-article.
---

# Snow X Article

Create publication-ready **long-form articles** in a single canonical format: Hexo-compatible Markdown that doubles as a high-retention, high-bookmark X long-form source. Treat this as an editorial workflow, not a tweet/thread generator.

Core promise:

1. Preserve the user's voice, authentic roughness, and strongest original lines.
2. Material first: enforce the "5-Question Material Gate" and never invent fake first-person experiences.
3. Win timeline clicks with X's redesigned card click-unit (**22–25 char** large white title + **26–28 char** 2-line gray opening) and win bookmarks with comic escalation ("升三番") and scannable opening TOCs.
4. Elevate practical tools to human-centric coordinates at the 70% pivot, ending with slow-motion sentence cadences instead of corporate summaries.
5. Research missing facts when needed, keeping claims traceable and deliverables in-place.
6. Apply a rigorous self-contained anti-AI-writing pass (killing contrast crutches, signpost words, and corporate tone) before final delivery.
7. Produce one clean Hexo-ready Markdown file. No alternative output formats.

## Canonical File Format (mandatory, the only format)

Every article file MUST follow this exact structure:

```markdown
---
title: 大白字标题（严格 22-25 字，写清交付物或硬反差，不写在正文里，少用感叹号与空洞“保姆级”）
date: YYYY-MM-DD 12:00:00
tags: [标签1, 标签2, 标签3]
---

开篇导语第 1 段（严格 26-28 字，头两句独立成段，直占 X 卡片标题下 2 行灰字预览位；从「甩数字反差 / 精确时间点+具体事 / 纯工具教程直给」三选一，与标题互补不复读）。

开篇导语第 2 段：反常识反转 + 连环点名 4-7 个真实动手才会撞上的具体卡点（负责进文后前 10 秒留存）。

开篇导语第 3 段：亲测踩坑背书 + 预告文内可直接复制带走的现成材料（提示词/话术/清单/入口；若需交代实测环境/版本，放在本段后或正文首章，严禁放第 1 段前）。

**目录**

1. 核心收益或决策表前置
2. 前置准备：关键动作·关键动作
3. 主流程实操：具体步骤与交付
4. 疑难杂症：高频报错·兜底解法

<!-- more -->

## 01｜第一个章节标题

正文自然段（提示词代码块、直达链接、对照截图就地贴在对应步骤正下方）。

## 02｜第二个章节标题

正文自然段。

---

## 参考来源（可选）

1. [公开可访问的引用](https://...)
```

Format rules, all mandatory:

- **Front-matter**: `title` holds the article title and MUST target **22–25 字** (matching X's redesigned large white headline display without truncation; for mixed Chinese/English, count ~2 half-width chars as 1 Chinese char). `date` is the writing day plus fixed time `12:00:00`. `tags` are 3-5 items derived from the topic, in `[a, b, c]` inline array form.
- **No H1 in body**. The title lives only in front-matter. Never write `# 标题` in the body.
- **No `## X 长文正文` or similar wrapper headings.**
- **Protect X's redesigned card click-unit（大白字标题 + 2 行灰字）**: Under X's redesigned long-form card, timeline readers decide whether to click based solely on the **22–25 char large white title** plus the **26–28 char 2-line gray opening** (the first two sentences = paragraph 1).
  - **Hard ban before paragraph 1**: **Never** place greetings, disclaimers, or `> 基于 / 实测环境` blockquotes above paragraph 1—any prefix line instantly devours the 26–28 char gray window and kills click-through. If version/hardware context is truly necessary, move it **after** paragraph 3 (right above `**目录**`) or into `## 01` / `## 02`.
  - **Standalone 2-line gray hook**: Paragraph 1 MUST stand alone as a tight **26–28 字** (2-sentence) hook followed by a blank line, so it fits cleanly inside the 2 gray preview lines with zero mid-sentence truncation and zero wasted filler.
- **Opening intro** sits between front-matter and `<!-- more -->`. It contains the opening hook paragraphs plus (when applicable) the `**目录**` block.
- **Opening `**目录**` block**:
  - **Default trigger**: Include `**目录**` whenever the article has **≥ 4 chapters** or **≥ 2,000 Chinese characters** (all multi-step tutorials, curated lists, and deep breakdowns). Omit only for short essays (< 4 sections) or when the user asks not to include one.
  - **Exact position & syntax**: Place at the end of the opening intro, **immediately above `<!-- more -->`**. Write the header as bold text `**目录**` on its own line (blank line above and below), followed by a `1. 2. 3. ...` ordered list. **Never** use `# 目录`, `## 目录`, or `### 目录`.
- **`<!-- more -->` position is a hard rule**: always immediately before the first `## ` chapter heading (`## 01｜...`). Never move it to tune excerpt length; adjust the intro instead.
- **Chapters are H2 with zero-padded numbering**: `## 01｜标题`, `## 02｜标题`. Use `###` only for sub-steps or sub-cases inside a chapter (`### 2.1 ...`). Never use `## 第一章｜` word-style numbering.
- **References section is always named `## 参考来源`** (never 参考资料 / 参考链接), placed after a `---` divider at the end, optional.
- **Images** use relative paths under the article directory's image folder (for `Obsidian/02-X/` that is `./image/xxx.png`), unless preserving existing user-pasted image links in an edited draft. If a newly planned image does not exist yet, comment it out as `<!-- TODO: 配图缺失 ./image/xxx.png（画面说明） -->` instead of leaving a broken link.

## Material-First Gate & "5-Question" Pre-Check (动笔前材料门禁)

Living prose comes from real material and authentic wounds, not rhetorical mimicry. Before outlining or drafting, verify whether the user's material satisfies the **5-Question Material Gate**:

1. **当下触发点**：刚发生的具体事件、时间戳（凌晨上线/群里吵翻/自己刚踩了大坑/朋友饭局问懵）。
2. **陌生化反差切角**：避开所有人第一反应都会写的大众通稿视角（大发布会单拎一个被忽略的小细节、工具狂欢反看人的焦虑）。
3. **一手真实成本与伤口**：具体工具名与版本号、耗时/账单/Token数、翻车截图或报错英文原件、亲耳听到的原话。
4. **案例递进梯度（升三番）**：素材能否排出「常规预期 → 踩坑反差 → 脑洞极限」的递进层级？
5. **七成处升维锚点**：聊完具体工具后，最后 20%~30% 要落回哪一个关于「人、组织、品味、注意力或生活」的时代母题？

**缺关键一手经历时的追问限制**：
- 如果素材空泛缺少动手细节，**一次性向用户追问最多 3 个具体问题**（你实际测了什么？哪个瞬间最爽或最崩溃？你最想下哪一个判断？），绝不直接编造第一人称假经历去凑字数。
- 若用户明确要求直接出稿、不便追问，则严格只基于已知事实与可核验公开材料撰写，不捏造个人亲历；需用户补实测处最多留 1~2 处轻量括号标记，且删除后全文仍顺畅通顺。

## Opening Hook Logic (改版后卡片点击位与开篇钩子规范)

Distilled from X's redesigned long-form card layout (**22–25 字大白字标题 + 26–28 字 2 行灰字开头**) and empirical high-conversion breakdowns ([@EianLu](https://x.com/EianLu/status/2118317430665613741), [@yangleiocx3](https://x.com/yangleiocx3/status/2121806957120008475), [@Khazix0918](https://x.com/Khazix0918)):

1. **第 1 段：2 行灰字黄金钩子（头两句，总计严格 26–28 字，决定点不点进文章）**
   - **硬字数与排版纪律**：第 1 段由**头两句紧凑短句**组成，总字数严格控制在 **26–28 字**（含标点约 26–28 字；中英混排或含阿拉伯数字时约 2 个半角字符折算 1 个汉字），独立成段、后面空一行。**段前严禁放任何寒暄或 `> 基于 / 实测环境` 引用块**，同时严禁「今天跟大家聊聊」这类空洞起手废话。
   - **与 22–25 字大白字标题「接力互补、严禁复读」**：标题负责把具体交付物、核心收益或大命题说清；第 1 段头两句绝不换词复述标题，而是立刻下沉一层，把点击欲拉满。
   - **数据跑得最好的三种 26–28 字开头写法（按题材严格选型）**：
     1. **直接甩具体数字或反差结果（测评 / 拆解 / 实操通用）**：第一句直接抛硬数字或反常识结果，用强反差逼停视线。
        - 示例：`我自费测了四十篇高赞长文。标题带感叹号的，收藏率全垫底。`（28 字）
     2. **精确时间点 + 刚发生的具体事（50 万+ 爆率全场最高，真人感最强、最抗 AI 味）**：带上具体时间戳与真实动作切口（如「上周三凌晨」「两个多月前」「8 月 10 号花了 150 块代充」），AI 最写不出这种切口，读者一眼就能认出是真人亲历。
        - 示例：`上周三凌晨两点改完最后一行配置。结果账单直接多扣三百刀。`（28 字）
        - 示例：`8 月 10 号花了 150 块代充，结果第二天账号就直接被封了。`（视觉约 27 字）
     3. **纯工具实操教程直给型（收藏率最高，严格限定题材）**：直接写 `这篇文章只解决一个问题：XXX`（整句仍需紧缩在 **26–28 字**内，核心结果直给）。**边界红线：仅限纯工具/实操教程使用；写观点、复盘和商业思考严禁套用，否则会写成干瘪说明书。**
        - 示例：`这篇文章只解决一个问题：怎么用三成价格稳稳用上全套工具。`（28 字）
   - **搭配示范（点击组合一体设计）**：
     - 大白字标题（23 字）：`普通人低价订阅海外工具全流程：附配置与避坑清单`
     - 2 行灰字开头（28 字，按题材选型 3）：`这篇文章只解决一个问题：怎么用三成价格稳稳用上全套工具。`
     - 若冲 50 万+ 爆款（换选型 2）：`8 月 10 号花了 150 块代充，结果第二天账号就直接被封了。`
2. **第 2 段：反常识反转 + 连环具体卡点点名（进文后留住前 10 秒阅读）**
   - 读者被「大白字 + 2 行灰字」吸引点进文章后，第 2 段立刻接住预期：先戳破“看起来很简单”的错觉（如：`很多人以为用上 X 就是充个会员、装个客户端的事，真自己动手跑一遍就会发现，装工具反而是最简单的一步。`）。
   - 紧接在同一自然段里一口气点出 **4-7 个实操必撞的具体痛点**（真实报错英文、验证码死循环、隐藏价格坑、配置失效、封号雷区）。越具体越能留住目标读者；注意合成连贯自然段，不要拆成一句一行的碎句子，也不要套用“不是…而是…”。
3. **第 3 段：亲测排雷背书 + 可带走附件预告（触发防御性收藏）**
   - 交代这些坑都已亲测跑通，读者遇到的大部分卡点都能直接在文里翻到答案。
   - **明确点名文内附带的现成材料**（如：“改区话术、协作提示词和配置指令我都直接贴在对应步骤里了，复制就能用”），让手机端没空立刻实操的读者先点收藏。
   - 若文章确需交代版本/硬件/日期等 `> 基于 / 实测环境` 说明，统一放在**本段之后（`**目录**` 上方）**或**正文首章/前置准备章节**内，绝不前移到第 1 段上方。

## Pre-Writing Decision & TOC Strategy (写前决策与目录生成策略)

Based on empirical analysis of Chinese X long-form articles, lock in four decisions **before** generating the TOC and drafting chapters:

### 1. 定交付类型 → 决定章节与目录骨架

| 类型 | 实测收藏率基准 | 适用素材 | 章节与目录编排策略 |
|---|---|---|---|
| **清单合集** | **1.24%（最高）** | 手里有一批同类工具、入口、权益、提示词 | 按资源模块或高价值条目直接编排；每项写清「入口在哪 + 拿来干什么」即止，**严禁为凑字数给每个入口硬塞一段背景介绍**。 |
| **实操教程 / 测评** | **0.95%**（4k-8k 字）<br>**0.87%**（2k 字内） | 自己跑通的完整流程、报错截图、配置参数 | 严格按**读者跟着动手的先后动作顺序**编排：<br>`01` 先算总账 / 核心收益对比表 / 现成决策表（**高价值结论表前置到第 1 章**）<br>`02` 前置门槛与准备材料（用到的材料排在操作步之前）<br>`03-0N` 主流程实操（在哪进 → 填什么 → 做完看到什么）<br>末章：高频疑难杂症 / 报错急救包 / 分工站队建议。 |
| **观点拆解 / 观察** | **0.75%（偏低）** | 行业观察、经验复盘、方法论思考 | 切忌空谈两千字行业看法让读者空手离开；动笔前多追问一层「读者看完能复制/保存带走什么」，提炼出**一张决策表、自检清单或填空模板**并前置或挂入目录。 |

### 2. 推进引擎：多案例/实测点采用喜剧「升三番」编排

正文包含多个评测项、案例、技巧或步骤时，严禁平铺直叙按部就班罗列，必须按**喜剧「升三番」（Comic Escalation）**组织心理预期：
- **第一番（基础常规预期）**：对比上一代或行业标杆，哪项能力达标了、省了多少时间，快速对齐共识并建立信任。
- **第二番（实战踩坑反差）**：丢进自家真实项目、极端场景压测，如实暴露翻车报错、难看效果与狼狈瞬间（“谁看谁沉默”），建立不可替代的真实感。
- **第三番（极限脑洞高潮）**：拿出最反直觉、最让人大呼“卧槽还能这么玩”的杀手级场景或跨界组合玩法，形成情绪与传播峰值。

### 3. 定现成附件 → 严格「就地交付」

- 附带可复用材料的长文收藏率（`0.94%`）显著高于无附件长文（`0.66%`）。动笔前至少备好 **1 样可拿走的交付物**：**提示词代码块**、**对比/核对清单**、**挖空填空模板** 或 **直达入口链接**。
- **就地交付原则**：提示词放进独立代码块，入口链接和界面对照截图**直接贴在用到它的那一步正下方**，绝不让读者隔着几段往回找，也绝不在长文里搞“评论区自取”。
- **人话翻译阀门**：贴出长段英文原件、报错日志、技术协议或代码参数后，**紧跟一句大白话解释（“说人话就是……”）**，第一时间卸载读者的认知负荷。

### 4. 定开篇 `**目录**` 条目写法 → 短促、有动作、讲交付

生成 `**目录**` 下的 `1. 2. 3. ...` 条目时，遵守三条生成策略：

1. **一一对应但不机械复读**：条目数量、顺序与正文 `## 01｜`～`## 0N｜` 完全一致，但**不要直接照搬二十多字的长 H2 标题**，单条控制在 **8-18 个字**，手机一屏扫完。
2. **写清「干什么动作 / 交什么东西」，禁用空洞学术词**：禁止出现 `背景介绍`、`核心原理`、`深度解析`、`总结与展望` 等毫无信息量的目录词。
3. **优先采用两种高密度句式**：
   - **单点直给型**：`1. 为什么 Google AI Ultra 5x 爆火` / `3. 低价订阅实操：SEAGM 买土区苹果卡`
   - **`模块：子项·子项` 聚合型**（用中文冒号 `：` 搭配间隔号 `·` 浓缩 2-3 个关键实操点）：
     - `2. 校验逻辑与账号准备：新号注册·转区·节点自检`
     - `7. 手机远控访问：防休眠保活·扫码监工`
     - `8. 疑难杂症：二次验证·锁额度·TUN 模式`

### 5. 定标题与篇幅纪律 → 严格 22–25 字大白字标题，按动作删减

- **硬字数红线（22–25 字）**：改版后的 X 卡片用大白字突出展示标题，正文 `title` 与聊天输出的每条 `标题备选` 均必须严格控制在 **22–25 字**（中英混排按约 2 个半角字符 ≈ 1 个汉字折算视觉宽度），既吃满大白字视觉占位，又避免超出 25 字在卡片尾部被截断成 `...`。
- **标题先写清交什么，并与 2 行灰字联动**：把**读者能拿走的具体东西**摆进 22–25 字内（可用底座：`给［谁］用的［具体东西］：［结果］附［材料］` 或 `［低成本/反差结果］：［核心方案与交付物］`），同时给第 1 段 **26–28 字头两句**留出接力空间（标题亮方案/交付，灰字亮伤口/成本/反差，不重复用词）。
  - **少用低转化词**：删掉把词拿掉就不知所云的「保姆级教程」（收藏率仅 `0.76%`）、空洞「干货」，以及标题里的感叹号「！」（浏览高但收藏率仅 `0.69%`）。
  - **善用高收藏信号**：若交付物确实免费可领，可如实点明「免费」（收藏率中位 `1.34%`）；也可采用直击卡点的问句标题（`0.95%`）或明确标出「全流程 / 决策表 / 清单 / 提示词」。
- **篇幅跟动作走，不硬抻字数**：`4,000-8,000` 字（`0.95%`）与 `2,000` 字以内（`0.87%`）收藏率接近，有多少实操步骤和交付物就写多长，绝不注水凑万字。

## Structure Pivot & Ending Craft (70% 升维与收束规范)

1. **正文 70% 处价值升维（The 70% Pivot）**
   - 在文章后段（约 70%~80% 处），从具体的代码、工具、价格与流程跳出一层，连接到一个贴切的生活、组织、注意力、历史或审美母题。
   - 聊工具最终落回人；一篇文章只收一次尾，**绝不把前文已经讲过的要点机械重抄一遍**。
2. **实测与测评末节：明确分工站队，诚实点出最大瑕疵**
   - 不做四平八稳的中庸打分，直接给出作者自己的取舍建议（谁当主力、谁干脏活、普通人要不要掏钱）。
   - 必须诚实点明当前方案的最大缺陷或适用边界，打破公关软文感。
3. **末句慢镜头断裂收束**
   - 结尾禁止写“让我们一起拥抱 AI 的浪潮”等假大空抒情，禁止机械复读要点。
   - 善用逗号或句号将最后一句话拆成 2~3 行逐步变短的短句（例如最后两三个字单独成行落地），让画面与思考在空气中自然定格。
   - 高文学浓度或沉思型长文，文末自动取消“求一键三连”的播报，保留余韵。

## Publicness Gate (mandatory final check)

The body and 参考来源 MUST NOT contain:

- drive-letter local paths (`D:/`, `G:/`, `C:\`, etc.)
- local-only file names that are not publicly accessible (private logs, local notes)
- private/internal source names, unless the user explicitly asks

Resolution order: map the local reference to its public equivalent (e.g. `D:/UGit/mini-agent/agent.py` → `https://github.com/Andrew-liu/mini-agent/blob/master/agent.py`); if no public equivalent exists, delete the reference. Verify this gate line-by-line before final write.

## Work Materials Go to Chat, Never to File

Do NOT write any of these into the article file:

- 标题备选 (alternative titles)
- 可压缩成短推的版本 (short-tweet version)
- 发布图片顺序 (image publishing order)
- research notes, publishing notes, pre-writing decision sheets, self-scores

Instead, after the final file is written, output in the chat reply:

1. **标题备选**: 3-5 alternative titles (strictly **22–25 字**, deliverable-first, no-empty-`保姆级`/no-`！`, paired to work with the 26–28 char 2-line gray opening).
2. **可压缩成短推的版本**: a short-tweet compression of the article, ready to post.

These are ephemeral working materials. The file stays clean.

## Critical Writing & Rhythm Rules (声线与排版呼吸感)

- **邻座极客声线**：有见识、真折腾过、真诚而毫无爹味。不怕自嘲卸甲（“承认自己的菜逼”），评价产品有好说好、有烂直喷。
- **短段交替与排版呼吸**：
  - 60%~75% 的段落保持 **1~2 句话**，段落之间留出视觉呼吸感。
  - 手机屏幕内**绝对避免连续超过 6 行的实心大字块**。
  - 在解释完一段复杂的代码逻辑、技术原理或配置后，**立刻接一句 4~10 字的独立短句**帮助读者喘气卸载认知负荷。
  - 短句留白与多句连贯段落自然交替，严禁全文清一色单句成段（像微博切片），也严禁大段学术论文体。
- **口语调料极度克制**：口语词（`讲道理`、`说实话`、`有一说一`、`离谱`、`这玩意`）全篇点缀 3~5 次即可，严禁句句堆砌变成油腻模仿。
- **X 平台格式细节**：提到 `@用户名` 时正文中不要用代码反引号包裹（不要写 `` `@handle` ``），避免粘贴进 X 网页编辑器时破坏官方 Mentions 链接识别。

## Output Location

When the user provides a target file, edit that file directly.

When no target file is provided and the workspace has an `Obsidian/02-X/` directory, create the article under:

```text
{workspace}/Obsidian/02-X/{标题}_X长文.md
```

If that path is not available, use the current workspace and report the path.

## Checkpoints

### Checkpoint 1 — Outline Approval

Stop and ask for confirmation before drafting the full article when:

- the user asks to write a new long-form article from rough notes
- the topic is broad or research-heavy
- the article structure is unclear
- the output will be longer than 1,500 Chinese characters

Include in the outline for approval: working `title` (**22–25 字**大白字标题), drafted **2 行灰字开头**（第 1 段头两句，**26–28 字**，与标题上下并排预览）, `date`, proposed `tags`, **交付类型 + 核心附件（提示词/清单/模板/入口）**, and the proposed **`**目录**` + chapter list**.

Skip this checkpoint only when the user explicitly asks to directly write/rewrite an existing file or provides a complete chapter outline to execute immediately.

### Checkpoint 2 — Destructive Edit / Final Overwrite

Before overwriting an existing Markdown file:

1. Read the whole file (especially checking for recent manual edits or screenshots added by the user).
2. Confirm the output path.
3. Preserve user-authored sections and user-inserted screenshots when doing targeted updates; if rewriting the whole file, state that the file will be overwritten.
4. Keep a concise completion note after writing.

If the user already gave a direct command like "覆盖 / 落地到这个文件 / 重写这个文件", treat that as approval after reading the file.

## Three-Stage Workflow

### Stage 1 — Pre-Writing Decision, Research, Outline, Voice

1. Run the **5-Question Material Gate** & **4-Grid Pre-Writing Decision**:
   - Check raw materials: trigger event, counter-intuitive angle, firsthand costs/errors, 3-act escalation, 70% pivot anchor.
   - If material is insufficient, ask up to 3 focused questions; do not invent fake personal anecdotes.
   - Lock deliverable type (`清单合集` / `实操教程` / `观点+附加工具表`).
   - Lock concrete takeaway artifact (`提示词` / `清单` / `模板` / `入口`) and where it sits.
   - Formulate the redesigned X card click-unit: **22–25 字**大白字标题 + **26–28 字** 2 行灰字开头（按题材从「甩数字/反差结果」「精确时间点+具体事（爆款首选）」「纯工具教程用『这篇文章只解决一个问题：XXX』（观点/商业文禁用）」三选一，与标题互补不复读），and generate concise `**目录**` items.
2. Conduct research when needed:
   - use web search / web fetch for current facts
   - read user-provided local files when relevant
   - distinguish verified facts from personal interpretation
   - never cite private/local sources in the reader-facing article
3. Preserve author voice:
   - keep first-person observations and lived details
   - keep rough-but-real phrasing when it improves authenticity
   - improve clarity without replacing the user's personality
4. Manage citations:
   - use light citations; add `## 参考来源` only when the article cites papers, web articles, reports, or claims needing traceability
   - every reference must pass the Publicness Gate

### Stage 2 — Action-Pruning & Deep Anti-AI Editorial Pass

Mandatory checks before final delivery (hit any = rewrite immediately):

1. **Action-continuity pruning (动作连贯性删减)**: Walk through from the first step. Ask of every background/filler sentence: *"If I delete this, can the reader still do the next action?"* If yes, cut it. Anywhere the reader would have to pause and search externally mid-step, fill the missing link/command/prompt in place.
2. **严禁 AI 翻案腔与对仗套路**：
   - 彻底封杀：`不是……而是……`、`与其说……不如说……`、`表面上……实际上……`、`你以为……其实……`、`答案恰恰相反`。直接陈述客观事实，不搞做作的欲抑先扬。
3. **严禁 AI 路标词与汇报空话**：
   - 彻底封杀：`说白了`、`这意味着什么？`、`这意味着`、`值得注意的是`、`不难发现`、`更微妙的是`、`总而言之`、`综上所述`、`在当今快速变化的时代`、`让我们深入探讨`。
4. **严禁破折号泛滥与 PPT 汇报体**：
   - 全文禁用中文破折号 `——`，改用逗号、句号或自然换行。
   - 冒号只用于引出原话或独立核心术语，严禁在正文写 `核心优势：1. xxx` 这类汇报体。
5. **移除企业公关腔与大词**：赋能、至关重要、深刻变革、不断演变的格局、里程碑式；严禁将生态/闭环/抓手作为空洞行业黑话使用。
6. **落水狗翻译原则**：贴完长段英文原件、报错日志或参数后，紧跟一句大白话翻译，不留认知卡点。
7. **Score the article after revision**:

| Dimension | Meaning | /10 |
|---|---|---|
| Directness | 22–25 char title + 26–28 char 2-line gray hook complement each other with zero pre-hook meta or throat-clearing | |
| Escalation | multi-case progression follows comic 3-act escalation ("升三番") | |
| Trust & Wounds | concrete data, costs, error logs; zero fake first-person stories | |
| Human voice | neighbor geek tone, no contrast crutches ("不是…而是…") or signpost words | |
| Concision & Breath | passes action-pruning; 60%-75% 1-2 sentence short paragraphs, no 6-line walls | |

Gate: ≥45/50 ready; 40-44 polish once if easy; <40 revise before finalizing.

### Stage 3 — Final Review and Hexo-Ready Markdown

1. Format compliance (all hard rules):
   - front-matter present and complete (`title` / `date ... 12:00:00` / `tags`)
   - `title` is strictly **22–25 字** and clearly names the deliverable (no empty `保姆级` or `！` clickbait)
   - no H1 in body, no wrapper headings
   - zero greetings or `> 基于 / 实测环境` blockquotes above paragraph 1; paragraph 1 is strictly **26–28 字** (2 punchy sentences) tailored for X's 2-line gray preview and does not repeat the title
   - `**目录**` (for ≥4 chapters or ≥2,000 chars) sits right above `<!-- more -->`, uses bold `**目录**` + `1..N` concise items (`8-18` chars), and matches `## 01｜`..`## 0N｜` 1-to-1
   - `<!-- more -->` immediately before `## 01｜`
   - chapters numbered `## 01｜` style
   - prompts, links, and screenshots placed in-place right under their corresponding steps
   - references section (if any) named `## 参考来源` after `---`
2. Publicness Gate: scan every line for local paths and private sources; map to public links or delete.
3. Readability & Breath: short paragraphs, no walls of text, 4-10 char relief sentences after heavy concepts.
4. Facts: key claims sourced or framed as opinion; uncertainties marked.
5. Anti-AI-writing: re-run Stage 2 checks after the final edit.
6. Write the file, then output 标题备选 and 短推版本 in chat (never in the file).

## When Editing an Existing Article

1. Read the whole file first and note any manual edits or screenshots added by the user so you never clobber them.
2. Identify the draft type: notes / outline / thread-like draft / article draft / publish-ready.
3. **If the file is in a legacy format** (body H1 title, `> 主题/日期/用途` blockquote meta block, `## X 长文正文` wrapper, 标题备选 / 短推 / 发布图片顺序 blocks in file, `### 01｜` chapter levels, local paths in references), **migrate it to the canonical format automatically as part of the edit** — no separate permission needed:
   - H1 → front-matter `title` (tighten to **22–25 字**); meta block dates → front-matter `date`; 主题 line → `tags`
   - move any `> 基于 / 实测环境` blockquote out from above paragraph 1 (place after paragraph 3 or inside `## 01` / `## 02`); split/tighten paragraph 1 into a crisp **26–28 字** 2-sentence gray hook complementary to the title (shift overflow context into paragraph 2/3 rather than dropping facts)
   - delete wrapper headings and work blocks (move to chat if freshly useful, otherwise drop)
   - promote `### NN｜` chapters to `## NN｜`; convert word-style chapter numbering to `01｜` style
   - add or sync `**目录**` right above `<!-- more -->` when the article has ≥4 chapters or ≥2,000 chars, and ensure `<!-- more -->` sits immediately before `## 01｜`
   - fix newly added image paths to the article's image folder convention; run the Publicness Gate
4. If chapters are reordered, immediately sync both `### X.Y` subsection numbers and the opening `**目录**` list so numbering never drifts.
5. If it is thread-like, convert it into article paragraphs.
6. Preserve strong original lines and user-inserted screenshots.
7. Write the final Markdown back to the file and run sanity checks.

## When Creating a New Article

1. Run the 5-Question Material Gate & 4-Grid Pre-Writing Decision.
2. Draft a deliverable-clear working title (**22–25 字**) paired with a complementary **26–28 字** 2-line gray opening (first two sentences).
3. Build an outline including the title + 2-line gray preview pair and `**目录**` items (Checkpoint 1 when applicable).
4. Research missing facts.
5. Write the article body in the canonical format (26–28 char 2-line gray hook → pain-point & proof paragraphs → `**目录**` → `<!-- more -->` → `## 01｜` chapters with in-place prompts/links + comic escalation).
6. Execute the 70% value pivot and slow-motion ending cadence.
7. Apply the action-pruning & deep anti-AI pass.
8. Final review, write file, deliver 标题备选 + 短推版本 in chat.

## Failure Modes & Fallbacks

| Trigger | First response | Final fallback |
|---|---|---|
| Target Markdown file does not exist | Search nearby paths by filename | Ask the user for the correct path; do not create a replacement unless asked |
| User provides only rough notes and no title | Draft a deliverable-clear working title from the thesis | Use `未命名_X长文.md` only if no usable title can be inferred |
| Draft has only opinions and zero takeaway artifacts | Suggest 1 concrete table, checklist, or template to include | Frame honestly as an essay and tighten length rather than padding fluff |
| Web research returns weak or conflicting sources | Mark the claim as unverified and avoid strong wording | Move the claim out of正文 or remove it |
| A local/private source informed the draft | Use it for context only | Map to a public link or delete the reference; never expose local paths |
| Referenced image file does not exist | Search the image folder for a matching file | Comment the reference out with a `<!-- TODO: 配图缺失 -->` note |
| Outline is too broad | Split into 2-4 possible article angles | Trigger Checkpoint 1 and ask which angle to use |
| Article reads like a thread | Merge sentence fragments into natural paragraphs | Re-run readability review before final write |
| Anti-AI-writing score is <40/50 | Rewrite once using Stage 2 checks | Mark `needs human review` in completion note if still <40 |
| Polishing removes the user's voice | Restore first-person details and concrete phrasing | Keep authentic roughness over polished corporate prose |
| Final Markdown exceeds X long-form comfort length | Run action-continuity pruning to cut non-essential background | Keep all copyable prompts/steps; do not split into thread unless user asks |
| Linter reports errors after editing | Fix clear Markdown/path errors | Report unresolved issues without pretending success |

## Anti-Patterns to Avoid

- Writing the title as body H1 (it belongs in front-matter only).
- Wasting the 2-line gray preview (26–28 字) on greetings, `> 基于 / 实测环境` blockquotes, generic throat-clearing ("今天跟大家聊聊"), repeating words already in the title, or misusing `这篇文章只解决一个问题：XXX` on opinion/business essays (that formula is strictly for pure tool tutorials).
- Writing `# 目录`, `## 目录`, or `### 目录` instead of bold `**目录**` above `<!-- more -->`.
- Copy-pasting 25+ char H2 titles into `**目录**`, or using empty TOC labels like `背景介绍 / 核心原理 / 总结展望`.
- Leaving `**目录**` out of sync after swapping, adding, or deleting chapters.
- Writing titles outside the **22–25 字** sweet spot (getting truncated on X cards or wasting headline weight), or stuffing `title` with exclamation marks `！` or empty `保姆级教程 / 干货` without naming the concrete deliverable.
- Hiding copyable prompts, templates, or entry links at the end or in comments instead of placing them right under the step that uses them.
- Padding curated list items or tutorial steps with background essays just to stretch word count.
- Inventing fake first-person experiences, costs, or numbers when raw materials lack them.
- Flatly listing test items or steps without the 3-act escalation ("升三番").
- Mechanically recopying and summarizing the whole article in the final section.
- Ending with fake corporate slogans ("让我们一起拥抱 AI 的时代").
- Using contrast crutches ("不是…而是…", "与其说…不如说…") or signpost filler ("说白了", "这意味着").
- Using `——` dash spam or PPT reporting colons.
- Writing walls of text with 6+ consecutive lines on mobile screens.
- Writing 标题备选 / 短推版本 / 发布图片顺序 into the article file.
- Moving `<!-- more -->` away from right above `## 01｜`.
- Leaving drive-letter paths or private source names anywhere in the file.

## Completion Report

After finishing, report briefly:

```text
已完成：{file_path}
- 格式：Hexo front-matter / 2 行灰字钩子 + 导语 + 目录 / more 标记 / H2 编号章节
- 卡片点击位：大白字标题（{N} 字，22–25 字区间）+ 2 行灰字开头（{M} 字，26–28 字区间，无段前引用块）
- 材料门禁：{开题五问通过 / 真实伤口已落位}
- 推进引擎：{升三番结构 / 70% 升维点已对齐}
- 交付物：{文内就地提供的提示词 / 清单 / 模板 / 入口}
- 公开性门禁：{通过 / 处理了 N 处}
- 去 AI 味：{score}/50
```

Then provide in chat: 标题备选 (3-5, strictly 22–25 字, deliverable-clear) and 可压缩成短推的版本. Keep the final chat response concise. The main deliverable is the Markdown file.

---
name: snow-live2d
description: >-
  通用单张二次元立绘转可交互 Live2D 模型与按需对比视频工坊 — 适用于任意二次元角色图（男女角色、半身/全身、裤装/复杂裙装、正脸/3/4侧身、翅膀/兽耳/眼镜等）。执行前先只读体检环境并向用户说明各组件用途与征求安装许可；内置通用图像五维诊断与洗图/补边/换底预处理规范、本地 See-through NF4（8GB 消费级显卡峰值仅 ~5.34 GB）拆层、全自适应 PSD 结构纠偏（自动判定远近手臂、自动判断是否拆分前后裙、自动适配任意纯色/透明底并找回丢失头饰）、PSD2Live 自动绑骨与 WebGL 导出、以及五维多角度质检器（含分标签立绘完成度明细表、缺失热图、全标签拼接总览与动态 4 宫格实拍）。模型交付后主动咨询用户是否需要录制 1080p MP4 对比视频。触发词包括：snow-live2d、把立绘做成Live2D、单图生成Live2D、给AI助理捏V皮、自动拆图绑骨、See-through、PSD2Live、生成Live2D对比视频。不用于 3D VRM 建模、真人照片换脸或纯视频抽帧动画。
---

# Snow Live2D

将**任意单张二次元角色图**在本地消费级 N 卡（最低 **8GB 显存**）上编译成**可直接驱动的 Live2D 模型包（`.moc3` / `.cmo3` / VTube Studio / WebGL 实时交互页）**，并通过五维质量审计确保每个语义标签尽量达到立绘级标准；完成后再按用户意愿决定是否录制 1080p MP4 对比视频。

核心通用管线：
`环境体检与授权安装 → 通用图像五维诊断与洗图优化 → See-through NF4 拆层 → 全自适应 PSD 纠偏 → PSD2Live 自动绑骨与 WebGL 导出 → 五维质量审计与返修闭环 → 交付模型（并咨询是否录制 MP4 对比视频）`

---

## 资源导航

- [scripts/setup_env.ps1](scripts/setup_env.ps1)：支持 `-CheckOnly` 只读环境体检（输出 JSON）与授权后一键安装。
- [references/image-prep-playbook.md](references/image-prep-playbook.md)：**通用二次元图像分析与洗图优化手册**（五维诊断表 + 4 套去 UI/补边/防溶边换底/半身重构 Prompt 模板 + 洗图验收闸门）。
- [scripts/run_live2d.ps1](scripts/run_live2d.ps1)：通用主控脚本（默认全 `auto` 自适应模式），串联拆层、精确选彩色 PSD、自适应层序纠偏、自动绑骨、WebGL 补丁与自动五维质检。
- [scripts/fix_psd_layers.py](scripts/fix_psd_layers.py)：全自适应 PSD 后处理引擎（任意纯色/透明底前景估计、`--near-arm auto`、`--split-skirt auto`、`--recover-headwear auto`、解剖学五官层序锁定）。
- [scripts/patch_web_preview.py](scripts/patch_web_preview.py)：注入防眼部塌陷 `angry` 预设（同步 `.exp3.json` 与 WebGL）、圆形视线限幅、全身呼吸/身体/手臂联动与 `compare.html` 强对比交互页。
- [scripts/qa_audit.py](scripts/qa_audit.py)：**五维质量审计器**，输出 `qa_report.md`、`qa_report.json`、`qa_missing_diff.png`（缺失与色差热图）、`qa_parts_contact_sheet.png`（全标签立绘质量拼接总览）与 `qa_dynamic_grid.png`（WebGL 动态 4 宫格实拍）。
- [scripts/record_comparison.py](scripts/record_comparison.py)：按需运行的 Playwright + FFmpeg 1080p 30fps 左右对比 MP4 录制脚本。
- [references/troubleshooting-and-tuning.md](references/troubleshooting-and-tuning.md)：8GB 显存、镜像分流与所有层序/表情/形变实战坑位手册。
- [references/workflow-params.md](references/workflow-params.md)：参数速查、VTube Studio 导出、WebGL 接口与对比视频编排说明。

---

## 执行流程（6 步通用交互 SOP）

### 第 1 步：只读环境体检 → 解释用途并咨询用户是否安装（严禁静默安装）
默认运行时目录为 `$env:SNOW_LIVE2D_HOME`（未设置时默认 `$env:USERPROFILE\.gemini\antigravity\scratch\live2d-pipeline`）。

1. **先执行只读检查**（不修改任何文件、不下载任何内容）：
   ```powershell
   powershell -ExecutionPolicy Bypass -File "<skill目录>\scripts\setup_env.ps1" -CheckOnly
   ```
2. **向用户展示各组件状态与具体用途**；若有任何必选或可选组件缺失，**必须先征得用户同意**再安装，不得未经允许直接拉取大文件或部署环境：

   | 组件 | 级别 | 具体用途说明（须告知用户） |
   | :--- | :---: | :--- |
   | **See-through NF4 环境** (`Python 3.12 + PyTorch CUDA + bitsandbytes`) | 必选 | 核心 AI 拆层引擎：将单张平面二次元图自动拆解为 20+ 独立语义图层（头发、五官、衣服、四肢等）并智能补全被遮挡区域；4-bit 量化后 8GB 显卡可跑（峰值 ~5.34 GB）。 |
   | **NF4 模型权重缓存**（约 5.3 GB） | 必选 | `LayerDiff3D`（拆层）与 `Marigold`（层序深度）模型权重，首次运行自动通过国内镜像 `hf-mirror.com` 下载缓存，后续离线复用。 |
   | **PSD2Live 便携版** (`p2l.exe`) | 必选 | 自动绑骨与导出引擎：为拆分后的 PSD 自动铺网格、绑定头部/身体变形器、生成物理摆动、5 套动作、7 套表情，并导出 `.moc3` / `.cmo3` / WebGL / VTube Studio 模型包。 |
   | **Playwright + FFmpeg** | 可选 | 仅用于自动化动态 4 宫格质检截图与按需录制 1080p 30fps MP4 对比视频；未安装时仍可正常生成完整 Live2D 模型与网页预览。 |

3. 获得用户确认后，再执行安装：
   ```powershell
   powershell -ExecutionPolicy Bypass -File "<skill目录>\scripts\setup_env.ps1"
   ```
   （若仅缺可选的 Playwright/FFmpeg，按用户选择跳过或单独安装；所有 Hugging Face 下载强制遵循 `HF_ENDPOINT=https://hf-mirror.com` + `HF_HUB_DISABLE_XET=1` + `NO_PROXY` 分流规则。）

---

### 第 2 步：通用图像五维诊断与洗图优化（适配任意二次元图）
收到任意二次元图片后，**严禁直接把原图丢进拆层**。先用 `read_file` 查看图片，并严格对照 [references/image-prep-playbook.md](references/image-prep-playbook.md) 完成 5 项通用诊断：

1. **单一主体纯净度**：有无 LOGO、文字、游戏 UI、水印、角落表情差分、背景半透明大头图或多余人物？
2. **轮廓完整性**：头顶、长发、羽翼、袖口、武器、裙摆/裤脚四边是否被画布裁断？
3. **背景与角色对比度**：是否带复杂风景/特效背景？若角色有大面积白色头饰/白发/白衣，是否处于容易溶边的纯白底？
4. **脸部像素占比与姿态**：脸部在 1024px 缩放下是否偏小（全身远景会压缩口型/眼部精度）？是否存在大幅歪头或头发/手遮挡五官？
5. **复杂遮挡与配件**：是否含双层长裙、3/4 侧身远近手臂、大翅膀、兽耳/尾巴/眼镜等特征？

**处理策略**：
- 若原图已干净完整且背景对比清晰 → 直接进入第 3 步；
- 若存在 UI/杂乱背景/边缘裁断/白底白饰易溶边 → 按 [references/image-prep-playbook.md](references/image-prep-playbook.md) 的对应模板调用 `image-generator` 清洗/外绘/换**中性浅灰底 `#D8DCE2`**；
- 若原图是极远景全身图、脸部像素严重偏小 → 向用户说明“保留全身 vs 裁切/重绘为高精半身”的精度权衡，由用户决定构图后再推进；
- **洗图验收闸门**：洗图产出后必须再次用 `read_file` 肉眼复核（无裁断、无换脸、无多余鬼影、背景纯净），确认达标（必要时发给用户确认）再启动第 3 步。

---

### 第 3 步：通用全自动拆层、自适应纠偏与绑骨
所有参数默认采用全自适应模式（`auto`），直接适用于任意男女角色、裤装/裙装、正面/左右 3/4 姿态、任意纯色或透明背景：

```powershell
powershell -ExecutionPolicy Bypass -File "<skill目录>\scripts\run_live2d.ps1" `
  -ImagePath "<洗净后的完整立绘绝对路径.png>" `
  -RawOriginalPath "<用户最初上传的原图绝对路径>" `
  -Title "<角色展示名称>" `
  -Resolution 1024 -ResolutionDepth 720 -Steps 30
```

> 对比页与对比视频左侧默认展示 `-RawOriginalPath`（用户最初输入的原图），而不是洗图后的中间产物，保证“输入原图 → Live2D 成品”的真实直观对比。

- **默认自适应能力（无需针对特定角色硬编码）**：
  - `-NearArm auto`：比对原图真值像素误差，自动判定左/右臂哪侧在胸前、哪侧退回上衣后；
  - `-SplitSkirt auto`：仅当原图同时存在“裙压腿”与“腿压后裙”双向遮挡时自动拆出 `bottomwear_back`，裤装/短裤/紧身裙自动保持原样；
  - `-RecoverHeadwear auto` / `-RecoverFootwear auto`：自动识别任意纯色/透明底（含 letterbox 留边），精准找回丢失头饰与丢失鞋履且不误抓浅色头发；
  - `-FixNeck auto` / `-EnhanceMouth auto`：自动消除敞口领（水手服/V 领）颈部伪黑切线断层，并在 `PSD2Live` CLI 安全高度内精修极淡闭嘴唇线，配合 WebGL 口型可见下限防止默认态嘴巴消失；
  - 正面标准半身立绘可加 `-HeadStrength 0.85 -BodyStrength 0.85 -GazeMode standard` 释放更大转头幅度；3/4 歪头或复杂全身图保持默认 `-HeadStrength 0.55 -BodyStrength 0.70 -GazeMode gentle`。
- **快速迭代开关**：
  - 已拆完层、仅调整纠偏/绑骨/限幅参数（约 15 秒闭环）：加 `-SkipDecomposition`；
  - 想先导出精修 PSD 去 Photopea/Krita 手修细节再绑骨：加 `-SkipRigging`；
  - 需要 VTube Studio 面捕包：加 `-ExportVTubeStudio`。

---

### 第 4 步：五维质量审计与针对性返修（Mandatory Multi-Dimensional QA Gate）
`run_live2d.ps1` 会自动调用 `scripts/qa_audit.py --dynamic` 在 `<OutDir>\qa\` 生成完整质检资产。**交付前必须同时阅读报告并肉眼复核 3 张质检图件**，不得只看退出码放行：

1. **阅读 `<OutDir>\qa\qa_report.md`**：逐项核查 5 大维度评级（`PASS` / `WARN` / `FAIL`）：
   - **维度 1 · 整体立绘还原度 & 色彩**：前景覆盖率（目标 ≥ 97%）、RGB 色差 MAE（目标 ≤ 16）、色彩饱和度（自动拦截误选灰度 `_depth.psd`）。
   - **维度 2 · 分标签立绘完成度（核心）**：逐一核对每个语义层（`face`、`irides`、`eyewhite`、`eyelash`、`eyebrow`、`mouth`、`front hair`、`back hair`、`topwear`、`bottomwear`、`handwear`、`legwear`、`headwear`、`wings` 等）的尺寸、有效像素面积、可见区原图色差 MAE，判断**各个标签是否真正达到立绘级可用水准**。
   - **维度 3 · 解剖层序 & 遮挡一致性**：校验五官层序、下装压腿、远近手臂与上衣的遮挡误差是否与原图一致。
   - **维度 4 · Live2D 绑骨与导出健康**：校验 `.moc3`/`.model3.json`/`.physics3.json`/`.cmo3` 完整性、`texture_00.png` 彩色校验、`angry.exp3.json` 补丁状态，以及 `*.report.json` 中被丢弃的变形器清单。
   - **维度 5 · 动态姿态与表情实拍**：自动拉起临时本地 Web 服务并用 Playwright 抓拍 4 个压力测试状态。
2. **用 `read_file` 肉眼检查 3 张质检图**：
   - `qa\qa_missing_diff.png`：检查有无大块红色缺失区（掉头饰/掉发丝/掉翼尖）或大块琥珀色色差区（穿模/遮挡错误）；
   - `qa\qa_parts_contact_sheet.png`：**逐格核验每个标签是否达到立绘水准**（边缘是否干净、五官是否清晰、有无把别的部件错切进同一层、有无碎块杂点）；
   - `qa\qa_dynamic_grid.png`：核验「1. 默认待机 / 2. 右上视线极限 / 3. 生气眼部特写 / 4. 微笑张嘴+身体摆动」4 宫格是否无塌眼、无拉歪、无穿模。
3. **返修闭环（出现 `FAIL` 或明显肉眼瑕疵时必须修复）**：
   - 层序/手臂/裙摆/头饰瑕疵 → 查 [references/troubleshooting-and-tuning.md](references/troubleshooting-and-tuning.md)，用 `-SkipDecomposition` 显式覆写 `-NearArm` / `-SplitSkirt` / `-RecoverHeadwear` / `-HeadStrength` / `-GazeMode`（15 秒重跑并复检）；
   - 单个标签本身拆残（如嘴巴过小、复杂饰品粘连）→ 向用户如实汇报对应标签的评级与原因，提供两种方案：① 改用半身构图/换纯灰底重洗再拆；② 导出精修 PSD 在 Photopea/Krita 或 `PSD2Live.exe` 中补修该图层后重绑。

---

### 第 5 步：交付可交互模型 + 主动咨询是否需要 MP4 对比视频
质检通过（或已向用户如实披露残留 `WARN` 项）后，先启动本地 HTTP 预览服务（WASM 禁止 `file://` 直接打开）：
```powershell
python -m http.server 8766 --bind 127.0.0.1 --directory "<OutDir>\web_preview"
```
向用户交付以下可点击路径与五维质检结论：
1. **浏览器实时交互对比页**：`http://127.0.0.1:8766/compare.html`（提醒 `Ctrl + F5` 强刷）
2. **五维质量审计报告与拼图**：`qa\qa_report.md`、`qa\qa_parts_contact_sheet.png`、`qa\qa_dynamic_grid.png`
3. **精修分层 PSD**：`see_through\<name>_refined.psd`
4. **完整 Live2D 模型包**：`live2d\`（`.moc3` / `.model3.json` / `.physics3.json` / `.cmo3` / 动作与表情）

> **强制询问节点**：交付上述结果后，**必须主动咨询用户：“是否需要为您录制一段 1080p 30fps 的「静态立绘 vs Live2D」左右对比 MP4 视频（用于展示或发社交媒体）？”** 未经用户确认前，不要自动录制 MP4。

---

### 第 6 步：按需录制 1080p 对比视频（仅在用户确认后执行）
仅当用户明确同意或主动要求视频时运行：
```powershell
python "<skill目录>\scripts\record_comparison.py" `
  --url "http://127.0.0.1:8766/compare.html" `
  --out "<OutDir>\comparison.mp4" `
  --fps 30 --duration 14 --mouth 1.0
```
- **展示文案规范**：视频悬浮标签只展示干净的状态/动作名（如 `待机呼吸 · Idle`、`视线跟随 · Gaze Tracking`、`生气表情 · Angry`、`微笑点头 · Smile & Nod`），**不出现“已修复 XXX”等调试文案，也不在对比视频里暴露不需要的底层工具名**。
- **成品抽帧核验**：录制完成后用 `read_file` 抽帧检查 MP4，确认画面清晰、左右对比明确、无黑屏或错位后再交付。

---

## 硬性边界与禁忌
- **严禁静默安装环境**：必须先 `-CheckOnly` 并说明各组件用途，经用户同意后再跑 `setup_env.ps1`。
- **严禁跳过图像分析与洗图**：任何带 UI、杂背景、裁断边或纯白底白头饰的输入图，必须先洗图并验收再拆层。
- **严禁把 `*_depth.psd` 送进 `PSD2Live`**：脚本与 `qa_audit.py` 双重拦截灰度深度图。
- **8GB 显卡禁止开启 `--group_offload` 跑 NF4**：必须使用 `cache_tag_embeds()` 前置补丁 + `--no_group_offload`。
- **严禁跳过五维质检或未获许可自动录 MP4**：必须肉眼验收 `qa_parts_contact_sheet.png` / `qa_missing_diff.png` / `qa_dynamic_grid.png`；MP4 对比视频须先咨询用户意愿。

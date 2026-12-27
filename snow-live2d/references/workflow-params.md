# Snow Live2D 参数速查与视频编排指南

## 1. `setup_env.ps1` 环境体检与安装参数

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `-CheckOnly` | 关 | **推荐首次必加**：只读探测 GPU/显存、`See-through`、NF4 权重、`PSD2Live`、`Playwright`、`FFmpeg` 状态并输出 JSON，不做任何下载或修改 |
| `-RuntimeRoot` | `$env:SNOW_LIVE2D_HOME` 或默认目录 | 运行时根目录（默认 `$env:USERPROFILE\.gemini\antigravity\scratch\live2d-pipeline`） |
| `-Psd2LiveVersion` | `v4.1.1` | 下载的 `PSD2Live` Windows x64 便携版版本号 |

---

## 2. `run_live2d.ps1` 完整参数（通用全自适应版）

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `-ImagePath` | 必填 | 洗净后的完整单人立绘路径（PNG/JPG，推荐中性浅灰底或透明底） |
| `-RawOriginalPath` | 同 `-ImagePath` | 用户最初上传的原始图片路径（用于 `compare.html` 与对比 MP4 左侧展示，确保展示“用户输入原图 vs Live2D”） |
| `-OutDir` | `<RuntimeRoot>\output\<name>` | 输出目录（自动建 `see_through`、`live2d`、`web_preview`、`qa`） |
| `-RuntimeRoot` | `$env:SNOW_LIVE2D_HOME` 或默认目录 | `see-through` 与 `psd2live` 所在根目录 |
| `-Title` | 文件名 | 网页顶部标题栏显示的角色名 |
| `-Resolution` | `1024` | `See-through` LayerDiff3D 推理分辨率（8GB 卡推荐 `1024`，12GB+ 可用 `1280`） |
| `-ResolutionDepth` | `720` | Marigold 深度估计分辨率 |
| `-Steps` | `30` | 扩散步数（想提速 33% 可设 `20`） |
| `-HeadStrength` | `0.55` | 头部 3D 转动幅度（正面标准半身可提高到 `0.85–1.0`） |
| `-BodyStrength` | `0.70` | 身体动作幅度 |
| `-MeshSpacing` | `32` | 网格采样间距（越小网格越密、曲面越平滑） |
| `-NearArm` | `auto` | 远近手臂层序模式：`auto`（原图误差自动判定，通用推荐）/ `l` / `r` / `none` |
| `-SplitSkirt` | `auto` | 前/后裙拆分模式：`auto`（仅双面遮挡长裙触发，裤装自动跳过）/ `on` / `off` |
| `-RecoverHeadwear` | `auto` | 头顶缺失头饰找回模式：`auto`（按缺失面积与色差精准找回，不误抓浅色头发）/ `on` / `off` |
| `-RecoverFootwear` | `auto` | 脚底缺失鞋履找回模式：`auto`（当拆层漏掉鞋履时自动找回并置于袜子之上）/ `on` / `off` |
| `-FixNeck` | `auto` | 敞口领颈部防断层修复：`auto`（自动挖空误画进 `topwear` 的锁骨皮肤与伪黑切线，并将 `neck` 延展埋入领口内侧）/ `on` / `off` |
| `-EnhanceMouth` | `auto` | 细淡闭嘴防消失精修：`auto`（当嘴层过淡/过薄时在 CLI 安全 `6px` 高度内 4× 超采样重绘同色系清晰微笑唇线）/ `on` / `off` |
| `-GazeMode` | `gentle` | 网页视线限幅模式（`gentle` 适合 3/4 歪头或全身，`standard` 适合正面半身立绘） |
| `-SkipDecomposition` | 关 | 跳过拆层，直接对已有 PSD 重跑纠偏 + 绑骨 + 网页导出 + QA（约 15 秒） |
| `-SkipRigging` | 关 | 仅输出精修 PSD 与静态 PSD 质检报告，供 Photopea/Krita 手修后再绑骨 |
| `-SkipQa` | 关 | 跳过全部 QA 审计（默认开启，不建议跳过） |
| `-SkipDynamicQa` | 关 | 仅运行静态 4 维 QA，跳过 Playwright 动态 4 宫格抓拍 |
| `-SkipDecide` | 关 | 跳过 `VLX-Decide-1.0-2B` 9 部位细节决策裁决与自动返修循环（本机已安装时默认自动开启） |
| `-MaxAutoFixRounds` | `2` | `VLX-Decide` 检出可修缺陷后自动执行 `-SkipDecomposition` 返修的最大轮数 |
| `-VlxDecideDir` | `$env:VLX_DECIDE_DIR` 或 `D:\AI\VLX-Decide-1.0-2B` | 本地 `VLX-Decide-1.0-2B` 安装目录 |
| `-ExportVTubeStudio` | 关 | 同步导出 `vtube_studio/` 面捕模型包 |
| `-OpenGui` | 关 | 完成后自动启动 `PSD2Live.exe` 打开精修 PSD |

---

## 3. `qa_audit.py` 独立调用参数

```powershell
# 完整五维审计（含 Playwright 动态 4 宫格）
& "<RuntimeRoot>\see-through\.venv\Scripts\python.exe" "<skill目录>\scripts\qa_audit.py" `
  --psd "<OutDir>\see_through\<name>_refined.psd" `
  --src-img "<OutDir>\see_through\<name>\src_img.png" `
  --live2d-dir "<OutDir>\live2d" `
  --web-dir "<OutDir>\web_preview" `
  --out-dir "<OutDir>\qa" `
  --dynamic
```

输出产物：
- `qa_report.md` / `qa_report.json`：五维总评 + 分标签立绘完成度明细表 + 问题与修复建议
- `qa_missing_diff.png`：原图 vs 精修合成 vs 缺失/色差/溢边三联热图
- `qa_parts_contact_sheet.png`：全图层带评级标头与棋盘格底的立绘质量总览表
- `qa_zoom_compare.png` + `crops/manifest.json`：左右 1:1 像素对齐的 8 部位 300% 放大细节对照图（供 `VLX-Decide` 与肉眼精查）
- `qa_dynamic_grid.png`：待机 / 右上视线极限 / 生气特写 / 微笑张嘴身体摆动 4 宫格实拍

### `qa_decide.py` 独立调用（`VLX-Decide-1.0-2B` 双闸门）

```powershell
# Gate 1（拆层前）：校验洗图是否保身份、无杂物、无裁断
& "<RuntimeRoot>\see-through\.venv\Scripts\python.exe" "<skill目录>\scripts\qa_decide.py" `
  gate-wash --raw "<用户原始上传图>" --washed "<洗净补全身图>" --out "<OutDir>\qa\gate_wash.json"

# Gate 2+3（绑骨后）：9 部位 300% 放大细节裁决 + 自动返修参数推荐
& "<RuntimeRoot>\see-through\.venv\Scripts\python.exe" "<skill目录>\scripts\qa_decide.py" `
  gate-live2d --qa-dir "<OutDir>\qa" --out "<OutDir>\qa\qa_decide_report.json"
```

---

## 4. `PSD2Live` 常用扩展导出命令

```powershell
# 导出 VTube Studio 完整面捕目录
& "<RuntimeRoot>\psd2live\bin\p2l.exe" export "<refined.psd>" --target vtube-studio --output "<out>\vts"

# 导出透明通道 WebM 循环视频（用于网页/剪辑）
& "<RuntimeRoot>\psd2live\bin\p2l.exe" export "<refined.psd>" --target webm --output "<out>\clip_webm" --set clip=Idle --set fps=30 --set size=1024

# 导出动画 GIF（白底）
& "<RuntimeRoot>\psd2live\bin\p2l.exe" export "<refined.psd>" --target gif --output "<out>\clip_gif" --set fps=24 --set size=768 --set background=FFFFFFFF

# 启动本地 MCP Server 供 AI Agent 精细调参
& "<RuntimeRoot>\psd2live\bin\p2l.exe" mcp --help
```

---

## 5. WebGL 自动化接口（`window.__p2l`）

`patch_web_preview.py` 注入后的 `index.html` 在 `window.__p2l` 暴露以下控制方法（其中 `setClip` 已做大小写不敏感匹配，兼容 `PSD2Live` 默认首字母大写的 `Idle`/`Blink`/`Nod`/`Shake`/`Talk`）：

- `setClip(name)`：切换动作（`Idle` / `Blink` / `Nod` / `Shake` / `Talk` / `""`）
- `setExpression(name)`：切换表情（`smile` / `sad` / `angry` / `surprised` / `shy` / `sleepy` / `gloom` / `""`，其中 `angry` 自动走防塌陷参数覆盖）
- `setMouth(level)`：设置口型开合（`0.0`–`1.0`）并同步滑块 UI
- `setLook(rawX, rawY)`：设置目标视线（`-1`–`1`，自动经圆形极径限幅与平滑插值）
- `setBodyBoost(weight)`：放大全身呼吸、身体旋转与手臂摆动幅度（`0.0`–`1.0`）
- `setAutoTick(false)` + `stepFrame(dt)`：切换为确定性逐帧步进模式（用于 30fps 无掉帧 MP4 录制与 QA 抓拍）

---

## 6. 按需录制对比视频（`record_comparison.py`）

> 仅在用户明确需要对比视频后运行。

默认 14 秒 5 段式编排（`1920×1080`、30fps、H.264 `yuv420p`、CRF 18）：
- `0.0–2.5s`：`待机呼吸 · Idle`
- `2.5–6.0s`：`视线跟随 · Gaze Tracking`（平滑 8 字轨迹，覆盖左右与右上角）
- `6.0–9.0s`：`生气表情 · Angry`
- `9.0–11.5s`：`微笑点头 · Smile & Nod`（同步强化身体与手臂摆动）
- `11.5–14.0s`：`害羞表情 · Shy`

可通过 `--mouth 1.0` 指定开场口型开合度，通过 `--check-expr <name>` 快速输出单表情全屏与脸部特写质检图。

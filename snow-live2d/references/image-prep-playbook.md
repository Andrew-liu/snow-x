# 通用二次元图像分析与洗图优化手册（Image Prep Playbook）

`See-through` + `PSD2Live` 的最终还原度有 **70% 取决于送入拆层前的立绘质量**。无论用户提供的是游戏宣传海报、角色设定图、二次元插画、手机截图、全身图还是带复杂场景的同人图，都必须先按本手册完成**五项通用诊断 → 按需洗图优化 → 人工/视觉验收**，再进入耗时的 NF4 拆层。

---

## 一、五维通用诊断表（收到任意图片后逐项打钩）

先用 `read_file` 查看用户提供的原始图片，按以下 5 项出具诊断结论：

| 诊断项 | 合格标准（可直接进拆层） | 常见不合格形态 | 处理方案 |
| :--- | :--- | :--- | :--- |
| **1. 单一主体纯净度** | 画面中只有 1 个完整目标角色，无文字/LOGO/UI/水印/多表情头像/背景大头照 | 官方角色立绘海报、游戏抽卡界面、多视图三视图、双人合照 | **必须洗图（模板 A）**：剔除全部 UI、文字、LOGO、半透明底图、角落差分表情和多余人物 |
| **2. 轮廓完整性（无裁断）** | 头顶、发丝、羽翼、袖口、武器、裙摆/裤脚四周均留有 ≥ 5% 的纯色缓冲边距 | 翅膀/长发/裙角/脚尖贴边被画布切掉 | **必须外绘补齐（模板 B）**：先向缺口方向扩画布，再按原画风无缝补齐被裁断部分 |
| **3. 背景与角色对比度** | 透明 PNG，或与角色高对比度的纯色背景（**强烈推荐中性浅灰 `#D8DCE2` 或低饱和纯绿 `#C8DFC8`**） | 复杂风景/光效背景；**白色头饰/白发/白衣配纯白底 `#FFFFFF`**（极易溶边消失） | **必须换纯色底（模板 C）**：去杂乱背景；若角色有大面积纯白元素，底色改为中性灰 `#D8DCE2` 而非纯白 |
| **4. 脸部像素占比与姿态** | 正面或轻度侧脸，双眼清晰无遮挡；半身/胸像（脸高 ≥ 画布 1/5）口型与眼部精度最高 | 超远景全身图（1024px 下脸高 < 90px、嘴 < 15px）、大幅歪头（> 20°）、头发/手/物体挡眼挡嘴 | 告知用户预期：① 保留全身（`-HeadStrength 0.55 -GazeMode gentle`，嘴部变形器可能受限）；② 或按用户偏好**裁切/重绘为正面半身立绘（模板 D）**以获得满血 Live2D 精度 |
| **5. 复杂遮挡与特殊配件** | 服装结构清晰、光影自然 | 前后双层长裙、3/4 侧身远近手臂、大翅膀、兽耳/角、眼镜、长尾巴、手持大武器 | 记录角色结构特征，后续由 `fix_psd_layers.py` 的全自动模式（`--near-arm auto --split-skirt auto --recover-headwear auto`）处理，并在 QA 阶段重点核验 |

---

## 二、通用洗图 Prompt 模板（调用 `image-generator` 或图像编辑工具）

> 核心原则：**严禁改变原角色的长相、画风、配色、服装细节和体态气质**，只做减法（清杂物/清背景）和必要补全（补裁断边）。

### 模板 A：去海报 UI / 清杂物 / 提取纯净单人立绘
适用于官方立绘海报、抽卡截图、带背景插画：
```text
Keep the exact same anime character, art style, face, hair, expression, outfit, pose, and lineart from the reference image with 100% fidelity.
Remove ALL text, logos, watermarks, UI badges, inset expression portraits, faded background portraits, background scenery, lighting overlays, and grid patterns.
Output ONLY the single full character cleanly isolated on a flat, uniform solid neutral light-gray background (#D8DCE2) with comfortable empty margin on all four sides (nothing cropped at the edges).
Do NOT redesign the outfit, face, colors, or shading. Crisp clean anime standing sprite ready for Live2D layer separation.
```

### 模板 B：单边/四周裁断外绘补齐（Outpaint）
适用于羽翼、长发、长裙、武器、脚尖被画布切掉的立绘：
```text
Keep the exact anime character from the reference image 100% unchanged in face, body, clothing, colors, and rendering style.
Zoom out slightly and naturally outpaint the cropped [指出具体缺口部位，如：right wingtips and bottom skirt ribbons] so the entire character silhouette is 100% complete with generous empty space on all four sides.
Place the completed character on a flat uniform solid neutral light-gray background (#D8DCE2) with zero shadows, zero text, and zero props added.
```

### 模板 C：白衣/白发/白头饰防溶边换底
适用于已有干净立绘但纯白背景导致白色头饰/白发边缘贴底：
```text
Keep the exact anime character from the reference image completely unchanged pixel-for-pixel in design, pose, and colors.
Replace only the pure white background with a flat, uniform solid neutral light-gray background (#D8DCE2) so all white hair, headwear, ribbons, and outfit edges have crisp, unmistakable separation from the background.
```

### 模板 D（可选，需征得用户同意）：全身转高精半身/胸像立绘
仅当原图人物太小/脸部像素严重不足，且用户优先追求直播/AI 助理级精细五官口型时使用：
```text
Keep the exact same anime character design, face, hair, headwear, eyes, upper outfit, and anime art style from the reference image.
Reframe as a clean front-facing upper-body standing illustration (head to mid-thigh/waist), eyes level, gentle neutral expression with clearly drawn closed/slightly parted mouth, centered with clean margin on a flat uniform solid light-gray background (#D8DCE2).
No text, no background effects, ready for high-precision Live2D rigging.
```

---

## 三、洗图验收闸门（进入拆层前必检）

每次洗图产出后，必须再次用 `read_file` 目视验收并向用户确认：
1. **边缘完整性**：放大检查四条画布边界，确认没有任何羽翼尖端、发梢、衣角或鞋尖触边裁断。
2. **主体唯一性**：确认画面仅剩目标角色一人，无残留半透明鬼影、文字角标或多余手脚。
3. **身份一致性**：对照原图确认发色、瞳色、五官比例、服装纹样未发生 AI 跑偏。
4. **背景均匀性**：确认背景为纯色（或透明），白色头饰/白发与底色边界清晰。

> 若洗图结果出现“换脸”或细节丢失，宁可重试洗图或改用局部扩图，也不要把跑偏的图送进 `See-through`。

# Snow Live2D 实战避坑与调优手册

本手册记录了在 Windows + RTX 4060 Ti 8GB 环境下跨多角色实测踩过并验证解决的全部关键坑位，供异常排查与 QA 返修查阅。

---

## 1. 显存与推理稳定性（8GB VRAM）

| 报错 / 现象 | 根因 | 已固化解决方案 |
| :--- | :--- | :--- |
| `CUBLAS_STATUS_ALLOC_FAILED` 在 `cache_tag_embeds()` 阶段崩溃 | 原版 `inference_psd_quantized.py` 先把 `vae`、`trans_vae` 搬进显存并挂 offload 钩子，最后才运行两个量化文本编码器，在 8GB 卡（系统已占 ~1.6GB）上爆显存 | 在 `setup_env.ps1` 中自动打补丁：将 `cache_tag_embeds()` + `torch.cuda.empty_cache()` 提前到搬入 VAE 与挂钩子之前执行，实测峰值显存降至 **`5.34 GB`** |
| `CUDA error: an illegal memory access` 发生在 `group_offloading.py` → `bitsandbytes Params4bit.to('cpu')` | Windows + `bitsandbytes 0.49.2` 不兼容 `diffusers` 将 NF4 4-bit 权重反复 CPU/GPU 来回卸载 | `run_live2d.ps1` 默认传 **`--no_group_offload`**（NF4 UNet 仅占 2.59 GB，常驻显存既稳又快 1.5 倍） |
| `--cpu_offload` 报 `Expected all tensors to be on the same device (cpu vs cuda:0)` | `diffusers_kdiffusion_sdxl.py` 将量化文本编码器的 `input_ids` 送到 CPU，而 `bnb` 权重常驻 `cuda:0` | 不对 NF4 脚本使用 `--cpu_offload`，直接用前置 `cache_tag_embeds()` + `--no_group_offload` |
| Windows 路径把用户目录拼错 | 部分机器 `$env:USERNAME` 与实际用户文件夹名 `$env:USERPROFILE` 不一致 | 所有脚本统一使用 `$env:USERPROFILE` 拼接默认路径与 Hugging Face 缓存目录 |

---

## 2. Hugging Face 权重下载（国内网络 + 代理环境）

| 现象 | 根因 | 解决方案 |
| :--- | :--- | :--- |
| 首个大文件长期停在 `0.00 MB` | `huggingface_hub >= 1.x` 默认启用的 `hf_xet` 在 Windows 本地 HTTP 代理下挂死 | 强制 `$env:HF_HUB_DISABLE_XET = "1"` |
| 设置 `NO_PROXY="*"` 后下到一半卡死 | `hf-mirror.com` 未命中缓存时会 302 重定向到上游 `cas-bridge.xethub.hf.co`，全局跳过代理会导致上游域名直连超时 | 精准分流：`$env:HF_ENDPOINT="https://hf-mirror.com"` + `$env:NO_PROXY="hf-mirror.com,*.hf-mirror.com,localhost,127.0.0.1"` + 自动读取系统代理供重定向域名走代理 |

---

## 3. PSD 拆层与通用遮挡穿模修复

| 视觉瑕疵 | 根因 | 解决方案 |
| :--- | :--- | :--- |
| 模型全身灰白无色彩，但 `PSD2Live` 退出码为 0 | `See-through` 先保存 `<name>.psd`，紧接着保存灰度深度图 `<name>_depth.psd`；按时间倒序取最新 PSD 会误选深度图 | `run_live2d.ps1` 严格匹配 `$name.psd` 并显式排除 `*_depth.psd`；`qa_audit.py` 自动检测色彩饱和度二次拦截 |
| 眉毛、眼白、睫毛全部消失，脸上只剩两个孤立瞳孔点 | `Marigold` 伪深度排序经常把 `face` 排在 `eyebrow / eyewhite / eyelash` 之上，不透明脸皮挡死五官 | `fix_psd_layers.py` 强制锁定 `face < nose < mouth < eyewhite < irides < eyelash < eyebrow < eyewear < front hair < headwear` |
| 大腿盖住裙摆下摆，或裙子移到腿前后“后拖尾纱”遮住大腿 | 复杂长裙的前蓬蓬裙与腿背后的后拖尾被合在同一个 `bottomwear` 图层中 | 默认 `-SplitSkirt auto`：仅当原图同时存在前裙遮腿与腿遮后裙双向区域时，自动拆出 `bottomwear`（前）+ `bottomwear_back`（后），且先形态学开运算再切下摆以保留细丝带；裤装/短裤自动不触发 |
| 3/4 侧身立绘胸口多出一块诡异肤色/肩臂盖住胸甲或上衣 | `See-through` 为被胸甲遮挡的远侧手臂脑补了完整肩膀；若将远侧手臂排在 `topwear` 之上会穿模盖胸 | 默认 `-NearArm auto`：逐臂比对重叠区与 `src_img.png` 的像素误差，自动把远侧手臂退回 `topwear` 之下、近侧手臂留在胸前（特殊情况也可手工覆写 `-NearArm l\|r\|none`） |
| 浅色/白色头饰、白发在边缘消失 | 纯白背景 + 白色头饰导致 `See-through` 将头饰溶入背景 | 洗图阶段优先换**中性浅灰底 `#D8DCE2`**；同时默认 `-RecoverHeadwear auto` 会结合缺失前景与色差仅找回真正丢失的头饰，不误抓浅色发丝 |
| 脚部鞋子整双丢失（只剩白袜或光脚） | `See-through` 偶尔跳过 `footwear` 标签 | 默认 `-RecoverFootwear auto` 在 `legwear` 底部 ROI 自动检测缺失/色差鞋履区域并重建 `footwear` 层置于 `legwear` 之上 |
| 敞口水手领/V 领脖子处出现一条黑色横切线或转头断层 | `See-through` 把领口内裸露锁骨皮肤连带顶边轮廓线画进了 `topwear` | 默认 `-FixNeck auto`（屏蔽垂落刘海区）自动挖空 `topwear` 内的裸露皮肤与伪黑线，并将 `neck` 平滑延展埋入领口布料内侧 |
| 细线闭嘴在 WebGL 待机或生气表情下完全消失 | ① `See-through` 抽出的闭嘴像素极淡；② `PSD2Live 4.1.1` CLI 单层嘴高 `≥ 8px` 会触发 `CLI lip forms cannot retype source parameters` 崩溃，而 `mouth=0` 时单层嘴会被压扁至 `0.4px` | 默认 `-EnhanceMouth auto` 在 CLI 安全 `6px` 高度内按睫毛线稿色系 4× 超采样重绘清晰唇线 + 下唇阴影；同时 `patch_web_preview.py` 内置口型可见下限（`0.52..1.0`，默认 `0.75`），避免默认态嘴部压扁消失 |

---

## 4. 绑定形变、动作驱动、嘴部与表情调优

| 视觉瑕疵 | 根因 | 解决方案 |
| :--- | :--- | :--- |
| 模型只有脸在动，身体和手臂像木桩一样僵硬 | `PSD2Live` 导出的动作名首字母大写（`Idle`、`Nod` 等），传小写 `"idle"` 会静默播放失败；且默认只做视线跟随未联动身体/手臂参数 | `patch_web_preview.py` 已内置大小写不敏感的 `resolveClip()`，自动启动 `Idle`，并同步驱动 `ParamBodyAngleX/Y/Z`、`ParamBodyLean`、`ParamBreath` 与 `ParamArmL/RSwing` |
| `angry` 表情眼部塌陷成一团暗色 | `PSD2Live` 默认 `angry` 设了 `ParamEyeLForm=0.6`、`ParamEyeLOpen=0.9`、`ParamBrowLY=-0.8`，在像素较小的眼睛上会把上眼皮压塌 | `patch_web_preview.py` 自动重写 `angry.exp3.json` 与 WebGL `angry` 覆盖：`ParamEyeLForm=0.0`、`ParamEyeLOpen=1.06`、`ParamBrowLY=-0.45`、`ParamBrowLAngle=-0.65` |
| 3/4 歪头角色往右上角等对角看时脸颊/头饰拉歪 | 原图头部已有 ~25° 倾斜，叠加默认 `--head-strength 1.0` 和网页 `(+1, +1)` 对角极限造成 1.41x 过拉伸 | 绑骨用 `--head-strength 0.55 --body-strength 0.70 --mesh-spacing 32`；WebGL 端用圆形极径限幅（`maxR=0.55`）+ 仰视衰减（`0.42`）+ lerp 平滑跟随 |
| 嘴巴在全身 1024px 图中几乎不可见 / 丢弃 5 个口型变形器 | 全身大翅膀导致整张脸仅 ~66×93px，嘴巴仅 ~49px；强行 2x 放大 PSD 还会触发 `PSD2Live 4.1.1` 的 `CLI lip forms cannot retype source parameters` 异常 | 根本解法是在洗图阶段按用户偏好选用**正面平视半身/胸像立绘**（让脸高 ≥ 200px），或在 `PSD2Live.exe` 桌面编辑器里手工补绘清晰嘴部图层 |
| Playwright 报错 `Executable doesn't exist` | 本机只安装了系统 Chrome/Edge，未单独下载 Playwright 内置 Chromium 壳 | `qa_audit.py` 与 `record_comparison.py` 均按 `channel="chrome"` → `"msedge"` → 默认 Chromium 顺序自动回退启动 |

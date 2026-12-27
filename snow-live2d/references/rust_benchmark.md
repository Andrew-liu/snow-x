# Neon-LayerCraft Native Rust Engine (`neon-layercraft-rs`) — Architecture & Benchmark Report

> **Author:** `rust-core`  
> **Toolchain:** `rustc 1.101.0` (`stable-x86_64-pc-windows-gnu`, self-contained MinGW linker, `opt-level = 3`, `lto = "thin"`, `codegen-units = 1`, zero compiler errors & zero warnings)  
> **Binary:** `C:\Users\win\.gemini\antigravity\scratch\neon-layercraft\rust\target\release\neon-layercraft-rs.exe`

---

## 1. Architecture Overview

`neon-layercraft-rs` is a pure-Rust, zero-C-dependency, multi-threaded (`rayon`) native rewrite of the Neon-LayerCraft anime-sprite-to-articulated-PSD engine located in `rust/`, fully synchronized with the continuous-limb / zero-seam-tear architecture:

| Module | Responsibilities |
|---|---|
| `src/img.rs` | Flat contiguous `ImgRgb` / `ImgRgba` / `MaskF` buffers, `Layer` struct with `joint_pivots` (`shoulder/elbow/wrist`, `hip/knee`), `rayon`-parallel separable Gaussian blur & O(1)-per-pixel `f64` box filter, exact O(N) Felzenszwalb–Huttenlocher L2 EDT + Voronoi propagation, circular morphology, Union-Find connected components, CIELAB/HSV, and 8-connected Dijkstra geodesic BFS. |
| `src/coords.rs` | Pure-Rust Adobe PSD v1/v2 binary reader (Raw & RLE PackBits, `luni` Unicode layer names, `lsct`/`lsdk` group filtering), PIL-matched clamped 2-pass separable Lanczos3 upscaler, linear studio backdrop plane estimator, border flood-fill + enclosed pocket removal + linear color unmixing, exact letterbox inverse premultiplied bicubic warp (parallel across all coarse layers), and 2D FFT (`rustfft`) Sobel phase-correlation alignment. |
| `src/matting.rs` | `rayon`-parallel 3×3 RGB covariance Guided Image Filter (He et al. in `f64`), edge snapping with thin-structure adaptation & outer-silhouette locking, zero-black-bleed multi-scale normalized-convolution + Gauss-Seidel SOR harmonic occlusion inpainting, and visible-pixel locking. |
| `src/bezier.rs` | Uniform $C^1$ Catmull-Rom splines, tapered ribbon polygons, 4× supersampled polygon & rotated-ellipse rasterizers, rounded SDF Joint-Cap synthesizer (`u_start = -0.32 * r`) with 1D lateral shading profile & tapered contour lineart, tight RGBA cropping, and Porter-Duff compositing. |
| `src/factorize.rs` | `rayon`-parallel lossless-grade `base / shade / highlight / ink` sequential residual factorization (exact uint8 intermediate composites, 0/255 AA edge alpha bloat), exact telescoping Porter-Duff `enforce_partition_alpha`, and tight-ROI exact `unmix_over_under_canvas` with outer-silhouette anti-overshoot capping. |
| `src/head.rs` | Universal tilted head coordinate frame `(u, v)`, continuous back hair volume + wisps (with ~36 px opaque behind-wisp tuck and outer-AA fringe yield, zero horizontal tears), ears & **clean occlusion-completed `FC_skin` (dilated eye-socket `eyes_socket_dil` + dilated mouth `mouth_clean_dil` + `sigma=3.2` smooth skin inpainting yielding zero baked lower-eyelid arcs and zero baked smile lines)** + residual cheek blush + bangs cast shadow, lip-pigment-masked zero-cutout mouth + nose, tilted surgical eyes (sclera, inpainted iris + highlight, `v_lo_split = 0.34*eye_h` + `soft_lower_rim` lower lash, upper lash, crease), eyebrows, curved DP ink-seam bang strands & side locks, and 6D Lab/HSV/spatial K-means headwear clustering. |
| `src/limbs.rs` | Strict monotonic Z-order `BodyEmitter` with live `under_canvas` + `unmix_over_under_canvas` over emitted back hair; face-first clean skin tone sampling (`skin_rgb`); auto arm Z-order detection; 8-connected protruding garment petal/outline reclaim onto `topwear` over far-side arms; actual-emitted `bh_actual_m` arm-over-hair clamp + rim-barb color yield; harmonic nearest-boundary color-residual diffusion; **universal medial-axis limb silhouette smoothing + bare-skin silky cylindrical 2D anime skin shading field $C(s, \hat{u})$ with 5.5 px AO-clearance quadratic feather + zero-dot contour clipping + wrist-notch healing + auto-sampled ~1.6 px anime ink contour** (`smooth_and_ink_arm_occluded_edges`, auto-gated by per-slice skin chromaticity `R-G>=14, R-B>=14` so clothed sailor/bell sleeves keep 100% fabric folds); slit-free elbow/wrist/knee/ankle caps & compact armpit-bounded shoulder cap; universal disjoint/touching/crossed leg splitter; 3-panel front skirt + chest accent. |
| `src/psd_writer.rs` | Spec-compliant Adobe PSD binary writer (parallel RLE PackBits encoding, Pass-Through `lsct` hierarchical groups for `*_full.psd`, single `-1` transparency alpha channel with ZERO `-2` double-mask bug), PSD2Live 4.1.1 continuous-limb compactor (`handwear-r/l` with `joint_pivots: {shoulder, elbow, wrist}`, `legwear-r/l` with `joint_pivots: {hip, knee}`, continuous vertical `back hair` / `back hair_wisp-r/l` with zero horizontal cuts, `clean_lash_strip_pure_skin` face preservation, pivot-centered opaque deltoid cap, **Pass 5 single-largest-CC limb cleanup guaranteeing `CCs=1` / zero floating stray dots**), quantitative auditor, and 1:1 `manifest.json` writer. |
| `src/main.rs` | `clap` CLI running strict anatomical Z-order `BackHair (z=10) -> Body/Limbs (z=20..66) -> FrontHead (z=78..130)` so every cross-module semi-transparent boundary unmixes cleanly against exact emitted layers. |

---

## 2. Wall-Clock Runtime & Memory Benchmark (Rust vs Python)

Controlled end-to-end CLI benchmark (`--scale 2 --sublayers full --export-live2d-psd`, `1664×2496` unified canvas; Python baseline measured with `--skip-visuals`):

| Character | Python Wall-Clock (`neon_layercraft.py --skip-visuals`) | **Rust Wall-Clock (`neon-layercraft-rs.exe`)** | **End-to-End Speedup** | Rust Peak Working Set RAM | Rust Tight-Crop Layer Buffer RAM |
|---|---:|---:|---:|---:|---:|
| **`sakura_girl`** | `71.63 s` | **`7.00 s`** | **`10.23×` faster** | `~1,750 MB` | `30.8 MB` (201L) |
| **`dorothy_nostalgia`** | `97.65 s` | **`8.30 s`** | **`11.77×` faster** | `~1,835 MB` | `92.2 MB` (232L) |

### Stage-by-Stage Breakdown (`sakura_girl` / `dorothy_nostalgia`, `1664×2496`)

| Pipeline Stage | `sakura_girl` (Rust) | `dorothy_nostalgia` (Rust) |
|---|---:|---:|
| 1. Unified Workspace (2× Lanczos3 + PSD Read + Warp + Matte) | `0.97 s` | `1.04 s` |
| 2. Z-Ordered BackHair -> Body/Limbs -> FrontHead Decomposition | `5.44 s` | `6.97 s` |
| 3. Composite & Quantitative Audit | `0.28 s` | `0.46 s` |
| 4. Export `*_full.psd` + `*_live2d_ready.psd` + `manifest.json` | `0.24 s` | `0.45 s` |
| **Total End-to-End** | **`7.00 s`** | **`8.30 s`** |

---

## 3. Independent Disk PSD Round-Trip Fidelity & Schema Parity (`psd_tools` + `skimage`)

Every Rust-generated PSD was independently re-opened from disk via Python `psd_tools.PSDImage.open()`, re-composited bottom-to-top, checked for exact 1:1 schema parity, single-CC limb purity (`CCs=1`), and evaluated against the unified `1664×2496` reference sprite:

| Character & Output PSD | Leaf Layers | File Size | Double-Mask Bugs | Empty Leaves | Max Single Layer FG Share | **FG PSNR** *(gate ≥ 43.0 dB)* | **FG SSIM** *(gate ≥ 0.995)* | **FG MAE** *(gate ≤ 0.18)* | **FG ≤ 5/255** *(gate ≥ 99.0%)* | Limb CCs (`handwear-r/l`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|:---:|
| `bench_sakura_rs/sakura_girl_full.psd` | `201` | `12.35 MB` | **`0`** | **`0`** | `15.6%` | **`52.25 dB`** | **`0.99914`** | **`0.020`** | **`99.90%`** | — |
| `bench_sakura_rs/sakura_girl_live2d_ready.psd` | **`54`** | `6.58 MB` | **`0`** | **`0`** | `22.1%` | **`51.53 dB`** | **`0.99908`** | **`0.031`** | **`99.77%`** | **`1 / 1`** |
| `bench_dorothy_rs/dorothy_nostalgia_full.psd` | `232` | `22.75 MB` | **`0`** | **`0`** | `38.3%` | **`44.76 dB`** | **`0.99760`** | **`0.079`** | **`99.53%`** | — |
| `bench_dorothy_rs/dorothy_nostalgia_live2d_ready.psd` | **`52`** | `9.93 MB` | **`0`** | **`0`** | `38.3%` | **`44.47 dB`** | **`0.99754`** | **`0.084`** | **`99.50%`** | **`1 / 1`** |

### Continuous Multi-Bone Limb Schema & `joint_pivots` Parity

Both Rust `manifest.json` files emit exact 1:1 `live2d_layer_records` with continuous unbroken limbs & vertical back hair:
- **Continuous Arms (`handwear-r`, `handwear-l`)**: `pivot` = shoulder, `joint_pivots = {shoulder, elbow, wrist}` — silky 2D cylindrical anime skin synthesis on bare-skin occluded zones, smooth medial-axis silhouette, crisp ~1.6 px auto-sampled anime ink contour, `CCs=1` (zero floating dots/nubs), zero blotchy patches, full intact bell-sleeve ruffles & sailor sleeves.
- **Continuous Legs (`legwear-r`, `legwear-l`)**: `pivot` = hip, `joint_pivots = {hip, knee}` — `CCs=1`, zero knee step on straight & crossed legs.
- **Continuous Back Hair (`back hair`, `back hair_wisp-r`, `back hair_wisp-l`)**: zero horizontal `upper/mid/lower` tears.

### Per-Region Reconstruction Fidelity (Rust Internal Audit)

| Region | `sakura_girl` (PSNR / MAE / `≤5`) | `dorothy_nostalgia` (PSNR / MAE / `≤5`) |
|---|---|---|
| **Head** | `47.87 dB` / `0.063` / `99.64%` | `42.34 dB` / `0.147` / `99.08%` |
| **Torso_Skirt** | `78.42 dB` / `0.001` / `100.00%` | `68.35 dB` / `0.002` / `99.99%` |
| **Arms_Hands** | `55.15 dB` / `0.005` / `99.99%` | `35.52 dB` / `0.561` / `96.92%` |
| **Legs_Feet** | `73.13 dB` / `0.001` / `99.99%` | `72.80 dB` / `0.001` / `100.00%` |
| **Full_Body** | **`52.25 dB` / `0.020` / `99.90%`** | **`44.77 dB` / `0.080` / `99.54%`** |

---

## 4. CLI Usage & Output Paths

```powershell
# Sakura Girl
C:\Users\win\.gemini\antigravity\scratch\neon-layercraft\rust\target\release\neon-layercraft-rs.exe `
  --src C:\Users\win\.gemini\antigravity\scratch\live2d-pipeline\input\sakura_girl.png `
  --coarse-psd C:\Users\win\.gemini\antigravity\scratch\live2d-pipeline\output\sakura_girl\see_through\sakura_girl_refined.psd `
  --out-dir C:\Users\win\.gemini\antigravity\scratch\neon-layercraft\bench_sakura_rs `
  --scale 2 --sublayers full --export-live2d-psd

# Dorothy Nostalgia
C:\Users\win\.gemini\antigravity\scratch\neon-layercraft\rust\target\release\neon-layercraft-rs.exe `
  --src C:\Users\win\.gemini\antigravity\scratch\live2d-pipeline\input\dorothy_nostalgia.png `
  --coarse-psd C:\Users\win\.gemini\antigravity\scratch\live2d-pipeline\output\dorothy_nostalgia\see_through\dorothy_nostalgia_refined.psd `
  --out-dir C:\Users\win\.gemini\antigravity\scratch\neon-layercraft\bench_dorothy_rs `
  --scale 2 --sublayers full --export-live2d-psd
```

- **Sakura Outputs:** `C:\Users\win\.gemini\antigravity\scratch\neon-layercraft\bench_sakura_rs\` (`sakura_girl_full.psd`, `sakura_girl_live2d_ready.psd`, `manifest.json`)
- **Dorothy Outputs:** `C:\Users\win\.gemini\antigravity\scratch\neon-layercraft\bench_dorothy_rs\` (`dorothy_nostalgia_full.psd`, `dorothy_nostalgia_live2d_ready.psd`, `manifest.json`)

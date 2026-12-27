# Human Biomechanics, Facial Rigging & Full-Refactor Engineering Specification

> **Author:** `biomech-architect`  
> **Target Pipeline:** Neon-LayerCraft (`sakura_girl` front-facing sailor uniform & `dorothy_nostalgia` 3/4 tilted `-16°` high-slit dress, crossed legs) × PSD2Live `4.1.1`  
> **Mandate:** `99%+` static fidelity (`SSIM >= 0.995`, `FG PSNR >= 43.5 dB`, `>= 99.0% <= 5/255`), **zero visible face/expression artifacts**, and **true human-coordinated torso/limb biomechanics**.

---

## 1. Forensic Root-Cause Diagnosis (High-Res Visual + Code Evidence)

Every defect observed in `bench_{sakura,dorothy}/p2l_max/qa/qa_{expressions_gaze,motions_showcase,qa_neutral_compare}.png` maps directly to concrete PSD layer geometry, PSD2Live modifier behavior, or uncoordinated kinematic curves:

### 1.1 Face & Expression Root Causes

| # | Observed Bug | Forensic Root Cause (Exact File:Line & Layer Metrics) | Architectural Fix Owner |
|---|---|---|---|
| **F1** | **Dorothy `sleepy` leaks purple iris/lower-lid pixels** (`bench_dorothy/p2l_max/qa/qa_expressions_gaze.png` Panel 4) | 1. In `head_decomposer.py:1577-1595`, `v_lo_split = 0.16 * eye_h` is far too high, carving massive painterly lower-lid/iris-shadow blobs into `eyelash_lower-l` (`55×27 px`, `nz=323`, covering `79%` of `eyewhite-l`'s height `y=444..478`) and `eyelash_lower-r` (`46×29 px`, `nz=527`).<br>2. PSD2Live `eye/fitted` compresses `eyewhite` at `ParamEyeOpen=0` but **never fades `eyelash_lower` (`part="lower"`) to `opacity=0`**, leaving the purple lower-lid blob sitting directly beneath the closed lash!<br>3. `SAFE_NATIVE_EXPRESSIONS["sleepy"]` (`p2l_max_rigger.py:100-101`) applied `ParamEyeL/RForm = -0.35` on top of `EyeOpen = 0.0`, warping the tilted 3/4 upper lash arc away from the collapsed sclera seam so a 1–2 px sliver of `irides`/`eyewhite` peeks out. | `@face-psd-refactor` (clean lower lash & bake non-sclera lid shade onto `face`) + `@rig-refactor` (`keyform_apply` hard `opacity=0.0` seal at `EyeOpen=0.0`) + `biomechanics.py` (`EyeForm=0.0` in `sleepy`) |
| **F2** | **Sakura `sleepy` shows a ghost lower-lid double line** (`bench_sakura/p2l_max/qa/qa_expressions_gaze.png` Panel 4) | `eyelash_lower-l` (`53×20 px`, `nz=138`) and `eyelash_lower-r` (`13×11 px`, `nz=35`) remain at `opacity=1.0` below the dropped upper lash when `ParamEyeL/ROpen == 0.0`, rendering a dark ghost line parallel to the closed eye. | `@face-psd-refactor` (strict dark-rim lower lash only) + `@rig-refactor` (`keyform_apply` `opacity=0.0` on `eyelash_lower`, `eyewhite`, `irides`, `irides_highlight` at `EyeOpen=0.0`) |
| **F3** | **Dorothy `surprised` open mouth shows a hard rectangular skin-cut artifact** (`bench_dorothy/p2l_max/qa/qa_expressions_gaze.png` Panel 7) | 1. In `head_decomposer.py:1265-1315`, `_unmix_over_under(..., allow_alpha_boost=True, boost_band_px=2)` bakes opaque face-skin margin pixels into `MT_upper_lip` / `MT_lower_lip_shade` (merged into `mouth`, `48×17 px`).<br>2. When `ParamMouthOpenY=0.65, ParamO=0.45` stretches `ArtMeshMouth`, those baked opaque skin-margin pixels shear away from `FC_skin`'s chin shading gradient as a hard rectangular cutout.<br>3. `mouthOutline=True` synthesizes thick cartoonish pinkish-red `ArtMouthLip_*_0/1` outlines that clash with Dorothy's delicate painterly lip rendering. | `@face-psd-refactor` (strip opaque skin margin from `mouth`, keep pure soft-feathered lip stroke/pigment + smoothly inpaint `FC_skin` under mouth) + `@rig-refactor` (soften `ArtMouthLip` opacity/outline on painterly faces) + `biomechanics.py` (calibrated `surprised` vowel mix) |
| **F4** | **`smile` barely differs from `Neutral`** (Panels 1 vs 2 on both Sakura & Dorothy) | `p2l_max_rigger.py:42-63` used timid values: `ParamEyeL/RSmile=0.22`, `ParamMouthForm=0.45`, `ParamMouthOpenY=0.0`, `ParamMouthCornerL/R=0.0`, `ParamCheek=0.55`. Net mouth deflection was ~1 px. | `biomechanics.py` (`ParamMouthForm=0.92`, `ParamMouthCornerL/R=0.72`, `ParamMouthOpenY=0.14..0.18`, `ParamEyeL/RSmile=0.60`, `ParamEyeL/ROpen=0.94`, `ParamBrowLY/RY=0.45`, `ParamCheek=0.85`) |
| **F5** | **`angry` looks droopy/sleepy instead of crisp/expressive** (Panel 3 on both Sakura & Dorothy) | `brow/fitted` enables **`brow.lid-coupling`**, which mechanically pushes the upper eyelid **DOWN** whenever `ParamBrowLY/RY < 0` and `ParamBrowL/RForm < 0`. Setting `ParamEyeL/ROpen = 1.05` (only `+5%` of max `2.0`) failed to counteract lid-coupling, drooping the upper lids halfway over the pupils! | `biomechanics.py` (counteract lid-coupling with `ParamEyeL/ROpen = 1.26..1.30`, pull brows inward via `ParamBrowLX/RX = -0.35`, sharp `ParamBrowLAngle/RAngle = -0.95`, `ParamEyeL/RForm = +0.35`, firm pout `ParamMouthForm = -0.88`, `ParamMouthCornerL/R = -0.65`, `ParamMouthShrug = 0.40`) |
| **F6** | **`gloom` uncalibrated** | `SAFE_NATIVE_EXPRESSIONS` omitted `gloom`, leaving PSD2Live's default expression which can collide with eye/lid curves. | `biomechanics.py` (full 7th calibrated preset: `ParamGloom=0.88`, clean downcast gaze, soft half-lid `EyeOpen=0.78`, `EyeForm=-0.12`, sad brow tilt, `MouthForm=-0.62`) |

### 1.2 Torso & Limb Biomechanics Root Causes

| # | Observed Bug | Forensic Root Cause (Exact File:Line & Curves) | Architectural Fix Owner |
|---|---|---|---|
| **B1** | **Sakura `Cheer` exposes translucent white underarm blobs while torso stays rigidly vertical** (`bench_sakura/p2l_max/qa/qa_motions_showcase.png` Panel 8) | 1. `_extend_upper_arm_behind_torso()` (`engine/psd_exporter.py:483-582`) painted a giant `thick = sh_rad * 1.95` (~140 px) Gaussian-blurred translucent lobe extending `72..118 px` **inward and downward** (`target_y = sh_cy + 0.08 * arm_h`) inside `torso_safe`. When `Cheer` rotates `arm_upper_r/l` upward by `+72°`, that large lever-arm lobe swings **down and out** beneath the armpits as two translucent white blobs!<br>2. Built-in `Cheer` left `ParamSkelUpperBody=0`, `ParamSkelLowerBody=0`, `ParamBodyAngleX/Z=0` while `ParamSkelCrouch`/`ParamSkelHop` were unbound -> frozen mannequin torso. | `@face-psd-refactor` (replace downward lobe with a **pivot-centered opaque circular deltoid cap** strictly around `P_sh`) + `biomechanics.py` (full-body dynamic `Cheer` with anticipation dip, upward thoracic lift, breath expansion, and safe `<=58°` arm arc) |
| **B2** | **Sakura `Wave` bends like a stiff zig-zag without clavicle/ribcage coupling or forearm→wrist phase lag** (Panels 3–4) | Built-in `Wave` pushed `ParamArmRB = +106.8°` (folding the wide sailor sleeve into a sharp origami crease!), had `ParamBodyAngleZ = 1.2°` (invisible), zero `ParamSkelUpperBody` counter-lean, zero `ParamBreath` clavicle lift, and near-synchronous joint peaks. | `biomechanics.py` (`Wave` with `0ms` torso/clavicle -> `+70ms` upper arm -> `+140ms` forearm -> `+210ms` wrist phase lag, ribcage counter-lean, breath lift, off-arm counterbalance, safe `ArmRB <= 68°` ceiling) + `@rig-refactor` (smooth `blendWidth` & `motion_put`) |
| **B3** | **Sakura `Crouch` bows knees outward like a frog with a stiff upright torso; Dorothy `Crouch` barely moves** (Panel 5) | 1. `_build_crouch_weightshift_edits()` (`p2l_max_rigger.py:1302-1350`) drove symmetric `ParamLegRA = +8.2°, ParamLegLA = +8.2°` (mirrored bones -> both thighs abduct OUTWARD `< >`) and `ParamLegRB = -13.7°, ParamLegLB = -13.7°` (both shins angle INWARD `> <`) = literal frog-leg diamond!<br>2. On Dorothy, `leg_scale=0.50` shrank leg angles to `+5°` with tiny torso movement -> looks frozen. | `biomechanics.py` (true 2D **hip-hinge crouch**: strong `ParamBodyAngleY = -9.5` + `ParamBodyLean = -7.0` + vestibular counter-pitch `ParamAngleY = +8.5` + aligned/parallel subtle knee softening `<= 3.0°` + ankle compensation + sweeping arm counterbalance + chest breath!) |
| **B4** | **`WeightShift` shears sideways without human contrapposto** (Panels 6–7) | `p2l_max_rigger.py:1352-1402` applied `ParamBodyAngleZ` and `ParamSkelUpperBody` in the **same** direction (no S-curve spine!), drove both legs outward symmetrically, and used a flat 5-point triangle with zero phase lag. | `biomechanics.py` (exact **contrapposto** law: `θ_c = -0.55 * θ_p`, `θ_h = -0.75 * θ_c`, stance-leg lock vs unweighted-leg knee softening, staggered `+80ms / +140ms / +210ms` phase lag) |
| **B5** | **Dorothy `Cheer` twists her forearm thin & pinches her 3/4 sleeve** (`bench_dorothy/p2l_max/qa/qa_motions_showcase.png` Panel 8) | Built-in `Cheer` drove Dorothy's thin 3/4 foreshortened arms to `ParamArmRA = +71.8°` and `ParamArmLB = +75.5°` with narrow default skinning `blendWidth`. | `biomechanics.py` (`style="gentle"` 3/4 angular ceilings: `ArmRA <= 44°`, `ArmLA <= 38°`, `ArmRB <= 54°`, `ArmLB <= 48°`) + `@rig-refactor` (wider `blendWidth` on limb bones + soft joint caps) |

---

## 2. Specification for `@face-psd-refactor` (99.5%+ Static Fidelity & Clean Anatomy)

Target files: `engine/{coords,matting,bezier,factorize,head_decomposer,limbs_decomposer,psd_exporter}.py`, `neon_layercraft.py`.

### 2.1 Static Fidelity Gate (Both `*_full.psd` and `*_live2d_ready.psd`)
- **Full-body:** `SSIM >= 0.995`, `FG PSNR >= 43.5 dB` (stretch `>= 44.5 dB`), `FG MAE <= 0.15 / 255`, `FG pixels <= 5/255 >= 99.0%`.
- **Per-region:** ALL 4 anatomical regions (`Head`, `Torso_Skirt`, `Arms_Hands`, `Legs_Feet`) `>= 41.0 dB` (fix Sakura's `Arms_Hands` `35.80 dB` & `Torso_Skirt` `37.49 dB` seam hotspots via tight edge snapping + cross-module `enforce_partition_alpha`).
- **Anti-cheat invariant:** Max single-layer FG share `<= 50%`, `0` empty leaves, `0` `USER_LAYER_MASK` double-alpha bugs.

### 2.2 Zero-Leak Eye Layer Geometry (`head_decomposer.py` & `psd_exporter.py`)
1. **Fix `v_lo_split` in `head_decomposer.py:1577`:**
   - Current `v_lo_split = 0.16 * eye_h` captures almost the entire lower half of painterly eyes.
   - Raise lower-lash threshold to `v_lo_split = 0.34 * eye_h` (strictly bottom 16% of eye height, near `ew_v_max`), AND require dark ink luminance (`orig_lum < skin_lum * 0.72`) for any pixel assigned to `EYE_{side}_lower_lash`.
   - Any warm/pastel/purple lower-lid skin-shadow pixels outside sclera (`sc_local <= 2`) MUST be baked losslessly (`0.000 dB` static change) onto `face` (`FC_skin`) in `build_live2d_compact_layers()`.
2. **Keep `eyelash-r` / `eyelash-l` as clean dark upper-lash arcs:**
   - Continue baking `EYE_*_crease` (`100%` non-sclera) and warm eyelid skin hoods directly onto `face` (preserving `0.000 dB` static PSNR).
   - For `eyelash_lower-r/l`: if remaining pixels after baking non-sclera skin/shadow onto `face` have `< 20` dark ink pixels OR height `> 0.35 * eyewhite_h` with predominantly soft semi-transparent painterly shadow (`median_alpha < 0.45`), bake those soft shadow pixels directly onto `face` (or `eyewhite` bottom edge strictly inside `eyewhite` mask so `eyewhite` collapse hides them automatically!) and **drop** the floating `eyelash_lower` leaf in `*_live2d_ready.psd`!
   - Keep `eyewhite-r/l`, `irides-r/l`, `irides_highlight-r/l`, and `eyelash-r/l` razor-sharp with trailing `-r` / `-l` suffixes.

### 2.3 Zero-Cutout Mouth Layer Geometry (`head_decomposer.py` & `psd_exporter.py`)
1. **Eliminate the baked rectangular skin box on `mouth` (`head_decomposer.py:1265-1325`):**
   - Do **NOT** use `allow_alpha_boost=True, boost_band_px=2` blindly on `MT_upper_lip` / `MT_lower_lip_shade` — that copies a rectangular halo of face skin into the `mouth` mesh!
   - Instead, compute `lip_diff = ||orig_rgb - under_face_rgb||_2` and weight mouth alpha smoothly by `clip((lip_diff - 6.0) / 18.0, 0, 1)` merged with dark lip-line luminance (`orig_lum < skin_lum - 14.0`), with a soft `1.2 px` Gaussian feather on the outer boundary. Any pure skin pixels outside the actual lip stroke stay on `FC_skin` (`0.000 dB` static loss!).
2. **Smooth `FC_skin` under-mouth inpainting:**
   - Ensure `FC_skin` behind `MT_*` is cleanly inpainted using the surrounding chin/philtrum skin gradient (median-seeded Telea + `sigma=2.5` smooth blend strictly inside `mouth_mask`), so when `ParamMouthOpenY > 0` expands `ArtMeshMouth`, the revealed chin skin underneath is seamless with zero dark horizontal scar or rectangular tone jump!
3. **Closed-mouth merging:**
   - Keep closed-mouth source art (`cavity_h < 20px`) merged into a single clean `mouth` layer in `*_live2d_ready.psd` (with `MT_cavity` omitted or strictly inside the opaque lip core so zero static error occurs).

### 2.4 Pivot-Centered Opaque Shoulder Cap (Fixes Sakura `Cheer` Underarm Blobs!)
Replace `_extend_upper_arm_behind_torso()` (`engine/psd_exporter.py:483-582`) with strict **revolute-joint geometry**:
1. Let `P_sh = (x_sh, y_sh)` be the exact anatomical shoulder pivot from `manifest.json` (or upper-20% arm centerline), and let `W_sleeve` be the local upper-arm width at the shoulder (`45..95 px`).
2. **Maximum safe cap radius:** `R_cap = 0.52 * W_sleeve` (strictly `<= 52 px`, NEVER `sh_rad * 1.95`!).
3. **Zero downward armpit protrusion:** The extension mask MUST be a **single compact circle centered at `(x_sh + inward_sign * 0.28 * W_sleeve, y_sh)` of radius `R_cap`**, strictly clipped BOTH to:
   - `torso_safe` (eroded `topwear` opaque mask, `erode >= 9 px` -> guaranteed `0.000 dB` static delta), AND
   - `y <= y_sh + 0.48 * W_sleeve` (HARD horizontal floor — ZERO pixels below the armpit crease!).
4. **NO translucent Gaussian halo:** Make the cap interior **100% opaque (`alpha = 255`)** inside `torso_safe`, with a crisp `1.2 px` anti-aliased edge (NOT `GaussianBlur(..., 2.5) * torso_safe_soft` which created ghostly semi-transparent white clouds!).
5. **Exact elbow/knee rounded joint caps:** Keep `handwear_forearm-r/l`, `legwear_thigh-r/l`, `legwear_calf-r/l` overlapping at their exact `manifest.json` joint pivots with opaque rounded caps of radius `0.48 * local_limb_width` (strictly hidden under the upper segment at rest -> `0.000 dB` static loss, zero elbow/knee crack during bend!).

---

## 3. Specification for `@rig-refactor` (PSD2Live 4.1.1 Rigging & Integration)

Target files: `engine/p2l_max_rigger.py`, `run_p2l_max.py`.

### 3.1 Verified 4-Step Initialization & Classification
Keep the empirically proven zero-loss sequence inside an isolated temp `--store`:
1. `project_import_psd(modifiers="empty")`
2. Atomic `workspace_apply_edits` batch of `layer_classify(role, side, part)` using `manifest.json` (`face_detail/blush`, `face_detail/shadow`, `bottomwear/skirt`, `topwear`, `irides/highlight`, `eyelash`, etc.).
3. `rig_generate(preset_group="none")` -> assert `pending_classifications == []`.
4. `modifier_initialize(modifiers="custom", preset=...)`:
   - Front-facing (`standard`, Sakura): `headStrength=0.65, bodyStrength=0.75, mouthOutline=True`
   - 3/4 painterly (`gentle`, Dorothy): `headStrength=0.42, bodyStrength=0.58, mouthOutline=False` *(OR keep `mouthOutline=True` and scale `ArtMouthLip_*` opacity to `0.30` via `keyform_apply` — testing `mouthOutline=False` on Dorothy eliminates the harsh cartoon red oval completely while `mouth/fitted` still smoothly opens the painterly lip!)*

### 3.2 Hard Zero-Leak Closed-Eye Seal (`keyform_apply`)
Right after `modifier_initialize` and `layerId -> ArtMesh*` discovery, apply a **mathematically airtight closed-eye opacity seal** via PSD2Live 4.1.1's `keyform_apply(op="multi_key")` (verified in MCP schema):
```python
# For each side ("L", "R"):
# targets = all meshes for eyewhite-{s}, irides-{s}, irides_highlight-{s}, and any eyelash_lower-{s}
# 1. Force opacity = 0.0 at ParamEye{side}Open = 0.0 (zero iris/sclera/lower-lid leak EVER!)
# 2. Hold full opacity = 1.0 from ParamEye{side}Open = 0.16 .. 2.0 (crisp, instant seal on close!)
changes = [
    {
        "op": "multi_key",
        "targets": [f"mesh:{m}" for m in eye_interior_meshes_L],
        "keys": [{"ParamEyeLOpen": 0.0}],
        "opacity": 0.0,
    },
    {
        "op": "multi_key",
        "targets": [f"mesh:{m}" for m in eye_interior_meshes_L],
        "keys": [{"ParamEyeLOpen": 0.16}, {"ParamEyeLOpen": 1.0}],
        "opacity": 1.0,
    },
    # Repeat identically for side R with ParamEyeROpen!
]
```
> **Verification rule:** In `keyform_apply`, if a target mesh is not yet bound to `ParamEyeLOpen` (e.g., `eyelash_lower-l`), call `{"op": "seed", "target": ..., "key": {"ParamEyeLOpen": 0.0}}` + `{"op": "seed", "target": ..., "key": {"ParamEyeLOpen": 0.16}}` + `{"op": "seed", "target": ..., "key": {"ParamEyeLOpen": 1.0}}` before `multi_key`, and confirm via WebGL screenshot at `ParamEyeLOpen=0.0, ParamEyeROpen=0.0` that ZERO iris/sclera/lower-lid pixels remain!

### 3.3 Skeleton Joint Calibration, `blendWidth` & Safe Joint Limits
In `skeleton_patch` / `skeleton_bone` (BEFORE `motion_put` and followed by re-baking any stale simulations!):
1. **Exact Joint Alignment:** Align shoulder, elbow, wrist, knee, and ankle joints to `manifest.json` pivots (on 3/4 `gentle` characters like Dorothy, tuck `arm_upper_r/l` shoulder `head` `10..14 px` inward toward chest midline so rotation happens inside the torso pocket).
2. **Smooth Skinning `blendWidth` & Joint Limits:** Set generous `blendWidth` so sleeves/limbs deform as smooth organic curves rather than sharp paper kinks:
   - `arm_upper_l/r`: `blendWidth = 75.0` (standard) / `65.0` (gentle), `minAngle = -35.0`, `maxAngle = 72.0` (standard) / `52.0` (gentle)
   - `arm_fore_l/r`: `blendWidth = 70.0` (standard) / `60.0` (gentle), `minAngle = -45.0`, `maxAngle = 78.0` (standard) / `60.0` (gentle)
   - `hand_l/r`: `blendWidth = 40.0`, `minAngle = -35.0`, `maxAngle = 35.0`
   - `leg_upper_l/r`: `blendWidth = 85.0`, `minAngle = -20.0`, `maxAngle = 25.0`
   - `leg_lower_l/r`: `blendWidth = 80.0`, `minAngle = -35.0`, `maxAngle = 20.0`
   - `foot_l/r`: `blendWidth = 40.0`, `minAngle = -25.0`, `maxAngle = 25.0`
   - `upper_body`: `blendWidth = 110.0`, `minAngle = -18.0`, `maxAngle = 18.0`
   - `lower_body`: `blendWidth = 100.0`, `minAngle = -15.0`, `maxAngle = 15.0`
3. **Note on `skeleton_bone` safety:** Do **NOT** pass `flex=True` (known 4.1.1 bug that drops `m49..m51` simulations). Update joint limits & `blendWidth` cleanly via `skeleton_patch` (`kind: "set_limits"` / `kind: "set_blend_width"` or `skeleton_bone` without `flex`) and immediately verify `workspace_inspect(scope="simulations")` shows all simulations active (re-baking any `bake_stale=True` sim!).

### 3.4 Integrating `engine/biomechanics.py` into `p2l_max_rigger.py`
1. Query `workspace_inspect(scope="parameters", limit=300)` to extract:
   - `available_params: set[str]`
   - `param_ranges: dict[str, tuple[float, float, float]]` mapping `param_id -> (min, default, max)`
2. Call `build_expression_put_specs(available_params, param_ranges, style=gaze_mode)` and write ALL 7 expressions (`smile`, `angry`, `sleepy`, `sad`, `shy`, `surprised`, `gloom`) via `expression_put`. Also pass `build_webgl_expression_overrides(available_params, param_ranges, style=gaze_mode)` into `index.html`'s `SAFE_EXPR_OVERRIDES`!
3. Call `build_biomech_clips(available_params, param_ranges, style=gaze_mode, head_tilt_deg=head_tilt_deg)` (where `head_tilt_deg` is `0.0` for Sakura and `-16.0` for Dorothy, read from `manifest.json` or auto-detected!).
4. For each generated clip (`Idle`, `IdleCute`, `Wave`, `Crouch`, `WeightShift`, `Cheer`, `Sway`, `HeadTilt`):
   - Match the existing builtin clip's `id` from `motion_list` (so we **replace** the robotic builtin clip cleanly with the same ID & name, avoiding duplicate names!).
   - Call `motion_put(clip={**clip_spec, "id": existing_id})`.
   - Call `motion_close_loop(id=existing_id)` on looping clips (`Idle`, `IdleCute`, `Sway`, `WeightShift`).
   - Run `motion_bake_physics` on `Wave` (`Wave_BakedPhysics`) for secondary hair/skirt physics validation.
5. **WebGL `window.__p2l` Deterministic Temporal Hook (for `@qa-director` Gate 3 6-frame filmstrips!):**
   - Expose `seekClipTime(name, seconds)` and `getParamValues()` on `window.__p2l`:
     - `seekClipTime(name, sec)`: pauses `autoTick`, starts clip `name` at `t=0`, steps `player.update(1/60)` deterministically for `round(sec * 60)` steps (so live XPBD hair/skirt simulation AND motion curves advance cleanly to exact timestamp `sec`!), then calls `player.draw()`.
     - `getParamValues()`: returns `{paramId: currentValue}` dict via `player.parameters` + `player.parameterValues()` so `@qa-director` can run automated biomechanical sign/lag assertions directly on the live WebGL runtime!
   - Also keep `stepControl` from fighting custom `Idle` curves: when `activeClipLabel === "idle"` or `"idlecute"`, apply ONLY the interactive pointer gaze delta (`curX`, `curY`) rather than overwriting `ParamBodyAngleX/Y/Z` and `ParamBreath` with a separate hardcoded JS sine wave!

---

## 4. Real Human Biomechanics Mathematical Formulation (`engine/biomechanics.py`)

All equations below are implemented in pure Python (`math` only, zero heavy deps) in `engine/biomechanics.py`, evaluated smoothly at `fps = 30` (sampled densely with exact $C^2$ cubic/Hermite/Fourier-composite curves) and strictly clamped to both `param_ranges` and anatomically safe 2D ceilings.

### 4.1 Coordinate & Sign Conventions (Empirically Verified on PSD2Live 4.1.1)
- **`ParamArmRA` / `ParamArmLA`**: `+` elevates arm **outward & upward** away from torso; `-` adducts inward toward chest.
- **`ParamArmRB` / `ParamArmLB`**: `+` flexes elbow **upward/inward** (raising forearm toward head); `-` extends outward.
- **`ParamHandR` / `ParamHandL`**: `+` flexes wrist inward/upward; `-` extends wrist outward.
- **`ParamLegRA` / `ParamLegLA`**: `+` abducts thigh **outward** (mirrored directions: `leg_upper_r` `dir=+1`, `leg_upper_l` `dir=-1`); `-` adducts inward.
- **`ParamLegRB` / `ParamLegLB`**: `-` bends shin inward toward midline; `+` swings shin outward.
- **`ParamSkelLowerBody` (`θ_p`) & `ParamSkelUpperBody` (`θ_c`)**: Share waist root pivot; `upper_body` points UP (`-Y`), `lower_body` points DOWN (`+Y`). Opposite signs (`sign(θ_c) = -sign(θ_p)`) produce a true **S-curve contrapposto** rather than a stiff C-tilt!
- **`ParamBodyAngleX`**: `+` shifts/turns torso right (viewer right / character left), `-` left.
- **`ParamBodyAngleY`**: `-` pitches torso **forward/downward** (hip-hinge crouch), `+` lifts chest upward.
- **`ParamBodyAngleZ`**: tilts upper torso laterally; **`ParamAngleZ`** rolls head laterally (vestibular stabilization requires `sign(ParamAngleZ) = -sign(ParamBodyAngleZ)`!).

### 4.2 Contrapposto Coupling Law (`WeightShift`, `Sway`, `Idle`, `IdleCute`)
Given a periodic $C^2$ normalized lateral weight-transfer wave $s(t) \in [-1, +1]$ (period $T$, where $s > 0$ = weight onto Left leg / viewer-right):
$$\begin{aligned}
x_p(t) &= A_{bx} \cdot s(t) && (\text{ParamBodyAngleX}) \\
\theta_p(t) &= A_{lb} \cdot s(t) && (\text{ParamSkelLowerBody, pelvis tilt}) \\
\theta_c(t) &= -0.55 \cdot \theta_p(t - \tau_{\text{thorax}}) && (\text{ParamSkelUpperBody, opposing ribcage S-curve, } \tau_{\text{thorax}} = 80\,\text{ms}) \\
\beta_z(t) &= -A_{bz} \cdot s(t - \tau_{\text{thorax}}) && (\text{ParamBodyAngleZ, shoulder line opposes pelvis}) \\
\theta_h(t) &= -0.75 \cdot \beta_z(t - \tau_{\text{head}}) && (\text{ParamAngleZ, vestibular horizon stabilization, } \tau_{\text{head}} = 140\,\text{ms}) \\
y_p(t) &= -A_{by} \cdot s(t)^2 && (\text{ParamBodyAngleY, subtle gravity dip at lateral extremes})
\end{aligned}$$
- **Asymmetric Leg Grounding (Zero Frog-Bow):** Let $u_R(t) = \max(0, s(t))$ (right leg unweighted) and $u_L(t) = \max(0, -s(t))$ (left leg unweighted):
  - Unweighted leg softens gently: $\text{LegA}_{\text{free}} = +A_{\text{knee}} u(t)$, $\text{LegB}_{\text{free}} = -1.7 A_{\text{knee}} u(t)$, $\text{Foot}_{\text{free}} = +0.7 A_{\text{knee}} u(t)$ with $A_{\text{knee}} \le 4.2^\circ$ (`standard`) / $2.2^\circ$ (`gentle`).
  - Stance leg remains anchored ($\le 0.8^\circ$).
- **Arm Counter-Balance with Kinematic Lag:** Free-side arm drifts gently outward ($+11^\circ$ standard / $+6.5^\circ$ gentle) with forearm lag $+140\,\text{ms}$ and wrist lag $+210\,\text{ms}$; stance-side arm relaxes inward ($-2.8^\circ$).

### 4.3 Clavicle–Torso–Arm–Wrist Kinematic Chain & Phase Lag (`Wave`, `Cheer`, `IdleCute`, `Sway`)
For any primary arm-elevation drive $e(t) \in [0, 1]$ and wave oscillation $w(t) \in [-1, +1]$:
- **Strict Hierarchical Phase Lag:**
  - Torso / clavicle / ribcage lift: $\tau_0 = 0\,\text{ms}$
  - Upper arm (`ParamArmRA/LA`): $\tau_1 = +70\,\text{ms}$
  - Forearm (`ParamArmRB/LB`): $\tau_2 = +140\,\text{ms}$
  - Wrist / hand (`ParamHandR/L`): $\tau_3 = +210\,\text{ms}$
- **Clavicle–Ribcage Coupling:** Raising the right arm elevates the right clavicle and leans the ribcage slightly away (`ParamBodyAngleZ += +4.2 * e(t)`, `ParamSkelUpperBody += +3.4 * e(t)`, `ParamSkelLowerBody -= 2.0 * e(t)`, `ParamBreath = 0.25 + 0.65 * e(t)`).
- **Anticipation → Action → Micro-Overshoot → Settle Envelope:** Smooth $C^2$ quintic/Hermite envelope $E(t)$ featuring a `-6%` anticipation dip (`0..10%` of clip), brisk rise with `+4%` damped overshoot, oscillatory plateau, and soft elastic settle to exact `0.0`.
- **Anatomically Safe 2D Angular Ceilings:**

| Parameter | `standard` (Sakura, front-facing) | `gentle` (Dorothy, 3/4 `-16°` tilted) | Reason |
|---|---:|---:|---|
| `ParamArmRA` | `[-12°, +70°]` | `[-10°, +68°]` | Shoulder carries the primary sweep into ONE continuous curve (`~169°` world)! |
| `ParamArmLA` | `[-12°, +70°]` | `[-10°, +44°]` | Graceful counterbalance (`+18°` Wave, `+36°` Cheer) protecting 3/4 sheer sleeve |
| `ParamArmRB` | `[-24°, +40°]` | `[-18°, +22°]` | **Zero-crease elbow cap!** With `+19.7°` rest `drawnBend` on Dorothy, keeping `ArmRB <= 22°` keeps DQS inner-edge compression `< 13%` -> ZERO elbow crease! |
| `ParamArmLB` | `[-24°, +40°]` | `[-18°, +22°]` | Silky continuous curve, zero pinch |
| `ParamHandR/L` | `[-26°, +24°]` | `[-22°, +18°]` | Natural ballerina wrist drape (`-9°..-4°` baseline) + lively `+210ms` wave |
| `ParamLegRA/LA` | `[-5°, +4.5°]` | `[-3°, +2.8°]` | **Eliminates frog-leg outward bow & crossed-leg clip!** |
| `ParamLegRB/LB` | `[-8°, +4°]` | `[-5°, +3°]` | Subtle natural knee flexion |
| `ParamSkelUpperBody` | `[-10°, +10°]` | `[-6.5°, +6.5°]` | Organic thoracic contrapposto |
| `ParamSkelLowerBody` | `[-9°, +9°]` | `[-6.0°, +6.0°]` | Organic pelvic counter-tilt |

### 4.4 True Human Hip-Hinge Crouch (`Crouch`)
Let $c(t) \in [0, 1]$ be the anticipation-dipped, overshoot-settled crouch depth envelope:
- **Forward Torso Hip-Hinge:** `ParamBodyAngleY = -9.5 * c(t)` (`-8.2` gentle), `ParamBodyLean = -7.0 * c(t)` (`-5.5` gentle), `ParamSkelCrouch = 0.62 * c(t)` (`0.42` gentle, if bound).
- **Vestibular Head Horizon Lock:** `ParamAngleY = +8.5 * c(t - 0.06)` (`+7.0` gentle) — strictly opposite sign to `ParamBodyAngleY` so eyes stay level on the viewer!
- **Non-Frog Knee Alignment:** `ParamLegRA/LA <= +2.8°` (standard) / `+1.8°..+2.5°` asymmetric curtsy (gentle), `ParamLegRB/LB = -5.0° * c(t)` (`-3.5°` gentle), `ParamFootR/L = +2.2° * c(t)` (planted soles!).
- **Spine & Arm Counterbalance:** Gentle `ParamSkelLowerBody` / `ParamSkelUpperBody` counter-flexion, arms sweep softly outward (`+14°`, forearm `-18°` at `+140ms`, wrist `+10°` at `+210ms`), chest exhales on descent (`ParamBreath: 0.70 -> 0.15 -> 0.80`).

### 4.5 Living Physiological Idle (`Idle`, `12.0s` Seamless Loop)
- **Multi-Harmonic Breathing:** $b(t) = 0.50 + 0.36\sin(2\pi \cdot 3 t / 12) + 0.08\sin(2\pi \cdot 6 t / 12 - 0.4) + 0.05\cos(2\pi t / 12)$ (3 breaths / 12s, exact loop!).
- **Coupled Clavicle/Chest/Arm Drift:** `ParamBodyAngleY` (`±1.2°`), `ParamArmRA/LA` (`±1.8°` at `+70ms`), `ParamArmRB/LB` (`±1.2°` at `+140ms`), `ParamHandR/L` (`±1.0°` at `+210ms`).
- **Micro-Contrapposto Sway:** Slow `12s` cycle (`±2.4°` `ParamSkelLowerBody`, opposing `-1.32°` `ParamSkelUpperBody`, opposing `ParamBodyAngleZ`, stabilized `ParamAngleZ`).
- **Fixation-Plateau Eye Saccades & Natural Asymmetric Blinks:** 3 realistic blinks (`70ms` fast close -> `35ms` hold at `0.0` -> `150ms` smooth open, including one natural double-blink at `10.2s` / `10.65s`), guaranteeing `min(ParamEyeL/ROpen) == 0.0` and zero robotic constant-velocity eye wandering.

---

## 5. Calibrated 7-Expression Matrix (`build_expressive_presets`)

All 7 expressions (`smile`, `angry`, `sleepy`, `sad`, `shy`, `surprised`, `gloom`) are strictly clamped to `param_ranges` and calibrated for zero eye/mouth artifacts:

| Expression | Key Visual Signature | Critical Bug-Prevention Constraint |
|---|---|---|
| `smile` | Unmistakably joyful open smile (`MouthForm=1.0`, `CornerL/R=0.85`, `MouthOpenY=0.42`/`0.28`, `ParamA=0.28`/`0.18`), strong happy eye-lift (`EyeSmile=0.92`/`0.78`, `EyeOpen=0.96`), lifted brows (`BrowY=+0.30`), rosy blush (`Cheek=1.0`). | `EyeSquint=0.0` so iris stays crisp; clearly cheerful vs Neutral! |
| `angry` | Sharp furrowed V-brows (`BrowAngle=-1.0`, `BrowForm=-0.28`, `BrowX=-0.35`, `BrowY=-0.05`), **crisp wide eyes (`EyeOpen=1.28`/`1.26`, `EyeForm=0.0`)**, fierce open pout (`MouthForm=-0.95`, `Corner=-0.75`, `MouthOpenY=0.22`/`0.18`, `Shrug=0.45`). | Balanced `EyeOpen=1.26..1.28` + `BrowY=-0.05` (with `brow.lid-coupling` disabled) gives fierce V-brows with clean breathing room above crisp wide eyes! |
| `sleepy` | Serene clean closed lashes (`EyeOpen=0.0` MULTIPLY + WebGL override `0.0`), soft relaxed brows (`BrowY=-0.22`, `BrowAngle=+0.22`), gentle neutral-relaxed mouth (`MouthForm=-0.08`). | **`EyeForm=0.0, EyeSmile=0.0, EyeSquint=0.0`** + `keyform_apply` `opacity=0.0` seal -> **0 leaked iris/sclera/lower-lid pixels!** |
| `sad` | Empathetic upturned inner brows (`BrowAngle=+0.82`, `BrowForm=+0.55`, `BrowY=-0.32`), glossy downcast gaze (`EyeBallY=-0.38`, `EyeOpen=0.88`, `EyeForm=-0.18`), downturned mouth (`MouthForm=-0.78`, `Corner=-0.55`). | `EyeSquint=0.0`, `EyeOpen >= 0.85` -> zero lid crunch. |
| `shy` | Deep rosy blush (`Cheek=1.0`), bashful slight smile (`MouthForm=0.48`, `MouthPuckerWiden=-0.20`), sideways-downward shy gaze (`EyeBallX=0.35`, `EyeBallY=-0.32`), gentle warm brows (`BrowAngle=+0.48`, `BrowY=+0.15`), `EyeSmile=0.28`, `EyeOpen=0.94`. | Natural anime bashfulness, zero iris clip. |
| `surprised` | High arched brows (`BrowY=+0.78`, `BrowAngle=+0.28`), wide bright eyes (`EyeOpen=1.22`, `EyeBallForm=-0.22` subtle pupil shrink!), clean delicate open "o" mouth (`MouthOpenY=0.52`, `ParamA=0.32`, `ParamO=0.32`, `MouthForm=0.06`, `MouthPuckerWiden=-0.12`). | Soft moderate `MouthOpenY=0.52` (`0.44` gentle) + clean PSD mouth/skin -> **ZERO rectangular skin-cutout!** |
| `gloom` | Heavy anime shadow (`ParamGloom=0.88`), tired half-lidded gaze (`EyeOpen=0.76`, `EyeBallY=-0.48`, `EyeForm=-0.14`), flat downcast brows (`BrowY=-0.38`, `BrowAngle=+0.45`), somber mouth (`MouthForm=-0.62`, `Corner=-0.42`). | Clean distinct 7th emotion with `EyeOpen=0.76` (safely above `0.16` seal threshold, zero artifact). |

---

## 6. `engine/biomechanics.py` Public API Contract

- `build_biomech_clips(available_params: set[str], param_ranges: dict[str, tuple[float, float, float]], style: str = "standard", head_tilt_deg: float = 0.0) -> list[dict]`
  - Returns 8 PSD2Live `motion_put`-ready clip dicts (`Idle`, `IdleCute`, `Wave`, `Crouch`, `WeightShift`, `Cheer`, `Sway`, `HeadTilt`).
- `build_expressive_presets(available_params: set[str], param_ranges: dict[str, tuple[float, float, float]], style: str = "standard") -> dict[str, list[dict]]`
  - Returns `expression_put` entry lists for all 7 expressions (`smile`, `angry`, `sleepy`, `sad`, `shy`, `surprised`, `gloom`).
- `build_expression_put_specs(available_params, param_ranges, style="standard") -> dict[str, dict]`
  - Full `expression_put` request payloads (`id`, `name`, `fade_in`, `fade_out`, `entries`).
- `build_webgl_expression_overrides(available_params, param_ranges, style="standard") -> dict[str, dict[str, float]]`
  - Synchronized WebGL `p2l_set_parameter_override` map for `index.html`.
- Self-test: `python engine/biomechanics.py` verifies contrapposto sign inversion, strict phase-lag ordering (`upper arm -> forearm -> hand`), shoulder-led anti-kink arm ratio (`ArmRA > ArmRB`, `gentle ArmRB <= 30°`), hip-hinge crouch counter-pitch, loop closure (`|v(0)-v(T)| < 1e-3`), and strict bounds compliance for both `"standard"` and `"gentle"` styles.

---

## 7. Deep R&D Findings — Smooth Hand-Drawn Limb Articulation & Anti-Kink Architecture (#69/#70)

Empirical A/B testing directly on PSD2Live 4.1.1 (`dorothy_nostalgia` & `sakura_girl`) established the exact 3 coupled physical causes of the "broken/kinked arm" defect and their universal solution:

### 7.1 Measured Rest-Pose Arm Geometry & `drawnBend`
| Character | Arm Bone | Head -> Tail (px) | Length | World Angle | Rest `drawnBend` |
|---|---|---|---:|---:|---:|
| **Dorothy** | `arm_upper_r` -> `arm_fore_r` -> `hand_r` | `[735,693] -> [666.3,933.6] -> [520.3,1157.8]` | `250 / 268 / 143` | `+105.9° / +123.1° / +122.1°` | **`+17.2°`** (already bent outward!) |
| **Dorothy** | `arm_upper_l` -> `arm_fore_l` -> `hand_l` | `[959,660] -> [1022.1,904.3] -> [1138.1,1141.8]` | `252 / 264 / 144` | `+75.5° / +64.0° / +42.1°` | **`+11.5°`** |
| **Sakura** | `arm_upper_r` -> `arm_fore_r` -> `hand_r` | `[668,741] -> [603.4,1033.6] -> [491.6,1327.7]` | `300 / 315 / 92` | `+102.4° / +110.8° / +113.8°` | **`+8.4°`** |
| **Sakura** | `arm_upper_l` -> `arm_fore_l` -> `hand_l` | `[995,740] -> [1059.0,1033.3] -> [1171.4,1327.8]` | `300 / 315 / 92` | `+77.7° / +69.1° / +65.2°` | **`+8.6°`** |

### 7.2 PSD2Live 4.1.1 Skinning Audit (What Works vs What Breaks)
1. **`skin_dqs` (angle-blended circular joint band) IS ALREADY ACTIVE** on continuous `ArtMeshHandwearR/L` — volume collapse was **NOT** LBS failure, it was **over-wide hardcoded `blendWidth=82 px`** (`>1.2×` Dorothy's `66 px` bare elbow width, smearing rotation across `302/377` vertices into a sagging rubber bulge!).
2. **`flex=True` MUST NOT BE USED**: Empirically confirmed in PSD2Live 4.1.1 that setting `flex=True` on limb bones crashes `m49..m52` live XPBD simulations (`status="failed"`).
3. **Universal Medial-Axis Pivot & Width-Adaptive `blendWidth` Law (#80 Refinement for `@rig-refactor`)**:
   - **Medial-Axis Pivot Centering**: Measured on Rust PSD `handwear-r/l`: elbow & wrist pivots sit dead-center (`<= 1.0 px` offset), whereas `shoulder` pivot sits `8–17.5 px` outer-lateral of the true shoulder cross-section midpoint (`[724,691] -> [741,695]` on Dorothy `handwear-r`, `[971,660] -> [958,663]` on `handwear-l`, `±8px` inward on Sakura). Compute the perpendicular cross-section midpoint at `shoulder` universally from the `handwear-r/l` alpha mask and place `arm_upper_r/l` `head` there to eliminate armpit pinch!
   - **Sweet-Spot DQS `blendWidth` (`0.80 * W_elbow` — eliminates BOTH `0.58 * W` sharp concave inner V-crease AND `1.25 * W` soggy rubber bulge!)**:
     - Elbow (`arm_fore_r/l`): `clamp(0.80 * W_elbow, 44.0, 96.0)` (`~52 px` Dorothy `64 px` bare elbow; `~96 px` Sakura `129 px` wide sailor sleeve)
     - Shoulder (`arm_upper_r/l`): `clamp(0.62 * W_shoulder, 54.0, 92.0)` (`~62–66 px` Dorothy; `~82–84 px` Sakura)
     - Wrist (`hand_r/l`): `clamp(0.78 * W_wrist, 28.0, 54.0)` (`~33–37 px` Dorothy; `~53–54 px` Sakura)
     - Knee (`leg_lower_r/l`): `clamp(0.68 * W_knee, 56.0, 92.0)`
   - **Joint Angle Limits (`skeleton_patch`, NEVER `skeleton_bone(drawnBend/flex)` which crashes `m49..m52`)**: `arm_upper_r` `maxAngle = 76°` (`standard` & `gentle`), `arm_upper_l` `maxAngle = 76°` (`standard`) / `64°` (`gentle`), `arm_fore_r/l` `maxAngle = 52°` (`standard`) / `36°` (`gentle`).
4. **Whole-Body Coordinated Studio-Live2D `Wave` & `Cheer` (`engine/biomechanics.py`)**:
   - **Single Continuous Curve**: Lead with shoulder (`ArmRA = 62–66°`) + ultra-gentle elbow (`ArmRB = 11–17°` gentle / `24–36°` standard -> inner-edge DQS compression `< 13%`, ZERO crease & ZERO downward V-dip!), soft ballerina wrist (`-4°..-9°` base + lively `+210ms` wave).
   - **Opposite-Arm Counterbalance (NEVER dead-rigid!)**: In `Wave`, `arm_l` floats gracefully outward (`ArmLA = +18°`, `ArmLB = +10..12°`, `HandL = -9..-10°` with staggered lag & gentle counter-rhythm).
   - **Coordinated Torso & Head Contrapposto**: Ribcage counter-leans away from raised arm (`BodyZ +5.2..6.2°`, `UpperBody +4.6..5.6°`, `LowerBody -2.8..-3.4°`, `BodyY +2.8..3.2°`), head tilts warmly (`AngleZ -7.6..-9.0°`, `AngleX +7.0..8.2°`, `AngleY +4.2..4.8°`, `EyeBallX -0.18..-0.22` keeping viewer eye contact).
5. **Medial-Axis Smooth Silhouette & Crisp Anime Ink (for `@face-psd-refactor` & `@rust-core`)**:
   - Even with perfect DQS skinning, any mid-forearm occlusion bump or fuzzy outer halo becomes glaringly visible when an arm lifts into white space. Smooth `(w_left(s), w_right(s))` along the arm medial axis across occluded zones, paint a 4x-supersampled crisp anime outline (`~1.8 px`) matching adjacent unoccluded ink, and strip all `1–3 px` fuzzy gray-pink outer halo pixels!


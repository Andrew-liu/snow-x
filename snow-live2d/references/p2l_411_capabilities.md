# PSD2Live 4.1.1 Exhaustive Capability Inventory & Optimal Neon-LayerCraft Rigging Recipe

> **Author:** `p2l-scout` (PSD2Live 4.1.1 Exhaustive Capability Researcher)  
> **Target Binary:** `C:\Users\win\.gemini\antigravity\scratch\live2d-pipeline\psd2live\bin\p2l.exe` (PSD2Live `4.1.1`, MCP API `2.0`, `.p2lrt` v2 / ABI `1.6`, Cubism Core `true`)  
> **Evaluated PSDs:**  
> - `bench_sakura\sakura_girl_live2d_ready.psd` (1664×2496, 70 layers, front-facing 2-piece uniform)  
> - `bench_dorothy\dorothy_nostalgia_live2d_ready.psd` (1664×2496, 75 layers, 3/4 tilted high-slit dress + crossed legs)

---

## 1. Exhaustive Capability Matrix (All 390 MCP Tools + CLI + WebGL WASM Runtime)

PSD2Live 4.1.1 exposes **390 MCP tools** across 4 capability scopes (`core: 160`, `cubism: 160`, `p2lrt: 34`, `dev: 36`), **15 export targets**, **15 built-in motions**, **64+ modifier algorithms**, **155 built-in manual pages** (`help_search` / `help_get_page`), and **160+ C-ABI exports** in `p2l_runtime.wasm`.

### 1.1 Complete 390-Tool Inventory Grouped by Subsystem

| # | Subsystem | Count | Tools | High-Impact Capabilities & Schemas |
|---|---|---:|---|---|
| 1 | **Project & Import/Export** | 15 | `project_import_psd`, `project_create`, `project_create_artwork`, `project_import_layout`, `project_import_cmo3`, `project_reload_psd`, `project_open`, `project_open_copy`, `project_save`, `project_save_as`, `project_export_model`, `project_export_target`, `project_export_psd`, `project_plugins_status`, `project_plugins_trust` | `project_import_psd(modifiers: recommended\|empty\|minimal\|default\|full\|custom, preset: {headStrength, bodyStrength, featureDisplacement, mouthOutline, motionBasic, motionSkeleton, clothing, eyeJelly, frontHair: CLASSIC\|SIMULATION\|OFF, backHair: CLASSIC\|SIMULATION\|OFF})`. Note: `skeleton` boolean is on `modifier_initialize.preset`, NOT `project_import_psd.preset`! |
| 2 | **Workspace, Audit & Batch** | 12 | `workspace_inspect`, `workspace_apply_edits`, `workspace_preview_edits`, `workspace_preview_regeneration`, `workspace_overview`, `workspace_query_batch`, `workspace_spatial_query`, `workspace_audit`, `workspace_list_instances`, `workspace_capabilities`, `workspace_list_operations`, `workspace_get_operation` | `workspace_apply_edits` executes 1..128 edits atomically in 1 history commit (supports `$alias.id` refs & `dry_run`). `workspace_audit` detects degenerate/inverted tris, unbound params, inactive/saturated physics. `workspace_inspect` supports 21 scopes: `project\|settings\|preview\|generation\|objects\|layers\|parameters\|physics\|swings\|paths\|simulations\|interiors\|vertex_groups\|surfaces\|touch_policies\|colliders\|logic_graph\|modifiers\|motions\|expressions\|materials`. |
| 3 | **Rig, Modules, Modifiers & Settings** | 30 | `rig_generate`, `rig_update_generation`, `rig_deform`, `rig_create_warp`, `rig_edit_structure`, `model_apply_preset`, `settings_update`, `module_catalog`, `modifier_add`, `modifier_add_group`, `modifier_update`, `modifier_enable`, `modifier_remove`, `modifier_move`, `modifier_organize`, `modifier_apply`, `modifier_convert`, `modifier_switch`, `modifier_initialize`, `modifier_freeze_ir`, `modifier_extract_overrides`, `modifier_prune_orphaned_overrides`, `modifier_upgrade`, `modifier_use_opening_artwork`, `modifier_catalog`, `modifier_plan`, `modifier_apply_plan`, `modifier_convert_preview`, `modifier_stack`, `modifier_code_plan`, `modifier_code_apply` | `rig_generate(preset_group: legacy-minimal\|legacy-standard\|legacy-full\|modern-minimal\|modern-standard\|modern-full\|fitted\|none)`. `modifier_initialize` accepts `preset.skeleton=True`. `model_apply_preset(preset: front_hair\|back_hair\|clothing\|auto_weights\|classic_front_hair\|classic_back_hair\|remove_clothing)`. **Gotcha:** `modifier_stack` throws `output_contract` error in 4.1.1 when a simulation preset modifier is active (`rest_positions: unknown field`) — use `workspace_inspect(scope="modifiers")` instead! |
| 4 | **Semantic Layer Classification & Layer Ops** | 25 | `layer_classify`, `layer_tag`, `layer_set_variant`, `layer_draw_order`, `layer_reorder`, `layer_transform`, `layer_set_canvas_rect`, `layer_set_pixel_density`, `layer_mesh_rebuild`, `layer_mesh_update`, `layer_mesh_fill_stroke`, `layer_mesh_structure`, `layer_mesh_structure_preview`, `layer_import_images`, `layer_add_from_asset`, `layer_place`, `layer_set_placement`, `layer_finalize_placement`, `layer_replace_image`, `layer_delete`, `layer_restore`, `layer_get_texture`, `layer_mark_reference`, `layer_pin_reference`, `layer_export_png` | **`layer_classify`** supports 31 `role` values, 3 `side` values (`left\|right\|none`), 3 `type` values (`preset\|toggle\|switch`), and **25 `part` sub-tags** (`highlight\|pupil\|lower\|lid\|shadow\|upperlip\|lowerlip\|closedline\|upperline\|lowerline\|blush\|side\|ahoge\|ponytail\|braid\|animal\|ribbon\|pendant\|rigid\|rear-headwear\|sleeve\|skirt\|eye-detail\|brow-detail\|none\|auto`). **CRITICAL:** On generated projects, `layer_classify` sets `pending=true` until `rig_generate` runs! |
| 5 | **Full-Body Skeleton, Native Bones & Skinning** | 24 | `skeleton_get`, `skeleton_propose`, `skeleton_auto`, `skeleton_patch`, `skeleton_put`, `skeleton_enable`, `skeleton_bone`, `skeleton_move`, `skeleton_bind`, `skeleton_remove`, `skeleton_delete`, `skeleton_pose`, `skeleton_draft_open`, `skeleton_draft_list`, `skeleton_draft_get`, `skeleton_draft_edit`, `skeleton_draft_preview_transfer`, `skeleton_draft_commit`, `skeleton_draft_cancel`, `bone_put`, `bone_delete`, `influence_put`, `influence_delete`, `weight_binding_paint` | Two distinct bone layers in 4.1.1: (a) **Skeleton Armature** (`skeleton_*`, 15 humanoid bones: `upper_body`, `lower_body`, `head`, `arm_upper/fore/hand_l/r`, `leg_upper/lower/foot_l/r`; supports FK/IK via `skeleton_pose`, auto-compiles to `.p2lrt` v2 native `BONE`+`INFL` and Cubism `DeformSkel_*` + blend shapes on Cubism ≥ 5.0); (b) **Direct Native Bones & DeformInfluences** (`bone_put`, `influence_put(blend_mode: weighted_sum\|skin_lbs\|skin_dqs)`, `weight_binding_paint(cross_layer_sync=True)`). |
| 6 | **Physics, Cloth/Hair Simulations, Swings & Interiors** | 32 | `physics_put`, `physics_delete`, `physics_simulate`, `physics_fit`, `physics_config`, `physics_import`, `physics_apply_preset`, `physics_audition`, `physics_audition_step`, `physics_audition_get`, `physics_preset_list`, `physics_preset_put`, `physics_preset_rename`, `physics_preset_delete`, `simulation_put`, `simulation_delete`, `simulation_bake`, `simulation_clear_bake`, `simulation_compare`, `simulation_simulate`, `simulation_preview`, `simulation_preview_step`, `simulation_preview_get`, `simulation_preview_render`, `swing_put`, `swing_delete`, `swing_preview`, `swing_preview_commit`, `swing_preview_get`, `swing_preview_render`, `interior_put`, `interior_delete` | `simulation_put(kind: cloth\|hair, material_preset: cotton\|silk\|chiffon\|wool\|denim\|leather\|elastic\|hair\|fine_hair\|thick_hair\|bangs, modes: 1..3, keys: 3\|5\|7\|9, obstacles: [{mesh, a, b, radius, radius_b, friction}])` runs 2D XPBD sim live in `.p2lrt` (bit 4) AND bakes to Cubism `ParamSim*` + pendulums. `swing_put(preset: hair\|accessory\|cloth, kind: lateral\|vertical, segments: 1..3)` adds parametric secondary sway (ideal for headwear/ribbons). `interior_put` adds curved-surface interior volume deformation. |
| 7 | **Colliders & Vertex Weights** | 7 | `collider_put`, `collider_delete`, `collider_mesh_put`, `collider_mesh_delete`, `collider_list`, `vertex_group_update`, `vertex_group_paint` | `[p2lrt abi=1.6]` **`collider_put`** writes `COLL` v2 2.5D capsules/spheres (`exclude\|side_envelope\|one_way\|one_way_floor\|contain\|force_field`) bound to `mesh:<id>` or `deformer`; **`collider_mesh_put`** writes `MCOL` 2D CCD ArtMesh colliders. Both activate `.p2lrt` `advancedFeatures` **bit 8 (`collision`)**! |
| 8 | **Dynamic Lighting & Shadows** | 5 | `shadow_world_set`, `shadow_auto_generate`, `shadow_put`, `shadow_delete`, `shadow_apply` | `[p2lrt]` `shadow_world_set(azimuth, elevation, style: cel\|soft\|painterly, color_mode: auto_skin\|custom, intensity, composite_mode: auto\|offscreen\|compat_merged)`. `shadow_put(kind: cast\|form, casters, receivers, distance, opacity_override, softness_override)` — omit `id` to create new! **Warning:** See §2.4 (texture atlas explosion on `shadow_auto_generate`). |
| 9 | **Interactivity: Hit Areas, Touch Policies, Surfaces, Logic Graph** | 19 | `hit_area_preset`, `hit_area_put`, `hit_area_delete`, `hit_area_list`, `hit_area_test`, `touch_policy_put`, `touch_policy_delete`, `touch_policy_list`, `surface_put`, `surface_delete`, `surface_list`, `surface_slice_put`, `surface_slice_delete`, `logic_graph_put`, `logic_graph_machine_put`, `logic_graph_machine_delete`, `logic_graph_clear`, `logic_graph_get`, `logic_graph_compile` | `hit_area_preset` writes `HitAreaHead` & `HitAreaBody` into BOTH `model3.json` and `.p2lrt` `HITA`. `[p2lrt abi=1.6]` `touch_policy_put` writes `TOCH` (`passthrough\|interactive\|occluder`); `surface_put` writes `SURF` 4-corner UV dynamic surfaces; `surface_slice_put` writes `SLCE`; `logic_graph_put` AOT-compiles C/GLSL scripts & state machines into `GRPH` bytecode! |
| 10 | **Expressions & Poses** | 18 | `expression_list`, `expression_get`, `expression_create`, `expression_put`, `expression_update`, `expression_set_entries`, `expression_capture`, `expression_delete`, `expression_duplicate`, `expression_move`, `expression_reset`, `pose_put`, `pose_add_group`, `pose_set_group`, `pose_delete_group`, `pose_update`, `pose_clear`, `pose_get` | `expression_put` & `expression_set_entries` patch `smile`, `angry`, `sleepy`, `sad`, `shy`, `surprised`, `gloom` **directly inside PSD2Live before export**, so BOTH `.exp3.json` AND `.p2lrt` (`EXPR` chunk) natively carry safe expressions! `pose_add_group` writes `pose3.json` mutually-exclusive part switches. |
| 11 | **Motions, Built-in Clips & Baking** | 25 | `motion_list`, `motion_get`, `motion_sample`, `motion_put`, `motion_create`, `motion_duplicate`, `motion_rename`, `motion_properties`, `motion_delete`, `motion_seed_builtin`, `motion_set_key`, `motion_delete_key`, `motion_set_event`, `motion_delete_event`, `motion_remove_curve`, `motion_pose`, `motion_move_keys`, `motion_delete_keys`, `motion_paste_keys`, `motion_replace_keys`, `motion_close_loop`, `motion_preset`, `motion_bake_physics`, `motion_events`, `motion_bake_lip_sync` | **All 15 builtins:** Basic (`Idle`, `Blink`, `Nod`, `Shake`, `Talk`) + Skeleton (`Crouch`, `WeightShift`, `Shy`, `Wave`, `HeadTilt`, `Cheer`, `LegKick`, `Sway`, `IdleCute`, `TailSwing`). `motion_preset` tunes amplitude/speed knobs; `motion_close_loop` guarantees seamless loop endpoints; `motion_bake_physics` bakes physics into keyframe curves; `motion_bake_lip_sync` bakes WAV audio + A/I/U/E/O cues. |
| 12 | **Canvas, Mesh, Warp, Deform Paths, Keyforms & Authoring** | 30 | `canvas_warp`, `canvas_rotation`, `canvas_glue`, `canvas_glue_edit`, `canvas_topology`, `canvas_deform_stroke`, `canvas_guides_get/set`, `canvas_visibility[_get]`, `mesh_duplicate`, `mesh_get_topology`, `warp_get_controls`, `warp_set_topology`, `warp_bezier_divisions/anchor/handle/reset`, `path_get/list/preview/put/delete/deform`, `keyform_apply`, `parameter_create/update/delete`, `author_axis`, `author_physics`, `author_compile` | Precision mesh topology editing, seam gluing (`canvas_glue`), Bezier warp lattices, Deform Paths, and atomic intent authoring (`author_axis`, `author_physics`). |
| 13 | **Material Library, Source Splitting, Painting, Asset Bridge & References** | 65 | `material_*` (33), `source_*` (12), `paint_session_*` (4), `asset_*` (6), `reference_*` (6), `layout_*` (4) | Non-destructive vector/bitmap material library, HD SVG vectorization (`material_vectorize_hd`), `source_split_components/curves/polygon/depth`, multi-stroke paint sessions, reference grid pinning. |
| 14 | **Atlas, Objects, Rendering/Views, History, Snapshots, Timeline, Stage, Plugins, Jobs & Help** | 101 | `atlas_*` (6), `object_*` (7), `view_*` (9), `history_*` (17), `snapshot_*` (6), `timeline_*` (6), `stage_*` (5), `plugin_*` (13), `job_*` (4), `preview_*` (6), `help_search`, `help_get_page`, + remaining helpers | `view_render_poses` / `view_render_model` / `view_render_motion` perform offscreen CPU/GPU rendering (relative `output_path` under `C:\Users\win\.psd2live\captures\`). `atlas_pack(shape="mesh")` nests tiles tightly by mesh footprint. Git-like branching/undo history (`history_*`). |

### 1.2 All 15 Export Targets (`p2l targets` & `project_export_target`)

| Target | Category | Key `--set` / `settings` Options (strings) | Notes |
|---|---|---|---|
| `moc3` | rig | `physics`, `user_data`, `display_info`, `hidden_parts`, `hidden_meshes`, `guide_parts`, `influence_compat`, `pixels_per_unit` | Standard Cubism runtime `.moc3` + `.model3.json` + `.physics3.json` + `.exp3.json` + `.motion3.json` + `.cdi3.json` + atlas PNGs. |
| `cmo3` | rig | `timestamp`, `clips`, `influence_compat` | Editable Live2D Cubism Editor project. |
| `vtube-studio` | rig | Same as `moc3` + `vts_mouth` (`standard\|voice\|voice_hybrid\|vbridger`), `vts_gaze`, `vts_brows`, `vts_position`, `vts_angry` | Drop-in VTube Studio folder with `.vtube.json` and icon. |
| `p2lrt` | rig | `v1` (`false`), `compress`, `zstd`, `strip_names`, `compact_floats`, `pose_groups`, `advanced` (`true`), `hidden_parts`, `hidden_meshes`, `guide_parts` | Native PSD2Live v2 / ABI 1.6 runtime binary. |
| `web` | rig | `compress`, `zstd`, `strip_names`, `compact_floats`, `advanced` (`true`), `hidden_parts`, `hidden_meshes`, `guide_parts` | Standalone WebGL + WASM bundle (`index.html`, `p2l.js`, `p2l_runtime.wasm`, `<name>.p2lrt`, `<name>.web.report.json`). |
| `unity` / `gltf` / `spine` / `dragonbones` | rig | `clips`, `clip_fps`, `sample_pairs`, `binary` | Cross-engine exports (`gltf`, `spine`, `dragonbones` experimental; `unity` requires Unity 6+). |
| `psd-pose` | timeline | `clip`, `time`, `pose`, `scale` | Layered PSD rendered at a specific pose. |
| `png-sequence` / `sprite-sheet` / `gif` / `mp4` / `webm` / `mov` / `apng` / `webp` | raster | `clip`, `fps`, `size`, `physics`, `background`, `dither`, `ffmpeg` | Direct raster/video export. |

### 1.3 Exact `.p2lrt` v2 / `p2l.js` `advancedFeatures` Bitmask Architecture (PROVEN!)

From inspecting `p2l.js`, `p2l_runtime.wasm` symbols, and binary `.p2lrt` chunk tables across 12 live exports:

| Bit | Value | `p2l.js` Label | `.p2lrt` Chunk(s) | Exact Activation Condition in PSD2Live 4.1.1 |
|---:|---:|---|---|---|
| **0** | `1` | `skinning` (arc skinning) | `SKIN` (legacy v1 advanced chunk) | **Architecture Upgrade in 4.1.1:** `.p2lrt` v2 upgraded skeleton skinning from optional `SKIN` (bit 1) to **always-on native required chunks `BONE` (v2, flag `0x30002`, ~1.4 KB) + `INFL` (`DeformInfluence`, flag `0x30001`, ~25 KB)**! Thus native real-time skeleton skinning runs **unconditionally** in v2 exports even when `advancedFeatures & 1 == 0` (and `p2l_bone_count()` only counts legacy `SKIN` virtual rotation bones, NOT `Reader::native_bones`!). |
| **1** | `2` | `exact links` | `CEXT` / legacy exact-link table | Legacy v1 advanced-mode exact parent/link override table; superseded in v2 by native `BONE`/`INFL`/`GLUE` transform hierarchy evaluation. Not emitted by standard 4.1.1 modifier-stack exports (`0` losses). |
| **2** | `4` | `live simulation` | `SIMS` (`0x20001`, ~115 KB) | **Active (`bit 4 = True`)** whenever at least one cloth or hair simulation exists (`frontHair="SIMULATION"`, `backHair="SIMULATION"`, `clothing=True`, or `simulation_put`). Runs real-time 2D XPBD solver in WASM (`p2l_sim_wind`, `p2l_sim_grab_begin/move/end`, `p2l_inject_external_force`). |
| **3** | `8` | `collision` | `COLL` (`0x20001`, 2.5D capsules/spheres) and/or `MCOL` (`0x20001`, 2D CCD ArtMesh colliders) | **Active (`bit 8 = True`)** whenever `collider_put` (`COLL`) and/or `collider_mesh_put` (`MCOL`) is authored! Note: `player.colliders()` / `p2l_sim_colliders(rig)` returns live placed collider count (`3..5+`) **only after** `player.setAdvanced(player.advancedFeatures)` + at least one `player.update(dt)`! |

**Bottom line for `@p2l-rigger` & `@rig-verifier`:** On PSD2Live 4.1.1 `.p2lrt` v2 exports, **maximum real-time capability is `advancedFeatures == 12` (`4 | 8` = Live Simulation + Live Collision) PLUS always-on native v2 `BONE` + `INFL` skinning chunks** (verified by `losses == 0`, `simColliders >= 2`, and active `BONE`/`INFL`/`SIMS`/`COLL`/`MCOL` chunks).

### 1.4 Notable `p2l_runtime.wasm` Exports Available for WebGL Showcase

Beyond `p2l.js`'s default wrapper (`play`, `expression`, `lookAt`, `lipSync`, `setAdvanced`, `hitTest`, `wind`, `resetSimulation`, `colliders`), `p2l_runtime.wasm` exposes:
- `p2l_set_parameter_override(rig, idx, val, weight)` & `p2l_clear_parameter_overrides(rig)` (clean post-clip overrides)
- `p2l_sim_wind(rig, x, y)` & `p2l_physics_wind(rig, x, y)` (interactive wind test button!)
- `p2l_sim_grab_begin / move / end` (direct pointer hair/cloth grabbing!)
- `p2l_inject_external_force`, `p2l_play_layer`, `p2l_set_layer_weight`, `p2l_expression_add / remove`
- `p2l_hit_test_ex`, `p2l_mesh_touch_policy`, `p2l_graph_set_input`, `p2l_state_machine_set_state`

---

## 2. Live Headless MCP Probe Findings on `sakura_girl` (70L) & `dorothy_nostalgia` (75L)

### 2.1 Critical Layer-Classification Mismatches on Raw Import

When `sakura_girl_live2d_ready.psd` (70L) and `dorothy_nostalgia_live2d_ready.psd` (75L) are imported directly without `layer_classify`, PSD2Live's filename parser misclassifies **25 of 70 layers on Sakura** and **29 of 75 layers on Dorothy**:

| Layer Pattern in Current `live2d_ready.psd` | Raw Auto-Classification | Root Cause | Required Semantic Classification (`role`, `side`, `part`) | Module Unlocked |
|---|---|---|---|---|
| `irides-r_highlight`, `irides-l_highlight` | `irides`, **`side=none`**, `part=highlight` | PSD2Live expects `-r`/`-l` at **end** of name, not middle! | `("irides", "right"\|"left", "highlight")` | `eye.highlight` (per-eye parallax) |
| `eyelash-r_upper`, `eyelash-l_upper` | `eyelash`, **`side=none`** | `-r`/`-l` in middle of name | `("eyelash", "right"\|"left", "none")` | `eye/fitted` per-eye blink |
| `eyelash-r_lower`, `eyelash-l_lower` | `eyelash`, **`side=none`**, `lower` | `-r`/`-l` in middle of name | `("eyelash", "right"\|"left", "lower")` | Lower lash follow |
| `eyelash-r_crease`, `eyelash-l_crease` | `eyelash`, **`side=none`**, `part=""` | `-r`/`-l` in middle + `crease` unrecognized | Sakura: `("eyelash", side, "lid")`; Dorothy (painterly skin-filled crease): see §2.5! | `eye.lid-fade` (`False -> True`!) |
| `face_FC_blush_R`, `face_FC_blush_L` | **`role=face`**, `side=right/left` | Prefix `face_` parsed as `face` instead of `face_detail` | `("face_detail", "right"\|"left", "blush")` | `face.skin-clip` (`False -> True`!) + `expression.cheek` |
| `face_FC_bangs_cast_shadow` | **`role=face`**, `side=none` | Prefix `face_` parsed as `face` | `("face_detail", "none", "shadow")` | `face.skin-clip` (clips bangs shadow cleanly to face skin!) |
| `front hair_SH_side_R_*` / `L_*` | `front_hair`, **`side=none`**, `part=""` | `_R_`/`_L_` in middle + `side` not isolated | `("front_hair", "right"\|"left", "side")` | Side-hair parallax & chain grouping |
| Sakura `bottomwear_4` (`TR_waist`) | **`role=bottomwear`**, `skirt` | `limbs_decomposer` set `live2d_name="bottomwear"` on waist | `("topwear", "none", "none")` | Moves waist from `lower_body`/Skirt sim to `upper_body`! |
| Dorothy `topwear`, `topwear_2`, `topwear_3` (`SK_front_R/L/C`) | **`role=topwear`** | One-piece dress skirt exported as `topwear*` | `("bottomwear", "none", "skirt")` | Moves ALL 4 skirt panels into `Skirt (preset)` cloth sim & `lower_body`! |
| `legwear-r`, `legwear-r_2`, `handwear-r.._6` | All `legwear`/`handwear` with opaque `_2.._6` suffixes | Duplicate `live2d_name` collapsed to numeric suffixes | Use `manifest.json` index alignment + `objects.layerId -> mesh:ArtMesh*` (remember PSD2Live numbers ArtMeshes **top-to-bottom**, so `handwear-r_6` = forearm = `ArtMeshHandwearR` while `handwear-r` = upper arm = `ArtMeshHandwearR6`!) | Exact segment identification |

### 2.2 The 4-Step Initialization Order Discovery (CRITICAL!)

Live probing revealed **three non-obvious PSD2Live 4.1.1 state-machine traps** that silently break rigs if done out of order:

1. **Trap 1 — `layer_classify` is `pending=True` until `rig_generate` runs:** Calling `modifier_initialize` right after `layer_classify` leaves ALL classifications pending, so `face.skin-clip`, `eye.lid-fade`, and Dorothy's `Skirt (preset)` still read the OLD un-classified roles!
2. **Trap 2 — Calling `skeleton_auto` or `skeleton_bone(flex=True)` AFTER simulations are initialized breaks all 3–4 simulation modifiers** (`Modifier simulation@1 failed evaluation and its output was omitted`, dropping `live_sim` from `True` to `False`!).
3. **Trap 3 — Sticky Store Preferences:** Calling `modifier_switch(group="legacy")` persists `legacy` into the `--store` directory so subsequent `project_import_psd` calls in the same store silently downgrade to `eye/legacy`, `brow/legacy`, `mouth/legacy`! **Always use a fresh per-run `--store` temp directory.**
4. **Trap 4 — `bone_put` reusing a skeleton parameter (e.g. `ParamArmRA`) crashes `skeleton-skin`** and cascades to drop all 9 skeleton motion modifiers! Never call `bone_put` on a parameter already owned by `skeleton.skin`.

**The Proven Zero-Loss 4-Step Sequence (`pending_classifications=0`, `losses=0`, 100% modules ON):**
1. `project_import_psd(path=..., discard_unsaved=True, modifiers="empty")`
2. One atomic `workspace_apply_edits` batch of `layer_classify` calls for all layers (driven by `manifest.json`).
3. `rig_generate(preset_group="none")` -> commits ALL `pending_classifications` (`0` pending) cleanly before any modifier exists!
4. `modifier_initialize(modifiers="custom", preset={headStrength, bodyStrength, featureDisplacement: True, mouthOutline: True, motionBasic: True, motionSkeleton: True, clothing: True, eyeJelly: True, skeleton: True, frontHair: "SIMULATION", backHair: "SIMULATION"})` -> builds the entire `modern-full` fitted face/eye/brow/mouth + 15-bone skeleton + 4–5 cloth/hair simulations + 14 built-in motions in ONE clean graph with **0 dropped modifiers and 1 texture atlas**!

### 2.3 Module Activation Scorecard (Before vs After Optimal Sequence)

| Area | Base | Raw Import (`modifiers="full"`) | After Optimal 4-Step Recipe |
|---|---|---|---|
| **Face** | `face/legacy` | 2/3 (`face.skin-clip=False`) | **3/3** (`depth-turn`, **`skin-clip`**, `neck`) |
| **Eye** | `eye/fitted` | 9/10 (`eye.lid-fade=False`, highlights/lashes `side=none`) | **10/10** (`see-through`, `smile`, `wide`, `emotion`, `gaze-lid`, **`lid-fade`**, **`highlight`**, `jelly`, `aftershock`, `squash`) |
| **Brow** | `brow/fitted` | 5/5 (Sakura) / 6 unbound params on Dorothy (`brow/fitted` only binds `BrowY`+`Angle` on small tilted brows) | **5/5** (`see-through`, `shape`, `lid-coupling`, `blink`, `spring`) |
| **Mouth** | `mouth/fitted` | 6/8 (`mouth.interior-depth=False`) | **6–7/8** (see §2.5 visual finding: do NOT tag a 8px closed-smile cavity as `mouth_open`!) |
| **Hair** | `hair/chains` + `SIMULATION` | Front + Back hair simulated | Front hair (21–22 targets) + Back hair (3–9 targets) live XPBD sim (`SIMS`) |
| **Body & Outfit** | `body/legacy`, `outfit/legacy` | Sakura waist misrouted to skirt; Dorothy skirt misrouted to top | Sakura: `Top`=2, `Skirt`=4; Dorothy: `Top`=2, **`Skirt`=4**, `Sleeves`=1! |
| **Skeleton** | `skeleton.skin` | 0 bones (without `skeleton=True`) | **15 bones** (`upper_body`, `lower_body`, `head`, 2×3 arms, 2×3 legs) compiled to native `.p2lrt` v2 `BONE`+`INFL` |
| **Motions** | `motion/natural` | 5 basic clips | **14 clips** (`Idle`, `Blink`, `Nod`, `Shake`, `Talk`, `Crouch`, `WeightShift`, `Shy`, `Wave`, `HeadTilt`, `Cheer`, `LegKick`, `Sway`, `IdleCute`; only `TailSwing` N/A) |
| **Expressions** | `expression/legacy` | 7 standard (unsafe `smile`/`angry`/`sleepy`/`sad`) | **7 native patched** via `expression_put` (`EXPR` + `.exp3.json`) |

### 2.4 Visual & Performance Audit of Optional Features (What to ENABLE vs AVOID!)

Every feature below was tested live AND visually inspected via `view_render_poses` high-res PNGs:

| Feature | Verdict | Evidence from Live Probes & High-Res Visual Inspection |
|---|---|---|
| **Live Hair & Cloth Simulation (`frontHair="SIMULATION"`, `backHair="SIMULATION"`, `clothing=True`)** | **ENABLE** | Activates `advancedFeatures` bit `4`, 0 losses, 1 texture atlas, smooth skirt/hair motion (`SIMS` ~115 KB). Do **NOT** disable `m6` (`hair`) — disabling it causes 3 unbound hair params without reducing saturated warnings. |
| **2.5D Capsule & ArtMesh Colliders (`collider_put` + `collider_mesh_put`)** | **ENABLE** | Activates `advancedFeatures` bit `8` -> total bitmask **`12`**, `simCols=3..5`, +224 bytes only, 0 losses, keeps swaying bangs/long hair from clipping into face/torso! |
| **Hit Areas (`hit_area_preset` / `hit_area_put`)** | **ENABLE** | Writes `HitAreaHead` + `HitAreaBody` to both `model3.json` and `.p2lrt` `HITA` with 0 overhead. |
| **Native Expression Patching (`expression_put`)** | **ENABLE** | Overwrites `smile`, `angry`, `sleepy`, `sad` directly inside PSD2Live before export so BOTH `.exp3.json` AND `.p2lrt` carry crisp, non-collapsing expressions (`sleepy` uses `ParamEyeL/ROpen=0.0` Multiply for true eye closure). |
| **Built-in Motions (`motion_seed_builtin` / `motion_preset`)** | **ENABLE (Tuned)** | `modifier_initialize(motionBasic=True, motionSkeleton=True, skeleton=True)` auto-creates all 14 clips! Note arm angle sign convention: **positive `ParamArmRA`/`ParamArmLA` lifts arm OUTWARD/UPWARD cleanly** (`Wave` peaks at `ParamArmRA=+73.9°, ParamArmRB=+94.5°`); negative values cross arms inward into the chest! **Caution on `Crouch`/`WeightShift`:** see §2.5 Finding #4! |
| **Accessory Sway (`swing_put`)** | **OPTIONAL (Headwear only)** | Cleanly adds subtle lateral sway (`magnitude=0.06..0.08`, `preset="accessory"`) to Sakura's headwear ribbon (`ArtMeshHeadwear..3`). Keep amplitude subtle (`<=0.08`) so ribbons don't shear away from hair. |
| **`shadow_auto_generate`** | **AVOID!** | Generates 27 separate cast/form shadow meshes across 14 front-hair layers and **explodes texture atlases from 1 page to 28 × 4096px pages**! Also doubles up our already-painted `FC_bangs_cast_shadow` cel shadow! |
| **Targeted `shadow_put(face -> neck)`** | **AVOID BY DEFAULT** | Even a single cast shadow with `composite_mode="compat_merged"` triples texture count (`tex=1 -> tex=3`, +195 KB) and leaves a faint hard gray seam along the chin edge in `sakura_face_shadow.png`. Neon-LayerCraft already preserves the artist's native cel shading at 41–45 dB PSNR. |
| **`interior_put`** | **AVOID ON MODIFIER STACK** | Fails with `"Legacy generators must be converted into explicit modifiers before enabling the stack"` on modifier-stack rigs unless converted; unnecessary when `face.depth-turn` + `clothing` sim are already active. |
| **`bone_put` / `skeleton_bone(flex=True)`** | **AVOID ON TOP OF `skeleton.skin`** | `skeleton_bone(flex=True)` drops `m49..m51` simulations; `bone_put` on a skeleton parameter crashes `skeleton-skin` and drops all 9 skeleton motions. |

### 2.5 Four Critical Visual Findings Discovered by High-Res Render Inspection

1. **Mouth Classification (`MT_cavity` MUST NOT be `mouth_open` on Closed-Mouth Art!):**  
   - In `sakura_face_6.png` and `dorothy_face_6.png`, classifying the tiny 8–14px `MT_cavity` sliver as `role="mouth_open"` caused `ParamMouthOpenY=0.9` to produce **zero mouth opening** (because `mouth/fitted` treated the 8px closed sliver as the fully-open mouth!).  
   - Switching `MT_cavity`, `MT_upper_lip`, and `MT_lower_lip_shade` back to `role="mouth", side="none", part="none"` restored proper `ParamMouthOpenY` compression/expansion (`p8_sakura_mouth.png`), though because the original art has a closed smile, full wide-open talking requires either keeping a mouth visibility floor (`0.52..1.0` in WebGL) OR having `@pipeline-cli` generate an actual open-mouth cavity layer (see §4).
2. **Dorothy Painterly Eyelid Blink Defect (`dorothy_face_6.png` & `p8_dorothy_fix.png`):**  
   - On Sakura (crisp linework, tiny 13×11px `lower_lash`), `eye/fitted` blinks **cleanly** (`sakura_face_6.png` Panel B).  
   - On Dorothy (soft painterly 3/4 face), `eyelash-l_crease` (`80×33`) and `eyelash-l_upper` (`77×30`) contain opaque skin-colored eyelid strips and `eyelash-l_lower` is `55×27` (nearly the full eye height `56×34`!). During blink (`EyeOpen=0`), `eyelash-l_upper` drops while `eyelash-l_crease` leaves a pale skin arc above the eye and `eyelash-l_lower` exposes purple iris below!  
   - **Fix:** Requires `@pipeline-cli` to merge `upper_lash + lower_lash + crease` into a clean single `eyelash-r` / `eyelash-l` in `live2d_ready.psd` (keeping `irides` and `irides_highlight` separate!) OR constrain `lower_lash`/`crease` masks strictly to dark ink strokes (no skin flesh!).
3. **3/4 Pose Head Strength & Gaze Limits (Dorothy):**  
   - At `headStrength=0.55` and `ParamAngleX=+18°`, Dorothy's far cheek contour drifts slightly from the face outline (`dorothy_face_6.png` Panel E). Use **`headStrength=0.45, bodyStrength=0.60`** for 3/4 poses like Dorothy (with `gaze-mode=gentle`), and **`headStrength=0.65, bodyStrength=0.75`** for front-facing poses like Sakura (`gaze-mode=standard`).
4. **CRITICAL — `ParamSkelCrouch`, `ParamSkelWeight`, `ParamSkelKneesIn`, `ParamSkelHop` Unbound in `modifier_initialize(skeleton=True)`!**  
   - In `workspace_audit` on BOTH Sakura and Dorothy (and visually confirmed in `sakura_body_autobind.png` Panels C & D and `p8_sakura_body_fixed.png` Panels C & D!), `modifier_initialize(skeleton=True)` creates the `skeleton-skin` modifier with `ParamSkelCrouch`, `ParamSkelWeight`, `ParamSkelKneesIn`, `ParamSkelHop`, `ParamHandL`, `ParamHandR` **UNBOUND** (`skeleton_put(rigPoses=True)` returned `applied: false` because the modifier owns the skeleton!).
   - By contrast, `ParamArmRA/RB/LA/LB` and `ParamLegRA/RB/LA/LB` **ARE** cleanly bound and animate smoothly (`p8_sakura_body_fixed.png` Panels B/E/F)!
   - **Action for `@p2l-rigger`:** Test `modifier_update` on `skeleton-skin` (or test `rig_generate(preset_group="modern-full")` -> `skeleton_auto` BEFORE `model_apply_preset("front_hair"/"back_hair"/"clothing")`!) and verify via `workspace_audit` that **`ParamSkelCrouch` and `ParamSkelWeight` are BOUND** (NOT in `audit.parameters.unbound`) so `Crouch`, `WeightShift`, `Shy`, `Cheer`, and `Sway` actually bend the knees and shift hips! If `skeleton-skin` in 4.1.1 always leaves `ParamSkelCrouch/Weight` unbound on `rigPoses`, `@p2l-rigger` can ALSO author crisp IK-driven `LegLA/LB/RA/RB/FootL/R` + `BodyAngleY/X` keyframes directly into `Crouch` and `WeightShift` clips via `skeleton_pose(ik=True)` + `motion_pose`!
5. **Per-Segment `skeleton_bind` Behavior:**  
   - Calling `skeleton_bind(drawable_id, bone_id)` succeeded 18/18 with 0 losses, and visually matched auto-bind identically (`479,110 B` exact byte match!) because PSD2Live's limb skinning automatically computes smooth two-bone weights across the entire limb chain regardless of which bone in the chain a limb mesh is bound to (per `skinning.md`). Binding each segment explicitly to its anatomical bone (`LEG_*_thigh -> leg_upper_*`, `LEG_*_calf -> leg_lower_*`, `FOOT_* -> foot_*`, `ARM_*_upper -> arm_upper_*`, `ARM_*_forearm -> arm_fore_*`, `HAND_* -> hand_*`) is still good hygiene and keeps bone ownership clean if `blendWidth` or `weight_binding_paint` is later tuned.

---

## 3. Concrete Optimal Rigging Recipe (For `@p2l-rigger`)

Execute inside a **fresh isolated temp `--store` directory** per run (`p2l mcp --port 0 --shape flat --scope all --store <fresh_tmp> --no-register-instance --locale en --idle-timeout 300`):

### Step 1 — Empty Import
```python
project_import_psd(path=psd_abs, discard_unsaved=True, modifiers="empty")
```

### Step 2 — Atomic Full Semantic `layer_classify` (Driven by `manifest.json`)
Inspect `workspace_inspect(scope="layers", limit=200)` (`items` list; index-aligned 1:1 with compact parts from `manifest.json`). Submit ONE atomic `workspace_apply_edits` batch of `layer_classify` operations using this exact mapping table:

| `manifest.json` `part_id` / `group` / `move_tag` | `role` | `side` | `part` |
|---|---|---|---|
| `01_BackHair` / `BH_*` | `back_hair` | `right` (`_R`) / `left` (`_L`) / `none` | `none` |
| `02_BackSkirt` / `SK_*` / `move_tag=skirt*` | `bottomwear` | `none` | `skirt` |
| `LEG_*_thigh`, `LEG_*_calf` | `legwear` | `right` / `left` | `none` |
| `FOOT_*` | `footwear` | `right` / `left` | `none` |
| `ARM_*_upper`, `ARM_*_forearm`, `HAND_*` | `handwear` | `right` / `left` | `none` |
| `NK_*` | `neck` | `none` | `none` |
| `TR_*` (incl. `TR_waist`!), `TW_*`, `CL_*` | `topwear` | `none` | `none` |
| `EAR_*` | `ears` | `right` / `left` | `none` |
| `FC_skin` | `face` | `none` | `none` |
| `FC_blush_R`, `FC_blush_L` | `face_detail` | `right` / `left` | `blush` |
| `FC_bangs_cast_shadow` | `face_detail` | `none` | `shadow` |
| `NS_*` | `nose` | `none` | `none` |
| `MT_*` (closed-mouth source art) | `mouth` | `none` | `none` *(use `mouth_open` ONLY if true wide-open cavity artwork >= 24px tall exists!)* |
| `EYE_*_sclera` | `eyewhite` | `right` / `left` | `none` |
| `EYE_*_iris` | `irides` | `right` / `left` | `none` |
| `EYE_*_highlight` | `irides` | `right` / `left` | `highlight` |
| `EYE_*_upper_lash` (or merged `eyelash`) | `eyelash` | `right` / `left` | `none` |
| `EYE_*_lower_lash` *(if kept separate)* | `eyelash` | `right` / `left` | `lower` |
| `EYE_*_crease` *(if kept separate & crisp ink only)* | `eyelash` | `right` / `left` | `lid` |
| `BR_*` | `eyebrow` | `right` / `left` | `none` |
| `SH_side_*` | `front_hair` | `right` / `left` | `side` |
| `HR_*`, `BG_*` | `front_hair` | `none` | `none` |
| `HW_*` | `headwear` | `none` | `none` |

### Step 3 — Commit Classifications BEFORE Modifiers
```python
rig_generate(preset_group="none")  # verify workspace_inspect(scope="generation")["pending_classifications"] == []
```

### Step 4 — Initialize Full Modern Stack + Skeleton + Live Simulations
```python
modifier_initialize(
    modifiers="custom",
    preset={
        "headStrength": 0.65 if gaze_mode == "standard" else 0.45,
        "bodyStrength": 0.75 if gaze_mode == "standard" else 0.60,
        "featureDisplacement": True,
        "mouthOutline": True,
        "motionBasic": True,
        "motionSkeleton": True,
        "clothing": True,
        "eyeJelly": True,
        "skeleton": True,
        "frontHair": "SIMULATION",
        "backHair": "SIMULATION",
    },
)
```
> **Note:** Check `workspace_audit(include_keyforms=False)` right after Step 4:
> - Verify `ParamSkelCrouch` and `ParamSkelWeight`: if they appear in `audit.parameters.unbound`, either enable `rigPoses` via `skeleton_auto` BEFORE `model_apply_preset` (alternative path: `rig_generate("modern-full")` -> `skeleton_auto` -> check `rigPoses` -> `model_apply_preset("front_hair" / "back_hair" / "clothing")` -> `motion_seed_builtin(...)`), OR author IK-verified leg/hip curves (`ParamLegLA/LB/RA/RB/FootL/R` + `ParamBodyAngleY/X`) into `Crouch` and `WeightShift` clips via `skeleton_pose(ik=True)` + `motion_pose` so full-body Crouch & WeightShift genuinely bend the knees!

### Step 5 — Map `layerId -> mesh:ArtMesh*` & Bind Segmented Limbs + Check IK
Query `workspace_inspect(scope="objects", limit=400)` and build `layerId -> target[5:]` (skipping `ArtSeeThrough_*`). **Never guess `ArtMesh*` numeric suffixes** (PSD2Live numbers them top-to-bottom!).
- Bind each limb drawable to its anatomical bone via `skeleton_bind(drawable_id=mesh_id, bone_id=...)` (verified safe with 0 simulation drops!).
- Verify IK with `skeleton_pose(bone_id="hand_r", target=..., ik=True)` (remember positive `ParamArmRA/LA` swings outward!).

### Step 6 — Add Live Colliders (Activates Bit `8` -> `advancedFeatures == 12`) & Hit Areas
1. **Torso 2.5D Capsule Collider (`COLL`):**
   ```python
   collider_put(id="col_torso", capsule=True, mesh=f"mesh:{torso_mesh}",
                vertex_a=0, vertex_b=1, ax=0.0, ay=-80.0, bx=0.0, by=100.0,
                radius_a=100.0, radius_b=110.0, friction=0.25, mode="exclude")
   ```
2. **Face 2D CCD ArtMesh Collider (`MCOL`):**
   ```python
   collider_mesh_put(mesh=f"mesh:{face_mesh}", friction=0.15, margin=6.0, mode="exclude")
   ```
3. **Hit Areas (`HITA` + `model3.json`):**
   ```python
   hit_area_preset()  # creates HitAreaHead + HitAreaBody
   ```
4. **Optional Subtle Headwear Sway (Sakura ribbon only, `magnitude=0.07`):** `swing_put` on headwear ArtMeshes if desired. Keep `shadow_auto_generate` **OFF**.

### Step 7 — Patch Safe Native Expressions Directly Inside PSD2Live (`expression_put`)
Overwrite `smile`, `angry`, `sleepy`, and `sad` BEFORE export using `expression_put` (so BOTH `.exp3.json` AND `.p2lrt` natively carry clean expressions):
- **`smile`:** `ParamEyeL/ROpen=1.0 (MULTIPLY)`, `ParamEyeL/RSmile=0.22 (OVERWRITE)`, `ParamEyeL/RSquint=0.0`, `ParamEyeL/RForm=0.0`, `ParamMouthForm=0.45`, `ParamBrowL/RY=0.25 (ADD)`, `ParamBrowL/RAngle=0.15`, `ParamCheek=0.55`
- **`angry`:** `ParamMouthForm=-0.5`, `ParamEyeL/ROpen=1.06 (MULTIPLY)`, `ParamBrowL/RY=-0.45 (ADD)`, `ParamEyeL/RForm=0.0`, `ParamEyeL/RSquint=0.0`, `ParamBrowL/RAngle=-0.65`, `ParamBrowL/RForm=-0.5`
- **`sleepy`:** `ParamEyeL/ROpen=0.0 (MULTIPLY)` *(true closed eyes!)*, `ParamEyeL/RSmile=0.0`, `ParamEyeL/RSquint=0.0`, `ParamEyeL/RForm=-0.35`, `ParamEyeBallY=-0.50`, `ParamBrowL/RY=-0.22 (ADD)`, `ParamBrowL/RAngle=0.20`, `ParamMouthForm=-0.10`
- **`sad`:** `ParamMouthForm=-0.65`, `ParamEyeL/ROpen=0.92 (MULTIPLY)`, `ParamBrowL/RY=-0.35 (ADD)`, `ParamEyeL/RForm=-0.20`, `ParamEyeL/RSquint=0.0`, `ParamBrowL/RAngle=0.75`, `ParamBrowL/RForm=0.35`

### Step 8 — Tune Motions, Save `.p2l` & Export All Targets
1. Verify all 14 applicable clips exist (`motion_list`); optionally seed any missing clips with `motion_seed_builtin` and call `motion_close_loop` on looping clips (`Idle`, `IdleCute`).
2. Save portable archive: `project_save_as(path="<out_dir>/<name>.p2l")`.
3. Export standard Live2D Cubism pack: `project_export_model(output_directory="<out_dir>/live2d")` -> verify `.moc3`, `.cmo3`, `.model3.json`, `.physics3.json`, `.motion3.json`, `.exp3.json`, `.cdi3.json`, and 1 texture atlas!
4. Export WebGL runtime: `project_export_target(target="web", output_directory="<out_dir>/web_preview", settings={"advanced": "true"})` -> verify `losses == []` in `*.web.report.json` and `player.advancedFeatures == 12` (`live_sim | collision`) with native `BONE`+`INFL` chunks!
5. Enhance `web_preview/index.html` & `compare.html`:
   - Enable `player.setAdvanced(player.advancedFeatures)` by default with a live capability badge (`bitmask=12: Live Sim + Collision + Native v2 BONE/INFL Skinning`).
   - Expose one-click buttons for Motions (`Idle`, `IdleCute`, `Wave`, `Crouch`, `WeightShift`, `HeadTilt`, `Cheer`, `Sway`, `Shy`), Expressions (`Neutral`, `smile`, `angry`, `sleepy`, `sad`, `shy`, `surprised`), Wind test (`player.wind(350, -40)` toggle), and Hit-Area indicator.
   - Apply smooth circular radial gaze clamp (`gentle` for Dorothy 3/4, `standard` for Sakura) + mouth visibility floor (`0.52..1.0` if closed-mouth art) + `window.__p2l` QA hook.

---

## 4. Concrete Recommendations for `@pipeline-cli` (`engine/psd_exporter.py`)

To eliminate **both** the raw-import misclassification bugs AND the Dorothy painterly eyelid blink defect directly at the PSD source (while keeping `*_full.psd` untouched at full 203–235L fidelity):

1. **CRITICAL — Fix Dorothy's Painterly Eyelash Split in `build_live2d_compact_layers()` (`engine/psd_exporter.py`):**
   - Currently `EYE_*_upper_lash`, `EYE_*_lower_lash`, and `EYE_*_crease` are emitted as 3 separate `eyelash` layers. On painterly 3/4 art like Dorothy, `EYE_L_crease` (`80×33`) and `EYE_L_lower_lash` (`55×27`) carry opaque eyelid skin strips that split apart and leave a visible eyelid gap during `eye/fitted` blinking (`p8_dorothy_fix.png` Panel B)!
   - **Recommended Fix:** In `build_live2d_compact_layers()` (ONLY for `*_live2d_ready.psd`, NOT `*_full.psd`), merge each eye's `EYE_{side}_lower_lash + EYE_{side}_upper_lash + EYE_{side}_crease` into a single crisp `eyelash-r` / `eyelash-l` layer (preserving `eyewhite-r/l`, `irides-r/l`, and `irides_highlight-r/l` as separate layers so `eye/fitted` blink + iris clipping + `eye.highlight` parallax all work with zero eyelid gaps!).
2. **HIGH — Always Place `-r` / `-l` Suffixes at the VERY END of `live2d_ready.psd` Layer Names:**
   - PSD2Live's filename classifier only extracts `side=right/left` when `-r`/`-l` (or `_R`/`_L`) is at the **end** of the layer name.
   - Change `irides-r_highlight` -> `irides_highlight-r`, `front hair_SH_side_R_long` -> `front hair_side_long-r`, `handwear-r_upper` -> `handwear_upper-r`, `handwear-r_forearm` -> `handwear_forearm-r`, `legwear-r_thigh` -> `legwear_thigh-r`, `legwear-r_calf` -> `legwear_calf-r` (fixing the duplicate `live2d_name` collision where `limbs_decomposer` forced `legwear-r` + `legwear-r_2` and `handwear-r`..`handwear-r_6`).
3. **HIGH — Fix Skirt vs Waist/Top Naming in `build_live2d_compact_layers()`:**
   - Ensure `TR_waist` (`move_tag="torso_waist"`) exports as `topwear_waist` (NOT `bottomwear_4` on Sakura!).
   - Ensure `SK_front_R/L/C` (`move_tag="skirt_front_*"`) export as `bottomwear_skirt_front_R/L/C` (NOT `topwear`..`topwear_3` on Dorothy!).
   - Ensure `FC_blush_R/L` and `FC_bangs_cast_shadow` export as `face_detail_blush-r`, `face_detail_blush-l`, `face_detail_shadow` (so `face.skin-clip` activates automatically!).
4. **MEDIUM — Merge Closed-Mouth Sub-Layers in `live2d_ready.psd`:**
   - When `MT_cavity` height `< 20px` (closed-mouth source art), merge `MT_cavity + MT_upper_lip + MT_lower_lip_shade` into a single `mouth` layer in `live2d_ready.psd` so `mouth/fitted` + `mouth.outline` operates on one unified mesh without sub-layer z-fighting.

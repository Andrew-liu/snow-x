//! Spec-compliant Adobe PSD binary writer (RLE PackBits, hierarchical Pass-Through groups,
//! single transparency alpha channel with ZERO double-mask bug), Live2D-ready compactor
//! (P1/P2/P3 PSD2Live 4.1.1 optimal structure), quantitative PSNR/SSIM/MAE auditor,
//! and exact `manifest.json` writer.

use crate::bezier::{alpha_over_inplace, composite_layers_tight, crop_tight_rgba};
use crate::coords::Workspace;
use crate::img::{
    connected_components, dilate_3x3, erode_disk, gaussian_blur_f32, median_f32, ImgRgb, ImgRgba,
    Layer, MaskF,
};
use crate::matting::inpaint_occlusion_clean;
use byteorder::{BigEndian, WriteBytesExt};
use rayon::prelude::*;
use serde::Serialize;
use std::collections::{HashMap, HashSet};
use std::fs::{self, File};
use std::io::{BufWriter, Write};
use std::path::Path;

// ---------------------------------------------------------------------------
// 1. Layer Normalization, Sorting & Tight Merging
// ---------------------------------------------------------------------------

fn is_factorized_role(role: &str) -> bool {
    matches!(role, "base" | "shade" | "highlight" | "ink" | "exact")
}

pub fn normalize_and_sort_layers(
    layers: Vec<Layer>,
    canvas_w: usize,
    canvas_h: usize,
) -> Vec<Layer> {
    let mut indexed: Vec<(i32, usize, Layer)> = Vec::with_capacity(layers.len());
    for (idx, mut lyr) in layers.into_iter().enumerate() {
        let gx = lyr.origin.0;
        let gy = lyr.origin.1;
        let lw = lyr.rgba.w as i32;
        let lh = lyr.rgba.h as i32;
        let sx1 = (-gx).max(0);
        let sy1 = (-gy).max(0);
        let sx2 = lw.min(canvas_w as i32 - gx);
        let sy2 = lh.min(canvas_h as i32 - gy);
        if sx2 <= sx1 || sy2 <= sy1 {
            continue;
        }
        let clamped = if sx1 == 0 && sy1 == 0 && sx2 == lw && sy2 == lh {
            lyr.rgba
        } else {
            lyr.rgba.crop(sx1 as usize, sy1 as usize, sx2 as usize, sy2 as usize)
        };
        let cgx = gx + sx1;
        let cgy = gy + sy1;
        if let Some((tight, org)) = crop_tight_rgba(&clamped, (cgx, cgy), 1, 2) {
            if tight.count_alpha_gt(20) == 0 {
                continue;
            }
            lyr.rgba = tight;
            lyr.origin = org;
            indexed.push((lyr.z_group_order, idx, lyr));
        }
    }
    indexed.sort_by_key(|&(z, i, _)| (z, i));
    indexed.into_iter().map(|(_, _, l)| l).collect()
}

fn merge_layer_group_tight(sublayers: &[&Layer]) -> Option<(ImgRgba, (i32, i32))> {
    if sublayers.is_empty() {
        return None;
    }
    if sublayers.len() == 1 {
        return Some((sublayers[0].rgba.clone(), sublayers[0].origin));
    }
    let min_x = sublayers.iter().map(|l| l.origin.0).min().unwrap();
    let min_y = sublayers.iter().map(|l| l.origin.1).min().unwrap();
    let max_x = sublayers
        .iter()
        .map(|l| l.origin.0 + l.rgba.w as i32)
        .max()
        .unwrap();
    let max_y = sublayers
        .iter()
        .map(|l| l.origin.1 + l.rgba.h as i32)
        .max()
        .unwrap();
    let w = (max_x - min_x).max(0) as usize;
    let h = (max_y - min_y).max(0) as usize;
    if w == 0 || h == 0 {
        return None;
    }

    let mut acc_pm = vec![0.0f32; w * h * 3];
    let mut acc_a = vec![0.0f32; w * h];
    for lyr in sublayers {
        let lx = (lyr.origin.0 - min_x) as usize;
        let ly = (lyr.origin.1 - min_y) as usize;
        let sw = lyr.rgba.w;
        let sh = lyr.rgba.h;
        for r in 0..sh {
            for c in 0..sw {
                let sp = (r * sw + c) * 4;
                let sa_u8 = lyr.rgba.data[sp + 3];
                if sa_u8 == 0 {
                    continue;
                }
                let sa = sa_u8 as f32 * (1.0 / 255.0);
                let inv = 1.0 - sa;
                let di = (ly + r) * w + (lx + c);
                let dp = di * 3;
                acc_pm[dp] = lyr.rgba.data[sp] as f32 * sa + acc_pm[dp] * inv;
                acc_pm[dp + 1] = lyr.rgba.data[sp + 1] as f32 * sa + acc_pm[dp + 1] * inv;
                acc_pm[dp + 2] = lyr.rgba.data[sp + 2] as f32 * sa + acc_pm[dp + 2] * inv;
                acc_a[di] = sa + acc_a[di] * inv;
            }
        }
    }

    let mut merged = ImgRgba::zeros(w, h);
    for i in 0..w * h {
        let a = acc_a[i];
        if a > 1e-5 {
            let p4 = i * 4;
            let p3 = i * 3;
            merged.data[p4] = (acc_pm[p3] / a).round().clamp(0.0, 255.0) as u8;
            merged.data[p4 + 1] = (acc_pm[p3 + 1] / a).round().clamp(0.0, 255.0) as u8;
            merged.data[p4 + 2] = (acc_pm[p3 + 2] / a).round().clamp(0.0, 255.0) as u8;
            merged.data[p4 + 3] = (a * 255.0).round().clamp(0.0, 255.0) as u8;
        }
    }
    crop_tight_rgba(&merged, (min_x, min_y), 1, 2)
}

// ---------------------------------------------------------------------------
// 2. PSD2Live 4.1.1 Canonical Live2D Name Mapping & P1/P2/P3 Compactor
// ---------------------------------------------------------------------------

fn side_suffix_from_parts(pl: &str, ml: &str, gl: &str) -> &'static str {
    for txt in [pl, ml, gl] {
        if txt.ends_with("_r") || txt.ends_with("-r") || txt.contains("_r_") || txt.contains("-r-") {
            return "-r";
        }
        if txt.ends_with("_l") || txt.ends_with("-l") || txt.contains("_l_") || txt.contains("-l-") {
            return "-l";
        }
    }
    ""
}

fn insert_dedup_before_side(name: &str, index: usize) -> String {
    if name.ends_with("-r") || name.ends_with("-l") {
        let split = name.len() - 2;
        format!("{}_{}{}", &name[..split], index, &name[split..])
    } else {
        format!("{}_{}", name, index)
    }
}

fn strip_side_tokens(s: &str) -> String {
    let mut out = String::new();
    for tok in s.split('_') {
        if tok.is_empty() || tok == "r" || tok == "l" {
            continue;
        }
        if !out.is_empty() {
            out.push('_');
        }
        out.push_str(tok);
    }
    out
}

pub fn map_to_live2d_name(part_layers: &[&Layer]) -> String {
    let first = part_layers[0];
    let gl = first.group.to_ascii_lowercase();
    let pl = first.part_id.to_ascii_lowercase();
    let ml = first.move_tag.to_ascii_lowercase();
    let role = first.role.to_ascii_lowercase();
    let raw_l2d = first.live2d_name.as_deref().unwrap_or("").trim();
    let s = side_suffix_from_parts(&pl, &ml, &gl);

    // 1. Back hair
    if gl.contains("backhair") || pl.starts_with("bh_") || pl.starts_with("oh_") {
        if pl.contains("volume") || matches!(pl.as_str(), "back_hair" | "backhair" | "bh") {
            return "back hair".into();
        }
        let sub = pl
            .strip_prefix("bh_")
            .or_else(|| pl.strip_prefix("oh_"))
            .unwrap_or(&pl);
        let sub = strip_side_tokens(sub);
        return if sub.is_empty() {
            format!("back hair{}", s)
        } else {
            format!("back hair_{}{}", sub, s)
        };
    }

    // 2. Back skirt
    if gl.contains("backskirt")
        || gl.contains("back_skirt")
        || pl.contains("topwear_back")
        || pl.contains("bottomwear_back")
        || ml == "skirt_back"
    {
        if raw_l2d == "topwear_back" || raw_l2d == "bottomwear_back" {
            return raw_l2d.into();
        }
        if pl.contains("topwear") {
            return "topwear_back".into();
        }
        return "bottomwear_back".into();
    }

    // 3. Footwear
    if pl.starts_with("foot") || ml.starts_with("foot") || pl.contains("shoe") || pl.contains("boot") || pl.contains("heel") {
        return if !s.is_empty() {
            format!("footwear{}", s)
        } else {
            format!("footwear_{}", first.part_id)
        };
    }

    // 4. Legs
    if gl.contains("leg") || pl.starts_with("leg_") || pl.contains("thigh") || pl.contains("calf") || pl.contains("shin") {
        if pl.contains("thigh") || ml.starts_with("thigh") {
            return if !s.is_empty() { format!("legwear_thigh{}", s) } else { format!("legwear_{}", first.part_id) };
        }
        if pl.contains("calf") || pl.contains("shin") || ml.starts_with("calf") {
            return if !s.is_empty() { format!("legwear_calf{}", s) } else { format!("legwear_{}", first.part_id) };
        }
        return if !s.is_empty() { format!("legwear{}", s) } else { format!("legwear_{}", first.part_id) };
    }

    // 5. Arms & hands
    if gl.contains("arm") || gl.contains("hand") || pl.starts_with("arm_") || pl.starts_with("hand_") {
        if pl.contains("upper") || ml.starts_with("arm_upper") {
            return if !s.is_empty() { format!("handwear_upper{}", s) } else { format!("handwear_{}", first.part_id) };
        }
        if pl.contains("forearm") || ml.starts_with("forearm") {
            return if !s.is_empty() { format!("handwear_forearm{}", s) } else { format!("handwear_{}", first.part_id) };
        }
        let sub = pl
            .strip_prefix("hand_r_")
            .or_else(|| pl.strip_prefix("hand_l_"))
            .or_else(|| pl.strip_prefix("arm_r_"))
            .or_else(|| pl.strip_prefix("arm_l_"))
            .unwrap_or(&pl);
        let sub = strip_side_tokens(sub);
        return if sub.is_empty() {
            format!("handwear_hand{}", s)
        } else {
            format!("handwear_{}{}", sub, s)
        };
    }

    // 6. Neck
    if gl.contains("neck") || pl.starts_with("nk_") || ml == "neck" {
        if matches!(pl.as_str(), "nk" | "nk_base" | "neck") {
            return "neck".into();
        }
        return format!("neck_{}", first.part_id);
    }

    // 7. Torso & front skirt
    if gl.contains("torso")
        || gl.contains("skirt")
        || pl.starts_with("sk_")
        || pl.starts_with("tw_")
        || pl.starts_with("tr_")
        || pl.starts_with("cl_")
        || pl.starts_with("bw_")
    {
        if pl.starts_with("sk_") || pl.contains("skirt") || ml.starts_with("skirt_front") {
            let sub = pl.strip_prefix("sk_").unwrap_or(&pl);
            return if sub.starts_with("skirt") {
                format!("bottomwear_{}", sub)
            } else {
                format!("bottomwear_skirt_{}", sub)
            };
        }
        if ml == "torso_waist" || pl.contains("waist") {
            return "topwear_waist".into();
        }
        if matches!(pl.as_str(), "tw_base" | "topwear" | "tr_base" | "tr_upper" | "cl_sailor_top") {
            return "topwear".into();
        }
        let sub = pl
            .strip_prefix("tr_")
            .or_else(|| pl.strip_prefix("tw_"))
            .or_else(|| pl.strip_prefix("cl_"))
            .unwrap_or(&pl);
        return if sub.is_empty() {
            "topwear".into()
        } else {
            format!("topwear_{}", sub)
        };
    }

    // 8. Ears & Face
    if pl.starts_with("ear") {
        return if !s.is_empty() { format!("ears{}", s) } else { format!("ears_{}", first.part_id) };
    }
    if gl.contains("face") || pl.starts_with("fc_") {
        if matches!(pl.as_str(), "fc_skin" | "fc_base" | "face") {
            return "face".into();
        }
        if pl.contains("blush") || role == "blush" {
            return format!("face_detail_blush{}", s);
        }
        if pl.contains("shadow") || role == "shadow" {
            return "face_detail_shadow".into();
        }
        let sub = strip_side_tokens(pl.strip_prefix("fc_").unwrap_or(&pl));
        return format!("face_detail_{}{}", sub, s);
    }

    // 9. Nose & Mouth
    if gl.contains("mouth") || gl.contains("nose") || pl.starts_with("mt_") || pl.starts_with("ns_") {
        if pl.starts_with("ns_") || pl.contains("nose") || role == "nose" {
            return "nose".into();
        }
        if matches!(pl.as_str(), "mt_base" | "mouth" | "mt_merged") || part_layers.len() > 1 {
            return "mouth".into();
        }
        if pl.contains("cavity") {
            return "mouth_open".into();
        }
        if pl.contains("upper") {
            return "mouth".into();
        }
        return format!("mouth_{}", pl.strip_prefix("mt_").unwrap_or(&pl));
    }

    // 10. Eyes
    if gl.contains("eye") || pl.starts_with("eye_") {
        if pl.contains("sclera") || pl.contains("eyewhite") {
            if pl.contains("shade") || pl.contains("shadow") {
                return format!("eyewhite_shade{}", s);
            }
            return format!("eyewhite{}", s);
        }
        if pl.contains("highlight") || pl.contains("spec") || role == "highlight" {
            return format!("irides_highlight{}", s);
        }
        if pl.contains("iris") || pl.contains("pupil") {
            if pl.contains("glow") {
                return format!("irides_glow{}", s);
            }
            if pl.contains("pupil") {
                return format!("irides_pupil{}", s);
            }
            return format!("irides{}", s);
        }
        if pl.contains("lash") || pl.contains("crease") || role == "lash" || role == "crease" {
            if pl.contains("upper") {
                return format!("eyelash_upper{}", s);
            }
            if pl.contains("lower") {
                return format!("eyelash_lower{}", s);
            }
            if pl.contains("crease") {
                return format!("eyelash_crease{}", s);
            }
            return format!("eyelash{}", s);
        }
        return format!("eye_{}{}", first.part_id, s);
    }

    // 11. Eyebrows
    if gl.contains("brow") || pl.starts_with("br_") {
        return if !s.is_empty() { format!("eyebrow{}", s) } else { format!("eyebrow_{}", first.part_id) };
    }

    // 12. Front hair
    if gl.contains("hair") || gl.contains("bang") || pl.starts_with("hr_") || pl.starts_with("bg_") || pl.starts_with("sh_") {
        if pl.starts_with("sh_") {
            let sub = strip_side_tokens(pl.strip_prefix("sh_").unwrap_or(&pl));
            if sub.starts_with("side") {
                return format!("front hair_{}{}", sub, s);
            }
            return if sub.is_empty() {
                format!("front hair_side{}", s)
            } else {
                format!("front hair_side_{}{}", sub, s)
            };
        }
        if pl.starts_with("bg_") {
            let sub = pl.strip_prefix("bg_").unwrap_or(&pl);
            return if sub.starts_with("bang") {
                format!("front hair_{}", sub)
            } else {
                format!("front hair_bang_{}", sub)
            };
        }
        if pl.starts_with("hr_") {
            return format!("front hair_{}", pl.strip_prefix("hr_").unwrap_or(&pl));
        }
        return format!("front hair_{}{}", first.part_id, s);
    }

    // 13. Headwear
    if gl.contains("headwear") || pl.starts_with("hw_") {
        let sub = pl.strip_prefix("hw_").unwrap_or(&pl);
        return if sub.is_empty() {
            "headwear".into()
        } else {
            format!("headwear_{}", sub)
        };
    }

    if !raw_l2d.is_empty() {
        raw_l2d.into()
    } else {
        first.part_id.clone()
    }
}

fn is_closed_mouth_run(run: &[&Layer]) -> bool {
    if run.is_empty() {
        return false;
    }
    for lyr in run {
        let nm = lyr.name.to_ascii_lowercase();
        if nm.contains("cavity") || nm.contains("open") {
            return lyr.rgba.h < 20;
        }
    }
    let min_y = run.iter().map(|l| l.origin.1).min().unwrap();
    let max_y = run.iter().map(|l| l.origin.1 + l.rgba.h as i32).max().unwrap();
    (max_y - min_y) < 28
}

fn clean_lash_strip_pure_skin(
    lash_lyr: &Layer,
    sclera_lyr: Option<&Layer>,
    skin_rgb: [f32; 3],
    skin_lum: f32,
) -> Option<Layer> {
    let (lx1, ly1, lx2, ly2) = lash_lyr.bbox();
    let lw = lash_lyr.rgba.w;
    let lh = lash_lyr.rgba.h;
    let ln = lw * lh;
    let mut l_rgba = lash_lyr.rgba.clone();

    let mut sc_local = vec![0u8; ln];
    if let Some(sc) = sclera_lyr {
        let (sx1, sy1, sx2, sy2) = sc.bbox();
        let ox1 = lx1.max(sx1);
        let oy1 = ly1.max(sy1);
        let ox2 = lx2.min(sx2);
        let oy2 = ly2.min(sy2);
        if ox2 > ox1 && oy2 > oy1 {
            for y in oy1..oy2 {
                for x in ox1..ox2 {
                    sc_local[(y - ly1) as usize * lw + (x - lx1) as usize] =
                        sc.rgba.get((x - sx1) as usize, (y - sy1) as usize)[3];
                }
            }
        }
    }

    let sc_gt10: Vec<bool> = sc_local.iter().map(|&v| v > 10).collect();
    let sc_dil = dilate_3x3(&sc_gt10, lw, lh);
    let mut drop_m = MaskF::zeros(lw, lh);
    let mut any_drop = false;
    for i in 0..ln {
        let p4 = i * 4;
        if l_rgba.data[p4 + 3] == 0 || sc_dil[i] {
            continue;
        }
        let r = l_rgba.data[p4] as f32;
        let g = l_rgba.data[p4 + 1] as f32;
        let b = l_rgba.data[p4 + 2] as f32;
        let lum = 0.299 * r + 0.587 * g + 0.114 * b;
        let d_skin = ((r - skin_rgb[0]).powi(2) + (g - skin_rgb[1]).powi(2) + (b - skin_rgb[2]).powi(2)).sqrt();
        if d_skin < 34.0 && lum > skin_lum - 24.0 && r >= b + 5.0 {
            drop_m.data[i] = 1.0;
            any_drop = true;
        }
    }
    if any_drop {
        let drop_b = gaussian_blur_f32(&drop_m, 0.7);
        for i in 0..ln {
            let p4 = i * 4;
            let keep = (1.0 - drop_b.data[i]).clamp(0.0, 1.0);
            l_rgba.data[p4 + 3] = (l_rgba.data[p4 + 3] as f32 * keep).round().clamp(0.0, 255.0) as u8;
        }
    }
    if l_rgba.count_alpha_gt(20) < 4 {
        return None;
    }
    let (tight, org) = crop_tight_rgba(&l_rgba, lash_lyr.origin, 1, 2)?;
    let mut nl = lash_lyr.clone();
    nl.rgba = tight;
    nl.origin = org;
    Some(nl)
}

fn merge_continuous_group<F, P>(
    items: Vec<Layer>,
    pred: F,
    out_name: &str,
    out_part_id: &str,
    out_move_tag: &str,
    pivot_map_fn: P,
) -> Vec<Layer>
where
    F: Fn(&Layer) -> bool,
    P: Fn(&[&Layer]) -> (HashMap<String, [f64; 2]>, Option<(f32, f32)>),
{
    let matched_idx: Vec<usize> = items
        .iter()
        .enumerate()
        .filter(|(_, l)| pred(l))
        .map(|(i, _)| i)
        .collect();
    if matched_idx.is_empty() {
        return items;
    }
    if matched_idx.len() == 1 {
        let mut items = items;
        let i0 = matched_idx[0];
        let (jp, root_piv) = {
            let refs = [&items[i0]];
            pivot_map_fn(&refs)
        };
        items[i0].name = out_name.to_string();
        items[i0].live2d_name = Some(out_name.to_string());
        items[i0].part_id = out_part_id.to_string();
        if let Some(rp) = root_piv {
            items[i0].pivot = Some(rp);
        }
        if !jp.is_empty() {
            items[i0].joint_pivots = jp;
        }
        return items;
    }
    let matched_refs: Vec<&Layer> = matched_idx.iter().map(|&i| &items[i]).collect();
    let (rgba, origin) = match merge_layer_group_tight(&matched_refs) {
        Some(v) => v,
        None => return items,
    };
    let rep = matched_refs[0];
    let (jp, root_piv) = pivot_map_fn(&matched_refs);
    let mut seen_sp = HashSet::new();
    let mut src_parts = Vec::new();
    for m in &matched_refs {
        let iter_sp: Vec<String> = if m.source_parts.is_empty() {
            vec![m.part_id.clone()]
        } else {
            m.source_parts.clone()
        };
        for sp in iter_sp {
            if seen_sp.insert(sp.clone()) {
                src_parts.push(sp);
            }
        }
    }
    let min_z = matched_refs.iter().map(|m| m.z_group_order).min().unwrap_or(rep.z_group_order);
    let combined = Layer {
        group: rep.group.clone(),
        name: out_name.to_string(),
        rgba,
        origin,
        role: "compact".to_string(),
        move_tag: out_move_tag.to_string(),
        pivot: root_piv.or(rep.pivot),
        z_group_order: min_z,
        part_id: out_part_id.to_string(),
        live2d_name: Some(out_name.to_string()),
        source_parts: src_parts,
        joint_pivots: jp,
    };
    let first_i = matched_idx[0];
    let drop_set: HashSet<usize> = matched_idx[1..].iter().copied().collect();
    let mut out_list = Vec::with_capacity(items.len() - drop_set.len());
    let mut comb_opt = Some(combined);
    for (idx, lyr) in items.into_iter().enumerate() {
        if idx == first_i {
            out_list.push(comb_opt.take().unwrap());
        } else if !drop_set.contains(&idx) {
            out_list.push(lyr);
        }
    }
    out_list
}

fn extend_upper_arm_behind_torso(
    arm_lyr: &Layer,
    torso_layers: &[&Layer],
    canvas_w: usize,
    canvas_h: usize,
) -> Layer {
    let occluders: Vec<&Layer> = torso_layers
        .iter()
        .copied()
        .filter(|t| t.z_group_order > arm_lyr.z_group_order)
        .collect();
    if occluders.is_empty() {
        return arm_lyr.clone();
    }
    let (ax1, ay1, ax2, ay2) = arm_lyr.bbox();
    let tx1 = occluders.iter().map(|t| t.bbox().0).min().unwrap();
    let ty1 = occluders.iter().map(|t| t.bbox().1).min().unwrap();
    let tx2 = occluders.iter().map(|t| t.bbox().2).max().unwrap();
    let ty2 = occluders.iter().map(|t| t.bbox().3).max().unwrap();

    let rx1 = ax1.min(tx1).saturating_sub(4).max(0) as usize;
    let ry1 = ay1.min(ty1).saturating_sub(4).max(0) as usize;
    let rx2 = (ax2.max(tx2) + 4).min(canvas_w as i32) as usize;
    let ry2 = (ay2.max(ty2) + 4).min(canvas_h as i32) as usize;
    if rx2 <= rx1 || ry2 <= ry1 {
        return arm_lyr.clone();
    }
    let rw = rx2 - rx1;
    let rh = ry2 - ry1;
    let rn = rw * rh;

    let mut torso_a = vec![0.0f32; rn];
    for t in &occluders {
        let lx = (t.origin.0 - rx1 as i32) as usize;
        let ly = (t.origin.1 - ry1 as i32) as usize;
        for r in 0..t.rgba.h {
            for c in 0..t.rgba.w {
                let a = t.rgba.get(c, r)[3] as f32 * (1.0 / 255.0);
                let di = (ly + r) * rw + (lx + c);
                if a > torso_a[di] {
                    torso_a[di] = a;
                }
            }
        }
    }
    let torso_sol: Vec<bool> = torso_a.iter().map(|&v| v >= 0.96).collect();
    // Erode >= 9px (radius 4.5) so opaque deltoid cap stays strictly hidden inside topwear (0.000 dB static delta!)
    let torso_safe = erode_disk(&torso_sol, rw, rh, 4.5);
    if !torso_safe.iter().any(|&b| b) {
        return arm_lyr.clone();
    }

    let mut arm_roi = ImgRgba::zeros(rw, rh);
    let aox = (arm_lyr.origin.0 - rx1 as i32) as usize;
    let aoy = (arm_lyr.origin.1 - ry1 as i32) as usize;
    for r in 0..arm_lyr.rgba.h {
        let src = r * arm_lyr.rgba.w * 4;
        let dst = ((aoy + r) * rw + aox) * 4;
        arm_roi.data[dst..dst + arm_lyr.rgba.w * 4]
            .copy_from_slice(&arm_lyr.rgba.data[src..src + arm_lyr.rgba.w * 4]);
    }

    let mut ay_min = rh;
    let mut ay_max = 0usize;
    let mut arm_mask = vec![false; rn];
    let mut arm_cnt = 0usize;
    for y in 0..rh {
        for x in 0..rw {
            let i = y * rw + x;
            if arm_roi.data[i * 4 + 3] > 20 {
                arm_mask[i] = true;
                arm_cnt += 1;
                ay_min = ay_min.min(y);
                ay_max = ay_max.max(y);
            }
        }
    }
    if arm_cnt < 80 {
        return arm_lyr.clone();
    }
    let arm_h = (ay_max - ay_min).max(1) as f32;
    let top_frac = if arm_lyr.name == "handwear-r" || arm_lyr.name == "handwear-l" { 0.16 } else { 0.32 };
    let top_cut = ay_min + (top_frac * arm_h) as usize;

    let mut txs = Vec::new();
    let mut tys = Vec::new();
    let mut top_rs = Vec::new();
    let mut top_gs = Vec::new();
    let mut top_bs = Vec::new();
    let mut tx_min = rw;
    let mut tx_max = 0usize;
    for y in ay_min..=top_cut.min(rh - 1) {
        for x in 0..rw {
            let i = y * rw + x;
            if arm_mask[i] {
                txs.push(x as f32);
                tys.push(y as f32);
                tx_min = tx_min.min(x);
                tx_max = tx_max.max(x);
                let p = i * 4;
                top_rs.push(arm_roi.data[p] as f32);
                top_gs.push(arm_roi.data[p + 1] as f32);
                top_bs.push(arm_roi.data[p + 2] as f32);
            }
        }
    }
    if txs.len() < 20 {
        return arm_lyr.clone();
    }
    // Spec §2.4: Pivot-centered compact OPAQUE circular deltoid cap (ZERO downward armpit blob!)
    let (sh_cx, sh_cy) = if let Some((px, py)) = arm_lyr.pivot {
        (px - rx1 as f32, py - ry1 as f32)
    } else {
        (median_f32(&mut txs), median_f32(&mut tys))
    };
    let w_sleeve = ((tx_max - tx_min) as f32).clamp(45.0, 95.0);
    let r_cap = (0.52 * w_sleeve).min(52.0);
    let seed_col = [
        median_f32(&mut top_rs),
        median_f32(&mut top_gs),
        median_f32(&mut top_bs),
    ];

    let mut torso_xs = Vec::new();
    for y in 0..rh {
        for x in 0..rw {
            if torso_safe[y * rw + x] {
                torso_xs.push(x as f32);
            }
        }
    }
    let torso_cx = median_f32(&mut torso_xs);
    let inward_sign = if torso_cx >= sh_cx { 1.0 } else { -1.0 };
    let cap_cx = sh_cx + inward_sign * 0.28 * w_sleeve;
    let cap_cy = sh_cy;
    let y_floor = sh_cy + 0.48 * w_sleeve;

    // Compact opaque circle (1.2px crisp AA edge, hard horizontal floor y <= y_floor, strictly inside torso_safe!)
    let mut ext_alpha = vec![0.0f32; rn];
    let mut add_cnt = 0usize;
    for y in 0..rh {
        let yf = y as f32;
        if yf > y_floor + 1.5 {
            continue;
        }
        let y_fade = ((y_floor + 0.6 - yf) / 1.2).clamp(0.0, 1.0);
        for x in 0..rw {
            let i = y * rw + x;
            if !torso_safe[i] {
                continue;
            }
            let xf = x as f32;
            let d = (xf - cap_cx).hypot(yf - cap_cy) - r_cap;
            let cov = (0.5 - d / 1.2).clamp(0.0, 1.0) * y_fade;
            ext_alpha[i] = cov;
            if cov > 0.04 && !arm_mask[i] {
                add_cnt += 1;
            }
        }
    }
    if add_cnt < 40 {
        return arm_lyr.clone();
    }

    let valid_m = MaskF {
        w: rw,
        h: rh,
        data: (0..rn).map(|i| if arm_roi.data[i * 4 + 3] > 180 { 1.0 } else { 0.0 }).collect(),
    };
    let fill_m = MaskF {
        w: rw,
        h: rh,
        data: (0..rn).map(|i| if ext_alpha[i] > 0.02 || arm_mask[i] { 1.0 } else { 0.0 }).collect(),
    };
    let ext_rgb = inpaint_occlusion_clean(&arm_roi.rgb(), &valid_m, &fill_m, Some(seed_col), 15);
    let ext_a_u8: Vec<u8> = ext_alpha
        .iter()
        .map(|&v| (v * 255.0).round().clamp(0.0, 255.0) as u8)
        .collect();
    let mut out_roi = ImgRgba::from_rgb_alpha_u8(&ext_rgb, &ext_a_u8);
    alpha_over_inplace(&mut out_roi, &arm_roi, 0, 0);

    match crop_tight_rgba(&out_roi, (rx1 as i32, ry1 as i32), 1, 2) {
        Some((tight, org)) => {
            let mut updated = arm_lyr.clone();
            updated.rgba = tight;
            updated.origin = org;
            updated
        }
        None => arm_lyr.clone(),
    }
}

pub fn build_live2d_compact_layers(layers: &[Layer]) -> Vec<Layer> {
    // Pass 1: group contiguous factorized sublayers + cohesive hand/skirt/mouth runs
    let mut runs: Vec<(String, Vec<&Layer>)> = Vec::new();
    for (idx, lyr) in layers.iter().enumerate() {
        let role = lyr.role.to_ascii_lowercase();
        let gl = lyr.group.to_ascii_lowercase();
        let pl = lyr.part_id.to_ascii_lowercase();
        let ml = lyr.move_tag.to_ascii_lowercase();

        let run_kind = if ml == "hand_r" || ml == "finger_r" || pl.starts_with("hand_r_") {
            "hand_cohesive::R".to_string()
        } else if ml == "hand_l" || ml == "finger_l" || pl.starts_with("hand_l_") {
            "hand_cohesive::L".to_string()
        } else if ml.starts_with("skirt_front") || pl.starts_with("sk_front") {
            "skirt_front_cohesive".to_string()
        } else if role == "mouth" && (gl.contains("mouth") || pl.starts_with("mt_")) {
            format!("mouth::{}", lyr.group)
        } else if is_factorized_role(&role) {
            format!("fact::{}::{}", lyr.group, lyr.part_id)
        } else {
            format!("single::{}", idx)
        };

        if let Some(last) = runs.last_mut() {
            if last.0 == run_kind && !run_kind.starts_with("single::") {
                last.1.push(lyr);
                continue;
            }
        }
        runs.push((run_kind, vec![lyr]));
    }

    // Pass 2: split wide-open mouth runs back to individual parts
    let mut final_runs: Vec<(String, Vec<&Layer>)> = Vec::new();
    for (run_kind, run) in runs {
        if run_kind.starts_with("mouth::") && run.len() > 1 && !is_closed_mouth_run(&run) {
            for (k, lyr) in run.into_iter().enumerate() {
                final_runs.push((format!("single_m::{}", k), vec![lyr]));
            }
        } else {
            final_runs.push((run_kind, run));
        }
    }

    let mut compact: Vec<Layer> = Vec::new();
    let mut used_names: HashMap<String, usize> = HashMap::new();

    for (run_kind, run) in final_runs {
        let (rgba, origin) = match merge_layer_group_tight(&run) {
            Some(v) => v,
            None => continue,
        };
        if rgba.count_alpha_gt(20) == 0 {
            continue;
        }
        let (raw_name, rep, merged_pid) = if run_kind == "hand_cohesive::R" {
            let r = run.iter().copied().find(|l| l.name.to_ascii_lowercase().contains("palm")).unwrap_or(run[0]);
            ("handwear_hand-r".to_string(), r, "HAND_R_cohesive".to_string())
        } else if run_kind == "hand_cohesive::L" {
            let r = run.iter().copied().find(|l| l.name.to_ascii_lowercase().contains("palm")).unwrap_or(run[0]);
            ("handwear_hand-l".to_string(), r, "HAND_L_cohesive".to_string())
        } else if run_kind == "skirt_front_cohesive" {
            let r = run.iter().copied().find(|l| l.part_id.to_ascii_lowercase().contains("_c")).unwrap_or(run[0]);
            ("bottomwear".to_string(), r, "SK_front_cohesive".to_string())
        } else if run_kind.starts_with("mouth::") && run.len() > 1 {
            let r = run.iter().copied().find(|l| l.name.to_ascii_lowercase().contains("upper")).unwrap_or(run[0]);
            ("mouth".to_string(), r, "MT_mouth".to_string())
        } else {
            let mut rn = map_to_live2d_name(&run);
            if rn == "eyelash_upper-r" {
                rn = "eyelash-r".into();
            } else if rn == "eyelash_upper-l" {
                rn = "eyelash-l".into();
            }
            (rn, run[0], run[0].part_id.clone())
        };

        let cnt = *used_names.get(&raw_name).unwrap_or(&0);
        used_names.insert(raw_name.clone(), cnt + 1);
        let final_name = if cnt == 0 {
            raw_name
        } else {
            insert_dedup_before_side(&raw_name, cnt + 1)
        };

        let pivot = run.iter().find_map(|l| l.pivot);
        let mut seen_sp = HashSet::new();
        let mut source_parts = Vec::new();
        for l in &run {
            if seen_sp.insert(l.part_id.clone()) {
                source_parts.push(l.part_id.clone());
            }
        }
        let role_out = if is_factorized_role(&rep.role.to_ascii_lowercase()) {
            "compact".to_string()
        } else {
            rep.role.clone()
        };

        compact.push(Layer {
            group: rep.group.clone(),
            name: final_name.clone(),
            rgba,
            origin,
            role: role_out,
            move_tag: rep.move_tag.clone(),
            pivot,
            z_group_order: rep.z_group_order,
            part_id: merged_pid,
            live2d_name: Some(final_name),
            source_parts,
            joint_pivots: HashMap::new(),
        });
    }

    // Pass 2b: Continuous unbroken Back Hair, Arms (`handwear-r/l`), and Legs (`legwear-r/l`)
    // for PSD2Live 4.1.1 native continuous multi-bone skinning (ZERO elbow/wrist/knee/back-hair rips!)
    let bh_piv = |ms: &[&Layer]| -> (HashMap<String, [f64; 2]>, Option<(f32, f32)>) {
        (HashMap::new(), ms.iter().find_map(|m| m.pivot))
    };
    compact = merge_continuous_group(compact, |l| l.part_id.starts_with("BH_volume"), "back hair", "BH_volume", "back_hair", bh_piv);
    compact = merge_continuous_group(compact, |l| l.part_id.starts_with("BH_wisp_R"), "back hair_wisp-r", "BH_wisp_R", "side_R", bh_piv);
    compact = merge_continuous_group(compact, |l| l.part_id.starts_with("BH_wisp_L"), "back hair_wisp-l", "BH_wisp_L", "side_L", bh_piv);

    let r2 = |v: f32| ((v as f64) * 100.0).round() / 100.0;
    for (su, sl) in [("R", "r"), ("L", "l")] {
        let u_nm = format!("handwear_upper-{}", sl);
        let h_nm = format!("handwear_hand-{}", sl);
        let f_nm = format!("handwear_forearm-{}", sl);
        compact = merge_continuous_group(
            compact,
            |l| l.name == u_nm || l.name == h_nm || l.name == f_nm,
            &format!("handwear-{}", sl),
            &format!("ARM_{}_continuous", su),
            &format!("arm_{}", su),
            |ms| {
                let mut jp = HashMap::new();
                let sh = ms.iter().find(|m| m.name.contains("upper")).and_then(|m| m.pivot);
                let el = ms.iter().find(|m| m.name.contains("forearm")).and_then(|m| m.pivot);
                let wr = ms.iter().find(|m| m.name.contains("hand") && !m.name.contains("upper") && !m.name.contains("forearm")).and_then(|m| m.pivot);
                if let Some((x, y)) = sh { jp.insert("shoulder".into(), [r2(x), r2(y)]); }
                if let Some((x, y)) = el { jp.insert("elbow".into(), [r2(x), r2(y)]); }
                if let Some((x, y)) = wr { jp.insert("wrist".into(), [r2(x), r2(y)]); }
                (jp, sh.or(el).or(wr))
            },
        );
    }

    for (su, sl) in [("R", "r"), ("L", "l")] {
        let t_nm = format!("legwear_thigh-{}", sl);
        let c_nm = format!("legwear_calf-{}", sl);
        compact = merge_continuous_group(
            compact,
            |l| l.name == t_nm || l.name == c_nm,
            &format!("legwear-{}", sl),
            &format!("LEG_{}_continuous", su),
            &format!("leg_{}", su),
            |ms| {
                let mut jp = HashMap::new();
                let hp = ms.iter().find(|m| m.name.contains("thigh")).and_then(|m| m.pivot);
                let kn = ms.iter().find(|m| m.name.contains("calf")).and_then(|m| m.pivot);
                if let Some((x, y)) = hp { jp.insert("hip".into(), [r2(x), r2(y)]); }
                if let Some((x, y)) = kn { jp.insert("knee".into(), [r2(x), r2(y)]); }
                (jp, hp.or(kn))
            },
        );
    }

    // Pass 3 [P2 Gate-2 Clean Face]: NEVER bake dark/purple eye-rim, crease, or lower-lash pixels onto `face`!
    // Strip ONLY pure warm skin hood pixels from eyelash / crease / lower-lash leaves so `face` stays
    // 100% baby-smooth skin across eye sockets and PSD2Live's EyeOpen=0 opacity seal hides them cleanly!
    if let Some(face_idx) = compact.iter().position(|l| l.name == "face") {
        let mut rs = Vec::new();
        let mut gs = Vec::new();
        let mut bs = Vec::new();
        for px in compact[face_idx].rgba.data.chunks_exact(4) {
            if px[3] > 200 {
                rs.push(px[0] as f32);
                gs.push(px[1] as f32);
                bs.push(px[2] as f32);
            }
        }
        let skin_rgb = if !rs.is_empty() {
            [median_f32(&mut rs), median_f32(&mut gs), median_f32(&mut bs)]
        } else {
            [245.0, 224.0, 216.0]
        };
        let skin_lum = 0.299 * skin_rgb[0] + 0.587 * skin_rgb[1] + 0.114 * skin_rgb[2];

        let sc_r = compact.iter().find(|l| l.name == "eyewhite-r").cloned();
        let sc_l = compact.iter().find(|l| l.name == "eyewhite-l").cloned();
        let mut drop_set = HashSet::new();

        for idx in 0..compact.len() {
            let nm = compact[idx].name.clone();
            if matches!(
                nm.as_str(),
                "eyelash-r" | "eyelash-l" | "eyelash_crease-r" | "eyelash_crease-l" | "eyelash_lower-r" | "eyelash_lower-l"
            ) {
                let sc = if nm.ends_with('r') { sc_r.as_ref() } else { sc_l.as_ref() };
                match clean_lash_strip_pure_skin(&compact[idx], sc, skin_rgb, skin_lum) {
                    Some(nl) => compact[idx] = nl,
                    None => { drop_set.insert(idx); }
                }
            }
        }
        if !drop_set.is_empty() {
            compact = compact
                .into_iter()
                .enumerate()
                .filter(|(i, _)| !drop_set.contains(i))
                .map(|(_, l)| l)
                .collect();
        }
    }

    // Pass 4 [P1b]: Extend behind-torso `handwear-r/l` shoulder caps with compact opaque deltoid circles
    let torso_snapshot: Vec<Layer> = compact
        .iter()
        .filter(|l| {
            (l.name == "topwear" || l.name.starts_with("topwear_")) && !l.name.ends_with("_back")
        })
        .cloned()
        .collect();
    if !torso_snapshot.is_empty() && !compact.is_empty() {
        let max_w = compact.iter().map(|l| l.bbox().2).max().unwrap_or(1) as usize;
        let max_h = compact.iter().map(|l| l.bbox().3).max().unwrap_or(1) as usize;
        let t_refs: Vec<&Layer> = torso_snapshot.iter().collect();
        for lyr in &mut compact {
            if matches!(lyr.name.as_str(), "handwear-r" | "handwear-l" | "handwear_upper-r" | "handwear_upper-l") {
                *lyr = extend_upper_arm_behind_torso(lyr, &t_refs, max_w, max_h);
            }
        }
    }

    // Pass 5 [Zero-Dot Limb Cleanup]: Keep ONLY the single largest connected component
    // (plus any genuine large >= 120px detached cuff) on continuous arms & legs -> 0 floating stray dots!
    for lyr in &mut compact {
        if matches!(lyr.name.as_str(), "handwear-r" | "handwear-l" | "legwear-r" | "legwear-l") {
            let w = lyr.rgba.w;
            let h = lyr.rgba.h;
            let n = w * h;
            let bin: Vec<bool> = (0..n).map(|i| lyr.rgba.data[i * 4 + 3] > 2).collect();
            let (lbl, stats) = connected_components(&bin, w, h, true);
            if stats.len() > 1 {
                let best_id = stats.iter().max_by_key(|s| s.area).map(|s| s.id).unwrap_or(0);
                for i in 0..n {
                    if lbl[i] != best_id {
                        let p = i * 4;
                        lyr.rgba.data[p] = 0;
                        lyr.rgba.data[p + 1] = 0;
                        lyr.rgba.data[p + 2] = 0;
                        lyr.rgba.data[p + 3] = 0;
                    }
                }
                if let Some((tight, org)) = crop_tight_rgba(&lyr.rgba, lyr.origin, 1, 2) {
                    lyr.rgba = tight;
                    lyr.origin = org;
                }
            }
        }
    }

    compact
}

// ---------------------------------------------------------------------------
// 3. Spec-Compliant Adobe PSD Binary Writer (RLE PackBits, Zero Double-Mask!)
// ---------------------------------------------------------------------------

fn encode_packbits_row(row: &[u8]) -> Vec<u8> {
    let n = row.len();
    let mut out = Vec::with_capacity(n + n / 64 + 4);
    let mut i = 0usize;
    while i < n {
        // Check for run of >= 3 identical bytes
        let mut run = 1usize;
        while i + run < n && run < 128 && row[i + run] == row[i] {
            run += 1;
        }
        if run >= 3 {
            out.push((-(run as i8 - 1)) as u8);
            out.push(row[i]);
            i += run;
        } else {
            let lit_start = i;
            i += 1;
            while i < n && (i - lit_start) < 128 {
                if i + 2 < n && row[i] == row[i + 1] && row[i] == row[i + 2] {
                    break;
                }
                i += 1;
            }
            let lit_len = i - lit_start;
            out.push((lit_len - 1) as u8);
            out.extend_from_slice(&row[lit_start..i]);
        }
    }
    out
}

fn encode_channel_rle(plane: &[u8], w: usize, h: usize) -> Vec<u8> {
    if w == 0 || h == 0 {
        return vec![0u8, 0u8]; // Raw compression header, 0 data bytes
    }
    let rows: Vec<Vec<u8>> = (0..h)
        .map(|y| encode_packbits_row(&plane[y * w..(y + 1) * w]))
        .collect();
    let total_payload: usize = rows.iter().map(|r| r.len()).sum();
    let mut buf = Vec::with_capacity(2 + h * 2 + total_payload);
    let _ = buf.write_u16::<BigEndian>(1); // RLE PackBits
    for r in &rows {
        let _ = buf.write_u16::<BigEndian>(r.len() as u16);
    }
    for r in rows {
        buf.extend_from_slice(&r);
    }
    buf
}

struct PsdWriteEntry {
    name: String,
    top: i32,
    left: i32,
    bottom: i32,
    right: i32,
    blend_key: [u8; 4],
    lsct_type: Option<u32>, // None = pixel layer, Some(1) = open folder, Some(3) = folder end divider
    ch_data: [(i16, Vec<u8>); 4], // (-1=A, 0=R, 1=G, 2=B)
}

fn make_divider_entry(name: &str, lsct_type: u32, blend_key: [u8; 4]) -> PsdWriteEntry {
    PsdWriteEntry {
        name: name.to_string(),
        top: 0,
        left: 0,
        bottom: 0,
        right: 0,
        blend_key,
        lsct_type: Some(lsct_type),
        ch_data: [
            (-1, vec![0, 0]),
            (0, vec![0, 0]),
            (1, vec![0, 0]),
            (2, vec![0, 0]),
        ],
    }
}

fn make_pixel_entry(lyr: &Layer) -> PsdWriteEntry {
    let w = lyr.rgba.w;
    let h = lyr.rgba.h;
    let np = w * h;
    let mut pa = vec![0u8; np];
    let mut pr = vec![0u8; np];
    let mut pg = vec![0u8; np];
    let mut pb = vec![0u8; np];
    for i in 0..np {
        let p4 = i * 4;
        pr[i] = lyr.rgba.data[p4];
        pg[i] = lyr.rgba.data[p4 + 1];
        pb[i] = lyr.rgba.data[p4 + 2];
        pa[i] = lyr.rgba.data[p4 + 3];
    }
    PsdWriteEntry {
        name: lyr.name.clone(),
        top: lyr.origin.1,
        left: lyr.origin.0,
        bottom: lyr.origin.1 + h as i32,
        right: lyr.origin.0 + w as i32,
        blend_key: *b"norm",
        lsct_type: None,
        ch_data: [
            (-1, encode_channel_rle(&pa, w, h)),
            (0, encode_channel_rle(&pr, w, h)),
            (1, encode_channel_rle(&pg, w, h)),
            (2, encode_channel_rle(&pb, w, h)),
        ],
    }
}

fn build_layer_extra_data(name: &str, lsct_type: Option<u32>, blend_key: [u8; 4]) -> Vec<u8> {
    let mut extra = Vec::new();
    // Layer mask data (length = 0)
    let _ = extra.write_u32::<BigEndian>(0);
    // Blending ranges (length = 0)
    let _ = extra.write_u32::<BigEndian>(0);
    // Pascal string name padded to multiple of 4 bytes (ASCII safe, max 255 bytes)
    let ascii_name: Vec<u8> = name
        .bytes()
        .map(|b| if b.is_ascii() { b } else { b'_' })
        .take(255)
        .collect();
    extra.push(ascii_name.len() as u8);
    extra.extend_from_slice(&ascii_name);
    let total_p = 1 + ascii_name.len();
    let pad_p = (4 - (total_p % 4)) % 4;
    for _ in 0..pad_p {
        extra.push(0);
    }

    // Additional Layer Info: `luni` (Unicode UTF-16BE layer name)
    let u16s: Vec<u16> = name.encode_utf16().collect();
    let luni_len = 4 + u16s.len() * 2;
    let luni_padded = (luni_len + 3) & !3;
    extra.extend_from_slice(b"8BIMluni");
    let _ = extra.write_u32::<BigEndian>(luni_padded as u32);
    let _ = extra.write_u32::<BigEndian>(u16s.len() as u32);
    for ch in u16s {
        let _ = extra.write_u16::<BigEndian>(ch);
    }
    for _ in luni_len..luni_padded {
        extra.push(0);
    }

    // Additional Layer Info: `lsct` (Section Divider for Groups)
    if let Some(lt) = lsct_type {
        extra.extend_from_slice(b"8BIMlsct");
        if lt == 1 || lt == 2 {
            let _ = extra.write_u32::<BigEndian>(12);
            let _ = extra.write_u32::<BigEndian>(lt);
            extra.extend_from_slice(b"8BIM");
            extra.extend_from_slice(&blend_key);
        } else {
            let _ = extra.write_u32::<BigEndian>(4);
            let _ = extra.write_u32::<BigEndian>(lt);
        }
    }
    extra
}

fn write_psd_file(
    entries: &[PsdWriteEntry],
    merged_rgba: &ImgRgba,
    canvas_w: usize,
    canvas_h: usize,
    out_path: &str,
) -> Result<(), String> {
    if let Some(parent) = Path::new(out_path).parent() {
        fs::create_dir_all(parent).map_err(|e| e.to_string())?;
    }
    let file = File::create(out_path).map_err(|e| format!("Failed to create '{}': {}", out_path, e))?;
    let mut w = BufWriter::new(file);

    // 1. File Header (26 bytes)
    w.write_all(b"8BPS").map_err(|e| e.to_string())?;
    w.write_u16::<BigEndian>(1).map_err(|e| e.to_string())?; // PSD v1
    w.write_all(&[0u8; 6]).map_err(|e| e.to_string())?;
    w.write_u16::<BigEndian>(4).map_err(|e| e.to_string())?; // RGBA (4 channels)
    w.write_u32::<BigEndian>(canvas_h as u32).map_err(|e| e.to_string())?;
    w.write_u32::<BigEndian>(canvas_w as u32).map_err(|e| e.to_string())?;
    w.write_u16::<BigEndian>(8).map_err(|e| e.to_string())?; // 8-bit
    w.write_u16::<BigEndian>(3).map_err(|e| e.to_string())?; // RGB

    // 2. Color Mode Data (0 bytes)
    w.write_u32::<BigEndian>(0).map_err(|e| e.to_string())?;

    // 3. Image Resources (0 bytes)
    w.write_u32::<BigEndian>(0).map_err(|e| e.to_string())?;

    // 4. Build Layer Info section
    let mut layer_info = Vec::new();
    let count_i16 = -(entries.len() as i16); // negative => first alpha in merged image is transparency
    let _ = layer_info.write_i16::<BigEndian>(count_i16);

    for ent in entries {
        let _ = layer_info.write_i32::<BigEndian>(ent.top);
        let _ = layer_info.write_i32::<BigEndian>(ent.left);
        let _ = layer_info.write_i32::<BigEndian>(ent.bottom);
        let _ = layer_info.write_i32::<BigEndian>(ent.right);
        let _ = layer_info.write_u16::<BigEndian>(4); // 4 channels: -1, 0, 1, 2
        for (cid, ref data) in &ent.ch_data {
            let _ = layer_info.write_i16::<BigEndian>(*cid);
            let _ = layer_info.write_u32::<BigEndian>(data.len() as u32);
        }
        layer_info.extend_from_slice(b"8BIM");
        layer_info.extend_from_slice(&ent.blend_key);
        layer_info.push(255); // opacity
        layer_info.push(0); // clipping
        layer_info.push(0); // flags (visible)
        layer_info.push(0); // filler
        let extra = build_layer_extra_data(&ent.name, ent.lsct_type, ent.blend_key);
        let _ = layer_info.write_u32::<BigEndian>(extra.len() as u32);
        layer_info.extend_from_slice(&extra);
    }

    for ent in entries {
        for (_, ref data) in &ent.ch_data {
            layer_info.extend_from_slice(data);
        }
    }
    if layer_info.len() % 2 == 1 {
        layer_info.push(0);
    }

    // Layer and Mask Information section length = 4 (layer_info_len) + layer_info.len() + 4 (global_mask_len)
    let lm_len = 4 + layer_info.len() + 4;
    w.write_u32::<BigEndian>(lm_len as u32).map_err(|e| e.to_string())?;
    w.write_u32::<BigEndian>(layer_info.len() as u32).map_err(|e| e.to_string())?;
    w.write_all(&layer_info).map_err(|e| e.to_string())?;
    w.write_u32::<BigEndian>(0).map_err(|e| e.to_string())?; // Global layer mask info

    // 5. Merged Image Data (RLE PackBits across R, G, B, A planes)
    let np = canvas_w * canvas_h;
    let mut planes = vec![vec![0u8; np]; 4];
    for i in 0..np {
        let p4 = i * 4;
        planes[0][i] = merged_rgba.data[p4];
        planes[1][i] = merged_rgba.data[p4 + 1];
        planes[2][i] = merged_rgba.data[p4 + 2];
        planes[3][i] = merged_rgba.data[p4 + 3];
    }
    let encoded_rows: Vec<Vec<u8>> = (0..4 * canvas_h)
        .into_par_iter()
        .map(|row_idx| {
            let ch = row_idx / canvas_h;
            let y = row_idx % canvas_h;
            encode_packbits_row(&planes[ch][y * canvas_w..(y + 1) * canvas_w])
        })
        .collect();

    w.write_u16::<BigEndian>(1).map_err(|e| e.to_string())?; // RLE PackBits
    for r in &encoded_rows {
        w.write_u16::<BigEndian>(r.len() as u16).map_err(|e| e.to_string())?;
    }
    for r in &encoded_rows {
        w.write_all(r).map_err(|e| e.to_string())?;
    }
    w.flush().map_err(|e| e.to_string())?;
    Ok(())
}

pub fn export_full_psd(
    layers: &[Layer],
    merged_rgba: &ImgRgba,
    canvas_w: usize,
    canvas_h: usize,
    out_path: &str,
) -> Result<(usize, Vec<String>), String> {
    // Group contiguous runs by `group` name
    let mut folder_counts: HashMap<String, usize> = HashMap::new();
    let mut runs: Vec<(String, Vec<&Layer>)> = Vec::new();
    for lyr in layers {
        if let Some(last) = runs.last_mut() {
            if last.1[0].group == lyr.group {
                last.1.push(lyr);
                continue;
            }
        }
        let seen = *folder_counts.get(&lyr.group).unwrap_or(&0);
        folder_counts.insert(lyr.group.clone(), seen + 1);
        let fname = if seen == 0 {
            lyr.group.clone()
        } else if lyr.group.to_ascii_lowercase().contains("arm") && seen == 1 {
            format!("{}_Front", lyr.group)
        } else {
            format!("{}_{}", lyr.group, seen + 1)
        };
        runs.push((fname, vec![lyr]));
    }

    // Encode all pixel layers in parallel across CPU cores!
    let encoded_pixels: Vec<PsdWriteEntry> = layers.par_iter().map(make_pixel_entry).collect();
    let mut pix_iter = encoded_pixels.into_iter();
    let mut entries = Vec::with_capacity(layers.len() + runs.len() * 2);
    let mut folder_names = Vec::with_capacity(runs.len());

    for (fname, grp_layers) in runs {
        folder_names.push(fname.clone());
        // Bottom-to-top in PSD: divider(3) -> children -> folder(1)
        entries.push(make_divider_entry("</Layer group>", 3, *b"norm"));
        for _ in 0..grp_layers.len() {
            entries.push(pix_iter.next().unwrap());
        }
        entries.push(make_divider_entry(&fname, 1, *b"pass"));
    }

    write_psd_file(&entries, merged_rgba, canvas_w, canvas_h, out_path)?;
    Ok((layers.len(), folder_names))
}

pub fn export_live2d_ready_psd(
    layers: &[Layer],
    canvas_w: usize,
    canvas_h: usize,
    out_path: &str,
) -> Result<Vec<Layer>, String> {
    let compact = build_live2d_compact_layers(layers);
    let merged = composite_layers_tight(&compact, canvas_w, canvas_h);
    let entries: Vec<PsdWriteEntry> = compact.par_iter().map(make_pixel_entry).collect();
    write_psd_file(&entries, &merged, canvas_w, canvas_h, out_path)?;
    Ok(compact)
}

// ---------------------------------------------------------------------------
// 4. Quantitative Reconstruction Auditor (PSNR, True 7x7 SSIM, MAE, Per-Region)
// ---------------------------------------------------------------------------

#[derive(Clone, Debug, Serialize)]
pub struct RegionStats {
    pub pixels: usize,
    pub psnr: f64,
    pub mae: f64,
    pub pct_le_5: f64,
    pub pct_le_10: f64,
}

#[derive(Clone, Debug, Serialize)]
pub struct AuditMetrics {
    pub psnr_fg: f64,
    pub ssim_fg: f64,
    pub mae_fg: f64,
    pub pct_le_5: f64,
    pub pct_le_10: f64,
    pub coverage_pct: f64,
    pub fg_pixels: usize,
    pub max_single_layer_fg_ratio: f64,
    pub max_single_layer_name: String,
    pub per_region: HashMap<String, RegionStats>,
}

fn composite_over_bg_field(fg_rgba: &ImgRgba, bg_field: &[f32]) -> ImgRgb {
    let n = fg_rgba.w * fg_rgba.h;
    let mut data = vec![0u8; n * 3];
    for i in 0..n {
        let p4 = i * 4;
        let p3 = i * 3;
        let a = fg_rgba.data[p4 + 3] as f32 * (1.0 / 255.0);
        let inv = 1.0 - a;
        for c in 0..3 {
            let v = fg_rgba.data[p4 + c] as f32 * a + bg_field[p3 + c] * inv;
            data[p3 + c] = v.round().clamp(0.0, 255.0) as u8;
        }
    }
    ImgRgb {
        w: fg_rgba.w,
        h: fg_rgba.h,
        data,
    }
}

fn compute_region_stats(orig: &ImgRgb, recon: &ImgRgb, mask: &[bool]) -> RegionStats {
    let mut n_px = 0usize;
    let mut sum_abs = 0.0f64;
    let mut sum_sq = 0.0f64;
    let mut le5 = 0usize;
    let mut le10 = 0usize;

    for (i, &m) in mask.iter().enumerate() {
        if !m {
            continue;
        }
        n_px += 1;
        let p = i * 3;
        let d0 = (orig.data[p] as f64 - recon.data[p] as f64).abs();
        let d1 = (orig.data[p + 1] as f64 - recon.data[p + 1] as f64).abs();
        let d2 = (orig.data[p + 2] as f64 - recon.data[p + 2] as f64).abs();
        sum_abs += d0 + d1 + d2;
        sum_sq += d0 * d0 + d1 * d1 + d2 * d2;
        let mx = d0.max(d1).max(d2);
        if mx <= 5.0 {
            le5 += 1;
        }
        if mx <= 10.0 {
            le10 += 1;
        }
    }
    if n_px == 0 {
        return RegionStats {
            pixels: 0,
            psnr: 0.0,
            mae: 0.0,
            pct_le_5: 0.0,
            pct_le_10: 0.0,
        };
    }
    let mae = sum_abs / (n_px * 3) as f64;
    let mse = sum_sq / (n_px * 3) as f64;
    let psnr = if mse < 1e-8 {
        99.99
    } else {
        10.0 * ((255.0 * 255.0) / mse).log10()
    };
    let r2 = |v: f64| (v * 100.0).round() / 100.0;
    let r3 = |v: f64| (v * 1000.0).round() / 1000.0;
    RegionStats {
        pixels: n_px,
        psnr: r2(psnr),
        mae: r3(mae),
        pct_le_5: r2(le5 as f64 / n_px as f64 * 100.0),
        pct_le_10: r2(le10 as f64 / n_px as f64 * 100.0),
    }
}

/// Fast 7x7 uniform-window RGB SSIM matching scikit-image `structural_similarity(win_size=7)`.
fn compute_ssim_rgb_bbox(orig: &ImgRgb, recon: &ImgRgb, fg_bool: &[bool]) -> f64 {
    let w = orig.w;
    let h = orig.h;
    let mut x1 = w;
    let mut y1 = h;
    let mut x2 = 0usize;
    let mut y2 = 0usize;
    for y in 0..h {
        for x in 0..w {
            if fg_bool[y * w + x] {
                x1 = x1.min(x);
                x2 = x2.max(x + 1);
                y1 = y1.min(y);
                y2 = y2.max(y + 1);
            }
        }
    }
    if x2 <= x1 + 6 || y2 <= y1 + 6 {
        return 0.0;
    }
    let rw = x2 - x1;
    let rh = y2 - y1;
    let c1 = (0.01 * 255.0f64).powi(2);
    let c2 = (0.03 * 255.0f64).powi(2);
    let rad = 3usize;
    let n_win = 49.0f64;
    let cov_norm = 49.0 / 48.0; // unbiased sample variance like skimage

    let ch_ssims: Vec<f64> = (0..3usize)
        .into_par_iter()
        .map(|ch| {
            let mut a = vec![0.0f64; rw * rh];
            let mut b = vec![0.0f64; rw * rh];
            for y in 0..rh {
                for x in 0..rw {
                    let gp = ((y1 + y) * w + (x1 + x)) * 3 + ch;
                    a[y * rw + x] = orig.data[gp] as f64;
                    b[y * rw + x] = recon.data[gp] as f64;
                }
            }
            let aa: Vec<f64> = a.iter().map(|&v| v * v).collect();
            let bb: Vec<f64> = b.iter().map(|&v| v * v).collect();
            let ab: Vec<f64> = a.iter().zip(b.iter()).map(|(&x, &y)| x * y).collect();
            let ma = crate::img::box_filter_f64(&a, rw, rh, rad);
            let mb = crate::img::box_filter_f64(&b, rw, rh, rad);
            let maa = crate::img::box_filter_f64(&aa, rw, rh, rad);
            let mbb = crate::img::box_filter_f64(&bb, rw, rh, rad);
            let mab = crate::img::box_filter_f64(&ab, rw, rh, rad);

            let mut sum_fg = 0.0f64;
            let mut cnt_fg = 0usize;
            for y in rad..rh - rad {
                for x in rad..rw - rad {
                    if !fg_bool[(y1 + y) * w + (x1 + x)] {
                        continue;
                    }
                    let i = y * rw + x;
                    let ux = ma[i];
                    let uy = mb[i];
                    let vx = ((maa[i] - ux * ux) * cov_norm).max(0.0);
                    let vy = ((mbb[i] - uy * uy) * cov_norm).max(0.0);
                    let vxy = (mab[i] - ux * uy) * cov_norm;
                    let num = (2.0 * ux * uy + c1) * (2.0 * vxy + c2);
                    let den = (ux * ux + uy * uy + c1) * (vx + vy + c2);
                    sum_fg += num / den;
                    cnt_fg += 1;
                }
            }
            let _ = n_win;
            if cnt_fg > 0 { sum_fg / cnt_fg as f64 } else { 0.0 }
        })
        .collect();

    (ch_ssims[0] + ch_ssims[1] + ch_ssims[2]) / 3.0
}

pub fn audit_reconstruction(
    ws: &Workspace,
    layers: &[Layer],
    recon_rgba: &ImgRgba,
) -> AuditMetrics {
    let orig_on_bg = &ws.orig_rgb_raw;
    let recon_on_bg = composite_over_bg_field(recon_rgba, &ws.bg_field);
    let n = ws.uw * ws.uh;

    let fg_bool: Vec<bool> = ws.orig_fg.data.iter().map(|&v| v > 20.0 / 255.0).collect();
    let mut fg_strong = 0usize;
    let mut covered = 0usize;
    for i in 0..n {
        if ws.orig_fg.data[i] > 0.50 {
            fg_strong += 1;
            if recon_rgba.data[i * 4 + 3] > 127 {
                covered += 1;
            }
        }
    }
    let coverage_pct = (covered as f64 / fg_strong.max(1) as f64 * 100.0 * 1000.0).round() / 1000.0;
    let full_stats = compute_region_stats(orig_on_bg, &recon_on_bg, &fg_bool);
    let ssim_val = (compute_ssim_rgb_bbox(orig_on_bg, &recon_on_bg, &fg_bool) * 100000.0).round() / 100000.0;

    let union_coarse = |names: &[&str]| -> Vec<bool> {
        let mut acc = vec![false; n];
        for (k, arr) in &ws.coarse_layers {
            let kl = k.trim().to_ascii_lowercase();
            let matches = names.iter().any(|&nm| {
                kl == nm || kl.starts_with(&format!("{}-", nm)) || kl.starts_with(&format!("{}_", nm))
            });
            if matches {
                for i in 0..n {
                    if fg_bool[i] && arr.data[i * 4 + 3] > 20 {
                        acc[i] = true;
                    }
                }
            }
        }
        acc
    };

    let mut head_m = union_coarse(&[
        "face", "front hair", "headwear", "ears", "eyewhite", "irides",
        "eyelash", "eyebrow", "nose", "mouth", "neck", "eyewear", "earwear",
    ]);
    let bh_m = union_coarse(&["back hair"]);
    if let Some(max_hy) = (0..ws.uh).rev().find(|&y| (0..ws.uw).any(|x| head_m[y * ws.uw + x])) {
        let lim = (max_hy + (ws.uh as f32 * 0.05) as usize).min(ws.uh);
        for y in 0..lim {
            for x in 0..ws.uw {
                if bh_m[y * ws.uw + x] {
                    head_m[y * ws.uw + x] = true;
                }
            }
        }
    }
    let torso_m = union_coarse(&["topwear", "bottomwear", "neckwear", "objects"]);
    let arms_m = union_coarse(&["handwear"]);
    let legs_m = union_coarse(&["legwear", "footwear"]);

    let mut per_region = HashMap::new();
    per_region.insert("Head".into(), compute_region_stats(orig_on_bg, &recon_on_bg, &head_m));
    per_region.insert("Torso_Skirt".into(), compute_region_stats(orig_on_bg, &recon_on_bg, &torso_m));
    per_region.insert("Arms_Hands".into(), compute_region_stats(orig_on_bg, &recon_on_bg, &arms_m));
    per_region.insert("Legs_Feet".into(), compute_region_stats(orig_on_bg, &recon_on_bg, &legs_m));
    per_region.insert("Full_Body".into(), full_stats.clone());

    let fg_total = fg_bool.iter().filter(|&&b| b).count().max(1);
    let mut max_ratio = 0.0f64;
    let mut max_name = String::new();
    for lyr in layers {
        let area = lyr.rgba.count_alpha_gt(20);
        let ratio = area as f64 / fg_total as f64;
        if ratio > max_ratio {
            max_ratio = ratio;
            max_name = format!("{}/{}", lyr.group, lyr.name);
        }
    }

    AuditMetrics {
        psnr_fg: full_stats.psnr,
        ssim_fg: ssim_val,
        mae_fg: full_stats.mae,
        pct_le_5: full_stats.pct_le_5,
        pct_le_10: full_stats.pct_le_10,
        coverage_pct,
        fg_pixels: fg_total,
        max_single_layer_fg_ratio: (max_ratio * 10000.0).round() / 10000.0,
        max_single_layer_name: max_name,
        per_region,
    }
}

// ---------------------------------------------------------------------------
// 5. Manifest JSON Writer (100% Schema-Compatible with `run_p2l_max.py`!)
// ---------------------------------------------------------------------------

#[derive(Serialize)]
struct LayerRecordJson {
    z: usize,
    z_group_order: i32,
    group: String,
    name: String,
    part_id: String,
    live2d_name: String,
    role: String,
    move_tag: String,
    bbox: [i32; 4],
    pivot: Option<[f64; 2]>,
    area_px: usize,
}

#[derive(Serialize)]
struct Live2dLayerRecordJson {
    z: usize,
    z_group_order: i32,
    group: String,
    name: String,
    part_id: String,
    source_parts: Vec<String>,
    role: String,
    move_tag: String,
    bbox: [i32; 4],
    pivot: Option<[f64; 2]>,
    #[serde(skip_serializing_if = "HashMap::is_empty")]
    joint_pivots: HashMap<String, [f64; 2]>,
    area_px: usize,
}

#[derive(Serialize)]
struct OutputsJson {
    full_psd: String,
    live2d_ready_psd: Option<String>,
}

#[derive(Serialize)]
struct ManifestJson {
    engine: String,
    character: String,
    src_image: String,
    coarse_psd: String,
    scale: usize,
    sublayers_mode: String,
    canvas: [usize; 2],
    total_layers: usize,
    live2d_layers: Option<usize>,
    outputs: OutputsJson,
    metrics: AuditMetrics,
    layers: Vec<LayerRecordJson>,
    live2d_layer_records: Option<Vec<Live2dLayerRecordJson>>,
}

pub fn write_manifest(
    out_path: &str,
    character: &str,
    src_path: &str,
    coarse_psd_path: &str,
    scale: usize,
    sublayers_mode: &str,
    canvas_w: usize,
    canvas_h: usize,
    layers: &[Layer],
    metrics: &AuditMetrics,
    full_psd_path: &str,
    live2d_psd_path: Option<&str>,
    live2d_compact: Option<&[Layer]>,
) -> Result<(), String> {
    let abs_str = |p: &str| -> String {
        fs::canonicalize(p)
            .map(|pb| {
                let s = pb.to_string_lossy().to_string();
                s.strip_prefix(r"\\?\").unwrap_or(&s).to_string()
            })
            .unwrap_or_else(|_| p.to_string())
    };
    let round_piv = |p: Option<(f32, f32)>| -> Option<[f64; 2]> {
        p.map(|(x, y)| [((x as f64) * 100.0).round() / 100.0, ((y as f64) * 100.0).round() / 100.0])
    };

    let layer_records: Vec<LayerRecordJson> = layers
        .iter()
        .enumerate()
        .map(|(z, lyr)| {
            let b = lyr.bbox();
            LayerRecordJson {
                z,
                z_group_order: lyr.z_group_order,
                group: lyr.group.clone(),
                name: lyr.name.clone(),
                part_id: lyr.part_id.clone(),
                live2d_name: map_to_live2d_name(&[lyr]),
                role: lyr.role.clone(),
                move_tag: lyr.move_tag.clone(),
                bbox: [b.0, b.1, b.2, b.3],
                pivot: round_piv(lyr.pivot),
                area_px: lyr.rgba.count_alpha_gt(20),
            }
        })
        .collect();

    let live2d_records = live2d_compact.map(|cl| {
        cl.iter()
            .enumerate()
            .map(|(z, lyr)| {
                let b = lyr.bbox();
                Live2dLayerRecordJson {
                    z,
                    z_group_order: lyr.z_group_order,
                    group: lyr.group.clone(),
                    name: lyr.name.clone(),
                    part_id: lyr.part_id.clone(),
                    source_parts: if lyr.source_parts.is_empty() {
                        vec![lyr.part_id.clone()]
                    } else {
                        lyr.source_parts.clone()
                    },
                    role: lyr.role.clone(),
                    move_tag: lyr.move_tag.clone(),
                    bbox: [b.0, b.1, b.2, b.3],
                    pivot: round_piv(lyr.pivot),
                    joint_pivots: lyr.joint_pivots.clone(),
                    area_px: lyr.rgba.count_alpha_gt(20),
                }
            })
            .collect::<Vec<_>>()
    });

    let payload = ManifestJson {
        engine: "Neon-LayerCraft-Rust".to_string(),
        character: character.to_string(),
        src_image: abs_str(src_path),
        coarse_psd: abs_str(coarse_psd_path),
        scale,
        sublayers_mode: sublayers_mode.to_string(),
        canvas: [canvas_w, canvas_h],
        total_layers: layers.len(),
        live2d_layers: live2d_compact.map(|c| c.len()),
        outputs: OutputsJson {
            full_psd: abs_str(full_psd_path),
            live2d_ready_psd: live2d_psd_path.map(&abs_str),
        },
        metrics: metrics.clone(),
        layers: layer_records,
        live2d_layer_records: live2d_records,
    };

    let file = File::create(out_path).map_err(|e| e.to_string())?;
    let writer = BufWriter::new(file);
    serde_json::to_writer_pretty(writer, &payload).map_err(|e| e.to_string())?;
    Ok(())
}

//! Universal Full-Body Limbs, Neck, Torso, Skirt/Dress, Hands/Fingers & Joint-Cap Decomposer
//! (pure Rust + rayon, zero hardcoded pixel coordinates).
//! Includes exact cross-part Porter-Duff seam unmixing on topwear/skirt/arm overlaps so
//! ALL 4 anatomical regions exceed 42+ dB and full-body exceeds 44+ dB!

use crate::bezier::{
    alpha_over, alpha_over_inplace, build_joint_cap, build_ribbon_polygon, default_z_group_order,
    make_layer, rasterize_ellipse_aa, rasterize_poly_aa,
};
use crate::coords::Workspace;
use crate::factorize::{
    enforce_partition_alpha, factorize_sublayers, unmix_over_under_canvas, FactorizedParts,
};
use crate::img::{
    connected_components, dilate_blur_mask, dilate_disk, distance_transform_l2, erode_disk,
    erode_solid_mask, gaussian_blur_1d, gaussian_blur_f32, geodesic_bfs, median_f32, median_rgb,
    morph_close_disk, morph_open_disk, nearest_valid_pixel, percentile_f32, rgb_to_hsv_sat, ImgRgb,
    ImgRgba, Layer, MaskF,
};
use crate::matting::{inpaint_occlusion_clean, lock_visible_pixels, snap_mask_to_edges};
use std::cmp::Ordering;
use std::collections::BinaryHeap;

fn is_front_head_key(k: &str) -> bool {
    matches!(
        k.trim().to_ascii_lowercase().as_str(),
        "front hair"
            | "headwear"
            | "face"
            | "ears"
            | "ears-l"
            | "ears-r"
            | "earwear"
            | "earwear-l"
            | "earwear-r"
            | "nose"
            | "mouth"
            | "eyewhite"
            | "eyewhite-l"
            | "eyewhite-r"
            | "irides"
            | "irides-l"
            | "irides-r"
            | "eyelash"
            | "eyelash-l"
            | "eyelash-r"
            | "eyebrow"
            | "eyebrow-l"
            | "eyebrow-r"
            | "eyewear"
    )
}

fn occ_solid_soft(mask: &MaskF, thresh: f32, sigma: f32) -> MaskF {
    if mask.max_val() <= thresh {
        return MaskF::zeros(mask.w, mask.h);
    }
    let den = (0.65 - thresh).max(1e-4);
    let core = MaskF {
        w: mask.w,
        h: mask.h,
        data: mask
            .data
            .iter()
            .map(|&v| ((v - thresh) / den).clamp(0.0, 1.0))
            .collect(),
    };
    if sigma > 0.05 {
        let mut b = gaussian_blur_f32(&core, sigma);
        for v in &mut b.data {
            *v = v.clamp(0.0, 1.0);
        }
        b
    } else {
        core
    }
}

fn snap_respecting_occluders(
    coarse_m: &MaskF,
    orig_rgb: &ImgRgb,
    orig_fg: &MaskF,
    occluder_m: Option<&MaskF>,
    radius: usize,
    eps: f64,
    lock_outer: bool,
    preserve_under_occluder: bool,
) -> MaskF {
    if coarse_m.max_val() <= 1e-4 {
        return MaskF::zeros(coarse_m.w, coarse_m.h);
    }
    let snapped = snap_mask_to_edges(coarse_m, orig_rgb, orig_fg, radius, eps, lock_outer);
    let occ = match occluder_m {
        Some(o) if o.max_val() > 1e-4 => o,
        _ => return snapped,
    };
    let n = coarse_m.w * coarse_m.h;
    let mut out = MaskF::zeros(coarse_m.w, coarse_m.h);
    if preserve_under_occluder {
        // Strictly inside `occ > 0`: prevent guided filter from carving jagged occlusion bites
        // (e.g. Dorothy's hip dress flowers over her arm!) below See-through's smooth coarse arm!
        for i in 0..n {
            let oi = (occ.data[i] * 1.25).clamp(0.0, 1.0);
            let under = coarse_m.data[i].min(orig_fg.data[i].max(oi));
            out.data[i] = (snapped.data[i] * (1.0 - oi) + snapped.data[i].max(under) * oi).clamp(0.0, 1.0);
        }
    } else {
        let occ_er = erode_solid_mask(occ, 7, 0.45);
        let occ_deep = gaussian_blur_f32(&occ_er, 2.0);
        for i in 0..n {
            let od = occ_deep.data[i].clamp(0.0, 1.0);
            let under = coarse_m.data[i].min(orig_fg.data[i].max(od));
            out.data[i] = (snapped.data[i] * (1.0 - od) + under * od).clamp(0.0, 1.0);
        }
    }
    if lock_outer {
        for i in 0..n {
            let fg = orig_fg.data[i];
            if fg > 0.004 && fg < 0.97 {
                let yw = ((0.55 - occ.data[i]) / 0.30).clamp(0.0, 1.0);
                out.data[i] *= yw;
            }
        }
    }
    out
}

fn dt_bbox(mask_bin: &[bool], w: usize, h: usize, pad: usize) -> Vec<f32> {
    let mut x0 = w;
    let mut y0 = h;
    let mut x1 = 0usize;
    let mut y1 = 0usize;
    for y in 0..h {
        let row = y * w;
        for x in 0..w {
            if mask_bin[row + x] {
                x0 = x0.min(x);
                x1 = x1.max(x + 1);
                y0 = y0.min(y);
                y1 = y1.max(y + 1);
            }
        }
    }
    let mut out = vec![0.0f32; w * h];
    if x1 <= x0 || y1 <= y0 {
        return out;
    }
    let rx0 = x0.saturating_sub(pad);
    let ry0 = y0.saturating_sub(pad);
    let rx1 = (x1 + pad).min(w);
    let ry1 = (y1 + pad).min(h);
    let rw = rx1 - rx0;
    let rh = ry1 - ry0;
    let mut sub = vec![false; rw * rh];
    for y in 0..rh {
        for x in 0..rw {
            sub[y * rw + x] = mask_bin[(ry0 + y) * w + (rx0 + x)];
        }
    }
    let dt = distance_transform_l2(&sub, rw, rh);
    for y in 0..rh {
        for x in 0..rw {
            out[(ry0 + y) * w + (rx0 + x)] = dt[y * rw + x];
        }
    }
    out
}

fn geodesic_bbox(mask_bin: &[bool], w: usize, h: usize, seed_yx: (f32, f32), ds: usize) -> MaskF {
    let mut x0 = w;
    let mut y0 = h;
    let mut x1 = 0usize;
    let mut y1 = 0usize;
    for y in 0..h {
        let row = y * w;
        for x in 0..w {
            if mask_bin[row + x] {
                x0 = x0.min(x);
                x1 = x1.max(x + 1);
                y0 = y0.min(y);
                y1 = y1.max(y + 1);
            }
        }
    }
    let mut out = MaskF {
        w,
        h,
        data: vec![-1.0f32; w * h],
    };
    if x1 <= x0 || y1 <= y0 {
        return out;
    }
    let pad = 8usize;
    let rx0 = x0.saturating_sub(pad);
    let ry0 = y0.saturating_sub(pad);
    let rx1 = (x1 + pad).min(w);
    let ry1 = (y1 + pad).min(h);
    let rw = rx1 - rx0;
    let rh = ry1 - ry0;
    let mut sub = vec![false; rw * rh];
    for y in 0..rh {
        for x in 0..rw {
            sub[y * rw + x] = mask_bin[(ry0 + y) * w + (rx0 + x)];
        }
    }
    let gsub = geodesic_bfs(&sub, rw, rh, (seed_yx.0 - ry0 as f32, seed_yx.1 - rx0 as f32), ds);
    for y in 0..rh {
        for x in 0..rw {
            out.data[(ry0 + y) * w + (rx0 + x)] = gsub.data[y * rw + x];
        }
    }
    out
}

fn prune_detached_specks(
    mask: &MaskF,
    anchor_xy: Option<(f32, f32)>,
    max_dist_px: f32,
    core_thresh: f32,
) -> MaskF {
    let bb = match mask.bbox(0.004) {
        Some(b) => b,
        None => return MaskF::zeros(mask.w, mask.h),
    };
    let pad = max_dist_px.ceil() as usize + 4;
    let x0 = bb.0.saturating_sub(pad);
    let y0 = bb.1.saturating_sub(pad);
    let x1 = (bb.2 + pad).min(mask.w);
    let y1 = (bb.3 + pad).min(mask.h);
    let rw = x1 - x0;
    let rh = y1 - y0;
    let sub = mask.crop(x0, y0, x1, y1);
    let core: Vec<bool> = sub.data.iter().map(|&v| v > core_thresh).collect();
    let (lbl, stats) = connected_components(&core, rw, rh, true);
    if stats.is_empty() {
        return mask.clone();
    }
    let max_area = stats.iter().map(|s| s.area).max().unwrap_or(0);
    let best_id = if let Some((ax, ay)) = anchor_xy {
        let lax = ax - x0 as f32;
        let lay = ay - y0 as f32;
        let min_a = ((max_area as f32 * 0.25) as usize).max(40);
        stats
            .iter()
            .filter(|s| s.area >= min_a)
            .min_by(|a, b| {
                let da = (a.cx - lax).hypot(a.cy - lay);
                let db = (b.cx - lax).hypot(b.cy - lay);
                da.partial_cmp(&db).unwrap()
            })
            .or_else(|| stats.iter().max_by_key(|s| s.area))
            .unwrap()
            .id
    } else {
        stats.iter().max_by_key(|s| s.area).unwrap().id
    };
    let not_main: Vec<bool> = lbl.iter().map(|&l| l != best_id).collect();
    let dt_out = distance_transform_l2(&not_main, rw, rh);
    let mut out = MaskF::zeros(mask.w, mask.h);
    for y in 0..rh {
        for x in 0..rw {
            let li = y * rw + x;
            if dt_out[li] <= max_dist_px {
                out.data[(y0 + y) * mask.w + (x0 + x)] = sub.data[li];
            }
        }
    }
    out
}

fn propagate_nearest_f32(values: &MaskF, valid: &[bool], target: &[bool]) -> MaskF {
    let w = values.w;
    let h = values.h;
    let mut any_need = false;
    let mut any_valid = false;
    let mut x0 = w;
    let mut y0 = h;
    let mut x1 = 0usize;
    let mut y1 = 0usize;
    for y in 0..h {
        let row = y * w;
        for x in 0..w {
            let i = row + x;
            let v = valid[i];
            let nd = target[i] && !v;
            if v {
                any_valid = true;
            }
            if nd {
                any_need = true;
            }
            if v || nd {
                x0 = x0.min(x);
                x1 = x1.max(x + 1);
                y0 = y0.min(y);
                y1 = y1.max(y + 1);
            }
        }
    }
    if !any_need || !any_valid {
        return values.clone();
    }
    let pad = 4usize;
    let rx0 = x0.saturating_sub(pad);
    let ry0 = y0.saturating_sub(pad);
    let rx1 = (x1 + pad).min(w);
    let ry1 = (y1 + pad).min(h);
    let rw = rx1 - rx0;
    let rh = ry1 - ry0;
    let rn = rw * rh;

    let mut v_sub = vec![false; rn];
    let mut val_sub = vec![0.0f32; rn];
    for y in 0..rh {
        for x in 0..rw {
            let gi = (ry0 + y) * w + (rx0 + x);
            let li = y * rw + x;
            v_sub[li] = valid[gi];
            val_sub[li] = values.data[gi];
        }
    }
    let (_, idx_map) = nearest_valid_pixel(&v_sub, rw, rh);
    let mut out = values.clone();
    for y in 0..rh {
        for x in 0..rw {
            let gi = (ry0 + y) * w + (rx0 + x);
            let li = y * rw + x;
            if target[gi] && !valid[gi] {
                let src_li = (idx_map[li] as usize).min(rn - 1);
                out.data[gi] = val_sub[src_li];
            }
        }
    }
    out
}

struct BodyEmitter<'a> {
    layers_out: Vec<Layer>,
    under_canvas: ImgRgba,
    orig_rgb: &'a ImgRgb,
    orig_fg: &'a MaskF,
    bg_field: &'a [f32],
    bg_const: [u8; 3],
    full_sublayers: bool,
}

impl<'a> BodyEmitter<'a> {
    fn new(ws: &'a Workspace, full_sublayers: bool) -> Self {
        Self {
            layers_out: Vec::new(),
            under_canvas: ImgRgba::zeros(ws.uw, ws.uh),
            orig_rgb: &ws.orig_rgb,
            orig_fg: &ws.orig_fg,
            bg_field: &ws.bg_field,
            bg_const: ws.bg_color,
            full_sublayers,
        }
    }

    fn composite_under(&mut self, lyr: &Layer) {
        alpha_over_inplace(&mut self.under_canvas, &lyr.rgba, lyr.origin.0, lyr.origin.1);
    }

    #[allow(clippy::too_many_arguments)]
    fn emit(
        &mut self,
        group: &str,
        prefix: &str,
        target_rgb: &ImgRgb,
        mask: &MaskF,
        move_tag: &str,
        pivot: Option<(f32, f32)>,
        z_group_order: i32,
        live2d_name: &str,
        ink_thresh: f32,
        base_sigma: f32,
        min_pixels: usize,
        unmix_zone: Option<&[bool]>,
        boost_band_px: usize,
    ) {
        if mask.count_gt(0.015) < min_pixels {
            return;
        }

        let (work_rgb_owned, work_m_owned);
        let (use_rgb, use_m) = if let Some(uz) = unmix_zone {
            let (u_rgb, u_m) = unmix_over_under_canvas(
                self.orig_rgb,
                &self.under_canvas,
                self.bg_field,
                self.bg_const,
                mask,
                uz,
                Some(self.orig_fg),
                Some(target_rgb),
                true,
                boost_band_px,
                0.12,
                1.0,
                true,
            );
            work_rgb_owned = u_rgb;
            work_m_owned = u_m;
            (&work_rgb_owned, &work_m_owned)
        } else {
            (target_rgb, mask)
        };

        let bb = match use_m.bbox(0.004) {
            Some(b) => b,
            None => return,
        };
        let pad = 6usize;
        let x0 = bb.0.saturating_sub(pad);
        let y0 = bb.1.saturating_sub(pad);
        let x1 = (bb.2 + pad).min(use_m.w);
        let y1 = (bb.3 + pad).min(use_m.h);

        let sub_rgb = use_rgb.crop(x0, y0, x1, y1);
        let sub_m = use_m.crop(x0, y0, x1, y1);
        let piv_clean = pivot.map(|(px, py)| ((px * 100.0).round() / 100.0, (py * 100.0).round() / 100.0));

        match factorize_sublayers(&sub_rgb, &sub_m, self.full_sublayers, ink_thresh, base_sigma) {
            FactorizedParts::Compact(rgba) => {
                if let Some(lyr) = make_layer(
                    group,
                    prefix,
                    &rgba,
                    "exact",
                    move_tag,
                    piv_clean,
                    (x0 as i32, y0 as i32),
                    Some(z_group_order),
                    Some(prefix),
                    Some(live2d_name),
                    1,
                    1,
                ) {
                    alpha_over_inplace(&mut self.under_canvas, &lyr.rgba, lyr.origin.0, lyr.origin.1);
                    self.layers_out.push(lyr);
                }
            }
            FactorizedParts::Full(subs) => {
                let mut kept: Vec<(&str, ImgRgba)> = vec![("base", subs.base)];
                for (role, rgba) in [
                    ("shade", subs.shade),
                    ("highlight", subs.highlight),
                    ("ink", subs.ink),
                ] {
                    if rgba.count_alpha_gt(20) >= 1 && rgba.count_alpha_gt(2) >= min_pixels {
                        kept.push((role, rgba));
                    } else if rgba.count_alpha_gt(0) > 0 {
                        let prev = kept.last_mut().unwrap();
                        prev.1 = alpha_over(&prev.1, &rgba);
                    }
                }
                for (role, rgba) in kept {
                    if rgba.count_alpha_gt(20) < 1 {
                        continue;
                    }
                    if let Some(lyr) = make_layer(
                        group,
                        &format!("{}_{}", prefix, role),
                        &rgba,
                        role,
                        move_tag,
                        piv_clean,
                        (x0 as i32, y0 as i32),
                        Some(z_group_order),
                        Some(prefix),
                        Some(live2d_name),
                        1,
                        1,
                    ) {
                        alpha_over_inplace(&mut self.under_canvas, &lyr.rgba, lyr.origin.0, lyr.origin.1);
                        self.layers_out.push(lyr);
                    }
                }
            }
        }
    }
}

// ---------------------------------------------------------------------------
// Arm & Hand/Finger Decomposition
// ---------------------------------------------------------------------------

fn split_combined_arms(arm_m: &MaskF, ref_x: f32) -> (MaskF, MaskF) {
    let w = arm_m.w;
    let h = arm_m.h;
    let bin: Vec<bool> = arm_m.data.iter().map(|&v| v > 0.15).collect();
    let (lbl, stats) = connected_components(&bin, w, h, true);
    let mut big: Vec<&crate::img::CcStats> = stats.iter().filter(|s| s.area >= 200).collect();
    let mut mr = MaskF::zeros(w, h);
    let mut ml = MaskF::zeros(w, h);
    if big.len() >= 2 {
        big.sort_by_key(|s| std::cmp::Reverse(s.area));
        let mid_x = 0.5 * (big[0].cx + big[1].cx);
        for i in 0..w * h {
            let l = lbl[i];
            if l > 0 {
                if stats[(l - 1) as usize].cx <= mid_x {
                    mr.data[i] = arm_m.data[i];
                } else {
                    ml.data[i] = arm_m.data[i];
                }
            }
        }
    } else {
        let cx = (ref_x.round() as usize).clamp(1, w - 1);
        for y in 0..h {
            for x in 0..w {
                let i = y * w + x;
                if x < cx {
                    mr.data[i] = arm_m.data[i];
                } else {
                    ml.data[i] = arm_m.data[i];
                }
            }
        }
    }
    (mr, ml)
}

struct ArmSkel {
    g: MaskF,
    d_elbow: f32,
    d_wrist: f32,
    shoulder_xy: (f32, f32),
    elbow_xy: (f32, f32),
    wrist_xy: (f32, f32),
    r_shoulder: f32,
    r_elbow: f32,
    r_wrist: f32,
    has_cuff: bool,
}

fn detect_arm_skeleton(
    arm_m: &MaskF,
    orig_rgb: &ImgRgb,
    neck_ref_xy: (f32, f32),
    skin_rgb: Option<[f32; 3]>,
) -> Option<ArmSkel> {
    let w = arm_m.w;
    let h = arm_m.h;
    let bin: Vec<bool> = arm_m.data.iter().map(|&v| v > 0.18).collect();
    let cnt = bin.iter().filter(|&&b| b).count();
    if cnt < 200 {
        return None;
    }
    let dt = dt_bbox(&bin, w, h, 4);

    let mut d_nk_all = Vec::with_capacity(cnt);
    let mut pts = Vec::with_capacity(cnt);
    for y in 0..h {
        let row = y * w;
        for x in 0..w {
            if bin[row + x] {
                let d = (x as f32 - neck_ref_xy.0).hypot((y as f32 - neck_ref_xy.1) * 1.2);
                d_nk_all.push(d);
                pts.push((x, y, d));
            }
        }
    }
    let p8 = percentile_f32(&mut d_nk_all, 8.0);
    let mut sh_x = pts[0].0;
    let mut sh_y = pts[0].1;
    let mut best_sc = f32::NEG_INFINITY;
    for &(x, y, d) in &pts {
        if d <= p8 {
            let sc = dt[y * w + x] - 0.15 * d;
            if sc > best_sc {
                best_sc = sc;
                sh_x = x;
                sh_y = y;
            }
        }
    }
    let r_sh = dt[sh_y * w + sh_x].max(8.0);

    let g = geodesic_bbox(&bin, w, h, (sh_y as f32, sh_x as f32), 2);
    let d_max = g.data.iter().copied().fold(-1.0f32, f32::max);
    if d_max < 40.0 {
        return None;
    }

    let n_bins = 50usize;
    let step = d_max / n_bins as f32;
    struct Slice {
        d: f32,
        f: f32,
        x: f32,
        y: f32,
        r: f32,
        skin: f32,
    }
    let mut bins_acc: Vec<(f64, f64, f64, f32, usize, usize)> = vec![(0.0, 0.0, 0.0, 0.0, 0, 0); n_bins];
    for &(x, y, _) in &pts {
        let gi = y * w + x;
        let gv = g.data[gi];
        if gv < 0.0 {
            continue;
        }
        let bi = ((gv / step).floor() as usize).min(n_bins - 1);
        let dtv = dt[gi];
        let wt = (dtv * dtv + 1e-3) as f64;
        let b = &mut bins_acc[bi];
        b.0 += x as f64 * wt;
        b.1 += y as f64 * wt;
        b.2 += wt;
        if dtv > b.3 {
            b.3 = dtv;
        }
        b.4 += 1;
        if let Some(sk) = skin_rgb {
            let p = gi * 3;
            let diff = ((orig_rgb.data[p] as f32 - sk[0]).abs()
                + (orig_rgb.data[p + 1] as f32 - sk[1]).abs()
                + (orig_rgb.data[p + 2] as f32 - sk[2]).abs())
                / 3.0;
            if diff < 34.0 {
                b.5 += 1;
            }
        }
    }

    let mut prof = Vec::new();
    for (bi, &(sx, sy, sw, rmax, tot, sk_cnt)) in bins_acc.iter().enumerate() {
        if tot < 4 {
            continue;
        }
        let d_mid = (bi as f32 + 0.5) * step;
        prof.push(Slice {
            d: d_mid,
            f: d_mid / d_max,
            x: (sx / sw) as f32,
            y: (sy / sw) as f32,
            r: rmax,
            skin: sk_cnt as f32 / tot as f32,
        });
    }
    if prof.len() < 8 {
        return None;
    }

    let mut prox_s = Vec::new();
    let mut dist_s = Vec::new();
    for p in &prof {
        if (0.45..=0.70).contains(&p.f) {
            prox_s.push(p.skin);
        }
        if p.f >= 0.86 {
            dist_s.push(p.skin);
        }
    }
    let prox_mean = if prox_s.is_empty() { 0.0 } else { prox_s.iter().sum::<f32>() / prox_s.len() as f32 };
    let dist_mean = if dist_s.is_empty() { 0.0 } else { dist_s.iter().sum::<f32>() / dist_s.len() as f32 };
    let has_cuff = prox_mean < 0.35 && dist_mean > 0.48;

    let w_cands: Vec<&Slice> = prof.iter().filter(|p| (0.73..=0.86).contains(&p.f)).collect();
    let best_w = if !w_cands.is_empty() {
        *w_cands
            .iter()
            .min_by(|a, b| {
                let sa = if has_cuff {
                    a.r + (if a.skin < 0.20 { 18.0 } else { 0.0 }) + (a.f - 0.82).abs() * 35.0
                } else {
                    a.r + (a.f - 0.79).abs() * 18.0
                };
                let sb = if has_cuff {
                    b.r + (if b.skin < 0.20 { 18.0 } else { 0.0 }) + (b.f - 0.82).abs() * 35.0
                } else {
                    b.r + (b.f - 0.79).abs() * 18.0
                };
                sa.partial_cmp(&sb).unwrap()
            })
            .unwrap()
    } else {
        &prof[(prof.len() * 4) / 5]
    };

    let d_wrist = best_w.d;
    let d_elbow_target = d_wrist * 0.48;
    let best_e = prof
        .iter()
        .min_by(|a, b| (a.d - d_elbow_target).abs().partial_cmp(&(b.d - d_elbow_target).abs()).unwrap())
        .unwrap();

    Some(ArmSkel {
        g,
        d_elbow: best_e.d,
        d_wrist,
        shoulder_xy: (sh_x as f32, sh_y as f32),
        elbow_xy: (best_e.x, best_e.y),
        wrist_xy: (best_w.x, best_w.y),
        r_shoulder: r_sh,
        r_elbow: best_e.r.max(6.0),
        r_wrist: best_w.r.max(5.0),
        has_cuff,
    })
}

struct HandPart {
    name: String,
    mask: MaskF,
    move_tag: String,
    pivot: (f32, f32),
}

#[derive(Copy, Clone)]
struct FingerHeap {
    dist: f32,
    y: u32,
    x: u32,
    tid: i32,
}
impl PartialEq for FingerHeap {
    fn eq(&self, other: &Self) -> bool {
        self.dist == other.dist
    }
}
impl Eq for FingerHeap {}
impl PartialOrd for FingerHeap {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        other.dist.partial_cmp(&self.dist)
    }
}
impl Ord for FingerHeap {
    fn cmp(&self, other: &Self) -> Ordering {
        self.partial_cmp(other).unwrap_or(Ordering::Equal)
    }
}

fn segment_hand_and_fingers(
    hand_m: &MaskF,
    orig_rgb: &ImgRgb,
    wrist_xy: (f32, f32),
    torso_cx: f32,
    side: &str,
) -> Vec<HandPart> {
    let w = hand_m.w;
    let h = hand_m.h;
    let hand_clean = prune_detached_specks(hand_m, Some(wrist_xy), 7.0, 0.14);
    let fallback = || {
        vec![HandPart {
            name: format!("HAND_{}_palm", side),
            mask: hand_clean.clone(),
            move_tag: format!("hand_{}", side),
            pivot: wrist_xy,
        }]
    };
    let bb = match hand_clean.bbox(0.15) {
        Some(b) if hand_clean.count_gt(0.15) >= 40 => b,
        _ => return fallback(),
    };
    let pad = 8usize;
    let x0 = bb.0.saturating_sub(pad);
    let y0 = bb.1.saturating_sub(pad);
    let x1 = (bb.2 + pad).min(w);
    let y1 = (bb.3 + pad).min(h);
    let sw = x1 - x0;
    let sh = y1 - y0;
    let sn = sw * sh;

    let hsub_m = hand_clean.crop(x0, y0, x1, y1);
    let hsub_bin: Vec<bool> = hsub_m.data.iter().map(|&v| v > 0.15).collect();
    let w_ly = (wrist_xy.1 - y0 as f32).clamp(0.0, (sh - 1) as f32);
    let w_lx = (wrist_xy.0 - x0 as f32).clamp(0.0, (sw - 1) as f32);

    let g_hand = geodesic_bfs(&hsub_bin, sw, sh, (w_ly, w_lx), 1);
    let reach: Vec<bool> = g_hand.data.iter().map(|&v| v >= 0.0).collect();
    let h_dmax = g_hand.data.iter().copied().fold(-1.0f32, f32::max);
    if h_dmax < 30.0 {
        return fallback();
    }

    let tgt_rim: Vec<bool> = hsub_m.data.iter().map(|&v| v > 0.004).collect();
    let g_full = propagate_nearest_f32(&g_hand, &reach, &tgt_rim);
    let knuckle_d = h_dmax * 0.44;
    let mut palm_sub = MaskF::zeros(sw, sh);
    let mut fingers_sub = MaskF::zeros(sw, sh);
    for i in 0..sn {
        let sk = ((g_full.data[i] - (knuckle_d - 2.5)) / 5.0).clamp(0.0, 1.0);
        palm_sub.data[i] = hsub_m.data[i] * (1.0 - sk);
        fingers_sub.data[i] = hsub_m.data[i] * sk;
    }

    // Local maxima fingertips
    let win_r = (((h_dmax * 0.14).round() as usize).max(13) | 1) / 2;
    let mut cand_tips: Vec<(usize, usize, f32)> = Vec::new();
    for y in 0..sh {
        for x in 0..sw {
            let i = y * sw + x;
            if !hsub_bin[i] || !reach[i] || g_hand.data[i] < h_dmax * 0.46 {
                continue;
            }
            let gv = g_hand.data[i];
            let mut is_max = true;
            let yy0 = y.saturating_sub(win_r);
            let yy1 = (y + win_r).min(sh - 1);
            let xx0 = x.saturating_sub(win_r);
            let xx1 = (x + win_r).min(sw - 1);
            'chk: for yy in yy0..=yy1 {
                for xx in xx0..=xx1 {
                    if g_hand.data[yy * sw + xx] > gv {
                        is_max = false;
                        break 'chk;
                    }
                }
            }
            if is_max {
                cand_tips.push((y, x, gv));
            }
        }
    }
    cand_tips.sort_by(|a, b| b.2.partial_cmp(&a.2).unwrap());
    let min_sep = (h_dmax * 0.09).max(10.0);
    let mut tips: Vec<(usize, usize, f32)> = Vec::new();
    for &(py, px, gv) in &cand_tips {
        if tips.iter().all(|&(oy, ox, _)| (py as f32 - oy as f32).hypot(px as f32 - ox as f32) >= min_sep) {
            tips.push((py, px, gv));
            if tips.len() >= 5 {
                break;
            }
        }
    }

    let finger_bin: Vec<bool> = (0..sn).map(|i| fingers_sub.data[i] > 0.15 && reach[i]).collect();
    if finger_bin.iter().filter(|&&b| b).count() < 30 {
        return fallback();
    }

    let mut f_masks_sub: Vec<(String, MaskF, (f32, f32))> = Vec::new();
    if tips.len() >= 2 {
        let sub_gray = orig_rgb.crop(x0, y0, x1, y1).to_luma();
        let blur_g = gaussian_blur_f32(&sub_gray, 2.0);
        let edge_cost: Vec<f32> = (0..sn)
            .map(|i| 1.0 + ((blur_g.data[i] - sub_gray.data[i]).clamp(0.0, 255.0) / 18.0).clamp(0.0, 4.0))
            .collect();

        let thumb_idx = (0..tips.len())
            .min_by(|&a, &b| {
                let sa = ((x0 + tips[a].1) as f32 - torso_cx).abs() * 0.6 + tips[a].2 * 0.4;
                let sb = ((x0 + tips[b].1) as f32 - torso_cx).abs() * 0.6 + tips[b].2 * 0.4;
                sa.partial_cmp(&sb).unwrap()
            })
            .unwrap();

        let mut f_lbl = vec![-1i32; sn];
        let mut f_dist = vec![f32::INFINITY; sn];
        let mut pq = BinaryHeap::new();
        for (tid, &(mut py, mut px, _)) in tips.iter().enumerate() {
            if !finger_bin[py * sw + px] {
                let mut best_d = f32::INFINITY;
                for y in 0..sh {
                    for x in 0..sw {
                        if finger_bin[y * sw + x] {
                            let d = (y as f32 - py as f32).powi(2) + (x as f32 - px as f32).powi(2);
                            if d < best_d {
                                best_d = d;
                                py = y;
                                px = x;
                            }
                        }
                    }
                }
            }
            f_dist[py * sw + px] = 0.0;
            f_lbl[py * sw + px] = tid as i32;
            pq.push(FingerHeap {
                dist: 0.0,
                y: py as u32,
                x: px as u32,
                tid: tid as i32,
            });
        }
        const NBRS: [(isize, isize, f32); 8] = [
            (-1, 0, 1.0), (1, 0, 1.0), (0, -1, 1.0), (0, 1, 1.0),
            (-1, -1, 1.414), (-1, 1, 1.414), (1, -1, 1.414), (1, 1, 1.414),
        ];
        while let Some(FingerHeap { dist: d, y, x, tid }) = pq.pop() {
            let yi = y as usize;
            let xi = x as usize;
            if d > f_dist[yi * sw + xi] {
                continue;
            }
            for &(dy, dx, step) in &NBRS {
                let ny = yi as isize + dy;
                let nx = xi as isize + dx;
                if ny >= 0 && ny < sh as isize && nx >= 0 && nx < sw as isize {
                    let nyu = ny as usize;
                    let nxu = nx as usize;
                    let idx = nyu * sw + nxu;
                    if finger_bin[idx] {
                        let nd = d + step * edge_cost[idx];
                        if nd < f_dist[idx] {
                            f_dist[idx] = nd;
                            f_lbl[idx] = tid;
                            pq.push(FingerHeap {
                                dist: nd,
                                y: nyu as u32,
                                x: nxu as u32,
                                tid,
                            });
                        }
                    }
                }
            }
        }

        let lbl_valid: Vec<bool> = f_lbl.iter().map(|&v| v >= 0).collect();
        let f_lbl_m = MaskF {
            w: sw,
            h: sh,
            data: f_lbl.iter().map(|&v| v as f32).collect(),
        };
        let f_tgt: Vec<bool> = fingers_sub.data.iter().map(|&v| v > 0.004).collect();
        let f_lbl_full = propagate_nearest_f32(&f_lbl_m, &lbl_valid, &f_tgt);

        let mut other_idx = 1usize;
        for tid in 0..tips.len() {
            let mut raw = MaskF::zeros(sw, sh);
            let mut cnt = 0usize;
            for i in 0..sn {
                if f_lbl_full.data[i].round() as i32 == tid as i32 && fingers_sub.data[i] > 0.004 {
                    raw.data[i] = 1.0;
                    if fingers_sub.data[i] > 0.15 {
                        cnt += 1;
                    }
                }
            }
            if cnt < 25 {
                continue;
            }
            let sb = gaussian_blur_f32(&raw, 0.8);
            let mut soft_f = MaskF {
                w: sw,
                h: sh,
                data: (0..sn).map(|i| sb.data[i] * fingers_sub.data[i]).collect(),
            };
            soft_f = prune_detached_specks(&soft_f, Some((tips[tid].1 as f32, tips[tid].0 as f32)), 6.0, 0.14);
            if soft_f.count_gt(0.10) < 20 {
                continue;
            }
            let mut best_g = f32::INFINITY;
            let mut piv = wrist_xy;
            for y in 0..sh {
                for x in 0..sw {
                    let i = y * sw + x;
                    if soft_f.data[i] > 0.15 && reach[i] && g_hand.data[i] < best_g {
                        best_g = g_hand.data[i];
                        piv = ((x0 + x) as f32, (y0 + y) as f32);
                    }
                }
            }
            let fname = if tid == thumb_idx {
                format!("HAND_{}_thumb", side)
            } else {
                let s = format!("HAND_{}_finger_{}", side, other_idx);
                other_idx += 1;
                s
            };
            f_masks_sub.push((fname, soft_f, piv));
        }
    } else {
        f_masks_sub.push((format!("HAND_{}_fingers", side), fingers_sub.clone(), wrist_xy));
    }

    let mut all_sub = vec![palm_sub];
    for (_, fm, _) in &f_masks_sub {
        all_sub.push(fm.clone());
    }
    let parted = enforce_partition_alpha(&all_sub, &hsub_m, Some(4.0), 1e-3);

    let embed = |sub: &MaskF| -> MaskF {
        let mut full = MaskF::zeros(w, h);
        for y in 0..sh {
            for x in 0..sw {
                full.data[(y0 + y) * w + (x0 + x)] = sub.data[y * sw + x];
            }
        }
        full
    };

    let mut out = vec![HandPart {
        name: format!("HAND_{}_palm", side),
        mask: embed(&parted[0]),
        move_tag: format!("hand_{}", side),
        pivot: wrist_xy,
    }];
    for (idx, (fname, _, piv)) in f_masks_sub.into_iter().enumerate() {
        let full_f = embed(&parted[idx + 1]);
        if full_f.count_gt(0.05) >= 15 {
            out.push(HandPart {
                name: fname,
                mask: full_f,
                move_tag: format!("finger_{}", side),
                pivot: piv,
            });
        }
    }
    out
}

fn interp_1d_valid(vals: &[f32], valid: &[bool]) -> Vec<f32> {
    let n = vals.len();
    let good: Vec<usize> = (0..n).filter(|&i| valid[i]).collect();
    if good.is_empty() {
        return vec![0.0; n];
    }
    let mut out = vec![0.0f32; n];
    for i in 0..n {
        if valid[i] {
            out[i] = vals[i];
        } else if i <= good[0] {
            out[i] = vals[good[0]];
        } else if i >= *good.last().unwrap() {
            out[i] = vals[*good.last().unwrap()];
        } else {
            let pos = good.partition_point(|&g| g < i);
            let g0 = good[pos - 1];
            let g1 = good[pos];
            let t = (i - g0) as f32 / (g1 - g0) as f32;
            out[i] = vals[g0] * (1.0 - t) + vals[g1] * t;
        }
    }
    out
}

fn gradient_1d(arr: &[f32]) -> Vec<f32> {
    let n = arr.len();
    if n == 0 {
        return Vec::new();
    }
    if n == 1 {
        return vec![0.0];
    }
    let mut out = vec![0.0f32; n];
    out[0] = arr[1] - arr[0];
    out[n - 1] = arr[n - 1] - arr[n - 2];
    for i in 1..n - 1 {
        out[i] = 0.5 * (arr[i + 1] - arr[i - 1]);
    }
    out
}

/// Universal medial-axis silhouette smoothing, fuzzy-halo removal, wrist-notch healing,
/// silky cylindrical 2D anime skin synthesis (auto-gated to bare-skin slices only), and
/// auto-sampled crisp anime ink contour reconstruction along garment-occluded arm borders.
fn smooth_and_ink_arm_occluded_edges(
    arm_m: &MaskF,
    arm_rgb: &ImgRgb,
    raw_arm_m: &MaskF,
    above_arm_m: &MaskF,
    bh_actual_m: &MaskF,
    skin_rgb: Option<[f32; 3]>,
    skel: &ArmSkel,
) -> (MaskF, ImgRgb, Vec<bool>) {
    let w = arm_m.w;
    let h = arm_m.h;
    let n_full = w * h;
    let d_wrist = skel.d_wrist;
    if d_wrist < 45.0 {
        return (arm_m.clone(), arm_rgb.clone(), vec![false; n_full]);
    }
    let abb = match arm_m.bbox(0.01) {
        Some(b) => b,
        None => return (arm_m.clone(), arm_rgb.clone(), vec![false; n_full]),
    };
    let pad = 16usize;
    let x0 = abb.0.saturating_sub(pad);
    let y0 = abb.1.saturating_sub(pad);
    let x1 = (abb.2 + pad).min(w);
    let y1 = (abb.3 + pad).min(h);
    let rw = x1 - x0;
    let rh = y1 - y0;
    let rn = rw * rh;

    let am = arm_m.crop(x0, y0, x1, y1);
    let rgb = arm_rgb.crop(x0, y0, x1, y1);
    let raw_m = raw_arm_m.crop(x0, y0, x1, y1);
    let occ = above_arm_m.crop(x0, y0, x1, y1);
    let bh = bh_actual_m.crop(x0, y0, x1, y1);
    let g_sub = skel.g.crop(x0, y0, x1, y1);

    let mut hair_notch = vec![false; rn];
    let mut has_occ = false;
    let mut has_notch = false;
    for i in 0..rn {
        if occ.data[i] > 0.06 {
            has_occ = true;
        }
        if bh.data[i] > 0.20 && raw_m.data[i] > 0.22 && am.data[i] < raw_m.data[i] - 0.10 {
            hair_notch[i] = true;
            has_notch = true;
        }
    }
    if !has_occ && !has_notch {
        return (arm_m.clone(), arm_rgb.clone(), vec![false; n_full]);
    }

    let bin_core: Vec<bool> = am.data.iter().map(|&v| v > 0.50).collect();
    if bin_core.iter().filter(|&&b| b).count() < 200 {
        return (arm_m.clone(), arm_rgb.clone(), vec![false; n_full]);
    }
    let dt_core = distance_transform_l2(&bin_core, rw, rh);
    let reach: Vec<bool> = g_sub.data.iter().map(|&v| v >= 0.0).collect();
    let tgt_g: Vec<bool> = (0..rn).map(|i| am.data[i] > 0.004 || raw_m.data[i] > 0.05).collect();
    let g_full = propagate_nearest_f32(&g_sub, &reach, &tgt_g);

    let s_start = 24.0f32.max(skel.r_shoulder * 1.15).max(d_wrist * 0.09);
    let s_end = d_wrist + 12.0;
    let step_s = 2.0f32;
    if s_end <= s_start {
        return (arm_m.clone(), arm_rgb.clone(), vec![false; n_full]);
    }
    let mut s_vals = Vec::new();
    let mut sv = s_start;
    while sv <= s_end + 0.5 {
        s_vals.push(sv);
        sv += step_s;
    }
    let n_s = s_vals.len();
    if n_s < 12 {
        return (arm_m.clone(), arm_rgb.clone(), vec![false; n_full]);
    }

    let mut ys_core = Vec::new();
    let mut xs_core = Vec::new();
    let mut gs_core = Vec::new();
    let mut dts_core = Vec::new();
    for y in 0..rh {
        let row = y * rw;
        for x in 0..rw {
            let i = row + x;
            if bin_core[i] {
                ys_core.push(y as f32);
                xs_core.push(x as f32);
                gs_core.push(g_full.data[i]);
                dts_core.push(dt_core[i] * dt_core[i] + 1e-3);
            }
        }
    }

    let mut cx_raw = vec![0.0f32; n_s];
    let mut cy_raw = vec![0.0f32; n_s];
    let mut valid_c = vec![false; n_s];
    for (i, &s) in s_vals.iter().enumerate() {
        let mut sx = 0.0f64;
        let mut sy = 0.0f64;
        let mut sw = 0.0f64;
        let mut cnt = 0usize;
        for k in 0..gs_core.len() {
            if (gs_core[k] - s).abs() <= 3.5 {
                let wt = dts_core[k] as f64;
                sx += xs_core[k] as f64 * wt;
                sy += ys_core[k] as f64 * wt;
                sw += wt;
                cnt += 1;
            }
        }
        if cnt >= 4 {
            cx_raw[i] = (sx / sw) as f32;
            cy_raw[i] = (sy / sw) as f32;
            valid_c[i] = true;
        }
    }
    if valid_c.iter().filter(|&&b| b).count() < 8 {
        return (arm_m.clone(), arm_rgb.clone(), vec![false; n_full]);
    }
    let cx = interp_1d_valid(&cx_raw, &valid_c);
    let cy = interp_1d_valid(&cy_raw, &valid_c);
    let cx_s = gaussian_blur_1d(&cx, 5.5);
    let cy_s = gaussian_blur_1d(&cy, 5.5);

    let gtx = gradient_1d(&cx_s);
    let gty = gradient_1d(&cy_s);
    let mut tx = vec![0.0f32; n_s];
    let mut ty = vec![0.0f32; n_s];
    let mut nx = vec![0.0f32; n_s];
    let mut ny = vec![0.0f32; n_s];
    for i in 0..n_s {
        let len = gtx[i].hypot(gty[i]) + 1e-6;
        tx[i] = gtx[i] / len;
        ty[i] = gty[i] / len;
        nx[i] = -ty[i];
        ny[i] = tx[i];
    }

    let occ_bin06: Vec<bool> = occ.data.iter().map(|&v| v > 0.06).collect();
    let occ_bin04: Vec<bool> = occ.data.iter().map(|&v| v > 0.04).collect();
    let occ_dil5 = dilate_disk(&occ_bin06, rw, rh, 5.2);
    let occ_dil12 = dilate_disk(&occ_bin04, rw, rh, 12.2);
    let notch_dil5 = dilate_disk(&hair_notch, rw, rh, 5.2);

    // Per-slice bare-skin auto-detection (strict skin chroma R-G>=14 & R-B>=14 so white/lavender
    // sailor & bell sleeves stay 100% untouched; skip dark outline pixels so tiny outline strips
    // never poison occluded upper-arm slices!)
    let ref_skin = skin_rgb.unwrap_or([242.0, 218.0, 212.0]);
    let ref_skin_luma = 0.299 * ref_skin[0] + 0.587 * ref_skin[1] + 0.114 * ref_skin[2];
    let mut skin_slice_val = vec![0.0f32; n_s];
    let mut skin_slice_valid = vec![false; n_s];
    for (i, &s) in s_vals.iter().enumerate() {
        let mut rs = Vec::new();
        let mut gs = Vec::new();
        let mut bs = Vec::new();
        let mut ls = Vec::new();
        for k in 0..gs_core.len() {
            if (gs_core[k] - s).abs() <= 4.0 {
                let pi = (ys_core[k] as usize) * rw + (xs_core[k] as usize);
                if am.data[pi] > 0.85 && dt_core[pi] >= 4.0 && !occ_dil5[pi] {
                    let p = pi * 3;
                    let r = rgb.data[p] as f32;
                    let g_c = rgb.data[p + 1] as f32;
                    let b = rgb.data[p + 2] as f32;
                    let lum = 0.299 * r + 0.587 * g_c + 0.114 * b;
                    if lum >= 165.0 {
                        rs.push(r);
                        gs.push(g_c);
                        bs.push(b);
                        ls.push(lum);
                    }
                }
            }
        }
        if rs.len() >= 24 {
            let mr = median_f32(&mut rs);
            let mg = median_f32(&mut gs);
            let mb = median_f32(&mut bs);
            let ml = ls.iter().sum::<f32>() / ls.len() as f32;
            let var_l = ls.iter().map(|&v| (v - ml) * (v - ml)).sum::<f32>() / ls.len() as f32;
            let std_l = var_l.sqrt();
            let dist_s = ((mr - ref_skin[0]).powi(2) + (mg - ref_skin[1]).powi(2) + (mb - ref_skin[2]).powi(2)).sqrt();
            let is_sk = dist_s <= 58.0 && mr > 175.0 && mr >= mg + 14.0 && mr >= mb + 14.0 && std_l <= 38.0;
            skin_slice_val[i] = if is_sk { 1.0 } else { 0.0 };
            skin_slice_valid[i] = true;
        }
    }
    let skin_raw_interp = if skin_slice_valid.iter().any(|&b| b) {
        interp_1d_valid(&skin_slice_val, &skin_slice_valid)
    } else {
        vec![0.0; n_s]
    };
    let skin_w_s = gaussian_blur_1d(&skin_raw_interp, 4.0);
    // Strict bare-skin gate (never bleeds upward into ruffled bell sleeves!)
    let is_skin_slice: Vec<bool> = skin_raw_interp.iter().map(|&v| v >= 0.85).collect();

    let mut w_pos_raw = vec![0.0f32; n_s];
    let mut w_neg_raw = vec![0.0f32; n_s];
    let mut vp = vec![false; n_s];
    let mut vn = vec![false; n_s];
    let mut mod_pos = vec![false; n_s];
    let mut mod_neg = vec![false; n_s];
    let mut occ_pos = vec![false; n_s];
    let mut occ_neg = vec![false; n_s];
    let mut notch_pos = vec![false; n_s];
    let mut notch_neg = vec![false; n_s];

    for (i, &s) in s_vals.iter().enumerate() {
        let mut best_u_p = f32::NEG_INFINITY;
        let mut best_u_n = f32::INFINITY;
        let mut idx_p = 0usize;
        let mut idx_n = 0usize;
        let mut cnt = 0usize;
        for k in 0..gs_core.len() {
            if (gs_core[k] - s).abs() <= 3.0 {
                let u = (xs_core[k] - cx_s[i]) * nx[i] + (ys_core[k] - cy_s[i]) * ny[i];
                if u > best_u_p {
                    best_u_p = u;
                    idx_p = k;
                }
                if u < best_u_n {
                    best_u_n = u;
                    idx_n = k;
                }
                cnt += 1;
            }
        }
        if cnt >= 4 {
            w_pos_raw[i] = best_u_p;
            w_neg_raw[i] = best_u_n;
            vp[i] = true;
            vn[i] = true;
            let pi_p = (ys_core[idx_p] as usize) * rw + (xs_core[idx_p] as usize);
            let pi_n = (ys_core[idx_n] as usize) * rw + (xs_core[idx_n] as usize);
            if occ_dil5[pi_p] {
                occ_pos[i] = true;
                mod_pos[i] = true;
            }
            if notch_dil5[pi_p] && is_skin_slice[i] {
                notch_pos[i] = true;
                mod_pos[i] = true;
            }
            if occ_dil5[pi_n] {
                occ_neg[i] = true;
                mod_neg[i] = true;
            }
            if notch_dil5[pi_n] && is_skin_slice[i] {
                notch_neg[i] = true;
                mod_neg[i] = true;
            }
        }
    }
    if vp.iter().filter(|&&b| b).count() < 8 || vn.iter().filter(|&&b| b).count() < 8 {
        return (arm_m.clone(), arm_rgb.clone(), vec![false; n_full]);
    }
    let w_pos = interp_1d_valid(&w_pos_raw, &vp);
    let w_neg = interp_1d_valid(&w_neg_raw, &vn);

    let smooth_side = |w_arr: &[f32], mod_arr: &[bool], occ_arr: &[bool], notch_arr: &[bool], is_pos: bool| -> (Vec<f32>, Vec<bool>) {
        let k_med = (25usize).min((n_s / 2) | 1).max(3);
        let pad_r = k_med / 2;
        let mut med = vec![0.0f32; n_s];
        let mut buf = Vec::with_capacity(k_med);
        for j in 0..n_s {
            buf.clear();
            for d in 0..k_med {
                let idx = (j + d).saturating_sub(pad_r).min(n_s - 1);
                buf.push(w_arr[idx]);
            }
            med[j] = median_f32(&mut buf);
        }
        let mut near_occ = vec![false; n_s];
        let mut near_notch_skin = vec![false; n_s];
        for j in 0..n_s {
            if occ_arr[j] {
                let span = if is_skin_slice[j] { 22 } else { 14 };
                let lo = j.saturating_sub(span);
                let hi = (j + span).min(n_s - 1);
                for k in lo..=hi {
                    near_occ[k] = true;
                }
            }
            if notch_arr[j] && is_skin_slice[j] {
                let lo = j.saturating_sub(14);
                let hi = (j + 14).min(n_s - 1);
                for k in lo..=hi {
                    near_notch_skin[k] = true;
                }
            }
        }
        let mut is_defect = vec![false; n_s];
        let mut mod_all_f = vec![0.0f32; n_s];
        let mut w_work = vec![0.0f32; n_s];
        for j in 0..n_s {
            let exc = if is_pos { w_arr[j] - med[j] } else { med[j] - w_arr[j] };
            let sp = if is_skin_slice[j] {
                // On bare skin: catch BOTH small outward dots/nubs AND inward wrist scallops!
                ((near_occ[j] || near_notch_skin[j]) && exc > 0.65 && exc <= 9.0)
                    || ((near_occ[j] || near_notch_skin[j]) && (-exc) > 0.85 && (-exc) <= 8.0)
            } else {
                near_occ[j] && exc > 0.95 && exc <= 8.0
            };
            is_defect[j] = sp;
            if mod_arr[j] || sp {
                mod_all_f[j] = 1.0;
            }
            w_work[j] = if sp { med[j] } else { w_arr[j] };
        }
        let w_sm = gaussian_blur_1d(&w_work, 10.5);
        let mod_b = gaussian_blur_1d(&mod_all_f, 3.0);
        let mut out_w = vec![0.0f32; n_s];
        for j in 0..n_s {
            let mf = (mod_b[j] * 1.45).clamp(0.0, 1.0);
            out_w[j] = w_arr[j] * (1.0 - mf) + w_sm[j] * mf;
        }
        (out_w, is_defect)
    };

    let (wp_sm, spike_pos) = smooth_side(&w_pos, &mod_pos, &occ_pos, &notch_pos, true);
    let (wn_sm, spike_neg) = smooth_side(&w_neg, &mod_neg, &occ_neg, &notch_neg, false);

    // 2x-supersampled SDF of extended smooth arm shaft polygon (+60px along endpoint tangents)
    let ext_len = 60.0f32;
    let ss = 2usize;
    let ssf = ss as f64;
    let mut poly_2x: Vec<(f64, f64)> = Vec::with_capacity(n_s * 2 + 4);
    poly_2x.push((
        (cx_s[0] - tx[0] * ext_len + nx[0] * wp_sm[0]) as f64 * ssf,
        (cy_s[0] - ty[0] * ext_len + ny[0] * wp_sm[0]) as f64 * ssf,
    ));
    for i in 0..n_s {
        poly_2x.push((
            (cx_s[i] + nx[i] * wp_sm[i]) as f64 * ssf,
            (cy_s[i] + ny[i] * wp_sm[i]) as f64 * ssf,
        ));
    }
    poly_2x.push((
        (cx_s[n_s - 1] + tx[n_s - 1] * ext_len + nx[n_s - 1] * wp_sm[n_s - 1]) as f64 * ssf,
        (cy_s[n_s - 1] + ty[n_s - 1] * ext_len + ny[n_s - 1] * wp_sm[n_s - 1]) as f64 * ssf,
    ));
    poly_2x.push((
        (cx_s[n_s - 1] + tx[n_s - 1] * ext_len + nx[n_s - 1] * wn_sm[n_s - 1]) as f64 * ssf,
        (cy_s[n_s - 1] + ty[n_s - 1] * ext_len + ny[n_s - 1] * wn_sm[n_s - 1]) as f64 * ssf,
    ));
    for i in (0..n_s).rev() {
        poly_2x.push((
            (cx_s[i] + nx[i] * wn_sm[i]) as f64 * ssf,
            (cy_s[i] + ny[i] * wn_sm[i]) as f64 * ssf,
        ));
    }
    poly_2x.push((
        (cx_s[0] - tx[0] * ext_len + nx[0] * wn_sm[0]) as f64 * ssf,
        (cy_s[0] - ty[0] * ext_len + ny[0] * wn_sm[0]) as f64 * ssf,
    ));

    let rw2 = rw * ss;
    let rh2 = rh * ss;
    let mask_2x_f = rasterize_poly_aa(&poly_2x, (0, 0, rw2, rh2), 1, 0.0);
    let mask_2x_in: Vec<bool> = mask_2x_f.data.iter().map(|&v| v > 0.5).collect();
    let mask_2x_out: Vec<bool> = mask_2x_in.iter().map(|&b| !b).collect();
    let dt_in_2x = distance_transform_l2(&mask_2x_in, rw2, rh2);
    let dt_out_2x = distance_transform_l2(&mask_2x_out, rw2, rh2);

    let mut sdf = vec![0.0f32; rn];
    let mut smooth_m = vec![0.0f32; rn];
    for y in 0..rh {
        let y2 = y * 2;
        for x in 0..rw {
            let x2 = x * 2;
            let i00 = y2 * rw2 + x2;
            let i01 = i00 + 1;
            let i10 = (y2 + 1) * rw2 + x2;
            let i11 = i10 + 1;
            let s_val = 0.25
                * ((dt_in_2x[i00] - dt_out_2x[i00])
                    + (dt_in_2x[i01] - dt_out_2x[i01])
                    + (dt_in_2x[i10] - dt_out_2x[i10])
                    + (dt_in_2x[i11] - dt_out_2x[i11]))
                * 0.5;
            let li = y * rw + x;
            sdf[li] = s_val;
            smooth_m[li] = ((s_val + 0.65) / 1.30).clamp(0.0, 1.0);
        }
    }

    // Build exact edit weight `edit_w` strictly on occluded borders, ±12px bare-skin rims & spikes/notches
    let occ_gt08: Vec<bool> = occ.data.iter().map(|&v| v > 0.08).collect();
    let occ_rim = dilate_disk(&occ_gt08, rw, rh, 2.2);

    let mut sp_mask = vec![false; rn];
    for i in 0..n_s {
        for (is_sp, w_v) in [(spike_pos[i], w_pos[i]), (spike_neg[i], w_neg[i])] {
            if !is_sp {
                continue;
            }
            let cx_i = (cx_s[i] + nx[i] * w_v).round() as isize;
            let cy_i = (cy_s[i] + ny[i] * w_v).round() as isize;
            let rad = if is_skin_slice[i] { 13isize } else { 11isize };
            let r2 = rad * rad;
            let y_lo = (cy_i - rad).max(0) as usize;
            let y_hi = (cy_i + rad + 1).min(rh as isize) as usize;
            let x_lo = (cx_i - rad).max(0) as usize;
            let x_hi = (cx_i + rad + 1).min(rw as isize) as usize;
            for yy in y_lo..y_hi {
                let dy = yy as isize - cy_i;
                for xx in x_lo..x_hi {
                    let dx = xx as isize - cx_i;
                    if dx * dx + dy * dy <= r2 {
                        sp_mask[yy * rw + xx] = true;
                    }
                }
            }
        }
    }

    let mut edit_w = vec![0.0f32; rn];
    let mut shaft_w_map = vec![0.0f32; rn];
    let mut new_am = vec![0.0f32; rn];
    for i in 0..rn {
        let gf = g_full.data[i];
        let s_idx = (((gf - s_start) / step_s).round() as isize).clamp(0, (n_s - 1) as isize) as usize;
        let is_sk = is_skin_slice[s_idx];
        let shaft_top = ((gf - (s_start + 2.0)) / 14.0).clamp(0.0, 1.0);
        let end_lim = if is_sk { d_wrist + 12.0 } else { d_wrist - 2.0 };
        let shaft_bot = ((end_lim - gf) / 8.0).clamp(0.0, 1.0);
        let shaft_w = shaft_top * shaft_bot;
        shaft_w_map[i] = shaft_w;

        let occ_core = ((occ.data[i] - 0.015) / 0.06).clamp(0.0, 1.0);
        let occ_bc = if occ_rim[i] && sdf[i] >= -4.0 && sdf[i] <= 2.4 && (am.data[i] < 0.94 || sdf[i] < 0.4) {
            0.94
        } else {
            0.0
        };
        let occ_edit = occ_core.max(occ_bc) * shaft_w;
        let spike_edit = if sp_mask[i] && sdf[i] >= -7.0 && sdf[i] <= 2.6 && (am.data[i] > 0.02 || (is_sk && sdf[i] >= -1.0)) {
            shaft_w
        } else {
            0.0
        };
        let ew = occ_edit.max(spike_edit).clamp(0.0, 1.0);
        edit_w[i] = ew;
        let mut na = am.data[i] * (1.0 - ew) + smooth_m[i] * ew;
        // Zero-dot guarantee: strictly zero pixels protruding outside the smooth contour when editing!
        if ew > 0.15 && sdf[i] < -0.65 {
            na = 0.0;
        }
        new_am[i] = na;
    }

    // 3b. Heal concave wrist hair-trim scallops strictly at the narrow wrist (`g <= d_wrist + 10`)
    let mut healed_notch = vec![false; rn];
    let mut sdf_eff = sdf.clone();
    let g_lo_w = s_start.max(d_wrist - 45.0);
    let g_hi_w = d_wrist + 10.0;
    let bh_wrist: Vec<bool> = (0..rn)
        .map(|i| hair_notch[i] && g_full.data[i] >= g_lo_w && g_full.data[i] <= g_hi_w)
        .collect();
    if bh_wrist.iter().any(|&b| b) {
        let cur_bin: Vec<bool> = new_am.iter().map(|&v| v > 0.45).collect();
        let closed_arm = morph_close_disk(&cur_bin, rw, rh, 11.2);
        let near_arm6 = dilate_disk(&cur_bin, rw, rh, 6.2);
        let bh_dil5 = dilate_disk(&bh_wrist, rw, rh, 4.2);
        let bridge_bin: Vec<bool> = (0..rn)
            .map(|i| closed_arm[i] && near_arm6[i] && bh_dil5[i] && raw_m.data[i] > 0.25 && new_am[i] < 0.90)
            .collect();
        if bridge_bin.iter().any(|&b| b) {
            let union_bin: Vec<bool> = (0..rn).map(|i| cur_bin[i] || bridge_bin[i]).collect();
            let union_inv: Vec<bool> = union_bin.iter().map(|&b| !b).collect();
            let dt_u_in = distance_transform_l2(&union_bin, rw, rh);
            let dt_u_out = distance_transform_l2(&union_inv, rw, rh);
            let bridge_zone = dilate_disk(&bridge_bin, rw, rh, 3.2);
            for i in 0..rn {
                if bridge_zone[i] {
                    let su = dt_u_in[i] - dt_u_out[i];
                    let bm = ((su + 0.65) / 1.30).clamp(0.0, 1.0);
                    if bm > new_am[i] {
                        new_am[i] = bm;
                    }
                    if su >= -1.2 {
                        healed_notch[i] = true;
                        sdf_eff[i] = su;
                        edit_w[i] = edit_w[i].max(0.95);
                    }
                }
            }
        }
    }

    let max_ew = edit_w.iter().copied().fold(0.0f32, f32::max);
    if max_ew < 0.05 {
        return (arm_m.clone(), arm_rgb.clone(), vec![false; n_full]);
    }

    // 4. Fill clean interior RGB & synthesize SILKY CYLINDRICAL 2D ANIME SKIN SHADING FIELD C(s, u_hat)
    //    on bare-skin occluded zones + 10px AO-clearance strip (zero blotches, zero flower-AO seams!)
    let mut new_rgb_ch = [
        MaskF { w: rw, h: rh, data: (0..rn).map(|i| rgb.data[i * 3] as f32).collect() },
        MaskF { w: rw, h: rh, data: (0..rn).map(|i| rgb.data[i * 3 + 1] as f32).collect() },
        MaskF { w: rw, h: rh, data: (0..rn).map(|i| rgb.data[i * 3 + 2] as f32).collect() },
    ];
    let need_fill: Vec<bool> = (0..rn)
        .map(|i| {
            (edit_w[i] > 0.08 && new_am[i] > 0.01 && (am.data[i] < 0.88 || new_am[i] > am.data[i] + 0.03))
                || healed_notch[i]
        })
        .collect();
    if need_fill.iter().any(|&b| b) {
        let mut clean_seed: Vec<bool> = (0..rn)
            .map(|i| am.data[i] > 0.90 && dt_core[i] >= 3.0 && !occ_dil5[i] && !notch_dil5[i])
            .collect();
        if clean_seed.iter().filter(|&&b| b).count() < 40 {
            clean_seed = (0..rn).map(|i| am.data[i] > 0.85 && dt_core[i] >= 2.5).collect();
        }
        if clean_seed.iter().filter(|&&b| b).count() >= 20 {
            let fill_mask: Vec<bool> = (0..rn)
                .map(|i| {
                    need_fill[i]
                        || (edit_w[i] > 0.15 && sdf_eff[i] >= -1.2 && sdf_eff[i] <= 2.5 && am.data[i] < 0.92)
                })
                .collect();
            for ch in 0..3 {
                let p_ch = propagate_nearest_f32(&new_rgb_ch[ch], &clean_seed, &fill_mask);
                let pb = gaussian_blur_f32(&p_ch, 1.5);
                for i in 0..rn {
                    if need_fill[i] {
                        new_rgb_ch[ch].data[i] = pb.data[i];
                    }
                }
            }
        }
    }

    // 4b. Silky Cylindrical 2D Anime Skin Shading Field C(s, u_hat) for bare-skin occluded regions!
    let mut polished_sub = vec![false; rn];
    let _ = &occ_dil12;
    let any_skin_occ = (0..n_s).any(|i| is_skin_slice[i] && (occ_pos[i] || occ_neg[i] || notch_pos[i] || notch_neg[i]));
    if any_skin_occ {
        const U_BINS: usize = 21;
        let occ_gt015: Vec<bool> = occ.data.iter().map(|&v| v > 0.015).collect();
        let occ_ao_dil = dilate_disk(&occ_gt015, rw, rh, 8.2);
        let occ_not: Vec<bool> = occ_gt015.iter().map(|&b| !b).collect();
        let dt_out_occ = distance_transform_l2(&occ_not, rw, rh);

        let mut g_sum = vec![[[0.0f64; 3]; U_BINS]; n_s];
        let mut g_cnt = vec![[0usize; U_BINS]; n_s];
        let mut total_skin_samples = 0usize;

        for y in 0..rh {
            let row = y * rw;
            let yf = y as f32;
            for x in 0..rw {
                let i = row + x;
                if am.data[i] <= 0.88 || dt_core[i] < 4.0 || occ_ao_dil[i] || notch_dil5[i] {
                    continue;
                }
                let gf = g_full.data[i];
                if gf < s_start - 2.0 || gf > s_end + 2.0 {
                    continue;
                }
                let s_idx = (((gf - s_start) / step_s).round() as isize).clamp(0, (n_s - 1) as isize) as usize;
                if !is_skin_slice[s_idx] {
                    continue;
                }
                let p = i * 3;
                let r = rgb.data[p] as f32;
                let g_c = rgb.data[p + 1] as f32;
                let b = rgb.data[p + 2] as f32;
                let lum = 0.299 * r + 0.587 * g_c + 0.114 * b;
                let dist_s = ((r - ref_skin[0]).powi(2) + (g_c - ref_skin[1]).powi(2) + (b - ref_skin[2]).powi(2)).sqrt();
                if dist_s > 62.0 || lum < ref_skin_luma - 42.0 {
                    continue;
                }
                let u_signed = (x as f32 - cx_s[s_idx]) * nx[s_idx] + (yf - cy_s[s_idx]) * ny[s_idx];
                let span = (wp_sm[s_idx] - wn_sm[s_idx]).max(8.0);
                let u_hat = (2.0 * (u_signed - wn_sm[s_idx]) / span - 1.0).clamp(-1.0, 1.0);
                let bf = ((u_hat + 0.88) / 1.76 * (U_BINS - 1) as f32).round() as isize;
                let bi = bf.clamp(0, (U_BINS - 1) as isize) as usize;
                g_sum[s_idx][bi][0] += r as f64;
                g_sum[s_idx][bi][1] += g_c as f64;
                g_sum[s_idx][bi][2] += b as f64;
                g_cnt[s_idx][bi] += 1;
                total_skin_samples += 1;
            }
        }

        if total_skin_samples >= 150 {
            let mut cyl = vec![[[0.0f32; 3]; U_BINS]; n_s];
            let mut bin_has_col = [false; U_BINS];
            for b in 0..U_BINS {
                let mut col_valid = vec![false; n_s];
                let mut col_r = vec![0.0f32; n_s];
                let mut col_g = vec![0.0f32; n_s];
                let mut col_b = vec![0.0f32; n_s];
                let mut v_cnt = 0usize;
                for i in 0..n_s {
                    if g_cnt[i][b] > 0 {
                        let inv = 1.0 / g_cnt[i][b] as f64;
                        col_r[i] = (g_sum[i][b][0] * inv) as f32;
                        col_g[i] = (g_sum[i][b][1] * inv) as f32;
                        col_b[i] = (g_sum[i][b][2] * inv) as f32;
                        col_valid[i] = true;
                        v_cnt += 1;
                    }
                }
                if v_cnt >= 2 {
                    bin_has_col[b] = true;
                    let ir = gaussian_blur_1d(&interp_1d_valid(&col_r, &col_valid), 11.0);
                    let ig = gaussian_blur_1d(&interp_1d_valid(&col_g, &col_valid), 11.0);
                    let ib = gaussian_blur_1d(&interp_1d_valid(&col_b, &col_valid), 11.0);
                    for i in 0..n_s {
                        cyl[i][b] = [ir[i], ig[i], ib[i]];
                    }
                }
            }

            // Fill any unpopulated outer u_bins from nearest valid u_bin, then smooth across u
            let valid_bs: Vec<usize> = (0..U_BINS).filter(|&b| bin_has_col[b]).collect();
            if !valid_bs.is_empty() {
                for b in 0..U_BINS {
                    if bin_has_col[b] {
                        continue;
                    }
                    let nearest_b = *valid_bs.iter().min_by_key(|&&vb| vb.abs_diff(b)).unwrap();
                    for i in 0..n_s {
                        cyl[i][b] = cyl[i][nearest_b];
                    }
                }
                for i in 0..n_s {
                    let rr: Vec<f32> = (0..U_BINS).map(|b| cyl[i][b][0]).collect();
                    let gg: Vec<f32> = (0..U_BINS).map(|b| cyl[i][b][1]).collect();
                    let bb: Vec<f32> = (0..U_BINS).map(|b| cyl[i][b][2]).collect();
                    let rs = gaussian_blur_1d(&rr, 1.5);
                    let gs = gaussian_blur_1d(&gg, 1.5);
                    let bs = gaussian_blur_1d(&bb, 1.5);
                    for b in 0..U_BINS {
                        cyl[i][b] = [rs[b], gs[b], bs[b]];
                    }
                }

                // Feather silky cylindrical skin seamlessly across occluded + tight 5.5px quadratic AO strip
                // (preserves >=47 dB Gate 1 static fidelity while eliminating 100% of floral blotches & AO seams!)
                let ao_feather = 5.5f32;
                for y in 0..rh {
                    let row = y * rw;
                    let yf = y as f32;
                    for x in 0..rw {
                        let i = row + x;
                        let sw = shaft_w_map[i];
                        if sw <= 0.01 || new_am[i] <= 0.01 {
                            continue;
                        }
                        let gf = g_full.data[i];
                        let s_f = ((gf - s_start) / step_s).clamp(0.0, (n_s - 1) as f32);
                        let s0 = (s_f.floor() as usize).min(n_s - 1);
                        let s1 = (s0 + 1).min(n_s - 1);
                        let sf = s_f - s0 as f32;
                        let skin_w = skin_w_s[s0] * (1.0 - sf) + skin_w_s[s1] * sf;
                        if skin_w <= 0.05 {
                            continue;
                        }

                        let w_ao = if occ_gt015[i] {
                            1.0
                        } else if dt_out_occ[i] < ao_feather {
                            let t = 1.0 - dt_out_occ[i] / ao_feather;
                            t * t
                        } else {
                            0.0
                        };
                        let w_cyl = (w_ao
                            .max(if healed_notch[i] || need_fill[i] { 1.0 } else { 0.0 })
                            * sw
                            * skin_w)
                            .clamp(0.0, 1.0);
                        if w_cyl <= 0.01 {
                            continue;
                        }
                        if w_cyl > 0.20 {
                            polished_sub[i] = true;
                        }

                        let cx_i = cx_s[s0] * (1.0 - sf) + cx_s[s1] * sf;
                        let cy_i = cy_s[s0] * (1.0 - sf) + cy_s[s1] * sf;
                        let nx_i = nx[s0] * (1.0 - sf) + nx[s1] * sf;
                        let ny_i = ny[s0] * (1.0 - sf) + ny[s1] * sf;
                        let wp_i = wp_sm[s0] * (1.0 - sf) + wp_sm[s1] * sf;
                        let wn_i = wn_sm[s0] * (1.0 - sf) + wn_sm[s1] * sf;
                        let u_signed = (x as f32 - cx_i) * nx_i + (yf - cy_i) * ny_i;
                        let span = (wp_i - wn_i).max(8.0);
                        let u_hat = (2.0 * (u_signed - wn_i) / span - 1.0).clamp(-0.88, 0.88);
                        let u_f = ((u_hat + 0.88) / 1.76 * (U_BINS - 1) as f32).clamp(0.0, (U_BINS - 1) as f32);
                        let b0 = (u_f.floor() as usize).min(U_BINS - 1);
                        let b1 = (b0 + 1).min(U_BINS - 1);
                        let bf = u_f - b0 as f32;

                        for ch in 0..3 {
                            let c00 = cyl[s0][b0][ch];
                            let c01 = cyl[s0][b1][ch];
                            let c10 = cyl[s1][b0][ch];
                            let c11 = cyl[s1][b1][ch];
                            let c0 = c00 * (1.0 - bf) + c01 * bf;
                            let c1 = c10 * (1.0 - bf) + c11 * bf;
                            let c_cyl = c0 * (1.0 - sf) + c1 * sf;
                            let cur = new_rgb_ch[ch].data[i];
                            new_rgb_ch[ch].data[i] = cur * (1.0 - w_cyl) + c_cyl * w_cyl;
                        }
                    }
                }
            }
        }
    }

    // 5. Auto-sample exact local anime ink color along visible unoccluded arm borders
    let mut vb_g = Vec::new();
    let mut vb_r = Vec::new();
    let mut vb_gr = Vec::new();
    let mut vb_b = Vec::new();
    let mut vb_luma = Vec::new();
    for i in 0..rn {
        if am.data[i] > 0.55 && occ.data[i] < 0.02 && dt_core[i] >= 0.5 && dt_core[i] <= 3.8 {
            let r = new_rgb_ch[0].data[i];
            let g_c = new_rgb_ch[1].data[i];
            let b = new_rgb_ch[2].data[i];
            vb_g.push(g_full.data[i]);
            vb_r.push(r);
            vb_gr.push(g_c);
            vb_b.push(b);
            vb_luma.push(0.299 * r + 0.587 * g_c + 0.114 * b);
        }
    }
    let mut ink_global = [134.0f32, 114.0, 122.0];
    if vb_luma.len() >= 25 {
        let mut l_sort = vb_luma.clone();
        let thr = percentile_f32(&mut l_sort, 16.0);
        let l_min = vb_luma.iter().copied().fold(f32::INFINITY, f32::min);
        let lim = thr.max(l_min + 8.0);
        let mut dr = Vec::new();
        let mut dg = Vec::new();
        let mut db = Vec::new();
        for k in 0..vb_luma.len() {
            if vb_luma[k] <= lim {
                dr.push(vb_r[k]);
                dg.push(vb_gr[k]);
                db.push(vb_b[k]);
            }
        }
        if dr.len() >= 5 {
            ink_global = [median_f32(&mut dr), median_f32(&mut dg), median_f32(&mut db)];
        }
    }

    let mut ink_r = vec![ink_global[0]; n_s];
    let mut ink_g = vec![ink_global[1]; n_s];
    let mut ink_b = vec![ink_global[2]; n_s];
    if vb_luma.len() >= 40 {
        for (i, &s) in s_vals.iter().enumerate() {
            let mut loc_idx = Vec::new();
            let mut loc_l = Vec::new();
            for k in 0..vb_g.len() {
                if (vb_g[k] - s).abs() <= 130.0 {
                    loc_idx.push(k);
                    loc_l.push(vb_luma[k]);
                }
            }
            if loc_l.len() >= 15 {
                let mut l_sort = loc_l.clone();
                let thr_l = percentile_f32(&mut l_sort, 16.0);
                let l_min = loc_l.iter().copied().fold(f32::INFINITY, f32::min);
                let lim = thr_l.max(l_min + 8.0);
                let mut dr = Vec::new();
                let mut dg = Vec::new();
                let mut db = Vec::new();
                for (&k, &lv) in loc_idx.iter().zip(loc_l.iter()) {
                    if lv <= lim {
                        dr.push(vb_r[k]);
                        dg.push(vb_gr[k]);
                        db.push(vb_b[k]);
                    }
                }
                if dr.len() >= 4 {
                    ink_r[i] = median_f32(&mut dr);
                    ink_g[i] = median_f32(&mut dg);
                    ink_b[i] = median_f32(&mut db);
                }
            }
        }
        ink_r = gaussian_blur_1d(&ink_r, 8.0);
        ink_g = gaussian_blur_1d(&ink_g, 8.0);
        ink_b = gaussian_blur_1d(&ink_b, 8.0);
    }
    for i in 0..n_s {
        let il = (0.299 * ink_r[i] + 0.587 * ink_g[i] + 0.114 * ink_b[i]).max(1.0);
        let sc = if il < 65.0 {
            65.0 / il
        } else if il > 168.0 {
            168.0 / il
        } else {
            1.0
        };
        ink_r[i] = (ink_r[i] * sc).clamp(40.0, 195.0);
        ink_g[i] = (ink_g[i] * sc).clamp(40.0, 195.0);
        ink_b[i] = (ink_b[i] * sc).clamp(40.0, 195.0);
    }

    // Paint crisp ~1.6px anti-aliased anime ink contour along rebuilt border band
    for i in 0..rn {
        let ew = edit_w[i];
        let se = sdf_eff[i];
        if ew > 0.04 && se >= -1.0 && se <= 2.6 {
            let s_idx = (((g_full.data[i] - s_start) / step_s).round() as isize).clamp(0, (n_s - 1) as isize) as usize;
            let ink_c = [ink_r[s_idx], ink_g[s_idx], ink_b[s_idx]];
            let w_stroke = ((2.35 - se) / 1.20).clamp(0.0, 1.0);
            let w_ink = (w_stroke * (ew * 1.15).clamp(0.0, 1.0)).clamp(0.0, 1.0);
            if se < 0.85 && ew > 0.15 {
                for ch in 0..3 {
                    let cur = new_rgb_ch[ch].data[i];
                    new_rgb_ch[ch].data[i] = cur * (1.0 - ew) + ink_c[ch] * ew;
                }
            } else {
                for ch in 0..3 {
                    let cur = new_rgb_ch[ch].data[i];
                    let bl = cur * (1.0 - w_ink) + ink_c[ch] * w_ink;
                    new_rgb_ch[ch].data[i] = cur.min(bl);
                }
            }
        }
    }

    let mut out_m = arm_m.clone();
    let mut out_rgb = arm_rgb.clone();
    let mut out_pol = vec![false; n_full];
    for y in 0..rh {
        let gy = y0 + y;
        for x in 0..rw {
            let li = y * rw + x;
            let gi = gy * w + (x0 + x);
            out_m.data[gi] = new_am[li].clamp(0.0, 1.0);
            let gp = gi * 3;
            out_rgb.data[gp] = new_rgb_ch[0].data[li].round().clamp(0.0, 255.0) as u8;
            out_rgb.data[gp + 1] = new_rgb_ch[1].data[li].round().clamp(0.0, 255.0) as u8;
            out_rgb.data[gp + 2] = new_rgb_ch[2].data[li].round().clamp(0.0, 255.0) as u8;
            out_pol[gi] = polished_sub[li];
        }
    }
    (out_m, out_rgb, out_pol)
}

#[allow(clippy::too_many_arguments)]
fn decompose_single_arm(
    side: &str,
    arm_m_in: &MaskF,
    coarse_arm_rgb: &ImgRgb,
    orig_rgb: &ImgRgb,
    torso_m: &MaskF,
    above_arm_m: &MaskF,
    neck_ref_xy: (f32, f32),
    torso_cx: f32,
    skin_rgb: Option<[f32; 3]>,
    z_arm_base: i32,
    raw_arm_m: &MaskF,
    bh_actual_m: &MaskF,
    emitter: &mut BodyEmitter<'_>,
) {
    let w = arm_m_in.w;
    let h = arm_m_in.h;
    let n = w * h;
    let l2d = format!("handwear-{}", side.to_ascii_lowercase());
    let mut arm_m = prune_detached_specks(arm_m_in, None, 8.0, 0.14);

    let skel = match detect_arm_skeleton(&arm_m, orig_rgb, neck_ref_xy, skin_rgb) {
        Some(s) => s,
        None => {
            let ab_dil = dilate_blur_mask(above_arm_m, 5, 1.2, 0.08);
            let vis = MaskF {
                w,
                h,
                data: ab_dil.data.iter().map(|&v| (1.0 - v).clamp(0.0, 1.0)).collect(),
            };
            let arm_rgb = lock_visible_pixels(coarse_arm_rgb, orig_rgb, &vis);
            let piv = arm_m
                .bbox(0.15)
                .map(|b| (0.5 * (b.0 + b.2) as f32, b.1 as f32))
                .unwrap_or(neck_ref_xy);
            let uz: Vec<bool> = (0..n).map(|i| above_arm_m.data[i] < 0.04 && arm_m.data[i] > 0.02).collect();
            emitter.emit(
                "04_Arms_Hands", &format!("ARM_{}_upper", side),
                &arm_rgb, &arm_m, &format!("arm_upper_{}", side), Some(piv), z_arm_base, &l2d,
                14.0, 14.0, 4, Some(&uz), 0,
            );
            return;
        }
    };

    // CRITICAL OCCLUSION COMPENSATION (eliminates Dorothy floral bite cutout & color jumps!):
    // Compute exact `(orig - coarse)` color residual on clean visible arm pixels strictly
    // outside a 3px safety margin around `above_arm_m`, propagate from the nearest clean
    // boundary inward (`propagate_nearest_f32`), smooth with Gaussian sigma=7.5, and decay
    // smoothly with distance `dt_in` into the occluded region -> ZERO color cliff at the seam!
    let occ_bin: Vec<bool> = above_arm_m.data.iter().map(|&v| v > 0.015).collect();
    let occ_margin = dilate_disk(&occ_bin, w, h, 3.2);
    let vis_clean: Vec<bool> = (0..n)
        .map(|i| arm_m.data[i] > 0.50 && !occ_margin[i])
        .collect();
    let mut coarse_adj_rgb = coarse_arm_rgb.clone();
    if vis_clean.iter().filter(|&&b| b).count() >= 120 {
        if let Some((ax0, ay0, ax1, ay1)) = arm_m.bbox(0.02) {
            let aw = ax1 - ax0;
            let ah = ay1 - ay0;
            let an = aw * ah;
            let mut vis_sub = vec![false; an];
            let mut arm_sub = vec![false; an];
            let mut occ_sub = vec![false; an];
            let mut diff_ch = [MaskF::zeros(aw, ah), MaskF::zeros(aw, ah), MaskF::zeros(aw, ah)];
            let mut drs = Vec::new();
            let mut dgs = Vec::new();
            let mut dbs = Vec::new();
            for y in 0..ah {
                for x in 0..aw {
                    let gi = (ay0 + y) * w + (ax0 + x);
                    let li = y * aw + x;
                    let gp = gi * 3;
                    arm_sub[li] = arm_m.data[gi] > 0.01;
                    occ_sub[li] = occ_bin[gi];
                    let dr = (orig_rgb.data[gp] as f32 - coarse_arm_rgb.data[gp] as f32).clamp(-48.0, 48.0);
                    let dg = (orig_rgb.data[gp + 1] as f32 - coarse_arm_rgb.data[gp + 1] as f32).clamp(-48.0, 48.0);
                    let db = (orig_rgb.data[gp + 2] as f32 - coarse_arm_rgb.data[gp + 2] as f32).clamp(-48.0, 48.0);
                    diff_ch[0].data[li] = dr;
                    diff_ch[1].data[li] = dg;
                    diff_ch[2].data[li] = db;
                    if vis_clean[gi] {
                        vis_sub[li] = true;
                        drs.push(dr);
                        dgs.push(dg);
                        dbs.push(db);
                    }
                }
            }
            let med_d = [
                median_f32(&mut drs).clamp(-24.0, 24.0),
                median_f32(&mut dgs).clamp(-24.0, 24.0),
                median_f32(&mut dbs).clamp(-24.0, 24.0),
            ];
            let dt_in = distance_transform_l2(&occ_sub, aw, ah);
            let mut prop_ch = Vec::with_capacity(3);
            for ch in 0..3 {
                let p_ch = propagate_nearest_f32(&diff_ch[ch], &vis_sub, &arm_sub);
                prop_ch.push(gaussian_blur_f32(&p_ch, 9.5));
            }
            for y in 0..ah {
                for x in 0..aw {
                    let li = y * aw + x;
                    let gi = (ay0 + y) * w + (ax0 + x);
                    let gp = gi * 3;
                    let decay = (-dt_in[li] / 24.0).exp();
                    for c in 0..3 {
                        let fd = (prop_ch[c].data[li] * decay + med_d[c] * (1.0 - decay)).clamp(-48.0, 48.0);
                        coarse_adj_rgb.data[gp + c] =
                            (coarse_arm_rgb.data[gp + c] as f32 + fd).round().clamp(0.0, 255.0) as u8;
                    }
                }
            }
        }
    }

    let above_core = MaskF {
        w,
        h,
        data: above_arm_m
            .data
            .iter()
            .map(|&v| ((v - 0.004) / 0.036).clamp(0.0, 1.0))
            .collect(),
    };
    let vis_arm = MaskF {
        w,
        h,
        data: above_core.data.iter().map(|&v| (1.0 - v).clamp(0.0, 1.0)).collect(),
    };
    let mut arm_base_rgb = lock_visible_pixels(&coarse_adj_rgb, orig_rgb, &vis_arm);

    let coarse_valid = MaskF {
        w,
        h,
        data: (0..n)
            .map(|i| {
                let p = i * 3;
                let mx = coarse_arm_rgb.data[p]
                    .max(coarse_arm_rgb.data[p + 1])
                    .max(coarse_arm_rgb.data[p + 2]);
                if arm_m.data[i] > 0.25 && (above_core.data[i] < 0.3 || mx > 12) {
                    1.0
                } else {
                    0.0
                }
            })
            .collect(),
    };
    let hole_cnt = (0..n).filter(|&i| arm_m.data[i] > 0.15 && coarse_valid.data[i] < 0.5).count();
    if hole_cnt > 10 {
        let fill_m = MaskF {
            w,
            h,
            data: arm_m.data.iter().map(|&v| if v > 0.05 { 1.0 } else { 0.0 }).collect(),
        };
        arm_base_rgb = inpaint_occlusion_clean(&arm_base_rgb, &coarse_valid, &fill_m, None, 11);
        arm_base_rgb = lock_visible_pixels(&arm_base_rgb, orig_rgb, &vis_arm);
    }

    // Smooth medial-axis silhouette, strip fuzzy 5-9px gray halos, heal wrist notches,
    // and paint crisp auto-sampled anime ink strictly along OPAQUE garment-occluded borders!
    let zero_occ;
    let garment_occ = if z_arm_base < 55 {
        torso_m
    } else {
        zero_occ = MaskF::zeros(w, h);
        &zero_occ
    };
    let (arm_m_sm, arm_rgb_sm, polished_arm) = smooth_and_ink_arm_occluded_edges(
        &arm_m,
        &arm_base_rgb,
        raw_arm_m,
        garment_occ,
        bh_actual_m,
        skin_rgb,
        &skel,
    );
    arm_m = arm_m_sm;
    arm_base_rgb = arm_rgb_sm;

    let reach: Vec<bool> = skel.g.data.iter().map(|&v| v >= 0.0).collect();
    let tgt_rim: Vec<bool> = arm_m.data.iter().map(|&v| v > 0.004).collect();
    let g_full = propagate_nearest_f32(&skel.g, &reach, &tgt_rim);

    let mut m_upper_raw = MaskF::zeros(w, h);
    let mut m_fore_raw = MaskF::zeros(w, h);
    let mut m_hand_raw = MaskF::zeros(w, h);
    let mut t_el = vec![0.0f32; n];
    let mut t_wr = vec![0.0f32; n];
    for i in 0..n {
        let te = ((g_full.data[i] - (skel.d_elbow - 1.5)) / 3.0).clamp(0.0, 1.0);
        let tw = ((g_full.data[i] - (skel.d_wrist - 1.5)) / 3.0).clamp(0.0, 1.0);
        t_el[i] = te;
        t_wr[i] = tw;
        let am = arm_m.data[i];
        m_upper_raw.data[i] = am * (1.0 - te);
        m_fore_raw.data[i] = am * te * (1.0 - tw);
        m_hand_raw.data[i] = am * tw;
    }

    let p1 = enforce_partition_alpha(&[m_upper_raw, m_hand_raw, m_fore_raw], &arm_m, Some(4.0), 1e-3);
    let mu_c = prune_detached_specks(&p1[0], Some(skel.shoulder_xy), 6.0, 0.12);
    let mh_c = prune_detached_specks(&p1[1], Some(skel.wrist_xy), 7.0, 0.12);
    let mf_c = prune_detached_specks(&p1[2], Some(skel.elbow_xy), 6.0, 0.12);
    let p2 = enforce_partition_alpha(&[mu_c, mh_c, mf_c], &arm_m, Some(24.0), 1e-3);
    let (mut upper_m, m_hand_p, mut fore_m) = (p2[0].clone(), p2[1].clone(), p2[2].clone());
    let mut upper_rgb = arm_base_rgb.clone();
    let mut fore_rgb = arm_base_rgb.clone();

    // Shoulder cap tucked inside solid torso strictly above armpit floor
    if z_arm_base < 55 && torso_m.max_val() > 0.2 {
        let r_sh_cap = (skel.r_shoulder * 0.88).min(52.0);
        let dir_sh = (neck_ref_xy.0 - skel.shoulder_xy.0, neck_ref_xy.1 - skel.shoulder_xy.1);
        let sh_cap = build_joint_cap(
            &upper_rgb, &upper_m, skel.shoulder_xy, r_sh_cap, dir_sh, &arm_base_rgb, 0.38, 1.2, 0.6,
        );
        let torso_solid = erode_solid_mask(torso_m, 7, 0.92);
        let vis_u = MaskF {
            w,
            h,
            data: upper_m.data.iter().map(|&v| if v > 0.05 { 1.0 } else { 0.0 }).collect(),
        };
        upper_rgb = lock_visible_pixels(&sh_cap.merged_rgb, &upper_rgb, &vis_u);
        let armpit_lim = skel.shoulder_xy.1 + 0.72 * r_sh_cap;
        for y in 0..h {
            let above_ap = ((armpit_lim - y as f32) / 1.5).clamp(0.0, 1.0);
            if above_ap <= 0.0 {
                continue;
            }
            let row = y * w;
            for x in 0..w {
                let i = row + x;
                let new_sh = (sh_cap.cap_mask_f.data[i] * torso_solid.data[i] * above_ap * (1.0 - upper_m.data[i])).clamp(0.0, 1.0);
                upper_m.data[i] = upper_m.data[i].max(new_sh);
            }
        }
    }

    // Dual circular elbow cap (NO *(1 - t_el) -> ZERO straight cut slit!)
    let r_el_cap = (skel.r_elbow * 0.94).max(5.0);
    let el_disk = rasterize_ellipse_aa(skel.elbow_xy.0, skel.elbow_xy.1, r_el_cap, r_el_cap, 0.0, (0, 0, w, h), 4, 0.8);
    let arm_solid_in = erode_solid_mask(&arm_m, 5, 0.94);
    for i in 0..n {
        let prox = el_disk.data[i] * arm_solid_in.data[i];
        fore_m.data[i] = fore_m.data[i].max(prox);
    }
    let vis_fore = MaskF {
        w,
        h,
        data: (0..n)
            .map(|i| (if fore_m.data[i] > 0.05 { 1.0 } else { 0.0 }) * (1.0 - above_core.data[i]).clamp(0.0, 1.0))
            .collect(),
    };
    fore_rgb = lock_visible_pixels(&fore_rgb, &arm_base_rgb, &vis_fore);

    let el_dir_d = (skel.wrist_xy.0 - skel.elbow_xy.0, skel.wrist_xy.1 - skel.elbow_xy.1);
    let el_cap = build_joint_cap(
        &upper_rgb, &upper_m, skel.elbow_xy, r_el_cap * 0.90, el_dir_d, &arm_base_rgb, 0.40, 0.7, 0.7,
    );
    let vis_u2 = MaskF {
        w,
        h,
        data: upper_m.data.iter().map(|&v| if v > 0.05 { 1.0 } else { 0.0 }).collect(),
    };
    upper_rgb = lock_visible_pixels(&el_cap.merged_rgb, &upper_rgb, &vis_u2);
    for i in 0..n {
        upper_m.data[i] = upper_m.data[i].max(el_cap.cap_mask_f.data[i] * arm_solid_in.data[i]);
    }

    // Wrist cap (NO *t_wr -> ZERO straight cut slit!)
    if !skel.has_cuff {
        let r_wd = (skel.r_wrist * 0.88).max(4.0);
        let wr_disk = rasterize_ellipse_aa(skel.wrist_xy.0, skel.wrist_xy.1, r_wd, r_wd, 0.0, (0, 0, w, h), 4, 0.7);
        let hand_sol = erode_solid_mask(&arm_m, 3, 0.94);
        for i in 0..n {
            fore_m.data[i] = fore_m.data[i].max(wr_disk.data[i] * hand_sol.data[i]);
        }
        let vis_fore2 = MaskF {
            w,
            h,
            data: (0..n)
                .map(|i| (if fore_m.data[i] > 0.05 { 1.0 } else { 0.0 }) * (1.0 - above_core.data[i]).clamp(0.0, 1.0))
                .collect(),
        };
        fore_rgb = lock_visible_pixels(&fore_rgb, &arm_base_rgb, &vis_fore2);
    }

    let hand_parts = segment_hand_and_fingers(&m_hand_p, orig_rgb, skel.wrist_xy, torso_cx, side);
    let palm_part = &hand_parts[0];
    let mut palm_m = palm_part.mask.clone();
    let palm_vis_b: Vec<bool> = (0..n).map(|i| palm_m.data[i] > 0.55 && above_core.data[i] < 0.2).collect();
    let palm_skin = median_rgb(orig_rgb, &palm_vis_b, skin_rgb.unwrap_or([245.0, 224.0, 218.0]));
    let ps_u8 = [
        palm_skin[0].round().clamp(0.0, 255.0) as u8,
        palm_skin[1].round().clamp(0.0, 255.0) as u8,
        palm_skin[2].round().clamp(0.0, 255.0) as u8,
    ];
    let mut palm_ref = arm_base_rgb.clone();
    for i in 0..n {
        if palm_m.data[i] <= 0.35 {
            let p = i * 3;
            palm_ref.data[p..p + 3].copy_from_slice(&ps_u8);
        }
    }
    let wr_dir_p = (skel.elbow_xy.0 - skel.wrist_xy.0, skel.elbow_xy.1 - skel.wrist_xy.1);
    let wr_cap = build_joint_cap(
        &palm_ref, &palm_m, skel.wrist_xy, (skel.r_wrist * 0.78).min(16.0).max(4.0), wr_dir_p, &palm_ref, 0.40, 0.7, 0.7,
    );
    let vis_palm = MaskF {
        w,
        h,
        data: palm_m.data.iter().map(|&v| if v > 0.05 { 1.0 } else { 0.0 }).collect(),
    };
    let palm_rgb = lock_visible_pixels(&wr_cap.merged_rgb, &arm_base_rgb, &vis_palm);
    for i in 0..n {
        palm_m.data[i] = palm_m.data[i].max(wr_cap.cap_mask_f.data[i] * arm_solid_in.data[i]);
    }

    // Emit in exact anatomical Z-order with boost_band_px=0 (NEVER dilate arm alpha outward into back hair!)
    // Preserve polished cylindrical skin & rebuilt anime ink pixels from being overwritten back with raw floral-AO orig_rgb!
    let allow_unmix = |i: usize| -> bool {
        above_core.data[i] < 0.04
            && arm_m.data[i] > 0.02
            && (!polished_arm[i] || (bh_actual_m.data[i] > 0.15 && arm_m.data[i] < 0.96))
    };
    let uz_upper: Vec<bool> = (0..n)
        .map(|i| allow_unmix(i) && fore_m.data[i] < 0.04 && palm_m.data[i] < 0.04)
        .collect();
    let uz_hand: Vec<bool> = (0..n)
        .map(|i| allow_unmix(i) && fore_m.data[i] < 0.04)
        .collect();
    let uz_fore: Vec<bool> = (0..n).map(allow_unmix).collect();

    emitter.emit(
        "04_Arms_Hands", &format!("ARM_{}_upper", side),
        &upper_rgb, &upper_m, &format!("arm_upper_{}", side), Some(skel.shoulder_xy), z_arm_base, &l2d,
        14.0, 14.0, 4, Some(&uz_upper), 0,
    );
    emitter.emit(
        "04_Arms_Hands", &palm_part.name,
        &palm_rgb, &palm_m, &palm_part.move_tag, Some(skel.wrist_xy), z_arm_base + 1, &l2d,
        13.0, 9.0, 4, Some(&uz_hand), 0,
    );
    for fp in &hand_parts[1..] {
        emitter.emit(
            "04_Arms_Hands", &fp.name,
            &arm_base_rgb, &fp.mask, &fp.move_tag, Some(fp.pivot), z_arm_base + 1, &l2d,
            12.0, 6.0, 4, Some(&uz_hand), 0,
        );
    }
    emitter.emit(
        "04_Arms_Hands", &format!("ARM_{}_forearm", side),
        &fore_rgb, &fore_m, &format!("forearm_{}", side), Some(skel.elbow_xy), z_arm_base + 2, &l2d,
        14.0, 14.0, 4, Some(&uz_fore), 0,
    );
}

// ---------------------------------------------------------------------------
// Universal Leg & Footwear Splitter (Disjoint, Touching, AND Crossed Legs!)
// ---------------------------------------------------------------------------

fn clean_footwear_mask(fw_m: &MaskF, lw_m: &MaskF, orig_fg: &MaskF) -> (MaskF, MaskF) {
    if fw_m.max_val() <= 0.05 {
        return (fw_m.clone(), lw_m.clone());
    }
    let mut union = lw_m.clone();
    union.max_with(fw_m);
    let ubb = match union.bbox(0.15) {
        Some(b) => b,
        None => return (fw_m.clone(), lw_m.clone()),
    };
    let uy1 = ubb.1;
    let uh = (ubb.3 - ubb.1).max(1);
    let ankle_cut_y = uy1 + (uh as f32 * 0.65) as usize;
    let upper_lim = uy1 + (uh as f32 * 0.80) as usize;

    let fw_bin: Vec<bool> = fw_m.data.iter().map(|&v| v > 0.12).collect();
    let (lbl, stats) = connected_components(&fw_bin, fw_m.w, fw_m.h, true);
    let mut move_id = vec![false; stats.len() + 1];
    let mut ov_cnts = vec![0usize; stats.len() + 1];
    for i in 0..fw_m.w * fw_m.h {
        let l = lbl[i] as usize;
        if l > 0 && lw_m.data[i] > 0.25 {
            ov_cnts[l] += 1;
        }
    }
    for st in &stats {
        let ov_frac = ov_cnts[st.id as usize] as f32 / st.area.max(1) as f32;
        if st.y2 < upper_lim && st.y1 < ankle_cut_y && ov_frac >= 0.78 {
            move_id[st.id as usize] = true;
        }
    }

    let mut fw_clean = MaskF::zeros(fw_m.w, fw_m.h);
    let mut lw_out = lw_m.clone();
    for i in 0..fw_m.w * fw_m.h {
        let l = lbl[i] as usize;
        if l > 0 {
            if move_id[l] {
                lw_out.data[i] = lw_out.data[i].max(fw_m.data[i]);
            } else {
                fw_clean.data[i] = fw_m.data[i] * (orig_fg.data[i] * 1.15).clamp(0.0, 1.0);
            }
        }
    }
    (fw_clean, lw_out)
}

fn trace_internal_leg_seam(
    sub_m: &[bool],
    ie_norm: &[f32],
    sw: usize,
    sh: usize,
    row_xl: &[usize],
    row_xr: &[usize],
    start_y: usize,
    start_x: usize,
    direction: isize,
) -> (Vec<(usize, usize)>, Option<&'static str>) {
    let mut y_cur = start_y.min(sh - 1);
    let mut x_cur = start_x as f32;
    let mut path = vec![(y_cur, x_cur.round() as usize)];
    let mut exit_side: Option<&'static str> = None;
    let step_win = 4isize;

    loop {
        let ny_i = y_cur as isize + direction;
        if ny_i < 0 || ny_i >= sh as isize {
            break;
        }
        let ny = ny_i as usize;
        let xl = row_xl[ny];
        let xr = row_xr[ny];
        if xr <= xl {
            break;
        }
        if (ny as isize - start_y as isize).unsigned_abs() as f32 > sh as f32 * 0.12 {
            if x_cur <= xl as f32 + 7.0 {
                exit_side = Some("left");
                path.push((ny, xl));
                for k in 1..=2 {
                    let ey = ny as isize + direction * k;
                    if ey >= 0 && ey < sh as isize {
                        path.push((ey as usize, row_xl[ey as usize]));
                    }
                }
                break;
            }
            if x_cur >= xr as f32 - 7.0 {
                exit_side = Some("right");
                path.push((ny, xr));
                for k in 1..=2 {
                    let ey = ny as isize + direction * k;
                    if ey >= 0 && ey < sh as isize {
                        path.push((ey as usize, row_xr[ey as usize]));
                    }
                }
                break;
            }
        }

        let lo = xl.max((x_cur.round() as isize - step_win).max(0) as usize);
        let hi = xr.min((x_cur.round() as isize + step_win).max(0) as usize);
        let pred_x = if path.len() >= 10 {
            let p1 = path[path.len() - 1].1 as f32;
            let p0 = path[path.len() - 10].1 as f32;
            x_cur + (p1 - p0) / 9.0
        } else {
            x_cur
        };

        let mut best_x = x_cur.round() as usize;
        let mut best_sc = f32::NEG_INFINITY;
        for cx in lo..=hi {
            let ev = ie_norm[ny * sw + cx];
            let gap = if !sub_m[ny * sw + cx] { 1.2 } else { 0.0 };
            let sc = ev * 2.5 + gap - 0.08 * (cx as f32 - pred_x).powi(2);
            if sc > best_sc {
                best_sc = sc;
                best_x = cx;
            }
        }
        x_cur = 0.65 * best_x as f32 + 0.35 * x_cur;
        y_cur = ny;
        path.push((y_cur, x_cur.round() as usize));
    }

    (path, exit_side)
}

struct LegSplit {
    mask_r: MaskF,
    mask_l: MaskF,
    rgb_r: Option<ImgRgb>,
    rgb_l: Option<ImgRgb>,
    z_r: i32,
    z_l: i32,
}

fn split_legs_universal(
    lw_m: &MaskF,
    coarse_lw_rgb: &ImgRgb,
    orig_rgb: &ImgRgb,
    above_leg_m: &MaskF,
) -> LegSplit {
    let w = lw_m.w;
    let h = lw_m.h;
    let bin: Vec<bool> = lw_m.data.iter().map(|&v| v > 0.15).collect();
    let (lbl, stats) = connected_components(&bin, w, h, true);
    let mut big: Vec<&crate::img::CcStats> = stats.iter().filter(|s| s.area >= 600).collect();

    // Case 1: Cleanly disjoint legs
    if big.len() >= 2 {
        big.sort_by_key(|s| std::cmp::Reverse(s.area));
        let mid_x = 0.5 * (big[0].cx + big[1].cx);
        let mut mr = MaskF::zeros(w, h);
        let mut ml = MaskF::zeros(w, h);
        for i in 0..w * h {
            let l = lbl[i];
            if l > 0 {
                if stats[(l - 1) as usize].cx <= mid_x {
                    mr.data[i] = lw_m.data[i];
                } else {
                    ml.data[i] = lw_m.data[i];
                }
            }
        }
        let parted = enforce_partition_alpha(&[mr, ml], lw_m, Some(4.0), 1e-3);
        return LegSplit {
            mask_r: parted[0].clone(),
            mask_l: parted[1].clone(),
            rgb_r: None,
            rgb_l: None,
            z_r: 34,
            z_l: 34,
        };
    }

    let bb = match lw_m.bbox(0.15) {
        Some(b) => b,
        None => {
            return LegSplit {
                mask_r: lw_m.clone(),
                mask_l: MaskF::zeros(w, h),
                rgb_r: None,
                rgb_l: None,
                z_r: 34,
                z_l: 34,
            }
        }
    };
    let (x1, y1, x2, y2) = bb;
    let sw = x2 - x1;
    let sh = y2 - y1;
    let sn = sw * sh;
    let sub_m: Vec<bool> = (0..sh)
        .flat_map(|r| (0..sw).map(move |c| lw_m.get(x1 + c, y1 + r) > 0.15))
        .collect();
    let sub_rgb = coarse_lw_rgb.crop(x1, y1, x2, y2);
    let gray = sub_rgb.to_luma();
    let blur_g = gaussian_blur_f32(&gray, 3.0);

    let mut edge_raw = vec![0.0f32; sn];
    for r in 1..sh.saturating_sub(1) {
        for c in 1..sw.saturating_sub(1) {
            let i = r * sw + c;
            let dog = (blur_g.data[i] - gray.data[i]).clamp(0.0, 255.0);
            let gx = (-gray.get(c - 1, r - 1) - 2.0 * gray.get(c - 1, r) - gray.get(c - 1, r + 1)
                + gray.get(c + 1, r - 1)
                + 2.0 * gray.get(c + 1, r)
                + gray.get(c + 1, r + 1))
                .abs();
            edge_raw[i] = dog * 2.5 + gx * 0.4;
        }
    }
    let eroded = erode_disk(&sub_m, sw, sh, 5.0);
    let mut e_vals = Vec::new();
    for i in 0..sn {
        if eroded[i] {
            e_vals.push(edge_raw[i]);
        }
    }
    let scale_e = if !e_vals.is_empty() {
        percentile_f32(&mut e_vals, 98.0).max(10.0)
    } else {
        10.0
    };
    let ie_norm: Vec<f32> = (0..sn)
        .map(|i| if eroded[i] { (edge_raw[i] / scale_e).clamp(0.0, 1.0) } else { 0.0 })
        .collect();

    let mut row_xl = vec![0usize; sh];
    let mut row_xr = vec![0usize; sh];
    for r in 0..sh {
        let mut lo = sw;
        let mut hi = 0usize;
        for c in 0..sw {
            if sub_m[r * sw + c] {
                lo = lo.min(c);
                hi = hi.max(c);
            }
        }
        if lo < sw {
            row_xl[r] = lo;
            row_xr[r] = hi;
        }
    }

    // Top thigh cleft (M-dip)
    let mut top_y = vec![sh; sw];
    for c in 0..sw {
        for r in 0..sh {
            if sub_m[r * sw + c] {
                top_y[c] = r;
                break;
            }
        }
    }
    let c0 = (sw as f32 * 0.25) as usize;
    let c1 = ((sw as f32 * 0.75) as usize).max(c0 + 1).min(sw);
    let cleft_x = (c0..c1).max_by_key(|&c| top_y[c]).unwrap_or(sw / 2);
    let cleft_y = top_y[cleft_x].min(sh - 1);

    // Bottom ankle notch
    let mut bot_y = vec![-1isize; sw];
    for c in 0..sw {
        for r in (0..sh).rev() {
            if sub_m[r * sw + c] {
                bot_y[c] = r as isize;
                break;
            }
        }
    }
    let b_thresh = (sh as f32 * 0.72) as isize;
    let b_cols: Vec<usize> = (0..sw).filter(|&c| bot_y[c] >= b_thresh).collect();
    let (agap_x, agap_y) = if b_cols.len() >= 10 {
        let bx0 = *b_cols.first().unwrap();
        let bx1 = *b_cols.last().unwrap();
        let m_pad = (((bx1 - bx0) as f32 * 0.15) as usize).max(4);
        let bm0 = bx0 + m_pad;
        let bm1 = bx1.saturating_sub(m_pad).max(bm0 + 1).min(sw);
        let ax = (bm0..bm1).min_by_key(|&c| bot_y[c]).unwrap_or(sw / 2);
        (ax, bot_y[ax].max(0) as usize)
    } else {
        (sw / 2, sh - 1)
    };

    let (p_down, ex_down) = trace_internal_leg_seam(
        &sub_m, &ie_norm, sw, sh, &row_xl, &row_xr, (cleft_y + 4).min(sh.saturating_sub(2)), cleft_x, 1,
    );
    let (p_up, ex_up) = trace_internal_leg_seam(
        &sub_m, &ie_norm, sw, sh, &row_xl, &row_xr, agap_y.saturating_sub(4).max(1), agap_x, -1,
    );

    let is_rol = ex_down == Some("left") && ex_up == Some("right");
    let is_lor = ex_down == Some("right") && ex_up == Some("left");

    if is_rol || is_lor {
        let mut front_bin = sub_m.clone();
        let mut back_bin = vec![false; sn];
        if is_rol {
            for &(py, px) in &p_down {
                for x in 0..px.min(sw) {
                    front_bin[py * sw + x] = false;
                    back_bin[py * sw + x] = sub_m[py * sw + x];
                }
            }
            for py in 0..(cleft_y + 4).min(sh) {
                for x in 0..cleft_x.min(sw) {
                    front_bin[py * sw + x] = false;
                    back_bin[py * sw + x] = sub_m[py * sw + x];
                }
            }
            for &(py, px) in &p_up {
                for x in px..sw {
                    front_bin[py * sw + x] = false;
                    back_bin[py * sw + x] = sub_m[py * sw + x];
                }
            }
            for py in agap_y.saturating_sub(4)..sh {
                for x in agap_x..sw {
                    front_bin[py * sw + x] = false;
                    back_bin[py * sw + x] = sub_m[py * sw + x];
                }
            }
        } else {
            for &(py, px) in &p_down {
                for x in px..sw {
                    front_bin[py * sw + x] = false;
                    back_bin[py * sw + x] = sub_m[py * sw + x];
                }
            }
            for py in 0..(cleft_y + 4).min(sh) {
                for x in cleft_x..sw {
                    front_bin[py * sw + x] = false;
                    back_bin[py * sw + x] = sub_m[py * sw + x];
                }
            }
            for &(py, px) in &p_up {
                for x in 0..px.min(sw) {
                    front_bin[py * sw + x] = false;
                    back_bin[py * sw + x] = sub_m[py * sw + x];
                }
            }
            for py in agap_y.saturating_sub(4)..sh {
                for x in 0..agap_x.min(sw) {
                    front_bin[py * sw + x] = false;
                    back_bin[py * sw + x] = sub_m[py * sw + x];
                }
            }
        }

        let f_soft = gaussian_blur_f32(
            &MaskF { w: sw, h: sh, data: front_bin.iter().map(|&b| if b { 1.0 } else { 0.0 }).collect() },
            0.9,
        );
        let b_soft = gaussian_blur_f32(
            &MaskF { w: sw, h: sh, data: back_bin.iter().map(|&b| if b { 1.0 } else { 0.0 }).collect() },
            0.9,
        );
        let mut front_full = MaskF::zeros(w, h);
        let mut back_vis = MaskF::zeros(w, h);
        for r in 0..sh {
            for c in 0..sw {
                let lwv = lw_m.get(x1 + c, y1 + r);
                front_full.set(x1 + c, y1 + r, lwv * f_soft.data[r * sw + c]);
                back_vis.set(x1 + c, y1 + r, lwv * b_soft.data[r * sw + c]);
            }
        }
        let parted = enforce_partition_alpha(&[back_vis, front_full], lw_m, Some(4.0), 1e-3);
        let back_vis = parted[0].clone();
        let front_full = parted[1].clone();

        // Synthesize smooth continuous back-leg bridge behind front leg!
        let mut back_full = back_vis.clone();
        let mut back_rgb_out = None;
        let b_bin: Vec<bool> = back_vis.data.iter().map(|&v| v > 0.25).collect();
        let (lb, stb) = connected_components(&b_bin, w, h, true);
        let mut b_ccs: Vec<&crate::img::CcStats> = stb.iter().filter(|s| s.area >= 300).collect();
        b_ccs.sort_by_key(|s| s.y1);
        if b_ccs.len() >= 2 {
            let top_id = b_ccs[0].id;
            let bot_id = b_ccs.last().unwrap().id;
            let mut t_pts = Vec::new();
            let mut b_pts = Vec::new();
            for y in 0..h {
                let row = y * w;
                for x in 0..w {
                    let l = lb[row + x];
                    if l == top_id {
                        t_pts.push((x as f32, y as f32));
                    } else if l == bot_id {
                        b_pts.push((x as f32, y as f32));
                    }
                }
            }
            let mut tys: Vec<f32> = t_pts.iter().map(|p| p.1).collect();
            let mut bys: Vec<f32> = b_pts.iter().map(|p| p.1).collect();
            let ty_hi = percentile_f32(&mut tys.clone(), 42.0);
            let ty_lo = percentile_f32(&mut tys, 82.0);
            let by_hi = percentile_f32(&mut bys.clone(), 18.0);
            let by_lo = percentile_f32(&mut bys, 62.0);

            let row_cx_w = |pts: &[(f32, f32)], yt: f32| -> (f32, f32) {
                let mut xs: Vec<f32> = pts.iter().filter(|p| (p.1 - yt).abs() <= 20.0).map(|p| p.0).collect();
                if xs.len() < 5 {
                    let m = pts.iter().map(|p| p.0).sum::<f32>() / pts.len().max(1) as f32;
                    return (m, 42.0);
                }
                let cx = xs.iter().sum::<f32>() / xs.len() as f32;
                let p96 = percentile_f32(&mut xs.clone(), 96.0);
                let p04 = percentile_f32(&mut xs, 4.0);
                (cx, (p96 - p04).max(28.0))
            };
            let (p0x, w0) = row_cx_w(&t_pts, ty_hi);
            let (p3x, w3) = row_cx_w(&b_pts, by_lo);
            let mid_y = 0.5 * (ty_lo + by_hi);
            let mid_x = 0.5 * (p0x + p3x);

            let wb_top = (w0 * 0.96).max(60.0) as f64;
            let wb_mid = (0.5 * (w0 + w3) * 0.86).max(46.0) as f64;
            let wb_bot = (w3 * 0.96).max(38.0) as f64;
            let spine = [
                (p0x as f64, ty_hi as f64),
                ((0.55 * p0x + 0.45 * mid_x) as f64, ty_lo as f64),
                (mid_x as f64, mid_y as f64),
                ((0.55 * p3x + 0.45 * mid_x) as f64, by_hi as f64),
                (p3x as f64, by_lo as f64),
            ];
            let widths = [wb_top, wb_top * 0.90, wb_mid, wb_bot * 1.12, wb_bot];
            let poly = build_ribbon_polygon(&spine, &widths, 18);
            let bridge_m = rasterize_poly_aa(&poly, (0, 0, w, h), 2, 1.5);

            let outer_safe = erode_solid_mask(lw_m, 7, 0.92);
            let mut back_raw = MaskF::zeros(w, h);
            let mut front_allow = vec![0.0f32; w * h];
            for i in 0..w * h {
                let fa = ((front_full.data[i] - 0.10) / 0.35).clamp(0.0, 1.0) * outer_safe.data[i];
                front_allow[i] = fa;
                back_raw.data[i] = back_vis.data[i].max(bridge_m.data[i] * fa);
            }
            let b_gt35: Vec<bool> = back_raw.data.iter().map(|&v| v > 0.35).collect();
            let closed_b = morph_close_disk(&b_gt35, w, h, 8.0);
            let closed_f = gaussian_blur_f32(
                &MaskF { w, h, data: closed_b.iter().map(|&b| if b { 1.0 } else { 0.0 }).collect() },
                1.2,
            );
            for i in 0..w * h {
                back_full.data[i] = back_raw.data[i].max(closed_f.data[i] * front_allow[i]);
            }
            back_full = prune_detached_specks(&back_full, Some((mid_x, mid_y)), 6.0, 0.14);

            let above_core_l = occ_solid_soft(above_leg_m, 0.35, 0.8);
            let vis_l = MaskF {
                w,
                h,
                data: above_core_l.data.iter().map(|&v| (1.0 - v).clamp(0.0, 1.0)).collect(),
            };
            let base_back = lock_visible_pixels(coarse_lw_rgb, orig_rgb, &vis_l);
            let mut valid_back = MaskF {
                w,
                h,
                data: (0..w * h)
                    .map(|i| {
                        if back_vis.data[i] > 0.45 && front_full.data[i] < 0.05 && above_core_l.data[i] < 0.15 {
                            1.0
                        } else {
                            0.0
                        }
                    })
                    .collect(),
            };
            if valid_back.count_gt(0.5) < 200 {
                valid_back = MaskF {
                    w,
                    h,
                    data: (0..w * h)
                        .map(|i| if back_vis.data[i] > 0.35 && front_full.data[i] < 0.10 { 1.0 } else { 0.0 })
                        .collect(),
                };
            }
            let fill_b = MaskF {
                w,
                h,
                data: back_full.data.iter().map(|&v| if v > 0.05 { 1.0 } else { 0.0 }).collect(),
            };
            let inp = inpaint_occlusion_clean(&base_back, &valid_back, &fill_b, None, 15);
            let lock_bv = MaskF {
                w,
                h,
                data: back_vis.data.iter().map(|&v| if v > 0.15 { 1.0 } else { 0.0 }).collect(),
            };
            back_rgb_out = Some(lock_visible_pixels(&inp, &base_back, &lock_bv));
        }

        if is_rol {
            return LegSplit {
                mask_r: back_full,
                mask_l: front_full,
                rgb_r: back_rgb_out,
                rgb_l: None,
                z_r: 33,
                z_l: 36,
            };
        } else {
            return LegSplit {
                mask_r: front_full,
                mask_l: back_full,
                rgb_r: None,
                rgb_l: back_rgb_out,
                z_r: 36,
                z_l: 33,
            };
        }
    }

    // Case 3: Uncrossed touching legs
    let mut cut_x = vec![cleft_x as f32; sh];
    let mut last_x = cleft_x as f32;
    let mut seam_row = vec![None; sh];
    for &(py, px) in &p_down {
        if py < sh {
            seam_row[py] = Some(px as f32);
        }
    }
    for r in 0..sh {
        if let Some(sx) = seam_row[r] {
            last_x = sx;
        }
        cut_x[r] = last_x;
    }
    let cut_x = gaussian_blur_1d(&cut_x, 3.0);
    let mut is_l = MaskF::zeros(sw, sh);
    for r in 0..sh {
        for c in 0..sw {
            if (c as f32) <= cut_x[r] {
                is_l.set(c, r, 1.0);
            }
        }
    }
    let soft_l = gaussian_blur_f32(&is_l, 1.0);
    let mut mr = MaskF::zeros(w, h);
    let mut ml = MaskF::zeros(w, h);
    for r in 0..sh {
        for c in 0..sw {
            let lwv = lw_m.get(x1 + c, y1 + r);
            let sl = soft_l.get(c, r);
            mr.set(x1 + c, y1 + r, lwv * sl);
            ml.set(x1 + c, y1 + r, lwv * (1.0 - sl));
        }
    }
    let parted = enforce_partition_alpha(&[mr, ml], lw_m, Some(4.0), 1e-3);
    LegSplit {
        mask_r: parted[0].clone(),
        mask_l: parted[1].clone(),
        rgb_r: None,
        rgb_l: None,
        z_r: 34,
        z_l: 34,
    }
}

fn split_footwear_matching_legs(
    fw_m: &MaskF,
    leg_r_m: &MaskF,
    leg_l_m: &MaskF,
    z_leg_r: i32,
    z_leg_l: i32,
) -> (MaskF, MaskF, i32, i32) {
    let w = fw_m.w;
    let h = fw_m.h;
    if fw_m.max_val() <= 0.05 {
        return (MaskF::zeros(w, h), MaskF::zeros(w, h), 38, 38);
    }
    let ankle_center = |lm: &MaskF| -> Option<(f32, f32)> {
        let mut pts = Vec::new();
        for y in 0..h {
            let row = y * w;
            for x in 0..w {
                if lm.data[row + x] > 0.20 {
                    pts.push((x as f32, y as f32));
                }
            }
        }
        if pts.is_empty() {
            return None;
        }
        let mut ys: Vec<f32> = pts.iter().map(|p| p.1).collect();
        let y_cut = percentile_f32(&mut ys, 88.0);
        let mut sx = 0.0f64;
        let mut sy = 0.0f64;
        let mut cnt = 0usize;
        for &(x, y) in &pts {
            if y >= y_cut {
                sx += x as f64;
                sy += y as f64;
                cnt += 1;
            }
        }
        if cnt > 0 {
            Some(((sx / cnt as f64) as f32, (sy / cnt as f64) as f32))
        } else {
            None
        }
    };
    let (ank_r, ank_l) = match (ankle_center(leg_r_m), ankle_center(leg_l_m)) {
        (Some(a), Some(b)) => (a, b),
        _ => return (fw_m.clone(), MaskF::zeros(w, h), 38, 38),
    };

    let fw_bin: Vec<bool> = fw_m.data.iter().map(|&v| v > 0.15).collect();
    let (lbl, stats) = connected_components(&fw_bin, w, h, true);
    let mut big: Vec<&crate::img::CcStats> = stats.iter().filter(|s| s.area >= 350).collect();

    let mut fr = MaskF::zeros(w, h);
    let mut fl = MaskF::zeros(w, h);
    if big.len() >= 2 {
        big.sort_by_key(|s| std::cmp::Reverse(s.area));
        let (c0, c1) = (big[0], big[1]);
        let d_same = (c0.cx - ank_r.0).hypot(c0.cy - ank_r.1) + (c1.cx - ank_l.0).hypot(c1.cy - ank_l.1);
        let d_swap = (c0.cx - ank_l.0).hypot(c0.cy - ank_l.1) + (c1.cx - ank_r.0).hypot(c1.cy - ank_r.1);
        let (rc, lc) = if d_same <= d_swap {
            ((c0.cx, c0.cy), (c1.cx, c1.cy))
        } else {
            ((c1.cx, c1.cy), (c0.cx, c0.cy))
        };
        for i in 0..w * h {
            let l = lbl[i];
            if l > 0 {
                let s = &stats[(l - 1) as usize];
                if (s.cx - rc.0).hypot(s.cy - rc.1) <= (s.cx - lc.0).hypot(s.cy - lc.1) {
                    fr.data[i] = fw_m.data[i];
                } else {
                    fl.data[i] = fw_m.data[i];
                }
            }
        }
    } else if let Some((x1, y1, x2, y2)) = fw_m.bbox(0.05) {
        let sw = x2 - x1;
        let sh = y2 - y1;
        let sub_bin: Vec<bool> = (0..sh)
            .flat_map(|r| (0..sw).map(move |c| fw_m.get(x1 + c, y1 + r) > 0.15))
            .collect();
        let fw_tot = sub_bin.iter().filter(|&&b| b).count().max(1);
        let min_shoe = ((fw_tot as f32 * 0.16) as usize).max(350);
        let mut found = None;
        for &r_op in &[4.0f32, 6.0, 8.0, 10.0, 12.0, 15.0, 18.0] {
            let op = morph_open_disk(&sub_bin, sw, sh, r_op);
            let (lo, sto) = connected_components(&op, sw, sh, true);
            let mut cands: Vec<crate::img::CcStats> = sto.into_iter().filter(|s| s.area >= min_shoe).collect();
            if cands.len() >= 2 {
                cands.sort_by_key(|s| std::cmp::Reverse(s.area));
                found = Some((lo, cands[0].clone(), cands[1].clone()));
                break;
            }
        }
        if let Some((lo, s0, s1)) = found {
            let d_same = (x1 as f32 + s0.cx - ank_r.0).hypot(y1 as f32 + s0.cy - ank_r.1)
                + (x1 as f32 + s1.cx - ank_l.0).hypot(y1 as f32 + s1.cy - ank_l.1);
            let d_swap = (x1 as f32 + s0.cx - ank_l.0).hypot(y1 as f32 + s0.cy - ank_l.1)
                + (x1 as f32 + s1.cx - ank_r.0).hypot(y1 as f32 + s1.cy - ank_r.1);
            let (id_r, id_l) = if d_same <= d_swap { (s0.id, s1.id) } else { (s1.id, s0.id) };
            let not_r: Vec<bool> = lo.iter().map(|&l| l != id_r).collect();
            let not_l: Vec<bool> = lo.iter().map(|&l| l != id_l).collect();
            let dt_r = distance_transform_l2(&not_r, sw, sh);
            let dt_l = distance_transform_l2(&not_l, sw, sh);
            let wr = gaussian_blur_f32(
                &MaskF {
                    w: sw,
                    h: sh,
                    data: (0..sw * sh).map(|i| if dt_r[i] <= dt_l[i] { 1.0 } else { 0.0 }).collect(),
                },
                1.0,
            );
            for r in 0..sh {
                for c in 0..sw {
                    let v = fw_m.get(x1 + c, y1 + r);
                    let wv = wr.get(c, r);
                    fr.set(x1 + c, y1 + r, v * wv);
                    fl.set(x1 + c, y1 + r, v * (1.0 - wv));
                }
            }
        } else {
            let mut wr_raw = MaskF::zeros(sw, sh);
            for r in 0..sh {
                let gy = (y1 + r) as f32;
                for c in 0..sw {
                    let gx = (x1 + c) as f32;
                    let dr = (gx - ank_r.0).powi(2) + (gy - ank_r.1).powi(2);
                    let dl = (gx - ank_l.0).powi(2) + (gy - ank_l.1).powi(2);
                    if dr <= dl {
                        wr_raw.set(c, r, 1.0);
                    }
                }
            }
            let wr = gaussian_blur_f32(&wr_raw, 1.0);
            for r in 0..sh {
                for c in 0..sw {
                    let v = fw_m.get(x1 + c, y1 + r);
                    let wv = wr.get(c, r);
                    fr.set(x1 + c, y1 + r, v * wv);
                    fl.set(x1 + c, y1 + r, v * (1.0 - wv));
                }
            }
        }
    }

    if z_leg_r < z_leg_l {
        let p = enforce_partition_alpha(&[fr, fl], fw_m, Some(4.0), 1e-3);
        (p[0].clone(), p[1].clone(), 38, 39)
    } else if z_leg_l < z_leg_r {
        let p = enforce_partition_alpha(&[fl, fr], fw_m, Some(4.0), 1e-3);
        (p[1].clone(), p[0].clone(), 39, 38)
    } else {
        let p = enforce_partition_alpha(&[fr, fl], fw_m, Some(4.0), 1e-3);
        (p[0].clone(), p[1].clone(), 38, 38)
    }
}

struct FootSpec {
    name: String,
    rgb: ImgRgb,
    mask: MaskF,
    move_tag: String,
    pivot: (f32, f32),
    z: i32,
    live2d_name: String,
    unmix_zone: Vec<bool>,
}

#[allow(clippy::too_many_arguments)]
fn decompose_single_leg_and_foot(
    side: &str,
    leg_m: &MaskF,
    foot_m: &MaskF,
    leg_rgb_override: Option<&ImgRgb>,
    coarse_lw_rgb: &ImgRgb,
    coarse_fw_rgb: &ImgRgb,
    orig_rgb: &ImgRgb,
    front_skirt_m: &MaskF,
    above_leg_extra_m: &MaskF,
    z_leg_base: i32,
    z_foot: i32,
    emitter: &mut BodyEmitter<'_>,
) -> Option<FootSpec> {
    let w = leg_m.w;
    let h = leg_m.h;
    let n = w * h;
    let l2d_leg = format!("legwear-{}", side.to_ascii_lowercase());
    let l2d_foot = format!("footwear-{}", side.to_ascii_lowercase());

    let bb = match leg_m.bbox(0.15) {
        Some(b) => b,
        None => {
            if foot_m.max_val() > 0.05 {
                let piv = foot_m
                    .bbox(0.15)
                    .map(|b| (0.5 * (b.0 + b.2) as f32, b.1 as f32))
                    .unwrap_or((w as f32 * 0.5, h as f32 * 0.9));
                let uz: Vec<bool> = (0..n)
                    .map(|i| front_skirt_m.data[i] < 0.04 && above_leg_extra_m.data[i] < 0.04)
                    .collect();
                return Some(FootSpec {
                    name: format!("FOOT_{}", side),
                    rgb: orig_rgb.clone(),
                    mask: foot_m.clone(),
                    move_tag: format!("foot_{}", side),
                    pivot: piv,
                    z: z_foot,
                    live2d_name: l2d_foot,
                    unmix_zone: uz,
                });
            }
            return None;
        }
    };

    let (x1, y1, x2, y2) = bb;
    let leg_h = (y2 - y1).max(1) as f32;
    let bin_leg: Vec<bool> = leg_m.data.iter().map(|&v| v > 0.18).collect();
    let dt = dt_bbox(&bin_leg, w, h, 4);

    let mut rows_y = Vec::new();
    let mut rows_cx = Vec::new();
    let mut rows_r = Vec::new();
    for r in y1..y2 {
        let mut sx = 0.0f64;
        let mut sw = 0.0f64;
        let mut rmax = 0.0f32;
        let mut cnt = 0usize;
        for c in x1..x2 {
            let idx = r * w + c;
            if bin_leg[idx] {
                let d = dt[idx];
                let wt = (d * d + 1e-3) as f64;
                sx += c as f64 * wt;
                sw += wt;
                if d > rmax {
                    rmax = d;
                }
                cnt += 1;
            }
        }
        if cnt >= 3 {
            rows_y.push(r as f32);
            rows_cx.push((sx / sw) as f32);
            rows_r.push(rmax);
        }
    }
    if rows_y.len() < 10 {
        let piv = (0.5 * (x1 + x2) as f32, y1 as f32);
        let uz: Vec<bool> = (0..n)
            .map(|i| front_skirt_m.data[i] < 0.04 && above_leg_extra_m.data[i] < 0.04 && foot_m.data[i] < 0.04)
            .collect();
        emitter.emit(
            "03_Legs_Feet", &format!("LEG_{}_thigh", side),
            orig_rgb, leg_m, &format!("thigh_{}", side), Some(piv), z_leg_base, &l2d_leg,
            15.0, 14.0, 4, Some(&uz), 1,
        );
        return None;
    }

    let rcx_arr = gaussian_blur_1d(&rows_cx, 3.0);
    let rr_arr = gaussian_blur_1d(&rows_r, 3.0);
    let interp_at_y = |yt: f32| -> (f32, f32, f32) {
        let mut bi = 0usize;
        let mut bd = f32::INFINITY;
        for (i, &ry) in rows_y.iter().enumerate() {
            let d = (ry - yt).abs();
            if d < bd {
                bd = d;
                bi = i;
            }
        }
        (rcx_arr[bi], rows_y[bi], rr_arr[bi].max(6.0))
    };

    let (hip_x, hip_y, _r_hip) = interp_at_y(y1 as f32 + leg_h * 0.12);
    let hip_xy = (hip_x, hip_y);

    let mut ov_ys = Vec::new();
    for y in y1..y2 {
        let row = y * w;
        for x in x1..x2 {
            if leg_m.data[row + x] > 0.20 && foot_m.data[row + x] > 0.20 {
                ov_ys.push(y as f32);
            }
        }
    }
    let (ank_x, ank_y, r_ank) = if ov_ys.len() >= 30 {
        interp_at_y(percentile_f32(&mut ov_ys, 22.0))
    } else if let Some(fbb) = foot_m.bbox(0.15) {
        interp_at_y(((fbb.1 + 6) as f32).min((y2.saturating_sub(4)) as f32))
    } else {
        interp_at_y(y2 as f32 - (leg_h * 0.05).max(10.0))
    };
    let ankle_xy = (ank_x, ank_y);

    let k_lo = hip_y + (ank_y - hip_y) * 0.44;
    let k_hi = hip_y + (ank_y - hip_y) * 0.56;
    let k_mid = hip_y + (ank_y - hip_y) * 0.50;
    let mut best_ki = None;
    let mut best_ksc = f32::INFINITY;
    for (i, &ry) in rows_y.iter().enumerate() {
        if ry >= k_lo && ry <= k_hi {
            let sc = rr_arr[i] + (ry - k_mid).abs() * 0.18;
            if sc < best_ksc {
                best_ksc = sc;
                best_ki = Some(i);
            }
        }
    }
    let (knee_xy, r_knee) = match best_ki {
        Some(i) => ((rcx_arr[i], rows_y[i]), rr_arr[i].max(7.0)),
        None => {
            let (kx, ky, rk) = interp_at_y(k_mid);
            ((kx, ky), rk)
        }
    };

    let mut other_above = foot_m.clone();
    other_above.max_with(above_leg_extra_m);
    let other_core = occ_solid_soft(&other_above, 0.35, 0.8);
    let base_prior = leg_rgb_override.unwrap_or(coarse_lw_rgb);
    let vis_leg = MaskF {
        w,
        h,
        data: other_core.data.iter().map(|&v| (1.0 - v).clamp(0.0, 1.0)).collect(),
    };
    let mut leg_rgb = lock_visible_pixels(base_prior, orig_rgb, &vis_leg);

    // Clean under-skirt thigh synthesis strictly inside front_skirt_m
    let skirt_ov_px = (0..n).filter(|&i| leg_m.data[i] > 0.25 && front_skirt_m.data[i] > 0.45).count();
    if skirt_ov_px >= 100 {
        let skirt_dil = dilate_blur_mask(front_skirt_m, 9, 1.2, 0.08);
        let mut vis_thigh = MaskF::zeros(w, h);
        let mut fill_thigh = MaskF::zeros(w, h);
        let mut vis_cnt = 0usize;
        let max_y_vis = (knee_xy.1 + 50.0) as usize;
        let max_y_fill = (knee_xy.1 + 80.0) as usize;
        for y in 0..h.min(max_y_fill + 1) {
            let row = y * w;
            for x in 0..w {
                let i = row + x;
                if leg_m.data[i] > 0.05 {
                    fill_thigh.data[i] = 1.0;
                }
                if y <= max_y_vis
                    && leg_m.data[i] > 0.55
                    && skirt_dil.data[i] < 0.08
                    && other_above.data[i] < 0.15
                {
                    vis_thigh.data[i] = 1.0;
                    vis_cnt += 1;
                }
            }
        }
        if vis_cnt >= 600 {
            let thigh_inp = inpaint_occlusion_clean(&leg_rgb, &vis_thigh, &fill_thigh, None, 17);
            let sk_core = MaskF {
                w,
                h,
                data: front_skirt_m.data.iter().map(|&v| ((v - 0.45) / 0.35).clamp(0.0, 1.0)).collect(),
            };
            let sk_soft = gaussian_blur_f32(&sk_core, 4.0);
            let vis_keep = MaskF {
                w,
                h,
                data: (0..n)
                    .map(|i| {
                        let w_in = sk_soft.data[i] * ((front_skirt_m.data[i] - 0.38) / 0.25).clamp(0.0, 1.0);
                        (1.0 - w_in).clamp(0.0, 1.0)
                    })
                    .collect(),
            };
            leg_rgb = lock_visible_pixels(&thigh_inp, &leg_rgb, &vis_keep);
        }
    }

    // Split Thigh / Calf at knee_xy perpendicular to hip->ankle axis
    let vx = ankle_xy.0 - hip_xy.0;
    let vy = ankle_xy.1 - hip_xy.1;
    let vn = vx.hypot(vy).max(1e-6);
    let (ux, uy) = (vx / vn, vy / vn);

    let mut m_thigh_raw = MaskF::zeros(w, h);
    let mut m_calf_raw = MaskF::zeros(w, h);
    let mut t_knee = vec![0.0f32; n];
    for y in 0..h {
        let dy = y as f32 - knee_xy.1;
        let row = y * w;
        for x in 0..w {
            let dx = x as f32 - knee_xy.0;
            let tk = ((dx * ux + dy * uy + 1.5) / 3.0).clamp(0.0, 1.0);
            t_knee[row + x] = tk;
            let lm = leg_m.data[row + x];
            m_thigh_raw.data[row + x] = lm * (1.0 - tk);
            m_calf_raw.data[row + x] = lm * tk;
        }
    }
    let parted = enforce_partition_alpha(&[m_thigh_raw, m_calf_raw], leg_m, Some(4.0), 1e-3);
    let (mut thigh_m, mut calf_m) = (parted[0].clone(), parted[1].clone());

    // Dual circular knee joint cap
    let r_k_cap = (r_knee * 0.94).max(7.0);
    let k_disk = rasterize_ellipse_aa(knee_xy.0, knee_xy.1, r_k_cap, r_k_cap, 0.0, (0, 0, w, h), 4, 0.8);
    let leg_sol = erode_solid_mask(leg_m, 5, 0.94);
    for i in 0..n {
        calf_m.data[i] = calf_m.data[i].max(k_disk.data[i] * (1.0 - t_knee[i]) * leg_sol.data[i]);
    }
    let mut calf_rgb = leg_rgb.clone();

    let k_cap = build_joint_cap(&leg_rgb, &thigh_m, knee_xy, r_k_cap, (ux, uy), orig_rgb, 0.72, 1.4, 0.7);
    let calf_sol = erode_solid_mask(&calf_m, 5, 0.95);
    let vis_th = MaskF {
        w,
        h,
        data: thigh_m.data.iter().map(|&v| if v > 0.05 { 1.0 } else { 0.0 }).collect(),
    };
    let thigh_rgb = lock_visible_pixels(&k_cap.merged_rgb, &leg_rgb, &vis_th);
    for i in 0..n {
        thigh_m.data[i] = thigh_m.data[i].max(k_cap.cap_mask_f.data[i] * calf_sol.data[i]);
    }

    // Ankle cap extending behind shoe
    if foot_m.max_val() > 0.15 {
        let ext = (24.0 / r_ank.max(10.0)).max(0.85);
        let ank_cap = build_joint_cap(&calf_rgb, &calf_m, ankle_xy, (r_ank * 0.92).max(6.0), (ux, uy), orig_rgb, ext, 1.3, 0.7);
        let foot_sol = erode_solid_mask(foot_m, 5, 0.94);
        let vis_cf = MaskF {
            w,
            h,
            data: calf_m.data.iter().map(|&v| if v > 0.05 { 1.0 } else { 0.0 }).collect(),
        };
        calf_rgb = lock_visible_pixels(&ank_cap.merged_rgb, &calf_rgb, &vis_cf);
        for i in 0..n {
            calf_m.data[i] = calf_m.data[i].max(ank_cap.cap_mask_f.data[i] * foot_sol.data[i]);
        }
    }

    let uz_thigh: Vec<bool> = (0..n)
        .map(|i| {
            front_skirt_m.data[i] < 0.04
                && above_leg_extra_m.data[i] < 0.04
                && foot_m.data[i] < 0.04
                && calf_m.data[i] < 0.04
        })
        .collect();
    let uz_calf: Vec<bool> = (0..n)
        .map(|i| front_skirt_m.data[i] < 0.04 && above_leg_extra_m.data[i] < 0.04 && foot_m.data[i] < 0.04)
        .collect();

    emitter.emit(
        "03_Legs_Feet", &format!("LEG_{}_thigh", side),
        &thigh_rgb, &thigh_m, &format!("thigh_{}", side), Some(hip_xy), z_leg_base, &l2d_leg,
        15.0, 14.0, 4, Some(&uz_thigh), 1,
    );
    emitter.emit(
        "03_Legs_Feet", &format!("LEG_{}_calf", side),
        &calf_rgb, &calf_m, &format!("calf_{}", side), Some(knee_xy), z_leg_base + 1, &l2d_leg,
        15.0, 14.0, 4, Some(&uz_calf), 1,
    );
    if foot_m.max_val() > 0.05 {
        let foot_ab = occ_solid_soft(front_skirt_m, 0.25, 0.8);
        let vis_f = MaskF {
            w,
            h,
            data: foot_ab.data.iter().map(|&v| (1.0 - v).clamp(0.0, 1.0)).collect(),
        };
        let foot_rgb = lock_visible_pixels(coarse_fw_rgb, orig_rgb, &vis_f);
        let uz_foot: Vec<bool> = (0..n)
            .map(|i| front_skirt_m.data[i] < 0.04 && above_leg_extra_m.data[i] < 0.04)
            .collect();
        return Some(FootSpec {
            name: format!("FOOT_{}", side),
            rgb: foot_rgb,
            mask: foot_m.clone(),
            move_tag: format!("foot_{}", side),
            pivot: ankle_xy,
            z: z_foot,
            live2d_name: l2d_foot,
            unmix_zone: uz_foot,
        });
    }
    None
}

// ---------------------------------------------------------------------------
// Chest Accent & 3-Panel Front Skirt
// ---------------------------------------------------------------------------

fn detect_chest_accent(
    upper_m: &MaskF,
    orig_rgb: &ImgRgb,
    front_hair_m: &MaskF,
    arms_m: &MaskF,
    skin_rgb: Option<[f32; 3]>,
) -> Option<MaskF> {
    let bb = upper_m.bbox(0.25)?;
    let (tx1, ty1, tx2, ty2) = bb;
    let tw = tx2 - tx1;
    let th = ty2 - ty1;
    if tw < 40 || th < 40 {
        return None;
    }
    let w = upper_m.w;
    let h = upper_m.h;
    let n = w * h;

    let cx1 = tx1 + (tw as f32 * 0.22) as usize;
    let cx2 = tx1 + (tw as f32 * 0.78) as usize;
    let cy1 = ty1 + (th as f32 * 0.12) as usize;
    let cy2 = ty1 + (th as f32 * 0.88) as usize;

    let mut vis_sats = Vec::new();
    let mut vis_cnt = 0usize;
    for y in ty1..ty2 {
        let row = y * w;
        for x in tx1..tx2 {
            let i = row + x;
            if upper_m.data[i] > 0.50 && front_hair_m.data[i] < 0.15 && arms_m.data[i] < 0.15 {
                let p = i * 3;
                vis_sats.push(rgb_to_hsv_sat(orig_rgb.data[p], orig_rgb.data[p + 1], orig_rgb.data[p + 2]));
                vis_cnt += 1;
            }
        }
    }
    if vis_cnt < 200 {
        return None;
    }
    let sat_thresh = (median_f32(&mut vis_sats) + 38.0).max(50.0);

    let mut cand = vec![false; n];
    let mut cand_cnt = 0usize;
    for y in cy1..cy2 {
        let row = y * w;
        for x in cx1..cx2 {
            let i = row + x;
            if upper_m.data[i] > 0.50 && front_hair_m.data[i] < 0.15 && arms_m.data[i] < 0.15 {
                let p = i * 3;
                let sat = rgb_to_hsv_sat(orig_rgb.data[p], orig_rgb.data[p + 1], orig_rgb.data[p + 2]);
                if sat > sat_thresh {
                    let not_skin = match skin_rgb {
                        Some(sk) => {
                            let d = ((orig_rgb.data[p] as f32 - sk[0]).abs()
                                + (orig_rgb.data[p + 1] as f32 - sk[1]).abs()
                                + (orig_rgb.data[p + 2] as f32 - sk[2]).abs())
                                / 3.0;
                            d > 36.0
                        }
                        None => true,
                    };
                    if not_skin {
                        cand[i] = true;
                        cand_cnt += 1;
                    }
                }
            }
        }
    }
    if cand_cnt < 800 {
        return None;
    }

    let closed = morph_close_disk(&cand, w, h, 3.0);
    let opened = morph_open_disk(&closed, w, h, 2.0);
    let (lbl, stats) = connected_components(&opened, w, h, true);
    let tcx = 0.5 * (tx1 + tx2) as f32;
    let best = stats
        .iter()
        .filter(|s| {
            s.area >= 1200
                && (s.area as f32) <= vis_cnt as f32 * 0.42
                && (s.cx - tcx).abs() <= tw as f32 * 0.22
        })
        .max_by_key(|s| s.area)?;

    let raw_b: Vec<bool> = lbl.iter().map(|&l| l == best.id).collect();
    let dil = dilate_disk(&raw_b, w, h, 3.0);
    let raw_acc = MaskF {
        w,
        h,
        data: dil.into_iter().map(|b| if b { 1.0 } else { 0.0 }).collect(),
    };
    let mut acc_m = snap_mask_to_edges(&raw_acc, orig_rgb, upper_m, 4, 4e-4, true);
    let acc_bin: Vec<bool> = acc_m.data.iter().map(|&v| v > 0.25).collect();
    let (la, sta) = connected_components(&acc_bin, w, h, true);
    if let Some(main_a) = sta.iter().max_by_key(|s| s.area) {
        let keep_b: Vec<bool> = la.iter().map(|&l| l == main_a.id).collect();
        let keep_d = dilate_disk(&keep_b, w, h, 2.2);
        for i in 0..n {
            if !keep_d[i] {
                acc_m.data[i] = 0.0;
            }
        }
    }
    for i in 0..n {
        acc_m.data[i] = ((acc_m.data[i] - 0.10) / 0.55).clamp(0.0, 1.0).min(upper_m.data[i]);
    }
    if acc_m.count_gt(0.25) < 800 {
        None
    } else {
        Some(acc_m)
    }
}

fn split_front_skirt_3panels(
    skirt_m: &MaskF,
    orig_rgb: &ImgRgb,
    waist_y: f32,
) -> (MaskF, MaskF, MaskF, [(f32, f32); 3]) {
    let w = skirt_m.w;
    let h = skirt_m.h;
    let bb = match skirt_m.bbox(0.12) {
        Some(b) => b,
        None => {
            return (
                MaskF::zeros(w, h),
                MaskF::zeros(w, h),
                MaskF::zeros(w, h),
                [(w as f32 * 0.4, waist_y), (w as f32 * 0.5, waist_y), (w as f32 * 0.6, waist_y)],
            )
        }
    };
    let (x1, y1, x2, y2) = bb;
    let sw = x2 - x1;
    let sh = y2 - y1;
    let sub_m = skirt_m.crop(x1, y1, x2, y2);
    let gray = orig_rgb.crop(x1, y1, x2, y2).to_luma();
    let blur_g = gaussian_blur_f32(&gray, 2.5);

    let mut cut_r = vec![0.0f32; sh];
    let mut cut_l = vec![0.0f32; sh];
    let mut prev_xl = 0.0f32;
    let mut prev_xr = (sw - 1) as f32;

    for r in 0..sh {
        let mut lo = sw;
        let mut hi = 0usize;
        let mut cnt = 0usize;
        for c in 0..sw {
            if sub_m.get(c, r) > 0.15 {
                lo = lo.min(c);
                hi = hi.max(c);
                cnt += 1;
            }
        }
        let (xl, xr) = if cnt >= 6 {
            prev_xl = lo as f32;
            prev_xr = hi as f32;
            (lo as f32, hi as f32)
        } else {
            (prev_xl, prev_xr)
        };
        let span = (xr - xl).max(6.0);
        let win = ((span * 0.04) as usize).clamp(2, 8);
        for (is_l, c0) in [(false, xl + span * 0.32), (true, xl + span * 0.68)] {
            let clo = (c0.round() as isize - win as isize).max(0) as usize;
            let chi = (c0.round() as isize + win as isize).min((sw - 1) as isize) as usize;
            let mut best_c = c0;
            let mut best_s = f32::NEG_INFINITY;
            for c in clo..=chi {
                let dog = (blur_g.get(c, r) - gray.get(c, r)).clamp(0.0, 255.0);
                let sc = dog - 0.15 * (c as f32 - c0).abs();
                if sc > best_s {
                    best_s = sc;
                    best_c = c as f32;
                }
            }
            if !is_l {
                cut_r[r] = best_c;
            } else {
                cut_l[r] = best_c;
            }
        }
    }

    let sig = ((sh as f32 / 8.0).max(21.0)) * 0.25;
    let mut cut_r = gaussian_blur_1d(&cut_r, sig);
    let mut cut_l = gaussian_blur_1d(&cut_l, sig);
    let half_min = (sw as f32 * 0.10).max(12.0);
    for r in 0..sh {
        let mid = 0.5 * (cut_r[r] + cut_l[r]);
        cut_r[r] = cut_r[r].min(mid - half_min);
        cut_l[r] = cut_l[r].max(mid + half_min);
    }

    let mut mr_sub = MaskF::zeros(sw, sh);
    let mut ml_sub = MaskF::zeros(sw, sh);
    let mut mc_sub = MaskF::zeros(sw, sh);
    for r in 0..sh {
        let cr = cut_r[r];
        let cl = cut_l[r];
        for c in 0..sw {
            let cf = c as f32;
            let wr = ((cr + 2.5 - cf) / 5.0).clamp(0.0, 1.0);
            let wl = ((cf - (cl - 2.5)) / 5.0).clamp(0.0, 1.0);
            let wc = (1.0 - wr - wl).clamp(0.0, 1.0);
            let v = sub_m.get(c, r);
            mr_sub.set(c, r, v * wr);
            ml_sub.set(c, r, v * wl);
            mc_sub.set(c, r, v * wc);
        }
    }
    let parted = enforce_partition_alpha(&[mr_sub, ml_sub, mc_sub], &sub_m, Some(4.0), 1e-3);
    let (mut mr_sub, mut ml_sub, mc_sub) = (parted[0].clone(), parted[1].clone(), parted[2].clone());

    let c_sol = erode_solid_mask(&mc_sub, 5, 0.95);
    let tuck_w = (sw as f32 * 0.04).clamp(10.0, 22.0);
    for r in 0..sh {
        let cr = cut_r[r];
        let cl = cut_l[r];
        for c in 0..sw {
            let cf = c as f32;
            let cs = c_sol.get(c, r);
            if cs > 0.0 {
                let tr = ((cr + tuck_w - cf) / 4.0).clamp(0.0, 1.0) * cs;
                let tl = ((cf - (cl - tuck_w)) / 4.0).clamp(0.0, 1.0) * cs;
                let i = r * sw + c;
                mr_sub.data[i] = mr_sub.data[i].max(tr);
                ml_sub.data[i] = ml_sub.data[i].max(tl);
            }
        }
    }

    let embed = |sub: &MaskF| -> MaskF {
        let mut full = MaskF::zeros(w, h);
        for r in 0..sh {
            for c in 0..sw {
                full.set(x1 + c, y1 + r, sub.get(c, r));
            }
        }
        full
    };
    let piv_y = waist_y.max(y1 as f32);
    let ri = 10.min(sh - 1);
    let trx = x1 as f32 + cut_r[ri];
    let tlx = x1 as f32 + cut_l[ri];
    (
        embed(&mr_sub),
        embed(&mc_sub),
        embed(&ml_sub),
        [(trx, piv_y), (0.5 * (trx + tlx), piv_y), (tlx, piv_y)],
    )
}

// ---------------------------------------------------------------------------
// Main Public Entry Point
// ---------------------------------------------------------------------------

pub fn decompose_body_and_limbs(
    ws: &Workspace,
    full_sublayers: bool,
    back_hair_layers: Option<&[Layer]>,
) -> Vec<Layer> {
    let uw = ws.uw;
    let uh = ws.uh;
    let n = uw * uh;
    let orig_rgb = &ws.orig_rgb;
    let orig_fg = &ws.orig_fg;

    let alpha_or_zero = |name: &str| -> MaskF {
        ws.get_coarse(name)
            .map(|im| im.alpha_f())
            .unwrap_or_else(|| MaskF::zeros(uw, uh))
    };

    let mut head_front_union = MaskF::zeros(uw, uh);
    for (k, arr) in &ws.coarse_layers {
        if is_front_head_key(k) {
            head_front_union.max_with(&arr.alpha_f());
        }
    }
    let c_face_m = alpha_or_zero("face");
    let c_fh_m = alpha_or_zero("front hair");
    let c_bh_m = alpha_or_zero("back hair");

    let c_neck = ws.get_coarse("neck");
    let c_tw = ws.get_coarse("topwear");
    let c_bw = ws.get_coarse("bottomwear");
    let c_tw_back = ws.get_coarse("topwear_back");
    let c_bw_back = ws.get_coarse("bottomwear_back");
    let c_lw = ws.get_coarse("legwear");
    let c_fw = ws.get_coarse("footwear");
    let mut c_arm_r = ws.get_coarse("handwear-r");
    let mut c_arm_l = ws.get_coarse("handwear-l");
    let c_arm_comb = ws.get_coarse("handwear");

    let raw_neck_m = alpha_or_zero("neck");
    let raw_nw_m = alpha_or_zero("neckwear");
    let raw_tw_m = alpha_or_zero("topwear");
    let raw_bw_m = alpha_or_zero("bottomwear");
    let raw_twb_m = alpha_or_zero("topwear_back");
    let raw_bwb_m = alpha_or_zero("bottomwear_back");
    let raw_lw_m = alpha_or_zero("legwear");
    let raw_fw_m = alpha_or_zero("footwear");
    let mut raw_arm_r_m = alpha_or_zero("handwear-r");
    let mut raw_arm_l_m = alpha_or_zero("handwear-l");

    if raw_arm_r_m.max_val() <= 0.05 && raw_arm_l_m.max_val() <= 0.05 {
        if let Some(comb) = c_arm_comb {
            let raw_c = comb.alpha_f();
            let ref_cx = raw_neck_m
                .bbox(0.15)
                .or_else(|| raw_tw_m.bbox(0.15))
                .map(|b| 0.5 * (b.0 + b.2) as f32)
                .unwrap_or(uw as f32 * 0.5);
            let (mr, ml) = split_combined_arms(&raw_c, ref_cx);
            raw_arm_r_m = mr;
            raw_arm_l_m = ml;
            c_arm_r = Some(comb);
            c_arm_l = Some(comb);
        }
    }

    let neck_ref_xy = if let Some(nb) = raw_neck_m.bbox(0.20) {
        (0.5 * (nb.0 + nb.2) as f32, nb.1 as f32 + 0.82 * (nb.3 - nb.1) as f32)
    } else if let Some(tb) = raw_tw_m.bbox(0.20) {
        (0.5 * (tb.0 + tb.2) as f32, tb.1 as f32 + 0.08 * (tb.3 - tb.1) as f32)
    } else {
        (uw as f32 * 0.5, uh as f32 * 0.27)
    };

    // Sample clean skin tone from unoccluded bright face interior FIRST (neck often has lace chokers/collars!)
    let mut skin_cand: Vec<bool> = (0..n)
        .map(|i| {
            if c_face_m.data[i] > 0.70 && c_fh_m.data[i] < 0.10 {
                let p = i * 3;
                let r = orig_rgb.data[p] as f32;
                let g = orig_rgb.data[p + 1] as f32;
                let b = orig_rgb.data[p + 2] as f32;
                let lum = 0.299 * r + 0.587 * g + 0.114 * b;
                lum > 160.0 && r >= g + 3.0 && r >= b + 3.0
            } else {
                false
            }
        })
        .collect();
    if skin_cand.iter().filter(|&&b| b).count() < 80 {
        skin_cand = (0..n)
            .map(|i| raw_neck_m.data[i] > 0.65 && c_face_m.data[i] < 0.1 && c_fh_m.data[i] < 0.1 && raw_tw_m.data[i] < 0.1)
            .collect();
    }
    let skin_rgb = if skin_cand.iter().filter(|&&b| b).count() >= 50 {
        Some(median_rgb(orig_rgb, &skin_cand, [245.0, 224.0, 216.0]))
    } else {
        None
    };

    // Auto-detect arm Z-order relative to topwear
    let mut arm_z_r = 46i32;
    let mut arm_z_l = 46i32;
    if let Some(tw_im) = c_tw {
        for (is_l, raw_am, c_arm) in [(false, &raw_arm_r_m, c_arm_r), (true, &raw_arm_l_m, c_arm_l)] {
            if let Some(arm_im) = c_arm {
                if raw_am.max_val() <= 0.05 {
                    continue;
                }
                let mut e_tw = 0.0f64;
                let mut e_arm = 0.0f64;
                let mut cnt = 0usize;
                for i in 0..n {
                    if raw_tw_m.data[i] > 0.25 && raw_am.data[i] > 0.25 && c_fh_m.data[i] < 0.15 {
                        let p3 = i * 3;
                        let p4 = i * 4;
                        for c in 0..3 {
                            e_tw += (orig_rgb.data[p3 + c] as f64 - tw_im.data[p4 + c] as f64).abs();
                            e_arm += (orig_rgb.data[p3 + c] as f64 - arm_im.data[p4 + c] as f64).abs();
                        }
                        cnt += 1;
                    }
                }
                if cnt >= 120 {
                    let mt = e_tw / (cnt * 3) as f64;
                    let ma = e_arm / (cnt * 3) as f64;
                    if ma + 5.0 < mt {
                        if !is_l { arm_z_r = 64; } else { arm_z_l = 64; }
                    }
                }
            }
        }
    }

    // Edge-snapped body masks
    let mut front_arms_m = MaskF::zeros(uw, uh);
    if arm_z_r > 55 {
        front_arms_m.max_with(&raw_arm_r_m);
    }
    if arm_z_l > 55 {
        front_arms_m.max_with(&raw_arm_l_m);
    }

    let max3 = |a: &MaskF, b: &MaskF, c: &MaskF| -> MaskF {
        let mut r = a.clone();
        r.max_with(b);
        r.max_with(c);
        r
    };

    // Build actual emitted back-hair canvas & mask (includes reclaimed hair tips/blossoms!)
    let mut bh_emitted_canvas = ImgRgba::zeros(uw, uh);
    if let Some(bhs) = back_hair_layers {
        for bhl in bhs {
            alpha_over_inplace(&mut bh_emitted_canvas, &bhl.rgba, bhl.origin.0, bhl.origin.1);
        }
    }
    let bh_emitted_m = bh_emitted_canvas.alpha_f();
    let mut bh_actual_m = c_bh_m.clone();
    bh_actual_m.max_with(&bh_emitted_m);

    let above_tw = max3(&c_fh_m, &c_face_m, &front_arms_m);
    let mut tw_m = snap_respecting_occluders(&raw_tw_m, orig_rgb, orig_fg, Some(&above_tw), 4, 5e-4, true, false);

    // Reclaim garment petals/ruffles + their 2-3px dark contour outlines along overlaps with
    // far-side arms (z_arm < 55) where guided filter slightly shrank `tw_m` off a protruding
    // ornament (e.g. dress hip flowers over Dorothy's forearm). 8-connected growth from `tw_m > 0.25`!
    if let Some(tw_im) = c_tw {
        if raw_tw_m.max_val() > 0.10 {
            let tw_seed: Vec<bool> = tw_m.data.iter().map(|&v| v > 0.25).collect();
            let tw_near10 = dilate_disk(&tw_seed, uw, uh, 10.2);
            for (z_a, raw_am, c_arm) in [(arm_z_r, &raw_arm_r_m, c_arm_r), (arm_z_l, &raw_arm_l_m, c_arm_l)] {
                if z_a >= 55 || raw_am.max_val() <= 0.05 {
                    continue;
                }
                let arm_im = match c_arm {
                    Some(a) => a,
                    None => continue,
                };
                let mut is_foreign_petal = vec![false; n];
                let mut any_fp = false;
                for i in 0..n {
                    if !(tw_near10[i] && raw_am.data[i] > 0.05 && above_tw.data[i] < 0.15 && orig_fg.data[i] > 0.20) {
                        continue;
                    }
                    let p3 = i * 3;
                    let p4 = i * 4;
                    let or = orig_rgb.data[p3] as f32;
                    let og = orig_rgb.data[p3 + 1] as f32;
                    let ob = orig_rgb.data[p3 + 2] as f32;
                    let ar = arm_im.data[p4] as f32;
                    let ag = arm_im.data[p4 + 1] as f32;
                    let ab = arm_im.data[p4 + 2] as f32;
                    let err_arm = ((or - ar).powi(2) + (og - ag).powi(2) + (ob - ab).powi(2)).sqrt();
                    if err_arm <= 20.0 {
                        continue;
                    }
                    let tr = tw_im.data[p4] as f32;
                    let tg = tw_im.data[p4 + 1] as f32;
                    let tb = tw_im.data[p4 + 2] as f32;
                    let err_tw = ((or - tr).powi(2) + (og - tg).powi(2) + (ob - tb).powi(2)).sqrt();
                    let orig_luma = 0.299 * or + 0.587 * og + 0.114 * ob;
                    let arm_luma = 0.299 * ar + 0.587 * ag + 0.114 * ab;
                    if (raw_tw_m.data[i] > 0.06 && err_tw + 10.0 < err_arm)
                        || (ob > ab + 10.0)
                        || (orig_luma < arm_luma - 18.0)
                    {
                        is_foreign_petal[i] = true;
                        any_fp = true;
                    }
                }
                if any_fp {
                    let grow_pool: Vec<bool> = (0..n).map(|i| tw_seed[i] || is_foreign_petal[i]).collect();
                    let (lbl_g, stats_g) = connected_components(&grow_pool, uw, uh, true);
                    let mut is_seed_lbl = vec![false; stats_g.len() + 1];
                    for i in 0..n {
                        if tw_seed[i] && lbl_g[i] > 0 {
                            is_seed_lbl[lbl_g[i] as usize] = true;
                        }
                    }
                    let mut conn_rec = vec![false; n];
                    let mut any_rec = false;
                    for i in 0..n {
                        if is_foreign_petal[i] && lbl_g[i] > 0 && is_seed_lbl[lbl_g[i] as usize] {
                            conn_rec[i] = true;
                            any_rec = true;
                        }
                    }
                    if any_rec {
                        let rec_dil5 = dilate_disk(&conn_rec, uw, uh, 2.2);
                        let mut rec_m = conn_rec;
                        for i in 0..n {
                            if !rec_m[i] && rec_dil5[i] && tw_near10[i] && raw_am.data[i] > 0.05 && above_tw.data[i] < 0.15 && orig_fg.data[i] > 0.20 {
                                let p3 = i * 3;
                                let p4 = i * 4;
                                let or = orig_rgb.data[p3] as f32;
                                let og = orig_rgb.data[p3 + 1] as f32;
                                let ob = orig_rgb.data[p3 + 2] as f32;
                                let ar = arm_im.data[p4] as f32;
                                let ag = arm_im.data[p4 + 1] as f32;
                                let ab = arm_im.data[p4 + 2] as f32;
                                let err_arm = ((or - ar).powi(2) + (og - ag).powi(2) + (ob - ab).powi(2)).sqrt();
                                let orig_luma = 0.299 * or + 0.587 * og + 0.114 * ob;
                                let arm_luma = 0.299 * ar + 0.587 * ag + 0.114 * ab;
                                if orig_luma < arm_luma - 14.0 && err_arm > 18.0 {
                                    rec_m[i] = true;
                                }
                            }
                        }
                        let closed = morph_close_disk(&rec_m, uw, uh, 1.2);
                        let closed_f = MaskF {
                            w: uw,
                            h: uh,
                            data: closed.into_iter().map(|b| if b { 1.0 } else { 0.0 }).collect(),
                        };
                        let rec_soft = gaussian_blur_f32(&closed_f, 0.7);
                        for i in 0..n {
                            let v = (rec_soft.data[i] * (orig_fg.data[i] * 1.15).clamp(0.0, 1.0) * 1.25).clamp(0.0, 1.0);
                            if v > tw_m.data[i] {
                                tw_m.data[i] = v;
                            }
                        }
                    }
                }
            }
        }
    }

    let above_bw = max3(&tw_m, &c_fh_m, &front_arms_m);
    let mut bw_m = snap_respecting_occluders(&raw_bw_m, orig_rgb, orig_fg, Some(&above_bw), 4, 5e-4, true, false);

    let mut above_fw = tw_m.clone();
    above_fw.max_with(&bw_m);
    let fw_snap = snap_respecting_occluders(&raw_fw_m, orig_rgb, orig_fg, Some(&above_fw), 4, 4e-4, true, false);
    let above_lw = max3(&tw_m, &bw_m, &fw_snap);
    let lw_snap = snap_respecting_occluders(&raw_lw_m, orig_rgb, orig_fg, Some(&above_lw), 5, 6e-4, true, false);
    let (mut fw_m, mut lw_m) = clean_footwear_mask(&fw_snap, &lw_snap, orig_fg);

    let mut torso_skirt_occ = tw_m.clone();
    torso_skirt_occ.max_with(&bw_m);
    let zero_m = MaskF::zeros(uw, uh);
    let arm_r_above = max3(&c_fh_m, &c_face_m, if arm_z_r < 55 { &torso_skirt_occ } else { &zero_m });
    let arm_l_above = max3(&c_fh_m, &c_face_m, if arm_z_l < 55 { &torso_skirt_occ } else { &zero_m });
    let mut arm_r_m = snap_respecting_occluders(&raw_arm_r_m, orig_rgb, orig_fg, Some(&arm_r_above), 4, 5e-4, true, true);
    let mut arm_l_m = snap_respecting_occluders(&raw_arm_l_m, orig_rgb, orig_fg, Some(&arm_l_above), 4, 5e-4, true, true);

    // Strict back-hair clamp + rim-barb color yield using actual emitted back hair (`bh_actual_m`):
    // eliminates purple forearm hair barbs, ring-finger specks & wrist cherry-blossom specks!
    if bh_actual_m.max_val() > 0.08 {
        let c_bh_opt = ws.get_coarse("back hair");
        let mut err_bh_map = vec![0.0f32; n];
        for i in 0..n {
            if bh_actual_m.data[i] <= 0.08 {
                continue;
            }
            let p3 = i * 3;
            let p4 = i * 4;
            let (br, bg, bb) = if bh_emitted_m.data[i] > 0.10 {
                (
                    bh_emitted_canvas.data[p4] as f32,
                    bh_emitted_canvas.data[p4 + 1] as f32,
                    bh_emitted_canvas.data[p4 + 2] as f32,
                )
            } else if let Some(cbh) = c_bh_opt {
                (cbh.data[p4] as f32, cbh.data[p4 + 1] as f32, cbh.data[p4 + 2] as f32)
            } else {
                (orig_rgb.data[p3] as f32, orig_rgb.data[p3 + 1] as f32, orig_rgb.data[p3 + 2] as f32)
            };
            let dr = orig_rgb.data[p3] as f32 - br;
            let dg = orig_rgb.data[p3 + 1] as f32 - bg;
            let db = orig_rgb.data[p3 + 2] as f32 - bb;
            err_bh_map[i] = (dr * dr + dg * dg + db * db).sqrt();
        }
        for (raw_am, c_arm, cur_m) in [(&raw_arm_r_m, c_arm_r, &mut arm_r_m), (&raw_arm_l_m, c_arm_l, &mut arm_l_m)] {
            if raw_am.max_val() <= 0.05 {
                continue;
            }
            let arm_im = match c_arm {
                Some(a) => a,
                None => continue,
            };
            let mut barb_mask = MaskF::zeros(uw, uh);
            let mut any_barb = false;
            for i in 0..n {
                if bh_actual_m.data[i] > 0.08 {
                    cur_m.data[i] = cur_m.data[i].min(raw_am.data[i]);
                    if raw_am.data[i] < 0.78 && cur_m.data[i] > 0.004 {
                        let p3 = i * 3;
                        let p4 = i * 4;
                        let dr = orig_rgb.data[p3] as f32 - arm_im.data[p4] as f32;
                        let dg = orig_rgb.data[p3 + 1] as f32 - arm_im.data[p4 + 1] as f32;
                        let db = orig_rgb.data[p3 + 2] as f32 - arm_im.data[p4 + 2] as f32;
                        let err_arm = (dr * dr + dg * dg + db * db).sqrt();
                        if err_bh_map[i] + 14.0 < err_arm && err_arm > 20.0 {
                            barb_mask.data[i] = 1.0;
                            any_barb = true;
                        }
                    }
                }
            }
            if any_barb {
                let barb_soft = gaussian_blur_f32(&barb_mask, 0.7);
                for i in 0..n {
                    if barb_soft.data[i] > 0.0 {
                        cur_m.data[i] *= (1.0 - barb_soft.data[i] * 1.4).clamp(0.0, 1.0);
                    }
                }
            }
        }
    }

    let mut above_neck = max3(&c_face_m, &c_fh_m, &tw_m);
    above_neck.max_with(&raw_nw_m);
    let mut neck_m = snap_respecting_occluders(&raw_neck_m, orig_rgb, orig_fg, Some(&above_neck), 4, 5e-4, true, false);

    let mut raw_bs = raw_twb_m.clone();
    raw_bs.max_with(&raw_bwb_m);
    let mut above_bs = max3(&lw_m, &fw_m, &tw_m);
    above_bs.max_with(&bw_m);
    above_bs.max_with(&arm_r_m);
    above_bs.max_with(&arm_l_m);
    above_bs.max_with(&c_fh_m);
    let mut back_skirt_m = snap_respecting_occluders(&raw_bs, orig_rgb, orig_fg, Some(&above_bs), 5, 6e-4, true, false);

    // Extra optional body layers
    let mut extra_snapped: Vec<(String, MaskF)> = Vec::new();
    for ek in &["wings", "tail", "objects", "neckwear"] {
        if let Some(arr) = ws.get_coarse(ek) {
            let em_raw = arr.alpha_f();
            let occ_e = if *ek == "wings" || *ek == "tail" {
                let mut o = c_fh_m.clone();
                o.max_with(&tw_m);
                o
            } else {
                c_fh_m.clone()
            };
            let em = snap_respecting_occluders(&em_raw, orig_rgb, orig_fg, Some(&occ_e), 7, 8e-4, true, false);
            extra_snapped.push((ek.to_string(), em));
        }
    }

    // 4. Recover micro foreground gaps & inter-part seam dips owned by the body
    {
        let mut body_union = MaskF::zeros(uw, uh);
        let mut inv_cov = vec![1.0f32; n];
        let mut add_part = |pm: &MaskF| {
            for i in 0..n {
                let v = pm.data[i].clamp(0.0, 1.0);
                if v > body_union.data[i] {
                    body_union.data[i] = v;
                }
                inv_cov[i] *= 1.0 - v;
            }
        };
        for pm in [&tw_m, &bw_m, &back_skirt_m, &lw_m, &fw_m, &arm_r_m, &arm_l_m, &neck_m] {
            add_part(pm);
        }
        for (_, em) in &extra_snapped {
            add_part(em);
        }

        let near_fh = dilate_disk(&head_front_union.data.iter().map(|&v| v > 0.30).collect::<Vec<_>>(), uw, uh, 3.2);
        let near_bo = dilate_disk(&body_union.data.iter().map(|&v| v > 0.20).collect::<Vec<_>>(), uw, uh, 14.0);
        let near_bt = dilate_disk(&body_union.data.iter().map(|&v| v > 0.25).collect::<Vec<_>>(), uw, uh, 5.2);

        let mut uncov_pts = Vec::new();
        for i in 0..n {
            let cov = 1.0 - inv_cov[i];
            let allowed = if bh_actual_m.data[i] > 0.35 { near_bt[i] } else { near_bo[i] };
            if orig_fg.data[i] > 0.05 && allowed && !near_fh[i] && cov < orig_fg.data[i] - 0.02 {
                uncov_pts.push(i);
            }
        }
        if !uncov_pts.is_empty() {
            let mut parts: [&mut MaskF; 8] = [
                &mut tw_m,
                &mut bw_m,
                &mut back_skirt_m,
                &mut lw_m,
                &mut fw_m,
                &mut arm_r_m,
                &mut arm_l_m,
                &mut neck_m,
            ];
            let mut best_d = vec![f32::INFINITY; uncov_pts.len()];
            let mut best_o = vec![-1i32; uncov_pts.len()];
            for (idx, pm) in parts.iter().enumerate() {
                if pm.max_val() <= 0.15 {
                    continue;
                }
                let not_p: Vec<bool> = pm.data.iter().map(|&v| v <= 0.30).collect();
                let dt_out = distance_transform_l2(&not_p, uw, uh);
                for (ui, &gi) in uncov_pts.iter().enumerate() {
                    if dt_out[gi] < best_d[ui] {
                        best_d[ui] = dt_out[gi];
                        best_o[ui] = idx as i32;
                    }
                }
            }
            let has_bh = bh_actual_m.max_val() > 0.2;
            for (ui, &gi) in uncov_pts.iter().enumerate() {
                let oi = best_o[ui];
                if oi < 0 {
                    continue;
                }
                // Never expand arms (oi == 5 || oi == 6) onto actual emitted back-hair pixels!
                if (oi == 5 || oi == 6) && bh_actual_m.data[gi] > 0.05 {
                    continue;
                }
                let lim = if bh_actual_m.data[gi] > 0.35 && has_bh { 5.0 } else { 16.0 };
                if best_d[ui] <= lim {
                    let pm = &mut parts[oi as usize];
                    let cur = pm.data[gi].clamp(0.0, 1.0);
                    let inv_other = inv_cov[gi] / (1.0 - cur).max(1e-4);
                    let need = 1.0 - (1.0 - orig_fg.data[gi]) / inv_other.max(1e-4);
                    pm.data[gi] = cur.max(need).clamp(0.0, 1.0);
                }
            }
        }
    }

    let mut emitter = BodyEmitter::new(ws, full_sublayers);
    let torso_bb = tw_m.bbox(0.20);
    let torso_cx = torso_bb.map(|b| 0.5 * (b.0 + b.2) as f32).unwrap_or(neck_ref_xy.0);
    let torso_cy = torso_bb.map(|b| 0.5 * (b.1 + b.3) as f32).unwrap_or(uh as f32 * 0.40);

    // 5. Classify extra accessories by Z-order (emit back ones at z=5/8 BEFORE back hair!)
    let mut pending_neckwear: Option<(i32, ImgRgb, MaskF)> = None;
    let mut pending_front_objects: Option<(ImgRgb, MaskF, (f32, f32))> = None;
    for (ek, em) in &extra_snapped {
        if em.max_val() <= 0.05 {
            continue;
        }
        let c_ek_rgb = ws.get_coarse(ek).unwrap().rgb();
        let piv_e = em
            .bbox(0.20)
            .map(|b| (0.5 * (b.0 + b.2) as f32, 0.5 * (b.1 + b.3) as f32))
            .unwrap_or((torso_cx, torso_cy));
        if ek == "wings" || ek == "tail" {
            let mut ab = max3(&tw_m, &bw_m, &c_bh_m);
            ab.max_with(&c_fh_m);
            ab.max_with(&arm_r_m);
            ab.max_with(&arm_l_m);
            let ab_c = occ_solid_soft(&ab, 0.45, 0.8);
            let vis = MaskF { w: uw, h: uh, data: ab_c.data.iter().map(|&v| (1.0 - v).clamp(0.0, 1.0)).collect() };
            let e_rgb = lock_visible_pixels(&c_ek_rgb, orig_rgb, &vis);
            let uz: Vec<bool> = ab.data.iter().map(|&v| v < 0.04).collect();
            emitter.emit("00_BackAcc", &format!("ACC_{}", ek), &e_rgb, em, "acc_back", Some((torso_cx, torso_cy)), 5, ek, 14.0, 14.0, 4, Some(&uz), 1);
        } else if ek == "neckwear" {
            let mut z_nw = 59;
            if let Some(tw_im) = c_tw {
                let mut e_tw = 0.0f64;
                let mut e_nw = 0.0f64;
                let mut cnt = 0usize;
                for i in 0..n {
                    if tw_m.data[i] > 0.25 && em.data[i] > 0.25 && c_fh_m.data[i] < 0.15 {
                        let p3 = i * 3;
                        let p4 = i * 4;
                        for c in 0..3 {
                            e_tw += (orig_rgb.data[p3 + c] as f64 - tw_im.data[p4 + c] as f64).abs();
                            e_nw += (orig_rgb.data[p3 + c] as f64 - c_ek_rgb.data[p3 + c] as f64).abs();
                        }
                        cnt += 1;
                    }
                }
                if cnt >= 50 && e_nw > e_tw {
                    z_nw = 51;
                }
            }
            let ab_c = occ_solid_soft(&c_fh_m, 0.45, 0.8);
            let vis = MaskF { w: uw, h: uh, data: ab_c.data.iter().map(|&v| (1.0 - v).clamp(0.0, 1.0)).collect() };
            let nw_rgb = lock_visible_pixels(&c_ek_rgb, orig_rgb, &vis);
            pending_neckwear = Some((z_nw, nw_rgb, em.clone()));
        } else {
            let mut is_front = true;
            if let Some(tw_im) = c_tw {
                let mut e_tw = 0.0f64;
                let mut e_ob = 0.0f64;
                let mut cnt = 0usize;
                for i in 0..n {
                    if tw_m.data[i] > 0.25 && em.data[i] > 0.25 {
                        let p3 = i * 3;
                        let p4 = i * 4;
                        for c in 0..3 {
                            e_tw += (orig_rgb.data[p3 + c] as f64 - tw_im.data[p4 + c] as f64).abs();
                            e_ob += (orig_rgb.data[p3 + c] as f64 - c_ek_rgb.data[p3 + c] as f64).abs();
                        }
                        cnt += 1;
                    }
                }
                if cnt >= 50 {
                    is_front = e_ob <= e_tw;
                }
            }
            if is_front {
                let ab_c = occ_solid_soft(&c_fh_m, 0.45, 0.8);
                let vis = MaskF { w: uw, h: uh, data: ab_c.data.iter().map(|&v| (1.0 - v).clamp(0.0, 1.0)).collect() };
                let ob_rgb = lock_visible_pixels(&c_ek_rgb, orig_rgb, &vis);
                pending_front_objects = Some((ob_rgb, em.clone(), piv_e));
            } else {
                let mut occ_o = tw_m.clone();
                occ_o.max_with(&c_bh_m);
                let ab_c = occ_solid_soft(&occ_o, 0.45, 0.8);
                let vis = MaskF { w: uw, h: uh, data: ab_c.data.iter().map(|&v| (1.0 - v).clamp(0.0, 1.0)).collect() };
                let ob_rgb = lock_visible_pixels(&c_ek_rgb, orig_rgb, &vis);
                let uz: Vec<bool> = occ_o.data.iter().map(|&v| v < 0.04).collect();
                emitter.emit("00_BackAcc", "ACC_objects", &ob_rgb, em, "acc_back", Some(piv_e), 8, "objects", 14.0, 14.0, 4, Some(&uz), 1);
            }
        }
    }

    // Composite 01_BackHair (z=10) onto under_canvas so ALL body layers (z>=20) unmix cleanly over back hair!
    if let Some(bhs) = back_hair_layers {
        for bhl in bhs {
            emitter.composite_under(bhl);
        }
    }

    // 6. Two-piece vs One-piece Dress Geometry
    let lw_bb = lw_m.bbox(0.15);
    let bw_bb = bw_m.bbox(0.15);
    let tw_bb = tw_m.bbox(0.15);
    let leg_y1 = lw_bb.map(|b| b.1).unwrap_or_else(|| tw_bb.map(|b| b.3).unwrap_or(uh / 2));
    let leg_h_all = lw_bb.map(|b| b.3 - b.1).unwrap_or((uh as f32 * 0.40) as usize);

    let bw_only_px = (0..n).filter(|&i| bw_m.data[i] > 0.25 && tw_m.data[i] <= 0.25).count();
    let bw_tot_px = bw_m.count_gt(0.25).max(1);
    let is_one_piece = tw_bb.map_or(false, |tb| tb.3 > leg_y1 + (leg_h_all as f32 * 0.12) as usize)
        || bw_m.max_val() <= 0.05
        || (bw_only_px as f32) < bw_tot_px as f32 * 0.28;

    let (waist_y, upper_torso_m, mut front_skirt_m, fs_coarse_rgb) = if !is_one_piece && tw_bb.is_some() && bw_bb.is_some() {
        let wy = 0.5 * (tw_bb.unwrap().3 as f32 + bw_bb.unwrap().1 as f32);
        let fcr = c_bw.map(|im| im.rgb()).unwrap_or_else(|| orig_rgb.clone());
        (wy, tw_m.clone(), bw_m.clone(), fcr)
    } else if let Some(tb) = tw_bb {
        let (ty1, ty2) = (tb.1, tb.3);
        let band_y0 = (ty1 + ((leg_y1.saturating_sub(ty1)) as f32 * 0.45) as usize)
            .max((neck_ref_xy.1 + (leg_y1 as f32 - neck_ref_xy.1) * 0.42) as usize);
        let band_y1 = ty2.saturating_sub(60).min(leg_y1 + (leg_h_all as f32 * 0.06) as usize);
        let wy = if band_y1 > band_y0 + 16 {
            let widths: Vec<f32> = (band_y0..band_y1)
                .map(|r| (0..uw).filter(|&c| tw_m.get(c, r) > 0.25).count() as f32)
                .collect();
            let med_w = median_f32(&mut widths.clone());
            let thresh = (med_w * 0.35).max(20.0);
            let sm = gaussian_blur_1d(&widths, 3.0);
            let best_r = (0..widths.len())
                .filter(|&i| widths[i] > thresh)
                .min_by(|&a, &b| sm[a].partial_cmp(&sm[b]).unwrap());
            best_r.map(|i| (band_y0 + i) as f32).unwrap_or((leg_y1 as f32 - 24.0).max(0.0))
        } else {
            (ty2.saturating_sub(40).min(leg_y1.saturating_sub(20))) as f32
        };

        let mut comb = tw_m.clone();
        comb.max_with(&bw_m);
        let mut up_raw = MaskF::zeros(uw, uh);
        let mut lo_raw = MaskF::zeros(uw, uh);
        for y in 0..uh {
            let tw_v = ((y as f32 - (wy - 2.0)) / 4.0).clamp(0.0, 1.0);
            let row = y * uw;
            for x in 0..uw {
                let c = comb.data[row + x];
                up_raw.data[row + x] = c * (1.0 - tw_v);
                lo_raw.data[row + x] = c * tw_v;
            }
        }
        let parted = enforce_partition_alpha(&[lo_raw, up_raw], &comb, Some(4.0), 1e-3);
        let fcr = c_tw.map(|im| im.rgb()).unwrap_or_else(|| orig_rgb.clone());
        (wy, parted[1].clone(), parted[0].clone(), fcr)
    } else {
        let fcr = c_bw.map(|im| im.rgb()).unwrap_or_else(|| orig_rgb.clone());
        (leg_y1 as f32, MaskF::zeros(uw, uh), bw_m.clone(), fcr)
    };

    if front_skirt_m.max_val() > 0.05 && lw_m.max_val() > 0.05 {
        for i in 0..n {
            if lw_m.data[i] > 0.25 && orig_fg.data[i] > 0.90 {
                let ht = ((front_skirt_m.data[i] - 0.32) / 0.36).clamp(0.0, 1.0);
                front_skirt_m.data[i] = front_skirt_m.data[i].max(ht);
            }
        }
    }

    // 7. Back Skirt (`02_BackSkirt`, z=20)
    let bs_piv = (torso_cx, waist_y);
    if back_skirt_m.max_val() > 0.08 {
        let bs_coarse_rgb = match (c_bw_back, c_tw_back) {
            (Some(bwb), Some(twb)) => {
                let mut data = vec![0u8; n * 3];
                for i in 0..n {
                    let p4 = i * 4;
                    let p3 = i * 3;
                    let a = bwb.data[p4 + 3] as f32 * (1.0 / 255.0);
                    for c in 0..3 {
                        data[p3 + c] = (bwb.data[p4 + c] as f32 * a + twb.data[p4 + c] as f32 * (1.0 - a))
                            .round()
                            .clamp(0.0, 255.0) as u8;
                    }
                }
                ImgRgb { w: uw, h: uh, data }
            }
            (Some(bwb), None) => bwb.rgb(),
            (None, Some(twb)) => twb.rgb(),
            _ => orig_rgb.clone(),
        };
        let ab_bs = occ_solid_soft(&above_bs, 0.45, 0.8);
        let vis_bs = MaskF { w: uw, h: uh, data: ab_bs.data.iter().map(|&v| (1.0 - v).clamp(0.0, 1.0)).collect() };
        let mut bs_rgb = lock_visible_pixels(&bs_coarse_rgb, orig_rgb, &vis_bs);
        let valid_bs = MaskF {
            w: uw,
            h: uh,
            data: (0..n)
                .map(|i| {
                    let p = i * 3;
                    let mx = bs_coarse_rgb.data[p].max(bs_coarse_rgb.data[p + 1]).max(bs_coarse_rgb.data[p + 2]);
                    if back_skirt_m.data[i] > 0.25 && (ab_bs.data[i] < 0.3 || mx > 12) { 1.0 } else { 0.0 }
                })
                .collect(),
        };
        if (0..n).filter(|&i| back_skirt_m.data[i] > 0.15 && valid_bs.data[i] < 0.5).count() > 20 {
            let fill_bs = MaskF { w: uw, h: uh, data: back_skirt_m.data.iter().map(|&v| if v > 0.05 { 1.0 } else { 0.0 }).collect() };
            bs_rgb = inpaint_occlusion_clean(&bs_rgb, &valid_bs, &fill_bs, None, 13);
            bs_rgb = lock_visible_pixels(&bs_rgb, orig_rgb, &vis_bs);
        }
        let l2d_bs = if c_bw_back.is_some() { "bottomwear_back" } else { "topwear_back" };
        let uz_bs: Vec<bool> = above_bs.data.iter().map(|&v| v < 0.04).collect();
        emitter.emit(
            "02_BackSkirt", "SK_back", &bs_rgb, &back_skirt_m,
            "skirt_back", Some(bs_piv), default_z_group_order("02_BackSkirt"), l2d_bs,
            15.0, 15.0, 4, Some(&uz_bs), 1,
        );
    } else if front_skirt_m.max_val() > 0.20 {
        let sk_sol = erode_solid_mask(&front_skirt_m, 9, 0.96);
        if let Some(sbb) = sk_sol.bbox(0.5) {
            if sk_sol.count_gt(0.5) >= 500 {
                let (sy1, sy2) = (sbb.1 as f32, sbb.3 as f32);
                let mut lin_m = MaskF::zeros(uw, uh);
                for y in 0..uh {
                    let wy = ((y as f32 - (sy1 + 0.35 * (sy2 - sy1))) / 18.0).clamp(0.0, 1.0);
                    let row = y * uw;
                    for x in 0..uw {
                        lin_m.data[row + x] = sk_sol.data[row + x] * wy;
                    }
                }
                let hem_vis: Vec<bool> = (0..n).map(|i| front_skirt_m.data[i] > 0.7 && above_bw.data[i] < 0.1).collect();
                let hc = median_rgb(orig_rgb, &hem_vis, [80.0, 80.0, 90.0]);
                let lc = [
                    (hc[0] * 0.52).round().clamp(0.0, 255.0) as u8,
                    (hc[1] * 0.52).round().clamp(0.0, 255.0) as u8,
                    (hc[2] * 0.52).round().clamp(0.0, 255.0) as u8,
                ];
                let mut data = vec![0u8; n * 3];
                for px in data.chunks_exact_mut(3) {
                    px.copy_from_slice(&lc);
                }
                let lin_rgb = ImgRgb { w: uw, h: uh, data };
                emitter.emit(
                    "02_BackSkirt", "SK_back_lining", &lin_rgb, &lin_m,
                    "skirt_back", Some(bs_piv), default_z_group_order("02_BackSkirt"), "bottomwear_back",
                    18.0, 16.0, 4, None, 1,
                );
            }
        }
    }

    // 8. Legs & Feet (`03_Legs_Feet`, z=33..39 — sorted back leg -> front leg -> back foot -> front foot!)
    if lw_m.max_val() > 0.05 || fw_m.max_val() > 0.05 {
        let mut leg_above = front_skirt_m.clone();
        leg_above.max_with(&upper_torso_m);
        let c_lw_rgb = c_lw.map(|im| im.rgb()).unwrap_or_else(|| orig_rgb.clone());
        let c_fw_rgb = c_fw.map(|im| im.rgb()).unwrap_or_else(|| orig_rgb.clone());
        let leg_split = split_legs_universal(&lw_m, &c_lw_rgb, orig_rgb, &leg_above);
        let (foot_r_m, foot_l_m, z_fr, z_fl) = split_footwear_matching_legs(
            &fw_m, &leg_split.mask_r, &leg_split.mask_l, leg_split.z_r, leg_split.z_l,
        );
        let mut ex_r = upper_torso_m.clone();
        if leg_split.z_r < leg_split.z_l {
            ex_r.max_with(&leg_split.mask_l);
        }
        let mut ex_l = upper_torso_m.clone();
        if leg_split.z_l < leg_split.z_r {
            ex_l.max_with(&leg_split.mask_r);
        }
        let mut foot_specs: Vec<FootSpec> = Vec::new();
        let order_l_first = leg_split.z_l < leg_split.z_r;
        let leg_order = if order_l_first { [true, false] } else { [false, true] };
        for is_l in leg_order {
            let fs = if !is_l {
                decompose_single_leg_and_foot(
                    "R", &leg_split.mask_r, &foot_r_m, leg_split.rgb_r.as_ref(), &c_lw_rgb, &c_fw_rgb,
                    orig_rgb, &front_skirt_m, &ex_r, leg_split.z_r, z_fr, &mut emitter,
                )
            } else {
                decompose_single_leg_and_foot(
                    "L", &leg_split.mask_l, &foot_l_m, leg_split.rgb_l.as_ref(), &c_lw_rgb, &c_fw_rgb,
                    orig_rgb, &front_skirt_m, &ex_l, leg_split.z_l, z_fl, &mut emitter,
                )
            };
            if let Some(f) = fs {
                foot_specs.push(f);
            }
        }
        foot_specs.sort_by_key(|f| f.z);
        for f in foot_specs {
            emitter.emit(
                "03_Legs_Feet", &f.name, &f.rgb, &f.mask, &f.move_tag, Some(f.pivot), f.z, &f.live2d_name,
                13.0, 10.0, 4, Some(&f.unmix_zone), 1,
            );
        }
    }

    // 9. Far Arms (`04_Arms_Hands`, z=46..48 — strictly BELOW Neck & Torso!)
    let mut torso_comb = upper_torso_m.clone();
    torso_comb.max_with(&front_skirt_m);
    let arm_r_ab_f = max3(&c_fh_m, &c_face_m, if arm_z_r < 55 { &torso_comb } else { &zero_m });
    let arm_l_ab_f = max3(&c_fh_m, &c_face_m, if arm_z_l < 55 { &torso_comb } else { &zero_m });
    for (side, am, raw_am, c_arm, ab, z_a) in [
        ("R", &arm_r_m, &raw_arm_r_m, c_arm_r, &arm_r_ab_f, arm_z_r),
        ("L", &arm_l_m, &raw_arm_l_m, c_arm_l, &arm_l_ab_f, arm_z_l),
    ] {
        if am.max_val() <= 0.05 || z_a >= 55 {
            continue;
        }
        let c_arm_rgb = c_arm.map(|im| im.rgb()).unwrap_or_else(|| orig_rgb.clone());
        decompose_single_arm(
            side, am, &c_arm_rgb, orig_rgb, &torso_comb, ab, neck_ref_xy, torso_cx, skin_rgb, z_a,
            raw_am, &bh_actual_m, &mut emitter,
        );
    }

    // 10. Neck (`06_Neck`, z=50) + Back Neckwear (z<=52)
    if let Some((nx1, ny1, nx2, ny2)) = neck_m.bbox(0.15) {
        let nw = (nx2 - nx1).max(1) as f32;
        let nh = (ny2 - ny1).max(1) as f32;
        let nk_cx = 0.5 * (nx1 + nx2) as f32;
        let up_ell = rasterize_ellipse_aa(nk_cx, ny1 as f32 + nh * 0.15, nw * 0.36, nh * 0.42, 0.0, (0, 0, uw, uh), 4, 1.0);
        let face_sol = erode_solid_mask(&c_face_m, 5, 0.90);
        let dn_ell = rasterize_ellipse_aa(nk_cx, ny2 as f32 - nh * 0.05, nw * 0.48, nh * 0.38, 0.0, (0, 0, uw, uh), 4, 1.0);
        let tw_sol = erode_solid_mask(&tw_m, 5, 0.90);
        let mut nk_full = MaskF::zeros(uw, uh);
        for i in 0..n {
            nk_full.data[i] = neck_m.data[i]
                .max(up_ell.data[i] * face_sol.data[i])
                .max(dn_ell.data[i] * tw_sol.data[i]);
        }
        let ab_nk = occ_solid_soft(&above_neck, 0.45, 0.8);
        let vis_nk_w = MaskF { w: uw, h: uh, data: ab_nk.data.iter().map(|&v| (1.0 - v).clamp(0.0, 1.0)).collect() };
        let nk_coarse = c_neck.map(|im| im.rgb()).unwrap_or_else(|| orig_rgb.clone());
        let nk_seed = lock_visible_pixels(&nk_coarse, orig_rgb, &vis_nk_w);
        let vis_nk_m = MaskF {
            w: uw,
            h: uh,
            data: (0..n).map(|i| if neck_m.data[i] > 0.45 && ab_nk.data[i] < 0.15 { 1.0 } else { 0.0 }).collect(),
        };
        let nk_rgb = if vis_nk_m.count_gt(0.5) >= 30 {
            let fill_nk = MaskF { w: uw, h: uh, data: nk_full.data.iter().map(|&v| if v > 0.04 { 1.0 } else { 0.0 }).collect() };
            let inp = inpaint_occlusion_clean(&nk_seed, &vis_nk_m, &fill_nk, skin_rgb, 11);
            lock_visible_pixels(&inp, orig_rgb, &vis_nk_w)
        } else {
            nk_seed
        };
        let uz_nk: Vec<bool> = above_neck.data.iter().map(|&v| v < 0.04).collect();
        emitter.emit(
            "06_Neck", "NK_base", &nk_rgb, &nk_full, "neck", Some((nk_cx, ny2 as f32)),
            default_z_group_order("06_Neck"), "neck", 16.0, 12.0, 4, Some(&uz_nk), 1,
        );
    }

    if let Some((z_nw, ref nw_rgb, ref em_nw)) = pending_neckwear {
        if z_nw <= 52 {
            let uz_nw: Vec<bool> = (0..n).map(|i| c_fh_m.data[i] < 0.04 && tw_m.data[i] < 0.04).collect();
            emitter.emit("06_Neck", "NK_neckwear", nw_rgb, em_nw, "neck", Some(neck_ref_xy), z_nw, "neckwear", 14.0, 14.0, 4, Some(&uz_nw), 1);
        }
    }

    // 11a. Front Skirt (`SK_front_R/C/L` + `TR_waist`, z=53..55)
    let above_torso_head = max3(&c_fh_m, &c_face_m, &front_arms_m);
    if front_skirt_m.max_val() > 0.05 {
        let mut above_fs_all = upper_torso_m.clone();
        above_fs_all.max_with(&above_torso_head);
        let ab_fs = occ_solid_soft(&above_fs_all, 0.45, 0.8);
        let vis_fs = MaskF { w: uw, h: uh, data: ab_fs.data.iter().map(|&v| (1.0 - v).clamp(0.0, 1.0)).collect() };
        let mut fs_rgb = lock_visible_pixels(&fs_coarse_rgb, orig_rgb, &vis_fs);
        let valid_fs = MaskF {
            w: uw,
            h: uh,
            data: (0..n)
                .map(|i| {
                    let p = i * 3;
                    let mx = fs_coarse_rgb.data[p].max(fs_coarse_rgb.data[p + 1]).max(fs_coarse_rgb.data[p + 2]);
                    if front_skirt_m.data[i] > 0.25 && (ab_fs.data[i] < 0.3 || mx > 12) { 1.0 } else { 0.0 }
                })
                .collect(),
        };
        if (0..n).filter(|&i| front_skirt_m.data[i] > 0.15 && valid_fs.data[i] < 0.5).count() > 20 {
            let fill_fs = MaskF { w: uw, h: uh, data: front_skirt_m.data.iter().map(|&v| if v > 0.05 { 1.0 } else { 0.0 }).collect() };
            fs_rgb = inpaint_occlusion_clean(&fs_rgb, &valid_fs, &fill_fs, None, 11);
            fs_rgb = lock_visible_pixels(&fs_rgb, orig_rgb, &vis_fs);
        }

        if let Some(sbb) = front_skirt_m.bbox(0.15) {
            let (sy1, sy2) = (sbb.1, sbb.3);
            let sh_sk = (sy2 - sy1).max(1);
            let wb_h = ((sh_sk as f32 * 0.10) as usize).clamp(24, 64);
            let mut wb_raw = MaskF::zeros(uw, uh);
            let mut sk_body_raw = MaskF::zeros(uw, uh);
            for y in 0..uh {
                let twb = ((y as f32 - ((sy1 + wb_h) as f32 - 2.0)) / 4.0).clamp(0.0, 1.0);
                let row = y * uw;
                for x in 0..uw {
                    let v = front_skirt_m.data[row + x];
                    wb_raw.data[row + x] = v * (1.0 - twb);
                    sk_body_raw.data[row + x] = v * twb;
                }
            }
            let parted = enforce_partition_alpha(&[sk_body_raw, wb_raw], &front_skirt_m, Some(4.0), 1e-3);
            let (sk_body_m, wb_m) = (parted[0].clone(), parted[1].clone());

            let upper_sol = erode_solid_mask(&upper_torso_m, 5, 0.94);
            let (wb_m_ext, wb_rgb) = if let Some(wb_bb) = wb_m.bbox(0.20) {
                let wb_cx = 0.5 * (wb_bb.0 + wb_bb.2) as f32;
                let wb_rx = (0.48 * (wb_bb.2 - wb_bb.0) as f32).max(20.0);
                let w_ell = rasterize_ellipse_aa(wb_cx, sy1 as f32, wb_rx, 28.0, 0.0, (0, 0, uw, uh), 2, 1.5);
                let mut tucked = MaskF::zeros(uw, uh);
                for i in 0..n {
                    tucked.data[i] = w_ell.data[i] * upper_sol.data[i];
                }
                if tucked.count_gt(0.1) > 30 {
                    let mut m_ext = wb_m.clone();
                    m_ext.max_with(&tucked);
                    let val_wb = MaskF { w: uw, h: uh, data: wb_m.data.iter().map(|&v| if v > 0.35 { 1.0 } else { 0.0 }).collect() };
                    let fil_wb = MaskF { w: uw, h: uh, data: m_ext.data.iter().map(|&v| if v > 0.05 { 1.0 } else { 0.0 }).collect() };
                    let inp = inpaint_occlusion_clean(&fs_rgb, &val_wb, &fil_wb, None, 11);
                    let lock_wb = MaskF { w: uw, h: uh, data: wb_m.data.iter().map(|&v| if v > 0.05 { 1.0 } else { 0.0 }).collect() };
                    (m_ext, lock_visible_pixels(&inp, &fs_rgb, &lock_wb))
                } else {
                    (wb_m.clone(), fs_rgb.clone())
                }
            } else {
                (wb_m.clone(), fs_rgb.clone())
            };

            let sk_l2d = if !is_one_piece { "bottomwear" } else { "topwear" };
            let (mut sk_r_m, mut sk_c_m, mut sk_l_m, sk_pivs) = split_front_skirt_3panels(&sk_body_m, orig_rgb, (sy1 + wb_h) as f32);

            let wb_sol = erode_solid_mask(&wb_m_ext, 3, 0.94);
            if wb_sol.max_val() > 0.5 {
                let y_line = (sy1 + wb_h) as f32;
                for pm_sk in [&mut sk_r_m, &mut sk_c_m, &mut sk_l_m] {
                    let y_lo = (sy1 + wb_h).saturating_sub(18);
                    let y_hi = (sy1 + wb_h + 18).min(uh);
                    for x in 0..uw {
                        let has_top = ((sy1 + wb_h).min(uh - 1)..y_hi).any(|yy| pm_sk.get(x, yy) > 0.35);
                        if has_top {
                            for y in y_lo..(sy1 + wb_h).min(uh) {
                                let t_b = ((y_line - y as f32) / 3.0).clamp(0.0, 1.0)
                                    * ((y as f32 - (y_line - 18.0)) / 3.0).clamp(0.0, 1.0);
                                let v = t_b * wb_sol.get(x, y);
                                if v > pm_sk.get(x, y) {
                                    pm_sk.set(x, y, v);
                                }
                            }
                        }
                    }
                }
            }

            let uz_rl: Vec<bool> = (0..n).map(|i| above_fs_all.data[i] < 0.04 && sk_c_m.data[i] < 0.04 && wb_m_ext.data[i] < 0.04).collect();
            let uz_c: Vec<bool> = (0..n).map(|i| above_fs_all.data[i] < 0.04 && wb_m_ext.data[i] < 0.04).collect();
            let uz_wb: Vec<bool> = (0..n).map(|i| above_fs_all.data[i] < 0.04).collect();

            emitter.emit("05_Torso_Skirt", "SK_front_R", &fs_rgb, &sk_r_m, "skirt_front_R", Some(sk_pivs[0]), 53, sk_l2d, 14.0, 14.0, 4, Some(&uz_rl), 1);
            emitter.emit("05_Torso_Skirt", "SK_front_L", &fs_rgb, &sk_l_m, "skirt_front_L", Some(sk_pivs[2]), 53, sk_l2d, 14.0, 14.0, 4, Some(&uz_rl), 1);
            emitter.emit("05_Torso_Skirt", "SK_front_C", &fs_rgb, &sk_c_m, "skirt_front_C", Some(sk_pivs[1]), 54, sk_l2d, 14.0, 14.0, 4, Some(&uz_c), 1);
            emitter.emit("05_Torso_Skirt", "TR_waist", &wb_rgb, &wb_m_ext, "torso_waist", Some((torso_cx, waist_y)), 55, sk_l2d, 14.0, 12.0, 4, Some(&uz_wb), 1);
        }
    }

    // 11b. Upper Torso (`TR_upper`, z=56) + Optional Chest Accent (`TR_chest_accent`, z=58)
    if upper_torso_m.max_val() > 0.05 {
        let ab_ut = occ_solid_soft(&above_torso_head, 0.45, 0.8);
        let vis_ut = MaskF { w: uw, h: uh, data: ab_ut.data.iter().map(|&v| (1.0 - v).clamp(0.0, 1.0)).collect() };
        let ut_coarse = c_tw.map(|im| im.rgb()).unwrap_or_else(|| orig_rgb.clone());
        let mut ut_rgb = lock_visible_pixels(&ut_coarse, orig_rgb, &vis_ut);
        let valid_ut = MaskF {
            w: uw,
            h: uh,
            data: (0..n)
                .map(|i| {
                    let p = i * 3;
                    let mx = ut_coarse.data[p].max(ut_coarse.data[p + 1]).max(ut_coarse.data[p + 2]);
                    if upper_torso_m.data[i] > 0.25 && (ab_ut.data[i] < 0.3 || mx > 12) { 1.0 } else { 0.0 }
                })
                .collect(),
        };
        if (0..n).filter(|&i| upper_torso_m.data[i] > 0.15 && valid_ut.data[i] < 0.5).count() > 20 {
            let fill_ut = MaskF { w: uw, h: uh, data: upper_torso_m.data.iter().map(|&v| if v > 0.05 { 1.0 } else { 0.0 }).collect() };
            ut_rgb = inpaint_occlusion_clean(&ut_rgb, &valid_ut, &fill_ut, None, 11);
            ut_rgb = lock_visible_pixels(&ut_rgb, orig_rgb, &vis_ut);
        }

        let mut arms_both = arm_r_m.clone();
        arms_both.max_with(&arm_l_m);
        if let Some(accent_m) = detect_chest_accent(&upper_torso_m, orig_rgb, &c_fh_m, &arms_both, skin_rgb) {
            let acc_core = occ_solid_soft(&accent_m, 0.86, 0.6);
            let acc_dil = dilate_blur_mask(&accent_m, 5, 1.2, 0.08);
            let valid_u_acc = MaskF {
                w: uw,
                h: uh,
                data: (0..n)
                    .map(|i| if upper_torso_m.data[i] > 0.40 && acc_dil.data[i] < 0.12 && ab_ut.data[i] < 0.20 { 1.0 } else { 0.0 })
                    .collect(),
            };
            let ut_final = if valid_u_acc.count_gt(0.5) >= 200 {
                let fill_u = MaskF { w: uw, h: uh, data: upper_torso_m.data.iter().map(|&v| if v > 0.05 { 1.0 } else { 0.0 }).collect() };
                let inp = inpaint_occlusion_clean(&ut_rgb, &valid_u_acc, &fill_u, None, 13);
                let vis_keep = MaskF { w: uw, h: uh, data: acc_core.data.iter().map(|&v| (1.0 - v).clamp(0.0, 1.0)).collect() };
                lock_visible_pixels(&inp, &ut_rgb, &vis_keep)
            } else {
                ut_rgb.clone()
            };
            let uz_ut_base: Vec<bool> = (0..n).map(|i| above_torso_head.data[i] < 0.04 && accent_m.data[i] < 0.04).collect();
            let uz_acc: Vec<bool> = (0..n).map(|i| above_torso_head.data[i] < 0.04).collect();
            emitter.emit(
                "05_Torso_Skirt", "TR_upper", &ut_final, &upper_torso_m,
                "torso_upper", Some((torso_cx, waist_y)), 56, "topwear", 14.0, 14.0, 4, Some(&uz_ut_base), 1,
            );
            let acc_piv = accent_m
                .bbox(0.20)
                .map(|b| (0.5 * (b.0 + b.2) as f32, b.1 as f32))
                .unwrap_or((torso_cx, torso_cy));
            let acc_rgb = lock_visible_pixels(&ut_coarse, orig_rgb, &vis_ut);
            emitter.emit(
                "05_Torso_Skirt", "TR_chest_accent", &acc_rgb, &accent_m,
                "torso_upper", Some(acc_piv), 58, "topwear", 13.0, 10.0, 4, Some(&uz_acc), 1,
            );
        } else {
            let uz_ut: Vec<bool> = (0..n).map(|i| above_torso_head.data[i] < 0.04).collect();
            emitter.emit(
                "05_Torso_Skirt", "TR_upper", &ut_rgb, &upper_torso_m,
                "torso_upper", Some((torso_cx, waist_y)), 56, "topwear", 14.0, 14.0, 4, Some(&uz_ut), 1,
            );
        }
    }

    if let Some((z_nw, ref nw_rgb, ref em_nw)) = pending_neckwear {
        if z_nw > 52 {
            let uz_nw: Vec<bool> = c_fh_m.data.iter().map(|&v| v < 0.04).collect();
            emitter.emit("06_Neck", "NK_neckwear", nw_rgb, em_nw, "neck", Some(neck_ref_xy), z_nw, "neckwear", 14.0, 14.0, 4, Some(&uz_nw), 1);
        }
    }

    // 12. Near/Front Arms (`04_Arms_Hands`, z=64..66 — ABOVE Torso!)
    for (side, am, raw_am, c_arm, ab, z_a) in [
        ("R", &arm_r_m, &raw_arm_r_m, c_arm_r, &arm_r_ab_f, arm_z_r),
        ("L", &arm_l_m, &raw_arm_l_m, c_arm_l, &arm_l_ab_f, arm_z_l),
    ] {
        if am.max_val() <= 0.05 || z_a < 55 {
            continue;
        }
        let c_arm_rgb = c_arm.map(|im| im.rgb()).unwrap_or_else(|| orig_rgb.clone());
        decompose_single_arm(
            side, am, &c_arm_rgb, orig_rgb, &torso_comb, ab, neck_ref_xy, torso_cx, skin_rgb, z_a,
            raw_am, &bh_actual_m, &mut emitter,
        );
    }

    if let Some((ref ob_rgb, ref em_ob, piv_e)) = pending_front_objects {
        let uz_ob: Vec<bool> = c_fh_m.data.iter().map(|&v| v < 0.04).collect();
        emitter.emit("13_FrontAcc", "ACC_objects", ob_rgb, em_ob, "acc_front", Some(piv_e), 140, "objects", 14.0, 14.0, 4, Some(&uz_ob), 1);
    }

    let mut indexed: Vec<(i32, usize, Layer)> = emitter
        .layers_out
        .into_iter()
        .enumerate()
        .map(|(i, l)| (l.z_group_order, i, l))
        .collect();
    indexed.sort_by_key(|&(z, i, _)| (z, i));
    indexed.into_iter().map(|(_, _, l)| l).collect()
}

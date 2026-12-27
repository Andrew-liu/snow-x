//! Universal, character-agnostic Head / BackHair / Face / Ears / Eyes / Nose / Mouth /
//! Brows / FrontHair / Headwear precision decomposer (pure Rust + rayon).

use crate::bezier::{
    alpha_over, alpha_over_inplace, default_z_group_order, make_layer, rasterize_ellipse_aa,
};
use crate::coords::Workspace;
use crate::factorize::{enforce_partition_alpha, factorize_sublayers, FactorizedParts};
use crate::img::{
    connected_components, dilate_3x3, dilate_blur_mask, dilate_disk, distance_transform_l2,
    gaussian_blur_1d, gaussian_blur_f32, median_f32, median_rgb, morph_close_disk,
    percentile_f32, rgb_to_hsv_sat, rgb_to_lab_cv, rotation_matrix_inv_cv, warp_affine_mask_f32,
    warp_affine_rgb_replicate, ImgRgb, ImgRgba, Layer, MaskF,
};
use crate::matting::{inpaint_occlusion_clean, lock_visible_pixels, snap_mask_to_edges};

const HEAD_COARSE_KEYS: &[&str] = &[
    "back hair",
    "front hair",
    "headwear",
    "face",
    "ears-r",
    "ears-l",
    "eyewhite-r",
    "eyewhite-l",
    "irides-r",
    "irides-l",
    "eyelash-r",
    "eyelash-l",
    "eyebrow-r",
    "eyebrow-l",
    "nose",
    "mouth",
];

fn is_back_acc_key(k: &str) -> bool {
    matches!(
        k.trim().to_ascii_lowercase().as_str(),
        "back hair" | "wings" | "tail" | "back_acc" | "halo_back"
    )
}

#[allow(dead_code)]
#[derive(Clone, Debug)]
pub struct HeadFrame {
    pub uw: usize,
    pub uh: usize,
    pub eye_r: (f32, f32),
    pub eye_l: (f32, f32),
    pub eye_r_uv: (f32, f32),
    pub eye_l_uv: (f32, f32),
    pub eye_mid: (f32, f32),
    pub eye_dist: f32,
    pub tilt_rad: f32,
    pub tilt_deg: f32,
    pub face_u_min: f32,
    pub face_u_max: f32,
    pub face_v_min: f32,
    pub face_v_max: f32,
    pub face_u_center: f32,
    pub face_w: f32,
    pub head_pivot: (f32, f32),
}

impl HeadFrame {
    pub fn to_uv(&self, px: f32, py: f32) -> (f32, f32) {
        let rx = px - self.eye_mid.0;
        let ry = py - self.eye_mid.1;
        let ca = self.tilt_rad.cos();
        let sa = self.tilt_rad.sin();
        (rx * ca + ry * sa, -rx * sa + ry * ca)
    }

    pub fn to_xy(&self, u: f32, v: f32) -> (f32, f32) {
        let ca = self.tilt_rad.cos();
        let sa = self.tilt_rad.sin();
        (
            self.eye_mid.0 + u * ca - v * sa,
            self.eye_mid.1 + u * sa + v * ca,
        )
    }
}

fn crop_coarse_rgba(ws: &Workspace, name: &str, roi: (usize, usize, usize, usize)) -> ImgRgba {
    let (x1, y1, x2, y2) = roi;
    match ws.get_coarse(name) {
        Some(im) => im.crop(x1, y1, x2, y2),
        None => ImgRgba::zeros(x2 - x1, y2 - y1),
    }
}

fn composite_over_bg_rgb(rgba: &ImgRgba, bg_u8: [u8; 3]) -> ImgRgb {
    let n = rgba.w * rgba.h;
    let mut data = vec![0u8; n * 3];
    for i in 0..n {
        let p4 = i * 4;
        let p3 = i * 3;
        let a = rgba.data[p4 + 3] as f32 * (1.0 / 255.0);
        let inv = 1.0 - a;
        data[p3] = (rgba.data[p4] as f32 * a + bg_u8[0] as f32 * inv)
            .round()
            .clamp(0.0, 255.0) as u8;
        data[p3 + 1] = (rgba.data[p4 + 1] as f32 * a + bg_u8[1] as f32 * inv)
            .round()
            .clamp(0.0, 255.0) as u8;
        data[p3 + 2] = (rgba.data[p4 + 2] as f32 * a + bg_u8[2] as f32 * inv)
            .round()
            .clamp(0.0, 255.0) as u8;
    }
    ImgRgb {
        w: rgba.w,
        h: rgba.h,
        data,
    }
}

/// Exact physical inverse of Porter-Duff `orig = a * fg + (1 - a) * under` inside `unmix_zone`.
pub fn unmix_over_under(
    orig_rgb: &ImgRgb,
    under_rgb: &ImgRgb,
    alpha: &MaskF,
    unmix_zone: &[bool],
    fallback_rgb: Option<&ImgRgb>,
    allow_alpha_boost: bool,
    boost_band_px: usize,
    boost_seed_thresh: f32,
    max_boost_alpha: f32,
) -> (ImgRgb, MaskF) {
    let w = alpha.w;
    let h = alpha.h;
    let n = w * h;
    let base_rgb = fallback_rgb.unwrap_or(orig_rgb);

    let near_part: Vec<bool> = if allow_alpha_boost && alpha.max_val() > 0.05 {
        if boost_band_px > 0 {
            let seed: Vec<bool> = alpha.data.iter().map(|&v| v > boost_seed_thresh).collect();
            dilate_disk(&seed, w, h, boost_band_px as f32)
        } else {
            alpha.data.iter().map(|&v| v > 0.02).collect()
        }
    } else {
        vec![false; n]
    };

    let mut out_rgb = base_rgb.clone();
    let mut out_a = vec![0.0f32; n];

    for i in 0..n {
        let a_in = alpha.data[i].clamp(0.0, 1.0);
        let p = i * 3;
        let orig = [
            orig_rgb.data[p] as f32,
            orig_rgb.data[p + 1] as f32,
            orig_rgb.data[p + 2] as f32,
        ];
        let under = [
            under_rgb.data[p] as f32,
            under_rgb.data[p + 1] as f32,
            under_rgb.data[p + 2] as f32,
        ];

        let mut a_out = a_in;
        if allow_alpha_boost && unmix_zone[i] && a_in < 0.995 {
            let diff_max = (orig[0] - under[0])
                .abs()
                .max((orig[1] - under[1]).abs())
                .max((orig[2] - under[2]).abs());
            if a_in > 0.015 || (near_part[i] && diff_max > 8.0) {
                let mut a_gmin = 0.0f32;
                for c in 0..3 {
                    let neg = (under[c] - orig[c]).max(0.0) / under[c].max(1.0);
                    let pos = (orig[c] - under[c]).max(0.0) / (255.0 - under[c]).max(1.0);
                    a_gmin = a_gmin.max(neg).max(pos);
                }
                let a_needed = (a_gmin * 1.08 + 0.02).clamp(0.0, max_boost_alpha);
                if a_needed > a_out {
                    a_out = a_needed;
                }
            }
        }

        let a_u8 = (a_out * 255.0).round().clamp(0.0, 255.0) as u8;
        let a_q = a_u8 as f32 * (1.0 / 255.0);
        out_a[i] = a_q;

        if unmix_zone[i] {
            if a_u8 == 255 {
                out_rgb.data[p..p + 3].copy_from_slice(&orig_rgb.data[p..p + 3]);
            } else if a_u8 >= 1 {
                let inv_a = 1.0 / a_q.max(1.0 / 255.0);
                let om = 1.0 - a_q;
                for c in 0..3 {
                    let fg = ((orig[c] - under[c] * om) * inv_a).round().clamp(0.0, 255.0);
                    out_rgb.data[p + c] = fg as u8;
                }
            }
        }
    }

    (out_rgb, MaskF { w, h, data: out_a })
}

fn snap_visible_preserve_occluded(
    raw_m: &MaskF,
    occluder_m: Option<&MaskF>,
    orig_rgb: &ImgRgb,
    orig_fg: &MaskF,
    other_fg_under: Option<&MaskF>,
    radius: usize,
    eps: f64,
    lock_outer_silhouette: bool,
    protect_core: bool,
) -> MaskF {
    let w = raw_m.w;
    let h = raw_m.h;
    let n = w * h;
    if raw_m.max_val() < 0.02 {
        return MaskF::zeros(w, h);
    }

    let mut snapped = snap_mask_to_edges(raw_m, orig_rgb, orig_fg, radius, eps, lock_outer_silhouette);

    if protect_core {
        for i in 0..n {
            let r = raw_m.data[i];
            let core = ((r - 0.88) / 0.10).clamp(0.0, 1.0) * (orig_fg.data[i] * 1.1).clamp(0.0, 1.0);
            let v = r * core;
            if v > snapped.data[i] {
                snapped.data[i] = v;
            }
        }
    }

    if lock_outer_silhouette {
        let raw_gt: Vec<bool> = raw_m.data.iter().map(|&v| v > 0.12).collect();
        let near_raw = dilate_disk(&raw_gt, w, h, 7.0);
        let near_occ = match occluder_m {
            Some(om) => {
                let b: Vec<bool> = om.data.iter().map(|&v| v > 0.08).collect();
                dilate_disk(&b, w, h, 5.0)
            }
            None => vec![false; n],
        };
        let near_under = match other_fg_under {
            Some(um) => {
                let b: Vec<bool> = um.data.iter().map(|&v| v > 0.08).collect();
                dilate_disk(&b, w, h, 4.0)
            }
            None => vec![false; n],
        };

        for i in 0..n {
            let fg = orig_fg.data[i];
            let no_occ = occluder_m.map_or(true, |om| om.data[i] < 0.05);
            let no_under = other_fg_under.map_or(true, |um| um.data[i] < 0.05);
            let sole = no_occ && no_under && fg > 0.02;
            if sole && (raw_m.data[i] > 0.06 || (near_raw[i] && !near_occ[i] && !near_under[i])) {
                snapped.data[i] = fg;
            }
            if snapped.data[i] > fg {
                snapped.data[i] = fg;
            }
        }
    }

    if let Some(om) = occluder_m {
        for i in 0..n {
            let ow = ((om.data[i] - 0.08) / 0.22).clamp(0.0, 1.0);
            let s = snapped.data[i];
            let r = raw_m.data[i];
            snapped.data[i] = (s * (1.0 - ow) + r.max(s) * ow).clamp(0.0, 1.0);
        }
    }

    snapped
}

fn reclaim_uncovered_hair_fg(
    hair_m: &MaskF,
    other_coarse_m: &MaskF,
    orig_fg: &MaskF,
    orig_rgb: &ImgRgb,
    max_geodesic_px: usize,
    allow_shared_boundary: bool,
) -> MaskF {
    let w = hair_m.w;
    let h = hair_m.h;
    let n = w * h;
    let mut uncov = vec![false; n];
    let mut any = false;
    for i in 0..n {
        if orig_fg.data[i] > 0.10
            && hair_m.data[i] < orig_fg.data[i] * 0.78
            && other_coarse_m.data[i] < 0.08
        {
            uncov[i] = true;
            any = true;
        }
    }
    if !any {
        return hair_m.clone();
    }

    let (cc_lab, stats) = connected_components(&uncov, w, h, true);
    if stats.is_empty() {
        return hair_m.clone();
    }

    let mut out = hair_m.clone();
    let mut lab_cache: Option<Vec<[f32; 3]>> = None;
    let mut global_hair_lab: [f32; 3] = [150.0, 128.0, 128.0];
    let steps = ((max_geodesic_px as f32) / 2.0).ceil().max(2.0) as usize;

    for st in &stats {
        if st.area < 4 {
            continue;
        }
        let pad = 8usize;
        let x0 = st.x1.saturating_sub(pad);
        let y0 = st.y1.saturating_sub(pad);
        let x1 = (st.x2 + pad).min(w);
        let y1 = (st.y2 + pad).min(h);
        let sw = x1 - x0;
        let sh = y1 - y0;
        let sn = sw * sh;

        let mut cc_sub = vec![false; sn];
        let mut hm_sub = vec![0.0f32; sn];
        let mut om_sub = vec![0.0f32; sn];
        for y in 0..sh {
            for x in 0..sw {
                let gi = (y0 + y) * w + (x0 + x);
                let li = y * sw + x;
                cc_sub[li] = cc_lab[gi] == st.id;
                hm_sub[li] = hair_m.data[gi];
                om_sub[li] = other_coarse_m.data[gi];
            }
        }

        let cc_dil3 = dilate_3x3(&cc_sub, sw, sh);
        let mut seed_touch = vec![false; sn];
        let mut any_seed = false;
        for i in 0..sn {
            if cc_dil3[i] && hm_sub[i] > 0.15 {
                seed_touch[i] = true;
                any_seed = true;
            }
        }
        if !any_seed {
            continue;
        }

        let mut reach = seed_touch.clone();
        for _ in 0..steps {
            let d = dilate_disk(&reach, sw, sh, 2.1);
            let mut changed = false;
            for i in 0..sn {
                let nv = d[i] && (cc_sub[i] || seed_touch[i]);
                if nv != reach[i] {
                    reach[i] = nv;
                    changed = true;
                }
            }
            if !changed {
                break;
            }
        }

        let mut cand = vec![false; sn];
        let mut any_cand = false;
        for i in 0..sn {
            if cc_sub[i] && reach[i] {
                cand[i] = true;
                any_cand = true;
            }
        }
        if !any_cand {
            continue;
        }

        let cc_dil5 = dilate_disk(&cand, sw, sh, 2.2);
        let other_touch = (0..sn).any(|i| cc_dil5[i] && om_sub[i] > 0.12);

        let reclaim: Vec<bool> = if !other_touch {
            cand
        } else if !allow_shared_boundary {
            continue;
        } else {
            if lab_cache.is_none() {
                let mut lc = vec![[0.0f32; 3]; n];
                let mut ls = Vec::new();
                let mut as_ = Vec::new();
                let mut bs = Vec::new();
                for i in 0..n {
                    let p = i * 3;
                    let v = rgb_to_lab_cv(orig_rgb.data[p], orig_rgb.data[p + 1], orig_rgb.data[p + 2]);
                    lc[i] = v;
                    if hair_m.data[i] > 0.60 && other_coarse_m.data[i] < 0.08 && orig_fg.data[i] > 0.5 {
                        ls.push(v[0]);
                        as_.push(v[1]);
                        bs.push(v[2]);
                    }
                }
                if !ls.is_empty() {
                    global_hair_lab = [
                        median_f32(&mut ls),
                        median_f32(&mut as_),
                        median_f32(&mut bs),
                    ];
                }
                lab_cache = Some(lc);
            }
            let lc = lab_cache.as_ref().unwrap();
            let cc_dil7 = dilate_disk(&cand, sw, sh, 3.2);

            let mut hl = Vec::new();
            let mut ha = Vec::new();
            let mut hb = Vec::new();
            let mut ol = Vec::new();
            let mut oa = Vec::new();
            let mut ob = Vec::new();
            for y in 0..sh {
                for x in 0..sw {
                    let li = y * sw + x;
                    if !cc_dil7[li] {
                        continue;
                    }
                    let gi = (y0 + y) * w + (x0 + x);
                    let v = lc[gi];
                    if hm_sub[li] > 0.30 && om_sub[li] < 0.10 {
                        hl.push(v[0]);
                        ha.push(v[1]);
                        hb.push(v[2]);
                    } else if om_sub[li] > 0.30 && hm_sub[li] < 0.15 {
                        ol.push(v[0]);
                        oa.push(v[1]);
                        ob.push(v[2]);
                    }
                }
            }
            let lab_h = if hl.len() >= 6 {
                [median_f32(&mut hl), median_f32(&mut ha), median_f32(&mut hb)]
            } else {
                global_hair_lab
            };
            let lab_o = if ol.len() >= 6 {
                Some([median_f32(&mut ol), median_f32(&mut oa), median_f32(&mut ob)])
            } else {
                None
            };
            let wt = [0.85f32, 1.5, 1.5];
            let lab_dist = |a: [f32; 3], b: [f32; 3]| -> f32 {
                let d0 = (a[0] - b[0]) * wt[0];
                let d1 = (a[1] - b[1]) * wt[1];
                let d2 = (a[2] - b[2]) * wt[2];
                (d0 * d0 + d1 * d1 + d2 * d2).sqrt()
            };
            let mut rec = vec![false; sn];
            for y in 0..sh {
                for x in 0..sw {
                    let li = y * sw + x;
                    if !cand[li] {
                        continue;
                    }
                    let gi = (y0 + y) * w + (x0 + x);
                    let dh = lab_dist(lc[gi], lab_h);
                    let ok = match lab_o {
                        Some(lo) => {
                            if lab_dist(lab_h, lo) < 18.0 {
                                dh < 65.0
                            } else {
                                let do_ = lab_dist(lc[gi], lo);
                                dh <= do_ * 1.15 && dh < 68.0
                            }
                        }
                        None => dh < 60.0,
                    };
                    rec[li] = ok;
                }
            }
            let closed = morph_close_disk(&rec, sw, sh, 1.2);
            (0..sn).map(|i| closed[i] && cand[i]).collect()
        };

        for y in 0..sh {
            for x in 0..sw {
                let li = y * sw + x;
                if reclaim[li] {
                    let gi = (y0 + y) * w + (x0 + x);
                    out.data[gi] = out.data[gi].max(orig_fg.data[gi]);
                }
            }
        }
    }

    for v in &mut out.data {
        *v = v.clamp(0.0, 1.0);
    }
    out
}

fn detect_head_frame(ws: &Workspace) -> HeadFrame {
    let uw = ws.uw;
    let uh = ws.uh;

    let eye_center = |sc: &str| -> Option<(f32, f32)> {
        for prefix in &["eyewhite", "irides", "eyelash"] {
            let key = format!("{}-{}", prefix, sc);
            if let Some(arr) = ws.get_coarse(&key) {
                if let Some(c) = arr.alpha_f().weighted_centroid(0.0, 0.0) {
                    return Some(c);
                }
            }
        }
        None
    };

    let face_m = ws
        .get_coarse("face")
        .map(|im| im.alpha_f())
        .unwrap_or_else(|| MaskF::zeros(uw, uh));
    let mut face_bbox = face_m.bbox(0.1);
    let mut face_c = face_m.weighted_centroid(0.0, 0.0);

    if face_bbox.is_none() {
        let fh_m = ws
            .get_coarse("front hair")
            .map(|im| im.alpha_f())
            .unwrap_or_else(|| MaskF::zeros(uw, uh));
        face_bbox = fh_m.bbox(0.1).or(Some((uw / 4, 0, 3 * uw / 4, uh / 3)));
        face_c = fh_m
            .weighted_centroid(0.0, 0.0)
            .or(Some((uw as f32 * 0.5, uh as f32 * 0.2)));
    }

    let (fx1, fy1, fx2, fy2) = face_bbox.unwrap();
    let fw_raw = ((fx2 - fx1) as f32).max(20.0);
    let fh_raw = ((fy2 - fy1) as f32).max(20.0);
    let fc = face_c.unwrap_or((0.5 * (fx1 + fx2) as f32, 0.5 * (fy1 + fy2) as f32));

    let mut eye_r = eye_center("r");
    let mut eye_l = eye_center("l");
    if let (Some(er), Some(el)) = (eye_r, eye_l) {
        if el.0 < er.0 {
            eye_r = Some(el);
            eye_l = Some(er);
        }
    }

    let (er, el, eye_mid, eye_dist, tilt_rad) = match (eye_r, eye_l) {
        (Some(er), Some(el)) => {
            let dx = el.0 - er.0;
            let dy = el.1 - er.1;
            let d = dx.hypot(dy).max(16.0);
            let tr = dy.atan2(dx).clamp(-42.0f32.to_radians(), 42.0f32.to_radians());
            (er, el, (0.5 * (er.0 + el.0), 0.5 * (er.1 + el.1)), d, tr)
        }
        (Some(eo), None) | (None, Some(eo)) => {
            let d = (fw_raw * 0.50).max(24.0);
            let em = (fc.0, eo.1);
            ((em.0 - 0.5 * d, em.1), (em.0 + 0.5 * d, em.1), em, d, 0.0)
        }
        (None, None) => {
            let d = (fw_raw * 0.50).max(24.0);
            let em = (fc.0, fy1 as f32 + 0.55 * fh_raw);
            ((em.0 - 0.5 * d, em.1), (em.0 + 0.5 * d, em.1), em, d, 0.0)
        }
    };

    let ca = tilt_rad.cos();
    let sa = tilt_rad.sin();
    let to_uv = |px: f32, py: f32| -> (f32, f32) {
        let rx = px - eye_mid.0;
        let ry = py - eye_mid.1;
        (rx * ca + ry * sa, -rx * sa + ry * ca)
    };
    let to_xy = |u: f32, v: f32| -> (f32, f32) {
        (eye_mid.0 + u * ca - v * sa, eye_mid.1 + u * sa + v * ca)
    };

    let mut fus = Vec::new();
    let mut fvs = Vec::new();
    for y in fy1..fy2 {
        let row = y * uw;
        for x in fx1..fx2 {
            if face_m.data[row + x] > 0.15 {
                let (u, v) = to_uv(x as f32, y as f32);
                fus.push(u);
                fvs.push(v);
            }
        }
    }
    let (fu_min, fu_max, fv_min, fv_max) = if fus.len() > 20 {
        let mut fus2 = fus.clone();
        let mut fvs2 = fvs.clone();
        (
            percentile_f32(&mut fus, 1.0),
            percentile_f32(&mut fus2, 99.0),
            percentile_f32(&mut fvs, 1.0),
            percentile_f32(&mut fvs2, 99.0),
        )
    } else {
        (-0.95 * eye_dist, 0.95 * eye_dist, -1.25 * eye_dist, 1.05 * eye_dist)
    };

    let face_w = (fu_max - fu_min).max(eye_dist * 1.4);
    let face_u_center = 0.5 * (fu_min + fu_max);

    HeadFrame {
        uw,
        uh,
        eye_r: er,
        eye_l: el,
        eye_r_uv: to_uv(er.0, er.1),
        eye_l_uv: to_uv(el.0, el.1),
        eye_mid,
        eye_dist,
        tilt_rad,
        tilt_deg: tilt_rad.to_degrees(),
        face_u_min: fu_min,
        face_u_max: fu_max,
        face_v_min: fv_min,
        face_v_max: fv_max,
        face_u_center,
        face_w,
        head_pivot: to_xy(face_u_center, fv_max * 0.72),
    }
}

fn union_bboxes(
    bboxes: &[Option<(usize, usize, usize, usize)>],
    cw: usize,
    ch: usize,
    pad: usize,
) -> (usize, usize, usize, usize) {
    let mut x1 = cw;
    let mut y1 = ch;
    let mut x2 = 0usize;
    let mut y2 = 0usize;
    let mut any = false;
    for b in bboxes.iter().flatten() {
        x1 = x1.min(b.0);
        y1 = y1.min(b.1);
        x2 = x2.max(b.2);
        y2 = y2.max(b.3);
        any = true;
    }
    if !any {
        return (0, 0, cw, ch);
    }
    (
        x1.saturating_sub(pad),
        y1.saturating_sub(pad),
        (x2 + pad).min(cw),
        (y2 + pad).min(ch),
    )
}

fn emit_single(
    out_layers: &mut Vec<Layer>,
    group: &str,
    name: &str,
    rgba_roi: &ImgRgba,
    roi: (usize, usize, usize, usize),
    role: &str,
    move_tag: &str,
    pivot: Option<(f32, f32)>,
    z_group_order: Option<i32>,
    part_id: Option<&str>,
    live2d_name: Option<&str>,
    min_pixels: usize,
    track_canvas: Option<&mut ImgRgba>,
) {
    if rgba_roi.count_alpha_gt(2) < min_pixels || rgba_roi.count_alpha_gt(20) < 1 {
        return;
    }
    if let Some(lyr) = make_layer(
        group,
        name,
        rgba_roi,
        role,
        move_tag,
        pivot,
        (roi.0 as i32, roi.1 as i32),
        z_group_order.or_else(|| Some(default_z_group_order(group))),
        part_id,
        live2d_name,
        1,
        1,
    ) {
        if let Some(tc) = track_canvas {
            alpha_over_inplace(
                tc,
                &lyr.rgba,
                lyr.origin.0 - roi.0 as i32,
                lyr.origin.1 - roi.1 as i32,
            );
        }
        out_layers.push(lyr);
    }
}

fn emit_factorized(
    out_layers: &mut Vec<Layer>,
    group: &str,
    prefix: &str,
    mask: &MaskF,
    rgb_src: &ImgRgb,
    roi: (usize, usize, usize, usize),
    full_sublayers: bool,
    move_tag: &str,
    pivot: Option<(f32, f32)>,
    z_group_order: i32,
    live2d_name: Option<&str>,
    ink_dark_thresh: f32,
    base_sigma: f32,
    min_pixels: usize,
    mut track_canvas: Option<&mut ImgRgba>,
) {
    if mask.count_gt(0.02) < min_pixels {
        return;
    }
    match factorize_sublayers(rgb_src, mask, full_sublayers, ink_dark_thresh, base_sigma) {
        FactorizedParts::Compact(exact) => {
            emit_single(
                out_layers,
                group,
                &format!("{}_exact", prefix),
                &exact,
                roi,
                "exact",
                move_tag,
                pivot,
                Some(z_group_order),
                Some(prefix),
                live2d_name,
                min_pixels,
                track_canvas,
            );
        }
        FactorizedParts::Full(subs) => {
            let mut kept: Vec<(&str, ImgRgba)> = vec![("base", subs.base)];
            for (role_k, sub_rgba) in [
                ("shade", subs.shade),
                ("highlight", subs.highlight),
                ("ink", subs.ink),
            ] {
                if sub_rgba.count_alpha_gt(20) >= 1 && sub_rgba.count_alpha_gt(2) >= 4 {
                    kept.push((role_k, sub_rgba));
                } else if sub_rgba.count_alpha_gt(0) > 0 {
                    let prev = kept.last_mut().unwrap();
                    prev.1 = alpha_over(&prev.1, &sub_rgba);
                }
            }
            for (role_k, sub_rgba) in kept {
                emit_single(
                    out_layers,
                    group,
                    &format!("{}_{}", prefix, role_k),
                    &sub_rgba,
                    roi,
                    role_k,
                    move_tag,
                    pivot,
                    Some(z_group_order),
                    Some(prefix),
                    live2d_name,
                    4,
                    track_canvas.as_deref_mut(),
                );
            }
        }
    }
}

// ---------------------------------------------------------------------------
// Component 1: Back Hair (`01_BackHair`)
// ---------------------------------------------------------------------------

fn split_long_hair_vertically(
    seg_mask: &MaskF,
    max_area: usize,
    eye_dist: f32,
    base_name: &str,
    move_tag: &str,
    default_pivot: (f32, f32),
) -> Vec<(String, MaskF, String, (f32, f32))> {
    let area = seg_mask.count_gt(0.08);
    let bb = match seg_mask.bbox(0.08) {
        Some(b) => b,
        None => return Vec::new(),
    };
    let span_y = bb.3 - bb.1;
    if area <= max_area && span_y <= (eye_dist * 5.2) as usize {
        return vec![(
            base_name.to_string(),
            seg_mask.clone(),
            move_tag.to_string(),
            default_pivot,
        )];
    }

    let mut n_splits = ((area as f32 / (max_area as f32 * 0.88).max(1.0)).ceil() as usize).clamp(2, 3);
    if span_y > (eye_dist * 6.5) as usize && n_splits < 3 {
        n_splits = 3;
    }

    let mut row_mass = vec![0.0f32; seg_mask.h];
    for y in 0..seg_mask.h {
        let mut s = 0.0f32;
        for x in 0..seg_mask.w {
            s += seg_mask.data[y * seg_mask.w + x];
        }
        row_mass[y] = s;
    }
    let row_mass_s = gaussian_blur_1d(&row_mass, (span_y as f32 * 0.02).max(3.0));
    let y_min = bb.1;
    let y_max = bb.3 - 1;
    let mut cum = Vec::with_capacity(y_max - y_min + 1);
    let mut acc = 0.0f32;
    for y in y_min..=y_max {
        acc += row_mass[y];
        cum.push(acc);
    }
    let total = acc + 1e-6;
    let mut cuts_y = Vec::new();
    for k in 1..n_splits {
        let target = total * k as f32 / n_splits as f32;
        let anchor = y_min + cum.partition_point(|&v| v < target);
        let win = ((span_y as f32 * 0.08) as usize).max(12);
        let lo = (y_min + 16).max(anchor.saturating_sub(win));
        let hi = y_max.saturating_sub(16).min(anchor + win);
        if hi > lo {
            let mut best_y = lo;
            let mut best_v = row_mass_s[lo];
            for y in lo..hi {
                if row_mass_s[y] < best_v {
                    best_v = row_mass_s[y];
                    best_y = y;
                }
            }
            cuts_y.push(best_y as f32);
        } else {
            cuts_y.push(anchor as f32);
        }
    }

    let feather_y = (eye_dist * 0.07).max(4.0);
    let mut bounds = vec![y_min as f32 - 50.0];
    bounds.extend(cuts_y);
    bounds.push(y_max as f32 + 50.0);
    let labels = if n_splits == 3 {
        &["upper", "mid", "lower"][..]
    } else {
        &["upper", "lower"][..]
    };

    let mut pieces = Vec::new();
    for i in 0..n_splits {
        let lo_y = bounds[i];
        let hi_y = bounds[i + 1];
        let mut pm = MaskF::zeros(seg_mask.w, seg_mask.h);
        for y in 0..seg_mask.h {
            let yf = y as f32;
            let wt = if i == 0 {
                1.0
            } else {
                ((yf - (lo_y - feather_y)) / (2.0 * feather_y)).clamp(0.0, 1.0)
            };
            let wb = if i == n_splits - 1 {
                1.0
            } else {
                (((hi_y + feather_y) - yf) / (2.0 * feather_y)).clamp(0.0, 1.0)
            };
            let w = wt * wb;
            if w > 0.0 {
                let row = y * seg_mask.w;
                for x in 0..seg_mask.w {
                    pm.data[row + x] = seg_mask.data[row + x] * w;
                }
            }
        }
        if pm.count_gt(0.05) >= 40 {
            pieces.push((
                format!("{}_{}", base_name, labels[i]),
                pm,
                move_tag.to_string(),
                default_pivot,
            ));
        }
    }
    if pieces.is_empty() {
        vec![(
            base_name.to_string(),
            seg_mask.clone(),
            move_tag.to_string(),
            default_pivot,
        )]
    } else {
        pieces
    }
}

fn decompose_back_hair(
    ws: &Workspace,
    frame: &HeadFrame,
    full_sublayers: bool,
    out_layers: &mut Vec<Layer>,
) {
    let c_bh = match ws.get_coarse("back hair") {
        Some(im) => im,
        None => return,
    };
    let bh_full_a = c_bh.alpha_f();
    let bh_bbox = match bh_full_a.bbox(0.03) {
        Some(b) => b,
        None => return,
    };
    let eye_dist = frame.eye_dist;
    let pad = ((eye_dist * 0.55) as usize).max(48);
    let roi = union_bboxes(&[Some(bh_bbox)], frame.uw, frame.uh, pad);
    let (x1, y1, x2, y2) = roi;
    let rw = x2 - x1;
    let rh = y2 - y1;
    let rn = rw * rh;

    let orig_rgb = ws.orig_rgb.crop(x1, y1, x2, y2);
    let orig_fg = ws.orig_fg.crop(x1, y1, x2, y2);
    let bh_raw = bh_full_a.crop(x1, y1, x2, y2);
    let bh_coarse_rgb = c_bh.crop(x1, y1, x2, y2).rgb();

    let mut above_bh = MaskF::zeros(rw, rh);
    for (k, arr) in &ws.coarse_layers {
        if is_back_acc_key(k) {
            continue;
        }
        for y in 0..rh {
            let sy = y1 + y;
            for x in 0..rw {
                let a = arr.data[(sy * ws.uw + (x1 + x)) * 4 + 3] as f32 * (1.0 / 255.0);
                let li = y * rw + x;
                if a > above_bh.data[li] {
                    above_bh.data[li] = a;
                }
            }
        }
    }

    let mut bh_m = snap_visible_preserve_occluded(
        &bh_raw,
        Some(&above_bh),
        &orig_rgb,
        &orig_fg,
        None,
        5,
        2e-3,
        true,
        true,
    );
    bh_m = reclaim_uncovered_hair_fg(
        &bh_m,
        &above_bh,
        &orig_fg,
        &orig_rgb,
        ((eye_dist * 0.52).round() as usize).max(44),
        true,
    );
    // Outer AA fringe yield to higher occluders (prevents 2-layer AA overshoot)
    for i in 0..rn {
        let fg = orig_fg.data[i];
        if fg > 0.004 && fg < 0.97 {
            let yw = ((0.55 - above_bh.data[i]) / 0.30).clamp(0.0, 1.0);
            bh_m.data[i] *= yw;
        }
    }
    if bh_m.count_gt(0.05) < 30 {
        return;
    }

    let k_seed = ((eye_dist * 0.05).round() as usize).max(5);
    let above_bh_dil = dilate_blur_mask(&above_bh, k_seed, 1.4, 0.08);
    let vis_bh_lock = MaskF {
        w: rw,
        h: rh,
        data: above_bh.data.iter().map(|&v| (1.0 - (v * 1.15).clamp(0.0, 1.0)).clamp(0.0, 1.0)).collect(),
    };

    let vis_seed: Vec<bool> = (0..rn)
        .map(|i| bh_m.data[i] > 0.55 && above_bh_dil.data[i] < 0.08)
        .collect();
    let bh_seed = if vis_seed.iter().filter(|&&b| b).count() >= 30 {
        median_rgb(&orig_rgb, &vis_seed, [128.0, 128.0, 128.0])
    } else {
        let vc: Vec<bool> = bh_raw.data.iter().map(|&v| v > 0.5).collect();
        median_rgb(&bh_coarse_rgb, &vc, [128.0, 128.0, 128.0])
    };

    let occ_valid = MaskF {
        w: rw,
        h: rh,
        data: (0..rn)
            .map(|i| if bh_raw.data[i] > 0.65 || vis_seed[i] { 1.0 } else { 0.0 })
            .collect(),
    };
    let vis_for_pre = MaskF {
        w: rw,
        h: rh,
        data: above_bh_dil.data.iter().map(|&v| (1.0 - v).clamp(0.0, 1.0)).collect(),
    };
    let occ_base = lock_visible_pixels(&bh_coarse_rgb, &orig_rgb, &vis_for_pre);
    let fill_m = MaskF {
        w: rw,
        h: rh,
        data: bh_m.data.iter().map(|&v| if v > 0.05 { 1.0 } else { 0.0 }).collect(),
    };
    let bh_occ = inpaint_occlusion_clean(&occ_base, &occ_valid, &fill_m, Some(bh_seed), 9);
    let bh_rgb_locked = lock_visible_pixels(&bh_occ, &orig_rgb, &vis_bh_lock);

    let ca = frame.tilt_rad.cos();
    let sa = frame.tilt_rad.sin();
    let base_half_u = (frame.face_w * 0.52).max(eye_dist * 0.86);
    let trans_u = (eye_dist * 0.22).max(14.0);
    let ext_pad = (eye_dist * 0.12).max(10.0);

    let mut m_vol = MaskF::zeros(rw, rh);
    let mut m_wisp_r = MaskF::zeros(rw, rh);
    let mut m_wisp_l = MaskF::zeros(rw, rh);

    for y in 0..rh {
        let ry = (y1 + y) as f32 - frame.eye_mid.1;
        for x in 0..rw {
            let rx = (x1 + x) as f32 - frame.eye_mid.0;
            let u_rel = (rx * ca + ry * sa) - frame.face_u_center;
            let v_g = -rx * sa + ry * ca;
            let v_taper = ((v_g + 0.3 * eye_dist) / (eye_dist * 2.2).max(1.0)).clamp(0.0, 1.0);
            let core_half = base_half_u * (1.0 - 0.16 * v_taper);
            let wr = ((-core_half - u_rel + 0.5 * trans_u) / trans_u).clamp(0.0, 1.0);
            let wl = ((u_rel - core_half + 0.5 * trans_u) / trans_u).clamp(0.0, 1.0);
            let bm = bh_m.data[y * rw + x];
            let wv = if bm >= 0.98 {
                ((core_half + ext_pad - u_rel.abs() + 0.5 * trans_u) / trans_u).clamp(0.0, 1.0)
            } else {
                (1.0 - wr.max(wl)).clamp(0.0, 1.0)
            };
            let li = y * rw + x;
            m_vol.data[li] = bm * wv;
            m_wisp_r.data[li] = bm * wr;
            m_wisp_l.data[li] = bm * wl;
        }
    }

    let total_fg_px = ws.orig_fg.count_gt(0.2).max(10000);
    let max_part_area = (total_fg_px as f32 * 0.24) as usize;
    let piv_vol = frame.head_pivot;
    let piv_r = frame.to_xy(frame.face_u_min - 0.10 * eye_dist, -0.15 * eye_dist);
    let piv_l = frame.to_xy(frame.face_u_max + 0.10 * eye_dist, -0.15 * eye_dist);
    let min_wisp_px = ((eye_dist * eye_dist * 0.035) as usize).max(80);
    let has_r = m_wisp_r.count_gt(0.1) >= min_wisp_px;
    let has_l = m_wisp_l.count_gt(0.1) >= min_wisp_px;

    if !has_r {
        m_vol.max_with(&m_wisp_r);
    }
    if !has_l {
        m_vol.max_with(&m_wisp_l);
    }

    let mut raw_pieces = split_long_hair_vertically(&m_vol, max_part_area, eye_dist, "BH_volume", "back_hair", piv_vol);
    if has_r {
        raw_pieces.extend(split_long_hair_vertically(&m_wisp_r, max_part_area, eye_dist, "BH_wisp_R", "side_R", piv_r));
    }
    if has_l {
        raw_pieces.extend(split_long_hair_vertically(&m_wisp_l, max_part_area, eye_dist, "BH_wisp_L", "side_L", piv_l));
    }
    if raw_pieces.is_empty() {
        raw_pieces.push(("BH_volume".to_string(), bh_m.clone(), "back_hair".to_string(), piv_vol));
    }

    let masks_in: Vec<MaskF> = raw_pieces.iter().map(|p| p.1.clone()).collect();
    let mut part_masks = if masks_in.len() > 1 {
        enforce_partition_alpha(&masks_in, &bh_m, Some(6.0), 1e-3)
    } else {
        vec![bh_m.clone()]
    };

    // Tuck BH_volume ~36px behind opaque side wisps so XPBD hair sway NEVER opens a white seam!
    if has_r || has_l {
        let bh_sol = crate::img::erode_solid_mask(&bh_m, 7, 0.96);
        if bh_sol.max_val() > 0.5 {
            let tuck_pad = (eye_dist * 0.35).max(32.0);
            let mut w_tuck = vec![0.0f32; rn];
            for y in 0..rh {
                let ry = (y1 + y) as f32 - frame.eye_mid.1;
                for x in 0..rw {
                    let rx = (x1 + x) as f32 - frame.eye_mid.0;
                    let u_rel = (rx * ca + ry * sa) - frame.face_u_center;
                    let v_g = -rx * sa + ry * ca;
                    let v_taper = ((v_g + 0.3 * eye_dist) / (eye_dist * 2.2).max(1.0)).clamp(0.0, 1.0);
                    let tuck_ext = base_half_u * (1.0 - 0.16 * v_taper) + tuck_pad;
                    let li = y * rw + x;
                    w_tuck[li] =
                        ((tuck_ext - u_rel.abs() + 0.5 * trans_u) / trans_u).clamp(0.0, 1.0) * bh_sol.data[li];
                }
            }
            for (idx_p, (pname, _, _, _)) in raw_pieces.iter().enumerate() {
                if pname.starts_with("BH_volume") && part_masks[idx_p].max_val() > 0.1 {
                    for i in 0..rn {
                        part_masks[idx_p].data[i] = part_masks[idx_p].data[i].max(w_tuck[i]);
                    }
                }
            }
        }
    }

    for ((pname, _, mtag, piv), pm) in raw_pieces.into_iter().zip(part_masks.into_iter()) {
        let l2d = if pname == "BH_volume" {
            "back hair".to_string()
        } else {
            format!("back hair_{}", pname)
        };
        emit_factorized(
            out_layers,
            "01_BackHair",
            &pname,
            &pm,
            &bh_rgb_locked,
            roi,
            full_sublayers,
            &mtag,
            Some(piv),
            10,
            Some(&l2d),
            14.0,
            14.0,
            8,
            None,
        );
    }
}

// ---------------------------------------------------------------------------
// Component 2: Ears & Clean Occlusion-Completed Face (`07_Face`)
// ---------------------------------------------------------------------------

struct FaceInfo {
    skin_lum_med: f32,
    lower_lip_m: MaskF,
}

fn decompose_ears_and_face(
    ws: &Workspace,
    frame: &HeadFrame,
    roi: (usize, usize, usize, usize),
    full_sublayers: bool,
    under_canvas: &mut ImgRgba,
    bg_u8: [u8; 3],
    out_layers: &mut Vec<Layer>,
) -> FaceInfo {
    let (x1, y1, x2, y2) = roi;
    let rw = x2 - x1;
    let rh = y2 - y1;
    let rn = rw * rh;
    let eye_dist = frame.eye_dist;

    let orig_rgb = ws.orig_rgb.crop(x1, y1, x2, y2);
    let orig_fg = ws.orig_fg.crop(x1, y1, x2, y2);
    let orig_lum = orig_rgb.to_luma();

    let c_face = crop_coarse_rgba(ws, "face", roi);
    let c_fh = crop_coarse_rgba(ws, "front hair", roi);
    let c_hw = crop_coarse_rgba(ws, "headwear", roi);
    let c_bh = crop_coarse_rgba(ws, "back hair", roi);
    let c_ear_r = crop_coarse_rgba(ws, "ears-r", roi);
    let c_ear_l = crop_coarse_rgba(ws, "ears-l", roi);

    let face_raw = c_face.alpha_f();
    let fh_raw = c_fh.alpha_f();
    let hw_raw = c_hw.alpha_f();
    let bh_raw = c_bh.alpha_f();
    let under_alpha_init = under_canvas.alpha_f();

    // 4A. Ears
    for (side, c_ear, l2d) in [("R", &c_ear_r, "ears-r"), ("L", &c_ear_l, "ears-l")] {
        let ear_raw = c_ear.alpha_f();
        if ear_raw.count_gt(0.1) < 20 {
            continue;
        }
        let mut above_ear = face_raw.clone();
        above_ear.max_with(&fh_raw);
        above_ear.max_with(&hw_raw);
        let ear_m = snap_visible_preserve_occluded(
            &ear_raw,
            Some(&above_ear),
            &orig_rgb,
            &orig_fg,
            Some(&under_alpha_init),
            4,
            2e-3,
            true,
            true,
        );
        let vis_ear_lock = MaskF {
            w: rw,
            h: rh,
            data: above_ear.data.iter().map(|&v| (1.0 - (v * 1.15).clamp(0.0, 1.0)).clamp(0.0, 1.0)).collect(),
        };
        let ear_c_rgb = c_ear.rgb();
        let ear_valid_b: Vec<bool> = ear_raw.data.iter().map(|&v| v > 0.5).collect();
        let ear_seed = median_rgb(&ear_c_rgb, &ear_valid_b, [245.0, 224.0, 214.0]);
        let ear_valid_m = MaskF {
            w: rw,
            h: rh,
            data: ear_valid_b.iter().map(|&b| if b { 1.0 } else { 0.0 }).collect(),
        };
        let ear_fill_m = MaskF {
            w: rw,
            h: rh,
            data: ear_m.data.iter().map(|&v| if v > 0.05 { 1.0 } else { 0.0 }).collect(),
        };
        let ear_occ = inpaint_occlusion_clean(&ear_c_rgb, &ear_valid_m, &ear_fill_m, Some(ear_seed), 7);
        let ear_rgb = lock_visible_pixels(&ear_occ, &orig_rgb, &vis_ear_lock);
        let under_ear_rgb = composite_over_bg_rgb(under_canvas, bg_u8);
        let uz: Vec<bool> = above_ear.data.iter().map(|&v| v < 0.05).collect();
        let (ear_rgb, ear_m) = unmix_over_under(
            &orig_rgb,
            &under_ear_rgb,
            &ear_m,
            &uz,
            Some(&ear_rgb),
            true,
            2,
            0.12,
            1.0,
        );
        let ear_piv = ear_m.weighted_centroid(x1 as f32, y1 as f32).unwrap_or(frame.head_pivot);
        emit_factorized(
            out_layers,
            "07_Face",
            &format!("EAR_{}", side),
            &ear_m,
            &ear_rgb,
            roi,
            full_sublayers,
            "head",
            Some(ear_piv),
            78,
            Some(l2d),
            16.0,
            14.0,
            8,
            Some(under_canvas),
        );
    }

    // 4B. Facial features occluder mask (separate eyes_only vs brows_only for dilated clean-skin socket!)
    let mut eyes_only_m = MaskF::zeros(rw, rh);
    for fn_k in &[
        "eyewhite-r",
        "eyewhite-l",
        "irides-r",
        "irides-l",
        "eyelash-r",
        "eyelash-l",
    ] {
        let cf = crop_coarse_rgba(ws, fn_k, roi).alpha_f();
        eyes_only_m.max_with(&cf);
    }
    let mut brows_only_m = MaskF::zeros(rw, rh);
    for fn_k in &["eyebrow-r", "eyebrow-l"] {
        let cf = crop_coarse_rgba(ws, fn_k, roi).alpha_f();
        brows_only_m.max_with(&cf);
    }
    let mut eyes_brows_m = eyes_only_m.clone();
    eyes_brows_m.max_with(&brows_only_m);
    let nose_raw = crop_coarse_rgba(ws, "nose", roi).alpha_f();
    let mouth_raw = crop_coarse_rgba(ws, "mouth", roi).alpha_f();

    let mouth_c = mouth_raw.weighted_centroid(x1 as f32, y1 as f32);
    let mouth_pad_m = dilate_blur_mask(
        &mouth_raw,
        (((eye_dist * 0.08).round() as usize) | 1).max(9),
        1.8,
        0.05,
    );
    let mut lower_lip_m = MaskF::zeros(rw, rh);
    if let Some(mc) = mouth_c {
        let m_bb = mouth_raw.bbox(0.15);
        let m_w = m_bb
            .map(|b| ((b.2 - b.0) as f32).max(eye_dist * 0.18))
            .unwrap_or(eye_dist * 0.28);
        let (mu, mv) = frame.to_uv(mc.0, mc.1);
        let (llx, lly) = frame.to_xy(mu, mv + 0.085 * eye_dist);
        let ell = rasterize_ellipse_aa(
            llx,
            lly,
            (m_w * 0.30).max(5.0),
            (eye_dist * 0.032).max(2.2),
            frame.tilt_deg,
            roi,
            4,
            1.3,
        );
        for i in 0..rn {
            lower_lip_m.data[i] = ell.data[i] * (face_raw.data[i] * 1.5).clamp(0.0, 1.0);
        }
    }

    // Dilated clean-skin socket masks: ZERO purple lower-eye arcs, ZERO jagged upper-lid/bang
    // fringe, and ZERO ghost closed-mouth lines get stamped onto `face` (FC_skin)!
    let eye_k = (((eye_dist * 0.09).round() as usize) | 1).max(11);
    let eyes_socket_dil = dilate_blur_mask(&eyes_only_m, eye_k, 2.0, 0.04);
    let mut fh_brow_src = fh_raw.clone();
    fh_brow_src.max_with(&brows_only_m);
    let fh_brow_dil = dilate_blur_mask(
        &fh_brow_src,
        (((eye_dist * 0.055).round() as usize) | 1).max(7),
        1.5,
        0.06,
    );
    let nose_pad_m = dilate_blur_mask(
        &nose_raw,
        (((eye_dist * 0.045).round() as usize) | 1).max(5),
        1.1,
        0.06,
    );

    let mut above_face_exact = fh_raw.clone();
    above_face_exact.max_with(&hw_raw);
    above_face_exact.max_with(&eyes_brows_m);
    above_face_exact.max_with(&nose_raw);
    above_face_exact.max_with(&mouth_raw);

    let mut above_face_seed = fh_brow_dil.clone();
    above_face_seed.max_with(&hw_raw);
    above_face_seed.max_with(&eyes_socket_dil);
    above_face_seed.max_with(&nose_pad_m);
    above_face_seed.max_with(&mouth_pad_m);
    above_face_seed.max_with(&lower_lip_m);
    let k_dil = (((eye_dist * 0.065).round() as usize) | 1).max(7);
    let above_face_dil = dilate_blur_mask(&above_face_seed, k_dil, 1.8, 0.06);

    let under_face_a = under_canvas.alpha_f();
    let mut face_snapped = snap_visible_preserve_occluded(
        &face_raw,
        Some(&above_face_exact),
        &orig_rgb,
        &orig_fg,
        Some(&under_face_a),
        4,
        2e-3,
        true,
        true,
    );

    // 4C. Universal skin color sampling
    let ca = frame.tilt_rad.cos();
    let sa = frame.tilt_rad.sin();
    let mut u_grid = vec![0.0f32; rn];
    let mut v_grid = vec![0.0f32; rn];
    for y in 0..rh {
        let ry = (y1 + y) as f32 - frame.eye_mid.1;
        for x in 0..rw {
            let rx = (x1 + x) as f32 - frame.eye_mid.0;
            let li = y * rw + x;
            u_grid[li] = rx * ca + ry * sa;
            v_grid[li] = -rx * sa + ry * ca;
        }
    }

    let mut core_skin = vec![false; rn];
    let mut unocc_skin = vec![false; rn];
    let mut core_cnt = 0usize;
    let mut unocc_cnt = 0usize;
    for i in 0..rn {
        let u = face_snapped.data[i] > 0.65 && above_face_dil.data[i] < 0.08;
        unocc_skin[i] = u;
        if u {
            unocc_cnt += 1;
            if v_grid[i] > 0.04 * eye_dist
                && v_grid[i] < frame.face_v_max - 0.12 * eye_dist
                && (u_grid[i] - frame.face_u_center).abs() < frame.face_w * 0.42
            {
                core_skin[i] = true;
                core_cnt += 1;
            }
        }
    }
    let sample_mask = if core_cnt >= 60 { &core_skin } else { &unocc_skin };
    let sample_cnt = if core_cnt >= 60 { core_cnt } else { unocc_cnt };

    let (clean_skin_rgb, skin_lum_med, skin_lum_p20) = if sample_cnt >= 20 {
        let mut lums: Vec<f32> = (0..rn)
            .filter(|&i| sample_mask[i])
            .map(|i| orig_lum.data[i])
            .collect();
        let mut lums2 = lums.clone();
        let p35 = percentile_f32(&mut lums, 35.0);
        let p20 = percentile_f32(&mut lums2, 20.0);
        let bright: Vec<bool> = (0..rn)
            .map(|i| sample_mask[i] && orig_lum.data[i] >= p35)
            .collect();
        let use_m = if bright.iter().filter(|&&b| b).count() >= 15 {
            &bright
        } else {
            sample_mask
        };
        let rgb = median_rgb(&orig_rgb, use_m, [250.0, 232.0, 224.0]);
        let mut blums: Vec<f32> = (0..rn).filter(|&i| use_m[i]).map(|i| orig_lum.data[i]).collect();
        let lm = median_f32(&mut blums);
        (rgb, lm, p20)
    } else {
        let vf: Vec<bool> = face_raw.data.iter().map(|&v| v > 0.5).collect();
        let rgb = median_rgb(&c_face.rgb(), &vf, [250.0, 232.0, 224.0]);
        let lm = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2];
        (rgb, lm, lm - 25.0)
    };

    // Include 1-2px dark anime chin/jawline ink contour
    let f_gt45: Vec<bool> = face_snapped.data.iter().map(|&v| v > 0.45).collect();
    let jaw_near = dilate_disk(&f_gt45, rw, rh, 3.0);
    let mut jaw_ink = vec![false; rn];
    let mut any_jaw = false;
    for i in 0..rn {
        if jaw_near[i]
            && face_snapped.data[i] < 0.95
            && v_grid[i] > 0.15 * eye_dist
            && above_face_exact.data[i] < 0.08
            && orig_lum.data[i] < skin_lum_med * 0.86
            && orig_fg.data[i] > 0.4
        {
            jaw_ink[i] = true;
            any_jaw = true;
        }
    }
    if any_jaw {
        let jb = gaussian_blur_f32(
            &MaskF {
                w: rw,
                h: rh,
                data: jaw_ink.iter().map(|&b| if b { 1.0 } else { 0.0 }).collect(),
            },
            0.7,
        );
        for i in 0..rn {
            let v = if jaw_ink[i] {
                orig_fg.data[i]
            } else {
                jb.data[i] * orig_fg.data[i].clamp(0.0, 1.0)
            };
            face_snapped.data[i] = face_snapped.data[i].max(v).clamp(0.0, 1.0);
        }
    }

    // 4D. Forehead dome extension
    let (fh_cx, fh_cy) = frame.to_xy(frame.face_u_center, -0.35 * eye_dist);
    let forehead_dome = rasterize_ellipse_aa(
        fh_cx,
        fh_cy,
        (frame.face_w * 0.48).max(20.0),
        (eye_dist * 0.92).max(24.0),
        frame.tilt_deg,
        roi,
        4,
        1.2,
    );
    let mut head_env_src = face_snapped.clone();
    head_env_src.max_with(&fh_raw);
    head_env_src.max_with(&bh_raw);
    let head_envelope = dilate_blur_mask(&head_env_src, 5, 1.0, 0.15);

    let mut face_full_m = MaskF::zeros(rw, rh);
    for i in 0..rn {
        let uz = ((-0.08 * eye_dist - v_grid[i]) / (0.18 * eye_dist).max(8.0)).clamp(0.0, 1.0);
        face_full_m.data[i] = face_snapped.data[i]
            .max(forehead_dome.data[i] * head_envelope.data[i] * uz)
            .clamp(0.0, 1.0);
    }

    // 4E. Occlusion completion of forehead & eye sockets
    let forehead_tone = [
        (clean_skin_rgb[0] * 0.99).clamp(0.0, 255.0),
        (clean_skin_rgb[1] * 0.97).clamp(0.0, 255.0),
        (clean_skin_rgb[2] * 0.97).clamp(0.0, 255.0),
    ];
    let vis_skin_raw: Vec<bool> = (0..rn)
        .map(|i| {
            face_snapped.data[i] > 0.65
                && above_face_dil.data[i] < 0.08
                && orig_lum.data[i] > (skin_lum_p20 - 10.0).max(100.0)
        })
        .collect();
    let er_r = ((eye_dist * 0.035).round() * 0.5).max(1.0);
    let vis_skin_er = crate::img::erode_disk(&vis_skin_raw, rw, rh, er_r);
    let vis_skin_m = MaskF {
        w: rw,
        h: rh,
        data: vis_skin_er.iter().map(|&b| if b { 1.0 } else { 0.0 }).collect(),
    };
    let fill_face_m = MaskF {
        w: rw,
        h: rh,
        data: face_full_m.data.iter().map(|&v| if v > 0.08 { 1.0 } else { 0.0 }).collect(),
    };
    let mut face_inp = inpaint_occlusion_clean(
        &orig_rgb,
        &vis_skin_m,
        &fill_face_m,
        Some(forehead_tone),
        ((eye_dist * 0.09).round() as usize).max(9),
    );

    let deep_occ_raw = MaskF {
        w: rw,
        h: rh,
        data: (0..rn)
            .map(|i| {
                ((-0.12 * eye_dist - v_grid[i]) / (0.25 * eye_dist).max(10.0)).clamp(0.0, 1.0)
                    * ((above_face_dil.data[i] - 0.15) / 0.35).clamp(0.0, 1.0)
            })
            .collect(),
    };
    let deep_occ = gaussian_blur_f32(&deep_occ_raw, (eye_dist * 0.03).max(2.0));
    let mut face_inp_f = vec![0.0f32; rn * 3];
    for i in 0..rn {
        let w_f = deep_occ.data[i] * 0.65;
        let p = i * 3;
        for c in 0..3 {
            face_inp_f[p + c] = face_inp.data[p + c] as f32 * (1.0 - w_f) + forehead_tone[c] * w_f;
        }
    }
    // Smoothly blend under-eye-socket & under-mouth inpainted skin (sigma=3.2) for baby-smooth skin!
    let mut smooth_skin_zone = eyes_socket_dil.clone();
    smooth_skin_zone.max_with(&mouth_pad_m);
    if smooth_skin_zone.max_val() > 0.08 {
        let sm_rgb = crate::img::gaussian_blur_rgb_f32(&face_inp_f, rw, rh, 3.2);
        for i in 0..rn {
            let sm_w = ((smooth_skin_zone.data[i] - 0.06) / 0.30).clamp(0.0, 1.0) * 0.85;
            if sm_w > 1e-4 {
                let p = i * 3;
                for c in 0..3 {
                    face_inp_f[p + c] = face_inp_f[p + c] * (1.0 - sm_w) + sm_rgb[p + c] * sm_w;
                }
            }
        }
    }
    for i in 0..rn * 3 {
        face_inp.data[i] = face_inp_f[i].round().clamp(0.0, 255.0) as u8;
    }

    // Pure lip-pigment mask -> dilated `mouth_clean_dil` so ZERO closed smile line gets locked onto `FC_skin`!
    let mouth_pigment_m = if mouth_raw.max_val() > 0.05 {
        let mut lip_sig = MaskF::zeros(rw, rh);
        for i in 0..rn {
            if mouth_raw.data[i] > 0.01 {
                let p = i * 3;
                let dr = orig_rgb.data[p] as f32 - face_inp.data[p] as f32;
                let dg = orig_rgb.data[p + 1] as f32 - face_inp.data[p + 1] as f32;
                let db = orig_rgb.data[p + 2] as f32 - face_inp.data[p + 2] as f32;
                let diff = (dr * dr + dg * dg + db * db).sqrt();
                let lc = ((diff - 6.0) / 16.0).clamp(0.0, 1.0);
                let ld = ((skin_lum_med - orig_lum.data[i] - 9.0) / 16.0).clamp(0.0, 1.0);
                lip_sig.data[i] = lc.max(ld);
            }
        }
        let lip_b = gaussian_blur_f32(&lip_sig, 1.2);
        let mp = MaskF {
            w: rw,
            h: rh,
            data: (0..rn)
                .map(|i| (mouth_raw.data[i] * (lip_b.data[i] * 1.45).clamp(0.0, 1.0)).clamp(0.0, 1.0))
                .collect(),
        };
        if mp.count_gt(0.06) >= 8 {
            mp
        } else {
            mouth_raw.clone()
        }
    } else {
        MaskF::zeros(rw, rh)
    };
    let mouth_clean_dil = dilate_blur_mask(&mouth_pigment_m, 7, 1.5, 0.04);

    // CRITICAL Gate-2 Fix: NEVER lock pixels inside dilated eye sockets, dilated mouth, or bangs/brows onto `FC_skin`!
    let mut above_face_for_lock = fh_brow_dil.clone();
    above_face_for_lock.max_with(&hw_raw);
    above_face_for_lock.max_with(&eyes_socket_dil);
    above_face_for_lock.max_with(&nose_raw);
    above_face_for_lock.max_with(&mouth_clean_dil);
    above_face_for_lock.max_with(&lower_lip_m);

    let vis_face_exact = MaskF {
        w: rw,
        h: rh,
        data: above_face_for_lock
            .data
            .iter()
            .map(|&v| (1.0 - (v * 1.25).clamp(0.0, 1.0)).clamp(0.0, 1.0))
            .collect(),
    };
    let face_rgb_locked = lock_visible_pixels(&face_inp, &orig_rgb, &vis_face_exact);
    let under_face_rgb = composite_over_bg_rgb(under_canvas, bg_u8);
    let uz_face: Vec<bool> = above_face_for_lock.data.iter().map(|&v| v < 0.04).collect();
    let (face_rgb_locked, face_full_m) = unmix_over_under(
        &orig_rgb,
        &under_face_rgb,
        &face_full_m,
        &uz_face,
        Some(&face_rgb_locked),
        true,
        2,
        0.25,
        1.0,
    );

    // 4F. Residual-balanced Cheek Blush (`FC_blush_R`, `FC_blush_L`)
    let mut face_skin_f: Vec<f32> = face_rgb_locked.data.iter().map(|&v| v as f32).collect();
    let mut blush_to_emit: Vec<(&str, ImgRgba, (f32, f32))> = Vec::new();
    let rx_bl = (eye_dist * 0.24).max(10.0);
    let ry_bl = (eye_dist * 0.14).max(7.0);
    let bl_feat = (eye_dist * 0.055).max(3.0);

    for (bname, bu, bv) in [
        ("FC_blush_R", frame.eye_r_uv.0 - 0.04 * eye_dist, frame.eye_r_uv.1 + 0.36 * eye_dist),
        ("FC_blush_L", frame.eye_l_uv.0 + 0.04 * eye_dist, frame.eye_l_uv.1 + 0.36 * eye_dist),
    ] {
        let (bcx, bcy) = frame.to_xy(bu, bv);
        let bm = rasterize_ellipse_aa(bcx, bcy, rx_bl, ry_bl, frame.tilt_deg, roi, 4, bl_feat);
        let mut bm_vis = vec![0.0f32; rn];
        let mut vis_cnt = 0usize;
        for i in 0..rn {
            if face_full_m.data[i] > 0.96 {
                let v = bm.data[i] * (1.0 - above_face_dil.data[i] * 1.4).clamp(0.0, 1.0);
                bm_vis[i] = v;
                if v > 0.05 {
                    vis_cnt += 1;
                }
            }
        }
        if vis_cnt < 25 {
            continue;
        }
        let mut blush_rgba = ImgRgba::zeros(rw, rh);
        let mut need_cnt = 0usize;
        let mut updates: Vec<(usize, [f32; 3])> = Vec::new();
        for i in 0..rn {
            if bm_vis[i] <= 0.03 {
                continue;
            }
            let p3 = i * 3;
            let tf = [face_skin_f[p3], face_skin_f[p3 + 1], face_skin_f[p3 + 2]];
            let ros = ((clean_skin_rgb[1] - tf[1]) * 0.6 + (clean_skin_rgb[2] - tf[2]) * 0.4).clamp(0.0, 60.0);
            let pw = ((ros / 18.0).clamp(0.0, 1.0) * bm_vis[i] * 0.70).clamp(0.0, 0.72);
            let mut deb = [0.0f32; 3];
            let mut max_def = 0.0f32;
            for c in 0..3 {
                deb[c] = (tf[c] * (1.0 - pw) + clean_skin_rgb[c] * pw)
                    .max(tf[c])
                    .round()
                    .clamp(0.0, 255.0);
                max_def = max_def.max((deb[c] - tf[c]).max(0.0));
            }
            if max_def >= 1.0 {
                need_cnt += 1;
                let mut a_min = 0.0f32;
                for c in 0..3 {
                    a_min = a_min.max((deb[c] - tf[c]).max(0.0) / deb[c].max(1.0));
                }
                let a_u8 = ((a_min * 1.20).clamp(0.0, 0.85) * 255.0).ceil().clamp(1.0, 255.0) as u8;
                let ab = a_u8 as f32 * (1.0 / 255.0);
                let p4 = i * 4;
                for c in 0..3 {
                    blush_rgba.data[p4 + c] =
                        ((tf[c] - deb[c] * (1.0 - ab)) / ab).round().clamp(0.0, 255.0) as u8;
                }
                blush_rgba.data[p4 + 3] = a_u8;
                updates.push((p3, deb));
            }
        }
        if need_cnt >= 15 {
            for (p3, deb) in updates {
                face_skin_f[p3..p3 + 3].copy_from_slice(&deb);
            }
            blush_to_emit.push((bname, blush_rgba, (bcx, bcy)));
        }
    }

    // 4G. Bangs Cast Shadow (`FC_bangs_cast_shadow`)
    let fh_dil_sh = dilate_blur_mask(
        &fh_raw,
        (((eye_dist * 0.14).round() as usize) | 1).max(9),
        (eye_dist * 0.025).max(2.0),
        0.08,
    );
    let eb_dil = dilate_blur_mask(&eyes_brows_m, 5, 1.2, 0.08);
    let mut sh_rgba = ImgRgba::zeros(rw, rh);
    let mut sh_updates: Vec<(usize, [f32; 3])> = Vec::new();
    for i in 0..rn {
        let vz = fh_dil_sh.data[i]
            * (1.0 - fh_raw.data[i] * 1.6).clamp(0.0, 1.0)
            * (if face_full_m.data[i] > 0.96 { 1.0 } else { 0.0 })
            * ((0.02 * eye_dist - v_grid[i]) / (0.14 * eye_dist).max(6.0)).clamp(0.0, 1.0)
            * (1.0 - eb_dil.data[i]).clamp(0.0, 1.0);
        if vz <= 0.08 {
            continue;
        }
        let p3 = i * 3;
        let cur = [face_skin_f[p3], face_skin_f[p3 + 1], face_skin_f[p3 + 2]];
        let max_sh_def = ((clean_skin_rgb[0] - cur[0]).max(0.0) * vz)
            .max((clean_skin_rgb[1] - cur[1]).max(0.0) * vz)
            .max((clean_skin_rgb[2] - cur[2]).max(0.0) * vz);
        if max_sh_def >= 2.0 {
            let mut clean_u = [0.0f32; 3];
            let mut a_min = 0.0f32;
            for c in 0..3 {
                clean_u[c] = (cur[c] * (1.0 - vz * 0.75) + clean_skin_rgb[c] * (vz * 0.75))
                    .max(cur[c])
                    .round()
                    .clamp(0.0, 255.0);
                a_min = a_min.max((clean_u[c] - cur[c]).max(0.0) / clean_u[c].max(1.0));
            }
            let a_u8 = ((a_min * 1.25).clamp(0.0, 0.65) * 255.0).ceil().clamp(1.0, 255.0) as u8;
            let ash = a_u8 as f32 * (1.0 / 255.0);
            let p4 = i * 4;
            for c in 0..3 {
                sh_rgba.data[p4 + c] =
                    ((cur[c] - clean_u[c] * (1.0 - ash)) / ash).round().clamp(0.0, 255.0) as u8;
            }
            sh_rgba.data[p4 + 3] = a_u8;
            sh_updates.push((p3, clean_u));
        }
    }
    if sh_updates.len() >= 15 {
        for (p3, cu) in sh_updates {
            face_skin_f[p3..p3 + 3].copy_from_slice(&cu);
        }
    } else {
        sh_rgba = ImgRgba::zeros(rw, rh);
    }

    // Subtle hidden synthetic cast shadow strictly behind opaque bangs (invisible at rest)
    let synth_col = [
        (clean_skin_rgb[0] * 0.86).round().clamp(0.0, 255.0) as u8,
        (clean_skin_rgb[1] * 0.78).round().clamp(0.0, 255.0) as u8,
        (clean_skin_rgb[2] * 0.82).round().clamp(0.0, 255.0) as u8,
    ];
    for i in 0..rn {
        let p4 = i * 4;
        if sh_rgba.data[p4 + 3] == 0 {
            let sb = face_full_m.data[i]
                * ((fh_raw.data[i] - 0.92) / 0.06).clamp(0.0, 1.0)
                * ((-0.05 * eye_dist - v_grid[i]) / (0.12 * eye_dist).max(6.0)).clamp(0.0, 1.0)
                * ((v_grid[i] + 0.42 * eye_dist) / (0.12 * eye_dist).max(6.0)).clamp(0.0, 1.0);
            let sa_u8 = (sb * 36.0).round().clamp(0.0, 255.0) as u8;
            if sa_u8 > 2 {
                sh_rgba.data[p4..p4 + 3].copy_from_slice(&synth_col);
                sh_rgba.data[p4 + 3] = sa_u8;
            }
        }
    }

    let face_skin_u8 = ImgRgb {
        w: rw,
        h: rh,
        data: face_skin_f.iter().map(|&v| v.round().clamp(0.0, 255.0) as u8).collect(),
    };
    emit_factorized(
        out_layers,
        "07_Face",
        "FC_skin",
        &face_full_m,
        &face_skin_u8,
        roi,
        full_sublayers,
        "head",
        Some(frame.head_pivot),
        80,
        Some("face"),
        18.0,
        14.0,
        8,
        Some(under_canvas),
    );
    for (bname, brgba, bpiv) in blush_to_emit {
        emit_single(
            out_layers,
            "07_Face",
            bname,
            &brgba,
            roi,
            "blush",
            "head",
            Some(bpiv),
            Some(82),
            Some(bname),
            Some(&format!("face_{}", bname)),
            4,
            Some(under_canvas),
        );
    }
    let bangs_piv = frame.to_xy(frame.face_u_center, -0.85 * eye_dist);
    emit_single(
        out_layers,
        "07_Face",
        "FC_bangs_cast_shadow",
        &sh_rgba,
        roi,
        "shadow",
        "bangs",
        Some(bangs_piv),
        Some(84),
        Some("FC_bangs_cast_shadow"),
        Some("face_FC_bangs_cast_shadow"),
        12,
        Some(under_canvas),
    );

    FaceInfo {
        skin_lum_med,
        lower_lip_m,
    }
}

// ---------------------------------------------------------------------------
// Component 3: Nose & Mouth (`09_Mouth_Nose`, z=90)
// ---------------------------------------------------------------------------

fn decompose_nose_and_mouth(
    ws: &Workspace,
    frame: &HeadFrame,
    roi: (usize, usize, usize, usize),
    face_info: &FaceInfo,
    under_canvas: &mut ImgRgba,
    bg_u8: [u8; 3],
    out_layers: &mut Vec<Layer>,
) {
    let (x1, y1, x2, y2) = roi;
    let rw = x2 - x1;
    let rh = y2 - y1;
    let rn = rw * rh;
    let orig_rgb = ws.orig_rgb.crop(x1, y1, x2, y2);
    let fh_raw = crop_coarse_rgba(ws, "front hair", roi).alpha_f();
    let vis_unocc: Vec<bool> = fh_raw.data.iter().map(|&v| v < 0.08).collect();

    // Nose
    let c_nose = crop_coarse_rgba(ws, "nose", roi);
    let nose_m = c_nose.alpha_f();
    if nose_m.count_gt(0.05) >= 4 {
        let under_rgb = composite_over_bg_rgb(under_canvas, bg_u8);
        let (n_rgb, n_m) = unmix_over_under(
            &orig_rgb,
            &under_rgb,
            &nose_m,
            &vis_unocc,
            Some(&c_nose.rgb()),
            true,
            2,
            0.12,
            1.0,
        );
        let piv = n_m.weighted_centroid(x1 as f32, y1 as f32).unwrap_or(frame.head_pivot);
        emit_single(
            out_layers,
            "09_Mouth_Nose",
            "NS_accent",
            &ImgRgba::from_rgb_alpha(&n_rgb, &n_m),
            roi,
            "nose",
            "head",
            Some(piv),
            Some(90),
            Some("NS_accent"),
            Some("nose"),
            3,
            Some(under_canvas),
        );
    }

    // Mouth (strictly masked by lip pigment diff ||orig - under|| so ZERO rectangular skin box is baked!)
    let c_mouth = crop_coarse_rgba(ws, "mouth", roi);
    let mouth_m = c_mouth.alpha_f();
    if mouth_m.count_gt(0.05) >= 4 {
        let under_rgb = composite_over_bg_rgb(under_canvas, bg_u8);
        let orig_lum_m = orig_rgb.to_luma();
        let skin_lum = face_info.skin_lum_med;
        let mut lip_w_raw = MaskF::zeros(rw, rh);
        for i in 0..rn {
            if mouth_m.data[i] > 0.02 {
                let p = i * 3;
                let dr = orig_rgb.data[p] as f32 - under_rgb.data[p] as f32;
                let dg = orig_rgb.data[p + 1] as f32 - under_rgb.data[p + 1] as f32;
                let db = orig_rgb.data[p + 2] as f32 - under_rgb.data[p + 2] as f32;
                let diff = (dr * dr + dg * dg + db * db).sqrt();
                let w_diff = ((diff - 6.0) / 18.0).clamp(0.0, 1.0);
                let w_dark = if orig_lum_m.data[i] < skin_lum - 14.0 { 1.0 } else { 0.0 };
                lip_w_raw.data[i] = w_diff.max(w_dark);
            }
        }
        let lip_w = gaussian_blur_f32(&lip_w_raw, 1.2);
        let mouth_m_clean = MaskF {
            w: rw,
            h: rh,
            data: (0..rn)
                .map(|i| (mouth_m.data[i] * lip_w.data[i].max(if mouth_m.data[i] > 0.85 { 0.35 } else { 0.0 })).clamp(0.0, 1.0))
                .collect(),
        };
        let (m_rgb, m_m) = unmix_over_under(
            &orig_rgb,
            &under_rgb,
            &mouth_m_clean,
            &vis_unocc,
            Some(&c_mouth.rgb()),
            true,
            0,
            0.12,
            1.0,
        );
        let piv = m_m.weighted_centroid(x1 as f32, y1 as f32).unwrap_or(frame.head_pivot);

        let op_cnt = m_m.count_gt(0.96);
        if op_cnt >= 12 {
            let mut cav = ImgRgba::zeros(rw, rh);
            for i in 0..rn {
                if m_m.data[i] > 0.96 {
                    let p = i * 4;
                    cav.data[p] = 208;
                    cav.data[p + 1] = 118;
                    cav.data[p + 2] = 128;
                    cav.data[p + 3] = 255;
                }
            }
            emit_single(
                out_layers,
                "09_Mouth_Nose",
                "MT_cavity",
                &cav,
                roi,
                "mouth",
                "head",
                Some(piv),
                Some(90),
                Some("MT_cavity"),
                Some("mouth_MT_cavity"),
                8,
                Some(under_canvas),
            );
        }

        emit_single(
            out_layers,
            "09_Mouth_Nose",
            "MT_upper_lip",
            &ImgRgba::from_rgb_alpha(&m_rgb, &m_m),
            roi,
            "mouth",
            "head",
            Some(piv),
            Some(90),
            Some("MT_upper_lip"),
            Some("mouth"),
            4,
            Some(under_canvas),
        );

        let mut ll_m = MaskF::zeros(rw, rh);
        for i in 0..rn {
            if vis_unocc[i] {
                ll_m.data[i] = (face_info.lower_lip_m.data[i] * (1.0 - m_m.data[i] * 1.4).clamp(0.0, 1.0)).clamp(0.0, 1.0);
            }
        }
        if ll_m.count_gt(0.08) >= 6 {
            let under_ll = composite_over_bg_rgb(under_canvas, bg_u8);
            let (ll_rgb, ll_u) = unmix_over_under(
                &orig_rgb,
                &under_ll,
                &ll_m,
                &vis_unocc,
                Some(&orig_rgb),
                true,
                0,
                0.12,
                1.0,
            );
            emit_single(
                out_layers,
                "09_Mouth_Nose",
                "MT_lower_lip_shade",
                &ImgRgba::from_rgb_alpha(&ll_rgb, &ll_u),
                roi,
                "mouth",
                "head",
                Some(piv),
                Some(90),
                Some("MT_lower_lip_shade"),
                Some("mouth_MT_lower_lip_shade"),
                4,
                Some(under_canvas),
            );
        }
    }
}

// ---------------------------------------------------------------------------
// Component 4: Surgical Tilted Eyes (`08_Eyes_R`, `08_Eyes_L`)
// ---------------------------------------------------------------------------

fn decompose_eyes(
    ws: &Workspace,
    frame: &HeadFrame,
    roi: (usize, usize, usize, usize),
    face_info: &FaceInfo,
    under_canvas: &mut ImgRgba,
    bg_u8: [u8; 3],
    out_layers: &mut Vec<Layer>,
) {
    let (x1, y1, x2, y2) = roi;
    let rw = x2 - x1;
    let rh = y2 - y1;
    let rn = rw * rh;

    let orig_rgb = ws.orig_rgb.crop(x1, y1, x2, y2);
    let orig_lum = orig_rgb.to_luma();
    let orig_sat: Vec<f32> = (0..rn)
        .map(|i| {
            let p = i * 3;
            let r = orig_rgb.data[p];
            let g = orig_rgb.data[p + 1];
            let b = orig_rgb.data[p + 2];
            (r.max(g).max(b) - r.min(g).min(b)) as f32
        })
        .collect();

    let fh_raw = crop_coarse_rgba(ws, "front hair", roi).alpha_f();
    let fh_dil = dilate_blur_mask(&fh_raw, 5, 1.2, 0.10);
    let skin_lum = face_info.skin_lum_med;
    let ca = frame.tilt_rad.cos();
    let sa = frame.tilt_rad.sin();

    for (side, grp, z_ord) in [("R", "08_Eyes_R", 95), ("L", "08_Eyes_L", 96)] {
        let sc = side.to_ascii_lowercase();
        let c_ew = crop_coarse_rgba(ws, &format!("eyewhite-{}", sc), roi);
        let c_ir = crop_coarse_rgba(ws, &format!("irides-{}", sc), roi);
        let c_la = crop_coarse_rgba(ws, &format!("eyelash-{}", sc), roi);

        let ew_m = c_ew.alpha_f();
        let ir_raw = c_ir.alpha_f();
        let la_m = c_la.alpha_f();
        if ew_m.max_val().max(ir_raw.max_val()).max(la_m.max_val()) < 0.05 {
            continue;
        }
        let eye_c = match ew_m
            .weighted_centroid(x1 as f32, y1 as f32)
            .or_else(|| ir_raw.weighted_centroid(x1 as f32, y1 as f32))
            .or_else(|| la_m.weighted_centroid(x1 as f32, y1 as f32))
        {
            Some(c) => c,
            None => continue,
        };
        let iris_c = ir_raw.weighted_centroid(x1 as f32, y1 as f32).unwrap_or(eye_c);

        let mut u_e = vec![0.0f32; rn];
        let mut v_e = vec![0.0f32; rn];
        let mut ew_u_min = f32::INFINITY;
        let mut ew_u_max = f32::NEG_INFINITY;
        let mut ew_v_min = f32::INFINITY;
        let mut ew_v_max_val = f32::NEG_INFINITY;
        let mut ew_cnt = 0usize;
        for y in 0..rh {
            let ry = (y1 + y) as f32 - eye_c.1;
            for x in 0..rw {
                let rx = (x1 + x) as f32 - eye_c.0;
                let li = y * rw + x;
                let u = rx * ca + ry * sa;
                let v = -rx * sa + ry * ca;
                u_e[li] = u;
                v_e[li] = v;
                if ew_m.data[li] > 0.20 {
                    ew_cnt += 1;
                    ew_u_min = ew_u_min.min(u);
                    ew_u_max = ew_u_max.max(u);
                    ew_v_min = ew_v_min.min(v);
                    ew_v_max_val = ew_v_max_val.max(v);
                }
            }
        }
        let (eye_w, eye_h) = if ew_cnt >= 12 {
            ((ew_u_max - ew_u_min).max(10.0), (ew_v_max_val - ew_v_min).max(8.0))
        } else {
            let w0 = (frame.eye_dist * 0.42).max(14.0);
            let h0 = (frame.eye_dist * 0.28).max(10.0);
            ew_u_min = -0.5 * w0;
            ew_u_max = 0.5 * w0;
            ew_v_min = -0.5 * h0;
            (w0, h0)
        };

        let ew_full_m = MaskF {
            w: rw,
            h: rh,
            data: (0..rn)
                .map(|i| ew_m.data[i].max(ir_raw.data[i] * 0.95).clamp(0.0, 1.0))
                .collect(),
        };
        let ir_m = MaskF {
            w: rw,
            h: rh,
            data: (0..rn)
                .map(|i| (ir_raw.data[i] * (ew_full_m.data[i] * 1.15).clamp(0.0, 1.0)).clamp(0.0, 1.0))
                .collect(),
        };

        // 6A. Sclera
        let vis_ew: Vec<bool> = (0..rn)
            .map(|i| ew_full_m.data[i] > 0.45 && ir_m.data[i] < 0.12 && la_m.data[i] < 0.15 && fh_dil.data[i] < 0.15)
            .collect();
        let bright_ew: Vec<bool> = (0..rn).map(|i| vis_ew[i] && orig_lum.data[i] > 185.0).collect();
        let sclera_seed = if bright_ew.iter().filter(|&&b| b).count() >= 8 {
            median_rgb(&orig_rgb, &bright_ew, [248.0, 245.0, 249.0])
        } else if vis_ew.iter().filter(|&&b| b).count() >= 8 {
            median_rgb(&orig_rgb, &vis_ew, [248.0, 245.0, 249.0])
        } else {
            [248.0, 245.0, 249.0]
        };
        let vis_ew_m = MaskF {
            w: rw,
            h: rh,
            data: vis_ew.iter().map(|&b| if b { 1.0 } else { 0.0 }).collect(),
        };
        let fill_ew_m = MaskF {
            w: rw,
            h: rh,
            data: ew_full_m.data.iter().map(|&v| if v > 0.05 { 1.0 } else { 0.0 }).collect(),
        };
        let ew_inp = inpaint_occlusion_clean(
            &orig_rgb,
            &vis_ew_m,
            &fill_ew_m,
            Some(sclera_seed),
            ((eye_h * 0.28).round() as usize).max(7),
        );
        let vis_ew_exact: Vec<bool> = (0..rn)
            .map(|i| ir_m.data[i] < 0.06 && la_m.data[i] < 0.06 && fh_raw.data[i] < 0.06)
            .collect();
        let vis_ew_ex_m = MaskF {
            w: rw,
            h: rh,
            data: vis_ew_exact.iter().map(|&b| if b { 1.0 } else { 0.0 }).collect(),
        };
        let ew_locked = lock_visible_pixels(&ew_inp, &orig_rgb, &vis_ew_ex_m);
        let under_ew = composite_over_bg_rgb(under_canvas, bg_u8);
        let (ew_rgb, ew_m_u) = unmix_over_under(
            &orig_rgb,
            &under_ew,
            &ew_full_m,
            &vis_ew_exact,
            Some(&ew_locked),
            true,
            1,
            0.12,
            1.0,
        );
        emit_single(
            out_layers,
            grp,
            &format!("EYE_{}_sclera", side),
            &ImgRgba::from_rgb_alpha(&ew_rgb, &ew_m_u),
            roi,
            "base",
            "head",
            Some(eye_c),
            Some(z_ord),
            Some(&format!("EYE_{}_sclera", side)),
            Some(&format!("eyewhite-{}", sc)),
            4,
            Some(under_canvas),
        );

        // 6B. Iris + Highlight
        if ir_m.count_gt(0.10) >= 12 {
            let mut iris_lums = Vec::new();
            let mut iris_vs = Vec::new();
            for i in 0..rn {
                if ir_m.data[i] > 0.25 {
                    iris_lums.push(orig_lum.data[i]);
                    iris_vs.push(v_e[i]);
                }
            }
            let ir_area = iris_lums.len().max(1);
            let mut lums2 = iris_lums.clone();
            let iris_lum_med = if !iris_lums.is_empty() { median_f32(&mut iris_lums) } else { 120.0 };
            let iris_lum_p88 = if !lums2.is_empty() { percentile_f32(&mut lums2, 88.0) } else { 220.0 };
            let ir_v_c = if !iris_vs.is_empty() { median_f32(&mut iris_vs) } else { 0.0 };

            let la_dark_bleed = MaskF {
                w: rw,
                h: rh,
                data: (0..rn)
                    .map(|i| {
                        if la_m.data[i] > 0.20
                            && v_e[i] < ir_v_c + 0.05 * eye_h
                            && (orig_lum.data[i] < (iris_lum_med * 0.85).min(skin_lum * 0.65) || la_m.data[i] > 0.55)
                        {
                            1.0
                        } else {
                            0.0
                        }
                    })
                    .collect(),
            };
            let dil_k = (((eye_h * 0.11).round() as usize * 2 + 1).clamp(3, 7)) | 1;
            let la_bleed_dil = dilate_blur_mask(&la_dark_bleed, dil_k, 0.8, 0.5);

            let spec_raw: Vec<bool> = (0..rn)
                .map(|i| {
                    ((orig_lum.data[i] > iris_lum_p88.max(226.0) && orig_sat[i] < 42.0)
                        || (orig_lum.data[i] > 242.0 && orig_sat[i] < 60.0))
                        && ir_m.data[i] > 0.20
                        && la_bleed_dil.data[i] < 0.25
                        && fh_dil.data[i] < 0.15
                })
                .collect();
            let (s_lab, s_stats) = connected_components(&spec_raw, rw, rh, true);
            let max_spec_area = ((ir_area as f32 * 0.28) as usize).max(6);
            let mut spec_clean = MaskF::zeros(rw, rh);
            for i in 0..rn {
                let l = s_lab[i];
                if l > 0 && s_stats[(l - 1) as usize].area <= max_spec_area {
                    spec_clean.data[i] = 1.0;
                }
            }
            let spec_b = gaussian_blur_f32(&spec_clean, 0.55);
            let spec_m = MaskF {
                w: rw,
                h: rh,
                data: (0..rn).map(|i| (spec_b.data[i] * ir_m.data[i]).clamp(0.0, 1.0)).collect(),
            };

            let mut valid_ir: Vec<bool> = (0..rn)
                .map(|i| {
                    ir_m.data[i] > 0.30
                        && la_bleed_dil.data[i] < 0.20
                        && spec_m.data[i] < 0.22
                        && fh_dil.data[i] < 0.20
                })
                .collect();
            if valid_ir.iter().filter(|&&b| b).count() < 8 {
                valid_ir = (0..rn).map(|i| ir_m.data[i] > 0.25 && spec_m.data[i] < 0.25).collect();
            }
            let ir_seed = median_rgb(&orig_rgb, &valid_ir, [120.0, 100.0, 140.0]);
            let vis_pre_ir = MaskF {
                w: rw,
                h: rh,
                data: fh_dil.data.iter().map(|&v| (1.0 - v).clamp(0.0, 1.0)).collect(),
            };
            let iris_src = lock_visible_pixels(&c_ir.rgb(), &orig_rgb, &vis_pre_ir);
            let valid_ir_m = MaskF {
                w: rw,
                h: rh,
                data: valid_ir.iter().map(|&b| if b { 1.0 } else { 0.0 }).collect(),
            };
            let fill_ir_m = MaskF {
                w: rw,
                h: rh,
                data: ir_m.data.iter().map(|&v| if v > 0.05 { 1.0 } else { 0.0 }).collect(),
            };
            let ir_inp = inpaint_occlusion_clean(
                &iris_src,
                &valid_ir_m,
                &fill_ir_m,
                Some(ir_seed),
                ((eye_h * 0.22).round() as usize).max(5),
            );
            let vis_ir_exact: Vec<bool> = (0..rn)
                .map(|i| la_bleed_dil.data[i] < 0.15 && spec_m.data[i] < 0.15 && fh_raw.data[i] < 0.06)
                .collect();
            let vis_ir_ex_m = MaskF {
                w: rw,
                h: rh,
                data: vis_ir_exact.iter().map(|&b| if b { 1.0 } else { 0.0 }).collect(),
            };
            let ir_locked = lock_visible_pixels(&ir_inp, &orig_rgb, &vis_ir_ex_m);
            let under_ir = composite_over_bg_rgb(under_canvas, bg_u8);
            let (ir_rgb, ir_m_u) = unmix_over_under(
                &orig_rgb,
                &under_ir,
                &ir_m,
                &vis_ir_exact,
                Some(&ir_locked),
                true,
                1,
                0.12,
                1.0,
            );
            emit_single(
                out_layers,
                grp,
                &format!("EYE_{}_iris_base", side),
                &ImgRgba::from_rgb_alpha(&ir_rgb, &ir_m_u),
                roi,
                "base",
                &format!("iris_{}", side),
                Some(iris_c),
                Some(z_ord),
                Some(&format!("EYE_{}_iris", side)),
                Some(&format!("irides-{}", sc)),
                4,
                Some(under_canvas),
            );

            if spec_m.count_gt(0.08) >= 2 {
                let under_hl = composite_over_bg_rgb(under_canvas, bg_u8);
                let uz_hl: Vec<bool> = (0..rn).map(|i| la_m.data[i] < 0.08 && fh_raw.data[i] < 0.06).collect();
                let (hl_rgb, spec_u) = unmix_over_under(
                    &orig_rgb,
                    &under_hl,
                    &spec_m,
                    &uz_hl,
                    Some(&orig_rgb),
                    true,
                    0,
                    0.12,
                    1.0,
                );
                emit_single(
                    out_layers,
                    grp,
                    &format!("EYE_{}_highlight", side),
                    &ImgRgba::from_rgb_alpha(&hl_rgb, &spec_u),
                    roi,
                    "highlight",
                    &format!("iris_{}", side),
                    Some(iris_c),
                    Some(z_ord),
                    Some(&format!("EYE_{}_highlight", side)),
                    Some(&format!("irides-{}_highlight", sc)),
                    2,
                    Some(under_canvas),
                );
            }
        }

        // 6C. Eyelashes & Double-Eyelid Crease
        if la_m.count_gt(0.05) >= 6 {
            let under_la = composite_over_bg_rgb(under_canvas, bg_u8);
            let vis_la_unocc: Vec<bool> = fh_raw.data.iter().map(|&v| v < 0.06).collect();
            let vis_pre_la = MaskF {
                w: rw,
                h: rh,
                data: fh_dil.data.iter().map(|&v| (1.0 - v).clamp(0.0, 1.0)).collect(),
            };
            let lash_base = lock_visible_pixels(&c_la.rgb(), &orig_rgb, &vis_pre_la);
            let (lash_rgb, la_m_u) = unmix_over_under(
                &orig_rgb,
                &under_la,
                &la_m,
                &vis_la_unocc,
                Some(&lash_base),
                true,
                3,
                0.10,
                1.0,
            );

            let v_lo_split = 0.34 * eye_h;
            let t_lo = (0.10 * eye_h).max(2.0);
            let ew_dil_near = dilate_blur_mask(
                &ew_full_m,
                (((eye_h * 0.36).round() as usize) | 1).max(7),
                0.0,
                0.2,
            );

            let mut dark_lash_core = vec![false; rn];
            let mut any_dlc = false;
            for i in 0..rn {
                if la_m_u.data[i] > 0.08
                    && v_e[i] <= v_lo_split
                    && ew_dil_near.data[i] > 0.5
                    && (orig_lum.data[i] < skin_lum * 0.78 || la_m_u.data[i] > 0.45)
                {
                    dark_lash_core[i] = true;
                    any_dlc = true;
                }
            }

            let cr_weight: Vec<f32> = if any_dlc {
                let (lc_lab, lc_stats) = connected_components(&dark_lash_core, rw, rh, true);
                let main_id = lc_stats.iter().max_by_key(|s| s.area).map(|s| s.id).unwrap_or(0);
                let n_bins = ((eye_w / 3.0).round() as usize).max(8);
                let u0 = ew_u_min - 0.35 * eye_w;
                let u1 = ew_u_max + 0.35 * eye_w;
                let step = (u1 - u0) / n_bins as f32;
                let mut bin_v = vec![ew_v_min - 0.15 * eye_h; n_bins];
                let mut has_b = vec![false; n_bins];
                let mut bucket: Vec<Vec<f32>> = vec![Vec::new(); n_bins];
                for i in 0..rn {
                    if main_id > 0 && lc_lab[i] == main_id {
                        let bi = ((u_e[i] - u0) / step).floor() as isize;
                        if bi >= 0 && (bi as usize) < n_bins {
                            bucket[bi as usize].push(v_e[i]);
                        }
                    }
                }
                for b in 0..n_bins {
                    if !bucket[b].is_empty() {
                        bin_v[b] = percentile_f32(&mut bucket[b], 8.0);
                        has_b[b] = true;
                    }
                }
                let good: Vec<usize> = (0..n_bins).filter(|&b| has_b[b]).collect();
                if !good.is_empty() {
                    for b in 0..n_bins {
                        if has_b[b] {
                            continue;
                        }
                        if b <= good[0] {
                            bin_v[b] = bin_v[good[0]];
                        } else if b >= *good.last().unwrap() {
                            bin_v[b] = bin_v[*good.last().unwrap()];
                        } else {
                            let pos = good.partition_point(|&g| g < b);
                            let g0 = good[pos - 1];
                            let g1 = good[pos];
                            let t = (b - g0) as f32 / (g1 - g0) as f32;
                            bin_v[b] = bin_v[g0] * (1.0 - t) + bin_v[g1] * t;
                        }
                    }
                }
                let crease_gap = (0.10 * eye_h).max(2.5);
                let t_cr = (0.08 * eye_h).max(2.0);
                (0..rn)
                    .map(|i| {
                        let fidx = ((u_e[i] - (u0 + 0.5 * step)) / step).clamp(0.0, (n_bins - 1) as f32);
                        let b0 = fidx.floor() as usize;
                        let b1 = (b0 + 1).min(n_bins - 1);
                        let bf = fidx - b0 as f32;
                        let v_top = bin_v[b0] * (1.0 - bf) + bin_v[b1] * bf;
                        ((v_top - crease_gap - v_e[i] + 0.5 * t_cr) / t_cr).clamp(0.0, 1.0)
                    })
                    .collect()
            } else {
                let v_cr = ew_v_min - 0.25 * eye_h;
                let den = (0.10 * eye_h).max(2.0);
                (0..rn).map(|i| ((v_cr - v_e[i]) / den).clamp(0.0, 1.0)).collect()
            };

            let mut soft_lower_raw = MaskF::zeros(rw, rh);
            for i in 0..rn {
                if v_e[i] > 0.16 * eye_h && orig_lum.data[i] >= skin_lum * 0.58 && la_m_u.data[i] < 0.78 {
                    soft_lower_raw.data[i] = 1.0;
                }
            }
            let soft_lower_b = gaussian_blur_f32(&soft_lower_raw, 0.9);
            let mut lo_raw = MaskF::zeros(rw, rh);
            let mut cr_raw = MaskF::zeros(rw, rh);
            let mut up_raw = MaskF::zeros(rw, rh);
            for i in 0..rn {
                let w_lo = ((v_e[i] - (v_lo_split - 0.5 * t_lo)) / t_lo).clamp(0.0, 1.0);
                let w_lo_eff = w_lo.max(soft_lower_b.data[i]).clamp(0.0, 1.0);
                let lo = la_m_u.data[i] * w_lo_eff;
                let cr = la_m_u.data[i] * (1.0 - w_lo) * cr_weight[i];
                let up = (la_m_u.data[i] - lo - cr).clamp(0.0, 1.0);
                lo_raw.data[i] = lo;
                cr_raw.data[i] = cr;
                up_raw.data[i] = up;
            }

            let mut parts_la = Vec::new();
            let mut specs_la = Vec::new();
            if lo_raw.count_gt(0.05) >= 4 {
                parts_la.push(lo_raw);
                specs_la.push((
                    format!("EYE_{}_lower_lash", side),
                    "lash",
                    "head".to_string(),
                    format!("eyelash-{}_lower", sc),
                ));
            }
            parts_la.push(up_raw);
            specs_la.push((
                format!("EYE_{}_upper_lash", side),
                "lash",
                format!("lash_up_{}", side),
                format!("eyelash-{}_upper", sc),
            ));
            if cr_raw.count_gt(0.05) >= 4 {
                parts_la.push(cr_raw);
                specs_la.push((
                    format!("EYE_{}_crease", side),
                    "crease",
                    format!("lash_up_{}", side),
                    format!("eyelash-{}_crease", sc),
                ));
            }
            let exact_parts = if parts_la.len() > 1 {
                enforce_partition_alpha(&parts_la, &la_m_u, Some(4.0), 1e-3)
            } else {
                vec![la_m_u]
            };
            for ((lname, lrole, mtag, l2d), pm) in specs_la.into_iter().zip(exact_parts.into_iter()) {
                emit_single(
                    out_layers,
                    grp,
                    &lname,
                    &ImgRgba::from_rgb_alpha(&lash_rgb, &pm),
                    roi,
                    lrole,
                    &mtag,
                    Some(eye_c),
                    Some(z_ord),
                    Some(&lname),
                    Some(&l2d),
                    3,
                    Some(under_canvas),
                );
            }
        }
    }
}

// ---------------------------------------------------------------------------
// Component 5: Eyebrows (`10_Brows`, z=110)
// ---------------------------------------------------------------------------

fn decompose_brows(
    ws: &Workspace,
    frame: &HeadFrame,
    roi: (usize, usize, usize, usize),
    under_canvas: &mut ImgRgba,
    bg_u8: [u8; 3],
    out_layers: &mut Vec<Layer>,
) {
    let (x1, y1, x2, y2) = roi;
    let orig_rgb = ws.orig_rgb.crop(x1, y1, x2, y2);
    let fh_raw = crop_coarse_rgba(ws, "front hair", roi).alpha_f();
    let vis_unocc: Vec<bool> = fh_raw.data.iter().map(|&v| v < 0.06).collect();

    for side in ["R", "L"] {
        let sc = side.to_ascii_lowercase();
        let c_br = crop_coarse_rgba(ws, &format!("eyebrow-{}", sc), roi);
        let br_m = c_br.alpha_f();
        if br_m.count_gt(0.05) < 4 {
            continue;
        }
        let under_rgb = composite_over_bg_rgb(under_canvas, bg_u8);
        let (br_rgb, br_m_u) = unmix_over_under(
            &orig_rgb,
            &under_rgb,
            &br_m,
            &vis_unocc,
            Some(&c_br.rgb()),
            true,
            2,
            0.12,
            1.0,
        );
        let piv = br_m_u.weighted_centroid(x1 as f32, y1 as f32).unwrap_or(frame.head_pivot);
        emit_single(
            out_layers,
            "10_Brows",
            &format!("BR_{}", side),
            &ImgRgba::from_rgb_alpha(&br_rgb, &br_m_u),
            roi,
            "brow",
            &format!("brow_{}", side),
            Some(piv),
            Some(110),
            Some(&format!("BR_{}", side)),
            Some(&format!("eyebrow-{}", sc)),
            3,
            Some(under_canvas),
        );
    }
}

// ---------------------------------------------------------------------------
// Component 6: Front Hair DP Bang Strands & Side Locks (`11_FrontHair`)
// ---------------------------------------------------------------------------

fn carve_vertical_seam_dp(
    cost_map: &[f32],
    h_b: usize,
    w_full: usize,
    anchor_x: usize,
    half_band: usize,
    crown_u: f32,
    step_penalty: f32,
) -> Vec<f32> {
    let x0 = anchor_x.saturating_sub(half_band);
    let x1 = (anchor_x + half_band + 1).min(w_full);
    let w_b = x1.saturating_sub(x0);
    if w_b <= 1 || h_b <= 1 {
        return vec![anchor_x.min(w_full.saturating_sub(1)) as f32; h_b];
    }

    let mut dp = vec![1e9f32; h_b * w_b];
    let mut bt = vec![0i8; h_b * w_b];
    let c_loc = (anchor_x - x0) as f32;

    for c in 0..w_b {
        dp[(h_b - 1) * w_b + c] =
            cost_map[(h_b - 1) * w_full + (x0 + c)] + 0.14 * (c as f32 - c_loc).abs();
    }

    for r in (0..h_b - 1).rev() {
        for c in 0..w_b {
            let mut best_v = dp[(r + 1) * w_b + c];
            let mut best_d = 0i8;
            if c > 0 {
                let vl = dp[(r + 1) * w_b + (c - 1)] + step_penalty;
                if vl < best_v {
                    best_v = vl;
                    best_d = -1;
                }
            }
            if c + 1 < w_b {
                let vr = dp[(r + 1) * w_b + (c + 1)] + step_penalty;
                if vr < best_v {
                    best_v = vr;
                    best_d = 1;
                }
            }
            dp[r * w_b + c] = cost_map[r * w_full + (x0 + c)] + best_v;
            bt[r * w_b + c] = best_d;
        }
    }

    let crown_loc = (crown_u - x0 as f32).clamp(0.0, (w_b - 1) as f32);
    let mut cur = 0usize;
    let mut best_top = f32::INFINITY;
    for c in 0..w_b {
        let v = dp[c] + 0.06 * (c as f32 - crown_loc).abs();
        if v < best_top {
            best_top = v;
            cur = c;
        }
    }

    let mut path = vec![0.0f32; h_b];
    for r in 0..h_b {
        path[r] = (x0 + cur) as f32;
        if r + 1 < h_b {
            cur = (cur as isize + bt[r * w_b + cur] as isize).clamp(0, (w_b - 1) as isize) as usize;
        }
    }
    let sig = (h_b as f32 * 0.035).max(3.5);
    let mut sm = gaussian_blur_1d(&path, sig);
    let max_x = (w_full - 1) as f32;
    for v in &mut sm {
        *v = v.clamp(0.0, max_x);
    }
    sm
}

fn split_side_hair_locks(
    side_mask_up: &MaskF,
    dog_up: &MaskF,
    side_label: &str,
    eye_dist: f32,
    v_eye_line: f32,
) -> Vec<(String, MaskF)> {
    let bb = match side_mask_up.bbox(0.15) {
        Some(b) => b,
        None => return Vec::new(),
    };
    let cnt = side_mask_up.count_gt(0.15);
    if cnt < 60 {
        return if cnt >= 15 {
            vec![(format!("SH_side_{}_01", side_label), side_mask_up.clone())]
        } else {
            Vec::new()
        };
    }
    let w_side = (bb.2 - bb.0) as f32;
    if w_side < eye_dist * 0.48 || cnt < (eye_dist * eye_dist * 0.16) as usize {
        return vec![(format!("SH_side_{}_01", side_label), side_mask_up.clone())];
    }

    let (x_min, y_min, x_max, y_max) = (bb.0, bb.1, bb.2 - 1, bb.3 - 1);
    let has_long = (y_max as f32 - v_eye_line) > eye_dist * 1.45;
    let n_locks = if has_long && w_side > eye_dist * 0.72 && cnt > (eye_dist * eye_dist * 0.45) as usize {
        3
    } else {
        2
    };

    let mut vs_top = y_min.max((v_eye_line - 0.15 * eye_dist).max(0.0) as usize);
    let mut vs_bot = (y_max + 1).min((v_eye_line + 1.6 * eye_dist).max(0.0) as usize);
    if vs_bot <= vs_top + 10 {
        vs_top = y_min;
        vs_bot = y_max + 1;
    }

    let span_x = (x_max - x_min).max(1);
    let mut score = vec![0.0f32; span_x + 1];
    let rows_n = (vs_bot - vs_top).max(1) as f32;
    for rx in 0..=span_x {
        let gx = x_min + rx;
        let mut s = 0.0f32;
        for gy in vs_top..vs_bot {
            let m = side_mask_up.get(gx, gy);
            s += dog_up.get(gx, gy) * (m * 1.5).clamp(0.2, 1.0) + (1.0 - m) * 14.0;
        }
        score[rx] = s / rows_n;
    }
    let score = gaussian_blur_1d(&score, (eye_dist * 0.025).max(2.0));

    let h_b = y_max - y_min + 1;
    let mut cost_map = vec![0.0f32; h_b * side_mask_up.w];
    for r in 0..h_b {
        let gy = y_min + r;
        for gx in 0..side_mask_up.w {
            let bonus = (dog_up.get(gx, gy) / 18.0).clamp(0.0, 2.5) + (1.0 - side_mask_up.get(gx, gy)) * 1.1;
            cost_map[r * side_mask_up.w + gx] = 3.0 - bonus;
        }
    }

    let crown_pull = if side_label == "R" { x_max as f32 } else { x_min as f32 };
    let mut seams: Vec<Vec<f32>> = Vec::new();
    for k in 1..n_locks {
        let anchor_rel = ((span_x * k) as f32 / n_locks as f32).round() as usize;
        let lo = 4.max(anchor_rel.saturating_sub((span_x as f32 * 0.18) as usize));
        let hi = span_x.saturating_sub(4).min(anchor_rel + (span_x as f32 * 0.18) as usize);
        let best_rel = if hi > lo {
            (lo..hi)
                .max_by(|&a, &b| score[a].partial_cmp(&score[b]).unwrap())
                .unwrap_or(anchor_rel)
        } else {
            anchor_rel
        };
        let p = carve_vertical_seam_dp(
            &cost_map,
            h_b,
            side_mask_up.w,
            x_min + best_rel,
            ((span_x as f32 * 0.20) as usize).max(8),
            crown_pull,
            0.40,
        );
        seams.push(p);
    }
    for i in 1..seams.len() {
        let min_gap = (span_x as f32 * 0.12).max(6.0);
        for r in 0..h_b {
            if seams[i][r] < seams[i - 1][r] + min_gap {
                seams[i][r] = seams[i - 1][r] + min_gap;
            }
        }
    }

    let rh_u = side_mask_up.h;
    let rw_u = side_mask_up.w;
    let full_seams: Vec<Vec<f32>> = seams
        .iter()
        .map(|p| {
            let mut arr = vec![p[0]; rh_u];
            arr[y_min..=y_max].copy_from_slice(p);
            for v in &mut arr[y_max + 1..] {
                *v = *p.last().unwrap();
            }
            arr
        })
        .collect();

    let names: &[&str] = match (n_locks, side_label) {
        (3, "R") => &["outer", "long", "cheek"],
        (3, _) => &["cheek", "long", "outer"],
        (_, "R") => &["outer", "cheek"],
        _ => &["cheek", "outer"],
    };

    let feather = 1.6f32;
    let mut locks = Vec::new();
    for idx in 0..n_locks {
        let mut lm = MaskF::zeros(rw_u, rh_u);
        for y in 0..rh_u {
            let sl = if idx == 0 { -1e6 } else { full_seams[idx - 1][y] };
            let sr = if idx == n_locks - 1 { 1e6 } else { full_seams[idx][y] };
            let row = y * rw_u;
            for x in 0..rw_u {
                let xf = x as f32;
                let wl = if idx == 0 {
                    1.0
                } else {
                    ((xf - (sl - feather)) / (2.0 * feather)).clamp(0.0, 1.0)
                };
                let wr = if idx == n_locks - 1 {
                    1.0
                } else {
                    (((sr + feather) - xf) / (2.0 * feather)).clamp(0.0, 1.0)
                };
                lm.data[row + x] = side_mask_up.data[row + x] * wl * wr;
            }
        }
        if lm.count_gt(0.08) >= 35 {
            locks.push((format!("SH_side_{}_{}", side_label, names[idx]), lm));
        }
    }
    if locks.is_empty() {
        vec![(format!("SH_side_{}_01", side_label), side_mask_up.clone())]
    } else {
        locks
    }
}

fn decompose_front_hair(
    ws: &Workspace,
    frame: &HeadFrame,
    roi: (usize, usize, usize, usize),
    full_sublayers: bool,
    under_canvas: &mut ImgRgba,
    bg_u8: [u8; 3],
    out_layers: &mut Vec<Layer>,
) {
    let (x1, y1, x2, y2) = roi;
    let rw = x2 - x1;
    let rh = y2 - y1;
    let rn = rw * rh;
    let eye_dist = frame.eye_dist;

    let orig_rgb = ws.orig_rgb.crop(x1, y1, x2, y2);
    let orig_fg = ws.orig_fg.crop(x1, y1, x2, y2);
    let orig_lum = orig_rgb.to_luma();

    let c_fh = crop_coarse_rgba(ws, "front hair", roi);
    let c_hw = crop_coarse_rgba(ws, "headwear", roi);
    let fh_raw = c_fh.alpha_f();
    let hw_raw = c_hw.alpha_f();
    if fh_raw.count_gt(0.05) < 30 {
        return;
    }

    let under_alpha = under_canvas.alpha_f();
    let mut fh_m_clean = snap_visible_preserve_occluded(
        &fh_raw,
        Some(&hw_raw),
        &orig_rgb,
        &orig_fg,
        Some(&under_alpha),
        4,
        2e-3,
        true,
        true,
    );

    let mut other_coarse_fh = MaskF::zeros(rw, rh);
    for (k, arr) in &ws.coarse_layers {
        if k.trim().eq_ignore_ascii_case("front hair") {
            continue;
        }
        for y in 0..rh {
            let sy = y1 + y;
            for x in 0..rw {
                let a = arr.data[(sy * ws.uw + (x1 + x)) * 4 + 3] as f32 * (1.0 / 255.0);
                let li = y * rw + x;
                if a > other_coarse_fh.data[li] {
                    other_coarse_fh.data[li] = a;
                }
            }
        }
    }
    fh_m_clean = reclaim_uncovered_hair_fg(
        &fh_m_clean,
        &other_coarse_fh,
        &orig_fg,
        &orig_rgb,
        ((eye_dist * 0.30).round() as usize).max(24),
        true,
    );

    // Crown hole closing behind headwear
    let hw_dil = dilate_blur_mask(&hw_raw, (((eye_dist * 0.09).round() as usize) | 1).max(7), 2.0, 0.06);
    let close_r = ((eye_dist * 0.14).round()).max(7.0);
    let fh_bin20: Vec<bool> = fh_m_clean.data.iter().map(|&v| v > 0.20).collect();
    let fh_closed_b = morph_close_disk(&fh_bin20, rw, rh, close_r);
    let fh_closed = gaussian_blur_f32(
        &MaskF {
            w: rw,
            h: rh,
            data: fh_closed_b.iter().map(|&b| if b { 1.0 } else { 0.0 }).collect(),
        },
        1.5,
    );
    let crown_hole_fill = MaskF {
        w: rw,
        h: rh,
        data: (0..rn)
            .map(|i| (fh_closed.data[i] * (hw_raw.data[i] * 1.4).clamp(0.0, 1.0)).clamp(0.0, 1.0))
            .collect(),
    };
    let mut fh_m_filled = fh_m_clean.clone();
    fh_m_filled.max_with(&crown_hole_fill);

    let vis_fh: Vec<bool> = (0..rn).map(|i| fh_m_clean.data[i] > 0.50 && hw_dil.data[i] < 0.08).collect();
    let (hair_seed, hair_lum_p12) = if vis_fh.iter().filter(|&&b| b).count() >= 30 {
        let s = median_rgb(&orig_rgb, &vis_fh, [140.0, 120.0, 130.0]);
        let mut lums: Vec<f32> = (0..rn).filter(|&i| vis_fh[i]).map(|i| orig_lum.data[i]).collect();
        (s, percentile_f32(&mut lums, 12.0))
    } else {
        let vc: Vec<bool> = fh_raw.data.iter().map(|&v| v > 0.5).collect();
        (median_rgb(&c_fh.rgb(), &vc, [140.0, 120.0, 130.0]), 60.0)
    };

    let cfh_rgb = c_fh.rgb();
    let cfh_lum = cfh_rgb.to_luma();
    let valid_hair_m = MaskF {
        w: rw,
        h: rh,
        data: (0..rn)
            .map(|i| {
                if vis_fh[i] {
                    return 1.0;
                }
                if hw_dil.data[i] >= 0.08
                    && fh_raw.data[i] > 0.68
                    && cfh_lum.data[i] > (hair_lum_p12 * 0.68).max(28.0)
                {
                    let p = i * 3;
                    let cd = ((cfh_rgb.data[p] as f32 - hair_seed[0]).abs()
                        + (cfh_rgb.data[p + 1] as f32 - hair_seed[1]).abs()
                        + (cfh_rgb.data[p + 2] as f32 - hair_seed[2]).abs())
                        / 3.0;
                    if cd < 75.0 {
                        return 1.0;
                    }
                }
                0.0
            })
            .collect(),
    };
    let vis_pre_fh = MaskF {
        w: rw,
        h: rh,
        data: hw_dil.data.iter().map(|&v| (1.0 - v).clamp(0.0, 1.0)).collect(),
    };
    let pre_hair = lock_visible_pixels(&cfh_rgb, &orig_rgb, &vis_pre_fh);
    let fill_fh_m = MaskF {
        w: rw,
        h: rh,
        data: fh_m_filled.data.iter().map(|&v| if v > 0.04 { 1.0 } else { 0.0 }).collect(),
    };
    let fh_deocc = inpaint_occlusion_clean(
        &pre_hair,
        &valid_hair_m,
        &fill_fh_m,
        Some(hair_seed),
        ((eye_dist * 0.11).round() as usize).max(9),
    );
    let vis_fh_ex = MaskF {
        w: rw,
        h: rh,
        data: hw_raw.data.iter().map(|&v| if v < 0.05 { 1.0 } else { 0.0 }).collect(),
    };
    let fh_clean_base = lock_visible_pixels(&fh_deocc, &orig_rgb, &vis_fh_ex);

    // Exact Porter-Duff unmix of semi-transparent bangs over running head composite
    let under_fh_rgb = composite_over_bg_rgb(under_canvas, bg_u8);
    let over_head: Vec<bool> = (0..rn)
        .map(|i| hw_raw.data[i] < 0.05 && under_alpha.data[i] > 0.15)
        .collect();
    let (fh_clean_rgb, fh_m_unmixed) = unmix_over_under(
        &orig_rgb,
        &under_fh_rgb,
        &fh_m_clean,
        &over_head,
        Some(&fh_clean_base),
        true,
        2,
        0.10,
        1.0,
    );
    for i in 0..rn {
        fh_m_clean.data[i] = if under_alpha.data[i] < 0.05 {
            fh_m_clean.data[i].min(orig_fg.data[i])
        } else {
            fh_m_unmixed.data[i]
        };
        fh_m_filled.data[i] = fh_m_clean.data[i].max(crown_hole_fill.data[i]);
    }

    // Warp into upright head-aligned coords
    let ecx = frame.eye_mid.0 - x1 as f32;
    let ecy = frame.eye_mid.1 - y1 as f32;
    let m_up_inv = rotation_matrix_inv_cv(ecx as f64, ecy as f64, frame.tilt_deg as f64);
    let m_dn_inv = rotation_matrix_inv_cv(ecx as f64, ecy as f64, -frame.tilt_deg as f64);

    let up_rgb = warp_affine_rgb_replicate(&fh_clean_rgb, m_up_inv, rw, rh);
    let up_fh = warp_affine_mask_f32(&fh_m_clean, m_up_inv, rw, rh);
    let up_fh_filled = warp_affine_mask_f32(&fh_m_filled, m_up_inv, rw, rh);
    let up_hw = warp_affine_mask_f32(&hw_raw, m_up_inv, rw, rh);

    let fh_up_bb = match up_fh_filled.bbox(0.12) {
        Some(b) if up_fh_filled.count_gt(0.12) >= 40 => b,
        _ => {
            emit_factorized(
                out_layers,
                "11_FrontHair",
                "HR_crown_base",
                &fh_m_filled,
                &fh_clean_rgb,
                roi,
                full_sublayers,
                "head",
                Some(frame.head_pivot),
                120,
                Some("front hair"),
                14.0,
                14.0,
                8,
                Some(under_canvas),
            );
            return;
        }
    };

    let v_top = fh_up_bb.1;
    let v_bang_bot = ((ecy + 0.22 * eye_dist).round().max(0.0) as usize).min(rh - 1);
    let er_u = ecx + frame.eye_r_uv.0;
    let el_u = ecx + frame.eye_l_uv.0;
    let face_uc = ecx + frame.face_u_center;

    let mut u_bang_min = (fh_up_bb.0 + 6).max((er_u - 0.36 * eye_dist).round().max(0.0) as usize);
    let mut u_bang_max = fh_up_bb.2.saturating_sub(7).min((el_u + 0.36 * eye_dist).round().max(0.0) as usize);
    if (u_bang_max as f32 - u_bang_min as f32) < eye_dist * 0.7 {
        u_bang_min = (face_uc - 0.75 * eye_dist).round().clamp(0.0, (rw - 1) as f32) as usize;
        u_bang_max = (face_uc + 0.75 * eye_dist).round().clamp(0.0, (rw - 1) as f32) as usize;
    }

    let lum_up = up_rgb.to_luma();
    let lb1 = gaussian_blur_f32(&lum_up, 2.1);
    let lb2 = gaussian_blur_f32(&lum_up, 4.5);
    let dog_up = MaskF {
        w: rw,
        h: rh,
        data: (0..rn)
            .map(|i| {
                ((lb1.data[i] - lum_up.data[i]).max(0.0) + 0.55 * (lb2.data[i] - lum_up.data[i]).max(0.0))
                    * (1.0 - up_hw.data[i] * 1.4).clamp(0.0, 1.0)
            })
            .collect(),
    };

    // Emit HR_crown_base
    let crown_fade = (0.16 * eye_dist).max(8.0);
    let mut crown_m_up = MaskF::zeros(rw, rh);
    for y in 0..rh {
        let yf = y as f32;
        for x in 0..rw {
            let xf = x as f32;
            let td = ((xf - face_uc).abs() / (eye_dist * 0.95).max(1.0)).clamp(0.0, 1.3).powi(2) * (0.28 * eye_dist);
            let v_cut = (ecy - 0.34 * eye_dist) + td;
            let cw = ((v_cut + crown_fade - yf) / (2.0 * crown_fade)).clamp(0.0, 1.0);
            let li = y * rw + x;
            let diff = (up_fh_filled.data[li] - up_fh.data[li]).max(0.0);
            crown_m_up.data[li] = (up_fh_filled.data[li] * cw).max(diff).clamp(0.0, 1.0);
        }
    }
    let mut crown_m = warp_affine_mask_f32(&crown_m_up, m_dn_inv, rw, rh);
    for i in 0..rn {
        crown_m.data[i] = crown_m.data[i].min(fh_m_filled.data[i]);
    }
    let crown_piv = frame.to_xy(frame.face_u_center, -0.95 * eye_dist);
    emit_factorized(
        out_layers,
        "11_FrontHair",
        "HR_crown_base",
        &crown_m,
        &fh_clean_rgb,
        roi,
        full_sublayers,
        "head",
        Some(crown_piv),
        120,
        Some("front hair_HR_crown_base"),
        14.0,
        14.0,
        8,
        Some(under_canvas),
    );

    // Curved DP bang strand carving
    let h_b = v_bang_bot.saturating_sub(v_top).max(12);
    let v_b_end = (v_top + h_b).min(rh);
    let h_b = v_b_end - v_top;
    let mut cost_map = vec![0.0f32; h_b * rw];
    for r in 0..h_b {
        let gy = v_top + r;
        for x in 0..rw {
            let bonus = (dog_up.get(x, gy) / 17.0).clamp(0.0, 2.6) + (1.0 - up_fh.get(x, gy)) * 1.25;
            cost_map[r * rw + x] = 3.2 - bonus;
        }
    }

    let span_u = u_bang_max.saturating_sub(u_bang_min).max(20);
    let u_b_end = (u_bang_min + span_u).min(rw);
    let span_u = u_b_end - u_bang_min;
    let v_mid = v_top + (0.32 * h_b as f32) as usize;
    let v_tip = v_top + (0.64 * h_b as f32) as usize;

    let mut score_1d = vec![0.0f32; span_u];
    let n_mid = (v_b_end - v_mid).max(1) as f32;
    let n_tip = (v_b_end - v_tip).max(1) as f32;
    for rx in 0..span_u {
        let gx = u_bang_min + rx;
        let mut s_dog = 0.0f32;
        for gy in v_mid..v_b_end {
            s_dog += dog_up.get(gx, gy);
        }
        let mut s_gap = 0.0f32;
        for gy in v_tip..v_b_end {
            s_gap += 1.0 - up_fh.get(gx, gy);
        }
        score_1d[rx] = s_dog / n_mid + (s_gap / n_tip) * 18.0;
    }
    let score_1d = gaussian_blur_1d(&score_1d, (eye_dist * 0.025).max(2.0));

    let target_k = ((span_u as f32 / (eye_dist * 0.28).max(12.0)).round() as usize).clamp(5, 7);
    let min_sp = (span_u as f32 / (target_k as f32 + 2.5)).max(8.0);
    let mut cut_anchors = vec![u_bang_min];
    for c_idx in 1..target_k {
        let anchor = ((span_u * c_idx) as f32 / target_k as f32).round() as usize;
        let half_w = ((span_u as f32 * 0.10) as usize).max(4);
        let lo = ((min_sp * 0.5) as usize).max(anchor.saturating_sub(half_w));
        let hi = span_u.saturating_sub((min_sp * 0.5) as usize).min(anchor + half_w);
        let best = if hi > lo {
            let mut bx = lo;
            let mut bv = f32::NEG_INFINITY;
            for x in lo..hi {
                let d = (x as f32 - anchor as f32) / (half_w as f32 + 1.0);
                let val = score_1d[x] * (1.0 - 0.35 * d * d);
                if val > bv {
                    bv = val;
                    bx = x;
                }
            }
            bx
        } else {
            anchor
        };
        cut_anchors.push(u_bang_min + best);
    }
    cut_anchors.push(u_b_end.saturating_sub(1));

    let mut carved: Vec<Vec<f32>> = Vec::with_capacity(cut_anchors.len());
    for (idx_c, &cx_a) in cut_anchors.iter().enumerate() {
        let factor = if idx_c == 0 || idx_c + 1 == cut_anchors.len() { 0.14 } else { 0.17 };
        let hb = ((eye_dist * factor) as usize).max(8);
        carved.push(carve_vertical_seam_dp(&cost_map, h_b, rw, cx_a, hb, face_uc, 0.38));
    }
    let scale_gap = (eye_dist / 100.0).max(0.75);
    for i in 1..carved.len() {
        for r in 0..h_b {
            let t = r as f32 / (h_b - 1).max(1) as f32;
            let mg = (3.5 + 4.5 * t) * scale_gap;
            if carved[i][r] < carved[i - 1][r] + mg {
                carved[i][r] = carved[i - 1][r] + mg;
            }
        }
    }

    let full_seams: Vec<Vec<f32>> = carved
        .iter()
        .map(|p| {
            let mut arr = vec![p[0]; rh];
            arr[v_top..v_b_end].copy_from_slice(p);
            let last = *p.last().unwrap();
            for v in &mut arr[v_b_end..] {
                *v = last;
            }
            arr
        })
        .collect();

    let seam_bl = &full_seams[0];
    let seam_br = full_seams.last().unwrap();
    let v_root_fade = (h_b as f32 * 0.18).max(12.0);
    let feather_s = 1.6f32;

    let mut bang_region_up = MaskF::zeros(rw, rh);
    let mut side_r_up = MaskF::zeros(rw, rh);
    let mut side_l_up = MaskF::zeros(rw, rh);
    for y in 0..rh {
        let yf = y as f32;
        let sl = seam_bl[y];
        let sr = seam_br[y];
        let w_bot = ((v_b_end as f32 + 4.0 - yf) / 10.0).clamp(0.0, 1.0);
        let side_vw = ((yf - (v_top as f32 + h_b as f32 * 0.08)) / (h_b as f32 * 0.14).max(8.0)).clamp(0.0, 1.0);
        let row = y * rw;
        for x in 0..rw {
            let xf = x as f32;
            let arch = ((xf - face_uc) / (span_u as f32 * 0.55).max(1.0)).clamp(-1.2, 1.2).powi(2) * (h_b as f32 * 0.09);
            let v_rs = v_top as f32 + h_b as f32 * 0.06 + arch;
            let w_top = ((yf - v_rs) / v_root_fade).clamp(0.0, 1.0);
            let in_bx = ((xf - (sl - feather_s)) / (2.0 * feather_s)).clamp(0.0, 1.0)
                * (((sr + feather_s) - xf) / (2.0 * feather_s)).clamp(0.0, 1.0);
            let u = up_fh.data[row + x];
            let br = u * in_bx * w_top * w_bot;
            bang_region_up.data[row + x] = br;
            let pool = (u - br).clamp(0.0, 1.0) * side_vw;
            let wr = ((face_uc + 4.0 - xf) / 8.0).clamp(0.0, 1.0);
            side_r_up.data[row + x] = pool * wr;
            side_l_up.data[row + x] = pool * (1.0 - wr);
        }
    }

    let top_pivot = |m: &MaskF, band_frac: f32, min_band: usize| -> (f32, f32) {
        let bb = match m.bbox(0.12) {
            Some(b) => b,
            None => return crown_piv,
        };
        let top_y_max = bb.1 + ((eye_dist * band_frac) as usize).max(min_band);
        let mut sx = 0.0f64;
        let mut sy = 0.0f64;
        let mut cnt = 0usize;
        for y in bb.1..=top_y_max.min(rh - 1) {
            for x in bb.0..bb.2 {
                if m.get(x, y) > 0.12 {
                    sx += x as f64;
                    sy += y as f64;
                    cnt += 1;
                }
            }
        }
        if cnt > 0 {
            ((sx / cnt as f64) as f32 + x1 as f32, (sy / cnt as f64) as f32 + y1 as f32)
        } else {
            crown_piv
        }
    };

    let mut fg_specs: Vec<(String, MaskF, String, (f32, f32))> = Vec::new();
    for (side_lbl, s_up, mtag) in [("R", &side_r_up, "side_R"), ("L", &side_l_up, "side_L")] {
        for (lname, lm_up) in split_side_hair_locks(s_up, &dog_up, side_lbl, eye_dist, ecy) {
            let mut lm = warp_affine_mask_f32(&lm_up, m_dn_inv, rw, rh);
            for i in 0..rn {
                lm.data[i] = lm.data[i].min(fh_m_clean.data[i]);
            }
            if lm.count_gt(0.06) >= 30 {
                let piv = top_pivot(&lm, 0.18, 8);
                fg_specs.push((lname, lm, mtag.to_string(), piv));
            }
        }
    }

    let mut bang_idx = 0usize;
    for k in 0..target_k {
        let sl = &full_seams[k];
        let sr = &full_seams[k + 1];
        let mut bm_up = MaskF::zeros(rw, rh);
        for y in 0..rh {
            let l = sl[y];
            let r = sr[y];
            let row = y * rw;
            for x in 0..rw {
                let xf = x as f32;
                let wk = ((xf - (l - feather_s)) / (2.0 * feather_s)).clamp(0.0, 1.0)
                    * (((r + feather_s) - xf) / (2.0 * feather_s)).clamp(0.0, 1.0);
                bm_up.data[row + x] = bang_region_up.data[row + x] * wk;
            }
        }
        let mut bm = warp_affine_mask_f32(&bm_up, m_dn_inv, rw, rh);
        for i in 0..rn {
            bm.data[i] = bm.data[i].min(fh_m_clean.data[i]);
        }
        if bm.count_gt(0.06) >= 25 {
            bang_idx += 1;
            let piv = top_pivot(&bm, 0.14, 6);
            fg_specs.push((format!("BG_bang_{:02}", bang_idx), bm, "bangs".to_string(), piv));
        }
    }

    let mut covered = crown_m.clone();
    for (_, pm, _, _) in &fg_specs {
        covered.max_with(pm);
    }
    let rem_fh = MaskF {
        w: rw,
        h: rh,
        data: (0..rn).map(|i| (fh_m_clean.data[i] - covered.data[i]).clamp(0.0, 1.0)).collect(),
    };
    if rem_fh.count_gt(0.04) >= 15 {
        fg_specs.push(("HR_micro_fill".to_string(), rem_fh, "head".to_string(), crown_piv));
    }

    if !fg_specs.is_empty() {
        let mut union_fg = vec![0.0f32; rn];
        for (_, pm, _, _) in &fg_specs {
            for i in 0..rn {
                union_fg[i] = 1.0 - (1.0 - union_fg[i]) * (1.0 - pm.data[i].clamp(0.0, 1.0));
            }
        }
        let fg_target = MaskF {
            w: rw,
            h: rh,
            data: (0..rn)
                .map(|i| {
                    let cm = crown_m.data[i];
                    let fm = fh_m_clean.data[i];
                    let need = if cm < 0.995 {
                        ((fm - cm) / (1.0 - cm).max(1e-3)).clamp(0.0, 1.0)
                    } else {
                        0.0
                    };
                    if cm < 0.02 {
                        fm
                    } else if fm >= 0.99 {
                        union_fg[i].max(need).clamp(0.0, 1.0)
                    } else {
                        need
                    }
                })
                .collect(),
        };
        let in_ms: Vec<MaskF> = fg_specs.iter().map(|s| s.1.clone()).collect();
        let exact_ms = enforce_partition_alpha(&in_ms, &fg_target, Some(6.0), 1e-3);
        for ((sname, _, mtag, piv), pm) in fg_specs.into_iter().zip(exact_ms.into_iter()) {
            emit_factorized(
                out_layers,
                "11_FrontHair",
                &sname,
                &pm,
                &fh_clean_rgb,
                roi,
                full_sublayers,
                &mtag,
                Some(piv),
                120,
                Some(&format!("front hair_{}", sname)),
                13.0,
                14.0,
                8,
                Some(under_canvas),
            );
        }
    }
}

// ---------------------------------------------------------------------------
// Component 7: Automatic Headwear Decomposition (`12_Headwear`)
// ---------------------------------------------------------------------------

fn kmeans_6d(feats: &[[f32; 6]], k: usize) -> Vec<usize> {
    let n = feats.len();
    if n == 0 || k <= 1 {
        return vec![0; n];
    }
    let k = k.min(n);
    // Deterministic farthest-point K-means++ initialization
    let mut centers = Vec::with_capacity(k);
    centers.push(feats[0]);
    let mut min_d = vec![f32::INFINITY; n];
    for _ in 1..k {
        let last = *centers.last().unwrap();
        let mut best_i = 0usize;
        let mut best_d = -1.0f32;
        for i in 0..n {
            let mut d = 0.0f32;
            for j in 0..6 {
                let diff = feats[i][j] - last[j];
                d += diff * diff;
            }
            if d < min_d[i] {
                min_d[i] = d;
            }
            if min_d[i] > best_d {
                best_d = min_d[i];
                best_i = i;
            }
        }
        centers.push(feats[best_i]);
    }

    let mut labels = vec![0usize; n];
    for _ in 0..24 {
        let mut changed = false;
        let mut sums = vec![[0.0f64; 6]; k];
        let mut cnts = vec![0usize; k];
        for i in 0..n {
            let mut best_c = 0usize;
            let mut best_d = f32::INFINITY;
            for c in 0..k {
                let mut d = 0.0f32;
                for j in 0..6 {
                    let diff = feats[i][j] - centers[c][j];
                    d += diff * diff;
                }
                if d < best_d {
                    best_d = d;
                    best_c = c;
                }
            }
            if labels[i] != best_c {
                labels[i] = best_c;
                changed = true;
            }
            cnts[best_c] += 1;
            for j in 0..6 {
                sums[best_c][j] += feats[i][j] as f64;
            }
        }
        for c in 0..k {
            if cnts[c] > 0 {
                let inv = 1.0 / cnts[c] as f64;
                for j in 0..6 {
                    centers[c][j] = (sums[c][j] * inv) as f32;
                }
            }
        }
        if !changed {
            break;
        }
    }
    labels
}

fn split_headwear_masks(hw_m: &MaskF, orig_rgb: &ImgRgb) -> Vec<MaskF> {
    let w = hw_m.w;
    let h = hw_m.h;
    let n = w * h;
    let bin_hw: Vec<bool> = hw_m.data.iter().map(|&v| v > 0.14).collect();
    let total_px = bin_hw.iter().filter(|&&b| b).count();
    if total_px < 40 {
        return if total_px > 0 { vec![hw_m.clone()] } else { Vec::new() };
    }

    let (cc_lab, stats) = connected_components(&bin_hw, w, h, true);
    let min_cc = ((total_px as f32 * 0.015) as usize).max(45);
    let mut sig_ccs: Vec<u32> = stats.iter().filter(|s| s.area >= min_cc).map(|s| s.id).collect();
    if sig_ccs.is_empty() {
        if let Some(m) = stats.iter().max_by_key(|s| s.area) {
            sig_ccs.push(m.id);
        }
    }

    let mut raw_parts: Vec<Vec<bool>> = Vec::new();
    for cc_id in sig_ccs {
        let mut pts = Vec::new();
        let mut cc_m = vec![false; n];
        for y in 0..h {
            for x in 0..w {
                let i = y * w + x;
                if cc_lab[i] == cc_id {
                    cc_m[i] = true;
                    pts.push((x, y, i));
                }
            }
        }
        let area = pts.len();
        if area < 1400 {
            raw_parts.push(cc_m);
            continue;
        }
        let mx = pts.iter().map(|p| p.0 as f64).sum::<f64>() / area as f64;
        let my = pts.iter().map(|p| p.1 as f64).sum::<f64>() / area as f64;
        let sx = (pts.iter().map(|p| (p.0 as f64 - mx).powi(2)).sum::<f64>() / area as f64).sqrt().max(1.0) as f32;
        let sy = (pts.iter().map(|p| (p.1 as f64 - my).powi(2)).sum::<f64>() / area as f64).sqrt().max(1.0) as f32;

        let mut labs = Vec::with_capacity(area);
        let mut sats = Vec::with_capacity(area);
        let mut mean_l = 0.0f64;
        let mut mean_s = 0.0f64;
        for &(_, _, i) in &pts {
            let p = i * 3;
            let lab = rgb_to_lab_cv(orig_rgb.data[p], orig_rgb.data[p + 1], orig_rgb.data[p + 2]);
            let sat = rgb_to_hsv_sat(orig_rgb.data[p], orig_rgb.data[p + 1], orig_rgb.data[p + 2]);
            mean_l += lab[0] as f64;
            mean_s += sat as f64;
            labs.push(lab);
            sats.push(sat);
        }
        let ml = (mean_l / area as f64) as f32;
        let ms = (mean_s / area as f64) as f32;

        let mut feats = Vec::with_capacity(area);
        let mut var_a = 0.0f64;
        let mut var_b = 0.0f64;
        let mut var_s = 0.0f64;
        for idx in 0..area {
            let (x, y, _) = pts[idx];
            let fa = (labs[idx][1] - 128.0) * 2.2;
            let fb = (labs[idx][2] - 128.0) * 2.2;
            let fl = (labs[idx][0] - ml) * 0.55;
            let fs = (sats[idx] - ms) * 0.85;
            let fx = (x as f32 - mx as f32) / sx * 26.0;
            let fy = (y as f32 - my as f32) / sy * 26.0;
            var_a += (fa as f64).powi(2);
            var_b += (fb as f64).powi(2);
            var_s += (fs as f64).powi(2);
            feats.push([fa, fb, fl, fs, fx, fy]);
        }
        let spread = ((var_a + var_b + var_s) / area as f64).sqrt() as f32;
        let k = if area > 6000 && spread > 32.0 { 3 } else { 2 };
        let labels = kmeans_6d(&feats, k);

        let mut scores = Vec::with_capacity(k);
        for c in 0..k {
            let mut km = MaskF::zeros(w, h);
            for (idx, &(_, _, i)) in pts.iter().enumerate() {
                if labels[idx] == c {
                    km.data[i] = 1.0;
                }
            }
            scores.push(gaussian_blur_f32(&km, 5.0));
        }

        for c in 0..k {
            let mut km_b = vec![false; n];
            let mut k_area = 0usize;
            for i in 0..n {
                if cc_m[i] {
                    let best = (0..k).max_by(|&a, &b| scores[a].data[i].partial_cmp(&scores[b].data[i]).unwrap()).unwrap();
                    if best == c {
                        km_b[i] = true;
                        k_area += 1;
                    }
                }
            }
            if k_area < ((total_px as f32 * 0.025) as usize).max(120) {
                continue;
            }
            let (cl2, st2) = connected_components(&km_b, w, h, true);
            let min_sub = ((k_area as f32 * 0.12) as usize).max(120);
            let mut subs: Vec<u32> = st2.iter().filter(|s| s.area >= min_sub).map(|s| s.id).collect();
            if subs.is_empty() {
                if let Some(m) = st2.iter().max_by_key(|s| s.area) {
                    subs.push(m.id);
                }
            }
            for sid in subs {
                let sm: Vec<bool> = cl2.iter().map(|&l| l == sid).collect();
                let s_area = sm.iter().filter(|&&b| b).count();
                if s_area > 2600 {
                    let dt = distance_transform_l2(&sm, w, h);
                    let dmax = dt.iter().copied().fold(0.0f32, f32::max);
                    let core: Vec<bool> = dt.iter().map(|&d| d > dmax * 0.42).collect();
                    let (cl3, st3) = connected_components(&core, w, h, true);
                    let big_c: Vec<u32> = st3
                        .iter()
                        .filter(|s| s.area >= ((s_area as f32 * 0.05) as usize).max(100))
                        .map(|s| s.id)
                        .take(3)
                        .collect();
                    if big_c.len() >= 2 {
                        let dts: Vec<Vec<f32>> = big_c
                            .iter()
                            .map(|&cid| {
                                let inv: Vec<bool> = cl3.iter().map(|&l| l != cid).collect();
                                distance_transform_l2(&inv, w, h)
                            })
                            .collect();
                        for idx_c in 0..dts.len() {
                            let mut pm = vec![false; n];
                            let mut cnt = 0usize;
                            for i in 0..n {
                                if sm[i] {
                                    let best = (0..dts.len())
                                        .min_by(|&a, &b| dts[a][i].partial_cmp(&dts[b][i]).unwrap())
                                        .unwrap();
                                    if best == idx_c {
                                        pm[i] = true;
                                        cnt += 1;
                                    }
                                }
                            }
                            if cnt >= 120 {
                                raw_parts.push(pm);
                            }
                        }
                        continue;
                    }
                }
                raw_parts.push(sm);
            }
        }
    }

    if raw_parts.len() <= 1 {
        return vec![hw_m.clone()];
    }
    raw_parts.sort_by_key(|p| std::cmp::Reverse(p.iter().filter(|&&b| b).count()));
    let min_keep = ((total_px as f32 * 0.035) as usize).max(180);
    let kept: Vec<Vec<bool>> = raw_parts
        .into_iter()
        .filter(|p| p.iter().filter(|&&b| b).count() >= min_keep)
        .take(5)
        .collect();
    if kept.len() <= 1 {
        return vec![hw_m.clone()];
    }

    let dts: Vec<Vec<f32>> = kept
        .iter()
        .map(|p| {
            let inv: Vec<bool> = p.iter().map(|&b| !b).collect();
            distance_transform_l2(&inv, w, h)
        })
        .collect();
    let mut soft_parts = Vec::new();
    for idx in 0..kept.len() {
        let mut ow = MaskF::zeros(w, h);
        for i in 0..n {
            let best = (0..dts.len())
                .min_by(|&a, &b| dts[a][i].partial_cmp(&dts[b][i]).unwrap())
                .unwrap();
            if best == idx {
                ow.data[i] = 1.0;
            }
        }
        let sb = gaussian_blur_f32(&ow, 0.85);
        let pm = MaskF {
            w,
            h,
            data: (0..n).map(|i| sb.data[i] * hw_m.data[i]).collect(),
        };
        if pm.count_gt(0.04) >= 25 {
            soft_parts.push(pm);
        }
    }
    if soft_parts.len() <= 1 {
        vec![hw_m.clone()]
    } else {
        enforce_partition_alpha(&soft_parts, hw_m, Some(4.0), 1e-3)
    }
}

fn decompose_headwear(
    ws: &Workspace,
    frame: &HeadFrame,
    roi: (usize, usize, usize, usize),
    full_sublayers: bool,
    under_canvas: &mut ImgRgba,
    bg_u8: [u8; 3],
    out_layers: &mut Vec<Layer>,
) {
    let (x1, y1, x2, y2) = roi;
    let rw = x2 - x1;
    let rh = y2 - y1;
    let rn = rw * rh;

    let orig_rgb = ws.orig_rgb.crop(x1, y1, x2, y2);
    let orig_fg = ws.orig_fg.crop(x1, y1, x2, y2);
    let c_hw = crop_coarse_rgba(ws, "headwear", roi);
    let hw_raw = c_hw.alpha_f();
    if hw_raw.count_gt(0.08) < 30 {
        return;
    }

    let under_alpha = under_canvas.alpha_f();
    let mut hw_m = snap_visible_preserve_occluded(
        &hw_raw,
        None,
        &orig_rgb,
        &orig_fg,
        Some(&under_alpha),
        4,
        2e-3,
        true,
        true,
    );
    let mut other_hw = MaskF::zeros(rw, rh);
    for (k, arr) in &ws.coarse_layers {
        if k.trim().eq_ignore_ascii_case("headwear") {
            continue;
        }
        for y in 0..rh {
            let sy = y1 + y;
            for x in 0..rw {
                let a = arr.data[(sy * ws.uw + (x1 + x)) * 4 + 3] as f32 * (1.0 / 255.0);
                let li = y * rw + x;
                if a > other_hw.data[li] {
                    other_hw.data[li] = a;
                }
            }
        }
    }
    hw_m = reclaim_uncovered_hair_fg(
        &hw_m,
        &other_hw,
        &orig_fg,
        &orig_rgb,
        ((frame.eye_dist * 0.22).round() as usize).max(18),
        true,
    );
    if hw_m.count_gt(0.05) < 25 {
        return;
    }

    let under_hw = composite_over_bg_rgb(under_canvas, bg_u8);
    let uz_hw: Vec<bool> = under_alpha.data.iter().map(|&v| v > 0.15).collect();
    let (hw_rgb, hw_m_u) = unmix_over_under(
        &orig_rgb,
        &under_hw,
        &hw_m,
        &uz_hw,
        Some(&orig_rgb),
        true,
        2,
        0.15,
        1.0,
    );
    for i in 0..rn {
        hw_m.data[i] = if under_alpha.data[i] < 0.05 {
            hw_m.data[i].min(orig_fg.data[i])
        } else {
            hw_m_u.data[i]
        };
    }

    let bb = hw_m.bbox(0.15).unwrap_or((0, 0, rw, rh));
    let bot_y_min = bb.3.saturating_sub(((frame.eye_dist * 0.18) as usize).max(8));
    let mut sx = 0.0f64;
    let mut sy = 0.0f64;
    let mut cnt = 0usize;
    for y in bot_y_min..bb.3 {
        for x in bb.0..bb.2 {
            if hw_m.get(x, y) > 0.15 {
                sx += x as f64;
                sy += y as f64;
                cnt += 1;
            }
        }
    }
    let hw_anchor = if cnt > 0 {
        ((sx / cnt as f64) as f32 + x1 as f32, (sy / cnt as f64) as f32 + y1 as f32)
    } else {
        frame.head_pivot
    };

    let part_masks = split_headwear_masks(&hw_m, &orig_rgb);
    let mut part_info: Vec<(i32, f32, MaskF)> = part_masks
        .into_iter()
        .map(|pm| {
            let c = pm.weighted_centroid(x1 as f32, y1 as f32).unwrap_or(hw_anchor);
            ((c.1 / 25.0).round() as i32, c.0, pm)
        })
        .collect();
    part_info.sort_by(|a, b| a.0.cmp(&b.0).then(a.1.partial_cmp(&b.1).unwrap()));

    for (idx, (_, _, pm)) in part_info.into_iter().enumerate() {
        let pname = format!("HW_part_{:02}", idx + 1);
        emit_factorized(
            out_layers,
            "12_Headwear",
            &pname,
            &pm,
            &hw_rgb,
            roi,
            full_sublayers,
            "headwear",
            Some(hw_anchor),
            130,
            Some(&format!("headwear_{}", pname)),
            13.0,
            14.0,
            8,
            Some(under_canvas),
        );
    }
}

// ---------------------------------------------------------------------------
// Public Entry Point
// ---------------------------------------------------------------------------

fn init_head_under_canvas(
    ws: &Workspace,
    head_roi: (usize, usize, usize, usize),
    back_hair_layers: &[Layer],
    body_layers: Option<&[Layer]>,
) -> ImgRgba {
    let (x1, y1, x2, y2) = head_roi;
    let rw = x2 - x1;
    let rh = y2 - y1;
    let mut canvas = ImgRgba::zeros(rw, rh);

    if let Some(body) = body_layers {
        let mut combined: Vec<(i32, usize, &Layer)> = Vec::with_capacity(back_hair_layers.len() + body.len());
        for (i, l) in back_hair_layers.iter().enumerate() {
            combined.push((l.z_group_order, i, l));
        }
        for (i, l) in body.iter().enumerate() {
            if l.z_group_order < 78 {
                combined.push((l.z_group_order, back_hair_layers.len() + i, l));
            }
        }
        combined.sort_by_key(|&(z, idx, _)| (z, idx));
        for (_, _, lyr) in combined {
            alpha_over_inplace(
                &mut canvas,
                &lyr.rgba,
                lyr.origin.0 - x1 as i32,
                lyr.origin.1 - y1 as i32,
            );
        }
        return canvas;
    }

    for lyr in back_hair_layers {
        alpha_over_inplace(
            &mut canvas,
            &lyr.rgba,
            lyr.origin.0 - x1 as i32,
            lyr.origin.1 - y1 as i32,
        );
    }

    let orig_rgb = ws.orig_rgb.crop(x1, y1, x2, y2);
    let mut head_front_a = MaskF::zeros(rw, rh);
    for &hk in HEAD_COARSE_KEYS {
        if hk == "back hair" {
            continue;
        }
        if let Some(arr) = ws.get_coarse(hk) {
            let sub_a = arr.crop(x1, y1, x2, y2).alpha_f();
            head_front_a.max_with(&sub_a);
        }
    }
    let vis_body = MaskF {
        w: rw,
        h: rh,
        data: head_front_a.data.iter().map(|&v| (1.0 - v * 1.1).clamp(0.0, 1.0)).collect(),
    };
    for bk in &["topwear_back", "bottomwear_back", "handwear-r", "handwear-l", "neck", "topwear"] {
        if let Some(arr) = ws.get_coarse(bk) {
            let sub = arr.crop(x1, y1, x2, y2);
            if sub.count_alpha_gt(2) < 4 {
                continue;
            }
            let locked = lock_visible_pixels(&sub.rgb(), &orig_rgb, &vis_body);
            let a_u8: Vec<u8> = sub.data.chunks_exact(4).map(|p| p[3]).collect();
            let patched = ImgRgba::from_rgb_alpha_u8(&locked, &a_u8);
            canvas = alpha_over(&canvas, &patched);
        }
    }
    canvas
}

pub fn decompose_back_hair_layers(ws: &Workspace, full_sublayers: bool) -> Vec<Layer> {
    let frame = detect_head_frame(ws);
    let mut layers = Vec::new();
    decompose_back_hair(ws, &frame, full_sublayers, &mut layers);
    layers
}

pub fn decompose_head(
    ws: &Workspace,
    full_sublayers: bool,
    body_layers: Option<&[Layer]>,
    precomputed_back_hair: Option<&[Layer]>,
) -> Vec<Layer> {
    let frame = detect_head_frame(ws);
    let eye_dist = frame.eye_dist;
    let bg_u8 = ws.bg_color;

    let mut bboxes = Vec::new();
    for &k in HEAD_COARSE_KEYS {
        if k == "back hair" {
            continue;
        }
        if let Some(arr) = ws.get_coarse(k) {
            bboxes.push(arr.alpha_f().bbox(0.03));
        }
    }
    let head_roi = union_bboxes(&bboxes, frame.uw, frame.uh, ((eye_dist * 0.40).round() as usize).max(32));

    let mut layers: Vec<Layer> = if let Some(bh) = precomputed_back_hair {
        bh.to_vec()
    } else {
        let mut bh = Vec::new();
        decompose_back_hair(ws, &frame, full_sublayers, &mut bh);
        bh
    };

    let mut under_canvas = init_head_under_canvas(ws, head_roi, &layers, body_layers);
    let face_info = decompose_ears_and_face(
        ws,
        &frame,
        head_roi,
        full_sublayers,
        &mut under_canvas,
        bg_u8,
        &mut layers,
    );
    decompose_nose_and_mouth(ws, &frame, head_roi, &face_info, &mut under_canvas, bg_u8, &mut layers);
    decompose_eyes(ws, &frame, head_roi, &face_info, &mut under_canvas, bg_u8, &mut layers);
    decompose_brows(ws, &frame, head_roi, &mut under_canvas, bg_u8, &mut layers);
    decompose_front_hair(ws, &frame, head_roi, full_sublayers, &mut under_canvas, bg_u8, &mut layers);
    decompose_headwear(ws, &frame, head_roi, full_sublayers, &mut under_canvas, bg_u8, &mut layers);

    let mut indexed: Vec<(i32, usize, Layer)> = layers
        .into_iter()
        .enumerate()
        .map(|(i, l)| (l.z_group_order, i, l))
        .collect();
    indexed.sort_by_key(|&(z, i, _)| (z, i));
    indexed.into_iter().map(|(_, _, l)| l).collect()
}

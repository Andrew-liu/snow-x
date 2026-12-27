//! Geometry, 4x supersampled Catmull-Rom ribbons & rotated ellipses, rounded Joint-Cap
//! synthesizer, tight-crop RGBA, and exact Porter-Duff compositing.

use crate::img::{gaussian_blur_f32, median_f32, percentile_f32, ImgRgb, ImgRgba, Layer, MaskF};

pub fn default_z_group_order(group: &str) -> i32 {
    match group {
        "00_BackAcc" => 5,
        "01_BackHair" => 10,
        "02_BackSkirt" => 20,
        "02_NeckCollar" => 50,
        "03_Legs_Feet" => 35,
        "04_Arms_Back" => 46,
        "04_Arms_Hands" => 48,
        "05_Torso_Skirt" => 55,
        "05b_Arms_Front" => 65,
        "06_Neck" => 50,
        "07_Face" => 80,
        "08_Eyes_R" => 95,
        "08_Eyes_L" => 96,
        "09_Mouth_Nose" => 90,
        "10_Brows" => 110,
        "11_FrontHair" => 120,
        "12_Headwear" => 130,
        "13_FrontAcc" => 140,
        _ => 100,
    }
}

pub fn eval_catmull_rom(pts: &[(f64, f64)], samples_per_seg: usize) -> Vec<(f64, f64)> {
    if pts.len() <= 1 {
        return pts.to_vec();
    }
    let samples = samples_per_seg.max(2);
    let n_seg = pts.len() - 1;
    let mut ext = Vec::with_capacity(pts.len() + 2);
    ext.push((2.0 * pts[0].0 - pts[1].0, 2.0 * pts[0].1 - pts[1].1));
    ext.extend_from_slice(pts);
    let l = pts.len() - 1;
    ext.push((2.0 * pts[l].0 - pts[l - 1].0, 2.0 * pts[l].1 - pts[l - 1].1));

    let mut out = Vec::with_capacity(n_seg * samples + 1);
    for i in 1..=n_seg {
        let (p0, p1, p2, p3) = (ext[i - 1], ext[i], ext[i + 1], ext[i + 2]);
        let count = if i == n_seg { samples } else { samples - 1 };
        let denom = (samples - 1) as f64;
        for s in 0..count {
            let t = s as f64 / denom;
            let t2 = t * t;
            let t3 = t2 * t;
            let x = 0.5
                * ((2.0 * p1.0)
                    + (-p0.0 + p2.0) * t
                    + (2.0 * p0.0 - 5.0 * p1.0 + 4.0 * p2.0 - p3.0) * t2
                    + (-p0.0 + 3.0 * p1.0 - 3.0 * p2.0 + p3.0) * t3);
            let y = 0.5
                * ((2.0 * p1.1)
                    + (-p0.1 + p2.1) * t
                    + (2.0 * p0.1 - 5.0 * p1.1 + 4.0 * p2.1 - p3.1) * t2
                    + (-p0.1 + 3.0 * p1.1 - 3.0 * p2.1 + p3.1) * t3);
            out.push((x, y));
        }
    }
    out
}

pub fn build_ribbon_polygon(
    spine_pts: &[(f64, f64)],
    widths: &[f64],
    samples_per_seg: usize,
) -> Vec<(f64, f64)> {
    let curve = eval_catmull_rom(spine_pts, samples_per_seg);
    let m = curve.len();
    if m < 2 {
        return curve;
    }

    let mut cum = vec![0.0f64; m];
    for i in 1..m {
        let dx = curve[i].0 - curve[i - 1].0;
        let dy = curve[i].1 - curve[i - 1].1;
        cum[i] = cum[i - 1] + dx.hypot(dy);
    }
    let total_len = cum[m - 1];
    let half_w: Vec<f64> = (0..m)
        .map(|i| {
            let t = if total_len > 1e-8 {
                cum[i] / total_len
            } else {
                i as f64 / (m - 1) as f64
            };
            let w = if widths.is_empty() {
                10.0
            } else if widths.len() == 1 {
                widths[0]
            } else {
                let pos = t * (widths.len() - 1) as f64;
                let lo = (pos.floor() as usize).min(widths.len() - 1);
                let hi = (lo + 1).min(widths.len() - 1);
                let f = pos - lo as f64;
                widths[lo] * (1.0 - f) + widths[hi] * f
            };
            w.max(0.0) * 0.5
        })
        .collect();

    let mut left_edge = Vec::with_capacity(m);
    let mut right_edge = Vec::with_capacity(m);
    for i in 0..m {
        let (tx, ty) = if i == 0 {
            (curve[1].0 - curve[0].0, curve[1].1 - curve[0].1)
        } else if i == m - 1 {
            (curve[m - 1].0 - curve[m - 2].0, curve[m - 1].1 - curve[m - 2].1)
        } else {
            (curve[i + 1].0 - curve[i - 1].0, curve[i + 1].1 - curve[i - 1].1)
        };
        let n = tx.hypot(ty).max(1e-8);
        let (nx, ny) = (-ty / n, tx / n);
        left_edge.push((curve[i].0 + nx * half_w[i], curve[i].1 + ny * half_w[i]));
        right_edge.push((curve[i].0 - nx * half_w[i], curve[i].1 - ny * half_w[i]));
    }
    right_edge.reverse();
    left_edge.extend(right_edge);
    left_edge
}

/// 4x supersampled scanline polygon rasterizer with optional Gaussian feathering.
pub fn rasterize_poly_aa(
    poly_global: &[(f64, f64)],
    roi_xyxy: (usize, usize, usize, usize),
    ss: usize,
    feather: f32,
) -> MaskF {
    let (x1, y1, x2, y2) = roi_xyxy;
    let w = x2.saturating_sub(x1);
    let h = y2.saturating_sub(y1);
    let mut out = MaskF::zeros(w, h);
    if w == 0 || h == 0 || poly_global.len() < 3 {
        return out;
    }

    let pts: Vec<(f64, f64)> = poly_global
        .iter()
        .map(|&(px, py)| (px - x1 as f64, py - y1 as f64))
        .collect();
    let min_x = pts.iter().map(|p| p.0).fold(f64::INFINITY, f64::min);
    let max_x = pts.iter().map(|p| p.0).fold(f64::NEG_INFINITY, f64::max);
    let min_y = pts.iter().map(|p| p.1).fold(f64::INFINITY, f64::min);
    let max_y = pts.iter().map(|p| p.1).fold(f64::NEG_INFINITY, f64::max);

    let pad = (feather.max(0.0) * 4.0).ceil() as isize + 4;
    let bx0 = ((min_x.floor() as isize) - pad).max(0) as usize;
    let by0 = ((min_y.floor() as isize) - pad).max(0) as usize;
    let bx1 = ((max_x.ceil() as isize) + 1 + pad).clamp(0, w as isize) as usize;
    let by1 = ((max_y.ceil() as isize) + 1 + pad).clamp(0, h as isize) as usize;
    if bx1 <= bx0 || by1 <= by0 {
        return out;
    }

    let bw = bx1 - bx0;
    let bh = by1 - by0;
    let ss_i = ss.max(1);
    let ssf = ss_i as f64;
    let hi_w = bw * ss_i;
    let hi_h = bh * ss_i;
    let lpts: Vec<(f64, f64)> = pts
        .iter()
        .map(|&(lx, ly)| ((lx - bx0 as f64) * ssf, (ly - by0 as f64) * ssf))
        .collect();

    let mut acc = vec![0u32; bw * bh];
    let n = lpts.len();
    let mut xs_hit = Vec::with_capacity(16);

    for hy in 0..hi_h {
        let sy = hy as f64 + 0.5;
        xs_hit.clear();
        for i in 0..n {
            let (ax, ay) = lpts[i];
            let (bx, by) = lpts[(i + 1) % n];
            if (ay <= sy && by > sy) || (by <= sy && ay > sy) {
                let t = (sy - ay) / (by - ay);
                xs_hit.push(ax + t * (bx - ax));
            }
        }
        if xs_hit.len() < 2 {
            continue;
        }
        xs_hit.sort_by(|a, b| a.partial_cmp(b).unwrap());
        let py = hy / ss_i;
        for pair in xs_hit.chunks_exact(2) {
            let x_start = pair[0].ceil().max(0.0) as usize;
            let x_end = pair[1].floor().min((hi_w - 1) as f64) as isize;
            if x_end >= x_start as isize {
                for hx in x_start..=(x_end as usize) {
                    acc[py * bw + (hx / ss_i)] += 1;
                }
            }
        }
    }

    let inv = 1.0 / (ss_i * ss_i) as f32;
    let mut patch = MaskF {
        w: bw,
        h: bh,
        data: acc.into_iter().map(|c| (c as f32 * inv).clamp(0.0, 1.0)).collect(),
    };
    if feather > 1e-4 {
        patch = gaussian_blur_f32(&patch, feather);
    }
    for y in 0..bh {
        for x in 0..bw {
            out.data[(by0 + y) * w + (bx0 + x)] = patch.data[y * bw + x].clamp(0.0, 1.0);
        }
    }
    out
}

/// 4x supersampled rotated ellipse rasterizer with optional Gaussian feathering.
pub fn rasterize_ellipse_aa(
    cx: f32,
    cy: f32,
    rx: f32,
    ry: f32,
    angle_deg: f32,
    roi_xyxy: (usize, usize, usize, usize),
    ss: usize,
    feather: f32,
) -> MaskF {
    let (x1, y1, x2, y2) = roi_xyxy;
    let w = x2.saturating_sub(x1);
    let h = y2.saturating_sub(y1);
    let mut out = MaskF::zeros(w, h);
    if w == 0 || h == 0 || rx <= 0.0 || ry <= 0.0 {
        return out;
    }

    let lcx = cx - x1 as f32;
    let lcy = cy - y1 as f32;
    let rmax = rx.max(ry);
    let pad = (feather.max(0.0) * 4.0).ceil() as isize + 4;
    let bx0 = ((lcx - rmax).floor() as isize - pad).max(0) as usize;
    let by0 = ((lcy - rmax).floor() as isize - pad).max(0) as usize;
    let bx1 = ((lcx + rmax).ceil() as isize + 1 + pad).clamp(0, w as isize) as usize;
    let by1 = ((lcy + rmax).ceil() as isize + 1 + pad).clamp(0, h as isize) as usize;
    if bx1 <= bx0 || by1 <= by0 {
        return out;
    }

    let bw = bx1 - bx0;
    let bh = by1 - by0;
    let ss_i = ss.max(1);
    let inv_ss = 1.0 / ss_i as f32;
    let rad = angle_deg.to_radians();
    let ca = rad.cos();
    let sa = rad.sin();
    let inv_rx2 = 1.0 / (rx * rx);
    let inv_ry2 = 1.0 / (ry * ry);

    let mut patch_data = vec![0.0f32; bw * bh];
    let inv_n = 1.0 / (ss_i * ss_i) as f32;
    for y in 0..bh {
        let base_y = (by0 + y) as f32 - lcy;
        for x in 0..bw {
            let base_x = (bx0 + x) as f32 - lcx;
            let mut hits = 0u32;
            for sy in 0..ss_i {
                let dy = base_y + (sy as f32 + 0.5) * inv_ss - 0.5;
                for sx in 0..ss_i {
                    let dx = base_x + (sx as f32 + 0.5) * inv_ss - 0.5;
                    let u = dx * ca + dy * sa;
                    let v = -dx * sa + dy * ca;
                    if u * u * inv_rx2 + v * v * inv_ry2 <= 1.0 {
                        hits += 1;
                    }
                }
            }
            patch_data[y * bw + x] = hits as f32 * inv_n;
        }
    }

    let mut patch = MaskF {
        w: bw,
        h: bh,
        data: patch_data,
    };
    if feather > 1e-4 {
        patch = gaussian_blur_f32(&patch, feather);
    }
    for y in 0..bh {
        for x in 0..bw {
            out.data[(by0 + y) * w + (bx0 + x)] = patch.data[y * bw + x].clamp(0.0, 1.0);
        }
    }
    out
}

#[allow(dead_code)]
pub struct JointCapResult {
    pub cap_mask_f: MaskF,
    pub merged_rgb: ImgRgb,
    pub merged_mask_f: MaskF,
}

/// Synthesize a smooth overlapping rounded capsule joint cap with cross-sectional lateral
/// shading profile & tapered contour lineart (exact port of `bezier.py::build_joint_cap`).
pub fn build_joint_cap(
    part_rgb: &ImgRgb,
    part_mask: &MaskF,
    pivot_xy: (f32, f32),
    radius_px: f32,
    direction_vec: (f32, f32),
    orig_rgb: &ImgRgb,
    extension_ratio: f32,
    lineart_width: f32,
    feather: f32,
) -> JointCapResult {
    let w = part_mask.w;
    let h = part_mask.h;
    let (px, py) = pivot_xy;
    let r = radius_px.max(2.5);
    let ext_len = extension_ratio.max(0.0) * r;

    let d_norm = direction_vec.0.hypot(direction_vec.1);
    let (dx, dy) = if d_norm < 1e-6 {
        (0.0, -1.0)
    } else {
        (direction_vec.0 / d_norm, direction_vec.1 / d_norm)
    };
    let (nx, ny) = (-dy, dx);

    let reach = (r * (1.35 + extension_ratio.max(0.0)) + 16.0).ceil() as isize;
    let x0 = (px.floor() as isize - reach).max(0) as usize;
    let y0 = (py.floor() as isize - reach).max(0) as usize;
    let x1 = (px.ceil() as isize + reach + 1).clamp(0, w as isize) as usize;
    let y1 = (py.ceil() as isize + reach + 1).clamp(0, h as isize) as usize;

    let mut cap_mask_full = MaskF::zeros(w, h);
    let mut merged_rgb = part_rgb.clone();
    let mut merged_mask_f = part_mask.clone();
    if x1 <= x0 || y1 <= y0 {
        return JointCapResult {
            cap_mask_f: cap_mask_full,
            merged_rgb,
            merged_mask_f,
        };
    }

    let rw = x1 - x0;
    let rh = y1 - y0;
    let u_start = -0.32 * r;
    let u_end = ext_len;
    let span = (u_end - u_start).max(1e-4);
    let aa_w = (feather * 1.5).max(0.75);

    // Sample lateral color profile
    let mut sample_vs = Vec::new();
    let mut sample_cols = Vec::new();
    let mut edge_cols = Vec::new();

    for y in 0..rh {
        let gy = (y0 + y) as f32;
        for x in 0..rw {
            let gx = (x0 + x) as f32;
            let pm = part_mask.get(x0 + x, y0 + y).clamp(0.0, 1.0);
            if pm <= 0.25 {
                continue;
            }
            let rx = gx - px;
            let ry = gy - py;
            let u = rx * dx + ry * dy;
            let v = rx * nx + ry * ny;
            let col = if pm > 0.7 {
                orig_rgb.get(x0 + x, y0 + y)
            } else {
                part_rgb.get(x0 + x, y0 + y)
            };
            let cf = [col[0] as f32, col[1] as f32, col[2] as f32];
            if pm > 0.65 && u >= -1.25 * r && u <= 0.25 * r && v.abs() <= 1.15 * r {
                sample_vs.push(v);
                sample_cols.push(cf);
            }
            if u >= -1.2 * r && u <= 0.2 * r && v.abs() >= 0.72 * r {
                edge_cols.push(cf);
            }
        }
    }

    if sample_vs.len() < 12 {
        sample_vs.clear();
        sample_cols.clear();
        for y in 0..rh {
            let gy = (y0 + y) as f32;
            for x in 0..rw {
                let gx = (x0 + x) as f32;
                let pm = part_mask.get(x0 + x, y0 + y);
                if pm > 0.35 && (gx - px).hypot(gy - py) <= 1.8 * r {
                    let rx = gx - px;
                    let ry = gy - py;
                    let v = rx * nx + ry * ny;
                    let col = part_rgb.get(x0 + x, y0 + y);
                    sample_vs.push(v);
                    sample_cols.push([col[0] as f32, col[1] as f32, col[2] as f32]);
                }
            }
        }
    }

    let n_bins = ((r * 1.2).round() as usize).clamp(9, 33) | 1;
    let mut bin_centers = vec![0.0f32; n_bins];
    let step_v = (2.0 * r) / n_bins as f32;
    for bi in 0..n_bins {
        bin_centers[bi] = -r + (bi as f32 + 0.5) * step_v;
    }

    let med_color = if !sample_cols.is_empty() {
        let mut rs: Vec<f32> = sample_cols.iter().map(|c| c[0]).collect();
        let mut gs: Vec<f32> = sample_cols.iter().map(|c| c[1]).collect();
        let mut bs: Vec<f32> = sample_cols.iter().map(|c| c[2]).collect();
        [median_f32(&mut rs), median_f32(&mut gs), median_f32(&mut bs)]
    } else {
        [235.0, 212.0, 206.0]
    };

    let mut profile = vec![med_color; n_bins];
    if !sample_cols.is_empty() {
        let mut valid_bin = vec![false; n_bins];
        for bi in 0..n_bins {
            let lo = -r + bi as f32 * step_v;
            let hi = lo + step_v;
            let mut rs = Vec::new();
            let mut gs = Vec::new();
            let mut bs = Vec::new();
            for (&sv, sc) in sample_vs.iter().zip(sample_cols.iter()) {
                if sv >= lo && sv < hi {
                    rs.push(sc[0]);
                    gs.push(sc[1]);
                    bs.push(sc[2]);
                }
            }
            if rs.len() >= 3 {
                profile[bi] = [median_f32(&mut rs), median_f32(&mut gs), median_f32(&mut bs)];
                valid_bin[bi] = true;
            }
        }
        // Linearly interpolate missing bins
        let good: Vec<usize> = (0..n_bins).filter(|&i| valid_bin[i]).collect();
        if !good.is_empty() {
            for bi in 0..n_bins {
                if valid_bin[bi] {
                    continue;
                }
                if bi <= good[0] {
                    profile[bi] = profile[good[0]];
                } else if bi >= *good.last().unwrap() {
                    profile[bi] = profile[*good.last().unwrap()];
                } else {
                    let pos = good.partition_point(|&g| g < bi);
                    let g0 = good[pos - 1];
                    let g1 = good[pos];
                    let t = (bi - g0) as f32 / (g1 - g0) as f32;
                    for c in 0..3 {
                        profile[bi][c] = profile[g0][c] * (1.0 - t) + profile[g1][c] * t;
                    }
                }
            }
            // Gentle 1D [0.2, 0.6, 0.2] smoothing
            let orig_p = profile.clone();
            for bi in 0..n_bins {
                let p0 = orig_p[bi.saturating_sub(1)];
                let p1 = orig_p[bi];
                let p2 = orig_p[(bi + 1).min(n_bins - 1)];
                for c in 0..3 {
                    profile[bi][c] = 0.2 * p0[c] + 0.6 * p1[c] + 0.2 * p2[c];
                }
            }
        }
    }

    // Contour lineart color
    let line_col = if lineart_width > 0.1 && edge_cols.len() >= 8 {
        let lums: Vec<f32> = edge_cols
            .iter()
            .map(|c| 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2])
            .collect();
        let dt = percentile_f32(&mut lums.clone(), 15.0);
        let mut dr = Vec::new();
        let mut dg = Vec::new();
        let mut db = Vec::new();
        for (c, &l) in edge_cols.iter().zip(lums.iter()) {
            if l <= dt {
                dr.push(c[0]);
                dg.push(c[1]);
                db.push(c[2]);
            }
        }
        let lc = if !dr.is_empty() {
            [median_f32(&mut dr), median_f32(&mut dg), median_f32(&mut db)]
        } else {
            [med_color[0] * 0.48, med_color[1] * 0.48, med_color[2] * 0.48]
        };
        [
            lc[0].min(med_color[0] * 0.78),
            lc[1].min(med_color[1] * 0.78),
            lc[2].min(med_color[2] * 0.78),
        ]
    } else {
        [med_color[0] * 0.48, med_color[1] * 0.48, med_color[2] * 0.48]
    };

    for y in 0..rh {
        let gy = (y0 + y) as f32;
        for x in 0..rw {
            let gx = (x0 + x) as f32;
            let rx = gx - px;
            let ry = gy - py;
            let u = rx * dx + ry * dy;
            let v = rx * nx + ry * ny;

            let t_ax = ((u - u_start) / span).clamp(0.0, 1.0);
            let u_cl = u_start + t_ax * span;
            let local_r = r * (0.97 - 0.07 * t_ax);
            let sdf = (u - u_cl).hypot(v) - local_r;
            let cap_geom = (0.5 - sdf / aa_w).clamp(0.0, 1.0);
            if cap_geom <= 1e-4 {
                continue;
            }

            let pm = part_mask.get(x0 + x, y0 + y).clamp(0.0, 1.0);
            let prgb = part_rgb.get(x0 + x, y0 + y);

            // Sample lateral profile at v
            let vc = v.clamp(-r, r);
            let fidx = ((vc - bin_centers[0]) / step_v).clamp(0.0, (n_bins - 1) as f32);
            let b0 = fidx.floor() as usize;
            let b1 = (b0 + 1).min(n_bins - 1);
            let bf = fidx - b0 as f32;
            let tip_shade = 1.0 - 0.055 * (u / (r + ext_len).max(1.0)).clamp(0.0, 1.0).powf(1.4);

            let mut crgb = [0.0f32; 3];
            for c in 0..3 {
                crgb[c] = (profile[b0][c] * (1.0 - bf) + profile[b1][c] * bf) * tip_shade;
            }

            if lineart_width > 0.1 {
                let inner_t = ((sdf + lineart_width) / (lineart_width * 0.65).max(0.8)).clamp(0.0, 1.0);
                let apex_taper =
                    1.0 - 0.58 * ((u - 0.2 * r) / (0.85 * r + ext_len).max(1.0)).clamp(0.0, 1.0);
                let ext_only = (1.0 - pm * 1.4).clamp(0.0, 1.0);
                let la = inner_t * cap_geom * apex_taper * ext_only * 0.85;
                for c in 0..3 {
                    crgb[c] = crgb[c] * (1.0 - la) + line_col[c] * la;
                }
            }

            let ov_w = pm * (1.0 - u.max(0.0) / (0.2 * r).max(3.0)).clamp(0.0, 1.0);
            for c in 0..3 {
                crgb[c] = prgb[c] as f32 * ov_w + crgb[c] * (1.0 - ov_w);
            }

            cap_mask_full.set(x0 + x, y0 + y, cap_geom);
            let mm = pm.max(cap_geom);
            merged_mask_f.set(x0 + x, y0 + y, mm);
            let w_part = (pm / mm.max(1e-5)).clamp(0.0, 1.0);
            let out_rgb = [
                (prgb[0] as f32 * w_part + crgb[0] * (1.0 - w_part))
                    .round()
                    .clamp(0.0, 255.0) as u8,
                (prgb[1] as f32 * w_part + crgb[1] * (1.0 - w_part))
                    .round()
                    .clamp(0.0, 255.0) as u8,
                (prgb[2] as f32 * w_part + crgb[2] * (1.0 - w_part))
                    .round()
                    .clamp(0.0, 255.0) as u8,
            ];
            merged_rgb.set(x0 + x, y0 + y, out_rgb);
        }
    }

    JointCapResult {
        cap_mask_f: cap_mask_full,
        merged_rgb,
        merged_mask_f,
    }
}

/// Tight-crop an RGBA array around non-transparent pixels (`alpha >= alpha_thresh`).
pub fn crop_tight_rgba(
    rgba: &ImgRgba,
    origin_xy: (i32, i32),
    pad: usize,
    alpha_thresh: u8,
) -> Option<(ImgRgba, (i32, i32))> {
    let mut x1 = rgba.w;
    let mut y1 = rgba.h;
    let mut x2 = 0usize;
    let mut y2 = 0usize;
    for y in 0..rgba.h {
        let row = y * rgba.w;
        for x in 0..rgba.w {
            if rgba.data[(row + x) * 4 + 3] >= alpha_thresh {
                if x < x1 {
                    x1 = x;
                }
                if x + 1 > x2 {
                    x2 = x + 1;
                }
                if y < y1 {
                    y1 = y;
                }
                if y + 1 > y2 {
                    y2 = y + 1;
                }
            }
        }
    }
    if x2 <= x1 || y2 <= y1 {
        return None;
    }
    let rx1 = x1.saturating_sub(pad);
    let ry1 = y1.saturating_sub(pad);
    let rx2 = (x2 + pad).min(rgba.w);
    let ry2 = (y2 + pad).min(rgba.h);
    Some((
        rgba.crop(rx1, ry1, rx2, ry2),
        (origin_xy.0 + rx1 as i32, origin_xy.1 + ry1 as i32),
    ))
}

pub fn make_layer(
    group: &str,
    name: &str,
    rgba: &ImgRgba,
    role: &str,
    move_tag: &str,
    pivot: Option<(f32, f32)>,
    origin_xy: (i32, i32),
    z_group_order: Option<i32>,
    part_id: Option<&str>,
    live2d_name: Option<&str>,
    pad: usize,
    alpha_thresh: u8,
) -> Option<Layer> {
    let (tight, org) = crop_tight_rgba(rgba, origin_xy, pad, alpha_thresh)?;
    let pid = match part_id {
        Some(s) => s.to_string(),
        None => {
            let mut s = name.to_string();
            for suf in &["_base", "_shade", "_highlight", "_ink", "_exact"] {
                if let Some(stripped) = s.strip_suffix(suf) {
                    if !stripped.is_empty() {
                        s = stripped.to_string();
                        break;
                    }
                }
            }
            s
        }
    };
    Some(Layer {
        group: group.to_string(),
        name: name.to_string(),
        rgba: tight,
        origin: org,
        role: role.to_string(),
        move_tag: move_tag.to_string(),
        pivot,
        z_group_order: z_group_order.unwrap_or_else(|| default_z_group_order(group)),
        part_id: pid.clone(),
        live2d_name: live2d_name.map(|s| s.to_string()),
        source_parts: vec![pid],
        joint_pivots: std::collections::HashMap::new(),
    })
}

/// Standard Porter-Duff source-over on same-shape RGBA images.
pub fn alpha_over(dst: &ImgRgba, src: &ImgRgba) -> ImgRgba {
    debug_assert_eq!(dst.w, src.w);
    debug_assert_eq!(dst.h, src.h);
    let mut out = ImgRgba::zeros(dst.w, dst.h);
    let n = dst.w * dst.h;
    for i in 0..n {
        let p = i * 4;
        let sa_u8 = src.data[p + 3];
        if sa_u8 == 0 {
            out.data[p..p + 4].copy_from_slice(&dst.data[p..p + 4]);
            continue;
        }
        if sa_u8 == 255 {
            out.data[p..p + 4].copy_from_slice(&src.data[p..p + 4]);
            continue;
        }
        let da_u8 = dst.data[p + 3];
        if da_u8 == 0 {
            out.data[p..p + 4].copy_from_slice(&src.data[p..p + 4]);
            continue;
        }
        let sa = sa_u8 as f32 * (1.0 / 255.0);
        let da = da_u8 as f32 * (1.0 / 255.0);
        let inv_sa = 1.0 - sa;
        let out_a = sa + da * inv_sa;
        let inv_out = 1.0 / out_a.max(1e-6);
        let w_d = da * inv_sa;
        for c in 0..3 {
            let v = (src.data[p + c] as f32 * sa + dst.data[p + c] as f32 * w_d) * inv_out;
            out.data[p + c] = v.round().clamp(0.0, 255.0) as u8;
        }
        out.data[p + 3] = (out_a * 255.0).round().clamp(0.0, 255.0) as u8;
    }
    out
}

/// In-place Porter-Duff source-over of a tight patch onto `canvas` at global `(gx, gy)`.
pub fn alpha_over_inplace(canvas: &mut ImgRgba, patch: &ImgRgba, gx: i32, gy: i32) {
    let cw = canvas.w as i32;
    let ch = canvas.h as i32;
    let sw = patch.w as i32;
    let sh = patch.h as i32;

    let dx1 = gx.max(0);
    let dy1 = gy.max(0);
    let dx2 = (gx + sw).min(cw);
    let dy2 = (gy + sh).min(ch);
    if dx2 <= dx1 || dy2 <= dy1 {
        return;
    }
    let sx1 = (dx1 - gx) as usize;
    let sy1 = (dy1 - gy) as usize;
    let copy_w = (dx2 - dx1) as usize;
    let copy_h = (dy2 - dy1) as usize;

    for r in 0..copy_h {
        let dy = dy1 as usize + r;
        let sy = sy1 + r;
        for c in 0..copy_w {
            let dp = (dy * canvas.w + dx1 as usize + c) * 4;
            let sp = (sy * patch.w + sx1 + c) * 4;
            let sa_u8 = patch.data[sp + 3];
            if sa_u8 == 0 {
                continue;
            }
            if sa_u8 == 255 || canvas.data[dp + 3] == 0 {
                canvas.data[dp..dp + 4].copy_from_slice(&patch.data[sp..sp + 4]);
                continue;
            }
            let sa = sa_u8 as f32 * (1.0 / 255.0);
            let da = canvas.data[dp + 3] as f32 * (1.0 / 255.0);
            let inv_sa = 1.0 - sa;
            let out_a = sa + da * inv_sa;
            let inv_out = 1.0 / out_a.max(1e-6);
            let w_d = da * inv_sa;
            for ch_i in 0..3 {
                let v = (patch.data[sp + ch_i] as f32 * sa + canvas.data[dp + ch_i] as f32 * w_d)
                    * inv_out;
                canvas.data[dp + ch_i] = v.round().clamp(0.0, 255.0) as u8;
            }
            canvas.data[dp + 3] = (out_a * 255.0).round().clamp(0.0, 255.0) as u8;
        }
    }
}

pub fn composite_layers_tight(layers: &[Layer], canvas_w: usize, canvas_h: usize) -> ImgRgba {
    let mut canvas = ImgRgba::zeros(canvas_w, canvas_h);
    for lyr in layers {
        alpha_over_inplace(&mut canvas, &lyr.rgba, lyr.origin.0, lyr.origin.1);
    }
    canvas
}

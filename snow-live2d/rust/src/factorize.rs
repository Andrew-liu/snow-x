//! Lossless-grade rayon-parallel sequential sub-layer factorization (`base / shade / highlight / ink`)
//! and exact telescoping Porter-Duff soft-boundary partition coverage enforcement.

use crate::bezier::alpha_over;
use crate::img::{dilate_disk, distance_transform_l2, gaussian_blur_f32, gaussian_blur_rgb_f32, ImgRgb, ImgRgba, MaskF};
use rayon::prelude::*;

pub struct SublayersFull {
    pub base: ImgRgba,
    pub shade: ImgRgba,
    pub highlight: ImgRgba,
    pub ink: ImgRgba,
}

pub enum FactorizedParts {
    Compact(ImgRgba),
    Full(SublayersFull),
}

pub fn factorize_sublayers(
    target_rgb: &ImgRgb,
    mask: &MaskF,
    full_mode: bool,
    ink_dark_thresh: f32,
    base_sigma: f32,
) -> FactorizedParts {
    let w = mask.w;
    let h = mask.h;
    let n = w * h;

    if !full_mode {
        let mut data = vec![0u8; n * 4];
        data.par_chunks_exact_mut(4)
            .enumerate()
            .for_each(|(i, px)| {
                let a = (mask.data[i].clamp(0.0, 1.0) * 255.0).round() as u8;
                if a > 0 {
                    let s = i * 3;
                    px[0] = target_rgb.data[s];
                    px[1] = target_rgb.data[s + 1];
                    px[2] = target_rgb.data[s + 2];
                    px[3] = a;
                }
            });
        return FactorizedParts::Compact(ImgRgba { w, h, data });
    }

    let mut base_out = ImgRgba::zeros(w, h);
    let mut shade_out = ImgRgba::zeros(w, h);
    let mut hi_out = ImgRgba::zeros(w, h);
    let mut ink_out = ImgRgba::zeros(w, h);

    // Find tight non-zero bbox
    let mut x0 = w;
    let mut y0 = h;
    let mut x1 = 0usize;
    let mut y1 = 0usize;
    for y in 0..h {
        let row = y * w;
        for x in 0..w {
            let a = (mask.data[row + x].clamp(0.0, 1.0) * 255.0).round() as u8;
            if a > 0 {
                if x < x0 {
                    x0 = x;
                }
                if x + 1 > x1 {
                    x1 = x + 1;
                }
                if y < y0 {
                    y0 = y;
                }
                if y + 1 > y1 {
                    y1 = y + 1;
                }
            }
        }
    }
    if x1 <= x0 || y1 <= y0 {
        return FactorizedParts::Full(SublayersFull {
            base: base_out,
            shade: shade_out,
            highlight: hi_out,
            ink: ink_out,
        });
    }

    let sigma = base_sigma.max(1.0);
    let pad = (sigma * 3.0).ceil() as usize + 4;
    let rx0 = x0.saturating_sub(pad);
    let ry0 = y0.saturating_sub(pad);
    let rx1 = (x1 + pad).min(w);
    let ry1 = (y1 + pad).min(h);
    let rw = rx1 - rx0;
    let rh = ry1 - ry0;
    let rn = rw * rh;

    let mut rgb_u8 = vec![0u8; rn * 3];
    let mut a_u8 = vec![0u8; rn];
    let mut valid_f = vec![0.0f32; rn];
    let mut masked_rgb = vec![0.0f32; rn * 3];
    let mut lum = vec![0.0f32; rn];
    let mut any_opaque = false;

    for y in 0..rh {
        let sy = ry0 + y;
        for x in 0..rw {
            let sx = rx0 + x;
            let gi = sy * w + sx;
            let li = y * rw + x;
            let gp = gi * 3;
            let lp = li * 3;
            let r = target_rgb.data[gp];
            let g = target_rgb.data[gp + 1];
            let b = target_rgb.data[gp + 2];
            rgb_u8[lp] = r;
            rgb_u8[lp + 1] = g;
            rgb_u8[lp + 2] = b;
            let mf = mask.data[gi].clamp(0.0, 1.0);
            let au = (mf * 255.0).round() as u8;
            a_u8[li] = au;
            if au == 255 {
                any_opaque = true;
            }
            if mf > 0.12 {
                valid_f[li] = 1.0;
                masked_rgb[lp] = r as f32;
                masked_rgb[lp + 1] = g as f32;
                masked_rgb[lp + 2] = b as f32;
            }
            lum[li] = 0.299 * r as f32 + 0.587 * g as f32 + 0.114 * b as f32;
        }
    }

    let num = gaussian_blur_rgb_f32(&masked_rgb, rw, rh, sigma);
    let den = gaussian_blur_f32(
        &MaskF {
            w: rw,
            h: rh,
            data: valid_f,
        },
        sigma,
    );

    let mut base_roi = ImgRgba::zeros(rw, rh);
    for i in 0..rn {
        let au = a_u8[i];
        if au == 0 {
            continue;
        }
        let p4 = i * 4;
        let p3 = i * 3;
        if au == 255 {
            let d = den.data[i] + 1e-6;
            base_roi.data[p4] = (num[p3] / d).round().clamp(0.0, 255.0) as u8;
            base_roi.data[p4 + 1] = (num[p3 + 1] / d).round().clamp(0.0, 255.0) as u8;
            base_roi.data[p4 + 2] = (num[p3 + 2] / d).round().clamp(0.0, 255.0) as u8;
            base_roi.data[p4 + 3] = 255;
        } else {
            base_roi.data[p4] = rgb_u8[p3];
            base_roi.data[p4 + 1] = rgb_u8[p3 + 1];
            base_roi.data[p4 + 2] = rgb_u8[p3 + 2];
            base_roi.data[p4 + 3] = au;
        }
    }

    if !any_opaque {
        for y in 0..rh {
            let dst = ((ry0 + y) * w + rx0) * 4;
            let src = y * rw * 4;
            base_out.data[dst..dst + rw * 4].copy_from_slice(&base_roi.data[src..src + rw * 4]);
        }
        return FactorizedParts::Full(SublayersFull {
            base: base_out,
            shade: shade_out,
            highlight: hi_out,
            ink: ink_out,
        });
    }

    let lum_blur = gaussian_blur_f32(
        &MaskF {
            w: rw,
            h: rh,
            data: lum.clone(),
        },
        2.2,
    );

    // Parallel per-pixel sequential shade -> highlight -> ink closure!
    let mut shade_roi = ImgRgba::zeros(rw, rh);
    let mut hi_roi = ImgRgba::zeros(rw, rh);
    let mut ink_roi = ImgRgba::zeros(rw, rh);

    shade_roi
        .data
        .par_chunks_exact_mut(4)
        .zip(hi_roi.data.par_chunks_exact_mut(4))
        .zip(ink_roi.data.par_chunks_exact_mut(4))
        .enumerate()
        .for_each(|(i, ((sh_px, hi_px), ink_px))| {
            if a_u8[i] != 255 {
                return;
            }
            let p3 = i * 3;
            let p4 = i * 4;
            let tr = rgb_u8[p3] as f32;
            let tg = rgb_u8[p3 + 1] as f32;
            let tb = rgb_u8[p3 + 2] as f32;

            let ink_str = ((lum_blur.data[i] - lum[i] - ink_dark_thresh) / 48.0).clamp(0.0, 1.0);
            let non_ink_w = 1.0 - ink_str * 0.88;

            // Step 2: SHADE
            let c0 = [
                base_roi.data[p4] as f32,
                base_roi.data[p4 + 1] as f32,
                base_roi.data[p4 + 2] as f32,
            ];
            let def = [
                (c0[0] - tr).clamp(0.0, 255.0) * non_ink_w,
                (c0[1] - tg).clamp(0.0, 255.0) * non_ink_w,
                (c0[2] - tb).clamp(0.0, 255.0) * non_ink_w,
            ];
            let max_def = def[0].max(def[1]).max(def[2]);
            let mut c1 = c0;
            if max_def >= 1.0 {
                let a_min = (def[0] / c0[0].max(1.0))
                    .max(def[1] / c0[1].max(1.0))
                    .max(def[2] / c0[2].max(1.0));
                let a_sh_u8 = ((a_min * 1.12).clamp(0.0, 1.0) * 255.0).ceil().clamp(1.0, 255.0) as u8;
                let a_s = a_sh_u8 as f32 * (1.0 / 255.0);
                for ch in 0..3 {
                    let target_after = c0[ch] - def[ch];
                    let sr = ((target_after - c0[ch] * (1.0 - a_s)) / a_s)
                        .round()
                        .clamp(0.0, 255.0);
                    sh_px[ch] = sr as u8;
                    c1[ch] = (sr * a_s + c0[ch] * (1.0 - a_s)).round().clamp(0.0, 255.0);
                }
                sh_px[3] = a_sh_u8;
            }

            // Step 3: HIGHLIGHT
            let exc = [
                (tr - c1[0]).clamp(0.0, 255.0) * non_ink_w,
                (tg - c1[1]).clamp(0.0, 255.0) * non_ink_w,
                (tb - c1[2]).clamp(0.0, 255.0) * non_ink_w,
            ];
            let max_exc = exc[0].max(exc[1]).max(exc[2]);
            let mut c2 = c1;
            if max_exc >= 1.0 {
                let a_min = (exc[0] / (255.0 - c1[0]).max(1.0))
                    .max(exc[1] / (255.0 - c1[1]).max(1.0))
                    .max(exc[2] / (255.0 - c1[2]).max(1.0));
                let a_hi_u8 = ((a_min * 1.12).clamp(0.0, 1.0) * 255.0).ceil().clamp(1.0, 255.0) as u8;
                let a_h = a_hi_u8 as f32 * (1.0 / 255.0);
                for ch in 0..3 {
                    let target_after = c1[ch] + exc[ch];
                    let hr = ((target_after - c1[ch] * (1.0 - a_h)) / a_h)
                        .round()
                        .clamp(0.0, 255.0);
                    hi_px[ch] = hr as u8;
                    c2[ch] = (hr * a_h + c1[ch] * (1.0 - a_h)).round().clamp(0.0, 255.0);
                }
                hi_px[3] = a_hi_u8;
            }

            // Step 4: INK + exact residual closure
            let res = [tr - c2[0], tg - c2[1], tb - c2[2]];
            let max_abs_res = res[0].abs().max(res[1].abs()).max(res[2].abs());
            if max_abs_res >= 1.0 || ink_str > 0.08 {
                let mut a_need = 0.0f32;
                for ch in 0..3 {
                    if res[ch] > 0.0 {
                        a_need = a_need.max(res[ch] / (255.0 - c2[ch]).max(1.0));
                    } else if res[ch] < 0.0 {
                        a_need = a_need.max(-res[ch] / c2[ch].max(1.0));
                    }
                }
                let a_ink_f = (a_need * 1.04).max(ink_str * 0.88).clamp(0.0, 1.0);
                let a_ink_u8 = (a_ink_f * 255.0).ceil().clamp(1.0, 255.0) as u8;
                let a_i = a_ink_u8 as f32 * (1.0 / 255.0);
                let mut max_err = 0.0f32;
                let tgt = [tr, tg, tb];
                for ch in 0..3 {
                    let kr = ((tgt[ch] - c2[ch] * (1.0 - a_i)) / a_i)
                        .round()
                        .clamp(0.0, 255.0);
                    ink_px[ch] = kr as u8;
                    let c3 = (kr * a_i + c2[ch] * (1.0 - a_i)).round().clamp(0.0, 255.0);
                    max_err = max_err.max((c3 - tgt[ch]).abs());
                }
                ink_px[3] = a_ink_u8;
                if max_err > 1.0 {
                    ink_px[0] = rgb_u8[p3];
                    ink_px[1] = rgb_u8[p3 + 1];
                    ink_px[2] = rgb_u8[p3 + 2];
                    ink_px[3] = 255;
                }
            }
        });

    let _ = alpha_over; // keep import clean if needed
    for y in 0..rh {
        let dst = ((ry0 + y) * w + rx0) * 4;
        let src = y * rw * 4;
        base_out.data[dst..dst + rw * 4].copy_from_slice(&base_roi.data[src..src + rw * 4]);
        shade_out.data[dst..dst + rw * 4].copy_from_slice(&shade_roi.data[src..src + rw * 4]);
        hi_out.data[dst..dst + rw * 4].copy_from_slice(&hi_roi.data[src..src + rw * 4]);
        ink_out.data[dst..dst + rw * 4].copy_from_slice(&ink_roi.data[src..src + rw * 4]);
    }

    FactorizedParts::Full(SublayersFull {
        base: base_out,
        shade: shade_out,
        highlight: hi_out,
        ink: ink_out,
    })
}

/// Exact Porter-Duff partition coverage enforcement: `1 - prod_k(1 - a_k) == total_fg`.
pub fn enforce_partition_alpha(
    layer_masks: &[MaskF],
    total_fg: &MaskF,
    max_gap_px: Option<f32>,
    support_eps: f32,
) -> Vec<MaskF> {
    let k = layer_masks.len();
    if k == 0 {
        return Vec::new();
    }
    let w = total_fg.w;
    let h = total_fg.h;

    let mut x0 = w;
    let mut y0 = h;
    let mut x1 = 0usize;
    let mut y1 = 0usize;
    for y in 0..h {
        let row = y * w;
        for x in 0..w {
            let idx = row + x;
            let mut active = total_fg.data[idx] > 1e-4;
            if !active {
                for m in layer_masks {
                    if m.data[idx] >= support_eps {
                        active = true;
                        break;
                    }
                }
            }
            if active {
                if x < x0 {
                    x0 = x;
                }
                if x + 1 > x1 {
                    x1 = x + 1;
                }
                if y < y0 {
                    y0 = y;
                }
                if y + 1 > y1 {
                    y1 = y + 1;
                }
            }
        }
    }

    if x1 <= x0 || y1 <= y0 {
        return vec![MaskF::zeros(w, h); k];
    }

    let rw = x1 - x0;
    let rh = y1 - y0;
    let rn = rw * rh;

    let mut t_roi = vec![0.0f64; rn];
    let mut m_roi = vec![vec![0.0f64; rn]; k];
    for y in 0..rh {
        let sy = y0 + y;
        for x in 0..rw {
            let sx = x0 + x;
            let gi = sy * w + sx;
            let li = y * rw + x;
            t_roi[li] = total_fg.data[gi].clamp(0.0, 1.0) as f64;
            for idx in 0..k {
                m_roi[idx][li] = layer_masks[idx].data[gi].clamp(0.0, 1.0) as f64;
            }
        }
    }

    let eps = support_eps as f64;
    let mut sum_m = vec![0.0f64; rn];
    let mut any_uncov = false;
    for li in 0..rn {
        let mut mx = 0.0f64;
        for idx in 0..k {
            if m_roi[idx][li] > mx {
                mx = m_roi[idx][li];
            }
        }
        let prune_ok = mx >= eps;
        let mut sm = 0.0f64;
        for idx in 0..k {
            if prune_ok && m_roi[idx][li] < eps {
                m_roi[idx][li] = 0.0;
            }
            sm += m_roi[idx][li];
        }
        sum_m[li] = sm;
        if t_roi[li] > 1e-4 && sm <= 1e-8 {
            any_uncov = true;
        }
    }

    if any_uncov && max_gap_px.map_or(true, |g| g > 0.0) {
        let mut best_dist = vec![f32::INFINITY; rn];
        let mut best_idx = vec![-1i32; rn];
        for idx in 0..k {
            let mut active = vec![false; rn];
            let mut has = false;
            for li in 0..rn {
                if m_roi[idx][li] > 1e-4 {
                    active[li] = true;
                    has = true;
                }
            }
            if !has {
                continue;
            }
            let inv: Vec<bool> = active.iter().map(|&b| !b).collect();
            let dt = distance_transform_l2(&inv, rw, rh);
            for li in 0..rn {
                if t_roi[li] > 1e-4 && sum_m[li] <= 1e-8 && dt[li] < best_dist[li] {
                    best_dist[li] = dt[li];
                    best_idx[li] = idx as i32;
                }
            }
        }
        let max_g = max_gap_px.unwrap_or(f32::INFINITY);
        for li in 0..rn {
            let bi = best_idx[li];
            if bi >= 0 && best_dist[li] <= max_g {
                m_roi[bi as usize][li] = 1.0;
                sum_m[li] = 1.0;
            }
        }
    }

    let mut out = vec![MaskF::zeros(w, h); k];
    for y in 0..rh {
        let dy = y0 + y;
        for x in 0..rw {
            let li = y * rw + x;
            let sm = sum_m[li];
            let t = t_roi[li];
            if sm <= 1e-8 || t <= 1e-6 {
                continue;
            }
            let gi = dy * w + (x0 + x);
            let inv_sm = 1.0 / sm;
            let mut s_above = 0.0f64;
            for idx in (0..k).rev() {
                let wk = m_roi[idx][li] * inv_sm;
                if wk > 0.0 {
                    let denom = (1.0 - t * s_above).max(1e-9);
                    let ak = ((t * wk) / denom).clamp(0.0, 1.0);
                    out[idx].data[gi] = ak as f32;
                    s_above += wk;
                }
            }
        }
    }
    out
}

/// Exact physical inverse of Porter-Duff `target_on_bg = a * fg + (1 - a) * under_on_bg`
/// on visible semi-transparent pixels (`0 < a < 1`) inside `unmix_zone`, with optional
/// outer-silhouette anti-overshoot capping against `orig_fg`.
/// Operates strictly inside the tight padded bbox of `alpha_f > 1e-4` for speed.
#[allow(clippy::too_many_arguments)]
pub fn unmix_over_under_canvas(
    orig_rgb: &ImgRgb,
    under_canvas: &ImgRgba,
    bg_field: &[f32],
    bg_const: [u8; 3],
    alpha_f: &MaskF,
    unmix_zone: &[bool],
    orig_fg: Option<&MaskF>,
    fallback_rgb: Option<&ImgRgb>,
    allow_alpha_boost: bool,
    boost_band_px: usize,
    boost_seed_thresh: f32,
    max_boost_alpha: f32,
    cap_outer_silhouette: bool,
) -> (ImgRgb, MaskF) {
    let w = alpha_f.w;
    let h = alpha_f.h;
    let n = w * h;
    let mut out_rgb = fallback_rgb.cloned().unwrap_or_else(|| orig_rgb.clone());
    let mut out_a = alpha_f.clone();

    let bb = match alpha_f.bbox(1e-4) {
        Some(b) => b,
        None => return (out_rgb, out_a),
    };
    let pad = (boost_band_px + 2).max(2);
    let x0 = bb.0.saturating_sub(pad);
    let y0 = bb.1.saturating_sub(pad);
    let x1 = (bb.2 + pad).min(w);
    let y1 = (bb.3 + pad).min(h);
    let rw = x1 - x0;
    let rh = y1 - y0;
    let rn = rw * rh;

    let mut any_uz = false;
    let mut max_a_roi = 0.0f32;
    for y in 0..rh {
        let row = (y0 + y) * w + x0;
        for x in 0..rw {
            let gi = row + x;
            if unmix_zone[gi] {
                any_uz = true;
            }
            let a = alpha_f.data[gi];
            if a > max_a_roi {
                max_a_roi = a;
            }
        }
    }
    if !any_uz || max_a_roi < 1e-4 {
        return (out_rgb, out_a);
    }

    let has_bg_field = bg_field.len() == n * 3;
    let near_part: Vec<bool> = if allow_alpha_boost && max_a_roi > 0.05 {
        if boost_band_px > 0 {
            let mut seed = vec![false; rn];
            for y in 0..rh {
                let row = (y0 + y) * w + x0;
                for x in 0..rw {
                    seed[y * rw + x] = alpha_f.data[row + x] > boost_seed_thresh;
                }
            }
            dilate_disk(&seed, rw, rh, boost_band_px as f32 + 0.25)
        } else {
            let mut np = vec![false; rn];
            for y in 0..rh {
                let row = (y0 + y) * w + x0;
                for x in 0..rw {
                    np[y * rw + x] = alpha_f.data[row + x] > 0.02;
                }
            }
            np
        }
    } else {
        vec![false; rn]
    };

    for y in 0..rh {
        let gy = y0 + y;
        let row = gy * w + x0;
        let rrow = y * rw;
        for x in 0..rw {
            let gi = row + x;
            let li = rrow + x;
            if !unmix_zone[gi] {
                continue;
            }
            let a_in = alpha_f.data[gi].clamp(0.0, 1.0);
            let p3 = gi * 3;
            let p4 = gi * 4;

            let bg = if has_bg_field {
                [bg_field[p3], bg_field[p3 + 1], bg_field[p3 + 2]]
            } else {
                [bg_const[0] as f32, bg_const[1] as f32, bg_const[2] as f32]
            };

            let ua = under_canvas.data[p4 + 3] as f32 * (1.0 / 255.0);
            let u_inv = 1.0 - ua;
            let under_on_bg = [
                under_canvas.data[p4] as f32 * ua + bg[0] * u_inv,
                under_canvas.data[p4 + 1] as f32 * ua + bg[1] * u_inv,
                under_canvas.data[p4 + 2] as f32 * ua + bg[2] * u_inv,
            ];

            let orig = [
                orig_rgb.data[p3] as f32,
                orig_rgb.data[p3 + 1] as f32,
                orig_rgb.data[p3 + 2] as f32,
            ];
            let (target_on_bg, outer_fringe, fg_val) = if let Some(fg_m) = orig_fg {
                let fg = fg_m.data[gi].clamp(0.0, 1.0);
                let fi = 1.0 - fg;
                (
                    [
                        orig[0] * fg + bg[0] * fi,
                        orig[1] * fg + bg[1] * fi,
                        orig[2] * fg + bg[2] * fi,
                    ],
                    fg > 0.004 && fg < 0.985,
                    fg,
                )
            } else {
                (orig, false, 1.0)
            };

            let mut a_out = a_in;
            if allow_alpha_boost && max_a_roi > 0.05 && !outer_fringe && a_in < 0.995 {
                let diff_max = (target_on_bg[0] - under_on_bg[0])
                    .abs()
                    .max((target_on_bg[1] - under_on_bg[1]).abs())
                    .max((target_on_bg[2] - under_on_bg[2]).abs());
                if a_in > 0.015 || (near_part[li] && diff_max > 8.0) {
                    let mut a_gmin = 0.0f32;
                    for c in 0..3 {
                        let neg = (under_on_bg[c] - target_on_bg[c]).max(0.0) / under_on_bg[c].max(1.0);
                        let pos = (target_on_bg[c] - under_on_bg[c]).max(0.0) / (255.0 - under_on_bg[c]).max(1.0);
                        a_gmin = a_gmin.max(neg).max(pos);
                    }
                    let a_needed = (a_gmin * 1.08 + 0.02).clamp(0.0, max_boost_alpha);
                    if a_needed > a_out {
                        a_out = a_needed;
                    }
                }
            }

            if cap_outer_silhouette && orig_fg.is_some() && outer_fringe {
                if ua > 0.01 && a_out > 0.0 {
                    let a_cap = ((fg_val - ua) / (1.0 - ua).max(1e-4)).clamp(0.0, 1.0);
                    a_out = a_out.min(a_cap);
                }
                a_out = a_out.min(fg_val);
            }

            let a_u8 = (a_out * 255.0).round().clamp(0.0, 255.0) as u8;
            let a_q = a_u8 as f32 * (1.0 / 255.0);
            out_a.data[gi] = a_q;

            if a_u8 == 255 {
                out_rgb.data[p3..p3 + 3].copy_from_slice(&orig_rgb.data[p3..p3 + 3]);
            } else if a_u8 >= 1 {
                if !outer_fringe || ua >= 0.01 {
                    let inv_a = 1.0 / a_q.max(1.0 / 255.0);
                    let om = 1.0 - a_q;
                    for c in 0..3 {
                        out_rgb.data[p3 + c] =
                            ((target_on_bg[c] - under_on_bg[c] * om) * inv_a).round().clamp(0.0, 255.0) as u8;
                    }
                } else {
                    out_rgb.data[p3..p3 + 3].copy_from_slice(&orig_rgb.data[p3..p3 + 3]);
                }
            }
        }
    }

    (out_rgb, out_a)
}

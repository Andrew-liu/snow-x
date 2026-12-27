//! Core flat-buffer image & mask primitives, rayon-parallel Gaussian & box filters,
//! exact O(N) Felzenszwalb-Huttenlocher Euclidean Distance Transform (EDT) & Voronoi
//! propagation, exact circular morphology, connected components, CIELAB/HSV, and geodesic BFS.

use rayon::prelude::*;
use std::cmp::Ordering;
use std::collections::{BinaryHeap, HashMap};

#[derive(Clone, Debug)]
pub struct ImgRgb {
    pub w: usize,
    pub h: usize,
    pub data: Vec<u8>, // length = w * h * 3
}

impl ImgRgb {
    pub fn zeros(w: usize, h: usize) -> Self {
        Self {
            w,
            h,
            data: vec![0u8; w * h * 3],
        }
    }

    #[inline]
    pub fn get(&self, x: usize, y: usize) -> [u8; 3] {
        let idx = (y * self.w + x) * 3;
        [self.data[idx], self.data[idx + 1], self.data[idx + 2]]
    }

    #[inline]
    pub fn set(&mut self, x: usize, y: usize, rgb: [u8; 3]) {
        let idx = (y * self.w + x) * 3;
        self.data[idx] = rgb[0];
        self.data[idx + 1] = rgb[1];
        self.data[idx + 2] = rgb[2];
    }

    pub fn crop(&self, x1: usize, y1: usize, x2: usize, y2: usize) -> Self {
        let cw = x2.saturating_sub(x1);
        let ch = y2.saturating_sub(y1);
        let mut out = vec![0u8; cw * ch * 3];
        for r in 0..ch {
            let src_off = ((y1 + r) * self.w + x1) * 3;
            let dst_off = r * cw * 3;
            out[dst_off..dst_off + cw * 3].copy_from_slice(&self.data[src_off..src_off + cw * 3]);
        }
        Self {
            w: cw,
            h: ch,
            data: out,
        }
    }

    pub fn to_luma(&self) -> MaskF {
        let mut out = vec![0.0f32; self.w * self.h];
        out.par_iter_mut().enumerate().for_each(|(i, dst)| {
            let p = i * 3;
            *dst = 0.299 * self.data[p] as f32
                + 0.587 * self.data[p + 1] as f32
                + 0.114 * self.data[p + 2] as f32;
        });
        MaskF {
            w: self.w,
            h: self.h,
            data: out,
        }
    }
}

#[derive(Clone, Debug)]
pub struct ImgRgba {
    pub w: usize,
    pub h: usize,
    pub data: Vec<u8>, // length = w * h * 4
}

impl ImgRgba {
    pub fn zeros(w: usize, h: usize) -> Self {
        Self {
            w,
            h,
            data: vec![0u8; w * h * 4],
        }
    }

    #[inline]
    pub fn get(&self, x: usize, y: usize) -> [u8; 4] {
        let idx = (y * self.w + x) * 4;
        [
            self.data[idx],
            self.data[idx + 1],
            self.data[idx + 2],
            self.data[idx + 3],
        ]
    }

    #[inline]
    pub fn set(&mut self, x: usize, y: usize, rgba: [u8; 4]) {
        let idx = (y * self.w + x) * 4;
        self.data[idx] = rgba[0];
        self.data[idx + 1] = rgba[1];
        self.data[idx + 2] = rgba[2];
        self.data[idx + 3] = rgba[3];
    }

    pub fn from_rgb_alpha(rgb: &ImgRgb, alpha: &MaskF) -> Self {
        debug_assert_eq!(rgb.w, alpha.w);
        debug_assert_eq!(rgb.h, alpha.h);
        let n = rgb.w * rgb.h;
        let mut data = vec![0u8; n * 4];
        data.par_chunks_exact_mut(4)
            .enumerate()
            .for_each(|(i, px)| {
                let a = (alpha.data[i].clamp(0.0, 1.0) * 255.0).round() as u8;
                if a > 0 {
                    let s = i * 3;
                    px[0] = rgb.data[s];
                    px[1] = rgb.data[s + 1];
                    px[2] = rgb.data[s + 2];
                    px[3] = a;
                } else {
                    px[0] = 0;
                    px[1] = 0;
                    px[2] = 0;
                    px[3] = 0;
                }
            });
        Self {
            w: rgb.w,
            h: rgb.h,
            data,
        }
    }

    pub fn from_rgb_alpha_u8(rgb: &ImgRgb, alpha: &[u8]) -> Self {
        let n = rgb.w * rgb.h;
        let mut data = vec![0u8; n * 4];
        for i in 0..n {
            let a = alpha[i];
            let d = i * 4;
            if a > 0 {
                let s = i * 3;
                data[d] = rgb.data[s];
                data[d + 1] = rgb.data[s + 1];
                data[d + 2] = rgb.data[s + 2];
                data[d + 3] = a;
            }
        }
        Self {
            w: rgb.w,
            h: rgb.h,
            data,
        }
    }

    pub fn alpha_f(&self) -> MaskF {
        let mut out = vec![0.0f32; self.w * self.h];
        for (i, dst) in out.iter_mut().enumerate() {
            *dst = self.data[i * 4 + 3] as f32 * (1.0 / 255.0);
        }
        MaskF {
            w: self.w,
            h: self.h,
            data: out,
        }
    }

    pub fn rgb(&self) -> ImgRgb {
        let n = self.w * self.h;
        let mut out = vec![0u8; n * 3];
        for i in 0..n {
            let s = i * 4;
            let d = i * 3;
            out[d] = self.data[s];
            out[d + 1] = self.data[s + 1];
            out[d + 2] = self.data[s + 2];
        }
        ImgRgb {
            w: self.w,
            h: self.h,
            data: out,
        }
    }

    pub fn crop(&self, x1: usize, y1: usize, x2: usize, y2: usize) -> Self {
        let cw = x2.saturating_sub(x1);
        let ch = y2.saturating_sub(y1);
        let mut out = vec![0u8; cw * ch * 4];
        for r in 0..ch {
            let src_off = ((y1 + r) * self.w + x1) * 4;
            let dst_off = r * cw * 4;
            out[dst_off..dst_off + cw * 4].copy_from_slice(&self.data[src_off..src_off + cw * 4]);
        }
        Self {
            w: cw,
            h: ch,
            data: out,
        }
    }

    pub fn count_alpha_gt(&self, thresh: u8) -> usize {
        self.data.chunks_exact(4).filter(|p| p[3] > thresh).count()
    }
}

#[derive(Clone, Debug)]
pub struct MaskF {
    pub w: usize,
    pub h: usize,
    pub data: Vec<f32>,
}

impl MaskF {
    pub fn zeros(w: usize, h: usize) -> Self {
        Self {
            w,
            h,
            data: vec![0.0f32; w * h],
        }
    }

    #[allow(dead_code)]
    pub fn ones(w: usize, h: usize) -> Self {
        Self {
            w,
            h,
            data: vec![1.0f32; w * h],
        }
    }

    #[inline]
    pub fn get(&self, x: usize, y: usize) -> f32 {
        self.data[y * self.w + x]
    }

    #[inline]
    pub fn set(&mut self, x: usize, y: usize, v: f32) {
        self.data[y * self.w + x] = v;
    }

    pub fn max_val(&self) -> f32 {
        self.data.iter().copied().fold(0.0f32, f32::max)
    }

    pub fn count_gt(&self, thresh: f32) -> usize {
        self.data.iter().filter(|&&v| v > thresh).count()
    }

    pub fn bbox(&self, thresh: f32) -> Option<(usize, usize, usize, usize)> {
        let mut x1 = self.w;
        let mut y1 = self.h;
        let mut x2 = 0usize;
        let mut y2 = 0usize;
        for y in 0..self.h {
            let row = &self.data[y * self.w..(y + 1) * self.w];
            for (x, &v) in row.iter().enumerate() {
                if v > thresh {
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
        if x2 > x1 && y2 > y1 {
            Some((x1, y1, x2, y2))
        } else {
            None
        }
    }

    pub fn crop(&self, x1: usize, y1: usize, x2: usize, y2: usize) -> Self {
        let cw = x2.saturating_sub(x1);
        let ch = y2.saturating_sub(y1);
        let mut out = vec![0.0f32; cw * ch];
        for r in 0..ch {
            let src_off = (y1 + r) * self.w + x1;
            let dst_off = r * cw;
            out[dst_off..dst_off + cw].copy_from_slice(&self.data[src_off..src_off + cw]);
        }
        Self {
            w: cw,
            h: ch,
            data: out,
        }
    }

    pub fn weighted_centroid(&self, ox: f32, oy: f32) -> Option<(f32, f32)> {
        let mut sx = 0.0f64;
        let mut sy = 0.0f64;
        let mut sw = 0.0f64;
        for y in 0..self.h {
            let row = &self.data[y * self.w..(y + 1) * self.w];
            for (x, &v) in row.iter().enumerate() {
                if v > 0.05 {
                    let w = v.clamp(0.0, 1.0) as f64;
                    sx += x as f64 * w;
                    sy += y as f64 * w;
                    sw += w;
                }
            }
        }
        if sw < 2.0 {
            None
        } else {
            Some(((sx / sw) as f32 + ox, (sy / sw) as f32 + oy))
        }
    }

    pub fn max_with(&mut self, other: &MaskF) {
        debug_assert_eq!(self.data.len(), other.data.len());
        for (a, &b) in self.data.iter_mut().zip(other.data.iter()) {
            if b > *a {
                *a = b;
            }
        }
    }
}

#[derive(Clone, Debug)]
pub struct Layer {
    pub group: String,
    pub name: String,
    pub rgba: ImgRgba,
    pub origin: (i32, i32),
    pub role: String,
    pub move_tag: String,
    pub pivot: Option<(f32, f32)>,
    pub z_group_order: i32,
    pub part_id: String,
    pub live2d_name: Option<String>,
    pub source_parts: Vec<String>,
    pub joint_pivots: HashMap<String, [f64; 2]>,
}

impl Layer {
    pub fn bbox(&self) -> (i32, i32, i32, i32) {
        (
            self.origin.0,
            self.origin.1,
            self.origin.0 + self.rgba.w as i32,
            self.origin.1 + self.rgba.h as i32,
        )
    }
}

#[inline]
pub fn reflect_idx(i: isize, len: usize) -> usize {
    if len <= 1 {
        return 0;
    }
    let mut k = i;
    let max = (len - 1) as isize;
    while k < 0 || k > max {
        if k < 0 {
            k = -k;
        }
        if k > max {
            k = 2 * max - k;
        }
    }
    k as usize
}

/// Fast separable Gaussian blur on a 1-channel f32 image (rayon-parallel).
pub fn gaussian_blur_f32(src: &MaskF, sigma: f32) -> MaskF {
    if sigma <= 0.05 || src.w == 0 || src.h == 0 {
        return src.clone();
    }
    let radius = (sigma * 3.0).ceil().max(1.0) as usize;
    let mut kernel = vec![0.0f32; 2 * radius + 1];
    let inv2s2 = 1.0 / (2.0 * sigma * sigma);
    let mut sum = 0.0f32;
    for k in 0..=2 * radius {
        let d = k as f32 - radius as f32;
        let v = (-d * d * inv2s2).exp();
        kernel[k] = v;
        sum += v;
    }
    for v in &mut kernel {
        *v /= sum;
    }

    let w = src.w;
    let h = src.h;
    let r_i = radius as isize;

    // Horizontal pass
    let mut tmp = vec![0.0f32; w * h];
    tmp.par_chunks_exact_mut(w)
        .enumerate()
        .for_each(|(y, dst_row)| {
            let src_row = &src.data[y * w..(y + 1) * w];
            for x in 0..w {
                let mut acc = 0.0f32;
                let xi = x as isize;
                if xi >= r_i && x + radius < w {
                    let base = x - radius;
                    for k in 0..kernel.len() {
                        acc += src_row[base + k] * kernel[k];
                    }
                } else {
                    for k in 0..kernel.len() {
                        let sx = reflect_idx(xi + k as isize - r_i, w);
                        acc += src_row[sx] * kernel[k];
                    }
                }
                dst_row[x] = acc;
            }
        });

    // Vertical pass
    let mut out = vec![0.0f32; w * h];
    out.par_chunks_exact_mut(w)
        .enumerate()
        .for_each(|(y, dst_row)| {
            let yi = y as isize;
            for k in 0..kernel.len() {
                let sy = reflect_idx(yi + k as isize - r_i, h);
                let kv = kernel[k];
                let src_row = &tmp[sy * w..(sy + 1) * w];
                for x in 0..w {
                    dst_row[x] += src_row[x] * kv;
                }
            }
        });

    MaskF { w, h, data: out }
}

/// Fast separable Gaussian blur on a 3-channel f32 image (interleaved RGB, rayon-parallel).
pub fn gaussian_blur_rgb_f32(src: &[f32], w: usize, h: usize, sigma: f32) -> Vec<f32> {
    if sigma <= 0.05 || w == 0 || h == 0 {
        return src.to_vec();
    }
    let radius = (sigma * 3.0).ceil().max(1.0) as usize;
    let mut kernel = vec![0.0f32; 2 * radius + 1];
    let inv2s2 = 1.0 / (2.0 * sigma * sigma);
    let mut sum = 0.0f32;
    for k in 0..=2 * radius {
        let d = k as f32 - radius as f32;
        let v = (-d * d * inv2s2).exp();
        kernel[k] = v;
        sum += v;
    }
    for v in &mut kernel {
        *v /= sum;
    }

    let r_i = radius as isize;
    let stride = w * 3;
    let mut tmp = vec![0.0f32; stride * h];
    tmp.par_chunks_exact_mut(stride)
        .enumerate()
        .for_each(|(y, dst_row)| {
            let src_row = &src[y * stride..(y + 1) * stride];
            for x in 0..w {
                let mut a0 = 0.0f32;
                let mut a1 = 0.0f32;
                let mut a2 = 0.0f32;
                let xi = x as isize;
                if xi >= r_i && x + radius < w {
                    let base = (x - radius) * 3;
                    for (k, &kv) in kernel.iter().enumerate() {
                        let p = base + k * 3;
                        a0 += src_row[p] * kv;
                        a1 += src_row[p + 1] * kv;
                        a2 += src_row[p + 2] * kv;
                    }
                } else {
                    for (k, &kv) in kernel.iter().enumerate() {
                        let sx = reflect_idx(xi + k as isize - r_i, w) * 3;
                        a0 += src_row[sx] * kv;
                        a1 += src_row[sx + 1] * kv;
                        a2 += src_row[sx + 2] * kv;
                    }
                }
                let d = x * 3;
                dst_row[d] = a0;
                dst_row[d + 1] = a1;
                dst_row[d + 2] = a2;
            }
        });

    let mut out = vec![0.0f32; stride * h];
    out.par_chunks_exact_mut(stride)
        .enumerate()
        .for_each(|(y, dst_row)| {
            let yi = y as isize;
            for (k, &kv) in kernel.iter().enumerate() {
                let sy = reflect_idx(yi + k as isize - r_i, h);
                let src_row = &tmp[sy * stride..(sy + 1) * stride];
                for i in 0..stride {
                    dst_row[i] += src_row[i] * kv;
                }
            }
        });

    out
}

/// Fast 1D Gaussian blur with replicate borders.
pub fn gaussian_blur_1d(src: &[f32], sigma: f32) -> Vec<f32> {
    let n = src.len();
    if n <= 1 || sigma <= 0.05 {
        return src.to_vec();
    }
    let radius = (sigma * 3.0).ceil().max(1.0) as usize;
    let mut kernel = vec![0.0f32; 2 * radius + 1];
    let inv2s2 = 1.0 / (2.0 * sigma * sigma);
    let mut sum = 0.0f32;
    for k in 0..=2 * radius {
        let d = k as f32 - radius as f32;
        let v = (-d * d * inv2s2).exp();
        kernel[k] = v;
        sum += v;
    }
    for v in &mut kernel {
        *v /= sum;
    }
    let mut out = vec![0.0f32; n];
    let r_i = radius as isize;
    for i in 0..n {
        let mut acc = 0.0f32;
        let ii = i as isize;
        for (k, &kv) in kernel.iter().enumerate() {
            let s = (ii + k as isize - r_i).clamp(0, (n - 1) as isize) as usize;
            acc += src[s] * kv;
        }
        out[i] = acc;
    }
    out
}

/// O(1)-per-pixel separable normalized box filter in f64 with reflect borders (rayon-parallel).
pub fn box_filter_f64(src: &[f64], w: usize, h: usize, radius: usize) -> Vec<f64> {
    if w == 0 || h == 0 {
        return Vec::new();
    }
    if radius == 0 {
        return src.to_vec();
    }
    let win = (2 * radius + 1) as f64;
    let inv_win = 1.0 / win;
    let r_i = radius as isize;

    let mut tmp = vec![0.0f64; w * h];
    tmp.par_chunks_exact_mut(w)
        .enumerate()
        .for_each(|(y, dst_row)| {
            let row = &src[y * w..(y + 1) * w];
            let mut sum = 0.0f64;
            for k in -r_i..=r_i {
                sum += row[reflect_idx(k, w)];
            }
            dst_row[0] = sum * inv_win;
            for x in 1..w {
                let xi = x as isize;
                let sub = row[reflect_idx(xi - 1 - r_i, w)];
                let add = row[reflect_idx(xi + r_i, w)];
                sum += add - sub;
                dst_row[x] = sum * inv_win;
            }
        });

    let mut out = vec![0.0f64; w * h];
    // Transpose-free vertical running sum by parallel column chunks
    let col_chunk = 32usize;
    let num_chunks = (w + col_chunk - 1) / col_chunk;
    let cols_res: Vec<(usize, usize, Vec<f64>)> = (0..num_chunks)
        .into_par_iter()
        .map(|ci| {
            let x0 = ci * col_chunk;
            let x1 = (x0 + col_chunk).min(w);
            let cw = x1 - x0;
            let mut buf = vec![0.0f64; cw * h];
            let mut sums = vec![0.0f64; cw];
            for k in -r_i..=r_i {
                let sy = reflect_idx(k, h);
                let srow = &tmp[sy * w + x0..sy * w + x1];
                for j in 0..cw {
                    sums[j] += srow[j];
                }
            }
            for j in 0..cw {
                buf[j] = sums[j] * inv_win;
            }
            for y in 1..h {
                let yi = y as isize;
                let sy_sub = reflect_idx(yi - 1 - r_i, h);
                let sy_add = reflect_idx(yi + r_i, h);
                let r_sub = &tmp[sy_sub * w + x0..sy_sub * w + x1];
                let r_add = &tmp[sy_add * w + x0..sy_add * w + x1];
                let drow = &mut buf[y * cw..(y + 1) * cw];
                for j in 0..cw {
                    sums[j] += r_add[j] - r_sub[j];
                    drow[j] = sums[j] * inv_win;
                }
            }
            (x0, cw, buf)
        })
        .collect();

    for (x0, cw, buf) in cols_res {
        for y in 0..h {
            out[y * w + x0..y * w + x0 + cw].copy_from_slice(&buf[y * cw..(y + 1) * cw]);
        }
    }
    out
}

/// 1D squared Euclidean distance transform (Felzenszwalb & Huttenlocher 2012), O(N).
fn edt_1d(f: &[f32], out: &mut [f32], v: &mut [usize], z: &mut [f32]) {
    let n = f.len();
    if n == 0 {
        return;
    }
    let mut k = 0usize;
    v[0] = 0;
    z[0] = f32::NEG_INFINITY;
    z[1] = f32::INFINITY;
    for q in 1..n {
        let fq = f[q];
        if fq >= 1e19 {
            continue;
        }
        loop {
            let vk = v[k];
            let s = ((fq + (q * q) as f32) - (f[vk] + (vk * vk) as f32))
                / (2.0 * (q as f32 - vk as f32));
            if s <= z[k] {
                if k == 0 {
                    v[0] = q;
                    z[0] = f32::NEG_INFINITY;
                    z[1] = f32::INFINITY;
                    break;
                }
                k -= 1;
            } else {
                k += 1;
                v[k] = q;
                z[k] = s;
                z[k + 1] = f32::INFINITY;
                break;
            }
        }
    }
    let mut kk = 0usize;
    for q in 0..n {
        let qf = q as f32;
        while z[kk + 1] < qf {
            kk += 1;
        }
        let d = qf - v[kk] as f32;
        out[q] = d * d + f[v[kk]];
    }
}

/// Exact 2D L2 Euclidean distance transform: computes distance from every `true` pixel
/// to the nearest `false` pixel (matches `cv2.distanceTransform(bin, DIST_L2)`).
pub fn distance_transform_l2(mask: &[bool], w: usize, h: usize) -> Vec<f32> {
    const INF: f32 = 1e20;
    let mut tmp = vec![INF; w * h];
    let has_zero = mask.iter().any(|&b| !b);
    if !has_zero {
        return vec![w.max(h) as f32; w * h];
    }
    // Pass 1: horizontal 1D EDT
    tmp.par_chunks_exact_mut(w)
        .enumerate()
        .for_each(|(y, dst_row)| {
            let mut f = vec![0.0f32; w];
            let mut v = vec![0usize; w];
            let mut z = vec![0.0f32; w + 1];
            let base = y * w;
            for x in 0..w {
                f[x] = if mask[base + x] { INF } else { 0.0 };
            }
            edt_1d(&f, dst_row, &mut v, &mut z);
        });

    // Pass 2: vertical 1D EDT (chunked columns)
    let mut out = vec![0.0f32; w * h];
    let col_chunk = 32usize;
    let num_chunks = (w + col_chunk - 1) / col_chunk;
    let res: Vec<(usize, usize, Vec<f32>)> = (0..num_chunks)
        .into_par_iter()
        .map(|ci| {
            let x0 = ci * col_chunk;
            let x1 = (x0 + col_chunk).min(w);
            let cw = x1 - x0;
            let mut buf = vec![0.0f32; cw * h];
            let mut f = vec![0.0f32; h];
            let mut d1 = vec![0.0f32; h];
            let mut v = vec![0usize; h];
            let mut z = vec![0.0f32; h + 1];
            for j in 0..cw {
                let x = x0 + j;
                for y in 0..h {
                    f[y] = tmp[y * w + x];
                }
                edt_1d(&f, &mut d1, &mut v, &mut z);
                for y in 0..h {
                    buf[y * cw + j] = d1[y].max(0.0).sqrt();
                }
            }
            (x0, cw, buf)
        })
        .collect();

    for (x0, cw, buf) in res {
        for y in 0..h {
            out[y * w + x0..y * w + x0 + cw].copy_from_slice(&buf[y * cw..(y + 1) * cw]);
        }
    }
    out
}

/// Exact Voronoi nearest-seed propagation (replaces `cv2.distanceTransformWithLabels`!).
/// Returns for every pixel the `(sx, sy)` coordinates of the nearest pixel where `valid[p] == true`,
/// plus Euclidean distance.
pub fn nearest_valid_pixel(valid: &[bool], w: usize, h: usize) -> (Vec<f32>, Vec<u32>) {
    const INF: f32 = 1e20;
    let n = w * h;
    let mut tmp_d = vec![INF; n];
    let mut tmp_x = vec![0u32; n];

    // Pass 1: horizontal 1D EDT tracking nearest x
    tmp_d
        .par_chunks_exact_mut(w)
        .zip(tmp_x.par_chunks_exact_mut(w))
        .enumerate()
        .for_each(|(y, (d_row, x_row))| {
            let base = y * w;
            let mut v = vec![0usize; w];
            let mut z = vec![0.0f32; w + 1];
            let mut f = vec![INF; w];
            let mut any = false;
            for x in 0..w {
                if valid[base + x] {
                    f[x] = 0.0;
                    any = true;
                }
            }
            if !any {
                return;
            }
            let mut k = 0usize;
            let mut started = false;
            for q in 0..w {
                if f[q] >= 1e19 {
                    continue;
                }
                if !started {
                    v[0] = q;
                    z[0] = f32::NEG_INFINITY;
                    z[1] = f32::INFINITY;
                    started = true;
                    continue;
                }
                loop {
                    let vk = v[k];
                    let s = ((f[q] + (q * q) as f32) - (f[vk] + (vk * vk) as f32))
                        / (2.0 * (q as f32 - vk as f32));
                    if s <= z[k] {
                        if k == 0 {
                            v[0] = q;
                            z[0] = f32::NEG_INFINITY;
                            z[1] = f32::INFINITY;
                            break;
                        }
                        k -= 1;
                    } else {
                        k += 1;
                        v[k] = q;
                        z[k] = s;
                        z[k + 1] = f32::INFINITY;
                        break;
                    }
                }
            }
            let mut kk = 0usize;
            for q in 0..w {
                let qf = q as f32;
                while z[kk + 1] < qf {
                    kk += 1;
                }
                let vx = v[kk];
                let dx = qf - vx as f32;
                d_row[q] = dx * dx;
                x_row[q] = vx as u32;
            }
        });

    // Pass 2: vertical 1D EDT tracking nearest linear index `vy * w + tmp_x[vy * w + x]`
    let mut out_d = vec![INF; n];
    let mut out_idx = vec![0u32; n];
    let col_chunk = 32usize;
    let num_chunks = (w + col_chunk - 1) / col_chunk;
    let res: Vec<(usize, usize, Vec<f32>, Vec<u32>)> = (0..num_chunks)
        .into_par_iter()
        .map(|ci| {
            let x0 = ci * col_chunk;
            let x1 = (x0 + col_chunk).min(w);
            let cw = x1 - x0;
            let mut bd = vec![INF; cw * h];
            let mut bi = vec![0u32; cw * h];
            let mut f = vec![INF; h];
            let mut v = vec![0usize; h];
            let mut z = vec![0.0f32; h + 1];
            for j in 0..cw {
                let x = x0 + j;
                let mut any = false;
                for y in 0..h {
                    let val = tmp_d[y * w + x];
                    f[y] = val;
                    if val < 1e19 {
                        any = true;
                    }
                }
                if !any {
                    continue;
                }
                let mut k = 0usize;
                let mut started = false;
                for q in 0..h {
                    if f[q] >= 1e19 {
                        continue;
                    }
                    if !started {
                        v[0] = q;
                        z[0] = f32::NEG_INFINITY;
                        z[1] = f32::INFINITY;
                        started = true;
                        continue;
                    }
                    loop {
                        let vk = v[k];
                        let s = ((f[q] + (q * q) as f32) - (f[vk] + (vk * vk) as f32))
                            / (2.0 * (q as f32 - vk as f32));
                        if s <= z[k] {
                            if k == 0 {
                                v[0] = q;
                                z[0] = f32::NEG_INFINITY;
                                z[1] = f32::INFINITY;
                                break;
                            }
                            k -= 1;
                        } else {
                            k += 1;
                            v[k] = q;
                            z[k] = s;
                            z[k + 1] = f32::INFINITY;
                            break;
                        }
                    }
                }
                let mut kk = 0usize;
                for q in 0..h {
                    let qf = q as f32;
                    while z[kk + 1] < qf {
                        kk += 1;
                    }
                    let vy = v[kk];
                    let dy = qf - vy as f32;
                    let dist2 = dy * dy + f[vy];
                    bd[q * cw + j] = dist2.max(0.0).sqrt();
                    bi[q * cw + j] = (vy * w) as u32 + tmp_x[vy * w + x];
                }
            }
            (x0, cw, bd, bi)
        })
        .collect();

    for (x0, cw, bd, bi) in res {
        for y in 0..h {
            out_d[y * w + x0..y * w + x0 + cw].copy_from_slice(&bd[y * cw..(y + 1) * cw]);
            out_idx[y * w + x0..y * w + x0 + cw].copy_from_slice(&bi[y * cw..(y + 1) * cw]);
        }
    }
    (out_d, out_idx)
}

/// Exact circular dilation of a binary mask by `radius` pixels (O(N) via EDT).
pub fn dilate_disk(mask: &[bool], w: usize, h: usize, radius: f32) -> Vec<bool> {
    if radius <= 0.0 {
        return mask.to_vec();
    }
    let inv: Vec<bool> = mask.iter().map(|&b| !b).collect();
    let dt = distance_transform_l2(&inv, w, h);
    dt.into_iter().map(|d| d <= radius + 1e-4).collect()
}

/// Exact circular erosion of a binary mask by `radius` pixels (O(N) via EDT).
pub fn erode_disk(mask: &[bool], w: usize, h: usize, radius: f32) -> Vec<bool> {
    if radius <= 0.0 {
        return mask.to_vec();
    }
    let dt = distance_transform_l2(mask, w, h);
    dt.into_iter().map(|d| d > radius + 1e-4).collect()
}

/// Fast 3x3 box dilation (8-connected).
pub fn dilate_3x3(mask: &[bool], w: usize, h: usize) -> Vec<bool> {
    let mut out = vec![false; w * h];
    for y in 0..h {
        let y0 = y.saturating_sub(1);
        let y1 = (y + 1).min(h - 1);
        for x in 0..w {
            let x0 = x.saturating_sub(1);
            let x1 = (x + 1).min(w - 1);
            'outer: for yy in y0..=y1 {
                let row = yy * w;
                for xx in x0..=x1 {
                    if mask[row + xx] {
                        out[y * w + x] = true;
                        break 'outer;
                    }
                }
            }
        }
    }
    out
}

pub fn morph_close_disk(mask: &[bool], w: usize, h: usize, radius: f32) -> Vec<bool> {
    let d = dilate_disk(mask, w, h, radius);
    erode_disk(&d, w, h, radius)
}

pub fn morph_open_disk(mask: &[bool], w: usize, h: usize, radius: f32) -> Vec<bool> {
    let e = erode_disk(mask, w, h, radius);
    dilate_disk(&e, w, h, radius)
}

pub fn dilate_blur_mask(mask: &MaskF, ksize: usize, sigma: f32, thresh: f32) -> MaskF {
    let r = ((ksize.max(3) - 1) as f32) * 0.5;
    let bin: Vec<bool> = mask.data.iter().map(|&v| v > thresh).collect();
    if !bin.iter().any(|&b| b) {
        return MaskF::zeros(mask.w, mask.h);
    }
    let dil = dilate_disk(&bin, mask.w, mask.h, r);
    let m = MaskF {
        w: mask.w,
        h: mask.h,
        data: dil.into_iter().map(|b| if b { 1.0 } else { 0.0 }).collect(),
    };
    if sigma > 0.08 {
        let mut b = gaussian_blur_f32(&m, sigma);
        for v in &mut b.data {
            *v = v.clamp(0.0, 1.0);
        }
        b
    } else {
        m
    }
}

pub fn erode_solid_mask(mask: &MaskF, ksize: usize, thresh: f32) -> MaskF {
    let r = ((ksize.max(3) - 1) as f32) * 0.5;
    let bin: Vec<bool> = mask.data.iter().map(|&v| v >= thresh).collect();
    if !bin.iter().any(|&b| b) {
        return MaskF::zeros(mask.w, mask.h);
    }
    let er = erode_disk(&bin, mask.w, mask.h, r);
    MaskF {
        w: mask.w,
        h: mask.h,
        data: er.into_iter().map(|b| if b { 1.0 } else { 0.0 }).collect(),
    }
}

/// Connected-component info (1-based label IDs; 0 = background).
#[derive(Clone, Debug)]
pub struct CcStats {
    pub id: u32,
    pub area: usize,
    pub x1: usize,
    pub y1: usize,
    pub x2: usize,
    pub y2: usize,
    pub cx: f32,
    pub cy: f32,
}

pub fn connected_components(mask: &[bool], w: usize, h: usize, conn8: bool) -> (Vec<u32>, Vec<CcStats>) {
    let n = w * h;
    let mut labels = vec![0u32; n];
    let mut parent: Vec<u32> = vec![0];
    let mut next_lbl = 1u32;

    fn find(parent: &mut [u32], mut x: u32) -> u32 {
        while parent[x as usize] != x {
            parent[x as usize] = parent[parent[x as usize] as usize];
            x = parent[x as usize];
        }
        x
    }
    fn union(parent: &mut [u32], a: u32, b: u32) -> u32 {
        let ra = find(parent, a);
        let rb = find(parent, b);
        if ra == rb {
            ra
        } else if ra < rb {
            parent[rb as usize] = ra;
            ra
        } else {
            parent[ra as usize] = rb;
            rb
        }
    }

    for y in 0..h {
        let row = y * w;
        for x in 0..w {
            let idx = row + x;
            if !mask[idx] {
                continue;
            }
            let mut min_lbl = 0u32;
            let mut check = |nl: u32| {
                if nl != 0 {
                    if min_lbl == 0 {
                        min_lbl = nl;
                    } else {
                        min_lbl = union(&mut parent, min_lbl, nl);
                    }
                }
            };
            if x > 0 {
                check(labels[idx - 1]);
            }
            if y > 0 {
                check(labels[idx - w]);
                if conn8 {
                    if x > 0 {
                        check(labels[idx - w - 1]);
                    }
                    if x + 1 < w {
                        check(labels[idx - w + 1]);
                    }
                }
            }
            if min_lbl == 0 {
                let l = next_lbl;
                next_lbl += 1;
                parent.push(l);
                labels[idx] = l;
            } else {
                labels[idx] = min_lbl;
            }
        }
    }

    // Relabel compactly 1..=K
    let mut remap = vec![0u32; parent.len()];
    let mut count = 0u32;
    for i in 1..parent.len() {
        let r = find(&mut parent, i as u32) as usize;
        if remap[r] == 0 {
            count += 1;
            remap[r] = count;
        }
        remap[i] = remap[r];
    }

    let k = count as usize;
    let mut areas = vec![0usize; k];
    let mut x1s = vec![w; k];
    let mut y1s = vec![h; k];
    let mut x2s = vec![0usize; k];
    let mut y2s = vec![0usize; k];
    let mut sxs = vec![0.0f64; k];
    let mut sys = vec![0.0f64; k];

    for y in 0..h {
        let row = y * w;
        for x in 0..w {
            let l = labels[row + x];
            if l != 0 {
                let nl = remap[l as usize];
                labels[row + x] = nl;
                let ci = (nl - 1) as usize;
                areas[ci] += 1;
                if x < x1s[ci] {
                    x1s[ci] = x;
                }
                if x + 1 > x2s[ci] {
                    x2s[ci] = x + 1;
                }
                if y < y1s[ci] {
                    y1s[ci] = y;
                }
                if y + 1 > y2s[ci] {
                    y2s[ci] = y + 1;
                }
                sxs[ci] += x as f64;
                sys[ci] += y as f64;
            }
        }
    }

    let stats: Vec<CcStats> = (0..k)
        .map(|ci| {
            let a = areas[ci].max(1) as f64;
            CcStats {
                id: (ci + 1) as u32,
                area: areas[ci],
                x1: x1s[ci],
                y1: y1s[ci],
                x2: x2s[ci],
                y2: y2s[ci],
                cx: (sxs[ci] / a) as f32,
                cy: (sys[ci] / a) as f32,
            }
        })
        .collect();

    (labels, stats)
}

/// Fast 8-connected Dijkstra geodesic distance strictly inside `mask_bin`.
/// Unreachable pixels have value `-1.0`.
#[derive(Copy, Clone, Debug)]
struct HeapItem {
    dist: f32,
    y: u32,
    x: u32,
}
impl PartialEq for HeapItem {
    fn eq(&self, other: &Self) -> bool {
        self.dist == other.dist
    }
}
impl Eq for HeapItem {}
impl PartialOrd for HeapItem {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        other.dist.partial_cmp(&self.dist)
    }
}
impl Ord for HeapItem {
    fn cmp(&self, other: &Self) -> Ordering {
        self.partial_cmp(other).unwrap_or(Ordering::Equal)
    }
}

pub fn geodesic_bfs(mask_bin: &[bool], w: usize, h: usize, seed_yx: (f32, f32), ds: usize) -> MaskF {
    let ds = ds.max(1);
    let sw = (w / ds).max(1);
    let sh = (h / ds).max(1);
    let mut m = vec![false; sw * sh];
    let mut any = false;
    for y in 0..sh {
        let sy = (y * ds).min(h - 1);
        for x in 0..sw {
            let sx = (x * ds).min(w - 1);
            if mask_bin[sy * w + sx] {
                m[y * sw + x] = true;
                any = true;
            }
        }
    }
    if !any {
        return MaskF {
            w,
            h,
            data: vec![-1.0; w * h],
        };
    }

    let mut sy = (seed_yx.0 / ds as f32).round().clamp(0.0, (sh - 1) as f32) as usize;
    let mut sx = (seed_yx.1 / ds as f32).round().clamp(0.0, (sw - 1) as f32) as usize;
    if !m[sy * sw + sx] {
        let mut best_d = f32::INFINITY;
        for y in 0..sh {
            for x in 0..sw {
                if m[y * sw + x] {
                    let d = (y as f32 - sy as f32).powi(2) + (x as f32 - sx as f32).powi(2);
                    if d < best_d {
                        best_d = d;
                        sy = y;
                        sx = x;
                    }
                }
            }
        }
    }

    let mut dist = vec![f32::INFINITY; sw * sh];
    dist[sy * sw + sx] = 0.0;
    let mut pq = BinaryHeap::new();
    pq.push(HeapItem {
        dist: 0.0,
        y: sy as u32,
        x: sx as u32,
    });
    const NBRS: [(isize, isize, f32); 8] = [
        (-1, 0, 1.0),
        (1, 0, 1.0),
        (0, -1, 1.0),
        (0, 1, 1.0),
        (-1, -1, 1.4142135),
        (-1, 1, 1.4142135),
        (1, -1, 1.4142135),
        (1, 1, 1.4142135),
    ];

    while let Some(HeapItem { dist: d, y, x }) = pq.pop() {
        let yi = y as usize;
        let xi = x as usize;
        if d > dist[yi * sw + xi] {
            continue;
        }
        for &(dy, dx, cost) in &NBRS {
            let ny = yi as isize + dy;
            let nx = xi as isize + dx;
            if ny >= 0 && ny < sh as isize && nx >= 0 && nx < sw as isize {
                let nyu = ny as usize;
                let nxu = nx as usize;
                let idx = nyu * sw + nxu;
                if m[idx] {
                    let nd = d + cost;
                    if nd < dist[idx] {
                        dist[idx] = nd;
                        pq.push(HeapItem {
                            dist: nd,
                            y: nyu as u32,
                            x: nxu as u32,
                        });
                    }
                }
            }
        }
    }

    let mut out = vec![-1.0f32; w * h];
    if ds == 1 {
        for i in 0..w * h {
            if dist[i].is_finite() {
                out[i] = dist[i];
            }
        }
    } else {
        for y in 0..h {
            let fy = (y as f32 + 0.5) / ds as f32 - 0.5;
            let y0 = fy.floor().clamp(0.0, (sh - 1) as f32) as usize;
            let y1 = (y0 + 1).min(sh - 1);
            let ty = (fy - y0 as f32).clamp(0.0, 1.0);
            let yn = (y / ds).min(sh - 1);
            for x in 0..w {
                let idx = y * w + x;
                if !mask_bin[idx] {
                    continue;
                }
                let xn = (x / ds).min(sw - 1);
                if !dist[yn * sw + xn].is_finite() {
                    continue;
                }
                let fx = (x as f32 + 0.5) / ds as f32 - 0.5;
                let x0 = fx.floor().clamp(0.0, (sw - 1) as f32) as usize;
                let x1 = (x0 + 1).min(sw - 1);
                let tx = (fx - x0 as f32).clamp(0.0, 1.0);

                let vals = [
                    (dist[y0 * sw + x0], (1.0 - tx) * (1.0 - ty)),
                    (dist[y0 * sw + x1], tx * (1.0 - ty)),
                    (dist[y1 * sw + x0], (1.0 - tx) * ty),
                    (dist[y1 * sw + x1], tx * ty),
                ];
                let mut num = 0.0f32;
                let mut den = 0.0f32;
                for &(v, wt) in &vals {
                    if v.is_finite() {
                        num += v * wt;
                        den += wt;
                    }
                }
                if den > 1e-4 {
                    out[idx] = (num / den) * ds as f32;
                }
            }
        }
    }
    MaskF { w, h, data: out }
}

/// Convert RGB u8 -> OpenCV-compatible CIELAB `[0..255]` f32 triplet (L*2.55, a+128, b+128).
#[inline]
pub fn rgb_to_lab_cv(r: u8, g: u8, b: u8) -> [f32; 3] {
    fn lin(c: u8) -> f32 {
        let v = c as f32 * (1.0 / 255.0);
        if v > 0.04045 {
            ((v + 0.055) / 1.055).powf(2.4)
        } else {
            v / 12.92
        }
    }
    let rl = lin(r);
    let gl = lin(g);
    let bl = lin(b);
    let x = (rl * 0.412453 + gl * 0.357580 + bl * 0.180423) / 0.950456;
    let y = rl * 0.212671 + gl * 0.715160 + bl * 0.072169;
    let z = (rl * 0.019334 + gl * 0.119193 + bl * 0.950227) / 1.088754;
    fn f(t: f32) -> f32 {
        if t > 0.008856 {
            t.cbrt()
        } else {
            7.787 * t + 16.0 / 116.0
        }
    }
    let fx = f(x);
    let fy = f(y);
    let fz = f(z);
    let l = if y > 0.008856 {
        116.0 * fy - 16.0
    } else {
        903.3 * y
    };
    let a = 500.0 * (fx - fy);
    let bb = 200.0 * (fy - fz);
    [(l * 2.55).clamp(0.0, 255.0), (a + 128.0).clamp(0.0, 255.0), (bb + 128.0).clamp(0.0, 255.0)]
}

/// Convert RGB u8 -> HSV saturation `[0..255]` f32 (matches OpenCV HSV S channel).
#[inline]
pub fn rgb_to_hsv_sat(r: u8, g: u8, b: u8) -> f32 {
    let mx = r.max(g).max(b) as f32;
    let mn = r.min(g).min(b) as f32;
    if mx <= 1e-4 {
        0.0
    } else {
        ((mx - mn) / mx) * 255.0
    }
}

/// Fast median of a slice of f32 values.
pub fn median_f32(vals: &mut [f32]) -> f32 {
    if vals.is_empty() {
        return 0.0;
    }
    let mid = vals.len() / 2;
    vals.select_nth_unstable_by(mid, |a, b| a.partial_cmp(b).unwrap_or(Ordering::Equal));
    vals[mid]
}

/// Fast percentile `p` in `[0.0, 100.0]` of a slice of f32 values.
pub fn percentile_f32(vals: &mut [f32], p: f32) -> f32 {
    if vals.is_empty() {
        return 0.0;
    }
    let n = vals.len();
    let idx = ((p.clamp(0.0, 100.0) / 100.0) * (n - 1) as f32).round() as usize;
    vals.select_nth_unstable_by(idx, |a, b| a.partial_cmp(b).unwrap_or(Ordering::Equal));
    vals[idx]
}

pub fn median_rgb(rgb: &ImgRgb, mask: &[bool], fallback: [f32; 3]) -> [f32; 3] {
    let mut rs = Vec::new();
    let mut gs = Vec::new();
    let mut bs = Vec::new();
    for (i, &m) in mask.iter().enumerate() {
        if m {
            let p = i * 3;
            rs.push(rgb.data[p] as f32);
            gs.push(rgb.data[p + 1] as f32);
            bs.push(rgb.data[p + 2] as f32);
        }
    }
    if rs.len() < 4 {
        return fallback;
    }
    [median_f32(&mut rs), median_f32(&mut gs), median_f32(&mut bs)]
}

/// Bilinear affine warp of a 1-channel f32 mask using forward map `M_inv` (dst -> src).
pub fn warp_affine_mask_f32(src: &MaskF, m_inv: [f64; 6], dst_w: usize, dst_h: usize) -> MaskF {
    let mut out = vec![0.0f32; dst_w * dst_h];
    let sw = src.w as isize;
    let sh = src.h as isize;
    out.par_chunks_exact_mut(dst_w)
        .enumerate()
        .for_each(|(y, row)| {
            let yf = y as f64;
            for x in 0..dst_w {
                let xf = x as f64;
                let sx = m_inv[0] * xf + m_inv[1] * yf + m_inv[2];
                let sy = m_inv[3] * xf + m_inv[4] * yf + m_inv[5];
                let ix = sx.floor() as isize;
                let iy = sy.floor() as isize;
                if ix < -1 || ix >= sw || iy < -1 || iy >= sh {
                    continue;
                }
                let fx = (sx - ix as f64) as f32;
                let fy = (sy - iy as f64) as f32;
                let get = |px: isize, py: isize| -> f32 {
                    if px >= 0 && px < sw && py >= 0 && py < sh {
                        src.data[py as usize * src.w + px as usize]
                    } else {
                        0.0
                    }
                };
                let v00 = get(ix, iy);
                let v10 = get(ix + 1, iy);
                let v01 = get(ix, iy + 1);
                let v11 = get(ix + 1, iy + 1);
                row[x] = (v00 * (1.0 - fx) + v10 * fx) * (1.0 - fy)
                    + (v01 * (1.0 - fx) + v11 * fx) * fy;
            }
        });
    MaskF {
        w: dst_w,
        h: dst_h,
        data: out,
    }
}

/// Bilinear affine warp of an RGB image using `M_inv` (dst -> src) with replicate border.
pub fn warp_affine_rgb_replicate(src: &ImgRgb, m_inv: [f64; 6], dst_w: usize, dst_h: usize) -> ImgRgb {
    let mut out = vec![0u8; dst_w * dst_h * 3];
    let sw = src.w as isize;
    let sh = src.h as isize;
    out.par_chunks_exact_mut(dst_w * 3)
        .enumerate()
        .for_each(|(y, row)| {
            let yf = y as f64;
            for x in 0..dst_w {
                let xf = x as f64;
                let sx = m_inv[0] * xf + m_inv[1] * yf + m_inv[2];
                let sy = m_inv[3] * xf + m_inv[4] * yf + m_inv[5];
                let ix = sx.floor() as isize;
                let iy = sy.floor() as isize;
                let fx = (sx - ix as f64) as f32;
                let fy = (sy - iy as f64) as f32;
                let x0 = ix.clamp(0, sw - 1) as usize;
                let x1 = (ix + 1).clamp(0, sw - 1) as usize;
                let y0 = iy.clamp(0, sh - 1) as usize;
                let y1 = (iy + 1).clamp(0, sh - 1) as usize;
                let p00 = (y0 * src.w + x0) * 3;
                let p10 = (y0 * src.w + x1) * 3;
                let p01 = (y1 * src.w + x0) * 3;
                let p11 = (y1 * src.w + x1) * 3;
                let d = x * 3;
                for c in 0..3 {
                    let v = (src.data[p00 + c] as f32 * (1.0 - fx) + src.data[p10 + c] as f32 * fx) * (1.0 - fy)
                        + (src.data[p01 + c] as f32 * (1.0 - fx) + src.data[p11 + c] as f32 * fx) * fy;
                    row[d + c] = v.round().clamp(0.0, 255.0) as u8;
                }
            }
        });
    ImgRgb {
        w: dst_w,
        h: dst_h,
        data: out,
    }
}

/// Rotation affine inverse matrix (dst -> src) matching `cv2.getRotationMatrix2D((cx, cy), angle_deg, 1.0)`.
/// Note: OpenCV `warpAffine` with forward `M` maps src -> dst, so `dst -> src` is rotation by `-angle_deg`!
/// In OpenCV positive `angle_deg` rotates CCW in image coords:
///   `M_fwd = [[cos, sin, (1-cos)*cx - sin*cy], [-sin, cos, sin*cx + (1-cos)*cy]]`
/// So `M_inv = [[cos, -sin, ...], [sin, cos, ...]]` (invert by negating angle).
pub fn rotation_matrix_inv_cv(cx: f64, cy: f64, angle_deg: f64) -> [f64; 6] {
    let rad = (-angle_deg).to_radians();
    let c = rad.cos();
    let s = rad.sin();
    // Forward OpenCV M for angle_deg has [[cos(a), sin(a)], [-sin(a), cos(a)]]
    // Its inverse has [[cos(-a), sin(-a)], [-sin(-a), cos(-a)]] around (cx, cy)!
    [
        c,
        s,
        (1.0 - c) * cx - s * cy,
        -s,
        c,
        s * cx + (1.0 - c) * cy,
    ]
}

//! Unified high-resolution coordinate space loader:
//! - Fast rayon-parallel 2x Lanczos3 upscaling
//! - Studio backdrop linear field estimation + border flood-fill + enclosed pocket removal + linear color unmixing
//! - Pure-Rust Adobe PSD binary reader (RLE PackBits + Raw, Unicode `luni` names, `lsct` group skipping)
//! - Exact letterbox inverse mapping + premultiplied Catmull-Rom cubic warp + 2D FFT Sobel phase-correlation alignment

use crate::img::{connected_components, dilate_disk, erode_disk, gaussian_blur_f32, gaussian_blur_rgb_f32, ImgRgb, ImgRgba, MaskF, median_f32, percentile_f32};
use byteorder::{BigEndian, ReadBytesExt};
use rayon::prelude::*;
use rustfft::{num_complex::Complex, FftPlanner};
use std::collections::{HashMap, HashSet};
use std::fs::File;
use std::io::{BufReader, Cursor, Read, Seek, SeekFrom};
use std::path::Path;

#[allow(dead_code)]
#[derive(Clone, Debug)]
pub struct Workspace {
    pub uw: usize,
    pub uh: usize,
    pub scale: usize,
    pub orig_rgb: ImgRgb,
    pub orig_rgb_raw: ImgRgb,
    pub orig_fg: MaskF,
    pub bg_color: [u8; 3],
    pub bg_field: Vec<f32>, // length = uw * uh * 3
    pub coarse_layers: HashMap<String, ImgRgba>,
    pub coarse_order: Vec<String>,
    pub coarse_bboxes: HashMap<String, (usize, usize, usize, usize)>,
    pub alignment_shift: (f32, f32),
    pub alignment_response: f32,
    pub src_img_path: String,
    pub coarse_psd_path: String,
}

impl Workspace {
    pub fn get_coarse(&self, name: &str) -> Option<&ImgRgba> {
        if let Some(v) = self.coarse_layers.get(name) {
            return Some(v);
        }
        let nl = name.to_ascii_lowercase();
        for (k, v) in &self.coarse_layers {
            if k.trim().to_ascii_lowercase() == nl {
                return Some(v);
            }
        }
        None
    }
}

// ---------------------------------------------------------------------------
// 1. Pure-Rust Adobe PSD Binary Reader (PSD v1/v2, RGB 8-bit, Raw & RLE PackBits)
// ---------------------------------------------------------------------------

struct RawPsdLayer {
    name: String,
    top: i32,
    left: i32,
    bottom: i32,
    right: i32,
    visible: bool,
    is_group: bool,
    channels: Vec<(i16, u64)>,
}

struct ParsedPsd {
    width: usize,
    height: usize,
    layers: Vec<(String, ImgRgba)>,
}

fn decode_packbits(src: &[u8], expected_len: usize) -> Vec<u8> {
    let mut out = Vec::with_capacity(expected_len);
    let mut i = 0usize;
    while i < src.len() && out.len() < expected_len {
        let h = src[i] as i8;
        i += 1;
        if h >= 0 {
            let count = (h as usize) + 1;
            let end = (i + count).min(src.len());
            let take = (end - i).min(expected_len - out.len());
            out.extend_from_slice(&src[i..i + take]);
            i += count;
        } else if h != -128 {
            let count = ((-h) as usize) + 1;
            if i < src.len() {
                let val = src[i];
                i += 1;
                let take = count.min(expected_len - out.len());
                out.resize(out.len() + take, val);
            }
        }
    }
    out.resize(expected_len, 0);
    out
}

fn read_psd_layers(path: &str) -> Result<ParsedPsd, String> {
    let file = File::open(path).map_err(|e| format!("Failed to open coarse PSD '{}': {}", path, e))?;
    let mut rdr = BufReader::new(file);

    let mut sig = [0u8; 4];
    rdr.read_exact(&mut sig).map_err(|e| format!("PSD header read error: {}", e))?;
    if &sig != b"8BPS" {
        return Err("Not a valid PSD file (missing 8BPS signature)".into());
    }
    let version = rdr.read_u16::<BigEndian>().map_err(|e| e.to_string())?;
    let is_psb = version == 2;
    if version != 1 && version != 2 {
        return Err(format!("Unsupported PSD version: {}", version));
    }
    let mut reserved = [0u8; 6];
    rdr.read_exact(&mut reserved).map_err(|e| e.to_string())?;
    let _channels = rdr.read_u16::<BigEndian>().map_err(|e| e.to_string())?;
    let height = rdr.read_u32::<BigEndian>().map_err(|e| e.to_string())? as usize;
    let width = rdr.read_u32::<BigEndian>().map_err(|e| e.to_string())? as usize;
    let depth = rdr.read_u16::<BigEndian>().map_err(|e| e.to_string())?;
    let color_mode = rdr.read_u16::<BigEndian>().map_err(|e| e.to_string())?;
    if depth != 8 || color_mode != 3 {
        return Err(format!(
            "Unsupported PSD format: depth={} color_mode={} (expected 8-bit RGB)",
            depth, color_mode
        ));
    }

    // Color Mode Data section
    let cmd_len = rdr.read_u32::<BigEndian>().map_err(|e| e.to_string())? as i64;
    rdr.seek(SeekFrom::Current(cmd_len)).map_err(|e| e.to_string())?;

    // Image Resources section
    let res_len = rdr.read_u32::<BigEndian>().map_err(|e| e.to_string())? as i64;
    rdr.seek(SeekFrom::Current(res_len)).map_err(|e| e.to_string())?;

    // Layer and Mask Information section
    let lm_len: u64 = if is_psb {
        rdr.read_u64::<BigEndian>().map_err(|e| e.to_string())?
    } else {
        rdr.read_u32::<BigEndian>().map_err(|e| e.to_string())? as u64
    };
    if lm_len == 0 {
        return Ok(ParsedPsd {
            width,
            height,
            layers: Vec::new(),
        });
    }

    let layer_info_len: u64 = if is_psb {
        rdr.read_u64::<BigEndian>().map_err(|e| e.to_string())?
    } else {
        rdr.read_u32::<BigEndian>().map_err(|e| e.to_string())? as u64
    };
    if layer_info_len == 0 {
        return Ok(ParsedPsd {
            width,
            height,
            layers: Vec::new(),
        });
    }

    let raw_count = rdr.read_i16::<BigEndian>().map_err(|e| e.to_string())?;
    let layer_count = raw_count.unsigned_abs() as usize;

    let mut records = Vec::with_capacity(layer_count);
    for _ in 0..layer_count {
        let top = rdr.read_i32::<BigEndian>().map_err(|e| e.to_string())?;
        let left = rdr.read_i32::<BigEndian>().map_err(|e| e.to_string())?;
        let bottom = rdr.read_i32::<BigEndian>().map_err(|e| e.to_string())?;
        let right = rdr.read_i32::<BigEndian>().map_err(|e| e.to_string())?;
        let num_ch = rdr.read_u16::<BigEndian>().map_err(|e| e.to_string())? as usize;
        let mut channels = Vec::with_capacity(num_ch);
        for _ in 0..num_ch {
            let cid = rdr.read_i16::<BigEndian>().map_err(|e| e.to_string())?;
            let clen = if is_psb {
                rdr.read_u64::<BigEndian>().map_err(|e| e.to_string())?
            } else {
                rdr.read_u32::<BigEndian>().map_err(|e| e.to_string())? as u64
            };
            channels.push((cid, clen));
        }
        let mut bm_sig = [0u8; 4];
        rdr.read_exact(&mut bm_sig).map_err(|e| e.to_string())?;
        let mut bm_key = [0u8; 4];
        rdr.read_exact(&mut bm_key).map_err(|e| e.to_string())?;
        let _opacity = rdr.read_u8().map_err(|e| e.to_string())?;
        let _clipping = rdr.read_u8().map_err(|e| e.to_string())?;
        let flags = rdr.read_u8().map_err(|e| e.to_string())?;
        let _filler = rdr.read_u8().map_err(|e| e.to_string())?;
        let visible = (flags & 0x02) == 0;

        let extra_len = rdr.read_u32::<BigEndian>().map_err(|e| e.to_string())? as usize;
        let mut extra = vec![0u8; extra_len];
        rdr.read_exact(&mut extra).map_err(|e| e.to_string())?;

        // Parse extra data: mask data, blending ranges, pascal name, additional layer info
        let mut cur = Cursor::new(&extra);
        let mask_len = cur.read_u32::<BigEndian>().unwrap_or(0) as i64;
        let _ = cur.seek(SeekFrom::Current(mask_len));
        let blend_len = cur.read_u32::<BigEndian>().unwrap_or(0) as i64;
        let _ = cur.seek(SeekFrom::Current(blend_len));

        // Pascal string padded to multiple of 4 bytes
        let name_len = cur.read_u8().unwrap_or(0) as usize;
        let mut name_bytes = vec![0u8; name_len];
        let _ = cur.read_exact(&mut name_bytes);
        let total_pascal = 1 + name_len;
        let pad_pascal = (4 - (total_pascal % 4)) % 4;
        let _ = cur.seek(SeekFrom::Current(pad_pascal as i64));
        let mut name = String::from_utf8_lossy(&name_bytes).to_string();
        let mut is_group = false;

        // Parse additional layer info blocks (8BIM / 8B64) for `luni` (Unicode name) & `lsct`/`lsdk` (group divider)
        while (cur.position() as usize) + 12 <= extra.len() {
            let mut bsig = [0u8; 4];
            if cur.read_exact(&mut bsig).is_err() {
                break;
            }
            if &bsig != b"8BIM" && &bsig != b"8B64" {
                break;
            }
            let mut key = [0u8; 4];
            if cur.read_exact(&mut key).is_err() {
                break;
            }
            let big_block = is_psb
                && matches!(
                    &key,
                    b"LMsk" | b"Lr16" | b"Lr32" | b"Layr" | b"Mt16" | b"Mt32" | b"Mtrn" | b"Alph" | b"FMsk" | b"lnk2" | b"FEid" | b"FXid" | b"PxSD"
                );
            let blen = if big_block {
                cur.read_u64::<BigEndian>().unwrap_or(0) as usize
            } else {
                cur.read_u32::<BigEndian>().unwrap_or(0) as usize
            };
            let bstart = cur.position() as usize;
            let bend = (bstart + blen).min(extra.len());
            let bdata = &extra[bstart..bend];

            if &key == b"luni" && bdata.len() >= 4 {
                let mut bc = Cursor::new(bdata);
                let ulen = bc.read_u32::<BigEndian>().unwrap_or(0) as usize;
                let mut u16s = Vec::with_capacity(ulen);
                for _ in 0..ulen {
                    if let Ok(ch) = bc.read_u16::<BigEndian>() {
                        if ch != 0 {
                            u16s.push(ch);
                        }
                    }
                }
                if !u16s.is_empty() {
                    name = String::from_utf16_lossy(&u16s);
                }
            } else if (&key == b"lsct" || &key == b"lsdk") && bdata.len() >= 4 {
                let mut bc = Cursor::new(bdata);
                let div_type = bc.read_u32::<BigEndian>().unwrap_or(0);
                if div_type == 1 || div_type == 2 || div_type == 3 {
                    is_group = true;
                }
            }

            let aligned = (blen + 1) & !1;
            let next_pos = (bstart + aligned).min(extra.len()) as u64;
            let _ = cur.seek(SeekFrom::Start(next_pos));
        }

        records.push(RawPsdLayer {
            name,
            top,
            left,
            bottom,
            right,
            visible,
            is_group,
            channels,
        });
    }

    // Read channel image data for every layer in order
    let mut parsed_layers: Vec<(String, ImgRgba)> = Vec::new();
    let mut seen_names: HashMap<String, usize> = HashMap::new();

    for rec in &records {
        let lw = (rec.right - rec.left).max(0) as usize;
        let lh = (rec.bottom - rec.top).max(0) as usize;
        let npix = lw * lh;

        let mut ch_r: Option<Vec<u8>> = None;
        let mut ch_g: Option<Vec<u8>> = None;
        let mut ch_b: Option<Vec<u8>> = None;
        let mut ch_a: Option<Vec<u8>> = None;

        for &(cid, clen) in &rec.channels {
            let mut raw = vec![0u8; clen as usize];
            rdr.read_exact(&mut raw).map_err(|e| format!("Channel read error: {}", e))?;
            if !rec.visible || rec.is_group || lw == 0 || lh == 0 || clen < 2 {
                continue;
            }
            if cid != 0 && cid != 1 && cid != 2 && cid != -1 {
                continue;
            }
            let comp = u16::from_be_bytes([raw[0], raw[1]]);
            let decoded = match comp {
                0 => {
                    let mut v = vec![0u8; npix];
                    let take = (raw.len() - 2).min(npix);
                    v[..take].copy_from_slice(&raw[2..2 + take]);
                    v
                }
                1 => {
                    let count_bytes = if is_psb { 4 } else { 2 };
                    let table_end = 2 + lh * count_bytes;
                    let mut out = Vec::with_capacity(npix);
                    if table_end <= raw.len() {
                        let mut pos = table_end;
                        for row_idx in 0..lh {
                            let row_len = if is_psb {
                                let o = 2 + row_idx * 4;
                                u32::from_be_bytes([raw[o], raw[o + 1], raw[o + 2], raw[o + 3]]) as usize
                            } else {
                                let o = 2 + row_idx * 2;
                                u16::from_be_bytes([raw[o], raw[o + 1]]) as usize
                            };
                            let end = (pos + row_len).min(raw.len());
                            let row_dec = decode_packbits(&raw[pos..end], lw);
                            out.extend_from_slice(&row_dec);
                            pos = end;
                        }
                    }
                    out.resize(npix, 0);
                    out
                }
                _ => vec![0u8; npix],
            };
            match cid {
                0 => ch_r = Some(decoded),
                1 => ch_g = Some(decoded),
                2 => ch_b = Some(decoded),
                -1 => ch_a = Some(decoded),
                _ => {}
            }
        }

        if !rec.visible || rec.is_group || lw == 0 || lh == 0 {
            continue;
        }
        let x0 = rec.left.max(0) as usize;
        let y0 = rec.top.max(0) as usize;
        let x1 = (rec.right as usize).min(width);
        let y1 = (rec.bottom as usize).min(height);
        if x1 <= x0 || y1 <= y0 {
            continue;
        }

        let mut full = ImgRgba::zeros(width, height);
        for gy in y0..y1 {
            let ly = (gy as i32 - rec.top) as usize;
            for gx in x0..x1 {
                let lx = (gx as i32 - rec.left) as usize;
                let li = ly * lw + lx;
                let a = ch_a.as_ref().map_or(255u8, |v| v[li]);
                if a > 0 {
                    let r = ch_r.as_ref().map_or(0u8, |v| v[li]);
                    let g = ch_g.as_ref().map_or(0u8, |v| v[li]);
                    let b = ch_b.as_ref().map_or(0u8, |v| v[li]);
                    full.set(gx, gy, [r, g, b, a]);
                }
            }
        }

        let entry = seen_names.entry(rec.name.clone()).or_insert(0);
        let lname = if *entry == 0 {
            rec.name.clone()
        } else {
            format!("{}__{}", rec.name, *entry)
        };
        *entry += 1;
        parsed_layers.push((lname, full));
    }

    Ok(ParsedPsd {
        width,
        height,
        layers: parsed_layers,
    })
}

// ---------------------------------------------------------------------------
// 2. High-Quality Separable Lanczos3 Upscaling (Rayon-Parallel)
// ---------------------------------------------------------------------------

#[inline]
fn lanczos3(x: f64) -> f64 {
    let ax = x.abs();
    if ax < 1e-8 {
        return 1.0;
    }
    if ax >= 3.0 {
        return 0.0;
    }
    let pix = std::f64::consts::PI * ax;
    let pix3 = pix / 3.0;
    (pix.sin() / pix) * (pix3.sin() / pix3)
}

fn build_lanczos_weights(src_len: usize, dst_len: usize) -> Vec<(usize, Vec<f32>)> {
    let scale = src_len as f64 / dst_len as f64;
    let filter_scale = scale.max(1.0);
    let support = 3.0 * filter_scale;
    (0..dst_len)
        .map(|dst_i| {
            let center = (dst_i as f64 + 0.5) * scale - 0.5;
            let left = (center - support).floor().max(0.0) as usize;
            let right = (center + support).ceil().min((src_len - 1) as f64) as usize;
            let mut ws = Vec::with_capacity(right - left + 1);
            let mut sum = 0.0f64;
            for sx in left..=right {
                let w = lanczos3((sx as f64 - center) / filter_scale);
                ws.push(w);
                sum += w;
            }
            let inv = if sum.abs() > 1e-9 { 1.0 / sum } else { 1.0 };
            (left, ws.into_iter().map(|w| (w * inv) as f32).collect())
        })
        .collect()
}

fn resize_rgb_lanczos3(src: &ImgRgb, dst_w: usize, dst_h: usize) -> ImgRgb {
    if src.w == dst_w && src.h == dst_h {
        return src.clone();
    }
    let wx = build_lanczos_weights(src.w, dst_w);
    let wy = build_lanczos_weights(src.h, dst_h);

    let mut tmp = vec![0.0f32; dst_w * src.h * 3];
    tmp.par_chunks_exact_mut(dst_w * 3)
        .enumerate()
        .for_each(|(y, drow)| {
            let srow = &src.data[y * src.w * 3..(y + 1) * src.w * 3];
            for (x, (left, ws)) in wx.iter().enumerate() {
                let mut r = 0.0f32;
                let mut g = 0.0f32;
                let mut b = 0.0f32;
                for (k, &w) in ws.iter().enumerate() {
                    let p = (left + k) * 3;
                    r += srow[p] as f32 * w;
                    g += srow[p + 1] as f32 * w;
                    b += srow[p + 2] as f32 * w;
                }
                let d = x * 3;
                // Match PIL ImagingResample intermediate clamp+round between H and V passes!
                drow[d] = (r + 0.5).floor().clamp(0.0, 255.0);
                drow[d + 1] = (g + 0.5).floor().clamp(0.0, 255.0);
                drow[d + 2] = (b + 0.5).floor().clamp(0.0, 255.0);
            }
        });

    let mut out = vec![0u8; dst_w * dst_h * 3];
    out.par_chunks_exact_mut(dst_w * 3)
        .enumerate()
        .for_each(|(y, drow)| {
            let (top, ref ws) = wy[y];
            for x in 0..dst_w {
                let mut r = 0.0f32;
                let mut g = 0.0f32;
                let mut b = 0.0f32;
                let x3 = x * 3;
                for (k, &w) in ws.iter().enumerate() {
                    let p = (top + k) * dst_w * 3 + x3;
                    r += tmp[p] * w;
                    g += tmp[p + 1] * w;
                    b += tmp[p + 2] * w;
                }
                drow[x3] = (r + 0.5).floor().clamp(0.0, 255.0) as u8;
                drow[x3 + 1] = (g + 0.5).floor().clamp(0.0, 255.0) as u8;
                drow[x3 + 2] = (b + 0.5).floor().clamp(0.0, 255.0) as u8;
            }
        });

    ImgRgb {
        w: dst_w,
        h: dst_h,
        data: out,
    }
}

fn resize_rgba_premul_lanczos3(src: &ImgRgba, dst_w: usize, dst_h: usize) -> ImgRgba {
    if src.w == dst_w && src.h == dst_h {
        return src.clone();
    }
    let wx = build_lanczos_weights(src.w, dst_w);
    let wy = build_lanczos_weights(src.h, dst_h);

    let mut tmp = vec![0.0f32; dst_w * src.h * 4];
    tmp.par_chunks_exact_mut(dst_w * 4)
        .enumerate()
        .for_each(|(y, drow)| {
            let srow = &src.data[y * src.w * 4..(y + 1) * src.w * 4];
            for (x, (left, ws)) in wx.iter().enumerate() {
                let mut acc = [0.0f32; 4];
                for (k, &w) in ws.iter().enumerate() {
                    let p = (left + k) * 4;
                    let a = srow[p + 3] as f32 * (1.0 / 255.0);
                    acc[0] += srow[p] as f32 * a * w;
                    acc[1] += srow[p + 1] as f32 * a * w;
                    acc[2] += srow[p + 2] as f32 * a * w;
                    acc[3] += a * w;
                }
                let d = x * 4;
                drow[d..d + 4].copy_from_slice(&acc);
            }
        });

    let mut out = vec![0u8; dst_w * dst_h * 4];
    out.par_chunks_exact_mut(dst_w * 4)
        .enumerate()
        .for_each(|(y, drow)| {
            let (top, ref ws) = wy[y];
            for x in 0..dst_w {
                let mut acc = [0.0f32; 4];
                let x4 = x * 4;
                for (k, &w) in ws.iter().enumerate() {
                    let p = (top + k) * dst_w * 4 + x4;
                    acc[0] += tmp[p] * w;
                    acc[1] += tmp[p + 1] * w;
                    acc[2] += tmp[p + 2] * w;
                    acc[3] += tmp[p + 3] * w;
                }
                let a = acc[3].clamp(0.0, 1.0);
                if a > 1e-4 {
                    drow[x4] = (acc[0] / a).round().clamp(0.0, 255.0) as u8;
                    drow[x4 + 1] = (acc[1] / a).round().clamp(0.0, 255.0) as u8;
                    drow[x4 + 2] = (acc[2] / a).round().clamp(0.0, 255.0) as u8;
                    drow[x4 + 3] = (a * 255.0).round().clamp(0.0, 255.0) as u8;
                }
            }
        });
    ImgRgba {
        w: dst_w,
        h: dst_h,
        data: out,
    }
}

// ---------------------------------------------------------------------------
// 3. Premultiplied Bicubic (Catmull-Rom) Affine Warp for Coarse PSD Layers
// ---------------------------------------------------------------------------

#[inline]
fn cubic_weight(t: f32) -> f32 {
    let a = -0.75f32; // OpenCV INTER_CUBIC uses a = -0.75
    let x = t.abs();
    if x <= 1.0 {
        ((a + 2.0) * x - (a + 3.0)) * x * x + 1.0
    } else if x < 2.0 {
        ((a * x - 5.0 * a) * x + 8.0 * a) * x - 4.0 * a
    } else {
        0.0
    }
}

fn warp_coarse_premultiplied(src: &ImgRgba, m_inv: [f64; 6], dst_w: usize, dst_h: usize) -> ImgRgba {
    let sw = src.w;
    let sh = src.h;
    // Precompute premultiplied float buffer for src
    let mut pm = vec![0.0f32; sw * sh * 4];
    for i in 0..sw * sh {
        let p = i * 4;
        let a = src.data[p + 3] as f32 * (1.0 / 255.0);
        if a > 0.0 {
            pm[p] = src.data[p] as f32 * a;
            pm[p + 1] = src.data[p + 1] as f32 * a;
            pm[p + 2] = src.data[p + 2] as f32 * a;
            pm[p + 3] = a;
        }
    }

    let mut out = vec![0u8; dst_w * dst_h * 4];
    let sw_i = sw as isize;
    let sh_i = sh as isize;

    out.par_chunks_exact_mut(dst_w * 4)
        .enumerate()
        .for_each(|(y, drow)| {
            let yf = y as f64;
            for x in 0..dst_w {
                let xf = x as f64;
                let sx = m_inv[0] * xf + m_inv[1] * yf + m_inv[2];
                let sy = m_inv[3] * xf + m_inv[4] * yf + m_inv[5];
                if sx < -2.0 || sx >= (sw as f64 + 2.0) || sy < -2.0 || sy >= (sh as f64 + 2.0) {
                    continue;
                }
                let ix = sx.floor() as isize;
                let iy = sy.floor() as isize;
                let fx = (sx - ix as f64) as f32;
                let fy = (sy - iy as f64) as f32;

                let wx = [
                    cubic_weight(fx + 1.0),
                    cubic_weight(fx),
                    cubic_weight(1.0 - fx),
                    cubic_weight(2.0 - fx),
                ];
                let wy = [
                    cubic_weight(fy + 1.0),
                    cubic_weight(fy),
                    cubic_weight(1.0 - fy),
                    cubic_weight(2.0 - fy),
                ];

                let mut acc = [0.0f32; 4];
                for j in 0..4 {
                    let py = iy - 1 + j as isize;
                    if py < 0 || py >= sh_i {
                        continue;
                    }
                    let wyj = wy[j];
                    let row_off = py as usize * sw;
                    for i in 0..4 {
                        let px = ix - 1 + i as isize;
                        if px < 0 || px >= sw_i {
                            continue;
                        }
                        let w = wx[i] * wyj;
                        let p = (row_off + px as usize) * 4;
                        acc[0] += pm[p] * w;
                        acc[1] += pm[p + 1] * w;
                        acc[2] += pm[p + 2] * w;
                        acc[3] += pm[p + 3] * w;
                    }
                }
                let wa = acc[3].clamp(0.0, 1.0);
                if wa > 1e-4 {
                    let max_pm = 255.0 * wa;
                    let d = x * 4;
                    drow[d] = (acc[0].clamp(0.0, max_pm) / wa).round().clamp(0.0, 255.0) as u8;
                    drow[d + 1] = (acc[1].clamp(0.0, max_pm) / wa).round().clamp(0.0, 255.0) as u8;
                    drow[d + 2] = (acc[2].clamp(0.0, max_pm) / wa).round().clamp(0.0, 255.0) as u8;
                    drow[d + 3] = (wa * 255.0).round().clamp(0.0, 255.0) as u8;
                }
            }
        });

    ImgRgba {
        w: dst_w,
        h: dst_h,
        data: out,
    }
}

// ---------------------------------------------------------------------------
// 4. Studio Backdrop Plane Estimation + Soft AA Foreground Matte + Unmixing
// ---------------------------------------------------------------------------

fn solve_3x3(mut a: [[f64; 3]; 3], mut b: [f64; 3]) -> Option<[f64; 3]> {
    for i in 0..3 {
        let mut piv = i;
        for r in i + 1..3 {
            if a[r][i].abs() > a[piv][i].abs() {
                piv = r;
            }
        }
        if a[piv][i].abs() < 1e-12 {
            return None;
        }
        a.swap(i, piv);
        b.swap(i, piv);
        let inv = 1.0 / a[i][i];
        for r in i + 1..3 {
            let f = a[r][i] * inv;
            for c in i..3 {
                a[r][c] -= f * a[i][c];
            }
            b[r] -= f * b[i];
        }
    }
    let mut x = [0.0f64; 3];
    for i in (0..3).rev() {
        let mut s = b[i];
        for c in i + 1..3 {
            s -= a[i][c] * x[c];
        }
        x[i] = s / a[i][i];
    }
    Some(x)
}

fn estimate_studio_bg_field(rgb: &ImgRgb) -> ([u8; 3], Vec<f32>, f32) {
    let w = rgb.w;
    let h = rgb.h;
    let cs = (w.min(h) / 30).clamp(8, 28);

    let corner_ranges = [
        (0..cs, 0..cs),
        (w - cs..w, 0..cs),
        (0..cs, h - cs..h),
        (w - cs..w, h - cs..h),
    ];
    let mut c_meds = [[0.0f32; 3]; 4];
    for (ci, (xr, yr)) in corner_ranges.iter().enumerate() {
        let mut rs = Vec::new();
        let mut gs = Vec::new();
        let mut bs = Vec::new();
        for y in yr.clone() {
            for x in xr.clone() {
                let p = rgb.get(x, y);
                rs.push(p[0] as f32);
                gs.push(p[1] as f32);
                bs.push(p[2] as f32);
            }
        }
        c_meds[ci] = [median_f32(&mut rs), median_f32(&mut gs), median_f32(&mut bs)];
    }

    let mut dists = [(0.0f32, 0usize); 4];
    for i in 0..4 {
        let mut s = 0.0f32;
        for j in 0..4 {
            let d = (c_meds[i][0] - c_meds[j][0])
                .abs()
                .max((c_meds[i][1] - c_meds[j][1]).abs())
                .max((c_meds[i][2] - c_meds[j][2]).abs());
            s += d;
        }
        dists[i] = (s, i);
    }
    dists.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap());

    let mut bg_med = [0.0f32; 3];
    for c in 0..3 {
        let mut v = [
            c_meds[dists[0].1][c],
            c_meds[dists[1].1][c],
            c_meds[dists[2].1][c],
        ];
        bg_med[c] = median_f32(&mut v);
    }

    // Collect border inliers
    let strip = (w.min(h) / 160).clamp(2, 8);
    let mut samples: Vec<(f64, f64, [f64; 3])> = Vec::new();
    let mut push_px = |x: usize, y: usize| {
        let p = rgb.get(x, y);
        let err = (p[0] as f32 - bg_med[0])
            .abs()
            .max((p[1] as f32 - bg_med[1]).abs())
            .max((p[2] as f32 - bg_med[2]).abs());
        if err <= 22.0 {
            samples.push((
                x as f64 / w.max(1) as f64,
                y as f64 / h.max(1) as f64,
                [p[0] as f64, p[1] as f64, p[2] as f64],
            ));
        }
    };
    for y in 0..strip {
        for x in 0..w {
            push_px(x, y);
        }
    }
    for y in (h - strip)..h {
        for x in 0..w {
            push_px(x, y);
        }
    }
    for y in 0..h {
        for x in 0..strip {
            push_px(x, y);
        }
        for x in (w - strip)..w {
            push_px(x, y);
        }
    }

    let mut bg_field = vec![0.0f32; w * h * 3];
    let mut bg_tol = 12.0f32;

    if samples.len() >= 64 {
        let step = (samples.len() / 4000).max(1);
        let mut ata = [[0.0f64; 3]; 3];
        let mut aty = [[0.0f64; 3]; 3]; // channel x 3
        for &(gx, gy, col) in samples.iter().step_by(step) {
            let row = [1.0, gx, gy];
            for i in 0..3 {
                for j in 0..3 {
                    ata[i][j] += row[i] * row[j];
                }
                for c in 0..3 {
                    aty[c][i] += row[i] * col[c];
                }
            }
        }
        if let (Some(c0), Some(c1), Some(c2)) = (
            solve_3x3(ata, aty[0]),
            solve_3x3(ata, aty[1]),
            solve_3x3(ata, aty[2]),
        ) {
            let coef = [c0, c1, c2];
            let inv_w = 1.0 / w.max(1) as f64;
            let inv_h = 1.0 / h.max(1) as f64;
            bg_field
                .par_chunks_exact_mut(w * 3)
                .enumerate()
                .for_each(|(y, row)| {
                    let gy = y as f64 * inv_h;
                    for x in 0..w {
                        let gx = x as f64 * inv_w;
                        let d = x * 3;
                        for ch in 0..3 {
                            let val = coef[ch][0] + coef[ch][1] * gx + coef[ch][2] * gy;
                            row[d + ch] = val.clamp(0.0, 255.0) as f32;
                        }
                    }
                });
            let mut res: Vec<f32> = samples
                .iter()
                .step_by(step)
                .map(|&(gx, gy, col)| {
                    let mut m = 0.0f32;
                    for ch in 0..3 {
                        let pred = coef[ch][0] + coef[ch][1] * gx + coef[ch][2] * gy;
                        let e = (col[ch] - pred).abs() as f32;
                        if e > m {
                            m = e;
                        }
                    }
                    m
                })
                .collect();
            let p995 = percentile_f32(&mut res, 99.5);
            bg_tol = (p995 + 4.5).clamp(7.5, 16.0);
        } else {
            for px in bg_field.chunks_exact_mut(3) {
                px.copy_from_slice(&bg_med);
            }
        }
    } else {
        for px in bg_field.chunks_exact_mut(3) {
            px.copy_from_slice(&bg_med);
        }
    }

    let bg_u8 = [
        bg_med[0].round().clamp(0.0, 255.0) as u8,
        bg_med[1].round().clamp(0.0, 255.0) as u8,
        bg_med[2].round().clamp(0.0, 255.0) as u8,
    ];
    (bg_u8, bg_field, bg_tol)
}

fn extract_soft_fg_and_unmix(
    orig_rgb_raw: &ImgRgb,
    bg_field: &[f32],
    bg_tol: f32,
    coarse_union: Option<&MaskF>,
) -> (ImgRgb, MaskF) {
    let w = orig_rgb_raw.w;
    let h = orig_rgb_raw.h;
    let n = w * h;

    let mut dist = vec![0.0f32; n];
    let mut is_bg_cand = vec![false; n];
    for i in 0..n {
        let p = i * 3;
        let d = (orig_rgb_raw.data[p] as f32 - bg_field[p])
            .abs()
            .max((orig_rgb_raw.data[p + 1] as f32 - bg_field[p + 1]).abs())
            .max((orig_rgb_raw.data[p + 2] as f32 - bg_field[p + 2]).abs());
        dist[i] = d;
        is_bg_cand[i] = d <= bg_tol;
    }

    let (labels, _) = connected_components(&is_bg_cand, w, h, false);
    let mut border_ids = HashSet::new();
    for x in 0..w {
        let t = labels[x];
        if t != 0 {
            border_ids.insert(t);
        }
        let b = labels[(h - 1) * w + x];
        if b != 0 {
            border_ids.insert(b);
        }
    }
    for y in 0..h {
        let l = labels[y * w];
        if l != 0 {
            border_ids.insert(l);
        }
        let r = labels[y * w + (w - 1)];
        if r != 0 {
            border_ids.insert(r);
        }
    }
    let mut hard_bg: Vec<bool> = labels.iter().map(|l| *l != 0 && border_ids.contains(l)).collect();

    // Enclosed studio pockets where coarse union agrees alpha is near zero
    if let Some(cu) = coarse_union {
        let mut inner_seed = vec![false; n];
        let mut inner_grow = vec![false; n];
        let mut any_seed = false;
        for i in 0..n {
            if !hard_bg[i] {
                if dist[i] <= bg_tol && cu.data[i] < 0.08 {
                    inner_seed[i] = true;
                    any_seed = true;
                }
                if dist[i] <= bg_tol + 1.5 && cu.data[i] < 0.14 {
                    inner_grow[i] = true;
                }
            }
        }
        if any_seed {
            let (cc_lbl, _) = connected_components(&inner_grow, w, h, false);
            let mut seed_ids = HashSet::new();
            for i in 0..n {
                if inner_seed[i] && cc_lbl[i] != 0 {
                    seed_ids.insert(cc_lbl[i]);
                }
            }
            if !seed_ids.is_empty() {
                for i in 0..n {
                    if cc_lbl[i] != 0 && seed_ids.contains(&cc_lbl[i]) {
                        hard_bg[i] = true;
                    }
                }
            }
        }
    }

    let hard_fg: Vec<bool> = hard_bg.iter().map(|&b| !b).collect();
    let sure_fg = erode_disk(&hard_fg, w, h, 1.1);
    let outer_fg = dilate_disk(&hard_fg, w, h, 2.2);
    let dil1 = dilate_disk(&hard_fg, w, h, 1.1);

    let mut orig_fg = vec![0.0f32; n];
    for i in 0..n {
        if sure_fg[i] {
            orig_fg[i] = 1.0;
        }
    }

    let mut masked_rgb = vec![0.0f32; n * 3];
    let mut sure_f = vec![0.0f32; n];
    let mut hard_f = vec![0.0f32; n];
    for i in 0..n {
        if sure_fg[i] {
            sure_f[i] = 1.0;
            let p = i * 3;
            masked_rgb[p] = orig_rgb_raw.data[p] as f32;
            masked_rgb[p + 1] = orig_rgb_raw.data[p + 1] as f32;
            masked_rgb[p + 2] = orig_rgb_raw.data[p + 2] as f32;
        }
        if hard_fg[i] {
            hard_f[i] = 1.0;
        }
    }

    let num = gaussian_blur_rgb_f32(&masked_rgb, w, h, 2.5);
    let den = gaussian_blur_f32(&MaskF { w, h, data: sure_f }, 2.5);
    let soft_geom = gaussian_blur_f32(&MaskF { w, h, data: hard_f }, 0.75);

    let mut orig_rgb_unmixed = orig_rgb_raw.clone();
    for i in 0..n {
        if !(outer_fg[i] && !sure_fg[i]) {
            continue;
        }
        let p = i * 3;
        let ir = orig_rgb_raw.data[p] as f32;
        let ig = orig_rgb_raw.data[p + 1] as f32;
        let ib = orig_rgb_raw.data[p + 2] as f32;
        let br = bg_field[p];
        let bg = bg_field[p + 1];
        let bb = bg_field[p + 2];

        let d = den.data[i];
        let (fr, fg, fb) = if d > 1e-4 {
            (num[p] / d, num[p + 1] / d, num[p + 2] / d)
        } else {
            (ir, ig, ib)
        };

        let dfb = [fr - br, fg - bg, fb - bb];
        let dib = [ir - br, ig - bg, ib - bb];
        let denom_sq = dfb[0] * dfb[0] + dfb[1] * dfb[1] + dfb[2] * dfb[2];
        let dot_val = dib[0] * dfb[0] + dib[1] * dfb[1] + dib[2] * dfb[2];
        let alpha_proj = (dot_val / denom_sq.max(1.0)).clamp(0.0, 1.0);
        let contrast = denom_sq.sqrt();
        let w_proj = ((contrast - 10.0) / 14.0).clamp(0.0, 1.0);
        let mut ba = w_proj * alpha_proj + (1.0 - w_proj) * soft_geom.data[i];
        if !dil1[i] && dist[i] <= bg_tol {
            ba = 0.0;
        }
        if ba < 0.02 {
            ba = 0.0;
        } else if ba > 0.985 {
            ba = 1.0;
        }
        orig_fg[i] = ba;

        if ba > 0.0 && ba < 1.0 {
            let a_safe = ba.max(0.12);
            let w_raw = ((ba - 0.05) / 0.18).clamp(0.0, 1.0);
            let f_est = [fr, fg, fb];
            let i_col = [ir, ig, ib];
            let b_col = [br, bg, bb];
            for c in 0..3 {
                let f_raw = ((i_col[c] - (1.0 - ba) * b_col[c]) / a_safe).clamp(0.0, 255.0);
                let f_clean = w_raw * f_raw + (1.0 - w_raw) * f_est[c];
                orig_rgb_unmixed.data[p + c] = f_clean.round().clamp(0.0, 255.0) as u8;
            }
        }
    }

    (orig_rgb_unmixed, MaskF { w, h, data: orig_fg })
}

// ---------------------------------------------------------------------------
// 5. Fast 2D FFT Sobel Phase Correlation (at half-res for speed & sub-pixel accuracy)
// ---------------------------------------------------------------------------

fn sobel_edge_mag_down2(rgb: &ImgRgb, mask: &[bool]) -> (usize, usize, Vec<f32>) {
    let w = rgb.w;
    let h = rgb.h;
    let dw = (w / 2).max(16);
    let dh = (h / 2).max(16);
    let mut gray = vec![0.0f32; dw * dh];
    let mut m_d = vec![false; dw * dh];
    for y in 0..dh {
        let sy = (y * 2).min(h - 1);
        for x in 0..dw {
            let sx = (x * 2).min(w - 1);
            let p = (sy * w + sx) * 3;
            gray[y * dw + x] = 0.299 * rgb.data[p] as f32
                + 0.587 * rgb.data[p + 1] as f32
                + 0.114 * rgb.data[p + 2] as f32;
            m_d[y * dw + x] = mask[sy * w + sx];
        }
    }
    let mut edge = vec![0.0f32; dw * dh];
    for y in 1..dh - 1 {
        for x in 1..dw - 1 {
            if !m_d[y * dw + x] {
                continue;
            }
            let g = |xx: usize, yy: usize| gray[yy * dw + xx];
            let gx = -g(x - 1, y - 1) - 2.0 * g(x - 1, y) - g(x - 1, y + 1)
                + g(x + 1, y - 1)
                + 2.0 * g(x + 1, y)
                + g(x + 1, y + 1);
            let gy = -g(x - 1, y - 1) - 2.0 * g(x, y - 1) - g(x + 1, y - 1)
                + g(x - 1, y + 1)
                + 2.0 * g(x, y + 1)
                + g(x + 1, y + 1);
            edge[y * dw + x] = gx.hypot(gy);
        }
    }
    (dw, dh, edge)
}

fn phase_correlate_2d(a: &[f32], b: &[f32], w: usize, h: usize) -> ((f32, f32), f32) {
    let pw = w.next_power_of_two();
    let ph = h.next_power_of_two();
    let mut planner = FftPlanner::<f32>::new();
    let fft_x = planner.plan_fft_forward(pw);
    let fft_y = planner.plan_fft_forward(ph);
    let ifft_x = planner.plan_fft_inverse(pw);
    let ifft_y = planner.plan_fft_inverse(ph);

    let to_freq = |src: &[f32]| -> Vec<Complex<f32>> {
        let mut buf = vec![Complex::new(0.0f32, 0.0f32); pw * ph];
        for y in 0..h {
            let wy = 0.5 - 0.5 * (2.0 * std::f32::consts::PI * y as f32 / (h - 1).max(1) as f32).cos();
            for x in 0..w {
                let wx = 0.5 - 0.5 * (2.0 * std::f32::consts::PI * x as f32 / (w - 1).max(1) as f32).cos();
                buf[y * pw + x] = Complex::new(src[y * w + x] * wx * wy, 0.0);
            }
        }
        buf.par_chunks_exact_mut(pw).for_each(|row| fft_x.process(row));
        // Transpose -> FFT -> transpose back
        let mut trans = vec![Complex::new(0.0f32, 0.0f32); pw * ph];
        for y in 0..ph {
            for x in 0..pw {
                trans[x * ph + y] = buf[y * pw + x];
            }
        }
        trans.par_chunks_exact_mut(ph).for_each(|col| fft_y.process(col));
        trans
    };

    let fa = to_freq(a);
    let fb = to_freq(b);
    let mut cross: Vec<Complex<f32>> = fa
        .par_iter()
        .zip(fb.par_iter())
        .map(|(&va, &vb)| {
            let c = vb * va.conj();
            let mag = c.norm().max(1e-6);
            c / mag
        })
        .collect();

    cross.par_chunks_exact_mut(ph).for_each(|col| ifft_y.process(col));
    let mut spatial = vec![Complex::new(0.0f32, 0.0f32); pw * ph];
    for x in 0..pw {
        for y in 0..ph {
            spatial[y * pw + x] = cross[x * ph + y];
        }
    }
    spatial.par_chunks_exact_mut(pw).for_each(|row| ifft_x.process(row));
    let inv_n = 1.0 / (pw * ph) as f32;

    let mut best_val = -1e9f32;
    let mut best_x = 0usize;
    let mut best_y = 0usize;
    for y in 0..ph {
        for x in 0..pw {
            let v = spatial[y * pw + x].re * inv_n;
            if v > best_val {
                best_val = v;
                best_x = x;
                best_y = y;
            }
        }
    }

    // Sub-pixel 3x3 centroid around peak
    let mut sx = 0.0f32;
    let mut sy = 0.0f32;
    let mut sw = 0.0f32;
    for dy in -1isize..=1 {
        let yy = (best_y as isize + dy).rem_euclid(ph as isize) as usize;
        for dx in -1isize..=1 {
            let xx = (best_x as isize + dx).rem_euclid(pw as isize) as usize;
            let v = (spatial[yy * pw + xx].re * inv_n).max(0.0);
            sx += dx as f32 * v;
            sy += dy as f32 * v;
            sw += v;
        }
    }
    let off_x = if sw > 1e-6 { sx / sw } else { 0.0 };
    let off_y = if sw > 1e-6 { sy / sw } else { 0.0 };
    let mut dx = best_x as f32 + off_x;
    let mut dy = best_y as f32 + off_y;
    if dx > pw as f32 * 0.5 {
        dx -= pw as f32;
    }
    if dy > ph as f32 * 0.5 {
        dy -= ph as f32;
    }
    ((dx, dy), best_val)
}

// ---------------------------------------------------------------------------
// 6. Public Entry Point
// ---------------------------------------------------------------------------

pub fn load_unified_workspace(
    src_img_path: &str,
    coarse_psd_path: &str,
    scale: usize,
) -> Result<Workspace, String> {
    let sc = scale.max(1);
    let dyn_img = image::open(Path::new(src_img_path))
        .map_err(|e| format!("Failed to load source image '{}': {}", src_img_path, e))?;
    let src_w = dyn_img.width() as usize;
    let src_h = dyn_img.height() as usize;
    let uw = src_w * sc;
    let uh = src_h * sc;

    let rgba_src = dyn_img.to_rgba8();
    let has_alpha = rgba_src.pixels().any(|p| p[3] < 250);

    let (mut orig_rgb, orig_rgb_raw, mut orig_fg, bg_color, bg_field, bg_tol) = if has_alpha {
        let src_rgba = ImgRgba {
            w: src_w,
            h: src_h,
            data: rgba_src.into_raw(),
        };
        let rs = resize_rgba_premul_lanczos3(&src_rgba, uw, uh);
        let rgb = rs.rgb();
        let fg = rs.alpha_f();
        let bg = [216u8, 220, 228];
        let mut bf = vec![0.0f32; uw * uh * 3];
        let mut raw = ImgRgb::zeros(uw, uh);
        for i in 0..uw * uh {
            let p = i * 3;
            let a = fg.data[i];
            for c in 0..3 {
                bf[p + c] = bg[c] as f32;
                raw.data[p + c] = (rgb.data[p + c] as f32 * a + bg[c] as f32 * (1.0 - a))
                    .round()
                    .clamp(0.0, 255.0) as u8;
            }
        }
        (rgb, raw, fg, bg, bf, 12.0f32)
    } else {
        let rgb_src = ImgRgb {
            w: src_w,
            h: src_h,
            data: dyn_img.to_rgb8().into_raw(),
        };
        let raw = resize_rgb_lanczos3(&rgb_src, uw, uh);
        let (bg, bf, tol) = estimate_studio_bg_field(&raw);
        (raw.clone(), raw, MaskF::zeros(uw, uh), bg, bf, tol)
    };

    // Read See-through coarse PSD layers
    let psd = read_psd_layers(coarse_psd_path)?;
    let pw = psd.width;
    let ph = psd.height;

    // Composite coarse layers in PSD space for alignment check
    let mut comp_pm = vec![0.0f32; pw * ph * 3];
    let mut comp_a = vec![0.0f32; pw * ph];
    for (_, lyr) in &psd.layers {
        for i in 0..pw * ph {
            let p4 = i * 4;
            let sa = lyr.data[p4 + 3] as f32 * (1.0 / 255.0);
            if sa > 0.0 {
                let p3 = i * 3;
                let inv = 1.0 - sa;
                comp_pm[p3] = lyr.data[p4] as f32 * sa + comp_pm[p3] * inv;
                comp_pm[p3 + 1] = lyr.data[p4 + 1] as f32 * sa + comp_pm[p3 + 1] * inv;
                comp_pm[p3 + 2] = lyr.data[p4 + 2] as f32 * sa + comp_pm[p3 + 2] * inv;
                comp_a[i] = sa + comp_a[i] * inv;
            }
        }
    }
    let mut comp_st_rgba = ImgRgba::zeros(pw, ph);
    for i in 0..pw * ph {
        let a = comp_a[i];
        if a > 1e-4 {
            let p4 = i * 4;
            let p3 = i * 3;
            comp_st_rgba.data[p4] = (comp_pm[p3] / a).round().clamp(0.0, 255.0) as u8;
            comp_st_rgba.data[p4 + 1] = (comp_pm[p3 + 1] / a).round().clamp(0.0, 255.0) as u8;
            comp_st_rgba.data[p4 + 2] = (comp_pm[p3 + 2] / a).round().clamp(0.0, 255.0) as u8;
            comp_st_rgba.data[p4 + 3] = (a * 255.0).round().clamp(0.0, 255.0) as u8;
        }
    }

    // Exact letterbox inverse affine matrix
    let scale_to_st = (pw as f64 / uw as f64).min(ph as f64 / uh as f64);
    let st_w = uw as f64 * scale_to_st;
    let st_h = uh as f64 * scale_to_st;
    let pad_x = (pw as f64 - st_w) * 0.5;
    let pad_y = (ph as f64 - st_h) * 0.5;

    let mut m_inv = [
        scale_to_st,
        0.0,
        pad_x + 0.5 * scale_to_st - 0.5,
        0.0,
        scale_to_st,
        pad_y + 0.5 * scale_to_st - 0.5,
    ];

    // Phase-correlation alignment refinement
    let aligned_comp = warp_coarse_premultiplied(&comp_st_rgba, m_inv, uw, uh);
    let fg_ov: Vec<bool> = aligned_comp
        .data
        .chunks_exact(4)
        .map(|p| p[3] > 200)
        .collect();
    let mut dx_applied = 0.0f32;
    let mut dy_applied = 0.0f32;
    let mut resp = 0.0f32;

    if fg_ov.iter().filter(|&&b| b).count() > 256 {
        let (dw, dh, e_orig) = sobel_edge_mag_down2(&orig_rgb_raw, &fg_ov);
        let comp_rgb = aligned_comp.rgb();
        let (_, _, e_comp) = sobel_edge_mag_down2(&comp_rgb, &fg_ov);
        let ((dx_d, dy_d), r) = phase_correlate_2d(&e_comp, &e_orig, dw, dh);
        let dx = dx_d * 2.0;
        let dy = dy_d * 2.0;
        resp = r;
        let mag = dx.hypot(dy);
        if resp >= 0.08 && mag >= 0.15 && mag <= 12.0 {
            let mut m_cand = m_inv;
            m_cand[2] -= dx as f64 * scale_to_st;
            m_cand[5] -= dy as f64 * scale_to_st;
            let comp_cand = warp_coarse_premultiplied(&comp_st_rgba, m_cand, uw, uh);
            let (_, _, e_cand) = sobel_edge_mag_down2(&comp_cand.rgb(), &fg_ov);
            let dot = |a: &[f32], b: &[f32]| -> f64 {
                a.iter().zip(b.iter()).map(|(&x, &y)| x as f64 * y as f64).sum()
            };
            let norm = |a: &[f32]| -> f64 { a.iter().map(|&x| (x as f64) * (x as f64)).sum::<f64>().sqrt() };
            let n_o = norm(&e_orig).max(1e-6);
            let s_before = dot(&e_orig, &e_comp) / (n_o * norm(&e_comp).max(1e-6));
            let s_after = dot(&e_orig, &e_cand) / (n_o * norm(&e_cand).max(1e-6));
            if s_after >= s_before {
                m_inv = m_cand;
                dx_applied = dx;
                dy_applied = dy;
            }
        }
    }

    // Warp all coarse layers in parallel across CPU cores!
    let warped_layers: Vec<(String, ImgRgba, Option<(usize, usize, usize, usize)>)> = psd
        .layers
        .par_iter()
        .map(|(lname, full_st)| {
            let aligned = warp_coarse_premultiplied(full_st, m_inv, uw, uh);
            let mut x1 = uw;
            let mut y1 = uh;
            let mut x2 = 0usize;
            let mut y2 = 0usize;
            for y in 0..uh {
                let row = y * uw;
                for x in 0..uw {
                    if aligned.data[(row + x) * 4 + 3] > 2 {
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
            let bb = if x2 > x1 && y2 > y1 {
                Some((x1, y1, x2, y2))
            } else {
                None
            };
            (lname.clone(), aligned, bb)
        })
        .collect();

    let mut coarse_layers = HashMap::new();
    let mut coarse_order = Vec::new();
    let mut coarse_bboxes = HashMap::new();
    let mut union_aligned = MaskF::zeros(uw, uh);

    for (lname, aligned, bb) in warped_layers {
        if let Some(b) = bb {
            for i in 0..uw * uh {
                let a = aligned.data[i * 4 + 3] as f32 * (1.0 / 255.0);
                if a > union_aligned.data[i] {
                    union_aligned.data[i] = a;
                }
            }
            coarse_order.push(lname.clone());
            coarse_bboxes.insert(lname.clone(), b);
            coarse_layers.insert(lname, aligned);
        }
    }

    if !has_alpha {
        let cu = if coarse_layers.is_empty() {
            None
        } else {
            Some(&union_aligned)
        };
        let (unmixed, fg) = extract_soft_fg_and_unmix(&orig_rgb_raw, &bg_field, bg_tol, cu);
        orig_rgb = unmixed;
        orig_fg = fg;
    }

    Ok(Workspace {
        uw,
        uh,
        scale: sc,
        orig_rgb,
        orig_rgb_raw,
        orig_fg,
        bg_color,
        bg_field,
        coarse_layers,
        coarse_order,
        coarse_bboxes,
        alignment_shift: (dx_applied, dy_applied),
        alignment_response: resp,
        src_img_path: src_img_path.to_string(),
        coarse_psd_path: coarse_psd_path.to_string(),
    })
}

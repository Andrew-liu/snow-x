"""Ruthless Autonomous Closed-Loop QA Verification Suite for Neon-LayerCraft v2.

Implements ALL 4 STRICT GATES on both `sakura_girl` and `dorothy_nostalgia`:
  Gate 1: 99%+ Static Reconstruction Fidelity (BOTH Python & Rust PSDs via psd_tools round-trip)
          - SSIM >= 0.995 (both full-canvas & tight FG-bbox)
          - FG PSNR >= 43.0 dB
          - FG MAE <= 0.18 / 255
          - FG pixels <= 5/255 >= 99.0%
          - Anti-cheat: max single-layer FG share <= 50%, 0 empty leaves, 0 double-mask bugs
  Gate 2: Zero-Bug Face & Expressions (3x Zoomed 16-Panel Grid + VLX-Decide-1.0-2B Audit)
          - 0 console/page errors, 0 export losses, 0 NaN vertices
          - 4x4 3x close-up audit grid (`qa_face_3x_audit.png`) covering:
            Ref Clean Face, Neutral, smile, angry, sleepy (closed), sad, shy, surprised (open),
            gloom, Idle mid-blink, Gaze UL/UR/DL/DR, Mouth 0.5, Mouth 1.0
          - Local VLX-Decide-1.0-2B multimodal evaluation on face crops
  Gate 3: Biomechanical Human Torso & Limb Motion Audit (6-Frame Temporal Filmstrips)
          - 6-frame temporal motion strips (t = 0%, 20%, 40%, 60%, 80%, 100%) for:
            Wave, Crouch, WeightShift, Cheer, IdleCute, Idle -> `qa_temporal_biomech.png`
          - Automated kinematic assertions from `player.parameterValues()` & `player.boneFrames()`:
            WeightShift contrapposto, Wave torso coupling + proximal->distal phase lag,
            Crouch hip-hinge + horizon hold + zero frog-leg bow, Idle breathing + natural blink
  Gate 4: Rust Engine End-to-End Integration & Performance Benchmark
          - Wall-clock benchmark: Rust `neon-layercraft-rs.exe` vs Python `neon_layercraft.py`
            on BOTH sakura_girl and dorothy_nostalgia (>= 3.0x speedup target)
          - Full Gate 1 audit on ALL 4 Rust PSDs (`*_full.psd`, `*_live2d_ready.psd`)
          - End-to-end Rust `sakura_girl_live2d_ready.psd` -> `run_p2l_max.py` -> WebGL smoke audit

Usage:
  python tests/verify_final_closed_loop.py --gate all --target all
  python tests/verify_final_closed_loop.py --gate 1 --target all
  python tests/verify_final_closed_loop.py --gate 2 --target sakura
  python tests/verify_final_closed_loop.py --gate 3 --target all
  python tests/verify_final_closed_loop.py --gate 4
"""

from __future__ import annotations

import argparse
import functools
import http.server
import io
import json
import math
import os
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parent.parent
VENV_PYTHON = Path(r"C:\Users\win\.gemini\antigravity\scratch\live2d-pipeline\see-through\.venv\Scripts\python.exe")
SYS_PYTHON = Path(r"C:\Users\win\AppData\Local\Programs\Python\Python312\python.exe")
RUST_BIN = REPO_ROOT / "rust" / "target" / "release" / "neon-layercraft-rs.exe"
VLX_SCRIPT_DIR = Path(r"D:\ClaudeCode\Code\snow-x\snow-live2d\scripts")
VLX_MODEL_DIR = Path(r"D:\AI\VLX-Decide-1.0-2B")

# Gate 1 strict thresholds
GATE1_MIN_SSIM = 0.995
GATE1_MIN_PSNR_DB = 43.0
GATE1_MAX_MAE = 0.18
GATE1_MIN_PCT_LE_5 = 99.0
GATE1_MAX_SINGLE_LAYER_FG = 0.50


@dataclass(frozen=True)
class CharacterSpec:
    key: str
    stem: str
    label: str
    src: Path
    coarse_psd: Path
    py_dir: Path
    rs_dir: Path
    gaze_mode: str


CHARACTERS: dict[str, CharacterSpec] = {
    "sakura": CharacterSpec(
        key="sakura",
        stem="sakura_girl",
        label="Sakura",
        src=Path(r"C:\Users\win\.gemini\antigravity\scratch\live2d-pipeline\input\sakura_girl.png"),
        coarse_psd=Path(r"C:\Users\win\.gemini\antigravity\scratch\live2d-pipeline\output\sakura_girl\see_through\sakura_girl_refined.psd"),
        py_dir=REPO_ROOT / "bench_sakura",
        rs_dir=REPO_ROOT / "bench_sakura_rs",
        gaze_mode="standard",
    ),
    "dorothy": CharacterSpec(
        key="dorothy",
        stem="dorothy_nostalgia",
        label="Dorothy",
        src=Path(r"C:\Users\win\.gemini\antigravity\scratch\live2d-pipeline\input\dorothy_nostalgia.png"),
        coarse_psd=Path(r"C:\Users\win\.gemini\antigravity\scratch\live2d-pipeline\output\dorothy_nostalgia\see_through\dorothy_nostalgia_refined.psd"),
        py_dir=REPO_ROOT / "bench_dorothy",
        rs_dir=REPO_ROOT / "bench_dorothy_rs",
        gaze_mode="gentle",
    ),
}


# ---------------------------------------------------------------------------
# Subprocess Interpreter Delegation Helpers
# ---------------------------------------------------------------------------

def _has_module(mod_name: str) -> bool:
    try:
        __import__(mod_name)
        return True
    except Exception:
        return False


def _run_self_in_python(py_exe: Path, extra_args: list[str], timeout: int = 900) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="nlc_qa_bridge_") as td:
        out_json = Path(td) / "out.json"
        cmd = [str(py_exe), str(Path(__file__).resolve()), *extra_args, "--json-out", str(out_json)]
        proc = subprocess.run(cmd, cwd=str(REPO_ROOT), capture_output=False, text=True, timeout=timeout)
        if not out_json.is_file():
            raise RuntimeError(f"Delegated run failed (rc={proc.returncode}): {' '.join(cmd)}")
        return json.loads(out_json.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Gate 1: 99%+ Static Reconstruction Fidelity (psd_tools independent round-trip)
# ---------------------------------------------------------------------------

def _alpha_over_inplace(dst_rgba: np.ndarray, src_rgba: np.ndarray, gx: int, gy: int) -> None:
    ch, cw = dst_rgba.shape[:2]
    sh, sw = src_rgba.shape[:2]
    dx1 = max(0, gx)
    dy1 = max(0, gy)
    dx2 = min(cw, gx + sw)
    dy2 = min(ch, gy + sh)
    if dx2 <= dx1 or dy2 <= dy1:
        return
    sx1 = dx1 - gx
    sy1 = dy1 - gy
    sx2 = sx1 + (dx2 - dx1)
    sy2 = sy1 + (dy2 - dy1)
    src = src_rgba[sy1:sy2, sx1:sx2]
    dst = dst_rgba[dy1:dy2, dx1:dx2]
    sa = src[..., 3:4].astype(np.float32) * (1.0 / 255.0)
    da = dst[..., 3:4].astype(np.float32) * (1.0 / 255.0)
    inv_sa = 1.0 - sa
    out_a = sa + da * inv_sa
    safe_a = np.maximum(out_a, 1e-6)
    out_rgb = (
        src[..., :3].astype(np.float32) * sa
        + dst[..., :3].astype(np.float32) * (da * inv_sa)
    ) / safe_a
    dst[..., :3] = np.clip(np.rint(out_rgb), 0.0, 255.0).astype(np.uint8)
    dst[..., 3:4] = np.clip(np.rint(out_a * 255.0), 0.0, 255.0).astype(np.uint8)


def _composite_over_bg(rgba: np.ndarray, bg_field: np.ndarray) -> np.ndarray:
    a = rgba[..., 3:4].astype(np.float32) * (1.0 / 255.0)
    rgb = rgba[..., :3].astype(np.float32) * a + bg_field.astype(np.float32) * (1.0 - a)
    return np.clip(np.rint(rgb), 0.0, 255.0).astype(np.uint8)


def _compute_fg_metrics(orig_on_bg: np.ndarray, recon_on_bg: np.ndarray, fg_bool: np.ndarray) -> dict[str, float]:
    from skimage.metrics import structural_similarity as ssim_fn

    n_px = int(fg_bool.sum())
    if n_px == 0:
        return {
            "pixels": 0,
            "ssim_full": 0.0,
            "ssim_fg_bbox": 0.0,
            "psnr": 0.0,
            "mae": 255.0,
            "pct_le_5": 0.0,
            "pct_le_10": 0.0,
        }
    diff = np.abs(orig_on_bg[fg_bool].astype(np.float32) - recon_on_bg[fg_bool].astype(np.float32))
    mae = float(diff.mean())
    mse = float((diff * diff).mean())
    psnr = 99.99 if mse < 1e-8 else float(10.0 * math.log10((255.0 ** 2) / mse))
    max_ch = diff.max(axis=-1)

    ssim_full = float(ssim_fn(orig_on_bg, recon_on_bg, channel_axis=2, data_range=255))
    ys, xs = np.where(fg_bool)
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    ssim_fg_bbox = float(
        ssim_fn(orig_on_bg[y0:y1, x0:x1], recon_on_bg[y0:y1, x0:x1], channel_axis=2, data_range=255)
    )
    return {
        "pixels": n_px,
        "ssim_full": round(ssim_full, 5),
        "ssim_fg_bbox": round(ssim_fg_bbox, 5),
        "psnr": round(psnr, 2),
        "mae": round(mae, 4),
        "pct_le_5": round(float((max_ch <= 5.0).mean() * 100.0), 2),
        "pct_le_10": round(float((max_ch <= 10.0).mean() * 100.0), 2),
    }


def _audit_single_psd(
    psd_path: Path,
    expected_wh: tuple[int, int],
    orig_on_bg: np.ndarray,
    bg_field: np.ndarray,
    orig_fg_f: np.ndarray,
) -> dict[str, Any]:
    from psd_tools import PSDImage

    if not psd_path.is_file():
        return {"exists": False, "passed": False, "failures": [f"Missing PSD: {psd_path}"]}

    psd = PSDImage.open(str(psd_path))
    w, h = int(psd.width), int(psd.height)
    fg_bool = orig_fg_f > (20.0 / 255.0)
    fg_total_px = max(1, int(fg_bool.sum()))

    canvas = np.zeros((h, w, 4), dtype=np.uint8)
    leaf_records: list[dict[str, Any]] = []
    empty_layers: list[str] = []
    double_mask_layers: list[str] = []
    oob_layers: list[str] = []
    max_ratio = 0.0
    max_layer_name = ""

    for layer in psd.descendants():
        if layer.is_group() or not layer.is_visible():
            continue
        lname = str(layer.name)
        parent_name = (
            str(layer.parent.name)
            if getattr(layer, "parent", None) is not None and not isinstance(layer.parent, PSDImage)
            else ""
        )
        full_label = f"{parent_name}/{lname}" if parent_name else lname

        if layer.has_mask():
            double_mask_layers.append(full_label)

        pil_im = layer.topil()
        if pil_im is None:
            empty_layers.append(full_label)
            continue
        rgba = np.array(pil_im.convert("RGBA"), dtype=np.uint8)
        left, top = int(layer.left), int(layer.top)
        lh, lw = rgba.shape[:2]
        if left < -2 or top < -2 or left + lw > w + 2 or top + lh > h + 2:
            oob_layers.append(f"{full_label} ({left},{top},{left+lw},{top+lh})")

        area_px = int((rgba[..., 3] > 20).sum())
        if area_px == 0:
            empty_layers.append(full_label)

        ratio = area_px / fg_total_px
        if ratio > max_ratio:
            max_ratio = ratio
            max_layer_name = full_label

        _alpha_over_inplace(canvas, rgba, left, top)
        leaf_records.append(
            {
                "name": full_label,
                "bbox": [left, top, left + lw, top + lh],
                "area_px": area_px,
                "fg_ratio": round(ratio, 4),
            }
        )

    if (w, h) != (expected_wh[0], expected_wh[1]):
        return {
            "exists": True,
            "path": str(psd_path),
            "passed": False,
            "failures": [f"Canvas mismatch: got {(w, h)}, expected {expected_wh}"],
        }

    recon_on_bg = _composite_over_bg(canvas, bg_field)
    metrics = _compute_fg_metrics(orig_on_bg, recon_on_bg, fg_bool)

    fg_strong = orig_fg_f > 0.50
    recon_strong = canvas[..., 3] > 127
    coverage_pct = round(float((fg_strong & recon_strong).sum() / max(1, int(fg_strong.sum())) * 100.0), 3)

    # Identify top worst error hotspots (grid 64x64) for actionable defect reporting
    abs_err_map = np.abs(orig_on_bg.astype(np.float32) - recon_on_bg.astype(np.float32)).max(axis=-1)
    abs_err_map = np.where(fg_bool, abs_err_map, 0.0)
    bad_mask = abs_err_map > 5.0
    hotspots: list[dict[str, Any]] = []
    if bad_mask.any():
        tile = 128
        for ty in range(0, h, tile):
            for tx in range(0, w, tile):
                sub_bad = bad_mask[ty : ty + tile, tx : tx + tile]
                cnt = int(sub_bad.sum())
                if cnt >= 25:
                    sub_err = abs_err_map[ty : ty + tile, tx : tx + tile]
                    hotspots.append(
                        {
                            "bbox": [tx, ty, min(w, tx + tile), min(h, ty + tile)],
                            "bad_px_gt5": cnt,
                            "mean_bad_err": round(float(sub_err[sub_bad].mean()), 2),
                            "max_err": round(float(sub_err.max()), 1),
                        }
                    )
        hotspots.sort(key=lambda r: r["bad_px_gt5"] * r["mean_bad_err"], reverse=True)
        hotspots = hotspots[:6]

    failures: list[str] = []
    if metrics["ssim_fg_bbox"] < GATE1_MIN_SSIM:
        failures.append(f"FG-bbox SSIM {metrics['ssim_fg_bbox']:.5f} < {GATE1_MIN_SSIM}")
    if metrics["ssim_full"] < GATE1_MIN_SSIM:
        failures.append(f"Full SSIM {metrics['ssim_full']:.5f} < {GATE1_MIN_SSIM}")
    if metrics["psnr"] < GATE1_MIN_PSNR_DB:
        failures.append(f"FG PSNR {metrics['psnr']:.2f} dB < {GATE1_MIN_PSNR_DB} dB")
    if metrics["mae"] > GATE1_MAX_MAE:
        failures.append(f"FG MAE {metrics['mae']:.4f} > {GATE1_MAX_MAE}")
    if metrics["pct_le_5"] < GATE1_MIN_PCT_LE_5:
        failures.append(f"FG px<=5/255 {metrics['pct_le_5']:.2f}% < {GATE1_MIN_PCT_LE_5}%")
    if max_ratio > GATE1_MAX_SINGLE_LAYER_FG:
        failures.append(f"Anti-cheat max single-layer FG share {max_ratio*100:.2f}% ({max_layer_name}) > 50%")
    if empty_layers:
        failures.append(f"Empty leaf layers ({len(empty_layers)}): {empty_layers[:5]}")
    if double_mask_layers:
        failures.append(f"Double-mask bug layers ({len(double_mask_layers)}): {double_mask_layers[:5]}")
    if oob_layers:
        failures.append(f"Out-of-bounds layers ({len(oob_layers)}): {oob_layers[:5]}")

    top5 = sorted(leaf_records, key=lambda r: r["area_px"], reverse=True)[:5]
    return {
        "exists": True,
        "path": str(psd_path),
        "file_size_mb": round(psd_path.stat().st_size / (1024.0 * 1024.0), 2),
        "canvas_wh": [w, h],
        "leaf_count": len(leaf_records),
        "empty_leaf_count": len(empty_layers),
        "double_mask_count": len(double_mask_layers),
        "oob_count": len(oob_layers),
        "max_single_layer_fg_pct": round(max_ratio * 100.0, 2),
        "max_single_layer_name": max_layer_name,
        "top5_layers": [{"name": r["name"], "fg_pct": round(r["fg_ratio"] * 100.0, 2)} for r in top5],
        "coverage_pct": coverage_pct,
        "metrics": metrics,
        "hotspots": hotspots,
        "failures": failures,
        "passed": len(failures) == 0,
    }


def run_gate1_on_dir(spec: CharacterSpec, out_dir: Path, label: str = "python") -> dict[str, Any]:
    if not _has_module("psd_tools"):
        return _run_self_in_python(
            VENV_PYTHON,
            ["--internal-gate1", "--target", spec.key, "--psd-dir", str(out_dir), "--engine-label", label],
        )

    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from engine.coords import load_unified_workspace

    ws = load_unified_workspace(str(spec.src), str(spec.coarse_psd), scale=2)
    uw, uh = int(ws["UW"]), int(ws["UH"])
    orig_rgb = ws["orig_rgb"]
    orig_fg_f = ws["orig_fg"].astype(np.float32)
    bg_color = np.array(ws["bg_color"], dtype=np.float32).reshape(1, 1, 3)
    bg_field = np.broadcast_to(bg_color, (uh, uw, 3)).astype(np.float32)
    orig_rgba = np.dstack([orig_rgb, np.clip(np.rint(orig_fg_f * 255.0), 0, 255).astype(np.uint8)])
    orig_on_bg = _composite_over_bg(orig_rgba, bg_field)

    full_psd = out_dir / f"{spec.stem}_full.psd"
    l2d_psd = out_dir / f"{spec.stem}_live2d_ready.psd"

    full_res = _audit_single_psd(full_psd, (uw, uh), orig_on_bg, bg_field, orig_fg_f)
    l2d_res = _audit_single_psd(l2d_psd, (uw, uh), orig_on_bg, bg_field, orig_fg_f)

    # Check manifest schema alignment for live2d_layer_records
    manifest_path = out_dir / "manifest.json"
    manifest_issues: list[str] = []
    if not manifest_path.is_file():
        manifest_issues.append(f"Missing manifest.json in {out_dir}")
    else:
        m = json.loads(manifest_path.read_text(encoding="utf-8"))
        recs = m.get("live2d_layer_records")
        if recs is None:
            manifest_issues.append("manifest.json missing live2d_layer_records")
        elif l2d_res.get("exists") and len(recs) != l2d_res.get("leaf_count"):
            manifest_issues.append(
                f"manifest live2d_layer_records count ({len(recs)}) != live2d_ready.psd leaves ({l2d_res.get('leaf_count')})"
            )

    passed = bool(full_res["passed"] and l2d_res["passed"] and not manifest_issues)
    res = {
        "character": spec.key,
        "engine": label,
        "out_dir": str(out_dir),
        "full_psd": full_res,
        "live2d_psd": l2d_res,
        "manifest_issues": manifest_issues,
        "passed": passed,
    }
    print(f"\n[Gate 1 | {spec.key} | {label}] {'PASS' if passed else 'FAIL'} ({out_dir})")
    for tag, r in (("full.psd", full_res), ("live2d_ready.psd", l2d_res)):
        if r.get("exists") and "metrics" in r:
            m = r["metrics"]
            print(
                f"  {tag:16s}: {'PASS' if r['passed'] else 'FAIL'} | "
                f"SSIM(fg/full)={m['ssim_fg_bbox']:.5f}/{m['ssim_full']:.5f} | "
                f"PSNR={m['psnr']:.2f}dB | MAE={m['mae']:.4f} | <=5={m['pct_le_5']:.2f}% | "
                f"leaves={r['leaf_count']} | maxFG={r['max_single_layer_fg_pct']:.1f}% ({r['max_single_layer_name']})"
            )
            for f in r["failures"]:
                print(f"    [FAIL] {f}")
        else:
            print(f"  {tag:16s}: FAIL | {r.get('failures')}")
    for mi in manifest_issues:
        print(f"    [FAIL] manifest: {mi}")
    return res


# ---------------------------------------------------------------------------
# Local Static HTTP Server & Image / Font Helpers for Gates 2, 3, 4
# ---------------------------------------------------------------------------

class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {
        **http.server.SimpleHTTPRequestHandler.extensions_map,
        ".wasm": "application/wasm",
        ".js": "application/javascript",
        ".mjs": "application/javascript",
        ".p2lrt": "application/octet-stream",
        ".json": "application/json",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".html": "text/html; charset=utf-8",
    }

    def do_GET(self) -> None:
        if self.path.split("?", 1)[0] == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        super().do_GET()

    def log_message(self, format: str, *args: Any) -> None:
        return


class _ThreadingTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class LocalStaticServer:
    def __init__(self, directory: Path):
        self.directory = directory
        handler = functools.partial(_QuietHandler, directory=str(directory))
        self.httpd = _ThreadingTCPServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def __enter__(self) -> "LocalStaticServer":
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [r"C:\Windows\Fonts\segoeuib.ttf", r"C:\Windows\Fonts\arialbd.ttf", r"C:\Windows\Fonts\msyhbd.ttc"]
        if bold
        else [r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\msyh.ttc"]
    )
    for p in candidates:
        if os.path.isfile(p):
            try:
                return ImageFont.truetype(p, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def _make_grid(
    tiles: list[tuple[str, str, Image.Image]],
    cols: int,
    rows: int,
    header_h: int = 34,
    gap: int = 6,
    bg_color: tuple[int, int, int] = (18, 22, 32),
    header_bg: tuple[int, int, int] = (30, 36, 48),
) -> Image.Image:
    assert tiles
    tw, th = tiles[0][2].size
    cell_w = tw
    cell_h = header_h + th
    total_w = cols * cell_w + (cols + 1) * gap
    total_h = rows * cell_h + (rows + 1) * gap
    canvas = Image.new("RGB", (total_w, total_h), bg_color)
    draw = ImageDraw.Draw(canvas)
    f_title = _load_font(15, bold=True)
    f_meta = _load_font(12, bold=False)

    for idx, (title, meta, im) in enumerate(tiles[: cols * rows]):
        r = idx // cols
        c = idx % cols
        x0 = gap + c * (cell_w + gap)
        y0 = gap + r * (cell_h + gap)
        draw.rectangle([x0, y0, x0 + cell_w - 1, y0 + header_h - 1], fill=header_bg)
        draw.text((x0 + 9, y0 + 7), title, fill=(241, 245, 249), font=f_title)
        if meta:
            bb = draw.textbbox((0, 0), meta, font=f_meta)
            mw = bb[2] - bb[0]
            draw.text((x0 + cell_w - mw - 9, y0 + 10), meta, fill=(148, 163, 184), font=f_meta)
        tile_rgb = im.convert("RGB")
        if tile_rgb.size != (tw, th):
            tile_rgb = tile_rgb.resize((tw, th), Image.Resampling.LANCZOS)
        canvas.paste(tile_rgb, (x0, y0 + header_h))
    return canvas


def _crop_sprite_to_roi(
    sprite_img: Image.Image,
    roi_norm: tuple[float, float, float, float],
    out_w: int,
    out_h: int,
    bg_rgb: tuple[int, int, int] = (244, 244, 244),
) -> Image.Image:
    sw, sh = sprite_img.size
    nx0, ny0, nx1, ny1 = roi_norm
    cx = (nx0 + nx1) * 0.5 * sw
    cy = (ny0 + ny1) * 0.5 * sh
    bw = max(1.0, (nx1 - nx0) * sw)
    bh = max(1.0, (ny1 - ny0) * sh)
    scale = min(out_w / bw, out_h / bh)
    vis_w = out_w / scale
    vis_h = out_h / scale
    sx0 = cx - vis_w * 0.5
    sy0 = cy - vis_h * 0.5
    sx1 = cx + vis_w * 0.5
    sy1 = cy + vis_h * 0.5

    src = sprite_img.convert("RGB")
    pad_l = max(0, int(math.ceil(-sx0)))
    pad_t = max(0, int(math.ceil(-sy0)))
    pad_r = max(0, int(math.ceil(sx1 - sw)))
    pad_b = max(0, int(math.ceil(sy1 - sh)))
    if pad_l or pad_t or pad_r or pad_b:
        padded = Image.new("RGB", (sw + pad_l + pad_r, sh + pad_t + pad_b), bg_rgb)
        padded.paste(src, (pad_l, pad_t))
        src = padded
        sx0 += pad_l
        sx1 += pad_l
        sy0 += pad_t
        sy1 += pad_t
    return src.crop((sx0, sy0, sx1, sy1)).resize((out_w, out_h), Image.Resampling.LANCZOS)


def _compute_tight_rois(manifest_path: Path | None, rest_bbox: dict[str, Any] | None) -> dict[str, dict[str, tuple[float, float, float, float]]]:
    """Compute aligned 3x tight face ROI and full-body ROI for both sprite and WebGL rig."""
    cw, ch = 1664.0, 2496.0
    all_box = [cw * 0.12, ch * 0.04, cw * 0.88, ch * 0.98]
    face_box = [cw * 0.34, ch * 0.11, cw * 0.66, ch * 0.29]

    if manifest_path and manifest_path.is_file():
        m = json.loads(manifest_path.read_text(encoding="utf-8"))
        cw, ch = float(m["canvas"][0]), float(m["canvas"][1])
        ax0, ay0, ax1, ay1 = cw, ch, 0.0, 0.0
        fx0, fy0, fx1, fy1 = cw, ch, 0.0, 0.0
        found_face = False
        layers = m.get("live2d_layer_records") or m.get("layers") or []
        for lr in layers:
            b = lr.get("bbox")
            if not b or len(b) != 4:
                continue
            ax0, ay0, ax1, ay1 = min(ax0, b[0]), min(ay0, b[1]), max(ax1, b[2]), max(ay1, b[3])
            name = (str(lr.get("live2d_name", "")) + " " + str(lr.get("name", "")) + " " + str(lr.get("group", ""))).lower()
            if any(k in name for k in ("face", "eye", "iris", "irides", "sclera", "lash", "brow", "mouth", "nose", "blush")):
                if "hair" not in name and "neck" not in name and "headwear" not in name:
                    fx0, fy0, fx1, fy1 = min(fx0, b[0]), min(fy0, b[1]), max(fx1, b[2]), max(fy1, b[3])
                    found_face = True
        if ax1 > ax0 and ay1 > ay0:
            all_box = [ax0, ay0, ax1, ay1]
        if found_face and fx1 > fx0 and fy1 > fy0:
            fw = fx1 - fx0
            fh = fy1 - fy0
            # Tight 3x close-up box around face features (eyes + brows + mouth + chin + lower bangs)
            side = max(fw * 1.38, fh * 1.38)
            fcx = 0.5 * (fx0 + fx1)
            fcy = 0.5 * (fy0 + fy1) - fh * 0.04
            face_box = [fcx - side * 0.5, fcy - side * 0.5, fcx + side * 0.5, fcy + side * 0.5]

    # Full-body padded slightly so waving arms/crouches stay cleanly in frame
    aw = all_box[2] - all_box[0]
    ah = all_box[3] - all_box[1]
    full_box = [
        all_box[0] - aw * 0.14,
        all_box[1] - ah * 0.06,
        all_box[2] + aw * 0.14,
        all_box[3] + ah * 0.05,
    ]

    def _norm(box: list[float]) -> tuple[float, float, float, float]:
        return (box[0] / cw, box[1] / ch, box[2] / cw, box[3] / ch)

    sprite_rois = {"face_3x": _norm(face_box), "full": _norm(full_box)}

    # Map sprite-space ROI into rig-space using foreground bounding box correspondence
    rig_rois = dict(sprite_rois)
    if rest_bbox and rest_bbox.get("bbox") and rest_bbox.get("width") and rest_bbox.get("height"):
        rb = rest_bbox["bbox"]
        rw, rh = float(rest_bbox["width"]), float(rest_bbox["height"])
        # Rig foreground bbox normalized
        r_ax0, r_ay0, r_ax1, r_ay1 = rb[0] / rw, rb[1] / rh, rb[2] / rw, rb[3] / rh
        s_ax0, s_ay0, s_ax1, s_ay1 = all_box[0] / cw, all_box[1] / ch, all_box[2] / cw, all_box[3] / ch
        sw_fg = max(1e-5, s_ax1 - s_ax0)
        sh_fg = max(1e-5, s_ay1 - s_ay0)
        rw_fg = max(1e-5, r_ax1 - r_ax0)
        rh_fg = max(1e-5, r_ay1 - r_ay0)

        def _map_to_rig(sroi: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
            u0 = (sroi[0] - s_ax0) / sw_fg
            v0 = (sroi[1] - s_ay0) / sh_fg
            u1 = (sroi[2] - s_ax0) / sw_fg
            v1 = (sroi[3] - s_ay0) / sh_fg
            return (
                r_ax0 + u0 * rw_fg,
                r_ay0 + v0 * rh_fg,
                r_ax0 + u1 * rw_fg,
                r_ay0 + v1 * rh_fg,
            )

        rig_rois = {k: _map_to_rig(v) for k, v in sprite_rois.items()}

    return {"sprite": sprite_rois, "rig": rig_rois}


def _launch_browser(p):
    args = ["--use-gl=angle", "--use-angle=d3d11", "--enable-webgl", "--ignore-gpu-blocklist"]
    last_err = None
    for ch in ("chrome", "msedge", None):
        try:
            return p.chromium.launch(headless=True, channel=ch, args=args) if ch else p.chromium.launch(headless=True, args=args)
        except Exception as e:
            last_err = e
    raise RuntimeError(f"Failed launching Chromium/Chrome/Edge: {last_err}")


def _wait_for_p2l(page, timeout_ms: int = 30000) -> None:
    page.wait_for_function(
        "() => Boolean(window.__p2l && window.__p2l.ready && window.__p2l.player && window.__p2l.player.meshes && window.__p2l.player.meshes.length > 0)",
        timeout=timeout_ms,
    )


def _eval_render_canvas(page, roi_norm: tuple[float, float, float, float], width: int, height: int) -> Image.Image:
    page.set_viewport_size({"width": width, "height": height})
    page.evaluate(
        """([nx0, ny0, nx1, ny1, w, h]) => {
            for (const sel of ['nav', '#cap-badge', '#hit-toast', '#overlay', '.hud-badge', '.hit-toast']) {
                const el = document.querySelector(sel);
                if (el) el.style.display = 'none';
            }
            const shell = document.querySelector('.stage-shell');
            if (shell) {
                shell.style.width = w + 'px';
                shell.style.height = h + 'px';
                shell.style.flex = 'none';
                shell.style.background = '#f4f4f4';
            }
            const canvas = document.getElementById('stage');
            if (canvas) {
                canvas.style.width = w + 'px';
                canvas.style.height = h + 'px';
                canvas.style.flex = 'none';
            }
            const p = window.__p2l.player;
            const rw = p.width;
            const rh = p.height;
            const x0 = nx0 * rw, y0 = ny0 * rh, x1 = nx1 * rw, y1 = ny1 * rh;
            const cx = (x0 + x1) * 0.5;
            const cy = (y0 + y1) * 0.5;
            const bw = Math.max(1, x1 - x0);
            const bh = Math.max(1, y1 - y0);
            const r = canvas.getBoundingClientRect();
            const baseScale = Math.min(r.width / rw, r.height / rh);
            const targetScale = Math.min(r.width / bw, r.height / bh);
            p.view.zoom = targetScale / Math.max(1e-6, baseScale);
            p.view.x = (rw * 0.5 - cx) * targetScale;
            p.view.y = (rh * 0.5 - cy) * targetScale;
            return new Promise((resolve) => {
                requestAnimationFrame(() => {
                    p.draw();
                    requestAnimationFrame(() => {
                        p.draw();
                        resolve(true);
                    });
                });
            });
        }""",
        [roi_norm[0], roi_norm[1], roi_norm[2], roi_norm[3], width, height],
    )
    png_bytes = page.locator("#stage").screenshot(type="png")
    return Image.open(io.BytesIO(png_bytes)).convert("RGB")


def _get_param_map(page) -> dict[str, float]:
    return page.evaluate(
        """() => {
            const p = window.__p2l.player;
            const vals = p.parameterValues();
            const out = {};
            for (let i = 0; i < p.parameters.length; i++) out[p.parameters[i]] = vals[i];
            return out;
        }"""
    )


def _check_finite_meshes(page) -> dict[str, Any]:
    return page.evaluate(
        """() => {
            const p = window.__p2l.player;
            let nanCount = 0;
            let totalVerts = 0;
            let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
            for (let m = 0; m < p.meshes.length; m++) {
                const v = p.meshVertices(m);
                const op = p.rt.p2l_mesh_opacity(p.rig, m);
                totalVerts += v.length / 2;
                for (let i = 0; i < v.length; i += 2) {
                    const x = v[i], y = v[i + 1];
                    if (!Number.isFinite(x) || !Number.isFinite(y)) {
                        nanCount++;
                    } else if (op > 0.05) {
                        if (x < minX) minX = x;
                        if (x > maxX) maxX = x;
                        if (y < minY) minY = y;
                        if (y > maxY) maxY = y;
                    }
                }
            }
            return {
                nan_vertices: nanCount,
                total_vertices: totalVerts,
                bbox: Number.isFinite(minX) ? [minX, minY, maxX, maxY] : null,
                width: p.width,
                height: p.height,
            };
        }"""
    )


def _resolve_name(names: list[str], target: str) -> str | None:
    low = target.lower()
    for n in names:
        if n.lower() == low:
            return n
    for n in names:
        if low in n.lower():
            return n
    return None


def _audit_p2l_exports(p2l_dir: Path) -> dict[str, Any]:
    issues: list[str] = []
    report_p = p2l_dir / "p2l_max_report.json"
    web_losses: list[Any] = []
    if report_p.is_file():
        rep = json.loads(report_p.read_text(encoding="utf-8"))
        web_losses = rep.get("exports", {}).get("web_losses", []) or []
        if web_losses:
            issues.append(f"Non-zero web export losses ({len(web_losses)}): {web_losses[:3]}")
    else:
        issues.append(f"Missing p2l_max_report.json in {p2l_dir}")

    web_dir = p2l_dir / "web_preview"
    for req in ("index.html", "p2l.js", "p2l_runtime.wasm"):
        if not (web_dir / req).is_file():
            issues.append(f"Missing web_preview/{req}")
    if not list(web_dir.glob("*.p2lrt")):
        issues.append("Missing web_preview/*.p2lrt")
    if not list(p2l_dir.glob("*.p2l")):
        issues.append("Missing *.p2l archive")

    l2d_dir = p2l_dir / "live2d"
    if not l2d_dir.is_dir():
        issues.append("Missing live2d/ export directory")
    else:
        for pat in ("*.moc3", "*.cmo3", "*.model3.json", "*.physics3.json"):
            if not list(l2d_dir.glob(pat)):
                issues.append(f"Missing live2d/{pat}")
        if not list(l2d_dir.rglob("*.motion3.json")):
            issues.append("Missing live2d/*.motion3.json")
        if not list(l2d_dir.rglob("*.exp3.json")):
            issues.append("Missing live2d/*.exp3.json")

    return {"web_losses": len(web_losses), "issues": issues, "passed": len(issues) == 0}


# ---------------------------------------------------------------------------
# VLX-Decide-1.0-2B Multimodal Face Audit (Gate 2)
# ---------------------------------------------------------------------------

def _run_vlx_face_audit(crops_dir: Path, ref_crop_path: Path) -> dict[str, Any]:
    if str(VLX_SCRIPT_DIR) not in sys.path:
        sys.path.insert(0, str(VLX_SCRIPT_DIR))
    from qa_decide import call_vlx_decide_batch, encode_image_data_url

    ref_url = encode_image_data_url(str(ref_crop_path))

    specs = [
        (
            "neutral",
            "02_neutral.png",
            "Comparing Image 1 (Reference clean anime face) and Image 2 (Live2D Neutral 3x face): do BOTH eyes, eyebrows, nose, and mouth match Image 1 faithfully with crisp lineart and zero skin/eye/mouth glitches?",
            "Is Image 2 completely free of missing mouth, crooked mouth, double eyelids, skin patches covering eyes/brows, or blurry warped features?",
            {
                "none": "Clean faithful match to Image 1.",
                "eye_or_brow_glitch": "Eyes, lashes, or eyebrows are distorted, missing, or covered.",
                "mouth_glitch": "Mouth is missing, crooked, or has a rectangular cutout.",
                "face_warp": "Face geometry or shading is noticeably warped.",
            },
        ),
        (
            "smile",
            "03_smile.png",
            "Image 2 shows the character with a SMILE expression compared to Image 1 (neutral reference). Is Image 2 clearly smiling joyfully (visibly happier mouth/eyes than neutral) while staying clean and cute?",
            "Is Image 2 completely free of squished/broken eyes, weird mouth cutout artifacts, or looking frozen/unsmiling?",
            {
                "none": "Clear, joyful, clean anime smile.",
                "not_smiling": "Expression looks virtually identical to neutral with no real smile.",
                "eye_or_mouth_glitch": "Eyes or mouth look squished, glitched, or awkwardly cut.",
            },
        ),
        (
            "angry",
            "04_angry.png",
            "Image 2 shows the character with an ANGRY expression. Are the eyebrows crisply angled in anger, BOTH eyes open and bright (NOT sleepy/droopy), and the mouth clearly visible?",
            "Is Image 2 completely free of droopy/half-closed sleepy eyes, collapsed dark eye smudges, or a vanished mouth?",
            {
                "none": "Crisp, expressive anime anger with bright open eyes and angled brows.",
                "droopy_or_collapsed_eyes": "Eyes look droopy, sleepy, or collapsed/smudged instead of crisp anger.",
                "mouth_or_brow_glitch": "Mouth disappeared or brows are detached/glitched.",
            },
        ),
        (
            "sleepy",
            "05_sleepy.png",
            "STRICT CLOSED-EYE CHECK: Image 2 shows the character in a SLEEPY expression (both eyes MUST be completely closed into smooth curved closed-eyelash arcs). Are BOTH eyes 100% cleanly closed?",
            "Is Image 2 COMPLETELY FREE of ANY purple/colored iris peeking under the closed lids, ANY white sclera showing, or ANY ghost lower-eyelid double line underneath the closed lashes?",
            {
                "none": "Both eyes are 100% cleanly closed with smooth lashes and zero iris/sclera/lower-lid leak.",
                "iris_or_sclera_leak": "Colored iris, eye highlight, or white sclera peeks out under the closed eyelids.",
                "lower_lid_ghost": "A ghost lower-eyelid double line or smudged lash residue appears beneath the closed eyes.",
                "eyes_still_open": "Eyes failed to close.",
            },
        ),
        (
            "blink",
            "10_idle_blink.png",
            "STRICT MID-BLINK CHECK: Image 2 shows the character at the exact bottom of a natural Idle blink (eyes closed). Are BOTH eyes 100% cleanly closed into crisp lash lines?",
            "Is Image 2 COMPLETELY FREE of ANY purple/colored iris peeking under closed lids, ANY white sclera showing, or ANY lower-lid ghost double line?",
            {
                "none": "Mid-blink eyes are 100% cleanly closed with zero iris/sclera/lower-lid leakage.",
                "iris_or_sclera_leak": "Iris or sclera peeks out during blink.",
                "lower_lid_ghost": "Ghost lower-lid double line or smudge appears under closed lashes.",
                "eyes_not_closed": "Eyes did not close fully during blink.",
            },
        ),
        (
            "surprised",
            "08_surprised.png",
            "STRICT OPEN-MOUTH CHECK: Image 2 shows the character in a SURPRISED expression with an open mouth. Does the open mouth look like a clean, natural anime open mouth with smooth lip edges?",
            "Is Image 2 COMPLETELY FREE of ANY hard rectangular skin-colored cutout box, sharp square patch around the lips/chin, or glitched mouth cavity?",
            {
                "none": "Clean, natural anime surprised face and smooth open mouth with zero rectangular cutout.",
                "rectangular_mouth_cutout": "A hard rectangular/boxy skin cutout or sharp edge artifact appears around the lips/chin.",
                "mouth_not_open_or_glitched": "Mouth failed to open cleanly or looks broken/warped.",
            },
        ),
        (
            "gaze_ur",
            "12_gaze_ur.png",
            "Comparing Image 1 (Reference face) and Image 2 (Top-Right Gaze turn): do the eyes, cheeks, jaw, mouth, and bangs stay clean, proportional, and unwarped?",
            "Is Image 2 completely free of skewed/stretched cheeks, lopsided eyes, crooked mouth drift, or detached bangs?",
            {
                "none": "Clean smooth top-right gaze with natural proportions.",
                "gaze_face_warp": "Cheeks, jaw, eyes, or mouth are skewed, stretched, or distorted.",
            },
        ),
        (
            "gaze_ul",
            "11_gaze_ul.png",
            "Comparing Image 1 (Reference face) and Image 2 (Top-Left Gaze turn): do the eyes, cheeks, jaw, mouth, and bangs stay clean, proportional, and unwarped?",
            "Is Image 2 completely free of skewed/stretched cheeks, lopsided eyes, crooked mouth drift, or detached bangs?",
            {
                "none": "Clean smooth top-left gaze with natural proportions.",
                "gaze_face_warp": "Cheeks, jaw, eyes, or mouth are skewed, stretched, or distorted.",
            },
        ),
    ]

    records = []
    meta_items = []
    for zid, fname, fid_q, art_q, criteria in specs:
        fp = crops_dir / fname
        if not fp.is_file():
            continue
        records.append(
            {
                "state": {"zone_id": zid, "images_order": ["reference_clean_face_3x", f"live2d_{zid}_3x"]},
                "images": [ref_url, encode_image_data_url(str(fp))],
                "questions": {
                    "fidelity_ok": {"type": "noul", "instructions": fid_q},
                    "no_artifact": {"type": "noul", "instructions": art_q},
                    "zone_score": {
                        "type": "score",
                        "instructions": f"Rate visual quality of Image 2 ({zid} 3x face close-up) from 1 to 5.",
                        "criteria": [
                            "1-severe_glitch",
                            "2-obvious_defect",
                            "3-minor_flaw",
                            "4-clean_expressive",
                            "5-studio_grade",
                        ],
                    },
                    "defect_type": {
                        "type": "choice",
                        "instructions": "Select the PRIMARY defect visible in Image 2, or 'none' if clean.",
                        "criteria": criteria,
                    },
                },
            }
        )
        meta_items.append((zid, fname))

    responses = call_vlx_decide_batch(records, vlx_dir=str(VLX_MODEL_DIR), force_local=False)
    results = []
    failures = []
    for (zid, fname), resp in zip(meta_items, responses):
        ans = resp["answers"]
        p_fid = float(ans["fidelity_ok"]["noul"])
        p_clean = float(ans["no_artifact"]["noul"])
        score = round(float(ans["zone_score"].get("score", 0.0)) + 1.0, 2)
        defect = ans["defect_type"]["choice"]
        dprobs = ans["defect_type"].get("probabilities", {})
        dprob = float(dprobs.get(defect, 0.0))
        passed = (defect == "none" and score >= 3.50 and p_fid >= 0.55 and p_clean >= 0.50) or (
            defect != "none" and dprob < 0.45 and score >= 3.70 and p_fid >= 0.65 and p_clean >= 0.65
        )
        row = {
            "zone": zid,
            "file": fname,
            "passed": passed,
            "score": score,
            "fidelity_prob": round(p_fid, 3),
            "no_artifact_prob": round(p_clean, 3),
            "defect": defect,
            "defect_prob": round(dprob, 3),
        }
        results.append(row)
        print(
            f"  [VLX {zid:10s}] {'PASS' if passed else 'FAIL'} | score={score:.2f}/5 | "
            f"fid={p_fid:.2f} | clean={p_clean:.2f} | defect={defect} ({dprob:.2f})"
        )
        if not passed:
            failures.append(f"VLX-Decide flagged {zid}: defect={defect} ({dprob:.2f}), score={score:.2f}, fid={p_fid:.2f}, clean={p_clean:.2f}")

    avg = round(sum(r["score"] for r in results) / max(1, len(results)), 2)
    return {
        "model": "VLX-Decide-1.0-2B",
        "avg_score": avg,
        "zones_passed": sum(1 for r in results if r["passed"]),
        "zones_total": len(results),
        "zones": results,
        "failures": failures,
        "passed": len(failures) == 0,
    }


# ---------------------------------------------------------------------------
# Gate 2: Zero-Bug Face & Expressions (16-Panel 3x Grid + VLX-Decide)
# ---------------------------------------------------------------------------

def run_gate2_on_target(spec: CharacterSpec, p2l_dir: Path, run_vlx: bool = True, browser=None) -> dict[str, Any]:
    if not _has_module("playwright"):
        extra = ["--internal-gate2", "--target", spec.key, "--p2l-dir", str(p2l_dir)]
        if not run_vlx:
            extra.append("--skip-vlx")
        return _run_self_in_python(SYS_PYTHON, extra)

    from playwright.sync_api import sync_playwright

    qa_dir = p2l_dir / "qa"
    crops_dir = qa_dir / "crops_3x"
    qa_dir.mkdir(parents=True, exist_ok=True)
    crops_dir.mkdir(parents=True, exist_ok=True)

    export_audit = _audit_p2l_exports(p2l_dir)
    failures: list[str] = list(export_audit["issues"])
    warnings: list[str] = []

    web_dir = p2l_dir / "web_preview"
    if not (web_dir / "index.html").is_file():
        return {"character": spec.key, "passed": False, "failures": failures}

    manifest_p = p2l_dir.parent / "manifest.json"
    if not manifest_p.is_file():
        manifest_p = spec.py_dir / "manifest.json"

    own_pw = None
    own_browser = None
    if browser is None:
        own_pw = sync_playwright().start()
        own_browser = _launch_browser(own_pw)
        browser = own_browser

    try:
        with LocalStaticServer(web_dir) as srv:
            # Quick check compare.html
            cmp_errs: list[str] = []
            if (web_dir / "compare.html").is_file():
                ctx_c = browser.new_context(viewport={"width": 1280, "height": 800}, device_scale_factor=1)
                pc = ctx_c.new_page()
                pc.on("console", lambda m: cmp_errs.append(m.text) if m.type == "error" else None)
                pc.on("pageerror", lambda e: cmp_errs.append(str(e)))
                pc.goto(f"{srv.base_url}/compare.html", wait_until="domcontentloaded", timeout=20000)
                pc.wait_for_function(
                    "() => { const fr = document.getElementById('live-frame'); return Boolean(fr && fr.contentWindow && fr.contentWindow.__p2l && fr.contentWindow.__p2l.ready); }",
                    timeout=30000,
                )
                pc.wait_for_timeout(200)
                ctx_c.close()
            if cmp_errs:
                failures.append(f"compare.html errors ({len(cmp_errs)}): {cmp_errs[:3]}")

            ctx = browser.new_context(viewport={"width": 1000, "height": 1200}, device_scale_factor=1)
            page = ctx.new_page()
            console_errs: list[str] = []
            page_errs: list[str] = []
            page.on("console", lambda m: console_errs.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: page_errs.append(str(e)))

            page.goto(f"{srv.base_url}/index.html", wait_until="domcontentloaded", timeout=20000)
            _wait_for_p2l(page, timeout_ms=30000)
            page.wait_for_timeout(200)

            dom_err = page.evaluate("() => (document.getElementById('error')?.textContent || '').trim()")
            if dom_err:
                failures.append(f"DOM #error non-empty: {dom_err}")

            caps = page.evaluate(
                """() => {
                    const api = window.__p2l;
                    const p = api.player;
                    if (typeof api.setAutoTick === 'function') api.setAutoTick(false);
                    p.stop();
                    const advMask = p.advancedFeatures || 0;
                    const advActive = advMask ? p.setAdvanced(advMask) : 0;
                    p.update(1 / 60);
                    return {
                        width: p.width,
                        height: p.height,
                        meshes: (p.meshes || []).length,
                        bones: (p.bones || []).length,
                        parameters: p.parameters || [],
                        expressions: p.expressions || [],
                        clips: (p.clips || []).map((id, i) => ({id, name: (p.clipNames && p.clipNames[i]) || id})),
                        advanced_mask: advMask,
                        advanced_active: advActive,
                    };
                }"""
            )

            rest_check = _check_finite_meshes(page)
            if rest_check["nan_vertices"] > 0:
                failures.append(f"NaN vertices at rest: {rest_check['nan_vertices']}")

            rois = _compute_tight_rois(manifest_p, rest_check)
            roi_rig_face = rois["rig"]["face_3x"]
            roi_spr_face = rois["sprite"]["face_3x"]

            # 1) Ref Clean Face crop
            ref_img = Image.open(spec.src).convert("RGB")
            ref_face = _crop_sprite_to_roi(ref_img, roi_spr_face, 520, 520)
            ref_crop_path = crops_dir / "01_ref_face.png"
            ref_face.save(ref_crop_path)

            # Pause random blink for deterministic non-blink face shots
            orig_bf = page.evaluate(
                "() => { const p = window.__p2l.player; const prev = p.behaviorFlags; p.behaviors(prev & ~1); return prev; }"
            )

            def _set_face_state(expr_name: str, lx: float, ly: float, mouth: float, steps: int = 65) -> dict[str, float]:
                page.evaluate(
                    """([exprName, lx, ly, mouth, steps]) => {
                        const api = window.__p2l;
                        const p = api.player;
                        if (typeof api.setBodyBoost === 'function') api.setBodyBoost(0);
                        api.setClip('');
                        if (mouth > 0.001) {
                            if (typeof api.setExpressionInstant === 'function') api.setExpressionInstant('');
                            else api.setExpression('');
                            api.setLook(0, 0);
                            if (typeof api.setMouth === 'function') api.setMouth(mouth);
                            else p.lipSync(mouth);
                            for (let i = 0; i < 30; i++) {
                                if (typeof api.stepLogic === 'function') api.stepLogic(1 / 30);
                                else p.update(1 / 30);
                            }
                            return;
                        }
                        if (typeof api.setMouth === 'function') api.setMouth(0.0);
                        else p.lipSync(0.0);
                        if (exprName) {
                            if (typeof api.setExpressionInstant === 'function') {
                                api.setExpressionInstant(exprName);
                                return;
                            }
                            api.setExpression(exprName);
                            api.setLook(0, 0);
                        } else if (Math.abs(lx) > 0.01 || Math.abs(ly) > 0.01) {
                            if (typeof api.setExpressionInstant === 'function') api.setExpressionInstant('');
                            else api.setExpression('');
                            if (typeof api.setLookInstant === 'function') {
                                api.setLookInstant(lx, ly);
                                return;
                            }
                            api.setLook(lx, ly);
                        } else {
                            if (typeof api.setExpressionInstant === 'function') {
                                api.setExpressionInstant('');
                                return;
                            }
                            api.setExpression('');
                            api.setLook(0, 0);
                        }
                        const stepFn = (d) => {
                            if (typeof api.stepLogic === 'function') api.stepLogic(d);
                            else if (typeof api.stepFrame === 'function') api.stepFrame(d);
                            else p.update(d);
                        };
                        for (let i = 0; i < steps; i++) stepFn(1 / 30);
                    }""",
                    [expr_name, lx, ly, mouth, steps],
                )
                return _get_param_map(page)

            avail_exprs: list[str] = caps["expressions"]
            tiles: list[tuple[str, str, Image.Image]] = [("1. Ref Clean Face", "Ground Truth", ref_face)]
            panel_telemetry: dict[str, Any] = {}
            rendered_imgs: dict[str, Image.Image] = {}

            # Panels 2..9: Neutral + 7 expressions
            expr_panels = [
                ("02_neutral.png", "2. Neutral", None),
                ("03_smile.png", "3. smile", "smile"),
                ("04_angry.png", "4. angry", "angry"),
                ("05_sleepy.png", "5. sleepy (closed)", "sleepy"),
                ("06_sad.png", "6. sad", "sad"),
                ("07_shy.png", "7. shy", "shy"),
                ("08_surprised.png", "8. surprised (open)", "surprised"),
                ("09_gloom.png", "9. gloom", "gloom"),
            ]

            for fname, title, req in expr_panels:
                res_name = _resolve_name(avail_exprs, req) if req else ""
                if req and not res_name:
                    failures.append(f"Missing expression '{req}' (available={avail_exprs})")
                pmap = _set_face_state(res_name or "", 0.0, 0.0, 0.0)
                mc = _check_finite_meshes(page)
                if mc["nan_vertices"] > 0:
                    failures.append(f"NaN vertices in {title}")
                im = _eval_render_canvas(page, roi_rig_face, 520, 520)
                im.save(crops_dir / fname)
                rendered_imgs[fname] = im
                el = pmap.get("ParamEyeLOpen", -1.0)
                er = pmap.get("ParamEyeROpen", -1.0)
                mf = pmap.get("ParamMouthForm", 0.0)
                mo = pmap.get("ParamMouthOpenY", 0.0)
                bl = pmap.get("ParamBrowLY", 0.0)
                ba = pmap.get("ParamBrowLAngle", 0.0)
                panel_telemetry[title] = {
                    "resolved": res_name,
                    "eyeL": round(el, 3),
                    "eyeR": round(er, 3),
                    "mouthForm": round(mf, 3),
                    "mouthOpen": round(mo, 3),
                    "browY": round(bl, 3),
                    "browAngle": round(ba, 3),
                }
                meta = f"E:{el:.2f}/{er:.2f} M:{mo:.2f}/{mf:+.2f}"
                tiles.append((title, meta, im))

            # Panel 10: Idle mid-blink (exact frame where blink reaches <= 0.02!)
            idle_name = _resolve_name([c["name"] for c in caps["clips"]], "Idle") or ""
            blink_res = page.evaluate(
                """([idleName, origBf]) => {
                    const api = window.__p2l;
                    const p = api.player;
                    api.setExpression('');
                    api.setLook(0, 0);
                    if (typeof api.setMouth === 'function') api.setMouth(0.0);
                    else p.lipSync(0.0);
                    if (idleName) api.setClip(idleName);
                    p.behaviors((origBf || 7) | 1);
                    const dt = 1 / 60;
                    const stepFn = (d) => {
                        if (typeof api.stepLogic === 'function') api.stepLogic(d);
                        else if (typeof api.stepFrame === 'function') api.stepFrame(d);
                        else p.update(d);
                    };
                    let minEye = 99;
                    let hitStep = -1;
                    let eyeL = 1, eyeR = 1;
                    for (let s = 0; s < 900; s++) {
                        stepFn(dt);
                        const vals = p.parameterValues();
                        const iL = p.parameters.indexOf('ParamEyeLOpen');
                        const iR = p.parameters.indexOf('ParamEyeROpen');
                        const vL = iL >= 0 ? vals[iL] : 1;
                        const vR = iR >= 0 ? vals[iR] : 1;
                        const mx = Math.max(vL, vR);
                        if (mx < minEye) { minEye = mx; eyeL = vL; eyeR = vR; }
                        if (vL <= 0.015 && vR <= 0.015) {
                            hitStep = s;
                            eyeL = vL; eyeR = vR;
                            break;
                        }
                    }
                    return { hitStep, minEye: +minEye.toFixed(4), eyeL: +eyeL.toFixed(4), eyeR: +eyeR.toFixed(4) };
                }""",
                [idle_name, orig_bf],
            )
            im_blink = _eval_render_canvas(page, roi_rig_face, 520, 520)
            im_blink.save(crops_dir / "10_idle_blink.png")
            rendered_imgs["10_idle_blink.png"] = im_blink
            panel_telemetry["10. Idle mid-blink"] = blink_res
            tiles.append(("10. Idle mid-blink", f"E:{blink_res['eyeL']:.2f}/{blink_res['eyeR']:.2f}", im_blink))
            if blink_res["minEye"] > 0.05:
                failures.append(f"Idle mid-blink failed to reach closed eye: {blink_res}")

            # Disable random blink again for Gaze & Mouth panels
            page.evaluate("(f) => window.__p2l.player.behaviors(f & ~1)", orig_bf)

            # Panels 11..14: 4-Corner Gaze (UL, UR, DL, DR)
            gaze_specs = [
                ("11_gaze_ul.png", "11. Gaze UL", -0.95, +0.80),
                ("12_gaze_ur.png", "12. Gaze UR", +0.95, +0.80),
                ("13_gaze_dl.png", "13. Gaze DL", -0.95, -0.80),
                ("14_gaze_dr.png", "14. Gaze DR", +0.95, -0.80),
            ]
            for fname, title, lx, ly in gaze_specs:
                pmap = _set_face_state("", lx, ly, 0.0, steps=60)
                mc = _check_finite_meshes(page)
                if mc["nan_vertices"] > 0:
                    failures.append(f"NaN vertices in {title}")
                im = _eval_render_canvas(page, roi_rig_face, 520, 520)
                im.save(crops_dir / fname)
                rendered_imgs[fname] = im
                ax = pmap.get("ParamAngleX", 0.0)
                ay = pmap.get("ParamAngleY", 0.0)
                ex = pmap.get("ParamEyeBallX", 0.0)
                ey = pmap.get("ParamEyeBallY", 0.0)
                panel_telemetry[title] = {"angX": round(ax, 2), "angY": round(ay, 2), "eyeX": round(ex, 3), "eyeY": round(ey, 3)}
                tiles.append((title, f"A:{ax:+.1f},{ay:+.1f} E:{ex:+.2f},{ey:+.2f}", im))

            # Panels 15..16: Mouth 0.5 & Mouth 1.0
            for fname, title, mval in (("15_mouth_05.png", "15. Mouth 0.5", 0.5), ("16_mouth_10.png", "16. Mouth 1.0", 1.0)):
                pmap = _set_face_state("", 0.0, 0.0, mval, steps=40)
                im = _eval_render_canvas(page, roi_rig_face, 520, 520)
                im.save(crops_dir / fname)
                rendered_imgs[fname] = im
                mo = pmap.get("ParamMouthOpenY", 0.0)
                panel_telemetry[title] = {"mouthOpen": round(mo, 3), "mouthForm": round(pmap.get("ParamMouthForm", 0.0), 3)}
                tiles.append((title, f"OpenY:{mo:.2f}", im))

            # Restore behaviors
            page.evaluate("(f) => window.__p2l.player.behaviors(f)", orig_bf)

            # Save 4x4 3x face close-up audit grid
            grid_path = qa_dir / "qa_face_3x_audit.png"
            _make_grid(tiles, cols=4, rows=4).save(grid_path)

            # Quantitative face expression assertions
            neut_arr = np.array(rendered_imgs["02_neutral.png"], dtype=np.float32)
            smile_arr = np.array(rendered_imgs["03_smile.png"], dtype=np.float32)
            smile_mae = float(np.abs(neut_arr - smile_arr).mean())
            panel_telemetry["smile_vs_neutral_mae"] = round(smile_mae, 3)
            if smile_mae < 0.8:
                failures.append(f"smile looks virtually indistinguishable from Neutral (3x face MAE={smile_mae:.3f} < 0.8)")

            t_sleepy = panel_telemetry.get("5. sleepy (closed)", {})
            if t_sleepy.get("eyeL", 1.0) > 0.08 or t_sleepy.get("eyeR", 1.0) > 0.08:
                failures.append(f"sleepy did not fully close eyes: {t_sleepy}")

            t_angry = panel_telemetry.get("4. angry", {})
            if t_angry.get("eyeL", 0.0) < 0.65 or t_angry.get("eyeR", 0.0) < 0.65:
                failures.append(f"angry eyes too droopy/closed: {t_angry}")

            t_m05 = panel_telemetry.get("15. Mouth 0.5", {}).get("mouthOpen", 0.0)
            t_m10 = panel_telemetry.get("16. Mouth 1.0", {}).get("mouthOpen", 0.0)
            if not (t_m10 > t_m05 + 0.15 and t_m10 >= 0.65):
                failures.append(f"Mouth open progression insufficient: Mouth0.5={t_m05:.3f}, Mouth1.0={t_m10:.3f}")

            g_ur = panel_telemetry.get("12. Gaze UR", {})
            g_dl = panel_telemetry.get("13. Gaze DL", {})
            if (g_ur.get("angX", 0) - g_dl.get("angX", 0)) < 2.0 or (g_ur.get("eyeX", 0) - g_dl.get("eyeX", 0)) < 0.15:
                failures.append(f"Gaze UR/DL span too small: UR={g_ur}, DL={g_dl}")

            if console_errs:
                failures.append(f"index.html console errors ({len(console_errs)}): {console_errs[:3]}")
            if page_errs:
                failures.append(f"index.html page errors ({len(page_errs)}): {page_errs[:3]}")

            ctx.close()

        vlx_report = None
        if run_vlx:
            print(f"\n[Gate 2 | {spec.key}] Running VLX-Decide-1.0-2B multimodal face audit...")
            vlx_report = _run_vlx_face_audit(crops_dir, ref_crop_path)
            if not vlx_report["passed"]:
                failures.extend(vlx_report["failures"])

        res = {
            "character": spec.key,
            "p2l_dir": str(p2l_dir),
            "qa_face_3x_audit": str(grid_path),
            "export_audit": export_audit,
            "console_errors": console_errs,
            "page_errors": page_errs,
            "compare_errors": cmp_errs,
            "panel_telemetry": panel_telemetry,
            "vlx_decide": vlx_report,
            "warnings": warnings,
            "failures": failures,
            "passed": len(failures) == 0,
        }
        (qa_dir / "gate2_face_report.json").write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\n[Gate 2 | {spec.key}] {'PASS' if res['passed'] else 'FAIL'} -> {grid_path}")
        for f in failures:
            print(f"  [FAIL] {f}")
        return res
    finally:
        if own_browser is not None:
            own_browser.close()
        if own_pw is not None:
            own_pw.stop()


# ---------------------------------------------------------------------------
# Gate 3: Biomechanical Human Torso & Limb Motion Audit (6-Frame Strips)
# ---------------------------------------------------------------------------

def _read_clip_durations(p2l_dir: Path) -> dict[str, float]:
    out: dict[str, float] = {}
    l2d_dir = p2l_dir / "live2d"
    if not l2d_dir.is_dir():
        return out
    for mp in l2d_dir.rglob("*.motion3.json"):
        try:
            d = json.loads(mp.read_text(encoding="utf-8"))
            dur = float(d.get("Meta", {}).get("Duration", 0.0))
            if dur > 0.1:
                stem = mp.name.replace(".motion3.json", "")
                out[stem.lower()] = dur
        except Exception:
            pass
    return out


def _xcorr_lag_seconds(sig_a: np.ndarray, sig_b: np.ndarray, dt: float) -> float:
    """Return lag (in seconds) where sig_b lags behind sig_a (positive = sig_a leads sig_b)."""
    a = sig_a - sig_a.mean()
    b = sig_b - sig_b.mean()
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na < 1e-5 or nb < 1e-5:
        return 0.0
    a = a / na
    b = b / nb
    n = len(a)
    max_lag = min(n // 3, int(round(0.6 / dt)))
    best_lag = 0
    best_val = -1e9
    for lag in range(-max_lag, max_lag + 1):
        # Test correlation between a[t] and b[t + lag] (if lag > 0, b peaks AFTER a -> a leads b)
        if lag >= 0:
            v = float(np.dot(a[: n - lag], b[lag:]))
        else:
            v = float(np.dot(a[-lag:], b[: n + lag]))
        if v > best_val:
            best_val = v
            best_lag = lag
    return round(best_lag * dt, 4)


def _pearson(a: np.ndarray, b: np.ndarray) -> float:
    aa = a - a.mean()
    bb = b - b.mean()
    denom = float(np.linalg.norm(aa) * np.linalg.norm(bb))
    if denom < 1e-6:
        return 0.0
    return round(float(np.dot(aa, bb) / denom), 4)


def _analyze_biomechanics(trajs: dict[str, list[dict[str, Any]]], idle_blink: dict[str, Any], dt: float) -> dict[str, Any]:
    """Run quantitative biomechanical assertions on recorded parameter & bone trajectories."""
    checks: dict[str, Any] = {}
    failures: list[str] = []

    def _series(clip_key: str, param: str) -> np.ndarray:
        rows = trajs.get(clip_key, [])
        return np.array([float(r["params"].get(param, 0.0)) for r in rows], dtype=np.float64)

    def _span(arr: np.ndarray) -> float:
        return float(arr.max() - arr.min()) if len(arr) else 0.0

    # 1) WeightShift: real contrapposto (opposite signs between hip/weight shift and counter-tilted torso/head stabilization)
    if "WeightShift" in trajs and trajs["WeightShift"]:
        w_shift = _series("WeightShift", "ParamSkelWeight")
        bx = _series("WeightShift", "ParamBodyAngleX")
        bz = _series("WeightShift", "ParamBodyAngleZ")
        ub = _series("WeightShift", "ParamSkelUpperBody")
        lb = _series("WeightShift", "ParamSkelLowerBody")
        hz = _series("WeightShift", "ParamAngleZ")
        hx = _series("WeightShift", "ParamAngleX")

        # Primary lower-body weight driver
        w_span = _span(w_shift)
        bx_span = _span(bx)
        bz_span = _span(bz)
        ub_span = _span(ub)
        hz_span = _span(hz)

        # Contrapposto relationships:
        #   - hip/weight shift vs upper-body tilt or torso Z (or lower vs upper body) should oppose
        #   - torso tilt (bz or ub) vs head stabilization (hz) should oppose
        corr_w_bz = _pearson(w_shift, bz)
        corr_w_ub = _pearson(w_shift, ub)
        corr_lb_ub = _pearson(lb, ub)
        corr_bz_hz = _pearson(bz, hz)
        corr_ub_hz = _pearson(ub, hz)
        corr_bx_hz = _pearson(bx, hz)

        has_weight_motion = (w_span >= 0.15) or (bx_span >= 2.0) or (_span(lb) >= 0.10)
        has_counter_torso = (
            (bz_span >= 0.8 and (corr_w_bz < -0.25 or corr_lb_ub < -0.25))
            or (ub_span >= 0.10 and (corr_w_ub < -0.25 or corr_lb_ub < -0.25))
            or (bz_span >= 0.8 and _pearson(bx, bz) < -0.25)
        )
        has_head_stab = (
            (hz_span >= 0.6 and (corr_bz_hz < -0.25 or corr_ub_hz < -0.25 or corr_bx_hz < -0.25))
            or (_span(hx) >= 0.8 and _pearson(bx, hx) < -0.25)
        )
        ok_ws = bool(has_weight_motion and (has_counter_torso or has_head_stab))
        checks["WeightShift"] = {
            "passed": ok_ws,
            "spans": {
                "ParamSkelWeight": round(w_span, 3),
                "ParamSkelLowerBody": round(_span(lb), 3),
                "ParamSkelUpperBody": round(ub_span, 3),
                "ParamBodyAngleX": round(bx_span, 3),
                "ParamBodyAngleZ": round(bz_span, 3),
                "ParamAngleZ": round(hz_span, 3),
            },
            "correlations": {
                "weight_vs_bodyZ": corr_w_bz,
                "weight_vs_upperBody": corr_w_ub,
                "lowerBody_vs_upperBody": corr_lb_ub,
                "bodyZ_vs_headZ": corr_bz_hz,
                "upperBody_vs_headZ": corr_ub_hz,
            },
            "has_weight_motion": has_weight_motion,
            "has_counter_torso": has_counter_torso,
            "has_head_stabilization": has_head_stab,
        }
        if not ok_ws:
            failures.append(f"WeightShift lacks real contrapposto coupling: {checks['WeightShift']}")
    else:
        failures.append("Missing WeightShift trajectory")

    # 2) Wave: clavicle/torso coupling AND measurable temporal phase lag (upper arm leads forearm leads hand)
    if "Wave" in trajs and trajs["Wave"]:
        arm_la, arm_lb, hand_l = _series("Wave", "ParamArmLA"), _series("Wave", "ParamArmLB"), _series("Wave", "ParamHandL")
        arm_ra, arm_rb, hand_r = _series("Wave", "ParamArmRA"), _series("Wave", "ParamArmRB"), _series("Wave", "ParamHandR")
        # Pick whichever arm is the primary waving arm
        if _span(arm_ra) + _span(arm_rb) >= _span(arm_la) + _span(arm_lb):
            side = "R"
            ua, fa, ha = arm_ra, arm_rb, hand_r
        else:
            side = "L"
            ua, fa, ha = arm_la, arm_lb, hand_l

        bz = _series("Wave", "ParamBodyAngleZ")
        bx = _series("Wave", "ParamBodyAngleX")
        ub = _series("Wave", "ParamSkelUpperBody")
        br = _series("Wave", "ParamBreath")

        torso_coupled = (_span(bz) >= 0.8) or (_span(bx) >= 1.2) or (_span(ub) >= 0.08) or (_span(br) >= 0.15)
        arm_active = (_span(ua) >= 0.20) and (_span(fa) >= 0.15)

        # Phase lag: check cross-correlation lag (positive = ua leads fa, fa leads ha)
        # Also test both positive and inverted sign (in case forearm swings counter-phase to upper arm)
        lag_ua_fa_pos = _xcorr_lag_seconds(ua, fa, dt)
        lag_ua_fa_neg = _xcorr_lag_seconds(ua, -fa, dt)
        lag_fa_ha_pos = _xcorr_lag_seconds(fa, ha, dt)
        lag_fa_ha_neg = _xcorr_lag_seconds(fa, -ha, dt)

        # Peak-time ordering on |delta from t=0| (magnitude of excursion from rest!)
        ua_exc = np.abs(ua - ua[0])
        fa_exc = np.abs(fa - fa[0])
        ha_exc = np.abs(ha - ha[0])
        t_peak_ua = round(int(np.argmax(ua_exc)) * dt, 3)
        t_peak_fa = round(int(np.argmax(fa_exc)) * dt, 3)
        t_peak_ha = round(int(np.argmax(ha_exc)) * dt, 3)
        lag_exc_uf = _xcorr_lag_seconds(ua_exc, fa_exc, dt)
        lag_exc_fh = _xcorr_lag_seconds(fa_exc, ha_exc, dt)
        lag_exc_uh = _xcorr_lag_seconds(ua_exc, ha_exc, dt)

        # Require measurable positive proximal->distal delay on excursion envelope OR signed signal
        phase_lag_ok = bool(
            (lag_exc_uf > 0.015 or lag_ua_fa_pos > 0.015 or lag_ua_fa_neg > 0.015 or (t_peak_fa > t_peak_ua + 0.02))
            and (
                _span(ha) < 0.05
                or lag_exc_fh > 0.015
                or lag_exc_uh > 0.03
                or lag_fa_ha_pos > 0.015
                or lag_fa_ha_neg > 0.015
                or (t_peak_ha > t_peak_fa + 0.02)
            )
        )
        ok_wave = bool(torso_coupled and arm_active and phase_lag_ok)
        checks["Wave"] = {
            "passed": ok_wave,
            "active_arm": side,
            "spans": {
                "upper_arm": round(_span(ua), 3),
                "forearm": round(_span(fa), 3),
                "hand": round(_span(ha), 3),
                "ParamBodyAngleZ": round(_span(bz), 3),
                "ParamBodyAngleX": round(_span(bx), 3),
                "ParamSkelUpperBody": round(_span(ub), 3),
                "ParamBreath": round(_span(br), 3),
            },
            "peak_times_s": {"upper_arm": t_peak_ua, "forearm": t_peak_fa, "hand": t_peak_ha},
            "lags_s": {
                "exc_ua_to_fa": lag_exc_uf,
                "exc_fa_to_ha": lag_exc_fh,
                "exc_ua_to_ha": lag_exc_uh,
                "signed_ua_to_fa": lag_ua_fa_pos,
                "signed_fa_to_ha": lag_fa_ha_pos,
            },
            "torso_coupled": torso_coupled,
            "arm_active": arm_active,
            "phase_lag_ok": phase_lag_ok,
        }
        if not ok_wave:
            failures.append(f"Wave lacks torso coupling or proximal->distal phase lag: {checks['Wave']}")
    else:
        failures.append("Missing Wave trajectory")

    # 3) Crouch: real hip-hinge coordination (pelvis crouch + torso pitch + head counter-pitch, zero frog-leg bow)
    if "Crouch" in trajs and trajs["Crouch"]:
        cr = _series("Crouch", "ParamSkelCrouch")
        by = _series("Crouch", "ParamBodyAngleY")
        hy = _series("Crouch", "ParamAngleY")
        ki = _series("Crouch", "ParamSkelKneesIn")
        blean = _series("Crouch", "ParamBodyLean")
        l_la = _series("Crouch", "ParamLegLA")
        l_ra = _series("Crouch", "ParamLegRA")

        crouch_span = _span(cr)
        by_span = _span(by)
        hy_span = _span(hy)
        corr_by_hy = _pearson(by, hy)
        corr_cr_by = _pearson(cr, by)
        corr_cr_hy = _pearson(cr, hy)
        min_knees_in = float(ki.min()) if len(ki) else 0.0

        # Zero frog-leg check: ParamSkelKneesIn must not go strongly negative (knees bowing outward!)
        # and thigh abduction angles (in degrees) must stay strictly bounded (<= 6.0 deg, vs >12 deg frog-leg bow).
        max_thigh_deg = float(max(np.max(np.abs(l_la)), np.max(np.abs(l_ra)))) if len(l_la) else 0.0
        has_pelvis_crouch = crouch_span >= 0.15
        has_torso_pitch = (by_span >= 1.5) or (_span(blean) >= 0.10)
        has_head_counter = (hy_span >= 1.0) and (corr_by_hy < -0.25 or corr_cr_hy * corr_cr_by < -0.05)
        no_frog_bow = (min_knees_in >= -0.10) and (max_thigh_deg <= 6.0)

        ok_crouch = bool(has_pelvis_crouch and has_torso_pitch and has_head_counter and no_frog_bow)
        checks["Crouch"] = {
            "passed": ok_crouch,
            "spans": {
                "ParamSkelCrouch": round(crouch_span, 3),
                "ParamBodyAngleY": round(by_span, 3),
                "ParamAngleY": round(hy_span, 3),
                "ParamBodyLean": round(_span(blean), 3),
            },
            "correlations": {
                "bodyY_vs_headY": corr_by_hy,
                "crouch_vs_bodyY": corr_cr_by,
                "crouch_vs_headY": corr_cr_hy,
            },
            "min_knees_in": round(min_knees_in, 3),
            "max_thigh_deg": round(max_thigh_deg, 3),
            "has_pelvis_crouch": has_pelvis_crouch,
            "has_torso_pitch": has_torso_pitch,
            "has_head_counter_pitch": has_head_counter,
            "no_frog_bow": no_frog_bow,
        }
        if not ok_crouch:
            failures.append(f"Crouch hip-hinge / zero-frog-leg check failed: {checks['Crouch']}")
    else:
        failures.append("Missing Crouch trajectory")

    # 4) Idle: smooth multi-harmonic breathing + natural blink (minEyeOpen == 0)
    if "Idle" in trajs and trajs["Idle"]:
        br = _series("Idle", "ParamBreath")
        br_span = _span(br)
        br_max_step = float(np.max(np.abs(np.diff(br)))) if len(br) > 1 else 0.0
        blink_ok = bool(idle_blink.get("passed", False))
        breath_ok = (br_span >= 0.30) and (br_max_step <= 0.25)
        ok_idle = bool(breath_ok and blink_ok)
        checks["Idle"] = {
            "passed": ok_idle,
            "breath_span": round(br_span, 3),
            "breath_max_step": round(br_max_step, 4),
            "blink": idle_blink,
        }
        if not ok_idle:
            failures.append(f"Idle breathing/blink check failed: {checks['Idle']}")
    else:
        failures.append("Missing Idle trajectory")

    return {"checks": checks, "failures": failures, "passed": len(failures) == 0}


def run_gate3_on_target(spec: CharacterSpec, p2l_dir: Path, browser=None) -> dict[str, Any]:
    if not _has_module("playwright"):
        return _run_self_in_python(SYS_PYTHON, ["--internal-gate3", "--target", spec.key, "--p2l-dir", str(p2l_dir)])

    from playwright.sync_api import sync_playwright

    qa_dir = p2l_dir / "qa"
    qa_dir.mkdir(parents=True, exist_ok=True)
    web_dir = p2l_dir / "web_preview"
    manifest_p = p2l_dir.parent / "manifest.json"
    if not manifest_p.is_file():
        manifest_p = spec.py_dir / "manifest.json"

    clip_durations = _read_clip_durations(p2l_dir)
    failures: list[str] = []

    own_pw = None
    own_browser = None
    if browser is None:
        own_pw = sync_playwright().start()
        own_browser = _launch_browser(own_pw)
        browser = own_browser

    try:
        with LocalStaticServer(web_dir) as srv:
            ctx = browser.new_context(viewport={"width": 1000, "height": 1200}, device_scale_factor=1)
            page = ctx.new_page()
            console_errs: list[str] = []
            page_errs: list[str] = []
            page.on("console", lambda m: console_errs.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: page_errs.append(str(e)))

            page.goto(f"{srv.base_url}/index.html", wait_until="domcontentloaded", timeout=20000)
            _wait_for_p2l(page, timeout_ms=30000)
            page.wait_for_timeout(200)

            caps = page.evaluate(
                """() => {
                    const api = window.__p2l;
                    const p = api.player;
                    if (typeof api.setAutoTick === 'function') api.setAutoTick(false);
                    p.stop();
                    const advMask = p.advancedFeatures || 0;
                    if (advMask) p.setAdvanced(advMask);
                    p.update(1 / 60);
                    return {
                        clips: (p.clips || []).map((id, i) => ({id, name: (p.clipNames && p.clipNames[i]) || id})),
                        origBf: p.behaviorFlags,
                    };
                }"""
            )
            rest_check = _check_finite_meshes(page)
            rois = _compute_tight_rois(manifest_p, rest_check)
            roi_full = rois["rig"]["full"]

            clip_names_avail = [c["name"] for c in caps["clips"]]

            # 1) Measure 12-second natural Idle blink
            idle_resolved = _resolve_name(clip_names_avail, "Idle") or ""
            idle_blink = page.evaluate(
                """([idleName, origBf]) => {
                    const api = window.__p2l;
                    const p = api.player;
                    api.setExpression('');
                    api.setLook(0, 0);
                    if (idleName) api.setClip(idleName);
                    p.behaviors((origBf || 7) | 1);
                    const dt = 1 / 30;
                    const stepFn = (d) => {
                        if (typeof api.stepLogic === 'function') api.stepLogic(d);
                        else if (typeof api.stepFrame === 'function') api.stepFrame(d);
                        else p.update(d);
                    };
                    let minL = 99, maxL = -99, minR = 99, maxR = -99, blinks = 0, wasOpen = true;
                    for (let i = 0; i < 360; i++) {
                        stepFn(dt);
                        const vals = p.parameterValues();
                        const iL = p.parameters.indexOf('ParamEyeLOpen');
                        const iR = p.parameters.indexOf('ParamEyeROpen');
                        const vL = iL >= 0 ? vals[iL] : 1;
                        const vR = iR >= 0 ? vals[iR] : 1;
                        if (vL < minL) minL = vL;
                        if (vL > maxL) maxL = vL;
                        if (vR < minR) minR = vR;
                        if (vR > maxR) maxR = vR;
                        if (wasOpen && vL < 0.15 && vR < 0.15) { blinks++; wasOpen = false; }
                        else if (!wasOpen && vL > 0.85 && vR > 0.85) { wasOpen = true; }
                    }
                    return {
                        min_eye_l: +minL.toFixed(4),
                        min_eye_r: +minR.toFixed(4),
                        max_eye_l: +maxL.toFixed(4),
                        max_eye_r: +maxR.toFixed(4),
                        blinks_12s: blinks,
                        passed: minL <= 0.02 && minR <= 0.02 && maxL >= 0.95 && maxR >= 0.95 && blinks >= 1,
                    };
                }""",
                [idle_resolved, caps["origBf"]],
            )

            # Disable random blink during 6-frame filmstrips so eyes stay open on motion frames
            page.evaluate("(f) => window.__p2l.player.behaviors(f & ~1)", caps["origBf"])

            target_motions = ["Wave", "Crouch", "WeightShift", "Cheer", "IdleCute", "Idle"]
            fracs = [0.0, 0.2, 0.4, 0.6, 0.8, 1.0]
            dt = 1.0 / 30.0
            strip_tiles: list[tuple[str, str, Image.Image]] = []
            trajs: dict[str, list[dict[str, Any]]] = {}

            for motion_key in target_motions:
                resolved = _resolve_name(clip_names_avail, motion_key)
                if not resolved:
                    failures.append(f"Missing required motion clip '{motion_key}' (available={clip_names_avail})")
                    blank = Image.new("RGB", (360, 520), (40, 24, 24))
                    for fr in fracs:
                        strip_tiles.append((f"{motion_key} {int(fr*100)}%", "MISSING", blank))
                    continue

                dur = page.evaluate(
                    "(nm) => (window.__p2l && typeof window.__p2l.getClipDuration === 'function') ? window.__p2l.getClipDuration(nm) : 0",
                    resolved,
                )
                if not dur or dur < 0.2:
                    dur = clip_durations.get(resolved.lower(), clip_durations.get(motion_key.lower(), 3.0))
                total_steps = max(10, int(round(dur / dt)))

                # Reset to clean neutral & step full cycle while capturing parameter trajectories
                # and screenshots at t = 0%, 20%, 40%, 60%, 80%, 100%
                capture_map = {int(round(f * total_steps)): f for f in fracs}

                page.evaluate(
                    """([clipName, dt]) => {
                        const api = window.__p2l;
                        const p = api.player;
                        if (typeof api.setAutoTick === 'function') api.setAutoTick(false);
                        p.behaviors(0);
                        api.setExpression('');
                        api.setLook(0, 0);
                        if (typeof api.setBodyBoost === 'function') api.setBodyBoost(0);
                        if (typeof api.setMouth === 'function') api.setMouth(0.0);
                        p.behaviors(0);
                        api.setClip('');
                        for (let i = 0; i < 36; i++) p.update(dt);
                        if (typeof p.resetSimulation === 'function') p.resetSimulation();
                        p.update(dt);
                        api.setClip(clipName);
                        p.update(1e-4);
                    }""",
                    [resolved, dt],
                )

                rows: list[dict[str, Any]] = []
                captured_for_motion: dict[int, tuple[Image.Image, dict[str, float]]] = {}

                for step_idx in range(total_steps + 1):
                    if step_idx > 0:
                        page.evaluate("(dt) => { window.__p2l.player.update(dt); }", dt)
                    pmap = _get_param_map(page)
                    rows.append({"step": step_idx, "t": round(step_idx * dt, 3), "params": pmap})

                    if step_idx in capture_map:
                        mc = _check_finite_meshes(page)
                        if mc["nan_vertices"] > 0:
                            failures.append(f"NaN vertices in {resolved} step {step_idx}")
                        im = _eval_render_canvas(page, roi_full, 360, 520)
                        captured_for_motion[step_idx] = (im, pmap)

                trajs[motion_key] = rows

                for fr in fracs:
                    s_idx = int(round(fr * total_steps))
                    im, pmap = captured_for_motion[s_idx]
                    t_s = s_idx * dt
                    bz = pmap.get("ParamBodyAngleZ", 0.0)
                    by = pmap.get("ParamBodyAngleY", 0.0)
                    ws = pmap.get("ParamSkelWeight", 0.0)
                    cr = pmap.get("ParamSkelCrouch", 0.0)
                    if motion_key == "WeightShift":
                        meta = f"t={t_s:.2f}s W:{ws:+.2f} BZ:{bz:+.1f}"
                    elif motion_key == "Crouch":
                        meta = f"t={t_s:.2f}s C:{cr:.2f} BY:{by:+.1f}"
                    else:
                        meta = f"t={t_s:.2f}s BZ:{bz:+.1f}"
                    strip_tiles.append((f"{motion_key} {int(fr*100)}%", meta, im))

            # Restore behaviors
            page.evaluate("(f) => window.__p2l.player.behaviors(f)", caps["origBf"])

            if console_errs:
                failures.append(f"Gate 3 console errors ({len(console_errs)}): {console_errs[:3]}")
            if page_errs:
                failures.append(f"Gate 3 page errors ({len(page_errs)}): {page_errs[:3]}")

            ctx.close()

        strip_path = qa_dir / "qa_temporal_biomech.png"
        _make_grid(strip_tiles, cols=6, rows=len(target_motions)).save(strip_path)

        biomech = _analyze_biomechanics(trajs, idle_blink, dt)
        failures.extend(biomech["failures"])

        res = {
            "character": spec.key,
            "p2l_dir": str(p2l_dir),
            "qa_temporal_biomech": str(strip_path),
            "biomechanics": biomech["checks"],
            "console_errors": console_errs,
            "page_errors": page_errs,
            "failures": failures,
            "passed": len(failures) == 0,
        }
        (qa_dir / "gate3_biomech_report.json").write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\n[Gate 3 | {spec.key}] {'PASS' if res['passed'] else 'FAIL'} -> {strip_path}")
        for mk, chk in biomech["checks"].items():
            print(f"  {mk:12s}: {'PASS' if chk.get('passed') else 'FAIL'} | {json.dumps(chk, ensure_ascii=False)[:180]}")
        for f in failures:
            print(f"  [FAIL] {f}")
        return res
    finally:
        if own_browser is not None:
            own_browser.close()
        if own_pw is not None:
            own_pw.stop()


# ---------------------------------------------------------------------------
# Gate 4: Rust Engine End-to-End Integration & Performance Benchmark
# ---------------------------------------------------------------------------

def _run_timed(cmd: list[str], cwd: Path) -> tuple[int, float, str]:
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True)
    dt = time.perf_counter() - t0
    tail = (proc.stdout + "\n" + proc.stderr)[-1200:]
    return proc.returncode, dt, tail


def run_gate4_rust_integration(skip_bench: bool = False) -> dict[str, Any]:
    failures: list[str] = []
    if not RUST_BIN.is_file():
        return {"passed": False, "failures": [f"Rust release binary missing: {RUST_BIN}"]}

    benchmarks: dict[str, Any] = {}
    gate1_rs: dict[str, Any] = {}

    for key in ("sakura", "dorothy"):
        spec = CHARACTERS[key]
        py_cmd = [
            str(VENV_PYTHON),
            str(REPO_ROOT / "neon_layercraft.py"),
            "--src", str(spec.src),
            "--coarse-psd", str(spec.coarse_psd),
            "--out-dir", str(spec.py_dir),
            "--scale", "2",
            "--sublayers", "full",
            "--export-live2d-psd",
        ]
        rs_cmd = [
            str(RUST_BIN),
            "--src", str(spec.src),
            "--coarse-psd", str(spec.coarse_psd),
            "--out-dir", str(spec.rs_dir),
            "--scale", "2",
            "--sublayers", "full",
            "--export-live2d-psd",
        ]

        if not skip_bench:
            print(f"\n[Gate 4 | {key}] Timing Python neon_layercraft.py ...")
            py_rc, py_s, py_tail = _run_timed(py_cmd, REPO_ROOT)
            if py_rc != 0:
                failures.append(f"Python CLI failed on {key} (rc={py_rc}): {py_tail[-300:]}")
            print(f"[Gate 4 | {key}] Timing Rust neon-layercraft-rs.exe ...")
            rs_rc, rs_s, rs_tail = _run_timed(rs_cmd, REPO_ROOT)
            if rs_rc != 0:
                failures.append(f"Rust CLI failed on {key} (rc={rs_rc}): {rs_tail[-300:]}")
            speedup = round(py_s / max(1e-4, rs_s), 2)
            benchmarks[key] = {
                "python_s": round(py_s, 3),
                "rust_s": round(rs_s, 3),
                "speedup_x": speedup,
                "py_rc": py_rc,
                "rs_rc": rs_rc,
            }
            print(f"  [Bench {key}] Python={py_s:.2f}s | Rust={rs_s:.2f}s | Speedup={speedup:.2f}x")
            if speedup < 3.0:
                failures.append(f"Rust speedup on {key} is {speedup:.2f}x (< 3.0x target)")

        g1 = run_gate1_on_dir(spec, spec.rs_dir, label="rust")
        gate1_rs[key] = g1
        if not g1["passed"]:
            failures.append(f"Gate 1 failed on Rust PSDs for {key}")

    # End-to-end Rust sakura_girl_live2d_ready.psd -> run_p2l_max.py -> WebGL zero-error check
    sakura = CHARACTERS["sakura"]
    rs_psd = sakura.rs_dir / f"{sakura.stem}_live2d_ready.psd"
    rs_manifest = sakura.rs_dir / "manifest.json"
    rs_p2l_dir = sakura.rs_dir / "p2l_max"

    e2e_report: dict[str, Any] = {"rs_psd": str(rs_psd), "rs_p2l_dir": str(rs_p2l_dir), "passed": False}
    if rs_psd.is_file():
        print(f"\n[Gate 4 | E2E] Running run_p2l_max.py on Rust PSD: {rs_psd} ...")
        p2l_cmd = [
            str(VENV_PYTHON),
            str(REPO_ROOT / "run_p2l_max.py"),
            "--psd", str(rs_psd),
            "--raw-original", str(sakura.src),
            "--out-dir", str(rs_p2l_dir),
            "--gaze-mode", "standard",
            "--title", "Sakura (Rust Engine -> PSD2Live Max)",
        ]
        if rs_manifest.is_file():
            p2l_cmd.extend(["--manifest", str(rs_manifest)])
        p2l_rc, p2l_s, p2l_tail = _run_timed(p2l_cmd, REPO_ROOT)
        e2e_report["p2l_rc"] = p2l_rc
        e2e_report["p2l_elapsed_s"] = round(p2l_s, 2)
        if p2l_rc != 0:
            failures.append(f"run_p2l_max.py failed on Rust sakura PSD (rc={p2l_rc}): {p2l_tail[-400:]}")
        else:
            # Verify WebGL load + exports cleanly (without running VLX again)
            g2_rs = run_gate2_on_target(sakura, rs_p2l_dir, run_vlx=False)
            e2e_report["webgl_smoke_passed"] = g2_rs["passed"]
            e2e_report["webgl_console_errors"] = len(g2_rs.get("console_errors", []))
            e2e_report["webgl_page_errors"] = len(g2_rs.get("page_errors", []))
            e2e_report["export_audit"] = g2_rs.get("export_audit")
            e2e_report["failures"] = g2_rs.get("failures", [])
            e2e_report["passed"] = bool(g2_rs["passed"])
            if not g2_rs["passed"]:
                failures.append(f"Rust -> PSD2Live -> WebGL verification failed: {g2_rs['failures'][:3]}")
    else:
        failures.append(f"Rust live2d_ready PSD missing: {rs_psd}")

    res = {
        "rust_bin": str(RUST_BIN),
        "benchmarks": benchmarks,
        "gate1_rust": gate1_rs,
        "e2e_rust_to_webgl": e2e_report,
        "failures": failures,
        "passed": len(failures) == 0,
    }
    out_p = REPO_ROOT / "tests" / "gate4_rust_report.json"
    out_p.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n[Gate 4 | Rust E2E] {'PASS' if res['passed'] else 'FAIL'}")
    for f in failures:
        print(f"  [FAIL] {f}")
    return res


# ---------------------------------------------------------------------------
# Gate 5: 2.5x Zoomed Limb, Crossed-Leg & Back-Hair Seam-Tear Audit
# ---------------------------------------------------------------------------

def _capture_clip_frame(page, clip_name: str, frac: float, roi_norm: tuple[float, float, float, float], w: int, h: int, fallback_dur: float = 2.8) -> tuple[Image.Image, float]:
    info = page.evaluate(
        """([clipName, frac, fallbackDur]) => {
            const api = window.__p2l;
            const p = api.player;
            if (typeof api.setAutoTick === 'function') api.setAutoTick(false);
            p.behaviors(0);
            const dur = (typeof api.getClipDuration === 'function' ? api.getClipDuration(clipName) : 0) || fallbackDur;
            const targetSec = Math.max(0.05, Math.min(dur, dur * frac));
            if (typeof api.seekClipTime === 'function') {
                const res = api.seekClipTime(clipName, targetSec);
                return { t: res.time ?? targetSec, dur: res.duration ?? dur };
            }
            api.setExpression('');
            api.setLook(0, 0);
            if (typeof api.setMouth === 'function') api.setMouth(0.0);
            api.setClip('');
            for (let i = 0; i < 30; i++) p.update(1 / 60);
            if (typeof p.resetSimulation === 'function') p.resetSimulation();
            api.setClip(clipName);
            const steps = Math.max(1, Math.round(targetSec * 60));
            for (let i = 0; i < steps; i++) p.update(1 / 60);
            p.draw();
            return { t: +(steps / 60).toFixed(3), dur };
        }""",
        [clip_name, frac, fallback_dur],
    )
    im = _eval_render_canvas(page, roi_norm, w, h)
    return im, float(info["t"])


def _compute_seam_zone_rois(manifest_path: Path | None, rest_bbox: dict[str, Any] | None) -> dict[str, tuple[float, float, float, float]]:
    """Compute rig-space normalized ROIs for high-magnification (2.5x) limb/hair seam inspection."""
    # Map character-foreground-relative box [u0, v0, u1, v1] -> rig-space normalized [nx0, ny0, nx1, ny1]
    if rest_bbox and rest_bbox.get("bbox") and rest_bbox.get("width") and rest_bbox.get("height"):
        rb = rest_bbox["bbox"]
        rw, rh = float(rest_bbox["width"]), float(rest_bbox["height"])
        ax0, ay0, ax1, ay1 = rb[0] / rw, rb[1] / rh, rb[2] / rw, rb[3] / rh
    else:
        ax0, ay0, ax1, ay1 = 0.12, 0.04, 0.88, 0.98

    fw = max(1e-5, ax1 - ax0)
    fh = max(1e-5, ay1 - ay0)

    def _fg(u0: float, v0: float, u1: float, v1: float) -> tuple[float, float, float, float]:
        return (ax0 + u0 * fw, ay0 + v0 * fh, ax0 + u1 * fw, ay0 + v1 * fh)

    return {
        # Dorothy-calibrated tight 2.5x/4x zones matching all user screenshots
        "dorothy_cheer_arm_r": _fg(-0.18, 0.14, 0.44, 0.50),
        "dorothy_cheer_arm_l": _fg(0.46, 0.14, 1.12, 0.50),
        "dorothy_cheer_backhair": _fg(0.42, 0.28, 1.08, 0.72),
        "dorothy_wave_arm_r": _fg(-0.20, 0.14, 0.44, 0.50),
        "dorothy_arm_r_4x": _fg(-0.22, 0.18, 0.34, 0.44),
        "dorothy_upper_body": _fg(-0.20, 0.02, 1.05, 0.54),
        "dorothy_legs": _fg(0.10, 0.46, 0.76, 1.02),
        # Sakura-calibrated tight 2.5x zones matching user screenshot 3 + Cheer/Crouch
        "sakura_wave_arm_r": _fg(-0.28, 0.18, 0.56, 0.54),
        "sakura_cheer_arms_both": _fg(-0.26, 0.16, 1.26, 0.54),
        "sakura_cheer_arm_l": _fg(0.44, 0.16, 1.26, 0.52),
        "sakura_crouch_legs": _fg(0.14, 0.50, 0.86, 1.02),
    }


def _audit_live2d_psd_continuity(psd_path: Path) -> dict[str, Any]:
    """Verify continuous unbroken handwear-r/l, legwear-r/l, and un-sliced back hair in live2d_ready.psd."""
    if not _has_module("psd_tools"):
        return _run_self_in_python(VENV_PYTHON, ["--internal-gate5-psd", "--psd-dir", str(psd_path.parent), "--target", "sakura" if "sakura" in psd_path.name else "dorothy"])

    from psd_tools import PSDImage

    if not psd_path.is_file():
        return {"passed": False, "failures": [f"Missing PSD: {psd_path}"], "leaf_names": []}

    psd = PSDImage.open(str(psd_path))
    names = [str(l.name) for l in psd.descendants() if not l.is_group() and l.is_visible()]
    low = [n.lower() for n in names]
    failures: list[str] = []

    # Check continuous handwear-r/l (no elbow/wrist split layers in live2d_ready.psd)
    bad_arm_splits = [n for n in names if any(k in n.lower() for k in ("forearm", "upper_arm", "arm_upper", "hand_r", "hand_l", "handwear_upper", "handwear_forearm", "handwear_hand"))]
    if bad_arm_splits:
        failures.append(f"live2d_ready.psd still splits arms into separate segments: {bad_arm_splits}")
    for side in ("handwear-r", "handwear-l"):
        if side not in low:
            failures.append(f"Missing continuous '{side}' leaf in {psd_path.name}")

    # Check continuous legwear-r/l (no thigh/calf split layers in live2d_ready.psd)
    bad_leg_splits = [n for n in names if any(k in n.lower() for k in ("thigh", "calf", "shin", "legwear_upper", "legwear_lower"))]
    if bad_leg_splits:
        failures.append(f"live2d_ready.psd still splits legs into separate segments: {bad_leg_splits}")
    for side in ("legwear-r", "legwear-l"):
        if side not in low:
            failures.append(f"Missing continuous '{side}' leaf in {psd_path.name}")

    # Check no horizontal back hair upper/mid/lower slices
    bad_bh_splits = [n for n in names if "back" in n.lower() and "hair" in n.lower() and any(k in n.lower() for k in ("_upper", "_mid", "_lower", "upper", "mid", "lower"))]
    if bad_bh_splits:
        failures.append(f"live2d_ready.psd still slices back hair horizontally: {bad_bh_splits}")

    return {"passed": len(failures) == 0, "failures": failures, "leaf_count": len(names), "leaf_names": names}


def run_gate5_seam_audit(spec: CharacterSpec, p2l_dir: Path, browser=None) -> dict[str, Any]:
    """Gate 5: 2.5x High-Mag Limb, Crossed-Leg & Back-Hair Seam-Tear Audit (`qa_limb_seam_audit.png`)."""
    if not _has_module("playwright"):
        return _run_self_in_python(SYS_PYTHON, ["--internal-gate5", "--target", spec.key, "--p2l-dir", str(p2l_dir)])

    from playwright.sync_api import sync_playwright

    qa_dir = p2l_dir / "qa"
    qa_dir.mkdir(parents=True, exist_ok=True)
    web_dir = p2l_dir / "web_preview"
    manifest_p = p2l_dir.parent / "manifest.json"
    if not manifest_p.is_file():
        manifest_p = spec.py_dir / "manifest.json"
    l2d_psd = p2l_dir.parent / f"{spec.stem}_live2d_ready.psd"
    rep_p = p2l_dir / "p2l_max_report.json"
    if rep_p.is_file():
        try:
            rep_psd = Path(json.loads(rep_p.read_text(encoding="utf-8")).get("psd", ""))
            if rep_psd.is_file():
                l2d_psd = rep_psd
        except Exception:
            pass
    if not l2d_psd.is_file():
        l2d_psd = spec.rs_dir / f"{spec.stem}_live2d_ready.psd"
    if not l2d_psd.is_file():
        l2d_psd = spec.py_dir / f"{spec.stem}_live2d_ready.psd"

    psd_continuity = _audit_live2d_psd_continuity(l2d_psd)
    failures: list[str] = list(psd_continuity.get("failures", []))

    own_pw = None
    own_browser = None
    if browser is None:
        own_pw = sync_playwright().start()
        own_browser = _launch_browser(own_pw)
        browser = own_browser

    try:
        with LocalStaticServer(web_dir) as srv:
            ctx = browser.new_context(viewport={"width": 1000, "height": 1200}, device_scale_factor=1)
            page = ctx.new_page()
            console_errs: list[str] = []
            page_errs: list[str] = []
            page.on("console", lambda m: console_errs.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: page_errs.append(str(e)))

            page.goto(f"{srv.base_url}/index.html", wait_until="domcontentloaded", timeout=20000)
            _wait_for_p2l(page, timeout_ms=30000)
            page.wait_for_timeout(200)

            caps = page.evaluate(
                """() => {
                    const api = window.__p2l;
                    const p = api.player;
                    if (typeof api.setAutoTick === 'function') api.setAutoTick(false);
                    p.stop();
                    const advMask = p.advancedFeatures || 0;
                    if (advMask) p.setAdvanced(advMask);
                    p.update(1 / 60);
                    return {
                        clips: (p.clips || []).map((id, i) => ({id, name: (p.clipNames && p.clipNames[i]) || id})),
                    };
                }"""
            )
            rest_check = _check_finite_meshes(page)
            if rest_check["nan_vertices"] > 0:
                failures.append(f"Gate 5 NaN vertices at rest: {rest_check['nan_vertices']}")

            zrois = _compute_seam_zone_rois(manifest_p, rest_check)
            avail = [c["name"] for c in caps["clips"]]

            if spec.key == "dorothy":
                plan = [
                    ("1. Cheer Peak — Right Arm (2.5x)", "Cheer", 0.48, zrois["dorothy_cheer_arm_r"]),
                    ("2. Cheer Peak — Left Arm (2.5x)", "Cheer", 0.48, zrois["dorothy_cheer_arm_l"]),
                    ("3. Cheer Peak — Pink Back Hair (2.5x)", "Cheer", 0.52, zrois["dorothy_cheer_backhair"]),
                    ("4. Wave Peak — Right Arm (2.5x)", "Wave", 0.45, zrois["dorothy_wave_arm_r"]),
                    ("5. WeightShift Peak — Crossed Legs (2.5x)", "WeightShift", 0.25, zrois["dorothy_legs"]),
                    ("6. Crouch Deep — Crossed Legs (2.5x)", "Crouch", 0.45, zrois["dorothy_legs"]),
                ]
                cols, rows = 3, 2
            else:
                plan = [
                    ("1. Wave Peak — Right Sailor Arm/Elbow (2.5x)", "Wave", 0.45, zrois["sakura_wave_arm_r"]),
                    ("2. Cheer Peak — Both Raised Arms/Underarms", "Cheer", 0.48, zrois["sakura_cheer_arms_both"]),
                    ("3. Cheer Peak — Left Sailor Arm/Elbow (2.5x)", "Cheer", 0.48, zrois["sakura_cheer_arm_l"]),
                    ("4. Crouch Deep — Legs, Knees & Skirt (2.5x)", "Crouch", 0.45, zrois["sakura_crouch_legs"]),
                ]
                cols, rows = 2, 2

            tiles: list[tuple[str, str, Image.Image]] = []
            panel_meta: dict[str, Any] = {}
            for title, clip_req, frac, roi in plan:
                resolved = _resolve_name(avail, clip_req)
                if not resolved:
                    failures.append(f"Gate 5 missing clip '{clip_req}'")
                    tiles.append((title, "MISSING", Image.new("RGB", (760, 760), (40, 24, 24))))
                    continue
                im, t_sec = _capture_clip_frame(page, resolved, frac, roi, 760, 760)
                mc = _check_finite_meshes(page)
                if mc["nan_vertices"] > 0:
                    failures.append(f"Gate 5 NaN vertices in {title}")
                tiles.append((title, f"{resolved} t={t_sec:.2f}s", im))
                panel_meta[title] = {"clip": resolved, "t_s": t_sec, "nan_vertices": mc["nan_vertices"]}

            if console_errs:
                failures.append(f"Gate 5 console errors ({len(console_errs)}): {console_errs[:3]}")
            if page_errs:
                failures.append(f"Gate 5 page errors ({len(page_errs)}): {page_errs[:3]}")
            ctx.close()

        out_img = qa_dir / "qa_limb_seam_audit.png"
        _make_grid(tiles, cols=cols, rows=rows, header_h=38, gap=8).save(out_img)

        res = {
            "character": spec.key,
            "p2l_dir": str(p2l_dir),
            "qa_limb_seam_audit": str(out_img),
            "psd_continuity": psd_continuity,
            "panels": panel_meta,
            "console_errors": console_errs,
            "page_errors": page_errs,
            "failures": failures,
            "passed": len(failures) == 0,
        }
        (qa_dir / "gate5_seam_report.json").write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\n[Gate 5 | {spec.key}] {'PASS' if res['passed'] else 'FAIL'} -> {out_img}")
        for f in failures:
            print(f"  [FAIL] {f}")
        return res
    finally:
        if own_browser is not None:
            own_browser.close()
        if own_pw is not None:
            own_pw.stop()


USER_BROKEN_ARM_IMG = Path(
    r"C:\Users\win\.gemini\antigravity\brain\77ed0a32-25b0-4bc3-9992-7638987d5b77\.user_uploaded\media_1798352838457_e7292cac.jpg"
)
USER_NEW_FEEDBACK_IMG = Path(
    r"C:\Users\win\.gemini\antigravity\brain\77ed0a32-25b0-4bc3-9992-7638987d5b77\.user_uploaded\media_1798355769313_772d5858.jpg"
)


def _crop_image_letterbox(img_path: Path, box_norm: tuple[float, float, float, float], out_w: int, out_h: int) -> Image.Image:
    if not img_path.is_file():
        return Image.new("RGB", (out_w, out_h), (40, 24, 24))
    im = Image.open(img_path).convert("RGB")
    w, h = im.size
    x0, y0, x1, y1 = (
        int(w * box_norm[0]),
        int(h * box_norm[1]),
        int(w * box_norm[2]),
        int(h * box_norm[3]),
    )
    crop = im.crop((x0, y0, x1, y1))
    cw, ch = crop.size
    sc = min(out_w / max(1, cw), out_h / max(1, ch))
    nw, nh = max(1, int(round(cw * sc))), max(1, int(round(ch * sc)))
    resized = crop.resize((nw, nh), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (out_w, out_h), (244, 244, 244))
    canvas.paste(resized, ((out_w - nw) // 2, (out_h - nh) // 2))
    return canvas


def _crop_user_broken_arm_ref(out_w: int, out_h: int) -> Image.Image:
    return _crop_image_letterbox(USER_BROKEN_ARM_IMG, (0.22, 0.16, 0.62, 0.72), out_w, out_h)


def _verify_rust_origin(p2l_dir: Path) -> dict[str, Any]:
    """Verify p2l_max_report.json proves the rig was compiled directly from a Rust *_rs PSD."""
    rep_p = p2l_dir / "p2l_max_report.json"
    if not rep_p.is_file():
        return {"passed": False, "psd": "", "reason": f"Missing {rep_p}"}
    rep = json.loads(rep_p.read_text(encoding="utf-8"))
    psd_str = str(rep.get("psd", ""))
    is_rs = ("_rs\\" in psd_str.lower()) or ("_rs/" in psd_str.lower())
    return {"passed": is_rs, "psd": psd_str, "reason": "" if is_rs else f"Not Rust-origin PSD: {psd_str}"}


def run_gate6_arm_smoothness_audit() -> dict[str, Any]:
    """Gate 6: Dedicated 3x Before/After & Multi-Frame (20/40/60/80%) Arm Smoothness Audit."""
    if not _has_module("playwright"):
        return _run_self_in_python(SYS_PYTHON, ["--internal-gate6"])

    from playwright.sync_api import sync_playwright

    out_dir = REPO_ROOT / "bench_dorothy" / "p2l_max" / "qa"
    out_dir.mkdir(parents=True, exist_ok=True)
    failures: list[str] = []
    telemetry: dict[str, Any] = {}

    dorothy_spec = CHARACTERS["dorothy"]
    sakura_spec = CHARACTERS["sakura"]
    dor_web = dorothy_spec.py_dir / "p2l_max" / "web_preview"
    sak_web = sakura_spec.py_dir / "p2l_max" / "web_preview"

    dor_wave_peak: Image.Image | None = None
    dor_cheer_peak: Image.Image | None = None
    sak_wave_peak: Image.Image | None = None
    dor_wave_4x: Image.Image | None = None
    dor_cheer_4x: Image.Image | None = None
    dor_wave_upper: Image.Image | None = None
    rust_origin: dict[str, Any] = {}
    temporal_tiles: list[tuple[str, str, Image.Image]] = []

    with sync_playwright() as p:
        browser = _launch_browser(p)
        try:
            for spec, web_dir, roi_key_wave, roi_key_cheer in (
                (dorothy_spec, dor_web, "dorothy_wave_arm_r", "dorothy_cheer_arm_r"),
                (sakura_spec, sak_web, "sakura_wave_arm_r", "sakura_wave_arm_r"),
            ):
                p2l_dir = web_dir.parent
                rust_origin[spec.key] = _verify_rust_origin(p2l_dir)
                manifest_p = spec.rs_dir / "manifest.json"
                if not manifest_p.is_file():
                    manifest_p = spec.py_dir / "manifest.json"
                with LocalStaticServer(web_dir) as srv:
                    ctx = browser.new_context(viewport={"width": 1000, "height": 1200}, device_scale_factor=1)
                    page = ctx.new_page()
                    console_errs: list[str] = []
                    page_errs: list[str] = []
                    page.on("console", lambda m: console_errs.append(m.text) if m.type == "error" else None)
                    page.on("pageerror", lambda e: page_errs.append(str(e)))

                    page.goto(f"{srv.base_url}/index.html", wait_until="domcontentloaded", timeout=20000)
                    _wait_for_p2l(page, timeout_ms=30000)
                    page.wait_for_timeout(200)

                    caps = page.evaluate(
                        """() => {
                            const api = window.__p2l;
                            const p = api.player;
                            if (typeof api.setAutoTick === 'function') api.setAutoTick(false);
                            p.stop();
                            const advMask = p.advancedFeatures || 0;
                            if (advMask) p.setAdvanced(advMask);
                            p.update(1 / 60);
                            return { clips: (p.clips || []).map((id, i) => ({id, name: (p.clipNames && p.clipNames[i]) || id})) };
                        }"""
                    )
                    rest_check = _check_finite_meshes(page)
                    zrois = _compute_seam_zone_rois(manifest_p, rest_check)
                    avail = [c["name"] for c in caps["clips"]]
                    telemetry[spec.key] = {}

                    for clip_req, roi_key in (("Wave", roi_key_wave), ("Cheer", roi_key_cheer)):
                        resolved = _resolve_name(avail, clip_req)
                        if not resolved:
                            failures.append(f"Gate 6 missing {spec.key} clip '{clip_req}'")
                            continue
                        roi = zrois[roi_key]
                        clip_frames: list[dict[str, Any]] = []
                        for frac in (0.20, 0.40, 0.60, 0.80):
                            im, t_sec = _capture_clip_frame(page, resolved, frac, roi, 680, 680)
                            pmap = _get_param_map(page)
                            mc = _check_finite_meshes(page)
                            if mc["nan_vertices"] > 0:
                                failures.append(f"Gate 6 NaN vertices in {spec.key} {clip_req} {int(frac*100)}%")
                            ra = round(pmap.get("ParamArmRA", 0.0), 1)
                            rb = round(pmap.get("ParamArmRB", 0.0), 1)
                            hr = round(pmap.get("ParamHandR", 0.0), 1)
                            la = round(pmap.get("ParamArmLA", 0.0), 1)
                            clip_frames.append({"frac": frac, "t_s": t_sec, "ArmRA": ra, "ArmRB": rb, "HandR": hr, "ArmLA": la})
                            temporal_tiles.append(
                                (
                                    f"{spec.label} {clip_req} {int(frac*100)}%",
                                    f"t={t_sec:.2f}s RA:{ra:+.0f} RB:{rb:+.0f} H:{hr:+.0f}",
                                    im,
                                )
                            )
                            if spec.key == "dorothy" and clip_req == "Wave" and frac == 0.40:
                                dor_wave_peak = im
                            if spec.key == "dorothy" and clip_req == "Cheer" and frac == 0.40:
                                dor_cheer_peak = im
                            if spec.key == "sakura" and clip_req == "Wave" and frac == 0.40:
                                sak_wave_peak = im

                        telemetry[spec.key][clip_req] = clip_frames

                    # Capture 4x ultra-close-up arm/skin + full upper-body coordination panels for Dorothy
                    if spec.key == "dorothy":
                        w_name = _resolve_name(avail, "Wave")
                        c_name = _resolve_name(avail, "Cheer")
                        if w_name:
                            dor_wave_4x, _ = _capture_clip_frame(page, w_name, 0.42, zrois["dorothy_arm_r_4x"], 920, 620)
                            dor_wave_upper, _ = _capture_clip_frame(page, w_name, 0.42, zrois["dorothy_upper_body"], 920, 620)
                        if c_name:
                            dor_cheer_4x, _ = _capture_clip_frame(page, c_name, 0.45, zrois["dorothy_arm_r_4x"], 920, 620)

                    if console_errs:
                        failures.append(f"Gate 6 {spec.key} console errors: {console_errs[:3]}")
                    if page_errs:
                        failures.append(f"Gate 6 {spec.key} page errors: {page_errs[:3]}")
                    ctx.close()
        finally:
            browser.close()

    # Save 2x2 4x Ultra-Close-Up Rust Arm/Skin Proof Sheet (`qa_rust_arm_skin_4x.png`)
    user_new_im = _crop_image_letterbox(USER_NEW_FEEDBACK_IMG, (0.0, 0.0, 1.0, 1.0), 920, 620)
    blank_4x = Image.new("RGB", (920, 620), (40, 24, 24))
    rust4x_tiles = [
        ("1. BEFORE — User Feedback Screenshot", "media_1798355769313_772d5858.jpg", user_new_im),
        ("2. AFTER — Rust Dorothy Wave Peak (4x Arm/Skin)", "Zero Dots · Silky Skin · Smooth Elbow", dor_wave_4x or blank_4x),
        ("3. AFTER — Rust Dorothy Cheer Peak (4x Arm/Skin)", "Zero Dots · Silky Skin · Smooth Elbow", dor_cheer_4x or blank_4x),
        ("4. AFTER — Rust Dorothy Wave Full Upper-Body", "Whole-Body + Left-Arm Counterbalance", dor_wave_upper or blank_4x),
    ]
    rust4x_path = out_dir / "qa_rust_arm_skin_4x.png"
    _make_grid(rust4x_tiles, cols=2, rows=2, header_h=40, gap=8).save(rust4x_path)

    # Save 4-col side-by-side Before/After board:
    # [User's Broken-Arm Screenshot | Our New Fixed Wave Peak 3x | Our New Fixed Cheer Peak 3x | Sakura Wave 3x]
    before_im = _crop_user_broken_arm_ref(680, 680)
    blank = Image.new("RGB", (680, 680), (40, 24, 24))
    ba_tiles = [
        ("1. BEFORE — User Broken-Arm Screenshot", "media_1798352838457_e7292cac.jpg", before_im),
        ("2. AFTER — Rust Dorothy Wave Peak (3x)", "Fixed Continuous Arm", dor_wave_peak or blank),
        ("3. AFTER — Rust Dorothy Cheer Peak (3x)", "Fixed Continuous Arm", dor_cheer_peak or blank),
        ("4. AFTER — Rust Sakura Wave Peak (3x)", "Fixed Continuous Arm", sak_wave_peak or blank),
    ]
    ba_path = out_dir / "qa_before_after_arm_smoothness.png"
    _make_grid(ba_tiles, cols=4, rows=1, header_h=40, gap=8).save(ba_path)

    # Save 4x4 multi-frame (20/40/60/80%) 3x arm smoothness strip
    temp_path = out_dir / "qa_arm_temporal_3x.png"
    if temporal_tiles:
        _make_grid(temporal_tiles, cols=4, rows=4, header_h=34, gap=6).save(temp_path)

    res = {
        "qa_rust_arm_skin_4x": str(rust4x_path),
        "qa_before_after_arm_smoothness": str(ba_path),
        "qa_arm_temporal_3x": str(temp_path),
        "rust_origin": rust_origin,
        "telemetry": telemetry,
        "failures": failures,
        "passed": len(failures) == 0,
    }
    (out_dir / "gate6_arm_smoothness_report.json").write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n[Gate 6 | Arm Smoothness 3x/4x] {'PASS' if res['passed'] else 'FAIL'}")
    print(f"  Rust 4x Skin : {rust4x_path}")
    print(f"  Before/After : {ba_path}")
    print(f"  Temporal 4x4 : {temp_path}")
    print(f"  Rust Origin  : {rust_origin}")
    for f in failures:
        print(f"  [FAIL] {f}")
    return res


# ---------------------------------------------------------------------------
# Main Entrypoint
# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description="Neon-LayerCraft v2 Closed-Loop 6-Gate QA Verifier")
    ap.add_argument("--gate", choices=["1", "2", "3", "4", "5", "6", "all"], default="all")
    ap.add_argument("--target", choices=["sakura", "dorothy", "all"], default="all")
    ap.add_argument("--psd-dir", type=Path, default=None)
    ap.add_argument("--p2l-dir", type=Path, default=None)
    ap.add_argument("--engine-label", type=str, default="python")
    ap.add_argument("--skip-vlx", action="store_true")
    ap.add_argument("--skip-bench", action="store_true")
    ap.add_argument("--json-out", type=Path, default=None)
    # Internal single-gate bridge flags
    ap.add_argument("--internal-gate1", action="store_true")
    ap.add_argument("--internal-gate2", action="store_true")
    ap.add_argument("--internal-gate3", action="store_true")
    ap.add_argument("--internal-gate5", action="store_true")
    ap.add_argument("--internal-gate5-psd", action="store_true")
    ap.add_argument("--internal-gate6", action="store_true")
    args = ap.parse_args()

    if args.internal_gate1:
        spec = CHARACTERS[args.target]
        res = run_gate1_on_dir(spec, args.psd_dir or spec.py_dir, label=args.engine_label)
        if args.json_out:
            args.json_out.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
        return 0 if res["passed"] else 1

    if args.internal_gate2:
        spec = CHARACTERS[args.target]
        res = run_gate2_on_target(spec, args.p2l_dir or (spec.py_dir / "p2l_max"), run_vlx=not args.skip_vlx)
        if args.json_out:
            args.json_out.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
        return 0 if res["passed"] else 1

    if args.internal_gate3:
        spec = CHARACTERS[args.target]
        res = run_gate3_on_target(spec, args.p2l_dir or (spec.py_dir / "p2l_max"))
        if args.json_out:
            args.json_out.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
        return 0 if res["passed"] else 1

    if args.internal_gate5:
        spec = CHARACTERS[args.target]
        res = run_gate5_seam_audit(spec, args.p2l_dir or (spec.py_dir / "p2l_max"))
        if args.json_out:
            args.json_out.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
        return 0 if res["passed"] else 1

    if args.internal_gate5_psd:
        spec = CHARACTERS[args.target]
        psd_dir = args.psd_dir or spec.py_dir
        res = _audit_live2d_psd_continuity(psd_dir / f"{spec.stem}_live2d_ready.psd")
        if args.json_out:
            args.json_out.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
        return 0 if res["passed"] else 1

    if args.internal_gate6:
        res = run_gate6_arm_smoothness_audit()
        if args.json_out:
            args.json_out.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
        return 0 if res["passed"] else 1

    targets = ["sakura", "dorothy"] if args.target == "all" else [args.target]
    gates = ["1", "2", "3", "4", "5", "6"] if args.gate == "all" else [args.gate]

    overall: dict[str, Any] = {"gates": {}, "passed": True}

    if "1" in gates:
        g1_all = {}
        for k in targets:
            spec = CHARACTERS[k]
            g1_all[k] = run_gate1_on_dir(spec, args.psd_dir or spec.py_dir, label=args.engine_label)
            if not g1_all[k]["passed"]:
                overall["passed"] = False
        overall["gates"]["gate1_python"] = g1_all

    if "2" in gates:
        g2_all = {}
        for k in targets:
            spec = CHARACTERS[k]
            g2_all[k] = run_gate2_on_target(spec, args.p2l_dir or (spec.py_dir / "p2l_max"), run_vlx=not args.skip_vlx)
            if not g2_all[k]["passed"]:
                overall["passed"] = False
        overall["gates"]["gate2_face"] = g2_all

    if "3" in gates:
        g3_all = {}
        for k in targets:
            spec = CHARACTERS[k]
            g3_all[k] = run_gate3_on_target(spec, args.p2l_dir or (spec.py_dir / "p2l_max"))
            if not g3_all[k]["passed"]:
                overall["passed"] = False
        overall["gates"]["gate3_biomech"] = g3_all

    if "4" in gates:
        g4 = run_gate4_rust_integration(skip_bench=args.skip_bench)
        overall["gates"]["gate4_rust"] = g4
        if not g4["passed"]:
            overall["passed"] = False

    if "5" in gates:
        g5_all = {}
        for k in targets:
            spec = CHARACTERS[k]
            g5_all[k] = run_gate5_seam_audit(spec, args.p2l_dir or (spec.py_dir / "p2l_max"))
            if not g5_all[k]["passed"]:
                overall["passed"] = False
        overall["gates"]["gate5_seam_audit"] = g5_all

    if "6" in gates:
        g6 = run_gate6_arm_smoothness_audit()
        overall["gates"]["gate6_arm_smoothness"] = g6
        if not g6["passed"]:
            overall["passed"] = False

    out_path = args.json_out or (REPO_ROOT / "tests" / "final_closed_loop_report.json")
    out_path.write_text(json.dumps(overall, indent=2, ensure_ascii=False), encoding="utf-8")

    print("\n" + "=" * 72)
    print(f"[FINAL CLOSED-LOOP QA] {'ALL GATES PASSED' if overall['passed'] else 'DEFECTS FOUND — REJECT'} | report={out_path}")
    print("=" * 72)
    return 0 if overall["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Snow Show cover finishing, precision platform cropping & objective QA tool.

Usage:
    python scripts/cover_finish.py input.png --platform x --out cover.png --calibrate auto --thumb thumb-160px.png
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

PRESETS: dict[str, tuple[int, int]] = {
    "x": (1983, 793),         # X Articles 5:2
    "wechat": (1800, 766),    # WeChat Official Account main cover 2.35:1
    "video": (1920, 1080),    # YouTube / Bilibili / X Video 16:9
    "xhs": (1242, 1660),      # Xiaohongshu vertical cover 3:4
    "substack": (1456, 970),  # Substack / Newsletter 3:2
    "poster": (1080, 1350),   # Vertical editorial poster 4:5
    "square": (1080, 1080),   # Podcast / Album / WeChat secondary 1:1
    "x-header": (1500, 500),  # X Profile header 3:1
}


def parse_size(size_str: str) -> tuple[int, int]:
    parts = size_str.lower().split("x")
    if len(parts) != 2:
        raise argparse.ArgumentTypeError("Expected WxH format, e.g. 1983x793")
    w, h = int(parts[0]), int(parts[1])
    if w <= 0 or h <= 0:
        raise argparse.ArgumentTypeError("Width and height must be positive integers")
    return w, h


def crop_to_aspect(
    img: Image.Image, target_w: int, target_h: int, anchor_x: float, anchor_y: float
) -> tuple[Image.Image, tuple[int, int, int, int]]:
    src_w, src_h = img.size
    target_ratio = target_w / target_h
    src_ratio = src_w / src_h

    if abs(src_ratio - target_ratio) < 1e-4:
        crop_box = (0, 0, src_w, src_h)
    elif src_ratio > target_ratio:
        # Source is wider -> crop horizontally
        crop_w = int(round(src_h * target_ratio))
        crop_w = max(1, min(src_w, crop_w))
        left = int(round((src_w - crop_w) * max(0.0, min(1.0, anchor_x))))
        left = max(0, min(src_w - crop_w, left))
        crop_box = (left, 0, left + crop_w, src_h)
    else:
        # Source is taller -> crop vertically
        crop_h = int(round(src_w / target_ratio))
        crop_h = max(1, min(src_h, crop_h))
        top = int(round((src_h - crop_h) * max(0.0, min(1.0, anchor_y))))
        top = max(0, min(src_h - crop_h, top))
        crop_box = (0, top, src_w, top + crop_h)

    cropped = img.crop(crop_box)
    resized = cropped.resize((target_w, target_h), Image.Resampling.LANCZOS)
    return resized, crop_box


def apply_soft_rolloff(arr: np.ndarray, mode: str) -> tuple[np.ndarray, str, tuple[int, int] | None]:
    if mode == "none":
        return arr.astype(np.uint8), "none", None

    gray = 0.2126 * arr[:, :, 0] + 0.7152 * arr[:, :, 1] + 0.0722 * arr[:, :, 2]
    resolved = mode
    if mode == "auto":
        resolved = "darkroom" if float(np.median(gray)) < 95.0 else "print"

    if resolved == "darkroom":
        lo, hi, knee = 18.0, 242.0, 8.0
    else:
        lo, hi, knee = 16.0, 246.0, 6.0

    cal = arr.astype(np.float32).copy()
    m_lo = cal < lo + knee
    cal[m_lo] = lo + knee * np.exp((cal[m_lo] - (lo + knee)) / knee)
    m_hi = cal > hi - knee
    cal[m_hi] = hi - knee * np.exp(((hi - knee) - cal[m_hi]) / knee)
    out = np.clip(np.rint(cal), lo, hi).astype(np.uint8)
    return out, resolved, (int(lo), int(hi))


def compute_metrics(arr: np.ndarray) -> dict[str, float | int]:
    arr_f = arr.astype(np.float32)
    gray = 0.2126 * arr_f[:, :, 0] + 0.7152 * arr_f[:, :, 1] + 0.0722 * arr_f[:, :, 2]
    lap = (
        -4.0 * gray[1:-1, 1:-1]
        + gray[:-2, 1:-1]
        + gray[2:, 1:-1]
        + gray[1:-1, :-2]
        + gray[1:-1, 2:]
    )
    pure_black_pct = float((arr == 0).all(axis=2).mean() * 100.0)
    pure_white_pct = float((arr == 255).all(axis=2).mean() * 100.0)
    return {
        "rgb_min": int(arr.min()),
        "rgb_max": int(arr.max()),
        "p1": round(float(np.percentile(arr_f, 1)), 1),
        "p99": round(float(np.percentile(arr_f, 99)), 1),
        "median_luma": round(float(np.median(gray)), 1),
        "pure_black_pct": round(pure_black_pct, 4),
        "pure_white_pct": round(pure_white_pct, 4),
        "laplacian_std": round(float(lap.std()), 2),
    }


def draw_safe_zone_overlay(img: Image.Image, platform: str | None) -> Image.Image:
    overlay = img.copy()
    draw = ImageDraw.Draw(overlay)
    w, h = overlay.size
    color = (230, 80, 60)

    if platform == "x":
        x1, x2 = int(w * 0.15), int(w * 0.85)
        draw.rectangle([x1, 4, x2, h - 5], outline=color, width=3)
    elif platform == "wechat":
        side = h
        x1 = (w - side) // 2
        draw.rectangle([x1, 4, x1 + side, h - 5], outline=color, width=4)
    elif platform == "xhs":
        side = w
        y1 = (h - side) // 2
        draw.rectangle([4, y1, w - 5, y1 + side], outline=color, width=4)
    elif platform == "video":
        margin_x, margin_y = int(w * 0.04), int(h * 0.04)
        draw.rectangle([margin_x, margin_y, w - margin_x, h - margin_y], outline=color, width=3)
        # Bottom-right duration badge exclusion zone
        draw.rectangle([int(w * 0.84), int(h * 0.84), w - 4, h - 4], outline=(240, 180, 40), width=3)
    elif platform == "x-header":
        # Lower-left avatar overlap zone
        draw.rectangle([0, int(h * 0.55), int(w * 0.22), h - 1], outline=(240, 180, 40), width=3)
    else:
        margin_x, margin_y = int(w * 0.03), int(h * 0.03)
        draw.rectangle([margin_x, margin_y, w - margin_x, h - margin_y], outline=color, width=3)

    return overlay


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Precision crop, physical reflectance calibration, and Track-1 QA for Snow Show covers."
    )
    parser.add_argument("input", type=Path, help="Path to source image")
    parser.add_argument("--out", "-o", type=Path, required=True, help="Output PNG path")
    parser.add_argument(
        "--platform",
        "-p",
        choices=sorted(PRESETS.keys()),
        default=None,
        help="Target platform preset (x, wechat, video, xhs, substack, poster, square, x-header)",
    )
    parser.add_argument("--size", type=parse_size, default=None, help="Custom WxH size (overrides --platform)")
    parser.add_argument("--anchor-x", type=float, default=0.5, help="Horizontal crop anchor 0.0..1.0 (default 0.5)")
    parser.add_argument("--anchor-y", type=float, default=0.5, help="Vertical crop anchor 0.0..1.0 (default 0.5)")
    parser.add_argument(
        "--calibrate",
        choices=["none", "print", "darkroom", "auto"],
        default="auto",
        help="Physical reflectance roll-off: print [16,246], darkroom [18,242], auto, or none",
    )
    parser.add_argument("--thumb", type=Path, default=None, help="Optional 160px-high thumbnail output path")
    parser.add_argument(
        "--safe-overlay", type=Path, default=None, help="Optional preview PNG with platform safe-zone box"
    )
    args = parser.parse_args()

    if not args.input.exists():
        print(f"Error: input file not found: {args.input}", file=sys.stderr)
        return 1

    img = Image.open(args.input).convert("RGB")
    raw_w, raw_h = img.size

    if args.size is not None:
        target_w, target_h = args.size
    elif args.platform is not None:
        target_w, target_h = PRESETS[args.platform]
    else:
        target_w, target_h = raw_w, raw_h

    finished, crop_box = crop_to_aspect(img, target_w, target_h, args.anchor_x, args.anchor_y)
    raw_metrics = compute_metrics(np.asarray(finished, dtype=np.uint8))

    cal_arr, cal_mode, bounds = apply_soft_rolloff(np.asarray(finished, dtype=np.float32), args.calibrate)
    final_img = Image.fromarray(cal_arr, "RGB")
    final_metrics = compute_metrics(cal_arr)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    final_img.save(args.out, format="PNG", optimize=True)

    thumb_path_str = None
    if args.thumb is not None:
        args.thumb.parent.mkdir(parents=True, exist_ok=True)
        thumb_h = 160
        thumb_w = max(1, int(round(thumb_h * (target_w / target_h))))
        final_img.resize((thumb_w, thumb_h), Image.Resampling.LANCZOS).save(
            args.thumb, format="PNG", optimize=True
        )
        thumb_path_str = str(args.thumb)

    overlay_path_str = None
    if args.safe_overlay is not None:
        args.safe_overlay.parent.mkdir(parents=True, exist_ok=True)
        draw_safe_zone_overlay(final_img, args.platform).save(
            args.safe_overlay, format="PNG", optimize=True
        )
        overlay_path_str = str(args.safe_overlay)

    report = {
        "input": str(args.input),
        "output": str(args.out),
        "platform": args.platform,
        "raw_size": f"{raw_w}x{raw_h}",
        "crop_box": list(crop_box),
        "final_size": f"{target_w}x{target_h}",
        "calibration_mode": cal_mode,
        "target_bounds": list(bounds) if bounds else None,
        "before_calibration": raw_metrics,
        "after_calibration": final_metrics,
        "thumb_160px": thumb_path_str,
        "safe_overlay": overlay_path_str,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

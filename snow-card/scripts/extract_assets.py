#!/usr/bin/env python3
"""
snow-card asset extractor:
  1. image <path>  -> Dominant color palette with visual area ratios & light/dark detection
  2. video <path>  -> Extract representative keyframes (via ffmpeg) + aggregated palette
  3. site  <url>   -> Capture public website viewport + computed typography/color tokens
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image


def rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return "#{:02X}{:02X}{:02X}".format(*rgb)


def rgb_luminance(rgb: tuple[int, int, int]) -> float:
    return (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255.0


def rgb_saturation(rgb: tuple[int, int, int]) -> float:
    mx = max(rgb) / 255.0
    mn = min(rgb) / 255.0
    return 0.0 if mx == 0 else (mx - mn) / mx


def color_distance(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def extract_palette_from_image(image_path: Path, count: int = 4) -> dict[str, Any]:
    img = Image.open(image_path).convert("RGB")
    orig_w, orig_h = img.size
    img.thumbnail((320, 320))
    quant = img.quantize(colors=16, method=Image.Quantize.MEDIANCUT)
    palette_raw = quant.getpalette() or []
    counts = quant.getcolors() or []
    total_px = sum(c for c, _ in counts) or 1

    clusters: list[dict[str, Any]] = []
    for px_count, idx in sorted(counts, key=lambda x: x[0], reverse=True):
        rgb = (
            palette_raw[idx * 3],
            palette_raw[idx * 3 + 1],
            palette_raw[idx * 3 + 2],
        )
        clusters.append(
            {
                "rgb": rgb,
                "hex": rgb_to_hex(rgb),
                "weight": px_count / total_px,
                "lum": rgb_luminance(rgb),
                "sat": rgb_saturation(rgb),
            }
        )

    # Deduplicate perceptually close clusters
    merged: list[dict[str, Any]] = []
    for c in clusters:
        matched = False
        for m in merged:
            if color_distance(c["rgb"], m["rgb"]) < 42.0:
                m["weight"] += c["weight"]
                matched = True
                break
        if not matched:
            merged.append(dict(c))

    # Pick diverse signature palette: top dominant + highest-chroma accent + distinct light/dark balance
    merged.sort(key=lambda x: x["weight"], reverse=True)
    selected: list[dict[str, Any]] = []
    if merged:
        selected.append(merged[0])

    # Reserve 1 high-chroma accent if present and distinct
    chroma_candidates = [
        c for c in merged
        if c not in selected and c["sat"] >= 0.32 and c["weight"] >= 0.008 and all(color_distance(c["rgb"], s["rgb"]) >= 48 for s in selected)
    ]
    if chroma_candidates:
        chroma_candidates.sort(key=lambda x: x["sat"] * math.sqrt(x["weight"]), reverse=True)
        accent_pick = chroma_candidates[0]
    else:
        accent_pick = None

    for c in merged:
        if len(selected) >= count - (1 if accent_pick else 0):
            break
        if c in selected or c is accent_pick:
            continue
        if all(color_distance(c["rgb"], s["rgb"]) >= 45 for s in selected):
            selected.append(c)

    if accent_pick and accent_pick not in selected:
        selected.append(accent_pick)

    # Backfill if fewer than requested
    for c in merged:
        if len(selected) >= count:
            break
        if c not in selected:
            selected.append(c)

    # Normalize ratios to sum to 100
    raw_weights = [max(0.03, s["weight"]) for s in selected]
    w_sum = sum(raw_weights) or 1.0
    int_ratios = [max(1, int(round((w / w_sum) * 100))) for w in raw_weights]
    diff = 100 - sum(int_ratios)
    if int_ratios:
        int_ratios[0] = max(1, int_ratios[0] + diff)

    arr = np.asarray(img, dtype=np.float32) / 255.0
    mean_lum = float((0.2126 * arr[:, :, 0] + 0.7152 * arr[:, :, 1] + 0.0722 * arr[:, :, 2]).mean())
    suggested_mode = "dark" if mean_lum < 0.45 else "light"

    palette_out = []
    for s, r in zip(selected, int_ratios):
        palette_out.append(
            {
                "hex": s["hex"],
                "ratio": r,
                "luminance": round(s["lum"], 3),
                "saturation": round(s["sat"], 3),
            }
        )

    best_accent = max(palette_out, key=lambda x: x["saturation"])["hex"] if palette_out else "#0066CC"
    return {
        "image": str(image_path),
        "size": {"width": orig_w, "height": orig_h},
        "mean_luminance": round(mean_lum, 3),
        "suggested_theme_mode": suggested_mode,
        "suggested_canvas": palette_out[0]["hex"] if palette_out else "#141524",
        "suggested_accent": best_accent,
        "palette": palette_out,
    }


def extract_from_video(video_path: Path, out_dir: Path, count: int = 4) -> dict[str, Any]:
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise RuntimeError("ffmpeg and ffprobe must be installed in PATH to analyze local video files.")

    out_dir.mkdir(parents=True, exist_ok=True)
    probe = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(video_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    duration = max(1.0, float(probe.stdout.strip() or "10"))
    timestamps = [duration * f for f in (0.15, 0.35, 0.60, 0.82)]

    frames = []
    for i, ts in enumerate(timestamps, start=1):
        frame_path = out_dir / f"frame_{i:02d}.jpg"
        subprocess.run(
            [ffmpeg, "-y", "-ss", f"{ts:.2f}", "-i", str(video_path), "-frames:v", "1", "-q:v", "2", str(frame_path)],
            capture_output=True,
            check=True,
        )
        if frame_path.exists():
            info = extract_palette_from_image(frame_path, count=count)
            info["timestamp_sec"] = round(ts, 2)
            frames.append(info)

    return {
        "video": str(video_path),
        "duration_sec": round(duration, 2),
        "frames": frames,
        "recommended_hero": frames[1]["image"] if len(frames) > 1 else (frames[0]["image"] if frames else None),
    }


def extract_from_site(url: str, out_dir: Path, mobile: bool = False) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    out_dir.mkdir(parents=True, exist_ok=True)
    desktop_png = out_dir / "desktop.png"
    mobile_png = out_dir / "mobile.png"

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True)
        except Exception:
            browser = p.chromium.launch(headless=True, channel="chrome")
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=2)
            try:
                page.goto(url, wait_until="networkidle", timeout=25000)
            except Exception:
                page.goto(url, wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(1500)
            page.screenshot(path=str(desktop_png), full_page=False)

            tokens = page.evaluate(
                """() => {
                    const pick = (sel) => {
                        const el = document.querySelector(sel);
                        if (!el) return null;
                        const cs = getComputedStyle(el);
                        return {
                            fontFamily: cs.fontFamily,
                            fontSize: cs.fontSize,
                            fontWeight: cs.fontWeight,
                            letterSpacing: cs.letterSpacing,
                            lineHeight: cs.lineHeight,
                            color: cs.color,
                            backgroundColor: cs.backgroundColor,
                            borderRadius: cs.borderRadius,
                            boxShadow: cs.boxShadow
                        };
                    };
                    const metaDesc = document.querySelector('meta[name="description"]');
                    return {
                        title: document.title,
                        description: metaDesc ? metaDesc.content : '',
                        url: location.href,
                        body: pick('body'),
                        h1: pick('h1'),
                        h2: pick('h2'),
                        nav: pick('header, nav'),
                        button: pick('button, a[role="button"], .btn, .button'),
                        link: pick('a')
                    };
                }"""
            )

            mobile_path_str = None
            if mobile:
                m_page = browser.new_page(viewport={"width": 390, "height": 844}, device_scale_factor=2)
                try:
                    m_page.goto(url, wait_until="domcontentloaded", timeout=20000)
                    m_page.wait_for_timeout(1200)
                    m_page.screenshot(path=str(mobile_png), full_page=False)
                    mobile_path_str = str(mobile_png)
                finally:
                    m_page.close()
        finally:
            browser.close()

    palette_info = extract_palette_from_image(desktop_png, count=4)
    return {
        "site": tokens,
        "desktop_screenshot": str(desktop_png),
        "mobile_screenshot": mobile_path_str,
        "visual_palette": palette_info,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract palette and style signals for snow-card.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_img = sub.add_parser("image", help="Extract dominant palette from an image file.")
    p_img.add_argument("path", help="Path to local image.")
    p_img.add_argument("--colors", type=int, default=4, help="Number of colors to extract (default: 4).")
    p_img.add_argument("--out", help="Optional JSON output file.")

    p_vid = sub.add_parser("video", help="Extract representative keyframes and palettes from a video file.")
    p_vid.add_argument("path", help="Path to local video.")
    p_vid.add_argument("--out-dir", required=True, help="Directory to save extracted keyframes.")
    p_vid.add_argument("--colors", type=int, default=4, help="Number of colors per frame (default: 4).")

    p_site = sub.add_parser("site", help="Probe a public website for viewport screenshot and computed CSS tokens.")
    p_site.add_argument("url", help="Target website URL.")
    p_site.add_argument("--out-dir", required=True, help="Directory to save screenshots and probe output.")
    p_site.add_argument("--mobile", action="store_true", help="Also capture a 390x844 mobile viewport.")

    args = parser.parse_args()
    if args.cmd == "image":
        res = extract_palette_from_image(Path(args.path), count=args.colors)
        if args.out:
            Path(args.out).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    elif args.cmd == "video":
        res = extract_from_video(Path(args.path), Path(args.out_dir), count=args.colors)
    else:
        res = extract_from_site(args.url, Path(args.out_dir), mobile=args.mobile)

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

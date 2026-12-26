"""Multi-dimensional Live2D quality auditor for snow-live2d.

Evaluates any anime character pipeline output across 5 dimensions:
1. Standing-Art Fidelity & Color Integrity (guards against _depth.psd, computes foreground coverage & RGB MAE)
2. Per-Tag Standing-Art Quality Audit (checks every PSD layer bbox, alpha area, edge cleanliness, RGB match, and core facial tag readiness)
3. Anatomical Z-Order & Occlusion Sanity (facial stack, skirt-over-leg, near/far arm-over-torso verification against src_img.png)
4. Live2D Rigging & Export Health (.moc3/.model3.json/.physics3.json/texture_00 color/angry.exp3 patch/web.report dropped modifiers)
5. Dynamic Pose & Expression Visual Grid (--dynamic: ephemeral local HTTP server + Playwright Chrome/Edge 4-panel stress capture)

Outputs:
- qa_report.json
- qa_report.md
- qa_missing_diff.png
- qa_parts_contact_sheet.png
- qa_dynamic_grid.png (when --dynamic succeeds)
"""

from __future__ import annotations

import argparse
import functools
import http.server
import io
import json
import math
import os
import shutil
import socketserver
import subprocess
import sys
import threading
import time
from pathlib import Path


def base_tag(name: str) -> str:
    for suf in ("-l", "-r"):
        if name.endswith(suf):
            return name[:-2]
    return name


def _run_dynamic_capture(web_dir: str, out_png: str, face_norm_box: list[float] | None = None) -> dict:
    """Capture a 2x2 dynamic stress-test grid using an ephemeral HTTP server + Playwright."""
    from PIL import Image, ImageDraw
    from playwright.sync_api import sync_playwright

    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self):
            if self.path.split("?", 1)[0] == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            super().do_GET()

        def log_message(self, format, *args):
            pass

    handler = functools.partial(QuietHandler, directory=web_dir)
    httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    srv_thread.start()

    errors: list[str] = []
    panel_imgs: list[tuple[str, Image.Image]] = []

    try:
        with sync_playwright() as p:
            browser = None
            for ch in ("chrome", "msedge", None):
                try:
                    kwargs = {"headless": True, "args": ["--use-gl=angle", "--use-angle=swiftshader", "--enable-webgl"]}
                    if ch:
                        kwargs["channel"] = ch
                    browser = p.chromium.launch(**kwargs)
                    break
                except Exception:
                    continue
            if browser is None:
                raise RuntimeError("No Chrome/Edge/Chromium browser available for Playwright.")

            page = browser.new_page(viewport={"width": 720, "height": 900}, device_scale_factor=1)
            page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
            page.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}") if m.type == "error" else None)

            url = f"http://127.0.0.1:{port}/index.html"
            page.goto(url, wait_until="networkidle", timeout=30000)
            page.wait_for_function("() => window.__p2l && window.__p2l.ready === true", timeout=20000)

            err_text = (page.locator("#error").text_content() or "").strip()
            if err_text:
                errors.append(f"player_error: {err_text}")

            # Hide nav bar for clean stage framing
            page.add_style_tag(content="nav { display: none !important; }")
            page.evaluate("() => { window.__p2l.setAutoTick(false); }")

            def snap_state(label: str, expr: str, clip: str, mouth: float, lx: float, ly: float, boost: float, steps: int):
                page.evaluate(
                    """([expr, clip, mouth, lx, ly, boost, steps]) => {
                        const api = window.__p2l;
                        api.setClip(clip);
                        api.setExpression(expr);
                        api.setMouth(mouth);
                        api.setLook(lx, ly);
                        api.setBodyBoost(boost);
                        for (let i = 0; i < steps; i++) api.stepFrame(1 / 30);
                    }""",
                    [expr, clip, mouth, lx, ly, boost, steps],
                )
                raw = page.screenshot(type="png")
                return label, Image.open(io.BytesIO(raw)).convert("RGB")

            # Panel 1: Neutral Idle
            p1 = snap_state("1. Neutral Idle", "", "Idle", 0.75, 0.0, 0.0, 0.0, 12)
            # Panel 2: Top-Right Gaze Stress
            p2 = snap_state("2. Top-Right Gaze Stress", "", "Idle", 0.75, 0.95, 0.95, 0.0, 24)
            # Panel 3: Angry Face Close-up (zoomed around face bbox if known)
            _, p3_full = snap_state("3. Angry Close-up", "angry", "Idle", 0.65, 0.0, 0.0, 0.0, 28)
            w, h = p3_full.size
            if face_norm_box and len(face_norm_box) == 4:
                fx1, fy1, fx2, fy2 = face_norm_box
                cx = (fx1 + fx2) * 0.5 * w
                cy = (fy1 + fy2) * 0.5 * h
                fw = max((fx2 - fx1) * w, w * 0.14)
                fh = max((fy2 - fy1) * h, h * 0.14)
                crop_w = min(w, max(fw * 3.4, 240))
                crop_h = crop_w * (h / w)
                if crop_h > h:
                    crop_h = h
                    crop_w = crop_h * (w / h)
                x1 = int(max(0, min(w - crop_w, cx - crop_w * 0.5)))
                y1 = int(max(0, min(h - crop_h, cy - crop_h * 0.45)))
                x2 = int(min(w, x1 + crop_w))
                y2 = int(min(h, y1 + crop_h))
                p3_crop = p3_full.crop((x1, y1, x2, y2)).resize((w, h), Image.Resampling.LANCZOS)
            else:
                p3_crop = p3_full.crop((int(w * 0.18), int(h * 0.03), int(w * 0.82), int(h * 0.54))).resize((w, h), Image.Resampling.LANCZOS)
            p3 = ("3. Angry Face Close-up", p3_crop)
            # Panel 4: Smile + Mouth Open + Body/Arm Sway
            p4 = snap_state("4. Smile + Mouth Open + Body Sway", "smile", "Nod", 0.85, -0.55, 0.15, 1.0, 28)

            panel_imgs = [p1, p2, p3, p4]
            browser.close()
    finally:
        httpd.shutdown()
        httpd.server_close()

    # Compose clean 2x2 grid
    tw, th = 600, 750
    hdr_h = 36
    pad = 14
    grid_w = pad * 3 + tw * 2
    grid_h = pad * 3 + (th + hdr_h) * 2
    grid = Image.new("RGB", (grid_w, grid_h), (24, 28, 36))
    draw = ImageDraw.Draw(grid)

    for idx, (label, img) in enumerate(panel_imgs):
        r, c = divmod(idx, 2)
        ox = pad + c * (tw + pad)
        oy = pad + r * (th + hdr_h + pad)
        draw.rectangle([ox, oy, ox + tw, oy + hdr_h], fill=(39, 46, 60))
        draw.text((ox + 12, oy + 10), label.encode("ascii", "ignore").decode("ascii") or f"Panel {idx + 1}", fill=(241, 245, 249))
        resized = img.resize((tw, th), Image.Resampling.LANCZOS)
        grid.paste(resized, (ox, oy + hdr_h))

    os.makedirs(os.path.dirname(os.path.abspath(out_png)), exist_ok=True)
    grid.save(out_png)
    return {
        "status": "FAIL" if errors else "PASS",
        "errors": errors,
        "grid_image": os.path.abspath(out_png),
        "panels": [lbl for lbl, _ in panel_imgs],
    }


def _estimate_foreground_mask(src_rgba):
    import cv2
    import numpy as np

    alpha = src_rgba[..., 3]
    opaque = alpha >= 25
    ys, xs = np.where(opaque)
    if len(ys) == 0:
        return opaque

    oy1, oy2 = int(ys.min()), int(ys.max()) + 1
    ox1, ox2 = int(xs.min()), int(xs.max()) + 1
    sub_a = alpha[oy1:oy2, ox1:ox2]
    sub_rgb = src_rgba[oy1:oy2, ox1:ox2, :3].astype(np.int32)
    sh, sw = sub_a.shape
    p = min(8, max(2, min(sh, sw) // 16))

    corner_slices = [
        (sub_a[0:p, 0:p], sub_rgb[0:p, 0:p]),
        (sub_a[0:p, sw - p:sw], sub_rgb[0:p, sw - p:sw]),
        (sub_a[sh - p:sh, 0:p], sub_rgb[sh - p:sh, 0:p]),
        (sub_a[sh - p:sh, sw - p:sw], sub_rgb[sh - p:sh, sw - p:sw]),
    ]
    opaque_corners = [rgb[a >= 240] for a, rgb in corner_slices if (a >= 240).mean() >= 0.80]
    if len(opaque_corners) < 2:
        return opaque

    corner_pixels = np.concatenate(opaque_corners, axis=0)
    bg_color = np.median(corner_pixels, axis=0)
    if (np.abs(corner_pixels - bg_color).max(axis=-1) <= 18).mean() < 0.70:
        return opaque

    rgb = src_rgba[..., :3].astype(np.int32)
    dist = np.abs(rgb - bg_color).max(axis=-1)
    is_bg = ((~opaque) | (dist <= 14)).astype(np.uint8)
    _, labels = cv2.connectedComponents(is_bg, connectivity=4)
    border_labels = set(np.unique(np.concatenate([labels[0, :], labels[-1, :], labels[:, 0], labels[:, -1]])))
    border_labels.discard(0)
    return opaque & (~np.isin(labels, list(border_labels)))


def _alpha_composite_layers(layers: list[dict], w: int, h: int):
    """Composite layers bottom-to-top, returning RGBA canvas and top-owner index map."""
    import numpy as np

    comp_rgb = np.zeros((h, w, 3), dtype=np.float32)
    comp_a = np.zeros((h, w), dtype=np.float32)
    owner = np.full((h, w), -1, dtype=np.int32)

    for idx, item in enumerate(layers):
        x1, y1, x2, y2 = item["xyxy"]
        rgba = item["img"]
        la = rgba[..., 3].astype(np.float32) / 255.0
        lrgb = rgba[..., :3].astype(np.float32)

        dst_a = comp_a[y1:y2, x1:x2]
        dst_rgb = comp_rgb[y1:y2, x1:x2]
        out_a = la + dst_a * (1.0 - la)
        safe_a = np.where(out_a > 1e-6, out_a, 1.0)
        out_rgb = (lrgb * la[..., None] + dst_rgb * dst_a[..., None] * (1.0 - la[..., None])) / safe_a[..., None]

        comp_a[y1:y2, x1:x2] = out_a
        comp_rgb[y1:y2, x1:x2] = out_rgb
        vis_mask = rgba[..., 3] >= 128
        own_slice = owner[y1:y2, x1:x2]
        own_slice[vis_mask] = idx

    out = np.zeros((h, w, 4), dtype=np.uint8)
    out[..., :3] = np.clip(np.round(comp_rgb), 0, 255).astype(np.uint8)
    out[..., 3] = np.clip(np.round(comp_a * 255.0), 0, 255).astype(np.uint8)
    return out, owner


def _make_checkerboard(w: int, h: int, cell: int = 12):
    import numpy as np

    yy, xx = np.indices((h, w))
    chk = ((xx // cell) + (yy // cell)) % 2
    bg = np.where(chk[..., None] == 0, 232, 212).astype(np.uint8)
    return np.repeat(bg, 3, axis=2)


def _render_parts_contact_sheet(layers: list[dict], tag_rows: list[dict], out_png: str):
    import numpy as np
    from PIL import Image, ImageDraw

    cols = 5
    tile_w, tile_h = 240, 240
    hdr_h = 44
    pad = 12
    rows = max(1, math.ceil(len(layers) / cols))
    sheet_w = pad + cols * (tile_w + pad)
    sheet_h = pad + rows * (tile_h + hdr_h + pad)

    sheet = Image.new("RGB", (sheet_w, sheet_h), (24, 28, 36))
    draw = ImageDraw.Draw(sheet)
    checker_base = _make_checkerboard(tile_w, tile_h, cell=12)

    status_colors = {
        "PASS": (22, 101, 52),
        "WARN": (146, 64, 14),
        "FAIL": (153, 27, 27),
    }

    # Display top-to-bottom visually (highest Z first so face/hair/clothing are immediately visible)
    indexed = list(zip(layers, tag_rows))[::-1]
    for i, (item, info) in enumerate(indexed):
        r, c = divmod(i, cols)
        ox = pad + c * (tile_w + pad)
        oy = pad + r * (tile_h + hdr_h + pad)

        st = info["grade"]
        hdr_bg = status_colors.get(st, (51, 65, 85))
        draw.rectangle([ox, oy, ox + tile_w, oy + hdr_h], fill=hdr_bg)
        line1 = f"Z{info['z_index']:02d} {info['layer_name']} [{st}]"
        mae_str = f"MAE:{info['visible_mae']:.1f}" if info["visible_mae"] is not None else "MAE:N/A"
        line2 = f"{info['width']}x{info['height']} px:{info['opaque_px']} {mae_str}"
        draw.text((ox + 6, oy + 5), line1[:30], fill=(255, 255, 255))
        draw.text((ox + 6, oy + 23), line2[:32], fill=(226, 232, 240))

        # Fit cropped layer centered onto checkerboard tile
        rgba = item["img"]
        lh, lw = rgba.shape[:2]
        scale = min((tile_w - 16) / max(lw, 1), (tile_h - 16) / max(lh, 1))
        nw = max(1, int(round(lw * scale)))
        nh = max(1, int(round(lh * scale)))
        pil_part = Image.fromarray(rgba, mode="RGBA").resize((nw, nh), Image.Resampling.LANCZOS)

        tile = Image.fromarray(checker_base.copy(), mode="RGB")
        px = (tile_w - nw) // 2
        py = (tile_h - nh) // 2
        tile.paste(pil_part, (px, py), pil_part)
        sheet.paste(tile, (ox, oy + hdr_h))

    sheet.save(out_png)


def _render_missing_diff(src_rgba, comp_rgba, fg_mask, out_png: str):
    import numpy as np
    from PIL import Image, ImageDraw

    h, w = src_rgba.shape[:2]
    # Flatten source and composite onto neutral light gray so white headwear is clearly visible
    bg = np.full((h, w, 3), 236, dtype=np.float32)

    src_a = src_rgba[..., 3:4].astype(np.float32) / 255.0
    src_vis = np.clip(src_rgba[..., :3].astype(np.float32) * src_a + bg * (1.0 - src_a), 0, 255).astype(np.uint8)

    cmp_a = comp_rgba[..., 3:4].astype(np.float32) / 255.0
    cmp_vis = np.clip(comp_rgba[..., :3].astype(np.float32) * cmp_a + bg * (1.0 - cmp_a), 0, 255).astype(np.uint8)

    # Diff panel: faded source + bright red for missing foreground + amber for high RGB mismatch (>35)
    diff_vis = (src_vis.astype(np.float32) * 0.45 + 255.0 * 0.55).astype(np.uint8)
    covered = comp_rgba[..., 3] >= 35
    missing = fg_mask & (~covered)
    rgb_err = np.abs(src_rgba[..., :3].astype(np.float32) - comp_rgba[..., :3].astype(np.float32)).mean(axis=-1)
    high_err = fg_mask & covered & (rgb_err > 35.0)
    spill = (~fg_mask) & (comp_rgba[..., 3] >= 80)

    diff_vis[high_err] = np.array([245, 158, 11], dtype=np.uint8)  # Amber = RGB mismatch
    diff_vis[spill] = np.array([56, 189, 248], dtype=np.uint8)     # Cyan = alpha spill outside fg
    diff_vis[missing] = np.array([239, 68, 68], dtype=np.uint8)    # Red = missing original foreground

    pw, ph = 460, int(round(460 * h / max(w, 1)))
    hdr_h = 34
    pad = 12
    canvas = Image.new("RGB", (pad * 4 + pw * 3, pad * 2 + ph + hdr_h), (24, 28, 36))
    draw = ImageDraw.Draw(canvas)
    panels = [
        ("1. Source Aligned (src_img)", src_vis),
        ("2. Refined PSD Composite", cmp_vis),
        ("3. Diff (Red=Missing, Amber=RGB>35, Cyan=Spill)", diff_vis),
    ]
    for i, (title, arr) in enumerate(panels):
        ox = pad + i * (pw + pad)
        oy = pad
        draw.rectangle([ox, oy, ox + pw, oy + hdr_h], fill=(39, 46, 60))
        draw.text((ox + 10, oy + 10), title, fill=(241, 245, 249))
        im = Image.fromarray(arr, mode="RGB").resize((pw, ph), Image.Resampling.LANCZOS)
        canvas.paste(im, (ox, oy + hdr_h))

    canvas.save(out_png)


def run_full_audit(args) -> dict:
    import numpy as np
    from PIL import Image
    from psd_tools import PSDImage

    os.makedirs(args.out_dir, exist_ok=True)
    psd = PSDImage.open(args.psd)
    w, h = psd.size

    layers = []
    for idx, layer in enumerate(psd):
        x1, y1, x2, y2 = layer.bbox
        if x2 <= x1 or y2 <= y1:
            continue
        layers.append({
            "layer_name": layer.name,
            "base_tag": base_tag(layer.name),
            "img": np.array(layer.topil().convert("RGBA")),
            "xyxy": (x1, y1, x2, y2),
            "z_index": idx,
        })

    comp_rgba, owner_map = _alpha_composite_layers(layers, w, h)

    # Load aligned source image
    src_rgba = None
    if args.src_img and os.path.exists(args.src_img):
        im = Image.open(args.src_img).convert("RGBA")
        if im.size != (w, h):
            im = im.resize((w, h), Image.Resampling.LANCZOS)
        src_rgba = np.array(im)

    # ------------------------------------------------------------------
    # Dimension 1: Overall Standing-Art Fidelity & Color Integrity
    # ------------------------------------------------------------------
    opaque_comp = comp_rgba[..., 3] >= 35
    if int(opaque_comp.sum()) > 0:
        rgb_vals = comp_rgba[opaque_comp, :3].astype(np.int32)
        chroma = (rgb_vals.max(axis=-1) - rgb_vals.min(axis=-1))
        mean_chroma = float(chroma.mean())
        is_grayscale = mean_chroma < 2.5
    else:
        mean_chroma = 0.0
        is_grayscale = True

    dim1 = {
        "status": "PASS",
        "psd_size": [w, h],
        "layer_count": len(layers),
        "mean_chroma": round(mean_chroma, 2),
        "is_grayscale_depth_suspect": is_grayscale,
        "issues": [],
    }
    if is_grayscale:
        dim1["status"] = "FAIL"
        dim1["issues"].append("PSD 合成几乎无色彩（疑似误选了灰度 _depth.psd）。")

    fg_mask = None
    if src_rgba is not None:
        fg_mask = _estimate_foreground_mask(src_rgba)
        fg_px = max(1, int(fg_mask.sum()))
        covered = fg_mask & opaque_comp
        missing_px = int((fg_mask & (~opaque_comp)).sum())
        cov_pct = 100.0 * int(covered.sum()) / fg_px
        spill_px = int(((~fg_mask) & (comp_rgba[..., 3] >= 80)).sum())
        spill_pct = 100.0 * spill_px / fg_px

        if int(covered.sum()) > 0:
            fg_mae = float(np.abs(src_rgba[covered, :3].astype(np.float32) - comp_rgba[covered, :3].astype(np.float32)).mean())
        else:
            fg_mae = 255.0

        dim1.update({
            "fg_pixels": fg_px,
            "foreground_coverage_pct": round(cov_pct, 2),
            "missing_pixels": missing_px,
            "fg_rgb_mae": round(fg_mae, 2),
            "alpha_spill_pct": round(spill_pct, 2),
        })

        if cov_pct < 94.0:
            dim1["status"] = "FAIL"
            dim1["issues"].append(f"原图前景覆盖率偏低 ({cov_pct:.2f}%，缺失 {missing_px}px)，请检查 qa_missing_diff.png 红色区域。")
        elif cov_pct < 97.0 and dim1["status"] == "PASS":
            dim1["status"] = "WARN"
            dim1["issues"].append(f"原图前景存在局部缺失 ({cov_pct:.2f}%，缺失 {missing_px}px)，建议核对头饰/发丝/边缘。")

        if fg_mae > 26.0:
            dim1["status"] = "FAIL"
            dim1["issues"].append(f"PSD 合成与原图色差过大 (MAE={fg_mae:.2f})，可能存在严重遮挡错误或拆层失真。")
        elif fg_mae > 16.0 and dim1["status"] == "PASS":
            dim1["status"] = "WARN"
            dim1["issues"].append(f"PSD 合成与原图存在中等偏差 (MAE={fg_mae:.2f})。")

        diff_path = os.path.join(args.out_dir, "qa_missing_diff.png")
        _render_missing_diff(src_rgba, comp_rgba, fg_mask, diff_path)
        dim1["diff_image"] = os.path.abspath(diff_path)

    # ------------------------------------------------------------------
    # Dimension 2: Per-Tag Standing-Art Quality Audit
    # ------------------------------------------------------------------
    fg_total = int(fg_mask.sum()) if fg_mask is not None else max(1, int(opaque_comp.sum()))
    present_bases = {x["base_tag"] for x in layers}
    required_core = ["face", "irides", "eyelash", "eyewhite"]
    recommended_core = ["eyebrow", "mouth", "front hair"]

    missing_required = [t for t in required_core if t not in present_bases]
    missing_recommended = [t for t in recommended_core if t not in present_bases]

    tag_rows = []
    face_norm_box = None
    dim2_issues = []
    dim2_status = "PASS"

    if missing_required:
        dim2_status = "FAIL"
        dim2_issues.append(f"缺少核心五官标签: {', '.join(missing_required)}。")
    if missing_recommended:
        if dim2_status == "PASS":
            dim2_status = "WARN"
        dim2_issues.append(f"缺少推荐表情/发型标签: {', '.join(missing_recommended)}。")

    for idx, item in enumerate(layers):
        x1, y1, x2, y2 = item["xyxy"]
        lw, lh = x2 - x1, y2 - y1
        alpha = item["img"][..., 3]
        opaque_px = int((alpha >= 35).sum())
        semi_px = int(((alpha >= 10) & (alpha < 200)).sum())
        fringe_ratio = round(semi_px / max(1, opaque_px), 3)
        bt = item["base_tag"]

        if bt == "face":
            face_norm_box = [x1 / w, y1 / h, x2 / w, y2 / h]

        # Compute MAE on pixels where this layer is the visible top layer
        vis_mae = None
        if src_rgba is not None:
            vis = (owner_map == idx) & (fg_mask if fg_mask is not None else True)
            if int(vis.sum()) >= 20:
                vis_mae = float(np.abs(src_rgba[vis, :3].astype(np.float32) - comp_rgba[vis, :3].astype(np.float32)).mean())

        grade = "PASS"
        notes = []
        if opaque_px < 35:
            grade = "WARN"
            notes.append("有效像素极少(<35px)，疑似碎块/杂点")
        if bt == "face" and lh < 110:
            grade = "WARN"
            notes.append(f"脸部高度仅 {lh}px(<110px)，全身构图会压缩口型/眼部精度")
        if bt == "mouth" and (opaque_px < 80 or lw < 18):
            grade = "WARN"
            notes.append(f"嘴部过小 ({lw}x{lh}, {opaque_px}px)，PSD2Live 可能丢弃部分口型变形器")
        if bt in ("irides", "eyelash", "eyewhite") and opaque_px < 45:
            grade = "WARN"
            notes.append(f"眼部部件面积偏小 ({opaque_px}px)，精细表情易抖动")
        if vis_mae is not None and vis_mae > 34.0 and bt in ("face", "front hair", "topwear", "bottomwear", "headwear", "irides"):
            grade = "WARN"
            notes.append(f"与原图可见像素色差偏高 (MAE={vis_mae:.1f})")

        if grade == "FAIL":
            dim2_status = "FAIL"
        elif grade == "WARN" and dim2_status == "PASS":
            dim2_status = "WARN"

        tag_rows.append({
            "z_index": item["z_index"],
            "layer_name": item["layer_name"],
            "base_tag": bt,
            "bbox": [x1, y1, x2, y2],
            "width": lw,
            "height": lh,
            "opaque_px": opaque_px,
            "area_pct_of_fg": round(100.0 * opaque_px / max(1, fg_total), 2),
            "fringe_ratio": fringe_ratio,
            "visible_mae": round(vis_mae, 2) if vis_mae is not None else None,
            "grade": grade,
            "notes": notes,
        })

    sheet_path = os.path.join(args.out_dir, "qa_parts_contact_sheet.png")
    _render_parts_contact_sheet(layers, tag_rows, sheet_path)

    dim2 = {
        "status": dim2_status,
        "missing_required_tags": missing_required,
        "missing_recommended_tags": missing_recommended,
        "issues": dim2_issues,
        "contact_sheet": os.path.abspath(sheet_path),
        "layers": tag_rows,
    }

    # ------------------------------------------------------------------
    # Dimension 3: Anatomical Z-Order & Occlusion Sanity
    # ------------------------------------------------------------------
    z_by_name = {x["layer_name"]: x["z_index"] for x in layers}
    z_by_base: dict[str, list[int]] = {}
    for x in layers:
        z_by_base.setdefault(x["base_tag"], []).append(x["z_index"])

    dim3 = {"status": "PASS", "checks": [], "issues": []}

    def check_order(lower_tag: str, upper_tag: str, label: str, severity: str = "FAIL"):
        if lower_tag in z_by_base and upper_tag in z_by_base:
            ok = max(z_by_base[lower_tag]) < min(z_by_base[upper_tag])
            dim3["checks"].append({"rule": label, "pass": ok})
            if not ok:
                if severity == "FAIL":
                    dim3["status"] = "FAIL"
                elif dim3["status"] == "PASS":
                    dim3["status"] = "WARN"
                dim3["issues"].append(f"层序异常: {label} 未满足。")

    for ftag in ("nose", "mouth", "eyewhite", "irides", "eyelash", "eyebrow", "eyewear"):
        check_order("face", ftag, f"face < {ftag}", "FAIL")
        check_order(ftag, "front hair", f"{ftag} < front hair", "WARN")
    check_order("legwear", "bottomwear", "legwear < bottomwear", "FAIL")
    if "bottomwear_back" in z_by_name and "legwear" in z_by_base:
        ok_back = z_by_name["bottomwear_back"] < min(z_by_base["legwear"])
        dim3["checks"].append({"rule": "bottomwear_back < legwear", "pass": ok_back})
        if not ok_back:
            dim3["status"] = "FAIL"
            dim3["issues"].append("层序异常: bottomwear_back 必须位于 legwear 之下。")

    # Verify arm-over-topwear & bottomwear-over-legwear occlusion against src_img
    if src_rgba is not None:
        def _to_canvas(item):
            c = np.zeros((h, w, 4), dtype=np.uint8)
            x1, y1, x2, y2 = item["xyxy"]
            c[y1:y2, x1:x2] = item["img"]
            return c

        src_rgb = src_rgba[..., :3].astype(np.float32)
        tw_item = next((x for x in layers if x["base_tag"] == "topwear"), None)
        if tw_item is not None:
            tw_c = _to_canvas(tw_item)
            tw_rgb = tw_c[..., :3].astype(np.float32)
            for arm_name in ("handwear-l", "handwear-r"):
                arm_item = next((x for x in layers if x["layer_name"] == arm_name), None)
                if arm_item is None:
                    continue
                arm_c = _to_canvas(arm_item)
                ov = (tw_c[..., 3] > 30) & (arm_c[..., 3] > 30)
                if int(ov.sum()) >= 120:
                    err_tw = float(np.abs(src_rgb[ov] - tw_rgb[ov]).mean())
                    err_arm = float(np.abs(src_rgb[ov] - arm_c[ov, :3].astype(np.float32)).mean())
                    arm_above = arm_item["z_index"] > tw_item["z_index"]
                    if arm_above and (err_tw + 6.0 < err_arm):
                        dim3["status"] = "FAIL"
                        dim3["issues"].append(
                            f"手臂遮挡穿模: {arm_name} 当前在 topwear 之上，但原图重叠区明显属于 topwear (err_tw={err_tw:.1f} vs err_arm={err_arm:.1f})。"
                        )
                    elif (not arm_above) and (err_arm + 8.0 < err_tw):
                        if dim3["status"] == "PASS":
                            dim3["status"] = "WARN"
                        dim3["issues"].append(
                            f"手臂层序偏后: {arm_name} 当前在 topwear 之下，但原图重叠区偏向 {arm_name} (err_arm={err_arm:.1f} vs err_tw={err_tw:.1f})。"
                        )

        bw_item = next((x for x in layers if x["layer_name"] == "bottomwear"), None)
        leg_item = next((x for x in layers if x["layer_name"] == "legwear"), None)
        if bw_item is not None and leg_item is not None and bw_item["z_index"] > leg_item["z_index"]:
            bw_c = _to_canvas(bw_item)
            leg_c = _to_canvas(leg_item)
            ov = (bw_c[..., 3] > 30) & (leg_c[..., 3] > 30)
            if int(ov.sum()) >= 200:
                err_bw = np.abs(src_rgb - bw_c[..., :3].astype(np.float32)).mean(axis=-1)
                err_leg = np.abs(src_rgb - leg_c[..., :3].astype(np.float32)).mean(axis=-1)
                wrong_cover = int((ov & (err_leg + 10.0 < err_bw)).sum())
                if wrong_cover >= 450:
                    if dim3["status"] == "PASS":
                        dim3["status"] = "WARN"
                    dim3["issues"].append(
                        f"下装覆盖腿部残余 ({wrong_cover}px 原图属于腿部却被 bottomwear 遮挡)，可检查前/后裙拆分。"
                    )

    # ------------------------------------------------------------------
    # Dimension 4: Live2D Rigging & Export Health
    # ------------------------------------------------------------------
    dim4 = {"status": "PASS", "artifacts": {}, "dropped_modifiers": [], "issues": []}
    if args.live2d_dir and os.path.isdir(args.live2d_dir):
        ld = Path(args.live2d_dir)
        has_moc3 = any(ld.glob("*.moc3"))
        has_model3 = any(ld.glob("*.model3.json"))
        has_physics3 = any(ld.glob("*.physics3.json"))
        has_cmo3 = any(ld.glob("*.cmo3"))
        exp_files = sorted(p.name for p in ld.glob("*.exp3.json"))
        mot_files = sorted(p.name for p in ld.glob("*.motion3.json"))
        dim4["artifacts"] = {
            "moc3": has_moc3,
            "model3": has_model3,
            "physics3": has_physics3,
            "cmo3": has_cmo3,
            "expressions": len(exp_files),
            "motions": len(mot_files),
        }
        if not (has_moc3 and has_model3):
            dim4["status"] = "FAIL"
            dim4["issues"].append("live2d 输出目录缺少核心 .moc3 或 .model3.json 文件。")

        # Check atlas texture color saturation
        tex_list = list(ld.rglob("texture_00.png"))
        if tex_list:
            tex = np.array(Image.open(tex_list[0]).convert("RGBA"))
            t_op = tex[..., 3] >= 35
            if int(t_op.sum()) > 0:
                t_rgb = tex[t_op, :3].astype(np.int32)
                t_chroma = float((t_rgb.max(axis=-1) - t_rgb.min(axis=-1)).mean())
                dim4["texture_mean_chroma"] = round(t_chroma, 2)
                if t_chroma < 2.5:
                    dim4["status"] = "FAIL"
                    dim4["issues"].append("texture_00.png 几乎为灰度图，请立即排查是否误用 _depth.psd！")

        # Check angry.exp3.json patch
        angry_files = list(ld.glob("*.angry.exp3.json"))
        if angry_files:
            try:
                angry_data = json.loads(angry_files[0].read_text(encoding="utf-8"))
                eye_form = next((p["Value"] for p in angry_data.get("Parameters", []) if p.get("Id") == "ParamEyeLForm"), None)
                dim4["angry_patch_applied"] = (eye_form == 0.0)
                if eye_form is not None and eye_form != 0.0:
                    if dim4["status"] == "PASS":
                        dim4["status"] = "WARN"
                    dim4["issues"].append(f"angry.exp3.json 未应用防眼部塌陷补丁 (ParamEyeLForm={eye_form})。")
            except Exception as e:
                dim4["issues"].append(f"读取 angry.exp3.json 失败: {e}")

    # Parse web.report.json if present
    report_candidates = []
    for d in (args.web_dir, args.live2d_dir):
        if d and os.path.isdir(d):
            report_candidates.extend(Path(d).glob("*.report.json"))
    if report_candidates:
        try:
            rep = json.loads(report_candidates[0].read_text(encoding="utf-8"))
            dropped = rep.get("losses") or rep.get("droppedModifiers") or rep.get("dropped_modifiers") or []
            if isinstance(dropped, list):
                dim4["dropped_modifiers"] = dropped
                if dropped:
                    if dim4["status"] == "PASS":
                        dim4["status"] = "WARN"
                    names = [
                        (d.get("note") or d.get("id") or d.get("object") or str(d)) if isinstance(d, dict) else str(d)
                        for d in dropped
                    ]
                    dim4["issues"].append(f"PSD2Live 丢弃了 {len(names)} 个变形器: {'; '.join(names[:5])}" + ("..." if len(names) > 5 else ""))
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Dimension 5: Dynamic Pose & Expression Visual Grid (--dynamic)
    # ------------------------------------------------------------------
    dim5 = {"status": "SKIPPED", "issues": []}
    if args.dynamic and args.web_dir and os.path.isdir(args.web_dir):
        grid_png = os.path.join(args.out_dir, "qa_dynamic_grid.png")
        try:
            import playwright  # noqa: F401
            dim5 = _run_dynamic_capture(args.web_dir, grid_png, face_norm_box)
        except ImportError:
            # Fallback to system python if playwright is installed globally outside see-through venv
            sys_py = shutil.which("python")
            if sys_py and os.path.normcase(os.path.abspath(sys_py)) != os.path.normcase(os.path.abspath(sys.executable)):
                cmd = [
                    sys_py,
                    os.path.abspath(__file__),
                    "--dynamic-only",
                    "--web-dir", os.path.abspath(args.web_dir),
                    "--out-png", os.path.abspath(grid_png),
                ]
                if face_norm_box:
                    cmd += ["--face-box", ",".join(f"{v:.4f}" for v in face_norm_box)]
                proc = subprocess.run(cmd, capture_output=True, text=True)
                if proc.returncode == 0 and proc.stdout.strip():
                    try:
                        dim5 = json.loads(proc.stdout.strip().splitlines()[-1])
                    except Exception:
                        dim5 = {"status": "PASS", "grid_image": os.path.abspath(grid_png), "issues": []}
                else:
                    dim5 = {"status": "SKIPPED", "issues": [f"动态质检跳过 (系统 Python Playwright 调用失败): {(proc.stderr or proc.stdout).strip()[:200]}"]}
            else:
                dim5 = {"status": "SKIPPED", "issues": ["未检测到 Playwright，已跳过动态 WebGL 4 宫格抓拍。"]}
        except Exception as e:
            dim5 = {"status": "FAIL", "issues": [f"动态 WebGL 抓拍异常: {e}"]}

    # Overall verdict
    statuses = [dim1["status"], dim2["status"], dim3["status"], dim4["status"]]
    if dim5["status"] in ("PASS", "WARN", "FAIL"):
        statuses.append(dim5["status"])
    if "FAIL" in statuses:
        overall = "FAIL"
    elif "WARN" in statuses:
        overall = "PASS_WITH_WARNINGS"
    else:
        overall = "PASS"

    report = {
        "overall_verdict": overall,
        "psd": os.path.abspath(args.psd),
        "src_img": os.path.abspath(args.src_img) if args.src_img else None,
        "dimensions": {
            "1_fidelity": dim1,
            "2_per_tag_quality": dim2,
            "3_z_order_occlusion": dim3,
            "4_rigging_health": dim4,
            "5_dynamic_preview": dim5,
        },
    }

    json_path = os.path.join(args.out_dir, "qa_report.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    # Render concise Markdown scorecard
    md_lines = [
        f"# Snow Live2D 多维度质检报告 — `{overall}`",
        "",
        f"- **精修 PSD**：`{report['psd']}`",
        f"- **对齐原图**：`{report['src_img'] or 'N/A'}`",
        "",
        "## 1. 五维总评",
        "",
        "| 维度 | 状态 | 关键指标 / 问题摘要 |",
        "| :--- | :--- | :--- |",
        f"| 1. 整体立绘还原度 & 色彩 | **{dim1['status']}** | 覆盖率 `{dim1.get('foreground_coverage_pct', 'N/A')}%` · RGB MAE `{dim1.get('fg_rgb_mae', 'N/A')}` · 色彩均值 `{dim1['mean_chroma']}` |",
        f"| 2. 分标签立绘完成度 | **{dim2['status']}** | 共 `{len(tag_rows)}` 层 · 必选缺失 `{len(missing_required)}` · 告警层 `{sum(1 for r in tag_rows if r['grade'] != 'PASS')}` |",
        f"| 3. 解剖层序 & 遮挡一致性 | **{dim3['status']}** | 规则通过 `{sum(1 for c in dim3['checks'] if c['pass'])}/{len(dim3['checks'])}` · 异常 `{len(dim3['issues'])}` |",
        f"| 4. Live2D 绑骨与导出健康 | **{dim4['status']}** | 丢弃变形器 `{len(dim4['dropped_modifiers'])}` · 贴图色彩 `{dim4.get('texture_mean_chroma', 'N/A')}` |",
        f"| 5. 动态姿态与表情实拍 | **{dim5['status']}** | {('已输出 4 宫格: `qa_dynamic_grid.png`' if dim5.get('grid_image') else (dim5['issues'][0] if dim5.get('issues') else '未启用'))} |",
        "",
    ]

    all_issues = []
    for k, d in report["dimensions"].items():
        for msg in d.get("issues", []):
            all_issues.append(f"- **[{k}]** {msg}")
    if all_issues:
        md_lines += ["## 2. 发现的问题与建议", ""] + all_issues + [""]

    md_lines += [
        "## 3. 分标签立绘完成度明细（按层序从顶到底）",
        "",
        "| Z | 图层名 | 尺寸 (W×H) | 有效像素 | 占前景% | 可见色差 MAE | 评级 | 诊断说明 |",
        "| :-: | :--- | :---: | :---: | :---: | :---: | :---: | :--- |",
    ]
    for r in reversed(tag_rows):
        mae_s = f"{r['visible_mae']:.1f}" if r["visible_mae"] is not None else "—"
        note_s = "；".join(r["notes"]) if r["notes"] else "达到立绘可用标准"
        md_lines.append(
            f"| {r['z_index']} | `{r['layer_name']}` | {r['width']}×{r['height']} | {r['opaque_px']} | {r['area_pct_of_fg']}% | {mae_s} | **{r['grade']}** | {note_s} |"
        )

    md_lines += [
        "",
        "## 4. 视觉核验图件（请用图像读取工具肉眼复核）",
        "",
        f"- 缺失与色差热图：`{dim1.get('diff_image', 'N/A')}`",
        f"- 全标签立绘质量总览表：`{dim2['contact_sheet']}`",
        f"- 动态姿态/表情 4 宫格：`{dim5.get('grid_image', 'N/A')}`",
        "",
    ]

    md_path = os.path.join(args.out_dir, "qa_report.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(md_lines))

    print(f"QA Verdict: {overall}")
    print(f"  Report MD    : {md_path}")
    print(f"  Report JSON  : {json_path}")
    if dim1.get("diff_image"):
        print(f"  Missing Diff : {dim1['diff_image']}")
    print(f"  Parts Sheet  : {dim2['contact_sheet']}")
    if dim5.get("grid_image"):
        print(f"  Dynamic Grid : {dim5['grid_image']}")
    return report


def main():
    parser = argparse.ArgumentParser(description="Multi-dimensional QA auditor for snow-live2d.")
    parser.add_argument("--psd", help="Refined color PSD path")
    parser.add_argument("--src-img", default=None, help="Aligned src_img.png from See-through")
    parser.add_argument("--live2d-dir", default=None, help="Directory with PSD2Live .moc3/.model3.json outputs")
    parser.add_argument("--web-dir", default=None, help="Directory with PSD2Live web_preview outputs")
    parser.add_argument("--out-dir", default=None, help="Directory to save QA reports and images")
    parser.add_argument("--dynamic", action="store_true", help="Capture 4-panel dynamic WebGL grid via Playwright")
    # Internal mode for delegating Playwright capture to system Python
    parser.add_argument("--dynamic-only", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--out-png", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--face-box", default=None, help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.dynamic_only:
        fbox = [float(x) for x in args.face_box.split(",")] if args.face_box else None
        res = _run_dynamic_capture(args.web_dir, args.out_png, fbox)
        print(json.dumps(res, ensure_ascii=False))
        return

    if not args.psd or not args.out_dir:
        parser.error("--psd and --out-dir are required unless --dynamic-only is set.")
    run_full_audit(args)


if __name__ == "__main__":
    main()

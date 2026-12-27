"""Universal post-processor for See-through PSD outputs (works across all anime characters).

Adaptive, zero-hardcoding refinements:
1. Enforces anatomically valid facial & body Z-order:
   - Facial stack (`nose`, `mouth`, `eyewhite`, `irides`, `eyelash`, `eyebrow`, `eyewear`) strictly above `face` and below `front hair`.
   - `bottomwear` above `legwear` / `footwear`.
2. Auto near/far arm detection (`--near-arm auto`):
   - Compares each arm (`handwear-l` / `handwear-r`) against `topwear` in their overlap region using `src_img.png` ground truth.
   - Automatically tucks far-side arms behind `topwear` and places near-side arms in front (works for left 3/4, right 3/4, front, or arms-behind-back poses).
3. Auto front/back skirt separation (`--split-skirt auto`):
   - Triggers only when `bottomwear` and `legwear` overlap with BOTH front-of-leg and behind-leg occlusion zones in `src_img.png`.
   - Separates front skirt (`bottomwear`, above legs) from back skirt train (`bottomwear_back`, behind legs); leaves pants/shorts untouched.
4. Auto dropped-headwear recovery (`--recover-headwear auto`):
   - Samples actual background color from the 4 corners (supports white, gray, green, or transparent backgrounds).
   - Recovers missing foreground headwear pixels strictly above the chin/neck ROI only when noticeable top-head foreground is missing.
"""

import argparse
import os
import sys
import cv2
import numpy as np
from PIL import Image
from psd_tools import PSDImage


def _load_save_psd(runtime_root: str):
    common_dir = os.path.join(runtime_root, "see-through", "common")
    if common_dir not in sys.path:
        sys.path.insert(0, common_dir)
    from utils.io_utils import save_psd
    return save_psd


BASE_PRIORITY = {
    "back hair": 10,
    "tail": 14,
    "wings": 16,
    "topwear_back": 17,
    "bottomwear_back": 18,
    "objects": 25,
    "legwear": 35,
    "footwear": 38,
    "bottomwear": 45,
    "handwear": 48,
    "neck": 50,
    "neckwear": 55,
    "topwear": 60,
    "ears": 70,
    "earwear": 72,
    "face": 80,
    "nose": 85,
    "mouth": 90,
    "eyewhite": 95,
    "irides": 100,
    "eyelash": 105,
    "eyebrow": 110,
    "eyewear": 115,
    "front hair": 120,
    "headwear": 130,
}


def base_tag(name: str) -> str:
    for suf in ("-l", "-r"):
        if name.endswith(suf):
            return name[:-2]
    return name


def crop_rgba(canvas: np.ndarray):
    ys, xs = np.where(canvas[..., 3] > 0)
    if len(ys) == 0:
        return None
    x1, y1, x2, y2 = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
    return canvas[y1:y2, x1:x2], (x1, y1, x2, y2)


def to_canvas(item: dict, w: int, h: int) -> np.ndarray:
    c = np.zeros((h, w, 4), dtype=np.uint8)
    x1, y1, x2, y2 = item["xyxy"]
    c[y1:y2, x1:x2] = item["img"]
    return c


def estimate_foreground_mask(src_rgba: np.ndarray) -> np.ndarray:
    """Universal foreground mask handling transparent cutouts, full solid backgrounds, AND letterboxed solid backgrounds."""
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
        # True transparent PNG cutout (corners of tight opaque bbox are transparent)
        return opaque

    corner_pixels = np.concatenate(opaque_corners, axis=0)
    bg_color = np.median(corner_pixels, axis=0)
    if (np.abs(corner_pixels - bg_color).max(axis=-1) <= 18).mean() < 0.70:
        # Multi-colored corners -> not a uniform solid backdrop
        return opaque

    rgb = src_rgba[..., :3].astype(np.int32)
    dist = np.abs(rgb - bg_color).max(axis=-1)
    # Treat both transparent letterbox margins and pixels matching solid bg color as flood-fillable background
    is_bg = ((~opaque) | (dist <= 14)).astype(np.uint8)
    _, labels = cv2.connectedComponents(is_bg, connectivity=4)
    border_labels = set(np.unique(np.concatenate([labels[0, :], labels[-1, :], labels[:, 0], labels[:, -1]])))
    border_labels.discard(0)
    return opaque & (~np.isin(labels, list(border_labels)))


def detect_arm_priorities(layers: list, src_rgba: np.ndarray, w: int, h: int) -> dict:
    """Auto-determine whether each arm (`handwear-l` / `handwear-r`) sits in front of or behind `topwear`."""
    tw_item = next((x for x in layers if base_tag(x["layer_name"]) == "topwear"), None)
    if tw_item is None:
        return {}

    tw_c = to_canvas(tw_item, w, h)
    src_rgb = src_rgba[..., :3].astype(np.float32)
    tw_rgb = tw_c[..., :3].astype(np.float32)
    result = {}

    for arm_name in ("handwear-l", "handwear-r"):
        arm_item = next((x for x in layers if x["layer_name"] == arm_name), None)
        if arm_item is None:
            continue
        arm_c = to_canvas(arm_item, w, h)
        ov = (tw_c[..., 3] > 30) & (arm_c[..., 3] > 30)
        if int(ov.sum()) < 80:
            # Little/no torso overlap -> safe behind topwear
            result[arm_name] = 48
            continue
        arm_rgb = arm_c[..., :3].astype(np.float32)
        err_tw = float(np.abs(src_rgb[ov] - tw_rgb[ov]).mean())
        err_arm = float(np.abs(src_rgb[ov] - arm_rgb[ov]).mean())
        if err_arm + 3.0 < err_tw:
            result[arm_name] = 65  # near-side arm visibly in front of torso
            print(f"Auto arm order: {arm_name} ABOVE topwear (overlap={int(ov.sum())}px, err_arm={err_arm:.1f} < err_tw={err_tw:.1f})")
        else:
            result[arm_name] = 48  # far-side arm visibly behind torso
            print(f"Auto arm order: {arm_name} BELOW topwear (overlap={int(ov.sum())}px, err_tw={err_tw:.1f} <= err_arm={err_arm:.1f})")
    return result


def split_front_back_skirt(layers: list, src_rgba: np.ndarray, w: int, h: int) -> list:
    """Universal front/back dress, skirt & high-slit coat splitter against legwear.
    Handles BOTH two-piece skirts (`bottomwear` vs `legwear`) AND one-piece long dresses / high-slit qipaos /
    long coats (`topwear` vs `legwear`) where the back lining or tail sits behind the legs while the front
    panel sits in front of the legs.
    """
    leg_idx = next((i for i, x in enumerate(layers) if x["layer_name"] == "legwear"), None)
    if leg_idx is None:
        return layers

    leg_canvas = to_canvas(layers[leg_idx], w, h)
    src_rgb = src_rgba[..., :3].astype(np.float32)
    leg_rgb = leg_canvas[..., :3].astype(np.float32)
    err_leg = np.abs(src_rgb - leg_rgb).mean(axis=-1)

    for target_name, back_name in (("bottomwear", "bottomwear_back"), ("topwear", "topwear_back")):
        t_idx = next((i for i, x in enumerate(layers) if x["layer_name"] == target_name), None)
        if t_idx is None:
            continue
        t_canvas = to_canvas(layers[t_idx], w, h)
        overlap = (t_canvas[..., 3] > 20) & (leg_canvas[..., 3] > 20)
        if int(overlap.sum()) < 250:
            continue

        t_rgb = t_canvas[..., :3].astype(np.float32)
        err_t = np.abs(src_rgb - t_rgb).mean(axis=-1)

        front_ov = overlap & (err_t + 4.0 < err_leg)
        behind_ov = overlap & (err_leg + 4.0 < err_t)

        # For bottomwear require both front & behind zones; for one-piece topwear allow even large pure behind-leg lining
        min_front = 150 if target_name == "bottomwear" else 80
        min_behind = 200 if target_name == "bottomwear" else 400
        if int(behind_ov.sum()) < min_behind or int(front_ov.sum()) < min_front:
            continue

        k_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
        k_open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        behind_u8 = cv2.morphologyEx(behind_ov.astype(np.uint8), cv2.MORPH_CLOSE, k_close)
        behind_u8 = cv2.morphologyEx(behind_u8, cv2.MORPH_OPEN, k_open)

        if target_name == "bottomwear":
            ov_ys = np.where(behind_ov)[0]
            hem_y = int(np.percentile(ov_ys, 15))
            # Apply hem cutoff AFTER morphological open so thin hanging ribbons below hem stay in back train
            behind_mask = (behind_u8 > 0) | ((t_canvas[..., 3] > 0) & (np.arange(h)[:, None] >= hem_y + 18))
        else:
            # For one-piece high-slit dresses in `topwear`, keep side/front panels intact and only push
            # behind-leg pixels (+ smooth dilated margin strictly overlapping legs/inner lining) to `topwear_back`!
            behind_dil = cv2.dilate(behind_u8, np.ones((7, 7), np.uint8), iterations=1) > 0
            behind_mask = (behind_u8 > 0) | (behind_dil & overlap & (err_leg <= err_t + 4.0))

        front_alpha = t_canvas[..., 3].copy()
        back_alpha = t_canvas[..., 3].copy()
        front_alpha[behind_mask] = 0
        back_keep = cv2.dilate(behind_mask.astype(np.uint8), np.ones((15, 15), np.uint8), iterations=1) > 0
        back_alpha[~back_keep] = 0

        t_front = t_canvas.copy()
        t_front[..., 3] = front_alpha
        t_back = t_canvas.copy()
        t_back[..., 3] = back_alpha

        f_res = crop_rgba(t_front)
        b_res = crop_rgba(t_back)
        if f_res and b_res:
            layers[t_idx]["img"], layers[t_idx]["xyxy"] = f_res
            layers.append({
                "layer_name": back_name,
                "img": b_res[0],
                "xyxy": b_res[1],
                "orig_idx": 1,
            })
            print(f"Auto split {target_name} -> front={f_res[1]}, {back_name}={b_res[1]}")
    return layers


def _composite_rgb_and_alpha(layers: list, w: int, h: int):
    comp_rgb = np.zeros((h, w, 3), dtype=np.float32)
    comp_a = np.zeros((h, w), dtype=np.float32)
    for item in layers:
        x1, y1, x2, y2 = item["xyxy"]
        rgba = item["img"]
        la = rgba[..., 3].astype(np.float32) / 255.0
        lrgb = rgba[..., :3].astype(np.float32)
        dst_a = comp_a[y1:y2, x1:x2]
        dst_rgb = comp_rgb[y1:y2, x1:x2]
        out_a = la + dst_a * (1.0 - la)
        safe_a = np.where(out_a > 1e-6, out_a, 1.0)
        comp_rgb[y1:y2, x1:x2] = (lrgb * la[..., None] + dst_rgb * dst_a[..., None] * (1.0 - la[..., None])) / safe_a[..., None]
        comp_a[y1:y2, x1:x2] = out_a
    return comp_rgb, np.clip(np.round(comp_a * 255.0), 0, 255).astype(np.uint8)


def recover_dropped_headwear(layers: list, src_rgba: np.ndarray, w: int, h: int) -> list:
    face_idx = next((i for i, x in enumerate(layers) if base_tag(x["layer_name"]) == "face"), None)
    if face_idx is None:
        return layers
    fx1, fy1, fx2, fy2 = layers[face_idx]["xyxy"]
    fw, fh = fx2 - fx1, fy2 - fy1

    foreground = estimate_foreground_mask(src_rgba)

    # Strictly above chin/neck so collar/chest never bleeds into headwear
    ry1 = max(0, fy1 - int(fh * 0.95))
    ry2 = max(0, fy1 + int(fh * 0.50))
    rx1 = max(0, fx1 - int(fw * 0.95))
    rx2 = min(w, fx2 + int(fw * 1.15))
    roi = np.zeros((h, w), dtype=bool)
    roi[ry1:ry2, rx1:rx2] = True

    comp_rgb, union_alpha = _composite_rgb_and_alpha(layers, w, h)
    missing_above = foreground & roi & (union_alpha < 35)
    if int(missing_above.sum()) < 250:
        return layers

    rgb = src_rgba[..., :3]
    rgb_err = np.abs(rgb.astype(np.float32) - comp_rgb).mean(axis=-1)
    in_face = np.zeros((h, w), dtype=bool)
    in_face[fy1 + int(fh * 0.15):fy2, fx1:fx2] = True

    # Recover ONLY truly missing headwear pixels + connected overlapping roots where src_img
    # genuinely differs from the current PSD composite (rgb_err > 22), never stealing accurate pastel hair
    hw_cand = missing_above | (foreground & roi & (~in_face) & (rgb_err > 22.0))
    hw_u8 = cv2.morphologyEx(hw_cand.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    n_cc, cc_labels, stats, _ = cv2.connectedComponentsWithStats(hw_u8, connectivity=8)
    hw_clean = np.zeros((h, w), dtype=bool)
    for cid in range(1, n_cc):
        comp = (cc_labels == cid)
        # Keep only components anchored to missing_above with meaningful missing contribution
        if stats[cid, cv2.CC_STAT_AREA] >= 40 and int((comp & missing_above).sum()) >= 30:
            hw_clean |= comp

    if int(hw_clean.sum()) < 150:
        return layers

    # Soft 1px feather on boundary for clean compositing
    hw_canvas = np.zeros((h, w, 4), dtype=np.uint8)
    hw_idx = next((i for i, x in enumerate(layers) if base_tag(x["layer_name"]) == "headwear"), None)
    if hw_idx is not None:
        hx1, hy1, hx2, hy2 = layers[hw_idx]["xyxy"]
        hw_canvas[hy1:hy2, hx1:hx2] = layers[hw_idx]["img"]
    hw_canvas[hw_clean, :3] = rgb[hw_clean]
    hw_canvas[hw_clean, 3] = 255

    hw_res = crop_rgba(hw_canvas)
    if hw_res:
        new_hw = {"layer_name": "headwear", "img": hw_res[0], "xyxy": hw_res[1], "orig_idx": 999}
        if hw_idx is not None:
            layers[hw_idx] = new_hw
        else:
            layers.append(new_hw)
        print(f"Auto recovered headwear: +{int(hw_clean.sum())}px, bbox={hw_res[1]}")
    return layers


def recover_dropped_footwear(layers: list, src_rgba: np.ndarray, w: int, h: int) -> list:
    """Auto-recover dropped shoes/footwear at the bottom of legwear when See-through omits footwear."""
    leg_idx = next((i for i, x in enumerate(layers) if base_tag(x["layer_name"]) == "legwear"), None)
    if leg_idx is None:
        return layers
    lx1, ly1, lx2, ly2 = layers[leg_idx]["xyxy"]
    lw, lh = lx2 - lx1, ly2 - ly1

    foreground = estimate_foreground_mask(src_rgba)
    # Foot ROI around the lower 28% of legwear extending down to canvas bottom
    ry1 = max(0, ly2 - int(lh * 0.28))
    ry2 = min(h, ly2 + max(40, int(lh * 0.15)))
    rx1 = max(0, lx1 - int(lw * 0.25))
    rx2 = min(w, lx2 + int(lw * 0.25))
    roi = np.zeros((h, w), dtype=bool)
    roi[ry1:ry2, rx1:rx2] = True

    comp_rgb, union_alpha = _composite_rgb_and_alpha(layers, w, h)
    rgb = src_rgba[..., :3]
    rgb_err = np.abs(rgb.astype(np.float32) - comp_rgb).mean(axis=-1)

    missing_feet = foreground & roi & (union_alpha < 35)
    mismatch_feet = foreground & roi & (rgb_err > 24.0)
    # Trigger if footwear is missing or substantial foot pixels are dropped/wrongly replaced by bare socks
    has_footwear = any(base_tag(x["layer_name"]) == "footwear" for x in layers)
    if int(missing_feet.sum()) < 220 and (has_footwear or int(mismatch_feet.sum()) < 600):
        return layers

    foot_cand = missing_feet | mismatch_feet
    foot_u8 = cv2.morphologyEx(foot_cand.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    foot_u8 = cv2.morphologyEx(foot_u8, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n_cc, cc_labels, stats, _ = cv2.connectedComponentsWithStats(foot_u8, connectivity=8)
    foot_clean = np.zeros((h, w), dtype=bool)
    for cid in range(1, n_cc):
        comp = (cc_labels == cid)
        if stats[cid, cv2.CC_STAT_AREA] >= 120:
            foot_clean |= comp

    if int(foot_clean.sum()) < 250:
        return layers

    fw_canvas = np.zeros((h, w, 4), dtype=np.uint8)
    fw_idx = next((i for i, x in enumerate(layers) if base_tag(x["layer_name"]) == "footwear"), None)
    if fw_idx is not None:
        fx1, fy1, fx2, fy2 = layers[fw_idx]["xyxy"]
        fw_canvas[fy1:fy2, fx1:fx2] = layers[fw_idx]["img"]
    fw_canvas[foot_clean, :3] = rgb[foot_clean]
    fw_canvas[foot_clean, 3] = 255

    fw_res = crop_rgba(fw_canvas)
    if fw_res:
        new_fw = {"layer_name": "footwear", "img": fw_res[0], "xyxy": fw_res[1], "orig_idx": 998}
        if fw_idx is not None:
            layers[fw_idx] = new_fw
        else:
            layers.append(new_fw)
        print(f"Auto recovered footwear: +{int(foot_clean.sum())}px, bbox={fw_res[1]}")
    return layers


def _estimate_eye_tilt_rad(layers: list) -> float:
    """Measure character head roll angle (radians) from left/right eye centers (irides or eyelash)."""
    for prefix in ("irides", "eyelash", "eyewhite"):
        r_item = next((x for x in layers if x["layer_name"] == f"{prefix}-r"), None)
        l_item = next((x for x in layers if x["layer_name"] == f"{prefix}-l"), None)
        if r_item is not None and l_item is not None:
            rx1, ry1, rx2, ry2 = r_item["xyxy"]
            lx1, ly1, lx2, ly2 = l_item["xyxy"]
            dx = 0.5 * (lx1 + lx2) - 0.5 * (rx1 + rx2)
            dy = 0.5 * (ly1 + ly2) - 0.5 * (ry1 + ry2)
            if abs(dx) >= 8.0:
                # Ensure vector points left->right in image coordinates
                if dx < 0:
                    dx, dy = -dx, -dy
                return float(np.clip(np.arctan2(dy, dx), -np.deg2rad(28.0), np.deg2rad(28.0)))
    return 0.0


def enhance_tiny_mouth(layers: list, src_rgba: np.ndarray, w: int, h: int, force: bool = False) -> list:
    """Universal mouth refiner (PSD2Live 4.1.1 CLI-safe + head-tilt aligned):
    When See-through extracts an ultra-faint/pale skin-colored thin mouth (height <= 6px or opaque < 75px),
    synthesize a crisp 4x-supersampled, palette-matched curved anime mouth whose width scales strictly with
    face width (~19%) and whose orientation rotates cleanly along the character's measured eye-line tilt
    angle so tilted 3/4 heads NEVER get a crooked horizontal mouth.
    """
    face_idx = next((i for i, x in enumerate(layers) if base_tag(x["layer_name"]) == "face"), None)
    mouth_idx = next((i for i, x in enumerate(layers) if base_tag(x["layer_name"]) == "mouth"), None)
    if face_idx is None:
        return layers

    fx1, fy1, fx2, fy2 = layers[face_idx]["xyxy"]
    fw, fh = fx2 - fx1, fy2 - fy1

    if mouth_idx is not None:
        mx1, my1, mx2, my2 = layers[mouth_idx]["xyxy"]
        mw, mh = mx2 - mx1, my2 - my1
        m_img = layers[mouth_idx]["img"]
        op_px = int((m_img[..., 3] >= 64).sum())
        low_contrast = False
        f_img = layers[face_idx]["img"]
        f_op = f_img[..., 3] >= 180
        m_op = m_img[..., 3] >= 96
        if int(f_op.sum()) >= 50 and int(m_op.sum()) >= 10:
            skin_med = np.median(f_img[f_op, :3].astype(np.float32), axis=0)
            mouth_med = np.median(m_img[m_op, :3].astype(np.float32), axis=0)
            low_contrast = float(np.abs(mouth_med - skin_med).mean()) < 26.0
        if (not force) and (mh >= 7 and op_px >= 90 and not low_contrast):
            return layers
        cx = 0.5 * (mx1 + mx2)
        cy = 0.5 * (my1 + my2)
    else:
        cx = fx1 + fw * 0.50
        cy = fy1 + fh * 0.80
        mw = max(14, int(round(fw * 0.19)))

    # Sample character's eyelash/lineart tone to harmonize upper-lip color naturally
    line_color = np.array([126.0, 68.0, 76.0], dtype=np.float32)
    lash_item = next((x for x in layers if base_tag(x["layer_name"]) == "eyelash"), None)
    if lash_item is not None:
        la = lash_item["img"][..., 3] >= 180
        if int(la.sum()) >= 20:
            med_lash = np.median(lash_item["img"][la, :3].astype(np.float32), axis=0)
            line_color = np.clip(med_lash * 0.52 + np.array([148.0, 76.0, 86.0]) * 0.48, 52, 152)
    lip_shade = np.array([232.0, 134.0, 146.0], dtype=np.float32)

    # Measure true head tilt angle from eye line so mouth is NEVER crooked on tilted 3/4 heads!
    theta = _estimate_eye_tilt_rad(layers)
    # Keep mouth width strictly proportional to face width (~19%, petite & anime-accurate)
    target_w = max(13, min(22, int(round(fw * 0.19))))
    # Keep total cropped height strictly <= 6px (safe for PSD2Live 4.1.1 CLI) even after rotation!
    max_tilt_h = abs(target_w * np.sin(theta))
    if max_tilt_h > 3.6:
        # Shrink width slightly on steep tilts so rotated height stays <= 6px without flattening angle
        target_w = max(12, int(round(3.6 / max(abs(np.sin(theta)), 1e-4))))
    box_w = target_w + 4
    box_h = 6

    ss = 4
    sw, sh = box_w * ss, box_h * ss
    yy, xx = np.mgrid[0:sh, 0:sw].astype(np.float32)
    dx = (xx - (sw - 1) * 0.5) / ss
    dy = (yy - (sh - 1) * 0.5) / ss
    # Rotate coordinates into head-aligned local frame (u along eye-axis, v perpendicular)
    cos_t, sin_t = float(np.cos(theta)), float(np.sin(theta))
    lx = dx * cos_t + dy * sin_t
    ly = -dx * sin_t + dy * cos_t

    half_w = target_w * 0.46
    u = lx / max(half_w, 1.0)
    u2 = np.clip(u * u, 0.0, 2.0)

    hi = np.zeros((sh, sw, 4), dtype=np.float32)
    # Gentle smile curve in head-aligned pixel coordinates (~0.6px upward corner lift)
    y_curve = 0.35 * (1.0 - 2.1 * u2)
    shade_mask = (np.abs(u) <= 0.84) & (ly >= y_curve) & (ly <= y_curve + 1.15 * (1.0 - 0.80 * u2))
    hi[shade_mask, :3] = lip_shade
    hi[shade_mask, 3] = 205.0

    dist = np.abs(ly - y_curve)
    stroke_half = 0.62 * (1.0 - 0.30 * u2)
    stroke_mask = (np.abs(u) <= 1.0) & (dist <= stroke_half)
    hi[stroke_mask, :3] = line_color
    hi[stroke_mask, 3] = 255.0

    small = np.array(
        Image.fromarray(np.clip(np.round(hi), 0, 255).astype(np.uint8), mode="RGBA").resize(
            (box_w, box_h), Image.Resampling.LANCZOS
        )
    )

    x1 = max(0, min(w - box_w, int(round(cx - box_w * 0.5))))
    y1 = max(0, min(h - box_h, int(round(cy - box_h * 0.5))))
    x2 = x1 + box_w
    y2 = y1 + box_h

    mouth_canvas = np.zeros((h, w, 4), dtype=np.uint8)
    mouth_canvas[y1:y2, x1:x2] = small
    m_res = crop_rgba(mouth_canvas)
    if m_res:
        new_m = {"layer_name": "mouth", "img": m_res[0], "xyxy": m_res[1], "orig_idx": 997}
        if mouth_idx is not None:
            layers[mouth_idx] = new_m
        else:
            layers.append(new_m)
        print(
            f"Auto refined tiny mouth (tilt={np.rad2deg(theta):.1f}deg, w={target_w}px, CLI-safe 6px) "
            f"-> bbox={m_res[1]}, opaque={(m_res[0][...,3]>=64).sum()}px"
        )
    return layers


def fix_neck_topwear_seam(layers: list, src_rgba: np.ndarray, w: int, h: int) -> list:
    """Universal neck/collar seam fixer for open-collar outfits (sailor uniforms, V-necks, round necks):
    See-through often includes exposed collarbone skin inside `topwear` with a fake dark horizontal cut-line
    across the base of the neck. When `src_img` confirms that region is continuous bare skin (not a real choker),
    this removes the fake seam + exposed skin cutout from `topwear` and extends `neck` smoothly down behind the
    collar fabric so head/body movement never shows a dark crack or disconnection across the neck.
    """
    nk_idx = next((i for i, x in enumerate(layers) if base_tag(x["layer_name"]) == "neck"), None)
    tw_idx = next((i for i, x in enumerate(layers) if base_tag(x["layer_name"]) == "topwear"), None)
    if nk_idx is None or tw_idx is None:
        return layers

    nk_c = to_canvas(layers[nk_idx], w, h)
    tw_c = to_canvas(layers[tw_idx], w, h)
    nx1, ny1, nx2, ny2 = layers[nk_idx]["xyxy"]
    tx1, ty1, tx2, ty2 = layers[tw_idx]["xyxy"]
    nw, nh = nx2 - nx1, ny2 - ny1
    tw_h = ty2 - ty1

    # Estimate true skin color from interior of neck (safe away from border outlines)
    nk_core = nk_c[..., 3] >= 200
    eroded_nk = cv2.erode(nk_core.astype(np.uint8), np.ones((7, 7), np.uint8), iterations=1) > 0
    sample_mask = eroded_nk if int(eroded_nk.sum()) >= 50 else nk_core
    if int(sample_mask.sum()) < 30:
        return layers
    skin_med = np.median(nk_c[sample_mask, :3].astype(np.float32), axis=0)

    # Exclude front hair so pastel pink/blonde hair draping over dark collars never fools the seam detector
    fh_mask = np.zeros((h, w), dtype=bool)
    for item in layers:
        if base_tag(item["layer_name"]) == "front hair":
            x1, y1, x2, y2 = item["xyxy"]
            fh_mask[y1:y2, x1:x2] |= (item["img"][..., 3] > 35)

    src_rgb = src_rgba[..., :3].astype(np.float32)
    tw_rgb = tw_c[..., :3].astype(np.float32)
    tw_a = tw_c[..., 3] > 20

    # Collar opening ROI: centered horizontally around neck, upper 35% of topwear
    rx1 = max(0, nx1 - int(nw * 0.70))
    rx2 = min(w, nx2 + int(nw * 0.70))
    ry1 = max(0, min(ty1, ny2 - 10))
    ry2 = min(h, ty1 + min(60, int(tw_h * 0.35)))
    roi = np.zeros((h, w), dtype=bool)
    roi[ry1:ry2, rx1:rx2] = True

    # 1) Exposed collarbone skin INSIDE topwear itself (navy/colored fabric stays 100% untouched!)
    tw_skin_dist = np.abs(tw_rgb - skin_med).mean(axis=-1)
    tw_is_skin = tw_a & roi & (tw_skin_dist < 34.0)

    # 2) Fake dark horizontal cut-line strictly along top edge of topwear across the neck (not under front hair)
    top_seam_band = np.zeros((h, w), dtype=bool)
    top_seam_band[max(0, ty1):min(h, ty1 + 6), max(0, nx1 - 6):min(w, nx2 + 6)] = True
    src_skin_dist = np.abs(src_rgb - skin_med).mean(axis=-1)
    src_is_skin_clear = (~fh_mask) & (src_skin_dist < 32.0)
    tw_fake_seam = tw_a & top_seam_band & src_is_skin_clear & (tw_rgb.mean(axis=-1) < src_rgb.mean(axis=-1) - 18.0)

    # Keep only connected cutout components anchored to the neck top band
    cut_cand = (tw_is_skin | tw_fake_seam).astype(np.uint8)
    cut_cand = cv2.morphologyEx(cut_cand, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    n_cc, cc_labels, stats, _ = cv2.connectedComponentsWithStats(cut_cand, connectivity=8)

    near_neck_band = np.zeros((h, w), dtype=bool)
    near_neck_band[max(0, ty1 - 2):min(h, ny2 + 4), max(0, nx1 - 4):min(w, nx2 + 4)] = True

    cutout = np.zeros((h, w), dtype=bool)
    for cid in range(1, n_cc):
        comp = (cc_labels == cid)
        if stats[cid, cv2.CC_STAT_AREA] >= 40 and np.any(comp & near_neck_band):
            cutout |= comp

    if int(cutout.sum()) < 80:
        return layers

    # 1. Punch clean transparent collar hole in topwear (collar fabric stays crisp & intact)
    tw_new = tw_c.copy()
    tw_new[cutout, 3] = 0

    # 2. Rebuild seamless neck + collarbone skin cleanly (no front-hair bleed!)
    nk_new = nk_c.copy()
    # Copy clean inpainted collarbone skin directly from topwear's erased skin region
    skin_from_tw = cutout & tw_is_skin
    nk_new[skin_from_tw, :3] = tw_c[skin_from_tw, :3]
    nk_new[skin_from_tw, 3] = 255
    # Replace fake seam + old neck bottom dark outline using clear bare skin from src_img
    old_bottom = (nk_c[..., 3] > 20) & (np.arange(h)[:, None] >= ny2 - 7) & src_is_skin_clear
    seam_fill = (cutout & tw_fake_seam) | old_bottom
    nk_new[seam_fill, :3] = src_rgba[seam_fill, :3]
    nk_new[seam_fill, 3] = 255

    # Smooth any tiny 1px transition at the seam using median skin color
    fill_skin = skin_from_tw | seam_fill
    ys_cut, _ = np.where(fill_skin)
    if len(ys_cut) > 0:
        ext_mask = cv2.dilate(fill_skin.astype(np.uint8), np.ones((23, 11), np.uint8), iterations=1) > 0
        # Tuck extension strictly behind topwear's remaining opaque fabric (never poking outside collar!)
        ext_fill = ext_mask & (nk_new[..., 3] < 200) & (tw_new[..., 3] > 30) & (np.arange(h)[:, None] >= int(ys_cut.min()))
        lower_skin_med = np.median(nk_new[fill_skin, :3].astype(np.float32), axis=0)
        nk_new[ext_fill, :3] = np.clip(np.round(lower_skin_med), 0, 255).astype(np.uint8)
        nk_new[ext_fill, 3] = 255

    tw_res = crop_rgba(tw_new)
    nk_res = crop_rgba(nk_new)
    if tw_res and nk_res:
        layers[tw_idx]["img"], layers[tw_idx]["xyxy"] = tw_res
        layers[nk_idx]["img"], layers[nk_idx]["xyxy"] = nk_res
        print(f"Auto fixed neck/topwear seam: cutout={int(cutout.sum())}px, neck_bbox={nk_res[1]}")
    return layers


def process_psd(
    src_psd: str,
    dst_psd: str,
    runtime_root: str,
    src_img: str | None = None,
    split_skirt: str = "auto",
    recover_headwear: str = "auto",
    recover_footwear: str = "auto",
    enhance_mouth: str = "auto",
    fix_neck: str = "auto",
    near_arm: str = "auto",
):
    save_psd = _load_save_psd(runtime_root)
    psd = PSDImage.open(src_psd)
    w, h = psd.size

    layers = []
    for idx, layer in enumerate(psd):
        x1, y1, x2, y2 = layer.bbox
        if x2 <= x1 or y2 <= y1:
            continue
        layers.append({
            "layer_name": layer.name,
            "img": np.array(layer.topil().convert("RGBA")),
            "xyxy": (x1, y1, x2, y2),
            "orig_idx": idx,
        })

    src_rgba = None
    if src_img and os.path.exists(src_img):
        im = Image.open(src_img).convert("RGBA")
        if im.size != (w, h):
            im = im.resize((w, h), Image.Resampling.LANCZOS)
        src_rgba = np.array(im)

    if split_skirt in ("auto", "on") and src_rgba is not None:
        layers = split_front_back_skirt(layers, src_rgba, w, h)
    if recover_headwear in ("auto", "on") and src_rgba is not None:
        layers = recover_dropped_headwear(layers, src_rgba, w, h)
    if recover_footwear in ("auto", "on") and src_rgba is not None:
        layers = recover_dropped_footwear(layers, src_rgba, w, h)
    if fix_neck in ("auto", "on") and src_rgba is not None:
        layers = fix_neck_topwear_seam(layers, src_rgba, w, h)
    if enhance_mouth in ("auto", "on"):
        layers = enhance_tiny_mouth(layers, src_rgba, w, h, force=(enhance_mouth == "on"))

    prio = dict(BASE_PRIORITY)
    if near_arm == "auto" and src_rgba is not None:
        prio.update(detect_arm_priorities(layers, src_rgba, w, h))
    elif near_arm == "l":
        prio["handwear-l"] = 65
        prio["handwear-r"] = 48
    elif near_arm == "r":
        prio["handwear-r"] = 65
        prio["handwear-l"] = 48
    elif near_arm == "none":
        prio["handwear-l"] = 48
        prio["handwear-r"] = 48

    ordered = sorted(
        layers,
        key=lambda x: (prio.get(x["layer_name"], prio.get(base_tag(x["layer_name"]), 58)), x["orig_idx"]),
    )

    print(f"Final PSD ({w}x{h}) layer order (bottom -> top):")
    for i, item in enumerate(ordered):
        print(f"  {i:2d}: {item['layer_name']:18s} bbox={item['xyxy']}")

    save_psd(dst_psd, ordered, w, h, pad_to_canvas=False, mode="RGBA", img_key="img")
    print(f"Saved: {dst_psd}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Universal See-through PSD post-processor for Live2D.")
    parser.add_argument("--src", required=True, help="Input See-through color PSD")
    parser.add_argument("--dst", required=True, help="Output refined PSD")
    parser.add_argument("--runtime-root", required=True, help="Directory containing see-through/")
    parser.add_argument("--src-img", default=None, help="Aligned src_img.png from See-through output")
    parser.add_argument("--split-skirt", choices=["auto", "on", "off"], default="auto")
    parser.add_argument("--recover-headwear", choices=["auto", "on", "off"], default="auto")
    parser.add_argument("--recover-footwear", choices=["auto", "on", "off"], default="auto")
    parser.add_argument("--enhance-mouth", choices=["auto", "on", "off"], default="auto")
    parser.add_argument("--fix-neck", choices=["auto", "on", "off"], default="auto")
    parser.add_argument("--near-arm", choices=["auto", "l", "r", "none"], default="auto")
    args = parser.parse_args()
    process_psd(
        src_psd=args.src,
        dst_psd=args.dst,
        runtime_root=args.runtime_root,
        src_img=args.src_img,
        split_skirt=args.split_skirt,
        recover_headwear=args.recover_headwear,
        recover_footwear=args.recover_footwear,
        enhance_mouth=args.enhance_mouth,
        fix_neck=args.fix_neck,
        near_arm=args.near_arm,
    )

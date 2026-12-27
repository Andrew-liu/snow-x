"""Split combined legwear / footwear PSD layers into left/right pairs for PSD2Live full-body skeleton rigging.

Convention (matches See-through & PSD2Live):
  - `-r` = character's right (viewer's left, smaller X)
  - `-l` = character's left  (viewer's right, larger X)

Handles both cleanly disjoint legs/shoes (2 connected components) and slightly touching legs
(valley-cut fallback along the lowest-density vertical column in the center band).
"""

from __future__ import annotations

import argparse
import os
import cv2
import numpy as np
from PIL import Image
from psd_tools import PSDImage
from psd_tools.api.layers import PixelLayer


def _split_lr_rgba(rgba: np.ndarray, left_offset: int, top_offset: int, min_area: int = 40):
    """Return ((r_rgba, (rx, ry)), (l_rgba, (lx, ly))) or None if cannot split into two sides."""
    h, w = rgba.shape[:2]
    alpha = (rgba[..., 3] > 20).astype(np.uint8)
    n, labels, stats, centroids = cv2.connectedComponentsWithStats(alpha, connectivity=8)

    comps = []
    for cid in range(1, n):
        area = int(stats[cid, cv2.CC_STAT_AREA])
        if area >= min_area:
            comps.append((cid, area, float(centroids[cid][0])))

    if len(comps) >= 2:
        # Sort by area descending to find the two main clusters, then assign all small specks by nearest centroid X
        comps_by_area = sorted(comps, key=lambda c: c[1], reverse=True)
        c_a, c_b = comps_by_area[0], comps_by_area[1]
        if c_a[2] > c_b[2]:
            c_a, c_b = c_b, c_a  # c_a = viewer's left (-r), c_b = viewer's right (-l)
        mid_x = 0.5 * (c_a[2] + c_b[2])
        mask_r = np.zeros((h, w), dtype=bool)
        mask_l = np.zeros((h, w), dtype=bool)
        for cid in range(1, n):
            if stats[cid, cv2.CC_STAT_AREA] == 0:
                continue
            cx = float(centroids[cid][0])
            if cx <= mid_x:
                mask_r |= (labels == cid)
            else:
                mask_l |= (labels == cid)
    else:
        # Single connected component (e.g. touching thighs): cut along minimum-density vertical column in center 40%
        col_sum = alpha.sum(axis=0)
        x0 = max(1, int(w * 0.30))
        x1 = min(w - 1, int(w * 0.70))
        if x1 <= x0:
            return None
        cut_x = x0 + int(np.argmin(col_sum[x0:x1]))
        mask_r = np.zeros((h, w), dtype=bool)
        mask_l = np.zeros((h, w), dtype=bool)
        mask_r[:, :cut_x] = alpha[:, :cut_x] > 0
        mask_l[:, cut_x:] = alpha[:, cut_x:] > 0

    if mask_r.sum() < min_area or mask_l.sum() < min_area:
        return None

    def _crop_masked(mask: np.ndarray):
        ys, xs = np.where(mask)
        y1, y2 = int(ys.min()), int(ys.max()) + 1
        x1, x2 = int(xs.min()), int(xs.max()) + 1
        sub = rgba[y1:y2, x1:x2].copy()
        sub[~mask[y1:y2, x1:x2], 3] = 0
        return sub, (left_offset + x1, top_offset + y1)

    return _crop_masked(mask_r), _crop_masked(mask_l)


def split_psd_limbs(in_psd: str, out_psd: str, targets: tuple[str, ...] = ("legwear", "footwear")) -> dict:
    src = PSDImage.open(in_psd)
    w, h = src.width, src.height
    dst = PSDImage.new("RGBA", (w, h), color=0)

    report = {"input": os.path.abspath(in_psd), "output": os.path.abspath(out_psd), "splits": {}, "layers": []}

    for layer in src:
        lname = layer.name
        img = layer.composite()
        if img is None:
            continue
        rgba = np.array(img.convert("RGBA"))
        if lname in targets:
            res = _split_lr_rgba(rgba, layer.left, layer.top)
            if res is not None:
                (r_rgba, (rx, ry)), (l_rgba, (lx, ly)) = res
                for suffix, arr, (px, py) in (("-r", r_rgba, (rx, ry)), ("-l", l_rgba, (lx, ly))):
                    new_name = f"{lname}{suffix}"
                    pl = PixelLayer.frompil(Image.fromarray(arr, "RGBA"), dst, new_name, top=py, left=px)
                    dst.append(pl)
                    report["layers"].append({"name": new_name, "bbox": [px, py, px + arr.shape[1], py + arr.shape[0]]})
                report["splits"][lname] = {
                    f"{lname}-r": [rx, ry, rx + r_rgba.shape[1], ry + r_rgba.shape[0]],
                    f"{lname}-l": [lx, ly, lx + l_rgba.shape[1], ly + l_rgba.shape[0]],
                }
                print(f"Split {lname} -> {lname}-r {report['splits'][lname][lname+'-r']} & {lname}-l {report['splits'][lname][lname+'-l']}")
                continue
            else:
                print(f"WARNING: Could not split {lname}; keeping combined layer.")

        pl = PixelLayer.frompil(Image.fromarray(rgba, "RGBA"), dst, lname, top=layer.top, left=layer.left)
        dst.append(pl)
        report["layers"].append({"name": lname, "bbox": [layer.left, layer.top, layer.right, layer.bottom]})

    os.makedirs(os.path.dirname(os.path.abspath(out_psd)), exist_ok=True)
    dst.save(out_psd)
    print(f"Saved split PSD ({len(dst)} layers): {out_psd}")
    return report


def main():
    parser = argparse.ArgumentParser(description="Split legwear and footwear into left/right PSD layers.")
    parser.add_argument("--in-psd", required=True)
    parser.add_argument("--out-psd", required=True)
    args = parser.parse_args()
    split_psd_limbs(args.in_psd, args.out_psd)


if __name__ == "__main__":
    main()

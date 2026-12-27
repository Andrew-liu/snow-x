"""Reusable CLI for Neon-LayerCraft x PSD2Live 4.1.1 Full-Capability Rigging & WebGL Showcase.

Usage:
    python run_p2l_max.py \
        --psd bench_sakura/sakura_girl_live2d_ready.psd \
        --manifest bench_sakura/manifest.json \
        --raw-original <raw_upload.jpg> \
        --out-dir bench_sakura/p2l_max \
        --title "Sakura (Neon-LayerCraft x PSD2Live Max)" \
        --gaze-mode standard
"""

from __future__ import annotations

import argparse
import os
import sys

# Ensure neon-layercraft root is importable regardless of current working directory
_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from engine.p2l_max_rigger import DEFAULT_P2L_EXE, run_p2l_max_pipeline


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build full-capability PSD2Live 4.1.1 biomechanical rig + Cubism 5.0 pack + interactive WebGL showcase."
    )
    parser.add_argument("--psd", required=True, help="Path to Neon-LayerCraft *_live2d_ready.psd")
    parser.add_argument("--manifest", default=None, help="Path to Neon-LayerCraft manifest.json")
    parser.add_argument("--raw-original", required=True, help="Path to raw original illustration for compare.html")
    parser.add_argument("--out-dir", required=True, help="Output directory for .p2l, live2d/, web_preview/, and report")
    parser.add_argument("--title", default="Neon-LayerCraft x PSD2Live Max", help="Showcase display title")
    parser.add_argument(
        "--gaze-mode",
        choices=["gentle", "standard"],
        default="standard",
        help="gentle for 3/4 tilted poses (e.g. Dorothy), standard for front poses (e.g. Sakura)",
    )
    parser.add_argument(
        "--head-tilt",
        type=float,
        default=None,
        help="Optional explicit character rest head tilt in degrees (default: auto-estimated from eye pair)",
    )
    parser.add_argument("--p2l-exe", default=DEFAULT_P2L_EXE, help="Path to PSD2Live 4.1.1 p2l.exe")
    parser.add_argument("--no-bake-physics", action="store_true", help="Skip baking Wave_BakedPhysics clip")
    parser.add_argument(
        "--enable-colliders",
        action="store_true",
        help="Enable optional BackHair capsule collider (OFF by default to prevent 2D hair/skirt overlap glitches)",
    )
    parser.add_argument("--keep-store", action="store_true", help="Keep temporary MCP store directory for debugging")
    args = parser.parse_args()

    run_p2l_max_pipeline(
        psd_path=args.psd,
        manifest_path=args.manifest,
        raw_original_path=args.raw_original,
        out_dir=args.out_dir,
        title=args.title,
        gaze_mode=args.gaze_mode,
        head_tilt_deg=args.head_tilt,
        p2l_exe=args.p2l_exe,
        bake_physics_clip=not args.no_bake_physics,
        enable_colliders=args.enable_colliders,
        keep_store=args.keep_store,
    )


if __name__ == "__main__":
    main()

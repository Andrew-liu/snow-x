"""Neon-LayerCraft Core Precision Decomposition Engine.

Public API re-exports for coordinate alignment, guided edge-snapping & matting,
lossless-grade sequential sub-layer factorization, Porter-Duff partitioning,
4x supersampled Catmull-Rom ribbons, and anatomical joint-cap synthesis.
"""

from .bezier import (
    DEFAULT_Z_GROUP_ORDER,
    alpha_over,
    alpha_over_at,
    build_joint_cap,
    build_ribbon_polygon,
    composite_layers_list,
    crop_tight_rgba,
    eval_catmull_rom,
    make_layer_dict,
    rasterize_ellipse_aa,
    rasterize_poly_aa,
    shift_rotate_rgba,
    transform_layer_tight,
)
from .coords import load_unified_workspace
from .factorize import enforce_partition_alpha, factorize_sublayers
from .matting import (
    guided_filter_rgb,
    inpaint_occlusion_clean,
    lock_visible_pixels,
    snap_mask_to_edges,
)

__all__ = [
    # coords
    "load_unified_workspace",
    # matting
    "guided_filter_rgb",
    "snap_mask_to_edges",
    "inpaint_occlusion_clean",
    "lock_visible_pixels",
    # factorize
    "factorize_sublayers",
    "enforce_partition_alpha",
    # bezier & compositing
    "DEFAULT_Z_GROUP_ORDER",
    "eval_catmull_rom",
    "build_ribbon_polygon",
    "rasterize_poly_aa",
    "rasterize_ellipse_aa",
    "build_joint_cap",
    "crop_tight_rgba",
    "make_layer_dict",
    "alpha_over",
    "alpha_over_at",
    "shift_rotate_rgba",
    "transform_layer_tight",
    "composite_layers_list",
]

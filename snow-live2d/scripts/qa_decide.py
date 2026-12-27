"""VLX-Decide-1.0-2B multimodal QA judge & auto-remediation advisor for snow-live2d.

Connects local VLX-Decide-1.0-2B (D:/AI/VLX-Decide-1.0-2B, or $VLX_DECIDE_DIR) via HTTP server
(http://127.0.0.1:8000/v1/systemone) with automatic single-load local subprocess fallback (zero
persistent VRAM usage on 8GB GPUs).

Two high-leverage decision gates:
  1. gate-wash   : Pre-decomposition gate comparing user's raw upload vs washed full-body sprite
                   (catches face drift, cropping, leftover UI/watermarks, arm-over-face, white-on-white).
  2. gate-live2d : Post-rigging 9-zone 300% zoom detail comparison (Reference Washed Art vs Live2D)
                   across headwear, face idle, face angry, face gaze stress, neck/collar seam,
                   torso/arms occlusion, skirt/legs occlusion, feet/footwear, and full body.
                   Outputs calibrated probabilities + structured defect codes + concrete `run_live2d.ps1`
                   auto-fix parameter overrides to close the 15-second self-repair loop.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from typing import Any

DEFAULT_VLX_DIR = os.environ.get("VLX_DECIDE_DIR", "D:/AI/VLX-Decide-1.0-2B")
DEFAULT_ENDPOINT = os.environ.get("VLX_DECIDE_URL", "http://127.0.0.1:8000/v1/systemone")
DEFAULT_HEALTH = os.environ.get("VLX_DECIDE_HEALTH", "http://127.0.0.1:8000/health")
MAX_IMAGE_BYTES = 6_500_000
MAX_IMAGE_PIXELS = 4_000_000


def server_healthy(health_url: str = DEFAULT_HEALTH, timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(health_url, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def encode_image_data_url(path_str: str) -> str:
    p = pathlib.Path(path_str)
    if not p.exists():
        raise FileNotFoundError(f"Image not found: {p}")
    raw = p.read_bytes()
    ext = p.suffix.lower().lstrip(".")
    mime = "jpeg" if ext in ("jpg", "jpeg") else ("webp" if ext == "webp" else "png")

    if len(raw) > MAX_IMAGE_BYTES:
        from PIL import Image
        with Image.open(io.BytesIO(raw)) as im:
            im = im.convert("RGB")
            px = im.width * im.height
            if px > MAX_IMAGE_PIXELS:
                s = (MAX_IMAGE_PIXELS / px) ** 0.5
                im = im.resize((max(64, int(im.width * s)), max(64, int(im.height * s))), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=92)
            raw = buf.getvalue()
            mime = "jpeg"
    return f"data:image/{mime};base64,{base64.b64encode(raw).decode('ascii')}"


def call_vlx_decide_batch(
    records: list[dict[str, Any]],
    vlx_dir: str = DEFAULT_VLX_DIR,
    endpoint: str = DEFAULT_ENDPOINT,
    health_url: str = DEFAULT_HEALTH,
    device: str = "cuda:0",
    force_local: bool = False,
    timeout: float = 90.0,
) -> list[dict[str, Any]]:
    """Run all decision records in one HTTP pass or one local .venv model load (frees VRAM on exit)."""
    if (not force_local) and server_healthy(health_url):
        out = []
        for rec in records:
            req = urllib.request.Request(
                endpoint,
                data=json.dumps(rec, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    out.append(json.loads(resp.read().decode("utf-8")))
            except urllib.error.HTTPError as err:
                body = err.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"VLX-Decide HTTP {err.code}: {body}")
        return out

    model_root = pathlib.Path(vlx_dir).resolve()
    venv_py = model_root / ".venv" / "Scripts" / "python.exe"
    if not venv_py.exists():
        venv_py = model_root / ".venv" / "bin" / "python"
    if not venv_py.exists():
        raise FileNotFoundError(
            f"VLX-Decide server offline and local venv missing at {model_root}/.venv. "
            f"Set --vlx-dir or VLX_DECIDE_DIR."
        )

    helper = (
        "import json, sys; sys.path.insert(0, sys.argv[1]); "
        "from vlx_decide.inference import Decider; "
        "dec = Decider(sys.argv[1], device=sys.argv[3], batch_size=1); "
        "reqs = json.load(open(sys.argv[2], encoding='utf-8')); "
        "out = [{'answers': dec.decide(r)} for r in reqs]; "
        "open(sys.argv[4], 'w', encoding='utf-8').write(json.dumps(out, ensure_ascii=False))"
    )
    with tempfile.TemporaryDirectory(prefix="vlx_l2d_") as td:
        in_p = pathlib.Path(td) / "in.json"
        out_p = pathlib.Path(td) / "out.json"
        in_p.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
        env = os.environ.copy()
        env["HF_HUB_OFFLINE"] = "1"
        env["PYTHONUTF8"] = "1"
        proc = subprocess.run(
            [str(venv_py), "-c", helper, str(model_root / "model"), str(in_p), device, str(out_p)],
            env=env,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0 or not out_p.exists():
            raise RuntimeError(f"Local VLX-Decide inference failed (rc={proc.returncode}): {proc.stderr[-600:]}")
        return json.loads(out_p.read_text(encoding="utf-8"))


def _score_1to5(ans: dict[str, Any]) -> float:
    return round(float(ans.get("score", 0.0)) + 1.0, 2)


# Targeted per-zone question specs designed for high sensitivity on real Live2D defects
# while explicitly permitting natural dynamic pose / expression shifts.
ZONE_SPECS: dict[str, dict[str, Any]] = {
    "headwear_hair": {
        "zh": "头顶与发饰",
        "fidelity_q": (
            "Comparing Image 1 (Reference standing art) and Image 2 (Live2D output) at the top of the head: "
            "are all hair ornaments, ribbons, hats, ears, or wings present and cleanly rendered in Image 2?"
        ),
        "artifact_q": (
            "Is Image 2 completely free of white rectangular background boxes, detached floating headwear, "
            "missing hair accessories, or clipped crown hair?"
        ),
        "defect_criteria": {
            "none": "Headwear and crown hair faithfully match Image 1 with clean alpha edges.",
            "missing_headwear": "A hair ornament, ribbon, wing, hat, or accessory visible in Image 1 is missing or partially erased in Image 2.",
            "white_box_artifact": "A solid white/gray rectangular box or background patch appears behind the head/headwear in Image 2.",
            "hair_or_accessory_glitched": "Crown hair or headwear is distorted, cut off, or detached.",
        },
    },
    "face_idle": {
        "zh": "正面五官待机（眼/眉/嘴）",
        "fidelity_q": (
            "Comparing Image 1 (Reference face) and Image 2 (Live2D idle face): "
            "are BOTH eyes, BOTH eyebrows, and the mouth present, proportionate, AND aligned at the SAME head tilt angle as Image 1 (NOT crooked/horizontal on a tilted face)?"
        ),
        "artifact_q": (
            "Is Image 2 completely free of a vanished mouth, a crooked/misaligned/oversized mouth that disagrees with the eye tilt angle, "
            "or missing eyebrows/eyelashes covered by face skin?"
        ),
        "defect_criteria": {
            "none": "Eyes, eyebrows, nose, and mouth match Image 1 cleanly with natural mouth tilt and size.",
            "missing_mouth": "The mouth is missing, vanished, or barely visible blank skin in Image 2.",
            "crooked_mouth": "The mouth looks visibly crooked, tilted at the wrong angle relative to the eyes/chin, or awkwardly oversized compared to Image 1.",
            "missing_eyes_or_brows": "Eyebrows, eyelashes, or eye whites disappeared or are covered by face skin.",
            "face_blur_or_warp": "Facial features are noticeably distorted, shifted, or blurry.",
        },
    },
    "face_sleepy": {
        "zh": "睡觉表情闭眼特写",
        "fidelity_q": (
            "Image 2 shows the character in a SLEEPY/SLEEPING expression (both eyes should be peacefully closed into clean curved lash lines). "
            "Are both eyes genuinely and cleanly closed without deformed eyelid creases or uneven iris clipping?"
        ),
        "artifact_q": (
            "Is Image 2 completely free of crushed/smudged eyelashes, weird dark double-eyelid creases, "
            "purple/colored iris leaking unevenly under broken eyelids, or wide-open eyes that failed to close?"
        ),
        "defect_criteria": {
            "none": "Sleepy eyes are peacefully and cleanly closed with smooth symmetrical closed lash lines.",
            "sleepy_eye_glitch": "Eyelids/eyelashes are crushed, smudged, double-creased, wide open when they should be closed, or leaking iris unevenly.",
            "missing_mouth": "The mouth disappeared or turned into blank skin in Image 2.",
        },
    },
    "face_angry": {
        "zh": "生气表情眼部与嘴部特写",
        "fidelity_q": (
            "Image 2 shows the character in an ANGRY expression (angled brows and a small straight or firm pouty mouth line are expected and GOOD). "
            "Do both eyes remain open and well-formed, and is ANY mouth line still visible?"
        ),
        "artifact_q": (
            "Is Image 2 free of collapsed/crushed dark eye blobs, completely blank skin with ZERO mouth line, or broken eyelid geometry?"
        ),
        "defect_criteria": {
            "none": "Angry expression looks crisp and expressive with clear eyes, angled brows, and a visible mouth line (even if small/straight).",
            "eye_collapse": "One or both eyes collapsed/crushed into dark deformed smudges under the angry expression.",
            "missing_mouth": "There is literally BLANK SKIN with NO mouth line at all in Image 2.",
            "brow_or_face_glitch": "Eyebrows or facial mesh are detached or severely glitched.",
        },
    },
    "face_gaze": {
        "zh": "极限右上视线转头特写",
        "fidelity_q": (
            "STRICT FACE GEOMETRY CHECK: Image 2 shows the character when the cursor moves to the TOP-RIGHT corner. "
            "Compare Image 2 strictly against Image 1: do the cheeks, jawline, eye proportions, mouth alignment, and face symmetry remain clean and unwarped?"
        ),
        "artifact_q": (
            "Is Image 2 completely free of skewed/stretched cheeks or chin, lopsided eyes, crooked mouth drift, "
            "detached headwear, or unnatural 3/4 face distortion under top-right gaze?"
        ),
        "defect_criteria": {
            "none": "Top-right gaze preserves clean anime facial proportions without skewing or warping.",
            "corner_face_warp": "Cheeks, jaw, eyes, mouth, or head contour look skewed, stretched, lopsided, or distorted during top-right gaze.",
            "headwear_detached": "Headwear or bangs detach/separate awkwardly from the head during rotation.",
            "missing_mouth": "The mouth disappeared during the gaze turn.",
        },
    },
    "neck_collar": {
        "zh": "颈部与领口接缝",
        "fidelity_q": (
            "Comparing Image 1 (Reference neck/collar) and Image 2 (Live2D neck/collar): "
            "does the neck flow continuously and naturally into the collar/chest just like Image 1, with intact collar fabric?"
        ),
        "artifact_q": (
            "Is Image 2 completely free of a fake horizontal black cut-line slicing across bare neck skin, "
            "a disconnected neck gap, or missing holes punched into the collar fabric?"
        ),
        "defect_criteria": {
            "none": "Neck and collar transition seamlessly with intact collar fabric and zero cut-lines.",
            "neck_seam_cut": "A dark horizontal cut-line, black seam, or disconnection crack cuts across the neck where Image 1 has smooth skin.",
            "collar_overcarved": "Part of the real collar fabric or hair was accidentally erased leaving a hole or skin patch.",
            "neck_color_mismatch": "Visible skin color step or harsh edge between neck and collarbone.",
        },
    },
    "torso_arms": {
        "zh": "胸甲/上衣与双臂遮挡",
        "fidelity_q": (
            "Comparing Image 1 (Reference torso/arms) and Image 2 (Live2D torso/arms): "
            "are the chest/shirt/bow/armor and both shoulders/sleeves layered in the exact same front/back occlusion order as Image 1?"
        ),
        "artifact_q": (
            "Is Image 2 free of a far-side arm/shoulder wrongly covering the chest/blouse/armor, "
            "detached floating shoulders, or broken torso clothing?"
        ),
        "defect_criteria": {
            "none": "Torso outfit and both arms have clean, accurate occlusion matching Image 1.",
            "arm_over_chest": "An arm or inpainted shoulder wrongly overlaps/covers the chest, blouse, or armor compared to Image 1.",
            "chest_covers_near_arm": "The torso wrongly covers a near-side arm that should sit in front.",
            "torso_or_sleeve_missing": "Significant chest clothing detail or sleeve/hand part is missing or glitched.",
        },
    },
    "skirt_legs": {
        "zh": "裙摆/下装与双腿遮挡",
        "fidelity_q": (
            "Comparing Image 1 (Reference lower outfit/legs) and Image 2 (Live2D lower outfit/legs): "
            "does the skirt/shorts/pants cover the waist and upper thighs in the exact same occlusion order as Image 1?"
        ),
        "artifact_q": (
            "Is Image 2 free of thighs wrongly covering the front skirt hem, back skirt train covering the front of legs, "
            "or broken/missing skirt pleats?"
        ),
        "defect_criteria": {
            "none": "Skirt/bottomwear and legs have clean, accurate layering matching Image 1.",
            "skirt_leg_clip": "Thighs wrongly sit in front of the skirt hem OR back skirt train wrongly covers the front of the legs.",
            "skirt_or_leg_missing": "Part of the skirt, ribbons, or legs is missing or badly corrupted.",
        },
    },
    "feet_footwear": {
        "zh": "脚部与鞋履完整度",
        "fidelity_q": (
            "Comparing Image 1 (Reference feet/shoes) and Image 2 (Live2D feet/shoes): "
            "are BOTH shoes/boots/loafers/sandals from Image 1 completely present and properly worn over the socks/feet in Image 2?"
        ),
        "artifact_q": (
            "Is Image 2 completely free of missing shoes (bare socks/feet where shoes should be), "
            "clipped heels, or socks wrongly covering the shoes?"
        ),
        "defect_criteria": {
            "none": "Both shoes/footwear are completely present and match Image 1 cleanly.",
            "missing_footwear": "One or both shoes/boots from Image 1 are missing (showing bare socks or empty space) in Image 2.",
            "shoes_clipped_or_behind_socks": "Shoes are partially cut off or wrongly tucked behind socks.",
        },
    },
    "full_body": {
        "zh": "全身整体立绘还原度",
        "fidelity_q": (
            "Comparing Image 1 (Reference full character) and Image 2 (Live2D full character): "
            "does Image 2 achieve >=90% standing-illustration fidelity in colors, silhouette, accessories, and proportions?"
        ),
        "artifact_q": (
            "Is Image 2 free of grayscale/washed-out depth textures, missing major limbs/wings/shoes/headwear, "
            "or severe visual corruption?"
        ),
        "defect_criteria": {
            "none": "Full Live2D character is clean, faithful, and production-ready.",
            "grayscale_or_color_fail": "Model is grayscale or has severe color shift (possible _depth.psd error).",
            "major_part_missing": "A major visible part (shoes, headwear, wings, hair, or outfit) is missing.",
            "overall_occlusion_or_warp": "Multiple occlusion or deformation defects remain.",
        },
    },
}


def cmd_gate_wash(args: argparse.Namespace) -> int:
    imgs = [encode_image_data_url(args.raw), encode_image_data_url(args.washed)]
    questions = {
        "identity_preserved": {
            "type": "noul",
            "instructions": (
                "Comparing Image 1 (User raw upload) and Image 2 (Washed Live2D standing sprite): "
                "does Image 2 preserve the exact same character identity (face, hair color/style, eye color, hair ornaments, and outfit design)?"
            ),
        },
        "clean_unobstructed_sprite": {
            "type": "noul",
            "instructions": (
                "Is Image 2 a clean SINGLE full-body character on a flat uniform solid background (no text, no watermarks, "
                "no scenery/petals/bubbles, no cropped edges/wings/shoes, and arms cleanly clear of face/hair)?"
            ),
        },
        "anatomy_clean": {
            "type": "noul",
            "instructions": "Are the hands, fingers, limbs, face, and shoes in Image 2 anatomically natural with no extra fingers or deformities?",
        },
        "wash_score": {
            "type": "score",
            "instructions": "Rate how ready Image 2 is as a clean Live2D standing illustration input (1 to 5).",
            "criteria": [
                "1-unusable_wrong_character_or_dirty_bg",
                "2-cropped_or_bad_anatomy",
                "3-usable_with_minor_issues",
                "4-clean_live2d_ready_sprite",
                "5-textbook_studio_live2d_sprite",
            ],
        },
        "verdict": {
            "type": "choice",
            "instructions": "Choose whether to proceed to 10-minute Live2D layer decomposition or re-wash the image.",
            "criteria": {
                "proceed": "Clean, complete, faithful standing sprite ready for See-through decomposition.",
                "rewash_identity": "Character face, hair ornament, or outfit drifted noticeably from Image 1; re-wash.",
                "rewash_clutter_or_crop": "Leftover background/UI/watermark, cropped edge, or white-on-white blending; re-wash.",
                "rewash_anatomy_or_pose": "Hand/limb deformity or arm blocking face/hair; re-wash.",
            },
        },
    }
    state = {
        "stage": "live2d_gate1_wash_comparison",
        "images_order": ["user_raw_upload", "washed_live2d_standing_sprite"],
    }
    res = call_vlx_decide_batch(
        [{"state": state, "images": imgs, "questions": questions}],
        vlx_dir=args.vlx_dir,
        endpoint=args.endpoint,
        health_url=args.health_url,
        device=args.device,
        force_local=args.local,
    )[0]
    ans = res["answers"]
    sc = _score_1to5(ans["wash_score"])
    p_id = float(ans["identity_preserved"]["noul"])
    p_clean = float(ans["clean_unobstructed_sprite"]["noul"])
    p_anat = float(ans["anatomy_clean"]["noul"])
    verdict = ans["verdict"]["choice"]
    passed = (verdict == "proceed") and sc >= 3.4 and p_id >= 0.55 and p_clean >= 0.55 and p_anat >= 0.50

    out_obj = {
        "gate": "gate-wash",
        "model": "VLX-Decide-1.0-2B",
        "passed": passed,
        "verdict": verdict,
        "wash_score_1to5": sc,
        "identity_preserved_prob": round(p_id, 3),
        "clean_sprite_prob": round(p_clean, 3),
        "anatomy_clean_prob": round(p_anat, 3),
        "raw_image": os.path.abspath(args.raw),
        "washed_image": os.path.abspath(args.washed),
    }
    if args.out:
        pathlib.Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(args.out).write_text(json.dumps(out_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Gate-Wash: {'PASS' if passed else 'REWASH'} ({verdict}) | score={sc:.2f}/5 | id={p_id:.2f} | clean={p_clean:.2f} | anat={p_anat:.2f}")
    return 0 if passed else 2


def _map_defects_to_flags(defects: list[dict[str, Any]], current_flags: dict[str, Any]) -> dict[str, Any]:
    """Translate detected VLX-Decide + deterministic defects into concrete run_live2d.ps1 / fix_psd_layers.py overrides."""
    rec: dict[str, Any] = {}
    codes = {d["defect"] for d in defects}

    # Only flip auto->on when `off`, because `auto` already runs the same detector unless force-overridden
    if "missing_footwear" in codes or "shoes_clipped_or_behind_socks" in codes:
        if current_flags.get("RecoverFootwear", "auto") == "off":
            rec["RecoverFootwear"] = "on"
    if "missing_headwear" in codes:
        if current_flags.get("RecoverHeadwear", "auto") == "off":
            rec["RecoverHeadwear"] = "on"
    if "white_box_artifact" in codes:
        if current_flags.get("RecoverHeadwear", "auto") != "off":
            rec["RecoverHeadwear"] = "off"
    if "neck_seam_cut" in codes:
        if current_flags.get("FixNeck", "auto") == "off":
            rec["FixNeck"] = "on"
    if "collar_overcarved" in codes:
        if current_flags.get("FixNeck", "auto") != "off":
            rec["FixNeck"] = "off"
    if "missing_mouth" in codes or "crooked_mouth" in codes:
        if current_flags.get("EnhanceMouth", "auto") != "on":
            rec["EnhanceMouth"] = "on"
    if "skirt_leg_clip" in codes or any(d["id"] == "skirt_legs" and float(d.get("fidelity_prob", 1.0)) < 0.50 for d in defects):
        cur_sk = current_flags.get("SplitSkirt", "auto")
        if cur_sk != "on":
            rec["SplitSkirt"] = "on"
    if "arm_over_chest" in codes:
        cur_arm = current_flags.get("NearArm", "auto")
        rec["NearArm"] = "none" if cur_arm != "none" else "l"
    if "chest_covers_near_arm" in codes:
        cur_arm = current_flags.get("NearArm", "auto")
        rec["NearArm"] = "l" if cur_arm != "l" else "r"
    if "corner_face_warp" in codes or "headwear_detached" in codes:
        if current_flags.get("GazeMode", "gentle") != "gentle":
            rec["GazeMode"] = "gentle"
        cur_hs = float(current_flags.get("HeadStrength", 0.55))
        if cur_hs > 0.45:
            rec["HeadStrength"] = round(max(0.42, cur_hs - 0.15), 2)
    return rec


def cmd_gate_live2d(args: argparse.Namespace) -> int:
    qa_dir = pathlib.Path(args.qa_dir).resolve()
    manifest_p = qa_dir / "crops" / "manifest.json"
    qa_report_p = qa_dir / "qa_report.json"
    if not manifest_p.exists():
        raise FileNotFoundError(f"Multi-zone crops manifest missing: {manifest_p}. Run qa_audit.py --dynamic first.")

    manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
    qa_report = json.loads(qa_report_p.read_text(encoding="utf-8")) if qa_report_p.exists() else {}
    current_flags: dict[str, Any] = {}
    if args.current_flags:
        if os.path.exists(args.current_flags):
            current_flags = json.loads(pathlib.Path(args.current_flags).read_text(encoding="utf-8-sig"))
        else:
            current_flags = json.loads(args.current_flags)

    # Build objective hints per zone from qa_report.json so VLX-Decide fuses pixel + visual evidence
    dims = qa_report.get("dimensions", {})
    dim1 = dims.get("1_fidelity", {})
    dim2_layers = {r["base_tag"]: r for r in dims.get("2_per_tag_quality", {}).get("layers", [])}
    dim3_issues = dims.get("3_z_order_occlusion", {}).get("issues", [])

    records = []
    zone_items = []
    for z in manifest.get("zones", []):
        zid = z["id"]
        spec = ZONE_SPECS.get(zid)
        if not spec:
            continue

        imgs = [encode_image_data_url(z["ref_path"]), encode_image_data_url(z["live_path"])]
        questions = {
            "fidelity_ok": {"type": "noul", "instructions": spec["fidelity_q"]},
            "no_artifact": {"type": "noul", "instructions": spec["artifact_q"]},
            "zone_score": {
                "type": "score",
                "instructions": f"Rate the Live2D visual quality & fidelity of this {z['label']} crop compared to Image 1 (1 to 5).",
                "criteria": [
                    "1-severe_missing_part_or_broken",
                    "2-obvious_defect_must_fix",
                    "3-acceptable_minor_flaw",
                    "4-clean_faithful_usable",
                    "5-studio_grade_match",
                ],
            },
            "defect_type": {
                "type": "choice",
                "instructions": "Select the PRIMARY structural defect visible in Image 2 compared to Image 1, or 'none' if clean.",
                "criteria": spec["defect_criteria"],
            },
        }
        zone_hints: dict[str, Any] = {
            "zone_id": zid,
            "zone_label": z["label"],
            "is_dynamic_pose": bool(z.get("dynamic", False)),
            "images_order": ["reference_washed_standing_art", "actual_live2d_output"],
            "overall_fg_coverage_pct": dim1.get("foreground_coverage_pct"),
            "overall_rgb_mae": dim1.get("fg_rgb_mae"),
        }
        if zid == "feet_footwear":
            zone_hints["footwear_layer_present"] = ("footwear" in dim2_layers)
        elif zid == "headwear_hair":
            zone_hints["headwear_layer_present"] = ("headwear" in dim2_layers)
        elif zid in ("torso_arms", "skirt_legs") and dim3_issues:
            zone_hints["z_order_warnings"] = dim3_issues

        records.append({"state": zone_hints, "images": imgs, "questions": questions})
        zone_items.append((z, spec))

    print(f"[vlx-decide] running 9-zone high-magnification Live2D audit ({len(records)} zones)...")
    responses = call_vlx_decide_batch(
        records,
        vlx_dir=args.vlx_dir,
        endpoint=args.endpoint,
        health_url=args.health_url,
        device=args.device,
        force_local=args.local,
    )

    zone_results = []
    detected_defects = []
    min_zone_score = float(args.min_zone_score)
    min_prob = float(args.min_prob)

    for (z, spec), res in zip(zone_items, responses):
        ans = res["answers"]
        p_fid = float(ans["fidelity_ok"]["noul"])
        p_clean = float(ans["no_artifact"]["noul"])
        sc = _score_1to5(ans["zone_score"])
        defect = ans["defect_type"]["choice"]
        defect_probs = ans["defect_type"].get("probabilities", {})
        defect_prob = float(defect_probs.get(defect, 0.0))

        # Calibrated pass bar:
        # - Fail if VLX-Decide flags a real defect with >= 0.50 confidence, OR fidelity/score falls below bar.
        # - If defect == 'none' with strong confidence (>= 0.65) and fidelity >= 0.72 and score >= 3.55,
        #   pass cleanly without false alarms from mild WebGL resampling texture softening.
        # - On face_angry, a thin straight angry pout line still scores high fidelity (>=0.85) with low eye_collapse;
        #   only treat face_angry missing_mouth as a real failure if fidelity < 0.85 or eye_collapse is flagged.
        strong_clean = (defect == "none") and (defect_prob >= 0.65) and (p_fid >= 0.72) and (sc >= 3.55)
        borderline_defect = (defect != "none") and (defect_prob < 0.50) and (p_fid >= 0.58) and (p_clean >= 0.60) and (sc >= 3.65)
        angry_thin_pout_ok = (
            z["id"] == "face_angry"
            and defect == "missing_mouth"
            and p_fid >= 0.85
            and float(defect_probs.get("eye_collapse", 0.0)) < 0.35
            and sc >= 3.50
        )
        zone_pass = strong_clean or borderline_defect or angry_thin_pout_ok or (
            (defect == "none") and (sc >= min_zone_score) and (p_fid >= min_prob) and (p_clean >= max(0.42, min_prob - 0.10))
        )
        row = {
            "id": z["id"],
            "label": z["label"],
            "zh": spec["zh"],
            "passed": zone_pass,
            "score_1to5": sc,
            "fidelity_prob": round(p_fid, 3),
            "no_artifact_prob": round(p_clean, 3),
            "defect": defect,
            "defect_prob": round(defect_prob, 3),
            "defect_probabilities": {k: round(float(v), 3) for k, v in defect_probs.items()},
            "pair_image": z["pair_path"],
        }
        zone_results.append(row)
        if not zone_pass:
            detected_defects.append(row)
        tag = "PASS" if zone_pass else "FAIL"
        print(f"  [{tag}] {z['id']:16s} | score={sc:.2f}/5 | fid={p_fid:.2f} | clean={p_clean:.2f} | defect={defect} ({defect_prob:.2f})")

    # Also fuse hard deterministic failures from qa_report.json (e.g. grayscale _depth.psd or missing core eyes)
    if dim1.get("is_grayscale_depth_suspect"):
        detected_defects.append({"id": "full_body", "zh": "全局色彩", "defect": "grayscale_or_color_fail", "defect_prob": 1.0, "score_1to5": 1.0})

    avg_score = round(sum(r["score_1to5"] for r in zone_results) / max(1, len(zone_results)), 2)
    rec_flags = _map_defects_to_flags(detected_defects, current_flags)

    if not detected_defects:
        overall = "SHIP"
    elif rec_flags:
        overall = "AUTO_FIX"
    else:
        overall = "MANUAL_REVIEW"

    out_obj = {
        "gate": "gate-live2d",
        "model": "VLX-Decide-1.0-2B",
        "verdict": overall,
        "passed": (overall == "SHIP"),
        "avg_score_1to5": avg_score,
        "zones_passed": sum(1 for r in zone_results if r["passed"]),
        "zones_total": len(zone_results),
        "thresholds": {"min_zone_score": min_zone_score, "min_prob": min_prob},
        "recommended_flags": rec_flags,
        "detected_defects": [
            {"zone": d["id"], "zh": d["zh"], "defect": d["defect"], "prob": d.get("defect_prob", 1.0), "score": d.get("score_1to5", 0.0)}
            for d in detected_defects
        ],
        "zoom_compare_sheet": manifest.get("sheet_path"),
        "zones": zone_results,
    }

    out_json = pathlib.Path(args.out) if args.out else (qa_dir / "qa_decide_report.json")
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(out_obj, ensure_ascii=False, indent=2), encoding="utf-8")

    # Render concise Markdown report
    md = [
        f"# VLX-Decide-1.0-2B 多部位细节决策质检报告 — `{overall}`",
        "",
        f"- **决策模型**：`VLX-Decide-1.0-2B`（9 部位 300% 局部对齐细比）",
        f"- **综合均分**：`{avg_score:.2f} / 5.0` · 通过分区 `{out_obj['zones_passed']}/{out_obj['zones_total']}`",
        f"- **8 部位细节拼图**：`{manifest.get('sheet_path')}`",
        "",
        "## 1. 逐部位细节比对评分（左：洗图立绘 vs 右：Live2D 实际渲染）",
        "",
        "| 部位 | 结论 | 细节得分 | 还原概率 | 无瑕疵概率 | 检出缺陷码 |",
        "| :--- | :---: | :---: | :---: | :---: | :--- |",
    ]
    for r in zone_results:
        st = "PASS" if r["passed"] else "**FAIL**"
        md.append(
            f"| {r['zh']} (`{r['id']}`) | {st} | {r['score_1to5']:.2f}/5 | {r['fidelity_prob']:.2f} | {r['no_artifact_prob']:.2f} | `{r['defect']}` ({r['defect_prob']:.2f}) |"
        )
    if rec_flags:
        md += [
            "",
            "## 2. 自动返修建议参数（可直接喂给 `run_live2d.ps1 -SkipDecomposition`）",
            "",
            "```json",
            json.dumps(rec_flags, ensure_ascii=False, indent=2),
            "```",
        ]
    md_path = out_json.with_suffix(".md")
    md_path.write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"\nVLX-Decide Verdict: {overall} | avg={avg_score:.2f}/5 | passed={out_obj['zones_passed']}/{out_obj['zones_total']} | rec_flags={rec_flags}")
    print(f"  Report MD   : {md_path}")
    print(f"  Report JSON : {out_json}")
    return 0 if overall == "SHIP" else 2


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vlx-dir", default=DEFAULT_VLX_DIR, help="Path to local VLX-Decide-1.0-2B directory")
    ap.add_argument("--endpoint", default=DEFAULT_ENDPOINT, help="Optional HTTP endpoint")
    ap.add_argument("--health-url", default=DEFAULT_HEALTH, help="Optional HTTP health URL")
    ap.add_argument("--device", default="cuda:0")
    ap.add_argument("--local", action="store_true", help="Force local .venv batch inference")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("gate-wash", help="Gate 1: Compare user raw upload vs washed full-body standing sprite")
    p1.add_argument("--raw", required=True, help="User's original uploaded image")
    p1.add_argument("--washed", required=True, help="Washed full-body standing sprite")
    p1.add_argument("--out", default=None, help="Output JSON path")

    p2 = sub.add_parser("gate-live2d", help="Gate 2+3: 9-zone high-magnification Reference vs Live2D audit")
    p2.add_argument("--qa-dir", required=True, help="QA output directory containing crops/manifest.json and qa_report.json")
    p2.add_argument("--out", default=None, help="Output JSON path (defaults to <qa-dir>/qa_decide_report.json)")
    p2.add_argument("--current-flags", default=None, help="JSON dict of current run_live2d.ps1 flags")
    p2.add_argument("--min-zone-score", type=float, default=3.35)
    p2.add_argument("--min-prob", type=float, default=0.52)

    args = ap.parse_args()
    if args.cmd == "gate-wash":
        return cmd_gate_wash(args)
    return cmd_gate_live2d(args)


if __name__ == "__main__":
    sys.exit(main())

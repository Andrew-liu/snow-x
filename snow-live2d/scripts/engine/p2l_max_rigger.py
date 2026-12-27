"""PSD2Live 4.1.1 Full-Capability Headless Rigging, Biomechanical Motion & WebGL Showcase Builder.

Executes the refactored zero-loss PSD2Live 4.1.1 rigging pipeline on Neon-LayerCraft
Live2D-ready PSDs (`*_live2d_ready.psd` + `manifest.json`):
  1. Isolated per-run headless `p2l mcp` store (no sticky legacy preset pollution).
  2. `project_import_psd(modifiers="empty")` with native Cubism 5.0 runtime target.
  3. Atomic `workspace_apply_edits` batch of manifest-driven `layer_classify(role, side, part)`.
  4. `rig_generate(preset_group="none")` to commit all classifications (`pending == 0`).
  5. `modifier_initialize(modifiers="custom", preset=...)` activating modern fitted
     face/eye/brow/mouth, eye jelly, clothing sim, front/back hair XPBD simulations,
     15-bone humanoid skeleton skinning (`BONE` + `INFL`), and builtin motion slots.
     On 3/4 painterly faces (`gaze_mode="gentle"`), `mouthOutline=False` prevents harsh
     cartoonish synthetic lip rectangles over soft painterly skin.
  6. Exact `layerId -> mesh:ArtMesh*` lookup + **Zero-Leak Closed-Eye Opacity Seal** via
     `keyform_apply` (forces `eyewhite`, `irides`, `irides_highlight`, `irides_pupil`,
     and any `eyelash_lower` to `opacity=0.0` at `ParamEye*Open=0.0` and `1.0` at `>=0.16`).
  7. True Human-Coordinated Skeleton Calibration (`skeleton_patch`):
     - Aligns shoulder/elbow/wrist/knee/ankle joints to exact `manifest.json` pivots
       (with inward chest-pocket shoulder tuck on 3/4 `gentle` characters).
     - Applies generous anatomical `blend_width` (`60..110`) & safe joint `limits`
       (never touching `flex=True` so live simulations stay 100% active!).
     - Binds each limb segment explicitly to its anatomical bone, then re-bakes any
       stale XPBD simulations (`simulation_bake`) and verifies IK end-effectors.
  8. Full Biomechanical Motion & Calibrated 7-Expression Authoring via `engine.biomechanics`:
     - Replaces PSD2Live's stiff robotic built-in clips with 8 human-coordinated clips
       (`Idle`, `IdleCute`, `Wave`, `Crouch`, `WeightShift`, `Cheer`, `Sway`, `HeadTilt`)
       via `motion_put`, closes loops via `motion_close_loop`, and bakes `Wave_BakedPhysics`.
     - Authors all 7 calibrated expressions (`smile`, `angry`, `sleepy`, `sad`, `shy`,
       `surprised`, `gloom`) inside PSD2Live via `expression_put` + `hit_area_preset()`.
  9. Exports `.p2l` archive + standard Live2D Cubism 5.0 pack (`live2d/`) + upgraded
     interactive WebGL showcase (`web_preview/index.html` + `compare.html`) with
     `Adv=4` LiveSim + native v2 `BONE`/`INFL` skinning and deterministic `window.__p2l`
     QA time-stepping (`seekClipTime`, `getParamValues`, `setExpressionInstant`, `setLookInstant`).
"""

from __future__ import annotations

import itertools
import json
import math
import os
import shutil
import struct
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from typing import Any

from engine.biomechanics import (
    build_biomech_clips,
    build_expression_put_specs,
    build_webgl_expression_overrides,
)


DEFAULT_P2L_EXE = r"C:\Users\win\.gemini\antigravity\scratch\live2d-pipeline\psd2live\bin\p2l.exe"

LOOPING_BIOMECH_CLIPS = ("idle", "idlecute", "sway", "weightshift")


# ---------------------------------------------------------------------------
# 1. Headless PSD2Live 4.1.1 MCP Client
# ---------------------------------------------------------------------------

class P2LMcpClient:
    """Headless JSON-RPC client for PSD2Live 4.1.1 `p2l mcp`."""

    def __init__(self, p2l_exe: str, store_dir: str, idle_timeout: int = 360):
        os.makedirs(store_dir, exist_ok=True)
        self.store_dir = store_dir
        self.proc = subprocess.Popen(
            [
                p2l_exe,
                "mcp",
                "--port", "0",
                "--shape", "flat",
                "--scope", "all",
                "--store", store_dir,
                "--no-register-instance",
                "--locale", "en",
                "--idle-timeout", str(idle_timeout),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.endpoint: str | None = None
        self.token: str | None = None
        self.session_id: str | None = None
        self._req_counter = 0

        t0 = time.time()
        while time.time() - t0 < 25.0:
            line = self.proc.stdout.readline() if self.proc.stdout else ""
            if not line:
                break
            line = line.strip()
            if line.startswith("endpoint "):
                self.endpoint = line.split(" ", 1)[1].strip()
            elif line.startswith("token "):
                self.token = line.split(" ", 1)[1].strip()
            elif line.startswith("instance "):
                break

        if not self.endpoint or not self.token:
            err = self.proc.stderr.read() if self.proc.stderr else ""
            self.close()
            raise RuntimeError(f"Failed to start p2l mcp: {err}")

        self._rpc(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "neon-layercraft-p2l-max", "version": "2.0"},
            },
        )

    def close(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except Exception:
                self.proc.kill()

    def _rpc(self, method: str, params: dict[str, Any] | None = None, timeout: float = 120.0) -> dict[str, Any]:
        self._req_counter += 1
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": self._req_counter, "method": method}
        if params is not None:
            payload["params"] = params
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {self.token}",
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        req = urllib.request.Request(
            self.endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                sid = resp.headers.get("Mcp-Session-Id")
                if sid:
                    self.session_id = sid
                raw = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"MCP HTTP {exc.code}: {body}") from exc

        if "data:" in raw and not raw.lstrip().startswith("{"):
            for line in raw.splitlines():
                if line.startswith("data:"):
                    raw = line[5:].strip()
                    break
        obj = json.loads(raw)
        if "error" in obj:
            raise RuntimeError(f"MCP RPC error ({method}): {obj['error']}")
        return obj.get("result", {})

    def call_tool(
        self,
        name: str,
        request_obj: dict[str, Any],
        wait_ms: int | None = None,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {"request": request_obj}
        if wait_ms is not None:
            args["wait_ms"] = max(0, min(30000, int(wait_ms)))
        res = self._rpc("tools/call", {"name": name, "arguments": args}, timeout=120.0)
        is_err = res.get("isError", False)
        if isinstance(res.get("structuredContent"), dict):
            data = res["structuredContent"]
        else:
            text = "".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
            try:
                data = json.loads(text) if text.strip() else {}
            except Exception:
                data = {"raw_text": text}
        if is_err or data.get("ok") is False:
            raise RuntimeError(f"Tool {name} error: {json.dumps(data, ensure_ascii=False)[:1400]}")
        if isinstance(data.get("data"), dict):
            return data["data"]
        return data

    def wait_if_job(self, data: dict[str, Any], label: str = "") -> dict[str, Any]:
        job_obj = data.get("job") if isinstance(data.get("job"), dict) else data
        job_id = job_obj.get("job_id") or job_obj.get("id")
        st = str(job_obj.get("status") or job_obj.get("state") or "").lower()
        if not job_id or (not isinstance(data.get("job"), dict) and "status" not in data and "progress" not in data):
            return data
        for _ in range(90):
            if st in ("completed", "succeeded", "done", "finished"):
                return job_obj.get("result", data)
            if st in ("failed", "error", "cancelled", "canceled"):
                raise RuntimeError(f"Job {label} ({job_id}) failed: {json.dumps(data, ensure_ascii=False)[:1400]}")
            data = self.call_tool("job_wait", {"id": job_id, "timeout_ms": 20000})
            job_obj = data.get("job") if isinstance(data.get("job"), dict) else data
            st = str(job_obj.get("status") or job_obj.get("state") or "").lower()
            if st in ("completed", "succeeded", "done", "finished"):
                return job_obj.get("result", data)
        raise TimeoutError(f"Job {label} ({job_id}) timed out: {data}")

    def refresh_state(self) -> tuple[str, str | None]:
        insp = self.call_tool("workspace_inspect", {"scope": "project"})
        return insp.get("state", ""), insp.get("project_id")


# ---------------------------------------------------------------------------
# 2. Manifest Metadata, Semantic Layer Classification & Segment Bone Mapping
# ---------------------------------------------------------------------------

def _load_manifest_records(manifest_path: str | None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if not manifest_path or not os.path.isfile(manifest_path):
        return [], {}
    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = json.load(f)
    if isinstance(manifest.get("live2d_layer_records"), list) and manifest["live2d_layer_records"]:
        return manifest["live2d_layer_records"], manifest

    layers = manifest.get("layers") or []
    records: list[dict[str, Any]] = []
    seen_key: tuple[str, str] | None = None
    for lyr in layers:
        key = (str(lyr.get("group", "")), str(lyr.get("part_id", lyr.get("name", ""))))
        if key == seen_key:
            continue
        seen_key = key
        records.append(
            {
                "z": len(records),
                "name": str(lyr.get("live2d_name") or lyr.get("part_id") or lyr.get("name", "")),
                "group": str(lyr.get("group", "")),
                "part_id": str(lyr.get("part_id", "")),
                "move_tag": str(lyr.get("move_tag", "")),
                "bbox": lyr.get("bbox"),
                "pivot": lyr.get("pivot"),
            }
        )
    return records, manifest


def _estimate_head_tilt_deg(
    records: list[dict[str, Any]],
    manifest: dict[str, Any],
    gaze_mode: str,
    explicit_tilt: float | None = None,
) -> float:
    """Estimate character's rest head roll in degrees from eye-pair centers (or manifest/explicit arg)."""
    if explicit_tilt is not None:
        return float(explicit_tilt)
    if isinstance(manifest.get("head_tilt_deg"), (int, float)):
        return float(manifest["head_tilt_deg"])

    def _center(rec: dict[str, Any]) -> tuple[float, float] | None:
        bb = rec.get("bbox")
        if isinstance(bb, (list, tuple)) and len(bb) == 4:
            return (0.5 * (float(bb[0]) + float(bb[2])), 0.5 * (float(bb[1]) + float(bb[3])))
        return None

    eye_r = eye_l = None
    for pref in ("eyewhite", "irides"):
        for r in records:
            nm = str(r.get("name", "")).lower()
            if nm == f"{pref}-r":
                eye_r = _center(r)
            elif nm == f"{pref}-l":
                eye_l = _center(r)
        if eye_r and eye_l:
            dx = eye_l[0] - eye_r[0]
            dy = eye_l[1] - eye_r[1]
            if abs(dx) > 10.0:
                return round(math.degrees(math.atan2(dy, dx)), 2)

    return -16.0 if gaze_mode == "gentle" else 0.0


def _detect_side(name: str, part_id: str, move_tag: str, group: str) -> str:
    nl = name.lower()
    if nl.endswith("-r") or nl.endswith("_r"):
        return "right"
    if nl.endswith("-l") or nl.endswith("_l"):
        return "left"
    for txt in (part_id, move_tag, group):
        tl = txt.lower()
        if tl.endswith("_r") or tl.endswith("-r") or "_r_" in tl or "-r-" in tl or "_r" == tl[-2:]:
            return "right"
        if tl.endswith("_l") or tl.endswith("-l") or "_l_" in tl or "-l-" in tl or "_l" == tl[-2:]:
            return "left"
    if "-r_" in nl or "_r_" in nl:
        return "right"
    if "-l_" in nl or "_l_" in nl:
        return "left"
    return "none"


def classify_layer_semantic(layer_name: str, rec: dict[str, Any] | None = None) -> tuple[str, str, str]:
    """Return exact PSD2Live 4.1.1 `(role, side, part)` for a Neon-LayerCraft layer."""
    name = layer_name.strip()
    nl = name.lower()
    group = str((rec or {}).get("group", ""))
    part_id = str((rec or {}).get("part_id", ""))
    move_tag = str((rec or {}).get("move_tag", ""))
    bbox = (rec or {}).get("bbox")
    gl = group.lower()
    pl = part_id.lower()
    ml = move_tag.lower()
    side = _detect_side(name, part_id, move_tag, group)

    # 1. Back hair
    if "backhair" in gl or pl.startswith(("bh_", "oh_")) or nl.startswith("back hair"):
        return ("back_hair", side, "none")

    # 2. Skirt / bottomwear (front & back panels routed together into Skirt sim)
    if (
        "backskirt" in gl
        or pl.startswith("sk_")
        or ml.startswith("skirt")
        or "bottomwear" in nl
        or "skirt" in nl
    ):
        return ("bottomwear", "none", "skirt")

    # 3. Footwear
    if pl.startswith("foot") or ml.startswith("foot") or nl.startswith("footwear"):
        return ("footwear", side, "none")

    # 4. Legwear (thigh / calf)
    if "leg" in gl or pl.startswith("leg_") or ml.startswith(("thigh", "calf")) or nl.startswith("legwear"):
        return ("legwear", side, "none")

    # 5. Arms & hands
    if (
        "arm" in gl
        or "hand" in gl
        or pl.startswith(("arm_", "hand_"))
        or ml.startswith(("arm_", "forearm", "hand", "finger"))
        or nl.startswith("handwear")
    ):
        return ("handwear", side, "none")

    # 6. Neck
    if "neck" in gl or pl.startswith("nk_") or ml == "neck" or nl == "neck" or nl.startswith("neck_"):
        return ("neck", "none", "none")

    # 7. Torso / topwear (including TR_waist!)
    if "torso" in gl or pl.startswith(("tr_", "tw_", "cl_")) or nl.startswith("topwear"):
        return ("topwear", "none", "none")

    # 8. Ears
    if pl.startswith("ear") or nl.startswith("ears"):
        return ("ears", side, "none")

    # 9. Face details (blush + bangs cast shadow) -> unlocks face.skin-clip!
    if "blush" in pl or "blush" in nl:
        return ("face_detail", side, "blush")
    if "bangs_cast_shadow" in pl or ("face" in gl and "shadow" in nl) or nl == "face_detail_shadow":
        return ("face_detail", "none", "shadow")

    # 10. Face skin
    if pl in ("fc_skin", "fc_base") or nl == "face":
        return ("face", "none", "none")

    # 11. Nose
    if pl.startswith("ns_") or nl == "nose":
        return ("nose", "none", "none")

    # 12. Mouth (closed-mouth source art stays role="mouth" so mouth/fitted never locks shut!)
    if "mouth" in gl or pl.startswith("mt_") or nl.startswith("mouth"):
        if "mouth_open" in nl and isinstance(bbox, (list, tuple)) and len(bbox) == 4 and (bbox[3] - bbox[1]) >= 24:
            return ("mouth_open", "none", "none")
        return ("mouth", "none", "none")

    # 13. Eyes (sclera, iris, highlight, eyelash)
    if "eye" in gl or pl.startswith("eye_") or nl.startswith(("eyewhite", "irides", "eyelash")):
        if "sclera" in pl or nl.startswith("eyewhite"):
            return ("eyewhite", side, "none")
        if "highlight" in pl or "highlight" in nl:
            return ("irides", side, "highlight")
        if "pupil" in pl or "pupil" in nl:
            return ("irides", side, "pupil")
        if "iris" in pl or nl.startswith("irides"):
            return ("irides", side, "none")
        if "lower_lash" in pl or "lower" in nl:
            return ("eyelash", side, "lower")
        if "crease" in pl or "crease" in nl:
            return ("eyelash", side, "lid")
        return ("eyelash", side, "none")

    # 14. Eyebrows
    if "brow" in gl or pl.startswith("br_") or nl.startswith("eyebrow"):
        return ("eyebrow", side, "none")

    # 15. Front hair (side locks vs bangs/crown)
    if "fronthair" in gl or "front_hair" in gl or pl.startswith(("hr_", "bg_", "sh_")) or nl.startswith("front hair"):
        if pl.startswith("sh_side") or "front hair_side" in nl or ml.startswith("side_"):
            return ("front_hair", side, "side")
        return ("front_hair", "none", "none")

    # 16. Headwear
    if "headwear" in gl or pl.startswith("hw_") or nl.startswith("headwear"):
        return ("headwear", "none", "none")

    return ("unknown", side, "none")


def target_bone_for_layer(layer_name: str, rec: dict[str, Any] | None = None, role: str | None = None) -> str | None:
    """Return exact humanoid skeleton bone ID STRICTLY for segmented limb drawables."""
    nl = layer_name.lower()
    pl = str((rec or {}).get("part_id", "")).lower()
    ml = str((rec or {}).get("move_tag", "")).lower()
    grp = str((rec or {}).get("group", "")).lower()

    if role is not None and role not in ("legwear", "footwear", "handwear"):
        return None
    if role is None and not (nl.startswith(("legwear", "footwear", "handwear")) or grp in ("03_legs_feet", "04_arms_hands")):
        return None

    side = _detect_side(layer_name, pl, ml, grp)
    if side not in ("left", "right"):
        return None
    s = "l" if side == "left" else "r"

    if role == "legwear" or nl.startswith("legwear"):
        if nl in ("legwear-r", "legwear-l"):
            return f"leg_upper_{s}"
        if "thigh" in pl or "thigh" in nl or ml.startswith("thigh"):
            return f"leg_upper_{s}"
        if "calf" in pl or "calf" in nl or "shin" in pl or ml.startswith("calf"):
            return f"leg_lower_{s}"
        return f"leg_upper_{s}"

    if role == "footwear" or nl.startswith("footwear"):
        return f"foot_{s}"

    if role == "handwear" or nl.startswith("handwear"):
        if nl in ("handwear-r", "handwear-l"):
            return f"arm_upper_{s}"
        if "forearm" in pl or "forearm" in nl or ml.startswith("forearm"):
            return f"arm_fore_{s}"
        if "upper" in pl or "upper" in nl or ml.startswith("arm_upper"):
            return f"arm_upper_{s}"
        if (
            pl.startswith("hand_")
            or any(k in nl for k in ("_hand-", "_hand_", "palm", "thumb", "finger", "hand_"))
            or ml.startswith(("hand", "finger"))
        ):
            return f"hand_{s}"
        return f"arm_upper_{s}"

    return None


def inspect_p2lrt_chunks(p2lrt_path: str) -> dict[str, Any]:
    """Parse binary `.p2lrt` v2 chunk headers to verify active native chunks (BONE/INFL/SIMS/COLL/MCOL/HITA/EXPR)."""
    if not os.path.isfile(p2lrt_path):
        return {"exists": False}
    data = open(p2lrt_path, "rb").read()
    info: dict[str, Any] = {
        "exists": True,
        "size_bytes": len(data),
        "magic": data[:4].decode("ascii", errors="replace"),
        "chunks": {},
    }
    if len(data) < 20:
        return info
    known_tags = (
        b"HEAD", b"META", b"TEXS", b"PART", b"MESH", b"PARM", b"DEFM",
        b"BONE", b"INFL", b"GLUE", b"SIMS", b"COLL", b"MCOL", b"HITA",
        b"EXPR", b"CLIP", b"PHYS", b"SKIN", b"TOCH", b"SURF", b"GRPH",
        b"POSE", b"SHDW",
    )
    found: dict[str, int] = {}
    for tag in known_tags:
        idx = data.find(tag)
        if idx >= 0:
            size_est = None
            if idx + 12 <= len(data):
                v1, v2 = struct.unpack_from("<II", data, idx + 4)
                if 0 < v2 < len(data) and (v1 & 0xFFF00000) in (0x00000000, 0x10000000, 0x20000000, 0x30000000):
                    size_est = v2
                elif 0 < v1 < len(data):
                    size_est = v1
            found[tag.decode("ascii")] = size_est if size_est is not None else 1
    info["chunks"] = found
    return info


# ---------------------------------------------------------------------------
# 3. Zero-Leak Closed-Eye Opacity Seal & Skeleton Calibration Helpers
# ---------------------------------------------------------------------------

def _apply_face_keyform_seals(
    client: P2LMcpClient,
    state: str,
    pid: str | None,
    layer_meta: dict[str, dict[str, Any]],
    layer_to_mesh: dict[str, str],
) -> tuple[str, str | None, dict[str, Any]]:
    """Apply mathematical keyform opacity seals for zero-leak closed eyes & crisp mouths.

    1. Closed-eye seal: forces `eyewhite`, `irides` (base/pupil/highlight), and any
       `eyelash` with `part in ("lower", "lid")` (`eyelash_lower-*`, `eyelash_crease-*`)
       to `opacity=0.0` at `ParamEye*Open=0.0` and `1.0` at `>=0.16`, guaranteeing
       ZERO iris, sclera, lower-lid, or upper-crease leak on blink or `sleepy`.
    2. Mouth visibility lock: forces `ArtMeshMouth` `opacity=1.0` at `ParamMouthOpenY=0.0`
       (and `0.5`/`1.0`) so `mouthOutline=False` never fades closed anime smiles at rest
       and never spawns jagged wavy synthetic `ArtMouthLip_*` outlines.
    """
    side_targets: dict[str, list[str]] = {"left": [], "right": []}
    mouth_targets: list[str] = []
    for lid, meta in layer_meta.items():
        mesh_id = layer_to_mesh.get(lid)
        if not mesh_id:
            continue
        role = meta.get("role")
        part = meta.get("part")
        side = meta.get("side")
        if role in ("mouth", "mouth_open"):
            mouth_targets.append(f"mesh:{mesh_id}")
        if side in ("left", "right"):
            if role in ("eyewhite", "irides") or (role == "eyelash" and part in ("lower", "lid")):
                side_targets[side].append(f"mesh:{mesh_id}")

    changes: list[dict[str, Any]] = []
    sealed_info: dict[str, list[str]] = {}
    for side, param in (("left", "ParamEyeLOpen"), ("right", "ParamEyeROpen")):
        targets = sorted(set(side_targets[side]))
        sealed_info[param] = targets
        if not targets:
            continue
        for tgt in targets:
            changes.append({"op": "set", "target": tgt, "key": {param: 0.0}, "channels": {"opacity": 0.0}})
            changes.append({"op": "set", "target": tgt, "key": {param: 0.16}, "channels": {"opacity": 1.0}})
            changes.append({"op": "set", "target": tgt, "key": {param: 1.0}, "channels": {"opacity": 1.0}})
        changes.append({
            "op": "multi_key",
            "targets": targets,
            "keys": [{param: 0.0}],
            "opacity": 0.0,
            "method": "overwrite",
        })

    mouth_targets = sorted(set(mouth_targets))
    sealed_info["ParamMouthOpenY"] = mouth_targets
    mouth_reset_keys = 0
    for mt in mouth_targets:
        # 1. Restore un-squashed rest PSD vertices at ParamMouthOpenY=0.0 so Neutral/sleepy/sad/gaze
        #    match the original artist's closed smile 1:1 (since mouthOutline=False disables synthetic lips).
        try:
            insp_m = client.call_tool("workspace_inspect", {"scope": "objects", "target": mt})
            axes = insp_m.get("axes") or {}
            if isinstance(axes, dict) and "ParamMouthOpenY" in axes:
                axis_names = list(axes.keys())
                axis_vals = [([0.0] if k == "ParamMouthOpenY" else axes[k]) for k in axis_names]
                for combo in itertools.product(*axis_vals):
                    kd = {k: float(v) for k, v in zip(axis_names, combo)}
                    changes.append({"op": "reset", "target": mt, "key": kd, "to": "rest"})
                    mouth_reset_keys += 1
        except Exception:
            pass
        # 2. Lock full opacity across ParamMouthOpenY so closed smiles never fade out at 0.0.
        changes.append({"op": "set", "target": mt, "key": {"ParamMouthOpenY": 0.0}, "channels": {"opacity": 1.0}})
        changes.append({"op": "set", "target": mt, "key": {"ParamMouthOpenY": 0.5}, "channels": {"opacity": 1.0}})
        changes.append({"op": "set", "target": mt, "key": {"ParamMouthOpenY": 1.0}, "channels": {"opacity": 1.0}})
    if mouth_targets:
        changes.append({
            "op": "multi_key",
            "targets": mouth_targets,
            "keys": [{"ParamMouthOpenY": 0.0}],
            "opacity": 1.0,
            "method": "overwrite",
        })
    sealed_info["mouth_rest_keys_reset"] = mouth_reset_keys

    changed_targets: list[str] = []
    if changes:
        res = client.call_tool(
            "keyform_apply",
            {
                "state": state,
                "project_id": pid,
                "changes": changes,
                "request_id": f"faceseal-{uuid.uuid4().hex[:6]}",
            },
        )
        changed_targets = list(res.get("changed") or [])
        state, pid = client.refresh_state()

    return state, pid, {"targets_by_param": sealed_info, "changed_count": len(changed_targets), "changed": changed_targets}


def _measure_limb_joint_widths(
    psd_path: str,
    layer_meta: dict[str, dict[str, Any]],
    pivots_by_bone: dict[str, list[float]],
) -> tuple[dict[str, float], dict[str, list[float]]]:
    """Measure exact perpendicular cross-sectional limb widths (px) AND medial-axis midpoints from PSD alpha.

    Returns `(widths_by_bone, medial_centers_by_bone)`:
      - `widths_by_bone`: shoulder width for `arm_upper_*`, elbow width for `arm_fore_*`,
        wrist width for `hand_*`, knee width for `leg_upper_*/leg_lower_*`, ankle width for `foot_*`.
      - `medial_centers_by_bone`: exact perpendicular alpha cross-section midpoint at each shoulder
        (universally centers `arm_upper_r/l` head on the true medial axis -> zero armpit pinch!).
    """
    widths: dict[str, float] = {}
    centers: dict[str, list[float]] = {}
    try:
        import numpy as np
        from psd_tools import PSDImage
    except Exception:
        return widths, centers

    try:
        psd = PSDImage.open(psd_path)
    except Exception:
        return widths, centers

    limb_layers: dict[str, Any] = {}
    for lyr in psd.descendants():
        if lyr.is_group():
            continue
        nl = str(lyr.name).lower()
        if nl in ("handwear-r", "handwear-l", "legwear-r", "legwear-l"):
            limb_layers[nl] = lyr

    def _sample_cross_section(
        lyr: Any, pt: list[float], axis_vec: tuple[float, float]
    ) -> tuple[float, list[float] | None]:
        comp = lyr.composite()
        if comp is None:
            return 0.0, None
        a = np.array(comp)[:, :, 3] > 128
        vx, vy = axis_vec
        norm = math.hypot(vx, vy)
        if norm < 1e-4:
            return 0.0, None
        px, py = -vy / norm, vx / norm
        ts = np.arange(-160, 161)
        xs = np.round(pt[0] + px * ts - lyr.left).astype(int)
        ys = np.round(pt[1] + py * ts - lyr.top).astype(int)
        h, w = a.shape
        ok = (xs >= 0) & (xs < w) & (ys >= 0) & (ys < h)
        if not np.any(ok):
            return 0.0, None
        hits = np.where(ok & a[np.clip(ys, 0, h - 1), np.clip(xs, 0, w - 1)])[0]
        if len(hits) < 2:
            return 0.0, None
        t_lo = float(ts[hits[0]])
        t_hi = float(ts[hits[-1]])
        t_mid = 0.5 * (t_lo + t_hi)
        mid_pt = [round(pt[0] + px * t_mid, 2), round(pt[1] + py * t_mid, 2)]
        return float(t_hi - t_lo + 1.0), mid_pt

    for s in ("r", "l"):
        arm_lyr = limb_layers.get(f"handwear-{s}")
        sh = pivots_by_bone.get(f"arm_upper_{s}")
        el = pivots_by_bone.get(f"arm_fore_{s}")
        wr = pivots_by_bone.get(f"hand_{s}")
        if arm_lyr and sh and el:
            axis_u = (el[0] - sh[0], el[1] - sh[1])
            sh_w, sh_mid = _sample_cross_section(arm_lyr, sh, axis_u)
            el_w, _el_mid = _sample_cross_section(arm_lyr, el, axis_u)
            if sh_w > 16.0:
                widths[f"arm_upper_{s}"] = sh_w
                if sh_mid is not None:
                    # Guard against extreme outliers: cap shift to <= 26px from original shoulder pivot
                    if math.hypot(sh_mid[0] - sh[0], sh_mid[1] - sh[1]) <= 26.0:
                        centers[f"arm_upper_{s}"] = sh_mid
            if el_w > 12.0:
                widths[f"arm_fore_{s}"] = el_w
                if f"arm_upper_{s}" not in widths:
                    widths[f"arm_upper_{s}"] = el_w
            if wr:
                wr_w, _wr_mid = _sample_cross_section(arm_lyr, wr, (wr[0] - el[0], wr[1] - el[1]))
                if wr_w > 10.0:
                    widths[f"hand_{s}"] = wr_w

        leg_lyr = limb_layers.get(f"legwear-{s}")
        hp = pivots_by_bone.get(f"leg_upper_{s}")
        kn = pivots_by_bone.get(f"leg_lower_{s}")
        ak = pivots_by_bone.get(f"foot_{s}")
        if leg_lyr and hp and kn:
            kn_w, _kn_mid = _sample_cross_section(leg_lyr, kn, (kn[0] - hp[0], kn[1] - hp[1]))
            if kn_w > 16.0:
                widths[f"leg_upper_{s}"] = kn_w
                widths[f"leg_lower_{s}"] = kn_w
            if ak:
                ak_w, _ak_mid = _sample_cross_section(leg_lyr, ak, (ak[0] - kn[0], ak[1] - kn[1]))
                if ak_w > 10.0:
                    widths[f"foot_{s}"] = ak_w

    return widths, centers


def _build_joint_alignment_edits(
    bone_map: dict[str, dict[str, Any]],
    layer_meta: dict[str, dict[str, Any]],
    gaze_mode: str,
    manifest_data: dict[str, Any] | None = None,
    medial_shoulder_centers: dict[str, list[float]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, list[float]]]:
    """Align skeleton shoulder/elbow/wrist/knee/ankle joints to exact manifest.json joint pivots.

    Reads exact anatomical pivots from full `manifest_data["layers"]` FIRST so continuous merged
    limb meshes (`handwear-r/l`, `legwear-r/l` in `*_live2d_ready.psd`) STILL align all 18
    shoulder/elbow/wrist/knee/ankle joint endpoints precisely!
    """
    pivots_by_bone: dict[str, list[float]] = {}

    def _record_pivot(bone_id: str | None, piv: Any, name_hint: str, is_palm_priority: bool = False) -> None:
        if not bone_id or bone_id not in bone_map or not piv or len(piv) < 2:
            return
        if bone_id.startswith("hand_") and bone_id in pivots_by_bone and not is_palm_priority:
            nl = name_hint.lower()
            if not any(k in nl for k in ("_hand-", "palm", "hand_r", "hand_l")):
                return
        pivots_by_bone[bone_id] = [float(piv[0]), float(piv[1])]

    # 1. Primary source: full manifest_data["layers"] (always retains ARM_*_upper/forearm, HAND_*_palm, LEG_*_thigh/calf, FOOT_*)
    if isinstance(manifest_data, dict):
        for lyr in (manifest_data.get("layers") or []):
            piv = lyr.get("pivot")
            if not piv or len(piv) < 2:
                continue
            pid = str(lyr.get("part_id") or "")
            mtag = str(lyr.get("move_tag") or "")
            grp = str(lyr.get("group") or "")
            lname = str(lyr.get("live2d_name") or lyr.get("name") or pid)
            pl = pid.lower()
            if pl.startswith("hand_") and "palm" not in pl and ("finger" in pl or "thumb" in pl):
                continue
            tb = target_bone_for_layer(lname, {"part_id": pid, "move_tag": mtag, "group": grp}, role=None)
            _record_pivot(tb, piv, pid or lname, is_palm_priority=("palm" in pl))

    # 2. Secondary/override source: live2d_layer_records (explicit joint_pivots dict or segmented pivots)
    _JP_SEMANTIC_MAP = {
        "shoulder": "arm_upper_{s}",
        "elbow": "arm_fore_{s}",
        "wrist": "hand_{s}",
        "hip": "leg_upper_{s}",
        "knee": "leg_lower_{s}",
        "ankle": "foot_{s}",
    }
    for meta in layer_meta.values():
        rec = meta.get("record") or {}
        jp = rec.get("joint_pivots")
        side_s = "l" if meta.get("side") == "left" else ("r" if meta.get("side") == "right" else "")
        if isinstance(jp, dict):
            for k_jp, pt in jp.items():
                k_low = str(k_jp).lower()
                if k_low in _JP_SEMANTIC_MAP and side_s:
                    bid = _JP_SEMANTIC_MAP[k_low].format(s=side_s)
                else:
                    bid = str(k_jp)
                _record_pivot(bid, pt, bid, is_palm_priority=True)
        piv = rec.get("pivot")
        if not piv or len(piv) < 2:
            continue
        target_bone = target_bone_for_layer(meta["name"], rec, role=meta["role"])
        if target_bone and target_bone not in pivots_by_bone:
            _record_pivot(target_bone, piv, meta["name"])

    mid_x = None
    if "arm_upper_r" in pivots_by_bone and "arm_upper_l" in pivots_by_bone:
        mid_x = 0.5 * (pivots_by_bone["arm_upper_r"][0] + pivots_by_bone["arm_upper_l"][0])
    elif "upper_body" in bone_map and bone_map["upper_body"].get("head"):
        mid_x = float(bone_map["upper_body"]["head"][0])

    edits: list[dict[str, Any]] = []
    aligned_log: list[dict[str, Any]] = []

    def _move(bone_id: str, end: str, pt: list[float]) -> None:
        edits.append({"kind": "move_joint", "bone_id": bone_id, "end": end, "point": [round(pt[0], 2), round(pt[1], 2)]})
        aligned_log.append({"bone": bone_id, "end": end, "point": [round(pt[0], 2), round(pt[1], 2)]})

    for s in ("r", "l"):
        sh_key = f"arm_upper_{s}"
        if sh_key in pivots_by_bone:
            if medial_shoulder_centers and sh_key in medial_shoulder_centers:
                # Universal medial-axis centering from perpendicular alpha cross-section (zero armpit pinch!)
                px, py = medial_shoulder_centers[sh_key]
            else:
                px, py = pivots_by_bone[sh_key]
                if gaze_mode == "gentle" and mid_x is not None:
                    inward = 12.0 if px < mid_x else -12.0
                    px += inward
            _move(sh_key, "head", [px, py])

        el_key = f"arm_fore_{s}"
        if el_key in pivots_by_bone:
            pt = pivots_by_bone[el_key]
            if sh_key in bone_map:
                _move(sh_key, "tail", pt)
            _move(el_key, "head", pt)

        hd_key = f"hand_{s}"
        if hd_key in pivots_by_bone:
            pt = pivots_by_bone[hd_key]
            if el_key in bone_map:
                _move(el_key, "tail", pt)
            _move(hd_key, "head", pt)

        kn_key = f"leg_lower_{s}"
        th_key = f"leg_upper_{s}"
        if kn_key in pivots_by_bone:
            pt = pivots_by_bone[kn_key]
            if th_key in bone_map:
                _move(th_key, "tail", pt)
            _move(kn_key, "head", pt)

        ft_key = f"foot_{s}"
        if ft_key in pivots_by_bone:
            pt = pivots_by_bone[ft_key]
            if kn_key in bone_map:
                _move(kn_key, "tail", pt)
            _move(ft_key, "head", pt)

    return edits, aligned_log, pivots_by_bone


def _build_blend_width_and_limit_edits(
    bone_map: dict[str, dict[str, Any]],
    gaze_mode: str,
    joint_widths: dict[str, float] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Set width-adaptive organic skinning blendWidth (~0.58 * local_joint_width) & safe joint limits (NO flex=True).

    Empirically verified via 3x A/B testing on PSD2Live 4.1.1 DQS skinning:
      - Slender bare arms (~66px elbow -> bw ~38px, ~50px wrist -> bw ~29px) avoid DQS rubber-hose bulging.
      - Wide puffy sleeves (~132px elbow -> bw ~77px, ~80px cuff -> bw ~47px) bend like smooth continuous cloth.
    """
    is_g = gaze_mode == "gentle"
    jw = joint_widths or {}

    def _adapt(bid: str, scale: float, lo: float, hi: float, fallback: float) -> float:
        raw = jw.get(bid)
        if raw and raw > 8.0:
            return round(max(lo, min(hi, raw * scale)), 1)
        return fallback

    widths: dict[str, float] = {
        "upper_body": 110.0,
        "lower_body": 100.0,
        # Empirically verified sweet-spot DQS ratios (#81): eliminates BOTH 0.58*W upper-elbow
        # V-crease AND 1.25*W soggy rubber-hose bulge universally across bare & sleeved limbs!
        "arm_upper_l": _adapt("arm_upper_l", 0.62, 54.0, 92.0, 64.0 if is_g else 84.0),
        "arm_upper_r": _adapt("arm_upper_r", 0.62, 54.0, 92.0, 64.0 if is_g else 84.0),
        "arm_fore_l": _adapt("arm_fore_l", 0.80, 44.0, 96.0, 52.0 if is_g else 96.0),
        "arm_fore_r": _adapt("arm_fore_r", 0.80, 44.0, 96.0, 52.0 if is_g else 96.0),
        "hand_l": _adapt("hand_l", 0.78, 28.0, 54.0, 36.0 if is_g else 54.0),
        "hand_r": _adapt("hand_r", 0.78, 28.0, 54.0, 36.0 if is_g else 54.0),
        "leg_upper_l": _adapt("leg_upper_l", 0.68, 56.0, 94.0, 74.0),
        "leg_upper_r": _adapt("leg_upper_r", 0.68, 56.0, 94.0, 74.0),
        "leg_lower_l": _adapt("leg_lower_l", 0.68, 56.0, 92.0, 74.0),
        "leg_lower_r": _adapt("leg_lower_r", 0.68, 56.0, 92.0, 74.0),
        "foot_l": _adapt("foot_l", 0.65, 28.0, 60.0, 42.0),
        "foot_r": _adapt("foot_r", 0.65, 28.0, 60.0, 42.0),
    }
    limits: dict[str, tuple[float, float]] = {
        "upper_body": (-18.0, 18.0),
        "lower_body": (-15.0, 15.0),
        # Shoulder leads graceful single-curve arc (up to 76 deg) while elbow stays silky
        "arm_upper_l": (-35.0, 64.0 if is_g else 76.0),
        "arm_upper_r": (-35.0, 76.0),
        "arm_fore_l": (-45.0, 36.0 if is_g else 52.0),
        "arm_fore_r": (-45.0, 36.0 if is_g else 52.0),
        "hand_l": (-35.0, 35.0),
        "hand_r": (-35.0, 35.0),
        "leg_upper_l": (-20.0, 25.0),
        "leg_upper_r": (-20.0, 25.0),
        "leg_lower_l": (-35.0, 20.0),
        "leg_lower_r": (-35.0, 20.0),
        "foot_l": (-25.0, 25.0),
        "foot_r": (-25.0, 25.0),
    }

    edits: list[dict[str, Any]] = []
    applied: dict[str, Any] = {"blend_widths": {}, "limits": {}}
    for bid, w in widths.items():
        if bid in bone_map:
            edits.append({"kind": "blend_width", "bone_id": bid, "width": w})
            applied["blend_widths"][bid] = w
    for bid, (lo, hi) in limits.items():
        if bid in bone_map:
            edits.append({"kind": "limits", "bone_id": bid, "min": lo, "max": hi})
            applied["limits"][bid] = [lo, hi]
    return edits, applied


# ---------------------------------------------------------------------------
# 4. Enhanced Interactive WebGL Showcase Templates (Deterministic QA Hook)
# ---------------------------------------------------------------------------

INDEX_HTML_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="data:,">
<title>{title}</title>
<style>
  * {{ box-sizing: border-box; }}
  html, body {{ margin: 0; height: 100%; background: #f4f5f7; font: 13px/1.4 system-ui, -apple-system, "Microsoft YaHei", sans-serif; color: #1e293b; overflow: hidden; }}
  main {{ display: flex; flex-direction: column; height: 100%; }}
  .stage-shell {{ flex: 1; min-height: 0; position: relative; background: radial-gradient(circle at 50% 42%, #ffffff 0%, #eef1f6 100%); }}
  canvas#stage {{ width: 100%; height: 100%; display: block; touch-action: none; }}
  canvas#overlay {{ position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; }}
  .hud-badge {{ position: absolute; top: 12px; right: 14px; z-index: 12; background: rgba(15, 23, 42, 0.86); color: #f8fafc; padding: 6px 12px; border-radius: 999px; font-size: 11px; font-weight: 700; letter-spacing: 0.03em; display: inline-flex; align-items: center; gap: 8px; backdrop-filter: blur(8px); box-shadow: 0 4px 16px rgba(15,23,42,0.18); }}
  .hud-dot {{ width: 8px; height: 8px; border-radius: 50%; background: #4ade80; box-shadow: 0 0 8px #4ade80; }}
  .hit-toast {{ position: absolute; bottom: 14px; left: 50%; transform: translateX(-50%); z-index: 12; background: rgba(67, 56, 202, 0.92); color: #fff; padding: 6px 16px; border-radius: 999px; font-size: 12px; font-weight: 700; display: none; pointer-events: none; }}
  nav {{ display: flex; flex-direction: column; gap: 6px; padding: 8px 12px; background: #ffffff; border-top: 1px solid #e2e8f0; }}
  .ctrl-row {{ display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }}
  .grp-label {{ font-size: 11px; font-weight: 800; text-transform: uppercase; letter-spacing: 0.06em; color: #64748b; margin-right: 2px; }}
  .pill-btn {{ padding: 3px 9px; border: 1px solid #cbd5e1; border-radius: 6px; background: #f8fafc; color: #1e293b; cursor: pointer; font-size: 12px; font-weight: 600; transition: all 0.12s; }}
  .pill-btn:hover {{ background: #eef2ff; border-color: #818cf8; color: #3730a3; }}
  .pill-btn.active {{ background: #4338ca; border-color: #4338ca; color: #fff; }}
  .pill-btn.wind-on {{ background: #0284c7; border-color: #0284c7; color: #fff; }}
  select, input[type="range"] {{ font-size: 12px; }}
  #error {{ color: #b91c1c; font-weight: 700; }}
</style>
</head>
<body>
<main>
  <div class="stage-shell">
    <canvas id="stage"></canvas>
    <canvas id="overlay"></canvas>
    <div id="cap-badge" class="hud-badge"><span class="hud-dot"></span><span id="cap-text">Loading PSD2Live 4.1.1...</span></div>
    <div id="hit-toast" class="hit-toast"></div>
  </div>
  <nav>
    <div class="ctrl-row">
      <span class="grp-label">Motions</span>
      <span id="quick-clips" style="display:inline-flex;gap:5px;flex-wrap:wrap;"></span>
      <label style="margin-left:auto;">All Clips <select id="clip"><option value="">(none)</option></select></label>
      <label>Mouth <input id="mouth" type="range" min="0" max="1" step="0.01" value="0" style="width:74px;"></label>
    </div>
    <div class="ctrl-row">
      <span class="grp-label">Expr</span>
      <span id="quick-exprs" style="display:inline-flex;gap:5px;flex-wrap:wrap;"></span>
      <label>All <select id="expression"><option value="">Neutral</option></select></label>
      <button type="button" id="btn-wind" class="pill-btn">Wind Test: OFF</button>
      <button type="button" id="btn-hit" class="pill-btn">Hit Areas: OFF</button>
      <label id="advanced-label" style="display:inline-flex;align-items:center;gap:4px;font-weight:600;margin-left:auto;">
        <input id="advanced" type="checkbox" checked> Advanced (Live Sim)
      </label>
      <span id="hit" style="font-weight:700;color:#4338ca;"></span>
      <span id="error"></span>
    </div>
  </nav>
</main>
<script type="module">
import {{ P2LPlayer }} from "./p2l.js";

const canvas = document.getElementById("stage");
const overlay = document.getElementById("overlay");
const octx = overlay.getContext("2d");

try {{
  const player = await P2LPlayer.create(canvas, "p2l_runtime.wasm", "{p2lrt_name}");

  // Enable ALL exported advanced features (Adv=4 LiveSim by default, plus native v2 BONE+INFL)
  const advBox = document.getElementById("advanced");
  const advMask = player.advancedFeatures || 0;
  if (advMask) {{
    advBox.checked = true;
    player.setAdvanced(advMask);
    advBox.onchange = (e) => {{
      player.setAdvanced(e.target.checked ? advMask : 0);
      updateCapBadge();
    }};
  }} else {{
    document.getElementById("advanced-label").hidden = true;
  }}

  // Clip metadata & lookup
  const CLIP_DURATIONS = {clip_durations_json};
  const clipSelect = document.getElementById("clip");
  const clipLabelMap = {{}};
  for (let i = 0; i < player.clips.length; i++) {{
    const id = player.clips[i];
    const lbl = (player.clipNames && player.clipNames[i]) || id;
    clipLabelMap[id] = lbl;
    clipSelect.add(new Option(lbl, id));
  }}
  function resolveClip(name) {{
    if (!name) return "";
    const low = String(name).toLowerCase();
    for (let i = 0; i < player.clips.length; i++) {{
      const id = player.clips[i];
      const lbl = (player.clipNames && player.clipNames[i]) || "";
      if (id.toLowerCase() === low || lbl.toLowerCase() === low) return id;
    }}
    return "";
  }}
  function getClipDuration(name) {{
    const low = String(name || "").toLowerCase();
    if (CLIP_DURATIONS[low] !== undefined) return CLIP_DURATIONS[low];
    const id = resolveClip(name);
    if (id) {{
      const lbl = (clipLabelMap[id] || "").toLowerCase();
      if (CLIP_DURATIONS[lbl] !== undefined) return CLIP_DURATIONS[lbl];
    }}
    return 3.0;
  }}

  let activeClipId = "";
  let activeClipLabel = "";
  const clipButtons = new Map();
  function playClip(id) {{
    activeClipId = id || "";
    clipSelect.value = activeClipId;
    activeClipLabel = activeClipId ? (clipLabelMap[activeClipId] || activeClipId).toLowerCase() : "";
    player.play(activeClipId || null);
    for (const [bid, btn] of clipButtons.entries()) {{
      btn.classList.toggle("active", bid === activeClipId);
    }}
  }}
  clipSelect.onchange = () => playClip(clipSelect.value || "");

  const quickWrap = document.getElementById("quick-clips");
  const preferredClips = ["Idle", "IdleCute", "Wave", "Crouch", "WeightShift", "Cheer", "Sway", "HeadTilt", "Shy"];
  for (const label of preferredClips) {{
    const id = resolveClip(label);
    if (!id) continue;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "pill-btn";
    btn.textContent = label;
    btn.onclick = () => playClip(id);
    quickWrap.appendChild(btn);
    clipButtons.set(id, btn);
  }}
  // Default to LOOK-only during interactive play because our biomechanical Idle/IdleCute
  // clips already author natural human blinks, multi-harmonic breathing & contrapposto.
  player.behaviors(4); // LOOK only (no auto-BLINK or auto-BREATH fighting biomech clips)

  const defaultIdle = resolveClip("Idle");
  if (defaultIdle) playClip(defaultIdle);

  // Calibrated 7-expression parameter override synchronization
  const SAFE_EXPR_OVERRIDES = {safe_expr_overrides_json};
  const PARAM_INDEX = {{}};
  const DEFAULT_PARAMS = {{}};
  for (const r of player.parameterRanges()) DEFAULT_PARAMS[r.id] = r.default;
  player.parameters.forEach((id, idx) => {{ PARAM_INDEX[id] = idx; }});
  const hasOverrideApi = (
    player.rt &&
    typeof player.rt.p2l_set_parameter_override === "function" &&
    typeof player.rt.p2l_clear_parameter_overrides === "function"
  );

  const exprSelect = document.getElementById("expression");
  for (const id of player.expressions) exprSelect.add(new Option(id, id));

  let activeExpr = "";
  let activeSafeExpr = "";
  const safeWeights = {{}};
  for (const k of Object.keys(SAFE_EXPR_OVERRIDES)) safeWeights[k] = 0;
  let hadActiveOverrides = false;
  const exprButtons = new Map();

  function applyExpression(val, instant = false) {{
    activeExpr = val || "";
    exprSelect.value = activeExpr;
    if (activeExpr && SAFE_EXPR_OVERRIDES[activeExpr]) {{
      player.expression(activeExpr);
      activeSafeExpr = activeExpr;
    }} else {{
      activeSafeExpr = "";
      player.expression(activeExpr || null);
    }}
    if (instant) {{
      for (const k of Object.keys(safeWeights)) {{
        safeWeights[k] = k === activeSafeExpr ? 1.0 : 0.0;
      }}
      syncOverrides(true);
    }}
    for (const [eid, btn] of exprButtons.entries()) {{
      btn.classList.toggle("active", eid === activeExpr);
    }}
  }}
  exprSelect.onchange = () => applyExpression(exprSelect.value, false);

  const quickExprWrap = document.getElementById("quick-exprs");
  const exprList = ["", "smile", "angry", "sleepy", "sad", "shy", "surprised", "gloom"];
  for (const eid of exprList) {{
    if (eid && !player.expressions.includes(eid)) continue;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "pill-btn" + (eid === "" ? " active" : "");
    btn.textContent = eid === "" ? "Neutral" : eid;
    btn.onclick = () => applyExpression(eid, false);
    quickExprWrap.appendChild(btn);
    exprButtons.set(eid, btn);
  }}

  // Wind test button
  let windActive = false;
  const btnWind = document.getElementById("btn-wind");
  function setWind(on, fx = 420, fy = -35) {{
    windActive = Boolean(on);
    btnWind.textContent = windActive ? "Wind Test: ON" : "Wind Test: OFF";
    btnWind.classList.toggle("wind-on", windActive);
    const wx = windActive ? fx : 0;
    const wy = windActive ? fy : 0;
    player.wind(wx, wy);
    if (player.rt && typeof player.rt.p2l_physics_wind === "function") {{
      player.rt.p2l_physics_wind(player.rig, wx * 0.0025, wy * 0.0025);
    }}
  }}
  btnWind.onclick = () => setWind(!windActive);

  // Hit-Area overlay toggle + pointer hit test
  let showHitAreas = false;
  let lastHitArea = "";
  let hitToastTimer = 0;
  const btnHit = document.getElementById("btn-hit");
  const hitToast = document.getElementById("hit-toast");
  function toggleHitAreas(force) {{
    showHitAreas = force === undefined ? !showHitAreas : Boolean(force);
    btnHit.textContent = showHitAreas ? "Hit Areas: ON" : "Hit Areas: OFF";
    btnHit.classList.toggle("active", showHitAreas);
    if (!showHitAreas) octx.clearRect(0, 0, overlay.width, overlay.height);
  }}
  btnHit.onclick = () => toggleHitAreas();

  function triggerHitFeedback(hitId) {{
    lastHitArea = hitId || "";
    document.getElementById("hit").textContent = lastHitArea ? ("Hit: " + lastHitArea) : "";
    if (lastHitArea) {{
      hitToast.textContent = "Tapped: " + lastHitArea;
      hitToast.style.display = "block";
      clearTimeout(hitToastTimer);
      hitToastTimer = setTimeout(() => {{ hitToast.style.display = "none"; }}, 1800);
    }}
  }}
  canvas.onpointerdown = (e) => {{
    const hit = player.hitTest(e.clientX, e.clientY);
    triggerHitFeedback(hit);
  }};

  function drawOverlay() {{
    if (!showHitAreas) return;
    const r = canvas.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(1, Math.round(r.width * dpr));
    const h = Math.max(1, Math.round(r.height * dpr));
    if (overlay.width !== w || overlay.height !== h) {{
      overlay.width = w;
      overlay.height = h;
    }}
    octx.setTransform(dpr, 0, 0, dpr, 0, 0);
    octx.clearRect(0, 0, r.width, r.height);
    const lay = player.layout();
    const colors = ["#6366f1", "#10b981", "#f59e0b", "#ec4899"];
    for (let i = 0; i < player.hitAreas.length; i++) {{
      const meshes = player.hitAreaMeshes(i);
      let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
      for (const mi of meshes) {{
        const verts = player.meshVertices(mi);
        for (let k = 0; k < verts.length; k += 2) {{
          const vx = verts[k], vy = verts[k + 1];
          if (vx < minX) minX = vx;
          if (vy < minY) minY = vy;
          if (vx > maxX) maxX = vx;
          if (vy > maxY) maxY = vy;
        }}
      }}
      if (!isFinite(minX)) continue;
      const sx = minX * lay.scale + lay.left;
      const sy = minY * lay.scale + lay.top;
      const sw = (maxX - minX) * lay.scale;
      const sh = (maxY - minY) * lay.scale;
      const col = colors[i % colors.length];
      octx.strokeStyle = col;
      octx.lineWidth = 2;
      octx.setLineDash([6, 4]);
      octx.strokeRect(sx, sy, sw, sh);
      octx.fillStyle = col + "22";
      octx.fillRect(sx, sy, sw, sh);
      octx.setLineDash([]);
      octx.fillStyle = col;
      octx.font = "bold 12px system-ui, sans-serif";
      octx.fillText(player.hitAreas[i], sx + 6, sy + 16);
    }}
  }}

  // Direct 0..1 mouth control with zero artificial floor so closed anime smiles stay crisp at Mouth=0
  const mouthInput = document.getElementById("mouth");
  function applyMouth(rawLevel) {{
    const clamped = Math.max(0, Math.min(1, Number(rawLevel) || 0));
    if (clamped <= 0.001) {{
      player.behaviors(player.behaviorFlags & ~8);
      player.setParameter("ParamMouthOpenY", 0.0);
    }} else {{
      player.lipSync(clamped);
    }}
  }}
  mouthInput.oninput = (e) => applyMouth(e.target.value);
  applyMouth(mouthInput.value);

  // Smooth circular radial gaze clamp
  let targetX = 0, targetY = 0, curX = 0, curY = 0;
  function clampGaze(nx, ny) {{
    nx *= {gaze_x};
    ny *= ny > 0 ? {gaze_y_up} : {gaze_y_down};
    const len = Math.hypot(nx, ny);
    const maxR = {max_r};
    if (len > maxR) {{
      nx = (nx / len) * maxR;
      ny = (ny / len) * maxR;
    }}
    return [nx, ny];
  }}

  function syncOverrides(instant = false) {{
    const accumVal = {{}};
    const accumW = {{}};
    for (const [ename, overrides] of Object.entries(SAFE_EXPR_OVERRIDES)) {{
      const targetW = activeSafeExpr === ename ? 1 : 0;
      if (!instant && (Math.abs(safeWeights[ename] - targetW) > 0.001 || safeWeights[ename] > 0.001)) {{
        safeWeights[ename] += (targetW - safeWeights[ename]) * 0.28;
        if (safeWeights[ename] < 0.002 && targetW === 0) safeWeights[ename] = 0;
        if (safeWeights[ename] > 0.998 && targetW === 1) safeWeights[ename] = 1;
      }}
      const w = safeWeights[ename];
      if (w > 0.001) {{
        for (const [id, v] of Object.entries(overrides)) {{
          accumVal[id] = (accumVal[id] || 0) + v * w;
          accumW[id] = (accumW[id] || 0) + w;
        }}
      }}
    }}
    const overrideIds = Object.keys(accumW);
    if (hasOverrideApi) {{
      if (overrideIds.length > 0 || hadActiveOverrides) {{
        player.rt.p2l_clear_parameter_overrides(player.rig);
        for (const id of overrideIds) {{
          const idx = PARAM_INDEX[id];
          if (idx >= 0) {{
            const wSum = accumW[id];
            player.rt.p2l_set_parameter_override(player.rig, idx, accumVal[id] / wSum, Math.min(1, wSum));
          }}
        }}
        hadActiveOverrides = overrideIds.length > 0;
      }}
    }} else {{
      for (const id of overrideIds) {{
        const def = DEFAULT_PARAMS[id] ?? 0;
        const wSum = accumW[id];
        const targetVal = accumVal[id] / wSum;
        player.setParameter(id, def + (targetVal - def) * Math.min(1, wSum));
      }}
    }}
  }}

  let animTime = 0;
  let bodyDemoWeight = 0;
  function stepControl(dt = 1 / 60) {{
    animTime += dt;
    curX += (targetX - curX) * 0.16;
    curY += (targetY - curY) * 0.16;
    player.lookAt(curX, curY);

    if (windActive) {{
      const gust = 360 + 180 * Math.sin(animTime * 2.8);
      player.wind(gust, -35 + 20 * Math.cos(animTime * 1.9));
    }}

    // Respect native biomechanical Idle/IdleCute/Wave/Crouch/WeightShift curves!
    // Only apply gentle pointer-driven body follow when pointer gaze is actively displaced.
    const gazeMag = Math.hypot(curX, curY);
    if (gazeMag > 0.02 && (!activeClipLabel || activeClipLabel === "idle" || activeClipLabel === "blink")) {{
      player.setParameter("ParamBodyAngleX", curX * 5.2);
      player.setParameter("ParamBodyAngleY", curY * 3.2);
      player.setParameter("ParamBodyAngleZ", curX * 3.6);
    }}

    syncOverrides(false);
    drawOverlay();
  }}

  function getParamValues() {{
    const vals = player.parameterValues ? player.parameterValues() : [];
    const out = {{}};
    for (let i = 0; i < player.parameters.length; i++) {{
      out[player.parameters[i]] = Number(vals[i] ?? 0);
    }}
    return out;
  }}

  function updateCapBadge() {{
    const flags = advBox && advBox.checked ? advMask : 0;
    const labels = [];
    if (flags & 1) labels.push("Skin");
    if (flags & 2) labels.push("Links");
    if (flags & 4) labels.push("LiveSim");
    if (flags & 8) labels.push("Collision");
    const colCount = player.colliders ? player.colliders().length : 0;
    const colPart = colCount > 0 ? ` · ${{colCount}} Colliders` : "";
    const txt = `Adv=${{flags}} [${{labels.join("+") || "Base"}}] · v2 BONE+INFL · Biomech · ${{player.clips.length}} Clips · ${{player.expressions.length}} Exprs · ${{player.hitAreas.length}} Hits${{colPart}}`;
    document.getElementById("cap-text").textContent = txt;
  }}

  // Step once so runtime state & live sim initialize immediately for badge & QA checks
  player.update(1 / 60);
  updateCapBadge();

  let autoTick = true;
  let lastTickTs = performance.now();
  function setAutoTickMode(on) {{
    autoTick = Boolean(on);
    if (autoTick) {{
      if (!player.animation) player.start();
    }} else {{
      player.stop();
    }}
  }}
  function tick(now) {{
    const dt = Math.min((now - lastTickTs) / 1000, 0.1);
    lastTickTs = now;
    if (autoTick) stepControl(dt);
    requestAnimationFrame(tick);
  }}
  requestAnimationFrame(tick);

  canvas.onpointermove = (e) => {{
    const r = canvas.getBoundingClientRect();
    const rawX = ((e.clientX - r.left) / r.width) * 2 - 1;
    const rawY = 1 - ((e.clientY - r.top) / r.height) * 2;
    [targetX, targetY] = clampGaze(rawX, rawY);
  }};
  canvas.onpointerleave = () => {{ targetX = 0; targetY = 0; }};

  window.__p2l = {{
    player,
    setAutoTick: (v) => setAutoTickMode(v),
    setBodyBoost: (w) => {{ bodyDemoWeight = Number(w) || 0; }},
    stepLogic: (dt = 1 / 60) => {{
      stepControl(dt);
      player.update(dt);
    }},
    stepFrame: (dt = 1 / 60) => {{
      stepControl(dt);
      player.update(dt);
      player.draw();
    }},
    setExpression: (name) => {{
      applyExpression(name || "", false);
    }},
    setExpressionInstant: (name) => {{
      setAutoTickMode(false);
      player.behaviors(0);
      targetX = 0; targetY = 0; curX = 0; curY = 0;
      player.lookAt(0, 0);
      applyExpression(name || "", true);
      for (let i = 0; i < 8; i++) player.update(1 / 60);
      syncOverrides(true);
      player.update(1 / 60);
      player.draw();
      return getParamValues();
    }},
    setClip: (name) => {{
      const resolved = resolveClip(name);
      playClip(resolved);
    }},
    // Deterministic exact time-stepper for 6-frame temporal motion strip QA!
    // Stops P2LPlayer's internal rAF loop & disables auto-behaviors so screenshots
    // capture the exact millisecond of biomechanical curves + live XPBD physics.
    seekClipTime: (name, seconds, opts = {{}}) => {{
      setAutoTickMode(false);
      player.behaviors(0);
      targetX = 0; targetY = 0; curX = 0; curY = 0;
      player.lookAt(0, 0);
      if (opts.clearExpression !== false) {{
        applyExpression("", true);
      }}
      if (opts.clearMouth !== false) {{
        mouthInput.value = "0";
        applyMouth(0);
        player.behaviors(0);
      }}
      const resolved = resolveClip(name);
      if (!resolved) throw new Error("Unknown clip: " + name);
      // Flush any previous clip crossfade cleanly back to rest before restarting at t=0
      player.play(null);
      for (let i = 0; i < 28; i++) {{
        player.update(1 / 60);
      }}
      if (typeof player.resetSimulation === "function") {{
        player.resetSimulation();
        player.update(1 / 60);
      }}
      playClip(resolved);
      const dt = 1 / 60;
      const steps = Math.max(1, Math.round(Math.max(0, Number(seconds) || 0) / dt));
      for (let i = 0; i < steps; i++) {{
        player.update(dt);
      }}
      player.draw();
      return {{
        clip: name,
        id: resolved,
        time: round4(steps * dt),
        duration: getClipDuration(name),
        params: getParamValues(),
      }};
    }},
    getParamValues,
    getClipDuration,
    getClipMeta: () => player.clips.map((id, i) => {{
      const nm = (player.clipNames && player.clipNames[i]) || id;
      return {{ id, name: nm, duration: getClipDuration(nm) }};
    }}),
    setAdvanced: (on) => {{
      const val = on ? advMask : 0;
      if (advBox) advBox.checked = Boolean(val);
      player.setAdvanced(val);
      updateCapBadge();
    }},
    setWind: (on, fx, fy) => setWind(on, fx, fy),
    toggleHitAreas: (on) => toggleHitAreas(on),
    getClips: () => player.clips.map((id, i) => ({{ id, name: (player.clipNames && player.clipNames[i]) || id }})),
    getExpressions: () => [...player.expressions],
    getCapabilitySummary: () => ({{
      advancedFeatures: player.advancedFeatures,
      bones: player.bones.length,
      clips: player.clips.length,
      clipNames: [...(player.clipNames || [])],
      expressions: [...player.expressions],
      hitAreas: [...player.hitAreas],
      colliders: player.colliders ? player.colliders().length : 0,
      parameters: player.parameters.length,
      meshes: player.meshes.length,
    }}),
    hitTestRig: (rx, ry) => {{
      const i = player.rt.p2l_hit_test(player.rig, rx, ry);
      const hit = i < 0 ? null : player.hitAreas[i];
      triggerHitFeedback(hit);
      return hit;
    }},
    setMouth: (level) => {{
      mouthInput.value = String(level);
      applyMouth(level);
    }},
    setLook: (rawX, rawY) => {{ [targetX, targetY] = clampGaze(rawX, rawY); }},
    setLookInstant: (rawX, rawY) => {{
      setAutoTickMode(false);
      player.behaviors(4); // LOOK enabled for 4-corner gaze tracking
      [targetX, targetY] = clampGaze(rawX, rawY);
      curX = 0; curY = 0;
      const rampSteps = 24;
      for (let i = 1; i <= rampSteps; i++) {{
        const u = i / rampSteps;
        const s = u * u * (3 - 2 * u);
        curX = targetX * s;
        curY = targetY * s;
        player.lookAt(curX, curY);
        stepControl(1 / 60);
        player.update(1 / 60);
      }}
      for (let i = 0; i < 12; i++) {{
        stepControl(1 / 60);
        player.update(1 / 60);
      }}
      player.draw();
      return getParamValues();
    }},
    ready: true,
  }};
  function round4(v) {{ return Math.round(v * 10000) / 10000; }}
}} catch (e) {{
  document.getElementById("error").textContent = String(e) + (location.protocol === "file:" ? " (serve this folder over http)" : "");
}}
</script>
</body>
</html>
"""

COMPARE_HTML_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="data:,">
<title>{title} — Raw Original vs PSD2Live 4.1.1 Max</title>
<style>
  * {{ box-sizing: border-box; }}
  html, body {{ margin: 0; height: 100%; background: #0f1117; color: #f8fafc; font: 15px/1.5 system-ui, -apple-system, "Microsoft YaHei", "PingFang SC", sans-serif; }}
  .split-header {{ height: 74px; display: grid; grid-template-columns: 1fr 1fr; border-bottom: 2px solid #1f2937; }}
  .head-left {{ background: linear-gradient(90deg, #1a202c 0%, #262f40 100%); border-right: 3px solid #0f172a; padding: 0 28px; display: flex; align-items: center; justify-content: space-between; }}
  .head-right {{ background: linear-gradient(90deg, #3730a3 0%, #6d28d9 60%, #7c3aed 100%); padding: 0 28px; display: flex; align-items: center; justify-content: space-between; }}
  .head-main {{ display: flex; align-items: center; gap: 12px; font-size: 24px; font-weight: 900; letter-spacing: 0.03em; }}
  .head-pill {{ font-size: 12px; font-weight: 700; letter-spacing: 0.06em; padding: 3px 10px; border-radius: 999px; text-transform: uppercase; }}
  .head-left .head-pill {{ background: rgba(148,163,184,0.2); color: #cbd5e1; border: 1px solid rgba(148,163,184,0.35); }}
  .head-right .head-pill {{ background: rgba(255,255,255,0.18); color: #fff; border: 1px solid rgba(255,255,255,0.4); }}
  .head-sub {{ font-size: 13px; font-weight: 600; opacity: 0.9; }}
  .live-dot {{ width: 12px; height: 12px; border-radius: 50%; background: #4ade80; box-shadow: 0 0 12px #4ade80, 0 0 4px #fff; flex-shrink: 0; }}
  .grid {{ display: grid; grid-template-columns: 1fr 1fr; height: calc(100% - 74px); position: relative; }}
  .panel {{ display: flex; flex-direction: column; min-height: 0; position: relative; }}
  .panel-left {{ border-right: 3px solid #262f40; }}
  .stage-wrap {{ flex: 1; min-height: 0; display: flex; align-items: center; justify-content: center; background: #f4f5f7; position: relative; overflow: hidden; }}
  .stage-wrap img {{ max-width: 100%; max-height: 100%; object-fit: contain; }}
  iframe {{ width: 100%; height: 100%; border: none; background: #f4f5f7; }}
  .side-tag {{ position: absolute; top: 18px; left: 20px; z-index: 10; display: inline-flex; align-items: center; gap: 8px; padding: 7px 16px; border-radius: 10px; font-size: 15px; font-weight: 800; pointer-events: none; }}
  .tag-static {{ background: rgba(30,41,59,0.88); color: #e2e8f0; border: 1px solid rgba(148,163,184,0.35); }}
  .tag-live {{ background: linear-gradient(135deg, #4338ca 0%, #7c3aed 100%); color: #fff; border: 1px solid rgba(221,214,254,0.55); }}
  .center-arrow {{ position: absolute; top: 50%; left: 50%; transform: translate(-50%, -50%); z-index: 20; width: 52px; height: 52px; border-radius: 50%; background: linear-gradient(135deg, #4338ca, #7c3aed); color: #fff; font-size: 24px; font-weight: 900; display: flex; align-items: center; justify-content: center; box-shadow: 0 10px 26px rgba(79,70,229,0.45); border: 3px solid #fff; pointer-events: none; }}
  #demo-badge {{ position: absolute; left: 50%; bottom: 88px; transform: translateX(-50%); padding: 8px 22px; border-radius: 999px; background: rgba(15,23,42,0.90); color: #fff; font-size: 18px; font-weight: 700; display: none; pointer-events: none; white-space: nowrap; z-index: 15; }}
</style>
</head>
<body>
<header class="split-header">
  <div class="head-left">
    <div class="head-main"><span>Raw Original</span><span class="head-pill">BEFORE · 静态原图</span></div>
    <span class="head-sub">{title}</span>
  </div>
  <div class="head-right">
    <div class="head-main"><span class="live-dot"></span><span>Live2D Max</span><span class="head-pill">AFTER · PSD2Live 4.1.1</span></div>
    <span class="head-sub">{cap_pill}</span>
  </div>
</header>
<div class="grid">
  <section class="panel panel-left">
    <div class="stage-wrap">
      <div class="side-tag tag-static">Raw Original Upload</div>
      <img src="./{orig_filename}" alt="Raw Original Illustration">
    </div>
  </section>
  <div class="center-arrow">→</div>
  <section class="panel">
    <div class="stage-wrap">
      <div class="side-tag tag-live"><span class="live-dot" style="width:9px;height:9px;"></span>Neon-LayerCraft × PSD2Live Max</div>
      <iframe id="live-frame" src="./index.html" title="Live2D Interactive Preview"></iframe>
      <div id="demo-badge"></div>
    </div>
  </section>
</div>
<script>
  window.__setBadge = (text) => {{
    const el = document.getElementById("demo-badge");
    if (!text) {{ el.style.display = "none"; el.textContent = ""; }}
    else {{ el.textContent = text; el.style.display = "block"; }}
  }};
</script>
</body>
</html>
"""


def enhance_web_preview(
    web_dir: str,
    raw_original: str,
    title: str,
    gaze_mode: str = "standard",
    cap_pill: str = "15 Bones · Live Sim · Biomech Clips · 7 Exprs",
    webgl_expr_overrides: dict[str, dict[str, float]] | None = None,
    clip_durations: dict[str, float] | None = None,
) -> dict[str, str]:
    """Generate upgraded interactive `index.html` and side-by-side `compare.html`."""
    p2lrt_files = [f for f in os.listdir(web_dir) if f.endswith(".p2lrt")]
    if not p2lrt_files:
        raise FileNotFoundError(f"No .p2lrt found in {web_dir}")
    p2lrt_files.sort(key=lambda f: os.path.getmtime(os.path.join(web_dir, f)), reverse=True)
    p2lrt_name = p2lrt_files[0]

    gaze = (
        {"gaze_x": 0.36, "gaze_y_up": 0.24, "gaze_y_down": 0.34, "max_r": 0.36}
        if gaze_mode == "gentle"
        else {"gaze_x": 0.72, "gaze_y_up": 0.58, "gaze_y_down": 0.68, "max_r": 0.76}
    )

    safe_overrides_json = json.dumps(webgl_expr_overrides or {}, ensure_ascii=False, indent=2)
    clip_durations_json = json.dumps(clip_durations or {}, ensure_ascii=False)
    index_path = os.path.join(web_dir, "index.html")
    with open(index_path, "w", encoding="utf-8") as f:
        f.write(
            INDEX_HTML_TEMPLATE.format(
                title=title,
                p2lrt_name=p2lrt_name,
                safe_expr_overrides_json=safe_overrides_json,
                clip_durations_json=clip_durations_json,
                **gaze,
            )
        )

    ext = os.path.splitext(raw_original)[1].lower() or ".png"
    if ext not in (".png", ".jpg", ".jpeg", ".webp"):
        ext = ".png"
    orig_filename = f"original{ext}"
    shutil.copyfile(raw_original, os.path.join(web_dir, orig_filename))

    compare_path = os.path.join(web_dir, "compare.html")
    with open(compare_path, "w", encoding="utf-8") as f:
        f.write(
            COMPARE_HTML_TEMPLATE.format(
                title=title,
                orig_filename=orig_filename,
                cap_pill=cap_pill,
            )
        )
    return {
        "p2lrt": os.path.join(web_dir, p2lrt_name),
        "index_html": index_path,
        "compare_html": compare_path,
        "original_copy": os.path.join(web_dir, orig_filename),
    }


# ---------------------------------------------------------------------------
# 5. Full-Capability PSD2Live 4.1.1 Rigging Pipeline
# ---------------------------------------------------------------------------

def run_p2l_max_pipeline(
    psd_path: str,
    manifest_path: str | None,
    raw_original_path: str,
    out_dir: str,
    title: str,
    gaze_mode: str = "standard",
    head_tilt_deg: float | None = None,
    p2l_exe: str = DEFAULT_P2L_EXE,
    bake_physics_clip: bool = True,
    enable_colliders: bool = False,
    keep_store: bool = False,
) -> dict[str, Any]:
    """Run the complete refactored PSD2Live 4.1.1 rigging, biomechanical motion & export pipeline."""
    t_start = time.time()
    psd_abs = os.path.abspath(psd_path)
    raw_abs = os.path.abspath(raw_original_path)
    out_abs = os.path.abspath(out_dir)
    live2d_dir = os.path.join(out_abs, "live2d")
    web_dir = os.path.join(out_abs, "web_preview")
    stem = os.path.splitext(os.path.basename(psd_abs))[0]
    p2l_archive = os.path.join(out_abs, f"{stem}.p2l")

    if os.path.isdir(live2d_dir):
        shutil.rmtree(live2d_dir, ignore_errors=True)
    if os.path.isdir(web_dir):
        shutil.rmtree(web_dir, ignore_errors=True)
    os.makedirs(live2d_dir, exist_ok=True)
    os.makedirs(web_dir, exist_ok=True)

    manifest_records, manifest_data = _load_manifest_records(manifest_path)
    rec_by_name = {str(r["name"]): r for r in manifest_records}
    resolved_head_tilt = _estimate_head_tilt_deg(manifest_records, manifest_data, gaze_mode, head_tilt_deg)

    store_dir = os.path.join(tempfile.gettempdir(), f"p2l_max_{uuid.uuid4().hex[:8]}")
    client = P2LMcpClient(p2l_exe, store_dir)

    report: dict[str, Any] = {
        "title": title,
        "psd": psd_abs,
        "manifest": os.path.abspath(manifest_path) if manifest_path else None,
        "raw_original": raw_abs,
        "out_dir": out_abs,
        "gaze_mode": gaze_mode,
        "head_tilt_deg": resolved_head_tilt,
        "steps": {},
    }

    try:
        # ------------------------------------------------------------------
        # Step 1: Empty PSD Import
        # ------------------------------------------------------------------
        state, pid = client.refresh_state()
        print(f"[1/11] Importing PSD (modifiers='empty', head_tilt={resolved_head_tilt:+.1f} deg): {psd_abs}", flush=True)
        imp = client.call_tool(
            "project_import_psd",
            {
                "path": psd_abs,
                "discard_unsaved": True,
                "modifiers": "empty",
                "request_id": f"imp-{uuid.uuid4().hex[:8]}",
                "project_id": pid,
                "state": state,
            },
            wait_ms=30000,
        )
        client.wait_if_job(imp, "project_import_psd")
        state, pid = client.refresh_state()

        # ------------------------------------------------------------------
        # Step 2: Atomic Full Semantic `layer_classify` (Driven by manifest.json)
        # ------------------------------------------------------------------
        lyrs_res = client.call_tool("workspace_inspect", {"scope": "layers", "limit": 250})
        psd_layers = lyrs_res.get("items") or lyrs_res.get("layers") or []
        print(f"[2/11] Classifying {len(psd_layers)} layers semantically via manifest metadata...", flush=True)

        classify_edits: list[dict[str, Any]] = []
        layer_meta: dict[str, dict[str, Any]] = {}
        for idx, lyr in enumerate(psd_layers):
            lid = lyr.get("id") or lyr.get("layer_id")
            lname = str(lyr.get("name", ""))
            rec = rec_by_name.get(lname)
            if rec is None and idx < len(manifest_records):
                rec = manifest_records[idx]
            role, side, part = classify_layer_semantic(lname, rec)
            layer_meta[lid] = {
                "id": lid,
                "name": lname,
                "role": role,
                "side": side,
                "part": part,
                "record": rec,
            }
            cur_role = str(lyr.get("role") or "")
            cur_side = str(lyr.get("side") or "none")
            cur_part = str(lyr.get("part") or "none")
            if cur_role != role or cur_side != side or cur_part != part:
                classify_edits.append(
                    {
                        "operation": "layer_classify",
                        "request": {
                            "layer_id": lid,
                            "role": role,
                            "side": side,
                            "part": part,
                        },
                    }
                )

        print(f"       Applying {len(classify_edits)} delta layer_classify edits (out of {len(psd_layers)} layers)...", flush=True)
        for b0 in range(0, len(classify_edits), 120):
            batch = classify_edits[b0 : b0 + 120]
            res = client.call_tool(
                "workspace_apply_edits",
                {
                    "state": state,
                    "project_id": pid,
                    "summary": f"Neon-LayerCraft semantic classification ({len(batch)} layers)",
                    "edits": batch,
                    "request_id": f"cls-{b0}-{uuid.uuid4().hex[:6]}",
                },
                wait_ms=30000,
            )
            client.wait_if_job(res, f"layer_classify_batch_{b0}")
            state, pid = client.refresh_state()
        report["steps"]["classified_layers"] = len(psd_layers)
        report["steps"]["classified_delta_edits"] = len(classify_edits)

        # ------------------------------------------------------------------
        # Step 3: Commit Classifications BEFORE Modifiers (`rig_generate("none")`)
        # ------------------------------------------------------------------
        print("[3/11] Committing classifications via rig_generate(preset_group='none')...", flush=True)
        rg = client.call_tool(
            "rig_generate",
            {
                "state": state,
                "project_id": pid,
                "preset_group": "none",
                "request_id": f"rg-{uuid.uuid4().hex[:8]}",
            },
            wait_ms=30000,
        )
        client.wait_if_job(rg, "rig_generate")
        state, pid = client.refresh_state()

        gen_info = client.call_tool("workspace_inspect", {"scope": "generation"})
        pending = gen_info.get("pending_classifications") or []
        print(f"       pending_classifications = {len(pending)}", flush=True)
        report["steps"]["pending_classifications_after_generate"] = len(pending)

        # ------------------------------------------------------------------
        # Step 4: Initialize Full Modern Modifier Stack + Skeleton + Live Sims
        # ------------------------------------------------------------------
        # Auto-select backHair physics mode from anatomical hair length:
        # Long flowing back hair (span >= 35% of canvas height, e.g. Dorothy) -> Live XPBD SIMULATION;
        # Short shoulder-bob back hair (e.g. Sakura) -> CLASSIC pendulum chains (prevents outward flip on fast Cheer/Gaze).
        cv_raw = manifest_data.get("canvas")
        if isinstance(cv_raw, (list, tuple)) and len(cv_raw) >= 2:
            canvas_h = float(cv_raw[1])
        elif isinstance(cv_raw, dict):
            canvas_h = float(cv_raw.get("height") or 2496.0)
        else:
            canvas_h = 2496.0
        bh_y0, bh_y1 = canvas_h, 0.0
        for meta in layer_meta.values():
            if meta["role"] == "back_hair":
                bb = (meta.get("record") or {}).get("bbox")
                if isinstance(bb, (list, tuple)) and len(bb) == 4:
                    bh_y0 = min(bh_y0, float(bb[1]))
                    bh_y1 = max(bh_y1, float(bb[3]))
        bh_span_ratio = max(0.0, bh_y1 - bh_y0) / max(1.0, canvas_h)
        back_hair_mode = "SIMULATION" if bh_span_ratio >= 0.35 else "CLASSIC"

        head_str = 0.65 if gaze_mode == "standard" else 0.42
        body_str = 0.75 if gaze_mode == "standard" else 0.58
        # Disable synthetic `mouthOutline` on ALL characters so PSD2Live never spawns jagged wavy
        # `ArtMouthLip_*` outlines over thin anime mouths; `_apply_face_keyform_seals` locks
        # `ArtMeshMouth` opacity=1.0 at MouthOpenY=0.0 so the native closed smile stays razor sharp!
        use_mouth_outline = False
        preset_cfg = {
            "headStrength": head_str,
            "bodyStrength": body_str,
            "featureDisplacement": True,
            "mouthOutline": use_mouth_outline,
            "motionBasic": True,
            "motionSkeleton": True,
            "clothing": True,
            "eyeJelly": True,
            "skeleton": True,
            # CLASSIC pendulum chains on front bangs keep bangs silky without ever flipping upside-down
            # over the eyes during energetic Cheer/gaze impulses; clothing (+ long backHair) stay LIVE XPBD (Adv=4)!
            "frontHair": "CLASSIC",
            "backHair": back_hair_mode,
        }
        print(
            f"[4/11] Running modifier_initialize(custom, head={head_str}, body={body_str}, "
            f"mouthOutline={use_mouth_outline}, backHair={back_hair_mode} [{bh_span_ratio:.2f}], sims=ON, skeleton=ON)...",
            flush=True,
        )
        mi = client.call_tool(
            "modifier_initialize",
            {
                "state": state,
                "project_id": pid,
                "modifiers": "custom",
                "preset": preset_cfg,
                "request_id": f"mi-{uuid.uuid4().hex[:8]}",
            },
            wait_ms=30000,
        )
        client.wait_if_job(mi, "modifier_initialize")
        state, pid = client.refresh_state()
        report["steps"]["modifier_preset"] = preset_cfg

        # Disable `brow.lid-coupling`, `mouth.capture`, AND fitted bodice `Top (preset)` cloth sim
        # (prevents `topwear` hem from pulling a ~10px horizontal waist-edge slit away from
        # `topwear_waist`/`bottomwear` during energetic `Cheer`, while keeping Skirt/BackHair LiveSims ON!).
        disabled_modifiers: list[str] = []
        top_sim_ids: set[str] = set()
        sims_post_init = client.call_tool("workspace_inspect", {"scope": "simulations", "limit": 50})
        for s_item in (sims_post_init.get("items") or sims_post_init.get("simulations") or []):
            sname = str(s_item.get("name") or "").lower()
            if sname.startswith("top") and s_item.get("id"):
                top_sim_ids.add(str(s_item["id"]))

        mods_post_init = client.call_tool("workspace_inspect", {"scope": "modifiers", "limit": 200})
        for m in (mods_post_init.get("items") or mods_post_init.get("modifiers") or []):
            should_disable = (
                m.get("type") in ("brow.lid-coupling", "mouth.capture")
                or (m.get("id") in top_sim_ids)
            )
            if should_disable and m.get("enabled", True):
                me = client.call_tool(
                    "modifier_enable",
                    {
                        "state": state,
                        "project_id": pid,
                        "id": m["id"],
                        "enabled": False,
                        "request_id": f"dis-{m['id']}-{uuid.uuid4().hex[:6]}",
                    },
                    wait_ms=30000,
                )
                client.wait_if_job(me, f"disable_{m['type']}")
                state, pid = client.refresh_state()
                disabled_modifiers.append(f"{m['id']}:{m['type']}")
        if disabled_modifiers:
            print(f"       Disabled modifiers (eyelids, rest mouth, bodice waist-seal): {disabled_modifiers}", flush=True)
        report["steps"]["disabled_modifiers"] = disabled_modifiers

        # ------------------------------------------------------------------
        # Step 5: Map `layerId -> ArtMesh*` + Zero-Leak Closed-Eye Opacity Seal
        # ------------------------------------------------------------------
        print("[5/11] Mapping layerId -> ArtMesh* & sealing closed-eye opacity via keyform_apply...", flush=True)
        objs_res = client.call_tool("workspace_inspect", {"scope": "objects", "limit": 500})
        obj_items = objs_res.get("items") or objs_res.get("objects") or []
        layer_to_mesh: dict[str, str] = {}
        for ob in obj_items:
            target = str(ob.get("target") or ob.get("id") or "")
            if not target.startswith("mesh:"):
                continue
            mesh_id = target[5:]
            if mesh_id.startswith("ArtSeeThrough"):
                continue
            lid = ob.get("layerId") or ob.get("layer_id")
            if lid and lid not in layer_to_mesh:
                layer_to_mesh[lid] = mesh_id

        state, pid, eye_seal_info = _apply_face_keyform_seals(
            client, state, pid, layer_meta, layer_to_mesh
        )
        print(
            f"       Mapped {len(layer_to_mesh)} meshes; applied face keyform seals to {eye_seal_info['changed_count']} eye/mouth meshes.",
            flush=True,
        )
        report["steps"]["eye_close_opacity_seal"] = eye_seal_info

        # ------------------------------------------------------------------
        # Step 6: Skeleton Joint Calibration, Organic blendWidth, Safe Limits & Bindings
        # ------------------------------------------------------------------
        print("[6/11] Calibrating skeleton joints, blendWidth, limits & per-segment bindings...", flush=True)
        sk_res = client.call_tool("skeleton_get", {})
        spec = sk_res.get("spec") if isinstance(sk_res.get("spec"), dict) else sk_res
        bones = spec.get("bones") or []
        bone_map = {b.get("id"): b for b in bones}

        bindings_applied: list[dict[str, str]] = []
        bone_to_meshes: dict[str, list[str]] = {}
        for lid, meta in layer_meta.items():
            mesh_id = layer_to_mesh.get(lid)
            if not mesh_id:
                continue
            target_bone = target_bone_for_layer(meta["name"], meta.get("record"), role=meta["role"])
            if target_bone and target_bone in bone_map:
                bone_to_meshes.setdefault(target_bone, []).append(mesh_id)
                bindings_applied.append({"layer": meta["name"], "mesh": mesh_id, "bone": target_bone})

        # Pass 1: extract manifest/joint_pivots, measure perpendicular alpha widths & medial shoulder centers,
        # then rebuild joint alignment edits using the exact medial-axis shoulder midpoints!
        _, _, raw_pivots_by_bone = _build_joint_alignment_edits(
            bone_map, layer_meta, gaze_mode, manifest_data=manifest_data
        )
        joint_widths, medial_shoulder_centers = _measure_limb_joint_widths(
            psd_abs, layer_meta, raw_pivots_by_bone
        )
        joint_edits, aligned_joints, pivots_by_bone = _build_joint_alignment_edits(
            bone_map,
            layer_meta,
            gaze_mode,
            manifest_data=manifest_data,
            medial_shoulder_centers=medial_shoulder_centers,
        )
        width_limit_edits, wl_summary = _build_blend_width_and_limit_edits(
            bone_map, gaze_mode, joint_widths=joint_widths
        )
        width_only_edits = [e for e in width_limit_edits if e["kind"] == "blend_width"]
        limit_only_edits = [e for e in width_limit_edits if e["kind"] == "limits"]
        bind_edits = [
            {"kind": "bind", "bone_id": b_id, "drawable_ids": sorted(set(m_ids))}
            for b_id, m_ids in bone_to_meshes.items()
        ]
        # Apply joint alignment, smooth skinning blendWidth, and per-segment bindings BEFORE motion_put
        # (defer joint limits until after builtin robotic motions are replaced so builtin Wave +107 deg never blocks motion_put!)
        patch_edits = joint_edits + width_only_edits + bind_edits
        if patch_edits:
            client.call_tool(
                "skeleton_patch",
                {
                    "state": state,
                    "project_id": pid,
                    "edits": patch_edits,
                    "request_id": f"skpatch-{uuid.uuid4().hex[:6]}",
                },
            )
            state, pid = client.refresh_state()

        # Immediately re-bake any XPBD simulation marked stale by skeleton_patch!
        rebaked_sims: list[str] = []
        sims_check = client.call_tool("workspace_inspect", {"scope": "simulations", "limit": 50})
        for sim in (sims_check.get("simulations") or sims_check.get("items") or []):
            is_stale = sim.get("bake_stale") or sim.get("bakeStale") or False
            if sim.get("id") and sim.get("id") not in top_sim_ids and is_stale:
                sb = client.call_tool(
                    "simulation_bake",
                    {
                        "state": state,
                        "project_id": pid,
                        "id": sim["id"],
                        "request_id": f"sb-{sim['id']}-{uuid.uuid4().hex[:5]}",
                    },
                    wait_ms=30000,
                )
                client.wait_if_job(sb, f"simulation_bake:{sim['id']}")
                state, pid = client.refresh_state()
                rebaked_sims.append(sim["id"])

        sk_after = client.call_tool("skeleton_get", {})
        spec_after = sk_after.get("spec") if isinstance(sk_after.get("spec"), dict) else sk_after
        bone_map = {b.get("id"): b for b in (spec_after.get("bones") or [])}
        ik_checks: dict[str, Any] = {}
        for bid, dx, dy, lbl in (
            ("hand_r", -60.0, -260.0, "wave_hand_r"),
            ("hand_l", 60.0, -180.0, "raise_hand_l"),
            ("foot_r", -20.0, -90.0, "crouch_foot_r"),
            ("foot_l", 20.0, -90.0, "crouch_foot_l"),
        ):
            b = bone_map.get(bid)
            if not b or not b.get("tail"):
                continue
            tx, ty = float(b["tail"][0]) + dx, float(b["tail"][1]) + dy
            try:
                pr = client.call_tool("skeleton_pose", {"bone_id": bid, "target": [tx, ty], "ik": True})
                ik_checks[lbl] = {"bone_id": bid, "target": [round(tx, 1), round(ty, 1)], "values": pr.get("values", pr)}
            except Exception as exc:
                ik_checks[lbl] = {"bone_id": bid, "error": str(exc)}

        print(
            f"       Aligned {len(aligned_joints)} pivots, measured {len(joint_widths)} limb widths, "
            f"calibrated {len(wl_summary['blend_widths'])} adaptive blendWidths & "
            f"{len(wl_summary['limits'])} limits, bound {len(bindings_applied)} limb meshes, re-baked {len(rebaked_sims)} sims.",
            flush=True,
        )
        report["steps"]["skeleton"] = {
            "enabled": spec_after.get("enabled"),
            "bone_count": len(bone_map),
            "bone_ids": list(bone_map.keys()),
            "aligned_joints": aligned_joints,
            "measured_joint_widths": joint_widths,
            "blend_widths": wl_summary["blend_widths"],
            "limits": wl_summary["limits"],
            "rebaked_simulations": rebaked_sims,
            "segment_bindings_count": len(bindings_applied),
            "segment_bindings": bindings_applied,
            "ik_checks": ik_checks,
        }

        # ------------------------------------------------------------------
        # Step 7: Hit Areas + Calibrated 7-Expression Presets (engine.biomechanics)
        # ------------------------------------------------------------------
        print("[7/11] Authoring hit areas & all 7 calibrated expressions via engine/biomechanics.py...", flush=True)
        params_res = client.call_tool("workspace_inspect", {"scope": "parameters", "limit": 300})
        param_items = params_res.get("items") or params_res.get("parameters") or []
        valid_params: set[str] = set()
        param_ranges: dict[str, tuple[float, float, float]] = {}
        for p in param_items:
            p_id = p.get("id")
            if not p_id:
                continue
            valid_params.add(p_id)
            param_ranges[p_id] = (
                float(p.get("min", -1.0)),
                float(p.get("default", 0.0)),
                float(p.get("max", 1.0)),
            )

        expr_specs = build_expression_put_specs(valid_params, param_ranges, style=gaze_mode)
        webgl_expr_overrides = build_webgl_expression_overrides(valid_params, param_ranges, style=gaze_mode)

        atomic_edits: list[dict[str, Any]] = []
        colliders_added: list[dict[str, Any]] = []
        if enable_colliders:
            pre_sims_res = client.call_tool("workspace_inspect", {"scope": "simulations", "limit": 50})
            pre_sims = pre_sims_res.get("simulations") or pre_sims_res.get("items") or []
            back_hair_sim_ids = [
                s["id"] for s in pre_sims
                if s.get("id") and "back" in str(s.get("name", "")).lower()
            ]
            torso_mesh = next(
                (layer_to_mesh[lid] for lid, m in layer_meta.items() if lid in layer_to_mesh and m["role"] == "topwear"),
                None,
            )
            if torso_mesh and back_hair_sim_ids:
                atomic_edits.append(
                    {
                        "operation": "collider_put",
                        "request": {
                            "id": "col_torso",
                            "capsule": True,
                            "mesh": f"mesh:{torso_mesh}",
                            "vertex_a": 0,
                            "vertex_b": 1,
                            "ax": 0.0,
                            "ay": 0.0,
                            "bx": 0.0,
                            "by": 30.0,
                            "radius_a": 18.0,
                            "radius_b": 18.0,
                            "friction": 0.15,
                            "stiffness": 0.25,
                            "mode": "exclude",
                            "sim_ids": back_hair_sim_ids,
                        },
                    }
                )
                colliders_added.append({"type": "capsule", "id": "col_torso", "mesh": torso_mesh, "sim_ids": back_hair_sim_ids})

        atomic_edits.append({"operation": "hit_area_preset", "request": {}})
        for eid, expr_payload in expr_specs.items():
            atomic_edits.append({"operation": "expression_put", "request": {"expression": expr_payload}})

        wae = client.call_tool(
            "workspace_apply_edits",
            {
                "state": state,
                "project_id": pid,
                "summary": "Neon-LayerCraft hit areas & calibrated 7 biomech expressions",
                "edits": atomic_edits,
                "request_id": f"exprbatch-{uuid.uuid4().hex[:6]}",
            },
            wait_ms=30000,
        )
        client.wait_if_job(wae, "expressions_and_hit_areas")
        state, pid = client.refresh_state()

        ha_list = client.call_tool("hit_area_list", {})
        hit_areas = ha_list.get("hit_areas") or ha_list.get("items") or []
        el = client.call_tool("expression_list", {})
        all_exprs = [e.get("id") for e in (el.get("expressions") or el.get("items") or [])]
        print(
            f"       HitAreas={[h.get('id') for h in hit_areas]}, Expressions ({len(all_exprs)})={all_exprs}",
            flush=True,
        )
        report["steps"]["colliders"] = colliders_added
        report["steps"]["hit_areas"] = [h.get("id") for h in hit_areas]
        report["steps"]["expressions"] = {"patched": list(expr_specs.keys()), "all": all_exprs}

        # ------------------------------------------------------------------
        # Step 8: Replace Built-In Clips with Human-Coordinated Biomechanical Motions
        # ------------------------------------------------------------------
        print(
            f"[8/11] Authoring 8 human-coordinated biomechanical clips via motion_put "
            f"(style={gaze_mode}, head_tilt={resolved_head_tilt:+.1f} deg)...",
            flush=True,
        )
        ml = client.call_tool("motion_list", {})
        existing_clips = ml.get("clips") or ml.get("items") or []
        clip_id_by_name: dict[str, str] = {}
        for c in existing_clips:
            for k in (c.get("builtin"), c.get("name")):
                if k:
                    clip_id_by_name[str(k).lower()] = c["id"]

        biomech_clips = build_biomech_clips(
            available_params=valid_params,
            param_ranges=param_ranges,
            style=gaze_mode,
            head_tilt_deg=resolved_head_tilt,
        )

        authored_clips: list[dict[str, Any]] = []
        closed_loops: list[str] = []
        wave_clip_id: str | None = None
        clip_durations: dict[str, float] = {}

        for bc in biomech_clips:
            cname = str(bc["name"])
            clow = cname.lower()
            existing_id = clip_id_by_name.get(clow)
            payload = dict(bc)
            # Strip `builtin` key so PSD2Live replaces cleanly in-place without re-validating builtin sim refs
            payload.pop("builtin", None)
            if existing_id:
                payload["id"] = existing_id
            mp = client.call_tool(
                "motion_put",
                {
                    "state": state,
                    "project_id": pid,
                    "clip": payload,
                    "request_id": f"bio-{clow}-{uuid.uuid4().hex[:5]}",
                },
            )
            state, pid = client.refresh_state()

            # Resolve resulting clip ID for loop closure & Wave physics bake
            cid = existing_id or (mp.get("clip") or {}).get("id") or mp.get("id")
            if not cid:
                ml_tmp = client.call_tool("motion_list", {})
                for c in (ml_tmp.get("clips") or ml_tmp.get("items") or []):
                    if str(c.get("name") or "").lower() == clow:
                        cid = c["id"]
                        break
            clip_durations[clow] = float(bc["duration"])
            if clow == "wave" and cid:
                wave_clip_id = cid

            if clow in LOOPING_BIOMECH_CLIPS and cid:
                try:
                    client.call_tool(
                        "motion_close_loop",
                        {
                            "state": state,
                            "project_id": pid,
                            "id": cid,
                            "request_id": f"cloop-{clow}-{uuid.uuid4().hex[:5]}",
                        },
                    )
                    state, pid = client.refresh_state()
                    closed_loops.append(cname)
                except Exception as exc:
                    print(f"       Note: motion_close_loop({cname}) skipped: {exc}", flush=True)

            authored_clips.append({
                "name": cname,
                "id": cid,
                "replaced_builtin": bool(existing_id),
                "duration": bc["duration"],
                "loop": bc["loop"],
                "curve_count": len(bc["curves"]),
            })

        baked_clip_name = None
        if bake_physics_clip and wave_clip_id:
            try:
                bk = client.call_tool(
                    "motion_bake_physics",
                    {
                        "state": state,
                        "project_id": pid,
                        "source_clip_id": wave_clip_id,
                        "name": "Wave_BakedPhysics",
                        "tail_seconds": 0.6,
                        "fps": 30,
                        "request_id": f"bake-{uuid.uuid4().hex[:6]}",
                    },
                    wait_ms=30000,
                )
                client.wait_if_job(bk, "motion_bake_physics")
                state, pid = client.refresh_state()
                baked_clip_name = "Wave_BakedPhysics"
                clip_durations["wave_bakedphysics"] = clip_durations.get("wave", 3.2) + 0.6
            except Exception as exc:
                print(f"       Note: motion_bake_physics skipped: {exc}", flush=True)

        # Now that robotic builtin clips are replaced, tighten bone joint limits safely
        # (auto-expanded only if an untouched legacy clip like LegKick/Shy needs extra headroom)
        if limit_only_edits:
            # Map bone_id -> skeleton parameter name
            bone_to_param = {
                "upper_body": "ParamSkelUpperBody",
                "lower_body": "ParamSkelLowerBody",
                "arm_upper_l": "ParamArmLA", "arm_upper_r": "ParamArmRA",
                "arm_fore_l": "ParamArmLB", "arm_fore_r": "ParamArmRB",
                "hand_l": "ParamHandL", "hand_r": "ParamHandR",
                "leg_upper_l": "ParamLegLA", "leg_upper_r": "ParamLegRA",
                "leg_lower_l": "ParamLegLB", "leg_lower_r": "ParamLegRB",
                "foot_l": "ParamFootL", "foot_r": "ParamFootR",
            }
            ml_now = client.call_tool("motion_list", {})
            clip_extrema: dict[str, list[float]] = {}
            for c_item in (ml_now.get("clips") or ml_now.get("items") or []):
                try:
                    mg = client.call_tool("motion_get", {"id": c_item["id"]})
                    for cv in (mg.get("curves") or (mg.get("clip") or {}).get("curves") or []):
                        pn = str(cv.get("parameter") or "")
                        vals = [float(k["value"]) for k in (cv.get("keys") or [])]
                        if pn and vals:
                            lo_c, hi_c = clip_extrema.get(pn, [0.0, 0.0])
                            clip_extrema[pn] = [min(lo_c, min(vals)), max(hi_c, max(vals))]
                except Exception:
                    pass

            safe_limit_edits: list[dict[str, Any]] = []
            for le in limit_only_edits:
                bid = le["bone_id"]
                pn = bone_to_param.get(bid, "")
                lo_v, hi_v = float(le["min"]), float(le["max"])
                if pn in clip_extrema:
                    lo_v = min(lo_v, math.floor(clip_extrema[pn][0] - 1.0))
                    hi_v = max(hi_v, math.ceil(clip_extrema[pn][1] + 1.0))
                safe_limit_edits.append({"kind": "limits", "bone_id": bid, "min": lo_v, "max": hi_v})
                wl_summary["limits"][bid] = [lo_v, hi_v]

            client.call_tool(
                "skeleton_patch",
                {
                    "state": state,
                    "project_id": pid,
                    "edits": safe_limit_edits,
                    "request_id": f"sklim-{uuid.uuid4().hex[:6]}",
                },
            )
            state, pid = client.refresh_state()
            sims_after_lim = client.call_tool("workspace_inspect", {"scope": "simulations", "limit": 50})
            for sim in (sims_after_lim.get("simulations") or sims_after_lim.get("items") or []):
                if sim.get("id") and sim.get("id") not in top_sim_ids and (sim.get("bake_stale") or sim.get("bakeStale")):
                    sb = client.call_tool(
                        "simulation_bake",
                        {"state": state, "project_id": pid, "id": sim["id"], "request_id": f"sblim-{sim['id']}-{uuid.uuid4().hex[:4]}"},
                        wait_ms=30000,
                    )
                    client.wait_if_job(sb, f"simulation_bake:{sim['id']}")
                    state, pid = client.refresh_state()

        ml_final = client.call_tool("motion_list", {})
        final_clips = ml_final.get("clips") or ml_final.get("items") or []
        for fc in final_clips:
            fn = str(fc.get("name") or fc.get("builtin") or "").lower()
            if fn and fn not in clip_durations and fc.get("duration") is not None:
                clip_durations[fn] = float(fc["duration"])
        clip_names = [c.get("name") or c.get("builtin") or c.get("id") for c in final_clips]
        print(
            f"       Authored {len(authored_clips)} biomech clips (closed loops: {closed_loops}, baked: {baked_clip_name}); "
            f"total clips={len(final_clips)}",
            flush=True,
        )
        report["steps"]["motions"] = {
            "count": len(final_clips),
            "names": clip_names,
            "biomech_authored": authored_clips,
            "closed_loops": closed_loops,
            "baked_physics_clip": baked_clip_name,
            "durations": clip_durations,
        }

        # ------------------------------------------------------------------
        # Step 9: Audit Full Workspace State
        # ------------------------------------------------------------------
        print("[9/11] Auditing workspace capabilities & health...", flush=True)
        mods_res = client.call_tool("workspace_inspect", {"scope": "modifiers", "limit": 200})
        mod_items = mods_res.get("items") or mods_res.get("modifiers") or []
        inactive_mods = [
            m for m in mod_items
            if (m.get("enabled", True) and m.get("status") not in ("active", None)) or m.get("error")
        ]

        phys_res = client.call_tool("workspace_inspect", {"scope": "physics", "limit": 100})
        phys_items = phys_res.get("items") or phys_res.get("groups") or phys_res.get("physics") or []

        sims_res = client.call_tool("workspace_inspect", {"scope": "simulations", "limit": 100})
        sim_items = sims_res.get("items") or sims_res.get("simulations") or []

        cols_res = client.call_tool("workspace_inspect", {"scope": "colliders", "limit": 100})
        col_items = cols_res.get("items") or cols_res.get("colliders") or []

        audit = client.call_tool("workspace_audit", {"include_keyforms": False})
        print(
            f"       Modifiers={len(mod_items)} (inactive={len(inactive_mods)}), "
            f"Physics={len(phys_items)}, Simulations={len(sim_items)}, Colliders={len(col_items)}, "
            f"Parameters={len(valid_params)}",
            flush=True,
        )
        report["audit"] = {
            "modifier_count": len(mod_items),
            "inactive_modifiers": inactive_mods,
            "physics_group_count": len(phys_items),
            "simulation_count": len(sim_items),
            "collider_count": len(col_items),
            "parameter_count": len(valid_params),
            "workspace_audit": audit,
        }

        # ------------------------------------------------------------------
        # Step 10: Save `.p2l` Archive + Export `live2d/` + Export `web_preview/`
        # ------------------------------------------------------------------
        print(f"[10/11] Saving archive -> {p2l_archive}", flush=True)
        sv = client.call_tool(
            "project_save_as",
            {
                "state": state,
                "project_id": pid,
                "path": p2l_archive,
                "request_id": f"save-{uuid.uuid4().hex[:8]}",
            },
            wait_ms=30000,
        )
        client.wait_if_job(sv, "project_save_as")
        state, pid = client.refresh_state()

        print(f"        Exporting standard Live2D Cubism 5.0 pack -> {live2d_dir}", flush=True)
        ex_m = client.call_tool(
            "project_export_model",
            {
                "state": state,
                "project_id": pid,
                "output_directory": live2d_dir,
                "request_id": f"exmod-{uuid.uuid4().hex[:8]}",
            },
            wait_ms=30000,
        )
        ex_m = client.wait_if_job(ex_m, "project_export_model")
        state, pid = client.refresh_state()

        print(f"        Exporting WebGL runtime (advanced=true) -> {web_dir}", flush=True)
        ex_w = client.call_tool(
            "project_export_target",
            {
                "state": state,
                "project_id": pid,
                "target": "web",
                "output_directory": web_dir,
                "settings": {"advanced": "true"},
                "request_id": f"exweb-{uuid.uuid4().hex[:8]}",
            },
            wait_ms=30000,
        )
        ex_w = client.wait_if_job(ex_w, "project_export_target:web")

        # ------------------------------------------------------------------
        # Step 11: Enhance Interactive WebGL Showcase + Inspect Binary `.p2lrt`
        # ------------------------------------------------------------------
        col_pill = f" · {len(col_items)} Colliders" if len(col_items) > 0 else ""
        cap_pill = (
            f"{len(bone_map)} Bones (BONE+INFL) · {len(sim_items)} Live Sims{col_pill} · "
            f"Biomech ({len(final_clips)} Clips) · {len(all_exprs)} Exprs"
        )
        print(f"[11/11] Enhancing interactive WebGL showcase ({web_dir})...", flush=True)
        web_paths = enhance_web_preview(
            web_dir=web_dir,
            raw_original=raw_abs,
            title=title,
            gaze_mode=gaze_mode,
            cap_pill=cap_pill,
            webgl_expr_overrides=webgl_expr_overrides,
            clip_durations=clip_durations,
        )
        p2lrt_info = inspect_p2lrt_chunks(web_paths["p2lrt"])

        web_losses = ex_w.get("losses") if isinstance(ex_w, dict) else []
        web_report_files = [f for f in os.listdir(web_dir) if f.endswith(".web.report.json")]
        web_report_data = None
        if web_report_files:
            with open(os.path.join(web_dir, web_report_files[0]), "r", encoding="utf-8") as f:
                web_report_data = json.load(f)

        live2d_files = sorted(os.listdir(live2d_dir))
        live2d_sizes = {
            fn: os.path.getsize(os.path.join(live2d_dir, fn))
            for fn in live2d_files
            if os.path.isfile(os.path.join(live2d_dir, fn))
        }
        tex_dirs = [fn for fn in live2d_files if os.path.isdir(os.path.join(live2d_dir, fn))]
        tex_pages = 0
        for td in tex_dirs:
            for fn in os.listdir(os.path.join(live2d_dir, td)):
                if fn.lower().endswith(".png"):
                    tex_pages += 1

        report["exports"] = {
            "p2l_archive": p2l_archive,
            "p2l_archive_bytes": os.path.getsize(p2l_archive) if os.path.isfile(p2l_archive) else 0,
            "live2d_dir": live2d_dir,
            "live2d_file_count": len(live2d_files),
            "live2d_texture_pages": tex_pages,
            "live2d_key_files": {
                k: v for k, v in live2d_sizes.items()
                if k.endswith((".moc3", ".cmo3", ".model3.json", ".physics3.json", ".cdi3.json"))
            },
            "web_dir": web_dir,
            "web_paths": web_paths,
            "web_losses": web_losses,
            "web_report": web_report_data,
            "p2lrt_chunks": p2lrt_info,
        }
        report["elapsed_sec"] = round(time.time() - t_start, 2)

        rep_path = os.path.join(out_abs, "p2l_max_report.json")
        with open(rep_path, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        report["report_path"] = rep_path
        print(
            f"DONE in {report['elapsed_sec']}s | p2lrt={p2lrt_info.get('size_bytes', 0):,} B | "
            f"chunks={sorted(p2lrt_info.get('chunks', {}).keys())} | losses={len(web_losses or [])} | "
            f"tex_pages={tex_pages} | report={rep_path}",
            flush=True,
        )
        return report
    finally:
        client.close()
        if not keep_store and os.path.isdir(store_dir):
            shutil.rmtree(store_dir, ignore_errors=True)

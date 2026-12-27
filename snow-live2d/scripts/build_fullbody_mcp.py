"""Build full-body skeleton + builtin motions (Wave, Crouch, WeightShift) via PSD2Live 4.1.1 headless MCP.

Uses PSD2Live's native MCP tools:
  - project_import_psd
  - workspace_inspect / layer_classify / rig_generate
  - skeleton_auto / skeleton_get / skeleton_enable / skeleton_pose
  - motion_seed_builtin (Wave, Crouch, WeightShift + Idle/Blink/Nod/Shake/Talk)
  - project_save_as / project_export_model / project_export_target (web with advanced=true)
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid


class P2LMcpClient:
    def __init__(self, p2l_exe: str, store_dir: str, idle_timeout: int = 300):
        os.makedirs(store_dir, exist_ok=True)
        self.proc = subprocess.Popen(
            [
                p2l_exe, "mcp",
                "--port", "0",
                "--shape", "flat",
                "--scope", "all",
                "--store", store_dir,
                "--no-register-instance",
                "--idle-timeout", str(idle_timeout),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.endpoint = None
        self.token = None
        self.session_id = None
        self._req_counter = 0

        t0 = time.time()
        while time.time() - t0 < 25:
            line = self.proc.stdout.readline()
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
            err = self.proc.stderr.read()
            self.close()
            raise RuntimeError(f"Failed to start p2l mcp: {err}")

        self._rpc("initialize", {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "snow-live2d-fullbody", "version": "1.0"},
        })

    def close(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except Exception:
                self.proc.kill()

    def _rpc(self, method: str, params: dict | None = None, timeout: float = 90.0):
        self._req_counter += 1
        payload = {"jsonrpc": "2.0", "id": self._req_counter, "method": method}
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
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"MCP HTTP {e.code}: {body}")

        if "data:" in raw and not raw.lstrip().startswith("{"):
            for l in raw.splitlines():
                if l.startswith("data:"):
                    raw = l[5:].strip()
                    break
        obj = json.loads(raw)
        if "error" in obj:
            raise RuntimeError(f"MCP RPC error ({method}): {obj['error']}")
        return obj.get("result", {})

    def call_tool(self, name: str, request_obj: dict, wait_ms: int | None = None):
        args = {"request": request_obj}
        if wait_ms is not None:
            args["wait_ms"] = wait_ms
        res = self._rpc("tools/call", {"name": name, "arguments": args}, timeout=120.0)
        is_err = res.get("isError", False)
        if isinstance(res.get("structuredContent"), dict):
            data = res["structuredContent"]
        else:
            content = res.get("content", [])
            text = ""
            for c in content:
                if c.get("type") == "text":
                    text += c.get("text", "")
            try:
                data = json.loads(text) if text.strip() else {}
            except Exception:
                data = {"raw_text": text}
        if is_err or data.get("ok") is False:
            raise RuntimeError(f"Tool {name} error: {json.dumps(data, ensure_ascii=False)[:1000]}")
        if isinstance(data.get("data"), dict):
            return data["data"]
        return data

    def wait_if_job(self, data: dict, label: str = ""):
        """If tool returned an async job handle, wait until terminal state."""
        print(f"      [job-check {label}] keys={list(data.keys())} sample={json.dumps(data, ensure_ascii=False)[:320]}")
        job_obj = data.get("job") if isinstance(data.get("job"), dict) else data
        job_id = job_obj.get("job_id") or job_obj.get("id")
        st = str(job_obj.get("status") or job_obj.get("state") or "").lower()
        # Only treat as job if job_id exists AND looks like a job response (has status/progress/kind or 'job' key)
        if not job_id or (not isinstance(data.get("job"), dict) and "status" not in data and "progress" not in data):
            return data
        for _ in range(60):
            if st in ("completed", "succeeded", "done", "finished"):
                return job_obj.get("result", data)
            if st in ("failed", "error", "cancelled", "canceled"):
                raise RuntimeError(f"Job {label} ({job_id}) failed: {json.dumps(data, ensure_ascii=False)[:1000]}")
            data = self.call_tool("job_wait", {"id": job_id, "timeout_ms": 20000})
            job_obj = data.get("job") if isinstance(data.get("job"), dict) else data
            st = str(job_obj.get("status") or job_obj.get("state") or "").lower()
            if st in ("completed", "succeeded", "done", "finished"):
                return job_obj.get("result", data)
        raise TimeoutError(f"Job {label} ({job_id}) timed out: {data}")


def _extract_state(data: dict, fallback_state: str, fallback_pid):
    st = data.get("state") or (data.get("result") or {}).get("state") or fallback_state
    pid = data.get("project_id")
    if pid is None:
        pid = (data.get("result") or {}).get("project_id", fallback_pid)
    return st, pid


def main():
    parser = argparse.ArgumentParser(description="Build full-body rig via PSD2Live 4.1.1 MCP")
    parser.add_argument("--p2l-exe", default=r"C:\Users\win\.gemini\antigravity\scratch\live2d-pipeline\psd2live\bin\p2l.exe")
    parser.add_argument("--psd", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--head-strength", type=float, default=0.55)
    parser.add_argument("--body-strength", type=float, default=0.70)
    args = parser.parse_args()

    psd_abs = os.path.abspath(args.psd)
    out_dir = os.path.abspath(args.out_dir)
    live2d_dir = os.path.join(out_dir, "live2d")
    web_dir = os.path.join(out_dir, "web_preview")
    p2l_archive = os.path.join(out_dir, os.path.splitext(os.path.basename(psd_abs))[0] + ".p2l")
    os.makedirs(live2d_dir, exist_ok=True)
    os.makedirs(web_dir, exist_ok=True)

    store_dir = os.path.join(tempfile.gettempdir(), "p2l_mcp_fullbody_" + uuid.uuid4().hex[:8])
    client = P2LMcpClient(args.p2l_exe, store_dir)
    summary = {"psd": psd_abs, "out_dir": out_dir}

    try:
        # 1. Inspect initial workspace state
        insp = client.call_tool("workspace_inspect", {"scope": "project"})
        print(f"      workspace_inspect raw keys={list(insp.keys())}: {json.dumps(insp, ensure_ascii=False)[:400]}")
        state, pid = _extract_state(insp, "", None)
        print(f"[1/8] Initial workspace: project_id={pid}, state={state}")

        # 2. Import PSD with full modifiers & skeleton motions enabled
        print(f"[2/8] Importing PSD: {psd_abs}")
        imp = client.call_tool("project_import_psd", {
            "path": psd_abs,
            "discard_unsaved": True,
            "modifiers": "custom",
            "preset": {
                "headStrength": args.head_strength,
                "bodyStrength": args.body_strength,
                "motionBasic": True,
                "motionSkeleton": True,
            },
            "request_id": f"imp-{uuid.uuid4().hex[:8]}",
            "project_id": pid,
            "state": state,
        }, wait_ms=30000)
        imp = client.wait_if_job(imp, "project_import_psd")
        insp = client.call_tool("workspace_inspect", {"scope": "project"})
        state, pid = insp["state"], insp["project_id"]
        print(f"      Imported project_id={pid}, state={state}")

        # 3. Inspect layers and ensure legwear-l/r and footwear-l/r have exact role + side
        layers_res = client.call_tool("workspace_inspect", {"scope": "layers", "limit": 100})
        layers = layers_res.get("layers") or layers_res.get("items") or []
        print(f"[3/8] Inspecting {len(layers)} source layers:")
        need_regen = False
        for lyr in layers:
            lid = lyr.get("id") or lyr.get("layer_id")
            lname = lyr.get("name", "")
            role = lyr.get("role", "")
            side = lyr.get("side", "")
            print(f"      - {lname:20s} id={lid} role={role} side={side}")
            low = lname.lower()
            expected = None
            if low == "legwear-l":
                expected = ("legwear", "left")
            elif low == "legwear-r":
                expected = ("legwear", "right")
            elif low == "footwear-l":
                expected = ("footwear", "left")
            elif low == "footwear-r":
                expected = ("footwear", "right")
            if expected and (role != expected[0] or side != expected[1]):
                print(f"        -> Reclassifying {lname} to role={expected[0]}, side={expected[1]}")
                cr = client.call_tool("layer_classify", {
                    "state": state,
                    "project_id": pid,
                    "layer_id": lid,
                    "role": expected[0],
                    "side": expected[1],
                    "request_id": f"cls-{uuid.uuid4().hex[:8]}",
                }, wait_ms=15000)
                cr = client.wait_if_job(cr, f"layer_classify:{lname}")
                insp = client.call_tool("workspace_inspect", {"scope": "project"})
                state, pid = insp["state"], insp["project_id"]
                need_regen = True

        if need_regen:
            print("      Regenerating rig after layer reclassification...")
            rg = client.call_tool("rig_generate", {
                "state": state,
                "project_id": pid,
                "request_id": f"rg-{uuid.uuid4().hex[:8]}",
            }, wait_ms=30000)
            rg = client.wait_if_job(rg, "rig_generate")
            insp = client.call_tool("workspace_inspect", {"scope": "project"})
            state, pid = insp["state"], insp["project_id"]

        # 4. Run skeleton_auto + inspect skeleton_get + ensure enabled
        print("[4/8] Running skeleton_auto...")
        sa = client.call_tool("skeleton_auto", {
            "state": state,
            "project_id": pid,
            "request_id": f"skauto-{uuid.uuid4().hex[:8]}",
        })
        state, pid = _extract_state(sa, state, pid)
        sk = client.call_tool("skeleton_get", {})
        spec = sk.get("spec") if isinstance(sk.get("spec"), dict) else sk
        if not spec.get("enabled", True):
            print("      Enabling skeleton via skeleton_enable...")
            se = client.call_tool("skeleton_enable", {
                "state": state,
                "project_id": pid,
                "enabled": True,
                "request_id": f"sken-{uuid.uuid4().hex[:8]}",
            })
            state, pid = _extract_state(se, state, pid)
            sk = client.call_tool("skeleton_get", {})
            spec = sk.get("spec") if isinstance(sk.get("spec"), dict) else sk

        bones = spec.get("bones") or []
        print(f"      Skeleton enabled={spec.get('enabled')}, total bones={len(bones)}:")
        for b in bones:
            print(
                f"        bone={b.get('id'):22s} parent={str(b.get('parent')):16s} "
                f"role={str(b.get('role')):14s} side={str(b.get('side')):6s} "
                f"head={b.get('head')} tail={b.get('tail')} drawables={b.get('drawables')}"
            )
        summary["skeleton"] = sk

        # 5. Test skeleton_pose (IK solve) on hand/arm & hip/leg bones to verify IK parameter output!
        print("[5/8] Testing skeleton_pose (IK verification)...")
        pose_tests = {}
        for b in bones:
            bid = b.get("id", "")
            role = str(b.get("role", "")).lower()
            side = str(b.get("side", "")).lower()
            tail = b.get("tail") or b.get("head")
            if not tail or len(tail) < 2:
                continue
            # Test waving right hand upward-outward via IK
            if role == "hand" and side == "right" and "wave_hand_r" not in pose_tests:
                tx, ty = float(tail[0]) - 60.0, float(tail[1]) - 260.0
                try:
                    pr = client.call_tool("skeleton_pose", {"bone_id": bid, "target": [tx, ty], "ik": True})
                    pose_tests["wave_hand_r"] = {"bone_id": bid, "target": [round(tx, 1), round(ty, 1)], "result": pr}
                    print(f"      IK pose test (wave_hand_r, {bid} -> {[round(tx,1), round(ty,1)]}): {json.dumps(pr, ensure_ascii=False)[:320]}")
                except Exception as ex:
                    print(f"      IK pose test ({bid}) warning: {ex}")
            # Test left hand raise via IK
            if role == "hand" and side == "left" and "raise_hand_l" not in pose_tests:
                tx, ty = float(tail[0]) + 60.0, float(tail[1]) - 180.0
                try:
                    pr = client.call_tool("skeleton_pose", {"bone_id": bid, "target": [tx, ty], "ik": True})
                    pose_tests["raise_hand_l"] = {"bone_id": bid, "target": [round(tx, 1), round(ty, 1)], "result": pr}
                    print(f"      IK pose test (raise_hand_l, {bid} -> {[round(tx,1), round(ty,1)]}): {json.dumps(pr, ensure_ascii=False)[:320]}")
                except Exception as ex:
                    print(f"      IK pose test ({bid}) warning: {ex}")
            # Test right foot crouch bend via IK
            if role == "foot" and side == "right" and "crouch_foot_r" not in pose_tests:
                tx, ty = float(tail[0]) - 15.0, float(tail[1]) - 90.0
                try:
                    pr = client.call_tool("skeleton_pose", {"bone_id": bid, "target": [tx, ty], "ik": True})
                    pose_tests["crouch_foot_r"] = {"bone_id": bid, "target": [round(tx, 1), round(ty, 1)], "result": pr}
                    print(f"      IK pose test (crouch_foot_r, {bid} -> {[round(tx,1), round(ty,1)]}): {json.dumps(pr, ensure_ascii=False)[:320]}")
                except Exception as ex:
                    print(f"      IK pose test ({bid}) warning: {ex}")
        summary["skeleton_pose_tests"] = pose_tests

        # 6. Seed builtin motions: Wave, Crouch, WeightShift (+ ensure Idle/Blink/Nod/Shake/Talk exist)
        print("[6/8] Seeding builtin full-body motions (Wave, Crouch, WeightShift)...")
        ml_before = client.call_tool("motion_list", {})
        existing_clips = ml_before.get("clips") or ml_before.get("motions") or []
        existing_names = {(c.get("builtin") or c.get("name") or c.get("id") or "").lower() for c in existing_clips}
        print(f"      Existing clips before seed: {[c.get('id') or c.get('name') for c in existing_clips]}")

        for bname in ("Wave", "Crouch", "WeightShift"):
            if bname.lower() in existing_names:
                print(f"      Builtin '{bname}' already exists; skipping seed.")
                continue
            sr = client.call_tool("motion_seed_builtin", {
                "state": state,
                "project_id": pid,
                "builtin": bname,
                "request_id": f"seed-{bname}-{uuid.uuid4().hex[:6]}",
            })
            state, pid = _extract_state(sr, state, pid)
            print(f"      Seeded builtin '{bname}': {json.dumps(sr, ensure_ascii=False)[:240]}")

        ml_after = client.call_tool("motion_list", {})
        all_clips = ml_after.get("clips") or ml_after.get("motions") or []
        print(f"      Final clips ({len(all_clips)}):")
        clip_details = {}
        for c in all_clips:
            cid = c.get("id") or c.get("name")
            print(f"        - id={cid} name={c.get('name')} builtin={c.get('builtin')} dur={c.get('duration')} loop={c.get('loop')}")
            if (c.get("builtin") or c.get("name") or "").lower() in ("wave", "crouch", "weightshift", "idle"):
                mg = client.call_tool("motion_get", {"id": cid})
                curves = mg.get("curves") or (mg.get("clip") or {}).get("curves") or []
                curve_params = [cv.get("parameter") or cv.get("id") for cv in curves]
                print(f"          curves ({len(curve_params)}): {curve_params}")
                clip_details[cid] = {"meta": c, "curve_params": curve_params}
        summary["clips"] = clip_details

        # Verify expressions & parameters intact
        exprs = client.call_tool("workspace_inspect", {"scope": "expressions", "limit": 50})
        params = client.call_tool("workspace_inspect", {"scope": "parameters", "limit": 200})
        print(f"      Expressions: {json.dumps(exprs, ensure_ascii=False)[:300]}")
        param_items = params.get("parameters") or params.get("items") or []
        print(f"      Total parameters: {len(param_items)}")
        summary["expressions"] = exprs
        summary["parameter_count"] = len(param_items)

        # 7. Save .p2l portable project archive
        print(f"[7/8] Saving project archive: {p2l_archive}")
        sv = client.call_tool("project_save_as", {
            "state": state,
            "project_id": pid,
            "path": p2l_archive,
            "request_id": f"save-{uuid.uuid4().hex[:8]}",
        }, wait_ms=30000)
        sv = client.wait_if_job(sv, "project_save_as")
        insp = client.call_tool("workspace_inspect", {"scope": "project"})
        state, pid = insp["state"], insp["project_id"]

        # 8. Export standard Live2D model (moc3/cmo3/motions/expressions) & WebGL preview (advanced=true)
        print(f"[8/8] Exporting standard Live2D model -> {live2d_dir}")
        ex_m = client.call_tool("project_export_model", {
            "state": state,
            "project_id": pid,
            "output_directory": live2d_dir,
            "request_id": f"exmod-{uuid.uuid4().hex[:8]}",
        }, wait_ms=30000)
        ex_m = client.wait_if_job(ex_m, "project_export_model")
        print(f"      Exported model result: {json.dumps(ex_m, ensure_ascii=False)[:400]}")

        print(f"      Exporting WebGL preview (advanced=true) -> {web_dir}")
        ex_w = client.call_tool("project_export_target", {
            "state": state,
            "project_id": pid,
            "target": "web",
            "output_directory": web_dir,
            "settings": {"advanced": "true"},
            "request_id": f"exweb-{uuid.uuid4().hex[:8]}",
        }, wait_ms=30000)
        ex_w = client.wait_if_job(ex_w, "project_export_target:web")
        print(f"      Exported web result: {json.dumps(ex_w, ensure_ascii=False)[:400]}")

        summary["export_model"] = ex_m
        summary["export_web"] = ex_w
        summary["p2l_archive"] = p2l_archive

        rep_path = os.path.join(out_dir, "fullbody_mcp_report.json")
        with open(rep_path, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
        print(f"Saved MCP build report: {rep_path}")
    finally:
        client.close()


if __name__ == "__main__":
    main()

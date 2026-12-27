#!/usr/bin/env python3
"""
Deterministic 60Hz-stepped Playwright WebGL Live2D frame & parameter capturer.
Captures live Rust-backed PSD2Live 4.1.1 animations directly on matching
obsidian dark studio background (#0B0F17) with real-time parameter telemetry.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any

from playwright.sync_api import sync_playwright


DARK_STUDIO_CSS = """
nav, #cap-badge, #hit-toast { display: none !important; }
html, body, main, .stage-shell {
  margin: 0 !important;
  padding: 0 !important;
  background: #0B0F17 !important;
  overflow: hidden !important;
}
"""


def _capture_sequence(
    page,
    out_frames_dir: Path,
    fps: int,
    duration_s: float,
    schedule: list[dict[str, Any]],
    clip_box: dict[str, int] | None = None,
    enable_look: bool = False,
) -> list[dict[str, Any]]:
    out_frames_dir.mkdir(parents=True, exist_ok=True)
    n_frames = int(round(duration_s * fps))
    substeps = max(1, int(round(60 / fps)))
    dt = 1.0 / (fps * substeps)

    # Reset cleanly to rest pose with deterministic stepping
    page.evaluate(
        """(enableLook) => {
            const p = window.__p2l;
            p.setAutoTick(false);
            p.setExpression("");
            p.setMouth(0);
            p.setLook(0, 0);
            p.player.behaviors(enableLook ? 4 : 0);
            p.player.play(null);
            for (let i = 0; i < 24; i++) p.stepFrame(1/60);
            if (typeof p.player.resetSimulation === 'function') {
                p.player.resetSimulation();
            }
            p.stepFrame(1/60);
        }""",
        enable_look,
    )

    # Sort schedule by time
    events = sorted(schedule, key=lambda e: float(e["t"]))
    ev_idx = 0
    current_label = ""
    telemetry: list[dict[str, Any]] = []

    for fi in range(n_frames):
        t = fi / fps
        while ev_idx < len(events) and float(events[ev_idx]["t"]) <= t + 1e-6:
            ev = events[ev_idx]
            ev_idx += 1
            if "label" in ev:
                current_label = str(ev["label"])
            page.evaluate(
                """(ev) => {
                    const p = window.__p2l;
                    if (ev.behaviors !== undefined) p.player.behaviors(ev.behaviors);
                    if (ev.clip !== undefined) {
                        if (ev.clip) p.setClip(ev.clip);
                        else p.player.play(null);
                    }
                    if (ev.expr !== undefined) p.setExpression(ev.expr);
                    if (ev.mouth !== undefined) p.setMouth(ev.mouth);
                    if (ev.look !== undefined) p.setLook(ev.look[0], ev.look[1]);
                    if (ev.wind !== undefined) p.setWind(ev.wind);
                }""",
                ev,
            )

        # Smooth gaze sweep if requested by continuous gaze function
        params = page.evaluate(
            """({substeps, dt}) => {
                const p = window.__p2l;
                for (let s = 0; s < substeps; s++) {
                    p.stepFrame(dt);
                }
                const v = p.getParamValues();
                return {
                    eyeL: +(v.ParamEyeLOpen ?? 1).toFixed(3),
                    eyeR: +(v.ParamEyeROpen ?? 1).toFixed(3),
                    mouth: +(v.ParamMouthOpenY ?? 0).toFixed(3),
                    ax: +(v.ParamAngleX ?? 0).toFixed(2),
                    ay: +(v.ParamAngleY ?? 0).toFixed(2),
                    az: +(v.ParamAngleZ ?? 0).toFixed(2),
                    bx: +(v.ParamBodyAngleX ?? 0).toFixed(2),
                    by: +(v.ParamBodyAngleY ?? 0).toFixed(2),
                    bz: +(v.ParamBodyAngleZ ?? 0).toFixed(2),
                    armRA: +(v.ParamSkelArmRA ?? 0).toFixed(2),
                    armRB: +(v.ParamSkelArmRB ?? 0).toFixed(2),
                    handR: +(v.ParamSkelHandR ?? 0).toFixed(2),
                    armLA: +(v.ParamSkelArmLA ?? 0).toFixed(2),
                    armLB: +(v.ParamSkelArmLB ?? 0).toFixed(2),
                    leg: +(v.ParamSkelWeightShift ?? 0).toFixed(3),
                    crouch: +(v.ParamSkelCrouch ?? 0).toFixed(3),
                };
            }""",
            {"substeps": substeps, "dt": dt},
        )
        params["t"] = round(t, 3)
        params["label"] = current_label
        telemetry.append(params)

        frame_path = out_frames_dir / f"f_{fi:04d}.jpg"
        shot_kwargs: dict[str, Any] = {"path": str(frame_path), "type": "jpeg", "quality": 93}
        if clip_box is not None:
            shot_kwargs["clip"] = clip_box
        page.screenshot(**shot_kwargs)

    return telemetry


def _find_chromium_exe() -> str | None:
    root = Path.home() / "AppData" / "Local" / "ms-playwright"
    if root.exists():
        cands = sorted(root.glob("chromium-*/chrome-win64/chrome.exe"), reverse=True)
        for c in cands:
            if c.exists():
                return str(c)
    return None


def capture_all_live2d(
    main_url: str,
    out_dir: Path,
    companion_url: str | None = None,
    fps: int = 30,
) -> dict[str, Any]:
    live_root = out_dir / "assets" / "live"
    live_root.mkdir(parents=True, exist_ok=True)

    result_meta: dict[str, Any] = {"fps": fps, "sequences": {}}

    with sync_playwright() as pw:
        exe = _find_chromium_exe()
        launch_kw: dict[str, Any] = {
            "headless": True,
            "args": [
                "--use-gl=angle",
                "--use-angle=swiftshader",
                "--enable-unsafe-swiftshader",
                "--ignore-gpu-blocklist",
            ],
        }
        if exe:
            launch_kw["executable_path"] = exe
        browser = pw.chromium.launch(**launch_kw)

        # --- 1. Main Character Expressions Close-Up (Stage 06: 9.0s @ 30fps = 270 frames) ---
        print(f"[capture] Opening main WebGL (Expressions Close-Up): {main_url}")
        page_expr = browser.new_page(viewport={"width": 1100, "height": 1520})
        page_expr.goto(main_url, wait_until="networkidle")
        page_expr.wait_for_function("() => window.__p2l && window.__p2l.ready === true", timeout=30000)
        page_expr.add_style_tag(content=DARK_STUDIO_CSS)
        # Wait 1 frame for resize
        page_expr.evaluate("() => { window.dispatchEvent(new Event('resize')); window.__p2l.stepFrame(1/60); }")

        expr_schedule = [
            {"t": 0.0, "label": "Neutral · 基准态", "clip": "Idle", "expr": "", "behaviors": 4, "look": [0.0, 0.0]},
            {"t": 1.1, "label": "Smile · 柔和微笑", "expr": "smile", "look": [0.18, 0.12]},
            {"t": 2.6, "label": "Angry · 清晰生气质感", "expr": "angry", "look": [-0.22, 0.08]},
            {"t": 4.2, "label": "Sleepy · 0% 漏光全闭眼", "expr": "sleepy", "look": [0.0, -0.15]},
            {"t": 5.9, "label": "Surprised · 灵动惊讶", "expr": "surprised", "look": [0.22, 0.25]},
            {"t": 7.3, "label": "Gaze Sweep · 视线跟随", "expr": "smile", "look": [-0.55, 0.35]},
            {"t": 8.1, "label": "Gaze Sweep · 视线跟随", "expr": "smile", "look": [0.55, 0.28]},
        ]
        # Crop upper body & face cleanly (700x760 centered on top half)
        expr_clip = {"x": 200, "y": 40, "width": 700, "height": 760}
        tel_expr = _capture_sequence(
            page_expr,
            live_root / "main_expr",
            fps=fps,
            duration_s=9.0,
            schedule=expr_schedule,
            clip_box=expr_clip,
            enable_look=True,
        )
        result_meta["sequences"]["main_expr"] = {
            "dir": "assets/live/main_expr",
            "frames": len(tel_expr),
            "w": expr_clip["width"],
            "h": expr_clip["height"],
            "telemetry": tel_expr,
        }
        page_expr.close()
        print(f"[capture] Captured main_expr: {len(tel_expr)} frames")

        # --- 2. Main Character Full-Body Biomechanics (Stage 07: 11.0s @ 30fps = 330 frames) ---
        print(f"[capture] Opening main WebGL (Full-Body Biomechanics): {main_url}")
        page_body = browser.new_page(viewport={"width": 840, "height": 1000})
        page_body.goto(main_url, wait_until="networkidle")
        page_body.wait_for_function("() => window.__p2l && window.__p2l.ready === true", timeout=30000)
        page_body.add_style_tag(content=DARK_STUDIO_CSS)
        page_body.evaluate("() => { window.dispatchEvent(new Event('resize')); window.__p2l.stepFrame(1/60); }")

        body_schedule = [
            {"t": 0.0, "label": "WeightShift · 重心对抗", "clip": "WeightShift", "expr": "smile", "behaviors": 0},
            {"t": 2.9, "label": "Wave · 柔美挥手 + 左臂平衡", "clip": "Wave", "expr": "smile", "behaviors": 0},
            {"t": 6.2, "label": "Cheer · 双臂流畅举升", "clip": "Cheer", "expr": "smile", "behaviors": 0},
            {"t": 8.7, "label": "Crouch · 髋铰链自然下蹲", "clip": "Crouch", "expr": "", "behaviors": 0},
        ]
        tel_body = _capture_sequence(
            page_body,
            live_root / "main_motion",
            fps=fps,
            duration_s=11.0,
            schedule=body_schedule,
            clip_box=None,
            enable_look=False,
        )
        result_meta["sequences"]["main_motion"] = {
            "dir": "assets/live/main_motion",
            "frames": len(tel_body),
            "w": 840,
            "h": 1000,
            "telemetry": tel_body,
        }
        print(f"[capture] Captured main_motion: {len(tel_body)} frames")

        # --- 3. Main Character Finale Clip (Stage 08 Left: 10.0s @ 30fps = 300 frames) ---
        finale_main_schedule = [
            {"t": 0.0, "label": "Wave · 裸臂流畅挥手", "clip": "Wave", "expr": "smile", "behaviors": 0},
            {"t": 3.4, "label": "WeightShift · 重心律动", "clip": "WeightShift", "expr": "shy", "behaviors": 0},
            {"t": 6.8, "label": "Cheer · 微笑欢呼", "clip": "Cheer", "expr": "smile", "behaviors": 0},
        ]
        tel_f_main = _capture_sequence(
            page_body,
            live_root / "finale_main",
            fps=fps,
            duration_s=10.0,
            schedule=finale_main_schedule,
            clip_box=None,
            enable_look=False,
        )
        result_meta["sequences"]["finale_main"] = {
            "dir": "assets/live/finale_main",
            "frames": len(tel_f_main),
            "w": 840,
            "h": 1000,
            "telemetry": tel_f_main,
        }
        page_body.close()
        print(f"[capture] Captured finale_main: {len(tel_f_main)} frames")

        # --- 4. Companion Character Finale Clip (Stage 08 Right: Sakura 10.0s @ 30fps = 300 frames) ---
        if companion_url:
            print(f"[capture] Opening companion WebGL (Finale): {companion_url}")
            page_comp = browser.new_page(viewport={"width": 840, "height": 1000})
            page_comp.goto(companion_url, wait_until="networkidle")
            page_comp.wait_for_function("() => window.__p2l && window.__p2l.ready === true", timeout=30000)
            page_comp.add_style_tag(content=DARK_STUDIO_CSS)
            page_comp.evaluate("() => { window.dispatchEvent(new Event('resize')); window.__p2l.stepFrame(1/60); }")

            finale_comp_schedule = [
                {"t": 0.0, "label": "Wave · 水手服长袖挥手", "clip": "Wave", "expr": "smile", "behaviors": 0},
                {"t": 3.4, "label": "Cheer · 双臂活力欢呼", "clip": "Cheer", "expr": "surprised", "behaviors": 0},
                {"t": 6.4, "label": "WeightShift · 百褶裙重心摆动", "clip": "WeightShift", "expr": "smile", "behaviors": 0},
            ]
            tel_f_comp = _capture_sequence(
                page_comp,
                live_root / "finale_companion",
                fps=fps,
                duration_s=10.0,
                schedule=finale_comp_schedule,
                clip_box=None,
                enable_look=False,
            )
            result_meta["sequences"]["finale_companion"] = {
                "dir": "assets/live/finale_companion",
                "frames": len(tel_f_comp),
                "w": 840,
                "h": 1000,
                "telemetry": tel_f_comp,
            }
            page_comp.close()
            print(f"[capture] Captured finale_companion: {len(tel_f_comp)} frames")

        browser.close()

    meta_path = out_dir / "live_telemetry.json"
    meta_path.write_text(json.dumps(result_meta, ensure_ascii=False), encoding="utf-8")
    print(f"[capture] Saved all live WebGL sequences + telemetry -> {meta_path}")
    return result_meta


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--main-url", required=True)
    ap.add_argument("--companion-url", default=None)
    ap.add_argument("--out-dir", required=True, type=Path)
    ap.add_argument("--fps", type=int, default=30)
    args = ap.parse_args()
    capture_all_live2d(args.main_url, args.out_dir, args.companion_url, args.fps)


if __name__ == "__main__":
    main()

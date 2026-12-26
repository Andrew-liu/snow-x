"""Deterministic 1080p 30fps side-by-side Live2D comparison MP4 recorder."""

import argparse
import math
import os
import shutil
import subprocess
import time
from PIL import Image
from playwright.sync_api import sync_playwright


def launch_browser(p):
    args = [
        "--use-gl=angle",
        "--use-angle=d3d11",
        "--enable-webgl",
        "--ignore-gpu-blocklist",
    ]
    for ch in ("chrome", "msedge", None):
        try:
            if ch:
                return p.chromium.launch(headless=True, channel=ch, args=args)
            return p.chromium.launch(headless=True, args=args)
        except Exception:
            continue
    raise RuntimeError("No Chrome/Edge/Playwright Chromium browser found.")


def wait_ready(page, url: str):
    page.goto(url, wait_until="networkidle")
    page.wait_for_function(
        "() => document.getElementById('live-frame')?.contentWindow?.__p2l?.ready === true",
        timeout=20000,
    )
    time.sleep(0.4)


def check_expression(url: str, expr: str, out_dir: str, mouth: float = 0.0):
    os.makedirs(out_dir, exist_ok=True)
    out_full = os.path.join(out_dir, f"_check_{expr or 'default'}_full.png")
    out_face = os.path.join(out_dir, f"_check_{expr or 'default'}_face.png")
    with sync_playwright() as p:
        browser = launch_browser(p)
        page = browser.new_page(viewport={"width": 1600, "height": 900})
        wait_ready(page, url)
        page.evaluate(
            """([expr, mouth]) => {
                const api = document.getElementById('live-frame').contentWindow.__p2l;
                api.setClip('');
                api.setMouth(mouth);
                api.setExpression(expr);
            }""",
            [expr, mouth],
        )
        time.sleep(0.8)
        page.screenshot(path=out_full)
        browser.close()
    im = Image.open(out_full)
    im.crop((980, 100, 1420, 520)).save(out_face)
    print(f"Saved QA screenshots: {out_full} | {out_face}")


def record_video(url: str, out_mp4: str, fps: int = 30, duration_s: float = 14.0, mouth: float = 1.0):
    out_dir = os.path.dirname(os.path.abspath(out_mp4))
    frames_dir = os.path.join(out_dir, "_video_frames_tmp")
    os.makedirs(frames_dir, exist_ok=True)

    total_frames = int(fps * duration_s)
    dt = 1.0 / fps

    try:
        with sync_playwright() as p:
            browser = launch_browser(p)
            page = browser.new_page(viewport={"width": 1920, "height": 1080})
            wait_ready(page, url)

            page.evaluate(
                """([mouth]) => {
                    const api = document.getElementById('live-frame').contentWindow.__p2l;
                    api.setAutoTick(false);
                    api.player.stop();
                    api.setClip('idle');
                    api.setExpression('');
                    api.setMouth(mouth);
                }""",
                [mouth],
            )

            for i in range(total_frames):
                t = i * dt
                body_boost = 0.0
                if t < 2.5:
                    badge, expr, clip, lx, ly = "待机呼吸 · Idle", "", "Idle", 0.0, 0.0
                elif t < 6.0:
                    badge, expr, clip = "视线与全身跟随 · Body & Gaze", "", "Idle"
                    body_boost = 1.0
                    u = (t - 2.5) / 3.5
                    angle = u * 2.0 * math.pi
                    lx = math.sin(angle) * 0.95
                    ly = math.sin(angle * 2.0) * 0.85
                elif t < 9.0:
                    badge, expr, clip = "生气表情 · Angry", "angry", "Idle"
                    body_boost = 0.4
                    u = (t - 6.0) / 3.0
                    lx = math.sin(u * math.pi) * 0.45
                    ly = math.sin(u * math.pi) * 0.35
                elif t < 11.5:
                    badge, expr = "微笑点头 · Smile & Nod", "smile"
                    clip = "Nod" if t < 10.7 else "Idle"
                    body_boost = 0.5
                    lx, ly = -0.25, 0.15
                else:
                    badge = "害羞表情 · Shy"
                    expr = "shy" if t < 13.0 else ""
                    clip, lx, ly = "Idle", 0.15, -0.1

                page.evaluate(
                    """([dt, badge, expr, clip, lx, ly, bodyBoost]) => {
                        const api = document.getElementById('live-frame').contentWindow.__p2l;
                        if (window.__lastBadge !== badge) { window.__setBadge(badge); window.__lastBadge = badge; }
                        if (window.__lastExpr !== expr) { api.setExpression(expr); window.__lastExpr = expr; }
                        if (window.__lastClip !== clip) { api.setClip(clip); window.__lastClip = clip; }
                        if (api.setBodyBoost) api.setBodyBoost(bodyBoost);
                        api.setLook(lx, ly);
                        api.stepFrame(dt);
                    }""",
                    [dt, badge, expr, clip, lx, ly, body_boost],
                )
                page.screenshot(path=os.path.join(frames_dir, f"frame_{i:04d}.png"))
                if (i + 1) % 60 == 0 or i == total_frames - 1:
                    print(f"Rendered {i + 1}/{total_frames} frames ({t:.1f}s)")
            browser.close()

        subprocess.run(
            [
                "ffmpeg", "-y",
                "-framerate", str(fps),
                "-i", os.path.join(frames_dir, "frame_%04d.png"),
                "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-crf", "18", "-preset", "medium", "-movflags", "+faststart",
                out_mp4,
            ],
            check=True,
        )
        print(f"Video saved: {out_mp4} ({os.path.getsize(out_mp4) / 1024 / 1024:.2f} MB)")
    finally:
        shutil.rmtree(frames_dir, ignore_errors=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Record 1080p Live2D side-by-side comparison MP4.")
    parser.add_argument("--url", required=True, help="URL to compare.html (e.g. http://127.0.0.1:8766/compare.html)")
    parser.add_argument("--out", required=True, help="Output MP4 path (or folder for --check-expr)")
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--duration", type=float, default=14.0)
    parser.add_argument("--mouth", type=float, default=1.0, help="Initial mouth opening 0.0..1.0")
    parser.add_argument("--check-expr", default=None, help="If set, only capture QA screenshot of this expression")
    args = parser.parse_args()
    if args.check_expr is not None:
        check_expression(args.url, args.check_expr, args.out, mouth=args.mouth)
    else:
        record_video(args.url, args.out, fps=args.fps, duration_s=args.duration, mouth=args.mouth)

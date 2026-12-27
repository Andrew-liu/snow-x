#!/usr/bin/env python3
"""
Reusable single-command CLI for generating @bitt1050228-style Dark-Studio
Rust Skill Showcase Videos + Interactive Web Stage for ANY character.

Usage:
  python engine/skill_showcase.py \
    --psd bench_dorothy_rs/dorothy_nostalgia_full.psd \
    --live2d-psd bench_dorothy_rs/dorothy_nostalgia_live2d_ready.psd \
    --manifest bench_dorothy_rs/manifest.json \
    --p2l-report bench_dorothy/p2l_max/p2l_max_report.json \
    --webgl-url http://127.0.0.1:8771/index.html \
    --companion-webgl-url http://127.0.0.1:8770/index.html \
    --companion-manifest bench_sakura_rs/manifest.json \
    --out-dir bench_dorothy/showcase
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


DEFAULT_PSD_PYTHON = Path(r"C:\Users\win\.gemini\antigravity\scratch\live2d-pipeline\see-through\.venv\Scripts\python.exe")


def _run(cmd: list[str], label: str):
    print(f"\n=== [{label}] ===")
    print(" ".join(cmd))
    subprocess.run(cmd, check=True)


def main():
    ap = argparse.ArgumentParser(description="Generate @bitt1050228-style Rust snow-live2d skill showcase (interactive HTML + 1080p MP4)")
    ap.add_argument("--psd", required=True, type=Path, help="Rust full multi-layer PSD (*_full.psd)")
    ap.add_argument("--live2d-psd", type=Path, default=None, help="Rust Live2D-ready PSD (*_live2d_ready.psd)")
    ap.add_argument("--manifest", required=True, type=Path, help="Rust manifest.json")
    ap.add_argument("--p2l-report", type=Path, default=None, help="PSD2Live p2l_max_report.json")
    ap.add_argument("--webgl-url", required=True, help="Running WebGL preview URL (e.g. http://127.0.0.1:8771/index.html)")
    ap.add_argument("--companion-webgl-url", default=None, help="Optional second character WebGL URL for universality finale")
    ap.add_argument("--companion-manifest", type=Path, default=None, help="Optional second character manifest.json")
    ap.add_argument("--out-dir", required=True, type=Path, help="Output directory for showcase web app + MP4")
    ap.add_argument("--mp4-name", default="skill_showcase_1080p.mp4", help="Output MP4 filename")
    ap.add_argument("--duration", type=float, default=77.0)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--psd-python", type=Path, default=DEFAULT_PSD_PYTHON, help="Python interpreter with psd_tools installed")
    ap.add_argument("--skip-extract", action="store_true")
    ap.add_argument("--skip-capture", action="store_true")
    ap.add_argument("--skip-audio", action="store_true")
    args = ap.parse_args()

    here = Path(__file__).resolve().parent / "showcase"
    psd_py = str(args.psd_python) if args.psd_python.exists() else sys.executable
    main_py = sys.executable

    args.out_dir.mkdir(parents=True, exist_ok=True)
    audio_wav = args.out_dir / "audio" / "bgm_sfx.wav"
    out_mp4 = args.out_dir / args.mp4_name

    if not args.skip_extract:
        cmd = [
            psd_py, str(here / "extract_assets.py"),
            "--psd", str(args.psd),
            "--manifest", str(args.manifest),
            "--out-dir", str(args.out_dir),
        ]
        if args.live2d_psd:
            cmd += ["--live2d-psd", str(args.live2d_psd)]
        if args.p2l_report:
            cmd += ["--p2l-report", str(args.p2l_report)]
        if args.companion_manifest:
            cmd += ["--companion-manifest", str(args.companion_manifest)]
        _run(cmd, "1/4 Extract Rust PSD Layers & Rig Telemetry")

    if not args.skip_audio:
        _run(
            [main_py, str(here / "synth_audio.py"), "--duration", str(args.duration), "--out", str(audio_wav)],
            "2/4 Synthesize Dark-Studio Electronic BGM + Micro-SFX",
        )

    if not args.skip_capture:
        cmd = [
            main_py, str(here / "capture_webgl.py"),
            "--main-url", args.webgl_url,
            "--out-dir", str(args.out_dir),
            "--fps", str(args.fps),
        ]
        if args.companion_webgl_url:
            cmd += ["--companion-url", args.companion_webgl_url]
        _run(cmd, "3/4 Capture Deterministic 60Hz Live WebGL Sequences")

    _run(
        [
            main_py, str(here / "build_showcase.py"),
            "--out-dir", str(args.out_dir),
            "--out-mp4", str(out_mp4),
            "--audio", str(audio_wav),
            "--duration", str(args.duration),
            "--fps", str(args.fps),
        ],
        "4/4 Build Interactive HTML5 Studio & Render 1080p MP4",
    )


if __name__ == "__main__":
    main()

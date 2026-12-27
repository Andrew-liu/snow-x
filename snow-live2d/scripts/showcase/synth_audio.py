#!/usr/bin/env python3
"""
Procedural dark-studio cyber-electronic BGM + subtle UI micro-SFX synthesizer.
108 BPM atmospheric minimalist electronic groove + synchronized stage whooshes
& delicate crystalline fly-out ticks, mastered to -14 LUFS via FFmpeg.
Zero external copyright dependencies — 100% reproducible inside the skill.
"""
from __future__ import annotations

import argparse
import math
import subprocess
import wave
from pathlib import Path

import numpy as np


def _adsr(n: int, sr: int, a: float, d: float, s: float, r: float) -> np.ndarray:
    env = np.zeros(n, dtype=np.float32)
    na = max(1, int(a * sr))
    nd = max(1, int(d * sr))
    nr = max(1, int(r * sr))
    ns = max(0, n - na - nd - nr)
    idx = 0
    if na > 0:
        end = min(n, idx + na)
        env[idx:end] = np.linspace(0.0, 1.0, end - idx, dtype=np.float32)
        idx = end
    if idx < n and nd > 0:
        end = min(n, idx + nd)
        env[idx:end] = np.linspace(1.0, s, end - idx, dtype=np.float32)
        idx = end
    if idx < n and ns > 0:
        end = min(n, idx + ns)
        env[idx:end] = s
        idx = end
    if idx < n:
        env[idx:n] = np.linspace(env[max(0, idx - 1)], 0.0, n - idx, dtype=np.float32)
    return env


def _midi_to_hz(m: float) -> float:
    return 440.0 * (2.0 ** ((m - 69.0) / 12.0))


def synthesize_audio(
    duration_s: float,
    out_wav: Path,
    stage_times: list[float] | None = None,
    tick_times: list[float] | None = None,
    sr: int = 48000,
) -> Path:
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    n_total = int(math.ceil(duration_s * sr))
    rng = np.random.default_rng(20261227)

    left = np.zeros(n_total, dtype=np.float32)
    right = np.zeros(n_total, dtype=np.float32)

    bpm = 108.0
    beat = 60.0 / bpm
    step16 = beat / 4.0

    # Sophisticated dark-ambient minor chord progression (D minor 9 -> Bb maj7 -> F maj9 -> C add9)
    chords = [
        [50, 57, 60, 64, 69],  # Dm9
        [46, 53, 57, 62, 65],  # BbMaj7
        [41, 48, 52, 57, 60],  # FMaj9
        [48, 55, 59, 62, 67],  # Cadd9/maj7
    ]
    bar_s = beat * 4.0
    n_bars = int(math.ceil(duration_s / bar_s))

    # 1. Warm obsidian synth pad (stereo detuned sines + soft triangle)
    for b in range(n_bars):
        t0 = b * bar_s
        s0 = int(t0 * sr)
        n = min(n_total - s0, int((bar_s + 0.35) * sr))
        if n <= 0:
            break
        tt = np.arange(n, dtype=np.float32) / sr
        env = _adsr(n, sr, 0.45, 0.50, 0.72, 0.65)
        # Subtle energy lift in live-action acts (after t=44s)
        energy = 1.15 if 43.0 <= t0 < 74.0 else 0.92
        chord = chords[b % len(chords)]
        pad_l = np.zeros(n, dtype=np.float32)
        pad_r = np.zeros(n, dtype=np.float32)
        for ci, midi in enumerate(chord):
            f = _midi_to_hz(midi)
            detune = 0.0022 * (1 if ci % 2 == 0 else -1)
            w_l = np.sin(2.0 * np.pi * f * (1.0 + detune) * tt) + 0.18 * np.sin(4.0 * np.pi * f * tt)
            w_r = np.sin(2.0 * np.pi * f * (1.0 - detune) * tt) + 0.18 * np.sin(4.0 * np.pi * f * tt)
            pan = 0.35 + 0.30 * (ci / max(1, len(chord) - 1))
            pad_l += w_l * (1.0 - pan)
            pad_r += w_r * pan
        gain = 0.065 * energy
        left[s0 : s0 + n] += pad_l * env * gain
        right[s0 : s0 + n] += pad_r * env * gain

        # 2. Deep sub-bass pulse on beats 1 and 3 (tight, warm, studio-clean)
        bass_midi = chord[0] - 12
        bf = _midi_to_hz(bass_midi)
        for sub_beat in (0.0, 2.0, 3.5):
            if sub_beat == 3.5 and b % 2 == 0:
                continue
            ts = t0 + sub_beat * beat
            if ts >= duration_s - 2.0:
                continue
            bs0 = int(ts * sr)
            bn = min(n_total - bs0, int(beat * 1.4 * sr))
            if bn <= 0:
                continue
            btt = np.arange(bn, dtype=np.float32) / sr
            benv = _adsr(bn, sr, 0.015, 0.20, 0.55, 0.25)
            bw = np.sin(2.0 * np.pi * bf * btt) + 0.22 * np.sin(4.0 * np.pi * bf * btt)
            left[bs0 : bs0 + bn] += bw * benv * 0.14
            right[bs0 : bs0 + bn] += bw * benv * 0.14

        # 3. Delicate glassy arpeggio (16th notes with stereo ping-pong)
        arp_notes = [chord[1] + 12, chord[2] + 12, chord[3] + 12, chord[4] + 12, chord[3] + 12, chord[2] + 12]
        for st in range(16):
            if st % 2 == 1 and t0 < 7.0:
                continue  # gentle intro
            ta = t0 + st * step16
            if ta >= duration_s - 2.2:
                continue
            as0 = int(ta * sr)
            an = min(n_total - as0, int(0.32 * sr))
            if an <= 0:
                continue
            att = np.arange(an, dtype=np.float32) / sr
            af = _midi_to_hz(arp_notes[(st + b) % len(arp_notes)])
            aenv = np.exp(-att * 11.5).astype(np.float32) * (1.0 - np.exp(-att * 240.0))
            aw = np.sin(2.0 * np.pi * af * att) + 0.25 * np.sin(4.0 * np.pi * af * att) * np.exp(-att * 18.0)
            vel = 0.048 if (st % 4 == 0) else 0.028
            if 43.0 <= ta < 74.0:
                vel *= 1.22
            pan = 0.25 if (st % 2 == 0) else 0.75
            left[as0 : as0 + an] += aw * aenv * vel * (1.0 - pan)
            right[as0 : as0 + an] += aw * aenv * vel * pan

        # 4. Soft studio electronic percussion (kick + crisp micro hi-hat after t=7s)
        if t0 >= 6.5 and t0 < duration_s - 3.0:
            for kbeat in (0.0, 2.0):
                tk = t0 + kbeat * beat
                ks0 = int(tk * sr)
                kn = min(n_total - ks0, int(0.18 * sr))
                if kn > 0:
                    ktt = np.arange(kn, dtype=np.float32) / sr
                    f_sweep = 48.0 + 95.0 * np.exp(-ktt * 34.0)
                    phase = 2.0 * np.pi * np.cumsum(f_sweep) / sr
                    kenv = np.exp(-ktt * 16.0).astype(np.float32)
                    kick = np.sin(phase) * kenv * 0.16
                    left[ks0 : ks0 + kn] += kick
                    right[ks0 : ks0 + kn] += kick

            for hstep in range(16):
                if hstep % 2 == 0 and hstep % 4 != 2:
                    continue
                th = t0 + hstep * step16
                hs0 = int(th * sr)
                hn = min(n_total - hs0, int(0.035 * sr))
                if hn > 0:
                    htt = np.arange(hn, dtype=np.float32) / sr
                    noise = rng.normal(0.0, 1.0, hn).astype(np.float32)
                    # Simple high-pass difference for crisp silky hi-hat
                    hp = np.diff(noise, prepend=0.0)
                    henv = np.exp(-htt * 95.0).astype(np.float32)
                    hg = 0.022 if hstep % 4 == 2 else 0.011
                    left[hs0 : hs0 + hn] += hp * henv * hg
                    right[hs0 : hs0 + hn] += hp * henv * hg

    # 5. Synchronized stage-transition harmonic air whooshes
    if stage_times is None:
        stage_times = [0.0, 7.0, 16.0, 26.0, 35.0, 44.0, 53.0, 64.0, 74.0]
    for st in stage_times:
        if st <= 0.1 or st >= duration_s - 0.5:
            continue
        t_start = max(0.0, st - 0.25)
        ws0 = int(t_start * sr)
        wn = min(n_total - ws0, int(0.75 * sr))
        if wn <= 0:
            continue
        wtt = np.arange(wn, dtype=np.float32) / sr
        wenv = np.sin(np.pi * (wtt / max(1e-4, wtt[-1]))) ** 2
        # Soft filtered shimmer chord
        shimmer = (
            np.sin(2.0 * np.pi * (587.33 + 120.0 * wtt) * wtt)
            + 0.6 * np.sin(2.0 * np.pi * (880.0 + 180.0 * wtt) * wtt)
        ) * 0.038 * wenv
        left[ws0 : ws0 + wn] += shimmer
        right[ws0 : ws0 + wn] += shimmer

    # 6. Delicate crystalline UI card fly-out micro-ticks
    if tick_times is None:
        tick_times = []
        # Populate ticks for Stages 02A (7..15), 02B (16..25), 02C (26..34)
        for seg_start in (7.4, 16.4, 26.4):
            for k in range(16):
                tick_times.append(seg_start + k * 0.36)
    for idx_t, tt0 in enumerate(tick_times):
        if tt0 < 0.0 or tt0 >= duration_s - 0.2:
            continue
        ts0 = int(tt0 * sr)
        tn = min(n_total - ts0, int(0.065 * sr))
        if tn <= 0:
            continue
        ttt = np.arange(tn, dtype=np.float32) / sr
        tf = 1760.0 + (idx_t % 8) * 110.0
        tenv = np.exp(-ttt * 72.0).astype(np.float32)
        tick = np.sin(2.0 * np.pi * tf * ttt) * tenv * 0.026
        pan = 0.25 if (idx_t % 2 == 0) else 0.75
        left[ts0 : ts0 + tn] += tick * (1.0 - pan)
        right[ts0 : ts0 + tn] += tick * pan

    # Global smooth fade-in (0.8s) and fade-out (2.4s)
    fi = min(n_total, int(0.8 * sr))
    left[:fi] *= np.linspace(0.0, 1.0, fi, dtype=np.float32)
    right[:fi] *= np.linspace(0.0, 1.0, fi, dtype=np.float32)
    fo = min(n_total, int(2.4 * sr))
    left[-fo:] *= np.linspace(1.0, 0.0, fo, dtype=np.float32)
    right[-fo:] *= np.linspace(1.0, 0.0, fo, dtype=np.float32)

    # Soft peak limit & save raw WAV, then normalize to -14 LUFS via FFmpeg
    stereo = np.stack([left, right], axis=1)
    peak = float(np.max(np.abs(stereo))) + 1e-6
    if peak > 0.88:
        stereo *= 0.88 / peak
    pcm = np.clip(stereo * 32767.0, -32767, 32767).astype(np.int16)

    raw_wav = out_wav.with_name(out_wav.stem + "_raw.wav")
    with wave.open(str(raw_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())

    try:
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(raw_wav),
                "-af",
                "loudnorm=I=-14:TP=-1.0:LRA=9",
                "-ar",
                str(sr),
                "-c:a",
                "pcm_s16le",
                str(out_wav),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        raw_wav.unlink(missing_ok=True)
    except Exception:
        raw_wav.replace(out_wav)

    print(f"[audio] Synthesized {duration_s:.1f}s dark-studio electronic BGM + SFX -> {out_wav}")
    return out_wav


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--duration", type=float, default=77.0)
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args()
    synthesize_audio(args.duration, args.out)


if __name__ == "__main__":
    main()

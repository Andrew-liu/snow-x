#!/usr/bin/env python3
"""
Generates the @bitt1050228-style Dark-Studio Interactive + Deterministic HTML5
Showcase (index.html) AND renders the 1080p 30fps MP4 + 16-frame QA contact sheet
using Playwright + FFmpeg image2pipe.
"""
from __future__ import annotations

import argparse
import functools
import http.server
import json
import math
import socketserver
import subprocess
import threading
import time
from pathlib import Path

from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright


SHOWCASE_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="data:,">
<title>snow-live2d · Rust Neon-LayerCraft Skill Showcase</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body {
    width: 100%; height: 100%;
    background: #070A10;
    color: #F3F4F6;
    font-family: "Microsoft YaHei", "PingFang SC", "Segoe UI", system-ui, sans-serif;
    overflow: hidden;
    display: flex; align-items: center; justify-content: center;
  }
  .viewport {
    position: relative;
    width: 100vw; height: 100vh;
    display: flex; align-items: center; justify-content: center;
  }
  canvas#stage {
    width: 100%; height: 100%;
    max-width: calc(100vh * 16 / 9);
    max-height: calc(100vw * 9 / 16);
    background: #0A0E16;
    display: block;
    box-shadow: 0 24px 80px rgba(0, 0, 0, 0.72);
  }
  body.render-mode canvas#stage {
    width: 1920px; height: 1080px;
    max-width: none; max-height: none;
    box-shadow: none;
  }
  body.render-mode #player-hud { display: none !important; }
  #player-hud {
    position: fixed;
    bottom: 18px; left: 50%;
    transform: translateX(-50%);
    z-index: 20;
    background: rgba(11, 15, 23, 0.88);
    border: 1px solid rgba(229, 181, 103, 0.28);
    border-radius: 14px;
    padding: 10px 16px;
    display: flex; flex-direction: column; gap: 8px;
    backdrop-filter: blur(12px);
    min-width: 780px; max-width: 94vw;
    box-shadow: 0 12px 40px rgba(0, 0, 0, 0.65);
    transition: opacity 0.2s;
  }
  .hud-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .hud-btn {
    background: rgba(255,255,255,0.06);
    border: 1px solid rgba(255,255,255,0.14);
    color: #E5E7EB;
    padding: 5px 11px;
    border-radius: 7px;
    font-size: 12px; font-weight: 600;
    cursor: pointer;
    transition: all 0.14s;
  }
  .hud-btn:hover { background: rgba(229,181,103,0.18); border-color: #E5B567; color: #FFF; }
  .hud-btn.active { background: #E5B567; border-color: #E5B567; color: #0B0F17; }
  #scrubber { flex: 1; accent-color: #E5B567; cursor: pointer; }
  #tc { font-family: "Consolas", monospace; font-size: 12px; color: #E5B567; min-width: 112px; text-align: right; }
  #loading-mask {
    position: fixed; inset: 0; z-index: 40;
    background: #0A0E16;
    display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 12px;
    font-size: 15px; color: #E5B567; letter-spacing: 0.06em;
  }
</style>
</head>
<body>
<div id="loading-mask">LOADING RUST 232-LAYER STUDIO ASSETS...</div>
<div class="viewport">
  <canvas id="stage" width="1920" height="1080"></canvas>
</div>
<div id="player-hud">
  <div class="hud-row">
    <button class="hud-btn active" id="btn-play">Pause</button>
    <input id="scrubber" type="range" min="0" max="77" step="0.033" value="0">
    <span id="tc">00:00.0 / 01:17.0</span>
  </div>
  <div class="hud-row" id="stage-jumps"></div>
</div>
<audio id="bgm" preload="none"></audio>

<script>
const W = 1920, H = 1080;
const TOTAL_DUR = 77.0;
const IS_RENDER = new URLSearchParams(location.search).get("render") === "1";
if (IS_RENDER) document.body.classList.add("render-mode");

const STAGES = [
  { id: "pano",  t0: 0.0,  t1: 7.0,  code: "01", title: "全图层全景矩阵", sub: "232 独立图层 · Rust 原生引擎一键精拆" },
  { id: "hair",  t0: 7.0,  t1: 16.0, code: "02", title: "后发与飘带精拆", sub: "01_BackHair · 36 层 · base / shade / highlight / ink" },
  { id: "head",  t0: 16.0, t1: 26.0, code: "03", title: "面部与五官精拆", sub: "07_Face · 08_Eyes · 09_Mouth · 11_FrontHair · 72 层" },
  { id: "body",  t0: 26.0, t1: 35.0, code: "04", title: "肢体与服饰裙摆", sub: "04_Arms · 05_Torso_Skirt · 03_Legs_Feet · 96 层" },
  { id: "rust",  t0: 35.0, t1: 44.0, code: "05", title: "Rust 引擎核心与骨架", sub: "圆柱净肤去点点 · 99.54% 像素级自检 · 18 枢轴 0.80×W DQS" },
  { id: "expr",  t0: 44.0, t1: 53.0, code: "06", title: "零瑕疵表情与视线", sub: "Rust PSD → PSD2Live 4.1.1 实时 WebGL 实拍" },
  { id: "bio",   t0: 53.0, t1: 64.0, code: "07", title: "人体生物力学全身联动", sub: "Contrapposto 重心对抗 · 肩主导柔美挥手 · LiveSim 物理" },
  { id: "dual",  t0: 64.0, t1: 74.0, code: "08", title: "双角色通用实测收官", sub: "Dorothy（裸臂长裙 232 层） × Sakura（水手服长袖 201 层）" },
  { id: "outro", t0: 74.0, t1: 77.0, code: "09", title: "snow-live2d · Rust 全闭环", sub: "单张立绘 → Rust 8s 精拆 → 99.5%+ 还原 → 自动绑骨 → Live2D" },
];

const canvas = document.getElementById("stage");
const ctx = canvas.getContext("2d", { alpha: false });

const C = {
  bg: "#0A0E16",
  bgCard: "#121824",
  bgMask: "#0D111A",
  parchment: "#D7D2C5",
  gold: "#E5B567",
  goldSoft: "rgba(229, 181, 103, 0.32)",
  cyan: "#38BDF8",
  mint: "#4ADE80",
  rose: "#FB7185",
  text: "#F3F4F6",
  muted: "#94A3B8",
  border: "rgba(255, 255, 255, 0.10)",
};

const FONT_UI = '"Microsoft YaHei", "PingFang SC", "Segoe UI", sans-serif';
const FONT_MONO = '"Consolas", "JetBrains Mono", monospace';

let DATA = null;
let LIVE = null;
const IMG_CACHE = new Map();
const LIVE_CACHE = new Map();

function clamp01(v) { return Math.max(0, Math.min(1, v)); }
function lerp(a, b, t) { return a + (b - a) * t; }
function easeOutCubic(t) { t = clamp01(t); return 1 - Math.pow(1 - t, 3); }
function easeInOutCubic(t) { t = clamp01(t); return t < 0.5 ? 4*t*t*t : 1 - Math.pow(-2*t + 2, 3) / 2; }
function easeOutQuart(t) { t = clamp01(t); return 1 - Math.pow(1 - t, 4); }

function loadImage(src) {
  if (!src) return Promise.resolve(null);
  if (IMG_CACHE.has(src)) return Promise.resolve(IMG_CACHE.get(src));
  return new Promise((resolve) => {
    const im = new Image();
    im.onload = () => { IMG_CACHE.set(src, im); resolve(im); };
    im.onerror = () => resolve(null);
    im.src = src;
  });
}

async function ensureLiveFrame(seqName, frameIdx) {
  const seq = LIVE?.sequences?.[seqName];
  if (!seq || seq.frames <= 0) return null;
  const idx = Math.max(0, Math.min(seq.frames - 1, Math.floor(frameIdx)));
  const key = `${seqName}:${idx}`;
  if (LIVE_CACHE.has(key)) return LIVE_CACHE.get(key);
  const src = `${seq.dir}/f_${String(idx).padStart(4, "0")}.jpg`;
  const im = await loadImage(src);
  if (im) {
    LIVE_CACHE.set(key, im);
    // Keep cache bounded during long interactive sessions
    if (LIVE_CACHE.size > 160) {
      const firstKey = LIVE_CACHE.keys().next().value;
      LIVE_CACHE.delete(firstKey);
    }
  }
  return im;
}

function getLiveFrameSync(seqName, frameIdx) {
  const seq = LIVE?.sequences?.[seqName];
  if (!seq || seq.frames <= 0) return null;
  const idx = Math.max(0, Math.min(seq.frames - 1, Math.floor(frameIdx)));
  const key = `${seqName}:${idx}`;
  if (LIVE_CACHE.has(key)) return LIVE_CACHE.get(key);
  // Kick async preload for interactive playback
  ensureLiveFrame(seqName, idx);
  // Return nearest cached frame if available
  for (let d = 1; d <= 4; d++) {
    if (LIVE_CACHE.has(`${seqName}:${idx - d}`)) return LIVE_CACHE.get(`${seqName}:${idx - d}`);
  }
  return null;
}

function roundRectPath(x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.lineTo(x + w - r, y);
  ctx.quadraticCurveTo(x + w, y, x + w, y + r);
  ctx.lineTo(x + w, y + h - r);
  ctx.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
  ctx.lineTo(x + r, y + h);
  ctx.quadraticCurveTo(x, y + h, x, y + h - r);
  ctx.lineTo(x, y + r);
  ctx.quadraticCurveTo(x, y, x + r, y);
  ctx.closePath();
}

function drawContain(img, x, y, w, h, pad = 6) {
  if (!img || !img.width || !img.height) return;
  const iw = w - pad * 2, ih = h - pad * 2;
  const s = Math.min(iw / img.width, ih / img.height);
  const dw = img.width * s, dh = img.height * s;
  ctx.drawImage(img, x + (w - dw) * 0.5, y + (h - dh) * 0.5, dw, dh);
}

function drawCover(img, x, y, w, h, yBias = 0.5) {
  if (!img || !img.width || !img.height) return;
  const s = Math.max(w / img.width, h / img.height);
  const dw = img.width * s, dh = img.height * s;
  ctx.save();
  ctx.beginPath(); ctx.rect(x, y, w, h); ctx.clip();
  ctx.drawImage(img, x + (w - dw) * 0.5, y + (h - dh) * yBias, dw, dh);
  ctx.restore();
}

function fmtTime(s) {
  const m = Math.floor(s / 60);
  const rem = s - m * 60;
  return `${String(m).padStart(2, "0")}:${rem < 10 ? "0" : ""}${rem.toFixed(1)}`;
}

function drawBackground() {
  const g = ctx.createRadialGradient(W * 0.5, H * 0.45, 60, W * 0.5, H * 0.5, W * 0.72);
  g.addColorStop(0, "#121826");
  g.addColorStop(0.58, "#0A0E16");
  g.addColorStop(1, "#06080D");
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, W, H);

  // Subtle architectural studio grid
  ctx.strokeStyle = "rgba(255,255,255,0.022)";
  ctx.lineWidth = 1;
  ctx.beginPath();
  for (let gx = 0; gx < W; gx += 96) { ctx.moveTo(gx, 58); ctx.lineTo(gx, H - 44); }
  for (let gy = 58; gy < H - 44; gy += 96) { ctx.moveTo(0, gy); ctx.lineTo(W, gy); }
  ctx.stroke();
}

function drawHeaderFooter(t, stage, rightMeta) {
  // Header bar (0..58)
  ctx.fillStyle = "rgba(9, 13, 21, 0.92)";
  ctx.fillRect(0, 0, W, 58);

  // Gold stage badge
  roundRectPath(24, 14, 42, 30, 6);
  ctx.fillStyle = "rgba(229, 181, 103, 0.16)";
  ctx.fill();
  ctx.strokeStyle = C.gold;
  ctx.lineWidth = 1.2;
  ctx.stroke();
  ctx.fillStyle = C.gold;
  ctx.font = `700 15px ${FONT_MONO}`;
  ctx.textAlign = "center"; ctx.textBaseline = "middle";
  ctx.fillText(stage.code, 45, 30);

  // Title + subtitle
  ctx.textAlign = "left";
  ctx.fillStyle = C.text;
  ctx.font = `700 19px ${FONT_UI}`;
  ctx.fillText(stage.title, 78, 29);

  const titleW = ctx.measureText(stage.title).width;
  ctx.fillStyle = "rgba(255,255,255,0.28)";
  ctx.font = `400 15px ${FONT_UI}`;
  ctx.fillText("/", 92 + titleW, 29);

  ctx.fillStyle = C.muted;
  ctx.font = `500 14px ${FONT_UI}`;
  ctx.fillText(stage.sub, 108 + titleW, 29);

  // Right telemetry
  ctx.textAlign = "right";
  ctx.fillStyle = "#CBD5E1";
  ctx.font = `600 13.5px ${FONT_MONO}`;
  ctx.fillText(rightMeta, W - 26, 29);

  // Subtle divider + gold progress bar
  ctx.fillStyle = "rgba(255,255,255,0.08)";
  ctx.fillRect(0, 57, W, 2);
  const prog = clamp01(t / TOTAL_DUR);
  const pg = ctx.createLinearGradient(0, 0, W * prog, 0);
  pg.addColorStop(0, "#B88435");
  pg.addColorStop(1, "#F3CA7A");
  ctx.fillStyle = pg;
  ctx.fillRect(0, 56, W * prog, 3);

  // Footer bar (1036..1080)
  ctx.fillStyle = "rgba(8, 11, 18, 0.94)";
  ctx.fillRect(0, H - 44, W, 44);
  ctx.fillStyle = "rgba(255,255,255,0.08)";
  ctx.fillRect(0, H - 44, W, 1);

  const m = DATA.metrics || {};
  ctx.textAlign = "left"; ctx.textBaseline = "middle";
  ctx.fillStyle = "#94A3B8";
  ctx.font = `600 12.5px ${FONT_MONO}`;
  ctx.fillText(
    `NEON-LAYERCRAFT RUST · ${DATA.canvas[0]}×${DATA.canvas[1]} · ${DATA.total_layers} FULL LAYERS · ${DATA.live2d_layers} LIVE2D RIGGED · PSNR ${(m.psnr_fg || 44.77).toFixed(2)} dB · ≤5/255 ${(m.pct_le_5 || 99.54).toFixed(2)}%`,
    24, H - 22
  );

  ctx.textAlign = "right";
  ctx.fillStyle = C.gold;
  ctx.font = `700 13px ${FONT_MONO}`;
  ctx.fillText(`${fmtTime(t)} / ${fmtTime(TOTAL_DUR)}  ·  1080p 30fps`, W - 24, H - 22);
}

// Compute panorama grid slots once (232 slots distributed cleanly left & right of center character)
let PANO_SLOTS = null;
function buildPanoSlots() {
  const layers = DATA.layers;
  const slots = [];
  const rows = 10;
  const colsPerSide = 12; // 12*10*2 = 240 slots > 232 layers!
  const yTop = 82, yBot = H - 64;
  const rowH = (yBot - yTop) / rows;
  const leftX0 = 26, leftX1 = 682;
  const rightX0 = 1238, rightX1 = W - 26;
  const colW = (leftX1 - leftX0) / colsPerSide;

  for (let i = 0; i < layers.length; i++) {
    const side = (i % 2 === 0) ? 0 : 1; // alternate left/right for symmetry
    const k = Math.floor(i / 2);
    const r = Math.floor(k / colsPerSide) % rows;
    const c = k % colsPerSide;
    const tx = side === 0
      ? leftX0 + (c + 0.5) * colW
      : rightX0 + (c + 0.5) * colW;
    // Slight graceful vertical arch like @bitt1050228's panorama wall
    const arch = Math.sin(((c + 0.5) / colsPerSide) * Math.PI) * -10;
    const ty = yTop + (r + 0.5) * rowH + arch;
    slots.push({ tx, ty, w: colW - 4, h: rowH - 6, side, r, c });
  }
  return slots;
}

function renderStage01Panorama(t, lt) {
  const fullImg = IMG_CACHE.get(DATA.character_full);
  if (!PANO_SLOTS) PANO_SLOTS = buildPanoSlots();

  // Character box in center
  const charH = 928;
  const charW = charH * (DATA.canvas[0] / DATA.canvas[1]);
  const charX = (W - charW) * 0.5;
  const charY = 74;

  // Soft gold aura behind character
  const aura = ctx.createRadialGradient(W * 0.5, H * 0.48, 30, W * 0.5, H * 0.48, 420);
  aura.addColorStop(0, "rgba(229, 181, 103, 0.14)");
  aura.addColorStop(0.5, "rgba(56, 189, 248, 0.05)");
  aura.addColorStop(1, "rgba(0, 0, 0, 0)");
  ctx.fillStyle = aura;
  ctx.fillRect(W * 0.5 - 450, 60, 900, 960);

  // Explode all 232 real layers from their exact anatomical positions out to the gallery wall
  const layers = DATA.layers;
  const burstBase = clamp01((lt - 0.35) / 2.6);

  for (let i = 0; i < layers.length; i++) {
    const lyr = layers[i];
    const slot = PANO_SLOTS[i];
    // For dark ink/shade layers, use their crisp white alpha mask on the obsidian wall so ALL 232 tiles sparkle!
    const thumb = (lyr.is_dark && lyr.mask && IMG_CACHE.get(lyr.mask)) || IMG_CACHE.get(lyr.thumb);
    if (!thumb) continue;

    const stagger = (i / layers.length) * 0.42;
    const p = easeOutQuart(clamp01((burstBase - stagger * 0.65) / 0.58));
    if (p <= 0.005) continue;

    const ox = charX + lyr.cx * charW;
    const oy = charY + lyr.cy * charH;
    const cx = lerp(ox, slot.tx, p);
    const cy = lerp(oy, slot.ty, p);

    // Gentle living wave shimmer after settled
    const wave = p >= 0.98 ? Math.sin(lt * 2.4 - slot.c * 0.38 - slot.r * 0.25) : 0;
    const alpha = lerp(0.18, 0.88 + wave * 0.11, p);

    // Subtle leader trace during burst flight
    if (p > 0.08 && p < 0.92) {
      ctx.strokeStyle = `rgba(229, 181, 103, ${(1 - p) * 0.18})`;
      ctx.lineWidth = 0.8;
      ctx.beginPath();
      ctx.moveTo(ox, oy);
      ctx.lineTo(cx, cy);
      ctx.stroke();
    }

    ctx.save();
    ctx.globalAlpha = clamp01(alpha);
    // Uniform subtle obsidian micro-frame for every tile
    ctx.fillStyle = "rgba(22, 30, 46, 0.42)";
    roundRectPath(cx - slot.w * 0.47, cy - slot.h * 0.47, slot.w * 0.94, slot.h * 0.94, 4);
    ctx.fill();
    ctx.strokeStyle = "rgba(255, 255, 255, 0.05)";
    ctx.lineWidth = 0.7;
    ctx.stroke();
    const sz = Math.min(slot.w, slot.h) * (0.90 + wave * 0.05);
    const sc = Math.min(sz / thumb.width, sz / thumb.height);
    const dw = thumb.width * sc, dh = thumb.height * sc;
    ctx.drawImage(thumb, cx - dw * 0.5, cy - dh * 0.5, dw, dh);
    ctx.restore();
  }

  // Draw crisp full-body character on top
  if (fullImg) {
    ctx.save();
    ctx.shadowColor = "rgba(0,0,0,0.65)";
    ctx.shadowBlur = 32;
    ctx.drawImage(fullImg, charX, charY, charW, charH);
    ctx.restore();
  }

  // Hero floating title badge at bottom-center
  const badgeAlpha = easeOutCubic(clamp01((lt - 0.5) / 0.9));
  ctx.save();
  ctx.globalAlpha = badgeAlpha;
  const bw = 720, bh = 68, bx = (W - bw) * 0.5, by = H - 126;
  roundRectPath(bx, by, bw, bh, 12);
  ctx.fillStyle = "rgba(10, 14, 22, 0.88)";
  ctx.fill();
  ctx.strokeStyle = "rgba(229, 181, 103, 0.55)";
  ctx.lineWidth = 1.4;
  ctx.stroke();

  ctx.textAlign = "center"; ctx.textBaseline = "middle";
  ctx.fillStyle = C.text;
  ctx.font = `700 20px ${FONT_UI}`;
  ctx.fillText(`snow-live2d · Rust 原生引擎  8.30 秒精拆 ${DATA.total_layers} 层全结构 PSD`, W * 0.5, by + 24);
  ctx.fillStyle = C.gold;
  ctx.font = `600 13.5px ${FONT_MONO}`;
  ctx.fillText(`SPEEDUP 11.77× vs Python  ·  PSNR 44.77 dB  ·  SSIM 0.9988  ·  ≤5/255 99.54%`, W * 0.5, by + 48);
  ctx.restore();
}

function drawLayerCard(lyr, x, y, w, h, progress, isHighlighted) {
  if (progress <= 0.005) return;
  const p = easeOutCubic(progress);
  ctx.save();
  ctx.globalAlpha = p;

  const sc = lerp(0.92, 1.0, p);
  const cx = x + w * 0.5, cy = y + h * 0.5;
  ctx.translate(cx, cy);
  ctx.scale(sc, sc);
  ctx.translate(-cx, -cy);

  // Outer frame
  roundRectPath(x, y, w, h, 8);
  ctx.fillStyle = C.bgCard;
  ctx.fill();
  ctx.strokeStyle = isHighlighted ? C.gold : "rgba(255,255,255,0.10)";
  ctx.lineWidth = isHighlighted ? 1.8 : 1.0;
  ctx.stroke();

  const visH = h - 42;
  const img = IMG_CACHE.get(lyr.img);
  const maskImg = lyr.mask ? IMG_CACHE.get(lyr.mask) : null;

  if (maskImg) {
    // Dual-pane RGB + Alpha Mask card (signature @bitt1050228 card style!)
    const halfW = (w - 14) * 0.5;
    // Left pane: RGB (warm parchment for dark ink/shade layers, obsidian for light layers)
    roundRectPath(x + 5, y + 5, halfW, visH - 8, 5);
    ctx.fillStyle = lyr.is_dark ? C.parchment : "#0E131D";
    ctx.fill();
    drawContain(img, x + 5, y + 5, halfW, visH - 8, 8);

    // Right pane: White-on-obsidian Alpha Mask ("蒙版")
    const rx = x + 9 + halfW;
    roundRectPath(rx, y + 5, halfW, visH - 8, 5);
    ctx.fillStyle = C.bgMask;
    ctx.fill();
    drawContain(maskImg, rx, y + 5, halfW, visH - 8, 8);

    // Tiny gold "蒙版" pill in top-right of right pane
    roundRectPath(rx + halfW - 38, y + 10, 32, 17, 4);
    ctx.fillStyle = "rgba(229, 181, 103, 0.22)";
    ctx.fill();
    ctx.strokeStyle = "rgba(229, 181, 103, 0.65)";
    ctx.lineWidth = 0.8;
    ctx.stroke();
    ctx.fillStyle = C.gold;
    ctx.font = `700 10px ${FONT_UI}`;
    ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.fillText("蒙版", rx + halfW - 22, y + 19);
  } else {
    // Single-pane RGB preview
    roundRectPath(x + 5, y + 5, w - 10, visH - 8, 5);
    ctx.fillStyle = lyr.is_dark ? C.parchment : "#0E131D";
    ctx.fill();
    drawContain(img, x + 5, y + 5, w - 10, visH - 8, 8);
  }

  // Metadata footer strip
  const fy = y + visH;
  ctx.fillStyle = "rgba(255,255,255,0.06)";
  ctx.fillRect(x + 6, fy, w - 12, 1);

  ctx.textAlign = "left"; ctx.textBaseline = "middle";
  ctx.fillStyle = C.gold;
  ctx.font = `700 12.5px ${FONT_MONO}`;
  ctx.fillText(lyr.tag, x + 10, fy + 14);

  const tagW = ctx.measureText(lyr.tag).width;
  ctx.fillStyle = C.text;
  ctx.font = `600 12.5px ${FONT_MONO}`;
  let nameTxt = lyr.name;
  if (nameTxt.length > 24) nameTxt = nameTxt.slice(0, 23) + "…";
  ctx.fillText(nameTxt, x + 16 + tagW, fy + 14);

  ctx.fillStyle = C.muted;
  ctx.font = `500 11px ${FONT_MONO}`;
  ctx.fillText(`${lyr.w}×${lyr.h}px · ${lyr.role}`, x + 10, fy + 31);

  ctx.textAlign = "right";
  ctx.fillStyle = lyr.role === "base" ? C.cyan : (lyr.role === "ink" ? C.gold : "#A78BFA");
  ctx.font = `700 10.5px ${FONT_MONO}`;
  ctx.fillText(lyr.group.replace(/^\d+_/, ""), x + w - 10, fy + 31);

  ctx.restore();
}

function drawFocusReticle(rx, ry, rw, rh, alpha = 1.0) {
  const b = Math.min(22, rw * 0.25, rh * 0.25);
  ctx.save();
  ctx.globalAlpha = alpha;
  ctx.strokeStyle = C.gold;
  ctx.lineWidth = 2.2;
  ctx.shadowColor = "rgba(229,181,103,0.55)";
  ctx.shadowBlur = 10;
  ctx.beginPath();
  // TL
  ctx.moveTo(rx, ry + b); ctx.lineTo(rx, ry); ctx.lineTo(rx + b, ry);
  // TR
  ctx.moveTo(rx + rw - b, ry); ctx.lineTo(rx + rw, ry); ctx.lineTo(rx + rw, ry + b);
  // BL
  ctx.moveTo(rx, ry + rh - b); ctx.lineTo(rx, ry + rh); ctx.lineTo(rx + b, ry + rh);
  // BR
  ctx.moveTo(rx + rw - b, ry + rh); ctx.lineTo(rx + rw, ry + rh); ctx.lineTo(rx + rw, ry + rh - b);
  ctx.stroke();
  ctx.restore();
}

function renderAnatomyBatch(batchKey, lt, dur, zoomLevel, panYOffset = 0.0) {
  const batch = DATA.batches[batchKey];
  const byId = DATA._byId;
  const ids = batch.ids.slice(0, 16);
  const fullImg = IMG_CACHE.get(DATA.character_full);

  // Center viewport (644..1276, y 70..1022)
  const cx0 = 644, cy0 = 70, cw = 632, ch = 952;
  roundRectPath(cx0, cy0, cw, ch, 10);
  ctx.fillStyle = "#0D121C";
  ctx.fill();
  ctx.strokeStyle = "rgba(255,255,255,0.09)";
  ctx.lineWidth = 1;
  ctx.stroke();

  // Compute smooth camera framing of full character inside center box
  const zoomProg = easeInOutCubic(clamp01(lt / 1.4));
  const curZoom = lerp(1.0, zoomLevel, zoomProg);

  const [fx0, fy0, fx1, fy1] = batch.focus;
  const fcx = (fx0 + fx1) * 0.5;
  const fcy = (fy0 + fy1) * 0.5 + panYOffset * Math.sin(clamp01((lt - 1.2) / (dur - 1.5)) * Math.PI * 0.5);

  const baseScale = Math.min((cw - 24) / DATA.canvas[0], (ch - 24) / DATA.canvas[1]);
  const s = baseScale * curZoom;
  const drawW = DATA.canvas[0] * s;
  const drawH = DATA.canvas[1] * s;

  const targetCx = lerp(0.5, fcx, zoomProg);
  const targetCy = lerp(0.5, fcy, zoomProg);
  const imgX = cx0 + cw * 0.5 - targetCx * drawW;
  const imgY = cy0 + ch * 0.5 - targetCy * drawH;

  // Draw character inside clipped center frame
  ctx.save();
  roundRectPath(cx0 + 1, cy0 + 1, cw - 2, ch - 2, 9);
  ctx.clip();
  if (fullImg) {
    ctx.drawImage(fullImg, imgX, imgY, drawW, drawH);
  }
  ctx.restore();

  // Compute active staggered flying card index
  const stagger = 0.36;
  const activeIdx = Math.min(ids.length - 1, Math.max(0, Math.floor((lt - 0.35) / stagger)));

  // Card grid coordinates: Left 2x4 (indices 0..7), Right 2x4 (indices 8..15)
  const cardW = 290, cardH = 228, gapX = 12, gapY = 12;
  function cardRect(k) {
    if (k < 8) {
      const r = Math.floor(k / 2), c = k % 2;
      return { x: 24 + c * (cardW + gapX), y: 72 + r * (cardH + gapY) };
    } else {
      const j = k - 8;
      const r = Math.floor(j / 2), c = j % 2;
      return { x: 1296 + c * (cardW + gapX), y: 72 + r * (cardH + gapY) };
    }
  }

  // Draw cards
  for (let k = 0; k < ids.length; k++) {
    const lyr = byId[ids[k]];
    if (!lyr) continue;
    const rc = cardRect(k);
    const cardT = (lt - (0.35 + k * stagger)) / 0.55;
    drawLayerCard(lyr, rc.x, rc.y, cardW, cardH, cardT, k === activeIdx && lt > 0.35);
  }

  // Draw active gold reticle + glowing Bezier flying-out arc for active layer!
  const activeLyr = byId[ids[activeIdx]];
  if (activeLyr && lt > 0.35) {
    const [bx0, by0, bx1, by1] = activeLyr.bbox;
    const sx = imgX + (bx0 / DATA.canvas[0]) * drawW;
    const sy = imgY + (by0 / DATA.canvas[1]) * drawH;
    const sw = Math.max(28, ((bx1 - bx0) / DATA.canvas[0]) * drawW);
    const sh = Math.max(28, ((by1 - by0) / DATA.canvas[1]) * drawH);

    // Clamp reticle cleanly inside center frame
    const rx = Math.max(cx0 + 10, Math.min(cx0 + cw - 38, sx));
    const ry = Math.max(cy0 + 10, Math.min(cy0 + ch - 38, sy));
    const rw = Math.min(sw, cx0 + cw - 10 - rx);
    const rh = Math.min(sh, cy0 + ch - 10 - ry);
    drawFocusReticle(rx, ry, rw, rh, 0.95);

    // Glowing Bezier arc from active layer center to its card
    const rc = cardRect(activeIdx);
    const p0x = rx + rw * 0.5, p0y = ry + rh * 0.5;
    const isLeft = activeIdx < 8;
    const p2x = isLeft ? rc.x + cardW : rc.x;
    const p2y = rc.y + cardH * 0.45;
    const p1x = lerp(p0x, p2x, 0.5);
    const p1y = Math.min(p0y, p2y) - 54;

    const arcP = easeOutCubic(clamp01((lt - (0.35 + activeIdx * stagger)) / 0.42));
    ctx.save();
    ctx.strokeStyle = "rgba(229, 181, 103, 0.78)";
    ctx.lineWidth = 1.8;
    ctx.setLineDash([6, 4]);
    ctx.beginPath();
    ctx.moveTo(p0x, p0y);
    ctx.quadraticCurveTo(p1x, p1y, lerp(p0x, p2x, arcP), lerp(p0y, p2y, arcP));
    ctx.stroke();
    ctx.setLineDash([]);
    // Glowing dot at source
    ctx.fillStyle = C.gold;
    ctx.beginPath(); ctx.arc(p0x, p0y, 4.5, 0, Math.PI * 2); ctx.fill();
    ctx.restore();
  }

  // Bottom center label pill inside viewport
  roundRectPath(cx0 + 18, cy0 + ch - 46, cw - 36, 32, 7);
  ctx.fillStyle = "rgba(10, 14, 22, 0.84)";
  ctx.fill();
  ctx.strokeStyle = "rgba(229,181,103,0.32)";
  ctx.lineWidth = 1;
  ctx.stroke();
  ctx.textAlign = "center"; ctx.textBaseline = "middle";
  ctx.fillStyle = C.gold;
  ctx.font = `600 13px ${FONT_MONO}`;
  ctx.fillText(
    `${batch.title}  ·  当前飞出 ${activeLyr ? activeLyr.tag + " " + activeLyr.name : ""}  (${activeIdx + 1}/${ids.length})`,
    cx0 + cw * 0.5, cy0 + ch - 30
  );
}

function renderStage05RustCore(lt) {
  const colW = 598, colH = 944, y0 = 74, gap = 24;
  const xs = [39, 39 + colW + gap, 39 + (colW + gap) * 2];

  // Helper panel shell
  function drawPanel(x, badge, title, subtitle) {
    roundRectPath(x, y0, colW, colH, 12);
    ctx.fillStyle = "#0F1420";
    ctx.fill();
    ctx.strokeStyle = "rgba(255,255,255,0.10)";
    ctx.lineWidth = 1.2;
    ctx.stroke();

    roundRectPath(x + 18, y0 + 18, 66, 24, 5);
    ctx.fillStyle = "rgba(229,181,103,0.16)";
    ctx.fill();
    ctx.fillStyle = C.gold;
    ctx.font = `700 12px ${FONT_MONO}`;
    ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.fillText(badge, x + 51, y0 + 30);

    ctx.textAlign = "left";
    ctx.fillStyle = C.text;
    ctx.font = `700 18px ${FONT_UI}`;
    ctx.fillText(title, x + 96, y0 + 30);

    ctx.fillStyle = C.muted;
    ctx.font = `500 13px ${FONT_UI}`;
    ctx.fillText(subtitle, x + 18, y0 + 58);

    ctx.fillStyle = "rgba(255,255,255,0.08)";
    ctx.fillRect(x + 18, y0 + 74, colW - 36, 1);
  }

  // --- COL 1: Silky Cylindrical Bare-Arm Skin & Single-CC Reconstruction ---
  drawPanel(xs[0], "RUST 01", "裸臂防断臂 · 圆柱净肤重建", "单连通域去点点 + 21 档圆柱二次元肤色场 + 自动描边");
  const armImg = IMG_CACHE.get(DATA.spotlights?.["handwear-r"]?.path);
  roundRectPath(xs[0] + 22, y0 + 92, colW - 44, 520, 10);
  ctx.fillStyle = "#0A0E16";
  ctx.fill();
  ctx.strokeStyle = "rgba(229,181,103,0.28)";
  ctx.lineWidth = 1;
  ctx.stroke();
  if (armImg) {
    drawContain(armImg, xs[0] + 22, y0 + 92, colW - 44, 520, 26);
  }
  // Animated horizontal scan highlight across arm
  const armScanY = y0 + 110 + ((lt * 130) % 480);
  const sg = ctx.createLinearGradient(0, armScanY - 22, 0, armScanY + 22);
  sg.addColorStop(0, "rgba(229,181,103,0)");
  sg.addColorStop(0.5, "rgba(229,181,103,0.22)");
  sg.addColorStop(1, "rgba(229,181,103,0)");
  ctx.fillStyle = sg;
  ctx.fillRect(xs[0] + 24, armScanY - 22, colW - 48, 44);

  // 3 crisp engineering metric cards below
  const bullets = [
    { k: "连通域纯度", v: "74 CCs → 1 CC", desc: "清除前臂/手腕游离像素与外缘小黑点", col: C.mint },
    { k: "圆柱肤色场", v: "21-Bin C(s, û)", desc: "远离花影 >8px 采样平滑明暗剖面，零白块斑驳", col: C.gold },
    { k: "二次元线稿", v: "~1.6px Auto-Ink", desc: "沿低曲率平滑中轴外缘自动采样重建统一描边", col: C.cyan },
  ];
  bullets.forEach((b, idx) => {
    const by = y0 + 634 + idx * 96;
    const bp = easeOutCubic(clamp01((lt - 0.5 - idx * 0.45) / 0.55));
    ctx.save(); ctx.globalAlpha = bp;
    roundRectPath(xs[0] + 22, by, colW - 44, 82, 8);
    ctx.fillStyle = "#141B29"; ctx.fill();
    ctx.strokeStyle = "rgba(255,255,255,0.09)"; ctx.stroke();

    ctx.textAlign = "left"; ctx.textBaseline = "middle";
    ctx.fillStyle = b.col; ctx.font = `700 14px ${FONT_UI}`;
    ctx.fillText(`0${idx + 1} · ${b.k}`, xs[0] + 38, by + 26);

    ctx.textAlign = "right";
    ctx.fillStyle = C.text; ctx.font = `700 14px ${FONT_MONO}`;
    ctx.fillText(b.v, xs[0] + colW - 38, by + 26);

    ctx.textAlign = "left";
    ctx.fillStyle = C.muted; ctx.font = `500 13px ${FONT_UI}`;
    ctx.fillText(b.desc, xs[0] + 38, by + 56);
    ctx.restore();
  });

  // --- COL 2: Pixel-Perfect Reconstruction Laser Wipe ---
  drawPanel(xs[1], "RUST 02", "99.54% 像素级自检还原", "原图输入 vs Rust 232 层合图 · 11.77× 原生提速");
  const fullImg = IMG_CACHE.get(DATA.character_full);
  const origImg = IMG_CACHE.get(DATA.character_original);
  const bx = xs[1] + 22, by2 = y0 + 92, bw2 = colW - 44, bh2 = 640;
  roundRectPath(bx, by2, bw2, bh2, 10);
  ctx.fillStyle = "#0A0E16"; ctx.fill();

  const wipePos = 0.5 + 0.42 * Math.sin((lt - 0.5) * 1.15);
  const splitX = bx + bw2 * wipePos;

  ctx.save();
  ctx.beginPath(); ctx.rect(bx, by2, splitX - bx, bh2); ctx.clip();
  drawContain(origImg, bx, by2, bw2, bh2, 16);
  ctx.restore();

  ctx.save();
  ctx.beginPath(); ctx.rect(splitX, by2, bx + bw2 - splitX, bh2); ctx.clip();
  drawContain(fullImg, bx, by2, bw2, bh2, 16);
  ctx.restore();

  // Laser divider
  ctx.strokeStyle = C.gold; ctx.lineWidth = 2.2;
  ctx.shadowColor = C.gold; ctx.shadowBlur = 12;
  ctx.beginPath(); ctx.moveTo(splitX, by2 + 8); ctx.lineTo(splitX, by2 + bh2 - 8); ctx.stroke();
  ctx.shadowBlur = 0;

  // Top-left & top-right pills
  roundRectPath(bx + 12, by2 + 12, 128, 26, 6);
  ctx.fillStyle = "rgba(10,14,22,0.84)"; ctx.fill();
  ctx.fillStyle = C.text; ctx.font = `600 12px ${FONT_UI}`; ctx.textAlign = "center";
  ctx.fillText("原始单张立绘", bx + 76, by2 + 25);

  roundRectPath(bx + bw2 - 154, by2 + 12, 142, 26, 6);
  ctx.fillStyle = "rgba(229,181,103,0.22)"; ctx.fill();
  ctx.fillStyle = C.gold; ctx.font = `700 12px ${FONT_UI}`;
  ctx.fillText("Rust 232 层合图", bx + bw2 - 83, by2 + 25);

  // 2x2 metrics grid
  const m = DATA.metrics || {};
  const mCards = [
    { lbl: "前景 PSNR", val: `${(m.psnr_fg || 44.77).toFixed(2)} dB`, col: C.gold },
    { lbl: "结构相似度 SSIM", val: `${(m.ssim_fg || 0.9988).toFixed(4)}`, col: C.mint },
    { lbl: "误差 ≤5/255 像素", val: `${(m.pct_le_5 || 99.54).toFixed(2)}%`, col: C.cyan },
    { lbl: "Rust 耗时 / 加速", val: `8.30s · 11.77×`, col: C.gold },
  ];
  mCards.forEach((mc, i) => {
    const r = Math.floor(i / 2), c = i % 2;
    const mx = bx + c * ((bw2 - 12) * 0.5 + 12);
    const my = y0 + 752 + r * 86;
    const mw = (bw2 - 12) * 0.5;
    roundRectPath(mx, my, mw, 74, 8);
    ctx.fillStyle = "#141B29"; ctx.fill();
    ctx.strokeStyle = "rgba(255,255,255,0.09)"; ctx.stroke();
    ctx.textAlign = "left"; ctx.fillStyle = C.muted; ctx.font = `600 12px ${FONT_UI}`;
    ctx.fillText(mc.lbl, mx + 14, my + 24);
    ctx.fillStyle = mc.col; ctx.font = `700 21px ${FONT_MONO}`;
    ctx.fillText(mc.val, mx + 14, my + 52);
  });

  // --- COL 3: PSD2Live 4.1.1 18-Pivot Medial-Axis Skeleton + 0.80xW DQS ---
  drawPanel(xs[2], "RIG 03", "PSD2Live 4.1.1 全身中轴绑骨", "18 枢轴中轴居中 + 0.80×W DQS 甜点 + LiveSim");
  const sx0 = xs[2] + 22, sy0 = y0 + 92, sw0 = colW - 44, sh0 = 700;
  roundRectPath(sx0, sy0, sw0, sh0, 10);
  ctx.fillStyle = "#0A0E16"; ctx.fill();

  if (fullImg) {
    const sc = Math.min((sw0 - 28) / fullImg.width, (sh0 - 28) / fullImg.height);
    const dw = fullImg.width * sc, dh = fullImg.height * sc;
    const dx = sx0 + (sw0 - dw) * 0.5, dy = sy0 + (sh0 - dh) * 0.5;

    ctx.save(); ctx.globalAlpha = 0.62;
    ctx.drawImage(fullImg, dx, dy, dw, dh);
    ctx.restore();

    // Draw real skeleton bones + anatomical torso/spine/clavicle bridges + DQS blend rings!
    const bones = DATA.skeleton?.bones || {};
    const boneReveal = easeOutCubic(clamp01((lt - 0.6) / 1.8));
    ctx.save();
    ctx.globalAlpha = boneReveal;

    // Synthesize visual clavicle/spine/pelvis bridges from real arm & leg root coordinates
    const shR = bones.arm_upper_r?.head, shL = bones.arm_upper_l?.head;
    const hpR = bones.leg_upper_r?.head, hpL = bones.leg_upper_l?.head;
    if (shR && shL && hpR && hpL) {
      const midSh = [(shR[0] + shL[0]) * 0.5, (shR[1] + shL[1]) * 0.5];
      const midHp = [(hpR[0] + hpL[0]) * 0.5, (hpR[1] + hpL[1]) * 0.5];
      const headPt = [midSh[0] + (midSh[0] - midHp[0]) * 0.18, Math.max(0.08, midSh[1] - 0.12)];
      const bridges = [
        [shR, shL], [hpR, hpL], [midSh, midHp], [midSh, headPt],
      ];
      ctx.strokeStyle = "rgba(56, 189, 248, 0.78)";
      ctx.lineWidth = 2.6;
      ctx.shadowColor = C.cyan; ctx.shadowBlur = 8;
      for (const [a, b] of bridges) {
        ctx.beginPath();
        ctx.moveTo(dx + a[0] * dw, dy + a[1] * dh);
        ctx.lineTo(dx + b[0] * dw, dy + b[1] * dh);
        ctx.stroke();
      }
      ctx.shadowBlur = 0;
      for (const pt of [midSh, midHp, headPt]) {
        ctx.fillStyle = "#0B0F17";
        ctx.beginPath(); ctx.arc(dx + pt[0] * dw, dy + pt[1] * dh, 5.2, 0, Math.PI * 2); ctx.fill();
        ctx.strokeStyle = C.cyan; ctx.lineWidth = 2; ctx.stroke();
      }
    }

    for (const [bName, seg] of Object.entries(bones)) {
      if (!seg.head || !seg.tail) continue;
      const hx = dx + seg.head[0] * dw, hy = dy + seg.head[1] * dh;
      const tx = dx + seg.tail[0] * dw, ty = dy + seg.tail[1] * dh;
      const isArm = bName.includes("arm") || bName.includes("hand");
      ctx.strokeStyle = isArm ? C.gold : C.cyan;
      ctx.lineWidth = isArm ? 3.2 : 2.6;
      ctx.shadowColor = isArm ? C.gold : C.cyan;
      ctx.shadowBlur = 10;
      ctx.beginPath(); ctx.moveTo(hx, hy); ctx.lineTo(tx, ty); ctx.stroke();
      ctx.shadowBlur = 0;

      // Joint pivot nodes (both head and tail)
      for (const [px, py] of [[hx, hy], [tx, ty]]) {
        ctx.fillStyle = "#0B0F17";
        ctx.beginPath(); ctx.arc(px, py, 5.2, 0, Math.PI * 2); ctx.fill();
        ctx.strokeStyle = isArm ? C.gold : C.cyan; ctx.lineWidth = 2; ctx.stroke();
      }

      // Pulsing DQS blend ring at shoulder & elbow!
      if (bName === "arm_upper_r" || bName === "arm_fore_r") {
        const pulse = 1.0 + 0.14 * Math.sin(lt * 4.2 + (bName === "arm_fore_r" ? 1.5 : 0));
        const rad = (bName === "arm_fore_r" ? 18 : 23) * pulse;
        ctx.strokeStyle = "rgba(229,181,103,0.85)";
        ctx.lineWidth = 1.8;
        ctx.setLineDash([4, 3]);
        ctx.beginPath(); ctx.arc(hx, hy, rad, 0, Math.PI * 2); ctx.stroke();
        ctx.setLineDash([]);
      }
    }
    ctx.restore();
  }

  // Bottom Rig spec card
  roundRectPath(sx0, y0 + 810, sw0, 112, 8);
  ctx.fillStyle = "#141B29"; ctx.fill();
  ctx.strokeStyle = "rgba(56,189,248,0.32)"; ctx.stroke();
  ctx.textAlign = "left"; ctx.textBaseline = "middle";
  ctx.fillStyle = C.cyan; ctx.font = `700 13.5px ${FONT_MONO}`;
  ctx.fillText("BONE v2 + INFL (skin_dqs) + Adv=4 LiveSim", sx0 + 16, y0 + 836);
  ctx.fillStyle = C.text; ctx.font = `500 13px ${FONT_UI}`;
  ctx.fillText("· 肩枢轴居中：消除腋下夹角收窄", sx0 + 16, y0 + 864);
  ctx.fillText("· 肘部 DQS 0.80×W (52px)：零折痕零鼓包", sx0 + 16, y0 + 888);
  ctx.fillText("· 11 项眼/嘴闭眼封口 + 紧身胸衣封缝", sx0 + 16, y0 + 910);
}

function renderStage06Expressions(lt) {
  const seq = LIVE?.sequences?.main_expr;
  const fIdx = Math.min((seq?.frames || 1) - 1, Math.floor(lt * (LIVE?.fps || 30)));
  const frameImg = getLiveFrameSync("main_expr", fIdx);
  const tel = seq?.telemetry?.[fIdx] || {};

  // Center live WebGL frame (556..1364)
  const cx0 = 556, cy0 = 76, cw = 808, ch = 936;
  roundRectPath(cx0, cy0, cw, ch, 14);
  ctx.fillStyle = "#0B0F17"; ctx.fill();
  ctx.strokeStyle = "rgba(229,181,103,0.38)"; ctx.lineWidth = 1.6; ctx.stroke();

  if (frameImg) {
    ctx.save();
    roundRectPath(cx0 + 2, cy0 + 2, cw - 4, ch - 4, 12);
    ctx.clip();
    drawCover(frameImg, cx0 + 2, cy0 + 2, cw - 4, ch - 4, 0.25);
    ctx.restore();
  }

  // Live indicator + active expression pill
  roundRectPath(cx0 + 20, cy0 + 20, 124, 30, 15);
  ctx.fillStyle = "rgba(10,14,22,0.85)"; ctx.fill();
  ctx.strokeStyle = "rgba(74,222,128,0.55)"; ctx.lineWidth = 1; ctx.stroke();
  ctx.fillStyle = C.mint;
  ctx.beginPath(); ctx.arc(cx0 + 38, cy0 + 35, 5, 0, Math.PI * 2); ctx.fill();
  ctx.textAlign = "left"; ctx.textBaseline = "middle";
  ctx.fillStyle = C.text; ctx.font = `700 12px ${FONT_MONO}`;
  ctx.fillText("LIVE WEBGL", cx0 + 50, cy0 + 35);

  // Active expression caption bar at bottom of center frame
  roundRectPath(cx0 + 24, cy0 + ch - 62, cw - 48, 44, 10);
  ctx.fillStyle = "rgba(10,14,22,0.88)"; ctx.fill();
  ctx.strokeStyle = "rgba(229,181,103,0.45)"; ctx.stroke();
  ctx.textAlign = "center";
  ctx.fillStyle = C.gold; ctx.font = `700 18px ${FONT_UI}`;
  ctx.fillText(tel.label || "Neutral · 基准态", cx0 + cw * 0.5, cy0 + ch - 40);

  // Left Panel: 6 Expression state cards + clean face spotlight
  const lx = 36, lw = 492;
  const exprList = [
    { key: "Neutral", title: "Neutral · 基准态", desc: "1:1 复刻原画微笑，零方形嘴框" },
    { key: "Smile", title: "Smile · 柔和微笑", desc: "独立口型层驱动，零双嘴残影" },
    { key: "Angry", title: "Angry · 生气神态", desc: "禁用眉眼强耦合，保持高光眼神" },
    { key: "Sleepy", title: "Sleepy · 全闭眼", desc: "11 项眼腔透明度封口，0% 漏紫弧" },
    { key: "Surprised", title: "Surprised · 惊讶", desc: "自然睁眼 + 瞳孔微颤弹性" },
    { key: "Gaze", title: "Gaze Sweep · 视线跟随", desc: "眼球、头部与轻微躯干联动" },
  ];
  exprList.forEach((ex, i) => {
    const ey = 76 + i * 102;
    const active = (tel.label || "").toLowerCase().includes(ex.key.toLowerCase());
    roundRectPath(lx, ey, lw, 88, 10);
    ctx.fillStyle = active ? "rgba(229,181,103,0.14)" : "#101622";
    ctx.fill();
    ctx.strokeStyle = active ? C.gold : "rgba(255,255,255,0.08)";
    ctx.lineWidth = active ? 1.8 : 1;
    ctx.stroke();

    ctx.textAlign = "left"; ctx.textBaseline = "middle";
    ctx.fillStyle = active ? C.gold : C.text;
    ctx.font = `700 16px ${FONT_UI}`;
    ctx.fillText(ex.title, lx + 20, ey + 30);
    ctx.fillStyle = active ? "#E2E8F0" : C.muted;
    ctx.font = `500 13px ${FONT_UI}`;
    ctx.fillText(ex.desc, lx + 20, ey + 58);
  });

  // Clean face spotlight card bottom-left
  const faceImg = IMG_CACHE.get(DATA.spotlights?.face?.path);
  roundRectPath(lx, 704, lw, 308, 10);
  ctx.fillStyle = "#101622"; ctx.fill();
  ctx.strokeStyle = "rgba(74,222,128,0.32)"; ctx.stroke();
  ctx.textAlign = "left"; ctx.fillStyle = C.mint; ctx.font = `700 13.5px ${FONT_UI}`;
  ctx.fillText("Rust face 底层净肤（去紫弧 / 去原画嘴线）", lx + 18, 728);
  if (faceImg) drawContain(faceImg, lx + 18, 744, lw - 36, 252, 8);

  // Right Panel: Real-time Live2D Facial Parameter Meters
  const rx = 1392, rw = 492;
  roundRectPath(rx, 76, rw, 936, 12);
  ctx.fillStyle = "#101622"; ctx.fill();
  ctx.strokeStyle = "rgba(255,255,255,0.10)"; ctx.stroke();

  ctx.textAlign = "left"; ctx.fillStyle = C.gold; ctx.font = `700 15px ${FONT_MONO}`;
  ctx.fillText("LIVE FACIAL TELEMETRY", rx + 22, 108);
  ctx.fillStyle = C.muted; ctx.font = `500 13px ${FONT_UI}`;
  ctx.fillText("实时同步自 Rust → PSD2Live WebGL 运行时参数", rx + 22, 134);

  const gauges = [
    { name: "ParamEyeLOpen", val: tel.eyeL ?? 1, min: 0, max: 1.35, col: C.cyan },
    { name: "ParamEyeROpen", val: tel.eyeR ?? 1, min: 0, max: 1.35, col: C.cyan },
    { name: "ParamMouthOpenY", val: tel.mouth ?? 0, min: 0, max: 1.0, col: C.rose },
    { name: "ParamAngleX", val: tel.ax ?? 0, min: -30, max: 30, col: C.gold },
    { name: "ParamAngleY", val: tel.ay ?? 0, min: -30, max: 30, col: C.gold },
    { name: "ParamAngleZ", val: tel.az ?? 0, min: -25, max: 25, col: C.mint },
  ];
  gauges.forEach((g, i) => {
    const gy = 176 + i * 98;
    ctx.textAlign = "left"; ctx.fillStyle = C.text; ctx.font = `600 13.5px ${FONT_MONO}`;
    ctx.fillText(g.name, rx + 22, gy);
    ctx.textAlign = "right"; ctx.fillStyle = g.col; ctx.font = `700 14px ${FONT_MONO}`;
    ctx.fillText(Number(g.val).toFixed(2), rx + rw - 22, gy);

    // Track
    roundRectPath(rx + 22, gy + 18, rw - 44, 14, 7);
    ctx.fillStyle = "#1B2436"; ctx.fill();
    const frac = clamp01((g.val - g.min) / (g.max - g.min));
    roundRectPath(rx + 22, gy + 18, Math.max(10, (rw - 44) * frac), 14, 7);
    ctx.fillStyle = g.col; ctx.fill();
  });

  // 2D Gaze / Head orientation radar at bottom-right
  const radCx = rx + rw * 0.5, radCy = 865, radR = 96;
  ctx.strokeStyle = "rgba(255,255,255,0.12)"; ctx.lineWidth = 1.2;
  ctx.beginPath(); ctx.arc(radCx, radCy, radR, 0, Math.PI * 2); ctx.stroke();
  ctx.beginPath(); ctx.arc(radCx, radCy, radR * 0.5, 0, Math.PI * 2); ctx.stroke();
  ctx.beginPath();
  ctx.moveTo(radCx - radR, radCy); ctx.lineTo(radCx + radR, radCy);
  ctx.moveTo(radCx, radCy - radR); ctx.lineTo(radCx, radCy + radR);
  ctx.stroke();

  const gx = radCx + clamp01(((tel.ax ?? 0) + 25) / 50 - 0.5) * radR * 2.8;
  const gy = radCy - clamp01(((tel.ay ?? 0) + 25) / 50 - 0.5) * radR * 2.8;
  ctx.fillStyle = C.gold; ctx.shadowColor = C.gold; ctx.shadowBlur = 14;
  ctx.beginPath(); ctx.arc(radCx + ((tel.ax ?? 0) / 25) * radR, radCy - ((tel.ay ?? 0) / 25) * radR, 8, 0, Math.PI * 2); ctx.fill();
  ctx.shadowBlur = 0;
  ctx.textAlign = "center"; ctx.fillStyle = C.muted; ctx.font = `600 12px ${FONT_MONO}`;
  ctx.fillText("HEAD / GAZE TRACKING VECTOR", radCx, radCy + radR + 24);
}

function renderStage07Biomech(lt) {
  const seq = LIVE?.sequences?.main_motion;
  const fps = LIVE?.fps || 30;
  const fIdx = Math.min((seq?.frames || 1) - 1, Math.floor(lt * fps));
  const frameImg = getLiveFrameSync("main_motion", fIdx);
  const tel = seq?.telemetry?.[fIdx] || {};

  // Center live full-body frame (540..1380)
  const cx0 = 540, cy0 = 76, cw = 840, ch = 936;
  roundRectPath(cx0, cy0, cw, ch, 14);
  ctx.fillStyle = "#0B0F17"; ctx.fill();
  ctx.strokeStyle = "rgba(229,181,103,0.38)"; ctx.lineWidth = 1.6; ctx.stroke();

  if (frameImg) {
    ctx.save();
    roundRectPath(cx0 + 2, cy0 + 2, cw - 4, ch - 4, 12);
    ctx.clip();
    drawContain(frameImg, cx0 + 2, cy0 + 2, cw - 4, ch - 4, 4);
    ctx.restore();
  }

  // Live badge
  roundRectPath(cx0 + 20, cy0 + 20, 178, 30, 15);
  ctx.fillStyle = "rgba(10,14,22,0.85)"; ctx.fill();
  ctx.strokeStyle = "rgba(74,222,128,0.55)"; ctx.stroke();
  ctx.fillStyle = C.mint;
  ctx.beginPath(); ctx.arc(cx0 + 38, cy0 + 35, 5, 0, Math.PI * 2); ctx.fill();
  ctx.textAlign = "left"; ctx.textBaseline = "middle";
  ctx.fillStyle = C.text; ctx.font = `700 12px ${FONT_MONO}`;
  ctx.fillText("LIVE BIOMECH · Adv=4", cx0 + 50, cy0 + 35);

  roundRectPath(cx0 + 24, cy0 + ch - 60, cw - 48, 42, 10);
  ctx.fillStyle = "rgba(10,14,22,0.88)"; ctx.fill();
  ctx.strokeStyle = "rgba(229,181,103,0.45)"; ctx.stroke();
  ctx.textAlign = "center";
  ctx.fillStyle = C.gold; ctx.font = `700 18px ${FONT_UI}`;
  ctx.fillText(tel.label || "WeightShift · 重心对抗", cx0 + cw * 0.5, cy0 + ch - 39);

  // Left Panel: 4 Biomechanical motion cards + LiveSim info
  const lx = 36, lw = 476;
  const clips = [
    { key: "WeightShift", title: "01 · WeightShift 重心对抗", desc: "骨盆横移与胸廓反倾（Contrapposto r = -0.99）" },
    { key: "Wave", title: "02 · Wave 肩主导柔美挥手", desc: "ArmRA 主导单弧线 + 左臂自然平衡 + 头部跟随" },
    { key: "Cheer", title: "03 · Cheer 流畅举升", desc: "0.80×W DQS 零肘折痕 + 胸衣腰侧完全封缝" },
    { key: "Crouch", title: "04 · Crouch 髋铰链下蹲", desc: "躯干微倾联动下蹲，零蛙腿畸变与膝盖断层" },
  ];
  clips.forEach((cl, i) => {
    const cy = 76 + i * 164;
    const active = (tel.label || "").toLowerCase().includes(cl.key.toLowerCase());
    roundRectPath(lx, cy, lw, 146, 10);
    ctx.fillStyle = active ? "rgba(229,181,103,0.14)" : "#101622"; ctx.fill();
    ctx.strokeStyle = active ? C.gold : "rgba(255,255,255,0.08)";
    ctx.lineWidth = active ? 1.8 : 1; ctx.stroke();

    ctx.textAlign = "left"; ctx.textBaseline = "middle";
    ctx.fillStyle = active ? C.gold : C.text; ctx.font = `700 17px ${FONT_UI}`;
    ctx.fillText(cl.title, lx + 20, cy + 44);
    ctx.fillStyle = active ? "#E2E8F0" : C.muted; ctx.font = `500 13.5px ${FONT_UI}`;
    ctx.fillText(cl.desc, lx + 20, cy + 88);
    if (active) {
      ctx.fillStyle = C.mint; ctx.font = `700 12px ${FONT_MONO}`;
      ctx.fillText("● ACTIVE PLAYBACK", lx + 20, cy + 120);
    }
  });

  // LiveSim summary card bottom-left
  roundRectPath(lx, 744, lw, 268, 10);
  ctx.fillStyle = "#101622"; ctx.fill();
  ctx.strokeStyle = "rgba(56,189,248,0.32)"; ctx.stroke();
  ctx.textAlign = "left"; ctx.fillStyle = C.cyan; ctx.font = `700 14px ${FONT_MONO}`;
  ctx.fillText("ACTIVE XPBD LIVESIM CHANNELS", lx + 20, 778);
  const sims = [
    ["Back Hair · 长发飘带", "连续纵贯网格 · 零横撕"],
    ["Skirt · 多层礼服裙摆", "自然摆动惯性跟随"],
    ["Arm DQS · 双四元数蒙皮", "0.80×W 自适应平滑过渡"],
    ["Torso Coupling", "大臂 → 小臂 → 手腕相位滞后"],
  ];
  sims.forEach((s, i) => {
    const sy = 822 + i * 44;
    ctx.fillStyle = C.text; ctx.font = `600 13.5px ${FONT_UI}`;
    ctx.fillText(s[0], lx + 20, sy);
    ctx.textAlign = "right"; ctx.fillStyle = C.muted; ctx.font = `500 12.5px ${FONT_UI}`;
    ctx.fillText(s[1], lx + lw - 20, sy);
    ctx.textAlign = "left";
  });

  // Right Panel: Real-Time Rolling Biomechanics Oscilloscope!
  const rx = 1408, rw = 476;
  roundRectPath(rx, 76, rw, 936, 12);
  ctx.fillStyle = "#101622"; ctx.fill();
  ctx.strokeStyle = "rgba(255,255,255,0.10)"; ctx.stroke();

  ctx.textAlign = "left"; ctx.fillStyle = C.gold; ctx.font = `700 15px ${FONT_MONO}`;
  ctx.fillText("REAL-TIME KINEMATIC CURVES", rx + 22, 108);
  ctx.fillStyle = C.muted; ctx.font = `500 13px ${FONT_UI}`;
  ctx.fillText("骨骼角度实时示波器（滚动窗口 3.5 秒）", rx + 22, 134);

  const channels = [
    { key: "armRA", label: "ArmRA · 右大臂抬升 (°)", min: -15, max: 75, col: C.gold },
    { key: "armRB", label: "ArmRB · 右小臂柔弯 (°)", min: -20, max: 35, col: C.cyan },
    { key: "armLA", label: "ArmLA · 左臂平衡摆动 (°)", min: -15, max: 50, col: C.mint },
    { key: "bz",    label: "BodyAngleZ · 胸廓对抗倾角 (°)", min: -12, max: 12, col: C.rose },
    { key: "by",    label: "BodyAngleY · 呼吸与下蹲起伏", min: -15, max: 15, col: "#A78BFA" },
  ];
  const winFrames = Math.floor(3.5 * fps);
  const allTel = seq?.telemetry || [];

  channels.forEach((chItem, ci) => {
    const oy = 174 + ci * 164;
    const oh = 136;
    roundRectPath(rx + 20, oy, rw - 40, oh, 8);
    ctx.fillStyle = "#0B0F17"; ctx.fill();
    ctx.strokeStyle = "rgba(255,255,255,0.07)"; ctx.stroke();

    ctx.textAlign = "left"; ctx.fillStyle = C.text; ctx.font = `600 13px ${FONT_UI}`;
    ctx.fillText(chItem.label, rx + 32, oy + 20);
    const curVal = tel[chItem.key] ?? 0;
    ctx.textAlign = "right"; ctx.fillStyle = chItem.col; ctx.font = `700 14px ${FONT_MONO}`;
    ctx.fillText(Number(curVal).toFixed(1), rx + rw - 32, oy + 20);

    // Zero baseline
    const plotX = rx + 32, plotW = rw - 64, plotY = oy + 36, plotH = oh - 48;
    const zeroFrac = clamp01((0 - chItem.min) / (chItem.max - chItem.min));
    const zy = plotY + plotH * (1 - zeroFrac);
    ctx.strokeStyle = "rgba(255,255,255,0.10)"; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(plotX, zy); ctx.lineTo(plotX + plotW, zy); ctx.stroke();

    // Waveform
    if (allTel.length > 1) {
      ctx.strokeStyle = chItem.col; ctx.lineWidth = 2.2;
      ctx.beginPath();
      const startF = Math.max(0, fIdx - winFrames);
      for (let k = startF; k <= fIdx; k++) {
        const px = plotX + ((k - startF) / Math.max(1, winFrames)) * plotW;
        const v = allTel[k]?.[chItem.key] ?? 0;
        const py = plotY + plotH * (1 - clamp01((v - chItem.min) / (chItem.max - chItem.min)));
        if (k === startF) ctx.moveTo(px, py); else ctx.lineTo(px, py);
      }
      ctx.stroke();
    }
  });
}

function renderStage08DualFinale(lt) {
  const fps = LIVE?.fps || 30;
  const fMain = Math.min((LIVE?.sequences?.finale_main?.frames || 1) - 1, Math.floor(lt * fps));
  const fComp = Math.min((LIVE?.sequences?.finale_companion?.frames || 1) - 1, Math.floor(lt * fps));
  const imgMain = getLiveFrameSync("finale_main", fMain);
  const imgComp = getLiveFrameSync("finale_companion", fComp);
  const telM = LIVE?.sequences?.finale_main?.telemetry?.[fMain] || {};
  const telC = LIVE?.sequences?.finale_companion?.telemetry?.[fComp] || {};

  const cards = [
    {
      x: 36, img: imgMain, name: "Dorothy · Nostalgia", tag: "裸臂繁复礼服 · 高难遮挡重建",
      stats: `232 层精拆  ·  Rust 8.30s  ·  PSNR 44.50 dB  ·  ≤5/255 99.53%`,
      liveLbl: telM.label || "Wave · 裸臂流畅挥手", col: C.gold,
    },
    {
      x: 976, img: imgComp, name: "Sakura · Uniform", tag: "水手服长袖百褶裙 · 通用实测",
      stats: `201 层精拆  ·  Rust 7.00s  ·  PSNR 51.55 dB  ·  ≤5/255 99.79%`,
      liveLbl: telC.label || "Wave · 水手服长袖挥手", col: C.cyan,
    },
  ];

  const cardW = 908, cardH = 936, y0 = 76;
  cards.forEach((item) => {
    roundRectPath(item.x, y0, cardW, cardH, 14);
    ctx.fillStyle = "#0B0F17"; ctx.fill();
    ctx.strokeStyle = item.col === C.gold ? "rgba(229,181,103,0.42)" : "rgba(56,189,248,0.42)";
    ctx.lineWidth = 1.6; ctx.stroke();

    if (item.img) {
      ctx.save();
      roundRectPath(item.x + 2, y0 + 2, cardW - 4, cardH - 4, 12);
      ctx.clip();
      drawContain(item.img, item.x + 2, y0 + 2, cardW - 4, cardH - 110, 6);
      ctx.restore();
    }

    // Top live motion pill
    roundRectPath(item.x + 20, y0 + 20, 268, 32, 16);
    ctx.fillStyle = "rgba(10,14,22,0.86)"; ctx.fill();
    ctx.strokeStyle = "rgba(74,222,128,0.5)"; ctx.stroke();
    ctx.fillStyle = C.mint;
    ctx.beginPath(); ctx.arc(item.x + 38, y0 + 36, 5, 0, Math.PI * 2); ctx.fill();
    ctx.textAlign = "left"; ctx.textBaseline = "middle";
    ctx.fillStyle = C.text; ctx.font = `600 13px ${FONT_UI}`;
    ctx.fillText(item.liveLbl, item.x + 52, y0 + 36);

    // Bottom studio info bar
    const by = y0 + cardH - 96;
    roundRectPath(item.x + 18, by, cardW - 36, 78, 10);
    ctx.fillStyle = "rgba(14, 20, 32, 0.92)"; ctx.fill();
    ctx.strokeStyle = "rgba(255,255,255,0.10)"; ctx.stroke();

    ctx.textAlign = "left";
    ctx.fillStyle = C.text; ctx.font = `700 20px ${FONT_UI}`;
    ctx.fillText(item.name, item.x + 36, by + 26);
    ctx.textAlign = "right";
    ctx.fillStyle = item.col; ctx.font = `600 13.5px ${FONT_UI}`;
    ctx.fillText(item.tag, item.x + cardW - 36, by + 26);

    ctx.textAlign = "left";
    ctx.fillStyle = C.muted; ctx.font = `600 13.5px ${FONT_MONO}`;
    ctx.fillText(item.stats, item.x + 36, by + 56);
  });
}

function renderStage09Outro(lt) {
  const fadeIn = easeOutCubic(clamp01(lt / 0.7));
  const fadeOut = lt > 2.3 ? clamp01(1 - (lt - 2.3) / 0.7) : 1.0;
  ctx.save();
  ctx.globalAlpha = fadeIn * fadeOut;

  const aura = ctx.createRadialGradient(W * 0.5, H * 0.46, 20, W * 0.5, H * 0.46, 520);
  aura.addColorStop(0, "rgba(229,181,103,0.18)");
  aura.addColorStop(1, "rgba(0,0,0,0)");
  ctx.fillStyle = aura; ctx.fillRect(0, 60, W, H - 104);

  ctx.textAlign = "center"; ctx.textBaseline = "middle";
  ctx.fillStyle = C.gold; ctx.font = `700 18px ${FONT_MONO}`;
  ctx.fillText("SNOW-LIVE2D · RUST NEON-LAYERCRAFT + PSD2LIVE 4.1.1", W * 0.5, 385);

  ctx.fillStyle = C.text; ctx.font = `700 52px ${FONT_UI}`;
  ctx.fillText("单张立绘 → 全自动交互式 Live2D", W * 0.5, 460);

  // 5 Pipeline pills
  const steps = ["单张立绘", "Rust 8s 精拆 232 层", "99.5%+ 还原自检", "18 枢轴自动绑骨", "交互式 WebGL Live2D"];
  const pillW = 266, gap = 26;
  const totalW = steps.length * pillW + (steps.length - 1) * gap;
  const sx = (W - totalW) * 0.5;
  steps.forEach((st, i) => {
    const px = sx + i * (pillW + gap);
    const py = 560;
    roundRectPath(px, py, pillW, 56, 10);
    ctx.fillStyle = "#121824"; ctx.fill();
    ctx.strokeStyle = i === 1 || i === 4 ? C.gold : "rgba(255,255,255,0.16)";
    ctx.lineWidth = 1.4; ctx.stroke();

    ctx.fillStyle = i === 1 || i === 4 ? C.gold : C.text;
    ctx.font = `700 16px ${FONT_UI}`;
    ctx.fillText(st, px + pillW * 0.5, py + 28);

    if (i < steps.length - 1) {
      ctx.fillStyle = C.gold; ctx.font = `700 18px ${FONT_MONO}`;
      ctx.fillText("→", px + pillW + gap * 0.5, py + 28);
    }
  });

  ctx.fillStyle = C.muted; ctx.font = `600 15px ${FONT_MONO}`;
  ctx.fillText("10×+ RUST SPEEDUP · ZERO BREAK-ARM KINKS · 6-GATE CLOSED-LOOP QA", W * 0.5, 678);
  ctx.restore();
}

function getStage(t) {
  for (const s of STAGES) {
    if (t >= s.t0 && t < s.t1) return s;
  }
  return STAGES[STAGES.length - 1];
}

function renderFrameSync(t) {
  t = Math.max(0, Math.min(TOTAL_DUR, t));
  const stage = getStage(t);
  const lt = t - stage.t0;

  drawBackground();

  if (stage.id === "pano") renderStage01Panorama(t, lt);
  else if (stage.id === "hair") renderAnatomyBatch("backhair", lt, stage.t1 - stage.t0, 1.38, 0.04);
  else if (stage.id === "head") renderAnatomyBatch("head", lt, stage.t1 - stage.t0, 2.25, 0.0);
  else if (stage.id === "body") renderAnatomyBatch("body", lt, stage.t1 - stage.t0, 1.48, 0.14);
  else if (stage.id === "rust") renderStage05RustCore(lt);
  else if (stage.id === "expr") renderStage06Expressions(lt);
  else if (stage.id === "bio") renderStage07Biomech(lt);
  else if (stage.id === "dual") renderStage08DualFinale(lt);
  else renderStage09Outro(lt);

  // Subtle cross-fade dip (0.18s) at stage boundaries for silky cinema flow
  const fadeEdge = 0.18;
  if (lt < fadeEdge && stage.t0 > 0) {
    ctx.fillStyle = `rgba(10,14,22,${(1 - lt / fadeEdge) * 0.65})`;
    ctx.fillRect(0, 58, W, H - 102);
  } else if (stage.t1 - t < fadeEdge && stage.t1 < TOTAL_DUR) {
    ctx.fillStyle = `rgba(10,14,22,${(1 - (stage.t1 - t) / fadeEdge) * 0.65})`;
    ctx.fillRect(0, 58, W, H - 102);
  }

  const rightMeta = `Rust ${DATA.rust_time_s.toFixed(2)}s · 11.77× · #001–#${DATA.total_layers} / ${DATA.total_layers} · PSNR ${(DATA.metrics?.psnr_fg || 44.77).toFixed(2)} dB`;
  drawHeaderFooter(t, stage, rightMeta);
}

// Async render API used by Playwright deterministic frame exporter (preloads live frame before drawing)
window.renderAt = async function(t) {
  t = Math.max(0, Math.min(TOTAL_DUR, t));
  const stage = getStage(t);
  const lt = t - stage.t0;
  const fps = LIVE?.fps || 30;
  if (stage.id === "expr") await ensureLiveFrame("main_expr", Math.floor(lt * fps));
  else if (stage.id === "bio") await ensureLiveFrame("main_motion", Math.floor(lt * fps));
  else if (stage.id === "dual") {
    await Promise.all([
      ensureLiveFrame("finale_main", Math.floor(lt * fps)),
      ensureLiveFrame("finale_companion", Math.floor(lt * fps)),
    ]);
  }
  renderFrameSync(t);
  return true;
};

async function init() {
  const [dResp, lResp] = await Promise.all([
    fetch("showcase_data.json"),
    fetch("live_telemetry.json"),
  ]);
  DATA = await dResp.json();
  LIVE = await lResp.json();
  DATA._byId = Object.fromEntries(DATA.layers.map((l) => [l.id, l]));

  // Preload core character images + spotlights + all 232 thumbs & dark-layer masks + batch card images
  const urls = new Set([
    DATA.character_full,
    DATA.character_original,
    ...Object.values(DATA.spotlights || {}).map((s) => s.path),
    ...DATA.layers.map((l) => l.thumb),
    ...DATA.layers.filter((l) => l.is_dark && l.mask).map((l) => l.mask),
  ]);
  for (const b of Object.values(DATA.batches || {})) {
    for (const id of b.ids || []) {
      const l = DATA._byId[id];
      if (!l) continue;
      urls.add(l.img);
      if (l.mask) urls.add(l.mask);
    }
  }
  await Promise.all([...urls].map(loadImage));
  // Preload first frame of each live sequence
  await Promise.all([
    ensureLiveFrame("main_expr", 0),
    ensureLiveFrame("main_motion", 0),
    ensureLiveFrame("finale_main", 0),
    ensureLiveFrame("finale_companion", 0),
  ]);

  document.getElementById("loading-mask").style.display = "none";
  window.__SHOWCASE_READY = true;
  renderFrameSync(0);

  if (!IS_RENDER) {
    setupInteractivePlayer();
  }
}

function setupInteractivePlayer() {
  const btnPlay = document.getElementById("btn-play");
  const scrubber = document.getElementById("scrubber");
  const tc = document.getElementById("tc");
  const bgm = document.getElementById("bgm");
  bgm.src = "audio/bgm_sfx.wav";
  const jumps = document.getElementById("stage-jumps");

  STAGES.forEach((s) => {
    const b = document.createElement("button");
    b.className = "hud-btn";
    b.textContent = `${s.code} ${s.title}`;
    b.onclick = () => {
      curT = s.t0 + 0.05;
      if (!bgm.paused) bgm.currentTime = curT;
      renderFrameSync(curT);
    };
    jumps.appendChild(b);
  });

  let playing = true;
  let curT = 0;
  let lastTs = performance.now();

  btnPlay.onclick = () => {
    playing = !playing;
    btnPlay.textContent = playing ? "Pause" : "Play";
    btnPlay.classList.toggle("active", playing);
    if (playing) {
      bgm.currentTime = curT;
      bgm.play().catch(() => {});
      lastTs = performance.now();
    } else {
      bgm.pause();
    }
  };
  scrubber.oninput = () => {
    curT = Number(scrubber.value);
    if (!bgm.paused) bgm.currentTime = curT;
    renderFrameSync(curT);
  };

  function loop(now) {
    const dt = Math.min((now - lastTs) / 1000, 0.08);
    lastTs = now;
    if (playing) {
      curT += dt;
      if (curT >= TOTAL_DUR) curT = 0;
      scrubber.value = curT.toFixed(2);
      tc.textContent = `${fmtTime(curT)} / ${fmtTime(TOTAL_DUR)}`;
      // Preload upcoming live frames 3 frames ahead
      const st = getStage(curT);
      const lt = curT - st.t0;
      const fps = LIVE?.fps || 30;
      if (st.id === "expr") ensureLiveFrame("main_expr", Math.floor(lt * fps) + 2);
      else if (st.id === "bio") ensureLiveFrame("main_motion", Math.floor(lt * fps) + 2);
      else if (st.id === "dual") {
        ensureLiveFrame("finale_main", Math.floor(lt * fps) + 2);
        ensureLiveFrame("finale_companion", Math.floor(lt * fps) + 2);
      }
      renderFrameSync(curT);
    }
    requestAnimationFrame(loop);
  }
  requestAnimationFrame(loop);
}

init();
</script>
</body>
</html>
"""


def write_showcase_html(out_dir: Path) -> Path:
    html_path = out_dir / "index.html"
    html_path.write_text(SHOWCASE_HTML, encoding="utf-8")
    print(f"[build] Wrote interactive + deterministic showcase -> {html_path}")
    return html_path


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


def _start_local_server(directory: Path):
    handler = functools.partial(_QuietHandler, directory=str(directory))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    httpd.daemon_threads = True
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, port


def render_mp4_and_sheet(
    out_dir: Path,
    out_mp4: Path,
    audio_wav: Path | None = None,
    duration_s: float = 77.0,
    fps: int = 30,
) -> tuple[Path, Path]:
    write_showcase_html(out_dir)
    httpd, port = _start_local_server(out_dir)
    url = f"http://127.0.0.1:{port}/index.html?render=1"
    n_frames = int(round(duration_s * fps))
    print(f"[render] Starting 1080p@{fps}fps render ({n_frames} frames) via {url}")

    ff_cmd = [
        "ffmpeg",
        "-y",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "-framerate",
        str(fps),
        "-i",
        "-",
    ]
    if audio_wav and audio_wav.exists():
        ff_cmd += ["-i", str(audio_wav), "-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", "192k"]
    ff_cmd += [
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "17",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        "-shortest",
        str(out_mp4),
    ]

    sheet_times = [2.6, 5.5, 9.5, 13.5, 19.0, 23.0, 29.0, 33.0, 38.0, 41.8, 46.5, 49.0, 56.8, 60.5, 67.5, 75.2]
    sheet_frames: dict[int, bytes] = {}
    sheet_indices = {int(round(ts * fps)): ts for ts in sheet_times}

    t_start = time.time()
    ff_log_path = out_dir / "ffmpeg_render.log"
    ff_log = open(ff_log_path, "wb")
    proc = subprocess.Popen(ff_cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=ff_log)
    assert proc.stdin is not None

    def _find_chromium_exe() -> str | None:
        root = Path.home() / "AppData" / "Local" / "ms-playwright"
        if root.exists():
            for c in sorted(root.glob("chromium-*/chrome-win64/chrome.exe"), reverse=True):
                if c.exists():
                    return str(c)
        return None

    try:
        with sync_playwright() as pw:
            exe = _find_chromium_exe()
            launch_kw = {"headless": True}
            if exe:
                launch_kw["executable_path"] = exe
            browser = pw.chromium.launch(**launch_kw)
            page = browser.new_page(viewport={"width": 1920, "height": 1080})
            page.goto(url, wait_until="domcontentloaded")
            page.wait_for_function("() => window.__SHOWCASE_READY === true", timeout=60000)
            print("[render] Showcase page ready! Streaming frames to FFmpeg...", flush=True)

            for fi in range(n_frames):
                t = fi / fps
                page.evaluate("async (t) => { await window.renderAt(t); }", t)
                jpg = page.screenshot(type="jpeg", quality=94)
                proc.stdin.write(jpg)
                if fi in sheet_indices:
                    sheet_frames[fi] = jpg
                if fi == 0 or (fi + 1) % 150 == 0 or fi == n_frames - 1:
                    elapsed = time.time() - t_start
                    rate = (fi + 1) / max(0.01, elapsed)
                    print(f"[render] {fi + 1}/{n_frames} frames ({100*(fi+1)/n_frames:.1f}%) | {rate:.1f} fps | {elapsed:.1f}s", flush=True)
            browser.close()
    finally:
        proc.stdin.close()
        ret = proc.wait()
        ff_log.close()
        httpd.shutdown()
        if ret != 0:
            stderr_out = ff_log_path.read_text(encoding="utf-8", errors="ignore")
            raise RuntimeError(f"FFmpeg failed (code {ret}): {stderr_out[-800:]}")

    # Build 4x4 16-frame QA contact sheet for immediate visual verification
    import io
    cw, ch = 640, 360
    sheet = Image.new("RGB", (cw * 4, ch * 4), (10, 14, 22))
    draw = ImageDraw.Draw(sheet)
    for idx, ts in enumerate(sheet_times):
        fi = int(round(ts * fps))
        raw = sheet_frames.get(fi)
        if not raw:
            continue
        im = Image.open(io.BytesIO(raw)).resize((cw, ch), Image.Resampling.LANCZOS)
        r, c = divmod(idx, 4)
        sheet.paste(im, (c * cw, r * ch))
        draw.rectangle([c * cw + 6, r * ch + 6, c * cw + 96, r * ch + 28], fill=(10, 14, 22))
        draw.text((c * cw + 12, r * ch + 11), f"t={ts:.1f}s", fill=(229, 181, 103))

    sheet_path = out_dir / "qa_showcase_sheet.png"
    sheet.save(sheet_path, optimize=True)
    print(f"[render] DONE! MP4 -> {out_mp4} ({out_mp4.stat().st_size / 1e6:.2f} MB) | QA Sheet -> {sheet_path}")
    return out_mp4, sheet_path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", required=True, type=Path)
    ap.add_argument("--out-mp4", required=True, type=Path)
    ap.add_argument("--audio", type=Path, default=None)
    ap.add_argument("--duration", type=float, default=77.0)
    ap.add_argument("--fps", type=int, default=30)
    args = ap.parse_args()
    render_mp4_and_sheet(args.out_dir, args.out_mp4, args.audio, args.duration, args.fps)


if __name__ == "__main__":
    main()

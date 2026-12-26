"""Patch PSD2Live exported WebGL player, side-by-side compare.html, and angry.exp3.json.

Applies battle-tested snow-live2d enhancements:
1. Non-collapsing angry expression preset (both in .exp3.json and WebGL player).
2. Smooth circular radial gaze clamping + lerp damping (prevents corner face distortion on 3/4 poses).
3. Clean automation hook `window.__p2l` for deterministic video recording.
4. Side-by-side comparison page `compare.html` (static input vs live WebGL Live2D).
"""

import argparse
import json
import os
import shutil

ANGRY_EXP3 = {
    "Type": "Live2D Expression",
    "FadeInTime": 0.5,
    "FadeOutTime": 0.5,
    "Parameters": [
        {"Id": "ParamMouthForm", "Value": -0.5, "Blend": "Overwrite"},
        {"Id": "ParamEyeLOpen", "Value": 1.06, "Blend": "Multiply"},
        {"Id": "ParamEyeROpen", "Value": 1.06, "Blend": "Multiply"},
        {"Id": "ParamBrowLY", "Value": -0.45, "Blend": "Add"},
        {"Id": "ParamBrowRY", "Value": -0.45, "Blend": "Add"},
        {"Id": "ParamEyeLForm", "Value": 0.0, "Blend": "Overwrite"},
        {"Id": "ParamEyeRForm", "Value": 0.0, "Blend": "Overwrite"},
        {"Id": "ParamBrowLAngle", "Value": -0.65, "Blend": "Overwrite"},
        {"Id": "ParamBrowRAngle", "Value": -0.65, "Blend": "Overwrite"},
        {"Id": "ParamBrowLForm", "Value": -0.5, "Blend": "Overwrite"},
        {"Id": "ParamBrowRForm", "Value": -0.5, "Blend": "Overwrite"},
        {"Id": "ParamEyeLSquint", "Value": 0.0, "Blend": "Overwrite"},
        {"Id": "ParamEyeRSquint", "Value": 0.0, "Blend": "Overwrite"},
    ],
}

INDEX_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
  html, body {{ margin: 0; height: 100%; background: #f4f4f4; font: 14px system-ui, sans-serif; color: #222; }}
  main {{ display: flex; flex-direction: column; height: 100%; }}
  canvas {{ flex: 1; width: 100%; min-height: 0; touch-action: none; }}
  nav {{ display: flex; gap: 12px; align-items: center; padding: 8px 12px; flex-wrap: wrap; background: #fff; border-top: 1px solid #e4e7ec; }}
  #error {{ color: #b00020; }}
</style>
</head>
<body>
<main>
  <canvas id="stage"></canvas>
  <nav>
    <label>Clip <select id="clip"><option value="">(none)</option></select></label>
    <label>Expression <select id="expression"><option value="">(none)</option></select></label>
    <label>Mouth <input id="mouth" type="range" min="0" max="1" step="0.01" value="0.75"></label>
    <label id="advanced-label" hidden><input id="advanced" type="checkbox"> Advanced</label>
    <span id="hit"></span>
    <span id="error"></span>
  </nav>
</main>
<script type="module">
import {{ P2LPlayer }} from "./p2l.js";

const canvas = document.getElementById("stage");
try {{
  const player = await P2LPlayer.create(canvas, "p2l_runtime.wasm", "{p2lrt_name}");
  const select = document.getElementById("clip");
  for (const id of player.clips) select.add(new Option(id, id));
  function resolveClip(name) {{
    if (!name) return "";
    const low = name.toLowerCase();
    return player.clips.find((c) => c.toLowerCase() === low) || "";
  }}
  select.onchange = () => player.play(resolveClip(select.value) || null);
  const defaultIdle = resolveClip("Idle");
  if (defaultIdle) {{
    select.value = defaultIdle;
    player.play(defaultIdle);
  }}

  const ANGRY_OVERRIDES = {{
    ParamMouthForm: -0.5,
    ParamBrowLY: -0.45,
    ParamBrowRY: -0.45,
    ParamBrowLAngle: -0.65,
    ParamBrowRAngle: -0.65,
    ParamBrowLForm: -0.5,
    ParamBrowRForm: -0.5,
    ParamEyeLForm: 0.0,
    ParamEyeRForm: 0.0,
    ParamEyeLSquint: 0.0,
    ParamEyeRSquint: 0.0,
    ParamEyeLOpen: 1.06,
    ParamEyeROpen: 1.06,
  }};
  const DEFAULT_PARAMS = {{}};
  for (const r of player.parameterRanges()) DEFAULT_PARAMS[r.id] = r.default;

  let customAngryWeight = 0;
  let customAngryTarget = 0;
  function applyExpression(val) {{
    if (val === "angry") {{
      player.expression(null);
      customAngryTarget = 1;
    }} else {{
      customAngryTarget = 0;
      player.expression(val || null);
    }}
  }}

  const expression = document.getElementById("expression");
  for (const id of player.expressions) expression.add(new Option(id, id));
  expression.onchange = () => applyExpression(expression.value);

  if (player.advancedFeatures) {{
    document.getElementById("advanced-label").hidden = false;
    document.getElementById("advanced").onchange = (e) => player.setAdvanced(e.target.checked ? player.advancedFeatures : 0);
  }}
  const mouthInput = document.getElementById("mouth");
  canvas.onpointerdown = (e) => {{ document.getElementById("hit").textContent = player.hitTest(e.clientX, e.clientY) ?? ""; }};
  // Keep a natural visibility floor (0.52..1.0) so closed thin anime mouths never collapse into a 0.4px invisible line
  function applyMouth(rawLevel) {{
    const clamped = Math.max(0, Math.min(1, Number(rawLevel) || 0));
    const effective = 0.52 + clamped * 0.48;
    player.lipSync(effective);
  }}
  mouthInput.oninput = (e) => applyMouth(e.target.value);
  applyMouth(mouthInput.value);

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

  let animTime = 0;
  let bodyDemoWeight = 0;
  function stepControl(dt = 1 / 60) {{
    animTime += dt;
    curX += (targetX - curX) * 0.14;
    curY += (targetY - curY) * 0.14;
    player.lookAt(curX, curY);

    const sway = Math.sin(animTime * 1.45);
    const sway2 = Math.cos(animTime * 0.95);
    const bodyBoost = 1.0 + bodyDemoWeight * 1.4;
    player.setParameter("ParamBodyAngleX", curX * 7.5 + sway2 * 2.2 * bodyBoost);
    player.setParameter("ParamBodyAngleY", curY * 4.5 + sway * 1.8 * bodyBoost);
    player.setParameter("ParamBodyAngleZ", curX * 5.0 + sway * 2.4 * bodyBoost);
    player.setParameter("ParamBodyLean", curX * 4.0 + sway2 * 1.5 * bodyBoost);
    player.setParameter("ParamBreath", 0.5 + 0.5 * Math.sin(animTime * 2.1));
    player.setParameter("ParamArmLSwing", sway * 0.35 * bodyBoost + curX * 0.25);
    player.setParameter("ParamArmRSwing", -sway * 0.35 * bodyBoost - curX * 0.25);

    if (Math.abs(customAngryWeight - customAngryTarget) > 0.001 || customAngryWeight > 0.001) {{
      customAngryWeight += (customAngryTarget - customAngryWeight) * 0.16;
      if (customAngryWeight < 0.002 && customAngryTarget === 0) customAngryWeight = 0;
      for (const [id, v] of Object.entries(ANGRY_OVERRIDES)) {{
        const def = DEFAULT_PARAMS[id] ?? 0;
        player.setParameter(id, def + (v - def) * customAngryWeight);
      }}
    }}
  }}

  let autoTick = true;
  let lastTickTs = performance.now();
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
    setAutoTick: (v) => {{ autoTick = v; }},
    setBodyBoost: (w) => {{ bodyDemoWeight = Number(w) || 0; }},
    stepFrame: (dt) => {{
      stepControl(dt);
      player.update(dt);
      player.draw();
    }},
    setExpression: (name) => {{
      expression.value = name || "";
      applyExpression(name || "");
    }},
    setClip: (name) => {{
      const resolved = resolveClip(name);
      select.value = resolved;
      player.play(resolved || null);
    }},
    setMouth: (level) => {{
      mouthInput.value = String(level);
      applyMouth(level);
    }},
    setLook: (rawX, rawY) => {{ [targetX, targetY] = clampGaze(rawX, rawY); }},
    ready: true,
  }};
}} catch (e) {{
  document.getElementById("error").textContent = String(e) + (location.protocol === "file:" ? " (serve this folder over http)" : "");
}}
</script>
</body>
</html>
"""

COMPARE_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} — 静态立绘 vs Live2D 对比</title>
<style>
  * {{ box-sizing: border-box; }}
  html, body {{ margin: 0; height: 100%; background: #0f1117; color: #f8fafc; font: 15px/1.5 system-ui, -apple-system, "Microsoft YaHei", "PingFang SC", sans-serif; }}
  .split-header {{ height: 76px; display: grid; grid-template-columns: 1fr 1fr; border-bottom: 2px solid #1f2937; }}
  .head-left {{ background: linear-gradient(90deg, #1a202c 0%, #262f40 100%); border-right: 3px solid #0f172a; padding: 0 32px; display: flex; align-items: center; justify-content: space-between; }}
  .head-right {{ background: linear-gradient(90deg, #3730a3 0%, #6d28d9 60%, #7c3aed 100%); padding: 0 32px; display: flex; align-items: center; justify-content: space-between; }}
  .head-main {{ display: flex; align-items: center; gap: 14px; font-size: 28px; font-weight: 900; letter-spacing: 0.04em; }}
  .head-pill {{ font-size: 13px; font-weight: 700; letter-spacing: 0.08em; padding: 4px 12px; border-radius: 999px; text-transform: uppercase; }}
  .head-left .head-pill {{ background: rgba(148,163,184,0.2); color: #cbd5e1; border: 1px solid rgba(148,163,184,0.35); }}
  .head-right .head-pill {{ background: rgba(255,255,255,0.18); color: #fff; border: 1px solid rgba(255,255,255,0.4); }}
  .head-sub {{ font-size: 15px; font-weight: 600; opacity: 0.88; }}
  .live-dot {{ width: 14px; height: 14px; border-radius: 50%; background: #4ade80; box-shadow: 0 0 12px #4ade80, 0 0 4px #fff; flex-shrink: 0; }}
  .grid {{ display: grid; grid-template-columns: 1fr 1fr; height: calc(100% - 76px); position: relative; }}
  .panel {{ display: flex; flex-direction: column; min-height: 0; position: relative; }}
  .panel-left {{ border-right: 3px solid #262f40; }}
  .stage-wrap {{ flex: 1; min-height: 0; display: flex; align-items: center; justify-content: center; background: #f5f6f8; position: relative; overflow: hidden; }}
  .stage-wrap img {{ max-width: 100%; max-height: 100%; object-fit: contain; }}
  iframe {{ width: 100%; height: 100%; border: none; background: #f5f6f8; }}
  .side-tag {{ position: absolute; top: 22px; left: 24px; z-index: 10; display: inline-flex; align-items: center; gap: 10px; padding: 9px 20px; border-radius: 12px; font-size: 19px; font-weight: 800; letter-spacing: 0.04em; pointer-events: none; }}
  .tag-static {{ background: rgba(30,41,59,0.88); color: #e2e8f0; border: 1.5px solid rgba(148,163,184,0.35); box-shadow: 0 6px 20px rgba(15,23,42,0.14); }}
  .tag-live {{ background: linear-gradient(135deg, #4338ca 0%, #7c3aed 100%); color: #fff; border: 1.5px solid rgba(221,214,254,0.6); box-shadow: 0 8px 26px rgba(99,102,241,0.35); }}
  .center-arrow {{ position: absolute; top: 50%; left: 50%; transform: translate(-50%, -50%); z-index: 20; width: 60px; height: 60px; border-radius: 50%; background: linear-gradient(135deg, #4338ca, #7c3aed); color: #fff; font-size: 28px; font-weight: 900; display: flex; align-items: center; justify-content: center; box-shadow: 0 10px 28px rgba(79,70,229,0.45); border: 3px solid #fff; pointer-events: none; }}
  #demo-badge {{ position: absolute; left: 50%; bottom: 62px; transform: translateX(-50%); padding: 10px 26px; border-radius: 999px; background: rgba(15,23,42,0.90); color: #fff; font-size: 20px; font-weight: 700; letter-spacing: 0.04em; backdrop-filter: blur(8px); box-shadow: 0 8px 24px rgba(0,0,0,0.28); border: 1px solid rgba(255,255,255,0.18); display: none; pointer-events: none; white-space: nowrap; z-index: 15; }}
</style>
</head>
<body>
<header class="split-header">
  <div class="head-left">
    <div class="head-main"><span>静态立绘</span><span class="head-pill">BEFORE · 静态原图</span></div>
    <span class="head-sub">单张 PNG · {title}</span>
  </div>
  <div class="head-right">
    <div class="head-main"><span class="live-dot"></span><span>Live2D</span><span class="head-pill">AFTER · 实时可动</span></div>
    <span class="head-sub">全身骨骼 + 表情 + 物理</span>
  </div>
</header>
<div class="grid">
  <section class="panel panel-left">
    <div class="stage-wrap">
      <div class="side-tag tag-static">静态立绘（原图）</div>
      <img src="./original.png" alt="静态原图立绘">
    </div>
  </section>
  <div class="center-arrow">→</div>
  <section class="panel">
    <div class="stage-wrap">
      <div class="side-tag tag-live"><span class="live-dot" style="width:10px;height:10px;"></span>Live2D 实时驱动</div>
      <iframe id="live-frame" src="./index.html" title="Live2D 实时预览"></iframe>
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


def main():
    parser = argparse.ArgumentParser(description="Patch PSD2Live web preview and angry.exp3.json.")
    parser.add_argument("--web-dir", required=True, help="Directory exported by `p2l export --target web`")
    parser.add_argument("--live2d-dir", default=None, help="Directory containing *.angry.exp3.json")
    parser.add_argument("--original-img", required=True, help="Original input image to show on the left of compare.html")
    parser.add_argument("--title", default="Live2D Character", help="Display title")
    parser.add_argument("--gaze-mode", choices=["gentle", "standard"], default="gentle", help="gentle for 3/4 poses, standard for front busts")
    args = parser.parse_args()

    p2lrt_files = [f for f in os.listdir(args.web_dir) if f.endswith(".p2lrt")]
    if not p2lrt_files:
        raise FileNotFoundError(f"No .p2lrt found in {args.web_dir}")
    p2lrt_files.sort(key=lambda f: os.path.getmtime(os.path.join(args.web_dir, f)), reverse=True)
    p2lrt_name = p2lrt_files[0]

    gaze = (
        {"gaze_x": 0.55, "gaze_y_up": 0.42, "gaze_y_down": 0.50, "max_r": 0.55}
        if args.gaze_mode == "gentle"
        else {"gaze_x": 0.80, "gaze_y_up": 0.70, "gaze_y_down": 0.75, "max_r": 0.85}
    )

    with open(os.path.join(args.web_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(INDEX_TEMPLATE.format(title=args.title, p2lrt_name=p2lrt_name, **gaze))

    shutil.copyfile(args.original_img, os.path.join(args.web_dir, "original.png"))
    with open(os.path.join(args.web_dir, "compare.html"), "w", encoding="utf-8") as f:
        f.write(COMPARE_TEMPLATE.format(title=args.title))

    if args.live2d_dir and os.path.isdir(args.live2d_dir):
        for fn in os.listdir(args.live2d_dir):
            if fn.endswith(".angry.exp3.json"):
                with open(os.path.join(args.live2d_dir, fn), "w", encoding="utf-8") as f:
                    json.dump(ANGRY_EXP3, f, indent=4)
                print(f"Patched angry expression: {os.path.join(args.live2d_dir, fn)}")

    print(f"Patched web preview: {args.web_dir} (model={p2lrt_name}, gaze={args.gaze_mode})")


if __name__ == "__main__":
    main()

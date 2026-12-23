#!/usr/bin/env python3
"""
snow-card renderer: converts a single-source-of-truth spec.json into:
  1. card.html  (self-contained HTML with embedded assets)
  2. card.png   (crisp 2x/3x Retina long card via Playwright Chromium)
  3. DESIGN.md or STYLE.md (AI-readable style specification synced with the card)
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import mimetypes
import re
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = SCRIPT_DIR / "templates"


# ---------------------------------------------------------------------------
# Color & Contrast Helpers
# ---------------------------------------------------------------------------

def normalize_hex(value: str, fallback: str = "#1D1D1F") -> str:
    if not isinstance(value, str):
        return fallback
    s = value.strip().lstrip("#")
    if len(s) == 3 and re.fullmatch(r"[0-9a-fA-F]{3}", s):
        s = "".join(ch * 2 for ch in s)
    if len(s) == 6 and re.fullmatch(r"[0-9a-fA-F]{6}", s):
        return f"#{s.upper()}"
    return fallback


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = normalize_hex(hex_color).lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def hex_to_rgba(hex_color: str, alpha: float) -> str:
    r, g, b = hex_to_rgb(hex_color)
    return f"rgba({r}, {g}, {b}, {alpha:.3f})"


def relative_luminance(hex_color: str) -> float:
    def channel(c: int) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = hex_to_rgb(hex_color)
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def contrast_ratio(hex_a: str, hex_b: str) -> float:
    la = relative_luminance(hex_a)
    lb = relative_luminance(hex_b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def best_text_on(bg_hex: str, dark: str = "#141524", light: str = "#FFFFFF") -> str:
    return light if contrast_ratio(bg_hex, light) >= contrast_ratio(bg_hex, dark) else dark


def resolve_theme(spec: dict[str, Any], template: str) -> dict[str, str]:
    raw = spec.get("theme") or {}
    mode = str(raw.get("mode", "dark" if template == "visual" else "light")).lower()
    if mode not in ("light", "dark"):
        mode = "dark" if template == "visual" else "light"

    if mode == "dark":
        canvas = normalize_hex(raw.get("canvas", "#141524"), "#141524")
        surface = normalize_hex(raw.get("surface", "#1C1E30"), "#1C1E30")
        surface_alt = normalize_hex(raw.get("surface_alt", "#23263B"), "#23263B")
        ink = normalize_hex(raw.get("ink", "#EAE4DA"), "#EAE4DA")
        muted = normalize_hex(raw.get("muted", "#8E93A8"), "#8E93A8")
        accent = normalize_hex(raw.get("accent", "#DF4E30"), "#DF4E30")
        border = raw.get("border") or "rgba(255, 255, 255, 0.10)"
        border_strong = raw.get("border_strong") or "rgba(255, 255, 255, 0.16)"
        swatch_border = "rgba(255, 255, 255, 0.16)"
        pill_bg = normalize_hex(raw.get("pill_bg", "#FFFFFF"), "#FFFFFF")
        pill_ink = best_text_on(pill_bg, dark=canvas, light="#FFFFFF")
        card_shadow = "0 4px 20px rgba(0, 0, 0, 0.28)"
        accent_soft = raw.get("accent_soft") or hex_to_rgba(accent, 0.12)
        accent_border = raw.get("accent_border") or hex_to_rgba(accent, 0.42)
    else:
        canvas = normalize_hex(raw.get("canvas", "#F5F5F7"), "#F5F5F7")
        surface = normalize_hex(raw.get("surface", "#FFFFFF"), "#FFFFFF")
        surface_alt = normalize_hex(raw.get("surface_alt", "#F5F5F7"), "#F5F5F7")
        ink = normalize_hex(raw.get("ink", "#1D1D1F"), "#1D1D1F")
        muted = normalize_hex(raw.get("muted", "#6E6E73"), "#6E6E73")
        accent = normalize_hex(raw.get("accent", "#0066CC"), "#0066CC")
        border = raw.get("border") or "rgba(0, 0, 0, 0.085)"
        border_strong = raw.get("border_strong") or "rgba(0, 0, 0, 0.14)"
        swatch_border = "rgba(0, 0, 0, 0.10)"
        pill_bg = normalize_hex(raw.get("pill_bg", ink), ink)
        pill_ink = best_text_on(pill_bg, dark="#1D1D1F", light="#FFFFFF")
        card_shadow = "0 1px 3px rgba(0, 0, 0, 0.03), 0 6px 18px rgba(0, 0, 0, 0.025)"
        accent_soft = raw.get("accent_soft") or hex_to_rgba(accent, 0.08)
        accent_border = raw.get("accent_border") or hex_to_rgba(accent, 0.34)

    accent_ink = best_text_on(accent, dark="#141524", light="#FFFFFF")
    specimen_bg = normalize_hex(
        (spec.get("specimen") or {}).get("frame_bg", surface),
        surface,
    )

    return {
        "mode": mode,
        "canvas": canvas,
        "surface": surface,
        "surface_alt": surface_alt,
        "ink": ink,
        "muted": muted,
        "accent": accent,
        "accent_ink": accent_ink,
        "accent_soft": accent_soft,
        "accent_border": accent_border,
        "border": border,
        "border_strong": border_strong,
        "swatch_border": swatch_border,
        "pill_bg": pill_bg,
        "pill_ink": pill_ink,
        "card_shadow": card_shadow,
        "specimen_bg": specimen_bg,
    }


# ---------------------------------------------------------------------------
# Asset Embedding
# ---------------------------------------------------------------------------

def embed_image_as_data_uri(img_path_str: str, base_dir: Path) -> str | None:
    if not img_path_str:
        return None
    if img_path_str.startswith(("data:", "http://", "https://")):
        return img_path_str
    candidate = Path(img_path_str)
    if not candidate.is_absolute():
        rel_spec = base_dir / candidate
        candidate = rel_spec if rel_spec.exists() else Path.cwd() / candidate
    if not candidate.exists() or not candidate.is_file():
        return None
    mime, _ = mimetypes.guess_type(str(candidate))
    if not mime:
        mime = "image/png"
    b64 = base64.b64encode(candidate.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def esc(text: Any) -> str:
    return html.escape(str(text if text is not None else ""), quote=True)


# ---------------------------------------------------------------------------
# HTML Builders
# ---------------------------------------------------------------------------

def build_specimen_html(spec: dict[str, Any], theme: dict[str, str], base_dir: Path) -> str:
    specimen = spec.get("specimen") or {}
    mode = str(specimen.get("mode", "web_hero")).lower()

    if mode == "custom_html" and specimen.get("custom_html"):
        return str(specimen["custom_html"])

    if mode == "screenshot":
        img_uri = embed_image_as_data_uri(str(specimen.get("image", "")), base_dir)
        chrome = str(specimen.get("chrome", "browser")).lower()
        height = int(specimen.get("height", 340))
        obj_pos = esc(specimen.get("object_position", "top center"))
        chrome_html = ""
        if chrome == "browser":
            url_bar = esc(specimen.get("url_bar") or spec.get("source") or "")
            chrome_html = (
                '<div class="preset-screenshot-chrome">'
                '<span class="chrome-dot"></span>'
                '<span class="chrome-dot"></span>'
                '<span class="chrome-dot"></span>'
                f'<span class="chrome-url">{url_bar}</span>'
                "</div>"
            )
        if img_uri:
            return (
                f"{chrome_html}"
                f'<img class="preset-screenshot-img" src="{img_uri}" '
                f'style="height:{height}px;object-position:{obj_pos};" alt="specimen screenshot" />'
            )
        return (
            f"{chrome_html}"
            f'<div style="height:{height}px;display:flex;align-items:center;justify-content:center;'
            f'color:var(--muted);font-family:var(--font-mono);font-size:12px;">'
            "SCREENSHOT NOT FOUND</div>"
        )

    if mode == "app_ui":
        bg = normalize_hex(specimen.get("bg", theme["surface"]), theme["surface"])
        fg = best_text_on(bg, dark=theme["ink"], light="#FFFFFF")
        app_title = esc(specimen.get("app_title") or spec.get("title", "App"))
        status_time = esc(specimen.get("status_time", "9:41"))
        cards = specimen.get("cards") or [
            {"title": "Primary Action", "meta": "Active focus state", "accent": True},
            {"title": "Secondary Module", "meta": "Clean surface hierarchy", "accent": False},
        ]
        card_blocks = []
        for c in cards[:3]:
            is_acc = bool(c.get("accent"))
            badge = (
                f'<span style="width:10px;height:10px;border-radius:9999px;background:{theme["accent"]};flex-shrink:0;"></span>'
                if is_acc
                else f'<span style="width:10px;height:10px;border-radius:9999px;border:1.5px solid {theme["border_strong"]};flex-shrink:0;"></span>'
            )
            card_bg = theme["accent_soft"] if is_acc else theme["surface_alt"]
            card_blocks.append(
                f'<div class="app-mini-card" style="background:{card_bg};">'
                f'<div><div class="app-mini-title">{esc(c.get("title", ""))}</div>'
                f'<div class="app-mini-meta">{esc(c.get("meta", ""))}</div></div>'
                f"{badge}</div>"
            )
        tabs = specimen.get("tab_items") or ["Today", "Explore", "Library", "Profile"]
        tab_html = "".join(
            f'<span style="color:{theme["accent"] if idx == 0 else "inherit"};">{esc(t)}</span>'
            for idx, t in enumerate(tabs[:4])
        )
        return (
            f'<div class="app-shell" style="background:{bg};color:{fg};">'
            f'<div class="app-statusbar"><span>{status_time}</span><span>5G · 100%</span></div>'
            f'<div class="app-header">{app_title}</div>'
            f'<div class="app-card-list">{"".join(card_blocks)}</div>'
            f'<div class="app-tabbar">{tab_html}</div>'
            "</div>"
        )

    # Default: web_hero declarative specimen
    nav_bg = normalize_hex(
        specimen.get("nav_bg", "#1D1D1F" if theme["mode"] == "light" else "#121318"),
        "#1D1D1F",
    )
    nav_ink = best_text_on(nav_bg, dark="#1D1D1F", light="#F5F5F7")
    hero_bg = normalize_hex(specimen.get("hero_bg", theme["specimen_bg"]), theme["specimen_bg"])
    hero_ink = best_text_on(hero_bg, dark=theme["ink"], light="#F5F5F7")
    nav_items = specimen.get("nav_items") or ["Overview", "Features", "Pricing", "Docs"]
    nav_links = "".join(f"<span>{esc(item)}</span>" for item in nav_items[:5])
    nav_logo = specimen.get("nav_logo_svg") or spec.get("logo_svg") or '<span style="font-weight:700;">●</span>'
    eyebrow = esc(specimen.get("eyebrow", "DESIGN SPECIMEN"))
    headline = esc(specimen.get("headline") or spec.get("title", "Headline"))
    subheadline = esc(specimen.get("subheadline") or spec.get("subtitle", ""))
    primary_cta = esc(specimen.get("primary_cta", "Get Started"))
    secondary_cta = esc(specimen.get("secondary_cta", "Learn more"))
    btn_radius = esc(specimen.get("button_radius", "9999px"))
    hero_svg = specimen.get("hero_svg") or ""
    graphic_block = f'<div class="preset-graphic">{hero_svg}</div>' if hero_svg else ""

    return (
        f'<div class="preset-nav" style="background:{nav_bg};color:{nav_ink};">'
        f'<span style="width:14px;height:14px;display:inline-flex;align-items:center;">{nav_logo}</span>'
        f'<div class="preset-nav-links">{nav_links}</div>'
        '<span style="opacity:0.75;">○</span>'
        "</div>"
        f'<div class="preset-hero" style="background:{hero_bg};color:{hero_ink};">'
        f'<div class="preset-eyebrow">{eyebrow}</div>'
        f'<div class="preset-headline">{headline}</div>'
        f'<div class="preset-sub">{subheadline}</div>'
        f"{graphic_block}"
        '<div class="preset-ctas">'
        f'<span class="preset-btn-primary" style="background:{theme["accent"]};color:{theme["accent_ink"]};border-radius:{btn_radius};">{primary_cta}</span>'
        f'<span class="preset-btn-secondary" style="color:{theme["accent"]};border-color:{theme["accent"]};border-radius:{btn_radius};">{secondary_cta}</span>'
        "</div>"
        "</div>"
    )


def render_product_html(spec: dict[str, Any], base_dir: Path, card_width: int) -> tuple[str, dict[str, str], list[str]]:
    warnings: list[str] = []
    theme = resolve_theme(spec, "product")
    tpl = (TEMPLATES_DIR / "product_card.html").read_text(encoding="utf-8")

    series = spec.get("series") or {}
    idx = str(series.get("index", "01")).zfill(2)
    total = str(series.get("total", "10")).zfill(2)
    series_counter = f"{idx} / {total}" if total else idx

    title = str(spec.get("title", "Untitled"))
    title_size = 38 if len(title) <= 12 else (32 if len(title) <= 20 else 27)

    logo_block = ""
    if spec.get("logo_svg"):
        logo_block = f'<div class="brand-logo">{spec["logo_svg"]}</div>'
    elif spec.get("logo_image"):
        uri = embed_image_as_data_uri(str(spec["logo_image"]), base_dir)
        if uri:
            logo_block = f'<div class="brand-logo"><img src="{uri}" alt="logo" /></div>'
        else:
            warnings.append(f"logo_image not found: {spec['logo_image']}")

    specimen_html = build_specimen_html(spec, theme, base_dir)
    specimen = spec.get("specimen") or {}
    token_left = specimen.get("token_left", "")
    token_right = specimen.get("token_right", theme["accent"])
    if token_left or token_right:
        token_bar_block = (
            '<div class="specimen-token-wrap">'
            '<div class="specimen-token-bar">'
            f'<span class="specimen-token-left">{esc(token_left)}</span>'
            f'<span class="specimen-token-right">{esc(token_right)}</span>'
            "</div></div>"
        )
    else:
        token_bar_block = ""

    palette = spec.get("palette") or []
    if len(palette) != 4:
        warnings.append(f"product template recommends 4 palette swatches, got {len(palette)}")
    ratios = [max(1, float(p.get("ratio", 25))) for p in palette]
    ratio_sum = sum(ratios) or 100.0
    ratio_segments = []
    palette_cards = []
    for p, r in zip(palette, ratios):
        hx = normalize_hex(p.get("hex", "#CCCCCC"))
        pct = (r / ratio_sum) * 100.0
        ratio_segments.append(
            f'<div class="ratio-seg" style="width:{pct:.2f}%;background:{hx};"></div>'
        )
        palette_cards.append(
            '<div class="swatch-card">'
            f'<div class="swatch-chip" style="background:{hx};"></div>'
            '<div class="swatch-info">'
            f'<div class="swatch-hex">{hx}</div>'
            f'<div class="swatch-name">{esc(p.get("name", ""))}</div>'
            "</div></div>"
        )

    tokens = spec.get("tokens") or []
    token_cards = []
    for t in tokens[:4]:
        token_cards.append(
            '<div class="token-card">'
            f'<div class="token-label">{esc(t.get("label", ""))}</div>'
            f'<div class="token-value">{esc(t.get("value", ""))}</div>'
            "</div>"
        )

    rules = spec.get("rules") or {}
    ai_prompt = spec.get("ai_prompt") or {}
    slug = str(spec.get("slug", "untitled"))
    file_path = str(spec.get("file_path") or f"snow-card/{slug}/DESIGN.md")

    replacements = {
        "{{PAGE_TITLE}}": esc(f"{title} — Snow Card"),
        "{{CARD_WIDTH}}": str(card_width),
        "{{CANVAS}}": theme["canvas"],
        "{{SURFACE}}": theme["surface"],
        "{{SURFACE_ALT}}": theme["surface_alt"],
        "{{INK}}": theme["ink"],
        "{{MUTED}}": theme["muted"],
        "{{BORDER}}": theme["border"],
        "{{BORDER_STRONG}}": theme["border_strong"],
        "{{ACCENT}}": theme["accent"],
        "{{ACCENT_INK}}": theme["accent_ink"],
        "{{ACCENT_SOFT}}": theme["accent_soft"],
        "{{PILL_BG}}": theme["pill_bg"],
        "{{PILL_INK}}": theme["pill_ink"],
        "{{SWATCH_BORDER}}": theme["swatch_border"],
        "{{CARD_SHADOW}}": theme["card_shadow"],
        "{{SPECIMEN_BG}}": theme["specimen_bg"],
        "{{TITLE_SIZE}}": str(title_size),
        "{{SERIES_COUNTER}}": esc(series_counter),
        "{{CATEGORY}}": esc(spec.get("category", "产品设计")),
        "{{LOGO_BLOCK}}": logo_block,
        "{{TITLE}}": esc(title),
        "{{SUBTITLE}}": esc(spec.get("subtitle", "")),
        "{{SPECIMEN_CONTENT}}": specimen_html,
        "{{TOKEN_BAR_BLOCK}}": token_bar_block,
        "{{PALETTE_TITLE}}": esc(spec.get("palette_title", "官方色板比例")),
        "{{RATIO_SEGMENTS}}": "".join(ratio_segments),
        "{{PALETTE_CARDS}}": "".join(palette_cards),
        "{{TOKENS_TITLE}}": esc(spec.get("tokens_title", "字体与形体参数")),
        "{{TOKEN_CARDS}}": "".join(token_cards),
        "{{RULE_DO}}": esc(rules.get("do", "")),
        "{{RULE_DONT}}": esc(rules.get("dont", "")),
        "{{PROMPT_LABEL}}": esc(ai_prompt.get("label", "喂给 AI 的风格指令")),
        "{{PROMPT_TEXT}}": esc(ai_prompt.get("text", "")),
        "{{FILE_PATH}}": esc(file_path),
        "{{SERIES_LABEL}}": esc(series.get("label", "snow-card · design-md")),
        "{{SERIES_AUTHOR}}": esc(series.get("author", "")),
    }
    for k, v in replacements.items():
        tpl = tpl.replace(k, v)
    return tpl, theme, warnings


def render_visual_html(spec: dict[str, Any], base_dir: Path, card_width: int) -> tuple[str, dict[str, str], list[str]]:
    warnings: list[str] = []
    theme = resolve_theme(spec, "visual")
    tpl = (TEMPLATES_DIR / "visual_card.html").read_text(encoding="utf-8")

    title = str(spec.get("title", "未命名风格"))
    title_size = 46 if len(title) <= 5 else (38 if len(title) <= 8 else 32)

    hero = spec.get("hero") or {}
    hero_aspect = str(hero.get("aspect", "4 / 4.55"))
    hero_pos = str(hero.get("object_position", "center center"))
    hero_uri = embed_image_as_data_uri(str(hero.get("image", "")), base_dir)

    palette = spec.get("palette") or []
    if len(palette) != 4:
        warnings.append(f"visual template recommends 4 palette swatches, got {len(palette)}")

    if hero_uri:
        hero_block = f'<img class="hero-img" src="{hero_uri}" alt="{esc(title)}" />'
    else:
        warnings.append("hero.image missing or not found; rendering geometric color-field fallback")
        c0 = normalize_hex(palette[0].get("hex", theme["canvas"])) if len(palette) > 0 else theme["canvas"]
        c1 = normalize_hex(palette[1].get("hex", theme["accent"])) if len(palette) > 1 else theme["accent"]
        c2 = normalize_hex(palette[2].get("hex", theme["muted"])) if len(palette) > 2 else theme["muted"]
        c3 = normalize_hex(palette[3].get("hex", theme["ink"])) if len(palette) > 3 else theme["ink"]
        hero_block = (
            f'<div class="hero-placeholder" style="background:linear-gradient(155deg,{c0} 0%,{c2} 52%,{c1} 100%);color:{best_text_on(c1)};">'
            f'<div style="position:absolute;inset:24px;border:1px solid {hex_to_rgba(c3, 0.35)};border-radius:4px;"></div>'
            f'<div style="position:absolute;right:34px;top:34px;width:96px;height:96px;border-radius:9999px;background:{hex_to_rgba(c3, 0.22)};"></div>'
            f'<div class="hero-placeholder-badge">COLOR FIELD PLACEHOLDER · ADD HERO IMAGE</div>'
            "</div>"
        )

    palette_cards = []
    for p in palette[:4]:
        hx = normalize_hex(p.get("hex", "#333333"))
        hex_ink = "#F7F5F0" if relative_luminance(hx) < 0.24 else "#141524"
        palette_cards.append(
            '<div class="v-swatch">'
            f'<div class="v-swatch-color" style="background:{hx};">'
            f'<span class="v-swatch-hex" style="color:{hex_ink};">{hx}</span>'
            "</div>"
            f'<div class="v-swatch-name">{esc(p.get("name", ""))}</div>'
            "</div>"
        )

    anatomy = spec.get("anatomy") or []
    anatomy_rows = []
    for item in anatomy[:5]:
        anatomy_rows.append(
            '<div class="anatomy-row">'
            f'<div class="anatomy-label">{esc(item.get("label", ""))}</div>'
            f'<div class="anatomy-desc">{esc(item.get("desc", ""))}</div>'
            "</div>"
        )

    scenes = spec.get("scenes") or []
    max_scene_len = max((len(str(s)) for s in scenes), default=0)
    scenes_cols = 4 if (len(scenes) == 4 and max_scene_len <= 6) else 2
    scene_chips = "".join(f'<div class="scene-chip">{esc(s)}</div>' for s in scenes[:6])

    domain = str(spec.get("domain", "anime")).lower()
    default_anatomy_title = {
        "anime": "画面特征拆解",
        "art": "画风技法拆解",
        "video": "影像语言拆解",
    }.get(domain, "画面特征拆解")
    default_scenes_title = {
        "anime": "适合拍什么题材",
        "art": "适合画什么题材",
        "video": "适合拍什么题材",
    }.get(domain, "适配视觉场景")

    ai_prompt = spec.get("ai_prompt") or {}
    series = spec.get("series") or {}
    idx = str(series.get("index", "01")).zfill(2)
    total = str(series.get("total", "10")).zfill(2)
    vol = str(series.get("volume", "VOL.01"))
    fig = str(series.get("figure", f"FIG.{idx}"))
    footer_right = str(spec.get("footer_right") or (f"{vol} · {idx}/{total}" if total else f"{vol} · {idx}"))

    slug = str(spec.get("slug", "untitled"))
    file_path = str(spec.get("file_path") or f"snow-card/{slug}/STYLE.md")
    file_strip_block = ""
    if spec.get("show_file_bar", False):
        file_strip_block = (
            '<div class="file-strip">'
            '<span class="file-strip-badge">STYLE.MD</span>'
            f'<span class="file-strip-path">{esc(file_path)}</span>'
            "</div>"
        )

    replacements = {
        "{{PAGE_TITLE}}": esc(f"{title} — Snow Card"),
        "{{CARD_WIDTH}}": str(card_width),
        "{{CANVAS}}": theme["canvas"],
        "{{SURFACE}}": theme["surface"],
        "{{SURFACE_ALT}}": theme["surface_alt"],
        "{{INK}}": theme["ink"],
        "{{MUTED}}": theme["muted"],
        "{{BORDER}}": theme["border"],
        "{{BORDER_STRONG}}": theme["border_strong"],
        "{{ACCENT}}": theme["accent"],
        "{{ACCENT_SOFT}}": theme["accent_soft"],
        "{{ACCENT_BORDER}}": theme["accent_border"],
        "{{HERO_ASPECT}}": esc(hero_aspect),
        "{{HERO_POSITION}}": esc(hero_pos),
        "{{HERO_BLOCK}}": hero_block,
        "{{HERO_CAPTION}}": esc(hero.get("caption", "")),
        "{{SERIES_FIG}}": esc(fig),
        "{{STYLE_TAG}}": esc(spec.get("style_tag", "美学风格")),
        "{{ENGLISH_TITLE}}": esc(spec.get("english_title", "")),
        "{{TITLE}}": esc(title),
        "{{TITLE_SIZE}}": str(title_size),
        "{{SERIES_INDEX}}": esc(idx),
        "{{PALETTE_CARDS}}": "".join(palette_cards),
        "{{ANATOMY_TITLE}}": esc(spec.get("anatomy_title", default_anatomy_title)),
        "{{ANATOMY_ROWS}}": "".join(anatomy_rows),
        "{{SCENES_TITLE}}": esc(spec.get("scenes_title", default_scenes_title)),
        "{{SCENES_COLS}}": str(scenes_cols),
        "{{SCENE_CHIPS}}": scene_chips,
        "{{PROMPT_LABEL}}": esc(ai_prompt.get("label", "AI 风格提示词配方")),
        "{{PROMPT_BADGE}}": esc(ai_prompt.get("badge", "KLING / MJ / NANO BANANA READY")),
        "{{PROMPT_TEXT}}": esc(ai_prompt.get("text", "")),
        "{{FILE_STRIP_BLOCK}}": file_strip_block,
        "{{FOOTER_LEFT}}": esc(spec.get("footer_left") or f"STYLE · {file_path}"),
        "{{FOOTER_RIGHT}}": esc(footer_right),
    }
    for k, v in replacements.items():
        tpl = tpl.replace(k, v)
    return tpl, theme, warnings


# ---------------------------------------------------------------------------
# AI-Readable Markdown Emitters
# ---------------------------------------------------------------------------

def emit_design_md(spec: dict[str, Any], theme: dict[str, str]) -> str:
    md_ext = spec.get("markdown") or {}
    title = spec.get("title", "Untitled")
    slug = spec.get("slug", "untitled")
    domain = spec.get("domain", "web")
    category = spec.get("category", "Product UI")
    source = spec.get("source", "")
    palette = spec.get("palette") or []
    tokens = spec.get("tokens") or []
    rules = spec.get("rules") or {}
    ai_prompt = spec.get("ai_prompt") or {}

    color_list = "\n".join(f'  - "{normalize_hex(p.get("hex", ""))}"' for p in palette)
    typo = md_ext.get("typography") or {}
    display_font = typo.get("display") or (tokens[0]["value"] if tokens else "System Sans")
    body_font = typo.get("body") or display_font
    mono_font = typo.get("mono") or "JetBrains Mono, SF Mono, monospace"

    lines = [
        "---",
        f'name: "{title}"',
        f'slug: "{slug}"',
        f'domain: "{domain}"',
        'template: "product"',
        f'theme_mode: "{theme["mode"]}"',
        f'category: "{category}"',
    ]
    if source:
        lines.append(f'source: "{source}"')
    lines += [
        'card_image: "./card.png"',
        f'accent_color: "{theme["accent"]}"',
        "primary_colors:",
        color_list or f'  - "{theme["canvas"]}"',
        "fonts:",
        f'  display: "{display_font}"',
        f'  body: "{body_font}"',
        f'  mono: "{mono_font}"',
        "---",
        "",
        f"# {title} — DESIGN.md",
        "",
        f'> **美学核心（North Star）**：{spec.get("subtitle", "")}',
        "",
        "## 1. Visual Philosophy & Core Principles",
        "",
    ]

    principles = md_ext.get("principles") or [
        f'以 `{theme["canvas"]}` 为主画布基底，保持清晰的明暗/表面层级与呼吸留白。',
        f'全站交互焦点严格收束至强调色 `{theme["accent"]}`，避免多主色争抢注意力。',
        f'必做：{rules.get("do", "")}',
        f'避坑：{rules.get("dont", "")}',
    ]
    for p in principles:
        lines.append(f"- {p}")

    lines += [
        "",
        "## 2. Palette Ratio & Color Tokens",
        "",
        "| HEX | 角色名 | 视觉占比 | 适用场景 |",
        "| :--- | :--- | :---: | :--- |",
    ]
    total_r = sum(max(1, float(p.get("ratio", 25))) for p in palette) or 100.0
    for p in palette:
        hx = normalize_hex(p.get("hex", "#CCCCCC"))
        pct = round((max(1, float(p.get("ratio", 25))) / total_r) * 100)
        lines.append(f'| `{hx}` | {p.get("name", "")} | {pct}% | {p.get("role", p.get("name", ""))} |')

    css_vars = md_ext.get("css_variables") or {
        "--bg-canvas": theme["canvas"],
        "--bg-surface": theme["surface"],
        "--text-primary": theme["ink"],
        "--text-muted": theme["muted"],
        "--accent-primary": theme["accent"],
        "--border-subtle": theme["border"],
        "--font-display": display_font,
        "--font-body": body_font,
        "--font-mono": mono_font,
    }
    lines += [
        "",
        "```css",
        ":root {",
    ]
    for k, v in css_vars.items():
        lines.append(f"  {k}: {v};")
    lines += [
        "}",
        "```",
        "",
        "## 3. Typography & Form Grammar",
        "",
        "| 维度 | 规范取值 |",
        "| :--- | :--- |",
    ]
    for t in tokens:
        lines.append(f'| {t.get("label", "")} | `{t.get("value", "")}` |')
    specimen = spec.get("specimen") or {}
    if specimen.get("token_left"):
        lines.append(f'| 基准排版参数 | `{specimen["token_left"]}` |')

    components = md_ext.get("components") or []
    if components:
        lines += ["", "## 4. Component Blueprint", ""]
        for c in components:
            lines.append(f'- **{c.get("name", "Component")}**：{c.get("spec", "")}')

    lines += [
        "",
        "## 5. Do & Don't Guardrails",
        "",
        f'- **必做（DO）**：{rules.get("do", "")}',
        f'- **避坑（DON\'T）**：{rules.get("dont", "")}',
        "",
        "## 6. AI Coding Prompts",
        "",
        "### 一句话注入版（与长图同步）",
        "",
        "```text",
        str(ai_prompt.get("text", "")),
        "```",
    ]

    sys_prompt = md_ext.get("system_prompt")
    if not sys_prompt:
        sys_prompt = (
            f'You are implementing a {domain} interface inspired by {title}. '
            f'Use {theme["canvas"]} as canvas, {theme["surface"]} for elevated cards, '
            f'{theme["ink"]} for primary text, and strictly limit interactive accents to {theme["accent"]}. '
            f'Typography: {display_font}. '
            f'DO: {rules.get("do", "")} '
            f'DON\'T: {rules.get("dont", "")}'
        )
    lines += [
        "",
        "### System Context 版（直接喂给 Coding Agent）",
        "",
        "```text",
        sys_prompt,
        "```",
        "",
    ]
    return "\n".join(lines)


def emit_style_md(spec: dict[str, Any], theme: dict[str, str]) -> str:
    md_ext = spec.get("markdown") or {}
    title = spec.get("title", "未命名风格")
    eng_title = spec.get("english_title", "")
    slug = spec.get("slug", "untitled")
    domain = spec.get("domain", "anime")
    style_tag = spec.get("style_tag", "")
    palette = spec.get("palette") or []
    anatomy = spec.get("anatomy") or []
    scenes = spec.get("scenes") or []
    ai_prompt = spec.get("ai_prompt") or {}
    hero = spec.get("hero") or {}

    color_list = "\n".join(f'  - "{normalize_hex(p.get("hex", ""))}"' for p in palette)
    scene_list = "\n".join(f'  - "{s}"' for s in scenes)
    rep_works = md_ext.get("representative_works") or []
    rep_yaml = "\n".join(f'  - "{w}"' for w in rep_works) if rep_works else f'  - "{hero.get("caption", title)}"'

    heading = f"{title}（{eng_title}）— STYLE.md" if eng_title else f"{title} — STYLE.md"
    essence = spec.get("subtitle") or ai_prompt.get("text", "")

    lines = [
        "---",
        f'name: "{title}"',
        f'english_title: "{eng_title}"',
        f'slug: "{slug}"',
        f'domain: "{domain}"',
        'template: "visual"',
        f'theme_mode: "{theme["mode"]}"',
        f'style_tag: "{style_tag}"',
        'card_image: "./card.png"',
        "representative_works:",
        rep_yaml,
        "palette:",
        color_list or f'  - "{theme["canvas"]}"',
        "best_fit_scenes:",
        scene_list or '  - "概念视觉"',
        "---",
        "",
        f"# {heading}",
        "",
        f"> **风格内核（Style Essence）**：{essence}",
        "",
        "## 1. Signature Color Script & Lighting",
        "",
        "| HEX | 诗意色名 | 色彩职责 |",
        "| :--- | :--- | :--- |",
    ]
    for p in palette:
        hx = normalize_hex(p.get("hex", "#333333"))
        lines.append(f'| `{hx}` | {p.get("name", "")} | {p.get("role", p.get("name", ""))} |')

    if md_ext.get("medium_dna"):
        lines += ["", f'- **工艺与介质 DNA**：{md_ext["medium_dna"]}']
    if md_ext.get("lighting_rules"):
        lines += [f'- **光影与影调法则**：{md_ext["lighting_rules"]}']

    lines += [
        "",
        "## 2. Visual Anatomy（画面与影像特征拆解）",
        "",
    ]
    for row in anatomy:
        lines.append(f'- **{row.get("label", "")}**：{row.get("desc", "")}')

    if md_ext.get("camera_and_edit"):
        lines += [
            "",
            "### 镜头、运镜与剪辑语法",
            "",
            str(md_ext["camera_and_edit"]),
        ]

    lines += [
        "",
        "## 3. Best Fit Scenes & Anti-Patterns",
        "",
        f'- **最适配题材**：{" / ".join(scenes)}',
    ]
    neg = md_ext.get("negative_constraints") or [
        "避免廉价塑料 3D 渲染与平均无重点的平光打亮",
        "避免破坏代表色系平衡的杂乱彩虹霓虹光",
        "避免多余文字水印与贴纸式拼贴元素",
    ]
    lines.append("- **破坏还原度的负向红线（Avoid）**：")
    for n in neg:
        lines.append(f"  - {n}")

    lines += [
        "",
        "## 4. AI Generation Prompt Recipes",
        "",
        f'### 中文精炼配方（与长图同步 · {ai_prompt.get("badge", "READY")}）',
        "",
        "```text",
        str(ai_prompt.get("text", "")),
        "```",
    ]

    en_img = md_ext.get("english_image_prompt")
    if en_img:
        lines += [
            "",
            "### English Image Prompt Template (Midjourney / Nano Banana / Flux)",
            "",
            "```text",
            str(en_img),
            "```",
        ]

    vid_prompt = md_ext.get("video_motion_prompt")
    if vid_prompt:
        lines += [
            "",
            "### Video Motion Prompt Template (Kling / Veo / Seedance)",
            "",
            "```text",
            str(vid_prompt),
            "```",
        ]

    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Playwright Screenshot & QA
# ---------------------------------------------------------------------------

def launch_browser(p: Any) -> Any:
    try:
        return p.chromium.launch(headless=True)
    except Exception:
        for ch in ("chrome", "msedge"):
            try:
                return p.chromium.launch(headless=True, channel=ch)
            except Exception:
                continue
        raise


def screenshot_html(html_path: Path, png_path: Path, width: int, scale: float) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = launch_browser(p)
        try:
            page = browser.new_page(
                viewport={"width": width, "height": 1200},
                device_scale_factor=scale,
            )
            page.goto(html_path.resolve().as_uri(), wait_until="load")
            page.evaluate("() => document.fonts ? document.fonts.ready : Promise.resolve()")
            page.wait_for_timeout(120)

            qa = page.evaluate(
                """() => {
                    const root = document.getElementById('snow-card-root') || document.body;
                    const rect = root.getBoundingClientRect();
                    const imgs = Array.from(document.querySelectorAll('img'));
                    const broken = imgs.filter(img => !img.complete || img.naturalWidth === 0).length;
                    return {
                        width: Math.round(rect.width),
                        height: Math.round(rect.height),
                        scrollWidth: Math.round(root.scrollWidth),
                        clientWidth: Math.round(root.clientWidth),
                        overflowX: Math.max(0, Math.round(root.scrollWidth - root.clientWidth)),
                        imageCount: imgs.length,
                        brokenImages: broken
                    };
                }"""
            )
            root_el = page.locator("#snow-card-root")
            root_el.screenshot(path=str(png_path), type="png")
            qa["pixelWidth"] = int(round(qa["width"] * scale))
            qa["pixelHeight"] = int(round(qa["height"] * scale))
            return qa
        finally:
            browser.close()


# ---------------------------------------------------------------------------
# Render Single Spec
# ---------------------------------------------------------------------------

def render_one(
    spec_path: Path,
    out_dir: Path,
    width: int = 540,
    scale: float = 2.0,
    emit_md: bool = True,
    html_only: bool = False,
) -> dict[str, Any]:
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    template = str(spec.get("template", "product")).lower()
    if template not in ("product", "visual"):
        raise ValueError(f"Unsupported template: {template!r} (expected 'product' or 'visual')")

    out_dir.mkdir(parents=True, exist_ok=True)
    if template == "product":
        rendered_html, theme, warnings = render_product_html(spec, spec_path.parent, width)
        md_name = "DESIGN.md"
        md_content = emit_design_md(spec, theme)
    else:
        rendered_html, theme, warnings = render_visual_html(spec, spec_path.parent, width)
        md_name = "STYLE.md"
        md_content = emit_style_md(spec, theme)

    html_path = out_dir / "card.html"
    html_path.write_text(rendered_html, encoding="utf-8")

    md_path = None
    if emit_md:
        md_path = out_dir / md_name
        md_path.write_text(md_content, encoding="utf-8")

    ink_cr = round(contrast_ratio(theme["ink"], theme["canvas"]), 2)
    accent_cr = round(contrast_ratio(theme["accent"], theme["surface"]), 2)
    if ink_cr < 4.5:
        warnings.append(f"Low text contrast between ink {theme['ink']} and canvas {theme['canvas']}: {ink_cr}:1")

    qa: dict[str, Any] = {}
    png_path = None
    if not html_only:
        png_path = out_dir / "card.png"
        qa = screenshot_html(html_path, png_path, width=width, scale=scale)
        if qa.get("overflowX", 0) > 0:
            warnings.append(f"Horizontal overflow detected: {qa['overflowX']}px")
        if qa.get("brokenImages", 0) > 0:
            warnings.append(f"Broken images detected: {qa['brokenImages']}")

    return {
        "spec": str(spec_path),
        "template": template,
        "html": str(html_path),
        "png": str(png_path) if png_path else None,
        "markdown": str(md_path) if md_path else None,
        "contrast": {"ink_vs_canvas": ink_cr, "accent_vs_surface": accent_cr},
        "qa": qa,
        "warnings": warnings,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Render snow-card long PNG + AI-readable Markdown.")
    parser.add_argument("input", help="Path to spec.json, or a directory when --batch is set.")
    parser.add_argument("--out-dir", help="Output directory (defaults to input spec's parent directory).")
    parser.add_argument("--width", type=int, default=540, help="Logical card width in CSS px (default: 540).")
    parser.add_argument("--scale", type=float, default=2.0, help="Device scale factor (default: 2.0 -> 1080px PNG).")
    parser.add_argument("--emit-md", dest="emit_md", action="store_true", default=True, help="Generate DESIGN.md / STYLE.md (default: on).")
    parser.add_argument("--no-md", dest="emit_md", action="store_false", help="Skip generating Markdown.")
    parser.add_argument("--html-only", action="store_true", help="Only write card.html (skip Playwright PNG capture).")
    parser.add_argument("--batch", action="store_true", help="Render all *.json specs in the input directory.")
    args = parser.parse_args()

    inp = Path(args.input)
    results = []

    if args.batch:
        if not inp.is_dir():
            print(f"Error: --batch requires a directory, got {inp}", file=sys.stderr)
            return 1
        out_root = Path(args.out_dir) if args.out_dir else inp / "_rendered"
        for sp in sorted(inp.glob("*.json")):
            data = json.loads(sp.read_text(encoding="utf-8"))
            slug = str(data.get("slug") or sp.stem)
            results.append(
                render_one(sp, out_root / slug, width=args.width, scale=args.scale, emit_md=args.emit_md, html_only=args.html_only)
            )
    else:
        if not inp.is_file():
            print(f"Error: spec file not found: {inp}", file=sys.stderr)
            return 1
        out_dir = Path(args.out_dir) if args.out_dir else inp.parent
        results.append(
            render_one(inp, out_dir, width=args.width, scale=args.scale, emit_md=args.emit_md, html_only=args.html_only)
        )

    print(json.dumps(results if len(results) > 1 else results[0], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

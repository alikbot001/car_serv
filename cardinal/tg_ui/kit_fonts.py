"""Шрифты, палитра, санитизация текста, векторные иконки и геометрия Split Blade для UI Kit."""
from __future__ import annotations

import hashlib
import io
import logging
import math
import os
import re
import struct
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Sequence

from cardinal.core.paths import ASSETS_DIR as _ASSETS_DIR

log = logging.getLogger("starvell.ui_kit")

# Палитра OLED Dark Mode
_BG_MATTE = "#111922"
_CARD_BG = "#18222D"
_ROW_ALT_BG = "#1E2B38"
_DIVIDER = "#2A3B4C"
_TEXT_PRIMARY = "#FFFFFF"
_TEXT_MUTED = "#8FA6BC"
_TEXT_BODY = "#D8E4F0"
_COLOR_AMBER = "#F59E0B"
_COLOR_GREEN = "#22C55E"
_COLOR_RED = "#EF4444"
_COLOR_BLUE = "#38BDF8"

_CARD_WIDTH = 1280
_OUTER_PAD = 18
_CARD_RADIUS = 20
_INNER_PAD_X = 28
_INNER_PAD_Y = 24

_EMOJI_MAP: dict[str, str] = {
    "⭐": "★",
    "🌟": "★",
    "✨": "✦",
    "⚠️": "⚠",
    "⚠": "⚠",
    "✅": "✓",
    "❌": "✗",
    "🟢": "",
    "🔴": "",
    "🟡": "",
    "🟠": "",
    "🔵": "",
    "🟣": "",
    "⚪": "",
    "⚫": "",
    "🎁": "",
    "🚀": "",
    "💎": "",
    "🔥": "",
    "⚡": "",
    "📦": "",
    "🛒": "",
    "💸": "",
    "📊": "",
    "📈": "",
    "📉": "",
    "🤖": "",
    "👤": "",
    "👑": "",
    "🛡️": "",
    "🛡": "",
    "🔑": "",
    "🔒": "",
    "🔓": "",
    "⚙️": "",
    "⚙": "",
    "💬": "",
    "📩": "",
    "🔔": "",
    "🔕": "",
    "⏱️": "",
    "⏱": "",
    "🕒": "",
    "📅": "",
    "📌": "",
    "🔗": "",
    "🗑️": "",
    "🗑": "",
    "✏️": "",
    "✏": "",
    "🔄": "",
    "➕": "+",
    "➖": "-",
}

_GLYPH_FALLBACKS: dict[str, str] = {
    "⭐": "зв.",
    "★": "зв.",
    "☆": "зв.",
    "✦": "*",
    "✧": "*",
    "₽": "RUB",
    "⚠": "!",
    "✓": "+",
    "✗": "x",
    "—": "-",
    "–": "-",
    "…": "...",
    "·": "|",
    "•": "-",
    "«": '"',
    "»": '"',
}

_WIN_FONTS_DIR = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"

_FONT_BOLD_CANDIDATES = (
    str(_ASSETS_DIR / "fonts" / "Montserrat-Bold.ttf"),
    str(_WIN_FONTS_DIR / "segoeuib.ttf"),
    str(_WIN_FONTS_DIR / "arialbd.ttf"),
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
)
_FONT_REG_CANDIDATES = (
    str(_ASSETS_DIR / "fonts" / "Montserrat-Regular.ttf"),
    str(_WIN_FONTS_DIR / "segoeui.ttf"),
    str(_WIN_FONTS_DIR / "arial.ttf"),
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
)

_CACHE_LOCK = threading.RLock()
_FONT_PATH_CACHE: dict[bool, str | None] = {}
_FONT_OBJ_CACHE: dict[tuple[int, bool], Any] = {}
_FONT_CMAP_CACHE: dict[str, frozenset[int] | None] = {}
_ACTIVE_FONT_CP_CACHE: dict[bool | None, frozenset[int] | None] = {}
_BTN_SUBCLASS_CACHE: dict[type, type] = {}

_MULTI_SPACE_RE = re.compile(r"  +")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_TG_CAPTION_LIMIT = 1024
_THEME_SAFE_RE = re.compile(r"[^a-zA-Z0-9_-]")
_BG_IMAGE_CACHE_MAX = 12
_BG_IMAGE_CACHE: OrderedDict[tuple[str, int, int, int], Any] = OrderedDict()
_BLADE_MASK_CACHE_MAX = 8
_BLADE_MASK_CACHE: OrderedDict[tuple[int, int, int, int], tuple[Any, Any, Any]] = OrderedDict()
_BLADE_BASE_CACHE_MAX = 12
_BLADE_BASE_CACHE: OrderedDict[tuple[str, int, int, int, int, int], Any] = OrderedDict()
_SECTION_BANNER_CACHE_MAX = 64
_SECTION_BANNER_CACHE: OrderedDict[tuple[Any, ...], bytes] = OrderedDict()
_PROFILE_BANNER_CACHE_MAX = 16
_PROFILE_BANNER_CACHE: OrderedDict[tuple[Any, ...], bytes] = OrderedDict()
_BANNER_WIDTH = _CARD_WIDTH
_BANNER_HEIGHT = 720  # Native 1:1 Retina 1280x720 matching emerald-silk 3D assets
_BLADE_ZONE_X1 = 1236

_THEME_META: dict[str, dict[str, Any]] = {
    "cardinal": {
        "accent": "#E2C275",
        "accent2": "#34D399",
        "subtitle": "STARVELL AUTOMATION SUITE",
        "blade_top_x": 568,
        "blade_bot_x": 512,
    },
    "autogifts": {
        "accent": "#E2C275",
        "accent2": "#4ADE80",
        "subtitle": "TELEGRAM GIFTS & STARS",
        "blade_top_x": 676,
        "blade_bot_x": 620,
    },
    "reseller": {
        "accent": "#E2C275",
        "accent2": "#34D399",
        "subtitle": "MULTI-SUPPLIER RESELLER HUB",
        "blade_top_x": 660,
        "blade_bot_x": 604,
    },
    "chats": {
        "accent": "#E2C275",
        "accent2": "#34D399",
        "subtitle": "DIRECT MESSAGING HUB",
        "blade_top_x": 644,
        "blade_bot_x": 588,
    },
    "settings": {
        "accent": "#E2C275",
        "accent2": "#34D399",
        "subtitle": "SYSTEM CONFIGURATION",
        "blade_top_x": 568,
        "blade_bot_x": 512,
    },
    "orders": {
        "accent": "#E2C275",
        "accent2": "#4ADE80",
        "subtitle": "ORDER MANAGEMENT",
        "blade_top_x": 568,
        "blade_bot_x": 512,
    },
    "plugins": {
        "accent": "#E2C275",
        "accent2": "#34D399",
        "subtitle": "PLUGIN ECOSYSTEM",
        "blade_top_x": 648,
        "blade_bot_x": 592,
    },
    "accounts": {
        "accent": "#E2C275",
        "accent2": "#4ADE80",
        "subtitle": "VIP ACCOUNTS & SESSIONS",
        "blade_top_x": 614,
        "blade_bot_x": 558,
    },
    "stats": {
        "accent": "#E2C275",
        "accent2": "#34D399",
        "subtitle": "REVENUE & ANALYTICS",
        "blade_top_x": 568,
        "blade_bot_x": 512,
    },
}


# ============================================================================
# Шрифты, санитизация текста и векторные иконки Pillow
# ============================================================================

def _is_legacy_bitmap_font(font: Any) -> bool:
    """Возвращает True для встроенного legacy bitmap ImageFont (latin-1 only, без TrueType)."""
    if font is None:
        return True
    return type(font).__name__ == "ImageFont" or not hasattr(font, "getlength")


def _find_font_path(bold: bool) -> str | None:
    with _CACHE_LOCK:
        if bold in _FONT_PATH_CACHE:
            return _FONT_PATH_CACHE[bold]
    candidates = _FONT_BOLD_CANDIDATES if bold else _FONT_REG_CANDIDATES
    found: str | None = None
    for path in candidates:
        if os.path.isfile(path):
            found = path
            break
    with _CACHE_LOCK:
        _FONT_PATH_CACHE[bold] = found
    return found


def _get_font(size: int, bold: bool = False) -> Any:
    key = (int(size), bool(bold))
    with _CACHE_LOCK:
        cached = _FONT_OBJ_CACHE.get(key)
        if cached is not None:
            return cached
    from PIL import ImageFont

    path = _find_font_path(bold)
    font: Any = None
    if path is not None:
        try:
            font = ImageFont.truetype(path, size=int(size))
        except Exception:
            font = None
    if font is None:
        try:
            font = ImageFont.load_default(size=int(size))
        except TypeError:
            font = ImageFont.load_default()
    with _CACHE_LOCK:
        _FONT_OBJ_CACHE[key] = font
    return font


def _read_ttf_cmap(font_path: str) -> frozenset[int] | None:
    """Читает таблицу cmap из TTF/OTF/TTC через stdlib struct для проверки наличия глифов."""
    with _CACHE_LOCK:
        if font_path in _FONT_CMAP_CACHE:
            return _FONT_CMAP_CACHE[font_path]
    try:
        with open(font_path, "rb") as fh:
            data = fh.read()
        if len(data) < 12:
            with _CACHE_LOCK:
                _FONT_CMAP_CACHE[font_path] = None
            return None
        sfnt_offset = 0
        magic = data[:4]
        if magic == b"ttcf":
            if len(data) < 16:
                with _CACHE_LOCK:
                    _FONT_CMAP_CACHE[font_path] = None
                return None
            sfnt_offset = struct.unpack_from(">I", data, 12)[0]
        elif magic not in (b"\x00\x01\x00\x00", b"OTTO", b"true"):
            with _CACHE_LOCK:
                _FONT_CMAP_CACHE[font_path] = None
            return None

        num_tables = struct.unpack_from(">H", data, sfnt_offset + 4)[0]
        cmap_offset: int | None = None
        for i in range(num_tables):
            off = sfnt_offset + 12 + i * 16
            if off + 16 > len(data):
                break
            if data[off : off + 4] == b"cmap":
                cmap_offset = struct.unpack_from(">I", data, off + 8)[0]
                break
        if cmap_offset is None or cmap_offset + 4 > len(data):
            with _CACHE_LOCK:
                _FONT_CMAP_CACHE[font_path] = None
            return None

        num_subtables = struct.unpack_from(">H", data, cmap_offset + 2)[0]
        codepoints: set[int] = set()
        for i in range(num_subtables):
            sub_off = cmap_offset + 4 + i * 8
            if sub_off + 8 > len(data):
                break
            _, _, rel_off = struct.unpack_from(">HHI", data, sub_off)
            st = cmap_offset + rel_off
            if st + 2 > len(data):
                continue
            fmt = struct.unpack_from(">H", data, st)[0]
            if fmt == 4 and st + 14 <= len(data):
                seg_count_x2 = struct.unpack_from(">H", data, st + 6)[0]
                seg_count = seg_count_x2 // 2
                end_codes_off = st + 14
                start_codes_off = end_codes_off + seg_count_x2 + 2
                id_delta_off = start_codes_off + seg_count_x2
                id_range_off = id_delta_off + seg_count_x2
                if id_range_off + seg_count_x2 > len(data):
                    continue
                for s_idx in range(seg_count):
                    end_c = struct.unpack_from(">H", data, end_codes_off + s_idx * 2)[0]
                    start_c = struct.unpack_from(">H", data, start_codes_off + s_idx * 2)[0]
                    if start_c == 0xFFFF and end_c == 0xFFFF:
                        continue
                    delta = struct.unpack_from(">h", data, id_delta_off + s_idx * 2)[0]
                    ro = struct.unpack_from(">H", data, id_range_off + s_idx * 2)[0]
                    if ro == 0:
                        for cp in range(start_c, end_c + 1):
                            if (cp + delta) & 0xFFFF != 0:
                                codepoints.add(cp)
                    else:
                        ro_pos = id_range_off + s_idx * 2
                        for cp in range(start_c, end_c + 1):
                            g_off = ro_pos + ro + (cp - start_c) * 2
                            if g_off + 2 <= len(data):
                                gid = struct.unpack_from(">H", data, g_off)[0]
                                if gid != 0 and ((gid + delta) & 0xFFFF) != 0:
                                    codepoints.add(cp)
            elif fmt == 12 and st + 16 <= len(data):
                num_groups = struct.unpack_from(">I", data, st + 12)[0]
                for g_idx in range(num_groups):
                    g_off = st + 16 + g_idx * 12
                    if g_off + 12 > len(data):
                        break
                    start_c, end_c, start_gid = struct.unpack_from(">III", data, g_off)
                    for cp in range(start_c, min(end_c + 1, 0x110000)):
                        if start_gid + (cp - start_c) != 0:
                            codepoints.add(cp)
        result = frozenset(codepoints) if codepoints else None
        with _CACHE_LOCK:
            _FONT_CMAP_CACHE[font_path] = result
        return result
    except Exception:
        with _CACHE_LOCK:
            _FONT_CMAP_CACHE[font_path] = None
        return None


def _get_active_font_codepoints(bold: bool | None = None) -> frozenset[int] | None:
    """Возвращает множество codepoints, гарантированно поддерживаемых активным шрифтом Pillow."""
    key: bool | None = None if bold is None else bool(bold)
    with _CACHE_LOCK:
        if key in _ACTIVE_FONT_CP_CACHE:
            return _ACTIVE_FONT_CP_CACHE[key]
    paths: list[str] = []
    if key is None:
        for b in (True, False):
            p = _find_font_path(b)
            if p and p not in paths:
                paths.append(p)
    else:
        p = _find_font_path(key)
        if p:
            paths.append(p)
    result: frozenset[int] | None = None
    if paths:
        sets: list[frozenset[int]] = []
        for p in paths:
            cps = _read_ttf_cmap(p)
            if cps:
                sets.append(cps)
        if sets:
            common = sets[0]
            for s in sets[1:]:
                common = common & s
            result = common
    with _CACHE_LOCK:
        _ACTIVE_FONT_CP_CACHE[key] = result
    return result


def _sanitize_for_font(text: str, *, bold: bool | None = None) -> str:
    """Удаляет/подменяет символы без глифа в активном шрифте, исключая tofu-прямоугольники ▯."""
    if not text:
        return ""
    supported = _get_active_font_codepoints(bold)
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if ch in ("\uFE0F", "\uFE0E", "\u200D", "\u20E3"):
            continue
        if ch.isspace():
            out.append(" ")
            continue
        if code > 0xFFFF:
            continue
        if supported is not None:
            if code in supported:
                out.append(ch)
            else:
                fb = _GLYPH_FALLBACKS.get(ch, "")
                if fb:
                    for fch in fb:
                        if fch.isspace() or ord(fch) in supported:
                            out.append(fch)
        else:
            # Нет системного TTF (используется встроенный bitmap-шрифт): оставляем безопасный набор
            if ch in _GLYPH_FALLBACKS:
                out.append(_GLYPH_FALLBACKS[ch])
            elif 32 <= code <= 126 or 0x0400 <= code <= 0x04FF:
                out.append(ch)
    return _MULTI_SPACE_RE.sub(" ", "".join(out)).strip()


def _sanitize_card_text(text: Any) -> str:
    """Заменяет частые emoji/символы на поддерживаемые активным шрифтом и исключает tofu ▯."""
    if text is None:
        return ""
    s = str(text)
    for src_ch, dst_ch in _EMOJI_MAP.items():
        if src_ch in s:
            s = s.replace(src_ch, dst_ch)
    return _sanitize_for_font(s, bold=None)


def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    c = (color or "#FFFFFF").strip().lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    try:
        return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))
    except Exception:
        return (255, 255, 255)


def _blend_hex(fg_hex: str, bg_hex: str, alpha: float) -> str:
    fr, fg, fb = _hex_to_rgb(fg_hex)
    br, bg, bb = _hex_to_rgb(bg_hex)
    r = int(round(fr * alpha + br * (1.0 - alpha)))
    g = int(round(fg * alpha + bg * (1.0 - alpha)))
    b = int(round(fb * alpha + bb * (1.0 - alpha)))
    return f"#{r:02X}{g:02X}{b:02X}"


def draw_star_icon(draw: Any, cx: float, cy: float, r: float, fill: str = _COLOR_AMBER) -> None:
    """Рисует 5-конечную векторную звезду."""
    pts: list[tuple[float, float]] = []
    inner_r = r * 0.44
    for i in range(10):
        angle = math.radians(-90 + i * 36)
        rad = r if i % 2 == 0 else inner_r
        pts.append((cx + rad * math.cos(angle), cy + rad * math.sin(angle)))
    draw.polygon(pts, fill=fill)


def draw_warning_icon(
    draw: Any,
    cx: float,
    cy: float,
    r: float,
    fill: str = _COLOR_AMBER,
    inner_fill: str = _BG_MATTE,
) -> None:
    """Рисует векторный треугольник предупреждения с восклицательным знаком."""
    top = (cx, cy - r)
    left = (cx - r * 0.96, cy + r * 0.82)
    right = (cx + r * 0.96, cy + r * 0.82)
    draw.polygon([top, left, right], fill=fill)
    bw = max(1.5, r * 0.14)
    draw.rectangle([cx - bw, cy - r * 0.36, cx + bw, cy + r * 0.24], fill=inner_fill)
    dot_r = max(1.5, r * 0.14)
    draw.ellipse([cx - dot_r, cy + r * 0.40, cx + dot_r, cy + r * 0.40 + dot_r * 2], fill=inner_fill)


def draw_chart_icon(draw: Any, cx: float, cy: float, r: float, fill: str = _COLOR_BLUE) -> None:
    """Рисует векторную иконку столбчатого графика (3 столбца)."""
    bar_w = max(2.0, r * 0.42)
    gap = max(1.5, r * 0.24)
    total_w = bar_w * 3 + gap * 2
    x0 = cx - total_w / 2.0
    bottom = cy + r * 0.85
    heights = (r * 0.72, r * 1.18, r * 1.65)
    for idx, h in enumerate(heights):
        bx0 = x0 + idx * (bar_w + gap)
        draw.rounded_rectangle([bx0, bottom - h, bx0 + bar_w, bottom], radius=2, fill=fill)


def draw_status_dot(
    draw: Any,
    cx: float,
    cy: float,
    r: float,
    fill: str = _COLOR_GREEN,
    ring_color: str | None = None,
) -> None:
    """Рисует индикатор статуса (точку с опциональным ореолом)."""
    if ring_color:
        rr = r * 1.55
        draw.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], fill=ring_color)
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=fill)


def _text_width(draw: Any, text: str, font: Any) -> int:
    if not text:
        return 0
    try:
        bbox = draw.textbbox((0, 0), text, font=font)
        return int(bbox[2] - bbox[0])
    except Exception:
        return len(text) * 9


def _truncate_px(draw: Any, text: str, font: Any, max_w: int) -> str:
    if not text or _text_width(draw, text, font) <= max_w:
        return text
    cps = _get_active_font_codepoints(None)
    ell = "…" if (cps is None or ord("…") in cps) else "..."
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _text_width(draw, text[:mid] + ell, font) <= max_w:
            lo = mid
        else:
            hi = mid - 1
    return (text[:lo].rstrip() + ell) if lo > 0 else ell


def _wrap_text_px(draw: Any, text: str, font: Any, max_w: int, max_lines: int = 3) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    cur = words[0]
    for word in words[1:]:
        cand = f"{cur} {word}"
        if _text_width(draw, cand, font) <= max_w:
            cur = cand
        else:
            lines.append(cur)
            cur = word
            if len(lines) >= max_lines - 1:
                break
    remaining_idx = sum(len(ln.split()) for ln in lines)
    tail = " ".join(words[remaining_idx:])
    if tail:
        lines.append(_truncate_px(draw, tail, font, max_w))
    return lines[:max_lines]


# ============================================================================
# Рендер Retina 1280x720 Emerald Silk + Matte-Black/Gold Luxury SaaS Banners
# ============================================================================

_NUM_EXTRACT_RE = re.compile(r"-?\d+(?:[.,]\d+)?")

_BADGE_TONE_COLORS: dict[str, str] = {
    "accent": "#E2C275",
    "gold": "#E2C275",
    "success": "#4ADE80",
    "green": "#4ADE80",
    "warning": "#F3D47A",
    "amber": "#F3D47A",
    "danger": "#F87171",
    "red": "#F87171",
    "info": "#7DD3FC",
    "blue": "#7DD3FC",
    "primary": "#7DD3FC",
    "neutral": "#CBD5E1",
}


def _extract_first_number(text: str) -> float:
    if not text:
        return 0.0
    m = _NUM_EXTRACT_RE.search(text.replace(" ", "").replace("\xa0", ""))
    if not m:
        return 0.0
    try:
        return float(m.group(0).replace(",", "."))
    except Exception:
        return 0.0


def _lift_banner_color(color_hex: str) -> str:
    """Адаптирует семантические цвета под глубокий изумрудно-шёлковый фон для 100% контраста."""
    c = (color_hex or "").strip().upper()
    if c in ("#22C55E", "#10B981"):
        return "#4ADE80"
    if c in ("#F59E0B", "#EAB308"):
        return "#F3D47A"
    if c in ("#EF4444", "#DC2626"):
        return "#F87171"
    if c in ("#38BDF8", "#0EA5E9"):
        return "#7DD3FC"
    return color_hex or "#FFFFFF"


def _is_hex_color(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    s = value.strip()
    if not s.startswith("#") or len(s) not in (4, 7):
        return False
    try:
        int(s[1:], 16)
        return True
    except ValueError:
        return False


def _resolve_badge_tone_color(badge_tone: str, accent_hex: str = "#E2C275") -> str:
    raw = (badge_tone or "accent").strip()
    if _is_hex_color(raw):
        return _lift_banner_color(raw)
    low = raw.lower()
    if low == "accent":
        return accent_hex or "#E2C275"
    return _BADGE_TONE_COLORS.get(low, accent_hex or "#E2C275")


def _text_metrics(draw: Any, text: str, font: Any) -> tuple[int, int, int, int]:
    """Возвращает (left, top, width, height) через textbbox для точного центрирования."""
    if not text:
        return (0, 0, 0, 0)
    try:
        b = draw.textbbox((0, 0), text, font=font)
        return (int(b[0]), int(b[1]), int(b[2] - b[0]), int(b[3] - b[1]))
    except Exception:
        return (0, 0, len(text) * 9, 16)


def _draw_centered_text(
    draw: Any,
    x: float,
    box_y0: float,
    box_y1: float,
    text: str,
    font: Any,
    fill: Any,
) -> None:
    """Рисует текст с точным визуальным вертикальным центрированием внутри [box_y0, box_y1]."""
    _, top, _, h = _text_metrics(draw, text, font)
    y = box_y0 + ((box_y1 - box_y0) - h) / 2.0 - top
    draw.text((x, y), text, font=font, fill=fill)


def _create_fallback_emerald_canvas(width: int = _BANNER_WIDTH, height: int = _BANNER_HEIGHT) -> Any:
    """Создаёт глубокий изумрудный фон, если файл bg_<theme>.jpg отсутствует."""
    from PIL import Image

    strip = Image.new("RGB", (width, 1))
    px = strip.load()
    for x in range(width):
        t = x / float(max(1, width - 1))
        r = int(round(6 + 10 * (1.0 - t)))
        g = int(round(36 + 26 * (1.0 - t)))
        b = int(round(26 + 18 * (1.0 - t)))
        px[x, 0] = (r, g, b)
    resized = strip.resize((width, height), resample=Image.NEAREST)
    strip.close()
    rgba = resized.convert("RGBA")
    resized.close()
    return rgba


def _get_blade_geometry(
    width: int,
    height: int,
    blade_top_x: int,
    blade_bot_x: int,
) -> tuple[Any, Any, Any]:
    """Возвращает 2x supersampled (mask, shadow, edge) для Split Blade с LRU-кэшированием и .close()."""
    key = (int(width), int(height), int(blade_top_x), int(blade_bot_x))
    with _CACHE_LOCK:
        cached = _BLADE_MASK_CACHE.get(key)
        if cached is not None:
            _BLADE_MASK_CACHE.move_to_end(key)
            return cached

    from PIL import Image, ImageDraw, ImageFilter

    ss = 2
    hi_w = width * ss
    hi_h = height * ss
    tx = blade_top_x * ss
    bx = blade_bot_x * ss
    resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)

    # 1. 2x supersampled anti-aliased polygon mask for right-side frosted blade
    hi_mask = Image.new("L", (hi_w, hi_h), 0)
    md = ImageDraw.Draw(hi_mask)
    md.polygon([(tx, 0), (hi_w, 0), (hi_w, hi_h), (bx, hi_h)], fill=255)
    mask = hi_mask.resize((width, height), resample)
    hi_mask.close()

    # 2. Soft left-cast drop shadow along the diagonal cut (GaussianBlur 14)
    shadow_raw = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow_raw)
    sd.polygon(
        [
            (blade_top_x - 8, -24),
            (blade_top_x + 14, -24),
            (blade_bot_x + 14, height + 24),
            (blade_bot_x - 8, height + 24),
        ],
        fill=(0, 8, 6, 130),
    )
    shadow = shadow_raw.filter(ImageFilter.GaussianBlur(radius=14))
    shadow_raw.close()

    # 3. 2x supersampled champagne-gold diagonal edge line (glow + core + bright highlight)
    hi_edge = Image.new("RGBA", (hi_w, hi_h), (0, 0, 0, 0))
    ed = ImageDraw.Draw(hi_edge)
    edge_pts = [(tx, -12), (bx, hi_h + 12)]
    ed.line(edge_pts, fill=(212, 175, 55, 55), width=10)
    ed.line(edge_pts, fill=(226, 194, 117, 235), width=4)
    ed.line(edge_pts, fill=(255, 244, 214, 170), width=2)
    edge = hi_edge.resize((width, height), resample)
    hi_edge.close()

    result = (mask, shadow, edge)
    with _CACHE_LOCK:
        prev = _BLADE_MASK_CACHE.get(key)
        if prev is not None:
            for im in result:
                try:
                    im.close()
                except Exception:
                    pass
            _BLADE_MASK_CACHE.move_to_end(key)
            return prev
        _BLADE_MASK_CACHE[key] = result
        _BLADE_MASK_CACHE.move_to_end(key)
        while len(_BLADE_MASK_CACHE) > _BLADE_MASK_CACHE_MAX:
            _, evicted = _BLADE_MASK_CACHE.popitem(last=False)
            for im in evicted:
                try:
                    im.close()
                except Exception:
                    pass
    return result


def _load_split_blade_base(
    bg_theme: str,
    width: int = _BANNER_WIDTH,
    height: int = _BANNER_HEIGHT,
    *,
    fallback_emerald: bool = False,
) -> tuple[Any | None, dict[str, Any]]:
    """Строит и кэширует базовый 1280x720 RGBA Split Blade слой с нетронутой левой 3D-иконкой."""
    safe_theme = _THEME_SAFE_RE.sub("", str(bg_theme or "").strip().lower())
    meta = _THEME_META.get(safe_theme, _THEME_META["cardinal"])
    blade_top_x = int(meta.get("blade_top_x", 568))
    blade_bot_x = int(meta.get("blade_bot_x", 512))

    bg_path = (_ASSETS_DIR / f"bg_{safe_theme}.jpg") if safe_theme else None
    has_file = bool(bg_path is not None and bg_path.is_file())
    if not has_file and not fallback_emerald:
        return None, meta

    try:
        from PIL import Image, ImageFilter

        if has_file and bg_path is not None:
            path_key = str(bg_path)
            mtime_ns = bg_path.stat().st_mtime_ns
        else:
            path_key = f"__fallback_emerald__:{safe_theme or 'cardinal'}"
            mtime_ns = 0

        cache_key = (path_key, mtime_ns, int(width), int(height), blade_top_x, blade_bot_x)
        with _CACHE_LOCK:
            cached = _BLADE_BASE_CACHE.get(cache_key)
            if cached is not None:
                _BLADE_BASE_CACHE.move_to_end(cache_key)
                return cached.copy(), meta

        if has_file and bg_path is not None:
            with Image.open(bg_path) as raw_img:
                base_rgb = raw_img.convert("RGB")
            sw, sh = base_rgb.size
            if sw <= 0 or sh <= 0:
                base_rgb.close()
                return None, meta
            if sw == width and sh == height:
                left_rgba = base_rgb.convert("RGBA")
                base_rgb.close()
            else:
                scale = max(width / float(sw), height / float(sh))
                new_w = max(width, int(round(sw * scale)))
                new_h = max(height, int(round(sh * scale)))
                resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
                resized = base_rgb.resize((new_w, new_h), resample)
                base_rgb.close()
                left = max(0, (new_w - width) // 2)
                top = max(0, (new_h - height) // 2)
                cropped = resized.crop((left, top, left + width, top + height))
                resized.close()
                left_rgba = cropped.convert("RGBA")
                cropped.close()
        else:
            left_rgba = _create_fallback_emerald_canvas(width, height)

        mask, shadow, edge = _get_blade_geometry(width, height, blade_top_x, blade_bot_x)

        # Frosted emerald glass blade: GaussianBlur(18) + deep obsidian-emerald tint + vertical specular sheen
        blurred = left_rgba.filter(ImageFilter.GaussianBlur(radius=18))
        tint = Image.new("RGBA", (width, height), (6, 20, 16, 178))
        frosted_tinted = Image.alpha_composite(blurred, tint)
        blurred.close()
        tint.close()

        sheen_strip = Image.new("RGBA", (1, height), (0, 0, 0, 0))
        spx = sheen_strip.load()
        for y in range(height):
            t = y / float(max(1, height - 1))
            if t < 0.45:
                a = int(round(18.0 * ((1.0 - t / 0.45) ** 1.6)))
                spx[0, y] = (232, 255, 246, a)
            elif t > 0.80:
                a = int(round(8.0 * ((t - 0.80) / 0.20)))
                spx[0, y] = (212, 175, 55, a)
        sheen = sheen_strip.resize((width, height), resample=Image.NEAREST)
        sheen_strip.close()
        frosted = Image.alpha_composite(frosted_tinted, sheen)
        frosted_tinted.close()
        sheen.close()

        # Composite: untouched left 3D artwork -> soft left-cast drop shadow -> frosted right blade -> gold diagonal edge
        with_shadow = Image.alpha_composite(left_rgba, shadow)
        left_rgba.close()
        with_blade = Image.composite(frosted, with_shadow, mask)
        frosted.close()
        with_shadow.close()
        final_base = Image.alpha_composite(with_blade, edge)
        with_blade.close()

        with _CACHE_LOCK:
            prev = _BLADE_BASE_CACHE.get(cache_key)
            if prev is not None:
                final_base.close()
                _BLADE_BASE_CACHE.move_to_end(cache_key)
                return prev.copy(), meta
            _BLADE_BASE_CACHE[cache_key] = final_base
            _BLADE_BASE_CACHE.move_to_end(cache_key)
            while len(_BLADE_BASE_CACHE) > _BLADE_BASE_CACHE_MAX:
                _, evicted = _BLADE_BASE_CACHE.popitem(last=False)
                try:
                    evicted.close()
                except Exception:
                    pass
            return final_base.copy(), meta
    except Exception as exc:
        log.debug("split blade base load failed (%s): %s", bg_theme, exc)
        return None, meta


def _load_theme_background(
    bg_theme: str,
    width: int = _BANNER_WIDTH,
    height: int = _BANNER_HEIGHT,
    *,
    hero_height: int = 0,
) -> Any | None:
    """Обратная совместимость: возвращает базовый Split Blade холст для bg_<theme>.jpg."""
    del hero_height
    if not bg_theme:
        return None
    canvas, _ = _load_split_blade_base(bg_theme, width, height, fallback_emerald=False)
    return canvas


def _normalize_hud_row(raw_row: tuple[Any, ...]) -> tuple[str, str, str, str] | None:
    """Нормализует 2-, 3- или 4-кортеж строки в (label, primary_val, secondary_val, value_color)."""
    if not isinstance(raw_row, (tuple, list)) or not raw_row:
        return None
    lbl = _sanitize_card_text(raw_row[0]) if len(raw_row) > 0 else ""
    c1 = _sanitize_card_text(raw_row[1]) if len(raw_row) > 1 else ""
    c2 = ""
    col = "#FFFFFF"

    if len(raw_row) >= 4:
        c2 = _sanitize_card_text(raw_row[2])
        if raw_row[3]:
            col = _lift_banner_color(str(raw_row[3]))
    elif len(raw_row) == 3:
        if _is_hex_color(raw_row[2]):
            col = _lift_banner_color(str(raw_row[2]))
        else:
            c2 = _sanitize_card_text(raw_row[2])

    if not lbl and not c1 and not c2:
        return None

    primary = c1 or c2
    secondary = ""
    if c1 and c2 and c2 != c1:
        low_c2 = c2.lower()
        if low_c2.startswith("из "):
            secondary = f" {c2}"
        elif low_c2.endswith("нов.") or low_c2.endswith("акт."):
            secondary = f" ({c2})"
        else:
            secondary = f" / {c2}"

    return (lbl, primary, secondary, col)


def _collect_hud_rows(
    table_rows: Sequence[tuple[Any, ...]],
    kv_rows: Sequence[tuple[Any, ...]],
    *,
    max_rows: int = 4,
) -> list[tuple[str, str, str, str]]:
    """Собирает до max_rows реальных строк из table_rows + kv_rows без фабрикации данных."""
    rows: list[tuple[str, str, str, str]] = []
    for raw in table_rows or ():
        if len(rows) >= max_rows:
            break
        norm = _normalize_hud_row(raw)
        if norm is not None:
            rows.append(norm)
    for raw in kv_rows or ():
        if len(rows) >= max_rows:
            break
        norm = _normalize_hud_row(raw)
        if norm is not None:
            rows.append(norm)
    return rows


def _draw_status_pill_overlay(
    od: Any,
    x0: int,
    y0: int,
    text: str,
    font: Any,
    color_hex: str,
    max_w: int,
    *,
    pill_h: int = 42,
) -> tuple[tuple[int, int, int, int], str, str]:
    """Рисует обсидианово-стеклянную статус-пилюлю на RGBA overlay и возвращает (bbox, fit_text, lifted_color)."""
    lifted = _lift_banner_color(color_hex)
    fit_txt = _truncate_px(od, text, font, max(60, max_w - 58))
    pw = min(max_w, _text_width(od, fit_txt, font) + 54)
    bx0 = x0
    bx1 = bx0 + pw
    by0 = y0
    by1 = y0 + pill_h
    rad = pill_h // 2
    br, bg_c, bb = _hex_to_rgb(lifted)
    od.rounded_rectangle([bx0 - 4, by0 - 4, bx1 + 4, by1 + 4], radius=rad + 4, fill=(br, bg_c, bb, 28))
    od.rounded_rectangle(
        [bx0, by0, bx1, by1],
        radius=rad,
        fill=(8, 22, 17, 215),
        outline=(br, bg_c, bb, 185),
        width=1,
    )
    od.rounded_rectangle([bx0 + 1, by0 + 1, bx1 - 1, by1 - 1], radius=max(1, rad - 1), fill=(br, bg_c, bb, 24))
    od.line([bx0 + rad, by0 + 1, bx1 - rad, by0 + 1], fill=(255, 255, 255, 36), width=1)
    dot_cx = bx0 + 22
    dot_cy = (by0 + by1) / 2.0
    od.ellipse([dot_cx - 9, dot_cy - 9, dot_cx + 9, dot_cy + 9], fill=(br, bg_c, bb, 100))
    return (bx0, by0, bx1, by1), fit_txt, lifted


def _draw_hud_rows_overlay(
    od: Any,
    zone_x0: int,
    zone_x1: int,
    start_y: int,
    row_h: int,
    count: int,
) -> None:
    """Рисует тонкие шампань-золотые разделители между строками HUD."""
    for idx in range(count - 1):
        sep_y = start_y + (idx + 1) * row_h
        od.line([zone_x0, sep_y, zone_x1, sep_y], fill=(218, 190, 134, 55), width=1)


def _draw_hud_rows_text(
    draw: Any,
    zone_x0: int,
    zone_x1: int,
    start_y: int,
    row_h: int,
    rows: Sequence[tuple[str, str, str, str]],
) -> None:
    """Рисует чистые табличные HUD-строки: подпись слева (#B6CCC2), значение справа (жирный белый/акцент)."""
    zone_w = zone_x1 - zone_x0
    f_lbl = _get_font(22, bold=False)
    f_val_lg = _get_font(26, bold=True)
    f_val_md = _get_font(22, bold=True)
    f_val_sm = _get_font(19, bold=True)
    f_sec_lg = _get_font(20, bold=False)
    f_sec_sm = _get_font(17, bold=False)

    for idx, (lbl, primary, secondary, val_col) in enumerate(rows):
        ry0 = start_y + idx * row_h
        ry1 = ry0 + row_h

        # Автоподбор шрифта значения, чтобы правый столбец не конфликтовал с подписью
        max_val_budget = int(zone_w * 0.62)
        f_val = f_val_lg
        f_sec = f_sec_lg
        sec_str = secondary

        prim_w = _text_width(draw, primary, f_val)
        sec_w = _text_width(draw, sec_str, f_sec) if sec_str else 0
        if prim_w + sec_w > max_val_budget:
            f_val = f_val_md
            f_sec = f_sec_sm
            prim_w = _text_width(draw, primary, f_val)
            sec_w = _text_width(draw, sec_str, f_sec) if sec_str else 0
        if prim_w + sec_w > max_val_budget:
            f_val = f_val_sm
            prim_w = _text_width(draw, primary, f_val)
            if prim_w + sec_w > max_val_budget:
                sec_str = ""
                sec_w = 0

        prim_fit = _truncate_px(draw, primary, f_val, max(80, max_val_budget - sec_w))
        prim_w = _text_width(draw, prim_fit, f_val)
        total_val_w = prim_w + sec_w

        lbl_budget = max(100, zone_w - total_val_w - 22)
        lbl_fit = _truncate_px(draw, lbl, f_lbl, lbl_budget)

        # Подпись слева в приглушённом #B6CCC2
        _draw_centered_text(draw, zone_x0, ry0, ry1, lbl_fit, f_lbl, "#B6CCC2")

        # Значение справа (primary + опциональный secondary)
        val_x = zone_x1 - total_val_w
        _draw_centered_text(draw, val_x, ry0, ry1, prim_fit, f_val, val_col)
        if sec_str:
            _draw_centered_text(draw, val_x + prim_w, ry0 + 2, ry1 + 2, sec_str, f_sec, "#8FA99F")



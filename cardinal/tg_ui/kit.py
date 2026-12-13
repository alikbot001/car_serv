"""UI Kit для Starvell Cardinal: OLED-карточки Pillow, кнопки Bot API 9.4+ style, переходы photo↔text."""
from __future__ import annotations

import datetime as _dt
import html as _html
import io
import json
import logging
import math
import os
import re
import struct
import threading
import time
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Sequence

from cardinal.core.env import mask_secret
from cardinal.core.errors import format_user_error
from cardinal.core.paths import APP_VERSION as STARVELL_VERSION, ASSETS_DIR as _ASSETS_DIR

log = logging.getLogger("starvell.ui_kit")

__all__ = [
    "VALID_STYLES",
    "ProgressAnimator",
    "_get_tg_rich_session",
    "draw_chart_icon",
    "draw_star_icon",
    "draw_status_dot",
    "draw_warning_icon",
    "edit_progress_status",
    "edit_rich_card",
    "format_user_error",
    "is_photo_message",
    "make_button",
    "period_cutoffs",
    "render_dashboard_card",
    "render_section_banner",
    "rich_data_table",
    "rich_divider",
    "rich_kv_table",
    "rich_to_plain_html",
    "safe_edit_text",
    "send_or_edit_card",
    "send_rich_card",
    "strip_markup_styles",
    "truncate_tg_html",
]

VALID_STYLES: frozenset[str] = frozenset({"primary", "success", "danger"})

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
_BTN_SUBCLASS_CACHE: dict[type, type] = {}

_MULTI_SPACE_RE = re.compile(r"  +")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_TG_CAPTION_LIMIT = 1024
_THEME_SAFE_RE = re.compile(r"[^a-zA-Z0-9_-]")
_BG_IMAGE_CACHE_MAX = 12
_BG_IMAGE_CACHE: OrderedDict[tuple[str, int, int, int], Any] = OrderedDict()
_SECTION_BANNER_CACHE_MAX = 24
_SECTION_BANNER_CACHE: OrderedDict[tuple[str, str, str, str, str, str, str], bytes] = OrderedDict()
_BANNER_WIDTH = _CARD_WIDTH
_BANNER_HEIGHT = 720  # Native 1:1 Retina 1280x720 matching emerald-silk 3D assets

_THEME_META: dict[str, dict[str, Any]] = {
    "cardinal": {
        "accent": "#E2C275",
        "accent2": "#34D399",
        "subtitle": "STARVELL AUTOMATION SUITE",
        "spark_seed": (0.28, 0.34, 0.31, 0.48, 0.44, 0.62, 0.58, 0.76, 0.88),
    },
    "autogifts": {
        "accent": "#E2C275",
        "accent2": "#4ADE80",
        "subtitle": "TELEGRAM GIFTS & STARS",
        "spark_seed": (0.24, 0.38, 0.33, 0.52, 0.60, 0.54, 0.72, 0.70, 0.86),
    },
    "reseller": {
        "accent": "#E2C275",
        "accent2": "#34D399",
        "subtitle": "MULTI-SUPPLIER RESELLER HUB",
        "spark_seed": (0.22, 0.30, 0.44, 0.40, 0.56, 0.66, 0.61, 0.80, 0.90),
    },
    "chats": {
        "accent": "#E2C275",
        "accent2": "#34D399",
        "subtitle": "DIRECT MESSAGING HUB",
        "spark_seed": (0.30, 0.42, 0.38, 0.56, 0.52, 0.70, 0.66, 0.82, 0.88),
    },
    "settings": {
        "accent": "#E2C275",
        "accent2": "#34D399",
        "subtitle": "SYSTEM CONFIGURATION",
        "spark_seed": (0.26, 0.32, 0.36, 0.46, 0.50, 0.58, 0.64, 0.74, 0.82),
    },
    "orders": {
        "accent": "#E2C275",
        "accent2": "#4ADE80",
        "subtitle": "ORDER MANAGEMENT",
        "spark_seed": (0.25, 0.36, 0.42, 0.48, 0.58, 0.64, 0.72, 0.80, 0.92),
    },
    "plugins": {
        "accent": "#E2C275",
        "accent2": "#34D399",
        "subtitle": "PLUGIN ECOSYSTEM",
        "spark_seed": (0.28, 0.35, 0.40, 0.52, 0.55, 0.66, 0.70, 0.78, 0.86),
    },
    "accounts": {
        "accent": "#E2C275",
        "accent2": "#4ADE80",
        "subtitle": "VIP ACCOUNTS & SESSIONS",
        "spark_seed": (0.30, 0.34, 0.44, 0.46, 0.56, 0.62, 0.68, 0.76, 0.84),
    },
    "stats": {
        "accent": "#E2C275",
        "accent2": "#34D399",
        "subtitle": "REVENUE & ANALYTICS",
        "spark_seed": (0.20, 0.32, 0.38, 0.50, 0.62, 0.68, 0.78, 0.86, 0.94),
    },
}


# ============================================================================
# Bot API 9.4+ InlineKeyboardButton с поддержкой style / icon / copy_text
# ============================================================================

def _get_styled_button_class(base_cls: type) -> type:
    with _CACHE_LOCK:
        cached = _BTN_SUBCLASS_CACHE.get(base_cls)
        if cached is not None:
            return cached

    class _StyledInlineKeyboardButton(base_cls):  # type: ignore[misc,valid-type]
        def __init__(
            self,
            text: str,
            *,
            callback_data: str | None = None,
            url: str | None = None,
            style: str | None = None,
            icon_custom_emoji_id: str | None = None,
            copy_text: str | dict[str, Any] | None = None,
        ) -> None:
            kwargs: dict[str, Any] = {}
            if callback_data is not None:
                kwargs["callback_data"] = callback_data
            if url is not None:
                kwargs["url"] = url
            try:
                super().__init__(text, **kwargs)
            except TypeError:
                # Поддержка строгих тестовых стабов вроде StrictButton(text, callback_data=None)
                if callback_data is not None:
                    super().__init__(text, callback_data=callback_data)
                else:
                    super().__init__(text)
                if url is not None and not hasattr(self, "url"):
                    self.url = url

            self._ui_text: str = str(text)
            self._ui_callback_data: str | None = callback_data
            self._ui_url: str | None = url
            self._ui_style: str | None = style if style in VALID_STYLES else None
            self._ui_icon_custom_emoji_id: str | None = (
                str(icon_custom_emoji_id) if icon_custom_emoji_id else None
            )
            if isinstance(copy_text, str):
                self._ui_copy_text: dict[str, Any] | None = {"text": copy_text}
            elif isinstance(copy_text, dict):
                self._ui_copy_text = dict(copy_text)
            else:
                self._ui_copy_text = None

            if not isinstance(getattr(self, "text", None), str):
                self.text = self._ui_text
            if callback_data is not None and not isinstance(getattr(self, "callback_data", None), str):
                self.callback_data = self._ui_callback_data
            if url is not None and not isinstance(getattr(self, "url", None), str):
                self.url = self._ui_url
            self.style = self._ui_style
            self.icon_custom_emoji_id = self._ui_icon_custom_emoji_id
            self.copy_text = self._ui_copy_text

        def to_dict(self) -> dict[str, Any]:
            data: dict[str, Any] | None = None
            parent_to_dict = getattr(super(), "to_dict", None)
            if callable(parent_to_dict):
                try:
                    res = parent_to_dict()
                    if isinstance(res, dict):
                        data = dict(res)
                except Exception:
                    data = None
            if data is None:
                data = {"text": self._ui_text}
                if self._ui_callback_data is not None:
                    data["callback_data"] = self._ui_callback_data
                if self._ui_url is not None:
                    data["url"] = self._ui_url

            if self._ui_style in VALID_STYLES:
                data["style"] = self._ui_style
            if self._ui_icon_custom_emoji_id:
                data["icon_custom_emoji_id"] = self._ui_icon_custom_emoji_id
            if self._ui_copy_text is not None:
                data["copy_text"] = dict(self._ui_copy_text)
            return data

    _StyledInlineKeyboardButton.__name__ = f"Styled{base_cls.__name__}"
    with _CACHE_LOCK:
        _BTN_SUBCLASS_CACHE[base_cls] = _StyledInlineKeyboardButton
    return _StyledInlineKeyboardButton


def make_button(
    text: str,
    *,
    callback_data: str | None = None,
    url: str | None = None,
    style: str | None = None,
    icon_custom_emoji_id: str | None = None,
    copy_text: str | dict[str, Any] | None = None,
) -> Any:
    """Создаёт InlineKeyboardButton с проверкой 64B callback_data и Bot API 9.4+ полями."""
    if not str(text if text is not None else "").strip():
        raise ValueError("button text cannot be empty")
    if callback_data is not None:
        cb_str = str(callback_data)
        if len(cb_str.encode("utf-8")) > 64:
            raise ValueError(f"callback_data exceeds 64 UTF-8 bytes ({len(cb_str.encode('utf-8'))}B): {cb_str!r}")
        callback_data = cb_str

    if copy_text is not None and (callback_data is not None or url is not None):
        log.warning(
            "make_button: copy_text is mutually exclusive with callback_data/url in Telegram Bot API (text=%r)",
            text,
        )

    import telebot.types as tb_types

    btn_cls = _get_styled_button_class(tb_types.InlineKeyboardButton)
    return btn_cls(
        str(text),
        callback_data=callback_data,
        url=url,
        style=style if style in VALID_STYLES else None,
        icon_custom_emoji_id=icon_custom_emoji_id,
        copy_text=copy_text,
    )


def strip_markup_styles(markup: Any, *, strip_copy_text: bool = False) -> Any:
    """Клонирует InlineKeyboardMarkup без style/icon_custom_emoji_id (и опционально copy_text) для fallback старых API."""
    if markup is None:
        return None
    rows = getattr(markup, "keyboard", None)
    if not isinstance(rows, (list, tuple)) or not rows:
        return markup

    import telebot.types as tb_types

    row_width = getattr(markup, "row_width", 3)
    cloned = tb_types.InlineKeyboardMarkup(row_width=row_width)
    for row in rows:
        new_row = []
        for btn in row:
            raw_text = getattr(btn, "_ui_text", None)
            if not isinstance(raw_text, str):
                raw_text = getattr(btn, "text", "")
            text = raw_text if isinstance(raw_text, str) else ""
            raw_cb = getattr(btn, "_ui_callback_data", None)
            if not isinstance(raw_cb, str):
                raw_cb = getattr(btn, "callback_data", None)
            cb = raw_cb if isinstance(raw_cb, str) else None
            raw_url = getattr(btn, "_ui_url", None)
            if not isinstance(raw_url, str):
                raw_url = getattr(btn, "url", None)
            url = raw_url if isinstance(raw_url, str) else None
            raw_copy = getattr(btn, "_ui_copy_text", None)
            if not isinstance(raw_copy, (str, dict)):
                raw_copy = getattr(btn, "copy_text", None)
            copy_text = None if strip_copy_text else (raw_copy if isinstance(raw_copy, (str, dict)) else None)
            if copy_text is not None:
                new_btn = make_button(text, callback_data=cb, url=url, style=None, copy_text=copy_text)
            else:
                kwargs: dict[str, Any] = {}
                if cb is not None:
                    kwargs["callback_data"] = cb
                if url is not None:
                    kwargs["url"] = url
                try:
                    new_btn = tb_types.InlineKeyboardButton(text, **kwargs)
                except TypeError:
                    new_btn = tb_types.InlineKeyboardButton(text, callback_data=cb)
            new_row.append(new_btn)
        if new_row:
            cloned.row(*new_row)
    return cloned


def period_cutoffs() -> tuple[int, int]:
    """Возвращает (today_ts, week_ts): локальная полночь сегодня и now - 7 дней."""
    now_dt = _dt.datetime.now()
    midnight = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    today_ts = int(midnight.timestamp())
    week_ts = int(time.time()) - 7 * 86400
    return today_ts, week_ts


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
    paths: list[str] = []
    if bold is None:
        for b in (True, False):
            p = _find_font_path(b)
            if p and p not in paths:
                paths.append(p)
    else:
        p = _find_font_path(bold)
        if p:
            paths.append(p)
    if not paths:
        return None
    sets: list[frozenset[int]] = []
    for p in paths:
        cps = _read_ttf_cmap(p)
        if cps:
            sets.append(cps)
    if not sets:
        return None
    common = sets[0]
    for s in sets[1:]:
        common = common & s
    return common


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


def _resolve_badge_tone_color(badge_tone: str, accent_hex: str = "#E2C275") -> str:
    raw = (badge_tone or "accent").strip()
    if raw.startswith("#") and len(raw) in (4, 7):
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
    return strip.resize((width, height), resample=Image.NEAREST).convert("RGBA")


def _load_theme_background(
    bg_theme: str,
    width: int = _BANNER_WIDTH,
    height: int = _BANNER_HEIGHT,
    *,
    hero_height: int = 0,
) -> Any | None:
    """Загружает нативный 1280x720 арт bg_<theme>.jpg и накладывает мягкий градиент с x=460."""
    del hero_height  # Сохранено для обратной совместимости сигнатуры
    if not bg_theme:
        return None
    safe_theme = _THEME_SAFE_RE.sub("", str(bg_theme).strip().lower())
    if not safe_theme:
        return None
    bg_path = _ASSETS_DIR / f"bg_{safe_theme}.jpg"
    if not bg_path.is_file():
        return None
    try:
        from PIL import Image

        mtime = bg_path.stat().st_mtime_ns
        cache_key = (str(bg_path), mtime, int(width), int(height))
        with _CACHE_LOCK:
            cached_canvas = _BG_IMAGE_CACHE.get(cache_key)
            if cached_canvas is not None:
                _BG_IMAGE_CACHE.move_to_end(cache_key)
                return cached_canvas.copy()

        with Image.open(bg_path) as raw_img:
            base_img = raw_img.convert("RGB")

        sw, sh = base_img.size
        if sw <= 0 or sh <= 0:
            return None

        if sw == width and sh == height:
            # Нативный 1:1 Retina холст 1280x720 — ZERO downscale blur!
            cropped = base_img.convert("RGBA")
        else:
            scale = max(width / float(sw), height / float(sh))
            new_w = max(width, int(round(sw * scale)))
            new_h = max(height, int(round(sh * scale)))
            resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
            resized = base_img.resize((new_w, new_h), resample)
            left = max(0, (new_w - width) // 2)
            top = max(0, (new_h - height) // 2)
            cropped = resized.crop((left, top, left + width, top + height)).convert("RGBA")

        # Плавный обсидианово-изумрудный виньеточный градиент читаемости:
        # — x <= 435px: alpha = 0 (левый 3D hero-объект 100% чёткий, яркий и нетронутый);
        # — 435px .. 680px: плавный smoothstep 0 -> 134 (мягкий вход в правую зону с x >= 475);
        # — 680px .. 1280px: бархатный довод 134 -> 162 для максимального контраста текста и стекла.
        grad_w = width
        alpha_strip = Image.new("L", (grad_w, 1), 0)
        apx = alpha_strip.load()
        fade_start = width * (435.0 / 1280.0)
        fade_mid = width * (680.0 / 1280.0)
        fade_span = max(1.0, fade_mid - fade_start)
        tail_span = max(1.0, width - fade_mid)

        for x in range(grad_w):
            if x <= fade_start:
                a = 0
            elif x <= fade_mid:
                t = (x - fade_start) / fade_span
                eased = t * t * (3.0 - 2.0 * t)
                a = int(round(134.0 * eased))
            else:
                t2 = (x - fade_mid) / tail_span
                a = int(round(134.0 + 28.0 * t2))
            apx[x, 0] = a

        alpha_mask = alpha_strip.resize((width, height), resample=Image.NEAREST)
        overlay = Image.new("RGBA", (width, height), (4, 14, 11, 255))
        overlay.putalpha(alpha_mask)
        composited = Image.alpha_composite(cropped, overlay)
        alpha_strip.close()
        alpha_mask.close()
        overlay.close()
        cropped.close()
        base_img.close()

        with _CACHE_LOCK:
            _BG_IMAGE_CACHE[cache_key] = composited
            _BG_IMAGE_CACHE.move_to_end(cache_key)
            while len(_BG_IMAGE_CACHE) > _BG_IMAGE_CACHE_MAX:
                _, evicted = _BG_IMAGE_CACHE.popitem(last=False)
                try:
                    evicted.close()
                except Exception:
                    pass
        return composited.copy()
    except Exception as exc:
        log.debug("theme background load failed (%s): %s", bg_theme, exc)
        return None


def _catmull_rom_points(
    ctrl: Sequence[tuple[float, float]],
    steps_per_seg: int = 12,
) -> list[tuple[float, float]]:
    """Строит гладкую Catmull-Rom кривую через контрольные точки."""
    n = len(ctrl)
    if n < 2:
        return list(ctrl)
    pts: list[tuple[float, float]] = []
    for i in range(n - 1):
        p0 = ctrl[max(0, i - 1)]
        p1 = ctrl[i]
        p2 = ctrl[i + 1]
        p3 = ctrl[min(n - 1, i + 2)]
        for s in range(steps_per_seg):
            t = s / float(steps_per_seg)
            t2 = t * t
            t3 = t2 * t
            x = 0.5 * (
                (2.0 * p1[0])
                + (-p0[0] + p2[0]) * t
                + (2.0 * p0[0] - 5.0 * p1[0] + 4.0 * p2[0] - p3[0]) * t2
                + (-p0[0] + 3.0 * p1[0] - 3.0 * p2[0] + p3[0]) * t3
            )
            y = 0.5 * (
                (2.0 * p1[1])
                + (-p0[1] + p2[1]) * t
                + (2.0 * p0[1] - 5.0 * p1[1] + 4.0 * p2[1] - p3[1]) * t2
                + (-p0[1] + 3.0 * p1[1] - 3.0 * p2[1] + p3[1]) * t3
            )
            pts.append((x, y))
    pts.append(ctrl[-1])
    return pts


def _draw_sparkline(
    overlay_img: Any,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    *,
    seed_vals: Sequence[float],
    activity_boost: float = 0.0,
    accent_rgb: tuple[int, int, int] = (226, 194, 117),
) -> None:
    """Рисует 2x anti-aliased сияющий спарклайн с градиентной заливкой и светящейся точкой."""
    if x1 - x0 < 60 or y1 - y0 < 24:
        return
    from PIL import Image, ImageDraw

    vals = list(seed_vals) if seed_vals else [0.25, 0.35, 0.30, 0.50, 0.48, 0.68, 0.64, 0.80, 0.88]
    if activity_boost > 0.0:
        b = min(0.18, activity_boost)
        vals = [min(0.95, max(0.12, v + b * (idx / float(max(1, len(vals) - 1))))) for idx, v in enumerate(vals)]

    pad = 20
    bw = (x1 - x0) + pad * 2
    bh = (y1 - y0) + pad * 2
    ss = 2
    hi_w = bw * ss
    hi_h = bh * ss
    hi = Image.new("RGBA", (hi_w, hi_h), (0, 0, 0, 0))
    hd = ImageDraw.Draw(hi)

    span_x = float(x1 - x0 - 16) * ss
    span_y = float(y1 - y0 - 16) * ss
    ox = pad * ss
    oy_bot = (pad + (y1 - y0)) * ss
    ctrl: list[tuple[float, float]] = []
    for idx, v in enumerate(vals):
        px = ox + (span_x * idx) / float(max(1, len(vals) - 1))
        py = (oy_bot - 8 * ss) - span_y * max(0.08, min(0.95, v))
        ctrl.append((px, py))

    curve = _catmull_rom_points(ctrl, steps_per_seg=14)
    if len(curve) < 2:
        return

    ar, ag, ab = accent_rgb
    base_y = float(oy_bot)

    # Тонкая базовая направляющая
    hd.line([(ox, base_y), (ox + (x1 - x0) * ss, base_y)], fill=(255, 255, 255, 26), width=2)

    # Мягкий вертикальный градиент под кривой (маска полигона + линейный вертикальный спад)
    poly_mask = Image.new("L", (hi_w, hi_h), 0)
    pm_draw = ImageDraw.Draw(poly_mask)
    poly = list(curve) + [(curve[-1][0], base_y), (curve[0][0], base_y)]
    pm_draw.polygon(poly, fill=255)

    min_cy = int(min(p[1] for p in curve))
    max_cy = int(base_y)
    grad_strip = Image.new("L", (1, hi_h), 0)
    gpx = grad_strip.load()
    span_cy = max(1.0, float(max_cy - min_cy))
    for gy in range(max(0, min_cy), min(hi_h, max_cy + 1)):
        ratio = 1.0 - (gy - min_cy) / span_cy
        gpx[0, gy] = int(round(48.0 * (ratio ** 1.35)))
    grad_mask = grad_strip.resize((hi_w, hi_h), resample=Image.NEAREST)

    from PIL import ImageChops

    fill_alpha = ImageChops.multiply(poly_mask, grad_mask)
    fill_layer = Image.new("RGBA", (hi_w, hi_h), (ar, ag, ab, 255))
    fill_layer.putalpha(fill_alpha)
    hi_prev = hi
    hi = Image.alpha_composite(hi_prev, fill_layer)
    hi_prev.close()
    poly_mask.close()
    grad_strip.close()
    grad_mask.close()
    fill_alpha.close()
    fill_layer.close()
    hd = ImageDraw.Draw(hi)

    # Многослойное свечение кривой: внешний ореол -> шампань-золото -> белое ядро
    hd.line(curve, fill=(ar, ag, ab, 52), width=18, joint="curve")
    hd.line(curve, fill=(min(255, ar + 22), min(255, ag + 24), min(255, ab + 40), 148), width=10, joint="curve")
    hd.line(curve, fill=(255, 252, 242, 248), width=5, joint="curve")

    # Светящаяся финальная точка на правом конце кривой
    ex, ey = curve[-1]
    hd.ellipse([ex - 30, ey - 30, ex + 30, ey + 30], fill=(ar, ag, ab, 54))
    hd.ellipse([ex - 17, ey - 17, ex + 17, ey + 17], fill=(255, 236, 179, 150))
    hd.ellipse([ex - 9.5, ey - 9.5, ex + 9.5, ey + 9.5], fill=(255, 255, 255, 255))

    resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
    smooth = hi.resize((bw, bh), resample)
    hi.close()
    overlay_img.alpha_composite(smooth, dest=(x0 - pad, y0 - pad))
    smooth.close()


def _format_hero_label(raw_label: str, header0: str) -> str:
    """Формирует лаконичный и естественный заголовок главной KPI-метрики."""
    lbl = raw_label.strip()
    h0 = header0.strip()
    low_l = lbl.lower()
    low_h = h0.lower()
    if low_l == "заказы" and low_h == "сегодня":
        return "Заказов сегодня"
    if low_l == "подарки" and low_h == "сегодня":
        return "Подарков сегодня"
    if lbl and h0:
        return f"{lbl} · {h0}"
    return lbl or h0 or "Показатель"


def _select_summary_items(
    table_rows: Sequence[tuple[Any, ...]],
    kv_rows: Sequence[tuple[Any, ...]],
    *,
    max_items: int,
) -> list[tuple[str, str, str]]:
    """Отбирает самые ценные телеметрические метрики для стеклянных карточек баннера."""
    tbl_candidates: list[tuple[int, str, str, str]] = []
    tbl_priority = ("выруч", "чистая прибыл", "прибыл", "активные лот", "лот", "чат", "успеш", "потрач")
    for idx, raw_row in enumerate(table_rows[1:] if len(table_rows) > 1 else ()):
        lbl = _sanitize_card_text(raw_row[0]) if len(raw_row) > 0 else ""
        c1 = _sanitize_card_text(raw_row[1]) if len(raw_row) > 1 else ""
        c2 = _sanitize_card_text(raw_row[2]) if len(raw_row) > 2 else ""
        col = _lift_banner_color(str(raw_row[3])) if len(raw_row) > 3 and raw_row[3] else "#FFFFFF"
        if not lbl and not c1 and not c2:
            continue
        if c1 and c2:
            low_c2 = c2.lower()
            if low_c2.startswith("из ") or low_c2.endswith("нов.") or low_c2.endswith("акт."):
                val = f"{c1} ({c2})"
            else:
                val = f"{c1} / {c2}"
        else:
            val = c1 or c2
        prio = len(tbl_priority) + idx
        low_lbl = lbl.lower()
        for p_idx, kw in enumerate(tbl_priority):
            if kw in low_lbl:
                prio = p_idx
                break
        tbl_candidates.append((prio, lbl, val, col))

    kv_candidates: list[tuple[int, str, str, str]] = []
    kv_priority = ("баланс", "лот", "tg-", "поставщ", "профил", "курс", "модул")
    for idx, raw_kv in enumerate(kv_rows):
        lbl = _sanitize_card_text(raw_kv[0]) if len(raw_kv) > 0 else ""
        val = _sanitize_card_text(raw_kv[1]) if len(raw_kv) > 1 else ""
        col = _lift_banner_color(str(raw_kv[2])) if len(raw_kv) > 2 and raw_kv[2] else "#FFFFFF"
        if not lbl and not val:
            continue
        prio = len(kv_priority) + idx
        low_lbl = lbl.lower()
        for p_idx, kw in enumerate(kv_priority):
            if kw in low_lbl:
                prio = p_idx
                break
        kv_candidates.append((prio, lbl, val, col))

    tbl_candidates.sort(key=lambda item: item[0])
    kv_candidates.sort(key=lambda item: item[0])

    selected: list[tuple[str, str, str]] = []
    if max_items == 2 and tbl_candidates and kv_candidates:
        # Для 2 luxury-карточек берём 1 ключевую из таблицы (Выручка / Лоты) + 1 ключевую из KV (Баланс / Лоты LIVE)
        _, lbl1, val1, col1 = tbl_candidates[0]
        _, lbl2, val2, col2 = kv_candidates[0]
        selected.append((lbl1, val1, col1))
        selected.append((lbl2, val2, col2))
        return selected

    tbl_quota = min(2 if kv_candidates else max_items, len(tbl_candidates), max_items)
    for _, lbl, val, col in tbl_candidates[:tbl_quota]:
        selected.append((lbl, val, col))

    rem = max_items - len(selected)
    if rem > 0:
        for _, lbl, val, col in kv_candidates[:rem]:
            selected.append((lbl, val, col))

    rem = max_items - len(selected)
    if rem > 0 and len(tbl_candidates) > tbl_quota:
        for _, lbl, val, col in tbl_candidates[tbl_quota : tbl_quota + rem]:
            selected.append((lbl, val, col))

    return selected[:max_items]


def _render_frosted_dashboard_card(
    *,
    bg_theme: str,
    clean_title: str,
    clean_subtitle: str,
    clean_badge: str,
    badge_color: str,
    clean_alert_title: str,
    alert_lines: list[str],
    alert_color: str,
    clean_table_title: str,
    clean_table_headers: list[str],
    table_rows: Sequence[tuple[Any, ...]],
    clean_kv_title: str,
    kv_rows: Sequence[tuple[Any, ...]],
    clean_footer: str,
) -> bytes | None:
    """Рендерит нативный Retina 1280x720 Emerald Silk + Gold Luxury SaaS-баннер."""
    from PIL import Image, ImageDraw

    width = _BANNER_WIDTH
    height = _BANNER_HEIGHT

    canvas = _load_theme_background(bg_theme, width, height)
    if canvas is None:
        return None

    safe_theme = _THEME_SAFE_RE.sub("", str(bg_theme).strip().lower())
    meta = _THEME_META.get(
        safe_theme,
        {
            "accent": "#E2C275",
            "accent2": "#34D399",
            "subtitle": "",
            "spark_seed": (0.26, 0.34, 0.32, 0.48, 0.52, 0.64, 0.60, 0.78, 0.88),
        },
    )
    accent_hex = str(meta.get("accent", "#E2C275"))
    accent_rgb = _hex_to_rgb(accent_hex)
    gold_rgb = (212, 175, 55)  # Champagne-gold hairline #D4AF37
    resolved_sub = clean_subtitle or _sanitize_card_text(meta.get("subtitle", ""))

    # Правая телеметрическая зона (515..1228px) — левый 3D-объект (0..~435px) полностью свободен!
    zone_x0 = 515
    zone_x1 = 1228
    zone_w = zone_x1 - zone_x0  # 713px

    f_title_lg = _get_font(40, bold=True)
    if _is_legacy_bitmap_font(f_title_lg):
        canvas.close()
        return None
    f_title_sm = _get_font(34, bold=True)
    f_sub = _get_font(18, bold=True)
    f_badge = _get_font(20, bold=True)
    f_hero_lg = _get_font(108, bold=True)
    f_hero_md = _get_font(86, bold=True)
    f_hero_sm = _get_font(66, bold=True)
    f_hero_lbl = _get_font(32, bold=True)
    f_hero_sub = _get_font(24, bold=False)
    f_hero_sub_val = _get_font(24, bold=True)
    f_alert_t = _get_font(22, bold=True)
    f_alert_t_compact = _get_font(20, bold=True)
    f_alert_b = _get_font(16, bold=False)
    f_card_lbl = _get_font(18, bold=False)
    f_card_val_lg = _get_font(28, bold=True)
    f_card_val_md = _get_font(24, bold=True)
    f_card_val_sm = _get_font(20, bold=True)
    f_footer = _get_font(16, bold=False)

    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)

    # ------------------------------------------------------------------
    # 1. Верхняя строка: Заголовок + шампань-подзаголовок + сияющая статус-пилюля
    # ------------------------------------------------------------------
    badge_coords: tuple[int, int, int, int] | None = None
    badge_w = 0
    if clean_badge:
        badge_w = _text_width(od, clean_badge, f_badge) + 52
        bx1 = zone_x1
        bx0 = bx1 - badge_w
        by0 = 44
        by1 = 88
        badge_coords = (bx0, by0, bx1, by1)
        br, bg_c, bb = _hex_to_rgb(_lift_banner_color(badge_color))
        # Обсидианово-стеклянная статус-пилюля с деликатным ореолом и 1px контуром
        od.rounded_rectangle([bx0 - 4, by0 - 4, bx1 + 4, by1 + 4], radius=25, fill=(br, bg_c, bb, 30))
        od.rounded_rectangle(
            [bx0, by0, bx1, by1],
            radius=22,
            fill=(10, 22, 18, 210),
            outline=(br, bg_c, bb, 190),
            width=1,
        )
        od.rounded_rectangle([bx0 + 1, by0 + 1, bx1 - 1, by1 - 1], radius=21, fill=(br, bg_c, bb, 24))
        od.line([bx0 + 20, by0 + 1, bx1 - 20, by0 + 1], fill=(255, 255, 255, 38), width=1)
        dot_cx = bx0 + 22
        dot_cy = (by0 + by1) / 2.0
        od.ellipse([dot_cx - 9, dot_cy - 9, dot_cx + 9, dot_cy + 9], fill=(br, bg_c, bb, 105))

    max_title_w = zone_w - (badge_w + 22 if badge_w else 0)
    f_title = f_title_lg if _text_width(od, clean_title, f_title_lg) <= max_title_w else f_title_sm

    # Тонкий шампань-золотой разделитель (#D4AF37) под шапкой
    header_sep_y = 132
    od.line(
        [zone_x0, header_sep_y, zone_x1, header_sep_y],
        fill=(gold_rgb[0], gold_rgb[1], gold_rgb[2], 70),
        width=1,
    )
    od.line(
        [zone_x0, header_sep_y, zone_x0 + 96, header_sep_y],
        fill=(gold_rgb[0], gold_rgb[1], gold_rgb[2], 215),
        width=2,
    )

    # ------------------------------------------------------------------
    # 2. Извлечение главной KPI-метрики и 2 ключевых карточек
    # ------------------------------------------------------------------
    hero_num = ""
    hero_label = ""
    hero_sub_lbl = ""
    hero_sub_val = ""
    hero_color = "#FFFFFF"
    activity_boost = 0.0

    if table_rows:
        row0 = table_rows[0]
        r0_lbl = _sanitize_card_text(row0[0]) if len(row0) > 0 else ""
        r0_c1 = _sanitize_card_text(row0[1]) if len(row0) > 1 else ""
        r0_c2 = _sanitize_card_text(row0[2]) if len(row0) > 2 else ""
        if len(row0) > 3 and row0[3]:
            hero_color = _lift_banner_color(str(row0[3]))
        hero_num = r0_c1 or r0_c2 or "0"
        h0 = clean_table_headers[0] if len(clean_table_headers) >= 1 else ""
        h1 = clean_table_headers[1] if len(clean_table_headers) >= 2 else ""
        hero_label = _format_hero_label(r0_lbl, h0)
        if r0_c1 and r0_c2:
            hero_sub_lbl = f"{h1}:" if h1 else "7 дней:"
            hero_sub_val = r0_c2
        n_today = _extract_first_number(r0_c1)
        n_week = _extract_first_number(r0_c2)
        if n_today > 0 or n_week > 0:
            activity_boost = min(0.16, 0.05 + 0.03 * math.log1p(n_today + n_week * 0.25))
    elif kv_rows:
        kv0 = kv_rows[0]
        hero_label = _sanitize_card_text(kv0[0]) if len(kv0) > 0 else (clean_kv_title or "Статус")
        hero_num = _sanitize_card_text(kv0[1]) if len(kv0) > 1 else "—"
        if len(kv0) > 2 and kv0[2]:
            hero_color = _lift_banner_color(str(kv0[2]))
    else:
        hero_num = clean_badge or "OK"
        hero_label = clean_table_title or clean_kv_title or "Система активна"

    # ------------------------------------------------------------------
    # 3. Опциональная компактная плашка предупреждения (56px, zero clipping)
    # ------------------------------------------------------------------
    alert_text_single = " ".join(ln.strip() for ln in alert_lines if ln.strip())
    has_alert = bool(clean_alert_title or alert_text_single)
    alert_box: list[int] | None = None
    if has_alert:
        alert_y0 = 286
        alert_h = 56
        alert_box = [zone_x0, alert_y0, zone_x1, alert_y0 + alert_h]
        ar, ag, ab = _hex_to_rgb(_lift_banner_color(alert_color))
        od.rounded_rectangle(
            alert_box,
            radius=14,
            fill=(10, 20, 16, 200),
            outline=(ar, ag, ab, 175),
            width=1,
        )
        od.rounded_rectangle(
            [alert_box[0] + 1, alert_box[1] + 1, alert_box[2] - 1, alert_box[3] - 1],
            radius=13,
            fill=(ar, ag, ab, 40),
        )
        od.rounded_rectangle(
            [alert_box[0] + 6, alert_box[1] + 10, alert_box[0] + 11, alert_box[3] - 10],
            radius=3,
            fill=(ar, ag, ab, 245),
        )

    # ------------------------------------------------------------------
    # 4. 2 стеклянные luxury-карточки метрик рядом (side-by-side)
    # ------------------------------------------------------------------
    summary_items = _select_summary_items(table_rows, kv_rows, max_items=2)
    cards_y0 = (alert_box[3] + 22) if alert_box is not None else 306
    cards_h = 122 if has_alert else 138
    card_boxes: list[tuple[int, int, int, int, str, str, str]] = []
    if summary_items:
        n_cards = len(summary_items)
        gap = 20
        card_w = (zone_w - gap * (n_cards - 1)) // n_cards
        for idx, (s_lbl, s_val, s_col) in enumerate(summary_items):
            cx0 = zone_x0 + idx * (card_w + gap)
            cx1 = zone_x1 if idx == n_cards - 1 else (cx0 + card_w)
            cy0 = cards_y0
            cy1 = cards_y0 + cards_h
            card_boxes.append((cx0, cy0, cx1, cy1, s_lbl, s_val, s_col))

            # Обсидиановое стекло rgba(10, 22, 18, 175) + тонкий 1px кант шампань-золота (#D4AF37)
            od.rounded_rectangle(
                [cx0, cy0, cx1, cy1],
                radius=18,
                fill=(10, 22, 18, 175),
                outline=(gold_rgb[0], gold_rgb[1], gold_rgb[2], 70),
                width=1,
            )
            # Деликатный 1px верхний блик-кант шампань-золота
            od.line(
                [cx0 + 18, cy0 + 1, cx1 - 18, cy0 + 1],
                fill=(gold_rgb[0], gold_rgb[1], gold_rgb[2], 115),
                width=1,
            )

    # ------------------------------------------------------------------
    # 5. Нижний правый 2x anti-aliased сияющий спарклайн
    # ------------------------------------------------------------------
    spark_y0 = (cards_y0 + cards_h + 26) if card_boxes else (370 if has_alert else 330)
    spark_y1 = 636
    if spark_y1 - spark_y0 >= 32:
        _draw_sparkline(
            overlay,
            zone_x0,
            spark_y0,
            zone_x1,
            spark_y1,
            seed_vals=meta.get("spark_seed", ()),
            activity_boost=activity_boost,
            accent_rgb=accent_rgb,
        )

    # Композитим полупрозрачный векторный слой поверх фона
    canvas_prev = canvas
    canvas = Image.alpha_composite(canvas_prev, overlay)
    canvas_prev.close()
    overlay.close()
    draw = ImageDraw.Draw(canvas)

    # ------------------------------------------------------------------
    # Текстовый слой (чёткий Montserrat белый и шампань-золото с мягкими тенями)
    # ------------------------------------------------------------------
    # Заголовок и подзаголовок
    title_fit = _truncate_px(draw, clean_title, f_title, max(180, max_title_w))
    title_y = 38 if f_title is f_title_lg else 42
    draw.text((zone_x0, title_y + 2), title_fit, font=f_title, fill=(2, 12, 8, 195))
    draw.text((zone_x0, title_y), title_fit, font=f_title, fill="#FFFFFF")

    if resolved_sub:
        sub_fit = _truncate_px(draw, resolved_sub.upper(), f_sub, max(180, max_title_w))
        draw.text((zone_x0, 92), sub_fit, font=f_sub, fill="#E2C275")

    # Статус-пилюля (точка + точно отцентрированный текст)
    if badge_coords is not None:
        bx0, by0, bx1, by1 = badge_coords
        lifted_badge = _lift_banner_color(badge_color)
        draw_status_dot(draw, bx0 + 22, (by0 + by1) / 2.0, 5.5, fill=lifted_badge)
        badge_txt_col = _blend_hex(lifted_badge, "#FFFFFF", 0.74)
        _draw_centered_text(draw, bx0 + 38, by0, by1, clean_badge, f_badge, badge_txt_col)

    # Главный Hero KPI (огромное число 108px + подпись 32px + 7 дней 24px)
    f_hero = f_hero_lg
    num_l, num_t, num_w, num_h = _text_metrics(draw, hero_num, f_hero)
    if num_w > 280:
        f_hero = f_hero_md
        num_l, num_t, num_w, num_h = _text_metrics(draw, hero_num, f_hero)
    if num_w > 320:
        f_hero = f_hero_sm
        num_l, num_t, num_w, num_h = _text_metrics(draw, hero_num, f_hero)

    hero_band_y0 = 152
    hero_band_y1 = 266
    hero_draw_x = zone_x0 - num_l
    hero_draw_y = hero_band_y0 + ((hero_band_y1 - hero_band_y0) - num_h) / 2.0 - num_t
    draw.text((hero_draw_x, hero_draw_y + 4), hero_num, font=f_hero, fill=(2, 12, 8, 200))
    draw.text((hero_draw_x, hero_draw_y), hero_num, font=f_hero, fill=hero_color)

    meta_x = zone_x0 + num_w + 30
    meta_max_w = max(160, zone_x1 - meta_x)
    hero_lbl_fit = _truncate_px(draw, hero_label, f_hero_lbl, meta_max_w)
    meta_y = 170 if hero_sub_val else 190
    draw.text((meta_x, meta_y + 2), hero_lbl_fit, font=f_hero_lbl, fill=(2, 12, 8, 165))
    draw.text((meta_x, meta_y), hero_lbl_fit, font=f_hero_lbl, fill="#F3FAF7")

    if hero_sub_val:
        sub_prefix = f"{hero_sub_lbl} " if hero_sub_lbl else ""
        pref_w = _text_width(draw, sub_prefix, f_hero_sub)
        val_fit = _truncate_px(draw, hero_sub_val, f_hero_sub_val, max(80, meta_max_w - pref_w))
        sub_y = 216
        if sub_prefix:
            draw.text((meta_x, sub_y), sub_prefix, font=f_hero_sub, fill="#9DC2B3")
        draw.text((meta_x + pref_w, sub_y), val_fit, font=f_hero_sub_val, fill=accent_hex)

    # Компактная плашка предупреждения (zero clipping)
    if alert_box is not None:
        lifted_alert = _lift_banner_color(alert_color)
        icon_cy = (alert_box[1] + alert_box[3]) / 2.0
        draw_warning_icon(
            draw,
            alert_box[0] + 32,
            icon_cy,
            11.0,
            fill=lifted_alert,
            inner_fill="#091511",
        )
        tx = alert_box[0] + 54
        t_max_w = max(160, alert_box[2] - tx - 16)
        if clean_alert_title and alert_text_single:
            t_fit = _truncate_px(draw, clean_alert_title, f_alert_t_compact, t_max_w)
            b_fit = _truncate_px(draw, alert_text_single, f_alert_b, t_max_w)
            draw.text((tx, alert_box[1] + 6), t_fit, font=f_alert_t_compact, fill=lifted_alert)
            draw.text((tx, alert_box[1] + 31), b_fit, font=f_alert_b, fill="#D8EAE2")
        elif clean_alert_title:
            t_fit = _truncate_px(draw, clean_alert_title, f_alert_t, t_max_w)
            _draw_centered_text(draw, tx, alert_box[1], alert_box[3], t_fit, f_alert_t, lifted_alert)
        else:
            b_fit = _truncate_px(draw, alert_text_single, f_alert_b, t_max_w)
            _draw_centered_text(draw, tx, alert_box[1], alert_box[3], b_fit, f_alert_b, "#D8EAE2")

    # Текст внутри 2 стеклянных карточек метрик
    for cx0, cy0, cx1, cy1, s_lbl, s_val, s_col in card_boxes:
        pad_x = 24
        inner_w = max(100, (cx1 - cx0) - pad_x * 2)
        lbl_fit = _truncate_px(draw, s_lbl, f_card_lbl, inner_w)
        lbl_y = cy0 + (20 if has_alert else 24)
        draw.text((cx0 + pad_x, lbl_y), lbl_fit, font=f_card_lbl, fill="#9DC2B3")

        # Автоподбор размера шрифта значения (28 -> 24 -> 20px), чтобы не обрезать суммы и статусы
        f_val = f_card_val_lg
        if _text_width(draw, s_val, f_val) > inner_w:
            f_val = f_card_val_md
        if _text_width(draw, s_val, f_val) > inner_w:
            f_val = f_card_val_sm
        val_fit = _truncate_px(draw, s_val, f_val, inner_w)
        val_area_y0 = lbl_y + 28
        val_area_y1 = cy1 - 14
        _draw_centered_text(draw, cx0 + pad_x, val_area_y0, val_area_y1, val_fit, f_val, s_col)

    # Тонкий футер в самом низу справа
    if clean_footer:
        foot_fit = _truncate_px(draw, clean_footer, f_footer, zone_w)
        foot_w = _text_width(draw, foot_fit, f_footer)
        draw.text((zone_x1 - foot_w, height - 48), foot_fit, font=f_footer, fill="#85AB9C")

    out_rgb = canvas.convert("RGB")
    canvas.close()
    buf = io.BytesIO()
    out_rgb.save(buf, format="PNG", compress_level=2)
    out_rgb.close()
    return buf.getvalue()


def render_section_banner(
    *,
    brand: str,
    title: str,
    badge_text: str = "",
    subtitle: str = "",
    badge_tone: str = "accent",
    bg_theme: str = "cardinal",
    footer_text: str = "",
) -> bytes | None:
    """Рендерит нативный Retina 1280x720 luxury-баннер подменю (Лоты, Чаты, Заказы, Настройки, Каталог)."""
    cache_key = (
        str(bg_theme or ""),
        str(brand or ""),
        str(title or ""),
        str(badge_text or ""),
        str(subtitle or ""),
        str(badge_tone or ""),
        str(footer_text or ""),
    )
    with _CACHE_LOCK:
        cached_png = _SECTION_BANNER_CACHE.get(cache_key)
        if cached_png is not None:
            _SECTION_BANNER_CACHE.move_to_end(cache_key)
            return cached_png

    try:
        from PIL import Image, ImageDraw
    except Exception:
        return None

    f_brand = _get_font(22, bold=True)
    if _is_legacy_bitmap_font(f_brand):
        return None

    width = _BANNER_WIDTH
    height = _BANNER_HEIGHT

    canvas = _load_theme_background(bg_theme, width, height)
    if canvas is None:
        canvas = _create_fallback_emerald_canvas(width, height)

    safe_theme = _THEME_SAFE_RE.sub("", str(bg_theme).strip().lower())
    meta = _THEME_META.get(safe_theme, _THEME_META["cardinal"])
    accent_hex = str(meta.get("accent", "#E2C275"))
    gold_rgb = (212, 175, 55)  # Champagne-gold hairline #D4AF37

    clean_brand = _sanitize_card_text(brand).upper()
    clean_title = _sanitize_card_text(title) or "Starvell"
    clean_sub = _sanitize_card_text(subtitle)
    clean_badge = _sanitize_card_text(badge_text)
    clean_footer = _sanitize_card_text(footer_text)

    # Правая зона (535..1228px) — левый 3D hero-объект (0..~435px) полностью свободен!
    zone_x0 = 535
    zone_x1 = 1228
    zone_w = zone_x1 - zone_x0  # 693px

    f_title_xl = _get_font(84, bold=True)
    f_title_lg = _get_font(70, bold=True)
    f_title_md = _get_font(56, bold=True)
    f_sub = _get_font(24, bold=False)
    f_badge = _get_font(26, bold=True)
    f_footer = _get_font(16, bold=False)

    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)

    # Подбор размера огромного заголовка
    f_title = f_title_xl
    if _text_width(od, clean_title, f_title) > zone_w:
        f_title = f_title_lg
    if _text_width(od, clean_title, f_title) > zone_w:
        f_title = f_title_md
    title_fit = _truncate_px(od, clean_title, f_title, zone_w)

    # Подготовка подзаголовка (до 2 строк)
    sub_lines = _wrap_text_px(od, clean_sub, f_sub, zone_w, max_lines=2) if clean_sub else []

    # Расчёт вертикального блока для идеального центрирования по центру баннера
    bar_h = 4
    brand_h = 30 if clean_brand else 0
    _, title_t, _, title_vis_h = _text_metrics(od, title_fit, f_title)
    sub_h = (len(sub_lines) * 34) if sub_lines else 0
    badge_h = 60 if clean_badge else 0

    gap_bar_brand = 16 if clean_brand else 0
    gap_brand_title = 20 if clean_brand else 0
    gap_title_sub = 22 if sub_lines else 0
    gap_to_badge = 32 if clean_badge else 0

    total_block_h = (
        bar_h
        + gap_bar_brand
        + brand_h
        + gap_brand_title
        + title_vis_h
        + gap_title_sub
        + sub_h
        + gap_to_badge
        + badge_h
    )
    center_y = 352.0
    cur_y = max(68.0, center_y - total_block_h / 2.0)

    # 1. Деликатная шампань-золотая (#D4AF37) акцент-полоска сверху
    bar_y = int(round(cur_y))
    od.rounded_rectangle(
        [zone_x0, bar_y, zone_x0 + 72, bar_y + 3],
        radius=2,
        fill=(gold_rgb[0], gold_rgb[1], gold_rgb[2], 230),
    )
    cur_y += bar_h + gap_bar_brand

    brand_y = int(round(cur_y))
    if clean_brand:
        cur_y += brand_h + gap_brand_title

    title_y = int(round(cur_y - title_t))
    cur_y += title_vis_h + gap_title_sub

    sub_y0 = int(round(cur_y))
    if sub_lines:
        cur_y += sub_h + gap_to_badge
    elif clean_badge:
        cur_y += gap_to_badge

    # 2. Обсидианово-стеклянная пилюля-бейдж с деликатным 1px кантом и мягким свечением
    badge_coords: tuple[int, int, int, int] | None = None
    badge_color = _resolve_badge_tone_color(badge_tone, accent_hex=accent_hex)
    badge_fit = ""
    if clean_badge:
        badge_fit = _truncate_px(od, clean_badge, f_badge, zone_w - 72)
        bw = min(zone_w, _text_width(od, badge_fit, f_badge) + 72)
        bx0 = zone_x0
        bx1 = bx0 + bw
        by0 = int(round(cur_y))
        by1 = by0 + badge_h
        badge_coords = (bx0, by0, bx1, by1)
        br, bg_c, bb = _hex_to_rgb(badge_color)
        od.rounded_rectangle([bx0 - 5, by0 - 5, bx1 + 5, by1 + 5], radius=33, fill=(br, bg_c, bb, 30))
        od.rounded_rectangle(
            [bx0, by0, bx1, by1],
            radius=30,
            fill=(10, 22, 18, 195),
            outline=(br, bg_c, bb, 185),
            width=1,
        )
        od.rounded_rectangle([bx0 + 1, by0 + 1, bx1 - 1, by1 - 1], radius=29, fill=(br, bg_c, bb, 22))
        od.line([bx0 + 26, by0 + 1, bx1 - 26, by0 + 1], fill=(255, 255, 255, 38), width=1)
        dot_cx = bx0 + 28
        dot_cy = (by0 + by1) / 2.0
        od.ellipse([dot_cx - 11, dot_cy - 11, dot_cx + 11, dot_cy + 11], fill=(br, bg_c, bb, 105))

    canvas_prev = canvas
    canvas = Image.alpha_composite(canvas_prev, overlay)
    canvas_prev.close()
    overlay.close()
    draw = ImageDraw.Draw(canvas)

    # Текстовый слой
    if clean_brand:
        brand_fit = _truncate_px(draw, clean_brand, f_brand, zone_w)
        draw.text((zone_x0, brand_y + 2), brand_fit, font=f_brand, fill=(2, 12, 8, 160))
        draw.text((zone_x0, brand_y), brand_fit, font=f_brand, fill=accent_hex)

    draw.text((zone_x0, title_y + 4), title_fit, font=f_title, fill=(2, 12, 8, 200))
    draw.text((zone_x0, title_y), title_fit, font=f_title, fill="#FFFFFF")

    for idx, sln in enumerate(sub_lines):
        draw.text((zone_x0, sub_y0 + idx * 34), sln, font=f_sub, fill="#B8D4C9")

    if badge_coords is not None:
        bx0, by0, bx1, by1 = badge_coords
        draw_status_dot(draw, bx0 + 28, (by0 + by1) / 2.0, 6.5, fill=badge_color)
        badge_txt_col = _blend_hex(badge_color, "#FFFFFF", 0.72)
        _draw_centered_text(draw, bx0 + 48, by0, by1, badge_fit, f_badge, badge_txt_col)

    if clean_footer:
        foot_fit = _truncate_px(draw, clean_footer, f_footer, zone_w)
        foot_w = _text_width(draw, foot_fit, f_footer)
        draw.text((zone_x1 - foot_w, height - 48), foot_fit, font=f_footer, fill="#85AB9C")

    out_rgb = canvas.convert("RGB")
    canvas.close()
    buf = io.BytesIO()
    out_rgb.save(buf, format="PNG", compress_level=2)
    out_rgb.close()
    png_bytes = buf.getvalue()
    with _CACHE_LOCK:
        _SECTION_BANNER_CACHE[cache_key] = png_bytes
        _SECTION_BANNER_CACHE.move_to_end(cache_key)
        while len(_SECTION_BANNER_CACHE) > _SECTION_BANNER_CACHE_MAX:
            _SECTION_BANNER_CACHE.popitem(last=False)
    return png_bytes


def render_dashboard_card(
    *,
    title: str,
    badge_text: str = "",
    badge_color: str = _COLOR_GREEN,
    alert_title: str = "",
    alert_body: str = "",
    alert_color: str = _COLOR_AMBER,
    table_title: str = "",
    table_headers: Sequence[str] = (),
    table_rows: Sequence[tuple[Any, ...]] = (),
    kv_title: str = "",
    kv_rows: Sequence[tuple[Any, ...]] = (),
    footer_text: str = "",
    bg_theme: str = "",
    subtitle: str = "",
) -> bytes | None:
    """Рендерит 1280x720 Retina Luxury / OLED PNG-карточку. Возвращает None при отсутствии Pillow."""
    try:
        from PIL import Image, ImageDraw
    except Exception:
        return None

    clean_title = _sanitize_card_text(title) or "Starvell Cardinal"
    clean_subtitle = _sanitize_card_text(subtitle)
    clean_badge = _sanitize_card_text(badge_text)
    clean_alert_title = _sanitize_card_text(alert_title)
    clean_alert_body = _sanitize_card_text(alert_body)
    clean_table_title = _sanitize_card_text(table_title)
    clean_table_headers = [_sanitize_card_text(h) for h in (table_headers or ())]
    clean_kv_title = _sanitize_card_text(kv_title)
    clean_footer = _sanitize_card_text(footer_text)

    f_title = _get_font(36, bold=True)
    if _is_legacy_bitmap_font(f_title):
        return None
    f_badge = _get_font(22, bold=True)
    f_sec = _get_font(28, bold=True)
    f_hdr = _get_font(22, bold=False)
    f_row_lbl = _get_font(25, bold=False)
    f_row_val = _get_font(27, bold=True)
    f_kv_lbl = _get_font(24, bold=False)
    f_kv_val = _get_font(26, bold=True)
    f_alert_t = _get_font(27, bold=True)
    f_alert_b = _get_font(23, bold=False)
    f_footer = _get_font(19, bold=False)

    # Измерительный холст для расчёта переноса строк
    probe_img = Image.new("RGB", (10, 10), _BG_MATTE)
    probe_draw = ImageDraw.Draw(probe_img)

    card_x0 = _OUTER_PAD
    card_x1 = _CARD_WIDTH - _OUTER_PAD
    content_x0 = card_x0 + _INNER_PAD_X
    content_x1 = card_x1 - _INNER_PAD_X
    content_w = content_x1 - content_x0

    alert_lines: list[str] = []
    if clean_alert_body:
        alert_lines = _wrap_text_px(probe_draw, clean_alert_body, f_alert_b, content_w - 74, max_lines=3)
    probe_img.close()

    # Luxury Artwork + Frosted-Glass рендер при указании bg_theme (с безопасным fallback на OLED)
    if bg_theme:
        try:
            frosted_bytes = _render_frosted_dashboard_card(
                bg_theme=bg_theme,
                clean_title=clean_title,
                clean_subtitle=clean_subtitle,
                clean_badge=clean_badge,
                badge_color=badge_color,
                clean_alert_title=clean_alert_title,
                alert_lines=alert_lines,
                alert_color=alert_color,
                clean_table_title=clean_table_title,
                clean_table_headers=clean_table_headers,
                table_rows=table_rows,
                clean_kv_title=clean_kv_title,
                kv_rows=kv_rows,
                clean_footer=clean_footer,
            )
            if frosted_bytes is not None:
                return frosted_bytes
        except Exception as exc:
            log.debug("frosted render fallback to OLED (%s): %s", bg_theme, exc)

    # Предварительный расчёт высоты (классический OLED fallback)
    y = _OUTER_PAD + _INNER_PAD_Y
    y += 54  # header
    y += 22  # divider gap

    has_alert = bool(clean_alert_title or alert_lines)
    if has_alert:
        alert_h = 28 + (36 if clean_alert_title else 0) + len(alert_lines) * 31
        y += alert_h + 22

    has_table = bool(table_rows)
    if has_table:
        y += 48  # table title + headers
        y += len(table_rows) * 56
        y += 20

    has_kv = bool(kv_rows)
    if has_kv:
        if has_table:
            y += 16  # section divider
        if clean_kv_title:
            y += 46
        y += len(kv_rows) * 48
        y += 14

    has_footer = bool(clean_footer)
    if has_footer:
        y += 18  # divider
        y += 30

    total_h = y + _INNER_PAD_Y + _OUTER_PAD

    img = Image.new("RGB", (_CARD_WIDTH, total_h), _BG_MATTE)
    draw = ImageDraw.Draw(img)

    # Основная скруглённая карточка
    draw.rounded_rectangle(
        [card_x0, _OUTER_PAD, card_x1, total_h - _OUTER_PAD],
        radius=_CARD_RADIUS,
        fill=_CARD_BG,
        outline=_DIVIDER,
        width=1,
    )

    cy = _OUTER_PAD + _INNER_PAD_Y

    # 1. Заголовок + бейдж
    draw_star_icon(draw, content_x0 + 16, cy + 23, 16.0, fill=_COLOR_AMBER)
    max_title_w = content_w - 48
    if clean_badge:
        bw = _text_width(draw, clean_badge, f_badge) + 46
        max_title_w -= bw + 14
        bx1 = content_x1
        bx0 = bx1 - bw
        by0 = cy + 4
        by1 = cy + 44
        pill_bg = _blend_hex(badge_color, _CARD_BG, 0.18)
        pill_outline = _blend_hex(badge_color, _CARD_BG, 0.48)
        draw.rounded_rectangle([bx0, by0, bx1, by1], radius=20, fill=pill_bg, outline=pill_outline, width=1)
        draw_status_dot(draw, bx0 + 18, (by0 + by1) / 2.0, 5.5, fill=badge_color)
        draw.text((bx0 + 32, by0 + 7), clean_badge, font=f_badge, fill=badge_color)

    title_fit = _truncate_px(draw, clean_title, f_title, max_title_w)
    draw.text((content_x0 + 44, cy + 2), title_fit, font=f_title, fill=_TEXT_PRIMARY)
    cy += 54

    # Разделитель под заголовком
    draw.line([content_x0, cy + 8, content_x1, cy + 8], fill=_DIVIDER, width=1)
    cy += 22

    # 2. Опциональный блок предупреждения
    if has_alert:
        alert_h = 28 + (36 if clean_alert_title else 0) + len(alert_lines) * 31
        alert_bg = _blend_hex(alert_color, _CARD_BG, 0.14)
        alert_border = _blend_hex(alert_color, _CARD_BG, 0.40)
        draw.rounded_rectangle(
            [content_x0, cy, content_x1, cy + alert_h],
            radius=14,
            fill=alert_bg,
            outline=alert_border,
            width=1,
        )
        draw.rounded_rectangle(
            [content_x0, cy + 2, content_x0 + 6, cy + alert_h - 2],
            radius=3,
            fill=alert_color,
        )
        draw_warning_icon(draw, content_x0 + 28, cy + 28, 12.0, fill=alert_color, inner_fill=alert_bg)
        ay = cy + 12
        if clean_alert_title:
            draw.text((content_x0 + 52, ay), clean_alert_title, font=f_alert_t, fill=alert_color)
            ay += 36
        for line in alert_lines:
            draw.text((content_x0 + 52, ay), line, font=f_alert_b, fill=_TEXT_BODY)
            ay += 31
        cy += alert_h + 22

    # 3. Опциональная таблица
    if has_table:
        col2_right = content_x1 - 16
        col1_right = content_x1 - 230
        label_max_w = max(180, col1_right - content_x0 - 185)

        if clean_table_title:
            draw_chart_icon(draw, content_x0 + 13, cy + 16, 11.5, fill=_COLOR_BLUE)
            draw.text((content_x0 + 36, cy + 1), clean_table_title, font=f_sec, fill=_COLOR_BLUE)

        if len(clean_table_headers) >= 1:
            h1 = clean_table_headers[0]
            draw.text((col1_right - _text_width(draw, h1, f_hdr), cy + 7), h1, font=f_hdr, fill=_TEXT_MUTED)
        if len(clean_table_headers) >= 2:
            h2 = clean_table_headers[1]
            draw.text((col2_right - _text_width(draw, h2, f_hdr), cy + 7), h2, font=f_hdr, fill=_TEXT_MUTED)

        cy += 48

        for idx, raw_row in enumerate(table_rows):
            row_h = 50
            if idx % 2 == 0:
                draw.rounded_rectangle(
                    [content_x0, cy, content_x1, cy + row_h],
                    radius=12,
                    fill=_ROW_ALT_BG,
                )
            lbl = _sanitize_card_text(raw_row[0]) if len(raw_row) > 0 else ""
            c1 = _sanitize_card_text(raw_row[1]) if len(raw_row) > 1 else ""
            c2 = _sanitize_card_text(raw_row[2]) if len(raw_row) > 2 else ""
            val_color = str(raw_row[3]) if len(raw_row) > 3 and raw_row[3] else _TEXT_PRIMARY

            lbl_fit = _truncate_px(draw, lbl, f_row_lbl, label_max_w)
            draw.text((content_x0 + 16, cy + 11), lbl_fit, font=f_row_lbl, fill=_TEXT_MUTED)

            if c1:
                draw.text((col1_right - _text_width(draw, c1, f_row_val), cy + 10), c1, font=f_row_val, fill=val_color)
            if c2:
                draw.text((col2_right - _text_width(draw, c2, f_row_val), cy + 10), c2, font=f_row_val, fill=val_color)

            cy += 56

        cy += 20

    # 4. Опциональный KV-блок
    if has_kv:
        if has_table:
            draw.line([content_x0, cy - 8, content_x1, cy - 8], fill=_DIVIDER, width=1)
            cy += 16

        if clean_kv_title:
            draw.text((content_x0 + 2, cy + 1), clean_kv_title, font=f_sec, fill=_COLOR_BLUE)
            cy += 46

        for idx, raw_kv in enumerate(kv_rows):
            k_lbl = _sanitize_card_text(raw_kv[0]) if len(raw_kv) > 0 else ""
            k_val = _sanitize_card_text(raw_kv[1]) if len(raw_kv) > 1 else ""
            k_col = str(raw_kv[2]) if len(raw_kv) > 2 and raw_kv[2] else _TEXT_PRIMARY

            k_lbl_fit = _truncate_px(draw, k_lbl, f_kv_lbl, int(content_w * 0.40))
            val_max_w = content_w - _text_width(draw, k_lbl_fit, f_kv_lbl) - 24
            k_val_fit = _truncate_px(draw, k_val, f_kv_val, max(120, val_max_w))

            draw.text((content_x0 + 4, cy + 10), k_lbl_fit, font=f_kv_lbl, fill=_TEXT_MUTED)
            draw.text(
                (content_x1 - 4 - _text_width(draw, k_val_fit, f_kv_val), cy + 9),
                k_val_fit,
                font=f_kv_val,
                fill=k_col,
            )
            if idx < len(kv_rows) - 1:
                draw.line([content_x0 + 4, cy + 46, content_x1 - 4, cy + 46], fill=_DIVIDER, width=1)
            cy += 48

        cy += 14

    # 5. Футер
    if has_footer:
        draw.line([content_x0, cy + 2, content_x1, cy + 2], fill=_DIVIDER, width=1)
        cy += 18
        foot_fit = _truncate_px(draw, clean_footer, f_footer, content_w)
        draw.text((content_x0 + 2, cy), foot_fit, font=f_footer, fill=_TEXT_MUTED)

    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=1)
    img.close()
    return buf.getvalue()

# ============================================================================
# Безопасные переходы photo ↔ text и fallback при ошибках Telegram API
# ============================================================================

def is_photo_message(msg: Any) -> bool:
    """Возвращает True, если Telegram-сообщение является фото-карточкой."""
    if msg is None:
        return False
    if getattr(msg, "photo", None):
        return True
    return getattr(msg, "content_type", None) == "photo"


def _is_style_rejection(err_low: str) -> bool:
    return (
        "button_style" in err_low
        or "icon_custom_emoji_id" in err_low
        or ("style" in err_low and ("button" in err_low or "keyboard" in err_low or "reply_markup" in err_low))
        or ("inline keyboard" in err_low and "bad request" in err_low)
    )


def _answer_cb(bot: Any, call_id: str | None, text: str | None = None, show_alert: bool = False) -> None:
    if not call_id:
        return
    fn = getattr(bot, "answer_callback_query", None)
    if not callable(fn):
        return
    try:
        fn(call_id, text[:190] if text else None, show_alert=show_alert)
    except Exception:
        pass


_MSG_MEDIA_KIND_MAX = 2000
_MSG_MEDIA_KIND_LOCK = threading.Lock()
_MSG_MEDIA_KIND: dict[tuple[int, int], str] = {}

_HTML_TOKEN_RE = re.compile(
    r"</([a-zA-Z][a-zA-Z0-9-]*)[^>]*>"
    r"|<([a-zA-Z][a-zA-Z0-9-]*)(?:[^<>\"']|\"[^\"]*\"|'[^']*')*(/?)>"
    r"|(&(?:#[0-9]+|#[xX][0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);)"
    r"|([^<&]+)"
    r"|(.)",
    re.DOTALL,
)
_HTML_VOID_TAGS: frozenset[str] = frozenset({"br", "hr", "img", "input", "meta", "link", "wbr"})


def _remember_msg_kind(chat_id: Any, message_id: Any, kind: str) -> None:
    if (
        not isinstance(chat_id, int)
        or isinstance(chat_id, bool)
        or not isinstance(message_id, int)
        or isinstance(message_id, bool)
    ):
        return
    key = (chat_id, message_id)
    with _MSG_MEDIA_KIND_LOCK:
        if key in _MSG_MEDIA_KIND:
            del _MSG_MEDIA_KIND[key]
        elif len(_MSG_MEDIA_KIND) >= _MSG_MEDIA_KIND_MAX:
            oldest = next(iter(_MSG_MEDIA_KIND))
            del _MSG_MEDIA_KIND[oldest]
        _MSG_MEDIA_KIND[key] = kind


def _get_msg_kind(chat_id: Any, message_id: Any) -> str | None:
    if (
        not isinstance(chat_id, int)
        or isinstance(chat_id, bool)
        or not isinstance(message_id, int)
        or isinstance(message_id, bool)
    ):
        return None
    with _MSG_MEDIA_KIND_LOCK:
        return _MSG_MEDIA_KIND.get((chat_id, message_id))


def _forget_msg_kind(chat_id: Any, message_id: Any) -> None:
    if (
        not isinstance(chat_id, int)
        or isinstance(chat_id, bool)
        or not isinstance(message_id, int)
        or isinstance(message_id, bool)
    ):
        return
    with _MSG_MEDIA_KIND_LOCK:
        _MSG_MEDIA_KIND.pop((chat_id, message_id), None)


def _delete_msg(bot: Any, chat_id: int, message_id: int | None) -> None:
    if message_id is None:
        return
    _forget_msg_kind(chat_id, message_id)
    fn = getattr(bot, "delete_message", None)
    if not callable(fn):
        return
    try:
        fn(chat_id, message_id)
    except Exception:
        pass


def _utf16_len(s: str) -> int:
    """Возвращает длину строки в UTF-16 code units (как считает лимиты Telegram Bot API)."""
    if not s:
        return 0
    return len(s.encode("utf-16-le")) // 2


def _visible_html_len(text_html: str) -> int:
    """Возвращает длину видимого текста в UTF-16 code units после удаления HTML-тегов и сущностей."""
    if not text_html:
        return 0
    return _utf16_len(_html.unescape(_HTML_TAG_RE.sub("", text_html)))


def truncate_tg_html(html_text: str, max_len: int = 1024) -> str:
    """Безопасно обрезает Telegram HTML до max_len в видимых UTF-16 code units,
    не разрывая теги, HTML-сущности и суррогатные пары, закрывая открытые теги в LIFO
    и не оставляя пустых тегов-обёрток вроде <b>…</b>."""
    if not html_text or max_len <= 0:
        return ""
    if _visible_html_len(html_text) <= max_len:
        return html_text

    out: list[str] = []
    # Храним (tag_name, index_in_out_where_open_tag_was_appended)
    open_tags: list[tuple[str, int]] = []
    vis_u16 = 0
    truncated = False
    ellipsis = "…"
    ellipsis_u16 = _utf16_len(ellipsis)  # 1

    for m in _HTML_TOKEN_RE.finditer(html_text):
        close_tag, open_tag, self_close, entity, text_run, single_ch = m.groups()
        tok = m.group(0)

        if close_tag is not None:
            tag_low = close_tag.lower()
            idx = -1
            for i in range(len(open_tags) - 1, -1, -1):
                if open_tags[i][0] == tag_low:
                    idx = i
                    break
            if idx == -1:
                continue
            to_close = open_tags[idx:]
            closing_str = "".join(f"</{t}>" for t, _ in reversed(to_close))
            out.append(closing_str)
            del open_tags[idx:]
        elif open_tag is not None:
            tag_low = open_tag.lower()
            is_void = bool(self_close) or tag_low in _HTML_VOID_TAGS
            if not is_void:
                open_tags.append((tag_low, len(out)))
            out.append(tok)
        elif entity is not None:
            ent_u16 = _utf16_len(_html.unescape(entity))
            if vis_u16 + ent_u16 + ellipsis_u16 <= max_len:
                out.append(entity)
                vis_u16 += ent_u16
            else:
                truncated = True
                break
        else:
            chunk = text_run if text_run is not None else (single_ch or "")
            avail_u16 = max_len - vis_u16 - ellipsis_u16
            if avail_u16 <= 0:
                truncated = True
                break
            chunk_u16 = _utf16_len(chunk)
            if chunk_u16 <= avail_u16:
                out.append(chunk)
                vis_u16 += chunk_u16
            else:
                # Аккуратно режем по границе символов с учётом UTF-16 code units (emoji = 2)
                acc_u16 = 0
                cut_chars = 0
                for ch in chunk:
                    ch_u16 = _utf16_len(ch)
                    if acc_u16 + ch_u16 > avail_u16:
                        break
                    acc_u16 += ch_u16
                    cut_chars += 1
                if cut_chars > 0:
                    out.append(chunk[:cut_chars])
                    vis_u16 += acc_u16
                truncated = True
                break

    if truncated:
        # Убираем висячие пустые открывающие теги, добавленные прямо перед обрезкой (чтобы не вышло <b>…</b>)
        while open_tags and len(out) == open_tags[-1][1] + 1:
            out.pop()
            open_tags.pop()
        if vis_u16 + ellipsis_u16 <= max_len:
            out.append(ellipsis)
    if open_tags:
        out.append("".join(f"</{t}>" for t, _ in reversed(open_tags)))
    return "".join(out)


def _call_send_message(
    bot: Any,
    chat_id: int,
    text_html: str,
    reply_markup: Any,
    *,
    silent: bool = False,
) -> Any:
    if silent:
        try:
            return bot.send_message(
                chat_id,
                text_html,
                reply_markup=reply_markup,
                parse_mode="HTML",
                disable_notification=True,
            )
        except TypeError:
            pass
    return bot.send_message(
        chat_id,
        text_html,
        reply_markup=reply_markup,
        parse_mode="HTML",
    )


def _send_text_with_style_fallback(
    bot: Any,
    chat_id: int,
    text_html: str,
    reply_markup: Any,
    *,
    silent: bool = False,
) -> Any:
    try:
        return _call_send_message(bot, chat_id, text_html, reply_markup, silent=silent)
    except Exception as exc:
        if reply_markup is not None and _is_style_rejection(str(exc).lower()):
            return _call_send_message(
                bot,
                chat_id,
                text_html,
                strip_markup_styles(reply_markup),
                silent=silent,
            )
        raise


def _call_send_photo(
    send_photo_fn: Any,
    chat_id: int,
    photo: io.BytesIO,
    caption_html: str,
    reply_markup: Any,
    *,
    silent: bool = False,
) -> Any:
    if silent:
        try:
            return send_photo_fn(
                chat_id,
                photo,
                caption=caption_html,
                reply_markup=reply_markup,
                parse_mode="HTML",
                disable_notification=True,
            )
        except TypeError:
            photo.seek(0)
    return send_photo_fn(
        chat_id,
        photo,
        caption=caption_html,
        reply_markup=reply_markup,
        parse_mode="HTML",
    )


def _try_edit_caption_in_place(
    bot: Any,
    chat_id: int,
    target_mid: int,
    text_html: str,
    reply_markup: Any,
    call_id: str | None,
) -> tuple[bool, Any]:
    """Пробует отредактировать подпись фото-сообщения на месте (без delete/send и вибрации)."""
    if _visible_html_len(text_html) > _TG_CAPTION_LIMIT:
        return False, None
    safe_caption = text_html
    edit_caption_fn = getattr(bot, "edit_message_caption", None)
    if not callable(edit_caption_fn):
        return False, None

    try:
        res = edit_caption_fn(
            caption=safe_caption,
            chat_id=chat_id,
            message_id=target_mid,
            parse_mode="HTML",
            reply_markup=reply_markup,
        )
        _remember_msg_kind(chat_id, target_mid, "photo")
        _answer_cb(bot, call_id)
        return True, res
    except Exception as cap_exc:
        cap_err = str(cap_exc).lower()
        if "message is not modified" in cap_err:
            _remember_msg_kind(chat_id, target_mid, "photo")
            _answer_cb(bot, call_id, "Актуально")
            return True, None
        if reply_markup is not None and _is_style_rejection(cap_err):
            try:
                res = edit_caption_fn(
                    caption=safe_caption,
                    chat_id=chat_id,
                    message_id=target_mid,
                    parse_mode="HTML",
                    reply_markup=strip_markup_styles(reply_markup, strip_copy_text="copy_text" in cap_err),
                )
                _remember_msg_kind(chat_id, target_mid, "photo")
                _answer_cb(bot, call_id)
                return True, res
            except Exception as cap_exc2:
                if "message is not modified" in str(cap_exc2).lower():
                    _remember_msg_kind(chat_id, target_mid, "photo")
                    _answer_cb(bot, call_id, "Актуально")
                    return True, None
                log.debug("edit_message_caption style-stripped retry failed: %s", cap_exc2)
                return False, None
        log.debug("edit_message_caption fallback to send_message: %s", cap_exc)
        return False, None


def safe_edit_text(
    bot: Any,
    chat_id: int,
    text_html: str,
    reply_markup: Any = None,
    *,
    msg: Any = None,
    msg_id: int | None = None,
    call_id: str | None = None,
) -> Any:
    """Редактирует сообщение на месте (edit_message_text / edit_message_caption) без delete/resend."""
    if msg is not None:
        _remember_msg_kind(
            chat_id,
            getattr(msg, "message_id", None),
            "photo" if is_photo_message(msg) else "text",
        )
    target_mid = msg_id if msg_id is not None else getattr(msg, "message_id", None)

    if target_mid is None:
        sent = _send_text_with_style_fallback(bot, chat_id, text_html, reply_markup, silent=False)
        _remember_msg_kind(chat_id, getattr(sent, "message_id", None), "text")
        _answer_cb(bot, call_id)
        return sent

    is_known_photo = is_photo_message(msg) or (
        msg is None and _get_msg_kind(chat_id, target_mid) == "photo"
    )
    if is_known_photo:
        handled, res = _try_edit_caption_in_place(
            bot, chat_id, target_mid, text_html, reply_markup, call_id
        )
        if handled:
            return res
        sent = None
        try:
            sent = _send_text_with_style_fallback(bot, chat_id, text_html, reply_markup, silent=True)
            _remember_msg_kind(chat_id, getattr(sent, "message_id", None), "text")
        except Exception as send_exc:
            log.debug("photo->text fallback send_message failed: %s", send_exc)
        if sent is not None:
            _delete_msg(bot, chat_id, target_mid)
        _answer_cb(bot, call_id)
        return sent

    try:
        res = bot.edit_message_text(
            text_html,
            chat_id,
            target_mid,
            reply_markup=reply_markup,
            parse_mode="HTML",
        )
        _remember_msg_kind(chat_id, target_mid, "text")
        _answer_cb(bot, call_id)
        return res
    except Exception as exc:
        err_low = str(exc).lower()
        if "message is not modified" in err_low:
            _remember_msg_kind(chat_id, target_mid, "text")
            _answer_cb(bot, call_id, "Актуально")
            return None
        is_no_text = (
            "there is no text in the message to edit" in err_low
            or "no text in the message" in err_low
        )
        if is_no_text:
            _remember_msg_kind(chat_id, target_mid, "photo")
            handled, res = _try_edit_caption_in_place(
                bot, chat_id, target_mid, text_html, reply_markup, call_id
            )
            if handled:
                return res
        if (
            is_no_text
            or "message to edit not found" in err_low
            or "message can't be edited" in err_low
        ):
            sent = None
            try:
                sent = _send_text_with_style_fallback(
                    bot, chat_id, text_html, reply_markup, silent=True
                )
                _remember_msg_kind(chat_id, getattr(sent, "message_id", None), "text")
            except Exception as send_exc:
                log.debug("fallback send_message failed: %s", send_exc)
            if is_no_text and sent is not None:
                _delete_msg(bot, chat_id, target_mid)
            _answer_cb(bot, call_id)
            return sent
        if reply_markup is not None and _is_style_rejection(err_low):
            try:
                res = bot.edit_message_text(
                    text_html,
                    chat_id,
                    target_mid,
                    reply_markup=strip_markup_styles(reply_markup, strip_copy_text="copy_text" in err_low),
                    parse_mode="HTML",
                )
                _remember_msg_kind(chat_id, target_mid, "text")
                _answer_cb(bot, call_id)
                return res
            except Exception as exc2:
                if "message is not modified" in str(exc2).lower():
                    _remember_msg_kind(chat_id, target_mid, "text")
                    _answer_cb(bot, call_id, "Актуально")
                    return None
                raise
        raise


def send_or_edit_card(
    bot: Any,
    chat_id: int,
    png_bytes: bytes | None,
    caption_html: str,
    reply_markup: Any = None,
    *,
    msg: Any = None,
    msg_id: int | None = None,
    call_id: str | None = None,
    fallback_html: str | None = None,
    overflow_mode: str = "truncate",
) -> Any:
    """Отправляет или обновляет PNG-карточку на месте через edit_message_media без вибрации."""
    if msg is not None:
        _remember_msg_kind(
            chat_id,
            getattr(msg, "message_id", None),
            "photo" if is_photo_message(msg) else "text",
        )
    send_photo_fn = getattr(bot, "send_photo", None)
    if png_bytes is None or not callable(send_photo_fn):
        return safe_edit_text(
            bot,
            chat_id,
            fallback_html or caption_html,
            reply_markup=reply_markup,
            msg=msg,
            msg_id=msg_id,
            call_id=call_id,
        )

    if overflow_mode == "text_fallback" and _visible_html_len(caption_html) > _TG_CAPTION_LIMIT:
        full_html = fallback_html or caption_html
        if _visible_html_len(full_html) > 4096:
            full_html = truncate_tg_html(full_html, 4096)
        return safe_edit_text(
            bot,
            chat_id,
            full_html,
            reply_markup=reply_markup,
            msg=msg,
            msg_id=msg_id,
            call_id=call_id,
        )

    target_mid = msg_id if msg_id is not None else getattr(msg, "message_id", None)
    safe_caption = caption_html
    if _visible_html_len(safe_caption) > _TG_CAPTION_LIMIT:
        safe_caption = truncate_tg_html(safe_caption, _TG_CAPTION_LIMIT)

    def _photo_bio() -> io.BytesIO:
        bio = io.BytesIO(png_bytes)
        bio.name = "dashboard.png"
        return bio

    # photo -> photo (или когда msg не передан и сообщение не известно как text): редактируем медиа на месте
    known_kind = _get_msg_kind(chat_id, target_mid) if (msg is None and target_mid is not None) else None
    edit_media_fn = getattr(bot, "edit_message_media", None)
    can_try_edit_media = (
        target_mid is not None
        and callable(edit_media_fn)
        and (
            (msg is not None and is_photo_message(msg))
            or (msg is None and known_kind != "text")
        )
    )
    if can_try_edit_media:
        import telebot.types as tb_types

        media_cls = getattr(tb_types, "InputMediaPhoto", None)
        if media_cls is not None:
            try:
                media = media_cls(media=_photo_bio(), caption=safe_caption, parse_mode="HTML")
                res = edit_media_fn(
                    media=media,
                    chat_id=chat_id,
                    message_id=target_mid,
                    reply_markup=reply_markup,
                )
                _remember_msg_kind(chat_id, target_mid, "photo")
                _answer_cb(bot, call_id)
                return res
            except Exception as exc:
                err_low = str(exc).lower()
                if "message is not modified" in err_low:
                    _remember_msg_kind(chat_id, target_mid, "photo")
                    _answer_cb(bot, call_id, "Актуально")
                    return None
                if reply_markup is not None and _is_style_rejection(err_low):
                    try:
                        media = media_cls(media=_photo_bio(), caption=safe_caption, parse_mode="HTML")
                        res = edit_media_fn(
                            media=media,
                            chat_id=chat_id,
                            message_id=target_mid,
                            reply_markup=strip_markup_styles(reply_markup, strip_copy_text="copy_text" in err_low),
                        )
                        _remember_msg_kind(chat_id, target_mid, "photo")
                        _answer_cb(bot, call_id)
                        return res
                    except Exception as exc2:
                        if "message is not modified" in str(exc2).lower():
                            _remember_msg_kind(chat_id, target_mid, "photo")
                            _answer_cb(bot, call_id, "Актуально")
                            return None
                        log.debug("edit_message_media style-stripped retry failed: %s", exc2)
                else:
                    log.debug("edit_message_media fallback to send_photo: %s", exc)

    # text -> photo (fallback с silent=True) или новая отправка /menu (silent=False)
    is_replace = target_mid is not None
    try:
        sent = _call_send_photo(
            send_photo_fn,
            chat_id,
            _photo_bio(),
            safe_caption,
            reply_markup,
            silent=is_replace,
        )
    except Exception as exc:
        if reply_markup is not None and _is_style_rejection(str(exc).lower()):
            stripped_markup = strip_markup_styles(reply_markup)
            try:
                sent = _call_send_photo(
                    send_photo_fn,
                    chat_id,
                    _photo_bio(),
                    safe_caption,
                    stripped_markup,
                    silent=is_replace,
                )
            except Exception as exc2:
                log.debug("send_photo style-stripped retry failed, falling back to safe_edit_text: %s", exc2)
                return safe_edit_text(
                    bot,
                    chat_id,
                    fallback_html or caption_html,
                    reply_markup=stripped_markup,
                    msg=msg,
                    msg_id=msg_id,
                    call_id=call_id,
                )
        else:
            log.debug("send_photo failed, falling back to safe_edit_text: %s", exc)
            return safe_edit_text(
                bot,
                chat_id,
                fallback_html or caption_html,
                reply_markup=reply_markup,
                msg=msg,
                msg_id=msg_id,
                call_id=call_id,
            )

    _remember_msg_kind(chat_id, getattr(sent, "message_id", None), "photo")
    if target_mid is not None and sent is not None:
        _delete_msg(bot, chat_id, target_mid)
    _answer_cb(bot, call_id)
    return sent


# ============================================================================
# Telegram Bot API 10.2+ Rich Messages Engine (sendRichMessage / editMessageText)
# ============================================================================

_RICH_VALID_ALIGNS: frozenset[str] = frozenset({"left", "right", "center"})
_RICH_IMG_TAG_RE = re.compile(r"<img\b[^>]*?/?>\s*", re.IGNORECASE)
_RICH_HR_TAG_RE = re.compile(r"<hr\b[^>]*?/?>", re.IGNORECASE)
_RICH_TABLE_RE = re.compile(r"<table\b[^>]*>(.*?)</table>", re.IGNORECASE | re.DOTALL)
_RICH_TR_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.IGNORECASE | re.DOTALL)
_RICH_CELL_RE = re.compile(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", re.IGNORECASE | re.DOTALL)
_RICH_LEFTOVER_TAG_RE = re.compile(
    r"</?(?:table|thead|tbody|tfoot|tr|td|th|hr|img)\b[^>]*>", re.IGNORECASE
)
_RICH_MULTI_NL_RE = re.compile(r"\n{3,}")

_TG_RICH_TIMEOUT_SEC = 15
_TG_RICH_SESSION_LOCK = threading.Lock()
_TG_RICH_SESSION: Any = None


def rich_divider() -> str:
    """Возвращает нативный горизонтальный разделитель для Telegram Rich Message."""
    return "<hr/>"


def rich_kv_table(rows: Sequence[tuple[str, str]]) -> str:
    """Строит компактную 2-колоночную таблицу ключ-значение (<table compact>) для Rich Message."""
    if not rows:
        return ""
    tr_parts: list[str] = []
    for row in rows:
        if not row:
            continue
        label = "" if row[0] is None else str(row[0])
        value = "" if (len(row) < 2 or row[1] is None) else str(row[1])
        tr_parts.append(f'<tr><td align="left">{label}</td><td align="right">{value}</td></tr>')
    if not tr_parts:
        return ""
    return "<table compact>" + "".join(tr_parts) + "</table>"


def rich_data_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    *,
    alignments: Sequence[str] | None = None,
    striped: bool = True,
    bordered: bool = False,
    compact: bool = True,
) -> str:
    """Строит структурированную таблицу данных с заголовком для Telegram Bot API 10.2+ Rich Message."""
    if not rows:
        return ""
    attrs: list[str] = []
    if striped:
        attrs.append("striped")
    if bordered:
        attrs.append("bordered")
    if compact:
        attrs.append("compact")
    open_tag = f"<table {' '.join(attrs)}>" if attrs else "<table>"

    def _col_align(idx: int) -> str:
        if alignments is not None and idx < len(alignments):
            cand = str(alignments[idx] or "").strip().lower()
            if cand in _RICH_VALID_ALIGNS:
                return cand
        return "left" if idx == 0 else "right"

    tr_parts: list[str] = []
    if headers:
        hdr_cells: list[str] = []
        for idx, h in enumerate(headers):
            h_str = "" if h is None else str(h)
            align = _col_align(idx)
            if h_str:
                hdr_cells.append(f'<td align="{align}"><b>{h_str}</b></td>')
            else:
                hdr_cells.append(f'<td align="{align}"></td>')
        tr_parts.append("<tr>" + "".join(hdr_cells) + "</tr>")

    for raw_row in rows:
        row_cells: list[str] = []
        for idx, cell in enumerate(raw_row):
            c_str = "" if cell is None else str(cell)
            align = _col_align(idx)
            row_cells.append(f'<td align="{align}">{c_str}</td>')
        tr_parts.append("<tr>" + "".join(row_cells) + "</tr>")

    return open_tag + "".join(tr_parts) + "</table>"


def _convert_rich_table_to_plain(match: re.Match[str]) -> str:
    body = match.group(1) or ""
    parsed_rows: list[list[str]] = []
    for tr_m in _RICH_TR_RE.finditer(body):
        tr_inner = tr_m.group(1) or ""
        cells = [
            _RICH_LEFTOVER_TAG_RE.sub("", c_m.group(1) or "").strip()
            for c_m in _RICH_CELL_RE.finditer(tr_inner)
        ]
        if any(cells):
            parsed_rows.append(cells)
    if not parsed_rows:
        return ""

    max_cols = max(len(r) for r in parsed_rows)
    lines: list[str] = []
    if max_cols == 2:
        for r in parsed_rows:
            left = r[0] if len(r) > 0 else ""
            right = r[1] if len(r) > 1 else ""
            if left and right:
                sep = " " if left.endswith(":") else ": "
                lines.append(f"• {left}{sep}{right}")
            elif left or right:
                lines.append(f"• {left or right}")
    else:
        for r in parsed_rows:
            non_empty = [c for c in r if c]
            if non_empty:
                lines.append(" · ".join(non_empty))

    if not lines:
        return ""
    return "\n<blockquote>" + "\n".join(lines) + "</blockquote>\n"


def rich_to_plain_html(rich_html: str) -> str:
    """Конвертирует Rich Message HTML (<img>, <hr/>, <table>) в валидный legacy Telegram HTML (<= 4096)."""
    if not rich_html:
        return ""
    text = str(rich_html)
    text = _RICH_IMG_TAG_RE.sub("", text)
    text = _RICH_TABLE_RE.sub(_convert_rich_table_to_plain, text)
    text = _RICH_HR_TAG_RE.sub("\n", text)
    text = _RICH_LEFTOVER_TAG_RE.sub("", text)
    text = _RICH_MULTI_NL_RE.sub("\n\n", text).strip()
    return truncate_tg_html(text, 4096)


def _get_tg_rich_session() -> Any:
    """Возвращает переиспользуемый пул requests.Session для Bot API 10.2+ без утечек сокетов."""
    global _TG_RICH_SESSION
    if _TG_RICH_SESSION is not None:
        return _TG_RICH_SESSION
    with _TG_RICH_SESSION_LOCK:
        if _TG_RICH_SESSION is None:
            import requests
            from requests.adapters import HTTPAdapter

            sess = requests.Session()
            adapter = HTTPAdapter(pool_connections=4, pool_maxsize=16)
            sess.mount("https://", adapter)
            sess.mount("http://", adapter)
            _TG_RICH_SESSION = sess
        return _TG_RICH_SESSION


def _get_real_bot_token(bot: Any) -> str | None:
    """Возвращает реальный Telegram Bot API токен или None для mock/dummy/test ботов."""
    if bot is None:
        return None
    mod = getattr(type(bot), "__module__", "") or ""
    if mod.startswith("unittest.mock"):
        return None
    token = getattr(bot, "token", None)
    if not isinstance(token, str):
        return None
    tok = token.strip()
    if not tok or ":" not in tok:
        return None
    low = tok.lower()
    if any(marker in low for marker in ("dummy", "test", "fake", "mock")):
        return None
    bot_id_part, secret_part = tok.split(":", 1)
    if not bot_id_part.isdigit() or not secret_part.strip():
        return None
    return tok


def _serialize_reply_markup_dict(reply_markup: Any) -> dict[str, Any] | None:
    """Сериализует InlineKeyboardMarkup в dict с сохранением Bot API 9.4+ style/icon/copy_text."""
    if reply_markup is None:
        return None
    if isinstance(reply_markup, dict):
        return reply_markup
    if isinstance(reply_markup, str):
        try:
            parsed = json.loads(reply_markup)
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            return None
    rows = getattr(reply_markup, "keyboard", None)
    if isinstance(rows, (list, tuple)):
        kb: list[list[dict[str, Any]]] = []
        for row in rows:
            out_row: list[dict[str, Any]] = []
            for btn in row:
                to_dict_fn = getattr(btn, "to_dict", None)
                if callable(to_dict_fn):
                    d = to_dict_fn()
                    if isinstance(d, dict):
                        out_row.append(d)
                        continue
                item: dict[str, Any] = {"text": str(getattr(btn, "text", ""))}
                cb = getattr(btn, "callback_data", None)
                if isinstance(cb, str):
                    item["callback_data"] = cb
                url = getattr(btn, "url", None)
                if isinstance(url, str):
                    item["url"] = url
                style = getattr(btn, "style", None)
                if style in VALID_STYLES:
                    item["style"] = style
                icon_id = getattr(btn, "icon_custom_emoji_id", None)
                if isinstance(icon_id, str) and icon_id:
                    item["icon_custom_emoji_id"] = icon_id
                copy_text = getattr(btn, "copy_text", None)
                if isinstance(copy_text, dict):
                    item["copy_text"] = dict(copy_text)
                elif isinstance(copy_text, str):
                    item["copy_text"] = {"text": copy_text}
                out_row.append(item)
            if out_row:
                kb.append(out_row)
        return {"inline_keyboard": kb}
    to_json_fn = getattr(reply_markup, "to_json", None)
    if callable(to_json_fn):
        try:
            parsed = json.loads(to_json_fn())
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return None


def _build_rich_message_payload(rich_html: str, photo_bytes: bytes | None) -> dict[str, Any]:
    html_payload = str(rich_html or "")
    if photo_bytes is not None:
        if "tg://photo?id=banner" not in html_payload:
            html_payload = '<img src="tg://photo?id=banner"/>\n' + html_payload
        return {
            "html": html_payload,
            "media": [
                {
                    "id": "banner",
                    "media": {"type": "photo", "media": "attach://banner_img"},
                }
            ],
        }
    return {"html": html_payload}


def _parse_tg_message_result(result: Any, chat_id: int) -> Any:
    if result is True or result is None:
        return result
    if isinstance(result, dict):
        try:
            import telebot.types as tb_types

            de_json = getattr(tb_types.Message, "de_json", None)
            if callable(de_json):
                return de_json(result)
        except Exception:
            pass
        return SimpleNamespace(
            message_id=result.get("message_id"),
            chat=SimpleNamespace(id=result.get("chat", {}).get("id", chat_id) if isinstance(result.get("chat"), dict) else chat_id),
        )
    return result


def _post_tg_rich_method(
    token: str,
    method: str,
    *,
    chat_id: int,
    rich_message: dict[str, Any],
    message_id: int | None = None,
    reply_markup: Any = None,
    photo_bytes: bytes | None = None,
) -> tuple[bool, Any, str]:
    """Выполняет POST к Telegram Bot API 10.2+ (sendRichMessage / editMessageText) с timeout=15."""
    url = f"https://api.telegram.org/bot{token}/{method}"
    session = _get_tg_rich_session()
    markup_dict = _serialize_reply_markup_dict(reply_markup)

    if photo_bytes is not None:
        data: dict[str, str] = {
            "chat_id": str(chat_id),
            "rich_message": json.dumps(rich_message, ensure_ascii=False),
        }
        if message_id is not None:
            data["message_id"] = str(message_id)
        if markup_dict is not None:
            data["reply_markup"] = json.dumps(markup_dict, ensure_ascii=False)
        if photo_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            files = {"banner_img": ("banner.png", photo_bytes, "image/png")}
        else:
            files = {"banner_img": ("banner.jpg", photo_bytes, "image/jpeg")}
        resp = session.post(url, data=data, files=files, timeout=_TG_RICH_TIMEOUT_SEC)
    else:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "rich_message": rich_message,
        }
        if message_id is not None:
            payload["message_id"] = message_id
        if markup_dict is not None:
            payload["reply_markup"] = markup_dict
        resp = session.post(url, json=payload, timeout=_TG_RICH_TIMEOUT_SEC)

    try:
        body = resp.json()
    except Exception:
        return False, None, f"HTTP {getattr(resp, 'status_code', '?')}"
    if not isinstance(body, dict):
        return False, None, "invalid JSON response"
    if body.get("ok") is True:
        return True, body.get("result"), ""
    return False, None, str(body.get("description") or f"HTTP {getattr(resp, 'status_code', '?')}")


def _fallback_send_plain(
    bot: Any,
    chat_id: int,
    plain_html: str,
    *,
    reply_markup: Any = None,
    photo_bytes: bytes | None = None,
) -> Any:
    if photo_bytes is not None:
        caption = truncate_tg_html(plain_html, _TG_CAPTION_LIMIT)
        try:
            sent = bot.send_photo(
                chat_id,
                photo_bytes,
                caption=caption,
                parse_mode="HTML",
                reply_markup=reply_markup,
            )
            _remember_msg_kind(chat_id, getattr(sent, "message_id", None), "photo")
            return sent
        except Exception as exc:
            if reply_markup is not None and _is_style_rejection(str(exc).lower()):
                sent = bot.send_photo(
                    chat_id,
                    photo_bytes,
                    caption=caption,
                    parse_mode="HTML",
                    reply_markup=strip_markup_styles(reply_markup, strip_copy_text="copy_text" in str(exc).lower()),
                )
                _remember_msg_kind(chat_id, getattr(sent, "message_id", None), "photo")
                return sent
            raise

    text = truncate_tg_html(plain_html, 4096)

    def _call_msg(rm: Any) -> Any:
        try:
            return bot.send_message(
                chat_id,
                text,
                parse_mode="HTML",
                reply_markup=rm,
                disable_web_page_preview=True,
            )
        except TypeError:
            return bot.send_message(
                chat_id,
                text,
                parse_mode="HTML",
                reply_markup=rm,
            )

    try:
        sent = _call_msg(reply_markup)
    except Exception as exc:
        if reply_markup is not None and _is_style_rejection(str(exc).lower()):
            sent = _call_msg(strip_markup_styles(reply_markup, strip_copy_text="copy_text" in str(exc).lower()))
        else:
            raise
    _remember_msg_kind(chat_id, getattr(sent, "message_id", None), "text")
    return sent


def send_rich_card(
    bot: Any,
    chat_id: int,
    rich_html: str,
    *,
    reply_markup: Any = None,
    photo_bytes: bytes | None = None,
    fallback_html: str | None = None,
) -> Any:
    """Отправляет Telegram Bot API 10.2+ Rich Message с авто-fallback на legacy photo/text."""
    token = _get_real_bot_token(bot)
    if token is not None:
        rich_msg = _build_rich_message_payload(rich_html, photo_bytes)
        try:
            ok, result, err_desc = _post_tg_rich_method(
                token,
                "sendRichMessage",
                chat_id=chat_id,
                rich_message=rich_msg,
                reply_markup=reply_markup,
                photo_bytes=photo_bytes,
            )
            if not ok and reply_markup is not None and _is_style_rejection(err_desc.lower()):
                ok, result, err_desc = _post_tg_rich_method(
                    token,
                    "sendRichMessage",
                    chat_id=chat_id,
                    rich_message=rich_msg,
                    reply_markup=strip_markup_styles(reply_markup, strip_copy_text="copy_text" in err_desc.lower()),
                    photo_bytes=photo_bytes,
                )
            if ok:
                parsed = _parse_tg_message_result(result, chat_id)
                _remember_msg_kind(chat_id, getattr(parsed, "message_id", None), "rich")
                return parsed
            log.debug(
                "sendRichMessage fallback to legacy HTML: %s",
                _redact_secrets(str(err_desc).replace(token, "***")),
            )
        except Exception as exc:
            log.debug(
                "sendRichMessage exception, falling back to legacy HTML: %s",
                _redact_secrets(str(exc).replace(token, "***")),
            )

    plain = fallback_html if fallback_html is not None else rich_to_plain_html(rich_html)
    return _fallback_send_plain(
        bot,
        chat_id,
        plain,
        reply_markup=reply_markup,
        photo_bytes=photo_bytes,
    )


def edit_rich_card(
    bot: Any,
    chat_id: int,
    message_id: int | None,
    rich_html: str,
    *,
    reply_markup: Any = None,
    photo_bytes: bytes | None = None,
    fallback_html: str | None = None,
) -> Any:
    """Обновляет Rich Message на месте через editMessageText (Bot API 10.2+) с надёжным fallback."""
    if message_id is None:
        return send_rich_card(
            bot,
            chat_id,
            rich_html,
            reply_markup=reply_markup,
            photo_bytes=photo_bytes,
            fallback_html=fallback_html,
        )

    token = _get_real_bot_token(bot)
    if token is not None:
        rich_msg = _build_rich_message_payload(rich_html, photo_bytes)
        try:
            ok, result, err_desc = _post_tg_rich_method(
                token,
                "editMessageText",
                chat_id=chat_id,
                message_id=message_id,
                rich_message=rich_msg,
                reply_markup=reply_markup,
                photo_bytes=photo_bytes,
            )
            err_low = err_desc.lower()
            if not ok and "message is not modified" in err_low:
                _remember_msg_kind(chat_id, message_id, "rich")
                return True
            if not ok and reply_markup is not None and _is_style_rejection(err_low):
                ok, result, err_desc = _post_tg_rich_method(
                    token,
                    "editMessageText",
                    chat_id=chat_id,
                    message_id=message_id,
                    rich_message=rich_msg,
                    reply_markup=strip_markup_styles(reply_markup, strip_copy_text="copy_text" in err_low),
                    photo_bytes=photo_bytes,
                )
                if not ok and "message is not modified" in err_desc.lower():
                    _remember_msg_kind(chat_id, message_id, "rich")
                    return True
            if ok:
                _remember_msg_kind(chat_id, message_id, "rich")
                return _parse_tg_message_result(result, chat_id)
            log.debug(
                "editMessageText(rich) fallback: %s",
                _redact_secrets(str(err_desc).replace(token, "***")),
            )
        except Exception as exc:
            log.debug(
                "editMessageText(rich) exception, falling back: %s",
                _redact_secrets(str(exc).replace(token, "***")),
            )

    plain = fallback_html if fallback_html is not None else rich_to_plain_html(rich_html)
    try:
        if photo_bytes is not None:
            return send_or_edit_card(
                bot,
                chat_id,
                photo_bytes,
                truncate_tg_html(plain, _TG_CAPTION_LIMIT),
                reply_markup=reply_markup,
                msg_id=message_id,
                fallback_html=truncate_tg_html(plain, 4096),
            )
        return safe_edit_text(
            bot,
            chat_id,
            truncate_tg_html(plain, 4096),
            reply_markup=reply_markup,
            msg_id=message_id,
        )
    except Exception as exc:
        raw_exc = str(exc).replace(token, "***") if token else str(exc)
        log.debug("edit_rich_card legacy edit fallback failed, sending fresh card: %s", _redact_secrets(raw_exc))
        return send_rich_card(
            bot,
            chat_id,
            rich_html,
            reply_markup=reply_markup,
            photo_bytes=photo_bytes,
            fallback_html=fallback_html,
        )


# ============================================================================
# Живой прогресс-индикатор для длительных операций (rate-limit-safe)
# ============================================================================

_PROGRESS_SPINNER_FRAMES: tuple[str, ...] = ("⏳", "✨", "⚡", "🔄")
_RETRY_AFTER_RE = re.compile(r"retry[\s_]*after[\s:=]*(\d+(?:\.\d+)?)", re.IGNORECASE)


def _render_progress_html(
    title: str,
    status_text: str,
    *,
    spinner: str = "⏳",
    step: int | None = None,
    total: int | None = None,
) -> str:
    safe_title = _html.escape(str(title or ""))
    safe_status = _html.escape(str(status_text or ""))
    if step is not None and total is not None and total > 0:
        clamped = max(0, min(int(step), int(total)))
        pct = int(round((clamped / float(total)) * 100.0))
        filled = int(round((clamped / float(total)) * 10.0))
        filled = max(0, min(10, filled))
        bar = "▓" * filled + "░" * (10 - filled)
        return (
            f"{spinner} <b>{safe_title}</b>\n"
            f"<code>{bar}</code> <b>{pct}%</b>\n"
            f"<i>{safe_status}</i>"
        )
    return f"{spinner} <b>{safe_title}</b>\n<i>{safe_status}</i>"


class ProgressAnimator:
    """Потокобезопасный rate-limit-safe аниматор прогресса поверх существующего сообщения."""

    SPINNER_FRAMES: tuple[str, ...] = _PROGRESS_SPINNER_FRAMES

    def __init__(
        self,
        bot: Any,
        chat_id: int,
        msg_id: int | None,
        title: str,
        *,
        msg: Any = None,
        reply_markup: Any = None,
        min_interval_sec: float = 0.85,
    ) -> None:
        self.bot = bot
        self.chat_id = chat_id
        self.msg_id = msg_id if msg_id is not None else getattr(msg, "message_id", None)
        self.msg = msg
        self.title = str(title or "")
        self.reply_markup = reply_markup
        self.min_interval_sec = max(0.0, float(min_interval_sec))
        self._lock = threading.Lock()
        self._in_flight: bool = False
        self._last_edit_ts: float = 0.0
        self._retry_after_until: float = 0.0
        self._last_html: str = ""
        self._last_state: tuple[str, int | None, int | None] | None = None
        self._frame_idx: int = 0

    def update(
        self,
        status_text: str,
        *,
        step: int | None = None,
        total: int | None = None,
        detail: str = "",
        force: bool = False,
    ) -> bool:
        if self.bot is None or (self.msg_id is None and self.msg is None):
            return False
        combined_status = str(status_text or "")
        if detail:
            combined_status = f"{combined_status} — {detail}" if combined_status else str(detail)

        with self._lock:
            if self._in_flight:
                return False
            now = time.monotonic()
            if self._retry_after_until > 0.0 and now < self._retry_after_until:
                return False
            if (
                not force
                and self._last_edit_ts > 0.0
                and (now - self._last_edit_ts) < self.min_interval_sec
            ):
                return False

            state = (combined_status, step, total)
            if state == self._last_state:
                spinner_idx = (self._frame_idx - 1) % len(self.SPINNER_FRAMES) if self._frame_idx > 0 else 0
            else:
                spinner_idx = self._frame_idx % len(self.SPINNER_FRAMES)
            spinner = self.SPINNER_FRAMES[spinner_idx]
            html_text = _render_progress_html(
                self.title,
                combined_status,
                spinner=spinner,
                step=step,
                total=total,
            )
            if html_text == self._last_html:
                return False

            cur_msg = self.msg
            cur_msg_id = self.msg_id
            self._in_flight = True

        res: Any = None
        retry_sec: float | None = None
        ok = False
        try:
            res = safe_edit_text(
                self.bot,
                self.chat_id,
                html_text,
                reply_markup=self.reply_markup,
                msg=cur_msg,
                msg_id=cur_msg_id,
            )
            ok = True
        except Exception as exc:
            log.debug("ProgressAnimator.update suppressed error: %s", exc)
            m_ra = _RETRY_AFTER_RE.search(str(exc))
            if m_ra:
                try:
                    retry_sec = max(0.5, min(60.0, float(m_ra.group(1))))
                except ValueError:
                    retry_sec = None
        finally:
            done_ts = time.monotonic()
            with self._lock:
                self._in_flight = False
                if ok:
                    self._last_edit_ts = done_ts
                    self._last_html = html_text
                    if state != self._last_state:
                        self._frame_idx += 1
                        self._last_state = state
                    if res is not None:
                        new_mid = getattr(res, "message_id", None)
                        if new_mid is not None:
                            self.msg = res
                            self.msg_id = new_mid
                elif retry_sec is not None:
                    self._retry_after_until = max(self._retry_after_until, done_ts + retry_sec)
                    self._last_edit_ts = max(self._last_edit_ts, done_ts + retry_sec)
        return ok


def edit_progress_status(
    bot: Any,
    chat_id: int,
    msg_id: int | None,
    title: str,
    status_text: str,
    *,
    msg: Any = None,
    step: int | None = None,
    total: int | None = None,
    reply_markup: Any = None,
) -> bool:
    """Однократное обновление статуса прогресса поверх существующего сообщения (photo или text)."""
    if bot is None or (msg_id is None and msg is None):
        return False
    html_text = _render_progress_html(
        title,
        status_text,
        spinner=_PROGRESS_SPINNER_FRAMES[0],
        step=step,
        total=total,
    )
    try:
        safe_edit_text(
            bot,
            chat_id,
            html_text,
            reply_markup=reply_markup,
            msg=msg,
            msg_id=msg_id,
        )
        return True
    except Exception as exc:
        log.debug("edit_progress_status suppressed error: %s", exc)
        return False


# ============================================================================
# Общие константы и чистые хелперы Telegram UI (реэкспортируются controller.py)
# ============================================================================

import hashlib as _hashlib

_OFFERS_PER_PAGE = 6
_CHATS_PER_PAGE = 6
_PLUGINS_PER_PAGE = 6
_RULES_PER_PAGE = 6
_BL_PER_PAGE = 6
_PLUGIN_MAX_BYTES = 2 * 1024 * 1024
_PLUGIN_FILENAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}\.py$")
_BUMP_INTERVAL_PRESETS: tuple[int, ...] = (60, 120, 240, 360)
_FSM_TTL_SEC = 600.0
_SECRET_INLINE_RE = re.compile(
    r"""(?i)(session|sid|api[_-]?key|token|authorization|cookie)\s*[:=]\s*[^\s;,"']+"""
)
_BOT_URL_TOKEN_RE = re.compile(r"/bot\d+:[A-Za-z0-9_-]{8,}")
_UUID_LIKE_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_TOGGLE_KEY_MAP: dict[str, str] = {
    "eo": "eternal_online",
    "ab": "auto_bump",
    "ar": "auto_reply",
    "arest": "auto_restore",
    "adis": "auto_disable",
    "arev": "auto_review_reply",
    "aresp": "auto_responder",
    "nm": "notify_messages",
    "no": "notify_orders",
    "nr": "notify_reviews",
    "ne": "notify_errors",
}

_FALLBACK_CACHE_LOCK = threading.RLock()


def _esc(val: Any) -> str:
    return _html.escape(str(val if val is not None else ""), quote=True)


def _fmt_price_rub(offer_or_val: Any) -> str:
    """Форматирует цену в рублях без обнуления субрублёвых цен (0.15 ₽, 24.8 ₽, 1210 ₽)."""
    val = 0.0
    if isinstance(offer_or_val, dict):
        raw_price = offer_or_val.get("price")
        try:
            val = float(raw_price) if raw_price is not None and raw_price != "" else 0.0
        except (TypeError, ValueError):
            val = 0.0
        if not math.isfinite(val) or val <= 0.0:
            raw_base = offer_or_val.get("basePrice")
            if raw_base is not None and raw_base != "":
                try:
                    base_num = float(raw_base)
                    if math.isfinite(base_num) and base_num > 0.0:
                        val = base_num / 100.0
                except (TypeError, ValueError):
                    pass
    else:
        try:
            val = float(offer_or_val) if offer_or_val is not None and offer_or_val != "" else 0.0
        except (TypeError, ValueError):
            val = 0.0

    if not math.isfinite(val) or val <= 0.0:
        return "0 ₽"
    if 0.0 < val < 1.0:
        formatted = f"{val:.4f}".rstrip("0").rstrip(".")
        if not formatted or formatted == "0":
            formatted = f"{val:.6f}".rstrip("0").rstrip(".")
        return f"{formatted} ₽"
    if abs(val - round(val)) < 1e-6:
        return f"{int(round(val))} ₽"
    return f"{val:.2f}".rstrip("0").rstrip(".") + " ₽"


def _trim_text(val: Any, limit: int, *, single_line: bool = True) -> str:
    """Обрезает текст по границе слова с аккуратным многоточием без разрыва слов."""
    raw = str(val if val is not None else "")
    s = " ".join(raw.split()) if single_line else raw.strip()
    if limit <= 0 or len(s) <= limit:
        return s
    if limit == 1:
        return "…"
    cut = s[: limit - 1]
    sep = max(cut.rfind(" "), cut.rfind("\n"))
    if sep >= max(1, int((limit - 1) * 0.5)):
        cut = cut[:sep]
    cut = cut.rstrip(" ,;:-—–./\n")
    return f"{cut}…" if cut else f"{s[: limit - 1]}…"


def _btn(text: str, callback_data: str, style: str | None = None) -> Any:
    """Создаёт InlineKeyboardButton с проверкой 64 байт и безопасной поддержкой Bot API 9.4+ style."""
    return make_button(text, callback_data=callback_data, style=style)


def _url_btn(text: str, url: str) -> Any:
    return make_button(text, url=url)


def _truncate_html(text: str, limit: int = 4096) -> str:
    """Делегирует обрезку HTML в единый UTF-16-совместимый движок truncate_tg_html."""
    return truncate_tg_html(text, max_len=limit)


def _short_cb_key(raw: str) -> str:
    return _hashlib.sha1(str(raw).encode("utf-8")).hexdigest()[:10]


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        if val is None or val == "":
            return default
        return int(float(val))
    except (TypeError, ValueError):
        return default


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        if val is None or val == "":
            return default
        res = float(val)
        return res if math.isfinite(res) else default
    except (TypeError, ValueError):
        return default


def _redact_secrets(text: str) -> str:
    s = str(text or "")
    for env_key in ("STARVELL_API_KEY", "STARVELL_SESSION", "STARVELL_SID", "TG_BOT_TOKEN"):
        secret = (os.environ.get(env_key) or "").strip()
        if len(secret) >= 6 and secret in s:
            s = s.replace(secret, mask_secret(secret))
    s = _BOT_URL_TOKEN_RE.sub("/bot***", s)
    s = _SECRET_INLINE_RE.sub(lambda m: f"{m.group(1)}=***", s)
    return s


def _sanitize_pycompile_error(exc: Exception, display_name: str) -> str:
    """Извлекает безопасное описание синтаксической ошибки без внутренних путей ФС."""
    inner = getattr(exc, "exc_value", None)
    if isinstance(inner, SyntaxError):
        msg = inner.msg or "Синтаксическая ошибка"
        lineno = getattr(inner, "lineno", None)
        if lineno:
            return f"{display_name}, строка {lineno}: {msg}"
        return f"{display_name}: {msg}"
    raw = str(exc)
    raw = re.sub(r'File "[^"]+"', f'File "{display_name}"', raw)
    raw = re.sub(r"""/[^\s:"']+\.py""", display_name, raw)
    return _trim_text(_redact_secrets(raw), 240)


class _TTLStateStore(dict):
    """Потокобезопасное FSM-хранилище с TTL и изоляцией по (chat_id, user_id),
    обратно совместимое с dict-интерфейсом по chat_id."""

    def __init__(self, default_ttl: float = _FSM_TTL_SEC) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._default_ttl = float(default_ttl)
        self._entries: dict[tuple[int, int] | int, tuple[str, float]] = {}

    def _prune_locked(self, now: float) -> None:
        expired = [k for k, (_, exp) in self._entries.items() if exp <= now]
        for k in expired:
            self._entries.pop(k, None)

    def set_state(self, chat_id: int, user_id: int | None, state: str, ttl: float | None = None) -> None:
        exp = time.monotonic() + (self._default_ttl if ttl is None else float(ttl))
        uid = chat_id if user_id is None else user_id
        with self._lock:
            self._prune_locked(time.monotonic())
            self._entries[(chat_id, uid)] = (str(state), exp)
            self._entries.pop(chat_id, None)

    def get_state(self, chat_id: int, user_id: int | None = None) -> str | None:
        now = time.monotonic()
        with self._lock:
            self._prune_locked(now)
            if user_id is not None:
                item = self._entries.get((chat_id, user_id))
                if item is not None:
                    return item[0]
                legacy = self._entries.get(chat_id)
                return legacy[0] if legacy is not None else None
            item = self._entries.get((chat_id, chat_id))
            if item is not None:
                return item[0]
            legacy = self._entries.get(chat_id)
            if legacy is not None:
                return legacy[0]
            for k, v in self._entries.items():
                if isinstance(k, tuple) and k[0] == chat_id:
                    return v[0]
            return None

    def clear_state(self, chat_id: int, user_id: int | None = None) -> bool:
        removed = False
        with self._lock:
            if user_id is not None:
                if self._entries.pop((chat_id, user_id), None) is not None:
                    removed = True
                if self._entries.pop(chat_id, None) is not None:
                    removed = True
            else:
                if self._entries.pop(chat_id, None) is not None:
                    removed = True
                to_del = [k for k in self._entries if isinstance(k, tuple) and k[0] == chat_id]
                for k in to_del:
                    self._entries.pop(k, None)
                    removed = True
        return removed

    def __setitem__(self, key: Any, value: Any) -> None:
        exp = time.monotonic() + self._default_ttl
        with self._lock:
            if isinstance(key, tuple) and len(key) == 2:
                self._entries[(int(key[0]), int(key[1]))] = (str(value), exp)
            else:
                cid = int(key)
                self._entries[(cid, cid)] = (str(value), exp)

    def get(self, key: Any, default: Any = None) -> Any:
        if isinstance(key, tuple) and len(key) == 2:
            res = self.get_state(int(key[0]), int(key[1]))
        else:
            res = self.get_state(int(key), None)
        return default if res is None else res

    def __getitem__(self, key: Any) -> str:
        val = self.get(key, None)
        if val is None:
            raise KeyError(key)
        return val

    def __contains__(self, key: object) -> bool:
        try:
            return self.get(key, None) is not None
        except Exception:
            return False

    def pop(self, key: Any, default: Any = None) -> Any:
        prev = self.get(key, None)
        if isinstance(key, tuple) and len(key) == 2:
            self.clear_state(int(key[0]), int(key[1]))
        else:
            self.clear_state(int(key), None)
        return default if prev is None else prev

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

"""UI Kit для Starvell Cardinal: OLED-карточки Pillow, кнопки Bot API 9.4+ style, переходы photo↔text."""
from __future__ import annotations

import datetime as _dt
import hashlib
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

from cardinal.core.env import redact_secrets as _env_redact_secrets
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
    "render_profile_banner",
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
_BLADE_MASK_CACHE_MAX = 8
_BLADE_MASK_CACHE: OrderedDict[tuple[int, int, int, int], tuple[Any, Any, Any]] = OrderedDict()
_BLADE_BASE_CACHE_MAX = 12
_BLADE_BASE_CACHE: OrderedDict[tuple[str, int, int, int, int, int], Any] = OrderedDict()
_SECTION_BANNER_CACHE_MAX = 24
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
    """Рендерит нативный Retina 1280x720 Split Blade («Скошенная шторка») Luxury Dashboard-баннер."""
    del clean_table_title, clean_table_headers, clean_kv_title, clean_footer  # Zero clutter on Split Blade
    from PIL import Image, ImageDraw

    width = _BANNER_WIDTH
    height = _BANNER_HEIGHT

    f_title_xl = _get_font(44, bold=True)
    if _is_legacy_bitmap_font(f_title_xl):
        return None

    canvas, meta = _load_split_blade_base(bg_theme, width, height, fallback_emerald=False)
    if canvas is None:
        return None

    accent_hex = str(meta.get("accent", "#E2C275"))
    gold_rgb = (226, 194, 117)
    blade_top_x = int(meta.get("blade_top_x", 568))
    zone_x0 = blade_top_x + 32
    zone_x1 = _BLADE_ZONE_X1
    zone_w = zone_x1 - zone_x0

    resolved_kicker = (clean_subtitle or _sanitize_card_text(meta.get("subtitle", ""))).upper()

    f_title_lg = _get_font(38, bold=True)
    f_title_md = _get_font(32, bold=True)
    f_kicker = _get_font(17, bold=True)
    f_badge = _get_font(19, bold=True)
    f_alert_t = _get_font(20, bold=True)
    f_alert_b = _get_font(16, bold=False)

    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)

    # Автоподбор шрифта заголовка в пределах zone_w
    f_title = f_title_xl
    if _text_width(od, clean_title, f_title) > zone_w:
        f_title = f_title_lg
    if _text_width(od, clean_title, f_title) > zone_w:
        f_title = f_title_md
    title_fit = _truncate_px(od, clean_title, f_title, zone_w)
    _, title_t, _, title_h = _text_metrics(od, title_fit, f_title)

    # Сбор реальных HUD-строк (до 4, без фабрикации)
    hud_rows = _collect_hud_rows(table_rows, kv_rows, max_rows=4)
    alert_text_single = " ".join(ln.strip() for ln in alert_lines if ln.strip())
    has_alert = bool(clean_alert_title or alert_text_single)

    # Расчёт вертикального ритма
    cur_y = 64
    kicker_y = cur_y
    if resolved_kicker:
        cur_y += 30

    title_y = int(round(cur_y - title_t))
    cur_y += max(44, title_h) + 18

    badge_info: tuple[tuple[int, int, int, int], str, str] | None = None
    if clean_badge:
        badge_info = _draw_status_pill_overlay(
            od,
            zone_x0,
            cur_y,
            clean_badge,
            f_badge,
            badge_color,
            zone_w,
            pill_h=42,
        )
        cur_y += 42 + 24
    else:
        cur_y += 8

    # Тонкий золотой hairline разделитель под шапкой
    divider_y = cur_y
    od.line([zone_x0, divider_y, zone_x1, divider_y], fill=(218, 190, 134, 65), width=1)
    od.line([zone_x0, divider_y, zone_x0 + 84, divider_y], fill=(gold_rgb[0], gold_rgb[1], gold_rgb[2], 225), width=2)
    cur_y = divider_y + 20

    # Опциональная компактная плашка предупреждения (ТОЛЬКО если alert_title или alert_body заданы)
    alert_box: list[int] | None = None
    if has_alert:
        alert_h = 56
        alert_box = [zone_x0, cur_y, zone_x1, cur_y + alert_h]
        ar, ag, ab = _hex_to_rgb(_lift_banner_color(alert_color))
        od.rounded_rectangle(
            alert_box,
            radius=14,
            fill=(10, 22, 18, 210),
            outline=(ar, ag, ab, 175),
            width=1,
        )
        od.rounded_rectangle(
            [alert_box[0] + 1, alert_box[1] + 1, alert_box[2] - 1, alert_box[3] - 1],
            radius=13,
            fill=(ar, ag, ab, 34),
        )
        od.rounded_rectangle(
            [alert_box[0] + 6, alert_box[1] + 10, alert_box[0] + 11, alert_box[3] - 10],
            radius=3,
            fill=(ar, ag, ab, 240),
        )
        cur_y += alert_h + 18

    # Разделители между табличными HUD-строками
    avail_h = max(60, (height - 56) - cur_y)
    row_h = min(84, max(58, avail_h // max(1, len(hud_rows)))) if hud_rows else 0
    rows_start_y = cur_y
    if hud_rows:
        _draw_hud_rows_overlay(od, zone_x0, zone_x1, rows_start_y, row_h, len(hud_rows))

    # Композитинг overlay поверх Split Blade базы
    canvas_prev = canvas
    canvas = Image.alpha_composite(canvas_prev, overlay)
    canvas_prev.close()
    overlay.close()
    draw = ImageDraw.Draw(canvas)

    # Текстовый слой
    if resolved_kicker:
        kicker_fit = _truncate_px(draw, resolved_kicker, f_kicker, zone_w)
        draw.text((zone_x0, kicker_y + 1), kicker_fit, font=f_kicker, fill=(2, 12, 8, 160))
        draw.text((zone_x0, kicker_y), kicker_fit, font=f_kicker, fill=accent_hex)

    draw.text((zone_x0, title_y + 3), title_fit, font=f_title, fill=(2, 12, 8, 185))
    draw.text((zone_x0, title_y), title_fit, font=f_title, fill="#FFFFFF")

    if badge_info is not None:
        (bx0, by0, bx1, by1), badge_fit, lifted_badge = badge_info
        draw_status_dot(draw, bx0 + 22, (by0 + by1) / 2.0, 5.5, fill=lifted_badge)
        badge_txt_col = _blend_hex(lifted_badge, "#FFFFFF", 0.74)
        _draw_centered_text(draw, bx0 + 38, by0, by1, badge_fit, f_badge, badge_txt_col)

    if alert_box is not None:
        lifted_alert = _lift_banner_color(alert_color)
        icon_cy = (alert_box[1] + alert_box[3]) / 2.0
        draw_warning_icon(
            draw,
            alert_box[0] + 30,
            icon_cy,
            10.5,
            fill=lifted_alert,
            inner_fill="#091511",
        )
        tx = alert_box[0] + 52
        t_max_w = max(140, alert_box[2] - tx - 14)
        if clean_alert_title and alert_text_single:
            t_fit = _truncate_px(draw, clean_alert_title, f_alert_t, t_max_w)
            b_fit = _truncate_px(draw, alert_text_single, f_alert_b, t_max_w)
            draw.text((tx, alert_box[1] + 6), t_fit, font=f_alert_t, fill=lifted_alert)
            draw.text((tx, alert_box[1] + 31), b_fit, font=f_alert_b, fill="#D8EAE2")
        elif clean_alert_title:
            t_fit = _truncate_px(draw, clean_alert_title, f_alert_t, t_max_w)
            _draw_centered_text(draw, tx, alert_box[1], alert_box[3], t_fit, f_alert_t, lifted_alert)
        else:
            b_fit = _truncate_px(draw, alert_text_single, f_alert_b, t_max_w)
            _draw_centered_text(draw, tx, alert_box[1], alert_box[3], b_fit, f_alert_b, "#D8EAE2")

    if hud_rows:
        _draw_hud_rows_text(draw, zone_x0, zone_x1, rows_start_y, row_h, hud_rows)

    out_rgb = canvas.convert("RGB")
    canvas.close()
    buf = io.BytesIO()
    out_rgb.save(buf, format="JPEG", quality=88, subsampling=0, optimize=True)
    out_rgb.close()
    return buf.getvalue()


def render_section_banner(
    *,
    brand: str = "STARVELL CARDINAL",
    title: str = "Starvell",
    badge_text: str = "",
    subtitle: str = "",
    badge_tone: str = "accent",
    bg_theme: str = "cardinal",
    footer_text: str = "",
    rows: Sequence[tuple[Any, ...]] = (),
) -> bytes | None:
    """Рендерит нативный Retina 1280x720 Split Blade luxury-баннер подменю с опциональными HUD-строками."""
    rows_key = tuple(tuple(str(c) for c in r) for r in (rows or ()))
    cache_key = (
        str(bg_theme or ""),
        str(brand or ""),
        str(title or ""),
        str(badge_text or ""),
        str(subtitle or ""),
        str(badge_tone or ""),
        str(footer_text or ""),
        rows_key,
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

    f_brand_sm = _get_font(18, bold=True)
    if _is_legacy_bitmap_font(f_brand_sm):
        return None

    width = _BANNER_WIDTH
    height = _BANNER_HEIGHT

    canvas, meta = _load_split_blade_base(bg_theme, width, height, fallback_emerald=True)
    if canvas is None:
        return None

    accent_hex = str(meta.get("accent", "#E2C275"))
    gold_rgb = (226, 194, 117)
    blade_top_x = int(meta.get("blade_top_x", 568))
    zone_x0 = blade_top_x + 32
    zone_x1 = _BLADE_ZONE_X1
    zone_w = zone_x1 - zone_x0

    clean_brand = _sanitize_card_text(brand).upper()
    clean_title = _sanitize_card_text(title) or "Starvell"
    clean_sub = _sanitize_card_text(subtitle)
    clean_badge = _sanitize_card_text(badge_text)
    badge_color = _resolve_badge_tone_color(badge_tone, accent_hex=accent_hex)

    hud_rows = _collect_hud_rows(rows or (), (), max_rows=4)

    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)

    if hud_rows:
        # Режим с реальными HUD-строками (1-4 строки под золотым hairline)
        f_title_a = _get_font(54, bold=True)
        f_title_b = _get_font(44, bold=True)
        f_title_c = _get_font(36, bold=True)
        f_sub = _get_font(20, bold=False)
        f_badge = _get_font(20, bold=True)

        f_title = f_title_a
        if _text_width(od, clean_title, f_title) > zone_w:
            f_title = f_title_b
        if _text_width(od, clean_title, f_title) > zone_w:
            f_title = f_title_c
        title_fit = _truncate_px(od, clean_title, f_title, zone_w)
        _, title_t, _, title_h = _text_metrics(od, title_fit, f_title)

        cur_y = 66
        bar_y = cur_y
        od.rounded_rectangle(
            [zone_x0, bar_y, zone_x0 + 64, bar_y + 3],
            radius=2,
            fill=(gold_rgb[0], gold_rgb[1], gold_rgb[2], 230),
        )
        cur_y += 16

        brand_y = cur_y
        if clean_brand:
            cur_y += 28

        title_y = int(round(cur_y - title_t))
        cur_y += max(44, title_h) + 16

        sub_lines = _wrap_text_px(od, clean_sub, f_sub, zone_w, max_lines=1) if clean_sub else []
        sub_y0 = cur_y
        if sub_lines:
            cur_y += 30

        badge_info: tuple[tuple[int, int, int, int], str, str] | None = None
        if clean_badge:
            badge_info = _draw_status_pill_overlay(
                od,
                zone_x0,
                cur_y,
                clean_badge,
                f_badge,
                badge_color,
                zone_w,
                pill_h=44,
            )
            cur_y += 44 + 24
        else:
            cur_y += 10

        divider_y = cur_y
        od.line([zone_x0, divider_y, zone_x1, divider_y], fill=(218, 190, 134, 65), width=1)
        od.line([zone_x0, divider_y, zone_x0 + 84, divider_y], fill=(gold_rgb[0], gold_rgb[1], gold_rgb[2], 225), width=2)
        rows_start_y = divider_y + 18

        avail_h = max(60, (height - 56) - rows_start_y)
        row_h = min(84, max(58, avail_h // max(1, len(hud_rows))))
        _draw_hud_rows_overlay(od, zone_x0, zone_x1, rows_start_y, row_h, len(hud_rows))

        canvas_prev = canvas
        canvas = Image.alpha_composite(canvas_prev, overlay)
        canvas_prev.close()
        overlay.close()
        draw = ImageDraw.Draw(canvas)

        if clean_brand:
            brand_fit = _truncate_px(draw, clean_brand, f_brand_sm, zone_w)
            draw.text((zone_x0, brand_y + 1), brand_fit, font=f_brand_sm, fill=(2, 12, 8, 160))
            draw.text((zone_x0, brand_y), brand_fit, font=f_brand_sm, fill=accent_hex)

        draw.text((zone_x0, title_y + 3), title_fit, font=f_title, fill=(2, 12, 8, 190))
        draw.text((zone_x0, title_y), title_fit, font=f_title, fill="#FFFFFF")

        if sub_lines:
            draw.text((zone_x0, sub_y0), sub_lines[0], font=f_sub, fill="#B6CCC2")

        if badge_info is not None:
            (bx0, by0, bx1, by1), badge_fit, lifted_badge = badge_info
            draw_status_dot(draw, bx0 + 22, (by0 + by1) / 2.0, 5.5, fill=lifted_badge)
            badge_txt_col = _blend_hex(lifted_badge, "#FFFFFF", 0.74)
            _draw_centered_text(draw, bx0 + 38, by0, by1, badge_fit, f_badge, badge_txt_col)

        _draw_hud_rows_text(draw, zone_x0, zone_x1, rows_start_y, row_h, hud_rows)
    else:
        # Чистый вертикально отцентрированный luxury-заголовок без пустых блоков
        f_brand = _get_font(20, bold=True)
        f_title_xl = _get_font(76, bold=True)
        f_title_lg = _get_font(64, bold=True)
        f_title_md = _get_font(52, bold=True)
        f_title_sm = _get_font(42, bold=True)
        f_sub = _get_font(22, bold=False)
        f_badge = _get_font(24, bold=True)

        f_title = f_title_xl
        if _text_width(od, clean_title, f_title) > zone_w:
            f_title = f_title_lg
        if _text_width(od, clean_title, f_title) > zone_w:
            f_title = f_title_md
        if _text_width(od, clean_title, f_title) > zone_w:
            f_title = f_title_sm
        title_fit = _truncate_px(od, clean_title, f_title, zone_w)
        _, title_t, _, title_vis_h = _text_metrics(od, title_fit, f_title)

        sub_lines = _wrap_text_px(od, clean_sub, f_sub, zone_w, max_lines=2) if clean_sub else []

        bar_h = 3
        brand_h = 28 if clean_brand else 0
        sub_h = (len(sub_lines) * 32) if sub_lines else 0
        badge_h = 54 if clean_badge else 0

        gap_bar_brand = 16 if clean_brand else 0
        gap_brand_title = 18 if clean_brand else 0
        gap_title_sub = 20 if sub_lines else 0
        gap_to_badge = 30 if clean_badge else 0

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
        cur_y = max(72.0, (height / 2.0) - total_block_h / 2.0)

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

        badge_info_empty: tuple[tuple[int, int, int, int], str, str] | None = None
        if clean_badge:
            badge_info_empty = _draw_status_pill_overlay(
                od,
                zone_x0,
                int(round(cur_y)),
                clean_badge,
                f_badge,
                badge_color,
                zone_w,
                pill_h=badge_h,
            )

        canvas_prev = canvas
        canvas = Image.alpha_composite(canvas_prev, overlay)
        canvas_prev.close()
        overlay.close()
        draw = ImageDraw.Draw(canvas)

        if clean_brand:
            brand_fit = _truncate_px(draw, clean_brand, f_brand, zone_w)
            draw.text((zone_x0, brand_y + 2), brand_fit, font=f_brand, fill=(2, 12, 8, 160))
            draw.text((zone_x0, brand_y), brand_fit, font=f_brand, fill=accent_hex)

        draw.text((zone_x0, title_y + 4), title_fit, font=f_title, fill=(2, 12, 8, 200))
        draw.text((zone_x0, title_y), title_fit, font=f_title, fill="#FFFFFF")

        for idx, sln in enumerate(sub_lines):
            draw.text((zone_x0, sub_y0 + idx * 32), sln, font=f_sub, fill="#B6CCC2")

        if badge_info_empty is not None:
            (bx0, by0, bx1, by1), badge_fit, lifted_badge = badge_info_empty
            draw_status_dot(draw, bx0 + 22, (by0 + by1) / 2.0, 6.0, fill=lifted_badge)
            badge_txt_col = _blend_hex(lifted_badge, "#FFFFFF", 0.72)
            _draw_centered_text(draw, bx0 + 40, by0, by1, badge_fit, f_badge, badge_txt_col)

    out_rgb = canvas.convert("RGB")
    canvas.close()
    buf = io.BytesIO()
    out_rgb.save(buf, format="JPEG", quality=88, subsampling=0, optimize=True)
    out_rgb.close()
    png_bytes = buf.getvalue()
    with _CACHE_LOCK:
        _SECTION_BANNER_CACHE[cache_key] = png_bytes
        _SECTION_BANNER_CACHE.move_to_end(cache_key)
        while len(_SECTION_BANNER_CACHE) > _SECTION_BANNER_CACHE_MAX:
            _SECTION_BANNER_CACHE.popitem(last=False)
    return png_bytes


def render_profile_banner(
    avatar_bytes: bytes | None,
    *,
    username: str = "Starvell",
    subtitle: str = "STARVELL PROFILE",
    badge_text: str = "",
    badge_tone: str = "success",
    bg_theme: str = "accounts",
    rows: Sequence[tuple[Any, ...]] = (),
) -> bytes | None:
    """Рендерит 1280x720 (16:9) Split Blade баннер профиля с круглым аватаром в левой зоне."""
    fallback_badge = str(username or "")

    def _fallback() -> bytes | None:
        return render_section_banner(
            bg_theme=bg_theme,
            title="Профиль",
            badge_text=fallback_badge,
        )

    if not isinstance(avatar_bytes, (bytes, bytearray)) or not avatar_bytes:
        return _fallback()

    avatar_hash = hashlib.blake2b(avatar_bytes, digest_size=16).hexdigest()
    rows_key = tuple(tuple(str(c) for c in r) for r in (rows or ()))
    cache_key = (
        avatar_hash,
        str(bg_theme or ""),
        str(username or ""),
        str(subtitle or ""),
        str(badge_text or ""),
        str(badge_tone or ""),
        rows_key,
    )
    with _CACHE_LOCK:
        cached = _PROFILE_BANNER_CACHE.get(cache_key)
        if cached is not None:
            _PROFILE_BANNER_CACHE.move_to_end(cache_key)
            return cached

    try:
        from PIL import Image, ImageDraw, ImageFilter
    except Exception:
        return _fallback()

    f_brand_sm = _get_font(18, bold=True)
    if _is_legacy_bitmap_font(f_brand_sm):
        return _fallback()

    width = _BANNER_WIDTH
    height = _BANNER_HEIGHT
    to_close: list[Any] = []

    try:
        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)

        with Image.open(io.BytesIO(avatar_bytes)) as raw_av:
            av_rgba = raw_av.convert("RGBA")
        to_close.append(av_rgba)

        aw, ah = av_rgba.size
        if aw <= 0 or ah <= 0:
            return _fallback()

        avatar_d = 376
        avatar_r = avatar_d // 2
        cx = 285
        cy = 360

        side = min(aw, ah)
        crop_left = (aw - side) // 2
        crop_top = (ah - side) // 2
        av_sq = av_rgba.crop((crop_left, crop_top, crop_left + side, crop_top + side))
        to_close.append(av_sq)

        av_resized = av_sq.resize((avatar_d, avatar_d), resample)
        to_close.append(av_resized)

        # Backing circle so transparent PNG avatars stay crisp on the dark emerald backdrop
        av_plate = Image.new("RGBA", (avatar_d, avatar_d), (10, 26, 20, 255))
        to_close.append(av_plate)
        av_opaque = Image.alpha_composite(av_plate, av_resized)
        to_close.append(av_opaque)

        ss = 2
        hi_d = avatar_d * ss
        hi_mask = Image.new("L", (hi_d, hi_d), 0)
        to_close.append(hi_mask)
        ImageDraw.Draw(hi_mask).ellipse([0, 0, hi_d - 1, hi_d - 1], fill=255)
        circ_mask = hi_mask.resize((avatar_d, avatar_d), resample)
        to_close.append(circ_mask)

        canvas, meta = _load_split_blade_base(bg_theme, width, height, fallback_emerald=True)
        if canvas is None:
            return _fallback()
        to_close.append(canvas)

        # Soft dark drop-shadow behind avatar
        shadow_raw = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        to_close.append(shadow_raw)
        sd = ImageDraw.Draw(shadow_raw)
        shadow_r = avatar_r + 14
        sd.ellipse(
            [cx - shadow_r, cy + 10 - shadow_r, cx + shadow_r, cy + 10 + shadow_r],
            fill=(2, 10, 8, 175),
        )
        shadow_blur = shadow_raw.filter(ImageFilter.GaussianBlur(radius=22))
        to_close.append(shadow_blur)

        canvas_shadowed = Image.alpha_composite(canvas, shadow_blur)
        to_close.append(canvas_shadowed)
        canvas = canvas_shadowed

        # Composite circular avatar at (cx, cy)
        canvas.paste(av_opaque, (cx - avatar_r, cy - avatar_r), circ_mask)

        # 2x supersampled champagne-gold (#E2C275, width 5) ring + inner dark hairline (#0A1A14)
        ring_pad = 24
        ring_box = avatar_d + ring_pad * 2
        hi_ring_box = ring_box * ss
        hi_ring = Image.new("RGBA", (hi_ring_box, hi_ring_box), (0, 0, 0, 0))
        to_close.append(hi_ring)
        rd = ImageDraw.Draw(hi_ring)
        pad_hi = ring_pad * ss
        # Subtle outer gold glow
        rd.ellipse(
            [pad_hi - 8, pad_hi - 8, pad_hi + hi_d + 8, pad_hi + hi_d + 8],
            outline=(226, 194, 117, 68),
            width=10,
        )
        # Main champagne-gold ring (#E2C275, width 5 at 1x -> 10 at 2x)
        rd.ellipse(
            [pad_hi - 5, pad_hi - 5, pad_hi + hi_d + 5, pad_hi + hi_d + 5],
            outline=(226, 194, 117, 245),
            width=10,
        )
        # Inner dark hairline (#0A1A14, width 2 at 1x -> 4 at 2x)
        rd.ellipse(
            [pad_hi + 2, pad_hi + 2, pad_hi + hi_d - 2, pad_hi + hi_d - 2],
            outline=(10, 26, 20, 240),
            width=4,
        )
        ring_layer = hi_ring.resize((ring_box, ring_box), resample)
        to_close.append(ring_layer)

        ring_full = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        to_close.append(ring_full)
        ring_full.paste(ring_layer, (cx - avatar_r - ring_pad, cy - avatar_r - ring_pad))
        canvas_ringed = Image.alpha_composite(canvas, ring_full)
        to_close.append(canvas_ringed)
        canvas = canvas_ringed

        # Right Zone Split Blade Typography (matching render_section_banner)
        accent_hex = str(meta.get("accent", "#E2C275"))
        gold_rgb = (226, 194, 117)
        blade_top_x = int(meta.get("blade_top_x", 614))
        zone_x0 = blade_top_x + 32
        zone_x1 = _BLADE_ZONE_X1
        zone_w = zone_x1 - zone_x0

        clean_brand = _sanitize_card_text("STARVELL CARDINAL").upper()
        clean_title = _sanitize_card_text(username) or "Starvell"
        clean_sub = _sanitize_card_text(subtitle)
        clean_badge = _sanitize_card_text(badge_text)
        badge_color = _resolve_badge_tone_color(badge_tone, accent_hex=accent_hex)
        hud_rows = _collect_hud_rows(rows or (), (), max_rows=3)

        overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        to_close.append(overlay)
        od = ImageDraw.Draw(overlay)

        if hud_rows:
            f_title_a = _get_font(54, bold=True)
            f_title_b = _get_font(44, bold=True)
            f_title_c = _get_font(36, bold=True)
            f_sub = _get_font(20, bold=False)
            f_badge = _get_font(20, bold=True)

            f_title = f_title_a
            if _text_width(od, clean_title, f_title) > zone_w:
                f_title = f_title_b
            if _text_width(od, clean_title, f_title) > zone_w:
                f_title = f_title_c
            title_fit = _truncate_px(od, clean_title, f_title, zone_w)
            _, title_t, _, title_h = _text_metrics(od, title_fit, f_title)

            cur_y = 66
            bar_y = cur_y
            od.rounded_rectangle(
                [zone_x0, bar_y, zone_x0 + 64, bar_y + 3],
                radius=2,
                fill=(gold_rgb[0], gold_rgb[1], gold_rgb[2], 230),
            )
            cur_y += 16

            brand_y = cur_y
            if clean_brand:
                cur_y += 28

            title_y = int(round(cur_y - title_t))
            cur_y += max(44, title_h) + 16

            sub_lines = _wrap_text_px(od, clean_sub, f_sub, zone_w, max_lines=1) if clean_sub else []
            sub_y0 = cur_y
            if sub_lines:
                cur_y += 30

            badge_info: tuple[tuple[int, int, int, int], str, str] | None = None
            if clean_badge:
                badge_info = _draw_status_pill_overlay(
                    od,
                    zone_x0,
                    cur_y,
                    clean_badge,
                    f_badge,
                    badge_color,
                    zone_w,
                    pill_h=44,
                )
                cur_y += 44 + 24
            else:
                cur_y += 10

            divider_y = cur_y
            od.line([zone_x0, divider_y, zone_x1, divider_y], fill=(218, 190, 134, 65), width=1)
            od.line(
                [zone_x0, divider_y, zone_x0 + 84, divider_y],
                fill=(gold_rgb[0], gold_rgb[1], gold_rgb[2], 225),
                width=2,
            )
            rows_start_y = divider_y + 18

            avail_h = max(60, (height - 56) - rows_start_y)
            row_h = min(84, max(58, avail_h // max(1, len(hud_rows))))
            _draw_hud_rows_overlay(od, zone_x0, zone_x1, rows_start_y, row_h, len(hud_rows))

            canvas_comp = Image.alpha_composite(canvas, overlay)
            to_close.append(canvas_comp)
            canvas = canvas_comp
            draw = ImageDraw.Draw(canvas)

            if clean_brand:
                brand_fit = _truncate_px(draw, clean_brand, f_brand_sm, zone_w)
                draw.text((zone_x0, brand_y + 1), brand_fit, font=f_brand_sm, fill=(2, 12, 8, 160))
                draw.text((zone_x0, brand_y), brand_fit, font=f_brand_sm, fill=accent_hex)

            draw.text((zone_x0, title_y + 3), title_fit, font=f_title, fill=(2, 12, 8, 190))
            draw.text((zone_x0, title_y), title_fit, font=f_title, fill="#FFFFFF")

            if sub_lines:
                draw.text((zone_x0, sub_y0), sub_lines[0], font=f_sub, fill="#B6CCC2")

            if badge_info is not None:
                (bx0, by0, bx1, by1), badge_fit, lifted_badge = badge_info
                draw_status_dot(draw, bx0 + 22, (by0 + by1) / 2.0, 5.5, fill=lifted_badge)
                badge_txt_col = _blend_hex(lifted_badge, "#FFFFFF", 0.74)
                _draw_centered_text(draw, bx0 + 38, by0, by1, badge_fit, f_badge, badge_txt_col)

            _draw_hud_rows_text(draw, zone_x0, zone_x1, rows_start_y, row_h, hud_rows)
        else:
            f_brand = _get_font(20, bold=True)
            f_title_xl = _get_font(76, bold=True)
            f_title_lg = _get_font(64, bold=True)
            f_title_md = _get_font(52, bold=True)
            f_title_sm = _get_font(42, bold=True)
            f_sub = _get_font(22, bold=False)
            f_badge = _get_font(24, bold=True)

            f_title = f_title_xl
            if _text_width(od, clean_title, f_title) > zone_w:
                f_title = f_title_lg
            if _text_width(od, clean_title, f_title) > zone_w:
                f_title = f_title_md
            if _text_width(od, clean_title, f_title) > zone_w:
                f_title = f_title_sm
            title_fit = _truncate_px(od, clean_title, f_title, zone_w)
            _, title_t, _, title_vis_h = _text_metrics(od, title_fit, f_title)

            sub_lines = _wrap_text_px(od, clean_sub, f_sub, zone_w, max_lines=2) if clean_sub else []

            bar_h = 3
            brand_h = 28 if clean_brand else 0
            sub_h = (len(sub_lines) * 32) if sub_lines else 0
            badge_h = 54 if clean_badge else 0

            gap_bar_brand = 16 if clean_brand else 0
            gap_brand_title = 18 if clean_brand else 0
            gap_title_sub = 20 if sub_lines else 0
            gap_to_badge = 30 if clean_badge else 0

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
            cur_y = max(72.0, (height / 2.0) - total_block_h / 2.0)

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

            badge_info_empty: tuple[tuple[int, int, int, int], str, str] | None = None
            if clean_badge:
                badge_info_empty = _draw_status_pill_overlay(
                    od,
                    zone_x0,
                    int(round(cur_y)),
                    clean_badge,
                    f_badge,
                    badge_color,
                    zone_w,
                    pill_h=badge_h,
                )

            canvas_comp = Image.alpha_composite(canvas, overlay)
            to_close.append(canvas_comp)
            canvas = canvas_comp
            draw = ImageDraw.Draw(canvas)

            if clean_brand:
                brand_fit = _truncate_px(draw, clean_brand, f_brand, zone_w)
                draw.text((zone_x0, brand_y + 2), brand_fit, font=f_brand, fill=(2, 12, 8, 160))
                draw.text((zone_x0, brand_y), brand_fit, font=f_brand, fill=accent_hex)

            draw.text((zone_x0, title_y + 4), title_fit, font=f_title, fill=(2, 12, 8, 200))
            draw.text((zone_x0, title_y), title_fit, font=f_title, fill="#FFFFFF")

            for idx, sln in enumerate(sub_lines):
                draw.text((zone_x0, sub_y0 + idx * 32), sln, font=f_sub, fill="#B6CCC2")

            if badge_info_empty is not None:
                (bx0, by0, bx1, by1), badge_fit, lifted_badge = badge_info_empty
                draw_status_dot(draw, bx0 + 22, (by0 + by1) / 2.0, 6.0, fill=lifted_badge)
                badge_txt_col = _blend_hex(lifted_badge, "#FFFFFF", 0.72)
                _draw_centered_text(draw, bx0 + 40, by0, by1, badge_fit, f_badge, badge_txt_col)

        out_rgb = canvas.convert("RGB")
        to_close.append(out_rgb)
        buf = io.BytesIO()
        out_rgb.save(buf, format="JPEG", quality=88, subsampling=0, optimize=True)
        out_bytes = buf.getvalue()
    except Exception as exc:
        log.debug("render_profile_banner failed: %s", exc)
        return _fallback()
    finally:
        for im in to_close:
            try:
                im.close()
            except Exception:
                pass

    with _CACHE_LOCK:
        _PROFILE_BANNER_CACHE[cache_key] = out_bytes
        _PROFILE_BANNER_CACHE.move_to_end(cache_key)
        while len(_PROFILE_BANNER_CACHE) > _PROFILE_BANNER_CACHE_MAX:
            _PROFILE_BANNER_CACHE.popitem(last=False)
    return out_bytes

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
            log.warning("frosted render fallback to OLED (%s): %s", bg_theme, exc)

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

    if img.mode != "RGB":
        out_img = img.convert("RGB")
        img.close()
        img = out_img
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88, subsampling=0, optimize=True)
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
    photo: io.BytesIO | str,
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
            if hasattr(photo, "seek"):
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
        bio.name = "dashboard.png" if png_bytes.startswith(b"\x89PNG\r\n\x1a\n") else "dashboard.jpg"
        return bio

    fid_key = _tg_file_id_key(bot, png_bytes)
    cached_fid = _tg_file_id_get(fid_key)

    def _photo_media() -> io.BytesIO | str:
        return cached_fid if cached_fid else _photo_bio()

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
                media = media_cls(media=_photo_media(), caption=safe_caption, parse_mode="HTML")
                res = edit_media_fn(
                    media=media,
                    chat_id=chat_id,
                    message_id=target_mid,
                    reply_markup=reply_markup,
                )
                if fid_key is not None:
                    _tg_file_id_set(fid_key, _extract_tg_file_id(res))
                _remember_msg_kind(chat_id, target_mid, "photo")
                _answer_cb(bot, call_id)
                return res
            except Exception as exc:
                err_low = str(exc).lower()
                if "message is not modified" in err_low:
                    _remember_msg_kind(chat_id, target_mid, "photo")
                    _answer_cb(bot, call_id, "Актуально")
                    return None
                if cached_fid and _is_stale_file_id_error(err_low):
                    _tg_file_id_evict(fid_key)
                    cached_fid = None
                    try:
                        media = media_cls(media=_photo_bio(), caption=safe_caption, parse_mode="HTML")
                        res = edit_media_fn(
                            media=media,
                            chat_id=chat_id,
                            message_id=target_mid,
                            reply_markup=reply_markup,
                        )
                        if fid_key is not None:
                            _tg_file_id_set(fid_key, _extract_tg_file_id(res))
                        _remember_msg_kind(chat_id, target_mid, "photo")
                        _answer_cb(bot, call_id)
                        return res
                    except Exception as exc_stale:
                        err_low = str(exc_stale).lower()
                        if "message is not modified" in err_low:
                            _remember_msg_kind(chat_id, target_mid, "photo")
                            _answer_cb(bot, call_id, "Актуально")
                            return None
                        exc = exc_stale
                if reply_markup is not None and _is_style_rejection(err_low):
                    try:
                        media = media_cls(media=_photo_media(), caption=safe_caption, parse_mode="HTML")
                        res = edit_media_fn(
                            media=media,
                            chat_id=chat_id,
                            message_id=target_mid,
                            reply_markup=strip_markup_styles(reply_markup, strip_copy_text="copy_text" in err_low),
                        )
                        if fid_key is not None:
                            _tg_file_id_set(fid_key, _extract_tg_file_id(res))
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
            _photo_media(),
            safe_caption,
            reply_markup,
            silent=is_replace,
        )
    except Exception as exc:
        err_low = str(exc).lower()
        if cached_fid and _is_stale_file_id_error(err_low):
            _tg_file_id_evict(fid_key)
            cached_fid = None
            try:
                sent = _call_send_photo(
                    send_photo_fn,
                    chat_id,
                    _photo_bio(),
                    safe_caption,
                    reply_markup,
                    silent=is_replace,
                )
            except Exception as exc_stale:
                exc = exc_stale
                err_low = str(exc).lower()
            else:
                if fid_key is not None:
                    _tg_file_id_set(fid_key, _extract_tg_file_id(sent))
                _remember_msg_kind(chat_id, getattr(sent, "message_id", None), "photo")
                if target_mid is not None and sent is not None:
                    _delete_msg(bot, chat_id, target_mid)
                _answer_cb(bot, call_id)
                return sent
        if reply_markup is not None and _is_style_rejection(err_low):
            stripped_markup = strip_markup_styles(reply_markup)
            try:
                sent = _call_send_photo(
                    send_photo_fn,
                    chat_id,
                    _photo_media(),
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

    if fid_key is not None:
        _tg_file_id_set(fid_key, _extract_tg_file_id(sent))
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
_RICH_PRE_BLOCK_RE = re.compile(r"<pre\b[^>]*>.*?</pre>", re.IGNORECASE | re.DOTALL)
_RICH_BR_TAG_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_RICH_BR_NL_DEDUP_RE = re.compile(r"(?:<br\s*/?>[ \t]*\n|\n[ \t]*<br\s*/?>)", re.IGNORECASE)
_RICH_NL_BEFORE_BLOCK_RE = re.compile(
    r"\n+(?=[ \t]*(?:</?(?:blockquote|table|thead|tbody|tfoot|tr|td|th|hr|img|p)\b[^>]*>|\x00PRE_\d+\x00))",
    re.IGNORECASE,
)
_RICH_NL_AFTER_BLOCK_RE = re.compile(
    r"(</?(?:blockquote|table|thead|tbody|tfoot|tr|td|th|hr|img|p)\b[^>]*>|\x00PRE_\d+\x00)[ \t]*\n+",
    re.IGNORECASE,
)
_RICH_TABLE_RE = re.compile(r"<table\b[^>]*>(.*?)</table>", re.IGNORECASE | re.DOTALL)
_RICH_TR_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.IGNORECASE | re.DOTALL)
_RICH_CELL_RE = re.compile(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", re.IGNORECASE | re.DOTALL)
_RICH_LEFTOVER_TAG_RE = re.compile(
    r"</?(?:table|thead|tbody|tfoot|tr|td|th|hr|img|br)\b[^>]*>", re.IGNORECASE
)
_RICH_MULTI_NL_RE = re.compile(r"\n{3,}")

_TG_RICH_TIMEOUT_SEC = 15
_TG_RICH_SESSION_LOCK = threading.Lock()
_TG_RICH_SESSION: Any = None

_TG_FILE_ID_CACHE_LOCK = threading.RLock()
_TG_FILE_ID_CACHE_MAX = 128
_TG_FILE_ID_CACHE: OrderedDict[tuple[str, str], str] = OrderedDict()


def _tg_file_id_key(bot: Any, photo_bytes: bytes | None) -> tuple[str, str] | None:
    if not photo_bytes or not isinstance(photo_bytes, (bytes, bytearray)):
        return None
    tok = _get_real_bot_token(bot)
    if tok is None:
        return None
    return (tok.split(":", 1)[0], hashlib.sha256(photo_bytes).hexdigest())


def _tg_file_id_get(key: tuple[str, str] | None) -> str | None:
    if key is None:
        return None
    with _TG_FILE_ID_CACHE_LOCK:
        val = _TG_FILE_ID_CACHE.get(key)
        if val is not None:
            _TG_FILE_ID_CACHE.move_to_end(key)
        return val


def _tg_file_id_set(key: tuple[str, str] | None, file_id: str | None) -> None:
    if key is None or not file_id or not isinstance(file_id, str):
        return
    with _TG_FILE_ID_CACHE_LOCK:
        _TG_FILE_ID_CACHE[key] = file_id
        _TG_FILE_ID_CACHE.move_to_end(key)
        while len(_TG_FILE_ID_CACHE) > _TG_FILE_ID_CACHE_MAX:
            _TG_FILE_ID_CACHE.popitem(last=False)


def _tg_file_id_evict(key: tuple[str, str] | None) -> None:
    if key is None:
        return
    with _TG_FILE_ID_CACHE_LOCK:
        _TG_FILE_ID_CACHE.pop(key, None)


def _extract_tg_file_id(res: Any) -> str | None:
    """Извлекает file_id наибольшего фото из ответа Telegram (Message, dict, Bot API 10.2+ rich_message)."""
    if res is None or isinstance(res, bool):
        return None

    def _from_photo_list(photos: Any) -> str | None:
        if isinstance(photos, (list, tuple)) and photos:
            last = photos[-1]
            if isinstance(last, dict):
                fid = last.get("file_id")
                return fid if isinstance(fid, str) and fid else None
            fid = getattr(last, "file_id", None)
            return fid if isinstance(fid, str) and fid else None
        return None

    def _from_media_container(media_obj: Any) -> str | None:
        if media_obj is None:
            return None
        if isinstance(media_obj, (list, tuple)):
            for item in media_obj:
                fid = _from_media_container(item)
                if fid:
                    return fid
            return None
        if isinstance(media_obj, dict):
            fid = _from_photo_list(media_obj.get("photo"))
            if fid:
                return fid
            direct = media_obj.get("file_id")
            if isinstance(direct, str) and direct:
                return direct
            nested = media_obj.get("media")
            if nested is not None and nested is not media_obj:
                return _from_media_container(nested)
            return None
        fid = _from_photo_list(getattr(media_obj, "photo", None))
        if fid:
            return fid
        direct = getattr(media_obj, "file_id", None)
        if isinstance(direct, str) and direct:
            return direct
        nested = getattr(media_obj, "media", None)
        if nested is not None and nested is not media_obj:
            return _from_media_container(nested)
        return None

    if isinstance(res, dict):
        fid = _from_photo_list(res.get("photo"))
        if fid:
            return fid
        rm = res.get("rich_message")
        if isinstance(rm, dict):
            fid = _from_media_container(rm.get("media"))
            if fid:
                return fid
        return _from_media_container(res.get("media"))

    fid = _from_photo_list(getattr(res, "photo", None))
    if fid:
        return fid
    rm = getattr(res, "rich_message", None)
    if rm is not None:
        rm_media = rm.get("media") if isinstance(rm, dict) else getattr(rm, "media", None)
        fid = _from_media_container(rm_media)
        if fid:
            return fid
    return _from_media_container(getattr(res, "media", None))


def _is_stale_file_id_error(err_low: str) -> bool:
    return (
        "wrong file identifier" in err_low
        or "wrong remote file identifier" in err_low
        or "file_id" in err_low
        or "invalid file" in err_low
        or "bad file" in err_low
        or "failed to get http url content" in err_low
    )


def _normalize_rich_html_newlines(html: str) -> str:
    """Нормализует \n -> <br/> для Telegram Rich Message HTML без порчи <pre> и блочных тегов."""
    if not html:
        return ""
    text = str(html).replace("\r\n", "\n").replace("\r", "\n")
    pre_blocks: list[str] = []

    def _stash_pre(m: re.Match[str]) -> str:
        idx = len(pre_blocks)
        pre_blocks.append(m.group(0))
        return f"\x00PRE_{idx}\x00"

    text = _RICH_PRE_BLOCK_RE.sub(_stash_pre, text)
    while True:
        deduped = _RICH_BR_NL_DEDUP_RE.sub("<br/>", text)
        if deduped == text:
            break
        text = deduped
    text = _RICH_NL_BEFORE_BLOCK_RE.sub("", text)
    text = _RICH_NL_AFTER_BLOCK_RE.sub(r"\1", text)
    text = _RICH_MULTI_NL_RE.sub("\n\n", text)
    text = text.replace("\n", "<br/>")
    for idx, block in enumerate(pre_blocks):
        text = text.replace(f"\x00PRE_{idx}\x00", block)
    return text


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
    text = _RICH_BR_TAG_RE.sub("\n", text)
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


def _build_rich_message_payload(
    rich_html: str,
    photo_bytes: bytes | None,
    *,
    cached_file_id: str | None = None,
) -> dict[str, Any]:
    html_payload = str(rich_html or "")
    if photo_bytes is not None or cached_file_id:
        if "tg://photo?id=banner" not in html_payload:
            html_payload = '<img src="tg://photo?id=banner"/>\n' + html_payload
        html_payload = _normalize_rich_html_newlines(html_payload)
        media_ref = cached_file_id if cached_file_id else "attach://banner_img"
        return {
            "html": html_payload,
            "media": [
                {
                    "id": "banner",
                    "media": {"type": "photo", "media": media_ref},
                }
            ],
        }
    html_payload = _normalize_rich_html_newlines(html_payload)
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

    def _do_post(sess: Any) -> Any:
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
            return sess.post(url, data=data, files=files, timeout=_TG_RICH_TIMEOUT_SEC)
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "rich_message": rich_message,
        }
        if message_id is not None:
            payload["message_id"] = message_id
        if markup_dict is not None:
            payload["reply_markup"] = markup_dict
        return sess.post(url, json=payload, timeout=_TG_RICH_TIMEOUT_SEC)

    try:
        resp = _do_post(session)
    except Exception:
        # Stale keep-alive socket or brief network blip: retry once on a fresh session
        try:
            import requests as _req
            with _req.Session() as fresh_sess:
                resp = _do_post(fresh_sess)
        except Exception:
            raise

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
        fid_key = _tg_file_id_key(bot, photo_bytes)
        cached_fid = _tg_file_id_get(fid_key)
        photo_arg: Any = cached_fid if cached_fid else photo_bytes
        try:
            sent = bot.send_photo(
                chat_id,
                photo_arg,
                caption=caption,
                parse_mode="HTML",
                reply_markup=reply_markup,
            )
            if fid_key is not None:
                _tg_file_id_set(fid_key, _extract_tg_file_id(sent))
            _remember_msg_kind(chat_id, getattr(sent, "message_id", None), "photo")
            return sent
        except Exception as exc:
            err_low = str(exc).lower()
            if cached_fid and _is_stale_file_id_error(err_low):
                _tg_file_id_evict(fid_key)
                cached_fid = None
                photo_arg = photo_bytes
                try:
                    sent = bot.send_photo(
                        chat_id,
                        photo_bytes,
                        caption=caption,
                        parse_mode="HTML",
                        reply_markup=reply_markup,
                    )
                    if fid_key is not None:
                        _tg_file_id_set(fid_key, _extract_tg_file_id(sent))
                    _remember_msg_kind(chat_id, getattr(sent, "message_id", None), "photo")
                    return sent
                except Exception as exc_stale:
                    exc = exc_stale
                    err_low = str(exc).lower()
            if reply_markup is not None and _is_style_rejection(err_low):
                sent = bot.send_photo(
                    chat_id,
                    photo_arg,
                    caption=caption,
                    parse_mode="HTML",
                    reply_markup=strip_markup_styles(reply_markup, strip_copy_text="copy_text" in err_low),
                )
                if fid_key is not None:
                    _tg_file_id_set(fid_key, _extract_tg_file_id(sent))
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
        fid_key = _tg_file_id_key(bot, photo_bytes)
        cached_fid = _tg_file_id_get(fid_key)
        rich_msg = _build_rich_message_payload(rich_html, photo_bytes, cached_file_id=cached_fid)
        upload_bytes = None if cached_fid else photo_bytes
        try:
            ok, result, err_desc = _post_tg_rich_method(
                token,
                "sendRichMessage",
                chat_id=chat_id,
                rich_message=rich_msg,
                reply_markup=reply_markup,
                photo_bytes=upload_bytes,
            )
            if not ok and cached_fid and _is_stale_file_id_error(err_desc.lower()):
                _tg_file_id_evict(fid_key)
                cached_fid = None
                rich_msg = _build_rich_message_payload(rich_html, photo_bytes, cached_file_id=None)
                upload_bytes = photo_bytes
                ok, result, err_desc = _post_tg_rich_method(
                    token,
                    "sendRichMessage",
                    chat_id=chat_id,
                    rich_message=rich_msg,
                    reply_markup=reply_markup,
                    photo_bytes=upload_bytes,
                )
            if not ok and reply_markup is not None and _is_style_rejection(err_desc.lower()):
                ok, result, err_desc = _post_tg_rich_method(
                    token,
                    "sendRichMessage",
                    chat_id=chat_id,
                    rich_message=rich_msg,
                    reply_markup=strip_markup_styles(reply_markup, strip_copy_text="copy_text" in err_desc.lower()),
                    photo_bytes=upload_bytes,
                )
            if ok:
                if fid_key is not None:
                    _tg_file_id_set(fid_key, _extract_tg_file_id(result))
                parsed = _parse_tg_message_result(result, chat_id)
                _remember_msg_kind(chat_id, getattr(parsed, "message_id", None), "rich")
                return parsed
            log.warning(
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
    msg: Any = None,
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
        fid_key = _tg_file_id_key(bot, photo_bytes)
        cached_fid = _tg_file_id_get(fid_key)
        rich_msg = _build_rich_message_payload(rich_html, photo_bytes, cached_file_id=cached_fid)
        upload_bytes = None if cached_fid else photo_bytes
        try:
            ok, result, err_desc = _post_tg_rich_method(
                token,
                "editMessageText",
                chat_id=chat_id,
                message_id=message_id,
                rich_message=rich_msg,
                reply_markup=reply_markup,
                photo_bytes=upload_bytes,
            )
            err_low = err_desc.lower()
            if not ok and "message is not modified" in err_low:
                _remember_msg_kind(chat_id, message_id, "rich")
                return True
            if not ok and cached_fid and _is_stale_file_id_error(err_low):
                _tg_file_id_evict(fid_key)
                cached_fid = None
                rich_msg = _build_rich_message_payload(rich_html, photo_bytes, cached_file_id=None)
                upload_bytes = photo_bytes
                ok, result, err_desc = _post_tg_rich_method(
                    token,
                    "editMessageText",
                    chat_id=chat_id,
                    message_id=message_id,
                    rich_message=rich_msg,
                    reply_markup=reply_markup,
                    photo_bytes=upload_bytes,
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
                    photo_bytes=upload_bytes,
                )
                if not ok and "message is not modified" in err_desc.lower():
                    _remember_msg_kind(chat_id, message_id, "rich")
                    return True
            if ok:
                if fid_key is not None:
                    _tg_file_id_set(fid_key, _extract_tg_file_id(result))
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
                msg=msg,
                msg_id=message_id,
                fallback_html=truncate_tg_html(plain, 4096),
            )
        return safe_edit_text(
            bot,
            chat_id,
            truncate_tg_html(plain, 4096),
            reply_markup=reply_markup,
            msg=msg,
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
    "nmo": "notify_outgoing_messages",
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
    return _env_redact_secrets(text)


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

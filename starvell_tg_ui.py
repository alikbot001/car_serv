"""Минималистичная Telegram-панель управления Starvell Cardinal v3.0.0.

Базовые команды: /start, /menu, /help, /plugins, /cancel (+ дедуплицированные команды плагинов).
Экраны:
- sc:main      — 4 компактные строки статуса + сетка 3×2 + Справка (sc:help)
- sc:help      — понятная справка по всем разделам и динамический список загруженных плагинов
- sc:sys       — бизнес-профиль аккаунта (ник, баланс/холд/к выводу, курс USDT/RUB)
- sc:offers    — список лотов с обновлением, пагинацией, переключением и поднятием
- sc:chats     — живые чаты (6/стр), просмотр последних 15 сообщений, ответ, отметка прочтения, чёрный список
- sc:plugins   — менеджер плагинов: список, карточка (sc:pv:), вкл/выкл (sc:pt:), 2-шаговое удаление (sc:pd:), загрузка .py (sc:padd)
- sc:cfg       — настройки автоматизации, отзывов (sc:rev), автоответчика (sc:rules), уведомлений (sc:ntf), ЧС (sc:bl), тех. раздела (sc:tech)
- sc:tech      — технический раздел: API/куки (sc:creds), комиссии (sc:fees), диагностика (sc:tech:diag), перезапуск (sc:rst:tech)
- Уведомления о заказах и сообщениях + быстрые действия и ответ свайпом в чат Starvell.
"""
from __future__ import annotations

import ast
import errno
import hashlib
import html
import logging
import math
import os
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from starvell_api import kopeks_to_rub
from starvell_compat import DummyBot
from starvell_env import mask_secret, parse_netscape_cookies, update_env_file
from starvell_errors import format_user_error
import starvell_ui_kit
import starvell_updater
from starvell_ui_kit import (
    ProgressAnimator,
    edit_progress_status,
    make_button,
    period_cutoffs,
    render_dashboard_card,
    safe_edit_text,
    send_or_edit_card,
    strip_markup_styles,
    truncate_tg_html,
)

log = logging.getLogger("starvell.tg_ui")

STARVELL_VERSION = "3.0.0"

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
_UUID_LIKE_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_TOGGLE_KEY_MAP = {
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

_CPU_SNAPSHOTS: dict[int, tuple[float, float]] = {}
_FALLBACK_CACHE_LOCK = threading.RLock()


def _esc(val: Any) -> str:
    return html.escape(str(val if val is not None else ""), quote=True)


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


def _collect_system_metrics(cardinal: Any) -> dict[str, Any]:
    """Собирает системные метрики процесса средствами стандартной библиотеки."""
    ram_mb = 0.0
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        ram_mb = round(int(parts[1]) / 1024.0, 1)
                    break
    except Exception:
        pass
    if ram_mb <= 0.0 and sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = _PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(counters)
            proc = ctypes.windll.kernel32.GetCurrentProcess()
            if ctypes.windll.psapi.GetProcessMemoryInfo(proc, ctypes.byref(counters), counters.cb):
                ram_mb = round(counters.WorkingSetSize / (1024.0 * 1024.0), 1)
        except Exception:
            ram_mb = 0.0
    if ram_mb <= 0.0:
        try:
            import resource

            rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            divisor = (1024.0 * 1024.0) if sys.platform == "darwin" else 1024.0
            ram_mb = round(rss / divisor, 1)
        except Exception:
            ram_mb = 0.0

    t = os.times()
    cpu_now = float(t.user + t.system)
    mono_now = time.monotonic()
    key = id(cardinal)
    prev = _CPU_SNAPSHOTS.get(key)
    if prev is not None:
        dt = mono_now - prev[1]
        if dt > 0.01:
            max_pct = 100.0 * (os.cpu_count() or 1)
            cpu_pct = max(0.0, min(max_pct, ((cpu_now - prev[0]) / dt) * 100.0))
        else:
            cpu_pct = 0.0
    else:
        cpu_pct = 0.0
    if len(_CPU_SNAPSHOTS) > 64 and key not in _CPU_SNAPSHOTS:
        _CPU_SNAPSHOTS.pop(next(iter(_CPU_SNAPSHOTS)), None)
    _CPU_SNAPSHOTS[key] = (cpu_now, mono_now)
    cpu_pct = round(cpu_pct, 1)

    start_mono = getattr(cardinal, "_start_monotonic", None)
    uptime_sec = max(0, int(mono_now - float(start_mono))) if start_mono is not None else 0
    days, rem = divmod(uptime_sec, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    uptime_str = f"{days}d {hours}h {mins}m" if days > 0 else f"{hours}h {mins}m"

    poll_ms = round(float(getattr(cardinal, "last_poll_ms", 0.0) or 0.0), 1)
    return {
        "ram_mb": ram_mb,
        "cpu_pct": cpu_pct,
        "uptime_sec": uptime_sec,
        "uptime_str": uptime_str,
        "threads": threading.active_count(),
        "poll_ms": poll_ms,
    }


def _truncate_html(text: str, limit: int = 4096) -> str:
    """Делегирует обрезку HTML в единый UTF-16-совместимый движок starvell_ui_kit.truncate_tg_html."""
    return truncate_tg_html(text, max_len=limit)


def _short_cb_key(raw: str) -> str:
    return hashlib.sha1(str(raw).encode("utf-8")).hexdigest()[:10]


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


class StarvellTGControl:
    def __init__(self, cardinal: Any):
        self.cardinal = cardinal
        self.store = cardinal.store
        self.tg = cardinal.telegram
        self.bot = cardinal.telegram.bot
        self.admin_ids = set(self.tg.authorized_users.keys())
        self.root = Path(__file__).resolve().parent
        self.env_path = self.root / ".env"
        self.plugins_dir = self.root / "plugins"
        self.disabled_dir = self.root / "plugins_disabled"
        self.plugins_dir.mkdir(exist_ok=True)
        self.disabled_dir.mkdir(exist_ok=True)
        self._awaiting_state: _TTLStateStore = _TTLStateStore(default_ttl=_FSM_TTL_SEC)
        self._cache_lock = threading.RLock()
        self._offers_cache: list[dict[str, Any]] = []
        self._offers_page: int = 0
        self._offer_key_map: dict[str, str] = {}
        self._chats_cache: list[dict[str, Any]] = []
        self._chats_page: int = 0
        self._plugins_cache: list[tuple[str, bool]] = []
        self._plugins_page: int = 0
        self._plugin_key_map: dict[str, str] = {}
        self._rules_page: int = 0
        self._bl_cache: list[dict[str, Any]] = []
        self._bl_page: int = 0
        self._bl_key_map: dict[str, dict[str, Any]] = {}
        self._bg_lock = threading.Lock()
        self._bg_stop = threading.Event()
        self._bg_started = False
        self._update_lock = threading.Lock()
        self._update_inflight = False
        self._next_bump_attempt_ts: float = 0.0
        self._bump_fail_count: int = 0
        self._init_defaults()

    def _is_headless(self) -> bool:
        return (not self.tg.enabled) or isinstance(self.bot, DummyBot)

    def _init_defaults(self) -> None:
        defaults = {
            "eternal_online": "1",
            "auto_bump": "0",
            "auto_bump_interval_min": "240",
            "auto_reply": "0",
            "auto_reply_text": "Привет! Спасибо за сообщение, скоро отвечу.",
            "auto_restore": "0",
            "auto_disable": "0",
            "auto_review_reply": "0",
            "auto_responder": "1",
            "notify_messages": "1",
            "notify_orders": "1",
            "notify_reviews": "1",
            "notify_errors": "1",
            "last_bump_ts": "0",
            "last_online_ts": "0",
        }
        for k, v in defaults.items():
            if not self.store.has(k):
                self.store.set(k, v)

    def _get_admin_ids(self) -> set[int]:
        auth = getattr(self.tg, "authorized_users", None)
        if isinstance(auth, dict) and auth:
            return set(auth.keys())
        return set(self.admin_ids)

    def _is_admin(self, obj: Any) -> bool:
        user = getattr(obj, "from_user", None)
        admins = self._get_admin_ids()
        return bool(admins) and user is not None and user.id in admins

    @staticmethod
    def _extract_user_id(obj: Any, fallback_chat_id: int) -> int:
        user = getattr(obj, "from_user", None)
        uid = getattr(user, "id", None)
        return int(uid) if uid is not None else int(fallback_chat_id)

    def _get_state(self, chat_id: int, user_id: int | None = None) -> str | None:
        return self._awaiting_state.get_state(chat_id, user_id)

    def _set_state(self, chat_id: int, state: str, user_id: int | None = None, ttl: float | None = None) -> None:
        self._awaiting_state.set_state(chat_id, user_id, state, ttl=ttl)

    def _clear_state(self, chat_id: int, user_id: int | None = None) -> bool:
        return self._awaiting_state.clear_state(chat_id, user_id)

    def _flag(self, key: str) -> bool:
        return self.store.get(key) == "1"

    def _toggle(self, key: str) -> bool:
        nv = "0" if self._flag(key) else "1"
        self.store.set(key, nv)
        return nv == "1"

    def _get_balance_cached(self, ttl: float = 60.0, force: bool = False) -> dict[str, Any]:
        fn = getattr(self.cardinal, "get_balance_cached", None)
        if callable(fn):
            return fn(ttl=ttl, force=force) or {}
        return self.cardinal.api.balance() or {}

    def _balance_cache_age(self) -> float:
        fn = getattr(self.cardinal, "balance_cache_age", None)
        if callable(fn):
            try:
                return max(0.0, float(fn()))
            except Exception:
                return 0.0
        return 0.0

    def _get_exchange_rate_cached(
        self, kind: str = "usdt-rub-payout", ttl: float = 300.0, force: bool = False
    ) -> dict[str, Any]:
        fn = getattr(self.cardinal, "get_exchange_rate_cached", None)
        if callable(fn):
            return fn(kind=kind, ttl=ttl, force=force) or {}
        return self.cardinal.api.exchange_rate(kind) or {}

    def _sync_offers_from_web(self, ttl: float = 45.0, force: bool = False) -> list[dict[str, Any]]:
        try:
            return self.cardinal.account.sync_from_web(ttl=ttl, force=force) or []
        except TypeError:
            return self.cardinal.account.sync_from_web() or []

    def _scan_chats(self, limit: int = 50, ttl: float = 15.0) -> list[dict[str, Any]]:
        try:
            res = self.cardinal.scan_chats(limit=limit, ttl=ttl)
        except TypeError:
            res = self.cardinal.scan_chats(ttl=ttl)
        if isinstance(res, dict):
            for key in ("data", "chats", "items"):
                if isinstance(res.get(key), list):
                    return res[key]
            return []
        return res if isinstance(res, list) else []

    def _my_public_id(self) -> str:
        val = getattr(self.cardinal, "my_public_id", None)
        if val:
            return str(val)
        acc = getattr(self.cardinal, "account", None)
        if acc is not None and getattr(acc, "id", None):
            return str(acc.id)
        return ""

    def _chat_peer_info(self, chat_obj: dict[str, Any] | None = None, chat_id: str = "") -> tuple[str, str]:
        """Возвращает (peer_public_id, peer_username) для чата."""
        my_id = self._my_public_id()
        if isinstance(chat_obj, dict):
            for p in chat_obj.get("participants") or []:
                pid = str(p.get("publicId") or "")
                if pid and pid != my_id:
                    return pid, str(p.get("username") or "")
            if chat_obj.get("peer_public_id") or chat_obj.get("peer_username"):
                return str(chat_obj.get("peer_public_id") or ""), str(chat_obj.get("peer_username") or "")
        if chat_id and hasattr(self.store, "chat_info"):
            info = self.store.chat_info(chat_id)
            if isinstance(info, dict):
                return (
                    str(info.get("peer_public_id") or info.get("buyer_id") or ""),
                    str(info.get("peer_username") or info.get("username") or ""),
                )
        return "", ""

    def _review_tpl(self, stars: int) -> str:
        return (self.store.get(f"review_tpl_{stars}") or self.store.get(f"review_reply_{stars}") or "").strip()

    def _set_review_tpl(self, stars: int, value: str) -> None:
        self.store.set(f"review_tpl_{stars}", value)
        self.store.set(f"review_reply_{stars}", value)

    def _safe_answer(self, call_id: str | None, text: str = "", show_alert: bool = False) -> None:
        if self._is_headless() or not call_id:
            return
        try:
            self.bot.answer_callback_query(call_id, text[:190] if text else None, show_alert=show_alert)
        except Exception:
            pass

    def _safe_delete(self, chat_id: int, message_id: int) -> None:
        if self._is_headless():
            return
        try:
            self.bot.delete_message(chat_id, message_id)
        except Exception:
            pass

    def _safe_send(self, chat_id: int, text: str, reply_markup: Any = None) -> Any:
        if self._is_headless():
            return None
        safe_text = _truncate_html(text, 4096)
        try:
            return self.bot.send_message(chat_id, safe_text, reply_markup=reply_markup, parse_mode="HTML")
        except Exception as exc:
            if reply_markup is not None and starvell_ui_kit._is_style_rejection(str(exc).lower()):
                return self.bot.send_message(
                    chat_id,
                    safe_text,
                    reply_markup=strip_markup_styles(reply_markup),
                    parse_mode="HTML",
                )
            raise

    def _safe_reply(self, msg: Any, text: str, reply_markup: Any = None) -> Any:
        if self._is_headless():
            return None
        safe_text = _truncate_html(text, 4096)
        try:
            if reply_markup is not None:
                return self.bot.reply_to(msg, safe_text, reply_markup=reply_markup, parse_mode="HTML")
            return self.bot.reply_to(msg, safe_text, parse_mode="HTML")
        except Exception as exc:
            if reply_markup is not None and starvell_ui_kit._is_style_rejection(str(exc).lower()):
                return self.bot.reply_to(
                    msg,
                    safe_text,
                    reply_markup=strip_markup_styles(reply_markup),
                    parse_mode="HTML",
                )
            raise

    def _safe_edit(
        self,
        text: str,
        chat_id: int,
        message_id: int,
        reply_markup: Any = None,
        call_id: str | None = None,
        msg: Any = None,
    ) -> None:
        if self._is_headless():
            return
        safe_text = _truncate_html(text, 4096)
        safe_edit_text(
            self.bot,
            chat_id,
            safe_text,
            reply_markup=reply_markup,
            msg=msg,
            msg_id=message_id,
            call_id=call_id,
        )

    def _cancel_kb(self, target_screen: str) -> Any:
        from telebot.types import InlineKeyboardMarkup

        kb = InlineKeyboardMarkup(row_width=1)
        kb.add(_btn("❌ Отмена", f"sc:cancel:{target_screen}", style="danger"))
        return kb

    # -------------------------------------------------------------- экраны UI
    def main_text_and_kb(self, refresh: bool = False) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        eo = "🟢" if self._flag("eternal_online") else "⚪"
        ab = "🟢" if self._flag("auto_bump") else "⚪"
        ar = "🟢" if self._flag("auto_reply") else "⚪"
        arev = "🟢" if self._flag("auto_review_reply") else "⚪"
        api_ok = "🟢" if getattr(self.cardinal, "api", None) else "🔴"
        web_ok = "🟢" if getattr(self.cardinal, "web", None) else "🔴"
        active_cnt = len([p for p in self.plugins_dir.glob("*.py") if not p.name.startswith("_")])
        disabled_cnt = len([p for p in self.disabled_dir.glob("*.py") if not p.name.startswith("_")])
        total_cnt = active_cnt + disabled_cnt

        try:
            bal = self._get_balance_cached(ttl=60.0, force=refresh)
            age = int(self._balance_cache_age())
            age_part = f" · {age}с" if age > 0 else ""
            bal_str = (
                f"{kopeks_to_rub(bal.get('rubBalance'))} ₽ "
                f"(холд {kopeks_to_rub(bal.get('heldRubBalance'))} ₽){age_part}"
            )
        except Exception:
            bal_str = "—"

        text = (
            f"🌟 <b>Starvell Cardinal v{_esc(STARVELL_VERSION)}</b> · <code>{_esc(self.cardinal.username)}</code>\n"
            f"💰 Баланс: <b>{_esc(bal_str)}</b>\n"
            f"🔌 Подключение: {api_ok} · Сайт: {web_ok} · Плагины: {active_cnt}/{total_cnt}\n"
            f"{eo} Онлайн · {ab} Поднятие · {ar} Приветствие · {arev} Отзывы"
        )
        kb = InlineKeyboardMarkup(row_width=2)
        kb.add(
            _btn("📦 Лоты", "sc:offers", style="primary"),
            _btn("💬 Чаты", "sc:chats", style="primary"),
        )
        kb.add(
            _btn("🧩 Плагины", "sc:plugins"),
            _btn("⚙️ Настройки", "sc:cfg"),
        )
        kb.add(
            _btn("📊 Профиль", "sc:sys"),
            _btn("🔄 Обновить", "sc:main:r", style="success"),
        )
        kb.row(_btn("❓ Справка", "sc:help"))
        return text, kb

    def main_card_and_kb(self, refresh: bool = False) -> tuple[bytes | None, str, Any, str]:
        fallback_text, kb = self.main_text_and_kb(refresh=refresh)

        has_api = bool(getattr(self.cardinal, "api", None))
        has_web = bool(getattr(self.cardinal, "web", None))
        if has_api and has_web:
            badge_text, badge_color = "В СЕТИ", "#22C55E"
        elif has_api:
            badge_text, badge_color = "ТОЛЬКО API", "#F59E0B"
        else:
            badge_text, badge_color = "НЕ В СЕТИ", "#EF4444"

        today_orders = 0
        week_orders = 0
        today_rev = 0.0
        week_rev = 0.0
        if hasattr(self.store, "order_period_stats"):
            try:
                today_ts, week_ts = period_cutoffs()
                st = self.store.order_period_stats(today_ts, week_ts) or {}
                today_orders = int(st.get("today_orders", 0) or 0)
                week_orders = int(st.get("week_orders", 0) or 0)
                today_rev = float(st.get("today_rev_rub", 0.0) or 0.0)
                week_rev = float(st.get("week_rev_rub", 0.0) or 0.0)
            except Exception as exc:
                log.debug("order_period_stats err: %s", exc)

        if self._offers_cache:
            total_lots = len(self._offers_cache)
            active_lots = sum(1 for o in self._offers_cache if o.get("isActive"))
        else:
            try:
                mirror_offers = self.store.offers() if hasattr(self.store, "offers") else []
            except Exception:
                mirror_offers = []
            total_lots = len(mirror_offers)
            active_lots = sum(1 for o in mirror_offers if o.get("is_active"))

        chats_cnt = len(self._chats_cache)
        unread_cnt = sum(
            int(c.get("unreadMessageCount") or c.get("unread") or 0)
            for c in self._chats_cache
            if isinstance(c, dict)
        )

        try:
            bal = self._get_balance_cached(ttl=60.0, force=False)
            bal_str = (
                f"{kopeks_to_rub(bal.get('rubBalance'))} ₽ "
                f"(холд {kopeks_to_rub(bal.get('heldRubBalance'))} ₽)"
            )
        except Exception:
            bal_str = "—"

        active_plg = len([p for p in self.plugins_dir.glob("*.py") if not p.name.startswith("_")])
        disabled_plg = len([p for p in self.disabled_dir.glob("*.py") if not p.name.startswith("_")])
        total_plg = active_plg + disabled_plg
        mod_parts = []
        if self._flag("eternal_online"):
            mod_parts.append("Онлайн")
        if self._flag("auto_bump"):
            mod_parts.append("Поднятие")
        if self._flag("auto_reply"):
            mod_parts.append("Приветствие")
        if self._flag("auto_review_reply"):
            mod_parts.append("Отзывы")
        mod_parts.append(f"Плагины {active_plg}/{total_plg}")
        modules_str = " · ".join(mod_parts)

        png_bytes = render_dashboard_card(
            title=f"Starvell Cardinal v{STARVELL_VERSION}",
            badge_text=badge_text,
            badge_color=badge_color,
            table_title="Обзор продаж",
            table_headers=("Сегодня", "7 дней"),
            table_rows=(
                ("Заказы", str(today_orders), str(week_orders)),
                ("Выручка", _fmt_price_rub(today_rev), _fmt_price_rub(week_rev), "#22C55E"),
                ("Активные лоты", str(active_lots), f"из {total_lots}"),
                ("Чаты", str(chats_cnt), f"{unread_cnt} нов."),
            ),
            kv_title="Аккаунт Starvell",
            kv_rows=(
                ("Профиль", str(getattr(self.cardinal, "username", "") or "—")),
                ("Баланс", bal_str, "#22C55E"),
                ("Модули", modules_str),
            ),
            footer_text=f"Starvell Cardinal v{STARVELL_VERSION} · {time.strftime('%H:%M:%S')}",
            bg_theme="cardinal",
        )
        caption_html = f"🌟 <b>Starvell Cardinal v{_esc(STARVELL_VERSION)}</b> · <code>{_esc(self.cardinal.username)}</code>"
        return png_bytes, caption_html, kb, fallback_text

    def _send_main_card(
        self,
        chat_id: int,
        *,
        refresh: bool = False,
        msg: Any = None,
        msg_id: int | None = None,
        call_id: str | None = None,
    ) -> None:
        if self._is_headless():
            return
        png_bytes, caption_html, kb, fallback_text = self.main_card_and_kb(refresh=refresh)
        send_or_edit_card(
            self.bot,
            chat_id,
            png_bytes,
            _truncate_html(caption_html, 1024),
            reply_markup=kb,
            msg=msg,
            msg_id=msg_id,
            call_id=call_id,
            fallback_html=_truncate_html(fallback_text, 4096),
        )

    def _send_section_card(
        self,
        chat_id: int,
        text: str,
        kb: Any,
        *,
        bg_theme: str,
        title: str,
        badge_text: str = "",
        brand: str = "STARVELL CARDINAL",
        msg: Any = None,
        msg_id: int | None = None,
        call_id: str | None = None,
    ) -> None:
        if self._is_headless():
            return
        png_bytes: bytes | None = None
        render_fn = getattr(starvell_ui_kit, "render_section_banner", None)
        if callable(render_fn):
            try:
                png_bytes = render_fn(
                    bg_theme=bg_theme,
                    brand=brand,
                    title=title,
                    badge_text=badge_text,
                )
            except Exception as exc:
                log.debug("render_section_banner(%s) err: %s", bg_theme, exc)
                png_bytes = None

        if png_bytes is None:
            safe_edit_text(
                self.bot,
                chat_id,
                _truncate_html(text, 4096),
                reply_markup=kb,
                msg=msg,
                msg_id=msg_id,
                call_id=call_id,
            )
            return

        send_or_edit_card(
            self.bot,
            chat_id,
            png_bytes,
            text,
            reply_markup=kb,
            msg=msg,
            msg_id=msg_id,
            call_id=call_id,
            fallback_html=_truncate_html(text, 4096),
        )

    def sys_text_and_kb(self, refresh: bool = False) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        try:
            bal = self._get_balance_cached(ttl=60.0, force=refresh)
            rub = kopeks_to_rub(bal.get("rubBalance"))
            held = kopeks_to_rub(bal.get("heldRubBalance"))
            withdrawable = kopeks_to_rub(bal.get("withdrawableRubBalance"))
            bal_block = (
                f"💰 Баланс: <b>{rub} ₽</b>\n"
                f"🔒 Холд: <b>{held} ₽</b> · 💸 К выводу: <b>{withdrawable} ₽</b>"
            )
        except Exception:
            bal_block = "💰 Баланс: <b>—</b>"

        try:
            ex = self._get_exchange_rate_cached(kind="usdt-rub-payout", ttl=300.0, force=refresh)
            rate = (
                ex.get("rate")
                or ex.get("value")
                or ex.get("price")
                or ex.get("buyRate")
                or ex.get("sellRate")
                or ex.get("usdtRub")
            )
            rate_str = f"{rate} ₽" if rate is not None else "—"
        except Exception:
            rate_str = "—"

        text = (
            f"📊 <b>Профиль · Starvell Cardinal</b>\n\n"
            f"👤 Аккаунт: <code>{_esc(self.cardinal.username)}</code>\n"
            f"{bal_block}\n"
            f"💱 USDT/RUB: <b>{_esc(rate_str)}</b>"
        )
        kb = InlineKeyboardMarkup(row_width=2)
        kb.add(
            _btn("🛒 Заказы", "sc:orders", style="primary"),
            _btn("🔄 Обновить", "sc:sys:r"),
        )
        kb.add(_btn("⬅️ Назад", "sc:main"))
        return text, kb

    def offers_text_and_kb(self, page: int = 0, refresh: bool = True, fetch: bool = False) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
            need_sync = refresh or fetch or not self._offers_cache
        if need_sync:
            try:
                synced = self._sync_offers_from_web(ttl=45.0, force=refresh)
            except Exception as exc:
                log.warning("sync_from_web err: %s", exc)
                synced = []
            with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
                self._offers_cache = list(synced)
                self._offer_key_map = {}
                for item in self._offers_cache:
                    pid = str(item.get("publicId") or "")
                    if pid:
                        self._offer_key_map[_short_cb_key(pid)] = pid

        with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
            offers = list(self._offers_cache)
            total = len(offers)
            pages = max(1, math.ceil(total / _OFFERS_PER_PAGE))
            page = max(0, min(int(page), pages - 1))
            self._offers_page = page

        start = page * _OFFERS_PER_PAGE
        chunk = offers[start : start + _OFFERS_PER_PAGE]

        item_lines: list[str] = []
        kb = InlineKeyboardMarkup(row_width=2)

        for local_i, o in enumerate(chunk):
            global_idx = start + local_i
            is_act = bool(o.get("isActive"))
            st = "🟢" if is_act else "⚪"
            raw_title = _trim_text(
                o.get("briefDescription") or o.get("title") or o.get("description") or o.get("name") or "",
                48,
            )
            title_esc = _esc(raw_title or f"Лот #{global_idx + 1}")
            price_str = _fmt_price_rub(o)
            avail = o.get("availability")
            item_lines.append(f"{st} <b>{price_str}</b> (ост. {_esc(avail)}) — {title_esc}")
            btn_label = f"{st} {_trim_text(raw_title, 26) or f'Лот #{global_idx + 1}'}"
            pid = str(o.get("publicId") or "")
            if pid:
                okey = _short_cb_key(pid)
                with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
                    self._offer_key_map[okey] = pid
                cb = f"sc:ot:{okey}"
            else:
                cb = f"sc:ot:{global_idx}"
            kb.add(_btn(btn_label, cb))

        header = f"📦 <b>Лоты Starvell ({total})</b> · стр. {page + 1}/{pages}"
        if not item_lines:
            body = "Лотов не найдено. Проверьте подключение аккаунта в Настройки → Тех. раздел."
        elif len(item_lines) > 6:
            body = "<blockquote expandable>" + "\n".join(item_lines) + "</blockquote>"
        else:
            body = "\n".join(item_lines)
        text = f"{header}\n\n{body}"

        if pages > 1:
            nav_btns = []
            if page > 0:
                nav_btns.append(_btn("◀️", f"sc:offers:p:{page - 1}"))
            nav_btns.append(_btn(f"{page + 1}/{pages}", "sc:noop"))
            if page + 1 < pages:
                nav_btns.append(_btn("▶️", f"sc:offers:p:{page + 1}"))
            kb.row(*nav_btns)

        kb.add(
            _btn("⬆️ Поднять", "sc:bump", style="success"),
            _btn("🔄 Обновить", "sc:offers:r"),
        )
        kb.add(_btn("⬅️ Назад", "sc:main"))
        return text, kb

    def chats_text_and_kb(self, page: int = 0, refresh: bool = False) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        try:
            scanned = self._scan_chats(limit=50, ttl=0.0 if refresh else 15.0)
            with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
                self._chats_cache = list(scanned)
        except Exception as exc:
            log.warning("scan_chats err: %s", exc)
            if refresh:
                with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
                    self._chats_cache = []

        with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
            chats = list(self._chats_cache)
            total = len(chats)
            pages = max(1, math.ceil(total / _CHATS_PER_PAGE))
            page = max(0, min(int(page), pages - 1))
            self._chats_page = page

        start = page * _CHATS_PER_PAGE
        chunk = chats[start : start + _CHATS_PER_PAGE]

        lines: list[str] = []
        kb = InlineKeyboardMarkup(row_width=2)

        for c in chunk:
            chat_id = str(c.get("id") or "")
            if not chat_id:
                continue
            sid = self.store.chat_short_id(chat_id)
            _, peer_name = self._chat_peer_info(c, chat_id)
            display_name = peer_name or f"Чат #{sid}"
            unread = int(c.get("unreadMessageCount") or c.get("unread") or 0)
            badge = f"🔵 ({unread}) " if unread > 0 else ""
            last_msg = c.get("lastMessage")
            snippet = ""
            if isinstance(last_msg, dict):
                snippet = str(last_msg.get("content") or "").replace("\n", " ").strip()
            elif isinstance(last_msg, str):
                snippet = last_msg.replace("\n", " ").strip()
            snip_part = f": {_esc(_trim_text(snippet, 44))}" if snippet else ""
            lines.append(f"{badge}<b>{_esc(display_name)}</b>{snip_part}")
            btn_prefix = "🔵 " if unread > 0 else "💬 "
            kb.add(_btn(f"{btn_prefix}{_trim_text(display_name, 24)}", f"sc:ch:{sid}"))

        header = f"💬 <b>Чаты Starvell ({total})</b> · стр. {page + 1}/{pages}"
        body = "\n".join(lines) if lines else "Активных чатов нет."
        text = f"{header}\n\n{body}"

        if pages > 1:
            nav_btns = []
            if page > 0:
                nav_btns.append(_btn("◀️", f"sc:chats:p:{page - 1}"))
            nav_btns.append(_btn(f"{page + 1}/{pages}", "sc:noop"))
            if page + 1 < pages:
                nav_btns.append(_btn("▶️", f"sc:chats:p:{page + 1}"))
            kb.row(*nav_btns)

        kb.add(
            _btn("🔄 Обновить", "sc:chats:r"),
            _btn("⬅️ Назад", "sc:main"),
        )
        return text, kb

    def chat_view_text_and_kb(self, sid: int) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        chat_id = self.store.chat_id_by_short(sid)
        if not chat_id:
            kb = InlineKeyboardMarkup(row_width=1)
            kb.add(_btn("⬅️ К чатам", "sc:chats"))
            return "⚠️ Чат не найден. Обновите список чатов.", kb

        peer_id, peer_name = self._chat_peer_info(None, chat_id)
        display_name = peer_name or f"Чат #{sid}"
        my_id = self._my_public_id()
        in_bl = self.store.is_blacklisted(buyer_id=peer_id, username=peer_name)

        try:
            res = self.cardinal.api.messages_list(chat_id, limit=15)
            if isinstance(res, dict):
                if isinstance(res.get("data"), list):
                    raw_msgs = res["data"]
                elif isinstance(res.get("messages"), list):
                    raw_msgs = res["messages"]
                elif isinstance(res.get("items"), list):
                    raw_msgs = res["items"]
                else:
                    raw_msgs = []
            elif isinstance(res, list):
                raw_msgs = res
            else:
                raw_msgs = []
        except Exception as exc:
            raw_msgs = []
            log.warning("messages_list err: %s", exc)

        # Нормализуем хронологию (старые сверху, новые снизу)
        if len(raw_msgs) >= 2:
            t0 = str(raw_msgs[0].get("createdAt") or "")
            t1 = str(raw_msgs[-1].get("createdAt") or "")
            if t0 and t1 and t0 > t1:
                raw_msgs = list(reversed(raw_msgs))

        msg_lines: list[str] = []
        for m in raw_msgs[-15:]:
            author_id = str(m.get("authorPublicId") or "")
            is_sys = m.get("type") == "NOTIFICATION" or not author_id
            if is_sys:
                who = "⚙️ Система"
            elif my_id and author_id == my_id:
                who = "Вы"
            else:
                who = peer_name or author_id[:8]
            content = str(m.get("content") or "").strip()
            imgs = m.get("images") or []
            if not content and imgs:
                content = "[изображение]"
            elif imgs:
                content = f"{content} [+{len(imgs)} фото]"
            if not content:
                content = "—"
            msg_lines.append(f"<b>{_esc(who)}:</b> {_esc(_trim_text(content, 240, single_line=False))}")

        bl_badge = " · 🚫 <b>В ЧС</b>" if in_bl else ""
        header = f"💬 <b>{_esc(display_name)}</b>{bl_badge}"
        if not msg_lines:
            body = "Сообщений пока нет."
        elif len(msg_lines) > 6:
            body = "<blockquote expandable>" + "\n".join(msg_lines) + "</blockquote>"
        else:
            body = "\n".join(msg_lines)
        text = f"{header}\n\n{body}"

        kb = InlineKeyboardMarkup(row_width=2)
        kb.add(
            _btn("💬 Ответить", f"sc:cr:{sid}", style="primary"),
            _btn("🔄 Обновить", f"sc:ch:{sid}"),
        )
        kb.add(
            _btn("✅ Прочитано", f"sc:cread:{sid}"),
            _btn("🚫 ЧС", f"sc:bl:c:{sid}", style="danger"),
        )
        kb.add(_btn("⬅️ К чатам", "sc:chats"))
        return text, kb

    def orders_text_and_kb(self) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        today_orders = 0
        week_orders = 0
        today_rev = 0.0
        week_rev = 0.0
        if hasattr(self.store, "order_period_stats"):
            try:
                today_ts, week_ts = period_cutoffs()
                st = self.store.order_period_stats(today_ts, week_ts) or {}
                today_orders = int(st.get("today_orders", 0) or 0)
                week_orders = int(st.get("week_orders", 0) or 0)
                today_rev = float(st.get("today_rev_rub", 0.0) or 0.0)
                week_rev = float(st.get("week_rev_rub", 0.0) or 0.0)
            except Exception as exc:
                log.debug("orders_text_and_kb stats err: %s", exc)

        text = (
            "🛒 <b>Заказы Starvell</b>\n\n"
            f"Сегодня: <b>{today_orders}</b> · <b>{_fmt_price_rub(today_rev)}</b>\n"
            f"За 7 дней: <b>{week_orders}</b> · <b>{_fmt_price_rub(week_rev)}</b>"
        )
        kb = InlineKeyboardMarkup(row_width=2)
        kb.add(
            _btn("🔄 Обновить", "sc:orders"),
            _btn("⬅️ Назад", "sc:main"),
        )
        return text, kb

    def fees_text_and_kb(self) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        records = self.cardinal.commissions.list_all() if getattr(self.cardinal, "commissions", None) else []
        header = f"📊 <b>Комиссии категорий ({len(records)})</b>"
        if not records:
            body = "Данные ещё не собраны. Комиссии определяются автоматически при публикации лотов."
        else:
            rows = [
                (
                    f"• Кат. <code>{r.category_id}</code>: "
                    f"наценка <b>{r.buyer_markup_pct:.2f}%</b> "
                    f"(комиссия {r.seller_fee_pct:.2f}%, проб: {r.samples_count})"
                )
                for r in records
            ]
            if len(rows) > 6:
                body = "<blockquote expandable>" + "\n".join(rows) + "</blockquote>"
            else:
                body = "\n".join(rows)

        kb = InlineKeyboardMarkup(row_width=1)
        kb.add(_btn("⬅️ Назад", "sc:tech"))
        return f"{header}\n\n{body}", kb

    def _safe_plugin_target(self, base_dir: Path, fname: str) -> Path | None:
        """Строгая проверка имени файла и защита от обхода каталогов (path traversal)."""
        if not isinstance(fname, str) or not fname:
            return None
        if Path(fname).name != fname or not fname.endswith(".py") or fname.startswith("."):
            return None
        if "/" in fname or "\\" in fname or "\x00" in fname:
            return None
        allowed_parents = {self.plugins_dir.resolve(), self.disabled_dir.resolve()}
        candidate = base_dir / fname
        try:
            resolved = candidate.resolve()
        except Exception:
            return None
        if resolved.parent not in allowed_parents:
            return None
        return candidate

    def _list_all_plugins(self) -> list[tuple[str, bool]]:
        active = sorted(
            p.name
            for p in self.plugins_dir.glob("*.py")
            if not p.name.startswith("_") and not p.name.startswith(".")
        )
        active_set = set(active)
        disabled = sorted(
            p.name
            for p in self.disabled_dir.glob("*.py")
            if not p.name.startswith("_") and not p.name.startswith(".") and p.name not in active_set
        )
        return [(name, True) for name in active] + [(name, False) for name in disabled]

    def _resolve_plugin_key(self, raw_key: str) -> str | None:
        with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
            if not self._plugins_cache:
                items = self._list_all_plugins()
                self._plugins_cache = items
                self._plugin_key_map = {_short_cb_key(name): name for name, _ in items}
            target_name = self._plugin_key_map.get(raw_key)
            if target_name is None and raw_key.isdigit():
                idx = int(raw_key)
                if 0 <= idx < len(self._plugins_cache):
                    target_name = self._plugins_cache[idx][0]
            return target_name

    def _extract_plugin_commands(
        self,
        module: Any | None = None,
        plugin_uuid: str = "",
        ast_commands: Any = None,
    ) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        seen: set[str] = set()

        def _add(cmd_val: Any, desc_val: Any = "") -> None:
            c = str(cmd_val or "").lstrip("/").strip()
            if c and c not in seen:
                seen.add(c)
                out.append((c, str(desc_val or "").strip()))

        plg_cmds_map = getattr(self.cardinal, "plugin_commands", None)
        if isinstance(plg_cmds_map, dict) and plugin_uuid:
            for item in plg_cmds_map.get(str(plugin_uuid), []) or []:
                if isinstance(item, (tuple, list)) and len(item) >= 1:
                    _add(item[0], item[1] if len(item) >= 2 else "")

        raw_cmds = getattr(module, "COMMANDS", None) if module is not None else ast_commands
        if isinstance(raw_cmds, (list, tuple)):
            for item in raw_cmds:
                if isinstance(item, (tuple, list)) and len(item) >= 1:
                    _add(item[0], item[1] if len(item) >= 2 else "")
                elif isinstance(item, str):
                    _add(item, "")
        return out

    def _read_plugin_meta(self, fname: str) -> dict[str, Any]:
        """Безопасно читает метаданные плагина из загруженного модуля или через AST без выполнения кода."""
        act_path = self._safe_plugin_target(self.plugins_dir, fname)
        dis_path = self._safe_plugin_target(self.disabled_dir, fname)
        is_active = bool(act_path and act_path.exists())
        target_path = act_path if is_active else (dis_path if (dis_path and dis_path.exists()) else None)

        loaded_mod = None
        host = getattr(self.cardinal, "host", None)
        if host is not None:
            getter = getattr(host, "get_loaded_by_filename", None)
            if callable(getter):
                loaded_mod = getter(fname)
            else:
                for m in getattr(host, "plugins", []) or []:
                    mf = getattr(m, "__file__", "") or ""
                    if mf and Path(mf).name == fname:
                        loaded_mod = m
                        break

        meta: dict[str, Any] = {}
        if loaded_mod is not None:
            for k in ("NAME", "VERSION", "DESCRIPTION", "CREDITS", "UUID", "COMMANDS"):
                val = getattr(loaded_mod, k, None)
                if val is not None:
                    meta[k] = val
        elif target_path is not None:
            try:
                src_text = target_path.read_text(encoding="utf-8-sig", errors="ignore")
                tree = ast.parse(src_text)
                for node in tree.body:
                    if isinstance(node, ast.Assign):
                        for t in node.targets:
                            if isinstance(t, ast.Name) and t.id in (
                                "NAME", "VERSION", "DESCRIPTION", "CREDITS", "UUID", "COMMANDS"
                            ):
                                try:
                                    meta[t.id] = ast.literal_eval(node.value)
                                except Exception:
                                    pass
            except Exception:
                pass

        plugin_uuid = str(meta.get("UUID") or "")
        commands = self._extract_plugin_commands(
            module=loaded_mod,
            plugin_uuid=plugin_uuid,
            ast_commands=meta.get("COMMANDS"),
        )
        return {
            "filename": fname,
            "name": str(meta.get("NAME") or Path(fname).stem),
            "version": str(meta.get("VERSION") or "—"),
            "description": str(meta.get("DESCRIPTION") or "Описание не указано."),
            "author": str(meta.get("CREDITS") or "—"),
            "uuid": plugin_uuid,
            "is_active": is_active,
            "exists": target_path is not None,
            "commands": commands,
        }

    @staticmethod
    def _atomic_move_plugin(src: Path, dst: Path) -> None:
        """Атомарно переносит файл плагина, безопасно перезаписывая существующий dst на Windows."""
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
        if dst.exists():
            dst.unlink()
        shutil.move(str(src), str(dst))

    def toggle_plugin_file(self, fname: str) -> tuple[bool, str]:
        """Переключает плагин между plugins/ и plugins_disabled/ со строгой проверкой пути."""
        self.plugins_dir.mkdir(parents=True, exist_ok=True)
        self.disabled_dir.mkdir(parents=True, exist_ok=True)
        act_path = self._safe_plugin_target(self.plugins_dir, fname)
        dis_path = self._safe_plugin_target(self.disabled_dir, fname)
        if act_path is None or dis_path is None:
            raise ValueError("Недопустимое имя файла плагина")
        if act_path.exists():
            self._atomic_move_plugin(act_path, dis_path)
            return False, "отключён"
        if dis_path.exists():
            self._atomic_move_plugin(dis_path, act_path)
            return True, "включён"
        raise FileNotFoundError(fname)

    def delete_plugin_file(self, fname: str) -> bool:
        """Безопасно удаляет .py-файл плагина только из plugins/ или plugins_disabled/."""
        act_path = self._safe_plugin_target(self.plugins_dir, fname)
        dis_path = self._safe_plugin_target(self.disabled_dir, fname)
        if act_path is None or dis_path is None:
            raise ValueError("Недопустимое имя файла плагина")
        allowed_parents = {self.plugins_dir.resolve(), self.disabled_dir.resolve()}
        deleted = False
        for target in (act_path, dis_path):
            if target.exists() and target.resolve().parent in allowed_parents:
                target.unlink()
                deleted = True
        return deleted

    def plugins_text_and_kb(self, page: int = 0) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        items = self._list_all_plugins()
        active_cnt = sum(1 for _, is_act in items if is_act)
        disabled_cnt = len(items) - active_cnt

        total = len(items)
        pages = max(1, math.ceil(total / _PLUGINS_PER_PAGE))
        page = max(0, min(int(page), pages - 1))

        with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
            self._plugins_cache = items
            self._plugins_page = page
            self._plugin_key_map = {_short_cb_key(name): name for name, _ in items}

        start = page * _PLUGINS_PER_PAGE
        chunk = items[start : start + _PLUGINS_PER_PAGE]

        page_suffix = f" · стр. {page + 1}/{pages}" if pages > 1 else ""
        header = f"🧩 <b>Плагины ({active_cnt} акт. / {disabled_cnt} откл.)</b>{page_suffix}"
        item_lines: list[str] = []
        kb = InlineKeyboardMarkup(row_width=1)

        for fname, is_act in chunk:
            icon = "🟢" if is_act else "🔴"
            meta = self._read_plugin_meta(fname)
            disp_name = _trim_text(meta["name"], 32)
            item_lines.append(f"{icon} <b>{_esc(disp_name)}</b> (<code>{_esc(fname)}</code>)")
            pkey = _short_cb_key(fname)
            kb.add(_btn(f"{icon} {_trim_text(meta['name'], 28)}", f"sc:pv:{pkey}"))

        body = (
            "\n".join(item_lines)
            if item_lines
            else "Плагины не установлены. Загрузите <code>.py</code>-файл кнопкой ниже."
        )

        if pages > 1:
            nav_btns = []
            if page > 0:
                nav_btns.append(_btn("◀️", f"sc:plugins:p:{page - 1}"))
            nav_btns.append(_btn(f"{page + 1}/{pages}", "sc:noop"))
            if page + 1 < pages:
                nav_btns.append(_btn("▶️", f"sc:plugins:p:{page + 1}"))
            kb.row(*nav_btns)

        kb.row(_btn("➕ Загрузить плагин", "sc:padd", style="success"))
        kb.row(_btn("⬅️ Назад", "sc:main"))
        return f"{header}\n\n{body}", kb

    def plugin_card_text_and_kb(self, fname: str, notice: str = "") -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        meta = self._read_plugin_meta(fname)
        if not meta["exists"]:
            kb = InlineKeyboardMarkup(row_width=1)
            kb.add(_btn("⬅️ Назад", "sc:plugins"))
            return "⚠️ Плагин не найден. Возможно, файл уже был удалён.", kb

        pkey = _short_cb_key(fname)
        with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
            self._plugin_key_map[pkey] = fname

        status_str = "🟢 Активен" if meta["is_active"] else "🔴 Отключён"
        cmds = meta.get("commands") or []
        cmd_lines = ", ".join(f"<code>/{_esc(c)}</code>" for c, _ in cmds)

        lines = [
            f"🧩 <b>{_esc(_trim_text(meta['name'], 120))}</b>",
            f"Статус: <b>{status_str}</b>",
            f"Версия: <code>{_esc(_trim_text(meta['version'], 40))}</code>",
            f"Автор: {_esc(_trim_text(meta['author'], 80))}",
            f"Файл: <code>{_esc(fname)}</code>",
            f"Описание: {_esc(_trim_text(meta['description'], 400, single_line=False))}",
        ]
        if cmd_lines:
            lines.append(f"Команды: {cmd_lines}")
        if notice:
            lines.append(f"\n{notice}")

        kb = InlineKeyboardMarkup(row_width=2)
        toggle_btn = (
            _btn("🔴 Отключить", f"sc:pt:{pkey}", style="danger")
            if meta["is_active"]
            else _btn("🟢 Включить", f"sc:pt:{pkey}", style="success")
        )
        kb.row(
            toggle_btn,
            _btn("🗑 Удалить", f"sc:pd:{pkey}", style="danger"),
        )
        if notice:
            kb.row(_btn("🔄 Перезапустить", "sc:rst", style="primary"))
        kb.row(_btn("⬅️ Назад", "sc:plugins"))
        return "\n".join(lines), kb

    def plugin_delete_confirm_text_and_kb(self, fname: str) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        meta = self._read_plugin_meta(fname)
        if not meta["exists"]:
            kb = InlineKeyboardMarkup(row_width=1)
            kb.add(_btn("⬅️ Назад", "sc:plugins"))
            return "⚠️ Плагин не найден.", kb

        pkey = _short_cb_key(fname)
        with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
            self._plugin_key_map[pkey] = fname

        text = (
            "🗑 <b>Удаление плагина</b>\n\n"
            f"Вы точно хотите удалить плагин «<b>{_esc(_trim_text(meta['name'], 100))}</b>» "
            f"(<code>{_esc(fname)}</code>)?\n"
            "Файл будет удалён безвозвратно."
        )
        kb = InlineKeyboardMarkup(row_width=2)
        kb.row(
            _btn("🗑 Да, удалить", f"sc:pd:ok:{pkey}", style="danger"),
            _btn("❌ Отмена", f"sc:pv:{pkey}"),
        )
        return text, kb

    def help_text_and_kb(self) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        lines = [
            f"❓ <b>Справка · Starvell Cardinal v{_esc(STARVELL_VERSION)}</b>",
            "",
            "<b>Основные разделы панели:</b>",
            "• <b>📦 Лоты</b> — просмотр ваших объявлений на Starvell, быстрое включение/отключение и поднятие в поиске.",
            "• <b>🛒 Заказы и 💬 Чаты</b> — статистика продаж, переписка с покупателями, подтверждение выдачи, возвраты и ответы прямо на уведомления.",
            "• <b>🤖 Автоматизация</b> — постоянный онлайн, автоматическое поднятие лотов по расписанию, приветствие, автоответчик по фразам, ответы на отзывы, автовосстановление и автоотключение лотов.",
            "• <b>🧩 Плагины</b> — загрузка новых <code>.py</code>-плагинов через чат, просмотр описания и команд, включение, отключение и безопасное удаление.",
            "• <b>⚙️ Настройки</b> — переключение всех модулей, уведомлений, чёрного списка покупателей и технический раздел (ключи доступа, куки сайта, комиссии, диагностика, перезапуск).",
            "",
            "<b>Подключённые плагины:</b>",
        ]

        plugin_entries: list[str] = []
        accounted_cmds: set[str] = {"start", "menu", "help", "cancel", "plugins"}

        host = getattr(self.cardinal, "host", None)
        loaded_plugins = list(getattr(host, "plugins", []) or []) if host is not None else []
        for mod in loaded_plugins:
            mod_file = getattr(mod, "__file__", "") or ""
            fname = Path(mod_file).name if mod_file else ""
            plg_name = _trim_text(getattr(mod, "NAME", None) or (Path(fname).stem if fname else "Плагин"), 48)
            plg_uuid = str(getattr(mod, "UUID", "") or "")
            cmds = self._extract_plugin_commands(module=mod, plugin_uuid=plg_uuid)
            for c, _ in cmds:
                accounted_cmds.add(c)
            main_cmd = next((c for c, _ in cmds if "help" not in c.lower()), None)
            help_cmd = next((c for c, _ in cmds if "help" in c.lower()), None)
            if main_cmd and help_cmd:
                plugin_entries.append(
                    f"• <b>{_esc(plg_name)}</b> — <code>/{_esc(main_cmd)}</code> (справка: <code>/{_esc(help_cmd)}</code>)"
                )
            elif main_cmd:
                plugin_entries.append(f"• <b>{_esc(plg_name)}</b> — <code>/{_esc(main_cmd)}</code>")
            elif help_cmd:
                plugin_entries.append(f"• <b>{_esc(plg_name)}</b> — справка: <code>/{_esc(help_cmd)}</code>")
            else:
                plugin_entries.append(f"• <b>{_esc(plg_name)}</b> — активен")

        # Добавляем команды плагинов из tg.commands, если они зарегистрированы напрямую
        tg_cmds = getattr(self.tg, "commands", None) or {}
        for raw_c, desc in tg_cmds.items():
            c = str(raw_c or "").lstrip("/").strip()
            if c and c not in accounted_cmds:
                accounted_cmds.add(c)
                desc_part = f" — {_esc(_trim_text(desc, 60))}" if desc else ""
                plugin_entries.append(f"• <code>/{_esc(c)}</code>{desc_part}")

        if plugin_entries:
            lines.extend(plugin_entries)
        else:
            lines.append("Активных плагинов пока нет. Установить их можно в разделе «🧩 Плагины».")

        lines.append("")
        lines.append(
            "<b>Команды:</b> <code>/menu</code> — меню · <code>/help</code> — справка · <code>/cancel</code> — отменить ввод"
        )

        kb = InlineKeyboardMarkup(row_width=1)
        kb.add(_btn("⬅️ Назад", "sc:main"))
        return "\n".join(lines), kb

    def restart_confirm_text_and_kb(self, back_cb: str = "sc:plugins") -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        text = (
            "🔄 <b>Перезапуск Starvell Cardinal</b>\n\n"
            "Применить изменения и перезапустить процесс?"
        )
        kb = InlineKeyboardMarkup(row_width=2)
        kb.add(
            _btn("✅ Подтвердить", "sc:rst:ok", style="danger"),
            _btn("❌ Отмена", back_cb),
        )
        return text, kb

    def cfg_text_and_kb(self) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        eo = self._flag("eternal_online")
        ab = self._flag("auto_bump")
        ar = self._flag("auto_reply")
        arest = self._flag("auto_restore")
        adis = self._flag("auto_disable")
        ar_text = (self.store.get("auto_reply_text") or "").strip()
        bump_min = max(30, _safe_int(self.store.get("auto_bump_interval_min"), 240))

        text = (
            "⚙️ <b>Настройки Starvell Cardinal</b>\n\n"
            f"Онлайн: <b>{'ВКЛ' if eo else 'ВЫКЛ'}</b> · Автоподнятие: <b>{'ВКЛ' if ab else 'ВЫКЛ'}</b> ({bump_min} мин)\n"
            f"Приветствие: <b>{'ВКЛ' if ar else 'ВЫКЛ'}</b>\n"
            f"Автовосстановление: <b>{'ВКЛ' if arest else 'ВЫКЛ'}</b>\n"
            f"Автоотключение: <b>{'ВКЛ' if adis else 'ВЫКЛ'}</b>\n"
            f"📝 Текст: <code>{_esc(_trim_text(ar_text, 100)) if ar_text else '—'}</code>"
        )
        kb = InlineKeyboardMarkup(row_width=2)
        kb.add(
            _btn(f"{'🟢' if eo else '🔴'} Онлайн", "sc:tg:eo"),
            _btn(f"{'🟢' if ab else '🔴'} Автоподнятие", "sc:tg:ab"),
        )
        kb.add(
            _btn(f"⏱ Поднятие: {bump_min}м", "sc:tg:abi"),
            _btn("✏️ Текст", "sc:edit:ar"),
        )
        kb.add(_btn(f"{'🟢' if ar else '🔴'} Приветствие", "sc:tg:ar"))
        kb.add(_btn(f"{'🟢' if arest else '🔴'} Автовосстановление", "sc:tg:arest"))
        kb.add(_btn(f"{'🟢' if adis else '🔴'} Автоотключение", "sc:tg:adis"))
        kb.add(
            _btn("⭐ Отзывы", "sc:rev"),
            _btn("🤖 Автоответчик", "sc:rules"),
        )
        kb.add(
            _btn("🔔 Уведомления", "sc:ntf"),
            _btn("🚫 Чёрный список", "sc:bl"),
        )
        kb.add(
            _btn("🔧 Тех. раздел", "sc:tech"),
            _btn("⬆️ Обновления", "sc:upd"),
        )
        kb.add(_btn("⬅️ Назад", "sc:main"))
        return text, kb

    settings_text_and_kb = cfg_text_and_kb

    def update_text_and_kb(self, info: dict[str, Any] | None = None) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        res = info if isinstance(info, dict) else starvell_updater.check_for_updates(self.root)
        local_ver = str(res.get("local_version") or STARVELL_VERSION)
        local_build = res.get("local_build", 0)
        kb = InlineKeyboardMarkup(row_width=1)

        if not res.get("ok"):
            err = _esc(res.get("error") or "Не удалось проверить обновления.")
            text = (
                "⬆️ <b>Обновления Starvell Cardinal</b>\n\n"
                f"Текущая версия: <b>v{_esc(local_ver)}</b> (build {local_build})\n"
                f"❌ {err}"
            )
            kb.add(_btn("🔄 Проверить снова", "sc:upd"))
            kb.add(_btn("⬅️ Назад", "sc:settings"))
            return text, kb

        remote_ver = str(res.get("remote_version") or local_ver)
        remote_build = res.get("remote_build", 0)
        changelog = str(res.get("changelog") or "").strip()
        lines = [
            "⬆️ <b>Обновления Starvell Cardinal</b>",
            "",
            f"Текущая версия: <b>v{_esc(local_ver)}</b> (build {local_build})",
            f"Последняя версия: <b>v{_esc(remote_ver)}</b> (build {remote_build})",
        ]
        if changelog:
            lines.append(f"\n📝 <b>Что нового:</b>\n{_esc(_trim_text(changelog, 500, single_line=False))}")

        if res.get("update_available"):
            lines.append("\nДоступна новая версия. Настройки (.env), база и плагины сохранятся.")
            kb.add(_btn("⬆️ Установить обновление", "sc:upd:go", style="success"))
        else:
            lines.append("\n✅ У вас уже установлена последняя версия.")
            kb.add(_btn("🔄 Проверить снова", "sc:upd"))
        kb.add(_btn("⬅️ Назад", "sc:settings"))
        return "\n".join(lines), kb

    def tech_text_and_kb(self) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        api_st = "🟢 подключён" if getattr(self.cardinal, "api", None) else "🔴 нет"
        web_st = "🟢 активна" if getattr(self.cardinal, "web", None) else "🔴 не задана"
        text = (
            "🔧 <b>Технический раздел</b>\n\n"
            f"Версия: <b>v{_esc(STARVELL_VERSION)}</b>\n"
            f"API: {api_st} · Веб-сессия: {web_st}\n\n"
            "Ключи доступа, комиссии категорий, системная диагностика и перезапуск."
        )
        kb = InlineKeyboardMarkup(row_width=2)
        kb.add(
            _btn("🔑 API и Куки", "sc:creds", style="primary"),
            _btn("📊 Комиссии", "sc:fees"),
        )
        kb.add(
            _btn("🖥 Диагностика", "sc:tech:diag"),
            _btn("🔄 Перезапуск", "sc:rst:tech", style="danger"),
        )
        kb.add(_btn("⬅️ Назад", "sc:cfg"))
        return text, kb

    def diag_text_and_kb(self) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        m = _collect_system_metrics(self.cardinal)
        web_st = "🟢 активна" if getattr(self.cardinal, "web", None) else "🔴 не задана"
        text = (
            "🖥 <b>Диагностика системы</b>\n\n"
            f"📦 Версия: <b>v{_esc(STARVELL_VERSION)}</b>\n"
            f"🧠 RAM: <b>{m['ram_mb']} MB</b> · ⚙️ CPU: <b>{m['cpu_pct']}%</b>\n"
            f"⏱ Uptime: <b>{_esc(m['uptime_str'])}</b> · 🧵 Потоки: <b>{m['threads']}</b>\n"
            f"📡 Poll: <b>{m['poll_ms']} ms</b>\n"
            f"🌐 Веб-сессия: {web_st}"
        )
        kb = InlineKeyboardMarkup(row_width=2)
        kb.add(
            _btn("🔄 Обновить", "sc:tech:diag:r"),
            _btn("⬅️ Назад", "sc:tech"),
        )
        return text, kb

    def reviews_cfg_text_and_kb(self) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        arev = self._flag("auto_review_reply")
        tpl_lines = []
        for s in range(1, 6):
            val = self._review_tpl(s)
            tpl_lines.append(f"{s}★: <code>{_esc(_trim_text(val, 80)) if val else '—'}</code>")

        text = (
            "⭐ <b>Автоответ на отзывы</b>\n\n"
            f"Статус: <b>{'ВКЛ' if arev else 'ВЫКЛ'}</b>\n\n"
            + "\n".join(tpl_lines)
        )
        kb = InlineKeyboardMarkup(row_width=5)
        kb.row(_btn(f"{'🟢' if arev else '🔴'} Автоответ на отзывы", "sc:tg:arev"))
        kb.row(*[_btn(f"{s}★", f"sc:rev:e:{s}") for s in range(1, 6)])
        kb.row(_btn("⬅️ Назад", "sc:cfg"))
        return text, kb

    def rules_text_and_kb(self, page: int = 0) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        aresp = self._flag("auto_responder")
        rules = self.store.list_auto_rules() if hasattr(self.store, "list_auto_rules") else []
        total = len(rules)
        pages = max(1, math.ceil(total / _RULES_PER_PAGE))
        page = max(0, min(int(page), pages - 1))
        with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
            self._rules_page = page

        start = page * _RULES_PER_PAGE
        chunk = rules[start : start + _RULES_PER_PAGE]

        if chunk:
            rows = [
                f"#{r.get('id')} <code>{_esc(r.get('trigger'))}</code> → {_esc(_trim_text(r.get('response') or '', 80))}"
                for r in chunk
            ]
            body = "\n".join(rows)
        else:
            body = "Правил пока нет. Формат добавления: <code>фраза = ответ</code>."

        page_suffix = f" · стр. {page + 1}/{pages}" if pages > 1 else ""
        text = (
            f"🤖 <b>Правила автоответчика ({total})</b>{page_suffix}\n"
            f"Статус: <b>{'ВКЛ' if aresp else 'ВЫКЛ'}</b>\n\n"
            f"{body}"
        )
        kb = InlineKeyboardMarkup(row_width=3)
        kb.row(_btn(f"{'🟢' if aresp else '🔴'} Автоответчик", "sc:tg:aresp"))
        kb.row(_btn("➕ Добавить", "sc:rule:add", style="primary"))
        del_btns = [
            _btn(f"🗑 #{r.get('id')}", f"sc:rule:d:{r.get('id')}", style="danger")
            for r in chunk
            if r.get("id") is not None
        ]
        for i in range(0, len(del_btns), 3):
            kb.row(*del_btns[i : i + 3])
        if pages > 1:
            nav_btns = []
            if page > 0:
                nav_btns.append(_btn("◀️", f"sc:rules:p:{page - 1}"))
            nav_btns.append(_btn(f"{page + 1}/{pages}", "sc:noop"))
            if page + 1 < pages:
                nav_btns.append(_btn("▶️", f"sc:rules:p:{page + 1}"))
            kb.row(*nav_btns)
        kb.row(_btn("⬅️ Назад", "sc:cfg"))
        return text, kb

    def ntf_text_and_kb(self) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        nm = self._flag("notify_messages")
        no = self._flag("notify_orders")
        nr = self._flag("notify_reviews")
        ne = self._flag("notify_errors")

        text = (
            "🔔 <b>Уведомления Telegram</b>\n\n"
            f"💬 Сообщения: <b>{'ВКЛ' if nm else 'ВЫКЛ'}</b>\n"
            f"🛒 Заказы: <b>{'ВКЛ' if no else 'ВЫКЛ'}</b>\n"
            f"⭐ Отзывы: <b>{'ВКЛ' if nr else 'ВЫКЛ'}</b>\n"
            f"⚠️ Ошибки: <b>{'ВКЛ' if ne else 'ВЫКЛ'}</b>"
        )
        kb = InlineKeyboardMarkup(row_width=2)
        kb.add(
            _btn(f"{'🟢' if nm else '🔴'} Сообщения", "sc:tg:nm"),
            _btn(f"{'🟢' if no else '🔴'} Заказы", "sc:tg:no"),
        )
        kb.add(
            _btn(f"{'🟢' if nr else '🔴'} Отзывы", "sc:tg:nr"),
            _btn(f"{'🟢' if ne else '🔴'} Ошибки", "sc:tg:ne"),
        )
        kb.add(_btn("⬅️ Назад", "sc:cfg"))
        return text, kb

    def blacklist_text_and_kb(self, page: int = 0) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        entries = list(self.store.blacklist_list() if hasattr(self.store, "blacklist_list") else [])
        total = len(entries)
        pages = max(1, math.ceil(total / _BL_PER_PAGE))
        page = max(0, min(int(page), pages - 1))

        key_map: dict[str, dict[str, Any]] = {}
        for idx, e in enumerate(entries):
            raw_id = str(e.get("buyer_id") or e.get("username") or idx)
            key_map[_short_cb_key(raw_id)] = e

        with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
            self._bl_cache = entries
            self._bl_page = page
            self._bl_key_map = key_map

        start = page * _BL_PER_PAGE
        chunk = entries[start : start + _BL_PER_PAGE]

        if chunk:
            rows = []
            for local_i, e in enumerate(chunk):
                uname = str(e.get("username") or "")
                bid = str(e.get("buyer_id") or "")
                label = uname or bid or f"#{start + local_i + 1}"
                reason = str(e.get("reason") or "").strip()
                r_part = f" — {_esc(_trim_text(reason, 44))}" if reason else ""
                rows.append(f"• <code>{_esc(label)}</code>{r_part}")
            body = "\n".join(rows)
        else:
            body = "Чёрный список пуст."

        page_suffix = f" · стр. {page + 1}/{pages}" if pages > 1 else ""
        text = f"🚫 <b>Чёрный список ({total})</b>{page_suffix}\n\n{body}"
        kb = InlineKeyboardMarkup(row_width=2)
        for local_i, e in enumerate(chunk):
            raw_id = str(e.get("buyer_id") or e.get("username") or (start + local_i))
            bkey = _short_cb_key(raw_id)
            label = str(e.get("username") or e.get("buyer_id") or f"#{start + local_i + 1}")
            kb.row(_btn(f"❌ {_trim_text(label, 28)}", f"sc:bl:d:{bkey}", style="danger"))
        if pages > 1:
            nav_btns = []
            if page > 0:
                nav_btns.append(_btn("◀️", f"sc:bl:p:{page - 1}"))
            nav_btns.append(_btn(f"{page + 1}/{pages}", "sc:noop"))
            if page + 1 < pages:
                nav_btns.append(_btn("▶️", f"sc:bl:p:{page + 1}"))
            kb.row(*nav_btns)
        kb.row(_btn("➕ Добавить", "sc:bl:add", style="primary"))
        kb.row(_btn("⬅️ Назад", "sc:cfg"))
        return text, kb

    def creds_text_and_kb(self) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        api_mask = mask_secret(os.environ.get("STARVELL_API_KEY", ""))
        sess_mask = mask_secret(os.environ.get("STARVELL_SESSION", ""))
        sid_mask = mask_secret(os.environ.get("STARVELL_SID", ""))
        web_st = "🟢 активна" if self.cardinal.web else "🔴 не задана"

        text = (
            "🔑 <b>API и Куки Starvell</b>\n\n"
            f"API-ключ: <code>{_esc(api_mask)}</code>\n"
            f"Session: <code>{_esc(sess_mask)}</code>\n"
            f"SID: <code>{_esc(sid_mask)}</code>\n"
            f"Веб-сессия: {web_st}"
        )
        kb = InlineKeyboardMarkup(row_width=2)
        kb.add(
            _btn("🔑 API-ключ", "sc:set:api", style="primary"),
            _btn("🍪 Куки", "sc:set:cookies", style="primary"),
        )
        kb.add(_btn("⬅️ Назад", "sc:tech"))
        return text, kb

    # ---------------------------------------------------- push-уведомления
    def _order_alert_text_and_kb(
        self, osid: int, meta: dict[str, Any], status_note: str = ""
    ) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        order_id = str(meta.get("order_id") or "")
        display_id = str(meta.get("display_id") or order_id)
        buyer_id = str(meta.get("buyer_id") or "")
        buyer_username = str(meta.get("buyer_username") or "Покупатель")
        chat_id = str(meta.get("chat_id") or "")
        title = str(meta.get("title") or "Заказ")
        amount = int(meta.get("amount") or 1)
        price_str = _fmt_price_rub(meta)
        in_bl = self.store.is_blacklisted(buyer_id=buyer_id, username=buyer_username)
        bl_badge = " · 🚫 <b>В ЧС</b>" if in_bl else ""

        lines = [
            f"🛒 <b>Новый заказ #{_esc(display_id)}</b>{bl_badge}",
            f"👤 Покупатель: <code>{_esc(buyer_username)}</code>",
            f"📦 Товар: {_esc(title)} (×{amount})",
            f"💰 Сумма: <b>{price_str}</b>",
        ]
        if status_note:
            lines.append(f"\n{status_note}")
        text = "\n".join(lines)

        kb = InlineKeyboardMarkup(row_width=2)
        row1 = []
        if order_id:
            row1.append(_url_btn("🌐 Заказ", f"https://starvell.com/orders/{order_id}"))
        if chat_id:
            sid = self.store.chat_short_id(chat_id)
            row1.append(_btn("💬 Чат", f"sc:cr:{sid}", style="primary"))
        if row1:
            kb.row(*row1)
        if not status_note:
            kb.row(
                _btn("✅ Подтвердить", f"sc:oc:{osid}", style="success"),
                _btn("💸 Возврат", f"sc:or:{osid}", style="danger"),
            )
            kb.row(_btn("🚫 ЧС", f"sc:bl:o:{osid}", style="danger"))
        return text, kb

    def notify_new_message(self, message: Any, chat: Any = None) -> None:
        if self._is_headless() or not self._flag("notify_messages"):
            return
        from telebot.types import InlineKeyboardMarkup

        chat_id = str(getattr(message, "chat_id", "") or "")
        if not chat_id:
            return
        sid = self.store.chat_short_id(chat_id)
        author = str(getattr(message, "author", "") or "Покупатель")
        author_id = str(getattr(message, "author_id", "") or "")
        msg_text = str(getattr(message, "text", "") or "").strip()
        imgs = getattr(message, "images", None) or []
        if not msg_text and imgs:
            msg_text = "[изображение]"
        elif not msg_text:
            msg_text = "—"

        in_bl = self.store.is_blacklisted(buyer_id=author_id, username=author)
        bl_badge = " · 🚫 <b>В ЧС</b>" if in_bl else ""
        text = (
            f"💬 <b>Новое сообщение</b> · <code>{_esc(author)}</code>{bl_badge}\n\n"
            f"{_esc(_trim_text(msg_text, 1500, single_line=False))}"
        )
        kb = InlineKeyboardMarkup(row_width=2)
        kb.add(
            _btn("💬 Ответить", f"sc:cr:{sid}", style="primary"),
            _btn("📜 История", f"sc:ch:{sid}"),
        )
        kb.add(_btn("🚫 ЧС", f"sc:bl:c:{sid}", style="danger"))

        for uid in list(self._get_admin_ids()):
            try:
                sent = self._safe_send(uid, text, reply_markup=kb)
                msg_id = getattr(sent, "message_id", None)
                if msg_id is not None:
                    self.store.save_tg_msg_link(uid, int(msg_id), chat_id)
            except Exception as exc:
                log.debug("notify_new_message err: %s", exc)

    def notify_new_order(self, order: Any) -> None:
        if self._is_headless() or not self._flag("notify_orders"):
            return
        order_id = str(getattr(order, "id", "") or "")
        if not order_id:
            return
        buyer_id = str(getattr(order, "buyer_id", "") or "")
        buyer_username = str(getattr(order, "buyer_username", "") or "")
        chat_id = str(getattr(order, "chat_id", "") or "")
        title = str(getattr(order, "title", "") or getattr(order, "description", "") or "")
        amount = max(1, _safe_int(getattr(order, "amount", 1), 1))
        price = _safe_float(getattr(order, "price", 0.0), 0.0)
        display_id = str(getattr(order, "short_id", "") or order_id)

        osid = self.store.order_short_id(
            order_id,
            buyer_id=buyer_id,
            buyer_username=buyer_username,
            chat_id=chat_id,
            title=title,
            amount=amount,
            price=price,
            display_id=display_id,
        )
        meta = {
            "order_id": order_id,
            "buyer_id": buyer_id,
            "buyer_username": buyer_username,
            "chat_id": chat_id,
            "title": title,
            "amount": amount,
            "price": price,
            "display_id": display_id,
        }
        text, kb = self._order_alert_text_and_kb(osid, meta)
        for uid in list(self._get_admin_ids()):
            try:
                sent = self._safe_send(uid, text, reply_markup=kb)
                msg_id = getattr(sent, "message_id", None)
                if chat_id and msg_id is not None:
                    self.store.save_tg_msg_link(uid, int(msg_id), chat_id)
            except Exception as exc:
                log.debug("notify_new_order err: %s", exc)

    def notify_new_review(
        self, info: dict[str, Any], auto_replied: bool = False, reply_text: str = ""
    ) -> None:
        if self._is_headless() or not self._flag("notify_reviews"):
            return
        from telebot.types import InlineKeyboardMarkup

        rating = _safe_int(info.get("rating") or info.get("stars"), 0)
        stars_str = "⭐" * max(0, min(5, rating)) if rating > 0 else "—"
        buyer = str(info.get("buyer_username") or info.get("author") or "Покупатель")
        order_id = str(info.get("order_id") or info.get("orderId") or "")
        display_id = str(info.get("display_id") or info.get("short_id") or order_id or "—")
        review_text = str(info.get("text") or info.get("content") or "").strip() or "Без текста"

        if auto_replied:
            ar_line = f"✅ Автоответ отправлен: <i>{_esc(_trim_text(reply_text, 200))}</i>"
        else:
            ar_line = "ℹ️ Автоответ не отправлен"

        text = (
            f"⭐ <b>Новый отзыв</b> ({stars_str})\n"
            f"👤 Покупатель: <code>{_esc(buyer)}</code>\n"
            f"🧾 Заказ: <code>{_esc(display_id)}</code>\n\n"
            f"{_esc(_trim_text(review_text, 1000, single_line=False))}\n\n"
            f"{ar_line}"
        )
        kb = None
        if order_id:
            kb = InlineKeyboardMarkup(row_width=1)
            kb.add(_url_btn("🌐 Заказ на Starvell", f"https://starvell.com/orders/{order_id}"))

        for uid in list(self._get_admin_ids()):
            try:
                self._safe_send(uid, text, reply_markup=kb)
            except Exception as exc:
                log.debug("notify_new_review err: %s", exc)

    def notify_error(self, message: str) -> None:
        if self._is_headless() or not self._flag("notify_errors"):
            return
        redacted = _redact_secrets(str(message or ""))
        if any(tok in redacted for tok in ("Traceback", "Exception", "Error:", "HTTP ", "status=", "401", "403", "429", "502", "503", "504")):
            friendly = _redact_secrets(format_user_error(RuntimeError(redacted)))
        else:
            friendly = _trim_text(redacted, 600, single_line=False)
        body = f"⚠️ <b>Ошибка Starvell Cardinal</b>\n\n{_esc(friendly)}"
        for uid in list(self._get_admin_ids()):
            try:
                self._safe_send(uid, body)
            except Exception as exc:
                log.debug("notify_error err: %s", exc)

    # -------------------------------------------------------------- действия
    def do_bump(self, progress: ProgressAnimator | None = None) -> str:
        """Поднимает активные лоты через официальный SellerAPI.bump(game_id, sorted_unique_cids)."""
        try:
            if self.cardinal.web:
                offers = self.cardinal.web.list_my_offers("ACTIVE")
            else:
                offers = [
                    {
                        "gameId": (row.get("extra") or {}).get("gameId"),
                        "categoryId": (row.get("extra") or {}).get("categoryId") or row.get("node"),
                    }
                    for row in self.store.offers()
                    if row.get("is_active")
                ]

            by_game: dict[int, set[int]] = {}
            for o in offers:
                gid = o.get("gameId")
                cid = o.get("categoryId")
                if gid is not None and cid is not None:
                    try:
                        by_game.setdefault(int(gid), set()).add(int(cid))
                    except (TypeError, ValueError):
                        continue

            if not by_game:
                return "Нет активных лотов с категориями для поднятия."

            bumped_games: list[int] = []
            errors: list[str] = []
            sorted_gids = sorted(by_game)
            total_games = len(sorted_gids)
            for idx, gid in enumerate(sorted_gids, start=1):
                cids = sorted(by_game[gid])
                if progress is not None:
                    progress.update("Поднимаем лоты на Starvell", step=idx, total=total_games)
                try:
                    self.cardinal.api.bump(gid, cids)
                    bumped_games.append(gid)
                except Exception as exc:
                    log.warning("bump game %s err: %s", gid, exc)
                    errors.append(f"игра {gid}: {format_user_error(exc)}")

            if bumped_games:
                self.store.set("last_bump_ts", str(int(time.time())))
            if errors and not bumped_games:
                return f"⚠️ Не удалось поднять: {'; '.join(errors)}"
            if errors:
                return f"✅ Подняты лоты (игр: {len(bumped_games)}); ошибки: {'; '.join(errors)}"
            return f"✅ Подняты лоты (игр: {len(bumped_games)})"
        except Exception as exc:
            log.warning("do_bump err: %s", exc)
            return f"⚠️ {format_user_error(exc)}"

    def _screen_by_name(self, name: str) -> tuple[str, Any]:
        if name == "offers":
            return self.offers_text_and_kb(self._offers_page, refresh=False, fetch=False)
        if name == "chats":
            return self.chats_text_and_kb(self._chats_page, refresh=False)
        if name.startswith("ch:"):
            try:
                sid = int(name.split(":", 1)[1])
                return self.chat_view_text_and_kb(sid)
            except ValueError:
                return self.chats_text_and_kb(self._chats_page, refresh=False)
        if name == "sys":
            return self.sys_text_and_kb(refresh=False)
        if name == "help":
            return self.help_text_and_kb()
        if name == "plugins":
            return self.plugins_text_and_kb(self._plugins_page)
        if name.startswith("pv:"):
            pkey = name.split(":", 1)[1]
            fname = self._resolve_plugin_key(pkey)
            if fname:
                return self.plugin_card_text_and_kb(fname)
            return self.plugins_text_and_kb(self._plugins_page)
        if name in ("cfg", "settings"):
            return self.cfg_text_and_kb()
        if name == "orders":
            return self.orders_text_and_kb()
        if name == "rev":
            return self.reviews_cfg_text_and_kb()
        if name == "rules":
            return self.rules_text_and_kb(self._rules_page)
        if name == "ntf":
            return self.ntf_text_and_kb()
        if name == "bl":
            return self.blacklist_text_and_kb(self._bl_page)
        if name == "creds":
            return self.creds_text_and_kb()
        if name == "fees":
            return self.fees_text_and_kb()
        if name == "tech":
            return self.tech_text_and_kb()
        if name in ("diag", "tech:diag"):
            return self.diag_text_and_kb()
        return self.main_text_and_kb()

    # ----------------------------------------------------------- регистрация
    def register(self) -> None:
        if self._is_headless():
            return
        bot = self.bot

        @bot.message_handler(commands=["start", "menu"])
        def _cmd_menu(msg):
            if not self._is_admin(msg):
                return
            uid = self._extract_user_id(msg, msg.chat.id)
            self._clear_state(msg.chat.id, uid)
            self._send_main_card(msg.chat.id, refresh=False)

        @bot.message_handler(commands=["help"])
        def _cmd_help(msg):
            if not self._is_admin(msg):
                return
            uid = self._extract_user_id(msg, msg.chat.id)
            self._clear_state(msg.chat.id, uid)
            text, kb = self.help_text_and_kb()
            self._safe_send(msg.chat.id, text, reply_markup=kb)

        @bot.message_handler(commands=["plugins"])
        def _cmd_plugins(msg):
            if not self._is_admin(msg):
                return
            uid = self._extract_user_id(msg, msg.chat.id)
            self._clear_state(msg.chat.id, uid)
            text, kb = self.plugins_text_and_kb(page=0)
            self._safe_send(msg.chat.id, text, reply_markup=kb)

        @bot.message_handler(commands=["cancel"])
        def _cmd_cancel(msg):
            if not self._is_admin(msg):
                return
            uid = self._extract_user_id(msg, msg.chat.id)
            had_core = self._clear_state(msg.chat.id, uid)
            had_plugin = False
            tg = getattr(self.cardinal, "telegram", None)
            if tg is not None:
                try:
                    if hasattr(tg, "get_state") and tg.get_state(msg.chat.id, uid):
                        had_plugin = True
                        tg.clear_state(msg.chat.id, uid)
                except Exception:
                    pass
            if had_core or had_plugin:
                from telebot.types import InlineKeyboardMarkup

                kb = InlineKeyboardMarkup(row_width=1)
                kb.add(_btn("⬅️ В меню", "sc:main", style="primary"))
                self._safe_reply(msg, "✅ Ввод отменён.", reply_markup=kb)
            else:
                self._safe_reply(msg, "Нет активного ввода.")

        @bot.callback_query_handler(func=lambda c: (c.data or "").startswith("sc:"))
        def _cb(call):
            if not self._is_admin(call):
                self._safe_answer(call.id, "⛔ Доступ запрещён", show_alert=True)
                return
            if getattr(call, "message", None) is None:
                self._safe_answer(call.id)
                return
            data = call.data or ""
            cid = call.message.chat.id
            mid = call.message.message_id
            uid = self._extract_user_id(call, cid)
            try:
                if data == "sc:noop":
                    self._safe_answer(call.id)
                    return

                # Сбрасываем незавершённое FSM-состояние при любом не-FSM навигационном клике
                _is_fsm_enter = (
                    data.startswith("sc:cr:")
                    or data.startswith("sc:rev:e:")
                    or data in ("sc:padd", "sc:edit:ar", "sc:rule:add", "sc:bl:add", "sc:set:api", "sc:set:cookies")
                )
                if not _is_fsm_enter:
                    self._clear_state(cid, uid)

                if data == "sc:main":
                    self._send_main_card(cid, refresh=False, msg=call.message, msg_id=mid, call_id=call.id)
                    return

                if data == "sc:main:r":
                    self._send_main_card(cid, refresh=True, msg=call.message, msg_id=mid, call_id=call.id)
                    return

                if data == "sc:help":
                    text, kb = self.help_text_and_kb()
                    self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
                    return

                if data == "sc:sys":
                    text, kb = self.sys_text_and_kb(refresh=False)
                    self._send_section_card(
                        cid,
                        text,
                        kb,
                        bg_theme="accounts",
                        title="Профиль",
                        badge_text=str(getattr(self.cardinal, "username", "") or f"v{STARVELL_VERSION}"),
                        msg=call.message,
                        msg_id=mid,
                        call_id=call.id,
                    )
                    return

                if data == "sc:sys:r":
                    text, kb = self.sys_text_and_kb(refresh=True)
                    self._send_section_card(
                        cid,
                        text,
                        kb,
                        bg_theme="accounts",
                        title="Профиль",
                        badge_text=str(getattr(self.cardinal, "username", "") or f"v{STARVELL_VERSION}"),
                        msg=call.message,
                        msg_id=mid,
                        call_id=call.id,
                    )
                    return

                if data.startswith("sc:cancel:"):
                    target = data.split(":", 2)[2]
                    self._awaiting_state.pop(cid, None)
                    if target == "main":
                        self._send_main_card(cid, refresh=False, msg=call.message, msg_id=mid, call_id=call.id)
                        return
                    text, kb = self._screen_by_name(target)
                    if target == "offers":
                        total = len(self._offers_cache)
                        active_cnt = sum(1 for o in self._offers_cache if o.get("isActive"))
                        self._send_section_card(
                            cid,
                            text,
                            kb,
                            bg_theme="reseller",
                            title="Лоты",
                            badge_text=f"{active_cnt} активных из {total}",
                            msg=call.message,
                            msg_id=mid,
                            call_id=call.id,
                        )
                        return
                    if target == "chats":
                        self._send_section_card(
                            cid,
                            text,
                            kb,
                            bg_theme="chats",
                            title="Чаты",
                            badge_text=f"{len(self._chats_cache)} диалогов",
                            msg=call.message,
                            msg_id=mid,
                            call_id=call.id,
                        )
                        return
                    if target == "plugins":
                        active_plg = sum(1 for _, is_act in self._plugins_cache if is_act)
                        self._send_section_card(
                            cid,
                            text,
                            kb,
                            bg_theme="plugins",
                            title="Плагины",
                            badge_text=f"{active_plg} подключено",
                            msg=call.message,
                            msg_id=mid,
                            call_id=call.id,
                        )
                        return
                    if target == "sys":
                        self._send_section_card(
                            cid,
                            text,
                            kb,
                            bg_theme="accounts",
                            title="Профиль",
                            badge_text=str(getattr(self.cardinal, "username", "") or f"v{STARVELL_VERSION}"),
                            msg=call.message,
                            msg_id=mid,
                            call_id=call.id,
                        )
                        return
                    if target == "orders":
                        self._send_section_card(
                            cid,
                            text,
                            kb,
                            bg_theme="orders",
                            title="Заказы",
                            badge_text="",
                            msg=call.message,
                            msg_id=mid,
                            call_id=call.id,
                        )
                        return
                    if target == "fees":
                        recs = self.cardinal.commissions.list_all() if getattr(self.cardinal, "commissions", None) else []
                        self._send_section_card(
                            cid,
                            text,
                            kb,
                            bg_theme="stats",
                            title="Комиссии",
                            badge_text=f"{len(recs)} категорий",
                            msg=call.message,
                            msg_id=mid,
                            call_id=call.id,
                        )
                        return
                    if target in ("cfg", "settings"):
                        self._send_section_card(
                            cid,
                            text,
                            kb,
                            bg_theme="settings",
                            title="Настройки",
                            badge_text=f"v{STARVELL_VERSION}",
                            msg=call.message,
                            msg_id=mid,
                            call_id=call.id,
                        )
                        return
                    if target == "tech":
                        self._send_section_card(
                            cid,
                            text,
                            kb,
                            bg_theme="settings",
                            title="Тех. раздел",
                            badge_text="ТЕХ",
                            msg=call.message,
                            msg_id=mid,
                            call_id=call.id,
                        )
                        return
                    if target in ("diag", "tech:diag"):
                        self._send_section_card(
                            cid,
                            text,
                            kb,
                            bg_theme="settings",
                            title="Диагностика",
                            badge_text="СИСТЕМА",
                            msg=call.message,
                            msg_id=mid,
                            call_id=call.id,
                        )
                        return
                    self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
                    return

                if data == "sc:offers":
                    text, kb = self.offers_text_and_kb(page=0, refresh=False, fetch=True)
                    total = len(self._offers_cache)
                    active_cnt = sum(1 for o in self._offers_cache if o.get("isActive"))
                    self._send_section_card(
                        cid,
                        text,
                        kb,
                        bg_theme="reseller",
                        title="Лоты",
                        badge_text=f"{active_cnt} активных из {total}",
                        msg=call.message,
                        msg_id=mid,
                        call_id=call.id,
                    )
                    return

                if data == "sc:offers:r":
                    self._safe_answer(call.id, "Обновляем лоты…")
                    animator = ProgressAnimator(
                        self.bot,
                        cid,
                        mid,
                        "Обновляем лоты…",
                        msg=call.message,
                    )
                    animator.update("Загружаем список со Starvell", force=True)
                    try:
                        text, kb = self.offers_text_and_kb(page=0, refresh=True, fetch=True)
                        with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
                            total = len(self._offers_cache)
                            active_cnt = sum(1 for o in self._offers_cache if o.get("isActive"))
                        self._send_section_card(
                            cid,
                            text,
                            kb,
                            bg_theme="reseller",
                            title="Лоты",
                            badge_text=f"{active_cnt} активных из {total}",
                            msg=animator.msg,
                            msg_id=animator.msg_id,
                        )
                    except Exception as exc:
                        log.warning("sc:offers:r err: %s", exc)
                        from telebot.types import InlineKeyboardMarkup

                        err_kb = InlineKeyboardMarkup(row_width=1)
                        err_kb.add(_btn("⬅️ Назад", "sc:offers"))
                        safe_edit_text(
                            self.bot,
                            cid,
                            f"⚠️ <b>Не удалось обновить лоты</b>\n\n{_esc(format_user_error(exc))}",
                            reply_markup=err_kb,
                            msg=animator.msg,
                            msg_id=animator.msg_id,
                        )
                    return

                if data.startswith("sc:offers:p:"):
                    try:
                        page = int(data.split(":", 3)[3])
                    except ValueError:
                        page = 0
                    text, kb = self.offers_text_and_kb(page=page, refresh=False, fetch=False)
                    total = len(self._offers_cache)
                    active_cnt = sum(1 for o in self._offers_cache if o.get("isActive"))
                    self._send_section_card(
                        cid,
                        text,
                        kb,
                        bg_theme="reseller",
                        title="Лоты",
                        badge_text=f"{active_cnt} активных из {total}",
                        msg=call.message,
                        msg_id=mid,
                        call_id=call.id,
                    )
                    return

                if data.startswith("sc:ot:"):
                    raw_key = data.split(":", 2)[2]
                    hit: dict[str, Any] | None = None
                    with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
                        target_pid = self._offer_key_map.get(raw_key)
                        if target_pid:
                            for o in self._offers_cache:
                                if str(o.get("publicId") or "") == target_pid:
                                    hit = o
                                    break
                        elif raw_key.isdigit():
                            idx = int(raw_key)
                            if 0 <= idx < len(self._offers_cache):
                                hit = self._offers_cache[idx]
                    pid = str(hit.get("publicId") or "") if isinstance(hit, dict) else ""
                    if hit is not None and pid:
                        new_act = not bool(hit.get("isActive"))
                        self.cardinal.api.offer_partial_update(pid, isActive=new_act)
                        with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
                            hit["isActive"] = new_act
                        self._safe_answer(call.id, "🟢 Включён" if new_act else "⚪ Выключен")
                        text, kb = self.offers_text_and_kb(page=self._offers_page, refresh=False, fetch=False)
                    else:
                        self._safe_answer(call.id, "Список устарел, обновляю...")
                        text, kb = self.offers_text_and_kb(page=0, refresh=True, fetch=True)
                    with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
                        total = len(self._offers_cache)
                        active_cnt = sum(1 for o in self._offers_cache if o.get("isActive"))
                    self._send_section_card(
                        cid,
                        text,
                        kb,
                        bg_theme="reseller",
                        title="Лоты",
                        badge_text=f"{active_cnt} активных из {total}",
                        msg=call.message,
                        msg_id=mid,
                    )
                    return

                if data == "sc:bump":
                    self._safe_answer(call.id, "Поднимаем лоты…")
                    animator = ProgressAnimator(
                        self.bot,
                        cid,
                        mid,
                        "Поднимаем лоты…",
                        msg=call.message,
                    )
                    animator.update("Поднимаем лоты на Starvell", force=True)
                    try:
                        res = self.do_bump(progress=animator)
                        text, kb = self.offers_text_and_kb(page=self._offers_page, refresh=False, fetch=False)
                        with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
                            total = len(self._offers_cache)
                            active_cnt = sum(1 for o in self._offers_cache if o.get("isActive"))
                        status_line = _esc(_trim_text(res, 160))
                        self._send_section_card(
                            cid,
                            f"{status_line}\n\n{text}",
                            kb,
                            bg_theme="reseller",
                            title="Лоты",
                            badge_text=f"{active_cnt} активных из {total}",
                            msg=animator.msg,
                            msg_id=animator.msg_id,
                        )
                    except Exception as exc:
                        log.warning("sc:bump err: %s", exc)
                        from telebot.types import InlineKeyboardMarkup

                        err_kb = InlineKeyboardMarkup(row_width=1)
                        err_kb.add(_btn("⬅️ Назад", "sc:offers"))
                        safe_edit_text(
                            self.bot,
                            cid,
                            f"⚠️ <b>Не удалось поднять лоты</b>\n\n{_esc(format_user_error(exc))}",
                            reply_markup=err_kb,
                            msg=animator.msg,
                            msg_id=animator.msg_id,
                        )
                    return

                if data == "sc:fees":
                    text, kb = self.fees_text_and_kb()
                    recs = self.cardinal.commissions.list_all() if getattr(self.cardinal, "commissions", None) else []
                    self._send_section_card(
                        cid,
                        text,
                        kb,
                        bg_theme="stats",
                        title="Комиссии",
                        badge_text=f"{len(recs)} категорий",
                        msg=call.message,
                        msg_id=mid,
                        call_id=call.id,
                    )
                    return

                # ------------------------------------------------ живые чаты
                if data == "sc:chats":
                    text, kb = self.chats_text_and_kb(page=0, refresh=False)
                    self._send_section_card(
                        cid,
                        text,
                        kb,
                        bg_theme="chats",
                        title="Чаты",
                        badge_text=f"{len(self._chats_cache)} диалогов",
                        msg=call.message,
                        msg_id=mid,
                        call_id=call.id,
                    )
                    return

                if data == "sc:chats:r":
                    text, kb = self.chats_text_and_kb(page=0, refresh=True)
                    self._send_section_card(
                        cid,
                        text,
                        kb,
                        bg_theme="chats",
                        title="Чаты",
                        badge_text=f"{len(self._chats_cache)} диалогов",
                        msg=call.message,
                        msg_id=mid,
                        call_id=call.id,
                    )
                    return

                if data.startswith("sc:chats:p:"):
                    try:
                        page = int(data.split(":", 3)[3])
                    except ValueError:
                        page = 0
                    text, kb = self.chats_text_and_kb(page=page, refresh=False)
                    self._send_section_card(
                        cid,
                        text,
                        kb,
                        bg_theme="chats",
                        title="Чаты",
                        badge_text=f"{len(self._chats_cache)} диалогов",
                        msg=call.message,
                        msg_id=mid,
                        call_id=call.id,
                    )
                    return

                if data == "sc:orders":
                    text, kb = self.orders_text_and_kb()
                    today_cnt = 0
                    if hasattr(self.store, "order_period_stats"):
                        try:
                            today_ts, week_ts = period_cutoffs()
                            st = self.store.order_period_stats(today_ts, week_ts) or {}
                            today_cnt = int(st.get("today_orders", 0) or 0)
                        except Exception:
                            today_cnt = 0
                    self._send_section_card(
                        cid,
                        text,
                        kb,
                        bg_theme="orders",
                        title="Заказы",
                        badge_text=f"{today_cnt} сегодня",
                        msg=call.message,
                        msg_id=mid,
                        call_id=call.id,
                    )
                    return

                if data.startswith("sc:ch:"):
                    try:
                        sid = int(data.split(":", 2)[2])
                    except ValueError:
                        self._safe_answer(call.id, "⚠️ Неверный чат")
                        return
                    text, kb = self.chat_view_text_and_kb(sid)
                    self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
                    return

                if data.startswith("sc:cread:"):
                    try:
                        sid = int(data.split(":", 2)[2])
                    except ValueError:
                        self._safe_answer(call.id, "⚠️ Неверный чат")
                        return
                    chat_id = self.store.chat_id_by_short(sid)
                    if not chat_id:
                        self._safe_answer(call.id, "⚠️ Чат не найден")
                        return
                    self.cardinal.api.read_chat(chat_id)
                    self._safe_answer(call.id, "✅ Прочитано")
                    return

                if data.startswith("sc:cr:"):
                    try:
                        sid = int(data.split(":", 2)[2])
                    except ValueError:
                        self._safe_answer(call.id, "⚠️ Неверный чат")
                        return
                    chat_id = self.store.chat_id_by_short(sid)
                    if not chat_id:
                        self._safe_answer(call.id, "⚠️ Чат не найден")
                        return
                    _, peer_name = self._chat_peer_info(None, chat_id)
                    self._set_state(cid, f"chat_reply:{sid}", uid)
                    self._safe_edit(
                        f"💬 Отправьте ответ для <b>{_esc(peer_name or f'Чат #{sid}')}</b>:",
                        cid,
                        mid,
                        reply_markup=self._cancel_kb(f"ch:{sid}"),
                        call_id=call.id,
                        msg=call.message,
                    )
                    return

                # -------------------------------------------------- плагины
                if data == "sc:plugins" or data.startswith("sc:plugins:p:"):
                    page = 0
                    if data.startswith("sc:plugins:p:"):
                        try:
                            page = int(data.split(":", 3)[3])
                        except ValueError:
                            page = 0
                    text, kb = self.plugins_text_and_kb(page=page)
                    with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
                        active_plg = sum(1 for _, is_act in self._plugins_cache if is_act)
                    self._send_section_card(
                        cid,
                        text,
                        kb,
                        bg_theme="plugins",
                        title="Плагины",
                        badge_text=f"{active_plg} подключено",
                        msg=call.message,
                        msg_id=mid,
                        call_id=call.id,
                    )
                    return

                if data.startswith("sc:pv:"):
                    raw_key = data.split(":", 2)[2]
                    target_name = self._resolve_plugin_key(raw_key)
                    if not target_name:
                        self._safe_answer(call.id, "⚠️ Плагин не найден")
                        text, kb = self.plugins_text_and_kb(page=self._plugins_page)
                        self._safe_edit(text, cid, mid, reply_markup=kb, msg=call.message)
                        return
                    text, kb = self.plugin_card_text_and_kb(target_name)
                    self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
                    return

                if data.startswith("sc:pt:"):
                    raw_key = data.split(":", 2)[2]
                    target_name = self._resolve_plugin_key(raw_key)
                    if not target_name:
                        self._safe_answer(call.id, "⚠️ Плагин не найден")
                        text, kb = self.plugins_text_and_kb(page=self._plugins_page)
                        self._safe_edit(text, cid, mid, reply_markup=kb, msg=call.message)
                        return
                    try:
                        is_now_active, state_word = self.toggle_plugin_file(target_name)
                    except ValueError:
                        self._safe_answer(call.id, "⛔ Недопустимый путь плагина", show_alert=True)
                        return
                    except FileNotFoundError:
                        self._safe_answer(call.id, "⚠️ Файл плагина не найден")
                        text, kb = self.plugins_text_and_kb(page=self._plugins_page)
                        self._safe_edit(text, cid, mid, reply_markup=kb, msg=call.message)
                        return
                    except PermissionError:
                        self._safe_answer(
                            call.id,
                            "🔒 Файл плагина занят другой программой или нет прав доступа. Закройте его и повторите попытку.",
                            show_alert=True,
                        )
                        return
                    except OSError as exc:
                        log.warning("toggle_plugin_file(%s) OSError: %s", target_name, exc)
                        self._safe_answer(
                            call.id,
                            "❌ Не удалось переместить файл плагина. Проверьте права доступа к папке.",
                            show_alert=True,
                        )
                        return
                    notice = (
                        f"✅ Плагин <b>{_esc(state_word)}</b>. "
                        "Изменения вступят в силу после перезапуска Starvell Cardinal."
                    )
                    self._safe_answer(call.id, "🟢 Включён" if is_now_active else "🔴 Отключён")
                    text, kb = self.plugin_card_text_and_kb(target_name, notice=notice)
                    self._safe_edit(text, cid, mid, reply_markup=kb, msg=call.message)
                    return

                if data.startswith("sc:pd:ok:"):
                    raw_key = data.split(":", 3)[3]
                    target_name = self._resolve_plugin_key(raw_key)
                    if not target_name:
                        self._safe_answer(call.id, "⚠️ Плагин не найден")
                        text, kb = self.plugins_text_and_kb(page=self._plugins_page)
                        self._safe_edit(text, cid, mid, reply_markup=kb, msg=call.message)
                        return
                    meta = self._read_plugin_meta(target_name)
                    try:
                        deleted = self.delete_plugin_file(target_name)
                    except ValueError:
                        self._safe_answer(call.id, "⛔ Недопустимый путь плагина", show_alert=True)
                        return
                    except PermissionError:
                        self._safe_answer(
                            call.id,
                            "🔒 Не удалось удалить плагин: файл занят другой программой или нет прав доступа.",
                            show_alert=True,
                        )
                        return
                    except OSError as exc:
                        log.warning("delete_plugin_file(%s) OSError: %s", target_name, exc)
                        self._safe_answer(
                            call.id,
                            "❌ Ошибка файловой системы при удалении плагина.",
                            show_alert=True,
                        )
                        return
                    from telebot.types import InlineKeyboardMarkup

                    kb = InlineKeyboardMarkup(row_width=1)
                    if deleted:
                        self._safe_answer(call.id, "🗑 Плагин удалён")
                        kb.add(_btn("🔄 Перезапустить", "sc:rst", style="danger"))
                        kb.add(_btn("⬅️ Назад", "sc:plugins"))
                        msg_text = (
                            f"✅ Плагин «<b>{_esc(_trim_text(meta['name'], 100))}</b>» "
                            f"(<code>{_esc(target_name)}</code>) удалён.\n\n"
                            "⚠️ Изменения вступят в силу после перезапуска Starvell Cardinal."
                        )
                    else:
                        self._safe_answer(call.id, "⚠️ Файл уже удалён")
                        kb.add(_btn("⬅️ Назад", "sc:plugins"))
                        msg_text = "⚠️ Файл плагина не найден."
                    self._safe_edit(msg_text, cid, mid, reply_markup=kb, msg=call.message)
                    return

                if data.startswith("sc:pd:"):
                    raw_key = data.split(":", 2)[2]
                    target_name = self._resolve_plugin_key(raw_key)
                    if not target_name:
                        self._safe_answer(call.id, "⚠️ Плагин не найден")
                        text, kb = self.plugins_text_and_kb(page=self._plugins_page)
                        self._safe_edit(text, cid, mid, reply_markup=kb, msg=call.message)
                        return
                    text, kb = self.plugin_delete_confirm_text_and_kb(target_name)
                    self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
                    return

                if data == "sc:padd":
                    self._set_state(cid, "plg_upload", uid)
                    self._safe_edit(
                        "📎 Отправьте <code>.py</code> файл плагина в этот чат.",
                        cid,
                        mid,
                        reply_markup=self._cancel_kb("plugins"),
                        call_id=call.id,
                        msg=call.message,
                    )
                    return

                if data == "sc:rst":
                    text, kb = self.restart_confirm_text_and_kb(back_cb="sc:plugins")
                    self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
                    return

                if data == "sc:rst:tech":
                    text, kb = self.restart_confirm_text_and_kb(back_cb="sc:tech")
                    self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
                    return

                if data == "sc:rst:ok":
                    self._safe_answer(call.id, "🔄 Перезапускаю...")
                    self._safe_edit("🔄 Перезапускаю <b>Starvell Cardinal</b>...", cid, mid, msg=call.message)
                    threading.Timer(1.0, self._perform_restart).start()
                    return

                # ------------------------------------------------ настройки
                if data in ("sc:cfg", "sc:settings"):
                    text, kb = self.cfg_text_and_kb()
                    self._send_section_card(
                        cid,
                        text,
                        kb,
                        bg_theme="settings",
                        title="Настройки",
                        badge_text=f"v{STARVELL_VERSION}",
                        msg=call.message,
                        msg_id=mid,
                        call_id=call.id,
                    )
                    return

                if data == "sc:upd":
                    text, kb = self.update_text_and_kb()
                    self._send_section_card(
                        cid,
                        text,
                        kb,
                        bg_theme="settings",
                        title="Обновления",
                        badge_text="UPDATE",
                        msg=call.message,
                        msg_id=mid,
                        call_id=call.id,
                    )
                    return

                if data == "sc:upd:go":
                    with self._update_lock:
                        if self._update_inflight:
                            self._safe_answer(call.id, "⏳ Обновление уже выполняется...", show_alert=True)
                            return
                        self._update_inflight = True
                    self._safe_answer(call.id, "⬆️ Запускаю обновление...")
                    self._safe_edit(
                        "⏳ <b>Устанавливаю обновление Starvell Cardinal...</b>\n\nПожалуйста, подождите.",
                        cid,
                        mid,
                        msg=call.message,
                    )

                    def _run_tg_update() -> None:
                        from telebot.types import InlineKeyboardMarkup

                        try:
                            res = starvell_updater.apply_update(self.root)
                        except Exception as exc:
                            res = {"ok": False, "error": str(exc)}
                        finally:
                            with self._update_lock:
                                self._update_inflight = False

                        if res.get("ok"):
                            rver = str(res.get("remote_version") or "")
                            cnt = int(res.get("updated_files") or 0)
                            chg = str(res.get("changelog") or "").strip()
                            msg_lines = [
                                f"✅ <b>Обновление до v{_esc(rver)} установлено!</b>",
                                f"Обновлено файлов: <b>{cnt}</b>.",
                            ]
                            if chg:
                                msg_lines.append(f"\n📝 {_esc(_trim_text(chg, 400, single_line=False))}")
                            msg_lines.append("\nНажмите «🔄 Перезапустить», чтобы применить изменения.")
                            rst_kb = InlineKeyboardMarkup(row_width=1)
                            rst_kb.add(_btn("🔄 Перезапустить", "sc:rst", style="primary"))
                            rst_kb.add(_btn("⬅️ Назад", "sc:settings"))
                            try:
                                self._safe_send(cid, "\n".join(msg_lines), reply_markup=rst_kb)
                            except Exception as exc:
                                log.debug("tg update success send err: %s", exc)
                        else:
                            err = _esc(res.get("error") or "Неизвестная ошибка при обновлении.")
                            err_kb = InlineKeyboardMarkup(row_width=1)
                            err_kb.add(_btn("🔄 Проверить снова", "sc:upd"))
                            err_kb.add(_btn("⬅️ Назад", "sc:settings"))
                            try:
                                self._safe_send(
                                    cid,
                                    f"❌ <b>Не удалось установить обновление</b>\n\n{err}",
                                    reply_markup=err_kb,
                                )
                            except Exception as exc:
                                log.debug("tg update error send err: %s", exc)

                    threading.Thread(target=_run_tg_update, daemon=True, name="sv-tg-updater").start()
                    return

                if data == "sc:tech":
                    text, kb = self.tech_text_and_kb()
                    self._send_section_card(
                        cid,
                        text,
                        kb,
                        bg_theme="settings",
                        title="Тех. раздел",
                        badge_text="ТЕХ",
                        msg=call.message,
                        msg_id=mid,
                        call_id=call.id,
                    )
                    return

                if data in ("sc:tech:diag", "sc:tech:diag:r"):
                    text, kb = self.diag_text_and_kb()
                    self._send_section_card(
                        cid,
                        text,
                        kb,
                        bg_theme="settings",
                        title="Диагностика",
                        badge_text="СИСТЕМА",
                        msg=call.message,
                        msg_id=mid,
                        call_id=call.id,
                    )
                    return

                if data.startswith("sc:tg:"):
                    short = data.split(":", 2)[2]
                    if short == "abi":
                        cur_min = max(30, _safe_int(self.store.get("auto_bump_interval_min"), 240))
                        next_min = _BUMP_INTERVAL_PRESETS[0]
                        for preset in _BUMP_INTERVAL_PRESETS:
                            if preset > cur_min:
                                next_min = preset
                                break
                        self.store.set("auto_bump_interval_min", str(next_min))
                        text, kb = self.cfg_text_and_kb()
                        self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
                        return
                    store_key = _TOGGLE_KEY_MAP.get(short)
                    if store_key:
                        self._toggle(store_key)
                    if short == "arev":
                        text, kb = self.reviews_cfg_text_and_kb()
                    elif short == "aresp":
                        text, kb = self.rules_text_and_kb(self._rules_page)
                    elif short in ("nm", "no", "nr", "ne"):
                        text, kb = self.ntf_text_and_kb()
                    else:
                        text, kb = self.cfg_text_and_kb()
                    self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
                    return

                if data == "sc:edit:ar":
                    self._set_state(cid, "ar_text", uid)
                    cur = self.store.get("auto_reply_text") or ""
                    self._safe_edit(
                        f"✏️ Отправьте новый текст приветствия.\n\nТекущий:\n<code>{_esc(cur)}</code>",
                        cid,
                        mid,
                        reply_markup=self._cancel_kb("cfg"),
                        call_id=call.id,
                        msg=call.message,
                    )
                    return

                # --------------------------------------------------- отзывы
                if data == "sc:rev":
                    text, kb = self.reviews_cfg_text_and_kb()
                    self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
                    return

                if data.startswith("sc:rev:e:"):
                    star_s = data.split(":", 3)[3]
                    if star_s not in ("1", "2", "3", "4", "5"):
                        self._safe_answer(call.id, "⚠️ Неверная оценка")
                        return
                    cur = self._review_tpl(int(star_s))
                    self._set_state(cid, f"review_tpl:{star_s}", uid)
                    self._safe_edit(
                        f"⭐ Отправьте шаблон ответа на отзыв <b>{star_s}★</b> "
                        f"(или <code>-</code> чтобы очистить).\n\nТекущий:\n<code>{_esc(cur or '—')}</code>",
                        cid,
                        mid,
                        reply_markup=self._cancel_kb("rev"),
                        call_id=call.id,
                        msg=call.message,
                    )
                    return

                # -------------------------------------------------- команды
                if data == "sc:rules" or data.startswith("sc:rules:p:"):
                    page = 0
                    if data.startswith("sc:rules:p:"):
                        try:
                            page = int(data.split(":", 3)[3])
                        except ValueError:
                            page = 0
                    text, kb = self.rules_text_and_kb(page=page)
                    self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
                    return

                if data == "sc:rule:add":
                    self._set_state(cid, "rule_add", uid)
                    self._safe_edit(
                        "🤖 Отправьте правило в формате:\n<code>фраза = ответ</code>",
                        cid,
                        mid,
                        reply_markup=self._cancel_kb("rules"),
                        call_id=call.id,
                        msg=call.message,
                    )
                    return

                if data.startswith("sc:rule:d:"):
                    try:
                        rule_id = int(data.split(":", 3)[3])
                    except ValueError:
                        self._safe_answer(call.id, "⚠️ Неверный ID правила")
                        return
                    ok = self.store.delete_auto_rule(rule_id)
                    self._safe_answer(call.id, "🗑 Удалено" if ok else "Не найдено")
                    text, kb = self.rules_text_and_kb(page=self._rules_page)
                    self._safe_edit(text, cid, mid, reply_markup=kb, msg=call.message)
                    return

                # ---------------------------------------------- уведомления
                if data == "sc:ntf":
                    text, kb = self.ntf_text_and_kb()
                    self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
                    return

                # --------------------------------------------- чёрный список
                if data == "sc:bl" or data.startswith("sc:bl:p:"):
                    page = 0
                    if data.startswith("sc:bl:p:"):
                        try:
                            page = int(data.split(":", 3)[3])
                        except ValueError:
                            page = 0
                    text, kb = self.blacklist_text_and_kb(page=page)
                    self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
                    return

                if data == "sc:bl:add":
                    self._set_state(cid, "bl_add", uid)
                    self._safe_edit(
                        "🚫 Отправьте ник или ID покупателя (можно с причиной через пробел):",
                        cid,
                        mid,
                        reply_markup=self._cancel_kb("bl"),
                        call_id=call.id,
                        msg=call.message,
                    )
                    return

                if data.startswith("sc:bl:d:"):
                    raw_key = data.split(":", 3)[3]
                    entry: dict[str, Any] | None = None
                    with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
                        if not self._bl_cache and hasattr(self.store, "blacklist_list"):
                            self._bl_cache = list(self.store.blacklist_list())
                            self._bl_key_map = {
                                _short_cb_key(str(e.get("buyer_id") or e.get("username") or i)): e
                                for i, e in enumerate(self._bl_cache)
                            }
                        entry = self._bl_key_map.get(raw_key)
                        if entry is None and raw_key.isdigit():
                            idx = int(raw_key)
                            if 0 <= idx < len(self._bl_cache):
                                entry = self._bl_cache[idx]
                    if entry is not None:
                        ident = str(entry.get("buyer_id") or entry.get("username") or "")
                        if ident:
                            self.store.blacklist_remove(ident)
                        self._safe_answer(call.id, "✅ Убран из ЧС")
                    else:
                        self._safe_answer(call.id, "Список обновлён")
                    text, kb = self.blacklist_text_and_kb(page=self._bl_page)
                    self._safe_edit(text, cid, mid, reply_markup=kb, msg=call.message)
                    return

                if data.startswith("sc:bl:c:"):
                    try:
                        sid = int(data.split(":", 3)[3])
                    except ValueError:
                        self._safe_answer(call.id, "⚠️ Неверный чат")
                        return
                    chat_id = self.store.chat_id_by_short(sid)
                    if not chat_id:
                        self._safe_answer(call.id, "⚠️ Чат не найден")
                        return
                    pid, uname = self._chat_peer_info(None, chat_id)
                    ident = pid or uname
                    if not ident:
                        self._safe_answer(call.id, "⚠️ Покупатель не определён")
                        return
                    if self.store.is_blacklisted(buyer_id=pid, username=uname):
                        self.store.blacklist_remove(ident)
                        self._safe_answer(call.id, "✅ Убран из ЧС")
                    else:
                        self.store.blacklist_add(ident, username=uname, reason="tg_chat")
                        self._safe_answer(call.id, "🚫 Добавлен в ЧС")
                    # Обновляем бейдж ЧС в окне просмотра чата (не трогаем push-сниппет нового сообщения)
                    orig_text = str(getattr(call.message, "text", "") or getattr(call.message, "caption", "") or "")
                    if "Новое сообщение" not in orig_text:
                        text, kb = self.chat_view_text_and_kb(sid)
                        self._safe_edit(text, cid, mid, reply_markup=kb, msg=call.message)
                    return

                if data.startswith("sc:bl:o:"):
                    try:
                        osid = int(data.split(":", 3)[3])
                    except ValueError:
                        self._safe_answer(call.id, "⚠️ Неверный заказ")
                        return
                    meta = self.store.order_meta_by_short(osid)
                    if not meta:
                        self._safe_answer(call.id, "⚠️ Заказ не найден")
                        return
                    pid = str(meta.get("buyer_id") or "")
                    uname = str(meta.get("buyer_username") or "")
                    ident = pid or uname
                    if not ident:
                        self._safe_answer(call.id, "⚠️ Покупатель не определён")
                        return
                    if self.store.is_blacklisted(buyer_id=pid, username=uname):
                        self.store.blacklist_remove(ident)
                        self._safe_answer(call.id, "✅ Убран из ЧС")
                    else:
                        self.store.blacklist_add(ident, username=uname, reason="tg_order")
                        self._safe_answer(call.id, "🚫 Добавлен в ЧС")
                    text, kb = self._order_alert_text_and_kb(osid, meta)
                    self._safe_edit(text, cid, mid, reply_markup=kb, msg=call.message)
                    return

                # ------------------------ быстрые действия по заказам (2-step)
                if data.startswith("sc:oc:ok:"):
                    try:
                        osid = int(data.split(":", 3)[3])
                    except ValueError:
                        self._safe_answer(call.id, "⚠️ Неверный заказ")
                        return
                    meta = self.store.order_meta_by_short(osid)
                    if not meta or not meta.get("order_id"):
                        self._safe_answer(call.id, "⚠️ Заказ не найден")
                        return
                    self.cardinal.api.mark_seller_completed(meta["order_id"])
                    text, kb = self._order_alert_text_and_kb(
                        osid, meta, status_note="✅ <b>Заказ подтверждён продавцом.</b>"
                    )
                    self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
                    return

                if data.startswith("sc:oc:no:"):
                    try:
                        osid = int(data.split(":", 3)[3])
                    except ValueError:
                        self._safe_answer(call.id, "⚠️ Неверный заказ")
                        return
                    meta = self.store.order_meta_by_short(osid)
                    if not meta:
                        self._safe_answer(call.id, "⚠️ Заказ не найден")
                        return
                    text, kb = self._order_alert_text_and_kb(osid, meta)
                    self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
                    return

                if data.startswith("sc:oc:"):
                    try:
                        osid = int(data.split(":", 2)[2])
                    except ValueError:
                        self._safe_answer(call.id, "⚠️ Неверный заказ")
                        return
                    meta = self.store.order_meta_by_short(osid)
                    if not meta:
                        self._safe_answer(call.id, "⚠️ Заказ не найден")
                        return
                    from telebot.types import InlineKeyboardMarkup

                    disp = str(meta.get("display_id") or meta.get("order_id") or osid)
                    kb = InlineKeyboardMarkup(row_width=2)
                    kb.add(
                        _btn("✅ Подтвердить", f"sc:oc:ok:{osid}", style="success"),
                        _btn("❌ Отмена", f"sc:oc:no:{osid}"),
                    )
                    self._safe_edit(
                        f"✅ Подтвердить выполнение заказа <code>#{_esc(disp)}</code>?",
                        cid,
                        mid,
                        reply_markup=kb,
                        call_id=call.id,
                        msg=call.message,
                    )
                    return

                if data.startswith("sc:or:ok:"):
                    try:
                        osid = int(data.split(":", 3)[3])
                    except ValueError:
                        self._safe_answer(call.id, "⚠️ Неверный заказ")
                        return
                    meta = self.store.order_meta_by_short(osid)
                    if not meta or not meta.get("order_id"):
                        self._safe_answer(call.id, "⚠️ Заказ не найден")
                        return
                    self.cardinal.api.refund(meta["order_id"])
                    text, kb = self._order_alert_text_and_kb(
                        osid, meta, status_note="💸 <b>Возврат по заказу оформлен.</b>"
                    )
                    self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
                    return

                if data.startswith("sc:or:no:"):
                    try:
                        osid = int(data.split(":", 3)[3])
                    except ValueError:
                        self._safe_answer(call.id, "⚠️ Неверный заказ")
                        return
                    meta = self.store.order_meta_by_short(osid)
                    if not meta:
                        self._safe_answer(call.id, "⚠️ Заказ не найден")
                        return
                    text, kb = self._order_alert_text_and_kb(osid, meta)
                    self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
                    return

                if data.startswith("sc:or:"):
                    try:
                        osid = int(data.split(":", 2)[2])
                    except ValueError:
                        self._safe_answer(call.id, "⚠️ Неверный заказ")
                        return
                    meta = self.store.order_meta_by_short(osid)
                    if not meta:
                        self._safe_answer(call.id, "⚠️ Заказ не найден")
                        return
                    from telebot.types import InlineKeyboardMarkup

                    disp = str(meta.get("display_id") or meta.get("order_id") or osid)
                    kb = InlineKeyboardMarkup(row_width=2)
                    kb.add(
                        _btn("💸 Вернуть", f"sc:or:ok:{osid}", style="danger"),
                        _btn("❌ Отмена", f"sc:or:no:{osid}"),
                    )
                    self._safe_edit(
                        f"💸 Оформить возврат по заказу <code>#{_esc(disp)}</code>?",
                        cid,
                        mid,
                        reply_markup=kb,
                        call_id=call.id,
                        msg=call.message,
                    )
                    return

                # ------------------------------------------------ API и Куки
                if data == "sc:creds":
                    text, kb = self.creds_text_and_kb()
                    self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
                    return

                if data == "sc:set:api":
                    self._set_state(cid, "set_api", uid)
                    self._safe_edit(
                        "🔑 Отправьте новый <code>STARVELL_API_KEY</code>.\n"
                        "Сообщение с ключом будет удалено сразу после получения.",
                        cid,
                        mid,
                        reply_markup=self._cancel_kb("creds"),
                        call_id=call.id,
                        msg=call.message,
                    )
                    return

                if data == "sc:set:cookies":
                    self._set_state(cid, "set_cookies", uid)
                    self._safe_edit(
                        "🍪 Отправьте куки Starvell (текстом Netscape / <code>Cookie: ...</code> / "
                        "<code>session=...</code> и <code>sid=...</code>) или загрузите <code>cookies.txt</code>.\n"
                        "Сообщение будет удалено сразу после получения.",
                        cid,
                        mid,
                        reply_markup=self._cancel_kb("creds"),
                        call_id=call.id,
                        msg=call.message,
                    )
                    return

                self._safe_answer(call.id)
            except Exception as exc:
                log.warning("callback %s err: %s", data, exc)
                self._safe_answer(call.id, f"⚠️ {format_user_error(exc)}"[:190], show_alert=True)

        # ----------------------------------------------------- FSM-хендлеры
        def _msg_state(m: Any) -> str:
            return self._get_state(m.chat.id, self._extract_user_id(m, m.chat.id)) or ""

        @bot.message_handler(
            content_types=["document"],
            func=lambda m: _msg_state(m) == "plg_upload",
        )
        def _on_plugin_doc(msg):
            if not self._is_admin(msg):
                return
            uid = self._extract_user_id(msg, msg.chat.id)
            doc = msg.document
            raw_fname = str(getattr(doc, "file_name", "") or "")
            fname = Path(raw_fname).name
            if (
                raw_fname != fname
                or fname.startswith(".")
                or not _PLUGIN_FILENAME_RE.fullmatch(fname)
                or self._safe_plugin_target(self.plugins_dir, fname) is None
            ):
                self._safe_reply(
                    msg,
                    "❌ Недопустимое имя файла. Используйте латиницу/цифры и расширение <code>.py</code>.",
                    reply_markup=self._cancel_kb("plugins"),
                )
                return
            file_size = _safe_int(getattr(doc, "file_size", 0), 0)
            if file_size > _PLUGIN_MAX_BYTES:
                self._safe_reply(
                    msg,
                    "❌ Файл слишком большой (максимум 2 МБ).",
                    reply_markup=self._cancel_kb("plugins"),
                )
                return
            tmp_path: Path | None = None
            tmp_pyc: Path | None = None
            try:
                finfo = bot.get_file(doc.file_id)
                raw = bot.download_file(finfo.file_path)
                if len(raw) > _PLUGIN_MAX_BYTES:
                    self._safe_reply(
                        msg,
                        "❌ Файл слишком большой (максимум 2 МБ).",
                        reply_markup=self._cancel_kb("plugins"),
                    )
                    return
                self.plugins_dir.mkdir(parents=True, exist_ok=True)
                dst = self.plugins_dir / fname
                with tempfile.NamedTemporaryFile(
                    mode="wb", prefix=".plg_tmp_", suffix=".py", dir=self.plugins_dir, delete=False
                ) as tf:
                    tf.write(raw)
                    tmp_path = Path(tf.name)
                tmp_pyc = Path(str(tmp_path) + "c")
                py_compile.compile(str(tmp_path), cfile=str(tmp_pyc), doraise=True)
                os.replace(tmp_path, dst)
                tmp_path = None
                # Удаляем дубликат из plugins_disabled/, если был
                try:
                    (self.disabled_dir / fname).unlink(missing_ok=True)
                except OSError as dup_exc:
                    log.warning("не удалось удалить дубликат %s из plugins_disabled: %s", fname, dup_exc)
                self._clear_state(msg.chat.id, uid)
                text, kb = self.plugins_text_and_kb()
                from telebot.types import InlineKeyboardMarkup

                rst_kb = InlineKeyboardMarkup(row_width=1)
                rst_kb.add(_btn("🔄 Перезапустить", "sc:rst", style="danger"))
                self._safe_reply(
                    msg,
                    f"✅ Плагин <code>{_esc(fname)}</code> сохранён и проверен.\n"
                    "Изменения вступят в силу после перезапуска Starvell Cardinal.",
                    reply_markup=rst_kb,
                )
                self._safe_send(msg.chat.id, text, reply_markup=kb)
            except py_compile.PyCompileError as exc:
                safe_err = _sanitize_pycompile_error(exc, fname)
                self._safe_reply(
                    msg,
                    f"❌ Ошибка синтаксиса плагина: <code>{_esc(safe_err)}</code>",
                    reply_markup=self._cancel_kb("plugins"),
                )
            except PermissionError:
                self._safe_reply(
                    msg,
                    "❌ Не удалось сохранить плагин: файл занят другой программой или нет прав на запись.",
                    reply_markup=self._cancel_kb("plugins"),
                )
            except Exception as exc:
                log.warning("plugin upload err: %s", exc)
                self._safe_reply(
                    msg,
                    f"❌ Ошибка проверки плагина: {_esc(format_user_error(exc))}",
                    reply_markup=self._cancel_kb("plugins"),
                )
            finally:
                if tmp_path is not None:
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                if tmp_pyc is not None:
                    try:
                        tmp_pyc.unlink(missing_ok=True)
                    except OSError:
                        pass

        @bot.message_handler(
            content_types=["text"],
            func=lambda m: _msg_state(m) == "ar_text" and not (m.text or "").startswith("/"),
        )
        def _on_ar_text(msg):
            if not self._is_admin(msg):
                return
            uid = self._extract_user_id(msg, msg.chat.id)
            self.store.set("auto_reply_text", (msg.text or "").strip())
            self._clear_state(msg.chat.id, uid)
            text, kb = self.cfg_text_and_kb()
            self._safe_reply(msg, "✅ Текст приветствия обновлён.")
            self._safe_send(msg.chat.id, text, reply_markup=kb)

        @bot.message_handler(
            content_types=["text"],
            func=lambda m: _msg_state(m).startswith("chat_reply:")
            and not (m.text or "").startswith("/"),
        )
        def _on_chat_reply(msg):
            if not self._is_admin(msg):
                return
            uid = self._extract_user_id(msg, msg.chat.id)
            state = self._get_state(msg.chat.id, uid) or ""
            try:
                sid = int(state.split(":", 1)[1])
            except ValueError:
                self._clear_state(msg.chat.id, uid)
                return
            chat_id = self.store.chat_id_by_short(sid)
            if not chat_id:
                self._clear_state(msg.chat.id, uid)
                self._safe_reply(msg, "⚠️ Чат не найден.")
                return
            body = (msg.text or "").strip()
            if not body:
                return
            try:
                self.cardinal.api.send_message(chat_id, body)
                self._clear_state(msg.chat.id, uid)
                text, kb = self.chat_view_text_and_kb(sid)
                self._safe_reply(msg, "✅ Сообщение отправлено.")
                self._safe_send(msg.chat.id, text, reply_markup=kb)
            except Exception as exc:
                log.warning("chat_reply err: %s", exc)
                self._safe_reply(
                    msg,
                    f"❌ {_esc(format_user_error(exc))}",
                    reply_markup=self._cancel_kb(f"ch:{sid}"),
                )

        @bot.message_handler(
            content_types=["text"],
            func=lambda m: _msg_state(m).startswith("review_tpl:")
            and not (m.text or "").startswith("/"),
        )
        def _on_review_tpl(msg):
            if not self._is_admin(msg):
                return
            uid = self._extract_user_id(msg, msg.chat.id)
            state = self._get_state(msg.chat.id, uid) or ""
            star_s = state.split(":", 1)[1]
            if star_s not in ("1", "2", "3", "4", "5"):
                self._clear_state(msg.chat.id, uid)
                return
            raw = (msg.text or "").strip()
            val = "" if raw == "-" else raw
            self._set_review_tpl(int(star_s), val)
            self._clear_state(msg.chat.id, uid)
            text, kb = self.reviews_cfg_text_and_kb()
            note = f"✅ Шаблон для {star_s}★ очищен." if not val else f"✅ Шаблон для {star_s}★ обновлён."
            self._safe_reply(msg, note)
            self._safe_send(msg.chat.id, text, reply_markup=kb)

        @bot.message_handler(
            content_types=["text"],
            func=lambda m: _msg_state(m) == "rule_add" and not (m.text or "").startswith("/"),
        )
        def _on_rule_add(msg):
            if not self._is_admin(msg):
                return
            uid = self._extract_user_id(msg, msg.chat.id)
            raw = (msg.text or "").strip()
            if "=" not in raw:
                self._safe_reply(
                    msg,
                    "❌ Используйте формат: <code>фраза = ответ</code>",
                    reply_markup=self._cancel_kb("rules"),
                )
                return
            trig, resp = raw.split("=", 1)
            trig = trig.strip()
            resp = resp.strip()
            if not trig or not resp:
                self._safe_reply(
                    msg,
                    "❌ Фраза и ответ не могут быть пустыми.",
                    reply_markup=self._cancel_kb("rules"),
                )
                return
            self.store.upsert_auto_rule(trig, resp, match_mode="exact")
            self._clear_state(msg.chat.id, uid)
            text, kb = self.rules_text_and_kb()
            self._safe_reply(msg, "✅ Правило добавлено.")
            self._safe_send(msg.chat.id, text, reply_markup=kb)

        @bot.message_handler(
            content_types=["text"],
            func=lambda m: _msg_state(m) == "bl_add" and not (m.text or "").startswith("/"),
        )
        def _on_bl_add(msg):
            if not self._is_admin(msg):
                return
            uid = self._extract_user_id(msg, msg.chat.id)
            raw = (msg.text or "").strip()
            if not raw:
                return
            parts = raw.split(None, 1)
            ident = parts[0].strip()
            reason = parts[1].strip() if len(parts) > 1 else ""
            if ident.isdigit() or _UUID_LIKE_RE.fullmatch(ident):
                self.store.blacklist_add(ident, username="", reason=reason)
            else:
                self.store.blacklist_add(ident, username=ident, reason=reason)
            self._clear_state(msg.chat.id, uid)
            text, kb = self.blacklist_text_and_kb()
            self._safe_reply(msg, f"🚫 <code>{_esc(ident)}</code> добавлен в ЧС.")
            self._safe_send(msg.chat.id, text, reply_markup=kb)

        @bot.message_handler(
            content_types=["text"],
            func=lambda m: _msg_state(m) == "set_api" and not (m.text or "").startswith("/"),
        )
        def _on_set_api(msg):
            if not self._is_admin(msg):
                return
            uid = self._extract_user_id(msg, msg.chat.id)
            raw_key = (msg.text or "").strip()
            self._safe_delete(msg.chat.id, msg.message_id)
            if not raw_key:
                self._safe_send(
                    msg.chat.id,
                    "❌ API-ключ не может быть пустым.",
                    reply_markup=self._cancel_kb("creds"),
                )
                return
            try:
                res = self.cardinal.reload_credentials(api_key=raw_key)
                update_env_file(self.env_path, {"STARVELL_API_KEY": raw_key})
                self._clear_state(msg.chat.id, uid)
                text, kb = self.creds_text_and_kb()
                uname = (res or {}).get("username") or getattr(self.cardinal, "username", "") or "—"
                self._safe_send(
                    msg.chat.id,
                    f"✅ API-ключ обновлён (аккаунт: <code>{_esc(uname)}</code>).\n\n" + text,
                    reply_markup=kb,
                )
            except Exception as exc:
                log.warning("set_api err: %s", exc)
                self._safe_send(
                    msg.chat.id,
                    f"❌ Ключ не прошёл проверку: {_esc(format_user_error(exc))}",
                    reply_markup=self._cancel_kb("creds"),
                )

        @bot.message_handler(
            content_types=["text", "document"],
            func=lambda m: _msg_state(m) == "set_cookies"
            and (m.content_type == "document" or not (m.text or "").startswith("/")),
        )
        def _on_set_cookies(msg):
            if not self._is_admin(msg):
                return
            uid = self._extract_user_id(msg, msg.chat.id)
            raw_text = ""
            if msg.content_type == "document" and getattr(msg, "document", None):
                try:
                    finfo = bot.get_file(msg.document.file_id)
                    raw_bytes = bot.download_file(finfo.file_path)
                    raw_text = raw_bytes.decode("utf-8", errors="ignore")
                except Exception as exc:
                    self._safe_delete(msg.chat.id, msg.message_id)
                    log.warning("set_cookies file read err: %s", exc)
                    self._safe_send(
                        msg.chat.id,
                        f"❌ Не удалось прочитать файл: {_esc(format_user_error(exc))}",
                        reply_markup=self._cancel_kb("creds"),
                    )
                    return
            else:
                raw_text = msg.text or ""

            self._safe_delete(msg.chat.id, msg.message_id)
            parsed = parse_netscape_cookies(raw_text)
            if not parsed.get("session") and not parsed.get("sid"):
                self._safe_send(
                    msg.chat.id,
                    "❌ Не найдены <code>session</code> / <code>sid</code> для starvell.com.",
                    reply_markup=self._cancel_kb("creds"),
                )
                return

            try:
                self.cardinal.reload_credentials(
                    session_cookie=parsed.get("session"),
                    sid_cookie=parsed.get("sid"),
                )
                updates: dict[str, str] = {}
                if parsed.get("session"):
                    updates["STARVELL_SESSION"] = parsed["session"]
                if parsed.get("sid"):
                    updates["STARVELL_SID"] = parsed["sid"]
                update_env_file(self.env_path, updates)
                self._clear_state(msg.chat.id, uid)
                text, kb = self.creds_text_and_kb()
                self._safe_send(
                    msg.chat.id,
                    "✅ Веб-куки проверены и сохранены.\n\n" + text,
                    reply_markup=kb,
                )
            except Exception as exc:
                log.warning("set_cookies err: %s", exc)
                self._safe_send(
                    msg.chat.id,
                    f"❌ Куки не прошли проверку: {_esc(format_user_error(exc))}",
                    reply_markup=self._cancel_kb("creds"),
                )

        @bot.message_handler(
            content_types=["text"],
            func=lambda m: getattr(m, "reply_to_message", None) is not None
            and not _msg_state(m)
            and not (m.text or "").startswith("/"),
        )
        def _on_native_reply(msg):
            if not self._is_admin(msg):
                return
            replied = getattr(msg, "reply_to_message", None)
            replied_id = getattr(replied, "message_id", None)
            if replied_id is None:
                return
            sv_chat_id = self.store.get_tg_msg_chat(msg.chat.id, int(replied_id))
            if not sv_chat_id:
                return
            body = (msg.text or "").strip()
            if not body:
                return
            from telebot.types import InlineKeyboardMarkup

            try:
                self.cardinal.api.send_message(sv_chat_id, body)
                sid = self.store.chat_short_id(sv_chat_id)
                kb = InlineKeyboardMarkup(row_width=1)
                kb.add(_btn("📜 История", f"sc:ch:{sid}"))
                self._safe_reply(msg, "✅ Отправлено в чат Starvell", reply_markup=kb)
            except Exception as exc:
                log.warning("native_reply err: %s", exc)
                self._safe_reply(msg, f"❌ {_esc(format_user_error(exc))}")

    def _perform_restart(self) -> None:
        """Аккуратный перезапуск: использует cardinal.request_restart() или мягкий self-execv."""
        req_restart = getattr(self.cardinal, "request_restart", None)
        if callable(req_restart):
            try:
                req_restart()
                return
            except Exception as exc:
                log.warning("cardinal.request_restart() failed, falling back to execv: %s", exc)
        try:
            self.stop_background_tasks()
        except Exception:
            pass
        stop_poll = getattr(self.tg, "stop_polling", None)
        if callable(stop_poll):
            try:
                stop_poll()
            except Exception:
                pass
        close_store = getattr(self.store, "close", None)
        if callable(close_store):
            try:
                close_store()
            except Exception:
                pass
        try:
            logging.shutdown()
        except Exception:
            pass
        cmd = [sys.executable, *sys.argv]
        try:
            if sys.platform == "win32":
                subprocess.Popen(cmd, close_fds=True)
                os._exit(0)
                return
            os.execv(sys.executable, cmd)
        except Exception:
            os._exit(1)

    def set_bot_commands(self) -> bool:
        if self._is_headless():
            return True
        try:
            from telebot.types import BotCommand

            cmds = [
                BotCommand("menu", "Панель управления Starvell Cardinal"),
                BotCommand("help", "Справка по разделам и плагинам"),
                BotCommand("cancel", "Отменить текущий ввод"),
            ]
            seen = {"menu", "help", "cancel"}
            for k, v in self.tg.commands.items():
                c = k.lstrip("/").strip()
                if c and c not in seen:
                    seen.add(c)
                    cmds.append(BotCommand(c, str(v)[:120]))
            self.bot.set_my_commands(cmds)
            return True
        except Exception as exc:
            err_code = getattr(exc, "error_code", None)
            err_low = str(exc).lower()
            if err_code in (401, 404) or "unauthorized" in err_low or "error code: 401" in err_low or "error code: 404" in err_low:
                log.error(
                    "Недействительный TG_BOT_TOKEN (Telegram API отклонил запрос: %s). "
                    "Проверьте токен бота от @BotFather в .env.",
                    exc,
                )
                return False
            log.debug("set_my_commands: %s", exc)
            return True

    def start_background_tasks(self) -> None:
        with self._bg_lock:
            if self._bg_started:
                return
            self._bg_stop.clear()
            self._bg_started = True
            t = threading.Thread(target=self._bg_loop, name="starvell-tg-bg", daemon=True)
            t.start()

    def stop_background_tasks(self) -> None:
        with self._bg_lock:
            self._bg_stop.set()
            self._bg_started = False

    def _bg_loop(self) -> None:
        while not self._bg_stop.is_set():
            try:
                now = int(time.time())
                if self._flag("eternal_online") and getattr(self.cardinal, "web", None):
                    last_on = _safe_int(self.store.get("last_online_ts"), 0)
                    if now - last_on >= 75:
                        try:
                            resp = self.cardinal.web.http.get("https://starvell.com/account/lots", timeout=15)
                            if getattr(resp, "status_code", 200) < 400:
                                self.store.set("last_online_ts", str(now))
                        except Exception as exc:
                            log.debug("eternal_online ping: %s", exc)
                if self._flag("auto_bump") and getattr(self.cardinal, "api", None):
                    interval = max(30, _safe_int(self.store.get("auto_bump_interval_min"), 240)) * 60
                    last_b = _safe_int(self.store.get("last_bump_ts"), 0)
                    if now >= self._next_bump_attempt_ts and (now - last_b) >= interval:
                        prev_ts = last_b
                        res = self.do_bump()
                        log.info("auto_bump: %s", res)
                        new_ts = _safe_int(self.store.get("last_bump_ts"), 0)
                        if new_ts > prev_ts:
                            self._bump_fail_count = 0
                            self._next_bump_attempt_ts = 0.0
                        else:
                            self._bump_fail_count += 1
                            backoff = min(interval, 900 * (2 ** min(self._bump_fail_count - 1, 3)))
                            self._next_bump_attempt_ts = float(now + backoff)
            except Exception as exc:
                log.debug("bg_loop err: %s", exc)
            self._bg_stop.wait(15.0)

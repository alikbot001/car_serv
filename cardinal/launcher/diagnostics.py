"""Headless-диагностика, маскирование секретов, парсинг кук и проверка подключений Starvell Cardinal."""
from __future__ import annotations

import datetime
import json
import os
import platform
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from cardinal.core.env import load_env, mask_secret, parse_netscape_cookies
from cardinal.core.paths import APP_VERSION, ENV_PATH, PROJECT_ROOT as ROOT

APP_TITLE = f"Starvell Cardinal v{APP_VERSION}"
RESTART_EXIT_CODE = 42
MAX_LOG_LINES = 5000

__all__ = [
    "APP_TITLE",
    "APP_VERSION",
    "MAX_LOG_LINES",
    "RESTART_EXIT_CODE",
    "ROOT",
    "_CTRL_MULTILINE_RE",
    "_CTRL_SINGLE_LINE_RE",
    "_INVISIBLE_CHARS_RE",
    "build_diagnostic_report",
    "classify_log_line",
    "looks_like_cookie_bundle",
    "redact_secrets",
    "run_connection_checks",
    "sanitize_all_fields",
    "sanitize_field_value",
]

# Невидимые и управляющие символы, которые часто попадают при копировании из браузера/TG
_INVISIBLE_CHARS_RE = re.compile(r"[\ufeff\u200b\u200c\u200d\u200e\u200f\u2060\u00ad]")
_CTRL_SINGLE_LINE_RE = re.compile(r"[\x00-\x1f\x7f]")
_CTRL_MULTILINE_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# Регулярные выражения для строгого скрытия секретов в диагностических отчётах
_RE_STV_KEY = re.compile(r"\bstv_[A-Za-z0-9._-]{4,}\b")
_RE_TG_BOT_URL_TOKEN = re.compile(r"(\bbot)(\d{6,15}:[A-Za-z0-9_-]{20,})")
_RE_TG_TOKEN = re.compile(r"\b\d{6,15}:[A-Za-z0-9_-]{20,}\b")
_RE_ENV_SECRET = re.compile(
    r"(?i)\b(STARVELL_API_KEY|TG_BOT_TOKEN|STARVELL_SESSION|STARVELL_SID)\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s;,]+)"
)
_RE_COOKIE_SECRET = re.compile(
    r"(?i)\b(session|sid)\s*=\s*(\"[^\"]*\"|'[^']*'|[^;\s\r\n,'\"\)\]}]+)"
)
_RE_AUTH_HEADER = re.compile(r"(?i)((?:Authorization|X-API-Key)\s*:\s*(?:Bearer\s+)?)([^\s\r\n,\"']+)")
_RE_JSON_SECRET = re.compile(
    r'(?i)("(?:session|sid|session_cookie|sid_cookie|api_key|apiKey|token|tg_bot_token|starvell_api_key)"\s*:\s*")([^"]+)(")'
)

_ENV_PREFIX_MAP: dict[str, tuple[str, ...]] = {
    "STARVELL_API_KEY": ("STARVELL_API_KEY", "API_KEY"),
    "TG_BOT_TOKEN": ("TG_BOT_TOKEN", "BOT_TOKEN"),
    "TG_ADMIN_ID": ("TG_ADMIN_ID", "ADMIN_ID", "ID"),
    "STARVELL_SESSION": ("STARVELL_SESSION", "SESSION"),
    "STARVELL_SID": ("STARVELL_SID", "SID"),
    "STARVELL_POLL_INTERVAL": ("STARVELL_POLL_INTERVAL", "POLL_INTERVAL"),
}

_ERROR_PATTERNS = (
    "traceback",
    "exception",
    " error",
    "error:",
    "critical",
    "ошибка",
    "[ошибка]",
    "❌",
    "errno",
    "modulenotfounderror",
    "importerror",
    "syntaxerror",
    "valueerror",
    "runtimeerror",
    "connectionerror",
    "timeout",
    "401 ",
    "403 ",
)
_WARN_PATTERNS = ("warning", "warn:", "⚠️", "предупреждение")
_SUCCESS_PATTERNS = ("аккаунт:", "запущен", "✅", "готово!", "успешно")


def redact_secrets(text: str, extra_secrets: list[str] | None = None) -> str:
    """Строго вырезает/маскирует все секреты (API-ключи Starvell, TG-токены, куки session/sid)."""
    if not text:
        return ""
    out = str(text)

    if extra_secrets:
        unique_secrets = sorted(
            {s.strip() for s in extra_secrets if isinstance(s, str) and len(s.strip()) >= 6},
            key=len,
            reverse=True,
        )
        for sec in unique_secrets:
            if sec in out:
                out = out.replace(sec, "[REDACTED]")

    lines = out.splitlines(keepends=True)
    cleaned_lines: list[str] = []
    for line in lines:
        if "\t" in line and "starvell.com" in line.lower():
            ending = ""
            body = line
            if body.endswith("\r\n"):
                ending, body = "\r\n", body[:-2]
            elif body.endswith("\n"):
                ending, body = "\n", body[:-1]
            parts = body.split("\t")
            if len(parts) >= 7 and parts[5].strip().lower() in ("session", "sid") and parts[6].strip():
                parts[6] = "[REDACTED]"
                line = "\t".join(parts) + ending
        cleaned_lines.append(line)
    out = "".join(cleaned_lines)

    out = _RE_TG_BOT_URL_TOKEN.sub(r"\1[TG_TOKEN_REDACTED]", out)
    out = _RE_TG_TOKEN.sub("[TG_TOKEN_REDACTED]", out)
    out = _RE_STV_KEY.sub("stv_[REDACTED]", out)
    out = _RE_ENV_SECRET.sub(r"\1=[REDACTED]", out)
    out = _RE_COOKIE_SECRET.sub(r"\1=[REDACTED]", out)
    out = _RE_AUTH_HEADER.sub(r"\1[REDACTED]", out)
    out = _RE_JSON_SECRET.sub(r"\1[REDACTED]\3", out)
    return out


def _strip_wrapping_quotes(val: str) -> str:
    s = val.strip()
    pairs = (('"', '"'), ("'", "'"), ("`", "`"), ("«", "»"))
    changed = True
    while changed and len(s) >= 2:
        changed = False
        for left, right in pairs:
            if s.startswith(left) and s.endswith(right):
                s = s[len(left) : -len(right)].strip()
                changed = True
                break
    return s


def sanitize_field_value(key: str, raw: str) -> str:
    """Очищает введённое значение поля от невидимых символов, кавычек и случайных префиксов."""
    if not raw:
        return ""
    s = str(raw).replace("\u00a0", " ")
    s = _INVISIBLE_CHARS_RE.sub("", s)
    s = _CTRL_SINGLE_LINE_RE.sub("", s).strip()

    if s.lower().startswith("export "):
        s = s[7:].strip()

    prefixes = _ENV_PREFIX_MAP.get(key, ())
    upper_s = s.upper()
    for pref in prefixes:
        for sep in ("=", ":"):
            token = pref + sep
            if upper_s.startswith(token):
                s = s[len(token) :].strip()
                upper_s = s.upper()
                break
            m = re.match(rf"^(?i:{re.escape(pref)})\s*{re.escape(sep)}\s*(.+)$", s)
            if m:
                s = m.group(1).strip()
                upper_s = s.upper()
                break

    s = _strip_wrapping_quotes(s)

    if key == "TG_ADMIN_ID":
        compact = re.sub(r"\s+", "", s)
        if compact.isdigit():
            s = compact
    elif key == "STARVELL_POLL_INTERVAL":
        s = re.sub(r"(?i)\s*(сек\.?|sec\.?|s)$", "", s).strip()
        s = s.replace(",", ".")

    return s.strip()


def looks_like_cookie_bundle(raw: str) -> bool:
    """Определяет, похоже ли вставленное значение на строку Cookie: / Netscape cookies.txt / пары key=val."""
    if not raw:
        return False
    low = raw.lower()
    if "\t" in raw and ("starvell.com" in low or "session" in low or "sid" in low):
        return True
    if "cookie:" in low:
        return True
    if ";" in raw and "=" in raw:
        return True
    if re.search(r"\b(?:starvell_)?(?:session|sid)\s*=", raw, re.I):
        return True
    return False


def sanitize_all_fields(values: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """Очищает все 6 полей настроек и автоматически разбирает куки, если вставлен Cookie-блок."""
    notes: list[str] = []
    out = dict(values)

    for cookie_field in ("STARVELL_SESSION", "STARVELL_SID"):
        raw_val = out.get(cookie_field, "")
        cleaned_multi = _CTRL_MULTILINE_RE.sub("", _INVISIBLE_CHARS_RE.sub("", str(raw_val or "")))
        if looks_like_cookie_bundle(cleaned_multi):
            parsed = parse_netscape_cookies(cleaned_multi)
            if parsed:
                if parsed.get("session"):
                    out["STARVELL_SESSION"] = parsed["session"]
                if parsed.get("sid"):
                    out["STARVELL_SID"] = parsed["sid"]
                extracted_names = ", ".join(sorted(parsed.keys()))
                notes.append(f"Из вставленных кук автоматически извлечены: {extracted_names}")

    for key in (
        "STARVELL_API_KEY",
        "TG_BOT_TOKEN",
        "TG_ADMIN_ID",
        "STARVELL_SESSION",
        "STARVELL_SID",
        "STARVELL_POLL_INTERVAL",
    ):
        out[key] = sanitize_field_value(key, out.get(key, ""))

    return out, notes


def classify_log_line(line: str) -> str:
    """Возвращает тег подсветки для строки лога: error | warning | success | meta | normal."""
    stripped = (line or "").strip()
    if not stripped:
        return "normal"
    if stripped.startswith("[Launcher]"):
        return "meta"
    low = stripped.lower()
    if any(p in low for p in _ERROR_PATTERNS):
        return "error"
    if stripped.startswith('File "') and ", line " in stripped:
        return "error"
    if any(p in low for p in _WARN_PATTERNS):
        return "warning"
    if any(p in low for p in _SUCCESS_PATTERNS):
        return "success"
    return "normal"


def build_diagnostic_report(
    log_lines: list[str],
    env_values: dict[str, str] | None = None,
    status_text: str = "",
    last_exit_code: int | None = None,
    tail_limit: int = 120,
    root: Path | None = None,
) -> str:
    """Формирует готовый к отправке отчёт об ошибках со строгим скрытием всех секретов."""
    env_path = (Path(root) / ".env") if root is not None else ENV_PATH
    env_map = dict(env_values or {})
    if not env_map:
        if env_path.exists():
            try:
                env_map = load_env(env_path, override=False)
            except Exception:
                env_map = {}

    extra_secrets = [
        env_map.get("STARVELL_API_KEY", ""),
        env_map.get("TG_BOT_TOKEN", ""),
        env_map.get("STARVELL_SESSION", ""),
        env_map.get("STARVELL_SID", ""),
        os.environ.get("STARVELL_API_KEY", ""),
        os.environ.get("TG_BOT_TOKEN", ""),
        os.environ.get("STARVELL_SESSION", ""),
        os.environ.get("STARVELL_SID", ""),
    ]

    def _key_state(k: str, *, is_secret: bool = True) -> str:
        val = (env_map.get(k) or os.environ.get(k) or "").strip()
        if not val:
            return "не задан"
        if is_secret:
            return f"задан ({mask_secret(val)})"
        return f"задан ({val})"

    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    py_ver = sys.version.replace("\n", " ")

    header_lines = [
        f"=== {APP_TITLE} — Отчёт об ошибках ===",
        f"Время: {now_str}",
        f"ОС: {platform.platform()} ({platform.machine()})",
        f"Python: {py_ver}",
        f"Статус: {status_text or 'неизвестно'}"
        + (f" (код выхода: {last_exit_code})" if last_exit_code is not None else ""),
        f".env существует: {'да' if env_path.exists() else 'нет'}",
        "Ключи (маскированы):",
        f"  STARVELL_API_KEY: {_key_state('STARVELL_API_KEY', is_secret=True)}",
        f"  TG_BOT_TOKEN: {_key_state('TG_BOT_TOKEN', is_secret=True)}",
        f"  TG_ADMIN_ID: {'задан' if (env_map.get('TG_ADMIN_ID') or os.environ.get('TG_ADMIN_ID') or '').strip() else 'не задан'}",
        f"  STARVELL_SESSION: {_key_state('STARVELL_SESSION', is_secret=True)}",
        f"  STARVELL_SID: {_key_state('STARVELL_SID', is_secret=True)}",
        f"  STARVELL_POLL_INTERVAL: {_key_state('STARVELL_POLL_INTERVAL', is_secret=False)}",
    ]

    error_lines = [ln for ln in log_lines if classify_log_line(ln) == "error"]
    sections = ["\n".join(header_lines)]

    if error_lines:
        sections.append(
            "--- Найденные ошибки (последние 40) ---\n" + "\n".join(error_lines[-40:])
        )
    else:
        sections.append("--- Найденные ошибки ---\n(явных строк ERROR/Traceback не обнаружено)")

    tail = log_lines[-tail_limit:] if log_lines else ["(лог пуст)"]
    sections.append(f"--- Последние {len(tail)} строк лога ---\n" + "\n".join(tail))

    raw_report = "\n\n".join(sections) + "\n"
    return redact_secrets(raw_report, extra_secrets=extra_secrets)


def run_connection_checks(values: dict[str, str]) -> list[tuple[bool, str]]:
    """Проверяет Starvell API, веб-куки Starvell и Telegram-бота. Возвращает список (ok, message)."""
    cleaned, notes = sanitize_all_fields(values)
    results: list[tuple[bool, str]] = []
    for note in notes:
        results.append((True, f"ℹ️ {note}"))

    api_key = cleaned.get("STARVELL_API_KEY", "")
    tg_token = cleaned.get("TG_BOT_TOKEN", "")
    tg_admin = cleaned.get("TG_ADMIN_ID", "")
    sess = cleaned.get("STARVELL_SESSION", "")
    sid = cleaned.get("STARVELL_SID", "")
    secrets_list = [api_key, tg_token, sess, sid]

    if not api_key:
        results.append((False, "❌ Starvell API: не указан STARVELL_API_KEY."))
    else:
        try:
            from cardinal.api.seller_api import SellerAPI

            api = SellerAPI(api_key=api_key, timeout=15.0, max_retries=1)
            try:
                me = api.me()
                uname = me.get("username") or "unknown"
                pid = me.get("publicId") or "?"
                results.append((True, f"✅ Starvell API: подключено! Аккаунт {uname} ({pid})."))
            finally:
                api.close()
        except Exception as exc:
            err_msg = redact_secrets(f"{type(exc).__name__}: {exc}", secrets_list)
            results.append((False, f"❌ Starvell API: {err_msg}"))

    if sess or sid:
        if not (sess and sid):
            results.append(
                (False, "⚠️ Веб-куки Starvell: нужно указать ОБЕ куки (и session, и sid).")
            )
        else:
            try:
                from cardinal.api.web_client import StarvellWeb

                web = StarvellWeb(session_cookie=sess, sid_cookie=sid, timeout=15.0)
                try:
                    user = web.me()
                    uname = user.get("username") or user.get("name") or "OK"
                    results.append((True, f"✅ Веб-куки Starvell: сессия активна ({uname})."))
                finally:
                    web.close()
            except Exception as exc:
                err_msg = redact_secrets(f"{type(exc).__name__}: {exc}", secrets_list)
                results.append((False, f"❌ Веб-куки Starvell: {err_msg}"))
    else:
        results.append((True, "ℹ️ Веб-куки Starvell: не указаны (опционально, можно добавить позже)."))

    if tg_token:
        try:
            url = f"https://api.telegram.org/bot{tg_token}/getMe"
            data: dict[str, Any] = {}
            try:
                import requests

                resp = requests.get(url, timeout=15)
                data = resp.json()
            except ImportError:
                req = urllib.request.Request(url, headers={"User-Agent": f"StarvellCardinal/{APP_VERSION}"})
                with urllib.request.urlopen(req, timeout=15) as r:
                    data = json.loads(r.read().decode("utf-8", errors="replace"))

            if data.get("ok") and isinstance(data.get("result"), dict):
                bot_info = data["result"]
                b_user = bot_info.get("username") or "?"
                b_name = bot_info.get("first_name") or ""
                results.append((True, f"✅ Telegram-бот: @{b_user} ({b_name})."))
            else:
                desc = redact_secrets(str(data.get("description") or data), secrets_list)
                results.append((False, f"❌ Telegram-бот: ошибка токена ({desc})."))
        except Exception as exc:
            err_msg = redact_secrets(f"{type(exc).__name__}: {exc}", secrets_list)
            results.append((False, f"❌ Telegram-бот: {err_msg}"))

        if not tg_admin.isdigit() or int(tg_admin) <= 0:
            results.append((False, "❌ Telegram Admin ID: укажите числовой ID (только цифры, от @userinfobot)."))
        else:
            results.append((True, f"✅ Telegram Admin ID: {tg_admin}."))
    else:
        results.append((True, "ℹ️ Telegram-бот: не указан (можно добавить позже)."))

    return results

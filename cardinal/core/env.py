"""Утилиты работы с .env, парсингом кук Starvell и маскированием секретов."""
from __future__ import annotations

import logging
import os
import re
import sys
import tempfile
import threading
import time
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path

from cardinal.core.paths import ENV_PATH, STORAGE_DIR

_TARGET_COOKIE_KEYS = {"session", "sid"}
_ENV_KEY_MAP = {
    "session": "session",
    "sid": "sid",
    "starvell_session": "session",
    "starvell_sid": "sid",
}
_COOKIE_PAIR_RE = re.compile(r"\b(?:starvell_)?(session|sid)\s*=\s*([^;\s\r\n]+)", re.I)
_ENV_LOCK = threading.Lock()


def _is_starvell_domain(domain: str) -> bool:
    d = (domain or "").strip().lower().lstrip(".")
    return d == "starvell.com" or d.endswith(".starvell.com")


def parse_netscape_cookies(raw: str) -> dict[str, str]:
    """Извлекает session и sid из Netscape cookies.txt, Cookie-заголовка или строк key=val."""
    if not raw or not isinstance(raw, str):
        return {}

    raw = raw.lstrip("\ufeff")
    found: dict[str, str] = {}
    lines = raw.splitlines()

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue

        # 1. Netscape cookies.txt (поддерживает #HttpOnly_ префикс)
        netscape_line = line
        if netscape_line.startswith("#HttpOnly_"):
            netscape_line = netscape_line[len("#HttpOnly_"):]
        elif netscape_line.startswith("#"):
            continue

        if "\t" in netscape_line:
            parts = netscape_line.split("\t")
            if len(parts) >= 7:
                domain = parts[0].strip().lower()
                name = parts[5].strip().lower()
                value = parts[6].strip()
                if _is_starvell_domain(domain) and name in _TARGET_COOKIE_KEYS and value:
                    found[name] = value
                continue

        # 2. Заголовок Cookie: session=...; sid=...
        if line.lower().startswith("cookie:"):
            header_val = line.split(":", 1)[1]
            for m in _COOKIE_PAIR_RE.finditer(header_val):
                k = m.group(1).lower()
                v = m.group(2).strip().strip('"').strip("'")
                if v:
                    found[k] = v
            continue

        # 3. Строки вида session=...; sid=... или STARVELL_SESSION=...; STARVELL_SID=...
        if ";" in line and "=" in line:
            for m in _COOKIE_PAIR_RE.finditer(line):
                k = m.group(1).lower()
                v = m.group(2).strip().strip('"').strip("'")
                if v:
                    found[k] = v
            continue

        if "=" in line:
            k_raw, v_raw = line.split("=", 1)
            k_norm = _ENV_KEY_MAP.get(k_raw.strip().lower())
            v = v_raw.strip().strip('"').strip("'")
            if k_norm and v:
                found[k_norm] = v

    return found


def _format_env_value(value: str) -> str:
    clean = str(value).replace("\r", "").replace("\n", "").strip()
    if any(ch in clean for ch in (" ", "\t", "#", '"', "'", "\\")):
        escaped = clean.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return clean


def _unescape_double_quoted(raw: str) -> str:
    out: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == "\\" and i + 1 < n:
            nxt = raw[i + 1]
            if nxt == '"':
                out.append('"')
                i += 2
                continue
            if nxt == "\\":
                out.append("\\")
                i += 2
                continue
            if nxt == "n":
                out.append("\n")
                i += 2
                continue
            if nxt == "r":
                out.append("\r")
                i += 2
                continue
            if nxt == "t":
                out.append("\t")
                i += 2
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _parse_env_value(raw_val: str) -> str:
    val = raw_val.strip()
    if not val:
        return ""
    if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
        return _unescape_double_quoted(val[1:-1])
    if len(val) >= 2 and val[0] == "'" and val[-1] == "'":
        return val[1:-1]
    # Unquoted value: strip inline comment preceded by whitespace
    m = re.search(r"\s+#", val)
    if m:
        val = val[:m.start()].rstrip()
    return val


def load_env(path: Path | str | None = None, *, override: bool = False) -> dict[str, str]:
    """Читает .env с корректным unescaping кавычек, export-префиксом и inline-комментариями."""
    env_path = ENV_PATH if path is None else Path(path)
    loaded: dict[str, str] = {}
    if not env_path.exists():
        return loaded
    for raw_line in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export ") or line.startswith("export\t"):
            line = line[6:].strip()
        if "=" not in line:
            continue
        key, raw_val = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        val = _parse_env_value(raw_val)
        loaded[key] = val
        if override:
            os.environ[key] = val
        else:
            os.environ.setdefault(key, val)
    return loaded


def update_env_file(env_path: Path | str, updates: dict[str, str]) -> None:
    """Потокобезопасно и атомарно обновляет .env (chmod 0600 + os.replace), сохраняя комментарии и чужие ключи."""
    path = Path(env_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    clean_updates: dict[str, str] = {}
    for k, v in updates.items():
        key = str(k).strip()
        if not key:
            continue
        clean_updates[key] = str(v).replace("\r", "").replace("\n", "").strip()

    with _ENV_LOCK:
        existing_lines: list[str] = []
        if path.exists():
            existing_lines = path.read_text(encoding="utf-8-sig").splitlines()

        seen: set[str] = set()
        out_lines: list[str] = []

        for line in existing_lines:
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in line:
                out_lines.append(line)
                continue
            key_raw = line.split("=", 1)[0].strip()
            key_part = key_raw[6:].strip() if (key_raw.startswith("export ") or key_raw.startswith("export\t")) else key_raw
            if key_part in clean_updates:
                out_lines.append(f"{key_part}={_format_env_value(clean_updates[key_part])}")
                seen.add(key_part)
            else:
                out_lines.append(line)

        for key, val in clean_updates.items():
            if key not in seen:
                out_lines.append(f"{key}={_format_env_value(val)}")

        content = "\n".join(out_lines) + ("\n" if out_lines else "")

        fd, tmp_name = tempfile.mkstemp(prefix=".env.tmp.", dir=str(path.parent))
        tmp_path = Path(tmp_name)
        fd_owned = True
        try:
            if sys.platform != "win32":
                try:
                    os.chmod(tmp_path, 0o600)
                except OSError:
                    pass
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fd_owned = False
                fh.write(content)
                fh.flush()
                os.fsync(fh.fileno())
            if sys.platform != "win32":
                try:
                    os.chmod(tmp_path, 0o600)
                except OSError:
                    pass
            for attempt in range(4):
                try:
                    os.replace(tmp_path, path)
                    break
                except PermissionError:
                    if attempt >= 3:
                        raise
                    time.sleep(0.05)
        except Exception:
            if fd_owned:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass
            raise

        for key, val in clean_updates.items():
            os.environ[key] = val


def mask_secret(val: str) -> str:
    """Маскирует секретную строку для безопасного показа в UI/логах."""
    s = (val or "").strip()
    if not s:
        return "не задан"
    if len(s) <= 8:
        return "••••••••"
    return f"{s[:3]}••••{s[-4:]}"

_BOT_URL_TOKEN_RE = re.compile(r"/bot\d+:[A-Za-z0-9_-]{8,}")
_TG_BOT_URL_TOKEN_RE = re.compile(r"(\bbot)(\d{6,15}:[A-Za-z0-9_-]{20,})")
_TG_TOKEN_RE = re.compile(r"\b\d{6,15}:[A-Za-z0-9_-]{20,}\b")
_STV_KEY_RE = re.compile(r"\bstv_[A-Za-z0-9._-]{4,}\b")
_BEARER_RE = re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}")
_AUTH_HEADER_RE = re.compile(r"(?i)((?:Authorization|X-API-Key)\s*:\s*(?:Bearer\s+)?)([^\s\r\n,\"']+)")
_JSON_SECRET_RE = re.compile(
    r'(?i)("(?:session|sid|session_cookie|sid_cookie|api_key|apiKey|token|tg_bot_token|starvell_api_key)"\s*:\s*")([^"]+)(")'
)
_SECRET_INLINE_RE = re.compile(
    r"""(?i)\b(STARVELL_API_KEY|STARVELL_SESSION|STARVELL_SID|TG_BOT_TOKEN|api[_-]?key|session|sid|token)\s*[:=]\s*("[^"]*"|'[^']*'|[^\s,;'"\)\]}]+)"""
)

_LOG_CONFIG_LOCK = threading.Lock()
_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def redact_secrets(text: str, extra_secrets: list[str] | None = None) -> str:
    """Маскирует секретные значения (ключи API, куки, токены) в произвольной строке."""
    if not text:
        return ""
    s = str(text)

    if extra_secrets:
        unique_secrets = sorted(
            {sec.strip() for sec in extra_secrets if isinstance(sec, str) and len(sec.strip()) >= 6},
            key=len,
            reverse=True,
        )
        for sec in unique_secrets:
            if sec in s:
                s = s.replace(sec, "[REDACTED]")

    if "\t" in s and "starvell.com" in s.lower():
        cleaned_lines: list[str] = []
        for line in s.splitlines(keepends=True):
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
        s = "".join(cleaned_lines)

    for env_key in ("STARVELL_API_KEY", "STARVELL_SESSION", "STARVELL_SID", "TG_BOT_TOKEN"):
        secret = (os.environ.get(env_key) or "").strip()
        if len(secret) >= 6 and secret in s:
            s = s.replace(secret, mask_secret(secret))

    s = _BOT_URL_TOKEN_RE.sub("/bot***", s)
    s = _TG_BOT_URL_TOKEN_RE.sub(r"\1***", s)
    s = _TG_TOKEN_RE.sub("***TG_TOKEN***", s)
    s = _STV_KEY_RE.sub("stv_***", s)
    s = _BEARER_RE.sub(r"\1***", s)
    s = _AUTH_HEADER_RE.sub(r"\1***", s)
    s = _JSON_SECRET_RE.sub(r"\1***\3", s)
    s = _SECRET_INLINE_RE.sub(lambda m: f"{m.group(1)}=***", s)
    return s


class SecretRedactingFilter(logging.Filter):
    """Фильтр логирования, автоматически маскирующий секреты во всех записях лога."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            redacted = redact_secrets(rendered)
            if redacted != rendered:
                record.msg = redacted
                record.args = None
        except Exception:
            if isinstance(record.msg, str):
                record.msg = redact_secrets(record.msg)
        if record.exc_text:
            record.exc_text = redact_secrets(record.exc_text)
        elif record.exc_info:
            try:
                exc_str = "".join(traceback.format_exception(*record.exc_info)).rstrip("\n")
                redacted_exc = redact_secrets(exc_str)
                if redacted_exc != exc_str:
                    record.exc_text = redacted_exc
            except Exception:
                pass
        return True


def configure_logging(log_file: Path | None = None, level: int = logging.INFO) -> logging.Logger:
    """Настраивает RotatingFileHandler (5 МБ x 5), StreamHandler и глобальный SecretRedactingFilter."""
    target_log = Path(log_file) if log_file is not None else (STORAGE_DIR / "logs" / "cardinal.log")
    resolved_log = str(target_log.resolve())

    with _LOG_CONFIG_LOCK:
        root = logging.getLogger()
        root.setLevel(level)
        formatter = logging.Formatter(_LOG_FORMAT)

        redacting_filter = next(
            (f for f in root.filters if isinstance(f, SecretRedactingFilter)),
            None,
        )
        if redacting_filter is None:
            redacting_filter = SecretRedactingFilter()
            root.addFilter(redacting_filter)

        existing_file_handler: RotatingFileHandler | None = None
        existing_stream_handler: logging.StreamHandler | None = None
        for h in list(root.handlers):
            if getattr(h, "_starvell_managed_file", False):
                if getattr(h, "_starvell_log_path", None) == resolved_log:
                    existing_file_handler = h  # type: ignore[assignment]
                else:
                    root.removeHandler(h)
                    try:
                        h.close()
                    except Exception:
                        pass
            elif getattr(h, "_starvell_managed_stream", False):
                existing_stream_handler = h

        if existing_file_handler is None:
            try:
                target_log.parent.mkdir(parents=True, exist_ok=True)
                fh = RotatingFileHandler(
                    str(target_log),
                    maxBytes=5 * 1024 * 1024,
                    backupCount=5,
                    encoding="utf-8",
                )
                fh.setFormatter(formatter)
                fh._starvell_managed_file = True  # type: ignore[attr-defined]
                fh._starvell_log_path = resolved_log  # type: ignore[attr-defined]
                root.addHandler(fh)
            except OSError:
                pass
        else:
            existing_file_handler.setFormatter(formatter)

        if existing_stream_handler is None:
            sh = logging.StreamHandler()
            sh.setFormatter(formatter)
            sh._starvell_managed_stream = True  # type: ignore[attr-defined]
            root.addHandler(sh)
        else:
            existing_stream_handler.setFormatter(formatter)

        for h in root.handlers:
            h.setLevel(level)
            if not any(isinstance(f, SecretRedactingFilter) for f in h.filters):
                h.addFilter(redacting_filter)

        return root

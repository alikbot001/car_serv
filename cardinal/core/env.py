"""Утилиты работы с .env, парсингом кук Starvell и маскированием секретов."""
from __future__ import annotations

import os
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

from cardinal.core.paths import ENV_PATH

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

_SECRET_INLINE_RE = re.compile(
    r"""(?i)\b(STARVELL_API_KEY|STARVELL_SESSION|STARVELL_SID|TG_BOT_TOKEN|api[_-]?key|session|sid|token)\s*[:=]\s*[^\s,;'"]+"""
)
_TG_TOKEN_RE = re.compile(r"\b\d{8,12}:[A-Za-z0-9_-]{30,}\b")
_BEARER_RE = re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}")


def redact_secrets(text: str) -> str:
    """Маскирует секретные значения (ключи API, куки, токены) в произвольной строке."""
    s = str(text or "")
    for env_key in ("STARVELL_API_KEY", "STARVELL_SESSION", "STARVELL_SID", "TG_BOT_TOKEN"):
        secret = (os.environ.get(env_key) or "").strip()
        if len(secret) >= 6 and secret in s:
            s = s.replace(secret, mask_secret(secret))
    s = _TG_TOKEN_RE.sub("***TG_TOKEN***", s)
    s = _BEARER_RE.sub(r"\1***", s)
    s = _SECRET_INLINE_RE.sub(lambda m: f"{m.group(1)}=***", s)
    return s

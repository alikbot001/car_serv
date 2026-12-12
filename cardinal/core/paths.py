"""Централизованное разрешение путей и метаданных версии Starvell Cardinal."""
from __future__ import annotations

import json
from pathlib import Path

# cardinal/core/paths.py -> parents[0]=core, parents[1]=cardinal, parents[2]=<PROJECT_ROOT>
PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]

ENV_PATH: Path = PROJECT_ROOT / ".env"
ASSETS_DIR: Path = PROJECT_ROOT / "assets"
STORAGE_DIR: Path = PROJECT_ROOT / "storage"
RUNTIME_DB_PATH: Path = STORAGE_DIR / "runtime.db"
PLUGINS_DIR: Path = PROJECT_ROOT / "plugins"
PLUGINS_DISABLED_DIR: Path = PROJECT_ROOT / "plugins_disabled"
BACKUPS_DIR: Path = PROJECT_ROOT / "backups"
VERSION_FILE: Path = PROJECT_ROOT / "version.json"
MAIN_ENTRY: Path = PROJECT_ROOT / "main.py"

DEFAULT_VERSION: str = "3.1.0"
DEFAULT_BUILD: int = 2026121202


def read_app_version(root: Path | None = None) -> str:
    """Читает версию из version.json (UTF-8-SIG), при ошибке возвращает DEFAULT_VERSION."""
    base = Path(root) if root is not None else PROJECT_ROOT
    vpath = base / "version.json"
    if not vpath.is_file():
        return DEFAULT_VERSION
    try:
        raw = json.loads(vpath.read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            ver = str(raw.get("version") or "").strip()
            if ver:
                return ver
    except Exception:
        pass
    return DEFAULT_VERSION


APP_VERSION: str = read_app_version()

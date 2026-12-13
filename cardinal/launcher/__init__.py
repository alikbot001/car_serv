"""Пакет лаунчера и headless-диагностики Starvell Cardinal v3.3.5."""
from __future__ import annotations

from cardinal.launcher.diagnostics import (
    APP_TITLE,
    APP_VERSION,
    MAX_LOG_LINES,
    RESTART_EXIT_CODE,
    build_diagnostic_report,
    classify_log_line,
    looks_like_cookie_bundle,
    redact_secrets,
    run_connection_checks,
    sanitize_all_fields,
    sanitize_field_value,
)

__all__ = [
    "APP_TITLE",
    "APP_VERSION",
    "MAX_LOG_LINES",
    "RESTART_EXIT_CODE",
    "StarvellLauncherApp",
    "build_diagnostic_report",
    "classify_log_line",
    "looks_like_cookie_bundle",
    "main",
    "redact_secrets",
    "run_connection_checks",
    "sanitize_all_fields",
    "sanitize_field_value",
]


def __getattr__(name: str):
    if name in ("StarvellLauncherApp", "main"):
        from cardinal.launcher import gui

        return getattr(gui, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

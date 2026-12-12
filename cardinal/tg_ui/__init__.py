"""Пакет Telegram UI для Starvell Cardinal v3.1.0."""
from __future__ import annotations

from cardinal.tg_ui.controller import (
    STARVELL_VERSION,
    StarvellTGControl,
    StarvellTelegramUI,
    _TTLStateStore,
    _btn,
    _collect_system_metrics,
    _short_cb_key,
    _truncate_html,
)
from cardinal.tg_ui.kit import (
    VALID_STYLES,
    ProgressAnimator,
    edit_progress_status,
    is_photo_message,
    make_button,
    period_cutoffs,
    render_dashboard_card,
    render_section_banner,
    safe_edit_text,
    send_or_edit_card,
    strip_markup_styles,
    truncate_tg_html,
)

__all__ = [
    "STARVELL_VERSION",
    "VALID_STYLES",
    "ProgressAnimator",
    "StarvellTGControl",
    "StarvellTelegramUI",
    "_TTLStateStore",
    "_btn",
    "_collect_system_metrics",
    "_short_cb_key",
    "_truncate_html",
    "edit_progress_status",
    "is_photo_message",
    "make_button",
    "period_cutoffs",
    "render_dashboard_card",
    "render_section_banner",
    "safe_edit_text",
    "send_or_edit_card",
    "strip_markup_styles",
    "truncate_tg_html",
]

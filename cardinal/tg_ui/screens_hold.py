"""Экраны расписания разморозки холда и калькулятора даты вывода Telegram UI Starvell Cardinal."""
from __future__ import annotations

import logging
import math
import re
import time
from datetime import datetime
from typing import Any

from cardinal.api.seller_api import kopeks_to_rub
from cardinal.tg_ui.kit import (
    STARVELL_VERSION,
    _btn,
    _esc,
    _trim_text,
    _truncate_html,
    rich_data_table,
    rich_divider,
    rich_kv_table,
)

log = logging.getLogger("starvell.tg_ui.hold")

PROFILE_CAPTION_LIMIT = 1024
HOLD_SCHEDULE_MAX_DISPLAY = 5
_HOLD_ITEMS_PER_PAGE = 5

_HOLD_CURRENCY_RE = re.compile(r"(?:₽|руб\.?|rub|р\.?)", re.IGNORECASE)
_HOLD_TARGET_MIN_RUB = 0.01
_HOLD_TARGET_MAX_RUB = 100_000_000.0


def _format_hold_countdown(remaining_sec: int) -> str:
    """Форматирует оставшееся время до разморозки: '< 1 мин', '42 мин', '5 ч 12 м', '1 д 23 ч'."""
    sec = max(0, int(remaining_sec))
    if sec < 60:
        return "< 1 мин"
    if sec < 3600:
        return f"{sec // 60} мин"
    if sec < 86400:
        hours, rem = divmod(sec, 3600)
        mins = rem // 60
        return f"{hours} ч {mins:02d} м" if mins > 0 else f"{hours} ч"
    days, rem = divmod(sec, 86400)
    hours = rem // 3600
    return f"{days} д {hours} ч" if hours > 0 else f"{days} д"


def _format_hold_release_dt(release_ts: float) -> str:
    """Форматирует локальную дату/время разморозки в компактном виде 'DD.MM HH:MM'."""
    try:
        return datetime.fromtimestamp(float(release_ts)).astimezone().strftime("%d.%m %H:%M")
    except (OSError, OverflowError, ValueError, TypeError):
        return ""


def _parse_hold_target_rub(raw_text: str) -> int | None:
    """Парсит пользовательскую сумму вывода в рублях и возвращает копейки (или None при ошибке)."""
    if not isinstance(raw_text, str):
        return None
    cleaned = _HOLD_CURRENCY_RE.sub("", raw_text)
    cleaned = cleaned.replace("\xa0", "").replace(" ", "").replace(",", ".").strip()
    if not cleaned:
        return None
    try:
        val = float(cleaned)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val) or val < _HOLD_TARGET_MIN_RUB or val > _HOLD_TARGET_MAX_RUB:
        return None
    return int(round(val * 100))


def _resolve_available_kopeks(summary: dict[str, Any] | None) -> int:
    """Возвращает доступный (незамороженный) баланс в копейках из сводки профиля."""
    if not isinstance(summary, dict):
        return 0
    for key in ("withdrawable_kopeks", "rub_kopeks"):
        raw = summary.get(key)
        if raw is not None and not isinstance(raw, bool):
            try:
                return max(0, int(raw))
            except (TypeError, ValueError):
                pass
    return 0


def calculate_hold_target_date(
    available_kopeks: int,
    hold_schedule: dict[str, Any] | None,
    target_kopeks: int,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Рассчитывает дату, когда текущий баланс + ближайшие разморозки холда достигнут target_kopeks."""
    schedule = hold_schedule if isinstance(hold_schedule, dict) else {}
    base_now = float(now_ts) if now_ts is not None else time.time()
    effective_now = base_now + float(schedule.get("clock_offset_sec") or 0.0)

    avail = max(0, int(available_kopeks))
    target = max(0, int(target_kopeks))

    raw_items = schedule.get("items")
    items = [it for it in raw_items if isinstance(it, dict)] if isinstance(raw_items, list) else []
    sorted_items = sorted(
        items,
        key=lambda it: (float(it.get("release_ts") or 0.0), str(it.get("id") or "")),
    )

    if avail >= target:
        return {
            "status": "already_available",
            "target_kopeks": target,
            "available_kopeks": avail,
            "resulting_kopeks": avail,
            "shortfall_kopeks": 0,
            "ready_ts": effective_now,
            "remaining_sec": 0,
            "used_items": [],
        }

    running = avail
    picked: list[dict[str, Any]] = []
    for it in sorted_items:
        amt = max(0, int(it.get("amount_kopeks") or 0))
        if amt <= 0:
            continue
        running += amt
        picked.append(it)
        if running >= target:
            last_release_ts = float(it.get("release_ts") or 0.0)
            return {
                "status": "scheduled",
                "target_kopeks": target,
                "available_kopeks": avail,
                "resulting_kopeks": running,
                "shortfall_kopeks": 0,
                "ready_ts": last_release_ts,
                "remaining_sec": max(0, int(last_release_ts - effective_now)),
                "used_items": picked,
            }

    latest_ts: float | None = (
        max(float(i.get("release_ts") or 0.0) for i in sorted_items) if sorted_items else None
    )
    return {
        "status": "insufficient",
        "target_kopeks": target,
        "available_kopeks": avail,
        "resulting_kopeks": running,
        "shortfall_kopeks": target - running,
        "ready_ts": latest_ts,
        "remaining_sec": max(0, int(latest_ts - effective_now)) if latest_ts else 0,
        "used_items": sorted_items,
    }


def _format_hold_schedule_block(
    summary: dict[str, Any],
    *,
    max_items: int = HOLD_SCHEDULE_MAX_DISPLAY,
    now_wall_ts: float | None = None,
    rich: bool = False,
) -> str:
    """Собирает HTML-блок расписания разморозки холда для /profile (пустая строка, если блок не нужен)."""
    schedule = summary.get("hold_schedule")
    if not isinstance(schedule, dict):
        return ""

    held_raw = summary.get("held_kopeks")
    held_val: int | None = None
    if held_raw is not None and not isinstance(held_raw, bool):
        try:
            held_val = int(held_raw)
        except (TypeError, ValueError):
            held_val = None
    if held_val is not None and held_val <= 0:
        return ""

    available = bool(schedule.get("available", False))
    raw_items = schedule.get("items")
    items = [it for it in raw_items if isinstance(it, dict)] if isinstance(raw_items, list) else []
    if held_val is None and (not available or not items):
        return ""

    sep = f"\n{rich_divider()}\n" if rich else "\n\n"
    held_hdr = (
        f"⏳ <b>В холде: {kopeks_to_rub(held_val):.2f} ₽</b>\n"
        if (rich and held_val is not None and held_val > 0)
        else "⏳ "
    )
    if not available:
        source = str(schedule.get("source") or "").strip().lower()
        if source == "unavailable":
            return f"{sep}{held_hdr}<i>Расписание холда доступно при подключённой веб-сессии</i>"
        if source == "auth_expired":
            return f"{sep}{held_hdr}<i>Расписание холда недоступно: обновите веб-куки Starvell</i>"
        return f"{sep}{held_hdr}<i>Расписание холда временно недоступно</i>"
    if not items:
        return f"{sep}{held_hdr}<i>Разморозка холда: активные транзакции не найдены</i>"

    shown = items[: max(1, int(max_items))]
    base_wall = float(now_wall_ts) if now_wall_ts is not None else time.time()
    effective_now = base_wall + float(schedule.get("clock_offset_sec") or 0.0)

    if rich:
        nearest = min(items, key=lambda i: float(i.get("release_ts") or 0.0))
        nearest_ts = float(nearest.get("release_ts") or 0.0)
        nearest_amt = f"{kopeks_to_rub(int(nearest.get('amount_kopeks') or 0)):.2f}"
        nearest_cd = _format_hold_countdown(max(0, int(nearest_ts - effective_now)))

        latest_ts = max(float(i.get("release_ts") or 0.0) for i in items)
        latest_dt = _format_hold_release_dt(latest_ts)
        latest_cd = _format_hold_countdown(max(0, int(latest_ts - effective_now)))
        latest_val = f"<b>{latest_dt}</b> ({_esc(latest_cd)})" if latest_dt else f"<b>{_esc(latest_cd)}</b>"

        total_kopeks = sum(int(i.get("amount_kopeks") or 0) for i in items)
        total_rub = kopeks_to_rub(total_kopeks)
        held_row_val = (
            f"<b>{total_rub:.2f} ₽</b> ({len(items)} шт.)"
            if len(items) > 1
            else f"<b>{total_rub:.2f} ₽</b>"
        )
        hold_rows: list[tuple[str, str]] = [
            ("В холде", held_row_val),
            ("Ближайшая", f"<b>{nearest_amt} ₽</b> ({_esc(nearest_cd)})"),
            ("Всё разморозится", latest_val),
        ]
        if held_val is not None and held_val - total_kopeks >= 1:
            diff_rub = kopeks_to_rub(held_val - total_kopeks)
            hold_rows.append(("Без таймера", f"<b>{diff_rub:.2f} ₽</b>"))
        return f"{sep}⏳ <b>Разморозка холда</b>\n" + rich_kv_table(hold_rows)

    lines: list[str] = []
    for item in shown:
        amount_str = f"{kopeks_to_rub(int(item.get('amount_kopeks') or 0)):.2f} ₽"
        rel_ts = float(item.get("release_ts") or 0.0)
        rem_sec = max(0, int(rel_ts - effective_now))
        countdown_esc = _esc(_format_hold_countdown(rem_sec))
        dt_str = _format_hold_release_dt(rel_ts)
        raw_id = str(item.get("order_short_id") or "").strip()
        id_part = f" · <code>#{_esc(_trim_text(raw_id, 24))}</code>" if raw_id else ""
        if dt_str:
            lines.append(f"• <b>{amount_str}</b> — {dt_str} (через {countdown_esc}){id_part}")
        else:
            lines.append(f"• <b>{amount_str}</b> (через {countdown_esc}){id_part}")
    if len(items) > len(shown):
        rest = items[len(shown):]
        rest_kopeks = sum(int(i.get("amount_kopeks") or 0) for i in rest)
        lines.append(f"… и ещё {len(rest)} на <b>{kopeks_to_rub(rest_kopeks):.2f} ₽</b>")
    tag_open = "<blockquote expandable>" if len(lines) >= 3 else "<blockquote>"
    return f"\n\n⏳ <b>Разморозка холда</b>\n{tag_open}" + "\n".join(lines) + "</blockquote>"


def _clamp_caption_html(caption: str, limit: int = PROFILE_CAPTION_LIMIT) -> str:
    out = _truncate_html(caption, limit)
    if len(out) > limit:
        vis_budget = limit
        for _ in range(12):
            if len(out) <= limit:
                break
            overflow = len(out) - limit
            prev_len = len(out)
            vis_budget = max(1, vis_budget - max(16, overflow))
            out = _truncate_html(out, vis_budget)
            if len(out) >= prev_len and vis_budget > 1:
                vis_budget = max(1, vis_budget // 2)
                out = _truncate_html(out, vis_budget)
    return out


class HoldScreensMixin:
    """Миксин экранов разморозки холда и калькулятора даты вывода."""

    def hold_list_text_and_kb(self, page: int = 0, *, refresh: bool = False) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        schedule: dict[str, Any] | None = None
        get_holds = getattr(self.cardinal, "get_hold_schedule", None)
        if callable(get_holds):
            try:
                hs = get_holds(force=refresh)
                if isinstance(hs, dict) and "available" in hs:
                    schedule = hs
            except Exception as exc:
                log.debug("hold_list_text_and_kb get_hold_schedule err: %s", exc)

        if schedule is None:
            summary = self._collect_profile_summary(refresh=refresh)
            raw_sched = summary.get("hold_schedule") if isinstance(summary, dict) else None
            if isinstance(raw_sched, dict):
                schedule = raw_sched

        if not isinstance(schedule, dict) or not bool(schedule.get("available", False)):
            source = str((schedule or {}).get("source") or "").strip().lower() if isinstance(schedule, dict) else ""
            if source == "unavailable":
                status_msg = "⏳ <i>Расписание холда доступно при подключённой веб-сессии</i>"
            elif source == "auth_expired":
                status_msg = "⏳ <i>Расписание холда недоступно: обновите веб-куки Starvell</i>"
            else:
                status_msg = "⏳ <i>Расписание холда временно недоступно</i>"
            caption = f"⏳ <b>Весь холд</b>\n{rich_divider()}\n{status_msg}"
            kb = InlineKeyboardMarkup(row_width=2)
            kb.row(
                _btn("🔄 Обновить", "sc:hold:r:0"),
                _btn("◀ Назад", "sc:profile"),
            )
            return caption, kb

        raw_items = schedule.get("items")
        items = [it for it in raw_items if isinstance(it, dict)] if isinstance(raw_items, list) else []
        if not items:
            caption = f"⏳ <b>Весь холд</b>\n{rich_divider()}\n✅ <i>Активных транзакций в холде нет.</i>"
            kb = InlineKeyboardMarkup(row_width=2)
            kb.row(
                _btn("🔄 Обновить", "sc:hold:r:0"),
                _btn("◀ Назад", "sc:profile"),
            )
            return caption, kb

        items_sorted = sorted(
            items,
            key=lambda it: (
                float(it.get("release_ts") or 0.0),
                str(it.get("id") or it.get("order_short_id") or ""),
            ),
        )
        count = len(items_sorted)
        total_kopeks = sum(int(i.get("amount_kopeks") or 0) for i in items_sorted)
        total_rub = kopeks_to_rub(total_kopeks)
        effective_now = time.time() + float(schedule.get("clock_offset_sec") or 0.0)

        latest_ts = max(float(i.get("release_ts") or 0.0) for i in items_sorted)
        latest_dt = _format_hold_release_dt(latest_ts)
        latest_cd = _format_hold_countdown(max(0, int(latest_ts - effective_now)))
        latest_val = f"<b>{latest_dt}</b> (через {_esc(latest_cd)})" if latest_dt else f"через <b>{_esc(latest_cd)}</b>"

        per_page = _HOLD_ITEMS_PER_PAGE
        total_pages = max(1, (count + per_page - 1) // per_page)
        try:
            page_idx = int(page)
        except (TypeError, ValueError):
            page_idx = 0
        page_idx = max(0, min(page_idx, total_pages - 1))

        start = page_idx * per_page
        page_items = items_sorted[start : start + per_page]

        header_prefix = (
            f"⏳ <b>Весь холд</b> ({count} шт. · <b>{total_rub:.2f} ₽</b>)\n"
            f"{rich_divider()}\n"
            f"Всё разморозится: {latest_val}\n\n"
        )

        caption = header_prefix.rstrip()
        for take in range(len(page_items), 0, -1):
            sub_items = page_items[:take]
            page_rows: list[tuple[str, str, str]] = []
            for it in sub_items:
                amt_str = f"<b>{kopeks_to_rub(int(it.get('amount_kopeks') or 0)):.2f} ₽</b>"
                rel_ts = float(it.get("release_ts") or 0.0)
                rem_sec = max(0, int(rel_ts - effective_now))
                page_rows.append((
                    amt_str,
                    _format_hold_release_dt(rel_ts) or "—",
                    _esc(_format_hold_countdown(rem_sec)),
                ))
            tbl = rich_data_table(("Сумма", "Дата", "Через"), page_rows, alignments=("left", "right", "right"))
            cand = header_prefix + tbl
            if len(cand) <= PROFILE_CAPTION_LIMIT or take == 1:
                caption = cand
                break

        caption = _clamp_caption_html(caption, PROFILE_CAPTION_LIMIT)

        kb = InlineKeyboardMarkup(row_width=3)
        if total_pages > 1:
            prev_cb = f"sc:hold:{page_idx - 1}" if page_idx > 0 else "sc:noop"
            next_cb = f"sc:hold:{page_idx + 1}" if page_idx + 1 < total_pages else "sc:noop"
            kb.row(
                _btn("◀", prev_cb),
                _btn(f"{page_idx + 1}/{total_pages}", "sc:noop"),
                _btn("▶", next_cb),
            )
        kb.row(_btn("🎯 Расчёт вывода", "sc:hold:calc", style="primary"))
        kb.row(
            _btn("🔄 Обновить", f"sc:hold:r:{page_idx}"),
            _btn("◀ Назад", "sc:profile"),
        )
        return caption, kb

    def _send_hold_list_card(
        self,
        chat_id: int,
        *,
        page: int = 0,
        refresh: bool = False,
        message_id: int | None = None,
        source_msg: Any = None,
        call_id: str | None = None,
    ) -> None:
        if self._is_headless():
            return
        caption_html, kb = self.hold_list_text_and_kb(page=page, refresh=refresh)
        self._send_section_card(
            chat_id,
            caption_html,
            kb,
            bg_theme="accounts",
            title="Весь холд",
            badge_text=str(getattr(self.cardinal, "username", "") or f"v{STARVELL_VERSION}"),
            msg=source_msg,
            msg_id=message_id,
            call_id=call_id,
        )

    def hold_calc_prompt_text_and_kb(self) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        summary = self._collect_profile_summary(refresh=False)
        avail_k = _resolve_available_kopeks(summary)
        schedule = summary.get("hold_schedule") if isinstance(summary, dict) else None
        if not isinstance(schedule, dict):
            get_holds = getattr(self.cardinal, "get_hold_schedule", None)
            if callable(get_holds):
                try:
                    hs = get_holds(force=False)
                    if isinstance(hs, dict):
                        schedule = hs
                except Exception as exc:
                    log.debug("hold_calc_prompt get_hold_schedule err: %s", exc)

        raw_items = schedule.get("items") if isinstance(schedule, dict) else None
        items = [it for it in raw_items if isinstance(it, dict)] if isinstance(raw_items, list) else []
        hold_total_k = sum(max(0, int(i.get("amount_kopeks") or 0)) for i in items)

        avail_rub = kopeks_to_rub(avail_k)
        hold_total_rub = kopeks_to_rub(hold_total_k)
        after_rub = kopeks_to_rub(avail_k + hold_total_k)

        text = (
            f"🎯 <b>Расчёт даты вывода</b>\n"
            f"{rich_divider()}\n"
            f"Баланс сейчас: <b>{avail_rub:.2f} ₽</b>\n"
            f"В холде: <b>{hold_total_rub:.2f} ₽</b> ({len(items)} шт.)\n"
            f"Всего после разморозки: <b>{after_rub:.2f} ₽</b>\n\n"
            f"Отправьте нужную сумму в ₽ (например <code>500</code> или <code>1250.50</code>):"
        )
        kb = InlineKeyboardMarkup(row_width=1)
        kb.row(_btn("◀ Отмена", "sc:hold:0"))
        return text, kb

    def hold_calc_result_text_and_kb(
        self,
        target_kopeks: int,
        *,
        summary: dict[str, Any] | None = None,
    ) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        prof = summary if isinstance(summary, dict) else self._collect_profile_summary(refresh=False)
        avail_k = _resolve_available_kopeks(prof)
        schedule = prof.get("hold_schedule") if isinstance(prof, dict) else None
        if not isinstance(schedule, dict):
            get_holds = getattr(self.cardinal, "get_hold_schedule", None)
            if callable(get_holds):
                try:
                    hs = get_holds(force=False)
                    if isinstance(hs, dict):
                        schedule = hs
                except Exception as exc:
                    log.debug("hold_calc_result get_hold_schedule err: %s", exc)
        if not isinstance(schedule, dict):
            schedule = {}

        calc = calculate_hold_target_date(avail_k, schedule, target_kopeks)
        status = calc["status"]
        target_rub = kopeks_to_rub(calc["target_kopeks"])
        avail_rub = kopeks_to_rub(calc["available_kopeks"])
        res_rub = kopeks_to_rub(calc["resulting_kopeks"])

        if status == "already_available":
            caption = (
                f"🎯 <b>Расчёт вывода · {target_rub:.2f} ₽</b>\n"
                f"{rich_divider()}\n"
                f"✅ <b>Сумма уже доступна!</b>\n"
                f"Баланс сейчас: <b>{avail_rub:.2f} ₽</b> (цель: <b>{target_rub:.2f} ₽</b>)"
            )
        elif status == "scheduled":
            ready_ts = calc.get("ready_ts")
            ready_dt = _format_hold_release_dt(ready_ts) if ready_ts else ""
            cd_str = _esc(_format_hold_countdown(calc["remaining_sec"]))
            when_line = (
                f"✅ Наберётся: <b>{ready_dt}</b> (через <b>{cd_str}</b>)"
                if ready_dt
                else f"✅ Наберётся через <b>{cd_str}</b>"
            )
            used = calc["used_items"]
            breakdown = (
                f"Баланс <b>{avail_rub:.2f} ₽</b> + <b>{len(used)}</b> ближайших разморозок = "
                f"<b>{res_rub:.2f} ₽</b>"
            )
            header_prefix = (
                f"🎯 <b>Расчёт вывода · {target_rub:.2f} ₽</b>\n"
                f"{rich_divider()}\n"
                f"{when_line}\n"
                f"{breakdown}"
            )
            eff_now = time.time() + float(schedule.get("clock_offset_sec") or 0.0)
            caption = header_prefix
            for take in range(len(used), 0, -1):
                sub_items = used[:take]
                tbl_rows: list[tuple[str, str, str]] = []
                for it in sub_items:
                    amt_str = f"<b>{kopeks_to_rub(int(it.get('amount_kopeks') or 0)):.2f} ₽</b>"
                    rel_ts = float(it.get("release_ts") or 0.0)
                    rem_sec = max(0, int(rel_ts - eff_now))
                    tbl_rows.append((
                        amt_str,
                        _format_hold_release_dt(rel_ts) or "—",
                        _esc(_format_hold_countdown(rem_sec)),
                    ))
                tbl = rich_data_table(("Сумма", "Дата", "Через"), tbl_rows, alignments=("left", "right", "right"))
                tail = f"\n<i>… и ещё {len(used) - take} разморозок</i>" if take < len(used) else ""
                cand = f"{header_prefix}\n\n{tbl}{tail}"
                if len(cand) <= PROFILE_CAPTION_LIMIT:
                    caption = cand
                    break
        else:
            short_rub = kopeks_to_rub(calc["shortfall_kopeks"])
            ready_ts = calc.get("ready_ts")
            ready_dt = _format_hold_release_dt(ready_ts) if ready_ts else ""
            cd_str = _esc(_format_hold_countdown(calc["remaining_sec"]))
            if ready_dt:
                full_line = f"\nПолная разморозка: <b>{ready_dt}</b> (через <b>{cd_str}</b>)"
            elif calc["used_items"]:
                full_line = f"\nПолная разморозка через <b>{cd_str}</b>"
            else:
                full_line = ""
            caption = (
                f"🎯 <b>Расчёт вывода · {target_rub:.2f} ₽</b>\n"
                f"{rich_divider()}\n"
                f"⚠️ <b>Не хватит даже после полной разморозки</b>\n"
                f"Максимум будет: <b>{res_rub:.2f} ₽</b> (не хватает <b>{short_rub:.2f} ₽</b>){full_line}"
            )

        caption = _clamp_caption_html(caption, PROFILE_CAPTION_LIMIT)

        kb = InlineKeyboardMarkup(row_width=2)
        kb.row(
            _btn("🔄 Другая сумма", "sc:hold:calc", style="primary"),
            _btn("⏳ Весь холд", "sc:hold:0"),
        )
        kb.row(_btn("◀ В профиль", "sc:profile"))
        return caption, kb

    def _register_hold_fsm(self, bot: Any, _msg_state: Any) -> None:
        @bot.message_handler(
            content_types=["text"],
            func=lambda m: _msg_state(m) == "hold_calc" and not (m.text or "").startswith("/"),
        )
        def _on_hold_calc_input(msg):
            if not self._is_admin(msg):
                return

            def _run() -> None:
                uid = self._extract_user_id(msg, msg.chat.id)
                target_kopeks = _parse_hold_target_rub(msg.text or "")
                if target_kopeks is None:
                    from telebot.types import InlineKeyboardMarkup

                    kb = InlineKeyboardMarkup(row_width=1)
                    kb.row(_btn("◀ Отмена", "sc:hold:0"))
                    self._safe_reply(
                        msg,
                        "⚠️ Некорректная сумма. Введите число от <b>0.01</b> до <b>100 000 000 ₽</b> "
                        "(например <code>500</code> или <code>1250.50</code>):",
                        reply_markup=kb,
                    )
                    return

                self._clear_state(msg.chat.id, uid)
                caption, kb = self.hold_calc_result_text_and_kb(target_kopeks)
                self._send_section_card(
                    msg.chat.id,
                    caption,
                    kb,
                    bg_theme="accounts",
                    title="Расчёт вывода",
                    badge_text=f"{kopeks_to_rub(target_kopeks):.2f} ₽",
                )

            self._guard_message_handler("hold_calc", msg, _run, clear_state_on_error=True)

    def _is_hold_cache_warm(self) -> bool:
        cardinal = getattr(self, "cardinal", None)
        if cardinal is None or getattr(cardinal, "web", None) is None:
            return True
        cache_lock = getattr(cardinal, "_cache_lock", None)
        if cache_lock is not None:
            with cache_lock:
                cached = getattr(cardinal, "_hold_schedule_cache", None)
        else:
            cached = getattr(cardinal, "_hold_schedule_cache", None)
        if not isinstance(cached, tuple) or len(cached) < 3:
            return False
        try:
            cached_ts, stored_ttl = float(cached[0]), float(cached[1])
        except (TypeError, ValueError):
            return False
        return (time.monotonic() - cached_ts) < stored_ttl

    def _handle_hold_cb(self, call: Any, data: str, cid: int, mid: int, uid: int) -> bool:
        if data == "sc:hold:calc":
            self._set_state(cid, "hold_calc", uid)

            def _render_hold_calc(ans_call_id: str | None = None) -> None:
                text, kb = self.hold_calc_prompt_text_and_kb()
                self._send_section_card(
                    cid,
                    text,
                    kb,
                    bg_theme="accounts",
                    title="Расчёт вывода",
                    badge_text=str(getattr(self.cardinal, "username", "") or f"v{STARVELL_VERSION}"),
                    msg=call.message,
                    msg_id=mid,
                    call_id=ans_call_id,
                )

            if self._is_hold_cache_warm():
                _render_hold_calc(call.id)
            else:
                self._submit_ui_task(
                    cid,
                    "hold:calc",
                    _render_hold_calc,
                    call_id=call.id,
                    answer_text="⏳ Загружаю данные холда…",
                    msg=call.message,
                    msg_id=mid,
                )
            return True

        if data.startswith("sc:hold:r:"):
            try:
                page = int(data.split(":", 3)[3])
            except (IndexError, ValueError):
                page = 0
            self._submit_ui_task(
                cid,
                f"hold:r:{page}",
                lambda: self._send_hold_list_card(
                    cid, page=page, refresh=True, message_id=mid, source_msg=call.message
                ),
                call_id=call.id,
                answer_text="⏳ Обновляю холд…",
                msg=call.message,
                msg_id=mid,
            )
            return True

        if data.startswith("sc:hold:"):
            try:
                page = int(data.split(":", 2)[2])
            except (IndexError, ValueError):
                page = 0
            if self._is_hold_cache_warm():
                self._send_hold_list_card(
                    cid, page=page, refresh=False, message_id=mid, source_msg=call.message, call_id=call.id
                )
            else:
                self._submit_ui_task(
                    cid,
                    f"hold:{page}",
                    lambda: self._send_hold_list_card(
                        cid, page=page, refresh=False, message_id=mid, source_msg=call.message
                    ),
                    call_id=call.id,
                    answer_text="⏳ Загружаю холд…",
                    msg=call.message,
                    msg_id=mid,
                )
            return True

        return False

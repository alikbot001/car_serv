"""Экраны управления лотами, поднятия и комиссий категорий Starvell Cardinal."""
from __future__ import annotations

import logging
import math
import time
from typing import Any

from cardinal.core.errors import format_user_error
from cardinal.tg_ui.kit import (
    _FALLBACK_CACHE_LOCK,
    _OFFERS_PER_PAGE,
    ProgressAnimator,
    _btn,
    _esc,
    _fmt_price_rub,
    _short_cb_key,
    _trim_text,
    rich_data_table,
    rich_divider,
    safe_edit_text,
)

log = logging.getLogger("starvell.tg_ui.lots")


class LotsScreensMixin:
    """Миксин экранов лотов (offers), поднятия (bump) и комиссий (fees)."""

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

        table_rows: list[tuple[str, str, str]] = []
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
            avail_str = "—" if avail is None else _esc(avail)
            table_rows.append((f"{st} {title_esc}", f"<b>{price_str}</b>", avail_str))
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
        if not table_rows:
            body = "Лотов не найдено. Проверьте подключение аккаунта в разделе «Настройки»."
        else:
            body = rich_data_table(
                ("Лот", "Цена", "Ост."),
                table_rows,
                alignments=("left", "right", "right"),
                striped=True,
                bordered=False,
                compact=True,
            )
        text = f"{header}\n{rich_divider()}\n{body}"

        if pages > 1:
            nav_btns = []
            if page > 0:
                nav_btns.append(_btn("◀", f"sc:offers:p:{page - 1}"))
            nav_btns.append(_btn(f"{page + 1}/{pages}", "sc:noop"))
            if page + 1 < pages:
                nav_btns.append(_btn("▶", f"sc:offers:p:{page + 1}"))
            kb.row(*nav_btns)

        kb.add(
            _btn("⬆️ Поднять", "sc:bump", style="success"),
            _btn("🔄 Обновить", "sc:offers:r"),
        )
        kb.add(_btn("◀ Назад", "sc:main"))
        return text, kb

    def fees_text_and_kb(self) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        records = self.cardinal.commissions.list_all() if getattr(self.cardinal, "commissions", None) else []
        header = f"📊 <b>Комиссии категорий ({len(records)})</b>"
        if not records:
            body = "Данные ещё не собраны. Комиссии определяются автоматически при публикации лотов."
        else:
            fee_rows = [
                (
                    f"<code>{r.category_id}</code>",
                    f"<b>{r.buyer_markup_pct:.2f}%</b>",
                    f"{r.seller_fee_pct:.2f}%",
                    str(r.samples_count),
                )
                for r in records
            ]
            body = rich_data_table(
                ("Кат.", "Наценка", "Комиссия", "Проб"),
                fee_rows,
                alignments=("left", "right", "right", "right"),
                striped=True,
                bordered=False,
                compact=True,
            )

        kb = InlineKeyboardMarkup(row_width=1)
        kb.add(_btn("◀ Назад", "sc:tech"))
        return f"{header}\n{rich_divider()}\n{body}", kb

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
                    errors.append(f"часть лотов не поднята: {format_user_error(exc)}")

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

    def _handle_lots_cb(self, call: Any, data: str, cid: int, mid: int, uid: int) -> bool:
        if data == "sc:offers":
            with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
                has_cached_offers = bool(self._offers_cache)
            if has_cached_offers:
                text, kb = self.offers_text_and_kb(page=0, refresh=False, fetch=False)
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
                    call_id=call.id,
                )
                return True

            def _work_offers() -> None:
                text, kb = self.offers_text_and_kb(page=0, refresh=False, fetch=True)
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

            self._submit_ui_task(
                cid,
                "offers",
                _work_offers,
                call_id=call.id,
                answer_text="⏳ Загружаю лоты…",
                msg=call.message,
                msg_id=mid,
            )
            return True

        if data == "sc:offers:r":
            def _work_offers_refresh() -> None:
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
                    err_kb.add(_btn("◀ Назад", "sc:offers"))
                    safe_edit_text(
                        self.bot,
                        cid,
                        f"⚠️ <b>Не удалось обновить лоты</b>\n\n{_esc(format_user_error(exc))}",
                        reply_markup=err_kb,
                        msg=animator.msg,
                        msg_id=animator.msg_id,
                    )

            self._submit_ui_task(
                cid,
                "offers:r",
                _work_offers_refresh,
                call_id=call.id,
                answer_text="⏳ Обновляем лоты…",
                msg=call.message,
                msg_id=mid,
            )
            return True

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
            return True

        if data.startswith("sc:ot:"):
            raw_key = data.split(":", 2)[2]

            def _work_offer_toggle() -> None:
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
                    try:
                        offer_fn = getattr(self.store, "offer", None)
                        bind_fn = getattr(self.store, "bind_offer", None)
                        if callable(offer_fn) and callable(bind_fn):
                            row = offer_fn(pid)
                            if isinstance(row, dict):
                                bind_fn(
                                    pid,
                                    title=str(row.get("title") or ""),
                                    node=str(row.get("node") or ""),
                                    price_kopeks=int(row.get("price_kopeks") or 0),
                                    availability=row.get("availability"),
                                    is_active=new_act,
                                    extra=row.get("extra") if isinstance(row.get("extra"), dict) else None,
                                )
                    except Exception as exc:
                        log.debug("sc:ot store sync(%s) error: %s", pid, exc)
                    try:
                        web_client = getattr(self.cardinal, "web", None)
                        inv_fn = getattr(web_client, "invalidate_offers_cache", None) if web_client is not None else None
                        if callable(inv_fn):
                            inv_fn()
                    except Exception as exc:
                        log.debug("sc:ot invalidate_offers_cache error: %s", exc)
                    text, kb = self.offers_text_and_kb(page=self._offers_page, refresh=False, fetch=False)
                else:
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

            self._submit_ui_task(
                cid,
                f"ot:{raw_key}",
                _work_offer_toggle,
                call_id=call.id,
                answer_text="⏳ Обновляю статус лота…",
                msg=call.message,
                msg_id=mid,
            )
            return True

        if data == "sc:bump":
            def _work_bump() -> None:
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
                    err_kb.add(_btn("◀ Назад", "sc:offers"))
                    safe_edit_text(
                        self.bot,
                        cid,
                        f"⚠️ <b>Не удалось поднять лоты</b>\n\n{_esc(format_user_error(exc))}",
                        reply_markup=err_kb,
                        msg=animator.msg,
                        msg_id=animator.msg_id,
                    )

            self._submit_ui_task(
                cid,
                "bump",
                _work_bump,
                call_id=call.id,
                answer_text="Поднимаем лоты…",
                msg=call.message,
                msg_id=mid,
            )
            return True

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
            return True

        return False

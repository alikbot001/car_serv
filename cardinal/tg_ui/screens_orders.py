"""Экраны заказов, подтверждений/возвратов и живых чатов Starvell Cardinal."""
from __future__ import annotations

import logging
import math
from typing import Any

from cardinal.core.errors import format_user_error
from cardinal.tg_ui.kit import (
    _CHATS_PER_PAGE,
    _FALLBACK_CACHE_LOCK,
    _btn,
    _esc,
    _fmt_price_rub,
    _trim_text,
    period_cutoffs,
    rich_data_table,
    rich_divider,
    rich_kv_table,
)

log = logging.getLogger("starvell.tg_ui.orders")


class OrdersScreensMixin:
    """Миксин экранов заказов (orders), 2-шаговых действий по заказам и живых чатов (chats)."""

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

        kv_rows: list[tuple[str, str]] = []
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
            snip_val = _esc(_trim_text(snippet, 36)) if snippet else "—"
            kv_rows.append((f"{badge}<b>{_esc(display_name)}</b>", snip_val))
            btn_prefix = "🔵 " if unread > 0 else "💬 "
            kb.add(_btn(f"{btn_prefix}{_trim_text(display_name, 15)}", f"sc:ch:{sid}"))

        header = f"💬 <b>Чаты Starvell ({total})</b> · стр. {page + 1}/{pages}"
        body = rich_kv_table(kv_rows) if kv_rows else "Активных чатов нет."
        text = f"{header}\n{rich_divider()}\n{body}"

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
            _btn("◀ Назад", "sc:main"),
        )
        return text, kb

    def chat_view_text_and_kb(self, sid: int) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        chat_id = self.store.chat_id_by_short(sid)
        if not chat_id:
            kb = InlineKeyboardMarkup(row_width=1)
            kb.add(_btn("◀ Назад", "sc:chats"))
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
                who = peer_name or "Покупатель"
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
        text = f"{header}\n{rich_divider()}\n{body}"

        kb = InlineKeyboardMarkup(row_width=2)
        kb.add(
            _btn("💬 Ответить", f"sc:cr:{sid}", style="primary"),
            _btn("🔄 Обновить", f"sc:ch:{sid}"),
        )
        kb.add(
            _btn("✅ Прочитано", f"sc:cread:{sid}"),
            _btn("🚫 ЧС", f"sc:bl:c:{sid}", style="danger"),
        )
        kb.add(_btn("◀ Назад", "sc:chats"))
        return text, kb

    def orders_text_and_kb(self, refresh: bool = False) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        today_orders = 0
        week_orders = 0
        today_rev = 0.0
        week_rev = 0.0
        if hasattr(self.store, "order_period_stats"):
            try:
                today_ts, week_ts = period_cutoffs()
                sync_fn = getattr(self.cardinal, "sync_orders_history", None)
                if callable(sync_fn):
                    try:
                        sync_fn(
                            max_pages=3,
                            ttl=60.0,
                            force=refresh,
                            stop_before_ts=week_ts - 86400,
                        )
                    except Exception as sync_exc:
                        log.debug("orders_text_and_kb sync_orders_history err: %s", sync_exc)
                st = self.store.order_period_stats(today_ts, week_ts) or {}
                today_orders = int(st.get("today_orders", 0) or 0)
                week_orders = int(st.get("week_orders", 0) or 0)
                today_rev = float(st.get("today_rev_rub", 0.0) or 0.0)
                week_rev = float(st.get("week_rev_rub", 0.0) or 0.0)
            except Exception as exc:
                log.debug("orders_text_and_kb stats err: %s", exc)

        orders_tbl = rich_data_table(
            ("", "Заказы", "Выручка"),
            (
                ("Сегодня", f"<b>{today_orders}</b>", f"<b>{_fmt_price_rub(today_rev)}</b>"),
                ("7 дней", f"<b>{week_orders}</b>", f"<b>{_fmt_price_rub(week_rev)}</b>"),
            ),
            alignments=("left", "right", "right"),
            striped=True,
            bordered=False,
            compact=True,
        )
        text = f"🛒 <b>Заказы Starvell</b>\n{rich_divider()}\n{orders_tbl}"
        kb = InlineKeyboardMarkup(row_width=2)
        kb.add(
            _btn("🔄 Обновить", "sc:orders:r"),
            _btn("◀ Назад", "sc:profile"),
        )
        return text, kb

    def _handle_orders_cb(self, call: Any, data: str, cid: int, mid: int, uid: int) -> bool:
        if data == "sc:chats":
            self.safe_answer_cbq(call.id)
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
            return True

        if data == "sc:chats:r":
            self.safe_answer_cbq(call.id)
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
            return True

        if data.startswith("sc:chats:p:"):
            self.safe_answer_cbq(call.id)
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
            return True

        if data in ("sc:orders", "sc:orders:r"):
            self.safe_answer_cbq(call.id)
            text, kb = self.orders_text_and_kb(refresh=(data == "sc:orders:r"))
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
            return True

        if data.startswith("sc:ch:"):
            try:
                sid = int(data.split(":", 2)[2])
            except ValueError:
                self._safe_answer(call.id, "⚠️ Неверный чат")
                return True
            self.safe_answer_cbq(call.id)
            text, kb = self.chat_view_text_and_kb(sid)
            self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
            return True

        if data.startswith("sc:cread:"):
            try:
                sid = int(data.split(":", 2)[2])
            except ValueError:
                self._safe_answer(call.id, "⚠️ Неверный чат")
                return True
            chat_id = self.store.chat_id_by_short(sid)
            if not chat_id:
                self._safe_answer(call.id, "⚠️ Чат не найден")
                return True
            self.cardinal.api.read_chat(chat_id)
            self._safe_answer(call.id, "✅ Прочитано")
            return True

        if data.startswith("sc:cr:"):
            try:
                sid = int(data.split(":", 2)[2])
            except ValueError:
                self._safe_answer(call.id, "⚠️ Неверный чат")
                return True
            chat_id = self.store.chat_id_by_short(sid)
            if not chat_id:
                self._safe_answer(call.id, "⚠️ Чат не найден")
                return True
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
            return True

        if data.startswith("sc:oc:ok:"):
            try:
                osid = int(data.split(":", 3)[3])
            except ValueError:
                self._safe_answer(call.id, "⚠️ Неверный заказ")
                return True
            meta = self.store.order_meta_by_short(osid)
            if not meta or not meta.get("order_id"):
                self._safe_answer(call.id, "⚠️ Заказ не найден")
                return True
            self.safe_answer_cbq(call.id)
            try:
                self.cardinal.api.mark_seller_completed(meta["order_id"])
            except Exception as exc:
                log.warning("mark_seller_completed(%s) error: %s", meta["order_id"], exc)
                text, kb = self._order_alert_text_and_kb(osid, meta, status_note="")
                err_html = f"{text}\n\n⚠️ <b>Не удалось подтвердить заказ:</b> {_esc(format_user_error(exc))}"
                self._safe_edit(err_html, cid, mid, reply_markup=kb, msg=call.message)
                return True
            try:
                if hasattr(self.store, "update_order_status"):
                    self.store.update_order_status(meta["order_id"], "COMPLETED")
            except Exception as exc:
                log.debug("update_order_status(%s) error: %s", meta["order_id"], exc)
            text, kb = self._order_alert_text_and_kb(
                osid, meta, status_note="✅ <b>Заказ подтверждён продавцом.</b>"
            )
            self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
            return True

        if data.startswith("sc:oc:no:"):
            try:
                osid = int(data.split(":", 3)[3])
            except ValueError:
                self._safe_answer(call.id, "⚠️ Неверный заказ")
                return True
            meta = self.store.order_meta_by_short(osid)
            if not meta:
                self._safe_answer(call.id, "⚠️ Заказ не найден")
                return True
            text, kb = self._order_alert_text_and_kb(osid, meta)
            self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
            return True

        if data.startswith("sc:oc:"):
            try:
                osid = int(data.split(":", 2)[2])
            except ValueError:
                self._safe_answer(call.id, "⚠️ Неверный заказ")
                return True
            meta = self.store.order_meta_by_short(osid)
            if not meta:
                self._safe_answer(call.id, "⚠️ Заказ не найден")
                return True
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
            return True

        if data.startswith("sc:or:ok:"):
            try:
                osid = int(data.split(":", 3)[3])
            except ValueError:
                self._safe_answer(call.id, "⚠️ Неверный заказ")
                return True
            meta = self.store.order_meta_by_short(osid)
            if not meta or not meta.get("order_id"):
                self._safe_answer(call.id, "⚠️ Заказ не найден")
                return True
            self.safe_answer_cbq(call.id)
            oid = str(meta["order_id"])
            try:
                self.cardinal.api.refund(oid)
            except Exception as exc:
                live_st = ""
                try:
                    live = self.cardinal.api.order(oid)
                    if isinstance(live, dict):
                        live_st = str(live.get("status") or "").strip().upper()
                except Exception as live_exc:
                    log.debug("sc:or:ok live order check err (%s): %s", oid, live_exc)
                if live_st in ("REFUND", "REFUNDED", "CANCELLED", "CANCELED"):
                    if hasattr(self.store, "update_order_status"):
                        try:
                            self.store.update_order_status(oid, live_st)
                        except Exception as st_exc:
                            log.debug("sc:or:ok update_order_status err (%s): %s", oid, st_exc)
                    text, kb = self._order_alert_text_and_kb(
                        osid,
                        meta,
                        status_note="💸 <b>Заказ уже возвращён на Starvell — статус обновлён.</b>",
                    )
                    self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
                    return True
                text, kb = self._order_alert_text_and_kb(osid, meta, status_note="")
                err_html = f"{text}\n\n⚠️ <b>Не удалось оформить возврат:</b> {_esc(format_user_error(exc))}"
                self._safe_edit(err_html, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
                return True

            if hasattr(self.store, "update_order_status"):
                try:
                    self.store.update_order_status(oid, "REFUND")
                except Exception as st_exc:
                    log.debug("sc:or:ok update_order_status err (%s): %s", oid, st_exc)
            text, kb = self._order_alert_text_and_kb(
                osid, meta, status_note="💸 <b>Возврат по заказу оформлен.</b>"
            )
            self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
            return True

        if data.startswith("sc:or:no:"):
            try:
                osid = int(data.split(":", 3)[3])
            except ValueError:
                self._safe_answer(call.id, "⚠️ Неверный заказ")
                return True
            meta = self.store.order_meta_by_short(osid)
            if not meta:
                self._safe_answer(call.id, "⚠️ Заказ не найден")
                return True
            text, kb = self._order_alert_text_and_kb(osid, meta)
            self._safe_edit(text, cid, mid, reply_markup=kb, call_id=call.id, msg=call.message)
            return True

        if data.startswith("sc:or:"):
            try:
                osid = int(data.split(":", 2)[2])
            except ValueError:
                self._safe_answer(call.id, "⚠️ Неверный заказ")
                return True
            meta = self.store.order_meta_by_short(osid)
            if not meta:
                self._safe_answer(call.id, "⚠️ Заказ не найден")
                return True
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
            return True

        return False

    def _register_orders_fsm(self, bot: Any, _msg_state: Any) -> None:
        @bot.message_handler(
            content_types=["text"],
            func=lambda m: _msg_state(m).startswith("chat_reply:")
            and not (m.text or "").startswith("/"),
        )
        def _on_chat_reply(msg):
            if not self._is_admin(msg):
                return

            def _run() -> None:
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

            self._guard_message_handler("chat_reply", msg, _run, clear_state_on_error=True)

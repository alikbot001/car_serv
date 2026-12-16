"""Экраны заказов, подтверждений/возвратов и живых чатов Starvell Cardinal."""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import io
import logging
import math
import sys
from typing import Any, Callable

from cardinal.api.web_client import fetch_chat_image
from cardinal.core.compat import extract_message_image_urls
from cardinal.core.errors import format_user_error
from cardinal.tg_ui import kit as starvell_ui_kit
from cardinal.tg_ui.kit import (
    _CHATS_PER_PAGE,
    _FALLBACK_CACHE_LOCK,
    _btn,
    _esc,
    _fmt_price_rub,
    _trim_text,
    _truncate_html,
    period_cutoffs,
    rich_data_table,
    rich_divider,
    rich_kv_table,
    strip_markup_styles,
)

log = logging.getLogger("starvell.tg_ui.orders")


class OrdersScreensMixin:
    """Миксин экранов заказов (orders), 2-шаговых действий по заказам и живых чатов (chats)."""

    def _send_chat_message_from_tg(self, chat_id: str, body: str) -> Any:
        send_fn = getattr(self.cardinal, "send_message", None)
        if callable(send_fn):
            try:
                return send_fn(chat_id, body, _source="tg")
            except TypeError:
                return send_fn(chat_id, body)
        return self.cardinal.api.send_message(chat_id, body)

    def _submit_media_task(self, fn: Callable[[], None]) -> bool:
        host = getattr(self.cardinal, "host", None)
        async_dispatch = getattr(host, "async_dispatch", True) if host is not None else True
        if not async_dispatch:
            try:
                fn()
            except Exception as exc:
                log.debug("sync media task error: %s", exc)
            return True

        with self._media_lock:
            if self._bg_stop.is_set():
                return False
            if self._media_inflight >= self._media_max_inflight:
                return False
            if self._media_pool is None:
                self._media_pool = ThreadPoolExecutor(
                    max_workers=2,
                    thread_name_prefix="sv-tg-media",
                )
            pool = self._media_pool
            self._media_inflight += 1

        def _wrapped() -> None:
            try:
                fn()
            except Exception as exc:
                log.debug("media worker task error: %s", exc)
            finally:
                with self._media_lock:
                    self._media_inflight = max(0, self._media_inflight - 1)

        try:
            pool.submit(_wrapped)
            return True
        except Exception as exc:
            with self._media_lock:
                self._media_inflight = max(0, self._media_inflight - 1)
            log.debug("media worker submit error: %s", exc)
            return False

    def _safe_send_photo(
        self,
        chat_id: int,
        raw_bytes: bytes,
        ext: str,
        caption: str = "",
        reply_markup: Any = None,
        *,
        is_gif: bool = False,
    ) -> Any:
        if self._is_headless():
            return None
        safe_ext = (ext or "jpg").strip().lstrip(".") or "jpg"
        safe_caption = _truncate_html(caption, 1024) if caption else None

        def _make_bio() -> io.BytesIO:
            buf = io.BytesIO(raw_bytes)
            buf.name = f"starvell_chat.{safe_ext}"
            return buf

        def _send_doc(markup: Any) -> Any:
            send_doc_fn = getattr(self.bot, "send_document", None)
            if not callable(send_doc_fn):
                raise RuntimeError("bot.send_document unavailable")
            try:
                return send_doc_fn(
                    chat_id,
                    _make_bio(),
                    caption=safe_caption,
                    reply_markup=markup,
                    parse_mode="HTML",
                )
            except Exception as doc_exc:
                err_low = str(doc_exc).lower()
                if markup is not None and starvell_ui_kit._is_style_rejection(err_low):
                    return send_doc_fn(
                        chat_id,
                        _make_bio(),
                        caption=safe_caption,
                        reply_markup=strip_markup_styles(markup, strip_copy_text="copy_text" in err_low),
                        parse_mode="HTML",
                    )
                raise

        send_photo_fn = getattr(self.bot, "send_photo", None)
        if is_gif or not callable(send_photo_fn):
            return _send_doc(reply_markup)

        try:
            return send_photo_fn(
                chat_id,
                _make_bio(),
                caption=safe_caption,
                reply_markup=reply_markup,
                parse_mode="HTML",
            )
        except Exception as exc:
            err_low = str(exc).lower()
            if reply_markup is not None and starvell_ui_kit._is_style_rejection(err_low):
                stripped = strip_markup_styles(reply_markup, strip_copy_text="copy_text" in err_low)
                try:
                    return send_photo_fn(
                        chat_id,
                        _make_bio(),
                        caption=safe_caption,
                        reply_markup=stripped,
                        parse_mode="HTML",
                    )
                except Exception:
                    return _send_doc(stripped)
            return _send_doc(reply_markup)

    def _send_chat_photo_to_admin(
        self,
        uid: int,
        url: str,
        *,
        caption: str = "",
        reply_markup: Any = None,
        sv_chat_id: str = "",
    ) -> bool:
        if self._is_headless() or not url:
            return False
        web = getattr(self.cardinal, "web", None)
        sess = getattr(web, "http", None) if web is not None else None
        ctrl_mod = sys.modules.get("cardinal.tg_ui.controller")
        fetch_fn = getattr(ctrl_mod, "fetch_chat_image", fetch_chat_image)
        try:
            fetched = fetch_fn(url, session=sess)
        except Exception as exc:
            log.debug("fetch_chat_image(%s) err: %s", str(url)[:120], exc)
            return False
        if not fetched:
            return False
        raw_bytes, mime, ext = fetched
        is_gif = (mime == "image/gif" or ext == "gif")
        try:
            sent = self._safe_send_photo(
                uid,
                raw_bytes,
                ext,
                caption=caption,
                reply_markup=reply_markup,
                is_gif=is_gif,
            )
            msg_id = getattr(sent, "message_id", None)
            if sv_chat_id and msg_id is not None:
                self.store.save_tg_msg_link(uid, int(msg_id), sv_chat_id)
            return True
        except Exception as exc:
            log.debug("_send_chat_photo_to_admin(%s) err: %s", uid, exc)
            return False

    def _deliver_chat_media_notification(
        self,
        *,
        chat_id: str,
        header: str,
        raw_text: str,
        imgs: list[str],
        kb: Any,
        extra_caption_prefix: str,
        log_tag: str,
    ) -> None:
        admin_ids = list(self._get_admin_ids())
        if not imgs:
            body_text = raw_text or "—"
            text = f"{header}\n\n{_esc(_trim_text(body_text, 1500, single_line=False))}"
            for uid in admin_ids:
                try:
                    sent = self._safe_send(uid, text, reply_markup=kb)
                    msg_id = getattr(sent, "message_id", None)
                    if msg_id is not None:
                        self.store.save_tg_msg_link(uid, int(msg_id), chat_id)
                except Exception as exc:
                    log.debug("%s err: %s", log_tag, exc)
            return

        caption_1 = (
            f"{header}\n\n{_esc(_trim_text(raw_text, 850, single_line=False))}"
            if raw_text
            else header
        )
        if raw_text:
            fallback_text = (
                f"{header}\n\n{_esc(_trim_text(raw_text, 1500, single_line=False))}"
                "\n\n🖼 <i>Не удалось загрузить изображение</i>"
            )
        else:
            fallback_text = f"{header}\n\n🖼 <i>Не удалось загрузить изображение</i>"

        def _deliver_photos() -> None:
            total = len(imgs)
            for uid in admin_ids:
                try:
                    ok_first = self._send_chat_photo_to_admin(
                        uid,
                        imgs[0],
                        caption=caption_1,
                        reply_markup=kb,
                        sv_chat_id=chat_id,
                    )
                    if ok_first:
                        for idx, extra_url in enumerate(imgs[1:], start=2):
                            self._send_chat_photo_to_admin(
                                uid,
                                extra_url,
                                caption=f"{extra_caption_prefix} · фото {idx}/{total}",
                                reply_markup=None,
                                sv_chat_id=chat_id,
                            )
                    else:
                        sent = self._safe_send(uid, fallback_text, reply_markup=kb)
                        msg_id = getattr(sent, "message_id", None)
                        if msg_id is not None:
                            self.store.save_tg_msg_link(uid, int(msg_id), chat_id)
                except Exception as exc:
                    log.debug("%s photo err: %s", log_tag, exc)

        if not self._submit_media_task(_deliver_photos):
            for uid in admin_ids:
                try:
                    sent = self._safe_send(uid, fallback_text, reply_markup=kb)
                    msg_id = getattr(sent, "message_id", None)
                    if msg_id is not None:
                        self.store.save_tg_msg_link(uid, int(msg_id), chat_id)
                except Exception as exc:
                    log.debug("%s fallback err: %s", log_tag, exc)

    def chats_text_and_kb(self, page: int = 0, refresh: bool = False, fetch: bool = True) -> tuple[str, Any]:
        from telebot.types import InlineKeyboardMarkup

        with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
            need_scan = refresh or fetch or not self._chats_cache
        if need_scan:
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
                if not snippet and extract_message_image_urls(last_msg):
                    snippet = "🖼 Фото"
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
                nav_btns.append(_btn("◀", f"sc:chats:p:{page - 1}"))
            nav_btns.append(_btn(f"{page + 1}/{pages}", "sc:noop"))
            if page + 1 < pages:
                nav_btns.append(_btn("▶", f"sc:chats:p:{page + 1}"))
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

        raw_msgs: list[dict[str, Any]] = []
        used_local_fallback = False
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
            log.warning("messages_list err: %s", exc)
            if hasattr(self.store, "list_chat_messages"):
                try:
                    raw_msgs = self.store.list_chat_messages(chat_id, limit=15)
                    used_local_fallback = True
                except Exception as db_exc:
                    log.debug("list_chat_messages fallback err: %s", db_exc)
                    raw_msgs = []

        if not used_local_fallback and len(raw_msgs) >= 2:
            t0 = str(raw_msgs[0].get("createdAt") or "")
            t1 = str(raw_msgs[-1].get("createdAt") or "")
            if t0 and t1 and t0 > t1:
                raw_msgs = list(reversed(raw_msgs))

        display_msgs = raw_msgs[-15:]
        source_map: dict[str, str] = {}
        if not used_local_fallback and hasattr(self.store, "chat_message_sources"):
            mids = [str(m.get("id") or "").strip() for m in display_msgs if isinstance(m, dict) and m.get("id")]
            if mids:
                try:
                    source_map = self.store.chat_message_sources(mids) or {}
                except Exception as src_exc:
                    log.debug("chat_message_sources err: %s", src_exc)

        msg_lines: list[str] = []
        recent_photos: list[str] = []
        seen_photos: set[str] = set()

        for m in display_msgs:
            if not isinstance(m, dict):
                continue
            if used_local_fallback:
                author_id = str(m.get("author_id") or "")
                direction = str(m.get("direction") or "in").lower()
                src_val = str(m.get("source") or "").lower()
                is_sys = src_val == "system" or (direction != "out" and not author_id)
                is_out = direction == "out" or (bool(my_id) and author_id == my_id)
                imgs = [str(u).strip() for u in (m.get("images") or []) if isinstance(u, str) and u.strip()]
                author_fallback = str(m.get("author_name") or "")
            else:
                mid_str = str(m.get("id") or "").strip()
                author_id = str(m.get("authorPublicId") or "")
                is_sys = m.get("type") == "NOTIFICATION" or not author_id
                is_out = bool(my_id) and author_id == my_id
                src_val = str(source_map.get(mid_str) or ("web" if is_out else "buyer")).lower()
                imgs = extract_message_image_urls(m)
                author_fallback = ""

            if is_sys:
                who = "⚙️ Система"
            elif is_out:
                if src_val == "bot":
                    who = "🤖 Бот"
                elif src_val == "tg":
                    who = "📱 Вы (TG)"
                else:
                    who = "🌐 Вы (Starvell)"
            else:
                who = f"👤 {peer_name or author_fallback or 'Покупатель'}"

            for img_url in imgs:
                if img_url not in seen_photos:
                    seen_photos.add(img_url)
                    recent_photos.append(img_url)

            content = str(m.get("content") or "").strip()
            if not content and imgs:
                content = "[изображение]"
            elif imgs:
                content = f"{content} [+{len(imgs)} фото]"
            if not content:
                content = "—"
            msg_lines.append(f"<b>{_esc(who)}:</b> {_esc(_trim_text(content, 240, single_line=False))}")

        with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
            img_cache = getattr(self, "_chat_images_cache", None)
            if img_cache is None:
                img_cache = OrderedDict()
                self._chat_images_cache = img_cache
            if recent_photos:
                img_cache[chat_id] = (display_name, list(recent_photos))
                img_cache.move_to_end(chat_id)
                while len(img_cache) > 64:
                    img_cache.popitem(last=False)
            else:
                img_cache.pop(chat_id, None)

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
        if recent_photos:
            kb.row(_btn(f"🖼 Фото ({len(recent_photos)})", f"sc:chimg:{sid}"))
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
        if data in ("sc:chats", "sc:chats:r"):
            is_refresh = data == "sc:chats:r"

            def _work_chats() -> None:
                text, kb = self.chats_text_and_kb(page=0, refresh=is_refresh)
                with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
                    chats_cnt = len(self._chats_cache)
                self._send_section_card(
                    cid,
                    text,
                    kb,
                    bg_theme="chats",
                    title="Чаты",
                    badge_text=f"{chats_cnt} диалогов",
                    msg=call.message,
                    msg_id=mid,
                )

            self._submit_ui_task(
                cid,
                data,
                _work_chats,
                call_id=call.id,
                answer_text="⏳ Обновляю чаты…" if is_refresh else "⏳ Загружаю чаты…",
                msg=call.message,
                msg_id=mid,
            )
            return True

        if data.startswith("sc:chats:p:"):
            self.safe_answer_cbq(call.id)
            try:
                page = int(data.split(":", 3)[3])
            except ValueError:
                page = 0
            text, kb = self.chats_text_and_kb(page=page, refresh=False, fetch=False)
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
            is_refresh = data == "sc:orders:r"

            def _work_orders() -> None:
                text, kb = self.orders_text_and_kb(refresh=is_refresh)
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
                )

            self._submit_ui_task(
                cid,
                data,
                _work_orders,
                call_id=call.id,
                answer_text="⏳ Обновляю заказы…" if is_refresh else "⏳ Загружаю заказы…",
                msg=call.message,
                msg_id=mid,
            )
            return True

        if data.startswith("sc:chimg:"):
            try:
                sid = int(data.split(":", 2)[2])
            except ValueError:
                self._safe_answer(call.id, "⚠️ Неверный чат")
                return True
            chat_id = self.store.chat_id_by_short(sid)
            if not chat_id:
                self._safe_answer(call.id, "⚠️ Чат не найден")
                return True

            media_lock = getattr(self, "_media_lock", None) or _FALLBACK_CACHE_LOCK
            inflight_key = (int(cid), int(sid))
            with media_lock:
                chimg_set = getattr(self, "_chimg_inflight", None)
                if chimg_set is None:
                    chimg_set = set()
                    self._chimg_inflight = chimg_set
                if inflight_key in chimg_set:
                    self._safe_answer(call.id, "⏳ Фото уже загружаются…")
                    return True

            cached_entry = None
            with (getattr(self, "_cache_lock", None) or _FALLBACK_CACHE_LOCK):
                img_cache = getattr(self, "_chat_images_cache", None)
                if img_cache is not None:
                    cached_entry = img_cache.get(chat_id)

            if cached_entry is not None:
                display_name, cached_urls = cached_entry
                photos = list(cached_urls)
            else:
                _, peer_name = self._chat_peer_info(None, chat_id)
                display_name = peer_name or f"Чат #{sid}"
                photos = []
                if hasattr(self.store, "list_chat_messages"):
                    try:
                        seen_u: set[str] = set()
                        for row in self.store.list_chat_messages(chat_id, limit=15):
                            for u in (row.get("images") or []):
                                if isinstance(u, str) and u.strip() and u not in seen_u:
                                    seen_u.add(u)
                                    photos.append(u)
                    except Exception:
                        photos = []

            if not photos:
                self._safe_answer(call.id, "🖼 В этом чате нет фото")
                return True

            self._safe_answer(call.id, "🖼 Загружаю фото…")
            with media_lock:
                self._chimg_inflight.add(inflight_key)

            recent_5 = photos[-5:]

            def _send_recent_photos() -> None:
                try:
                    total = len(recent_5)
                    sent_any = False
                    for idx, url in enumerate(recent_5, start=1):
                        cap = f"🖼 <b>{_esc(display_name)}</b> · фото {idx}/{total}"
                        if self._send_chat_photo_to_admin(
                            cid,
                            url,
                            caption=cap,
                            reply_markup=None,
                            sv_chat_id=chat_id,
                        ):
                            sent_any = True
                    if not sent_any:
                        self._safe_send(
                            cid,
                            f"🖼 <b>{_esc(display_name)}</b>: <i>Не удалось загрузить изображения</i>",
                        )
                finally:
                    with media_lock:
                        self._chimg_inflight.discard(inflight_key)

            if not self._submit_media_task(_send_recent_photos):
                with media_lock:
                    self._chimg_inflight.discard(inflight_key)
                self._safe_send(
                    cid,
                    f"🖼 <b>{_esc(display_name)}</b>: <i>Очередь загрузки фото переполнена, попробуйте позже</i>",
                )
            return True

        if data.startswith("sc:ch:"):
            try:
                sid = int(data.split(":", 2)[2])
            except ValueError:
                self._safe_answer(call.id, "⚠️ Неверный чат")
                return True

            def _work_chat_view() -> None:
                text, kb = self.chat_view_text_and_kb(sid)
                self._safe_edit(text, cid, mid, reply_markup=kb, msg=call.message)

            self._submit_ui_task(
                cid,
                f"ch:{sid}",
                _work_chat_view,
                call_id=call.id,
                answer_text="⏳ Загружаю чат…",
                msg=call.message,
                msg_id=mid,
            )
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
            self._submit_ui_task(
                cid,
                f"cread:{sid}",
                lambda: self.cardinal.api.read_chat(chat_id),
                call_id=call.id,
                answer_text="✅ Прочитано",
                msg=call.message,
                msg_id=None,
            )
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

            def _work_oc_ok() -> None:
                try:
                    self.cardinal.api.mark_seller_completed(meta["order_id"])
                except Exception as exc:
                    log.warning("mark_seller_completed(%s) error: %s", meta["order_id"], exc)
                    text, kb = self._order_alert_text_and_kb(osid, meta, status_note="")
                    err_html = f"{text}\n\n⚠️ <b>Не удалось подтвердить заказ:</b> {_esc(format_user_error(exc))}"
                    self._safe_edit(err_html, cid, mid, reply_markup=kb, msg=call.message)
                    return
                try:
                    if hasattr(self.store, "update_order_status"):
                        self.store.update_order_status(meta["order_id"], "COMPLETED")
                except Exception as exc:
                    log.debug("update_order_status(%s) error: %s", meta["order_id"], exc)
                text, kb = self._order_alert_text_and_kb(
                    osid, meta, status_note="✅ <b>Заказ подтверждён продавцом.</b>"
                )
                self._safe_edit(text, cid, mid, reply_markup=kb, msg=call.message)

            self._submit_ui_task(
                cid,
                f"oc:ok:{osid}",
                _work_oc_ok,
                call_id=call.id,
                answer_text="⏳ Подтверждаю заказ…",
                msg=call.message,
                msg_id=mid,
            )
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
            oid = str(meta["order_id"])

            def _work_or_ok() -> None:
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
                        self._safe_edit(text, cid, mid, reply_markup=kb, msg=call.message)
                        return
                    text, kb = self._order_alert_text_and_kb(osid, meta, status_note="")
                    err_html = f"{text}\n\n⚠️ <b>Не удалось оформить возврат:</b> {_esc(format_user_error(exc))}"
                    self._safe_edit(err_html, cid, mid, reply_markup=kb, msg=call.message)
                    return

                if hasattr(self.store, "update_order_status"):
                    try:
                        self.store.update_order_status(oid, "REFUND")
                    except Exception as st_exc:
                        log.debug("sc:or:ok update_order_status err (%s): %s", oid, st_exc)
                text, kb = self._order_alert_text_and_kb(
                    osid, meta, status_note="💸 <b>Возврат по заказу оформлен.</b>"
                )
                self._safe_edit(text, cid, mid, reply_markup=kb, msg=call.message)

            self._submit_ui_task(
                cid,
                f"or:ok:{osid}",
                _work_or_ok,
                call_id=call.id,
                answer_text="⏳ Оформляю возврат…",
                msg=call.message,
                msg_id=mid,
            )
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
                    self._send_chat_message_from_tg(chat_id, body)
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

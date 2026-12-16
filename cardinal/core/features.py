"""Встроенный движок функций Starvell Cardinal v3.3.5: автоответчик, отзывы, автовосстановление лотов, алерты."""
from __future__ import annotations

import html
import logging
import re
from collections import OrderedDict
import threading
import time
from typing import Any

from cardinal.api.seller_api import rub_to_kopeks
from cardinal.core.compat import MessageTypes
from cardinal.core.env import redact_secrets

log = logging.getLogger("starvell.features")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_DOLLAR_REVIEW_RE = re.compile(r"\$(username|order_id|rating)\b")
_DOLLAR_MSG_RE = re.compile(r"\$(username)\b")

_AUTODELIVERY_CONFIRM_TOKENS: frozenset[str] = frozenset({
    "+",
    "-",
    "да",
    "нет",
    "yes",
    "no",
    "ок",
    "ok",
    "подтверждаю",
    "отмена",
})
_TG_USERNAME_RE = re.compile(r"^@[A-Za-z0-9_]{3,64}$")
_AUTODELIVERY_URL_MARKERS: tuple[str, ...] = (
    "http://",
    "https://",
    "t.me/",
    "vk.com/",
    "youtube.com/",
    "youtu.be/",
    "tiktok.com/",
    "instagram.com/",
)

DEFAULT_KV: dict[str, str] = {
    "auto_reply": "0",
    "auto_reply_text": "",
    "auto_review_reply": "0",
    "review_reply_1": "",
    "review_reply_2": "",
    "review_reply_3": "",
    "review_reply_4": "",
    "review_reply_5": "Спасибо за 5★ отзыв, {username}!",
    "greeting_cooldown_sec": "86400",
    "auto_responder": "1",
    "auto_restore": "0",
    "auto_restore_qty": "1",
    "auto_disable": "0",
    "notify_messages": "1",
    "notify_outgoing_messages": "1",
    "notify_orders": "1",
    "notify_reviews": "1",
    "notify_errors": "1",
}


class _SafeFormatDict(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def _render_review_template(template: str, *, username: str, order_id: str, rating: int) -> str:
    normalized = (
        _DOLLAR_REVIEW_RE.sub(lambda m: "{" + m.group(1) + "}", template)
        if "$" in template
        else template
    )
    ctx = _SafeFormatDict(username=username, order_id=order_id, rating=rating)
    try:
        return normalized.format_map(ctx)
    except ValueError:
        return (
            normalized
            .replace("{username}", str(username))
            .replace("{order_id}", str(order_id))
            .replace("{rating}", str(rating))
        )


def _render_message_template(template: str, *, username: str) -> str:
    if "{username}" not in template and "$username" not in template:
        return template
    normalized = _DOLLAR_MSG_RE.sub("{username}", template) if "$username" in template else template
    ctx = _SafeFormatDict(username=username)
    try:
        return normalized.format_map(ctx)
    except ValueError:
        return normalized.replace("{username}", str(username))


def _is_autodelivery_flow_message(text: str) -> bool:
    """Возвращает True, если сообщение является токеном/вводом автовыдачи или командой бота."""
    cleaned = str(text or "").strip()
    if not cleaned:
        return True
    low = cleaned.lower()
    if low in _AUTODELIVERY_CONFIRM_TOKENS:
        return True
    if cleaned[0] in ("!", "/"):
        return True
    if _TG_USERNAME_RE.match(cleaned):
        return True
    if any(marker in low for marker in _AUTODELIVERY_URL_MARKERS):
        return True
    return False


SYSTEM_AUTHORS: frozenset[str] = frozenset({
    "starvell_robot",
    "starvell",
    "support",
    "system",
    "starvell_support",
})


def _is_system_message(msg_type: Any) -> bool:
    if msg_type == MessageTypes.SYSTEM:
        return True
    s = str(msg_type or "").strip().upper()
    return s == "SYSTEM" or s.endswith(".SYSTEM")


def _is_system_author(author: Any) -> bool:
    norm = str(author or "").strip().lower()
    return not norm or norm in SYSTEM_AUTHORS


class FeatureEngine:
    """Обработчик встроенных функций: сток лотов, приветствия, автоответчик, отзывы и уведомления."""

    def __init__(self, cardinal: Any):
        self.cardinal = cardinal
        self._err_lock = threading.Lock()
        self._err_last_ts: OrderedDict[tuple[str, str], float] = OrderedDict()
        self._err_last_ts_max: int = 256
        self._order_chat_lock = threading.Lock()
        self._recent_order_chats: OrderedDict[str, float] = OrderedDict()
        self._recent_order_chats_max: int = 512

    def mark_chat_order_active(self, chat_id: str, ttl_sec: float = 1800.0) -> None:
        key = str(chat_id or "").strip()
        if not key:
            return
        now = time.monotonic()
        expires_at = now + max(0.0, float(ttl_sec))
        with self._order_chat_lock:
            self._recent_order_chats[key] = expires_at
            self._recent_order_chats.move_to_end(key)
            while len(self._recent_order_chats) > self._recent_order_chats_max:
                self._recent_order_chats.popitem(last=False)

    def is_chat_order_active(self, chat_id: str) -> bool:
        key = str(chat_id or "").strip()
        if not key:
            return False
        now = time.monotonic()
        with self._order_chat_lock:
            exp = self._recent_order_chats.get(key)
            if exp is None:
                return False
            if exp <= now:
                self._recent_order_chats.pop(key, None)
                return False
            return True

    def init_defaults(self) -> None:
        store = self.cardinal.store
        has_fn = getattr(store, "has", None)
        for key, value in DEFAULT_KV.items():
            if callable(has_fn):
                missing = not has_fn(key)
            else:
                missing = store.get(key, None) is None
            if missing:
                store.set(key, value)

    # ------------------------------------------------------------------ заказы
    def handle_order(self, order: Any) -> None:
        store = self.cardinal.store
        buyer_id = str(getattr(order, "buyer_id", "") or "").strip()
        buyer_username = str(getattr(order, "buyer_username", "") or "")
        order_chat_id = str(getattr(order, "chat_id", "") or "").strip()
        if order_chat_id:
            self.mark_chat_order_active(order_chat_id)
        if buyer_id:
            self.mark_chat_order_active(f"buyer:{buyer_id}")

        is_bl = store.is_blacklisted(buyer_id, buyer_username)
        try:
            order.is_blacklisted = is_bl
        except Exception:
            pass
        if is_bl:
            log.warning(
                "заказ %s от покупателя из ЧС: %s (%s)",
                getattr(order, "id", "?"),
                buyer_username or "?",
                buyer_id or "?",
            )

        lot_id = str(getattr(order, "lot_id", "") or "").strip()
        auto_restore = store.get("auto_restore") == "1"
        auto_disable = store.get("auto_disable") == "1"

        if lot_id and UUID_RE.match(lot_id) and (auto_restore or auto_disable):
            try:
                remaining: int | None = None
                info: dict[str, Any] | None = None
                web = getattr(self.cardinal, "web", None)
                if web is not None:
                    try:
                        fetched = web.get_offer(lot_id)
                        if isinstance(fetched, dict):
                            info = fetched
                            avail = info.get("availability")
                            if avail is None and isinstance(info.get("raw"), dict):
                                avail = info["raw"].get("availability")
                            if avail is not None:
                                remaining = int(avail)
                    except Exception as exc:
                        log.debug("get_offer(%s) fallback to store: %s", lot_id, exc)

                row = store.offer(lot_id) or {}
                if remaining is None and row.get("availability") is not None:
                    ordered_qty = max(1, int(getattr(order, "amount", 1) or 1))
                    remaining = max(0, int(row["availability"]) - ordered_qty)

                # Resolve title, node, and price_kopeks without zeroing out existing or known prices
                title = (
                    row.get("title")
                    or (info.get("briefDescription") if isinstance(info, dict) else "")
                    or getattr(order, "title", "")
                    or ""
                )
                node = row.get("node") or (
                    str(info.get("categoryId") or "") if isinstance(info, dict) else ""
                )
                price_kopeks = int(row.get("price_kopeks") or 0)
                if price_kopeks <= 0 and isinstance(info, dict) and info.get("price") is not None:
                    try:
                        price_kopeks = rub_to_kopeks(info["price"])
                    except Exception as exc:
                        log.debug("handle_order price parse from web info(%s) err: %s", lot_id, exc)
                if price_kopeks <= 0:
                    ord_price = getattr(order, "price", 0) or 0
                    ord_qty = max(1, int(getattr(order, "amount", 1) or 1))
                    if ord_price:
                        try:
                            price_kopeks = rub_to_kopeks(float(ord_price) / ord_qty)
                        except Exception as exc:
                            log.debug("handle_order price parse from order(%s) err: %s", lot_id, exc)

                if remaining is not None and remaining <= 0:
                    if auto_restore:
                        try:
                            qty = max(1, int(store.get("auto_restore_qty") or "1"))
                        except ValueError:
                            qty = 1
                        self.cardinal.api.offer_partial_update(lot_id, availability=qty, isActive=True)
                        if web is not None and hasattr(web, "invalidate_offers_cache"):
                            try:
                                web.invalidate_offers_cache()
                            except Exception as exc:
                                log.debug("auto_restore invalidate_offers_cache(%s) err: %s", lot_id, exc)
                        store.bind_offer(
                            lot_id,
                            title=title,
                            node=node,
                            price_kopeks=price_kopeks,
                            availability=qty,
                            is_active=True,
                            extra=row.get("extra"),
                        )
                        log.info("автовосстановление лота %s -> availability=%s", lot_id, qty)
                    elif auto_disable:
                        self.cardinal.api.offer_partial_update(lot_id, isActive=False)
                        if web is not None and hasattr(web, "invalidate_offers_cache"):
                            try:
                                web.invalidate_offers_cache()
                            except Exception:
                                pass
                        store.bind_offer(
                            lot_id,
                            title=title,
                            node=node,
                            price_kopeks=price_kopeks,
                            availability=0,
                            is_active=False,
                            extra=row.get("extra"),
                        )
                        log.info("автоотключение лота %s (остаток <= 0)", lot_id)
                elif remaining is not None and remaining > 0 and row:
                    # Persist decremented availability so API-only mode tracks stock accurately
                    store.bind_offer(
                        lot_id,
                        title=title,
                        node=node,
                        price_kopeks=price_kopeks,
                        availability=remaining,
                        is_active=bool(row.get("is_active", True)),
                        extra=row.get("extra"),
                    )
            except Exception as exc:
                log.warning("ошибка автовосстановления/отключения лота %s: %s", lot_id, exc)
                self.notify_error("features.stock", exc)

        if store.get("notify_orders", "1") == "1":
            tg_ui = getattr(self.cardinal, "tg_ui", None)
            if tg_ui is not None and hasattr(tg_ui, "notify_new_order"):
                try:
                    tg_ui.notify_new_order(order)
                except Exception as exc:
                    log.warning("notify_new_order error: %s", exc)

    # --------------------------------------------------------------- сообщения
    def handle_message(self, message: Any, chat: Any = None) -> None:
        store = self.cardinal.store
        is_system = _is_system_message(getattr(message, "type", None))
        author_id = str(getattr(message, "author_id", "") or "").strip()
        author = str(getattr(message, "author", "") or "")
        is_system_author = _is_system_author(author)
        blacklisted = store.is_blacklisted(author_id, author)

        if not is_system and not is_system_author and not blacklisted:
            responder_replied = False
            if store.get("auto_responder", "1") == "1" and getattr(message, "text", None):
                txt = str(message.text).strip().lower()
                if txt:
                    rules = store.list_auto_rules()
                    reply: str | None = None
                    for rule in rules:
                        if str(rule.get("match_mode", "exact")).lower() == "exact":
                            trig = str(rule.get("trigger", "")).strip().lower()
                            if trig and trig == txt:
                                reply = str(rule.get("response", ""))
                                break
                    if reply is None:
                        for rule in rules:
                            if str(rule.get("match_mode", "exact")).lower() == "contains":
                                trig = str(rule.get("trigger", "")).strip().lower()
                                if trig and trig in txt:
                                    reply = str(rule.get("response", ""))
                                    break
                    if reply:
                        rendered = _render_message_template(reply, username=author or "покупатель")
                        try:
                            self.cardinal.send_message(message.chat_id, rendered)
                            responder_replied = True
                        except Exception as exc:
                            log.warning("auto_responder err: %s", exc)

            if not responder_replied and store.get("auto_reply") == "1":
                msg_text = str(getattr(message, "text", "") or "")
                msg_chat_id = str(getattr(message, "chat_id", "") or "").strip()
                plugin_checker = getattr(self.cardinal, "is_chat_handled_by_plugin", None)
                plugin_busy = False
                if callable(plugin_checker) and msg_chat_id:
                    try:
                        plugin_busy = bool(plugin_checker(msg_chat_id))
                    except Exception as exc:
                        log.debug("is_chat_handled_by_plugin(%s) error: %s", msg_chat_id, exc)
                skip_auto_reply = (
                    _is_autodelivery_flow_message(msg_text)
                    or self.is_chat_order_active(msg_chat_id)
                    or (bool(author_id) and self.is_chat_order_active(f"buyer:{author_id}"))
                    or plugin_busy
                )
                if not skip_auto_reply:
                    tpl = (store.get("auto_reply_text") or "").strip()
                    if tpl:
                        buyer_key = author_id or msg_chat_id
                        last_ts = store.get_greeting_ts(buyer_key)
                        try:
                            cooldown = int(store.get("greeting_cooldown_sec") or "86400")
                        except ValueError:
                            cooldown = 86400
                        now_ts = int(time.time())
                        if last_ts == 0 or (cooldown > 0 and now_ts - last_ts >= cooldown):
                            rendered = _render_message_template(tpl, username=author or "покупатель")
                            try:
                                self.cardinal.send_message(message.chat_id, rendered)
                                store.record_greeting(buyer_key, str(message.chat_id), now_ts)
                            except Exception as exc:
                                log.warning("auto_reply err: %s", exc)

        has_content = (
            bool(str(getattr(message, "text", "") or "").strip())
            or bool(getattr(message, "image_link", None))
            or bool(getattr(message, "images", None))
        )
        if not is_system and not is_system_author and has_content and store.get("notify_messages", "1") == "1":
            tg_ui = getattr(self.cardinal, "tg_ui", None)
            if tg_ui is not None and hasattr(tg_ui, "notify_new_message"):
                try:
                    tg_ui.notify_new_message(message, chat=chat)
                except Exception as exc:
                    log.warning("notify_new_message error: %s", exc)

    # ------------------------------------------------------------------ отзывы
    def handle_review(self, raw: dict) -> bool:
        """Обрабатывает отзыв. Возвращает False, если автоответ не удался и требует повтора."""
        if not isinstance(raw, dict):
            return True
        store = self.cardinal.store
        review_id = str(raw.get("id") or raw.get("publicId") or "").strip()
        try:
            rating = int(raw.get("rating") or raw.get("stars") or 0)
        except (TypeError, ValueError):
            rating = 0
        text = str(raw.get("content") or raw.get("text") or raw.get("comment") or "").strip()
        order_obj = raw.get("order") if isinstance(raw.get("order"), dict) else {}
        order_id = str(raw.get("orderId") or order_obj.get("id") or order_obj.get("publicId") or "").strip()

        author_obj = raw.get("author") or raw.get("buyer") or order_obj.get("buyer") or {}
        if not isinstance(author_obj, dict):
            author_obj = {}
        buyer_id = str(
            raw.get("authorPublicId")
            or raw.get("buyerId")
            or author_obj.get("publicId")
            or author_obj.get("id")
            or ""
        ).strip()
        buyer_username = str(
            raw.get("authorUsername")
            or raw.get("buyerUsername")
            or author_obj.get("username")
            or ""
        ).strip()
        has_response = bool(raw.get("response") or raw.get("reviewResponse") or raw.get("sellerResponse"))

        auto_replied = False
        reply_text = ""
        reply_failed = False
        if (
            store.get("auto_review_reply") == "1"
            and not has_response
            and 1 <= rating <= 5
            and review_id
            and not store.is_blacklisted(buyer_id, buyer_username)
        ):
            tpl = (store.get(f"review_reply_{rating}") or "").strip()
            if tpl:
                rendered = _render_review_template(
                    tpl,
                    username=buyer_username or "покупатель",
                    order_id=order_id,
                    rating=rating,
                )
                try:
                    self.cardinal.api.review_response_create(review_id, rendered)
                    auto_replied = True
                    reply_text = rendered
                except Exception as exc:
                    reply_failed = True
                    log.warning("review_response_create(%s) err: %s", review_id, exc)
                    self.notify_error("features.review_reply", exc)

        if reply_failed:
            return False

        info = {
            "review_id": review_id,
            "rating": rating,
            "text": text,
            "order_id": order_id,
            "buyer_id": buyer_id,
            "buyer_username": buyer_username,
            "has_response": has_response or auto_replied,
            "raw": raw,
        }
        if store.get("notify_reviews", "1") == "1":
            tg_ui = getattr(self.cardinal, "tg_ui", None)
            if tg_ui is not None and hasattr(tg_ui, "notify_new_review"):
                try:
                    tg_ui.notify_new_review(info, auto_replied=auto_replied, reply_text=reply_text)
                except Exception as exc:
                    log.warning("notify_new_review error: %s", exc)
        return True

    # ------------------------------------------------------------------ ошибки
    def notify_error(self, source: str, exc: BaseException | str) -> None:
        store = self.cardinal.store
        if store.get("notify_errors", "1") != "1":
            return
        err_kind = type(exc).__name__ if isinstance(exc, BaseException) else str(exc)[:40]
        key = (str(source), err_kind)
        now = time.monotonic()
        with self._err_lock:
            last = self._err_last_ts.get(key)
            if last is not None and now - last < 60.0:
                return
            self._err_last_ts[key] = now
            self._err_last_ts.move_to_end(key)
            while len(self._err_last_ts) > self._err_last_ts_max:
                self._err_last_ts.popitem(last=False)

        src_esc = html.escape(redact_secrets(str(source)))
        raw_msg = f"{type(exc).__name__}: {exc}" if isinstance(exc, BaseException) else str(exc)
        msg_esc = html.escape(redact_secrets(raw_msg)[:800])
        text = f"⚠️ <b>Ошибка [{src_esc}]</b>\n<code>{msg_esc}</code>"
        try:
            self.cardinal.telegram.send_notification(text)
        except Exception as exc:
            log.debug("notify_error(%s) send_notification err: %s", source, exc)

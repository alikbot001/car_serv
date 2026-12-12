"""Клиент Starvell Seller API (https://api-seller.starvell.com).

Авторизация — заголовок ``X-Api-Key: stv_…``. Без cookie, сессии и DDoS-Guard.
Деньги в API — всегда в копейках (int), цена лота в запросах — строкой в рублях.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from email.utils import parsedate_to_datetime
import logging
import math
import os
from pathlib import Path
import random
import time
from typing import Any
from urllib.parse import quote

import requests
from requests.adapters import HTTPAdapter

BASE_URL = "https://api-seller.starvell.com"
log = logging.getLogger("starvell.api")

_RETRYABLE_POST_PATHS = frozenset({
    "/v1/orders/list",
    "/v1/chats/list",
    "/v1/messages/list",
    "/v1/reviews/list",
    "/v1/chats/read",
    "/v1/chats/send-typing",
    "/v1/chats/viewed-offer",
    "/v1/offers/bump",
})


class SellerApiError(Exception):
    """Ошибка API: HTTP-код + машиночитаемый code из тела ответа."""

    def __init__(self, status: int, code: str, message: str, retry_after: int | None = None):
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message
        self.retry_after = retry_after


def _parse_retry_after(body_val: Any = None, header_val: str | None = None) -> float | None:
    """Безопасно парсит retryAfter (из JSON или заголовка Retry-After, включая HTTP-date) в [0.5, 30.0]."""
    for raw in (body_val, header_val):
        if raw is None or isinstance(raw, bool):
            continue
        if isinstance(raw, (int, float)):
            if math.isfinite(raw) and raw > 0:
                return max(0.5, min(30.0, float(raw)))
            continue
        text = str(raw).strip()
        if not text:
            continue
        try:
            num = float(text)
            if math.isfinite(num) and num > 0:
                return max(0.5, min(30.0, num))
            continue
        except ValueError:
            pass
        try:
            dt = parsedate_to_datetime(text)
            if dt is not None:
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                delta = (dt - datetime.now(timezone.utc)).total_seconds()
                if math.isfinite(delta) and delta > 0:
                    return max(0.5, min(30.0, delta))
        except (TypeError, ValueError, OverflowError):
            continue
    return None


def _rewind_files(files: Any) -> None:
    """Перематывает seekable-потоки в files в начало перед повторной отправкой."""
    if not isinstance(files, dict):
        return
    for val in files.values():
        candidate = val
        if isinstance(val, tuple) and len(val) >= 2:
            candidate = val[1]
        if hasattr(candidate, "seek") and callable(candidate.seek):
            try:
                candidate.seek(0)
            except Exception:
                pass


def _quote_path_segment(value: str, label: str = "id") -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Некорректный {label}: {value!r}")
    return quote(value.strip(), safe="")


class SellerAPI:
    def __init__(
        self,
        api_key: str | None = None,
        base_url: str = BASE_URL,
        timeout: float = 25.0,
        session: requests.Session | None = None,
        max_retries: int = 3,
    ):
        self.api_key = (api_key or os.environ.get("STARVELL_API_KEY", "")).strip()
        if not self.api_key:
            raise RuntimeError("Не задан ключ: STARVELL_API_KEY или аргумент api_key")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        if session is not None:
            self.session = session
        else:
            self.session = requests.Session()
            adapter = HTTPAdapter(pool_connections=20, pool_maxsize=20)
            self.session.mount("https://", adapter)
            self.session.mount("http://", adapter)
        self.max_retries = max_retries

    def close(self) -> None:
        """Закрывает HTTP-сессию и освобождает пул соединений."""
        try:
            self.session.close()
        except Exception:
            pass

    def __enter__(self) -> SellerAPI:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _request_timeout(self) -> tuple[float, float] | Any:
        if isinstance(self.timeout, (int, float)) and not isinstance(self.timeout, bool):
            read_t = max(1.0, float(self.timeout))
            return (min(5.0, read_t), read_t)
        return self.timeout

    # ------------------------------------------------------------------ ядро
    def request(self, method: str, path: str, *, body=None, params=None, files=None):
        url = self.base_url + path
        headers = {"X-Api-Key": self.api_key, "Accept": "application/json"}
        if files is None and body is not None:
            headers["Content-Type"] = "application/json"

        method_upper = method.upper()
        is_retryable_transient = method_upper in ("GET", "HEAD", "OPTIONS") or path in _RETRYABLE_POST_PATHS
        req_timeout = self._request_timeout()

        for attempt in range(self.max_retries + 1):
            if attempt > 0 and files is not None:
                _rewind_files(files)
            try:
                resp = self.session.request(
                    method,
                    url,
                    json=body if files is None else None,
                    data=body if files is not None else None,
                    params=params,
                    files=files,
                    headers=headers,
                    timeout=req_timeout,
                )
            except requests.RequestException as exc:
                if is_retryable_transient and attempt < self.max_retries:
                    wait = min(30.0, 2.0 ** (attempt + 1)) + random.uniform(0.0, 0.5)
                    log.warning("%s %s: сетевая ошибка %s, повтор через %.2fs", method, path, type(exc).__name__, wait)
                    time.sleep(wait)
                    continue
                raise SellerApiError(0, "NETWORK_ERROR", str(exc)) from exc

            if resp.ok:
                if resp.status_code == 204 or not resp.content:
                    return {}
                try:
                    payload = resp.json()
                except ValueError as exc:
                    raise SellerApiError(
                        resp.status_code,
                        "INVALID_JSON",
                        f"Non-JSON response: {(resp.text or '')[:200]}",
                    ) from exc
                return payload if payload is not None else {}

            payload = None
            if resp.content:
                try:
                    payload = resp.json()
                except ValueError:
                    payload = None

            raw_err = payload.get("error") if isinstance(payload, dict) else None
            err = raw_err if isinstance(raw_err, dict) else {}
            code = str(err.get("code") or "HTTP_ERROR")
            if err.get("message"):
                message = str(err["message"])
            elif isinstance(raw_err, str) and raw_err:
                message = raw_err
            elif isinstance(payload, dict) and payload.get("message"):
                message = str(payload["message"])
            else:
                message = (resp.text or "")[:300]

            raw_retry_after = err.get("retryAfter")
            parsed_retry_after = _parse_retry_after(raw_retry_after, resp.headers.get("Retry-After"))
            retry_after_int = (
                int(raw_retry_after)
                if isinstance(raw_retry_after, int) and not isinstance(raw_retry_after, bool) and raw_retry_after >= 0
                else (int(parsed_retry_after) if parsed_retry_after is not None else None)
            )

            if resp.status_code == 429 and attempt < self.max_retries:
                base_wait = parsed_retry_after if parsed_retry_after is not None else min(30.0, 2.0 ** (attempt + 1))
                wait = base_wait + random.uniform(0.0, 0.5)
                log.warning("%s %s: 429 %s, ждём %.2fs", method, path, code, wait)
                time.sleep(wait)
                continue

            if resp.status_code in (502, 503, 504) and is_retryable_transient and attempt < self.max_retries:
                wait = min(30.0, 2.0 ** (attempt + 1)) + random.uniform(0.0, 0.5)
                log.warning("%s %s: %s %s, повтор через %.2fs", method, path, resp.status_code, code, wait)
                time.sleep(wait)
                continue

            raise SellerApiError(resp.status_code, code, message, retry_after_int)

        raise SellerApiError(429, "RATE_LIMITED", "исчерпаны повторы после 429")

    # --------------------------------------------------------------- аккаунт
    def me(self) -> dict:
        return self.request("GET", "/v1/me")

    def balance(self) -> dict:
        return self.request("GET", "/v1/balance")

    def exchange_rate(self, kind: str) -> dict:
        if kind not in ("usdt-rub-payout", "usdt-ltc-payout"):
            raise ValueError("kind: usdt-rub-payout | usdt-ltc-payout")
        return self.request("GET", f"/v1/exchange-rates/{kind}")

    # ---------------------------------------------------------------- заказы
    def orders_list(self, limit: int = 100, offset: int = 0, **filters) -> dict:
        body = {"limit": limit, "offset": offset}
        body.update({k: v for k, v in filters.items() if v is not None})
        return self.request("POST", "/v1/orders/list", body=body)

    def order(self, order_id: str) -> dict:
        oid = _quote_path_segment(order_id, "order_id")
        return self.request("GET", f"/v1/orders/{oid}")

    def mark_seller_completed(self, order_id: str) -> dict:
        return self.request("POST", "/v1/orders/mark-seller-completed", body={"orderId": order_id})

    def refund(self, order_id: str) -> dict:
        return self.request("POST", "/v1/orders/refund", body={"orderId": order_id})

    # ------------------------------------------------------------------ чаты
    def chats_list(self, limit: int = 50, offset: int = 0) -> dict:
        return self.request("POST", "/v1/chats/list", body={"limit": limit, "offset": offset})

    def messages_list(self, chat_id: str, limit: int = 50, before_id=None, after_id=None) -> dict:
        body = {"chatId": chat_id, "limit": limit}
        if before_id:
            body["beforeId"] = before_id
        if after_id:
            body["afterId"] = after_id
        return self.request("POST", "/v1/messages/list", body=body)

    def send_message(self, chat_id: str, content: str, reply_to=None, buttons=None) -> dict:
        body = {"chatId": chat_id, "content": content}
        if reply_to:
            body["replyToMessageId"] = reply_to
        if buttons:
            body["buttons"] = buttons
        return self.request("POST", "/v1/messages/send", body=body)

    def send_image(self, chat_id: str, path: str, reply_to=None) -> dict:
        raw_bytes = Path(path).read_bytes()
        filename = os.path.basename(str(path)) or "image.jpg"
        files = {"file": (filename, raw_bytes)}
        params = {"chatId": chat_id}
        if reply_to:
            params["replyToMessageId"] = reply_to
        return self.request("POST", "/v1/messages/send-with-image", params=params, files=files)

    def send_typing(self, chat_id: str, is_typing: bool = True) -> dict:
        return self.request("POST", "/v1/chats/send-typing", body={"chatId": chat_id, "isTyping": is_typing})

    def read_chat(self, chat_id: str) -> dict:
        return self.request("POST", "/v1/chats/read", body={"chatId": chat_id})

    def viewed_offer(self, buyer_public_id: str) -> dict:
        return self.request("POST", "/v1/chats/viewed-offer", body={"buyerPublicId": buyer_public_id})

    # ------------------------------------------------------------------ лоты
    def offer_partial_update(self, offer_id: str, *, allow_none: bool = False, **fields) -> dict:
        body: dict[str, Any] = {"offerId": offer_id}
        if allow_none:
            body.update(fields)
        else:
            body.update({k: v for k, v in fields.items() if v is not None})
        return self.request("POST", "/v1/offers/partial-update", body=body)

    def offer_update(self, payload: dict) -> dict:
        return self.request("POST", "/v1/offers/update", body=payload)

    def bump(self, game_id: int, category_ids: list[int]) -> dict:
        return self.request("POST", "/v1/offers/bump", body={"gameId": game_id, "categoryIds": category_ids})

    # --------------------------------------------------------------- отзывы
    def reviews_list(self, limit: int = 30, offset: int = 0, **filters) -> dict:
        body = {"limit": limit, "offset": offset}
        body.update({k: v for k, v in filters.items() if v is not None})
        return self.request("POST", "/v1/reviews/list", body=body)

    def review_by_order(self, order_id: str) -> dict:
        oid = _quote_path_segment(order_id, "order_id")
        return self.request("GET", f"/v1/reviews/by-order/{oid}")

    def review_response_create(self, review_id: str, content: str) -> dict:
        return self.request("POST", "/v1/review-responses/create", body={"reviewId": review_id, "content": content})

    def review_response_update(self, response_id: str, content: str) -> dict:
        return self.request("POST", "/v1/review-responses/update",
                            body={"reviewResponseId": response_id, "content": content})

    def review_response_delete(self, response_id: str) -> dict:
        return self.request("POST", "/v1/review-responses/delete", body={"reviewResponseId": response_id})


# ------------------------------------------------------------------ утилиты
def _to_finite_decimal(value: float | int | str | Decimal) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"Некорректная денежная сумма: {value!r}")
    if isinstance(value, Decimal):
        d = value
    else:
        raw = str(value).replace(",", ".").strip()
        try:
            d = Decimal(raw)
        except InvalidOperation as exc:
            raise ValueError(f"Некорректная денежная сумма: {value!r}") from exc
    if not d.is_finite():
        raise ValueError(f"Денежная сумма должна быть конечным числом: {value!r}")
    return d


def kopeks_to_rub(value: int | None) -> float:
    return round((value or 0) / 100.0, 2)


def rub_to_kopeks(value: float | int | str | Decimal) -> int:
    d = _to_finite_decimal(value)
    return int((d * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def rub_str(value: float | int | str | Decimal) -> str:
    """Цена строкой для offers/*: до 5 знаков после точки, без хвостовых нулей."""
    d = _to_finite_decimal(value)
    q = d.quantize(Decimal("0.00001"), rounding=ROUND_HALF_UP)
    text = format(q, "f").rstrip("0").rstrip(".")
    if not text or text == "-0":
        return "0"
    return text

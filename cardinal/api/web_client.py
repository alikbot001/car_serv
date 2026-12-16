"""Веб-клиент Starvell (куки session/sid из .env): создание/удаление лотов, каталог категорий, мои лоты."""
from __future__ import annotations

from collections import OrderedDict
import copy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from email.utils import parsedate_to_datetime
import io
import ipaddress
import json
import logging
import math
import os
import random
import re
import socket
import threading
import time
from typing import Any, Callable
from urllib.parse import urljoin, urlparse

import requests
from requests.adapters import HTTPAdapter

from cardinal.api.seller_api import kopeks_to_rub
from cardinal.core.errors import StarvellErrorCode, TranslatedStarvellError, translate_starvell_error

BASE_URL = "https://starvell.com"
API_URL = "https://starvell.com/api"
UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
NEXT_DATA_RE = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)

CATEGORY_CACHE_TTL = 1800.0
CATEGORY_NOT_FOUND_TTL = 300.0
GAMES_CACHE_TTL = 1800.0
DETAILED_OFFERS_CACHE_TTL = 30.0
ME_CACHE_TTL = 120.0
OFFER_CACHE_TTL = 180.0
MY_OFFERS_CACHE_TTL = 20.0
WALLET_HOLDS_CACHE_TTL = 30.0

BRIEF_DESCRIPTION_MAX = 100
DESCRIPTION_MAX = 2500
POST_PAYMENT_MAX = 800
GOODS_INSTRUCTION_MAX = 1000
IMAGE_MAX_BYTES = 5 * 1024 * 1024
CHAT_IMAGE_MAX_BYTES = 10 * 1024 * 1024
AVATAR_MAX_DIMENSION = 8192
AVATAR_MAX_PIXELS = 25_000_000

log = logging.getLogger("starvell.web")

_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_GIF_MAGIC = (b"GIF87a", b"GIF89a")
_AVATAR_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
AVATAR_CDN_URL_TEMPLATE = "https://cdn.starvell.com/avatars/{uuid}.jpg"
_AVATAR_ALLOWED_EXACT_HOSTS = frozenset({
    "starvell.com",
    "cdn.starvell.com",
})
_AVATAR_ALLOWED_HOST_SUFFIXES = (
    ".starvell.com",
    ".selstorage.ru",
    ".yandexcloud.net",
    ".amazonaws.com",
    ".cloudflarestorage.com",
    ".cloudfront.net",
    ".googleusercontent.com",
    ".gravatar.com",
)
_AVATAR_SOURCE_KEYS = (
    "avatar",
    "avatarUrl",
    "avatar_url",
    "image",
    "imageUrl",
    "photo",
    "photoUrl",
)
_AVATAR_DICT_KEYS = (
    "url",
    "src",
    "original",
    "large",
    "medium",
    "path",
    "id",
)

_PRICE_DECIMALS_LOCK = threading.RLock()
CATEGORY_PRICE_MAX_DECIMALS: dict[int, int] = {182: 1}
_PRICE_DECIMALS_ERR_RE = re.compile(
    r"не более\s+(\d+)\s+цифр\w*\s+после\s+запятой",
    re.IGNORECASE,
)
_CATEGORY_PRECISION_KEYS = (
    "priceDecimalPlaces",
    "decimalPlaces",
    "pricePrecision",
    "maxDecimalPlaces",
    "priceScale",
)
_CATEGORY_AUTO_DELIVERY_KEYS = (
    "autoDelivery",
    "isAutoDeliveryEnabled",
    "allowAutoDelivery",
)
_CATEGORY_INSTANT_DELIVERY_KEYS = (
    "instantDelivery",
    "isInstantDeliveryEnabled",
    "allowInstantDelivery",
)

_DELIVERY_UNIT_MAP = {
    "м": "MINUTES",
    "мин": "MINUTES",
    "минут": "MINUTES",
    "минута": "MINUTES",
    "минуты": "MINUTES",
    "m": "MINUTES",
    "min": "MINUTES",
    "minute": "MINUTES",
    "minutes": "MINUTES",
    "ч": "HOURS",
    "час": "HOURS",
    "часа": "HOURS",
    "часов": "HOURS",
    "h": "HOURS",
    "hr": "HOURS",
    "hour": "HOURS",
    "hours": "HOURS",
    "д": "DAYS",
    "дн": "DAYS",
    "день": "DAYS",
    "дня": "DAYS",
    "дней": "DAYS",
    "d": "DAYS",
    "day": "DAYS",
    "days": "DAYS",
}
_DELIVERY_UNIT_MINUTES = {
    "MINUTES": 1,
    "HOURS": 60,
    "DAYS": 1440,
}

_PUBLIC_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")

_WORD_RE = re.compile(r"[a-zа-яё0-9]+", re.IGNORECASE)

_WB_L = r"(?<![A-Za-zА-Яа-яЁё0-9])"
_WB_R = r"(?![A-Za-zА-Яа-яЁё0-9])"

_MARKETPLACE_NAME_RE = re.compile(
    rf"{_WB_L}(?:funpay|фанп[еэ]й){_WB_R}",
    re.IGNORECASE,
)
_MARKETPLACE_PHRASE_RE = re.compile(
    rf"{_WB_L}(на|через|с)\s+(?:FP|ФП){_WB_R}",
    re.IGNORECASE,
)
_EXTERNAL_URL_RE = re.compile(
    r"(?:https?://(?!(?:www\.)?starvell\.com(?:/|\?|\#|\s|$))\S+"
    r"|www\.(?!starvell\.com(?:/|\?|\#|\s|$))\S+"
    r"|(?<![A-Za-zА-Яа-яЁё0-9_.])(?:t\.me|telegram\.me|vk\.com|wa\.me)/\S+)",
    re.IGNORECASE,
)
_HANDLE_RE = re.compile(r"(?<![A-Za-z0-9_.-])@[A-Za-z0-9_]{3,}")
_FORBIDDEN_PLATFORMS_RE = re.compile(
    rf"{_WB_L}(?:"
    r"playerok|плеерок|"
    r"plati(?:\.ru|\.market)?|плати(?:\.(?:ру|маркет)|\s+ру)|"
    r"ggsel|ггсел|"
    r"lolz(?:team|guru)?|лолз(?:тим)?|lzt|"
    r"avito|авито|юла|"
    r"kwork|кворк|"
    r"wmcentre|digiseller|g2g|eldorado|odealo|"
    r"kupikod|купикод|"
    r"whatsapp|вотсап|ватсап|"
    r"viber|вайбер|"
    r"skype|скайп|"
    r"vk(?:\.com)?|вконтакте|"
    r"instagram|инстаграм|"
    r"icq"
    rf"){_WB_R}",
    re.IGNORECASE,
)
_EMPTY_BRACKETS_RE = re.compile(r"\(\s*\)|\[\s*\]")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")
_TRAILING_SPACE_RE = re.compile(r"[ \t]+\n")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")


def sanitize_starvell_text(text: str) -> str:
    """Очищает текст лота от упоминаний сторонних площадок, ссылок и @контактов для Starvell."""
    if not isinstance(text, str) or not text:
        return ""
    s = _MARKETPLACE_NAME_RE.sub("Starvell", text)
    s = _MARKETPLACE_PHRASE_RE.sub(r"\1 Starvell", s)
    s = _EXTERNAL_URL_RE.sub("", s)
    s = _HANDLE_RE.sub("", s)
    s = _FORBIDDEN_PLATFORMS_RE.sub("", s)
    s = _EMPTY_BRACKETS_RE.sub("", s)
    s = _MULTI_SPACE_RE.sub(" ", s)
    s = _TRAILING_SPACE_RE.sub("\n", s)
    s = _MULTI_NEWLINE_RE.sub("\n\n", s)
    return s.strip()


def _sanitize_recursive(value: Any) -> Any:
    if isinstance(value, str):
        return sanitize_starvell_text(value)
    if isinstance(value, dict):
        return {k: _sanitize_recursive(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_recursive(v) for v in value]
    return value


def _match_hint_score(name: str, hints: list[str]) -> int:
    name_l = name.strip().lower()
    if not name_l:
        return 0
    name_words = set(_WORD_RE.findall(name_l))
    best = 0
    for raw_hint in hints:
        h = str(raw_hint or "").strip().lower()
        if not h:
            continue
        if name_l == h:
            score = 1000
        elif name_l in h or h in name_l:
            score = 100 + min(len(name_l), len(h))
        else:
            overlap = name_words & set(_WORD_RE.findall(h))
            score = 10 * len(overlap) if overlap else 0
        if score > best:
            best = score
    return best


class StarvellWebError(RuntimeError):
    def __init__(
        self,
        message: str,
        status: int | None = None,
        payload: Any = None,
        *,
        http_status: int | None = None,
        code: StarvellErrorCode | None = None,
        user_message: str | None = None,
        translated: TranslatedStarvellError | None = None,
    ):
        super().__init__(message)
        resolved_status: int | None = None
        if isinstance(http_status, int) and not isinstance(http_status, bool):
            resolved_status = http_status
        elif isinstance(status, int) and not isinstance(status, bool):
            resolved_status = status
        self.status = status if status is not None else resolved_status
        self.http_status = resolved_status
        self.payload = payload
        if translated is None:
            auto = translate_starvell_error(self)
            if code is not None or user_message is not None:
                translated = TranslatedStarvellError(
                    code=code if code is not None else auto.code,
                    user_message=user_message if user_message is not None else auto.user_message,
                    recovery_hint=auto.recovery_hint,
                    retryable=auto.retryable,
                    http_status=resolved_status if resolved_status is not None else auto.http_status,
                    meta=dict(auto.meta),
                )
            else:
                translated = auto
        self.translated: TranslatedStarvellError = translated
        self.code: StarvellErrorCode = translated.code
        self.user_message: str = translated.user_message
        if self.http_status is None and translated.http_status is not None:
            self.http_status = translated.http_status
            if self.status is None:
                self.status = translated.http_status


def _validate_public_id(public_id: Any) -> str:
    if not isinstance(public_id, str):
        raise StarvellWebError(f"Некорректный public_id лота: {public_id!r}")
    pid = public_id.strip()
    if not pid or not _PUBLIC_ID_RE.match(pid):
        raise StarvellWebError(f"Некорректный public_id лота: {public_id!r}")
    return pid


def _parse_retry_after_header(retry_after: str | None) -> float | None:
    if retry_after is None:
        return None
    text = str(retry_after).strip()
    if not text:
        return None
    try:
        parsed = float(text)
        if math.isfinite(parsed) and parsed >= 0:
            return min(30.0, parsed)
        return None
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(text)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            delta = (dt - datetime.now(timezone.utc)).total_seconds()
            if math.isfinite(delta) and delta >= 0:
                return min(30.0, delta)
    except (TypeError, ValueError, OverflowError):
        return None
    return None


def _extract_error_message(data: Any) -> str:
    if isinstance(data, dict):
        if data.get("message"):
            return str(data["message"])
        err = data.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
        if isinstance(err, str) and err:
            return err
        if data.get("detail"):
            return str(data["detail"])
    return str(data)[:300]


def _parse_iso_ts_float(value: Any) -> float | None:
    """Парсит ISO-8601 UTC строку (включая суффикс 'Z') в epoch seconds (float); None при ошибке."""
    if not value or not isinstance(value, str):
        return None
    s = value.strip()
    if not s:
        return None
    try:
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        ts = float(dt.timestamp())
        return ts if math.isfinite(ts) else None
    except Exception:
        return None


def parse_wallet_holds(
    page_props: dict[str, Any],
    *,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Извлекает и сортирует активные удержания (hold) из props.pageProps страницы /wallet."""
    if not isinstance(page_props, dict):
        raise StarvellWebError(
            "Некорректный формат pageProps на /wallet",
            status=200,
            code=StarvellErrorCode.TRANSIENT,
        )

    raw_tx = page_props.get("transactions")
    if isinstance(raw_tx, dict):
        raw_items = raw_tx.get("items")
    elif isinstance(raw_tx, list):
        raw_items = raw_tx
    else:
        raise StarvellWebError(
            "Некорректный формат поля transactions на /wallet",
            status=200,
            code=StarvellErrorCode.TRANSIENT,
        )

    if raw_items is None:
        raw_items = []
    elif not isinstance(raw_items, list):
        raise StarvellWebError(
            "Некорректный формат списка транзакций на /wallet",
            status=200,
            code=StarvellErrorCode.TRANSIENT,
        )

    local_wall_ts = time.time()
    server_now_ts: float | None = None
    if now_ts is not None:
        server_now_ts = float(now_ts)
    else:
        raw_srv = page_props.get("serverTimeNow")
        if isinstance(raw_srv, (int, float)) and not isinstance(raw_srv, bool):
            fval = float(raw_srv)
            if math.isfinite(fval) and fval > 0:
                if fval > 1e11:
                    server_now_ts = fval / 1000.0
                elif fval > 1e9:
                    server_now_ts = fval
        if server_now_ts is None:
            server_now_ts = local_wall_ts

    clock_offset_sec = server_now_ts - local_wall_ts

    items: list[dict[str, Any]] = []
    for tx in raw_items:
        if not isinstance(tx, dict):
            continue
        if str(tx.get("direction") or "").upper() != "INCOME":
            continue
        if str(tx.get("status") or "").upper() != "COMPLETED":
            continue
        release_ts = _parse_iso_ts_float(tx.get("fundsReleaseAt"))
        if release_ts is None or release_ts <= server_now_ts:
            continue
        raw_amount = tx.get("amount")
        if raw_amount is None or isinstance(raw_amount, bool):
            continue
        if isinstance(raw_amount, float) and not math.isfinite(raw_amount):
            continue
        try:
            amount_kopeks = int(raw_amount)
        except (TypeError, ValueError, OverflowError):
            continue
        if amount_kopeks <= 0:
            continue

        items.append({
            "id": str(tx.get("id") or "").strip(),
            "order_short_id": str(tx.get("orderShortId") or "").strip(),
            "amount_kopeks": amount_kopeks,
            "amount_rub": kopeks_to_rub(amount_kopeks),
            "release_at": str(tx.get("fundsReleaseAt") or "").strip(),
            "release_ts": release_ts,
            "remaining_sec": max(0, int(release_ts - server_now_ts)),
            "type": str(tx.get("type") or "").strip(),
            "created_at": str(tx.get("createdAt") or "").strip(),
        })

    items.sort(key=lambda it: (it["release_ts"], it["id"]))
    total_kopeks = sum(it["amount_kopeks"] for it in items)
    return {
        "available": True,
        "source": "web_wallet",
        "server_now_ts": server_now_ts,
        "clock_offset_sec": clock_offset_sec,
        "items": items,
        "count": len(items),
        "total_kopeks": total_kopeks,
        "total_rub": kopeks_to_rub(total_kopeks),
        "next_release_ts": items[0]["release_ts"] if items else None,
        "next_release_kopeks": items[0]["amount_kopeks"] if items else 0,
        "fetched_at": time.monotonic(),
        "error": "",
    }


def _is_login_redirect_url(url: str) -> bool:
    if not url:
        return False
    try:
        path = (urlparse(str(url)).path or "").lower()
    except Exception:
        path = str(url).lower()
    return path == "/login" or path.startswith("/login/") or path == "/auth" or path.startswith("/auth/")


def _coerce_int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _normalize_numeric_attributes(items: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if not items:
        return []
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        fid = item.get("id")
        if fid is None or not str(fid).strip():
            continue
        if "numericValue" in item:
            val = item["numericValue"]
        elif "value" in item:
            val = item["value"]
        else:
            continue
        if val is None:
            continue
        out.append({"id": str(fid), "numericValue": val})
    return out


def offer_url(public_id: str) -> str:
    """Возвращает прямую ссылку на лот Starvell."""
    pid = str(public_id or "").strip()
    return f"{BASE_URL}/offers/{pid}"


def _parse_decimal_price(value: Any, *, default: Decimal | None = None) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if value is None or isinstance(value, bool):
        if default is not None:
            return default
        raise StarvellWebError(f"Некорректная цена: {value!r}")
    raw = str(value).replace(",", ".").strip()
    if not raw:
        if default is not None:
            return default
        raise StarvellWebError("Пустая цена")
    try:
        return Decimal(raw)
    except InvalidOperation as exc:
        if default is not None:
            return default
        raise StarvellWebError(f"Некорректная цена: {value!r}") from exc


def _fmt_clean_decimal(val: Decimal) -> str:
    s = format(val, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def category_supports_auto_delivery(
    category: dict[str, Any] | None,
    *,
    default_when_absent: bool = False,
) -> bool:
    if isinstance(category, dict):
        for key in _CATEGORY_AUTO_DELIVERY_KEYS:
            if key in category and category[key] is not None:
                return bool(category[key])
    return bool(default_when_absent)


def category_supports_instant_delivery(
    category: dict[str, Any] | None,
    *,
    default_when_absent: bool = False,
) -> bool:
    if isinstance(category, dict):
        for key in _CATEGORY_INSTANT_DELIVERY_KEYS:
            if key in category and category[key] is not None:
                return bool(category[key])
    return bool(default_when_absent)


def _decimals_from_category(category: dict[str, Any] | None) -> int | None:
    if not isinstance(category, dict):
        return None
    for key in _CATEGORY_PRECISION_KEYS:
        val = category.get(key)
        if val is not None and not isinstance(val, bool):
            try:
                parsed = int(val)
                if parsed >= 0:
                    return parsed
            except (TypeError, ValueError):
                pass
    step = category.get("priceStep")
    if step is not None and not isinstance(step, bool):
        try:
            d_step = Decimal(str(step).replace(",", ".").strip()).normalize()
            if d_step > Decimal("0"):
                exp = d_step.as_tuple().exponent
                if isinstance(exp, int):
                    return max(0, -exp)
        except (InvalidOperation, ValueError):
            pass
    return None


def normalize_price_for_category(
    price: Any,
    category: dict[str, Any] | None = None,
    *,
    category_id: int | None = None,
    max_decimals: int | None = None,
) -> str:
    """Нормализует цену под точность категории Starvell через Decimal + ROUND_CEILING."""
    d = _parse_decimal_price(price)
    if not d.is_finite() or d <= Decimal("0"):
        raise StarvellWebError(f"Цена должна быть положительным конечным числом: {price!r}")
    if max_decimals is not None:
        decimals = max(0, int(max_decimals))
    else:
        cat_dec = _decimals_from_category(category)
        if cat_dec is not None:
            decimals = cat_dec
        else:
            cid: int | None = None
            if category_id is not None:
                try:
                    cid = int(category_id)
                except (TypeError, ValueError):
                    cid = None
            elif isinstance(category, dict) and category.get("id") is not None:
                try:
                    cid = int(category["id"])
                except (TypeError, ValueError):
                    cid = None
            if cid is not None:
                with _PRICE_DECIMALS_LOCK:
                    decimals = CATEGORY_PRICE_MAX_DECIMALS.get(cid, 2)
            else:
                decimals = 2

    quantum = Decimal("1") if decimals <= 0 else Decimal(1).scaleb(-decimals)
    q = d.quantize(quantum, rounding=ROUND_CEILING)
    min_floor = quantum
    if isinstance(category, dict) and category.get("minPrice") is not None:
        try:
            cat_min = _parse_decimal_price(category.get("minPrice"))
            if cat_min.is_finite() and cat_min > Decimal("0"):
                min_floor = max(min_floor, cat_min.quantize(quantum, rounding=ROUND_CEILING))
        except StarvellWebError:
            pass
    if q < min_floor:
        q = min_floor
    return _fmt_clean_decimal(q)


def _extract_price_decimals_limit(exc: StarvellWebError) -> int | None:
    if exc.status not in (400, 422):
        return None
    translated_meta = getattr(getattr(exc, "translated", None), "meta", None)
    if isinstance(translated_meta, dict) and "max_decimals" in translated_meta:
        try:
            return max(0, int(translated_meta["max_decimals"]))
        except (TypeError, ValueError):
            pass
    texts: list[str] = [str(exc)]
    payload = exc.payload
    if isinstance(payload, dict):
        for k in ("message", "error", "detail"):
            v = payload.get(k)
            if isinstance(v, str):
                texts.append(v)
            elif isinstance(v, dict) and isinstance(v.get("message"), str):
                texts.append(v["message"])
            elif isinstance(v, list):
                texts.extend(str(item) for item in v)
    elif isinstance(payload, str):
        texts.append(payload)
    for txt in texts:
        m = _PRICE_DECIMALS_ERR_RE.search(txt)
        if m:
            try:
                return max(0, int(m.group(1)))
            except ValueError:
                return None
    return None


def _normalize_delivery_time(dt: dict[str, Any] | None) -> dict[str, Any] | None:
    if dt is None:
        return None
    if not isinstance(dt, dict):
        raise StarvellWebError("deliveryTime должен быть словарём")
    if not dt:
        return None
    raw_from = dt.get("from")
    raw_to = dt.get("to")
    if raw_from is None or raw_to is None:
        raise StarvellWebError("deliveryTime должен содержать поля 'from' и 'to'")

    fallback_unit = dt.get("unit")

    def _parse_bound(raw_bound: Any, label: str) -> tuple[int, str]:
        if isinstance(raw_bound, dict):
            raw_val = raw_bound.get("value")
            if raw_val is None or isinstance(raw_val, (bool, float)):
                raise StarvellWebError(
                    f"deliveryTime '{label}.value' должен быть целым числом"
                )
            raw_unit_val = raw_bound["unit"] if "unit" in raw_bound else fallback_unit
        else:
            if isinstance(raw_bound, (bool, float)):
                raise StarvellWebError(
                    f"deliveryTime '{label}' должен быть целым числом"
                )
            raw_val = raw_bound
            raw_unit_val = fallback_unit
        try:
            val = int(raw_val)
        except (TypeError, ValueError) as exc:
            raise StarvellWebError(
                "deliveryTime 'from' и 'to' должны быть целыми числами"
            ) from exc
        if val < 0:
            raise StarvellWebError("deliveryTime требует value >= 0")
        if raw_unit_val is None:
            norm_unit = "MINUTES"
        else:
            norm_unit = _DELIVERY_UNIT_MAP.get(str(raw_unit_val).strip().lower())
            if not norm_unit:
                raise StarvellWebError(
                    f"Неизвестная единица deliveryTime: {raw_unit_val!r}"
                )
        return val, norm_unit

    val_from, unit_from = _parse_bound(raw_from, "from")
    val_to, unit_to = _parse_bound(raw_to, "to")
    if val_to * _DELIVERY_UNIT_MINUTES[unit_to] < val_from * _DELIVERY_UNIT_MINUTES[unit_from]:
        raise StarvellWebError("deliveryTime требует to >= from")
    return {
        "from": {"value": val_from, "unit": unit_from},
        "to": {"value": val_to, "unit": unit_to},
    }


def _collect_category_filters(
    category: dict[str, Any],
    sub_category_id: int | None = None,
    key: str = "filters",
) -> list[dict[str, Any]]:
    raw_list = list(category.get(key) or [])
    if sub_category_id is not None:
        target = str(sub_category_id)
        for sc in category.get("subCategories") or []:
            if str(sc.get("id")) == target:
                raw_list.extend(sc.get(key) or [])
                break
    deduped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        fid = str(item.get("id") or "")
        if not fid or fid in seen:
            continue
        seen.add(fid)
        deduped.append(item)
    return deduped




def resolve_avatar_url(raw_avatar: Any) -> str:
    """Преобразует UUID, относительный путь, dict или HTTPS URL аватара в полный URL."""
    if raw_avatar is None:
        return ""
    if isinstance(raw_avatar, dict):
        for key in _AVATAR_DICT_KEYS:
            val = raw_avatar.get(key)
            if val:
                resolved = resolve_avatar_url(val)
                if resolved:
                    return resolved
        return ""
    if not isinstance(raw_avatar, str):
        return ""
    raw = raw_avatar.strip()
    if not raw:
        return ""
    low = raw.lower()
    if low.startswith("https://"):
        return raw
    if low.startswith("http://"):
        try:
            parsed = urlparse(raw)
            host = (parsed.hostname or "").strip().lower().rstrip(".")
            if host and _is_starvell_host(host):
                return "https://" + raw[len("http://"):]
        except Exception:
            pass
        return raw
    if _AVATAR_UUID_RE.match(raw):
        return AVATAR_CDN_URL_TEMPLATE.format(uuid=raw)
    if raw.startswith("//"):
        return "https:" + raw
    return urljoin(BASE_URL + "/", raw)


def extract_avatar_url(*sources: dict[str, Any] | None) -> str:
    """Извлекает и нормализует URL аватара из одного или нескольких dict (StarvellWeb.me / SellerAPI.me)."""
    for src in sources:
        if not isinstance(src, dict):
            continue
        for key in _AVATAR_SOURCE_KEYS:
            val = src.get(key)
            if val:
                url = resolve_avatar_url(val)
                if url:
                    return url
    return ""


def _is_starvell_host(host: str) -> bool:
    h = host.strip().lower().rstrip(".")
    return h == "starvell.com" or h.endswith(".starvell.com")


def is_allowed_avatar_url(url: str) -> bool:
    """Проверяет URL аватара против SSRF: HTTPS, стандартный порт, allowlist хостов, запрет IP/localhost."""
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parsed = urlparse(url.strip())
        port = parsed.port
    except Exception:
        return False
    scheme = (parsed.scheme or "").lower()
    if scheme != "https":
        return False
    if port not in (None, 443):
        return False
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host or host == "localhost" or host.endswith(".localhost"):
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    if host in _AVATAR_ALLOWED_EXACT_HOSTS:
        return True
    return any(host.endswith(suffix) for suffix in _AVATAR_ALLOWED_HOST_SUFFIXES)


def _has_image_magic(raw: bytes) -> bool:
    if not raw:
        return False
    if raw.startswith(_JPEG_MAGIC) or raw.startswith(_PNG_MAGIC) or raw.startswith(_GIF_MAGIC):
        return True
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return True
    return False


def normalize_avatar_bytes(raw_bytes: bytes, content_type: str = "") -> bytes | None:
    """Проверяет и нормализует байты аватара в RGB <= 1024x1024 JPEG/PNG для Telegram."""
    if not raw_bytes or len(raw_bytes) > IMAGE_MAX_BYTES:
        return None
    ct = str(content_type or "").split(";", 1)[0].strip().lower()
    if not (ct.startswith("image/") or _has_image_magic(raw_bytes)):
        return None
    try:
        from PIL import Image
    except ImportError:
        if raw_bytes.startswith(_JPEG_MAGIC) or raw_bytes.startswith(_PNG_MAGIC):
            return raw_bytes
        return None
    try:
        with Image.open(io.BytesIO(raw_bytes)) as probe:
            w, h = probe.width, probe.height
            if (
                w <= 0
                or h <= 0
                or w > AVATAR_MAX_DIMENSION
                or h > AVATAR_MAX_DIMENSION
                or (w * h) > AVATAR_MAX_PIXELS
            ):
                return None
            probe.verify()
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img.load()
            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                rgba = img.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (15, 23, 42))
                bg.paste(rgba, mask=rgba.split()[3])
                out_img = bg
            elif img.mode != "RGB":
                out_img = img.convert("RGB")
            else:
                out_img = img.copy()
            out_img.thumbnail((1024, 1024))
            buf = io.BytesIO()
            out_img.save(buf, format="JPEG", quality=90)
            data = buf.getvalue()
            return data if data and len(data) <= IMAGE_MAX_BYTES else None
    except Exception as exc:
        log.debug("normalize_avatar_bytes error: %s", exc)
        return None


def fetch_avatar_image(
    url: str,
    *,
    session: requests.Session | None = None,
    timeout: tuple[float, float] = (5.0, 10.0),
    max_bytes: int = IMAGE_MAX_BYTES,
    max_redirects: int = 3,
) -> bytes | None:
    """Безопасно скачивает и нормализует аватар с проверкой SSRF, лимитом 5 МБ и таймаутами."""
    cur_url = resolve_avatar_url(url)
    if not is_allowed_avatar_url(cur_url):
        log.debug("avatar URL rejected by SSRF allowlist: %r", cur_url[:160])
        return None

    own_session: requests.Session | None = None
    try:
        for _ in range(max_redirects + 1):
            parsed = urlparse(cur_url)
            host = (parsed.hostname or "").strip().lower().rstrip(".")
            if session is not None and (parsed.scheme or "").lower() == "https" and _is_starvell_host(host):
                http_client = session
            else:
                if own_session is None:
                    own_session = requests.Session()
                    own_session.headers.update({"User-Agent": UA, "Accept": "image/*,*/*;q=0.8"})
                http_client = own_session

            resp = http_client.get(
                cur_url,
                timeout=timeout,
                stream=True,
                allow_redirects=False,
            )
            try:
                status = int(getattr(resp, "status_code", 0) or 0)
                headers = getattr(resp, "headers", None) or {}
                if status in (301, 302, 303, 307, 308):
                    loc = headers.get("Location") or headers.get("location")
                    if not loc:
                        return None
                    next_url = urljoin(cur_url, str(loc).strip())
                    if not is_allowed_avatar_url(next_url):
                        log.debug("avatar redirect rejected by SSRF allowlist: %r", next_url[:160])
                        return None
                    cur_url = next_url
                    continue
                if status != 200:
                    return None

                cl_raw = headers.get("Content-Length") or headers.get("content-length")
                if cl_raw is not None:
                    try:
                        if int(str(cl_raw).strip()) > max_bytes:
                            return None
                    except ValueError:
                        pass

                chunks: list[bytes] = []
                total = 0
                iter_fn = getattr(resp, "iter_content", None)
                if callable(iter_fn):
                    for chunk in iter_fn(chunk_size=65536):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_bytes:
                            return None
                        chunks.append(chunk)
                    raw_bytes = b"".join(chunks)
                else:
                    raw_bytes = bytes(getattr(resp, "content", b"") or b"")
                    if len(raw_bytes) > max_bytes:
                        return None

                ct = str(headers.get("Content-Type") or headers.get("content-type") or "")
                return normalize_avatar_bytes(raw_bytes, content_type=ct)
            finally:
                close_fn = getattr(resp, "close", None)
                if callable(close_fn):
                    try:
                        close_fn()
                    except Exception:
                        pass
        return None
    except Exception as exc:
        log.debug("fetch_avatar_image error: %s", exc)
        return None
    finally:
        if own_session is not None:
            try:
                own_session.close()
            except Exception:
                pass



def _is_globally_routable_ip(ip_str: str) -> bool:
    try:
        clean = str(ip_str or "").split("%", 1)[0].strip()
        if not clean:
            return False
        addr = ipaddress.ip_address(clean)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        return bool(
            addr.is_global
            and not addr.is_private
            and not addr.is_loopback
            and not addr.is_link_local
            and not addr.is_multicast
            and not addr.is_reserved
            and not addr.is_unspecified
        )
    except ValueError:
        return False


def _resolve_and_verify_host_ips(host: str, port: int = 443) -> bool:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            return False
        if not _is_globally_routable_ip(str(sockaddr[0])):
            return False
    return True


def is_allowed_chat_image_url(url: str) -> bool:
    """Проверяет URL изображения чата против SSRF: HTTPS, порт 443, без логина/пароля, allowlist, без IP/localhost."""
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parsed = urlparse(url.strip())
        port = parsed.port
    except Exception:
        return False
    if (parsed.scheme or "").lower() != "https":
        return False
    if port not in (None, 443):
        return False
    if parsed.username is not None or parsed.password is not None or "@" in (parsed.netloc or ""):
        return False
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host or host == "localhost" or host.endswith(".localhost"):
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    if host in _AVATAR_ALLOWED_EXACT_HOSTS:
        return True
    return any(host.endswith(suffix) for suffix in _AVATAR_ALLOWED_HOST_SUFFIXES)


def _detect_chat_image_magic(raw: bytes) -> tuple[str, str] | None:
    if not raw:
        return None
    if raw.startswith(_JPEG_MAGIC):
        return ("image/jpeg", "jpg")
    if raw.startswith(_PNG_MAGIC):
        return ("image/png", "png")
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return ("image/webp", "webp")
    if raw.startswith(_GIF_MAGIC):
        return ("image/gif", "gif")
    return None


def fetch_chat_image(
    url: str,
    *,
    session: requests.Session | None = None,
    timeout: tuple[float, float] = (5.0, 12.0),
    max_bytes: int = CHAT_IMAGE_MAX_BYTES,
    max_redirects: int = 3,
) -> tuple[bytes, str, str] | None:
    """Безопасно загружает изображение чата в память с SSRF/DNS-проверкой на каждом редиректе и magic-byte валидацией."""
    cur_url = str(url or "").strip()
    if not is_allowed_chat_image_url(cur_url):
        log.debug("chat image URL rejected by SSRF allowlist: %r", cur_url[:160])
        return None

    own_session: requests.Session | None = None
    try:
        for _ in range(max(0, int(max_redirects)) + 1):
            if not is_allowed_chat_image_url(cur_url):
                log.debug("chat image URL rejected on hop: %r", cur_url[:160])
                return None
            parsed = urlparse(cur_url)
            host = (parsed.hostname or "").strip().lower().rstrip(".")
            if not _resolve_and_verify_host_ips(host, 443):
                log.debug("chat image DNS rejected (non-global IP): %r", host)
                return None

            if session is not None and _is_starvell_host(host):
                http_client = session
            else:
                if own_session is None:
                    own_session = requests.Session()
                    own_session.headers.update({"User-Agent": UA, "Accept": "image/*,*/*;q=0.8"})
                http_client = own_session

            resp = http_client.get(
                cur_url,
                timeout=timeout,
                stream=True,
                allow_redirects=False,
            )
            try:
                status = int(getattr(resp, "status_code", 0) or 0)
                headers = getattr(resp, "headers", None) or {}
                if status in (301, 302, 303, 307, 308):
                    loc = headers.get("Location") or headers.get("location")
                    if not loc:
                        return None
                    next_url = urljoin(cur_url, str(loc).strip())
                    if not is_allowed_chat_image_url(next_url):
                        log.debug("chat image redirect rejected by SSRF allowlist: %r", next_url[:160])
                        return None
                    cur_url = next_url
                    continue
                if status != 200:
                    return None

                cl_raw = headers.get("Content-Length") or headers.get("content-length")
                if cl_raw is not None:
                    try:
                        if int(str(cl_raw).strip()) > max_bytes:
                            return None
                    except ValueError:
                        pass

                chunks: list[bytes] = []
                total = 0
                iter_fn = getattr(resp, "iter_content", None)
                if callable(iter_fn):
                    for chunk in iter_fn(chunk_size=65536):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_bytes:
                            return None
                        chunks.append(chunk)
                    raw_bytes = b"".join(chunks)
                else:
                    raw_bytes = bytes(getattr(resp, "content", b"") or b"")
                    if len(raw_bytes) > max_bytes:
                        return None

                detected = _detect_chat_image_magic(raw_bytes)
                if detected is None:
                    return None
                mime, ext = detected
                return (raw_bytes, mime, ext)
            finally:
                close_fn = getattr(resp, "close", None)
                if callable(close_fn):
                    try:
                        close_fn()
                    except Exception:
                        pass
        return None
    except Exception as exc:
        log.debug("fetch_chat_image error: %s", exc)
        return None
    finally:
        if own_session is not None:
            try:
                own_session.close()
            except Exception:
                pass


class StarvellWeb:
    """Клиент веб-API Starvell через браузерные куки session + sid."""

    def __init__(self, session_cookie: str | None = None, sid_cookie: str | None = None, timeout: float = 20.0):
        self.session_cookie = (session_cookie or os.environ.get("STARVELL_SESSION", "")).strip()
        self.sid_cookie = (sid_cookie or os.environ.get("STARVELL_SID", "")).strip()
        if not self.session_cookie or not self.sid_cookie:
            raise StarvellWebError(
                "STARVELL_SESSION и STARVELL_SID не заданы в .env",
                code=StarvellErrorCode.AUTH_EXPIRED,
            )
        self.base_url = BASE_URL
        self.api_base = API_URL
        self.timeout = timeout
        self._base_headers: dict[str, str] = {
            "User-Agent": UA,
            "Origin": BASE_URL,
            "Referer": BASE_URL + "/account/lots",
            "Accept": "application/json, text/plain, */*",
        }
        self._tls = threading.local()
        self._sessions_lock = threading.Lock()
        self._sessions: dict[int, requests.Session] = {}
        self._http_override: requests.Session | None = None
        self._tls.session = self._create_session()
        self._lock = threading.Lock()
        self._http_lock = threading.RLock()
        self._category_cache: OrderedDict[int, tuple[float, dict[str, Any]]] = OrderedDict()
        self._category_cache_max: int = 512
        self._category_not_found: OrderedDict[int, float] = OrderedDict()
        self._category_not_found_max: int = 512
        self._games_cache: tuple[float, list[dict[str, Any]]] | None = None
        self._game_cats_cache: OrderedDict[str, tuple[float, list[dict[str, Any]]]] = OrderedDict()
        self._game_cats_cache_max: int = 256
        self._detailed_offers_cache: OrderedDict[tuple[int, tuple[str, ...]], tuple[float, list[dict[str, Any]]]] = OrderedDict()
        self._detailed_offers_cache_max: int = 128
        self._detailed_offers_version: int = 0
        self._me_cache: tuple[float, dict[str, Any]] | None = None
        self._offer_cache: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
        self._offer_cache_max: int = 256
        self._my_offers_cache: OrderedDict[str, tuple[float, list[dict[str, Any]]]] = OrderedDict()
        self._my_offers_cache_max: int = 16
        self._my_offers_version: int = 0
        self._wallet_holds_cache: tuple[float, dict[str, Any]] | None = None
        with _PRICE_DECIMALS_LOCK:
            self._category_price_max_decimals: dict[int, int] = dict(CATEGORY_PRICE_MAX_DECIMALS)

    def _create_session(self) -> requests.Session:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=6, pool_maxsize=6)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        sess.headers.update(self._base_headers)
        sess.cookies.set("session", self.session_cookie, domain="starvell.com", secure=True)
        sess.cookies.set("sid", self.sid_cookie, domain="starvell.com", secure=True)
        tid = threading.get_ident()
        stale_sessions: list[requests.Session] = []
        with self._sessions_lock:
            live_tids = {t.ident for t in threading.enumerate() if t.ident is not None}
            old_same = self._sessions.get(tid)
            if old_same is not None and old_same is not sess:
                stale_sessions.append(old_same)
            self._sessions[tid] = sess
            dead_tids = [k for k in self._sessions if k != tid and k not in live_tids]
            for dead_tid in dead_tids:
                dead_sess = self._sessions.pop(dead_tid, None)
                if dead_sess is not None:
                    stale_sessions.append(dead_sess)
        for dead_sess in stale_sessions:
            try:
                dead_sess.close()
            except Exception:
                pass
        return sess

    def _get_http(self) -> requests.Session:
        override = self._http_override
        if override is not None:
            return override
        sess = getattr(self._tls, "session", None)
        if sess is None:
            sess = self._create_session()
            self._tls.session = sess
        return sess

    @property
    def http(self) -> requests.Session:
        return self._get_http()

    @http.setter
    def http(self, value: requests.Session | None) -> None:
        self._http_override = value

    @staticmethod
    def _lru_put(cache: dict[Any, Any], key: Any, value: Any, max_size: int) -> None:
        cache[key] = value
        if isinstance(cache, OrderedDict):
            cache.move_to_end(key)
            while len(cache) > max_size:
                cache.popitem(last=False)
        else:
            while len(cache) > max_size:
                cache.pop(next(iter(cache)), None)

    def _http_get(self, url: str, **kwargs: Any) -> requests.Response:
        return self._get_http().get(url, **kwargs)

    def _http_post(self, url: str, **kwargs: Any) -> requests.Response:
        return self._get_http().post(url, **kwargs)

    def close(self) -> None:
        """Закрывает все HTTP-сессии и освобождает пулы соединений."""
        with self._sessions_lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        override = self._http_override
        if override is not None and override not in sessions:
            sessions.append(override)
        self._tls = threading.local()
        for sess in sessions:
            try:
                sess.close()
            except Exception:
                pass

    def __enter__(self) -> StarvellWeb:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _request_timeout(self) -> tuple[float, float] | Any:
        if isinstance(self.timeout, (int, float)) and not isinstance(self.timeout, bool):
            read_t = max(1.0, float(self.timeout))
            return (min(5.0, read_t), read_t)
        return self.timeout

    def _record_price_decimals_limit(self, cid: int, limit: int) -> None:
        val = max(0, int(limit))
        with self._lock:
            self._category_price_max_decimals[cid] = val
        with _PRICE_DECIMALS_LOCK:
            CATEGORY_PRICE_MAX_DECIMALS[cid] = val

    def _get_learned_price_decimals(self, cid: int | None) -> int | None:
        if cid is None:
            return None
        with _PRICE_DECIMALS_LOCK:
            found = cid in CATEGORY_PRICE_MAX_DECIMALS
            mod_val = CATEGORY_PRICE_MAX_DECIMALS[cid] if found else None
        if found and mod_val is not None:
            with self._lock:
                self._category_price_max_decimals[cid] = mod_val
            return mod_val
        with self._lock:
            self._category_price_max_decimals.pop(cid, None)
        return None

    def invalidate_offers_cache(
        self,
        category_id: int | None = None,
        public_id: str | None = None,
    ) -> None:
        """Инвалидирует кеши лотов и увеличивает монотонные версии (защита от TOCTOU)."""
        with self._lock:
            self._detailed_offers_version += 1
            self._my_offers_version += 1
            self._my_offers_cache.clear()
            if category_id is None:
                self._detailed_offers_cache.clear()
            else:
                cid = int(category_id)
                for key in [k for k in self._detailed_offers_cache if k[0] == cid]:
                    self._detailed_offers_cache.pop(key, None)
            if public_id is not None:
                self._offer_cache.pop(str(public_id).strip(), None)
            elif category_id is None:
                self._offer_cache.clear()
            else:
                cid = int(category_id)
                for pid_key, (_, cached_offer) in list(self._offer_cache.items()):
                    if cached_offer.get("categoryId") == cid:
                        self._offer_cache.pop(pid_key, None)

    def _invalidate_detailed_offers_cache(self, category_id: int | None = None) -> None:
        self.invalidate_offers_cache(category_id)

    def _request_with_retry(
        self,
        fn: Callable[[], requests.Response],
        *,
        max_retries: int = 3,
        retry_transient: bool = True,
    ) -> requests.Response:
        for attempt in range(max_retries + 1):
            try:
                r = fn()
            except requests.RequestException as exc:
                if retry_transient and attempt < max_retries:
                    wait = min(30.0, 2.0 ** (attempt + 1)) + random.uniform(0.0, 0.5)
                    time.sleep(wait)
                    continue
                raise StarvellWebError(
                    f"Сетевая ошибка Starvell: {exc}",
                    status=None,
                    code=StarvellErrorCode.TRANSIENT,
                ) from exc

            if r.status_code == 429:
                if attempt >= max_retries:
                    try:
                        payload = r.json()
                    except Exception:
                        payload = r.text
                    raise StarvellWebError(
                        "HTTP 429: превышен лимит запросов Starvell",
                        status=429,
                        payload=payload,
                    )
                parsed_wait = _parse_retry_after_header(r.headers.get("Retry-After"))
                if parsed_wait is not None:
                    wait = parsed_wait
                else:
                    wait = min(30.0, 2.0 ** (attempt + 1)) + random.uniform(0.0, 0.5)
                try:
                    r.close()
                except Exception:
                    pass
                time.sleep(wait)
                continue

            if r.status_code in (502, 503, 504) and retry_transient and attempt < max_retries:
                wait = min(30.0, 2.0 ** (attempt + 1)) + random.uniform(0.0, 0.5)
                try:
                    r.close()
                except Exception:
                    pass
                time.sleep(wait)
                continue

            return r
        raise StarvellWebError("HTTP 429: превышен лимит запросов Starvell", status=429)

    def _next_data(self, path: str, *, max_retries: int = 3) -> dict[str, Any]:
        req_timeout = self._request_timeout()
        r = self._request_with_retry(
            lambda: self._http_get(self.base_url + path, timeout=req_timeout),
            max_retries=max_retries,
            retry_transient=True,
        )
        if r.status_code in (401, 403):
            raise StarvellWebError(
                f"GET {path} -> HTTP {r.status_code}",
                status=r.status_code,
                code=StarvellErrorCode.AUTH_EXPIRED,
            )
        if r.status_code >= 400:
            raise StarvellWebError(f"GET {path} -> HTTP {r.status_code}", status=r.status_code)

        final_url = str(getattr(r, "url", "") or "")
        if _is_login_redirect_url(final_url):
            raise StarvellWebError(
                "Сессия Starvell истекла",
                status=401,
                code=StarvellErrorCode.AUTH_EXPIRED,
            )

        m = NEXT_DATA_RE.search(r.text or "")
        if not m:
            is_login = _is_login_redirect_url(final_url)
            raise StarvellWebError(
                "Сессия Starvell истекла" if is_login else f"Отсутствует __NEXT_DATA__ на {path}",
                status=401 if is_login else r.status_code,
                code=StarvellErrorCode.AUTH_EXPIRED if is_login else StarvellErrorCode.TRANSIENT,
            )
        try:
            page_props = json.loads(m.group(1))["props"]["pageProps"]
        except (ValueError, KeyError, TypeError) as exc:
            raise StarvellWebError(
                "Некорректный ответ страницы Starvell",
                status=r.status_code,
                code=StarvellErrorCode.TRANSIENT,
            ) from exc
        if not isinstance(page_props, dict):
            raise StarvellWebError(
                "Некорректный ответ страницы Starvell",
                status=r.status_code,
                code=StarvellErrorCode.TRANSIENT,
            )

        is_auth_route = path.startswith("/offers/add/") or path.startswith("/account")
        if is_auth_route and page_props.get("user") is None:
            if "user" in page_props or (path.startswith("/offers/add/") and not page_props.get("category")):
                raise StarvellWebError(
                    "Сессия Starvell истекла",
                    status=401,
                    code=StarvellErrorCode.AUTH_EXPIRED,
                )

        return page_props

    def _post(
        self,
        endpoint: str,
        body: dict[str, Any] | None = None,
        referer: str | None = None,
        *,
        send_json_body: bool = True,
    ) -> Any:
        headers = {"Referer": referer} if referer else {}
        post_kwargs: dict[str, Any] = {
            "headers": headers,
            "timeout": self._request_timeout(),
        }
        if send_json_body or body is not None:
            post_kwargs["json"] = body if body is not None else {}
        is_non_idempotent = endpoint == "/offers/create" or endpoint.endswith("/delete")
        r = self._request_with_retry(
            lambda: self._http_post(
                self.api_base + endpoint,
                **post_kwargs,
            ),
            retry_transient=not is_non_idempotent,
        )
        if r.status_code >= 400:
            try:
                data: Any = r.json()
            except Exception:
                data = r.text
            msg = _extract_error_message(data)
            raise StarvellWebError(
                f"POST {endpoint} -> {r.status_code}: {msg}",
                status=r.status_code,
                payload=data,
            )
        if r.status_code == 204:
            return {}
        try:
            return r.json()
        except Exception as exc:
            raw_content = getattr(r, "content", None)
            raw_text = getattr(r, "text", "") or ""
            if isinstance(raw_content, (bytes, bytearray)) and len(raw_content) == 0 and not str(raw_text).strip():
                return {}
            final_url = str(getattr(r, "url", "") or "")
            is_login = _is_login_redirect_url(final_url)
            raise StarvellWebError(
                "Сессия Starvell истекла" if is_login else "Неожиданный HTML-ответ Starvell",
                status=401 if is_login else r.status_code,
                payload=str(raw_text)[:500],
                code=StarvellErrorCode.AUTH_EXPIRED if is_login else StarvellErrorCode.TRANSIENT,
            ) from exc

    def me(self, force: bool = False) -> dict[str, Any]:
        if not force:
            now = time.monotonic()
            cached_user: dict[str, Any] | None = None
            with self._lock:
                if self._me_cache is not None and (now - self._me_cache[0]) < ME_CACHE_TTL:
                    cached_user = self._me_cache[1]
            if cached_user is not None:
                return copy.deepcopy(cached_user)
        pp = self._next_data("/")
        user = pp.get("user")
        if not user:
            raise StarvellWebError(
                "Куки session/sid недействительны или сессия истекла",
                status=401,
                code=StarvellErrorCode.AUTH_EXPIRED,
            )
        stored = copy.deepcopy(user)
        with self._lock:
            self._me_cache = (time.monotonic(), stored)
        return user

    def _fetch_ledger_transactions_page(
        self,
        *,
        cursor: str | None = None,
        limit: int = 50,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Загружает страницу транзакций кошелька через POST /api/ledger/transactions/list."""
        payload: dict[str, Any] = {"limit": max(1, min(100, int(limit)))}
        if cursor:
            payload["cursor"] = str(cursor)
        resp = self._http_post(
            f"{API_URL}/ledger/transactions/list",
            json=payload,
            timeout=self._request_timeout(),
        )
        if getattr(resp, "status_code", 0) != 200:
            raise StarvellWebError(
                f"HTTP {getattr(resp, 'status_code', 0)} при загрузке транзакций кошелька",
                status=int(getattr(resp, "status_code", 0) or 0),
                code=StarvellErrorCode.TRANSIENT,
            )
        data = resp.json()
        if not isinstance(data, dict):
            return [], None
        raw_items = data.get("items")
        items = [it for it in raw_items if isinstance(it, dict)] if isinstance(raw_items, list) else []
        raw_next = data.get("nextCursor")
        next_cursor = str(raw_next).strip() if isinstance(raw_next, str) and raw_next.strip() else None
        return items, next_cursor

    def get_wallet_holds(self, *, max_pages: int = 15, force: bool = False) -> dict[str, Any]:
        """Загружает GET /wallet + догружает все страницы через /api/ledger/transactions/list.

        Raises:
            StarvellWebError(code=AUTH_EXPIRED, status=401): при редиректе на /login, HTTP 401/403
                или отсутствии авторизованного пользователя/транзакций.
            StarvellWebError(code=TRANSIENT): при сетевой ошибке, 429/5xx, отсутствии __NEXT_DATA__
                или невалидном JSON/схеме.
        """
        if not force:
            now = time.monotonic()
            cached_holds: dict[str, Any] | None = None
            with self._lock:
                if self._wallet_holds_cache is not None and (now - self._wallet_holds_cache[0]) < WALLET_HOLDS_CACHE_TTL:
                    cached_holds = self._wallet_holds_cache[1]
            if cached_holds is not None:
                return copy.deepcopy(cached_holds)

        def _store_holds(result: dict[str, Any]) -> dict[str, Any]:
            stored = copy.deepcopy(result)
            with self._lock:
                self._wallet_holds_cache = (time.monotonic(), stored)
            return result

        pp = self._next_data("/wallet", max_retries=1)
        if "user" in pp and pp.get("user") is None:
            raise StarvellWebError(
                "Сессия Starvell истекла",
                status=401,
                code=StarvellErrorCode.AUTH_EXPIRED,
            )
        if "transactions" not in pp or pp.get("transactions") is None:
            if pp.get("user") is None:
                raise StarvellWebError(
                    "Сессия Starvell истекла",
                    status=401,
                    code=StarvellErrorCode.AUTH_EXPIRED,
                )
            raise StarvellWebError(
                "Отсутствует поле transactions на /wallet",
                status=200,
                code=StarvellErrorCode.TRANSIENT,
            )

        raw_tx = pp.get("transactions")
        if not isinstance(raw_tx, dict):
            return _store_holds(parse_wallet_holds(pp))

        raw_first = raw_tx.get("items")
        next_cursor = raw_tx.get("nextCursor")
        if not isinstance(raw_first, list) or not isinstance(next_cursor, str) or not next_cursor.strip():
            return _store_holds(parse_wallet_holds(pp))

        # Определяем server_now_ts для отсечки слишком старых страниц (> 7 суток без активных холдов)
        srv_now = time.time()
        raw_srv = pp.get("serverTimeNow")
        if isinstance(raw_srv, (int, float)) and not isinstance(raw_srv, bool):
            fval = float(raw_srv)
            if math.isfinite(fval) and fval > 0:
                srv_now = fval / 1000.0 if fval > 1e11 else (fval if fval > 1e9 else srv_now)
        cutoff_ts = srv_now - 3 * 86400.0
        expected_hold_k = 0
        user_obj = pp.get("user")
        if isinstance(user_obj, dict):
            bal_obj = user_obj.get("balance")
            if isinstance(bal_obj, dict):
                raw_hk = bal_obj.get("holdedRubBalance")
                if isinstance(raw_hk, (int, float)) and not isinstance(raw_hk, bool) and raw_hk > 0:
                    expected_hold_k = int(raw_hk)

        def _active_hold_amt(tx: dict[str, Any]) -> int:
            if str(tx.get("direction") or "").upper() != "INCOME":
                return 0
            if str(tx.get("status") or "").upper() != "COMPLETED":
                return 0
            rel = _parse_iso_ts_float(tx.get("fundsReleaseAt"))
            if rel is None or rel <= srv_now:
                return 0
            raw_a = tx.get("amount")
            if isinstance(raw_a, (int, float)) and not isinstance(raw_a, bool) and raw_a > 0:
                return int(raw_a)
            return 0

        merged: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        found_hold_k = 0
        for it in raw_first:
            if not isinstance(it, dict):
                continue
            tid = str(it.get("id") or "").strip()
            if tid:
                if tid in seen_ids:
                    continue
                seen_ids.add(tid)
            merged.append(it)
            found_hold_k += _active_hold_amt(it)

        seen_cursors: set[str] = set()
        cur: str | None = next_cursor.strip()
        pages_left = max(0, min(25, int(max_pages)))
        while cur and pages_left > 0 and cur not in seen_cursors:
            if expected_hold_k > 0 and found_hold_k >= expected_hold_k:
                break
            seen_cursors.add(cur)
            pages_left -= 1
            try:
                page_items, next_cur = self._fetch_ledger_transactions_page(cursor=cur, limit=50)
            except Exception as exc:
                log.debug("get_wallet_holds cursor pagination fallback: %s", exc)
                break
            if not page_items:
                break
            page_has_active_hold = False
            oldest_created: float | None = None
            for it in page_items:
                tid = str(it.get("id") or "").strip()
                if tid:
                    if tid in seen_ids:
                        continue
                    seen_ids.add(tid)
                merged.append(it)
                amt_k = _active_hold_amt(it)
                if amt_k > 0:
                    page_has_active_hold = True
                    found_hold_k += amt_k
                cr_ts = _parse_iso_ts_float(it.get("createdAt"))
                if cr_ts is not None and (oldest_created is None or cr_ts < oldest_created):
                    oldest_created = cr_ts
            cur = next_cur
            if expected_hold_k > 0 and found_hold_k >= expected_hold_k:
                break
            if not page_has_active_hold and oldest_created is not None and oldest_created < cutoff_ts:
                break

        merged_pp = dict(pp)
        merged_pp["transactions"] = {"items": merged}
        return _store_holds(parse_wallet_holds(merged_pp))

    def get_avatar_url(self, user: dict[str, Any] | None = None) -> str:
        profile = user if isinstance(user, dict) else self.me()
        return extract_avatar_url(profile)

    def fetch_avatar(
        self,
        raw_avatar: Any,
        *,
        timeout: tuple[float, float] = (5.0, 10.0),
    ) -> bytes | None:
        url = resolve_avatar_url(raw_avatar)
        if not url:
            return None
        return fetch_avatar_image(url, session=self._get_http(), timeout=timeout)

    def get_offer(self, public_id: str, force: bool = False) -> dict[str, Any]:
        pid = _validate_public_id(public_id)
        if not force:
            now = time.monotonic()
            cached_offer: dict[str, Any] | None = None
            with self._lock:
                cached = self._offer_cache.get(pid)
                if cached is not None and (now - cached[0]) < OFFER_CACHE_TTL:
                    self._offer_cache.move_to_end(pid)
                    cached_offer = cached[1]
            if cached_offer is not None:
                return copy.deepcopy(cached_offer)
        pp = self._next_data(f"/offers/{pid}")
        offer = pp.get("offer")
        if not isinstance(offer, dict):
            raise StarvellWebError(f"Лот {pid} не найден на странице /offers/{pid}", status=404)
        cat_obj = offer.get("category") if isinstance(offer.get("category"), dict) else {}
        sub_obj = offer.get("subCategory") if isinstance(offer.get("subCategory"), dict) else {}
        raw_cat_id = offer.get("categoryId") if offer.get("categoryId") is not None else cat_obj.get("id")
        raw_sub_id = offer.get("subCategoryId") if offer.get("subCategoryId") is not None else sub_obj.get("id")
        raw_attrs = offer.get("attributes") or offer.get("basicAttributes") or []
        attributes = [a for a in raw_attrs if isinstance(a, dict)] if isinstance(raw_attrs, list) else []
        option_ids = [str(a["optionId"]) for a in attributes if a.get("optionId")]
        raw_num_attrs = offer.get("numericAttributes") or []
        numeric_attributes = [a for a in raw_num_attrs if isinstance(a, dict)] if isinstance(raw_num_attrs, list) else []
        descriptions = offer.get("descriptions") if isinstance(offer.get("descriptions"), dict) else {}
        result = {
            "publicId": str(offer.get("publicId") or pid),
            "categoryId": _coerce_int_or_none(raw_cat_id),
            "subCategoryId": _coerce_int_or_none(raw_sub_id),
            "price": offer.get("price"),
            "buyerPrice": offer.get("buyerPrice"),
            "extraFeeRate": offer.get("extraFeeRate"),
            "availability": offer.get("availability"),
            "isActive": bool(offer.get("isActive")),
            "autoDelivery": bool(offer.get("autoDelivery") or offer.get("isAutoDelivery") or False),
            "instantDelivery": bool(offer.get("instantDelivery") or offer.get("isInstantDelivery") or False),
            "attributes": attributes,
            "optionIds": option_ids,
            "numericAttributes": numeric_attributes,
            "descriptions": descriptions,
            "raw": offer,
        }
        stored = copy.deepcopy(result)
        with self._lock:
            self._lru_put(self._offer_cache, pid, (time.monotonic(), stored), self._offer_cache_max)
        return result

    def list_games(self, force: bool = False) -> list[dict[str, Any]]:
        if not force:
            now = time.monotonic()
            cached_games: list[dict[str, Any]] | None = None
            with self._lock:
                if self._games_cache is not None and (now - self._games_cache[0]) < GAMES_CACHE_TTL:
                    cached_games = self._games_cache[1]
            if cached_games is not None:
                return copy.deepcopy(cached_games)
        pp = self._next_data("/")
        out: list[dict[str, Any]] = []
        for grp in pp.get("gamesByType") or []:
            gtype = grp.get("type", "") if isinstance(grp, dict) else ""
            for item in (grp.get("items") or [] if isinstance(grp, dict) else []):
                out.append({
                    "id": item.get("id"),
                    "name": item.get("name", ""),
                    "slug": item.get("slug", ""),
                    "type": gtype,
                })
        stored = copy.deepcopy(out)
        with self._lock:
            self._games_cache = (time.monotonic(), stored)
        return out

    def list_game_categories(self, game_slug: str, force: bool = False) -> list[dict[str, Any]]:
        slug_key = str(game_slug or "").lstrip("/").strip().lower()
        if not slug_key:
            raise StarvellWebError("Пустой slug игры")
        if not force:
            now = time.monotonic()
            cached_cats: list[dict[str, Any]] | None = None
            with self._lock:
                cached = self._game_cats_cache.get(slug_key)
                if cached is not None and (now - cached[0]) < GAMES_CACHE_TTL:
                    self._game_cats_cache.move_to_end(slug_key)
                    cached_cats = cached[1]
            if cached_cats is not None:
                return copy.deepcopy(cached_cats)
        pp = self._next_data(f"/{game_slug.lstrip('/')}")
        game = pp.get("game") or {}
        cats = pp.get("categories") or game.get("categories") or []
        out = [
            {
                "id": c.get("id"),
                "name": c.get("name", ""),
                "slug": c.get("slug", ""),
                "game_id": game.get("id"),
                "game_name": game.get("name", game_slug),
                "game_slug": game.get("slug", game_slug),
            }
            for c in cats
        ]
        stored = copy.deepcopy(out)
        with self._lock:
            self._lru_put(self._game_cats_cache, slug_key, (time.monotonic(), stored), self._game_cats_cache_max)
        return out

    def get_category_form(self, category_id: int, force: bool = False) -> dict[str, Any]:
        cid = int(category_id)
        if not force:
            now = time.monotonic()
            cached_cat: dict[str, Any] | None = None
            with self._lock:
                cached = self._category_cache.get(cid)
                if cached is not None and (now - cached[0]) < CATEGORY_CACHE_TTL:
                    self._category_cache.move_to_end(cid)
                    cached_cat = cached[1]
                else:
                    nf_ts = self._category_not_found.get(cid)
                    if nf_ts is not None and (now - nf_ts) < CATEGORY_NOT_FOUND_TTL:
                        self._category_not_found.move_to_end(cid)
                        raise StarvellWebError(f"Категория {cid} не найдена (HTTP 404)", status=404)
            if cached_cat is not None:
                return copy.deepcopy(cached_cat)
        try:
            pp = self._next_data(f"/offers/add/{cid}")
        except StarvellWebError as exc:
            if exc.status == 404:
                with self._lock:
                    self._category_cache.pop(cid, None)
                    self._lru_put(self._category_not_found, cid, time.monotonic(), self._category_not_found_max)
            raise
        cat = pp.get("category")
        if not cat:
            raise StarvellWebError(f"Категория {cid} не найдена или недоступна", status=404)
        stored = copy.deepcopy(cat)
        with self._lock:
            self._lru_put(self._category_cache, cid, (time.monotonic(), stored), self._category_cache_max)
            self._category_not_found.pop(cid, None)
        return copy.deepcopy(cat)

    def supports_auto_delivery(self, category_id: int, force: bool = False) -> bool:
        cat = self.get_category_form(int(category_id), force=force)
        return category_supports_auto_delivery(cat, default_when_absent=False)

    def get_category_schema(
        self,
        category_id: int,
        *,
        sub_category_id: int | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        cat = self.get_category_form(category_id, force=force)
        sub_categories = [
            {"id": int(sc["id"]), "name": str(sc.get("name") or "")}
            for sc in (cat.get("subCategories") or [])
            if sc.get("id") is not None and sc.get("isActive", True)
        ]
        raw_basic = _collect_category_filters(cat, sub_category_id=sub_category_id, key="filters")
        basic_filters = [
            {
                "id": str(f["id"]),
                "name": str(f.get("name") or ""),
                "required": bool(f.get("required", True)),
                "options": [
                    {
                        "id": str(o["id"]),
                        "name": str(o.get("name") or ""),
                        "is_default": bool(o.get("isDefaultSelected")),
                        "max_lot_count": o.get("maxLotCount"),
                    }
                    for o in (f.get("options") or [])
                    if o.get("id") is not None and not o.get("isHidden") and not o.get("redirectSlug")
                ],
            }
            for f in raw_basic
        ]
        raw_numeric = _collect_category_filters(cat, sub_category_id=sub_category_id, key="numericFilters")
        numeric_filters = [
            {
                "id": str(nf["id"]),
                "name": str(nf.get("name") or ""),
                "required": bool(nf.get("required", False)),
                "min": nf.get("min"),
                "max": nf.get("max"),
                "step": nf.get("step"),
                "unit": nf.get("unit"),
            }
            for nf in raw_numeric
        ]
        return {
            "category_id": int(category_id),
            "name": str(cat.get("name") or ""),
            "offer_type": str(cat.get("offerType") or "STANDARD"),
            "is_brief_enabled": bool(cat.get("isBriefDescriptionEnabled", True)),
            "is_images_enabled": bool(cat.get("isOfferImagesEnabled", False)),
            "supports_auto_delivery": category_supports_auto_delivery(cat),
            "supports_instant_delivery": category_supports_instant_delivery(cat),
            "sub_categories": sub_categories,
            "basic_filters": basic_filters,
            "numeric_filters": numeric_filters,
        }

    def get_subcategory_numeric_filters(
        self,
        category_id: int,
        sub_category_id: int | None,
        force: bool = False,
    ) -> list[dict[str, Any]]:
        cat = self.get_category_form(category_id, force=force)
        raw_numeric = _collect_category_filters(cat, sub_category_id=sub_category_id, key="numericFilters")
        return [
            {
                "id": str(nf["id"]),
                "name": str(nf.get("name") or ""),
                "min": nf.get("min"),
                "max": nf.get("max"),
                "step": nf.get("step"),
                "unit": nf.get("unit"),
                "required": bool(nf.get("required", False)),
            }
            for nf in raw_numeric
        ]

    def resolve_sub_category(
        self,
        category: dict[str, Any],
        hints: list[str] | None = None,
    ) -> int | None:
        active = [
            sc for sc in (category.get("subCategories") or [])
            if sc.get("id") is not None and sc.get("isActive", True)
        ]
        if not active:
            return None
        clean_hints = [str(h) for h in (hints or []) if h]
        if clean_hints:
            best_sc = None
            best_score = 0
            for sc in active:
                score = _match_hint_score(str(sc.get("name") or ""), clean_hints)
                if score > best_score:
                    best_score = score
                    best_sc = sc
            if best_sc is not None:
                return int(best_sc["id"])
        return int(active[0]["id"])

    def resolve_attributes(
        self,
        category: dict[str, Any],
        *,
        sub_category_id: int | None = None,
        selected_basic: dict[str, str] | None = None,
        selected_numeric: dict[str, Any] | None = None,
        hints: list[str] | None = None,
    ) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
        sel_basic = {str(k): str(v) for k, v in (selected_basic or {}).items() if v is not None}
        sel_numeric = {str(k): v for k, v in (selected_numeric or {}).items() if v is not None}
        clean_hints = [str(h) for h in (hints or []) if h]

        basic_attrs: list[dict[str, str]] = []
        for flt in _collect_category_filters(category, sub_category_id=sub_category_id, key="filters"):
            fid = str(flt["id"])
            opts = [
                o for o in (flt.get("options") or [])
                if o.get("id") is not None and not o.get("isHidden") and not o.get("redirectSlug")
            ]
            if not opts:
                continue
            chosen_id: str | None = None
            if fid in sel_basic:
                target = sel_basic[fid].strip()
                target_l = target.lower()
                for o in opts:
                    if str(o["id"]) == target:
                        chosen_id = str(o["id"])
                        break
                if chosen_id is None:
                    for o in opts:
                        if str(o.get("name") or "").strip().lower() == target_l:
                            chosen_id = str(o["id"])
                            break
            if chosen_id is None and clean_hints:
                best_opt = None
                best_score = 0
                for o in opts:
                    score = _match_hint_score(str(o.get("name") or ""), clean_hints)
                    if score > best_score:
                        best_score = score
                        best_opt = o
                if best_opt is not None:
                    chosen_id = str(best_opt["id"])
            if chosen_id is None:
                default_opt = next((o for o in opts if o.get("isDefaultSelected")), opts[0])
                chosen_id = str(default_opt["id"])
            basic_attrs.append({"id": fid, "optionId": chosen_id})

        numeric_attrs: list[dict[str, Any]] = []
        for nf in _collect_category_filters(category, sub_category_id=sub_category_id, key="numericFilters"):
            fid = str(nf["id"])
            if fid in sel_numeric:
                numeric_attrs.append({"id": fid, "numericValue": sel_numeric[fid]})

        return basic_attrs, numeric_attrs

    def list_my_offers(self, status: str = "ACTIVE", force: bool = False) -> list[dict[str, Any]]:
        status_key = status.upper()
        cached_offers: list[dict[str, Any]] | None = None
        with self._lock:
            start_version = self._my_offers_version
            if not force:
                now = time.monotonic()
                cached = self._my_offers_cache.get(status_key)
                if cached is not None and (now - cached[0]) < MY_OFFERS_CACHE_TTL:
                    self._my_offers_cache.move_to_end(status_key)
                    cached_offers = cached[1]
        if cached_offers is not None:
            return copy.deepcopy(cached_offers)
        data = self._post("/offers/list-my-by-games", {"status": status_key})
        if not isinstance(data, dict):
            return []
        offers: list[dict[str, Any]] = []
        for g in data.get("games") or []:
            if not isinstance(g, dict):
                continue
            gid = g.get("id")
            for c in g.get("categories") or []:
                if not isinstance(c, dict):
                    continue
                cid = c.get("id")
                for o in c.get("offers") or []:
                    if not isinstance(o, dict):
                        continue
                    rus = (o.get("descriptions") or {}).get("rus") or {}
                    price_dec = _parse_decimal_price(o.get("price"), default=Decimal("0"))
                    price_val = float(price_dec) if price_dec.is_finite() else 0.0
                    offers.append({
                        "publicId": o.get("publicId"),
                        "gameId": gid,
                        "categoryId": cid,
                        "status": status_key,
                        "isActive": status_key == "ACTIVE",
                        "autoDelivery": bool(o.get("autoDelivery") or o.get("isAutoDelivery") or False),
                        "instantDelivery": bool(o.get("instantDelivery") or o.get("isInstantDelivery") or False),
                        "price": price_val,
                        "availability": o.get("availability"),
                        "briefDescription": rus.get("briefDescription") or "",
                        "description": rus.get("description") or "",
                        "raw": o,
                    })
        stored = copy.deepcopy(offers)
        with self._lock:
            if self._my_offers_version == start_version:
                self._lru_put(
                    self._my_offers_cache,
                    status_key,
                    (time.monotonic(), stored),
                    self._my_offers_cache_max,
                )
        return offers

    def list_my_offers_detailed(
        self,
        category_id: int,
        statuses: tuple[str, ...] = ("ACTIVE", "INACTIVE"),
        force: bool = False,
    ) -> list[dict[str, Any]]:
        cid = int(category_id)
        norm_statuses = tuple(dict.fromkeys(str(st).upper() for st in statuses))
        cache_key = (cid, tuple(sorted(norm_statuses)))
        cached_detailed: list[dict[str, Any]] | None = None
        with self._lock:
            start_version = self._detailed_offers_version
            if not force:
                now = time.monotonic()
                cached = self._detailed_offers_cache.get(cache_key)
                if cached is not None and (now - cached[0]) < DETAILED_OFFERS_CACHE_TTL:
                    self._detailed_offers_cache.move_to_end(cache_key)
                    cached_detailed = cached[1]
        if cached_detailed is not None:
            return copy.deepcopy(cached_detailed)

        has_sub_categories = True
        has_basic_filters = True
        has_numeric_filters = False
        try:
            schema = self.get_category_schema(cid)
            has_sub_categories = bool(schema.get("sub_categories"))
            has_basic_filters = bool(schema.get("basic_filters"))
            has_numeric_filters = bool(schema.get("numeric_filters"))
        except StarvellWebError as exc:
            if exc.code in (StarvellErrorCode.AUTH_EXPIRED, StarvellErrorCode.RATE_LIMITED) or exc.http_status in (401, 403, 429):
                raise

        results: list[dict[str, Any]] = []
        seen_pids: set[str] = set()
        for st in norm_statuses:
            batch = self.list_my_offers(st, force=force)
            for o in batch:
                if _coerce_int_or_none(o.get("categoryId")) != cid:
                    continue
                pid = str(o.get("publicId") or "").strip()
                if not pid or pid in seen_pids:
                    continue
                seen_pids.add(pid)

                raw = o.get("raw") if isinstance(o.get("raw"), dict) else {}
                sub_obj = raw.get("subCategory") if isinstance(raw.get("subCategory"), dict) else {}
                sub_cat_id = _coerce_int_or_none(
                    o.get("subCategoryId")
                    if o.get("subCategoryId") is not None
                    else (raw.get("subCategoryId") if raw.get("subCategoryId") is not None else sub_obj.get("id"))
                )
                raw_attrs = o.get("attributes") or raw.get("attributes") or raw.get("basicAttributes") or []
                attributes = [a for a in raw_attrs if isinstance(a, dict)] if isinstance(raw_attrs, list) else []
                if isinstance(o.get("optionIds"), list):
                    option_ids = [str(x) for x in o["optionIds"] if x]
                else:
                    option_ids = [str(a["optionId"]) for a in attributes if a.get("optionId")]
                raw_num = o.get("numericAttributes") or raw.get("numericAttributes") or []
                numeric_attributes = [a for a in raw_num if isinstance(a, dict)] if isinstance(raw_num, list) else []
                descriptions = o.get("descriptions") if isinstance(o.get("descriptions"), dict) else (
                    raw.get("descriptions") if isinstance(raw.get("descriptions"), dict) else {}
                )

                item: dict[str, Any] = dict(o)
                item["publicId"] = pid
                item["categoryId"] = cid
                item["subCategoryId"] = sub_cat_id
                item["attributes"] = attributes
                item["optionIds"] = option_ids
                item["numericAttributes"] = numeric_attributes
                item["descriptions"] = descriptions

                need_detail = (
                    (has_sub_categories and sub_cat_id is None)
                    or (has_basic_filters and not option_ids)
                    or (has_numeric_filters and not numeric_attributes)
                )
                if need_detail:
                    try:
                        detail = self.get_offer(pid, force=force)
                    except StarvellWebError as exc:
                        if exc.http_status == 404 or exc.status == 404 or exc.code == StarvellErrorCode.NOT_FOUND:
                            detail = None
                        else:
                            raise
                    if isinstance(detail, dict):
                        if detail.get("subCategoryId") is not None:
                            item["subCategoryId"] = detail["subCategoryId"]
                        if isinstance(detail.get("attributes"), list):
                            item["attributes"] = detail["attributes"]
                        if isinstance(detail.get("optionIds"), list):
                            item["optionIds"] = detail["optionIds"]
                        if isinstance(detail.get("numericAttributes"), list):
                            item["numericAttributes"] = detail["numericAttributes"]
                        if isinstance(detail.get("descriptions"), dict) and detail["descriptions"]:
                            item["descriptions"] = detail["descriptions"]
                        if "isActive" in detail:
                            item["isActive"] = bool(detail["isActive"])
                        if "autoDelivery" in detail:
                            item["autoDelivery"] = bool(detail["autoDelivery"])
                        if "instantDelivery" in detail:
                            item["instantDelivery"] = bool(detail["instantDelivery"])
                        if detail.get("price") is not None:
                            detail_dec = _parse_decimal_price(detail["price"], default=Decimal("0"))
                            if detail_dec.is_finite():
                                item["price"] = float(detail_dec)

                results.append(item)

        stored = copy.deepcopy(results)
        with self._lock:
            if self._detailed_offers_version == start_version:
                self._lru_put(
                    self._detailed_offers_cache,
                    cache_key,
                    (time.monotonic(), stored),
                    self._detailed_offers_cache_max,
                )
        return results

    def list_category_offers(
        self,
        category_id: int,
        *,
        limit: int = 150,
        offset: int | None = None,
    ) -> list[dict[str, Any]]:
        """Возвращает список активных лотов категории через POST /offers/list-by-category."""
        cid = int(category_id)
        lim = max(1, min(150, int(limit)))
        payload: dict[str, Any] = {"categoryId": cid, "limit": lim}
        if offset is not None and int(offset) > 0:
            payload["offset"] = int(offset)
        data = self._post("/offers/list-by-category", payload)
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        if isinstance(data, dict):
            for key in ("offers", "items", "data"):
                val = data.get(key)
                if isinstance(val, list):
                    return [item for item in val if isinstance(item, dict)]
        return []

    def get_offer_online_ranks(
        self,
        category_id: int,
        lot_ids: list[str],
        *,
        delivery_option_id: str | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Вычисляет онлайн-позицию (1-based rank) для списка лотов внутри их подкатегорий."""
        target_ids = [str(lid).strip() for lid in (lot_ids or []) if str(lid or "").strip()]
        if not target_ids:
            return {}

        cid = int(category_id)
        page_limit = 150
        max_pages = 10
        offers: list[dict[str, Any]] = []
        seen_pids: set[str] = set()

        for page in range(max_pages):
            offset = page * page_limit
            if page == 0:
                batch = self.list_category_offers(cid, limit=page_limit)
            else:
                try:
                    batch = self.list_category_offers(cid, limit=page_limit, offset=offset)
                except StarvellWebError as exc:
                    if (
                        exc.code in (StarvellErrorCode.AUTH_EXPIRED, StarvellErrorCode.RATE_LIMITED)
                        or exc.http_status in (401, 403, 429)
                    ):
                        raise
                    break
            if not batch:
                break
            added = 0
            for item in batch:
                pid = str(item.get("publicId") or "").strip()
                if pid and pid in seen_pids:
                    continue
                if pid:
                    seen_pids.add(pid)
                offers.append(item)
                added += 1
            if len(batch) < page_limit or added == 0:
                break
        opt_filter = str(delivery_option_id).strip() if delivery_option_id else None

        grouped: dict[Any, list[dict[str, Any]]] = {}
        for o in offers:
            user = o.get("user")
            if not isinstance(user, dict) or not bool(user.get("isOnline")):
                continue
            if opt_filter:
                attrs = o.get("attributes")
                if not isinstance(attrs, list):
                    continue
                if not any(
                    isinstance(a, dict) and str(a.get("optionId") or "") == opt_filter
                    for a in attrs
                ):
                    continue
            sc = o.get("subCategory") if isinstance(o.get("subCategory"), dict) else {}
            raw_sc_id = o.get("subCategoryId") if o.get("subCategoryId") is not None else sc.get("id")
            try:
                sc_id: Any = int(raw_sc_id) if raw_sc_id is not None else None
            except (TypeError, ValueError):
                sc_id = raw_sc_id
            grouped.setdefault(sc_id, []).append(o)

        def _valid_positive_price(item: dict[str, Any]) -> Decimal | None:
            try:
                val = _parse_decimal_price(item.get("price"), default=None)
            except StarvellWebError:
                return None
            if not val.is_finite() or val <= Decimal("0"):
                return None
            return val

        found: dict[str, dict[str, Any]] = {}
        for sc_id, group in grouped.items():
            priced_group = [(item, _valid_positive_price(item)) for item in group]
            priced_group.sort(
                key=lambda pair: (
                    (0, pair[1], str(pair[0].get("publicId") or ""))
                    if pair[1] is not None
                    else (1, Decimal("0"), str(pair[0].get("publicId") or ""))
                )
            )
            total_online = len(priced_group)
            top1_dec = next((p for _, p in priced_group if p is not None), None)
            top1_str = _fmt_clean_decimal(top1_dec) if top1_dec is not None else None
            for idx, (item, my_dec) in enumerate(priced_group, start=1):
                pid = str(item.get("publicId") or "").strip()
                if not pid:
                    continue
                sc = item.get("subCategory") if isinstance(item.get("subCategory"), dict) else {}
                found[pid] = {
                    "rank": idx,
                    "total_online": total_online,
                    "top1_price": top1_str,
                    "my_price": _fmt_clean_decimal(my_dec) if my_dec is not None else None,
                    "sub_category_id": sc_id,
                    "sub_category_name": str(sc.get("name") or ""),
                    "url": offer_url(pid),
                }

        result: dict[str, dict[str, Any]] = {}
        for lid in target_ids:
            if lid in found:
                result[lid] = found[lid]
            else:
                result[lid] = {
                    "rank": None,
                    "total_online": 0,
                    "top1_price": None,
                    "my_price": None,
                    "sub_category_id": None,
                    "sub_category_name": "",
                    "url": offer_url(lid),
                }
        return result

    def default_attributes(self, category: dict[str, Any], sub_category_id: int | None = None) -> list[dict[str, str]]:
        basic_attrs, _ = self.resolve_attributes(category, sub_category_id=sub_category_id)
        return basic_attrs

    def upload_offer_image(
        self,
        data: bytes,
        filename: str = "image.jpg",
        content_type: str | None = None,
    ) -> str:
        if not isinstance(data, (bytes, bytearray)) or not data:
            raise StarvellWebError("Пустой файл изображения")
        raw_bytes = bytes(data)
        if len(raw_bytes) > IMAGE_MAX_BYTES:
            raise StarvellWebError(f"Размер изображения превышает 5 МБ ({len(raw_bytes)} байт)")
        if raw_bytes.startswith(_JPEG_MAGIC):
            detected_ct = "image/jpeg"
        elif raw_bytes.startswith(_PNG_MAGIC):
            detected_ct = "image/png"
        else:
            raise StarvellWebError("Поддерживаются только изображения JPEG и PNG")
        ct = detected_ct if content_type not in ("image/jpeg", "image/png") else detected_ct
        safe_name = os.path.basename(str(filename or "image.jpg")).replace("\r", "").replace("\n", "").replace('"', "").strip()
        if not safe_name:
            safe_name = "image.png" if ct == "image/png" else "image.jpg"
        req_timeout = self._request_timeout()
        r = self._request_with_retry(
            lambda: self._http_post(
                f"{self.api_base}/images/upload",
                files={"file": (safe_name, raw_bytes, ct)},
                timeout=req_timeout,
            ),
            retry_transient=False,
        )
        final_url = str(getattr(r, "url", "") or "")
        if _is_login_redirect_url(final_url):
            raise StarvellWebError(
                "Сессия Starvell истекла",
                status=401,
                code=StarvellErrorCode.AUTH_EXPIRED,
            )
        if r.status_code in (401, 403):
            raise StarvellWebError(
                f"POST /images/upload -> HTTP {r.status_code}",
                status=r.status_code,
                code=StarvellErrorCode.AUTH_EXPIRED,
            )
        try:
            res = r.json()
        except Exception:
            res = r.text
        if r.status_code >= 400:
            msg = _extract_error_message(res)
            raise StarvellWebError(
                f"POST /images/upload -> {r.status_code}: {msg}",
                status=r.status_code,
                payload=res,
            )
        if isinstance(res, dict):
            nested = res.get("data") if isinstance(res.get("data"), dict) else {}
            img_ref = res.get("id") or res.get("url") or nested.get("id") or nested.get("url")
            if img_ref:
                return str(img_ref)
        raise StarvellWebError("Сервер Starvell не вернул id/url загруженного изображения", payload=res)

    def create_offer(
        self,
        category_id: int,
        price: float | str,
        description: str,
        brief_description: str = "",
        availability: int = 1,
        is_active: bool = True,
        basic_attributes: list[dict[str, str]] | None = None,
        numeric_attributes: list[dict[str, Any]] | None = None,
        sub_category_id: int | None = None,
        instant_delivery: bool = False,
        auto_delivery: bool = False,
        goods: list[str] | None = None,
        goods_instruction: str | None = None,
        post_payment_message: str | None = None,
        tags: list[str] | None = None,
        delivery_time: dict[str, Any] | None = None,
        images: list[str] | None = None,
    ) -> dict[str, Any]:
        cid = int(category_id)
        cat = self.get_category_form(cid)
        if sub_category_id is None and cat.get("subCategories"):
            sub_category_id = self.resolve_sub_category(cat)
        if basic_attributes is None:
            basic_attributes = self.default_attributes(cat, sub_category_id)

        clean_desc = sanitize_starvell_text(description)[:DESCRIPTION_MAX]
        clean_brief = sanitize_starvell_text(brief_description)[:BRIEF_DESCRIPTION_MAX] if brief_description else ""
        if isinstance(goods_instruction, str):
            s_inst = sanitize_starvell_text(goods_instruction)[:GOODS_INSTRUCTION_MAX].strip()
            clean_instruction: str | None = s_inst or None
        else:
            clean_instruction = None
        if isinstance(post_payment_message, str):
            s_post = sanitize_starvell_text(post_payment_message)[:POST_PAYMENT_MAX].strip()
            clean_post_payment: str | None = s_post or None
        else:
            clean_post_payment = None

        rus_desc: dict[str, Any] = {"description": clean_desc}
        if cat.get("isBriefDescriptionEnabled", True):
            brief_fallback = " ".join(clean_desc.split())[:80]
            rus_desc["briefDescription"] = (clean_brief or brief_fallback).strip()[:BRIEF_DESCRIPTION_MAX]
        learned_dec = self._get_learned_price_decimals(cid)
        price_str = normalize_price_for_category(price, cat, category_id=cid, max_decimals=learned_dec)
        effective_auto = bool(auto_delivery) and category_supports_auto_delivery(cat, default_when_absent=True)
        effective_instant = bool(instant_delivery) and category_supports_instant_delivery(cat, default_when_absent=True)
        payload: dict[str, Any] = {
            "type": cat.get("offerType") or "LOT",
            "categoryId": cid,
            "price": price_str,
            "isActive": bool(is_active),
            "availability": int(availability),
            "goods": list(goods or []),
            "goodsInstruction": clean_instruction,
            "tags": list(tags or []),
            "basicAttributes": basic_attributes,
            "numericAttributes": _normalize_numeric_attributes(numeric_attributes),
            "instantDelivery": effective_instant,
            "autoDelivery": effective_auto,
            "postPaymentMessage": clean_post_payment,
            "deliveryTime": _normalize_delivery_time(delivery_time),
            "descriptions": {"rus": rus_desc},
        }
        if sub_category_id is not None:
            payload["subCategoryId"] = int(sub_category_id)
        if images is not None:
            payload["images"] = list(images)
        referer = f"{self.base_url}/offers/add/{cid}"
        try:
            res = self._post("/offers/create", payload, referer=referer)
        except StarvellWebError as exc:
            limit = _extract_price_decimals_limit(exc)
            if limit is None:
                raise
            self._record_price_decimals_limit(cid, limit)
            retry_price = normalize_price_for_category(price, cat, max_decimals=limit)
            if retry_price == payload["price"]:
                raise
            payload["price"] = retry_price
            res = self._post("/offers/create", payload, referer=referer)
        self.invalidate_offers_cache(cid)
        pub_id = res.get("publicId") if isinstance(res, dict) else None
        return {
            "publicId": pub_id,
            "url": offer_url(pub_id) if pub_id else None,
            "raw": res,
        }

    def partial_update_offer(self, public_id: str, **fields: Any) -> Any:
        pid = _validate_public_id(public_id)
        payload = dict(fields)
        raw_cat_id = payload.pop("category_id", None)
        cid: int | None = None
        if raw_cat_id is not None:
            try:
                cid = int(raw_cat_id)
            except (TypeError, ValueError):
                cid = None
        has_price = "price" in payload and payload["price"] is not None
        orig_price = payload["price"] if has_price else None
        cached_cat: dict[str, Any] | None = None
        if has_price:
            if cid is not None:
                now = time.monotonic()
                with self._lock:
                    cached_entry = self._category_cache.get(cid)
                    if cached_entry is not None and (now - cached_entry[0]) < CATEGORY_CACHE_TTL:
                        cached_cat = cached_entry[1]
            learned_dec = self._get_learned_price_decimals(cid)
            payload["price"] = normalize_price_for_category(
                orig_price,
                cached_cat,
                category_id=cid,
                max_decimals=learned_dec,
            )
        if "descriptions" in payload:
            descs = _sanitize_recursive(payload["descriptions"])
            if isinstance(descs, dict):
                for entry in descs.values():
                    if isinstance(entry, dict):
                        if isinstance(entry.get("briefDescription"), str):
                            entry["briefDescription"] = entry["briefDescription"][:BRIEF_DESCRIPTION_MAX]
                        if isinstance(entry.get("description"), str):
                            entry["description"] = entry["description"][:DESCRIPTION_MAX]
            payload["descriptions"] = descs
        if "postPaymentMessage" in payload:
            val = payload["postPaymentMessage"]
            if isinstance(val, str):
                s = sanitize_starvell_text(val)[:POST_PAYMENT_MAX].strip()
                payload["postPaymentMessage"] = s or None
            else:
                payload["postPaymentMessage"] = _sanitize_recursive(val)
        if "goodsInstruction" in payload:
            val = payload["goodsInstruction"]
            if isinstance(val, str):
                s = sanitize_starvell_text(val)[:GOODS_INSTRUCTION_MAX].strip()
                payload["goodsInstruction"] = s or None
            else:
                payload["goodsInstruction"] = _sanitize_recursive(val)
        if "numeric_attributes" in payload:
            raw_num = payload.pop("numeric_attributes")
            if "numericAttributes" not in payload:
                payload["numericAttributes"] = raw_num
        if "numericAttributes" in payload and payload["numericAttributes"] is not None:
            payload["numericAttributes"] = _normalize_numeric_attributes(payload["numericAttributes"])
        if "deliveryTime" in payload:
            payload["deliveryTime"] = _normalize_delivery_time(payload["deliveryTime"])
        if "auto_delivery" in payload:
            raw_auto = payload.pop("auto_delivery")
            if "autoDelivery" not in payload:
                payload["autoDelivery"] = bool(raw_auto)
        if "instant_delivery" in payload:
            raw_instant = payload.pop("instant_delivery")
            if "instantDelivery" not in payload:
                payload["instantDelivery"] = bool(raw_instant)
        if "autoDelivery" in payload and payload["autoDelivery"] is not None:
            payload["autoDelivery"] = bool(payload["autoDelivery"])
        if "instantDelivery" in payload and payload["instantDelivery"] is not None:
            payload["instantDelivery"] = bool(payload["instantDelivery"])
        if payload.get("autoDelivery") is True and cid is not None:
            try:
                cat_for_auto = cached_cat if cached_cat is not None else self.get_category_form(cid)
            except Exception:
                cat_for_auto = None
            if not category_supports_auto_delivery(cat_for_auto, default_when_absent=True):
                payload.pop("autoDelivery", None)
                if not payload:
                    return {}
        try:
            res = self._post(f"/offers/{pid}/partial-update", payload)
            self.invalidate_offers_cache(cid, public_id=pid)
            return res
        except StarvellWebError as exc:
            if not has_price:
                raise
            limit = _extract_price_decimals_limit(exc)
            if limit is None:
                raise
            if cid is not None:
                self._record_price_decimals_limit(cid, limit)
            retry_price = normalize_price_for_category(orig_price, cached_cat, max_decimals=limit)
            if retry_price == payload["price"]:
                raise
            payload["price"] = retry_price
            res = self._post(f"/offers/{pid}/partial-update", payload)
            self.invalidate_offers_cache(cid, public_id=pid)
            return res

    def delete_offer(self, public_id: str) -> Any:
        pid = _validate_public_id(public_id)
        res = self._post(
            f"/offers/{pid}/delete",
            None,
            referer=f"{self.base_url}/account/lots",
            send_json_body=False,
        )
        self.invalidate_offers_cache(public_id=pid)
        return res

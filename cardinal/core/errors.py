"""Перевод ошибок Starvell API в спокойные понятные сообщения на русском языке."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import re
from typing import Any


class StarvellErrorCode(str, Enum):
    OFFER_LIMIT_REACHED = "OFFER_LIMIT_REACHED"
    NUMERIC_ATTR_REQUIRED = "NUMERIC_ATTR_REQUIRED"
    NUMERIC_ATTR_OUT_OF_RANGE = "NUMERIC_ATTR_OUT_OF_RANGE"
    BASIC_ATTR_INVALID = "BASIC_ATTR_INVALID"
    PRICE_PRECISION = "PRICE_PRECISION"
    PRICE_OUT_OF_RANGE = "PRICE_OUT_OF_RANGE"
    DESCRIPTION_INVALID = "DESCRIPTION_INVALID"
    SUBCATEGORY_INVALID = "SUBCATEGORY_INVALID"
    AUTH_EXPIRED = "AUTH_EXPIRED"
    NOT_FOUND = "NOT_FOUND"
    RATE_LIMITED = "RATE_LIMITED"
    TRANSIENT = "TRANSIENT"
    CONFLICT = "CONFLICT"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    VALIDATION_OTHER = "VALIDATION_OTHER"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class TranslatedStarvellError:
    code: StarvellErrorCode
    user_message: str
    recovery_hint: str
    retryable: bool
    http_status: int | None = None
    meta: dict[str, Any] = field(default_factory=dict)


_HTTP_STATUS_ARROW_RE = re.compile(r"->\s*(?:HTTP\s*)?([1-5]\d{2})(?:\b|:)", re.IGNORECASE)
_HTTP_STATUS_WORD_RE = re.compile(r"\bHTTP\s+([1-5]\d{2})\b", re.IGNORECASE)

# Очистка идентификаторов, URL, путей и ISO-дат перед извлечением числовых диапазонов
_URL_STRIP_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_HTTP_PATH_STRIP_RE = re.compile(
    r"(?:\b(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+/\S+|(?<!\w)/(?:offers|v1|api|account|images)/\S+)",
    re.IGNORECASE,
)
_UUID_STRIP_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_ISO_DATE_STRIP_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?\b"
)

_OFFER_LIMIT_RE = re.compile(
    r"максимальн\w*\s+количеств\w*\s+лот|maxlotcount|max_lot_count|max\s*offers|превышен\s+лимит\s+лот",
    re.IGNORECASE,
)

_PRICE_PRECISION_RE = re.compile(
    r"(?:цифр\w*[^\n]{0,20}после\s+запятой|после\s+запятой[^\n]{0,20}цифр"
    r"|(?:цен\w*|price)[^\n]{0,40}decimal\w*"
    r"|decimal\s*(?:places?|digits?)[^\n]{0,40}(?:цен\w*|price))",
    re.IGNORECASE,
)
_PRICE_PRECISION_NUM_RE = re.compile(
    r"(?:не\s+более\s+(\d+)\s+цифр\w*\s+после\s+запятой"
    r"|(\d+)\s+цифр\w*\s+после\s+запятой"
    r"|(?:max(?:imum)?|at\s+most|up\s+to)\s+(\d+)\s+decimal"
    r"|(\d+)\s+decimal\s*(?:places?|digits?))",
    re.IGNORECASE,
)

_RANGE_TRIGGER_RE = re.compile(
    r"не\s+менее|не\s+более|диапазон|out\s+of\s+range|\bminimum\b|\bmaximum\b|\bmin\b|\bmax\b"
    r"|(?<![A-Za-zА-Яа-яЁё])от\s*\d+(?:[.,]\d+)?\s+до\s*\d+(?:[.,]\d+)?",
    re.IGNORECASE,
)
_NUMERIC_CONTEXT_RE = re.compile(
    r"зв[её]зд|числов\w*\s+(?:атрибут|параметр|значен)|numericattributes|numeric_attributes|\bnumeric\b",
    re.IGNORECASE,
)
_MIN_NUM_RE = re.compile(
    r"(?:не\s+менее|(?<![A-Za-zА-Яа-яЁё])от\b|\bminimum\b|\bmin(?:\s+value)?\s*[:=]?)\s*(\d+(?:[.,]\d+)?)",
    re.IGNORECASE,
)
_MAX_NUM_RE = re.compile(
    r"(?:не\s+более|(?<![A-Za-zА-Яа-яЁё])до\b|\bmaximum\b|\bmax(?:\s+value)?\s*[:=]?)\s*(\d+(?:[.,]\d+)?)",
    re.IGNORECASE,
)
_RANGE_PAIR_RE = re.compile(
    r"(?:(?<![A-Za-zА-Яа-яЁё0-9])от\s*(\d+(?:[.,]\d+)?)\s+до\s*(\d+(?:[.,]\d+)?)(?![A-Za-zА-Яа-яЁё0-9])"
    r"|(?<![A-Za-z0-9-])(\d+(?:[.,]\d+)?)\s*[-–—]\s*(\d+(?:[.,]\d+)?)(?![A-Za-z0-9-]))",
    re.IGNORECASE,
)

_NUMERIC_ATTR_WORD_RE = re.compile(
    r"numericattributes|numeric_attributes|числов\w*\s+(?:атрибут|параметр)|количеств\w*\s+зв|зв[её]зд|\bnumeric\b",
    re.IGNORECASE,
)
_ATTR_REQUIRED_RE = re.compile(
    r"обязател|не\s+указан|\brequired\b|\bmissing\b|must\s+be\s+provided|отсутств",
    re.IGNORECASE,
)

_PRICE_WORD_RE = re.compile(r"\bцен[ауеы]?\b|\bprice\b", re.IGNORECASE)
_PRICE_RANGE_RE = re.compile(
    r"минимальн|максимальн|меньше|больше|\brange\b|\bpositive\b|положительн|некорректн|пуст",
    re.IGNORECASE,
)

_DESCRIPTION_INVALID_RE = re.compile(
    r"(?:(?:описан\w*|заголов\w*|текст\w*|brief|description|title)[^\n]{0,60}"
    r"(?:длин\w*|запрещ\w*|недопустим\w*|пуст\w*|invalid|too\s+long|max\s*length|limit)"
    r"|(?:длин\w*|запрещ\w*|недопустим\w*|пуст\w*|invalid|too\s+long)[^\n]{0,60}"
    r"(?:описан\w*|заголов\w*|текст\w*|brief|description|title)"
    r"|briefdescription|postpaymentmessage|goodsinstruction)",
    re.IGNORECASE,
)

_SUBCATEGORY_INVALID_RE = re.compile(
    r"подкатегор|subcategory|sub_category",
    re.IGNORECASE,
)

_BASIC_ATTR_INVALID_RE = re.compile(
    r"атрибут|фильтр|опци|attribute|option",
    re.IGNORECASE,
)

_DELIVERY_TIME_RE = re.compile(
    r"deliverytime|delivery_time|время\s+доставки",
    re.IGNORECASE,
)

_IMAGE_PAYLOAD_RE = re.compile(
    r"размер\s+изображен|поддерживаются\s+только\s+изображен|пустой\s+файл\s+изображен"
    r"|payload\s+too\s+large|unsupported\s+media\s+type|file\s+too\s+large|invalid\s+image",
    re.IGNORECASE,
)

_AUTH_EXPIRED_RE = re.compile(
    r"сесси|cookie|куки|unauthorized|авториз|starvell_session|starvell_sid|\bsession\b"
    r"|api[_ -]?key|недействительн\w*\s+ключ|invalid\s+api\s+key",
    re.IGNORECASE,
)

_NOT_FOUND_RE = re.compile(
    r"не\s+найден|not\s+found",
    re.IGNORECASE,
)

_RATE_LIMITED_RE = re.compile(
    r"too\s+many\s+requests|rate\s*limit|слишком\s+много|лимит\s+запрос",
    re.IGNORECASE,
)

_TRANSIENT_RE = re.compile(
    r"timeout|connectionerror|readtimeout|connecttimeout|timed\s*out"
    r"|temporarily\s+unavailable|bad\s+gateway|service\s+unavailable|gateway\s+timeout"
    r"|connection\s+reset|connection\s+aborted|remote\s+disconnected"
    r"|sslerror|proxyerror|chunkedencodingerror|nameresolutionerror|maxretryerror"
    r"|brokenpipeerror|connectionrefusederror|network_error|httperror"
    r"|некорректный\s+ответ\s+страницы|неожиданный\s+html-ответ|отсутствует\s+__next_data__",
    re.IGNORECASE,
)


def _strip_ids_and_dates(text: str) -> str:
    s = _URL_STRIP_RE.sub(" ", text)
    s = _HTTP_PATH_STRIP_RE.sub(" ", s)
    s = _UUID_STRIP_RE.sub(" ", s)
    s = _ISO_DATE_STRIP_RE.sub(" ", s)
    return s


def _parse_number(raw: str) -> int | float:
    cleaned = raw.replace(",", ".").strip()
    if "." in cleaned:
        val = float(cleaned)
        return int(val) if val.is_integer() else val
    return int(cleaned)


def _is_seller_api_error(exc: BaseException | str) -> bool:
    return isinstance(exc, BaseException) and type(exc).__name__ == "SellerApiError"


def _extract_payload_parts(obj: Any, parts: list[str], depth: int = 0) -> None:
    if depth > 3 or obj is None:
        return
    if isinstance(obj, str):
        if obj:
            parts.append(obj)
        return
    if isinstance(obj, dict):
        for key in ("message", "error", "detail", "code", "field", "errors"):
            val = obj.get(key)
            if val is not None:
                _extract_payload_parts(val, parts, depth + 1)
        return
    if isinstance(obj, list):
        for item in obj:
            _extract_payload_parts(item, parts, depth + 1)
        return


def _collect_error_text(exc: BaseException | str) -> str:
    parts: list[str] = []
    if isinstance(exc, BaseException):
        cls_name = type(exc).__name__
        if cls_name:
            parts.append(cls_name)
        msg = str(exc)
        if msg:
            parts.append(msg)
        payload = getattr(exc, "payload", None)
        if payload is not None:
            _extract_payload_parts(payload, parts, depth=0)
    else:
        parts.append(str(exc or ""))
    return " | ".join(p for p in parts if p)


def _extract_http_status(exc: BaseException | str, text: str) -> int | None:
    if isinstance(exc, BaseException):
        for attr in ("http_status", "status"):
            val = getattr(exc, attr, None)
            if isinstance(val, int) and not isinstance(val, bool) and 100 <= val <= 599:
                return val
    m = _HTTP_STATUS_ARROW_RE.search(text)
    if m:
        return int(m.group(1))
    m = _HTTP_STATUS_WORD_RE.search(text)
    if m:
        return int(m.group(1))
    return None


def _auth_error_result(exc: BaseException | str, http_status: int | None) -> TranslatedStarvellError:
    if _is_seller_api_error(exc):
        return TranslatedStarvellError(
            code=StarvellErrorCode.AUTH_EXPIRED,
            user_message="Недействительный API-ключ Starvell. Проверьте STARVELL_API_KEY в Настройках.",
            recovery_hint="Проверьте STARVELL_API_KEY в Настройках → Технический раздел.",
            retryable=False,
            http_status=http_status,
        )
    return TranslatedStarvellError(
        code=StarvellErrorCode.AUTH_EXPIRED,
        user_message="Сессия Starvell истекла. Обновите куки в Настройках → Технический раздел.",
        recovery_hint="Обновите куки session и sid в Настройках → Технический раздел.",
        retryable=False,
        http_status=http_status,
    )


def translate_starvell_error(exc: BaseException | str) -> TranslatedStarvellError:
    """Классифицирует ошибку Starvell и возвращает спокойное сообщение на русском языке."""
    if isinstance(exc, BaseException):
        existing = getattr(exc, "translated", None)
        if isinstance(existing, TranslatedStarvellError):
            return existing

    text = _collect_error_text(exc)
    http_status = _extract_http_status(exc, text)

    # 1. Явные статусы авторизации / rate limit / timeout / conflict / payload / 5xx
    if http_status in (401, 403):
        return _auth_error_result(exc, http_status)
    if http_status == 408:
        return TranslatedStarvellError(
            code=StarvellErrorCode.TRANSIENT,
            user_message="Превышено время ожидания ответа Starvell. Повторите попытку.",
            recovery_hint="Повторите операцию позже — это временный сетевой сбой.",
            retryable=True,
            http_status=http_status,
        )
    if http_status == 409:
        return TranslatedStarvellError(
            code=StarvellErrorCode.CONFLICT,
            user_message="Конфликт состояния объекта на Starvell. Обновите данные и повторите попытку.",
            recovery_hint="Обновите список лотов или статус заказа и попробуйте снова.",
            retryable=False,
            http_status=http_status,
        )
    if http_status in (413, 415):
        return TranslatedStarvellError(
            code=StarvellErrorCode.PAYLOAD_TOO_LARGE,
            user_message="Изображение превышает допустимый размер или имеет неподдерживаемый формат (JPEG/PNG).",
            recovery_hint="Используйте изображение JPEG или PNG размером до 5 МБ.",
            retryable=False,
            http_status=http_status,
        )
    if http_status == 429:
        return TranslatedStarvellError(
            code=StarvellErrorCode.RATE_LIMITED,
            user_message="Starvell временно ограничил частоту запросов. Попробуйте через пару секунд.",
            recovery_hint="Повторите попытку через несколько секунд.",
            retryable=True,
            http_status=http_status,
        )
    if http_status is not None and 500 <= http_status <= 599:
        return TranslatedStarvellError(
            code=StarvellErrorCode.TRANSIENT,
            user_message="Сервер Starvell временно недоступен. Повторите попытку чуть позже.",
            recovery_hint="Повторите операцию позже — это временный сбой сервера.",
            retryable=True,
            http_status=http_status,
        )

    # 2. Специфичные ошибки валидации и бизнес-правил Starvell
    if _OFFER_LIMIT_RE.search(text):
        return TranslatedStarvellError(
            code=StarvellErrorCode.OFFER_LIMIT_REACHED,
            user_message="В этом разделе уже есть ваш лот (возможно, в неактивных).",
            recovery_hint="Проверьте активные и неактивные лоты раздела или обновите существующий.",
            retryable=False,
            http_status=http_status,
        )

    if _PRICE_PRECISION_RE.search(text):
        meta: dict[str, Any] = {}
        pm = _PRICE_PRECISION_NUM_RE.search(text)
        if pm:
            for grp in pm.groups():
                if grp is not None:
                    meta["max_decimals"] = int(grp)
                    break
        return TranslatedStarvellError(
            code=StarvellErrorCode.PRICE_PRECISION,
            user_message="Недопустимое число знаков после запятой в цене для этой категории.",
            recovery_hint="Округлите цену до допустимого числа знаков после запятой.",
            retryable=False,
            http_status=http_status,
            meta=meta,
        )

    clean_range_text = _strip_ids_and_dates(text)
    if _RANGE_TRIGGER_RE.search(clean_range_text) and _NUMERIC_CONTEXT_RE.search(clean_range_text):
        meta = {}
        rp = _RANGE_PAIR_RE.search(clean_range_text)
        if rp:
            g1, g2, g3, g4 = rp.groups()
            if g1 is not None and g2 is not None:
                meta["min"] = _parse_number(g1)
                meta["max"] = _parse_number(g2)
            elif g3 is not None and g4 is not None:
                meta["min"] = _parse_number(g3)
                meta["max"] = _parse_number(g4)
        if "min" not in meta:
            mn = _MIN_NUM_RE.search(clean_range_text)
            if mn:
                meta["min"] = _parse_number(mn.group(1))
        if "max" not in meta:
            mx = _MAX_NUM_RE.search(clean_range_text)
            if mx:
                meta["max"] = _parse_number(mx.group(1))

        if "min" in meta and "max" in meta:
            msg = (
                f"Указанное числовое значение выходит за допустимый диапазон "
                f"(от {meta['min']} до {meta['max']})."
            )
        elif "min" in meta:
            msg = f"Указанное числовое значение меньше минимально допустимого ({meta['min']})."
        elif "max" in meta:
            msg = f"Указанное числовое значение превышает максимально допустимое ({meta['max']})."
        else:
            msg = "Указанное числовое значение выходит за допустимый диапазон раздела."

        return TranslatedStarvellError(
            code=StarvellErrorCode.NUMERIC_ATTR_OUT_OF_RANGE,
            user_message=msg,
            recovery_hint="Укажите числовое значение в допустимых пределах раздела.",
            retryable=False,
            http_status=http_status,
            meta=meta,
        )

    if _NUMERIC_ATTR_WORD_RE.search(text) and _ATTR_REQUIRED_RE.search(text):
        return TranslatedStarvellError(
            code=StarvellErrorCode.NUMERIC_ATTR_REQUIRED,
            user_message="Не указан обязательный числовой параметр раздела.",
            recovery_hint="Укажите обязательный числовой параметр и повторите попытку.",
            retryable=False,
            http_status=http_status,
        )

    if _PRICE_WORD_RE.search(text) and _PRICE_RANGE_RE.search(text):
        return TranslatedStarvellError(
            code=StarvellErrorCode.PRICE_OUT_OF_RANGE,
            user_message="Цена выходит за допустимый диапазон Starvell.",
            recovery_hint="Укажите цену в допустимых пределах категории.",
            retryable=False,
            http_status=http_status,
        )

    if _IMAGE_PAYLOAD_RE.search(text):
        return TranslatedStarvellError(
            code=StarvellErrorCode.PAYLOAD_TOO_LARGE,
            user_message="Изображение превышает допустимый размер или имеет неподдерживаемый формат (JPEG/PNG).",
            recovery_hint="Используйте изображение JPEG или PNG размером до 5 МБ.",
            retryable=False,
            http_status=http_status,
        )

    if _DELIVERY_TIME_RE.search(text):
        return TranslatedStarvellError(
            code=StarvellErrorCode.VALIDATION_OTHER,
            user_message="Некорректно указано время доставки лота.",
            recovery_hint="Проверьте интервал и единицы измерения времени доставки.",
            retryable=False,
            http_status=http_status,
        )

    if _DESCRIPTION_INVALID_RE.search(text):
        return TranslatedStarvellError(
            code=StarvellErrorCode.DESCRIPTION_INVALID,
            user_message="Текст лота содержит недопустимые символы или превышает лимит длины.",
            recovery_hint="Сократите текст лота и уберите ссылки или упоминания сторонних площадок.",
            retryable=False,
            http_status=http_status,
        )

    if _SUBCATEGORY_INVALID_RE.search(text):
        return TranslatedStarvellError(
            code=StarvellErrorCode.SUBCATEGORY_INVALID,
            user_message="Раздел Starvell изменился. Повторите попытку.",
            recovery_hint="Обновите схему категории и выберите актуальный подраздел.",
            retryable=False,
            http_status=http_status,
        )

    if _BASIC_ATTR_INVALID_RE.search(text):
        return TranslatedStarvellError(
            code=StarvellErrorCode.BASIC_ATTR_INVALID,
            user_message="Параметры раздела Starvell изменились. Повторите попытку.",
            recovery_hint="Обновите параметры категории и повторите операцию.",
            retryable=False,
            http_status=http_status,
        )

    # 3. Текстовые/статусные ошибки сессии, 404, лимита запросов и сети
    if _AUTH_EXPIRED_RE.search(text):
        return _auth_error_result(exc, http_status)

    if http_status == 404 or _NOT_FOUND_RE.search(text):
        return TranslatedStarvellError(
            code=StarvellErrorCode.NOT_FOUND,
            user_message="Запрошенный объект не найден на Starvell.",
            recovery_hint="Проверьте, что объект ещё существует на Starvell, и обновите данные.",
            retryable=False,
            http_status=http_status,
        )

    if _RATE_LIMITED_RE.search(text):
        return TranslatedStarvellError(
            code=StarvellErrorCode.RATE_LIMITED,
            user_message="Starvell временно ограничил частоту запросов. Попробуйте через пару секунд.",
            recovery_hint="Повторите попытку через несколько секунд.",
            retryable=True,
            http_status=http_status,
        )

    if _TRANSIENT_RE.search(text):
        return TranslatedStarvellError(
            code=StarvellErrorCode.TRANSIENT,
            user_message="Сервер Starvell временно недоступен. Повторите попытку чуть позже.",
            recovery_hint="Повторите операцию позже — это временный сетевой сбой.",
            retryable=True,
            http_status=http_status,
        )

    # 4. Прочие 400 / 422 и fallback
    if http_status in (400, 422):
        return TranslatedStarvellError(
            code=StarvellErrorCode.VALIDATION_OTHER,
            user_message="Starvell отклонил параметры запроса. Проверьте цену и настройки раздела.",
            recovery_hint="Проверьте цену, описание и параметры категории.",
            retryable=False,
            http_status=http_status,
        )

    return TranslatedStarvellError(
        code=StarvellErrorCode.UNKNOWN,
        user_message="Не удалось выполнить операцию. Попробуйте снова.",
        recovery_hint="Повторите попытку; при повторении проверьте соединение и сессию.",
        retryable=False,
        http_status=http_status,
    )


def format_user_error(exc: BaseException | str, *, include_hint: bool = False) -> str:
    """Возвращает короткое спокойное сообщение об ошибке для показа пользователю в Telegram."""
    tr = translate_starvell_error(exc)
    if include_hint and tr.recovery_hint and tr.recovery_hint not in tr.user_message:
        return f"{tr.user_message} {tr.recovery_hint}"
    return tr.user_message

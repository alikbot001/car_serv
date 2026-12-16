"""Движок Telegram Bot API 10.2+ Rich Messages (sendRichMessage / editMessageText) и кэш file_id."""
from __future__ import annotations

import hashlib
import html as _html
import json
import logging
import re
import sys
import threading
import time
from collections import OrderedDict
from types import SimpleNamespace
from typing import Any, Sequence

log = logging.getLogger("starvell.ui_kit")

VALID_STYLES: frozenset[str] = frozenset({"primary", "success", "danger"})
_TG_CAPTION_LIMIT = 1024


def _redact_secrets(text: str) -> str:
    fn = _kit_attr("_redact_secrets")
    if callable(fn):
        return fn(text)
    return str(text)


def _kit_mod() -> Any:
    return sys.modules.get("cardinal.tg_ui.kit")


def _kit_attr(name: str, default: Any = None) -> Any:
    mod = _kit_mod()
    if mod is not None and hasattr(mod, name):
        return getattr(mod, name)
    return default


def _answer_cb(*args: Any, **kwargs: Any) -> Any:
    return _kit_attr("_answer_cb")(*args, **kwargs)


def _delete_msg(*args: Any, **kwargs: Any) -> Any:
    return _kit_attr("_delete_msg")(*args, **kwargs)


def _is_style_rejection(*args: Any, **kwargs: Any) -> Any:
    return _kit_attr("_is_style_rejection")(*args, **kwargs)


def _remember_msg_kind(*args: Any, **kwargs: Any) -> Any:
    return _kit_attr("_remember_msg_kind")(*args, **kwargs)


def _get_msg_kind(*args: Any, **kwargs: Any) -> Any:
    return _kit_attr("_get_msg_kind")(*args, **kwargs)


def _forget_msg_kind(*args: Any, **kwargs: Any) -> Any:
    return _kit_attr("_forget_msg_kind")(*args, **kwargs)


def is_photo_message(*args: Any, **kwargs: Any) -> Any:
    return _kit_attr("is_photo_message")(*args, **kwargs)


def safe_edit_text(*args: Any, **kwargs: Any) -> Any:
    return _kit_attr("safe_edit_text")(*args, **kwargs)


def send_or_edit_card(*args: Any, **kwargs: Any) -> Any:
    return _kit_attr("send_or_edit_card")(*args, **kwargs)


def strip_markup_styles(*args: Any, **kwargs: Any) -> Any:
    return _kit_attr("strip_markup_styles")(*args, **kwargs)


def truncate_tg_html(*args: Any, **kwargs: Any) -> Any:
    return _kit_attr("truncate_tg_html")(*args, **kwargs)

# ============================================================================
# Telegram Bot API 10.2+ Rich Messages Engine (sendRichMessage / editMessageText)
# ============================================================================

_RICH_VALID_ALIGNS: frozenset[str] = frozenset({"left", "right", "center"})
_RICH_IMG_TAG_RE = re.compile(r"<img\b[^>]*?/?>\s*", re.IGNORECASE)
_RICH_HR_TAG_RE = re.compile(r"<hr\b[^>]*?/?>", re.IGNORECASE)
_RICH_PRE_BLOCK_RE = re.compile(r"<pre\b[^>]*>.*?</pre>", re.IGNORECASE | re.DOTALL)
_RICH_BR_TAG_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_RICH_BR_NL_DEDUP_RE = re.compile(r"(?:<br\s*/?>[ \t]*\n|\n[ \t]*<br\s*/?>)", re.IGNORECASE)
_RICH_NL_BEFORE_BLOCK_RE = re.compile(
    r"\n+(?=[ \t]*(?:</?(?:blockquote|table|thead|tbody|tfoot|tr|td|th|hr|img|p)\b[^>]*>|\x00PRE_\d+\x00))",
    re.IGNORECASE,
)
_RICH_NL_AFTER_BLOCK_RE = re.compile(
    r"(</?(?:blockquote|table|thead|tbody|tfoot|tr|td|th|hr|img|p)\b[^>]*>|\x00PRE_\d+\x00)[ \t]*\n+",
    re.IGNORECASE,
)
_RICH_TABLE_RE = re.compile(r"<table\b[^>]*>(.*?)</table>", re.IGNORECASE | re.DOTALL)
_RICH_TR_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.IGNORECASE | re.DOTALL)
_RICH_CELL_RE = re.compile(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", re.IGNORECASE | re.DOTALL)
_RICH_LEFTOVER_TAG_RE = re.compile(
    r"</?(?:table|thead|tbody|tfoot|tr|td|th|hr|img|br)\b[^>]*>", re.IGNORECASE
)
_RICH_MULTI_NL_RE = re.compile(r"\n{3,}")

_TG_RICH_TIMEOUT_SEC = 15
_TG_RICH_SESSION_LOCK = threading.Lock()
_TG_RICH_SESSION: Any = None

_TG_FILE_ID_CACHE_LOCK = threading.RLock()
_TG_FILE_ID_CACHE_MAX = 128
_TG_FILE_ID_CACHE: OrderedDict[tuple[str, str], str] = OrderedDict()

_RICH_API_UNSUPPORTED_LOCK = threading.RLock()
_RICH_API_UNSUPPORTED_MAX = 32
_RICH_API_UNSUPPORTED_TTL_SEC = 6.0 * 3600.0
_RICH_API_UNSUPPORTED_UNTIL: dict[str, float] = {}


def _is_rich_api_unsupported(token: str) -> bool:
    if not token:
        return False
    now = time.monotonic()
    with _RICH_API_UNSUPPORTED_LOCK:
        until = _RICH_API_UNSUPPORTED_UNTIL.get(token)
        if until is None:
            return False
        if now < until:
            return True
        _RICH_API_UNSUPPORTED_UNTIL.pop(token, None)
        return False


def _mark_rich_api_unsupported(token: str, ttl_sec: float = _RICH_API_UNSUPPORTED_TTL_SEC) -> None:
    if not token:
        return
    now = time.monotonic()
    until = now + max(1.0, float(ttl_sec))
    with _RICH_API_UNSUPPORTED_LOCK:
        _RICH_API_UNSUPPORTED_UNTIL[token] = until
        if len(_RICH_API_UNSUPPORTED_UNTIL) > _RICH_API_UNSUPPORTED_MAX:
            expired = [k for k, v in _RICH_API_UNSUPPORTED_UNTIL.items() if v <= now]
            for k in expired:
                _RICH_API_UNSUPPORTED_UNTIL.pop(k, None)
            while len(_RICH_API_UNSUPPORTED_UNTIL) > _RICH_API_UNSUPPORTED_MAX:
                oldest_key = next(iter(_RICH_API_UNSUPPORTED_UNTIL))
                _RICH_API_UNSUPPORTED_UNTIL.pop(oldest_key, None)


def _is_rich_unsupported_error(err_desc: str, *, method: str = "") -> bool:
    low = (err_desc or "").strip().lower()
    if not low:
        return False
    if any(tok in low for tok in ("sendrichmessage", "rich_message")):
        return True
    if any(
        tok in low
        for tok in (
            "message is not modified",
            "message to edit not found",
            "message can't be edited",
            "chat not found",
            "user not found",
            "too many requests",
            "retry after",
            "flood",
        )
    ) or bool(re.search(r"(?<![a-z])message not found", low)):
        return False
    if low in ("not found", "http 404", "http 405", "method not allowed"):
        return True
    if any(
        tok in low
        for tok in (
            "not found: method",
            "method not found",
            "unknown method",
            "method not allowed",
            "unsupported method",
            "rich_message",
            "sendrichmessage",
            "message text is empty",
            "text is empty",
            'field "text"',
            'parameter "text"',
            "required parameter",
            "unknown field",
            "unsupported field",
            "unexpected field",
            "http 404",
            "http 405",
        )
    ):
        return True
    if method == "sendRichMessage" and (
        "bad request" in low and ("not found" in low or "unsupported" in low or "invalid method" in low)
    ):
        return True
    return False


def _tg_file_id_key(bot: Any, photo_bytes: bytes | None) -> tuple[str, str] | None:
    if not photo_bytes or not isinstance(photo_bytes, (bytes, bytearray)):
        return None
    tok = _get_real_bot_token(bot)
    if tok is None:
        return None
    return (tok.split(":", 1)[0], hashlib.sha256(photo_bytes).hexdigest())


def _tg_file_id_get(key: tuple[str, str] | None) -> str | None:
    if key is None:
        return None
    with _TG_FILE_ID_CACHE_LOCK:
        val = _TG_FILE_ID_CACHE.get(key)
        if val is not None:
            _TG_FILE_ID_CACHE.move_to_end(key)
        return val


def _tg_file_id_set(key: tuple[str, str] | None, file_id: str | None) -> None:
    if key is None or not file_id or not isinstance(file_id, str):
        return
    with _TG_FILE_ID_CACHE_LOCK:
        _TG_FILE_ID_CACHE[key] = file_id
        _TG_FILE_ID_CACHE.move_to_end(key)
        while len(_TG_FILE_ID_CACHE) > _TG_FILE_ID_CACHE_MAX:
            _TG_FILE_ID_CACHE.popitem(last=False)


def _tg_file_id_evict(key: tuple[str, str] | None) -> None:
    if key is None:
        return
    with _TG_FILE_ID_CACHE_LOCK:
        _TG_FILE_ID_CACHE.pop(key, None)


def _extract_tg_file_id(res: Any) -> str | None:
    """Извлекает file_id наибольшего фото из ответа Telegram (Message, dict, Bot API 10.2+ rich_message)."""
    if res is None or isinstance(res, bool):
        return None

    def _from_photo_list(photos: Any) -> str | None:
        if isinstance(photos, (list, tuple)) and photos:
            last = photos[-1]
            if isinstance(last, dict):
                fid = last.get("file_id")
                return fid if isinstance(fid, str) and fid else None
            fid = getattr(last, "file_id", None)
            return fid if isinstance(fid, str) and fid else None
        return None

    def _from_media_container(media_obj: Any) -> str | None:
        if media_obj is None:
            return None
        if isinstance(media_obj, (list, tuple)):
            for item in media_obj:
                fid = _from_media_container(item)
                if fid:
                    return fid
            return None
        if isinstance(media_obj, dict):
            fid = _from_photo_list(media_obj.get("photo"))
            if fid:
                return fid
            direct = media_obj.get("file_id")
            if isinstance(direct, str) and direct:
                return direct
            nested = media_obj.get("media")
            if nested is not None and nested is not media_obj:
                return _from_media_container(nested)
            return None
        fid = _from_photo_list(getattr(media_obj, "photo", None))
        if fid:
            return fid
        direct = getattr(media_obj, "file_id", None)
        if isinstance(direct, str) and direct:
            return direct
        nested = getattr(media_obj, "media", None)
        if nested is not None and nested is not media_obj:
            return _from_media_container(nested)
        return None

    if isinstance(res, dict):
        fid = _from_photo_list(res.get("photo"))
        if fid:
            return fid
        rm = res.get("rich_message")
        if isinstance(rm, dict):
            fid = _from_media_container(rm.get("media"))
            if fid:
                return fid
        return _from_media_container(res.get("media"))

    fid = _from_photo_list(getattr(res, "photo", None))
    if fid:
        return fid
    rm = getattr(res, "rich_message", None)
    if rm is not None:
        rm_media = rm.get("media") if isinstance(rm, dict) else getattr(rm, "media", None)
        fid = _from_media_container(rm_media)
        if fid:
            return fid
    return _from_media_container(getattr(res, "media", None))


def _is_stale_file_id_error(err_low: str) -> bool:
    return (
        "wrong file identifier" in err_low
        or "wrong remote file identifier" in err_low
        or "file_id" in err_low
        or "invalid file" in err_low
        or "bad file" in err_low
        or "failed to get http url content" in err_low
    )


def _normalize_rich_html_newlines(html: str) -> str:
    """Нормализует \n -> <br/> для Telegram Rich Message HTML без порчи <pre> и блочных тегов."""
    if not html:
        return ""
    text = str(html).replace("\r\n", "\n").replace("\r", "\n")
    pre_blocks: list[str] = []

    def _stash_pre(m: re.Match[str]) -> str:
        idx = len(pre_blocks)
        pre_blocks.append(m.group(0))
        return f"\x00PRE_{idx}\x00"

    text = _RICH_PRE_BLOCK_RE.sub(_stash_pre, text)
    while True:
        deduped = _RICH_BR_NL_DEDUP_RE.sub("<br/>", text)
        if deduped == text:
            break
        text = deduped
    text = _RICH_NL_BEFORE_BLOCK_RE.sub("", text)
    text = _RICH_NL_AFTER_BLOCK_RE.sub(r"\1", text)
    text = _RICH_MULTI_NL_RE.sub("\n\n", text)
    text = text.replace("\n", "<br/>")
    for idx, block in enumerate(pre_blocks):
        text = text.replace(f"\x00PRE_{idx}\x00", block)
    return text


def rich_divider() -> str:
    """Возвращает нативный горизонтальный разделитель для Telegram Rich Message."""
    return "<hr/>"


def rich_kv_table(rows: Sequence[tuple[str, str]]) -> str:
    """Строит компактную 2-колоночную таблицу ключ-значение (<table compact>) для Rich Message."""
    if not rows:
        return ""
    tr_parts: list[str] = []
    for row in rows:
        if not row:
            continue
        label = "" if row[0] is None else str(row[0])
        value = "" if (len(row) < 2 or row[1] is None) else str(row[1])
        tr_parts.append(f'<tr><td align="left">{label}</td><td align="right">{value}</td></tr>')
    if not tr_parts:
        return ""
    return "<table compact>" + "".join(tr_parts) + "</table>"


def rich_data_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    *,
    alignments: Sequence[str] | None = None,
    striped: bool = True,
    bordered: bool = False,
    compact: bool = True,
) -> str:
    """Строит структурированную таблицу данных с заголовком для Telegram Bot API 10.2+ Rich Message."""
    if not rows:
        return ""
    attrs: list[str] = []
    if striped:
        attrs.append("striped")
    if bordered:
        attrs.append("bordered")
    if compact:
        attrs.append("compact")
    open_tag = f"<table {' '.join(attrs)}>" if attrs else "<table>"

    def _col_align(idx: int) -> str:
        if alignments is not None and idx < len(alignments):
            cand = str(alignments[idx] or "").strip().lower()
            if cand in _RICH_VALID_ALIGNS:
                return cand
        return "left" if idx == 0 else "right"

    tr_parts: list[str] = []
    if headers:
        hdr_cells: list[str] = []
        for idx, h in enumerate(headers):
            h_str = "" if h is None else str(h)
            align = _col_align(idx)
            if h_str:
                hdr_cells.append(f'<td align="{align}"><b>{h_str}</b></td>')
            else:
                hdr_cells.append(f'<td align="{align}"></td>')
        tr_parts.append("<tr>" + "".join(hdr_cells) + "</tr>")

    for raw_row in rows:
        row_cells: list[str] = []
        for idx, cell in enumerate(raw_row):
            c_str = "" if cell is None else str(cell)
            align = _col_align(idx)
            row_cells.append(f'<td align="{align}">{c_str}</td>')
        tr_parts.append("<tr>" + "".join(row_cells) + "</tr>")

    return open_tag + "".join(tr_parts) + "</table>"


def _convert_rich_table_to_plain(match: re.Match[str]) -> str:
    body = match.group(1) or ""
    parsed_rows: list[list[str]] = []
    for tr_m in _RICH_TR_RE.finditer(body):
        tr_inner = tr_m.group(1) or ""
        cells = [
            _RICH_LEFTOVER_TAG_RE.sub("", c_m.group(1) or "").strip()
            for c_m in _RICH_CELL_RE.finditer(tr_inner)
        ]
        if any(cells):
            parsed_rows.append(cells)
    if not parsed_rows:
        return ""

    max_cols = max(len(r) for r in parsed_rows)
    lines: list[str] = []
    if max_cols == 2:
        for r in parsed_rows:
            left = r[0] if len(r) > 0 else ""
            right = r[1] if len(r) > 1 else ""
            if left and right:
                sep = " " if left.endswith(":") else ": "
                lines.append(f"• {left}{sep}{right}")
            elif left or right:
                lines.append(f"• {left or right}")
    else:
        for r in parsed_rows:
            non_empty = [c for c in r if c]
            if non_empty:
                lines.append(" · ".join(non_empty))

    if not lines:
        return ""
    return "\n<blockquote>" + "\n".join(lines) + "</blockquote>\n"


def rich_to_plain_html(rich_html: str) -> str:
    """Конвертирует Rich Message HTML (<img>, <hr/>, <table>) в валидный legacy Telegram HTML (<= 4096)."""
    if not rich_html:
        return ""
    text = str(rich_html)
    text = _RICH_IMG_TAG_RE.sub("", text)
    text = _RICH_TABLE_RE.sub(_convert_rich_table_to_plain, text)
    text = _RICH_HR_TAG_RE.sub("\n", text)
    text = _RICH_BR_TAG_RE.sub("\n", text)
    text = _RICH_LEFTOVER_TAG_RE.sub("", text)
    text = _RICH_MULTI_NL_RE.sub("\n\n", text).strip()
    return truncate_tg_html(text, 4096)


def _get_tg_rich_session() -> Any:
    """Возвращает переиспользуемый пул requests.Session для Bot API 10.2+ без утечек сокетов."""
    global _TG_RICH_SESSION
    if _TG_RICH_SESSION is not None:
        return _TG_RICH_SESSION
    with _TG_RICH_SESSION_LOCK:
        if _TG_RICH_SESSION is None:
            import requests
            from requests.adapters import HTTPAdapter

            sess = requests.Session()
            adapter = HTTPAdapter(pool_connections=4, pool_maxsize=16)
            sess.mount("https://", adapter)
            sess.mount("http://", adapter)
            _TG_RICH_SESSION = sess
        return _TG_RICH_SESSION


def _get_real_bot_token(bot: Any) -> str | None:
    """Возвращает реальный Telegram Bot API токен или None для mock/dummy/test ботов."""
    if bot is None:
        return None
    mod = getattr(type(bot), "__module__", "") or ""
    if mod.startswith("unittest.mock"):
        return None
    token = getattr(bot, "token", None)
    if not isinstance(token, str):
        return None
    tok = token.strip()
    if not tok or ":" not in tok:
        return None
    low = tok.lower()
    if any(marker in low for marker in ("dummy", "test", "fake", "mock")):
        return None
    bot_id_part, secret_part = tok.split(":", 1)
    if not bot_id_part.isdigit() or not secret_part.strip():
        return None
    return tok


def _serialize_reply_markup_dict(reply_markup: Any) -> dict[str, Any] | None:
    """Сериализует InlineKeyboardMarkup в dict с сохранением Bot API 9.4+ style/icon/copy_text."""
    if reply_markup is None:
        return None
    if isinstance(reply_markup, dict):
        return reply_markup
    if isinstance(reply_markup, str):
        try:
            parsed = json.loads(reply_markup)
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            return None
    rows = getattr(reply_markup, "keyboard", None)
    if isinstance(rows, (list, tuple)):
        kb: list[list[dict[str, Any]]] = []
        for row in rows:
            out_row: list[dict[str, Any]] = []
            for btn in row:
                to_dict_fn = getattr(btn, "to_dict", None)
                if callable(to_dict_fn):
                    d = to_dict_fn()
                    if isinstance(d, dict):
                        out_row.append(d)
                        continue
                item: dict[str, Any] = {"text": str(getattr(btn, "text", ""))}
                cb = getattr(btn, "callback_data", None)
                if isinstance(cb, str):
                    item["callback_data"] = cb
                url = getattr(btn, "url", None)
                if isinstance(url, str):
                    item["url"] = url
                style = getattr(btn, "style", None)
                if style in VALID_STYLES:
                    item["style"] = style
                icon_id = getattr(btn, "icon_custom_emoji_id", None)
                if isinstance(icon_id, str) and icon_id:
                    item["icon_custom_emoji_id"] = icon_id
                copy_text = getattr(btn, "copy_text", None)
                if isinstance(copy_text, dict):
                    item["copy_text"] = dict(copy_text)
                elif isinstance(copy_text, str):
                    item["copy_text"] = {"text": copy_text}
                out_row.append(item)
            if out_row:
                kb.append(out_row)
        return {"inline_keyboard": kb}
    to_json_fn = getattr(reply_markup, "to_json", None)
    if callable(to_json_fn):
        try:
            parsed = json.loads(to_json_fn())
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return None


def _build_rich_message_payload(
    rich_html: str,
    photo_bytes: bytes | None,
    *,
    cached_file_id: str | None = None,
) -> dict[str, Any]:
    html_payload = str(rich_html or "")
    if photo_bytes is not None or cached_file_id:
        if "tg://photo?id=banner" not in html_payload:
            html_payload = '<img src="tg://photo?id=banner"/>\n' + html_payload
        html_payload = _normalize_rich_html_newlines(html_payload)
        media_ref = cached_file_id if cached_file_id else "attach://banner_img"
        return {
            "html": html_payload,
            "media": [
                {
                    "id": "banner",
                    "media": {"type": "photo", "media": media_ref},
                }
            ],
        }
    html_payload = _normalize_rich_html_newlines(html_payload)
    return {"html": html_payload}


def _parse_tg_message_result(result: Any, chat_id: int) -> Any:
    if result is True or result is None:
        return result
    if isinstance(result, dict):
        try:
            import telebot.types as tb_types

            de_json = getattr(tb_types.Message, "de_json", None)
            if callable(de_json):
                return de_json(result)
        except Exception:
            pass
        return SimpleNamespace(
            message_id=result.get("message_id"),
            chat=SimpleNamespace(id=result.get("chat", {}).get("id", chat_id) if isinstance(result.get("chat"), dict) else chat_id),
        )
    return result


def _post_tg_rich_method(
    token: str,
    method: str,
    *,
    chat_id: int,
    rich_message: dict[str, Any],
    message_id: int | None = None,
    reply_markup: Any = None,
    photo_bytes: bytes | None = None,
) -> tuple[bool, Any, str]:
    """Выполняет POST к Telegram Bot API 10.2+ (sendRichMessage / editMessageText) с timeout=15."""
    url = f"https://api.telegram.org/bot{token}/{method}"
    session = _kit_attr("_get_tg_rich_session", _get_tg_rich_session)()
    markup_dict = _serialize_reply_markup_dict(reply_markup)

    def _do_post(sess: Any) -> Any:
        if photo_bytes is not None:
            data: dict[str, str] = {
                "chat_id": str(chat_id),
                "rich_message": json.dumps(rich_message, ensure_ascii=False),
            }
            if message_id is not None:
                data["message_id"] = str(message_id)
            if markup_dict is not None:
                data["reply_markup"] = json.dumps(markup_dict, ensure_ascii=False)
            if photo_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
                files = {"banner_img": ("banner.png", photo_bytes, "image/png")}
            else:
                files = {"banner_img": ("banner.jpg", photo_bytes, "image/jpeg")}
            return sess.post(url, data=data, files=files, timeout=_TG_RICH_TIMEOUT_SEC)
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "rich_message": rich_message,
        }
        if message_id is not None:
            payload["message_id"] = message_id
        if markup_dict is not None:
            payload["reply_markup"] = markup_dict
        return sess.post(url, json=payload, timeout=_TG_RICH_TIMEOUT_SEC)

    try:
        resp = _do_post(session)
    except Exception:
        # Stale keep-alive socket or brief network blip: retry once on a fresh session
        try:
            import requests as _req
            with _req.Session() as fresh_sess:
                resp = _do_post(fresh_sess)
        except Exception:
            raise

    try:
        body = resp.json()
    except Exception:
        return False, None, f"HTTP {getattr(resp, 'status_code', '?')}"
    if not isinstance(body, dict):
        return False, None, "invalid JSON response"
    if body.get("ok") is True:
        return True, body.get("result"), ""
    return False, None, str(body.get("description") or f"HTTP {getattr(resp, 'status_code', '?')}")


def _fallback_send_plain(
    bot: Any,
    chat_id: int,
    plain_html: str,
    *,
    reply_markup: Any = None,
    photo_bytes: bytes | None = None,
) -> Any:
    if photo_bytes is not None:
        caption = truncate_tg_html(plain_html, _TG_CAPTION_LIMIT)
        fid_key = _tg_file_id_key(bot, photo_bytes)
        cached_fid = _tg_file_id_get(fid_key)
        photo_arg: Any = cached_fid if cached_fid else photo_bytes
        try:
            sent = bot.send_photo(
                chat_id,
                photo_arg,
                caption=caption,
                parse_mode="HTML",
                reply_markup=reply_markup,
            )
            if fid_key is not None:
                _tg_file_id_set(fid_key, _extract_tg_file_id(sent))
            _remember_msg_kind(chat_id, getattr(sent, "message_id", None), "photo")
            return sent
        except Exception as exc:
            err_low = str(exc).lower()
            if cached_fid and _is_stale_file_id_error(err_low):
                _tg_file_id_evict(fid_key)
                cached_fid = None
                photo_arg = photo_bytes
                try:
                    sent = bot.send_photo(
                        chat_id,
                        photo_bytes,
                        caption=caption,
                        parse_mode="HTML",
                        reply_markup=reply_markup,
                    )
                    if fid_key is not None:
                        _tg_file_id_set(fid_key, _extract_tg_file_id(sent))
                    _remember_msg_kind(chat_id, getattr(sent, "message_id", None), "photo")
                    return sent
                except Exception as exc_stale:
                    exc = exc_stale
                    err_low = str(exc).lower()
            if reply_markup is not None and _is_style_rejection(err_low):
                sent = bot.send_photo(
                    chat_id,
                    photo_arg,
                    caption=caption,
                    parse_mode="HTML",
                    reply_markup=strip_markup_styles(reply_markup, strip_copy_text="copy_text" in err_low),
                )
                if fid_key is not None:
                    _tg_file_id_set(fid_key, _extract_tg_file_id(sent))
                _remember_msg_kind(chat_id, getattr(sent, "message_id", None), "photo")
                return sent
            raise

    text = truncate_tg_html(plain_html, 4096)

    def _call_msg(rm: Any) -> Any:
        try:
            return bot.send_message(
                chat_id,
                text,
                parse_mode="HTML",
                reply_markup=rm,
                disable_web_page_preview=True,
            )
        except TypeError:
            return bot.send_message(
                chat_id,
                text,
                parse_mode="HTML",
                reply_markup=rm,
            )

    try:
        sent = _call_msg(reply_markup)
    except Exception as exc:
        if reply_markup is not None and _is_style_rejection(str(exc).lower()):
            sent = _call_msg(strip_markup_styles(reply_markup, strip_copy_text="copy_text" in str(exc).lower()))
        else:
            raise
    _remember_msg_kind(chat_id, getattr(sent, "message_id", None), "text")
    return sent


def send_rich_card(
    bot: Any,
    chat_id: int,
    rich_html: str,
    *,
    reply_markup: Any = None,
    photo_bytes: bytes | None = None,
    fallback_html: str | None = None,
) -> Any:
    """Отправляет Telegram Bot API 10.2+ Rich Message с авто-fallback на legacy photo/text."""
    token = _get_real_bot_token(bot)
    if token is not None and not _is_rich_api_unsupported(token):
        fid_key = _tg_file_id_key(bot, photo_bytes)
        cached_fid = _tg_file_id_get(fid_key)
        rich_msg = _build_rich_message_payload(rich_html, photo_bytes, cached_file_id=cached_fid)
        upload_bytes = None if cached_fid else photo_bytes
        try:
            ok, result, err_desc = _kit_attr("_post_tg_rich_method", _post_tg_rich_method)(
                token,
                "sendRichMessage",
                chat_id=chat_id,
                rich_message=rich_msg,
                reply_markup=reply_markup,
                photo_bytes=upload_bytes,
            )
            if not ok and cached_fid and _is_stale_file_id_error(err_desc.lower()):
                _tg_file_id_evict(fid_key)
                cached_fid = None
                rich_msg = _build_rich_message_payload(rich_html, photo_bytes, cached_file_id=None)
                upload_bytes = photo_bytes
                ok, result, err_desc = _kit_attr("_post_tg_rich_method", _post_tg_rich_method)(
                    token,
                    "sendRichMessage",
                    chat_id=chat_id,
                    rich_message=rich_msg,
                    reply_markup=reply_markup,
                    photo_bytes=upload_bytes,
                )
            if not ok and reply_markup is not None and _is_style_rejection(err_desc.lower()):
                ok, result, err_desc = _kit_attr("_post_tg_rich_method", _post_tg_rich_method)(
                    token,
                    "sendRichMessage",
                    chat_id=chat_id,
                    rich_message=rich_msg,
                    reply_markup=strip_markup_styles(reply_markup, strip_copy_text="copy_text" in err_desc.lower()),
                    photo_bytes=upload_bytes,
                )
            if ok:
                if fid_key is not None:
                    _tg_file_id_set(fid_key, _extract_tg_file_id(result))
                parsed = _parse_tg_message_result(result, chat_id)
                _remember_msg_kind(chat_id, getattr(parsed, "message_id", None), "rich")
                return parsed
            if _is_rich_unsupported_error(err_desc, method="sendRichMessage"):
                _mark_rich_api_unsupported(token)
            log.warning(
                "sendRichMessage fallback to legacy HTML: %s",
                _redact_secrets(str(err_desc).replace(token, "***")),
            )
        except Exception as exc:
            log.debug(
                "sendRichMessage exception, falling back to legacy HTML: %s",
                _redact_secrets(str(exc).replace(token, "***")),
            )

    plain = fallback_html if fallback_html is not None else rich_to_plain_html(rich_html)
    return _fallback_send_plain(
        bot,
        chat_id,
        plain,
        reply_markup=reply_markup,
        photo_bytes=photo_bytes,
    )


def edit_rich_card(
    bot: Any,
    chat_id: int,
    message_id: int | None,
    rich_html: str,
    *,
    reply_markup: Any = None,
    photo_bytes: bytes | None = None,
    fallback_html: str | None = None,
    msg: Any = None,
) -> Any:
    """Обновляет Rich Message на месте через editMessageText (Bot API 10.2+) с надёжным fallback."""
    if message_id is None:
        return send_rich_card(
            bot,
            chat_id,
            rich_html,
            reply_markup=reply_markup,
            photo_bytes=photo_bytes,
            fallback_html=fallback_html,
        )

    token = _get_real_bot_token(bot)
    if token is not None and not _is_rich_api_unsupported(token):
        fid_key = _tg_file_id_key(bot, photo_bytes)
        cached_fid = _tg_file_id_get(fid_key)
        rich_msg = _build_rich_message_payload(rich_html, photo_bytes, cached_file_id=cached_fid)
        upload_bytes = None if cached_fid else photo_bytes
        try:
            ok, result, err_desc = _kit_attr("_post_tg_rich_method", _post_tg_rich_method)(
                token,
                "editMessageText",
                chat_id=chat_id,
                message_id=message_id,
                rich_message=rich_msg,
                reply_markup=reply_markup,
                photo_bytes=upload_bytes,
            )
            err_low = err_desc.lower()
            if not ok and "message is not modified" in err_low:
                _remember_msg_kind(chat_id, message_id, "rich")
                return True
            if not ok and cached_fid and _is_stale_file_id_error(err_low):
                _tg_file_id_evict(fid_key)
                cached_fid = None
                rich_msg = _build_rich_message_payload(rich_html, photo_bytes, cached_file_id=None)
                upload_bytes = photo_bytes
                ok, result, err_desc = _kit_attr("_post_tg_rich_method", _post_tg_rich_method)(
                    token,
                    "editMessageText",
                    chat_id=chat_id,
                    message_id=message_id,
                    rich_message=rich_msg,
                    reply_markup=reply_markup,
                    photo_bytes=upload_bytes,
                )
                err_low = err_desc.lower()
                if not ok and "message is not modified" in err_low:
                    _remember_msg_kind(chat_id, message_id, "rich")
                    return True
            if not ok and reply_markup is not None and _is_style_rejection(err_low):
                ok, result, err_desc = _kit_attr("_post_tg_rich_method", _post_tg_rich_method)(
                    token,
                    "editMessageText",
                    chat_id=chat_id,
                    message_id=message_id,
                    rich_message=rich_msg,
                    reply_markup=strip_markup_styles(reply_markup, strip_copy_text="copy_text" in err_low),
                    photo_bytes=upload_bytes,
                )
                if not ok and "message is not modified" in err_desc.lower():
                    _remember_msg_kind(chat_id, message_id, "rich")
                    return True
            if ok:
                if fid_key is not None:
                    _tg_file_id_set(fid_key, _extract_tg_file_id(result))
                _remember_msg_kind(chat_id, message_id, "rich")
                return _parse_tg_message_result(result, chat_id)
            if _is_rich_unsupported_error(err_desc, method="editMessageText"):
                _mark_rich_api_unsupported(token)
            log.debug(
                "editMessageText(rich) fallback: %s",
                _redact_secrets(str(err_desc).replace(token, "***")),
            )
        except Exception as exc:
            log.debug(
                "editMessageText(rich) exception, falling back: %s",
                _redact_secrets(str(exc).replace(token, "***")),
            )

    plain = fallback_html if fallback_html is not None else rich_to_plain_html(rich_html)
    try:
        if photo_bytes is not None:
            return send_or_edit_card(
                bot,
                chat_id,
                photo_bytes,
                truncate_tg_html(plain, _TG_CAPTION_LIMIT),
                reply_markup=reply_markup,
                msg=msg,
                msg_id=message_id,
                fallback_html=truncate_tg_html(plain, 4096),
            )
        return safe_edit_text(
            bot,
            chat_id,
            truncate_tg_html(plain, 4096),
            reply_markup=reply_markup,
            msg=msg,
            msg_id=message_id,
        )
    except Exception as exc:
        raw_exc = str(exc).replace(token, "***") if token else str(exc)
        log.debug("edit_rich_card legacy edit fallback failed, sending fresh card: %s", _redact_secrets(raw_exc))
        return _fallback_send_plain(
            bot,
            chat_id,
            plain,
            reply_markup=reply_markup,
            photo_bytes=photo_bytes,
        )



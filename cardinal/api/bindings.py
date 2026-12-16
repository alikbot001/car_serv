"""SQLite-хранилище рантайма: привязки лотов, зеркало лотов, комиссии категорий, дедуп событий."""
from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Iterator

from cardinal.core.paths import RUNTIME_DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS offers (
    offer_id     TEXT PRIMARY KEY,
    title        TEXT NOT NULL DEFAULT '',
    node         TEXT NOT NULL DEFAULT '',
    price_kopeks INTEGER NOT NULL DEFAULT 0,
    availability INTEGER,
    is_active    INTEGER NOT NULL DEFAULT 1,
    extra        TEXT NOT NULL DEFAULT '{}',
    updated_ts   INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS seen_orders (
    order_id TEXT PRIMARY KEY,
    seen_ts  INTEGER NOT NULL,
    status   TEXT NOT NULL DEFAULT 'CREATED'
);
CREATE TABLE IF NOT EXISTS seen_messages (
    message_id TEXT PRIMARY KEY,
    chat_id    TEXT NOT NULL,
    seen_ts    INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS chats (
    chat_id           TEXT PRIMARY KEY,
    peer_public_id    TEXT NOT NULL,
    peer_username     TEXT NOT NULL DEFAULT '',
    updated_ts        INTEGER NOT NULL DEFAULT 0,
    last_msg_id       TEXT NOT NULL DEFAULT '',
    remote_updated_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS category_commissions (
    category_id          INTEGER PRIMARY KEY,
    buyer_markup_pct     TEXT NOT NULL DEFAULT '0',
    seller_fee_pct       TEXT NOT NULL DEFAULT '0',
    fee_mode             TEXT NOT NULL DEFAULT 'buyer_markup',
    sample_seller_kopeks INTEGER NOT NULL DEFAULT 0,
    sample_buyer_kopeks  INTEGER NOT NULL DEFAULT 0,
    source               TEXT NOT NULL DEFAULT 'auto_readback',
    samples_count        INTEGER NOT NULL DEFAULT 1,
    updated_ts           INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS chat_short_ids (
    short_id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id  TEXT UNIQUE NOT NULL
);
CREATE TABLE IF NOT EXISTS order_short_ids (
    short_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id       TEXT UNIQUE NOT NULL,
    buyer_id       TEXT NOT NULL DEFAULT '',
    buyer_username TEXT NOT NULL DEFAULT '',
    chat_id        TEXT NOT NULL DEFAULT '',
    title          TEXT NOT NULL DEFAULT '',
    amount         INTEGER NOT NULL DEFAULT 1,
    price          REAL NOT NULL DEFAULT 0.0,
    display_id     TEXT NOT NULL DEFAULT '',
    created_ts     INTEGER NOT NULL DEFAULT 0,
    status         TEXT NOT NULL DEFAULT 'CREATED'
);
CREATE TABLE IF NOT EXISTS tg_msg_links (
    tg_chat_id INTEGER NOT NULL,
    tg_msg_id  INTEGER NOT NULL,
    sv_chat_id TEXT NOT NULL,
    created_ts INTEGER NOT NULL,
    PRIMARY KEY (tg_chat_id, tg_msg_id)
);
CREATE TABLE IF NOT EXISTS seen_reviews (
    review_id TEXT PRIMARY KEY,
    seen_ts   INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS greeting_log (
    buyer_key    TEXT PRIMARY KEY,
    chat_id      TEXT NOT NULL,
    last_sent_ts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS auto_response_rules (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    trigger    TEXT NOT NULL UNIQUE COLLATE NOCASE,
    response   TEXT NOT NULL,
    match_mode TEXT NOT NULL DEFAULT 'exact',
    created_ts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS blacklist (
    buyer_id   TEXT PRIMARY KEY,
    username   TEXT NOT NULL DEFAULT '',
    reason     TEXT NOT NULL DEFAULT '',
    created_ts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS chat_messages (
    message_id  TEXT PRIMARY KEY,
    chat_id     TEXT NOT NULL,
    author_id   TEXT NOT NULL DEFAULT '',
    author_name TEXT NOT NULL DEFAULT '',
    direction   TEXT NOT NULL DEFAULT 'in',
    source      TEXT NOT NULL DEFAULT 'buyer',
    content     TEXT NOT NULL DEFAULT '',
    images_json TEXT NOT NULL DEFAULT '[]',
    created_ts  INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_seen_messages_chat ON seen_messages(chat_id, seen_ts DESC);
CREATE INDEX IF NOT EXISTS idx_chats_peer ON chats(peer_public_id, updated_ts DESC);
CREATE INDEX IF NOT EXISTS idx_order_short_ids_created ON order_short_ids(created_ts DESC);
CREATE INDEX IF NOT EXISTS idx_chat_messages_chat_ts ON chat_messages(chat_id, created_ts DESC);
CREATE INDEX IF NOT EXISTS idx_chat_messages_created ON chat_messages(created_ts DESC);
CREATE INDEX IF NOT EXISTS idx_tg_msg_links_created ON tg_msg_links(created_ts DESC);
CREATE INDEX IF NOT EXISTS idx_blacklist_username_nocase ON blacklist(lower(username));
CREATE INDEX IF NOT EXISTS idx_offers_updated ON offers(updated_ts DESC);
"""


class Store:
    def __init__(self, path: str | Path = RUNTIME_DB_PATH):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._chat_short_cache: OrderedDict[str, int] = OrderedDict()
        self._chat_short_cache_max: int = 1024
        self._tg_link_writes = 0
        self._chat_msg_writes = 0
        with self._lock, self._tx() as conn:
            conn.executescript(SCHEMA)
            self._migrate_columns(conn)

    @staticmethod
    def _migrate_columns(conn: sqlite3.Connection) -> None:
        order_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(order_short_ids)").fetchall()
        }
        if "created_ts" not in order_cols:
            conn.execute("ALTER TABLE order_short_ids ADD COLUMN created_ts INTEGER NOT NULL DEFAULT 0")
        if "status" not in order_cols:
            conn.execute("ALTER TABLE order_short_ids ADD COLUMN status TEXT NOT NULL DEFAULT 'CREATED'")

        seen_order_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(seen_orders)").fetchall()
        }
        if "status" not in seen_order_cols:
            conn.execute("ALTER TABLE seen_orders ADD COLUMN status TEXT NOT NULL DEFAULT 'CREATED'")

        chat_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(chats)").fetchall()
        }
        if "last_msg_id" not in chat_cols:
            conn.execute("ALTER TABLE chats ADD COLUMN last_msg_id TEXT NOT NULL DEFAULT ''")
        if "remote_updated_at" not in chat_cols:
            conn.execute("ALTER TABLE chats ADD COLUMN remote_updated_at TEXT NOT NULL DEFAULT ''")

    def _ensure_conn(self) -> sqlite3.Connection:
        if self._conn is not None:
            return self._conn
        conn = sqlite3.connect(self.path, timeout=15.0, check_same_thread=False)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=15000")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA journal_size_limit=4194304")
            conn.execute("PRAGMA wal_autocheckpoint=500")
            conn.execute("PRAGMA temp_store=MEMORY")
        except Exception:
            try:
                conn.close()
            except Exception:
                pass
            raise
        self._conn = conn
        return conn

    @contextlib.contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._ensure_conn()
            try:
                yield conn
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
                raise

    def close(self) -> None:
        """Закрывает SQLite-соединение после WAL-чекпоинта."""
        with self._lock:
            self._chat_short_cache.clear()
            conn = self._conn
            self._conn = None
            if conn is not None:
                try:
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except Exception:
                    pass
                try:
                    conn.close()
                except Exception:
                    pass

    # ---------------------------------------------------------------- лоты
    def bind_offer(self, offer_id: str, title: str = "", node: str = "", price_kopeks: int = 0,
                   availability: int | None = None, is_active: bool = True, extra: dict | None = None) -> None:
        with self._lock, self._tx() as conn:
            conn.execute(
                "INSERT INTO offers(offer_id,title,node,price_kopeks,availability,is_active,extra,updated_ts)"
                " VALUES(?,?,?,?,?,?,?,?)"
                " ON CONFLICT(offer_id) DO UPDATE SET title=excluded.title, node=excluded.node,"
                " price_kopeks=excluded.price_kopeks, availability=excluded.availability,"
                " is_active=excluded.is_active, extra=excluded.extra, updated_ts=excluded.updated_ts",
                (offer_id, title, node, int(price_kopeks), availability, int(bool(is_active)),
                 json.dumps(extra or {}, ensure_ascii=False), int(time.time())),
            )

    def bind_offers_batch(self, items: list[dict]) -> None:
        if not items:
            return
        now_ts = int(time.time())
        rows = []
        for item in items:
            oid = item.get("offer_id")
            if not oid:
                continue
            extra = item.get("extra")
            extra_str = extra if isinstance(extra, str) else json.dumps(extra or {}, ensure_ascii=False)
            rows.append((
                str(oid),
                str(item.get("title") or ""),
                str(item.get("node") or ""),
                int(item.get("price_kopeks") or 0),
                item.get("availability"),
                int(bool(item.get("is_active", True))),
                extra_str,
                now_ts,
            ))
        if not rows:
            return
        with self._lock, self._tx() as conn:
            conn.executemany(
                "INSERT INTO offers(offer_id,title,node,price_kopeks,availability,is_active,extra,updated_ts)"
                " VALUES(?,?,?,?,?,?,?,?)"
                " ON CONFLICT(offer_id) DO UPDATE SET title=excluded.title, node=excluded.node,"
                " price_kopeks=excluded.price_kopeks, availability=excluded.availability,"
                " is_active=excluded.is_active, extra=excluded.extra, updated_ts=excluded.updated_ts",
                rows,
            )

    def prune_offers_except(self, keep_ids: set[str]) -> int:
        """Удаляет из локального зеркала лоты, которых нет в keep_ids."""
        clean_keep = {str(x) for x in (keep_ids or set()) if x}
        with self._lock, self._tx() as conn:
            if not clean_keep:
                cur = conn.execute("DELETE FROM offers")
                return int(cur.rowcount or 0)
            existing = {r["offer_id"] for r in conn.execute("SELECT offer_id FROM offers").fetchall()}
            to_delete = existing - clean_keep
            if not to_delete:
                return 0
            conn.executemany("DELETE FROM offers WHERE offer_id=?", [(oid,) for oid in to_delete])
            return len(to_delete)

    def unbind_offer(self, offer_id: str) -> None:
        with self._lock, self._tx() as conn:
            conn.execute("DELETE FROM offers WHERE offer_id=?", (offer_id,))

    def offers(self) -> list[dict]:
        with self._lock, self._tx() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM offers ORDER BY updated_ts DESC")]
        for row in rows:
            row["extra"] = json.loads(row["extra"] or "{}")
            row["is_active"] = bool(row["is_active"])
        return rows

    def offer(self, offer_id: str) -> dict | None:
        with self._lock, self._tx() as conn:
            row = conn.execute("SELECT * FROM offers WHERE offer_id=?", (offer_id,)).fetchone()
        if not row:
            return None
        data = dict(row)
        data["extra"] = json.loads(data["extra"] or "{}")
        data["is_active"] = bool(data["is_active"])
        return data

    # ------------------------------------------------------------ дедупликация
    def is_order_seen(self, order_id: str) -> bool:
        with self._lock, self._tx() as conn:
            row = conn.execute("SELECT 1 FROM seen_orders WHERE order_id=?", (str(order_id),)).fetchone()
        return row is not None

    def get_order_status(self, order_id: str) -> str | None:
        with self._lock, self._tx() as conn:
            row = conn.execute("SELECT status FROM seen_orders WHERE order_id=?", (str(order_id),)).fetchone()
        return str(row["status"]) if row else None

    def update_order_status(self, order_id: str, status: str) -> None:
        oid = str(order_id)
        st = str(status or "")
        with self._lock, self._tx() as conn:
            conn.execute("UPDATE seen_orders SET status=? WHERE order_id=?", (st, oid))
            conn.execute("UPDATE order_short_ids SET status=? WHERE order_id=?", (st, oid))

    def mark_order_seen(self, order_id: str, status: str = "CREATED") -> bool:
        """True — заказ новый, False — уже обрабатывали."""
        with self._lock, self._tx() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO seen_orders(order_id, seen_ts, status) VALUES(?,?,?)",
                (str(order_id), int(time.time()), str(status or "CREATED")),
            )
            return cur.rowcount == 1

    def mark_message_seen(self, message_id: str, chat_id: str) -> bool:
        with self._lock, self._tx() as conn:
            cur = conn.execute("INSERT OR IGNORE INTO seen_messages(message_id, chat_id, seen_ts) VALUES(?,?,?)",
                               (message_id, chat_id, int(time.time())))
            return cur.rowcount == 1

    def is_review_seen(self, review_id: str) -> bool:
        with self._lock, self._tx() as conn:
            row = conn.execute("SELECT 1 FROM seen_reviews WHERE review_id=?", (str(review_id),)).fetchone()
        return row is not None

    def mark_review_seen(self, review_id: str) -> bool:
        with self._lock, self._tx() as conn:
            cur = conn.execute("INSERT OR IGNORE INTO seen_reviews(review_id, seen_ts) VALUES(?,?)",
                               (str(review_id), int(time.time())))
            return cur.rowcount == 1

    def last_message_id(self, chat_id: str) -> str | None:
        with self._lock, self._tx() as conn:
            row = conn.execute(
                "SELECT message_id FROM seen_messages WHERE chat_id=? ORDER BY seen_ts DESC, rowid DESC LIMIT 1",
                (chat_id,),
            ).fetchone()
        return row["message_id"] if row else None

    # ------------------------------------------------------- история сообщений
    def record_chat_message(
        self,
        message_id: str,
        chat_id: str,
        *,
        author_id: str = "",
        author_name: str = "",
        direction: str = "in",
        source: str = "buyer",
        content: str = "",
        images: list[str] | tuple[str, ...] | None = None,
        created_ts: int = 0,
    ) -> None:
        mid = str(message_id or "").strip()
        cid = str(chat_id or "").strip()
        if not mid or not cid:
            return
        dir_val = "out" if str(direction or "").strip().lower() == "out" else "in"
        src_val = str(source or ("web" if dir_val == "out" else "buyer")).strip().lower()
        if not src_val:
            src_val = "web" if dir_val == "out" else "buyer"
        img_list = [str(u).strip() for u in (images or []) if isinstance(u, str) and u.strip()]
        imgs_json = json.dumps(img_list, ensure_ascii=False)
        eff_ts = (
            int(created_ts)
            if created_ts and not isinstance(created_ts, bool) and int(created_ts) > 0
            else int(time.time())
        )
        with self._lock, self._tx() as conn:
            conn.execute(
                "INSERT INTO chat_messages("
                " message_id, chat_id, author_id, author_name, direction, source, content, images_json, created_ts"
                ") VALUES(?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(message_id) DO UPDATE SET"
                " chat_id = CASE WHEN excluded.chat_id != '' THEN excluded.chat_id ELSE chat_messages.chat_id END,"
                " author_id = CASE WHEN excluded.author_id != '' THEN excluded.author_id ELSE chat_messages.author_id END,"
                " author_name = CASE WHEN excluded.author_name != '' THEN excluded.author_name ELSE chat_messages.author_name END,"
                " direction = CASE WHEN excluded.direction != '' THEN excluded.direction ELSE chat_messages.direction END,"
                " source = CASE"
                "   WHEN chat_messages.source IN ('bot', 'tg') AND excluded.source NOT IN ('bot', 'tg') THEN chat_messages.source"
                "   WHEN excluded.source != '' THEN excluded.source"
                "   ELSE chat_messages.source"
                " END,"
                " content = CASE WHEN excluded.content != '' THEN excluded.content ELSE chat_messages.content END,"
                " images_json = CASE WHEN excluded.images_json != '[]' THEN excluded.images_json ELSE chat_messages.images_json END,"
                " created_ts = CASE WHEN excluded.created_ts > 0 THEN excluded.created_ts ELSE chat_messages.created_ts END",
                (
                    mid,
                    cid,
                    str(author_id or ""),
                    str(author_name or ""),
                    dir_val,
                    src_val,
                    str(content or ""),
                    imgs_json,
                    eff_ts,
                ),
            )
            self._chat_msg_writes += 1
            if self._chat_msg_writes >= 100:
                self._chat_msg_writes = 0
                cutoff = conn.execute(
                    "SELECT created_ts FROM chat_messages ORDER BY created_ts DESC LIMIT 1 OFFSET 5000"
                ).fetchone()
                if cutoff is not None:
                    conn.execute(
                        "DELETE FROM chat_messages WHERE created_ts < ?",
                        (cutoff["created_ts"],),
                    )

    def list_chat_messages(self, chat_id: str, limit: int = 15) -> list[dict]:
        cid = str(chat_id or "").strip()
        if not cid:
            return []
        lim = max(1, int(limit or 15))
        with self._lock, self._tx() as conn:
            rows = conn.execute(
                "SELECT message_id, chat_id, author_id, author_name, direction, source, content, images_json, created_ts"
                " FROM chat_messages WHERE chat_id=?"
                " ORDER BY created_ts DESC, rowid DESC LIMIT ?",
                (cid, lim),
            ).fetchall()
        out: list[dict] = []
        for r in reversed(rows):
            item = dict(r)
            try:
                parsed = json.loads(item.get("images_json") or "[]")
                item["images"] = [str(u) for u in parsed if isinstance(u, str) and u.strip()] if isinstance(parsed, list) else []
            except Exception:
                item["images"] = []
            out.append(item)
        return out

    def chat_message_sources(self, message_ids: list[str]) -> dict[str, str]:
        mids = [str(m).strip() for m in (message_ids or []) if str(m or "").strip()]
        if not mids:
            return {}
        out: dict[str, str] = {}
        with self._lock, self._tx() as conn:
            for i in range(0, len(mids), 500):
                chunk = mids[i : i + 500]
                placeholders = ",".join("?" for _ in chunk)
                for r in conn.execute(
                    f"SELECT message_id, source FROM chat_messages WHERE message_id IN ({placeholders})",
                    chunk,
                ).fetchall():
                    out[str(r["message_id"])] = str(r["source"] or "")
        return out

    # ------------------------------------------------------------------ чаты
    def save_chat(
        self,
        chat_id: str,
        peer_public_id: str,
        peer_username: str = "",
        last_msg_id: str | None = None,
        remote_updated_at: str | None = None,
    ) -> None:
        now_ts = int(time.time())
        lmid = "" if last_msg_id is None else str(last_msg_id)
        rupd = "" if remote_updated_at is None else str(remote_updated_at)
        with self._lock, self._tx() as conn:
            conn.execute(
                "INSERT INTO chats(chat_id,peer_public_id,peer_username,updated_ts,last_msg_id,remote_updated_at)"
                " VALUES(?,?,?,?,?,?)"
                " ON CONFLICT(chat_id) DO UPDATE SET"
                " peer_public_id=excluded.peer_public_id,"
                " peer_username=excluded.peer_username,"
                " updated_ts=excluded.updated_ts,"
                " last_msg_id=CASE WHEN excluded.last_msg_id != '' THEN excluded.last_msg_id ELSE chats.last_msg_id END,"
                " remote_updated_at=CASE WHEN excluded.remote_updated_at != '' THEN excluded.remote_updated_at ELSE chats.remote_updated_at END",
                (str(chat_id), str(peer_public_id), str(peer_username), now_ts, lmid, rupd),
            )

    def save_chats_batch(self, rows: list[tuple]) -> None:
        """Пакетное сохранение чатов в одной транзакции (3- или 5-кортежи)."""
        if not rows:
            return
        now_ts = int(time.time())
        normalized: list[tuple[str, str, str, int, str, str]] = []
        for row in rows:
            if not row or len(row) < 3:
                continue
            cid = str(row[0] or "")
            if not cid:
                continue
            pid = str(row[1] or "")
            puname = str(row[2] or "")
            lmid = str(row[3] or "") if len(row) >= 4 else ""
            rupd = str(row[4] or "") if len(row) >= 5 else ""
            normalized.append((cid, pid, puname, now_ts, lmid, rupd))
        if not normalized:
            return
        with self._lock, self._tx() as conn:
            conn.executemany(
                "INSERT INTO chats(chat_id,peer_public_id,peer_username,updated_ts,last_msg_id,remote_updated_at)"
                " VALUES(?,?,?,?,?,?)"
                " ON CONFLICT(chat_id) DO UPDATE SET"
                " peer_public_id=CASE WHEN excluded.peer_public_id != '' THEN excluded.peer_public_id ELSE chats.peer_public_id END,"
                " peer_username=CASE WHEN excluded.peer_username != '' THEN excluded.peer_username ELSE chats.peer_username END,"
                " updated_ts=excluded.updated_ts,"
                " last_msg_id=CASE WHEN excluded.last_msg_id != '' THEN excluded.last_msg_id ELSE chats.last_msg_id END,"
                " remote_updated_at=CASE WHEN excluded.remote_updated_at != '' THEN excluded.remote_updated_at ELSE chats.remote_updated_at END",
                normalized,
            )

    def chat_watermarks(self, chat_ids: list[str]) -> dict[str, tuple[str, str]]:
        """Возвращает {chat_id: (last_msg_id, remote_updated_at)} для списка chat_id."""
        cids = [str(c) for c in (chat_ids or []) if c]
        if not cids:
            return {}
        out: dict[str, tuple[str, str]] = {}
        with self._lock, self._tx() as conn:
            for i in range(0, len(cids), 500):
                chunk = cids[i : i + 500]
                placeholders = ",".join("?" for _ in chunk)
                for r in conn.execute(
                    f"SELECT chat_id, last_msg_id, remote_updated_at FROM chats WHERE chat_id IN ({placeholders})",
                    chunk,
                ).fetchall():
                    out[str(r["chat_id"])] = (str(r["last_msg_id"] or ""), str(r["remote_updated_at"] or ""))
        return out

    def chat_by_peer(self, peer_public_id: str) -> str | None:
        with self._lock, self._tx() as conn:
            row = conn.execute("SELECT chat_id FROM chats WHERE peer_public_id=? ORDER BY updated_ts DESC LIMIT 1",
                               (peer_public_id,)).fetchone()
        return row["chat_id"] if row else None

    def chat_info(self, chat_id: str) -> dict | None:
        with self._lock, self._tx() as conn:
            row = conn.execute(
                "SELECT chat_id, peer_public_id, peer_username, updated_ts, last_msg_id, remote_updated_at FROM chats WHERE chat_id=?",
                (str(chat_id),),
            ).fetchone()
        return dict(row) if row else None

    def chat_short_id(self, chat_id: str) -> int:
        cid = str(chat_id)
        with self._lock:
            cached = self._chat_short_cache.get(cid)
            if cached is not None:
                self._chat_short_cache.move_to_end(cid)
                return cached
            conn = self._ensure_conn()
            row = conn.execute("SELECT short_id FROM chat_short_ids WHERE chat_id=?", (cid,)).fetchone()
            if row is None:
                with self._tx() as tx_conn:
                    tx_conn.execute("INSERT OR IGNORE INTO chat_short_ids(chat_id) VALUES(?)", (cid,))
                    row = tx_conn.execute("SELECT short_id FROM chat_short_ids WHERE chat_id=?", (cid,)).fetchone()
            sid = int(row["short_id"])
            self._chat_short_cache[cid] = sid
            if len(self._chat_short_cache) > self._chat_short_cache_max:
                self._chat_short_cache.popitem(last=False)
            return sid

    def chat_id_by_short(self, short_id: int) -> str | None:
        with self._lock, self._tx() as conn:
            row = conn.execute("SELECT chat_id FROM chat_short_ids WHERE short_id=?", (int(short_id),)).fetchone()
        return row["chat_id"] if row else None

    # -------------------------------------------------------- короткие заказы
    def order_short_id(
        self,
        order_id: str,
        buyer_id: str = "",
        buyer_username: str = "",
        chat_id: str = "",
        title: str = "",
        amount: int = 1,
        price: float = 0.0,
        display_id: str = "",
        status: str = "CREATED",
        created_ts: int | None = None,
        overwrite_created_ts: bool = False,
    ) -> int:
        oid = str(order_id)
        has_explicit_ts = created_ts is not None and not isinstance(created_ts, bool) and int(created_ts) > 0
        eff_ts = int(created_ts) if has_explicit_ts else int(time.time())
        if overwrite_created_ts and has_explicit_ts:
            created_ts_expr = " created_ts = excluded.created_ts,"
        else:
            created_ts_expr = (
                " created_ts = CASE WHEN order_short_ids.created_ts > 0"
                " THEN order_short_ids.created_ts ELSE excluded.created_ts END,"
            )
        with self._lock, self._tx() as conn:
            conn.execute(
                "INSERT INTO order_short_ids("
                " order_id, buyer_id, buyer_username, chat_id, title, amount, price, display_id, created_ts, status"
                ") VALUES(?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(order_id) DO UPDATE SET"
                " buyer_id = CASE WHEN excluded.buyer_id != '' THEN excluded.buyer_id ELSE order_short_ids.buyer_id END,"
                " buyer_username = CASE WHEN excluded.buyer_username != '' THEN excluded.buyer_username ELSE order_short_ids.buyer_username END,"
                " chat_id = CASE WHEN excluded.chat_id != '' THEN excluded.chat_id ELSE order_short_ids.chat_id END,"
                " title = CASE WHEN excluded.title != '' THEN excluded.title ELSE order_short_ids.title END,"
                " amount = CASE WHEN excluded.amount > 0 THEN excluded.amount ELSE order_short_ids.amount END,"
                " price = CASE WHEN excluded.price > 0 THEN excluded.price ELSE order_short_ids.price END,"
                " display_id = CASE WHEN excluded.display_id != '' THEN excluded.display_id ELSE order_short_ids.display_id END,"
                + created_ts_expr
                + " status = CASE WHEN excluded.status != '' THEN excluded.status ELSE order_short_ids.status END",
                (
                    oid,
                    str(buyer_id or ""),
                    str(buyer_username or ""),
                    str(chat_id or ""),
                    str(title or ""),
                    int(amount or 1),
                    float(price or 0.0),
                    str(display_id or ""),
                    eff_ts,
                    str(status or "CREATED"),
                ),
            )
            row = conn.execute("SELECT short_id FROM order_short_ids WHERE order_id=?", (oid,)).fetchone()
        return int(row["short_id"])

    def order_period_stats(self, today_ts: int, week_ts: int) -> dict[str, int | float]:
        t_ts = int(today_ts)
        w_ts = int(week_ts)
        with self._lock, self._tx() as conn:
            row = conn.execute(
                "SELECT"
                " COALESCE(SUM(CASE WHEN COALESCE(NULLIF(o.created_ts, 0), s.seen_ts, 0) >= ? THEN 1 ELSE 0 END), 0) AS today_orders,"
                " COALESCE(SUM(CASE WHEN COALESCE(NULLIF(o.created_ts, 0), s.seen_ts, 0) >= ? THEN o.price ELSE 0.0 END), 0.0) AS today_rev_rub,"
                " COALESCE(SUM(CASE WHEN COALESCE(NULLIF(o.created_ts, 0), s.seen_ts, 0) >= ? THEN 1 ELSE 0 END), 0) AS week_orders,"
                " COALESCE(SUM(CASE WHEN COALESCE(NULLIF(o.created_ts, 0), s.seen_ts, 0) >= ? THEN o.price ELSE 0.0 END), 0.0) AS week_rev_rub"
                " FROM order_short_ids o"
                " LEFT JOIN seen_orders s ON s.order_id = o.order_id"
                " WHERE UPPER(COALESCE(NULLIF(o.status, ''), NULLIF(s.status, ''), 'CREATED')) NOT IN ('REFUND', 'REFUNDED', 'CANCELLED', 'CANCELED')",
                (t_ts, t_ts, w_ts, w_ts),
            ).fetchone()
        if not row:
            return {"today_orders": 0, "today_rev_rub": 0.0, "week_orders": 0, "week_rev_rub": 0.0}
        return {
            "today_orders": int(row["today_orders"] or 0),
            "today_rev_rub": round(float(row["today_rev_rub"] or 0.0), 2),
            "week_orders": int(row["week_orders"] or 0),
            "week_rev_rub": round(float(row["week_rev_rub"] or 0.0), 2),
        }

    def order_meta_by_short(self, short_id: int) -> dict | None:
        with self._lock, self._tx() as conn:
            row = conn.execute("SELECT * FROM order_short_ids WHERE short_id=?", (int(short_id),)).fetchone()
        return dict(row) if row else None

    # --------------------------------------------------- связи TG <-> SV чатов
    def save_tg_msg_link(self, tg_chat_id: int, tg_msg_id: int, sv_chat_id: str) -> None:
        with self._lock, self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO tg_msg_links(tg_chat_id, tg_msg_id, sv_chat_id, created_ts) VALUES(?,?,?,?)",
                (int(tg_chat_id), int(tg_msg_id), str(sv_chat_id), int(time.time())),
            )
            self._tg_link_writes += 1
            if self._tg_link_writes >= 100:
                self._tg_link_writes = 0
                cutoff = conn.execute(
                    "SELECT created_ts FROM tg_msg_links ORDER BY created_ts DESC LIMIT 1 OFFSET 1000"
                ).fetchone()
                if cutoff is not None:
                    conn.execute(
                        "DELETE FROM tg_msg_links WHERE created_ts < ?",
                        (cutoff["created_ts"],),
                    )

    def get_tg_msg_chat(self, tg_chat_id: int, tg_msg_id: int) -> str | None:
        with self._lock, self._tx() as conn:
            row = conn.execute(
                "SELECT sv_chat_id FROM tg_msg_links WHERE tg_chat_id=? AND tg_msg_id=?",
                (int(tg_chat_id), int(tg_msg_id)),
            ).fetchone()
        return row["sv_chat_id"] if row else None

    # ------------------------------------------------------------ приветствия
    def get_greeting_ts(self, buyer_key: str) -> int:
        with self._lock, self._tx() as conn:
            row = conn.execute(
                "SELECT last_sent_ts FROM greeting_log WHERE buyer_key=?",
                (str(buyer_key),),
            ).fetchone()
        return int(row["last_sent_ts"]) if row else 0

    def record_greeting(self, buyer_key: str, chat_id: str, ts: int | None = None) -> None:
        sent_ts = int(time.time()) if ts is None else int(ts)
        with self._lock, self._tx() as conn:
            conn.execute(
                "INSERT INTO greeting_log(buyer_key, chat_id, last_sent_ts) VALUES(?,?,?)"
                " ON CONFLICT(buyer_key) DO UPDATE SET chat_id=excluded.chat_id, last_sent_ts=excluded.last_sent_ts",
                (str(buyer_key), str(chat_id), sent_ts),
            )

    # ----------------------------------------------------- правила автоответа
    def upsert_auto_rule(self, trigger: str, response: str, match_mode: str = "exact") -> int:
        trig = str(trigger).strip()
        mode = "contains" if str(match_mode).strip().lower() == "contains" else "exact"
        now_ts = int(time.time())
        with self._lock, self._tx() as conn:
            conn.execute(
                "INSERT INTO auto_response_rules(trigger, response, match_mode, created_ts) VALUES(?,?,?,?)"
                " ON CONFLICT(trigger) DO UPDATE SET response=excluded.response,"
                " match_mode=excluded.match_mode, created_ts=excluded.created_ts",
                (trig, str(response), mode, now_ts),
            )
            row = conn.execute(
                "SELECT id FROM auto_response_rules WHERE trigger=? COLLATE NOCASE",
                (trig,),
            ).fetchone()
        return int(row["id"])

    def delete_auto_rule(self, rule_id: int) -> bool:
        with self._lock, self._tx() as conn:
            cur = conn.execute("DELETE FROM auto_response_rules WHERE id=?", (int(rule_id),))
            return cur.rowcount > 0

    def list_auto_rules(self) -> list[dict]:
        with self._lock, self._tx() as conn:
            rows = conn.execute(
                "SELECT id, trigger, response, match_mode, created_ts FROM auto_response_rules ORDER BY id ASC"
            ).fetchall()
        return [dict(r) for r in rows]

    # ---------------------------------------------------------- чёрный список
    def blacklist_add(self, buyer_id: str, username: str = "", reason: str = "") -> None:
        bid = str(buyer_id or "").strip()
        clean_uname = str(username or "").strip().lstrip("@")
        if not bid:
            if not clean_uname:
                return
            bid = f"uname:{clean_uname.lower()}"
        with self._lock, self._tx() as conn:
            conn.execute(
                "INSERT INTO blacklist(buyer_id, username, reason, created_ts) VALUES(?,?,?,?)"
                " ON CONFLICT(buyer_id) DO UPDATE SET username=excluded.username,"
                " reason=excluded.reason, created_ts=excluded.created_ts",
                (bid, clean_uname, str(reason or "").strip(), int(time.time())),
            )

    def blacklist_remove(self, identifier: str) -> bool:
        ident = str(identifier or "").strip()
        if not ident:
            return False
        clean_uname = ident.lstrip("@")
        synth_key = f"uname:{clean_uname.lower()}"
        with self._lock, self._tx() as conn:
            cur = conn.execute(
                "DELETE FROM blacklist WHERE buyer_id=? OR buyer_id=? OR (username != '' AND (lower(username)=lower(?) OR lower(username)=lower(?)))",
                (ident, synth_key, ident, clean_uname),
            )
            return cur.rowcount > 0

    def blacklist_list(self) -> list[dict]:
        with self._lock, self._tx() as conn:
            rows = conn.execute(
                "SELECT buyer_id, username, reason, created_ts FROM blacklist ORDER BY created_ts DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def is_blacklisted(self, buyer_id: str = "", username: str = "") -> bool:
        bid = str(buyer_id or "").strip()
        uname = str(username or "").strip().lstrip("@")
        if not bid and not uname:
            return False
        with self._lock, self._tx() as conn:
            if bid and uname:
                row = conn.execute(
                    "SELECT 1 FROM blacklist WHERE buyer_id=? OR (username != '' AND lower(username)=lower(?)) LIMIT 1",
                    (bid, uname),
                ).fetchone()
            elif bid:
                row = conn.execute("SELECT 1 FROM blacklist WHERE buyer_id=? LIMIT 1", (bid,)).fetchone()
            else:
                row = conn.execute(
                    "SELECT 1 FROM blacklist WHERE buyer_id=? OR (username != '' AND lower(username)=lower(?)) LIMIT 1",
                    (f"uname:{uname.lower()}", uname),
                ).fetchone()
        return row is not None

    # -------------------------------------------------------------------- kv
    def has(self, key: str) -> bool:
        with self._lock, self._tx() as conn:
            row = conn.execute("SELECT 1 FROM kv WHERE key=?", (key,)).fetchone()
        return row is not None

    def get(self, key: str, default: str = "") -> str:
        with self._lock, self._tx() as conn:
            row = conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set(self, key: str, value: str) -> None:
        with self._lock, self._tx() as conn:
            conn.execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (key, str(value)))

    # -------------------------------------------------- комиссии категорий
    def get_commission(self, category_id: int) -> dict | None:
        with self._lock, self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM category_commissions WHERE category_id=?",
                (int(category_id),),
            ).fetchone()
        return dict(row) if row else None

    def upsert_commission(
        self,
        category_id: int,
        buyer_markup_pct: str,
        seller_fee_pct: str,
        fee_mode: str = "buyer_markup",
        sample_seller_kopeks: int = 0,
        sample_buyer_kopeks: int = 0,
        source: str = "auto_readback",
    ) -> None:
        with self._lock, self._tx() as conn:
            conn.execute(
                "INSERT INTO category_commissions("
                " category_id, buyer_markup_pct, seller_fee_pct, fee_mode,"
                " sample_seller_kopeks, sample_buyer_kopeks, source, samples_count, updated_ts"
                ") VALUES(?,?,?,?,?,?,?,1,?)"
                " ON CONFLICT(category_id) DO UPDATE SET"
                " buyer_markup_pct=excluded.buyer_markup_pct,"
                " seller_fee_pct=excluded.seller_fee_pct,"
                " fee_mode=excluded.fee_mode,"
                " sample_seller_kopeks=excluded.sample_seller_kopeks,"
                " sample_buyer_kopeks=excluded.sample_buyer_kopeks,"
                " source=excluded.source,"
                " samples_count=category_commissions.samples_count + 1,"
                " updated_ts=excluded.updated_ts",
                (
                    int(category_id),
                    str(buyer_markup_pct),
                    str(seller_fee_pct),
                    str(fee_mode),
                    int(sample_seller_kopeks),
                    int(sample_buyer_kopeks),
                    str(source),
                    int(time.time()),
                ),
            )

    def list_commissions(self) -> list[dict]:
        with self._lock, self._tx() as conn:
            rows = conn.execute(
                "SELECT * FROM category_commissions ORDER BY category_id ASC"
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_commission(self, category_id: int) -> None:
        with self._lock, self._tx() as conn:
            conn.execute("DELETE FROM category_commissions WHERE category_id=?", (int(category_id),))

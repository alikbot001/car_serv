#!/usr/bin/env python3
"""CLI-утилита включения флага autoDelivery на существующих лотах Starvell."""
from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from cardinal.api.web_client import StarvellWeb  # noqa: E402
from cardinal.core.env import load_env  # noqa: E402

log = logging.getLogger("starvell.migrate_auto_delivery")


def _parse_categories(raw: str | None) -> set[int] | None:
    if not raw or not raw.strip():
        return None
    out: set[int] = set()
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        out.add(int(token))
    return out or None


def migrate_offers(
    web: Any,
    *,
    apply: bool = False,
    categories: set[int] | None = None,
    delay: float = 0.8,
    include_inactive: bool = False,
) -> dict[str, int]:
    """Проверяет лоты и (при apply=True) включает autoDelivery в поддерживающих категориях."""
    stats: dict[str, int] = {
        "scanned": 0,
        "skipped_category": 0,
        "skipped_unsupported": 0,
        "already_enabled": 0,
        "would_update": 0,
        "updated": 0,
        "errors": 0,
    }

    statuses = ("ACTIVE", "INACTIVE") if include_inactive else ("ACTIVE",)
    offers: list[dict[str, Any]] = []
    seen_pids: set[str] = set()
    for st in statuses:
        for item in web.list_my_offers(st) or []:
            if not isinstance(item, dict):
                continue
            pid = str(item.get("publicId") or "").strip()
            if not pid or pid in seen_pids:
                continue
            seen_pids.add(pid)
            offers.append(item)

    cat_support_cache: dict[int, bool] = {}

    for offer in offers:
        stats["scanned"] += 1
        pid = str(offer.get("publicId") or "").strip()
        raw_cid = offer.get("categoryId")
        try:
            cid = int(raw_cid) if raw_cid is not None else None
        except (TypeError, ValueError):
            cid = None

        if cid is None:
            stats["skipped_category"] += 1
            continue

        if categories is not None and cid not in categories:
            stats["skipped_category"] += 1
            continue

        if cid not in cat_support_cache:
            try:
                cat_support_cache[cid] = bool(web.supports_auto_delivery(cid))
            except Exception as exc:
                log.warning("Не удалось проверить категорию %s: %s", cid, exc)
                cat_support_cache[cid] = False
                stats["errors"] += 1
                continue

        if not cat_support_cache[cid]:
            stats["skipped_unsupported"] += 1
            continue

        try:
            detail = web.get_offer(pid)
        except Exception as exc:
            log.warning("Не удалось загрузить лот %s (cat=%s): %s", pid, cid, exc)
            stats["errors"] += 1
            continue

        if isinstance(detail, dict) and bool(detail.get("autoDelivery")):
            stats["already_enabled"] += 1
            continue

        if not apply:
            log.info("[DRY-RUN] Лот %s (cat=%s): можно включить autoDelivery=True", pid, cid)
            stats["would_update"] += 1
            continue

        try:
            web.partial_update_offer(pid, category_id=cid, autoDelivery=True)
            stats["updated"] += 1
            log.info("[APPLY] Лот %s (cat=%s): autoDelivery=True включён", pid, cid)
        except Exception as exc:
            log.error("[APPLY] Ошибка обновления лота %s (cat=%s): %s", pid, cid, exc)
            stats["errors"] += 1
            continue

        if delay > 0:
            time.sleep(delay)

    return stats


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Включение флага autoDelivery на существующих лотах Starvell (по умолчанию dry-run).",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Применить изменения (без флага выполняется dry-run).",
    )
    parser.add_argument(
        "--categories",
        type=str,
        default=None,
        help="Список ID категорий через запятую (например: 182,183).",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.8,
        help="Пауза между запросами обновления в секундах (по умолчанию 0.8).",
    )
    parser.add_argument(
        "--include-inactive",
        action="store_true",
        help="Также обрабатывать неактивные (INACTIVE) лоты.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    args = _build_parser().parse_args(argv)
    try:
        categories = _parse_categories(args.categories)
    except ValueError as exc:
        log.error("Некорректное значение --categories: %s", exc)
        return 2

    load_env()
    with StarvellWeb() as web:
        stats = migrate_offers(
            web,
            apply=bool(args.apply),
            categories=categories,
            delay=max(0.0, float(args.delay)),
            include_inactive=bool(args.include_inactive),
        )

    mode = "APPLY" if args.apply else "DRY-RUN"
    log.info("Готово (%s): %s", mode, stats)
    return 0 if stats["errors"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

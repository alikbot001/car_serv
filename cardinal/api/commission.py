"""Умный менеджер комиссий категорий Starvell на точной арифметике Decimal."""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_HALF_UP
from typing import Any

from cardinal.api.seller_api import rub_str

log = logging.getLogger("starvell.commission")

_RATE_Q = Decimal("0.0001")
_RUB_Q = Decimal("0.01")
_HUNDRED = Decimal("100")


def _to_decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        d = value
    elif value is None:
        raise ValueError("Пустое числовое значение")
    else:
        try:
            d = Decimal(str(value).replace(",", ".").strip())
        except InvalidOperation as exc:
            raise ValueError(f"Некорректное число: {value!r}") from exc
    if not d.is_finite():
        raise ValueError(f"Неконечное число: {value!r}")
    return d


@dataclass
class CommissionRecord:
    category_id: int
    buyer_markup_pct: Decimal
    seller_fee_pct: Decimal
    fee_mode: str
    sample_seller_kopeks: int
    sample_buyer_kopeks: int
    source: str
    samples_count: int
    updated_ts: int

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "CommissionRecord":
        return cls(
            category_id=int(row["category_id"]),
            buyer_markup_pct=_to_decimal(row.get("buyer_markup_pct", "0")),
            seller_fee_pct=_to_decimal(row.get("seller_fee_pct", "0")),
            fee_mode=str(row.get("fee_mode") or "buyer_markup"),
            sample_seller_kopeks=int(row.get("sample_seller_kopeks") or 0),
            sample_buyer_kopeks=int(row.get("sample_buyer_kopeks") or 0),
            source=str(row.get("source") or "auto_readback"),
            samples_count=int(row.get("samples_count") or 1),
            updated_ts=int(row.get("updated_ts") or 0),
        )


class CommissionManager:
    """Хранение, автообучение и расчёт комиссий Starvell по категориям."""

    def __init__(self, store: Any, web: Any = None, api: Any = None):
        self.store = store
        self.web = web
        self.api = api
        self._cache_lock = threading.RLock()
        self._cache: dict[int, CommissionRecord] | None = None

    def _ensure_cache_locked(self) -> dict[int, CommissionRecord]:
        if self._cache is None:
            rows = self.store.list_commissions()
            self._cache = {
                rec.category_id: rec
                for rec in (CommissionRecord.from_row(r) for r in rows)
            }
        return self._cache

    def invalidate_cache(self, category_id: int | None = None) -> None:
        """Сбрасывает или точечно обновляет RAM-кеш комиссий."""
        with self._cache_lock:
            if category_id is None or self._cache is None:
                self._cache = None
                return
            cid = int(category_id)
            row = self.store.get_commission(cid)
            if row:
                self._cache[cid] = CommissionRecord.from_row(row)
            else:
                self._cache.pop(cid, None)

    def get(self, category_id: int) -> CommissionRecord | None:
        cid = int(category_id)
        with self._cache_lock:
            cache = self._ensure_cache_locked()
            return cache.get(cid)

    def list_all(self) -> list[CommissionRecord]:
        with self._cache_lock:
            cache = self._ensure_cache_locked()
            return [cache[cid] for cid in sorted(cache)]

    def upsert_commission(
        self,
        category_id: int,
        buyer_markup_pct: str | Decimal,
        seller_fee_pct: str | Decimal,
        fee_mode: str = "buyer_markup",
        sample_seller_kopeks: int = 0,
        sample_buyer_kopeks: int = 0,
        source: str = "auto_readback",
    ) -> CommissionRecord | None:
        cid = int(category_id)
        self.store.upsert_commission(
            category_id=cid,
            buyer_markup_pct=str(buyer_markup_pct),
            seller_fee_pct=str(seller_fee_pct),
            fee_mode=str(fee_mode),
            sample_seller_kopeks=int(sample_seller_kopeks),
            sample_buyer_kopeks=int(sample_buyer_kopeks),
            source=str(source),
        )
        self.invalidate_cache(cid)
        return self.get(cid)

    def delete(self, category_id: int) -> None:
        cid = int(category_id)
        self.store.delete_commission(cid)
        with self._cache_lock:
            if self._cache is not None:
                self._cache.pop(cid, None)

    @staticmethod
    def compute_rates(seller_rub: Decimal, buyer_rub: Decimal) -> tuple[Decimal, Decimal]:
        s = _to_decimal(seller_rub)
        b = _to_decimal(buyer_rub)
        if s <= Decimal("0"):
            raise ValueError(f"Цена продавца должна быть > 0, получено {s}")
        if b < s:
            raise ValueError(f"Цена покупателя ({b}) не может быть ниже цены продавца ({s})")
        if b > s * Decimal("2"):
            raise ValueError(f"Аномальная наценка: покупатель={b} > 2 * продавец={s}")

        diff = b - s
        buyer_markup_pct = (diff / s * _HUNDRED).quantize(_RATE_Q, rounding=ROUND_HALF_UP)
        seller_fee_pct = (diff / b * _HUNDRED).quantize(_RATE_Q, rounding=ROUND_HALF_UP)
        return buyer_markup_pct, seller_fee_pct

    def learn_from_offer(
        self,
        category_id: int,
        public_id: str,
        seller_price_rub: Decimal,
        target_buyer_rub: Decimal | None = None,
        auto_adjust: bool = False,
        force: bool = False,
    ) -> CommissionRecord | None:
        if not self.web or not public_id:
            return None
        try:
            offer = self.web.get_offer(str(public_id))
        except Exception as exc:
            log.debug("learn_from_offer(%s): не удалось прочитать лот: %s", public_id, exc)
            return None

        if not isinstance(offer, dict):
            return None

        # Never treat seller-side offer["price"] as buyerPrice (prevents 0% commission poisoning).
        raw_buyer = offer.get("buyerPrice")
        if raw_buyer is None:
            return None

        try:
            s = _to_decimal(seller_price_rub)
            b = _to_decimal(raw_buyer)
            buyer_markup_pct, seller_fee_pct = self.compute_rates(s, b)
        except ValueError as exc:
            log.debug("learn_from_offer(%s): пропуск расчёта комиссии: %s", public_id, exc)
            return None

        cid = int(category_id)
        existing = self.get(cid)
        s_kopeks = int((s * _HUNDRED).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        b_kopeks = int((b * _HUNDRED).quantize(Decimal("1"), rounding=ROUND_HALF_UP))

        # Protect manual commission records unless force=True; also protect higher-value samples from <10 RUB rounding noise.
        skip_upsert = False
        if existing is not None and not force:
            if existing.source == "manual":
                skip_upsert = True
            elif s < Decimal("10") and existing.sample_seller_kopeks >= 1000:
                skip_upsert = True

        if not skip_upsert:
            fee_mode = existing.fee_mode if existing is not None else "buyer_markup"
            rec = self.upsert_commission(
                category_id=cid,
                buyer_markup_pct=str(buyer_markup_pct),
                seller_fee_pct=str(seller_fee_pct),
                fee_mode=fee_mode,
                sample_seller_kopeks=s_kopeks,
                sample_buyer_kopeks=b_kopeks,
                source="auto_readback",
            )
        else:
            rec = existing

        if auto_adjust and target_buyer_rub is not None and rec is not None and self.api is not None:
            try:
                target_b = _to_decimal(target_buyer_rub)
                if abs(b - target_b) >= Decimal("1.00"):
                    adj = self.seller_price_for_target_buyer(target_b, rec)
                    self.api.offer_partial_update(str(public_id), price=rub_str(adj))
                    if hasattr(self.web, "invalidate_offers_cache"):
                        try:
                            self.web.invalidate_offers_cache(cid)
                        except Exception:
                            pass
                    # Sync adjusted price into local store mirror if lot exists
                    try:
                        row = self.store.offer(str(public_id))
                        if row:
                            adj_kopeks = int((adj * _HUNDRED).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                            self.store.bind_offer(
                                str(public_id),
                                title=row.get("title", ""),
                                node=row.get("node", ""),
                                price_kopeks=adj_kopeks,
                                availability=row.get("availability"),
                                is_active=row.get("is_active", True),
                                extra=row.get("extra"),
                            )
                    except Exception as exc:
                        log.debug("learn_from_offer(%s): не удалось обновить цену в store: %s", public_id, exc)
            except Exception as exc:
                log.warning("learn_from_offer(%s): ошибка автокоррекции цены: %s", public_id, exc)

        return rec

    @staticmethod
    def seller_price_for_target_buyer(target_buyer_rub: Decimal, record: CommissionRecord) -> Decimal:
        target_b = _to_decimal(target_buyer_rub)
        if target_b <= Decimal("0"):
            raise ValueError("Целевая цена покупателя должна быть > 0")
        factor = Decimal("1") + (record.buyer_markup_pct / _HUNDRED)
        if factor <= Decimal("0"):
            raise ValueError("Некорректный коэффициент наценки")
        res = (target_b / factor).quantize(_RUB_Q, rounding=ROUND_HALF_UP)
        return max(_RUB_Q, res)

    @staticmethod
    def buyer_price_from_seller(seller_rub: Decimal, record: CommissionRecord) -> Decimal:
        s = _to_decimal(seller_rub)
        if s <= Decimal("0"):
            raise ValueError("Цена продавца должна быть > 0")
        factor = Decimal("1") + (record.buyer_markup_pct / _HUNDRED)
        return (s * factor).quantize(_RUB_Q, rounding=ROUND_HALF_UP)

    @staticmethod
    def min_safe_seller_kopeks(
        cost_kopeks: int,
        min_profit_rub: Decimal,
        min_roi_pct: Decimal,
        record: CommissionRecord | None,
    ) -> int:
        cost_rub = Decimal(int(cost_kopeks)) / _HUNDRED
        profit_rub = _to_decimal(min_profit_rub)
        roi_pct = _to_decimal(min_roi_pct)

        req_profit = cost_rub + profit_rub
        req_roi = cost_rub * (Decimal("1") + roi_pct / _HUNDRED)
        min_net_rub = max(req_profit, req_roi)

        min_seller_rub = min_net_rub
        if record is not None and record.fee_mode == "seller_deducted" and record.seller_fee_pct > Decimal("0"):
            keep_factor = Decimal("1") - (record.seller_fee_pct / _HUNDRED)
            if keep_factor > Decimal("0"):
                min_seller_rub = min_net_rub / keep_factor

        kopeks = int((min_seller_rub * _HUNDRED).to_integral_value(rounding=ROUND_CEILING))
        return max(0, kopeks)

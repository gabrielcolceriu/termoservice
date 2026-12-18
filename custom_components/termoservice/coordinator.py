"""Coordinator pentru TermoService.

Strategia de requesturi: istoricul se importă o singură dată, în tranșe de
cel mult câteva pagini pe ciclu, și se ține în `.storage`. După ce s-a adunat,
ciclul zilnic citește doar prima pagină din fiecare listă și o îmbină peste
cache — ~5 requesturi, nu 35.

Starea gărzii de rate limiting se persistă împreună cu istoricul, pentru că
altfel un reload al integrării ar șterge fereastra de 429 și ar relua imediat
cererile.
"""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    AccountData,
    AccountTotals,
    Debt,
    Payment,
    TermoServiceAuthError,
    TermoServiceClient,
    TermoServiceError,
    TermoServiceRateLimited,
    WaterReading,
)
from .const import (
    CACHE_PARSER_VERSION,
    CONF_APARTMENT_LABEL,
    CONF_ORIGIN,
    DOMAIN,
    MAX_HISTORY_PAGES_PER_CYCLE,
    STORAGE_KEY,
    STORAGE_VERSION,
    UPDATE_INTERVAL_HOURS,
)

_LOGGER = logging.getLogger(__name__)


def _month_key(month: str) -> tuple[int, int]:
    """Sortează „11.2026" cronologic."""
    try:
        mm, yyyy = month.split(".")
        return int(yyyy), int(mm)
    except (ValueError, AttributeError):
        return (0, 0)


class TermoServiceCoordinator(DataUpdateCoordinator[AccountData]):
    """Citește contul TermoService o dată pe zi."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: TermoServiceClient
    ) -> None:
        """Pregătește coordinatorul și cache-ul de istoric."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(hours=UPDATE_INTERVAL_HOURS),
        )
        self.client = client
        self.origin: str = entry.data[CONF_ORIGIN]
        self.apartment_label: str = entry.data.get(CONF_APARTMENT_LABEL, "")
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{STORAGE_KEY}_{entry.entry_id}"
        )
        self._readings: dict[str, WaterReading] = {}
        self._payments: dict[str, Payment] = {}
        self._debts: dict[str, Debt] = {}
        self._totals = AccountTotals()
        self._history_imported = False
        self._water_pages_done = 0
        self._payment_pages_done = 0
        self._debt_pages_done = 0
        self._water_last_page = 0
        self._payment_last_page = 0
        self._debt_last_page = 0

    async def async_load_cache(self) -> None:
        """Încarcă istoricul salvat, ca să nu-l recitim de pe site la fiecare pornire."""
        if (stored := await self._store.async_load()) is None:
            return
        if int(stored.get("parser") or 1) < CACHE_PARSER_VERSION:
            # Cache scris de un parser care citea greșit cheia rândurilor: pagini
            # marcate ca făcute, zero rânduri extrase. Păstrăm doar garda (altfel
            # am pierde fereastra de 429) și reluăm importul de la zero.
            self.client.guard.restore(stored.get("guard") or {})
            _LOGGER.info(
                "Cache TermoService scris de un parser vechi (%s < %s): istoricul "
                "se recitește de la început",
                stored.get("parser") or 1,
                CACHE_PARSER_VERSION,
            )
            return
        for row in stored.get("readings", []):
            reading = WaterReading(month=row["month"], cells=row.get("cells", []))
            self._readings[reading.month] = reading
        for row in stored.get("payments", []):
            self._payments[self._payment_key(Payment(**row))] = Payment(**row)
        self._history_imported = bool(stored.get("history_imported"))
        self._water_pages_done = int(stored.get("water_pages_done") or 0)
        self._payment_pages_done = int(stored.get("payment_pages_done") or 0)
        self._water_last_page = int(stored.get("water_last_page") or 0)
        self._payment_last_page = int(stored.get("payment_last_page") or 0)
        for row in stored.get("debts", []):
            debt = Debt(**row)
            self._debts[debt.month] = debt
        self._totals = AccountTotals(**(stored.get("totals") or {}))
        self._debt_pages_done = int(stored.get("debt_pages_done") or 0)
        self._debt_last_page = int(stored.get("debt_last_page") or 0)
        self.client.guard.restore(stored.get("guard") or {})
        _LOGGER.debug(
            "Cache TermoService: %s luni consum, %s plăți, import complet=%s, blocat până la %s",
            len(self._readings),
            len(self._payments),
            self._history_imported,
            self.client.guard.blocked_until,
        )

    async def _async_save_cache(self) -> None:
        """Persistă istoricul, progresul importului și starea gărzii."""
        await self._store.async_save(
            {
                "parser": CACHE_PARSER_VERSION,
                "history_imported": self._history_imported,
                "water_pages_done": self._water_pages_done,
                "payment_pages_done": self._payment_pages_done,
                "water_last_page": self._water_last_page,
                "payment_last_page": self._payment_last_page,
                "debt_pages_done": self._debt_pages_done,
                "debt_last_page": self._debt_last_page,
                "guard": self.client.guard.as_dict(),
                "readings": [
                    {"month": r.month, "cells": r.cells} for r in self._readings.values()
                ],
                "payments": [vars(p) for p in self._payments.values()],
                "debts": [vars(d) for d in self._debts.values()],
                "totals": vars(self._totals),
            }
        )

    @staticmethod
    def _payment_key(payment: Payment) -> str:
        """Identitate stabilă pentru o plată, ca îmbinarea să nu dubleze."""
        return f"{payment.series}-{payment.number}-{payment.date}-{payment.amount}"

    async def _async_update_data(self) -> AccountData:
        """Un ciclu de citire."""
        before = self.client.guard.requests_today
        try:
            if not self._history_imported:
                await self._async_import_full_history()
            else:
                await self._async_refresh_recent()

            # Soldul curent se citește în fiecare ciclu, inclusiv în timpul
            # importului: e un singur request și e singura valoare care spune
            # dacă ai de plată acum.
            self._totals = await self.client.async_fetch_totals(self.origin)
            submitted = await self.client.async_fetch_submitted_months()
            await self._async_save_cache()
        except TermoServiceAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except TermoServiceRateLimited as err:
            # Nu reîncercăm: fiecare cerere în fereastra de 429 o prelungește.
            # Fereastra se salvează pe disc, altfel un reload ar șterge-o și HA
            # ar relua imediat cererile — bucla care a blocat contul.
            await self._async_save_cache()
            _LOGGER.warning(
                "TermoService oprit până la %s: %s", err.retry_at.isoformat(), err
            )
            raise UpdateFailed(str(err)) from err
        except TermoServiceError as err:
            raise UpdateFailed(str(err)) from err

        return AccountData(
            apartment_label=self.apartment_label,
            readings=sorted(self._readings.values(), key=lambda r: _month_key(r.month), reverse=True),
            payments=sorted(self._payments.values(), key=lambda p: p.date, reverse=True),
            debts=sorted(self._debts.values(), key=lambda d: d.month, reverse=True),
            totals=self._totals,
            index_submitted_months=submitted,
            requests_used=self.client.guard.requests_today - before,
        )

    async def _async_import_full_history(self) -> None:
        """Importă istoricul în tranșe, reluabil de unde a rămas.

        Nu se citește tot într-un singur ciclu: un burst de ~35 de pagini e
        exact ce declanșează limitarea. Progresul se salvează după fiecare
        pagină, deci un 429 la jumătate nu aruncă munca făcută.
        """
        budget = MAX_HISTORY_PAGES_PER_CYCLE
        water_done = 0 < self._water_last_page <= self._water_pages_done
        payments_done = 0 < self._payment_last_page <= self._payment_pages_done
        debts_done = 0 < self._debt_last_page <= self._debt_pages_done

        while budget > 0 and not water_done:
            page = self._water_pages_done + 1
            rows, last_page = await self.client.async_fetch_water_page(
                self.origin, page
            )
            for row in rows:
                self._readings[row.month] = row
            self._water_pages_done = page
            self._water_last_page = last_page
            await self._async_save_cache()
            budget -= 1
            water_done = page >= last_page

        while budget > 0 and not payments_done:
            page = self._payment_pages_done + 1
            payments, last_page = await self.client.async_fetch_payments_page(
                self.origin, page
            )
            for payment in payments:
                self._payments[self._payment_key(payment)] = payment
            self._payment_pages_done = page
            self._payment_last_page = last_page
            await self._async_save_cache()
            budget -= 1
            payments_done = page >= last_page

        while budget > 0 and not debts_done:
            page = self._debt_pages_done + 1
            debts, last_page = await self.client.async_fetch_debts_page(
                self.origin, page
            )
            for debt in debts:
                self._debts[debt.month] = debt
            self._debt_pages_done = page
            self._debt_last_page = last_page
            await self._async_save_cache()
            budget -= 1
            debts_done = page >= last_page

        self._history_imported = water_done and payments_done and debts_done
        _LOGGER.info(
            "Import istoric TermoService: %s luni consum (pag. %s), %s plăți (pag. %s), "
            "%s luni întreținere (pag. %s), complet=%s",
            len(self._readings),
            self._water_pages_done,
            len(self._payments),
            self._payment_pages_done,
            len(self._debts),
            self._debt_pages_done,
            self._history_imported,
        )

    async def _async_refresh_recent(self) -> None:
        """Doar prima pagină din fiecare listă, îmbinată peste cache."""
        rows, _ = await self.client.async_fetch_water_page(self.origin, 1)
        for row in rows:
            self._readings[row.month] = row
        payments, _ = await self.client.async_fetch_payments_page(self.origin, 1)
        for payment in payments:
            self._payments[self._payment_key(payment)] = payment
        debts, _ = await self.client.async_fetch_debts_page(self.origin, 1)
        for debt in debts:
            self._debts[debt.month] = debt

"""Coordinator pentru TermoService.

Strategia de requesturi: istoricul complet se importă o singură dată și se ține
în `.storage`, iar ciclul zilnic citește doar prima pagină din fiecare listă și
o îmbină peste cache. Un ciclu normal costă ~5 requesturi, nu 35.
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
    Payment,
    TermoServiceAuthError,
    TermoServiceClient,
    TermoServiceError,
    TermoServiceRateLimited,
    WaterReading,
)
from .const import (
    CONF_APARTMENT_LABEL,
    CONF_ORIGIN,
    DOMAIN,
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
        self._history_imported = False

    async def async_load_cache(self) -> None:
        """Încarcă istoricul salvat, ca să nu-l recitim de pe site la fiecare pornire."""
        if (stored := await self._store.async_load()) is None:
            return
        for row in stored.get("readings", []):
            reading = WaterReading(month=row["month"], cells=row.get("cells", []))
            self._readings[reading.month] = reading
        for row in stored.get("payments", []):
            self._payments[self._payment_key(Payment(**row))] = Payment(**row)
        self._history_imported = bool(stored.get("history_imported"))
        _LOGGER.debug(
            "Cache TermoService: %s luni consum, %s plăți, import complet=%s",
            len(self._readings),
            len(self._payments),
            self._history_imported,
        )

    async def _async_save_cache(self) -> None:
        """Persistă istoricul îmbinat."""
        await self._store.async_save(
            {
                "history_imported": self._history_imported,
                "readings": [
                    {"month": r.month, "cells": r.cells} for r in self._readings.values()
                ],
                "payments": [vars(p) for p in self._payments.values()],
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
                self._history_imported = True
            else:
                await self._async_refresh_recent()

            submitted = await self.client.async_fetch_submitted_months()
            await self._async_save_cache()
        except TermoServiceAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except TermoServiceRateLimited as err:
            # Nu reîncercăm: fiecare cerere în fereastra de 429 o prelungește.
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
            index_submitted_months=submitted,
            requests_used=self.client.guard.requests_today - before,
        )

    async def _async_import_full_history(self) -> None:
        """Parcurge toate paginile, o singură dată în viața integrării."""
        rows, last_page = await self.client.async_fetch_water_page(self.origin, 1)
        for row in rows:
            self._readings[row.month] = row
        for page in range(2, last_page + 1):
            rows, _ = await self.client.async_fetch_water_page(self.origin, page)
            for row in rows:
                self._readings[row.month] = row

        payments, last_page = await self.client.async_fetch_payments_page(self.origin, 1)
        for payment in payments:
            self._payments[self._payment_key(payment)] = payment
        for page in range(2, last_page + 1):
            payments, _ = await self.client.async_fetch_payments_page(self.origin, page)
            for payment in payments:
                self._payments[self._payment_key(payment)] = payment

        _LOGGER.info(
            "Import istoric TermoService: %s luni consum, %s plăți",
            len(self._readings),
            len(self._payments),
        )

    async def _async_refresh_recent(self) -> None:
        """Doar prima pagină din fiecare listă, îmbinată peste cache."""
        rows, _ = await self.client.async_fetch_water_page(self.origin, 1)
        for row in rows:
            self._readings[row.month] = row
        payments, _ = await self.client.async_fetch_payments_page(self.origin, 1)
        for payment in payments:
            self._payments[self._payment_key(payment)] = payment

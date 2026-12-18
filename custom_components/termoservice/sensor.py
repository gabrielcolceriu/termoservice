"""Senzorii TermoService Iași."""

from __future__ import annotations

from datetime import date

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .api import AccountData, Payment
from .const import (
    CONF_METER_NAMES,
    CONF_ORIGIN,
    CURRENCY_RON,
    DEFAULT_METER_NAMES,
    DOMAIN,
)
from .coordinator import TermoServiceCoordinator


def _payment_year(payment: Payment) -> int | None:
    """Anul unei plăți, din data ISO livrată de site."""
    parsed = dt_util.parse_datetime(payment.date) or dt_util.parse_date(payment.date)
    return parsed.year if parsed else None


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Creează senzorii pentru un apartament."""
    coordinator: TermoServiceCoordinator = hass.data[DOMAIN][entry.entry_id]
    meter_names: list[str] = entry.options.get(CONF_METER_NAMES, DEFAULT_METER_NAMES)

    entities: list[SensorEntity] = [
        TermoWaterTotalSensor(coordinator),
        TermoLastReadingMonthSensor(coordinator),
        TermoIndexSubmittedSensor(coordinator),
        TermoLastPaymentAmountSensor(coordinator),
        TermoLastPaymentDateSensor(coordinator),
        TermoPaidThisYearSensor(coordinator),
        TermoDueSensor(coordinator),
        TermoMaintenanceDueSensor(coordinator),
        TermoPenaltyDueSensor(coordinator),
        TermoRepairFundSensor(coordinator),
        TermoRollingFundSensor(coordinator),
        TermoDebtHistorySensor(coordinator),
        TermoPaymentHistorySensor(coordinator),
        TermoReadingHistorySensor(coordinator),
        TermoRequestsUsedSensor(coordinator),
    ]
    for position, name in enumerate(meter_names):
        entities.append(TermoMeterIndexSensor(coordinator, position, name))
        entities.append(TermoMeterConsumSensor(coordinator, position, name))
    async_add_entities(entities)


class TermoServiceEntity(CoordinatorEntity[TermoServiceCoordinator], SensorEntity):
    """Bază pentru senzorii TermoService."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: TermoServiceCoordinator, key: str) -> None:
        """Leagă senzorul de apartament."""
        super().__init__(coordinator)
        origin = coordinator.config_entry.data[CONF_ORIGIN]
        self._attr_unique_id = f"{origin}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, origin)},
            name=f"TermoService {coordinator.apartment_label}".strip(),
            manufacturer="TermoService Iași",
            model="Portal tsiasi.ro",
            configuration_url="https://tsiasi.ro/contul-meu/consum-apa",
        )

    @property
    def account(self) -> AccountData:
        """Datele ultimului ciclu."""
        return self.coordinator.data


class _MeterSensor(TermoServiceEntity):
    """Senzor legat de o coloană din tabelul de consum."""

    _attr_device_class = SensorDeviceClass.WATER
    _attr_native_unit_of_measurement = UnitOfVolume.CUBIC_METERS
    _suffix = ""

    def __init__(
        self, coordinator: TermoServiceCoordinator, position: int, name: str, key: str
    ) -> None:
        """Reține poziția coloanei; site-ul nu etichetează celulele."""
        super().__init__(coordinator, f"{key}_{position}")
        self._position = position
        self._attr_name = f"{name} {self._suffix}"


class TermoMeterIndexSensor(_MeterSensor):
    """Indexul contorului la ultima citire publicată."""

    _attr_icon = "mdi:counter"
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _suffix = "index"

    def __init__(
        self, coordinator: TermoServiceCoordinator, position: int, name: str
    ) -> None:
        """Creează senzorul de index."""
        super().__init__(coordinator, position, name, "index")

    @property
    def native_value(self) -> float | None:
        """Ultimul index raportat pentru coloana asta."""
        readings = self.account.readings
        return readings[0].index(self._position) if readings else None


class TermoMeterConsumSensor(_MeterSensor):
    """Consumul contorului în ultima lună publicată."""

    _attr_icon = "mdi:water"
    _attr_state_class = SensorStateClass.TOTAL
    _suffix = "consum lunar"

    def __init__(
        self, coordinator: TermoServiceCoordinator, position: int, name: str
    ) -> None:
        """Creează senzorul de consum."""
        super().__init__(coordinator, position, name, "consum")

    @property
    def native_value(self) -> float | None:
        """Consumul lunii curente pentru coloana asta."""
        readings = self.account.readings
        return readings[0].consum(self._position) if readings else None


class TermoWaterTotalSensor(TermoServiceEntity):
    """Consumul total de apă rece în ultima lună publicată."""

    _attr_name = "Consum apă rece lunar"
    _attr_icon = "mdi:water-pump"
    _attr_device_class = SensorDeviceClass.WATER
    _attr_native_unit_of_measurement = UnitOfVolume.CUBIC_METERS
    _attr_state_class = SensorStateClass.TOTAL

    def __init__(self, coordinator: TermoServiceCoordinator) -> None:
        """Creează senzorul de total."""
        super().__init__(coordinator, "consum_total")

    @property
    def native_value(self) -> float | None:
        """Suma consumurilor tuturor contoarelor."""
        readings = self.account.readings
        return readings[0].total_consum if readings else None


class TermoLastReadingMonthSensor(TermoServiceEntity):
    """Luna ultimei citiri publicate pe site."""

    _attr_name = "Ultima lună citită"
    _attr_icon = "mdi:calendar-month"

    def __init__(self, coordinator: TermoServiceCoordinator) -> None:
        """Creează senzorul de lună."""
        super().__init__(coordinator, "ultima_luna")

    @property
    def native_value(self) -> str | None:
        """Luna, în forma „MM.YYYY"."""
        readings = self.account.readings
        return readings[0].month if readings else None


class TermoIndexSubmittedSensor(TermoServiceEntity):
    """Confirmarea de pe site că indexul lunii curente a fost înregistrat.

    Înainte de redesign site-ul nu confirma nimic și starea se ținea local
    într-un `input_boolean`, care putea rămâne desincronizat. Acum răspunsul
    vine de la sursă, prin notificările `consumption-saved`.
    """

    _attr_name = "Index luna curentă"

    def __init__(self, coordinator: TermoServiceCoordinator) -> None:
        """Creează senzorul de confirmare."""
        super().__init__(coordinator, "index_trimis")

    @property
    def _current_month(self) -> str:
        return f"{date.today().month:02d}.{date.today().year}"

    @property
    def _submitted(self) -> bool:
        return self._current_month in self.account.index_submitted_months

    @property
    def native_value(self) -> str:
        """„Trimis" sau „Netrimis"."""
        return "Trimis" if self._submitted else "Netrimis"

    @property
    def icon(self) -> str:
        """Bifă când site-ul a confirmat."""
        return "mdi:water-check" if self._submitted else "mdi:water-alert"

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Lunile confirmate, ca să se vadă istoricul trimiterilor."""
        return {
            "luna": self._current_month,
            "luni_confirmate": sorted(self.account.index_submitted_months),
        }


class TermoLastPaymentAmountSensor(TermoServiceEntity):
    """Suma ultimei plăți înregistrate."""

    _attr_name = "Ultima plată"
    _attr_icon = "mdi:cash-check"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = CURRENCY_RON

    def __init__(self, coordinator: TermoServiceCoordinator) -> None:
        """Creează senzorul de sumă."""
        super().__init__(coordinator, "ultima_plata_suma")

    @property
    def native_value(self) -> float | None:
        """Suma, în lei."""
        payments = self.account.payments
        return round(payments[0].amount, 2) if payments else None

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Detaliile documentului de plată."""
        payments = self.account.payments
        if not payments:
            return {}
        last = payments[0]
        return {
            "destinatie": last.destination,
            "tip": last.type,
            "plătitor": last.payer,
            "serie": last.series,
            "numar": last.number,
        }


class TermoLastPaymentDateSensor(TermoServiceEntity):
    """Data ultimei plăți înregistrate."""

    _attr_name = "Data ultimei plăți"
    _attr_icon = "mdi:calendar-check"
    _attr_device_class = SensorDeviceClass.DATE

    def __init__(self, coordinator: TermoServiceCoordinator) -> None:
        """Creează senzorul de dată."""
        super().__init__(coordinator, "ultima_plata_data")

    @property
    def native_value(self) -> date | None:
        """Data plății."""
        payments = self.account.payments
        if not payments:
            return None
        parsed = dt_util.parse_datetime(payments[0].date)
        return parsed.date() if parsed else dt_util.parse_date(payments[0].date)


class TermoPaidThisYearSensor(TermoServiceEntity):
    """Cât s-a plătit de la începutul anului."""

    _attr_name = "Total plătit anul curent"
    _attr_icon = "mdi:cash-multiple"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = CURRENCY_RON

    def __init__(self, coordinator: TermoServiceCoordinator) -> None:
        """Creează senzorul anual."""
        super().__init__(coordinator, "total_plata_an")

    @property
    def native_value(self) -> float:
        """Suma plăților din anul în curs."""
        year = date.today().year
        return round(
            sum(p.amount for p in self.account.payments if _payment_year(p) == year), 2
        )


class TermoPaymentHistorySensor(TermoServiceEntity):
    """Istoricul complet de plăți, ca atribut."""

    _attr_name = "Istoric plăți"
    _attr_icon = "mdi:history"
    _attr_native_unit_of_measurement = "plăți"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: TermoServiceCoordinator) -> None:
        """Creează senzorul de istoric."""
        super().__init__(coordinator, "istoric_plati")

    @property
    def native_value(self) -> int:
        """Câte plăți știm."""
        return len(self.account.payments)

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Toate plățile, cele mai recente primele."""
        return {
            "plati": [
                {
                    "data": p.date,
                    "suma": p.amount,
                    "destinatie": p.destination,
                    "tip": p.type,
                }
                for p in self.account.payments
            ]
        }


class TermoReadingHistorySensor(TermoServiceEntity):
    """Istoricul complet de consum, ca atribut."""

    _attr_name = "Istoric consum"
    _attr_icon = "mdi:chart-line"
    _attr_native_unit_of_measurement = "luni"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: TermoServiceCoordinator) -> None:
        """Creează senzorul de istoric."""
        super().__init__(coordinator, "istoric_consum")

    @property
    def native_value(self) -> int:
        """Câte luni de citiri știm."""
        return len(self.account.readings)

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Lunile, cele mai recente primele."""
        return {
            "luni": [
                {"luna": r.month, "total": r.total_consum, "contoare": r.cells}
                for r in self.account.readings
            ]
        }


class _TotalsSensor(TermoServiceEntity):
    """Bază pentru componentele soldului curent."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = CURRENCY_RON

    _field: str = ""

    @property
    def native_value(self) -> float:
        """Componenta, în lei."""
        return round(getattr(self.account.totals, self._field), 2)


class TermoDueSensor(_TotalsSensor):
    """Cât e de plată acum, în total."""

    _attr_name = "De plată"
    _attr_icon = "mdi:cash-clock"
    _field = "due"

    def __init__(self, coordinator: TermoServiceCoordinator) -> None:
        """Creează senzorul de sold."""
        super().__init__(coordinator, "de_plata")

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Defalcarea soldului."""
        totals = self.account.totals
        return {
            "intretinere": totals.maintenance,
            "penalitati": totals.penalty,
            "fond_reparatii": totals.repair_fund,
            "fond_rulment": totals.rolling_fund,
            "penalitati_calculate_la": totals.penalty_calculated_at,
        }


class TermoMaintenanceDueSensor(_TotalsSensor):
    """Partea de întreținere din soldul curent."""

    _attr_name = "Întreținere de plată"
    _attr_icon = "mdi:home-city"
    _field = "maintenance"

    def __init__(self, coordinator: TermoServiceCoordinator) -> None:
        """Creează senzorul de întreținere."""
        super().__init__(coordinator, "intretinere_de_plata")


class TermoPenaltyDueSensor(_TotalsSensor):
    """Penalitățile acumulate."""

    _attr_name = "Penalități"
    _attr_icon = "mdi:alert-circle-outline"
    _field = "penalty"

    def __init__(self, coordinator: TermoServiceCoordinator) -> None:
        """Creează senzorul de penalități."""
        super().__init__(coordinator, "penalitati")

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Data la care au fost calculate."""
        return {"calculate_la": self.account.totals.penalty_calculated_at}


class TermoRepairFundSensor(_TotalsSensor):
    """Fondul de reparații."""

    _attr_name = "Fond reparații"
    _attr_icon = "mdi:hammer-wrench"
    _field = "repair_fund"

    def __init__(self, coordinator: TermoServiceCoordinator) -> None:
        """Creează senzorul de fond reparații."""
        super().__init__(coordinator, "fond_reparatii")


class TermoRollingFundSensor(_TotalsSensor):
    """Fondul de rulment."""

    _attr_name = "Fond rulment"
    _attr_icon = "mdi:cash-sync"
    _field = "rolling_fund"

    def __init__(self, coordinator: TermoServiceCoordinator) -> None:
        """Creează senzorul de fond rulment."""
        super().__init__(coordinator, "fond_rulment")


class TermoDebtHistorySensor(TermoServiceEntity):
    """Istoricul de întreținere facturată, ca atribut."""

    _attr_name = "Istoric întreținere"
    _attr_icon = "mdi:file-document-multiple-outline"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: TermoServiceCoordinator) -> None:
        """Creează senzorul de istoric."""
        super().__init__(coordinator, "istoric_intretinere")

    @property
    def native_value(self) -> int:
        """Câte luni de întreținere sunt în cache."""
        return len(self.account.debts)

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Lunile facturate, cu defalcare."""
        return {
            "luni": [
                {
                    "luna": d.month,
                    "emisa_la": d.listed_at,
                    "incasat_pana_la": d.collected_until,
                    "total": d.month_total,
                    "restanta": d.arrears,
                    "penalitate": d.penalty,
                    "ajutor_incalzire": d.heating_aid,
                    "lista_individuala": d.slip_url,
                }
                for d in self.account.debts
            ]
        }


class TermoRequestsUsedSensor(TermoServiceEntity):
    """Câte requesturi a consumat ultimul ciclu.

    Diagnostic util: dacă sare peste câteva unități, ceva reîncearcă în buclă
    și riscăm iar blocarea contului.
    """

    entity_description = SensorEntityDescription(
        key="requesturi",
        name="Requesturi ultimul ciclu",
        icon="mdi:counter",
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
    )

    def __init__(self, coordinator: TermoServiceCoordinator) -> None:
        """Creează senzorul de diagnostic."""
        super().__init__(coordinator, "requesturi")

    @property
    def native_value(self) -> int:
        """Numărul de requesturi din ciclul curent."""
        return self.account.requests_used

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Starea gărzii de rate limiting."""
        guard = self.coordinator.client.guard
        blocked = guard.blocked_until
        return {
            "requesturi_24h": guard.requests_today,
            "blocat_pana": blocked.isoformat() if blocked else None,
        }

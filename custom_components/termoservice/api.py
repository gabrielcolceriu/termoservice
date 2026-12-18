"""Client pentru contul TermoService Iași (tsiasi.ro).

Site-ul e o aplicație Laravel + Inertia.js: fiecare pagină returnează JSON dacă
îi trimiți headerele `X-Inertia` și `X-Inertia-Version`, iar tabelele mari se
iau prin „partial reload" (`X-Inertia-Partial-Data`), care livrează un singur
prop paginat. Nu există scraping de HTML în afară de extragerea versiunii și a
tokenului CSRF din pagina de login.

Clientul atinge doar rutele din `const.py`. Nu descoperă și nu ghicește rute.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import html
import json
import logging
import re
from typing import Any
from urllib.parse import unquote

import aiohttp

from homeassistant.util import dt as dt_util

from .const import (
    BASE_URL,
    COMPONENT_CONSUMPTION,
    COMPONENT_NOTIFICATIONS,
    COMPONENT_PAYMENTS,
    COMPONENT_SUMMARY,
    MAX_REQUESTS_PER_DAY,
    MIN_REQUEST_INTERVAL_SECONDS,
    NOTIFICATION_CONSUMPTION_SAVED,
    PATH_CONSUMPTION,
    PATH_LOGIN,
    PATH_NOTIFICATIONS,
    PATH_DEBTS,
    PATH_PAYMENTS,
    RATE_LIMIT_COOLDOWN_HOURS,
)

_LOGGER = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_RE_DATA_PAGE = re.compile(r'data-page="([^"]*)"')
_RE_CSRF = re.compile(
    r'name="csrf-token"\s+content="([^"]+)"|content="([^"]+)"\s+name="csrf-token"'
)


class TermoServiceError(Exception):
    """Eroare generică la comunicarea cu tsiasi.ro."""


class TermoServiceAuthError(TermoServiceError):
    """Credențiale respinse."""


class TermoServiceRateLimited(TermoServiceError):
    """Serverul a răspuns 429 sau bugetul propriu de requesturi s-a epuizat."""

    def __init__(self, message: str, retry_at: datetime) -> None:
        """Reține până când e inutil să mai încercăm."""
        super().__init__(message)
        self.retry_at = retry_at


class RequestGuard:
    """Limitează requesturile către tsiasi.ro.

    Trei reguli, toate necesare: o pauză între cereri consecutive (ca să nu
    arătăm ca un burst), un buget zilnic (ca o eroare de programare să nu se
    transforme în buclă), și o oprire totală după 429 (reîncercarea prelungește
    fereastra impusă de server).
    """

    def __init__(self) -> None:
        """Pornește cu bugetul plin."""
        self._last_request: datetime | None = None
        self._window_start: datetime | None = None
        self._count = 0
        self._blocked_until: datetime | None = None

    @property
    def blocked_until(self) -> datetime | None:
        """Momentul până la care refuzăm orice cerere, dacă există."""
        return self._blocked_until

    @property
    def requests_today(self) -> int:
        """Câte requesturi s-au făcut în fereastra curentă de 24h."""
        return self._count

    def block(self, hours: float = RATE_LIMIT_COOLDOWN_HOURS) -> datetime:
        """Interzice orice cerere pentru `hours` ore și întoarce termenul."""
        self._blocked_until = dt_util.utcnow() + timedelta(hours=hours)
        return self._blocked_until

    def as_dict(self) -> dict[str, Any]:
        """Starea gărzii, pentru persistare."""
        return {
            "blocked_until": self._blocked_until.isoformat()
            if self._blocked_until
            else None,
            "window_start": self._window_start.isoformat()
            if self._window_start
            else None,
            "count": self._count,
        }

    def restore(self, stored: dict[str, Any]) -> None:
        """Reia starea de dinainte de repornire.

        Fără asta, un reload al integrării ar șterge atât fereastra de 429 cât
        și bugetul consumat — adică exact bucla care a dus la blocarea contului.
        """
        if raw := stored.get("blocked_until"):
            self._blocked_until = dt_util.parse_datetime(raw)
        if raw := stored.get("window_start"):
            self._window_start = dt_util.parse_datetime(raw)
        self._count = int(stored.get("count") or 0)

    async def acquire(self) -> None:
        """Așteaptă până e permis un request, sau refuză definitiv."""
        now = dt_util.utcnow()

        if self._blocked_until is not None:
            if now < self._blocked_until:
                raise TermoServiceRateLimited(
                    "Oprit după un 429 de la tsiasi.ro", self._blocked_until
                )
            self._blocked_until = None

        if self._window_start is None or now - self._window_start > timedelta(hours=24):
            self._window_start = now
            self._count = 0

        if self._count >= MAX_REQUESTS_PER_DAY:
            retry_at = self._window_start + timedelta(hours=24)
            raise TermoServiceRateLimited(
                f"Buget propriu epuizat ({MAX_REQUESTS_PER_DAY} requesturi/24h)",
                retry_at,
            )

        if self._last_request is not None:
            elapsed = (now - self._last_request).total_seconds()
            if elapsed < MIN_REQUEST_INTERVAL_SECONDS:
                await asyncio.sleep(MIN_REQUEST_INTERVAL_SECONDS - elapsed)

        self._count += 1
        self._last_request = dt_util.utcnow()


@dataclass
class WaterReading:
    """O lună de citiri, pozițional pe contoare."""

    month: str
    cells: list[dict[str, Any]] = field(default_factory=list)

    def index(self, position: int) -> float | None:
        """Indexul contorului de pe poziția dată."""
        return _as_float(self.cells[position].get("index")) if position < len(self.cells) else None

    def consum(self, position: int) -> float | None:
        """Consumul contorului de pe poziția dată."""
        return _as_float(self.cells[position].get("consum")) if position < len(self.cells) else None

    @property
    def total_consum(self) -> float:
        """Suma consumurilor tuturor contoarelor din luna asta."""
        return sum(_as_float(c.get("consum")) or 0.0 for c in self.cells)


@dataclass
class Payment:
    """O plată din istoric."""

    date: str
    amount: float
    destination: str | None
    type: str | None
    payer: str | None
    series: str | None = None
    number: int | None = None


@dataclass
class Debt:
    """O lună de întreținere facturată."""

    month: str
    listed_at: str | None = None
    collected_until: str | None = None
    month_total: float = 0.0
    arrears: float = 0.0
    penalty: float = 0.0
    heating_aid: float | None = None
    slip_url: str | None = None


@dataclass
class AccountTotals:
    """Soldul curent, pe componente."""

    due: float = 0.0
    maintenance: float = 0.0
    penalty: float = 0.0
    repair_fund: float = 0.0
    rolling_fund: float = 0.0
    penalty_calculated_at: str | None = None


@dataclass
class AccountData:
    """Tot ce citim într-un ciclu."""

    apartment_label: str = ""
    readings: list[WaterReading] = field(default_factory=list)
    payments: list[Payment] = field(default_factory=list)
    debts: list[Debt] = field(default_factory=list)
    totals: AccountTotals = field(default_factory=AccountTotals)
    index_submitted_months: set[str] = field(default_factory=set)
    requests_used: int = 0


def _as_float(value: Any) -> float | None:
    """Convertește o celulă din tabel în float, tolerând virgula și golul."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).replace(",", ".").replace(" ", ""))
    except ValueError:
        return None


class TermoServiceClient:
    """Sesiune autentificată pe tsiasi.ro."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        email: str,
        password: str,
        guard: RequestGuard | None = None,
    ) -> None:
        """Pregătește clientul fără să atingă rețeaua."""
        self._session = session
        self._email = email
        self._password = password
        self._guard = guard or RequestGuard()
        self._version: str | None = None
        self._logged_in = False

    @property
    def guard(self) -> RequestGuard:
        """Garda de rate limiting, partajabilă între reconfigurări."""
        return self._guard

    async def _request(
        self,
        path: str,
        *,
        data: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        partial: tuple[str, str] | None = None,
        expect_json: bool = False,
    ) -> tuple[int, str]:
        """Trimite o cerere, respectând garda. Întoarce (status, body)."""
        await self._guard.acquire()

        headers = {"User-Agent": USER_AGENT, "Accept-Language": "ro-RO,ro;q=0.9"}
        if self._version:
            headers["X-Inertia"] = "true"
            headers["X-Inertia-Version"] = self._version
            headers["Accept"] = "text/html, application/xhtml+xml"
            headers["X-Requested-With"] = "XMLHttpRequest"
        if partial is not None:
            props, component = partial
            headers["X-Inertia-Partial-Data"] = props
            headers["X-Inertia-Partial-Component"] = component
        if data is not None:
            headers["Origin"] = BASE_URL
            headers["Referer"] = f"{BASE_URL}{PATH_LOGIN}"
            if token := self._xsrf_token():
                headers["X-XSRF-TOKEN"] = token

        url = f"{BASE_URL}{path}"
        try:
            if data is None:
                response = await self._session.get(url, params=params, headers=headers)
            else:
                response = await self._session.post(url, data=data, headers=headers)
            async with response:
                body = await response.text()
                status = response.status
        except aiohttp.ClientError as err:
            raise TermoServiceError(f"Cerere eșuată către {path}: {err}") from err
        except TimeoutError as err:
            raise TermoServiceError(f"Timeout la {path}") from err

        if status == 429:
            retry_at = self._guard.block()
            self._logged_in = False
            raise TermoServiceRateLimited(
                "tsiasi.ro a răspuns 429 (prea multe cereri)", retry_at
            )
        if status in (401, 419):
            # 419 = sesiune/CSRF expirate la Laravel.
            self._logged_in = False
            raise TermoServiceAuthError(f"Sesiune respinsă la {path} (HTTP {status})")
        if expect_json and not body.lstrip().startswith("{"):
            raise TermoServiceError(
                f"{path} a răspuns HTTP {status} fără JSON "
                f"(probabil s-a schimbat structura site-ului)"
            )
        return status, body

    def _xsrf_token(self) -> str | None:
        """Tokenul XSRF din cookie, decodat."""
        for cookie in self._session.cookie_jar:
            if cookie.key == "XSRF-TOKEN":
                return unquote(cookie.value)
        return None

    async def async_login(self) -> None:
        """Autentifică sesiunea. Două requesturi, fără retry."""
        self._version = None
        _, body = await self._request(PATH_LOGIN)

        if (match := _RE_DATA_PAGE.search(body)) is None:
            raise TermoServiceError(
                "Pagina de login nu conține obiectul Inertia (`data-page`) — "
                "site-ul s-a schimbat din nou"
            )
        try:
            page = json.loads(html.unescape(match.group(1)))
        except json.JSONDecodeError as err:
            raise TermoServiceError("`data-page` neparsabil") from err
        self._version = page.get("version")

        csrf_match = _RE_CSRF.search(body)
        csrf = (csrf_match.group(1) or csrf_match.group(2)) if csrf_match else None
        if not csrf:
            raise TermoServiceError("Lipsește `<meta name=\"csrf-token\">` în pagina de login")

        status, body = await self._request(
            PATH_LOGIN,
            data={"email": self._email, "password": self._password, "_token": csrf},
        )
        # Inertia semnalează login reușit cu 409 + X-Inertia-Location, sau 302.
        # Un 200 cu JSON înseamnă că a re-randat formularul, deci a eșuat.
        if status == 200 and body.lstrip().startswith("{"):
            errors = json.loads(body).get("props", {}).get("errors") or {}
            raise TermoServiceAuthError(
                f"Autentificare respinsă: {errors or 'credențiale greșite'}"
            )
        self._logged_in = True

    async def _async_partial(
        self,
        path: str,
        props: str,
        component: str,
        page: int | None = None,
        origin: str | None = None,
    ) -> dict[str, Any]:
        """Cere unul sau mai multe props prin partial reload Inertia."""
        if not self._logged_in:
            await self.async_login()
        params: dict[str, Any] = {}
        if page and page > 1:
            params["page"] = page
        if origin:
            params["apartament"] = origin
        _, body = await self._request(
            path, params=params or None, partial=(props, component), expect_json=True
        )
        return json.loads(body).get("props", {})

    async def async_fetch_apartment(self) -> tuple[str, str]:
        """Întoarce (origin, label) pentru primul apartament din cont."""
        props = await self._async_partial(
            PATH_CONSUMPTION, "apartments", COMPONENT_CONSUMPTION
        )
        apartments = props.get("apartments") or []
        if not apartments:
            raise TermoServiceError("Contul nu are niciun apartament asociat")
        first = apartments[0]
        origin = str(first.get("origin") or first.get("origine") or "")
        if not origin:
            raise TermoServiceError("Apartamentul nu are `origin`")
        return origin, str(first.get("label") or "")

    async def async_fetch_water_page(
        self, origin: str, page: int = 1
    ) -> tuple[list[WaterReading], int]:
        """O pagină de istoric consum apă. Întoarce (citiri, număr_total_pagini)."""
        if not self._logged_in:
            await self.async_login()
        params: dict[str, Any] = {"apartament": origin}
        if page > 1:
            params["page"] = page
        _, body = await self._request(
            PATH_CONSUMPTION,
            params=params,
            partial=("history", COMPONENT_CONSUMPTION),
            expect_json=True,
        )
        history = json.loads(body).get("props", {}).get("history") or {}
        rows = [
            WaterReading(month=str(row.get("month") or ""), cells=row.get("cells") or [])
            # Cheia e `rows`, nu `data`. Pe /contul-meu/sume-de-plata aceeași
            # structură folosește `data`; nu există un contract comun între pagini.
            for row in history.get("rows") or []
        ]
        last_page = int((history.get("meta") or {}).get("last_page") or 1)
        return rows, last_page

    async def async_fetch_payments_page(
        self, origin: str, page: int = 1
    ) -> tuple[list[Payment], int]:
        """O pagină de istoric plăți. Întoarce (plăți, număr_total_pagini)."""
        if not self._logged_in:
            await self.async_login()
        params: dict[str, Any] = {"apartament": origin}
        if page > 1:
            params["page"] = page
        _, body = await self._request(
            PATH_PAYMENTS,
            params=params,
            partial=("payments", COMPONENT_PAYMENTS),
            expect_json=True,
        )
        payments_prop = json.loads(body).get("props", {}).get("payments") or {}
        rows = [
            Payment(
                date=str(row.get("date") or ""),
                amount=_as_float(row.get("amount")) or 0.0,
                destination=row.get("destination"),
                type=row.get("type"),
                payer=row.get("payer"),
                series=row.get("series"),
                number=row.get("number"),
            )
            for row in payments_prop.get("data") or []
        ]
        last_page = int((payments_prop.get("meta") or {}).get("last_page") or 1)
        return rows, last_page

    async def async_fetch_debts_page(
        self, origin: str, page: int = 1
    ) -> tuple[list[Debt], int]:
        """O pagină de istoric întreținere. Întoarce (facturi, număr_total_pagini).

        Atenție: pagina asta paginează cu `apt`, nu cu `page` ca celelalte, iar
        rândurile stau sub `data`, nu sub `rows`. Ambele verificate pe site.
        """
        if not self._logged_in:
            await self.async_login()
        params: dict[str, Any] = {"apartament": origin}
        if page > 1:
            params["apt"] = page
        _, body = await self._request(
            PATH_DEBTS,
            params=params,
            partial=("apartmentDebts", COMPONENT_SUMMARY),
            expect_json=True,
        )
        prop = json.loads(body).get("props", {}).get("apartmentDebts") or {}
        rows = [
            Debt(
                month=str(row.get("month") or ""),
                listed_at=row.get("listed_at"),
                collected_until=row.get("collected_until"),
                month_total=_as_float(row.get("month_total")) or 0.0,
                arrears=_as_float(row.get("arrears")) or 0.0,
                penalty=_as_float(row.get("penalty")) or 0.0,
                heating_aid=_as_float(row.get("heating_aid")),
                slip_url=row.get("slip_url"),
            )
            for row in prop.get("data") or []
        ]
        last_page = int((prop.get("meta") or {}).get("last_page") or 1)
        return rows, last_page

    async def async_fetch_totals(self, origin: str) -> AccountTotals:
        """Soldul curent, pe componente."""
        props = await self._async_partial(
            PATH_DEBTS, "apartmentPanel", COMPONENT_SUMMARY, origin=origin
        )
        totals = ((props.get("apartmentPanel") or {}).get("totals")) or {}
        return AccountTotals(
            due=_as_float(totals.get("due")) or 0.0,
            maintenance=_as_float(totals.get("maintenance")) or 0.0,
            penalty=_as_float(totals.get("penalty")) or 0.0,
            repair_fund=_as_float(totals.get("repair_fund")) or 0.0,
            rolling_fund=_as_float(totals.get("rolling_fund")) or 0.0,
            penalty_calculated_at=totals.get("penalty_calculated_at"),
        )

    async def async_fetch_submitted_months(self) -> set[str]:
        """Lunile pentru care site-ul confirmă indexul, din notificări.

        Până la redesign, site-ul nu confirma nimic și starea se ținea local
        într-un `input_boolean`. Acum emite notificări `consumption-saved`, deci
        confirmarea vine de la sursă.
        """
        props = await self._async_partial(
            PATH_NOTIFICATIONS, "notifications", COMPONENT_NOTIFICATIONS
        )
        months: set[str] = set()
        for item in (props.get("notifications") or {}).get("data") or []:
            if item.get("type") != NOTIFICATION_CONSUMPTION_SAVED:
                continue
            created = item.get("created_at")
            if not created:
                continue
            if (parsed := dt_util.parse_datetime(created)) is not None:
                months.add(f"{parsed.month:02d}.{parsed.year}")
        return months

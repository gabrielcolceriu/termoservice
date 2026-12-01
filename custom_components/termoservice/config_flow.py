"""Config flow pentru TermoService Iași."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .api import TermoServiceAuthError, TermoServiceClient, TermoServiceRateLimited
from .const import (
    CONF_APARTMENT_LABEL,
    CONF_EMAIL,
    CONF_METER_NAMES,
    CONF_ORIGIN,
    CONF_PASSWORD,
    DEFAULT_METER_NAMES,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

STEP_USER_SCHEMA = vol.Schema(
    {vol.Required(CONF_EMAIL): str, vol.Required(CONF_PASSWORD): str}
)


class TermoServiceConfigFlow(ConfigFlow, domain=DOMAIN):
    """Cere credențialele și descoperă apartamentul."""

    VERSION = 2

    async def _async_validate(self, email: str, password: str) -> tuple[str, str]:
        """Autentifică și întoarce (origin, label)."""
        session = async_create_clientsession(self.hass)
        client = TermoServiceClient(session, email, password)
        await client.async_login()
        return await client.async_fetch_apartment()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pasul inițial."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                origin, label = await self._async_validate(
                    user_input[CONF_EMAIL], user_input[CONF_PASSWORD]
                )
            except TermoServiceAuthError:
                errors["base"] = "invalid_auth"
            except TermoServiceRateLimited:
                errors["base"] = "rate_limited"
            except Exception:
                _LOGGER.exception("Eroare neașteptată la configurarea TermoService")
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(origin)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=label or f"TermoService {origin}",
                    data={
                        CONF_EMAIL: user_input[CONF_EMAIL],
                        CONF_PASSWORD: user_input[CONF_PASSWORD],
                        CONF_ORIGIN: origin,
                        CONF_APARTMENT_LABEL: label,
                    },
                )

        return self.async_show_form(
            step_id="user", data_schema=STEP_USER_SCHEMA, errors=errors
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Sesiunea a fost respinsă — cere parola din nou."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirmă credențialele noi."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                await self._async_validate(
                    user_input[CONF_EMAIL], user_input[CONF_PASSWORD]
                )
            except TermoServiceAuthError:
                errors["base"] = "invalid_auth"
            except TermoServiceRateLimited:
                errors["base"] = "rate_limited"
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={
                        CONF_EMAIL: user_input[CONF_EMAIL],
                        CONF_PASSWORD: user_input[CONF_PASSWORD],
                    },
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_EMAIL, default=entry.data[CONF_EMAIL]): str,
                    vol.Required(CONF_PASSWORD): str,
                }
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> TermoServiceOptionsFlow:
        """Opțiunile se reduc la numele contoarelor."""
        return TermoServiceOptionsFlow()


class TermoServiceOptionsFlow(OptionsFlow):
    """Numele contoarelor, în ordinea coloanelor din tabel."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Un singur câmp: lista de nume, separate prin virgulă."""
        if user_input is not None:
            names = [
                name.strip()
                for name in user_input[CONF_METER_NAMES].split(",")
                if name.strip()
            ]
            return self.async_create_entry(data={CONF_METER_NAMES: names})

        current = self.config_entry.options.get(CONF_METER_NAMES, DEFAULT_METER_NAMES)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {vol.Required(CONF_METER_NAMES, default=", ".join(current)): str}
            ),
        )

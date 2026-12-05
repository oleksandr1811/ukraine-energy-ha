"""Config flow: paste the API key from the bot, confirm the found queues."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_API_KEY
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
import voluptuous as vol

from .api import (
    UkraineEnergyApiClient,
    UkraineEnergyAuthError,
    UkraineEnergyBannedError,
    UkraineEnergyConnectionError,
    UkraineEnergyError,
)
from .const import BOT_URL, DOMAIN, NAME, USER_AGENT
from .models import parse_queue_info

_LOGGER = logging.getLogger(__name__)

KEY_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_API_KEY): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="off")
        )
    }
)


def _queue_lines(me: dict[str, Any]) -> str:
    lines = []
    for raw in me.get("queues") or ():
        info = parse_queue_info(raw)
        if info is None:
            continue
        details = ", ".join(part for part in (info.operator, info.region) if part)
        title = f"**{info.name}** — {info.title}" if info.name else f"**{info.title}**"
        lines.append(f"- {title}" + (f" ({details})" if details else ""))
    return "\n".join(lines)


class UkraineEnergyConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the config flow."""

    VERSION = 1
    MINOR_VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._api_key: str | None = None
        self._me: dict[str, Any] = {}

    async def _async_validate(self, api_key: str) -> tuple[dict[str, Any] | None, str | None]:
        """Check a key; return the account or an error key."""
        client = UkraineEnergyApiClient(
            async_get_clientsession(self.hass), api_key, user_agent=USER_AGENT
        )
        try:
            me = await client.async_get_me()
        except UkraineEnergyAuthError:
            return None, "invalid_auth"
        except UkraineEnergyBannedError:
            return None, "banned"
        except UkraineEnergyConnectionError:
            return None, "cannot_connect"
        except UkraineEnergyError:
            _LOGGER.exception("Unexpected answer from the %s API", NAME)
            return None, "unknown"
        if me.get("userId") is None:
            return None, "unknown"
        return me, None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Step 1: explain how to get a key and ask for it."""
        errors: dict[str, str] = {}
        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()
            me, error = await self._async_validate(api_key)
            if me is not None and not _queue_lines(me):
                error = "no_queues"
            if error:
                errors["base"] = error
            else:
                assert me is not None
                await self.async_set_unique_id(str(me["userId"]))
                self._abort_if_unique_id_configured(updates={CONF_API_KEY: api_key})
                self._api_key = api_key
                self._me = me
                return await self.async_step_confirm()
        return self.async_show_form(
            step_id="user",
            data_schema=KEY_SCHEMA,
            errors=errors,
            description_placeholders={"bot_url": BOT_URL},
        )

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 2: show what was found and finish."""
        if user_input is not None:
            return self.async_create_entry(title=NAME, data={CONF_API_KEY: self._api_key})
        plan = "Premium" if self._me.get("plan") == "premium" else "Free"
        return self.async_show_form(
            step_id="confirm",
            description_placeholders={
                "plan": plan,
                "queues": _queue_lines(self._me),
                "bot_url": BOT_URL,
            },
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Start re-authentication (the key was replaced in the bot)."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new key."""
        return await self._async_step_new_key("reauth_confirm", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Replace the key of an existing entry."""
        return await self._async_step_new_key("reconfigure", user_input)

    async def _async_step_new_key(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()
            me, error = await self._async_validate(api_key)
            if error:
                errors["base"] = error
            else:
                assert me is not None
                await self.async_set_unique_id(str(me["userId"]))
                self._abort_if_unique_id_mismatch(reason="wrong_account")
                entry = (
                    self._get_reauth_entry()
                    if self.source == SOURCE_REAUTH
                    else self._get_reconfigure_entry()
                )
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_API_KEY: api_key}
                )
        return self.async_show_form(
            step_id=step_id,
            data_schema=KEY_SCHEMA,
            errors=errors,
            description_placeholders={"bot_url": BOT_URL},
        )

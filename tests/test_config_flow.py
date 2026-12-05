"""Tests of the config flow."""

from __future__ import annotations

from collections.abc import Generator
from datetime import date
from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ukraine_energy.api import (
    UkraineEnergyAuthError,
    UkraineEnergyBannedError,
    UkraineEnergyConnectionError,
    UkraineEnergyError,
)
from custom_components.ukraine_energy.const import DOMAIN

from .conftest import API_KEY, USER_ID, default_queue, make_day, me_payload


@pytest.fixture
def me() -> dict:
    """Return a /v1/me answer with one queue."""
    return me_payload([default_queue(make_day(date(2026, 12, 5)))])


@pytest.fixture
def mock_get_me(me: dict) -> Generator[AsyncMock]:
    """Patch the key check."""
    with patch(
        "custom_components.ukraine_energy.config_flow.UkraineEnergyApiClient.async_get_me",
        return_value=me,
    ) as mock:
        yield mock


@pytest.fixture
def mock_setup() -> Generator[AsyncMock]:
    """Do not set up the entry after the flow."""
    with patch("custom_components.ukraine_energy.async_setup_entry", return_value=True) as mock:
        yield mock


async def test_full_flow(
    hass: HomeAssistant, mock_get_me: AsyncMock, mock_setup: AsyncMock
) -> None:
    """Key -> confirmation with the found queues -> entry."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: f"  {API_KEY}\n"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"
    placeholders = result["description_placeholders"]
    assert placeholders["plan"] == "Free"
    assert (
        "**Дім** — Черга 3.1 (Хмельницькобленерго, Хмельницька область)" in placeholders["queues"]
    )

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Ukraine Energy"
    assert result["data"] == {CONF_API_KEY: API_KEY}
    assert result["result"].unique_id == str(USER_ID)
    assert len(mock_setup.mock_calls) == 1


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (UkraineEnergyAuthError(401, "unauthorized"), "invalid_auth"),
        (UkraineEnergyBannedError(403, "account_banned"), "banned"),
        (UkraineEnergyConnectionError("boom"), "cannot_connect"),
        (UkraineEnergyError("weird"), "unknown"),
    ],
)
async def test_errors_and_recovery(
    hass: HomeAssistant,
    mock_get_me: AsyncMock,
    mock_setup: AsyncMock,
    error: Exception,
    reason: str,
) -> None:
    """Errors are shown on the form and the user can retry."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    me = mock_get_me.return_value
    mock_get_me.side_effect = error
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "te_bad"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": reason}

    mock_get_me.side_effect = None
    mock_get_me.return_value = me
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: API_KEY}
    )
    assert result["step_id"] == "confirm"


async def test_no_queues(
    hass: HomeAssistant, mock_get_me: AsyncMock, mock_setup: AsyncMock
) -> None:
    """Without queues in the bot the user is told to add them first."""
    mock_get_me.return_value = me_payload([])
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: API_KEY}
    )
    assert result["errors"] == {"base": "no_queues"}


async def test_already_configured_updates_key(
    hass: HomeAssistant, mock_entry: MockConfigEntry, mock_get_me: AsyncMock, mock_setup: AsyncMock
) -> None:
    """Adding the same account again just stores the newer key."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "te_newer"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_entry.data[CONF_API_KEY] == "te_newer"


async def test_reauth(
    hass: HomeAssistant, mock_entry: MockConfigEntry, mock_get_me: AsyncMock, mock_setup: AsyncMock
) -> None:
    """A replaced key is entered again."""
    result = await mock_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    mock_get_me.side_effect = UkraineEnergyAuthError(401, "unauthorized")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "te_old"}
    )
    assert result["errors"] == {"base": "invalid_auth"}
    mock_get_me.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "te_fresh"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_entry.data[CONF_API_KEY] == "te_fresh"


async def test_reauth_wrong_account(
    hass: HomeAssistant, mock_entry: MockConfigEntry, mock_get_me: AsyncMock, mock_setup: AsyncMock
) -> None:
    """A key of another Telegram account is refused."""
    mock_get_me.return_value = {**mock_get_me.return_value, "userId": 42}
    result = await mock_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "te_other"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert mock_entry.data[CONF_API_KEY] == API_KEY


async def test_reconfigure(
    hass: HomeAssistant, mock_entry: MockConfigEntry, mock_get_me: AsyncMock, mock_setup: AsyncMock
) -> None:
    """The key can be changed from the integration page."""
    result = await mock_entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "te_changed"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_entry.data[CONF_API_KEY] == "te_changed"

"""Shared fixtures for Haus macht mit."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest
import pytest_asyncio
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
)
from homeassistant.helpers import (
    entity_registry as er,
)
from pytest_homeassistant.common import (
    MockConfigEntry,
)

from custom_components.haus_macht_mit.const import DOMAIN
from custom_components.haus_macht_mit_module.const import DOMAIN as MODULE

sys.path.insert(0, str(Path(__file__).parents[1]))

@pytest.fixture(autouse=True)
def eigene_erweiterungen(enable_custom_integrations):
    """Enable custom integrations in the test instance."""


@pytest.fixture(autouse=True)
def freigeschaltet(request, monkeypatch):
    """Open all modules, except for tests of the activation itself."""
    if not getattr(request.module, "ECHTE_FREISCHALTUNG", False):
        from custom_components.haus_macht_mit_module.freischaltung import Freischaltung

        monkeypatch.setattr(Freischaltung, "frei", lambda self: True)


@pytest.fixture
def eintrag(hass: HomeAssistant) -> MockConfigEntry:
    eintrag = MockConfigEntry(
        domain=DOMAIN,
        title="Mein Haus",
        version=1,
        data={},
        unique_id="haus_macht_mit_test",
    )

    eintrag.add_to_hass(hass)
    return eintrag


@pytest.fixture
def moduleintrag(hass: HomeAssistant) -> MockConfigEntry:
    """The package with the modules next to the house."""
    hass.http = Mock(async_register_static_paths=AsyncMock())
    eintrag = MockConfigEntry(domain=MODULE, title="Module", data={})
    eintrag.add_to_hass(hass)
    return eintrag


@pytest.fixture
def panel_mock():
    with (
        patch(
            "custom_components.haus_macht_mit.async_panel_anmelden",
            new_callable=AsyncMock,
        ) as anmelden,
        patch(
            "custom_components.haus_macht_mit.panel_abmelden",
        ) as abmelden,
        patch(
            "custom_components.haus_macht_mit.async_setup_component",
            new_callable=AsyncMock,
            return_value=True,
        ),
    ):
        yield anmelden, abmelden


@pytest.fixture
def modell(hass: HomeAssistant):
    bereiche = ar.async_get(hass)
    entitaeten = er.async_get(hass)

    links = bereiche.async_create("Zimmer Links")
    rechts = bereiche.async_create("Zimmer Rechts")

    def licht_anlegen(name, bereich):
        eintrag = entitaeten.async_get_or_create(
            "light",
            "test",
            name,
            suggested_object_id=name,
        )

        entitaeten.async_update_entity(
            eintrag.entity_id,
            area_id=bereich.id,
        )

        hass.states.async_set(
            eintrag.entity_id,
            "off",
            {
                "supported_color_modes": ["brightness"],
                "brightness": 100,
            },
        )

        return eintrag.entity_id

    licht_links = licht_anlegen("licht_links", links)
    licht_rechts = licht_anlegen("licht_rechts", rechts)

    return {
        "links": links.id,
        "rechts": rechts.id,
        "licht_links": licht_links,
        "licht_rechts": licht_rechts,
    }


@pytest_asyncio.fixture
async def laufzeit(
    hass: HomeAssistant,
    eintrag,
    panel_mock,
    modell,
):
    assert await hass.config_entries.async_setup(eintrag.entry_id)

    await hass.async_block_till_done()

    yield eintrag.runtime_data

    if hass.data.get(DOMAIN, {}).get("laufzeit") is not None:
        assert await hass.config_entries.async_unload(
            eintrag.entry_id
        )

        await hass.async_block_till_done()

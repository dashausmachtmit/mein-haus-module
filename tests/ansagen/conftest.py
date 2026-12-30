"""Shared announcement fixtures."""

from __future__ import annotations

from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.util import dt as dt_util

from custom_components.haus_macht_mit_module.ansagen import Ansagen


@pytest.fixture
def ansage():
    return {
        "id": "test",
        "name": "Testansage",
        "an": True,
        "ausloeser": {"art": "knopf"},
        "bausteine": [{"art": "satz", "text": "Das Essen ist fertig."}],
        "lautsprecher": ["media_player.test"],
        "lautstaerke": 0.4,
        "tage": list(range(7)),
        "ruhezeit_beachten": True,
        "hoechstens_alle_minuten": 0,
        "erstellt": (
            dt_util.utcnow() - timedelta(days=10)
        ).isoformat(),
    }


@pytest.fixture
def daten(ansage):
    return {
        "tts": "tts.test",
        "ansagen": [deepcopy(ansage)],
        "ruhezeiten": [],
        "gaestemodus": False,
        "kind_schlaeft": [],
        "pause": False,
    }


@pytest.fixture
def haus():
    objekt = Mock()
    objekt.entitaet.side_effect = lambda entity_id: SimpleNamespace(
        entity_id=entity_id,
        name="Testgerät",
        raum_id="raum",
        art="lautsprecher",
    )
    objekt.ort.side_effect = lambda entity_id: {"geraet": "Testgerät"}
    objekt.rechte.side_effect = lambda benutzer: benutzer
    return objekt


@pytest.fixture
def player(hass):
    funktionen = (
        MediaPlayerEntityFeature.VOLUME_SET
        | MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.PLAY
    )
    hass.states.async_set(
        "media_player.test",
        "idle",
        {
            "volume_level": 0.2,
            "supported_features": int(funktionen),
        },
    )
    hass.states.async_set("tts.test", "unknown")
    return "media_player.test"


@pytest.fixture
async def laufzeit(hass, hass_storage, haus, daten, player):
    hass_storage["haus_macht_mit.test.ansagen"] = {
        "version": 1,
        "minor_version": 1,
        "key": "haus_macht_mit.test.ansagen",
        "data": {"revision": 1, "daten": deepcopy(daten)},
    }

    modul = Ansagen(hass, "test", haus, lambda rolle: rolle)
    await modul.async_laden()
    yield modul
    await modul.async_beenden()


@pytest.fixture
async def module_haus(hass, eintrag, moduleintrag, panel_mock):
    """Both integrations instead of the isolated module."""
    hass.config.components.update(("http", "websocket_api"))
    assert await hass.config_entries.async_setup(eintrag.entry_id)
    assert await hass.config_entries.async_setup(moduleintrag.entry_id)
    await hass.async_block_till_done()
    yield moduleintrag.runtime_data
    await hass.config_entries.async_unload(moduleintrag.entry_id)
    await hass.config_entries.async_unload(eintrag.entry_id)


@pytest.fixture
def admin():
    person = Mock()
    person.id = "b" * 32
    person.is_admin = True
    person.is_active = True
    person.permissions.check_entity.return_value = True
    return person

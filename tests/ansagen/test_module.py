"""The modules next to the real house."""

from datetime import date

import pytest

from custom_components.haus_macht_mit.const import DOMAIN

MODULE = ("familie", "zustand", "mappe")


async def test_alle_module_laufen(module_haus, eintrag, admin):
    module = eintrag.runtime_data.schnittstelle.startdaten(admin)["module"]

    assert set(module) == {"ansagen", "freischaltung", *MODULE}
    assert module["familie"]["einstellungen_aendern"]
    assert module["zustand"]["darf_aendern"]
    assert module["mappe"]["darf_aendern"]


@pytest.mark.parametrize("name", MODULE)
async def test_defektes_modul_laesst_das_haus_laufen(
    hass, hass_storage, eintrag, moduleintrag, panel_mock, name
):
    hass.config.components.update(("http", "websocket_api"))
    schluessel = f"{DOMAIN}.{name}.{moduleintrag.entry_id}"
    hass_storage[schluessel] = {
        "version": 1,
        "minor_version": 1,
        "key": schluessel,
        "data": {"kaputt": True},
    }

    assert await hass.config_entries.async_setup(eintrag.entry_id)
    assert await hass.config_entries.async_setup(moduleintrag.entry_id)

    assert getattr(moduleintrag.runtime_data, name) is None
    assert set(eintrag.runtime_data.schnittstelle.module) == {
        "ansagen",
        "freischaltung",
        *MODULE,
    } - {name}

    assert await hass.config_entries.async_unload(moduleintrag.entry_id)
    assert await hass.config_entries.async_unload(eintrag.entry_id)
    assert hass_storage[schluessel]["data"] == {"kaputt": True}


async def test_haus_allein(hass, eintrag, panel_mock, admin):
    assert await hass.config_entries.async_setup(eintrag.entry_id)
    daten = eintrag.runtime_data.schnittstelle.startdaten(admin)
    assert daten["module"] == {}
    assert daten["seiten"] == []
    assert await hass.config_entries.async_unload(eintrag.entry_id)


async def test_module_vor_dem_haus(hass, eintrag, moduleintrag, panel_mock, admin):
    hass.config.components.update(("http", "websocket_api", "haus_macht_mit"))
    assert await hass.config_entries.async_setup(moduleintrag.entry_id)
    assert moduleintrag.runtime_data.familie is None

    assert await hass.config_entries.async_setup(eintrag.entry_id)
    await hass.async_block_till_done()
    assert moduleintrag.runtime_data.familie is not None
    assert len(eintrag.runtime_data.schnittstelle.seiten) == 1

    assert await hass.config_entries.async_unload(eintrag.entry_id)
    assert await hass.config_entries.async_unload(moduleintrag.entry_id)


async def test_neu_laden_in_jeder_reihenfolge(
    hass, module_haus, eintrag, moduleintrag, admin
):
    alle = {"ansagen", "freischaltung", *MODULE}

    for wen in (eintrag, moduleintrag, eintrag, eintrag, moduleintrag):
        assert await hass.config_entries.async_reload(wen.entry_id)
        await hass.async_block_till_done()
        daten = eintrag.runtime_data.schnittstelle.startdaten(admin)
        assert set(daten["module"]) == alle
        assert len(daten["seiten"]) == 1
        assert len(eintrag.runtime_data.vor_ende) == 1
        assert moduleintrag.runtime_data.familie.haus is eintrag.runtime_data.haus

    assert await hass.config_entries.async_unload(moduleintrag.entry_id)
    daten = eintrag.runtime_data.schnittstelle.startdaten(admin)
    assert daten["module"] == {}
    assert daten["seiten"] == []


async def test_ansage_nennt_tonnen_der_familie(module_haus):
    familie = module_haus.familie
    heute = date(2026, 12, 29)
    familie.speicher.daten["einstellungen"]["muell"]["quelle"] = "datei"
    familie.speicher.daten["abholungen"] = [
        {"datum": heute.isoformat(), "tonne": "papier", "titel": "PPK 4-wö"},
        {"datum": heute.isoformat(), "tonne": "sonstiges", "titel": "Sperrmüll"},
    ]

    assert await module_haus.ansagen.text.abholungen(heute) == [
        "Papier",
        "Sperrmüll",
    ]

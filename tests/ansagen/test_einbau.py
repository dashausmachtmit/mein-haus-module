"""The announcement module inside the real config entry."""

from custom_components.haus_macht_mit.const import DOMAIN


async def test_start_nennt_modul(module_haus, eintrag, admin):
    daten = eintrag.runtime_data.schnittstelle.startdaten(admin)

    assert daten["module"]["ansagen"] == {
        "eintrag_id": module_haus.ansagen.eintrag_id,
        "eingerichtet": False,
        "ruf": None,
    }


async def test_defekte_ansagen_lassen_das_haus_laufen(
    hass, hass_storage, eintrag, moduleintrag, panel_mock
):
    hass_storage[f"{DOMAIN}.{moduleintrag.entry_id}.ansagen"] = {
        "version": 1,
        "minor_version": 1,
        "key": "x",
        "data": {"revision": 1, "daten": {"kaputt": True}},
    }

    hass.config.components.update(("http", "websocket_api"))
    assert await hass.config_entries.async_setup(eintrag.entry_id)
    assert await hass.config_entries.async_setup(moduleintrag.entry_id)
    assert moduleintrag.runtime_data.ansagen is None
    assert "ansagen" not in eintrag.runtime_data.schnittstelle.module
    assert await hass.config_entries.async_unload(moduleintrag.entry_id)
    assert await hass.config_entries.async_unload(eintrag.entry_id)

"""The key inside the real config entry."""

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from custom_components.haus_macht_mit.const import DOMAIN
from custom_components.haus_macht_mit_module.freischaltung import schluessel
from custom_components.haus_macht_mit_module.mappe.speicher import Fehler, leer

ECHTE_FREISCHALTUNG = True
ALLE = {"ansagen", "familie", "zustand", "mappe", "freischaltung"}


def module(eintrag, user):
    return eintrag.runtime_data.schnittstelle.startdaten(user)["module"]


@pytest.fixture
def gekauft(monkeypatch):
    privat = Ed25519PrivateKey.generate()
    monkeypatch.setitem(
        schluessel.OEFFENTLICH, 7, privat.public_key().public_bytes_raw().hex()
    )
    nutzlast = bytes([1, 0, 7, 1, 1, 105]) + b"0123456789"
    return schluessel.formatieren(
        nutzlast + privat.sign(schluessel.KONTEXT + nutzlast)
    )


async def einloesen(hass, laufzeit, text):
    await laufzeit.freischaltung.async_einloesen(text)
    await hass.async_block_till_done()


async def entfernen(hass, laufzeit):
    await laufzeit.freischaltung.async_entfernen()
    await hass.async_block_till_done()


async def test_ohne_schluessel_nur_das_haus(module_haus, eintrag, admin):
    da = module(eintrag, admin)

    assert set(da) == {"mappe", "freischaltung"}
    assert da["freischaltung"]["frei"] is False
    assert da["mappe"]["darf_ansehen"] is False
    assert module_haus.ansagen is None
    assert module_haus.familie is None
    assert module_haus.zustand is None


async def test_schluessel_oeffnet_und_schliesst(
    hass, module_haus, eintrag, admin, gekauft
):
    await einloesen(hass, module_haus, gekauft.lower())
    da = module(eintrag, admin)
    assert set(da) == ALLE
    assert da["mappe"]["darf_ansehen"]
    assert module_haus.ansagen.text.abholungen == module_haus.familie.async_tonnen

    await entfernen(hass, module_haus)
    assert set(module(eintrag, admin)) == {"mappe", "freischaltung"}

    await einloesen(hass, module_haus, gekauft)
    assert set(module(eintrag, admin)) == ALLE


async def test_mappe_ohne_schluessel(
    hass, module_haus, eintrag, hass_admin_user, gekauft
):
    mappe = module_haus.mappe
    wer = hass_admin_user.id
    neu = {"revision": 0, "inhalt": leer()["inhalt"], "bestaetigt": True}

    with pytest.raises(Fehler, match="Ohne Schlüssel"):
        await mappe.async_befehl(wer, "speichern", neu)

    await einloesen(hass, module_haus, gekauft)
    await mappe.async_befehl(wer, "speichern", neu)
    await entfernen(hass, module_haus)

    assert module_haus.mappe is mappe
    assert module(eintrag, hass_admin_user)["mappe"]["darf_ansehen"]
    assert module(eintrag, hass_admin_user)["mappe"]["nur_lesen"]

    stand = await mappe.async_befehl(wer, "ansehen", {})
    await mappe.async_befehl(wer, "papier", {"umfang": "alles"})

    for befehl, anfrage in (
        ("eintrag", {"aktion": "neu", "eintrag": {}}),
        ("vorschlag_antwort", {"kennung": "x", "aktion": "nein"}),
        ("speichern", {"inhalt": {**stand["inhalt"], "nachricht": "Neu"}}),
    ):
        with pytest.raises(Fehler, match="Ohne Schlüssel"):
            await mappe.async_befehl(
                wer, befehl, {"revision": stand["revision"], **anfrage}
            )

    # Access rights must stay under control of the owner.
    await mappe.async_befehl(
        wer,
        "speichern",
        {
            "revision": stand["revision"],
            "inhalt": stand["inhalt"],
            "vertrauen": [],
        },
    )


async def test_neustart(
    hass, module_haus, eintrag, moduleintrag, admin, gekauft
):
    await einloesen(hass, module_haus, gekauft)
    assert await hass.config_entries.async_reload(moduleintrag.entry_id)
    await hass.async_block_till_done()
    assert set(module(eintrag, admin)) == ALLE


async def test_beschaedigte_datei(
    hass, hass_storage, eintrag, moduleintrag, panel_mock, admin, gekauft
):
    hass.config.components.update(("http", "websocket_api"))
    name = f"{DOMAIN}.freischaltung.{moduleintrag.entry_id}"
    hass_storage[name] = {
        "version": 1,
        "minor_version": 1,
        "key": name,
        "data": {"x": 1},
    }

    assert await hass.config_entries.async_setup(eintrag.entry_id)
    assert await hass.config_entries.async_setup(moduleintrag.entry_id)
    assert module(eintrag, admin)["freischaltung"]["beschaedigt"]

    await einloesen(hass, moduleintrag.runtime_data, gekauft)
    assert set(module(eintrag, admin)) == ALLE
    assert await hass.config_entries.async_unload(moduleintrag.entry_id)
    assert await hass.config_entries.async_unload(eintrag.entry_id)


async def test_eintrag_geloescht(
    hass, hass_storage, eintrag, moduleintrag, panel_mock, admin, gekauft
):
    hass.config.components.update(("http", "websocket_api"))
    name = f"{DOMAIN}.freischaltung.{moduleintrag.entry_id}"
    assert await hass.config_entries.async_setup(eintrag.entry_id)
    assert await hass.config_entries.async_setup(moduleintrag.entry_id)
    await einloesen(hass, moduleintrag.runtime_data, gekauft)
    assert name in hass_storage
    assert await hass.config_entries.async_remove(moduleintrag.entry_id)
    assert not [k for k in hass_storage if moduleintrag.entry_id in k]
    assert module(eintrag, admin) == {}
    assert await hass.config_entries.async_unload(eintrag.entry_id)

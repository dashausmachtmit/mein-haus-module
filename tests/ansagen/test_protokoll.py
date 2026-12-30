"""Persistent ring buffer tests."""

from custom_components.haus_macht_mit_module.ansagen.protokoll import Protokoll


async def test_maximal_200_eintraege(hass, hass_storage, ansage):
    protokoll = Protokoll(hass, "test")
    await protokoll.async_laden()

    for nummer in range(205):
        protokoll.eintragen(
            ansage,
            f"Text {nummer}",
            ["raum"],
            "geschwiegen",
            "Ruhezeit",
        )

    assert len(protokoll.eintraege) == 200
    assert protokoll.eintraege[0]["text"] == "Text 204"
    assert protokoll.eintraege[-1]["text"] == "Text 5"

    await protokoll.async_beenden()

    neu = Protokoll(hass, "test")
    await neu.async_laden()

    assert neu.eintraege == protokoll.eintraege


async def test_kopie_ist_unabhaengig(hass, hass_storage, ansage):
    protokoll = Protokoll(hass, "test")
    protokoll.eintragen(
        ansage, "Hallo", ["raum"], "ausgegeben", "Übergeben"
    )

    kopie = protokoll.eintraege
    kopie[0]["raeume"].clear()

    assert protokoll.eintraege[0]["raeume"] == ["raum"]
    await protokoll.async_beenden()


async def test_getrennte_eintraege(hass, hass_storage, ansage):
    erstes = Protokoll(hass, "a")
    zweites = Protokoll(hass, "b")

    erstes.eintragen(
        ansage, "Hallo", ["raum"], "ausgegeben", "Übergeben"
    )
    await erstes.async_beenden()

    await zweites.async_laden()
    assert zweites.eintraege == []

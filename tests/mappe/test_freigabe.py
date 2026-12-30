"""Test access deadlines, restarts and ownership recovery."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import Mock

import pytest

from custom_components.haus_macht_mit_module.mappe import Mappe
from custom_components.haus_macht_mit_module.mappe.freigabe import (
    nach_monaten,
    protokoll,
)
from custom_components.haus_macht_mit_module.mappe.speicher import Fehler, datum


async def anfragen(mappe):
    await mappe.async_befehl(
        "erwachsen",
        "anfragen",
        {"revision": mappe._daten["revision"]},
    )


async def antwort(mappe, aktion):
    await mappe.async_befehl(
        "besitzer",
        "anfrage_antwort",
        {
            "revision": mappe._daten["revision"],
            "aktion": aktion,
            "user_id": "erwachsen",
        },
    )


async def sichtbar(mappe, konto="erwachsen"):
    ansicht = await mappe.async_befehl(konto, "ansehen", {})
    return ansicht["vollzugriff"]


@pytest.mark.asyncio
async def test_wartezeit(mappe, uhr):
    await anfragen(mappe)

    uhr.weiter(days=6, hours=23, minutes=59)
    await mappe.async_pruefen()

    assert not await sichtbar(mappe)

    uhr.weiter(minutes=1)
    await mappe.async_pruefen()

    assert await sichtbar(mappe)
    assert not await sichtbar(mappe, "weitere")
    assert not await sichtbar(mappe, "verwaltung")


@pytest.mark.asyncio
async def test_sofort_und_ruecknahme(mappe):
    await anfragen(mappe)
    await antwort(mappe, "freigeben")

    assert await sichtbar(mappe)

    ausdruck = await mappe.async_befehl(
        "erwachsen",
        "papier",
        {"umfang": "alles"},
    )

    assert ausdruck["papier"]["deckblatt"]["nachricht"]

    await antwort(mappe, "zuruecknehmen")

    assert not await sichtbar(mappe)

    with pytest.raises(Fehler):
        await mappe.async_befehl(
            "erwachsen",
            "papier",
            {"umfang": "alles"},
        )


@pytest.mark.asyncio
async def test_ablehnung_24_stunden(mappe, uhr):
    await anfragen(mappe)
    await antwort(mappe, "ablehnen")

    uhr.weiter(hours=23, minutes=59)

    with pytest.raises(Fehler) as fehler:
        await anfragen(mappe)

    assert fehler.value.code == "conflict"

    uhr.weiter(minutes=1)
    await anfragen(mappe)

    assert mappe._daten["anfrage"] is not None


@pytest.mark.asyncio
async def test_ablehnung_ueberlebt_neustart(hass, haus, mappe, uhr):
    await anfragen(mappe)
    await antwort(mappe, "ablehnen")

    await mappe.async_beenden()

    uhr.weiter(hours=12)

    neu = Mappe(hass, "testmappe", haus)
    await neu.async_laden()

    try:
        with pytest.raises(Fehler):
            await anfragen(neu)

        uhr.weiter(hours=12)
        await anfragen(neu)

    finally:
        await neu.async_beenden()


@pytest.mark.asyncio
async def test_normaler_neustart(hass, haus, mappe, uhr, monkeypatch):
    monkeypatch.setattr(Mappe, "_uhr_vorgesprungen", lambda *_: False)
    await anfragen(mappe)
    vorher = mappe._daten["anfrage"]["faellig_am"]

    uhr.weiter(days=2)
    await mappe.async_beenden()

    neu = Mappe(hass, "testmappe", haus)
    await neu.async_laden()

    try:
        assert neu._daten["anfrage"]["faellig_am"] == vorher
        assert not await sichtbar(neu)

        uhr.weiter(days=5)
        await neu.async_pruefen()

        assert await sichtbar(neu)

    finally:
        await neu.async_beenden()


@pytest.mark.asyncio
async def test_ausfall_verlaengert_frist(hass, haus, mappe, uhr):
    await anfragen(mappe)
    await mappe.async_beenden()

    uhr.weiter(days=12)

    neu = Mappe(hass, "testmappe", haus)
    await neu.async_laden()

    try:
        assert not await sichtbar(neu)

        faellig = datum(neu._daten["anfrage"]["faellig_am"])

        assert faellig >= uhr.jetzt + timedelta(hours=24)

        uhr.weiter(hours=23, minutes=59)
        await neu.async_pruefen()

        assert not await sichtbar(neu)

        uhr.weiter(minutes=1)
        await neu.async_pruefen()

        assert await sichtbar(neu)

    finally:
        await neu.async_beenden()


@pytest.mark.asyncio
async def test_erneuter_ausfall(hass, haus, mappe, uhr):
    await anfragen(mappe)
    await mappe.async_beenden()

    uhr.weiter(days=8)

    neu = Mappe(hass, "testmappe", haus)
    await neu.async_laden()
    await neu.async_beenden()

    uhr.weiter(days=2)

    nochmal = Mappe(hass, "testmappe", haus)
    await nochmal.async_laden()

    try:
        assert not await sichtbar(nochmal)

        await antwort(nochmal, "ablehnen")

        uhr.weiter(days=3)
        await nochmal.async_pruefen()

        assert not await sichtbar(nochmal)

    finally:
        await nochmal.async_beenden()


@pytest.mark.asyncio
async def test_uhr_springt_zurueck(mappe, uhr, monkeypatch):
    monkeypatch.setattr(Mappe, "_uhr_vorgesprungen", lambda *_: False)
    await anfragen(mappe)

    uhr.weiter(days=6)
    await mappe.async_pruefen()

    grenze = mappe._daten["uhr"]

    uhr.weiter(days=-10)
    await mappe.async_pruefen()

    assert not await sichtbar(mappe)
    assert mappe._daten["uhr"] == grenze

    uhr.weiter(days=10, hours=23)
    await mappe.async_pruefen()

    assert not await sichtbar(mappe)

    uhr.weiter(hours=1)
    await mappe.async_pruefen()

    assert await sichtbar(mappe)


@pytest.mark.asyncio
async def test_ablehnung_trotz_falscher_uhr(mappe, uhr):
    await anfragen(mappe)

    uhr.weiter(days=-2)

    await antwort(mappe, "ablehnen")

    uhr.weiter(days=2, hours=23)

    with pytest.raises(Fehler):
        await anfragen(mappe)

    uhr.weiter(hours=1)
    await anfragen(mappe)


@pytest.mark.asyncio
async def test_vertrauensperson_verliert_rolle(mappe, haus, uhr):
    await anfragen(mappe)

    haus.rollen["erwachsen"].rolle = "tablet"

    uhr.weiter(days=8)
    await mappe.async_pruefen()

    assert mappe._daten["anfrage"] is None
    assert not mappe._daten["freigegeben"]


@pytest.mark.asyncio
async def test_vertrauen_entfernt(mappe, revision):
    await anfragen(mappe)
    await antwort(mappe, "freigeben")

    ansicht = await mappe.async_befehl("besitzer", "ansehen", {})

    await mappe.async_befehl(
        "besitzer",
        "speichern",
        {
            "revision": revision(),
            "inhalt": ansicht["inhalt"],
            "vertrauen": [],
        },
    )

    assert not await sichtbar(mappe)

    with pytest.raises(Fehler):
        await anfragen(mappe)


@pytest.mark.asyncio
@pytest.mark.parametrize("konto", ["kind", "tablet", "gesperrt", "weitere"])
async def test_unberechtigte_anfrage(mappe, konto, revision):
    with pytest.raises(Fehler) as fehler:
        await mappe.async_befehl(
            konto,
            "anfragen",
            {"revision": revision()},
        )

    assert fehler.value.code == "unauthorized"


@pytest.mark.asyncio
async def test_taegliche_erinnerung(mappe, uhr, monkeypatch):
    erzeugen = Mock()
    rueckruf = Mock()

    monkeypatch.setattr(
        "custom_components.haus_macht_mit_module.mappe."
        "persistent_notification.async_create",
        erzeugen,
    )

    abmelden = mappe.bei_erinnerung(rueckruf)

    await anfragen(mappe)

    assert rueckruf.call_count == 1

    uhr.weiter(hours=23)
    await mappe.async_pruefen()

    assert rueckruf.call_count == 1

    uhr.weiter(hours=1)
    await mappe.async_pruefen()

    assert rueckruf.call_count == 2
    assert erzeugen.call_count == 2

    assert rueckruf.call_args.args[0]["user_id"] == "besitzer"
    assert "Vertraulicher Beispielserver" not in str(erzeugen.call_args)

    abmelden()

    uhr.weiter(days=1)
    await mappe.async_pruefen()

    assert rueckruf.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("monate", [3, 6, 12])
async def test_durchsicht(mappe, uhr, monate, revision):
    ansicht = await mappe.async_befehl("besitzer", "ansehen", {})

    await mappe.async_befehl(
        "besitzer",
        "speichern",
        {
            "revision": revision(),
            "inhalt": ansicht["inhalt"],
            "durchsicht_monate": monate,
        },
    )

    rueckruf = Mock()
    mappe.bei_erinnerung(rueckruf)

    uhr.jetzt = nach_monaten(uhr.jetzt, monate) - timedelta(seconds=1)

    await mappe.async_pruefen()
    rueckruf.assert_not_called()

    uhr.weiter(seconds=1)
    await mappe.async_pruefen()

    assert rueckruf.call_args.args[0]["art"] == "durchsicht"

    await mappe.async_befehl(
        "besitzer",
        "durchgesehen",
        {"revision": revision()},
    )

    uhr.weiter(days=1)
    await mappe.async_pruefen()

    assert rueckruf.call_count == 1


@pytest.mark.asyncio
async def test_verlauf_begrenzt(mappe, uhr):
    for nummer in range(350):
        protokoll(
            mappe._daten,
            "besitzer",
            "gespeichert",
            uhr.jetzt,
            str(nummer),
        )

    verlauf = await mappe.async_befehl("besitzer", "verlauf", {})

    assert len(verlauf["verlauf"]) == 300
    assert verlauf["verlauf"][0]["ziel"] == "50"
    assert verlauf["verlauf"][-1]["ziel"] == "349"


@pytest.mark.asyncio
async def test_uhr_springt_vor(mappe, uhr):
    """A wrong clock must not open the confidential part early."""
    await anfragen(mappe)
    await mappe.async_pruefen()

    uhr.weiter(days=30)
    await mappe.async_pruefen()

    assert not await sichtbar(mappe)
    assert mappe._daten["anfrage"] is not None

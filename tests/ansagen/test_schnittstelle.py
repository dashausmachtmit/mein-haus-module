"""Websocket authorization and runtime tests."""

from unittest.mock import AsyncMock, Mock, patch

import pytest

from custom_components.haus_macht_mit_module.ansagen import Rolle
from custom_components.haus_macht_mit_module.ansagen.schnittstelle import (
    abmelden,
    registrieren,
    ws_liste,
    ws_protokoll,
    ws_speichern,
    ws_sprechen,
    ws_vorschau,
)
from custom_components.haus_macht_mit_module.ansagen.speicher import AnsagenFehler
from custom_components.haus_macht_mit_module.ansagen.sprechen import Ergebnis


@pytest.fixture
def verbindung():
    verbindung = Mock()
    verbindung.user = Rolle.VERWALTUNG
    return verbindung


@pytest.fixture
def angemeldet(hass, laufzeit):
    registrieren(hass, laufzeit)
    yield laufzeit
    abmelden(hass, laufzeit.eintrag_id)


def nachricht(**werte):
    return {"id": 1, "eintrag_id": "test", **werte}


@pytest.mark.parametrize(
    "rolle",
    [Rolle.KIND, Rolle.TABLET, None],
)
async def test_liste_gesperrt(hass, angemeldet, verbindung, rolle):
    verbindung.user = rolle
    ws_liste(hass, verbindung, nachricht())

    verbindung.send_error.assert_called_once()
    verbindung.send_result.assert_not_called()


async def test_liste_verwaltung(hass, angemeldet, verbindung):
    ws_liste(hass, verbindung, nachricht())

    antwort = verbindung.send_result.call_args.args[1]
    assert antwort["revision"] == 1
    assert antwort["daten"]["ansagen"][0]["id"] == "test"


@pytest.mark.parametrize(
    "rolle",
    [Rolle.ERWACHSEN, Rolle.KIND, Rolle.TABLET],
)
async def test_speichern_nur_verwaltung(
    hass, angemeldet, verbindung, daten, rolle
):
    verbindung.user = rolle
    ws_speichern(
        hass,
        verbindung,
        nachricht(revision=1, daten=daten),
    )
    await hass.async_block_till_done()

    verbindung.send_error.assert_called_once()
    assert angemeldet.speicher.revision == 1


async def test_vorschau_ohne_sprechen(hass, angemeldet, verbindung):
    with patch.object(
        angemeldet.sprechen,
        "async_sprechen",
        new_callable=AsyncMock,
    ) as sprechen:
        ws_vorschau(
            hass,
            verbindung,
            nachricht(ansage_id="test", manuell=False),
        )
        await hass.async_block_till_done()

    sprechen.assert_not_awaited()
    antwort = verbindung.send_result.call_args.args[1]
    assert antwort["text"] == "Das Essen ist fertig."
    assert antwort["wuerde_sprechen"] is True
    assert angemeldet.protokoll.eintraege == []


async def test_kind_darf_keine_beliebige_ansage(
    hass, angemeldet, verbindung
):
    verbindung.user = Rolle.KIND

    with patch.object(
        angemeldet, "async_manuell", new_callable=AsyncMock
    ) as sprechen:
        ws_sprechen(hass, verbindung, nachricht(ansage_id="test"))
        await hass.async_block_till_done()

    sprechen.assert_not_awaited()
    verbindung.send_error.assert_called_once()


async def test_kind_darf_festen_ruf(
    hass, angemeldet, verbindung, daten
):
    daten["kinderruf"] = "test"
    await angemeldet.async_speichern(daten, 1)
    verbindung.user = Rolle.KIND

    with patch.object(
        angemeldet, "async_manuell", new_callable=AsyncMock, return_value=[]
    ) as sprechen:
        ws_sprechen(hass, verbindung, nachricht(ansage_id="test"))
        await hass.async_block_till_done()

    sprechen.assert_awaited_once_with("test")
    verbindung.send_result.assert_called_once()


async def test_tablet_darf_nicht_sprechen(hass, angemeldet, verbindung):
    verbindung.user = Rolle.TABLET
    ws_sprechen(hass, verbindung, nachricht(ansage_id="test"))
    await hass.async_block_till_done()

    verbindung.send_error.assert_called_once()


async def test_protokoll_fuer_kind_gesperrt(hass, angemeldet, verbindung):
    verbindung.user = Rolle.KIND
    ws_protokoll(hass, verbindung, nachricht())

    verbindung.send_error.assert_called_once()


async def test_unbekannter_eintrag(hass, angemeldet, verbindung):
    ws_liste(hass, verbindung, nachricht(eintrag_id="fremd"))

    assert verbindung.send_error.call_args.args[1] == "not_found"


async def test_mindestabstand_nach_erfolg(angemeldet, daten):
    daten["ansagen"][0]["hoechstens_alle_minuten"] = 60
    await angemeldet.async_speichern(daten, 1)

    with patch.object(
        angemeldet.sprechen,
        "async_sprechen",
        new_callable=AsyncMock,
        return_value=Ergebnis(True, "Übergeben"),
    ) as sprechen:
        erstes = await angemeldet.async_manuell("test")
        zweites = await angemeldet.async_manuell("test")

    assert erstes[0]["erfolgreich"]
    assert not zweites[0]["erfolgreich"]
    assert "Mindestabstand" in zweites[0]["grund"]
    sprechen.assert_awaited_once()


async def test_ruhezeit_wird_protokolliert(angemeldet, daten):
    daten["kind_schlaeft"] = ["raum"]
    await angemeldet.async_speichern(daten, 1)

    with patch.object(
        angemeldet.sprechen, "async_sprechen", new_callable=AsyncMock
    ) as sprechen:
        await angemeldet.async_manuell("test")

    sprechen.assert_not_awaited()
    eintrag = angemeldet.protokoll.eintraege[0]
    assert eintrag["ergebnis"] == "geschwiegen"
    assert "Kind" in eintrag["grund"]


async def test_durchsage(laufzeit):
    with patch.object(
        type(laufzeit.sprechen),
        "async_sprechen",
        new_callable=AsyncMock,
        return_value=Ergebnis(True, "gesagt"),
    ) as sprechen:
        ergebnis = await laufzeit.async_durchsage(
            "Essen ist fertig", ["media_player.test"], 0.3
        )

    assert ergebnis[0]["erfolgreich"]
    assert sprechen.await_args.args[1] == "Essen ist fertig."
    assert laufzeit.protokoll.eintraege[0]["ansage"] == "Durchsage"
    assert "durchsage" not in laufzeit.speicher.laufzeit


async def test_durchsage_ohne_vorlagen(laufzeit):
    with pytest.raises(AnsagenFehler):
        await laufzeit.async_durchsage(
            "{{ states('light.x') }}", ["media_player.test"], 0.3
        )

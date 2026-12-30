"""Test the complete command permission matrix and subscriptions."""

from __future__ import annotations

from copy import deepcopy
from unittest.mock import Mock

import pytest
from homeassistant.components import websocket_api

from custom_components.haus_macht_mit_module.familie import schnittstelle
from custom_components.haus_macht_mit_module.familie.speicher import Verboten

pytestmark = pytest.mark.asyncio

ROLLEN = (
    "verwaltung",
    "erwachsen",
    "kind",
    "tablet",
    "gesperrt",
)

ERLAUBT = {
    "einstellungen": {"verwaltung", "erwachsen"},
    "speichern": {"verwaltung"},
    "woche": {"verwaltung", "erwachsen", "kind", "tablet"},
    "termin": {"verwaltung", "erwachsen"},
    "muell_vorschau": {"verwaltung"},
    "muell_uebernehmen": {"verwaltung"},
    "einkauf": {"verwaltung", "erwachsen", "kind", "tablet"},
    "einkauf_tun": {"verwaltung", "erwachsen", "kind", "tablet"},
    "abo": {"verwaltung", "erwachsen", "kind", "tablet"},
}

ICS = (
    "BEGIN:VCALENDAR\n"
    "VERSION:2.0\n"
    "BEGIN:VEVENT\n"
    "DTSTART;VALUE=DATE:20270101\n"
    "SUMMARY:Papier\n"
    "END:VEVENT\n"
    "END:VCALENDAR"
)


def _nachricht(befehl, einstellungen):
    daten = {
        "einstellungen": {},
        "speichern": {
            "revision": 0,
            "einstellungen": deepcopy(einstellungen),
        },
        "woche": {"ab": "2026-04-01", "tage": 7},
        "termin": {
            "entity_id": "calendar.familie",
            "titel": "Testtermin",
            "beginn": "2026-04-01",
            "ende": "2026-04-02",
            "ganztags": True,
        },
        "muell_vorschau": {"text": ICS},
        "muell_uebernehmen": {
            "revision": 0,
            "vorschau_id": "unbekannt",
        },
        "einkauf": {},
        "einkauf_tun": {
            "operation": "hinzufuegen",
            "name": "Milch",
        },
        "abo": {},
    }

    return {
        "id": 1,
        "type": schnittstelle.PREFIX + befehl,
        "eintrag_id": "test_familie",
        **daten[befehl],
    }


@pytest.mark.parametrize("rolle", ROLLEN)
@pytest.mark.parametrize("befehl", schnittstelle.BEFEHLE)
async def test_rechte_aller_befehle(
    hass,
    familie,
    konto,
    verbindung,
    dienst,
    einstellungen,
    rolle,
    befehl,
):
    user = konto(rolle)
    connection = verbindung(user)
    nachricht = _nachricht(befehl, einstellungen)

    dienst.return_value = {"calendar.familie": {"events": []}}
    hass.data[schnittstelle.DATEN] = {familie.eintrag_id: familie}

    if befehl == "muell_uebernehmen" and rolle == "verwaltung":
        vorschau = await familie.async_muell_vorschau(user, ICS)
        nachricht["vorschau_id"] = vorschau["vorschau_id"]

    if rolle == "gesperrt":
        with pytest.raises(Verboten):
            schnittstelle.zugang(familie.haus.rechte(user))
        return

    if befehl == "abo":
        schnittstelle._abo(hass, connection, nachricht, familie)
        assert connection.subscriptions
        connection.trennen()
        return

    if rolle not in ERLAUBT[befehl]:
        with pytest.raises(Verboten):
            await schnittstelle._ausfuehren(
                familie,
                user,
                befehl,
                nachricht,
            )
        return

    ergebnis = await schnittstelle._ausfuehren(
        familie,
        user,
        befehl,
        nachricht,
    )
    assert ergebnis is not None


async def test_registrierung_nur_einmal(
    hass,
    familie,
    monkeypatch,
):
    registrieren = Mock()
    monkeypatch.setattr(
        websocket_api,
        "async_register_command",
        registrieren,
    )

    schnittstelle.registrieren(hass, familie)
    schnittstelle.registrieren(hass, familie)

    assert registrieren.call_count == len(schnittstelle.BEFEHLE)
    assert hass.data[schnittstelle.DATEN][familie.eintrag_id] is familie

    schnittstelle.abmelden(hass, familie.eintrag_id)
    assert familie.eintrag_id not in hass.data[schnittstelle.DATEN]


async def test_abo_buendelt_und_trennt(
    hass,
    familie,
    konto,
    verbindung,
    monkeypatch,
):
    user = konto()
    connection = verbindung(user)
    hass.data[schnittstelle.DATEN] = {familie.eintrag_id: familie}

    nachricht = {"id": 5}
    schnittstelle._abo(hass, connection, nachricht, familie)

    timer = Mock()
    planen = Mock(return_value=timer)
    monkeypatch.setattr(hass.loop, "call_later", planen)

    familie._melden("einkauf")
    familie._melden("einkauf")
    familie._melden("einkauf")

    planen.assert_called_once_with(2, familie._senden)
    assert not connection.nachrichten

    familie._senden()
    assert len(connection.nachrichten) == 1

    nachricht = connection.nachrichten[0]
    assert nachricht["event"] == {
        "art": "geaendert",
        "was": "einkauf",
    }

    connection.trennen()
    familie._melden("einkauf")
    familie._senden()

    assert len(connection.nachrichten) == 1
    assert not familie._beobachter


async def test_rechteverlust_stoppt_abo(
    hass,
    familie,
    konto,
    haus,
    verbindung,
):
    user = konto("kind")
    connection = verbindung(user)
    hass.data[schnittstelle.DATEN] = {familie.eintrag_id: familie}

    schnittstelle._abo(hass, connection, {"id": 1}, familie)

    familie._melden("einkauf")
    haus.rollen[user.id] = "gesperrt"

    if familie._timer is not None:
        familie._timer.cancel()
    familie._senden()

    assert not connection.nachrichten


async def test_entity_rechteverlust_stoppt_abo(
    hass,
    familie,
    konto,
    verbindung,
):
    user = konto()
    connection = verbindung(user)
    hass.data[schnittstelle.DATEN] = {familie.eintrag_id: familie}

    familie.speicher.daten["einstellungen"]["einkauf"] = {
        "quelle": "todo",
        "entity_id": "todo.einkauf",
        "sichtbar": [],
    }
    schnittstelle._abo(hass, connection, {"id": 1}, familie)

    user.permissions.lesen.clear()
    familie._melden("einkauf")

    if familie._timer is not None:
        familie._timer.cancel()
    familie._senden()

    assert not connection.nachrichten


async def test_zustandsaenderung_kalender(
    hass,
    familie,
    konto,
    verbindung,
):
    connection = verbindung(konto())
    hass.data[schnittstelle.DATEN] = {familie.eintrag_id: familie}

    schnittstelle._abo(hass, connection, {"id": 1}, familie)
    hass.states.async_set("calendar.familie", "on")

    await hass.async_block_till_done()

    if familie._timer is not None:
        familie._timer.cancel()
    familie._senden()

    assert connection.nachrichten[-1]["event"]["was"] == "termine"


async def test_zustandsaenderung_todo(
    hass,
    familie,
    konto,
    verbindung,
):
    connection = verbindung(konto())
    hass.data[schnittstelle.DATEN] = {familie.eintrag_id: familie}

    familie.speicher.daten["einstellungen"]["einkauf"] = {
        "quelle": "todo",
        "entity_id": "todo.einkauf",
        "sichtbar": [],
    }
    familie._zustand_beobachten()

    schnittstelle._abo(hass, connection, {"id": 1}, familie)
    hass.states.async_set("todo.einkauf", "1")

    await hass.async_block_till_done()

    if familie._timer is not None:
        familie._timer.cancel()
    familie._senden()

    assert connection.nachrichten[-1]["event"]["was"] == "einkauf"


async def test_beenden_entfernt_listener(familie):
    funktion = Mock()
    familie.beobachten(funktion)
    familie._melden("termine")

    timer = familie._timer
    assert timer is not None

    await familie.async_beenden()

    assert timer.cancelled()
    assert not familie._beobachter
    assert familie._zustand_abmelden is None
    assert familie._zeit_abmelden is None

    familie._senden()
    funktion.assert_not_called()


async def test_beschreiben_gesperrt(familie, konto):
    user = konto("gesperrt")

    assert familie.beschreiben(familie.haus.rechte(user)) == {
        "eintrag_id": familie.eintrag_id,
        "aktiv": False,
    }

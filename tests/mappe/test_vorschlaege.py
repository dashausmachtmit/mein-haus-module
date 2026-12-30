"""Test local discovery and review snapshots."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.haus_macht_mit_module.mappe import vorschlaege as v
from custom_components.haus_macht_mit_module.mappe.speicher import quelle


def geraet(ident, *, via=None, eintraege=(), typ=None):
    return SimpleNamespace(
        id=ident,
        via_device_id=via,
        config_entries=set(eintraege),
        entry_type=typ,
        disabled_by=None,
        name="Privater Gerätename",
    )


def entity(ident, geraet_id, eintrag_id, klasse=None):
    return SimpleNamespace(
        entity_id=ident,
        device_id=geraet_id,
        config_entry_id=eintrag_id,
        original_device_class=klasse,
        device_class=None,
        disabled_by=None,
    )


def integration(ident, domain):
    return SimpleNamespace(
        entry_id=ident,
        domain=domain,
        disabled_by=None,
        title="Privater Kontoname",
        data={
            "username": "privater-benutzer",
            "host": "private-beispieladresse",
            "token": "privates-beispieltoken",
        },
    )


@pytest.mark.asyncio
async def test_entdeckung_ohne_zugangsdaten(monkeypatch):
    geraete = {
        "g1": geraet("g1"),
        "g2": geraet("g2", via="g1"),
        "g3": geraet("g3", eintraege={"solar"}),
        "g4": geraet("g4"),
        "g5": geraet("g5"),
        "g6": geraet("g6"),
    }

    entities = [
        entity("device_tracker.beispiel", "g1", "router"),
        entity("climate.beispiel", "g2", "heizung"),
        entity("lock.beispiel", "g4", "schloss"),
        entity("event.beispiel", "g5", "klingel", "doorbell"),
    ]

    entries = [
        integration("router", "fritz"),
        integration("solar", "fronius"),
        integration("nas", "synology_dsm"),
        integration("dienst", "beispieldienst"),
        integration("heizung", "heizung"),
        integration("schloss", "schloss"),
        integration("klingel", "klingel"),
    ]

    hass = SimpleNamespace(
        config=SimpleNamespace(components={"backup"}),
        config_entries=SimpleNamespace(async_entries=lambda: entries),
    )

    monkeypatch.setattr(
        v.dr,
        "async_get",
        lambda _hass: SimpleNamespace(
            devices=list(geraete.values()), child_devices=[]
        ),
    )

    monkeypatch.setattr(
        v.er,
        "async_get",
        lambda _hass: SimpleNamespace(
            entities={e.entity_id: e for e in entities}
        ),
    )

    async def laden(_hass, domain):
        return SimpleNamespace(
            name="Beispieldienst",
            manifest={
                "iot_class": (
                    "cloud_push"
                    if domain == "beispieldienst"
                    else "local_polling"
                )
            }
        )

    monkeypatch.setattr(v.loader, "async_get_integration", laden)

    gefunden = await v.sammeln(hass)

    arten = {e["herkunft"]["art"] for e in gefunden}

    assert {
        "hausrechner",
        "sicherung",
        "bruecke",
        "router",
        "energie",
        "heizung",
        "schloss",
        "klingel",
        "speicher",
        "cloud",
    } <= arten

    roh = json.dumps(gefunden, ensure_ascii=False)

    for wert in (
        "Privater Kontoname",
        "privater-benutzer",
        "private-beispieladresse",
        "privates-beispieltoken",
    ):
        assert wert not in roh

    sicherung = next(
        e for e in gefunden if e["herkunft"]["art"] == "sicherung"
    )

    assert sicherung["gruppe"] == "technik"
    assert sum(e["herkunft"]["art"] == "heizung" for e in gefunden) == 1
    assert any(e["name"] == "Konto bei Beispieldienst" for e in gefunden)

    klartext = json.dumps(v.bestand(hass))

    assert "privater-benutzer" not in klartext
    assert "private-beispieladresse" not in klartext


@pytest.mark.asyncio
@pytest.mark.parametrize("aktion", ["annehmen", "ablehnen"])
async def test_vorschlag_nur_einmal(mappe, monkeypatch, revision, aktion):
    vorschlag = v._vorschlag("router", "abc")
    ident = quelle(vorschlag["herkunft"])

    monkeypatch.setattr(
        v,
        "sammeln",
        AsyncMock(return_value=[vorschlag]),
    )

    vorher = len(mappe._daten["inhalt"]["eintraege"])

    ergebnis = await mappe.async_befehl("besitzer", "vorschlaege", {})

    assert len(ergebnis["vorschlaege"]) == 1
    assert len(mappe._daten["inhalt"]["eintraege"]) == vorher

    await mappe.async_befehl(
        "besitzer",
        "vorschlag_antwort",
        {
            "revision": revision(),
            "kennung": ident,
            "aktion": aktion,
        },
    )

    danach = await mappe.async_befehl("besitzer", "vorschlaege", {})

    assert danach["vorschlaege"] == []

    anzahl = len(mappe._daten["inhalt"]["eintraege"])
    assert anzahl == vorher + int(aktion == "annehmen")


@pytest.mark.asyncio
async def test_veraenderungen_seit_durchsicht(mappe, revision, monkeypatch):
    aktuell = ["geraet:alt", "integration:bleibt"]

    monkeypatch.setattr(v, "bestand", lambda _hass: list(aktuell))

    await mappe.async_befehl(
        "besitzer",
        "durchgesehen",
        {"revision": revision()},
    )

    aktuell[:] = ["geraet:neu", "integration:bleibt"]

    ergebnis = await mappe.async_befehl("besitzer", "vorschlaege", {})

    assert ergebnis["veraendert"] == {
        "neu": [],
        "anzahl_neu": 1,
        "anzahl_verschwunden": 1,
    }

    await mappe.async_befehl(
        "besitzer",
        "durchgesehen",
        {"revision": revision()},
    )

    erneut = await mappe.async_befehl("besitzer", "vorschlaege", {})

    assert erneut["veraendert"] == {
        "neu": [],
        "anzahl_neu": 0,
        "anzahl_verschwunden": 0,
    }


@pytest.mark.parametrize(
    ("name", "erwartet"),
    [
        ("Zigbee Zentrale", "Zigbee Zentrale"),
        ("Konto anna@example.org", ""),
        ("Kamera 192.0.2.17", ""),
        ("https://example.org", ""),
        (None, ""),
    ],
)
def test_geraetename_verraet_nichts(name, erwartet):
    assert v._anzeige(name) == erwartet

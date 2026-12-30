"""Configuration validation and persistence tests."""

from copy import deepcopy

import pytest

from custom_components.haus_macht_mit_module.ansagen.speicher import (
    AnsagenFehler,
    AnsagenSpeicher,
    pruefen,
)


@pytest.mark.parametrize(
    ("feld", "wert"),
    [
        ("id", "../falsch"),
        ("name", ""),
        ("an", 1),
        ("lautstaerke", True),
        ("lautstaerke", -1),
        ("lautstaerke", 1.01),
        ("lautstaerke", float("nan")),
        ("tage", [0, 0]),
        ("tage", [7]),
        ("tage", []),
        ("hoechstens_alle_minuten", -1),
        ("lautsprecher", ["switch.test"]),
        ("bausteine", []),
        ("ausloeser", {"art": "beliebig"}),
        ("ausloeser", {"art": "uhrzeit", "zeit": "25:00"}),
    ],
)
def test_ungueltige_ansage(daten, feld, wert):
    daten["ansagen"][0][feld] = wert
    with pytest.raises(AnsagenFehler):
        pruefen(daten)


@pytest.mark.parametrize(
    "text",
    [
        "{{ states('sensor.test') }}",
        "{unbekannt}",
        "{% if true %}",
        "<speak>Hallo</speak>",
        "Hallo\nWelt",
    ],
)
def test_keine_vorlagen(daten, text):
    daten["ansagen"][0]["bausteine"][0]["text"] = text
    with pytest.raises(AnsagenFehler):
        pruefen(daten)


def test_doppelte_ids(daten):
    daten["ansagen"].append(deepcopy(daten["ansagen"][0]))
    with pytest.raises(AnsagenFehler):
        pruefen(daten)


def test_ziel_eindeutig(daten):
    daten["ansagen"][0]["raeume"] = ["raum"]
    with pytest.raises(AnsagenFehler):
        pruefen(daten)


def test_unbekannte_felder(daten):
    daten["service"] = "beliebig"
    with pytest.raises(AnsagenFehler):
        pruefen(daten)


def test_groessenlimit(daten):
    daten["unbekannt"] = "x" * 600000
    with pytest.raises(AnsagenFehler, match="groß"):
        pruefen(daten)


def test_alarm_fester_text(daten):
    ansage = daten["ansagen"][0]
    ansage["ausloeser"] = {
        "art": "rauch",
        "entity_id": "binary_sensor.rauch",
    }

    with pytest.raises(AnsagenFehler):
        pruefen(daten)

    ansage["bausteine"] = []
    assert pruefen(daten)["ansagen"][0]["an"] is True


def test_kinderruf_nur_fester_satz(daten):
    daten["kinderruf"] = "test"
    assert pruefen(daten)["kinderruf"] == "test"

    daten["ansagen"][0]["bausteine"] = [
        {"art": "satz", "text": "{geraet}"}
    ]
    with pytest.raises(AnsagenFehler):
        pruefen(daten)


async def test_revision_und_neustart(hass, hass_storage, daten):
    speicher = AnsagenSpeicher(hass, "eintrag")
    await speicher.async_laden()

    assert speicher.revision == 0
    assert await speicher.async_ersetzen(daten, 0) == 1

    with pytest.raises(AnsagenFehler):
        await speicher.async_ersetzen(daten, 0)

    kopie = speicher.daten
    kopie["ansagen"].clear()
    assert len(speicher.daten["ansagen"]) == 1

    neu = AnsagenSpeicher(hass, "eintrag")
    await neu.async_laden()

    assert neu.revision == 1
    assert neu.daten == speicher.daten


async def test_erstellungsdatum_nicht_manipulierbar(
    hass, hass_storage, daten
):
    speicher = AnsagenSpeicher(hass, "eintrag")
    await speicher.async_laden()
    await speicher.async_ersetzen(daten, 0)

    erstellt = speicher.daten["ansagen"][0]["erstellt"]
    assert erstellt != daten["ansagen"][0]["erstellt"]

    daten["ansagen"][0]["erstellt"] = "2000-01-01T00:00:00+00:00"
    await speicher.async_ersetzen(daten, 1)

    assert speicher.daten["ansagen"][0]["erstellt"] == erstellt

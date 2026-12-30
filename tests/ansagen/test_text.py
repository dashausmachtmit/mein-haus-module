"""Speech generation tests without external services."""

from datetime import date, datetime, time
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from custom_components.haus_macht_mit_module.ansagen.text import (
    Text,
    datum,
    dezimal,
    uhrzeit,
    zahl,
)

JETZT = datetime(2026, 5, 4, 9, 15, tzinfo=ZoneInfo("Europe/Berlin"))


@pytest.mark.parametrize(
    ("wert", "erwartet"),
    [
        (0, "null"),
        (1, "eins"),
        (16, "sechzehn"),
        (21, "einundzwanzig"),
        (30, "dreißig"),
        (101, "einhunderteins"),
        (2026, "zweitausendsechsundzwanzig"),
        (-5, "minus fünf"),
    ],
)
def test_zahl(wert, erwartet):
    assert zahl(wert) == erwartet


def test_dezimal():
    assert dezimal("21.5") == "einundzwanzig Komma fünf"
    assert dezimal("-2,5") == "minus zwei Komma fünf"
    assert dezimal("unknown") is None
    assert dezimal(None) is None
    assert dezimal("NaN") is None


def test_zeit_und_datum():
    assert uhrzeit(time(1, 0)) == "ein Uhr"
    assert uhrzeit(time(7, 5)) == "sieben Uhr fünf"
    assert datum(date(2026, 3, 1)).startswith("erste März")
    assert datum(date(2026, 3, 3)).startswith("dritte März")


@pytest.mark.parametrize(
    "wert",
    ["unknown", "unavailable", "None", "nan", ""],
)
async def test_fehlende_temperatur(hass, ansage, wert):
    hass.states.async_set(
        "sensor.temperatur",
        wert,
        {"unit_of_measurement": "°C"},
    )
    ansage["bausteine"] = [
        {"art": "temperatur", "entity_id": "sensor.temperatur"}
    ]

    assert await Text(hass).async_bauen(ansage, JETZT) == ""


async def test_natuerliche_temperatur(hass, ansage):
    hass.states.async_set(
        "sensor.temperatur",
        "21.5",
        {"unit_of_measurement": "°C"},
    )
    ansage["bausteine"] = [
        {
            "art": "temperatur",
            "entity_id": "sensor.temperatur",
            "ort": "Draußen",
        }
    ]

    text = await Text(hass).async_bauen(ansage, JETZT)
    assert text == "Draußen sind es einundzwanzig Komma fünf Grad."


async def test_platzhalter(hass, ansage):
    ansage["bausteine"] = [
        {"art": "satz", "text": "Es ist {uhrzeit}."},
        {"art": "satz", "text": "{geraet} ist fertig."},
    ]
    text = await Text(hass).async_bauen(ansage, JETZT)
    assert text == "Es ist neun Uhr fünfzehn."


async def test_freier_satz_mit_zahlen(hass, ansage):
    ansage["bausteine"] = [
        {"art": "satz", "text": "Um 07:30 sind es 12,5 °C."}
    ]
    text = await Text(hass).async_bauen(ansage, JETZT)
    assert text == "Um sieben Uhr dreißig sind es zwölf Komma fünf Grad."


async def test_anwesende_und_fenster(hass, ansage):
    hass.states.async_set("person.a", "home", {"friendly_name": "A"})
    hass.states.async_set("person.b", "not_home", {"friendly_name": "B"})
    hass.states.async_set(
        "binary_sensor.fenster", "on", {"friendly_name": "Das Fenster"}
    )

    ansage["bausteine"] = [
        {"art": "begruessung"},
        {"art": "anwesende", "personen": ["person.a", "person.b"]},
        {"art": "fenster", "sensoren": ["binary_sensor.fenster"]},
    ]

    text = await Text(hass).async_bauen(ansage, JETZT)

    assert text == "Guten Morgen. A ist zu Hause. Das Fenster ist noch offen."


async def test_geburtstag(hass, ansage):
    ansage["bausteine"] = [
        {
            "art": "geburtstage",
            "personen": [
                {"name": "A", "datum": "05-04"},
                {"name": "B", "datum": "05-05"},
            ],
        }
    ]
    assert await Text(hass).async_bauen(ansage, JETZT) == (
        "A hat heute Geburtstag."
    )


async def test_wetter_vorhersage(hass, ansage):
    hass.states.async_set(
        "weather.test", "cloudy", {"temperature_unit": "°C"}
    )
    ansage["bausteine"] = [
        {"art": "wetter", "entity_id": "weather.test"}
    ]

    antwort = {
        "weather.test": {
            "forecast": [
                {
                    "datetime": "2026-05-04T12:00:00+02:00",
                    "condition": "sunny",
                    "temperature": 23,
                }
            ]
        }
    }

    with patch(
        "homeassistant.core.ServiceRegistry.async_call",
        new_callable=AsyncMock,
        return_value=antwort,
    ) as dienst:
        text = await Text(hass).async_bauen(ansage, JETZT)

    assert "sonnig" in text
    assert "dreiundzwanzig Grad" in text
    assert dienst.await_args.args[:2] == ("weather", "get_forecasts")
    assert dienst.await_args.kwargs["return_response"] is True


async def test_vergangene_termine_entfallen(hass, ansage):
    ansage["bausteine"] = [
        {"art": "termine", "kalender": ["calendar.test"]}
    ]

    antwort = {
        "calendar.test": {
            "events": [
                {
                    "summary": "Vergangen",
                    "start": "2026-05-04T07:00:00+02:00",
                    "end": "2026-05-04T08:00:00+02:00",
                },
                {
                    "summary": "Besprechung",
                    "start": "2026-05-04T10:00:00+02:00",
                    "end": "2026-05-04T11:00:00+02:00",
                },
                {
                    "summary": "Ganztägig",
                    "start": "2026-05-04",
                    "end": "2026-05-05",
                },
            ]
        }
    }

    with patch(
        "homeassistant.core.ServiceRegistry.async_call",
        new_callable=AsyncMock,
        return_value=antwort,
    ) as dienst:
        text = await Text(hass).async_bauen(ansage, JETZT)

    assert "Vergangen" not in text
    assert "Besprechung" in text
    assert "zehn Uhr" in text
    assert "Ganztägig" in text
    assert dienst.await_args.args[:2] == ("calendar", "get_events")


async def test_muell_morgen(hass, ansage):
    ansage["bausteine"] = [
        {"art": "muell", "entity_id": "calendar.muell", "morgen": True}
    ]

    antwort = {
        "calendar.muell": {
            "events": [
                {
                    "summary": "Altpapier",
                    "start": "2026-05-05",
                    "end": "2026-05-06",
                }
            ]
        }
    }

    with patch(
        "homeassistant.core.ServiceRegistry.async_call",
        new_callable=AsyncMock,
        return_value=antwort,
    ):
        text = await Text(hass).async_bauen(ansage, JETZT)

    assert "Morgen" in text
    assert "Altpapier" in text


@pytest.mark.parametrize("art", ["rauch", "wasser"])
async def test_alarmtext_unveraenderlich(hass, ansage, art):
    ansage["ausloeser"] = {"art": art}
    ansage["bausteine"] = [{"art": "satz", "text": "Falscher Text"}]

    text = await Text(hass).async_bauen(ansage, JETZT)
    assert "Achtung!" in text
    assert "Falscher Text" not in text


@pytest.mark.parametrize(
    ("wert", "gesprochen"),
    [("0", "null Grad"), ("1", "ein Grad"), ("-1", "minus ein Grad"), ("21", "einundzwanzig Grad")],
)
async def test_grad_sprechen(hass, ansage, wert, gesprochen):
    hass.states.async_set(
        "sensor.temperatur", wert, {"unit_of_measurement": "°C"}
    )
    ansage["bausteine"] = [
        {"art": "temperatur", "entity_id": "sensor.temperatur", "ort": "Draußen"}
    ]
    assert await Text(hass).async_bauen(ansage, JETZT) == (
        f"Draußen sind es {gesprochen}."
    )


async def test_alarm_nennt_den_raum(hass, ansage):
    ansage["ausloeser"] = {"art": "rauch", "entity_id": "binary_sensor.rauch"}
    text = await Text(hass).async_bauen(ansage, JETZT, {"raum": "Küche"})
    assert text == "Achtung! Ein Rauchmelder hat ausgelöst. Ort: Küche."

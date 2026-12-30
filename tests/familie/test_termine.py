"""Test calendar boundaries, permissions and service isolation."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.haus_macht_mit_module.familie.speicher import (
    Ungueltig,
    Verboten,
)
from custom_components.haus_macht_mit_module.familie.termine import aufteilen

pytestmark = pytest.mark.asyncio

BERLIN = ZoneInfo("Europe/Berlin")


@pytest.mark.parametrize(
    ("tag", "stunden"),
    [
        (date(2026, 3, 29), 23),
        (date(2026, 10, 25), 25),
    ],
)
async def test_zeitumstellung(familie, konto, dienst, tag, stunden):
    dienst.return_value = {"calendar.familie": {"events": []}}

    await familie.async_woche(konto(), tag, 1)

    daten = dienst.await_args.args[2]
    beginn = datetime.fromisoformat(daten["start_date_time"])
    ende = datetime.fromisoformat(daten["end_date_time"])

    assert ende.astimezone(UTC) - beginn.astimezone(UTC) == timedelta(
        hours=stunden
    )
    assert dienst.await_args.kwargs["blocking"] is True
    assert dienst.await_args.kwargs["return_response"] is True


async def test_mehrtaegig_ganztags_exklusiv():
    abschnitte = aufteilen(
        {
            "start": "2026-03-28",
            "end": "2026-03-31",
            "summary": "Ausflug",
            "description": "Privater Inhalt",
        },
        "calendar.familie",
        date(2026, 3, 27),
        7,
        BERLIN,
    )

    assert [tag.day for tag, _ in abschnitte] == [28, 29, 30]
    assert [daten["erster"] for _, daten in abschnitte] == [
        True,
        False,
        False,
    ]
    assert [daten["letzter"] for _, daten in abschnitte] == [
        False,
        False,
        True,
    ]
    assert all("description" not in daten for _, daten in abschnitte)


async def test_utc_ueber_mitternacht():
    abschnitte = aufteilen(
        {
            "start": "2026-07-01T21:30:00Z",
            "end": "2026-07-02T00:30:00Z",
            "summary": "Nacht",
        },
        "calendar.familie",
        date(2026, 7, 1),
        2,
        BERLIN,
    )

    assert len(abschnitte) == 2
    assert abschnitte[0][1]["beginn"] == "2026-07-01T23:30:00+02:00"
    assert abschnitte[1][1]["ende"] == "2026-07-02T02:30:00+02:00"


async def test_mitternacht_kein_zusatztag():
    abschnitte = aufteilen(
        {
            "start": "2026-10-24T20:00:00+02:00",
            "end": "2026-10-25T00:00:00+02:00",
            "summary": "Abend",
        },
        "calendar.familie",
        date(2026, 10, 24),
        3,
        BERLIN,
    )

    assert len(abschnitte) == 1
    assert abschnitte[0][1]["letzter"]


async def test_sortierung_und_titellaenge(familie, konto, dienst):
    dienst.return_value = {
        "calendar.familie": {
            "events": [
                {
                    "start": "2026-04-02T09:00:00+02:00",
                    "end": "2026-04-02T10:00:00+02:00",
                    "summary": "Z" * 250,
                },
                {
                    "start": "2026-04-02",
                    "end": "2026-04-03",
                    "summary": "Ganztags",
                },
                {
                    "start": "2026-04-02T09:00:00+02:00",
                    "end": "2026-04-02T10:00:00+02:00",
                    "summary": "Apfel",
                },
            ]
        }
    }

    ergebnis = await familie.async_woche(konto(), date(2026, 4, 2), 1)
    termine = ergebnis["tage"][0]["termine"]

    assert [t["titel"] for t in termine] == [
        "Ganztags",
        "Apfel",
        "Z" * 200,
    ]


@pytest.mark.parametrize(
    "fehler",
    [TimeoutError(), HomeAssistantError("test"), ValueError("test")],
)
async def test_kaputter_kalender_isoliert(
    familie,
    konto,
    dienst,
    fehler,
):
    familie.speicher.daten["einstellungen"]["kalender"].append(
        {
            "entity_id": "calendar.muell",
            "name": "Zweiter Kalender",
            "farbe": "gelb",
            "sichtbar": [],
        }
    )

    async def antwort(_domain, _service, daten, **_kwargs):
        if daten["entity_id"] == "calendar.muell":
            raise fehler
        return {
            "calendar.familie": {
                "events": [
                    {
                        "start": "2026-04-01",
                        "end": "2026-04-02",
                        "summary": "Vorhanden",
                    }
                ]
            }
        }

    dienst.side_effect = antwort
    ergebnis = await familie.async_woche(konto(), date(2026, 4, 1), 1)

    assert len(ergebnis["fehler"]) == 1
    assert ergebnis["fehler"][0]["kalender"] == "calendar.muell"
    assert ergebnis["tage"][0]["termine"][0]["titel"] == "Vorhanden"


async def test_versteckter_kalender_wird_nicht_abgerufen(
    familie,
    konto,
    dienst,
):
    familie.speicher.daten["einstellungen"]["kalender"][0]["sichtbar"] = []
    ergebnis = await familie.async_woche(
        konto("kind"),
        date(2026, 4, 1),
        1,
    )

    dienst.assert_not_awaited()
    assert ergebnis["tage"][0]["termine"] == []


async def test_fehlendes_leserecht(familie, konto, dienst):
    user = konto()
    user.permissions.lesen.clear()

    await familie.async_woche(user, date(2026, 4, 1), 1)
    dienst.assert_not_awaited()


@pytest.mark.parametrize("tage", [0, 43, -1, True])
async def test_ungueltiger_zeitraum(familie, konto, tage):
    with pytest.raises(Ungueltig):
        await familie.async_woche(konto(), date(2026, 4, 1), tage)


async def test_termin_mit_context(familie, konto, dienst):
    user = konto("erwachsen")
    await familie.async_termin_anlegen(
        user,
        entity_id="calendar.familie",
        titel="Treffen",
        beginn="2026-04-01",
        ende="2026-04-02",
        ganztags=True,
    )

    assert dienst.await_args.args[:2] == ("calendar", "create_event")
    assert dienst.await_args.args[2]["start_date"] == "2026-04-01"
    assert dienst.await_args.kwargs["context"].user_id == user.id


@pytest.mark.parametrize(
    ("beginn", "ende", "ganztags"),
    [
        ("2026-04-01", "2026-04-01", True),
        ("2026-04-01", "2026-05-03", True),
        ("2026-03-29T02:30:00", "2026-03-29T04:30:00", False),
        ("2026-10-25T02:30:00", "2026-10-25T04:30:00", False),
        ("2026-04-01T12:00:00", "2026-04-01T11:00:00", False),
    ],
)
async def test_ungueltiger_termin(
    familie,
    konto,
    dienst,
    beginn,
    ende,
    ganztags,
):
    with pytest.raises(Ungueltig):
        await familie.async_termin_anlegen(
            konto(),
            entity_id="calendar.familie",
            titel="Termin",
            beginn=beginn,
            ende=ende,
            ganztags=ganztags,
        )

    dienst.assert_not_awaited()


async def test_fehlendes_steuerrecht(familie, konto, dienst):
    user = konto()
    user.permissions.steuern.clear()

    with pytest.raises(Verboten):
        await familie.async_termin_anlegen(
            user,
            entity_id="calendar.familie",
            titel="Termin",
            beginn="2026-04-01",
            ende="2026-04-02",
            ganztags=True,
        )

    dienst.assert_not_awaited()


async def test_fehlendes_create_feature(hass, familie, konto, dienst):
    hass.states.async_set(
        "calendar.familie",
        "off",
        {"supported_features": 0},
    )

    with pytest.raises(Ungueltig):
        await familie.async_termin_anlegen(
            konto(),
            entity_id="calendar.familie",
            titel="Termin",
            beginn="2026-04-01",
            ende="2026-04-02",
            ganztags=True,
        )

    dienst.assert_not_awaited()

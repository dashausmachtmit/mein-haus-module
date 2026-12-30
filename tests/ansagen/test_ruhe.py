"""Quiet hours, daylight saving and cooldown tests."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from custom_components.haus_macht_mit_module.ansagen.ruhe import (
    entscheiden,
    in_ruhezeit,
)

BERLIN = ZoneInfo("Europe/Berlin")


@pytest.mark.parametrize(
    ("zeit", "erwartet"),
    [
        ("2026-01-05T21:59", False),
        ("2026-01-05T22:00", True),
        ("2026-01-05T23:59", True),
        ("2026-01-06T00:00", True),
        ("2026-01-06T06:59", True),
        ("2026-01-06T07:00", False),
        ("2026-01-06T22:00", False),
    ],
)
def test_mitternacht(zeit, erwartet):
    regel = {"von": "22:00", "bis": "07:00", "tage": [0]}
    jetzt = datetime.fromisoformat(zeit).replace(tzinfo=BERLIN)
    assert in_ruhezeit(regel, jetzt) is erwartet


@pytest.mark.parametrize("fold", [0, 1])
def test_winterzeit_beide_stunden(fold):
    regel = {"von": "22:00", "bis": "07:00", "tage": [5]}
    jetzt = datetime(2026, 10, 25, 2, 30, tzinfo=BERLIN, fold=fold)
    assert in_ruhezeit(regel, jetzt)


def test_sommerzeit():
    regel = {"von": "22:00", "bis": "07:00", "tage": [5]}
    vorher = datetime(2026, 3, 29, 1, 59, tzinfo=BERLIN)
    danach = datetime(2026, 3, 29, 3, 0, tzinfo=BERLIN)

    assert in_ruhezeit(regel, vorher)
    assert in_ruhezeit(regel, danach)


def test_mindestabstand_echte_zeit(ansage, daten):
    ansage["erstellt"] = "2026-01-01T00:00:00+00:00"
    ansage["hoechstens_alle_minuten"] = 45

    vorher = datetime(2026, 10, 25, 2, 30, tzinfo=BERLIN, fold=0)
    danach = datetime(2026, 10, 25, 2, 30, tzinfo=BERLIN, fold=1)

    assert entscheiden(ansage, daten, "raum", danach, vorher).erlaubt


@pytest.mark.parametrize("art", ["rauch", "wasser"])
def test_alarm_hat_vorrang(ansage, daten, art):
    ansage["ausloeser"] = {"art": art}
    ansage["tage"] = []
    daten["pause"] = True
    daten["gaestemodus"] = True
    daten["kind_schlaeft"] = ["raum"]

    ergebnis = entscheiden(
        ansage, daten, "raum", datetime.now(BERLIN)
    )
    assert ergebnis.erlaubt
    assert "Alarm" in ergebnis.grund


def test_nur_mitschreiben(ansage, daten):
    jetzt = datetime.now(BERLIN)
    daten["nur_mitschreiben"] = True

    ergebnis = entscheiden(ansage, daten, "raum", jetzt)
    assert not ergebnis.erlaubt
    assert "schreibt" in ergebnis.grund

    assert entscheiden(
        ansage, daten, "raum", jetzt, manuell=True
    ).erlaubt



@pytest.mark.parametrize(
    ("feld", "wert", "grund"),
    [
        ("gaestemodus", True, "Gästemodus"),
        ("kind_schlaeft", ["raum"], "Kind"),
        ("pause", True, "pausiert"),
    ],
)
def test_sperren(ansage, daten, feld, wert, grund):
    daten[feld] = wert
    ergebnis = entscheiden(
        ansage, daten, "raum", datetime.now(BERLIN), manuell=True
    )
    assert not ergebnis.erlaubt
    assert grund in ergebnis.grund

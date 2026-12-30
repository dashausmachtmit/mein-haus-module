"""Test strict municipal calendar parsing and import previews."""

from __future__ import annotations

from datetime import date, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.haus_macht_mit_module.familie.muell import (
    ablauf,
    importieren,
    tonne_finden,
)
from custom_components.haus_macht_mit_module.familie.speicher import (
    STANDARD_TONNEN,
    Konflikt,
    NichtGefunden,
    Ungueltig,
)

BERLIN = ZoneInfo("Europe/Berlin")
HEUTE = date(2026, 1, 1)


def ics(*bloecke):
    teile = ["BEGIN:VCALENDAR", "VERSION:2.0"]
    for block in bloecke:
        teile.extend(["BEGIN:VEVENT", block, "END:VEVENT"])
    teile.append("END:VCALENDAR")
    return "\r\n".join(teile)


def lesen(text):
    return importieren(text, list(STANDARD_TONNEN), BERLIN, HEUTE)


@pytest.mark.parametrize(
    ("titel", "kennung"),
    [
        ("Biotonne", "bio"),
        ("Restmülltonne 14-tägig", "rest"),
        ("Papier/Pappe", "papier"),
        ("Restabfall", "rest"),
        ("Hausmüll", "rest"),
        ("Biomüll", "bio"),
        ("Blaue Tonne", "papier"),
        ("Gelbe Tonne", "gelb"),
        ("LVP", "gelb"),
        ("Leichtverpackungen", "gelb"),
        ("Wertstofftonne", "gelb"),
        ("Altglas", "glas"),
        ("Sperrmüll", "sonstiges"),
        ("Beliebiger Termin", "sonstiges"),
    ],
)
def test_tonnen(titel, kennung):
    assert tonne_finden(titel, list(STANDARD_TONNEN)) == kennung


def test_laengster_treffer():
    tonnen = [
        {"kennung": "kurz", "suchworte": ["Papier"]},
        {"kennung": "lang", "suchworte": ["Papiertonne"]},
    ]
    assert tonne_finden("Papiertonne", tonnen) == "lang"


def test_bom_faltung_escapes_und_lf():
    text = "\ufeff" + ics(
        "DTSTART;VALUE=DATE:20260104\r\n"
        "SUMMARY:Papier\\, Pappe\\; Test\\nZwei\r\n"
        " te Zeile"
    ).replace("\r\n", "\n")

    ergebnis, daten = lesen(text)

    assert ergebnis["anzahl"] == 1
    assert daten[0]["titel"] == "Papier, Pappe; Test\nZweite Zeile"
    assert set(daten[0]) == {"datum", "tonne", "titel"}


@pytest.mark.parametrize(
    ("beginn", "datum"),
    [
        ("DTSTART;VALUE=DATE:20260401", "2026-04-01"),
        ("DTSTART:20260331T223000Z", "2026-04-01"),
        ("DTSTART;TZID=Europe/Berlin:20260401T070000", "2026-04-01"),
        ("DTSTART:20260401T070000", "2026-04-01"),
        ("DTSTART;TZID=America/New_York:20260331T230000", "2026-04-01"),
    ],
)
def test_datumsformen(beginn, datum):
    ergebnis, daten = lesen(ics(f"{beginn}\nSUMMARY:Biotonne"))
    assert not ergebnis["nicht_gelesen"]
    assert daten[0]["datum"] == datum


def test_unbekannte_tonne_bleibt_erhalten():
    _, daten = lesen(
        ics("DTSTART;VALUE=DATE:20260202\nSUMMARY:Schadstoffmobil")
    )

    assert daten == [
        {
            "datum": "2026-02-02",
            "tonne": "sonstiges",
            "titel": "Schadstoffmobil",
        }
    ]


def test_cancelled_und_exdate():
    ergebnis, daten = lesen(
        ics(
            "DTSTART;VALUE=DATE:20260101\n"
            "SUMMARY:Biotonne\n"
            "RRULE:FREQ=DAILY;COUNT=5\n"
            "EXDATE;VALUE=DATE:20260102,20260104",
            "DTSTART;VALUE=DATE:20260106\n"
            "SUMMARY:Glas\n"
            "STATUS:CANCELLED",
        )
    )

    assert [a["datum"] for a in daten] == [
        "2026-01-01",
        "2026-01-03",
        "2026-01-05",
    ]
    assert ergebnis["anzahl"] == 3
    assert ergebnis["je_tonne"]["bio"] == 3
    assert not ergebnis["nicht_gelesen"]


def test_exdate_utc():
    _, daten = lesen(
        ics(
            "DTSTART;TZID=Europe/Berlin:20260101T070000\n"
            "SUMMARY:Papier\n"
            "RRULE:FREQ=DAILY;COUNT=3\n"
            "EXDATE:20260102T060000Z"
        )
    )

    assert [a["datum"] for a in daten] == [
        "2026-01-01",
        "2026-01-03",
    ]


@pytest.mark.parametrize(
    ("beginn", "regel", "erwartet"),
    [
        (
            "20260101",
            "FREQ=DAILY;INTERVAL=2;COUNT=3",
            ["2026-01-01", "2026-01-03", "2026-01-05"],
        ),
        (
            "20260105",
            "FREQ=WEEKLY;BYDAY=MO,WE;COUNT=4",
            ["2026-01-05", "2026-01-07", "2026-01-12", "2026-01-14"],
        ),
        (
            "20260105",
            "FREQ=WEEKLY;INTERVAL=2;COUNT=3",
            ["2026-01-05", "2026-01-19", "2026-02-02"],
        ),
        (
            "20260131",
            "FREQ=MONTHLY;COUNT=3",
            ["2026-01-31", "2026-03-31", "2026-05-31"],
        ),
        (
            "20240229",
            "FREQ=YEARLY;COUNT=3",
            ["2024-02-29", "2028-02-29", "2032-02-29"],
        ),
        (
            "20260101",
            "FREQ=DAILY;UNTIL=20260103",
            ["2026-01-01", "2026-01-02", "2026-01-03"],
        ),
    ],
)
def test_wiederholungen(beginn, regel, erwartet):
    ergebnis, daten = lesen(
        ics(
            f"DTSTART;VALUE=DATE:{beginn}\n"
            f"SUMMARY:Papier\nRRULE:{regel}"
        )
    )

    assert not ergebnis["nicht_gelesen"]
    assert [a["datum"] for a in daten] == erwartet


def test_unendliche_regel():
    ergebnis, daten = lesen(
        ics(
            "DTSTART;VALUE=DATE:20260101\n"
            "SUMMARY:Glas\nRRULE:FREQ=DAILY"
        )
    )

    assert ergebnis["anzahl"] == 401
    assert daten[-1]["datum"] == (HEUTE + timedelta(days=400)).isoformat()


@pytest.mark.parametrize(
    "regel",
    [
        "FREQ=HOURLY",
        "FREQ=MONTHLY;BYDAY=MO",
        "FREQ=WEEKLY;BYDAY=1MO",
        "FREQ=DAILY;INTERVAL=0",
        "FREQ=DAILY;COUNT=0",
        "FREQ=DAILY;COUNT=2;UNTIL=20260201",
        "FREQ=DAILY;BYMONTH=1",
        "FREQ=DAILY;FREQ=WEEKLY",
        "FREQ=WEEKLY;BYDAY=XY",
        "FREQ=WEEKLY;BYDAY=MO",
        "COUNT=2",
        "UNSINN",
    ],
)
def test_unbekannte_regel_wird_gemeldet(regel):
    ergebnis, daten = lesen(
        ics(
            "DTSTART;VALUE=DATE:20260101\n"
            f"SUMMARY:Papier\nRRULE:{regel}",
            "DTSTART;VALUE=DATE:20260102\nSUMMARY:Glas",
        )
    )

    assert len(daten) == 1
    assert len(ergebnis["nicht_gelesen"]) == 1
    assert ergebnis["nicht_gelesen"][0]["titel"] == "Papier"
    assert ergebnis["nicht_gelesen"][0]["grund"]


@pytest.mark.parametrize(
    "block",
    [
        "SUMMARY:Papier",
        "DTSTART;VALUE=DATE:20260102",
        "DTSTART;VALUE=DATE:20260230\nSUMMARY:Glas",
        "DTSTART;TZID=Unbekannt/Ort:20260101T070000\nSUMMARY:Glas",
        "DTSTART:20260329T023000\nSUMMARY:Glas",
        "DTSTART;VALUE=DATE:20260101\nSUMMARY:Glas\nRDATE:20260102",
        "DTSTART;VALUE=DATE:20260101\nSUMMARY:Glas\nRECURRENCE-ID:20260102",
    ],
)
def test_ungueltiger_einzeltermin(block):
    ergebnis, daten = lesen(ics(block))
    assert daten == []
    assert len(ergebnis["nicht_gelesen"]) == 1


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Unsinn",
        "BEGIN:VCALENDAR\nEND:VCALENDAR",
        "BEGIN:VCALENDAR\nBEGIN:VEVENT\nEND:VCALENDAR",
        "x" * 1_000_001,
    ],
)
def test_ungueltige_datei(text):
    with pytest.raises(Ungueltig):
        lesen(text)


def test_mehr_als_3000():
    with pytest.raises(Ungueltig):
        lesen(
            ics(
                "DTSTART;VALUE=DATE:20260101\n"
                "SUMMARY:Glas\nRRULE:FREQ=DAILY;COUNT=3001"
            )
        )


@pytest.mark.parametrize(
    ("abstand", "warnung"),
    [(21, False), (20, True), (0, True), (-1, True)],
)
def test_ablauf(abstand, warnung):
    tag = HEUTE + timedelta(days=abstand)
    meldung = ablauf([{"datum": tag.isoformat()}], HEUTE)

    assert bool(meldung) is warnung
    if warnung:
        assert tag.strftime("%d.%m.%Y") in meldung


@pytest.mark.asyncio
async def test_vorschau_und_uebernahme(familie, konto):
    user = konto()
    text = ics("DTSTART;VALUE=DATE:20270101\nSUMMARY:Papier")

    vorschau = await familie.async_muell_vorschau(user, text)

    assert familie.speicher.daten["abholungen"] == []
    familie.speicher.store.async_save.assert_not_awaited()

    ergebnis = await familie.async_muell_uebernehmen(
        user,
        vorschau["vorschau_id"],
        vorschau["revision"],
    )

    assert ergebnis["anzahl"] == 1
    assert familie.einstellungen["muell"]["quelle"] == "datei"
    assert familie.revision == 1
    assert await familie.async_abholungen(date(2027, 1, 1), 1) == [
        {
            "datum": "2027-01-01",
            "tonne": "papier",
            "titel": "Papier",
        }
    ]


@pytest.mark.asyncio
async def test_fremde_vorschau(familie, konto, haus):
    user = konto()
    anderer = konto()
    anderer.id = "anderes_konto"
    haus.rollen[anderer.id] = "verwaltung"

    vorschau = await familie.async_muell_vorschau(
        user,
        ics("DTSTART;VALUE=DATE:20270101\nSUMMARY:Papier"),
    )

    with pytest.raises(NichtGefunden):
        await familie.async_muell_uebernehmen(
            anderer,
            vorschau["vorschau_id"],
            0,
        )


@pytest.mark.asyncio
async def test_veraltete_vorschau(familie, konto, einstellungen):
    user = konto()
    vorschau = await familie.async_muell_vorschau(
        user,
        ics("DTSTART;VALUE=DATE:20270101\nSUMMARY:Papier"),
    )

    await familie.async_speichern(user, 0, einstellungen)

    with pytest.raises(Konflikt):
        await familie.async_muell_uebernehmen(
            user,
            vorschau["vorschau_id"],
            0,
        )


@pytest.mark.parametrize(
    "beginn",
    [
        "DTSTART:20260104",
        'DTSTART;TZID="Europe/Berlin":20260104T060000',
        "DTSTART;TZID=W. Europe Standard Time:20260104T060000",
    ],
)
def test_schreibweisen_aus_der_praxis(beginn):
    ergebnis, daten = lesen(ics(f"{beginn}\r\nSUMMARY:Abholung\\: Papier"))
    assert not ergebnis["nicht_gelesen"]
    assert daten[0] == {
        "datum": "2026-01-04",
        "tonne": "papier",
        "titel": "Abholung: Papier",
    }


def test_wochenbeginn():
    kopf = "DTSTART;VALUE=DATE:20260105\r\nSUMMARY:Bio\r\nRRULE:FREQ=WEEKLY;COUNT=2;"
    gut, daten = lesen(ics(kopf + "INTERVAL=2;WKST=MO"))
    assert [d["datum"] for d in daten] == ["2026-01-05", "2026-01-19"]
    assert not gut["nicht_gelesen"]
    schlecht, _ = lesen(ics(kopf + "INTERVAL=2;WKST=SU"))
    assert schlecht["nicht_gelesen"]

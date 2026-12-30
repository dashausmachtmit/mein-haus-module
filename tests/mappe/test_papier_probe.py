"""Test print output, completeness and practical checks."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime

import pytest

from custom_components.haus_macht_mit_module.mappe import papier
from custom_components.haus_macht_mit_module.mappe.speicher import (
    Fehler,
    eintrag,
    leer,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("konto", ["besitzer", "verwaltung", "erwachsen"])
async def test_probe_und_verfall(mappe, revision, konto):
    wert = deepcopy(mappe._daten["inhalt"]["eintraege"][0])
    ident = wert["id"]

    await mappe.async_befehl(
        konto,
        "probe",
        {
            "revision": revision(),
            "id": ident,
            "ergebnis": "klappt_nicht",
        },
    )

    ergebnis = await mappe.async_befehl("besitzer", "luecken", {})

    assert any(
        l["art"] == "probe" and l["eintrag_id"] == ident
        for l in ergebnis["offen"]
    )

    wert["ort"] = "Flur"

    await mappe.async_befehl(
        "besitzer",
        "eintrag",
        {
            "revision": revision(),
            "aktion": "aendern",
            "id": ident,
            "eintrag": wert,
        },
    )

    assert ident in mappe._daten["proben"]

    wert["von_hand"] = "Drücke den Schalter neben der Tür."

    await mappe.async_befehl(
        "besitzer",
        "eintrag",
        {
            "revision": revision(),
            "aktion": "aendern",
            "id": ident,
            "eintrag": wert,
        },
    )

    assert ident not in mappe._daten["proben"]


@pytest.mark.asyncio
async def test_probe_bei_gesamtspeicherung(mappe, revision):
    ident = mappe._daten["inhalt"]["eintraege"][0]["id"]

    await mappe.async_befehl(
        "erwachsen",
        "probe",
        {
            "revision": revision(),
            "id": ident,
            "ergebnis": "klappt",
        },
    )

    dokument = deepcopy(mappe._daten["inhalt"])
    dokument["eintraege"][0]["von_hand"] = "Nutze den zweiten Schalter."

    await mappe.async_befehl(
        "besitzer",
        "speichern",
        {"revision": revision(), "inhalt": dokument},
    )

    assert ident not in mappe._daten["proben"]


@pytest.mark.asyncio
async def test_loeschen_entfernt_probe(mappe, revision):
    ident = mappe._daten["inhalt"]["eintraege"][0]["id"]

    await mappe.async_befehl(
        "erwachsen",
        "probe",
        {
            "revision": revision(),
            "id": ident,
            "ergebnis": "klappt",
        },
    )

    await mappe.async_befehl(
        "besitzer",
        "eintrag",
        {"revision": revision(), "aktion": "loeschen", "id": ident},
    )

    assert ident not in mappe._daten["proben"]


@pytest.mark.asyncio
async def test_luecken(mappe, revision):
    await mappe.async_befehl(
        "besitzer",
        "eintrag",
        {
            "revision": revision(),
            "aktion": "anlegen",
            "eintrag": {
                "gruppe": "technik",
                "name": "Türschloss",
            },
        },
    )

    ergebnis = await mappe.async_befehl("besitzer", "luecken", {})
    arten = {l["art"] for l in ergebnis["offen"]}

    assert {
        "von_hand",
        "zugang",
        "stromausfall",
        "papier",
        "sicherung",
    } <= arten

    assert ergebnis["fertig"] + len(ergebnis["offen"]) == ergebnis["gesamt"]


@pytest.mark.asyncio
async def test_papierstand(mappe, revision, uhr):
    await mappe.async_befehl(
        "besitzer",
        "papier",
        {"umfang": "alles"},
    )

    assert mappe._daten["papier_am"] is None

    await mappe.async_befehl(
        "besitzer",
        "papier",
        {
            "umfang": "alles",
            "gedruckt": True,
            "revision": revision(),
        },
    )

    ergebnis = await mappe.async_befehl("besitzer", "luecken", {})
    assert not any(l["art"] == "papier" for l in ergebnis["offen"])

    uhr.weiter(minutes=1)

    await mappe.async_befehl(
        "besitzer",
        "eintrag",
        {
            "revision": revision(),
            "aktion": "anlegen",
            "eintrag": {"gruppe": "haus", "name": "Kellerlicht"},
        },
    )

    ergebnis = await mappe.async_befehl("besitzer", "luecken", {})
    assert any(l["art"] == "papier" for l in ergebnis["offen"])


def test_vertragssumme_und_sortierung():
    daten = leer()
    jetzt = datetime(2026, 2, 1, tzinfo=UTC)

    for name, betrag, rhythmus, dringlichkeit in (
        ("Jahresvertrag", 12000, "jahr", "spaeter"),
        ("Monatsvertrag", 1500, "monat", "heute"),
        ("Quartalsvertrag", 900, "quartal", "woche"),
    ):
        daten["inhalt"]["eintraege"].append(
            eintrag(
                {
                    "name": name,
                    "gruppe": "vertrag",
                    "dringlichkeit": dringlichkeit,
                    "kosten": {
                        "betrag_cent": betrag,
                        "rhythmus": rhythmus,
                    },
                },
                jetzt,
            )
        )

    vorher = deepcopy(daten)
    ausdruck = papier.erstellen(daten, "alles")

    assert ausdruck["vertraege"]["summe_monat_cent"] == 2800

    assert [
        e["name"] for e in ausdruck["vertraege"]["eintraege"]
    ] == [
        "Monatsvertrag",
        "Quartalsvertrag",
        "Jahresvertrag",
    ]

    assert daten == vorher

    haus = papier.erstellen(daten, "haus")

    assert haus["vertraege"]["summe_monat_cent"] == 0
    assert haus["vertraege"]["eintraege"] == []


def test_rundung_erst_am_ende():
    daten = leer()
    jetzt = datetime.now(UTC)

    for nummer in range(3):
        daten["inhalt"]["eintraege"].append(
            eintrag(
                {
                    "name": f"Vertrag {nummer}",
                    "gruppe": "vertrag",
                    "kosten": {
                        "betrag_cent": 1,
                        "rhythmus": "quartal",
                    },
                },
                jetzt,
            )
        )

    ausdruck = papier.erstellen(daten, "alles")

    assert ausdruck["vertraege"]["summe_monat_cent"] == 1


def test_ungueltiger_umfang():
    with pytest.raises(Fehler):
        papier.erstellen(leer(), "unbekannt")


def test_druckdaten_bleiben_unabhaengig():
    daten = leer()

    daten["inhalt"]["personen"] = [
        {
            "name": "Beispielperson",
            "beziehung": "Familie",
            "hilfe": "Heizung",
            "telefon": "",
        }
    ]

    ausdruck = papier.erstellen(daten, "haus")
    ausdruck["personen"][0]["name"] = "Geändert"

    assert daten["inhalt"]["personen"][0]["name"] == "Beispielperson"

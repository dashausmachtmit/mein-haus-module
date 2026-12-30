"""Test validation and damaged storage."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from custom_components.haus_macht_mit_module.mappe import Mappe
from custom_components.haus_macht_mit_module.mappe.speicher import (
    Beschaedigt,
    Fehler,
    Speicher,
    eintrag,
    iban,
    inhalt,
    leer,
    pruefe_speicher,
    risiko,
    textfeld,
)

GUT = [
    "Passwort im Tresor",
    "PIN liegt im Fach",
    "Token bei Mama",
    "Schlüssel am Haken",
    "Das Passwort ist im Ordner.",
    "Keller links",
    "+49 30 12345678",
    "0171-1234567",
    "004912345678901",
    "Musterweg 12",
    "Heizung",
    "Haus",
    "AB12cd34EF56",
    "SN-123456789",
    "123456789012",
    "DE89",
    "DE88 3704 0044 0532 0130 00",
    "Am Tor klingeln.",
    "Bitte öffne das Fenster.",
    "Die Tür bleibt zu.",
    "Konto für Strom",
    "Passwortmanager",
    "Familie",
    "Handbuch Seite 42",
    "Schrank 2",
    "Du findest den Schlüssel im Fach.",
    "Schlüssel für das Tor",
    "Wasser abstellen",
    "Heizungssteuerungsanlage",
    "12345 Beispielstadt",
    "Der Schlüssel hängt am Brett im Flur.",
    "Schlüssel: Schublade",
    "Schlüssel 12 am Brett",
    "Passwort: im Safe",
    "Passwort: Umschlag",
    "Das Passwort kennt nur Jonas.",
    "Das Passwort ist im Passwortmanager unter Router.",
    "PIN steht im versiegelten Umschlag.",
    "Kennwort: siehe Ordner Haus, Register 3",
    "Den Code für die Garage hat Frau Vogt.",
]

SCHLECHT = [
    "Das WLAN-Passwort lautet Sommer2026",
    "Router-Passwort: sonnenblume",
    "Code für die Garage: 4711",
    "Hauptpasswort = Hund!Katze",
    "Passwort: x",
    "PIN 1234",
    "pin: 0000",
    "TOKEN=ABC",
    "Kennwort: abc",
    "password x",
    "API-Key: abc",
    "Secret=ABC",
    "Zugangscode 9876",
    "DE89 3704 0044 0532 0130 00",
    "GB82 WEST 1234 5698 7654 32",
    "AT61 1904 3002 3457 3201",
    "PIN lautet 1234",
    "Passphrase: abc",
    "Bearer a1b2c3d4e5f6",
    "TAN 111111",
    "WLAN-Schlüssel: abc",
    "Token abc",
    "-----BEGIN PRIVATE KEY-----",
    "ghp_" + "a1B2" * 9,
]


@pytest.mark.parametrize("wert", GUT)
def test_normale_texte(wert):
    assert risiko(wert) is None
    assert textfeld(wert, "Hinweis", 500) == wert


@pytest.mark.parametrize("wert", SCHLECHT)
@pytest.mark.parametrize("bestaetigt", [False, True])
def test_geheimnisse_bleiben_gesperrt(wert, bestaetigt, caplog):
    with pytest.raises(Fehler) as fehler:
        textfeld(wert, "Hinweis", 500, bestaetigt=bestaetigt)

    assert fehler.value.code == "invalid_config"
    assert "Hinweis" in str(fehler.value)
    assert wert not in str(fehler.value)
    assert wert not in caplog.text


def test_seriennummer_bestaetigen():
    nummer = "AB12CD34EF56GH78IJ90KL12"

    assert risiko(nummer) == "serie"

    with pytest.raises(Fehler):
        textfeld(nummer, "Seriennummer", 100)

    assert textfeld(
        nummer,
        "Seriennummer",
        100,
        bestaetigt=True,
    ) == nummer


def test_iban_pruefsumme():
    assert iban("DE89370400440532013000")
    assert iban("DE89 3704 0044 0532 0130 00")
    assert iban("GB82 WEST 1234 5698 7654 32")
    assert not iban("DE88370400440532013000")
    assert not iban("DE89")
    assert not iban("1234567890123456789012")


def test_keine_passwortfelder():
    jetzt = datetime.now(UTC)

    with pytest.raises(Fehler):
        eintrag(
            {
                "gruppe": "haus",
                "name": "Lampe",
                "passwort": "Beispiel",
            },
            jetzt,
        )

    with pytest.raises(Fehler):
        eintrag(
            {
                "gruppe": "haus",
                "name": "Lampe",
                "zugang": {"art": "manager", "pin": "1234"},
            },
            jetzt,
        )


@pytest.mark.parametrize(
    ("feld", "wert"),
    [
        ("eintraege", [{"gruppe": "haus", "name": "A"}] * 301),
        ("personen", [{"name": "A"}] * 13),
        ("erste_schritte", ["A"] * 21),
        ("nachricht", "a" * 2001),
        ("passwort_ort", "a" * 501),
    ],
)
def test_grenzen(feld, wert):
    dokument = leer()["inhalt"]
    dokument[feld] = wert

    with pytest.raises(Fehler):
        inhalt(dokument, leer()["inhalt"], datetime.now(UTC))


def test_vertraulichkeit_standard():
    jetzt = datetime.now(UTC)

    for gruppe in ("haus", "technik", "dienst", "vertrag"):
        wert = eintrag({"gruppe": gruppe, "name": "Beispiel"}, jetzt)
        assert wert["vertraulich"] is (gruppe != "haus")


@pytest.mark.asyncio
async def test_beschaedigte_datei_bleibt_erhalten(hass, tmp_path, monkeypatch):
    pfad = tmp_path / "mappe"
    original = b'{"version":1,"data":'
    pfad.write_bytes(original)

    speicher = Speicher(hass, "kaputt")

    monkeypatch.setattr(
        type(speicher.store),
        "path",
        property(lambda _self: str(pfad)),
    )

    laden = AsyncMock()
    speichern = AsyncMock()

    monkeypatch.setattr(speicher.store, "async_load", laden)
    monkeypatch.setattr(speicher.store, "async_save", speichern)

    with pytest.raises(Beschaedigt):
        await speicher.async_laden()

    with pytest.raises(Beschaedigt):
        await speicher.async_speichern(leer())

    assert pfad.read_bytes() == original
    laden.assert_not_awaited()
    speichern.assert_not_awaited()


@pytest.mark.asyncio
async def test_beschaedigter_inhalt(hass, tmp_path, monkeypatch):
    speicher = Speicher(hass, "inhalt")
    pfad = tmp_path / "mappe"

    original = json.dumps(
        {
            "version": 1,
            "minor_version": 1,
            "key": speicher.schluessel,
            "data": {"revision": 1},
        }
    ).encode()

    pfad.write_bytes(original)

    monkeypatch.setattr(
        type(speicher.store),
        "path",
        property(lambda _self: str(pfad)),
    )

    with pytest.raises(Beschaedigt):
        await speicher.async_laden()

    assert Path(pfad).read_bytes() == original


@pytest.mark.asyncio
async def test_entfernen_auf_frischer_instanz(hass, haus, speicher, mappe):
    assert speicher

    frisch = Mappe(hass, "testmappe", haus)
    await frisch.async_entfernen()

    assert not speicher


@pytest.mark.asyncio
async def test_echter_store_entfernen(hass, haus, monkeypatch):
    frisch = Mappe(hass, "frisch", haus)
    entfernen = AsyncMock()

    monkeypatch.setattr(frisch._speicher.store, "async_remove", entfernen)

    await frisch.async_entfernen()

    entfernen.assert_awaited_once()


@pytest.mark.asyncio
async def test_gespeicherte_struktur(mappe):
    pruefe_speicher(mappe._daten)


@pytest.mark.asyncio
async def test_fehler_veraendert_nichts(mappe, revision):
    vorher = revision()

    with pytest.raises(Fehler):
        await mappe.async_befehl(
            "besitzer",
            "eintrag",
            {
                "aktion": "anlegen",
                "revision": vorher,
                "eintrag": {
                    "gruppe": "haus",
                    "name": "Passwort: x",
                },
            },
        )

    assert revision() == vorher


def test_gespeichertes_wird_nicht_erneut_geprueft():
    """Stricter rules of a later version must not lock the handbook."""
    assert textfeld("Passwort: x", "Ort", 50, bestaetigt=None) == "Passwort: x"

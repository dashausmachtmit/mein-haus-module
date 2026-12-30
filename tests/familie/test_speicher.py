"""Test storage validation, removal and revision conflicts."""

from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from custom_components.haus_macht_mit_module.familie import Familie
from custom_components.haus_macht_mit_module.familie.speicher import (
    FamilienSpeicher,
    Konflikt,
    SpeicherBeschaedigt,
    Ungueltig,
    einstellungen_pruefen,
    standard,
)

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(
    "roh",
    [
        b"{",
        b"null",
        b"[]",
        b'{"version":1,"data":null}',
        b'{"version":1,"version":2}',
        b"\xff\xfe",
    ],
)
async def test_beschaedigte_rohdaten_bleiben(
    hass,
    tmp_path,
    monkeypatch,
    roh,
):
    speicher = FamilienSpeicher(hass, "kaputt")
    pfad = tmp_path / "speicher"
    pfad.write_bytes(roh)
    speicher.pfad = pfad

    laden = AsyncMock()
    speichern = AsyncMock()
    monkeypatch.setattr(speicher.store, "async_load", laden)
    monkeypatch.setattr(speicher.store, "async_save", speichern)

    with pytest.raises(SpeicherBeschaedigt):
        await speicher.async_laden()

    assert pfad.read_bytes() == roh
    laden.assert_not_awaited()
    speichern.assert_not_awaited()

    with pytest.raises(SpeicherBeschaedigt):
        async with speicher.sperre:
            await speicher.async_schreiben(standard())

    assert pfad.read_bytes() == roh


async def test_beschaedigter_inhalt(hass, tmp_path, monkeypatch):
    speicher = FamilienSpeicher(hass, "inhalt")
    daten = standard()
    daten["revision"] = -1
    roh = json.dumps(
        {
            "key": speicher.schluessel,
            "version": 1,
            "minor_version": 1,
            "data": daten,
        }
    ).encode()

    speicher.pfad = tmp_path / "inhalt"
    speicher.pfad.write_bytes(roh)

    laden = AsyncMock()
    monkeypatch.setattr(speicher.store, "async_load", laden)

    with pytest.raises(SpeicherBeschaedigt):
        await speicher.async_laden()

    laden.assert_not_awaited()
    assert speicher.pfad.read_bytes() == roh


async def test_entfernen_auf_frischer_instanz(hass, haus, monkeypatch):
    modul = Familie(hass, "frisch", haus)
    entfernen = AsyncMock()
    laden = AsyncMock()

    monkeypatch.setattr(modul.speicher.store, "async_remove", entfernen)
    monkeypatch.setattr(modul.speicher.store, "async_load", laden)

    await modul.async_entfernen()

    entfernen.assert_awaited_once()
    laden.assert_not_awaited()
    assert not modul.speicher.geladen


async def test_revision_verhindert_ueberschreiben(
    familie,
    konto,
    einstellungen,
):
    user = konto()
    erste = deepcopy(einstellungen)
    zweite = deepcopy(einstellungen)
    erste["kalender"][0]["name"] = "Erste Änderung"
    zweite["kalender"][0]["name"] = "Zweite Änderung"

    ergebnisse = await asyncio.gather(
        familie.async_speichern(user, 0, erste),
        familie.async_speichern(user, 0, zweite),
        return_exceptions=True,
    )

    assert sum(isinstance(e, Konflikt) for e in ergebnisse) == 1
    assert familie.revision == 1
    familie.speicher.store.async_save.assert_awaited_once()


async def test_fehlgeschlagenes_speichern_bleibt_unveraendert(
    familie,
    konto,
    einstellungen,
):
    vorher = familie.einstellungen
    einstellungen["kalender"][0]["name"] = "Neu"
    familie.speicher.store.async_save.side_effect = OSError("test")

    from custom_components.haus_macht_mit_module.familie.speicher import (
        FamilienFehler,
    )

    with pytest.raises(FamilienFehler):
        await familie.async_speichern(konto(), 0, einstellungen)

    assert familie.einstellungen == vorher
    assert familie.revision == 0


@pytest.mark.parametrize(
    ("feld", "wert"),
    [
        ("entity_id", "sensor.falsch"),
        ("name", ""),
        ("farbe", "unbekannt"),
        ("sichtbar", ["verwaltung"]),
        ("sichtbar", ["kind", "kind"]),
    ],
)
async def test_ungueltiger_kalender(einstellungen, feld, wert):
    einstellungen["kalender"][0][feld] = wert

    with pytest.raises(Ungueltig):
        einstellungen_pruefen(einstellungen)


async def test_doppelte_kalender(einstellungen):
    einstellungen["kalender"].append(
        deepcopy(einstellungen["kalender"][0])
    )

    with pytest.raises(Ungueltig):
        einstellungen_pruefen(einstellungen)


async def test_hoechstens_20_kalender(einstellungen):
    vorlage = einstellungen["kalender"][0]
    einstellungen["kalender"] = [
        {**vorlage, "entity_id": f"calendar.kalender_{index}"}
        for index in range(21)
    ]

    with pytest.raises(Ungueltig):
        einstellungen_pruefen(einstellungen)


async def test_keine_revision_durch_einkauf(familie, konto):
    await familie.async_einkauf_tun(
        konto(),
        "hinzufuegen",
        name="Brot",
    )
    assert familie.revision == 0

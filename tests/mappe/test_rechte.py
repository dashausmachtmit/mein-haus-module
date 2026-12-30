"""Test role boundaries and non-disclosure."""

from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from custom_components.haus_macht_mit_module.mappe import FELDER
from custom_components.haus_macht_mit_module.mappe import schnittstelle as ws
from custom_components.haus_macht_mit_module.mappe.speicher import Fehler

GEHEIM = (
    "Vertraulicher Beispielserver",
    "Privater Beispielraum",
    "Vertraulicher Beispielordner",
    "Vertrauliche Beispielnachricht",
)

BESITZER = {
    "speichern",
    "eintrag",
    "vorschlaege",
    "vorschlag_antwort",
    "luecken",
    "anfrage_antwort",
    "durchgesehen",
    "verlauf",
}


def ohne_geheimnisse(wert):
    roh = json.dumps(wert, ensure_ascii=False)

    for geheim in GEHEIM:
        assert geheim not in roh


@pytest.mark.asyncio
@pytest.mark.parametrize("rolle", ["kind", "tablet", "gesperrt"])
@pytest.mark.parametrize("befehl", sorted(FELDER))
async def test_gesperrte_rollen(mappe, rolle, befehl):
    with pytest.raises(Fehler) as fehler:
        await mappe.async_befehl(rolle, befehl, {})

    assert fehler.value.code == "unauthorized"
    ohne_geheimnisse(str(fehler.value))


@pytest.mark.asyncio
@pytest.mark.parametrize("rolle", ["erwachsen", "verwaltung", "weitere"])
@pytest.mark.parametrize("befehl", sorted(BESITZER))
async def test_besitzerbefehle(mappe, rolle, befehl):
    with pytest.raises(Fehler) as fehler:
        await mappe.async_befehl(rolle, befehl, {})

    assert fehler.value.code == "unauthorized"
    ohne_geheimnisse(str(fehler.value))


@pytest.mark.asyncio
@pytest.mark.parametrize("rolle", ["verwaltung", "erwachsen", "weitere"])
async def test_oeffentliche_ansicht(mappe, rolle):
    ansicht = await mappe.async_befehl(rolle, "ansehen", {})

    ohne_geheimnisse(ansicht)

    assert ansicht["vertraulicher_teil"] is True
    assert ansicht["vollzugriff"] is False
    assert ansicht["inhalt"]["erste_schritte"] == ["Nimm dir Zeit."]
    assert len(ansicht["inhalt"]["personen"]) == 1
    assert len(ansicht["inhalt"]["eintraege"]) == 1
    assert "passwort_ort" not in ansicht["inhalt"]
    assert "vertrauen" not in ansicht
    assert "verlauf" not in ansicht

    ausdruck = await mappe.async_befehl(
        rolle,
        "papier",
        {"umfang": "haus"},
    )

    ohne_geheimnisse(ausdruck)

    with pytest.raises(Fehler) as fehler:
        await mappe.async_befehl(rolle, "papier", {"umfang": "alles"})

    assert fehler.value.code == "unauthorized"
    ohne_geheimnisse(str(fehler.value))

    assert await mappe.async_befehl(rolle, "abo", {}) == {}


@pytest.mark.asyncio
async def test_besitzer_sieht_alle_inhalte(mappe):
    ansicht = await mappe.async_befehl("besitzer", "ansehen", {})

    assert ansicht["vollzugriff"] is True
    assert ansicht["darf_aendern"] is True
    assert len(ansicht["inhalt"]["eintraege"]) == 2

    for geheim in GEHEIM:
        assert geheim in json.dumps(ansicht, ensure_ascii=False)

    verlauf = await mappe.async_befehl("besitzer", "verlauf", {})
    ohne_geheimnisse(verlauf)


@pytest.mark.asyncio
async def test_beschreiben(mappe, haus):
    eigentuemer = mappe.beschreiben(haus.rollen["besitzer"])
    andere = mappe.beschreiben(haus.rollen["verwaltung"])
    kind = mappe.beschreiben(haus.rollen["kind"])

    assert eigentuemer["darf_aendern"]
    assert "offene_luecken" in eigentuemer
    assert "offene_luecken" not in andere
    assert not andere["darf_aendern"]
    assert not kind["darf_ansehen"]

    ohne_geheimnisse(eigentuemer)
    ohne_geheimnisse(andere)
    ohne_geheimnisse(kind)


@pytest.mark.asyncio
async def test_vertrauliche_probe_verraet_keine_existenz(mappe, revision):
    verborgen = mappe._daten["inhalt"]["eintraege"][1]["id"]
    meldungen = []

    for ident in (verborgen, "f" * 32):
        with pytest.raises(Fehler) as fehler:
            await mappe.async_befehl(
                "erwachsen",
                "probe",
                {
                    "revision": revision(),
                    "id": ident,
                    "ergebnis": "klappt",
                },
            )

        meldungen.append((fehler.value.code, str(fehler.value)))

    assert meldungen[0] == meldungen[1]
    ohne_geheimnisse(meldungen)


@pytest.mark.asyncio
async def test_rechte_werden_neu_geprueft(mappe, haus):
    await mappe.async_befehl("erwachsen", "ansehen", {})

    haus.rollen["erwachsen"].rolle = "kind"

    with pytest.raises(Fehler) as fehler:
        await mappe.async_befehl("erwachsen", "ansehen", {})

    assert fehler.value.code == "unauthorized"


@pytest.mark.asyncio
async def test_deaktiviertes_konto(mappe, haus):
    haus.konten["besitzer"].is_active = False

    with pytest.raises(Fehler) as fehler:
        await mappe.async_befehl("besitzer", "verlauf", {})

    assert fehler.value.code == "unauthorized"


@pytest.mark.asyncio
async def test_besitzerwechsel(mappe, revision):
    await mappe.async_befehl(
        "besitzer",
        "speichern",
        {"revision": revision(), "besitzer": "verwaltung"},
    )

    alt = await mappe.async_befehl("besitzer", "ansehen", {})
    neu = await mappe.async_befehl("verwaltung", "ansehen", {})

    assert not alt["vollzugriff"]
    assert neu["vollzugriff"]
    assert neu["vertrauen"] == []

    ohne_geheimnisse(alt)

    verlauf = await mappe.async_befehl("verwaltung", "verlauf", {})
    assert verlauf["verlauf"][-1]["was"] == "besitzer_gewechselt"


@pytest.mark.asyncio
@pytest.mark.parametrize("entfernt", [True, False])
async def test_verwaiste_mappe(mappe, haus, revision, entfernt):
    with pytest.raises(Fehler):
        await mappe.async_befehl(
            "verwaltung",
            "speichern",
            {"revision": revision(), "uebernehmen": True},
        )

    if entfernt:
        del haus.konten["besitzer"]
    else:
        haus.konten["besitzer"].is_active = False

    await mappe.async_befehl(
        "verwaltung",
        "speichern",
        {"revision": revision(), "uebernehmen": True},
    )

    ansicht = await mappe.async_befehl("verwaltung", "ansehen", {})

    assert ansicht["vollzugriff"]
    assert ansicht["vertrauen"] == []
    assert len(ansicht["inhalt"]["eintraege"]) == 2

    verlauf = await mappe.async_befehl("verwaltung", "verlauf", {})
    assert verlauf["verlauf"][-1]["was"] == "uebernommen"


@pytest.mark.asyncio
async def test_parallele_aenderung(mappe, revision):
    vorher = revision()

    async def anlegen(name):
        return await mappe.async_befehl(
            "besitzer",
            "eintrag",
            {
                "revision": vorher,
                "aktion": "anlegen",
                "eintrag": {"gruppe": "haus", "name": name},
            },
        )

    resultate = await asyncio.gather(
        anlegen("Lampe A"),
        anlegen("Lampe B"),
        return_exceptions=True,
    )

    assert sum(isinstance(r, dict) for r in resultate) == 1

    fehler = next(r for r in resultate if isinstance(r, Fehler))

    assert fehler.code == "conflict"
    assert revision() == vorher + 1


@pytest.mark.asyncio
async def test_antwort_ist_eine_kopie(mappe):
    ansicht = await mappe.async_befehl("besitzer", "ansehen", {})
    vorher = deepcopy(mappe._daten)

    ansicht["inhalt"]["eintraege"].clear()
    ansicht["inhalt"]["personen"].clear()
    ansicht["vertrauen"].clear()

    assert mappe._daten == vorher


@pytest.mark.asyncio
async def test_websocket_registrierung(hass, mappe, monkeypatch):
    registrieren = Mock()

    monkeypatch.setattr(
        ws.websocket_api,
        "async_register_command",
        registrieren,
    )

    ws.registrieren(hass, mappe)
    ws.registrieren(hass, mappe)

    assert registrieren.call_count == len(FELDER)

    ws.abmelden(hass, mappe.eintrag_id)

    verbindung = SimpleNamespace(
        user=SimpleNamespace(id="besitzer", is_active=True),
        send_error=Mock(),
        send_result=Mock(),
    )

    await ws._ausfuehren(
        hass,
        verbindung,
        {
            "id": 1,
            "type": f"{ws.PRAEFIX}ansehen",
            "eintrag_id": mappe.eintrag_id,
        },
    )

    assert verbindung.send_error.call_args.args[1] == "not_found"


@pytest.mark.asyncio
async def test_abo_enthaelt_keine_inhalte(hass, haus, mappe, revision):
    hass.data[ws.DATEN] = {mappe.eintrag_id: mappe}

    verbindung = SimpleNamespace(
        user=haus.konten["erwachsen"],
        subscriptions={},
        send_event=Mock(),
        send_result=Mock(),
        send_error=Mock(),
    )

    await ws._ausfuehren(
        hass,
        verbindung,
        {
            "id": 15,
            "type": f"{ws.PRAEFIX}abo",
            "eintrag_id": mappe.eintrag_id,
        },
    )

    await mappe.async_befehl(
        "besitzer",
        "durchgesehen",
        {"revision": revision()},
    )

    verbindung.send_event.assert_called_once_with(15, {"art": "geaendert"})

    haus.rollen["erwachsen"].rolle = "kind"

    await mappe.async_befehl(
        "besitzer",
        "durchgesehen",
        {"revision": revision()},
    )

    assert verbindung.send_event.call_count == 1

    verbindung.subscriptions[15]()

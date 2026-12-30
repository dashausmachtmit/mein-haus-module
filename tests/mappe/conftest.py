"""Provide isolated handbook fixtures."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from custom_components.haus_macht_mit_module.mappe import Mappe, vorschlaege
from custom_components.haus_macht_mit_module.mappe.speicher import Speicher, leer


@dataclass
class Rechte:
    """Represent live application roles."""

    user_id: str
    rolle: str
    aktiv: bool = True

    @property
    def verwaltung(self) -> bool:
        return self.rolle == "verwaltung"


class Uhr:
    """Control UTC without real waiting."""

    def __init__(self) -> None:
        self.jetzt = datetime(2026, 1, 10, 12, tzinfo=UTC)

    def utcnow(self) -> datetime:
        return self.jetzt

    def weiter(self, **werte) -> None:
        self.jetzt += timedelta(**werte)


class TestHaus:
    """Resolve permissions from mutable test accounts."""

    __test__ = False

    def __init__(self) -> None:
        self.rollen = {
            "besitzer": Rechte("besitzer", "verwaltung"),
            "verwaltung": Rechte("verwaltung", "verwaltung"),
            "erwachsen": Rechte("erwachsen", "erwachsen"),
            "weitere": Rechte("weitere", "erwachsen"),
            "kind": Rechte("kind", "kind"),
            "tablet": Rechte("tablet", "tablet"),
            "gesperrt": Rechte("gesperrt", "gesperrt"),
        }

        self.konten = {
            uid: SimpleNamespace(id=uid, is_active=True)
            for uid in self.rollen
        }

    def rechte(self, user) -> Rechte:
        return self.rollen[user.id]


@pytest.fixture
def uhr(monkeypatch):
    uhr = Uhr()

    monkeypatch.setattr(
        "custom_components.haus_macht_mit_module.mappe.dt_util.utcnow",
        uhr.utcnow,
    )

    return uhr


@pytest.fixture
def haus(hass, monkeypatch):
    haus = TestHaus()

    monkeypatch.setattr(
        hass.auth,
        "async_get_user",
        AsyncMock(side_effect=lambda uid: haus.konten.get(uid)),
    )

    monkeypatch.setattr(vorschlaege, "bestand", lambda _hass: [])
    monkeypatch.setattr(vorschlaege, "sammeln", AsyncMock(return_value=[]))

    return haus


@pytest.fixture
def speicher(monkeypatch):
    daten = {}

    async def laden(self):
        self.geladen = True
        return deepcopy(daten.get(self.schluessel, leer()))

    async def speichern(self, wert):
        daten[self.schluessel] = deepcopy(wert)

    async def entfernen(self):
        daten.pop(self.schluessel, None)

    monkeypatch.setattr(Speicher, "async_laden", laden)
    monkeypatch.setattr(Speicher, "async_speichern", speichern)
    monkeypatch.setattr(Speicher, "async_entfernen", entfernen)

    return daten


@pytest.fixture
def dokument():
    daten = leer()["inhalt"]

    daten.update(
        {
            "eintraege": [
                {
                    "gruppe": "haus",
                    "name": "Flurlicht",
                    "von_hand": "Drücke den Schalter.",
                },
                {
                    "gruppe": "technik",
                    "name": "Vertraulicher Beispielserver",
                    "ort": "Privater Beispielraum",
                    "von_hand": "Öffne das Handbuch.",
                    "zugang": {
                        "art": "manager",
                        "hinweis": "Technikordner",
                    },
                },
            ],
            "personen": [
                {
                    "name": "Beispielperson",
                    "beziehung": "Familie",
                    "hilfe": "Kann die Heizung erklären.",
                }
            ],
            "erste_schritte": ["Nimm dir Zeit."],
            "passwort_ort": "Vertraulicher Beispielordner",
            "papier_ort": "Papierfach",
            "nachricht": "Vertrauliche Beispielnachricht",
        }
    )

    return daten


@pytest_asyncio.fixture
async def mappe(hass, haus, uhr, speicher, dokument):
    modul = Mappe(hass, "testmappe", haus)

    await modul.async_laden()

    await modul.async_befehl(
        "besitzer",
        "speichern",
        {
            "revision": 0,
            "inhalt": dokument,
            "vertrauen": ["erwachsen"],
        },
    )

    yield modul

    await modul.async_beenden()


@pytest.fixture
def revision(mappe):
    def lesen():
        return mappe._daten["revision"]

    return lesen

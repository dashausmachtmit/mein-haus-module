"""Provide isolated family test fixtures."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.components.calendar import CalendarEntityFeature
from homeassistant.components.todo import TodoListEntityFeature

from custom_components.haus_macht_mit_module.familie import Familie
from custom_components.haus_macht_mit_module.familie.speicher import standard


@dataclass
class FakeRechte:
    rolle: str
    raeume: frozenset[str] = field(default_factory=frozenset)

    @property
    def aktiv(self):
        return self.rolle != "gesperrt"

    @property
    def verwaltung(self):
        return self.rolle == "verwaltung"


class FakePermissions:
    def __init__(self):
        self.lesen = {"calendar.familie", "calendar.muell", "todo.einkauf"}
        self.steuern = set(self.lesen)

    def check_entity(self, entity_id, policy):
        if policy == POLICY_READ:
            return entity_id in self.lesen
        if policy == POLICY_CONTROL:
            return entity_id in self.steuern
        return False


class FakeHaus:
    def __init__(self):
        self.rollen = {}

    def rechte(self, user):
        return FakeRechte(self.rollen.get(user.id, "gesperrt"))


class FakeVerbindung:
    def __init__(self, user):
        self.user = user
        self.subscriptions = {}
        self.ergebnisse = []
        self.fehler = []
        self.nachrichten = []

    def send_result(self, nachricht_id, ergebnis=None):
        self.ergebnisse.append((nachricht_id, ergebnis))

    def send_error(self, nachricht_id, code, meldung):
        self.fehler.append((nachricht_id, code, meldung))

    def send_message(self, nachricht):
        self.nachrichten.append(nachricht)

    def trennen(self):
        for abmelden in tuple(self.subscriptions.values()):
            abmelden()
        self.subscriptions.clear()


@pytest.fixture
def haus():
    return FakeHaus()


@pytest.fixture
def konto(haus):
    def bauen(rolle="verwaltung"):
        user = SimpleNamespace(
            id=f"test_{rolle}",
            name="Testkonto",
            is_active=True,
            permissions=FakePermissions(),
        )
        haus.rollen[user.id] = rolle
        return user

    return bauen


@pytest.fixture
def verbindung():
    return FakeVerbindung


@pytest.fixture
def einstellungen():
    daten = standard()["einstellungen"]
    daten["kalender"] = [
        {
            "entity_id": "calendar.familie",
            "name": "Familie",
            "farbe": "blau",
            "sichtbar": ["kind", "tablet"],
        }
    ]
    daten["muell"]["sichtbar"] = ["kind", "tablet"]
    daten["einkauf"]["sichtbar"] = ["kind", "tablet"]
    return daten


@pytest.fixture
def dienst(hass, monkeypatch):
    aufruf = AsyncMock()
    monkeypatch.setattr(
        type(hass.services),
        "async_call",
        lambda _dienste, *args, **daten: aufruf(*args, **daten),
    )
    return aufruf


@pytest_asyncio.fixture
async def familie(hass, haus, einstellungen, monkeypatch):
    await hass.config.async_set_time_zone("Europe/Berlin")

    modul = Familie(hass, "test_familie", haus)

    daten = standard()
    daten["einstellungen"] = deepcopy(einstellungen)

    # Entities use slots, so replace the whole store.
    modul.speicher.store = SimpleNamespace(
        async_load=AsyncMock(return_value=daten),
        async_save=AsyncMock(),
        async_remove=AsyncMock(),
    )

    hass.states.async_set(
        "calendar.familie",
        "off",
        {
            "supported_features": int(CalendarEntityFeature.CREATE_EVENT),
        },
    )
    hass.states.async_set(
        "todo.einkauf",
        "0",
        {
            "supported_features": int(
                TodoListEntityFeature.CREATE_TODO_ITEM
                | TodoListEntityFeature.UPDATE_TODO_ITEM
                | TodoListEntityFeature.DELETE_TODO_ITEM
            ),
        },
    )

    await modul.async_laden()
    yield modul
    await modul.async_beenden()

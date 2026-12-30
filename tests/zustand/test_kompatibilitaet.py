"""Check installed public helpers and snapshot scheduling."""

import asyncio
import inspect
from importlib import import_module
from importlib.metadata import version
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry

from custom_components.haus_macht_mit_module.mappe.vorschlaege import sammeln
from custom_components.haus_macht_mit_module.zustand import (
    VERWEIS_MODULE,
    Hauszustand,
    _hilfen_laden,
)


def test_installierte_hilfsfunktionen():
    print(f"Home Assistant {version('homeassistant')}")

    kandidaten = {
        "homeassistant.components.automation": (
            "entities_in_automation",
            "automations_with_entity",
        ),
        "homeassistant.components.script": (
            "entities_in_script",
            "scripts_with_entity",
        ),
        "homeassistant.components.homeassistant.scene": (
            "entities_in_scene",
            "scenes_with_entity",
        ),
    }

    for pfad, namen in kandidaten.items():
        try:
            modul = import_module(pfad)
        except ImportError:
            print(f"{pfad} nicht installiert")
            continue

        for name in namen:
            funktion = getattr(modul, name, None)
            if not callable(funktion):
                print(f"{pfad}.{name} fehlt")
                continue
            datei = inspect.getsourcefile(funktion)
            zeile = inspect.getsourcelines(funktion)[1]
            print(f"{pfad}.{name} {datei}:{zeile}")
            print(inspect.signature(funktion))

    hilfen = _hilfen_laden()
    for domain, (pfad, name) in VERWEIS_MODULE.items():
        try:
            import_module(pfad)
        except ImportError:
            continue
        assert domain in hilfen, f"Öffentliche Funktion fehlt: {pfad}.{name}"
        inspect.signature(hilfen[domain]).bind(object(), f"{domain}.test")


@pytest.mark.asyncio
async def test_schnappschuss_gibt_event_loop_frei(hass, monkeypatch):
    haus = SimpleNamespace(ort=Mock(return_value={}))
    modul = Hauszustand(hass, "lasttest", haus)
    modul._start = dt_util.utcnow()

    for i in range(3000):
        hass.states.async_set(
            f"sensor.messung_{i}",
            "20",
            {"device_class": "temperature"},
        )

    await hass.async_block_till_done()

    original = asyncio.sleep
    pausen = []

    async def pause(dauer):
        pausen.append(dauer)
        await original(dauer)

    monkeypatch.setattr(
        "custom_components.haus_macht_mit_module.zustand.asyncio.sleep",
        pause,
    )

    schnappschuss = await modul._schnappschuss(dt_util.utcnow())
    assert len(schnappschuss.entitaeten) >= 3000
    assert pausen
    assert all(dauer == 0 for dauer in pausen)


@pytest.mark.asyncio
async def test_untergeraete_ohne_veraltete_abfrage(hass, caplog):
    """A child device hangs on its parent, without a deprecated lookup."""
    eintrag = MockConfigEntry(domain="test")
    eintrag.add_to_hass(hass)
    register = dr.async_get(hass)
    zentrale = register.async_get_or_create(
        config_entry_id=eintrag.entry_id,
        identifiers={("test", "zentrale")},
        name="Zentrale",
    )
    dose = register.async_get_or_create(
        config_entry_id=eintrag.entry_id,
        identifiers={("test", "dose")},
        name="Dose",
        via_device_id=zentrale.id,
    )
    kanal = register.async_get_or_create_child(
        config_entry_id=eintrag.entry_id,
        identifiers={("test", "kanal")},
        name="Kanal 1",
        parent_device_id=dose.id,
    )
    # The device in between has no entity of its own.
    for nummer, geraet in enumerate((zentrale, kanal)):
        er.async_get(hass).async_get_or_create(
            "switch", "test", str(nummer), device_id=geraet.id
        )

    modul = Hauszustand(
        hass, "untergeraet", SimpleNamespace(ort=Mock(return_value={}))
    )
    modul._start = dt_util.utcnow()
    schnappschuss = await modul._schnappschuss(dt_util.utcnow())

    assert schnappschuss.bruecken == {
        dose.id: zentrale.id,
        kanal.id: dose.id,
    }

    gefunden = await sammeln(hass)
    bruecken = [
        e["herkunft"] for e in gefunden if e["herkunft"]["art"] == "bruecke"
    ]
    assert len(bruecken) == 1
    assert "ChildDeviceEntry" not in caplog.text

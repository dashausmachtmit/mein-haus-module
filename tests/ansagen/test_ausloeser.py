"""Trigger lifecycle and restart tests."""

from copy import deepcopy
from datetime import datetime, timedelta
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import (
    async_fire_time_changed,
)

from custom_components.haus_macht_mit_module.ansagen.ausloeser import Ausloeser
from custom_components.haus_macht_mit_module.ansagen.speicher import AnsagenSpeicher


async def vorbereiten(hass, daten, ausloeser):
    daten = deepcopy(daten)
    daten["ansagen"][0]["ausloeser"] = ausloeser
    if ausloeser["art"] in {"rauch", "wasser"}:
        daten["ansagen"][0]["bausteine"] = []

    speicher = AnsagenSpeicher(hass, "trigger")
    await speicher.async_laden()
    await speicher.async_ersetzen(daten, speicher.revision)

    ausgabe = AsyncMock()
    motor = Ausloeser(hass, speicher, ausgabe)
    await motor.async_anmelden()
    return motor, speicher, ausgabe


async def test_fenster_nach_wartezeit(hass, hass_storage, daten):
    entity_id = "binary_sensor.fenster"
    hass.states.async_set(entity_id, "off")

    motor, _, ausgabe = await vorbereiten(
        hass,
        daten,
        {"art": "offen", "entity_id": entity_id, "minuten": 5},
    )

    try:
        hass.states.async_set(entity_id, "on")
        await hass.async_block_till_done()

        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=4))
        await hass.async_block_till_done()
        ausgabe.assert_not_awaited()

        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
        await hass.async_block_till_done()
        ausgabe.assert_awaited_once()
    finally:
        await motor.async_beenden()


async def test_fenster_rechtzeitig_geschlossen(hass, hass_storage, daten):
    entity_id = "binary_sensor.fenster"
    hass.states.async_set(entity_id, "off")

    motor, _, ausgabe = await vorbereiten(
        hass,
        daten,
        {"art": "offen", "entity_id": entity_id, "minuten": 5},
    )

    try:
        hass.states.async_set(entity_id, "on")
        await hass.async_block_till_done()
        hass.states.async_set(entity_id, "off")
        await hass.async_block_till_done()

        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
        await hass.async_block_till_done()
        ausgabe.assert_not_awaited()
    finally:
        await motor.async_beenden()


async def test_neustart_laufende_wartezeit(hass, hass_storage, daten):
    entity_id = "binary_sensor.fenster"
    hass.states.async_set(entity_id, "off")

    motor, speicher, ausgabe = await vorbereiten(
        hass,
        daten,
        {"art": "offen", "entity_id": entity_id, "minuten": 5},
    )

    hass.states.async_set(entity_id, "on")
    await hass.async_block_till_done()

    beginn = speicher.laufzeit["test"]["wartet_seit"]
    await motor.async_beenden()
    await speicher.async_beenden()

    neu = AnsagenSpeicher(hass, "trigger")
    await neu.async_laden()
    assert neu.laufzeit["test"]["wartet_seit"] == beginn

    motor = Ausloeser(hass, neu, ausgabe)
    await motor.async_anmelden()

    try:
        ausgabe.assert_not_awaited()

        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
        await hass.async_block_till_done()
        ausgabe.assert_awaited_once()

        await motor.async_anmelden()
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=12))
        await hass.async_block_till_done()
        ausgabe.assert_awaited_once()
    finally:
        await motor.async_beenden()


async def test_neustart_inzwischen_geschlossen(hass, hass_storage, daten):
    entity_id = "binary_sensor.fenster"
    hass.states.async_set(entity_id, "on")

    motor, speicher, ausgabe = await vorbereiten(
        hass,
        daten,
        {"art": "offen", "entity_id": entity_id, "minuten": 5},
    )

    await motor.async_beenden()
    hass.states.async_set(entity_id, "off")

    neu = AnsagenSpeicher(hass, "trigger")
    await neu.async_laden()
    motor = Ausloeser(hass, neu, ausgabe)
    await motor.async_anmelden()

    try:
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
        await hass.async_block_till_done()

        ausgabe.assert_not_awaited()
        assert "wartet_seit" not in neu.laufzeit["test"]
    finally:
        await motor.async_beenden()
        await speicher.async_beenden()


async def test_fertig_erst_nach_hoher_leistung(hass, hass_storage, daten):
    entity_id = "sensor.leistung"

    def leistung(wert):
        hass.states.async_set(
            entity_id, str(wert), {"unit_of_measurement": "W"}
        )

    leistung(2)
    motor, _, ausgabe = await vorbereiten(
        hass,
        daten,
        {
            "art": "fertig",
            "entity_id": entity_id,
            "minuten": 3,
            "watt": 10,
        },
    )

    try:
        leistung(1)
        await hass.async_block_till_done()
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=4))
        await hass.async_block_till_done()
        ausgabe.assert_not_awaited()

        leistung(800)
        await hass.async_block_till_done()
        leistung(3)
        await hass.async_block_till_done()
        leistung(30)
        await hass.async_block_till_done()

        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=4))
        await hass.async_block_till_done()
        ausgabe.assert_not_awaited()

        leistung(2)
        await hass.async_block_till_done()
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=5))
        await hass.async_block_till_done()
        ausgabe.assert_awaited_once()
    finally:
        await motor.async_beenden()


@pytest.mark.parametrize(
    ("art", "entity_id", "vorher", "nachher"),
    [
        ("kommt", "person.test", "not_home", "home"),
        ("geht", "person.test", "home", "not_home"),
        ("wasser", "binary_sensor.wasser", "off", "on"),
        ("rauch", "binary_sensor.rauch", "off", "on"),
        ("klingel", "binary_sensor.klingel", "off", "on"),
    ],
)
async def test_zustandswechsel(
    hass, hass_storage, daten, art, entity_id, vorher, nachher
):
    hass.states.async_set(entity_id, vorher)

    motor, _, ausgabe = await vorbereiten(
        hass, daten, {"art": art, "entity_id": entity_id}
    )

    try:
        hass.states.async_set(entity_id, nachher)
        await hass.async_block_till_done()
        ausgabe.assert_awaited_once()

        hass.states.async_set(entity_id, nachher, {"wert": 1})
        await hass.async_block_till_done()
        ausgabe.assert_awaited_once()

        await motor.async_beenden()

        hass.states.async_set(entity_id, vorher)
        hass.states.async_set(entity_id, nachher)
        await hass.async_block_till_done()
        ausgabe.assert_awaited_once()
    finally:
        await motor.async_beenden()


async def test_person_unknown_ist_keine_heimkehr(hass, hass_storage, daten):
    hass.states.async_set("person.test", "unknown")

    motor, _, ausgabe = await vorbereiten(
        hass, daten, {"art": "kommt", "entity_id": "person.test"}
    )

    try:
        hass.states.async_set("person.test", "home")
        await hass.async_block_till_done()
        ausgabe.assert_not_awaited()
    finally:
        await motor.async_beenden()


async def test_winterzeit_nur_einmal(hass, hass_storage, daten):
    await hass.config.async_set_time_zone("Europe/Berlin")

    motor, speicher, ausgabe = await vorbereiten(
        hass, daten, {"art": "uhrzeit", "zeit": "02:30"}
    )

    try:
        ansage = speicher.daten["ansagen"][0]
        zone = ZoneInfo("Europe/Berlin")

        for fold in (0, 1):
            zeit = datetime(2026, 10, 25, 2, 30, tzinfo=zone, fold=fold)
            await motor._kalenderereignis(
                ansage, zeit, motor._generation
            )

        ausgabe.assert_awaited_once()
    finally:
        await motor.async_beenden()

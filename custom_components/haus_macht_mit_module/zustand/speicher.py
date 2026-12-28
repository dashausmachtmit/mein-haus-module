"""Persistent storage and configuration validation."""

from __future__ import annotations

import asyncio
import json
import re
from copy import deepcopy
from datetime import time
from pathlib import Path
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.storage import Store

VERSION = 1

STANDARD = {
    "ausfall_minuten": 60,
    "batterie_grenze": 15,
    "batterie_abweichend": {},
    "batterietyp": {},
    "still_an": True,
    "sammelmeldung": {
        "an": True,
        "wochentag": 5,
        "zeit": "10:00",
    },
    "ausgenommen": {
        "device_id": [],
        "entity_id": [],
    },
}


class SpeicherFehler(Exception):
    """Indicate unreadable or damaged storage."""


class Konflikt(Exception):
    """Indicate a stale configuration revision."""


def _zahl(minimum: int, maximum: int):
    def pruefen(wert: Any) -> int:
        if type(wert) is not int or not minimum <= wert <= maximum:
            raise vol.Invalid("Die Zahl liegt außerhalb des erlaubten Bereichs.")
        return wert

    return pruefen


def _kennung(wert: Any) -> str:
    if not isinstance(wert, str) or not wert.strip() or len(wert) > 255:
        raise vol.Invalid("Die Kennung ist ungültig.")
    return wert


def _uhrzeit(wert: Any) -> str:
    if not isinstance(wert, str) or not re.fullmatch(r"\d{2}:\d{2}", wert):
        raise vol.Invalid("Gib die Uhrzeit als HH:MM ein.")
    try:
        time.fromisoformat(wert)
    except ValueError as err:
        raise vol.Invalid("Die Uhrzeit ist ungültig.") from err
    return wert


def _typ(wert: Any) -> str:
    if not isinstance(wert, str):
        raise vol.Invalid("Der Batterietyp muss Text sein.")
    wert = wert.strip()
    if not 1 <= len(wert) <= 30 or not wert.isprintable():
        raise vol.Invalid("Der Batterietyp darf höchstens 30 Zeichen haben.")
    return wert


def _ausnahmen(wert: dict) -> dict:
    if len(wert["device_id"]) + len(wert["entity_id"]) > 500:
        raise vol.Invalid("Du kannst höchstens 500 Ausnahmen eintragen.")
    return {
        schluessel: list(dict.fromkeys(liste))
        for schluessel, liste in wert.items()
    }


EINSTELLUNGEN = vol.Schema(
    {
        vol.Required("ausfall_minuten"): _zahl(10, 1440),
        vol.Required("batterie_grenze"): _zahl(5, 50),
        vol.Required("batterie_abweichend"): {_kennung: _zahl(5, 50)},
        vol.Required("batterietyp"): {_kennung: _typ},
        vol.Required("still_an"): bool,
        vol.Required("sammelmeldung"): {
            vol.Required("an"): bool,
            vol.Required("wochentag"): _zahl(0, 6),
            vol.Required("zeit"): _uhrzeit,
        },
        vol.Required("ausgenommen"): vol.All(
            {
                vol.Required("device_id"): [_kennung],
                vol.Required("entity_id"): [cv.entity_id],
            },
            _ausnahmen,
        ),
    },
    extra=vol.PREVENT_EXTRA,
)


def neuer_stand() -> dict:
    """Create independent initial data."""
    return {
        "revision": 0,
        "einstellungen": deepcopy(STANDARD),
        "befunde": {},
        "verlauf": [],
        "absicht": {},
        "gemeldet": [],
        "batterien": {},
        "abstaende": {},
        "letzte_sammlung": None,
    }


def _pruefe_stand(daten: Any) -> dict:
    from datetime import date, datetime
    from math import isfinite

    def zeit(wert: str) -> None:
        if datetime.fromisoformat(wert).tzinfo is None:
            raise ValueError("Missing timezone")

    if not isinstance(daten, dict) or set(daten) != set(neuer_stand()):
        raise ValueError("Invalid storage structure")

    if type(daten["revision"]) is not int or daten["revision"] < 0:
        raise ValueError("Invalid revision")

    EINSTELLUNGEN(daten["einstellungen"])

    for feld in ("befunde", "absicht", "batterien", "abstaende"):
        if not isinstance(daten[feld], dict):
            raise ValueError("Invalid mapping")

    for feld in ("verlauf", "gemeldet"):
        if not isinstance(daten[feld], list):
            raise ValueError("Invalid list")

    if len(daten["verlauf"]) > 200:
        raise ValueError("History too large")

    if not all(isinstance(wert, str) for wert in daten["gemeldet"]):
        raise ValueError("Invalid notification IDs")

    if daten["letzte_sammlung"] is not None:
        date.fromisoformat(daten["letzte_sammlung"])

    for kennung, bis in daten["absicht"].items():
        _kennung(kennung)
        if bis is not None:
            date.fromisoformat(bis)

    for kennung, werte in daten["batterien"].items():
        _kennung(kennung)
        if not isinstance(werte, list) or len(werte) > 120:
            raise ValueError("Invalid battery history")
        tage = set()
        for tag, wert in werte:
            date.fromisoformat(tag)
            if tag in tage or type(wert) not in (int, float):
                raise ValueError("Invalid battery sample")
            if not isfinite(wert) or not 0 <= wert <= 100:
                raise ValueError("Invalid battery level")
            tage.add(tag)

    for kennung, werte in daten["abstaende"].items():
        _kennung(kennung)
        if not isinstance(werte, list) or len(werte) > 30:
            raise ValueError("Invalid intervals")
        if not all(
            type(wert) in (int, float) and isfinite(wert) and wert > 0
            for wert in werte
        ):
            raise ValueError("Invalid interval")

    for befund in [*daten["befunde"].values(), *daten["verlauf"]]:
        if not isinstance(befund, dict):
            raise ValueError("Invalid finding")
        for feld in ("id", "art", "titel", "text", "tipp"):
            _kennung(befund[feld]) if feld == "id" else str(befund[feld])
            if not isinstance(befund[feld], str):
                raise ValueError("Invalid text")
        if type(befund["dringend"]) is not bool:
            raise ValueError("Invalid priority")
        if befund["raum"] is not None and not isinstance(befund["raum"], str):
            raise ValueError("Invalid room")
        for feld in ("folge", "entitaeten"):
            if not isinstance(befund[feld], list) or not all(
                isinstance(wert, str) for wert in befund[feld]
            ):
                raise ValueError("Invalid finding list")
        if befund["seit"] is not None:
            zeit(befund["seit"])
        if "erledigt_am" in befund:
            zeit(befund["erledigt_am"])

    for kennung, befund in daten["befunde"].items():
        if kennung != befund["id"]:
            raise ValueError("Invalid finding ID")

    for befund in daten["verlauf"]:
        zeit(befund["erledigt_am"])

    return daten


def _datei_pruefen(pfad: str, schluessel: str) -> bool:
    """Validate the envelope before Store can recover a broken file."""
    datei = Path(pfad)
    try:
        inhalt = datei.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False

    umschlag = json.loads(inhalt)
    if not isinstance(umschlag, dict):
        raise ValueError("Invalid storage envelope")
    if umschlag.get("key") != schluessel or umschlag.get("version") != VERSION:
        raise ValueError("Unexpected storage version")
    _pruefe_stand(umschlag["data"])
    return True


class Speicher:
    """Own one private store per config entry."""

    def __init__(self, hass: HomeAssistant, eintrag_id: str) -> None:
        self.hass = hass
        self.schluessel = f"haus_macht_mit.zustand.{eintrag_id}"
        self.store = Store[dict](
            hass,
            VERSION,
            self.schluessel,
            private=True,
            atomic_writes=True,
        )
        self.sperre = asyncio.Lock()
        self.geladen = False
        self.defekt = False

    async def async_laden(self) -> dict:
        async with self.sperre:
            try:
                vorhanden = await self.hass.async_add_executor_job(
                    _datei_pruefen,
                    self.store.path,
                    self.schluessel,
                )
                daten = await self.store.async_load()
                if daten is None:
                    if vorhanden:
                        raise SpeicherFehler("Der Hauszustand ist beschädigt.")
                    daten = neuer_stand()
                else:
                    await self.hass.async_add_executor_job(_pruefe_stand, daten)
            except Exception as err:
                self.defekt = True
                raise SpeicherFehler(
                    "Der Hauszustand konnte nicht gelesen werden."
                ) from err

            self.geladen = True
            return daten

    async def async_speichern(self, daten: dict) -> None:
        async with self.sperre:
            if self.defekt or not self.geladen:
                raise SpeicherFehler("Der Speicher ist gesperrt.")
            try:
                await self.store.async_save(daten)
            except Exception as err:
                raise SpeicherFehler(
                    "Der Hauszustand konnte nicht gespeichert werden."
                ) from err

    async def async_entfernen(self) -> None:
        async with self.sperre:
            await self.store.async_remove()
            self.geladen = False

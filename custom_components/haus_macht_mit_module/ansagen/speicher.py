"""Persistent announcement configuration."""

from __future__ import annotations

import asyncio
import json
import math
import re
from copy import deepcopy
from datetime import date
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

VERSION = 1
MAX_BYTES = 512 * 1024
MAX_ANSAGEN = 100
MAX_BAUSTEINE = 24
MAX_ZIELE = 32

ALARME = frozenset({"rauch", "wasser"})
WOCHENTAGE = list(range(7))

_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_ENTITAET = re.compile(r"[a-z_]+\.[a-z0-9_]+")
_UHRZEIT = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
_PLATZHALTER = re.compile(r"\{([a-z_]+)\}")

PLATZHALTER = frozenset({
    "uhrzeit",
    "datum",
    "wochentag",
    "raum",
    "geraet",
})


class AnsagenFehler(Exception):
    """Invalid or outdated announcement configuration."""


def _text(maximum: int):
    def pruefen(wert):
        if not isinstance(wert, str):
            raise vol.Invalid("Text erwartet")
        wert = wert.strip()
        if not wert or len(wert) > maximum:
            raise vol.Invalid("Ungültige Textlänge")
        if any(ord(zeichen) < 32 for zeichen in wert):
            raise vol.Invalid("Steuerzeichen sind nicht erlaubt")
        return wert

    return pruefen


def _muster(muster):
    def pruefen(wert):
        if not isinstance(wert, str) or not muster.fullmatch(wert):
            raise vol.Invalid("Ungültiges Format")
        return wert

    return pruefen


def _ganzzahl(minimum, maximum):
    def pruefen(wert):
        if type(wert) is not int or not minimum <= wert <= maximum:
            raise vol.Invalid("Ungültige Ganzzahl")
        return wert

    return pruefen


def _zahl(minimum, maximum):
    def pruefen(wert):
        if type(wert) not in (int, float):
            raise vol.Invalid("Zahl erwartet")
        if not minimum <= wert <= maximum or not math.isfinite(wert):
            raise vol.Invalid("Ungültiger Zahlenwert")
        return wert

    return pruefen


def _entitaet(*domaenen):
    def pruefen(wert):
        wert = _muster(_ENTITAET)(wert)
        if len(wert) > 255 or wert.split(".", 1)[0] not in domaenen:
            raise vol.Invalid("Unzulässige Entität")
        return wert

    return pruefen


def _liste(pruefung, maximum, minimum=1):
    def pruefen(wert):
        if not isinstance(wert, list) or not minimum <= len(wert) <= maximum:
            raise vol.Invalid("Ungültige Listenlänge")
        ergebnis = [pruefung(eintrag) for eintrag in wert]
        if len(set(ergebnis)) != len(ergebnis):
            raise vol.Invalid("Doppelte Einträge")
        return ergebnis

    return pruefen


def _satz(wert):
    wert = _text(500)(wert)
    if any(zeichen in wert for zeichen in ("<", ">", "{{", "}}", "{%", "{#")):
        raise vol.Invalid("Keine Vorlagen oder Auszeichnung erlaubt")

    for name in _PLATZHALTER.findall(wert):
        if name not in PLATZHALTER:
            raise vol.Invalid("Unbekannter Platzhalter")

    rest = _PLATZHALTER.sub("", wert)
    if "{" in rest or "}" in rest:
        raise vol.Invalid("Ungültiger Platzhalter")

    return wert


def _geburtstag(wert):
    wert = _text(10)(wert)
    if not re.fullmatch(r"\d{2}-\d{2}", wert):
        raise vol.Invalid("Monat und Tag als MM-TT erwartet")
    try:
        date.fromisoformat(f"2000-{wert}")
    except ValueError as fehler:
        raise vol.Invalid("Ungültiger Geburtstag") from fehler
    return wert


def _zeitstempel(wert):
    if not isinstance(wert, str):
        raise vol.Invalid("Zeitstempel erwartet")
    zeit = dt_util.parse_datetime(wert)
    if zeit is None or zeit.tzinfo is None:
        raise vol.Invalid("Zeitstempel mit Zeitzone erwartet")
    return dt_util.as_utc(zeit).isoformat()


def _typ(arten):
    def pruefen(wert):
        if not isinstance(wert, dict):
            raise vol.Invalid("Objekt erwartet")
        art = wert.get("art")
        if not isinstance(art, str) or art not in arten:
            raise vol.Invalid("Unbekannte Art")
        return vol.Schema(
            {vol.Required("art"): art, **arten[art]},
            extra=vol.PREVENT_EXTRA,
        )(wert)

    return pruefen


kennung = _muster(_ID)
uhrzeit = _muster(_UHRZEIT)
tage = _liste(_ganzzahl(0, 6), 7)

AUSLOESER = _typ({
    "uhrzeit": {
        vol.Required("zeit"): uhrzeit,
    },
    "sonnenaufgang": {
        vol.Optional("versatz", default=0): _ganzzahl(-360, 360),
    },
    "sonnenuntergang": {
        vol.Optional("versatz", default=0): _ganzzahl(-360, 360),
    },
    "kommt": {
        vol.Required("entity_id"): _entitaet("person"),
    },
    "geht": {
        vol.Required("entity_id"): _entitaet("person"),
    },
    "offen": {
        vol.Required("entity_id"): _entitaet("binary_sensor"),
        vol.Required("minuten"): _ganzzahl(1, 1440),
    },
    "fertig": {
        vol.Required("entity_id"): _entitaet("sensor"),
        vol.Required("minuten"): _ganzzahl(1, 1440),
        vol.Required("watt"): _zahl(0.01, 100000),
    },
    "wasser": {
        vol.Required("entity_id"): _entitaet("binary_sensor"),
    },
    "rauch": {
        vol.Required("entity_id"): _entitaet("binary_sensor"),
    },
    "klingel": {
        vol.Required("entity_id"): _entitaet(
            "binary_sensor", "event", "button", "input_button"
        ),
    },
    "knopf": {},
})

BAUSTEIN = _typ({
    "begruessung": {},
    "anwesende": {
        vol.Required("personen"): _liste(_entitaet("person"), 32),
    },
    "wetter": {
        vol.Required("entity_id"): _entitaet("weather"),
    },
    "termine": {
        vol.Required("kalender"): _liste(_entitaet("calendar"), 16),
    },
    "muell": {
        # Without a calendar the collections come from the family module.
        vol.Optional("entity_id"): _entitaet("calendar"),
        vol.Optional("morgen", default=True): bool,
    },
    "fenster": {
        vol.Required("sensoren"): _liste(_entitaet("binary_sensor"), 64),
    },
    "temperatur": {
        vol.Required("entity_id"): _entitaet("sensor"),
        vol.Optional("ort"): _text(60),
    },
    "geburtstage": {
        vol.Required("personen"): vol.All(
            [
                {
                    vol.Required("name"): _text(80),
                    vol.Required("datum"): _geburtstag,
                }
            ],
            vol.Length(min=1, max=100),
        ),
    },
    "satz": {
        vol.Required("text"): _satz,
    },
})

_ANSAGE = vol.Schema(
    {
        vol.Required("id"): kennung,
        vol.Required("name"): _text(100),
        vol.Optional("an", default=True): bool,
        vol.Required("ausloeser"): AUSLOESER,
        vol.Required("bausteine"): vol.All(
            [BAUSTEIN], vol.Length(max=MAX_BAUSTEINE)
        ),
        vol.Optional("raeume"): _liste(kennung, MAX_ZIELE),
        vol.Optional("lautsprecher"): _liste(
            _entitaet("media_player"), MAX_ZIELE
        ),
        vol.Optional("lautstaerke", default=0.4): _zahl(0.01, 1),
        vol.Optional("tage", default=lambda: WOCHENTAGE.copy()): tage,
        vol.Optional("ruhezeit_beachten", default=True): bool,
        vol.Optional("hoechstens_alle_minuten", default=0): _ganzzahl(
            0, 10080
        ),
        vol.Optional("erstellt"): _zeitstempel,
    },
    extra=vol.PREVENT_EXTRA,
)

_RUHE = vol.Schema(
    {
        vol.Required("raum_id"): kennung,
        vol.Required("von"): uhrzeit,
        vol.Required("bis"): uhrzeit,
        vol.Optional("tage", default=lambda: WOCHENTAGE.copy()): tage,
    },
    extra=vol.PREVENT_EXTRA,
)

_DATEN = vol.Schema(
    {
        vol.Required("tts"): _entitaet("tts"),
        vol.Optional("ansagen", default=list): vol.All(
            [_ANSAGE], vol.Length(max=MAX_ANSAGEN)
        ),
        vol.Optional("ruhezeiten", default=list): vol.All(
            [_RUHE], vol.Length(max=128)
        ),
        vol.Optional("gaestemodus", default=False): bool,
        vol.Optional("kind_schlaeft", default=list): _liste(
            kennung, 128, minimum=0
        ),
        vol.Optional("pause", default=False): bool,
        vol.Optional("nur_mitschreiben", default=False): bool,
        vol.Optional("kinderruf"): kennung,
    },
    extra=vol.PREVENT_EXTRA,
)


def pruefen(daten: dict[str, Any]) -> dict[str, Any]:
    """Validate the complete public configuration."""
    try:
        roh = json.dumps(
            daten, ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
        if len(roh) > MAX_BYTES:
            raise AnsagenFehler("Konfiguration ist zu groß")

        ergebnis = _DATEN(daten)
        ids = set()

        for ansage in ergebnis["ansagen"]:
            if ansage["id"] in ids:
                raise AnsagenFehler("Doppelte Ansage-ID")
            ids.add(ansage["id"])

            if ("raeume" in ansage) == ("lautsprecher" in ansage):
                raise AnsagenFehler(
                    "Entweder Räume oder Lautsprecher angeben"
                )

            art = ansage["ausloeser"]["art"]
            if art in ALARME:
                if not ansage["an"]:
                    raise AnsagenFehler("Alarme müssen eingeschaltet sein")
                if ansage["bausteine"]:
                    raise AnsagenFehler("Alarme haben einen festen Text")
            elif not ansage["bausteine"]:
                raise AnsagenFehler("Mindestens ein Baustein erforderlich")

        for regel in ergebnis["ruhezeiten"]:
            if regel["von"] == regel["bis"]:
                raise AnsagenFehler("Ruhezeit benötigt zwei Uhrzeiten")

        if "kinderruf" in ergebnis:
            ruf = next(
                (
                    a for a in ergebnis["ansagen"]
                    if a["id"] == ergebnis["kinderruf"]
                ),
                None,
            )
            if (
                ruf is None
                or ruf["ausloeser"]["art"] != "knopf"
                or len(ruf["bausteine"]) != 1
                or ruf["bausteine"][0]["art"] != "satz"
                or "{" in ruf["bausteine"][0]["text"]
            ):
                raise AnsagenFehler("Ungültige feste Rufansage")

        return ergebnis

    except (vol.Invalid, ValueError, TypeError, RecursionError) as fehler:
        raise AnsagenFehler(f"Ungültige Konfiguration: {fehler}") from fehler


class AnsagenSpeicher:
    """Keep configuration and runtime data in separate stores."""

    def __init__(self, hass: HomeAssistant, eintrag_id: str):
        schluessel = f"haus_macht_mit.{eintrag_id}.ansagen"
        self._store = Store(hass, VERSION, schluessel, private=True)
        self._lauf_store = Store(
            hass, VERSION, f"{schluessel}.laufzeit", private=True
        )
        self._sperre = asyncio.Lock()
        self._lauf_sperre = asyncio.Lock()
        self._daten = None
        self._revision = 0
        self._lauf = {}

    @property
    def revision(self):
        return self._revision

    @property
    def daten(self):
        return deepcopy(self._daten)

    @property
    def laufzeit(self):
        return deepcopy(self._lauf)

    async def async_laden(self):
        daten = await self._store.async_load()

        if daten is not None:
            if (
                not isinstance(daten, dict)
                or set(daten) != {"revision", "daten"}
                or type(daten["revision"]) is not int
                or daten["revision"] < 0
            ):
                raise AnsagenFehler("Beschädigter Ansagenspeicher")

            self._daten = pruefen(daten["daten"])
            if any("erstellt" not in a for a in self._daten["ansagen"]):
                raise AnsagenFehler("Erstellungszeit fehlt")
            self._revision = daten["revision"]

        lauf = await self._lauf_store.async_load()
        if lauf is not None:
            self._lauf = self._pruefe_laufzeit(lauf)

    @staticmethod
    def _pruefe_laufzeit(lauf):
        schema = vol.Schema({
            kennung: {
                vol.Optional("letzte"): _zeitstempel,
                vol.Optional("kalendertag"): _text(10),
                vol.Optional("wartet_seit"): _zeitstempel,
                vol.Optional("aktiv", default=False): bool,
                vol.Optional("ausgeloest", default=False): bool,
                vol.Optional("ausloeser"): AUSLOESER,
            }
        })
        try:
            if not isinstance(lauf, dict) or len(lauf) > MAX_ANSAGEN:
                raise AnsagenFehler("Ungültige Laufzeitdaten")
            return schema(lauf)
        except vol.Invalid as fehler:
            raise AnsagenFehler("Ungültige Laufzeitdaten") from fehler

    async def async_ersetzen(self, daten, revision):
        async with self._sperre:
            if type(revision) is not int or revision != self._revision:
                raise AnsagenFehler("Die Konfiguration wurde bereits geändert")

            neu = pruefen(daten)
            bisher = {
                a["id"]: a
                for a in (self._daten or {}).get("ansagen", [])
            }
            jetzt = dt_util.utcnow().isoformat()

            for ansage in neu["ansagen"]:
                alt = bisher.get(ansage["id"])
                ansage["erstellt"] = alt["erstellt"] if alt else jetzt

            neu = pruefen(neu)
            neue_revision = self._revision + 1

            await self._store.async_save({
                "revision": neue_revision,
                "daten": neu,
            })

            self._daten = neu
            self._revision = neue_revision

            async with self._lauf_sperre:
                behalten = {}
                for ansage in neu["ansagen"]:
                    ident = ansage["id"]
                    alt = bisher.get(ident)
                    if (
                        alt
                        and alt["ausloeser"] == ansage["ausloeser"]
                        and alt["an"] == ansage["an"]
                        and ident in self._lauf
                    ):
                        behalten[ident] = self._lauf[ident]

                self._lauf = behalten
                await self._lauf_store.async_save(deepcopy(behalten))

            return self._revision

    async def async_laufzeit_aendern(self, ident, **werte):
        async with self._lauf_sperre:
            neu = deepcopy(self._lauf)
            eintrag = neu.setdefault(ident, {})

            for schluessel, wert in werte.items():
                if wert is None:
                    eintrag.pop(schluessel, None)
                else:
                    eintrag[schluessel] = wert

            neu = self._pruefe_laufzeit(neu)
            await self._lauf_store.async_save(neu)
            self._lauf = neu

    async def async_entfernen(self):
        await self._store.async_remove()
        await self._lauf_store.async_remove()

    async def async_beenden(self):
        async with self._lauf_sperre:
            await self._lauf_store.async_save(deepcopy(self._lauf))

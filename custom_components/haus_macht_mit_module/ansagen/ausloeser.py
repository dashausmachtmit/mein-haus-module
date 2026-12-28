"""Register and maintain announcement triggers."""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import timedelta

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import (
    async_track_point_in_utc_time,
    async_track_state_change_event,
    async_track_sunrise,
    async_track_sunset,
    async_track_time_change,
)
from homeassistant.util import dt as dt_util

from .speicher import ALARME, AnsagenSpeicher

_LOGGER = logging.getLogger(__name__)

_UNBEKANNT = {"unknown", "unavailable", "", "none"}


def _gueltig(zustand):
    return (
        zustand is not None
        and zustand.state.lower() not in _UNBEKANNT
    )


def _leistung(zustand):
    if not _gueltig(zustand):
        return None

    einheit = zustand.attributes.get("unit_of_measurement")
    if einheit not in {"W", "kW"}:
        return None

    try:
        wert = float(zustand.state)
    except (ValueError, TypeError):
        return None

    if not math.isfinite(wert):
        return None

    return wert * 1000 if einheit == "kW" else wert


class Ausloeser:
    """Own listeners, timers and serialized trigger state."""

    def __init__(
        self,
        hass: HomeAssistant,
        speicher: AnsagenSpeicher,
        ausgeben,
    ):
        self.hass = hass
        self.speicher = speicher
        self._ausgeben = ausgeben
        self._abmelden = []
        self._timer = {}
        self._aufgaben = set()
        self._sperren = {}
        self._generation = 0

    @callback
    def _starten(self, coroutine):
        aufgabe = self.hass.async_create_task(coroutine)
        self._aufgaben.add(aufgabe)
        aufgabe.add_done_callback(self._fertig)

    @callback
    def _fertig(self, aufgabe):
        self._aufgaben.discard(aufgabe)
        if not aufgabe.cancelled() and aufgabe.exception() is not None:
            _LOGGER.error(
                "Fehler beim Ansagenauslöser",
                exc_info=aufgabe.exception(),
            )

    @callback
    def _timer_entfernen(self, ident):
        entfernen = self._timer.pop(ident, None)
        if entfernen is not None:
            entfernen()

    async def async_beenden(self):
        self._generation += 1

        for entfernen in self._abmelden:
            entfernen()
        self._abmelden.clear()

        for ident in list(self._timer):
            self._timer_entfernen(ident)

        aufgaben = tuple(self._aufgaben)
        for aufgabe in aufgaben:
            aufgabe.cancel()

        if aufgaben:
            await asyncio.gather(*aufgaben, return_exceptions=True)

        self._aufgaben.clear()
        self._sperren.clear()

    async def async_anmelden(self):
        await self.async_beenden()
        daten = self.speicher.daten
        if daten is None:
            return

        generation = self._generation

        for ansage in daten["ansagen"]:
            if not ansage["an"]:
                continue

            ident = ansage["id"]
            self._sperren[ident] = asyncio.Lock()
            ausloeser = ansage["ausloeser"]
            art = ausloeser["art"]

            if art == "knopf":
                continue

            if art in {"uhrzeit", "sonnenaufgang", "sonnenuntergang"}:
                self._zeit_anmelden(ansage, generation)
                continue

            self._zustand_anmelden(ansage, generation)

            if art in {"offen", "fertig"}:
                await self._wiederherstellen(ansage, generation)

    @callback
    def _zeit_anmelden(self, ansage, generation):
        ausloeser = ansage["ausloeser"]
        art = ausloeser["art"]

        @callback
        def ausfuehren(zeit):
            if generation == self._generation:
                self._starten(
                    self._kalenderereignis(ansage, zeit, generation)
                )

        if art == "uhrzeit":
            stunde, minute = map(int, ausloeser["zeit"].split(":"))
            entfernen = async_track_time_change(
                self.hass,
                ausfuehren,
                hour=stunde,
                minute=minute,
                second=0,
            )
        else:
            registrieren = (
                async_track_sunrise
                if art == "sonnenaufgang"
                else async_track_sunset
            )
            entfernen = registrieren(
                self.hass,
                ausfuehren,
                offset=timedelta(minutes=ausloeser["versatz"]),
            )

        self._abmelden.append(entfernen)

    async def _kalenderereignis(self, ansage, zeit, generation):
        ident = ansage["id"]
        lokal = dt_util.as_local(zeit)
        tag = lokal.date().isoformat()

        async with self._sperren[ident]:
            if generation != self._generation:
                return

            lauf = self.speicher.laufzeit.get(ident, {})
            if lauf.get("kalendertag") == tag:
                return

            if (
                ansage["ausloeser"]["art"] == "uhrzeit"
                and lokal.strftime("%H:%M") != ansage["ausloeser"]["zeit"]
            ):
                return

            await self.speicher.async_laufzeit_aendern(
                ident, kalendertag=tag
            )

        if generation == self._generation:
            await self._ausgeben(ansage)

    @callback
    def _zustand_anmelden(self, ansage, generation):
        entity_id = ansage["ausloeser"]["entity_id"]

        @callback
        def geaendert(ereignis):
            if generation != self._generation:
                return
            self._starten(
                self._ereignis(
                    ansage,
                    ereignis.data.get("old_state"),
                    ereignis.data.get("new_state"),
                    generation,
                )
            )

        self._abmelden.append(
            async_track_state_change_event(
                self.hass, [entity_id], geaendert
            )
        )

    async def _ereignis(self, ansage, alt, neu, generation):
        ident = ansage["id"]
        ausloeser = ansage["ausloeser"]
        art = ausloeser["art"]
        ausgeben = False

        async with self._sperren[ident]:
            if generation != self._generation:
                return

            if art in {"offen", "fertig"}:
                await self._wartebedingung(
                    ansage, alt, neu, generation
                )
                return

            if art in ALARME:
                ausgeben = (
                    _gueltig(neu)
                    and neu.state == "on"
                    and (alt is None or alt.state != "on")
                )

            elif art == "kommt":
                ausgeben = (
                    _gueltig(alt)
                    and _gueltig(neu)
                    and alt.state != "home"
                    and neu.state == "home"
                )

            elif art == "geht":
                ausgeben = (
                    _gueltig(alt)
                    and _gueltig(neu)
                    and alt.state == "home"
                    and neu.state != "home"
                )

            elif art == "klingel":
                if ausloeser["entity_id"].startswith("binary_sensor."):
                    ausgeben = (
                        _gueltig(alt)
                        and _gueltig(neu)
                        and alt.state == "off"
                        and neu.state == "on"
                    )
                else:
                    ausgeben = (
                        alt is not None
                        and _gueltig(neu)
                        and alt.state != neu.state
                    )

        if ausgeben and generation == self._generation:
            await self._ausgeben(ansage)

    async def _wiederherstellen(self, ansage, generation):
        ident = ansage["id"]
        ausloeser = ansage["ausloeser"]

        async with self._sperren[ident]:
            lauf = self.speicher.laufzeit.get(ident, {})
            zustand = self.hass.states.get(ausloeser["entity_id"])

            if lauf.get("ausloeser") != ausloeser:
                await self.speicher.async_laufzeit_aendern(
                    ident,
                    ausloeser=ausloeser,
                    aktiv=False,
                    ausgeloest=False,
                    wartet_seit=None,
                )
                lauf = {}

            if not _gueltig(zustand):
                return

            if ausloeser["art"] == "offen":
                if zustand.state != "on":
                    await self._zuruecksetzen(ident)
                    return

                if lauf.get("ausgeloest"):
                    return

                await self._warten(
                    ansage, generation, lauf.get("wartet_seit")
                )
                return

            wert = _leistung(zustand)
            if wert is None:
                return

            if wert > ausloeser["watt"]:
                await self._scharfstellen(ansage)
            elif (
                wert < ausloeser["watt"]
                and lauf.get("aktiv")
                and lauf.get("wartet_seit")
                and not lauf.get("ausgeloest")
            ):
                await self._warten(
                    ansage, generation, lauf["wartet_seit"]
                )
            elif wert >= ausloeser["watt"]:
                await self.speicher.async_laufzeit_aendern(
                    ident, wartet_seit=None
                )

    async def _zuruecksetzen(self, ident):
        self._timer_entfernen(ident)
        await self.speicher.async_laufzeit_aendern(
            ident, aktiv=False, ausgeloest=False, wartet_seit=None
        )

    async def _scharfstellen(self, ansage):
        ident = ansage["id"]
        self._timer_entfernen(ident)
        lauf = self.speicher.laufzeit.get(ident, {})

        if (
            lauf.get("aktiv")
            and not lauf.get("wartet_seit")
            and not lauf.get("ausgeloest")
        ):
            return

        await self.speicher.async_laufzeit_aendern(
            ident,
            ausloeser=ansage["ausloeser"],
            aktiv=True,
            ausgeloest=False,
            wartet_seit=None,
        )

    async def _wartebedingung(self, ansage, alt, neu, generation):
        ident = ansage["id"]
        ausloeser = ansage["ausloeser"]
        lauf = self.speicher.laufzeit.get(ident, {})

        if not _gueltig(neu):
            self._timer_entfernen(ident)
            if lauf.get("wartet_seit"):
                await self.speicher.async_laufzeit_aendern(
                    ident, wartet_seit=None
                )
            return

        if ausloeser["art"] == "offen":
            if neu.state != "on":
                if lauf.get("wartet_seit") or lauf.get("ausgeloest"):
                    await self._zuruecksetzen(ident)
                return

            if not lauf.get("ausgeloest") and ident not in self._timer:
                await self._warten(ansage, generation)
            return

        wert = _leistung(neu)
        if wert is None:
            self._timer_entfernen(ident)
            await self.speicher.async_laufzeit_aendern(
                ident, wartet_seit=None
            )
            return

        if wert > ausloeser["watt"]:
            await self._scharfstellen(ansage)
            return

        if wert == ausloeser["watt"]:
            self._timer_entfernen(ident)
            if lauf.get("wartet_seit"):
                await self.speicher.async_laufzeit_aendern(
                    ident, wartet_seit=None
                )
            return

        if (
            lauf.get("aktiv")
            and not lauf.get("ausgeloest")
            and ident not in self._timer
        ):
            vorher = _leistung(alt)
            if vorher is not None or lauf.get("wartet_seit"):
                await self._warten(ansage, generation)

    async def _warten(self, ansage, generation, seit=None):
        ident = ansage["id"]
        ausloeser = ansage["ausloeser"]
        jetzt = dt_util.utcnow()

        beginn = dt_util.parse_datetime(seit) if seit else jetzt
        if beginn is None or beginn > jetzt:
            beginn = jetzt

        zustand = self.hass.states.get(ausloeser["entity_id"])
        if zustand is None:
            return

        # A newer state cannot prove continuity across downtime.
        if seit and zustand.last_changed > beginn:
            beginn = min(zustand.last_changed, jetzt)

        await self.speicher.async_laufzeit_aendern(
            ident,
            ausloeser=ausloeser,
            wartet_seit=beginn.isoformat(),
            aktiv=True,
            ausgeloest=False,
        )

        self._timer_entfernen(ident)
        ende = beginn + timedelta(minutes=ausloeser["minuten"])

        @callback
        def abgelaufen(_zeit):
            if generation == self._generation:
                self._starten(
                    self._ablauf(ansage, generation, beginn.isoformat())
                )

        self._timer[ident] = async_track_point_in_utc_time(
            self.hass,
            abgelaufen,
            max(ende, jetzt + timedelta(milliseconds=100)),
        )

    async def _ablauf(self, ansage, generation, seit):
        ident = ansage["id"]
        ausloeser = ansage["ausloeser"]

        async with self._sperren[ident]:
            if generation != self._generation:
                return

            lauf = self.speicher.laufzeit.get(ident, {})
            if (
                lauf.get("wartet_seit") != seit
                or lauf.get("ausgeloest")
            ):
                return

            self._timer_entfernen(ident)
            zustand = self.hass.states.get(ausloeser["entity_id"])

            if ausloeser["art"] == "offen":
                erfuellt = _gueltig(zustand) and zustand.state == "on"
            else:
                wert = _leistung(zustand)
                erfuellt = (
                    lauf.get("aktiv")
                    and wert is not None
                    and wert < ausloeser["watt"]
                )

            if not erfuellt:
                await self._zuruecksetzen(ident)
                return

            await self.speicher.async_laufzeit_aendern(
                ident, aktiv=False, ausgeloest=True, wartet_seit=None
            )

        if generation == self._generation:
            await self._ausgeben(ansage)

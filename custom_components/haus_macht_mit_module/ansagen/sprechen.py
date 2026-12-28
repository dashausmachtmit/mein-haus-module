"""Serialize speech per player and prioritize alarms."""

from __future__ import annotations

import asyncio
import itertools
import logging
import math
from dataclasses import dataclass, field

from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_state_change_event

_LOGGER = logging.getLogger(__name__)

MAX_WARTEND = 32
DIENST_TIMEOUT = 10
AUSGABE_TIMEOUT = 150


@dataclass(frozen=True, slots=True)
class Ergebnis:
    erfolgreich: bool
    grund: str


@dataclass(order=True, slots=True)
class Auftrag:
    prioritaet: int
    nummer: int
    text: str = field(compare=False)
    tts: str = field(compare=False)
    lautstaerke: float = field(compare=False)
    antwort: asyncio.Future = field(compare=False)
    pruefung: object = field(default=None, compare=False)


class Lautsprecher:
    """Maintain one independent queue per media player."""

    def __init__(self, hass: HomeAssistant, entity_id: str):
        self.hass = hass
        self.entity_id = entity_id
        self._wartend = asyncio.PriorityQueue()
        self._nummer = itertools.count()
        self._arbeiter = None
        self._laufend = None
        self._aktuell = None
        self._beendet = False

    def _zustand(self):
        return self.hass.states.get(self.entity_id)

    def erreichbar(self):
        """Idle cast devices report off or unknown and still play speech."""
        zustand = self._zustand()
        return (
            zustand is not None
            and zustand.state != "unavailable"
        )

    async def _dienst(self, domain, dienst, daten, kontext=None):
        async with asyncio.timeout(DIENST_TIMEOUT):
            await self.hass.services.async_call(
                domain,
                dienst,
                daten,
                blocking=True,
                context=kontext,
            )

    async def _player(self, dienst, kontext=None, **werte):
        await self._dienst(
            "media_player",
            dienst,
            {"entity_id": self.entity_id, **werte},
            kontext,
        )

    async def async_einreihen(
        self,
        text,
        tts,
        lautstaerke,
        *,
        alarm=False,
        pruefung=None,
    ):
        if self._beendet:
            return Ergebnis(False, "Ausgabe wurde beendet")

        if not alarm and self._wartend.qsize() >= MAX_WARTEND:
            return Ergebnis(False, "Warteschlange ist voll")

        antwort = asyncio.get_running_loop().create_future()
        auftrag = Auftrag(
            0 if alarm else 1,
            next(self._nummer),
            text,
            tts,
            lautstaerke,
            antwort,
            pruefung,
        )

        self._wartend.put_nowait(auftrag)

        if (
            alarm
            and self._aktuell is not None
            and self._aktuell.prioritaet > 0
            and self._laufend is not None
        ):
            self._laufend.cancel()

        if self._arbeiter is None or self._arbeiter.done():
            self._arbeiter = self.hass.async_create_background_task(
                self._arbeiten(),
                f"Ansagen {self.entity_id}",
            )

        return await antwort

    async def _arbeiten(self):
        while not self._wartend.empty() and not self._beendet:
            auftrag = self._wartend.get_nowait()

            try:
                if auftrag.antwort.cancelled():
                    continue

                if auftrag.pruefung is not None:
                    entscheidung = auftrag.pruefung()
                    if not entscheidung.erlaubt:
                        auftrag.antwort.set_result(
                            Ergebnis(False, entscheidung.grund)
                        )
                        continue

                self._aktuell = auftrag
                self._laufend = self.hass.async_create_task(
                    self._ausgeben(auftrag)
                )

                try:
                    ergebnis = await self._laufend
                except asyncio.CancelledError:
                    ergebnis = Ergebnis(
                        False,
                        "Ausgabe beendet"
                        if self._beendet
                        else "Durch Alarm unterbrochen",
                    )
                except Exception:
                    _LOGGER.exception(
                        "Sprachausgabe auf %s fehlgeschlagen",
                        self.entity_id,
                    )
                    ergebnis = Ergebnis(False, "Fehler bei der Sprachausgabe")

                if not auftrag.antwort.done():
                    auftrag.antwort.set_result(ergebnis)
            finally:
                self._laufend = None
                self._aktuell = None
                self._wartend.task_done()

    @staticmethod
    def _lautstaerke(zustand):
        if zustand is None:
            return None
        wert = zustand.attributes.get("volume_level")
        if (
            type(wert) in (float, int)
            and math.isfinite(wert)
            and 0 <= wert <= 1
        ):
            return float(wert)
        return None

    async def _ausgeben(self, auftrag):
        if not self.erreichbar():
            return Ergebnis(False, "Lautsprecher ist nicht erreichbar")

        zustand = self._zustand()
        funktionen = int(zustand.attributes.get("supported_features", 0))
        announce = bool(funktionen & MediaPlayerEntityFeature.MEDIA_ANNOUNCE)
        musik = zustand.state == "playing"
        vorher = self._lautstaerke(zustand)
        ziel = auftrag.lautstaerke
        kontext = Context()

        volumen_gesetzt = False
        volumen_bestaetigt = False
        fremd_geaendert = False
        pausiert = False
        gestartet = False
        sprache_erkannt = False
        beendet = asyncio.Event()
        bestaetigung = asyncio.Event()
        musik_id = zustand.attributes.get("media_content_id")
        fremdes_medium = False

        @callback
        def geaendert(ereignis):
            nonlocal volumen_bestaetigt
            nonlocal fremd_geaendert
            nonlocal sprache_erkannt
            nonlocal fremdes_medium

            alt = ereignis.data.get("old_state")
            neu = ereignis.data.get("new_state")

            if neu is None or neu.state in {"unavailable", "unknown"}:
                fremd_geaendert = True
                beendet.set()
                return

            wert = self._lautstaerke(neu)
            alter_wert = self._lautstaerke(alt)

            if volumen_gesetzt and wert != alter_wert:
                if wert is not None and math.isclose(
                    wert, ziel, abs_tol=0.005
                ):
                    volumen_bestaetigt = True
                    bestaetigung.set()
                elif neu.context.id != kontext.id:
                    fremd_geaendert = True

            if not gestartet:
                return

            medium = neu.attributes.get("media_content_id")
            if neu.state == "playing" and (
                alt is None
                or alt.state != "playing"
                or medium != musik_id
            ):
                if sprache_erkannt and alt is not None:
                    alt_medium = alt.attributes.get("media_content_id")
                    if (
                        medium
                        and alt_medium
                        and medium != alt_medium
                        and medium != musik_id
                        and neu.context.id != kontext.id
                    ):
                        fremdes_medium = True

                sprache_erkannt = True

            if sprache_erkannt and neu.state in {"idle", "paused", "off"}:
                beendet.set()

        entfernen = async_track_state_change_event(
            self.hass, [self.entity_id], geaendert
        )

        try:
            async with asyncio.timeout(AUSGABE_TIMEOUT):
                if musik and not announce:
                    kann_pause = bool(
                        funktionen & MediaPlayerEntityFeature.PAUSE
                    )
                    kann_play = bool(
                        funktionen & MediaPlayerEntityFeature.PLAY
                    )

                    if kann_pause and kann_play:
                        await self._player("media_pause", kontext)
                        pausiert = True
                    elif auftrag.prioritaet > 0:
                        return Ergebnis(
                            False, "Musik kann nicht pausiert werden"
                        )

                if (
                    vorher is not None
                    and funktionen & MediaPlayerEntityFeature.VOLUME_SET
                    and not math.isclose(vorher, ziel, abs_tol=0.005)
                ):
                    volumen_gesetzt = True
                    await self._player(
                        "volume_set", kontext, volume_level=ziel
                    )

                    aktuell = self._lautstaerke(self._zustand())
                    if aktuell is not None and math.isclose(
                        aktuell, ziel, abs_tol=0.005
                    ):
                        volumen_bestaetigt = True
                    else:
                        try:
                            async with asyncio.timeout(2):
                                await bestaetigung.wait()
                        except TimeoutError:
                            pass

                gestartet = True

                await self._dienst(
                    "tts",
                    "speak",
                    {
                        "entity_id": auftrag.tts,
                        "media_player_entity_id": self.entity_id,
                        "message": auftrag.text,
                        "cache": True,
                    },
                    kontext,
                )

                await self._auf_ende_warten(auftrag.text, beendet)

                if not self.erreichbar():
                    return Ergebnis(False, "Lautsprecher nicht mehr erreichbar")

                return Ergebnis(True, "An Sprachausgabe übergeben")

        except asyncio.CancelledError:
            if (
                gestartet
                and self.erreichbar()
                and not fremdes_medium
                and not (announce and musik)
            ):
                try:
                    await self._player("media_stop", kontext)
                except (HomeAssistantError, TimeoutError):
                    _LOGGER.debug("Sprachausgabe konnte nicht stoppen")
            raise

        except TimeoutError:
            return Ergebnis(False, "Zeitgrenze der Sprachausgabe erreicht")

        except HomeAssistantError:
            return Ergebnis(False, "Sprachdienst nicht verfügbar")

        finally:
            entfernen()

            aktuell = self._lautstaerke(self._zustand())

            if (
                volumen_gesetzt
                and volumen_bestaetigt
                and not fremd_geaendert
                and aktuell is not None
                and math.isclose(aktuell, ziel, abs_tol=0.005)
                and self.erreichbar()
            ):
                try:
                    await self._player(
                        "volume_set", kontext, volume_level=vorher
                    )
                except (HomeAssistantError, TimeoutError):
                    _LOGGER.warning(
                        "Lautstärke auf %s konnte nicht zurückgestellt werden",
                        self.entity_id,
                    )

            aktuell = self._zustand()
            if (
                pausiert
                and not fremdes_medium
                and aktuell is not None
                and aktuell.state in {"paused", "idle"}
            ):
                try:
                    await self._player("media_play", kontext)
                except (HomeAssistantError, TimeoutError):
                    _LOGGER.warning(
                        "Wiedergabe auf %s konnte nicht fortgesetzt werden",
                        self.entity_id,
                    )

    async def _auf_ende_warten(self, text, beendet):
        # Some players do not publish announcement state changes.
        schaetzung = min(135, max(4, len(text.split()) / 2.1 + 3))

        try:
            async with asyncio.timeout(schaetzung):
                await beendet.wait()
        except TimeoutError:
            pass

    async def async_beenden(self):
        self._beendet = True

        if self._laufend is not None:
            self._laufend.cancel()

        if self._arbeiter is not None:
            await asyncio.gather(self._arbeiter, return_exceptions=True)

        while not self._wartend.empty():
            auftrag = self._wartend.get_nowait()
            if not auftrag.antwort.done():
                auftrag.antwort.set_result(
                    Ergebnis(False, "Ausgabe wurde beendet")
                )
            self._wartend.task_done()


class Sprechen:
    """Manage all player queues."""

    def __init__(self, hass: HomeAssistant):
        self.hass = hass
        self._spieler = {}

    def lautsprecher(self, entity_id):
        if entity_id not in self._spieler:
            self._spieler[entity_id] = Lautsprecher(self.hass, entity_id)
        return self._spieler[entity_id]

    async def async_sprechen(
        self, entity_id, text, tts, lautstaerke, *, alarm=False, pruefung=None
    ):
        if not text.strip():
            return Ergebnis(False, "Kein aussprechbarer Text")

        return await self.lautsprecher(entity_id).async_einreihen(
            text,
            tts,
            lautstaerke,
            alarm=alarm,
            pruefung=pruefung,
        )

    async def async_beenden(self):
        await asyncio.gather(
            *(spieler.async_beenden() for spieler in self._spieler.values())
        )
        self._spieler.clear()

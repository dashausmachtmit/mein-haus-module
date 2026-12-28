"""Local house health monitoring."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from copy import deepcopy
from datetime import date, datetime, timedelta
from importlib import import_module
from time import perf_counter

import voluptuous as vol
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import (
    async_call_later,
    async_track_time_interval,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.util import dt as dt_util

from .melden import Meldungen, faellig
from .pruefungen import (
    RESTE,
    Entitaet,
    Integration,
    Schnappschuss,
    abgleichen,
    pruefen,
)
from .speicher import EINSTELLUNGEN, Konflikt, Speicher, neuer_stand

_LOGGER = logging.getLogger(__name__)

# Seconds after the start in which devices may still be reconnecting.
ANLAUF = 600

VERWEIS_MODULE = {
    "automation": (
        "homeassistant.components.automation",
        "entities_in_automation",
    ),
    "script": (
        "homeassistant.components.script",
        "entities_in_script",
    ),
    "scene": (
        "homeassistant.components.homeassistant.scene",
        "entities_in_scene",
    ),
}


class ZuSchnell(Exception):
    """Indicate a manual check within the cooldown."""


class NichtGefunden(Exception):
    """Indicate a missing finding."""


def darf_sehen(rechte) -> bool:
    return bool(
        rechte.aktiv and rechte.rolle in {"verwaltung", "erwachsen"}
    )


def darf_aendern(rechte) -> bool:
    return bool(
        rechte.aktiv
        and rechte.rolle == "verwaltung"
        and rechte.verwaltung
    )


def _hilfen_laden() -> dict:
    """Resolve optional public helpers without blocking the event loop."""
    hilfen = {}
    for domain, (pfad, name) in VERWEIS_MODULE.items():
        try:
            modul = import_module(pfad)
        except ImportError:
            continue
        funktion = getattr(modul, name, None)
        if callable(funktion):
            hilfen[domain] = funktion
    return hilfen


class Hauszustand:
    """Coordinate snapshots, checks and persistent findings."""

    def __init__(self, hass: HomeAssistant, eintrag_id: str, haus) -> None:
        self.hass = hass
        self.eintrag_id = eintrag_id
        self.haus = haus
        self.speicher = Speicher(hass, eintrag_id)
        self.meldungen = Meldungen(hass, eintrag_id)
        self.daten = neuer_stand()
        self.batterien = []
        self._sperre = asyncio.Lock()
        self._abmelden = []
        self._beobachter = set()
        self._entprellen = None
        self._abo_timer = None
        self._aktiv = False
        self._start = None
        self._letzte_pruefung = None
        self._manuell = None
        self._letzte_sicherung = None
        self._abstaende = {}
        self._letzte_meldung = {}
        self._integration_seit = {}
        self._verweise = {}
        self._verweise_zeit = None
        self._verweise_generation = 0
        self._vollstaendig = False
        self._hilfen = {}
        self._aufgaben = set()

    async def async_laden(self) -> None:
        from . import schnittstelle

        if self._aktiv:
            return

        self.daten = await self.speicher.async_laden()
        self._abstaende = deepcopy(self.daten["abstaende"])
        self._hilfen = await self.hass.async_add_executor_job(_hilfen_laden)
        self._aktiv = True

        schnittstelle.registrieren(self.hass, self)
        self._abmelden.extend(
            [
                self.hass.bus.async_listen(
                    EVENT_STATE_CHANGED,
                    self._zustand,
                ),
                async_track_time_interval(
                    self.hass,
                    self._intervall,
                    timedelta(minutes=5),
                ),
                async_track_time_interval(
                    self.hass,
                    self._sammelzeit,
                    timedelta(minutes=1),
                ),
            ]
        )

        for ereignis in (
            "automation_reloaded",
            "script_reloaded",
            "scene_reloaded",
            "entity_registry_updated",
            "device_registry_updated",
            "config_entry_changed",
        ):
            self._abmelden.append(
                self.hass.bus.async_listen(ereignis, self._invalidieren)
            )

        self._abmelden.append(async_at_started(self.hass, self._gestartet))

    @callback
    def _gestartet(self, _ereignis) -> None:
        if not self._aktiv:
            return
        self._start = dt_util.utcnow()
        self._abmelden.append(
            async_call_later(self.hass, ANLAUF, self._intervall)
        )

    @property
    def bereit(self) -> bool:
        """Tell whether the start-up grace period is over."""
        return self._bereit(dt_util.utcnow())

    def _bereit(self, jetzt: datetime) -> bool:
        return (
            self._aktiv
            and self._start is not None
            and jetzt >= self._start + timedelta(seconds=ANLAUF)
        )

    @callback
    def _aufgabe(self, coroutine) -> None:
        task = self.hass.async_create_task(coroutine, "Hauszustand")
        self._aufgaben.add(task)
        task.add_done_callback(self._aufgaben.discard)

    @callback
    def _intervall(self, _jetzt) -> None:
        if self._bereit(dt_util.utcnow()) and not self._sperre.locked():
            self._aufgabe(self._automatisch())

    async def _automatisch(self) -> None:
        try:
            await self.async_pruefen()
        except Exception:
            _LOGGER.exception("House health check failed")

    @callback
    def _zustand(self, ereignis) -> None:
        alt = ereignis.data.get("old_state")
        neu = ereignis.data.get("new_state")
        if (alt is not None and alt.state == "unavailable") != (
            neu is not None and neu.state == "unavailable"
        ):
            self._vormerken()

    @callback
    def _invalidieren(self, _ereignis) -> None:
        self._verweise_generation += 1
        self._verweise_zeit = None
        self._vormerken()

    @callback
    def _vormerken(self) -> None:
        if not self._aktiv or self._entprellen is not None:
            return

        @callback
        def ausfuehren(_jetzt) -> None:
            self._entprellen = None
            if self._bereit(dt_util.utcnow()):
                self._aufgabe(self._automatisch())

        self._entprellen = async_call_later(self.hass, 3, ausfuehren)

    @callback
    def _sammelzeit(self, _jetzt) -> None:
        jetzt = dt_util.utcnow()
        if self._bereit(jetzt) and faellig(self.daten, dt_util.as_local(jetzt)):
            self._aufgabe(self._sammeln())

    async def _sammeln(self) -> None:
        async with self._sperre:
            jetzt = dt_util.utcnow()
            lokal = dt_util.as_local(jetzt)
            if not self._bereit(jetzt) or not faellig(self.daten, lokal):
                return
            self.meldungen.sammeln(self.daten)
            neu = {
                **self.daten,
                "letzte_sammlung": lokal.date().isoformat(),
            }
            await self.speicher.async_speichern(neu)
            self.daten = neu

    @callback
    def beobachten(self, funktion: Callable) -> Callable:
        self._beobachter.add(funktion)

        @callback
        def abmelden() -> None:
            self._beobachter.discard(funktion)

        return abmelden

    @callback
    def bei_dringend(self, funktion: Callable) -> Callable:
        return self.meldungen.bei_dringend(funktion)

    @callback
    def _geaendert(self) -> None:
        if self._abo_timer is not None or not self._aktiv:
            return

        @callback
        def senden(_jetzt) -> None:
            self._abo_timer = None
            for funktion in tuple(self._beobachter):
                try:
                    funktion()
                except Exception:
                    _LOGGER.exception("House health observer failed")

        self._abo_timer = async_call_later(self.hass, 0.5, senden)

    @callback
    def beschreiben(self, rechte) -> dict:
        sichtbar = darf_sehen(rechte)
        offen = [
            befund
            for kennung, befund in self.daten["befunde"].items()
            if sichtbar
            and kennung not in self.daten["absicht"]
            and befund["art"] not in RESTE
        ]
        return {
            "eintrag_id": self.eintrag_id,
            "darf_sehen": sichtbar,
            "darf_aendern": darf_aendern(rechte),
            "anzahl": len(offen),
            "dringend": sum(b["dringend"] for b in offen),
        }

    async def _referenzen(self, entitaeten: dict, jetzt: datetime) -> None:
        if (
            self._verweise_zeit is not None
            and jetzt - self._verweise_zeit < timedelta(minutes=30)
        ):
            return

        generation = self._verweise_generation
        verweise = {}
        vollstaendig = True
        beginn = perf_counter()

        for e in entitaeten.values():
            if e.domain not in VERWEIS_MODULE or e.deaktiviert:
                continue
            funktion = self._hilfen.get(e.domain)
            if funktion is None:
                vollstaendig = False
                continue
            try:
                ziele = funktion(self.hass, e.id)
                verweise[e.id] = frozenset(
                    ziel for ziel in (ziele or ()) if isinstance(ziel, str)
                )
            except (KeyError, LookupError, TypeError, ValueError, AttributeError):
                vollstaendig = False
                _LOGGER.debug("Reference helper unavailable for %s", e.domain)

            if perf_counter() - beginn >= 0.008:
                await asyncio.sleep(0)
                beginn = perf_counter()

        self._verweise = verweise
        self._vollstaendig = vollstaendig
        if generation == self._verweise_generation:
            self._verweise_zeit = jetzt

    async def _schnappschuss(self, jetzt: datetime) -> Schnappschuss:
        register = er.async_get(self.hass)
        geraete = dr.async_get(self.hass)
        ausnahmen = self.daten["einstellungen"]["ausgenommen"]
        ohne_geraet = set(ausnahmen["device_id"])
        ohne_entitaet = set(ausnahmen["entity_id"])
        entitaeten = {}
        beginn = perf_counter()

        # A child device has a parent instead of a hub it goes through.
        bruecken = {
            geraet.id: ueber
            for geraet in (*geraete.devices, *geraete.child_devices)
            if (
                ueber := geraet.parent_device_id
                if isinstance(geraet, dr.ChildDeviceEntry)
                else geraet.via_device_id
            )
        }

        kennungen = set(register.entities)
        kennungen.update(self.hass.states.async_entity_ids())

        for kennung in kennungen:
            eintrag = register.async_get(kennung)
            zustand = self.hass.states.get(kennung)
            geraet_id = eintrag.device_id if eintrag else None
            geraet = geraete.async_get(geraet_id) if geraet_id else None

            attribute = zustand.attributes if zustand else {}
            ort = self.haus.ort(kennung) or {}
            klasse = attribute.get("device_class")
            if klasse is None and eintrag:
                klasse = eintrag.device_class or eintrag.original_device_class

            name = (
                attribute.get("friendly_name")
                or (eintrag.name if eintrag else None)
                or (eintrag.original_name if eintrag else None)
                or kennung
            )
            entitaeten[kennung] = Entitaet(
                id=kennung,
                wert=zustand.state if zustand else None,
                name=name,
                geraet_id=geraet_id,
                geraet=(
                    (geraet.name_by_user or geraet.name)
                    if geraet
                    else None
                )
                or ort.get("geraet"),
                raum=ort.get("raum"),
                eintrag_id=eintrag.config_entry_id if eintrag else None,
                plattform=eintrag.platform if eintrag else None,
                klasse=klasse,
                einheit=attribute.get("unit_of_measurement")
                or (eintrag.unit_of_measurement if eintrag else None),
                geaendert=zustand.last_changed if zustand else None,
                gemeldet=zustand.last_reported if zustand else None,
                deaktiviert=bool(
                    (eintrag and eintrag.disabled_by is not None)
                    or (geraet and geraet.disabled_by is not None)
                ),
                ausgenommen=(
                    kennung in ohne_entitaet or geraet_id in ohne_geraet
                ),
                vorhanden=zustand is not None,
                verwaist=bool(attribute.get("restored")),
            )

            if perf_counter() - beginn >= 0.008:
                await asyncio.sleep(0)
                beginn = perf_counter()

        reauth = {
            flow["context"].get("entry_id")
            for flow in self.hass.config_entries.flow.async_progress()
            if flow.get("context", {}).get("source") == "reauth"
        }
        integrationen = {}
        laufzeiten = {}
        for eintrag in self.hass.config_entries.async_entries():
            if eintrag.disabled_by is not None:
                continue

            status = eintrag.state.value
            schluessel = (eintrag.entry_id, status)
            seit = self._integration_seit.get(schluessel, jetzt)
            laufzeiten[schluessel] = seit
            integrationen[eintrag.entry_id] = Integration(
                id=eintrag.entry_id,
                name=eintrag.title or eintrag.domain,
                zustand=status,
                seit=seit,
                reauth=eintrag.entry_id in reauth,
            )

            if perf_counter() - beginn >= 0.008:
                await asyncio.sleep(0)
                beginn = perf_counter()

        self._integration_seit = laufzeiten
        await self._referenzen(entitaeten, jetzt)
        return Schnappschuss(
            jetzt=jetzt,
            heute=dt_util.as_local(jetzt).date(),
            start=self._start or jetzt,
            entitaeten=entitaeten,
            integrationen=integrationen,
            bruecken=bruecken,
            verweise=self._verweise,
            verweise_vollstaendig=self._vollstaendig,
        )

    async def async_pruefen(self, *, manuell: bool = False) -> None:
        async with self._sperre:
            jetzt = dt_util.utcnow()
            if manuell:
                if (
                    self._manuell is not None
                    and jetzt - self._manuell < timedelta(seconds=30)
                ):
                    raise ZuSchnell
                self._manuell = jetzt

            if not self._bereit(jetzt):
                return

            schnappschuss = await self._schnappschuss(jetzt)
            ergebnis = await self.hass.async_add_executor_job(
                pruefen,
                schnappschuss,
                self.daten["einstellungen"],
                self.daten["batterien"],
                self._abstaende,
                self._letzte_meldung,
                self.daten["befunde"],
            )
            neu = await self.hass.async_add_executor_job(
                abgleichen,
                self.daten,
                ergebnis.befunde,
                jetzt,
                schnappschuss.heute,
            )

            if not self._aktiv:
                return

            self._abstaende = ergebnis.abstaende
            self._letzte_meldung = ergebnis.letzte_meldung
            neu["batterien"] = ergebnis.historie

            sichern = (
                self._letzte_sicherung is None
                or jetzt - self._letzte_sicherung >= timedelta(minutes=15)
            )
            if sichern:
                neu["abstaende"] = self._abstaende

            dringend = [
                befund
                for kennung, befund in neu["befunde"].items()
                if befund["dringend"]
                and befund["art"] not in RESTE
                and kennung not in neu["absicht"]
                and kennung not in neu["gemeldet"]
            ]

            alt_gemeldet = self.daten["gemeldet"]
            sichtbar_geaendert = (
                neu["befunde"] != self.daten["befunde"]
                or neu["absicht"] != self.daten["absicht"]
                or neu["verlauf"] != self.daten["verlauf"]
                or ergebnis.batterien != self.batterien
            )

            if neu != self.daten:
                await self.speicher.async_speichern(neu)
            self.daten = neu
            self.batterien = ergebnis.batterien
            self._letzte_pruefung = jetzt

            if sichern:
                self._letzte_sicherung = jetzt

            for kennung in set(alt_gemeldet) - set(neu["gemeldet"]):
                self.meldungen.erledigt(kennung)
            # The same outage under a new name: swap the note, stay silent.
            for kennung in set(neu["gemeldet"]) - set(alt_gemeldet):
                self.meldungen.notieren(neu["befunde"][kennung])

            if dringend:
                gemeldet = set(neu["gemeldet"])
                for befund in dringend:
                    self.meldungen.dringend(befund)
                    gemeldet.add(befund["id"])

                neu = {**neu, "gemeldet": sorted(gemeldet)}
                await self.speicher.async_speichern(neu)
                self.daten = neu

            if sichtbar_geaendert:
                self._geaendert()

    async def async_einstellungen(
        self,
        revision: int,
        einstellungen: dict,
    ) -> int:
        geprueft = EINSTELLUNGEN(einstellungen)
        async with self._sperre:
            if revision != self.daten["revision"]:
                raise Konflikt

            neu = {
                **self.daten,
                "revision": revision + 1,
                "einstellungen": deepcopy(geprueft),
            }
            await self.speicher.async_speichern(neu)
            self.daten = neu
            self._geaendert()
            self._vormerken()
            return neu["revision"]

    async def async_absicht(
        self,
        befund_id: str,
        bis: str | None,
        *,
        aufheben: bool = False,
        erlaubnis: Callable | None = None,
    ) -> None:
        async with self._sperre:
            befund = self.daten["befunde"].get(befund_id)
            if befund is None:
                raise NichtGefunden
            if erlaubnis is not None and not erlaubnis(befund):
                raise PermissionError

            absicht = dict(self.daten["absicht"])
            heute = dt_util.now().date()

            if aufheben:
                absicht.pop(befund_id, None)
            else:
                ende = date.fromisoformat(bis) if bis else None
                if ende is not None and ende < heute:
                    raise vol.Invalid("Das Datum liegt in der Vergangenheit.")

                if (
                    befund["dringend"]
                    and (ende is None or ende > heute + timedelta(days=7))
                ):
                    raise vol.Invalid(
                        "Du kannst diese Warnung höchstens sieben Tage "
                        "ausblenden."
                    )
                absicht[befund_id] = ende.isoformat() if ende else None

            neu = {**self.daten, "absicht": absicht}
            await self.speicher.async_speichern(neu)
            self.daten = neu
            self._geaendert()
            self._vormerken()

    async def async_beenden(self) -> None:
        from . import schnittstelle

        if not self._aktiv:
            return

        self._aktiv = False
        schnittstelle.abmelden(self.hass, self.eintrag_id)

        for abmelden in self._abmelden:
            abmelden()
        self._abmelden.clear()

        for timer in (self._entprellen, self._abo_timer):
            if timer:
                timer()
        self._entprellen = None
        self._abo_timer = None

        if self._aufgaben:
            await asyncio.gather(*tuple(self._aufgaben), return_exceptions=True)

        async with self._sperre:
            self._beobachter.clear()
            self.meldungen.beenden()

    async def async_entfernen(self) -> None:
        await self.async_beenden()
        await self.speicher.async_entfernen()

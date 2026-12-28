"""Paid modules for the house view of Das Haus macht mit.

Copyright (c) 2026 Rene Staude. Use requires a purchased key, see LICENSE.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Collection
from pathlib import Path
from typing import TYPE_CHECKING, Any

from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv

from custom_components.haus_macht_mit.anschluss import (
    Anschluss,
    anschluss,
    bei_start,
)

from .ansagen import Ansagen
from .ansagen import schnittstelle as ansagen_api
from .ansagen.protokoll import Protokoll
from .ansagen.speicher import AnsagenFehler, AnsagenSpeicher
from .const import DOMAIN, SEITE, STATIK_PFAD
from .familie import Familie
from .familie import schnittstelle as familie_api
from .familie.speicher import FamilienFehler
from .freischaltung import Freischaltung
from .freischaltung import schnittstelle as freischaltung_api
from .freischaltung.speicher import Speicher as FreischaltungSpeicher
from .mappe import Mappe
from .mappe import schnittstelle as mappe_api
from .mappe.speicher import Fehler as MappenFehler
from .zustand import Hauszustand
from .zustand.speicher import SpeicherFehler as ZustandFehler

if TYPE_CHECKING:
    from custom_components.haus_macht_mit.haus import Haus

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

NAMEN = ("mappe", "zustand", "familie", "ansagen")


class Module:
    """Run the modules as long as the house is running."""

    def __init__(self, hass: HomeAssistant, eintrag_id: str) -> None:
        self.hass = hass
        self.eintrag_id = eintrag_id

        self.ansagen: Ansagen | None = None
        self.familie: Familie | None = None
        self.zustand: Hauszustand | None = None
        self.mappe: Mappe | None = None
        self.freischaltung: Freischaltung | None = None

        self._anschluss: Anschluss | None = None
        self._abmelden: list[Callable[[], None]] = []
        self._sperre = asyncio.Lock()

    async def async_verbinden(self) -> None:
        """Attach to the running house, if there is one."""

        async with self._sperre:
            haus = anschluss(self.hass)

            if haus is None or self._anschluss is not None:
                return

            self._anschluss = haus
            self._abmelden = [
                haus.vor_ende(self.async_trennen),
                haus.seite(SEITE),
            ]

            frei = Freischaltung(self.hass, self.eintrag_id, haus.haus)
            await frei.async_laden()
            self.freischaltung = frei
            freischaltung_api.registrieren(self.hass, frei)
            haus.beschreibung("freischaltung", frei.uebersicht)

            await self._abgleichen()
            frei.beobachten(self._geaendert)

    async def async_trennen(self) -> None:
        """Stop everything before the house or this package stops."""

        async with self._sperre:
            haus = self._anschluss

            if haus is None:
                return

            if self.freischaltung is not None:
                freischaltung_api.abmelden(self.hass, self.eintrag_id)
                haus.beschreibung("freischaltung", None)
                await self.freischaltung.async_beenden()
                self.freischaltung = None

            await self._beenden(NAMEN)

            for abmelden in self._abmelden:
                abmelden()

            self._abmelden = []

            self._anschluss = None
            haus.auffrischen()

    @callback
    def _geaendert(self) -> None:
        """Start or stop modules when a key arrives or is removed."""

        self.hass.async_create_task(
            self._nach_aenderung(), "haus_macht_mit_module_abgleich"
        )

    async def _nach_aenderung(self) -> None:
        async with self._sperre:
            if self._anschluss is not None:
                await self._abgleichen()

    async def _abgleichen(self) -> None:
        """Run exactly the modules which are currently available.

        The handbook always runs, so that an existing one stays readable
        and printable in an emergency, even without a key.
        """

        verbindung = self._anschluss
        frei = self.freischaltung

        if verbindung is None or frei is None:
            return

        haus = verbindung.haus
        offen = {"mappe"} | (set(NAMEN) if frei.frei() else set())

        if self.ansagen is None and "ansagen" in offen:
            self.ansagen = await self._ansagen_starten(haus)

            if self.ansagen is not None:
                self.ansagen.bei_aenderung = haus.auffrischen
                verbindung.beschreibung("ansagen", self.ansagen.beschreiben)

        for name, klasse in (
            ("familie", Familie),
            ("zustand", Hauszustand),
            ("mappe", Mappe),
        ):
            if getattr(self, name) is not None or name not in offen:
                continue

            modul = klasse(self.hass, self.eintrag_id, haus)

            if name == "mappe":
                modul.darf_schreiben = frei.frei

            if not await self._modul_starten(name, modul):
                continue

            setattr(self, name, modul)
            verbindung.beschreibung(name, modul.beschreiben)

            # What an account may open depends on the settings of the modules.
            if name == "familie":
                modul.beobachten(
                    lambda was: was == "einstellungen" and haus.auffrischen()
                )
            elif name == "mappe":
                modul.beobachten(haus.auffrischen)

        await self._beenden(set(NAMEN) - offen)

        if self.ansagen is not None:
            self.ansagen.text.abholungen = (
                self.familie.async_tonnen if self.familie is not None else None
            )

        verbindung.auffrischen()

    async def _ansagen_starten(self, haus: Haus) -> Ansagen | None:
        """Keep the house usable when announcement data is damaged."""

        ansagen = Ansagen(
            self.hass,
            self.eintrag_id,
            haus,
            lambda rechte: rechte.rolle if rechte.aktiv else None,
        )

        try:
            await ansagen.async_laden()
        except AnsagenFehler:
            _LOGGER.exception("Ansagen konnten nicht geladen werden")
            await ansagen.ausloeser.async_beenden()
            return None

        ansagen_api.registrieren(self.hass, ansagen)
        return ansagen

    async def _modul_starten(self, name: str, modul: Any) -> bool:
        """Keep the house usable when the data of one module is damaged."""

        try:
            await modul.async_laden()
        except (FamilienFehler, ZustandFehler, MappenFehler) as err:
            # The message never contains stored content.
            _LOGGER.error(
                "Modul %s konnte nicht geladen werden: %s", name, err
            )
            return False

        if name == "familie":
            familie_api.registrieren(self.hass, modul)
        elif name == "mappe":
            mappe_api.registrieren(self.hass, modul)

        return True

    async def _beenden(self, namen: Collection[str]) -> None:
        """Stop the named modules. Stored data is kept."""

        abmelden = {
            "mappe": mappe_api.abmelden,
            "familie": familie_api.abmelden,
            "ansagen": ansagen_api.abmelden,
        }

        for name in NAMEN:
            modul = getattr(self, name)

            if name not in namen or modul is None:
                continue

            if self._anschluss is not None:
                self._anschluss.beschreibung(name, None)

            if name in abmelden:
                abmelden[name](self.hass, self.eintrag_id)

            await modul.async_beenden()
            setattr(self, name, None)


type ModulEintrag = ConfigEntry[Module]


async def async_setup_entry(hass: HomeAssistant, entry: ModulEintrag) -> bool:
    """Set up the modules, also before the house is ready."""

    daten = hass.data.setdefault(DOMAIN, {})

    if not daten.get("statik_angemeldet"):
        await hass.http.async_register_static_paths(
            [
                StaticPathConfig(
                    STATIK_PFAD,
                    str(Path(__file__).parent / "frontend"),
                    cache_headers=True,
                )
            ]
        )
        daten["statik_angemeldet"] = True

    module = Module(hass, entry.entry_id)
    entry.runtime_data = module

    @callback
    def haus_da() -> None:
        entry.async_create_task(
            hass, module.async_verbinden(), "haus_macht_mit_module_verbinden"
        )

    entry.async_on_unload(bei_start(hass, haus_da))

    try:
        await module.async_verbinden()
    except BaseException:
        await module.async_trennen()
        raise

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ModulEintrag) -> bool:
    """Stop the modules and release the house."""

    await entry.runtime_data.async_trennen()

    return True


async def async_remove_entry(hass: HomeAssistant, entry: ModulEintrag) -> None:
    """Delete the stored data together with the entry."""

    await AnsagenSpeicher(hass, entry.entry_id).async_entfernen()
    await Protokoll(hass, entry.entry_id).async_entfernen()
    await FreischaltungSpeicher(hass, entry.entry_id).async_entfernen()

    for klasse in (Familie, Hauszustand, Mappe):
        await klasse(hass, entry.entry_id, None).async_entfernen()

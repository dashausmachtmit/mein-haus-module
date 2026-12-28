"""Announcement runtime and integration boundary."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from dataclasses import dataclass
from enum import StrEnum

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .ausloeser import Ausloeser
from .protokoll import Protokoll
from .ruhe import Entscheidung, entscheiden
from .speicher import ALARME, AnsagenFehler, AnsagenSpeicher, pruefen
from .sprechen import Sprechen
from .text import Text

DURCHSAGE = "durchsage"


class Rolle(StrEnum):
    VERWALTUNG = "verwaltung"
    ERWACHSEN = "erwachsen"
    KIND = "kind"
    TABLET = "tablet"


@dataclass(frozen=True, slots=True)
class Ziel:
    entity_id: str
    raum_id: str | None


class Ansagen:
    """Coordinate one config entry."""

    def __init__(
        self,
        hass: HomeAssistant,
        eintrag_id: str,
        haus,
        rolle_ermitteln,
    ):
        self.hass = hass
        self.eintrag_id = eintrag_id
        self.haus = haus
        self._rolle_ermitteln = rolle_ermitteln

        self.speicher = AnsagenSpeicher(hass, eintrag_id)
        self.protokoll = Protokoll(hass, eintrag_id)
        self.text = Text(hass)
        self.sprechen = Sprechen(hass)

        self.ausloeser = Ausloeser(
            hass, self.speicher, self.async_automatisch
        )
        self._sperren = defaultdict(asyncio.Lock)
        self._konfiguration = asyncio.Lock()
        self._beendet = False
        # Set by the config entry: tells open views about new settings.
        self.bei_aenderung = None

    def rolle(self, benutzer):
        return self._rolle_ermitteln(self.haus.rechte(benutzer))

    def beschreiben(self, rechte=None):
        """Tell views how to reach this module, without private details."""
        daten = self.speicher.daten or {}
        return {
            "eintrag_id": self.eintrag_id,
            "eingerichtet": bool(daten),
            "ruf": daten.get("kinderruf"),
        }

    async def async_laden(self):
        await self.speicher.async_laden()
        await self.protokoll.async_laden()
        await self.ausloeser.async_anmelden()

    async def async_speichern(self, daten, revision):
        async with self._konfiguration:
            neu = pruefen(daten)
            if revision != self.speicher.revision:
                raise AnsagenFehler("Veraltete Revision")

            await self.ausloeser.async_beenden()
            try:
                ergebnis = await self.speicher.async_ersetzen(neu, revision)
            finally:
                if not self._beendet:
                    await self.ausloeser.async_anmelden()

            if self.bei_aenderung is not None:
                self.bei_aenderung()

            return ergebnis

    def ansage(self, ident):
        daten = self.speicher.daten
        if daten is not None:
            for ansage in daten["ansagen"]:
                if ansage["id"] == ident:
                    return ansage
        raise AnsagenFehler("Ansage nicht gefunden")

    def _ziele(self, ansage):
        if "lautsprecher" in ansage:
            ergebnis = []
            for entity_id in ansage["lautsprecher"]:
                entitaet = self.haus.entitaet(entity_id)
                raum_id = entitaet.raum_id if entitaet else None
                ergebnis.append(Ziel(entity_id, raum_id))
            return ergebnis

        raeume = set(ansage["raeume"])
        ergebnis = []

        for entity_id in self.hass.states.async_entity_ids("media_player"):
            entitaet = self.haus.entitaet(entity_id)
            if entitaet is not None and entitaet.raum_id in raeume:
                ergebnis.append(Ziel(entity_id, entitaet.raum_id))

        return sorted(ergebnis, key=lambda ziel: ziel.entity_id)

    def _kontext(self, ansage):
        entity_id = ansage["ausloeser"].get("entity_id")
        return self.haus.ort(entity_id) if entity_id else {}

    def _letzte(self, ident):
        wert = self.speicher.laufzeit.get(ident, {}).get("letzte")
        return dt_util.parse_datetime(wert) if wert else None

    def _entscheidung(self, ansage, ziel, jetzt, manuell, letzte):
        daten = self.speicher.daten
        if daten is None or self._beendet:
            return Entscheidung(False, "Ansagen sind nicht eingerichtet")

        entscheidung = entscheiden(
            ansage,
            daten,
            ziel.raum_id,
            jetzt,
            letzte,
            manuell=manuell,
        )
        if not entscheidung.erlaubt:
            return entscheidung

        if not self.sprechen.lautsprecher(ziel.entity_id).erreichbar():
            return Entscheidung(False, "Lautsprecher ist nicht erreichbar")

        tts = self.hass.states.get(daten["tts"])
        if tts is None or tts.state == "unavailable":
            return Entscheidung(False, "Sprachdienst ist nicht erreichbar")

        return entscheidung

    async def async_vorschau(self, ansage, *, manuell=False):
        jetzt = dt_util.now()
        text = await self.text.async_bauen(
            ansage, jetzt, self._kontext(ansage)
        )
        letzte = self._letzte(ansage["id"])
        ergebnisse = []

        for ziel in self._ziele(ansage):
            entscheidung = self._entscheidung(
                ansage, ziel, jetzt, manuell, letzte
            )

            if not text:
                entscheidung = Entscheidung(False, "Keine verwertbaren Werte")

            ergebnisse.append({
                "entity_id": ziel.entity_id,
                "raum_id": ziel.raum_id,
                "erlaubt": entscheidung.erlaubt,
                "grund": entscheidung.grund,
            })

        return {
            "text": text,
            "wuerde_sprechen": any(e["erlaubt"] for e in ergebnisse),
            "ziele": ergebnisse,
            "grund": None if ergebnisse else "Kein Lautsprecher gefunden",
        }

    async def async_automatisch(self, ansage):
        return await self._ausfuehren(ansage, manuell=False)

    async def async_manuell(self, ident):
        ansage = self.ansage(ident)

        if ansage["ausloeser"]["art"] in ALARME:
            raise AnsagenFehler("Echte Alarme sind nicht manuell auslösbar")

        return await self._ausfuehren(ansage, manuell=True)

    async def async_durchsage(self, text, lautsprecher, lautstaerke):
        """Speak one free sentence. Quiet hours still apply."""
        daten = self.speicher.daten
        if daten is None:
            raise AnsagenFehler("Zuerst eine Stimme auswählen")

        ansage = pruefen({
            "tts": daten["tts"],
            "ansagen": [{
                "id": DURCHSAGE,
                "name": "Durchsage",
                "ausloeser": {"art": "knopf"},
                "bausteine": [{"art": "satz", "text": text}],
                "lautsprecher": lautsprecher,
                "lautstaerke": lautstaerke,
                "erstellt": dt_util.utcnow().isoformat(),
            }],
        })["ansagen"][0]

        return await self._ausfuehren(ansage, manuell=True, einmalig=True)

    async def _ausfuehren(self, ansage, *, manuell, einmalig=False):
        ident = ansage["id"]

        async with self._sperren[ident]:
            if self._beendet:
                return []

            if not einmalig and self.ansage(ident) != ansage:
                return []

            revision = self.speicher.revision
            daten = self.speicher.daten
            jetzt = dt_util.now()
            letzte = self._letzte(ident)
            alarm = ansage["ausloeser"]["art"] in ALARME
            ziele = self._ziele(ansage)

            if not ziele:
                self.protokoll.eintragen(
                    ansage,
                    "",
                    ansage.get("raeume", []),
                    "geschwiegen",
                    "Kein Lautsprecher gefunden",
                )
                return []

            try:
                async with asyncio.timeout(30):
                    text = await self.text.async_bauen(
                        ansage, jetzt, self._kontext(ansage)
                    )
            except TimeoutError:
                self.protokoll.eintragen(
                    ansage,
                    "",
                    ansage.get("raeume", []),
                    "fehler",
                    "Zeitgrenze beim Erstellen des Textes erreicht",
                )
                return []

            async def einzelnes_ziel(ziel):
                raeume = [ziel.raum_id or ziel.entity_id]

                def pruefung():
                    if self.speicher.revision != revision:
                        return Entscheidung(False, "Konfiguration geändert")
                    return self._entscheidung(
                        ansage, ziel, dt_util.now(), manuell, letzte
                    )

                entscheidung = pruefung()

                if not text:
                    entscheidung = Entscheidung(
                        False, "Keine verwertbaren Werte"
                    )

                if not entscheidung.erlaubt:
                    self.protokoll.eintragen(
                        ansage, text, raeume, "geschwiegen", entscheidung.grund
                    )
                    return {
                        "entity_id": ziel.entity_id,
                        "erfolgreich": False,
                        "grund": entscheidung.grund,
                    }

                ergebnis = await self.sprechen.async_sprechen(
                    ziel.entity_id,
                    text,
                    daten["tts"],
                    ansage["lautstaerke"],
                    alarm=alarm,
                    pruefung=pruefung,
                )

                self.protokoll.eintragen(
                    ansage,
                    text,
                    raeume,
                    "ausgegeben" if ergebnis.erfolgreich else "fehler",
                    ergebnis.grund,
                )
                return {
                    "entity_id": ziel.entity_id,
                    "erfolgreich": ergebnis.erfolgreich,
                    "grund": ergebnis.grund,
                }

            ergebnisse = await asyncio.gather(
                *(einzelnes_ziel(ziel) for ziel in ziele)
            )

            if (
                not einmalig
                and any(e["erfolgreich"] for e in ergebnisse)
                and self.speicher.revision == revision
            ):
                await self.speicher.async_laufzeit_aendern(
                    ident, letzte=dt_util.utcnow().isoformat()
                )

            return ergebnisse

    async def async_beenden(self):
        self._beendet = True
        await self.ausloeser.async_beenden()
        await self.sprechen.async_beenden()
        await self.protokoll.async_beenden()
        await self.speicher.async_beenden()

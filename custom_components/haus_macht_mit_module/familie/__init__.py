"""Provide family calendars, collections and shopping lists."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from copy import deepcopy
from datetime import date, timedelta
from typing import Any
from uuid import uuid4

from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)

from . import muell, termine
from .einkauf import Einkauf
from .speicher import (
    FARBEN,
    FamilienSpeicher,
    Konflikt,
    NichtGefunden,
    Ungueltig,
    Verboten,
    einstellungen_pruefen,
)

_LOGGER = logging.getLogger(__name__)

VORSCHAU_DAUER = 15 * 60


class Familie:
    """Manage one family configuration entry."""

    def __init__(
        self,
        hass: HomeAssistant,
        eintrag_id: str,
        haus: Any,
    ) -> None:
        self.hass = hass
        self.eintrag_id = eintrag_id
        self.haus = haus
        self.speicher = FamilienSpeicher(hass, eintrag_id)

        self.einkauf = Einkauf(
            hass,
            self.speicher,
            haus,
            self._melden,
        )

        self._beobachter: set[Callable[[str], None]] = set()
        self._zustand_abmelden: Callable[[], None] | None = None
        self._zeit_abmelden: Callable[[], None] | None = None
        self._timer: asyncio.TimerHandle | None = None
        self._ausstehend: set[str] = set()
        self._vorschauen: dict[str, dict[str, Any]] = {}
        self._aktiv = False

    @property
    def einstellungen(self) -> dict[str, Any]:
        """Return a detached settings snapshot."""
        self.speicher.bereit()
        return deepcopy(self.speicher.daten["einstellungen"])

    @property
    def revision(self) -> int:
        self.speicher.bereit()
        return self.speicher.daten["revision"]

    async def async_laden(self) -> None:
        """Start storage and listeners."""
        if self._aktiv:
            return

        await self.speicher.async_laden()
        await self.einkauf.async_bereinigen()

        self._aktiv = True
        self._zustand_beobachten()

        self._zeit_abmelden = async_track_time_interval(
            self.hass,
            self._periodisch_bereinigen,
            timedelta(hours=1),
        )

    async def async_beenden(self) -> None:
        """Remove listeners and invalidate previews."""
        self._aktiv = False

        if self._zustand_abmelden is not None:
            self._zustand_abmelden()
            self._zustand_abmelden = None

        if self._zeit_abmelden is not None:
            self._zeit_abmelden()
            self._zeit_abmelden = None

        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

        self._ausstehend.clear()
        self._beobachter.clear()
        self._vorschauen.clear()

        await self.speicher.async_beenden()

    async def async_entfernen(self) -> None:
        """Remove all runtime state and persistent data."""
        await self.async_beenden()
        await self.speicher.async_entfernen()

    async def _periodisch_bereinigen(self, _jetzt: Any) -> None:
        if self._aktiv:
            self._vorschauen_bereinigen()
            await self.einkauf.async_bereinigen()

    def _verwaltung(self, user: Any) -> None:
        rechte = self.haus.rechte(user)
        termine.zugang(rechte)

        if rechte.rolle != "verwaltung" or not rechte.verwaltung:
            raise Verboten("Du darfst die Einstellungen nicht ändern.")

    def beschreiben(self, rechte: Any) -> dict[str, Any]:
        """Describe role-level capabilities without private entity details."""
        self.speicher.bereit()
        aktiv = bool(rechte.aktiv and rechte.rolle in termine.ROLLEN)

        if not aktiv:
            return {
                "eintrag_id": self.eintrag_id,
                "aktiv": False,
            }

        daten = self.speicher.daten["einstellungen"]
        erwachsen = rechte.rolle in termine.ERWACHSENE
        einkauf = termine.sichtbar(rechte, daten["einkauf"])

        return {
            "eintrag_id": self.eintrag_id,
            "aktiv": True,
            "einstellungen_lesen": erwachsen,
            "einstellungen_aendern": bool(
                rechte.rolle == "verwaltung" and rechte.verwaltung
            ),
            "kalender_lesen": any(
                termine.sichtbar(rechte, kalender)
                for kalender in daten["kalender"]
            ),
            "termine_anlegen": erwachsen,
            "muell_lesen": bool(
                daten["muell"]["quelle"] != "aus"
                and termine.sichtbar(rechte, daten["muell"])
            ),
            "einkauf_lesen": einkauf,
            "einkauf_hinzufuegen": einkauf,
            "einkauf_abhaken": einkauf,
            "einkauf_verwalten": einkauf and erwachsen,
        }

    def darf_meldung(self, user: Any, was: str) -> bool:
        """Recheck visibility before delivering a subscription event."""
        if not self._aktiv:
            return False

        rechte = self.haus.rechte(user)
        if not rechte.aktiv or rechte.rolle not in termine.ROLLEN:
            return False

        daten = self.speicher.daten["einstellungen"]

        if was == "einstellungen":
            return rechte.rolle in termine.ERWACHSENE

        if was == "einkauf":
            einkauf = daten["einkauf"]
            return bool(
                termine.sichtbar(rechte, einkauf)
                and (
                    einkauf["quelle"] == "eigen"
                    or termine.darf_lesen(user, einkauf["entity_id"])
                )
            )

        if was == "termine":
            if any(
                termine.sichtbar(rechte, kalender)
                and termine.darf_lesen(user, kalender["entity_id"])
                for kalender in daten["kalender"]
            ):
                return True

            quelle = daten["muell"]
            return bool(
                quelle["quelle"] != "aus"
                and termine.sichtbar(rechte, quelle)
                and (
                    quelle["quelle"] == "datei"
                    or termine.darf_lesen(user, quelle["entity_id"])
                )
            )

        return False

    def einstellungen_lesen(self, user: Any) -> dict[str, Any]:
        """Return settings filtered by entity read permissions."""
        rechte = self.haus.rechte(user)
        termine.zugang(rechte)

        if rechte.rolle not in termine.ERWACHSENE:
            raise Verboten("Du darfst die Einstellungen nicht ansehen.")

        daten = self.einstellungen
        daten["kalender"] = [
            kalender
            for kalender in daten["kalender"]
            if termine.darf_lesen(user, kalender["entity_id"])
        ]

        for bereich in ("muell", "einkauf"):
            quelle = daten[bereich]
            if "entity_id" in quelle and not termine.darf_lesen(
                user,
                quelle["entity_id"],
            ):
                daten[bereich] = {"verfuegbar": False}

        return {
            "revision": self.revision,
            "einstellungen": daten,
            "farben": list(FARBEN),
            "rechte": self.beschreiben(rechte),
        }

    async def async_speichern(
        self,
        user: Any,
        revision: int,
        einstellungen: dict[str, Any],
    ) -> dict[str, int]:
        self._verwaltung(user)
        neu = einstellungen_pruefen(einstellungen)

        async with self.speicher.sperre:
            self.speicher.bereit()
            self._verwaltung(user)

            if type(revision) is not int or revision != self.revision:
                raise Konflikt(
                    "Deine Einstellungen wurden inzwischen geändert. "
                    "Lade sie erneut."
                )

            alt = self.speicher.daten["einstellungen"]
            for konfiguration in (alt, neu):
                entitaeten = {
                    kalender["entity_id"]
                    for kalender in konfiguration["kalender"]
                }
                for bereich in ("muell", "einkauf"):
                    quelle = konfiguration[bereich]
                    if "entity_id" in quelle:
                        entitaeten.add(quelle["entity_id"])

                if not all(
                    termine.darf_lesen(user, entity_id)
                    for entity_id in entitaeten
                ):
                    raise Verboten(
                        "Du brauchst Leserechte für alle betroffenen Entitäten."
                    )

            snapshot = deepcopy(self.speicher.daten)
            snapshot["einstellungen"] = neu
            snapshot["revision"] += 1

            if alt["muell"]["tonnen"] != neu["muell"]["tonnen"]:
                for abholung in snapshot["abholungen"]:
                    abholung["tonne"] = muell.tonne_finden(
                        abholung["titel"],
                        neu["muell"]["tonnen"],
                    )

            await self.speicher.async_schreiben(snapshot)
            self._vorschauen.clear()
            self._zustand_beobachten()

        self._melden("einstellungen")
        self._melden("termine")
        self._melden("einkauf")
        return {"revision": self.revision}

    async def async_woche(
        self,
        user: Any,
        ab: date,
        tage: int = 7,
    ) -> dict[str, Any]:
        rechte = self.haus.rechte(user)
        termine.zugang(rechte)
        einstellungen = self.einstellungen
        revision = self.revision

        ergebnis = await termine.async_woche(
            self.hass,
            user,
            rechte,
            einstellungen["kalender"],
            ab,
            tage,
        )

        quelle = einstellungen["muell"]
        darf_muell = bool(
            quelle["quelle"] != "aus"
            and termine.sichtbar(rechte, quelle)
            and (
                quelle["quelle"] == "datei"
                or termine.darf_lesen(user, quelle["entity_id"])
            )
        )

        if darf_muell:
            try:
                abholungen = await muell.async_abholungen(
                    self.hass,
                    quelle,
                    self.speicher.daten["abholungen"],
                    ab,
                    tage,
                    user,
                )
                tage_nach_datum = {
                    tag["datum"]: tag for tag in ergebnis["tage"]
                }
                for tag in ergebnis["tage"]:
                    tag["abholungen"] = []

                tonnen = {t["kennung"]: t for t in quelle["tonnen"]}
                for abholung in abholungen:
                    tonne = tonnen.get(abholung["tonne"])
                    tage_nach_datum[abholung["datum"]]["abholungen"].append(
                        {
                            **abholung,
                            "name": tonne["name"] if tonne else abholung["titel"],
                            "farbe": tonne["farbe"] if tonne else "grau",
                        }
                    )

                ergebnis["ablauf"] = self.ablauf()

            except muell.FamilienFehler:
                ergebnis["fehler"].append(
                    {
                        "kalender": "muell",
                        "grund": "Du kannst den Müllkalender gerade nicht laden.",
                    }
                )

        aktuell = self.haus.rechte(user)
        termine.zugang(aktuell)

        if revision != self.revision or aktuell.rolle != rechte.rolle:
            raise Konflikt("Deine Berechtigungen oder Einstellungen haben sich geändert.")

        for kalender in einstellungen["kalender"]:
            entity_id = kalender["entity_id"]
            if not termine.darf_lesen(user, entity_id):
                for tag in ergebnis["tage"]:
                    tag["termine"] = [
                        termin
                        for termin in tag["termine"]
                        if termin["kalender"] != entity_id
                    ]
                ergebnis["fehler"] = [
                    fehler
                    for fehler in ergebnis["fehler"]
                    if fehler["kalender"] != entity_id
                ]

        if (
            darf_muell
            and quelle["quelle"] == "kalender"
            and not termine.darf_lesen(user, quelle["entity_id"])
        ):
            raise Verboten("Du darfst den Müllkalender nicht mehr lesen.")

        ergebnis["kalender"] = [
            {schluessel: k[schluessel] for schluessel in ("entity_id", "name", "farbe")}
            for k in einstellungen["kalender"]
            if termine.sichtbar(aktuell, k)
            and termine.darf_lesen(user, k["entity_id"])
        ]

        return ergebnis

    async def async_termin_anlegen(
        self,
        user: Any,
        **daten: Any,
    ) -> dict[str, bool]:
        ergebnis = await termine.async_termin_anlegen(
            self.hass,
            user,
            self.haus.rechte(user),
            self.einstellungen["kalender"],
            **daten,
        )
        self._melden("termine")
        return ergebnis

    def _vorschauen_bereinigen(self) -> None:
        jetzt = self.hass.loop.time()
        self._vorschauen = {
            kennung: daten
            for kennung, daten in self._vorschauen.items()
            if daten["gueltig_bis"] > jetzt
        }

    async def async_muell_vorschau(
        self,
        user: Any,
        text: str,
    ) -> dict[str, Any]:
        self._verwaltung(user)

        revision = self.revision
        tonnen = self.einstellungen["muell"]["tonnen"]

        ergebnis, abholungen = await self.hass.async_add_executor_job(
            muell.importieren,
            text,
            tonnen,
            termine.zeitzone(self.hass),
            muell.heute_lokal(self.hass),
        )

        self._verwaltung(user)

        if revision != self.revision:
            raise Konflikt("Erstelle die Vorschau mit den neuen Einstellungen.")

        self._vorschauen_bereinigen()

        for kennung in list(self._vorschauen):
            if self._vorschauen[kennung]["user_id"] == user.id:
                del self._vorschauen[kennung]

        if len(self._vorschauen) >= 20:
            raise Ungueltig("Versuche die Vorschau in einigen Minuten erneut.")

        kennung = uuid4().hex
        self._vorschauen[kennung] = {
            "user_id": user.id,
            "revision": revision,
            "gueltig_bis": self.hass.loop.time() + VORSCHAU_DAUER,
            "abholungen": abholungen,
        }

        return {
            **ergebnis,
            "vorschau_id": kennung,
            "revision": revision,
        }

    async def async_muell_uebernehmen(
        self,
        user: Any,
        vorschau_id: str,
        revision: int,
    ) -> dict[str, Any]:
        self._verwaltung(user)

        async with self.speicher.sperre:
            self.speicher.bereit()
            self._verwaltung(user)
            self._vorschauen_bereinigen()

            if type(revision) is not int or revision != self.revision:
                raise Konflikt("Erstelle deine Vorschau erneut.")

            vorschau = self._vorschauen.get(vorschau_id)
            if vorschau is None or vorschau["user_id"] != user.id:
                raise NichtGefunden("Erstelle zuerst eine neue Vorschau.")

            if vorschau["revision"] != revision:
                raise Konflikt("Deine Vorschau ist nicht mehr aktuell.")

            if not vorschau["abholungen"]:
                raise Ungueltig(
                    "Du kannst keinen leeren Müllkalender übernehmen."
                )

            snapshot = deepcopy(self.speicher.daten)
            snapshot["abholungen"] = deepcopy(vorschau["abholungen"])
            snapshot["einstellungen"]["muell"]["quelle"] = "datei"
            snapshot["einstellungen"]["muell"].pop("entity_id", None)
            snapshot["revision"] += 1

            await self.speicher.async_schreiben(snapshot)
            self._vorschauen.clear()
            self._zustand_beobachten()

        self._melden("einstellungen")
        self._melden("termine")

        return {
            "revision": self.revision,
            "anzahl": len(snapshot["abholungen"]),
            "ablauf": self.ablauf(),
        }

    def ablauf(self) -> str | None:
        self.speicher.bereit()
        if self.speicher.daten["einstellungen"]["muell"]["quelle"] != "datei":
            return None

        return muell.ablauf(
            self.speicher.daten["abholungen"],
            muell.heute_lokal(self.hass),
        )

    async def async_abholungen(
        self,
        ab: date,
        tage: int,
    ) -> list[dict[str, str]]:
        """Read collections for trusted internal consumers."""
        return await muell.async_abholungen(
            self.hass,
            self.einstellungen["muell"],
            self.speicher.daten["abholungen"],
            ab,
            tage,
        )

    async def async_tonnen(self, tag: date) -> list[str]:
        """Name the bins of one day for spoken announcements."""
        namen = {
            tonne["kennung"]: tonne["name"]
            for tonne in self.einstellungen["muell"]["tonnen"]
        }
        try:
            abholungen = await self.async_abholungen(tag, 1)
        except muell.FamilienFehler:
            return []
        return [
            namen.get(abholung["tonne"], abholung["titel"])
            for abholung in abholungen
        ]

    async def async_morgen(self) -> list[dict[str, str]]:
        morgen = muell.heute_lokal(self.hass) + timedelta(days=1)
        return await self.async_abholungen(morgen, 1)

    async def async_einkauf(self, user: Any) -> list[dict[str, Any]]:
        return await self.einkauf.async_liste(user)

    async def async_einkauf_tun(
        self,
        user: Any,
        operation: str,
        **daten: Any,
    ) -> dict[str, Any]:
        return await self.einkauf.async_tun(user, operation, **daten)

    @callback
    def beobachten(
        self,
        funktion: Callable[[str], None],
    ) -> Callable[[], None]:
        """Register an idempotent change subscription."""
        self._beobachter.add(funktion)

        @callback
        def abmelden() -> None:
            self._beobachter.discard(funktion)

        return abmelden

    @callback
    def _zustand_beobachten(self) -> None:
        if self._zustand_abmelden is not None:
            self._zustand_abmelden()
            self._zustand_abmelden = None

        if not self._aktiv:
            return

        daten = self.speicher.daten["einstellungen"]
        entitaeten = {k["entity_id"] for k in daten["kalender"]}

        for bereich in ("muell", "einkauf"):
            quelle = daten[bereich]
            if "entity_id" in quelle:
                entitaeten.add(quelle["entity_id"])

        if entitaeten:
            self._zustand_abmelden = async_track_state_change_event(
                self.hass,
                list(entitaeten),
                self._zustand_geaendert,
            )

    @callback
    def _zustand_geaendert(self, ereignis: Event) -> None:
        if ereignis.event_type != EVENT_STATE_CHANGED:
            return

        entity_id = ereignis.data["entity_id"]
        daten = self.speicher.daten["einstellungen"]

        if entity_id == daten["einkauf"].get("entity_id"):
            self._melden("einkauf")
        else:
            self._melden("termine")

    @callback
    def _melden(self, was: str) -> None:
        if not self._aktiv or not self._beobachter:
            return

        self._ausstehend.add(was)
        if self._timer is None:
            self._timer = self.hass.loop.call_later(2, self._senden)

    @callback
    def _senden(self) -> None:
        self._timer = None
        ausstehend = sorted(self._ausstehend)
        self._ausstehend.clear()

        if not self._aktiv:
            return

        for was in ausstehend:
            for funktion in tuple(self._beobachter):
                try:
                    funktion(was)
                except Exception:
                    _LOGGER.exception("Family change listener failed")

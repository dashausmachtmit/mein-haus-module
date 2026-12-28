"""Provide a local family handbook.

Access restrictions apply to Home Assistant accounts.
Host administrators and anyone with access to storage or backups
can read the underlying data.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress
from copy import deepcopy
from datetime import timedelta

from homeassistant.components import persistent_notification
from homeassistant.core import callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from . import freigabe as fg
from . import papier, vorschlaege
from .speicher import (
    Fehler,
    Speicher,
    auswahl,
    eintrag,
    eintrag_id,
    inhalt,
    kennung,
    leer,
    liste,
    objekt,
    quelle,
    ungueltig,
    wahrheit,
    zahl,
    zeit,
)

BESITZERBEFEHLE = {
    "eintrag",
    "vorschlaege",
    "vorschlag_antwort",
    "luecken",
    "anfrage_antwort",
    "durchgesehen",
    "verlauf",
}

HINWEISE = {
    "anfrage": (
        "Jemand möchte den vertraulichen Teil deiner Mappe öffnen. "
        "Antworte in „Mein Haus“ unter „Wenn ich ausfalle“. "
        "Ohne Antwort öffnet er sich nach der Wartezeit."
    ),
    "durchsicht": (
        "Schau deine Mappe wieder durch. "
        "Stimmen Geräte, Orte und Verträge noch?"
    ),
}

FELDER = {
    "ansehen": set(),
    "speichern": {
        "revision",
        "inhalt",
        "besitzer",
        "vertrauen",
        "wartezeit",
        "durchsicht_monate",
        "bestaetigt",
        "uebernehmen",
    },
    "eintrag": {"revision", "aktion", "eintrag", "id", "bestaetigt"},
    "vorschlaege": set(),
    "vorschlag_antwort": {"revision", "kennung", "aktion"},
    "luecken": set(),
    "probe": {"revision", "id", "ergebnis"},
    "anfragen": {"revision"},
    "anfrage_antwort": {"revision", "aktion", "user_id"},
    "papier": {"umfang", "gedruckt", "revision"},
    "durchgesehen": {"revision"},
    "verlauf": set(),
    "abo": set(),
}


class Mappe:
    """Coordinate authorization, persistence and reminders."""

    def __init__(self, hass, eintrag_id: str, haus) -> None:
        self.hass = hass
        self.eintrag_id = kennung(eintrag_id)
        self.haus = haus

        # Reading, printing and access rights stay available without a key.
        self.darf_schreiben: Callable[[], bool] = lambda: True

        self._speicher = Speicher(hass, eintrag_id)
        self._daten = leer()
        self._sperre = asyncio.Lock()

        self._beobachter: set[Callable] = set()
        self._erinnerungen: set[Callable] = set()

        self._timer = None
        self._aktiv = False
        self._letzte: tuple | None = None

    async def async_laden(self) -> None:
        """Load state before accepting commands."""
        async with self._sperre:
            if self._aktiv:
                return

            self._daten = await self._speicher.async_laden()

            if self._daten["besitzer"]:
                neu = deepcopy(self._daten)
                jetzt = dt_util.utcnow()

                if fg.neustart(neu, jetzt):
                    await self._schreiben(neu, jetzt)

            self._aktiv = True

            self._timer = async_track_time_interval(
                self.hass,
                self._zeitpruefung,
                timedelta(minutes=5),
            )

        await self.async_pruefen()

    async def async_beenden(self) -> None:
        """Stop timers and release subscriptions."""
        async with self._sperre:
            self._aktiv = False

            if self._timer is not None:
                self._timer()
                self._timer = None

            self._beobachter.clear()
            self._erinnerungen.clear()

    async def async_entfernen(self) -> None:
        """Delete the backing store explicitly."""
        await self.async_beenden()

        async with self._sperre:
            await self._speicher.async_entfernen()
            self._daten = leer()

            for art in ("anfrage", "durchsicht"):
                self._meldung_entfernen(art)

    @callback
    def beobachten(self, funktion: Callable) -> Callable:
        """Subscribe to content-free change events."""
        self._beobachter.add(funktion)
        return lambda: self._beobachter.discard(funktion)

    @callback
    def bei_erinnerung(self, funktion: Callable) -> Callable:
        """Subscribe to owner-specific reminder metadata."""
        self._erinnerungen.add(funktion)
        return lambda: self._erinnerungen.discard(funktion)

    @callback
    def _melden(self) -> None:
        """Notify listeners after a successful commit."""
        for funktion in tuple(self._beobachter):
            with suppress(Exception):
                funktion()

    @callback
    def _meldung_entfernen(self, art: str) -> None:
        """Dismiss a generic persistent notification."""
        with suppress(Exception):
            persistent_notification.async_dismiss(
                self.hass,
                f"haus_macht_mit_mappe_{self.eintrag_id}_{art}",
            )

    @callback
    def _erinnern(self, art: str) -> None:
        """Send generic notifications without private details."""
        besitzer = self._daten["besitzer"]

        if not besitzer:
            return

        with suppress(Exception):
            persistent_notification.async_create(
                self.hass,
                HINWEISE[art],
                title="Wenn ich ausfalle",
                notification_id=(
                    f"haus_macht_mit_mappe_{self.eintrag_id}_{art}"
                ),
            )

        for funktion in tuple(self._erinnerungen):
            with suppress(Exception):
                funktion(
                    {
                        "art": art,
                        "user_id": besitzer,
                        "eintrag_id": self.eintrag_id,
                    }
                )

    @callback
    def beschreiben(self, rechte) -> dict:
        """Return a minimal account-aware summary."""
        uid = getattr(rechte, "user_id", None)
        daten = self._daten
        # Without a key only an existing handbook is shown.
        sichtbar = (
            self._aktiv
            and fg.erlaubt(rechte)
            and (self.darf_schreiben() or daten["besitzer"] is not None)
        )
        eigentuemer = sichtbar and fg.besitzer(daten, uid, rechte)

        ergebnis = {
            "eintrag_id": self.eintrag_id,
            "darf_ansehen": sichtbar,
            "darf_aendern": bool(
                eigentuemer
                or (
                    sichtbar
                    and daten["besitzer"] is None
                    and fg.verwaltung(rechte)
                )
            ),
            "offene_anfrage": False,
            "nur_lesen": not self.darf_schreiben(),
        }

        anfrage = daten["anfrage"]

        if sichtbar and anfrage and (
            eigentuemer or anfrage["user_id"] == uid
        ):
            ergebnis["offene_anfrage"] = True

        if eigentuemer:
            ergebnis["offene_luecken"] = len(
                vorschlaege.luecken(daten)["offen"]
            )

        return ergebnis

    async def _konto(self, uid: str):
        """Resolve the actual current Home Assistant user."""
        user = await self.hass.auth.async_get_user(uid)

        if user is None or not user.is_active:
            return None

        return user

    async def _rechte(self, uid: str):
        """Resolve live account roles."""
        user = await self._konto(uid)

        if user is None:
            return None

        return self.haus.rechte(user)

    async def _uebernahme_moeglich(self) -> bool:
        """Allow recovery only for missing or inactive owners."""
        uid = self._daten["besitzer"]
        return bool(uid and await self._konto(uid) is None)

    async def _schreiben(self, neu: dict, jetzt) -> None:
        """Publish only successfully persisted state."""
        neu["revision"] = self._daten["revision"] + 1
        fg.fortschreiben(neu, jetzt)

        await self._speicher.async_speichern(neu)

        vorher = self._daten
        self._daten = neu

        if vorher["anfrage"] and not neu["anfrage"]:
            self._meldung_entfernen("anfrage")

        self._melden()

    async def _zeitpruefung(self, _jetzt) -> None:
        """Run the periodic deadline check."""
        with suppress(Fehler):
            await self.async_pruefen()

    async def async_pruefen(self) -> None:
        """Process persisted deadlines under the common lock."""
        async with self._sperre:
            if not self._aktiv or not self._daten["besitzer"]:
                return

            neu = deepcopy(self._daten)
            jetzt = dt_util.utcnow()

            aktiv = True
            # A clock that jumped ahead must not open anything early.
            geaendert = self._uhr_vorgesprungen(jetzt) and fg.neustart(
                neu, jetzt
            )
            anfrage = neu["anfrage"]

            if anfrage:
                aktiv = fg.erlaubt(
                    await self._rechte(anfrage["user_id"])
                )

            for uid in list(neu["freigegeben"]):
                if not fg.erlaubt(await self._rechte(uid)):
                    neu["freigegeben"].remove(uid)
                    fg.protokoll(
                        neu,
                        "system",
                        "zurueckgenommen",
                        jetzt,
                        uid,
                    )
                    geaendert = True

            wechsel, erinnerungen = fg.pruefen(
                neu,
                jetzt,
                ziel_aktiv=aktiv,
            )

            if wechsel or geaendert:
                await self._schreiben(neu, jetzt)

            for art in erinnerungen:
                self._erinnern(art)

    def _uhr_vorgesprungen(self, jetzt) -> bool:
        """Compare the wall clock with the steady clock."""
        stetig = self.hass.loop.time()
        letzte, self._letzte = self._letzte, (jetzt, stetig)

        return letzte is not None and (
            jetzt - letzte[0] - timedelta(seconds=stetig - letzte[1])
            > timedelta(minutes=30)
        )

    def _sichtbar(self, uid: str, rechte) -> list[dict]:
        """Filter before returning any entry."""
        alles = fg.vollzugriff(self._daten, uid, rechte)

        return [
            deepcopy(e)
            for e in self._daten["inhalt"]["eintraege"]
            if alles or not e["vertraulich"]
        ]

    async def _ansehen(self, uid: str, rechte) -> dict:
        """Construct an explicit disclosure view."""
        daten = self._daten
        dokument = daten["inhalt"]
        eigentuemer = fg.besitzer(daten, uid, rechte)
        alles = fg.vollzugriff(daten, uid, rechte)

        sichtbar = self._sichtbar(uid, rechte)

        ansicht = {
            "eintraege": sichtbar,
            "personen": deepcopy(dokument["personen"]),
            "erste_schritte": list(dokument["erste_schritte"]),
        }

        if alles:
            for feld in (
                "passwort_ort",
                "papier_ort",
                "nachricht",
                "sicherung_geprueft_am",
            ):
                ansicht[feld] = dokument[feld]

        ergebnis = {
            "eintrag_id": self.eintrag_id,
            "revision": daten["revision"],
            "inhalt": ansicht,
            "vertraulicher_teil": any(
                e["vertraulich"] for e in dokument["eintraege"]
            )
            or any(
                dokument[f]
                for f in (
                    "passwort_ort",
                    "papier_ort",
                    "nachricht",
                    "sicherung_geprueft_am",
                )
            ),
            "darf_aendern": eigentuemer
            or (daten["besitzer"] is None and fg.verwaltung(rechte)),
            "vollzugriff": alles,
            "darf_anfragen": (
                uid in daten["vertrauen"]
                and not alles
                and daten["anfrage"] is None
            ),
            "offene_anfrage": None,
            "proben": {
                e["id"]: {
                    "am": daten["proben"][e["id"]]["am"],
                    "ergebnis": daten["proben"][e["id"]]["ergebnis"],
                }
                for e in sichtbar
                if e["id"] in daten["proben"]
            },
        }

        anfrage = daten["anfrage"]

        if anfrage and (eigentuemer or anfrage["user_id"] == uid):
            ergebnis["offene_anfrage"] = {
                "gestellt_am": anfrage["gestellt_am"],
                "faellig_am": anfrage["faellig_am"],
            }

            if eigentuemer:
                ergebnis["offene_anfrage"]["user_id"] = anfrage["user_id"]

        if eigentuemer:
            ergebnis.update(
                {
                    "besitzer": uid,
                    "vertrauen": list(daten["vertrauen"]),
                    "freigegeben": list(daten["freigegeben"]),
                    "wartezeit": daten["wartezeit"],
                    "durchsicht_monate": daten["durchsicht_monate"],
                    "durchgesehen_am": daten["durchgesehen_am"],
                    "papier_am": daten["papier_am"],
                    "geaendert_am": daten["geaendert_am"],
                    "sicherheitshinweis": (
                        "Wer die Dateien oder Sicherungen von Home Assistant "
                        "lesen kann, kann auch diese Mappe lesen."
                    ),
                }
            )

        if fg.verwaltung(rechte) and not eigentuemer:
            ergebnis["darf_uebernehmen"] = await self._uebernahme_moeglich()

        return ergebnis

    @staticmethod
    def _revision(daten: dict, anfrage: dict) -> None:
        """Reject stale or missing revisions."""
        revision = zahl(
            anfrage.get("revision"),
            0,
            2**63 - 1,
            "Revision",
        )

        if revision != daten["revision"]:
            raise fg.konflikt()

    @staticmethod
    def _proben_bereinigen(alt: dict, neu: dict) -> None:
        """Expire probes when instructions change."""
        vorher = {
            e["id"]: e["von_hand"]
            for e in alt["inhalt"]["eintraege"]
        }

        neu["proben"] = {
            e["id"]: neu["proben"][e["id"]]
            for e in neu["inhalt"]["eintraege"]
            if e["id"] in neu["proben"]
            and vorher.get(e["id"]) == e["von_hand"]
        }

    @staticmethod
    def _wechsel(neu: dict, ziel: str) -> None:
        """Reset delegated access when ownership changes."""
        neu["besitzer"] = ziel
        neu["vertrauen"] = []
        neu["freigegeben"] = []
        neu["anfrage"] = None
        neu["abgelehnt"] = {}

    async def _speichern(
        self,
        neu: dict,
        uid: str,
        rechte,
        anfrage: dict,
        jetzt,
    ) -> None:
        """Save content or perform an explicit ownership transfer."""
        bisher = self._daten
        erster = bisher["besitzer"] is None
        eigentuemer = fg.besitzer(bisher, uid, rechte)

        if not fg.verwaltung(rechte):
            raise fg.verboten()

        uebernehmen = wahrheit(
            anfrage.get("uebernehmen", False),
            "Übernahme",
        )

        if not erster and not eigentuemer:
            if not uebernehmen or not await self._uebernahme_moeglich():
                raise fg.verboten()

            if set(anfrage) != {"revision", "uebernehmen"}:
                raise ungueltig("Übernahme")

            self._revision(bisher, anfrage)
            self._wechsel(neu, uid)
            fg.protokoll(neu, uid, "uebernommen", jetzt, bisher["besitzer"])
            return

        if uebernehmen:
            raise ungueltig("Übernahme")

        self._revision(bisher, anfrage)

        ziel = kennung(anfrage.get("besitzer", uid), "Besitzer")

        if erster and ziel != uid:
            raise fg.verboten()

        if ziel != uid:
            if not fg.verwaltung(await self._rechte(ziel)):
                raise ungueltig("Besitzer")

            if set(anfrage) != {"revision", "besitzer"}:
                raise ungueltig("Besitzerwechsel")

            self._wechsel(neu, ziel)
            fg.protokoll(neu, uid, "besitzer_gewechselt", jetzt, ziel)
            return

        bestaetigt = wahrheit(
            anfrage.get("bestaetigt", False),
            "Bestätigung",
        )

        dokument = inhalt(
            anfrage.get("inhalt"),
            bisher["inhalt"],
            jetzt,
            bestaetigt=bestaetigt,
        )

        if erster:
            neu["besitzer"] = uid
            neu["durchgesehen_am"] = zeit(jetzt)
            neu["bestand"] = vorschlaege.bestand(self.hass)

        vertrauen = liste(
            anfrage.get("vertrauen", neu["vertrauen"]),
            1000,
            "Vertrauenspersonen",
        )

        neue_konten = []

        for konto in vertrauen:
            konto = kennung(konto, "Vertrauensperson")

            if konto == uid or konto in neue_konten:
                raise ungueltig("Vertrauensperson")

            if not fg.erlaubt(await self._rechte(konto)):
                raise ungueltig("Vertrauensperson")

            neue_konten.append(konto)

        if neue_konten != neu["vertrauen"]:
            fg.protokoll(neu, uid, "vertrauen_geaendert", jetzt)

            for konto in list(neu["freigegeben"]):
                if konto not in neue_konten:
                    neu["freigegeben"].remove(konto)
                    fg.protokoll(
                        neu,
                        uid,
                        "zurueckgenommen",
                        jetzt,
                        konto,
                    )

            if (
                neu["anfrage"]
                and neu["anfrage"]["user_id"] not in neue_konten
            ):
                fg.protokoll(
                    neu,
                    uid,
                    "anfrage_beendet",
                    jetzt,
                    neu["anfrage"]["user_id"],
                )
                neu["anfrage"] = None

            neu["vertrauen"] = neue_konten

        neu["wartezeit"] = zahl(
            anfrage.get("wartezeit", neu["wartezeit"]),
            1,
            30,
            "Wartezeit",
        )

        neu["durchsicht_monate"] = auswahl(
            anfrage.get("durchsicht_monate", neu["durchsicht_monate"]),
            (3, 6, 12),
            "Durchsicht",
        )

        if erster or dokument != bisher["inhalt"]:
            neu["geaendert_am"] = zeit(jetzt)
            neu["papier_am"] = None

        neu["inhalt"] = dokument
        self._proben_bereinigen(bisher, neu)

        fg.protokoll(
            neu,
            uid,
            "angelegt" if erster else "gespeichert",
            jetzt,
        )

    def _eintrag(
        self,
        neu: dict,
        uid: str,
        anfrage: dict,
        jetzt,
    ) -> str:
        """Apply one item operation under the shared lock."""
        aktion = auswahl(
            anfrage.get("aktion"),
            ("anlegen", "aendern", "loeschen"),
            "Aktion",
        )

        eintraege = neu["inhalt"]["eintraege"]
        alt = None

        if aktion != "anlegen":
            ident = eintrag_id(anfrage.get("id"))
            alt = next((e for e in eintraege if e["id"] == ident), None)

            if alt is None:
                raise Fehler("not_found", "Der Eintrag wurde nicht gefunden.")

        if aktion == "loeschen":
            eintraege.remove(alt)
            ident = alt["id"]
            ereignis = "eintrag_geloescht"

        else:
            if alt is None and len(eintraege) >= 300:
                raise ungueltig("Einträge")

            wert = eintrag(
                anfrage.get("eintrag"),
                jetzt,
                alt=alt,
                bestaetigt=wahrheit(
                    anfrage.get("bestaetigt", False),
                    "Bestätigung",
                ),
            )

            ident = wert["id"]

            if alt is None:
                eintraege.append(wert)
            else:
                eintraege[eintraege.index(alt)] = wert

            ereignis = "eintrag_gespeichert"

        neu["geaendert_am"] = zeit(jetzt)
        neu["papier_am"] = None

        self._proben_bereinigen(self._daten, neu)
        fg.protokoll(neu, uid, ereignis, jetzt, ident)

        return ident

    async def _vorschlag_antwort(
        self,
        neu: dict,
        uid: str,
        anfrage: dict,
        jetzt,
    ) -> None:
        """Resolve a suggestion from fresh inventory."""
        aktion = auswahl(
            anfrage.get("aktion"),
            ("annehmen", "ablehnen"),
            "Aktion",
        )

        ident = kennung(anfrage.get("kennung"))

        gefunden = vorschlaege.offen(
            neu,
            await vorschlaege.sammeln(self.hass),
        )

        vorschlag = next(
            (
                v
                for v in gefunden
                if quelle(v["herkunft"]) == ident
            ),
            None,
        )

        if vorschlag is None:
            raise Fehler(
                "not_found",
                "Der Vorschlag ist nicht mehr verfügbar.",
            )

        neu["ignoriert"].append(ident)

        if aktion == "annehmen":
            if len(neu["inhalt"]["eintraege"]) >= 300:
                raise ungueltig("Einträge")

            wert = eintrag(
                vorschlag,
                jetzt,
                entdeckt=vorschlag["herkunft"],
            )

            neu["inhalt"]["eintraege"].append(wert)
            neu["geaendert_am"] = zeit(jetzt)
            neu["papier_am"] = None

            fg.protokoll(
                neu,
                uid,
                "vorschlag_angenommen",
                jetzt,
                wert["id"],
            )
        else:
            fg.protokoll(neu, uid, "vorschlag_abgelehnt", jetzt)

    async def async_befehl(
        self,
        uid: str,
        befehl: str,
        anfrage: dict,
    ) -> dict:
        """Authorize and serialize all WebSocket operations."""
        async with self._sperre:
            if not self._aktiv:
                raise Fehler("not_found", "Die Mappe ist nicht verfügbar.")

            rechte = await self._rechte(uid)

            if not fg.erlaubt(rechte):
                raise fg.verboten()

            daten = self._daten
            eigentuemer = fg.besitzer(daten, uid, rechte)

            if befehl not in FELDER:
                raise Fehler("not_found", "Die Funktion wurde nicht gefunden.")

            if befehl in BESITZERBEFEHLE and not eigentuemer:
                raise fg.verboten()

            if befehl == "speichern" and not fg.verwaltung(rechte):
                raise fg.verboten()

            if befehl == "anfragen" and uid not in daten["vertrauen"]:
                raise fg.verboten()

            anfrage = objekt(anfrage, FELDER[befehl], "Anfrage")

            if not self.darf_schreiben() and (
                befehl in {"eintrag", "vorschlag_antwort"}
                or (
                    befehl == "speichern"
                    and (
                        daten["besitzer"] is None
                        or anfrage.get("inhalt", daten["inhalt"])
                        != daten["inhalt"]
                    )
                )
            ):
                raise Fehler(
                    "unauthorized",
                    "Ohne Schlüssel kannst du die Mappe lesen und drucken, "
                    "aber nicht ändern.",
                )

            if befehl == "ansehen":
                return await self._ansehen(uid, rechte)

            if befehl == "abo":
                return {}

            if befehl == "verlauf":
                return {
                    "revision": daten["revision"],
                    "verlauf": deepcopy(daten["verlauf"]),
                }

            if befehl == "luecken":
                return {
                    "revision": daten["revision"],
                    **vorschlaege.luecken(daten),
                }

            if befehl == "vorschlaege":
                gefunden = await vorschlaege.sammeln(self.hass)

                return {
                    "revision": daten["revision"],
                    "vorschlaege": [
                        {**v, "kennung": quelle(v["herkunft"])}
                        for v in vorschlaege.offen(daten, gefunden)
                    ],
                    "veraendert": vorschlaege.veraendert(
                        self.hass,
                        daten,
                        vorschlaege.bestand(self.hass),
                    ),
                }

            jetzt = dt_util.utcnow()
            neu = deepcopy(daten)
            ergebnis = {}

            if befehl == "papier":
                umfang = auswahl(
                    anfrage.get("umfang", "haus"),
                    ("haus", "alles"),
                    "Umfang",
                )

                if umfang == "alles" and not fg.vollzugriff(daten, uid, rechte):
                    raise fg.verboten()

                gedruckt = wahrheit(
                    anfrage.get("gedruckt", False),
                    "Druckbestätigung",
                )

                ausdruck = papier.erstellen(daten, umfang)

                if not gedruckt:
                    return {
                        "revision": daten["revision"],
                        "papier": ausdruck,
                    }

                if not eigentuemer or umfang != "alles":
                    raise fg.verboten()

                self._revision(daten, anfrage)
                neu["papier_am"] = zeit(jetzt)
                fg.protokoll(neu, uid, "papier_erstellt", jetzt)
                ergebnis["papier"] = ausdruck

            elif befehl == "speichern":
                await self._speichern(neu, uid, rechte, anfrage, jetzt)

            else:
                if daten["besitzer"] is None:
                    raise fg.verboten()

                self._revision(daten, anfrage)

                if befehl == "eintrag":
                    ergebnis["id"] = self._eintrag(
                        neu,
                        uid,
                        anfrage,
                        jetzt,
                    )

                elif befehl == "vorschlag_antwort":
                    await self._vorschlag_antwort(
                        neu,
                        uid,
                        anfrage,
                        jetzt,
                    )

                elif befehl == "probe":
                    ident = eintrag_id(anfrage.get("id"))

                    if not any(
                        e["id"] == ident for e in self._sichtbar(uid, rechte)
                    ):
                        raise Fehler(
                            "not_found",
                            "Der Eintrag wurde nicht gefunden.",
                        )

                    neu["proben"][ident] = {
                        "ergebnis": auswahl(
                            anfrage.get("ergebnis"),
                            ("klappt", "klappt_nicht"),
                            "Probe",
                        ),
                        "am": zeit(jetzt),
                        "user_id": uid,
                    }

                    fg.protokoll(neu, uid, "probe", jetzt, ident)

                elif befehl == "anfragen":
                    fg.anfragen(neu, uid, jetzt)

                    neu["anfrage"]["erinnert_am"] = zeit(jetzt)
                    fg.protokoll(neu, "system", "erinnert", jetzt, uid)

                elif befehl == "anfrage_antwort":
                    ziel = kennung(anfrage.get("user_id"))

                    if (
                        anfrage.get("aktion") == "freigeben"
                        and not fg.erlaubt(await self._rechte(ziel))
                    ):
                        raise fg.verboten()

                    fg.antworten(
                        neu,
                        uid,
                        anfrage.get("aktion"),
                        ziel,
                        jetzt,
                    )

                elif befehl == "durchgesehen":
                    neu["durchgesehen_am"] = zeit(jetzt)
                    neu["durchsicht_erinnert_am"] = None
                    neu["bestand"] = vorschlaege.bestand(self.hass)
                    fg.protokoll(neu, uid, "durchgesehen", jetzt)

                else:
                    raise Fehler(
                        "not_found",
                        "Die Funktion wurde nicht gefunden.",
                    )

            await self._schreiben(neu, jetzt)

            if befehl == "anfragen":
                self._erinnern("anfrage")

            if befehl == "durchgesehen":
                self._meldung_entfernen("durchsicht")

            return {
                "revision": neu["revision"],
                **ergebnis,
            }

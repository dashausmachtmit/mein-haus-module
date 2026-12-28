"""Evaluate announcement restrictions in local wall time."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from homeassistant.util import dt as dt_util

from .speicher import ALARME


@dataclass(frozen=True, slots=True)
class Entscheidung:
    erlaubt: bool
    grund: str


def in_ruhezeit(regel: dict, jetzt: datetime) -> bool:
    """Treat the weekday as the day the interval starts."""
    minute = jetzt.hour * 60 + jetzt.minute

    def minuten(wert):
        stunde, rest = map(int, wert.split(":"))
        return stunde * 60 + rest

    von = minuten(regel["von"])
    bis = minuten(regel["bis"])
    heute = jetzt.weekday()

    if von < bis:
        return heute in regel["tage"] and von <= minute < bis

    if minute >= von:
        return heute in regel["tage"]

    if minute < bis:
        return (heute - 1) % 7 in regel["tage"]

    return False


def entscheiden(
    ansage: dict,
    einstellungen: dict,
    raum_id: str | None,
    jetzt: datetime,
    letzte: datetime | None = None,
    *,
    manuell: bool = False,
) -> Entscheidung:
    """Evaluate every restriction without causing side effects."""
    art = ansage["ausloeser"]["art"]

    if art in ALARME:
        return Entscheidung(True, "Alarm hat Vorrang")

    if not ansage["an"]:
        return Entscheidung(False, "Ansage ist ausgeschaltet")

    if einstellungen.get("pause"):
        return Entscheidung(False, "Ansagen sind pausiert")

    if not manuell and jetzt.weekday() not in ansage["tage"]:
        return Entscheidung(False, "Heute ist kein ausgewählter Wochentag")

    if not manuell and einstellungen.get("nur_mitschreiben"):
        return Entscheidung(False, "Das Haus schreibt gerade nur mit")

    abstand = ansage["hoechstens_alle_minuten"]
    if letzte is not None and abstand:
        seit = dt_util.as_utc(jetzt) - dt_util.as_utc(letzte)
        if seit < timedelta(minutes=abstand):
            return Entscheidung(False, "Mindestabstand noch nicht erreicht")

    if einstellungen.get("gaestemodus"):
        return Entscheidung(False, "Gästemodus ist aktiv")

    if raum_id is None and (
        einstellungen.get("kind_schlaeft")
        or (
            ansage["ruhezeit_beachten"]
            and einstellungen.get("ruhezeiten")
        )
    ):
        return Entscheidung(False, "Raum des Lautsprechers ist unbekannt")

    if raum_id in einstellungen.get("kind_schlaeft", []):
        return Entscheidung(False, "Kind schläft in diesem Raum")

    if ansage["ruhezeit_beachten"]:
        for regel in einstellungen.get("ruhezeiten", []):
            if regel["raum_id"] == raum_id and in_ruhezeit(regel, jetzt):
                return Entscheidung(
                    False,
                    f"Ruhezeit von {regel['von']} bis {regel['bis']}",
                )

    return Entscheidung(True, "Keine Sperre aktiv")

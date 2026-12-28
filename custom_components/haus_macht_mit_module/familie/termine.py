"""Read and create local family calendar events."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.components.calendar import CalendarEntityFeature
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .speicher import (
    FamilienFehler,
    NichtGefunden,
    Ungueltig,
    Verboten,
)

ERWACHSENE = frozenset({"erwachsen", "verwaltung"})
ROLLEN = ERWACHSENE | {"kind", "tablet"}


def zugang(rechte: Any) -> None:
    """Require an active family account."""
    if not rechte.aktiv or rechte.rolle not in ROLLEN:
        raise Verboten("Du darfst das Familienmodul nicht verwenden.")


def sichtbar(rechte: Any, einstellung: dict[str, Any]) -> bool:
    """Check role visibility."""
    return bool(
        rechte.aktiv
        and (
            rechte.rolle in ERWACHSENE
            or (
                rechte.rolle in {"kind", "tablet"}
                and rechte.rolle in einstellung["sichtbar"]
            )
        )
    )


def darf_lesen(user: Any, entity_id: str) -> bool:
    return bool(user.permissions.check_entity(entity_id, POLICY_READ))


def darf_steuern(user: Any, entity_id: str) -> bool:
    return bool(user.permissions.check_entity(entity_id, POLICY_CONTROL))


def zeitzone(hass: HomeAssistant) -> ZoneInfo:
    return ZoneInfo(hass.config.time_zone)


def tage_pruefen(ab: date, tage: int, maximum: int = 42) -> None:
    if (
        type(ab) is not date
        or type(tage) is not int
        or not 1 <= tage <= maximum
    ):
        raise Ungueltig(
            f"Wähle einen Zeitraum von 1 bis {maximum} Tagen."
        )
    try:
        ab + timedelta(days=tage)
    except OverflowError as err:
        raise Ungueltig("Wähle ein gültiges Datum.") from err


def lokale_zeit(wert: datetime, zone: ZoneInfo) -> datetime:
    """Reject nonexistent or ambiguous naive local times."""
    if wert.tzinfo is not None:
        return wert.astimezone(zone)

    erster = wert.replace(tzinfo=zone, fold=0)
    zweiter = wert.replace(tzinfo=zone, fold=1)

    zurueck = erster.astimezone(UTC).astimezone(zone)
    if zurueck.replace(tzinfo=None) != wert:
        raise ValueError("Nonexistent local time")

    if erster.utcoffset() != zweiter.utcoffset():
        raise ValueError("Ambiguous local time")

    return erster


def _zeitwert(wert: Any, zone: ZoneInfo) -> tuple[datetime, bool]:
    if isinstance(wert, datetime):
        return lokale_zeit(wert, zone), False

    if type(wert) is date:
        return datetime.combine(wert, time.min, zone), True

    if not isinstance(wert, str):
        raise ValueError("Invalid calendar date")

    if len(wert) == 10:
        datum = date.fromisoformat(wert)
        return datetime.combine(datum, time.min, zone), True

    return lokale_zeit(datetime.fromisoformat(wert), zone), False


async def async_rohe_termine(
    hass: HomeAssistant,
    entity_id: str,
    ab: date,
    tage: int,
    user: Any | None = None,
) -> list[dict[str, Any]]:
    """Read one calendar with a bounded service call."""
    zone = zeitzone(hass)
    start = datetime.combine(ab, time.min, zone)
    ende = datetime.combine(ab + timedelta(days=tage), time.min, zone)

    parameter: dict[str, Any] = {
        "entity_id": entity_id,
        "start_date_time": start.isoformat(),
        "end_date_time": ende.isoformat(),
    }

    context = Context(user_id=user.id) if user is not None else Context()

    async with asyncio.timeout(10):
        antwort = await hass.services.async_call(
            "calendar",
            "get_events",
            parameter,
            blocking=True,
            return_response=True,
            context=context,
        )

    if not isinstance(antwort, dict):
        raise ValueError("Invalid service response")

    kalender = antwort.get(entity_id)
    if not isinstance(kalender, dict):
        raise ValueError("Missing calendar response")

    termine = kalender.get("events")
    if not isinstance(termine, list):
        raise ValueError("Missing event list")

    return termine


def aufteilen(
    termin: dict[str, Any],
    kalender: str,
    ab: date,
    tage: int,
    zone: ZoneInfo,
) -> list[tuple[date, dict[str, Any]]]:
    """Split an event over local dates with exclusive ends."""
    if not isinstance(termin, dict):
        raise ValueError("Invalid event")

    beginn, ganztags = _zeitwert(termin.get("start"), zone)
    ende, ende_ganztags = _zeitwert(termin.get("end"), zone)

    if ganztags != ende_ganztags:
        raise ValueError("Mixed event types")

    if ende.astimezone(UTC) <= beginn.astimezone(UTC):
        raise ValueError("Invalid event interval")

    erster = beginn.date()
    letzter = ende.date()

    if ende.time() == time.min:
        letzter -= timedelta(days=1)

    titel = termin.get("summary") or "Ohne Titel"
    ort = termin.get("location") or ""

    if not isinstance(titel, str) or not isinstance(ort, str):
        raise ValueError("Invalid event text")

    daten = {
        "kalender": kalender,
        "titel": titel[:200],
        "beginn": (
            beginn.date().isoformat() if ganztags else beginn.isoformat()
        ),
        "ende": ende.date().isoformat() if ganztags else ende.isoformat(),
        "ganztags": ganztags,
        "ort": ort[:500],
    }

    aktuell = max(erster, ab)
    grenze = min(letzter, ab + timedelta(days=tage - 1))
    ausgabe = []

    while aktuell <= grenze:
        ausgabe.append(
            (
                aktuell,
                {
                    **daten,
                    "erster": aktuell == erster,
                    "letzter": aktuell == letzter,
                },
            )
        )
        aktuell += timedelta(days=1)

    return ausgabe


def _sortierung(termin: dict[str, Any]) -> tuple[Any, ...]:
    if termin["ganztags"] or not termin["erster"]:
        zeit = datetime.min.replace(tzinfo=UTC)
    else:
        zeit = datetime.fromisoformat(termin["beginn"]).astimezone(UTC)

    return (
        not termin["ganztags"],
        zeit,
        termin["titel"].casefold(),
        termin["kalender"],
    )


async def async_woche(
    hass: HomeAssistant,
    user: Any,
    rechte: Any,
    kalender: list[dict[str, Any]],
    ab: date,
    tage: int,
) -> dict[str, Any]:
    """Read authorized calendars concurrently."""
    zugang(rechte)
    tage_pruefen(ab, tage)
    zone = zeitzone(hass)

    erlaubt = [
        eintrag
        for eintrag in kalender
        if sichtbar(rechte, eintrag)
        and darf_lesen(user, eintrag["entity_id"])
    ]

    ergebnis = {
        ab + timedelta(days=index): []
        for index in range(tage)
    }
    fehler: list[dict[str, str]] = []

    async def lesen(eintrag: dict[str, Any]):
        entity_id = eintrag["entity_id"]

        try:
            termine = await async_rohe_termine(
                hass,
                entity_id,
                ab,
                tage,
                user,
            )
        except (TimeoutError, HomeAssistantError, ValueError, OSError):
            return entity_id, [], "Du kannst diesen Kalender gerade nicht laden."

        abschnitte = []
        ungueltig = False

        for termin in termine:
            try:
                abschnitte.extend(
                    aufteilen(termin, entity_id, ab, tage, zone)
                )
            except (ValueError, TypeError, OverflowError):
                ungueltig = True

        meldung = (
            "Du kannst einzelne Termine dieses Kalenders nicht lesen."
            if ungueltig
            else None
        )
        return entity_id, abschnitte, meldung

    antworten = await asyncio.gather(
        *(lesen(eintrag) for eintrag in erlaubt),
        return_exceptions=True,
    )

    for eintrag, antwort in zip(erlaubt, antworten, strict=True):
        if isinstance(antwort, asyncio.CancelledError):
            raise antwort

        if isinstance(antwort, BaseException):
            fehler.append(
                {
                    "kalender": eintrag["entity_id"],
                    "grund": "Du kannst diesen Kalender gerade nicht laden.",
                }
            )
            continue

        entity_id, abschnitte, meldung = antwort

        if meldung:
            fehler.append({"kalender": entity_id, "grund": meldung})

        for tag, termin in abschnitte:
            ergebnis[tag].append(termin)

    return {
        "tage": [
            {
                "datum": tag.isoformat(),
                "termine": sorted(termine, key=_sortierung),
            }
            for tag, termine in ergebnis.items()
        ],
        "fehler": fehler,
    }


def erstellen_moeglich(hass: HomeAssistant, entity_id: str) -> bool:
    """Check calendar creation support."""
    zustand = hass.states.get(entity_id)
    if zustand is None:
        return False

    merkmale = zustand.attributes.get("supported_features", 0)
    return bool(
        isinstance(merkmale, int)
        and merkmale & CalendarEntityFeature.CREATE_EVENT
    )


async def async_termin_anlegen(
    hass: HomeAssistant,
    user: Any,
    rechte: Any,
    kalender: list[dict[str, Any]],
    *,
    entity_id: str,
    titel: str,
    beginn: str,
    ende: str,
    ganztags: bool,
    ort: str = "",
) -> dict[str, bool]:
    """Create one validated calendar event."""
    zugang(rechte)

    if rechte.rolle not in ERWACHSENE:
        raise Verboten("Du darfst keine Termine anlegen.")

    if not any(k["entity_id"] == entity_id for k in kalender):
        raise NichtGefunden("Wähle einen eingetragenen Kalender.")

    if not darf_lesen(user, entity_id) or not darf_steuern(user, entity_id):
        raise Verboten("Du darfst diesen Kalender nicht ändern.")

    if not erstellen_moeglich(hass, entity_id):
        raise Ungueltig("In diesem Kalender kannst du keine Termine anlegen.")

    if (
        not isinstance(titel, str)
        or not 1 <= len(titel.strip()) <= 200
        or not isinstance(ort, str)
        or len(ort) > 500
        or type(ganztags) is not bool
        or not isinstance(beginn, str)
        or not isinstance(ende, str)
    ):
        raise Ungueltig("Prüfe Titel, Ort und Zeiten deines Termins.")

    parameter = {
        "entity_id": entity_id,
        "summary": titel.strip(),
    }
    if ort.strip():
        parameter["location"] = ort.strip()

    try:
        if ganztags:
            startdatum = date.fromisoformat(beginn)
            enddatum = date.fromisoformat(ende)

            if (
                startdatum.isoformat() != beginn
                or enddatum.isoformat() != ende
                or not 1 <= (enddatum - startdatum).days <= 31
            ):
                raise ValueError("Invalid date range")

            parameter["start_date"] = beginn
            parameter["end_date"] = ende
        else:
            if "T" not in beginn or "T" not in ende:
                raise ValueError("Missing time")

            zone = zeitzone(hass)
            startzeit = lokale_zeit(datetime.fromisoformat(beginn), zone)
            endzeit = lokale_zeit(datetime.fromisoformat(ende), zone)

            dauer = endzeit.astimezone(UTC) - startzeit.astimezone(UTC)
            if not timedelta(0) < dauer <= timedelta(days=31):
                raise ValueError("Invalid duration")

            parameter["start_date_time"] = startzeit.isoformat()
            parameter["end_date_time"] = endzeit.isoformat()

    except (ValueError, OverflowError) as err:
        raise Ungueltig(
            "Wähle ein Ende nach dem Beginn und höchstens 31 Tage Dauer. "
            "Gib bei einer doppelten Ortszeit den Zeitversatz an."
        ) from err

    try:
        async with asyncio.timeout(10):
            await hass.services.async_call(
                "calendar",
                "create_event",
                parameter,
                blocking=True,
                context=Context(user_id=user.id),
            )
    except (TimeoutError, HomeAssistantError, OSError) as err:
        raise FamilienFehler(
            "Dein Termin konnte nicht angelegt werden."
        ) from err

    return {"angelegt": True}

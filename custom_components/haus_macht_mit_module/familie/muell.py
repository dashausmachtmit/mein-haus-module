"""Parse municipal calendar files and resolve waste collections."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .speicher import FamilienFehler, Ungueltig
from .termine import (
    async_rohe_termine,
    aufteilen,
    lokale_zeit,
    tage_pruefen,
    zeitzone,
)

MAX_BYTES = 1_000_000
MAX_TERMINE = 3000
MAX_KANDIDATEN = 100_000

WOCHENTAGE = {
    "MO": 0,
    "TU": 1,
    "WE": 2,
    "TH": 3,
    "FR": 4,
    "SA": 5,
    "SU": 6,
}

REGEL_FELDER = {
    "FREQ",
    "INTERVAL",
    "COUNT",
    "UNTIL",
    "BYDAY",
    "WKST",
}

# Outlook exports name German time zones like this.
ZONEN = {
    "W. Europe Standard Time": "Europe/Berlin",
    "Central European Standard Time": "Europe/Berlin",
}

IGNORIERT = {
    "UID",
    "DTSTAMP",
    "CREATED",
    "LAST-MODIFIED",
    "DESCRIPTION",
    "LOCATION",
    "TRANSP",
    "SEQUENCE",
    "CATEGORIES",
    "CLASS",
    "PRIORITY",
    "URL",
    "ORGANIZER",
    "ATTENDEE",
    "GEO",
    "DTEND",
    "DURATION",
    "COMMENT",
    "CONTACT",
    "RESOURCES",
    "COLOR",
}


class Lesefehler(ValueError):
    """Reject an unsupported event without guessing."""


def _normal(wert: str) -> str:
    wert = unicodedata.normalize("NFKC", wert).casefold()
    return re.sub(r"[\W_]+", " ", wert).strip()


def tonne_finden(titel: str, tonnen: list[dict[str, Any]]) -> str:
    """Find the longest matching waste keyword."""
    normal = _normal(titel)
    bester = "sonstiges"
    laenge = 0

    for tonne in tonnen:
        for wort in tonne["suchworte"]:
            suchwort = _normal(wort)
            if not suchwort:
                continue

            muster = rf"(?<!\w){re.escape(suchwort)}"
            if len(suchwort) <= 3:
                muster += r"(?!\w)"

            if len(suchwort) > laenge and re.search(muster, normal):
                bester = tonne["kennung"]
                laenge = len(suchwort)

    return bester


def _entfalten(text: str) -> list[str]:
    """Unfold content lines."""
    if not isinstance(text, str):
        raise Ungueltig("Gib deinen Müllkalender als Text an.")

    try:
        groesse = len(text.encode("utf-8"))
    except UnicodeEncodeError as err:
        raise Ungueltig("Prüfe die Zeichenkodierung deiner Datei.") from err

    if groesse > MAX_BYTES:
        raise Ungueltig("Wähle eine Datei mit höchstens 1 MB.")

    text = text.removeprefix("\ufeff").replace("\r\n", "\n")
    if "\r" in text or "\x00" in text:
        raise Ungueltig("Prüfe die Zeilenumbrüche deiner Kalenderdatei.")

    zeilen: list[str] = []
    for zeile in text.split("\n"):
        if zeile.startswith((" ", "\t")):
            if not zeilen:
                raise Ungueltig("Prüfe die erste Zeile deiner Kalenderdatei.")
            zeilen[-1] += zeile[1:]
        elif zeile:
            zeilen.append(zeile)

    return zeilen


def _escape(text: str) -> str:
    zeichen = {
        "\\": "\\",
        ",": ",",
        ";": ";",
        "n": "\n",
        "N": "\n",
    }
    ausgabe = []
    index = 0
    while index < len(text):
        if text[index] == "\\":
            index += 1
            if index >= len(text):
                raise Lesefehler("Prüfe die Escapezeichen im Titel.")
            ausgabe.append(zeichen.get(text[index], text[index]))
        else:
            ausgabe.append(text[index])
        index += 1

    return "".join(ausgabe)


def _feld(zeile: str) -> tuple[str, dict[str, str], str]:
    kopf, trennung, wert = zeile.partition(":")
    if not trennung:
        raise Lesefehler("Prüfe die Schreibweise eines Kalenderfeldes.")

    teile = kopf.split(";")
    name = teile[0].upper()

    if not re.fullmatch(r"[A-Z0-9-]+", name):
        raise Lesefehler("Prüfe den Namen eines Kalenderfeldes.")

    parameter = {}
    for teil in teile[1:]:
        schluessel, gleich, inhalt = teil.partition("=")
        schluessel = schluessel.upper()
        if (
            not gleich
            or not inhalt
            or schluessel in parameter
        ):
            raise Lesefehler("Prüfe die Parameter eines Kalenderfeldes.")
        parameter[schluessel] = inhalt.strip('"')

    return name, parameter, wert


def _bloecke(zeilen: list[str]) -> list[list[str]]:
    if (
        len(zeilen) < 2
        or zeilen[0].upper() != "BEGIN:VCALENDAR"
        or zeilen[-1].upper() != "END:VCALENDAR"
    ):
        raise Ungueltig("Wähle eine vollständige Kalenderdatei.")

    ergebnis = []
    block: list[str] | None = None
    stapel = ["VCALENDAR"]

    for zeile in zeilen[1:-1]:
        gross = zeile.upper()

        if gross.startswith("BEGIN:"):
            art = gross[6:]
            if not art or art == "VCALENDAR":
                raise Ungueltig("Prüfe den Aufbau deiner Kalenderdatei.")

            if art == "VEVENT":
                if stapel != ["VCALENDAR"] or block is not None:
                    raise Ungueltig("Prüfe die Verschachtelung deiner Termine.")
                block = []

            stapel.append(art)
            continue

        if gross.startswith("END:"):
            art = gross[4:]
            if len(stapel) < 2 or stapel[-1] != art:
                raise Ungueltig("Prüfe die Enden deiner Kalenderabschnitte.")

            stapel.pop()
            if art == "VEVENT":
                if block is None:
                    raise Ungueltig("Prüfe den Aufbau deiner Termine.")
                ergebnis.append(block)
                block = None
            continue

        if stapel[-1] == "VEVENT" and block is not None:
            block.append(zeile)

    if stapel != ["VCALENDAR"] or block is not None:
        raise Ungueltig("Deine Kalenderdatei endet zu früh.")

    if not ergebnis:
        raise Ungueltig("Deine Datei enthält keine Termine.")

    return ergebnis


def _datum(
    wert: str,
    parameter: dict[str, str],
    lokal: ZoneInfo,
) -> date | datetime:
    if set(parameter) - {"VALUE", "TZID"}:
        raise Lesefehler("Prüfe die Datumsparameter.")

    # Many municipal files omit VALUE=DATE for plain dates.
    nur_tag = "DATE" if re.fullmatch(r"\d{8}", wert) else "DATE-TIME"
    typ = parameter.get("VALUE", nur_tag).upper()
    tzid = parameter.get("TZID")
    tzid = ZONEN.get(tzid, tzid)

    try:
        if typ == "DATE":
            if tzid or not re.fullmatch(r"\d{8}", wert):
                raise ValueError
            return date.fromisoformat(wert)

        if typ != "DATE-TIME":
            raise ValueError

        if not re.fullmatch(r"\d{8}T\d{6}Z?", wert):
            raise ValueError

        if wert.endswith("Z"):
            if tzid:
                raise ValueError
            return datetime.strptime(
                wert,
                "%Y%m%dT%H%M%SZ",
            ).replace(tzinfo=UTC)

        zone = ZoneInfo(tzid) if tzid else lokal
        zeit = datetime.fromisoformat(wert)
        return lokale_zeit(zeit, zone)

    except (ValueError, ZoneInfoNotFoundError, OverflowError) as err:
        raise Lesefehler(
            "Prüfe das Datum, die Uhrzeit und die Zeitzone."
        ) from err


def _regel(text: str) -> dict[str, Any]:
    felder: dict[str, str] = {}

    for teil in text.upper().split(";"):
        name, gleich, wert = teil.partition("=")
        if (
            not gleich
            or not wert
            or name not in REGEL_FELDER
            or name in felder
        ):
            raise Lesefehler(
                "Deine Wiederholungsregel enthält ein unbekanntes Feld."
            )
        felder[name] = wert

    freq = felder.get("FREQ")
    if freq not in {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}:
        raise Lesefehler("Diese Wiederholung wird nicht unterstützt.")

    if "COUNT" in felder and "UNTIL" in felder:
        raise Lesefehler("Verwende entweder COUNT oder UNTIL.")

    ergebnis: dict[str, Any] = {"FREQ": freq}

    for name in ("INTERVAL", "COUNT"):
        if name in felder:
            wert = felder[name]
            if not re.fullmatch(r"[1-9]\d{0,8}", wert):
                raise Lesefehler("Prüfe das Wiederholungsintervall.")
            ergebnis[name] = int(wert)

    ergebnis.setdefault("INTERVAL", 1)

    if felder.get("WKST", "MO") != "MO" and ergebnis["INTERVAL"] > 1:
        raise Lesefehler("Diese Wochenzählung wird nicht unterstützt.")

    if "UNTIL" in felder:
        ergebnis["UNTIL"] = felder["UNTIL"]

    if "BYDAY" in felder:
        if freq != "WEEKLY":
            raise Lesefehler(
                "Du kannst BYDAY nur bei wöchentlichen Regeln verwenden."
            )

        tage = felder["BYDAY"].split(",")
        if (
            any(tag not in WOCHENTAGE for tag in tage)
            or len(set(tage)) != len(tage)
        ):
            raise Lesefehler("Prüfe die Wochentage deiner Wiederholung.")

        ergebnis["BYDAY"] = sorted(WOCHENTAGE[tag] for tag in tage)

    return ergebnis


def _tag(wert: date | datetime) -> date:
    return wert.date() if isinstance(wert, datetime) else wert


def _lokaler_tag(wert: date | datetime, lokal: ZoneInfo) -> date:
    if isinstance(wert, datetime):
        return wert.astimezone(lokal).date()
    return wert


def _vergleich(wert: date | datetime) -> date | datetime:
    if isinstance(wert, datetime):
        return wert.astimezone(UTC)
    return wert


def _mit_uhrzeit(
    tag: date,
    start: date | datetime,
) -> date | datetime:
    if not isinstance(start, datetime):
        return tag

    zeit = datetime.combine(tag, start.time())
    if start.tzinfo is UTC:
        return zeit.replace(tzinfo=UTC)

    if not isinstance(start.tzinfo, ZoneInfo):
        raise Lesefehler("Prüfe die Zeitzone deiner Wiederholung.")

    try:
        return lokale_zeit(zeit, start.tzinfo)
    except ValueError as err:
        raise Lesefehler(
            "Eine Wiederholung fällt in eine Zeitumstellung."
        ) from err


def _kandidaten(start: date, regel: dict[str, Any]):
    """Generate calendar dates without shifting invalid month days."""
    freq = regel["FREQ"]
    intervall = regel["INTERVAL"]

    for index in range(MAX_KANDIDATEN):
        try:
            if freq == "DAILY":
                yield start + timedelta(days=index * intervall)

            elif freq == "WEEKLY":
                montag = start - timedelta(days=start.weekday())
                woche = montag + timedelta(weeks=index * intervall)

                for wochentag in regel.get("BYDAY", [start.weekday()]):
                    kandidat = woche + timedelta(days=wochentag)
                    if kandidat >= start:
                        yield kandidat

            elif freq == "MONTHLY":
                monat = start.year * 12 + start.month - 1 + index * intervall
                jahr, monat_index = divmod(monat, 12)
                if jahr > 9999:
                    return

                try:
                    kandidat = date(jahr, monat_index + 1, start.day)
                except ValueError:
                    continue
                yield kandidat

            else:
                jahr = start.year + index * intervall
                if jahr > 9999:
                    return

                try:
                    kandidat = date(jahr, start.month, start.day)
                except ValueError:
                    continue
                yield kandidat

        except OverflowError:
            return

    raise Lesefehler("Deine Wiederholung umfasst zu viele Schritte.")


def _auflösen(
    start: date | datetime,
    regel: dict[str, Any] | None,
    ausnahmen: set[date | datetime],
    heute: date,
    lokal: ZoneInfo,
    verbleibend: int,
) -> list[date]:
    if regel is None:
        if _vergleich(start) in ausnahmen:
            return []
        if verbleibend < 1:
            raise Ungueltig("Deine Datei enthält mehr als 3000 Abholungen.")
        return [_lokaler_tag(start, lokal)]

    if "BYDAY" in regel and _tag(start).weekday() not in regel["BYDAY"]:
        raise Lesefehler(
            "Der erste Termin passt nicht zu deinen Wochentagen."
        )

    anzahl = regel.get("COUNT")
    bis = None
    grenze = None

    if "UNTIL" in regel:
        wert = regel["UNTIL"]

        if isinstance(start, datetime):
            if not wert.endswith("Z") and start.tzinfo is not None:
                raise Lesefehler(
                    "Gib das Ende deiner Wiederholung in UTC an."
                )
            bis = _datum(wert, {}, lokal)
        else:
            bis = _datum(wert, {"VALUE": "DATE"}, lokal)

        if _vergleich(bis) < _vergleich(start):
            raise Lesefehler(
                "Das Ende deiner Wiederholung liegt vor dem Beginn."
            )

    elif anzahl is None:
        grenze = heute + timedelta(days=400)

    treffer = []
    erzeugt = 0

    for kandidat in _kandidaten(_tag(start), regel):
        if anzahl is not None and erzeugt >= anzahl:
            break

        wert = _mit_uhrzeit(kandidat, start)
        vergleich = _vergleich(wert)
        tag = _lokaler_tag(wert, lokal)

        if bis is not None and vergleich > _vergleich(bis):
            break

        if grenze is not None and tag > grenze:
            break

        erzeugt += 1

        if vergleich in ausnahmen:
            continue

        if len(treffer) >= verbleibend:
            raise Ungueltig("Deine Datei enthält mehr als 3000 Abholungen.")

        treffer.append(tag)

    if anzahl is not None and erzeugt < anzahl:
        raise Lesefehler("Deine Wiederholung endet außerhalb des Datumsbereichs.")

    return treffer


def _titel(block: list[str]) -> str:
    for zeile in block:
        if zeile.upper().startswith(("SUMMARY:", "SUMMARY;")):
            try:
                _, _, wert = _feld(zeile)
                return _escape(wert).strip()[:1000] or "Ohne Titel"
            except Lesefehler:
                return "Ohne Titel"
    return "Ohne Titel"


def _termin(
    block: list[str],
    lokal: ZoneInfo,
    heute: date,
    verbleibend: int,
) -> tuple[str, list[date]]:
    felder: dict[str, tuple[dict[str, str], str]] = {}
    exdates = []

    for zeile in block:
        name, parameter, wert = _feld(zeile)

        if name in IGNORIERT or name.startswith("X-"):
            continue

        if name == "EXDATE":
            exdates.append((parameter, wert))
            continue

        if name not in {"SUMMARY", "DTSTART", "STATUS", "RRULE"}:
            raise Lesefehler(
                "Dein Termin enthält eine nicht unterstützte Kalenderregel."
            )

        if name in felder:
            raise Lesefehler("Dein Termin enthält ein Feld mehrfach.")

        felder[name] = (parameter, wert)

    if "STATUS" in felder:
        parameter, status = felder["STATUS"]
        if parameter or status.upper() not in {
            "CANCELLED",
            "CONFIRMED",
            "TENTATIVE",
        }:
            raise Lesefehler("Prüfe den Status deines Termins.")
        if status.upper() == "CANCELLED":
            return "", []

    if "SUMMARY" not in felder or "DTSTART" not in felder:
        raise Lesefehler("Ergänze Titel und Beginn deines Termins.")

    parameter, wert = felder["SUMMARY"]
    if set(parameter) - {"LANGUAGE", "VALUE"}:
        raise Lesefehler("Prüfe die Parameter deines Titels.")

    if parameter.get("VALUE", "TEXT").upper() != "TEXT":
        raise Lesefehler("Prüfe den Typ deines Titels.")

    titel = _escape(wert).strip()
    if not 1 <= len(titel) <= 1000:
        raise Lesefehler("Prüfe die Länge deines Titels.")

    parameter, wert = felder["DTSTART"]
    start = _datum(wert, parameter, lokal)

    regel = None
    if "RRULE" in felder:
        parameter, wert = felder["RRULE"]
        if parameter:
            raise Lesefehler("Prüfe deine Wiederholungsregel.")
        regel = _regel(wert)

    ausnahmen = set()
    for parameter, werte in exdates:
        for wert in werte.split(","):
            ausnahme = _datum(wert, parameter, lokal)
            if isinstance(ausnahme, datetime) != isinstance(start, datetime):
                raise Lesefehler(
                    "Verwende für Ausnahmen denselben Datumstyp wie beim Beginn."
                )
            ausnahmen.add(_vergleich(ausnahme))

    return titel, _auflösen(
        start,
        regel,
        ausnahmen,
        heute,
        lokal,
        verbleibend,
    )


def importieren(
    text: str,
    tonnen: list[dict[str, Any]],
    lokal: ZoneInfo,
    heute: date,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Build a preview without touching persistent storage."""
    bloecke = _bloecke(_entfalten(text))
    abholungen: list[dict[str, str]] = []
    nicht_gelesen = []

    for block in bloecke:
        try:
            titel, tage = _termin(
                block,
                lokal,
                heute,
                MAX_TERMINE - len(abholungen),
            )
        except Lesefehler as err:
            nicht_gelesen.append(
                {
                    "titel": _titel(block),
                    "grund": str(err),
                }
            )
            continue
        except (OverflowError, ValueError):
            nicht_gelesen.append(
                {
                    "titel": _titel(block),
                    "grund": "Prüfe das Datum und die Wiederholungsregel.",
                }
            )
            continue

        tonne = tonne_finden(titel, tonnen)

        for tag in tage:
            abholungen.append(
                {
                    "datum": tag.isoformat(),
                    "tonne": tonne,
                    "titel": titel,
                }
            )

    abholungen.sort(
        key=lambda eintrag: (
            eintrag["datum"],
            eintrag["tonne"],
            eintrag["titel"].casefold(),
        )
    )

    zaehler = Counter(eintrag["tonne"] for eintrag in abholungen)
    anzahl_tonnen = {
        tonne["kennung"]: zaehler[tonne["kennung"]]
        for tonne in tonnen
    }
    anzahl_tonnen["sonstiges"] = zaehler["sonstiges"]

    return (
        {
            "anzahl": len(abholungen),
            "erster": abholungen[0]["datum"] if abholungen else None,
            "letzter": abholungen[-1]["datum"] if abholungen else None,
            "je_tonne": anzahl_tonnen,
            "nicht_gelesen": nicht_gelesen,
        },
        abholungen,
    )


def ablauf(
    abholungen: list[dict[str, str]],
    heute: date,
) -> str | None:
    """Report the end of imported collection dates."""
    if not abholungen:
        return "Dein Müllkalender enthält keine Abholtage."

    letzter = max(date.fromisoformat(a["datum"]) for a in abholungen)
    if (letzter - heute).days >= 21:
        return None

    return f"Dein Müllkalender endet am {letzter:%d.%m.%Y}."


async def async_abholungen(
    hass: HomeAssistant,
    einstellung: dict[str, Any],
    gespeichert: list[dict[str, str]],
    ab: date,
    tage: int,
    user: Any | None = None,
) -> list[dict[str, str]]:
    """Return a shared collection format for both sources."""
    tage_pruefen(ab, tage, 400)
    quelle = einstellung["quelle"]

    if quelle == "aus":
        return []

    ende = ab + timedelta(days=tage)

    if quelle == "datei":
        return [
            dict(eintrag)
            for eintrag in gespeichert
            if ab <= date.fromisoformat(eintrag["datum"]) < ende
        ]

    entity_id = einstellung["entity_id"]
    zone = zeitzone(hass)

    try:
        termine = await async_rohe_termine(
            hass,
            entity_id,
            ab,
            tage,
            user,
        )
        ergebnis = []

        for termin in termine:
            titel = termin.get("summary") or "Ohne Titel"
            if not isinstance(titel, str):
                raise ValueError("Invalid collection title")

            for tag, _ in aufteilen(termin, entity_id, ab, tage, zone):
                ergebnis.append(
                    {
                        "datum": tag.isoformat(),
                        "tonne": tonne_finden(titel, einstellung["tonnen"]),
                        "titel": titel[:1000],
                    }
                )

        return sorted(
            ergebnis,
            key=lambda eintrag: (
                eintrag["datum"],
                eintrag["tonne"],
                eintrag["titel"].casefold(),
            ),
        )

    except (
        TimeoutError,
        HomeAssistantError,
        ValueError,
        TypeError,
        OSError,
        OverflowError,
    ) as err:
        raise FamilienFehler(
            "Du kannst den Müllkalender gerade nicht laden."
        ) from err


def heute_lokal(hass: HomeAssistant) -> date:
    return dt_util.utcnow().astimezone(zeitzone(hass)).date()

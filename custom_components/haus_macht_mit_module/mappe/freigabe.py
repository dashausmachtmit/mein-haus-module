"""Manage access requests and review deadlines."""

from __future__ import annotations

from calendar import monthrange
from datetime import datetime, timedelta

from .speicher import Fehler, datum, zeit

TAG = timedelta(days=1)
SPIEL = timedelta(minutes=5)


def erlaubt(rechte) -> bool:
    """Check the minimum role."""
    return bool(
        rechte
        and rechte.aktiv
        and rechte.rolle in ("verwaltung", "erwachsen")
    )


def verwaltung(rechte) -> bool:
    """Check management rights."""
    return bool(
        erlaubt(rechte)
        and rechte.rolle == "verwaltung"
        and rechte.verwaltung
    )


def besitzer(daten: dict, user_id: str | None, rechte) -> bool:
    """Check ownership and current role."""
    return bool(
        user_id
        and user_id == daten["besitzer"]
        and verwaltung(rechte)
    )


def vollzugriff(daten: dict, user_id: str | None, rechte) -> bool:
    """Check access to confidential content."""
    return besitzer(daten, user_id, rechte) or bool(
        erlaubt(rechte)
        and user_id
        and user_id in daten["vertrauen"]
        and user_id in daten["freigegeben"]
    )


def verboten() -> Fehler:
    """Return a non-disclosing authorization error."""
    return Fehler(
        "unauthorized",
        "Du darfst diese Funktion nicht verwenden.",
    )


def konflikt() -> Fehler:
    """Return a revision conflict."""
    return Fehler(
        "conflict",
        "Die Mappe hat sich geändert. Lade sie bitte neu.",
    )


def protokoll(
    daten: dict,
    wer: str,
    was: str,
    jetzt: datetime,
    ziel: str | None = None,
) -> None:
    """Record metadata without copying handbook text."""
    daten["verlauf"].append(
        {
            "wer": wer,
            "was": was,
            "wann": zeit(jetzt),
            "ziel": ziel,
        }
    )
    del daten["verlauf"][:-300]


def uhr_sicher(daten: dict, jetzt: datetime) -> bool:
    """Reject time-dependent transitions after a clock rollback."""
    return daten["uhr"] is None or jetzt >= datum(daten["uhr"])


def fortschreiben(daten: dict, jetzt: datetime) -> None:
    """Persist a nondecreasing UTC watermark."""
    if uhr_sicher(daten, jetzt):
        daten["uhr"] = zeit(jetzt)


def nach_monaten(wann: datetime, monate: int) -> datetime:
    """Add calendar months and clamp the day."""
    monat = wann.month - 1 + monate
    jahr = wann.year + monat // 12
    monat = monat % 12 + 1

    return wann.replace(
        year=jahr,
        month=monat,
        day=min(wann.day, monthrange(jahr, monat)[1]),
    )


def durchsicht_faellig(daten: dict, jetzt: datetime) -> bool:
    """Check the review schedule."""
    if daten["durchgesehen_am"] is None:
        return False

    return jetzt >= nach_monaten(
        datum(daten["durchgesehen_am"]),
        daten["durchsicht_monate"],
    )


def anfragen(daten: dict, user_id: str, jetzt: datetime) -> None:
    """Open one request for a trusted account."""
    if (
        user_id not in daten["vertrauen"]
        or user_id in daten["freigegeben"]
        or user_id == daten["besitzer"]
    ):
        raise verboten()

    if daten["anfrage"] is not None:
        raise Fehler(
            "conflict",
            "Es gibt bereits eine offene Anfrage.",
        )

    if daten["uhr"] and jetzt < datum(daten["uhr"]) - SPIEL:
        raise Fehler(
            "service_error",
            "Die Uhrzeit hat sich geändert. Prüfe bitte die Systemzeit.",
        )

    letztes = daten["abgelehnt"].get(user_id)

    if letztes and jetzt < datum(letztes) + TAG:
        raise Fehler(
            "conflict",
            "Bitte warte nach der Ablehnung mindestens 24 Stunden.",
        )

    daten["anfrage"] = {
        "user_id": user_id,
        "gestellt_am": zeit(jetzt),
        "faellig_am": zeit(jetzt + timedelta(days=daten["wartezeit"])),
        "erinnert_am": None,
    }

    protokoll(daten, user_id, "angefragt", jetzt)


def antworten(
    daten: dict,
    user_id: str,
    aktion: str,
    ziel: str,
    jetzt: datetime,
) -> None:
    """Apply an owner's decision."""
    anfrage = daten["anfrage"]

    if aktion == "zuruecknehmen":
        if ziel not in daten["freigegeben"]:
            raise konflikt()

        daten["freigegeben"].remove(ziel)
        protokoll(daten, user_id, "zurueckgenommen", jetzt, ziel)
        return

    if not anfrage or anfrage["user_id"] != ziel:
        raise konflikt()

    if aktion == "ablehnen":
        grenze = max(jetzt, datum(daten["uhr"]))
        daten["abgelehnt"][ziel] = zeit(grenze)
        protokoll(daten, user_id, "abgelehnt", jetzt, ziel)

    elif aktion == "freigeben":
        if ziel not in daten["vertrauen"]:
            raise verboten()

        daten["freigegeben"].append(ziel)
        protokoll(daten, user_id, "freigegeben", jetzt, ziel)

    else:
        raise Fehler(
            "invalid_config",
            "Wähle eine gültige Antwort.",
        )

    daten["anfrage"] = None


def neustart(daten: dict, jetzt: datetime) -> bool:
    """Extend requests that expired while Home Assistant was offline."""
    anfrage = daten["anfrage"]

    if not anfrage:
        return False

    vorher = datum(daten["uhr"])
    faellig = datum(anfrage["faellig_am"])

    if jetzt >= faellig or jetzt < vorher:
        anfrage["faellig_am"] = zeit(max(jetzt, vorher, faellig) + TAG)
        anfrage["erinnert_am"] = None

        protokoll(
            daten,
            "system",
            "frist_verlaengert",
            jetzt,
            anfrage["user_id"],
        )
        return True

    return False


def pruefen(
    daten: dict,
    jetzt: datetime,
    *,
    ziel_aktiv: bool,
) -> tuple[bool, list[str]]:
    """Evaluate deadlines without performing I/O."""
    geaendert = False
    erinnerungen = []
    anfrage = daten["anfrage"]

    if anfrage and not ziel_aktiv:
        protokoll(
            daten,
            "system",
            "anfrage_beendet",
            jetzt,
            anfrage["user_id"],
        )
        daten["anfrage"] = None
        geaendert = True
        anfrage = None

    if not uhr_sicher(daten, jetzt):
        return geaendert, erinnerungen

    if anfrage:
        ziel = anfrage["user_id"]

        if jetzt >= datum(anfrage["faellig_am"]):
            daten["freigegeben"].append(ziel)
            daten["anfrage"] = None
            protokoll(
                daten,
                "system",
                "automatisch_freigegeben",
                jetzt,
                ziel,
            )
            geaendert = True

        elif (
            anfrage["erinnert_am"] is None
            or jetzt >= datum(anfrage["erinnert_am"]) + TAG
        ):
            anfrage["erinnert_am"] = zeit(jetzt)
            protokoll(daten, "system", "erinnert", jetzt, ziel)
            erinnerungen.append("anfrage")
            geaendert = True

    if durchsicht_faellig(daten, jetzt):
        letzte = daten["durchsicht_erinnert_am"]

        if letzte is None or jetzt >= datum(letzte) + TAG:
            daten["durchsicht_erinnert_am"] = zeit(jetzt)
            protokoll(daten, "system", "durchsicht_erinnert", jetzt)
            erinnerungen.append("durchsicht")
            geaendert = True

    return geaendert, erinnerungen

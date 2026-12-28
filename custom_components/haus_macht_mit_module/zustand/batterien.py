"""Battery detection, daily history and conservative estimates."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, timedelta
from itertools import pairwise
from math import floor, isfinite
from statistics import linear_regression, mean

# Phones, cars, robots and home storage charge themselves.
AUFLADBAR = frozenset(
    {"battery_charging", "power", "energy", "energy_storage"}
)


def ohne_batterie(name: str) -> str:
    """"Thermostat Batterie" is the battery of "Thermostat"."""
    kurz = re.sub(
        r"(?i)[\s:,-]+(?:batterie|battery|akku)(?:stand|ladung| level)?$", "", name
    )
    return kurz or name


def prozent(entitaet) -> float | None:
    if (
        entitaet.domain != "sensor"
        or entitaet.klasse != "battery"
        or entitaet.einheit != "%"
    ):
        return None

    try:
        wert = float(entitaet.wert)
    except (TypeError, ValueError):
        return None

    if not isfinite(wert) or not 0 <= wert <= 100:
        return None
    return wert


def fortschreiben(
    bisher: list,
    heute: date,
    wert: float,
) -> list:
    """Keep the latest reading of each local day."""
    grenze = heute - timedelta(days=119)
    tage = {
        tag: stand
        for tag, stand in bisher
        if grenze <= date.fromisoformat(tag) <= heute
    }

    if tage and wert - tage[max(tage)] > 20:
        tage.clear()

    tage[heute.isoformat()] = wert
    return [[tag, tage[tag]] for tag in sorted(tage)][-120:]


def restwochen(werte: list) -> int | None:
    """Reject short, flat and noisy discharge curves."""
    if len(werte) < 14:
        return None

    start = date.fromisoformat(werte[0][0])
    x = [(date.fromisoformat(tag) - start).days for tag, _ in werte]
    y = [float(wert) for _, wert in werte]

    if x[-1] < 14 or y[0] - y[-1] < 3:
        return None

    if any(b - a > 20 for a, b in pairwise(y)):
        return None

    steigung, achsenabschnitt = linear_regression(x, y)
    if steigung >= 0:
        return None

    streuung = sum((wert - mean(y)) ** 2 for wert in y)
    if streuung <= 0:
        return None

    fehler = sum(
        (wert - (achsenabschnitt + steigung * tag)) ** 2
        for tag, wert in zip(x, y, strict=True)
    )
    if 1 - fehler / streuung < 0.75:
        return None

    if -steigung * x[-1] < 3:
        return None

    wochen = floor(y[-1] / -steigung / 7)
    if wochen > 260:
        return None
    return max(0, wochen)


def auswerten(schnappschuss, einstellungen: dict, bisher: dict):
    """Return battery records, findings input and updated history."""
    heute = schnappschuss.heute
    entitaeten = schnappschuss.entitaeten
    ausgeschlossen = {
        e.gruppe
        for e in entitaeten.values()
        if e.plattform == "mobile_app"
        or e.klasse in AUFLADBAR
        or e.domain in {"vacuum", "lawn_mower", "device_tracker"}
    }
    gruppen = defaultdict(list)
    historie = {}
    grenze = heute - timedelta(days=119)

    for e in entitaeten.values():
        if e.gruppe in ausgeschlossen or e.deaktiviert or e.ausgenommen:
            continue
        if e.klasse != "battery" or e.domain not in ("sensor", "binary_sensor"):
            continue
        if e.domain == "sensor" and e.einheit != "%":
            continue

        stand = prozent(e)
        werte = [
            [tag, wert]
            for tag, wert in bisher.get(e.id, [])
            if grenze <= date.fromisoformat(tag) <= heute
        ]

        if stand is not None:
            werte = fortschreiben(werte, heute, stand)
        if werte:
            historie[e.id] = werte

        schwelle = einstellungen["batterie_abweichend"].get(
            e.geraet_id,
            einstellungen["batterie_grenze"],
        )
        niedrig = (
            e.domain == "binary_sensor" and e.wert == "on"
        ) or (stand is not None and stand < schwelle)

        gruppen[e.gruppe].append(
            {
                "entity_id": e.id,
                "device_id": e.geraet_id,
                "name": ohne_batterie(e.geraet or e.name),
                "raum": e.raum,
                "stand": stand,
                "niedrig": niedrig,
                "grenze": schwelle,
                "batterietyp": einstellungen["batterietyp"].get(e.geraet_id),
                "restwochen": restwochen(werte) if stand is not None else None,
            }
        )

    liste = [eintrag for gruppe in gruppen.values() for eintrag in gruppe]
    liste.sort(
        key=lambda eintrag: (
            eintrag["stand"] is None,
            eintrag["stand"] if eintrag["stand"] is not None else 101,
            eintrag["name"].casefold(),
            eintrag["entity_id"],
        )
    )
    niedrig = {
        gruppe: [eintrag for eintrag in eintraege if eintrag["niedrig"]]
        for gruppe, eintraege in gruppen.items()
        if any(eintrag["niedrig"] for eintrag in eintraege)
    }
    return liste, niedrig, historie

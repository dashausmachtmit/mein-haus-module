"""Derive consequences from actual entity references."""

from __future__ import annotations

MELDER = {
    "smoke": "Rauch",
    "gas": "einem Gasaustritt",
    "carbon_monoxide": "Kohlenmonoxid",
    "moisture": "einem Wasseraustritt",
}

BEZEICHNUNG = {
    "automation": "Automation",
    "script": "Skript",
    "scene": "Szene",
}


AUSFALL = {
    "climate": "Diese Heizung lässt sich nicht über Home Assistant regeln.",
    "window": "Dein Haus merkt nicht, ob dieses Fenster offen ist.",
    "door": "Dein Haus merkt nicht, ob diese Tür offen ist.",
    "light": "Dieses Licht lässt sich nicht über Home Assistant schalten.",
    "cover": "Dieser Rollladen lässt sich nicht über Home Assistant fahren.",
    "lock": "Dieses Schloss lässt sich nicht über Home Assistant bedienen.",
}

LEER = {
    "climate": "Ist die Batterie leer, regelt das Thermostat nicht mehr.",
    "window": "Ist die Batterie leer, fällt ein offenes Fenster nicht auf.",
    "door": "Ist die Batterie leer, fällt eine offene Tür nicht auf.",
    "lock": "Ist die Batterie leer, öffnet das Schloss nicht mehr per Handy.",
}


def _art(entitaet) -> str:
    if entitaet.domain == "binary_sensor":
        return entitaet.klasse or ""
    return entitaet.domain


def ist_melder(entitaet) -> bool:
    return entitaet.domain == "binary_sensor" and entitaet.klasse in MELDER


def ist_kritisch(entitaet) -> bool:
    """Tell whether its loss must never be filed as a mere leftover."""
    return ist_melder(entitaet) or entitaet.domain in {
        "alarm_control_panel",
        "lock",
        "siren",
    }


def verwendungen(schnappschuss, ids: set[str]) -> list[str]:
    quellen = {
        quelle
        for kennung in ids
        for quelle in schnappschuss.rueckwaerts.get(kennung, ())
        if quelle in schnappschuss.entitaeten
    }
    return sorted(
        quellen,
        key=lambda kennung: (
            schnappschuss.entitaeten[kennung].name.casefold(),
            kennung,
        ),
    )


def ableiten(
    schnappschuss,
    ids: set[str],
    *,
    batterie: bool = False,
) -> tuple[list[str], list[str]]:
    """Return sentences and all permission-relevant source IDs."""
    saetze = []
    quellen = verwendungen(schnappschuss, ids)

    for kennung in quellen[:5]:
        quelle = schnappschuss.entitaeten[kennung]
        art = BEZEICHNUNG.get(quelle.domain, "Automation")
        saetze.append(f'{art} „{quelle.name}“ nutzt dieses Gerät.')

    if len(quellen) > 5:
        saetze.append(f"Und {len(quellen) - 5} weitere.")

    if not quellen:
        if schnappschuss.verweise_vollstaendig:
            saetze.append("Keine Automation nutzt dieses Gerät.")
        else:
            saetze.append("Die Verwendungen sind nicht vollständig bekannt.")

    feste_saetze = set()
    for kennung in sorted(ids):
        e = schnappschuss.entitaeten.get(kennung)
        if e is None:
            continue
        ort = f" im Raum {e.raum}" if e.raum else ""

        if ist_melder(e):
            ereignis = MELDER[e.klasse]
            if batterie:
                satz = (
                    f"Bei {ereignis}{ort} könnte die Warnung dieses Melders "
                    "bald ausbleiben."
                )
            else:
                satz = (
                    f"Bei {ereignis}{ort} bekommst du von diesem Melder "
                    "keine Warnung."
                )
            feste_saetze.add(satz)
        else:
            satz = (LEER if batterie else AUSFALL).get(_art(e))
            if satz:
                feste_saetze.add(satz)

    saetze.extend(sorted(feste_saetze))
    return saetze, quellen

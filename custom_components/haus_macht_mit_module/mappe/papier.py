"""Build a deterministic, structured print document."""

from __future__ import annotations

from copy import deepcopy
from fractions import Fraction

from .speicher import DRINGLICHKEITEN, auswahl


def _sortierung(eintrag: dict) -> tuple:
    """Sort urgent items first."""
    return (
        DRINGLICHKEITEN.index(eintrag["dringlichkeit"]),
        eintrag["name"].casefold(),
        eintrag["id"],
    )


def _druckeintrag(eintrag: dict) -> dict:
    """Exclude internal registry information."""
    return {
        feld: deepcopy(eintrag[feld])
        for feld in (
            "name",
            "ort",
            "wozu",
            "folge",
            "von_hand",
            "stromausfall",
            "zugang",
            "danach",
            "kosten",
            "frist",
            "dringlichkeit",
            "geaendert_am",
        )
    }


def _monatssumme(vertraege: list[dict]) -> int:
    """Round once after summing exact monthly fractions."""
    monate = {"monat": 1, "quartal": 3, "jahr": 12}
    summe = Fraction(0)

    for vertrag in vertraege:
        kosten = vertrag["kosten"]
        rhythmus = kosten["rhythmus"]

        if rhythmus:
            summe += Fraction(kosten["betrag_cent"], monate[rhythmus])

    return (2 * summe.numerator + summe.denominator) // (
        2 * summe.denominator
    )


def erstellen(daten: dict, umfang: str) -> dict:
    """Build a print payload without changing state."""
    auswahl(umfang, ("haus", "alles"), "Umfang")

    inhalt = daten["inhalt"]
    alles = umfang == "alles"

    eintraege = sorted(
        (
            e
            for e in inhalt["eintraege"]
            if alles or not e["vertraulich"]
        ),
        key=_sortierung,
    )

    def gruppe(name: str) -> list[dict]:
        return [
            _druckeintrag(e)
            for e in eintraege
            if e["gruppe"] == name
        ]

    vertraege = gruppe("vertrag")

    deckblatt = {
        "titel": "Wenn ich ausfalle",
        "umfang": umfang,
        "hinweis": (
            "Bewahre diese Mappe an einem sicheren Ort auf. "
            "Du findest hier nur Hinweise auf Zugänge."
        ),
    }

    if alles:
        deckblatt.update(
            {
                "nachricht": inhalt["nachricht"],
                "passwort_ort": inhalt["passwort_ort"],
                "papier_ort": inhalt["papier_ort"],
            }
        )

    return {
        "deckblatt": deckblatt,
        "erste_stunde": {
            "schritte": list(inhalt["erste_schritte"]),
            "heute": [
                _druckeintrag(e)
                for e in eintraege
                if e["dringlichkeit"] == "heute"
            ],
        },
        "von_hand": [
            _druckeintrag(e)
            for e in eintraege
            if e["gruppe"] == "haus"
            or (e["gruppe"] == "technik" and e["von_hand"])
        ],
        "technik": gruppe("technik"),
        "konten": gruppe("dienst"),
        "vertraege": {
            "eintraege": vertraege,
            "summe_monat_cent": _monatssumme(vertraege),
        },
        "personen": deepcopy(inhalt["personen"]),
        "stand_vom": daten["geaendert_am"],
    }

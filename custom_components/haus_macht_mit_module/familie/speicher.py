"""Private persistent family storage."""

from __future__ import annotations

import asyncio
import json
import re
from copy import deepcopy
from datetime import date, datetime
from pathlib import Path
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.storage import Store

VERSION = 1

FARBEN = (
    "blau",
    "gruen",
    "gelb",
    "rot",
    "orange",
    "lila",
    "grau",
    "braun",
)

SICHTBAR = ("kind", "tablet")

STANDARD_TONNEN = (
    {
        "kennung": "rest",
        "name": "Restmüll",
        "farbe": "grau",
        "suchworte": [
            "Restmüll",
            "Restmuell",
            "Restabfall",
            "Hausmüll",
            "Hausmuell",
            "Reststofftonne",
            "Graue Tonne",
            "Schwarze Tonne",
        ],
    },
    {
        "kennung": "bio",
        "name": "Bio",
        "farbe": "braun",
        "suchworte": [
            "Biotonne",
            "Biomüll",
            "Biomuell",
            "Bioabfall",
            "Biogut",
            "Braune Tonne",
            "Grünabfall",
            "Gruenabfall",
        ],
    },
    {
        "kennung": "papier",
        "name": "Papier",
        "farbe": "blau",
        "suchworte": [
            "Altpapier",
            "Papiertonne",
            "Papier",
            "Pappe",
            "Blaue Tonne",
            "Papierabfall",
            "PPK",
        ],
    },
    {
        "kennung": "gelb",
        "name": "Gelber Sack oder Wertstoffe",
        "farbe": "gelb",
        "suchworte": [
            "Gelber Sack",
            "Gelbe Säcke",
            "Gelbe Saecke",
            "Gelbe Tonne",
            "Gelbtonne",
            "Wertstoff",
            "Wertstoffe",
            "Wertstofftonne",
            "Leichtverpackung",
            "Leichtverpackungen",
            "LVP",
        ],
    },
    {
        "kennung": "glas",
        "name": "Glas",
        "farbe": "gruen",
        "suchworte": [
            "Glas",
            "Altglas",
            "Glastonne",
            "Glasabfuhr",
        ],
    },
)


class FamilienFehler(Exception):
    """Expose a safe error to the caller."""

    code = "service_error"


class Ungueltig(FamilienFehler):
    """Reject invalid input."""

    code = "invalid_config"


class Verboten(FamilienFehler):
    """Reject missing permissions."""

    code = "unauthorized"


class Konflikt(FamilienFehler):
    """Reject stale revisions."""

    code = "conflict"


class NichtGefunden(FamilienFehler):
    """Reject missing resources."""

    code = "not_found"


class SpeicherBeschaedigt(FamilienFehler):
    """Prevent writes to damaged storage."""


def standard() -> dict[str, Any]:
    """Build fresh storage data."""
    return {
        "revision": 0,
        "einstellungen": {
            "kalender": [],
            "muell": {
                "quelle": "aus",
                "tonnen": deepcopy(list(STANDARD_TONNEN)),
                "sichtbar": [],
            },
            "einkauf": {
                "quelle": "eigen",
                "sichtbar": [],
            },
        },
        "abholungen": [],
        "einkauf": [],
    }


def _text(maximum: int, minimum: int = 1):
    """Validate trimmed text."""

    def pruefen(wert: Any) -> str:
        if not isinstance(wert, str):
            raise vol.Invalid("Gib einen Text ein.")
        wert = wert.strip()
        if not minimum <= len(wert) <= maximum:
            raise vol.Invalid("Prüfe die Länge deines Textes.")
        if any(ord(zeichen) < 32 for zeichen in wert):
            raise vol.Invalid("Entferne die Steuerzeichen aus deinem Text.")
        return wert

    return pruefen


def _eindeutig(werte: list[Any]) -> list[Any]:
    if len(werte) != len(set(werte)):
        raise vol.Invalid("Entferne doppelte Einträge.")
    return werte


def _sichtbar(wert: Any) -> list[str]:
    return vol.All([vol.In(SICHTBAR)], _eindeutig)(wert)


def _entity(domaene: str):
    def pruefen(wert: Any) -> str:
        if not isinstance(wert, str):
            raise vol.Invalid("Wähle eine gültige Entität.")
        wert = cv.entity_id(wert)
        if wert.split(".", 1)[0] != domaene:
            raise vol.Invalid("Wähle eine Entität aus der richtigen Domäne.")
        return wert

    return pruefen


def _revision(wert: Any) -> int:
    if type(wert) is not int or wert < 0:
        raise vol.Invalid("Lade die Daten erneut.")
    return wert


def _datum(wert: Any) -> str:
    if not isinstance(wert, str):
        raise vol.Invalid("Prüfe dein Datum.")
    try:
        ergebnis = date.fromisoformat(wert)
    except ValueError as err:
        raise vol.Invalid("Prüfe dein Datum.") from err
    if ergebnis.isoformat() != wert:
        raise vol.Invalid("Prüfe dein Datum.")
    return wert


def _zeitpunkt(wert: Any) -> str | None:
    if wert is None:
        return None
    if not isinstance(wert, str):
        raise vol.Invalid("Prüfe deinen Zeitpunkt.")
    try:
        zeit = datetime.fromisoformat(wert)
    except ValueError as err:
        raise vol.Invalid("Prüfe deinen Zeitpunkt.") from err
    if zeit.tzinfo is None:
        raise vol.Invalid("Gib die Zeitzone an.")
    return wert


KALENDER_SCHEMA = vol.Schema(
    {
        vol.Required("entity_id"): _entity("calendar"),
        vol.Required("name"): _text(80),
        vol.Required("farbe"): vol.In(FARBEN),
        vol.Required("sichtbar"): _sichtbar,
    },
    extra=vol.PREVENT_EXTRA,
)

TONNE_SCHEMA = vol.Schema(
    {
        vol.Required("kennung"): vol.All(
            str,
            vol.Match(r"^[a-z][a-z0-9_]{0,31}$"),
            vol.NotIn(["sonstiges"]),
        ),
        vol.Required("name"): _text(80),
        vol.Required("farbe"): vol.In(FARBEN),
        vol.Required("suchworte"): vol.All(
            [_text(60)],
            vol.Length(min=1, max=50),
            _eindeutig,
        ),
    },
    extra=vol.PREVENT_EXTRA,
)

MUELL_SCHEMA = vol.Schema(
    {
        vol.Required("quelle"): vol.In(("aus", "kalender", "datei")),
        vol.Optional("entity_id"): _entity("calendar"),
        vol.Required("tonnen"): vol.All(
            [TONNE_SCHEMA],
            vol.Length(min=1, max=30),
        ),
        vol.Required("sichtbar"): _sichtbar,
    },
    extra=vol.PREVENT_EXTRA,
)

EINKAUF_SCHEMA = vol.Schema(
    {
        vol.Required("quelle"): vol.In(("eigen", "todo")),
        vol.Optional("entity_id"): _entity("todo"),
        vol.Required("sichtbar"): _sichtbar,
    },
    extra=vol.PREVENT_EXTRA,
)

EINSTELLUNGEN_SCHEMA = vol.Schema(
    {
        vol.Required("kalender"): vol.All(
            [KALENDER_SCHEMA],
            vol.Length(max=20),
        ),
        vol.Required("muell"): MUELL_SCHEMA,
        vol.Required("einkauf"): EINKAUF_SCHEMA,
    },
    extra=vol.PREVENT_EXTRA,
)

ARTIKEL_SCHEMA = vol.Schema(
    {
        vol.Required("id"): _text(255),
        vol.Required("name"): _text(80),
        vol.Required("menge"): _text(20, 0),
        vol.Required("von"): _text(100, 0),
        vol.Required("erledigt"): bool,
        vol.Required("erledigt_am"): _zeitpunkt,
    },
    extra=vol.PREVENT_EXTRA,
)

ABHOLUNG_SCHEMA = vol.Schema(
    {
        vol.Required("datum"): _datum,
        vol.Required("tonne"): _text(32),
        vol.Required("titel"): vol.All(str, vol.Length(min=1, max=1000)),
    },
    extra=vol.PREVENT_EXTRA,
)

DATEN_SCHEMA = vol.Schema(
    {
        vol.Required("revision"): _revision,
        vol.Required("einstellungen"): EINSTELLUNGEN_SCHEMA,
        vol.Required("abholungen"): vol.All(
            [ABHOLUNG_SCHEMA],
            vol.Length(max=3000),
        ),
        vol.Required("einkauf"): vol.All(
            [ARTIKEL_SCHEMA],
            vol.Length(max=300),
        ),
    },
    extra=vol.PREVENT_EXTRA,
)


def einstellungen_pruefen(daten: Any) -> dict[str, Any]:
    """Validate settings and cross-field constraints."""
    try:
        ergebnis = EINSTELLUNGEN_SCHEMA(daten)

        _eindeutig(
            [kalender["entity_id"] for kalender in ergebnis["kalender"]]
        )

        muell = ergebnis["muell"]
        einkauf = ergebnis["einkauf"]

        _eindeutig([tonne["kennung"] for tonne in muell["tonnen"]])

        if (muell["quelle"] == "kalender") != ("entity_id" in muell):
            raise vol.Invalid("Prüfe deinen Müllkalender.")

        if (einkauf["quelle"] == "todo") != ("entity_id" in einkauf):
            raise vol.Invalid("Prüfe deine Einkaufsliste.")

        suchworte: set[str] = set()
        for tonne in muell["tonnen"]:
            for wort in tonne["suchworte"]:
                normal = re.sub(r"\s+", " ", wort.casefold())
                if normal in suchworte:
                    raise vol.Invalid("Verwende jedes Suchwort nur einmal.")
                suchworte.add(normal)

        return ergebnis

    except vol.Invalid as err:
        raise Ungueltig(
            "Prüfe deine Einstellungen und entferne doppelte Einträge."
        ) from err


def daten_pruefen(daten: Any) -> dict[str, Any]:
    """Validate the entire stored document."""
    try:
        ergebnis = DATEN_SCHEMA(daten)
        ergebnis["einstellungen"] = einstellungen_pruefen(
            ergebnis["einstellungen"]
        )
        _eindeutig([artikel["id"] for artikel in ergebnis["einkauf"]])

        for artikel in ergebnis["einkauf"]:
            if artikel["erledigt"] != (artikel["erledigt_am"] is not None):
                raise vol.Invalid("Prüfe den Erledigungszeitpunkt.")

        return ergebnis
    except (vol.Invalid, Ungueltig, TypeError, ValueError) as err:
        raise SpeicherBeschaedigt(
            "Dein Familienspeicher ist beschädigt. "
            "Prüfe die Datei, bevor du weitermachst."
        ) from err


def _objekt(paare: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate JSON keys."""
    ergebnis: dict[str, Any] = {}
    for schluessel, wert in paare:
        if schluessel in ergebnis:
            raise ValueError("Duplicate key")
        ergebnis[schluessel] = wert
    return ergebnis


def _roh_pruefen(pfad: Path, schluessel: str) -> bool:
    """Check raw storage before Home Assistant can recover it."""
    try:
        roh = pfad.read_bytes()
    except FileNotFoundError:
        return False

    dokument = json.loads(roh, object_pairs_hook=_objekt)

    if (
        not isinstance(dokument, dict)
        or dokument.get("key") != schluessel
        or type(dokument.get("version")) is not int
        or dokument["version"] != VERSION
        or dokument.get("minor_version", 1) != 1
        or "data" not in dokument
    ):
        raise ValueError("Invalid storage envelope")

    daten_pruefen(dokument["data"])
    return True


class FamilienSpeicher:
    """Serialize writes and protect damaged documents."""

    def __init__(self, hass: HomeAssistant, eintrag_id: str) -> None:
        self.hass = hass
        self.schluessel = f"haus_macht_mit.familie.{eintrag_id}"
        self.store = Store[dict[str, Any]](
            hass,
            VERSION,
            self.schluessel,
            private=True,
            atomic_writes=True,
        )
        self.pfad = Path(hass.config.path(".storage", self.schluessel))
        self.sperre = asyncio.Lock()
        self.daten = standard()
        self.geladen = False
        self.beschaedigt = False
        self.beendet = False

    def bereit(self) -> None:
        """Require a successfully loaded store."""
        if self.beschaedigt:
            raise SpeicherBeschaedigt(
                "Dein Familienspeicher ist beschädigt. Prüfe die Datei."
            )
        if not self.geladen or self.beendet:
            raise FamilienFehler("Lade das Familienmodul erneut.")

    async def async_laden(self) -> None:
        """Load validated data without repairing corrupt files."""
        async with self.sperre:
            if self.geladen:
                self.bereit()
                return

            try:
                vorhanden = await self.hass.async_add_executor_job(
                    _roh_pruefen,
                    self.pfad,
                    self.schluessel,
                )
                daten = await self.store.async_load()

                if daten is None:
                    if vorhanden:
                        raise ValueError("Existing storage returned no data")
                    daten = standard()

                self.daten = daten_pruefen(daten)
            except (OSError, ValueError, TypeError, FamilienFehler) as err:
                self.beschaedigt = True
                raise SpeicherBeschaedigt(
                    "Dein Familienspeicher ist beschädigt oder nicht lesbar. "
                    "Prüfe die Datei, bevor du weitermachst."
                ) from err

            self.geladen = True
            self.beschaedigt = False
            self.beendet = False

    async def async_schreiben(self, daten: dict[str, Any]) -> None:
        """Commit a snapshot while holding the caller's lock."""
        self.bereit()

        if not self.sperre.locked():
            raise RuntimeError("Storage lock required")

        geprueft = daten_pruefen(deepcopy(daten))

        try:
            await self.store.async_save(geprueft)
        except OSError as err:
            raise FamilienFehler(
                "Deine Änderungen konnten nicht gespeichert werden."
            ) from err

        self.daten = geprueft

    async def async_beenden(self) -> None:
        """Stop accepting new writes."""
        async with self.sperre:
            self.beendet = True

    async def async_entfernen(self) -> None:
        """Remove storage even before initial loading."""
        async with self.sperre:
            await self.store.async_remove()
            self.daten = standard()
            self.geladen = False
            self.beschaedigt = False
            self.beendet = True

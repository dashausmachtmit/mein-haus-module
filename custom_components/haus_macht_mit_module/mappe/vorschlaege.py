"""Discover local Home Assistant inventory without reading credentials."""

from __future__ import annotations

from hashlib import sha256

from homeassistant import loader
from homeassistant.const import __version__
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .speicher import GRUPPEN, quelle, risiko

ROUTER = {
    "fritz": "FRITZ!Box",
    "unifi": "UniFi",
    "asuswrt": "ASUS",
    "mikrotik": "MikroTik",
    "opnsense": "OPNsense",
    "openwrt": "OpenWrt",
}

SPEICHER = {
    "synology_dsm": "Synology",
    "qnap": "QNAP",
    "truenas": "TrueNAS",
}

ENERGIE = {
    "enphase_envoy",
    "fronius",
    "fronius_solar",
    "goodwe",
    "growatt_server",
    "huawei_solar",
    "kostal_plenticore",
    "senec",
    "sma",
    "solaredge",
    "solaredge_local",
    "solax",
    "sungrow",
    "tesla_powerwall",
    "victron",
}

# Cloud services that work without an account of the family.
OHNE_KONTO = {
    "analytics",
    "google_translate",
    "holiday",
    "marketplace",
    "met",
    "met_eireann",
    "nina",
    "open_meteo",
    "radio_browser",
    "waze_travel_time",
    "workday",
}

# kind: group, name, purpose, consequence. All of it is only a first draft.
TEXTE = {
    "hausrechner": (
        "technik",
        "Hausrechner mit Home Assistant",
        "Automatik, Ansagen und die Seite „Mein Haus“.",
        "Automatik, Ansagen und das Bedienen über das Handy.",
    ),
    "sicherung": (
        "technik",
        "Sicherung des Hausrechners",
        "Damit sich das Haus auf einem neuen Rechner fortsetzen lässt.",
        "Alle Einstellungen, falls der Hausrechner kaputtgeht.",
    ),
    "bruecke": (
        "technik",
        "Zentrale",
        "Verbindet Geräte im Haus mit dem Hausrechner.",
        "Die Geräte, die darüber laufen, reagieren nicht mehr.",
    ),
    "router": (
        "technik",
        "Router",
        "Internet und WLAN im ganzen Haus.",
        "Alles, was Internet oder WLAN braucht.",
    ),
    "speicher": (
        "technik",
        "Netzwerkspeicher",
        "Dateien, Fotos oder Sicherungen der Familie.",
        "Der Zugriff auf alles, was nur dort liegt.",
    ),
    "energie": (
        "haus",
        "Solaranlage oder Stromspeicher",
        "Strom vom Dach oder aus der Batterie.",
        "",
    ),
    "heizung": (
        "haus",
        "Heizung und Thermostate",
        "Warme Räume.",
        "Nur die Automatik. Prüfe, ob du am Gerät selbst drehen kannst.",
    ),
    "licht": (
        "haus",
        "Licht und Rollläden",
        "Schalter an der Wand, dazu Automatik und Handy.",
        "Nur die Automatik. Prüfe, ob die Schalter weiter gehen.",
    ),
    "schloss": (
        "haus",
        "Türschloss",
        "Öffnen mit dem Handy oder mit einem Code.",
        "Das Öffnen ohne Schlüssel.",
    ),
    "klingel": (
        "haus",
        "Klingel",
        "Meldet Besuch, oft mit Bild auf dem Handy.",
        "Die Meldung auf dem Handy.",
    ),
    "cloud": (
        "dienst",
        "Konto bei",
        "Diese Geräte laufen über den Server des Anbieters.",
        "Ohne das Konto reagieren diese Geräte nicht mehr.",
    ),
}


def _kennung(art: str, ident: str) -> str:
    """Derive a stable opaque identifier."""
    return sha256(f"{art}:{ident}".encode()).hexdigest()[:32]


def _anzeige(name: object) -> str:
    """Use a device name unless it could reveal an account or an address."""
    if not isinstance(name, str):
        return ""

    name = " ".join(name.split())[:60]
    unklar = "@" in name or "://" in name or any(
        teil.count(".") == 3 for teil in name.split()
    )
    return "" if unklar or risiko(name) else name


def _vorschlag(
    art: str,
    ident: str,
    *,
    zusatz: str = "",
    wozu: str | None = None,
) -> dict:
    """Build a suggestion using controlled display text."""
    gruppe, name, aufgabe, folge = TEXTE[art]

    return {
        "gruppe": gruppe,
        "name": f"{name} {zusatz}".strip(),
        "wozu": wozu or aufgabe,
        "folge": folge,
        "herkunft": {
            "art": art,
            "kennung": _kennung(art, ident),
        },
    }


def _klasse(entity) -> str:
    """Read registry device classes without using names."""
    wert = entity.device_class or entity.original_device_class
    return str(getattr(wert, "value", wert) or "")


async def sammeln(hass) -> list[dict]:
    """Collect suggestions exclusively from local metadata."""
    register = dr.async_get(hass)
    geraete = {
        g.id: g for g in (*register.devices, *register.child_devices)
    }
    entitaeten = [
        e
        for e in er.async_get(hass).entities.values()
        if e.disabled_by is None
    ]
    eintraege = [
        e for e in hass.config_entries.async_entries() if e.disabled_by is None
    ]

    ergebnis = {}

    def hinzu(art: str, ident: str, zusatz: str = "", **daten) -> None:
        vorschlag = _vorschlag(art, ident, zusatz=zusatz, **daten)
        ergebnis[quelle(vorschlag["herkunft"])] = vorschlag

    hinzu(
        "hausrechner",
        "home_assistant",
        wozu=(
            "Automatik, Ansagen und die Seite „Mein Haus“. "
            f"Eingerichtet mit Home Assistant {__version__}."
        ),
    )
    hinzu("sicherung", "home_assistant_backup")

    # One entry per lock, doorbell and hub, but only one for all lamps
    # and one for all thermostats. Nobody describes twenty of them.
    for entity in entitaeten:
        bereich = entity.entity_id.partition(".")[0]
        geraet = geraete.get(entity.device_id) if entity.device_id else None
        ident = entity.device_id or entity.config_entry_id or entity.entity_id
        name = _anzeige(geraet and _name(geraet))

        if bereich == "climate":
            hinzu("heizung", "alle")
        elif bereich in {"light", "cover"}:
            hinzu("licht", "alle")
        elif bereich == "lock":
            hinzu("schloss", ident, name)

        if _klasse(entity) in {"doorbell", "doorbell_ring"}:
            hinzu("klingel", ident, name)

    # Child devices hang on their parent, never on a hub of their own.
    for ident in {
        g.via_device_id
        for g in geraete.values()
        if not isinstance(g, dr.ChildDeviceEntry)
    }:
        geraet = geraete.get(ident) if ident else None
        if geraet is not None and geraet.disabled_by is None:
            hinzu("bruecke", ident, _anzeige(_name(geraet)))

    router = {
        e.config_entry_id
        for e in entitaeten
        if e.entity_id.startswith("device_tracker.")
    }

    for entry in eintraege:
        domain, ident = entry.domain, entry.entry_id

        if domain in ROUTER and ident in router:
            hinzu("router", ident, ROUTER[domain])

        if domain in SPEICHER:
            hinzu("speicher", ident, SPEICHER[domain])

        if domain in ENERGIE:
            hinzu("energie", "alle")

        if domain in OHNE_KONTO:
            continue

        try:
            integration = await loader.async_get_integration(hass, domain)
        except loader.IntegrationNotFound:
            continue

        # Helpers and built-in system parts are nobody's account.
        if integration.manifest.get("integration_type") in {
            "entity",
            "helper",
            "system",
        }:
            continue

        iot_class = integration.manifest.get("iot_class", "")

        if isinstance(iot_class, str) and iot_class.startswith("cloud_"):
            hinzu("cloud", ident, integration.name)

    return sorted(
        ergebnis.values(),
        key=lambda v: (
            GRUPPEN.index(v["gruppe"]),
            v["name"].casefold(),
            quelle(v["herkunft"]),
        ),
    )


def _name(geraet) -> str | None:
    return getattr(geraet, "name_by_user", None) or geraet.name


def offen(daten: dict, gefunden: list[dict]) -> list[dict]:
    """Exclude previously handled suggestions."""
    bekannt = set(daten["ignoriert"])

    bekannt.update(
        quelle(e["herkunft"])
        for e in daten["inhalt"]["eintraege"]
        if e["herkunft"]
    )

    return [
        v for v in gefunden
        if quelle(v["herkunft"]) not in bekannt
    ]


def bestand(hass) -> list[str]:
    """Snapshot registry identities without copying configuration."""
    geraete = dr.async_get(hass)

    ergebnis = {
        f"geraet:{_kennung('geraet', g.id)}"
        for g in geraete.devices
        if g.disabled_by is None
    }

    ergebnis.update(
        f"integration:{_kennung('integration', e.entry_id)}"
        for e in hass.config_entries.async_entries()
        if e.disabled_by is None
    )

    return sorted(ergebnis)


def veraendert(hass, daten: dict, aktuell: list[str]) -> dict:
    """Name what was added and count what is gone since the last review."""
    neu = set(aktuell) - set(daten["bestand"])

    namen = {
        _anzeige(_name(g))
        for g in dr.async_get(hass).devices
        if f"geraet:{_kennung('geraet', g.id)}" in neu
    }

    return {
        "neu": sorted(namen - {""}, key=str.casefold)[:20],
        "anzahl_neu": len(neu),
        "anzahl_verschwunden": len(set(daten["bestand"]) - set(aktuell)),
    }


def luecken(daten: dict) -> dict:
    """Calculate actionable gaps and progress."""
    inhalt = daten["inhalt"]
    offen_liste = []
    gesamt = 0

    def pruefe(
        erfuellt: bool,
        art: str,
        hinweis: str,
        ident: str | None = None,
    ) -> None:
        nonlocal gesamt

        gesamt += 1

        if not erfuellt:
            offen_liste.append(
                {
                    "art": art,
                    "eintrag_id": ident,
                    "hinweis": hinweis,
                }
            )

    pruefe(
        bool(inhalt["personen"]),
        "person",
        "Trage eine Person ein, die helfen kann.",
    )

    pruefe(
        bool(inhalt["passwort_ort"]),
        "passwort_ort",
        "Ergänze den Weg zum Passwortmanager.",
    )

    pruefe(
        bool(inhalt["sicherung_geprueft_am"]),
        "sicherung",
        "Prüfe, ob du eine Sicherung zurückspielen kannst.",
    )

    pruefe(
        bool(
            daten["papier_am"]
            and daten["geaendert_am"]
            and daten["papier_am"] >= daten["geaendert_am"]
        ),
        "papier",
        "Erstelle eine aktuelle Papiermappe.",
    )

    for eintrag in inhalt["eintraege"]:
        ident = eintrag["id"]

        if eintrag["gruppe"] in ("haus", "technik"):
            pruefe(
                bool(eintrag["von_hand"]),
                "von_hand",
                "Ergänze die Bedienung von Hand.",
                ident,
            )

        zugang = eintrag["zugang"]

        pruefe(
            zugang["art"] != "offen"
            and (zugang["art"] == "keins" or bool(zugang["hinweis"])),
            "zugang",
            "Ergänze, wo du den Zugang findest.",
            ident,
        )

        ursprung = eintrag["herkunft"] or {}

        if (
            ursprung.get("art") == "schloss"
            or "schloss" in eintrag["name"].casefold()
        ):
            pruefe(
                bool(eintrag["stromausfall"]),
                "stromausfall",
                "Ergänze den Zugang bei Stromausfall.",
                ident,
            )

        probe = daten["proben"].get(ident)

        if probe:
            pruefe(
                probe["ergebnis"] == "klappt",
                "probe",
                "Die letzte Probe hat nicht geklappt. Prüfe die Anleitung.",
                ident,
            )

    return {
        "offen": offen_liste,
        "fertig": gesamt - len(offen_liste),
        "gesamt": gesamt,
    }

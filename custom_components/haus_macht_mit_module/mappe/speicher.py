"""Validate and persist the family handbook."""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from homeassistant.helpers.storage import Store

_LOGGER = logging.getLogger(__name__)

VERSION = 1

GRUPPEN = ("haus", "technik", "dienst", "vertrag")
ZUGAENGE = ("manager", "umschlag", "person", "keins", "offen")
DANACH = ("weiter", "kuendigen", "uebertragen", "fragen")
RHYTHMEN = ("monat", "quartal", "jahr", None)
DRINGLICHKEITEN = ("heute", "woche", "spaeter")

MARKER = re.compile(
    r"(?i)(?:\b|(?<=[a-zäöüß]))(?:passwort|password|kennwort|passphrase|"
    r"zugangscode|sicherheitscode|türcode|tuercode|token|secret|bearer|"
    r"api[ _-]?(?:key|schlüssel)|(?:wlan|netzwerk)[ -]?schlüssel|"
    r"\bpin|\btan|\bcode)\b"
)
ZUWEISUNG = re.compile(r"(?i)\s*(?P<art>[:=]|lautet:?|ist)\s*(?P<wert>\S+)(?P<rest>[^\n]*)")
SPAETER = re.compile(r"[^.\n]{0,40}[:=]\s*(?P<wert>\S+)")
FOLGT = re.compile(r"\s+(?P<wert>\S+)")

# Single words that say where something is, not what it is.
ORTSWORTE = frozenset(
    ["umschlag", "safe", "tresor", "schublade", "ordner", "keller", "büro", "passwortmanager", "manager", "bitwarden", "keepass", "keepassxc", "1password", "schlüsselbund", "notizbuch", "bank", "notar", "keins", "keines", "keine", "nein", "siehe", "unbekannt", "bekannt", "hinterlegt", "gespeichert", "notiert", "geändert", "dort", "geheim", "nötig", "leer", "da", "persönlich"]
)

IBAN = re.compile(
    r"(?<![A-Z0-9])[A-Z]{2}\s*\d\s*\d(?:[\s-]*[A-Z0-9]){11,30}"
)

SERIE = re.compile(r"[A-Za-z0-9_+/=-]{20,}")
KENNUNG = re.compile(r"[a-zA-Z0-9_.:-]{1,128}")
ID = re.compile(r"[a-f0-9]{32}")

EINTRAG_FELDER = {
    "id",
    "gruppe",
    "name",
    "ort",
    "wozu",
    "folge",
    "von_hand",
    "zugang",
    "danach",
    "kosten",
    "frist",
    "dringlichkeit",
    "vertraulich",
    "herkunft",
    "geaendert_am",
    "stromausfall",
}

INHALT_FELDER = {
    "eintraege",
    "personen",
    "erste_schritte",
    "passwort_ort",
    "papier_ort",
    "nachricht",
    "sicherung_geprueft_am",
}

EREIGNISSE = {
    "angelegt",
    "gespeichert",
    "eintrag_gespeichert",
    "eintrag_geloescht",
    "besitzer_gewechselt",
    "uebernommen",
    "vorschlag_angenommen",
    "vorschlag_abgelehnt",
    "probe",
    "angefragt",
    "abgelehnt",
    "freigegeben",
    "automatisch_freigegeben",
    "zurueckgenommen",
    "anfrage_beendet",
    "frist_verlaengert",
    "erinnert",
    "durchgesehen",
    "durchsicht_erinnert",
    "papier_erstellt",
    "vertrauen_geaendert",
}


class Fehler(Exception):
    """Expose safe, predefined error messages."""

    def __init__(self, code: str, meldung: str) -> None:
        super().__init__(meldung)
        self.code = code
        self.meldung = meldung


class Beschaedigt(Fehler):
    """Prevent writes to damaged storage."""

    def __init__(self) -> None:
        super().__init__(
            "service_error",
            "Die Mappe lässt sich nicht sicher lesen. "
            "Die gespeicherte Datei bleibt erhalten.",
        )


def ungueltig(feld: str) -> Fehler:
    """Return a safe validation error."""
    return Fehler("invalid_config", f"Bitte prüfe das Feld {feld}.")


def zeit(wert: datetime) -> str:
    """Serialize an aware timestamp."""
    return wert.astimezone(UTC).isoformat()


def datum(wert: str) -> datetime:
    """Parse an aware timestamp."""
    if not isinstance(wert, str):
        raise ungueltig("Datum")

    try:
        ergebnis = datetime.fromisoformat(wert)
        if ergebnis.tzinfo is None:
            raise ValueError
        return ergebnis.astimezone(UTC)
    except (ValueError, OverflowError):
        raise ungueltig("Datum") from None


def iban(text: str) -> bool:
    """Check candidate prefixes without exposing values."""
    text = text.upper()

    for start in re.finditer(r"(?<![A-Z0-9])[A-Z]{2}\s*\d\s*\d", text):
        match = IBAN.match(text, start.start())
        if not match:
            continue

        wert = re.sub(r"[\s-]", "", match[0])

        for n in range(15, len(wert) + 1):
            if wert[:2] == "DE" and n != 22:
                continue
            if not 2 <= int(wert[2:4]) <= 98:
                continue

            zahl = "".join(str(int(c, 36)) for c in wert[4:n] + wert[:4])

            if int(zahl) % 97 == 1:
                return True

    return False


def _wie_geheimnis(wort: str) -> bool:
    """Digits or symbols inside a word look like a secret."""
    wort = wort.strip("\"'„“”‚‘’.,;()!?")
    if wort.casefold() in ORTSWORTE or len(wort) < 3:
        return False
    return any(c.isdigit() for c in wort) or bool(
        re.search(r"\w[!#$%&*+@^~=?]|[!#$%&*+@^~=?]\w", wort)
    )


def _zugang(text: str) -> bool:
    """Detect a written-down secret, but let its location pass."""
    for treffer in MARKER.finditer(text):
        rest = text[treffer.end():]

        zuweisung = ZUWEISUNG.match(rest)
        if zuweisung:
            wort = zuweisung["wert"].strip("\"'„“”‚‘’.,;()!?")
            allein = not zuweisung["rest"].strip(" .!\"“”'")
            if _wie_geheimnis(zuweisung["wert"]) or (
                allein and wort and wort.casefold() not in ORTSWORTE
            ):
                return True
            continue

        folgt = FOLGT.match(rest)
        if folgt:
            wort = folgt["wert"].strip("\"'„“”‚‘’.,;()!?").casefold()
            allein = not rest[folgt.end():].split("\n")[0].strip()
            if _wie_geheimnis(folgt["wert"]) or (
                allein and wort and wort not in ORTSWORTE
            ):
                return True

        spaeter = SPAETER.match(rest)
        if spaeter and _wie_geheimnis(spaeter["wert"]):
            return True

    return False


def risiko(text: str) -> str | None:
    """Return a risk category."""
    text = unicodedata.normalize("NFKC", text)

    if _zugang(text) or iban(text) or "PRIVATE KEY-----" in text:
        return "geheim"

    for teil in SERIE.findall(text):
        if teil.startswith(("ghp_", "sk-", "eyJ", "AKIA", "xoxb-")):
            return "geheim"

        if len(set(teil)) >= 9 and (
            (any(c.isalpha() for c in teil) and any(c.isdigit() for c in teil))
            or (sum(c.isupper() for c in teil) >= 4 and not teil.isupper())
        ):
            return "serie"

    return None


def textfeld(
    wert: object,
    feld: str,
    maximum: int,
    *,
    bestaetigt: bool | None = False,
    pflicht: bool = False,
) -> str:
    """Normalize and inspect user text."""
    if not isinstance(wert, str) or len(wert) > maximum:
        raise ungueltig(feld)

    wert = wert.strip()

    if pflicht and not wert:
        raise ungueltig(feld)

    if any(
        unicodedata.category(c) in {"Cc", "Cs", "Cf"} and c not in "\n\t\r"
        for c in wert
    ):
        raise ungueltig(feld)

    # Stored text was inspected when it was entered. Checking it again would
    # lock the handbook as soon as a newer version gets stricter.
    art = None if bestaetigt is None else risiko(wert)

    if art == "geheim":
        raise Fehler(
            "invalid_config",
            f"Im Feld {feld} könnte ein Zugang oder eine IBAN stehen. "
            "Trage nur ein, wo du die Angaben findest.",
        )

    if art == "serie" and not bestaetigt:
        raise Fehler(
            "invalid_config",
            f"Das Feld {feld} enthält eine lange Zeichenfolge. "
            "Prüfe sie. Eine Seriennummer kannst du bestätigen.",
        )

    return wert


def objekt(wert: object, erlaubt: set[str], feld: str) -> dict:
    """Reject unexpected fields."""
    if not isinstance(wert, dict) or set(wert) - erlaubt:
        raise ungueltig(feld)
    return wert


def liste(wert: object, maximum: int, feld: str) -> list:
    """Validate a bounded list."""
    if not isinstance(wert, list) or len(wert) > maximum:
        raise ungueltig(feld)
    return wert


def zahl(wert: object, minimum: int, maximum: int, feld: str) -> int:
    """Validate an integer without accepting booleans."""
    if type(wert) is not int or not minimum <= wert <= maximum:
        raise ungueltig(feld)
    return wert


def auswahl(wert: object, erlaubt: tuple, feld: str):
    """Validate a string enumeration."""
    if wert not in erlaubt:
        raise ungueltig(feld)
    return wert


def wahrheit(wert: object, feld: str) -> bool:
    """Validate a boolean."""
    if type(wert) is not bool:
        raise ungueltig(feld)
    return wert


def kennung(wert: object, feld: str = "Kennung") -> str:
    """Validate a machine identifier."""
    if not isinstance(wert, str) or not KENNUNG.fullmatch(wert):
        raise ungueltig(feld)
    return wert


def eintrag_id(wert: object) -> str:
    """Validate an item identifier."""
    if not isinstance(wert, str) or not ID.fullmatch(wert):
        raise ungueltig("Eintrag")
    return wert


def herkunft(wert: object) -> dict | None:
    """Validate discovery metadata."""
    if wert is None:
        return None

    daten = objekt(wert, {"art", "kennung"}, "Herkunft")

    return {
        "art": kennung(daten.get("art"), "Herkunft"),
        "kennung": kennung(daten.get("kennung"), "Herkunft"),
    }


def quelle(wert: dict) -> str:
    """Build a stable discovery key."""
    return f"{wert['art']}:{wert['kennung']}"


def eintrag(
    daten: dict,
    jetzt: datetime,
    *,
    alt: dict | None = None,
    bestaetigt: bool = False,
    entdeckt: dict | None = None,
) -> dict:
    """Build a canonical handbook entry."""
    daten = objekt(daten, EINTRAG_FELDER, "Eintrag")

    gruppe = auswahl(daten.get("gruppe"), GRUPPEN, "Gruppe")

    zugang = objekt(
        daten.get("zugang", {}),
        {"art", "hinweis"},
        "Zugang",
    )

    kosten = objekt(
        daten.get("kosten", {}),
        {"betrag_cent", "rhythmus"},
        "Kosten",
    )

    betrag = zahl(
        kosten.get("betrag_cent", 0),
        0,
        100_000_000_000,
        "Betrag",
    )

    rhythmus = auswahl(
        kosten.get("rhythmus"),
        RHYTHMEN,
        "Rhythmus",
    )

    if betrag and rhythmus is None:
        raise ungueltig("Rhythmus")

    def lesen(feld: str, maximum: int, titel: str) -> str:
        return textfeld(
            daten.get(feld, ""),
            titel,
            maximum,
            bestaetigt=bestaetigt,
        )

    ursprung = alt["herkunft"] if alt else entdeckt

    if "herkunft" in daten and daten["herkunft"] != ursprung:
        raise ungueltig("Herkunft")

    if "id" in daten and (alt is None or daten["id"] != alt["id"]):
        raise ungueltig("Eintrag")

    ergebnis = {
        "id": alt["id"] if alt else uuid4().hex,
        "gruppe": gruppe,
        "name": textfeld(
            daten.get("name"),
            "Name",
            120,
            bestaetigt=bestaetigt,
            pflicht=True,
        ),
        "ort": lesen("ort", 300, "Ort"),
        "wozu": lesen("wozu", 600, "Aufgabe"),
        "folge": lesen("folge", 600, "Folge"),
        "von_hand": lesen("von_hand", 1200, "Bedienung von Hand"),
        "stromausfall": lesen("stromausfall", 600, "Stromausfall"),
        "zugang": {
            "art": auswahl(zugang.get("art", "offen"), ZUGAENGE, "Zugang"),
            "hinweis": textfeld(
                zugang.get("hinweis", ""),
                "Zugangshinweis",
                300,
                bestaetigt=bestaetigt,
            ),
        },
        "danach": auswahl(daten.get("danach", "fragen"), DANACH, "Danach"),
        "kosten": {"betrag_cent": betrag, "rhythmus": rhythmus},
        "frist": lesen("frist", 300, "Frist"),
        "dringlichkeit": auswahl(
            daten.get("dringlichkeit", "spaeter"),
            DRINGLICHKEITEN,
            "Dringlichkeit",
        ),
        "vertraulich": wahrheit(
            daten.get("vertraulich", gruppe != "haus"),
            "Vertraulichkeit",
        ),
        "herkunft": ursprung,
        "geaendert_am": zeit(jetzt),
    }

    if alt is not None:
        vergleich = {**ergebnis, "geaendert_am": alt["geaendert_am"]}
        if vergleich == alt:
            return vergleich

    return ergebnis


def person(daten: dict, bestaetigt: bool) -> dict:
    """Validate a contact."""
    daten = objekt(
        daten,
        {"name", "beziehung", "hilfe", "telefon"},
        "Person",
    )

    return {
        feld: textfeld(
            daten.get(feld, ""),
            titel,
            maximum,
            bestaetigt=bestaetigt,
            pflicht=feld == "name",
        )
        for feld, titel, maximum in (
            ("name", "Name", 120),
            ("beziehung", "Beziehung", 120),
            ("hilfe", "Hilfe", 400),
            ("telefon", "Telefon", 60),
        )
    }


def inhalt(
    daten: dict,
    bisher: dict,
    jetzt: datetime,
    *,
    bestaetigt: bool = False,
) -> dict:
    """Validate a complete editable document."""
    daten = objekt(daten, INHALT_FELDER, "Mappe")

    if set(daten) != INHALT_FELDER:
        raise ungueltig("Mappe")

    alt = {e["id"]: e for e in bisher["eintraege"]}
    ergebnis = []
    ids = set()

    for roh in liste(daten["eintraege"], 300, "Einträge"):
        roh = objekt(roh, EINTRAG_FELDER, "Eintrag")
        vorher = None

        if "id" in roh:
            ident = eintrag_id(roh["id"])
            if ident not in alt or ident in ids:
                raise ungueltig("Eintrag")
            vorher = alt[ident]

        neu = eintrag(
            roh,
            jetzt,
            alt=vorher,
            bestaetigt=bestaetigt,
        )

        ids.add(neu["id"])
        ergebnis.append(neu)

    geprueft = daten["sicherung_geprueft_am"]

    if geprueft is not None:
        zeitpunkt = datum(geprueft)
        if zeitpunkt > jetzt:
            raise ungueltig("Sicherungsprobe")
        geprueft = zeit(zeitpunkt)

    return {
        "eintraege": ergebnis,
        "personen": [
            person(p, bestaetigt)
            for p in liste(daten["personen"], 12, "Personen")
        ],
        "erste_schritte": [
            textfeld(
                s,
                "Erste Schritte",
                300,
                bestaetigt=bestaetigt,
                pflicht=True,
            )
            for s in liste(daten["erste_schritte"], 20, "Erste Schritte")
        ],
        "passwort_ort": textfeld(
            daten["passwort_ort"],
            "Ort des Passwortmanagers",
            500,
            bestaetigt=bestaetigt,
        ),
        "papier_ort": textfeld(
            daten["papier_ort"],
            "Ort der Papiermappe",
            500,
            bestaetigt=bestaetigt,
        ),
        "nachricht": textfeld(
            daten["nachricht"],
            "Nachricht",
            2000,
            bestaetigt=bestaetigt,
        ),
        "sicherung_geprueft_am": geprueft,
    }


def leer() -> dict:
    """Create an independent empty state."""
    return {
        "revision": 0,
        "besitzer": None,
        "inhalt": {
            "eintraege": [],
            "personen": [],
            "erste_schritte": [],
            "passwort_ort": "",
            "papier_ort": "",
            "nachricht": "",
            "sicherung_geprueft_am": None,
        },
        "vertrauen": [],
        "wartezeit": 7,
        "durchsicht_monate": 6,
        "durchgesehen_am": None,
        "durchsicht_erinnert_am": None,
        "geaendert_am": None,
        "papier_am": None,
        "anfrage": None,
        "freigegeben": [],
        "abgelehnt": {},
        "proben": {},
        "verlauf": [],
        "ignoriert": [],
        "bestand": [],
        "uhr": None,
    }


def pruefe_speicher(daten: dict) -> None:
    """Validate persisted content and security state."""
    muster = leer()

    if not isinstance(daten, dict) or set(daten) != set(muster):
        raise Beschaedigt

    zahl(daten["revision"], 0, 2**63 - 1, "Revision")
    kennung(daten["besitzer"], "Besitzer")
    zahl(daten["wartezeit"], 1, 30, "Wartezeit")

    if daten["durchsicht_monate"] not in (3, 6, 12):
        raise Beschaedigt

    for feld in (
        "durchgesehen_am",
        "durchsicht_erinnert_am",
        "geaendert_am",
        "papier_am",
        "uhr",
    ):
        if daten[feld] is not None:
            datum(daten[feld])

    if any(
        daten[f] is None
        for f in ("durchgesehen_am", "geaendert_am", "uhr")
    ):
        raise Beschaedigt

    jetzt = datum(daten["uhr"])
    dokument = daten["inhalt"]

    for e in liste(dokument["eintraege"], 300, "Einträge"):
        eintrag_id(e["id"])
        datum(e["geaendert_am"])
        herkunft(e["herkunft"])

    if inhalt(dokument, dokument, jetzt, bestaetigt=None) != dokument:
        raise Beschaedigt

    for feld in ("vertrauen", "freigegeben"):
        werte = liste(daten[feld], 1000, "Konten")
        if len(werte) != len(set(werte)):
            raise Beschaedigt
        for wert in werte:
            kennung(wert)

    vertrauen = set(daten["vertrauen"])

    if daten["besitzer"] in vertrauen:
        raise Beschaedigt

    if not set(daten["freigegeben"]) <= vertrauen:
        raise Beschaedigt

    anfrage = daten["anfrage"]

    if anfrage is not None:
        if set(anfrage) != {
            "user_id",
            "gestellt_am",
            "faellig_am",
            "erinnert_am",
        }:
            raise Beschaedigt

        if (
            anfrage["user_id"] not in vertrauen
            or anfrage["user_id"] in daten["freigegeben"]
        ):
            raise Beschaedigt

        if datum(anfrage["faellig_am"]) <= datum(anfrage["gestellt_am"]):
            raise Beschaedigt

        if anfrage["erinnert_am"] is not None:
            datum(anfrage["erinnert_am"])

    if not isinstance(daten["abgelehnt"], dict):
        raise Beschaedigt

    for konto, wann in daten["abgelehnt"].items():
        kennung(konto)
        datum(wann)

    ids = {e["id"] for e in dokument["eintraege"]}

    if not isinstance(daten["proben"], dict):
        raise Beschaedigt

    for ident, probe in daten["proben"].items():
        if ident not in ids or set(probe) != {"ergebnis", "am", "user_id"}:
            raise Beschaedigt

        auswahl(probe["ergebnis"], ("klappt", "klappt_nicht"), "Probe")
        datum(probe["am"])
        kennung(probe["user_id"])

    for feld in ("ignoriert", "bestand"):
        for wert in liste(daten[feld], 100000, "Bestand"):
            if not isinstance(wert, str) or not re.fullmatch(
                r"[a-zA-Z0-9_.:-]{1,260}", wert
            ):
                raise Beschaedigt

    for zeile in liste(daten["verlauf"], 300, "Verlauf"):
        if set(zeile) != {"wer", "was", "wann", "ziel"}:
            raise Beschaedigt

        kennung(zeile["wer"])
        datum(zeile["wann"])

        if zeile["was"] not in EREIGNISSE:
            raise Beschaedigt

        if zeile["ziel"] is not None:
            kennung(zeile["ziel"])


def _vorpruefung(pfad: str, schluessel: str) -> bool:
    """Inspect the original envelope before Store can recover it."""
    try:
        roh = Path(pfad).read_bytes()
    except FileNotFoundError:
        return False

    umschlag = json.loads(roh)

    if (
        not isinstance(umschlag, dict)
        or umschlag.get("key") != schluessel
        or umschlag.get("version") != VERSION
        or umschlag.get("minor_version", 1) != 1
        or "data" not in umschlag
    ):
        raise Beschaedigt

    pruefe_speicher(umschlag["data"])
    return True


class Speicher:
    """Keep damaged storage read-only."""

    def __init__(self, hass, eintrag_id_: str) -> None:
        self.hass = hass
        self.schluessel = f"haus_macht_mit.mappe.{eintrag_id_}"
        self.store = Store(
            hass,
            VERSION,
            self.schluessel,
            private=True,
            atomic_writes=True,
        )
        self.geladen = False
        self.defekt = False

    async def async_laden(self) -> dict:
        """Load a verified store."""
        if self.defekt:
            raise Beschaedigt

        try:
            vorhanden = await self.hass.async_add_executor_job(
                _vorpruefung,
                self.store.path,
                self.schluessel,
            )

            daten = await self.store.async_load()

            if daten is None:
                if vorhanden:
                    raise Beschaedigt
                daten = leer()
            else:
                pruefe_speicher(daten)

        except Exception:
            self.defekt = True
            raise Beschaedigt from None

        self.geladen = True
        return daten

    async def async_speichern(self, daten: dict) -> None:
        """Commit a complete validated state."""
        if self.defekt or not self.geladen:
            raise Beschaedigt

        try:
            pruefe_speicher(daten)
            await self.store.async_save(daten)
        except Exception as err:
            # Never log the content, only what kind of error it was.
            _LOGGER.error("Handbook not saved: %s", type(err).__name__)
            raise Fehler(
                "service_error",
                "Die Mappe konnte nicht sicher gespeichert werden.",
            ) from None

    async def async_entfernen(self) -> None:
        """Remove storage even before loading."""
        await self.store.async_remove()
        self.geladen = False
        self.defekt = False

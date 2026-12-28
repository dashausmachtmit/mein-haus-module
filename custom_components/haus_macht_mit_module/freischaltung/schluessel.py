"""Verify offline activation keys."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PublicKey,
)

# Production verification keys by key ID.
OEFFENTLICH: dict[int, str] = {
    2: "67a48a8a9337452f08efaf3e2f24fb377fb0413eab1bb91445bd2236ac6559e2",
}

# Never add test keys to the production key ring.
TEST_OEFFENTLICH: dict[int, str] = {}

# Lowercase hexadecimal purchase identifiers.
GESPERRT: frozenset[str] = frozenset()

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
KONTEXT = b"dashausmachtmit/modul/v1\0"
EPOCHE = date(2026, 1, 1)

_ZIFFERN = {zeichen: wert for wert, zeichen in enumerate(ALPHABET)}
_ERSATZ = str.maketrans({"O": "0", "I": "1", "L": "1"})
_TRENNER = frozenset("-'\"`„“”‚‘’«»‹›‐‑‒–—−")


class Fehlerart(StrEnum):
    """Describe actionable verification failures."""

    UNVOLLSTAENDIG = "unvollstaendig"
    TIPPFEHLER = "tippfehler"
    TESTSCHLUESSEL = "testschluessel"
    UNBEKANNT = "unbekannt"
    GESPERRT = "gesperrt"


_TEXTE = {
    Fehlerart.UNVOLLSTAENDIG: (
        "Der Schlüssel ist unvollständig. Kopiere ihn noch einmal vollständig."
    ),
    Fehlerart.TIPPFEHLER: (
        "Der Schlüssel stimmt nicht. Prüfe ihn oder kopiere ihn noch einmal."
    ),
    Fehlerart.TESTSCHLUESSEL: (
        "Dieser Schlüssel ist nur zum Testen gedacht. "
        "Verwende deinen gekauften Schlüssel."
    ),
    Fehlerart.UNBEKANNT: (
        "Diesen Schlüssel kennt deine Erweiterung nicht. "
        "Kopiere ihn noch einmal vollständig. "
        "Hilft das nicht, aktualisiere zuerst die Erweiterung."
    ),
    Fehlerart.GESPERRT: (
        "Dieser Schlüssel gilt nicht mehr, weil der Kauf erstattet wurde."
    ),
}


class Schluesselfehler(ValueError):
    """Expose a safe error without the submitted key."""

    def __init__(self, art: Fehlerart) -> None:
        self.art = art
        super().__init__(_TEXTE[art])


@dataclass(frozen=True, slots=True)
class Nachweis:
    """Hold verified purchase information."""

    kaufnummer: str
    kuerzel: str
    test: bool
    ausgestellt: date
    kid: int


def normalisieren(eingabe: str) -> str:
    """Remove harmless formatting and normalize aliases."""

    if not isinstance(eingabe, str):
        raise Schluesselfehler(Fehlerart.TIPPFEHLER)

    if len(eingabe) > 4096:
        raise Schluesselfehler(Fehlerart.TIPPFEHLER)

    teile: list[str] = []

    for zeichen in eingabe:
        if zeichen.isspace() or zeichen in _TRENNER:
            continue

        if unicodedata.category(zeichen) == "Cf":
            continue

        if not zeichen.isascii():
            raise Schluesselfehler(Fehlerart.TIPPFEHLER)

        teile.append(zeichen.upper())

    text = "".join(teile).translate(_ERSATZ)

    # A payload always starts with zero, so the prefix is never ambiguous.
    text = text.removeprefix("MH1")

    if len(text) < 128:
        raise Schluesselfehler(Fehlerart.UNVOLLSTAENDIG)

    if len(text) != 128:
        raise Schluesselfehler(Fehlerart.TIPPFEHLER)

    if any(zeichen not in _ZIFFERN for zeichen in text):
        raise Schluesselfehler(Fehlerart.TIPPFEHLER)

    return text


def dekodieren(text: str) -> bytes:
    """Decode exactly 640 Crockford Base32 bits."""

    if len(text) != 128:
        raise Schluesselfehler(Fehlerart.TIPPFEHLER)

    wert = 0

    try:
        for zeichen in text:
            wert = (wert << 5) | _ZIFFERN[zeichen]
    except KeyError:
        raise Schluesselfehler(Fehlerart.TIPPFEHLER) from None

    return wert.to_bytes(80, "big")


def formatieren(daten: bytes) -> str:
    """Encode an existing signed key for display."""

    if len(daten) != 80:
        raise ValueError("Der Schlüssel muss genau 80 Byte enthalten.")

    wert = int.from_bytes(daten, "big")
    text = "".join(
        ALPHABET[(wert >> verschiebung) & 31]
        for verschiebung in range(635, -1, -5)
    )

    return "MH1-" + "-".join(
        text[index : index + 8] for index in range(0, 128, 8)
    )


def gesperrt(kaufnummer: str) -> bool:
    """Check the local revocation list."""

    return kaufnummer.lower() in GESPERRT


def pruefen(eingabe: str, *, testbetrieb: bool = False) -> Nachweis:
    """Verify the signature and product information."""

    text = normalisieren(eingabe)
    daten = dekodieren(text)

    nutzlast = daten[:16]
    unterschrift = daten[16:]

    version, merker, kid, produkt = nutzlast[:4]

    if version != 1 or produkt != 1 or merker & 0xFE:
        raise Schluesselfehler(Fehlerart.UNBEKANNT)

    test = bool(merker & 1)

    if test and not testbetrieb:
        raise Schluesselfehler(Fehlerart.TESTSCHLUESSEL)

    schluesselbund = TEST_OEFFENTLICH if test else OEFFENTLICH
    hexwert = schluesselbund.get(kid)

    if hexwert is None:
        raise Schluesselfehler(Fehlerart.UNBEKANNT)

    try:
        schluessel = Ed25519PublicKey.from_public_bytes(
            bytes.fromhex(hexwert)
        )
    except (TypeError, ValueError):
        raise Schluesselfehler(Fehlerart.UNBEKANNT) from None

    try:
        schluessel.verify(unterschrift, KONTEXT + nutzlast)
    except InvalidSignature:
        raise Schluesselfehler(Fehlerart.TIPPFEHLER) from None

    kaufnummer = nutzlast[6:16].hex()

    if gesperrt(kaufnummer):
        raise Schluesselfehler(Fehlerart.GESPERRT)

    tage = int.from_bytes(nutzlast[4:6], "big")

    return Nachweis(
        kaufnummer=kaufnummer,
        kuerzel=text[-8:],
        test=test,
        ausgestellt=EPOCHE + timedelta(days=tage),
        kid=kid,
    )

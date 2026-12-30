"""Test offline key verification."""

from __future__ import annotations

from datetime import date

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
)

from custom_components.haus_macht_mit_module.freischaltung import schluessel
from custom_components.haus_macht_mit_module.freischaltung.schluessel import (
    ALPHABET,
    KONTEXT,
    Fehlerart,
    Schluesselfehler,
    dekodieren,
    formatieren,
    normalisieren,
    pruefen,
)

KAUFNUMMER = bytes.fromhex("0123456789abcdef0123")


@pytest.fixture
def privat(monkeypatch: pytest.MonkeyPatch) -> Ed25519PrivateKey:
    """Create an isolated production key ring."""

    privat = Ed25519PrivateKey.generate()
    hexwert = privat.public_key().public_bytes_raw().hex()

    monkeypatch.setattr(schluessel, "OEFFENTLICH", {7: hexwert})
    monkeypatch.setattr(schluessel, "TEST_OEFFENTLICH", {})
    monkeypatch.setattr(schluessel, "GESPERRT", frozenset())

    return privat


def _erzeugen(
    privat: Ed25519PrivateKey,
    *,
    version: int = 1,
    merker: int = 0,
    kid: int = 7,
    produkt: int = 1,
    tag: int = 31,
    kaufnummer: bytes = KAUFNUMMER,
) -> str:
    """Sign a synthetic purchase payload."""

    nutzlast = (
        bytes((version, merker, kid, produkt))
        + tag.to_bytes(2, "big")
        + kaufnummer
    )

    unterschrift = privat.sign(KONTEXT + nutzlast)

    return formatieren(nutzlast + unterschrift)


def test_gueltig(privat: Ed25519PrivateKey) -> None:
    text = _erzeugen(privat)
    nachweis = pruefen(text)

    assert nachweis.kaufnummer == KAUFNUMMER.hex()
    assert nachweis.ausgestellt == date(2026, 2, 1)
    assert nachweis.kid == 7
    assert nachweis.test is False
    assert nachweis.kuerzel == text[-8:]


def test_format(privat: Ed25519PrivateKey) -> None:
    text = _erzeugen(privat)
    teile = text.split("-")

    assert teile[0] == "MH1"
    assert len(teile) == 17
    assert all(len(teil) == 8 for teil in teile[1:])

    zeichen = normalisieren(text)

    assert len(zeichen) == 128
    assert len(dekodieren(zeichen)) == 80
    assert formatieren(dekodieren(zeichen)) == text


def test_jede_einzelne_stelle(privat: Ed25519PrivateKey) -> None:
    text = normalisieren(_erzeugen(privat))

    for index, vorher in enumerate(text):
        nachher = ALPHABET[(ALPHABET.index(vorher) + 1) % 32]
        veraendert = text[:index] + nachher + text[index + 1 :]

        with pytest.raises(Schluesselfehler):
            pruefen(veraendert)


def test_jedes_einzelne_bit(privat: Ed25519PrivateKey) -> None:
    daten = dekodieren(normalisieren(_erzeugen(privat)))

    for index in range(640):
        veraendert = bytearray(daten)
        veraendert[index // 8] ^= 1 << (index % 8)

        with pytest.raises(Schluesselfehler):
            pruefen(formatieren(bytes(veraendert)))


@pytest.mark.parametrize("anzahl", [0, 1, 8, 63, 120, 124, 127])
def test_abgeschnitten(
    privat: Ed25519PrivateKey,
    anzahl: int,
) -> None:
    text = normalisieren(_erzeugen(privat))[:anzahl]

    with pytest.raises(Schluesselfehler) as fehler:
        pruefen(text)

    assert fehler.value.art == Fehlerart.UNVOLLSTAENDIG


def test_unterschrift_falsch(privat: Ed25519PrivateKey) -> None:
    daten = bytearray(dekodieren(normalisieren(_erzeugen(privat))))
    daten[-1] ^= 1

    with pytest.raises(Schluesselfehler) as fehler:
        pruefen(formatieren(bytes(daten)))

    assert fehler.value.art == Fehlerart.TIPPFEHLER


def test_mail_umbruch(privat: Ed25519PrivateKey) -> None:
    text = _erzeugen(privat)

    eingabe = (
        "„\u200b"
        + text.lower().replace("-", " \r\n\u00ad-\u200b")
        + "\ufeff”"
    )

    assert pruefen(eingabe) == pruefen(text)


def test_ohne_vorsatz(privat: Ed25519PrivateKey) -> None:
    text = _erzeugen(privat)

    assert pruefen(text[4:]) == pruefen(text)


def test_lesefehler(privat: Ed25519PrivateKey) -> None:
    text = normalisieren(_erzeugen(privat))

    assert pruefen(text.replace("0", "o")) == pruefen(text)
    assert pruefen(text.replace("1", "i")) == pruefen(text)
    assert pruefen(text.replace("1", "L")) == pruefen(text)


@pytest.mark.parametrize("zeichen", ["U", "!", "@", "/", "ä", "ß"])
def test_ungueltige_zeichen(
    privat: Ed25519PrivateKey,
    zeichen: str,
) -> None:
    text = normalisieren(_erzeugen(privat))

    with pytest.raises(Schluesselfehler) as fehler:
        pruefen(text[:-1] + zeichen)

    assert fehler.value.art == Fehlerart.TIPPFEHLER


def test_zu_lang(privat: Ed25519PrivateKey) -> None:
    with pytest.raises(Schluesselfehler) as fehler:
        pruefen(_erzeugen(privat) + "0")

    assert fehler.value.art == Fehlerart.TIPPFEHLER


def test_testschluessel(
    privat: Ed25519PrivateKey,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    testprivat = Ed25519PrivateKey.generate()

    monkeypatch.setattr(
        schluessel,
        "TEST_OEFFENTLICH",
        {7: testprivat.public_key().public_bytes_raw().hex()},
    )

    text = _erzeugen(testprivat, merker=1)

    with pytest.raises(Schluesselfehler) as fehler:
        pruefen(text)

    assert fehler.value.art == Fehlerart.TESTSCHLUESSEL
    assert pruefen(text, testbetrieb=True).test

    falscher_bund = _erzeugen(privat, merker=1)

    with pytest.raises(Schluesselfehler) as fehler:
        pruefen(falscher_bund, testbetrieb=True)

    assert fehler.value.art == Fehlerart.TIPPFEHLER


def test_testschluessel_ohne_merker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    privat = Ed25519PrivateKey.generate()

    monkeypatch.setattr(schluessel, "OEFFENTLICH", {})
    monkeypatch.setattr(
        schluessel,
        "TEST_OEFFENTLICH",
        {7: privat.public_key().public_bytes_raw().hex()},
    )

    with pytest.raises(Schluesselfehler) as fehler:
        pruefen(_erzeugen(privat), testbetrieb=True)

    assert fehler.value.art == Fehlerart.UNBEKANNT


@pytest.mark.parametrize(
    "aenderung",
    [
        {"kid": 99},
        {"version": 2},
        {"produkt": 2},
        {"merker": 2},
        {"merker": 128},
    ],
)
def test_unbekannte_ausgabe(
    privat: Ed25519PrivateKey,
    aenderung: dict[str, int],
) -> None:
    with pytest.raises(Schluesselfehler) as fehler:
        pruefen(_erzeugen(privat, **aenderung))

    assert fehler.value.art == Fehlerart.UNBEKANNT
    assert "aktualisiere zuerst die Erweiterung" in str(fehler.value)


def test_gesperrt(
    privat: Ed25519PrivateKey,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        schluessel,
        "GESPERRT",
        frozenset({KAUFNUMMER.hex()}),
    )

    with pytest.raises(Schluesselfehler) as fehler:
        pruefen(_erzeugen(privat))

    assert fehler.value.art == Fehlerart.GESPERRT


def test_ausstellung_in_zukunft(privat: Ed25519PrivateKey) -> None:
    nachweis = pruefen(_erzeugen(privat, tag=65535))

    assert nachweis.ausgestellt > date(2100, 1, 1)


def test_fehler_enthaelt_keinen_schluessel(
    privat: Ed25519PrivateKey,
) -> None:
    text = _erzeugen(privat, kid=99)

    with pytest.raises(Schluesselfehler) as fehler:
        pruefen(text)

    assert text not in str(fehler.value)
    assert text not in repr(fehler.value)

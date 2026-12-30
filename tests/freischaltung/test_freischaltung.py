"""Test keys and module access."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
)

from custom_components.haus_macht_mit_module import freischaltung
from custom_components.haus_macht_mit_module.freischaltung import (
    Freischaltung,
    ZuVieleVersuche,
    schluessel,
)
from custom_components.haus_macht_mit_module.freischaltung.schluessel import (
    KONTEXT,
    Schluesselfehler,
    formatieren,
)
from custom_components.haus_macht_mit_module.freischaltung.speicher import (
    Kauf,
    Speicherfehler,
)

pytestmark = pytest.mark.asyncio

ECHTE_FREISCHALTUNG = True
KAUFNUMMER = bytes.fromhex("11223344556677889900")


class Testspeicher:
    """Keep the receipt across simulated restarts."""

    __test__ = False

    def __init__(self) -> None:
        self.kauf: Kauf | None = None
        self.beschaedigt = False
        self.defekt = False

    async def async_laden(self) -> tuple[Kauf | None, bool]:
        return self.kauf, self.beschaedigt

    async def async_speichern(self, kauf: Kauf | None) -> None:
        if self.defekt:
            raise Speicherfehler
        self.kauf = kauf


@pytest.fixture
def umgebung(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Create an isolated environment with its own key pair."""

    speicher = Testspeicher()
    uhr = SimpleNamespace(takt=0.0)
    anzeigen, entfernen = Mock(), Mock()
    meldung = freischaltung.persistent_notification

    monkeypatch.setattr(freischaltung, "Speicher", lambda *_: speicher)
    monkeypatch.setattr(Freischaltung, "_takt", lambda _self: uhr.takt)
    monkeypatch.setattr(meldung, "async_create", anzeigen)
    monkeypatch.setattr(meldung, "async_dismiss", entfernen)

    privat = Ed25519PrivateKey.generate()
    monkeypatch.setattr(
        schluessel,
        "OEFFENTLICH",
        {7: privat.public_key().public_bytes_raw().hex()},
    )
    monkeypatch.setattr(schluessel, "GESPERRT", frozenset())

    nutzlast = bytes((1, 0, 7, 1, 0, 0)) + KAUFNUMMER

    return SimpleNamespace(
        uhr=uhr,
        speicher=speicher,
        anzeigen=anzeigen,
        entfernen=entfernen,
        erstellen=lambda: Freischaltung(Mock(), "test", Mock()),
        text=formatieren(nutzlast + privat.sign(KONTEXT + nutzlast)),
    )


async def test_ohne_schluessel_zu(umgebung: SimpleNamespace) -> None:
    modul = umgebung.erstellen()
    assert not modul.frei()
    await modul.async_laden()
    assert not modul.frei()
    assert umgebung.anzeigen.call_count == 0


async def test_kauf_neustart_entfernen(umgebung: SimpleNamespace) -> None:
    modul = umgebung.erstellen()
    await modul.async_laden()
    await modul.async_einloesen(umgebung.text)
    assert modul.frei()
    assert umgebung.text not in repr(umgebung.speicher.kauf)
    await modul.async_beenden()

    neu = umgebung.erstellen()
    await neu.async_laden()
    assert neu.frei()

    await neu.async_entfernen()
    assert not neu.frei()
    assert umgebung.speicher.kauf is None


async def test_kid_spaeter_unbekannt(umgebung, monkeypatch) -> None:
    modul = umgebung.erstellen()
    await modul.async_laden()
    await modul.async_einloesen(umgebung.text)
    monkeypatch.setattr(schluessel, "OEFFENTLICH", {})

    neu = umgebung.erstellen()
    await neu.async_laden()
    assert neu.frei()


async def test_erstatteter_kauf(umgebung, monkeypatch) -> None:
    modul = umgebung.erstellen()
    await modul.async_laden()
    await modul.async_einloesen(umgebung.text)
    monkeypatch.setattr(schluessel, "GESPERRT", frozenset({KAUFNUMMER.hex()}))

    assert not modul.frei()
    with pytest.raises(Schluesselfehler, match="erstattet"):
        await modul.async_einloesen(umgebung.text)


async def test_testkauf_oeffnet_nichts(umgebung, monkeypatch) -> None:
    umgebung.speicher.kauf = Kauf("a" * 20, "ABCDEFGH", True)
    modul = umgebung.erstellen()
    await modul.async_laden()
    assert not modul.frei()
    monkeypatch.setattr(Freischaltung, "testbetrieb", True)
    assert modul.frei()


async def test_beschaedigt_wird_gemeldet(umgebung) -> None:
    umgebung.speicher.beschaedigt = True
    modul = umgebung.erstellen()
    await modul.async_laden()
    assert not modul.frei()
    assert "noch einmal ein" in umgebung.anzeigen.call_args.args[1]

    await modul.async_einloesen(umgebung.text)
    assert modul.frei()
    assert umgebung.entfernen.call_count == 1


@pytest.mark.parametrize(
    ("rolle", "verwaltung", "aktiv"),
    [
        ("verwaltung", True, True),
        ("erwachsen", False, True),
        ("kind", False, True),
        ("tablet", False, True),
        ("gesperrt", False, False),
        ("erwachsen", False, False),
        ("unbekannt", False, True),
    ],
)
async def test_rechte(
    umgebung: SimpleNamespace,
    rolle: str,
    verwaltung: bool,
    aktiv: bool,
) -> None:
    modul = umgebung.erstellen()
    await modul.async_laden()
    await modul.async_einloesen(umgebung.text)

    rechte = SimpleNamespace(
        rolle=rolle,
        verwaltung=verwaltung,
        aktiv=aktiv,
        user_id="konto",
    )

    if not aktiv or rolle in {"gesperrt", "unbekannt"}:
        with pytest.raises(PermissionError):
            modul.beschreiben(rechte)
        return

    antwort = modul.beschreiben(rechte)

    assert umgebung.text not in repr(antwort)

    if rolle in {"kind", "tablet"}:
        assert antwort == {"frei": True}
        return

    assert antwort["frei"]

    if verwaltung:
        assert antwort["schluessel"] == umgebung.text[-8:]
    else:
        assert "schluessel" not in antwort
        assert "gesperrt" not in antwort


async def test_beobachter(umgebung: SimpleNamespace) -> None:
    modul = umgebung.erstellen()
    await modul.async_laden()

    beobachter = Mock()
    abmelden = modul.beobachten(beobachter)

    await modul.async_einloesen(umgebung.text)
    await modul.async_entfernen()
    assert beobachter.call_count == 2

    abmelden()
    await modul.async_einloesen(umgebung.text)
    assert beobachter.call_count == 2


async def test_versuchslimit(umgebung: SimpleNamespace) -> None:
    modul = umgebung.erstellen()
    await modul.async_laden()

    for _index in range(10):
        with pytest.raises(Schluesselfehler):
            await modul.async_einloesen("ABC")

    with pytest.raises(ZuVieleVersuche):
        await modul.async_einloesen(umgebung.text)

    umgebung.uhr.takt += 600

    await modul.async_einloesen(umgebung.text)

    assert modul.frei()


async def test_schreibfehler_aktiviert_nicht(umgebung) -> None:
    modul = umgebung.erstellen()
    await modul.async_laden()
    umgebung.speicher.defekt = True

    with pytest.raises(Speicherfehler):
        await modul.async_einloesen(umgebung.text)

    assert not modul.frei()


async def test_kein_schluessel_im_log(
    umgebung: SimpleNamespace,
    caplog: pytest.LogCaptureFixture,
) -> None:
    modul = umgebung.erstellen()
    await modul.async_laden()

    await modul.async_einloesen(umgebung.text)

    falsch = umgebung.text[:-1] + (
        "0" if umgebung.text[-1] != "0" else "1"
    )

    with pytest.raises(Schluesselfehler):
        await modul.async_einloesen(falsch)

    assert umgebung.text not in caplog.text
    assert falsch not in caplog.text

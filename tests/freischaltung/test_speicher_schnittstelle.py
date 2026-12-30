"""Test storage protection and WebSocket authorization."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.haus_macht_mit_module.freischaltung import (
    schnittstelle,
    speicher,
)
from custom_components.haus_macht_mit_module.freischaltung.schluessel import (
    Fehlerart,
    Schluesselfehler,
)
from custom_components.haus_macht_mit_module.freischaltung.speicher import (
    Kauf,
    Speicher,
)

pytestmark = pytest.mark.asyncio

SCHLUESSEL = "haus_macht_mit.freischaltung.test"


@pytest.fixture
def dateispeicher(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> SimpleNamespace:
    """Provide a file-backed Store double."""

    pfad = tmp_path / SCHLUESSEL

    class TestStore:
        """Simulate the Home Assistant storage envelope."""

        def __class_getitem__(cls, _typ: object) -> type:
            return cls

        def __init__(
            self,
            _hass: object,
            version: int,
            schluessel: str,
            *,
            private: bool,
            atomic_writes: bool,
        ) -> None:
            assert version == 1
            assert schluessel == SCHLUESSEL
            assert private
            assert atomic_writes

            self.path = str(pfad)
            self.geladen = 0
            self.gespeichert = 0

        async def async_load(self) -> dict | None:
            self.geladen += 1

            if not pfad.exists():
                return None

            return json.loads(pfad.read_text(encoding="utf-8"))["data"]

        async def async_save(self, daten: dict) -> None:
            self.gespeichert += 1

            huelle = {
                "version": 1,
                "minor_version": 1,
                "key": SCHLUESSEL,
                "data": daten,
            }

            pfad.write_text(
                json.dumps(huelle),
                encoding="utf-8",
            )

    async def ausfuehren(funktion, *argumente):
        return funktion(*argumente)

    monkeypatch.setattr(speicher, "Store", TestStore)

    hass = SimpleNamespace(async_add_executor_job=ausfuehren)
    modul = Speicher(hass, "test")

    return SimpleNamespace(
        modul=modul,
        pfad=pfad,
        hass=hass,
    )


KAUF = Kauf("11223344556677889900", "ABCDEFGH", False)


async def test_neue_datei(dateispeicher: SimpleNamespace) -> None:
    modul = dateispeicher.modul
    assert await modul.async_laden() == (None, False)

    await modul.async_speichern(KAUF)
    neu = Speicher(dateispeicher.hass, "test")
    assert await neu.async_laden() == (KAUF, False)

    await neu.async_speichern(None)
    assert await Speicher(dateispeicher.hass, "test").async_laden() == (
        None,
        False,
    )


@pytest.mark.parametrize(
    "inhalt",
    [
        b"",
        b"{",
        b"null",
        b"[]",
        b'{"version": 1}',
        b"\xff\xfe",
        b'{"version": 1, "data": {}}',
        b'{"version": 1, "data": {"kauf": {}}}',
        b'{"version": 1, "data": {"kauf": {"kaufnummer": "abc",'
        b' "kuerzel": "ABCDEFGH", "test": false}}}',
    ],
)
async def test_beschaedigte_datei_laesst_sich_ersetzen(
    dateispeicher: SimpleNamespace,
    inhalt: bytes,
) -> None:
    dateispeicher.pfad.write_bytes(inhalt)
    assert await dateispeicher.modul.async_laden() == (None, True)

    await dateispeicher.modul.async_speichern(KAUF)
    neu = Speicher(dateispeicher.hass, "test")
    assert await neu.async_laden() == (KAUF, False)


@pytest.fixture
def websocket(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Create a minimal command environment."""

    hass = SimpleNamespace(data={})
    verbindung = Mock()
    verbindung.user = Mock()

    modul = Mock()
    modul.eintrag_id = "test"
    modul.async_einloesen = AsyncMock()
    modul.async_entfernen = AsyncMock()

    modul.haus.rechte.return_value = SimpleNamespace(
        rolle="verwaltung",
        verwaltung=True,
        aktiv=True,
        user_id="konto",
    )

    modul.beschreiben.return_value = {"frei": True}

    registrierung = Mock()

    monkeypatch.setattr(
        schnittstelle.websocket_api,
        "async_register_command",
        registrierung,
    )

    schnittstelle.registrieren(hass, modul)

    return SimpleNamespace(
        hass=hass,
        modul=modul,
        verbindung=verbindung,
        registrierung=registrierung,
    )


async def test_registrierung_einmal(websocket: SimpleNamespace) -> None:
    weiteres = Mock()
    weiteres.eintrag_id = "zweites"

    schnittstelle.registrieren(websocket.hass, weiteres)
    schnittstelle.registrieren(websocket.hass, websocket.modul)

    assert websocket.registrierung.call_count == 3

    schnittstelle.abmelden(websocket.hass, "test")
    schnittstelle.abmelden(websocket.hass, "zweites")

    schnittstelle.registrieren(websocket.hass, websocket.modul)

    assert websocket.registrierung.call_count == 3


async def test_unbekannter_eintrag(websocket: SimpleNamespace) -> None:
    schnittstelle._stand(
        websocket.hass,
        websocket.verbindung,
        {"id": 1, "eintrag_id": "unbekannt"},
    )

    assert websocket.verbindung.send_error.call_args.args[1] == "not_found"
    websocket.verbindung.send_result.assert_not_called()


async def test_abgemeldeter_eintrag(websocket: SimpleNamespace) -> None:
    schnittstelle.abmelden(websocket.hass, "test")

    schnittstelle._stand(
        websocket.hass,
        websocket.verbindung,
        {"id": 1, "eintrag_id": "test"},
    )

    assert websocket.verbindung.send_error.call_args.args[1] == "not_found"


@pytest.mark.parametrize(
    ("rolle", "aktiv", "verwaltung", "lesen", "schreiben"),
    [
        ("verwaltung", True, True, True, True),
        ("verwaltung", True, False, True, False),
        ("erwachsen", True, False, True, False),
        ("kind", True, False, True, False),
        ("tablet", True, False, True, False),
        ("gesperrt", False, False, False, False),
        ("gesperrt", True, True, False, False),
        ("kind", True, True, True, False),
        ("verwaltung", False, True, False, False),
    ],
)
async def test_websocket_rechte(
    websocket: SimpleNamespace,
    rolle: str,
    aktiv: bool,
    verwaltung: bool,
    lesen: bool,
    schreiben: bool,
) -> None:
    websocket.modul.haus.rechte.return_value = SimpleNamespace(
        rolle=rolle,
        aktiv=aktiv,
        verwaltung=verwaltung,
        user_id="konto",
    )

    nachricht = {"id": 1, "eintrag_id": "test"}

    zugriff = schnittstelle._zugriff(
        websocket.hass,
        websocket.verbindung,
        nachricht,
    )

    assert (zugriff is not None) is lesen

    zugriff = schnittstelle._zugriff(
        websocket.hass,
        websocket.verbindung,
        nachricht,
        verwaltung=True,
    )

    assert (zugriff is not None) is schreiben

    if not schreiben:
        assert (
            websocket.verbindung.send_error.call_args.args[1]
            == "unauthorized"
        )


async def test_stand_antwort(websocket: SimpleNamespace) -> None:
    schnittstelle._stand(
        websocket.hass,
        websocket.verbindung,
        {"id": 4, "eintrag_id": "test"},
    )

    websocket.verbindung.send_result.assert_called_once_with(
        4,
        {"frei": True},
    )


async def test_websocket_fehler_ohne_schluessel(
    websocket: SimpleNamespace,
    caplog: pytest.LogCaptureFixture,
) -> None:
    geheim = "MH1-" + "A" * 128

    websocket.modul.async_einloesen.side_effect = Schluesselfehler(
        Fehlerart.TIPPFEHLER
    )

    nachricht = {
        "id": 5,
        "eintrag_id": "test",
        "schluessel": geheim,
    }

    funktion = schnittstelle._einloesen

    while hasattr(funktion, "__wrapped__"):
        funktion = funktion.__wrapped__

    await funktion(
        websocket.hass,
        websocket.verbindung,
        nachricht,
    )

    assert (
        websocket.verbindung.send_error.call_args.args[1]
        == "invalid_config"
    )
    assert geheim not in caplog.text
    assert geheim not in repr(websocket.verbindung.send_error.call_args)
    assert "schluessel" not in nachricht


async def test_websocket_interner_fehler(
    websocket: SimpleNamespace,
    caplog: pytest.LogCaptureFixture,
) -> None:
    geheim = "MH1-" + "B" * 128

    websocket.modul.async_einloesen.side_effect = RuntimeError(geheim)

    funktion = schnittstelle._einloesen

    while hasattr(funktion, "__wrapped__"):
        funktion = funktion.__wrapped__

    await funktion(
        websocket.hass,
        websocket.verbindung,
        {
            "id": 6,
            "eintrag_id": "test",
            "schluessel": geheim,
        },
    )

    assert (
        websocket.verbindung.send_error.call_args.args[1]
        == "service_error"
    )
    assert geheim not in caplog.text
    assert geheim not in repr(websocket.verbindung.send_error.call_args)


async def test_websocket_entfernen(
    websocket: SimpleNamespace,
) -> None:
    funktion = schnittstelle._entfernen

    while hasattr(funktion, "__wrapped__"):
        funktion = funktion.__wrapped__

    await funktion(
        websocket.hass,
        websocket.verbindung,
        {"id": 7, "eintrag_id": "test"},
    )

    websocket.modul.async_entfernen.assert_awaited_once()
    websocket.verbindung.send_result.assert_called_once_with(
        7,
        {"frei": True},
    )

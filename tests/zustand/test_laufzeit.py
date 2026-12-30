"""Storage, scheduling and notification tests."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import voluptuous as vol
from homeassistant.util import dt as dt_util

from custom_components.haus_macht_mit_module.zustand import (
    Hauszustand,
    ZuSchnell,
)
from custom_components.haus_macht_mit_module.zustand.melden import faellig
from custom_components.haus_macht_mit_module.zustand.pruefungen import (
    Entitaet,
    Schnappschuss,
)
from custom_components.haus_macht_mit_module.zustand.speicher import (
    EINSTELLUNGEN,
    STANDARD,
    Konflikt,
    Speicher,
    SpeicherFehler,
    neuer_stand,
)

pytestmark = pytest.mark.asyncio

JETZT = datetime(2026, 12, 12, 12, tzinfo=UTC)


@pytest.fixture
def haus():
    return SimpleNamespace(
        ort=Mock(return_value={}),
        rechte=Mock(
            return_value=SimpleNamespace(
                aktiv=True,
                rolle="verwaltung",
                verwaltung=True,
            )
        ),
    )


@pytest.fixture
def modul(hass, haus):
    instanz = Hauszustand(hass, "test", haus)
    instanz._aktiv = True
    instanz._start = JETZT - timedelta(hours=1)
    instanz.speicher.async_speichern = AsyncMock()
    return instanz


def schnappschuss(wert="unavailable"):
    melder = Entitaet(
        "binary_sensor.rauch",
        wert=wert,
        name="Rauchmelder",
        klasse="smoke",
        geaendert=JETZT - timedelta(hours=2),
    )
    return Schnappschuss(
        jetzt=JETZT,
        heute=JETZT.date(),
        start=JETZT - timedelta(hours=3),
        entitaeten={melder.id: melder},
    )


async def test_beschaedigter_store_bleibt_unveraendert(hass):
    speicher = Speicher(hass, "kaputt")
    pfad = Path(speicher.store.path)
    inhalt = b'{"version":1,"data":'

    def vorbereiten():
        pfad.parent.mkdir(parents=True, exist_ok=True)
        pfad.write_bytes(inhalt)

    await hass.async_add_executor_job(vorbereiten)

    with pytest.raises(SpeicherFehler):
        await speicher.async_laden()
    with pytest.raises(SpeicherFehler):
        await speicher.async_speichern(neuer_stand())

    assert await hass.async_add_executor_job(pfad.read_bytes) == inhalt


async def test_store_rundlauf(hass):
    speicher = Speicher(hass, "rundlauf")
    daten = await speicher.async_laden()
    daten["revision"] = 7
    await speicher.async_speichern(daten)
    erneut = Speicher(hass, "rundlauf")
    assert (await erneut.async_laden())["revision"] == 7


async def test_entfernen_frische_instanz(hass, haus, hass_storage):
    speicher = Speicher(hass, "entfernen")
    daten = await speicher.async_laden()
    await speicher.async_speichern(daten)
    assert speicher.schluessel in hass_storage

    frisch = Hauszustand(hass, "entfernen", haus)
    await frisch.async_entfernen()
    assert speicher.schluessel not in hass_storage


async def test_revision(modul):
    einstellungen = deepcopy(STANDARD)
    einstellungen["ausfall_minuten"] = 90
    assert await modul.async_einstellungen(0, einstellungen) == 1
    with pytest.raises(Konflikt):
        await modul.async_einstellungen(0, einstellungen)
    assert modul.daten["revision"] == 1
    await modul.async_beenden()


@pytest.mark.parametrize(
    ("feld", "wert"),
    [
        ("ausfall_minuten", 9),
        ("ausfall_minuten", 1441),
        ("batterie_grenze", 4),
        ("batterie_grenze", 51),
        ("batterie_grenze", True),
        ("batterie_abweichend", {"a": 51}),
        ("batterietyp", {"a": "x" * 31}),
        ("still_an", "ja"),
        ("sammelmeldung", {"an": True, "wochentag": 7, "zeit": "10:00"}),
        ("sammelmeldung", {"an": True, "wochentag": 5, "zeit": "25:00"}),
        ("ausgenommen", {"device_id": ["a"] * 501, "entity_id": []}),
    ],
)
async def test_ungueltige_einstellungen(feld, wert):
    einstellungen = deepcopy(STANDARD)
    einstellungen[feld] = wert
    with pytest.raises(vol.Invalid):
        EINSTELLUNGEN(einstellungen)


async def test_startschutz(modul, freezer):
    freezer.move_to(JETZT)
    modul._start = JETZT - timedelta(minutes=9)
    modul._schnappschuss = AsyncMock(return_value=schnappschuss())
    modul.daten["befunde"] = {"alt": {"id": "alt"}}
    await modul.async_pruefen()
    modul._schnappschuss.assert_not_awaited()
    assert "alt" in modul.daten["befunde"]
    await modul.async_beenden()


async def test_dringend_einmal_bis_erholung(modul, freezer, monkeypatch):
    freezer.move_to(JETZT)
    senden = Mock()
    monkeypatch.setattr(
        "custom_components.haus_macht_mit_module.zustand.melden."
        "persistent_notification.async_create",
        senden,
    )
    rueckruf = Mock()
    modul.bei_dringend(rueckruf)
    modul._schnappschuss = AsyncMock(return_value=schnappschuss())

    await modul.async_pruefen()
    await modul.async_pruefen()
    assert senden.call_count == 1
    assert rueckruf.call_count == 1

    modul._schnappschuss.return_value = schnappschuss("off")
    await modul.async_pruefen()
    assert not modul.daten["gemeldet"]
    assert len(modul.daten["verlauf"]) == 1

    modul._schnappschuss.return_value = schnappschuss()
    await modul.async_pruefen()
    assert senden.call_count == 2
    assert rueckruf.call_count == 2
    await modul.async_beenden()


@pytest.mark.parametrize(
    "art",
    ["geraet_weg", "integration_gestoert", "batterie", "automation_kaputt"],
)
async def test_absicht_hoechstens_sieben_tage(modul, freezer, art):
    freezer.move_to(JETZT)
    kennung = f"{art}:rauch"
    modul.daten["befunde"][kennung] = {
        "id": kennung,
        "art": art,
        "dringend": True,
    }

    with pytest.raises(vol.Invalid):
        await modul.async_absicht(kennung, None)
    with pytest.raises(vol.Invalid):
        await modul.async_absicht(kennung, "2026-12-20")

    await modul.async_absicht(kennung, "2026-12-19")
    assert modul.daten["absicht"][kennung] == "2026-12-19"

    await modul.async_absicht(kennung, None, aufheben=True)
    assert kennung not in modul.daten["absicht"]
    await modul.async_beenden()


async def test_manuelle_pruefung_begrenzt(modul, freezer):
    freezer.move_to(JETZT)
    modul._schnappschuss = AsyncMock(return_value=schnappschuss("off"))
    await modul.async_pruefen(manuell=True)

    with pytest.raises(ZuSchnell):
        await modul.async_pruefen(manuell=True)

    freezer.tick(timedelta(seconds=30))
    await modul.async_pruefen(manuell=True)
    assert modul._schnappschuss.await_count == 2
    await modul.async_beenden()


async def test_sommerzeit_und_winterzeit():
    zone = dt_util.get_time_zone("Europe/Berlin")
    daten = neuer_stand()
    daten["einstellungen"]["sammelmeldung"] = {
        "an": True,
        "wochentag": 6,
        "zeit": "02:30",
    }

    fruehling = datetime(2026, 3, 29, 1, 0, tzinfo=UTC).astimezone(zone)
    assert faellig(daten, fruehling)

    erste = datetime(2026, 10, 25, 0, 30, tzinfo=UTC).astimezone(zone)
    zweite = datetime(2026, 10, 25, 1, 30, tzinfo=UTC).astimezone(zone)
    assert faellig(daten, erste)
    daten["letzte_sammlung"] = erste.date().isoformat()
    assert not faellig(daten, zweite)


async def test_sammlung_eine_meldung(hass, modul, freezer, monkeypatch):
    await hass.config.async_set_time_zone("Europe/Berlin")
    freezer.move_to(JETZT)
    senden = Mock()
    monkeypatch.setattr(
        "custom_components.haus_macht_mit_module.zustand.melden."
        "persistent_notification.async_create",
        senden,
    )
    modul.daten["befunde"] = {
        str(i): {
            "id": str(i),
            "art": "geraet_weg",
                "titel": f"Gerät {i}",
            "tipp": "Prüfe das Gerät.",
            "dringend": False,
        }
        for i in range(4)
    }
    await modul._sammeln()
    await modul._sammeln()
    assert senden.call_count == 1
    assert "Gerät 3" in senden.call_args.args[1]
    await modul.async_beenden()


async def test_hub_faellt_dazu_ohne_zweiten_alarm(modul, freezer, monkeypatch):
    freezer.move_to(JETZT)
    notiz, weg = Mock(), Mock()
    basis = (
        "custom_components.haus_macht_mit_module.zustand.melden."
        "persistent_notification."
    )
    monkeypatch.setattr(basis + "async_create", notiz)
    monkeypatch.setattr(basis + "async_dismiss", weg)
    rueckruf = Mock()
    modul.bei_dringend(rueckruf)

    def bild(hub):
        s = schnappschuss()
        s.entitaeten["sensor.hub"] = Entitaet(
            "sensor.hub",
            wert=hub,
            name="Hub",
            geraet_id="hub",
            geaendert=JETZT - timedelta(hours=2),
        )
        s.bruecken = {"binary_sensor.rauch": "hub"}
        return s

    modul._schnappschuss = AsyncMock(return_value=bild("ok"))
    await modul.async_pruefen()
    modul._schnappschuss.return_value = bild("unavailable")
    await modul.async_pruefen()

    # The note moves to the hub, but nobody is woken up twice.
    assert rueckruf.call_count == 1
    assert notiz.call_count == 2
    assert weg.call_count == 1
    assert modul.daten["gemeldet"] == ["geraet_weg:hub"]
    await modul.async_beenden()

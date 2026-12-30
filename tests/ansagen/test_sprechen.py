"""Player queues, alarm interruption and volume restoration."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.exceptions import HomeAssistantError

from custom_components.haus_macht_mit_module.ansagen.sprechen import (
    Ergebnis,
    Lautsprecher,
    Sprechen,
)


@pytest.fixture
def dienst(hass, player):
    async def aufruf(domain, service, daten, **kwargs):
        if domain != "media_player":
            return

        zustand = hass.states.get(player)
        attribute = dict(zustand.attributes)
        status = zustand.state

        if service == "volume_set":
            attribute["volume_level"] = daten["volume_level"]
        elif service == "media_pause":
            status = "paused"
        elif service == "media_play":
            status = "playing"
        elif service == "media_stop":
            status = "idle"

        hass.states.async_set(
            player, status, attribute, context=kwargs.get("context")
        )

    with patch(
        "homeassistant.core.ServiceRegistry.async_call",
        new_callable=AsyncMock,
        side_effect=aufruf,
    ) as aufrufe:
        yield aufrufe


async def test_lautstaerke_zurueck(hass, player, dienst):
    spieler = Lautsprecher(hass, player)

    with patch.object(
        Lautsprecher, "_auf_ende_warten", new_callable=AsyncMock
    ):
        ergebnis = await spieler.async_einreihen(
            "Hallo", "tts.test", 0.6
        )

    assert ergebnis.erfolgreich
    assert hass.states.get(player).attributes["volume_level"] == 0.2

    werte = [
        aufruf.args[2]["volume_level"]
        for aufruf in dienst.await_args_list
        if aufruf.args[:2] == ("media_player", "volume_set")
    ]
    assert werte == [0.6, 0.2]
    await spieler.async_beenden()


async def test_mensch_aendert_lautstaerke(hass, player, dienst):
    spieler = Lautsprecher(hass, player)

    async def aendern(_text, _beendet):
        zustand = hass.states.get(player)
        hass.states.async_set(
            player,
            "idle",
            {**zustand.attributes, "volume_level": 0.8},
        )
        await asyncio.sleep(0)

    with patch.object(
        spieler, "_auf_ende_warten", side_effect=aendern
    ):
        ergebnis = await spieler.async_einreihen(
            "Hallo", "tts.test", 0.6
        )

    assert ergebnis.erfolgreich
    assert hass.states.get(player).attributes["volume_level"] == 0.8
    await spieler.async_beenden()


async def test_zwei_ansagen_nacheinander(hass, player):
    spieler = Lautsprecher(hass, player)
    angefangen = asyncio.Event()
    weiter = asyncio.Event()
    reihenfolge = []

    async def ausgabe(auftrag):
        reihenfolge.append(auftrag.text)
        if auftrag.text == "Erste":
            angefangen.set()
            await weiter.wait()
        return Ergebnis(True, "Übergeben")

    with patch.object(spieler, "_ausgeben", side_effect=ausgabe):
        erste = asyncio.create_task(
            spieler.async_einreihen("Erste", "tts.test", 0.4)
        )
        await asyncio.wait_for(angefangen.wait(), timeout=2)

        zweite = asyncio.create_task(
            spieler.async_einreihen("Zweite", "tts.test", 0.4)
        )
        await asyncio.sleep(0)

        assert reihenfolge == ["Erste"]
        weiter.set()
        ergebnisse = await asyncio.wait_for(
            asyncio.gather(erste, zweite), timeout=2
        )

    assert all(e.erfolgreich for e in ergebnisse)
    assert reihenfolge == ["Erste", "Zweite"]
    await spieler.async_beenden()


async def test_alarm_unterbricht_und_hat_vorrang(hass, player):
    spieler = Lautsprecher(hass, player)
    angefangen = asyncio.Event()
    reihenfolge = []

    async def ausgabe(auftrag):
        reihenfolge.append(auftrag.text)
        if auftrag.text == "Erste":
            angefangen.set()
            await asyncio.Event().wait()
        return Ergebnis(True, "Übergeben")

    with patch.object(spieler, "_ausgeben", side_effect=ausgabe):
        erste = asyncio.create_task(
            spieler.async_einreihen("Erste", "tts.test", 0.4)
        )
        await asyncio.wait_for(angefangen.wait(), timeout=2)

        zweite = asyncio.create_task(
            spieler.async_einreihen("Zweite", "tts.test", 0.4)
        )
        await asyncio.sleep(0)

        alarm = asyncio.create_task(
            spieler.async_einreihen(
                "Alarm", "tts.test", 0.8, alarm=True
            )
        )
        ergebnisse = await asyncio.wait_for(
            asyncio.gather(erste, zweite, alarm), timeout=2
        )

    assert not ergebnisse[0].erfolgreich
    assert "Alarm" in ergebnisse[0].grund
    assert ergebnisse[1].erfolgreich
    assert ergebnisse[2].erfolgreich
    assert reihenfolge == ["Erste", "Alarm", "Zweite"]
    await spieler.async_beenden()


async def test_player_nicht_erreichbar(hass, player, dienst):
    hass.states.async_set(player, "unavailable")
    spieler = Lautsprecher(hass, player)

    ergebnis = await spieler.async_einreihen(
        "Hallo", "tts.test", 0.4
    )

    assert not ergebnis.erfolgreich
    assert "nicht erreichbar" in ergebnis.grund
    dienst.assert_not_awaited()
    await spieler.async_beenden()


async def test_musik_pausieren_und_fortsetzen(hass, player, dienst):
    zustand = hass.states.get(player)
    hass.states.async_set(player, "playing", dict(zustand.attributes))
    spieler = Lautsprecher(hass, player)

    with patch.object(
        Lautsprecher, "_auf_ende_warten", new_callable=AsyncMock
    ):
        await spieler.async_einreihen("Hallo", "tts.test", 0.4)

    befehle = [aufruf.args[1] for aufruf in dienst.await_args_list]
    assert befehle.index("media_pause") < befehle.index("speak")
    assert befehle.index("speak") < befehle.index("media_play")
    await spieler.async_beenden()


async def test_announce_pausiert_nicht(hass, player, dienst):
    hass.states.async_set(
        player,
        "playing",
        {
            "supported_features": int(
                MediaPlayerEntityFeature.MEDIA_ANNOUNCE
            ),
            "volume_level": 0.2,
        },
    )
    spieler = Lautsprecher(hass, player)

    with patch.object(
        Lautsprecher, "_auf_ende_warten", new_callable=AsyncMock
    ):
        await spieler.async_einreihen("Hallo", "tts.test", 0.4)

    befehle = [aufruf.args[1] for aufruf in dienst.await_args_list]
    assert "speak" in befehle
    assert "media_pause" not in befehle
    assert "media_play" not in befehle
    await spieler.async_beenden()


async def test_fehler_stellt_lautstaerke_zurueck(hass, player, dienst):
    vorheriger_aufruf = dienst.side_effect

    async def fehler(domain, service, daten, **kwargs):
        if domain == "tts":
            raise HomeAssistantError("Fehler")
        return await vorheriger_aufruf(domain, service, daten, **kwargs)

    dienst.side_effect = fehler
    spieler = Lautsprecher(hass, player)
    ergebnis = await spieler.async_einreihen("Hallo", "tts.test", 0.6)

    assert not ergebnis.erfolgreich
    assert hass.states.get(player).attributes["volume_level"] == 0.2
    await spieler.async_beenden()


async def test_zeitgrenze(hass, player, dienst):
    spieler = Lautsprecher(hass, player)

    async def blockiert(_text, _beendet):
        await asyncio.Event().wait()

    with (
        patch(
            "custom_components.haus_macht_mit_module.ansagen.sprechen"
            ".AUSGABE_TIMEOUT",
            0.05,
        ),
        patch.object(spieler, "_auf_ende_warten", side_effect=blockiert),
    ):
        ergebnis = await asyncio.wait_for(
            spieler.async_einreihen("Hallo", "tts.test", 0.6),
            timeout=2,
        )

    assert not ergebnis.erfolgreich
    assert "Zeitgrenze" in ergebnis.grund
    assert hass.states.get(player).attributes["volume_level"] == 0.2
    await spieler.async_beenden()


async def test_getrennte_lautsprecher(hass):
    sprechen = Sprechen(hass)
    beide = asyncio.Event()
    begonnen = set()

    async def ausgabe(self, auftrag):
        begonnen.add(self.entity_id)
        if len(begonnen) == 2:
            beide.set()
        await beide.wait()
        return Ergebnis(True, "Übergeben")

    with patch.object(Lautsprecher, "_ausgeben", new=ausgabe):
        ergebnisse = await asyncio.wait_for(
            asyncio.gather(
                sprechen.async_sprechen(
                    "media_player.a", "Hallo", "tts.test", 0.4
                ),
                sprechen.async_sprechen(
                    "media_player.b", "Hallo", "tts.test", 0.4
                ),
            ),
            timeout=2,
        )

    assert all(e.erfolgreich for e in ergebnisse)
    await sprechen.async_beenden()

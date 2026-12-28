"""Bounded persistent announcement decision log."""

from __future__ import annotations

from collections import deque
from copy import deepcopy

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

MAX_EINTRAEGE = 200
SPEICHERVERZUG = 15


class Protokoll:
    """Delay disk writes and flush on unload."""

    def __init__(self, hass: HomeAssistant, eintrag_id: str):
        self._store = Store(
            hass,
            1,
            f"haus_macht_mit.{eintrag_id}.ansagen.protokoll",
            private=True,
        )
        self._eintraege = deque(maxlen=MAX_EINTRAEGE)
        self._geaendert = False

    @staticmethod
    def _gueltig(eintrag):
        if not isinstance(eintrag, dict):
            return False

        grenzen = {
            "zeit": 64,
            "ansage_id": 64,
            "ansage": 100,
            "text": 3000,
            "ergebnis": 50,
            "grund": 300,
        }

        if set(eintrag) != set(grenzen) | {"raeume"}:
            return False

        for name, maximum in grenzen.items():
            wert = eintrag[name]
            if not isinstance(wert, str) or len(wert) > maximum:
                return False

        raeume = eintrag["raeume"]
        return (
            isinstance(raeume, list)
            and len(raeume) <= 32
            and all(isinstance(raum, str) and len(raum) <= 255 for raum in raeume)
        )

    async def async_laden(self):
        daten = await self._store.async_load()
        if not isinstance(daten, list):
            return

        self._eintraege.clear()
        self._eintraege.extend(
            eintrag
            for eintrag in daten[-MAX_EINTRAEGE:]
            if self._gueltig(eintrag)
        )

    @callback
    def _daten(self):
        return deepcopy(list(self._eintraege))

    @callback
    def eintragen(self, ansage, text, raeume, ergebnis, grund):
        self._eintraege.append({
            "zeit": dt_util.utcnow().isoformat(),
            "ansage_id": ansage["id"][:64],
            "ansage": ansage["name"][:100],
            "text": text[:3000],
            "raeume": [str(raum)[:255] for raum in raeume[:32]],
            "ergebnis": ergebnis[:50],
            "grund": grund[:300],
        })
        self._geaendert = True
        self._store.async_delay_save(self._daten, SPEICHERVERZUG)

    @property
    def eintraege(self):
        return list(reversed(self._daten()))

    async def async_beenden(self):
        if self._geaendert:
            await self._store.async_save(self._daten())
            self._geaendert = False

    async def async_entfernen(self):
        await self._store.async_remove()

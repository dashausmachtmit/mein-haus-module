"""Deliver urgent and weekly local notifications."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Callable
from copy import deepcopy
from datetime import datetime

from homeassistant.components import persistent_notification
from homeassistant.core import HomeAssistant, callback

from .pruefungen import RESTE

_LOGGER = logging.getLogger(__name__)


def oeffentlich(befund: dict) -> dict:
    return {
        schluessel: deepcopy(wert)
        for schluessel, wert in befund.items()
        if not schluessel.startswith("_")
    }


def faellig(daten: dict, lokal: datetime) -> bool:
    """Use local civil time and deduplicate repeated DST hours."""
    plan = daten["einstellungen"]["sammelmeldung"]
    return (
        plan["an"]
        and lokal.weekday() == plan["wochentag"]
        and lokal.strftime("%H:%M") >= plan["zeit"]
        and daten["letzte_sammlung"] != lokal.date().isoformat()
    )


class Meldungen:
    """Manage local notifications and urgent callbacks."""

    def __init__(self, hass: HomeAssistant, eintrag_id: str) -> None:
        self.hass = hass
        self.eintrag_id = eintrag_id
        self.callbacks = set()

    def _kennung(self, befund_id: str) -> str:
        return f"haus_macht_mit_zustand_{self.eintrag_id}_{befund_id}"

    @callback
    def erledigt(self, befund_id: str) -> None:
        """Take back the notification once everything works again."""
        persistent_notification.async_dismiss(
            self.hass, self._kennung(befund_id)
        )

    @callback
    def bei_dringend(self, funktion: Callable) -> Callable:
        self.callbacks.add(funktion)

        @callback
        def abmelden() -> None:
            self.callbacks.discard(funktion)

        return abmelden

    @callback
    def notieren(self, befund: dict) -> None:
        """Leave a note in Home Assistant without raising the alarm."""
        persistent_notification.async_create(
            self.hass,
            "\n\n".join(
                [
                    befund["text"],
                    *befund["folge"],
                    befund["tipp"],
                ]
            ),
            title=befund["titel"],
            notification_id=self._kennung(befund["id"]),
        )

    @callback
    def dringend(self, befund: dict) -> None:
        self.notieren(befund)

        for funktion in tuple(self.callbacks):
            try:
                ergebnis = funktion(oeffentlich(befund))
                if inspect.isawaitable(ergebnis):
                    self.hass.async_create_task(
                        self._warte(ergebnis),
                        "Hauszustand dringend",
                    )
            except Exception:
                _LOGGER.exception("Urgent callback failed")

    async def _warte(self, ergebnis) -> None:
        try:
            await ergebnis
        except Exception:
            _LOGGER.exception("Async urgent callback failed")

    @callback
    def sammeln(self, daten: dict) -> None:
        offen = [
            befund
            for kennung, befund in daten["befunde"].items()
            if kennung not in daten["absicht"]
            and not befund["dringend"]
            and befund["art"] not in RESTE
        ]
        if not offen:
            return

        offen.sort(key=lambda befund: befund["titel"].casefold())
        zeilen = [
            f"• {befund['titel']}\n{befund['tipp']}" for befund in offen
        ]
        persistent_notification.async_create(
            self.hass,
            "\n\n".join(zeilen),
            title=f"Hauszustand mit {len(offen)} offenen Hinweisen",
            notification_id=f"haus_macht_mit_zustand_woche_{self.eintrag_id}",
        )

    @callback
    def beenden(self) -> None:
        self.callbacks.clear()

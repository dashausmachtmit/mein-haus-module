"""Register handbook WebSocket commands once per Home Assistant instance."""

from __future__ import annotations

import logging

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import callback

from . import FELDER, Mappe
from .speicher import Fehler

_LOGGER = logging.getLogger(__name__)

DOMAIN = "haus_macht_mit"
PRAEFIX = f"{DOMAIN}/mappe/"
DATEN = f"{DOMAIN}.mappe.laufzeiten"
REGISTRIERT = f"{DOMAIN}.mappe.registriert"


async def _ausfuehren(hass, verbindung, nachricht: dict) -> None:
    """Dispatch commands without logging request content."""
    ident = nachricht["id"]
    eintrag_id = nachricht["eintrag_id"]
    modul = hass.data.get(DATEN, {}).get(eintrag_id)

    if modul is None:
        verbindung.send_error(
            ident,
            "not_found",
            "Die Mappe wurde nicht gefunden.",
        )
        return

    user = verbindung.user

    if user is None or not user.is_active:
        verbindung.send_error(
            ident,
            "unauthorized",
            "Du darfst die Mappe nicht ansehen.",
        )
        return

    befehl = nachricht["type"].removeprefix(PRAEFIX)

    try:
        ergebnis = await modul.async_befehl(
            user.id,
            befehl,
            nachricht.get("daten", {}),
        )

        if befehl == "abo":

            @callback
            def geaendert() -> None:
                """Check permissions on every event."""
                aktuell = hass.data.get(DATEN, {}).get(eintrag_id)

                if aktuell is not modul or not user.is_active:
                    return

                rechte = modul.haus.rechte(user)

                if not rechte.aktiv or rechte.rolle not in (
                    "verwaltung",
                    "erwachsen",
                ):
                    return

                verbindung.send_event(ident, {"art": "geaendert"})

            verbindung.subscriptions[ident] = modul.beobachten(geaendert)

        verbindung.send_result(ident, ergebnis)

    except Fehler as fehler:
        verbindung.send_error(ident, fehler.code, fehler.meldung)

    except Exception as err:
        # Never log the content, only what kind of error it was.
        _LOGGER.error("Handbook command failed: %s", type(err).__name__)
        verbindung.send_error(
            ident,
            "service_error",
            "Die Mappe konnte nicht verarbeitet werden.",
        )


def _kommando(befehl: str):
    """Build a WebSocket handler."""

    @websocket_api.websocket_command(
        {
            vol.Required("type"): f"{PRAEFIX}{befehl}",
            vol.Required("eintrag_id"): str,
            vol.Optional("daten", default=dict): dict,
        }
    )
    @websocket_api.async_response
    async def behandeln(hass, verbindung, nachricht):
        await _ausfuehren(hass, verbindung, nachricht)

    return behandeln


@callback
def registrieren(hass, modul: Mappe) -> None:
    """Attach a runtime and register commands once."""
    laufzeiten = hass.data.setdefault(DATEN, {})
    laufzeiten[modul.eintrag_id] = modul

    if hass.data.get(REGISTRIERT):
        return

    for befehl in FELDER:
        websocket_api.async_register_command(hass, _kommando(befehl))

    hass.data[REGISTRIERT] = True


@callback
def abmelden(hass, eintrag_id: str) -> None:
    """Detach one runtime."""
    hass.data.get(DATEN, {}).pop(eintrag_id, None)

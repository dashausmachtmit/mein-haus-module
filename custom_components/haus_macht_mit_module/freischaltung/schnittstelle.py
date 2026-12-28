"""Expose activation commands through Home Assistant."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from . import Freischaltung, Rechte, ZuVieleVersuche
from .schluessel import Schluesselfehler

_LOGGER = logging.getLogger(__name__)

_BEREICH = "haus_macht_mit/freischaltung"
_REGISTER = "haus_macht_mit.freischaltung.websocket"


@callback
def registrieren(
    hass: HomeAssistant,
    modul: Freischaltung,
) -> None:
    """Register commands once and attach an entry."""

    if _REGISTER not in hass.data:
        hass.data[_REGISTER] = {}

        websocket_api.async_register_command(hass, _stand)
        websocket_api.async_register_command(hass, _einloesen)
        websocket_api.async_register_command(hass, _entfernen)

    hass.data[_REGISTER][modul.eintrag_id] = modul


@callback
def abmelden(hass: HomeAssistant, eintrag_id: str) -> None:
    """Detach one entry while preserving registered commands."""

    hass.data.get(_REGISTER, {}).pop(eintrag_id, None)


@callback
def _zugriff(
    hass: HomeAssistant,
    verbindung: websocket_api.ActiveConnection,
    nachricht: dict[str, Any],
    *,
    verwaltung: bool = False,
) -> tuple[Freischaltung, Rechte] | None:
    """Resolve the entry and check account permissions."""

    modul = hass.data.get(_REGISTER, {}).get(nachricht["eintrag_id"])

    if modul is None:
        verbindung.send_error(
            nachricht["id"],
            "not_found",
            "Dieser Hauseintrag wurde nicht gefunden.",
        )
        return None

    try:
        rechte = modul.haus.rechte(verbindung.user)
    except Exception:
        verbindung.send_error(
            nachricht["id"],
            "service_error",
            "Deine Berechtigung konnte nicht geprüft werden.",
        )
        return None

    erlaubt = (
        rechte.aktiv
        and rechte.rolle in {"verwaltung", "erwachsen", "kind", "tablet"}
        and (
            not verwaltung
            or (rechte.verwaltung and rechte.rolle == "verwaltung")
        )
    )

    if not erlaubt:
        verbindung.send_error(
            nachricht["id"],
            "unauthorized",
            "Du hast dafür keine Berechtigung.",
        )
        return None

    return modul, rechte


@callback
def _dienstfehler(
    verbindung: websocket_api.ActiveConnection,
    nummer: int,
) -> None:
    """Return a generic error without sensitive context."""

    _LOGGER.error("Die Freischaltung konnte nicht verarbeitet werden.")

    verbindung.send_error(
        nummer,
        "service_error",
        "Die Freischaltung konnte nicht verarbeitet werden. "
        "Prüfe den lokalen Speicher.",
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{_BEREICH}/stand",
        vol.Required("eintrag_id"): vol.All(str, vol.Length(min=1)),
    }
)
@callback
def _stand(
    hass: HomeAssistant,
    verbindung: websocket_api.ActiveConnection,
    nachricht: dict[str, Any],
) -> None:
    """Return the current account-specific state."""

    zugriff = _zugriff(hass, verbindung, nachricht)

    if zugriff is None:
        return

    modul, rechte = zugriff

    try:
        antwort = modul.beschreiben(rechte)
    except PermissionError:
        verbindung.send_error(
            nachricht["id"],
            "unauthorized",
            "Du hast dafür keine Berechtigung.",
        )
        return

    verbindung.send_result(nachricht["id"], antwort)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{_BEREICH}/einloesen",
        vol.Required("eintrag_id"): vol.All(str, vol.Length(min=1)),
        vol.Required("schluessel"): str,
    }
)
@websocket_api.async_response
async def _einloesen(
    hass: HomeAssistant,
    verbindung: websocket_api.ActiveConnection,
    nachricht: dict[str, Any],
) -> None:
    """Redeem an activation key."""

    zugriff = _zugriff(
        hass,
        verbindung,
        nachricht,
        verwaltung=True,
    )

    if zugriff is None:
        return

    modul, rechte = zugriff
    eingabe = nachricht.pop("schluessel")

    try:
        await modul.async_einloesen(eingabe)
        antwort = modul.beschreiben(rechte)
    except Schluesselfehler as fehler:
        verbindung.send_error(
            nachricht["id"],
            "invalid_config",
            str(fehler),
        )
        return
    except ZuVieleVersuche:
        verbindung.send_error(
            nachricht["id"],
            "invalid_config",
            "Du hast es zu oft versucht. Warte bitte zehn Minuten.",
        )
        return
    except Exception:
        _dienstfehler(verbindung, nachricht["id"])
        return

    verbindung.send_result(nachricht["id"], antwort)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{_BEREICH}/entfernen",
        vol.Required("eintrag_id"): vol.All(str, vol.Length(min=1)),
    }
)
@websocket_api.async_response
async def _entfernen(
    hass: HomeAssistant,
    verbindung: websocket_api.ActiveConnection,
    nachricht: dict[str, Any],
) -> None:
    """Remove the activation receipt."""

    zugriff = _zugriff(
        hass,
        verbindung,
        nachricht,
        verwaltung=True,
    )

    if zugriff is None:
        return

    modul, rechte = zugriff

    try:
        await modul.async_entfernen()
        antwort = modul.beschreiben(rechte)
    except Exception:
        _dienstfehler(verbindung, nachricht["id"])
        return

    verbindung.send_result(nachricht["id"], antwort)

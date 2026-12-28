"""Expose family commands through Home Assistant WebSocket."""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from . import Familie
from .speicher import (
    FamilienFehler,
    NichtGefunden,
    Ungueltig,
    Verboten,
)
from .termine import zugang

_LOGGER = logging.getLogger(__name__)

PREFIX = "haus_macht_mit/familie/"
DATEN = "haus_macht_mit.familie.laufzeiten"
REGISTRIERT = "haus_macht_mit.familie.registriert"

BEFEHLE = (
    "einstellungen",
    "speichern",
    "woche",
    "termin",
    "muell_vorschau",
    "muell_uebernehmen",
    "einkauf",
    "einkauf_tun",
    "abo",
)

TEXT = vol.All(str, vol.Length(min=1, max=255))

FELDER: dict[str, dict[Any, Any]] = {
    "einstellungen": {},
    "speichern": {
        vol.Required("revision"): int,
        vol.Required("einstellungen"): dict,
    },
    "woche": {
        vol.Required("ab"): str,
        vol.Optional("tage", default=7): int,
    },
    "termin": {
        vol.Required("entity_id"): str,
        vol.Required("titel"): str,
        vol.Required("beginn"): str,
        vol.Required("ende"): str,
        vol.Required("ganztags"): bool,
        vol.Optional("ort", default=""): str,
    },
    "muell_vorschau": {
        vol.Required("text"): str,
    },
    "muell_uebernehmen": {
        vol.Required("vorschau_id"): TEXT,
        vol.Required("revision"): int,
    },
    "einkauf": {},
    "einkauf_tun": {
        vol.Required("operation"): str,
        vol.Optional("artikel_id"): str,
        vol.Optional("name"): str,
        vol.Optional("menge"): str,
    },
    "abo": {},
}


@callback
def registrieren(hass: HomeAssistant, modul: Familie) -> None:
    """Register commands once and attach an entry."""
    laufzeiten = hass.data.setdefault(DATEN, {})
    laufzeiten[modul.eintrag_id] = modul

    if hass.data.get(REGISTRIERT):
        return

    for befehl in BEFEHLE:
        websocket_api.async_register_command(
            hass,
            _handler_erstellen(befehl),
        )

    hass.data[REGISTRIERT] = True


@callback
def abmelden(hass: HomeAssistant, eintrag_id: str) -> None:
    """Detach one runtime without unregistering global commands."""
    hass.data.get(DATEN, {}).pop(eintrag_id, None)


def _handler_erstellen(befehl: str):
    schema = {
        vol.Required("type"): PREFIX + befehl,
        vol.Required("eintrag_id"): TEXT,
        **FELDER[befehl],
    }

    @websocket_api.websocket_command(schema)
    @websocket_api.async_response
    async def handler(
        hass: HomeAssistant,
        connection: websocket_api.ActiveConnection,
        msg: dict[str, Any],
    ) -> None:
        try:
            modul = hass.data.get(DATEN, {}).get(msg["eintrag_id"])
            if modul is None:
                raise NichtGefunden("Du kannst diesen Eintrag nicht finden.")

            user = connection.user
            if user is None or not user.is_active:
                raise Verboten("Melde dich mit einem aktiven Konto an.")

            zugang(modul.haus.rechte(user))

            if befehl == "abo":
                _abo(hass, connection, msg, modul)
                return

            ergebnis = await _ausfuehren(modul, user, befehl, msg)

            if not user.is_active:
                raise Verboten("Dein Konto ist nicht mehr aktiv.")

            zugang(modul.haus.rechte(user))
            connection.send_result(msg["id"], ergebnis)

        except FamilienFehler as err:
            connection.send_error(msg["id"], err.code, str(err))
        except (vol.Invalid, ValueError, TypeError, OverflowError):
            connection.send_error(
                msg["id"],
                "invalid_config",
                "Prüfe deine Eingaben.",
            )
        except Exception:
            _LOGGER.exception("Family WebSocket command failed")
            connection.send_error(
                msg["id"],
                "service_error",
                "Deine Anfrage konnte nicht verarbeitet werden.",
            )

    return handler


async def _ausfuehren(
    modul: Familie,
    user: Any,
    befehl: str,
    msg: dict[str, Any],
) -> Any:
    if befehl == "einstellungen":
        return modul.einstellungen_lesen(user)

    if befehl == "speichern":
        return await modul.async_speichern(
            user,
            msg["revision"],
            msg["einstellungen"],
        )

    if befehl == "woche":
        ab = date.fromisoformat(msg["ab"])
        if ab.isoformat() != msg["ab"]:
            raise Ungueltig("Wähle ein gültiges Datum.")
        return await modul.async_woche(user, ab, msg.get("tage", 7))

    if befehl == "termin":
        return await modul.async_termin_anlegen(
            user,
            entity_id=msg["entity_id"],
            titel=msg["titel"],
            beginn=msg["beginn"],
            ende=msg["ende"],
            ganztags=msg["ganztags"],
            ort=msg.get("ort", ""),
        )

    if befehl == "muell_vorschau":
        return await modul.async_muell_vorschau(user, msg["text"])

    if befehl == "muell_uebernehmen":
        return await modul.async_muell_uebernehmen(
            user,
            msg["vorschau_id"],
            msg["revision"],
        )

    if befehl == "einkauf":
        return {"artikel": await modul.async_einkauf(user)}

    if befehl == "einkauf_tun":
        daten = {
            name: msg[name]
            for name in ("name", "menge")
            if name in msg
        }
        if "artikel_id" in msg:
            daten["id"] = msg["artikel_id"]

        return await modul.async_einkauf_tun(
            user,
            msg["operation"],
            **daten,
        )

    raise Ungueltig("Wähle einen gültigen Befehl.")


@callback
def _abo(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
    modul: Familie,
) -> None:
    """Send only authorized invalidation events."""
    nachricht_id = msg["id"]

    @callback
    def geaendert(was: str) -> None:
        if hass.data.get(DATEN, {}).get(modul.eintrag_id) is not modul:
            return

        user = connection.user
        if user is None or not user.is_active:
            return

        if not modul.darf_meldung(user, was):
            return

        connection.send_message(
            websocket_api.event_message(
                nachricht_id,
                {"art": "geaendert", "was": was},
            )
        )

    connection.subscriptions[nachricht_id] = modul.beobachten(geaendert)
    connection.send_result(nachricht_id)

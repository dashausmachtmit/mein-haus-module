"""WebSocket API for house health monitoring."""

from __future__ import annotations

import logging
from copy import deepcopy

import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er

from . import (
    Hauszustand,
    NichtGefunden,
    ZuSchnell,
    darf_aendern,
    darf_sehen,
)
from .melden import oeffentlich
from .speicher import Konflikt, SpeicherFehler

_LOGGER = logging.getLogger(__name__)

BASIS = "haus_macht_mit/zustand/"
DATEN = "haus_macht_mit_zustand_laufzeiten"
REGISTRIERT = "haus_macht_mit_zustand_websocket"


def _schema(name: str, **felder) -> dict:
    return {
        vol.Required("type"): BASIS + name,
        vol.Required("eintrag_id"): cv.string,
        **{vol.Required(key): wert for key, wert in felder.items()},
    }


def _lesen(user, kennung: str) -> bool:
    return user.permissions.check_entity(kennung, POLICY_READ)


def _sichtbar(user, befund: dict) -> bool:
    return all(
        _lesen(user, kennung)
        for kennung in (
            *befund["entitaeten"],
            *befund.get("_quellen", ()),
        )
    )


def _modul(hass, verbindung, nachricht, *, verwaltung=False):
    modul = hass.data.get(DATEN, {}).get(nachricht["eintrag_id"])
    if modul is None:
        verbindung.send_error(
            nachricht["id"],
            "not_found",
            "Der Eintrag wurde nicht gefunden.",
        )
        return None

    rechte = modul.haus.rechte(verbindung.user)
    erlaubt = darf_aendern(rechte) if verwaltung else darf_sehen(rechte)
    if not erlaubt:
        verbindung.send_error(
            nachricht["id"],
            "unauthorized",
            "Du hast dafür keine Berechtigung.",
        )
        return None
    return modul


def _fehler(verbindung, nachricht, err: Exception) -> None:
    if isinstance(err, Konflikt):
        code = "conflict"
        text = "Die Einstellungen wurden inzwischen geändert."
    elif isinstance(err, NichtGefunden):
        code = "not_found"
        text = "Der Befund wurde nicht gefunden."
    elif isinstance(err, PermissionError):
        code = "unauthorized"
        text = "Du hast dafür keine Berechtigung."
    elif isinstance(err, (ValueError, vol.Invalid, TypeError)):
        code = "invalid_config"
        text = "Prüfe deine Eingaben."
    elif isinstance(err, ZuSchnell):
        code = "conflict"
        text = "Warte 30 Sekunden bis zur nächsten Prüfung."
    elif isinstance(err, SpeicherFehler):
        code = "service_error"
        text = "Der Hauszustand konnte nicht gespeichert werden."
    else:
        _LOGGER.exception("House health WebSocket command failed")
        code = "service_error"
        text = "Die Anfrage konnte nicht ausgeführt werden."
    verbindung.send_error(nachricht["id"], code, text)


def _befundliste(modul, user) -> dict:
    daten = modul.daten
    antwort = {
        "bereit": modul.bereit,
        "offen": [],
        "absicht": [],
        "verlauf": [],
    }

    for kennung, befund in daten["befunde"].items():
        if not _sichtbar(user, befund):
            continue
        eintrag = oeffentlich(befund)
        if kennung in daten["absicht"]:
            eintrag["status"] = "absicht"
            eintrag["bis"] = daten["absicht"][kennung]
            antwort["absicht"].append(eintrag)
        else:
            eintrag["status"] = "offen"
            antwort["offen"].append(eintrag)

    for befund in reversed(daten["verlauf"]):
        if _sichtbar(user, befund):
            antwort["verlauf"].append(oeffentlich(befund))

    for gruppe in ("offen", "absicht"):
        antwort[gruppe].sort(
            key=lambda b: (
                not b["dringend"],
                b["titel"].casefold(),
                b["id"],
            )
        )
    return antwort


@websocket_api.websocket_command(_schema("befunde"))
@callback
def ws_befunde(hass, verbindung, nachricht) -> None:
    modul = _modul(hass, verbindung, nachricht)
    if modul:
        verbindung.send_result(
            nachricht["id"],
            _befundliste(modul, verbindung.user),
        )


@websocket_api.websocket_command(_schema("batterien"))
@callback
def ws_batterien(hass, verbindung, nachricht) -> None:
    modul = _modul(hass, verbindung, nachricht)
    if modul:
        verbindung.send_result(
            nachricht["id"],
            [
                deepcopy(eintrag)
                for eintrag in modul.batterien
                if _lesen(verbindung.user, eintrag["entity_id"])
            ],
        )


@websocket_api.websocket_command(_schema("einstellungen"))
@callback
def ws_einstellungen(hass, verbindung, nachricht) -> None:
    modul = _modul(hass, verbindung, nachricht)
    if not modul:
        return

    einstellungen = deepcopy(modul.daten["einstellungen"])
    user = verbindung.user
    # Whoever may save the settings gets all of them, or saving would drop
    # the hidden ones.
    if not darf_aendern(modul.haus.rechte(user)):
        lesbar = {
            e.device_id
            for e in er.async_get(hass).entities.values()
            if e.device_id and _lesen(user, e.entity_id)
        }
        ausgenommen = einstellungen["ausgenommen"]
        ausgenommen["entity_id"] = [
            kennung
            for kennung in ausgenommen["entity_id"]
            if _lesen(user, kennung)
        ]
        ausgenommen["device_id"] = [
            kennung for kennung in ausgenommen["device_id"] if kennung in lesbar
        ]
        for feld in ("batterie_abweichend", "batterietyp"):
            einstellungen[feld] = {
                kennung: wert
                for kennung, wert in einstellungen[feld].items()
                if kennung in lesbar
            }

    verbindung.send_result(
        nachricht["id"],
        {
            "revision": modul.daten["revision"],
            "einstellungen": einstellungen,
        },
    )


@websocket_api.websocket_command(
    _schema(
        "speichern",
        revision=vol.All(int, vol.Range(min=0)),
        einstellungen=dict,
    )
)
@websocket_api.async_response
async def ws_speichern(hass, verbindung, nachricht) -> None:
    modul = _modul(hass, verbindung, nachricht, verwaltung=True)
    if not modul:
        return
    try:
        revision = await modul.async_einstellungen(
            nachricht["revision"],
            nachricht["einstellungen"],
        )
    except Exception as err:
        _fehler(verbindung, nachricht, err)
        return
    verbindung.send_result(nachricht["id"], {"revision": revision})


@websocket_api.websocket_command(
    {
        **_schema("absicht", befund_id=cv.string),
        vol.Optional("bis"): vol.Any(None, str),
        vol.Optional("aufheben", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_absicht(hass, verbindung, nachricht) -> None:
    modul = _modul(hass, verbindung, nachricht)
    if not modul:
        return

    try:
        if not nachricht["aufheben"] and "bis" not in nachricht:
            raise vol.Invalid("Gib ein Datum oder null an.")
        if nachricht["aufheben"] and "bis" in nachricht:
            raise vol.Invalid("Gib nur eine Aktion an.")

        def erlaubnis(befund: dict) -> bool:
            return darf_sehen(modul.haus.rechte(verbindung.user)) and _sichtbar(
                verbindung.user,
                befund,
            )

        await modul.async_absicht(
            nachricht["befund_id"],
            nachricht.get("bis"),
            aufheben=nachricht["aufheben"],
            erlaubnis=erlaubnis,
        )
    except Exception as err:
        _fehler(verbindung, nachricht, err)
        return
    verbindung.send_result(nachricht["id"], {})


@websocket_api.websocket_command(_schema("jetzt_pruefen"))
@websocket_api.async_response
async def ws_jetzt(hass, verbindung, nachricht) -> None:
    modul = _modul(hass, verbindung, nachricht)
    if not modul:
        return
    try:
        await modul.async_pruefen(manuell=True)
    except Exception as err:
        _fehler(verbindung, nachricht, err)
        return
    verbindung.send_result(
        nachricht["id"],
        {"bereit": modul.bereit},
    )


@websocket_api.websocket_command(_schema("abo"))
@callback
def ws_abo(hass, verbindung, nachricht) -> None:
    modul = _modul(hass, verbindung, nachricht)
    if not modul:
        return

    kennung = nachricht["id"]

    @callback
    def senden() -> None:
        if (
            hass.data.get(DATEN, {}).get(modul.eintrag_id) is not modul
            or not darf_sehen(modul.haus.rechte(verbindung.user))
        ):
            abmelden = verbindung.subscriptions.pop(kennung, None)
            if abmelden:
                abmelden()
            return
        verbindung.send_event(kennung, {"art": "geaendert"})

    verbindung.subscriptions[kennung] = modul.beobachten(senden)
    verbindung.send_result(kennung)


@callback
def registrieren(hass: HomeAssistant, modul: Hauszustand) -> None:
    laufzeiten = hass.data.setdefault(DATEN, {})
    laufzeiten[modul.eintrag_id] = modul

    if hass.data.get(REGISTRIERT):
        return

    for befehl in (
        ws_befunde,
        ws_batterien,
        ws_einstellungen,
        ws_speichern,
        ws_absicht,
        ws_jetzt,
        ws_abo,
    ):
        websocket_api.async_register_command(hass, befehl)

    hass.data[REGISTRIERT] = True


@callback
def abmelden(hass: HomeAssistant, eintrag_id: str) -> None:
    hass.data.get(DATEN, {}).pop(eintrag_id, None)

"""Websocket API for announcements."""

from __future__ import annotations

import logging

import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from . import Ansagen, Rolle
from .speicher import AnsagenFehler, kennung, pruefen

_LOGGER = logging.getLogger(__name__)

BASIS = "haus_macht_mit/ansagen"
_DATEN = "haus_macht_mit_ansagen_laufzeiten"
_REGISTRIERT = "haus_macht_mit_ansagen_websocket"

_LESEN = frozenset({Rolle.VERWALTUNG, Rolle.ERWACHSEN})


def _schema(name, extra=None):
    return {
        vol.Required("type"): f"{BASIS}/{name}",
        vol.Required("eintrag_id"): vol.All(str, vol.Length(min=1, max=128)),
        **(extra or {}),
    }


def _zugriff(hass, verbindung, nachricht, erlaubt):
    laufzeit = hass.data.get(_DATEN, {}).get(nachricht["eintrag_id"])
    if laufzeit is None:
        verbindung.send_error(
            nachricht["id"], "not_found", "Eintrag nicht gefunden"
        )
        return None

    rolle = laufzeit.rolle(verbindung.user)
    if rolle not in erlaubt:
        verbindung.send_error(
            nachricht["id"], "unauthorized", "Keine Berechtigung"
        )
        return None

    return laufzeit


def _fehler(verbindung, nachricht, fehler):
    if isinstance(fehler, AnsagenFehler):
        verbindung.send_error(
            nachricht["id"], "invalid_config", str(fehler)
        )
    else:
        _LOGGER.exception("Fehler in der Ansagen-Schnittstelle")
        verbindung.send_error(
            nachricht["id"], "service_error", "Vorgang fehlgeschlagen"
        )


@websocket_api.websocket_command(_schema("liste"))
@callback
def ws_liste(hass, verbindung, nachricht):
    laufzeit = _zugriff(hass, verbindung, nachricht, _LESEN)
    if laufzeit is None:
        return

    verbindung.send_result(
        nachricht["id"],
        {
            "revision": laufzeit.speicher.revision,
            "daten": laufzeit.speicher.daten,
        },
    )


@websocket_api.websocket_command(
    _schema(
        "speichern",
        {
            vol.Required("revision"): vol.All(int, vol.Range(min=0)),
            vol.Required("daten"): dict,
        },
    )
)
@websocket_api.async_response
async def ws_speichern(hass, verbindung, nachricht):
    laufzeit = _zugriff(
        hass, verbindung, nachricht, {Rolle.VERWALTUNG}
    )
    if laufzeit is None:
        return

    try:
        revision = await laufzeit.async_speichern(
            nachricht["daten"], nachricht["revision"]
        )
    except (AnsagenFehler, HomeAssistantError, OSError) as fehler:
        _fehler(verbindung, nachricht, fehler)
        return

    verbindung.send_result(nachricht["id"], {"revision": revision})


@websocket_api.websocket_command(
    _schema(
        "vorschau",
        {
            vol.Optional("ansage_id"): kennung,
            vol.Optional("ansage"): dict,
            vol.Optional("manuell", default=False): bool,
        },
    )
)
@websocket_api.async_response
async def ws_vorschau(hass, verbindung, nachricht):
    laufzeit = _zugriff(hass, verbindung, nachricht, _LESEN)
    if laufzeit is None:
        return

    try:
        if ("ansage_id" in nachricht) == ("ansage" in nachricht):
            raise AnsagenFehler("Genau eine Ansage angeben")

        if "ansage" in nachricht:
            if laufzeit.rolle(verbindung.user) != Rolle.VERWALTUNG:
                verbindung.send_error(
                    nachricht["id"], "unauthorized", "Keine Berechtigung"
                )
                return

            daten = laufzeit.speicher.daten
            if daten is None:
                raise AnsagenFehler("Zuerst Sprachdienst einrichten")

            entwurf = dict(nachricht["ansage"])
            erstellt = dt_util.utcnow().isoformat()
            for vorhanden in daten["ansagen"]:
                if vorhanden["id"] == entwurf.get("id"):
                    erstellt = vorhanden["erstellt"]
                    break

            entwurf["erstellt"] = erstellt
            ansage = pruefen({
                "tts": daten["tts"],
                "ansagen": [entwurf],
            })["ansagen"][0]
        else:
            ansage = laufzeit.ansage(nachricht["ansage_id"])

        ergebnis = await laufzeit.async_vorschau(
            ansage,
            manuell=nachricht["manuell"],
        )
    except (AnsagenFehler, HomeAssistantError, OSError) as fehler:
        _fehler(verbindung, nachricht, fehler)
        return

    verbindung.send_result(nachricht["id"], ergebnis)


@websocket_api.websocket_command(
    _schema("sprechen", {vol.Required("ansage_id"): kennung})
)
@websocket_api.async_response
async def ws_sprechen(hass, verbindung, nachricht):
    laufzeit = _zugriff(
        hass,
        verbindung,
        nachricht,
        {Rolle.VERWALTUNG, Rolle.ERWACHSEN, Rolle.KIND},
    )
    if laufzeit is None:
        return

    rolle = laufzeit.rolle(verbindung.user)
    ident = nachricht["ansage_id"]

    if rolle == Rolle.KIND:
        daten = laufzeit.speicher.daten or {}
        if daten.get("kinderruf") != ident:
            verbindung.send_error(
                nachricht["id"],
                "unauthorized",
                "Nur die feste Rufansage ist erlaubt",
            )
            return

    try:
        ergebnisse = await laufzeit.async_manuell(ident)
    except (AnsagenFehler, HomeAssistantError, OSError) as fehler:
        _fehler(verbindung, nachricht, fehler)
        return

    verbindung.send_result(
        nachricht["id"], {"ergebnisse": ergebnisse}
    )


@websocket_api.websocket_command(
    _schema(
        "durchsage",
        {
            vol.Required("text"): vol.All(str, vol.Length(min=1, max=200)),
            vol.Required("lautsprecher"): vol.All(
                [str], vol.Length(min=1, max=32)
            ),
            vol.Optional("lautstaerke", default=0.4): vol.All(
                vol.Any(int, float), vol.Range(min=0.01, max=1)
            ),
        },
    )
)
@websocket_api.async_response
async def ws_durchsage(hass, verbindung, nachricht):
    laufzeit = _zugriff(hass, verbindung, nachricht, _LESEN)
    if laufzeit is None:
        return

    rechte = verbindung.user.permissions
    if not all(
        rechte.check_entity(entity_id, POLICY_CONTROL)
        for entity_id in nachricht["lautsprecher"]
    ):
        verbindung.send_error(
            nachricht["id"], "unauthorized", "Keine Berechtigung"
        )
        return

    try:
        ergebnisse = await laufzeit.async_durchsage(
            nachricht["text"],
            nachricht["lautsprecher"],
            nachricht["lautstaerke"],
        )
    except (AnsagenFehler, HomeAssistantError, OSError) as fehler:
        _fehler(verbindung, nachricht, fehler)
        return

    verbindung.send_result(nachricht["id"], {"ergebnisse": ergebnisse})


@websocket_api.websocket_command(_schema("protokoll"))
@callback
def ws_protokoll(hass, verbindung, nachricht):
    laufzeit = _zugriff(hass, verbindung, nachricht, _LESEN)
    if laufzeit is None:
        return

    verbindung.send_result(
        nachricht["id"], {"eintraege": laufzeit.protokoll.eintraege}
    )


@callback
def registrieren(hass: HomeAssistant, laufzeit: Ansagen):
    hass.data.setdefault(_DATEN, {})[laufzeit.eintrag_id] = laufzeit

    if hass.data.get(_REGISTRIERT):
        return

    for befehl in (
        ws_liste,
        ws_speichern,
        ws_vorschau,
        ws_sprechen,
        ws_durchsage,
        ws_protokoll,
    ):
        websocket_api.async_register_command(hass, befehl)

    hass.data[_REGISTRIERT] = True


@callback
def abmelden(hass: HomeAssistant, eintrag_id: str):
    hass.data.get(_DATEN, {}).pop(eintrag_id, None)

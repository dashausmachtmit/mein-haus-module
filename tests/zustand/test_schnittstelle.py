"""Role and entity permission tests."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from homeassistant.auth.permissions.const import POLICY_READ

from custom_components.haus_macht_mit_module.zustand import (
    Hauszustand,
    darf_aendern,
    darf_sehen,
)
from custom_components.haus_macht_mit_module.zustand.schnittstelle import (
    DATEN,
    _befundliste,
    _modul,
    _sichtbar,
    abmelden,
    registrieren,
)


@pytest.mark.parametrize(
    ("rolle", "aktiv", "lesen", "aendern"),
    [
        ("verwaltung", True, True, True),
        ("erwachsen", True, True, False),
        ("kind", True, False, False),
        ("tablet", True, False, False),
        ("gesperrt", True, False, False),
        ("verwaltung", False, False, False),
    ],
)
def test_rollen(rolle, aktiv, lesen, aendern):
    rechte = SimpleNamespace(
        rolle=rolle,
        aktiv=aktiv,
        verwaltung=rolle == "verwaltung",
    )
    assert darf_sehen(rechte) is lesen
    assert darf_aendern(rechte) is aendern


def test_entitaetsrechte():
    user = Mock()
    user.permissions.check_entity.side_effect = (
        lambda kennung, recht: kennung != "sensor.geheim"
        and recht == POLICY_READ
    )
    befund = {
        "id": "geraet_weg:a",
        "entitaeten": ["sensor.a", "sensor.geheim"],
        "_quellen": [],
    }
    assert not _sichtbar(user, befund)


def test_verweis_darf_keinen_namen_verraten():
    user = Mock()
    user.permissions.check_entity.side_effect = (
        lambda kennung, _recht: kennung != "automation.privat"
    )
    befund = {
        "entitaeten": ["sensor.a"],
        "_quellen": ["automation.privat"],
    }
    assert not _sichtbar(user, befund)


def test_befundliste_filtert_auch_verlauf():
    user = Mock()
    user.permissions.check_entity.side_effect = (
        lambda kennung, _recht: kennung != "sensor.geheim"
    )
    sichtbar = {
        "id": "a",
        "titel": "Sichtbar",
        "dringend": False,
        "entitaeten": ["sensor.a"],
        "_quellen": [],
    }
    unsichtbar = {
        **sichtbar,
        "id": "b",
        "entitaeten": ["sensor.geheim"],
    }
    modul = SimpleNamespace(
        bereit=True,
        daten={
            "befunde": {"a": sichtbar, "b": unsichtbar},
            "absicht": {},
            "verlauf": [unsichtbar],
        }
    )
    antwort = _befundliste(modul, user)
    assert len(antwort["offen"]) == 1
    assert "_quellen" not in antwort["offen"][0]
    assert not antwort["verlauf"]


def test_rechte_bei_jedem_aufruf():
    haus = Mock()
    haus.rechte.side_effect = [
        SimpleNamespace(aktiv=True, rolle="erwachsen", verwaltung=False),
        SimpleNamespace(aktiv=True, rolle="kind", verwaltung=False),
    ]
    modul = SimpleNamespace(haus=haus)
    hass = SimpleNamespace(data={DATEN: {"test": modul}})
    verbindung = Mock()
    nachricht = {"id": 1, "eintrag_id": "test"}

    assert _modul(hass, verbindung, nachricht) is modul
    assert _modul(hass, verbindung, nachricht) is None
    assert verbindung.send_error.call_args.args[1] == "unauthorized"


def test_unbekannter_eintrag():
    hass = SimpleNamespace(data={})
    verbindung = Mock()
    assert _modul(hass, verbindung, {"id": 1, "eintrag_id": "fehlt"}) is None
    assert verbindung.send_error.call_args.args[1] == "not_found"


def test_kind_sieht_keine_anzahl():
    modul = Hauszustand.__new__(Hauszustand)
    modul.eintrag_id = "test"
    modul.daten = {
        "befunde": {"a": {"dringend": True}},
        "absicht": {},
    }
    rechte = SimpleNamespace(aktiv=True, rolle="kind", verwaltung=False)
    beschreibung = modul.beschreiben(rechte)
    assert not beschreibung["darf_sehen"]
    assert beschreibung["anzahl"] == 0
    assert beschreibung["dringend"] == 0


@pytest.mark.asyncio
async def test_registrierung_einmal_je_hass(hass, monkeypatch):
    registrierung = Mock()
    monkeypatch.setattr(
        "custom_components.haus_macht_mit_module.zustand.schnittstelle."
        "websocket_api.async_register_command",
        registrierung,
    )
    eins = SimpleNamespace(eintrag_id="eins")
    zwei = SimpleNamespace(eintrag_id="zwei")

    registrieren(hass, eins)
    registrieren(hass, zwei)
    assert registrierung.call_count == 7
    assert hass.data[DATEN] == {"eins": eins, "zwei": zwei}

    abmelden(hass, "eins")
    assert hass.data[DATEN] == {"zwei": zwei}


@pytest.mark.parametrize("rolle", ["erwachsen", "verwaltung"])
def test_einstellungen_ohne_gesperrte_geraete(monkeypatch, rolle):
    from custom_components.haus_macht_mit_module.zustand import schnittstelle

    register = SimpleNamespace(
        entities={
            "sensor.a": SimpleNamespace(entity_id="sensor.a", device_id="a"),
            "sensor.geheim": SimpleNamespace(
                entity_id="sensor.geheim", device_id="g"
            ),
        }
    )
    monkeypatch.setattr(schnittstelle.er, "async_get", lambda _h: register)
    einstellungen = {
        "ausgenommen": {
            "device_id": ["a", "g"],
            "entity_id": ["sensor.a", "sensor.geheim"],
        },
        "batterie_abweichend": {"a": 20, "g": 30},
        "batterietyp": {"a": "AA", "g": "AAA"},
    }
    haus = SimpleNamespace(
        rechte=lambda _u: SimpleNamespace(
            aktiv=True, rolle=rolle, verwaltung=rolle == "verwaltung"
        )
    )
    modul = SimpleNamespace(
        haus=haus, daten={"revision": 3, "einstellungen": einstellungen}
    )
    verbindung = Mock()
    verbindung.user.permissions.check_entity.side_effect = (
        lambda kennung, _recht: kennung != "sensor.geheim"
    )
    hass = SimpleNamespace(data={DATEN: {"test": modul}})
    schnittstelle.ws_einstellungen(
        hass, verbindung, {"id": 1, "eintrag_id": "test"}
    )
    antwort = verbindung.send_result.call_args.args[1]["einstellungen"]
    if rolle == "verwaltung":
        assert antwort == einstellungen
    else:
        assert antwort == {
            "ausgenommen": {"device_id": ["a"], "entity_id": ["sensor.a"]},
            "batterie_abweichend": {"a": 20},
            "batterietyp": {"a": "AA"},
        }

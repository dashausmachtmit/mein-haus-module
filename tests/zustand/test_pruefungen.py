"""Pure finding and reconciliation tests."""

from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from custom_components.haus_macht_mit_module.zustand.pruefungen import (
    Entitaet,
    Integration,
    Schnappschuss,
    abgleichen,
    pruefen,
)
from custom_components.haus_macht_mit_module.zustand.speicher import (
    STANDARD,
    neuer_stand,
)

JETZT = datetime(2026, 12, 12, 12, tzinfo=UTC)


def entitaet(kennung: str, **werte) -> Entitaet:
    standard = {
        "name": kennung,
        "wert": "unavailable",
        "geaendert": JETZT - timedelta(hours=2),
        "gemeldet": JETZT - timedelta(hours=2),
    }
    return Entitaet(kennung, **(standard | werte))


def bild(*entitaeten, **werte) -> Schnappschuss:
    return Schnappschuss(
        jetzt=JETZT,
        heute=JETZT.date(),
        start=werte.pop("start", JETZT - timedelta(days=2)),
        entitaeten={e.id: e for e in entitaeten},
        **werte,
    )


def lauf(
    s, abstaende=None, meldungen=None, einstellungen=None, bekannt=None
):
    return pruefen(
        s,
        deepcopy(einstellungen or STANDARD),
        {},
        abstaende or {},
        meldungen or {},
        bekannt,
    )


def test_geraet_komplett_weg():
    s = bild(
        entitaet("sensor.a", geraet_id="eins"),
        entitaet("sensor.b", geraet_id="eins"),
    )
    assert set(lauf(s).befunde) == {"geraet_weg:eins"}


def test_teilweise_weg():
    s = bild(
        entitaet("sensor.a", geraet_id="eins"),
        entitaet("sensor.b", geraet_id="eins", wert="20"),
    )
    assert not lauf(s).befunde


def test_zu_kurz_weg():
    s = bild(
        entitaet(
            "sensor.a",
            geaendert=JETZT - timedelta(minutes=59),
        )
    )
    assert not lauf(s).befunde


def test_deaktiviert_zaehlt_nicht():
    s = bild(
        entitaet("sensor.a", geraet_id="eins"),
        entitaet(
            "sensor.b",
            geraet_id="eins",
            wert="20",
            deaktiviert=True,
        ),
    )
    assert set(lauf(s).befunde) == {"geraet_weg:eins"}


def test_ohne_geraet():
    s = bild(entitaet("sensor.a"), entitaet("sensor.b"))
    assert set(lauf(s).befunde) == {
        "geraet_weg:sensor.a",
        "geraet_weg:sensor.b",
    }


def test_bruecke_fasst_kinder_zusammen():
    s = bild(
        entitaet("sensor.bruecke", geraet_id="b"),
        entitaet("sensor.kind", geraet_id="k"),
        entitaet("sensor.enkel", geraet_id="e"),
        bruecken={"k": "b", "e": "k"},
    )
    befunde = lauf(s).befunde
    assert set(befunde) == {"geraet_weg:b"}
    assert len(befunde["geraet_weg:b"]["entitaeten"]) == 3


def test_bruecke_erreichbar():
    s = bild(
        entitaet("sensor.bruecke", geraet_id="b", wert="on"),
        entitaet("sensor.kind", geraet_id="k"),
        bruecken={"k": "b"},
    )
    assert set(lauf(s).befunde) == {"geraet_weg:k"}


@pytest.mark.parametrize(
    ("status", "minuten", "reauth", "treffer"),
    [
        ("setup_error", 0, False, True),
        ("migration_error", 0, False, True),
        ("setup_retry", 14, False, False),
        ("setup_retry", 15, False, True),
        ("loaded", 0, True, True),
        ("loaded", 0, False, False),
        ("not_loaded", 30, False, False),
    ],
)
def test_integration(status, minuten, reauth, treffer):
    integration = Integration(
        "i",
        "Funk",
        status,
        JETZT - timedelta(minutes=minuten),
        reauth,
    )
    s = bild(
        entitaet("sensor.a", geraet_id="a", eintrag_id="i", wert="20"),
        integrationen={"i": integration},
    )
    assert ("integration_gestoert:i" in lauf(s).befunde) is treffer


def test_integration_verdichtet_ausfaelle():
    s = bild(
        entitaet("sensor.a", geraet_id="a", eintrag_id="i"),
        entitaet("sensor.b", geraet_id="b", eintrag_id="i"),
        integrationen={
            "i": Integration("i", "Funk", "setup_error", JETZT),
        },
    )
    befunde = lauf(s).befunde
    assert set(befunde) == {"integration_gestoert:i"}
    assert "2 Geräte" in befunde["integration_gestoert:i"]["text"]


@pytest.mark.parametrize(
    ("wert", "treffer"),
    [("14", True), ("15", False), ("16", False), ("unknown", False)],
)
def test_batterie(wert, treffer):
    s = bild(
        entitaet(
            "sensor.batterie",
            geraet_id="a",
            wert=wert,
            klasse="battery",
            einheit="%",
        )
    )
    assert ("batterie:a" in lauf(s).befunde) is treffer


def test_batterie_binaer_und_prozent():
    s = bild(
        entitaet(
            "sensor.batterie",
            geraet_id="a",
            wert="9",
            klasse="battery",
            einheit="%",
        ),
        entitaet(
            "binary_sensor.leer",
            geraet_id="a",
            wert="on",
            klasse="battery",
        ),
    )
    assert set(lauf(s).befunde) == {"batterie:a"}


def test_individuelle_grenze_und_typ():
    einstellungen = deepcopy(STANDARD)
    einstellungen["batterie_abweichend"]["a"] = 25
    einstellungen["batterietyp"]["a"] = "CR2032"
    s = bild(
        entitaet(
            "sensor.batterie",
            geraet_id="a",
            wert="20",
            klasse="battery",
            einheit="%",
        )
    )
    ergebnis = lauf(s, einstellungen=einstellungen)
    assert "CR2032" in ergebnis.befunde["batterie:a"]["tipp"]


@pytest.mark.parametrize("mobil", [True, False])
def test_ladbare_geraete_auslassen(mobil):
    s = bild(
        entitaet(
            "sensor.batterie",
            geraet_id="a",
            wert="5",
            klasse="battery",
            einheit="%",
            plattform="mobile_app" if mobil else "funk",
        ),
        entitaet(
            "binary_sensor.laden",
            geraet_id="a",
            klasse="battery_charging" if not mobil else "power",
            wert="off",
        ),
    )
    ergebnis = lauf(s)
    assert not ergebnis.batterien
    assert not ergebnis.befunde


@pytest.mark.parametrize(
    ("stunden", "anzahl", "abstand", "treffer"),
    [
        (7, 20, 600, True),
        (5, 20, 600, False),
        (7, 19, 600, False),
        (8, 20, 3600, False),
        (9, 20, 3600, True),
    ],
)
def test_stiller_sensor(stunden, anzahl, abstand, treffer):
    e = entitaet(
        "sensor.temperatur",
        wert="20",
        klasse="temperature",
        gemeldet=JETZT - timedelta(hours=stunden),
    )
    ergebnis = lauf(bild(e), {e.id: [abstand] * anzahl})
    assert ("sensor_still:sensor.temperatur" in ergebnis.befunde) is treffer


def test_neustart_ohne_fehlalarm():
    e = entitaet(
        "sensor.temperatur",
        wert="20",
        klasse="temperature",
        gemeldet=JETZT - timedelta(days=2),
    )
    s = bild(e, start=JETZT - timedelta(minutes=20))
    assert not lauf(s, {e.id: [300] * 30}).befunde


@pytest.mark.parametrize("klasse", ["window", "motion", "moisture"])
def test_binaere_sensoren_nicht_nach_stille_beurteilen(klasse):
    e = entitaet(
        "binary_sensor.test",
        wert="off",
        klasse=klasse,
        gemeldet=JETZT - timedelta(days=1),
    )
    assert not lauf(bild(e), {e.id: [300] * 30}).befunde


def test_hoechstens_dreissig_abstaende():
    e = entitaet(
        "sensor.temperatur",
        wert="20",
        klasse="temperature",
        gemeldet=JETZT,
    )
    ergebnis = lauf(
        bild(e),
        {e.id: [300] * 30},
        {e.id: JETZT - timedelta(seconds=310)},
    )
    assert len(ergebnis.abstaende[e.id]) == 30
    assert ergebnis.abstaende[e.id][-1] == 310


@pytest.mark.parametrize("domain", ["automation", "script", "scene"])
def test_fehlender_verweis(domain):
    quelle = entitaet(f"{domain}.test", wert="on")
    s = bild(quelle, verweise={quelle.id: frozenset({"light.fehlt"})})
    assert f"automation_kaputt:{quelle.id}" in lauf(s).befunde


def test_verweis_im_register_reicht():
    quelle = entitaet("automation.test", wert="on")
    ziel = entitaet("light.test", wert=None, vorhanden=False)
    s = bild(quelle, ziel, verweise={quelle.id: frozenset({ziel.id})})
    assert not lauf(s).befunde


def test_deaktivierter_verweis():
    quelle = entitaet("automation.test", wert="on")
    ziel = entitaet("light.test", wert=None, deaktiviert=True)
    s = bild(quelle, ziel, verweise={quelle.id: frozenset({ziel.id})})
    assert "automation_kaputt:automation.test" in lauf(s).befunde


def test_rest_einer_geloeschten_automation():
    quelle = entitaet("automation.alt", verwaist=True)
    befund = lauf(bild(quelle)).befunde["automation_rest:automation.alt"]
    assert "fehlt" in befund["titel"]
    assert "gelöscht" in befund["text"]
    assert "richtige Gerät" not in befund["tipp"]


def test_ungueltige_automation():
    quelle = entitaet("automation.test")
    assert set(lauf(bild(quelle)).befunde) == {
        "automation_kaputt:automation.test"
    }


@pytest.mark.parametrize(
    ("klasse", "dringend"),
    [
        ("smoke", True),
        ("gas", True),
        ("carbon_monoxide", True),
        ("moisture", True),
        ("motion", False),
        ("window", False),
    ],
)
def test_dringlichkeit(klasse, dringend):
    e = entitaet("binary_sensor.melder", klasse=klasse)
    befund = lauf(bild(e)).befunde["geraet_weg:binary_sensor.melder"]
    assert befund["dringend"] is dringend


def test_automation_mit_melder():
    quelle = entitaet("automation.warnung", wert="on")
    melder = entitaet("binary_sensor.rauch", wert="off", klasse="smoke")
    s = bild(
        quelle,
        melder,
        verweise={
            quelle.id: frozenset({melder.id, "light.fehlt"}),
        },
    )
    befund = lauf(s).befunde["automation_kaputt:automation.warnung"]
    assert befund["dringend"]


def test_folgen_begrenzt_und_echt():
    lampe = entitaet("light.flur")
    quellen = [
        entitaet(f"automation.a{i}", name=f"Regel {i}", wert="on")
        for i in range(8)
    ]
    s = bild(
        lampe,
        *quellen,
        verweise={q.id: frozenset({lampe.id}) for q in quellen},
    )
    folge = lauf(s).befunde["geraet_weg:light.flur"]["folge"]
    assert sum("Regel" in satz for satz in folge) == 5
    assert "Und 3 weitere." in folge


def test_absicht_ablauf_und_erholung():
    befund = lauf(bild(entitaet("sensor.a"))).befunde
    daten = neuer_stand()
    daten["befunde"] = befund
    daten["absicht"] = {"geraet_weg:sensor.a": JETZT.date().isoformat()}
    daten["gemeldet"] = list(befund)

    heute = abgleichen(daten, befund, JETZT, JETZT.date())
    assert heute["absicht"]

    morgen = JETZT + timedelta(days=1)
    offen = abgleichen(heute, befund, morgen, morgen.date())
    assert not offen["absicht"]

    erledigt = abgleichen(offen, {}, morgen, morgen.date())
    assert not erledigt["befunde"]
    assert not erledigt["gemeldet"]
    assert erledigt["verlauf"][0]["status"] == "erledigt"


def test_verlauf_begrenzt():
    daten = neuer_stand()
    daten["verlauf"] = [
        {
            "id": str(i),
            "art": "batterie",
            "erledigt_am": (JETZT - timedelta(hours=i)).isoformat(),
        }
        for i in range(250)
    ]
    daten["verlauf"].append(
        {
            "id": "alt",
            "art": "batterie",
            "erledigt_am": (JETZT - timedelta(days=91)).isoformat(),
        }
    )
    ergebnis = abgleichen(daten, {}, JETZT, JETZT.date())
    assert len(ergebnis["verlauf"]) == 200
    assert all(b["id"] != "alt" for b in ergebnis["verlauf"])


def test_dreitausend_entitaeten():
    entitaeten = [
        entitaet(
            f"sensor.wert_{i}",
            wert="20",
            klasse="temperature",
            geraet_id=f"g{i}",
        )
        for i in range(3000)
    ]
    entitaeten[123] = replace(entitaeten[123], wert="unavailable")
    ergebnis = lauf(bild(*entitaeten))
    assert set(ergebnis.befunde) == {"geraet_weg:g123"}
    assert len(ergebnis.abstaende) == 3000


def test_ausfall_uebersteht_neustart():
    """Home Assistant counts from zero after a restart."""
    kurz = JETZT - timedelta(minutes=11)
    s = bild(entitaet("sensor.a", geraet_id="eins", geaendert=kurz))
    assert not lauf(s).befunde
    alt = {
        "geraet_weg:eins": {
            "id": "geraet_weg:eins",
            "art": "geraet_weg",
            "entitaeten": ["sensor.a"],
        }
    }
    assert set(lauf(s, bekannt=alt).befunde) == {"geraet_weg:eins"}


def test_fernseher_darf_aus_sein():
    tag = timedelta(days=1)

    def tv(tage):
        return bild(
            entitaet(
                "media_player.tv",
                geraet_id="tv",
                klasse="tv",
                geaendert=JETZT - tage * tag,
            )
        )

    assert not lauf(tv(3)).befunde
    assert lauf(tv(8)).befunde


def test_erreichbarkeit_im_netz_zaehlt_nicht():
    s = bild(
        entitaet("sensor.a", geraet_id="eins"),
        entitaet("device_tracker.a", geraet_id="eins", wert="home"),
        entitaet("sensor.b", geraet_id="eins", vorhanden=False, wert=None),
    )
    assert set(lauf(s).befunde) == {"geraet_weg:eins"}


def test_verwaistes_geraet():
    s = bild(entitaet("light.alt", geraet_id="eins", verwaist=True))
    befund = lauf(s).befunde["geraet_rest:eins"]
    assert "gibt es nicht mehr" in befund["titel"]


def test_verwaister_rauchmelder_bleibt_dringend():
    s = bild(
        entitaet(
            "binary_sensor.rauch",
            geraet_id="eins",
            klasse="smoke",
            verwaist=True,
        )
    )
    befund = lauf(s).befunde["geraet_weg:eins"]
    assert befund["dringend"]


def test_rest_steht_nicht_als_repariert_im_verlauf():
    alt = lauf(bild(entitaet("light.alt"))).befunde
    assert set(alt) == {"geraet_weg:light.alt"}
    neu = lauf(bild(entitaet("light.alt", verwaist=True)), bekannt=alt).befunde
    stand = abgleichen(
        {
            "befunde": alt,
            "verlauf": [],
            "absicht": {},
            "gemeldet": [],
        },
        neu,
        JETZT,
        JETZT.date(),
    )
    assert set(stand["befunde"]) == {"geraet_rest:light.alt"}
    assert stand["verlauf"] == []


def test_szene_zur_laufzeit_und_ausgeschaltete_automation():
    s = bild(
        entitaet("automation.kino", wert="on"),
        entitaet("automation.alt", wert="off"),
        verweise={
            "automation.kino": frozenset({"scene.vorher"}),
            "automation.alt": frozenset({"light.weg"}),
        },
    )
    assert not lauf(s).befunde


def test_hausspeicher_ist_keine_batterie_zum_wechseln():
    s = bild(
        entitaet(
            "sensor.speicher",
            geraet_id="pv",
            klasse="battery",
            einheit="%",
            wert="4",
        ),
        entitaet("sensor.leistung", geraet_id="pv", klasse="power", wert="0"),
    )
    assert not lauf(s).befunde


# Detectors behind hubs, leftovers and renamed findings.


def rauch(kennung="binary_sensor.rauch", **werte):
    return entitaet(
        kennung, **({"klasse": "smoke", "geraet_id": kennung} | werte)
    )


def stand(**werte) -> dict:
    return neuer_stand() | werte


def schritt(vorher: dict, s: Schnappschuss) -> dict:
    """Check and reconcile once, and count urgent findings as announced."""
    neu = abgleichen(
        vorher,
        lauf(s, bekannt=vorher["befunde"]).befunde,
        JETZT,
        JETZT.date(),
    )
    neu["neu_gemeldet"] = sorted(
        k
        for k, b in neu["befunde"].items()
        if b["dringend"]
        and k not in neu["absicht"]
        and k not in neu["gemeldet"]
    )
    neu["gemeldet"] = sorted({*neu["gemeldet"], *neu["neu_gemeldet"]})
    return neu


HUB = "geraet_weg:hub"


def hinter_hub(*melder, hub="unavailable", **werte):
    return bild(
        entitaet("sensor.hub", geraet_id="hub", wert=hub, **werte),
        *melder,
        bruecken={m.gruppe: "hub" for m in melder},
    )


def test_weiterer_melder_hinter_gemeldetem_hub_meldet_neu():
    wasser = entitaet(
        "binary_sensor.wasser", klasse="moisture", geraet_id="wasser"
    )
    heil = replace(wasser, wert="off")
    a = schritt(stand(), hinter_hub(rauch(), heil))
    assert a["neu_gemeldet"] == [HUB]
    b = schritt(a, hinter_hub(rauch(), heil))
    assert b["neu_gemeldet"] == []
    c = schritt(b, hinter_hub(rauch(), wasser))
    assert c["neu_gemeldet"] == [HUB]

    # Both detectors are back and only the hub is still gone.
    d = schritt(c, hinter_hub(rauch(wert="off"), heil))
    assert d["gemeldet"] == []
    assert not d["befunde"][HUB]["dringend"]
    e = schritt(d, hinter_hub(rauch(), heil))
    assert e["neu_gemeldet"] == [HUB]


def test_ausgeblendeter_hub_verschweigt_keinen_melder():
    a = schritt(stand(), hinter_hub(rauch(wert="off")))
    a["absicht"] = {HUB: None}
    b = schritt(a, hinter_hub(rauch(wert="off")))
    assert b["absicht"] == {HUB: None}
    c = schritt(b, hinter_hub(rauch()))
    assert c["absicht"] == {}
    assert c["neu_gemeldet"] == [HUB]

    # Hidden on purpose with the detector in it: at most seven days.
    c["absicht"] = {HUB: None}
    d = schritt(c, hinter_hub(rauch()))
    assert d["absicht"] == {HUB: "2026-12-19"}


@pytest.mark.parametrize("domain", ["lock", "climate"])
def test_verwaister_hub_mit_echtem_ausfall_ist_kein_rest(domain):
    kind = entitaet(f"{domain}.kind", geraet_id="kind")
    befunde = lauf(hinter_hub(kind, verwaist=True)).befunde
    assert set(befunde) == {HUB}


@pytest.mark.parametrize("domain", ["lock", "siren", "alarm_control_panel"])
def test_schloss_und_alarm_sind_nie_ein_rest(domain):
    s = bild(entitaet(f"{domain}.a", geraet_id="a", verwaist=True))
    assert set(lauf(s).befunde) == {"geraet_weg:a"}


@pytest.mark.parametrize(
    "klasse", ["smoke", "gas", "carbon_monoxide", "moisture"]
)
def test_melder_weg_obwohl_das_geraet_antwortet(klasse):
    s = bild(
        rauch(klasse=klasse, geraet_id="a"),
        entitaet("sensor.batterie", geraet_id="a", wert="80"),
    )
    befund = lauf(s).befunde["geraet_weg:a"]
    assert befund["dringend"]
    assert befund["entitaeten"] == ["binary_sensor.rauch"]
    assert "teilweise" in befund["text"]


def test_melder_weg_und_batterie_schwach():
    s = bild(
        rauch(geraet_id="a"),
        entitaet(
            "sensor.batterie",
            geraet_id="a",
            wert="5",
            klasse="battery",
            einheit="%",
        ),
    )
    assert set(lauf(s).befunde) == {"geraet_weg:a", "batterie:a"}


def test_umbenannter_melder_am_selben_geraet():
    alt = rauch("binary_sensor.alt", geraet_id="a", verwaist=True)
    neu = rauch("binary_sensor.neu", geraet_id="a", wert="off")
    assert lauf(bild(alt, neu)).befunde == {}
    # Without a working successor the old name is all there is.
    andere = entitaet("sensor.b", geraet_id="a", wert="80")
    assert lauf(bild(alt, andere)).befunde["geraet_weg:a"]["dringend"]


def test_melder_ohne_zustand_ist_kein_rest():
    s = bild(
        rauch(geraet_id="a", wert=None, geaendert=None, vorhanden=False),
        entitaet("sensor.batterie", geraet_id="a", verwaist=True),
    )
    befund = lauf(s).befunde["geraet_weg:a"]
    assert befund["dringend"]
    assert "binary_sensor.rauch" in befund["entitaeten"]


def test_fremde_integration_verdeckt_keinen_melder():
    s = bild(
        rauch(geraet_id="a", eintrag_id="gut"),
        entitaet("sensor.x", geraet_id="a", eintrag_id="kaputt"),
        integrationen={
            "gut": Integration("gut", "Gut", "loaded"),
            "kaputt": Integration("kaputt", "Kaputt", "setup_error"),
        },
    )
    befunde = lauf(s).befunde
    assert set(befunde) == {"geraet_weg:a", "integration_gestoert:kaputt"}
    assert befunde["geraet_weg:a"]["dringend"]


def test_geloeschte_automation_mit_melder_bleibt_dringend():
    s = bild(
        rauch(wert="off"),
        entitaet("automation.alarm", verwaist=True),
        verweise={"automation.alarm": frozenset({"binary_sensor.rauch"})},
    )
    befund = lauf(s).befunde["automation_kaputt:automation.alarm"]
    assert befund["dringend"]


def test_hub_uebernimmt_melder_ohne_reparatureintrag():
    heil = hinter_hub(rauch(), hub="ok")
    a = schritt(stand(), heil)
    assert set(a["befunde"]) == {"geraet_weg:binary_sensor.rauch"}
    b = schritt(a, hinter_hub(rauch()))
    assert set(b["befunde"]) == {HUB}
    assert b["verlauf"] == []

    # The hub is back, the detector is not.
    c = schritt(b, heil)
    assert [v["id"] for v in c["verlauf"]] == [HUB]
    assert c["neu_gemeldet"] == []
    assert c["gemeldet"] == ["geraet_weg:binary_sensor.rauch"]

    # A flapping hub does not ring again and again.
    d = c
    for _ in range(3):
        d = schritt(d, hinter_hub(rauch()))
        assert d["neu_gemeldet"] == []
        d = schritt(d, heil)
        assert d["neu_gemeldet"] == []
    # A detector that worked in between is a new event.
    d = schritt(d, hinter_hub(rauch(wert="off"), hub="ok"))
    assert d["gemeldet"] == []
    assert schritt(d, heil)["neu_gemeldet"]


def test_neustart_mit_melder_hinter_hub():
    a = schritt(stand(), hinter_hub(rauch()))
    kurz = JETZT - timedelta(minutes=11)
    b = schritt(a, hinter_hub(rauch(geaendert=kurz), geaendert=kurz))
    assert b["befunde"][HUB]["dringend"]
    assert b["neu_gemeldet"] == []


def test_verbindungsversuch_ist_keine_reparatur():
    def lage(zustand, minuten):
        return bild(
            rauch(eintrag_id="i"),
            integrationen={
                "i": Integration(
                    "i", "I", zustand, JETZT - timedelta(minutes=minuten)
                )
            },
        )

    a = schritt(stand(), lage("loaded", 0))
    b = schritt(a, lage("setup_retry", 1))
    assert set(b["befunde"]) == set(a["befunde"])
    assert b["verlauf"] == [] and b["neu_gemeldet"] == []
    c = schritt(b, lage("setup_retry", 16))
    assert set(c["befunde"]) == {"integration_gestoert:i"}
    assert c["verlauf"] == []


def test_ausblendung_bleibt_beim_wechsel_zum_rest():
    echt = entitaet("light.a", geraet_id="a")
    a = schritt(stand(), bild(echt))
    a["absicht"] = {"geraet_weg:a": None}
    a["befunde"]["geraet_weg:a"]["seit"] = "2026-12-01T00:00:00+00:00"
    b = schritt(a, bild(replace(echt, verwaist=True)))
    assert b["absicht"] == {"geraet_rest:a": None}
    assert b["befunde"]["geraet_rest:a"]["seit"].startswith("2026-12-01")

    # Leftovers never reach the history, whichever way they go.
    c = schritt(b, bild(replace(echt, wert="on")))
    assert c["befunde"] == {} and c["verlauf"] == []


def test_rest_umgeht_die_wartezeit_nicht():
    echt = entitaet("light.a", geraet_id="a", verwaist=True)
    a = schritt(stand(), bild(echt))
    kurz = JETZT - timedelta(minutes=1)
    assert set(schritt(a, bild(replace(echt, geaendert=kurz)))["befunde"]) == {
        "geraet_rest:a"
    }
    neu = replace(echt, verwaist=False, geaendert=kurz)
    assert schritt(a, bild(neu))["befunde"] == {}


def test_kreis_aus_teilweise_erreichbaren_geraeten():
    s = bild(
        rauch("binary_sensor.a", geraet_id="a"),
        entitaet("sensor.a", geraet_id="a", wert="1"),
        rauch("binary_sensor.b", geraet_id="b"),
        entitaet("sensor.b", geraet_id="b", wert="1"),
        bruecken={"a": "b", "b": "a"},
    )
    assert set(lauf(s).befunde) == {"geraet_weg:a", "geraet_weg:b"}


def integration(zustand, *, reauth=False, minuten=60, kennung="i"):
    return {
        kennung: Integration(
            kennung,
            kennung.upper(),
            zustand,
            JETZT - timedelta(minutes=minuten),
            reauth,
        )
    }


def test_anmeldung_faellig_aber_melder_laeuft():
    laeuft = bild(
        rauch(eintrag_id="i", wert="off"),
        integrationen=integration("loaded", reauth=True),
    )
    befund = lauf(laeuft).befunde["integration_gestoert:i"]
    assert not befund["dringend"] and befund["folge"] == []
    weg = bild(
        rauch(eintrag_id="i"),
        integrationen=integration("loaded", reauth=True),
    )
    befund = lauf(weg).befunde["integration_gestoert:i"]
    assert befund["dringend"]
    assert any("keine Warnung" in f for f in befund["folge"])


def test_integration_beim_neuladen_ist_nicht_repariert():
    def lage(zustand):
        return bild(rauch(eintrag_id="i"), integrationen=integration(zustand))

    a = schritt(stand(), lage("setup_error"))
    assert a["neu_gemeldet"] == ["integration_gestoert:i"]
    for zustand in ("setup_in_progress", "setup_retry", "setup_error"):
        a = schritt(a, lage(zustand))
        assert set(a["befunde"]) == {"integration_gestoert:i"}
        assert a["verlauf"] == [] and a["neu_gemeldet"] == []

    # It loads again, but the detector stays silent. No second alarm.
    kurz = JETZT - timedelta(minutes=2)
    b = schritt(
        a,
        bild(
            rauch(eintrag_id="i", geaendert=kurz),
            integrationen=integration("loaded"),
        ),
    )
    assert set(b["befunde"]) == {"geraet_weg:binary_sensor.rauch"}
    assert b["neu_gemeldet"] == []


def test_hub_verbindet_sich_neu_waehrend_das_kind_wegbleibt():
    def lage(zustand):
        return bild(
            entitaet("sensor.hub", geraet_id="hub", eintrag_id="i"),
            entitaet("sensor.kind", geraet_id="kind", eintrag_id="j"),
            bruecken={"kind": "hub"},
            integrationen=integration(zustand, minuten=1)
            | integration("loaded", kennung="j"),
        )

    a = schritt(stand(), lage("loaded"))
    assert set(a["befunde"]) == {HUB}
    b = schritt(a, lage("setup_retry"))
    assert set(b["befunde"]) == {HUB}
    assert b["verlauf"] == []


def test_batterie_ohne_messwert_bleibt_schwach():
    def lage(wert):
        return bild(
            rauch(geraet_id="a", wert="off"),
            entitaet(
                "sensor.batterie",
                geraet_id="a",
                wert=wert,
                klasse="battery",
                einheit="%",
            ),
        )

    a = schritt(stand(), lage("5"))
    assert a["neu_gemeldet"] == ["batterie:a"]
    b = schritt(a, lage("unavailable"))
    assert "batterie:a" in b["befunde"] and b["verlauf"] == []
    c = schritt(b, lage("5"))
    assert c["neu_gemeldet"] == []
    d = schritt(c, lage("100"))
    assert d["befunde"] == {} and len(d["verlauf"]) == 1


def test_verstummter_sensor_faellt_ganz_aus():
    def lage(minuten):
        return bild(
            entitaet(
                "sensor.t",
                klasse="temperature",
                geaendert=JETZT - timedelta(minutes=minuten),
            )
        )

    still = {
        **schritt(stand(), lage(120))["befunde"]["geraet_weg:sensor.t"],
        "id": "sensor_still:sensor.t",
        "art": "sensor_still",
    }
    a = stand(befunde={still["id"]: still})
    b = schritt(a, lage(5))
    assert set(b["befunde"]) == {"sensor_still:sensor.t"}
    c = schritt(b, lage(70))
    assert set(c["befunde"]) == {"geraet_weg:sensor.t"}
    assert b["verlauf"] == c["verlauf"] == []

"""Play through random houses and check what must always hold."""

import random
from datetime import timedelta

import pytest

from custom_components.haus_macht_mit_module.zustand.pruefungen import (
    AUSFAELLE,
    RESTE,
    Entitaet,
    Integration,
    Schnappschuss,
    abgleichen,
    pruefen,
)
from custom_components.haus_macht_mit_module.zustand.speicher import (
    _pruefe_stand,
    neuer_stand,
)

from tests.zustand.test_pruefungen import JETZT

GERAETE = 6
KLASSEN = ("smoke", "gas", "carbon_monoxide", "moisture")
ZUSTAENDE = (
    "loaded",
    "loaded",
    "loaded",
    "setup_retry",
    "setup_error",
    "setup_in_progress",
)


@pytest.mark.parametrize("saat", range(150))
def test_kein_melder_bleibt_lautlos(saat):
    z = random.Random(saat)
    bruecken = {
        f"g{i}": f"g{z.randrange(GERAETE)}"
        for i in range(GERAETE)
        if z.random() < 0.6
    }
    melder = {i: z.choice(KLASSEN) for i in range(GERAETE) if z.random() < 0.7}
    werte = {}
    for i in range(GERAETE):
        werte[f"sensor.w{i}"] = "1"
        if i in melder:
            werte[f"binary_sensor.m{i}"] = "off"
    seit = dict.fromkeys(werte, JETZT)
    status = {"a": "loaded", "b": "loaded"}
    status_seit = dict.fromkeys(status, JETZT)
    daten, jetzt, gewarnt = neuer_stand(), JETZT, set()

    for _ in range(60):
        jetzt += timedelta(minutes=z.choice((1, 5, 30, 70)))
        for k in werte:
            if z.random() < 0.15:
                neu = "unavailable" if z.random() < 0.6 else "off"
                if neu != werte[k]:
                    werte[k], seit[k] = neu, jetzt
        for k in status:
            if z.random() < 0.15:
                status[k], status_seit[k] = z.choice(ZUSTAENDE), jetzt
        if z.random() < 0.05:
            # A restart makes Home Assistant count from zero.
            seit = dict.fromkeys(seit, jetzt - timedelta(minutes=10))

        s = Schnappschuss(
            jetzt=jetzt,
            heute=jetzt.date(),
            start=JETZT,
            entitaeten={
                k: Entitaet(
                    k,
                    wert=w,
                    name=k,
                    geraet_id=f"g{k[-1]}",
                    eintrag_id="ab"[int(k[-1]) % 2],
                    klasse=melder.get(int(k[-1]))
                    if k.startswith("binary")
                    else None,
                    geaendert=seit[k],
                    gemeldet=seit[k],
                )
                for k, w in werte.items()
            },
            integrationen={
                k: Integration(k, k, v, status_seit[k])
                for k, v in status.items()
            },
            bruecken=bruecken,
        )
        ergebnis = pruefen(
            s, daten["einstellungen"], {}, {}, {}, daten["befunde"]
        )
        vorher = daten
        daten = abgleichen(daten, ergebnis.befunde, jetzt, jetzt.date())
        befunde = daten["befunde"]
        offen = {k for k, b in befunde.items() if b["dringend"]}
        neu_gemeldet = offen - set(daten["gemeldet"])
        daten["gemeldet"] = sorted(offen)
        _pruefe_stand(daten)

        gedeckt = {
            m
            for k in offen
            if befunde[k]["art"] in AUSFAELLE
            for m in befunde[k]["_melder"]
        }
        for i in melder:
            k = f"binary_sensor.m{i}"
            if (
                werte[k] == "unavailable"
                and jetzt - seit[k] >= timedelta(minutes=60)
                and status["ab"[i % 2]] == "loaded"
            ):
                assert k in gedeckt, "a detector is silent"

        # Whoever is announced again must include a detector that is new.
        for k in neu_gemeldet:
            assert set(befunde[k]["_melder"]) - gewarnt, "rang twice"
        # And every new one does ring.
        for m in gedeckt - gewarnt:
            assert any(m in befunde[k]["_melder"] for k in neu_gemeldet), (
                "covered, but never announced"
            )
        assert all(werte[m] == "unavailable" for m in gedeckt)

        for b in daten["verlauf"]:
            assert b["art"] not in RESTE
            if b["erledigt_am"] == jetzt.isoformat() and b["art"] == "geraet_weg":
                assert any(werte[k] != "unavailable" for k in b["_haupt"]), (
                    "still gone, yet in the history"
                )
        assert vorher is not daten
        gewarnt = gedeckt

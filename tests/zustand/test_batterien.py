"""Battery history and estimation tests."""

from datetime import date, timedelta

from custom_components.haus_macht_mit_module.zustand.batterien import (
    fortschreiben,
    restwochen,
)

START = date(2026, 1, 1)


def kurve(tage: int, abfall: float = 0.5) -> list:
    return [
        [(START + timedelta(days=i)).isoformat(), 90 - i * abfall]
        for i in range(tage)
    ]


def test_ein_wert_pro_tag():
    werte = fortschreiben([], START, 80)
    werte = fortschreiben(werte, START, 79)
    assert werte == [["2026-01-01", 79]]


def test_hoechstens_hundertzwanzig_tage():
    werte = []
    for i in range(180):
        werte = fortschreiben(werte, START + timedelta(days=i), 80)
    assert len(werte) == 120
    assert werte[0][0] == (START + timedelta(days=60)).isoformat()


def test_batteriewechsel():
    werte = kurve(30, 2)
    werte = fortschreiben(werte, START + timedelta(days=30), 98)
    assert werte == [["2026-01-31", 98]]
    assert restwochen(werte) is None


def test_genau_zwanzig_keine_neue_reihe():
    werte = fortschreiben([], START, 50)
    werte = fortschreiben(werte, START + timedelta(days=1), 70)
    assert len(werte) == 2


def test_zu_wenig_tage():
    assert restwochen(kurve(13)) is None
    assert restwochen(kurve(14)) is None


def test_zu_wenig_abfall():
    assert restwochen(kurve(30, 0.05)) is None


def test_stabile_entladung():
    assert restwochen(kurve(15)) == 23


def test_unsichere_entladung():
    werte = kurve(30)
    for i, eintrag in enumerate(werte):
        eintrag[1] += 8 if i % 2 else -8
    assert restwochen(werte) is None


def test_konstanter_stand():
    assert restwochen(kurve(30, 0)) is None

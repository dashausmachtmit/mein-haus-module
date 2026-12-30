"""Test shopping operations, concurrency and delegated services."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from homeassistant.util import dt as dt_util

from custom_components.haus_macht_mit_module.familie.speicher import (
    Ungueltig,
    Verboten,
)

pytestmark = pytest.mark.asyncio


async def test_gleichzeitige_handys(familie, konto):
    user = konto()

    await asyncio.gather(
        *(
            familie.async_einkauf_tun(
                user,
                "hinzufuegen",
                name="Milch",
                menge="1",
            )
            for _ in range(30)
        )
    )

    artikel = await familie.async_einkauf(user)

    assert len(artikel) == 1
    assert artikel[0]["menge"] == "30"


async def test_gleichzeitige_unterschiedliche_artikel(familie, konto):
    user = konto()

    await asyncio.gather(
        *(
            familie.async_einkauf_tun(
                user,
                "hinzufuegen",
                name=f"Artikel {index}",
            )
            for index in range(30)
        )
    )

    artikel = await familie.async_einkauf(user)
    assert len(artikel) == 30
    assert len({eintrag["id"] for eintrag in artikel}) == 30


async def test_normalisierung_und_textmenge(familie, konto):
    user = konto()

    await familie.async_einkauf_tun(
        user,
        "hinzufuegen",
        name="Hafer Milch",
        menge="1 Liter",
    )

    ergebnis = await familie.async_einkauf_tun(
        user,
        "hinzufuegen",
        name="  HAFERMILCH  ",
        menge="2 Liter",
    )

    assert not ergebnis["geaendert"]
    assert ergebnis["meldung"] == "Steht schon drauf."
    assert (await familie.async_einkauf(user))[0]["menge"] == "1 Liter"


async def test_alle_operationen(familie, konto):
    user = konto()

    neu = await familie.async_einkauf_tun(
        user,
        "hinzufuegen",
        name="Brot",
        menge="2",
    )
    artikel_id = neu["id"]

    await familie.async_einkauf_tun(
        user,
        "umbenennen",
        id=artikel_id,
        name="Brötchen",
        menge="4",
    )

    await familie.async_einkauf_tun(user, "abhaken", id=artikel_id)
    artikel = (await familie.async_einkauf(user))[0]

    assert artikel["erledigt"]
    assert artikel["erledigt_am"]
    assert artikel["name"] == "Brötchen"
    assert artikel["menge"] == "4"

    await familie.async_einkauf_tun(user, "oeffnen", id=artikel_id)
    artikel = (await familie.async_einkauf(user))[0]

    assert not artikel["erledigt"]
    assert artikel["erledigt_am"] is None

    await familie.async_einkauf_tun(user, "loeschen", id=artikel_id)
    assert await familie.async_einkauf(user) == []


async def test_aufraeumen(familie, konto):
    user = konto()

    for name in ("Brot", "Milch"):
        artikel = await familie.async_einkauf_tun(
            user,
            "hinzufuegen",
            name=name,
        )
        if name == "Milch":
            await familie.async_einkauf_tun(
                user,
                "abhaken",
                id=artikel["id"],
            )

    ergebnis = await familie.async_einkauf_tun(user, "aufraeumen")
    assert ergebnis["entfernt"] == 1
    assert (await familie.async_einkauf(user))[0]["name"] == "Brot"


async def test_sieben_tage_ohne_warten(familie, konto, monkeypatch):
    user = konto()
    jetzt = datetime(2026, 4, 1, 12, 0, tzinfo=UTC)
    monkeypatch.setattr(dt_util, "utcnow", lambda: jetzt)

    neu = await familie.async_einkauf_tun(
        user,
        "hinzufuegen",
        name="Brot",
    )
    await familie.async_einkauf_tun(user, "abhaken", id=neu["id"])

    jetzt += timedelta(days=7) - timedelta(seconds=1)
    assert len(await familie.async_einkauf(user)) == 1

    jetzt += timedelta(seconds=1)
    await familie.einkauf.async_bereinigen()

    assert await familie.async_einkauf(user) == []


@pytest.mark.parametrize("rolle", ["kind", "tablet"])
@pytest.mark.parametrize(
    "operation",
    ["oeffnen", "umbenennen", "loeschen", "aufraeumen"],
)
async def test_eingeschraenkte_operationen(
    familie,
    konto,
    rolle,
    operation,
):
    with pytest.raises(Verboten):
        await familie.async_einkauf_tun(konto(rolle), operation)


@pytest.mark.parametrize("rolle", ["kind", "tablet"])
async def test_sichtbares_einkaufen(familie, konto, rolle):
    user = konto(rolle)

    neu = await familie.async_einkauf_tun(
        user,
        "hinzufuegen",
        name="Äpfel",
    )
    await familie.async_einkauf_tun(user, "abhaken", id=neu["id"])
    assert (await familie.async_einkauf(user))[0]["erledigt"]


@pytest.mark.parametrize("rolle", ["kind", "tablet"])
async def test_unsichtbare_liste(familie, konto, rolle):
    familie.speicher.daten["einstellungen"]["einkauf"]["sichtbar"] = []
    user = konto(rolle)

    with pytest.raises(Verboten):
        await familie.async_einkauf(user)

    with pytest.raises(Verboten):
        await familie.async_einkauf_tun(
            user,
            "hinzufuegen",
            name="Brot",
        )


@pytest.mark.parametrize(
    ("name", "menge"),
    [
        ("", ""),
        (" ", ""),
        ("x" * 81, ""),
        ("Milch", "x" * 21),
        ("Milch\nBrot", ""),
    ],
)
async def test_artikelgrenzen(familie, konto, name, menge):
    with pytest.raises(Ungueltig):
        await familie.async_einkauf_tun(
            konto(),
            "hinzufuegen",
            name=name,
            menge=menge,
        )


async def test_maximal_300_artikel(familie, konto):
    familie.speicher.daten["einkauf"] = [
        {
            "id": str(index),
            "name": f"Artikel {index}",
            "menge": "",
            "von": "Test",
            "erledigt": False,
            "erledigt_am": None,
        }
        for index in range(300)
    ]

    with pytest.raises(Ungueltig):
        await familie.async_einkauf_tun(
            konto(),
            "hinzufuegen",
            name="Zusätzlich",
        )


def _todo(familie):
    familie.speicher.daten["einstellungen"]["einkauf"] = {
        "quelle": "todo",
        "entity_id": "todo.einkauf",
        "sichtbar": ["kind", "tablet"],
    }


async def test_todo_hinzufuegen_mit_context(familie, konto, dienst):
    _todo(familie)
    user = konto()

    dienst.side_effect = [
        {"todo.einkauf": {"items": []}},
        None,
    ]

    await familie.async_einkauf_tun(
        user,
        "hinzufuegen",
        name="Milch",
        menge="2",
    )

    lesen, schreiben = dienst.await_args_list
    assert lesen.args[:2] == ("todo", "get_items")
    assert schreiben.args[:2] == ("todo", "add_item")
    assert schreiben.args[2]["item"] == "Milch ⟦2⟧"
    assert lesen.kwargs["context"].user_id == user.id
    assert schreiben.kwargs["context"].user_id == user.id


@pytest.mark.parametrize(
    ("operation", "zusatz", "dienstname"),
    [
        ("abhaken", {}, "update_item"),
        ("oeffnen", {}, "update_item"),
        ("umbenennen", {"name": "Hafermilch"}, "update_item"),
        ("loeschen", {}, "remove_item"),
        ("aufraeumen", {}, "remove_item"),
    ],
)
async def test_todo_operationen(
    familie,
    konto,
    dienst,
    operation,
    zusatz,
    dienstname,
):
    _todo(familie)
    user = konto()

    status = (
        "completed"
        if operation in {"oeffnen", "aufraeumen"}
        else "needs_action"
    )

    dienst.side_effect = [
        {
            "todo.einkauf": {
                "items": [
                    {
                        "uid": "abc",
                        "summary": "Milch",
                        "status": status,
                    }
                ]
            }
        },
        None,
    ]

    parameter = {} if operation == "aufraeumen" else {"id": "abc"}
    await familie.async_einkauf_tun(
        user,
        operation,
        **parameter,
        **zusatz,
    )

    aufruf = dienst.await_args_list[-1]
    assert aufruf.args[:2] == ("todo", dienstname)
    assert aufruf.args[2]["item"] == "abc"
    assert aufruf.kwargs["context"].user_id == user.id


async def test_todo_addiert_mengen(familie, konto, dienst):
    _todo(familie)

    dienst.side_effect = [
        {
            "todo.einkauf": {
                "items": [
                    {
                        "uid": "abc",
                        "summary": "Milch ⟦2⟧",
                        "status": "needs_action",
                    }
                ]
            }
        },
        None,
    ]

    await familie.async_einkauf_tun(
        konto(),
        "hinzufuegen",
        name="Milch",
        menge="3",
    )

    aufruf = dienst.await_args_list[-1]
    assert aufruf.args[1] == "update_item"
    assert aufruf.args[2]["rename"] == "Milch ⟦5⟧"


async def test_todo_ohne_leserecht(familie, konto, dienst):
    _todo(familie)
    user = konto()
    user.permissions.lesen.clear()

    with pytest.raises(Verboten):
        await familie.async_einkauf(user)

    dienst.assert_not_awaited()


async def test_todo_ohne_steuerrecht(familie, konto, dienst):
    _todo(familie)
    user = konto()
    user.permissions.steuern.clear()

    with pytest.raises(Verboten):
        await familie.async_einkauf_tun(
            user,
            "hinzufuegen",
            name="Milch",
        )

    dienst.assert_not_awaited()


async def test_todo_ohne_feature(hass, familie, konto, dienst):
    _todo(familie)
    hass.states.async_set(
        "todo.einkauf",
        "0",
        {"supported_features": 0},
    )
    dienst.return_value = {"todo.einkauf": {"items": []}}

    with pytest.raises(Ungueltig):
        await familie.async_einkauf_tun(
            konto(),
            "hinzufuegen",
            name="Milch",
        )

    assert dienst.await_count == 1

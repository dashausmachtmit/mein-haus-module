"""Apply individual operations to local or Home Assistant shopping lists."""

from __future__ import annotations

import asyncio
import re
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from homeassistant.components.todo import TodoListEntityFeature
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .speicher import (
    FamilienFehler,
    FamilienSpeicher,
    NichtGefunden,
    Ungueltig,
    Verboten,
)
from .termine import (
    ERWACHSENE,
    darf_lesen,
    darf_steuern,
    sichtbar,
    zugang,
)

OPERATIONEN = frozenset(
    {
        "hinzufuegen",
        "abhaken",
        "oeffnen",
        "umbenennen",
        "loeschen",
        "aufraeumen",
    }
)

KINDER_OPERATIONEN = frozenset({"hinzufuegen", "abhaken"})

MERKMALE = {
    "hinzufuegen": TodoListEntityFeature.CREATE_TODO_ITEM,
    "abhaken": TodoListEntityFeature.UPDATE_TODO_ITEM,
    "oeffnen": TodoListEntityFeature.UPDATE_TODO_ITEM,
    "umbenennen": TodoListEntityFeature.UPDATE_TODO_ITEM,
    "loeschen": TodoListEntityFeature.DELETE_TODO_ITEM,
    "aufraeumen": TodoListEntityFeature.DELETE_TODO_ITEM,
}

MENGEN_MUSTER = re.compile(r"^(.*?) ⟦([^⟦⟧]{1,20})⟧$")


def _text(wert: Any, maximum: int, leer: bool = False) -> str:
    if not isinstance(wert, str):
        raise Ungueltig("Gib einen gültigen Text ein.")

    wert = wert.strip()
    if (
        (not wert and not leer)
        or len(wert) > maximum
        or any(ord(zeichen) < 32 for zeichen in wert)
    ):
        raise Ungueltig(
            f"Prüfe deinen Text. Du kannst bis zu {maximum} Zeichen verwenden."
        )

    return wert


def _normal(name: str) -> str:
    return "".join(name.casefold().split())


def _addieren(alt: str, neu: str) -> str | None:
    if not re.fullmatch(r"[0-9]+", alt) or not re.fullmatch(r"[0-9]+", neu):
        return None

    ergebnis = str(int(alt) + int(neu))
    if len(ergebnis) > 20:
        raise Ungueltig("Deine Gesamtmenge ist zu groß.")

    return ergebnis


def _anzeigename(user: Any) -> str:
    name = getattr(user, "name", None)
    if not isinstance(name, str) or not name.strip():
        return "Familie"
    return "".join(z for z in name.strip() if ord(z) >= 32)[:100] or "Familie"


def _aufräumen(
    artikel: list[dict[str, Any]],
    jetzt: datetime,
) -> list[dict[str, Any]]:
    grenze = jetzt.astimezone(UTC) - timedelta(days=7)
    return [
        eintrag
        for eintrag in artikel
        if not eintrag["erledigt"]
        or datetime.fromisoformat(eintrag["erledigt_am"]).astimezone(UTC)
        > grenze
    ]


def _finden(
    artikel: list[dict[str, Any]],
    artikel_id: Any,
) -> dict[str, Any]:
    if not isinstance(artikel_id, str) or not artikel_id:
        raise Ungueltig("Wähle einen Artikel aus.")

    for eintrag in artikel:
        if eintrag["id"] == artikel_id:
            return eintrag

    raise NichtGefunden("Dieser Artikel steht nicht mehr auf deiner Liste.")


def _rechte(
    user: Any,
    rechte: Any,
    einstellung: dict[str, Any],
    operation: str | None = None,
) -> None:
    zugang(rechte)

    if not sichtbar(rechte, einstellung):
        raise Verboten("Du darfst diese Einkaufsliste nicht ansehen.")

    if operation is not None:
        if operation not in OPERATIONEN:
            raise Ungueltig("Wähle eine gültige Einkaufsaktion.")

        if (
            rechte.rolle not in ERWACHSENE
            and operation not in KINDER_OPERATIONEN
        ):
            raise Verboten("Du darfst diese Einkaufsaktion nicht ausführen.")

    if einstellung["quelle"] == "todo":
        entity_id = einstellung["entity_id"]

        if not darf_lesen(user, entity_id):
            raise Verboten("Du darfst diese Einkaufsliste nicht ansehen.")

        if operation is not None and not darf_steuern(user, entity_id):
            raise Verboten("Du darfst diese Einkaufsliste nicht ändern.")


def _parameter(
    operation: str,
    daten: dict[str, Any],
) -> dict[str, str]:
    erwartet = {
        "hinzufuegen": {"name", "menge"},
        "abhaken": {"id"},
        "oeffnen": {"id"},
        "umbenennen": {"id", "name", "menge"},
        "loeschen": {"id"},
        "aufraeumen": set(),
    }[operation]

    if set(daten) - erwartet:
        raise Ungueltig("Prüfe die Angaben zu deiner Einkaufsaktion.")

    ergebnis = {}

    if "id" in erwartet:
        ergebnis["id"] = _text(daten.get("id"), 255)

    if "name" in erwartet:
        ergebnis["name"] = _text(daten.get("name"), 80)

    if "menge" in daten or operation == "hinzufuegen":
        ergebnis["menge"] = _text(daten.get("menge", ""), 20, True)

    return ergebnis


def _offener_artikel(
    artikel: list[dict[str, Any]],
    name: str,
    ausnahme: str | None = None,
) -> dict[str, Any] | None:
    normal = _normal(name)
    return next(
        (
            eintrag
            for eintrag in artikel
            if not eintrag["erledigt"]
            and eintrag["id"] != ausnahme
            and _normal(eintrag["name"]) == normal
        ),
        None,
    )


def _operation(
    artikel: list[dict[str, Any]],
    operation: str,
    daten: dict[str, str],
    user: Any,
    jetzt: datetime,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Apply one operation to an isolated snapshot."""
    vorher = deepcopy(artikel)

    if operation == "hinzufuegen":
        eintrag = _offener_artikel(artikel, daten["name"])
        if eintrag is not None:
            menge = _addieren(eintrag["menge"], daten["menge"])
            if menge is None:
                return (
                    {
                        "geaendert": False,
                        "id": eintrag["id"],
                        "meldung": "Steht schon drauf.",
                    },
                    [],
                )
            eintrag["menge"] = menge

        else:
            if len(artikel) >= 300:
                raise Ungueltig(
                    "Du kannst höchstens 300 Artikel auf die Liste setzen."
                )

            eintrag = {
                "id": uuid4().hex,
                "name": daten["name"],
                "menge": daten["menge"],
                "von": _anzeigename(user),
                "erledigt": False,
                "erledigt_am": None,
            }
            artikel.append(eintrag)

    elif operation == "aufraeumen":
        entfernt = [eintrag for eintrag in artikel if eintrag["erledigt"]]
        artikel[:] = [eintrag for eintrag in artikel if not eintrag["erledigt"]]
        return (
            {
                "geaendert": bool(entfernt),
                "entfernt": len(entfernt),
            },
            entfernt,
        )

    else:
        eintrag = _finden(artikel, daten["id"])

        if operation == "abhaken":
            if not eintrag["erledigt"]:
                eintrag["erledigt"] = True
                eintrag["erledigt_am"] = jetzt.astimezone(UTC).isoformat()

        elif operation == "oeffnen":
            if _offener_artikel(artikel, eintrag["name"], eintrag["id"]):
                raise Ungueltig(
                    "Dieser Artikel steht schon offen auf deiner Liste."
                )
            eintrag["erledigt"] = False
            eintrag["erledigt_am"] = None

        elif operation == "umbenennen":
            if not eintrag["erledigt"] and _offener_artikel(
                artikel,
                daten["name"],
                eintrag["id"],
            ):
                raise Ungueltig(
                    "Dieser Artikel steht schon offen auf deiner Liste."
                )
            eintrag["name"] = daten["name"]
            if "menge" in daten:
                eintrag["menge"] = daten["menge"]

        elif operation == "loeschen":
            artikel.remove(eintrag)

    return (
        {
            "geaendert": artikel != vorher,
            "id": eintrag["id"],
        },
        [eintrag],
    )


def _todo_titel(eintrag: dict[str, Any]) -> str:
    name = eintrag["name"]
    menge = eintrag["menge"]

    if any(zeichen in name + menge for zeichen in "⟦⟧"):
        raise Ungueltig("Entferne die besonderen Mengenklammern aus deinem Text.")

    return f"{name} ⟦{menge}⟧" if menge else name


def _todo_artikel(roh: dict[str, Any]) -> dict[str, Any]:
    uid = roh.get("uid")
    titel = roh.get("summary")
    status = roh.get("status")

    if (
        not isinstance(uid, str)
        or not uid
        or len(uid) > 255
        or not isinstance(titel, str)
        or not titel.strip()
        or status not in {"needs_action", "completed"}
    ):
        raise FamilienFehler("Du kannst einen Eintrag dieser Liste nicht lesen.")

    treffer = MENGEN_MUSTER.fullmatch(titel)
    name = treffer.group(1) if treffer else titel
    menge = treffer.group(2) if treffer else ""

    erledigt_am = roh.get("completed")
    if isinstance(erledigt_am, datetime):
        erledigt_am = erledigt_am.isoformat()
    elif not isinstance(erledigt_am, str):
        erledigt_am = None

    return {
        "id": uid,
        "name": name,
        "menge": menge,
        "von": "",
        "erledigt": status == "completed",
        "erledigt_am": erledigt_am if status == "completed" else None,
    }


class Einkauf:
    """Coordinate shopping operations under one shared lock."""

    def __init__(
        self,
        hass: HomeAssistant,
        speicher: FamilienSpeicher,
        haus: Any,
        melden: Any,
    ) -> None:
        self.hass = hass
        self.speicher = speicher
        self.haus = haus
        self.melden = melden

    def _merkmal(self, entity_id: str, operation: str) -> None:
        zustand = self.hass.states.get(entity_id)
        if zustand is None:
            raise NichtGefunden("Du kannst diese Einkaufsliste nicht finden.")

        merkmale = zustand.attributes.get("supported_features", 0)
        if not isinstance(merkmale, int) or not merkmale & MERKMALE[operation]:
            raise Ungueltig(
                "Diese Einkaufsliste unterstützt deine Aktion nicht."
            )

    async def _dienst(
        self,
        user: Any,
        entity_id: str,
        dienst: str,
        **daten: Any,
    ) -> Any:
        lesen = dienst == "get_items"

        if not darf_lesen(user, entity_id) or (
            not lesen and not darf_steuern(user, entity_id)
        ):
            raise Verboten("Du darfst nicht auf diese Einkaufsliste zugreifen.")

        try:
            async with asyncio.timeout(10):
                return await self.hass.services.async_call(
                    "todo",
                    dienst,
                    {"entity_id": entity_id, **daten},
                    blocking=True,
                    return_response=lesen,
                    context=Context(user_id=user.id),
                )
        except (TimeoutError, HomeAssistantError, OSError) as err:
            raise FamilienFehler(
                "Du kannst die Einkaufsliste gerade nicht aktualisieren."
            ) from err

    async def _todo_lesen(
        self,
        user: Any,
        entity_id: str,
    ) -> list[dict[str, Any]]:
        antwort = await self._dienst(
            user,
            entity_id,
            "get_items",
            status=["needs_action", "completed"],
        )

        if not isinstance(antwort, dict):
            raise FamilienFehler("Du kannst die Einkaufsliste nicht lesen.")

        inhalt = antwort.get(entity_id)
        if not isinstance(inhalt, dict) or not isinstance(
            inhalt.get("items"),
            list,
        ):
            raise FamilienFehler("Du kannst die Einkaufsliste nicht lesen.")

        artikel = []
        ids = set()
        for roh in inhalt["items"]:
            if not isinstance(roh, dict):
                raise FamilienFehler("Du kannst einen Artikel nicht lesen.")

            eintrag = _todo_artikel(roh)
            if eintrag["id"] in ids:
                raise FamilienFehler("Deine Einkaufsliste enthält doppelte IDs.")

            ids.add(eintrag["id"])
            artikel.append(eintrag)

        return artikel

    async def _lokal_bereinigen(self) -> bool:
        daten = deepcopy(self.speicher.daten)
        artikel = _aufräumen(daten["einkauf"], dt_util.utcnow())

        if len(artikel) == len(daten["einkauf"]):
            return False

        daten["einkauf"] = artikel
        await self.speicher.async_schreiben(daten)
        return True

    async def async_bereinigen(self) -> None:
        """Remove expired local items."""
        async with self.speicher.sperre:
            self.speicher.bereit()
            geaendert = await self._lokal_bereinigen()

        if geaendert:
            self.melden("einkauf")

    async def async_liste(self, user: Any) -> list[dict[str, Any]]:
        geaendert = False

        async with self.speicher.sperre:
            self.speicher.bereit()
            einstellung = self.speicher.daten["einstellungen"]["einkauf"]

            _rechte(user, self.haus.rechte(user), einstellung)

            if einstellung["quelle"] == "todo":
                artikel = await self._todo_lesen(user, einstellung["entity_id"])
                _rechte(user, self.haus.rechte(user), einstellung)
            else:
                geaendert = await self._lokal_bereinigen()
                artikel = deepcopy(self.speicher.daten["einkauf"])

        if geaendert:
            self.melden("einkauf")

        return artikel

    async def async_tun(
        self,
        user: Any,
        operation: str,
        **parameter: Any,
    ) -> dict[str, Any]:
        async with self.speicher.sperre:
            self.speicher.bereit()
            einstellung = self.speicher.daten["einstellungen"]["einkauf"]
            _rechte(user, self.haus.rechte(user), einstellung, operation)
            daten = _parameter(operation, parameter)

            if einstellung["quelle"] == "todo":
                ergebnis = await self._todo_tun(
                    user,
                    einstellung,
                    operation,
                    daten,
                )
                geaendert = ergebnis["geaendert"]
            else:
                snapshot = deepcopy(self.speicher.daten)
                jetzt = dt_util.utcnow()
                artikel = _aufräumen(snapshot["einkauf"], jetzt)
                bereinigt = len(artikel) != len(snapshot["einkauf"])

                ergebnis, _ = _operation(
                    artikel,
                    operation,
                    daten,
                    user,
                    jetzt,
                )
                geaendert = bereinigt or ergebnis["geaendert"]

                if geaendert:
                    snapshot["einkauf"] = artikel
                    await self.speicher.async_schreiben(snapshot)

        if geaendert:
            self.melden("einkauf")

        return ergebnis

    async def _todo_tun(
        self,
        user: Any,
        einstellung: dict[str, Any],
        operation: str,
        daten: dict[str, str],
    ) -> dict[str, Any]:
        entity_id = einstellung["entity_id"]
        artikel = await self._todo_lesen(user, entity_id)
        vorher = {eintrag["id"] for eintrag in artikel}

        _rechte(user, self.haus.rechte(user), einstellung, operation)

        ergebnis, betroffen = _operation(
            artikel,
            operation,
            daten,
            user,
            dt_util.utcnow(),
        )

        if not ergebnis["geaendert"]:
            return ergebnis

        if operation == "aufraeumen":
            self._merkmal(entity_id, operation)
            entfernt = 0

            for eintrag in betroffen:
                _rechte(user, self.haus.rechte(user), einstellung, operation)
                await self._dienst(
                    user,
                    entity_id,
                    "remove_item",
                    item=eintrag["id"],
                )
                entfernt += 1
                self.melden("einkauf")

            return {"geaendert": True, "entfernt": entfernt}

        eintrag = betroffen[0]

        if operation == "hinzufuegen" and eintrag["id"] not in vorher:
            self._merkmal(entity_id, "hinzufuegen")
            await self._dienst(
                user,
                entity_id,
                "add_item",
                item=_todo_titel(eintrag),
            )
            return {"geaendert": True}

        if operation == "loeschen":
            self._merkmal(entity_id, operation)
            await self._dienst(
                user,
                entity_id,
                "remove_item",
                item=eintrag["id"],
            )
            return ergebnis

        self._merkmal(entity_id, "umbenennen")

        if operation in {"abhaken", "oeffnen"}:
            await self._dienst(
                user,
                entity_id,
                "update_item",
                item=eintrag["id"],
                status=(
                    "completed" if eintrag["erledigt"] else "needs_action"
                ),
            )
        else:
            await self._dienst(
                user,
                entity_id,
                "update_item",
                item=eintrag["id"],
                rename=_todo_titel(eintrag),
            )

        return ergebnis

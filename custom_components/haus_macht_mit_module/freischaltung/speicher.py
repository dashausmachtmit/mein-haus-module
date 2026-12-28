"""Persist the activation receipt."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from homeassistant.helpers.storage import Store

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

VERSION = 1

_KAUFNUMMER = re.compile(r"[0-9a-f]{20}")
_KUERZEL = re.compile(r"[0-9A-HJKMNP-TV-Z]{8}")


class Speicherfehler(Exception):
    """Report a receipt that could not be written."""


@dataclass(frozen=True, slots=True)
class Kauf:
    """Keep the minimal local activation receipt."""

    kaufnummer: str
    kuerzel: str
    test: bool


def lesen(roh: object) -> Kauf | None:
    """Validate stored data."""

    if not isinstance(roh, dict) or set(roh) != {"kauf"}:
        raise ValueError

    kauf = roh["kauf"]

    if kauf is None:
        return None

    if not isinstance(kauf, dict) or set(kauf) != {
        "kaufnummer",
        "kuerzel",
        "test",
    }:
        raise ValueError

    nummer, kuerzel, test = kauf["kaufnummer"], kauf["kuerzel"], kauf["test"]

    if (
        not isinstance(nummer, str)
        or not _KAUFNUMMER.fullmatch(nummer)
        or not isinstance(kuerzel, str)
        or not _KUERZEL.fullmatch(kuerzel)
        or type(test) is not bool
    ):
        raise ValueError

    return Kauf(nummer, kuerzel, test)


def _lesbar(pfad: Path) -> bool:
    """Check the file before Home Assistant could set it aside."""

    try:
        json.loads(pfad.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return True
    except (OSError, ValueError, RecursionError):
        return False

    return True


class Speicher:
    """Store one receipt per config entry."""

    def __init__(self, hass: HomeAssistant, eintrag_id: str) -> None:
        self._hass = hass
        self._store = Store[dict[str, Any]](
            hass,
            VERSION,
            f"haus_macht_mit.freischaltung.{eintrag_id}",
            private=True,
            atomic_writes=True,
        )
        self._pfad = Path(self._store.path)

    async def async_laden(self) -> tuple[Kauf | None, bool]:
        """Return the receipt and whether the file was damaged.

        The file holds nothing but the receipt. After damage the key is
        entered again, so there is nothing to preserve.
        """

        try:
            if not await self._hass.async_add_executor_job(
                _lesbar, self._pfad
            ):
                raise ValueError

            roh = await self._store.async_load()

            return (None if roh is None else lesen(roh)), False
        except Exception:
            _LOGGER.error(
                "Die Datei der Freischaltung ist beschädigt. "
                "Trage deinen Schlüssel noch einmal ein."
            )
            return None, True

    async def async_speichern(self, kauf: Kauf | None) -> None:
        """Write the receipt."""

        try:
            await self._store.async_save(
                {"kauf": None if kauf is None else asdict(kauf)}
            )
        except Exception:
            raise Speicherfehler from None

    async def async_entfernen(self) -> None:
        """Delete the file together with the entry."""

        await self._store.async_remove()

"""Manage offline activation of the paid modules."""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, ClassVar, Protocol

from homeassistant.components import persistent_notification
from homeassistant.core import callback

from . import schluessel
from .speicher import Kauf, Speicher, Speicherfehler

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from custom_components.haus_macht_mit.haus import Haus

_LOGGER = logging.getLogger(__name__)

MODULE = ("ansagen", "familie", "zustand", "mappe")

VERSUCHSFENSTER = 600
MAX_VERSUCHE = 10


class Rechte(Protocol):
    """Describe the required account properties."""

    rolle: str
    verwaltung: bool
    aktiv: bool
    user_id: str


class ZuVieleVersuche(Exception):
    """Reject excessive activation attempts."""


class Freischaltung:
    """Control module access for one configuration entry."""

    testbetrieb: ClassVar[bool] = False

    def __init__(
        self,
        hass: HomeAssistant,
        eintrag_id: str,
        haus: Haus,
    ) -> None:
        self.hass = hass
        self.eintrag_id = eintrag_id
        self.haus = haus

        self._speicher = Speicher(hass, eintrag_id)
        self._kauf: Kauf | None = None
        self._beschaedigt = False
        self._aktiv = False
        self._sperre = asyncio.Lock()

        self._beobachter: set[Callable[[], None]] = set()
        self._versuche: deque[float] = deque()

    def _hinweis(self) -> str:
        """Build a stable notification identifier."""

        return f"haus_macht_mit_freischaltung_{self.eintrag_id}"

    def _takt(self) -> float:
        """Read the monotonic event loop clock."""

        return self.hass.loop.time()

    async def async_laden(self) -> None:
        """Load the receipt."""

        async with self._sperre:
            self._kauf, self._beschaedigt = await self._speicher.async_laden()
            self._aktiv = True

            if self._beschaedigt:
                persistent_notification.async_create(
                    self.hass,
                    "Trage deinen Schlüssel in „Mein Haus“ unter "
                    "„Einrichten“, „Module“ noch einmal ein. "
                    "Bis dahin machen die Module Pause. "
                    "Auch bei Rauch oder Wasser kommt keine Ansage.",
                    title="Mein Haus: Schlüssel nicht lesbar",
                    notification_id=self._hinweis(),
                )

    async def async_beenden(self) -> None:
        """Release subscriptions."""

        async with self._sperre:
            self._aktiv = False
            self._beobachter.clear()
            self._versuche.clear()

    def frei(self) -> bool:
        """Honor existing receipts unless the purchase was refunded.

        A receipt stays valid when a later update no longer knows the kid.
        """

        kauf = self._kauf

        return (
            kauf is not None
            and (not kauf.test or self.testbetrieb)
            and not schluessel.gesperrt(kauf.kaufnummer)
        )

    def beschreiben(self, rechte: Rechte) -> dict[str, Any]:
        """Return account-specific information."""

        if not rechte.aktiv or rechte.rolle not in {
            "verwaltung",
            "erwachsen",
            "kind",
            "tablet",
        }:
            raise PermissionError

        antwort: dict[str, Any] = {"frei": self.frei()}

        if rechte.verwaltung and rechte.rolle == "verwaltung":
            kauf = self._kauf
            antwort["schluessel"] = kauf.kuerzel if kauf else None
            antwort["gesperrt"] = bool(
                kauf and schluessel.gesperrt(kauf.kaufnummer)
            )
            antwort["beschaedigt"] = self._beschaedigt

        return antwort

    def uebersicht(self, rechte: Rechte) -> dict[str, Any]:
        """Describe the state for the views, empty for blocked accounts."""

        try:
            return {"eintrag_id": self.eintrag_id, **self.beschreiben(rechte)}
        except PermissionError:
            return {}

    @callback
    def beobachten(self, funktion: Callable[[], None]) -> Callable[[], None]:
        """Subscribe to changes."""

        self._beobachter.add(funktion)

        @callback
        def abmelden() -> None:
            self._beobachter.discard(funktion)

        return abmelden

    @callback
    def _melden(self) -> None:
        """Notify listeners."""

        for funktion in tuple(self._beobachter):
            try:
                funktion()
            except Exception:
                _LOGGER.error(
                    "Ein Beobachter der Freischaltung ist fehlgeschlagen."
                )

    def _versuch_zaehlen(self) -> None:
        """Apply a shared sliding window per entry."""

        jetzt = self._takt()

        while self._versuche and (
            jetzt - self._versuche[0] >= VERSUCHSFENSTER
        ):
            self._versuche.popleft()

        if len(self._versuche) >= MAX_VERSUCHE:
            raise ZuVieleVersuche

        self._versuche.append(jetzt)

    async def _speichern(self, kauf: Kauf | None) -> None:
        """Persist first, then apply."""

        await self._speicher.async_speichern(kauf)

        self._kauf = kauf
        self._beschaedigt = False
        persistent_notification.async_dismiss(self.hass, self._hinweis())
        self._melden()

    async def async_einloesen(self, eingabe: str) -> None:
        """Verify and persist a new activation receipt."""

        async with self._sperre:
            if not self._aktiv:
                raise Speicherfehler

            self._versuch_zaehlen()

            nachweis = schluessel.pruefen(
                eingabe,
                testbetrieb=self.testbetrieb,
            )

            await self._speichern(
                Kauf(nachweis.kaufnummer, nachweis.kuerzel, nachweis.test)
            )

    async def async_entfernen(self) -> None:
        """Remove the receipt."""

        async with self._sperre:
            if not self._aktiv:
                raise Speicherfehler

            await self._speichern(None)

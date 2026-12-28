"""Build German speech from fixed announcement components."""

from __future__ import annotations

import asyncio
import re
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

MAX_TEXT = 3000

_MONATE = (
    "",
    "Januar",
    "Februar",
    "März",
    "April",
    "Mai",
    "Juni",
    "Juli",
    "August",
    "September",
    "Oktober",
    "November",
    "Dezember",
)

_TAGE = (
    "Montag",
    "Dienstag",
    "Mittwoch",
    "Donnerstag",
    "Freitag",
    "Samstag",
    "Sonntag",
)

_EINER = (
    "null",
    "eins",
    "zwei",
    "drei",
    "vier",
    "fünf",
    "sechs",
    "sieben",
    "acht",
    "neun",
    "zehn",
    "elf",
    "zwölf",
    "dreizehn",
    "vierzehn",
    "fünfzehn",
    "sechzehn",
    "siebzehn",
    "achtzehn",
    "neunzehn",
)

_ZEHNER = (
    "",
    "",
    "zwanzig",
    "dreißig",
    "vierzig",
    "fünfzig",
    "sechzig",
    "siebzig",
    "achtzig",
    "neunzig",
)

_WETTER = {
    "clear-night": "klar",
    "cloudy": "bewölkt",
    "fog": "neblig",
    "hail": "hagelig",
    "lightning": "gewittrig",
    "lightning-rainy": "regnerisch mit Gewittern",
    "partlycloudy": "teilweise bewölkt",
    "pouring": "stark regnerisch",
    "rainy": "regnerisch",
    "snowy": "verschneit",
    "snowy-rainy": "nasskalt mit Schneeregen",
    "sunny": "sonnig",
    "windy": "windig",
    "windy-variant": "windig und bewölkt",
}

_UNGUELTIG = re.compile(
    r"(?:unknown|unavailable|none|null|nan|infinity)",
    re.IGNORECASE,
)

_DATUM = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b")
_ZEIT = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)(?: Uhr)?\b")
_GRAD = re.compile(r"(?<!\w)(-?\d+(?:[.,]\d+)?)\s*°(?:C)?")
_ZAHL = re.compile(r"(?<![\w.])(-?\d{1,6}(?:[.,]\d+)?)(?![\w])")


def zahl(wert: int) -> str:
    if wert < 0:
        return "minus " + zahl(-wert)
    if wert < 20:
        return _EINER[wert]
    if wert < 100:
        zehner, einer = divmod(wert, 10)
        anfang = ""
        if einer:
            anfang = ("ein" if einer == 1 else zahl(einer)) + "und"
        return anfang + _ZEHNER[zehner]
    if wert < 1000:
        hunderter, rest = divmod(wert, 100)
        anfang = "ein" if hunderter == 1 else zahl(hunderter)
        return anfang + "hundert" + (zahl(rest) if rest else "")
    if wert < 1_000_000:
        tausender, rest = divmod(wert, 1000)
        anfang = "ein" if tausender == 1 else zahl(tausender)
        return anfang + "tausend" + (zahl(rest) if rest else "")
    raise ValueError("Zahl zu groß")


def dezimal(wert) -> str | None:
    try:
        nummer = Decimal(str(wert).replace(",", "."))
        if not nummer.is_finite() or abs(nummer) >= 1_000_000:
            return None
        nummer = nummer.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        if abs(nummer) >= 1_000_000:
            return None
    except (InvalidOperation, ValueError, TypeError):
        return None

    vorzeichen = "minus " if nummer < 0 else ""
    ganz, rest = divmod(abs(nummer), 1)
    ergebnis = vorzeichen + zahl(int(ganz))
    if rest:
        ergebnis += " Komma " + zahl(int(rest * 10))

    return ergebnis


def grad(wert, *, ganz: bool = False) -> str | None:
    """Speak a temperature: one degree is "ein Grad", not "eins Grad"."""
    if ganz:
        try:
            wert = round(float(wert))
        except (TypeError, ValueError, OverflowError):
            return None
    text = dezimal(wert)
    if text is None:
        return None
    if text in {"eins", "minus eins"}:
        text = text[:-1]
    return f"{text} Grad"


def uhrzeit(zeit: datetime | time) -> str:
    stunde = "ein" if zeit.hour == 1 else zahl(zeit.hour)
    ergebnis = stunde + " Uhr"

    if zeit.minute:
        ergebnis += " " + zahl(zeit.minute)

    return ergebnis


def datum(tag: date) -> str:
    besonders = {
        1: "erste",
        3: "dritte",
        7: "siebte",
        8: "achte",
    }
    ordnung = besonders.get(tag.day)
    if ordnung is None:
        ordnung = zahl(tag.day) + ("te" if tag.day < 20 else "ste")
    return f"{ordnung} {_MONATE[tag.month]} {zahl(tag.year)}"


def _sauber(wert):
    if not isinstance(wert, str):
        return None
    wert = " ".join(wert.split())
    if not wert or _UNGUELTIG.fullmatch(wert):
        return None
    if "<" in wert or ">" in wert:
        return None
    return wert[:500]


def _aufzaehlung(werte):
    if len(werte) <= 1:
        return "".join(werte)
    return ", ".join(werte[:-1]) + " und " + werte[-1]


def _satz(text):
    text = _sauber(text)
    if text is None:
        return None

    def datum_ersetzen(treffer):
        try:
            tag, monat, jahr = map(int, treffer.groups())
            return datum(date(jahr, monat, tag))
        except ValueError:
            return treffer.group(0)

    text = _DATUM.sub(datum_ersetzen, text)
    text = _ZEIT.sub(
        lambda m: uhrzeit(time(int(m[1]), int(m[2]))),
        text,
    )
    text = _GRAD.sub(
        lambda m: grad(m[1]) or f"{m[1]} Grad",
        text,
    )
    text = _ZAHL.sub(lambda m: dezimal(m[1]) or m[1], text)

    return text if text.endswith((".", "!", "?")) else text + "."


async def async_optional_umformulieren(text: str) -> str:
    """Extension point. Disabled by default."""
    return text


def _lokale_zeit(wert, zeitzone):
    if not isinstance(wert, str):
        return None

    try:
        if len(wert) == 10:
            tag = date.fromisoformat(wert)
            return datetime.combine(tag, time.min, tzinfo=zeitzone)

        zeit = dt_util.parse_datetime(wert)
        if zeit is None:
            return None
        if zeit.tzinfo is None:
            zeit = zeit.replace(tzinfo=zeitzone)
        return zeit.astimezone(zeitzone)
    except (ValueError, TypeError, OverflowError):
        return None


class Text:
    """Build speech without evaluating user templates."""

    def __init__(self, hass: HomeAssistant):
        self.hass = hass
        # Set by the family module: async (day) -> names of the bins.
        self.abholungen = None

    def _zustand(self, entity_id):
        zustand = self.hass.states.get(entity_id)
        if zustand is None or _sauber(zustand.state) is None:
            return None
        return zustand

    async def _dienst(self, domain, dienst, daten):
        try:
            async with asyncio.timeout(8):
                antwort = await self.hass.services.async_call(
                    domain,
                    dienst,
                    daten,
                    blocking=True,
                    return_response=True,
                )
            return antwort if isinstance(antwort, dict) else {}
        except (HomeAssistantError, TimeoutError, ValueError):
            return {}

    async def _wetter(self, entity_id, jetzt):
        zustand = self._zustand(entity_id)
        if zustand is None:
            return None

        antwort = await self._dienst(
            "weather",
            "get_forecasts",
            {"entity_id": entity_id, "type": "daily"},
        )

        daten = antwort.get(entity_id)
        vorhersagen = daten.get("forecast") if isinstance(daten, dict) else None

        if isinstance(vorhersagen, list):
            for eintrag in vorhersagen:
                if not isinstance(eintrag, dict):
                    continue

                zeit = _lokale_zeit(eintrag.get("datetime"), jetzt.tzinfo)
                if zeit is None or zeit.date() != jetzt.date():
                    continue

                beschreibung = _WETTER.get(eintrag.get("condition"))
                temperatur = grad(eintrag.get("temperature"), ganz=True)
                einheit = zustand.attributes.get("temperature_unit")

                teile = []
                if beschreibung:
                    teile.append(f"Heute wird es {beschreibung}")
                if temperatur and einheit == "°C":
                    teile.append(f"bei bis zu {temperatur}")

                if beschreibung:
                    return ", ".join(teile)
                if temperatur and einheit == "°C":
                    return f"Heute werden es bis zu {temperatur}"

        beschreibung = _WETTER.get(zustand.state)
        return f"Im Moment ist es {beschreibung}" if beschreibung else None

    async def _kalender(self, kalender, tag, zeitzone):
        beginn = datetime.combine(tag, time.min, tzinfo=zeitzone)
        ende = datetime.combine(
            tag + timedelta(days=1), time.min, tzinfo=zeitzone
        )

        antwort = await self._dienst(
            "calendar",
            "get_events",
            {
                "entity_id": kalender,
                "start_date_time": beginn.isoformat(),
                "end_date_time": ende.isoformat(),
            },
        )

        ergebnis = []

        for entity_id in kalender:
            daten = antwort.get(entity_id)
            if not isinstance(daten, dict):
                continue

            ereignisse = daten.get("events")
            if not isinstance(ereignisse, list):
                continue

            for eintrag in ereignisse[:100]:
                if not isinstance(eintrag, dict):
                    continue

                titel = _sauber(eintrag.get("summary"))
                start = _lokale_zeit(eintrag.get("start"), zeitzone)
                schluss = _lokale_zeit(eintrag.get("end"), zeitzone)

                if titel is None or start is None or schluss is None:
                    continue

                if schluss <= beginn or start >= ende or schluss <= start:
                    continue

                ganztaegig = len(eintrag["start"]) == 10
                ergebnis.append((start, schluss, titel, ganztaegig))

        return sorted(ergebnis, key=lambda eintrag: eintrag[0])

    async def _baustein(self, baustein, jetzt, kontext):
        art = baustein["art"]

        if art == "begruessung":
            if 5 <= jetzt.hour < 11:
                return "Guten Morgen"
            if 11 <= jetzt.hour < 18:
                return "Guten Tag"
            return "Guten Abend"

        if art == "anwesende":
            namen = []
            for entity_id in baustein["personen"]:
                zustand = self._zustand(entity_id)
                if zustand is not None and zustand.state == "home":
                    name = _sauber(zustand.attributes.get("friendly_name"))
                    if name:
                        namen.append(name)

            if not namen:
                return None

            verb = "ist" if len(namen) == 1 else "sind"
            return f"{_aufzaehlung(namen)} {verb} zu Hause"

        if art == "wetter":
            return await self._wetter(baustein["entity_id"], jetzt)

        if art == "termine":
            ereignisse = await self._kalender(
                baustein["kalender"], jetzt.date(), jetzt.tzinfo
            )
            texte = []

            for start, ende, titel, ganztaegig in ereignisse:
                if dt_util.as_utc(ende) <= dt_util.as_utc(jetzt):
                    continue

                if ganztaegig:
                    texte.append(f"Heute ist {titel}")
                elif dt_util.as_utc(start) <= dt_util.as_utc(jetzt):
                    texte.append(f"Gerade läuft {titel}")
                else:
                    texte.append(f"Um {uhrzeit(start)} steht {titel} an")

                if len(texte) >= 8:
                    break

            return ". ".join(texte) or None

        if art == "muell":
            morgen = baustein.get("morgen", True)
            tag = jetzt.date() + timedelta(days=int(morgen))
            if "entity_id" in baustein:
                ereignisse = await self._kalender(
                    [baustein["entity_id"]], tag, jetzt.tzinfo
                )
                namen = [
                    name
                    for _, ende, name, _ in ereignisse
                    if dt_util.as_utc(ende) > dt_util.as_utc(jetzt)
                ]
            elif self.abholungen is not None:
                namen = await self.abholungen(tag)
            else:
                namen = []

            titel = list(dict.fromkeys(
                name for name in map(_sauber, namen) if name
            ))

            if not titel:
                return None

            wann = "Morgen" if morgen else "Heute"
            return f"{wann} ist die Abfuhr für {_aufzaehlung(titel[:5])}"

        if art == "fenster":
            fenster = []
            for entity_id in baustein["sensoren"]:
                zustand = self._zustand(entity_id)
                if zustand is not None and zustand.state == "on":
                    name = _sauber(zustand.attributes.get("friendly_name"))
                    if name:
                        fenster.append(name)

            if not fenster:
                return None

            verb = "ist" if len(fenster) == 1 else "sind"
            return f"{_aufzaehlung(fenster)} {verb} noch offen"

        if art == "temperatur":
            zustand = self._zustand(baustein["entity_id"])
            if zustand is None:
                return None

            if zustand.attributes.get("unit_of_measurement") != "°C":
                return None

            wert = grad(zustand.state)
            if wert is None:
                return None

            ort = _sauber(baustein.get("ort"))
            if ort:
                return f"{ort} sind es {wert}"
            return f"Die Temperatur beträgt {wert}"

        if art == "geburtstage":
            namen = [
                person["name"]
                for person in baustein["personen"]
                if person["datum"] == jetzt.strftime("%m-%d")
                and _sauber(person["name"])
            ]
            if not namen:
                return None

            verb = "hat" if len(namen) == 1 else "haben"
            return f"{_aufzaehlung(namen)} {verb} heute Geburtstag"

        if art == "satz":
            werte = {
                "uhrzeit": uhrzeit(jetzt),
                "datum": datum(jetzt.date()),
                "wochentag": _TAGE[jetzt.weekday()],
                "raum": _sauber(kontext.get("raum")),
                "geraet": _sauber(kontext.get("geraet")),
            }
            text = baustein["text"]

            for name, wert in werte.items():
                platzhalter = "{" + name + "}"
                if platzhalter in text:
                    if not wert:
                        return None
                    text = text.replace(platzhalter, wert)

            return text

        return None

    async def async_bauen(self, ansage, jetzt=None, kontext=None):
        jetzt = jetzt or dt_util.now()
        kontext = kontext or {}
        art = ansage["ausloeser"]["art"]

        if art in {"rauch", "wasser"}:
            melder = "Rauchmelder" if art == "rauch" else "Wassermelder"
            ort = _sauber(kontext.get("raum")) or _sauber(
                kontext.get("geraet")
            )
            text = f"Achtung! Ein {melder} hat ausgelöst."
            return f"{text} Ort: {ort}." if ort else text

        saetze = []
        laenge = 0

        for baustein in ansage["bausteine"]:
            roh = await self._baustein(baustein, jetzt, kontext)
            satz = _satz(roh)
            if not satz:
                continue

            if laenge + len(satz) + 1 > MAX_TEXT:
                break

            saetze.append(satz)
            laenge += len(satz) + 1

        return await async_optional_umformulieren(" ".join(saetze))

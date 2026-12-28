"""Evaluate immutable Home Assistant snapshots."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from statistics import median

from . import batterien
from .folgen import BEZEICHNUNG, ableiten, ist_kritisch, ist_melder

MESSKLASSEN = frozenset(
    {
        "temperature",
        "humidity",
        "moisture",
        "carbon_dioxide",
        "illuminance",
        "pressure",
    }
)


# Leftovers of deleted things. Nothing is broken, so they never raise a count.
RESTE = frozenset({"automation_rest", "geraet_rest"})

# Findings that mean "these entities cannot be reached right now".
AUSFAELLE = frozenset({"geraet_rest", "geraet_weg", "integration_gestoert"})

# The same thing under a new name once it turns out to be a leftover.
VORGAENGER = {
    "automation_rest": "automation_kaputt",
    "geraet_rest": "geraet_weg",
}


@dataclass(frozen=True, slots=True)
class Entitaet:
    id: str
    wert: str | None = None
    name: str = ""
    geraet_id: str | None = None
    geraet: str | None = None
    raum: str | None = None
    eintrag_id: str | None = None
    plattform: str | None = None
    klasse: str | None = None
    einheit: str | None = None
    geaendert: datetime | None = None
    gemeldet: datetime | None = None
    deaktiviert: bool = False
    ausgenommen: bool = False
    vorhanden: bool = True
    verwaist: bool = False

    @property
    def domain(self) -> str:
        return self.id.partition(".")[0]

    @property
    def gruppe(self) -> str:
        return self.geraet_id or self.id


@dataclass(frozen=True, slots=True)
class Integration:
    id: str
    name: str
    zustand: str
    seit: datetime | None = None
    reauth: bool = False


@dataclass(slots=True)
class Schnappschuss:
    jetzt: datetime
    heute: date
    start: datetime
    entitaeten: dict[str, Entitaet]
    integrationen: dict[str, Integration] = field(default_factory=dict)
    bruecken: dict[str, str] = field(default_factory=dict)
    verweise: dict[str, frozenset[str]] = field(default_factory=dict)
    rueckwaerts: dict[str, set[str]] = field(default_factory=dict)
    verweise_vollstaendig: bool = True

    def indexieren(self) -> None:
        rueckwaerts = defaultdict(set)
        for quelle, ziele in self.verweise.items():
            for ziel in ziele:
                rueckwaerts[ziel].add(quelle)
        self.rueckwaerts = dict(rueckwaerts)


@dataclass(slots=True)
class Ergebnis:
    befunde: dict
    batterien: list
    historie: dict
    abstaende: dict
    letzte_meldung: dict


def _iso(zeit: datetime | None) -> str | None:
    return zeit.astimezone(UTC).isoformat() if zeit else None


def _befund(
    art: str,
    kennung: str,
    titel: str,
    text: str,
    tipp: str,
    entitaeten: set[str],
    *,
    folge: list[str],
    raum: str | None = None,
    seit: datetime | None = None,
    dringend: bool = False,
    quellen: list[str] | None = None,
    melder: set[str] | None = None,
    haupt: set[str] | None = None,
) -> dict:
    """Build a finding.

    One finding can cover a hub and everything behind it. `melder` names the
    detectors in it, so that a further one raises the alarm again. `haupt`
    names the entities whose return means that this very thing works again.
    """
    return {
        "id": f"{art}:{kennung}",
        "art": art,
        "dringend": dringend,
        "titel": titel,
        "text": text,
        "folge": folge,
        "raum": raum,
        "seit": _iso(seit),
        "tipp": tipp,
        "entitaeten": sorted(entitaeten),
        "_quellen": sorted(quellen or []),
        "_melder": sorted(melder or []),
        "_haupt": sorted(entitaeten if haupt is None else haupt),
    }


def _gestoert(integration: Integration, jetzt: datetime) -> bool:
    if integration.reauth:
        return True
    if integration.zustand in {"setup_error", "migration_error"}:
        return True
    return (
        integration.zustand == "setup_retry"
        and integration.seit is not None
        and jetzt - integration.seit >= timedelta(minutes=15)
    )


def _aussagekraeftig(mitglieder: list[Entitaet]) -> list[Entitaet]:
    """Ignore entities that stay available while a device is gone."""
    vorhanden = [e for e in mitglieder if e.vorhanden]
    return [
        e
        for e in vorhanden
        if e.domain not in {"device_tracker", "update", "button"}
    ]


def _oft_aus(mitglieder: list[Entitaet]) -> bool:
    """Television sets and receivers vanish whenever they are switched off."""
    return any(
        e.domain == "media_player"
        and e.klasse in {"tv", "receiver", "projector"}
        for e in mitglieder
    )


def _wurzel(
    gruppe: str,
    ausgefallen: set[str],
    bruecken: dict[str, str],
) -> str:
    besucht = {gruppe}
    wurzel = gruppe
    aktuell = gruppe

    while aktuell in bruecken:
        aktuell = bruecken[aktuell]
        if aktuell in besucht:
            return min(besucht & ausgefallen or {gruppe})
        besucht.add(aktuell)
        if aktuell in ausgefallen:
            wurzel = aktuell
    return wurzel


def _melder_weg(
    alle: list[Entitaet], ist_offen, ist_weg
) -> list[Entitaet]:
    """Find dead detectors on a device that still answers otherwise."""
    return [
        e
        for e in alle
        if ist_melder(e)
        and not ist_offen(e)
        and ist_weg(e)
        # A renamed detector leaves its old name behind on the same device.
        and not (
            e.verwaist
            and any(
                a.klasse == e.klasse
                and ist_melder(a)
                and a.vorhanden
                and a.wert not in {None, "unavailable", "unknown"}
                for a in alle
            )
        )
    ]


def _still(
    schnappschuss: Schnappschuss,
    e: Entitaet,
    werte: list,
    zuletzt: datetime | None,
) -> tuple[list, datetime | None, bool]:
    meldung = e.gemeldet
    if meldung is None:
        return werte, zuletzt, False

    meldung = min(meldung, schnappschuss.jetzt)
    meldung = max(meldung, schnappschuss.start)

    if zuletzt is not None and meldung > zuletzt:
        abstand = (meldung - zuletzt).total_seconds()
        if zuletzt > schnappschuss.start and (
            len(werte) < 20 or abstand <= max(21600, 8 * median(werte))
        ):
            werte = [*werte, abstand][-30:]

    zuletzt = max(meldung, zuletzt) if zuletzt else meldung
    dauer = (schnappschuss.jetzt - zuletzt).total_seconds()
    still = len(werte) >= 20 and dauer >= 21600 and dauer > 8 * median(werte)
    return werte, zuletzt, still


def pruefen(
    schnappschuss: Schnappschuss,
    einstellungen: dict,
    batteriehistorie: dict,
    bisherige_abstaende: dict,
    letzte_meldung: dict,
    bisherige_befunde: dict | None = None,
) -> Ergebnis:
    """Evaluate one snapshot without Home Assistant access.

    Known findings stay open across restarts, although Home Assistant then
    starts counting the outage from zero.
    """
    s = schnappschuss
    bekannt = bisherige_befunde or {}
    s.indexieren()
    befunde = {}
    gruppen = defaultdict(list)
    eintraege = defaultdict(list)
    abstaende = {}
    meldungen = {}

    def aufnehmen(befund: dict) -> None:
        befunde[befund["id"]] = befund

    for e in s.entitaeten.values():
        if e.deaktiviert or e.ausgenommen:
            continue
        gruppen[e.gruppe].append(e)
        if e.eintrag_id:
            eintraege[e.eintrag_id].append(e)

    gesperrt = set()
    abwartend = set()
    for integration in s.integrationen.values():
        if integration.zustand != "loaded" or integration.reauth:
            gesperrt.add(integration.id)
        if not _gestoert(integration, s.jetzt) and not (
            integration.zustand in {"setup_in_progress", "setup_retry"}
            and f"integration_gestoert:{integration.id}" in bekannt
        ):
            if integration.id in gesperrt:
                abwartend.add(integration.id)
            continue

        betroffen = eintraege.get(integration.id, [])
        ids = {e.id for e in betroffen}
        geraete = {e.geraet_id for e in betroffen if e.geraet_id}
        zahl = len(geraete)
        wort = "Gerät ist" if zahl == 1 else "Geräte sind"
        if integration.reauth:
            text = f"{integration.name} will neu angemeldet werden."
            tipp = "Öffne die Integration und melde dich erneut an."
        else:
            text = f"{integration.name} konnte nicht geladen werden."
            tipp = "Prüfe die Integration in den Einstellungen."

        if zahl:
            text += f" {zahl} {wort} betroffen."

        # While a login is overdue, devices often keep working for a while.
        stumm = {
            e.id for e in betroffen if e.wert in {None, "unavailable"}
        }
        folgen = ableiten(s, stumm)[0] if stumm else []
        quellen = ableiten(s, ids)[1] if ids else []
        melder = {e.id for e in betroffen if ist_melder(e)} & stumm
        aufnehmen(
            _befund(
                "integration_gestoert",
                integration.id,
                f"{integration.name} ist gestört",
                text,
                tipp,
                ids,
                folge=folgen,
                seit=integration.seit,
                dringend=bool(melder),
                quellen=quellen,
                melder=melder,
            )
        )

    dauer = timedelta(minutes=einstellungen["ausfall_minuten"])
    schon_weg = {
        kennung
        for b in bekannt.values()
        if b["art"] in {"geraet_weg", "integration_gestoert"}
        for kennung in (
            b["entitaeten"]
            if b["art"] == "geraet_weg"
            else b.get("_melder", ())
        )
    }
    schon_rest = {
        kennung
        for b in bekannt.values()
        if b["art"] == "geraet_rest"
        for kennung in b["entitaeten"]
    }

    def ist_weg(e: Entitaet, noetig: timedelta = dauer) -> bool:
        return (
            e.wert == "unavailable"
            and e.geaendert is not None
            and (
                e.id in schon_weg
                or (e.verwaist and e.id in schon_rest)
                or s.jetzt - e.geaendert >= noetig
            )
        )

    def ist_offen(e: Entitaet) -> bool:
        """Tell whether nothing can be said about it right now.

        An integration that is only just reconnecting has repaired nothing
        yet, so an outage that is already known goes on.
        """
        return e.eintrag_id in gesperrt and not (
            e.eintrag_id in abwartend and e.id in schon_weg
        )

    weg = {}
    ganz = set()
    for gruppe, alle in gruppen.items():
        mitglieder = _aussagekraeftig(alle)
        noetig = max(dauer, timedelta(days=7)) if _oft_aus(alle) else dauer
        if (
            mitglieder
            and not any(ist_offen(e) for e in mitglieder)
            and all(ist_weg(e, noetig) for e in mitglieder)
        ):
            if all(e.domain == "automation" for e in mitglieder):
                continue
            # A detector without any state is just as silent.
            weg[gruppe] = mitglieder + [
                e for e in alle if ist_kritisch(e) and not e.vorhanden
            ]
            ganz.add(gruppe)
        elif melder := _melder_weg(alle, ist_offen, ist_weg):
            weg[gruppe] = melder

    zusammen = defaultdict(list)
    for gruppe, mitglieder in weg.items():
        wurzel = _wurzel(gruppe, ganz, s.bruecken)
        zusammen[wurzel].extend(mitglieder)

    for gruppe, mitglieder in zusammen.items():
        haupt = weg[gruppe][0]
        ids = {e.id for e in mitglieder}
        kinder = len({e.gruppe for e in mitglieder}) - 1
        name = haupt.geraet or haupt.name or haupt.id
        text = f"{name} ist nicht erreichbar."
        if kinder:
            wort = "Gerät hängt" if kinder == 1 else "Geräte hängen"
            text += f" {kinder} weitere {wort} davon ab."
        titel = f"{name} ist ausgefallen"
        tipp = "Prüfe die Stromversorgung und die Verbindung."
        if gruppe not in ganz:
            titel = f"Melder von {name} ist ausgefallen"
            text = (
                f"{name} antwortet teilweise noch, der Melder darin aber "
                "nicht."
            )
            tipp = (
                "Prüfe den Melder. Nutzt du ihn gar nicht, schalte seine "
                "Entität in Home Assistant aus."
            )
        # Detectors, locks and alarms are never just a leftover, and neither
        # is a hub as long as something behind it is really gone.
        rest = all(e.verwaist for e in mitglieder) and not any(
            ist_kritisch(e) for e in mitglieder
        )
        if rest:
            titel = f"{name} gibt es nicht mehr"
            text = "Die Integration liefert dieses Gerät nicht mehr."
            tipp = (
                "Lösche es in Home Assistant, wenn du es nicht mehr nutzt."
            )
        folgen, quellen = ableiten(s, ids)
        aufnehmen(
            _befund(
                "geraet_rest" if rest else "geraet_weg",
                gruppe,
                titel,
                text,
                tipp,
                ids,
                folge=folgen,
                raum=haupt.raum,
                seit=max(e.geaendert for e in weg[gruppe] if e.geaendert),
                dringend=any(ist_melder(e) for e in mitglieder),
                quellen=quellen,
                melder={e.id for e in mitglieder if ist_melder(e)},
                haupt={e.id for e in weg[gruppe]},
            )
        )

    liste, niedrig, historie = batterien.auswerten(
        s,
        einstellungen,
        batteriehistorie,
    )
    for gruppe, batterien_niedrig in niedrig.items():
        mitglieder = gruppen[gruppe]
        if gruppe in ganz or any(e.eintrag_id in gesperrt for e in mitglieder):
            continue

        haupt = min(
            batterien_niedrig,
            key=lambda b: b["stand"] if b["stand"] is not None else 101,
        )
        name = haupt["name"]
        stand = haupt["stand"]
        text = (
            f"Die Batterie hat noch {stand:g} Prozent."
            if stand is not None
            else "Das Gerät meldet eine schwache Batterie."
        )
        tipp = "Wechsle die Batterie."
        if haupt["batterietyp"]:
            tipp = f'Wechsle die Batterie. Du brauchst {haupt["batterietyp"]}.'

        ids = {e.id for e in mitglieder}
        folgen, quellen = ableiten(s, ids, batterie=True)
        aufnehmen(
            _befund(
                "batterie",
                gruppe,
                f"Batterie von {name} ist schwach",
                text,
                tipp,
                ids,
                folge=folgen,
                raum=haupt["raum"],
                dringend=any(ist_melder(e) for e in mitglieder),
                quellen=quellen,
            )
        )

    # No reading is no new battery, so what was known stays.
    for alt in bekannt.values():
        gruppe = alt["id"].partition(":")[2]
        staende = [
            e for e in gruppen.get(gruppe, []) if e.klasse == "battery"
        ]
        if (
            alt["art"] == "batterie"
            and alt["id"] not in befunde
            and staende
            and all(
                e.wert in {None, "unavailable", "unknown"} for e in staende
            )
        ):
            aufnehmen(dict(alt))

    for e in s.entitaeten.values():
        if (
            e.domain != "sensor"
            or e.klasse not in MESSKLASSEN
            or e.deaktiviert
            or e.ausgenommen
        ):
            continue

        werte = bisherige_abstaende.get(e.id, [])
        if (
            e.wert in {None, "unknown", "unavailable"}
            or e.eintrag_id in gesperrt
        ):
            abstaende[e.id] = werte
            alt = bekannt.get(f"sensor_still:{e.id}")
            if (
                alt
                and einstellungen["still_an"]
                and not (e.wert == "unavailable" and e.gruppe in weg)
            ):
                aufnehmen(dict(alt))
            continue

        werte, zuletzt, still = _still(
            s,
            e,
            werte,
            letzte_meldung.get(e.id),
        )
        abstaende[e.id] = werte
        if zuletzt:
            meldungen[e.id] = zuletzt

        if not einstellungen["still_an"]:
            continue

        if not still:
            # Nothing new since the restart: keep what was already known.
            alt = bekannt.get(f"sensor_still:{e.id}")
            if alt and (zuletzt is None or zuletzt <= s.start):
                aufnehmen(dict(alt))
            continue

        folgen, quellen = ableiten(s, {e.id})
        aufnehmen(
            _befund(
                "sensor_still",
                e.id,
                f"{e.name} meldet sich nicht mehr",
                "Der letzte Messwert ist ungewöhnlich alt.",
                "Prüfe die Verbindung und die Stromversorgung des Sensors.",
                {e.id},
                folge=folgen,
                raum=e.raum,
                seit=zuletzt,
                quellen=quellen,
            )
        )

    for quelle in s.entitaeten.values():
        if (
            quelle.domain not in {"automation", "script", "scene"}
            or quelle.deaktiviert
            or quelle.ausgenommen
            or quelle.eintrag_id in gesperrt
            or (quelle.domain == "automation" and quelle.wert == "off")
        ):
            continue

        ziele = s.verweise.get(quelle.id, frozenset())
        fehler = {
            ziel
            for ziel in ziele
            if (ziel not in s.entitaeten or s.entitaeten[ziel].deaktiviert)
            and "." in ziel
            # Scenes are often created on the fly by scene.create.
            and not ziel.startswith("scene.")
        }
        ungueltig = (
            quelle.domain == "automation" and quelle.wert == "unavailable"
        )
        if not fehler and not ungueltig:
            continue

        dringend = quelle.domain == "automation" and any(
            ist_melder(s.entitaeten[ziel])
            for ziel in ziele
            if ziel in s.entitaeten
        )
        rest = ungueltig and quelle.verwaist and not dringend
        art = BEZEICHNUNG[quelle.domain]
        titel = f"{art} „{quelle.name}“ ist kaputt"
        tipp = "Trag das richtige Gerät ein oder lösche den Teil."
        if ungueltig:
            text = "Home Assistant kann sie so nicht ausführen."
            folgen = ["Sie läuft gerade gar nicht."]
            if quelle.verwaist:
                titel = f"Automation „{quelle.name}“ fehlt"
                text = (
                    "Home Assistant findet sie nicht mehr. Meist ist sie "
                    "längst gelöscht und nur der Name ist übrig."
                )
                tipp = (
                    "Brauchst du sie nicht mehr, lösch den Eintrag unter "
                    "„Einstellungen“, „Automatisierungen & Szenen“."
                )
        else:
            namen = ", ".join(sorted(fehler)[:5])
            if len(fehler) > 5:
                namen += f" und {len(fehler) - 5} weitere"
            text = (
                "Hier ist etwas eingetragen, das es in Home Assistant nicht "
                f"mehr gibt oder das ausgeschaltet ist: {namen}."
            )
            folgen = ["Dieser Teil passiert nicht mehr."]
        if dringend:
            folgen.append("Eine Warnung vor Rauch, Gas oder Wasser kann ausbleiben.")

        aufnehmen(
            _befund(
                "automation_rest" if rest else "automation_kaputt",
                quelle.id,
                titel,
                text,
                tipp,
                {quelle.id, *fehler},
                folge=folgen,
                raum=quelle.raum,
                seit=quelle.geaendert if ungueltig else None,
                dringend=dringend,
                quellen=list(ziele),
            )
        )

    return Ergebnis(befunde, liste, historie, abstaende, meldungen)


def _neue_melder(alt: dict | None, neu: dict) -> bool:
    """Tell whether a detector joined a finding that already existed."""
    if alt is None:
        return False
    bekannt = alt.get("_melder", alt.get("entitaeten", ()))
    return not set(neu.get("_melder", ())) <= set(bekannt)


def abgleichen(
    daten: dict,
    aktuell: dict,
    jetzt: datetime,
    heute: date,
) -> dict:
    """Reconcile active findings and bounded history."""
    vorher = daten["befunde"]
    verlauf = list(daten["verlauf"])
    absicht = {}
    neu = {}

    for kennung, befund in aktuell.items():
        befund = dict(befund)
        art, _, ziel = kennung.partition(":")
        frueher = kennung
        if kennung not in vorher and art in VORGAENGER:
            frueher = f"{VORGAENGER[art]}:{ziel}"
        alt = vorher.get(frueher)
        if alt and alt.get("seit") is not None:
            befund["seit"] = alt["seit"]
        if befund["seit"] is None:
            befund["seit"] = _iso(jetzt)

        # Whoever hid a silent hub has not agreed to miss a smoke detector.
        neue_gefahr = befund["dringend"] and (
            alt is None or not alt["dringend"] or _neue_melder(alt, befund)
        )
        if frueher in daten["absicht"] and not neue_gefahr:
            bis = daten["absicht"][frueher]
            if bis is None or date.fromisoformat(bis) >= heute:
                if befund["dringend"]:
                    maximal = heute + timedelta(days=7)
                    if bis is None or date.fromisoformat(bis) > maximal:
                        bis = maximal.isoformat()
                absicht[kennung] = bis
        neu[kennung] = befund

    # Regrouping behind a hub is no new event for a detector already reported.
    gemeldet = set(daten["gemeldet"]) & vorher.keys()
    gemeldete_melder = {
        melder
        for kennung in gemeldet
        if vorher[kennung]["art"] in AUSFAELLE
        for melder in vorher[kennung].get(
            "_melder", vorher[kennung]["entitaeten"]
        )
    }

    weiter_weg = {
        entitaet
        for befund in neu.values()
        if befund["art"] in AUSFAELLE
        for entitaet in befund["entitaeten"]
    }
    for kennung, befund in vorher.items():
        # Leftovers were never broken, so they cannot be repaired either.
        if kennung in neu or befund["art"] in RESTE:
            continue
        # The same outage under another name has not been repaired.
        if befund["art"] in {"geraet_weg", "sensor_still"} and weiter_weg.intersection(
            befund.get("_haupt", befund["entitaeten"])
        ):
            continue
        if (
            befund["art"] == "automation_kaputt"
            and f"automation_rest:{kennung.partition(':')[2]}" in neu
        ):
            continue
        verlauf.append(
            {
                **befund,
                "status": "erledigt",
                "erledigt_am": _iso(jetzt),
            }
        )

    grenze = jetzt - timedelta(days=90)
    verlauf = [
        befund
        for befund in verlauf
        if datetime.fromisoformat(befund["erledigt_am"]) >= grenze
        and befund["art"] not in RESTE
    ]
    verlauf.sort(key=lambda befund: befund["erledigt_am"])

    return {
        **daten,
        "befunde": neu,
        "verlauf": verlauf[-200:],
        "absicht": absicht,
        "gemeldet": sorted(
            kennung
            for kennung, befund in neu.items()
            if befund["dringend"]
            and (
                (
                    kennung in gemeldet
                    and not _neue_melder(vorher[kennung], befund)
                )
                or (
                    befund["art"] in AUSFAELLE
                    and befund.get("_melder")
                    and gemeldete_melder.issuperset(befund["_melder"])
                )
            )
        ),
    }

"""What our own phone should hear about, and in which words.

Three things are news: an official warning for the area that is new or got worse, a rain rule that went up,
and a source that we no longer hear from. All of it is judged from what the recorder has written, so it does
not matter which of its runs wrote it.

A message tells facts, and each fact is told once. When a signal goes off or a source comes back we send
nothing, because that would read as good news.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from . import live
from .model import Basin, Level, shown
from .phone import Message, Sound
from .replay import reason
from .rules import DAY, BasinState
from .sources import meteoalarm, openmeteo
from .sources.openhi import MINUTE
from .store import Store

# How long something may be gone and still be the same thing when it comes back. Our choice.
SAME = {"rule": 60 * MINUTE, "official": 60 * MINUTE, "blind": 120 * MINUTE}
# The recorder leaves a trace every half hour at most. After a longer gap, this computer had been asleep.
ASLEEP = 40 * MINUTE
# Three looks in a row that did not work. A minute less, because no run starts exactly on time.
STATION_LOST, SOURCE_LOST = 44 * MINUTE, 89 * MINUTE

WET = {meteoalarm.KINDS[n] for n in (3, 10, 12, 13)}


@dataclass(frozen=True)
class Fact:
    """One thing that a message tells."""

    about: str  # "rule", "official:βροχή" or "blind:openhi-rema"
    height: int  # how bad
    start: datetime
    until: datetime

    @property
    def same(self) -> timedelta:
        return SAME[self.about.partition(":")[0]]


@dataclass(frozen=True)
class News:
    message: Message
    facts: list[Fact]


@dataclass(frozen=True)
class Lost:
    """A source that we no longer hear from."""

    source: str
    name: str
    words: str
    is_station: bool = False


@dataclass(frozen=True)
class Picture:
    """What we know at one moment, and what we do not."""

    at: datetime
    basin: Basin
    rule: BasinState | None  # None: no station has answered since this computer woke up
    looked: dict[str, datetime]  # the last look that worked, for every station that had one
    warnings: list[meteoalarm.Warning]
    received: datetime | None  # when these warnings reached us
    lost: list[Lost]


def awake_since(store: Store, now: datetime) -> datetime:
    """Since when the recorder has been running without a break. A day back is as far as it matters."""
    since = now
    for at in store.attempted(now - DAY, now):
        if since - at > ASLEEP:
            break
        since = at
    return since


def look(store: Store, basin: Basin, now: datetime) -> Picture:
    """Put together what the recorder had written by `now`. One part that breaks never hides the others."""
    awake = awake_since(store, now)
    lost: list[Lost] = []

    def unheard(source: str, limit: timedelta) -> str:
        """Since when no look has worked, once that is worth saying. After sleep there is time for new looks first."""
        last = store.last_success(source)
        if now - max(awake, last or awake) < limit:
            return ""
        return f"καμία λήψη από {shown(last)}" if last else "δεν έχει πετύχει καμία λήψη"

    feed = store.latest(meteoalarm.NAME)
    warnings: list[meteoalarm.Warning] = []
    words = unheard(meteoalarm.NAME, SOURCE_LOST)
    try:
        if feed:
            warnings = meteoalarm.current(meteoalarm.parse(feed[1], basin.warning_area), now)
    except Exception as error:  # noqa: BLE001
        words = f"η τελευταία λήψη δεν διαβάζεται ({_kind(error)})"
    if words:
        lost.append(Lost(meteoalarm.NAME, "ΕΜΥ", f"{words}. Νέα προειδοποίηση δεν θα τη δούμε, κοίτα το emy.gr"))
    if words := unheard(openmeteo.NAME, SOURCE_LOST):
        lost.append(Lost(openmeteo.NAME, "σενάρια βροχής", f"{words}. Ο κανόνας δεν τα χρησιμοποιεί"))

    rule = None
    gauges = live.stations(basin).gauges
    looked = {i: at for i, g in gauges.items() if (at := store.last_success(live.source(g)))}
    try:
        have = live.rain(store, basin, now)
        state = live.state(basin, have, now)
        if now - awake >= STATION_LOST or any(at >= awake for at in looked.values()):
            rule = state
        # A station is quiet when it was already late at the moment we asked, not when it is us who did not ask.
        asked = {looked[s.gauge.id] for s in state.gauges if s.silent and s.gauge.id in looked}
        quiet = {(g.id, at) for at in asked if at >= awake for g in live.state(basin, have, at).blind}
        for s in state.gauges:
            i, source = s.gauge.id, live.source(s.gauge)
            words = unheard(source, STATION_LOST)
            if not words and (i, looked.get(i)) in quiet:
                last = max(have[i], default=None)
                words = f"καμία νέα μέτρηση από {shown(last)}" if last else "καμία μέτρηση εδώ και πάνω από μία μέρα"
            if words:
                danger = ". Σώπασε ενώ έβρεχε δυνατά, και αυτό είναι σήμα κινδύνου" if s.silent_in_rain else ""
                lost.append(Lost(source, f"σταθμός {s.gauge.name}", words + danger, is_station=True))
    except Exception as error:  # noqa: BLE001
        lost.append(Lost("rule", "ο κανόνας", f"δεν τρέχει, οπότε δεν θα βγάλει σήμα ({_kind(error)})"))
    return Picture(now, basin, rule, looked, warnings, feed[0] if feed else None, lost)


def holding(p: Picture) -> list[Fact]:
    """What is true now, without an end that we know. For as long as it lasts, it stays told."""
    level = p.rule.level if p.rule else Level.NO_VIEW
    return [*(Fact("rule", h, p.at, p.at) for h in range(Level.WATCH, level + 1)), *(_blind(p, x.source) for x in p.lost)]


def _blind(p: Picture, source: str) -> Fact:
    return Fact(f"blind:{source}", 1, p.at, p.at)


def covers(told: Iterable[Fact], new: Fact) -> bool:
    """Whether earlier messages told all of it: at least as bad, and for the same hours, give or take `same`."""
    reached = new.start
    for f in sorted(told, key=lambda f: f.start):
        if f.about == new.about and f.height >= new.height and f.start - f.same <= reached <= f.until + f.same:
            reached = f.until + f.same
            if reached >= new.until:
                return True
    return False


def rule_news(p: Picture, told: list[Fact]) -> News | None:
    signals = [f for f in holding(p) if f.about == "rule"]
    new = [f for f in signals if not covers(told, f)]
    if p.rule is None or not new:
        return None
    level = p.rule.level
    signs = [s for s in p.rule.gauges if s.level >= Level.WATCH]
    lines = [f"Σταθμός {reason(s)}." for s in signs]
    read, looked = max(s.last_end for s in signs if s.last_end), max(p.looked[s.gauge.id] for s in signs)
    lines.append(f"Μετρήσεις ως {shown(read)}, λήψη {shown(looked)}.")
    if len(new) < len(signals):
        lines.append(f"Πριν ήταν {Level(new[0].height - 1).label}.")
    if earlier := [f.until for f in told if f.about == "rule" and f.height >= level]:
        lines.append(f"Είχε ανάψει και νωρίτερα, ως {shown(max(earlier))} που κοιτάξαμε.")
    if dark := [s.gauge.name for s in p.rule.gauges if s.silent and not s.silent_in_rain]:  # reason() tells the others
        lines.append(f"Χωρίς εικόνα: {_and(dark)}.")
    top = [s.gauge.name for s in signs if s.level == level]
    message = Message(
        f"{level.label}: {p.basin.name}, {'σταθμός' if len(top) == 1 else 'σταθμοί'} {_and(top)}",
        _text(
            lines,
            "Ο κανόνας είναι σε δοκιμή. Δεν ξέρουμε πόσο συχνά πετυχαίνει, και βγάζει και άδικα σήματα.",
            "Όταν σβήσει, δεν στέλνουμε μήνυμα.",
            "Πηγή: σταθμοί του Αστεροσκοπείου, openhi.net (CC BY-SA 4.0).",
        ),
        Sound.LOUD if level == Level.HIGH else Sound.NORMAL,
    )
    return News(message, [*new, *(_blind(p, live.source(g)) for g in p.rule.blind)])


def official_news(p: Picture, told: list[Fact]) -> News | None:
    new: list[meteoalarm.Warning] = []
    facts: list[Fact] = []
    lines: list[str] = []
    for w in sorted(p.warnings, key=lambda w: (-_ring(w), -w.level, w.onset)):
        fact = Fact(f"official:{w.kind}", w.level, max(w.onset, p.at), w.expires)
        if covers([*told, *facts], fact):
            continue
        before = [f.height for f in told if f.about == fact.about and f.start < w.expires and f.until > w.onset]
        change = ""
        if before:
            change = f" Ήταν {meteoalarm.COLOURS[max(before)]}." if max(before) < w.level else " Άλλαξαν οι ώρες."
        new.append(w)
        facts.append(fact)
        lines.append(_hours(w) + change)
    if not new or p.received is None:
        return None
    more = {1: "", 2: " και άλλη μία"}.get(len(new), f" και άλλες {len(new) - 1}")
    message = Message(
        f"ΕΜΥ {new[0].area}: {new[0].colour}, {new[0].kind}{more}",
        _text(lines, "Αφορά όλη την περιοχή, όχι ένα ρέμα.", f"Πηγή: ΕΜΥ μέσω MeteoAlarm, λήψη {shown(p.received)}."),
        max(_ring(w) for w in new),
    )
    return News(message, facts)


def _hours(w: meteoalarm.Warning) -> str:
    return f"{w.colour.capitalize()}, {w.kind}: {shown(w.onset)} ως {shown(w.expires)}."


def _ring(w: meteoalarm.Warning) -> Sound:
    """Rain counts one step more than wind or heat."""
    return Sound(min(w.level, 3) - (1 if w.kind in WET else 2))


def lost_news(p: Picture, told: list[Fact]) -> News | None:
    new = [x for x in p.lost if not covers(told, _blind(p, x.source))]
    if not new:
        return None
    names, rest = [x.name for x in new], []
    if any(x.is_station for x in new):
        gone = {x.source: x for x in p.lost if x.is_station}
        seeing = [g.name for g in live.stations(p.basin).gauges.values() if live.source(g) not in gone]
        if seeing:
            rest = [f"Ο κανόνας βλέπει μόνο: {_and(seeing)}."]
        else:  # the last one went too, so all of them are named again
            others = [x for x in new if not x.is_station]
            new, names = [*gone.values(), *others], ["όλοι οι σταθμοί", *(x.name for x in others)]
            rest = ["Δεν ξέρουμε αν βρέχει, και ο κανόνας δεν μπορεί να βγάλει σήμα."]
    message = Message(
        f"Χωρίς εικόνα: {_and(names)}",
        _text(
            [*(f"{x.name[0].upper()}{x.name[1:]}: {x.words}." for x in new), *rest],
            "Όταν ξαναρχίσει, δεν στέλνουμε μήνυμα.",
            f"Πηγή: ο δικός μας καταγραφέας, {shown(p.at)}.",
        ),
        _worry(p),
    )
    return News(message, [_blind(p, x.source) for x in new])


# In this order, because what one message tells the next one leaves out.
PARTS = (rule_news, official_news, lost_news)


def silence(p: Picture) -> Message:
    """What the channel says by itself, when it has not heard from this computer for a while."""
    lines = [
        f"Τελευταίο σημάδι {shown(p.at)}. Μπορεί να κοιμάται, να έκλεισε, να έχασε το δίκτυο ή να μην μπορεί να στείλει.",
        "Ώσπου να ξαναρχίσει, δεν ξέρουμε αν βρέχει ή αν βγήκε προειδοποίηση, και δεν θα έρθει άλλο μήνυμα.",
    ]
    if p.rule and p.rule.level >= Level.WATCH:
        lines.append(f"Ο κανόνας έλεγε {p.rule.level.label}.")
    if p.warnings:
        lines += ["Η ΕΜΥ είχε βγάλει:", *map(_hours, p.warnings)]
    return Message("Χωρίς εικόνα: σώπασε ο υπολογιστής", _text(lines, "Πηγή: ο δικός μας καταγραφέας."), _worry(p))


def trial(now: datetime) -> Message:
    """To see that the phone gets our messages, as loud as the worst of them. Nobody may take it for news, bad or good."""
    lines = [
        "Το έστειλες εσύ, για να δεις αν φτάνει και αν ακούγεται. Τόσο δυνατά θα χτυπά και το πιο σοβαρό μήνυμα.",
        "Δεν λέει τίποτα για τον καιρό ή το ρέμα.",
    ]
    return Message("ΔΟΚΙΜΗ, δεν είναι προειδοποίηση", _text(lines, f"Πηγή: ο δικός μας υπολογιστής, {shown(now)}."), Sound.LOUD)


def _worry(p: Picture) -> Sound:
    """A loss of view rings only next to a signal or an official warning for rain. This computer sleeps every night."""
    signal = p.rule is not None and p.rule.level >= Level.WATCH
    return Sound.NORMAL if signal or any(w.kind in WET for w in p.warnings) else Sound.NONE


def _text(lines: list[str], *tail: str) -> str:
    return "\n".join([*lines, "", *tail, "Ανεπίσημο, ισχύουν ΕΜΥ και 112."])


def _and(names: list[str]) -> str:
    return " και ".join(filter(None, (", ".join(names[:-1]), names[-1])))


def _kind(error: Exception) -> str:
    """Only its name. What an error says can hold a path with somebody's name in it, and this leaves the computer."""
    return type(error).__name__

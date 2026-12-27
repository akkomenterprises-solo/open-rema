"""What goes to our own phone, from made-up sources to a made-up phone. Nothing here leaves this computer."""
import json
import re
import threading
import time
from datetime import datetime

import pytest

from rema import alerts, live, outbox, phone
from rema.__main__ import collect_once, main
from rema.model import ATHENS, Basin
from rema.phone import Message, Sound
from rema.sources import meteoalarm, openhi
from rema.store import Store
from tests.conftest import T0
from tests.test_live import CONFIG, FIRST, STEADY, STEP, Stations, fall, pc  # noqa: F401
from tests.test_openhi_live import HOUR, MINUTE, QUARTER
from tests.test_sources import alert

DAY = 24 * HOUR


class Phone:
    """It shows every key once, as a channel has to. It also reads what it gets."""

    def __init__(self) -> None:
        self.got: dict[str, Message] = {}
        self.tries: list[str] = []
        self.wrong: Exception | None = None  # nothing arrives
        self.answers = True  # False: it arrives, and we never learn that it did
        self.left: tuple[Message, datetime] | None = None

    def send(self, key: str, message: Message) -> None:
        self.tries.append(message.title)
        if self.wrong:
            raise self.wrong
        self.read(message)
        self.got.setdefault(key, message)
        if not self.answers:
            raise TimeoutError("καμία απάντηση")

    def postpone(self, key: str, message: Message, until: datetime) -> None:
        if self.wrong:
            raise self.wrong
        self.read(message)
        self.left = message, until

    @staticmethod
    def read(message: Message) -> None:
        whole = f"{message.title}\n{message.text}"
        good_news = ("ασφαλ", "όλα καλά", "δεν βλέπ", "δεν βρέχει")  # "we see no rain" reads as if there were none
        assert not any(words in whole.lower() for words in (*good_news, "none"))
        assert not re.search("meteo.gr|κούνδουρα|Βλυχάδα|Βίλια|Ελευσίνα", whole)  # we may not pass on what they measure
        assert "\nΠηγή: " in whole and whole.endswith("\nΑνεπίσημο, ισχύουν ΕΜΥ και 112.")
        assert re.search(r"\d\d/\d\d \d\d:\d\d", message.text)
        assert len(message.title) <= 80 and len(message.text) <= 1000


class Recorder:
    """Our two Windows tasks on their timetable."""

    def __init__(self, basin: Basin, store: Store | None = None, **rain: openhi.Series) -> None:
        self.basin, self.phone = basin, Phone()
        self.here = Stations(basin, store, dry_until=T0 + DAY, **rain)
        self.store = self.here.store
        self.warnings: list[dict] = []
        self.offline: set[str] = set()  # "meteoalarm" or "open-meteo"

    def answer(self, url: str) -> bytes:
        if any(name in url for name in self.offline):
            raise OSError("χωρίς δίκτυο")
        return b'{"hourly": {}}' if "open-meteo" in url else json.dumps({"warnings": self.warnings}).encode()

    def look(self, now: datetime) -> None:
        if now.minute % 30:
            self.here.look(now)
        else:
            collect_once(self.store, self.basin, now, self.answer)

    def tell(self, now: datetime) -> list[str]:
        """The titles of what is new on the phone."""
        before = len(self.phone.got)
        outbox.step(self.store, self.basin, now, self.phone)
        return [m.title for m in list(self.phone.got.values())[before:]]

    def run(self, start: datetime, end: datetime) -> list[str]:
        """From `start` up to `end`, as "14:18 title"."""
        seen = []
        for i in range((end - start) // MINUTE):
            now = start + i * MINUTE
            if now.minute in (0, 3, 18, 30, 33, 48):
                self.look(now)
                seen += [f"{now.astimezone(ATHENS):%H:%M} {title}" for title in self.tell(now)]
        return seen

    def texts(self) -> list[str]:
        return [m.text for m in self.phone.got.values()]


def storm(amounts: list[float], minutes: int = 15) -> openhi.Series:
    """Dry up to T0, then these amounts, then dry for the rest of the day."""
    n = 24 * 60 // minutes
    return fall([*amounts, *[0.0] * (n - len(amounts))], minutes, until=T0 + DAY)


def warning(ident: str, start: float, end: float, level: int = 2, kind: int = 10) -> dict:
    """An official warning, from so many hours after T0 to so many."""
    raw = alert(ident)
    for info in raw["alert"]["info"]:
        info["onset"], info["expires"] = ((T0 + h * HOUR).isoformat() for h in (start, end))
        info["parameter"] = [
            {"value": f"{kind}; X", "valueName": "awareness_type"},
            {"value": f"{level}; X; Y", "valueName": "awareness_level"},
        ]
    return raw


# When the rule goes up


def test_every_step_up_of_the_rule_is_told_once(basin):
    here = Recorder(basin, rema=storm([5.0] * 9))
    assert here.run(T0, T0 + 6 * HOUR) == ["15:18 ΠΡΟΣΟΧΗ: Μάνδρα, σταθμός Ρέμα", "16:33 ΥΨΗΛΟ: Μάνδρα, σταθμός Ρέμα"]
    assert [m.sound for m in here.phone.got.values()] == [Sound.NORMAL, Sound.LOUD]
    assert here.texts()[1] == (
        "Σταθμός Ρέμα: 45 mm σε 3 ώρες, που μπορεί να γεμίσουν το ρέμα αν το έδαφος είναι βρεγμένο.\n"
        "Μετρήσεις ως 01/01 16:15, λήψη 01/01 16:33.\n"
        "Πριν ήταν ΠΡΟΣΟΧΗ.\n"
        "\n"
        "Ο κανόνας είναι σε δοκιμή. Δεν ξέρουμε πόσο συχνά πετυχαίνει, και βγάζει και άδικα σήματα.\n"
        "Όταν σβήσει, δεν στέλνουμε μήνυμα.\n"
        "Πηγή: σταθμοί του Αστεροσκοπείου, openhi.net (CC BY-SA 4.0).\n"
        "Ανεπίσημο, ισχύουν ΕΜΥ και 112."
    )


def test_a_rule_that_goes_straight_to_high_gives_one_message(basin):
    here = Recorder(basin, rema=storm([4.0] * 12), ektropi=storm([4.0] * 12))
    assert here.run(T0, T0 + 4 * HOUR) == ["17:18 ΥΨΗΛΟ: Μάνδρα, σταθμοί Ρέμα και Εκτροπή"]


def test_a_signal_that_comes_back_within_the_hour_is_the_same_one(basin):
    burst, again = [5.0] * 4, [5.0]
    here = Recorder(basin, rema=storm([*burst, *[0.0] * 12, *again]))  # off for 45 minutes
    assert here.run(T0, T0 + 6 * HOUR) == ["15:18 ΠΡΟΣΟΧΗ: Μάνδρα, σταθμός Ρέμα"]


def test_a_signal_that_comes_back_later_is_told_again_and_says_that_it_had_been_on(basin):
    burst, again = [5.0] * 4, [5.0]
    here = Recorder(basin, rema=storm([*burst, *[0.0] * 18, *again]))
    assert here.run(T0, T0 + 7 * HOUR) == ["15:18 ΠΡΟΣΟΧΗ: Μάνδρα, σταθμός Ρέμα", "20:03 ΠΡΟΣΟΧΗ: Μάνδρα, σταθμός Ρέμα"]
    assert "Είχε ανάψει και νωρίτερα, ως 01/01 17:48 που κοιτάξαμε.\n" in here.texts()[1]


def test_falling_from_high_to_watch_is_no_news_and_rising_again_is(basin):
    here = Recorder(basin, rema=storm([*[5.0] * 9, *[0.0] * 11, 5.0, *[0.0] * 8, *[10.0] * 4]))
    titles = here.run(T0, T0 + 9 * HOUR)
    assert [t[:13] for t in titles] == ["15:18 ΠΡΟΣΟΧΗ", "16:33 ΥΨΗΛΟ: ", "22:03 ΥΨΗΛΟ: "]
    assert "Πριν ήταν ΠΡΟΣΟΧΗ.\nΕίχε ανάψει και νωρίτερα, ως 01/01 19:03 που κοιτάξαμε.\n" in here.texts()[2]


@pytest.mark.parametrize("gauge, name, mm", [("rema", "Ρέμα", 12), ("komvos", "Κόμβος", 4)])
def test_silence_in_strong_rain_is_told_as_a_signal_and_not_twice(basin, gauge, name, mm):
    minutes = STEP[gauge]
    here = Recorder(basin, **{gauge: fall([0.4 * minutes] * 2, minutes)})  # 4 mm in ten minutes, and then nothing more
    titles = here.run(T0, T0 + 7 * HOUR)
    assert len(titles) == 1 and titles[0].endswith(f"ΠΡΟΣΟΧΗ: Μάνδρα, σταθμός {name}")
    assert f"Σταθμός {name}: σιωπή από τις 14:00, ενώ έβρεχε δυνατά ({mm} mm ως τότε).\n" in here.texts()[0]


def test_a_station_that_goes_silent_while_the_signal_is_on_is_still_a_danger_sign(basin):
    here = Recorder(basin, ektropi=storm([5.0] * 40), rema=fall([6.0, 6.0], until=T0 + 2 * HOUR))
    titles = here.run(T0, T0 + 4 * HOUR)
    assert titles[0] == "15:18 ΠΡΟΣΟΧΗ: Μάνδρα, σταθμός Εκτροπή" and titles[2] == "17:03 Χωρίς εικόνα: σταθμός Ρέμα"
    lost = here.texts()[2]
    assert lost.startswith("Σταθμός Ρέμα: καμία νέα μέτρηση από 01/01 16:00. Σώπασε ενώ έβρεχε δυνατά, και αυτό είναι σήμα κινδύνου.\n")
    assert list(here.phone.got.values())[2].sound == Sound.NORMAL


# Official warnings


def test_an_official_warning_is_told_once_however_often_it_is_published(basin):
    here = Recorder(basin)
    here.warnings = [warning("a", 1, 9), warning("w", 1, 9, kind=1)]
    assert here.run(T0, T0 + 2 * HOUR) == ["14:00 ΕΜΥ Αττική: κίτρινη, βροχή και άλλη μία"]
    here.warnings = [warning("b", 1, 9), warning("x", 2, 9, kind=1)]  # the same under new names
    assert here.run(T0 + 2 * HOUR, T0 + 4 * HOUR) == []
    assert here.texts() == [
        "Κίτρινη, βροχή: 01/01 15:00 ως 01/01 23:00.\n"
        "Κίτρινη, άνεμος: 01/01 15:00 ως 01/01 23:00.\n"
        "\n"
        "Αφορά όλη την περιοχή, όχι ένα ρέμα.\n"
        "Πηγή: ΕΜΥ μέσω MeteoAlarm, λήψη 01/01 14:00.\n"
        "Ανεπίσημο, ισχύουν ΕΜΥ και 112."
    ]


def test_a_warning_that_gets_worse_or_longer_is_news_and_one_that_gets_better_is_not(basin):
    here = Recorder(basin)
    seen = []
    for i, w in enumerate(
        [
            warning("a", 0, 9),
            warning("b", 0, 9, level=3),
            warning("c", 0, 9),  # back to yellow
            warning("d", 0, 9, level=3),  # we never said that it had been lowered
            warning("e", 0, 9.8, level=3),  # less than an hour more
            warning("f", 0, 10.5, level=3),  # but it adds up
            warning("g", 0, 10.5, level=4),
        ]
    ):
        here.warnings = [w]
        seen += here.run(T0 + i * HOUR, T0 + (i + 1) * HOUR)
    here.warnings = []
    assert here.run(T0 + 7 * HOUR, T0 + 8 * HOUR) == []
    assert seen == [
        "14:00 ΕΜΥ Αττική: κίτρινη, βροχή",
        "15:00 ΕΜΥ Αττική: πορτοκαλί, βροχή",
        "19:00 ΕΜΥ Αττική: πορτοκαλί, βροχή",
        "20:00 ΕΜΥ Αττική: κόκκινη, βροχή",
    ]
    ends = [text.splitlines()[0].partition(" ως ")[2] for text in here.texts()]
    assert ends == ["01/01 23:00.", "01/01 23:00. Ήταν κίτρινη.", "02/01 00:30. Άλλαξαν οι ώρες.", "02/01 00:30. Ήταν πορτοκαλί."]


def test_two_warnings_in_a_row_told_apart_cover_one_that_joins_them(basin):
    here = Recorder(basin)
    here.warnings = [warning("a", 0, 5), warning("b", 5, 9)]
    assert here.run(T0, T0 + HOUR) == ["14:00 ΕΜΥ Αττική: κίτρινη, βροχή και άλλη μία"]
    here.warnings = [warning("c", 0, 9), warning("d", 11, 20)]  # and the one for the next morning is new
    assert here.run(T0 + HOUR, T0 + 2 * HOUR) == ["15:00 ΕΜΥ Αττική: κίτρινη, βροχή"]
    assert here.texts()[1].startswith("Κίτρινη, βροχή: 02/01 01:00 ως 02/01 10:00.\n")


@pytest.mark.parametrize(
    "kind, level, sound",
    [(10, 2, Sound.NORMAL), (3, 3, Sound.LOUD), (12, 4, Sound.LOUD), (1, 2, Sound.NONE), (5, 3, Sound.NORMAL), (2, 4, Sound.NORMAL)],
)
def test_rain_is_louder_than_wind_or_heat(basin, kind, level, sound):
    here = Recorder(basin)
    here.warnings = [warning("a", 0, 9, level, kind)]
    here.run(T0, T0 + MINUTE)
    assert [m.sound for m in here.phone.got.values()] == [sound]


def test_a_kind_without_a_name_of_ours_is_told_in_the_words_of_the_feed(basin):
    here = Recorder(basin)
    here.warnings = [warning("a", 0, 9, kind=77)]
    assert here.run(T0, T0 + MINUTE) == ["14:00 ΕΜΥ Αττική: κίτρινη, τύπος 77; X"]


# What another run wrote


def test_it_does_not_matter_which_run_brought_the_news(basin):
    here = Recorder(basin, rema=fall([4.0] * 12))
    here.warnings = [warning("a", 0, 9)]
    here.look(T0)
    here.look(T0 + 18 * MINUTE)  # both were killed before they could tell
    assert here.tell(T0 + 19 * MINUTE) == ["ΥΨΗΛΟ: Μάνδρα, σταθμός Ρέμα", "ΕΜΥ Αττική: κίτρινη, βροχή"]
    assert here.tell(T0 + 20 * MINUTE) == []


# What we no longer hear from


def test_a_station_that_stops_is_told_once(basin):
    here = Recorder(basin, rema=fall([]))
    assert here.run(T0, T0 + 5 * HOUR) == ["15:03 Χωρίς εικόνα: σταθμός Ρέμα"]
    assert here.texts() == [
        "Σταθμός Ρέμα: καμία νέα μέτρηση από 01/01 14:00.\n"
        "Ο κανόνας βλέπει μόνο: Εκτροπή και Κόμβος.\n"
        "\n"
        "Όταν ξαναρχίσει, δεν στέλνουμε μήνυμα.\n"
        "Πηγή: ο δικός μας καταγραφέας, 01/01 15:03.\n"
        "Ανεπίσημο, ισχύουν ΕΜΥ και 112."
    ]
    assert list(here.phone.got.values())[0].sound == Sound.NONE


def test_when_the_last_station_goes_too_all_of_them_are_named(basin):
    here = Recorder(basin, rema=fall([]), ektropi=fall([], until=T0 + HOUR), komvos=fall([], 5, until=T0 + HOUR))
    assert here.run(T0, T0 + 5 * HOUR) == [
        "15:03 Χωρίς εικόνα: σταθμός Ρέμα",
        "15:48 Χωρίς εικόνα: σταθμός Κόμβος",
        "16:03 Χωρίς εικόνα: όλοι οι σταθμοί",
    ]
    lines = here.texts()[2].splitlines()
    assert [line.split(":")[0] for line in lines[:3]] == ["Σταθμός Ρέμα", "Σταθμός Εκτροπή", "Σταθμός Κόμβος"]
    assert lines[3] == "Δεν ξέρουμε αν βρέχει, και ο κανόνας δεν μπορεί να βγάλει σήμα."


def test_a_station_that_comes_and_goes_is_told_again_after_two_good_hours(basin):
    def without(hours: list[tuple[float, float]]) -> openhi.Series:
        return [(t, mm) for t, mm in storm([]) if not any(T0 + a * HOUR < t < T0 + b * HOUR for a, b in hours)]

    here = Recorder(basin, rema=without([(0, 2), (3, 5), (7.5, 9.5)]))
    assert here.run(T0, T0 + 9 * HOUR) == ["15:03 Χωρίς εικόνα: σταθμός Ρέμα", "22:33 Χωρίς εικόνα: σταθμός Ρέμα"]


def test_a_site_that_does_not_answer_is_told_after_three_looks(basin):
    here = Recorder(basin)
    here.run(T0, T0 + 5 * MINUTE)
    for site in here.here.sites.values():
        site.instead["data"] = OSError("κάτω")
    here.offline = {"meteoalarm", "open-meteo"}
    assert here.run(T0 + 5 * MINUTE, T0 + 4 * HOUR) == ["14:48 Χωρίς εικόνα: όλοι οι σταθμοί", "15:30 Χωρίς εικόνα: ΕΜΥ και σενάρια βροχής"]
    assert "Σταθμός Κόμβος: καμία λήψη από 01/01 14:03.\n" in here.texts()[0]
    assert here.texts()[1].startswith(
        "ΕΜΥ: καμία λήψη από 01/01 14:00. Νέα προειδοποίηση δεν θα τη δούμε, κοίτα το emy.gr.\n"
        "Σενάρια βροχής: καμία λήψη από 01/01 14:00. Ο κανόνας δεν τα χρησιμοποιεί.\n"
    )


def test_the_third_look_that_fails_counts_even_when_it_comes_a_little_early(basin):
    here = Recorder(basin)
    second = MINUTE / 60
    here.look(T0 + 3 * MINUTE + 9 * second)
    for site in here.here.sites.values():
        site.instead["data"] = OSError("κάτω")
    seen = []
    for minutes in (18, 33, 48):
        here.look(now := T0 + minutes * MINUTE + second)
        seen += [(minutes, title) for title in here.tell(now)]
    assert seen == [(48, "Χωρίς εικόνα: όλοι οι σταθμοί")]


def test_a_task_that_no_longer_runs_is_told_by_the_other_one(basin):
    here = Recorder(basin)
    here.run(T0, T0 + 5 * MINUTE)
    seen = []
    for i in range(1, 8):  # only the task for the warnings
        here.look(now := T0 + i * 30 * MINUTE)
        seen += [(i, title) for title in here.tell(now)]
    assert seen == [(2, "Χωρίς εικόνα: όλοι οι σταθμοί")]


def test_without_any_look_we_say_that_none_has_worked(basin):
    here = Recorder(basin)
    here.offline = {"meteoalarm", "open-meteo"}
    for site in here.here.sites.values():
        site.instead["data"] = OSError("κάτω")
    here.run(T0, T0 + 2 * HOUR)
    assert "Σταθμός Ρέμα: δεν έχει πετύχει καμία λήψη.\n" in here.texts()[0] and "ΕΜΥ: δεν έχει πετύχει καμία λήψη." in here.texts()[1]


def test_a_station_without_readings_for_a_day(basin):
    here = Recorder(basin, rema=[])
    here.run(T0, T0 + HOUR)
    assert here.texts()[0].startswith("Σταθμός Ρέμα: καμία μέτρηση εδώ και πάνω από μία μέρα.\n")


@pytest.mark.parametrize("first", ["stations", "warnings"])
@pytest.mark.parametrize("network", [True, False])
def test_a_computer_that_wakes_up_does_not_take_its_own_sleep_for_silence(basin, first, network):
    """It had been raining hard when it fell asleep, so the rule alone would call it silence in strong rain."""
    here = Recorder(basin, rema=storm([5.0] * 3 + [0.0] * 90))
    assert here.run(T0, T0 + 50 * MINUTE) == []
    wake = T0 + 3 * HOUR + (18 if first == "stations" else 30) * MINUTE
    if not network:  # it often takes a while to come back
        for site in here.here.sites.values():
            site.instead["data"] = OSError("χωρίς δίκτυο")
    here.look(wake)
    assert here.tell(wake) == []
    for site in here.here.sites.values():
        site.instead.clear()
    assert here.run(wake + MINUTE, wake + 2 * HOUR) == []


def test_after_sleep_a_station_is_asked_again_before_we_call_it_quiet(basin):
    here = Recorder(basin, rema=[r for r in storm([]) if not T0 < r[0] < T0 + 3 * HOUR])
    assert here.run(T0, T0 + 65 * MINUTE) == ["15:03 Χωρίς εικόνα: σταθμός Ρέμα"]
    here.look(wake := T0 + 4 * HOUR)  # the task that does not ask the stations comes first
    assert here.tell(wake) == []
    assert here.run(wake + MINUTE, wake + HOUR) == []  # it had come back while we slept


def test_after_sleep_a_signal_that_is_still_on_is_told_again(basin):
    here = Recorder(basin, rema=storm([5.0] * 30))
    assert here.run(T0, T0 + 3 * HOUR)[-1] == "16:33 ΥΨΗΛΟ: Μάνδρα, σταθμός Ρέμα"
    here.look(wake := T0 + 7 * HOUR + 18 * MINUTE)
    assert here.tell(wake) == ["ΥΨΗΛΟ: Μάνδρα, σταθμός Ρέμα"]
    assert "Είχε ανάψει και νωρίτερα, ως 01/01 16:48 που κοιτάξαμε." in here.texts()[-1]


def test_a_feed_that_we_cannot_read_does_not_hide_the_rule(basin):
    here = Recorder(basin, rema=fall([4.0] * 12))
    here.store.save(meteoalarm.NAME, "u", b'{"warnings": [{"alert": {}}]}', T0)
    here.look(T0 + 18 * MINUTE)
    assert here.tell(T0 + 18 * MINUTE) == ["ΥΨΗΛΟ: Μάνδρα, σταθμός Ρέμα", "Χωρίς εικόνα: ΕΜΥ"]
    assert "ΕΜΥ: η τελευταία λήψη δεν διαβάζεται (KeyError). " in here.texts()[1]


def test_a_rule_that_breaks_does_not_hide_the_official_warnings(basin, monkeypatch):
    here = Recorder(basin)
    here.warnings = [warning("a", 0, 9)]
    def broken(*_: object) -> None:
        raise OSError(r"C:\Users\somebody\x")

    monkeypatch.setattr(live, "state", broken)
    assert here.run(T0, T0 + 2 * HOUR) == ["14:00 ΕΜΥ Αττική: κίτρινη, βροχή", "14:00 Χωρίς εικόνα: ο κανόνας"]
    assert here.texts()[1].startswith("Ο κανόνας: δεν τρέχει, οπότε δεν θα βγάλει σήμα (OSError).\n")  # nobody's name leaves


# On the way


def test_a_message_that_failed_goes_out_with_the_next_run_and_says_that_it_is_late(basin):
    here = Recorder(basin, rema=fall([4.0] * 12))
    here.phone.wrong = OSError("χωρίς δίκτυο")
    here.look(now := T0 + 18 * MINUTE)
    for minutes in (0, 12, 15):
        assert here.tell(now + minutes * MINUTE) == []
    assert here.phone.left is None  # we could not say so either
    here.phone.wrong = None
    assert here.tell(now + 30 * MINUTE) == ["ΥΨΗΛΟ: Μάνδρα, σταθμός Ρέμα"]
    assert here.texts()[0].startswith("ΑΡΓΗΣΕ: γράφτηκε 01/01 14:18, έφυγε 01/01 14:48.\nΣταθμός Ρέμα: 48 mm")
    assert here.tell(now + 45 * MINUTE) == [] and len(here.phone.tries) == 4


def test_what_could_not_go_for_a_day_is_given_up_and_what_still_holds_is_told_anew(basin):
    here = Recorder(basin)
    here.warnings = [warning("a", 0, 60), warning("w", 0, 9, kind=1)]
    here.phone.wrong = OSError("χωρίς δίκτυο")
    here.look(T0)
    assert here.tell(T0) == here.tell(T0 + DAY - MINUTE) == []
    here.phone.wrong = None
    here.look(now := T0 + DAY)
    assert here.tell(now) == ["ΕΜΥ Αττική: κίτρινη, βροχή"] and here.tell(now + MINUTE) == []
    assert here.texts()[0].startswith("Κίτρινη, βροχή: 01/01 14:00 ως 04/01 02:00.\n\n")
    assert here.phone.left is not None


def test_a_message_whose_answer_was_lost_comes_again_under_the_same_name(basin):
    here = Recorder(basin, rema=fall([4.0] * 12))
    here.phone.answers = False
    here.look(now := T0 + 18 * MINUTE)
    assert here.tell(now) == ["ΥΨΗΛΟ: Μάνδρα, σταθμός Ρέμα"]
    here.phone.answers = True
    assert here.tell(now + 12 * MINUTE) == []
    assert len(here.phone.tries) == 2 and len(here.phone.got) == 1


def test_a_run_that_dies_while_it_sends_leaves_the_message_to_a_later_one(basin):
    class Killed(BaseException):
        pass

    here = Recorder(basin, rema=fall([4.0] * 12))
    here.phone.wrong = Killed()
    here.look(now := T0 + 18 * MINUTE)
    with pytest.raises(Killed):
        here.tell(now)
    here.phone.wrong = None
    assert here.tell(now + 3 * MINUTE) == []  # it may still be sending
    assert here.phone.left is None
    assert here.tell(now + 12 * MINUTE) == ["ΥΨΗΛΟ: Μάνδρα, σταθμός Ρέμα"]
    assert here.phone.left is not None


def test_one_message_that_is_refused_does_not_keep_back_the_others(basin):
    class Picky(Phone):
        def send(self, key: str, message: Message) -> None:
            if message.title.startswith("ΥΨΗΛΟ"):
                self.tries.append(message.title)
                raise ValueError("δεν το δέχομαι")
            super().send(key, message)

    here = Recorder(basin, rema=fall([4.0] * 12))
    here.phone, here.warnings = Picky(), [warning("a", 0, 9)]
    here.look(T0)
    here.look(now := T0 + 18 * MINUTE)
    assert here.tell(now) == ["ΕΜΥ Αττική: κίτρινη, βροχή"]
    assert here.phone.tries == ["ΥΨΗΛΟ: Μάνδρα, σταθμός Ρέμα", "ΕΜΥ Αττική: κίτρινη, βροχή"]  # the loudest first
    assert here.phone.left is None  # the phone never got something, so the channel is left to say that we went silent


def test_two_runs_at_the_same_time_send_everything_once(basin, tmp_path, monkeypatch):
    def slowly(part):
        return lambda p, told: time.sleep(0.05) or part(p, told)  # so that the others get there too

    monkeypatch.setattr(alerts, "PARTS", tuple(map(slowly, alerts.PARTS)))
    here = Recorder(basin, Store(db := tmp_path / "x.sqlite"), rema=fall([4.0] * 12))
    here.warnings = [warning("a", 0, 9)]
    here.look(T0)
    here.look(now := T0 + 18 * MINUTE)
    start, wrong = threading.Barrier(6), []

    def run() -> None:
        try:
            store = Store(db)
            start.wait()
            outbox.step(store, basin, now, here.phone)
        except Exception as error:  # noqa: BLE001
            wrong.append(error)

    runs = [threading.Thread(target=run) for _ in range(6)]
    for r in runs:
        r.start()
    for r in runs:
        r.join()
    assert wrong == [] and sorted(here.phone.tries) == ["ΕΜΥ Αττική: κίτρινη, βροχή", "ΥΨΗΛΟ: Μάνδρα, σταθμός Ρέμα"]


# When this computer goes silent


def test_the_message_that_says_we_went_silent_is_put_off_all_the_time_and_knows_what_we_knew(basin):
    here = Recorder(basin, rema=storm([5.0] * 9))
    here.run(T0, T0 + 19 * MINUTE)
    message, until = here.phone.left
    assert (message.title, message.sound, until) == ("Χωρίς εικόνα: σώπασε ο υπολογιστής", Sound.NONE, T0 + 63 * MINUTE)
    assert "Ο κανόνας έλεγε" not in message.text and "Η ΕΜΥ" not in message.text
    here.warnings = [warning("a", 0, 9)]
    here.run(T0 + 19 * MINUTE, T0 + 3 * HOUR)
    message, until = here.phone.left
    assert (message.sound, until) == (Sound.NORMAL, T0 + 3 * HOUR + 33 * MINUTE)
    assert message.text == (
        "Τελευταίο σημάδι 01/01 16:48. Μπορεί να κοιμάται, να έκλεισε, να έχασε το δίκτυο ή να μην μπορεί να στείλει.\n"
        "Ώσπου να ξαναρχίσει, δεν ξέρουμε αν βρέχει ή αν βγήκε προειδοποίηση, και δεν θα έρθει άλλο μήνυμα.\n"
        "Ο κανόνας έλεγε ΥΨΗΛΟ.\n"
        "Η ΕΜΥ είχε βγάλει:\n"
        "Κίτρινη, βροχή: 01/01 14:00 ως 01/01 23:00.\n"
        "\n"
        "Πηγή: ο δικός μας καταγραφέας.\n"
        "Ανεπίσημο, ισχύουν ΕΜΥ και 112."
    )


def test_the_same_words_are_not_put_off_twice_in_a_row_and_new_ones_are_at_once(basin):
    here = Recorder(basin, rema=storm([5.0] * 9))  # it goes up to high at 16:33
    here.run(T0, T0 + 5 * MINUTE)
    assert here.phone.left[1] == T0 + 45 * MINUTE  # the second run, at 14:03, had nothing to add
    here.run(T0 + 5 * MINUTE, T0 + 2 * HOUR + 34 * MINUTE)
    message, until = here.phone.left
    assert "Ο κανόνας έλεγε ΥΨΗΛΟ.\n" in message.text and until == T0 + 2 * HOUR + (33 + 45) * MINUTE


def test_when_it_could_not_be_put_off_the_next_run_tries_again_however_soon(basin):
    here = Recorder(basin)
    for start in (T0, T0 + HOUR):  # the very first time, and later on
        here.phone.left, here.phone.wrong = None, OSError("χωρίς δίκτυο")
        here.look(start)
        with pytest.raises(OSError):
            here.tell(start)
        here.phone.wrong = None
        here.tell(start + 3 * MINUTE)
        assert here.phone.left[1] == start + 48 * MINUTE
        here.run(start + 5 * MINUTE, start + HOUR)


def test_when_we_cannot_judge_what_waits_still_goes_and_the_channel_is_left_to_speak(basin, monkeypatch):
    here = Recorder(basin, rema=fall([4.0] * 12))
    here.phone.wrong = OSError("χωρίς δίκτυο")
    here.look(now := T0 + 18 * MINUTE)
    here.tell(now)
    here.phone.wrong = None
    monkeypatch.setattr(alerts, "look", lambda *_: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        here.tell(now + QUARTER)
    assert len(here.phone.got) == 1 and here.phone.left is None


def test_one_kind_of_message_that_breaks_does_not_hold_back_the_others_and_does_not_pass_unnoticed(basin, monkeypatch):
    here = Recorder(basin)
    here.warnings = [warning("a", 0, 9)]
    here.look(now := T0)
    monkeypatch.setattr(alerts, "PARTS", (lambda *_: 1 / 0, alerts.official_news))
    with pytest.raises(ZeroDivisionError):
        here.tell(now)
    assert [m.title for m in here.phone.got.values()] == ["ΕΜΥ Αττική: κίτρινη, βροχή"] and here.phone.left is None


# The recorder itself


def tables(store: Store) -> set[str]:
    return {name for (name,) in store.db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_without_a_channel_the_recorder_does_what_it_always_did(pc, capsys):  # noqa: F811
    assert pc(FIRST, "collect", "--stations") == 0 and pc(FIRST + MINUTE, "collect") == 1
    assert "κινητό" not in capsys.readouterr().out
    assert tables(pc.here.store) == {"raw", "attempts"}


@pytest.mark.parametrize("wrong", [None, OSError("χωρίς δίκτυο")])
def test_with_a_channel_the_recorder_sends_and_its_exit_code_stays_about_the_sources(pc, capsys, monkeypatch, wrong):  # noqa: F811
    mine = Phone()
    mine.wrong = wrong
    monkeypatch.setattr(phone, "channel", lambda db: mine)
    pc.here.sites["rema"].true = fall(STEADY)
    assert pc(FIRST, "collect", "--stations") == 0 and pc(FIRST + MINUTE, "collect") == 1
    printed = capsys.readouterr().out
    assert printed.count("νέα δεδομένα") == 3 and mine.tries == ["ΥΨΗΛΟ: Μάνδρα, σταθμός Ρέμα"] * (2 if wrong else 1)
    if wrong:
        assert "κινητό: ΑΠΟΤΥΧΙΑ, χωρίς δίκτυο. Θα ξαναπροσπαθήσει: ΥΨΗΛΟ: Μάνδρα, σταθμός Ρέμα\n" in printed
    else:
        assert "01/01 14:18  κινητό: έφυγε, ΥΨΗΛΟ: Μάνδρα, σταθμός Ρέμα\n" in printed


@pytest.mark.parametrize("where", [(phone, "channel"), (outbox, "step")])
def test_whatever_breaks_on_the_way_to_the_phone_the_recorder_goes_on(pc, capsys, monkeypatch, where):  # noqa: F811
    def broken(*_: object) -> None:
        raise ImportError("χάλασε")

    monkeypatch.setattr(phone, "channel", lambda db: Phone())
    monkeypatch.setattr(*where, broken)
    assert pc(FIRST, "collect", "--stations") == 0
    printed = capsys.readouterr().out
    assert printed.count("νέα δεδομένα") == 3 and "κινητό: ΑΠΟΤΥΧΙΑ, χάλασε" in printed
    assert pc.here.store.last_success("openhi-rema") == FIRST


def test_the_command_shows_what_would_go_and_leaves_no_trace(pc, capsys):  # noqa: F811
    assert pc(FIRST, "alert") == 1  # nothing was ever written
    pc.here.sites["rema"].true = fall(STEADY)
    pc(FIRST, "collect", "--stations")
    before = pc.db.read_bytes()
    capsys.readouterr()
    assert pc(FIRST, "alert") == 0
    printed = capsys.readouterr().out
    assert printed.startswith("Θα έφευγε τώρα στο κινητό, δυνατά:\n\n  ΥΨΗΛΟ: Μάνδρα, σταθμός Ρέμα\n  Σταθμός Ρέμα: 48 mm σε 3 ώρες")
    assert "\nΑν σωπάσει ο υπολογιστής, θα φύγει μόνο του στις 01/01 15:03, με ήχο:\n" in printed
    assert printed.endswith("\nΔεν στάλθηκε τίποτα. Χωρίς κλειδί για το κινητό δεν στέλνει ούτε ο καταγραφέας.\n")
    assert pc.db.read_bytes() == before and tables(pc.here.store) == {"raw", "attempts"}


def test_the_command_never_makes_no_news_sound_like_good_news(pc, capsys):  # noqa: F811
    pc(FIRST, "collect", "--stations")
    capsys.readouterr()
    pc(FIRST, "alert")
    assert capsys.readouterr().out.startswith("Δεν υπάρχει κάτι νέο για το κινητό. Αυτό δεν σημαίνει ότι δεν υπάρχει κίνδυνος.\n")


@pytest.mark.parametrize("minute", range(0, 60, 7))
def test_the_command_can_show_a_made_up_high(tmp_path, capsys, monkeypatch, minute):
    monkeypatch.setattr("rema.__main__.utc_now", lambda: T0 + minute * MINUTE)
    assert main([*CONFIG, "--db", str(db := tmp_path / "x.sqlite"), "alert", "--example"]) == 0
    printed = capsys.readouterr().out
    assert printed.startswith("ΦΤΙΑΧΤΗ ΒΡΟΧΗ.") and printed.count("  ΥΨΗΛΟ: Μάνδρα, σταθμός Ρέμα\n  Σταθμός Ρέμα: 48 mm σε 3 ώρες") == 1
    assert "Χωρίς εικόνα: Εκτροπή" not in printed and not db.exists()

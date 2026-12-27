"""The way to our own phone, against a made-up ntfy.sh inside this computer. Nothing here leaves it."""
import json
import re
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from socketserver import ThreadingTCPServer
from urllib.error import URLError
from urllib.request import urlopen

import pytest

from rema import outbox, phone
from rema.__main__ import build_parser
from rema.model import ATHENS, Basin
from rema.phone import Message, Ntfy, Sound
from rema.store import Store
from tests.conftest import ROOT, T0
from tests.test_alerts import Phone, Recorder, warning
from tests.test_live import FIRST, STEADY, fall, pc  # noqa: F401
from tests.test_openhi_live import HOUR, MINUTE, QUARTER

TOPIC = "aaaa-bbbb-cccc-dddd"
SILENT = "Χωρίς εικόνα: σώπασε ο υπολογιστής"


class Site(ThreadingTCPServer):
    """ntfy.sh with our phone behind it, as far as we use them. Written from their own code of 27/12/2026."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Answer)
        self.now, self.one_at_a_time = T0, threading.Lock()
        self.asked: list[dict] = []
        self.headers: list[dict[str, str]] = []
        self.waiting: dict[str, dict] = {}  # what goes out later, one for every key
        self.screen: dict[str, dict] = {}  # what the phone shows, one for every key
        self.heard: list[str] = []  # each time that something new came to the screen, with its priority
        self.trouble = ""

    def at(self, now: datetime) -> None:
        """Set the clock. What waited for a time that has come goes out by itself."""
        self.now = now
        for m in sorted(self.waiting.values(), key=lambda m: m["time"]):
            if m["time"] <= now.timestamp():
                self.show(self.waiting.pop(m["sequence_id"]))

    def show(self, m: dict) -> None:
        if m["sequence_id"] not in self.screen:  # otherwise it changes the words without a sound
            self.heard.append(f"{datetime.fromtimestamp(m['time'], ATHENS):%H:%M} {m['priority']} {m['title']}")
        self.screen[m["sequence_id"]] = m

    def take(self, body: dict) -> dict:
        m = {"id": f"m{len(self.asked)}", "event": "message", "time": int(self.now.timestamp()), **body}
        self.waiting.pop(m["sequence_id"], None)
        if "delay" in m:
            m["time"] = int(m.pop("delay"))
            assert 10 <= m["time"] - self.now.timestamp() <= 3 * 24 * 3600
            self.waiting[m["sequence_id"]] = m
        else:
            self.show(m)
        return m


class Answer(BaseHTTPRequestHandler):
    server: Site

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with self.server.one_at_a_time:
            self.server.asked.append(body)
            self.server.headers.append(dict(self.headers))
            trouble = self.server.trouble
            answer = self.server.take(body) if trouble in ("", "answer lost") else {}
        if trouble == "slow":
            time.sleep(5)
        elif trouble == "refused":
            self.reply(429, b'{"code":42908,"http":429,"error":"limit reached: daily message quota reached"}')
        elif trouble == "not ntfy":
            self.reply(200, "<html>Σύνδεση στο Wi-Fi</html>".encode())
        elif trouble == "":
            self.reply(200, json.dumps(answer).encode())

    def reply(self, code: int, body: bytes) -> None:
        self.send_response(code)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_: object) -> None:
        pass


@pytest.fixture
def site(monkeypatch):
    with Site() as here:
        monkeypatch.setattr(phone, "SITE", f"http://127.0.0.1:{here.server_address[1]}/")
        threading.Thread(target=here.serve_forever, args=(0.01,), daemon=True).start()
        yield here
        here.shutdown()


@pytest.fixture
def key(monkeypatch, tmp_path) -> Path:
    """Where the key goes. There is none yet."""
    path = tmp_path / "private" / "ntfy.txt"
    monkeypatch.setattr(phone, "KEY", path)
    return path


@pytest.fixture
def own(pc, key, site, monkeypatch):  # noqa: F811
    """Our program with a key, on the database that belongs to the phone. The sky is about to give a high signal."""
    monkeypatch.setattr(phone, "RECORDER", pc.db)
    key.parent.mkdir()
    key.write_text(f"{TOPIC}\n", encoding="utf-8")
    pc.here.sites["rema"].true = fall(STEADY)
    site.at(FIRST)
    return pc


class Live(Recorder):
    """Our two Windows tasks with the real way to the phone. What came to it is in `site.heard`."""

    def __init__(self, basin: Basin, site: Site, store: Store | None = None, **rain: list) -> None:
        super().__init__(basin, store, **rain)
        self.site, self.phone = site, Ntfy(TOPIC)

    def tell(self, now: datetime) -> list[str]:
        self.site.at(now)
        outbox.step(self.store, self.basin, now, self.phone)
        return []


# What ntfy gets


@pytest.mark.parametrize("sound, priority", [(Sound.NONE, 2), (Sound.NORMAL, 3), (Sound.LOUD, 5)])
def test_a_message_goes_as_ntfy_takes_it_and_does_not_say_who_we_are(site, sound, priority):
    Ntfy(TOPIC).send("k", Message("Τίτλος", "Πρώτη γραμμή\nδεύτερη", sound))
    assert site.asked == [
        {"topic": TOPIC, "sequence_id": "k", "title": "Τίτλος", "message": "Πρώτη γραμμή\nδεύτερη", "priority": priority}
    ]
    sent = site.headers[0]
    assert "rema" not in str(sent).lower() and sent["Content-Length"] == str(len(json.dumps(site.asked[0], ensure_ascii=False).encode()))


def test_a_message_that_comes_twice_shows_once_and_is_heard_once(site):
    for text in ("πρώτη φορά", "δεύτερη φορά"):
        Ntfy(TOPIC).send("k", Message("Τίτλος", text, Sound.LOUD))
    assert site.heard == ["14:00 5 Τίτλος"] and [m["message"] for m in site.screen.values()] == ["δεύτερη φορά"]


@pytest.mark.parametrize("trouble", ["slow", "refused", "not ntfy", "answer lost"])
def test_whatever_goes_wrong_the_message_comes_again_with_the_next_run_and_shows_once(basin, site, monkeypatch, trouble):
    monkeypatch.setattr(phone, "WAIT", 0.2)
    here = Live(basin, site, rema=fall(STEADY))
    here.look(FIRST)
    site.trouble, start = trouble, time.perf_counter()
    here.tell(FIRST)
    assert time.perf_counter() - start < 4 and not site.waiting
    site.trouble = ""
    here.tell(FIRST + 12 * MINUTE)
    here.tell(FIRST + QUARTER)
    assert site.heard == [f"{'14:18' if trouble == 'answer lost' else '14:30'} 5 ΥΨΗΛΟ: Μάνδρα, σταθμός Ρέμα"]
    assert len(site.screen) == 1 and len(site.waiting) == 1


# When this computer goes silent


def test_the_silence_message_waits_for_as_long_as_we_run_and_goes_out_once_when_we_stop(basin, site):
    here = Live(basin, site)
    here.run(T0, T0 + 3 * HOUR)
    assert site.heard == [] and len(site.waiting) == 1
    assert len(site.asked) == 3 * 4  # ntfy.sh takes 250 a day from one address, and there may be a second computer
    site.at(T0 + 3 * HOUR + 32 * MINUTE)
    assert site.heard == []
    site.at(T0 + 15 * HOUR)
    assert site.heard == [f"17:33 2 {SILENT}"] and not site.waiting
    assert "Τελευταίο σημάδι 01/01 16:48." in site.asked[-1]["message"]


def test_the_next_silence_is_heard_although_the_last_one_is_still_on_the_screen(basin, site):
    here = Live(basin, site)
    here.run(T0, T0 + HOUR)
    here.warnings = [warning("a", 8, 20)]
    here.run(T0 + 8 * HOUR, T0 + 9 * HOUR)
    site.at(T0 + 20 * HOUR)
    assert site.heard == [f"15:33 2 {SILENT}", "22:00 3 ΕΜΥ Αττική: κίτρινη, βροχή", f"23:33 3 {SILENT}"]


def test_while_ntfy_does_not_answer_the_silence_message_goes_out_by_itself(basin, site):
    here = Live(basin, site)
    here.run(T0, T0 + HOUR)
    site.trouble = "refused"
    for minutes in (60, 63, 78, 90, 93):
        here.look(now := T0 + minutes * MINUTE)
        with pytest.raises(URLError):
            here.tell(now)
    site.trouble = ""
    here.run(T0 + 105 * MINUTE, T0 + 4 * HOUR)
    assert site.heard == [f"15:33 2 {SILENT}"] and len(site.waiting) == 1
    assert list(site.waiting) != list(site.screen)


def test_two_tasks_that_wake_up_together_leave_one_silence_message(basin, site, tmp_path, monkeypatch):
    name = outbox.uuid.uuid4
    monkeypatch.setattr(outbox.uuid, "uuid4", lambda: time.sleep(0.05) or name())  # so that the other one gets there too
    here = Live(basin, site, Store(db := tmp_path / "x.sqlite"))
    here.look(T0)
    start, wrong = threading.Barrier(3), []

    def run() -> None:
        try:
            store = Store(db)
            start.wait()
            outbox.step(store, basin, T0, Ntfy(TOPIC))
        except Exception as error:  # noqa: BLE001
            wrong.append(error)

    runs = [threading.Thread(target=run) for _ in range(3)]
    for r in runs:
        r.start()
    for r in runs:
        r.join()
    assert wrong == [] and len(site.waiting) == 1 and len({m["sequence_id"] for m in site.asked}) == 1


# The key is the switch


def test_with_a_key_the_recorder_speaks_to_the_phone(own, site, capsys):
    assert own(FIRST, "collect", "--stations") == 0
    assert site.heard == ["14:18 5 ΥΨΗΛΟ: Μάνδρα, σταθμός Ρέμα"] and len(site.waiting) == 1
    assert {m["topic"] for m in site.asked} == {TOPIC} and TOPIC not in capsys.readouterr().out


@pytest.mark.parametrize("trouble", ["slow", "refused", "not ntfy", "answer lost"])
def test_whatever_ntfy_does_the_recorder_goes_on(own, site, monkeypatch, capsys, trouble):
    monkeypatch.setattr(phone, "WAIT", 0.2)
    site.trouble = trouble
    assert own(FIRST, "collect", "--stations") == 0
    printed = capsys.readouterr().out
    assert printed.count("νέα δεδομένα") == 3 and "κινητό: ΑΠΟΤΥΧΙΑ, " in printed
    assert own.here.store.last_success("openhi-rema") == FIRST


def test_the_screen_shows_what_waits_at_ntfy_even_right_after_a_run(own, site, capsys):
    own(FIRST, "collect", "--stations")
    before = len(site.asked)
    capsys.readouterr()
    assert own(FIRST + MINUTE, "alert") == 0
    printed = capsys.readouterr().out
    assert printed.startswith("Δεν υπάρχει κάτι νέο για το κινητό.") and printed.endswith("\nΔεν στάλθηκε τίποτα.\n")
    assert "\nΑν σωπάσει ο υπολογιστής, θα φύγει μόνο του στις 01/01 15:04, με ήχο:\n" in printed
    assert len(site.asked) == before


def test_without_the_key_nothing_is_asked_and_the_message_that_waits_still_goes(own, key, site):
    own(FIRST, "collect", "--stations")
    before = len(site.asked)
    key.unlink()
    assert own(FIRST + QUARTER, "collect", "--stations") == 0
    assert len(site.asked) == before
    site.at(FIRST + HOUR)
    assert site.heard[1:] == [f"15:03 3 {SILENT}"]


def test_another_database_never_speaks_to_the_phone(own, site, monkeypatch, tmp_path):
    monkeypatch.setattr(phone, "RECORDER", tmp_path / "other.sqlite")
    assert own(FIRST, "collect", "--stations") == 0
    assert site.asked == []


def test_the_phone_belongs_to_the_database_that_our_windows_tasks_write():
    assert build_parser().parse_args(["collect"]).db == phone.RECORDER


@pytest.mark.parametrize("damaged", ["", "rema", "aaaa bbbb cccc dddd", "https://ntfy.sh/aaaa-bbbb-cccc-dddd"])
def test_a_damaged_key_sends_nothing_and_does_not_stop_the_recorder(own, key, site, capsys, damaged):
    key.write_text(damaged, encoding="utf-8")
    assert own(FIRST, "collect", "--stations") == 0
    assert site.asked == [] and "δεν έχει το όνομα ενός θέματος" in capsys.readouterr().out


def test_a_key_that_notepad_saved_again_still_works(own, key, site):
    key.write_text(f"{TOPIC} \r\n", encoding="utf-8-sig")
    own(FIRST, "collect", "--stations")
    assert site.heard == ["14:18 5 ΥΨΗΛΟ: Μάνδρα, σταθμός Ρέμα"]


def test_the_command_makes_a_key_that_nobody_can_guess_and_never_changes_it(pc, key, site, capsys):  # noqa: F811
    assert pc(FIRST, "phone", "--new") == 0
    topic = key.read_text(encoding="utf-8").strip()
    assert re.fullmatch(r"([2-9a-hjkmnp-z]{4}-){3}[2-9a-hjkmnp-z]{4}", topic)
    printed = capsys.readouterr().out
    assert f"\n\n  {topic}\n\n" in printed and "τα μηνύματα φεύγουν μόνα τους" in printed
    assert pc(FIRST, "phone", "--new") == 1 and key.read_text(encoding="utf-8").strip() == topic
    assert topic not in capsys.readouterr().out
    key.unlink()
    pc(FIRST, "phone", "--new")
    assert key.read_text(encoding="utf-8").strip() != topic and site.asked == []
    assert "/private/" in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()


# The trial


def test_a_trial_is_as_loud_as_can_be_and_nobody_takes_it_for_news(own, site, capsys):
    assert own(FIRST, "phone", "--test") == 0 and own(FIRST, "phone", "--test") == 0
    assert site.heard == ["14:18 5 ΔΟΚΙΜΗ, δεν είναι προειδοποίηση"] * 2 and not site.waiting
    assert capsys.readouterr().out.startswith("Έφυγε μία δοκιμή.")
    text = site.asked[0]["message"]
    assert text == (
        "Το έστειλες εσύ, για να δεις αν φτάνει και αν ακούγεται. Τόσο δυνατά θα χτυπά και το πιο σοβαρό μήνυμα.\n"
        "Δεν λέει τίποτα για τον καιρό ή το ρέμα.\n"
        "\n"
        "Πηγή: ο δικός μας υπολογιστής, 01/01 14:18.\n"
        "Ανεπίσημο, ισχύουν ΕΜΥ και 112."
    )
    Phone.read(Message(site.asked[0]["title"], text, Sound.LOUD))
    assert not re.search("ΥΨΗΛΟ|ΠΡΟΣΟΧΗ|Μάνδρα|σταθμ|mm|βροχή", text)
    assert own.here.store.sources() == []  # it did not even look


@pytest.mark.parametrize("trouble, why", [("refused", "HTTP Error 429"), ("slow", "timed out")])
def test_a_trial_that_fails_says_so(own, site, monkeypatch, capsys, trouble, why):
    monkeypatch.setattr(phone, "WAIT", 0.2)
    site.trouble = trouble
    assert own(FIRST, "phone", "--test") == 1
    printed = capsys.readouterr().out
    assert printed.startswith("Μάλλον δεν έφυγε: ") and why in printed and len(site.asked) == 1


def test_without_a_key_a_trial_goes_nowhere(pc, key, site, capsys):  # noqa: F811
    assert pc(FIRST, "phone", "--test") == 1
    assert site.asked == [] and "δεν υπάρχει κλειδί" in capsys.readouterr().out


# These tests themselves


def test_no_test_reaches_the_real_phone_or_any_site():
    assert phone.channel(phone.RECORDER) is None
    with pytest.raises(URLError, match="ntfy.sh"):
        urlopen("https://ntfy.sh/", timeout=1)

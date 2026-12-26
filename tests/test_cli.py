import json
from datetime import datetime, timezone

import pytest

from rema.__main__ import collect_once, main
from rema.sources import meteoalarm, openmeteo
from rema.store import Store
from tests.conftest import ROOT
from tests.test_sources import alert, ensemble, station_page

NOW = datetime(2030, 1, 1, 13, tzinfo=timezone.utc)
CONFIG = ["--config", str(ROOT / "config")]


def test_one_broken_source_does_not_stop_the_other(basin):
    def get(url: str) -> bytes:
        if "open-meteo" in url:
            raise OSError("δεν απαντά")
        return json.dumps({"warnings": [alert("a")]}).encode()

    store = Store(":memory:")
    lines = collect_once(store, basin, NOW, get)
    assert "νέα δεδομένα" in lines[0] and "ΑΠΟΤΥΧΙΑ" in lines[1]
    assert store.latest(meteoalarm.NAME) is not None
    assert store.last_attempt(openmeteo.NAME) == (NOW, False, "OSError: δεν απαντά")


def test_a_changed_format_is_logged_as_a_failure(basin):
    store = Store(":memory:")
    collect_once(store, basin, NOW, lambda url: b"<html>maintenance</html>")
    attempt = store.last_attempt(meteoalarm.NAME)
    assert attempt is not None and attempt[1] is False


def test_collect_tells_the_shell_when_everything_failed(tmp_path, monkeypatch, capsys):
    def offline(url: str) -> bytes:
        raise OSError("χωρίς δίκτυο")

    command = [*CONFIG, "--db", str(tmp_path / "x.sqlite"), "collect"]
    monkeypatch.setattr("rema.__main__.collect_once.__defaults__", (offline,))
    assert main(command) == 1
    assert capsys.readouterr().out.count("ΑΠΟΤΥΧΙΑ") == 2
    monkeypatch.setattr("rema.__main__.collect_once.__defaults__", (lambda url: b'{"warnings": [], "hourly": {}}',))
    assert main(command) == 0


def test_today_never_skips_a_day_silently(tmp_path, monkeypatch, capsys):
    store = Store(db := tmp_path / "x.sqlite")
    # Hours from 00:00 UTC on 1 January: the first hour of that day in Athens is missing.
    body = ensemble({"precipitation_a": [1.0] * 72}, NOW.replace(hour=0))
    store.save(openmeteo.NAME, "u", body, NOW)
    store.close()
    monkeypatch.setattr("rema.__main__.utc_now", lambda: NOW)
    assert main([*CONFIG, "--db", str(db), "today"]) == 0
    printed = capsys.readouterr().out
    assert "01/01: χωρίς εικόνα" in printed
    assert "02/01: 1 από 1 δίνουν 20 mm" in printed


def test_limit_prints_a_range_for_each_stream_and_soil(capsys):
    assert main([*CONFIG, "limit"]) == 0
    line = next(x for x in capsys.readouterr().out.splitlines() if x.startswith("Αγία Αικατερίνη, βρεγμένο"))
    assert line.split()[-5:] == ["40-100", "45-105", "55-120", "65-170", "75-280"]


def test_importing_the_same_page_twice_adds_nothing(tmp_path, capsys):
    page, out = tmp_path / "page.html", tmp_path / "private" / "rain.csv"
    amounts = [0.0] * 90 + [6.0] * 6 + [0.0] * 49
    page.write_text(station_page(amounts, 36.0), encoding="utf-8")
    command = [*CONFIG, "import-page", str(page), "--gauge", "vlychada", "--out", str(out)]
    assert main(command) == 0 and main(command) == 0
    assert "144 νέες" in (printed := capsys.readouterr().out) and "0 νέες" in printed
    assert len(out.read_text(encoding="utf-8").splitlines()) == 145
    assert main([*CONFIG, "replay", str(out), "--onset", "2030-01-01 17:00"]) == 0
    assert "ΠΡΟΣΟΧΗ" in capsys.readouterr().out


EVENT = ROOT / "private" / "2026-12-23_mandra.csv"


@pytest.mark.skipif(not EVENT.exists(), reason="οι μετρήσεις του ΕΑΑ δεν μπαίνουν στο δημόσιο repo")
def test_the_storm_of_23_december_2026(capsys):
    main([*CONFIG, "replay", str(EVENT), "--onset", "2026-12-23 20:00"])
    printed = capsys.readouterr().out
    assert "ΠΡΟΣΟΧΗ: 23/12 17:40, 140 λεπτά πριν" in printed
    assert "ΥΨΗΛΟ: 23/12 19:30, 30 λεπτά πριν" in printed  # was 19:50 before the limits of the stream
    assert "σιωπή από τις 18:30" in printed

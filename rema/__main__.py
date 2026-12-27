"""Command line: python -m rema <command>"""
from __future__ import annotations

import argparse
import csv
import difflib
import io
import sys
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path

from . import fetch, gate, live
from .model import ATHENS, Basin, Level, load_basin, load_rain_csv, shown
from .replay import first_reach, replay
from .sources import meteoalarm, noa_page, openmeteo
from .store import Store

once = partial(fetch.get, tries=1)


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def collect_once(store: Store, basin: Basin, now: datetime, get: Callable[[str], bytes] = fetch.get) -> list[str]:
    """Fetch every source once. One source failing never stops the others."""
    jobs = [
        (meteoalarm.NAME, meteoalarm.URL, None, meteoalarm.published_at),
        (openmeteo.NAME, openmeteo.url(basin), openmeteo.fingerprint, None),
    ]
    lines = []
    for source, url, fingerprint, published in jobs:
        try:
            body = get(url)
            new = store.save(
                source,
                url,
                body,
                received_at=now,
                published_at=published(body) if published else None,
                fingerprint=fingerprint(body) if fingerprint else None,
            )
            lines.append(f"{shown(now)}  {source}: {'νέα δεδομένα' if new else 'καμία αλλαγή'}")
        except Exception as error:  # noqa: BLE001 - a broken source must not stop the recorder
            store.failed(source, now, error)
            lines.append(f"{shown(now)}  {source}: ΑΠΟΤΥΧΙΑ, {error}")
    return lines


def collect_stations(store: Store, basin: Basin, now: datetime, get: Callable[[str], bytes] = once) -> list[str]:
    """One look at every station that reports live. No second try: the next look brings what this one lost."""
    lines = []
    for gauge in live.stations(basin).gauges.values():
        source = live.source(gauge)
        try:
            new = live.look(store, gauge, basin.rules, now, get)
            lines.append(f"{shown(now)}  {source}: {'νέα δεδομένα' if new else 'καμία αλλαγή'}")
        except Exception as error:  # noqa: BLE001 - a broken station must not stop the others
            store.failed(source, now, error)
            lines.append(f"{shown(now)}  {source}: ΑΠΟΤΥΧΙΑ, {error}")
    return lines


def tell(store: Store, basin: Basin, db: Path) -> None:
    """Let our own phone know what is new. The recorder has done its work by now, and nothing here may stop it."""
    try:
        from . import phone  # only here: the live recorder must not depend on any of this

        if channel := phone.channel(db):
            from . import outbox

            for line in outbox.step(store, basin, utc_now(), channel):
                print(line, flush=True)
    except Exception as error:  # noqa: BLE001
        print(f"{shown(utc_now())}  κινητό: ΑΠΟΤΥΧΙΑ, {error}", flush=True)


def cmd_collect(args: argparse.Namespace, basin: Basin) -> int:
    store, collect = Store(args.db), collect_stations if args.stations else collect_once
    while True:
        now = utc_now()
        print("\n".join(collect(store, basin, now)), flush=True)
        tell(store, basin, args.db)
        if not args.every:
            return 0 if any((a := store.last_attempt(s)) and a[:2] == (now, True) for s in store.sources()) else 1
        time.sleep(args.every * 60)


def cmd_status(args: argparse.Namespace, basin: Basin) -> int:
    store, now = Store(args.db), utc_now()
    stations = {live.source(g): g for g in live.stations(basin).gauges.values()}
    if not store.sources():
        print("Δεν έχει γραφτεί τίποτα ακόμη. Τρέξε πρώτα: python -m rema collect")
        return 1
    for source in store.sources():
        attempt, station = store.last_attempt(source), stations.pop(source, None)
        assert attempt is not None
        print(f"{source}: τελευταία προσπάθεια {shown(attempt[0])}, {attempt[2]}")
        gap = timedelta(minutes=args.gap or (45 if station else 90))
        for a, b in store.gaps(source, gap, now):
            print(f"  κενό από {shown(a)} ως {shown(b)}")
        for line in live.gaps(store, station, gap, now) if station else ():
            print(f"  {line}")
    for source in stations:
        print(f"{source}: καμία λήψη ακόμη. Τρέξε: {live.COLLECT}")
    return 0


def cmd_today(args: argparse.Namespace, basin: Basin) -> int:
    store, now = Store(args.db), utc_now()
    if not store.sources():
        print("Δεν έχει γραφτεί τίποτα ακόμη. Τρέξε πρώτα: python -m rema collect")
        return 1
    feed, forecast = store.latest(meteoalarm.NAME), store.latest(openmeteo.NAME)
    if feed:
        active = meteoalarm.current(meteoalarm.parse(feed[1], basin.warning_area), now)
        print(f"Προειδοποιήσεις ΕΜΥ (λήψη {shown(feed[0])}):")
        for w in active:
            print(f"  {w.colour}, {w.kind}: {shown(w.onset)} ως {shown(w.expires)}")
        if not active:
            print("  καμία σε ισχύ. Αυτό δεν σημαίνει ότι δεν υπάρχει κίνδυνος.")
    else:
        print("Προειδοποιήσεις ΕΜΥ: χωρίς εικόνα, δεν έχει πετύχει καμία λήψη. Τρέξε: python -m rema collect")
    print("\n".join(live.today(store, basin, now)))
    if forecast:
        print(f"Σενάρια βροχής πάνω από τη λεκάνη (λήψη {shown(forecast[0])}):")
        for ahead in range(3):
            day = (now + timedelta(days=ahead)).astimezone(ATHENS).date()
            some = openmeteo.chance(forecast[1], day, basin.rules.watch.rain_24h_mm)
            much = openmeteo.chance(forecast[1], day, basin.rules.high.rain_24h_mm)
            if some.scenarios:
                print(
                    f"  {day:%d/%m}: {some.reaching} από {some.scenarios} δίνουν "
                    f"{basin.rules.watch.rain_24h_mm:g} mm και πάνω, "
                    f"{much.reaching} δίνουν {basin.rules.high.rain_24h_mm:g} mm και πάνω"
                )
            else:
                print(f"  {day:%d/%m}: χωρίς εικόνα, τα σενάρια δεν καλύπτουν όλη τη μέρα")
        print("  Οι τοπικές καταιγίδες συχνά δεν φαίνονται στα σενάρια.")
    else:
        print("Σενάρια βροχής: χωρίς εικόνα, δεν έχει πετύχει καμία λήψη. Τρέξε: python -m rema collect")
    return 0


def cmd_alert(args: argparse.Namespace, basin: Basin) -> int:
    from . import phone, rehearsal  # only here: the live recorder must not depend on them

    now = utc_now()
    store = rehearsal.made_up_high(basin, now) if args.example else Store(args.db)
    if not store.sources():
        print("Δεν έχει γραφτεί τίποτα ακόμη. Τρέξε πρώτα: python -m rema collect")
        return 1
    if args.example:
        print("ΦΤΙΑΧΤΗ ΒΡΟΧΗ. Δεν είναι αυτό που γράφει τώρα ο καταγραφέας.\n")
    print("\n".join(rehearsal.show(store, basin, now)))
    print("Δεν στάλθηκε τίποτα." + ("" if phone.KEY.exists() else " Χωρίς κλειδί για το κινητό δεν στέλνει ούτε ο καταγραφέας."))
    return 0


def cmd_phone(args: argparse.Namespace, basin: Basin) -> int:
    from . import alerts, phone  # only here: the live recorder must not depend on them

    if args.new:
        try:
            topic = phone.new_key()
        except FileExistsError:
            print(f"Υπάρχει ήδη κλειδί στο {phone.KEY.as_posix()} και δεν άλλαξε.")
            return 1
        print(f"Το θέμα σου στο ntfy:\n\n  {topic}\n")
        print("Όποιος το ξέρει διαβάζει τα μηνύματα και μπορεί να στείλει και δικά του. Μην το δώσεις σε κανέναν.")
        print(f"Γράφτηκε στο {phone.KEY.as_posix()}, που το git το αγνοεί.\n")
        print("Από την επόμενη λήψη και μετά τα μηνύματα φεύγουν μόνα τους.")
        print("Για να σταματήσουν, σβήσε αυτό το αρχείο. Θα έρθει ένα τελευταίο, ότι σώπασε ο υπολογιστής.")
        print("Τα βήματα για το κινητό είναι στο README.md, «Μηνύματα στο δικό μας κινητό».")
        return 0
    try:
        channel = phone.channel(phone.RECORDER)
        if channel is None:
            print("Δεν έφυγε τίποτα, γιατί δεν υπάρχει κλειδί για το κινητό. Φτιάξ' το: python -m rema phone --new")
            return 1
        channel.send(uuid.uuid4().hex, alerts.trial(utc_now()))
    except Exception as error:  # noqa: BLE001
        print(f"Μάλλον δεν έφυγε: {error}. Μόνο του δεν ξαναδοκιμάζει, τρέξε πάλι την εντολή.")
        return 1
    print("Έφυγε μία δοκιμή. Αν δεν φάνηκε ή δεν χτύπησε, δες τα βήματα στο README.md, «Μηνύματα στο δικό μας κινητό».")
    return 0


def cmd_replay(args: argparse.Namespace, basin: Basin) -> int:
    changes = replay(basin, load_rain_csv(args.file, basin))
    for c in changes:
        print(f"{shown(c.state.at)}  {c.state.level.label}")
        for r in c.reasons:
            print(f"              {r}")
    if args.onset:
        onset = datetime.fromisoformat(args.onset).replace(tzinfo=ATHENS)
        print(f"\nΤο ρέμα φούσκωσε στις {shown(onset)}.")
        for level in (Level.WATCH, Level.HIGH):
            at = first_reach(changes, level)
            if at is None:
                print(f"  {level.label}: δεν βγήκε ποτέ")
            else:
                lead = round((onset - at).total_seconds() / 60)
                print(f"  {level.label}: {shown(at)}, {abs(lead)} λεπτά {'πριν' if lead >= 0 else 'μετά'}")
    return 0


def cmd_import_page(args: argparse.Namespace, basin: Basin) -> int:
    gauge = basin.gauge_named(args.gauge)
    series = noa_page.rain_series(args.file.read_text(encoding="utf-8", errors="replace"), gauge.id)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    have = {(o.gauge, o.end) for o in load_rain_csv(args.out, basin)} if args.out.exists() else set()
    new = [o for o in series if (o.gauge, o.end) not in have]
    with args.out.open("a", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        if not have:
            writer.writerow(["station", "interval_end_local", "interval_minutes", "rain_mm"])
        for o in new:
            writer.writerow([gauge.name, o.end.astimezone(ATHENS).strftime("%Y-%m-%d %H:%M"), o.minutes, o.rain_mm])
    total = sum(o.rain_mm for o in series)
    print(f"{gauge.name}: {total:.1f} mm στο 24ωρο της σελίδας, {len(new)} νέες μετρήσεις στο {args.out}")
    return 0


def cmd_history(args: argparse.Namespace, basin: Basin) -> int:
    from . import history, history_report  # only here: the live recorder must not depend on them

    if not (args.files / "openhi").is_dir():
        print(f"Δεν βρέθηκαν αρχεία σταθμών στο {args.files}. Από πού κατεβαίνουν: config/{args.basin}_history.toml")
        return 1
    settings = history.load_settings(args.config, args.basin)
    rises, quality = (args.out / f"{args.basin}_{name}.csv" for name in ("rises", "quality"))
    try:
        for line in history_report.run(settings, args.files, rises, quality, args.files / f"{args.basin}_rain.csv"):
            print(line)
    except PermissionError as error:
        print(f"Δεν γράφτηκε το {error.filename}. Αν είναι ανοιχτό στο Excel, κλείσ' το και ξανατρέξε την εντολή.")
        return 1
    return 0


def cmd_poc(args: argparse.Namespace, basin: Basin) -> int:
    from . import history, poc, poc_report  # only here: the live recorder must not depend on them

    lock = poc.load_lock(args.config / f"{args.basin}_poc.toml", basin)
    changed = poc_report.not_as_locked(lock, args.files)
    if changed:
        print(f"Λείπουν ή άλλαξαν αρχεία που κλείδωσαν, στο {args.files}: {', '.join(changed)}. Ο κανόνας δεν έτρεξε.")
        return 1
    settings = history.load_settings(args.config, args.basin)
    wet, rises, kept = (args.files / f"{args.basin}_rain.csv", args.labels / f"{args.basin}_rises.csv", args.out / f"{args.basin}_poc.md")
    table = "\n".join(poc_report.table(lock, settings, args.files, wet, rises)) + "\n"
    print(table)
    if not kept.exists():
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.write_text(table, encoding="utf-8", newline="\n")
        print(f"Γράφτηκε για πρώτη φορά: {kept.as_posix()}")
        return 0
    first = kept.read_text(encoding="utf-8")
    if table == first:
        print(f"Ίδιος με τον πίνακα της πρώτης φοράς: {kept.as_posix()}")
        return 0
    print(f"ΔΙΑΦΕΡΕΙ από τον πίνακα της πρώτης φοράς, που δεν άλλαξε: {kept.as_posix()}")
    print("\n".join(x for x in difflib.unified_diff(first.splitlines(), table.splitlines(), lineterm="", n=0) if x[:2] not in ("--", "++", "@@")))
    return 1


def cmd_limit(args: argparse.Namespace, basin: Basin) -> int:
    from . import runoff  # only here: the rule takes its limits from the config and never runs the model

    setup = runoff.load_setup(args.config / f"{args.basin}.toml")
    print("Πόσα mm βροχής γεμίζουν το ρέμα, ανάλογα με το σε πόσες ώρες πέφτουν.")
    print("Το πρώτο νούμερο είναι το λιγότερο που μπορεί να φτάνει, το δεύτερο το περισσότερο που μπορεί να χρειάζεται.\n")
    print(f"{'ώρες':32}" + "".join(f"{hours:>10}" for hours in runoff.HOURS))
    for name in setup.streams:
        for soil, words in (("wet", "βρεγμένο έδαφος"), ("dry", "στεγνό έδαφος")):
            limits = [setup.limit(name, soil, hours) for hours in runoff.HOURS]
            print(f"{name + ', ' + words:32}" + "".join(f"{f'{x.low_mm}-{x.high_mm}':>10}" for x in limits))
    print("\nΕίναι υπολογισμός, όχι μέτρηση. Μπορεί να φτάνει και λιγότερη βροχή.")
    takes = ", ".join(f"{x.mm:g} mm σε {x.hours} {'ώρα' if x.hours == 1 else 'ώρες'}" for x in basin.rules.fills_stream)
    print(f"Ο κανόνας βγάζει {Level.HIGH.label} από: {takes}.")
    return 0


def cmd_basins(args: argparse.Namespace, basin: Basin) -> int:
    from . import basin_map  # only here: the live recorder must not depend on it

    settings = basin_map.load_settings(args.config / f"{args.basin}_map.toml")
    heights, streams = args.files / settings.heights, args.files / settings.openstreetmap
    if missing := [f.name for f in (heights, streams) if not f.exists()]:
        print(f"Λείπουν από το {args.files}: {', '.join(missing)}. Από πού κατεβαίνουν: config/{args.basin}_map.toml")
        return 1
    try:
        land = basin_map.load_heights(heights, settings.box)
    except ModuleNotFoundError:
        print('Τα υψόμετρα τα διαβάζει το rasterio, και λείπει. Τρέξε: python -m pip install -e ".[map]"')
        return 1
    osm = basin_map.load_openstreetmap(streams)
    found = basin_map.work_out(settings, land, osm)
    print("\n".join(basin_map.report(settings, found)))
    picture, shapes = (args.out / f"{args.basin}_basins.{kind}" for kind in ("svg", "geojson"))
    args.out.mkdir(parents=True, exist_ok=True)
    picture.write_text(basin_map.picture(settings, found, osm), encoding="utf-8", newline="\n")
    shapes.write_text(basin_map.geojson(settings, found), encoding="utf-8", newline="\n")
    print(f"\nΟ χάρτης: {picture.as_posix()}\nΤα όρια, για πρόγραμμα χαρτών: {shapes.as_posix()}")
    return 0


def cmd_gate(args: argparse.Namespace, basin: Basin) -> int:
    verdict = gate.judge(gate.load_gate(args.config / "release_gate.toml"), gate.load_cases(args.cases))
    print("\n".join(verdict.lines))
    print("\nΑΝΟΙΓΕΙ στον κόσμο." if verdict.open else "\nΔΕΝ ανοίγει ακόμη στον κόσμο.")
    return 0 if verdict.open else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="rema", description="Προειδοποίηση για μικρά ρέματα. Ανεπίσημο εργαλείο.")
    p.add_argument("--config", type=Path, default=Path("config"), help="φάκελος ρυθμίσεων")
    p.add_argument("--basin", default="mandra", help="όνομα αρχείου λεκάνης μέσα στο config")
    p.add_argument("--db", type=Path, default=Path("data/rema.sqlite"), help="αρχείο βάσης")
    sub = p.add_subparsers(dest="command", required=True)

    c = sub.add_parser("collect", help="κατέβασε και αποθήκευσε προειδοποιήσεις και σενάρια")
    c.add_argument("--every", type=int, metavar="ΛΕΠΤΑ", help="συνέχισε να τρέχεις, κάθε τόσα λεπτά")
    c.add_argument("--stations", action="store_true", help="κατέβασε μόνο τη βροχή των σταθμών μέσα στη λεκάνη")
    c.set_defaults(run=cmd_collect)

    s = sub.add_parser("status", help="πότε γράψαμε τελευταία φορά και πού υπάρχουν κενά")
    s.add_argument("--gap", type=int, metavar="ΛΕΠΤΑ", help="τι μετράει για κενό. Αλλιώς 90, και 45 για τους σταθμούς")
    s.set_defaults(run=cmd_status)

    sub.add_parser("today", help="τι λένε τώρα η ΕΜΥ, ο κανόνας και τα σενάρια").set_defaults(run=cmd_today)

    a = sub.add_parser("alert", help="τι θα έφευγε τώρα για το δικό μας κινητό. Το δείχνει, δεν το στέλνει")
    a.add_argument("--example", action="store_true", help="με φτιαχτή βροχή που βγάζει ΥΨΗΛΟ")
    a.set_defaults(run=cmd_alert)

    f = sub.add_parser("phone", help="το δικό μας κινητό: φτιάξε το κλειδί του, ή στείλε του μία δοκιμή")
    which = f.add_mutually_exclusive_group(required=True)
    which.add_argument("--new", action="store_true", help="φτιάξε κλειδί. Από την επόμενη λήψη φεύγουν μηνύματα")
    which.add_argument("--test", action="store_true", help="στείλε τώρα ένα μήνυμα δοκιμής")
    f.set_defaults(run=cmd_phone)

    r = sub.add_parser("replay", help="παίξε ένα παλιό επεισόδιο σαν να συμβαίνει τώρα")
    r.add_argument("file", type=Path, help="CSV με τη βροχή")
    r.add_argument("--onset", help="πότε φούσκωσε το ρέμα, π.χ. '2026-12-23 20:00'")
    r.set_defaults(run=cmd_replay)

    i = sub.add_parser("import-page", help="διάβασε μια αποθηκευμένη σελίδα σταθμού του meteo.gr")
    i.add_argument("file", type=Path)
    i.add_argument("--gauge", required=True, help="id του σταθμού από το αρχείο της λεκάνης")
    i.add_argument("--out", type=Path, required=True, help="CSV, μέσα στον φάκελο private")
    i.set_defaults(run=cmd_import_page)

    h = sub.add_parser("history", help="ποιότητα των σταθμών με στάθμη και τα μεγάλα φουσκώματα, από κατεβασμένα αρχεία")
    h.add_argument("--files", type=Path, default=Path("data/beyond"), help="φάκελος με τα αρχεία των σταθμών")
    h.add_argument("--out", type=Path, default=Path("labels"), help="φάκελος για τη λίστα και τα ύποπτα διαστήματα")
    h.set_defaults(run=cmd_history)

    q = sub.add_parser("poc", help="θα είχε χτυπήσει έγκαιρα ο κανόνας στα παλιά φουσκώματα;")
    q.add_argument("--files", type=Path, default=Path("data/beyond"), help="φάκελος με τα αρχεία των σταθμών")
    q.add_argument("--labels", type=Path, default=Path("labels"), help="φάκελος με τη λίστα των φουσκωμάτων")
    q.add_argument("--out", type=Path, default=Path("results"), help="φάκελος για τον πίνακα της πρώτης φοράς")
    q.set_defaults(run=cmd_poc)

    sub.add_parser("limit", help="πόση βροχή γεμίζει το ρέμα, από το μοντέλο").set_defaults(run=cmd_limit)

    b = sub.add_parser("basins", help="οι λεκάνες πάνω από την πόλη: εμβαδόν, κλίση, χρόνος του νερού, χάρτης")
    b.add_argument("--files", type=Path, default=Path("data/map"), help="φάκελος με τα υψόμετρα και το OpenStreetMap")
    b.add_argument("--out", type=Path, default=Path("results"), help="φάκελος για τον χάρτη")
    b.set_defaults(run=cmd_basins)

    g = sub.add_parser("gate", help="έχουμε δικαίωμα να ειδοποιούμε κόσμο;")
    g.add_argument("--cases", type=Path, default=Path("labels/verification.csv"))
    g.set_defaults(run=cmd_gate)
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")  # Greek text on Windows consoles
    args = build_parser().parse_args(argv)
    basin = load_basin(args.config / f"{args.basin}.toml")
    code: int = args.run(args, basin)
    return code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)

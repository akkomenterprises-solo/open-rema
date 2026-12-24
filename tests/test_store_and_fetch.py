import gzip
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.error import HTTPError

import pytest

from rema import fetch
from rema.store import Store

NOW = datetime(2030, 1, 1, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)


def test_the_same_answer_is_kept_once_but_every_attempt_is_logged(tmp_path):
    store = Store(tmp_path / "deep" / "x.sqlite")
    assert store.save("s", "u", b"one", NOW)
    assert not store.save("s", "u", b"one", NOW + HOUR)
    assert store.save("s", "u", b"two", NOW + 2 * HOUR, published_at=NOW)
    assert store.latest("s") == (NOW + 2 * HOUR, b"two")
    assert store.last_attempt("s") == (NOW + 2 * HOUR, True, "νέο")
    assert store.db.execute("SELECT COUNT(*) FROM raw").fetchone() == (2,)
    assert store.db.execute("SELECT COUNT(*) FROM attempts").fetchone() == (3,)


def test_gaps_ignore_failed_attempts_and_run_up_to_now():
    store = Store(":memory:")
    store.save("s", "u", b"1", NOW)
    store.failed("s", NOW + HOUR, OSError("κάτω"))
    store.save("s", "u", b"2", NOW + 3 * HOUR)
    assert store.gaps("s", 2 * HOUR, NOW + 4 * HOUR) == [(NOW, NOW + 3 * HOUR)]
    assert store.gaps("s", 2 * HOUR, NOW + 9 * HOUR)[-1] == (NOW + 3 * HOUR, NOW + 9 * HOUR)
    assert store.gaps("άλλο", HOUR, NOW) == []


@pytest.fixture
def server():
    hits: dict[str, int] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            hits[self.path] = hits.get(self.path, 0) + 1
            hits["agent"] = "open-rema" in self.headers["User-Agent"]
            if self.path == "/missing" or (self.path == "/shaky" and hits["/shaky"] < 3):
                self.send_error(404 if self.path == "/missing" else 503)
                return
            body = gzip.compress("γεια".encode())
            self.send_response(200)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}", hits
    httpd.shutdown()


def test_fetch_unzips_retries_and_gives_up_on_permanent_errors(server):
    base, hits = server
    assert fetch.get(f"{base}/ok").decode() == "γεια"
    assert hits["agent"]
    assert fetch.get(f"{base}/shaky", pause=0).decode() == "γεια"
    assert hits["/shaky"] == 3
    with pytest.raises(HTTPError):
        fetch.get(f"{base}/missing", pause=0)
    assert hits["/missing"] == 1

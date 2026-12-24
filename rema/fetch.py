"""Polite HTTP GET with the standard library: a clear name, a timeout, a few retries."""
from __future__ import annotations

import gzip
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

USER_AGENT = "open-rema/0.1 (non-profit flood research)"
RETRY_STATUS = {429, 500, 502, 503, 504}


def get(url: str, *, timeout: float = 30, tries: int = 3, pause: float = 2.0) -> bytes:
    """Return the body. Temporary errors are retried, permanent ones raise at once."""
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
    for attempt in range(1, tries + 1):
        try:
            with urlopen(request, timeout=timeout) as response:
                body: bytes = response.read()
                return gzip.decompress(body) if response.headers.get("Content-Encoding") == "gzip" else body
        except HTTPError as error:
            if error.code not in RETRY_STATUS or attempt == tries:
                raise
        except (URLError, TimeoutError, ConnectionError):
            if attempt == tries:
                raise
        time.sleep(pause * 2 ** (attempt - 1))
    raise AssertionError("unreachable")

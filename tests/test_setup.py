"""The set-up script for a PC that stays on. Nothing here changes Windows."""
import codecs
import subprocess
import sys

import pytest

from .conftest import ROOT

SCRIPT = ROOT / "setup" / "recorder.ps1"


def test_the_script_keeps_the_mark_that_makes_its_greek_readable():
    # Windows PowerShell 5.1 reads a file without BOM as ANSI, and the Greek breaks the strings.
    assert SCRIPT.read_bytes().startswith(codecs.BOM_UTF8)
    assert (ROOT / "setup" / "recorder.cmd").read_bytes().isascii()


@pytest.mark.skipif(sys.platform != "win32", reason="το script είναι για Windows")
def test_check_shows_the_plan_and_changes_nothing():
    command = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT), "-Do", "Check"]
    before = {p.name for p in ROOT.iterdir()}
    done = subprocess.run(command, capture_output=True, timeout=120)
    assert done.returncode == 0, done.stdout
    assert done.stdout.count(b"open-rema collect") == 1
    assert {p.name for p in ROOT.iterdir()} == before

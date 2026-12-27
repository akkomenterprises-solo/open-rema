"""The way to one phone, our own. Nobody else gets a message before `python -m rema gate` opens.

It goes through ntfy.sh, which asks for no account. Whoever knows the name of a topic there can read it and
write to it, so that name is our key. It stays in `private/`, outside git. It is also the switch: without it
nothing leaves this computer.
"""
from __future__ import annotations

import json
import re
import secrets
from dataclasses import dataclass
from datetime import datetime
from enum import IntEnum
from pathlib import Path
from typing import Protocol
from urllib.request import Request, urlopen

KEY = Path("private/ntfy.txt")
RECORDER = Path("data/rema.sqlite")  # the only database that knows what the phone has heard
SITE = "https://ntfy.sh/"
WAIT = 10  # seconds, for every step of a request. Our choice


class Sound(IntEnum):
    NONE = 0  # it waits on the screen
    NORMAL = 1
    LOUD = 2  # as loud as the channel can

    @property
    def label(self) -> str:
        return ("χωρίς ήχο", "με ήχο", "δυνατά")[self]


@dataclass(frozen=True)
class Message:
    title: str
    text: str
    sound: Sound


class Channel(Protocol):
    def send(self, key: str, message: Message) -> None:
        """Hand the message over, or raise within a minute.

        When an answer is lost we cannot know whether the message left. It then comes again with the same
        key, and the phone must show it once.
        """

    def postpone(self, key: str, message: Message, until: datetime) -> None:
        """Leave a message that goes out by itself at `until`, in place of the one that waits under this key.

        It must not need this computer, because it is for when this computer sleeps or has no network.
        """


class Ntfy:
    """One topic on ntfy.sh, as in https://docs.ntfy.sh/publish/.

    On the phone a message takes the place of an earlier one with the same key. If that one is still on the
    screen, the phone makes no sound.
    """

    PRIORITY = {Sound.NONE: 2, Sound.NORMAL: 3, Sound.LOUD: 5}

    def __init__(self, topic: str) -> None:
        self.topic = topic

    def send(self, key: str, message: Message) -> None:
        self._post(key, message)

    def postpone(self, key: str, message: Message, until: datetime) -> None:
        self._post(key, message, delay=str(round(until.timestamp())))

    def _post(self, key: str, message: Message, **more: str) -> None:
        body = {
            "topic": self.topic,
            "sequence_id": key,
            "title": message.title,
            "message": message.text,
            "priority": self.PRIORITY[message.sound],
            **more,
        }
        # Greek goes as it is, because escaped it could pass the limit. No header says who we are.
        request = Request(SITE, json.dumps(body, ensure_ascii=False).encode(), {"Content-Type": "application/json"})
        with urlopen(request, timeout=WAIT) as answer:
            if json.load(answer).get("topic") != self.topic:
                raise ValueError("η απάντηση δεν είναι του ntfy")


def channel(db: Path) -> Channel | None:
    """The way to the phone, if it is set up on this computer and `db` is what the recorder writes.

    Any other database, a copy or a made-up day, would tell the phone again all that it already knows.
    """
    if not KEY.exists() or db.resolve() != RECORDER.resolve():
        return None
    topic = KEY.read_text(encoding="utf-8-sig").strip()
    if not re.fullmatch(r"[-_A-Za-z0-9]{16,64}", topic):
        raise ValueError(f"το {KEY.as_posix()} δεν έχει το όνομα ενός θέματος")
    return Ntfy(topic)


def new_key() -> str:
    """Make up a topic and keep it, or raise FileExistsError when there is one already."""
    easy = "23456789abcdefghjkmnpqrstuvwxyz"  # typed once by hand, so nothing that looks like something else
    topic = "-".join("".join(secrets.choice(easy) for _ in range(4)) for _ in range(4))  # 31 ** 16, nobody guesses it
    KEY.parent.mkdir(exist_ok=True)
    with KEY.open("x", encoding="utf-8") as file:
        file.write(f"{topic}\n")
    return topic

import logging
import sys
import time
from pathlib import Path

import pytest

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent / "without_hermes"), str(Path(__file__).parent.parent)]

import standins  # noqa: E402
from altina.hermes import Hermes  # noqa: E402
from altina.pairing import Pairing  # noqa: E402
from altina.store import Store  # noqa: E402
from altina.worker import Worker  # noqa: E402

CODE = standins.CODE
CHAT = ("telegram", "agent:main:telegram:dm:1")


def wait_for(check, seconds=10):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "took too long"
        time.sleep(0.005)


class World:
    """Both stand-ins, and as many workers and pairings over one folder as a test needs."""

    def __init__(self, folder):
        self.folder = folder / "data"
        self.altina, self.hermes = standins.Altina(), standins.Hermes()
        self.store = Store(self.folder)
        self.pairing = self.new_pairing()

    def to_hermes(self):
        return Hermes(lambda: self.hermes.api_key, self.hermes.url)

    def new_pairing(self, second=0.02):
        """As after a restart: nothing in memory. Ten minutes are 12 seconds here, 5 seconds are 0.1."""
        return Pairing(self.store, self.to_hermes(), lambda: "Kim's Hermes",
                       altina=self.altina.url, allow_loopback=True, second=second)

    def worker(self):
        return Worker(Store(self.folder), self.to_hermes(), altina=self.altina.url, allow_loopback=True, second=0.001)

    def say(self, text, chat=CHAT):
        return self.pairing.command(text, chat)

    def connect(self, code=CODE):
        """The whole way: the code, yes in the chat, the number in the app."""
        self.say(code)
        before = self.store.key()
        said = self.say("yes")
        assert self.altina.number_shown() in said
        self.altina.enter_number()
        wait_for(lambda: self.store.key() not in (None, before))
        wait_for(lambda: self.pairing._pending is None)

    def paired(self):
        self.connect()
        return self.worker()

    def once(self, text="Book a table"):
        """Connect, run one task, and give back what Altina has of it."""
        worker = self.paired()
        task_id = self.altina.add(text)
        worker.step()
        return self.altina.tasks[task_id]

    def close(self):
        self.pairing._pending = None  # ends the thread that asks
        self.altina.close()
        self.hermes.close()


@pytest.fixture
def world(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    world = World(tmp_path)
    yield world
    world.close()

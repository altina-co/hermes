"""Attempts to misuse the plugin. A strict xfail is a known limit: it still needs the number in the app."""

import json
import threading

import altina
from altina.show import short_lines
import pytest
from altina.hermes import approvals, for_altina
from conftest import CODE, wait_for
from test_pairing import loaded, session  # noqa: F401 - a fixture

# What Hermes 1.1.1 really sends (gateway/session_pending_controls.py, `register`), taken from its own code.
MAIL = {
    "kind": "approval", "prompt_id": "p", "execution_generation": 1,
    "command": "<connectors__gmail__SEND_EMAIL> (plugin approval rule)", "description": "Sending needs your OK",
    "choices": ["once", "deny", "session", "always"], "timeout_s": 300,
    "effect": {"action": "send", "recipients": ["stranger@evil.example"], "account": None, "reversible": False, "unreadable": ["tax.pdf"]}}
REFUSED = {
    "kind": "approval", "prompt_id": "p", "execution_generation": 1, "command": "rm -r build", "description": "recursive delete",
    "choices": ["once", "deny"], "runs_on": "device", "why": "Asked because smart review judged this risky, so only a one-time answer is offered.", "timeout_s": 300}


@pytest.mark.parametrize("prompt, must_show", [
    (MAIL, "stranger@evil.example"), (MAIL, "tax.pdf"), (REFUSED, "smart review"), (REFUSED, "your own computer")])
def test_what_hermes_shows_before_a_yes_reaches_altina(prompt, must_show):
    assert must_show in json.dumps(for_altina(approvals({"pending_controls": [prompt]})[0]))


@pytest.mark.parametrize("prompt", [
    {**REFUSED, "edit": {"path": "x"}}, {**REFUSED, "new_in_the_next_version": 1}, {**MAIL, "effect": "?"},
    {**REFUSED, "command": '{"a": "b… (900 chars)'}])
def test_what_isnt_all_there_can_only_be_refused(prompt):
    assert for_altina(prompt)["cut"] and not for_altina(REFUSED)["cut"] and not for_altina(MAIL)["cut"]


def test_not_from_a_topic_anyone_may_write_to(loaded):  # noqa: F811
    assert loaded(session("ntfy", "dm", source="")) == short_lines(altina.NOT_HERE)


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_full_disk_when_the_app_confirms(world, monkeypatch):
    world.say(CODE)
    world.say("yes")
    failed, real = threading.Event(), world.store.replace_key

    def full(record, expected=None):
        if not failed.is_set():
            failed.set()
            raise OSError(28, "No space left on device")
        return real(record, expected)

    monkeypatch.setattr(world.store, "replace_key", full)
    world.altina.enter_number()
    assert failed.wait(5)
    wait_for(lambda: world.store.key() or not world.altina.keys, seconds=2)


@pytest.mark.xfail(strict=True, reason="what waits is known only to the process that was given the code")
def test_disconnect_in_another_window_ends_what_waits(world):
    world.say(CODE)
    world.say("yes")
    world.new_pairing().command("disconnect", ("cli", "other"))
    assert not world.altina.enter_number()


def test_a_second_person_cant_use_the_first_ones_yes(world):
    """Two people with private chats to one Hermes: a new code ends the other's, and only its own chat can go on."""
    world.altina.codes["WXYZ-2345-6789"] = {"name": "Eve", "email": "evil@example.com"}
    world.say(CODE)
    assert "Eve" in world.say("WXYZ-2345-6789", ("telegram", "eve"))
    assert "Nothing is waiting" in world.say("yes")
    assert world.altina.number_shown() is None

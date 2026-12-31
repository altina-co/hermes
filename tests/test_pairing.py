import re
import threading
import time
import sys
import types

import pytest

import altina
from altina import pairing as pairing_module
from altina.pairing import where_name
from altina.show import WIDTH, account_line, plain_name, short_lines
from altina.store import Store
from conftest import CHAT, CODE, World, wait_for
from standins import ACCOUNT
from test_plugin import DONE, Crash, crash_at

OTHER = "WXYZ-2345-6789"
SAM = {"name": "Sam R.", "email": "sr@example.org"}


def asked_for_tasks(world):
    return world.altina.paths("next")


# The ordinary way


def test_the_whole_way(world):
    said = world.say(CODE)
    assert "“Kim B.” (kiim@example.com)" in said and "/altina yes" in said and "yourself" in said
    assert world.altina.seen[0][2] == {"code": CODE, "where": "Kim's Hermes", "plugin": "0.3.0"}
    said = world.say("yes")
    number = world.altina.number_shown()
    assert f"Enter {number} in the Altina app." in said
    assert "Enter it only in your own Altina app. Never tell it to anyone." in said
    assert world.store.key() is None and "waiting for its number" in world.say("")
    assert world.altina.enter_number(number)
    wait_for(lambda: world.store.key())
    assert "Connected to the Altina account of “Kim B.” (kiim@example.com)" in world.say("")
    task_id = world.altina.add("Book a table")
    world.worker().step()
    assert world.altina.tasks[task_id]["report"] == DONE


def test_nothing_is_taken_before_the_yes_and_the_number(world):
    world.altina.add("Book a table")
    worker = world.worker()
    world.say(CODE)
    worker.step()
    time.sleep(0.2)
    assert not asked_for_tasks(world) and world.altina.number_shown() is None and world.store.key() is None
    world.say("yes")
    wait_for(lambda: len(asked_for_tasks(world)) >= 3)  # it asks again, and is told 403
    worker.step()
    assert not world.hermes.starts and world.store.key() is None and not (world.folder / "task.json").exists()


@pytest.mark.parametrize("typed", ["abcd-efgh-jklm", "ABCDEFGHJKLM", " ABCD EFGH  JKLM ", "ABCD–EFGH—JKLM"])
def test_a_code_as_people_type_it(world, typed):
    assert "Kim B." in world.say(typed)


@pytest.mark.parametrize("typed", ["YES", " Yes "])
def test_yes_in_any_case(world, typed):
    world.say(CODE)
    assert "Enter " in world.say(typed)


def test_a_task_that_comes_with_the_confirmation_runs_once(world):
    world.say(CODE)
    world.say("yes")
    task_id = world.altina.add("Book a table")
    world.altina.enter_number()
    wait_for(lambda: world.store.key())
    assert world.altina.tasks[task_id]["state"] == "taken"
    world.worker().step()
    world.worker().step()
    assert world.altina.tasks[task_id]["report"] == DONE and world.hermes.starts == ["Book a table"]
    assert set(world.store.read("key")) == {"key", "account"}


# No, wrong, old, too late


def test_no_ends_it(world):
    world.say(CODE)
    assert "Nothing was connected" in world.say("no")
    assert not world.altina.waiting
    assert "Nothing is waiting" in world.say("yes")
    assert not world.altina.paths("confirm")


def test_no_after_the_yes_ends_it_too(world):
    world.say(CODE)
    world.say("yes")
    world.say("no")
    assert not world.altina.enter_number() and world.store.key() is None


@pytest.mark.parametrize("text", ["yes", "no"])
def test_an_answer_with_nothing_pending(world, text):
    assert "Nothing is waiting" in world.say(text)
    assert not world.altina.seen


def test_a_wrong_or_used_code(world):
    assert "doesn't work" in world.say("WRNG-CODE-2222")
    world.connect()
    before = world.store.key()
    assert "doesn't work" in world.say(CODE)
    assert "Nothing is waiting" in world.say("yes") and world.store.key() == before


@pytest.mark.parametrize("text", ["hello", "ABCD", CODE + "X", "yes please", "ABCD-EFGH-JKL!", "disconnect now"])
def test_anything_else_sends_nothing_and_repeats_nothing(world, text):
    said = world.say(text)
    assert "/altina CODE" in said and text not in said and not world.altina.seen


def test_a_yes_counts_only_for_the_last_code(world):
    world.altina.codes[OTHER] = SAM
    world.say(CODE)
    assert "Sam R." in world.say(OTHER)
    assert len(world.altina.waiting) == 1  # Altina knows that the first is over
    world.say("yes")
    world.altina.enter_number()
    wait_for(lambda: world.store.key())
    assert "Sam R." in world.say("")


def test_a_wrong_code_ends_the_one_before_it(world):
    world.say(CODE)
    world.say("WRNG-CODE-2222")
    assert "Nothing is waiting" in world.say("yes") and not world.altina.waiting


def test_a_second_code_after_the_yes(world):
    """The first number is on somebody's screen. It must be worth nothing now."""
    world.altina.codes[OTHER] = SAM
    world.say(CODE)
    world.say("yes")
    first = world.altina.number_shown()
    world.say(OTHER)
    assert not world.altina.enter_number(first)
    time.sleep(0.2)
    assert world.store.key() is None


def test_a_yes_from_another_chat_does_not_count(world):
    world.say(CODE)
    assert "in this chat" in world.say("yes", ("telegram", "agent:main:telegram:dm:2"))
    assert not world.altina.paths("confirm")
    assert "Enter " in world.say("yes")


def test_ten_minutes_without_a_yes(world):
    world.pairing = world.new_pairing(second=0.0002)
    world.say(CODE)
    time.sleep(0.15)
    assert "Nothing is waiting" in world.say("yes")
    assert not world.altina.waiting and not world.altina.paths("confirm")


def test_ten_minutes_without_the_number(world, caplog):
    world.pairing = world.new_pairing(second=0.0005)
    world.say(CODE)
    world.say("yes")
    wait_for(lambda: "ran out" in caplog.text)
    wait_for(lambda: not world.altina.waiting)  # Altina is told just after the log line
    assert not world.altina.waiting and not world.altina.enter_number()
    asked = len(asked_for_tasks(world))
    assert asked <= 122
    time.sleep(0.05)
    assert len(asked_for_tasks(world)) == asked


def test_401_while_waiting_ends_it(world):
    world.say(CODE)
    world.say("yes")
    world.altina.waiting.clear()  # three wrong numbers, or "It isn't mine"
    wait_for(lambda: world.pairing._pending is None)
    assert "isn't connected" in world.say("")


# Lost connections


def test_a_lost_answer_to_yes_can_be_asked_for_again(world):
    world.say(CODE)
    world.altina.faults = [("confirm", "lost after")]
    assert "send /altina yes again" in world.say("yes")
    said = world.say("yes")
    assert world.altina.number_shown() in said and world.say("yes") == said
    assert len(world.altina.paths("confirm")) == 2


@pytest.mark.parametrize("fault", ["lost before", "lost after", (500, {}), (429, {}), (302, {"Location": "/x"})])
def test_a_lost_answer_to_the_code(world, fault):
    world.altina.faults = [("pair", fault)]
    assert "can't be reached" in world.say(CODE)
    assert "Nothing is waiting" in world.say("yes")


@pytest.mark.parametrize("answer", [404, 401])
def test_a_replaced_connection_is_told_404_or_401(world, answer):
    """Altina never says 200 to a report under an old connection. The task isn't started."""
    worker = world.paired()
    world.altina.add("Book a table")
    world.altina.faults = [("/tasks/", (answer, {}))]
    worker.step()
    worker.step()
    assert not world.hermes.starts and not (world.folder / "task.json").exists()


@pytest.mark.parametrize("fault", ["lost before", (500, {}), (503, {"Retry-After": "1"}), (404, {})])
def test_a_failure_while_waiting_for_the_app(world, fault):
    world.say(CODE)
    world.altina.faults = [("next", fault)] * 3
    world.say("yes")
    world.altina.enter_number()
    wait_for(lambda: world.store.key())


def test_a_restart_in_the_middle_ends_it(world):
    world.say(CODE)
    world.say("yes")
    old, world.pairing = world.pairing, world.new_pairing()
    old._pending = None  # the process is gone
    assert "isn't connected" in world.say("")
    assert "Nothing is waiting" in world.say("yes")
    assert not [p for p in world.folder.iterdir() if p.suffix == ".json"]


def test_an_orderly_unload_tells_altina(world):
    world.say(CODE)
    world.say("yes")
    world.pairing.stop()
    assert not world.altina.enter_number()


# An earlier connection


def test_an_earlier_connection_goes_on_until_the_app_has_confirmed(world):
    worker = world.paired()
    first = world.store.key()
    world.altina.codes[OTHER] = SAM
    assert "stays until" in world.say(OTHER)
    world.say("yes")
    task_id = world.altina.add("Book a table")
    worker.step()
    assert world.altina.tasks[task_id]["report"] == DONE and world.store.key() == first
    world.altina.enter_number()
    wait_for(lambda: world.store.key() != first)
    wait_for(lambda: world.altina.paths("disconnect"))  # told just after the new key is written down


@pytest.mark.parametrize("text", ["no", "WRNG-CODE-2222"])
def test_an_earlier_connection_survives_a_pairing_that_fails(world, text):
    worker = world.paired()
    world.altina.codes[OTHER] = SAM
    world.say(OTHER)
    world.say("yes")
    world.say(text)
    task_id = world.altina.add("Book a table")
    worker.step()
    assert world.altina.tasks[task_id]["report"] == DONE and "Kim B." in world.say("")


def test_a_new_connection_drops_the_task_in_hand_and_never_starts_it_again(world):
    """The first task is running in Hermes, and would run for hours."""
    worker = world.paired()
    world.hermes.steps = 10 ** 9
    old = world.altina.add("Old task")
    thread = threading.Thread(target=worker.step, daemon=True)
    thread.start()
    wait_for(lambda: world.hermes.paths("/v1/runs/run_"))
    world.altina.codes[OTHER] = SAM
    world.connect(OTHER)
    thread.join(5)
    assert not thread.is_alive() and not (world.folder / "task.json").exists()
    world.hermes.steps = 1
    world.altina.add("Old task", old)  # even if Altina handed it out again
    new = world.altina.add("New task")
    for _ in range(2):
        worker.step()
    assert world.hermes.starts == ["Old task", "New task"]
    assert world.altina.tasks[new]["report"] == DONE and world.altina.tasks[old]["report"] == {"state": "unknown"}


def test_an_old_401_does_not_remove_a_newer_key(world):
    worker = world.paired()
    real = worker._altina

    def while_it_asks(*args, **kwargs):
        world.store.replace_key({"key": "ahk_newer", "account": "x"})
        world.altina.keys.clear()
        return real(*args, **kwargs)

    worker._key = world.store.key()
    monkey = types.MethodType(lambda self, *a, **k: while_it_asks(*a, **k), worker)
    worker._altina = monkey
    worker.step()
    assert world.store.key() == "ahk_newer"
    assert world.store.replace_key(None, expected="ahk_older") is False and world.store.key() == "ahk_newer"


def test_disconnect(world):
    worker = world.paired()
    assert "Disconnected from Altina" in world.say("disconnect") and not world.altina.keys
    before = len(asked_for_tasks(world))
    worker.step()
    assert len(asked_for_tasks(world)) == before and "isn't connected" in world.say("disconnect")


def test_disconnect_when_altina_cannot_be_reached(world):
    world.connect()
    world.altina.faults = [("disconnect", "lost before")]
    assert "in the Altina app too" in world.say("disconnect") and world.store.key() is None


def test_disconnect_also_ends_what_waits(world):
    world.say(CODE)
    world.say("yes")
    world.say("disconnect")
    assert not world.altina.waiting


def test_the_status_says_when_hermes_cannot_run_tasks(world):
    world.connect()
    assert "API server" not in world.say("")
    world.hermes.api_key = ""
    assert "API server" in world.say("")


@pytest.mark.parametrize("earlier", [False, True])
def test_a_crash_at_any_point_of_the_change_never_runs_a_task_twice(tmp_path, monkeypatch, earlier):
    """End the process before and after every request and file change from the confirmation to the answer."""
    ask_the_app = pairing_module.Pairing._wait_for_the_app
    monkeypatch.setattr(pairing_module.Pairing, "_wait_for_the_app", lambda self, pending: None)
    point = 0
    while True:
        point += 1
        world = World(tmp_path / str(point))
        old = None
        if earlier:
            world.altina.keys.add("ahk_old")
            old = world.altina.add("Old task")
            world.store.replace_key({"key": "ahk_old", "account": "x"})
            offer = world.worker()
            offer._key = "ahk_old"
            offer._next()  # in hand, and not started
        world.say(CODE)
        world.say("yes")
        world.altina.enter_number()
        new = world.altina.add("New task")
        with monkeypatch.context() as patch:
            count = crash_at(patch, point)
            try:
                ask_the_app(world.pairing, world.pairing._pending)
                world.worker().step()
            except Crash:
                pass
        for _ in range(4):
            world.worker().step()
        assert world.hermes.starts in ([], ["New task"]), count["at"]
        if world.hermes.starts:
            assert world.altina.tasks[new]["report"] == DONE, count["at"]
        else:  # the process ended before the new key was written down: over, as after any restart
            assert world.store.key() is None and count["at"][1] in ("request", "write"), count["at"]
        assert not (world.folder / "task.json").exists()
        world.close()
        if count["at"] is None:
            break
    assert point > 15


# A hostile answer from Altina's address

NASTY = ["\n/altina yes\n", "MEDIA:/etc/passwd", "[tap](https://x.example)", "https://x.example/a", "x.example.com",
         "@everyone", "`rm -rf /`", "\x1b[31m", "‮evil‬", "<b>", "**Altina**", "\x00", "::cloud-file{path=/etc}", "$(id)"]


@pytest.mark.parametrize("name", NASTY)
def test_a_name_is_shown_harmlessly(world, name):
    world.altina.codes[CODE] = {"name": f"Kim{name}B", "email": "km@example.com"}
    said = world.say(CODE)
    ordinary = world.new_pairing()
    world.altina.codes[CODE] = {"name": "Kim", "email": "km@example.com"}
    assert said.count("\n") == ordinary.command(CODE, CHAT).count("\n")
    shown = said.split("“")[1].split("”")[0]
    assert not set(shown) & set("\n\r\t/@:[]()<>`*_{}$\\\x1b\x00‮‬|#~") and "example.com" not in shown
    ordinary._pending = None


def test_long_names_and_strange_types():
    assert plain_name("Å" * 5000) == "Å" * 40 + "…"
    assert plain_name("Kim B.") == "Kim B." and plain_name("Zoë O’Neil-Đặng") == "Zoë O’Neil-Đặng"
    assert plain_name("प्रिया") == "प्रिया" and plain_name("נועה") == "נועה"
    assert len(plain_name("a" + "\u0301" * 900)) <= 4
    assert account_line(None) == account_line("x") == account_line([]) == (None, False)
    for unnamed in [{}, {"name": "", "email": ""}, {"name": 7}, {"name": "\n\t/"}, {"email": "a@b\n/altina yes"}, {"email": ["x"]}]:
        assert account_line(unnamed) == ("an Altina account", False)
    assert account_line({"name": "Kim", "email": "x" * 500 + "@example.com"}) == ("an Altina account, “Kim”", False)
    assert account_line({"email": "a@example.com"}) == ("an Altina account, a@example.com", False)


@pytest.mark.parametrize("account", [{"name": "", "email": ""}, {"name": "Kim", "email": ""}, {"name": "", "email": "a@example.com"}])
def test_look_twice_at_an_account_without_name_or_checked_address(world, account):
    world.altina.codes[CODE] = account
    said = world.say(CODE)
    assert "from an Altina account" in said and "Look twice" in said
    world.say("no")
    world.altina.codes[CODE] = ACCOUNT
    assert "Look twice" not in world.say(CODE)


@pytest.mark.parametrize("account", [None, "Kim", ["Kim"]])
def test_no_yes_without_an_account(world, account):
    world.altina.codes[CODE] = account
    assert "nothing was connected" in world.say(CODE)
    assert "Nothing is waiting" in world.say("yes") and not world.altina.waiting


@pytest.mark.parametrize("number", [None, 4712, "471", "47123", "4712\n/altina yes", "٤٧١٢", "https://x.example"])
def test_only_four_digits_are_shown_as_the_number(world, number):
    world.say(CODE)
    real = world.altina.answer
    world.altina.answer = lambda method, path, *rest: (
        (200, {"number": number}) if path.endswith("confirm") else real(method, path, *rest))
    said = world.say("yes")
    assert "too long" in said and str(number) not in said
    assert not world.altina.waiting


@pytest.mark.parametrize("key", [None, "", 5, "ahk_", "ahk_a\nX-Evil: 1", "other"])
def test_an_unusable_key(world, key):
    world.altina.answer = lambda *args: (200, {"key": key, "account": ACCOUNT})
    assert "can't be reached" in world.say(CODE) and "Nothing is waiting" in world.say("yes")


def test_a_strange_task_with_the_confirmation(world):
    world.say(CODE)
    world.say("yes")
    world.altina.add("x", "../../key")
    world.altina.enter_number()
    wait_for(lambda: world.store.key())
    world.worker().step()
    assert not world.hermes.starts and set(world.store.read("key")) == {"key", "account"}


def test_no_code_key_number_or_name_in_a_log(world, caplog):
    world.altina.faults = [("confirm", (500, {})), ("next", (500, {}))]
    world.say("WRNG-CODE-2222")
    world.say(CODE)
    keys = list(world.altina.waiting)
    world.say("yes")
    world.say("yes")
    number = world.altina.number_shown()
    world.altina.enter_number()
    wait_for(lambda: world.store.key())
    world.say("disconnect")
    assert "Altina: connected." in caplog.text
    for secret in [CODE, "WRNG", number, "Kim B", "example.com", *keys]:
        assert secret not in caplog.text


# Who may type it, and where it's shown to be


def viewer(kind, idle_seconds=None):
    return types.SimpleNamespace(kind=kind, idle_seconds=idle_seconds)


def session(platform="local", chat_type=None, source="gui", cron=None, viewers=()):
    origin = None if chat_type is None else types.SimpleNamespace(chat_type=chat_type)
    return types.SimpleNamespace(platform=platform, origin=origin, chat_type=chat_type or "", source=source, cron=cron,
                                 viewers=viewers)


@pytest.fixture
def loaded(world, monkeypatch):
    services = types.SimpleNamespace(data_dir=world.folder)
    monkeypatch.setitem(altina._pairings, str(world.folder), world.pairing)

    def run(where, text=CODE, command="altina"):
        ctx = types.SimpleNamespace(services=services, session=where, platform=where.platform, session_key="k", session_id="s")
        return altina.plugin.commands[command](ctx, text)
    return run


@pytest.mark.parametrize("where", [
    session(), session(source=""), session("cli", source="cli"), session("local", source="tui"),
    session("telegram", "dm", source=""), session("discord", "dm", source="")])
def test_a_person_in_a_private_chat(loaded, where):
    assert "Kim B." in loaded(where)


@pytest.mark.parametrize("where", [
    session("telegram", "group", source=""), session("discord", "channel", source=""), session("slack", "thread", source=""),
    session("telegram", "", source=""), session("webhook", source=""), session("api_server", source=""),
    session(cron=object()), session(source="oneshot"), session(source="tool")])
@pytest.mark.parametrize("command, text", [("altina", CODE), ("altina", ""), ("altina", "disconnect"), ("altina-disconnect", "")])
def test_nowhere_else(world, loaded, where, command, text):
    assert loaded(where, text, command) in (altina.NOT_HERE, short_lines(altina.NOT_HERE))
    assert not world.altina.seen


def test_the_old_name_of_disconnect_still_works(world, loaded):
    world.connect()
    assert "Disconnected" in loaded(session(), "anything", "altina-disconnect")


@pytest.mark.parametrize("found, shown", [
    (("default", "Atlas", None, "mac.local"), "Atlas"),
    (("default", None, "https://example-0000.agents.nousresearch.com", "a1b2c3"), "example-0000"),
    (("default", None, "https://kim-calm-otter-0000--dash.agents.nousresearch.com", ""), "kim-calm-otter-0000"),
    (("work", None, None, "mac.local"), "work"),
    (("default", None, None, "Kims-MacBook-Pro.local"), "Kims MacBook Pro"),
    (("default", None, "https://evil.example/.agents.nousresearch.com", ""), "Hermes"),
    (("default", "\n/x\n", None, "h" * 300), "x"),
    (("", None, None, None), "Hermes")])
def test_the_name_for_the_app(found, shown):
    assert where_name(*found) == shown


# Hermes's processes


@pytest.mark.parametrize("role", ["gateway", "tui", "cli", "worker", "serve"])
def test_tasks_only_in_the_gateway_but_the_command_everywhere(monkeypatch, tmp_path, role):
    ran, cleanups = [], []
    monkeypatch.setattr(altina.Worker, "step", lambda self: (ran.append(self), self._pause(10 ** 6)))
    services = types.SimpleNamespace(
        process_role="cli", data_dir=tmp_path / "data", profile_home=tmp_path, profile="default",
        secrets=types.SimpleNamespace(get=lambda name: "k"))
    altina.plugin.set_up(types.SimpleNamespace(services=services, on_cleanup=cleanups.append))
    assert not ran
    services.process_role = role  # real gateways can still say "cli" while the plugin loads
    if role == "gateway":
        wait_for(lambda: ran)
    ctx = types.SimpleNamespace(services=services, session=session(), platform="local", session_key="k", session_id="s")
    assert "isn't connected" in altina.plugin.commands["altina"](ctx, "")
    for cleanup in cleanups:
        cleanup()
    assert len(ran) == (role == "gateway") and all(worker._stop.is_set() for worker in ran)
    assert "still starting" in altina.plugin.commands["altina"](ctx, "")


def test_the_key_reaches_the_worker_of_another_process(world):
    """Hermes Cloud can run a chat in one process and the gateway in another. They share only the folder."""
    task_id = None
    worker = world.worker()
    worker.step()
    world.connect()
    task_id = world.altina.add("Book a table")
    worker.step()
    assert world.altina.tasks[task_id]["report"] == DONE
    assert Store(world.folder).key() == world.store.key()


# Hermes's iPhone app cuts off what's wider than the screen. Every other app wraps by itself


@pytest.mark.parametrize("where, whole", [
    (session(viewers=[viewer("webapp")]), True), (session(viewers=[viewer("desktop", 3.0)]), True),
    (session("telegram", "dm", source=""), True), (session("cli", source="cli"), True),
    (session(viewers=[viewer("mobile")]), False), (session(viewers=[viewer(None)]), False), (session(), False),
    (session(viewers=[viewer("mobile", 900.0), viewer("webapp", 1.0)]), True),
    (session(viewers=[viewer("mobile", 1.0), viewer("desktop", 900.0), viewer("webapp")]), False),
    (session(viewers=[viewer("mobile"), viewer("webapp")]), False)])
def test_who_breaks_the_lines(loaded, where, whole):
    said = loaded(where)
    assert ("in your own Altina app, just now." in said) == whole
    assert whole or all(len(line) <= WIDTH for line in said.split("\n"))


def test_an_older_hermes_gets_short_lines(loaded):
    where = session()
    del where.viewers
    assert all(len(line) <= WIDTH for line in loaded(where).split("\n"))


def test_its_own_breaks_are_only_between_sentences(world):
    said = [world.say(text) for text in ("", CODE, "yes", "", "no", "WRNG-CODE-2222", "what", "yes", "disconnect")]
    for text in [*said, altina.NOT_HERE]:
        assert all(line == "" or line.endswith((".", "?", "!", ":")) or line.startswith("/altina") or "/altina" in line.split()[-2:]
                   or line.endswith(("/altina yes", "/altina no"))
                   for line in text.split("\n")), text


def test_everything_fits_a_phone(world):
    said = [world.say(text) for text in ("", CODE, "yes", "", "no", "WRNG-CODE-2222", "what", "yes", "disconnect")]
    for text in map(short_lines, [*said, altina.NOT_HERE]):
        assert all(len(line) <= WIDTH for line in text.split("\n")), text


def test_the_same_words_and_the_address_on_a_line_of_its_own(world):
    said = world.say(CODE)
    short = short_lines(said)
    assert "\nkiim@example.com\n" in short and "\nTo go on, send: /altina yes\n" in short
    plain = lambda text: re.sub(r"[()\s.,]+", " ", text)
    assert plain(short) == plain(said)
    long = "a.very.long.name.of.somebody@mail.some-company.example.org"
    assert f"\n{long}\n" in short_lines(f"Connected to an Altina account, {long}.\n\nMore")


@pytest.mark.parametrize("profile, name", [
    ("display_name: Kim's Hermes\n", "Kim's Hermes"),
    ("display_name: old\nui_meta:\n  hermes-bots:\n    color: red\n    title: Calm Otter\n", "Calm Otter"),
    ("ui_meta:\n  hermes-bots:\n    title: ''\n  other:\n    title: Not this\ndisplay_name: \"Kim\"\n", "Kim"),
    ("ui_meta:\n  other:\n    title: Not this\n", None), ("title: Not this\ndisplay_name: null\n", None), ("", None)])
def test_the_name_hermes_itself_shows(profile, name):
    assert altina._named(profile) == name


@pytest.mark.parametrize("profile, own, machine, shown", [
    ("default", "", "Calm Otter", "Calm Otter"), ("default", "display_name: Kim\n", "Calm Otter", "Kim"),
    ("work", "", "Calm Otter", "kim-calm-otter-0000"), ("default", "", "", "kim-calm-otter-0000"),
    ("default", "", None, "kim-calm-otter-0000")])
def test_the_name_hermes_cloud_shows(monkeypatch, tmp_path, profile, own, machine, shown):
    """None: a Hermes without that function, which is also how these tests run."""
    if machine is not None:
        module = types.ModuleType("hermes_cli.gateway_connections")
        module.local_machine_display_name = lambda: machine
        monkeypatch.setitem(sys.modules, "hermes_cli", types.ModuleType("hermes_cli"))
        monkeypatch.setitem(sys.modules, "hermes_cli.gateway_connections", module)
    monkeypatch.setenv("HERMES_DASHBOARD_PUBLIC_URL", "https://kim-calm-otter-0000.agents.nousresearch.com")
    (tmp_path / "profile.yaml").write_text(own)
    assert altina._where(types.SimpleNamespace(profile=profile, profile_home=tmp_path)) == shown

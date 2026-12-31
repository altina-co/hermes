import json
import logging
import stat
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

import pytest

import altina
from altina import store as store_module
from altina import wire, worker as worker_module
from altina.hermes import request_id
from altina.store import Store
from altina.worker import Backoff, Worker
from conftest import CODE, World, wait_for

DONE = {"state": "done", "answer": "It's done."}


# The ordinary way


def test_a_task_runs_once_and_its_answer_comes_back(world):
    task = world.once("Book a table")
    assert task["report"] == DONE
    assert world.hermes.starts == ["Book a table"]
    # The first asks whether the task still stands.
    assert world.altina.reports == [{"state": "running"}, {"state": "running"}, DONE]
    assert not (world.folder / "task.json").exists()


def test_tasks_go_one_after_another(world):
    worker = world.paired()
    ids = [world.altina.add(f"task {n}") for n in range(3)]
    for _ in ids:
        worker.step()
    assert world.hermes.starts == ["task 0", "task 1", "task 2"]
    assert all(world.altina.tasks[i]["state"] == "done" for i in ids)


def test_a_long_answer_is_cut(world):
    world.hermes.output = "é" * 9000
    assert world.once()["report"]["answer"] == "é" * 4000


@pytest.mark.parametrize("end, report", [
    ("failed", {"state": "failed", "reason": "error"}),
    ("cancelled", {"state": "failed", "reason": "canceled"}),
    ("interrupted", {"state": "unknown"}),
    ("unknown", {"state": "unknown"}),
])
def test_other_endings(world, end, report):
    world.hermes.end = end
    assert world.once()["report"] == report
    assert len(world.hermes.starts) == 1


def test_a_run_hermes_refuses(world):
    world.hermes.faults = [("/v1/runs", (400, {}))]
    assert world.once()["report"] == {"state": "failed", "reason": "refused"}


@pytest.mark.parametrize("broken", ["no key", "not durable", "offline"])
def test_no_task_is_taken_while_hermes_cannot_run_one(world, broken):
    worker = world.paired()
    world.altina.add("Book a table")
    if broken == "no key":
        world.hermes.api_key = ""
    elif broken == "not durable":
        world.hermes.durable = False
    else:
        world.hermes.faults = [("capabilities", "lost before")]
    worker.step()
    assert not [s for s in world.altina.paths("next") if s[2]["wait"]] and not world.hermes.starts


# Restarts


class Crash(BaseException):
    """The process ends here. Not an Exception, so no handler in the plugin sees it."""


def crash_at(monkeypatch, point):
    """End the process before or after the point-th request or file change. Returns the counter."""
    count = {"n": 0, "at": None}

    def wrap(name, real):
        def wrapped(*args, **kwargs):
            def tick(when):
                count["n"] += 1
                if count["n"] == point:
                    count["at"] = (when, name, args)
                    raise Crash
            tick("before")
            result = real(*args, **kwargs)
            tick("after")
            return result
        return wrapped

    monkeypatch.setattr(store_module.Store, "write", wrap("write", Store.write))
    monkeypatch.setattr(store_module.Store, "delete", wrap("delete", Store.delete))
    monkeypatch.setattr("altina.hermes.request", wrap("request", wire.request))
    monkeypatch.setattr(worker_module, "request", wrap("request", wire.request))
    monkeypatch.setattr("altina.pairing.request", wrap("request", wire.request))
    return count


@pytest.mark.parametrize("approval", [None, {}])
def test_a_crash_at_any_point_never_starts_a_task_twice(tmp_path, monkeypatch, approval):
    """Crash before and after every single request and file change, then start the plugin again."""
    point, lost = 0, 0
    while True:
        point += 1
        world = World(tmp_path / str(point))
        world.hermes.approval = approval
        worker = world.paired()
        task_id = world.altina.add("Book a table")
        world.altina.tasks[task_id]["decisions"] = [{"request_id": "3:prompt-1", "choice": "once"}]
        with monkeypatch.context() as patch:
            count = crash_at(patch, point)
            try:
                worker.step()
            except Crash:
                pass
        if count["at"] is None:
            world.close()
            break  # past the last point: every one has been tried
        after = world.worker()
        for _ in range(3):
            after.step()
        task = world.altina.tasks[task_id]
        if task["report"] is None:
            # The one gap: Altina handed the task over, and it was never written down here.
            lost += 1
            assert world.hermes.starts == [] and task["state"] == "taken"
        else:
            assert task["report"] == DONE, count["at"]
            assert world.hermes.starts == ["Book a table"], count["at"]
            assert world.hermes.choices == ([] if approval is None else ["once"]), count["at"]
        world.close()
    assert point > 20
    assert lost == 2  # after "next" answered, and before the file was written


def interrupted(world, monkeypatch, after):
    """A worker that crashed right after the given request."""
    worker = world.paired()
    task_id = world.altina.add("Book a table")
    real = wire.request

    def request(base, method, path, *args, **kwargs):
        reply = real(base, method, path, *args, **kwargs)
        if after(method, path):
            raise Crash
        return reply

    with monkeypatch.context() as patch:
        patch.setattr("altina.hermes.request", request)
        with pytest.raises(Crash):
            worker.step()
    return task_id


def test_hermes_restarted_in_the_middle_of_a_run(world, monkeypatch):
    task_id = interrupted(world, monkeypatch, lambda method, path: "/v1/runs/run_" in path)
    world.hermes.restart()
    world.worker().step()
    assert world.altina.tasks[task_id]["report"] == {"state": "unknown"}
    assert len(world.hermes.starts) == 1


def test_a_run_found_cancelled_after_a_restart_is_unknown(world, monkeypatch):
    task_id = interrupted(world, monkeypatch, lambda method, path: "/v1/runs/run_" in path)
    world.hermes.end = "cancelled"
    world.worker().step()
    assert world.altina.tasks[task_id]["report"] == {"state": "unknown"}


@pytest.mark.parametrize("change", ["api key", "a day"])
def test_an_uncertain_start_is_not_repeated_when_hermes_may_have_forgotten_it(world, monkeypatch, change):
    task_id = interrupted(world, monkeypatch, lambda method, path: path == "/v1/runs")
    if change == "api key":
        world.hermes.api_key = "another-local-key-0123456789"
        world.hermes.by_key.clear()
    else:
        now = time.time()
        monkeypatch.setattr(worker_module.time, "time", lambda: now + 24 * 3600)
    world.worker().step()
    assert world.altina.tasks[task_id]["report"] == {"state": "unknown"}
    assert len(world.hermes.starts) == 1


def test_a_run_hermes_forgot_is_unknown(world, monkeypatch):
    task_id = interrupted(world, monkeypatch, lambda method, path: "/v1/runs/run_" in path)
    world.hermes.runs.clear()
    world.worker().step()
    assert world.altina.tasks[task_id]["report"] == {"state": "unknown"}
    assert len(world.hermes.starts) == 1


# Lost connections and repeats


@pytest.mark.parametrize("fault", ["lost before", "lost after", (500, {}), (503, {"Retry-After": "1"}),
                                   (429, {"Retry-After": "1"})])
@pytest.mark.parametrize("server, part", [
    ("altina", "/tasks/"), ("hermes", "/v1/runs"), ("hermes", "/v1/runs/run_"), ("hermes", "/approval")])
def test_a_failure_at_any_step_is_tried_again(world, server, part, fault):
    world.hermes.approval = {}
    worker = world.paired()
    task_id = world.altina.add("Book a table")
    world.altina.tasks[task_id]["decisions"] = [{"request_id": "3:prompt-1", "choice": "once"}]
    getattr(world, server).faults = [(part, fault)] * 3
    worker.step()
    assert world.altina.tasks[task_id]["report"] == DONE
    assert world.hermes.starts == ["Book a table"]
    assert world.hermes.choices == ["once"]


def test_a_lost_final_answer_is_sent_again(world):
    worker = world.paired()
    task_id = world.altina.add("Book a table")
    world.hermes.steps = 1  # so the first report is the final one
    world.altina.faults = [("/tasks/", "lost after")] * 2
    worker.step()
    assert world.altina.reports == [{"state": "running"}] * 3 + [DONE]
    assert world.altina.tasks[task_id]["state"] == "done"


@pytest.mark.parametrize("hours, disconnected", [(0, True), (22, False)])
def test_a_task_that_no_longer_stands_is_not_started(world, monkeypatch, hours, disconnected):
    """Hermes was busy when the task came. By the time it isn't, the person has disconnected, or a day has gone."""
    worker = world.paired()
    world.altina.add("Book a table")
    world.hermes.faults = [("/v1/runs", (503, {}))]
    now, real = time.time(), worker._hermes.start

    def start(*args):
        reply = real(*args)
        if disconnected:
            world.altina.keys.clear()
        monkeypatch.setattr(worker_module.time, "time", lambda: now + hours * 3600)
        return reply

    worker._hermes.start = start
    worker.step()
    assert world.hermes.starts == []


def test_an_answer_altina_cannot_take_does_not_hold_up_the_next(world):
    worker = world.paired()
    first, second = world.altina.add("One"), world.altina.add("Two")
    world.hermes.steps = 1
    refuse = world.altina.answer

    def answer(method, path, headers, body):
        if first in path and body["state"] == "done":
            return 400, {"error": "invalid_request"}
        return refuse(method, path, headers, body)

    world.altina.answer = answer
    worker.step()
    worker.step()
    assert world.altina.tasks[first]["state"] == "unknown" and world.altina.tasks[second]["state"] == "done"


def test_a_question_altina_refuses_is_not_asked_again_and_again(world):
    worker = world.paired()
    task_id = world.altina.add("Book a table")
    world.altina.faults = [("/tasks/", (400, {}))]
    worker.step()
    assert world.hermes.starts == [] and world.altina.tasks[task_id]["state"] == "failed"
    assert len(world.altina.paths("/tasks/")) == 2


def test_offline_then_back(world):
    worker = world.paired()
    task_id = world.altina.add("Book a table")
    world.altina.faults = [("next", "lost before")] * 5
    for _ in range(6):
        worker.step()
    assert world.altina.tasks[task_id]["report"] == DONE


def test_the_same_task_delivered_again_is_not_started(world):
    worker = world.paired()
    task_id = world.altina.add("Book a table")
    worker.step()
    world.altina.add("Book a table", task_id)
    world.worker().step()
    assert world.hermes.starts == ["Book a table"]
    assert world.altina.tasks[task_id]["report"] == {"state": "unknown"}


def test_a_task_altina_no_longer_knows_is_forgotten(world):
    worker = world.paired()
    task_id = world.altina.add("Book a table")
    world.altina.faults = [("/tasks/", (404, {}))]
    worker.step()
    assert not (world.folder / "task.json").exists()
    assert len(world.altina.paths(task_id)) == 1


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_redirects_are_not_followed(world, status):
    worker = world.paired()
    world.altina.faults = [("next", (status, {"Location": f"{world.hermes.url}/stolen"}))]
    worker.step()
    assert not world.hermes.paths("stolen")


def test_waiting_times(monkeypatch):
    monkeypatch.setattr(worker_module.random, "uniform", lambda low, high: low)
    waits = []
    backoff = Backoff(waits.append)
    for _ in range(8):
        backoff.wait()
    assert waits == [1, 2, 4, 8, 16, 32, 60, 60]
    backoff.wait(wire.Reply(429, {}, 90.0))
    backoff.reset()
    backoff.wait(wire.Reply(500, {}, 90.0))
    assert waits[8:] == [90, 1]


# Approvals


@pytest.mark.parametrize("choice", ["once", "deny"])
def test_an_approval_is_reported_and_the_tap_passed_on(world, choice):
    world.hermes.approval = {}
    worker = world.paired()
    task_id = world.altina.add("Tidy my notes")
    world.altina.tasks[task_id]["decisions"] = [
        {"request_id": "3:prompt-1", "choice": "always"},
        {"request_id": "another", "choice": "once"},
        {"request_id": "3:prompt-1", "choice": choice}]
    worker.step()
    assert world.hermes.choices == [choice]
    assert len(world.hermes.paths("/approval")) == 1
    assert world.altina.reports[1] == {"state": "waiting_for_approval", "approvals": [{
        "request_id": "3:prompt-1", "command": "rm notes.txt",
        "description": "Delete a file", "cut": False, "expires_in": 290}]}
    assert world.altina.tasks[task_id]["report"] == DONE


def test_an_approval_nobody_answers_expires(world):
    world.hermes.approval = {"deadline_at": time.time() + 0.2}
    task = world.once("Tidy my notes")
    assert task["report"] == DONE
    assert world.hermes.choices == [] and not world.hermes.paths("/approval")


def test_a_yes_does_not_fit_the_same_prompt_of_a_later_run(world):
    worker = world.paired()
    worker._hermes.answer_approval = lambda *args: pytest.fail("passed on")
    prompt = {"prompt_id": "prompt-1", "execution_generation": 4}
    worker._pass_on({"run": "r"}, [prompt], [{"request_id": r, "choice": "once"} for r in ("3:prompt-1", "prompt-1")])
    assert request_id(prompt) == "4:prompt-1"
    for odd in ("x" * 500, "a\nb", "é"):
        name = request_id({"prompt_id": odd, "execution_generation": 4})
        assert len(name) == 64 and name != request_id({"prompt_id": odd, "execution_generation": 5})


def test_a_tap_after_the_deadline_changes_nothing(world):
    world.hermes.approval = {}
    worker = world.paired()
    task_id = world.altina.add("Tidy my notes")
    world.altina.tasks[task_id]["decisions"] = [{"request_id": "3:prompt-1", "choice": "once"}]
    world.hermes.faults = [("/approval", (409, {}))] * 2  # Hermes: no longer pending
    worker.step()
    assert world.altina.tasks[task_id]["report"] == DONE


def test_an_approval_the_runs_api_cannot_allow_is_not_shown(world):
    world.hermes.approval = {"jobs": [{"index": 1}], "deadline_at": time.time() + 0.2}
    world.once("Every morning, send me the news")
    assert all(r["state"] != "waiting_for_approval" for r in world.altina.reports)


# Questions in the middle of a run


def test_a_question_reaches_altina_and_the_answer_goes_into_the_same_run(world):
    world.hermes.question = {"choices": ["Lisbon", "Porto"]}
    world.altina.given = {"request_id": "3:clarify-1", "answer": "Lisbon"}
    task = world.once("Write a poem about a city, and ask me which")
    assert world.hermes.answers == ["Lisbon"] and len(world.hermes.starts) == 1
    assert {"state": "waiting_for_answer", "question": {
        "request_id": "3:clarify-1", "question": "Which city?", "choices": ["Lisbon", "Porto"], "expires_in": 88}} in world.altina.reports
    assert task["report"] == DONE


@pytest.mark.parametrize("given", [None, {"request_id": "2:clarify-1", "answer": "Lisbon"}, {"request_id": "3:clarify-1", "answer": 7}, "Lisbon"])
def test_a_question_nobody_answers(world, given):
    world.hermes.question = {"deadline_at": time.time() + 0.2}
    world.altina.given = given
    assert world.once("Write a poem about a city")["report"] == DONE
    assert world.hermes.answers == [] and not world.hermes.paths("/clarify")


def test_an_altina_that_does_not_know_questions(world):
    world.hermes.question = {"deadline_at": time.time() + 0.2}
    world.altina.knows_questions = False
    assert world.once("Write a poem about a city")["report"] == DONE
    asked = [body for _, path, body in ((s[0], s[1], s[2]) for s in world.altina.seen) if isinstance(body, dict) and body.get("state") == "waiting_for_answer"]
    assert len(asked) == 1  # and not every two seconds


def test_an_answer_hermes_no_longer_takes(world):
    world.hermes.question = {"deadline_at": time.time() + 0.2}
    world.altina.given = {"request_id": "3:clarify-1", "answer": "Lisbon"}
    world.hermes.faults = [("/clarify", (409, {}))] * 50
    assert world.once("Write a poem about a city")["report"] == DONE
    assert world.hermes.answers == []


# Keys


def test_the_key_file_is_the_owners_only(world):
    world.once()
    modes = {p.name: stat.S_IMODE(p.stat().st_mode) for p in world.folder.iterdir()}
    assert "key.json" in modes and set(modes.values()) == {0o600}
    assert stat.S_IMODE(world.folder.stat().st_mode) == 0o700


def test_401_stops_the_polling_until_a_new_code(world, caplog):
    worker = world.paired()
    world.altina.keys.clear()
    for _ in range(4):
        worker.step()
    assert len([s for s in world.altina.paths("next") if s[2]["wait"]]) == 1
    assert "Get a new code" in caplog.text
    assert not (world.folder / "key.json").exists()
    world.altina.codes["NEWC-ODE2-3456"] = {"name": "Kim B.", "email": "km@example.com"}
    world.connect("NEWC-ODE2-3456")
    task_id = world.altina.add("Book a table")
    worker.step()
    assert world.altina.tasks[task_id]["report"] == DONE


def test_401_in_the_middle_of_a_task(world):
    worker = world.paired()
    world.altina.add("Book a table")
    world.altina.faults = [("/tasks/", (401, {}))]
    worker.step()
    worker.step()
    assert not (world.folder / "task.json").exists()
    assert len(world.altina.paths("/tasks/")) == 1


def test_only_altinas_address(world):
    for url in ["https://mcp.altina.co.example.com", "http://mcp.altina.co", "https://mcp.altina.co@example.com",
                "https://example.com", "https://mcp.altina.co:444", "https://mcp.altina.co/x", world.altina.url]:
        with pytest.raises(ValueError):
            Worker(None, None, altina=url)
    for url in ["http://10.0.0.1", "http://localhost:1", "http://127.0.0.1@example.com", "https://example.com"]:
        with pytest.raises(ValueError):
            wire.altina_address(url, allow_loopback=True)
    assert wire.altina_address("https://mcp.altina.co") == wire.ALTINA


# Nothing secret in logs or errors


def test_nothing_secret_is_logged(world, caplog):
    world.hermes.approval = {}
    world.hermes.output = "SECRET ANSWER"
    worker = world.paired()
    key = next(iter(world.altina.keys))
    world.altina.add("SECRET TASK")
    world.altina.faults = [("/tasks/", "lost after"), ("/tasks/", (500, {}))]
    world.hermes.faults = [("/v1/runs", (503, {}))]
    world.altina.tasks[next(iter(world.altina.tasks))]["decisions"] = [
        {"request_id": "3:prompt-1", "choice": "once"}]
    worker.step()
    assert world.altina.reports[-1]["answer"] == "SECRET ANSWER"
    # An unexpected error whose own text is a secret.
    worker._store.read = lambda name: (_ for _ in ()).throw(RuntimeError("SECRET CODE"))
    thread = threading.Thread(target=worker.run, daemon=True)
    thread.start()
    wait_for(lambda: "RuntimeError" in caplog.text)
    worker.stop()
    thread.join(5)
    assert not thread.is_alive()
    for secret in [key, CODE, "SECRET", "rm notes.txt", world.hermes.api_key]:
        assert secret not in caplog.text


def test_an_error_does_not_carry_the_key(world):
    key = "ahk_" + "0123456789" + "\n"  # http.client quotes a header it refuses
    with pytest.raises(wire.NoAnswer) as error:
        wire.request(world.altina.url, "POST", "/x", key=key, body={})
    assert "ahk_0123456789" not in "".join(traceback.format_exception(error.value))


# Processes

POLLER = """
import sys
sys.path[:0] = sys.argv[1].split(":")
from altina.hermes import Hermes
from altina.store import Store
from altina.worker import Worker
Worker(Store(sys.argv[2]), Hermes(lambda: sys.argv[4], sys.argv[5]),
       altina=sys.argv[3], allow_loopback=True, second=0.005).run()
"""


def test_two_processes_poll_as_one(world):
    world.paired()
    folders = [str(Path(altina.__file__).parent.parent), str(Path(__file__).parent), str(Path(__file__).parent / "without_hermes")]
    args = [sys.executable, "-c", POLLER, ":".join(folders), str(world.folder),
            world.altina.url, world.hermes.api_key, world.hermes.url]
    first = [world.altina.add(f"task {n}") for n in range(5)]
    done = lambda ids: all(world.altina.tasks[i]["state"] == "done" for i in ids)
    pollers = [subprocess.Popen(args) for _ in range(2)]
    try:
        wait_for(lambda: done(first))
        # Whichever one had the lock, the other goes on when it's gone.
        pollers[0].kill()
        pollers[0].wait()
        second = [world.altina.add(f"task {n}") for n in range(5, 8)]
        wait_for(lambda: done(second))
    finally:
        for poller in pollers:
            poller.kill()
            poller.wait()
    assert sorted(world.hermes.starts) == [f"task {n}" for n in range(8)]


def test_a_second_process_waits_for_the_lock(world):
    world.paired()
    holder = Store(world.folder)
    assert holder.lock()
    worker = world.worker()
    thread = threading.Thread(target=worker.run, daemon=True)
    thread.start()
    time.sleep(0.2)
    polls = lambda: [s for s in world.altina.paths("next") if s[2]["wait"]]
    assert not polls()
    holder.unlock()
    wait_for(polls)
    worker.stop()
    thread.join(5)
    assert not thread.is_alive()

"""The loop: ask Altina for a task, run it in Hermes once, send the answer back.

It works only with a key the person's app has confirmed (pairing.py).

Everything the loop needs after a crash is written down before the step it's about:
the task before the run is started, the run before it's followed, the report before it's sent.
"""

import hashlib
import logging
import random
import re
import threading
import time

from .hermes import RUN_ID, approvals, for_altina, question, question_for_altina, request_id
from .wire import ALTINA, NoAnswer, altina_address, request

VERSION = "0.3.0"
ANSWER_LIMIT = 4000
POLL_SECONDS = 25
TASK_ID = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
# Altina gives a task 24 hours, and Hermes remembers a start for 24 hours. Stop a little before.
TASK_SECONDS = 23 * 3600
START_SECONDS = 300  # after this a task isn't started any more: the person was told long ago that it's not certain

# Log lines are fixed sentences: never a key, a code, a task, an answer or an error's own text.
log = logging.getLogger("altina_hermes")


class Stopped(Exception):
    """The plugin is being unloaded."""


class Unpaired(Exception):
    """Altina no longer takes our key."""


class Replaced(Exception):
    """The key isn't there any more, or another one is: disconnected, or connected again."""


class Forgotten(Exception):
    """Altina says the task isn't ours or is over."""


class Backoff:
    """Waits 1, 2, 4 ... 60 seconds with some chance added, or as long as the other side asks."""

    def __init__(self, pause):
        self._pause = pause
        self._failures = 0

    def wait(self, reply=None):
        seconds = min(60, 2 ** min(self._failures, 6)) * random.uniform(1, 1.25)
        self._failures += 1
        if reply and reply.status in (429, 503) and reply.retry_after is not None:
            seconds = reply.retry_after + random.uniform(0, 1)
        self._pause(seconds)

    def reset(self):
        self._failures = 0


def mark(key):
    """Tells the connection a task came over from any other, without keeping the key with the task."""
    return hashlib.sha256(key.encode()).hexdigest()[:16]


class Worker:
    def __init__(self, store, hermes, altina=ALTINA, allow_loopback=False, second=1.0):
        self._store = store
        self._hermes = hermes
        self._key = None  # the key this round works with
        self._base = altina_address(altina, allow_loopback)
        self._second = second  # the tests make a second shorter
        self._stop = threading.Event()
        self._altina_waits = Backoff(self._pause)
        self._said = None

    def stop(self):
        self._stop.set()

    def run(self, is_gateway=lambda: True):
        """Go round until stopped, once this is the gateway. Only one process per folder gets past the lock."""
        failures = Backoff(self._pause)
        try:
            while not is_gateway():
                self._pause(1)
            while True:
                try:
                    if self._store.lock():
                        self.step()
                        failures.reset()
                    else:
                        self._say("Another Hermes process is already polling Altina.")
                        self._pause(30)
                except Stopped:
                    raise
                except Exception as error:
                    log.error("Altina: something went wrong (%s). Trying again.", type(error).__name__)
                    failures.wait()
        except Stopped:
            pass
        finally:
            self._store.unlock()

    def step(self):
        """One round: go on with the task in hand, or ask for one."""
        task = self._store.read("task")
        try:
            link = self._store.read("key") or {}
            self._key = link.get("key")
            if task and (not self._key or task.get("link") != mark(self._key)):
                self._put_away(task)  # from a connection that's gone; what Hermes is doing goes on there
                task = None
            if not self._key:
                return self._pause(5)
            if "offer" in link:
                task = self._adopt(link)
            elif task:
                task["resumed"] = True
            else:
                task = self._next()
            if task:
                self._finish(task)
        except (Forgotten, Replaced):
            self._drop()
        except Unpaired:
            self._drop()
            # Only the key Altina refused. A newer one, confirmed in the meantime, stays.
            if self._store.replace_key(None, expected=self._key):
                log.warning("Altina: this Hermes is no longer connected. Get a new code in the Altina app.")

    def _drop(self):
        """Whatever was in hand is over. Its id is kept, so it can't be started again."""
        task = self._store.read("task")
        if task:
            self._put_away(task)

    # Taking a task

    def _next(self):
        # Taking a task is final, so look first whether Hermes can run one.
        if not self._hermes.ready():
            self._say("Hermes's API server isn't ready (is API_SERVER_KEY set?). Not taking tasks.")
            return self._pause(15)
        self._said = None
        asked = time.monotonic()
        reply = self._altina("next", {"wait": POLL_SECONDS, "plugin": VERSION}, POLL_SECONDS + 10)
        if reply is None:
            return None
        offer = reply.data.get("task")
        if not isinstance(offer, dict):
            # An empty answer that came at once: don't ask again at once.
            return self._pause(max(0, 5 - (time.monotonic() - asked) / self._second))
        return self._take(offer, time.time()) or self._pause(60)

    def _adopt(self, link):
        """The task that came with the answer that confirmed the connection. Safe to repeat after a crash:
        nothing starts before the offer is gone from key.json."""
        task = self._take(link["offer"], link.get("taken", 0))
        kept = {k: v for k, v in link.items() if k not in ("offer", "taken")}
        if self._store.replace_key(kept, expected=self._key) is False:
            raise Replaced
        return task

    def _take(self, offer, taken):
        """Write the task down. None if it isn't one."""
        task_id, text = offer.get("id"), offer.get("text")
        if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
            log.error("Altina: got a task without a usable id.")
            return None
        task = {"id": task_id, "text": text, "taken": taken, "link": mark(self._key)}
        if task_id in (self._store.read("done") or []):
            task["report"] = {"state": "unknown"}  # it ran before; never again
        elif not isinstance(text, str) or not text.strip():
            task["report"] = {"state": "failed", "reason": "error"}
        try:
            self._store.write("task", task)
        except OSError:
            log.error("Altina: couldn't write the task down, so it wasn't started.")
            task["report"] = {"state": "failed", "reason": "error"}
        return task

    # Running it

    def _finish(self, task):
        if "report" not in task and "run" not in task:
            self._start(task)
        if "report" not in task:
            self._follow(task)
        self._deliver(task)

    def _start(self, task):
        waits = Backoff(self._pause)
        while True:
            mark = self._hermes.key_mark()
            if task.get("tried", mark) != mark:
                # Under another API key Hermes wouldn't recognize the task, and would run it again.
                return self._settle(task, {"state": "unknown"})
            if time.time() - task["taken"] > START_SECONDS:
                return self._settle(task, {"state": "unknown"} if "tried" in task
                                    else {"state": "failed", "reason": "error"})
            # Does the task still stand? After a disconnect, a new pairing or a deleted account it doesn't.
            stands = self._report(task, {"state": "running"})
            if stands and stands.status == 400:  # Altina doesn't understand this plugin any more
                return self._settle(task, {"state": "unknown"} if "tried" in task
                                    else {"state": "failed", "reason": "error"})
            if not stands:
                continue
            if "tried" not in task:
                task["tried"] = mark
                self._store.write("task", task)
            try:
                reply = self._hermes.start(task["id"], task["text"])
            except NoAnswer:
                waits.wait()
                continue
            run_id = reply.data.get("run_id")
            if reply.status == 202 and isinstance(run_id, str) and RUN_ID.fullmatch(run_id):
                task["run"] = run_id
                del task["text"]  # no longer needed
                return self._store.write("task", task)
            if reply.status == 429 or reply.status >= 500:
                waits.wait(reply)
            elif 400 <= reply.status < 500 and reply.status != 409:
                return self._settle(task, {"state": "failed", "reason": "refused"})
            else:
                return self._settle(task, {"state": "unknown"})

    def _follow(self, task):
        waits = Backoff(self._pause)
        told = None
        takes_questions = True
        while True:
            if self._too_old(task):
                return self._settle(task, {"state": "unknown"})
            if self._store.key() != self._key:
                raise Replaced  # a long run mustn't keep a new connection waiting
            try:
                reply = self._hermes.run(task["run"])
            except NoAnswer:
                waits.wait()
                continue
            if reply.status == 429 or reply.status >= 500:
                waits.wait(reply)
                continue
            if reply.status != 200:  # Hermes no longer knows the run
                return self._settle(task, {"state": "unknown"})
            waits.reset()
            report = self._outcome(reply.data, task)
            if report:
                return self._settle(task, report)
            waiting = approvals(reply.data)
            asks = question(reply.data) if takes_questions and not waiting else None
            now = ({"state": "waiting_for_approval", "approvals": [for_altina(p) for p in waiting]} if waiting
                   else {"state": "waiting_for_answer", "question": question_for_altina(asks)} if asks
                   else {"state": "running"})
            if waiting or asks or now != told:  # while it waits, each report also asks for the decision or the answer
                answer = self._report(task, now)
                if answer and answer.status == 400 and asks:
                    takes_questions = False  # an Altina that doesn't know questions yet: the task goes on as before
                elif answer:
                    told = now
                    self._pass_on(task, waiting, answer.data.get("decisions"))
                    self._answer(task, asks, answer.data.get("answer"))
            self._pause(2)

    def _outcome(self, run, task):
        """The final report for a run that's over, or None."""
        status = run.get("status")
        if status == "completed":
            output = run.get("output")
            return {"state": "done", "answer": output[:ANSWER_LIMIT] if isinstance(output, str) else ""}
        if status == "failed":
            return {"state": "failed", "reason": "error"}
        if status == "cancelled" and not task.get("resumed"):
            return {"state": "failed", "reason": "canceled"}
        if status in ("cancelled", "interrupted", "unknown"):
            # Hermes also says "cancelled" for a run its own restart cut short. It may have partly run.
            return {"state": "unknown"}
        return None

    def _pass_on(self, task, waiting, decisions):
        prompts = {request_id(p): p for p in waiting}
        for decision in decisions if isinstance(decisions, list) else []:
            if not isinstance(decision, dict) or decision.get("choice") not in ("once", "deny"):
                continue
            asked = decision.get("request_id")
            prompt = prompts.get(asked) if isinstance(asked, str) else None
            if prompt:
                try:
                    self._hermes.answer_approval(task["run"], prompt, decision["choice"])
                except NoAnswer:
                    pass  # still waiting next time round? Then the decision comes again too.

    def _answer(self, task, asks, given):
        """The person's words, into the run that asked. Only for exactly the question that's open."""
        if asks and isinstance(given, dict) and given.get("request_id") == request_id(asks) and isinstance(given.get("answer"), str):
            try:
                self._hermes.answer_question(task["run"], asks, given["answer"])
            except NoAnswer:
                pass  # still open next time round? Then the answer comes again too.

    # Reporting

    def _settle(self, task, report):
        task["report"] = report
        self._store.write("task", task)

    def _deliver(self, task):
        while not self._report(task, task["report"]):
            if self._too_old(task):
                log.warning("Altina: gave up sending a report after a day.")
                break
        self._put_away(task)

    def _put_away(self, task):
        done = [i for i in self._store.read("done") or [] if i != task["id"]]
        self._store.write("done", (done + [task["id"]])[-100:])
        self._store.delete("task")

    def _report(self, task, report):
        """The answer to a report, or None after a wait if it didn't arrive."""
        reply = self._altina(f"tasks/{task['id']}", report)
        if reply and reply.status == 404:
            raise Forgotten
        if reply and reply.status == 400 and report["state"] in ("done", "failed"):
            # Altina can't take this one, however often it's sent. It must not hold up the next task.
            return self._report(task, {"state": "unknown"})
        return reply

    # Small things

    def _altina(self, path, body, timeout=10):
        """The 200 or 404 answer. Anything else: wait as the contract says and return None."""
        if self._store.key() != self._key:
            raise Replaced
        try:
            reply = request(self._base, "POST", f"/agents/hermes/{path}", self._key, body, timeout=timeout)
        except NoAnswer:
            return self._altina_waits.wait()
        if reply.status == 401:
            raise Unpaired
        if reply.status == 200 or (reply.status in (400, 404) and path != "next"):
            self._altina_waits.reset()
            return reply
        return self._altina_waits.wait(reply)

    def _too_old(self, task):
        return time.time() - task["taken"] > TASK_SECONDS

    def _pause(self, seconds):
        if self._stop.wait(seconds * self._second):
            raise Stopped

    def _say(self, sentence):
        """Log a lasting condition once, not every round."""
        if sentence != self._said:
            log.warning("Altina: %s", sentence)
            self._said = sentence


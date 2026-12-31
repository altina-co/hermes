"""Hermes's own API server, on this machine (docs: user-guide/features/api-server)."""

import hashlib
import re

from .wire import NoAnswer, request

LOCAL = "http://127.0.0.1:8642"
RUN_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


class Hermes:
    def __init__(self, api_key, base=LOCAL):
        self._api_key = api_key  # a function: the key can change while the plugin runs
        self._base = base

    def key_mark(self):
        """Tells one API key from another without keeping it. Hermes remembers runs per key."""
        return hashlib.sha256((self._api_key() or "").encode()).hexdigest()[:16]

    def ready(self):
        """Is it there, does it take our key, and does it remember a started run after a restart?"""
        if not self._api_key():
            return False
        try:
            reply = self._call("GET", "/v1/capabilities")
        except NoAnswer:
            return False
        features = reply.data.get("features")
        keeps = features.get("runs_idempotency") if isinstance(features, dict) else None
        return reply.status == 200 and isinstance(keeps, dict) and keeps.get("durable") is True

    def start(self, task_id, text):
        """The same task id always gives the same run, so this is safe to repeat."""
        return self._call("POST", "/v1/runs", {"input": text}, {"Idempotency-Key": task_id})

    def run(self, run_id):
        return self._call("GET", f"/v1/runs/{run_id}")

    def answer_approval(self, run_id, prompt, choice):
        return self._call("POST", f"/v1/runs/{run_id}/approval", {
            "request_id": prompt["prompt_id"],
            "execution_generation": prompt["execution_generation"],
            "choice": choice,
        })

    def answer_question(self, run_id, prompt, answer):
        return self._call("POST", f"/v1/runs/{run_id}/clarify", {
            "request_id": prompt["prompt_id"],
            "execution_generation": prompt["execution_generation"],
            "answer": answer,
        })

    def _call(self, method, path, body=None, headers=None):
        return request(self._base, method, path, self._api_key(), body, headers)


def question(run):
    """What a run asks its person (Hermes's clarify tool), or None. It waits 90 seconds unless the owner set another time."""
    controls = run.get("pending_controls")
    return next((p for p in controls if isinstance(p, dict) and p.get("kind") == "clarify"
                 and isinstance(p.get("prompt_id"), str) and "execution_generation" in p
                 and isinstance(p.get("question"), str) and p["question"].strip()), None) if isinstance(controls, list) else None


def approvals(run):
    """The approvals a run waits for. One with "jobs" is left out: Hermes's runs API can't allow it."""
    controls = run.get("pending_controls")
    return [p for p in controls if isinstance(p, dict) and p.get("kind") == "approval"
            and isinstance(p.get("prompt_id"), str) and "execution_generation" in p
            and not p.get("jobs")] if isinstance(controls, list) else []


def request_id(prompt):
    """What a yes is bound to. The run's generation is part of it, so that a yes can't fit the same prompt
    of a later run, whether or not Hermes uses an id twice. Altina takes 200 printable characters."""
    name = f"{prompt['execution_generation']}:{prompt['prompt_id']}"
    if len(name) <= 200 and re.fullmatch(r"[!-~]+", name):
        return name
    return hashlib.sha256(name.encode("utf-8", "replace")).hexdigest()


# What Hermes 1.1.1 says about an approval. Anything else is something this plugin can't explain.
KNOWN = {"kind", "prompt_id", "execution_generation", "command", "description", "choices", "approval_kind", "runs_on", "boundary",
         "why", "effect", "timeout_s", "remaining_s", "created_at", "deadline_at"}
MACHINES = {"device": "your own computer", "local": "the computer Hermes is on", "": "the computer Hermes is on"}
# Hermes shortens a tool's arguments: "… (1234 chars)".
SHORTENED = re.compile(r"…(?: \(\d+ chars\))?\s*$")


def _plain(value):
    if isinstance(value, bool):
        return "yes" if value else "no"
    if value is None or value == "" or value == [] or value == {}:
        return "not known"
    if isinstance(value, dict):
        return ", ".join(f"{k} {_plain(v)}" for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return ", ".join(_plain(v) for v in value)
    return str(value)


def _strings(value):
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, (list, tuple)):
        return [s for v in value for s in _strings(v)]
    return [value] if isinstance(value, str) else []


def about(prompt):
    """Everything Hermes shows its owner next to the command: why it asks, to whom and with what, and on which machine."""
    effect, lines = prompt.get("effect"), [str(prompt.get("description") or "")]
    if prompt.get("why"):
        lines.append(str(prompt["why"]))
    if isinstance(effect, dict):
        names = {"action": "Does", "recipients": "To", "account": "From the account", "reversible": "Can be undone",
                 "unreadable": "Hermes couldn't check"}
        lines += [f"{names.get(k, k)}: {_plain(v)}" for k, v in effect.items() if k != "unreadable" or v]
    if "runs_on" in prompt:
        lines.append(f"Runs on: {MACHINES.get(prompt['runs_on'], _plain(prompt['runs_on']))}")
    if isinstance(prompt.get("boundary"), dict):
        lines += [f"{str(k).capitalize()}: {_plain(v)}" for k, v in prompt["boundary"].items() if k != "host"]
    return "\n".join(line for line in lines if line)


def not_all_shown(prompt):
    """Something is missing from what the person would see: then they can only refuse."""
    texts = [str(prompt.get("command") or ""), str(prompt.get("description") or ""), *_strings(prompt.get("effect"))]
    odd = any(k in prompt and not isinstance(prompt[k], dict) for k in ("effect", "boundary"))
    return bool(set(prompt) - KNOWN) or odd or any(SHORTENED.search(t) for t in texts)


def _left(prompt, otherwise):
    return next((prompt[k] for k in ("remaining_s", "timeout_s") if isinstance(prompt.get(k), (int, float))), otherwise)


def question_for_altina(prompt):
    choices = prompt.get("choices")
    return {
        "request_id": request_id(prompt),
        "question": prompt["question"][:4000],
        "choices": [c[:2000] for c in choices if isinstance(c, str)][:50] if isinstance(choices, list) else [],
        "expires_in": max(0, int(_left(prompt, 90))),
    }


def for_altina(prompt):
    left = _left(prompt, 300)
    return {
        "request_id": request_id(prompt),
        "command": str(prompt.get("command") or ""),
        "description": about(prompt),
        "cut": not_all_shown(prompt),
        "expires_in": int(left),
    }

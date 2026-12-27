"""Connecting this Hermes to an Altina account, with a yes on both sides.

The person types `/altina CODE`. Hermes shows whose account the code belongs to and waits for `/altina yes`.
Only then does it show the number that the Altina app asks for, and only that number, typed in the app,
makes the connection. Until then nothing here changes: an earlier connection goes on, and no task is taken.

What waits is kept in memory only, for ten minutes, so a restart ends it.
"""

import logging
import re
import threading
import time

from .show import account_line, plain_name
from .wire import ALTINA, NoAnswer, altina_address, request
from .worker import VERSION

CODE = re.compile(r"[A-Z0-9]{12}")
KEY = re.compile(r"ahk_[!-~]{1,500}")
NUMBER = re.compile(r"[0-9]{4}")
PENDING_SECONDS = 600
ASK_SECONDS = 5

HELP = """\
/altina CODE: connect, with a code from the Altina app
/altina: how it stands
/altina disconnect: stop taking tasks"""
NOT_REACHED = "Altina can't be reached right now. Try again in a moment."
OVER = "That took too long. Get a new code in the Altina app."

# Fixed sentences only, as in worker.py.
log = logging.getLogger("altina_hermes")


class Pairing:
    """One per Hermes process and profile. Only the process that was given the code can go on with it."""

    def __init__(self, store, hermes, where, altina=ALTINA, allow_loopback=False, second=1.0):
        self._store = store
        self._hermes = hermes
        self._where = where  # a function: the name to show in the Altina app
        self._base = altina_address(altina, allow_loopback)
        self._second = second  # the tests make a second shorter
        self._pending = None
        self._problem = None
        self._lock = threading.RLock()

    def command(self, text, chat):
        """What `/altina text` answers. `chat` says where it was typed: a yes counts only there."""
        words = " ".join(text.split())
        with self._lock:
            match words.lower():
                case "":
                    return self._status()
                case "yes":
                    return self._yes(chat)
                case "no":
                    return self._no()
                case "disconnect":
                    return self._disconnect()
            code = re.sub(r"[\s\-‐-―]", "", words).upper()
            if CODE.fullmatch(code):
                return self._code("-".join((code[:4], code[4:8], code[8:])), chat)
        return f"That isn't a code from the Altina app. You can send:\n{HELP}"

    def stop(self):
        """Hermes unloads the plugin. Tell Altina, so that a number typed later can't connect to nothing."""
        with self._lock:
            self._forget(timeout=3)

    # The steps

    def _code(self, code, chat):
        self._forget()  # a yes must never count for an earlier code
        try:
            reply = self._post("pair", body={"code": code, "where": self._where(), "plugin": VERSION})
        except NoAnswer:
            return NOT_REACHED + " If it says the code doesn't work, get a new one in the Altina app."
        if reply.status == 400:
            return "That code doesn't work. It may be mistyped, used or too old. Get a new one in the Altina app."
        key = reply.data.get("key")
        if reply.status != 200 or not isinstance(key, str) or not KEY.fullmatch(key):
            return NOT_REACHED
        account, known = account_line(reply.data.get("account"))
        self._pending = {"key": key, "account": account, "chat": chat, "number": None,
                         "until": time.monotonic() + PENDING_SECONDS * self._second}
        if account is None:
            self._forget()
            return "Altina gave no usable answer, so nothing was connected. Get a new code in the Altina app."
        stays = "\n\nYour connection of today stays until the app has confirmed this one." if self._store.key() else ""
        twice = "" if known else "Look twice: Altina couldn't confirm the name and email address of this account. "
        return (f"This code is from {account}.\n\n"
                "If you go on, whoever uses that account can give this Hermes tasks and gets its answers. "
                f"{twice}Go on only if you made this code yourself, in your own Altina app, just now. "
                "If someone sent it to you, stop here.\n\n"
                f"To go on, send: /altina yes\nTo stop, send: /altina no{stays}")

    def _yes(self, chat):
        pending = self._current()
        if not pending or pending["chat"] != chat:
            return (f"{self._problem} " if self._problem else "") + "Nothing is waiting for a yes in this chat. Start with a code from the Altina app: /altina CODE"
        if pending["number"] is None:
            try:
                reply = self._post("confirm", pending["key"], {})
            except NoAnswer:
                return NOT_REACHED + " Then send /altina yes again."
            if reply.status == 429 or reply.status >= 500:
                return NOT_REACHED + " Then send /altina yes again."
            number = reply.data.get("number")
            if reply.status != 200 or not isinstance(number, str) or not NUMBER.fullmatch(number):
                self._forget()
                return OVER
            pending["number"] = number
            threading.Thread(target=self._wait_for_the_app, args=(pending,), name="altina-pairing", daemon=True).start()
        return (f"Enter {pending['number']} in the Altina app.\n\n"
                "Enter it only in your own Altina app. Never tell it to anyone.")

    def _no(self):
        if not self._current():
            return "Nothing is waiting for an answer."
        self._forget()
        return "Stopped. Nothing was connected."

    def _disconnect(self):
        self._forget()
        key = self._store.replace_key(None)
        if not key:
            return "This Hermes isn't connected to Altina."
        if self._end(key):
            return "Disconnected from Altina. If Hermes was working on a task, stop it in Hermes."
        return "Disconnected here, but Altina couldn't be told. Stop Hermes's tasks in the Altina app too."

    def _status(self):
        pending = self._current()
        link = self._store.read("key")
        lines = []
        if link:
            lines.append(f"Connected to {link.get('account') or 'an Altina account'}.")
            if not self._hermes.ready():
                lines.append("But it can't take tasks yet: Hermes's API server isn't on, or has no key (API_SERVER_KEY).")
        else:
            lines.append("This Hermes isn't connected to Altina.")
        if self._problem:
            lines.append(self._problem)
        if pending:
            lines.append(f"A code from {pending['account']} is waiting for "
                         + ("its number in the Altina app." if pending["number"] else "/altina yes or /altina no."))
        return "\n".join(lines) + f"\n\n{HELP}"

    # Waiting for the app

    def _wait_for_the_app(self, pending):
        """Ask every 5 seconds whether the right number was entered. The answer that says so may carry a task."""
        stop = threading.Event()
        while not stop.wait(ASK_SECONDS * self._second):
            with self._lock:
                if self._pending is not pending:
                    return
                last = time.monotonic() >= pending["until"]
                try:
                    reply = self._post("next", pending["key"], {"wait": 0, "plugin": VERSION})
                except NoAnswer:
                    reply = None
                if reply and reply.status == 200:
                    return self._connect(pending, reply.data.get("task"))
                if last or (reply and reply.status == 401):
                    log.warning("Altina: the pairing ran out before the app confirmed it.")
                    return self._forget()

    def _connect(self, pending, offer):
        """One file changes hands, so a crash leaves the old connection or the new one, with its task."""
        record = {"key": pending["key"], "account": pending["account"]}
        if isinstance(offer, dict):
            record |= {"offer": offer, "taken": time.time()}
        self._pending = None
        try:
            before = self._store.replace_key(record)
        except OSError:
            # Without the key here, the app must not say connected.
            self._end(pending["key"])
            self._problem = "The last connection couldn't be saved on this computer (is its disk full?), so nothing is connected by it."
            log.error("Altina: couldn't save the connection, so it was ended.")
            return
        self._problem = None
        log.info("Altina: connected.")
        if before:
            self._end(before)  # it may be another account's, which Altina wouldn't end by itself

    # Small things

    def _current(self):
        if self._pending and time.monotonic() >= self._pending["until"] and not self._pending["number"]:
            self._forget()
        return self._pending

    def _forget(self, timeout=10):
        """End what waits, at Altina too: otherwise the app could still confirm a key nobody has."""
        pending, self._pending = self._pending, None
        if pending:
            self._end(pending["key"], timeout)

    def _end(self, key, timeout=10):
        try:
            return self._post("disconnect", key, {}, timeout).status in (200, 401)
        except NoAnswer:
            return False

    def _post(self, path, key=None, body=None, timeout=10):
        return request(self._base, "POST", f"/agents/hermes/{path}", key, body, timeout=timeout)


def where_name(profile, display_name, public_address, host):
    """What the person would call this Hermes, for "Is this your Hermes?" in the app. The first that's there:
    the name they gave it, its name on Hermes Cloud, a profile that isn't the default one, the computer's name."""
    # "--dash" and "--app" at the end belong to the web address, not to the name.
    cloud = re.match(r"https://([a-z0-9-]+?)(?:--(?:dash|app))?\.agents\.nousresearch\.com(?:[:/]|$)", public_address or "")
    named = profile if profile and profile != "default" else ""
    for name in (display_name, cloud and cloud[1], named, (host or "").split(".")[0].replace("-", " ")):
        if shown := plain_name(name or ""):
            return shown
    return "Hermes"

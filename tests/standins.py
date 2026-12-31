"""Stand-ins for Altina's service and Hermes's API server, by their documented shapes."""

import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class StandIn:
    """A loopback server on a random port.

    `faults` is a list of (path part, fault), each used once. A fault is "lost before" (the request
    never takes effect), "lost after" (it does, but the answer is lost) or a (status, headers) pair.
    """

    def __init__(self):
        self.faults = []
        self.seen = []  # (method, path, body)
        self.lock = threading.RLock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _serve(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.loads(body) if body else None
                with outer.lock:
                    outer.seen.append((self.command, self.path, body))
                    fault = next((f for f in outer.faults if f[0] in self.path), None)
                    if fault:
                        outer.faults.remove(fault)
                        fault = fault[1]
                if fault == "lost before":
                    return
                if isinstance(fault, tuple):
                    status, headers, data = fault[0], fault[1], {"error": "fault"}
                else:
                    status, data = outer.answer(self.command, self.path, self.headers, body)
                    headers = {}
                if fault == "lost after":
                    return
                raw = json.dumps(data).encode()
                self.send_response(status)
                for name, value in {**headers, "Content-Length": len(raw)}.items():
                    self.send_header(name, str(value))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = _serve

            def log_message(self, *args):
                pass

        class Quiet(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):
                pass  # a client that was stopped mid-request

        self.server = Quiet(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def paths(self, part):
        return [s for s in self.seen if part in s[1]]


CODE = "ABCD-EFGH-JKLM"
ACCOUNT = {"name": "Kim B.", "email": "kiim@example.com"}


class Altina(StandIn):
    """Altina's side: the pairing with a yes on both sides, then the tasks."""

    def __init__(self):
        super().__init__()
        self.codes = {CODE: ACCOUNT}
        self.waiting = {}  # key -> {"number": None until the yes, "code"}
        self.keys = set()  # the confirmed one; a new one takes its place
        self.tasks = {}  # id -> {"text", "state", "report", "decisions"}
        self.reports = []
        self.knows_questions = True
        self.given = None  # the person's answer to a question

    def add(self, text, task_id=None):
        task_id = task_id or str(uuid.uuid4())
        with self.lock:
            self.tasks[task_id] = {"text": text, "state": "waiting", "report": None, "decisions": []}
        return task_id

    def number_shown(self):
        """What the app would ask for, or None while Hermes hasn't said yes."""
        return next((w["number"] for w in self.waiting.values() if w["number"]), None)

    def enter_number(self, number=None):
        """The person types the number in the app. Only now is there a connection, and the earlier one is over."""
        with self.lock:
            key = next((k for k, w in self.waiting.items() if w["number"] and w["number"] == (number or w["number"])), None)
            if key:
                self.waiting.pop(key)
                self.keys.clear()
                self.keys.add(key)
                for task in self.tasks.values():
                    if task["state"] == "taken":
                        task["state"] = "gone"
            return bool(key)

    def answer(self, method, path, headers, body):
        with self.lock:
            if path == "/agents/hermes/pair":
                if body["code"] not in self.codes:
                    return 400, {"error": "invalid_code"}
                account = self.codes.pop(body["code"])
                key = f"ahk_{uuid.uuid4().hex}"
                self.waiting[key] = {"number": None, "where": body["where"]}
                return 200, {"key": key, "account": account}
            key = headers.get("Authorization", "").removeprefix("Bearer ")
            if key in self.waiting:
                if path == "/agents/hermes/confirm":
                    waiting = self.waiting[key]
                    waiting["number"] = waiting["number"] or f"{4711 + len(self.paths('confirm'))}"
                    return 200, {"number": waiting["number"]}
                if path == "/agents/hermes/disconnect":
                    self.waiting.pop(key)
                    return 200, {}
                return 403, {"error": "not_confirmed"}
            if key not in self.keys:
                return 401, {"error": "invalid_key"}
            if path == "/agents/hermes/next":
                if any(t["state"] == "taken" for t in self.tasks.values()):
                    return 200, {"task": None}
                for task_id, task in self.tasks.items():
                    if task["state"] == "waiting":
                        task["state"] = "taken"
                        return 200, {"task": {"id": task_id, "text": task["text"]}}
                return 200, {"task": None}
            if path == "/agents/hermes/disconnect":
                self.keys.discard(key)
                return 200, {}
            task = self.tasks.get(path.removeprefix("/agents/hermes/tasks/"))
            if not task or task["state"] == "gone":
                return 404, {"error": "not_found"}
            if body["state"] == "waiting_for_answer" and not self.knows_questions:
                return 400, {"error": "bad_request"}
            self.reports.append(body)
            if task["state"] == "taken":
                task["report"] = body
                if body["state"] in ("done", "failed", "unknown"):
                    task["state"] = body["state"]
            if body["state"] == "waiting_for_answer" and self.given is not None:
                return 200, {"decisions": [], "answer": self.given}
            return 200, {"decisions": task["decisions"]}


class Hermes(StandIn):
    """The runs part of docs: user-guide/features/api-server.md."""

    def __init__(self):
        super().__init__()
        self.api_key = "local-api-key-0123456789"
        self.durable = True
        self.starts = []  # the text of every run that really started
        self.runs = {}
        self.by_key = {}
        self.choices = []
        self.output = "It's done."
        self.end = "completed"
        self.approval = None  # the approval every run asks for before it finishes
        self.question = None  # what every run asks its person before it finishes
        self.answers = []
        self.steps = 2  # polls until a run is over

    def restart(self):
        """What a gateway restart does to a run in progress."""
        for run in self.runs.values():
            if run["status"] in ("queued", "running", "waiting_for_approval"):
                run["status"], run["pending_controls"] = "unknown", []

    def answer(self, method, path, headers, body):
        with self.lock:
            if headers.get("Authorization") != f"Bearer {self.api_key}":
                return 401, {"error": {"code": "invalid_api_key"}}
            if path == "/v1/capabilities":
                return 200, {"features": {"runs_idempotency": {"supported": True, "durable": self.durable}}}
            if path == "/v1/runs":
                return self._start(headers["Idempotency-Key"], body)
            run = self.runs.get(path.split("/")[3])
            if not run:
                return 404, {"error": {"code": "run_not_found"}}
            if path.endswith("/clarify"):
                return self._answered(run, body)
            return self._approve(run, body) if path.endswith("/approval") else (200, self._poll(run))

    def _start(self, key, body):
        if key in self.by_key:
            run_id, first = self.by_key[key]
            if first != body:
                return 409, {"error": {"code": "idempotency_key_conflict"}}
            return 202, {"run_id": run_id, "status": self.runs[run_id]["status"], "replayed": True}
        run_id = f"run_{uuid.uuid4().hex}"
        self.by_key[key] = run_id, body
        self.starts.append(body["input"])
        self.runs[run_id] = {"run_id": run_id, "status": "running", "output": "", "pending_controls": [],
                             "execution_generation": 3, "polls": 0, "asked": False}
        return 202, {"run_id": run_id, "status": "started", "replayed": False}

    def _poll(self, run):
        waiting = run["pending_controls"]
        if waiting and time.time() > waiting[0]["deadline_at"]:
            run["pending_controls"], run["status"] = [], "running"  # denied by Hermes itself
            run["expired"] = True
        if run["status"] == "running":
            run["polls"] += 1
            if self.approval is not None and not run["asked"]:
                run["asked"] = True
                run["status"] = "waiting_for_approval"
                run["pending_controls"] = [{
                    "kind": "approval", "prompt_id": "prompt-1", "execution_generation": 3,
                    "command": "rm notes.txt", "description": "Delete a file",
                    "choices": ["once", "deny", "session", "always"],
                    "remaining_s": 290.5, "deadline_at": time.time() + 300, **self.approval}]
            elif self.question is not None and not run["asked"]:
                run["asked"] = True  # the run goes on being "running"
                run["pending_controls"] = [{
                    "kind": "clarify", "prompt_id": "clarify-1", "execution_generation": 3, "question": "Which city?",
                    "choices": [], "multi_select": False, "timeout_s": 90,
                    "remaining_s": 88.5, "deadline_at": time.time() + 90, **self.question}]
            elif run["polls"] >= self.steps and not run["pending_controls"]:
                run["status"] = self.end
                run["output"] = self.output if self.end == "completed" else ""
        return {k: v for k, v in run.items() if k not in ("polls", "asked")}

    def _answered(self, run, body):
        if set(body) != {"request_id", "execution_generation", "answer"}:
            return 400, {"error": {"code": "invalid_params"}}
        if not any(p["kind"] == "clarify" and p["prompt_id"] == body["request_id"] and p["execution_generation"]
                   == body["execution_generation"] for p in run["pending_controls"]):
            return 409, {"error": {"code": "approval_not_pending"}}
        self.answers.append(body["answer"])
        run["pending_controls"] = []
        return 200, {"status": "resolved"}

    def _approve(self, run, body):
        if set(body) != {"request_id", "execution_generation", "choice"}:
            return 400, {"error": {"code": "invalid_params"}}
        if not any(p["prompt_id"] == body["request_id"] and p["execution_generation"]
                   == body["execution_generation"] for p in run["pending_controls"]):
            return 409, {"error": {"code": "approval_not_pending"}}
        self.choices.append(body["choice"])
        run["pending_controls"], run["status"] = [], "running"
        return 200, {"status": "resolved"}

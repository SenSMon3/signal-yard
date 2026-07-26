"""Replay three real process races against a local, scripted Chat Completions endpoint."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread

from signal_yard.model import ChatPolicy
from signal_yard.runtime import Harness
from signal_yard.store import Store

SCENARIOS = ("follow-up", "crash", "drip")
LINES = ("Exports expire after 30 days.", "Share links expire after 24 hours.")
FIRST = "How long do exports last?"
NEXT = "I meant the share link."
THREAD = "42"


def action(context: dict) -> dict:
    link = context["messages"][-1]["text"] == NEXT
    if not context["steps"]:
        return {"tool": "search", "args": {"query": "Share links" if link else "Exports"}}
    hit = context["steps"][-1]["observation"]["matches"][0]
    citation = {"path": hit["path"], "line": hit["line"], "quote": hit["text"]}
    return {"tool": "answer", "args": {"text": hit["text"], "citations": [citation]}}


class Endpoint(ThreadingHTTPServer):
    def __init__(self, scenario: str) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.scenario = scenario
        self.blocked, self.release, self.finished = Event(), Event(), Event()
        self.requests = []
        self.drips = []


class Handler(BaseHTTPRequestHandler):
    server: Endpoint

    def log_message(self, *_args):
        pass

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            return self.send_error(404)
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        ctx = json.loads(req["messages"][-1]["content"])
        plan = action(ctx)
        packet = {"choices": [{"message": {"content": json.dumps(plan)}}]}
        payload = json.dumps(packet).encode()
        pause = req["model"] == "A" and plan["tool"] == "answer"
        self.server.requests.append(
            {
                "worker": req["model"],
                "tool": plan["tool"],
                "previous_steps": [s["tool"] for s in ctx["steps"]],
                "at": time.time(),
            }
        )
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if pause:
                # The first byte proves the model request is in progress. Leave
                # worker A blocked inside a real socket read until B commits.
                self.wfile.write(payload[:1])
                self.wfile.flush()
                self.server.blocked.set()
                offset = 1
                while not self.server.release.wait(0.08):
                    if self.server.scenario == "drip" and offset < len(payload) - 1:
                        self.wfile.write(payload[offset : offset + 1])
                        self.wfile.flush()
                        offset += 1
                        self.server.drips.append(time.time())
                payload = payload[offset:]
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # A killed process can close its socket before the server writes.
            pass
        finally:
            if pause:
                self.server.finished.set()


@contextmanager
def server_for(scenario: str, *, tls=None):
    with Endpoint(scenario) as server:
        if tls is not None:
            server.socket = tls.wrap_socket(server.socket, server_side=True)
        thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.release.set()
            server.shutdown()
            thread.join(5)
            if server.blocked.is_set():
                server.finished.wait(5)


class ObservedPolicy(ChatPolicy):
    """Record the parsed proposal, so a transport error cannot look like a late answer."""

    proposal: str | None = None

    def decide(self, messages: list[dict], steps: list[dict]) -> dict:
        response = super().decide(messages, steps)
        if response["tool"] == "answer":
            self.proposal = response["args"]["text"]
        return response


def worker(directory: Path, port: int, name: str, ttl: float, timeout: float) -> dict:
    policy = ObservedPolicy(f"http://127.0.0.1:{port}/v1/chat/completions", name, timeout=timeout)
    h = Harness(Store(directory / "yard.db"), directory / "repo", policy=policy, ttl=ttl)
    session = h.claim(name)
    if session is None:
        raise RuntimeError(f"Worker {name} could not claim the thread")
    return asdict(session.run()) | {"proposal": policy.proposal}


def run(scenario: str) -> dict:
    if scenario not in SCENARIOS:
        raise ValueError("Unknown race")
    # For the drip, individual reads complete inside the socket timeout, but
    # total request time exceeds the lease. In the other races use a long read.
    ttl, timeout = {"drip": (1.2, 0.85), "crash": (1.0, 12), "follow-up": (20, 12)}[scenario]
    with TemporaryDirectory() as tmp, server_for(scenario) as server:
        root = Path(tmp)
        (root / "repo").mkdir()
        (root / "repo" / "policy.md").write_text("\n".join(LINES) + "\n", "utf8")
        store = Store(root / "yard.db")
        store.submit("first", THREAD, "sam", FIRST, kind="open", now=time.time())
        cmd = [
            sys.executable,
            "-B",
            "-m",
            "lab.crossing",
            "_worker",
            str(root),
            str(server.server_port),
            str(ttl),
            str(timeout),
        ]
        with subprocess.Popen(
            cmd,
            cwd=Path(__file__).resolve().parents[1],
            stdout=subprocess.PIPE,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as child:
            try:
                if not server.blocked.wait(8):
                    raise TimeoutError("Worker A never reached the answer request")
                blocked_at = time.time()
                initial = store.snapshot(THREAD)
                if initial["state"] != "running" or initial["worker"] != "A":
                    raise RuntimeError("A did not hold the first lease")
                if scenario == "follow-up":
                    store.submit("second", THREAD, "sam", NEXT, kind="reply", now=time.time())
                else:
                    if scenario == "crash":
                        child.kill()
                        child.wait(5)
                    # Read the actual renewed deadline, not a prediction from launch time.
                    while (remaining := initial["until"] - time.time()) > 0:
                        time.sleep(min(remaining, 0.05))
                b = worker(root, server.server_port, "B", 20, 8)
                released_at = time.time()
                server.release.set()
                output, _ = child.communicate(timeout=8)
                if scenario == "crash":
                    if child.returncode == 0:
                        raise RuntimeError("Worker A unexpectedly exited normally")
                    a = {"state": "killed", "returncode": child.returncode}
                else:
                    if child.returncode:
                        raise RuntimeError(f"Worker A failed ({child.returncode})")
                    a = json.loads(output)
            finally:
                server.release.set()
                if child.poll() is None:
                    child.kill()
                    child.wait(5)
        return {
            "scenario": scenario,
            "socket_timeout": timeout,
            "lease_seconds": ttl,
            "blocked_at": blocked_at,
            "released_at": released_at,
            "A": a,
            "B": b,
            "requests": list(server.requests),
            "drip_bytes_at": list(server.drips),
            "blocked": initial,
            "events": store.events(),
            "outbox": store.outbox(),
            "final": store.snapshot(THREAD),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", nargs="?", choices=(*SCENARIOS, "all"), default="all")
    parser.add_argument(
        "--json", action="store_true", help="include all SQLite events and messages"
    )
    args = parser.parse_args()
    results = [run(n) for n in (SCENARIOS if args.scenario == "all" else [args.scenario])]
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return
    for result in results:
        print(
            f"{result['scenario']:10} A={result['A']['state']:<7} B={result['B']['state']}"
            f"  outbox={len(result['outbox'])}  {result['outbox'][0]['text']}"
        )


if __name__ == "__main__":
    if sys.argv[1:2] == ["_worker"]:
        _, _, base, port, lease, socket_timeout = sys.argv
        print(json.dumps(worker(Path(base), int(port), "A", float(lease), float(socket_timeout))))
    else:
        main()

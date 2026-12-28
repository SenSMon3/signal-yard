"""Claim one Triage Desk return at a time and submit a private, cited assessment."""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import signal
import sqlite3
import sys
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path
from threading import Event

from ._return_agent import ReturnsAgent, valid_lease
from ._return_intake import Classifier
from .model import ModelError, _decode, _endpoint, _response_budget

_DEFAULT_POLICY = Path(__file__).parent / "handbook" / "returns.md"
_MAX_REPLY = 64 * 1024
_POLL_ERRORS = (OSError, sqlite3.Error, ValueError)


class DeskError(Exception):
    """Safe diagnostics; never include job details or response bodies."""


class TemporaryError(DeskError):
    """An uncertain HTTP outcome. A claim cannot be replayed as an acknowledgement."""


class Stale(DeskError):
    """Case state or lease changed while we were reading policy."""


class Desk:
    def __init__(self, origin: str, token: str):
        if not re.fullmatch(r"[A-Za-z0-9_-]{32,240}", token):
            raise ValueError("Set AFTERCARE_WORKER_TOKEN to the desk's worker key")
        self._token = token
        try:
            self._tls, self._host, self._port, route = _endpoint(
                origin.removesuffix("/") + "/api/returns"
            )
            if route != "/api/returns":
                raise ValueError
        except ValueError:
            raise ValueError(
                "AFTERCARE_DESK_URL must be an HTTPS origin or loopback HTTP origin"
            ) from None

    def _post(self, suffix: str, body: dict) -> dict:
        transport = http.client.HTTPSConnection if self._tls else http.client.HTTPConnection
        headers = {
            "Authorization": "Bearer " + self._token,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        # A direct request cannot forward this credential to a redirect target.
        try:
            with (
                closing(transport(self._host, self._port, timeout=6)) as conn,
                _response_budget(conn, 8),
            ):
                conn.request(
                    "POST",
                    "/api/returns/jobs/" + suffix,
                    json.dumps(body, ensure_ascii=False).encode(),
                    headers,
                )
                with conn.getresponse() as response:
                    code = response.status
                    if code == 409:
                        raise Stale("Desk lease is no longer current")
                    if code in (408, 429) or code >= 500:
                        raise TemporaryError(f"Desk unavailable (HTTP {code})")
                    if code != 200:
                        raise DeskError(f"Desk rejected request (HTTP {code})")
                    data = response.read(_MAX_REPLY + 1)
                    if len(data) > _MAX_REPLY:
                        raise DeskError("Desk response too large")
                    return _decode(data.decode())
        except (http.client.HTTPException, OSError, ValueError):
            raise TemporaryError("Desk response unavailable") from None

    def claim(self) -> dict | None:
        response = self._post("claim", {})
        if "job" not in response or (
            response["job"] is not None and not valid_lease(response["job"])
        ):
            raise DeskError("Invalid lease envelope from desk")
        return response["job"]

    def finish(self, job: dict, assessment: dict | None) -> None:
        if not valid_lease(job):
            raise DeskError("Invalid lease")
        action = "complete" if assessment is not None else "fail"
        payload = {"lease": job["lease"]}
        if assessment is not None:
            payload["assessment"] = assessment
        path = f"{job['id']}/{action}"
        for attempt in range(2):
            try:
                if self._post(path, payload).get("ok") is not True:
                    raise TemporaryError("Desk acknowledgement unavailable")
                return
            except TemporaryError:
                # A lost response might follow a successful write. Replay exactly
                # the same lease and content once. Never turn it into a failure.
                if attempt:
                    raise


def configure(env: Mapping[str, str]) -> tuple[Desk, ReturnsAgent]:
    origin = env.get("AFTERCARE_DESK_URL", "http://127.0.0.1:8313").removesuffix("/")
    desk = Desk(origin, env.get("AFTERCARE_WORKER_TOKEN", ""))
    policy = Path(env.get("AFTERCARE_POLICY", _DEFAULT_POLICY)).absolute()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,235}\.(?:md|txt)", policy.name):
        raise ValueError("AFTERCARE_POLICY must name a local .md or .txt policy file")
    data = env.get("AFTERCARE_DATA_DIR", ".yard")
    if not data.strip():
        raise ValueError("Set AFTERCARE_DATA_DIR to a writable directory")
    url = env.get("AFTERCARE_MODEL_URL")
    model = env.get("AFTERCARE_MODEL")
    key = env.get("AFTERCARE_MODEL_KEY") or None
    classifier = None
    if url or model or key:
        if not url or not model or "?" in url or len(model) > 160:
            raise ValueError("Specify both AFTERCARE_MODEL and a query-free AFTERCARE_MODEL_URL")
        if (
            key == env.get("AFTERCARE_WORKER_TOKEN")
            or key
            and key == env.get("AFTERCARE_STAFF_TOKEN")
        ):
            raise ValueError("Use separate credentials for the model and the desk")
        classifier = Classifier(url, model, api_key=key, timeout=4, response_budget=6)
    return desk, ReturnsAgent(origin, Path(data).absolute(), policy, classifier)


def process_one(desk: Desk, agent: ReturnsAgent) -> str:
    job = desk.claim()
    if job is None:
        return "idle"
    try:
        outcome = agent.assess(job)
    except _POLL_ERRORS:
        # No guessed window and no uncited approval. The desk owns the retry
        # schedule and hands the case to staff when its budget runs out.
        outcome = None
    try:
        desk.finish(job, outcome)
    except Stale:
        return "stale"
    return "completed" if outcome is not None else "failed"


def serve(desk: Desk, agent: ReturnsAgent, poll: float, stop: Event, *, once: bool) -> int:
    delay = poll
    while not stop.is_set():
        try:
            status = process_one(desk, agent)
        except DeskError as error:
            print(str(error), file=sys.stderr, flush=True)
            if once:
                return 1
            stop.wait(delay)
            delay = min(60, delay * 2)
            continue
        delay = poll
        if status != "idle" or once:
            print(status, flush=True)
        if once:
            return int(status == "failed")
        if status in ("idle", "failed"):
            stop.wait(poll)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="claim at most one return")
    mode.add_argument(
        "--check", action="store_true", help="check local settings and policy offline"
    )
    parser.add_argument("--poll", default=1.0, type=float, help="idle poll interval in seconds")
    args = parser.parse_args(argv)
    if not 0.2 <= args.poll <= 60:
        parser.error("--poll must be between 0.2 and 60 seconds")
    try:
        desk, agent = configure(os.environ)
    except (ModelError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2
    if args.check:
        try:
            agent.check()
        except _POLL_ERRORS:
            print("Check the policy file and writable worker directory.", file=sys.stderr)
            return 2
        print("ready")
        return 0
    stop = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    return serve(desk, agent, args.poll, stop, once=args.once)


if __name__ == "__main__":
    raise SystemExit(main())
